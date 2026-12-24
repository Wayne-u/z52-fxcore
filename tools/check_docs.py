#!/usr/bin/env python3
"""Check repository Markdown documentation for broken links and stale facts.

Checks:
  1. Every relative Markdown link points to an existing file or directory.
  2. Every ``#anchor`` on a Markdown target matches a heading (GitHub slug rules).
  3. Optional: if ``build/loader/loader_manifest.json`` exists, the
     ``loader_id`` and slot count in ``docs/CHANGELOG.md`` match it, and no
     other active documentation file hardcodes that ``loader_id``.

Exit status 0 when clean, 1 when any problem is reported.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".git", "build", "local", "unpacked_z52", "gen", "node_modules", "__pycache__"}
LINK_RE = re.compile(r"(?<!!)\[(?:[^\]\[]|\[[^\]]*\])*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def md_files(root: str) -> list[str]:
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        for f in files:
            if f.endswith(".md"):
                out.append(os.path.join(d, f))
    return sorted(out)


def strip_fences(lines: list[str]) -> list[tuple[int, str]]:
    kept, in_fence = [], False
    for i, line in enumerate(lines, 1):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            kept.append((i, line))
    return kept


def slugify(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)  # links -> text
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("`", "").strip().lower()
    out = []
    for ch in text:
        if ch in " -":
            out.append("-")
        elif ch == "_" or ch.isalnum():
            out.append(ch)
        else:
            cat = unicodedata.category(ch)
            if cat.startswith(("L", "N", "M")):
                out.append(ch)
    return "".join(out)


_anchor_cache: dict[str, set[str]] = {}


def anchors(path: str) -> set[str]:
    if path in _anchor_cache:
        return _anchor_cache[path]
    seen: dict[str, int] = {}
    result: set[str] = set()
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    for _, line in strip_fences(lines):
        m = HEADING_RE.match(line)
        if not m:
            for a in re.findall(r"<a\s+(?:name|id)=\"([^\"]+)\"", line):
                result.add(a)
            continue
        slug = slugify(m.group(2))
        n = seen.get(slug, 0)
        seen[slug] = n + 1
        result.add(slug if n == 0 else f"{slug}-{n}")
    _anchor_cache[path] = result
    return result


def check_links(root: str) -> list[str]:
    problems = []
    for path in md_files(root):
        rel = os.path.relpath(path, root)
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        for lineno, line in strip_fences(lines):
            line = re.sub(r"`[^`]*`", "", line)
            for target in LINK_RE.findall(line):
                if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                    continue
                p, _, anchor = target.partition("#")
                dest = path if not p else os.path.normpath(os.path.join(os.path.dirname(path), p))
                if not os.path.exists(dest):
                    problems.append(f"{rel}:{lineno}: missing target {target}")
                    continue
                if anchor and dest.endswith(".md") and not re.match(r"^L\d+", anchor):
                    if anchor.lower() not in anchors(dest):
                        problems.append(f"{rel}:{lineno}: missing anchor {target}")
    return problems


def check_status(root: str) -> list[str]:
    manifest = os.path.join(root, "build", "loader", "loader_manifest.json")
    changelog = os.path.join(root, "docs", "CHANGELOG.md")
    if not (os.path.exists(manifest) and os.path.exists(changelog)):
        return []
    with open(manifest, encoding="utf-8") as fh:
        data = json.load(fh)
    with open(changelog, encoding="utf-8") as fh:
        text = fh.read()
    problems = []
    lid = str(data.get("loader_id", "")).lower()
    if lid and lid not in text.lower():
        problems.append(f"docs/CHANGELOG.md: loader_id {lid} from build/loader manifest not mentioned")
    count = data.get("slot_count")
    if count is not None and not re.search(rf"\b{count}\s*(?:/\s*(?:64|128)\s*)?(?:个)?(?:逻辑)?槽", text):
        problems.append(f"docs/CHANGELOG.md: slot count {count} from build/loader manifest not mentioned")
    if lid:
        for path in md_files(root):
            rel = os.path.relpath(path, root)
            if rel == os.path.join("docs", "CHANGELOG.md") or rel.startswith(os.path.join("docs", "archive")):
                continue
            with open(path, encoding="utf-8") as fh:
                other = fh.read().lower()
            if lid in other:
                problems.append(f"{rel}: hardcoded loader_id {lid} (keep build snapshot only in docs/CHANGELOG.md)")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-manifest", action="store_true", help="skip the manifest consistency check")
    args = ap.parse_args(argv)
    problems = check_links(ROOT)
    if not args.no_manifest:
        problems += check_status(ROOT)
    for p in problems:
        print(p)
    n = len(md_files(ROOT))
    print(f"check_docs: {n} files, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
