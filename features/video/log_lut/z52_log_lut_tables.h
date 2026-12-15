/* Video Log Monitor built-in LUT table manifest (Slot 1 Rec.709 ONLY).
 * Legacy built-in Film & HiCon tables have been removed; Slots 2..8 load
 * user .ZLUT files via runtime/z52_lut_io.h into the 256 KB DRAM LUT pool.
 */
#ifndef Z52_LOG_LUT_TABLES_H
#define Z52_LOG_LUT_TABLES_H

#include <stdint.h>
#include "tables/slot1_rec709.h"

#define Z52_LOG_LUT_GRID_SIZE   17u
#define Z52_LOG_LUT_TABLE_BYTES 14739u
#define Z52_LOG_LUT_BUILTIN_CNT 1u

static const uint8_t *const k_z52_log_luts[Z52_LOG_LUT_BUILTIN_CNT] = {
    k_z52_log_lut_slot1_rec709,
};

#endif /* Z52_LOG_LUT_TABLES_H */
