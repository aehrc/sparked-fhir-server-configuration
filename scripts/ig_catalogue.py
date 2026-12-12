#!/usr/bin/env python3
"""Check and render the IG catalogue, igs.yaml (ADR 0005).

igs.yaml is the one place that says which package versions Sparked wants on
which targets. This script validates it against igs.schema.json, applies the
rules that span entries, renders igs.json (the same data as JSON, for readers
with no YAML parser, such as aehrc/sparked-status), checks each smile entry's
declared dependencies against packages.fhir.org, and lists the entries a
change adds, as IG Release Tracking issues.

Usage:
  python scripts/ig_catalogue.py                   # render igs.json
  python scripts/ig_catalogue.py --check           # CI: schema, rules, igs.json in step
  python scripts/ig_catalogue.py --check-deps      # CI: declared dependencies (network)
  python scripts/ig_catalogue.py --tracking-issues OLD.yaml --commit SHA
                                                   # JSON list of issues for entries
                                                   # igs.yaml adds over OLD.yaml

Dependencies: PyYAML and jsonschema (events/requirements.txt).
"""

from __future__ import annotations

import argparse
import datetime as dt
import difflib
import functools
import gzip
import hashlib
import io
import json
import posixpath
import re
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Callable

import jsonschema
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CATALOGUE = REPO_ROOT / "igs.yaml"
RENDERED = REPO_ROOT / "igs.json"
SCHEMA = REPO_ROOT / "igs.schema.json"
EVENTS_DIR = REPO_ROOT / "events"
TRACKING_TEMPLATE = REPO_ROOT / ".github" / "ISSUE_TEMPLATE" / "07-ig-release-tracking.md"
MODULE_CONFIG = REPO_ROOT / "smile" / "module-config" / "simplified-multinode.yaml"
PACKAGES_DIR = REPO_ROOT / "smile" / "module-config" / "packages"
SMILE_NODE = "aucore"
SEED_PREFIX = "classpath:/config_seeding/"

REGISTRY = "https://packages.fhir.org"
# The hosts a catalogue package's source may be on: the FHIR package registry
# and HL7 Australia's site (the same list as aehrc/fhir-ig-feeder's
# catalogue.SourceHosts), and build.fhir.org for a branch build (below).
SOURCE_HOSTS = ("packages.fhir.org", "packages2.fhir.org", "hl7.org.au")
# The hosts a smile.package_url may be on: SOURCE_HOSTS, and hl7.org, where HL7
# International publishes each version of an IG at its own path (IPS 2.0.1's
# copy). Only Smile reads smile.package_url, so the list is wider than the
# feeder's; a branch build is never named there, because it is vendored.
SMILE_PACKAGE_HOSTS = SOURCE_HOSTS + ("hl7.org",)
# Hosts that publish every version of an IG at its own path and also serve the
# current build at an unversioned one, which changes: a URL there must name the
# entry's version as a whole path segment.
VERSIONED_PATH_HOSTS = ("hl7.org", "hl7.org.au")
# Hosts refused by name, with what to use instead.
REFUSED_HOSTS = {
    "staging.hl7.org.au": "serves plain http only, so a package there cannot be read over https; give the https "
                          "copy on hl7.org.au (https://hl7.org.au/fhir/...) or on packages.fhir.org once published",
}
# A branch build: the package the IG auto-builder publishes for one branch of a
# GitHub repository. The host replaces it on every push and removes it with the
# branch, so it is mutable: the entry carries the package itself (vendored_file)
# and its sha256, and no target reads the URL (ADR 0005, third amendment). Only
# the GitHub organisations in BRANCH_BUILD_ORGS, and only the smile target.
BRANCH_BUILD_HOST = "build.fhir.org"
BRANCH_BUILD_ORGS = ("hl7au",)
BRANCH_BUILD_TARGETS = ("smile",)
BRANCH_BUILD = re.compile(
    r"https://build\.fhir\.org/ig/(?P<org>[A-Za-z0-9-]+)/(?P<repo>[A-Za-z0-9_-][A-Za-z0-9._-]*)"
    r"/branches/(?P<branch>[A-Za-z0-9_-][A-Za-z0-9._-]*)/package\.tgz")
# Where vendored packages are committed, one per entry: ig-packages/<package>-<version>.tgz.
VENDOR_DIR = "ig-packages"
# The largest vendored package: the packages seen so far are 0.5 to 2 MB.
VENDOR_MAX_BYTES = 20 * 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}")
# Where aucore's copyFiles puts a vendored package, which its seed installs
# with a file: packageUrl (scripts/smile_seed.py renders both).
SMILE_CUSTOMERLIB = "/home/smile/smilecdr/customerlib"
INFERNO_TARGETS = {"inferno-dev", "inferno"}
# Targets that pull their versions from a feed (aehrc/fhir-ig-feeder writes
# the feed from this catalogue): the only targets not_in_feed may name.
FEED_TARGETS = {"tx-dev"}
USER_AGENT = "sparked-ig-catalogue-check"
MAX_PACKAGE_BYTES = 200 * 1024 * 1024
# The largest package/package.json read from a package: a manifest is a few
# kilobytes, and the download cap does not bound what a .tgz unpacks to.
MAX_MANIFEST_BYTES = 1024 * 1024
# The most a package's tar stream may unpack to: the largest seen is
# hl7.fhir.uv.xver-r5.r4 0.1.0 (12 MB packed, 158 MB unpacked).
MAX_UNPACKED_BYTES = 1024 * 1024 * 1024
# A merge that adds more entries than this opens no issues and fails: it is a
# bulk import or a mistake, and either way not one issue per version.
MAX_TRACKING_ISSUES = 10


