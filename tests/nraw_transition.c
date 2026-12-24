/* Host simulation of synchronous pipeline queries inside Nikon's FSFR OK. */
#include <assert.h>
#include <sys/mman.h>
#include "nraw_opengate.c"
#include "nraw_menu.c"
#include "nraw_hooks.c"
static void idle_ticks(unsigned n) {
    while (n--) z52_nraw_opengate_tick();
}
static void ui_restore_ticks(unsigned n) {
    uint64_t ui_regs[32];
    while (n--) {
        for (unsigned i = 0; i < 32; i++) ui_regs[i] = 0;
        z52_og_ui_restore_before(ui_regs);
        assert(ui_regs[30] == 0); /* never set b_cond_skip skip flag */
    }
}
static unsigned restore_calls;
uint32_t fw_prop_get(uint32_t prop_id) { (void)prop_id; return 0u; }
void fw_prop_set(uint32_t prop_id, uint32_t val) { (void)prop_id; (void)val; }
uint32_t fw_prop_set_batch(const uint32_t *keys, const uint32_t *vals, uint32_t n) {
    assert(n == 2 && keys[0] == FW_PROP_NRAW_SIZE && keys[1] == FW_PROP_NRAW_RATE);
    assert(vals[0] == 6 && vals[1] == rd32(FW_OG_NRAW_RATE_VA));
    restore_calls++;
    wr32(FW_OG_NRAW_SIZE_VA, vals[0]);
    return 0;
}

static unsigned expected, size, saves, confirmations;
static const uint64_t old_ctx = FW_MMU_SYS_PA_BASE + 4096;
static const uint64_t new_ctx = FW_MMU_SYS_PA_BASE + 8192;
static unsigned compare(unsigned stock) {
    uint64_t regs[8] = {old_ctx, new_ctx};
    z52_og_compare_before(regs);
    regs[0] = stock;
    regs[1] = 0;
    z52_og_compare_after(regs);
    return regs[0];
}
static void check_header(unsigned kind) {
    uint64_t b = FW_MMU_SYS_PA_BASE + 0x10000;
    /* A 1024-byte header for a larger NRAW box, including an unaligned IFD. */
    const unsigned char header[] = {
        0,37,96,0, 'N','R','A','W', 0,0,0,12, 'N','R','F','M','0','1','0','0',
        0,0,0,73, 'N','R','F','H',
        0,0,0,17, 'N','R','M','T', 1,16,1,1, 0,0,0,13,82,
        0,0,0,17, 'N','R','M','T', 1,144,0,11, 0,6,6,4,4,
        0,0,0,31, 'N','R','M','T', 2,0,0,1, 0,'I','I',
        69,0,3,0,4,0,0,0, 6,0,4,0,160,23,74,13,
    };
    for (unsigned i = 0; i < sizeof(header); i++) wr8(b+i, header[i]);
    if (kind == 4) {
        wr8(b+43,8); wr8(b+44,228);
        wr8(b+58,4); wr8(b+59,4);
        wle16_u(b+85,4); wle16_u(b+89,4032); wle16_u(b+91,2268);
    }
    assert(!og_nraw_header_fix(b, 10-kind));
    wr8(b+23,74);
    assert(!og_nraw_header_fix(b,kind));
    wr8(b+23,73);
    assert(og_nraw_header_fix(b,kind) == kind);
    assert(rbe32(b) == 0x256000);
    assert(rbe32(b+41) == (kind == 4 ? 2692 : 4040));
    assert(rle16_u(b+91) == (kind == 4 ? 2688 : 4032));
    assert(rd8(b+58) == (kind == 4 ? 4 : 6) && rd8(b+59) == (kind == 4 ? 4 : 6));
    assert(rd8(b+60) == (kind == 4 ? 2 : 4) && rd8(b+61) == (kind == 4 ? 2 : 4));
    assert(rle16_u(b+85) == (kind == 4 ? 4 : 6) && rle16_u(b+87) == (kind == 4 ? 2 : 4));
}

