#!/usr/bin/env python3
"""Tests for scripts/ig_request.py. Run: python scripts/test_ig_request.py

No network: packages.fhir.org and the source hosts are served from memory, and
the Smile seed render is replaced by a recorder."""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import http.server
import io
import json
import re
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402
import ig_request as q  # noqa: E402

TODAY = dt.date(2026, 12, 14)
ISSUE_URL = "https://github.com/aehrc/sparked-server-configuration/issues/321"

CATALOGUE = """\
# yaml-language-server: $schema=igs.schema.json
# A comment that must survive.
schema_version: 1

packages:
  hl7.fhir.au.core: {title: AU Core, smile_file_stem: aucore}
  hl7.fhir.au.ps: {title: AU Patient Summary}

provided_by_smile:
  - {package: hl7.fhir.r4.core, version: 4.0.1}

entries:
  # ---------------------------------------------------------------- AU Core
  - {package: hl7.fhir.au.core, version: 2.0.0, sha256: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, targets: [smile, tx-dev]}
  # The default; this comment stays with it.
  - package: hl7.fhir.au.core
    version: 3.0.0-preview1
    sha256: bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
    targets: [smile, tx-dev, inferno-dev, inferno]
    unversioned_default: true

  # ---------------------------------------------------------------- AU PS
  - {package: hl7.fhir.au.ps, version: 1.0.0, sha256: cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc, targets: [tx-dev]}

# Trailing comment.
dependency_overrides: []
"""


def tgz(name: str, version: str, dependencies: dict[str, str] | None = None, title: str | None = None) -> bytes:
    manifest = {"name": name, "version": version, "dependencies": dependencies or {"hl7.fhir.r4.core": "4.0.1"}}
    if title is not None:
        manifest["title"] = title
    raw = io.BytesIO()
    with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:  # the same bytes each time
        with tarfile.open(fileobj=gz, mode="w") as tar:
            body = json.dumps(manifest).encode()
            info = tarfile.TarInfo("package/package.json")
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return raw.getvalue()


def sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


class Packages:
    """packages.fhir.org and source URLs from memory."""

    def __init__(self, registry: dict[str, list[str]] | None = None, sources: dict[str, bytes] | None = None,
                 titles: dict[str, str] | None = None):
        self.registry = registry if registry is not None else {
            "hl7.fhir.au.core": ["2.0.0", "2.1.0-draft", "3.0.0-preview1", "3.0.0"],
            "hl7.fhir.au.ps": ["1.0.0", "1.1.0-draft"],
            "hl7.fhir.uv.ipa": ["1.1.0"],
        }
        self.sources = sources or {}
        self.titles = titles or {"hl7.fhir.uv.ipa": "International Patient Access"}
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if url in self.sources:
            return self.sources[url]
        if not url.startswith(c.REGISTRY + "/"):
            raise urllib.error.URLError(f"no such host in the test: {url}")
        path = url.removeprefix(c.REGISTRY + "/").split("/")
        if path[0] not in self.registry:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if len(path) == 1:
            return json.dumps({"name": path[0], "versions": {v: {} for v in self.registry[path[0]]}}).encode()
        if path[1] not in self.registry[path[0]]:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return tgz(path[0], path[1], title=self.titles.get(path[0]))


class SeedRecorder:
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, data: dict, files: dict):
        self.calls.append(data)
        self.files = files
        return {q.smile_seed.PACKAGES / "package-x.json": "{}\n"}, ["aucore seeds package-x.json"]


def request(**fields) -> q.Request:
    raw = {"issue": 321, "issue_url": ISSUE_URL, "package": "hl7.fhir.au.core", "version": "2.1.0-draft",
           "targets": ["tx-dev"], "unversioned_default": False, "source": "", "planned": ""}
    raw.update(fields)
    return q.parse_request(raw)


def build(req: q.Request, text: str = CATALOGUE, packages: Packages | None = None, seed=None) -> q.Change:
    return q.build(req, text, fetch=packages or Packages(), seed_render=seed or SeedRecorder(), today=TODAY,
                   seeded=[])


def refusal(fn, *args, **kw) -> list[str]:
    with Raises() as ctx:
        fn(*args, **kw)
    return ctx.exception.reasons


