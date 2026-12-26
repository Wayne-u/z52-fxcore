<div align="center">

# Nikon Z5 II C1.20 Custom Firmware Toolchain

[简体中文](README.md) · English

**An open-source FXCore toolkit for firmware research and AArch64 patch development on the Nikon Z5 II C1.20**

Build **a standalone static firmware image** or pair the **FXCore resident Loader (frozen ABI v3)** with **a dynamic patch on an SD card**.

[![Target](https://img.shields.io/badge/Target-Nikon%20Z5%20II%20C1.20-007ACC?style=flat-square)](#)
[![Arch](https://img.shields.io/badge/Arch-AArch64%20EXPEED%207-4B5563?style=flat-square)](#)
[![Runtime](https://img.shields.io/badge/Patch-Pure--RO%20(data%3D0%2C%20bss%3D0)-16A34A?style=flat-square)](#)
[![Project](https://img.shields.io/badge/Nature-Non--Profit%20%2F%20Research-EA580C?style=flat-square)](#nonprofit-status-and-disclaimer)

[Features](#features) · [Quick start](#quick-start) · [Build modes](#build-modes) · [Camera menus](#camera-menus) · [Feature status](docs/FEATURE_STATUS.md) · [Documentation](docs/README.md) · [Development guidelines](AGENTS.md)

</div>

---

> [!WARNING]
> **For research and education only. Use at your own risk.**
> - The repository excludes Nikon firmware, keys, private dumps and copyrighted assets. You must obtain all original materials legally.
> - Keep the default `.DO_NOT_FLASH` suffix on firmware packages. QEMU can boot the EXPEED 7 MAIN image (`.bi`) directly. Package verification checks the file structure only. **It cannot guarantee that flashing is safe.**
> - In dynamic mode, the camera's Loader and `WL.PATCH` must have identical `loader_id` values. If the Loader ABI or slot table changes, you must reflash the matching `eg2270_loader.bi`.

---

## Features

The `full` preset includes all eleven modules below. See [feature status](docs/FEATURE_STATUS.md) for verification results and hardware limits.

| Area | Feature | How it works |
| --- | --- | --- |
| Deployment | **FXCore resident Loader and SD patch** | Flash the Loader once (frozen ABI v3, `--profile release\|debug` isolation, 128 single-entry slots, passive `sd_mount_state` mount-generation tracking), then load a Pure-RO `SD:/Z52/WL.PATCH` with a matching `loader_id`. The camera retains stock behavior if the card or patch is missing, validation fails or `WL.SKIP` is present. |
| Core | **Startup and persistence (`gate`)** | Controls startup, clears state on warm wake (64 KiB primary state RAM + 128 KiB extended feature RAM), saves settings via typed SNOR Words 1–4 and optional dual-copy card config (`Z5CF`), runs declarative bilingual menus (8-level ViewStack), reports status on the firmware version page (`0x2ED`) and arbitrates Live View frame processing. |
| Recording | **Multi-Log (`log`)** | Adds **S-Log3** and **Log3G10** alongside N-Log. Calibration used a 40-patch color chart and ΔE00. |
| Monitoring | **16 video LUT slots (`log_lut`)** | Built-in `01: Rec.709` uses 0% CPU hardware DISP View Assist; slots `02–16` are imported directly on-camera from `SD:/IMPORT/VIDEO/*.cube` and baked into 17³ tetrahedral `.ZVL` v3 files in `Z52/LIB/VIDEO/`. Scrolling selector and 2-tap delete; active in Log tone only (automatically bypassed in SDR/H.264/HLG). |
| Video | **N-RAW OpenGate (`nraw_opengate`)** | Enables FX `6K` and `4K` in `3:2` OpenGate and `16:9` at `24p`, `25p` or `30p`. Includes four bitrate settings (`Normal`, `Basic`, `Low`, `Fine`), compatible settings storage and MP4 proxy sample aspect ratio (SAR) correction to `27:32`. |
| Photo color | **16 photo 3D LUT slots (`photo_lut`)** | Slots `01–16` imported directly on-camera from `SD:/IMPORT/PHOTO/*.cube` (OKLab-fitted 4-strength MIPU 2A `.ZPL` stored in `Z52/LIB/PHOTO/`). Scrolling selector and 2-tap delete; hardware `MIPU_LV` preview and still `MIPU 2A` grading support `25%`/`50%`/`75%`/`100%` strength, native Neutral (`0x03C2`) Stage-0 base injection with Stage-2 isolation and the HUD `[PC] LUT` icon. |
| Photo effects | **Mist and film grain (`photo_fx`)** | White/Black Mist (`1/4`, `1/2`, `1`) and Film Grain (Fuji 400 / HP5, `Low`/`Med`/`High`). Retained-frame Live View preview on slots 53/17, a 16-pixel NEON kernel and single-shot JPEG pre-encode. OSD badges `(MIST)`/`(GRN)`/`(M+G)` sit below Assist. HSFC+ C15/C30 automatically bypass preview, badge and JPEG, then resume in other release modes. |
| Live Photo | **Continuous Live Photo (`live_photo`)** | Hardware EXPEED 7 Wave5 HEVC (`1280×852 @ 20 Mbps`) 3 s rolling ring buffer + 48 kHz stereo audio (Apple `lpcm` `.MOV` and/or Android `mp4a` AAC-LC embedded `LVP_####.JPG`) + shutter mute. Stored under hidden `DCIM/100LIVE_/`, displays an `◎ LIVE` playback badge, and plays back with sound via `REC` using stock MoviePlay. |
| Bursts | **RAW pre-release capture (`raw_precapture`)** | Captures HE `RAW+NORMAL` or `RAW` without recompression in `C15` and `C30`. Uses the camera's image quality, release mode and `d3` timing controls. |
| Exposure | **Live View false color (`false_color`)** | Renders `ARRI IRE` or `SmallHD IRE` at 60 fps and pauses the video monitoring LUT while active. |
| Audio | **16 electronic shutter sound slots (`shutter_sound`)** | 48 kHz, 16-bit stereo: built-in presets `01–03` (`Leica M`, `Mech DSLR`, `Film Click`) plus slots `04–16` imported on-camera from `SD:/IMPORT/SOUND/*.wav` (converted to `.ZSM` in `Z52/LIB/SOUND/`). Disabled in silent mode. |
| Interface | **Chinese UI and Live View HUD (`ui_zh` / HUD)** | Static builds support Simplified Chinese and English ASCII font fixes through `ui_zh`. The HUD shows `6K`/`4K` OpenGate icons, `S·LOG3`/`LOG3G10` names, `(FC)`/`(LUT)` badges and the `[PC] LUT` Picture Control icon. |
| Debugging | **USB/PTP debug & observer (`--profile debug`)** | Debug-profile only (zero bytes in `release`): `WL.DBG`-gated interactive `z52_ptp.py` shell, standard AArch64 GDB RSP stub, 3-core HW breakpoints/watchpoints, EventTrace/hot-probes and 2×256 KiB async SD I/O. See [debug tooling](docs/DEBUG_TOOLING.md). |

> [!NOTE]
> **Known limits.** MP4 proxy correction changes only the SAR in the H.264 SPS. Encoded resolution stays at `1920×1080`. RAW pre-release capture requires HE compression. Long C30 RAW+JPEG bursts can outpace SD writes. Photo mist/film grain pause Live View preview and badges in HSFC+ C15/C30 (JPEG is bypassed as well) and resume in other release modes. FX 6K60 and 4K60 are unsupported. See [feature status](docs/FEATURE_STATUS.md) for hardware limits and planned work.

---

## Quick start

Run commands from the repository root. Install Python 3, `cryptography`, `clang` with `aarch64-none-elf` support, `llvm-objdump-21` and `llvm-readelf-21`. Keep the original materials locally as read-only inputs in `local/origin_bin/Z5_2_0120.bin`, `local/unpacked_z52/` and `local/keys_backup/` (`local/` is gitignored; never commit or share keys, original images or private dumps). For host tests or QEMU development without `local/keys_backup/`, `local/unpacked_z52/eg2270_0120i0.bi` alone suffices with `--eg-only` to emit `eg2270_*.bi` and `loader_manifest.json` (skipping encrypted `.bin` repack) and continue with `--build-patch`.

```bash
python3 patch.py --list
python3 patch.py --preset full --dry-run
PYTHONDONTWRITEBYTECODE=1 python3 tools/selftest.py
```

| Preset | Modules | Purpose |
| --- | --- | --- |
| `base` | `gate` | Startup controls, persistence, version page and Live View frame handling |
| `log` | `base` + `log` | Multi-Log recording with N-Log, S-Log3 and Log3G10 |
| `default` | `log` + `ui_zh` | Adds Simplified Chinese and font fixes in static builds only |
| `full` | All eleven modules | `gate`, `log`, `false_color`, `log_lut`, `ui_zh`, `shutter_sound`, `photo_lut`, `photo_fx`, `nraw_opengate`, `raw_precapture`, `live_photo` |

To check one module, run `python3 patch.py --features log_lut --dry-run`. The resolver adds `gate` and `log` and checks RAM allocations and image edit ranges.

---

## Build modes

| Scenario | Build | Archive together |
| --- | --- | --- |
| Debug in QEMU or modify stock read-only tables with `ui_zh` | Static (`--preset full`) | `eg2270_full.bi`, encrypted package with `.DO_NOT_FLASH` and `manifest.json` |
| Deploy FXCore Loader for the first time or change its slot table, ABI or profile | Run `--build-loader`, then `--build-patch` (defaults to `--profile release`) | `eg2270_loader.bi`, `loader_manifest.json`, `Z52/WL.PATCH` and `patch_manifest.json` |
| Update dynamic features with a matching resident Loader (ABI v3) already installed | Run `--build-patch` with the installed version's `--loader-manifest` | Original `loader_manifest.json`, new `Z52/WL.PATCH`, `patch_manifest.json` and `gen/` |

> [!TIP]
> The `full` preset depends on the build mode. In dynamic mode, `gate` lives in the Loader. Installing `ui_zh` requires changes to read-only font and pointer tables, beyond what an SD patch can do. See the [build process](docs/ARCHITECTURE.md#从构建命令到相机启动).

**1. Static firmware** — All selected features are built into the firmware without requiring `SD:/Z52/WL.PATCH` (works across SD card swaps/formats; QEMU can also boot the MAIN image at `build/full/eg2270_full.bi`).

```bash
python3 patch.py --preset full --out-dir build/full --emit-fxpatch
```

**2. FXCore resident Loader (ABI v3) and dynamic patch** — Defaults to `--profile release` and `--target z52_c120`; the builder validates the ABI v3 Loader manifest before atomically publishing `WL.PATCH` (`--profile debug` isolates outputs to `build/loader_debug` / `build/sd_card_debug` with a distinct `loader_id`).

```bash
python3 patch.py --build-loader --out-dir build/loader --emit-fxpatch
# Keyless QEMU build of eg2270_loader.bi + loader_manifest.json (skips encrypted .bin; mutually exclusive with --emit-fxpatch):
# python3 patch.py --build-loader --out-dir build/loader --eg-only
python3 patch.py --build-patch --preset full \
  --loader-manifest build/loader/loader_manifest.json --out-dir build/sd_card
```

**3. Keyless end-user reconstruction (`.fxpatch` / `z52.ciphertext-patch/v1`)** — `--emit-fxpatch` emits a deterministic ciphertext differential archive only after `verify_package_pair` passes (zero keys, zero salts, zero unmodified stock plaintext). End users need only the official stock `Z5_2_0120.bin` and the `.fxpatch` file to reconstruct a byte-verified firmware package locally:

- **GUI (cross-platform offline single-file HTML)**: Open [tools/z52_patcher.html](tools/z52_patcher.html) directly in any modern browser on Windows, macOS, or Linux (zero external requests or uploads, system light/dark theme, Chinese/English toggle, built-in pure-JS SHA-256 fallback for `file://`, `.DO_NOT_FLASH` safety suffix by default, optional `WL.PATCH` ABI v3 / `loader_id` pairing check, and feature highlights).
- **CLI (stdlib-only Python, with `fsync` + full-file readback verification)**:

```bash
python3 tools/z52_patcher.py inspect Z5_2_0120_loader.fxpatch
python3 tools/z52_patcher.py apply Z5_2_0120.bin Z5_2_0120_loader.fxpatch
```

- **Pairing and fallback.** The Loader rejects a mismatched `loader_id` or invalid CRC. A missing card or file, failed validation or the presence of `Z52/WL.SKIP` restores stock behavior. The Loader also recognizes FAT32 short names `WL~1.PAT` / `WL.PAT` and `WL~1.SKI` / `WL.SKI`.
- **Keep previous manifests.** Never overwrite the `loader_manifest.json` for the installed Loader. The builder can only verify the supplied manifest. It cannot read the camera directly.

### SD card layout

```text
IMPORT/                     User source files (read-only on camera; never modified or deleted)
├── PHOTO/*.cube            Source 3D LUTs for photo import (17³ / 33³ / 65³ .cube)
├── VIDEO/*.cube            Source 3D LUTs for video monitoring import (17³ / 33³ / 65³ .cube)
└── SOUND/*.wav             Source shutter sounds (8/16/24-bit mono/stereo .wav)

Z52/
├── WL.PATCH                Dynamic Pure-RO patch matching the installed resident Loader (ABI v3) loader_id
├── WL.SKIP                 Optional. Bypass the patch while keeping the Loader installed
├── WL.DBG                  Optional (`--profile debug` only). Enables the FXP2 USB/PTP debug channel
└── LIB/                    Converted library files managed by the camera's Import/Delete menus
    ├── PHOTO/S01..S16.ZPL  Photo 3D LUTs (3,264 B; 4-strength MIPU 2A hardware grades)
    ├── VIDEO/S02..S16.ZVL  Video monitoring LUTs (20,036 B; .ZVL v3 17³ tetrahedral 3D LUT)
    └── SOUND/S04..S16.ZSM  Shutter sounds (<=96,064 B, up to 500 ms 48 kHz 16-bit stereo PCM; compatible with legacy 7,776 B)
```

### Disable or roll back a patch

1. If you used 6K or OpenGate N-RAW, switch back to standard FX 4K 16:9 before shutdown. See [video startup behavior](docs/reference/SENSOR_VIDEO.md#视频开机窗口刷新和-mp4-代理).
2. Wait for the card access light to go out, then turn off the camera normally. Never remove the card or disconnect power during a write.
3. Place `Z52/WL.SKIP` (short name `WL~1.SKI`) on the card and power on. The firmware version page shows `Loader v3 (WL.SKIP)` when all dynamic features are disabled and stock behavior is active. To disable just one module, use a `WL.PATCH` that omits it and matches the installed `loader_id`.
4. Restoring an earlier resident Loader or stock firmware requires reflashing the corresponding package. Replacing `WL.PATCH` alone cannot restore it.

---

## Camera menus

| Menu path | Options and behavior |
| --- | --- |
| Photo shooting → `Photo LUT` | Scrolling selector for `OFF` or imported slots `01–16` (saved in SNOR Word 4). |
| Photo shooting → `Import Photo LUT` | Browse `SD:/IMPORT/PHOTO/*.cube` to import into slots `01–16`, or 2-tap confirm delete an imported slot (source untouched). |
| Photo shooting → `LUT strength` | `25%`, `50%`, `75%`, `100%` (saved in SNOR Word 3). |
| Photo shooting → `Mist filter` | Two-row panel: `Type` cycles `OFF`/`White`/`Black`; `Strength` cycles `1/4`, `1/2`, `1`. Preview and JPEG share the strength values; C15/C30 hides the preview and badge. |
| Photo shooting → `Film grain` | Two-row panel: `Style` cycles `OFF`/`Fuji 400`/`HP5`; `Strength` cycles `Low`/`Med`/`High`. Dynamic grain preview changes seed per frame; C15/C30 hides the preview and badge. |
| Photo shooting → `Live Photo` | Three-row panel: `Format` cycles `OFF`/`Apple`/`Android`/`Both`; `Audio Rec` and `Mute Shutter` use native 4-state stock toggle switches (greyed out and skipped when `Format` is `OFF`). Playback shows an `◎ LIVE` badge and plays with audio via `REC`. |
| Photo shooting → Image quality, release mode `C15`/`C30` and `d3` | Use the existing menus. Select `RAW+NORMAL`, `RAW` or `NORMAL` in C15/C30 and set the pre-release duration with d3. |
| Video recording → `Log settings` | `N-Log`, `S-Log3`, `Log3G10` |
| Video recording → `Video Log LUT` | Scrolling selector for `OFF`, built-in `01: Rec.709` (hardware DISP) or imported slots `02–16` (SNOR Word 4, 17³ 3D LUT). Active in Log tone only (SDR/H.264/HLG bypassed). False color pauses the LUT. |
| Video recording → `Import Video LUT` | Browse `SD:/IMPORT/VIDEO/*.cube` to import into slots `02–16`, or 2-tap confirm delete an imported slot. |
| Video recording → `False color` | `OFF`, `ARRI IRE`, `SmallHD IRE` |
| Video file type → `N-RAW` → Frame size/frame rate | FX `6K`/`4K`, `3:2` or `16:9`, at `30p`/`25p`/`24p` |
| Video recording → `Video quality (N-RAW)` | `Normal`, `Basic`, `Low`, `Fine`. See [estimated write rates](docs/reference/SENSOR_VIDEO.md#n-raw-四档写入量估算). |
| Setup → Camera sounds → `Shutter sound` | Scrolling selector for `OFF`, built-in `01–03` (`Leica M`, `Mech DSLR`, `Film Click`) or imported slots `04–16` (SNOR Word 3). Unavailable in silent mode. |
| Setup → Camera sounds → `Import shutter WAV` | Browse `SD:/IMPORT/SOUND/*.wav` to import into slots `04–16`, or 2-tap confirm delete an imported slot. |
| Setup → Firmware version | The fourth line from the bottom shows `WL` with status such as `Loader v3 + Patch OK (<T>T/<H>H)` (`[DBG]` for debug builds), or `CF` for static builds. |

---

## Import LUTs and shutter sounds

Photo LUTs, video monitoring LUTs and custom shutter sounds are **imported directly on-camera from the SD card** without host-side pre-conversion:

1. Copy standard `.cube` (`17³`/`33³`/`65³`) or `.wav` (8/16/24-bit, mono/stereo) files to `IMPORT/PHOTO/`, `IMPORT/VIDEO/` or `IMPORT/SOUND/` on the SD card.
2. Open `Import Photo LUT`, `Import Video LUT` or `Import shutter WAV` in the camera menu. Scroll with Up and Down. Right or OK opens the highlighted item. Left restores the previous list and cursor. The browser lists up to 64 matching files.
3. Choose `+ New` for the first free slot or select an existing slot and confirm replacement with OK. Left cancels confirmation. The camera saves the converted file under `Z52/LIB/`.
4. Photo LUTs automatically inject the native Neutral (`0x03C2`) Stage-0 recipe and isolate active Picture Controls and Cloud Recipes. Deleting a slot uses a 2-tap confirmation and removes only the library file under `Z52/LIB/`, **leaving `IMPORT/` source files untouched**.

Use [nx-jpeg](tools/nx-jpeg/README.md) for batch full-resolution 16-bit TIFF export from legacy NEF files. `tools/prepare_wav.py --gen-builtin` is only needed when regenerating the three built-in shutter sound C tables.

---

## Repository layout

On the host, Python reads the original image, resolves dependencies, generates C code and trampolines, then packages and verifies the output. On the camera, read-only AArch64 code (`data=0 B, bss=0 B`) handles startup, menus, hardware drivers and callbacks at stock call sites.

<details>
<summary>Show the directory tree</summary>

```text
Z52_CUSTOM_FIRMWARE/
├── patch.py                        Build static images, FXCore resident Loader and dynamic WL.PATCH (--target / --profile release|debug)
├── firmware/z52_c120/              Layer 1. Z5 II C1.20 target single source of truth
│   ├── layout.toml / layout.py     RAM/ROM/cave budgets & auto-generated C header source
│   ├── profile.py                  Single-source TargetProfile identity, capabilities and budgets
│   ├── package.json                Original package fingerprint, five members and segment offsets
│   ├── symbols.py / fw_api.h       Stock functions, data and hooks shared by Python and C
│   ├── loader_slots.py             Sparse ABI v3 logical slot table (128 single-entry slots)
│   ├── menu_catalog.py / png_catalog.py / settings_catalog.py   Stock menus, slot-43 PNG groups and SNOR 4-word catalog
│   └── z52_*_addrs.h               MMU, DISP, MIPU, OG, HUD, PTP and stills hardware constants
├── z52patch/                       Layer 2. Target-independent host builder
│   ├── target.py / plan.py         TargetProfile (load_target), non-flashable mock targets and read-only BuildPlan
│   ├── image.py / builder.py       VA/offset conversion, original value checks, emit_target_headers, RamAllocator and TextSlotAllocator
│   ├── hooks.py / slots.py / manifest.py / wl_patch.py   Static trampolines, ABI v3 slots/manifests, WL52 linking and atomic publish
│   ├── ui_schema.py / menu_gen.py  Declarative bilingual widgets/pages, menus and event tables
│   ├── settings_gen.py / png_gen.py / lv_gen.py   Typed settings, shared PNG overrides and Live View pipeline arbitration
│   ├── linker.py                   Shared AArch64 relocation and Pure-RO (data=0, bss=0) linker
│   └── crypto.py / package.py / verify.py / cipher_patch.py   Unpacking, repacking, verification and keyless .fxpatch
├── runtime/                        Layer 2. Read-only camera services without libc or libm (5 role subdirs)
│   ├── core/                       z52_gate, z52_loader, z52_fwver, z52_ram.h, z52_mem.h
│   ├── services/                   z52_persist, z52_fs/fs_replace, z52_settings, z52_card_cfg, z52_lut_io, z52_str
│   ├── drivers/                    z52_lv_pipe/lut3d, z52_disp_va, z52_isp_mipu/still, z52_still, z52_hud, z52_osd, z52_png_service
│   ├── ui/                         z52_menu_kit, z52_ui_kit, z52_ui_bars, z52_view_stack, widgets/*, z52_i18n.h
│   └── codecs/                     z52_cube_fit (photo/video), z52_wav_io (on-demand, zero dependency on ui/)
├── features/                       Layer 3. Feature & debug modules (zero raw addresses, cross-feature includes or driver bypasses)
│   ├── __init__.py                 ALL_FEATURES, PRESETS, conflict and dependency resolution
│   ├── core/                       gate, ui_zh
│   ├── video/                      log, log_lut, nraw_opengate (core / nraw_menu / nraw_hooks)
│   ├── photo/                      photo_lut, photo_fx (core / photo_fx_kernel), raw_precapture
│   ├── display/                    false_color
│   ├── audio/                      shutter_sound
│   └── debug/                      ptp_debug (core/mem/usb), observer (trace/sample/hotprobe; debug profile only)
├── tests/                          Host unit tests (tests/helpers.py), Unicorn code slices and C fault injection tests
├── tools/                          selftest, check_docs, z52_patcher (CLI + offline HTML), z52_ptp + tools/ptp/*, qemu_harness + z52_ctl
├── qemu/                           Emulator patches, synthetic SNOR, NAND setup and launch scripts
├── docs/                           Documentation index in docs/README.md
└── build/                          Local images, patches, manifests and intermediate files
```

</details>

Before changing a feature, read the [development guidelines](AGENTS.md) and [architecture](docs/ARCHITECTURE.md). For a short example, follow the [false color declaration](features/display/false_color/feature.py) through its [callback](features/display/false_color/false_color.c) to the [Live View driver](runtime/drivers/z52_lv_pipe.c). For troubleshooting, start with [common symptoms](docs/PITFALLS.md#按现象排查).

---

## Related projects

[WonderLantern](https://github.com/WonderLantern/wonder-lantern-z30) · [z63patch](https://github.com/RdWing/z63patch) · [NikonFirmwarePatch](https://github.com/XinmiaoZhao/NikonFirmwarePatch) · [Z63-Ultra](https://github.com/J-X-C-Z/Z63-Ultra)

---

## Nonprofit status and disclaimer

This personal, nonprofit open-source research project shares techniques for camera firmware reverse engineering and systems development.

- **Nonprofit.** All code and documentation are freely available. The project sells no firmware, flashing packages or paid unlock services.
- **No warranty or liability.** The project is provided **AS IS**. The author accepts no liability for direct or indirect losses arising from using, modifying, building or flashing these materials, including camera damage, bricking, data loss, failed shoots and loss of warranty. You assume all risks and consequences.
- **Trademarks.** This project is independent of Nikon Corporation. Nikon, EXPEED, N-Log, N-RAW and other trademarks belong to their respective owners.

---

## Voluntary donations

If this project has helped you, you can support ongoing development and maintenance by buying me a coffee. **Donations primarily cover everyday development expenses such as AI subscriptions.**

> Donations are entirely optional. They create no service commitment, commercial transaction or after-sales warranty. All open-source materials remain freely available to everyone.

<div align="center">
  <img src="docs/assets/donate_alipay.jpg" alt="Alipay donation QR code" width="260" />
  <br />
  <sub>Scan with Alipay to donate. Thank you for supporting open-source research.</sub>
</div>