class CatalogueError(Exception):
    pass


# ---------------------------------------------------------------- loading


MERGE_TAG = "tag:yaml.org,2002:merge"


class _Loader(yaml.SafeLoader):
    """SafeLoader that keeps dates as text, so the schema sees what was typed
    and igs.json carries the same string, and refuses a key given twice in
    one mapping (PyYAML would keep the last one silently). A `<<:` merge key is
    not a key: what it merges in may be overridden by the mapping's own keys."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            if key_node.tag == MERGE_TAG:
                continue
            key = self.construct_object(key_node, deep=True)
            if key in seen:
                raise CatalogueError(f"line {key_node.start_mark.line + 1}: key {key!r} given twice")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


_Loader.yaml_implicit_resolvers = {
    ch: [(tag, rx) for tag, rx in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for ch, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def load(text: str) -> dict:
    data = yaml.load(text, Loader=_Loader)  # noqa: S506 (a SafeLoader subclass)
    if not isinstance(data, dict):
        raise CatalogueError("igs.yaml must be a mapping")
    return data


def load_file(path: Path = CATALOGUE) -> dict:
    return load(path.read_text(encoding="utf-8"))


def ref(package: str, version: str) -> str:
    return f"{package}#{version}"


def entry_ref(entry: dict) -> str:
    return ref(entry["package"], entry["version"])


def is_registry(entry: dict) -> bool:
    return entry.get("source", "registry") == "registry"


def url_host(url: str) -> str:
    """The host of a URL, lower-cased; empty when it has none or is no URL."""
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def is_branch_build(entry: dict) -> bool:
    """An entry whose source is a branch build on build.fhir.org: mutable."""
    return not is_registry(entry) and url_host(entry["source"]) == BRANCH_BUILD_HOST


def source_problem(url: str, hosts: tuple[str, ...] = SOURCE_HOSTS, branch_builds: bool = True) -> str | None:
    """Why a package source URL is refused, or None: https, no whitespace, no
    credentials, the default port, and a host in hosts, or (with
    branch_builds) exactly a BRANCH_BUILD URL of an organisation in
    BRANCH_BUILD_ORGS. A host in REFUSED_HOSTS is refused by name, whatever
    the scheme. The policy for every entry's source, and for form 01 before
    and after each redirect (scripts/ig_request.py); package_url_problem
    applies it to smile.package_url."""
    if any(ch.isspace() for ch in url):
        return "must not contain whitespace"
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return "is not a URL"
    host = (parts.hostname or "").lower()
    if host in REFUSED_HOSTS:
        return f"is on {host}, which {REFUSED_HOSTS[host]}"
    if parts.scheme != "https" or not parts.netloc:
        return "must be an absolute https:// URL"
    if parts.username is not None or parts.password is not None:
        return "must not carry credentials"
    if port is not None:
        return "must use the default https port"
    if host == BRANCH_BUILD_HOST and not branch_builds:
        return (f"is on {BRANCH_BUILD_HOST}, whose branch builds are mutable: such a package is committed "
                "(vendored_file) and read from there, never from its URL (ADR 0005, third amendment)")
    if host == BRANCH_BUILD_HOST:
        m = BRANCH_BUILD.fullmatch(url)
        if not m:
            return (f"is not a {BRANCH_BUILD_HOST} branch build URL of the form "
                    f"https://{BRANCH_BUILD_HOST}/ig/<org>/<repo>/branches/<branch>/package.tgz")
        if m["org"] not in BRANCH_BUILD_ORGS:
            return (f"is a branch build of the GitHub organisation {m['org']}; only branch builds of "
                    f"{', '.join(BRANCH_BUILD_ORGS)} are accepted")
        return None
    if host not in hosts:
        also = f", or a {BRANCH_BUILD_HOST} branch build of {', '.join(BRANCH_BUILD_ORGS)}" if branch_builds else ""
        return f"host {shown(host, 100)} is not one a catalogue package may come from ({', '.join(hosts)}{also})"
    return None


def version_path_problem(url: str, version: str) -> str | None:
    """Why a URL on a VERSIONED_PATH_HOSTS host does not pin the version, or
    None: its path must hold version as a whole segment."""
    host = url_host(url)
    if host not in VERSIONED_PATH_HOSTS:
        return None
    if version in urllib.parse.urlsplit(url).path.split("/"):
        return None
    return (f"does not name version {shown(version, 60)} as a path segment; {host} also serves the current "
            "build at an unversioned path, which changes")


def package_url_problem(url: str) -> str | None:
    """Why a smile.package_url is refused, or None: the source policy, on
    SMILE_PACKAGE_HOSTS, and never a branch build."""
    return source_problem(url, SMILE_PACKAGE_HOSTS, branch_builds=False)


def vendored_name(entry: dict) -> str:
    """The file name of an entry's vendored package, <package>-<version>.tgz."""
    return f"{entry['package']}-{entry['version']}.tgz"


def vendored_file(entry: dict) -> str:
    """Where an entry's vendored package is committed, relative to the repository root."""
    return f"{VENDOR_DIR}/{vendored_name(entry)}"


# Vendored packages not written yet, by repository-relative path (a request
# being built in memory, scripts/ig_request.py).
Files = dict[str, bytes]


