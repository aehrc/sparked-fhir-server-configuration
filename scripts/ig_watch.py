#!/usr/bin/env python3
"""Find new published versions of the catalogue's packages (ADR 0005, Watcher).

For each package in igs.yaml, read its packument from packages.fhir.org (GET:
the registry answers 404 to HEAD) and add one entry per published version
that is newer than the newest version the catalogue holds for that package.
Older versions the catalogue lacks are left alone: no backfill. A new entry
takes the targets (and the smile install mode) of the package's newest entry,
comes from the registry, and moves no unversioned_default: the person who
merges the PR decides both.

A version the catalogue already holds as a planned release is not added
again. If that planned entry names a source outside the registry (a staging
package), the entry now comes from the registry; its planned block stays
until aehrc/sparked-status shows the version through every release stage
(igs.schema.json).

igs.yaml is edited as text, so its comments and layout survive, and the
result is parsed back and compared with the intended data before anything is
written. igs.json is re-rendered as scripts/ig_catalogue.py does.

Inside an event freeze (any events/*.yaml whose freeze window holds the
current time) it changes nothing: every automated step holds in a freeze
(runbook constraint 9).

Usage:
  python scripts/ig_watch.py --dry-run          # print what a run would add
  python scripts/ig_watch.py --body BODY.md     # edit igs.yaml and igs.json,
                                                # write the PR body
  python scripts/ig_watch.py --declined REF ... # skip versions a person
                                                # declined (<package>#<version>)

With --github-output (or $GITHUB_OUTPUT), it writes changed, held and title.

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
# A marker in the PR body listing the versions it proposes, so the workflow
# can tell which versions a closed (declined) PR held.
MARKER = "ig-watch-versions:"


class WatchError(Exception):
    pass


# ---------------------------------------------------------------- versions


def version_key(version: str) -> tuple:
    """Semantic Versioning 2.0.0 precedence: a pre-release sorts before its
    release, numeric identifiers before alphanumeric ones, and identifiers
    compare left to right (3.0.0-ballot1 < 3.0.0-preview1 < 3.0.0)."""
    m = VERSION_RE.match(version)
    if not m:
        raise WatchError(f"{version} is not a package version")
    major, minor, patch, pre = m.groups()
    if pre is None:
        return int(major), int(minor), int(patch), 1, ()
    ids = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return int(major), int(minor), int(patch), 0, ids


def newest(entries: list[dict]) -> dict:
    return max(entries, key=lambda e: version_key(e["version"]))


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
    after: dict  # the package's newest entry, whose targets it copies


@dataclass
class Plan:
    additions: list[Addition] = field(default_factory=list)
    promotions: list[dict] = field(default_factory=list)  # planned entries now on the registry, source dropped
    published_planned: list[dict] = field(default_factory=list)  # planned entries now on the registry, unchanged
    declined: list[str] = field(default_factory=list)

    def empty(self) -> bool:
        return not (self.additions or self.promotions)


def new_entry(package: str, version: str, after: dict) -> dict:
    entry = {"package": package, "version": version, "targets": list(after["targets"])}
    if "smile" in after["targets"]:
        # The install mode and dependency fetch are per package (STORE_ONLY
        # for a package whose canonical URLs overlap another's). A
        # package_url names one version's file, so it is not copied.
        smile = {k: v for k, v in after.get("smile", {}).items() if k in ("install_mode", "fetch_dependencies")}
        if smile:
            entry["smile"] = smile
    return entry


def plan(data: dict, fetch: c.Fetch = c.http_get, declined: set[str] | None = None, log=print) -> Plan:
    declined = declined or set()
    out = Plan()
    errors = []
    for package in sorted(data["packages"]):
        held = [e for e in data["entries"] if e["package"] == package]
        if not held:
            continue
        try:
            published = {v for v in c.registry_versions(package, fetch) if VERSION_RE.match(v)}
        except (OSError, ValueError, urllib.error.URLError) as err:
            errors.append(f"{package}: packages.fhir.org could not be read ({err})")
            continue
        catalogued = {e["version"] for e in held}
        for e in held:
            if "planned" in e and e["version"] in published:
                if c.is_registry(e):
                    out.published_planned.append(e)
                else:
                    out.promotions.append(e)
        # A planned version not on the registry yet is not the floor: a release
        # before it (a fix to the current one) is still new.
        known = [e for e in held if "planned" not in e or e["version"] in published]
        floor = version_key(newest(known)["version"]) if known else None
        current = [e for e in held if "retired" not in e] or held
        after = newest(current)
        for version in sorted(published - catalogued, key=version_key):
            if floor is not None and version_key(version) <= floor:
                continue
            r = c.ref(package, version)
            if r in declined:
                log(f"skip: {r} was declined (a closed watcher PR proposed it)")
                out.declined.append(r)
                continue
            out.additions.append(Addition(new_entry(package, version, after), after))
    if errors:
        raise WatchError("; ".join(errors))
    return out


def planned_data(data: dict, p: Plan) -> dict:
    """The catalogue the plan should produce, as data."""
    new = copy.deepcopy(data)
    entries = new["entries"]
    for e in p.promotions:
        target = next(x for x in entries if c.entry_ref(x) == c.entry_ref(e))
        del target["source"]
    for a in p.additions:
        last = max(i for i, x in enumerate(entries) if x["package"] == a.entry["package"])
        entries.insert(last + 1, copy.deepcopy(a.entry))
    return new


# ---------------------------------------------------------------- editing igs.yaml as text


def flow(value) -> str:
    """A YAML flow rendering of an entry, in the style igs.yaml uses."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {flow(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(flow(v) for v in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _entries_node(text: str) -> yaml.SequenceNode:
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    for key, value in root.value:
        if key.value == "entries":
            return value
    raise WatchError("igs.yaml has no entries")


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