class Raises:
    """assertRaises(RequestError) usable outside a TestCase method."""

    def __enter__(self):
        return self

    def __exit__(self, kind, value, tb):
        if kind is not q.RequestError:
            raise AssertionError(f"expected RequestError, got {kind.__name__ if kind else 'no exception'}: {value}")
        self.exception = value
        return True


class ParseTests(unittest.TestCase):
    def test_targets_follow_the_schema_order(self):
        self.assertEqual(request(targets=["inferno", "tx-dev", "smile"]).targets, ["smile", "tx-dev", "inferno"])

    def test_an_unknown_target_is_refused(self):
        reasons = refusal(request, targets=["tx-dev", "hapi"])
        self.assertTrue(any("Unknown target hapi" in r for r in reasons), reasons)

    def test_no_target_is_refused(self):
        self.assertIn("Tick at least one target", refusal(request, targets=[]))

    def test_a_package_id_and_version_follow_the_schema(self):
        reasons = refusal(request, package="HL7.FHIR.AU.CORE", version="3.0")
        self.assertEqual(len(reasons), 2, reasons)

    def test_the_unversioned_default_needs_the_smile_target(self):
        reasons = refusal(request, unversioned_default=True, targets=["tx-dev"])
        self.assertTrue(any("smile target" in r for r in reasons), reasons)

    def test_a_planned_date_must_be_a_date(self):
        self.assertTrue(refusal(request, planned="2026-02-30"))
        self.assertTrue(refusal(request, planned="next week"))

    def test_long_values_are_clipped_in_the_reasons(self):
        reasons = refusal(request, package="x" * 5000)
        self.assertLess(max(len(r) for r in reasons), 400)


class SourcePolicyTests(unittest.TestCase):
    def test_the_feeder_hosts_over_https_are_accepted(self):
        for url in ("https://packages.fhir.org/hl7.fhir.au.ps/1.1.0-draft",
                    "https://packages2.fhir.org/packages/hl7.fhir.au.ps/1.1.0-draft",
                    "https://hl7.org.au/fhir/ps/0.4.0-draft/package.tgz",
                    "https://HL7.org.au/fhir/ps/0.4.0-draft/package.tgz"):
            self.assertIsNone(q.source_problem(url), url)
            request(source=url, version="0.4.0-draft")

    def test_other_hosts_schemes_ports_and_credentials_are_refused(self):
        for url in ("https://build.fhir.org/ig/x/package.tgz", "https://staging.hl7.org.au/x.tgz",
                    "https://build.fhir.org/ig/HL7/fhir-ips/branches/master/package.tgz",
                    "https://hl7.org.au.example.com/x.tgz", "http://hl7.org.au/x.tgz",
                    "https://hl7.org.au:8443/x.tgz", "https://user:pw@hl7.org.au/x.tgz",
                    "https://hl7.org.au/x .tgz", "ftp://hl7.org.au/x.tgz", "hl7.org.au/x.tgz"):
            self.assertIsNotNone(q.source_problem(url), url)
            self.assertTrue(refusal(request, source=url), url)

    def test_markdown_and_mention_characters_are_refused(self):
        for url in ("https://hl7.org.au/x`y.tgz", "https://hl7.org.au/@someone/x.tgz",
                    "https://hl7.org.au/x.tgz#1", 'https://hl7.org.au/x".tgz'):
            self.assertTrue(refusal(request, source=url), url)

    def test_a_redirect_off_the_list_is_refused(self):
        handler = q._SourceRedirects()
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(None, None, 302, "Found", {}, "https://example.org/x.tgz")

    def test_source_get_refuses_before_any_request(self):
        with self.assertRaises(urllib.error.URLError):
            q.source_get("https://example.org/x.tgz")