def vendored_bytes(entry: dict, files: Files | None = None) -> bytes:
    """The committed package of a vendored entry (or the one about to be),
    refused when it is not a regular file or is larger than VENDOR_MAX_BYTES.
    Not checked against sha256 here: vendored_problems does that."""
    rel = entry["vendored_file"]
    if files and rel in files:
        return files[rel]
    path = REPO_ROOT / rel
    if path.is_symlink() or not path.is_file():
        raise CatalogueError(f"{rel} is not a file in this repository")
    if path.stat().st_size > VENDOR_MAX_BYTES:
        raise CatalogueError(f"{rel} is larger than {VENDOR_MAX_BYTES} bytes")
    return path.read_bytes()


def sha256_hex(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def source_url(entry: dict) -> str:
    """Where the entry's bytes come from: its source URL, else packages.fhir.org."""
    if is_registry(entry):
        return f"{REGISTRY}/{entry['package']}/{urllib.parse.quote(entry['version'], safe='')}"
    return entry["source"]


def seed_package_url(entry: dict) -> str | None:
    """The packageUrl Smile's seed gives HAPI for an entry, or None (the
    registry): smile.package_url when set; for a vendored entry the copy
    aucore's copyFiles puts in customerlib; else a non-registry source."""
    url = entry.get("smile", {}).get("package_url")
    if url:
        return url
    if "vendored_file" in entry:
        return f"file:{SMILE_CUSTOMERLIB}/{vendored_name(entry)}"
    return None if is_registry(entry) else entry["source"]


def installs(entry: dict) -> bool:
    """A smile entry whose resources Smile writes to the repository."""
    return entry.get("smile", {}).get("install_mode", "STORE_AND_INSTALL") == "STORE_AND_INSTALL"


def unversioned_defaults(data: dict) -> dict[str, tuple[dict, list[dict]]]:
    """Per package with an unversioned_default smile entry: that entry, and the
    other installed smile entries it has to stay newer than on aucore."""
    out = {}
    for e in smile_entries(data):
        if e.get("unversioned_default"):
            others = [o for o in smile_entries(data)
                      if o["package"] == e["package"] and o is not e and installs(o)]
            out[e["package"]] = (e, others)
    return out


def smile_entries(data: dict) -> list[dict]:
    return [e for e in data.get("entries", []) if "smile" in e["targets"] and "retired" not in e]


def version_key(version: str) -> tuple:
    """Sort key for a FHIR package version, MAJOR.MINOR.PATCH[-prerelease] (the
    schema's pattern), in the order the versions were published. The one
    comparison igs.yaml's listing order and the Smile seed's install order use.

    Semantic Versioning precedence: a prerelease sorts before its release, and
    prereleases compare identifier by identifier, numeric identifiers below text
    ones. Two departures. Within an identifier, digit runs compare as numbers, so
    ballot2 sorts before ballot10. And the labels HL7 AU publishes rank in the
    order it publishes them, not alphabetically: draft, then ballot, then preview
    (AU Core 2.0.0: draft 2025-06-16, ballot 2025-07-31, preview 2025-11-27),
    then snapshot (the extensions packs' 5.1.0-snapshot1), then any other label
    alphabetically."""
    core, _, pre = version.partition("-")
    major, minor, patch = (int(x) for x in core.split("."))
    if not pre:
        return (major, minor, patch, 1, ())
    ids = tuple(
        tuple((0, int(run)) if run.isdigit() else (1, _LABEL_RANK.get(run.lower(), len(_LABEL_RANK)), run)
              for run in _RUNS.findall(ident))
        for ident in pre.split(".")
    )
    return (major, minor, patch, 0, ids)


_RUNS = re.compile(r"\d+|\D+")
# Prerelease labels in publication order; any other label sorts after these.
_LABEL_RANK = {label: i for i, label in enumerate(("draft", "ballot", "preview", "snapshot"))}


def version_order_problems(entries: list[dict]) -> list[str]:
    """Each package's versions listed oldest first (version_key: version order,
    prereleases in AU publication order), the order the Smile seed installs
    them, newest last (ADR 0006)."""
    out = []
    last: dict[str, str] = {}
    for e in entries:
        prev = last.get(e["package"])
        if prev is not None and version_key(e["version"]) < version_key(prev):
            out.append(f"{entry_ref(e)}: listed after {prev}, which is newer; list a package's versions "
                       "oldest first (FHIR package version order, prereleases draft, ballot, preview)")
        if prev is None or version_key(e["version"]) > version_key(prev):
            last[e["package"]] = e["version"]
    return out


# ---------------------------------------------------------------- static checks


def schema_problems(data: dict) -> list[str]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    out = []
    for err in sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path)):
        where = "/".join(str(p) for p in err.absolute_path) or "(top level)"
        out.append(f"schema: {where}: {err.message}")
    return out


