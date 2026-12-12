#!/usr/bin/env python3
"""Tests for scripts/smile_seed.py. Run: python scripts/test_smile_seed.py

No network: declared dependencies come from DEPS below (read from each
package's package.json on 12 Dec 2026), and every run writes into a copy of
smile/module-config/ and smile/deploy/."""

from __future__ import annotations

import contextlib
import copy
import difflib
import filecmp
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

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
    """A Declared that serves DEPS (and extra) and refuses anything else."""
    table = {**DEPS, **(extra or {})}

    def declared(r: str) -> dict[str, str]:
        if r not in table:
            raise AssertionError(f"no declared dependencies for {r} in the test table")
        return table[r]
    return declared


def no_network(r: str):
    raise AssertionError(f"dependencies of {r} read when nothing new was placed")


@contextlib.contextmanager
def tree():
    """A copy of the files the generator owns."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for top in OWNED:
            shutil.copytree(c.REPO_ROOT / top, root / top)
        for rel in OWNED_FILES:
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(c.REPO_ROOT / rel, root / rel)
        yield root


# What the generator writes, relative to the repository root: directories, and files.
OWNED = (Path("smile") / "module-config", Path("smile") / "deploy")
OWNED_FILES = (s.TF_FILE,)


def tree_diff(committed: Path, rendered: Path) -> str:
    """Unified diff of every file under OWNED that differs between two roots."""
    out: list[str] = []
    for top in OWNED:
        names = {p.relative_to(committed) for p in (committed / top).rglob("*") if p.is_file()}
        names |= {p.relative_to(rendered) for p in (rendered / top).rglob("*") if p.is_file()}
        for rel in sorted(names):
            a, b = committed / rel, rendered / rel
            if a.exists() and b.exists() and filecmp.cmp(a, b, shallow=False):
                continue
            old = a.read_text(encoding="utf-8").splitlines(keepends=True) if a.exists() else []
            new = b.read_text(encoding="utf-8").splitlines(keepends=True) if b.exists() else []
            out.extend(difflib.unified_diff(old, new, f"a/{rel}", f"b/{rel}"))
    for rel in OWNED_FILES:
        a, b = committed / rel, rendered / rel
        old = a.read_text(encoding="utf-8").splitlines(keepends=True) if a.exists() else []
        new = b.read_text(encoding="utf-8").splitlines(keepends=True) if b.exists() else []
        out.extend(difflib.unified_diff(old, new, f"a/{rel}", f"b/{rel}"))
    return "".join(out)


def seed(root: Path) -> list[str]:
    return s.read_seed((root / s.MULTINODE).read_text(encoding="utf-8"))[2]


def set_seed(root: Path, names: list[str]) -> None:
    """A hand edit of aucore's seed."""
    path = root / s.MULTINODE
    path.write_text(s.render_multinode(path.read_text(encoding="utf-8"), names), encoding="utf-8")


def registered(root: Path) -> list[str]:
    values = yaml.safe_load((root / s.VALUES).read_text(encoding="utf-8"))["mappedFiles"]
    return [n for n in values if n.startswith("package-")]


def mounted(root: Path) -> list[str]:
    return list(yaml.safe_load((root / s.MAPPED_OUT).read_text(encoding="utf-8"))["mappedFiles"])


def entry(data: dict, r: str) -> dict:
    return next(e for e in data["entries"] if c.entry_ref(e) == r)


def retire(data: dict, *refs: str) -> dict:
    out = copy.deepcopy(data)
    for r in refs:
        entry(out, r)["retired"] = {"reason": "test", "record": "igs.yaml"}
    return out


def tgz(members: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, body in members:
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return buf.getvalue()


def package_tgz(dependencies: dict[str, str], tail: bytes = b"") -> bytes:
    manifest = json.dumps({"name": "x", "version": "1.0.0", "dependencies": dependencies}).encode()
    members = [("package/package.json", manifest)]
    if tail:
        members.append(("package/StructureDefinition-big.json", tail))
    return tgz(members)


def only_added(old: str, new: str) -> bool:
    """new is old with lines inserted, none removed or changed."""
    ops = difflib.SequenceMatcher(a=old.split("\n"), b=new.split("\n"), autojunk=False).get_opcodes()
    return all(tag in ("equal", "insert") for tag, *_ in ops)


EXAMPLE = {"title": "Example", "smile_file_stem": "example"}
PS_DRAFT = "hl7.fhir.au.ps#1.1.0-draft"
PS_FILE_URL = "file:/home/smile/smilecdr/customerlib/hl7.fhir.au.ps-1.1.0-draft.tgz"


def as_in_158(data: dict) -> dict:
    """data with AU PS 1.1.0-draft as #158 seeded it before it was vendored: a
    smile.package_url naming the customerlib copy, and no committed file."""
    e = entry(data, PS_DRAFT)
    del e["vendored_file"]
    e["smile"] = {"package_url": PS_FILE_URL}
    return data


class GoldenTests(unittest.TestCase):
    def test_todays_catalogue_renders_the_committed_tree_byte_for_byte(self):
        self.assertEqual(s.check(c.load_file()), [])

    def test_a_write_changes_nothing(self):
        with tree() as root:
            self.assertEqual(s.generate(c.load_file(), root, no_network), [])
            self.assertEqual(tree_diff(c.REPO_ROOT, root), "")

    def test_the_seed_settings_match_the_catalogue(self):
        data = c.load_file()
        for r, (e, name) in s.wanted(data).items():
            text = (c.REPO_ROOT / s.PACKAGES / name).read_text(encoding="utf-8")
            self.assertEqual(text, s.package_json(e), r)

    def test_the_package_file_pattern_is_the_schemas(self):
        schema = json.loads(c.SCHEMA.read_text(encoding="utf-8"))
        file_pattern = schema["properties"]["smile_unseeded_files"]["items"]["properties"]["file"]["pattern"]
        self.assertEqual(file_pattern, f"^{s.PACKAGE_FILE.pattern}$")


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
            for rel in (s.VALUES, s.MAPPED_OUT):
                self.assertTrue(only_added((c.REPO_ROOT / rel).read_text(), (root / rel).read_text()), rel)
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

    def test_nothing_is_written_when_the_render_fails(self):
        data = c.load_file()
        data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]})
        extra = {"hl7.fhir.au.core#3.0.0": DEPS["hl7.fhir.au.core#3.0.0-preview1"]}
        with tree() as root:
            values = root / s.VALUES
            # A registration with a second field: the values render refuses it,
            # after the package file and the seed have been rendered.
            values.write_text(values.read_text().replace(
                f"  package-ipa-1.1.0.json:\n    path: {s.SEEDING}\n",
                f"  package-ipa-1.1.0.json:\n    path: {s.SEEDING}\n    data: x\n"))
            edited = values.read_text()
            with self.assertRaisesRegex(s.SeedError, "more than its path line"):
                s.generate(data, root, deps(extra))
            self.assertFalse((root / s.PACKAGES / "package-aucore-3.0.0.json").exists())
            self.assertEqual(seed(root), seed(c.REPO_ROOT))
            self.assertEqual(values.read_text(), edited)
            self.assertEqual((root / s.MAPPED_OUT).read_text(), (c.REPO_ROOT / s.MAPPED_OUT).read_text())