class BuildTests(unittest.TestCase):
    def test_a_registry_version_goes_beside_its_package_in_version_order(self):
        seed = SeedRecorder()
        change = build(request(version="2.1.0-draft", targets=["tx-dev"]), seed=seed)
        lines = change.text.splitlines()
        self.assertIn("# A comment that must survive.", change.text)
        self.assertIn("# Trailing comment.", change.text)
        pin = change.entry["sha256"]
        new = lines.index(f"  - {{package: hl7.fhir.au.core, version: 2.1.0-draft, sha256: {pin}, targets: [tx-dev]}}")
        self.assertEqual(lines[new - 1],
                         "  - {package: hl7.fhir.au.core, version: 2.0.0, sha256: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, targets: [smile, tx-dev]}")
        self.assertEqual(lines[new + 1], "  # The default; this comment stays with it.")
        self.assertEqual([e["version"] for e in change.data["entries"] if e["package"] == "hl7.fhir.au.core"],
                         ["2.0.0", "2.1.0-draft", "3.0.0-preview1"])
        self.assertEqual(json.loads(change.rendered)["entries"], change.data["entries"])
        self.assertEqual(seed.calls, [], "no smile target, no seed render")
        self.assertEqual(q.changed_paths(change), ["igs.yaml", "igs.json"])

    def test_a_newest_version_goes_after_the_last(self):
        change = build(request(package="hl7.fhir.au.ps", version="1.1.0-draft", targets=["tx-dev"]))
        self.assertEqual(change.data["entries"][-1]["version"], "1.1.0-draft")

    def test_the_smile_target_renders_the_seed(self):
        seed = SeedRecorder()
        change = build(request(version="3.0.0", targets=["smile", "tx-dev"], unversioned_default=True), seed=seed)
        self.assertEqual(len(seed.calls), 1)
        self.assertIn("hl7.fhir.au.core#3.0.0", {c.entry_ref(e) for e in seed.calls[0]["entries"]})
        self.assertEqual(change.seed_changes, ["aucore seeds package-x.json"])
        self.assertEqual(q.changed_paths(change),
                         ["igs.yaml", "igs.json", str(q.smile_seed.PACKAGES / "package-x.json")])

    def test_the_unversioned_default_moves_to_the_new_entry(self):
        change = build(request(version="3.0.0", targets=["smile", "tx-dev"], unversioned_default=True))
        defaults = [e["version"] for e in change.data["entries"] if e.get("unversioned_default")]
        self.assertEqual(defaults, ["3.0.0"])
        self.assertIn("# The default; this comment stays with it.", change.text)
        self.assertNotIn("    unversioned_default: true\n", change.text)

    def test_a_second_installed_smile_version_without_a_default_is_refused(self):
        text = CATALOGUE.replace("    unversioned_default: true\n", "").replace(
            "targets: [smile, tx-dev, inferno-dev, inferno]", "targets: [tx-dev, inferno-dev, inferno]")
        reasons = refusal(build, request(version="3.0.0", targets=["smile"]), text)
        self.assertTrue(any("unversioned_default" in r for r in reasons), reasons)

    def test_a_version_already_in_the_catalogue_is_refused(self):
        reasons = refusal(build, request(version="3.0.0-preview1", targets=["tx-dev"]))
        self.assertTrue(any("already in igs.yaml" in r for r in reasons), reasons)

    def test_a_version_not_on_the_registry_is_refused(self):
        reasons = refusal(build, request(version="9.0.0", targets=["tx-dev"]))
        self.assertTrue(any("not on packages.fhir.org" in r for r in reasons), reasons)

    def test_a_planned_version_not_published_yet_is_added_with_its_date(self):
        change = build(request(version="9.0.0", targets=["tx-dev"], planned="2027-01-31"))
        entry = change.entry
        self.assertEqual(entry["planned"], {"expected": "2027-01-31", "source": ISSUE_URL, "confirmed": "2026-12-14"})
        self.assertFalse(change.published)

    def test_a_planned_date_gone_by_is_refused(self):
        self.assertTrue(refusal(build, request(version="9.0.0", targets=["tx-dev"], planned="2026-12-01")))

    def test_a_source_package_is_read_from_its_url(self):
        url = "https://hl7.org.au/fhir/ps/1.2.0-ballot/package.tgz"
        packages = Packages(sources={url: tgz("hl7.fhir.au.ps", "1.2.0-ballot")})
        change = build(request(package="hl7.fhir.au.ps", version="1.2.0-ballot", targets=["tx-dev"], source=url),
                       packages=packages)
        self.assertEqual(change.entry["source"], url)
        self.assertIn(url, packages.urls)
        self.assertTrue(all(not u.startswith(c.REGISTRY) for u in packages.urls), "the registry is not asked")

    def test_a_source_package_must_be_the_one_requested(self):
        url = "https://hl7.org.au/fhir/ps/1.2.0-ballot/package.tgz"
        packages = Packages(sources={url: tgz("hl7.fhir.au.ps", "1.1.0-draft")})
        reasons = refusal(build, request(package="hl7.fhir.au.ps", version="1.2.0-ballot", targets=["tx-dev"],
                                         source=url), packages=packages)
        self.assertTrue(any("not the hl7.fhir.au.ps#1.2.0-ballot requested" in r for r in reasons), reasons)

    def test_a_source_on_hl7_org_au_must_name_the_version(self):
        reasons = refusal(request, package="hl7.fhir.au.ps", version="1.2.0-ballot", targets=["tx-dev"],
                          source="https://hl7.org.au/fhir/ps/package.tgz")
        self.assertTrue(any("does not name version 1.2.0-ballot as a path segment" in r for r in reasons), reasons)

    def test_a_source_entry_cannot_target_inferno(self):
        url = "https://hl7.org.au/fhir/ps/1.2.0-ballot/package.tgz"
        reasons = refusal(request, package="hl7.fhir.au.ps", version="1.2.0-ballot", targets=["inferno"], source=url)
        self.assertTrue(any("cannot target inferno" in r for r in reasons), reasons)

    def test_a_package_new_to_the_catalogue_is_named_from_its_package_json(self):
        seed = SeedRecorder()
        change = build(request(package="hl7.fhir.uv.ipa", version="1.1.0", targets=["smile"]), seed=seed)
        self.assertEqual(change.data["packages"]["hl7.fhir.uv.ipa"],
                         {"title": "International Patient Access", "smile_file_stem": "uv-ipa"})
        self.assertIn("  hl7.fhir.uv.ipa: {title: International Patient Access, smile_file_stem: uv-ipa}\n",
                      change.text)
        self.assertEqual(c.entry_ref(change.data["entries"][-1]), "hl7.fhir.uv.ipa#1.1.0")
        self.assertEqual(len(seed.calls), 1)

    def test_a_package_json_title_with_markup_is_not_used(self):
        packages = Packages(titles={"hl7.fhir.uv.ipa": "IPA [link](https://example.org) @someone"})
        change = build(request(package="hl7.fhir.uv.ipa", version="1.1.0", targets=["tx-dev"]), packages=packages)
        self.assertEqual(change.data["packages"]["hl7.fhir.uv.ipa"], {"title": "hl7.fhir.uv.ipa"})

    def test_a_title_with_a_comma_is_quoted_and_reads_back(self):
        packages = Packages(titles={"hl7.fhir.uv.ipa": "FHIR IG, International Patient Access"})
        change = build(request(package="hl7.fhir.uv.ipa", version="1.1.0", targets=["tx-dev"]), packages=packages)
        self.assertEqual(change.data["packages"]["hl7.fhir.uv.ipa"]["title"], "FHIR IG, International Patient Access")
        self.assertIn('{title: "FHIR IG, International Patient Access"}', change.text)

    def test_a_title_with_a_colon_or_slash_is_not_used(self):
        for title in ("FHIR IG: International Patient Access", "IPA see https www.example.org/ipa"):
            with self.subTest(title=title):
                packages = Packages(titles={"hl7.fhir.uv.ipa": title})
                change = build(request(package="hl7.fhir.uv.ipa", version="1.1.0", targets=["tx-dev"]),
                               packages=packages)
                self.assertEqual(change.data["packages"]["hl7.fhir.uv.ipa"], {"title": "hl7.fhir.uv.ipa"})

    def test_a_new_package_is_named_by_its_id_in_the_pr_title(self):
        change = build(request(package="hl7.fhir.uv.ipa", version="1.1.0", targets=["tx-dev"]))
        self.assertEqual(change.data["packages"]["hl7.fhir.uv.ipa"]["title"], "International Patient Access")
        self.assertEqual(q.pr_title(change), "Add hl7.fhir.uv.ipa 1.1.0 to the IG catalogue")
        body = q.pr_body(change, q.changed_paths(change), Packages())
        self.assertIn("its title (`International Patient Access`) comes from its package.json", body)

    def test_a_known_package_is_named_by_its_catalogue_title(self):
        change = build(request(version="2.1.0-draft", targets=["tx-dev"]))
        self.assertEqual(q.pr_title(change), "Add AU Core 2.1.0-draft to the IG catalogue")

    def test_a_package_json_name_outside_the_schema_is_not_echoed(self):
        url = "https://hl7.org.au/fhir/ps/1.2.0-ballot/package.tgz"
        packages = Packages(sources={url: tgz("Not An Id", "1.2.0-ballot")})
        reasons = refusal(build, request(package="hl7.fhir.au.ps", version="1.2.0-ballot", targets=["tx-dev"],
                                         source=url), packages=packages)
        self.assertTrue(any("does not name a FHIR package id and version" in r for r in reasons), reasons)
        self.assertFalse(any("Not An Id" in r for r in reasons), reasons)

    def test_a_package_json_over_the_cap_is_refused(self):
        url = "https://hl7.org.au/fhir/ps/1.2.0-ballot/package.tgz"
        big = tgz("hl7.fhir.au.ps", "1.2.0-ballot", title="T" * (c.MAX_MANIFEST_BYTES + 1))
        reasons = refusal(build, request(package="hl7.fhir.au.ps", version="1.2.0-ballot", targets=["tx-dev"],
                                         source=url), packages=Packages(sources={url: big}))
        self.assertTrue(any("larger than" in r for r in reasons), reasons)

    def test_a_package_without_a_manifest_is_refused(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            info = tarfile.TarInfo("package/other.json")
            info.size = 2
            tar.addfile(info, io.BytesIO(b"{}"))
        with self.assertRaises(c.CatalogueError):
            c.package_manifest(buf.getvalue())

    def test_a_seed_that_does_not_render_is_refused(self):
        def fails(*_):
            raise q.smile_seed.SeedError("cannot be placed")
        self.assertTrue(refusal(build, request(version="3.0.0", targets=["smile"], unversioned_default=True),
                                seed=fails))


BRANCH = "https://build.fhir.org/ig/hl7au/au-fhir-core/branches/connectathon/package.tgz"


class Response:
    """A urlopen response from memory, read in chunks."""

    def __init__(self, body: bytes, length: str | None = None):
        self.stream = io.BytesIO(body)
        self.headers = {"Content-Length": length} if length is not None else {}
        self.reads = 0

    def read(self, n=-1):
        self.reads += 1
        return self.stream.read(n)


class PinAndVendorTests(unittest.TestCase):
    """ADR 0005, third amendment: form 01 pins every package it reads and
    vendors a branch build, for smile only."""

    def branch(self, **fields) -> q.Change:
        body = tgz("hl7.fhir.au.core", "3.0.0-ci-build")
        self.body = body
        self.seed = SeedRecorder()
        fields = {"version": "3.0.0-ci-build", "targets": ["smile"], "source": BRANCH, **fields}
        return build(request(**fields), packages=Packages(sources={BRANCH: body}), seed=self.seed)

    def test_a_registry_version_is_pinned_to_the_bytes_read(self):
        change = build(request(version="2.1.0-draft", targets=["tx-dev"]))
        self.assertEqual(change.entry["sha256"], sha(tgz("hl7.fhir.au.core", "2.1.0-draft")))
        self.assertNotIn("vendored_file", change.entry)
        self.assertEqual(change.files, {})

    def test_an_hl7_org_au_source_is_pinned_not_vendored(self):
        url = "https://hl7.org.au/fhir/ps/1.2.0-ballot/package.tgz"
        body = tgz("hl7.fhir.au.ps", "1.2.0-ballot")
        change = build(request(package="hl7.fhir.au.ps", version="1.2.0-ballot", targets=["tx-dev"], source=url),
                       packages=Packages(sources={url: body}))
        self.assertEqual(change.entry["sha256"], sha(body))
        self.assertNotIn("vendored_file", change.entry)

    def test_a_planned_version_not_published_has_no_pin_yet(self):
        change = build(request(version="9.0.0", targets=["tx-dev"], planned="2027-01-31"))
        self.assertNotIn("sha256", change.entry)

    def test_a_branch_build_is_vendored_with_its_pin(self):
        change = self.branch()
        rel = "ig-packages/hl7.fhir.au.core-3.0.0-ci-build.tgz"
        self.assertEqual(list(change.entry)[:5], ["package", "version", "source", "sha256", "vendored_file"])
        self.assertEqual(change.entry["sha256"], sha(self.body))
        self.assertEqual(change.entry["vendored_file"], rel)
        self.assertEqual(change.files, {rel: self.body})
        self.assertEqual(self.seed.files, {rel: self.body}, "the seed render sees the file before it is written")
        self.assertIn(rel, q.changed_paths(change))
        self.assertEqual(c.problems(change.data, seeded=[], files=change.files), [])
        body = q.pr_body(change, q.changed_paths(change), Packages(sources={BRANCH: self.body}))
        self.assertIn(f"- sha256: `{sha(self.body)}`", body)
        self.assertIn(f"- Vendored: `{rel}`, committed in this PR", body)
        self.assertIn("**Apply `smile/terraform` from this branch before merging.**", body)
        with tempfile.TemporaryDirectory() as tmp:
            q.write(change, Path(tmp))
            self.assertEqual((Path(tmp) / rel).read_bytes(), self.body)

    def test_the_note_on_a_later_build_matches_the_refusal(self):
        # The note says what happens to a later build of the vendored version:
        # a new request for it is refused, as for any version igs.yaml holds.
        change = self.branch()
        note = next(n for n in change.notes if n.startswith("The package is vendored"))
        self.assertIn("is not taken by a new request, which refuses a version igs.yaml holds", note)
        with mock.patch.object(c, "vendored_bytes", lambda e, files=None: self.body):
            reasons = refusal(build, request(version="3.0.0-ci-build", targets=["smile"], source=BRANCH),
                              text=change.text, packages=Packages(sources={BRANCH: self.body}))
        self.assertTrue(any("is already in igs.yaml" in r for r in reasons), reasons)

    def test_a_branch_build_may_not_target_tx_dev(self):
        reasons = refusal(request, version="3.0.0-ci-build", targets=["smile", "tx-dev"], source=BRANCH)
        self.assertTrue(any("A branch build may target smile only, not tx-dev" in r for r in reasons), reasons)
        reasons = refusal(request, version="3.0.0-ci-build", targets=["tx-dev"], source=BRANCH)
        self.assertTrue(any("not tx-dev" in r for r in reasons), reasons)

    def test_only_hl7au_branch_builds_are_accepted(self):
        for url in (BRANCH.replace("/hl7au/", "/HL7/"), BRANCH.replace("/hl7au/", "/someone/")):
            reasons = refusal(request, version="3.0.0-ci-build", targets=["smile"], source=url)
            self.assertTrue(any("only branch builds of hl7au are accepted" in r for r in reasons), reasons)

    def test_staging_is_refused_with_the_https_copies_named(self):
        for url in ("http://staging.hl7.org.au/fhir/ps/1.1.0-draft/package.tgz",
                    "https://staging.hl7.org.au/fhir/ps/1.1.0-draft/package.tgz"):
            reasons = refusal(request, package="hl7.fhir.au.ps", version="1.2.0-ballot", targets=["smile"],
                              source=url)
            self.assertTrue(any("serves plain http only" in r and "https://hl7.org.au/fhir/" in r
                                and "packages.fhir.org" in r for r in reasons), reasons)

    def test_a_branch_build_is_not_redirected_off_its_host(self):
        handler = q._SourceRedirects()
        req = urllib.request.Request(BRANCH)
        with self.assertRaisesRegex(urllib.error.URLError, "leaves build.fhir.org"):
            handler.redirect_request(req, None, 302, "Found", {}, "https://hl7.org.au/fhir/ps/package.tgz")
        with self.assertRaisesRegex(urllib.error.URLError, "branch build URL"):
            handler.redirect_request(req, None, 302, "Found", {}, "https://build.fhir.org/ig/hl7au/x/package.tgz")
        # Not to another branch or repository either: the entry records the URL requested.
        moved = BRANCH.replace("connectathon", "connectathon-2")
        with self.assertRaisesRegex(urllib.error.URLError, "never by a redirect"):
            handler.redirect_request(req, None, 302, "Found", {}, moved)

    def test_no_redirect_leads_onto_a_branch_build(self):
        # The size cap and the vendoring follow the URL requested, so a redirect
        # from an allowed host onto build.fhir.org would bring in an unvendored
        # branch build under the 200 MiB cap.
        handler = q._SourceRedirects()
        for start in ("https://hl7.org.au/fhir/core/3.0.0/package.tgz",
                      "https://packages.fhir.org/hl7.fhir.au.core/3.0.0"):
            req = urllib.request.Request(start)
            with self.assertRaisesRegex(urllib.error.URLError, "never by a redirect"):
                handler.redirect_request(req, None, 302, "Found", {}, BRANCH)
        req = urllib.request.Request("https://packages.fhir.org/hl7.fhir.au.core/3.0.0")
        moved = "https://packages2.fhir.org/packages/hl7.fhir.au.core/3.0.0"
        self.assertEqual(handler.redirect_request(req, None, 302, "Found", {}, moved).full_url, moved)

    def test_a_download_past_the_cap_is_refused_as_it_streams(self):
        resp = Response(b"x" * (q.CHUNK * 3))
        with self.assertRaisesRegex(c.CatalogueError, "larger than"):
            q.read_capped(resp, q.CHUNK * 2)
        self.assertLessEqual(resp.reads, 3, "stops reading once past the cap")
        self.assertEqual(q.read_capped(Response(b"x" * 10), 10), b"x" * 10)

    def test_an_announced_length_past_the_cap_is_refused_before_reading(self):
        resp = Response(b"x", length=str(c.VENDOR_MAX_BYTES + 1))
        with self.assertRaisesRegex(c.CatalogueError, "Content-Length"):
            q.read_capped(resp, c.VENDOR_MAX_BYTES)
        self.assertEqual(resp.reads, 0)

    def test_a_download_that_takes_too_long_is_refused(self):
        clock = iter([0.0, 1.0, q.DOWNLOAD_SECONDS + 1])
        with mock.patch.object(q.time, "monotonic", lambda: next(clock)):
            with self.assertRaisesRegex(c.CatalogueError, "took longer than"):
                q.read_capped(Response(b"x" * (q.CHUNK * 3)), c.VENDOR_MAX_BYTES)

    def test_a_server_that_sends_a_byte_at_a_time_is_stopped_at_the_deadline(self):
        # A real socket: a read of a whole chunk would wait for the chunk (or
        # the end), however slowly it arrives, before the clock is looked at.
        class Drip(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                try:
                    for _ in range(100):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Drip)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        start = time.monotonic()
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=10) as resp:
            with self.assertRaisesRegex(c.CatalogueError, "took longer than 0.3 seconds"):
                q.read_capped(resp, c.VENDOR_MAX_BYTES, seconds=0.3)
        self.assertLess(time.monotonic() - start, 2.0, "the 5 second drip was not read to its end")

    def test_a_branch_build_over_the_vendoring_cap_is_refused(self):
        big = tgz("hl7.fhir.au.core", "3.0.0-ci-build")
        with mock.patch.object(c, "VENDOR_MAX_BYTES", len(big) - 1):
            reasons = refusal(build, request(version="3.0.0-ci-build", targets=["smile"], source=BRANCH),
                              packages=Packages(sources={BRANCH: big}))
        self.assertTrue(any("the most a vendored package may be" in r for r in reasons), reasons)