def rule_problems(data: dict, events_dir: Path = EVENTS_DIR, seeded: list[dict] | None = None,
                  files: Files | None = None) -> list[str]:
    """The rules the schema cannot express. Assumes the schema passed. files:
    vendored packages not written yet, by path (read from the repository
    otherwise)."""
    out: list[str] = []
    entries = data["entries"]
    packages = data["packages"]
    seen: set[str] = set()
    defaults: dict[str, str] = {}
    planned: dict[str, str] = {}
    for e in entries:
        r = entry_ref(e)
        if r in seen:
            out.append(f"{r}: listed twice")
        seen.add(r)
        if e["package"] not in packages:
            out.append(f"{r}: package {e['package']} is not in packages")
        if not is_registry(e) and INFERNO_TARGETS & set(e["targets"]):
            out.append(
                f"{r}: source {e['source']} is not packages.fhir.org, so it cannot target inferno-dev "
                "or inferno: the validator resolves IGs from the registry (runbook constraint 1)"
            )
        if not is_registry(e):
            why = source_problem(e["source"]) or version_path_problem(e["source"], e["version"])
            if why:
                out.append(f"{r}: source {e['source']} {why}")
        if is_branch_build(e):
            others = [t for t in e["targets"] if t not in BRANCH_BUILD_TARGETS]
            if others:
                out.append(f"{r}: a branch build may target {', '.join(BRANCH_BUILD_TARGETS)} only, not "
                           f"{', '.join(others)} (ADR 0005, third amendment)")
            if "vendored_file" not in e:
                out.append(f"{r}: a branch build is mutable, so its package is committed: set vendored_file "
                           f"{vendored_file(e)} with the package and its sha256 (ADR 0005, third amendment)")
        if "vendored_file" in e:
            out += vendored_problems(e, files)
        for target in e.get("not_in_feed", []):
            if target not in FEED_TARGETS:
                out.append(f"{r}: not_in_feed names {target}, which does not pull from a feed; only "
                           f"{', '.join(sorted(FEED_TARGETS))} may be listed")
            elif target not in e["targets"]:
                out.append(f"{r}: not_in_feed names {target}, which is not in the entry's targets")
        if "smile" not in e["targets"]:
            for key in ("smile", "test_data"):
                if key in e:
                    out.append(f"{r}: {key} is set but the entry does not target smile")
        if "retired" in e:
            for key in ("unversioned_default", "planned"):
                if key in e:
                    out.append(f"{r}: {key} is set on a retired entry")
        out += package_url_problems(e)
        if e.get("unversioned_default"):
            if e["package"] in defaults:
                out.append(f"{r}: a second unversioned_default for {e['package']} ({defaults[e['package']]})")
            defaults[e["package"]] = r
        if "planned" in e:
            if e["package"] in planned:
                out.append(f"{r}: a second planned release for {e['package']} ({planned[e['package']]})")
            planned[e["package"]] = r
            event = e["planned"].get("event")
            if event and not (events_dir / f"{event}.yaml").exists():
                out.append(f"{r}: planned.event {event} has no manifest events/{event}.yaml")

    installed: dict[str, list[str]] = {}
    for e in smile_entries(data):
        if installs(e):
            installed.setdefault(e["package"], []).append(e["version"])
    defaults_on_smile = {e["package"]: e for e in smile_entries(data) if e.get("unversioned_default")}
    for package, versions in installed.items():
        if len(versions) > 1:
            d = defaults_on_smile.get(package)
            if d is None or not installs(d):
                why = ("none is the unversioned_default" if d is None
                       else f"the unversioned_default {entry_ref(d)} is not installed (STORE_ONLY)")
                out.append(
                    f"{package}: {len(versions)} versions are installed on aucore ({', '.join(versions)}) but {why}; "
                    "HAPI answers an unversioned canonical with whichever was installed last, so name an "
                    "installed version that should answer (ADR 0006)"
                )

    smile = {entry_ref(e) for e in smile_entries(data)}
    provided = {ref(p["package"], p["version"]) for p in data.get("provided_by_smile", [])}
    keys: set[str] = set()
    for o in data.get("dependency_overrides", []):
        key = ref(o["package"], o["version"])
        if key in keys:
            out.append(f"dependency_overrides: {key} listed twice")
        keys.add(key)
        if key in smile or key in provided:
            out.append(f"dependency_overrides: {key} is itself served on smile; the override is not needed")
        if o["served_by"] != "none" and o["served_by"] not in smile | provided:
            out.append(f"dependency_overrides: {key} served_by {o['served_by']}, which is not a smile entry "
                       "or provided_by_smile")
        for dependent in o["for"]:
            if dependent not in smile:
                out.append(f"dependency_overrides: {key} names {dependent} in for, which is not a smile entry")
        if not record_ok(o["record"]):
            out.append(f"dependency_overrides: {key} record {o['record']} is not a file in this repository")
    for e in entries:
        record = e.get("retired", {}).get("record")
        if record and not record_ok(record):
            out.append(f"{entry_ref(e)}: retired.record {record} is not a file in this repository")
    out += version_order_problems(entries)
    for package in data.get("watch") or {}:
        if package not in packages:
            out.append(f"watch: {package} is not in packages")
    return out + seed_problems(data, seeded)


def package_url_problems(entry: dict) -> list[str]:
    """smile.package_url, where Smile reads the package instead of the source:
    not on a vendored entry, within the source policy (package_url_problem),
    the source itself when the entry has one, and pinned by
    smile.package_sha256 (the schema requires it), which is sha256 when the
    URL is the source. The bytes are checked where they are downloaded
    (package_bytes, --check-deps)."""
    smile = entry.get("smile", {})
    url = smile.get("package_url")
    if not url:
        return []
    r = entry_ref(entry)
    if "vendored_file" in entry:
        return [f"{r}: smile.package_url is set on a vendored entry; the seed installs the committed package "
                f"from customerlib ({seed_package_url({**entry, 'smile': {}})}), so drop it"]
    why = package_url_problem(url) or version_path_problem(url, entry["version"])
    if why:
        return [f"{r}: smile.package_url {url} {why}"]
    if not is_registry(entry) and url != entry["source"]:
        return [f"{r}: smile.package_url {url} differs from source {entry['source']}; they must name the same package"]
    if url == source_url(entry) and smile.get("package_sha256") != entry.get("sha256"):
        return [f"{r}: smile.package_url is the source, so smile.package_sha256 must be the entry's sha256"]
    return []