class OrderTests(unittest.TestCase):
    def test_older_versions_and_dependencies_come_first(self):
        """#171 again: AU Base 6.0.0 and AU Core 2.0.0 added to a seed that already
        holds newer versions and AU PS 1.0.0, which declares AU Core 2.0.0."""
        full = c.load_file()
        with tree() as root:
            s.generate(retire(full, "hl7.fhir.au.base#6.0.0", "hl7.fhir.au.core#2.0.0"), root, no_network)
            before = seed(root)
            texts = {rel: (root / rel).read_text() for rel in (s.VALUES, s.MAPPED_OUT)}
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
            # A mid-seed insertion still only adds registrations and mapped files, after the others.
            for rel, old in texts.items():
                self.assertTrue(only_added(old, (root / rel).read_text()), rel)
            added = ["package-au-base-6.0.0.json", "package-aucore-2.0.0.json"]
            self.assertEqual(registered(root)[-2:], added)
            self.assertEqual(mounted(root)[-4:-2], added)

    def test_a_new_dependency_listed_later_is_seeded_first(self):
        data = c.load_file()
        data["packages"]["hl7.fhir.uv.example"] = EXAMPLE
        data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]})
        data["entries"].append({"package": "hl7.fhir.uv.example", "version": "1.0.0", "targets": ["smile"]})
        extra = {"hl7.fhir.au.core#3.0.0": {**DEPS["hl7.fhir.au.core#3.0.0-preview1"], "hl7.fhir.uv.example": "1.0.0"},
                 "hl7.fhir.uv.example#1.0.0": {"hl7.fhir.r4.core": "4.0.1"}}
        with tree() as root:
            s.generate(data, root, deps(extra))
            self.assertEqual(seed(root)[-2:], ["package-example-1.0.0.json", "package-aucore-3.0.0.json"])

    def test_an_entry_declared_through_an_override_goes_before_its_dependent(self):
        # AU Core 3.0.0-preview1 declares example 0.9.0, served by the new example 1.0.0.
        data = c.load_file()
        data["packages"]["hl7.fhir.uv.example"] = EXAMPLE
        data["entries"].append({"package": "hl7.fhir.uv.example", "version": "1.0.0", "targets": ["smile"]})
        data["dependency_overrides"].append({
            "package": "hl7.fhir.uv.example", "version": "0.9.0", "served_by": "hl7.fhir.uv.example#1.0.0",
            "for": ["hl7.fhir.au.core#3.0.0-preview1"], "reason": "test", "record": "igs.yaml"})
        extra = {"hl7.fhir.uv.example#1.0.0": {"hl7.fhir.r4.core": "4.0.1"},
                 "hl7.fhir.au.core#3.0.0-preview1": {**DEPS["hl7.fhir.au.core#3.0.0-preview1"],
                                                     "hl7.fhir.uv.example": "0.9.0"}}
        smile = set(s.wanted(data))
        dependent = "hl7.fhir.au.core#3.0.0-preview1"
        self.assertEqual(s.resolve(data, smile, dependent, "hl7.fhir.uv.example", "0.9.0"), "hl7.fhir.uv.example#1.0.0")
        self.assertEqual(s.resolve(data, smile, "hl7.fhir.au.ps#1.0.0", "hl7.terminology.r4", "7.2.0"),
                         "hl7.terminology.r4#7.5.0")
        self.assertIsNone(s.resolve(data, smile, dependent, "hl7.fhir.r4.core", "4.0.1"))
        with tree() as root:
            before = seed(root)
            s.generate(data, root, deps(extra))
            at = before.index("package-aucore-3.0.0-preview1.json")
            self.assertEqual(seed(root), before[:at] + ["package-example-1.0.0.json"] + before[at:])

    def test_a_dependency_served_through_an_override_must_come_first(self):
        # Example 1.0.0 declares IPS 2.0.0, served by IPS 2.0.1 late in the seed, and
        # AU Core 3.0.0-ballot1, earlier, declares example: no place satisfies both.
        data = c.load_file()
        data["packages"]["hl7.fhir.uv.example"] = EXAMPLE
        data["entries"].append({"package": "hl7.fhir.uv.example", "version": "1.0.0", "targets": ["smile"]})
        data["dependency_overrides"].append({
            "package": "hl7.fhir.uv.ips", "version": "2.0.0", "served_by": "hl7.fhir.uv.ips#2.0.1",
            "for": ["hl7.fhir.uv.example#1.0.0"], "reason": "test", "record": "igs.yaml"})
        extra = {"hl7.fhir.uv.example#1.0.0": {"hl7.fhir.uv.ips": "2.0.0"},
                 "hl7.fhir.au.core#3.0.0-ballot1": {**DEPS["hl7.fhir.au.core#3.0.0-ballot1"],
                                                    "hl7.fhir.uv.example": "1.0.0"}}
        with tree() as root, self.assertRaisesRegex(
                s.SeedError, r"example#1\.0\.0 cannot be placed in the seed: it must follow hl7\.fhir\.uv\.ips#2\.0\.1"):
            s.generate(data, root, deps(extra))

    def test_new_entries_that_declare_each_other_are_refused(self):
        data = c.load_file()
        data["packages"]["hl7.fhir.uv.a"] = {"title": "A", "smile_file_stem": "a"}
        data["packages"]["hl7.fhir.uv.b"] = {"title": "B", "smile_file_stem": "b"}
        data["entries"] += [{"package": f"hl7.fhir.uv.{x}", "version": "1.0.0", "targets": ["smile"]} for x in "ab"]
        extra = {"hl7.fhir.uv.a#1.0.0": {"hl7.fhir.uv.b": "1.0.0"}, "hl7.fhir.uv.b#1.0.0": {"hl7.fhir.uv.a": "1.0.0"}}
        with tree() as root, self.assertRaisesRegex(s.SeedError, "cycle: hl7.fhir.uv.a#1.0.0, hl7.fhir.uv.b#1.0.0"):
            s.generate(data, root, deps(extra))

    def test_versions_seeded_out_of_order_are_refused_offline(self):
        with tree() as root:
            names = seed(root)
            i, j = names.index("package-au-base-6.0.0.json"), names.index("package-au-base-6.1.1-draft.json")
            names[i], names[j] = names[j], names[i]
            set_seed(root, names)
            with self.assertRaisesRegex(s.SeedError, r"hl7\.fhir\.au\.base#6\.0\.0 is seeded after "
                                                     r"hl7\.fhir\.au\.base#6\.1\.1-draft, a newer version"):
                s.check(c.load_file(), root)

    def test_an_override_serves_only_the_dependents_its_for_names(self):
        # As ig_catalogue.dependency_problems: an override reviewed for other
        # dependents does not serve this one, so it adds no ordering either.
        data = c.load_file()
        smile = set(s.wanted(data))
        self.assertEqual(s.resolve(data, smile, "hl7.fhir.au.base#6.0.0", "hl7.terminology.r4", "7.0.1"),
                         "hl7.terminology.r4#7.5.0")
        self.assertIsNone(s.resolve(data, smile, "hl7.fhir.au.base#7.0.0-preview1", "hl7.terminology.r4", "7.0.1"))
        data["packages"]["hl7.fhir.uv.example"] = EXAMPLE
        data["entries"].append({"package": "hl7.fhir.uv.example", "version": "1.0.0", "targets": ["smile"]})
        data["dependency_overrides"].append({
            "package": "hl7.fhir.uv.example", "version": "0.9.0", "served_by": "hl7.fhir.uv.example#1.0.0",
            "for": ["hl7.fhir.au.ps#1.0.0"], "reason": "test", "record": "igs.yaml"})
        # AU Base 6.0.0 declares example 0.9.0, but the override is not for it: the
        # new entry goes at the end, not before AU Base 6.0.0.
        extra = {"hl7.fhir.uv.example#1.0.0": {"hl7.fhir.r4.core": "4.0.1"},
                 "hl7.fhir.au.base#6.0.0": {**DEPS["hl7.fhir.au.base#6.0.0"], "hl7.fhir.uv.example": "0.9.0"}}
        with tree() as root:
            before = seed(root)
            s.generate(data, root, deps(extra))
            self.assertEqual(seed(root), before + ["package-example-1.0.0.json"])

    def test_au_prereleases_install_in_publication_order(self):
        # HL7 AU publishes draft, then ballot, then preview: a ballot listed after
        # the seeded draft is newer, passes the catalogue and installs after it.
        data = c.load_file()
        at = data["entries"].index(entry(data, "hl7.fhir.au.ps#1.1.0-draft"))
        data["entries"].insert(at + 1, {"package": "hl7.fhir.au.ps", "version": "1.1.0-ballot1",
                                        "targets": ["smile", "tx-dev"]})
        self.assertEqual(c.version_order_problems(data["entries"]), [])
        extra = {"hl7.fhir.au.ps#1.1.0-ballot1": DEPS["hl7.fhir.au.ps#1.1.0-draft"]}
        with tree() as root:
            before = seed(root)
            s.generate(data, root, deps(extra))
            self.assertEqual(seed(root), before + ["package-au-patient-summary-1.1.0-ballot1.json"])
            self.assertEqual(s.check(data, root), [])

    def test_placement_honours_order_exceptions(self):
        # AU PS 0.9.0 is older than AU PS 1.0.0, so it goes before it, but it
        # declares IPS 2.0.1, which comes after AU PS 1.0.0 (the recorded exception).
        data = c.load_file()
        at = data["entries"].index(entry(data, "hl7.fhir.au.ps#1.0.0"))
        data["entries"].insert(at, {"package": "hl7.fhir.au.ps", "version": "0.9.0", "targets": ["smile"]})
        extra = {"hl7.fhir.au.ps#0.9.0": DEPS["hl7.fhir.au.ps#1.0.0"]}
        with tree() as root:
            with self.assertRaisesRegex(s.SeedError, r"au\.ps#0\.9\.0 cannot be placed in the seed: it must follow "
                                                     r"[^;]*hl7\.fhir\.uv\.ips#2\.0\.1 and precede hl7\.fhir\.au\.ps#1\.0\.0.*ORDER_EXCEPTIONS"):
                s.generate(data, root, deps(extra))
            with mock.patch.dict(s.ORDER_EXCEPTIONS, {("hl7.fhir.au.ps#0.9.0", "hl7.fhir.uv.ips#2.0.1"): "test"}):
                before = seed(root)
                s.generate(data, root, deps(extra))
                i = before.index("package-au-patient-summary-1.0.0.json")
                self.assertEqual(seed(root), before[:i] + ["package-au-patient-summary-0.9.0.json"] + before[i:])
                self.assertEqual(s.check_deps(data, deps(extra), root), [])

    def test_an_impossible_place_is_refused(self):
        data = c.load_file()
        data["entries"].insert(8, {"package": "hl7.fhir.au.base", "version": "5.0.0", "targets": ["smile"]})
        # Older than every seeded AU Base, so it must precede 6.0.0, but it declares
        # AU Core 3.0.0-preview1, late in the seed.
        extra = {"hl7.fhir.au.base#5.0.0": {"hl7.fhir.au.core": "3.0.0-preview1"}}
        with tree() as root, self.assertRaisesRegex(s.SeedError, "cannot be placed"):
            s.generate(data, root, deps(extra))