class FetchTests(unittest.TestCase):
    """package_get sends the request's source through source_get, even on
    packages.fhir.org, so the redirect policy applies to it."""

    def setUp(self):
        self.calls: list[tuple[str, str]] = []
        self.saved = q.source_get, c.http_get
        q.source_get = lambda url, limit=c.MAX_PACKAGE_BYTES: self.calls.append(("source_get", url)) or b"x"
        c.http_get = lambda url: self.calls.append(("http_get", url)) or b"x"

    def tearDown(self):
        q.source_get, c.http_get = self.saved

    def test_a_branch_build_is_read_with_the_vendoring_cap(self):
        limits = []
        q.source_get = lambda url, limit=c.MAX_PACKAGE_BYTES: limits.append((url, limit)) or b"x"
        q.package_get(BRANCH)(BRANCH)
        q.package_get("https://hl7.org.au/fhir/ps/package.tgz")("https://hl7.org.au/fhir/ps/package.tgz")
        self.assertEqual(limits, [(BRANCH, c.VENDOR_MAX_BYTES),
                                  ("https://hl7.org.au/fhir/ps/package.tgz", c.MAX_PACKAGE_BYTES)])

    def test_a_registry_source_goes_through_the_source_policy(self):
        source = "https://packages.fhir.org/hl7.fhir.au.ps/1.1.0-draft"
        get = q.package_get(source)
        get(source)
        get(source)
        get("https://packages.fhir.org/hl7.fhir.au.ps")
        get("https://hl7.org.au/fhir/ps/package.tgz")
        self.assertEqual(self.calls, [("source_get", source), ("http_get", "https://packages.fhir.org/hl7.fhir.au.ps"),
                                      ("source_get", "https://hl7.org.au/fhir/ps/package.tgz")])


