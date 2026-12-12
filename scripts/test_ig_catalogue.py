#!/usr/bin/env python3
"""Tests for scripts/ig_catalogue.py. Run: python scripts/test_ig_catalogue.py

No network: the dependency tests serve packages from memory."""

from __future__ import annotations

import copy
import gzip
import hashlib
import io
import json
import os
import sys
import tempfile
import tarfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402


def tgz(dependencies: dict[str, str], name: str = "x", version: str = "1.0.0", pad: int = 0) -> bytes:
    """A package .tgz, the same bytes each time (gzip mtime 0). pad: bytes of
    an extra member, to make a large package."""
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            body = json.dumps({"name": name, "version": version, "dependencies": dependencies}).encode()
            info = tarfile.TarInfo("package/package.json")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
            if pad:
                info = tarfile.TarInfo("package/other/padding.bin")
                info.size = pad
                tar.addfile(info, io.BytesIO(os.urandom(pad)))
    return raw.getvalue()


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


PIN = "0" * 64  # a well-formed sha256 for an entry whose bytes no check reads


def pinned(data: dict) -> dict:
    """data with a placeholder sha256 on every entry that needs one and lacks it,
    for checks that are not about the pin."""
    data = copy.deepcopy(data)
    for e in data["entries"]:
        if "planned" not in e:
            e.setdefault("sha256", PIN)
    return data


def problems(data: dict, seeded: list[dict] | None = None, files: dict | None = None) -> list[str]:
    """The static checks, against an empty aucore seed unless one is given, with
    a placeholder sha256 on every entry that lacks one."""
    return c.problems(pinned(data), seeded=[] if seeded is None else seeded, files=files)


def small() -> dict:
    """A catalogue with one IG on Smile that depends on one seeded package, each
    entry pinned to the bytes REGISTRY serves for it."""
    data = c.load("""
schema_version: 1
packages:
  hl7.fhir.au.core: {title: AU Core}
  hl7.terminology.r4: {title: HL7 Terminology}
provided_by_smile:
  - {package: hl7.fhir.r4.core, version: 4.0.1}
entries:
  - {package: hl7.terminology.r4, version: 7.5.0, targets: [smile]}
  - package: hl7.fhir.au.core
    version: 3.0.0-preview1
    targets: [smile, tx-dev, inferno-dev, inferno]
    unversioned_default: true
    planned: {expected: 2026-12-08, source: "https://example.org/x", confirmed: 2026-12-01}
dependency_overrides: []
""")
    for e in data["entries"]:
        e["sha256"] = sha(tgz(REGISTRY[e["package"]][e["version"]]))
    return data


class Registry:
    """packages.fhir.org from memory: {package: {version: dependencies}}."""

    def __init__(self, packages: dict[str, dict[str, dict[str, str]]]):
        self.packages = packages
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        path = url.removeprefix(c.REGISTRY + "/")
        if "/" not in path:
            return json.dumps({"versions": {v: {} for v in self.packages.get(path, {})}}).encode()
        package, version = path.split("/", 1)
        return tgz(self.packages[package][version])


REGISTRY = {
    "hl7.terminology.r4": {"7.5.0": {"hl7.fhir.r4.core": "4.0.1"}},
    "hl7.fhir.au.core": {"3.0.0-preview1": {"hl7.fhir.r4.core": "4.0.1", "hl7.terminology.r4": "7.5.0"}},
}


