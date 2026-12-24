"""SFTP-style SD Card command mixin for `Z52PtpShell`."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from .proto import FXP2_FS_OPEN_MODE_RDONLY
from .sd import format_sd_path, normalize_sd_path

ROOT = Path(__file__).resolve().parents[2]


def _fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024.0:.1f} KiB"
    return f"{n / (1024.0 * 1024.0):.2f} MiB"


class FsCommandsMixin:
    """Zero-wrapper Mixin providing SFTP-style SD card commands."""

    def _resolve_sd(self, path: str = "") -> str:
        if not path or path == ".":
            return format_sd_path(self.cwd_drive, self.cwd_rel)
        s = path.strip().replace("/", "\\")
        if len(s) >= 2 and s[1] == ":":
            drv, rel = normalize_sd_path(s)
            assert drv is not None
            return format_sd_path(drv, rel)
        if s.startswith("\\"):
            _, rel = normalize_sd_path(s)
            return format_sd_path(self.cwd_drive, rel)
        # Resolve relative to cwd (handling .. locally before calling normalize_sd_path)
        parts = [p for p in self.cwd_rel.split("\\") if p]
        for seg in s.split("\\"):
            if not seg or seg == ".":
                continue
            if seg == "..":
                if parts:
                    parts.pop()
            else:
                parts.append(seg)
        return format_sd_path(self.cwd_drive, "\\".join(parts))

    def do_pwd(self, _arg: str) -> None:
        """Print current remote SD directory."""
        print(self.st.bold_blue(format_sd_path(self.cwd_drive, self.cwd_rel)))

    def do_cd(self, arg: str) -> None:
        """Change remote SD directory: cd <dir>  (supports .., /, B:\\, and -)"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: cd <dir>  (e.g. cd Z52, cd .., cd /, cd B:\\, cd -)")
        if len(toks) > 1:
            raise ValueError(f"Too many arguments for cd: {arg!r} (quote paths with spaces)")
        raw = toks[0]
        if raw == "-":
            if self._prev_cwd is None:
                raise ValueError("No previous directory yet")
            target = format_sd_path(self._prev_cwd[0], self._prev_cwd[1])
        else:
            target = self._resolve_sd(raw)
        # Verify directory exists via read-only ls
        full, _ = self.sd.ls(target)
        drv, rel = normalize_sd_path(full)
        assert drv is not None
        old_cwd = (self.cwd_drive, self.cwd_rel)
        if (drv, rel) != old_cwd:
            self._prev_cwd = old_cwd
        self.cwd_drive, self.cwd_rel = drv, rel
        self._update_prompt()
        if raw == "-":
            print(self.st.bold_blue(format_sd_path(self.cwd_drive, self.cwd_rel)))

    def do_slots(self, _arg: str) -> None:
        """Show SD Slot 1 (A:) and Slot 2 (B:) mount status."""
        si = self._with_write(self.sd.slots)
        a_s = self.st.green("True") if si.slot1_mounted else self.st.dim("False")
        b_s = self.st.green("True") if si.slot2_mounted else self.st.dim("False")
        print(
            f"{self.st.bold('Active:')} {self.st.bold_cyan(f'Slot {si.active_slot + 1} ({si.active_drive}:\\)')}  "
            f"A:={a_s}  B:={b_s}"
        )

    def do_ls(self, arg: str) -> None:
        """List remote SD directory: ls [path] [-a|--all]"""
        toks = self._split(arg)
        show_all = "--all" in toks or "-a" in toks
        path_toks = [t for t in toks if not t.startswith("-")]
        target = self._resolve_sd(path_toks[0] if path_toks else "")
        full_dir, entries = self.sd.ls(target, show_dots=show_all)
        print(f"{self.st.bold('Directory')} {self.st.bold_blue(full_dir)} ({len(entries)} entries):")
        if self.st.enabled:
            print(self.st.bold_cyan(f"  {'SIZE':>10s}  {'HUMAN':>9s}  {'ATTR':<4s}  NAME"))
            print(f"  {self._hr(54)}")
            ordered = sorted(entries, key=lambda e: (not e.is_dir, e.name.lower()))
        else:
            ordered = list(entries)
        n_dirs = 0
        total_bytes = 0
        for e in ordered:
            if e.is_dir:
                n_dirs += 1
                if self.st.enabled:
                    dir_col = f"{'<DIR>':>10s}"
                    dash_col = f"{'-':>9s}"
                    print(
                        f"  {self.st.bold_blue(dir_col)}  {self.st.dim(dash_col)}  "
                        f"{e.attr:#04x}  {self.st.bold_blue(e.name + '/')}"
                    )
                else:
                    print(f"  {'<DIR>':>10s}  attr={e.attr:#04x}  {e.name}")
            else:
                total_bytes += e.size
                if self.st.enabled:
                    upper = e.name.upper()
                    if upper in ("WL.PATCH", "WL.DBG", "WL.SKIP") or upper.endswith(".BIN"):
                        name_s = self.st.bold_green(e.name)
                    elif upper.endswith((".LOG", ".TXT", ".JSON")):
                        name_s = self.st.yellow(e.name)
                    else:
                        name_s = e.name
                    print(
                        f"  {self.st.cyan(f'{e.size:10d}')}  {_fmt_size(e.size):>9s}  "
                        f"{e.attr:#04x}  {name_s}"
                    )
                else:
                    print(f"  {e.size:10d}  attr={e.attr:#04x}  {e.name}")
        if self.st.enabled and entries:
            n_files = len(entries) - n_dirs
            print(f"  {self._hr(54)}")
            print(f"  {n_dirs} dir(s), {n_files} file(s) · {_fmt_size(total_bytes)} ({total_bytes:,} B)")

    def do_stat(self, arg: str) -> None:
        """Stat remote SD path: stat <path>"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: stat <path>")
        target = self._resolve_sd(toks[0])
        st = self._with_write(lambda: self.sd.stat(target))
        kind = "dir" if st.is_dir else ("file" if st.exists else "missing")
        kind_s = self.st.bold_blue(kind) if st.is_dir else (self.st.green(kind) if st.exists else self.st.red(kind))
        print(f"{self.st.bold_blue(st.path)}: {kind_s} (exists={st.exists}, size={st.size:,} B)")

    def do_crc32(self, arg: str) -> None:
        """Compute in-camera physical SD readback CRC32: crc32 <path>"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: crc32 <path>")
        t0 = time.monotonic()
        full, fsz, crc = self.sd.crc32(self._resolve_sd(toks[0]))
        dt = time.monotonic() - t0
        rate = (fsz / (1024 * 1024) / dt) if dt > 0 else 0.0
        print(
            f"{self.st.bold_blue(full)}: size={fsz:,} B crc32={self.st.bold_cyan(f'{crc:#010x}')} "
            f"({dt:.2f}s / {rate:.2f} MiB/s)"
        )

    def do_push(self, arg: str) -> None:
        """Upload local file to SD card: push <local> [remote]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: push <local> [remote]")
        src = Path(toks[0])
        remote = self._resolve_sd(toks[1] if len(toks) >= 2 else src.name)
        res = self._with_write(lambda: self.sd.push(src, remote, verify=True, mkdirs=True))
        self._ok(
            f"Pushed {src} -> {res.remote_path} ({res.size:,} B, crc32={res.crc32:#010x}, "
            f"verified={res.verified}, {res.elapsed_s:.2f}s / {res.kib_per_s / 1024.0:.2f} MiB/s)"
        )

    def do_pull(self, arg: str) -> None:
        """Download SD file to local disk: pull <remote> [local] [-f|--overwrite]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: pull <remote> [local] [--overwrite]")
        overwrite = "--overwrite" in toks or "-f" in toks
        ptoks = [t for t in toks if not t.startswith("-")]
        remote = self._resolve_sd(ptoks[0])
        local = ptoks[1] if len(ptoks) >= 2 else Path(remote.replace("\\", "/")).name
        res = self.sd.pull(remote, local, overwrite=overwrite)
        self._ok(
            f"Pulled {res.remote_path} -> {local} ({res.size:,} B, crc32={res.crc32:#010x}, "
            f"{res.elapsed_s:.2f}s / {res.kib_per_s / 1024.0:.2f} MiB/s)"
        )

    def do_cat(self, arg: str) -> None:
        """Preview text file directly on camera SD card (read-only): cat <remote> [max_bytes=4096]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: cat <remote> [max_bytes=4096]")
        target = self._resolve_sd(toks[0])
        max_b = int(toks[1], 0) if len(toks) >= 2 else 4096
        _fd, max_chunk, fsz = self.client.fs_open(target, mode=FXP2_FS_OPEN_MODE_RDONLY)
        chunks: list[bytes] = []
        want = min(max_b, fsz) if fsz > 0 else max_b
        got_total = 0
        try:
            while got_total < want:
                req_n = min(max_chunk, want - got_total)
                chunk, _crc, _off = self.client.fs_read_chunk(req_n)
                if not chunk:
                    break
                chunks.append(chunk)
                got_total += len(chunk)
        finally:
            self.client.fs_close()
        raw = b"".join(chunks)
        sys.stdout.write(raw.decode("utf-8", errors="replace"))
        if raw and not raw.endswith(b"\n"):
            sys.stdout.write("\n")
        if fsz > got_total:
            print(f"... ({got_total:,} / {fsz:,} B shown; pass larger max_bytes or use 'pull')")

    def do_push_patch(self, arg: str) -> None:
        """Validate & push WL.PATCH: push_patch [local_path] [--no-verify] [--skip-loader-id-check]"""
        toks = self._split(arg)
        verify = "--no-verify" not in toks
        check_lid = "--skip-loader-id-check" not in toks
        ptoks = [t for t in toks if not t.startswith("-")]
        local = ptoks[0] if ptoks else str(ROOT / "build" / "sd_card_debug" / "Z52" / "WL.PATCH")
        res, lid, pcrc = self._with_write(
            lambda: self.sd.push_patch(local, verify=verify, check_loader_id=check_lid)
        )
        self._ok(
            f"Pushed WL.PATCH -> {res.remote_path} ({res.size:,} B, loader_id={lid:#010x}, "
            f"patch_crc32={pcrc:#010x}, file_crc32={res.crc32:#010x}, verified={res.verified}, {res.elapsed_s:.2f}s)"
        )

    def do_mkdir(self, arg: str) -> None:
        """Create directory on SD card: mkdir <path> [-p|--parents]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: mkdir <path> [-p]")
        parents = "-p" in toks or "--parents" in toks
        ptoks = [t for t in toks if not t.startswith("-")]
        if not ptoks:
            raise ValueError("Usage: mkdir <path> [-p]")
        full = self._with_write(lambda: self.sd.mkdir(self._resolve_sd(ptoks[0]), parents=parents))
        self._ok(f"Created: {full}")

    def do_mv(self, arg: str) -> None:
        """Rename file on SD card: mv <old> <new>"""
        toks = self._split(arg)
        if len(toks) < 2:
            raise ValueError("Usage: mv <old> <new>")
        old_p, new_p = self._with_write(lambda: self.sd.mv(self._resolve_sd(toks[0]), self._resolve_sd(toks[1])))
        self._ok(f"Renamed: {old_p} -> {new_p}")

    def do_rm(self, arg: str) -> None:
        """Remove file (or empty dir with --rmdir): rm <path> [--rmdir]"""
        toks = self._split(arg)
        if not toks:
            raise ValueError("Usage: rm <path> [--rmdir]")
        rmdir = "--rmdir" in toks
        ptoks = [t for t in toks if not t.startswith("-")]
        if not ptoks:
            raise ValueError("Usage: rm <path> [--rmdir]")
        full = self._with_write(lambda: self.sd.rm(self._resolve_sd(ptoks[0]), rmdir=rmdir))
        self._ok(f"Removed: {full}")
