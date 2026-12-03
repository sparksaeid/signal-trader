"""Runtime patch for MetaTrader5's IPC handshake under Wine.

Vendored from https://github.com/blueTheEnigma/wine-mt5-ipc-patch (MIT).
Import this **before** MetaTrader5; it hooks ReadFile in the extension's IAT
and rewrites the 12-byte opcode 0x6d status reply from "initializing" (1) to
"ready" (2), which is the deadlock described in that project's README.

The IAT RVAs below are for `_core.cp311-win_amd64.pyd` from terminal build
6230/6231. A future MetaTrader5 package that moves them must re-derive them;
the patch fails softly (returns False) and the worker behaves as before.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes


def apply_ipc_patch() -> bool:
    if sys.platform != "win32":
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        GetModuleHandleW = kernel32.GetModuleHandleW
        GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        GetModuleHandleW.restype = wintypes.HMODULE

        import MetaTrader5  # noqa: F401  (loads the extension first)

        h_mod = GetModuleHandleW("_core.cp311-win_amd64.pyd")
        if not h_mod:
            h_mod = GetModuleHandleW("_core")
        if not h_mod:
            return False

        write_iat_rva = 0x140F0
        read_iat_rva = 0x140F8
        create_iat_rva = 0x140B8

        VirtualProtect = kernel32.VirtualProtect
        VirtualProtect.argtypes = [
            ctypes.c_void_p,
            ctypes.c_size_t,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        VirtualProtect.restype = wintypes.BOOL

        PAGE_EXECUTE_READWRITE = 0x40

        WRITEFILE_PROTO = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        )
        READFILE_PROTO = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HANDLE,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.c_void_p,
        )
        CREATEFILEW_PROTO = ctypes.WINFUNCTYPE(
            wintypes.HANDLE,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )

        orig_WriteFile_addr = ctypes.c_uint64.from_address(h_mod + write_iat_rva).value
        orig_ReadFile_addr = ctypes.c_uint64.from_address(h_mod + read_iat_rva).value
        orig_CreateFileW_addr = ctypes.c_uint64.from_address(h_mod + create_iat_rva).value

        real_WriteFile = WRITEFILE_PROTO(orig_WriteFile_addr)
        real_ReadFile = READFILE_PROTO(orig_ReadFile_addr)
        real_CreateFileW = CREATEFILEW_PROTO(orig_CreateFileW_addr)

        pipe_handles: set[int] = set()

        def my_CreateFileW(name, access, share, sec, disp, flags, template):
            handle = real_CreateFileW(name, access, share, sec, disp, flags, template)
            if name and "pipe" in str(name).lower():
                if handle and handle != -1:
                    pipe_handles.add(handle)
            return handle

        def my_WriteFile(handle, buf, count, written, overlapped):
            return real_WriteFile(handle, buf, count, written, overlapped)

        def my_ReadFile(handle, buf, count, read, overlapped):
            result = real_ReadFile(handle, buf, count, read, overlapped)
            if handle in pipe_handles and result:
                read_value = read.contents.value if read else 0
                if read_value == 12:
                    data = (ctypes.c_uint8 * 12).from_address(buf)
                    if data[0] == 0x6D:
                        data[8] = 0x02
            return result

        cb_CreateFileW = CREATEFILEW_PROTO(my_CreateFileW)
        cb_WriteFile = WRITEFILE_PROTO(my_WriteFile)
        cb_ReadFile = READFILE_PROTO(my_ReadFile)

        apply_ipc_patch._cbs = [cb_CreateFileW, cb_WriteFile, cb_ReadFile]  # type: ignore[attr-defined]

        old_prot = wintypes.DWORD()
        for rva, cb in (
            (create_iat_rva, cb_CreateFileW),
            (write_iat_rva, cb_WriteFile),
            (read_iat_rva, cb_ReadFile),
        ):
            pointer = h_mod + rva
            VirtualProtect(pointer, 8, PAGE_EXECUTE_READWRITE, ctypes.byref(old_prot))
            ctypes.c_uint64.from_address(pointer).value = ctypes.cast(cb, ctypes.c_void_p).value
            VirtualProtect(pointer, 8, old_prot.value, ctypes.byref(old_prot))
        return True
    except Exception as exc:  # pragma: no cover - only on a misconfigured prefix
        sys.stderr.write(f"Failed to apply Wine IPC patch: {exc}\n")
        return False


apply_ipc_patch()
