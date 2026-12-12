#!/usr/bin/env python3
"""Find new published versions of the catalogue's packages (ADR 0005, Watcher).

For each package in igs.yaml, read its packument from packages.fhir.org (GET:
the registry answers 404 to HEAD) and add one entry per published version
the catalogue lacks at or above its floor: the major.minor.patch of the
newest version the catalogue holds for that package. Versions are compared on
major.minor.patch only, because AU labels do not sort in publication order
(the AU Core 2.0.0 cycle went draft, ballot, preview), so a pre-release at the
floor is new unless the catalogue holds its release. Older versions the
catalogue lacks are left alone: no backfill. A new entry takes the targets
(and the smile install mode) of the package's newest entry, comes from the
registry, and moves no unversioned_default: the person who merges the PR
decides both.

igs.yaml's optional `watch` section holds per-package decisions: `ignore`
lists versions a person declined (never proposed, and a planned entry is not
moved to the registry), `targets` replaces the copied targets, and
`enabled: false` stops the watcher reading the package at all.

A package packages.fhir.org cannot answer for (a 404 for a package staged
before its first publication, or an outage) is logged, skipped and listed in
the PR body and run summary; the run fails only if no package could be read.

Each new entry carries the sha256 of its package as packages.fhir.org serves
it to the run, and a planned registry entry gains one once it is published
(ADR 0005, third amendment).

A version the catalogue already holds as a planned release, or as a branch
build, is not added again. If that entry names a source outside the registry,
it now comes from the registry when the registry serves the bytes it pins: its
source (and a branch build's vendored_file, whose file is deleted) goes, and a
planned block stays until aehrc/sparked-status shows the version through every
release stage (igs.schema.json). When the registry's bytes differ, nothing
changes and the PR body says so.

igs.yaml is edited as text, so its comments and layout survive, and the
result is parsed back and compared with the intended data before anything is
written. A new entry goes after the last of its package's versions it is
newer than (ig_catalogue.version_key, the order igs.yaml lists them in).
igs.json is re-rendered as scripts/ig_catalogue.py does. The IG Release
request (scripts/ig_request.py) uses the same edit, which also moves an
unversioned_default and adds a package new to igs.yaml.

Inside an event freeze (any events/*.yaml whose freeze window holds the
current time) it changes nothing: every automated step holds in a freeze
(runbook constraint 9).

Usage:
  python scripts/ig_watch.py --dry-run          # print what a run would add
  python scripts/ig_watch.py --body BODY.md     # edit igs.yaml and igs.json,
                                                # write the PR body

With --github-output (or $GITHUB_OUTPUT), it writes changed, held, skipped
and title; with --summary (or $GITHUB_STEP_SUMMARY), a Markdown summary.

Dependencies: PyYAML and jsonschema (events/requirements.txt).
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import re
import sys
import tarfile
import urllib.error
from dataclasses import dataclass, field
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402

VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-([0-9A-Za-z.-]+))?$")


class WatchError(Exception):
    pass


# ---------------------------------------------------------------- versions


def release(version: str) -> tuple[int, int, int]:
    """major.minor.patch: the only part of a version the watcher orders by.
    AU pre-release labels are not in publication order under SemVer
    precedence (ballot < draft < preview as strings, but AU Core 2.0.0 went
    draft, ballot, preview), so no order between two labels is assumed."""
    m = VERSION_RE.fullmatch(version)
    if not m:
        raise WatchError(f"{version} is not a package version")
    return int(m[1]), int(m[2]), int(m[3])


def is_prerelease(version: str) -> bool:
    release(version)
    return "-" in version


def listing_key(version: str) -> tuple:
    """The order new versions are listed and added in: by release, a
    pre-release before its release, labels alphabetically. Not precedence."""
    return release(version), not is_prerelease(version), version


def newest(entries: list[dict]) -> dict:
    """The entry whose targets a new version copies: the highest release, a
    release over its pre-releases, and among pre-releases of one release the
    one listed last in igs.yaml (the order a person wrote them in)."""
    ranked = [(release(e["version"]), not is_prerelease(e["version"]), i) for i, e in enumerate(entries)]
    return entries[max(range(len(entries)), key=lambda i: ranked[i])]


# ---------------------------------------------------------------- freeze


def freezes(events_dir: Path = c.EVENTS_DIR) -> list[tuple[str, dt.datetime, dt.datetime]]:
    out = []
    for path in sorted(events_dir.glob("*.yaml")):
        manifest = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        window = manifest.get("freeze") if isinstance(manifest, dict) else None
        if not window:
            continue
        start, end = (v if isinstance(v, dt.datetime) else dt.datetime.fromisoformat(str(v))
                      for v in (window["start"], window["end"]))
        out.append((path.stem, start, end))
    return out


def active_freeze(now: dt.datetime, events_dir: Path = c.EVENTS_DIR) -> tuple[str, dt.datetime, dt.datetime] | None:
    for event, start, end in freezes(events_dir):
        if start <= now <= end:
            return event, start, end
    return None


# ---------------------------------------------------------------- what is new


@dataclass
class Addition:
    entry: dict
    after: dict  # the package's newest entry, whose targets (or smile settings) it copies
    targets_from_watch: bool = False  # the targets are the package's watch.targets


@dataclass
class Plan:
    additions: list[Addition] = field(default_factory=list)
    # Entries now on the registry with the bytes they pin, source (and any
    # vendored_file) dropped: planned ones, and branch builds.
    promotions: list[dict] = field(default_factory=list)
    published_planned: list[dict] = field(default_factory=list)  # planned entries now on the registry, unchanged
    # <package>#<version>: sha256 to write on an entry that has none (a planned
    # registry version now published).
    pins: dict[str, str] = field(default_factory=dict)
    # Entries with a source whose version the registry now has with other bytes
    # than they pin, or that pin none: not promoted. <package>#<version>: the
    # registry's sha256.
    differs: dict[str, str] = field(default_factory=dict)
    ignored: list[str] = field(default_factory=list)  # <package>#<version> a watch.ignore list skipped
    unwatched: list[str] = field(default_factory=list)  # packages with watch.enabled false
    skipped: dict[str, str] = field(default_factory=dict)  # package: why packages.fhir.org could not be read
    # Used by the IG Release request (scripts/ig_request.py), not the watcher:
    cleared_defaults: list[dict] = field(default_factory=list)  # entries whose unversioned_default moves away
    new_packages: dict[str, dict] = field(default_factory=dict)  # package id: its `packages` line, new to igs.yaml

    def empty(self) -> bool:
        return not (self.additions or self.promotions or self.pins)

    def removed_files(self) -> list[str]:
        """The vendored packages promoted entries no longer need."""
        return [e["vendored_file"] for e in self.promotions if "vendored_file" in e]


def new_entry(package: str, version: str, after: dict, targets: list[str]) -> dict:
    """A new registry entry. Its sha256 is added once the package is read."""
    entry = {"package": package, "version": version, "targets": list(targets)}
    if "smile" in targets:
        # The install mode and dependency fetch are per package (STORE_ONLY
        # for a package whose canonical URLs overlap another's). A
        # package_url names one version's file, so it is not copied.
        smile = {k: v for k, v in after.get("smile", {}).items() if k in ("install_mode", "fetch_dependencies")}
        if smile:
            entry["smile"] = smile
    return entry


def registry_sha256(entry: dict, fetch: c.Fetch) -> str:
    """The sha256 of the entry's version as packages.fhir.org serves it."""
    return c.sha256_hex(fetch(c.source_url({"package": entry["package"], "version": entry["version"]})))