static void apply(void) {
    uint64_t regs[8] = {new_ctx};
    z52_og_apply_before(regs);
}
static int interleave_restore;
int z52_feature_enabled(uint32_t bit) {
    /* A second caller passes the fast check before the first claims the request. */
    if (interleave_restore && bit == Z52_FEAT_OPENGATE_NRAW) {
        interleave_restore = 0;
        og_restore_once(z52_nraw_og_state());
    }
    return bit != 0;
}
void z52_gate_arm_from_menu(void) {}
int z52_persist_read_raw(uint16_t *out) {
    return z52_persist_decode_word(rd32(FW_PERSIST_WORD_VA), out);
}
void fw_save_settings(void) {
    assert(!z52_nraw_og_state()->pending_format);
    saves++;
}
void fw_fsfr_ok(void *nav) {
    assert(nav);
    confirmations++;
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    unsigned previous = st->applied_format;
    unsigned old_size = rd32(FW_OG_NRAW_SIZE_VA);
    for (unsigned i = 0; i < 2; ++i) {
        z52_nraw_opengate_tick();
        assert(og_effective_format(st) == previous);
        assert(rd16(FW_OG_NRAW_FX_DIMS_VA + 6) == (previous >= 2 ? 6048 : 4032));
        wr32(FW_OG_NRAW_SIZE_VA, size);
    }
    unsigned open = expected == 1 || expected == 3;
    uint64_t mask[29] = {[8] = 123, [24] = 0x11};
    wr32(FW_UI_SW1_VA, FW_UI_SW1_RELEASE_MODE);
    z52_og_view_mask_before(mask);
    assert(mask[24] == 0x11);
    wr32(FW_UI_SW1_VA, 0);
    z52_og_view_mask_before(mask);
    assert(mask[8] == 123 && mask[24] == (open != st->window_og ? 0x19 : 0x11));
    for (unsigned dev = 0; dev <= 2; ++dev) {
        uint64_t view[8] = {dev, 1};
        z52_og_window_before(view);
        assert(view[1] == (expected != 1 && expected != 3));
    }
    mask[24] = 0;
    z52_og_view_mask_before(mask);
    assert(mask[24] == 0);
    /* External HDMI output (dev 4..8) must remain untouched. */
    uint64_t ext_view[8] = {6, 1};
    z52_og_window_before(ext_view);
    assert(ext_view[1] == 1);
    wr32(old_ctx + 0x37c, old_size);
    wr32(new_ctx + 0x37c, size);
    assert(compare(1) == 1);
    wr32(FW_OG_LV_MODE_VA, 7);
    assert(compare(0) == 0);
    wr32(FW_OG_LV_MODE_VA, 0);
    wr32(FW_UI_SW1_VA, FW_UI_SW1_RELEASE_MODE);
    assert(compare(0) == 0 && compare(1) == 1);
    wr32(FW_UI_SW1_VA, 0);
    assert(compare(0) == (old_size == size && previous != expected));
    assert(compare(0) == 0);
    apply();
    assert(st->applied_format == expected && !st->og_sync_foreign);
    uint64_t sps = new_ctx + 0x900;
    const unsigned char stock[] = {
        0x67,0x64,0,0x2a,0xac,0xd3,1,0xe0,8,0x9f,0x96,0x6e,2,2,2,0x80,
        0,1,0xf4,0x80,0,0x75,0x30,0x42
    };
    for (unsigned i=0; i<24; i++) wr8(sps+i,stock[i]);
    uint64_t copy[8] = {sps+32,sps,24};
    z52_og_proxy_sps_before(copy);
    assert(copy[0] == sps+32 && copy[2] == 24 && (copy[1] != sps) == open);
    if (open) assert(rbe32(copy[1]+12) == 0x001b0020);
    copy[1] = sps;
    wr8(sps+23,0);
    z52_og_proxy_sps_before(copy);
    assert(copy[1] == sps);
    if (size != 5) {
        uint64_t request = new_ctx + 0x800, out = request + 32;
        z52_nraw_rate_row_t *row = (void *)out;
        for (unsigned normal = 0; normal <= 1; normal++) {
            uint64_t args[8] = {request, out};
            wr32(request + 12, normal);
            z52_nraw_rate_row_before(args);
            args[1] = 0;
            *row = (z52_nraw_rate_row_t){size == 6 ? 6060 : 4040, size == 6 ? 3410 : 2276,
                                          30000,1001,1,968000000};
            z52_nraw_rate_row_after(args);
            assert(row->height == (expected == 3 ? 4040 : expected == 2 ? 3410 :
                                   expected == 1 ? 2692 : 2276));
            assert(row->width == (size == 6 ? 6060 : 4040));
        }
    }
    assert(rd16(FW_OG_NRAW_FX_DIMS_VA + 6) == (expected >= 2 ? 6048 : 4032));
    assert(rd16(FW_OG_REC4_VA + 2) == (expected == 1 ? 4038 : 3432));
    assert(rd16(FW_OG_REC6_VA + 2) == 3432);
    assert(compare(0) == 0);
}
static void check_settings(void) {
    uint64_t image = new_ctx + 4096, hdr = image + 64;
    uint64_t *table = (uint64_t *)(uintptr_t)FW_OG_SETTINGS_TABLE;
    *(uint64_t *)image = FW_OG_SETTINGS_BASE;
    wr32(image+8, FW_OG_SETTINGS_LEN);
    wr32(hdr, FW_OG_SETTINGS_COUNT);
    *(uint64_t *)(hdr+8) = FW_OG_SETTINGS_TABLE;
    table += 3*FW_OG_BANK_FIRST;
    for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
        table[3*i] = FW_OG_BANK_BASE + i*FW_OG_BANK_BYTES;
        table[3*i+1] = FW_OG_BANK_BYTES;
        wr32(table[3*i]+4*OG_SIZE, i == 1 ? 5 : 6);
    }
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    wr32(FW_OG_POWER_STATE_VA, 1); /* RUNNING */
    for (unsigned fmt = 1; fmt <= 3; fmt++) for (unsigned rate = 6; rate <= 8; rate++) {
        for (unsigned i = 0; i < FW_OG_BANK_COUNT; i++) {
            wr32(table[3*i]+4*OG_SIZE, i == 1 ? 5 : 6);
        }
        unsigned sz = fmt == 1 ? 4 : 6;
        wr32(FW_OG_NRAW_SIZE_VA, sz);
        wr32(FW_OG_NRAW_RATE_VA, rate);
        wr32(FW_PERSIST_WORD_VA, z52_persist_encode_word(0x59, fmt << 10));
        wr32(FW_PERSIST_WORD2_VA, z52_persist_encode_word(0x42, 0x87));
        uint64_t args[] = {16, image, hdr};
        table[16]--;
        z52_og_settings_before(args);
        assert(args[2] == hdr);
        table[16]++;
        z52_og_settings_before(args);
        assert(args[2] != hdr && args[1] == image);
        uint64_t *blocks = (uint64_t *)rd64(args[2]+8) + 3*FW_OG_BANK_FIRST;
        assert(blocks[3] == table[3] && blocks[15] != table[15]);
        assert(rd32(blocks[15]+4*OG_SIZE) == 4);
        assert(rd32(FW_OG_NRAW_SIZE_VA) == sz && table[0] == FW_OG_BANK_BASE);
        uint32_t *bank = (uint32_t *)blocks[0];
        assert(bank[OG_SIZE] == 4 && bank[OG_RATE] == rate);
        assert((bank[OG_RESTORE] & 0xffff) == 0x8742);
        wr32(FW_OG_NRAW_SIZE_VA, 4);
        unsigned before = restore_calls;
        for (unsigned bad = 2; ; bad--) {
            wr32(FW_PERSIST_WORD2_VA, bank[OG_RESTORE] ^ (bad == 2 ? 1u<<24 : 0));
            wr32(FW_OG_NRAW_RATE_VA, bad == 1 ? 5 : rate);
            st->magic = 0;
            z52_nraw_opengate_init();
            wr32(FW_OG_SHOOT_MODE_VA, 1);
            wr32(FW_OG_VIDEO_FILE_TYPE_VA, 2);
            ui_restore_ticks(1);
            assert(!st->restore_checked);
            wr32(FW_OG_VIDEO_FILE_TYPE_VA, 6);
            wr32(FW_OG_LV_MODE_VA, 7);
            ui_restore_ticks(1);
            assert(!st->restore_checked);
            wr32(FW_OG_LV_MODE_VA, 0);
            /* Non-UI pipeline ticks must never invoke fw_prop_set_batch or fw_save_settings. */
            idle_ticks(8);
            assert(!st->restore_checked && restore_calls == before);
            /* Shutdown / resuming power states must block UI restore too. */
            wr32(FW_OG_POWER_STATE_VA, FW_OG_POWER_SHUTDOWN);
            ui_restore_ticks(2);
            assert(!st->restore_checked && restore_calls == before);
            wr32(FW_OG_POWER_STATE_VA, 3);
            ui_restore_ticks(2);
            assert(!st->restore_checked && restore_calls == before);
            wr32(FW_OG_POWER_STATE_VA, 1);
            /* Photo boot with a saved video choice must leave the property
             * bus idle and keep restoration pending through repeated ticks. */
            wr32(FW_OG_SHOOT_MODE_VA, 0);
            unsigned saved = saves;
            for (unsigned i = 0; i < 4; i++) { z52_nraw_opengate_tick(); ui_restore_ticks(1); }
            assert(restore_calls == before && saves == saved);
            assert(!st->restore_checked && rd32(FW_OG_NRAW_SIZE_VA) == 4);
            wr32(FW_OG_SHOOT_MODE_VA, 1);
            wr32(FW_UI_SW1_VA, FW_UI_SW1_RELEASE_MODE);
            ui_restore_ticks(30);
            assert(!st->restore_checked && restore_calls == before);
            wr32(FW_UI_SW1_VA, 0);
            wr32(FW_STILL_MOVIE_REC_STATE_VA, 2);
            ui_restore_ticks(25);
            assert(!st->restore_checked && restore_calls == before);
            wr32(FW_STILL_MOVIE_REC_STATE_VA, 0);
            interleave_restore = 1;
            og_restore_once(st);
            assert(!interleave_restore && saves == saved);
            ui_restore_ticks(2);
            if (!bad) break;
            assert(!st->restore_checked && restore_calls == before);
        }
        assert(restore_calls == before + (fmt >= 2));
        assert(rd32(FW_OG_NRAW_SIZE_VA) == sz);
        if (fmt >= 2) {
            /* Shutdown (power_state == 2) normalizes live bank in-place and passes
             * stock hdr untouched so aborted-shutdown quick restart resumes at size=4. */
            unsigned unchanged = saves;
            wr32(FW_OG_SHOOT_MODE_VA, 0);
            wr32(FW_OG_POWER_STATE_VA, FW_OG_POWER_SHUTDOWN);
            uint64_t sd_args[] = {16, image, hdr};
            z52_og_settings_before(sd_args);
            assert(sd_args[2] == hdr); /* 100% stock save, no shadow table */
            assert(rd32(FW_OG_NRAW_SIZE_VA) == 4);
            assert(!st->restore_checked);
            /* Aborted shutdown resumes in Photo mode: size stays 4, no prop/save calls. */
            wr32(FW_OG_POWER_STATE_VA, 1);
            idle_ticks(10);
            ui_restore_ticks(10);
            assert(!st->restore_checked && rd32(FW_OG_NRAW_SIZE_VA) == 4);
            assert(saves == unchanged && restore_calls == before + 1);
            /* Switching back to Video restores 6K cleanly via UI hook (not pipeline tick). */
            wr32(FW_OG_SHOOT_MODE_VA, 1);
            idle_ticks(10);
            assert(!st->restore_checked && restore_calls == before + 1);
            wr32(FW_UI_SW1_VA, FW_UI_SW1_RELEASE_MODE);
            ui_restore_ticks(10);
            assert(!st->restore_checked && restore_calls == before + 1);
            wr32(FW_UI_SW1_VA, 0);
            wr32(FW_OG_NRAW_RATE_VA, 5);
            ui_restore_ticks(1);
            assert(!st->restore_checked && restore_calls == before + 1);
            wr32(FW_OG_NRAW_RATE_VA, rate);
            ui_restore_ticks(1);
            assert(st->restore_checked && rd32(FW_OG_NRAW_SIZE_VA) == 6);
            assert(restore_calls == before + 2 && saves == unchanged);
        }
    }
    wr32(FW_OG_POWER_STATE_VA, 1);
    wr32(FW_PERSIST_WORD_VA, 0x59);
    st->magic = 0;
    z52_nraw_opengate_init();
    wr32(FW_OG_SHOOT_MODE_VA, 0); /* legacy size 6 migration via UI hook */
    unsigned initial = saves;
    idle_ticks(5);
    assert(saves == initial); /* non-UI tick never calls fw_save_settings */
    ui_restore_ticks(1);
    assert(saves == initial + 1);
}