def edit_text(text: str, data: dict, p: Plan) -> str:
    """Apply the plan to igs.yaml's text, keeping its comments and layout."""
    lines = text.splitlines(keepends=True)
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))
    items = _entries_node(text).value
    by_ref = {f"{_scalar(n, 'package')}#{_scalar(n, 'version')}": n for n in items}
    edits: list[tuple[int, int, str]] = []

    for e in p.promotions:
        node = by_ref[c.entry_ref(e)]
        pairs = node.value
        i = next(i for i, (k, _) in enumerate(pairs) if k.value == "source")
        key, value = pairs[i]
        if node.flow_style:
            # Drop ", source: <url>" (source is never the first key).
            edits.append((pairs[i - 1][1].end_mark.index, value.end_mark.index, ""))
        else:
            first = key.start_mark.line
            indent = key.start_mark.column
            # The comment lines just above it, at its indent, describe the source.
            while first > node.start_mark.line and re.match(rf"^ {{{indent}}}#", lines[first - 1]):
                first -= 1
            last = _end_line(value, lines)
            edits.append((starts[first], starts[last + 1], ""))

    for package in dict.fromkeys(a.entry["package"] for a in p.additions):
        nodes = [n for n in items if _scalar(n, "package") == package]
        last = nodes[-1]
        dash = " " * (last.start_mark.column - 2)
        new_lines = "".join(f"{dash}- {flow(a.entry)}\n" for a in p.additions if a.entry["package"] == package)
        at = starts[_end_line(last, lines) + 1]
        edits.append((at, at, new_lines))

    for start, end, replacement in sorted(edits, key=lambda x: x[0], reverse=True):
        text = text[:start] + replacement + text[end:]

    want = planned_data(data, p)
    got = c.load(text)
    if got != want:
        raise WatchError("editing igs.yaml as text did not give the intended catalogue; edit it by hand")
    return text


# ---------------------------------------------------------------- PR body


def dependency_lines(entry: dict, data: dict, added: set[str], fetch: c.Fetch) -> list[str]:
    url = c.package_url(entry)
    try:
        declared = c.declared_dependencies(fetch(url))
    except (OSError, ValueError, KeyError, tarfile.TarError, c.CatalogueError, urllib.error.URLError) as err:
        return [f"  - could not read package.json from {url} ({err})"]
    if not declared:
        return ["  - none declared"]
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
    return out