class DependencyOrderTests(unittest.TestCase):
    def test_todays_seed_follows_its_dependencies_but_for_the_recorded_exception(self):
        self.assertEqual(s.check_deps(c.load_file(), deps()), [])

    def test_the_exception_is_needed(self):
        with mock.patch.dict(s.ORDER_EXCEPTIONS, clear=True):
            self.assertEqual(s.check_deps(c.load_file(), deps()), [
                "hl7.fhir.au.ps#1.0.0 is seeded before hl7.fhir.uv.ips#2.0.1, which it declares; a package "
                "installs after its dependencies (reorder the seed by hand, which rolls aucore)"])

    def test_an_exception_the_seed_no_longer_needs_fails(self):
        with mock.patch.dict(s.ORDER_EXCEPTIONS, {("hl7.fhir.au.core#2.0.0", "hl7.fhir.uv.ipa#1.1.0"): "test"}):
            found = s.check_deps(c.load_file(), deps())
        self.assertEqual(len(found), 1)
        self.assertIn("lists hl7.fhir.au.core#2.0.0 before hl7.fhir.uv.ipa#1.1.0, which the seed no longer has",
                      found[0])

    def test_a_hand_added_entry_before_its_dependency_fails_the_network_check(self):
        data = c.load_file()
        data["packages"]["hl7.fhir.uv.example"] = EXAMPLE
        data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]})
        data["entries"].append({"package": "hl7.fhir.uv.example", "version": "1.0.0", "targets": ["smile"]})
        extra = {"hl7.fhir.au.core#3.0.0": {**DEPS["hl7.fhir.au.core#3.0.0-preview1"], "hl7.fhir.uv.example": "1.0.0"},
                 "hl7.fhir.uv.example#1.0.0": {"hl7.fhir.r4.core": "4.0.1"}}
        with tree() as root:
            s.generate(data, root, deps(extra))
            names = seed(root)
            set_seed(root, names[:-2] + names[-1:] + names[-2:-1])
            # Offline the seed is the committed one: only the network check can see the order.
            self.assertEqual(s.check(data, root), [])
            self.assertIn("hl7.fhir.au.core#3.0.0 is seeded before hl7.fhir.uv.example#1.0.0, which it declares; "
                          "a package installs after its dependencies (reorder the seed by hand, which rolls aucore)",
                          s.check_deps(data, deps(extra), root))

    def test_a_hand_reorder_across_packages_fails_the_network_check(self):
        with tree() as root:
            names = seed(root)
            names.remove("package-ipa-1.1.0.json")
            names.insert(names.index("package-aucore-2.0.0.json") + 1, "package-ipa-1.1.0.json")
            set_seed(root, names)
            self.assertEqual(s.check(c.load_file(), root), [])
            found = s.check_deps(c.load_file(), deps(), root)
            self.assertTrue(any(p.startswith("hl7.fhir.au.core#2.0.0 is seeded before hl7.fhir.uv.ipa#1.1.0")
                                for p in found), found)


