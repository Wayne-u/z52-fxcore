"""R3 Host lifecycle & two-group concurrency interleaving model verification.

Models the exact C1.20 ownership, reader, retry, cancellation, timeout,
early-Y-release, frame-dtor, gate-revocation, and warm-wake drain semantics
for:
  - E (HE strip, PID 0x3F — no stock refcount!)
  - Y (file stream descriptor + previews, PID 0x3E — freed early at Stage 10 0x40E7F594!)
  - temp_objs (Group 1 R+0x628[0..3] & Group 2 R+0x648[0..1], PID 0x35)
  - file_ids (Group 1 SD R+0x14 & Group 2 "P:" R+0x38)

Separates the 4 distinct timepoints:
  (a) file-service return (0x406D5BAC / 0x406D6084, after 0x402E4DCC TWF_ANDW(0xE))
  (b) RTOS event arrival (0x0A03CE2DD0 / 0x0A03CE2DDC bit 0)
  (c) data no longer read (incl. VFS async worker 0x402E5BF0 zero-copy borrow & DMA)
  (d) physical card flush (50 ms timer -> 0x406D4A60 -> 0x402E6AF4 -> 0x408CB264)

No firmware builds, ROM edits, or device access.
"""
from __future__ import annotations

from dataclasses import dataclass, field


class LifecycleViolation(AssertionError):
    """Raised if any UAF, double-free, leak, or invalid state transition occurs."""


@dataclass
class ObjectTracker:
    name: str
    addr: int
    gen: int
    alive: bool = True
    free_count: int = 0
    active_readers: set[str] = field(default_factory=set)
    freed_by: str | None = None

    def add_reader(self, reader: str) -> None:
        if not self.alive:
            raise LifecycleViolation(f"UAF: {reader} started reading freed {self.name}@{self.addr:#x} (gen={self.gen})")
        self.active_readers.add(reader)

    def read_check(self, reader: str) -> None:
        if not self.alive:
            raise LifecycleViolation(f"UAF: {reader} read freed {self.name}@{self.addr:#x} (gen={self.gen})")

    def remove_reader(self, reader: str) -> None:
        self.active_readers.discard(reader)

    def free(self, actor: str, *, allow_active_readers: bool = False) -> None:
        if not self.alive:
            raise LifecycleViolation(
                f"DOUBLE FREE: {actor} tried to free {self.name}@{self.addr:#x} already freed by {self.freed_by}"
            )
        if self.active_readers and not allow_active_readers:
            raise LifecycleViolation(
                f"PREMATURE FREE (UAF hazard): {actor} freed {self.name}@{self.addr:#x} "
                f"while readers active: {sorted(self.active_readers)}"
            )
        self.alive = False
        self.free_count += 1
        self.freed_by = actor


@dataclass
class FileIdRecord:
    file_id: int
    group: int          # 1 = SD (Card), 2 = "P:" (PTP/PC)
    member_kind: str    # "JPEG" | "RAW"
    state: str = "RESERVED"  # RESERVED -> PREPARED -> SUBMITTED -> WRITTEN_CLOSED -> FLUSHED | CANCELLED | FAILED
    t_data_unread: bool = False    # Timepoint (c): VFS async zero-copy & DMA done
    t_fs_returned: bool = False    # Timepoint (a): 0x406D5BAC / 0x406D6084 returned
    t_rtos_event: bool = False     # Timepoint (b): 0x0A03CE2DD0 / 2DDC bit 0 observed
    t_card_flushed: bool = False   # Timepoint (d): FAT volume sync 0x402E6AF4 (SD only; N/A for P:)
    attempts: int = 0

    def cancel_idempotent(self) -> None:
        """Models 0x408777B8 / 0x408761E4 (mask 0xE1 idempotent on terminal states)."""
        if self.state in ("WRITTEN_CLOSED", "FLUSHED", "CANCELLED", "FAILED"):
            return
        self.state = "CANCELLED"
        self.t_data_unread = True


