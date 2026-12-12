#!/usr/bin/env python3
"""Tests for scripts/ig_watch.py. Run: python scripts/test_ig_watch.py

No network: packages.fhir.org is served from memory."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import io
import json
import re
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402
import ig_watch as w  # noqa: E402

NOW = dt.datetime(2026, 12, 14, 9, 0, tzinfo=dt.timezone.utc)

CATALOGUE = """\
# yaml-language-server: $schema=igs.schema.json
# A comment that must survive.
schema_version: 1

packages:
  hl7.fhir.au.base: {title: AU Base}
  hl7.fhir.au.core: {title: AU Core}
  hl7.fhir.au.ps: {title: AU Patient Summary}
  hl7.terminology.r4: {title: HL7 Terminology}
  hl7.fhir.uv.xver-r5.r4: {title: FHIR R5 cross-version extensions for R4}

provided_by_smile:
  - {package: hl7.fhir.r4.core, version: 4.0.1}

entries:
  # ---------------------------------------------------------------- AU Base
  - {package: hl7.fhir.au.base, version: 6.0.0, sha256: PIN, targets: [tx-dev]}

  # ---------------------------------------------------------------- AU Core
  - {package: hl7.fhir.au.core, version: 2.0.0, sha256: PIN, targets: [tx-dev]}
  - package: hl7.fhir.au.core
    version: 3.0.0-preview1
    sha256: PIN
    targets: [smile, tx-dev, inferno-dev, inferno]
    unversioned_default: true
    # Kept until sparked-status shows every stage.
    planned:
      expected: 2026-12-08
      source: https://example.org/core
      confirmed: 2026-12-01

  # ---------------------------------------------------------------- AU PS
  - {package: hl7.fhir.au.ps, version: 1.0.0, sha256: PIN, targets: [tx-dev]}
  - package: hl7.fhir.au.ps
    version: 1.1.0-draft
    # Staged before packages.fhir.org had it.
    source: https://hl7.org.au/fhir/ps/1.1.0-draft/package.tgz
    sha256: PIN
    targets: [tx-dev]
    planned:
      expected: 2026-12-20
      source: https://example.org/ps
      confirmed: 2026-12-02

  # ---------------------------------------------------------------- dependencies
  - {package: hl7.terminology.r4, version: 7.5.0, sha256: PIN, targets: [smile]}
  - package: hl7.fhir.uv.xver-r5.r4
    version: 0.1.0
    sha256: PIN
    targets: [smile]
    smile:
      install_mode: STORE_ONLY

