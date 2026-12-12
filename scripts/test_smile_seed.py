#!/usr/bin/env python3
"""Tests for scripts/smile_seed.py. Run: python scripts/test_smile_seed.py

No network: declared dependencies come from DEPS below (read from each
package's package.json on 12 Dec 2026), and every run writes into a copy of
module-config/ and deploy/smilecdr/."""

from __future__ import annotations

import contextlib
import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402
import smile_seed as s  # noqa: E402

DEPS = {
    "hl7.terminology.r4#7.5.0": {"hl7.fhir.r4.core": "4.0.1"},
    "hl7.fhir.uv.smart-app-launch#2.2.0": {"hl7.fhir.r4.core": "4.0.1", "hl7.fhir.uv.extensions": "5.1.0-snapshot1",
                                           "hl7.terminology": "5.5.0"},
    "hl7.fhir.uv.ipa#1.1.0": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "6.2.0",
                              "hl7.fhir.uv.extensions.r4": "5.2.0", "hl7.fhir.uv.smart-app-launch": "2.0.0"},
    "hl7.fhir.uv.xver-r5.r4#0.1.0": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.1.0",
                                     "hl7.fhir.uv.extensions.r4": "5.2.0"},
    "hl7.fhir.au.base#6.0.0": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.0.1",
                               "hl7.fhir.uv.extensions.r4": "5.2.0"},
    "hl7.fhir.au.base#6.1.1-draft": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.2.0",
                                     "hl7.fhir.uv.extensions.r4": "5.3.0", "hl7.fhir.uv.xver-r5.r4": "0.1.0"},
    "hl7.fhir.au.base#7.0.0-ballot1": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.3.0",
                                       "hl7.fhir.uv.extensions.r4": "5.3.0", "hl7.fhir.uv.xver-r5.r4": "0.1.0"},
    "hl7.fhir.au.base#7.0.0-preview1": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.5.0",
                                        "hl7.fhir.uv.extensions.r4": "5.4.1", "hl7.fhir.uv.xver-r5.r4": "0.1.0"},
    "hl7.fhir.au.core#2.0.0": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.0.1",
                               "hl7.fhir.uv.extensions.r4": "5.2.0", "hl7.fhir.au.base": "6.0.0",
                               "hl7.fhir.uv.smart-app-launch": "2.2.0", "hl7.fhir.uv.ipa": "1.1.0"},
    "hl7.fhir.au.core#2.1.0-draft": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.2.0",
                                     "hl7.fhir.uv.extensions.r4": "5.3.0", "hl7.fhir.au.base": "6.1.1-draft",
                                     "hl7.fhir.uv.smart-app-launch": "2.2.0", "hl7.fhir.uv.ipa": "1.1.0"},
    "hl7.fhir.au.core#3.0.0-ballot1": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.3.0",
                                       "hl7.fhir.uv.extensions.r4": "5.3.0", "hl7.fhir.au.base": "7.0.0-ballot1",
                                       "hl7.fhir.uv.smart-app-launch": "2.2.0", "hl7.fhir.uv.ipa": "1.1.0"},
    "hl7.fhir.au.core#3.0.0-preview1": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.5.0",
                                        "hl7.fhir.uv.extensions.r4": "5.4.1", "hl7.fhir.au.base": "7.0.0-preview1",
                                        "hl7.fhir.uv.smart-app-launch": "2.2.0", "hl7.fhir.uv.ipa": "1.1.0"},
    "hl7.fhir.au.ps#1.0.0": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.2.0",
                             "hl7.fhir.uv.extensions.r4": "5.3.0", "hl7.fhir.uv.ips": "2.0.1",
                             "hl7.fhir.au.core": "2.0.0"},
    "hl7.fhir.au.ps#1.1.0-draft": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.5.0",
                                   "hl7.fhir.uv.extensions.r4": "5.4.1", "hl7.fhir.uv.ips": "2.0.1",
                                   "hl7.fhir.au.core": "3.0.0-preview1"},
    "hl7.fhir.uv.ips#2.0.1": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.2.0",
                              "hl7.fhir.uv.ipa": "1.1.0", "hl7.fhir.uv.extensions.r4": "5.3.0"},
}


def deps(extra: dict | None = None):
    return lambda: {**DEPS, **(extra or {})}


def no_network():
    raise AssertionError("dependencies read when nothing new was placed")