@dataclass
class FrameRecord:
    batch_id: int
    frame_seq: int
    gen: int
    r_addr: int
    e: ObjectTracker
    y: ObjectTracker | None = None
    g1_temps: list[ObjectTracker] = field(default_factory=list)
    g2_temps: list[ObjectTracker] = field(default_factory=list)
    files: dict[int, FileIdRecord] = field(default_factory=dict)
    # Ownership & lifecycle state
    e_owner: str = "STOCK"          # STOCK | TRANSFERRED | RETURNING | RETURNED
    dtor_called: bool = False
    stage10_y_freed: bool = False
    tdec_done: bool = False
    g1_inflight_ptr: int = 0        # 0x0A03CE6B50
    g2_inflight_ptr: int = 0        # 0x0A03CE6B58
    busy_counter_held: bool = True  # [0x0A03D1F650] > 0 (inhibits standby 0x0A0304E228)
    first_error: str | None = None

    def try_release_e(self, actor: str, expected_gen: int) -> bool:
        """Single-authority guarded release rule from DESIGN §1.8 / R3."""
        if expected_gen != self.gen:
            return False  # Reject stale generation event!
        if self.e_owner == "RETURNED" or not self.e.alive:
            return False  # Idempotent
        if not self.tdec_done:
            return False  # TDEC still reading E
        if self.e.active_readers:
            return False  # Active writer / VFS async / retry reader still open!
        # Must NOT depend on Y still being alive!
        self.e_owner = "RETURNING"
        self.e.free(actor)
        self.e_owner = "RETURNED"
        return True

    def assert_clean_reconciled(self) -> None:
        assert not self.e.alive and self.e.free_count == 1, f"E leak/double-free: {self.e}"
        if self.y is not None:
            assert not self.y.alive and self.y.free_count == 1, f"Y leak/double-free: {self.y}"
        for t in self.g1_temps + self.g2_temps:
            assert not t.alive and t.free_count == 1, f"temp leak/double-free: {t}"
        for f in self.files.values():
            assert f.state in ("WRITTEN_CLOSED", "FLUSHED", "CANCELLED", "FAILED"), (
                f"file_id {f.file_id:#x} non-terminal: {f.state}"
            )
        assert not self.busy_counter_held, "Stock busy counter [0x0A03D1F650] still held!"


def make_frame(batch_id: int, seq: int, gen: int, *, route: int = 0, dual_member: bool = True,
               e_addr: int = 0x0850000000, r_addr: int = 0x0A10000000) -> FrameRecord:
    e = ObjectTracker("E", e_addr, gen)
    e.add_reader("TDEC")
    y = ObjectTracker("Y", 0x0860000000 + seq * 0x10000, gen)
    fr = FrameRecord(batch_id=batch_id, frame_seq=seq, gen=gen, r_addr=r_addr, e=e, y=y)
    # Reserve file IDs per route (0=SD only, 1=P: only, 2=SD + P:)
    if route in (0, 2):
        fr.files[0x0100 + seq * 4 + 0] = FileIdRecord(0x0100 + seq * 4 + 0, 1, "JPEG")
        fr.g1_temps.append(ObjectTracker("G1_TMP_JPEG", 0x08700000 + seq * 0x100, gen))
        if dual_member:
            fr.files[0x0100 + seq * 4 + 2] = FileIdRecord(0x0100 + seq * 4 + 2, 1, "RAW")
            fr.g1_temps.append(ObjectTracker("G1_TMP_RAW", 0x08700080 + seq * 0x100, gen))
    if route in (1, 2):
        fr.files[0x0200 + seq * 4 + 0] = FileIdRecord(0x0200 + seq * 4 + 0, 2, "JPEG")
        fr.g2_temps.append(ObjectTracker("G2_TMP_JPEG", 0x08710000 + seq * 0x100, gen))
        if dual_member:
            fr.files[0x0200 + seq * 4 + 2] = FileIdRecord(0x0200 + seq * 4 + 2, 2, "RAW")
            fr.g2_temps.append(ObjectTracker("G2_TMP_RAW", 0x08710080 + seq * 0x100, gen))
    return fr