class CatalogueTests(unittest.TestCase):
    def test_the_catalogue_passes_and_igs_json_is_in_step(self):
        data = c.load_file()
        self.assertEqual(c.problems(data), [], "including agreement with aucore's seed in smile/module-config/")
        self.assertEqual(c.RENDERED.read_text(encoding="utf-8"), c.render_json(data))

    def test_dates_stay_text(self):
        data = small()
        self.assertEqual(data["entries"][1]["planned"]["expected"], "2026-12-08")

    def test_small_catalogue_passes(self):
        self.assertEqual(problems(small()), [])

    def test_non_registry_source_cannot_target_inferno(self):
        data = small()
        data["entries"][1]["source"] = "https://build.fhir.org/ig/hl7au/au-fhir-core/package.tgz"
        found = c.schema_problems(data)
        self.assertTrue(found, "the schema should refuse it")
        # The rule says why, for the case the schema is loosened.
        rules = c.rule_problems(data, seeded=[])
        self.assertTrue(any("runbook constraint 1" in p for p in rules), rules)

    def test_non_registry_source_may_target_smile_and_tx_dev(self):
        data = small()
        data["entries"][1]["source"] = "https://hl7.org.au/fhir/core/3.0.0-preview1/package.tgz"
        data["entries"][1]["targets"] = ["smile", "tx-dev"]
        self.assertEqual(problems(data), [])

    def test_not_in_feed_may_name_a_fed_target_of_the_entry(self):
        data = small()
        data["entries"][1]["not_in_feed"] = ["tx-dev"]
        self.assertEqual(problems(data), [])
        self.assertEqual(json.loads(c.render_json(data))["entries"][1]["not_in_feed"], ["tx-dev"])

    def test_not_in_feed_must_name_one_of_the_entry_targets(self):
        data = small()
        data["entries"][1]["targets"] = ["smile"]
        data["entries"][1]["not_in_feed"] = ["tx-dev"]
        self.assertIn("hl7.fhir.au.core#3.0.0-preview1: not_in_feed names tx-dev, which is not in the entry's "
                      "targets", problems(data))

    def test_not_in_feed_names_only_targets_fed_from_a_feed(self):
        data = small()
        data["entries"][1]["not_in_feed"] = ["smile", "inferno"]
        found = problems(data)
        for target in ("smile", "inferno"):
            self.assertIn(f"hl7.fhir.au.core#3.0.0-preview1: not_in_feed names {target}, which does not pull "
                          "from a feed; only tx-dev may be listed", found)

    def test_not_in_feed_is_a_non_empty_list_of_known_targets(self):
        for value in ([], ["tx-dev", "tx-dev"], ["tx-hl7"], "tx-dev"):
            data = small()
            data["entries"][1]["not_in_feed"] = value
            self.assertTrue(c.schema_problems(data), value)

    def test_the_catalogue_marks_the_tx_dev_versions_no_feed_holds(self):
        """The 29 versions the decommissioned tx-dev feeder loaded that neither
        hl7au-dev nor hl7au-fragments holds (aehrc/fhir-ig-feeder run
        48948249160, 12 Dec 2026)."""
        marked = {c.entry_ref(e) for e in c.load_file()["entries"] if "tx-dev" in e.get("not_in_feed", [])}
        self.assertEqual(len(marked), 29)
        self.assertIn("hl7.fhir.au.core#0.3.0-ballot", marked)
        self.assertNotIn("hl7.fhir.au.ereq#1.0.0", marked)

    def test_duplicate_entry(self):
        data = small()
        data["entries"].append(copy.deepcopy(data["entries"][0]))
        self.assertIn("hl7.terminology.r4#7.5.0: listed twice", problems(data))

    def test_unknown_package(self):
        data = small()
        data["entries"].append({"package": "hl7.fhir.au.ps", "version": "1.0.0", "targets": ["tx-dev"]})
        self.assertTrue(any("not in packages" in p for p in problems(data)))

    def test_one_unversioned_default_and_one_planned_per_package(self):
        data = small()
        extra = copy.deepcopy(data["entries"][1])
        extra["version"] = "3.0.0-ballot1"
        data["entries"].append(extra)
        found = problems(data)
        self.assertTrue(any("second unversioned_default" in p for p in found), found)
        self.assertTrue(any("second planned release" in p for p in found), found)

    def test_two_installed_versions_need_an_unversioned_default(self):
        data = small()
        del data["entries"][1]["unversioned_default"]
        data["entries"].insert(1, {"package": "hl7.fhir.au.core", "version": "2.0.0", "targets": ["smile"]})
        found = problems(data)
        self.assertTrue(any("none is the unversioned_default" in p for p in found), found)

    def test_a_stored_only_second_version_needs_no_default(self):
        data = small()
        del data["entries"][1]["unversioned_default"]
        data["entries"].insert(1, {"package": "hl7.fhir.au.core", "version": "2.0.0", "targets": ["smile"],
                                "smile": {"install_mode": "STORE_ONLY"}})
        self.assertEqual(problems(data), [])

    def test_the_default_is_kept_newer_than_every_other_installed_version(self):
        data = small()
        data["entries"].insert(1, {"package": "hl7.fhir.au.core", "version": "2.0.0", "targets": ["smile"]})
        default, others = c.unversioned_defaults(data)["hl7.fhir.au.core"]
        self.assertEqual((default["version"], [o["version"] for o in others]), ("3.0.0-preview1", ["2.0.0"]))

    def test_older_versions_are_seeded_before_the_default(self):
        data = small()
        data["entries"].insert(1, {"package": "hl7.fhir.au.core", "version": "2.0.0", "targets": ["smile"]})
        seed = lambda *vs: [{"name": "hl7.fhir.au.core", "version": v, "installMode": "STORE_AND_INSTALL",  # noqa: E731
                             "fetchDependencies": False} for v in vs]
        self.assertEqual(problems(data, seed("2.0.0", "3.0.0-preview1")), [])
        found = problems(data, seed("3.0.0-preview1", "2.0.0"))
        self.assertTrue(any("seeded after the unversioned default" in p for p in found), found)

    def test_a_stored_only_default_is_named_in_the_problem(self):
        data = small()
        data["entries"][1]["smile"] = {"install_mode": "STORE_ONLY"}
        data["entries"][1:1] = [{"package": "hl7.fhir.au.core", "version": v, "targets": ["smile"]} for v in ("1.0.0", "2.0.0")]
        found = problems(data)
        self.assertTrue(any("is not installed (STORE_ONLY)" in p for p in found), found)

    def test_planned_event_needs_a_manifest(self):
        data = small()
        data["entries"][1]["planned"]["event"] = "2099-01-nowhere"
        self.assertTrue(any("has no manifest" in p for p in problems(data)))

    def test_smile_settings_need_the_smile_target(self):
        data = small()
        data["entries"][1]["targets"] = ["tx-dev"]
        data["entries"][1]["smile"] = {"install_mode": "STORE_ONLY"}
        self.assertTrue(any("does not target smile" in p for p in problems(data)))

    def test_unknown_key_is_refused(self):
        data = small()
        data["entries"][0]["deployed"] = True
        self.assertTrue(c.schema_problems(data))

    def test_override_must_be_served_by_a_smile_entry(self):
        data = small()
        data["dependency_overrides"] = [{
            "package": "hl7.fhir.uv.ipa", "version": "1.1.0", "served_by": "hl7.fhir.uv.ipa#1.0.0",
            "for": ["hl7.fhir.au.core#3.0.0-preview1"], "reason": "r", "record": "docs/adr/0005-ig-catalogue-and-repo-roles.md",
        }]
        self.assertTrue(any("not a smile entry or provided_by_smile" in p for p in problems(data)))

    def test_override_for_must_name_smile_entries(self):
        data = small()
        data["dependency_overrides"] = [{
            "package": "hl7.fhir.uv.ipa", "version": "1.1.0", "served_by": "none",
            "for": ["hl7.fhir.au.ps#1.0.0"], "reason": "r", "record": "https://example.org/r",
        }]
        self.assertTrue(any("not a smile entry" in p for p in problems(data)))

    def test_override_record_path_must_exist(self):
        data = small()
        data["dependency_overrides"] = [{
            "package": "hl7.fhir.uv.ipa", "version": "1.1.0", "served_by": "none",
            "for": ["hl7.fhir.au.core#3.0.0-preview1"], "reason": "r", "record": "docs/adr/9999-none.md",
        }]
        self.assertTrue(any("not a file in this repository" in p for p in problems(data)))


    def test_a_key_given_twice_is_refused(self):
        with self.assertRaisesRegex(c.CatalogueError, "key 'source' given twice"):
            c.load("entries:\n  - {package: a.b, version: 1.0.0, source: 'https://x/p.tgz', targets: [inferno], "
                   "source: registry}\n")

    def test_retired_entry_cannot_hold_the_default_or_a_plan(self):
        data = small()
        data["entries"][1]["retired"] = {"reason": "r", "record": "https://example.org/r"}
        found = problems(data)
        self.assertIn("hl7.fhir.au.core#3.0.0-preview1: unversioned_default is set on a retired entry", found)
        self.assertIn("hl7.fhir.au.core#3.0.0-preview1: planned is set on a retired entry", found)

    def test_seed_url_must_match_a_non_registry_source(self):
        data = small()
        data["entries"][0]["source"] = "https://hl7.org.au/fhir/a/7.5.0/p.tgz"
        data["entries"][0]["smile"] = {"package_url": "https://hl7.org/fhir/a/7.5.0/p.tgz", "package_sha256": PIN}
        self.assertTrue(any("differs from source" in p for p in problems(data)))
        data["entries"][0]["smile"] = {"package_url": "https://hl7.org.au/fhir/a/7.5.0/p.tgz",
                                       "package_sha256": data["entries"][0]["sha256"]}
        self.assertEqual(problems(data), [])

    def test_record_cannot_leave_the_repository(self):
        data = small()
        data["dependency_overrides"] = [{
            "package": "hl7.fhir.uv.ipa", "version": "1.1.0", "served_by": "none",
            "for": ["hl7.fhir.au.core#3.0.0-preview1"], "reason": "r", "record": "../../etc/hosts",
        }]
        self.assertTrue(any("not a file in this repository" in p for p in problems(data)))

    def test_every_seeded_package_is_a_smile_entry_with_the_same_settings(self):
        data = small()
        seed = [{"name": "hl7.terminology.r4", "version": "7.5.0", "installMode": "STORE_AND_INSTALL",
                 "fetchDependencies": False}]
        self.assertEqual(problems(data, seed), [], "a smile entry the seed lacks is allowed")
        seed[0]["installMode"] = "STORE_ONLY"
        self.assertIn("hl7.terminology.r4#7.5.0: the seed has installMode 'STORE_ONLY', igs.yaml has "
                      "smile.install_mode 'STORE_AND_INSTALL'", problems(data, seed))
        seed[0]["installMode"] = "STORE_AND_INSTALL"
        seed.append({"name": "hl7.fhir.uv.ipa", "version": "1.1.0"})
        self.assertIn("aucore seeds hl7.fhir.uv.ipa#1.1.0, which is not a smile entry in igs.yaml",
                      problems(data, seed))

    def test_the_real_seed_is_read(self):
        seeded = c.seeded_packages()
        self.assertIn({"name": "hl7.fhir.au.core", "version": "3.0.0-preview1", "installMode": "STORE_AND_INSTALL",
                       "fetchDependencies": False}, seeded)