class CountingStream(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.consumed = 0

    def read(self, n=-1):
        out = super().read(n)
        self.consumed += len(out)
        return out


class PackageReaderTests(unittest.TestCase):
    def reader(self, data: dict, packages: dict[str, bytes] | None = None):
        opened, logs = [], []

        def opener(url: str):
            opened.append(url)
            if packages is not None and url not in packages:
                raise OSError("unreachable")
            return io.BytesIO(packages[url] if packages else package_tgz({"hl7.fhir.r4.core": "4.0.1"}))
        return s.PackageReader(data, opener, logs.append), opened, logs

    def test_reading_stops_at_package_json(self):
        stream = CountingStream(package_tgz({"hl7.fhir.r4.core": "4.0.1"}, tail=os.urandom(2_000_000)))
        self.assertEqual(s.read_declared(stream), {"hl7.fhir.r4.core": "4.0.1"})
        self.assertLess(stream.consumed, 200_000)

    def test_a_package_without_package_json_is_refused(self):
        with self.assertRaisesRegex(c.CatalogueError, "no package/package.json"):
            s.read_declared(io.BytesIO(tgz([("package/other.json", b"{}")])))

    def test_each_entry_is_read_from_where_smile_gets_it(self):
        data = c.load_file()
        data["entries"].append({"package": "hl7.fhir.au.ps", "version": "1.2.0-draft", "targets": ["smile"],
                                "source": "https://example.org/ps/package.tgz"})
        reader, opened, logs = self.reader(data)
        for r in ("hl7.fhir.au.core#3.0.0-preview1", "hl7.fhir.uv.ips#2.0.1", "hl7.fhir.au.ps#1.2.0-draft",
                  "hl7.fhir.au.core#3.0.0-preview1"):
            self.assertEqual(reader(r), {"hl7.fhir.r4.core": "4.0.1"})
        self.assertEqual(opened, ["https://packages.fhir.org/hl7.fhir.au.core/3.0.0-preview1",
                                  "https://hl7.org/fhir/uv/ips/2.0.1/package.tgz",
                                  "https://example.org/ps/package.tgz"])

    def test_a_file_package_url_is_read_from_the_registry_and_says_so(self):
        reader, opened, logs = self.reader(as_in_158(c.load_file()))
        reader("hl7.fhir.au.ps#1.1.0-draft")
        self.assertEqual(opened, ["https://packages.fhir.org/hl7.fhir.au.ps/1.1.0-draft"])
        self.assertTrue(any(line.startswith("note: hl7.fhir.au.ps#1.1.0-draft is seeded from file:/home/smile/")
                            for line in logs), logs)

    def test_an_unreachable_package_stops_an_addition_and_writes_nothing(self):
        data = c.load_file()
        data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]})
        reader, _, _ = self.reader(data, packages={})
        with tree() as root:
            # Placing it reads every smile entry, so the first one read is the one reported.
            with self.assertRaisesRegex(s.SeedError, r"^hl7\.fhir\.au\.base#6\.0\.0: could not read package\.json "
                                                     r"from https://packages\.fhir\.org/hl7\.fhir\.au\.base/6\.0\.0 "
                                                     r"\(unreachable\)$"):
                s.generate(data, root, reader)
            self.assertEqual(tree_diff(c.REPO_ROOT, root), "")