static void check_size_tails(void) {
    volatile z52_nraw_opengate_state_t *st = z52_nraw_og_state();
    wr32(FW_OG_SHOOT_MODE_VA, 1);
    wr32(FW_OG_VIDEO_FILE_TYPE_VA, Z52_VIDEO_FILE_TYPE_NRAW);

    /* 6K OpenGate: 3840x2560 output, 5760x3840 intermediate (zero 16:9 Y-offset in 0x4102F86C). */
    st->applied_format = Z52_NRAW_FMT_6K_3_2_OG;
    uint64_t r6[29] = {0};
    r6[1] = 3240; r6[2] = 2160; r6[3] = 3240; r6[14] = 14; r6[16] = 3402; r6[17] = 5760; r6[20] = 3432;
    z52_og_size_6k_tail(r6);
    assert(r6[20] == 4040 && r6[14] == 4 && r6[16] == 4032);
    assert(r6[2] == 2560 && r6[1] == 3840 && r6[3] == 3840);
    assert((3840u * 2u) / 3u == r6[2]);

    /* 6K OpenGate with e-VR intermediate width (4640 -> 3598). */
    r6[1] = 3034; r6[2] = 2160; r6[3] = 3034; r6[17] = 4640;
    z52_og_size_6k_tail(r6);
    assert(r6[2] == 2560 && r6[1] == 3598 && r6[3] == 3598);

    /* 6K 16:9 must leave all registers untouched. */
    st->applied_format = Z52_NRAW_FMT_6K_16_9;
    r6[1] = 3240; r6[2] = 2160; r6[3] = 3240; r6[14] = 14; r6[16] = 3402; r6[17] = 5760; r6[20] = 3432;
    z52_og_size_6k_tail(r6);
    assert(r6[20] == 3432 && r6[14] == 14 && r6[16] == 3402 && r6[2] == 2160 && r6[1] == 3240 && r6[3] == 3240);

    /* 4K OpenGate: 1920x1280 output/intermediate (zero 16:9 Y-offset in 0x4102F86C). */
    st->applied_format = Z52_NRAW_FMT_4K_3_2_OG;
    uint64_t r4[29] = {0};
    r4[1] = 1080; r4[2] = 1080; r4[3] = 1080; r4[16] = 2268; r4[20] = 2288; r4[23] = 3432;
    z52_og_size_4k_tail(r4);
    assert(r4[23] == 4040 && r4[20] == 2692 && r4[16] == 2688);
    assert(r4[2] == 1280 && r4[1] == 1280 && r4[3] == 1280);
    assert((1920u * 2u) / 3u == r4[2]);

    /* 4K 16:9 must leave all registers untouched. */
    st->applied_format = Z52_NRAW_FMT_4K_16_9;
    r4[1] = 1080; r4[2] = 1080; r4[3] = 1080; r4[16] = 2268; r4[20] = 2288; r4[23] = 3432;
    z52_og_size_4k_tail(r4);
    assert(r4[23] == 3432 && r4[20] == 2288 && r4[16] == 2268 && r4[2] == 1080 && r4[1] == 1080 && r4[3] == 1080);
}