class OutputTests(unittest.TestCase):
    def test_the_pr_body_names_the_issue_first(self):
        change = build(request(version="2.1.0-draft", targets=["tx-dev"]))
        body = q.pr_body(change, q.changed_paths(change), Packages())
        # pr-merged.yml takes the first "#<number>" in the body as the issue.
        self.assertEqual(re.search(r"#(\d+)", body)[1], "321")
        self.assertIn("`igs.json`", body)

    def test_write_writes_the_catalogue_the_rendering_and_the_seed(self):
        change = build(request(version="3.0.0", targets=["smile"], unversioned_default=True))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = q.write(change, root)
            self.assertEqual((root / "igs.yaml").read_text(encoding="utf-8"), change.text)
            self.assertEqual((root / "igs.json").read_text(encoding="utf-8"), change.rendered)
            self.assertTrue((root / q.smile_seed.PACKAGES / "package-x.json").is_file())
            self.assertEqual(paths, q.changed_paths(change))


class FormTests(unittest.TestCase):
    """The issue form offers the schema's targets and the labels readIgRequest reads."""

    def test_the_form_matches_the_schema_and_the_reader(self):
        form = yaml.safe_load((c.REPO_ROOT / ".github/ISSUE_TEMPLATE/01-ig-release-request.yml").read_text())
        fields = {f["attributes"]["label"]: f for f in form["body"] if f["type"] != "markdown"}
        self.assertEqual(set(fields), {"Package ID", "Version", "Targets", "Unversioned default on aucore",
                                       "Package source URL", "Planned publication date", "Notes"})
        offered = [o["label"].split(" ")[0] for o in fields["Targets"]["attributes"]["options"]]
        schema = json.loads(c.SCHEMA.read_text())
        self.assertEqual(offered, schema["$defs"]["target"]["enum"])
        reader = (c.REPO_ROOT / "scripts/issue_field_checks.js").read_text()
        for label in fields:
            if label != "Notes":
                self.assertIn(f"'{label}'", reader, label)

    def test_the_real_catalogue_takes_a_request(self):
        """Against main's igs.yaml: an older AU Base version for tx-dev only."""
        text = c.CATALOGUE.read_text(encoding="utf-8")
        packages = Packages(registry={"hl7.fhir.au.base": ["5.0.0"]})
        change = q.build(request(package="hl7.fhir.au.base", version="5.0.0", targets=["tx-dev"]), text,
                         fetch=packages, seed_render=SeedRecorder(), today=TODAY)
        refs = [c.entry_ref(e) for e in change.data["entries"] if e["package"] == "hl7.fhir.au.base"]
        self.assertEqual(refs.index("hl7.fhir.au.base#5.0.0") + 1, refs.index("hl7.fhir.au.base#5.1.0-preview"))
        self.assertEqual(c.problems(change.data), [])


if __name__ == "__main__":
    unittest.main()
