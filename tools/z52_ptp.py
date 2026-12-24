#!/usr/bin/env python3
"""Unified CLI entrypoint for Nikon Z5 II (C1.20) `--profile debug` FXP2 USB/PTP.

Three modes over a single transport (--wpd / --usb / --usbip / --ssh):
  1. Interactive SSH/SFTP-style debug shell (default or `shell`):
       python3 tools/z52_ptp.py --wpd
       python3 tools/z52_ptp.py --wpd shell
  2. Standard AArch64 GDB RSP live-inspection server (`gdb-stub`):
       python3 tools/z52_ptp.py --wpd gdb-stub --port 2345
  3. One-liner / multi-command batch execution (reuses Z52PtpShell in 1 session):
       python3 tools/z52_ptp.py --wpd info
       python3 tools/z52_ptp.py --wpd disasm fw_ptp_response 12
       python3 tools/z52_ptp.py --wpd push-patch
       python3 tools/z52_ptp.py --wpd -c "cd Z52; ls; crc32 WL.PATCH"

Run `python3 tools/z52_ptp.py --help-cmds` to list all shell commands offline.
"""
from __future__ import annotations

import argparse
import base64
import json
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.ptp import (  # noqa: E402
    Fxp2Client,
    Fxp2Error,
    LibUsbTransport,
    ProcessTransport,
    PtpError,
    PtpTransport,
    QemuUsbIpTransport,
    SdCardError,
    WslWpdTransport,
    Z52PtpShell,
    serve_gdb_stub,
)
from z52patch.target import DEFAULT_TARGET_ID, load_target  # noqa: E402


def _open_transport(args: argparse.Namespace) -> PtpTransport:
    if args.usbip:
        return QemuUsbIpTransport(args.usbip, timeout=args.timeout)
    if args.usb:
        return LibUsbTransport(timeout_ms=int(args.timeout * 1000))
    if args.wpd:
        return WslWpdTransport()
    if args.ssh:
        return ProcessTransport(args.ssh)
    raise ValueError("Select a transport: --wpd, --usb, --usbip <sock>, or --ssh <cmd>")


def _run_stdio_bridge(transport: PtpTransport) -> int:
    """JSON-line stdio proxy matching ProcessTransport (`--ssh`) protocol."""
    sys.stdout.write("READY\n")
    sys.stdout.flush()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req = json.loads(line)
        if req.get("quit"):
            break
        try:
            data_b64 = req.get("data_b64")
            resp = transport.transaction(
                int(req["op"]),
                [int(x) for x in req.get("params", [])],
                data=base64.b64decode(data_b64) if data_b64 is not None else None,
                expect_data=bool(req.get("expect_data", False)),
            )
            out = {
                "ok": True,
                "code": resp.code,
                "params": list(resp.params),
                "data_b64": base64.b64encode(resp.data).decode("ascii"),
            }
        except Exception as exc:
            out = {"ok": False, "error": str(exc)}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()
    return 0


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Nikon Z5 II C1.20 FXP2 Unified Debug Tool (shell / gdb-stub / batch one-liner)",
        epilog="Examples:\n"
        "  z52_ptp.py --wpd                              # Interactive debug shell\n"
        "  z52_ptp.py --wpd gdb-stub --port 2345         # Standard AArch64 GDB RSP server\n"
        "  z52_ptp.py --wpd -c 'cd Z52; ls; crc32 WL.PATCH'\n"
        "  z52_ptp.py --wpd disasm fw_ptp_response 12\n"
        "  z52_ptp.py --help-cmds                        # List all shell commands offline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    tgrp = p.add_mutually_exclusive_group()
    tgrp.add_argument("--wpd", action="store_true", help="WSL2 -> Windows WPD MTP/PTP bridge")
    tgrp.add_argument("--usb", action="store_true", help="Direct Linux USB bulk PTP (pyusb)")
    tgrp.add_argument("--usbip", metavar="SOCK", help="QEMU USB/IP Unix socket path")
    tgrp.add_argument("--ssh", metavar="CMD", help="Remote stdio proxy (e.g. 'ssh host python3 tools/z52_ptp.py --usb --stdio')")

    p.add_argument(
        "--target",
        default=DEFAULT_TARGET_ID,
        help=f"Firmware target profile ID under firmware/<target>/ (default: {DEFAULT_TARGET_ID})",
    )
    p.add_argument("--timeout", type=float, default=5.0, help="PTP transport timeout seconds (default: 5.0)")
    p.add_argument("--stdio", action="store_true", help="Run JSON-line stdio bridge server (for remote --ssh)")
    p.add_argument("--help-cmds", action="store_true", help="Print full shell command reference offline and exit")
    p.add_argument("-c", "--command", action="append", default=[], help="Execute shell command(s) (';'-separated) in 1 session and exit")
    p.add_argument("--keep-going", action="store_true", help="Continue remaining -c commands after an error")
    p.add_argument("--manifest", action="append", default=[], help="Extra build manifest.json for symbol resolution")
    p.add_argument("cmd", nargs=argparse.REMAINDER, help="Optional: 'shell', 'gdb-stub [opts]', or any shell command one-liner")
    return p


