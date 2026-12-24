#include "live_photo_internal.h"
#include "z52_settings_gen.h"

#ifdef Z52_RAM_LIVE_PHOTO_SIZE
_Static_assert(sizeof(z52_live_photo_state_t) <= Z52_RAM_LIVE_PHOTO_SIZE,
               "z52_live_photo_state_t exceeds ram_bytes allocation");
#endif

z52_live_photo_state_t *z52_lp_init_if_needed(void) {
    z52_live_photo_state_t *st = lp_state();
    if (st->magic != Z52_LIVE_PHOTO_MAGIC) {
        z52_mem_zero(st, (uint32_t)sizeof(*st));
        st->magic = Z52_LIVE_PHOTO_MAGIC;
        st->mode = z52_setting_get_live_photo_mode();
        if (st->mode > Z52_LIVE_MODE_BOTH) st->mode = Z52_LIVE_MODE_OFF;
        st->audio_off = z52_setting_get_live_photo_audio_off() ? 1u : 0u;
        st->shutter_mute_off = z52_setting_get_live_photo_shutter_mute_off() ? 1u : 0u;
    }
    return st;
}

/* Integrator hook for Layer 2 z52_audio_rec DMA callback */
z52_audio_rec_t *z52_audio_rec_context(void) {
    z52_live_photo_state_t *st = lp_state();
    if (st->magic != Z52_LIVE_PHOTO_MAGIC || !st->active) return (z52_audio_rec_t *)0;
    return &st->aud;
}

static void lp_shutter_mute_apply(z52_live_photo_state_t *st, int want_mute) {
    volatile uint32_t *vol = (volatile uint32_t *)(uintptr_t)FW_SHUTTER_VOL_VA;
    if (want_mute) {
        if (!st->shutter_muted) {
            st->saved_shutter_vol = *vol;
            *vol = 0u;
            st->shutter_muted = 1u;
        }
    } else if (st->shutter_muted) {
        *vol = st->saved_shutter_vol;
        st->shutter_muted = 0u;
    }
}

/* ---- Ring buffer borrow / release from PID 0x29 ---- */
static uint32_t lp_ring_total_bytes(void) {
    return Z52_LIVE_RING_BYTES + Z52_LIVE_FROZEN_BYTES + Z52_LIVE_AUX_BYTES +
           (Z52_LIVE_SNAP_SLOTS * Z52_LIVE_SNAP_SLOT_BYTES) + Z52_AUD_TOTAL_BUF_BYTES;
}

static uint8_t *lp_ring_base_va(const z52_live_photo_state_t *st) {
    uint64_t wb = z52_mem_to_cacheable(st->ring_pa, lp_ring_total_bytes());
    return (uint8_t *)(uintptr_t)(wb ? wb : st->ring_pa);
}

uint8_t *z52_lp_snap_slot_va(const z52_live_photo_state_t *st, uint32_t slot) {
    return lp_ring_base_va(st) + Z52_LIVE_RING_BYTES + Z52_LIVE_FROZEN_BYTES +
           Z52_LIVE_AUX_BYTES + (size_t)(slot % Z52_LIVE_SNAP_SLOTS) * Z52_LIVE_SNAP_SLOT_BYTES;
}

static uint8_t *lp_aud_buf_va(const z52_live_photo_state_t *st) {
    return lp_ring_base_va(st) + Z52_LIVE_RING_BYTES + Z52_LIVE_FROZEN_BYTES +
           Z52_LIVE_AUX_BYTES + (size_t)Z52_LIVE_SNAP_SLOTS * Z52_LIVE_SNAP_SLOT_BYTES;
}

static int16_t *lp_aud_frozen_va(const z52_live_photo_state_t *st) {
    return (int16_t *)(void *)(lp_aud_buf_va(st) + Z52_AUD_STAGE_BYTES + Z52_AUD_RING_BYTES);
}

static int lp_is_photo_imb_ready(void) {
    if (*(const volatile uint32_t *)(uintptr_t)FW_SHOOT_MODE_VA != 0u) return 0;
    if (*(const volatile uint32_t *)(uintptr_t)FW_STILL_IMB_LAYOUT_SEL_VA == FW_IMB_LAYOUT_HSFC) return 0;
    return fw_imb_pid_active(FW_IMB_PID_RAW_WORK) ? 1 : 0;
}