@contextlib.contextmanager
def tree():
    """A copy of the files the generator owns."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for top in s.OWNED:
            shutil.copytree(c.REPO_ROOT / top, root / top)
        yield root


def seed(root: Path) -> list[str]:
    return s.read_seed((root / s.MULTINODE).read_text(encoding="utf-8"))[2]


def registered(root: Path) -> list[str]:
    import yaml
    values = yaml.safe_load((root / s.VALUES).read_text(encoding="utf-8"))["mappedFiles"]
    return list(values)


def mounted(root: Path) -> list[str]:
    import yaml
    return list(yaml.safe_load((root / "deploy/smilecdr/mapped-files.yaml").read_text(encoding="utf-8"))["mappedFiles"])


def entry(data: dict, r: str) -> dict:
    return next(e for e in data["entries"] if c.entry_ref(e) == r)


def without(data: dict, *refs: str) -> dict:
    out = copy.deepcopy(data)
    out["entries"] = [e for e in out["entries"] if c.entry_ref(e) not in refs]
    return out


class GoldenTests(unittest.TestCase):
    def test_todays_catalogue_renders_the_committed_tree_byte_for_byte(self):
        self.assertEqual(s.check(c.load_file()), [])

    def test_a_write_changes_nothing(self):
        with tree() as root:
            self.assertEqual(s.generate(c.load_file(), root, no_network), [])
            self.assertEqual(s.tree_diff(c.REPO_ROOT, root), [])

    def test_the_seed_settings_match_the_catalogue(self):
        data = c.load_file()
        for r, (e, name) in s.wanted(data).items():
            text = (c.REPO_ROOT / s.PACKAGES / name).read_text(encoding="utf-8")
            self.assertEqual(text, s.package_json(e), r)


class NewEntryTests(unittest.TestCase):
    def test_a_new_smile_entry_writes_its_files_beside_the_old_ones(self):
        data = c.load_file()
        data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile", "tx-dev"]})
        extra = {"hl7.fhir.au.core#3.0.0": DEPS["hl7.fhir.au.core#3.0.0-preview1"]}
        with tree() as root:
            before = (seed(root), registered(root), mounted(root))
            changes = s.generate(data, root, deps(extra))
            name = "package-aucore-3.0.0.json"
            self.assertIn(f"wrote {s.PACKAGES / name}", changes)
            self.assertEqual(json.loads((root / s.PACKAGES / name).read_text()), {
                "name": "hl7.fhir.au.core", "version": "3.0.0",
                "installMode": "STORE_AND_INSTALL", "fetchDependencies": False})
            # Added at the end of each list; nothing else moves or goes.
            self.assertEqual(seed(root), before[0] + [name])
            self.assertEqual(registered(root), before[1] + [name])
            self.assertEqual(mounted(root), before[2][:-2] + [name] + before[2][-2:])
            diff = "".join(s.tree_diff(c.REPO_ROOT, root))
            self.assertNotIn("\n-  package-", diff)
            self.assertNotIn("\n-    \"", diff)
            # And the result is stable.
            self.assertEqual(s.generate(data, root, no_network), [])

    def test_a_non_registry_source_is_the_package_url(self):
        e = {"package": "hl7.fhir.au.ps", "version": "1.2.0-draft", "targets": ["smile"],
             "source": "https://example.org/ps/package.tgz"}
        self.assertEqual(json.loads(s.package_json(e))["packageUrl"], "https://example.org/ps/package.tgz")
        e["smile"] = {"package_url": "file:/home/smile/smilecdr/customerlib/ps.tgz", "install_mode": "STORE_ONLY",
                      "fetch_dependencies": True}
        self.assertEqual(s.package_json(e), json.dumps({
            "name": "hl7.fhir.au.ps", "version": "1.2.0-draft", "installMode": "STORE_ONLY",
            "fetchDependencies": True, "packageUrl": "file:/home/smile/smilecdr/customerlib/ps.tgz"}, indent=2) + "\n")

    def test_a_package_without_a_file_stem_is_refused(self):
        data = c.load_file()
        data["packages"]["hl7.fhir.au.ereq"] = {"title": "AU eRequesting"}
        entry(data, "hl7.fhir.au.ereq#1.0.1")["targets"].append("smile")
        with tree() as root, self.assertRaisesRegex(s.SeedError, "smile_file_stem"):
            s.generate(data, root, deps())

    def test_the_check_reports_a_new_entry_without_reading_the_network(self):
        data = c.load_file()
        data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]})
        with tree() as root, self.assertRaisesRegex(s.SeedError, r"does not seed hl7\.fhir\.au\.core#3\.0\.0"):
            s.check(data, root)

    def test_the_check_finds_a_hand_edit(self):
        with tree() as root:
            path = root / s.PACKAGES / "package-aucore-2.0.0.json"
            path.write_text(path.read_text().replace("STORE_AND_INSTALL", "STORE_ONLY"))
            diff = "".join(s.check(c.load_file(), root))
            self.assertIn("package-aucore-2.0.0.json", diff)
            self.assertIn('-  "installMode": "STORE_ONLY"', diff)


class OrderTests(unittest.TestCase):
    def test_older_versions_and_dependencies_come_first(self):
        """#171 again: AU Base 6.0.0 and AU Core 2.0.0 added to a seed that already
        holds newer versions and AU PS 1.0.0, which declares AU Core 2.0.0."""
        full = c.load_file()
        with tree() as root:
            s.generate(without(full, "hl7.fhir.au.base#6.0.0", "hl7.fhir.au.core#2.0.0"), root, no_network)
            before = seed(root)
            self.assertNotIn("package-aucore-2.0.0.json", before)
            s.generate(full, root, deps())
            after = seed(root)
            at = after.index
            # Additive: what was there keeps its relative order.
            self.assertEqual([n for n in after if n in before], before)
            self.assertLess(at("package-au-base-6.0.0.json"), at("package-au-base-6.1.1-draft.json"))
            self.assertLess(at("package-au-base-6.0.0.json"), at("package-aucore-2.0.0.json"))
            self.assertLess(at("package-aucore-2.0.0.json"), at("package-aucore-2.1.0-draft.json"))
            self.assertLess(at("package-aucore-2.0.0.json"), at("package-au-patient-summary-1.0.0.json"))
            for dep in ("package-hl7-terminology-7.5.0.json", "package-smart-app-launch-2.2.0.json",
                        "package-ipa-1.1.0.json"):
                self.assertLess(at(dep), at("package-aucore-2.0.0.json"), dep)

    def test_a_new_dependency_listed_later_is_seeded_first(self):
        data = c.load_file()
        data["packages"]["hl7.fhir.uv.example"] = {"title": "Example", "smile_file_stem": "example"}
        data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]})
        data["entries"].append({"package": "hl7.fhir.uv.example", "version": "1.0.0", "targets": ["smile"]})
        extra = {"hl7.fhir.au.core#3.0.0": {**DEPS["hl7.fhir.au.core#3.0.0-preview1"], "hl7.fhir.uv.example": "1.0.0"},
                 "hl7.fhir.uv.example#1.0.0": {"hl7.fhir.r4.core": "4.0.1"}}
        with tree() as root:
            s.generate(data, root, deps(extra))
            self.assertEqual(seed(root)[-2:], ["package-example-1.0.0.json", "package-aucore-3.0.0.json"])

    def test_a_dependency_served_through_an_override_is_placed_after_its_server(self):
        data = c.load_file()
        data["entries"].append({"package": "hl7.fhir.au.ps", "version": "1.2.0", "targets": ["smile"]})
        # Declares HL7 Terminology 7.2.0, served by 7.5.0 (an override); 7.5.0 is first anyway.
        extra = {"hl7.fhir.au.ps#1.2.0": DEPS["hl7.fhir.au.ps#1.0.0"]}
        smile = set(s.wanted(data))
        self.assertEqual(s.resolve(data, smile, "hl7.terminology.r4", "7.2.0"), "hl7.terminology.r4#7.5.0")
        self.assertIsNone(s.resolve(data, smile, "hl7.fhir.r4.core", "4.0.1"))
        with tree() as root:
            s.generate(data, root, deps(extra))
            self.assertEqual(seed(root)[-1], "package-au-patient-summary-1.2.0.json")

    def test_versions_out_of_catalogue_order_are_refused(self):
        data = c.load_file()
        base = [e for e in data["entries"] if c.entry_ref(e) == "hl7.fhir.au.base#6.0.0"][0]
        data["entries"].remove(base)
        data["entries"].append(base)
        with tree() as root, self.assertRaisesRegex(s.SeedError, "oldest first"):
            s.generate(data, root, no_network)

    def test_an_impossible_place_is_refused(self):
        data = c.load_file()
        data["entries"].append({"package": "hl7.fhir.au.base", "version": "5.0.0", "targets": ["smile"]})
        # Listed last, so newer than 7.0.0-preview1, but declared by AU Core 2.0.0, early in the seed.
        extra = {"hl7.fhir.au.base#5.0.0": {"hl7.fhir.r4.core": "4.0.1"},
                 "hl7.fhir.au.core#2.0.0": {**DEPS["hl7.fhir.au.core#2.0.0"], "hl7.fhir.au.base": "5.0.0"}}
        with tree() as root, self.assertRaisesRegex(s.SeedError, "cannot be placed"):
            s.generate(data, root, deps(extra))


class RemovalTests(unittest.TestCase):
    def test_a_retired_entry_is_not_seeded_and_its_file_goes(self):
        data = c.load_file()
        entry(data, "hl7.fhir.au.ps#1.0.0")["retired"] = {"reason": "test", "record": "igs.yaml"}
        with tree() as root:
            before = seed(root)
            changes = s.generate(data, root, no_network)
            name = "package-au-patient-summary-1.0.0.json"
            self.assertIn(f"aucore no longer seeds {name} (retired or not in igs.yaml)", changes)
            self.assertEqual(seed(root), [n for n in before if n != name])
            self.assertFalse((root / s.PACKAGES / name).exists())
            self.assertNotIn(name, registered(root))
            self.assertNotIn(name, mounted(root))

    def test_a_newer_version_never_replaces_an_older_one(self):
        data = c.load_file()
        data["entries"].append({"package": "hl7.fhir.au.base", "version": "7.0.0", "targets": ["smile"]})
        with tree() as root:
            before = seed(root)
            s.generate(data, root, deps({"hl7.fhir.au.base#7.0.0": DEPS["hl7.fhir.au.base#7.0.0-preview1"]}))
            self.assertEqual(seed(root), before + ["package-au-base-7.0.0.json"])
            for name in before:
                self.assertTrue((root / s.PACKAGES / name).exists(), name)

    def test_a_file_another_node_still_names_is_kept(self):
        # The disabled hl7au node seeds AU Base 6.1.1-draft and AU Core 2.1.0-draft.
        data = c.load_file()
        entry(data, "hl7.fhir.au.base#6.1.1-draft")["retired"] = {"reason": "test", "record": "igs.yaml"}
        with tree() as root, self.assertRaisesRegex(s.SeedError, "package-au-base-6.1.1-draft.json, which is neither"):
            s.generate(data, root, no_network)

    def test_unseeded_files_stay_mounted_and_must_exist(self):
        data = c.load_file()
        with tree() as root:
            for u in data["smile_unseeded_files"]:
                self.assertIn(u["file"], registered(root))
                self.assertIn(u["file"], mounted(root))
                self.assertNotIn(u["file"], seed(root))
            (root / s.PACKAGES / data["smile_unseeded_files"][0]["file"]).unlink()
            with self.assertRaisesRegex(s.SeedError, "does not exist"):
                s.generate(data, root, no_network)

    def test_an_unlisted_package_file_is_removed(self):
        with tree() as root:
            (root / s.PACKAGES / "package-stray-1.0.0.json").write_text("{}\n")
            changes = s.generate(c.load_file(), root, no_network)
            self.assertEqual(changes, [f"removed {s.PACKAGES / 'package-stray-1.0.0.json'}"])
            self.assertFalse((root / s.PACKAGES / "package-stray-1.0.0.json").exists())

    def test_an_unseeded_file_a_disabled_node_names_cannot_be_dropped(self):
        data = c.load_file()
        data["smile_unseeded_files"] = [u for u in data["smile_unseeded_files"]
                                        if u["file"] != "package-au-erequesting-1.0.0.json"]
        with tree() as root, self.assertRaisesRegex(s.SeedError, "package-au-erequesting-1.0.0.json, which is neither"):
            s.generate(data, root, no_network)


class ValuesTests(unittest.TestCase):
    TEXT = ("a: 1\nmappedFiles:\n  # logback.xml:\n  #   path: /x\n"
            f"  package-b-1.json:\n    path: {s.SEEDING}\n  other.js:\n    path: /y\n"
            f"  package-a-1.json:\n    path: {s.SEEDING}\n\n# next\nb: 2\n")

    def test_order_is_kept_and_new_names_follow(self):
        out = s.render_values(self.TEXT, ["package-a-1.json", "package-c-1.json", "package-b-1.json"])
        self.assertEqual(out, (
            "a: 1\nmappedFiles:\n  # logback.xml:\n  #   path: /x\n"
            f"  package-b-1.json:\n    path: {s.SEEDING}\n  package-a-1.json:\n    path: {s.SEEDING}\n"
            f"  package-c-1.json:\n    path: {s.SEEDING}\n  other.js:\n    path: /y\n\n# next\nb: 2\n"))

    def test_a_dropped_name_goes_and_the_rest_is_untouched(self):
        out = s.render_values(self.TEXT, ["package-a-1.json"])
        self.assertNotIn("package-b-1.json", out)
        self.assertIn("  other.js:\n    path: /y\n", out)
        self.assertTrue(out.endswith("\n\n# next\nb: 2\n"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