def vendored_problems(entry: dict, files: Files | None = None) -> list[str]:
    """A vendored entry's committed package: at its one path, a regular file
    of at most VENDOR_MAX_BYTES, whose sha256 is the entry's and whose
    package.json names the entry's package and version."""
    r = entry_ref(entry)
    if entry["vendored_file"] != vendored_file(entry):
        return [f"{r}: vendored_file is {entry['vendored_file']}; a vendored package is committed as "
                f"{vendored_file(entry)}"]
    try:
        body = vendored_bytes(entry, files)
    except (OSError, CatalogueError) as err:
        return [f"{r}: vendored_file: {err}"]
    out = []
    if len(body) > VENDOR_MAX_BYTES:
        out.append(f"{r}: {entry['vendored_file']} is larger than {VENDOR_MAX_BYTES} bytes")
    got = sha256_hex(body)
    if got != entry.get("sha256"):
        out.append(f"{r}: {entry['vendored_file']} has sha256 {got}, not the entry's {entry.get('sha256')}; "
                   "the committed package is not the one the entry pins")
    try:
        manifest = package_manifest(body)
        named = (manifest.get("name"), manifest.get("version"))
        if named != (entry["package"], entry["version"]):
            shown_as = (ref(*named) if is_package_id(named[0]) and is_version(named[1])
                        else "no FHIR package id and version")
            out.append(f"{r}: {entry['vendored_file']} names {shown_as} in its package.json")
    except (OSError, ValueError, tarfile.TarError, CatalogueError) as err:
        out.append(f"{r}: {entry['vendored_file']}: {shown(err)}")
    return out


def vendor_dir_problems(data: dict, root: Path = REPO_ROOT) -> list[str]:
    """Everything under ig-packages/ is the vendored_file of an entry: no
    orphan, no other file, no directory or link."""
    base = root / VENDOR_DIR
    if not base.exists():
        return []
    named = {e["vendored_file"] for e in data["entries"] if "vendored_file" in e}
    out = []
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file():
            out.append(f"{rel}: only package files belong in {VENDOR_DIR}/")
        elif rel not in named:
            out.append(f"{rel} is no entry's vendored_file; remove it, or name it on its entry")
    return out


def record_ok(record: str) -> bool:
    if record.startswith("https://"):
        return True
    path = (REPO_ROOT / record).resolve()
    return path.is_relative_to(REPO_ROOT) and path.exists()


def seeded_packages(module_config: Path = MODULE_CONFIG, packages_dir: Path = PACKAGES_DIR) -> list[dict]:
    """aucore's startup_installation_specs, each spec's package JSON as written."""
    config = yaml.safe_load(module_config.read_text(encoding="utf-8"))
    persistence = config["cdrNodes"][SMILE_NODE]["modules"]["persistence"]["config"]
    out = []
    for spec in persistence["package_registry.startup_installation_specs"].split():
        if not spec.startswith(SEED_PREFIX):
            raise CatalogueError(f"{SMILE_NODE} seed spec {spec} is not under {SEED_PREFIX}")
        out.append(json.loads((packages_dir / spec.removeprefix(SEED_PREFIX)).read_text(encoding="utf-8")))
    return out


def seed_problems(data: dict, seeded: list[dict] | None = None) -> list[str]:
    """Every package aucore seeds is a smile entry with the same install
    settings. scripts/smile_seed.py renders the seed from the catalogue and its
    --check compares the whole seed; this cross-check stays so that --check
    here also catches a hand-edited seed. A smile entry the seed lacks is
    reported by smile_seed.py --check, not here."""
    seeded = seed_packages_or_none() if seeded is None else seeded
    if seeded is None:
        return []
    smile = {entry_ref(e): e for e in smile_entries(data)}
    out = []
    for pkg in seeded:
        r = ref(pkg.get("name", "?"), pkg.get("version", "?"))
        e = smile.get(r)
        if e is None:
            out.append(f"{SMILE_NODE} seeds {r}, which is not a smile entry in igs.yaml")
            continue
        want = e.get("smile", {})
        for field, key, default in (("installMode", "install_mode", "STORE_AND_INSTALL"),
                                    ("fetchDependencies", "fetch_dependencies", False)):
            if pkg.get(field, default) != want.get(key, default):
                out.append(f"{r}: the seed has {field} {pkg.get(field, default)!r}, igs.yaml has smile.{key} "
                           f"{want.get(key, default)!r}")
        if pkg.get("packageUrl") != seed_package_url(e):
            out.append(f"{r}: the seed has packageUrl {pkg.get('packageUrl')!r}, igs.yaml gives "
                       f"{seed_package_url(e)!r}")
    # A fresh node installs in seed order and the last install answers an
    # unversioned canonical, so each default comes after its package's other
    # installed versions (ADR 0006).
    position = {ref(p.get("name", "?"), p.get("version", "?")): i for i, p in enumerate(seeded)}
    for package, (d, others) in unversioned_defaults(data).items():
        dref = entry_ref(d)
        if dref not in position:
            continue
        for o in others:
            oref = entry_ref(o)
            if oref in position and position[oref] > position[dref]:
                out.append(f"{oref}: seeded after the unversioned default {dref}; on a fresh node it would "
                           "answer unversioned requests, so list it before (ADR 0006)")
    return out


