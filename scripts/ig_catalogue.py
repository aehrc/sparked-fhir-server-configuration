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
import io
import json
import re
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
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
INFERNO_TARGETS = {"inferno-dev", "inferno"}
# Targets that pull their versions from a feed (aehrc/fhir-ig-feeder writes
# the feed from this catalogue): the only targets not_in_feed may name.
FEED_TARGETS = {"tx-dev"}
USER_AGENT = "sparked-ig-catalogue-check"
MAX_PACKAGE_BYTES = 200 * 1024 * 1024
# The largest package/package.json read from a package: a manifest is a few
# kilobytes, and the download cap does not bound what a .tgz unpacks to.
MAX_MANIFEST_BYTES = 1024 * 1024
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


def rule_problems(data: dict, events_dir: Path = EVENTS_DIR, seeded: list[dict] | None = None) -> list[str]:
    """The rules the schema cannot express. Assumes the schema passed."""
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
        seed_url = e.get("smile", {}).get("package_url", "")
        if not is_registry(e) and seed_url.startswith("https://") and seed_url != e["source"]:
            out.append(f"{r}: smile.package_url {seed_url} differs from source {e['source']}; "
                       "they must name the same package")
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
                                    ("fetchDependencies", "fetch_dependencies", False),
                                    ("packageUrl", "package_url", None)):
            if pkg.get(field, default) != want.get(key, default):
                out.append(f"{r}: the seed has {field} {pkg.get(field, default)!r}, igs.yaml has smile.{key} "
                           f"{want.get(key, default)!r}")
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


def problems(data: dict, seeded: list[dict] | None = None) -> list[str]:
    """seeded: aucore's seeded package JSONs; read from smile/module-config/ when None."""
    found = schema_problems(data)
    return found or rule_problems(data, seeded=seeded)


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
    """Where Smile gets the package: an https smile.package_url, else the source."""
    seed_url = entry.get("smile", {}).get("package_url", "")
    if seed_url.startswith("https://"):
        return seed_url
    if is_registry(entry):
        return f"{REGISTRY}/{entry['package']}/{urllib.parse.quote(entry['version'], safe='')}"
    return entry["source"]


def package_manifest(tgz: bytes) -> dict:
    """package/package.json from a package .tgz. The archive is read member
    by member up to the manifest, which may be at most MAX_MANIFEST_BYTES."""
    with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as tar:
        for member in tar:
            if member.name != "package/package.json":
                continue
            if not member.isfile():
                break
            if member.size > MAX_MANIFEST_BYTES:
                raise CatalogueError(f"package/package.json is larger than {MAX_MANIFEST_BYTES} bytes")
            data = tar.extractfile(member)
            if data is None:
                break
            manifest = json.loads(data.read(MAX_MANIFEST_BYTES + 1))
            if not isinstance(manifest, dict):
                raise CatalogueError("package.json is not an object")
            return manifest
    raise CatalogueError("no package/package.json in the package")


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

    smile = {entry_ref(e) for e in smile_entries(data)}
    provided = {ref(p["package"], p["version"]) for p in data.get("provided_by_smile", [])}
    overrides = {ref(o["package"], o["version"]): o for o in data.get("dependency_overrides", [])}
    declared: dict[str, dict[str, str]] = {}
    for e in smile_entries(data):
        r = entry_ref(e)
        if r in unpublished:
            continue
        url = package_url(e)
        try:
            declared[r] = declared_dependencies(fetch(url))
        except (OSError, ValueError, KeyError, tarfile.TarError, CatalogueError, urllib.error.URLError) as err:
            out.append(f"{r}: could not read package.json from {url} ({err})")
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
            if current != text:
                print("igs.json is out of date with igs.yaml; run python scripts/ig_catalogue.py", file=sys.stderr)
                sys.stderr.writelines(difflib.unified_diff(
                    current.splitlines(keepends=True), text.splitlines(keepends=True), "igs.json", "rendered"))
                return 1
            print(f"igs.yaml: {len(data['entries'])} entries, no problems; igs.json in step")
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