def plan(data: dict, fetch: c.Fetch = c.http_get, log=print) -> Plan:
    out = Plan()
    watch = data.get("watch") or {}
    read = 0
    for package in sorted(data["packages"]):
        held = [e for e in data["entries"] if e["package"] == package]
        if not held:
            continue
        settings = watch.get(package) or {}
        if settings.get("enabled", True) is False:
            log(f"not watched: {package} (watch.enabled is false)")
            out.unwatched.append(package)
            continue
        try:
            published = {v for v in c.registry_versions(package, fetch) if VERSION_RE.fullmatch(v)}
        except (OSError, ValueError, urllib.error.URLError, c.CatalogueError) as err:
            log(f"skip: {package}: packages.fhir.org could not be read ({err})")
            out.skipped[package] = str(err)
            continue
        read += 1
        ignore = set(settings.get("ignore", []))
        catalogued = {e["version"] for e in held}
        for e in held:
            r = c.entry_ref(e)
            if e["version"] not in published or not ("planned" in e or c.is_branch_build(e)):
                continue
            if c.is_registry(e):
                out.published_planned.append(e)
                if "sha256" not in e:
                    try:
                        out.pins[r] = registry_sha256(e, fetch)
                    except (OSError, ValueError, urllib.error.URLError, c.CatalogueError) as err:
                        log(f"skip: {r}: its package could not be read from packages.fhir.org ({err})")
                continue
            if e["version"] in ignore:
                log(f"ignore: {r} keeps its source (watch.ignore)")
                out.ignored.append(r)
                continue
            # Promoted only when the registry serves the bytes the entry pins:
            # then nothing a target installs changes but where it reads them.
            try:
                got = registry_sha256(e, fetch)
            except (OSError, ValueError, urllib.error.URLError, c.CatalogueError) as err:
                log(f"skip: {r}: its package could not be read from packages.fhir.org ({err})")
                continue
            # An entry with no pin has no bytes to compare (igs.schema.json
            # requires one with a source): it is reported, not promoted.
            if got != e.get("sha256"):
                if "sha256" in e:
                    log(f"differs: {r} is on packages.fhir.org with sha256 {got}, not the {e['sha256']} it pins; "
                        "not promoted")
                else:
                    log(f"differs: {r} pins no sha256, so the registry's bytes ({got}) have nothing to match; "
                        "not promoted")
                out.differs[r] = got
                continue
            out.promotions.append(e)
        # A planned version not on the registry yet is not the floor: a release
        # before it (a fix to the current one) is still new. A package whose
        # only entry is planned and unpublished takes that entry's release.
        # Nor is a branch build, whose version label is the branch's, not a
        # release's.
        known = [e for e in held
                 if ("planned" not in e and not c.is_branch_build(e)) or e["version"] in published]
        floor = max(release(e["version"]) for e in known or held)
        # Only a published release hides its prereleases: a planned 3.0.0 must
        # not hide a 3.0.0-preview2 that arrives before it.
        releases = {release(e["version"]) for e in known if not is_prerelease(e["version"])}
        # A new version copies the targets of the newest entry, not of a branch
        # build (smile only, by rule).
        regular = [e for e in held if "retired" not in e and not c.is_branch_build(e)]
        after = newest(regular or [e for e in held if "retired" not in e] or held)
        targets = settings.get("targets") or after["targets"]
        for version in sorted(published - catalogued, key=listing_key):
            if release(version) < floor:
                continue  # no backfill
            if is_prerelease(version) and release(version) in releases:
                continue  # its release is catalogued
            r = c.ref(package, version)
            if version in ignore:
                log(f"ignore: {r} (watch.ignore)")
                out.ignored.append(r)
                continue
            entry = new_entry(package, version, after, targets)
            try:
                pin = registry_sha256(entry, fetch)
            except (OSError, ValueError, urllib.error.URLError, c.CatalogueError) as err:
                log(f"skip: {r}: listed on packages.fhir.org, but its package could not be read ({err})")
                out.skipped[r] = f"listed, but its package could not be read: {err}"
                continue
            # The pin goes after the version, where igs.yaml writes it.
            entry = {"package": package, "version": version, "sha256": pin,
                     **{k: v for k, v in entry.items() if k not in ("package", "version")}}
            out.additions.append(Addition(entry, after, targets_from_watch="targets" in settings))
    if out.skipped and not read:
        raise WatchError("packages.fhir.org could not be read for any package: "
                         + "; ".join(f"{k} ({v})" for k, v in out.skipped.items()))
    return out