class NotPublishedYetTests(unittest.TestCase):
    """#157 again: AU PS 1.1.0-draft is seeded from a file: URL, planned, and
    packages.fhir.org does not have it yet (as it was before it was vendored)."""
    PS = "https://packages.fhir.org/hl7.fhir.au.ps/1.1.0-draft"
    LISTING = "https://packages.fhir.org/hl7.fhir.au.ps"

    def reader(self, data: dict, listed: list[str] | None, missing: tuple[str, ...] = (PS,)):
        """Every package readable from the DEPS table but missing; the AU PS
        registry listing has listed versions (None: unreachable)."""
        logs: list[str] = []
        urls = {s.dependency_url(e, lambda _: None): c.entry_ref(e) for e in c.smile_entries(data)}

        def opener(url: str):
            if url == self.LISTING:
                if listed is None:
                    raise OSError("registry unreachable")
                return io.BytesIO(json.dumps({"versions": {v: {} for v in listed}}).encode())
            if url in missing or url not in urls:
                raise OSError("HTTP Error 404: Not Found")
            return io.BytesIO(package_tgz(DEPS.get(urls[url], {})))
        return s.PackageReader(data, opener, logs.append), logs

    def test_a_planned_entry_not_on_the_registry_yet_is_skipped_with_a_note(self):
        data = as_in_158(c.load_file())
        reader, logs = self.reader(data, listed=["1.0.0"])
        self.assertEqual(s.check_deps(data, reader), [])
        self.assertEqual(reader.skipped, ["hl7.fhir.au.ps#1.1.0-draft"])
        self.assertIn("note: hl7.fhir.au.ps#1.1.0-draft is planned and not on packages.fhir.org yet; its declared "
                      "dependencies are not checked, and not used to place entries, until it is", logs)

    def test_a_file_url_entry_not_on_the_registry_yet_is_skipped(self):
        data = as_in_158(c.load_file())
        del entry(data, "hl7.fhir.au.ps#1.1.0-draft")["planned"]
        reader, logs = self.reader(data, listed=["1.0.0"])
        self.assertEqual(s.check_deps(data, reader), [])
        self.assertTrue(any("is seeded from a file: URL and not on packages.fhir.org yet" in x for x in logs), logs)

    def test_it_does_not_block_adding_an_entry(self):
        data = as_in_158(c.load_file())
        data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]})
        reader, _ = self.reader(data, listed=["1.0.0"])
        with tree() as root:
            before = seed(root)
            s.generate(data, root, lambda r: DEPS["hl7.fhir.au.core#3.0.0-preview1"]
                       if r == "hl7.fhir.au.core#3.0.0" else reader(r))
            self.assertEqual(seed(root), before + ["package-aucore-3.0.0.json"])

    def test_a_version_the_registry_lists_still_fails(self):
        data = as_in_158(c.load_file())
        reader, _ = self.reader(data, listed=["1.0.0", "1.1.0-draft"])
        with self.assertRaisesRegex(s.SeedError, r"^hl7\.fhir\.au\.ps#1\.1\.0-draft: could not read package\.json "
                                                 r"from https://packages\.fhir\.org/hl7\.fhir\.au\.ps/1\.1\.0-draft"):
            s.check_deps(data, reader)

    def test_an_unreachable_registry_still_fails(self):
        data = as_in_158(c.load_file())
        reader, _ = self.reader(data, listed=None)
        with self.assertRaisesRegex(s.SeedError, r"hl7\.fhir\.au\.ps#1\.1\.0-draft: could not read"):
            s.check_deps(data, reader)

    def test_a_published_entry_neither_planned_nor_from_a_file_url_still_fails(self):
        data = as_in_158(c.load_file())
        reader, _ = self.reader(data, listed=["1.0.0"], missing=("https://packages.fhir.org/hl7.fhir.au.ps/1.0.0",))
        with self.assertRaisesRegex(s.SeedError, r"hl7\.fhir\.au\.ps#1\.0\.0: could not read"):
            s.check_deps(data, reader)

    def test_an_exception_whose_dependent_is_skipped_is_not_reported_stale(self):
        data = as_in_158(c.load_file())
        with mock.patch.dict(s.ORDER_EXCEPTIONS, {("hl7.fhir.au.ps#1.1.0-draft", "hl7.fhir.uv.ips#2.0.1"): "test"}):
            reader, _ = self.reader(data, listed=["1.0.0"])
            self.assertEqual(s.check_deps(data, reader), [])


BRANCH = "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/connectathon/package.tgz"
CI = "hl7.fhir.au.core#3.0.0-ci-build"
CI_FILE = "hl7.fhir.au.core-3.0.0-ci-build.tgz"


def with_branch_build(data: dict) -> dict:
    """data with an AU Core branch build vendored for smile (ADR 0005, third amendment)."""
    data["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0-ci-build", "source": BRANCH,
                            "sha256": "a" * 64, "vendored_file": f"ig-packages/{CI_FILE}", "targets": ["smile"]})
    return data


def aucore_sources(root: Path) -> list[dict]:
    doc = yaml.safe_load((root / s.MULTINODE).read_text(encoding="utf-8"))
    return doc["cdrNodes"]["aucore"]["copyFiles"]["customerlib"]["sources"]


def tf_objects(root: Path) -> dict[str, tuple[str, str]]:
    """resource name: (key, source) of each aws_s3_object in ig-packages.tf."""
    text = (root / s.TF_FILE).read_text(encoding="utf-8")
    return {m[1]: (m[2], m[3]) for m in re.finditer(
        r'resource "aws_s3_object" "([a-z0-9_]+)" \{\n  bucket = local\.customerlib_bucket\n  key    = "([^"]+)"\n'
        r'  source = "([^"]+)"\n', text)}