def _parse_gdb_stub_args(argv: list[str]) -> argparse.Namespace:
    gp = argparse.ArgumentParser(prog="z52_ptp.py gdb-stub", description="Standard AArch64 GDB RSP live-inspection server")
    gp.add_argument("--host", default="127.0.0.1", help="TCP listen host (default: 127.0.0.1)")
    gp.add_argument("--port", type=int, default=2345, help="TCP listen port (default: 2345)")
    gp.add_argument("--allow-write", action="store_true", help="Allow GDB memory writes M/X (Flash still hard-forbidden)")
    gp.add_argument("--once", action="store_true", help="Exit after serving one GDB client session")
    return gp.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.help_cmds:
        print(Z52PtpShell.command_help_summary())
        return 0
    if not args.command and args.cmd and args.cmd[0] == "help":
        # Allow `z52_ptp.py help [cmd]` offline without opening a camera transport
        if len(args.cmd) == 1:
            print(Z52PtpShell.command_help_summary())
            return 0
        topic = args.cmd[1]
        from tools.ptp.shell import _CMD_ALIASES  # noqa: PLC0415
        resolved = _CMD_ALIASES.get(topic, topic)
        fn = getattr(Z52PtpShell, f"do_{resolved}", None)
        if fn is None:
            print(f"[!] Unknown command: {topic!r} (run 'z52_ptp.py --help-cmds' for all commands)", file=sys.stderr)
            return 1
        doc = (fn.__doc__ or "No documentation available.").strip()
        alias_note = f" (alias for {resolved})" if resolved != topic else ""
        print(f"{topic}{alias_note}\n  {doc}")
        return 0

    try:
        target = load_target(args.target)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    manifests = [Path(m) for m in args.manifest] if args.manifest else None
    rest = list(args.cmd)
    if rest and rest[0] == "--":
        rest = rest[1:]

    try:
        with _open_transport(args) as transport:
            if args.stdio:
                return _run_stdio_bridge(transport)
            client = Fxp2Client(transport, target=target)

            # Mode 1: GDB RSP server
            if not args.command and rest and rest[0] == "gdb-stub":
                gargs = _parse_gdb_stub_args(rest[1:])
                serve_gdb_stub(
                    client,
                    host=gargs.host,
                    port=gargs.port,
                    allow_write=gargs.allow_write,
                    manifests=manifests,
                    once=gargs.once,
                )
                return 0

            shell = Z52PtpShell(client, manifests=manifests)

            # Mode 2: Batch -c or direct one-liner pass-through to Z52PtpShell
            batch = list(args.command)
            if rest and not (len(rest) == 1 and rest[0] == "shell"):
                # Strip legacy `--confirm-write` / `--confirm-call` flags if passed
                filtered = [t for t in rest if t not in ("--confirm-write", "--confirm-call")]
                if filtered and filtered[0] == "sd" and len(filtered) >= 2:
                    filtered = filtered[1:]
                batch.append(" ".join(shlex.quote(t) for t in filtered))

            if batch:
                return shell.run_commands(batch, fail_fast=not args.keep_going)

            # Mode 3: Interactive persistent shell
            shell.run()
            return 0
    except (Fxp2Error, PtpError, SdCardError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