def placements(entries: list[dict], additions: list[Addition]) -> dict[tuple[int, str], list[dict]]:
    """Where each new entry goes, keyed by the index in `entries` it goes before
    (len(entries): the end) and its package, several of one package at one
    place in version order. A new entry follows the last of its package's
    versions that is older (ig_catalogue's version_key, the order igs.yaml
    lists them in), or goes before the package's first entry when none is; a
    package new to igs.yaml goes at the end. Two packages can meet at one
    index (one package's newest version, the next package's oldest): the keys
    come in index order, and at one index the package that follows the entry
    before it first, so the data (planned_data) and the text (edit_text) list
    them alike."""
    out: dict[tuple[int, str], list[dict]] = {}
    for a in sorted(additions, key=lambda a: c.version_key(a.entry["version"])):
        key = c.version_key(a.entry["version"])
        same = [i for i, x in enumerate(entries) if x["package"] == a.entry["package"]]
        older = [i for i in same if c.version_key(entries[i]["version"]) < key]
        at = older[-1] + 1 if older else same[0] if same else len(entries)
        out.setdefault((at, a.entry["package"]), []).append(a.entry)

    def order(k: tuple[int, str]) -> tuple[int, bool]:
        at, package = k
        return at, not (at > 0 and entries[at - 1]["package"] == package)
    return {k: out[k] for k in sorted(out, key=order)}