class VendoredWiringTests(unittest.TestCase):
    """A vendored smile entry reaches Smile through the customerlib bucket:
    smile/terraform/ig-packages.tf uploads it, aucore's copyFiles fetches it,
    and the seed installs it with a file: packageUrl, all rendered here."""

    def test_the_vendored_au_ps_draft_is_wired_as_158_left_it(self):
        data = c.load_file()
        e = entry(data, PS_DRAFT)
        self.assertEqual(json.loads(s.package_json(e))["packageUrl"], PS_FILE_URL)
        paths = [x["path"] for x in aucore_sources(c.REPO_ROOT)]
        self.assertIn("/smile/hl7.fhir.au.ps-1.1.0-draft.tgz", paths)
        self.assertEqual(tf_objects(c.REPO_ROOT), {"ig_package_hl7_fhir_au_ps_1_1_0_draft": (
            "smile/hl7.fhir.au.ps-1.1.0-draft.tgz", "../../ig-packages/hl7.fhir.au.ps-1.1.0-draft.tgz")})

    def test_a_new_vendored_entry_gets_its_copy_source_and_terraform_object(self):
        data = with_branch_build(c.load_file())
        extra = {CI: DEPS["hl7.fhir.au.core#3.0.0-preview1"]}
        with tree() as root:
            before = aucore_sources(root)
            multinode = (root / s.MULTINODE).read_text(encoding="utf-8")
            changes = s.generate(data, root, deps(extra))
            self.assertIn(f"aucore copyFiles fetches /smile/{CI_FILE} into customerlib", changes)
            self.assertIn(f"rendered {s.TF_FILE}", changes)
            after = aucore_sources(root)
            self.assertEqual(after[:-1], before)
            self.assertEqual(after[-1], {"type": "s3", "bucket": before[0]["bucket"], "path": f"/smile/{CI_FILE}"})
            # Beyond the seed line, which gains the new spec, only the source's lines are added.
            self.assertTrue(only_added(s.render_multinode(multinode, seed(root)),
                                       (root / s.MULTINODE).read_text(encoding="utf-8")))
            self.assertEqual(tf_objects(root)["ig_package_hl7_fhir_au_core_3_0_0_ci_build"],
                             (f"smile/{CI_FILE}", f"../../ig-packages/{CI_FILE}"))
            spec = json.loads((root / s.PACKAGES / "package-aucore-3.0.0-ci-build.json").read_text())
            self.assertEqual(spec["packageUrl"], f"file:/home/smile/smilecdr/customerlib/{CI_FILE}")
            self.assertEqual(s.check(data, root), [])
            self.assertEqual(s.generate(data, root, no_network), [])

    def test_retiring_a_vendored_entry_drops_its_source_and_object(self):
        data = c.load_file()
        entry(data, PS_DRAFT)["retired"] = {"reason": "test", "record": "igs.yaml"}
        with tree() as root:
            changes = s.generate(data, root, no_network)
            self.assertIn("aucore copyFiles no longer fetches /smile/hl7.fhir.au.ps-1.1.0-draft.tgz", changes)
            self.assertNotIn("/smile/hl7.fhir.au.ps-1.1.0-draft.tgz", [x["path"] for x in aucore_sources(root)])
            self.assertEqual(tf_objects(root), {})
            self.assertEqual([x["path"] for x in aucore_sources(root)], ["/smile/hapi-aups-generator-1.1.0.jar"])

    def test_the_check_fails_when_the_wiring_disagrees_with_igs_yaml(self):
        data = c.load_file()
        with tree() as root:
            path = root / s.MULTINODE
            text = path.read_text(encoding="utf-8")
            dropped = text.replace("        - type: s3\n          bucket: examplebucket-fhir-aws\n"
                                   "          path: /smile/hl7.fhir.au.ps-1.1.0-draft.tgz\n", "")
            self.assertNotEqual(dropped, text)
            path.write_text(dropped, encoding="utf-8")
            found = "".join(s.check(data, root))
            self.assertIn("+          path: /smile/hl7.fhir.au.ps-1.1.0-draft.tgz", found)
            path.write_text(text, encoding="utf-8")
            tf = root / s.TF_FILE
            tf.write_text(tf.read_text(encoding="utf-8").replace("1.1.0-draft.tgz\"", "1.1.0-drafty.tgz\""),
                          encoding="utf-8")
            self.assertIn(f"b/{s.TF_FILE}", "".join(s.check(data, root)))
            tf.unlink()
            self.assertIn(f"b/{s.TF_FILE}", "".join(s.check(data, root)))
        # A vendored entry the seed lacks is refused offline, like any other.
        with self.assertRaisesRegex(s.SeedError, "aucore does not seed hl7.fhir.au.core#3.0.0-ci-build"):
            s.check(with_branch_build(c.load_file()))

    def test_copy_sources_in_two_buckets_are_refused(self):
        text = (c.REPO_ROOT / s.MULTINODE).read_text(encoding="utf-8")
        two = text.replace("          bucket: examplebucket-fhir-aws\n          path: /smile/hl7.fhir.au.ps",
                           "          bucket: elsewhere\n          path: /smile/hl7.fhir.au.ps")
        self.assertNotEqual(two, text)
        with self.assertRaisesRegex(s.SeedError, "name 2 buckets"):
            s.CopySources(two)

    def test_a_vendored_entry_needs_a_copy_files_block_to_join(self):
        text = "cdrNodes:\n  aucore:\n    name: aucore\n"
        self.assertEqual(s.CopySources(text).render([]), text)
        with self.assertRaisesRegex(s.SeedError, "no copyFiles.customerlib.sources"):
            s.CopySources(text).render([CI_FILE])

    def test_a_vendored_entry_is_read_from_its_committed_file(self):
        data = c.load_file()
        opened = []
        reader = s.PackageReader(data, lambda url: opened.append(url), lambda _: None)
        self.assertEqual(reader(PS_DRAFT), DEPS[PS_DRAFT])
        self.assertEqual(opened, [], "no download for a vendored entry")