def pr_title(p: Plan, data: dict) -> str:
    names = [f"{data['packages'][a.entry['package']]['title']} {a.entry['version']}" for a in p.additions]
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
        "targets (and smile install mode) of its package's newest entry, comes from the registry, and moves no "
        "`unversioned_default`. Edit igs.yaml on this branch, re-render igs.json "
        "(`python scripts/ig_catalogue.py`) and push; once a person has pushed, the watcher leaves the branch "
        "alone. Merging opens each version's IG Release Tracking issue.",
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
            out.append(f"- Targets: {', '.join(e['targets'])} (copied from {a.after['version']})")
            if "smile" in e:
                out.append(f"- Smile install settings (copied from {a.after['version']}): {flow(e['smile'])}")
            out.append("- Declared dependencies:")
            out.extend(dependency_lines(e, new, added, fetch))
            out.append("")
    if p.promotions:
        out.append("## Planned versions now on packages.fhir.org")
        out.append("")
        out.append("These planned entries named a source outside the registry; they now come from the registry. "
                   "Their `planned` block stays until sparked-status shows the version through every release "
                   "stage. Check that any `smile.package_url` still names the copy Smile should install.")
        out.append("")
        for e in p.promotions:
            out.append(f"- `{c.entry_ref(e)}` (was `{e['source']}`)")
        out.append("")
    if p.declined:
        out.append("Not proposed again, because a closed watcher PR held them: "
                   + ", ".join(f"`{r}`" for r in p.declined)
                   + ". Add one to igs.yaml by hand to take it after all.")
        out.append("")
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
    out.append("To decline a version, close this PR: the watcher does not propose a version a closed watcher "
               "PR held again, unless it is added by hand.")
    if run_url:
        out.append("")
        out.append(f"Watcher run: {run_url}")
    refs = sorted(added | {c.entry_ref(e) for e in p.promotions})
    out.append("")
    out.append(f"<!-- {MARKER} {' '.join(refs)} -->")
    return "\n".join(out) + "\n"


def declined_from_bodies(bodies: list[str]) -> set[str]:
    out: set[str] = set()
    for body in bodies:
        for m in re.finditer(rf"<!-- {re.escape(MARKER)} ([^>]*?) -->", body or ""):
            out.update(m.group(1).split())
    return out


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
        fetch: c.Fetch = c.http_get, now: dt.datetime | None = None, declined: set[str] | None = None,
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
    p = plan(data, fetch, declined, log=log)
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
    problems = c.problems(new, seeded=seeded)
    result = Result(plan=p, title=pr_title(p, new), body=pr_body(p, new, fetch, problems, run_url))
    if dry_run:
        log("dry run: igs.yaml and igs.json not written")
        return result
    catalogue.write_text(new_text, encoding="utf-8")
    rendered.write_text(c.render_json(new, events_dir), encoding="utf-8")
    log(f"wrote {catalogue.name} and {rendered.name}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print what would change; write nothing")
    parser.add_argument("--body", type=Path, help="write the PR body here")
    parser.add_argument("--declined", nargs="*", default=[], help="<package>#<version> not to propose")
    parser.add_argument("--declined-bodies", type=Path,
                        help="a JSON list of closed watcher PR bodies; their versions are not proposed")
    parser.add_argument("--github-output", type=Path, default=os.environ.get("GITHUB_OUTPUT") or None)
    parser.add_argument("--run-url", help="link to the workflow run, for the PR body")
    args = parser.parse_args(argv)

    declined = set(args.declined)
    if args.declined_bodies:
        declined |= declined_from_bodies(json.loads(args.declined_bodies.read_text(encoding="utf-8")))
    try:
        result = run(declined=declined, dry_run=args.dry_run, run_url=args.run_url)
    except (WatchError, c.CatalogueError, OSError, yaml.YAMLError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if args.dry_run and result.changed:
        print(f"\n--- PR title: {result.title}\n")
        print(result.body)
    if args.body and result.changed:
        args.body.write_text(result.body, encoding="utf-8")
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as f:
            f.write(f"changed={'true' if result.changed and not args.dry_run else 'false'}\n")
            f.write(f"held={'true' if result.held else 'false'}\n")
            f.write(f"title={result.title}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