def planned_data(data: dict, p: Plan) -> dict:
    """The catalogue the plan should produce, as data."""
    new = copy.deepcopy(data)
    entries = new["entries"]
    for e in p.promotions:
        target = next(x for x in entries if c.entry_ref(x) == c.entry_ref(e))
        del target["source"]
        target.pop("vendored_file", None)
    for r, sha in p.pins.items():
        next(x for x in entries if c.entry_ref(x) == r)["sha256"] = sha
    for e in p.cleared_defaults:
        target = next(x for x in entries if c.entry_ref(x) == c.entry_ref(e))
        del target["unversioned_default"]
    for package, line in p.new_packages.items():
        new["packages"][package] = copy.deepcopy(line)
    groups = placements(data["entries"], p.additions)
    for at in sorted({at for at, _ in groups}, reverse=True):
        entries[at:at] = copy.deepcopy([e for (i, _), added in groups.items() if i == at for e in added])
    return new


# ---------------------------------------------------------------- editing igs.yaml as text


def flow(value) -> str:
    """A YAML flow rendering of an entry, in the style igs.yaml uses. A string
    is written plain when it reads back as itself inside a flow mapping, and
    double-quoted otherwise (a title with ": " or a comma, say)."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {flow(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(flow(v) for v in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    if isinstance(value, str):
        try:
            plain = c.load(f"{{k: {text}}}") == {"k": text}
        except (yaml.YAMLError, c.CatalogueError):
            plain = False
        if not plain:
            return json.dumps(text, ensure_ascii=False)
    return text


def key(name: str) -> str:
    """A mapping key as igs.yaml writes it: plain when YAML reads it back as
    that string, double-quoted otherwise (a word YAML reads as a boolean or
    null, say)."""
    try:
        plain = c.load(f"{name}: x\n") == {name: "x"}
    except (yaml.YAMLError, c.CatalogueError):
        plain = False
    return name if plain else json.dumps(name, ensure_ascii=False)


def _top_node(text: str, name: str) -> yaml.Node:
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    for key, value in root.value:
        if key.value == name:
            return value
    raise WatchError(f"igs.yaml has no {name}")


def _entries_node(text: str) -> yaml.SequenceNode:
    return _top_node(text, "entries")


def _scalar(node: yaml.MappingNode, key: str) -> str | None:
    for k, v in node.value:
        if k.value == key:
            return v.value
    return None


def _end_line(node: yaml.Node, lines: list[str]) -> int:
    """The last line (0-based) holding the node's own text."""
    def ends(n):
        if isinstance(n, yaml.ScalarNode) or getattr(n, "flow_style", False):
            yield n.end_mark
        elif isinstance(n, yaml.MappingNode):
            for k, v in n.value:
                yield from ends(k)
                yield from ends(v)
        elif isinstance(n, yaml.SequenceNode):
            for v in n.value:
                yield from ends(v)
    mark = max(ends(node), key=lambda m: m.index)
    line = mark.line - 1 if mark.column == 0 else mark.line
    while line > node.start_mark.line and (not lines[line].strip() or lines[line].lstrip().startswith("#")):
        line -= 1
    return line


def pin_edit(node: yaml.MappingNode, sha: str, lines: list[str], starts: list[int],
             after_source: bool = True) -> tuple[int, int, str]:
    """The edit that adds `sha256: <sha>` to an entry: in a flow entry after its
    source (when after_source and it has one) or its version, in a block entry
    as a line after that key's line."""
    pairs = {k.value: (k, v) for k, v in node.value}
    key, value = pairs["source"] if after_source and "source" in pairs else pairs["version"]
    # flow() quotes a hash YAML would read as a number (all digits, say).
    if node.flow_style:
        return value.end_mark.index, value.end_mark.index, f", sha256: {flow(sha)}"
    at = starts[_end_line(value, lines) + 1]
    return at, at, f"{' ' * key.start_mark.column}sha256: {flow(sha)}\n"