class WriteTests(unittest.TestCase):
    def test_a_rewritten_file_keeps_its_mode_and_a_new_one_gets_the_usual_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "old.txt").write_text("a\n")
            os.chmod(root / "old.txt", 0o640)
            s.write(root, {Path("old.txt"): "b\n", Path("new.txt"): "c\n"})
            self.assertEqual((root / "old.txt").read_text(), "b\n")
            self.assertEqual((root / "old.txt").stat().st_mode & 0o777, 0o640)
            self.assertEqual((root / "new.txt").stat().st_mode & 0o777, s.new_file_mode())
            self.assertEqual(s.new_file_mode() & 0o044, 0o644 & 0o044 & ~os.umask(os.umask(0)))


class RemovalTests(unittest.TestCase):
    def test_a_retired_entry_is_not_seeded_and_its_file_goes(self):
        data = retire(c.load_file(), "hl7.fhir.au.ps#1.0.0")
        with tree() as root:
            before = seed(root)
            changes = s.generate(data, root, no_network)
            name = "package-au-patient-summary-1.0.0.json"
            self.assertIn(f"aucore no longer seeds {name} (hl7.fhir.au.ps#1.0.0 is retired)", changes)
            self.assertEqual(seed(root), [n for n in before if n != name])
            self.assertFalse((root / s.PACKAGES / name).exists())
            self.assertNotIn(name, registered(root))
            self.assertNotIn(name, mounted(root))

    def test_a_deleted_entry_is_an_error_not_a_removal(self):
        data = c.load_file()
        data["entries"].remove(entry(data, "hl7.fhir.au.ps#1.0.0"))
        with tree() as root, self.assertRaisesRegex(
                s.SeedError, "aucore seeds package-au-patient-summary-1.0.0.json, which no igs.yaml entry renders"):
            s.generate(data, root, no_network)

    def test_dropping_the_smile_target_is_an_error_not_a_removal(self):
        data = c.load_file()
        entry(data, "hl7.fhir.au.ps#1.0.0")["targets"].remove("smile")
        with tree() as root, self.assertRaisesRegex(
                s.SeedError, r"but hl7\.fhir\.au\.ps#1\.0\.0 no longer targets smile; an entry leaves aucore only "
                             "when it is retired"):
            s.generate(data, root, no_network)

    def test_a_mounted_file_no_entry_renders_is_an_error(self):
        with tree() as root:
            (root / s.PACKAGES / "package-stray-1.0.0.json").write_text("{}\n")
            values = root / s.VALUES
            values.write_text(values.read_text().replace(
                "mappedFiles:\n", f"mappedFiles:\n  package-stray-1.0.0.json:\n    path: {s.SEEDING}\n", 1))
            with self.assertRaisesRegex(s.SeedError, f"{re.escape(str(s.VALUES))} mounts package-stray-1.0.0.json, "
                                                     "which no igs.yaml entry renders"):
                s.generate(c.load_file(), root, no_network)

    def test_a_newer_version_never_replaces_an_older_one(self):
        data = c.load_file()
        data["entries"].insert(12, {"package": "hl7.fhir.au.base", "version": "7.0.0", "targets": ["smile"]})
        with tree() as root:
            before = seed(root)
            s.generate(data, root, deps({"hl7.fhir.au.base#7.0.0": DEPS["hl7.fhir.au.base#7.0.0-preview1"]}))
            self.assertEqual(seed(root), before + ["package-au-base-7.0.0.json"])
            for name in before:
                self.assertTrue((root / s.PACKAGES / name).exists(), name)

    def test_retiring_an_entry_another_node_still_names_keeps_its_file_mounted(self):
        # The disabled hl7au node seeds AU Base 6.1.1-draft and AU Core 2.1.0-draft.
        # Retiring it in igs.yaml (retired, and out of the overrides' `for`) is the
        # whole change: no hand edit of the other node.
        name, r = "package-au-base-6.1.1-draft.json", "hl7.fhir.au.base#6.1.1-draft"
        data = retire(c.load_file(), r)
        for o in data["dependency_overrides"]:
            o["for"] = [x for x in o["for"] if x != r]
        self.assertEqual(c.schema_problems(data) + c.rule_problems(data, seeded=[]), [])
        with tree() as root:
            before = seed(root)
            files = {rel: (root / rel).read_text() for rel in (s.VALUES, s.MAPPED_OUT, s.PACKAGES / name)}
            changes = s.generate(data, root, no_network)
            self.assertEqual(changes, [
                f"aucore no longer seeds {name} (hl7.fhir.au.base#6.1.1-draft is retired; it stays mounted, "
                "since another node's seed names it)"])
            self.assertEqual(seed(root), [n for n in before if n != name])
            self.assertIn(f"classpath:/config_seeding/{name}", (root / s.MULTINODE).read_text())
            for rel, text in files.items():
                self.assertEqual((root / rel).read_text(), text, rel)
            self.assertEqual(s.check(data, root), [])
            self.assertEqual(s.mapped.unmounted_seed_files(root), [])
            self.assertEqual(c.seed_problems(data, c.seeded_packages(root / s.MULTINODE, root / s.PACKAGES)), [])
            self.assertEqual(s.generate(data, root, no_network), [])

    def test_retiring_an_entry_also_listed_as_unseeded_works(self):
        name = "package-aucore-2.1.0-draft.json"
        data = retire(c.load_file(), "hl7.fhir.au.core#2.1.0-draft")
        data["smile_unseeded_files"].append({"file": name, "reason": "test"})
        with tree() as root:
            s.generate(data, root, no_network)
            self.assertNotIn(name, seed(root))
            self.assertIn(name, registered(root))
            self.assertEqual(s.check(data, root), [])

    def test_a_retired_file_no_other_node_names_goes(self):
        # Once the other node stops naming it, the next run drops the file.
        name = "package-au-base-6.1.1-draft.json"
        data = retire(c.load_file(), "hl7.fhir.au.base#6.1.1-draft")
        with tree() as root:
            s.generate(data, root, no_network)
            path = root / s.MULTINODE
            path.write_text(path.read_text().replace(f"classpath:/config_seeding/{name} ", ""))
            s.generate(data, root, no_network)
            self.assertFalse((root / s.PACKAGES / name).exists())
            self.assertNotIn(name, registered(root))
            self.assertEqual(s.check(data, root), [])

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

    def test_an_unmounted_unseeded_package_file_is_removed(self):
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