class VersionOrderTests(unittest.TestCase):
    def test_versions_sort_in_fhir_package_order(self):
        ordered = ["0.9.0", "1.0.0-draft", "1.0.0-draft1", "1.0.0-ballot", "1.0.0-ballot1", "1.0.0-ballot2",
                   "1.0.0-ballot10", "1.0.0-preview", "1.0.0-preview1", "1.0.0-snapshot1", "1.0.0-alpha",
                   "1.0.0-rc1", "1.0.0", "1.0.1", "1.1.0-draft", "1.10.0", "2.0.0-ballot", "2.0.0"]
        self.assertEqual(sorted(reversed(ordered), key=c.version_key), ordered)

    def test_au_prereleases_sort_in_publication_order(self):
        # AU Core 2.0.0: draft 2025-06-16, ballot 2025-07-31, preview 2025-11-27 (package-list.json).
        self.assertEqual(sorted(["2.0.0-preview", "2.0.0", "2.0.0-ballot", "2.0.0-draft"], key=c.version_key),
                         ["2.0.0-draft", "2.0.0-ballot", "2.0.0-preview", "2.0.0"])
        self.assertLess(c.version_key("1.1.0-draft"), c.version_key("1.1.0-ballot1"))

    def test_a_ballot_listed_after_its_draft_passes(self):
        data = small()
        data["entries"][0:0] = [{"package": "hl7.terminology.r4", "version": v, "targets": ["tx-dev"]}
                                  for v in ("7.5.0-draft", "7.5.0-ballot1")]
        self.assertFalse(any("listed after" in p for p in problems(data)), problems(data))

    def test_a_numeric_prerelease_identifier_sorts_before_a_text_one(self):
        self.assertLess(c.version_key("1.0.0-1"), c.version_key("1.0.0-alpha"))
        self.assertLess(c.version_key("1.0.0-alpha"), c.version_key("1.0.0-alpha.1"))

    def test_the_catalogue_lists_each_package_oldest_first(self):
        self.assertEqual(c.version_order_problems(c.load_file()["entries"]), [])

    def test_a_version_listed_after_a_newer_one_is_refused(self):
        data = small()
        data["entries"].append({"package": "hl7.terminology.r4", "version": "7.0.0", "targets": ["tx-dev"]})
        self.assertIn("hl7.terminology.r4#7.0.0: listed after 7.5.0, which is newer; list a package's versions "
                      "oldest first (FHIR package version order, prereleases draft, ballot, preview)", problems(data))

    def test_a_prerelease_listed_after_its_release_is_refused(self):
        data = small()
        data["entries"].append({"package": "hl7.terminology.r4", "version": "7.5.0-ballot1", "targets": ["tx-dev"]})
        self.assertTrue(any("7.5.0-ballot1: listed after 7.5.0" in p for p in problems(data)))