static int lp_ring_acquire(z52_live_photo_state_t *st) {
    if (st->ring_desc) return 0;
    if (!lp_is_photo_imb_ready()) return -1;
    uint32_t need = lp_ring_total_bytes();
    void *d = fw_imb_alloc(0x4C505247u /* "LPRG" */, FW_IMB_PID_RAW_WORK, need);
    if (!d) return -3;
    const uint64_t *rec = *(const uint64_t *const *)((const uint8_t *)d + 8u);
    if (!rec || (uint32_t)rec[1] < need) {
        fw_imb_free(d);
        return -4;
    }
    st->ring_desc = d;
    st->ring_pa = rec[0];
    st->ring_head = 0u;
    st->ring_byte_wr = 0u;
    st->frozen_count = 0u;
    st->frozen_ready = 0u;
    st->lv_mbox.worker_reading_slot = 0xFFFFFFFFu;
    st->lv_mbox.last_tap_us = 0ULL;
    return 0;
}

static void lp_ring_release(z52_live_photo_state_t *st) {
    if (st->ring_desc) {
        fw_imb_free(st->ring_desc);
        st->ring_desc = (void *)0;
    }
    st->ring_pa = 0ULL;
    st->ring_head = 0u;
    st->ring_byte_wr = 0u;
    st->frozen_count = 0u;
    st->frozen_ready = 0u;
    __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
    __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
    st->active = 0u;
}

/* Freeze [press - 1.5s .. press + 1.5s] starting at an IDR into the frozen arena. */
static int lp_freeze_window(z52_live_photo_state_t *st) {
    uint32_t head = st->ring_head;
    if (head < Z52_LIVE_MIN_FRAMES) return -1;
    uint32_t avail = (head < Z52_LIVE_RING_SLOTS) ? head : Z52_LIVE_RING_SLOTS;
    uint32_t oldest = head - avail;
    uint64_t want_start = (st->press_ts_us > Z52_LIVE_PRE_US) ? (st->press_ts_us - Z52_LIVE_PRE_US) : 0ULL;

    /* Find the latest IDR at or before want_start, or earliest IDR in ring */
    uint32_t start_idx = head;
    for (uint32_t i = oldest; i < head; i++) {
        const z52_lp_au_meta_t *m = &st->ring_meta[i % Z52_LIVE_RING_SLOTS];
        if (!(m->bytes_idr & Z52_LP_AU_IDR_BIT)) continue;
        if (start_idx == head || m->pts_us <= want_start) {
            start_idx = i;
        }
    }
    if (start_idx == head || (head - start_idx) < Z52_LIVE_MIN_FRAMES) return -2;

    uint8_t *ring_va = lp_ring_base_va(st);
    uint8_t *frz_va = ring_va + Z52_LIVE_RING_BYTES;
    uint32_t f_off = 0u, f_cnt = 0u;
    for (uint32_t i = start_idx; i < head && f_cnt < Z52_LIVE_RING_SLOTS; i++) {
        const z52_lp_au_meta_t *src = &st->ring_meta[i % Z52_LIVE_RING_SLOTS];
        uint32_t src_bytes = src->bytes_idr & Z52_LP_AU_LEN_MASK;
        if (f_off + src_bytes > Z52_LIVE_FROZEN_BYTES) break;
        z52_mem_copy64(frz_va + f_off, ring_va + src->off, src_bytes);
        st->frozen_meta[f_cnt].off = f_off;
        st->frozen_meta[f_cnt].bytes_idr = src->bytes_idr;
        st->frozen_meta[f_cnt].pts_us = src->pts_us;
        f_off += src_bytes;
        f_cnt++;
    }
    if (f_cnt < Z52_LIVE_MIN_FRAMES) return -3;
    st->frozen_count = f_cnt;
    st->frozen_press_us = st->press_ts_us;

    /* Freeze matching [first_pts_us .. last_pts_us] audio window if audio capture is running */
    st->frozen_aud_frames = 0u;
    st->frozen_aud_first_us = st->frozen_meta[0].pts_us;
    if (!st->audio_off && st->aud.phase == Z52_AUD_PHASE_RUNNING) {
        uint64_t v_beg = st->frozen_meta[0].pts_us;
        uint64_t v_end = st->frozen_meta[f_cnt - 1u].pts_us + 33333ULL;
        (void)z52_audio_rec_freeze_window(&st->aud, v_beg, v_end,
                                          lp_aud_frozen_va(st), Z52_AUD_FROZEN_MAX_FRAMES,
                                          &st->frozen_aud_frames, &st->frozen_aud_first_us);
    }
    st->frozen_ready = 1u;
    return 0;
}

