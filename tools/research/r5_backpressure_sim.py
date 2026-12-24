"""R5 host discrete-event backpressure simulator for Z5 II C1.20 Mode-1 RAW Precapture.

Models the verified Mode-1 IMB pool topology & single-writer file-service pipeline:
  - Stage 0 (Frontend/Ring -> PID 0x3F): 450 units x 0x470400 (FX = 2 u/frame -> 225 theoretical max)
      * Precapture ring holds R_pre = fps * pre_sec frames before full press.
      * FE TENC pre-allocates fe_inflight strips in 0x0A03CC8F48/8F88.
      * Stock JPEG releases E early at 0x40E765E0 (right after TDEC).
      * RAW precapture holds E until file-write completion + dtor (0x40E719F8).
  - Stage 1 (TDEC -> ISP -> PID 0x29): 24 units x 0x5DB400 (FX = 6 u/frame -> 4 concurrent max)
      * Held during TDEC+ISP (~20 ms), released early at 0x40E77784/E8 (signals 0x0A03CE2DF4 bit 0x01).
      * Waits up to 1000 ms on 0x40D30FE8; returns 1 on timeout (retryable vs hard-abort modeled).
  - Stage 2 (Output Container Y -> PID 0x3E): 126 units x 0x41A000
      * Reuse-E / JPEG-sized Y (cat3/mode3): 4 u/frame -> 31 concurrent max.
      * Full RAW-sized Y (cat3/mode0):       8 u/frame -> 15 concurrent max.
      * Held until file-write completes (0x40E7F594, signals 0x0A03CE2DF4 bit 0x10).
  - Stage 3 (File Service Temp -> PID 0x35): 8 fixed 512 KiB blocks (Type-0 freelist)
      * Single-file (JPEG or RAW-only): 1 block/frame -> up to 8 frames in prep/write.
      * RAW+JPEG single-card:           2 blocks/frame -> up to 4 frames in prep/write.
      * RAW+JPEG dual-card backup:      4 blocks/frame -> up to 2 frames in prep/write.
      * Serialized writer per group (0x0A03CE6B50 / 0x0A03CE6B58); freed at 0x40E70CE4 (bit 0x20).
      * Upstream BE_RECPC only pulls the next frame into Stage 1 when downstream PID 0x3E/0x35
        has pipeline headroom (bounded job concurrency), while frames wait in PID 0x3F!
  - State RAM frame-record table: N_rec slots (default 64 within 6,208 B remaining State RAM).

Host model ONLY (does not prove real RTOS scheduling, physical UHS-II SD latency, or thermal behavior).
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass


@dataclass
class SimConfig:
    name: str
    fps: float                  # 15.0 (C15) or 30.0 (C30)
    mode: str                   # "JPEG", "RAW", "RAW+JPEG"
    pre_sec: float              # d3 pre-release window (s)
    post_sec: float             # full-press hold duration (s)
    card_mb_s: float = 180.0    # effective sequential write throughput (MB/s, decimal)
    raw_mb: float = 11.0        # assumed HE NEF file size (MB)
    jpg_mb: float = 6.6         # assumed Normal L JPEG file size (MB)
    y_units: int = 4            # 4 = Reuse-E (JPEG-sized Y), 8 = Full RAW-sized Y
    dual_card_backup: bool = False
    isp_ms: float = 20.0        # TDEC + ISP + JPEG encode time (PID 0x29 lifetime, ms)
    write_start_delay_ms: float = 12.0  # file-service open/close overhead per frame (ms)
    fe_inflight: int = 2        # FE TENC strips in 0x0A03CC8F48/8F88
    state_rec_cap: int = 64     # max concurrent active frame records in State RAM
    be_job_slots: int = 8       # max concurrent BE_RECPC jobs in active pipeline (stages 1..3)
    wait_timeout_ms: float = 1000.0  # stock 0x40D30FE8 timeout (1000 ms)
    # Optional stall injection: (start_ms_from_full_press, duration_ms, stall_mb_s)
    stall: tuple[float, float, float] | None = None
    # Optional second overlapping burst: (gap_ms_after_burst1_full_press_end, pre2_sec, post2_sec)
    second_burst: tuple[float, float, float] | None = None
    # Optional half-press-only cancel/timeout (no full press)
    half_press_only_sec: float | None = None
    # Admission-stop thresholds (None = disabled)
    gate_min_3f_free_units: int | None = None
    gate_min_3e_free_units: int | None = None
    gate_max_active_recs: int | None = None
    # Optional hard-failure injection: abort frame if single pool wait exceeds wait_timeout_ms
    abort_on_wait_timeout: bool = True


@dataclass
class FrameState:
    fid: int
    burst_id: int
    is_raw: bool
    members: int
    total_mb: float
    t_admit: float
    t_wait_start: float = 0.0
    hold_3f: bool = True
    hold_rec: bool = True
    hold_29: bool = False
    hold_3e: bool = False
    hold_35: int = 0
    in_be: bool = False


@dataclass
class SimResult:
    name: str
    admitted: int = 0
    rejected_gate: int = 0
    completed: int = 0
    failed_timeout: int = 0
    failed_rec_full: int = 0
    peak_3f_u: int = 0       # /450
    peak_29_u: int = 0       # /24
    peak_3e_u: int = 0       # /126
    peak_35_b: int = 0       # /8
    peak_inflight: int = 0
    peak_recs: int = 0
    max_wait_29_ms: float = 0.0
    max_wait_3e_ms: float = 0.0
    max_wait_35_ms: float = 0.0
    drain_after_last_ms: float = 0.0
    end_leaked: tuple[int, int, int, int, int] = (0, 0, 0, 0, 0)
    first_error: str = "-"


def run_sim(cfg: SimConfig) -> SimResult:
    CAP_3F, CAP_29, CAP_3E, CAP_35 = 450, 24, 126, 8
    U_3F, U_29, U_3E = 2, 6, cfg.y_units

    is_raw = cfg.mode in ("RAW", "RAW+JPEG")
    base_members = 2 if cfg.mode == "RAW+JPEG" else 1
    members = base_members * (2 if cfg.dual_card_backup else 1)
    frame_mb = (
        (cfg.raw_mb if cfg.mode in ("RAW", "RAW+JPEG") else 0.0)
        + (cfg.jpg_mb if cfg.mode in ("JPEG", "RAW+JPEG") else 0.0)
    ) * (2 if cfg.dual_card_backup else 1)

    res = SimResult(name=cfg.name)

    # Half-press timeout / immediate cancel: zero reservations, zero backend jobs, zero leaks
    if cfg.half_press_only_sec is not None:
        ring_cap = int(round(cfg.fps * cfg.pre_sec))
        held = min(ring_cap, int(round(cfg.fps * cfg.half_press_only_sec)))
        res.peak_3f_u = (held + cfg.fe_inflight) * U_3F
        res.end_leaked = (0, 0, 0, 0, 0)
        return res

    used_3f = cfg.fe_inflight * U_3F
    used_29 = 0
    used_3e = 0
    used_35 = 0
    active_recs = 0
    inflight = 0
    active_be_jobs = 0

    def update_peaks() -> None:
        res.peak_3f_u = max(res.peak_3f_u, used_3f)
        res.peak_29_u = max(res.peak_29_u, used_29)
        res.peak_3e_u = max(res.peak_3e_u, used_3e)
        res.peak_35_b = max(res.peak_35_b, used_35)
        res.peak_inflight = max(res.peak_inflight, inflight)
        res.peak_recs = max(res.peak_recs, active_recs)

    evq: list[tuple[float, int, str, object]] = []
    seq = 0

    def push(t: float, kind: str, payload: object) -> None:
        nonlocal seq
        seq += 1
        heapq.heappush(evq, (t, seq, kind, payload))

    ring_1 = int(round(cfg.fps * cfg.pre_sec))
    post_1 = int(round(cfg.fps * cfg.post_sec))
    dt_ms = 1000.0 / cfg.fps

    # Burst 1 precapture ring frames already sit in PID 0x3F at t=0
    used_3f += ring_1 * U_3F
    update_peaks()

    fid_gen = 0
    last_frame_t = 0.0
    for i in range(ring_1):
        fid_gen += 1
        push(i * 0.2, "ADMIT", (fid_gen, 1, True))
    for i in range(post_1):
        fid_gen += 1
        tf = (i + 1) * dt_ms
        last_frame_t = max(last_frame_t, tf)
        push(tf, "ADMIT", (fid_gen, 1, False))

    if cfg.second_burst is not None:
        gap_ms, pre2, post2 = cfg.second_burst
        t_b2 = post_1 * dt_ms + gap_ms
        r2 = int(round(cfg.fps * pre2))
        p2 = int(round(cfg.fps * post2))
        for i in range(r2):
            fid_gen += 1
            push(t_b2 + i * 0.2, "ADMIT", (fid_gen, 2, False))
        for i in range(p2):
            fid_gen += 1
            tf = t_b2 + (i + 1) * dt_ms
            last_frame_t = max(last_frame_t, tf)
            push(tf, "ADMIT", (fid_gen, 2, False))

    # Stage queues
    be_pending: list[FrameState] = []  # waiting in PID 0x3F for a BE job slot
    wait_29: list[FrameState] = []     # waiting for PID 0x29 (Stage 1)
    isp_q: list[FrameState] = []       # executing TDEC+ISP
    wait_3e: list[FrameState] = []     # waiting for PID 0x3E (Stage 2)
    wait_35: list[FrameState] = []     # waiting for PID 0x35 (Stage 3)
    write_q: list[FrameState] = []     # queued for single-writer card service
    isp_busy = False
    card_busy = False

    def effective_write_ms(t_start: float, mb: float) -> float:
        if cfg.stall is None:
            return cfg.write_start_delay_ms + (mb / cfg.card_mb_s) * 1000.0
        st_start, st_dur, st_mb_s = cfg.stall
        st_end = st_start + st_dur
        rem = mb
        t = t_start + cfg.write_start_delay_ms
        while rem > 1e-9:
            if t < st_start:
                can = ((st_start - t) / 1000.0) * cfg.card_mb_s
                if can >= rem:
                    t += (rem / cfg.card_mb_s) * 1000.0
                    rem = 0.0
                else:
                    rem -= can
                    t = st_start
            elif t < st_end:
                can = ((st_end - t) / 1000.0) * st_mb_s
                if st_mb_s > 0 and can >= rem:
                    t += (rem / st_mb_s) * 1000.0
                    rem = 0.0
                else:
                    rem -= can
                    t = st_end
            else:
                t += (rem / cfg.card_mb_s) * 1000.0
                rem = 0.0
        return t - t_start

    def release_failed(f: FrameState, t: float, reason: str) -> None:
        nonlocal used_3f, used_29, used_3e, used_35, active_recs, inflight, active_be_jobs
        if res.first_error == "-":
            res.first_error = f"f{f.fid}@{t:.0f}ms:{reason}"
        if f.hold_29:
            used_29 -= U_29
            f.hold_29 = False
        if f.hold_3e:
            used_3e -= U_3E
            f.hold_3e = False
        if f.hold_35:
            used_35 -= f.hold_35
            f.hold_35 = 0
        if f.hold_3f:
            used_3f -= U_3F
            f.hold_3f = False
        if f.hold_rec:
            active_recs -= 1
            f.hold_rec = False
        if f.in_be:
            active_be_jobs -= 1
            f.in_be = False
        inflight -= 1
        res.failed_timeout += 1

    def pump(t: float) -> None:
        nonlocal used_29, used_3e, used_35, active_be_jobs, isp_busy, card_busy
        # Pull frames from PID 0x3F pending queue into active BE job slots (up to be_job_slots)
        while be_pending and active_be_jobs < cfg.be_job_slots:
            f = be_pending.pop(0)
            active_be_jobs += 1
            f.in_be = True
            f.t_wait_start = t
            wait_29.append(f)

        # Stage 1: PID 0x29 (max 4 concurrent frames in FX Mode 1)
        while wait_29:
            f = wait_29[0]
            w = t - f.t_wait_start
            if cfg.abort_on_wait_timeout and w > cfg.wait_timeout_ms:
                wait_29.pop(0)
                res.max_wait_29_ms = max(res.max_wait_29_ms, w)
                release_failed(f, t, "PID_0x29_TIMEOUT")
                continue
            if used_29 + U_29 <= CAP_29:
                wait_29.pop(0)
                res.max_wait_29_ms = max(res.max_wait_29_ms, w)
                used_29 += U_29
                f.hold_29 = True
                update_peaks()
                isp_q.append(f)
            else:
                break

        if not isp_busy and isp_q:
            isp_busy = True
            f = isp_q.pop(0)
            push(t + cfg.isp_ms, "ISP_DONE", f)

        # Stage 2: PID 0x3E (Y container: 31 @ 4u, 15 @ 8u)
        while wait_3e:
            f = wait_3e[0]
            w = t - f.t_wait_start
            if cfg.abort_on_wait_timeout and w > cfg.wait_timeout_ms:
                wait_3e.pop(0)
                res.max_wait_3e_ms = max(res.max_wait_3e_ms, w)
                release_failed(f, t, "PID_0x3E_TIMEOUT")
                continue
            if used_3e + U_3E <= CAP_3E:
                wait_3e.pop(0)
                res.max_wait_3e_ms = max(res.max_wait_3e_ms, w)
                used_3e += U_3E
                f.hold_3e = True
                # Free PID 0x29 right after ISP->Y (0x40E77784/E8)
                if f.hold_29:
                    used_29 -= U_29
                    f.hold_29 = False
                update_peaks()
                f.t_wait_start = t
                wait_35.append(f)
            else:
                break

        # Stage 3: PID 0x35 (8 fixed 512 KiB blocks; atomic all-members alloc at 0x40E7E924)
        while wait_35:
            f = wait_35[0]
            w = t - f.t_wait_start
            if cfg.abort_on_wait_timeout and w > cfg.wait_timeout_ms:
                wait_35.pop(0)
                res.max_wait_35_ms = max(res.max_wait_35_ms, w)
                release_failed(f, t, "PID_0x35_TIMEOUT")
                continue
            if used_35 + f.members <= CAP_35:
                wait_35.pop(0)
                res.max_wait_35_ms = max(res.max_wait_35_ms, w)
                used_35 += f.members
                f.hold_35 = f.members
                update_peaks()
                write_q.append(f)
            else:
                break

        if not card_busy and write_q:
            card_busy = True
            f = write_q.pop(0)
            dur = effective_write_ms(t, f.total_mb)
            push(t + dur, "WRITE_DONE", f)

    last_done_t = 0.0
    while evq:
        t, _s, kind, payload = heapq.heappop(evq)
        if kind == "ADMIT":
            fid, bid, already_in_3f = payload  # type: ignore[misc]
            free_3f = CAP_3F - used_3f
            free_3e = CAP_3E - used_3e
            blocked = False
            if cfg.gate_min_3f_free_units is not None and free_3f < cfg.gate_min_3f_free_units:
                blocked = True
            if cfg.gate_min_3e_free_units is not None and free_3e < cfg.gate_min_3e_free_units:
                blocked = True
            if cfg.gate_max_active_recs is not None and active_recs >= cfg.gate_max_active_recs:
                blocked = True
            if blocked:
                res.rejected_gate += 1
                if already_in_3f:
                    used_3f -= U_3F
                continue

            if not already_in_3f:
                if used_3f + U_3F > CAP_3F:
                    res.rejected_gate += 1
                    if res.first_error == "-":
                        res.first_error = f"f{fid}@{t:.0f}ms:PID_0x3F_FULL"
                    continue
                used_3f += U_3F

            if is_raw and active_recs >= cfg.state_rec_cap:
                res.failed_rec_full += 1
                if res.first_error == "-":
                    res.first_error = f"f{fid}@{t:.0f}ms:STATE_REC_FULL"
                used_3f -= U_3F
                continue

            res.admitted += 1
            inflight += 1
            if is_raw:
                active_recs += 1
            f = FrameState(
                fid=fid,
                burst_id=bid,
                is_raw=is_raw,
                members=members,
                total_mb=frame_mb,
                t_admit=t,
                hold_3f=True,
                hold_rec=is_raw,
            )
            update_peaks()
            be_pending.append(f)
            pump(t)

        elif kind == "ISP_DONE":
            f = payload  # type: ignore[assignment]
            isp_busy = False
            # Stock JPEG frees E early at 0x40E765E0; RAW holds E until WRITE_DONE!
            if not f.is_raw and f.hold_3f:
                used_3f -= U_3F
                f.hold_3f = False
            f.t_wait_start = t
            wait_3e.append(f)
            pump(t)

        elif kind == "WRITE_DONE":
            f = payload  # type: ignore[assignment]
            card_busy = False
            used_35 -= f.hold_35
            f.hold_35 = 0
            if f.hold_3e:
                used_3e -= U_3E
                f.hold_3e = False
            if f.hold_3f:
                used_3f -= U_3F
                f.hold_3f = False
            if f.hold_rec:
                active_recs -= 1
                f.hold_rec = False
            if f.in_be:
                active_be_jobs -= 1
                f.in_be = False
            inflight -= 1
            res.completed += 1
            last_done_t = max(last_done_t, t)
            pump(t)
            pump(t)

        # Ensure any remaining timed-out waiters are flushed if event queue empties
        if not evq and (wait_29 or wait_3e or wait_35):
            next_t = min(
                [wait_29[0].t_wait_start + cfg.wait_timeout_ms + 0.1] * bool(wait_29)
                + [wait_3e[0].t_wait_start + cfg.wait_timeout_ms + 0.1] * bool(wait_3e)
                + [wait_35[0].t_wait_start + cfg.wait_timeout_ms + 0.1] * bool(wait_35)
            )
            pump(next_t)

    res.drain_after_last_ms = max(0.0, last_done_t - last_frame_t)
    res.end_leaked = (
        used_3f - cfg.fe_inflight * U_3F,
        used_29,
        used_3e,
        used_35,
        active_recs,
    )
    return res


def main() -> None:
    scenarios = [
        # 1. Standard Burst Matrix (P=1s, B=1s; 180 MB/s V60/V90, 220 MB/s fast V90)
        SimConfig("Stock C15 JPEG (180MB/s)",            15, "JPEG",     1.0, 1.0, 180.0, y_units=4),
        SimConfig("C15 RAW Reuse-E (180MB/s)",           15, "RAW",      1.0, 1.0, 180.0, y_units=4),
        SimConfig("C15 RAW+JPEG Reuse-E (180MB/s)",      15, "RAW+JPEG", 1.0, 1.0, 180.0, y_units=4),
        SimConfig("C15 RAW+JPEG Full-Y8 (180MB/s)",      15, "RAW+JPEG", 1.0, 1.0, 180.0, y_units=8),
        SimConfig("C30 RAW Reuse-E (180MB/s)",           30, "RAW",      1.0, 1.0, 180.0, y_units=4),
        SimConfig("C30 RAW+JPEG Reuse-E (180MB/s)",      30, "RAW+JPEG", 1.0, 1.0, 180.0, y_units=4),
        SimConfig("C30 RAW+JPEG Reuse-E (220MB/s)",      30, "RAW+JPEG", 1.0, 1.0, 220.0, y_units=4),
        # 2. Long C30 burst exceeding 64-rec State RAM (P=1s, B=2s -> 90 frames!)
        SimConfig("C30 RAW+JPEG P=1 B=2 UNGATED",        30, "RAW+JPEG", 1.0, 2.0, 180.0, y_units=4),
        SimConfig("C30 RAW+JPEG P=1 B=2 GATED(48)",      30, "RAW+JPEG", 1.0, 2.0, 180.0, y_units=4,
                  gate_min_3f_free_units=120, gate_min_3e_free_units=24, gate_max_active_recs=48),
        # 3. Slow-card stall & slow-card sustained rate
        SimConfig("C15 RAW+JPEG 1.5s Stall UNGATED",     15, "RAW+JPEG", 1.0, 1.0, 180.0, y_units=4,
                  stall=(200.0, 1500.0, 0.0)),
        SimConfig("C15 RAW+JPEG 60MB/s Slow UNGATED",    15, "RAW+JPEG", 1.0, 1.0,  60.0, y_units=4),
        SimConfig("C15 RAW+JPEG 60MB/s Slow GATED",      15, "RAW+JPEG", 1.0, 1.0,  60.0, y_units=4,
                  gate_min_3f_free_units=120, gate_min_3e_free_units=32, gate_max_active_recs=24, be_job_slots=4),
        # 4. Dual-card backup (4 x PID 0x35 blocks/frame -> max 2 frames in stage 3!)
        SimConfig("C15 RAW+JPEG Backup 2-Card",          15, "RAW+JPEG", 1.0, 1.0, 180.0, y_units=4,
                  dual_card_backup=True),
        # 5. Two overlapping bursts (Burst 2 arrives 500 ms after Burst 1 ends while draining)
        SimConfig("C30 RAW+JPEG 2-Burst 0.5s UNGATED",   30, "RAW+JPEG", 1.0, 1.0, 180.0, y_units=4,
                  second_burst=(500.0, 1.0, 1.0)),
        SimConfig("C30 RAW+JPEG 2-Burst 0.5s GATED",     30, "RAW+JPEG", 1.0, 1.0, 180.0, y_units=4,
                  second_burst=(500.0, 1.0, 1.0),
                  gate_min_3f_free_units=120, gate_min_3e_free_units=24, gate_max_active_recs=48),
        # 6. High-concurrency stress (be_job_slots=24) showing PID 0x35 saturation under RAW+JPEG
        SimConfig("C30 RAW+JPEG HiConc(24) Stress",      30, "RAW+JPEG", 1.0, 1.0, 180.0, y_units=4,
                  be_job_slots=24),
        # 7. Half-press 90s timeout & immediate cancel
        SimConfig("C30 Half-Press 90s Timeout",          30, "RAW+JPEG", 1.0, 0.0, 180.0,
                  half_press_only_sec=90.0),
        SimConfig("C30 Half-Press 0.3s Cancel",          30, "RAW+JPEG", 1.0, 0.0, 180.0,
                  half_press_only_sec=0.3),
    ]

    hdr = (
        f"{'Scenario':35s} {'Adm':>3s} {'Rej':>3s} {'OK':>3s} {'Fail':>4s} "
        f"{'3F/450':>6s} {'29/24':>5s} {'3E/126':>6s} {'35/8':>4s} {'Rec':>3s} "
        f"{'W29ms':>6s} {'W3Ems':>6s} {'W35ms':>6s} {'Drain':>6s} {'FirstErr'}"
    )
    print("=== R5 Host Discrete-Event Backpressure Simulation (FX Mode 1) ===")
    print(hdr)
    print("-" * len(hdr))
    for sc in scenarios:
        r = run_sim(sc)
        assert r.end_leaked == (0, 0, 0, 0, 0), f"Resource leak in {sc.name}: {r.end_leaked}"
        assert r.admitted == r.completed + r.failed_timeout, f"Accounting mismatch in {sc.name}"
        print(
            f"{r.name:35s} {r.admitted:3d} {r.rejected_gate:3d} {r.completed:3d} "
            f"{r.failed_timeout + r.failed_rec_full:4d} "
            f"{r.peak_3f_u:6d} {r.peak_29_u:5d} {r.peak_3e_u:6d} {r.peak_35_b:4d} "
            f"{r.peak_recs:3d} {r.max_wait_29_ms:6.0f} {r.max_wait_3e_ms:6.0f} {r.max_wait_35_ms:6.0f} "
            f"{r.drain_after_last_ms:6.0f} {r.first_error}"
        )
    print("\n[PASS] All 18 discrete-event scenarios balanced with zero leaked pool units or state records.")


if __name__ == "__main__":
    main()
