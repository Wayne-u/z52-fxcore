/* Video Log Monitor built-in LUT table manifest (Slot 1 Rec.709 ONLY, curve-adaptive).
 *   - curve 0 (N-Log / BT.2020)           -> k_z52_log_lut_slot1_rec709
 *   - curve 1 (S-Log3 / S-Gamut3.Cine)    -> k_z52_log_lut_slot1_slog3_rec709
 *   - curve 2 (Log3G10 / REDWideGamutRGB) -> k_z52_log_lut_slot1_log3g10_rec709
 * Slots 2..16 load user .ZVL files imported in-camera from SD:/IMPORT/VIDEO (.cube)
 * into SD:/Z52/LIB/VIDEO/S02..S16.ZVL and the 256 KB DRAM LUT pool.
 */
#ifndef Z52_LOG_LUT_TABLES_H
#define Z52_LOG_LUT_TABLES_H

#include <stdint.h>
#include "tables/slot1_rec709.h"
#include "tables/slot1_slog3_rec709.h"
#include "tables/slot1_log3g10_rec709.h"

#define Z52_LOG_LUT_GRID_SIZE   17u
#define Z52_LOG_LUT_TABLE_BYTES 14739u
#define Z52_LOG_LUT_BUILTIN_CNT 1u
#define Z52_LOG_LUT_CURVE_CNT   3u

static const uint8_t *const k_z52_log_lut_slot1_curves[Z52_LOG_LUT_CURVE_CNT] = {
    k_z52_log_lut_slot1_rec709,
    k_z52_log_lut_slot1_slog3_rec709,
    k_z52_log_lut_slot1_log3g10_rec709,
};

static const uint8_t *const k_z52_log_luts[Z52_LOG_LUT_BUILTIN_CNT] = {
    k_z52_log_lut_slot1_rec709,
};

#endif /* Z52_LOG_LUT_TABLES_H */
