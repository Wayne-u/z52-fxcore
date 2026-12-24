#!/usr/bin/env python3
"""End-to-end self-test for the Z5 II modular patch toolchain.

Verifies:
  1. Host unit tests under tests/ (incl. Loader v3 108 MB verify_package_pair, full dry-run, Unicorn)
  2. Clang AArch64 compilation & ELF relocation with named FW_FUNCS symbols
  3. Markdown links/anchors and FEATURE_STATUS vs build/loader manifest (tools/check_docs.py)
"""
from __future__ import annotations

import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import check_docs  # noqa: E402
from z52patch import compile_and_link  # noqa: E402
from z52patch.target import load_target  # noqa: E402

SAMPLE_C = r"""
extern void fw_fwchk_clear_ctx(void);

__attribute__((section(".text.entry")))
unsigned int z52_selftest_entry(unsigned int x) {
    if (x == 0xDEADBEEFu) {
        fw_fwchk_clear_ctx();
    }
    return x + 0x120u;
}
"""


_RAN_RE = re.compile(r"Ran (\d+) test")
_SKIP_RE = re.compile(r"skipped=(\d+)")


def _run_test_module(mod: str, env: dict[str, str]) -> tuple[str, int, float, int, int, str]:
    t0 = time.monotonic()
    res = subprocess.run(
        [sys.executable, "-B", "-m", "unittest", f"tests.{mod}"],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    dt = time.monotonic() - t0
    combined = res.stderr + ("\n" + res.stdout if res.stdout.strip() else "")
    m_ran = _RAN_RE.search(res.stderr)
    m_skip = _SKIP_RE.search(res.stderr)
    ran = int(m_ran.group(1)) if m_ran else 0
    skipped = int(m_skip.group(1)) if m_skip else 0
    return mod, res.returncode, dt, ran, skipped, combined


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="End-to-end self-test for Z5 II toolchain")
    ap.add_argument("--serial", action="store_true", help="Run unit tests serially in one process")
    ap.add_argument("-j", "--jobs", type=int, default=min(8, os.cpu_count() or 4), help="Parallel test workers")
    ns = ap.parse_args(argv)

    t_start = time.monotonic()
    print("[1/3] Running host unit tests under tests/...")
    if ns.serial or ns.jobs <= 1:
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test_*.py")
        if not unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful():
            sys.exit(1)
    else:
        _HEAVY_FIRST = (
            "test_toolchain",
            "test_build_plan_and_target",
            "test_wl_patch",
            "test_png_service",
            "test_raw_precapture",
            "test_multi_menu",
        )
        all_mods = sorted(p.stem for p in (ROOT / "tests").glob("test_*.py"))
        rank = {name: i for i, name in enumerate(_HEAVY_FIRST)}
        mods = sorted(all_mods, key=lambda name: (rank.get(name, len(_HEAVY_FIRST)), name))
        total_ran = 0
        total_skip = 0
        failed: list[tuple[str, str]] = []
        with tempfile.TemporaryDirectory(prefix="z52_selftest_cache_") as cache_dir:
            worker_env = dict(os.environ, Z52_TEST_LOADER_CACHE=cache_dir)
            with concurrent.futures.ThreadPoolExecutor(max_workers=ns.jobs) as pool:
                results = dict(
                    (mod, (rc, dt, ran, skipped, output))
                    for mod, rc, dt, ran, skipped, output in pool.map(
                        lambda m: _run_test_module(m, worker_env), mods
                    )
                )
        for mod in all_mods:
            rc, dt, ran, skipped, output = results[mod]
            total_ran += ran
            total_skip += skipped
            tag = "OK" if rc == 0 else "FAIL"
            skip_note = f", skipped={skipped}" if skipped else ""
            print(f"      [{tag}] tests.{mod} ({ran} tests{skip_note}, {dt:.1f}s)")
            if rc != 0:
                failed.append((mod, output))
        if failed:
            for mod, output in failed:
                print(f"\n=== FAILURE: tests.{mod} ===\n{output}", file=sys.stderr)
            sys.exit(1)
        print(f"      Ran {total_ran} tests across {len(mods)} modules in {time.monotonic() - t_start:.1f}s (skipped={total_skip})")

    print("[2/3] Compiling & linking AArch64 C unit with named FW_FUNCS symbols...")
    target = load_target()
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "selftest.c"
        src.write_text(SAMPLE_C, encoding="utf-8")
        blob, syms, relocs = compile_and_link(
            src,
            cave_va=target.budgets.cave_code_start,
            limit_va=target.budgets.cave_code_start + 0xC000,
            entry="z52_selftest_entry",
            external_symbols=dict(target.fw_funcs),
        )
    print(f"      Linked {len(blob)} bytes, relocs={len(relocs)}, entry={syms['z52_selftest_entry']:#x}")

    print("[3/3] Checking documentation links and FEATURE_STATUS consistency...")
    if check_docs.main([]) != 0:
        sys.exit(1)
    print("ALL Z5 II TOOLCHAIN & MODULAR FEATURE CHECKS PASSED!")


if __name__ == "__main__":
    main()