def pin_to(data: dict, registry: dict) -> dict:
    """data with each entry pinned to the bytes registry serves for it."""
    for e in data["entries"]:
        if e["version"] in registry.get(e["package"], {}):
            e["sha256"] = sha(tgz(registry[e["package"]][e["version"]]))
    return data


class DependencyTests(unittest.TestCase):
    def check(self, data: dict, registry: dict, today=None) -> list[str]:
        """The dependency check, each entry pinned to the bytes the registry serves."""
        return c.dependency_problems(pin_to(data, registry), Registry(registry), log=lambda *_: None,
                                     today=today or c.dt.date(2026, 12, 1))

    def test_satisfied(self):
        self.assertEqual(self.check(small(), REGISTRY), [])

    def test_missing_dependency_fails(self):
        reg = copy.deepcopy(REGISTRY)
        reg["hl7.fhir.au.core"]["3.0.0-preview1"]["hl7.fhir.uv.ipa"] = "1.1.0"
        found = self.check(small(), reg)
        self.assertEqual(found, ["hl7.fhir.au.core#3.0.0-preview1 declares hl7.fhir.uv.ipa#1.1.0, which is not a "
                                 "smile entry and has no dependency_overrides entry"])

    def test_override_covers_only_the_dependents_it_names(self):
        reg = copy.deepcopy(REGISTRY)
        reg["hl7.fhir.au.core"]["3.0.0-preview1"]["hl7.terminology.r4"] = "7.3.0"
        data = small()
        override = {"package": "hl7.terminology.r4", "version": "7.3.0", "served_by": "hl7.terminology.r4#7.5.0",
                    "for": ["hl7.terminology.r4#7.5.0"], "reason": "r", "record": "https://example.org/r"}
        data["dependency_overrides"] = [override]
        found = self.check(data, reg)
        self.assertTrue(any("does not name hl7.fhir.au.core#3.0.0-preview1" in p for p in found), found)
        override["for"] = ["hl7.fhir.au.core#3.0.0-preview1"]
        self.assertEqual(self.check(data, reg), [])

    def test_an_override_no_longer_needed_fails(self):
        data = small()
        data["dependency_overrides"] = [{
            "package": "hl7.fhir.uv.ipa", "version": "1.1.0", "served_by": "none",
            "for": ["hl7.fhir.au.core#3.0.0-preview1"], "reason": "r", "record": "https://example.org/r",
        }]
        found = self.check(data, REGISTRY)
        self.assertTrue(any("does not declare it" in p for p in found), found)

    def test_planned_version_not_yet_published_is_skipped(self):
        reg = copy.deepcopy(REGISTRY)
        del reg["hl7.fhir.au.core"]["3.0.0-preview1"]
        reg["hl7.fhir.au.core"]["2.0.0"] = {}
        self.assertEqual(self.check(small(), reg), [])

    def test_planned_version_past_its_date_and_unpublished_fails(self):
        reg = copy.deepcopy(REGISTRY)
        del reg["hl7.fhir.au.core"]["3.0.0-preview1"]
        reg["hl7.fhir.au.core"]["2.0.0"] = {}
        self.assertEqual(self.check(small(), reg, today=c.dt.date(2026, 12, 8)), [], "due today is still fine")
        found = self.check(small(), reg, today=c.dt.date(2026, 12, 9))
        self.assertTrue(any("planned for 2026-12-08 and still not on packages.fhir.org" in p for p in found), found)

    def test_https_seed_url_is_where_dependencies_are_read(self):
        data = small()
        url = "https://hl7.org/fhir/uv/x/package.tgz"
        data["entries"][0]["smile"] = {"package_url": url, "package_sha256": sha(tgz({"hl7.fhir.r4.core": "4.0.1"}))}
        registry = Registry(REGISTRY)

        def fetch(u: str) -> bytes:
            return tgz({"hl7.fhir.r4.core": "4.0.1"}) if u == url else registry(u)

        self.assertEqual(c.dependency_problems(data, fetch, log=lambda *_: None, today=c.dt.date(2026, 12, 1)), [])
        self.assertNotIn(f"{c.REGISTRY}/hl7.terminology.r4/7.5.0", registry.urls)

    def test_a_package_without_package_json_is_reported(self):
        data = small()

        def fetch(u: str) -> bytes:
            if u.count("/") == 3:
                return Registry(REGISTRY)(u)
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz"):
                pass
            return buf.getvalue()

        found = c.dependency_problems(data, fetch, log=lambda *_: None, today=c.dt.date(2026, 12, 1))
        self.assertTrue(all("could not read package.json" in p for p in found) and len(found) == 2, found)

    def test_unplanned_version_missing_from_registry_fails(self):
        reg = copy.deepcopy(REGISTRY)
        del reg["hl7.terminology.r4"]["7.5.0"]
        reg["hl7.terminology.r4"]["7.4.0"] = {}
        found = self.check(small(), reg)
        self.assertTrue(any("hl7.terminology.r4#7.5.0: not on packages.fhir.org" in p for p in found), found)

    def test_non_registry_source_is_fetched_from_its_url(self):
        data = small()
        url = "https://hl7.org.au/fhir/x/7.5.0/package.tgz"
        data["entries"][0]["source"] = url
        registry = Registry(REGISTRY)

        def fetch(u: str) -> bytes:
            return tgz({"hl7.fhir.r4.core": "4.0.1"}) if u == url else registry(u)

        self.assertEqual(c.dependency_problems(data, fetch, log=lambda *_: None, today=c.dt.date(2026, 12, 1)), [])
        self.assertNotIn(f"{c.REGISTRY}/hl7.terminology.r4/7.5.0", registry.urls)