def finish_tdec_with_transfer(fr: FrameRecord) -> None:
    """Models Stage 1 TDEC finishing + ownership transfer (bypassing 0x40E765E0 early free)."""
    fr.e.read_check("TDEC")
    fr.e.remove_reader("TDEC")
    fr.tdec_done = True
    fr.e_owner = "TRANSFERRED"


def run_group_write_member(fr: FrameRecord, fid: int, tmp: ObjectTracker, *,
                           fail_write: bool = False, retry_once: bool = False) -> None:
    f = fr.files[fid]
    reader = f"G{f.group}_{f.member_kind}"
    vfs_reader = f"VFS_ASYNC_G{f.group}_{f.member_kind}"

    # Prepare (0x406CB9C8): reads Y metadata (NOT E strip payload)
    assert fr.y is not None
    fr.y.add_reader(f"{reader}_PREP")
    fr.y.read_check(f"{reader}_PREP")
    fr.y.remove_reader(f"{reader}_PREP")
    f.state = "PREPARED"

    # Submit (0x40E7F234 / 0x40E7F3D8)
    if f.group == 1:
        fr.g1_inflight_ptr = fr.r_addr
    else:
        fr.g2_inflight_ptr = fr.r_addr
    f.state = "SUBMITTED"

    attempts = 2 if (retry_once and f.group == 2) else 1
    for attempt in range(1, attempts + 1):
        f.attempts = attempt
        fr.y.add_reader(reader)
        if f.member_kind == "RAW":
            fr.e.add_reader(reader)
            # Chunk 4 borrows E+0x40 zero-copy to VFS async worker 0x402E5BF0 (w5=2, bit 0x8)
            fr.e.add_reader(vfs_reader)
            fr.e.read_check(vfs_reader)

        # VFS close (0x402E4DCC) runs TWF_ANDW(0xE) BEFORE returning -> Timepoint (c) closes BEFORE Timepoint (a)!
        if f.member_kind == "RAW":
            fr.e.remove_reader(vfs_reader)
            fr.e.remove_reader(reader)
        fr.y.remove_reader(reader)
        f.t_data_unread = True

        # If Group 2 returned rc=2 on attempt 1, worker sleeps 100ms and loops back to re-read Y/E!
        if attempt == 1 and attempts == 2:
            # Verify E and Y MUST still be alive for retry!
            fr.e.read_check("G2_RETRY_PENDING")
            fr.y.read_check("G2_RETRY_PENDING")
            continue

        # Timepoint (a): file service 0x406D5BAC / 0x406D6084 returned
        f.t_fs_returned = True
        if fail_write:
            f.state = "FAILED"
            fr.first_error = fr.first_error or f"{reader}_WRITE_FAIL"
        else:
            f.state = "WRITTEN_CLOSED"

    # Worker frees temp object & signals RTOS event -> Timepoint (b)
    tmp.free(f"WORKER_G{f.group}")
    f.t_rtos_event = True
    if f.group == 1:
        fr.g1_inflight_ptr = 0
    else:
        fr.g2_inflight_ptr = 0


def run_stage10_early_y_free(fr: FrameRecord) -> None:
    """Stage 10 (0x40E73C90 join + 0x40E7F578 -> 0x40E7F594) frees Y BEFORE frame_dtor."""
    if fr.y is not None and fr.y.alive:
        fr.y.free("STAGE10_0x40E7F594")
        fr.stage10_y_freed = True


