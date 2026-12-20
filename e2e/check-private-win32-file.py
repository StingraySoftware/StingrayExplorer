"""Read only the DACL of a task-owned Windows scientific export or project."""

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys


class AceHeader(ctypes.Structure):
    _fields_ = [("AceType", ctypes.c_ubyte), ("AceFlags", ctypes.c_ubyte), ("AceSize", wintypes.WORD)]


class AccessAllowedAce(ctypes.Structure):
    _fields_ = [("Header", AceHeader), ("Mask", wintypes.DWORD), ("SidStart", wintypes.DWORD)]


class AclSizeInformation(ctypes.Structure):
    _fields_ = [("AceCount", wintypes.DWORD), ("AclBytesInUse", wintypes.DWORD), ("AclBytesFree", wintypes.DWORD)]


def require(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


def check(path):
    if sys.platform != "win32":
        raise RuntimeError("Actual Windows NTFS permission verification required")
    assert path.is_absolute() and path.is_file()
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ptr = ctypes.c_void_p
    advapi.GetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ptr), ctypes.POINTER(ptr), ctypes.POINTER(ptr), ctypes.POINTER(ptr), ctypes.POINTER(ptr)]
    advapi.GetNamedSecurityInfoW.restype = wintypes.DWORD
    advapi.ConvertSidToStringSidW.argtypes = [ptr, ctypes.POINTER(ptr)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi.GetAclInformation.argtypes = [ptr, ptr, wintypes.DWORD, wintypes.DWORD]
    advapi.GetAclInformation.restype = wintypes.BOOL
    advapi.GetAce.argtypes = [ptr, wintypes.DWORD, ctypes.POINTER(ptr)]
    advapi.GetAce.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ptr]
    kernel.LocalFree.restype = ptr
    owner, dacl, descriptor = ptr(), ptr(), ptr()
    error = advapi.GetNamedSecurityInfoW(str(path), 1, 5, ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(descriptor))
    if error:
        raise ctypes.WinError(error)

    def sid_string(sid):
        value = ptr()
        require(advapi.ConvertSidToStringSidW(sid, ctypes.byref(value)))
        try:
            return ctypes.wstring_at(value)
        finally:
            kernel.LocalFree(value)

    try:
        assert owner.value and dacl.value, "Expected a non-null owner and DACL"
        own_sid = sid_string(owner)
        allowed = {"S-1-5-18": "system", "S-1-5-32-544": "administrators", "S-1-3-4": "owner", own_sid: "owner"}
        info = AclSizeInformation()
        require(advapi.GetAclInformation(dacl, ctypes.byref(info), ctypes.sizeof(info), 2))
        principals = set()
        for index in range(info.AceCount):
            ace_ptr = ptr()
            require(advapi.GetAce(dacl, index, ctypes.byref(ace_ptr)))
            ace = ctypes.cast(ace_ptr, ctypes.POINTER(AccessAllowedAce)).contents
            assert ace.Header.AceType == 0, "Unexpected ACE type in private file DACL"
            sid = sid_string(ptr(ace_ptr.value + AccessAllowedAce.SidStart.offset))
            assert sid in allowed, "Private scientific file granted access to an unexpected principal"
            # File full control is the production private-stage ACL contract.
            assert ace.Mask & 0x1F01FF == 0x1F01FF, "Expected full control for permitted principal"
            principals.add(allowed[sid])
        assert principals == {"system", "administrators", "owner"}
        return {"status": "passed", "principals": sorted(principals), "ace_count": info.AceCount}
    finally:
        kernel.LocalFree(descriptor)


if __name__ == "__main__":
    assert len(sys.argv) == 2
    print(json.dumps(check(Path(sys.argv[1]))))
