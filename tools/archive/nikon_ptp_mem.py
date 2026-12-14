#!/usr/bin/env python3
"""
Nikon EXPEED 7 PTP Memory Reader (Windows WPD Backend)

Uses Windows Portable Devices (WPD) COM API via pure `ctypes` — no Zadig/WinUSB
driver replacement and no third-party packages required on Windows.

Implements Nikon vendor PTP opcode 0x94FD sub-commands from Ran-ying/Z63:
  - 0xF001 : Initialize extended memory read state
  - 0xF032 : Read up to 1024 bytes from 64-bit address [0xF032, low32, high32, length, 0]
  - 0xF002 : Clean up extended memory read state
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import struct
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

if sys.platform != "win32":
    raise SystemExit("This WPD backend requires Windows (win32).")

ole32 = ctypes.oledll.ole32

COINIT_MULTITHREADED = 0x0
CLSCTX_INPROC_SERVER = 0x1
VT_UI4 = 19

NIKON_PTP_OPCODE = 0x94FD
SUBCMD_INIT = 0xF001
SUBCMD_CLEANUP = 0xF002
SUBCMD_READ_MEM = 0xF032
MAX_CHUNK_SIZE = 1024


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "GUID":
        s = s.strip("{}").replace("-", "")
        d1 = int(s[0:8], 16)
        d2 = int(s[8:12], 16)
        d3 = int(s[12:16], 16)
        d4 = (ctypes.c_ubyte * 8)(*[int(s[16 + i * 2 : 18 + i * 2], 16) for i in range(8)])
        return cls(d1, d2, d3, d4)


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]


class PROPVARIANT_UI4(ctypes.Structure):
    """Minimal 64-bit/32-bit safe PROPVARIANT layout for VT_UI4."""

    _fields_ = [
        ("vt", wt.WORD),
        ("wReserved1", wt.WORD),
        ("wReserved2", wt.WORD),
        ("wReserved3", wt.WORD),
        ("ulVal", wt.ULONG),
        ("pad", ctypes.c_uint64 * 2),
    ]


# COM CLSIDs & IIDs (verified from Windows SDK PortableDeviceApi.h / PortableDeviceTypes.h)
CLSID_PortableDeviceManager = GUID.from_str("0af10cec-2ecd-4b92-9581-34f6ae0637f3")
IID_IPortableDeviceManager = GUID.from_str("a1567595-4c2f-4574-a6fa-ecef917b9a40")

CLSID_PortableDevice = GUID.from_str("728a21c5-3d9e-48d7-9810-864848f0f404")
IID_IPortableDevice = GUID.from_str("625e2df8-6392-4cf0-9ad1-3cfa5f17775c")

CLSID_PortableDeviceValues = GUID.from_str("0c15d503-d017-47ce-9016-7b3f978721cc")
IID_IPortableDeviceValues = GUID.from_str("6848f6f2-3155-4f86-b6f5-263eeeab3143")

CLSID_PortableDevicePropVariantCollection = GUID.from_str("08a99e2f-6d6d-4b80-af5a-baf2bcbe4cb9")
IID_IPortableDevicePropVariantCollection = GUID.from_str("89b2e422-4f1b-4316-bcef-a44afea83eb3")

# WPD Common & Client Property Keys (PortableDevice.h)
GUID_WPD_COMMON = GUID.from_str("F0422A9C-5DC8-4440-B5BD-5DF28835658A")
WPD_PROPERTY_COMMON_COMMAND_CATEGORY = PROPERTYKEY(GUID_WPD_COMMON, 1001)
WPD_PROPERTY_COMMON_COMMAND_ID = PROPERTYKEY(GUID_WPD_COMMON, 1002)
WPD_PROPERTY_COMMON_HRESULT = PROPERTYKEY(GUID_WPD_COMMON, 1003)

GUID_WPD_CLIENT = GUID.from_str("204D9F0C-2292-4080-9F42-40664E70F859")
WPD_CLIENT_NAME = PROPERTYKEY(GUID_WPD_CLIENT, 2)
WPD_CLIENT_MAJOR_VERSION = PROPERTYKEY(GUID_WPD_CLIENT, 3)
WPD_CLIENT_MINOR_VERSION = PROPERTYKEY(GUID_WPD_CLIENT, 4)
WPD_CLIENT_REVISION = PROPERTYKEY(GUID_WPD_CLIENT, 5)

# WPD MTP Vendor Extension Commands & Properties (WpdMtpExtensions.h)
WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS = GUID.from_str("4D545058-1A2E-4106-A357-771E0819FC56")
WPD_COMMAND_MTP_EXT_EXECUTE_COMMAND_WITHOUT_DATA_PHASE = PROPERTYKEY(
    WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 12
)
WPD_COMMAND_MTP_EXT_EXECUTE_COMMAND_WITH_DATA_TO_READ = PROPERTYKEY(
    WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 13
)
WPD_COMMAND_MTP_EXT_READ_DATA = PROPERTYKEY(WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 15)
WPD_COMMAND_MTP_EXT_END_DATA_TRANSFER = PROPERTYKEY(WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 17)

WPD_PROPERTY_MTP_EXT_OPERATION_CODE = PROPERTYKEY(WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1001)
WPD_PROPERTY_MTP_EXT_OPERATION_PARAMS = PROPERTYKEY(WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1002)
WPD_PROPERTY_MTP_EXT_RESPONSE_CODE = PROPERTYKEY(WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1003)
WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT = PROPERTYKEY(WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1006)
WPD_PROPERTY_MTP_EXT_TRANSFER_TOTAL_DATA_SIZE = PROPERTYKEY(
    WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1007
)
WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_TO_READ = PROPERTYKEY(
    WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1008
)
WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_READ = PROPERTYKEY(
    WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1009
)
WPD_PROPERTY_MTP_EXT_TRANSFER_DATA = PROPERTYKEY(WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1012)
WPD_PROPERTY_MTP_EXT_OPTIMAL_TRANSFER_BUFFER_SIZE = PROPERTYKEY(
    WPD_CATEGORY_MTP_EXT_VENDOR_OPERATIONS, 1013
)


def _vcall(ptr: ctypes.c_void_p, slot: int, restype, *argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    func_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return func_type(vtbl[slot])


def _check_hr(hr: int, context: str) -> None:
    if hr < 0:
        raise OSError(f"{context} failed with HRESULT 0x{hr & 0xFFFFFFFF:08X}")


def com_create(clsid: GUID, iid: GUID) -> ctypes.c_void_p:
    ptr = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(
        ctypes.byref(clsid),
        None,
        CLSCTX_INPROC_SERVER,
        ctypes.byref(iid),
        ctypes.byref(ptr),
    )
    _check_hr(hr, "CoCreateInstance")
    return ptr


def com_release(ptr: Optional[ctypes.c_void_p]) -> None:
    if ptr and ptr.value:
        fn = _vcall(ptr, 2, wt.ULONG)
        fn(ptr)


class WpdValues:
    """Thin wrapper over IPortableDeviceValues."""

    def __init__(self, ptr: Optional[ctypes.c_void_p] = None):
        self.ptr = ptr if ptr is not None else com_create(
            CLSID_PortableDeviceValues, IID_IPortableDeviceValues
        )

    def release(self) -> None:
        com_release(self.ptr)
        self.ptr = ctypes.c_void_p()

    def __enter__(self) -> "WpdValues":
        return self

    def __exit__(self, *exc) -> None:
        self.release()

    def set_string(self, key: PROPERTYKEY, value: str) -> None:
        fn = _vcall(self.ptr, 7, ctypes.c_long, ctypes.POINTER(PROPERTYKEY), wt.LPCWSTR)
        _check_hr(fn(self.ptr, ctypes.byref(key), value), "SetStringValue")

    def get_string(self, key: PROPERTYKEY) -> str:
        fn = _vcall(
            self.ptr,
            8,
            ctypes.c_long,
            ctypes.POINTER(PROPERTYKEY),
            ctypes.POINTER(ctypes.c_void_p),
        )
        out = ctypes.c_void_p()
        _check_hr(fn(self.ptr, ctypes.byref(key), ctypes.byref(out)), "GetStringValue")
        try:
            return ctypes.wstring_at(out.value) if out.value else ""
        finally:
            if out.value:
                ole32.CoTaskMemFree(out)

    def set_uint32(self, key: PROPERTYKEY, value: int) -> None:
        fn = _vcall(self.ptr, 9, ctypes.c_long, ctypes.POINTER(PROPERTYKEY), wt.ULONG)
        _check_hr(fn(self.ptr, ctypes.byref(key), value & 0xFFFFFFFF), "SetUnsignedIntegerValue")

    def get_uint32(self, key: PROPERTYKEY) -> int:
        fn = _vcall(
            self.ptr, 10, ctypes.c_long, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(wt.ULONG)
        )
        out = wt.ULONG()
        _check_hr(fn(self.ptr, ctypes.byref(key), ctypes.byref(out)), "GetUnsignedIntegerValue")
        return int(out.value)

    def get_uint64(self, key: PROPERTYKEY) -> int:
        fn = _vcall(
            self.ptr,
            14,
            ctypes.c_long,
            ctypes.POINTER(PROPERTYKEY),
            ctypes.POINTER(ctypes.c_uint64),
        )
        out = ctypes.c_uint64()
        _check_hr(
            fn(self.ptr, ctypes.byref(key), ctypes.byref(out)), "GetUnsignedLargeIntegerValue"
        )
        return int(out.value)

    def get_error(self, key: PROPERTYKEY) -> Optional[int]:
        fn = _vcall(
            self.ptr,
            20,
            ctypes.c_long,
            ctypes.POINTER(PROPERTYKEY),
            ctypes.POINTER(ctypes.c_long),
        )
        out = ctypes.c_long()
        hr = fn(self.ptr, ctypes.byref(key), ctypes.byref(out))
        if hr < 0:
            return None
        return int(out.value)

    def set_guid(self, key: PROPERTYKEY, value: GUID) -> None:
        fn = _vcall(
            self.ptr, 27, ctypes.c_long, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(GUID)
        )
        _check_hr(fn(self.ptr, ctypes.byref(key), ctypes.byref(value)), "SetGuidValue")

    def set_buffer(self, key: PROPERTYKEY, data: bytes) -> None:
        fn = _vcall(
            self.ptr, 29, ctypes.c_long, ctypes.POINTER(PROPERTYKEY), ctypes.c_char_p, wt.DWORD
        )
        _check_hr(fn(self.ptr, ctypes.byref(key), data, len(data)), "SetBufferValue")

    def get_buffer(self, key: PROPERTYKEY) -> bytes:
        fn = _vcall(
            self.ptr,
            30,
            ctypes.c_long,
            ctypes.POINTER(PROPERTYKEY),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wt.DWORD),
        )
        buf_ptr = ctypes.c_void_p()
        buf_len = wt.DWORD()
        _check_hr(
            fn(self.ptr, ctypes.byref(key), ctypes.byref(buf_ptr), ctypes.byref(buf_len)),
            "GetBufferValue",
        )
        try:
            return ctypes.string_at(buf_ptr.value, buf_len.value)
        finally:
            if buf_ptr.value:
                ole32.CoTaskMemFree(buf_ptr)

    def set_propvar_collection(self, key: PROPERTYKEY, coll_ptr: ctypes.c_void_p) -> None:
        fn = _vcall(
            self.ptr, 33, ctypes.c_long, ctypes.POINTER(PROPERTYKEY), ctypes.c_void_p
        )
        _check_hr(
            fn(self.ptr, ctypes.byref(key), coll_ptr),
            "SetIPortableDevicePropVariantCollectionValue",
        )


def make_uint32_collection(values: List[int]) -> ctypes.c_void_p:
    coll = com_create(
        CLSID_PortableDevicePropVariantCollection, IID_IPortableDevicePropVariantCollection
    )
    add_fn = _vcall(coll, 5, ctypes.c_long, ctypes.POINTER(PROPVARIANT_UI4))
    for v in values:
        pv = PROPVARIANT_UI4()
        pv.vt = VT_UI4
        pv.ulVal = v & 0xFFFFFFFF
        _check_hr(add_fn(coll, ctypes.byref(pv)), "PropVariantCollection::Add")
    return coll


def list_wpd_devices() -> List[Tuple[str, str, str]]:
    """Return list of (device_id, friendly_name, manufacturer) for all connected WPD devices."""
    mgr = com_create(CLSID_PortableDeviceManager, IID_IPortableDeviceManager)
    try:
        get_devs = _vcall(
            mgr, 3, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.DWORD)
        )
        count = wt.DWORD(0)
        _check_hr(get_devs(mgr, None, ctypes.byref(count)), "GetDevices(count)")
        if count.value == 0:
            return []

        ids = (ctypes.c_void_p * count.value)()
        _check_hr(get_devs(mgr, ids, ctypes.byref(count)), "GetDevices(list)")

        get_name = _vcall(
            mgr, 5, ctypes.c_long, wt.LPCWSTR, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
        )
        get_mfg = _vcall(
            mgr, 7, ctypes.c_long, wt.LPCWSTR, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
        )

        result = []
        for i in range(count.value):
            raw_ptr = ids[i]
            if not raw_ptr:
                continue
            dev_id = ctypes.wstring_at(raw_ptr)
            try:
                name_len = wt.DWORD(0)
                get_name(mgr, dev_id, None, ctypes.byref(name_len))
                name_buf = ctypes.create_unicode_buffer(max(name_len.value, 1))
                if name_len.value > 0:
                    get_name(mgr, dev_id, name_buf, ctypes.byref(name_len))

                mfg_len = wt.DWORD(0)
                get_mfg(mgr, dev_id, None, ctypes.byref(mfg_len))
                mfg_buf = ctypes.create_unicode_buffer(max(mfg_len.value, 1))
                if mfg_len.value > 0:
                    get_mfg(mgr, dev_id, mfg_buf, ctypes.byref(mfg_len))

                result.append((dev_id, name_buf.value, mfg_buf.value))
            finally:
                ole32.CoTaskMemFree(ctypes.c_void_p(raw_ptr))
        return result
    finally:
        com_release(mgr)


class NikonPtpDevice:
    """WPD-backed Nikon PTP session for vendor opcode 0x94FD."""

    def __init__(self, device_id: str):
        self.device_id = device_id
        self.dev = com_create(CLSID_PortableDevice, IID_IPortableDevice)
        self._opened = False
        self._ext_initialized = False

    def open(self) -> None:
        with WpdValues() as client_info:
            client_info.set_string(WPD_CLIENT_NAME, "NikonPtpMemTool")
            client_info.set_uint32(WPD_CLIENT_MAJOR_VERSION, 1)
            client_info.set_uint32(WPD_CLIENT_MINOR_VERSION, 0)
            client_info.set_uint32(WPD_CLIENT_REVISION, 0)
            open_fn = _vcall(self.dev, 3, ctypes.c_long, wt.LPCWSTR, ctypes.c_void_p)
            _check_hr(open_fn(self.dev, self.device_id, client_info.ptr), "IPortableDevice::Open")
            self._opened = True

    def close(self) -> None:
        if self._ext_initialized:
            try:
                self.cleanup_ext()
            except Exception:
                pass
        if self._opened:
            close_fn = _vcall(self.dev, 8, ctypes.c_long)
            close_fn(self.dev)
            self._opened = False
        com_release(self.dev)
        self.dev = ctypes.c_void_p()

    def __enter__(self) -> "NikonPtpDevice":
        self.open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _send_command(self, params: WpdValues) -> WpdValues:
        send_fn = _vcall(
            self.dev,
            4,
            ctypes.c_long,
            wt.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )
        res_ptr = ctypes.c_void_p()
        _check_hr(send_fn(self.dev, 0, params.ptr, ctypes.byref(res_ptr)), "SendCommand")
        res = WpdValues(res_ptr)
        cmd_hr = res.get_error(WPD_PROPERTY_COMMON_HRESULT)
        if cmd_hr is not None and cmd_hr < 0:
            res.release()
            raise OSError(f"WPD command returned HRESULT 0x{cmd_hr & 0xFFFFFFFF:08X}")
        return res

    def execute_no_data(self, opcode: int, op_params: List[int]) -> int:
        coll = make_uint32_collection(op_params)
        try:
            with WpdValues() as params:
                params.set_guid(
                    WPD_PROPERTY_COMMON_COMMAND_CATEGORY,
                    WPD_COMMAND_MTP_EXT_EXECUTE_COMMAND_WITHOUT_DATA_PHASE.fmtid,
                )
                params.set_uint32(
                    WPD_PROPERTY_COMMON_COMMAND_ID,
                    WPD_COMMAND_MTP_EXT_EXECUTE_COMMAND_WITHOUT_DATA_PHASE.pid,
                )
                params.set_uint32(WPD_PROPERTY_MTP_EXT_OPERATION_CODE, opcode)
                params.set_propvar_collection(WPD_PROPERTY_MTP_EXT_OPERATION_PARAMS, coll)
                with self._send_command(params) as res:
                    return res.get_uint32(WPD_PROPERTY_MTP_EXT_RESPONSE_CODE)
        finally:
            com_release(coll)

    def execute_read_data(self, opcode: int, op_params: List[int]) -> Tuple[int, bytes]:
        coll = make_uint32_collection(op_params)
        try:
            with WpdValues() as params:
                params.set_guid(
                    WPD_PROPERTY_COMMON_COMMAND_CATEGORY,
                    WPD_COMMAND_MTP_EXT_EXECUTE_COMMAND_WITH_DATA_TO_READ.fmtid,
                )
                params.set_uint32(
                    WPD_PROPERTY_COMMON_COMMAND_ID,
                    WPD_COMMAND_MTP_EXT_EXECUTE_COMMAND_WITH_DATA_TO_READ.pid,
                )
                params.set_uint32(WPD_PROPERTY_MTP_EXT_OPERATION_CODE, opcode)
                params.set_propvar_collection(WPD_PROPERTY_MTP_EXT_OPERATION_PARAMS, coll)
                with self._send_command(params) as res:
                    total_size = res.get_uint64(WPD_PROPERTY_MTP_EXT_TRANSFER_TOTAL_DATA_SIZE)
                    opt_buf = res.get_uint32(WPD_PROPERTY_MTP_EXT_OPTIMAL_TRANSFER_BUFFER_SIZE)
                    context = res.get_string(WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT)
        finally:
            com_release(coll)

        chunks = bytearray()
        unknown_size = total_size == 0xFFFFFFFF
        chunk_req = max(opt_buf, 4096) if unknown_size else min(max(opt_buf, 4096), total_size)

        try:
            while unknown_size or len(chunks) < total_size:
                to_read = chunk_req if unknown_size else min(chunk_req, total_size - len(chunks))
                if to_read <= 0:
                    break
                with WpdValues() as rparams:
                    rparams.set_guid(
                        WPD_PROPERTY_COMMON_COMMAND_CATEGORY,
                        WPD_COMMAND_MTP_EXT_READ_DATA.fmtid,
                    )
                    rparams.set_uint32(
                        WPD_PROPERTY_COMMON_COMMAND_ID, WPD_COMMAND_MTP_EXT_READ_DATA.pid
                    )
                    rparams.set_string(WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT, context)
                    rparams.set_uint32(WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_TO_READ, to_read)
                    rparams.set_buffer(WPD_PROPERTY_MTP_EXT_TRANSFER_DATA, bytes(to_read))
                    with self._send_command(rparams) as rres:
                        n_read = rres.get_uint32(WPD_PROPERTY_MTP_EXT_TRANSFER_NUM_BYTES_READ)
                        buf = rres.get_buffer(WPD_PROPERTY_MTP_EXT_TRANSFER_DATA)
                        chunks.extend(buf[:n_read])
                        if n_read < to_read or n_read == 0:
                            break
        finally:
            with WpdValues() as eparams:
                eparams.set_guid(
                    WPD_PROPERTY_COMMON_COMMAND_CATEGORY,
                    WPD_COMMAND_MTP_EXT_END_DATA_TRANSFER.fmtid,
                )
                eparams.set_uint32(
                    WPD_PROPERTY_COMMON_COMMAND_ID, WPD_COMMAND_MTP_EXT_END_DATA_TRANSFER.pid
                )
                eparams.set_string(WPD_PROPERTY_MTP_EXT_TRANSFER_CONTEXT, context)
                with self._send_command(eparams) as eres:
                    resp_code = eres.get_uint32(WPD_PROPERTY_MTP_EXT_RESPONSE_CODE)

        return resp_code, bytes(chunks)

    def init_ext(self) -> int:
        rc = self.execute_no_data(NIKON_PTP_OPCODE, [SUBCMD_INIT, 0, 0, 0, 0])
        self._ext_initialized = True
        return rc

    def cleanup_ext(self) -> int:
        rc = self.execute_no_data(NIKON_PTP_OPCODE, [SUBCMD_CLEANUP, 0, 0, 0, 0])
        self._ext_initialized = False
        return rc

    def read_chunk(self, address: int, length: int) -> bytes:
        if not (1 <= length <= MAX_CHUNK_SIZE):
            raise ValueError(f"Chunk length must be 1..{MAX_CHUNK_SIZE} (got {length})")
        low32 = address & 0xFFFFFFFF
        high32 = (address >> 32) & 0xFFFFFFFF
        rc, data = self.execute_read_data(
            NIKON_PTP_OPCODE, [SUBCMD_READ_MEM, low32, high32, length, 0]
        )
        if rc != 0x2001:
            raise OSError(
                f"PTP 0x94FD(0xF032) at 0x{address:X} len={length} returned response 0x{rc:04X}"
            )
        return data

    def read_memory(self, address: int, size: int, progress: bool = True) -> bytes:
        out = bytearray()
        t0 = time.monotonic()
        last_print = 0.0
        offset = 0
        while offset < size:
            n = min(MAX_CHUNK_SIZE, size - offset)
            chunk = self.read_chunk(address + offset, n)
            out.extend(chunk)
            offset += len(chunk)
            if len(chunk) < n:
                break
            now = time.monotonic()
            if progress and (now - last_print >= 0.5 or offset >= size):
                elapsed = max(now - t0, 1e-6)
                kbps = (offset / 1024.0) / elapsed
                pct = (offset * 100.0) / size
                print(
                    f"\r  Read 0x{address + offset:X} ({offset:,}/{size:,} B, {pct:5.1f}%, {kbps:6.1f} KB/s)",
                    end="",
                    flush=True,
                )
                last_print = now
        if progress:
            print()
        return bytes(out)


def find_nikon_device(device_filter: Optional[str] = None) -> Tuple[str, str, str]:
    devices = list_wpd_devices()
    if not devices:
        raise RuntimeError("No WPD/PTP devices found. Make sure the camera is powered on and connected via USB.")
    for dev_id, name, mfg in devices:
        haystack = f"{dev_id} {name} {mfg}".lower()
        if device_filter:
            if device_filter.lower() in haystack:
                return dev_id, name, mfg
        else:
            if "nikon" in haystack or "vid_04b0" in haystack:
                return dev_id, name, mfg
    if len(devices) == 1 and not device_filter:
        return devices[0]
    raise RuntimeError(
        "No Nikon camera matched. Run `python nikon_ptp_mem.py list` and pass `--device <substring>`."
    )


def parse_int(s: str) -> int:
    return int(s, 0)


def cmd_list(_args: argparse.Namespace) -> int:
    devs = list_wpd_devices()
    if not devs:
        print("No WPD/PTP devices currently connected.")
        return 0
    for idx, (dev_id, name, mfg) in enumerate(devs):
        print(f"[{idx}] {name} ({mfg})")
        print(f"    ID: {dev_id}")
    return 0


def cmd_probe(args: argparse.Namespace) -> int:
    dev_id, name, mfg = find_nikon_device(args.device)
    print(f"Connecting to: {name} ({mfg})")
    addr = parse_int(args.addr)
    with NikonPtpDevice(dev_id) as cam:
        rc = cam.init_ext()
        print(f"  0x94FD(0xF001) init -> 0x{rc:04X}")
        data = cam.read_chunk(addr, args.size)
        print(f"  0x94FD(0xF032) @ 0x{addr:X} ({len(data)} B):")
        for i in range(0, len(data), 16):
            row = data[i : i + 16]
            hex_part = " ".join(f"{b:02x}" for b in row)
            asc_part = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
            print(f"    0x{addr + i:010X}: {hex_part:<47}  {asc_part}")
        rc2 = cam.cleanup_ext()
        print(f"  0x94FD(0xF002) cleanup -> 0x{rc2:04X}")
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    dev_id, name, mfg = find_nikon_device(args.device)
    addr = parse_int(args.addr)
    size = parse_int(args.size)
    print(f"Connected to {name} ({mfg})")
    print(f"Reading 0x{size:X} ({size:,}) bytes from 0x{addr:X}...")
    with NikonPtpDevice(dev_id) as cam:
        cam.init_ext()
        data = cam.read_memory(addr, size)
        cam.cleanup_ext()
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    print(f"Saved {len(data):,} bytes to {out_path}")
    return 0


def cmd_dump_seed(args: argparse.Namespace) -> int:
    """Read Z5 II / ZR / Z50 II motherboard LOADER 8-byte SHA-1 seed at 0x4000250C."""
    dev_id, name, mfg = find_nikon_device(args.device)
    addr = parse_int(args.addr)
    print(f"Connected to {name} ({mfg})")
    with NikonPtpDevice(dev_id) as cam:
        cam.init_ext()
        ctx = cam.read_chunk(addr - 0x0C, 0x40)
        cam.cleanup_ext()
    seed = ctx[0x0C : 0x14]
    print(f"LOADER 8-byte seed @ 0x{addr:X}: {seed.hex()}")
    if args.output:
        Path(args.output).write_bytes(seed)
        print(f"Saved 8-byte seed to {args.output}")
    return 0


def cmd_watch_dump(args: argparse.Namespace) -> int:
    """
    Wait for the camera to connect after triggering firmware decryption on-camera,
    then immediately dump the target memory region(s) before revocation.
    """
    addr = parse_int(args.addr)
    size = parse_int(args.size)
    print("Waiting for Nikon camera to connect over USB (unplug -> open Firmware Version menu -> plug in)...")
    while True:
        try:
            dev_id, name, mfg = find_nikon_device(args.device)
            break
        except RuntimeError:
            time.sleep(0.15)

    t0 = time.monotonic()
    print(f"Detected {name} ({mfg})! Dumping 0x{size:X} bytes from 0x{addr:X} immediately...")
    with NikonPtpDevice(dev_id) as cam:
        cam.init_ext()
        data = cam.read_memory(addr, size, progress=True)
        cam.cleanup_ext()
    dt = time.monotonic() - t0
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(data)
    print(f"Captured {len(data):,} bytes in {dt:.2f}s -> {out_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Nikon EXPEED 7 PTP Memory Reader (Windows WPD)")
    p.add_argument("--device", help="Optional substring to match a specific WPD device")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List connected WPD/PTP devices").set_defaults(func=cmd_list)

    p_probe = sub.add_parser("probe", help="Test PTP 0x94FD/0xF032 memory read on connected camera")
    p_probe.add_argument("--addr", default="0xA02800000", help="Address to probe (default: 0xA02800000)")
    p_probe.add_argument("--size", type=int, default=64, help="Bytes to read (1..1024, default: 64)")
    p_probe.set_defaults(func=cmd_probe)

    p_read = sub.add_parser("read", help="Dump a memory range to file")
    p_read.add_argument("--addr", required=True, help="Start 64-bit address (e.g. 0xA07800000)")
    p_read.add_argument("--size", required=True, help="Number of bytes (e.g. 0x100000 or 21274826)")
    p_read.add_argument("-o", "--output", required=True, help="Output binary file path")
    p_read.set_defaults(func=cmd_read)

    p_seed = sub.add_parser("dump-seed", help="Read Z5 II / ZR / Z50 II LOADER 8-byte SHA-1 seed")
    p_seed.add_argument("--addr", default="0x4000250C", help="Seed address (default: 0x4000250C)")
    p_seed.add_argument("-o", "--output", help="Optional output file for 8-byte seed")
    p_seed.set_defaults(func=cmd_dump_seed)

    p_watch = sub.add_parser(
        "watch-dump",
        help="Wait for USB plug-in and immediately dump a memory region (for key capture)",
    )
    p_watch.add_argument("--addr", required=True, help="Start address of shared memory / slot table")
    p_watch.add_argument("--size", required=True, help="Bytes to capture")
    p_watch.add_argument("-o", "--output", required=True, help="Output dump file")
    p_watch.set_defaults(func=cmd_watch_dump)

    return p


def main() -> int:
    hr = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    # S_OK (0) or S_FALSE (1) are both fine; RPC_E_CHANGED_MODE (0x80010106) means already init
    need_uninit = hr in (0, 1)
    try:
        parser = build_parser()
        args = parser.parse_args()
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if need_uninit:
            ctypes.windll.ole32.CoUninitialize()


if __name__ == "__main__":
    raise SystemExit(main())