def run_frame_dtor(fr: FrameRecord) -> None:
    """0x40E7190C(R): frees E (if unguarded/ready), Y (if not already freed), leftover temps."""
    fr.dtor_called = True
    fr.try_release_e("FRAME_DTOR_0x40E719F8", fr.gen)
    if fr.y is not None and fr.y.alive:
        fr.y.free("FRAME_DTOR_0x40E71B14")
    for t in fr.g1_temps + fr.g2_temps:
        if t.alive:
            t.free("FRAME_DTOR_0x40E71B54_84")
    fr.busy_counter_held = False


def run_deferred_sd_flush(fr: FrameRecord) -> None:
    """Timepoint (d): 50 ms idle timer -> 0x406D4A60 -> 0x402E6AF4 -> 0x408CB264."""
    for f in fr.files.values():
        if f.group == 1 and f.state == "WRITTEN_CLOSED":
            f.t_card_flushed = True
            f.state = "FLUSHED"


# ==============================================================================
# Required Interleaving Scenarios
# ==============================================================================

def test_1_normal_g1_only() -> str:
    fr = make_frame(1, 0, gen=1, route=0, dual_member=True)
    finish_tdec_with_transfer(fr)
    fids = sorted(fr.files)
    run_group_write_member(fr, fids[0], fr.g1_temps[0])
    run_group_write_member(fr, fids[1], fr.g1_temps[1])
    # Stage 10 frees Y BEFORE dtor; E released on dtor without relying on Y!
    run_stage10_early_y_free(fr)
    assert fr.y is not None and not fr.y.alive
    # Verify Timepoint (d) has NOT happened yet when (a)/(b)/(c) completed!
    assert all(f.t_data_unread and f.t_fs_returned and f.t_rtos_event and not f.t_card_flushed for f in fr.files.values())
    run_frame_dtor(fr)
    run_deferred_sd_flush(fr)
    fr.assert_clean_reconciled()
    assert all(f.state == "FLUSHED" for f in fr.files.values())
    return "PASS (Y freed early at Stage 10; E freed at dtor with Y==NULL; FAT flush deferred to T_d)"


def test_2_two_group_callback_first_both_orders() -> str:
    for order in ("G1_THEN_G2", "G2_THEN_G1"):
        fr = make_frame(2, 0, gen=2, route=2, dual_member=True)
        finish_tdec_with_transfer(fr)
        # Register both groups as readers before either submits (symmetric ownership)
        fr.e.add_reader("G1_PENDING")
        fr.e.add_reader("G2_PENDING")
        g1_fids = sorted(k for k, v in fr.files.items() if v.group == 1)
        g2_fids = sorted(k for k, v in fr.files.items() if v.group == 2)
        if order == "G1_THEN_G2":
            for fid, tmp in zip(g1_fids, fr.g1_temps):
                run_group_write_member(fr, fid, tmp)
            fr.e.remove_reader("G1_PENDING")
            assert not fr.try_release_e("G1_DONE", fr.gen), "Must NOT free E while G2 still pending!"
            for fid, tmp in zip(g2_fids, fr.g2_temps):
                run_group_write_member(fr, fid, tmp)
            fr.e.remove_reader("G2_PENDING")
        else:
            for fid, tmp in zip(g2_fids, fr.g2_temps):
                run_group_write_member(fr, fid, tmp)
            fr.e.remove_reader("G2_PENDING")
            assert not fr.try_release_e("G2_DONE", fr.gen), "Must NOT free E while G1 still pending!"
            for fid, tmp in zip(g1_fids, fr.g1_temps):
                run_group_write_member(fr, fid, tmp)
            fr.e.remove_reader("G1_PENDING")
        assert fr.try_release_e("LAST_GROUP_DONE", fr.gen), "E must release once both groups done"
        run_stage10_early_y_free(fr)
        run_frame_dtor(fr)  # Idempotent on E!
        run_deferred_sd_flush(fr)
        fr.assert_clean_reconciled()
    return "PASS (both G1->G2 and G2->G1 hold E until second group closes, dtor is idempotent)"


