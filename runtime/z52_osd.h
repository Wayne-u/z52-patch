#ifndef Z52_OSD_H
#define Z52_OSD_H

#include <stdint.h>

/* Draw or clear the LiveView OSD Log badge on Display Unit 1 (0x15484000) Slot 0.
 * mode: 0 = N-Log (clear badge), 1 = S-Log3 ("S-LOG3 VA"), 2 = Log3G10 ("LOG3G10 VA").
 */
void z52_osd_update_log_badge(uint32_t mode);

#endif /* Z52_OSD_H */
