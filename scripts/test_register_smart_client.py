#!/usr/bin/env python3
"""Tests for the scope to permission mapping in scripts/register_smart_client.py.

Run: python scripts/test_register_smart_client.py

Needs `requests` (scripts/requirements.txt), which the script imports; no
network access and no Smile CDR server are used.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import register_smart_client as r  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
READ = {"FHIR_ALL_READ"}
WRITE = {"FHIR_ALL_WRITE", "FHIR_TRANSACTION", "FHIR_ALL_DELETE"}


def grants(scopes: list[str]) -> set[str]:
    """The data-access permissions the scopes map to, without the base ones
    every backend client gets."""
    base = {"ROLE_FHIR_CLIENT", "FHIR_CAPABILITIES", "FHIR_ACCESS_PARTITION_NAME"}
    return {a["permission"] for a in r.scopes_to_authorities(scopes)} - base


class ScopeAccessTests(unittest.TestCase):
    def assertAccess(self, scope: str, read: bool, write: bool) -> None:
        self.assertEqual(r.system_scope_access(scope), (read, write), scope)

    def test_v1_modes(self):
        self.assertAccess("system/*.read", True, False)
        self.assertAccess("system/Patient.read", True, False)
        self.assertAccess("system/*.write", False, True)
        self.assertAccess("system/Observation.write", False, True)
        self.assertAccess("system/*.*", True, True)
        self.assertAccess("system/Patient.*", True, True)

    def test_v2_read_letters(self):
        self.assertAccess("system/*.r", True, False)
        self.assertAccess("system/*.rs", True, False)
        self.assertAccess("system/Patient.s", True, False)

    def test_v2_write_letters(self):
        self.assertAccess("system/*.c", False, True)
        self.assertAccess("system/*.u", False, True)
        self.assertAccess("system/*.d", False, True)
        self.assertAccess("system/Patient.cud", False, True)

    def test_v2_read_and_write_letters(self):
        self.assertAccess("system/*.cruds", True, True)
        self.assertAccess("system/Observation.crs", True, True)
        self.assertAccess("system/Encounter.rus", True, True)

    def test_mode_comes_from_before_the_query(self):
        self.assertAccess("system/Observation.rs?category=http://loinc.org|1234-5", True, False)
        self.assertAccess("system/Observation.rs?code=x.write", True, False)
        self.assertAccess("system/Observation.rs?code=a.*", True, False)
        self.assertAccess("system/Observation.c?category=vital-signs", False, True)

    def test_unrecognised_modes_grant_nothing(self):
        for scope in ("system/*.", "system/*", "system/*.rc", "system/*.sr", "system/*.x",
                      "system/*.readwrite", "system/Patient.ss", "system/*.READ"):
            with self.subTest(scope=scope):
                self.assertEqual(r.system_scope_access(scope), (False, False))

    def test_non_system_scopes_grant_nothing(self):
        for scope in ("patient/*.read", "user/*.cruds", "patient/*.*", "launch", "openid",
                      "not_a_smart_scope", "Xsystem/*.read"):
            with self.subTest(scope=scope):
                self.assertEqual(r.system_scope_access(scope), (False, False))


class AuthoritiesTests(unittest.TestCase):
    def test_read_only_scopes(self):
        self.assertEqual(grants(["system/*.read"]), READ)
        self.assertEqual(grants(["system/Patient.s"]), READ)
        self.assertEqual(grants(["system/*.rs"]), READ)
        self.assertEqual(grants(["system/Observation.rs?code=x.write"]), READ)

    def test_write_only_scopes(self):
        self.assertEqual(grants(["system/*.write"]), WRITE)
        self.assertEqual(grants(["system/*.u"]), WRITE)
        self.assertEqual(grants(["system/Patient.cud"]), WRITE)

    def test_read_and_write_scopes(self):
        self.assertEqual(grants(["system/*.*"]), READ | WRITE)
        self.assertEqual(grants(["system/*.cruds"]), READ | WRITE)
        self.assertEqual(grants(["system/*.read", "system/Patient.c"]), READ | WRITE)

    def test_no_data_scopes(self):
        self.assertEqual(grants([]), set())
        self.assertEqual(grants(["openid", "patient/*.read"]), set())

    def test_partition_grant_names_the_tenant(self):
        auths = r.scopes_to_authorities(["system/*.read"], tenant="VENDOR-X")
        self.assertIn({"permission": "FHIR_ACCESS_PARTITION_NAME", "argument": "VENDOR-X"}, auths)

    def test_committed_clients_keep_their_grants(self):
        """The backend clients registered from smile/module-config map as before."""
        expected = {"system/*.read": READ, "system/*.*": READ | WRITE}
        for path in sorted((ROOT / "smile" / "module-config").glob("*-clients.json")):
            for client in json.loads(path.read_text()).get("clients", []):
                for scope in client.get("scopes", []):
                    if scope in expected:
                        self.assertEqual(grants([scope]), expected[scope], f"{path.name} {scope}")


class DefaultWriteRefusalTests(unittest.TestCase):
    def test_write_on_default_refused(self):
        for scopes in (["system/*.*"], ["system/*.write"], ["system/*.cruds"], ["system/*.u"],
                       ["system/Patient.cud"], ["system/*.read", "system/Patient.d"]):
            with self.subTest(scopes=scopes):
                self.assertIsNotNone(r.default_write_refusal("backend-service", scopes, "DEFAULT"))

    def test_read_on_default_allowed(self):
        for scopes in (["system/*.read"], ["system/Patient.s"], ["system/*.rs"],
                       ["system/Observation.rs?code=x.write"]):
            with self.subTest(scopes=scopes):
                self.assertIsNone(r.default_write_refusal("backend-service", scopes, "DEFAULT"))

    def test_write_in_own_tenant_allowed(self):
        self.assertIsNone(r.default_write_refusal("backend-service", ["system/*.cruds"], "VENDOR-X"))

    def test_default_in_a_tenant_list_refused(self):
        self.assertIsNotNone(r.default_write_refusal("backend-service", ["system/*.u"], "VENDOR-X,default"))

    def test_app_launch_clients_not_checked(self):
        self.assertIsNone(r.default_write_refusal("smart-app-launch", ["system/*.*"], "DEFAULT"))


if __name__ == "__main__":
    unittest.main()