def edit_text(text: str, data: dict, p: Plan) -> str:
    """Apply the plan to igs.yaml's text, keeping its comments and layout."""
    lines = text.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    items = _entries_node(text).value
    by_ref = {f"{_scalar(n, 'package')}#{_scalar(n, 'version')}": n for n in items}
    edits: list[tuple[int, int, str]] = []

    def drop_key(node: yaml.MappingNode, name: str) -> None:
        pairs = node.value
        i = next(i for i, (k, _) in enumerate(pairs) if k.value == name)
        key, value = pairs[i]
        if node.flow_style:
            # Drop ", <name>: <value>" (package is always the first key).
            edits.append((pairs[i - 1][1].end_mark.index, value.end_mark.index, ""))
        else:
            first = key.start_mark.line
            indent = key.start_mark.column
            # The comment lines just above it, at its indent, describe it.
            while first > node.start_mark.line and re.match(rf"^ {{{indent}}}#", lines[first - 1]):
                first -= 1
            last = _end_line(value, lines)
            edits.append((starts[first], starts[last + 1], ""))

    for e in p.promotions:
        drop_key(by_ref[c.entry_ref(e)], "source")
        if "vendored_file" in e:
            drop_key(by_ref[c.entry_ref(e)], "vendored_file")
    promoted = {c.entry_ref(e) for e in p.promotions}
    for r, sha in p.pins.items():
        edits.append(pin_edit(by_ref[r], sha, lines, starts, after_source=r not in promoted))
    for e in p.cleared_defaults:
        drop_key(by_ref[c.entry_ref(e)], "unversioned_default")

    if p.new_packages:
        last = _top_node(text, "packages").value[-1]
        indent = " " * last[0].start_mark.column
        at = starts[_end_line(last[1], lines) + 1]
        edits.append((at, at, "".join(f"{indent}{key(package)}: {flow(line)}\n"
                                      for package, line in p.new_packages.items())))

    # New entries by the text offset they go at, in placement order, so that
    # two packages meeting at one index are written as planned_data lists them.
    inserts: dict[int, str] = {}
    for (i, package), added in placements(data["entries"], p.additions).items():
        # After the older version it follows, or before the package's first
        # entry (below any comment above it), or after the last entry.
        after = i == len(items) or (i > 0 and _scalar(items[i - 1], "package") == package)
        node = items[i - 1] if after else items[i]
        dash = " " * (node.start_mark.column - 2)
        at = starts[_end_line(node, lines) + 1] if after else starts[node.start_mark.line]
        inserts[at] = inserts.get(at, "") + "".join(f"{dash}- {flow(e)}\n" for e in added)
    edits.extend((at, at, new_lines) for at, new_lines in inserts.items())

    for start, end, replacement in sorted(edits, key=lambda x: x[0], reverse=True):
        text = text[:start] + replacement + text[end:]

    want = planned_data(data, p)
    got = c.load(text)
    if got != want:
        raise WatchError("editing igs.yaml as text did not give the intended catalogue; edit it by hand")
    return text


# ---------------------------------------------------------------- PR body