static void lp_mux_ticket(z52_live_photo_state_t *st, uint32_t file_id) {
    char drive = 'A';
    char src_path[64];
    char digits[5];
    if (z52_lp_find_still_jpeg(st, file_id, &drive, src_path, digits) != 0) {
        st->last_err = (uint32_t)(-401);
        st->clips_failed++;
        return;
    }

    uint32_t mgen = z52_fs_mount_gen(drive);
    if ((mgen & 1u) == 0u) return;

    uint8_t *ring_va = lp_ring_base_va(st);
    uint8_t *frz_va = ring_va + Z52_LIVE_RING_BYTES;
    uint8_t *aux_va = frz_va + Z52_LIVE_FROZEN_BYTES;
    /* Place AU table in borrowed AUX memory (0..4 KiB), work_buf (4..256 KiB), io_buf (2 MiB) */
    z52_live_au_t *aus = (z52_live_au_t *)(void *)aux_va;
    uint8_t *work_buf = aux_va + (4u * 1024u);
    uint32_t work_bytes = Z52_LIVE_WORK_BYTES - (4u * 1024u);
    uint8_t *io_buf = aux_va + Z52_LIVE_WORK_BYTES;

    uint32_t cnt = st->frozen_count;
    if (cnt > Z52_LIVE_RING_SLOTS) cnt = Z52_LIVE_RING_SLOTS;
    for (uint32_t i = 0u; i < cnt; i++) {
        aus[i].data = frz_va + st->frozen_meta[i].off;
        aus[i].bytes = st->frozen_meta[i].bytes_idr & Z52_LP_AU_LEN_MASK;
        aus[i].pts_us = st->frozen_meta[i].pts_us;
        aus[i].is_idr = (st->frozen_meta[i].bytes_idr & Z52_LP_AU_IDR_BIT) ? 1u : 0u;
    }

    z52_live_pcm_t pcm_clip = {
        (st->frozen_aud_frames > 0u) ? lp_aud_frozen_va(st) : (const int16_t *)0,
        st->frozen_aud_frames,
        st->frozen_aud_first_us
    };
    const z52_live_pcm_t *pcm_ptr = (pcm_clip.frames > 0u) ? &pcm_clip : (const z52_live_pcm_t *)0;

    lp_fs_ctx_t fctx;
    z52_live_io_ops_t io;
    z52_lp_init_io_ops(&io, &fctx, st, drive, mgen);

    int ok = 1;
    uint64_t mux_t0 = z52_mem_now_us();
    uint32_t mode = st->mode;
    char dir_live[32];
    dir_live[0] = drive; dir_live[1] = ':'; dir_live[2] = '\\';
    z52_mem_copy64(dir_live + 3, "DCIM\\100LIVE_", 14u);
    (void)fw_fs_mkdir(dir_live);

    if (mode == Z52_LIVE_MODE_APPLE || mode == Z52_LIVE_MODE_BOTH) {
        char dst_jpg[48], dst_mov[48], uuid[37];
        z52_live_format_uuid(uuid, st->frozen_press_us ^ ((uint64_t)file_id << 32),
                             ((uint64_t)st->exposures << 32) | st->clips_saved);
        z52_mem_copy64(dst_jpg, dir_live, 16u);
        z52_mem_copy64(dst_jpg + 16, "\\LIVE", 5u);
        z52_mem_copy64(dst_jpg + 21, digits, 4u);
        z52_mem_copy64(dst_jpg + 25, ".JPG", 5u);

        z52_mem_copy64(dst_mov, dst_jpg, 26u);
        z52_mem_copy64(dst_mov + 26, "MOV", 4u);

        uint32_t orient = 1u;
        int jrc = z52_live_mux_apple_jpeg_copy(&io, src_path, dst_jpg, uuid,
                                               io_buf, Z52_LIVE_IO_BUF_BYTES, &orient);
        int mrc = (jrc == 0)
                      ? z52_live_mux_apple_mov(&io, dst_mov, aus, cnt, Z52_W5_WIDTH, Z52_W5_HEIGHT,
                                               orient, st->frozen_press_us, uuid, pcm_ptr,
                                               work_buf, work_bytes, io_buf, Z52_LIVE_IO_BUF_BYTES)
                      : jrc;
        if (mrc != 0) {
            if (jrc == 0) (void)fw_fs_unlink(dst_jpg);
            st->last_err = (jrc != 0) ? (uint32_t)(1000 - jrc) : (uint32_t)(2000 - mrc);
            ok = 0;
        }
    }

    if (ok && (mode == Z52_LIVE_MODE_ANDROID || mode == Z52_LIVE_MODE_BOTH)) {
        /* Store Android Motion Photo inside DCIM/100LIVE_/LVP_####.JPG (aligns with Z8:
         * keeps stock DCIM/NNNNCZ52/ folder 100% clean with zero duplicate JPEGs). */
        char dst_and[48];
        z52_mem_copy64(dst_and, dir_live, 16u);
        z52_mem_copy64(dst_and + 16, "\\LVP_", 5u);
        z52_mem_copy64(dst_and + 21, digits, 4u);
        z52_mem_copy64(dst_and + 25, ".JPG", 5u);
        int arc = z52_live_mux_android_jpeg(&io, src_path, dst_and, aus, cnt,
                                            Z52_W5_WIDTH, Z52_W5_HEIGHT,
                                            st->frozen_press_us, pcm_ptr,
                                            work_buf, work_bytes, io_buf, Z52_LIVE_IO_BUF_BYTES);
        if (arc != 0) {
            st->last_err = (uint32_t)(3000 - arc);
            ok = 0;
        }
    }

    st->last_mux_ms = (uint32_t)((z52_mem_now_us() - mux_t0) / 1000ULL);
    if (ok) st->clips_saved++;
    else st->clips_failed++;
}