BRANCH = "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/connectathon/package.tgz"


def branch_build(version: str = "3.0.0-ci-build", body: bytes | None = None) -> tuple[dict, dict, bytes]:
    """small() with an AU Core branch build added for smile, vendored: (data, files, bytes)."""
    body = body if body is not None else tgz({"hl7.fhir.r4.core": "4.0.1"}, "hl7.fhir.au.core", version)
    data = small()
    entry = {"package": "hl7.fhir.au.core", "version": version, "source": BRANCH, "sha256": sha(body),
             "vendored_file": f"ig-packages/hl7.fhir.au.core-{version}.tgz", "targets": ["smile"]}
    data["entries"].append(entry)
    return data, {entry["vendored_file"]: body}, body


class SourcePolicyTests(unittest.TestCase):
    """ADR 0005, third amendment: which source URLs an entry (and form 01) accepts."""

    def test_the_registry_and_hl7_org_au_are_accepted(self):
        for url in ("https://hl7.org.au/fhir/ps/0.4.0-draft/package.tgz",
                    "https://packages.fhir.org/hl7.fhir.au.core/1.0.0",
                    "https://packages2.fhir.org/packages/hl7.fhir.au.core/1.0.0"):
            self.assertIsNone(c.source_problem(url), url)

    def test_staging_is_refused_with_the_https_alternatives(self):
        for url in ("http://staging.hl7.org.au/fhir/ps/1.1.0-draft/package.tgz",
                    "https://staging.hl7.org.au/fhir/ps/1.1.0-draft/package.tgz",
                    "https://STAGING.hl7.org.au/fhir/ps/package.tgz"):
            why = c.source_problem(url)
            self.assertIn("plain http only", why, url)
            self.assertIn("https://hl7.org.au/fhir/", why)
            self.assertIn("packages.fhir.org", why)

    def test_a_staging_entry_fails_the_catalogue_check(self):
        data = small()
        data["entries"][0]["source"] = "https://staging.hl7.org.au/fhir/x/package.tgz"
        self.assertTrue(any("staging.hl7.org.au" in p and "plain http only" in p for p in problems(data)))

    def test_an_unknown_host_is_refused(self):
        self.assertIn("is not one a catalogue package may come from", c.source_problem("https://example.org/p.tgz"))
        data = small()
        data["entries"][0]["source"] = "https://example.org/p.tgz"
        self.assertTrue(any("is not one a catalogue package may come from" in p for p in problems(data)))

    def test_an_hl7au_branch_build_is_accepted(self):
        self.assertIsNone(c.source_problem(BRANCH))

    def test_only_allow_listed_organisations_branch_builds(self):
        for org in ("HL7", "someone", "HL7AU"):
            url = f"https://build.fhir.org/ig/{org}/au-fhir-core/branches/main/package.tgz"
            self.assertIn("only branch builds of hl7au", c.source_problem(url), url)

    def test_a_branch_build_url_must_match_the_path_exactly(self):
        for url in ("https://build.fhir.org/ig/hl7au/au-fhir-core/package.tgz",
                    "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/a/b/package.tgz",
                    "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/../package.tgz",
                    "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/main/package.tgz?x=1",
                    "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/main/package.tgz#x",
                    "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/main/full-ig.zip",
                    "https://BUILD.fhir.org/ig/hl7au/au-fhir-core/branches/main/package.tgz",
                    "http://build.fhir.org/ig/hl7au/au-fhir-core/branches/main/package.tgz",
                    "https://build.fhir.org:8443/ig/hl7au/au-fhir-core/branches/main/package.tgz",
                    "https://u@build.fhir.org/ig/hl7au/au-fhir-core/branches/main/package.tgz"):
            self.assertIsNotNone(c.source_problem(url), url)


