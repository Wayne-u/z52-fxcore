"""Interactive SSH/SFTP-style debugging shell over a persistent FXP2 session.

Pure Python standard library (zero third-party dependencies). Reuses a single
long-lived transport session (~10 ms command latency), with symbolic address
resolution (`fw_ptp_response+0x30`), live RAM/ROM disassembly, and per-command
write auto-locking. Command handlers live in zero-wrapper Mixins (`cmd_debug.py`,
`cmd_fs.py`).
"""
from __future__ import annotations

import cmd
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from .analysis import SymbolTable, decode_debug_features, hexdump
from .cmd_debug import DebugCommandsMixin
from .cmd_fs import FsCommandsMixin
from .fxp2 import Fxp2Client
from .proto import Fxp2Error
from .sd import SdCardError, SdCardFs, format_sd_path
from .transport import PtpError

_HISTORY_PATH = Path.home() / ".z52_ptp_history"


def split_shell_commands(script: str) -> list[str]:
    """Split a `;`- or newline-separated command batch while respecting quotes."""
    out: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    escape = False
    for ch in script:
        if escape:
            buf.append(ch)
            escape = False
            continue
        if ch == "\\" and in_quote != "'":
            buf.append(ch)
            escape = True
            continue
        if in_quote:
            buf.append(ch)
            if ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            buf.append(ch)
            in_quote = ch
            continue
        if ch in (";", "\n"):
            item = "".join(buf).strip()
            if item and not item.startswith("#"):
                out.append(item)
            buf.clear()
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail and not tail.startswith("#"):
        out.append(tail)
    return out


_CMD_ALIASES: dict[str, str] = {
    "push-patch": "push_patch",
    "crash-dump": "crash",
    "bt": "stack",
    "x": "read",
    "cls": "clear",
}

_HELP_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Session & Info", ("info", "status", "sysregs", "unlock", "lock", "cancel")),
    ("Memory & Reversing", ("sym", "disasm", "read", "write", "dump", "find", "strings", "watch", "translate", "prop", "call")),
    ("RTOS & Logs", ("tasks", "stack", "log", "crash")),
    ("HW Debug & Observer", ("bp", "wp", "probe", "trace", "sample")),
    ("SD Card (SFTP)", ("slots", "pwd", "cd", "ls", "stat", "cat", "crc32", "push", "pull", "push_patch", "mkdir", "mv", "rm")),
    ("Local & Control", ("lcd", "shell", "clear", "help", "quit")),
)

_HELP_SHORT: dict[str, str] = {
    "info": "Device & FXP2 session",
    "status": "Live worker counters",
    "sysregs": "EL1 & HW debug regs",
    "unlock": "Unlock writes (session)",
    "lock": "Lock back to read-only",
    "cancel": "Abort in-flight RPC",
    "sym": "Search loaded symbols",
    "disasm": "Live disasm (+DWARF)",
    "read": "Hexdump EL1 memory (x)",
    "write": "Write RAM (no Flash)",
    "dump": "Save memory to file",
    "find": "Search hex/ASCII bytes",
    "strings": "Extract ASCII strings",
    "watch": "Poll diff / --struct",
    "translate": "VA -> PA (AT S1E1)",
    "prop": "Prop get/set/snap/diff",
    "call": "Call native EL1 func",
    "tasks": "List live RTOS tasks",
    "stack": "Task stack & bt",
    "log": "Read/follow RTOS/FX log",
    "crash": "VBAR & Crash Blackbox",
    "bp": "HW breakpoints (6/once)",
    "wp": "HW watchpoints (4/once)",
    "probe": "Hot-probes (x0/skip)",
    "trace": "EventTrace & latency",
    "sample": "LiveView ROI capture",
    "slots": "SD Slot A:/B: status",
    "pwd": "Print remote SD cwd",
    "cd": "Change remote SD dir",
    "ls": "List SD directory",
    "stat": "Stat remote SD path",
    "cat": "Preview SD text file",
    "crc32": "In-camera SD CRC32",
    "push": "Upload file to SD",
    "pull": "Download file from SD",
    "push_patch": "Verify & push WL.PATCH",
    "mkdir": "Create SD directory",
    "mv": "Rename SD file",
    "rm": "Remove SD file/dir",
    "lcd": "Change local host cwd",
    "shell": "Run host command (!)",
    "clear": "Clear screen (cls)",
    "help": "Show help [cmd]",
    "quit": "Exit shell (Ctrl-D)",
}