/* Atomically cancel any pending mux job and wait until mux_task reaches MUX_IDLE.
 * Returns 1 iff mux_task is guaranteed idle (safe to release PID 0x29), 0 on timeout. */
static int lp_mux_cancel_and_drain(z52_live_photo_state_t *st, uint64_t max_wait_us) {
    __atomic_store_n(&st->mux_cancel, 1u, __ATOMIC_RELEASE);
    uint32_t exp = Z52_LIVE_MUX_PENDING;
    if (__atomic_compare_exchange_n(&st->mux_state, &exp, Z52_LIVE_MUX_IDLE, 0,
                                    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        st->frozen_ready = 0u;
        __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
        return 1;
    }
    uint64_t t0 = z52_mem_now_us();
    while (__atomic_load_n(&st->mux_state, __ATOMIC_ACQUIRE) != Z52_LIVE_MUX_IDLE &&
           (z52_mem_now_us() - t0) < max_wait_us) {
        fw_dly_tsk(2u);
    }
    return (__atomic_load_n(&st->mux_state, __ATOMIC_ACQUIRE) == Z52_LIVE_MUX_IDLE) ? 1 : 0;
}

static void lp_stop_audio_wait(z52_live_photo_state_t *st, uint64_t max_wait_us) {
    if (st->aud.phase == Z52_AUD_PHASE_IDLE) return;
    uint64_t t0 = z52_mem_now_us();
    while (z52_audio_rec_stop(&st->aud) != 0 && (z52_mem_now_us() - t0) < max_wait_us) {
        fw_dly_tsk(2u);
    }
}

static void lp_worker_step_capture(z52_live_photo_state_t *st, uint64_t now) {
    uint32_t cstate = __atomic_load_n(&st->capture_state, __ATOMIC_ACQUIRE);
    if (cstate == Z52_LIVE_CAP_POST) {
        if (now - st->press_ts_us >= Z52_LIVE_POST_US &&
            __atomic_load_n(&st->mux_state, __ATOMIC_ACQUIRE) == Z52_LIVE_MUX_IDLE) {
            if (lp_freeze_window(st) == 0) {
                __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_READY, __ATOMIC_RELEASE);
                cstate = Z52_LIVE_CAP_READY;
            } else {
                __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
                __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
                return;
            }
        }
    }
    if (cstate == Z52_LIVE_CAP_READY) {
        uint32_t fid = __atomic_load_n(&st->capture_file_id, __ATOMIC_ACQUIRE);
        if (fid != 0u) {
            __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_MUXING, __ATOMIC_RELEASE);
            if (st->mux_task_id > 0) {
                /* Publish fid & clear cancel BEFORE atomic MUX_PENDING handoff */
                st->mux_job_fid = fid;
                __atomic_store_n(&st->mux_cancel, 0u, __ATOMIC_RELEASE);
                __atomic_store_n(&st->mux_state, Z52_LIVE_MUX_PENDING, __ATOMIC_RELEASE);
            } else {
                __atomic_store_n(&st->mux_cancel, 0u, __ATOMIC_RELEASE);
                lp_mux_ticket(st, fid);
                st->frozen_ready = 0u;
                __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
                __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
            }
        } else if (now - st->press_ts_us >= Z52_LIVE_JPG_WAIT_US) {
            /* RAW-only or failed JPEG write: drop frozen clip and return cleanly to IDLE */
            st->raw_only_expired++;
            st->frozen_ready = 0u;
            __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
        }
    }
}

