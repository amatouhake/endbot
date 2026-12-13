"""Unit tests for secret permission inspection, plus one real Windows DACL read."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from endbot_cli.secret_permissions import (
    ACCESS_ALLOWED_ACE_TYPE,
    ACCESS_ALLOWED_OBJECT_ACE_TYPE,
    FILE_READ_DATA,
    FILE_WRITE_ATTRIBUTES,
    FILE_WRITE_DATA,
    GENERIC_ALL,
    GENERIC_READ,
    AclEntry,
    broad_grants,
    read_dacl_entries,
)

ACCESS_DENIED_ACE_TYPE = 0x1
INHERIT_ONLY_ACE = 0x08
FILE_EXECUTE = 0x00000020
READ_CONTROL = 0x00020000
SYNCHRONIZE = 0x00100000


def principals(entries: list[AclEntry]) -> list[str]:
    return [grant.principal for grant in broad_grants(entries)]


class BroadGrantClassificationTests(unittest.TestCase):
    def test_every_broad_principal_with_read_or_write_is_reported(self) -> None:
        entries = [
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, FILE_READ_DATA, "S-1-1-0"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, FILE_WRITE_DATA, "S-1-5-11"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, GENERIC_READ, "S-1-5-32-545"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, GENERIC_ALL, "S-1-5-32-546"),
        ]
        self.assertEqual(
            principals(entries),
            ["Everyone", "Authenticated Users", "BUILTIN\\Users", "Guests"],
        )

    def test_logon_type_groups_are_broad(self) -> None:
        entries = [
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, GENERIC_READ, "S-1-5-4"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, GENERIC_READ, "S-1-5-2"),
        ]
        self.assertEqual(principals(entries), ["INTERACTIVE", "NETWORK"])

    def test_object_and_inherit_only_allows_are_grants_to_secret_files(self) -> None:
        entries = [
            AclEntry(ACCESS_ALLOWED_OBJECT_ACE_TYPE, FILE_WRITE_ATTRIBUTES, "S-1-1-0"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, FILE_READ_DATA, "S-1-5-11", flags=INHERIT_ONLY_ACE),
        ]
        self.assertEqual(principals(entries), ["Everyone", "Authenticated Users"])

    def test_denies_execute_only_and_specific_accounts_are_not_broad_grants(self) -> None:
        entries = [
            AclEntry(ACCESS_DENIED_ACE_TYPE, FILE_READ_DATA | FILE_WRITE_DATA, "S-1-1-0"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, FILE_EXECUTE | READ_CONTROL | SYNCHRONIZE, "S-1-5-11"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, FILE_READ_DATA, "S-1-5-21-1000-1000-1000-1001"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, GENERIC_ALL, "S-1-5-18"),
            AclEntry(ACCESS_ALLOWED_ACE_TYPE, GENERIC_ALL, "S-1-5-32-544"),
        ]
        self.assertEqual(principals(entries), [])


@unittest.skipUnless(os.name == "nt", "uses a real Windows DACL")
class WindowsDaclTests(unittest.TestCase):
    def icacls(self, *arguments: str) -> None:
        try:
            result = subprocess.run(["icacls", *arguments], capture_output=True, check=False)
        except FileNotFoundError:
            self.skipTest("icacls is not available")
        output = result.stdout.decode(errors="replace") + result.stderr.decode(errors="replace")
        self.assertEqual(result.returncode, 0, output)

    def test_a_real_everyone_read_ace_is_classified(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "secret.txt"
            target.write_text("not a real secret", encoding="utf-8")
            self.icacls(str(target), "/inheritance:r")
            self.icacls(str(target), "/grant", "Everyone:(R)")
            self.assertIn("Everyone", principals(read_dacl_entries(target)))

            username = os.environ.get("USERNAME", "")
            domain = os.environ.get("USERDOMAIN")
            account = f"{domain}\\{username}" if domain and username else username
            self.icacls(str(target), "/remove:g", "*S-1-1-0")
            self.icacls(str(target), "/grant:r", f"{account}:F", "SYSTEM:F", "Administrators:F")
            self.assertEqual(principals(read_dacl_entries(target)), [])


if __name__ == "__main__":
    unittest.main()
