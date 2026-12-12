#!/usr/bin/env python3
"""Turn an IG Release request (issue form 01) into a catalogue change (ADR 0005).

The slim request form is for the versions the watcher (scripts/ig_watch.py)
cannot see: a package outside packages.fhir.org (a staging or branch build), a
version published before the newest one the catalogue holds, or a package new
to the catalogue. Its issue workflow (.github/workflows/issue-labeled.yml, job
create-ig-pr) reads the form with readIgRequest in scripts/issue_field_checks.js
and hands the fields to this script as a JSON file:

  {"issue": 123, "issue_url": "https://github.com/...", "package": "hl7.fhir.au.core",
   "version": "3.0.0-ballot2", "targets": ["smile", "tx-dev"], "unversioned_default": false,
   "source": "", "planned": ""}

It checks the request, adds one entry to igs.yaml with the watcher's text edit
(so comments and layout survive and the result is parsed back and compared),
and renders igs.json and, when the entry targets smile, the Smile seed
(scripts/smile_seed.py). Everything is rendered and checked in memory first;
nothing is written unless all of it passes. It merges nothing: the PR it is
for is reviewed and merged by a maintainer.

The checks:
  - package id, version and targets as igs.schema.json defines them;
  - the version is not in igs.yaml already;
  - a source URL is https to a host a catalogue package may come from
    (SOURCE_HOSTS, the policy aehrc/fhir-ig-feeder applies), or exactly an
    hl7au branch build on build.fhir.org (ig_catalogue.source_problem), with no
    port or credentials, also after any redirect, and no redirect from or to
    build.fhir.org followed; staging.hl7.org.au is refused (plain http
    only); the package found there must name the requested package id and
    version in its package.json;
  - a branch build targets smile only; its package, read once (streamed, at
    most ig_catalogue.VENDOR_MAX_BYTES, within DOWNLOAD_SECONDS), is committed
    as ig-packages/<package>-<version>.tgz (vendored_file) and no target reads
    its URL (ADR 0005, third amendment);
  - every package read is pinned: the entry's sha256 is of those bytes;
  - with no source, the version is on packages.fhir.org, unless a planned date
    is given that has not gone by (a release announced but not published);
  - the unversioned default can be asked for only with the smile target (ADR
    0006); it moves from the package's current default to the new entry;
  - after the change, igs.yaml passes every check of scripts/ig_catalogue.py
    --check, and the Smile seed renders.

A new entry copies the smile install settings of its package's newest entry,
as the watcher's do. A package new to igs.yaml takes its title from its
package.json (plain words only, else its id), and, with the smile target, a
smile_file_stem made from its id; the reviewer may change either before the
merge. The PR and commit title name a new package by its id. Text from a
package.json reaches the PR body or the issue only in the shapes
igs.schema.json accepts (scripts/ig_watch.py, dependency_lines).

Usage:
  python scripts/ig_request.py REQUEST.json --dry-run    # report; write nothing
  python scripts/ig_request.py REQUEST.json --body BODY.md --paths PATHS.txt \\
      --errors ERRORS.txt                                # write the change

Exit status: 0 done (or a clean dry run); 2 the request was refused, with one
reason per line in --errors (and on stderr); 1 anything else.

Dependencies: PyYAML and jsonschema (events/requirements.txt).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402
import ig_watch as w  # noqa: E402
import smile_seed  # noqa: E402

# The hosts a catalogue package may be downloaded from: the FHIR package
# registry and HL7 Australia's site (the same list as aehrc/fhir-ig-feeder's
# catalogue.SourceHosts), and hl7au branch builds on build.fhir.org, which are
# vendored (ig_catalogue.source_problem holds the whole policy).
SOURCE_HOSTS = c.SOURCE_HOSTS
# Per read of a package: the socket timeout of each read, and the most a whole
# download may take.
READ_TIMEOUT = 60
DOWNLOAD_SECONDS = 300
CHUNK = 64 * 1024
# Longest value echoed back in an error line.
CLIP = 100
# A source URL: the characters a package URL needs, and none that Markdown or
# the PR body's issue link (the first "#<number>") could read: no "@", "#",
# backticks, quotes, angle brackets or backslashes.
SOURCE_URL = re.compile(r"https://[A-Za-z0-9.-]+(/[A-Za-z0-9._~:/?!$&()*+,;=%-]*)?")
# A title taken from a package.json, written into igs.yaml and named in the PR
# body: plain words and punctuation only (no ":" or "/", so no URL), else the
# package id stands in. The PR and commit title name a new package by its id.
TITLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .,;()'&+_-]{0,199}")
EXIT_REFUSED = 2


class RequestError(Exception):
    """The request is refused; each argument is one reason, for the issue."""

    def __init__(self, *reasons: str):
        super().__init__("; ".join(reasons))
        self.reasons = list(reasons)


def clip(value: object, limit: int = CLIP) -> str:
    text = str(value)
    return text if len(text) <= limit else f"{text[:limit]}... ({len(text) - limit} more characters)"


# ---------------------------------------------------------------- the request


@dataclass
class Request:
    issue: int
    issue_url: str
    package: str
    version: str
    targets: list[str]
    unversioned_default: bool = False
    source: str = ""
    planned: str = ""


def _schema() -> dict:
    return json.loads(c.SCHEMA.read_text(encoding="utf-8"))


def source_problem(url: str) -> str | None:
    """Why a source URL is refused, or None (ig_catalogue.source_problem: https,
    no whitespace, no credentials, the default port, a host in SOURCE_HOSTS or
    exactly an allow-listed build.fhir.org branch build; staging.hl7.org.au
    refused by name)."""
    return c.source_problem(url)


def parse_request(raw: dict) -> Request:
    """The request, checked field by field against igs.schema.json. Raises
    RequestError with every problem found."""
    schema = _schema()
    defs = schema["$defs"]
    known_targets = defs["target"]["enum"]
    errors: list[str] = []

    def text(key: str) -> str:
        value = raw.get(key, "")
        if not isinstance(value, str):
            errors.append(f"{key} must be text")
            return ""
        return value.strip()

    package, version, source, planned = text("package"), text("version"), text("source"), text("planned")
    if not package:
        errors.append("Package ID is required")
    elif not re.fullmatch(defs["package_id"]["pattern"], package):
        errors.append(f"Package ID {clip(package)} is not a FHIR package id such as hl7.fhir.au.core "
                      "(lower-case letters, digits and '-', in dot-separated parts)")
    if not version:
        errors.append("Version is required")
    elif not re.fullmatch(defs["version"]["pattern"], version):
        errors.append(f"Version {clip(version)} is not a package version such as 3.0.0 or 3.0.0-ballot2")

    targets = raw.get("targets", [])
    if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
        errors.append("targets must be a list of target names")
        targets = []
    unknown = [t for t in targets if t not in known_targets]
    if unknown:
        errors.append(f"Unknown target {', '.join(clip(t, 40) for t in unknown[:5])}; the targets are "
                      f"{', '.join(known_targets)}")
    if not targets:
        errors.append("Tick at least one target")
    ordered = [t for t in known_targets if t in targets]

    default = raw.get("unversioned_default", False)
    if not isinstance(default, bool):
        errors.append("unversioned_default must be true or false")
        default = False
    if default and "smile" not in targets:
        errors.append("The unversioned default on aucore applies only to a version with the smile target")

    if source:
        why = source_problem(source) or (version and c.version_path_problem(source, version))
        if why:
            errors.append(f"Package source URL {clip(source)} {why}")
        elif (len(source) > defs["https_url"]["maxLength"] or not SOURCE_URL.fullmatch(source)
              or not re.fullmatch(defs["https_url"]["pattern"], source)):
            errors.append(f"Package source URL {clip(source)} is not a URL igs.yaml accepts (letters, digits "
                          "and the punctuation of a URL path; no @, #, quotes or backticks)")
        if c.INFERNO_TARGETS & set(targets):
            errors.append("A version from a package source URL cannot target inferno-dev or inferno: Inferno's "
                          "validator reads packages from packages.fhir.org only (runbook constraint 1)")
        others = [t for t in targets if t not in c.BRANCH_BUILD_TARGETS and t not in c.INFERNO_TARGETS]
        if not why and c.url_host(source) == c.BRANCH_BUILD_HOST and others:
            errors.append(f"A branch build may target {', '.join(c.BRANCH_BUILD_TARGETS)} only, not "
                          f"{', '.join(others)}: its package is vendored for Smile, and tx-dev's feed takes "
                          "published packages only (ADR 0005, third amendment)")
    if planned:
        try:
            if not re.fullmatch(defs["date"]["pattern"], planned):
                raise ValueError
            dt.date.fromisoformat(planned)
        except ValueError:
            errors.append(f"Planned publication date {clip(planned, 40)} is not a date in the form YYYY-MM-DD")

    issue = raw.get("issue")
    issue_url = raw.get("issue_url", "")
    if not isinstance(issue, int) or isinstance(issue, bool) or issue <= 0:
        errors.append("issue must be the issue number")
    if not isinstance(issue_url, str) or not re.fullmatch(defs["https_url"]["pattern"], issue_url):
        errors.append("issue_url must be the issue's https URL")
    if errors:
        raise RequestError(*errors)
    return Request(issue=issue, issue_url=issue_url, package=package, version=version, targets=ordered,
                   unversioned_default=default, source=source, planned=planned)


# ---------------------------------------------------------------- downloads


class _SourceRedirects(urllib.request.HTTPRedirectHandler):
    """Applies the source policy to every redirect, as the feeder does, and
    follows none from or to build.fhir.org: a branch build is read from the
    URL requested, which the entry records and whose size cap and vendoring
    are decided by (package_get)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        why = source_problem(newurl)
        if not why and c.url_host(newurl) == c.BRANCH_BUILD_HOST:
            why = f"is on {c.BRANCH_BUILD_HOST}; a branch build is read from the URL requested, never by a redirect"
        elif not why and c.url_host(req.full_url) == c.BRANCH_BUILD_HOST:
            why = f"leaves {c.BRANCH_BUILD_HOST}; a branch build is read from the URL requested, with no redirect"
        if why:
            raise urllib.error.URLError(f"redirected to {clip(newurl)}, which {why}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read_capped(resp, limit: int, seconds: float = DOWNLOAD_SECONDS) -> bytes:
    """A response body read in chunks, refused as soon as it passes limit bytes
    (or announces more in Content-Length) or the read takes longer than seconds.
    Each read returns what has arrived (read1), so a server that sends a byte
    at a time cannot hold a read past the deadline; one that sends nothing is
    stopped by the socket timeout (READ_TIMEOUT)."""
    length = resp.headers.get("Content-Length") if resp.headers else None
    if length and length.strip().isdigit() and int(length) > limit:
        raise c.CatalogueError(f"larger than {limit} bytes (Content-Length {int(length)})")
    deadline = time.monotonic() + seconds
    read = getattr(resp, "read1", resp.read)
    chunks, total = [], 0
    while chunk := read(CHUNK):
        total += len(chunk)
        if total > limit:
            raise c.CatalogueError(f"larger than {limit} bytes")
        if time.monotonic() > deadline:
            raise c.CatalogueError(f"took longer than {seconds:g} seconds to download")
        chunks.append(chunk)
    return b"".join(chunks)


def source_get(url: str, limit: int = c.MAX_PACKAGE_BYTES) -> bytes:
    """GET a package from a source URL, the policy applied before the request
    and after any redirect, at most limit bytes, streamed, within
    DOWNLOAD_SECONDS."""
    why = source_problem(url)
    if why:
        raise urllib.error.URLError(why)
    opener = urllib.request.build_opener(_SourceRedirects)
    req = urllib.request.Request(url, headers={"User-Agent": c.USER_AGENT, "Accept": "*/*"})
    with opener.open(req, timeout=READ_TIMEOUT) as resp:
        return read_capped(resp, limit)


def package_get(source: str = "") -> c.Fetch:
    """The fetch a run uses: the request's source URL, and any URL outside
    packages.fhir.org, through source_get (a source on packages.fhir.org too,
    so the redirect policy applies to it); the registry's own URLs as
    ig_catalogue reads them. Each URL is read once (the package is read again
    for the PR body)."""
    seen: dict[str, bytes] = {}

    def get(url: str) -> bytes:
        if url not in seen:
            registry = url.startswith(c.REGISTRY + "/") and url != source
            # A branch build is vendored: at most VENDOR_MAX_BYTES.
            limit = c.VENDOR_MAX_BYTES if c.url_host(url) == c.BRANCH_BUILD_HOST else c.MAX_PACKAGE_BYTES
            seen[url] = c.http_get(url) if registry else source_get(url, limit)
        return seen[url]
    return get


# ---------------------------------------------------------------- the change


@dataclass
class Change:
    request: Request
    entry: dict
    title: str
    text: str  # igs.yaml after the change
    data: dict  # the same, parsed
    rendered: str  # igs.json after the change
    seed_writes: smile_seed.Writes = field(default_factory=dict)
    seed_changes: list[str] = field(default_factory=list)
    plan: w.Plan = field(default_factory=w.Plan)
    published: bool = True  # False: a planned version not on packages.fhir.org yet
    notes: list[str] = field(default_factory=list)
    files: c.Files = field(default_factory=dict)  # the vendored package, by path, to commit with the entry


# Renders the Smile seed for a catalogue, given the vendored packages not written yet.
SeedRender = Callable[[dict, c.Files], "tuple[smile_seed.Writes, list[str]]"]


def default_seed_render(data: dict, files: c.Files) -> tuple[smile_seed.Writes, list[str]]:
    return smile_seed.render(data, c.REPO_ROOT, smile_seed.PackageReader(data, files=files))


def file_stem(package: str, taken: set[str]) -> str:
    """A smile_file_stem for a package new to igs.yaml: its id without the
    hl7.fhir. prefix, dots as hyphens (hl7.fhir.au.ereq: au-ereq)."""
    stem = re.sub(r"[^a-z0-9]+", "-", package.removeprefix("hl7.fhir.").lower()).strip("-")
    if not stem or stem in taken:
        raise RequestError(f"{clip(package)} is new to igs.yaml and needs a smile_file_stem; the one made from "
                           f"its id ({stem or 'empty'}) is taken. A maintainer adds the package by hand.")
    return stem


def build(req: Request, text: str, *, fetch: c.Fetch, seed_render: SeedRender = default_seed_render,
          today: dt.date | None = None, seeded: list[dict] | None = None,
          events_dir: Path = c.EVENTS_DIR) -> Change:
    """The catalogue change for a request, rendered in memory. fetch reads
    packages.fhir.org and the source URL (package_get). Raises RequestError
    when the request is refused."""
    today = today or dt.datetime.now(dt.timezone.utc).date()
    data = c.load(text)
    found = c.problems(data, seeded=seeded)
    if found:
        raise c.CatalogueError("igs.yaml has problems on main; fix them first: " + "; ".join(found))
    r = c.ref(req.package, req.version)
    if any(c.entry_ref(e) == r for e in data["entries"]):
        raise RequestError(f"{clip(r)} is already in igs.yaml; there is nothing to add. To change its targets, "
                           "edit its entry in a pull request.")

    notes: list[str] = []
    doc: dict | None = None
    body: bytes | None = None
    published = True
    if req.source:
        try:
            body = fetch(req.source)
            doc = c.package_manifest(body)
        except (OSError, ValueError, KeyError, tarfile.TarError, c.CatalogueError, urllib.error.URLError) as err:
            raise RequestError(f"The package could not be read from {clip(req.source)} ({c.shown(err, CLIP)})") from None
    else:
        try:
            versions = c.registry_versions(req.package, fetch)
        except urllib.error.HTTPError as err:
            if err.code != 404:
                raise
            versions = set()
        if req.version in versions:
            try:
                body = fetch(c.source_url({"package": req.package, "version": req.version}))
                doc = c.package_manifest(body)
            except (OSError, ValueError, KeyError, tarfile.TarError, c.CatalogueError) as err:
                raise RequestError(f"{clip(r)} is listed on packages.fhir.org but its package could not be "
                                   f"read ({c.shown(err, CLIP)})") from None
        elif req.planned and dt.date.fromisoformat(req.planned) >= today:
            published = False
            notes.append(f"{r} is not on packages.fhir.org yet; it is planned for {req.planned}, and "
                         "`ig_catalogue.py --check-deps` fails if it is still missing after that date.")
        else:
            why = (f"a planned date ({req.planned}) that has gone by" if req.planned
                   else "no package source URL or planned date")
            raise RequestError(f"{clip(r)} is not on packages.fhir.org, and the request gives {why}. Give the "
                               "URL of its package.tgz, or the date it is due to be published.")
    if doc is not None and (doc.get("name"), doc.get("version")) != (req.package, req.version):
        # Named only when its package.json gives a package id and version.
        name, version = doc.get("name"), doc.get("version")
        found = (f"is {c.ref(name, version)}" if c.is_package_id(name) and c.is_version(version)
                 else "does not name a FHIR package id and version in its package.json")
        raise RequestError(f"The package found {found}, not the {clip(r)} requested")

    held = [e for e in data["entries"] if e["package"] == req.package]
    plan = w.Plan()
    new_package = req.package not in data["packages"]
    if new_package:
        if doc is None:
            raise RequestError(f"{clip(req.package)} is new to igs.yaml, so its package must be readable now "
                               "(on packages.fhir.org or at its source URL) to name it")
        title = doc.get("title") if isinstance(doc.get("title"), str) else ""
        title = " ".join(title.split())
        if not TITLE.fullmatch(title):
            title = req.package
        line: dict = {"title": title}
        if "smile" in req.targets:
            taken = {p.get("smile_file_stem") for p in data["packages"].values()}
            line["smile_file_stem"] = file_stem(req.package, taken)
        plan.new_packages[req.package] = line
        notes.append(f"{req.package} is new to igs.yaml: its title (`{title}`) comes from its package.json"
                     + (f", and its smile_file_stem ({line['smile_file_stem']}) from its id; it names the seed "
                        "files and cannot change once seeded, so change it now if it should differ"
                        if "smile_file_stem" in line else "") + ".")

    after = w.newest([e for e in held if "retired" not in e] or held) if held else {}
    base = w.new_entry(req.package, req.version, after, req.targets)
    entry: dict = {"package": req.package, "version": req.version}
    if req.source:
        entry["source"] = req.source
    files: c.Files = {}
    if body is not None:
        # The pin: the bytes read once, now. A branch build's are committed
        # with the entry, and no target reads its URL again (ADR 0005, third
        # amendment).
        entry["sha256"] = c.sha256_hex(body)
        if c.is_branch_build(entry):
            if len(body) > c.VENDOR_MAX_BYTES:
                raise RequestError(f"The package at {clip(req.source)} is larger than {c.VENDOR_MAX_BYTES} bytes, "
                                   "the most a vendored package may be")
            entry["vendored_file"] = c.vendored_file(entry)
            files[entry["vendored_file"]] = body
            notes.append(f"The package is vendored: its bytes, read once from the branch build, are committed as "
                         f"`{entry['vendored_file']}` ({len(body)} bytes), and no target reads the URL. A later "
                         "build of the same version is not taken by a new request, which refuses a version "
                         "igs.yaml holds: a pull request replaces the file and the sha256 by hand.")
    entry["targets"] = base["targets"]
    if req.unversioned_default:
        entry["unversioned_default"] = True
        plan.cleared_defaults = [e for e in held if e.get("unversioned_default")]
    if "smile" in base:
        entry["smile"] = base["smile"]
    if req.planned:
        entry["planned"] = {"expected": req.planned, "source": req.issue_url, "confirmed": today.isoformat()}
    plan.additions.append(w.Addition(entry, after))

    try:
        new_text = w.edit_text(text, data, plan)
    except w.WatchError as err:
        raise c.CatalogueError(str(err)) from None
    new = c.load(new_text)
    found = c.problems(new, seeded=seeded, files=files)
    if found:
        raise RequestError(*(f"With this entry, igs.yaml fails its checks: {clip(p, 300)}" for p in found))

    # A new package's title comes from its package.json: the PR and commit
    # title name it by its id instead.
    change = Change(request=req, entry=entry,
                    title=req.package if new_package else new["packages"][req.package]["title"], text=new_text,
                    data=new, rendered=c.render_json(new, events_dir), plan=plan, published=published, notes=notes,
                    files=files)
    if "smile" in req.targets:
        try:
            change.seed_writes, change.seed_changes = seed_render(new, files)
        except smile_seed.SeedError as err:
            raise RequestError(f"The Smile seed does not render with this entry: {clip(err, 300)}") from None
    return change


# ---------------------------------------------------------------- the PR


def pr_title(change: Change) -> str:
    return f"Add {change.title} {change.request.version} to the IG catalogue"


def pr_body(change: Change, paths: list[str], fetch: c.Fetch, run_url: str | None = None,
            freeze: tuple[str, dt.datetime, dt.datetime] | None = None, dry_run: bool = False) -> str:
    req, e = change.request, change.entry
    r = c.entry_ref(e)
    # The first "#<number>" in the body names the issue (pr-merged.yml reads it).
    out = [
        f"Requested in #{req.issue}: adds `{r}` to the IG catalogue (ADR 0005, the slim request form). "
        "Opened by the IG Release request automation (`.github/workflows/issue-labeled.yml`, "
        "`scripts/ig_request.py`); a maintainer reviews and merges it. Merging opens the version's IG Release "
        "Tracking issue" + (" and, through the Smile seed, rolls aucore." if "smile" in e["targets"] else "."),
        "",
        "## The entry",
        "",
        "```yaml",
        f"- {w.flow(e)}",
        "```",
        "",
        f"- Targets: {', '.join(e['targets'])}",
        f"- Source: {'`' + e['source'] + '`' if 'source' in e else 'packages.fhir.org'}",
    ]
    if "sha256" in e:
        out.append(f"- sha256: `{e['sha256']}`, of the bytes read from the source for this PR")
    if "vendored_file" in e:
        out.append(f"- Vendored: `{e['vendored_file']}`, committed in this PR; every target reads it, never the "
                   "source URL")
    if "smile" in e:
        out.append(f"- Smile install settings, copied from {change.plan.additions[0].after['version']}: "
                   f"{w.flow(e['smile'])}")
    if e.get("unversioned_default"):
        moved = ", ".join(f"`{c.entry_ref(x)}`" for x in change.plan.cleared_defaults)
        out.append("- Unversioned default on aucore: this version" + (f", in place of {moved}" if moved else "")
                   + " (ADR 0006)")
    elif "smile" in e:
        d = c.unversioned_defaults(change.data).get(e["package"])
        if d and c.installs(e):
            out.append(f"- Unversioned default on aucore: stays `{c.entry_ref(d[0])}`; the restore run after the "
                       "roll re-saves it (ADR 0006)")
    if "planned" in e:
        out.append(f"- Planned: expected {e['planned']['expected']} (the request's date)")
    out.extend(f"- Note: {n}" for n in change.notes)
    out += ["", "## Declared dependencies", ""]
    if change.published:
        out.extend(line.removeprefix("  ") for line in
                   w.dependency_lines(e, change.data, {r}, fetch, change.files))
    else:
        out.append("- not read: the version is not published yet")
    out += ["", "## What was rendered", ""]
    out.extend(f"- `{p}`" for p in paths)
    if change.seed_changes:
        out += ["", "Smile seed (`python scripts/smile_seed.py`):", ""]
        out.extend(f"- {line}" for line in change.seed_changes)
    checks = "`python scripts/ig_catalogue.py --check` and `python scripts/smile_seed.py --check`"
    out += [
        "",
        (f"Nothing is written in a preview; {checks} run on the change when the PR is opened." if dry_run else
         f"{checks} passed on this branch before the PR was opened.")
        + " The dependency checks (`--check-deps`) run in CI.",
        "",
        "## Before merging",
        "",
        "- Check the targets and the unversioned default against the request and the runbook's scope table "
        "(`docs/runbooks/ig-release.md`).",
    ]
    if "vendored_file" in e and "smile" in e["targets"]:
        out.append(f"- **Apply `smile/terraform` from this branch before merging.** It uploads `{e['vendored_file']}` "
                   "to the customerlib bucket (`smile/terraform/ig-packages.tf`). The merge rolls aucore, and its "
                   "copyFiles fetches the package from there: a pod whose object is missing does not start.")
    if "smile" in e:
        out.append("- Resolve every declared dependency marked in bold above: a smile entry at the declared "
                   "version, or a reviewed `dependency_overrides` entry (for `hl7.fhir.uv.extensions.r4`, after "
                   "the ADR 0004 content diff).")
    out += [
        "- This PR was opened with the workflow's `GITHUB_TOKEN`, so GitHub starts no workflow for it and "
        "`Validate IG Catalogue` has not run. **Close and reopen the PR** (or push a commit to it) to run it.",
    ]
    if freeze:
        event, start, end = freeze
        out.append(f"- **Inside the {event} freeze** ({start.isoformat()} to {end.isoformat()}): do not merge a "
                   "change that rolls a service until it ends (runbook constraint 9).")
    if run_url:
        out += ["", f"Workflow run: {run_url}"]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- run


def changed_paths(change: Change) -> list[str]:
    """The paths the change writes, relative to the repository root."""
    return ([c.CATALOGUE.name, c.RENDERED.name] + sorted(change.files)
            + sorted(str(p) for p in change.seed_writes))


def write(change: Change, root: Path = c.REPO_ROOT) -> list[str]:
    """Write igs.yaml, igs.json, the vendored package and the seed under root.
    Returns changed_paths."""
    (root / c.CATALOGUE.name).write_text(change.text, encoding="utf-8")
    (root / c.RENDERED.name).write_text(change.rendered, encoding="utf-8")
    for rel, body in change.files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    smile_seed.write(root, change.seed_writes)
    return changed_paths(change)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("request", type=Path, help="the request, as JSON (see above)")
    parser.add_argument("--dry-run", action="store_true", help="report what would change; write nothing")
    parser.add_argument("--body", type=Path, help="write the PR body here")
    parser.add_argument("--paths", type=Path, help="write the paths changed here, one per line")
    parser.add_argument("--errors", type=Path, help="write the reasons a request is refused here, one per line")
    parser.add_argument("--github-output", type=Path, default=os.environ.get("GITHUB_OUTPUT") or None)
    parser.add_argument("--run-url", help="link to the workflow run, for the PR body")
    args = parser.parse_args(argv)

    try:
        raw = json.loads(args.request.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise RequestError("the request must be a JSON object")
        req = parse_request(raw)
        fetch = package_get(req.source)
        change = build(req, c.CATALOGUE.read_text(encoding="utf-8"), fetch=fetch)
    except RequestError as err:
        for reason in err.reasons:
            print(f"refused: {reason}", file=sys.stderr)
        if args.errors:
            args.errors.write_text("\n".join(err.reasons) + "\n", encoding="utf-8")
        return EXIT_REFUSED
    except (c.CatalogueError, smile_seed.SeedError, OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    paths = changed_paths(change)
    body = pr_body(change, paths, fetch, args.run_url, w.active_freeze(dt.datetime.now(dt.timezone.utc)),
                   dry_run=args.dry_run)
    if args.dry_run:
        print(f"--- PR title: {pr_title(change)}\n")
        print(body)
        print("dry run: nothing written")
        return 0
    paths = write(change)
    for p in paths:
        print(f"wrote {p}")
    if args.body:
        args.body.write_text(body, encoding="utf-8")
    if args.paths:
        args.paths.write_text("".join(f"{p}\n" for p in paths), encoding="utf-8")
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as f:
            f.write(f"title={pr_title(change)}\n")
            f.write(f"ref={c.entry_ref(change.entry)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