class VendoringTests(unittest.TestCase):
    """ADR 0005, third amendment: pin and vendor."""

    def test_a_vendored_branch_build_for_smile_passes(self):
        data, files, _ = branch_build()
        self.assertEqual(c.problems(data, seeded=[], files=files), [])

    def test_sha256_is_required_on_every_entry_but_an_unpublished_planned_one(self):
        data = small()
        del data["entries"][0]["sha256"]
        self.assertTrue(any("'sha256' is a required property" in p for p in c.schema_problems(data)))
        data = small()
        del data["entries"][1]["sha256"]  # planned
        self.assertEqual(c.schema_problems(data), [])

    def test_sha256_is_lower_case_hex(self):
        data = small()
        data["entries"][0]["sha256"] = "A" * 64
        self.assertTrue(c.schema_problems(data))

    def test_a_branch_build_must_be_vendored(self):
        data, _, _ = branch_build()
        del data["entries"][-1]["vendored_file"]
        self.assertTrue(any("'vendored_file' is a required property" in p for p in c.schema_problems(data)))
        found = c.rule_problems(data, seeded=[])
        self.assertTrue(any("a branch build is mutable" in p for p in found), found)

    def test_a_branch_build_may_not_target_tx_dev(self):
        data, files, _ = branch_build()
        data["entries"][-1]["targets"] = ["smile", "tx-dev"]
        self.assertTrue(c.schema_problems(data), "the schema should refuse it")
        found = c.rule_problems(data, seeded=[], files=files)
        self.assertTrue(any("may target smile only, not tx-dev" in p for p in found), found)
        data["entries"][-1]["targets"] = ["tx-dev"]
        self.assertTrue(c.schema_problems(data))

    def test_a_branch_build_of_another_organisation_fails_the_schema_and_the_rule(self):
        data, files, _ = branch_build()
        data["entries"][-1]["source"] = BRANCH.replace("/hl7au/", "/HL7/")
        self.assertTrue(c.schema_problems(data))
        found = c.rule_problems(data, seeded=[], files=files)
        self.assertTrue(any("only branch builds of hl7au" in p for p in found), found)

    def test_a_hash_mismatch_fails(self):
        data, files, body = branch_build()
        data["entries"][-1]["sha256"] = sha(body + b"x")
        found = c.problems(data, seeded=[], files=files)
        self.assertTrue(any(f"has sha256 {sha(body)}, not the entry's" in p for p in found), found)

    def test_a_package_over_the_cap_fails(self):
        big = tgz({}, "hl7.fhir.au.core", "3.0.0-ci-build", pad=c.VENDOR_MAX_BYTES)
        data, files, _ = branch_build(body=big)
        found = c.problems(data, seeded=[], files=files)
        self.assertTrue(any(f"larger than {c.VENDOR_MAX_BYTES} bytes" in p for p in found), found)

    def test_a_package_naming_another_version_fails(self):
        data, files, _ = branch_build(body=tgz({}, "hl7.fhir.au.core", "3.0.0"))
        found = c.problems(data, seeded=[], files=files)
        self.assertTrue(any("names hl7.fhir.au.core#3.0.0 in its package.json" in p for p in found), found)

    def test_the_vendored_file_has_one_path(self):
        data, files, body = branch_build()
        data["entries"][-1]["vendored_file"] = "ig-packages/hl7.fhir.au.core-3.0.0.tgz"
        found = c.problems(data, seeded=[], files={"ig-packages/hl7.fhir.au.core-3.0.0.tgz": body})
        self.assertTrue(any("a vendored package is committed as ig-packages/hl7.fhir.au.core-3.0.0-ci-build.tgz"
                            in p for p in found), found)
        data["entries"][-1]["vendored_file"] = "smile/x.tgz"
        self.assertTrue(c.schema_problems(data))

    def test_a_missing_or_linked_file_fails(self):
        data, _, body = branch_build()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(c, "REPO_ROOT", Path(tmp)):
            found = c.problems(data, seeded=[])
            self.assertTrue(any("is not a file in this repository" in p for p in found), found)
            (Path(tmp) / "elsewhere.tgz").write_bytes(body)
            (Path(tmp) / "ig-packages").mkdir()
            (Path(tmp) / data["entries"][-1]["vendored_file"]).symlink_to(Path(tmp) / "elsewhere.tgz")
            found = c.problems(data, seeded=[])
            self.assertTrue(any("is not a file in this repository" in p for p in found), found)
            (Path(tmp) / data["entries"][-1]["vendored_file"]).unlink()
            (Path(tmp) / data["entries"][-1]["vendored_file"]).write_bytes(body)
            self.assertEqual(c.problems(data, seeded=[]), [])

    def test_a_file_no_entry_names_fails(self):
        data, files, body = branch_build()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ig-packages").mkdir()
            for rel, b in files.items():
                (root / rel).write_bytes(b)
            self.assertEqual(c.vendor_dir_problems(data, root), [])
            (root / "ig-packages" / "hl7.fhir.au.core-9.9.9.tgz").write_bytes(body)
            (root / "ig-packages" / "sub").mkdir()
            found = c.vendor_dir_problems(data, root)
            self.assertEqual(len(found), 2, found)
            self.assertTrue(any("is no entry's vendored_file" in p for p in found), found)

    def test_a_vendored_entry_takes_no_package_url(self):
        data, files, _ = branch_build()
        data["entries"][-1]["smile"] = {"package_url": "https://hl7.org.au/fhir/core/x.tgz", "package_sha256": PIN}
        found = c.problems(data, seeded=[], files=files)
        self.assertTrue(any("smile.package_url is set on a vendored entry" in p for p in found), found)

    def test_a_vendored_entry_is_seeded_from_customerlib(self):
        data, _, _ = branch_build()
        self.assertEqual(c.seed_package_url(data["entries"][-1]),
                         "file:/home/smile/smilecdr/customerlib/hl7.fhir.au.core-3.0.0-ci-build.tgz")

    def test_the_catalogue_pins_every_entry_and_its_vendored_packages_match(self):
        data = c.load_file()
        self.assertEqual([c.entry_ref(e) for e in data["entries"] if "sha256" not in e and "planned" not in e], [])
        vendored = [e for e in data["entries"] if "vendored_file" in e]
        self.assertTrue(vendored)
        for e in vendored:
            self.assertEqual(sha(c.vendored_bytes(e)), e["sha256"], c.entry_ref(e))
        self.assertEqual(c.vendor_dir_problems(data), [])

    def test_dependencies_of_a_vendored_entry_are_read_from_its_file(self):
        data, files, body = branch_build()
        registry = Registry(REGISTRY)
        with mock.patch.object(c, "vendored_bytes", lambda e, files=None: body):
            found = c.dependency_problems(data, registry, log=lambda *_: None, today=c.dt.date(2026, 12, 1))
        self.assertEqual(found, [])
        self.assertFalse(any(BRANCH in u or "ci-build" in u for u in registry.urls), registry.urls)

    def test_a_download_that_does_not_match_its_pin_fails(self):
        data = small()
        data["entries"][0]["sha256"] = PIN
        found = c.dependency_problems(data, Registry(REGISTRY), log=lambda *_: None, today=c.dt.date(2026, 12, 1))
        self.assertTrue(any("not the " + PIN + " igs.yaml pins" in p for p in found), found)

    def test_a_published_version_without_a_pin_fails_the_dependency_check(self):
        data = small()
        del data["entries"][1]["sha256"]  # planned, and published
        found = c.dependency_problems(data, Registry(REGISTRY), log=lambda *_: None, today=c.dt.date(2026, 12, 1))
        self.assertTrue(any("published on packages.fhir.org but igs.yaml has no sha256" in p for p in found), found)


