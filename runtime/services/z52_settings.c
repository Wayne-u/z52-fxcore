#define Z52_SETTINGS_DEFINE_TABLE 1
#include "z52_settings.h"

const z52_setting_desc_t *z52_settings_find(uint16_t key_id) {
    uint32_t lo = 0u;
    uint32_t hi = k_z52_settings_count;
    while (lo < hi) {
        uint32_t mid = lo + ((hi - lo) >> 1u);
        uint16_t cur = k_z52_settings[mid].key_id;
        if (cur == key_id) {
            return &k_z52_settings[mid];
        }
        if (cur < key_id) {
            lo = mid + 1u;
        } else {
            hi = mid;
        }
    }
    return (const z52_setting_desc_t *)0;
}