def test_3_dtor_first_while_io_inflight() -> str:
    # First prove NAIVE stock dtor causes UAF if called while VFS async reader is active!
    fr_bad = make_frame(3, 0, gen=30, route=0, dual_member=True)
    finish_tdec_with_transfer(fr_bad)
    fr_bad.e.add_reader("VFS_ASYNC_G1_RAW")
    uaf_detected = False
    try:
        fr_bad.e.free("NAIVE_STOCK_DTOR_0x40E719F8")
    except LifecycleViolation:
        uaf_detected = True
    assert uaf_detected, "Expected naive dtor while VFS async active to trigger UAF violation!"

    # Now prove GUARDED ownership defers E release until VFS async reader closes!
    fr = make_frame(3, 1, gen=31, route=0, dual_member=True)
    finish_tdec_with_transfer(fr)
    fr.e.add_reader("VFS_ASYNC_G1_RAW")
    fr.y.add_reader("VFS_ASYNC_G1_RAW")
    # Frame dtor arrives early (e.g. forced cancel while worker still in VFS close!)
    fr.dtor_called = True
    released_early = fr.try_release_e("FRAME_DTOR_EARLY", fr.gen)
    assert not released_early and fr.e.alive, "Guarded dtor MUST NOT free E while async reader active"
    # Worker finishes VFS close TWF_ANDW(0xE) -> removes reader -> triggers deferred release
    fr.e.read_check("VFS_ASYNC_G1_RAW")
    fr.e.remove_reader("VFS_ASYNC_G1_RAW")
    fr.y.remove_reader("VFS_ASYNC_G1_RAW")
    assert fr.try_release_e("DEFERRED_VFS_DONE", fr.gen), "Deferred E release must succeed once last reader exits"
    fr.y.free("DEFERRED_CLEANUP")
    for t in fr.g1_temps:
        t.free("DEFERRED_CLEANUP")
    for f in fr.files.values():
        f.cancel_idempotent()
    fr.busy_counter_held = False
    fr.assert_clean_reconciled()
    return "PASS (naive dtor-first UAF caught; guarded protocol defers E free until async reader closes)"


def test_4_prepare_failure() -> str:
    """Stock 0x40E7EAE0 / 0x40E7F104 ignore 0x406D49C4 return value; explicit cancel required."""
    fr = make_frame(4, 0, gen=40, route=0, dual_member=True)
    finish_tdec_with_transfer(fr)
    fr.first_error = "PREP_0x406D49C4_FAIL"
    # Explicit abort: do NOT submit bad entry; cancel all reserved IDs via 3-step chain
    for f in fr.files.values():
        f.cancel_idempotent()
    run_frame_dtor(fr)
    fr.assert_clean_reconciled()
    assert all(f.state == "CANCELLED" for f in fr.files.values())
    return "PASS (prep failure aborts submission, cancels all reserved IDs, dtor frees E/Y/temps)"


def test_5_jpeg_only_partial_write() -> str:
    fr = make_frame(5, 0, gen=50, route=0, dual_member=True)
    finish_tdec_with_transfer(fr)
    fids = sorted(fr.files)
    # JPEG succeeds, RAW fails during 0x406D5BAC (which still calls 0x40875FA8 + 0x40876A68 close!)
    run_group_write_member(fr, fids[0], fr.g1_temps[0], fail_write=False)
    run_group_write_member(fr, fids[1], fr.g1_temps[1], fail_write=True)
    run_stage10_early_y_free(fr)
    run_frame_dtor(fr)
    run_deferred_sd_flush(fr)
    fr.assert_clean_reconciled()
    assert fr.files[fids[0]].state == "FLUSHED"
    assert fr.files[fids[1]].state == "FAILED"
    assert fr.first_error == "G1_RAW_WRITE_FAIL"
    return "PASS (partial success tracked: JPEG=FLUSHED, RAW=FAILED, first_error logged, E/Y/temps clean)"


