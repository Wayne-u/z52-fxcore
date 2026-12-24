#ifndef Z52_FWVER_H
#define Z52_FWVER_H

#include <stdint.h>

/*
 * Firmware Version Page (0x2ED) CFW / Loader / Patch Status Badge (100% pure-RO).
 *
 * Replaces the writable .data entry pointer FW_FWVER_ENTRY_PTR_VA (0x0A028F1F50)
 * in both Loader builds (eg2270_loader.bi) and Static preset builds (eg2270_full.bi).
 *
 * Draws on Row 4 at the bottom of the black area right above the yellow Done button:
 *   - Badge (0x0CFE, aligned directly beneath [C]): "WL" (Loader) or "CF" (Static)
 *   - Text  (0x105C, 416 px wide): live Loader + WL.PATCH status or Static preset tag
 * Leaves top-right Lens [LF] and Adapter/Flash rows (Rows 0..3) completely untouched.
 */
uint64_t z52_fwver_entry(void *window);

#endif /* Z52_FWVER_H */
