"""Permission inspection helpers for the instance's secrets.

The Windows half is intentionally isolated here so importing :mod:`endbot_cli.doctor`
on POSIX never touches ``ctypes.windll``. The pure ACE classification is platform
independent and unit-tested with synthetic entries.
"""

from __future__ import annotations

import os
import shlex
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

ACCESS_ALLOWED_ACE_TYPE = 0x0
ACCESS_ALLOWED_OBJECT_ACE_TYPE = 0x5
ACCESS_DENIED_OBJECT_ACE_TYPE = 0x6
SYSTEM_AUDIT_OBJECT_ACE_TYPE = 0x7
SYSTEM_ALARM_OBJECT_ACE_TYPE = 0x8
ACCESS_ALLOWED_CALLBACK_ACE_TYPE = 0x9
ACCESS_ALLOWED_CALLBACK_OBJECT_ACE_TYPE = 0xB
ACCESS_DENIED_CALLBACK_OBJECT_ACE_TYPE = 0xC
SYSTEM_AUDIT_CALLBACK_OBJECT_ACE_TYPE = 0xF
SYSTEM_ALARM_CALLBACK_OBJECT_ACE_TYPE = 0x10

ACCESS_OBJECT_TYPES = {
    ACCESS_ALLOWED_OBJECT_ACE_TYPE,
    ACCESS_DENIED_OBJECT_ACE_TYPE,
    SYSTEM_AUDIT_OBJECT_ACE_TYPE,
    SYSTEM_ALARM_OBJECT_ACE_TYPE,
    ACCESS_ALLOWED_CALLBACK_OBJECT_ACE_TYPE,
    ACCESS_DENIED_CALLBACK_OBJECT_ACE_TYPE,
    SYSTEM_AUDIT_CALLBACK_OBJECT_ACE_TYPE,
    SYSTEM_ALARM_CALLBACK_OBJECT_ACE_TYPE,
}
ALLOWING_TYPES = {
    ACCESS_ALLOWED_ACE_TYPE,
    ACCESS_ALLOWED_OBJECT_ACE_TYPE,
    ACCESS_ALLOWED_CALLBACK_ACE_TYPE,
    ACCESS_ALLOWED_CALLBACK_OBJECT_ACE_TYPE,
}
ACE_OBJECT_TYPE_PRESENT = 0x1
ACE_INHERITED_OBJECT_TYPE_PRESENT = 0x2

FILE_READ_DATA = 0x00000001
FILE_WRITE_DATA = 0x00000002
FILE_APPEND_DATA = 0x00000004
FILE_READ_EA = 0x00000008
FILE_WRITE_EA = 0x00000010
FILE_DELETE_CHILD = 0x00000040
FILE_READ_ATTRIBUTES = 0x00000080
FILE_WRITE_ATTRIBUTES = 0x00000100
DELETE = 0x00010000
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
GENERIC_ALL = 0x10000000
GENERIC_WRITE = 0x40000000
GENERIC_READ = 0x80000000

READ_OR_WRITE_MASK = (
    FILE_READ_DATA
    | FILE_WRITE_DATA
    | FILE_APPEND_DATA
    | FILE_READ_EA
    | FILE_WRITE_EA
    | FILE_DELETE_CHILD
    | FILE_READ_ATTRIBUTES
    | FILE_WRITE_ATTRIBUTES
    | DELETE
    | WRITE_DAC
    | WRITE_OWNER
    | GENERIC_ALL
    | GENERIC_WRITE
    | GENERIC_READ
)

BROAD_PRINCIPALS = {
    "S-1-1-0": "Everyone",
    "S-1-5-11": "Authenticated Users",
    "S-1-5-32-545": "BUILTIN\\Users",
    "S-1-5-32-546": "Guests",
    # Logon-type groups: anyone signed in that way, whoever they are.
    "S-1-5-2": "NETWORK",
    "S-1-5-3": "BATCH",
    "S-1-5-4": "INTERACTIVE",
    "S-1-5-6": "SERVICE",
    "S-1-5-7": "ANONYMOUS LOGON",
}
EVERYONE_SID = "S-1-1-0"


@dataclass(frozen=True, slots=True)
class AclEntry:
    """The parts of one ACE needed for the broad-principal decision."""

    ace_type: int
    mask: int
    sid: str
    flags: int = 0


@dataclass(frozen=True, slots=True)
class BroadGrant:
    sid: str
    principal: str
    mask: int


def broad_grants(entries: Iterable[AclEntry]) -> list[BroadGrant]:
    """Access-allowed ACEs for principals too broad for an Endbot secret.

    Deny ACEs do not make an allow ACE safe to keep, and inheritance-only ACEs are
    included because they grant the same access to future secret files.
    """

    grants = []
    for entry in entries:
        sid = entry.sid.upper()
        if entry.ace_type in ALLOWING_TYPES and sid in BROAD_PRINCIPALS and entry.mask & READ_OR_WRITE_MASK:
            grants.append(BroadGrant(sid=sid, principal=BROAD_PRINCIPALS[sid], mask=entry.mask))
    return grants