def test_6_group2_retry_reread() -> str:
    fr = make_frame(6, 0, gen=60, route=2, dual_member=True)
    finish_tdec_with_transfer(fr)
    fr.e.add_reader("G1_PENDING")
    fr.e.add_reader("G2_PENDING")
    g1_fids = sorted(k for k, v in fr.files.items() if v.group == 1)
    g2_fids = sorted(k for k, v in fr.files.items() if v.group == 2)
    # G1 completes first
    for fid, tmp in zip(g1_fids, fr.g1_temps):
        run_group_write_member(fr, fid, tmp)
    fr.e.remove_reader("G1_PENDING")
    # G2 RAW returns rc=2 on attempt 1 -> sleeps 100 ms -> re-reads E and Y on attempt 2!
    run_group_write_member(fr, g2_fids[0], fr.g2_temps[0], retry_once=False)
    run_group_write_member(fr, g2_fids[1], fr.g2_temps[1], retry_once=True)
    assert fr.files[g2_fids[1]].attempts == 2
    fr.e.remove_reader("G2_PENDING")
    assert fr.try_release_e("G2_RETRY_DONE", fr.gen)
    run_stage10_early_y_free(fr)
    run_frame_dtor(fr)
    run_deferred_sd_flush(fr)
    fr.assert_clean_reconciled()
    return "PASS (G2 rc=2 retry re-reads E & Y safely; E held across 100 ms sleep until attempt 2 completes)"


def test_7_timeout_late_event_same_addr_reuse() -> str:
    # Frame 1 times out at 1000 ms (slot 0x0A03CE6B50 stays non-null!), eventually finishes late
    e_shared_addr = 0x0850000000
    r_shared_addr = 0x0A10000000
    fr1 = make_frame(7, 0, gen=70, route=0, dual_member=True, e_addr=e_shared_addr, r_addr=r_shared_addr)
    finish_tdec_with_transfer(fr1)
    fids1 = sorted(fr1.files)
    # Timeout happens while G1 RAW is still active: must NOT free E on timeout!
    fr1.e.add_reader("G1_RAW_SLOW")
    fr1.first_error = "G1_WAIT_TIMEOUT_1000MS"
    assert not fr1.try_release_e("TIMEOUT_HANDLER", fr1.gen), "Timeout MUST NOT free E!"
    # Slow worker finally finishes (late event for gen=70)
    fr1.e.remove_reader("G1_RAW_SLOW")
    run_group_write_member(fr1, fids1[0], fr1.g1_temps[0])
    run_group_write_member(fr1, fids1[1], fr1.g1_temps[1])
    run_stage10_early_y_free(fr1)
    run_frame_dtor(fr1)
    run_deferred_sd_flush(fr1)
    fr1.assert_clean_reconciled()

    # Next batch reuses EXACT SAME E and R addresses with gen=71!
    fr2 = make_frame(8, 0, gen=71, route=0, dual_member=True, e_addr=e_shared_addr, r_addr=r_shared_addr)
    finish_tdec_with_transfer(fr2)
    # Duplicate/stale late completion from gen=70 arrives targeting same R/E address!
    stale_ok = fr2.try_release_e("STALE_EVENT_GEN70", expected_gen=70)
    assert not stale_ok and fr2.e.alive, "Stale gen=70 event MUST NOT release gen=71 E!"
    # Normal completion of gen=71
    fids2 = sorted(fr2.files)
    run_group_write_member(fr2, fids2[0], fr2.g1_temps[0])
    run_group_write_member(fr2, fids2[1], fr2.g1_temps[1])
    run_stage10_early_y_free(fr2)
    run_frame_dtor(fr2)
    run_deferred_sd_flush(fr2)
    fr2.assert_clean_reconciled()
    return "PASS (timeout holds E; stale gen=70 late event rejected on reused addr gen=71)"