class PackageUrlTests(unittest.TestCase):
    """smile.package_url is where Smile reads the package: the source policy
    applies to it, and it is pinned by smile.package_sha256."""

    def with_url(self, url: str, pin: str | None = PIN) -> dict:
        data = small()
        data["entries"][0]["smile"] = {"package_url": url, **({"package_sha256": pin} if pin else {})}
        return data

    def test_an_hl7_org_copy_with_its_own_pin_passes(self):
        self.assertEqual(problems(self.with_url("https://hl7.org/fhir/uv/x/7.5.0/package.tgz")), [])

    def test_the_source_policy_applies_to_it(self):
        for url, why in (
                ("https://example.org/p.tgz", "is not one a catalogue package may come from"),
                ("https://build.fhir.org/ig/someone/x/branches/main/package.tgz", "is on build.fhir.org"),
                ("https://build.fhir.org/ig/hl7au/au-fhir-core/branches/main/package.tgz", "vendored_file"),
                ("https://staging.hl7.org.au/fhir/ps/package.tgz", "plain http only"),
                ("https://hl7.org:8443/fhir/p.tgz", "default https port")):
            found = problems(self.with_url(url))
            self.assertTrue(any(f"smile.package_url {url}" in p and why in p for p in found), (url, found))

    def test_it_needs_its_own_pin_and_is_https_only(self):
        found = problems(self.with_url("https://hl7.org/fhir/uv/ips/2.0.1/package.tgz", pin=None))
        self.assertTrue(any("'package_sha256' is a dependency of 'package_url'" in p for p in found), found)
        found = problems(self.with_url("file:/home/smile/smilecdr/customerlib/x.tgz"))
        self.assertTrue(any("smile/package_url" in p and "does not match" in p for p in found), found)
        data = small()
        data["entries"][0]["smile"] = {"package_sha256": PIN}
        self.assertTrue(any("'package_url' is a dependency of 'package_sha256'" in p for p in problems(data)))

    def test_an_unversioned_path_on_a_versioned_path_host_is_refused(self):
        for url in ("https://hl7.org/fhir/uv/x/package.tgz", "https://hl7.org/fhir/uv/x/7.5.0-x/package.tgz",
                    "https://hl7.org/fhir/uv/x/package.tgz?v=7.5.0"):
            found = problems(self.with_url(url))
            self.assertTrue(any("does not name version 7.5.0 as a path segment" in p for p in found), (url, found))
        data = small()
        data["entries"][0]["source"] = "https://hl7.org.au/fhir/a/p.tgz"
        self.assertTrue(any("source https://hl7.org.au/fhir/a/p.tgz does not name version 7.5.0" in p
                            for p in problems(data)))

    def test_the_source_as_package_url_takes_the_source_pin(self):
        data = small()
        url = "https://hl7.org.au/fhir/a/7.5.0/p.tgz"
        data["entries"][0].update(source=url, smile={"package_url": url, "package_sha256": "1" * 64})
        found = problems(data)
        self.assertTrue(any("smile.package_sha256 must be the entry's sha256" in p for p in found), found)

    def test_the_download_is_held_to_the_package_pin(self):
        url = "https://hl7.org/fhir/uv/x/package.tgz"
        body = tgz({"hl7.fhir.r4.core": "4.0.1"})
        data = self.with_url(url, pin=PIN)
        registry = Registry(REGISTRY)

        def fetch(u: str) -> bytes:
            return body if u == url else registry(u)

        found = c.dependency_problems(data, fetch, log=lambda *_: None, today=c.dt.date(2026, 12, 1))
        self.assertTrue(any(f"the package at {url} has sha256 {sha(body)}, not the {PIN} igs.yaml pins "
                            "(smile.package_sha256)" in p for p in found), found)
        data["entries"][0]["smile"]["package_sha256"] = sha(body)
        self.assertEqual(c.dependency_problems(data, fetch, log=lambda *_: None, today=c.dt.date(2026, 12, 1)), [])

    def test_ips_pins_the_copy_smile_installs(self):
        ips = next(e for e in c.load_file()["entries"] if c.entry_ref(e) == "hl7.fhir.uv.ips#2.0.1")
        self.assertEqual(ips["smile"], {
            "install_mode": "STORE_ONLY", "fetch_dependencies": True,
            "package_url": "https://hl7.org/fhir/uv/ips/2.0.1/package.tgz",
            "package_sha256": "5ebcb6d4bfbb32cd0b36b7d2165cb43c1aafc34e2849db3e37ecee07e7d781d2"})
        self.assertEqual(ips["sha256"], "7183242b70fb2a9058aa3701fb607517a3c2fd0e3100d1d8c538d744c2adf799")