int main(void) {
    void *base = (void *)(uintptr_t)FW_MMU_SYS_PA_BASE;
    assert(mmap(base, 0x20000000, PROT_READ | PROT_WRITE,
                MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0) == base);
    check_header(4);
    check_header(6);
    wr32(FW_OG_SHOOT_MODE_VA, 1);
    wr32(FW_OG_VIDEO_FILE_TYPE_VA, 6);
    wr32(FW_OG_NRAW_SIZE_VA, 4);
    wr32(FW_OG_NRAW_RATE_VA, 6);
    wr32(old_ctx, 1);
    wr32(new_ctx, 1);
    wr32(new_ctx + 8, 2);
    wr32(old_ctx + 0x380, 6);
    wr32(new_ctx + 0x380, 6);
    wr32(old_ctx + 0x38c, 6);
    wr32(new_ctx + 0x38c, 6);
    wr32(new_ctx + 0x37c, 4);
    wr32(FW_PERSIST_WORD_VA, 0x59);
    wr16(FW_OG_NRAW_FX_DIMS_VA + 6, 4032);
    wr16(FW_OG_RAW_ROWS_VA, 3432);
    wr16(FW_OG_READOUT_ROWS_VA, 3432);
    wr16(FW_OG_SZ_RECT_ROWS_VA, 3432);
    wr16(FW_OG_ACTIVE_ROWS_VA, 3402);
    wr16(FW_OG_SZ_6K_TOP_VA, 14);
    wr16(FW_OG_SZ_6K_ROWS_VA, 3402);
    wr16(FW_OG_SZ_4K_TOP_VA, 10);
    wr16(FW_OG_REC4_VA + 2, 3432);
    wr16(FW_OG_REC4_VA + 0x19e, 3432);
    wr16(FW_OG_REC4_VA + 0x1f4, 2288);
    wr16(FW_OG_REC6_VA + 2, 3432);
    uint16_t window[64] = {0};
    struct z52_nav nav = {.window = window};
    const unsigned cases[][3] = {{82,1,4},{87,0,4},{75,2,6},{70,3,6},{84,1,4},{77,2,6},{87,0,4},{72,3,6},{95,0,5}};
    for (unsigned i = 0; i < sizeof(cases)/sizeof(*cases); i++) {
        window[0x32/2] = cases[i][0];
        expected = cases[i][1];
        size = cases[i][2];
        z52_fsfr_pick_nraw(&nav);
        assert(confirmations == i+1 && saves == i+1);
        assert(rd8(FW_PERSIST_WORD_VA) == 0x59);
        assert(og_effective_format(z52_nraw_og_state()) == expected);
        assert(z52_persist2_get_field(Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0)
               == og_restore_tag(expected, 6));
        if (expected == 3) wr16(FW_OG_REC6_VA + 2, 4040); /* simulate live REC6 */
    }
    assert(z52_nraw_og_state()->replan_requests == 3);
    wr32(FW_PERSIST_WORD2_VA, z52_persist_encode_word(0x42, 0x87));
    wr32(FW_OG_NRAW_SIZE_VA, 6);
    z52_nraw_format_menu_pick(3);
    unsigned prior = saves;
    wr32(FW_OG_NRAW_RATE_VA, 7);
    z52_nraw_format_menu_pick(3);
    z52_nraw_format_menu_pick(3);
    assert(saves == prior + 1);
    assert((rd32(FW_PERSIST_WORD2_VA) & 0xffff) == 0x8742);
    assert(z52_persist2_get_field(Z52_PERSIST2_NRAW_SHIFT, Z52_PERSIST2_NRAW_MASK, 0)
           == og_restore_tag(3, 7));
    z52_nraw_format_menu_pick(0);
    wr32(new_ctx + 0x37c, 6);
    wr8(new_ctx + 12, 1);
    wr32(new_ctx + 0x380, 5);
    apply();
    assert(z52_nraw_og_state()->applied_format == 0);
    assert(z52_nraw_og_state()->plan_fallbacks == 1);
    wr32(new_ctx + 0x380, 6);
    apply();
    assert(z52_nraw_og_state()->applied_format == 2);
    assert(og_6k_plan(new_ctx) == 9);
    wr8(new_ctx + 12, 0);
    assert(og_6k_plan(new_ctx) == 6);
    uint64_t in = new_ctx + 1024, out = in + 64;
    wr32(in + 4, 2);
    wr32(in + 0x14, 1);
    wr32(in + 0x24, 3);
    for (unsigned sz = 4; sz <= 6; sz++) {
        wr32(in + 0x20, sz);
        uint64_t regs[8] = {in, out};
        z52_og_active_geom_before(regs);
        wr16(out, 4032);
        wr16(out+2, 2268);
        z52_og_active_geom_after(regs);
        assert(rd16(out) == (sz == 6 ? 6048 : 4032));
        assert(rd16(out+2) == (sz == 6 ? 3402 : 2268));
    }
    wr32(FW_OG_SHOOT_MODE_VA, 0);
    z52_nraw_opengate_tick();
    assert(z52_nraw_og_state()->applied_format == 0);
    check_size_tails();
    check_settings();
}