static void lp_mux_entry(uint64_t exinf) {
    z52_live_photo_state_t *st = (z52_live_photo_state_t *)(uintptr_t)exinf;
    for (;;) {
        uint32_t exp = Z52_LIVE_MUX_PENDING;
        if (!__atomic_compare_exchange_n(&st->mux_state, &exp, Z52_LIVE_MUX_RUNNING, 0,
                                         __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            fw_dly_tsk(5u);
            continue;
        }
        uint32_t fid = st->mux_job_fid;
        if (fid != 0u &&
            !__atomic_load_n(&st->release_req, __ATOMIC_ACQUIRE) &&
            !__atomic_load_n(&st->mux_cancel, __ATOMIC_ACQUIRE) &&
            st->ring_pa != 0ULL && st->frozen_ready) {
            lp_mux_ticket(st, fid);
        }
        st->frozen_ready = 0u;
        st->mux_job_fid = 0u;
        __atomic_store_n(&st->capture_file_id, 0u, __ATOMIC_RELEASE);
        __atomic_store_n(&st->capture_state, Z52_LIVE_CAP_IDLE, __ATOMIC_RELEASE);
        __atomic_store_n(&st->mux_state, Z52_LIVE_MUX_IDLE, __ATOMIC_RELEASE);
        fw_dly_tsk(5u);
    }
}

static void lp_stop_all_worker(z52_live_photo_state_t *st) {
    lp_shutter_mute_apply(st, 0);
    /* Strictly drain mux_task before ever releasing PID 0x29 ring_desc (zero UAF) */
    int mux_idle = lp_mux_cancel_and_drain(st, 3000000ULL);
    lp_stop_audio_wait(st, 400000ULL);
    if (mux_idle && (st->active || st->ring_desc || st->w5.magic)) {
        z52_w5_close(&st->w5);
        lp_ring_release(st);
    }
}

/* ---- Background RTOS worker task (realtime Wave5 + audio capture, preemptible) ---- */
static void lp_worker_entry(uint64_t exinf) {
    z52_live_photo_state_t *st = (z52_live_photo_state_t *)(uintptr_t)exinf;
    uint32_t last_seq = 0u;
    for (;;) {
        if (__atomic_load_n(&st->release_req, __ATOMIC_ACQUIRE) ||
            st->mode == Z52_LIVE_MODE_OFF ||
            !z52_feature_enabled(Z52_FEAT_LIVE_PHOTO)) {
            lp_stop_all_worker(st);
            __atomic_store_n(&st->worker_busy, 0u, __ATOMIC_RELEASE);
            fw_dly_tsk(20u);
            continue;
        }

        /* Only operate in Photo mode (non-HSFC+ IMB layout with PID 0x29 active) & SD mounted */
        if (!lp_is_photo_imb_ready() || !z52_fs_is_mounted() ||
            (st->preempt_until_us != 0ULL && z52_mem_now_us() < st->preempt_until_us)) {
            lp_stop_all_worker(st);
            fw_dly_tsk(25u);
            continue;
        }

        __atomic_store_n(&st->worker_busy, 1u, __ATOMIC_RELEASE);

        if (!st->active) {
            int rrc = lp_ring_acquire(st);
            int wrc = (rrc == 0) ? z52_w5_open(&st->w5) : 0;
            if (rrc == 0 && wrc == 0) {
                z52_audio_rec_init(&st->aud, lp_aud_buf_va(st), 0u);
                st->active = 1u;
                st->last_idr_us = 0ULL;
                st->last_err = 0u;
            } else {
                st->last_err = (rrc != 0) ? (uint32_t)(rrc - 100) : (uint32_t)(wrc - 200);
                lp_ring_release(st);
                __atomic_store_n(&st->worker_busy, 0u, __ATOMIC_RELEASE);
                fw_dly_tsk(100u);
                continue;
            }
        }

        /* 0. Manage 48 kHz stereo audio capture & shutter mute */
        if (!st->audio_off) {
            if (st->aud.phase == Z52_AUD_PHASE_IDLE) {
                (void)z52_audio_rec_start(&st->aud);
            }
            z52_audio_rec_poll(&st->aud);
            /* If WM8962/I2S was powered down across standby/warm-wake, R21/R22 alone
             * cannot wake it: after 1.0 s (20 blocks) of literal all-zero PCM, cleanly
             * stop & restart SoundTest capture to re-power codec + mic bias + I2S. */
            if (st->aud.phase == Z52_AUD_PHASE_RUNNING && st->aud.zero_blocks >= 20u &&
                __atomic_load_n(&st->capture_state, __ATOMIC_ACQUIRE) == Z52_LIVE_CAP_IDLE) {
                lp_stop_audio_wait(st, 400000ULL);
                st->aud.zero_blocks = 0u;
            }
            lp_shutter_mute_apply(st, (!st->shutter_mute_off && st->aud.phase == Z52_AUD_PHASE_RUNNING) ? 1 : 0);
        } else {
            lp_shutter_mute_apply(st, 0);
            if (st->aud.phase != Z52_AUD_PHASE_IDLE) {
                (void)z52_audio_rec_stop(&st->aud);
            }
        }

        /* 1. Encode latest tear-free snapshot from ping-pong buffer if new */
        uint32_t seq = __atomic_load_n(&st->lv_mbox.seq, __ATOMIC_ACQUIRE);
        if (seq != last_seq && st->lv_mbox.y_va && st->lv_mbox.uv_va) {
            uint32_t slot = st->lv_mbox.snap_slot;
            __atomic_store_n(&st->lv_mbox.worker_reading_slot, slot, __ATOMIC_RELEASE);
            z52_lp_lv_mbox_t snap = st->lv_mbox;
            if (__atomic_load_n(&st->lv_mbox.seq, __ATOMIC_ACQUIRE) == seq && snap.snap_slot == slot) {
                last_seq = seq;
                uint64_t now = z52_mem_now_us();
                int force_idr = (st->last_idr_us == 0ULL || (now - st->last_idr_us) >= Z52_LIVE_IDR_PERIOD_US) ? 1 : 0;

                if (st->ring_byte_wr + (512u * 1024u) > Z52_LIVE_RING_BYTES) {
                    st->ring_byte_wr = 0u;
                }
                uint8_t *dst_au = lp_ring_base_va(st) + st->ring_byte_wr;
                uint32_t au_bytes = 0u;
                int is_idr = 0;
                int erc = z52_w5_encode_nv(&st->w5,
                                           (const uint8_t *)(uintptr_t)snap.y_va,
                                           (const uint8_t *)(uintptr_t)snap.uv_va,
                                           snap.width, snap.height,
                                           snap.y_stride, snap.uv_stride,
                                           (int)snap.is_nv12, force_idr,
                                           dst_au, 512u * 1024u,
                                           &au_bytes, &is_idr);
                if (erc == 0 && au_bytes > 0u) {
                    uint32_t idx = st->ring_head % Z52_LIVE_RING_SLOTS;
                    st->ring_meta[idx].off = st->ring_byte_wr;
                    st->ring_meta[idx].bytes_idr = (au_bytes & Z52_LP_AU_LEN_MASK) |
                                                   (is_idr ? Z52_LP_AU_IDR_BIT : 0u);
                    st->ring_meta[idx].pts_us = now;
                    st->ring_byte_wr = (st->ring_byte_wr + au_bytes + 63u) & ~63u;
                    st->ring_head++;
                    if (is_idr) st->last_idr_us = now;
                } else if (erc != 0) {
                    st->last_err = (uint32_t)(erc - 300);
                }
            }
            __atomic_store_n(&st->lv_mbox.worker_reading_slot, 0xFFFFFFFFu, __ATOMIC_RELEASE);
        }

        /* 2 & 3. Advance single-flight post-roll freeze, JPEG pairing & async mux */
        lp_worker_step_capture(st, z52_mem_now_us());

        __atomic_store_n(&st->worker_busy, 0u, __ATOMIC_RELEASE);
        /* Always yield >= 2 ms so Core 3 AF / LiveView never starves during half-press */
        fw_dly_tsk((__atomic_load_n(&st->lv_mbox.seq, __ATOMIC_ACQUIRE) != last_seq) ? 2u : 4u);
    }
}

void z52_lp_ensure_worker(z52_live_photo_state_t *st) {
    if (st->task_started) return;
    fw_rtos_task_attr_t ctsk;
    /* 1. Spawn low-priority async AAC-LC + SD mux task (pri 185, 4 KiB stack) */
    z52_mem_zero(&ctsk, (uint32_t)sizeof(ctsk));
    ctsk.exinf = (uint64_t)(uintptr_t)st;
    ctsk.entry = (uint64_t)(uintptr_t)lp_mux_entry;
    ctsk.prio = 185u;
    ctsk.stack_bytes = Z52_LIVE_MUX_STACK_SZ;
    ctsk.stack = (uint64_t)(uintptr_t)st->mux_stack;
    ctsk.processor = 3u;
    ctsk.affinity = -1;
    int32_t mtid = fw_cre_tsk(&ctsk);
    if (mtid > 0 && fw_sta_tsk(mtid, (uint64_t)(uintptr_t)st) == 0) {
        st->mux_task_id = mtid;
    }
    /* 2. Spawn realtime Wave5 + audio capture task (pri 180, 4.75 KiB stack) */
    z52_mem_zero(&ctsk, (uint32_t)sizeof(ctsk));
    ctsk.exinf = (uint64_t)(uintptr_t)st;
    ctsk.entry = (uint64_t)(uintptr_t)lp_worker_entry;
    ctsk.prio = 180u;
    ctsk.stack_bytes = Z52_LIVE_CAP_STACK_SZ;
    ctsk.stack = (uint64_t)(uintptr_t)st->cap_stack;
    ctsk.processor = 3u;
    ctsk.affinity = -1;
    int32_t tid = fw_cre_tsk(&ctsk);
    if (tid > 0 && fw_sta_tsk(tid, (uint64_t)(uintptr_t)st) == 0) {
        st->task_id = tid;
        st->task_started = 1u;
    }
}

/* ---- Shared preemption routine (Slot 10 audio_post, Slot 14 w5_bringup, Slot 46 imb_layout_check) ---- */
void z52_lp_preempt_all(z52_live_photo_state_t *st) {
    if (!st->active && !st->ring_desc && !st->w5.magic && st->aud.phase == Z52_AUD_PHASE_IDLE) return;
    __atomic_store_n(&st->release_req, 1u, __ATOMIC_RELEASE);
    z52_audio_rec_abort_irq(&st->aud);
    lp_shutter_mute_apply(st, 0);
    st->preempt_count++;
    z52_w5_preempt(&st->w5);
    int mux_idle = lp_mux_cancel_and_drain(st, 1500000ULL);
    uint64_t t0 = z52_mem_now_us();
    while (__atomic_load_n(&st->worker_busy, __ATOMIC_ACQUIRE) != 0u &&
           (z52_mem_now_us() - t0) < 1500000ULL) {
        fw_dly_tsk(2u);
    }
    /* Never free PID 0x29 ring_desc unless BOTH cap_task and mux_task are provably idle */
    if (mux_idle && __atomic_load_n(&st->worker_busy, __ATOMIC_ACQUIRE) == 0u) {
        lp_ring_release(st);
    }
    st->preempt_until_us = z52_mem_now_us() + 2000000ULL;
    __atomic_store_n(&st->release_req, 0u, __ATOMIC_RELEASE);
}
