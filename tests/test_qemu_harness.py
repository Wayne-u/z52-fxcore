"""QMP polling tests without an emulator or a wall-clock delay."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from firmware.z52_c120.symbols import FW_DATA
import tools.qemu_harness as qh
from tools.qemu_harness import Frame, MenuState, Z52Qmp, inject_mailbox, vfs_stage_files
import tools.z52_ctl as z52_ctl


def frame(value, other=0):
    return Frame(2, 1, bytes([value] * 3 + [other] * 3))


class TestQemuHarness(unittest.TestCase):
    def setUp(self):
        self.q = object.__new__(Z52Qmp)
        self.sleep = patch("tools.qemu_harness.time.sleep").start()
        self.addCleanup(patch.stopall)

    def test_stack_and_scrolled_cursor(self):
        # Top of a two-window stack. The old parent must not supply the row.
        base = FW_DATA.SYS_PA_BASE
        mem = {
            FW_DATA.DISP_VA_STATE_VA: [2],
            FW_DATA.UI_STACK_PTR_VA: [0x100, base >> 32],
            base + 0x100: [8, 40, 2, 0, 0x200, base >> 32],
            base + 0x208: [0x300, base >> 32],
            base + 0x300: [0] * 23,
            base + 0x400: [0, 0, 0, 0, 123, 0, 0, 0, 48],
        }
        win = mem[base + 0x300]
        win[0], win[12], win[22] = 0x1a0002, 0x11002b, 2
        win[20:22] = [0x400, base >> 32]
        self.q.read_words = lambda va, n: mem[va][:n]
        state = MenuState(0x1a, 19, 48, 123)
        self.assertEqual(self.q.wait_cursor(0x1a, 19), state)
        self.assertEqual(self.q.wait_menu_page(0x1a), state)
        win[22] = 48
        self.assertIsNone(self.q.menu_state())
        mem[base + 0x100][2] = 41
        self.assertIsNone(self.q.menu_state())
        mem[FW_DATA.DISP_VA_STATE_VA] = [0]
        self.assertIsNone(self.q.menu_state())

    def test_delayed_redraw_and_region(self):
        self.q.key = Mock()
        self.q._capture = Mock(side_effect=[frame(0), frame(0), frame(0), frame(0),
                                            frame(1), frame(2, 1), frame(2, 2), frame(2, 3)])
        ready = Mock(side_effect=[False] + [True] * 7)
        result = self.q.press_and_verify("ok", ready, region=(0, 0, 1, 1))
        self.assertEqual(result, frame(2, 3))
        self.q.key.assert_called_once()
        self.assertRaises(ValueError, result.pixels, (1, 0, 2, 1))

    def test_timeout_keeps_evidence_and_never_repeats_ok(self):
        self.q.key = Mock()
        self.q._capture = Mock(return_value=frame(0))
        self.q.menu_state = Mock(return_value=None)
        with TemporaryDirectory() as tmp, patch("tools.qemu_harness.time.monotonic", side_effect=[0, 2]):
            out = Path(tmp) / "test.png"
            with self.assertRaisesRegex(TimeoutError, "ok sent once"):
                self.q.press_and_verify("ok", lambda: False, timeout=1, out_png=out)
            self.assertFalse(out.exists())
            self.assertTrue(out.with_suffix(".timeout.png").read_bytes().startswith(b"\x89PNG"))
        self.assertRaises(ValueError, self.q.press_and_verify, "ok", lambda: True)
        self.q.key.assert_called_once()

    def test_navigation_from_remembered_row_never_confirms_target(self):
        current = MenuState(26, 11, 48, 123, 1000)
        self.q.menu_state = lambda: current
        self.q._capture = lambda: frame(current.row, current.page)
        def key(name, **kwargs):
            nonlocal current
            current = {"up": MenuState(26, 9, 48, 123, 1000), "right": MenuState(45, 9, 13, 222),
                       "down": MenuState(45, 10, 13, 222)}[name]
        self.q.key = Mock(side_effect=key)
        self.q.read_words = Mock(side_effect=[[2000, 0], [0x2b2, 0, 0, 0, 0, 0, 45, 0]])
        result = self.q.navigate_menu([(26, 9), (45, 10)])
        self.assertEqual(result, MenuState(45, 10, 13, 222))
        self.assertEqual([c.args[0] for c in self.q.key.call_args_list], ["up", "right", "down"])

    def test_wrong_subpage_stops_before_right(self):
        state = MenuState(26, 6, 48, 123, 1000)
        self.q.menu_state = lambda: state
        self.q.read_words = Mock(side_effect=[[2000, 0], [0x2b2, 0, 0, 0, 0, 0, 40, 0]])
        self.q.key = Mock()
        with self.assertRaisesRegex(ValueError, "0x28"):
            self.q.navigate_menu([(26, 6), (45, None)])
        self.q.key.assert_not_called()

    def test_liveview_ignores_old_mode_and_paused_frames(self):
        def read(va, count):
            if va == FW_DATA.SHOOT_MODE_VA:
                return [next(modes)]
            if va == FW_DATA.DISP_VA_STATE_VA:
                return [next(displays)]
            if va == FW_DATA.DISP1_BASE + FW_DATA.DISP_DIRECT_CTRL:
                return [3]
            self.assertEqual(va, FW_DATA.DISP1_BASE + FW_DATA.DISP_DIRECT_Y)
            return [next(buffers), 10]
        self.q.read_words = read
        modes = iter([1] + [0] * 7)
        displays = iter([0, 0, 0, 2, 0, 0, 0, 0])
        buffers = iter([10, 11, 11, 11, 12, 13])
        self.assertEqual(self.q.wait_liveview(0), 0)
        self.assertEqual(self.sleep.call_count, 7)

    def test_stateful_mcu_tokens_use_set_mcu_not_key(self):
        self.q.cmd = Mock(return_value={"return": {}})
        for tok in ("lever=video", "mode=M", "power=off"):
            with self.assertRaisesRegex(ValueError, "set_mcu"):
                self.q.key(tok)
        self.q.cmd.assert_not_called()

        self.q.set_mcu("lever=video", settle=0.2)
        self.q.cmd.assert_called_once_with(
            "qom-set", {"path": "/machine", "property": "mcu-keys", "value": "lever=video"}
        )

    def test_context_manager_and_ensure_running(self):
        self.q.s = Mock()
        self.q.cmd = Mock(
            side_effect=[
                {"return": {"running": False, "status": "paused"}},
                {"return": {}},
                {"return": {"running": True, "status": "running"}},
            ]
        )
        with self.q as q:
            q.ensure_running()
        self.q.s.close.assert_called_once()
        self.assertEqual([c.args[0] for c in self.q.cmd.call_args_list], ["query-status", "cont", "query-status"])

    def test_inject_mailbox_uses_single_gdb_session_and_resumes(self):
        fake_gdb = Mock()
        fake_ctx = Mock()
        fake_ctx.__enter__ = Mock(return_value=fake_gdb)
        fake_ctx.__exit__ = Mock(return_value=None)
        fake_qmp = Mock()
        with patch("tools.qemu_harness.GdbSession", return_value=fake_ctx) as cls_mock:
            inject_mailbox(b"Z52\\WL.PATCH", b"ABCD", gdb_port=1234, qmp=fake_qmp)
        cls_mock.assert_called_once_with("127.0.0.1", 1234)
        self.assertEqual(fake_gdb.write_bytes.call_count, 3)
        fake_qmp.ensure_running.assert_called_once_with()

    def test_init_closes_socket_on_failure_and_connect_retries_eof(self):
        fake_sock = Mock()
        fake_sock.connect.side_effect = ConnectionRefusedError("refused")
        with patch("tools.qemu_harness.socket.socket", return_value=fake_sock):
            with self.assertRaises(ConnectionRefusedError):
                Z52Qmp(Path("/tmp/nonexistent.sock"))
        fake_sock.close.assert_called_once()

        ready_q = Mock()
        ready_q.s = Mock()
        sock_path = Mock(spec=Path)
        sock_path.exists.return_value = True
        with patch.object(Z52Qmp, "__new__", side_effect=[EOFError("eof"), ready_q]):
            got = Z52Qmp.connect_when_ready(sock_path, timeout=2.0, socket_timeout=15.0)
        self.assertIs(got, ready_q)
        ready_q.s.settimeout.assert_called_once_with(15.0)

    def test_vfs_stage_files_accepts_mapping_and_sequence_without_shim(self):
        fake_gdb = Mock()
        fake_ctx = Mock()
        fake_ctx.__enter__ = Mock(return_value=fake_gdb)
        fake_ctx.__exit__ = Mock(return_value=None)
        fake_qmp = Mock()
        with patch("tools.qemu_harness.GdbSession", return_value=fake_ctx) as cls_mock:
            res_map = vfs_stage_files({"Z52\\WL.DBG": b"1"}, port=1234, generation=2, qmp=fake_qmp)
            res_seq = vfs_stage_files([("Z52\\WL.DBG", b"1")], port=1234, generation=3)
        self.assertEqual(cls_mock.call_count, 2)
        self.assertEqual(res_map["count"], 1)
        self.assertEqual(res_map["generation"], 2)
        self.assertEqual(res_seq["generation"], 3)
        fake_qmp.ensure_running.assert_called_once_with()

    def test_z52_ctl_honors_trailing_manifest_and_no_cont(self):
        captured = {}

        def fake_handler(ctx):
            captured["ctx"] = ctx

        with patch.dict(z52_ctl._HANDLERS, {"loader-inject": fake_handler}):
            z52_ctl.main([
                "loader-inject",
                "build/sd_card/Z52/WL.PATCH",
                "--manifest",
                "build/loader/loader_manifest.json",
                "--no-cont",
            ])
        ctx = captured["ctx"]
        self.assertEqual(ctx.args, ["build/sd_card/Z52/WL.PATCH"])
        self.assertEqual(ctx.manifest, Path("build/loader/loader_manifest.json"))
        self.assertTrue(ctx.no_cont)

    def test_collect_vfs_dir_files_discovers_lib_and_import_assets(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Z52" / "LIB" / "PHOTO").mkdir(parents=True)
            (root / "z52" / "lib" / "video").mkdir(parents=True)
            (root / "Z52" / "LIB" / "SOUND").mkdir(parents=True)
            (root / "Z52" / "LUTS" / "PHOTO").mkdir(parents=True)
            (root / "IMPORT" / "PHOTO").mkdir(parents=True)
            (root / "import" / "video").mkdir(parents=True)
            (root / "IMPORT" / "SOUND").mkdir(parents=True)

            (root / "Z52" / "LIB" / "PHOTO" / "s01.zpl").write_bytes(b"p1")
            (root / "Z52" / "LIB" / "PHOTO" / "ignore.txt").write_bytes(b"x")
            (root / "z52" / "lib" / "video" / "s02.zvl").write_bytes(b"v2")
            (root / "Z52" / "LIB" / "SOUND" / "s04.zsm").write_bytes(b"s4")
            (root / "Z52" / "LUTS" / "PHOTO" / "legacy.zplut").write_bytes(b"old")
            (root / "IMPORT" / "PHOTO" / "Kodak_2383.cube").write_bytes(b"LUT_3D_SIZE 17\n")
            (root / "IMPORT" / "PHOTO" / "short.cub").write_bytes(b"ignore-cub")
            (root / "IMPORT" / "PHOTO" / "readme.md").write_bytes(b"ignore")
            (root / "import" / "video" / "Sony_Slog3.CUBE").write_bytes(b"LUT_3D_SIZE 17\n")
            (root / "IMPORT" / "SOUND" / "Leica_M6.wav").write_bytes(b"RIFF")
            (root / "IMPORT" / "SOUND" / "clip.mp3").write_bytes(b"ID3")

            got = qh.collect_vfs_dir_files(root)
            rels = [rel for rel, _ in got]
            self.assertEqual(
                rels,
                [
                    "Z52\\LIB\\PHOTO\\S01.ZPL",
                    "Z52\\LIB\\VIDEO\\S02.ZVL",
                    "Z52\\LIB\\SOUND\\S04.ZSM",
                    "IMPORT\\PHOTO\\Kodak_2383.cube",
                    "IMPORT\\VIDEO\\Sony_Slog3.CUBE",
                    "IMPORT\\SOUND\\Leica_M6.wav",
                ],
            )

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "IMPORT" / "PHOTO").mkdir(parents=True)
            (root / "IMPORT" / "PHOTO" / ("a" * 35 + ".cube")).write_bytes(b"x")
            with self.assertRaises(ValueError):
                qh.collect_vfs_dir_files(root)

        with self.assertRaises(FileNotFoundError):
            qh.collect_vfs_dir_files(Path("/nonexistent/z52_vfs_dir"))

    def test_z52_ctl_default_manifests_include_sd_card_and_no_stale_log_fallback(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            dbg = root / "sd_card_debug" / "patch_manifest.json"
            rel = root / "sd_card" / "patch_manifest.json"
            full = root / "full" / "manifest.json"
            dflt = root / "default" / "manifest.json"
            dbg.parent.mkdir(parents=True)
            dbg.write_text('{"ram_slots": {"log": {"va": 43324999488}}}', encoding="utf-8")

            with patch.object(z52_ctl, "DEFAULT_MANIFEST_CANDIDATES", (dbg, rel, full, dflt)):
                self.assertEqual(z52_ctl.resolve_feature_ram_va(None, "log"), 43324999488)
                with self.assertRaisesRegex(RuntimeError, "Pass --manifest"):
                    z52_ctl.resolve_feature_ram_va(None, "nonexistent_feature")

            dbg.unlink()
            with patch.object(z52_ctl, "DEFAULT_MANIFEST_CANDIDATES", (dbg, rel, full, dflt)):
                # Must NOT silently fall back to STATE_RAM_VA + CORE_RAM_SIZE (which now holds `gate`).
                with self.assertRaisesRegex(RuntimeError, "Pass --manifest"):
                    z52_ctl.resolve_feature_ram_va(None, "log")

    def test_gdb_session_handles_acks_fragmentation_and_coalesced_frames(self):
        fake_sock = Mock()
        fake_sock.recv.side_effect = [
            b"+$O",
            b"K#9a+$dead",
            b"beef#00",
        ]
        with patch("tools.qemu_harness.socket.create_connection", return_value=fake_sock):
            gdb = qh.GdbSession("127.0.0.1", 1234)
            self.assertEqual(gdb.send_pkt("M1000,1:00"), "OK")
            self.assertEqual(gdb.send_pkt("m1000,4"), "deadbeef")

    def test_qmp_capture_uses_sock_parent_and_qemu_session_fast_fail_and_cleanup(self):
        with TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sock = tmp_dir / "qmp.sock"
            log = tmp_dir / "qemu.log"
            log.write_text("line1\nfatal: missing image\n", encoding="utf-8")

            q = object.__new__(Z52Qmp)
            q.sock_path = sock
            self.assertEqual(q._run_dir(), tmp_dir)

            dead_proc = Mock()
            dead_proc.pid = 999999
            dead_proc.poll.return_value = 1
            dead_proc.returncode = 1
            dead_proc.wait.return_value = 1

            def fake_popen(cmd, stdout=None, **kwargs):
                if stdout is not None:
                    stdout.write(b"line1\nfatal: missing image\n")
                    stdout.flush()
                return dead_proc

            sess = qh.QemuSession(Path("fake.bi"), log_path=log, qmp_sock=sock, qmp_timeout=30.0)
            self.assertIsNone(sess.usbip_sock)
            self.assertEqual(sess.gdb_port, 1234)

            with (
                patch("tools.qemu_harness.subprocess.Popen", side_effect=fake_popen) as popen_mock,
                patch("tools.qemu_harness.os.killpg") as killpg_mock,
            ):
                with self.assertRaisesRegex(RuntimeError, r"(?s)exited prematurely \(rc=1\).*fatal: missing image"):
                    sess.__enter__()

            cmd = popen_mock.call_args.args[0]
            self.assertNotIn("--usbip", cmd)
            self.assertIn("-gdb", cmd)
            self.assertIn("tcp::1234", cmd)
            self.assertTrue(popen_mock.call_args.kwargs.get("start_new_session"))
            killpg_mock.assert_called()