def dependency_lines(entry: dict, data: dict, added: set[str], fetch: c.Fetch,
                     files: c.Files | None = None) -> list[str]:
    try:
        declared = c.declared_dependencies(c.package_bytes(entry, fetch, files))
    except (OSError, ValueError, KeyError, tarfile.TarError, c.CatalogueError, urllib.error.URLError) as err:
        return [f"  - could not read package.json from {c.package_where(entry)} (`{c.shown(err)}`)"]
    if not declared:
        return ["  - none declared"]
    # The names and versions come from the package's package.json: only those
    # igs.schema.json accepts are written into the PR body.
    malformed = {k: v for k, v in declared.items() if not (c.is_package_id(k) and c.is_version(v))}
    declared = {k: v for k, v in declared.items() if k not in malformed}
    r = c.entry_ref(entry)
    on_smile = "smile" in entry["targets"]
    smile = {c.entry_ref(e) for e in c.smile_entries(data)}
    provided = {c.ref(p["package"], p["version"]) for p in data.get("provided_by_smile", [])}
    catalogued = {c.entry_ref(e) for e in data["entries"]}
    overrides = {c.ref(o["package"], o["version"]): o for o in data.get("dependency_overrides", [])}
    out = []
    for package, version in sorted(declared.items()):
        dep = c.ref(package, version)
        new = " (added in this PR)" if dep in added else ""
        if not on_smile:
            status = f"in the catalogue{new}" if dep in catalogued else "not in the catalogue"
        elif dep in smile:
            status = f"a smile entry{new}"
        elif dep in provided:
            status = "provided by Smile"
        elif dep in overrides and r in overrides[dep]["for"]:
            status = f"served by {overrides[dep]['served_by']} (dependency_overrides)"
        elif dep in overrides:
            status = (f"**served by {overrides[dep]['served_by']} under an override that does not name {r}: "
                      "review it for this release and add it to `for`**")
        elif dep in catalogued:
            status = "**in the catalogue but not a smile entry: add smile to its targets or an override**"
        else:
            status = "**not in the catalogue: add it as a smile entry, or a dependency_overrides entry**"
        out.append(f"  - `{dep}`: {status}")
    if malformed:
        out.append(f"  - **{len(malformed)} declared {'dependency is' if len(malformed) == 1 else 'dependencies are'} "
                   "not a FHIR package id and version (not shown): read the package's package.json**")
    return out


