#!/usr/bin/env python3
"""Tests for scripts/ig_catalogue.py. Run: python scripts/test_ig_catalogue.py

No network: the dependency tests serve packages from memory."""

from __future__ import annotations

import copy
import io
import json
import sys
import tarfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402


def tgz(dependencies: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        body = json.dumps({"name": "x", "version": "1.0.0", "dependencies": dependencies}).encode()
        info = tarfile.TarInfo("package/package.json")
        info.size = len(body)
        tar.addfile(info, io.BytesIO(body))
    return buf.getvalue()


def problems(data: dict, seeded: list[dict] | None = None) -> list[str]:
    """The static checks, against an empty aucore seed unless one is given."""
    return c.problems(data, seeded=[] if seeded is None else seeded)


def small() -> dict:
    """A catalogue with one IG on Smile that depends on one seeded package."""
    return c.load("""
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
        data["entries"][1]["source"] = "https://build.fhir.org/ig/hl7au/au-fhir-core/package.tgz"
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
        data["entries"][0]["source"] = "https://a.example/p.tgz"
        data["entries"][0]["smile"] = {"package_url": "https://b.example/p.tgz"}
        self.assertTrue(any("differs from source" in p for p in problems(data)))
        data["entries"][0]["smile"] = {"package_url": "https://a.example/p.tgz"}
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


class DependencyTests(unittest.TestCase):
    def check(self, data: dict, registry: dict, today=None) -> list[str]:
        return c.dependency_problems(data, Registry(registry), log=lambda *_: None,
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
        data["entries"][0]["smile"] = {"package_url": url}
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
        url = "https://build.fhir.org/ig/hl7au/au-fhir-core/package.tgz"
        data["entries"][0]["source"] = url
        registry = Registry(REGISTRY)

        def fetch(u: str) -> bytes:
            return tgz({"hl7.fhir.r4.core": "4.0.1"}) if u == url else registry(u)

        self.assertEqual(c.dependency_problems(data, fetch, log=lambda *_: None, today=c.dt.date(2026, 12, 1)), [])
        self.assertNotIn(f"{c.REGISTRY}/hl7.terminology.r4/7.5.0", registry.urls)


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
