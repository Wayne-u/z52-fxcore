/*
 * FXCore Feature Debug Printf Macro (`--profile debug` with `ptp_debug`).
 *
 * Layering boundary:
 *   - Lives in runtime/services/ (NOT in frozen resident Loader sources).
 *   - Does NOT include any header from features/debug/.
 *   - In `--profile release` (or any build without `ptp_debug`), expands to
 *     `((void)0)` with zero code, zero .rodata format strings, and zero drift.
 *   - In `--profile debug` with `ptp_debug` (`-DZ52_HAS_DBG_LOG=1`), routes to
 *     `z52_dbg_printf()` in the Pure-RO nofp+nosimd 16 KiB RTOS log ring with
 *     `[FX] ` prefix (visible via `tools/z52_ptp.py log -f`).
 *   - Integer/string/pointer format specifiers only (%d/%i/%u/%x/%X/%p/%s/%c,
 *     optional l/ll/z/h, width/0-pad). Never pass floating-point arguments.
 */
#ifndef Z52_DBG_LOG_H
#define Z52_DBG_LOG_H

#ifdef Z52_HAS_DBG_LOG
void z52_dbg_printf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
#define Z52_DBG_PRINTF(fmt, ...) z52_dbg_printf((fmt), ##__VA_ARGS__)
#else
#define Z52_DBG_PRINTF(fmt, ...) ((void)0)
#endif

#endif /* Z52_DBG_LOG_H */