def pr_title(p: Plan, data: dict) -> str:
    names = [f"{data['packages'][a.entry['package']]['title']} {a.entry['version']}" for a in p.additions]
    if not names and not p.promotions:
        return "Pin the sha256 of IG versions now on packages.fhir.org"
    if not names:
        return "Take planned IG versions from packages.fhir.org"
    return "Add " + (", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]) + " to the IG catalogue"


def pr_body(p: Plan, new: dict, fetch: c.Fetch, problems: list[str], run_url: str | None = None) -> str:
    added = {c.entry_ref(a.entry) for a in p.additions}
    out = [
        "Opened by the IG version watcher (`.github/workflows/ig-version-watch.yml`, ADR 0005): "
        "packages.fhir.org has published versions of catalogue packages that igs.yaml does not hold yet.",
        "",
        "**The person merging decides the targets and the unversioned default.** Each new entry copies the "
        "targets (and smile install mode) of its package's newest entry, unless igs.yaml's `watch.<package>.targets` "
        "names them, comes from the registry, and moves no `unversioned_default`. Edit igs.yaml on this branch, "
        "re-render igs.json (`python scripts/ig_catalogue.py`) and push; while this PR has a commit by a person, "
        "the watcher leaves the branch alone. Merging opens each version's IG Release Tracking issue.",
        "",
    ]
    if p.additions:
        out.append("## New versions")
        out.append("")
        for a in p.additions:
            e = a.entry
            title = new["packages"][e["package"]]["title"]
            out.append(f"### {title} {e['version']} (`{c.entry_ref(e)}`)")
            out.append("")
            out.append(f"- Registry: https://packages.fhir.org/{e['package']}/{e['version']}")
            out.append(f"- sha256: `{e['sha256']}`, of the package as packages.fhir.org served it to this run")
            why = "watch.targets in igs.yaml" if a.targets_from_watch else f"copied from {a.after['version']}"
            out.append(f"- Targets: {', '.join(e['targets'])} ({why})")
            if "smile" in e:
                out.append(f"- Smile install settings (copied from {a.after['version']}): {flow(e['smile'])}")
            out.append("- Declared dependencies:")
            out.extend(dependency_lines(e, new, added, fetch))
            out.append("")
    if p.promotions:
        out.append("## Versions now on packages.fhir.org")
        out.append("")
        out.append("These entries named a source outside the registry; packages.fhir.org now serves the same "
                   "bytes (the sha256 each pins), so they come from the registry. A `planned` block stays until "
                   "sparked-status shows the version through every release stage. Check that any "
                   "`smile.package_url` still names the copy Smile should install.")
        out.append("")
        for e in p.promotions:
            out.append(f"- `{c.entry_ref(e)}` (was `{e['source']}`)")
        vendored = [e for e in p.promotions if "vendored_file" in e]
        if vendored:
            out.append("")
            out.append("The vendored packages of " + ", ".join(f"`{c.entry_ref(e)}`" for e in vendored)
                       + " are deleted from `ig-packages/`. For a smile entry the seed's packageUrl moves to the "
                       "registry, which rolls aucore without a reinstall (HAPI holds the package already), and its "
                       "copyFiles source and Terraform object go: **apply `smile/terraform` after the merge**, so "
                       "the object is deleted once no pod fetches it.")
        out.append("")
    if p.differs:
        out.append("## On packages.fhir.org with other bytes")
        out.append("")
        out.append("packages.fhir.org has these versions with a sha256 other than the one the entry pins (or the "
                   "entry pins none), so they are not moved to the registry. A person decides: keep the pinned "
                   "build, or replace the entry (and, on a target that installed it, the package) by hand.")
        out.append("")
        for r, sha in sorted(p.differs.items()):
            out.append(f"- `{r}`: packages.fhir.org has `{sha}`")
        out.append("")
    if p.pins:
        out.append("## sha256 added")
        out.append("")
        out.append("These versions are now on packages.fhir.org; their sha256, of the package as served to this "
                   "run, is added:")
        out.append("")
        out.extend(f"- `{r}`: `{sha}`" for r, sha in sorted(p.pins.items()))
        out.append("")
    out.extend(not_checked_lines(p))
    out.append("## Catalogue checks after this change")
    out.append("")
    if problems:
        out.append("`python scripts/ig_catalogue.py --check` reports these; resolve them on this branch:")
        out.append("")
        out.extend(f"- {line}" for line in problems)
    else:
        out.append("`python scripts/ig_catalogue.py --check` finds no problems. The dependency check "
                   "(`--check-deps`) runs in CI.")
    out.append("")
    out.append("## CI")
    out.append("")
    out.append("This PR was opened with the workflow's `GITHUB_TOKEN`, so GitHub starts no workflow for it, "
               "and `Validate IG Catalogue` has not run. **Close and reopen the PR** (or push a commit to it) "
               "to run the checks. Do the same after the watcher updates the branch again.")
    out.append("")
    out.append("## Declining a version")
    out.append("")
    out.append("Closing this PR declines nothing: the next run opens a new one. To decline a version for good, "
               "remove its entry on this branch and add the version to `watch.<package>.ignore` in igs.yaml "
               "(or do that on main in a separate PR). To stop proposing a shared dependency for `smile`, set "
               "`watch.<package>.targets`; to stop watching a package, set `watch.<package>.enabled: false`.")
    if run_url:
        out.append("")
        out.append(f"Watcher run: {run_url}")
    return "\n".join(out) + "\n"


def not_checked_lines(p: Plan) -> list[str]:
    """The packages this run did not read, for the PR body and run summary."""
    out = []
    if p.skipped:
        out.append("**Not checked this run**: packages.fhir.org could not be read for these packages, so any new "
                   "version of theirs is missing here; the next run tries again.")
        out.append("")
        out.extend(f"- `{package}`: {why}" for package, why in sorted(p.skipped.items()))
        out.append("")
    if p.ignored:
        out.append("Skipped by `watch.<package>.ignore` in igs.yaml: " + ", ".join(f"`{r}`" for r in p.ignored) + ".")
        out.append("")
    if p.unwatched:
        out.append("Not watched (`watch.<package>.enabled: false`): " + ", ".join(f"`{x}`" for x in p.unwatched) + ".")
        out.append("")
    return out


def run_summary(result: "Result") -> str:
    """Markdown for the workflow run's summary page."""
    out = ["## IG version watcher", ""]
    if result.held:
        event, start, end = result.held
        out.append(f"Held: inside the {event} freeze ({start.isoformat()} to {end.isoformat()}); nothing read.")
        return "\n".join(out) + "\n"
    p = result.plan
    if p.empty():
        out.append("No new versions.")
    for a in p.additions:
        out.append(f"- add `{c.entry_ref(a.entry)}`, targets {', '.join(a.entry['targets'])}")
    for e in p.promotions:
        out.append(f"- from packages.fhir.org now: `{c.entry_ref(e)}`")
    for r in sorted(p.pins):
        out.append(f"- sha256 added: `{r}`")
    for r in sorted(p.differs):
        out.append(f"- not promoted, other bytes on packages.fhir.org: `{r}`")
    out.append("")
    out.extend(not_checked_lines(p))
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- run


@dataclass
class Result:
    held: tuple | None = None
    plan: Plan | None = None
    title: str = ""
    body: str = ""

    @property
    def changed(self) -> bool:
        return self.plan is not None and not self.plan.empty()


def run(*, catalogue: Path = c.CATALOGUE, rendered: Path = c.RENDERED, events_dir: Path = c.EVENTS_DIR,
        fetch: c.Fetch = c.http_get, now: dt.datetime | None = None,
        dry_run: bool = False, seeded: list[dict] | None = None, run_url: str | None = None, log=print) -> Result:
    now = now or dt.datetime.now(dt.timezone.utc)
    held = active_freeze(now, events_dir)
    if held:
        event, start, end = held
        log(f"held: inside the {event} freeze ({start.isoformat()} to {end.isoformat()}); no PR")
        return Result(held=held)

    text = catalogue.read_text(encoding="utf-8")
    data = c.load(text)
    found = c.problems(data, seeded=seeded)
    if found:
        raise WatchError("igs.yaml has problems on main; fix them first: " + "; ".join(found))
    fetch = cached(fetch)
    p = plan(data, fetch, log=log)
    for e in p.published_planned:
        log(f"published: planned {c.entry_ref(e)} is on packages.fhir.org; igs.yaml already holds it")
    if p.empty():
        log("no new versions")
        return Result(plan=p)

    new_text = edit_text(text, data, p)
    new = c.load(new_text)
    for a in p.additions:
        log(f"add: {c.entry_ref(a.entry)} targets {', '.join(a.entry['targets'])}")
    for e in p.promotions:
        log(f"from the registry now: {c.entry_ref(e)} (was {e['source']})")
    for r, sha in p.pins.items():
        log(f"sha256 added: {r} {sha}")
    problems = c.problems(new, seeded=seeded)
    result = Result(plan=p, title=pr_title(p, new), body=pr_body(p, new, fetch, problems, run_url))
    if dry_run:
        log("dry run: igs.yaml and igs.json not written")
        return result
    catalogue.write_text(new_text, encoding="utf-8")
    rendered.write_text(c.render_json(new, events_dir), encoding="utf-8")
    log(f"wrote {catalogue.name} and {rendered.name}")
    for rel in p.removed_files():
        (catalogue.parent / rel).unlink(missing_ok=True)
        log(f"removed {rel}")
    return result


def cached(fetch: c.Fetch) -> c.Fetch:
    """fetch, reading each URL once (a new version's package is read for its
    sha256 and again for the PR body)."""
    seen: dict[str, bytes] = {}

    def get(url: str) -> bytes:
        if url not in seen:
            seen[url] = fetch(url)
        return seen[url]
    return get


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print what would change; write nothing")
    parser.add_argument("--body", type=Path, help="write the PR body here")
    parser.add_argument("--github-output", type=Path, default=os.environ.get("GITHUB_OUTPUT") or None)
    parser.add_argument("--summary", type=Path, default=os.environ.get("GITHUB_STEP_SUMMARY") or None,
                        help="append a Markdown summary of the run here")
    parser.add_argument("--run-url", help="link to the workflow run, for the PR body")
    args = parser.parse_args(argv)

    try:
        result = run(dry_run=args.dry_run, run_url=args.run_url)
    except (WatchError, c.CatalogueError, OSError, yaml.YAMLError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    skipped = result.plan.skipped if result.plan else {}
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for package, why in sorted(skipped.items()):
            print(f"::warning::{package} not checked: packages.fhir.org could not be read ({why})")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as f:
            f.write(run_summary(result))
    if args.dry_run and result.changed:
        print(f"\n--- PR title: {result.title}\n")
        print(result.body)
    if args.body and result.changed:
        args.body.write_text(result.body, encoding="utf-8")
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as f:
            f.write(f"changed={'true' if result.changed and not args.dry_run else 'false'}\n")
            f.write(f"held={'true' if result.held else 'false'}\n")
            f.write(f"skipped={len(skipped)}\n")
            f.write(f"title={result.title}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