def seed_packages_or_none() -> list[dict] | None:
    return seeded_packages() if MODULE_CONFIG.exists() else None


def problems(data: dict, seeded: list[dict] | None = None, files: Files | None = None) -> list[str]:
    """seeded: aucore's seeded package JSONs; read from smile/module-config/ when
    None. files: vendored packages not written yet, by path."""
    found = schema_problems(data)
    return found or rule_problems(data, seeded=seeded, files=files)


# ---------------------------------------------------------------- rendering


def events(data: dict, events_dir: Path = EVENTS_DIR) -> dict:
    """The event manifests the planned releases name: id, name and dates."""
    out = {}
    for e in data["entries"]:
        event = e.get("planned", {}).get("event")
        if not event or event in out:
            continue
        manifest = yaml.safe_load((events_dir / f"{event}.yaml").read_text(encoding="utf-8"))
        out[event] = {
            "name": manifest["short_name"],
            "start": str(manifest["dates"]["start"]),
            "end": str(manifest["dates"]["end"]),
        }
    return dict(sorted(out.items()))


def render_json(data: dict, events_dir: Path = EVENTS_DIR) -> str:
    doc = {
        "_generated": "Rendered from igs.yaml by scripts/ig_catalogue.py. Do not edit; edit igs.yaml.",
        **data,
        "events": events(data, events_dir),
    }
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------- dependencies

Fetch = Callable[[str], bytes]


def http_get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 (https URLs from the catalogue)
        body = resp.read(MAX_PACKAGE_BYTES + 1)
    if len(body) > MAX_PACKAGE_BYTES:
        raise CatalogueError(f"{url}: larger than {MAX_PACKAGE_BYTES} bytes")
    return body


def package_url(entry: dict) -> str:
    """Where a download of the package goes: smile.package_url (where Smile
    gets it), else the source. A vendored entry is read from its committed
    file instead (package_bytes), never from here."""
    return entry.get("smile", {}).get("package_url") or source_url(entry)


def package_pin(entry: dict) -> tuple[str, str | None]:
    """(field, sha256) the bytes at package_url must have: smile.package_sha256
    for a smile.package_url, else sha256 (None for a planned entry not pinned
    yet)."""
    if entry.get("smile", {}).get("package_url"):
        return "smile.package_sha256", entry["smile"].get("package_sha256")
    return "sha256", entry.get("sha256")


def package_where(entry: dict) -> str:
    """Where package_bytes reads the package, for messages."""
    return entry["vendored_file"] if "vendored_file" in entry else package_url(entry)


def package_bytes(entry: dict, fetch: Fetch, files: Files | None = None) -> bytes:
    """The entry's package: its committed file when vendored (checked against
    sha256 by --check), else downloaded from package_url, which must match
    its pin (package_pin) when it has one."""
    if "vendored_file" in entry:
        return vendored_bytes(entry, files)
    url = package_url(entry)
    body = fetch(url)
    field, pin = package_pin(entry)
    if pin is not None and sha256_hex(body) != pin:
        raise CatalogueError(f"the package at {url} has sha256 {sha256_hex(body)}, not the {pin} igs.yaml pins "
                             f"({field}): the package changed since the entry was pinned")
    return body


class _Unpacked(io.RawIOBase):
    """A package's tar stream, gunzipped as it is read, refused once it passes
    MAX_UNPACKED_BYTES."""

    def __init__(self, tgz: bytes):
        self.gz = gzip.GzipFile(fileobj=io.BytesIO(tgz))
        self.total = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buf) -> int:
        try:
            n = self.gz.readinto(buf)
        except (EOFError, zlib.error) as err:
            raise CatalogueError(f"the package is not a whole gzip stream ({err})") from None
        self.total += n
        if self.total > MAX_UNPACKED_BYTES:
            raise CatalogueError(f"the package unpacks to more than {MAX_UNPACKED_BYTES} bytes")
        return n


def package_manifest(tgz: bytes) -> dict:
    """package/package.json from a package .tgz. The whole archive is read,
    streamed and unpacked to at most MAX_UNPACKED_BYTES, so that a second
    package.json (which another reader might take for the first) is refused;
    the manifest may be at most MAX_MANIFEST_BYTES."""
    manifest = None
    with tarfile.open(fileobj=io.BufferedReader(_Unpacked(tgz)), mode="r|") as tar:
        for member in tar:
            if posixpath.normpath(member.name) != "package/package.json":
                continue
            if manifest is not None:
                raise CatalogueError("the package holds package/package.json more than once")
            if not member.isfile():
                raise CatalogueError("package/package.json is not a file")
            if member.size > MAX_MANIFEST_BYTES:
                raise CatalogueError(f"package/package.json is larger than {MAX_MANIFEST_BYTES} bytes")
            data = tar.extractfile(member)
            manifest = json.loads(data.read(MAX_MANIFEST_BYTES + 1)) if data else None
            if not isinstance(manifest, dict):
                raise CatalogueError("package.json is not an object")
    if manifest is None:
        raise CatalogueError("no package/package.json in the package")
    return manifest


def declared_dependencies(tgz: bytes) -> dict[str, str]:
    manifest = package_manifest(tgz)
    deps = manifest.get("dependencies") or {}
    if not isinstance(deps, dict):
        raise CatalogueError("package.json dependencies is not an object")
    return {str(k): str(v) for k, v in deps.items()}