S = s.SEEDING


class ValuesTests(unittest.TestCase):
    TEXT = ("a: 1\nmappedFiles:\n  # logback.xml:\n  #   path: /x\n"
            f"  package-b-1.json:\n    path: {S}\n  other.js:\n    path: /y\n"
            f"  package-a-1.json:\n    path: {S}\n\n# next\nb: 2\n")

    def test_order_and_other_lines_are_kept_and_new_names_follow_the_last_registration(self):
        out = s.render_values(self.TEXT, ["package-a-1.json", "package-c-1.json", "package-b-1.json"])
        self.assertEqual(out, (
            "a: 1\nmappedFiles:\n  # logback.xml:\n  #   path: /x\n"
            f"  package-b-1.json:\n    path: {S}\n  other.js:\n    path: /y\n"
            f"  package-a-1.json:\n    path: {S}\n  package-c-1.json:\n    path: {S}\n\n# next\nb: 2\n"))

    def test_a_dropped_name_goes_and_the_rest_is_untouched(self):
        out = s.render_values(self.TEXT, ["package-a-1.json"])
        self.assertEqual(out, self.TEXT.replace(f"  package-b-1.json:\n    path: {S}\n", ""))

    def test_a_comment_at_column_0_inside_the_block_is_kept_and_does_not_end_it(self):
        text = (f"mappedFiles:\n  package-a-1.json:\n    path: {S}\n# a note\n  package-b-1.json:\n    path: {S}\n"
                "  # indented\n  other.js:\n    path: /y\n\nb: 2\n")
        self.assertEqual(s.render_values(text, ["package-a-1.json", "package-b-1.json"]), text)
        out = s.render_values(text, ["package-a-1.json", "package-b-1.json", "package-c-1.json"])
        self.assertEqual(out, text.replace(f"package-b-1.json:\n    path: {S}\n",
                                           f"package-b-1.json:\n    path: {S}\n  package-c-1.json:\n    path: {S}\n"))
        self.assertEqual(s.MappedBlock(out).registered(), ["package-a-1.json", "package-b-1.json", "package-c-1.json"])

    def test_a_block_with_no_registrations_gains_them_at_its_end(self):
        text = "mappedFiles:\n  other.js:\n    path: /y\nb: 2\n"
        self.assertEqual(s.render_values(text, ["package-a-1.json"]),
                         f"mappedFiles:\n  other.js:\n    path: /y\n  package-a-1.json:\n    path: {S}\nb: 2\n")

    def test_a_block_it_cannot_edit_line_by_line_is_refused(self):
        bad = {
            "a second field": f"mappedFiles:\n  package-a-1.json:\n    path: {S}\n    data: x\n",
            "a flow mapping": f"mappedFiles:\n  package-a-1.json: {{path: {S}}}\n",
            "a quoted key": f'mappedFiles:\n  "package-a-1.json":\n    path: {S}\n',
            "another path": "mappedFiles:\n  package-a-1.json:\n    path: /elsewhere\n",
            "no path line": "mappedFiles:\n  package-a-1.json:\n  other.js:\n    path: /y\n",
            "registered twice": f"mappedFiles:\n  package-a-1.json:\n    path: {S}\n  package-a-1.json:\n    path: {S}\n",
            "a tab": f"mappedFiles:\n\tpackage-a-1.json:\n    path: {S}\n",
            "two blocks": f"mappedFiles:\n  package-a-1.json:\n    path: {S}\nmappedFiles:\n",
            "no block": "a: 1\n",
        }
        for why, text in bad.items():
            with self.subTest(why), self.assertRaises(s.SeedError):
                s.render_values(text, ["package-a-1.json"])

    def test_the_committed_file_parses(self):
        block = s.MappedBlock((c.REPO_ROOT / s.VALUES).read_text())
        self.assertEqual(block.registered(), registered(c.REPO_ROOT))


class MappedFilesTests(unittest.TestCase):
    def test_a_package_mounted_outside_config_seeding_is_refused(self):
        with self.assertRaisesRegex(s.mapped.RenderError, "package-a-1.json .path /elsewhere. is not a package spec"):
            s.mapped.registered_packages("mappedFiles:\n  package-a-1.json:\n    path: /elsewhere\n")

    def test_merge_keys_load_and_may_be_overridden(self):
        doc = s.mapped.load_yaml("base: &b {path: /a, x: 1}\nf:\n  <<: *b\n  path: /b\n", "test")
        self.assertEqual(doc["f"], {"path": "/b", "x": 1})
        with self.assertRaisesRegex(s.mapped.RenderError, "given twice"):
            s.mapped.load_yaml("base: &b {x: 1}\nf:\n  <<: *b\n  y: 1\n  y: 2\n", "test")
        self.assertEqual(c.load("base: &b {x: 1}\nf:\n  <<: *b\n  x: 2\n")["f"], {"x": 2})

    def test_a_name_given_twice_is_refused(self):
        with self.assertRaisesRegex(s.mapped.RenderError, "given twice"):
            s.mapped.registered_packages(f"mappedFiles:\n  package-a-1.json:\n    path: {S}\n"
                                         f"# x\n  package-a-1.json:\n    path: {S}\n")

    def test_a_seeded_package_removed_by_hand_from_both_lists_is_found(self):
        with tree() as root:
            self.assertEqual(s.mapped.unmounted_seed_files(root), [])
            values = root / s.VALUES
            values.write_text(values.read_text().replace(f"  package-aucore-2.0.0.json:\n    path: {S}\n", ""))
            (root / s.MAPPED_OUT).write_text(s.mapped.render(root))
            self.assertEqual(s.mapped.unmounted_seed_files(root), ["package-aucore-2.0.0.json"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