class _Style:
    """Zero-dependency ANSI color helper (auto-disabled on non-TTY / NO_COLOR)."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def prompt_wrap(self, code: str, text: str) -> str:
        """Wrap ANSI escapes with readline ignore markers (\\x01/\\x02) so cursor width stays exact."""
        if not self.enabled:
            return text
        return f"\x01\033[{code}m\x02{text}\x01\033[0m\x02"

    def bold(self, s: str) -> str: return self._wrap("1", s)
    def dim(self, s: str) -> str: return self._wrap("2", s)
    def red(self, s: str) -> str: return self._wrap("31", s)
    def bold_red(self, s: str) -> str: return self._wrap("1;31", s)
    def green(self, s: str) -> str: return self._wrap("32", s)
    def bold_green(self, s: str) -> str: return self._wrap("1;32", s)
    def yellow(self, s: str) -> str: return self._wrap("33", s)
    def bold_yellow(self, s: str) -> str: return self._wrap("1;33", s)
    def blue(self, s: str) -> str: return self._wrap("34", s)
    def bold_blue(self, s: str) -> str: return self._wrap("1;34", s)
    def magenta(self, s: str) -> str: return self._wrap("35", s)
    def cyan(self, s: str) -> str: return self._wrap("36", s)
    def bold_cyan(self, s: str) -> str: return self._wrap("1;36", s)


def _detect_color() -> bool:
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM", "") == "dumb":
        return False
    return sys.stdout.isatty()


class Z52PtpShell(DebugCommandsMixin, FsCommandsMixin, cmd.Cmd):
    """Interactive SSH/SFTP-like debugging console over a persistent FXP2 session."""

    intro = ""

    def __init__(
        self,
        client: Fxp2Client,
        *,
        staging_va: int | None = None,
        manifests: list[Path] | None = None,
        color: bool | None = None,
    ) -> None:
        super().__init__()
        self.client = client
        target = getattr(client, "target", None)
        self.sd = SdCardFs(client, staging_va=staging_va, target=target)
        self.syms = SymbolTable(manifests, target=target)
        self.cwd_drive = "A"
        self.cwd_rel = ""
        self._prev_cwd: tuple[str, str] | None = None
        self._explicit_unlock = False
        self._prop_snapshots: dict[str, dict[int, int]] = {}
        self.last_ok = True
        self.st = _Style(_detect_color() if color is None else color)
        self._update_prompt()
        self._init_readline()

    def _init_readline(self) -> None:
        try:
            import readline  # noqa: PLC0415

            if _HISTORY_PATH.is_file():
                readline.read_history_file(str(_HISTORY_PATH))
            readline.set_history_length(500)
        except Exception:
            pass

    def _save_history(self) -> None:
        try:
            import readline  # noqa: PLC0415

            readline.write_history_file(str(_HISTORY_PATH))
        except Exception:
            pass

    def _update_prompt(self) -> None:
        loc = format_sd_path(self.cwd_drive, self.cwd_rel)
        if self.st.enabled:
            brand = self.st.prompt_wrap("1;36", "z52")
            path_s = self.st.prompt_wrap("1;34", loc)
            mode_s = self.st.prompt_wrap("1;33", "[RW]") if self._explicit_unlock else "[RO]"
            arrow = self.st.prompt_wrap("1;32" if self.last_ok else "1;31", "❯")
            self.prompt = f"{brand} {path_s} {mode_s} {arrow} "
        else:
            lock_tag = " [RW]" if self._explicit_unlock else ""
            self.prompt = f"z52 [{loc}]{lock_tag}> "

    def _ok(self, msg: str) -> None:
        print(f"{self.st.bold_green('[+]')} {msg}")

    def _err(self, msg: str) -> None:
        err_st = _Style(self.st.enabled and sys.stderr.isatty())
        print(f"{err_st.bold_red('[!]')} {msg}", file=sys.stderr)

    def _hr(self, width: int = 68) -> str:
        return self.st.dim("─" * width)

    def _render_banner(self) -> None:
        h = self.client.hello()
        ident = self.client.identity()
        mode_plain = "RW" if h.write_unlocked else "RO"
        gate_plain = "OPEN" if h.gate_active else "CLOSED"
        loc = format_sd_path(self.cwd_drive, self.cwd_rel)

        target_name = getattr(getattr(self.client, "target", None), "name", "Nikon Z5 II (C1.20)")
        title = f"{target_name}  ·  FXP2 Interactive Debug Shell"
        l1_p = f"Session  FXP2 v{h.proto_ver} · sid={h.session_id} · gen={h.generation} · gate={gate_plain} · mode={mode_plain}"
        l1_s = (
            f"{self.st.bold('Session')}  FXP2 v{h.proto_ver} {self.st.dim('·')} sid={h.session_id} {self.st.dim('·')} gen={h.generation} "
            f"{self.st.dim('·')} gate={self.st.bold_green(gate_plain) if h.gate_active else self.st.bold_red(gate_plain)} "
            f"{self.st.dim('·')} mode={self.st.bold_yellow(mode_plain) if h.write_unlocked else self.st.green(mode_plain)}"
        )
        l2_p = f"Target   {ident.target} · ABI v{ident.abi_version} · loader={h.loader_id:#010x} · caps={h.caps:#x}"
        l2_s = (
            f"{self.st.bold('Target ')}  {self.st.bold(ident.target)} {self.st.dim('·')} ABI v{ident.abi_version} "
            f"{self.st.dim('·')} loader={self.st.cyan(f'{h.loader_id:#010x}')} {self.st.dim('·')} caps={self.st.cyan(f'{h.caps:#x}')}"
        )
        l3_p = f"Runtime  tid={ident.task_id} · ticks={h.task_ticks:,} · symbols={len(self.syms.name_to_va)} · cwd={loc}"
        l3_s = (
            f"{self.st.bold('Runtime')}  tid={ident.task_id} {self.st.dim('·')} ticks={h.task_ticks:,} "
            f"{self.st.dim('·')} symbols={self.st.yellow(str(len(self.syms.name_to_va)))} {self.st.dim('·')} cwd={self.st.bold_blue(loc)}"
        )
        inner_w = max(68, max(len(title), len(l1_p), len(l2_p), len(l3_p)) + 4)

        def _box_line(plain: str, styled: str | None = None) -> str:
            pad = inner_w - 2 - len(plain)
            body = styled if styled is not None else plain
            return f"{self.st.cyan('│')}  {body}{' ' * max(0, pad)}{self.st.cyan('│')}"

        print(self.st.cyan("╭" + "─" * inner_w + "╮"))
        print(_box_line(title, self.st.bold_cyan(title)))
        print(self.st.cyan("├" + "─" * inner_w + "┤"))
        print(_box_line(l1_p, l1_s))
        print(_box_line(l2_p, l2_s))
        print(_box_line(l3_p, l3_s))
        print(self.st.cyan("╰" + "─" * inner_w + "╯"))
        print("  Tab 补全 · help [cmd] 帮助 · !cmd 本机命令 · clear 清屏 · Ctrl-D 退出")
        print()

    def _print_hexdump(self, base_va: int, data: bytes) -> None:
        if not self.st.enabled:
            print(hexdump(base_va, data))
            return
        for off in range(0, len(data), 16):
            chunk = data[off : off + 16]
            hex_parts: list[str] = []
            asc_parts: list[str] = []
            for idx in range(16):
                if idx == 8:
                    hex_parts.append("")
                if idx < len(chunk):
                    b = chunk[idx]
                    hx = f"{b:02x}"
                    if b == 0x00:
                        hex_parts.append(self.st.dim(hx))
                        asc_parts.append(self.st.dim("."))
                    elif b == 0xFF:
                        hex_parts.append(self.st.magenta(hx))
                        asc_parts.append(self.st.dim("."))
                    elif 0x20 <= b <= 0x7E:
                        hex_parts.append(self.st.green(hx))
                        asc_parts.append(chr(b))
                    else:
                        hex_parts.append(self.st.cyan(hx))
                        asc_parts.append(self.st.dim("."))
                else:
                    hex_parts.append("  ")
            addr_s = self.st.cyan(f"{base_va + off:010x}:")
            bar = self.st.dim("|")
            print(f"{addr_s} {' '.join(hex_parts)}  {bar}{''.join(asc_parts)}{bar}")

    def _with_write(self, fn: Any) -> Any:
        """Execute a mutating operation with automatic per-command write lock unless explicitly unlocked."""
        if self._explicit_unlock:
            return fn()
        self.client.unlock_write()
        try:
            return fn()
        finally:
            try:
                self.client.lock_write()
            except Exception as exc:
                sys.stderr.write(f"[!] Warning: failed to re-lock write state: {exc}\n")

    def _split(self, arg: str) -> list[str]:
        return shlex.split(arg)

    def onecmd(self, line: str) -> bool:
        self.last_ok = True
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            return False
        # Normalize hyphenated command names (e.g. push-patch -> push_patch, crash-dump -> crash)
        parts = stripped.split(None, 1)
        head = _CMD_ALIASES.get(parts[0], parts[0])
        if head != parts[0]:
            line = head if len(parts) == 1 else f"{head} {parts[1]}"
        try:
            stop = super().onecmd(line)
            self._update_prompt()
            return stop
        except KeyboardInterrupt:
            self.last_ok = False
            self._update_prompt()
            print(f"\n{self.st.yellow('[interrupted]')}")
            return False
        except (ValueError, Fxp2Error, PtpError, SdCardError, OSError, TimeoutError) as exc:
            self.last_ok = False
            self._update_prompt()
            self._err(str(exc))
            return False

    def default(self, line: str) -> None:
        self.last_ok = False
        self._err(f"Unknown command: {line.strip()!r} (type 'help' for commands)")

    def do_help(self, arg: str) -> None:
        """Show categorized command help or detailed usage: help [cmd]"""
        topic = arg.strip()
        if topic:
            resolved = _CMD_ALIASES.get(topic, topic)
            fn = getattr(self, f"do_{resolved}", None)
            if fn is None:
                self.last_ok = False
                self._err(f"No help for unknown command {topic!r} (type 'help' for all commands)")
                return
            doc = (fn.__doc__ or "No documentation available.").strip()
            alias_note = f" (alias for {resolved})" if resolved != topic else ""
            print(f"{self.st.bold_cyan(topic)}{alias_note}")
            print(f"  {doc}")
            return
        print(self.st.bold_cyan("Nikon Z5 II FXP2 Debug Shell — Command Reference"))
        print(self._hr(74))
        for group_name, cmds in _HELP_GROUPS:
            print(f" {self.st.bold_yellow(group_name)}")
            row_items: list[str] = []
            for name in cmds:
                short_doc = _HELP_SHORT.get(name, "")
                cell = f"{self.st.bold_green(f'{name:<11s}')} {short_doc:<24s}"
                row_items.append(cell)
            for i in range(0, len(row_items), 2):
                pair = row_items[i : i + 2]
                print("   " + "  ".join(pair))
        print(self._hr(74))
        print(" Aliases: push-patch · crash-dump · bt -> stack · x -> read · cls -> clear")
        print(" Tip: 'help <cmd>' for full syntax; addresses accept symbols like fw_ptp_response+0x30")

    def complete_help(self, text: str, *_args: Any) -> list[str]:
        all_cmds = sorted({c for _, grp in _HELP_GROUPS for c in grp} | set(_CMD_ALIASES))
        return [c for c in all_cmds if c.startswith(text)]

    def do_clear(self, _arg: str) -> None:
        """Clear the terminal screen (alias: cls)."""
        if self.st.enabled:
            sys.stdout.write("\033[2J\033[H")
            sys.stdout.flush()

    def run_commands(self, commands: list[str], *, fail_fast: bool = True) -> int:
        """Execute a sequence of shell commands in one persistent session; return exit code."""
        rc = 0
        try:
            for item in commands:
                for subcmd in split_shell_commands(item):
                    stop = self.onecmd(subcmd)
                    if not self.last_ok:
                        rc = 1
                        if fail_fast:
                            return rc
                    if stop:
                        return rc
        finally:
            if self._explicit_unlock:
                try:
                    self.client.lock_write()
                except Exception:
                    pass
                self._explicit_unlock = False
        return rc

    @classmethod
    def command_help_summary(cls) -> str:
        """Return an offline command reference table without connecting to a camera."""
        lines = ["Nikon Z5 II FXP2 Unified Debug Shell Commands (interactive & -c / one-liner):"]
        seen: set[str] = set()
        for attr in sorted(dir(cls)):
            if not attr.startswith("do_"):
                continue
            name = attr[3:]
            if name in ("EOF", "exit", "x", "bt"):
                continue
            fn = getattr(cls, attr)
            if fn.__name__ in seen:
                continue
            seen.add(fn.__name__)
            doc = (fn.__doc__ or "").strip().splitlines()[0] if fn.__doc__ else ""
            lines.append(f"  {name:<12s} {doc}")
        lines.append("Aliases: push-patch -> push_patch | crash-dump -> crash | bt -> stack | x -> read | cls -> clear | exit -> quit")
        return "\n".join(lines)

    def emptyline(self) -> bool:
        return False

    # ---- Session & Info ----
    def do_info(self, _arg: str) -> None:
        """Show device info, FXP2 HELLO, and IDENTITY."""
        h = self.client.hello()
        ident = self.client.identity()
        gate_s = self.st.bold_green(str(h.gate_active)) if h.gate_active else self.st.bold_red(str(h.gate_active))
        wu_s = self.st.bold_yellow(str(h.write_unlocked)) if h.write_unlocked else self.st.green(str(h.write_unlocked))
        print(
            f"{self.st.bold_cyan(f'FXP2 v{h.proto_ver}')} sid={h.session_id} gen={h.generation} gate={gate_s} "
            f"task={h.task_running} (tid={ident.task_id}, ticks={h.task_ticks}) "
            f"write_unlocked={wu_s} loader_id={self.st.cyan(f'{h.loader_id:#010x}')} caps={self.st.cyan(f'{h.caps:#x}')}"
        )
        print(
            f"{self.st.bold('Target:')} {self.st.bold(ident.target)} abi=v{ident.abi_version} "
            f"profile={ident.profile} max_tskid={ident.max_tskid}"
        )

    def do_status(self, arg: str) -> None:
        """Show live FXP2 status and counters: status [--json]"""
        st = self.client.status()
        if "--json" in self._split(arg) or not self.st.enabled:
            print(json.dumps(st.__dict__, indent=2))
            return
        gate_s = self.st.bold_green("OPEN") if st.dbg_gate_active else self.st.bold_red("CLOSED")
        wu_s = self.st.bold_yellow("UNLOCKED") if st.write_unlocked else self.st.green("LOCKED (RO)")
        err_s = self.st.bold_yellow(str(st.err_cnt)) if st.err_cnt else self.st.green("0")
        ldr_s = self.st.green("loaded") if st.loader_loaded else self.st.red("unloaded")
        print(self.st.bold_cyan("FXP2 Runtime Status"))
        print(self._hr(64))
        print(f"  {self.st.bold('Session   :')} sid={st.session_id}  gen={st.generation}  gate={gate_s}  write={wu_s}")
        print(f"  {self.st.bold('Worker    :')} ticks={self.st.cyan(f'{st.task_ticks:,}')}  req_state={st.req_state}  loader={ldr_s}")
        print(
            f"  {self.st.bold('Counters  :')} hello={st.hello_cnt}  submit={st.submit_cnt}  fetch={st.fetch_cnt}  "
            f"ctrl={st.ctrl_cnt}"
        )
        print(
            f"  {self.st.bold('Execution :')} exec={self.st.green(str(st.exec_cnt))}  errors={err_s}  "
            f"gate_reject={st.gate_reject_cnt}  shoot_mode={st.shoot_mode}  disp_va={st.disp_va_state}"
        )

    def do_sysregs(self, _arg: str) -> None:
        """Read EL1 system registers (including DFR0 BRPs/WRPs and OSLSR_EL1)."""
        sr = self.client.sysregs()
        for k, v in sr.__dict__.items():
            print(f"  {k:<18s} = {self.st.cyan(f'{v:#018x}')}")
        brps, wrps, oslk = decode_debug_features(sr)
        oslk_s = self.st.green(str(oslk)) if oslk == 0 else self.st.yellow(str(oslk))
        print(f"  {self.st.bold('HW Debug:')} BRPs={self.st.bold_green(str(brps))} WRPs={self.st.bold_green(str(wrps))} OSLK={oslk_s}")

    def do_unlock(self, _arg: str) -> None:
        """Keep write access unlocked for this interactive session (auto-locks on exit)."""
        self.client.unlock_write()
        self._explicit_unlock = True
        self._update_prompt()
        self._ok("Write unlocked for session (auto-relocks on exit; Flash remains hard-forbidden)")

    def do_lock(self, _arg: str) -> None:
        """Re-lock session to read-only."""
        self.client.lock_write()
        self._explicit_unlock = False
        self._update_prompt()
        self._ok("Session locked to read-only")

    def do_cancel(self, _arg: str) -> None:
        """Cancel any in-flight FXP2 request and advance session generation."""
        w_en, gen, ticks = self.client.cancel()
        self._ok(f"Cancelled mailbox: write_unlocked={bool(w_en)} gen={gen} ticks={ticks}")

    # ---- Local Host & Control ----
    def do_lcd(self, arg: str) -> None:
        """Change local working directory: lcd [dir=~]"""
        os.chdir(arg.strip() or str(Path.home()))
        print(f"Local cwd: {self.st.cyan(os.getcwd())}")

    def do_shell(self, arg: str) -> None:
        """Run local host shell command (!cmd)."""
        if arg.strip():
            subprocess.run(arg, shell=True, check=False)

    def do_quit(self, _arg: str) -> bool:
        """Exit interactive shell (alias: exit, Ctrl-D)."""
        return True

    do_exit = do_quit
    do_EOF = do_quit

    def run(self) -> None:
        try:
            self._render_banner()
            self.cmdloop()
        finally:
            self._save_history()
            if self._explicit_unlock:
                try:
                    self.client.lock_write()
                except Exception:
                    pass