@functools.cache
def _pattern(name: str) -> re.Pattern:
    return re.compile(json.loads(SCHEMA.read_text(encoding="utf-8"))["$defs"][name]["pattern"])


def is_package_id(value: object) -> bool:
    """A package id as igs.schema.json defines one."""
    return isinstance(value, str) and _pattern("package_id").fullmatch(value) is not None


def is_version(value: object) -> bool:
    """A package version as igs.schema.json defines one."""
    return isinstance(value, str) and _pattern("version").fullmatch(value) is not None


def shown(value: object, limit: int = 200) -> str:
    """Text from outside the repository (an error from reading a package, say)
    made safe for a PR body or issue comment: one line, only letters, digits,
    spaces and plain punctuation (anything else becomes "?"), clipped. It has
    no backticks, so it may go in a code span."""
    text = re.sub(r"[^A-Za-z0-9 .,:;()'/=+_-]", "?", " ".join(str(value).split()))
    return text if len(text) <= limit else f"{text[:limit]}... ({len(text) - limit} more characters)"


def registry_versions(package: str, fetch: Fetch) -> set[str]:
    doc = json.loads(fetch(f"{REGISTRY}/{package}"))
    return set((doc.get("versions") or {}).keys())


def dependency_problems(data: dict, fetch: Fetch = http_get, log=print, today: dt.date | None = None) -> list[str]:
    """Each smile entry's declared dependencies are served on smile, provided by
    Smile, or covered by an override that names the entry; every override is
    still needed by each entry its `for` names. Registry entries must be on
    packages.fhir.org, except a planned version not published yet whose
    expected date has not gone by."""
    today = today or dt.date.today()
    out: list[str] = []
    published: dict[str, set[str] | None] = {}
    for package in sorted({e["package"] for e in data["entries"] if is_registry(e)}):
        try:
            published[package] = registry_versions(package, fetch)
        except (OSError, ValueError, urllib.error.URLError) as err:
            out.append(f"{package}: packages.fhir.org could not be read ({err})")
            published[package] = None

    unpublished: set[str] = set()
    for e in data["entries"]:
        versions = published.get(e["package"]) if is_registry(e) else None
        if is_registry(e) and versions is not None and e["version"] not in versions:
            if "planned" in e and dt.date.fromisoformat(e["planned"]["expected"]) >= today:
                log(f"note: {entry_ref(e)} is planned and not on packages.fhir.org yet; dependencies not checked")
                unpublished.add(entry_ref(e))
            elif "planned" in e:
                out.append(f"{entry_ref(e)}: planned for {e['planned']['expected']} and still not on "
                           "packages.fhir.org; correct the version or the date")
                unpublished.add(entry_ref(e))
            else:
                out.append(f"{entry_ref(e)}: not on packages.fhir.org (set source to its package URL)")
                unpublished.add(entry_ref(e))
        elif is_registry(e) and versions is not None and "sha256" not in e:
            out.append(f"{entry_ref(e)}: published on packages.fhir.org but igs.yaml has no sha256 for it; the "
                       "version watcher adds it (scripts/ig_watch.py), or run python scripts/backfill_sha256.py")

    smile = {entry_ref(e) for e in smile_entries(data)}
    provided = {ref(p["package"], p["version"]) for p in data.get("provided_by_smile", [])}
    overrides = {ref(o["package"], o["version"]): o for o in data.get("dependency_overrides", [])}
    declared: dict[str, dict[str, str]] = {}
    for e in smile_entries(data):
        r = entry_ref(e)
        if r in unpublished:
            continue
        try:
            declared[r] = declared_dependencies(package_bytes(e, fetch))
        except (OSError, ValueError, KeyError, tarfile.TarError, CatalogueError, urllib.error.URLError) as err:
            out.append(f"{r}: could not read package.json from {package_where(e)} ({err})")
            continue
        before = len(out)
        for package, version in sorted(declared[r].items()):
            dep = ref(package, version)
            if dep in smile or dep in provided:
                continue
            o = overrides.get(dep)
            if o is None:
                out.append(f"{r} declares {dep}, which is not a smile entry and has no dependency_overrides entry")
            elif r not in o["for"]:
                out.append(f"{r} declares {dep}: the override for it does not name {r} in for "
                           "(review it for this release, then add it)")
        if len(out) == before:
            log(f"ok: {r} ({len(declared[r])} declared dependencies)")

    for key, o in overrides.items():
        for dependent in o["for"]:
            if dependent in declared and key not in {ref(p, v) for p, v in declared[dependent].items()}:
                out.append(f"dependency_overrides: {key} names {dependent}, which does not declare it")
    return out


# ---------------------------------------------------------------- tracking issues


def added_entries(old: dict | None, new: dict) -> list[dict]:
    if old is None:
        return []
    before = {entry_ref(e) for e in old.get("entries", [])}
    return [e for e in new["entries"] if entry_ref(e) not in before]