class SourcePinTests(unittest.TestCase):
    def test_a_planned_entry_with_a_source_needs_a_pin(self):
        # Only a planned registry version may wait for its pin: one with a
        # source has bytes to pin now, and the watcher promotes by them.
        data = small()
        data["entries"][1]["source"] = "https://hl7.org.au/fhir/core/3.0.0-preview1/package.tgz"
        del data["entries"][1]["sha256"]
        found = c.problems(data, seeded=[])
        self.assertTrue(any("entries/1" in p and "'sha256' is a required property" in p for p in found), found)
        data["entries"][1]["source"] = "registry"
        self.assertEqual(c.problems(data, seeded=[]), [])


def raw_tgz(members: list[tuple[str, bytes]]) -> bytes:
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            for name, body in members:
                info = tarfile.TarInfo(name)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
    return raw.getvalue()


class ManifestTests(unittest.TestCase):
    MANIFEST = json.dumps({"name": "x", "version": "1.0.0"}).encode()

    def test_one_manifest_is_read(self):
        self.assertEqual(c.package_manifest(raw_tgz([("package/package.json", self.MANIFEST)]))["name"], "x")

    def test_a_second_manifest_is_refused(self):
        other = json.dumps({"name": "y", "version": "2.0.0"}).encode()
        for second in ("package/package.json", "./package/package.json", "package//package.json"):
            body = raw_tgz([("package/package.json", self.MANIFEST), (second, other)])
            with self.assertRaisesRegex(c.CatalogueError, "more than once"):
                c.package_manifest(body)

    def test_what_a_package_unpacks_to_is_capped(self):
        body = raw_tgz([("package/package.json", self.MANIFEST), ("package/other/big.bin", b"\0" * 200_000)])
        self.assertLess(len(body), 2_000)
        with mock.patch.object(c, "MAX_UNPACKED_BYTES", 100_000):
            with self.assertRaisesRegex(c.CatalogueError, "unpacks to more than 100000 bytes"):
                c.package_manifest(body)
        self.assertEqual(c.package_manifest(body)["name"], "x")


class TrackingIssueTests(unittest.TestCase):
    def test_the_first_catalogue_opens_nothing(self):
        self.assertEqual(c.tracking_issues(None, small(), "abc", "o/r"), [])

    def test_unchanged_catalogue_opens_nothing(self):
        self.assertEqual(c.tracking_issues(small(), small(), "abc", "o/r"), [])

    def test_an_added_entry_opens_one_issue_with_its_targets(self):
        old = small()
        new = small()
        new["entries"].append({"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile", "tx-dev"]})
        issues = c.tracking_issues(old, new, "abc123", "aehrc/x")
        self.assertEqual(len(issues), 1)
        issue = issues[0]
        self.assertEqual(issue["title"], "[IG Tracking]: AU Core 3.0.0")
        self.assertEqual(issue["labels"], ["ig-release-tracking"])
        body = issue["body"]
        self.assertIn("| Package id | `hl7.fhir.au.core` |", body)
        self.assertIn("| Version | 3.0.0 |", body)
        self.assertIn("https://github.com/aehrc/x/blob/abc123/igs.yaml", body)
        self.assertIn("- [ ] tx.dev\n", body)
        self.assertIn("- [ ] Sparked Dev FHIR Server (`aucore`)\n", body)
        self.assertIn("~~Inferno test kit and platform~~ n/a", body)
        self.assertIn("~~Test data~~ n/a", body)
        self.assertNotIn("about:", body, "the template front matter is stripped")

    def test_an_installed_version_that_is_not_the_default_says_so(self):
        new = small()
        new["entries"].append({"package": "hl7.fhir.au.core", "version": "2.0.0", "targets": ["smile"]})
        body = c.tracking_issues(small(), new, "abc", "o/r")[0]["body"]
        self.assertIn("**Not the unversioned default.** `hl7.fhir.au.core#3.0.0-preview1` is.", body)
        self.assertIn("re-saves 3.0.0-preview1", body)

    def test_a_version_off_smile_does_not_mention_the_default(self):
        new = small()
        new["entries"].append({"package": "hl7.fhir.au.core", "version": "2.0.0", "targets": ["tx-dev"]})
        body = c.tracking_issues(small(), new, "abc", "o/r")[0]["body"]
        self.assertNotIn("unversioned default", body)

    def test_a_bulk_addition_is_refused(self):
        new = small()
        for i in range(c.MAX_TRACKING_ISSUES + 1):
            new["entries"].append({"package": "hl7.fhir.au.core", "version": f"9.0.{i}", "targets": ["tx-dev"]})
        with self.assertRaises(c.CatalogueError):
            c.tracking_issues(small(), new, "abc", "o/r")


if __name__ == "__main__":
    unittest.main()