def test_8_cancellation_and_duplicate_completion() -> str:
    # 8a. Half-press ring clear (0x40F4E460 -> 0x40F4E578 -> 0x40E6A18C -> 0x40E7190C): 0 file IDs reserved
    e_ring = ObjectTracker("E_RING", 0x0851000000, gen=80)
    fr_ring = FrameRecord(batch_id=8, frame_seq=0, gen=80, r_addr=0x0A10100000, e=e_ring, y=None, tdec_done=True)
    run_frame_dtor(fr_ring)
    fr_ring.assert_clean_reconciled()

    # 8b. Post-reservation cancel (3-step 0x40E6C718 -> 0x408777B8 -> 0x40F47998) + duplicate cancel/complete
    fr_can = make_frame(8, 1, gen=81, route=2, dual_member=True)
    finish_tdec_with_transfer(fr_can)
    for f in fr_can.files.values():
        f.cancel_idempotent()
        f.cancel_idempotent()  # Duplicate cancel -> idempotent no-op (mask 0xE1)
    run_frame_dtor(fr_can)
    # Duplicate completion/dtor call -> idempotent no-op
    assert not fr_can.try_release_e("DUP_COMPLETE", fr_can.gen)
    fr_can.assert_clean_reconciled()
    return "PASS (ring clear frees E with 0 IDs; post-reserve cancel & duplicate events idempotent)"


def test_9_gate_revocation_and_warm_wake_drain() -> str:
    gate_armed = True
    admitted: list[FrameRecord] = []

    def admit(seq: int) -> FrameRecord | None:
        if not gate_armed:
            return None
        fr = make_frame(9, seq, gen=90 + seq, route=0, dual_member=True)
        admitted.append(fr)
        return fr

    fr0 = admit(0)
    assert fr0 is not None
    finish_tdec_with_transfer(fr0)
    # Gate is revoked mid-flight (before writes complete)!
    gate_armed = False
    assert admit(1) is None, "Revoked gate must stop new admission"

    # In-flight fr0 MUST still complete & drain even with gate_armed == False!
    fids = sorted(fr0.files)
    run_group_write_member(fr0, fids[0], fr0.g1_temps[0])
    run_group_write_member(fr0, fids[1], fr0.g1_temps[1])
    run_stage10_early_y_free(fr0)
    run_frame_dtor(fr0)
    run_deferred_sd_flush(fr0)
    fr0.assert_clean_reconciled()

    # Warm-wake drain barrier check: standby allowed ONLY when active_jobs==0 and all SD files flushed
    active_jobs = sum(1 for fr in admitted if fr.busy_counter_held)
    unflushed_sd = sum(1 for fr in admitted for f in fr.files.values() if f.group == 1 and not f.t_card_flushed)
    assert active_jobs == 0 and unflushed_sd == 0, "Standby/warm-wake RAM zeroing before drain!"
    return "PASS (gate revocation blocks new frames while draining in-flight E/IDs; warm-wake barrier clean)"


def main() -> None:
    tests = [
        ("1. normal_g1_only", test_1_normal_g1_only),
        ("2. two_group_callback_first", test_2_two_group_callback_first_both_orders),
        ("3. dtor_first_while_io_inflight", test_3_dtor_first_while_io_inflight),
        ("4. prepare_failure", test_4_prepare_failure),
        ("5. jpeg_only_partial_write", test_5_jpeg_only_partial_write),
        ("6. group2_retry_reread", test_6_group2_retry_reread),
        ("7. timeout_late_event_same_addr_reuse", test_7_timeout_late_event_same_addr_reuse),
        ("8. cancellation_and_duplicate_completion", test_8_cancellation_and_duplicate_completion),
        ("9. gate_revocation_and_warm_wake_drain", test_9_gate_revocation_and_warm_wake_drain),
    ]
    for name, fn in tests:
        res = fn()
        print(f"  [{name}] {res}")
    print(f"[R3 interleaving model PASS] {len(tests)}/{len(tests)} scenarios verified with zero UAF/leaks/double-frees.")


if __name__ == "__main__":
    main()