def tracking_issue(entry: dict, data: dict, commit: str, repo: str, template: str) -> dict:
    """Template 07 with the fields the catalogue knows filled in."""
    body = template.split("---\n", 2)[2] if template.startswith("---\n") else template
    title_name = data["packages"][entry["package"]]["title"]
    fills = {
        "| IG name | |": f"| IG name | {title_name} |",
        "| Package id | `hl7.fhir.au.` |": f"| Package id | `{entry['package']}` |",
        "| Version | |": f"| Version | {entry['version']} |",
    }
    targets = set(entry["targets"])
    ticks = {
        "- [ ] tx.dev": "tx-dev" in targets,
        "- [ ] Sparked Dev FHIR Server (`aucore`)": "smile" in targets,
        "- [ ] Test data": "test_data" in entry,
        "- [ ] Inferno test kit and platform": bool(INFERNO_TARGETS & targets),
    }
    for old, new in fills.items():
        if old not in body:
            raise CatalogueError(f"template 07 no longer has the line {old!r}")
        body = body.replace(old, new, 1)
    for line, applies in ticks.items():
        if line not in body:
            raise CatalogueError(f"template 07 no longer has the line {line!r}")
        if not applies:
            body = body.replace(line, f"- [ ] ~~{line[6:]}~~ n/a (not a target in igs.yaml)", 1)
    lead = (
        f"Opened automatically: commit {commit} added `{entry_ref(entry)}` to "
        f"[igs.yaml](https://github.com/{repo}/blob/{commit}/igs.yaml) with targets {', '.join(entry['targets'])}. "
        "The targets that apply below follow the catalogue entry.\n"
    )
    default = unversioned_defaults(data).get(entry["package"])
    if "smile" in targets and installs(entry) and default and default[0] is not entry:
        lead += (
            f"\n**Not the unversioned default.** `{entry_ref(default[0])}` is. Installing this version on aucore "
            "makes it the newest copy of every canonical URL it shares, so the "
            "[restore-unversioned-defaults](https://github.com/"
            f"{repo}/actions/workflows/restore-unversioned-defaults.yml) run after the roll re-saves "
            f"{default[0]['version']}; check that run passed. Move `unversioned_default` in igs.yaml if this "
            "version should answer unversioned requests instead (ADR 0006).\n"
        )
    return {
        "title": f"[IG Tracking]: {title_name} {entry['version']}",
        "labels": ["ig-release-tracking"],
        "body": lead + body,
    }


def tracking_issues(old: dict | None, new: dict, commit: str, repo: str) -> list[dict]:
    added = added_entries(old, new)
    if len(added) > MAX_TRACKING_ISSUES:
        raise CatalogueError(
            f"{len(added)} entries added in one change (limit {MAX_TRACKING_ISSUES}); open their tracking "
            "issues by hand or split the change"
        )
    template = TRACKING_TEMPLATE.read_text(encoding="utf-8")
    return [tracking_issue(e, new, commit, repo, template) for e in added]


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="fail on a schema or rule problem, or a stale igs.json")
    mode.add_argument("--check-deps", action="store_true", help="check declared dependencies on packages.fhir.org")
    mode.add_argument("--tracking-issues", metavar="OLD", help="the igs.yaml before the change ('-' for none)")
    parser.add_argument("--commit", default="HEAD", help="the commit that made the change (--tracking-issues)")
    parser.add_argument("--repo", default="aehrc/sparked-server-configuration",
                        help="owner/name for links (--tracking-issues)")
    args = parser.parse_args(argv)

    try:
        data = load_file()
        found = problems(data)
        if found:
            for p in found:
                print(p, file=sys.stderr)
            print(f"igs.yaml: {len(found)} problems", file=sys.stderr)
            return 1

        if args.check_deps:
            found = dependency_problems(data)
            for p in found:
                print(p, file=sys.stderr)
            print(f"dependencies: {len(found)} problems", file=sys.stderr if found else sys.stdout)
            return 1 if found else 0

        if args.tracking_issues:
            old_path = args.tracking_issues
            old = None if old_path == "-" or not Path(old_path).exists() or not Path(old_path).read_text().strip() \
                else load_file(Path(old_path))
            print(json.dumps(tracking_issues(old, data, args.commit, args.repo), indent=2))
            return 0

        text = render_json(data)
        current = RENDERED.read_text(encoding="utf-8") if RENDERED.exists() else ""
        if args.check:
            found = vendor_dir_problems(data)
            if found:
                for p in found:
                    print(p, file=sys.stderr)
                print(f"{VENDOR_DIR}/: {len(found)} problems", file=sys.stderr)
                return 1
            if current != text:
                print("igs.json is out of date with igs.yaml; run python scripts/ig_catalogue.py", file=sys.stderr)
                sys.stderr.writelines(difflib.unified_diff(
                    current.splitlines(keepends=True), text.splitlines(keepends=True), "igs.json", "rendered"))
                return 1
            vendored = [e for e in data["entries"] if "vendored_file" in e]
            print(f"igs.yaml: {len(data['entries'])} entries, no problems; igs.json in step; "
                  f"{len(vendored)} vendored in {VENDOR_DIR}/, each matching its sha256")
            for target in sorted(FEED_TARGETS):
                held_back = [e for e in data["entries"] if target in e.get("not_in_feed", [])]
                if held_back:
                    print(f"{target} serves {len(held_back)} versions its feed does not hold (not_in_feed); "
                          "a replica rebuilt from the feed would lack them (ADR 0005)")
            for package, (d, others) in sorted(unversioned_defaults(data).items()):
                if others:
                    print(f"unversioned default kept newest on aucore after each roll: {entry_ref(d)} "
                          f"(over {', '.join(o['version'] for o in others)})")
            return 0
        if current != text:
            RENDERED.write_text(text, encoding="utf-8")
            print("wrote igs.json")
        else:
            print("igs.json unchanged")
        return 0
    except (CatalogueError, OSError, yaml.YAMLError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