dependency_overrides: []
"""


def tgz(dependencies: dict[str, str], name: str = "x", version: str = "1.0.0") -> bytes:
    """A package .tgz, the same bytes each time (gzip mtime 0)."""
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            body = json.dumps({"name": name, "version": version, "dependencies": dependencies}).encode()
            info = tarfile.TarInfo("package/package.json")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return raw.getvalue()


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


# The sha256 of every package the test registry serves with no dependencies,
# which CATALOGUE's entries pin.
PIN = sha(tgz({}))
CATALOGUE = CATALOGUE.replace("PIN", PIN)


class Registry:
    """packages.fhir.org from memory: {package: {version: dependencies}}."""

    def __init__(self, packages: dict[str, dict[str, dict[str, str]]]):
        self.packages = packages
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        path = url.removeprefix(c.REGISTRY + "/").split("/")
        if len(path) == 1:
            if path[0] not in self.packages:
                raise OSError(f"404 {url}")
            return json.dumps({"name": path[0], "versions": {v: {} for v in self.packages[path[0]]}}).encode()
        return tgz(self.packages[path[0]][path[1]])


def registry(**extra: dict[str, dict[str, str]]) -> Registry:
    """The versions CATALOGUE already holds, plus `extra` (package ids with _
    for .), as {package: {version: dependencies}}."""
    packages = {
        "hl7.fhir.au.base": {"6.0.0": {}},
        "hl7.fhir.au.core": {"2.0.0": {}, "3.0.0-preview1": {}},
        "hl7.fhir.au.ps": {"1.0.0": {}},
        "hl7.terminology.r4": {"7.5.0": {}},
        "hl7.fhir.uv.xver-r5.r4": {"0.1.0": {}},
    }
    for key, versions in extra.items():
        packages.setdefault(key.replace("_", "."), {}).update(versions)
    return Registry(packages)


class Workspace:
    """igs.yaml, igs.json and an events directory in a temporary directory."""

    def __init__(self, text: str = CATALOGUE, freeze: tuple[str, str] | None = None):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.catalogue = root / "igs.yaml"
        self.rendered = root / "igs.json"
        self.events = root / "events"
        self.events.mkdir()
        self.catalogue.write_text(text, encoding="utf-8")
        self.rendered.write_text("{}\n", encoding="utf-8")
        if freeze:
            (self.events / "2026-12-test.yaml").write_text(
                f'freeze:\n  start: "{freeze[0]}"\n  end: "{freeze[1]}"\n  covers: [everything]\n', encoding="utf-8")

    def run(self, fetch, **kw) -> w.Result:
        logs: list[str] = []
        kw.setdefault("now", NOW)
        result = w.run(catalogue=self.catalogue, rendered=self.rendered, events_dir=self.events, fetch=fetch,
                       seeded=[], log=logs.append, **kw)
        result.logs = logs
        return result

    def data(self) -> dict:
        return c.load(self.catalogue.read_text(encoding="utf-8"))

    def close(self):
        self.tmp.cleanup()


def proposed(catalogued: list[str], published: list[str], planned: str | None = None) -> list[str]:
    """The AU Core versions plan() proposes, given the catalogued versions
    (in igs.yaml order), what packages.fhir.org has, and an optional planned
    version not published yet."""
    entries = [{"package": "hl7.fhir.au.core", "version": v, "targets": ["tx-dev"]} for v in catalogued]
    if planned:
        entries.append({"package": "hl7.fhir.au.core", "version": planned, "targets": ["tx-dev"],
                        "planned": {"expected": "2027-01-01", "source": "https://example.org/x",
                                    "confirmed": "2026-12-01"}})
    data = {"packages": {"hl7.fhir.au.core": {"title": "AU Core"}}, "entries": entries}
    p = w.plan(data, Registry({"hl7.fhir.au.core": {v: {} for v in published}}), log=lambda _: None)
    return [a.entry["version"] for a in p.additions]


class VersionOrderTests(unittest.TestCase):
    """AU labels are not in SemVer order: the AU Core 2.0.0 cycle published
    2.0.0-draft (2025-06-16), 2.0.0-ballot (2025-07-31) and 2.0.0-preview
    (2025-11-27), but ballot < draft < preview as strings."""

    def test_the_au_core_2_0_0_cycle_is_proposed_in_publication_order(self):
        self.assertEqual(proposed(["1.0.0", "2.0.0-draft"], ["1.0.0", "2.0.0-draft", "2.0.0-ballot"]),
                         ["2.0.0-ballot"], "a ballot after a draft is new, though it sorts before it")
        self.assertEqual(proposed(["1.0.0", "2.0.0-draft", "2.0.0-ballot"],
                                  ["1.0.0", "2.0.0-draft", "2.0.0-ballot", "2.0.0-preview"]),
                         ["2.0.0-preview"])
        self.assertEqual(proposed(["1.0.0", "2.0.0-draft", "2.0.0-ballot", "2.0.0-preview"],
                                  ["1.0.0", "2.0.0-draft", "2.0.0-ballot", "2.0.0-preview", "2.0.0"]),
                         ["2.0.0"])

    def test_a_later_ballot_or_draft_after_a_preview_is_proposed(self):
        published = ["2.0.0", "3.0.0-ballot1", "3.0.0-preview1", "3.0.0-ballot2", "3.0.0-draft2"]
        self.assertEqual(proposed(["2.0.0", "3.0.0-ballot1", "3.0.0-preview1"], published),
                         ["3.0.0-ballot2", "3.0.0-draft2"])

    def test_a_planned_release_does_not_hide_its_new_pre_release(self):
        self.assertEqual(proposed(["2.0.0", "3.0.0-preview1"], ["2.0.0", "3.0.0-preview1", "3.0.0-preview2"],
                                  planned="3.0.0"), ["3.0.0-preview2"])

    def test_a_pre_release_of_a_catalogued_release_is_not_proposed(self):
        self.assertEqual(proposed(["3.0.0-preview1", "3.0.0"], ["3.0.0-preview1", "3.0.0", "3.0.0-preview2",
                                                                 "3.0.1-draft"]), ["3.0.1-draft"])

    def test_an_older_release_is_not_backfilled(self):
        self.assertEqual(proposed(["3.0.0-preview1"], ["2.0.0", "2.1.0-draft", "3.0.0-preview1", "10.0.0"]),
                         ["10.0.0"], "numeric, not string, comparison of the release")

    def test_a_planned_only_package_takes_its_planned_release_as_the_floor(self):
        self.assertEqual(proposed([], ["0.1.0", "0.9.0", "1.0.0-draft", "1.1.0"], planned="1.0.0-ballot"),
                         ["1.0.0-draft", "1.1.0"], "not every registry version")

    def test_the_newest_entry_prefers_a_release_then_the_last_listed(self):
        entries = [{"version": v} for v in ["3.0.0-preview1", "3.0.0-ballot2", "2.0.0", "2.1.0"]]
        self.assertEqual(w.newest(entries)["version"], "3.0.0-ballot2", "listed last among 3.0.0 pre-releases")
        entries.append({"version": "3.0.0"})
        entries.append({"version": "3.0.0-draft3"})
        self.assertEqual(w.newest(entries)["version"], "3.0.0")


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace()

    def tearDown(self):
        self.ws.close()

    def test_a_new_version_is_added_after_its_package_with_the_newest_targets(self):
        result = self.ws.run(registry(hl7_fhir_au_core={"3.0.0": {"hl7.fhir.au.base": "6.0.0"}}))
        self.assertTrue(result.changed)
        text = self.ws.catalogue.read_text(encoding="utf-8")
        pin = sha(tgz({"hl7.fhir.au.base": "6.0.0"}))
        self.assertIn(f"  - {{package: hl7.fhir.au.core, version: 3.0.0, sha256: {pin}, targets: [smile, tx-dev, "
                      "inferno-dev, inferno]}\n\n  # ------", text, "added as one flow line after the package's last entry")
        self.assertIn(f"- sha256: `{pin}`, of the package as packages.fhir.org served it to this run", result.body)
        self.assertIn("# A comment that must survive.\n", text)
        self.assertIn("    # Kept until sparked-status shows every stage.\n", text)
        added = next(e for e in self.ws.data()["entries"] if e["version"] == "3.0.0")
        self.assertNotIn("unversioned_default", added)
        self.assertNotIn("source", added)
        default = [e["version"] for e in self.ws.data()["entries"] if e.get("unversioned_default")]
        self.assertEqual(default, ["3.0.0-preview1"], "the unversioned default does not move")
        self.assertEqual(json.loads(self.ws.rendered.read_text())["entries"], self.ws.data()["entries"])
        self.assertIn("Add AU Core 3.0.0 to the IG catalogue", result.title)

    def test_a_label_published_after_a_newer_one_is_listed_in_version_order(self):
        # 3.0.0-ballot2 and 3.0.0-draft2 arrive after 3.0.0-preview1: each goes
        # where igs.yaml's version order puts it, not after the preview.
        result = self.ws.run(registry(hl7_fhir_au_core={"3.0.0-ballot2": {}, "3.0.0-draft2": {}}))
        self.assertTrue(result.changed)
        versions = [e["version"] for e in self.ws.data()["entries"] if e["package"] == "hl7.fhir.au.core"]
        self.assertEqual(versions, ["2.0.0", "3.0.0-draft2", "3.0.0-ballot2", "3.0.0-preview1"])
        self.assertIn(f"  - {{package: hl7.fhir.au.core, version: 2.0.0, sha256: {PIN}, targets: [tx-dev]}}\n"
                      f"  - {{package: hl7.fhir.au.core, version: 3.0.0-draft2, sha256: {PIN}, targets: [smile, tx-dev, "
                      "inferno-dev, inferno]}\n", self.ws.catalogue.read_text(encoding="utf-8"))
        self.assertEqual(c.version_order_problems(self.ws.data()["entries"]), [])

    def test_older_versions_the_catalogue_lacks_are_not_backfilled(self):
        result = self.ws.run(registry(hl7_fhir_au_core={"1.0.0": {}, "2.1.0-draft": {}, "2.0.0-preview": {}},
                                      hl7_fhir_au_base={"5.0.0": {}}))
        self.assertFalse(result.changed)
        self.assertEqual(self.ws.catalogue.read_text(encoding="utf-8"), CATALOGUE)
        self.assertEqual(self.ws.rendered.read_text(), "{}\n", "igs.json untouched")

    def test_an_unpublished_planned_version_is_not_the_floor(self):
        # AU PS 1.1.0-draft is planned and not on the registry yet; a 1.0.1
        # fix published meanwhile is still new.
        result = self.ws.run(registry(hl7_fhir_au_ps={"1.0.1": {}}))
        self.assertEqual([w.c.entry_ref(a.entry) for a in result.plan.additions], ["hl7.fhir.au.ps#1.0.1"])

    def test_a_planned_version_on_the_registry_is_promoted_not_duplicated(self):
        result = self.ws.run(registry(hl7_fhir_au_ps={"1.1.0-draft": {}}))
        self.assertTrue(result.changed)
        entries = [e for e in self.ws.data()["entries"] if e["package"] == "hl7.fhir.au.ps"]
        self.assertEqual([e["version"] for e in entries], ["1.0.0", "1.1.0-draft"], "no duplicate")
        promoted = entries[1]
        self.assertNotIn("source", promoted, "it now comes from the registry")
        self.assertIn("planned", promoted, "the planned block stays (igs.schema.json)")
        text = self.ws.catalogue.read_text(encoding="utf-8")
        self.assertNotIn("Staged before packages.fhir.org had it", text, "the source's comment goes with it")
        self.assertEqual(promoted["sha256"], PIN, "the pin stays: the registry serves the same bytes")
        self.assertIn("## Versions now on packages.fhir.org", result.body)
        self.assertIn("`hl7.fhir.au.ps#1.1.0-draft` (was `https://hl7.org.au/fhir/ps/1.1.0-draft/package.tgz`)",
                      result.body)

    def test_a_planned_flow_entry_is_promoted_in_place(self):
        line = ("  - {package: hl7.fhir.au.base, version: 7.0.0, source: https://hl7.org.au/fhir/7.0.0/b.tgz, "
                f"sha256: {PIN}, targets: [tx-dev], planned: {{expected: 2026-12-20, source: https://example.org/b, "
                "confirmed: 2026-12-01}}\n")
        base = f"  - {{package: hl7.fhir.au.base, version: 6.0.0, sha256: {PIN}, targets: [tx-dev]}}\n"
        self.ws.close()
        self.ws = Workspace(CATALOGUE.replace(base, base + line))
        result = self.ws.run(registry(hl7_fhir_au_base={"7.0.0": {}}))
        self.assertEqual([c.entry_ref(e) for e in result.plan.promotions], ["hl7.fhir.au.base#7.0.0"])
        # Its source goes; its pin, which the registry's bytes match, stays.
        self.assertIn(f"  - {{package: hl7.fhir.au.base, version: 7.0.0, sha256: {PIN}, targets: [tx-dev], "
                      "planned: {expected: 2026-12-20, source: https://example.org/b, confirmed: 2026-12-01}}\n",
                      self.ws.catalogue.read_text(encoding="utf-8"))

    def test_a_planned_registry_version_that_is_published_needs_no_change(self):
        # AU Core 3.0.0-preview1 is planned, from the registry, and published.
        result = self.ws.run(registry())
        self.assertFalse(result.changed)
        self.assertIn("published: planned hl7.fhir.au.core#3.0.0-preview1 is on packages.fhir.org; "
                      "igs.yaml already holds it", result.logs)

    def test_no_new_version_gives_no_pr_content(self):
        result = self.ws.run(registry())
        self.assertFalse(result.changed)
        self.assertEqual((result.title, result.body), ("", ""))
        self.assertEqual(self.ws.catalogue.read_text(encoding="utf-8"), CATALOGUE)
        self.assertIn("no new versions", result.logs)

    def test_a_flow_entry_package_keeps_its_smile_install_mode_but_not_its_url(self):
        text = CATALOGUE.replace(
            "    smile:\n      install_mode: STORE_ONLY\n",
            "    smile:\n      install_mode: STORE_ONLY\n      package_url: https://hl7.org/fhir/uv/xver/0.1.0/package.tgz\n"
            f"      package_sha256: {PIN}\n")
        self.ws.close()
        self.ws = Workspace(text)
        result = self.ws.run(registry(**{"hl7.fhir.uv.xver-r5.r4": {"0.2.0": {}}}))
        added = next(e for e in self.ws.data()["entries"] if e["version"] == "0.2.0")
        self.assertEqual(added["smile"], {"install_mode": "STORE_ONLY"})
        self.assertIn(f"{{package: hl7.fhir.uv.xver-r5.r4, version: 0.2.0, sha256: {PIN}, targets: [smile], "
                      "smile: {install_mode: STORE_ONLY}}\n\ndependency_overrides", self.ws.catalogue.read_text())
        self.assertIn("Smile install settings (copied from 0.1.0): {install_mode: STORE_ONLY}", result.body)

    def test_retired_entries_are_not_the_source_of_targets(self):
        base = f"  - {{package: hl7.fhir.au.base, version: 6.0.0, sha256: {PIN}, targets: [tx-dev]}}\n"
        self.assertIn(base, CATALOGUE)
        text = CATALOGUE.replace(
            base, base + f"  - package: hl7.fhir.au.base\n    version: 6.1.0\n    sha256: {PIN}\n    targets: [smile]\n"
            "    retired: {reason: gone, record: https://example.org/r}\n")
        self.ws.close()
        self.ws = Workspace(text)
        self.ws.run(registry(hl7_fhir_au_base={"6.1.0": {}, "7.0.0": {}}))
        added = next(e for e in self.ws.data()["entries"] if e["version"] == "7.0.0")
        self.assertEqual(added["targets"], ["tx-dev"])

    def test_several_versions_in_one_run_and_the_pr_body(self):
        reg = registry(
            hl7_fhir_au_base={"7.0.0": {}},
            hl7_fhir_au_core={"3.0.0": {"hl7.fhir.au.base": "7.0.0", "hl7.terminology.r4": "7.6.0",
                                        "hl7.fhir.r4.core": "4.0.1", "hl7.fhir.uv.ipa": "1.1.0"},
                              "3.1.0-ballot": {}},
            hl7_terminology_r4={"7.6.0": {}},
        )
        result = self.ws.run(reg)
        refs = [c.entry_ref(a.entry) for a in result.plan.additions]
        self.assertEqual(refs, ["hl7.fhir.au.base#7.0.0", "hl7.fhir.au.core#3.0.0", "hl7.fhir.au.core#3.1.0-ballot",
                                "hl7.terminology.r4#7.6.0"])
        core = [e["version"] for e in self.ws.data()["entries"] if e["package"] == "hl7.fhir.au.core"]
        self.assertEqual(core, ["2.0.0", "3.0.0-preview1", "3.0.0", "3.1.0-ballot"])
        body = result.body
        self.assertIn("**The person merging decides the targets and the unversioned default.**", body)
        self.assertIn("### AU Core 3.0.0 (`hl7.fhir.au.core#3.0.0`)", body)
        self.assertIn("- Targets: smile, tx-dev, inferno-dev, inferno (copied from 3.0.0-preview1)", body)
        self.assertIn("`hl7.fhir.au.base#7.0.0`: **in the catalogue but not a smile entry", body)
        self.assertIn("`hl7.terminology.r4#7.6.0`: a smile entry (added in this PR)", body)
        self.assertIn("`hl7.fhir.r4.core#4.0.1`: provided by Smile", body)
        self.assertIn("`hl7.fhir.uv.ipa#1.1.0`: **not in the catalogue", body)
        # Two installed HL7 Terminology versions and no unversioned default:
        # the static check says so, for the person merging to decide.
        self.assertIn("hl7.terminology.r4: 2 versions are installed on aucore", body)
        self.assertIn("Close and reopen the PR", body)
        self.assertIn("Closing this PR declines nothing", body)
        self.assertNotIn("Not checked this run", body)
        self.assertEqual(result.title, "Add AU Base 7.0.0, AU Core 3.0.0, AU Core 3.1.0-ballot and "
                                       "HL7 Terminology 7.6.0 to the IG catalogue")

    def with_watch(self, watch: str):
        self.ws.close()
        self.ws = Workspace(CATALOGUE + "\nwatch:\n" + watch)

    def test_an_ignored_version_is_not_proposed_or_promoted(self):
        self.with_watch("  hl7.fhir.au.core: {ignore: [3.0.0]}\n  hl7.fhir.au.ps: {ignore: [1.1.0-draft]}\n")
        result = self.ws.run(registry(hl7_fhir_au_core={"3.0.0": {}, "3.0.1": {}},
                                      hl7_fhir_au_ps={"1.1.0-draft": {}}))
        self.assertEqual([c.entry_ref(a.entry) for a in result.plan.additions], ["hl7.fhir.au.core#3.0.1"])
        self.assertEqual(result.plan.promotions, [], "the staged source is kept")
        self.assertEqual(result.plan.ignored, ["hl7.fhir.au.core#3.0.0", "hl7.fhir.au.ps#1.1.0-draft"])
        self.assertIn("Skipped by `watch.<package>.ignore` in igs.yaml: `hl7.fhir.au.core#3.0.0`, "
                      "`hl7.fhir.au.ps#1.1.0-draft`.", result.body)
        ps = next(e for e in self.ws.data()["entries"] if c.entry_ref(e) == "hl7.fhir.au.ps#1.1.0-draft")
        self.assertIn("source", ps)

    def test_watch_targets_replace_the_copied_targets(self):
        self.with_watch("  hl7.terminology.r4: {targets: [tx-dev]}\n"
                        "  hl7.fhir.uv.xver-r5.r4: {targets: [smile, tx-dev]}\n")
        result = self.ws.run(registry(hl7_terminology_r4={"7.6.0": {}}, **{"hl7.fhir.uv.xver-r5.r4": {"0.2.0": {}}}))
        added = {c.entry_ref(a.entry): a.entry for a in result.plan.additions}
        self.assertEqual(added["hl7.terminology.r4#7.6.0"],
                         {"package": "hl7.terminology.r4", "version": "7.6.0", "sha256": PIN, "targets": ["tx-dev"]})
        self.assertEqual(added["hl7.fhir.uv.xver-r5.r4#0.2.0"]["smile"], {"install_mode": "STORE_ONLY"},
                         "smile settings still come from the newest entry")
        self.assertIn("- Targets: tx-dev (watch.targets in igs.yaml)", result.body)
        self.assertNotIn("2 versions are installed on aucore", result.body)

    def test_an_unwatched_package_is_not_read(self):
        self.with_watch("  hl7.terminology.r4: {enabled: false}\n")
        reg = registry(hl7_terminology_r4={"7.6.0": {}})
        result = self.ws.run(reg)
        self.assertFalse(result.changed)
        self.assertNotIn(f"{c.REGISTRY}/hl7.terminology.r4", reg.urls)
        self.assertIn("not watched: hl7.terminology.r4 (watch.enabled is false)", result.logs)

    def test_a_watch_entry_must_name_a_catalogue_package(self):
        data = c.load(CATALOGUE + "\nwatch:\n  hl7.fhir.au.nope: {enabled: false}\n")
        self.assertIn("watch: hl7.fhir.au.nope is not in packages", c.problems(data, seeded=[]))
        data = c.load(CATALOGUE + "\nwatch:\n  hl7.fhir.au.core: {}\n")
        self.assertTrue(any(p.startswith("schema: watch/hl7.fhir.au.core") for p in c.problems(data, seeded=[])))

    def test_a_dry_run_writes_nothing(self):
        result = self.ws.run(registry(hl7_fhir_au_core={"3.0.0": {}}), dry_run=True)
        self.assertTrue(result.changed)
        self.assertEqual(self.ws.catalogue.read_text(encoding="utf-8"), CATALOGUE)

    def test_a_package_the_registry_cannot_answer_for_is_skipped_and_listed(self):
        reg = registry(hl7_fhir_au_core={"3.0.0": {}})
        del reg.packages["hl7.fhir.au.ps"]  # a 404, as for a package staged before its first publication
        result = self.ws.run(reg)
        self.assertEqual([c.entry_ref(a.entry) for a in result.plan.additions], ["hl7.fhir.au.core#3.0.0"],
                         "the other packages are still checked")
        self.assertEqual(list(result.plan.skipped), ["hl7.fhir.au.ps"])
        self.assertIn("**Not checked this run**", result.body)
        self.assertIn("- `hl7.fhir.au.ps`: 404 ", result.body)
        summary = w.run_summary(result)
        self.assertIn("- add `hl7.fhir.au.core#3.0.0`", summary)
        self.assertIn("- `hl7.fhir.au.ps`: 404 ", summary)

    def test_a_registry_outage_for_every_package_fails_without_writing(self):
        with self.assertRaises(w.WatchError):
            self.ws.run(Registry({}))
        self.assertEqual(self.ws.catalogue.read_text(encoding="utf-8"), CATALOGUE)

    def test_the_real_catalogue_takes_an_addition_to_every_package(self):
        # Block and flow entries, comments and anchors as igs.yaml has them.
        text = c.CATALOGUE.read_text(encoding="utf-8")
        data = c.load(text)
        packages: dict[str, dict[str, dict]] = {}
        for e in data["entries"]:
            packages.setdefault(e["package"], {})[e["version"]] = {}
        for versions in packages.values():
            versions["99.0.0"] = {}
        p = w.plan(data, Registry(packages), log=lambda _: None)
        new_text = w.edit_text(text, data, p)  # raises if the text edit and the data disagree
        self.assertEqual(len(p.additions), len(packages))
        self.assertEqual(len(c.load(new_text)["entries"]), len(data["entries"]) + len(packages))
        def comments(t: str) -> list[str]:
            return [line for line in t.splitlines() if line.lstrip().startswith("#")]

        self.assertTrue(any(line.startswith(" ") for line in comments(text)), "indented comments are counted")
        self.assertEqual(comments(new_text), comments(text), "no comment lost, indented or not")


BRANCH = "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/connectathon/package.tgz"


class PinTests(unittest.TestCase):
    """ADR 0005, third amendment: the watcher pins what it adds, and moves a
    source entry to the registry only when the registry serves the pinned bytes."""

    def setUp(self):
        self.ws = Workspace()

    def tearDown(self):
        self.ws.close()

    def workspace(self, text: str) -> None:
        self.ws.close()
        self.ws = Workspace(text)

    def test_a_published_planned_version_without_a_pin_gains_one(self):
        self.workspace(CATALOGUE.replace(f"    version: 3.0.0-preview1\n    sha256: {PIN}\n",
                                         "    version: 3.0.0-preview1\n"))
        result = self.ws.run(registry())
        self.assertTrue(result.changed)
        self.assertEqual(result.plan.pins, {"hl7.fhir.au.core#3.0.0-preview1": PIN})
        self.assertIn(f"    version: 3.0.0-preview1\n    sha256: {PIN}\n", self.ws.catalogue.read_text())
        self.assertEqual(result.title, "Pin the sha256 of IG versions now on packages.fhir.org")
        self.assertIn("## sha256 added", result.body)

    def test_a_planned_source_version_with_other_bytes_on_the_registry_is_not_promoted(self):
        other = sha(tgz({"hl7.fhir.r4.core": "4.0.1"}))
        result = self.ws.run(registry(hl7_fhir_au_ps={"1.1.0-draft": {"hl7.fhir.r4.core": "4.0.1"}}))
        self.assertFalse(result.changed)
        self.assertEqual(result.plan.differs, {"hl7.fhir.au.ps#1.1.0-draft": other})
        self.assertEqual(self.ws.catalogue.read_text(encoding="utf-8"), CATALOGUE, "the entry keeps its source")
        self.assertTrue(any(line.startswith("differs: hl7.fhir.au.ps#1.1.0-draft") for line in result.logs))

    def test_a_source_entry_without_a_pin_is_not_promoted(self):
        # igs.schema.json requires a pin on an entry with a source; were one
        # missing, the registry's bytes would have nothing to match, and
        # promoting would pin whatever the registry serves.
        data = c.load(CATALOGUE)
        ps = next(e for e in data["entries"] if c.entry_ref(e) == "hl7.fhir.au.ps#1.1.0-draft")
        self.assertIn("source", ps)
        del ps["sha256"]
        logs: list[str] = []
        p = w.plan(data, registry(hl7_fhir_au_ps={"1.1.0-draft": {}}), log=logs.append)
        self.assertEqual(p.promotions, [])
        self.assertEqual(p.pins, {})
        self.assertEqual(p.differs, {"hl7.fhir.au.ps#1.1.0-draft": PIN})
        self.assertTrue(any("differs: hl7.fhir.au.ps#1.1.0-draft pins no sha256" in x for x in logs), logs)

    def branch_build(self, registry_body: bytes | None) -> tuple[Path, bytes]:
        """The workspace with an AU Core branch build vendored for smile; the
        registry has the version with registry_body (None: not at all)."""
        body = tgz({}, "hl7.fhir.au.core", "3.0.0-ci-build")
        line = (f"  - {{package: hl7.fhir.au.core, version: 3.0.0-ci-build, source: {BRANCH}, sha256: {sha(body)}, "
                "vendored_file: ig-packages/hl7.fhir.au.core-3.0.0-ci-build.tgz, targets: [smile]}\n")
        self.workspace(CATALOGUE.replace("      confirmed: 2026-12-01\n\n", "      confirmed: 2026-12-01\n" + line + "\n", 1))
        root = self.ws.catalogue.parent
        (root / "ig-packages").mkdir()
        vendored = root / "ig-packages" / "hl7.fhir.au.core-3.0.0-ci-build.tgz"
        vendored.write_bytes(body)
        served = registry()
        self.reg = served
        if registry_body is not None:
            served.packages["hl7.fhir.au.core"]["3.0.0-ci-build"] = {}

            def fetch(url: str) -> bytes:
                if url.endswith("/hl7.fhir.au.core/3.0.0-ci-build"):
                    return registry_body
                return served(url)
            self.reg = fetch
        return vendored, body

    def run_with_root(self):
        with mock.patch.object(c, "REPO_ROOT", self.ws.catalogue.parent):
            return self.ws.run(self.reg)

    def test_a_branch_build_the_registry_publishes_with_the_same_bytes_is_promoted(self):
        vendored, body = self.branch_build(registry_body=tgz({}, "hl7.fhir.au.core", "3.0.0-ci-build"))
        result = self.run_with_root()
        self.assertEqual([c.entry_ref(e) for e in result.plan.promotions], ["hl7.fhir.au.core#3.0.0-ci-build"])
        e = next(x for x in self.ws.data()["entries"] if x["version"] == "3.0.0-ci-build")
        self.assertNotIn("source", e)
        self.assertNotIn("vendored_file", e)
        self.assertEqual(e["sha256"], sha(body))
        self.assertFalse(vendored.exists(), "the committed package is deleted")
        self.assertIn("apply `smile/terraform` after the merge", result.body)

    def test_a_branch_build_published_with_other_bytes_stays_vendored(self):
        vendored, _ = self.branch_build(registry_body=tgz({"hl7.fhir.r4.core": "4.0.1"}, "hl7.fhir.au.core",
                                                          "3.0.0-ci-build"))
        result = self.run_with_root()
        self.assertEqual(result.plan.promotions, [])
        self.assertIn("hl7.fhir.au.core#3.0.0-ci-build", result.plan.differs)
        self.assertTrue(vendored.exists())

    def test_a_branch_build_is_neither_the_floor_nor_the_source_of_targets(self):
        self.branch_build(registry_body=None)
        self.ws.catalogue.write_text(self.ws.catalogue.read_text().replace("3.0.0-ci-build", "3.1.0-ci-build"))
        (self.ws.catalogue.parent / "ig-packages" / "hl7.fhir.au.core-3.0.0-ci-build.tgz").rename(
            self.ws.catalogue.parent / "ig-packages" / "hl7.fhir.au.core-3.1.0-ci-build.tgz")
        body = tgz({}, "hl7.fhir.au.core", "3.1.0-ci-build")
        self.ws.catalogue.write_text(re.sub(r"(3\.1\.0-ci-build, source: \S+, sha256: )[0-9a-f]+",
                                            lambda m: m[1] + sha(body), self.ws.catalogue.read_text()))
        (self.ws.catalogue.parent / "ig-packages" / "hl7.fhir.au.core-3.1.0-ci-build.tgz").write_bytes(body)
        self.reg = registry(hl7_fhir_au_core={"3.0.1": {}})
        result = self.run_with_root()
        added = [a.entry for a in result.plan.additions]
        self.assertEqual([e["version"] for e in added], ["3.0.1"], "3.1.0-ci-build is no release: 3.0.1 is new")
        self.assertEqual(added[0]["targets"], ["smile", "tx-dev", "inferno-dev", "inferno"],
                         "the targets of 3.0.0-preview1, not the branch build's")


class TextEditTests(unittest.TestCase):
    """edit_text against hand-made plans, for cases a watcher run cannot reach."""

    def test_two_packages_meeting_at_one_index_keep_their_places(self):
        # AU Base 6.0.0 is followed by AU Core 2.0.0: a newer AU Base and an
        # older AU Core both go between them, the AU Base one first.
        data = c.load(CATALOGUE)
        base = {"package": "hl7.fhir.au.base", "version": "7.0.0", "targets": ["tx-dev"]}
        core = {"package": "hl7.fhir.au.core", "version": "1.0.0", "targets": ["tx-dev"]}
        p = w.Plan(additions=[w.Addition(core, data["entries"][1]), w.Addition(base, data["entries"][0])])
        self.assertEqual(list(w.placements(data["entries"], p.additions)),
                         [(1, "hl7.fhir.au.base"), (1, "hl7.fhir.au.core")])
        new = c.load(w.edit_text(CATALOGUE, data, p))  # raises if the text and the data disagree
        self.assertEqual([c.entry_ref(e) for e in new["entries"][:4]],
                         ["hl7.fhir.au.base#6.0.0", "hl7.fhir.au.base#7.0.0", "hl7.fhir.au.core#1.0.0",
                          "hl7.fhir.au.core#2.0.0"])
        self.assertEqual(c.version_order_problems(new["entries"]), [])

    def test_a_new_package_at_the_end_follows_the_last_package_new_version(self):
        data = c.load(CATALOGUE)
        last = data["entries"][-1]
        newer = dict(last, version="0.2.0")
        added = {"package": "hl7.fhir.uv.ipa", "version": "1.1.0", "targets": ["tx-dev"]}
        p = w.Plan(additions=[w.Addition(added, {}), w.Addition(newer, last)],
                   new_packages={"hl7.fhir.uv.ipa": {"title": "IPA"}})
        new = c.load(w.edit_text(CATALOGUE, data, p))
        self.assertEqual([c.entry_ref(e) for e in new["entries"][-2:]],
                         ["hl7.fhir.uv.xver-r5.r4#0.2.0", "hl7.fhir.uv.ipa#1.1.0"])

    def test_package_ids_yaml_could_misread_are_written_as_text(self):
        # Ids the schema accepts whose parts are YAML words for booleans or null.
        data = c.load(CATALOGUE)
        for package in ("yes.no", "null.x", "true.false", "on.off", "y.n", "no.null"):
            with self.subTest(package=package):
                self.assertTrue(c.is_package_id(package))
                added = {"package": package, "version": "1.0.0", "sha256": PIN, "targets": ["tx-dev"]}
                p = w.Plan(additions=[w.Addition(added, {})], new_packages={package: {"title": "T"}})
                new = c.load(w.edit_text(CATALOGUE, data, p))
                self.assertEqual(new["packages"][package], {"title": "T"})
                self.assertEqual(new["entries"][-1]["package"], package)
                self.assertEqual(c.problems(new, seeded=[]), [])

    def test_a_key_yaml_would_misread_is_quoted(self):
        self.assertEqual(w.key("hl7.fhir.au.core"), "hl7.fhir.au.core")
        for word in ("yes", "null", "true", "1.5", "~"):
            with self.subTest(word=word):
                self.assertEqual(w.key(word), f'"{word}"')
                self.assertEqual(c.load(f"{w.key(word)}: x\n"), {word: "x"})


class DependencyLineTests(unittest.TestCase):
    """Names and versions from a package.json reach the PR body only when the
    schema accepts them."""

    def lines(self, dependencies: dict[str, str]) -> list[str]:
        data = c.load(CATALOGUE)
        entry = {"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]}
        return w.dependency_lines(entry, data, set(), lambda _: tgz(dependencies))

    def test_a_dependency_outside_the_schema_is_counted_not_written(self):
        out = self.lines({"hl7.fhir.r4.core": "4.0.1", "Not A Package\nsecond line": "1.0.0",
                          "hl7.fhir.au.base": "6.0.0 extra"})
        self.assertEqual(out[0], "  - `hl7.fhir.r4.core#4.0.1`: provided by Smile")
        self.assertEqual(len(out), 2, out)
        self.assertIn("2 declared dependencies are not a FHIR package id and version (not shown)", out[1])
        self.assertNotIn("second line", "\n".join(out))
        self.assertNotIn("extra", "\n".join(out))

    def test_every_line_is_one_line(self):
        out = self.lines({"a\nb": "1.0.0"})
        self.assertTrue(all("\n" not in line for line in out), out)

    def test_an_unreadable_package_gives_a_plain_reason(self):
        def fails(_):
            raise c.CatalogueError("bad `value`\nline two")
        data = c.load(CATALOGUE)
        entry = {"package": "hl7.fhir.au.core", "version": "3.0.0", "targets": ["smile"]}
        [line] = w.dependency_lines(entry, data, set(), fails)
        self.assertIn("(`bad ?value? line two`)", line)


class FreezeTests(unittest.TestCase):
    def test_a_run_inside_a_freeze_holds(self):
        ws = Workspace(freeze=("2026-12-04T17:00:00+11:00", "2026-12-11T17:00:00+11:00"))
        try:
            result = ws.run(registry(hl7_fhir_au_core={"3.0.0": {}}), now=dt.datetime(2026, 12, 8, 1, 0,
                                                                                    tzinfo=dt.timezone.utc))
            self.assertIsNotNone(result.held)
            self.assertFalse(result.changed)
            self.assertTrue(result.logs[0].startswith("held: inside the 2026-12-test freeze"))
            self.assertEqual(ws.catalogue.read_text(encoding="utf-8"), CATALOGUE)
        finally:
            ws.close()

    def test_a_run_after_the_freeze_goes_ahead(self):
        ws = Workspace(freeze=("2026-12-04T17:00:00+11:00", "2026-12-11T17:00:00+11:00"))
        try:
            # 06:01 UTC on 11 Dec is 17:01 AEDT, a minute after the freeze ends.
            result = ws.run(registry(hl7_fhir_au_core={"3.0.0": {}}), now=dt.datetime(2026, 12, 11, 6, 1,
                                                                                    tzinfo=dt.timezone.utc))
            self.assertIsNone(result.held)
            self.assertTrue(result.changed)
        finally:
            ws.close()

    def test_the_repository_manifests_parse(self):
        for event, start, end in w.freezes():
            self.assertLess(start, end, event)


if __name__ == "__main__":
    unittest.main()