def read_dacl_entries(path: Path) -> list[AclEntry]:
    """Read the DACL of a file or directory with ``GetNamedSecurityInfoW`` (Windows only)."""

    if os.name != "nt":
        raise RuntimeError("Windows DACLs can only be read on Windows")

    import ctypes
    from ctypes import wintypes

    class AclSizeInformation(ctypes.Structure):
        _fields_ = [
            ("AceCount", wintypes.DWORD),
            ("AclBytesInUse", wintypes.DWORD),
            ("AclBytesFree", wintypes.DWORD),
        ]

    class AceHeader(ctypes.Structure):
        _fields_ = [
            ("AceType", ctypes.c_ubyte),
            ("AceFlags", ctypes.c_ubyte),
            ("AceSize", ctypes.c_ushort),
        ]

    advapi32 = ctypes.windll.advapi32
    kernel32 = ctypes.windll.kernel32
    void_p = ctypes.c_void_p
    void_pp = ctypes.POINTER(void_p)

    get_security = advapi32.GetNamedSecurityInfoW
    get_security.restype = wintypes.DWORD
    get_security.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        void_pp,
        void_pp,
        void_pp,
        void_pp,
        void_pp,
    ]
    get_ace = advapi32.GetAce
    get_ace.restype = wintypes.BOOL
    get_ace.argtypes = [void_p, wintypes.DWORD, void_pp]
    get_acl_information = advapi32.GetAclInformation
    get_acl_information.restype = wintypes.BOOL
    get_acl_information.argtypes = [void_p, ctypes.POINTER(AclSizeInformation), wintypes.DWORD, wintypes.DWORD]
    convert_sid = advapi32.ConvertSidToStringSidW
    convert_sid.restype = wintypes.BOOL
    convert_sid.argtypes = [void_p, void_pp]
    kernel32.LocalFree.restype = void_p
    kernel32.LocalFree.argtypes = [void_p]

    se_file_object = 1
    dacl_security_information = 0x00000004
    error_success = 0

    dacl = void_p()
    descriptor = void_p()
    result = get_security(
        str(path),
        se_file_object,
        dacl_security_information,
        None,
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if result != error_success:
        if descriptor:
            kernel32.LocalFree(descriptor)
        raise OSError(result, f"GetNamedSecurityInfoW failed with Windows error {result}")
    if not descriptor:
        raise OSError("GetNamedSecurityInfoW returned no security descriptor")

    def u32_at(address: int) -> int:
        return ctypes.c_uint32.from_address(address).value

    def sid_text(address: int) -> str:
        text_pointer = void_p()
        if not convert_sid(void_p(address), ctypes.byref(text_pointer)) or not text_pointer:
            return "<invalid SID>"
        try:
            return ctypes.wstring_at(text_pointer.value)
        finally:
            kernel32.LocalFree(text_pointer)

    try:
        if not dacl:
            return [AclEntry(ACCESS_ALLOWED_ACE_TYPE, GENERIC_ALL, EVERYONE_SID)]
        acl_information = AclSizeInformation()
        acl_size_information_class = 2
        if not get_acl_information(
            dacl, ctypes.byref(acl_information), ctypes.sizeof(acl_information), acl_size_information_class
        ):
            raise OSError(kernel32.GetLastError(), "GetAclInformation failed")
        entries = []
        for index in range(acl_information.AceCount):
            ace = void_p()
            if not get_ace(dacl, index, ctypes.byref(ace)) or not ace:
                raise OSError(kernel32.GetLastError(), f"GetAce failed for ACE {index}")
            address = ace.value
            header = ctypes.cast(ace, ctypes.POINTER(AceHeader)).contents
            if header.AceSize < 8:
                continue
            if header.AceType in ACCESS_OBJECT_TYPES:
                object_flags = u32_at(address + 8)
                sid_offset = 12
                if object_flags & ACE_OBJECT_TYPE_PRESENT:
                    sid_offset += 16
                if object_flags & ACE_INHERITED_OBJECT_TYPE_PRESENT:
                    sid_offset += 16
            else:
                sid_offset = 8
            if sid_offset + 8 > header.AceSize:
                continue
            entries.append(
                AclEntry(
                    ace_type=header.AceType,
                    flags=header.AceFlags,
                    mask=u32_at(address + 4),
                    sid=sid_text(address + sid_offset),
                )
            )
        return entries
    finally:
        kernel32.LocalFree(descriptor)


def windows_fix(path: Path) -> str:
    """Human instructions for locking one Windows path down; doctor never runs them."""

    username = os.environ.get("USERNAME") or "current-user"
    domain = os.environ.get("USERDOMAIN")
    account = f"{domain}\\{username}" if domain and username != "current-user" else username
    permission = "(OI)(CI)F" if path.is_dir() else "F"
    target = str(path)
    broad = " ".join(f"*{sid}" for sid in BROAD_PRINCIPALS)
    # SYSTEM and Administrators by SID: their names are translated on non-English Windows.
    return (
        f"run `icacls \"{target}\" /inheritance:r /remove:g {broad} "
        f"/grant:r \"{account}:{permission}\" \"*S-1-5-18:{permission}\" \"*S-1-5-32-544:{permission}\"`"
    )


def posix_mode(path: Path) -> int:
    """The permission bits without following a symlink."""

    return stat.S_IMODE(os.stat(path, follow_symlinks=False).st_mode)


def posix_fix(path: Path) -> str:
    mode = "700" if path.is_dir() else "600"
    return f"run `chmod {mode} {shlex.quote(str(path))}`"
