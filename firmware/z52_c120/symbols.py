"""Single source of truth for verified Nikon Z5 II (C1.20) addresses and symbols.

All addresses below are disassembly-verified against stock eg2270_0120i0.bi
(SHA-256 d6280b2678ec68883189520ebfb24e03f1371a5b44303c015d9ae5a5d556c44c).
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

FIRMWARE_DIR = Path(__file__).resolve().parent
PACKAGE_JSON = FIRMWARE_DIR / "package.json"

# ---------------------------------------------------------------------------
# Code cave & RW state RAM layout
# ---------------------------------------------------------------------------
# cave_primary: 0x408D4000..0x40C00000 (3,325,952 B)
#   - 0x408D4000..0x40BEFFFF : Read-only executable code & rodata (3.1 MB)
#   - 0x40BF0000..0x40BFFFFF : Reserved zero tail (64 KB) whose linear DRAM alias
#                              at 0x0A165F0000..0x0A165FFFFF is our RW state RAM.
CAVE_CODE_START = 0x408D4000
CAVE_CODE_LIMIT = 0x40BF0000

STATE_RAM_CODE_VA = 0x40BF0000
STATE_RAM_VA = 0x0A165F0000
STATE_RAM_SIZE = 0x10000
CORE_RAM_SIZE = 0x0100  # 0x0000..0x00FF reserved for runtime core services

LOADER_BOUNDARY_VA = 0x41158498

# ---------------------------------------------------------------------------
# Verified stock firmware functions (passed to linker as named external_symbols)
# ---------------------------------------------------------------------------
FW_FUNCS: dict[str, int] = {
    # RTOS / Boot / Periodic / Settings persistence
    "fw_periodic_log":    0x40F11720,  # Steady-state periodic RTOS log wrapper
    "fw_set_batt_temp":   0x40C8F574,  # Early boot battery temperature setter
    "fw_save_settings":   0x40FE721C,  # Requests SNOR flush (sets bit 0x1000 -> 0x40FE6A64(0))
    "fw_fwchk_clear_ctx": 0x411641AC,  # Firmware checker context clear (used in selftest)

    # NCTG video metadata writers
    "fw_nctg_tone_tag":   0x406DB6DC,  # NCTG desc[17]+0x18 tone tag writer
    "fw_nctg_pc_name":    0x406DC41C,  # NCTG desc[56]+0x18 picture-control name writer

    # Native UI / Photo, Video, Setup, Custom Menus / Sub-page / Font engine
    "fw_photo_entry":     0x405ED834,  # Photo Shooting Menu (0x01A) entry handler
    "fw_photo_refresh":   0x405EDA64,  # Photo Shooting Menu (0x01A) refresh handler
    "fw_video_entry":     0x4057DAFC,  # Video Recording Menu (0x105) entry handler
    "fw_video_refresh":   0x4057DE04,  # Video Recording Menu (0x105) refresh handler
    "fw_setup_entry":     0x405A8938,  # Setup Menu (0x297) entry handler
    "fw_setup_refresh":   0x405A8BF8,  # Setup Menu (0x297) refresh handler
    "fw_custom_entry":    0x4058C680,  # Custom Settings Menu (0x3ED) entry handler
    "fw_custom_refresh":  0x4058C708,  # Custom Settings Menu (0x3ED) refresh handler
    "fw_sub_entry":       0x40577910,  # Sub-page 0x114 entry handler
    "fw_sub_ok":          0x4057797C,  # Sub-page 0x114 stock OK handler
    "fw_row_value":       0x40515C7C,  # Lookup value widget for a menu row item
    "fw_text_store":      0x403FF600,  # Store ASCII string into dynamic text slot
    "fw_text_bind":       0x40403228,  # Bind dynamic text slot to widget
    "fw_widget_find":     0x403A71AC,  # Find widget by ID in window widget list
    "fw_widget_show":     0x40402FF0,  # Show/hide widget
    "fw_row_enable":      0x403FE3DC,  # Enable/disable menu row widget
    "fw_entry_guard":     0x403B89FC,  # Sub-page entry cursor guard
    "fw_set_cursor":      0x403BA890,  # Set cursor position on menu item
    "fw_set_mark":        0x403BA900,  # Set active checkmark on menu item
    "fw_parent_guard":    0x403BC8F4,  # Stock parent transition guard
    "fw_event_guard_2ae": 0x403BC8EC,  # Stock guard for event code 0x2AE
    "fw_font_cache":      0x40339478,  # Return font cache base VA (0x0A03425358)
    "fw_language":        0x40338F84,  # Return current UI language index (0..28)
    "fw_font_face":       0x403395D0,  # Query native font face for (lang, label_id)
    "fw_font_size":       0x403396D4,  # Query native font size for (lang, label_id)
    "fw_font_align":      0x40339798,  # Query native font alignment for (lang, label_id)

    # Hardware JPEG encoder kick
    "fw_jpeg_kick":       0x40C0D800,  # EXPEED 7 HW JPEG encode kick

    # SD Card File I/O API (A:\ Slot 1, B:\ Slot 2; IPC wrappers around 0x402E3CD4)
    "fw_fs_open":         0x402E3E94,  # int32_t (path, flags, attr) -> fd >= 0
    "fw_fs_close":        0x402E3EF4,  # int32_t (fd) -> 0
    "fw_fs_read":         0x402E3F94,  # int32_t (fd, buf, len, &out_read) -> 0
    "fw_fs_write":        0x402E4000,  # int32_t (fd, buf, len, &out_written) -> 0
    "fw_fs_seek":         0x402E406C,  # uint32_t (fd, off, whence, &out_pos) -> 1
    "fw_fs_rename":       0x402E41A0,  # int32_t (old_path, new_path) -> 0
    "fw_fs_unlink":       0x402E41F0,  # int32_t (path) -> 0
    "fw_fs_stat":         0x402E423C,  # int32_t (path, stat_buf_0x240) -> 0 (u64 size @ +0x218)
    "fw_fs_mkdir":        0x402E4338,  # int32_t (path) -> 0
    "fw_fs_rmdir":        0x402E4388,  # int32_t (path) -> 0
    "fw_fs_dir_exists":   0x402E45A8,  # int32_t (path) -> 0 if exists
    "fw_fs_file_exists":  0x402E45F4,  # int32_t (path) -> >= 0 if exists

    # Cache maintenance, RTOS heap & SD slot mount helpers
    "fw_dcache_clean":    0x40D30B3C,  # void (buf, len)
    "fw_dcache_inv":      0x40D30BC4,  # void (buf, len)
    "fw_heap_alloc":      0x40D3168C,  # void *(size, flags)
    "fw_heap_free":       0x40D316CC,  # void (ptr)
    "fw_sd_active_slot":  0x40883B18,  # uint32_t () -> 0 (A:\) or 1 (B:\)
    "fw_sd_is_mounted":   0x40883C50,  # uint32_t (flag, &mounted) -> 0x04320080 on OK
}

# ---------------------------------------------------------------------------
# Verified BL call-site hook targets: name -> (call_site_va, orig_callee_va)
# ---------------------------------------------------------------------------
FW_HOOKS: dict[str, tuple[int, int]] = {
    "periodic_tick":  (0x41013668, FW_FUNCS["fw_periodic_log"]),
    "boot_batt_temp": (0x40E86A04, FW_FUNCS["fw_set_batt_temp"]),
    "jpeg_kick_0":    (0x40C9C89C, FW_FUNCS["fw_jpeg_kick"]),
    "jpeg_kick_1":    (0x40C9C8E4, FW_FUNCS["fw_jpeg_kick"]),
}

# ---------------------------------------------------------------------------
# Verified .data / .rodata / MMIO addresses grouped cleanly
# ---------------------------------------------------------------------------
FW_DATA = SimpleNamespace(
    # SNOR-persisted RAM settings word (item 0x0F0B; bits 0..7 stock, 8..31 patch)
    PERSIST_WORD_VA=0x0A03EA2374,

    # Photo Shooting Menu (Page ID 0x01A) descriptors
    PHOTO_PAGE_VA=0x0A028D0780,
    PHOTO_ROWS_PTR_VA=0x0A028D0790,
    PHOTO_EVENTS_PTR_VA=0x0A028D0798,
    PHOTO_COUNT_VA=0x0A028D07A0,
    STOCK_PHOTO_ROWS=0x43C87158,
    STOCK_PHOTO_EVENTS=0x43C87998,
    STOCK_PHOTO_COUNT=48,
    PHOTO_ENTRY_PTR_VA=0x0A028EAA98,
    PHOTO_REFRESH_PTR_VA=0x0A028EAAB8,

    # Video Recording Menu (Page ID 0x105) & Sub-page 0x114 descriptors
    VIDEO_PAGE_VA=0x0A028C35D0,
    VIDEO_ROWS_PTR_VA=0x0A028C35E0,
    VIDEO_EVENTS_PTR_VA=0x0A028C35E8,
    VIDEO_COUNT_VA=0x0A028C35F0,
    STOCK_VIDEO_ROWS=0x43A953E0,
    STOCK_VIDEO_EVENTS=0x43A95BC8,
    STOCK_VIDEO_COUNT=46,

    VIDEO_ENTRY_PTR_VA=0x0A028ECF78,
    VIDEO_REFRESH_PTR_VA=0x0A028ECF98,

    # Setup Menu (Page ID 0x297) descriptors
    SETUP_PAGE_VA=0x0A028CDBC0,
    SETUP_ROWS_PTR_VA=0x0A028CDBD0,
    SETUP_EVENTS_PTR_VA=0x0A028CDBD8,
    SETUP_COUNT_VA=0x0A028CDBE0,
    STOCK_SETUP_ROWS=0x43C06E10,
    STOCK_SETUP_EVENTS=0x43C076D8,
    STOCK_SETUP_COUNT=51,
    SETUP_ENTRY_PTR_VA=0x0A028F0E70,
    SETUP_REFRESH_PTR_VA=0x0A028F0E90,

    # Custom Settings Menu (Page ID 0x3ED) descriptors
    CUSTOM_PAGE_VA=0x0A028C6230,
    CUSTOM_ROWS_PTR_VA=0x0A028C6240,
    CUSTOM_EVENTS_PTR_VA=0x0A028C6248,
    CUSTOM_COUNT_VA=0x0A028C6250,
    STOCK_CUSTOM_ROWS=0x43B15C24,
    STOCK_CUSTOM_EVENTS=0x43B15DB0,
    STOCK_CUSTOM_COUNT=9,
    CUSTOM_ENTRY_PTR_VA=0x0A028F44D0,
    CUSTOM_REFRESH_PTR_VA=0x0A028F44F0,

    SUB_PAGE_VA=0x0A028C3A80,
    SUB_ELEMENTS_VA=0x0A028C3A88,
    SUB_ITEMS_VA=0x0A028C3A90,
    SUB_EVENTS_VA=0x0A028C3A98,
    SUB_COUNT_VA=0x0A028C3AA0,
    SUB_ENTRY_PTR_VA=0x0A028ED2C0,
    STOCK_SUB_ELEMENTS=0x43A998D0,
    STOCK_SUB_ITEMS=0x43A999E0,
    STOCK_SUB_EVENTS=0x43A99A38,
    STOCK_SUB_COUNT=2,

    EVENT_TERM_CODE=1015,     # 0x3F7
    OPEN_SUBPAGE=0x114,
    OK_EVENT_CODE=690,        # 0x2B2

    # UI text / font tables
    STYLE_WORDS_VA=0x0A03423738,
    FONT_CACHE_VA=0x0A03425358,

    # ISP N-Log colour pipeline (.data)
    DATA_M1_NLOG_VA=0x0A029C68E2,
    DATA_RGB15_NLOG_VA=0x0A029C6E84,
    DATA_NLG12_NLOG_VA=0x0A029C82C0,
    DATA_M2_NLOG_VA=0x0A029CB52E,
    DATA_CPXS_VA=0x0A029CBF20,
    DATA_NODES_VA=0x0A02AD552C,

    # View Assist (.data tables & cache invalidation word)
    DATA_VA_MAT_LCD_VA=0x0A02810BA0,
    DATA_VA_MAT_EVF_VA=0x0A02810BB8,
    DATA_VA_CURB_LCD_VA=0x0A02811938,
    DATA_VA_CURB_EVF_VA=0x0A028119B8,
    VA_CB_WORD_VA=0x0A02F8DFA0,
    DISP_VA_STATE_VA=0x0A02F8E154,
    DISP_VA_MODE_VA=0x0A02F8E158,
    DISP_VA_HDR_VA=0x0A02F8E15C,

    # NCTG descriptor function pointer slots (.data)
    NCTG_TONE_TAG_PTR_VA=0x0A02987DB0,
    NCTG_PC_NAME_PTR_VA=0x0A02988770,

    # 29-language UI string & font style tables (.rodata)
    LANG_OFFSET_PTRS_VA=0x431F84F0,
    LANG_BLOB_PTRS_VA=0x438777C0,
    LANG_AUX_PTRS_VA=0x4388CE38,
    LANG_JP_OFFSET_TBL=0x431A2E50,
    LANG_ZH_OFFSET_TBL=0x431BA750,
    LANG_JP_BLOB=0x431F85D8,
    LANG_ZH_BLOB=0x433DA960,
    LANG_JP_AUX=0x438778A8,
    LANG_ZH_AUX=0x4387D6E0,
    LANG_FONT_STYLE_BASE=0x429A8400,
    LANG_FONT_STYLE_STRIDE=0xE8,
    LANG_FONT_STYLE_COUNT=18,
    LANG_ZH_INDEX=8,

    # Display Units (EVF=DISP0, LCD=DISP1)
    DISP0_BASE=0x15480000,
    DISP1_BASE=0x15484000,

    # Electronic Shutter Sound PCM (.rodata, DRAM buffers & runtime slots)
    SHUTTER_RODATA_0=0x43E784C8,
    SHUTTER_RODATA_0_LEN=0x1E20,
    SHUTTER_RODATA_1=0x43E7A2E8,
    SHUTTER_RODATA_1_LEN=0x1E40,
    SHUTTER_DRAM_0=0x0A1C317980,
    SHUTTER_DRAM_1=0x0A1C319800,
    SHUTTER_SLOTS_VA=0x0A03A587B0,

    # Hardware JPEG Encoder (Still Capture Pre-Encode 3D LUT Hook)
    JPEG0_OBJ_VA=0x0A02808638,
    JPEG1_OBJ_VA=0x0A02808660,
    JPEG0_MMIO=0x15E20000,
    JPEG1_MMIO=0x15E21000,
    JPEG_KICK_SITE_0=0x40C9C89C,
    JPEG_KICK_SITE_1=0x40C9C8E4,
    JPEG_KICK_FN=0x40C0D800,

    # EXPEED 7 TENC N-RAW Compression Factor Tables (.data, 9 x u32)
    TENC_FACTOR_TBL0_VA=0x0A02AF52C0,
    TENC_FACTOR_TBL1_VA=0x0A02AF5310,
    VIDEO_FILE_TYPE_VA=0x0A03EA2360,
)
