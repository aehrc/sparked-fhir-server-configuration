#!/usr/bin/env python3
"""Tests for scripts/manage_smart_users.py. Run: python scripts/test_manage_smart_users.py

Needs `requests` (scripts/requirements.txt), which the script imports; no
network access and no Smile CDR server are used.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import manage_smart_users as m  # noqa: E402


def contexts(payload: dict) -> dict[str, str]:
    return {c["contextType"]: c["resourceId"] for c in payload.get("defaultLaunchContexts", [])}


class LaunchContextTests(unittest.TestCase):
    def test_patient_context_is_the_bare_id(self):
        """Smile CDR copies the patient context into the token's `patient`
        claim verbatim, and SMART App Launch wants the bare id there."""
        payload = m.build_user_payload("u", "p", patient_id="baratz-toni")
        self.assertEqual(contexts(payload)["patient"], "baratz-toni")

    def test_leading_patient_prefix_is_removed(self):
        payload = m.build_user_payload("u", "p", patient_id="Patient/hennessy-billy")
        self.assertEqual(contexts(payload)["patient"], "hennessy-billy")

    def test_practitioner_context_keeps_its_type(self):
        """smart-post-authorize.js sets fhirUser to <audience>/<resourceId>
        from the practitioner context, so it stays Practitioner/<id>."""
        for given in ("guthrie-aaron", "Practitioner/guthrie-aaron"):
            with self.subTest(given=given):
                payload = m.build_user_payload("u", "p", practitioner_id=given)
                self.assertEqual(contexts(payload)["practitioner"], "Practitioner/guthrie-aaron")

    def test_both_contexts(self):
        payload = m.build_user_payload(
            "connectathon-user", "p", practitioner_id="guthrie-aaron", patient_id="baratz-toni"
        )
        self.assertEqual(
            contexts(payload),
            {"practitioner": "Practitioner/guthrie-aaron", "patient": "baratz-toni"},
        )

    def test_no_contexts_without_ids(self):
        self.assertNotIn("defaultLaunchContexts", m.build_user_payload("u", "p"))

    def test_malformed_patient_id_is_refused(self):
        for bad in ("", "Patient/", "Organization/x", "Patient/a/b"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                m.patient_context_id(bad)

    def test_bulk_refuses_a_bad_patient_id_before_creating_anyone(self):
        manager = m.SmartUserManager("https://example.invalid", "eA==", dry_run=False)
        posted = []
        manager.session.post = lambda *a, **k: posted.append(a)  # type: ignore[method-assign]
        manager.check_user_exists = lambda username: False  # type: ignore[method-assign]
        users = {"users": [
            {"username": "first", "patientId": "baratz-toni"},
            {"username": "second", "patientId": "Organization/x"},
        ]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(users, f)
        try:
            with redirect_stdout(StringIO()), self.assertRaises(ValueError):
                manager.create_bulk(f.name)
        finally:
            Path(f.name).unlink()
        self.assertEqual(posted, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
