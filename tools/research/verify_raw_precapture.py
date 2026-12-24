"""Read-only C1.20 MAIN analysis. No firmware builds, device access or patch output."""
from __future__ import annotations

import argparse
import itertools
import struct
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from z52patch.image import DATA_BYTES, DATA_VA, Image, branch, require  # noqa: E402


def pipeline(img: Image, base: int) -> dict[int, list[tuple[int, int]]]:
    """Count only direct callbacks and the action tables they reference."""
    found: dict[int, list[tuple[int, int]]] = {}
    for index in range(0x528 // 8):
        desc = img.u64(base + index * 8)
        if not desc:
            continue
        actions = img.u64(desc + 0x28)
        for start, size in ((desc, 0x50), (actions, 0x1E0)):
            if start:
                for va in range(start, start + size, 8):
                    target = img.u64(va)
                    if 0x40E60000 <= target < 0x40E90000:
                        found.setdefault(target, []).append((index, va))
    return found


def inspect(img: Image) -> None:
    normal = pipeline(img, 0xA02BE4FD0)
    tdec = pipeline(img, 0xA02BE8518)
    counts = len(normal), len(tdec), len(normal.keys() & tdec.keys())
    require(counts == (76, 48, 45), f"Unexpected pipeline counts {counts}")
    for fn, index in ((0x40E792F4, 50), (0x40E79364, 65)):
        require(fn not in tdec and [i for i, _ in normal[fn]] == [index], "RAW stage mismatch")
    print("Callbacks (normal, TDEC, common):", counts)
    for fn in sorted(tdec):
        if fn not in normal or fn in (0x40E771D8, 0x40E78E00) or 0x40E7E870 <= fn <= 0x40E7F578:
            for index, va in tdec[fn]:
                print(f"  [{index:2}] {va:#x} -> {fn:#x}", "common" if fn in normal else "TDEC only")
    for va, target in (
        (0x40F431B8, 0x41031CB8), (0x40F436CC, 0x40F663B0), (0x40F43774, 0x40F663B0),
        (0x40F66554, 0x40F57710), (0x40F5775C, 0x40E6E6B4),
        (0x40E77208, 0x40E772C0), (0x40E78E28, 0x40E772C0), (0x40E77330, 0x41020C0C),
        (0x41020F18, 0x41037B64), (0x41021270, 0x410394A0),
        (0x40E79308, 0x40E79040), (0x40E79378, 0x40E79040), (0x40E791F8, 0x40E54C34),
        (0x40E7EAB4, 0x40E7EB10), (0x40E7F0D8, 0x40E7EB10),
        (0x40E7EAE0, 0x406D49C4), (0x40E7F104, 0x406D49C4), (0x40E70CA0, 0x406D49C8),
        (0x40E765E0, 0x41026488), (0x40E719F8, 0x41026488),
        (0x40E66CC4, 0x41026488), (0x40E66CF0, 0x41026488),
    ):
        require(img.read(va, 4) == branch(va, target, link=True), f"BL mismatch at {va:#x}")
    require(img.u64(0xA02B47F60 + 3 * 8) == 0x40E98BFC, "mode 3 dispatch")
    require(img.u64(0xA02AF5F70 + 2 * 8) == 0x40E7EC5C, "kind 2 dispatch")
    for pid in (0x29, 0x35, 0x3E, 0x3F):
        desc = img.u64(0xA029826E8 + 8 * pid)
        print(f"  PID {pid:#x} @ {desc:#x} (+4,+8,+C):",
              *[hex(img.u32(desc + n)) for n in (4, 8, 12)])
    width, height = struct.unpack("<HH", img.read(0xA02BB28F8 + 4, 4))
    coefficient = img.u32(0xA02AF5310 + 2 * 4)
    capacity = img.u32(0xA02B46D40)
    length = (width * height * coefficient // 80) & 0x3FFFE00
    print(f"FX hypothesis {width}x{height}, k={coefficient}, length={length}, capacity={capacity}")
    require(length == 9186816 and capacity == 9308160, "FX model mismatch")
    pool = img.u64(0xA029826E8 + 8 * 0x3F)
    require(struct.unpack("<III", img.read(pool + 4, 12)) ==
            (450 * 0x470400, capacity // 2, 450), "PID 0x3F layout")
    require(img.u32(0xA02B6E540 + 0x128) == 0x201A, "FE quality property")


def inspect_loader(img: Image) -> None:
    """Compare subscriptions in memory only. Never emit a slot map or a patch."""
    from features import FEATURE_ORDER, PRESETS, resolve_features
    from z52patch.slots import LOADER_HOOK_SLOTS

    shared = {"og_cls", "og_reduced", "og_dims", "og_active", "nraw_rate",
              "og_coded", "og_plan", "og_budget", "og_nraw_hdr"}
    groups = defaultdict(list)
    sites = {}
    for slot in LOADER_HOOK_SLOTS:
        va, target = slot["call_va"], slot["orig_callee"]
        require(va not in sites, f"duplicate site {va:#x}")
        require(slot["link"] == (slot["kind"] == "bl"), slot["name"])
        sites[va] = slot
        require(img.read(va, 4) == branch(va, target, link=slot["link"]), slot["name"])
        stem, _, number = slot["name"].rpartition("_")
        name = stem if stem in shared and number.isdecimal() else slot["name"]
        groups[name].append(va)
    ids = {name: min(sites[va]["id"] for va in group) for name, group in groups.items()}
    require(len(set(ids.values())) == len(groups) and set(ids.values()) <= set(range(64)),
            "proposed slot IDs")
    require(ids["og_plan_type_mov"] == 19 and ids["settings_save"] == 62, "reserved slots")
    for name in shared:
        group = groups[name]
        require(len(group) > 1 and len({sites[v]["orig_callee"] for v in group}) == 1, name)
        require(all(sites[v]["kind"] in ("bl", "b_call") for v in group), name)
    cases = {tuple(f.name for f in resolve_features(list(req)))
             for n in range(1, len(FEATURE_ORDER) + 1)
             for req in itertools.combinations(FEATURE_ORDER, n)}
    for case in sorted(cases):
        signatures = defaultdict(list)
        for feature in resolve_features(list(case)):
            for hook in feature.hooks():
                site = sites[hook.target_va]
                require((hook.kind, hook.orig_callee) == (site["kind"], site["orig_callee"]),
                        f"{case}: {site['name']}")
                signatures[hook.target_va].append((hook.stage, hook.priority, hook.fn))
        for name, group in groups.items():
            ordered = {tuple(sorted(signatures[v], key=lambda h: h[:2])) for v in group}
            require(len(ordered) == 1, f"{case}: {name} differs")
            for stage in ("before", "after"):
                require(sum(h[0] == stage for h in signatures[group[0]]) <= 3,
                        f"{case}: {name} exceeds {stage} capacity")
        if case == PRESETS["full"]:
            print("Full subscriptions:", sum(map(len, signatures.values())), "->",
                  sum(len(signatures[group[0]]) for group in groups.values()))
    print(f"Sites={len(sites)}, groups={len(groups)}, resolved sets={len(cases)}")


def emulate(img: Image) -> None:
    """Run only stock instruction slices against synthetic memory, stopping before I/O."""
    try:
        import unicorn as uc
        from unicorn import arm64_const as reg
    except ImportError as exc:
        raise SystemExit("Optional --emulate requires unicorn (tested with 2.1.4)") from exc

    cpu = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
    for va, size, prot in (
        (0x40888000, 0x1000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),
        (0x40E50000, 0x50000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),
        (0x4101D000, 0x23000, uc.UC_PROT_READ | uc.UC_PROT_EXEC),
        (DATA_VA, DATA_BYTES, uc.UC_PROT_READ),
    ):
        cpu.mem_map(va, (size + 4095) & ~4095, prot)
        cpu.mem_write(va, img.read(va, size))
    scratch = 0x100000
    cpu.mem_map(scratch, 0x20000, uc.UC_PROT_READ | uc.UC_PROT_WRITE)
    stop = 0x40000000
    frame, meta, streams, job, block = [scratch + i for i in (0, 0x2000, 0x6000, 0x8000, 0x10000)]

    def put(va, value, n=4):
        cpu.mem_write(va, value.to_bytes(n, "little"))

    def get(va, n=4):
        return int.from_bytes(cpu.mem_read(va, n), "little")

    def run(start, *args, end=stop, saved=None):
        cpu.reg_write(reg.UC_ARM64_REG_SP, scratch + 0x20000)
        cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
        for i, value in {**dict(enumerate(args)), **(saved or {})}.items():
            cpu.reg_write(reg.UC_ARM64_REG_X0 + i, value)
        cpu.emu_start(start, end, count=3000)
        require(cpu.reg_read(reg.UC_ARM64_REG_PC) == end, f"slice did not end at {end:#x}")
        return cpu.reg_read(reg.UC_ARM64_REG_X0)

    # No hardware, RTOS, file service or size-estimation calls. Return 0 for
    # accounting/logging helpers. Record prepare arguments without writing a file.
    prepared = []
    released = []

    def stub(machine, address, size, user_data):
        if address == 0x41026488:
            released.append(machine.reg_read(reg.UC_ARM64_REG_X0))
        if address == 0x406D49C4:
            entry = machine.reg_read(reg.UC_ARM64_REG_X2) - 0x48
            prepared.append((get(entry + 0x48), machine.reg_read(reg.UC_ARM64_REG_X1),
                             get(entry, 8) - streams, entry - job))
        machine.reg_write(reg.UC_ARM64_REG_X0, 0)
        machine.reg_write(reg.UC_ARM64_REG_PC, machine.reg_read(reg.UC_ARM64_REG_LR))

    cpu.mem_map(0x406D4000, 4096, uc.UC_PROT_EXEC)
    for va in (0x40E72F30, 0x40E72F78, 0x406D49C0, 0x406D49C4, 0x40E85BCC, 0x40E85C1C,
               0x41026488):
        cpu.hook_add(uc.UC_HOOK_CODE, stub, begin=va, end=va)

    put(frame + 0x10, 12)
    index = run(0x40E861DC, frame)
    require(index == 2, "type 12 index")
    put(meta, 3)
    for area in (0, 1):
        put(meta + 8, area)
        run(0x410355C4, meta, frame + 0x70)
        require(struct.unpack("<IIHH", cpu.mem_read(frame + 0x70, 12)) == (3, 5, 6064, 4040),
                "synthetic HE block")
        put(frame + 0x80, block, 8)
        put(frame + 0xB8, index)
        run(0x40E550DC, frame, 1, streams, job, end=0x40E55338)
        require(get(frame + 0x88) == get(streams + 0x10) == 9186816, "TENC length")
    print("Unicorn: synthetic type 12, geometry indices 0/1 -> 9186816 B")
    for mode, area in itertools.product((0, 1, 3), (3, 4)):
        put(block, 3)
        put(block + 0x4C, area)
        put(block + 0x3B8, mode)
        put(block + 0x3C8, 1)
        run(0x41031F08, end=0x41031F7C, saved={19: block, 20: meta})
        require(get(meta + 0x294) == mode and get(meta + 0x2FC) == 1, "FE to BE mode transfer")
        require(get(meta + 0x298) == (2 if area == 4 else 0), "area-dependent field")
    print("Unicorn: FE +0x3B8/+0x3C8 -> BE metadata +0x294/+0x2FC, +0x298 depends on area")
    put(meta + 0x298, 0)
    put(meta + 0x2FC, 0)
    for mode, expected in ((0, [0, 2]), (1, [2]), (3, [0])):
        cpu.mem_write(streams, bytes(0x1000))
        put(meta + 0x294, mode)
        run(0x40E6E6B4, meta, meta + 0x26C, 0, streams)
        count = get(streams)
        require(count == len(expected), "member count")
        kinds = [get(streams + 8 + i * 16) for i in range(count)]
        require(kinds == expected, f"member kinds {kinds}")
        print(f"Unicorn: SDR mode {mode} -> {kinds} (sizes stubbed)")

    put(job + 0x18, frame, 8)
    put(frame + 0x710, meta, 8)
    # Start just after memset. Only compute addresses, never use the synthetic payload.
    cpu.mem_write(meta, bytes(0x3000))
    put(meta + 0x2A4, 4)
    put(block, 0x20000000, 8)
    # The stock budget reads two runtime sizes. Compare a zero baseline with
    # separate sentinels, without assuming a particular runtime pool layout.
    cpu.mem_map(0xA0408F000, 4096, uc.UC_PROT_READ)
    put(0xA0408F0B8, block, 8)
    put(block + 0x198, block + 0x400, 8)
    put(block + 0x1A0, block + 0x500, 8)
    for category, mode in ((0, 0), (3, 0), (3, 3)):
        put(meta, category)
        put(meta + 0x294, mode)
        require(run(0x40E738C8, frame) == int(mode == 0), "Y allocation predicate")
        budgets = []
        for first, second in ((0, 0), (512, 0), (0, 1024)):
            put(block + 0x408, first)
            put(block + 0x508, second)
            budgets.append(run(0x410206D8, meta, meta + 0x26C, 0))
        deltas = [n - budgets[0] for n in budgets[1:]]
        require(budgets[0] == (31794688 if mode == 0 else 17187328), "PID 0x3E budget")
        require(deltas == ([512, 1024] if mode == 0 else [0, 0]), "runtime sizes")
        cpu.mem_write(streams, bytes(0x1000))
        put(streams + 8, block, 8)
        run(0x41020CDC, end=0x41021350 if mode == 0 else 0x4102139C,
            saved={19: meta, 20: streams})
        require(get(streams + 0x38) != 0, "missing JPEG header")
        require(get(streams + 0x50) == (9308160 if mode == 0 else 0), "RAW capacity")
        require(bool(get(streams + 0x68, 8)) == (mode == 0), "RAW pointer")
        headers = get(streams + 0x58), get(streams + 0x100)
        require(headers == ((3, 1) if category == 0 else (0, 0)), "category header gate")
        print(f"Unicorn: category {category}, mode {mode}, RAW capacity={get(streams + 0x50)},"
              f" headers={get(streams + 0x58)},{get(streams + 0x100)},"
              f" PID 0x3E budget={budgets[0]} + deltas {deltas}")

    # Reuse the JPEG layout. These IDs are synthetic. No reservation is performed.
    jpeg_id, raw_id = 0x03200020, 0x03200022
    put(frame + 0x620, streams, 8)
    put(block + 8, block + 0x20, 8)
    put(block + 0x20, block + 0x200, 8)
    for base, offset in ((0x14, 0x628), (0x38, 0x648)):
        put(frame + base, 1)
        put(frame + base + 4, 2)
        put(frame + base + 8, jpeg_id)
        put(frame + base + 12, raw_id)
        put(frame + offset, block, 8)
        put(frame + offset + 8, block, 8)
    for route in (0, 1, 2):
        cpu.mem_write(job + 0xBC, bytes(0x1800))
        put(meta + 0x2494, route)
        run(0x40E7F180, end=0x40E7F214, saved={19: job, 21: frame})
        prepared.clear()
        run(0x40E7E9D0, job)
        run(0x40E7F008, job)
        expected = []
        for base in ([0xC0], [0xC28], [0xC0, 0xC28])[route]:
            expected.extend([(jpeg_id, 0, 0x38, base + 0x2D8), (raw_id, 1, 0x58, base)])
            pointers = [get(job + base + i * 8, 8) - streams for i in range(5)]
            require(pointers == [0x58, 0x120, 0x140, 0xE0, 0x100], "RAW preview pointers")
        require(prepared == expected, f"prepare arguments {prepared}")
        require(not any(cpu.mem_read(streams + 0x58, 32)), "builder filled empty strip")
        print(f"Unicorn: route {route} -> {len(prepared)} prepares, strip remains empty")
    put(meta + 0x131, 1, 1)
    prepared.clear()
    run(0x40E7E9D0, job)
    run(0x40E7F008, job)
    require(not prepared, "unexpected prepare when +0x131 is set")
    print("Unicorn: +0x131 set -> no prepare")

    # Independent control-flow test. The free stub records arguments only.
    for flag in (0, 1):
        released.clear()
        put(frame + 0x6C0, block, 8)
        put(job + 0x6560, flag, 8)
        run(0x40E765D4, end=0x40E765E8, saved={19: job, 23: frame})
        require(released == ([] if flag else [block]), "early release")
        require(get(frame + 0x6C0, 8) == (block if flag else 0), "TDEC pointer")
        run(0x40E719F0, end=0x40E71A00, saved={19: frame})
        require(released == [block] and not get(frame + 0x6C0, 8), "teardown")
    print("Unicorn: stock release branches with synthetic teardown, free stubbed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emulate", action="store_true")
    args = parser.parse_args()
    image = Image((ROOT / "local/unpacked_z52/eg2270_0120i0.bi").read_bytes()[:-2])
    inspect(image)
    inspect_loader(image)
    if args.emulate:
        emulate(image)
