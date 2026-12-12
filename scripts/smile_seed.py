#!/usr/bin/env python3
"""Render Smile CDR's package seed from the IG catalogue, igs.yaml (ADR 0005).

From the catalogue entries that target smile and are not retired, this writes:

  smile/module-config/packages/package-<stem>-<version>.json  one package spec per entry
  smile/module-config/simplified-multinode.yaml               aucore's startup_installation_specs,
                                                              and its copyFiles sources for the
                                                              vendored packages
  smile/module-config/values-common.yaml                      the mappedFiles registrations
  smile/deploy/mapped-files.yaml                              through render_smile_mapped_files.py
  smile/terraform/ig-packages.tf                              the upload of each vendored package

smile/terraform/main.tf names no package file: it reads smile/deploy/mapped-files.yaml.

A vendored entry (vendored_file in igs.yaml, ADR 0005, third amendment) reaches
Smile through the customerlib bucket, as the generator jars do: ig-packages.tf
uploads ig-packages/<package>-<version>.tgz to /smile/<package>-<version>.tgz
there, aucore's copyFiles fetches that object into customerlib, and the package
spec installs it with a file: packageUrl. A new copyFiles source takes the bucket
of aucore's existing sources (they must all name one); the Terraform names it
local.customerlib_bucket. Other copyFiles sources (the jars) are kept as they are.

A merge to main is the deploy: Argo CD renders these files and rolls aucore, so
any byte this script changes restarts Smile CDR, and a bad seed aborts its
startup. It therefore keeps what is already there in the order it is in, and
only adds and drops:

  - An entry already seeded keeps its place. A new entry goes in just before
    the first seeded entry that has to follow it (a newer version of its
    package, or an entry that declares it), or at the end, and after every
    entry it has to follow (an older version of its package, or a dependency
    it declares, unless ORDER_EXCEPTIONS excuses the pair). A package's
    versions install oldest first, in ig_catalogue.version_key's order (FHIR
    package version order, prereleases in HL7 AU publication order: draft,
    ballot, preview), so the newest is installed last (ADR 0006); igs.yaml
    lists them in that order too (ig_catalogue.py checks it). Placing a new
    entry reads the declared dependencies of every smile entry from its
    package.json, so a run that adds one needs the network. An entry the
    registry does not have yet, because it is planned or seeded from a file:
    URL, is skipped with a note, as ig_catalogue.py --check-deps skips it.
  - A newer version never replaces an older one. An entry leaves the seed, and
    its package file and registrations go, only when it is retired. A seeded
    or mounted package whose entry is gone, or lost its smile target without
    being retired, is an error, not a removal.
  - smile_unseeded_files in igs.yaml lists package files that are mounted but
    not seeded by aucore; they stay as they are. So does the file of a retired
    entry that another (disabled) node's seed still names: aucore stops
    seeding it, and it stays mounted until that node no longer names it.
  - In values-common.yaml only the package registrations change: a new one
    follows the last registration, a dropped one goes, and every other line
    (comments, other mapped files) stays where it is. A mappedFiles block this
    script cannot edit line by line is refused.

Everything is rendered in memory and checked before any file is written.

Usage:
  python scripts/smile_seed.py               # write the files
  python scripts/smile_seed.py --check       # CI, offline: exit 1 when the committed
                                             # files differ from the render, or a
                                             # package's versions are seeded out of order
  python scripts/smile_seed.py --check-deps  # CI, network: exit 1 when a seeded entry
                                             # installs before a dependency it declares

Dependencies: PyYAML and jsonschema (events/requirements.txt).
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import stat
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import IO, Callable

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402
import render_smile_mapped_files as mapped  # noqa: E402
from update_node_packages import find_node_package_spec_line  # noqa: E402

REPO_ROOT = c.REPO_ROOT
PACKAGES = Path("smile") / "module-config" / "packages"
MULTINODE = mapped.MULTINODE
VALUES = mapped.VALUES
MAPPED_OUT = mapped.OUT.relative_to(mapped.ROOT)
NODE = c.SMILE_NODE
SEED_PREFIX = c.SEED_PREFIX
SEEDING = mapped.SEEDING
SPEC_KEY = "package_registry.startup_installation_specs"
PACKAGE_FILE = mapped.PACKAGE_FILE
# The Terraform that uploads each vendored package aucore seeds to the
# customerlib bucket, and the key prefix copyFiles fetches it from there by
# (the generator jars' prefix).
TF_FILE = Path("smile") / "terraform" / "ig-packages.tf"
COPY_PREFIX = "/smile/"

# Seeded entries that install before a dependency they declare, kept because
# reordering the seed rolls aucore. --check-deps fails on any other, and on an
# exception the seed no longer needs. (dependent, dependency): why.
ORDER_EXCEPTIONS = {
    ("hl7.fhir.au.ps#1.0.0", "hl7.fhir.uv.ips#2.0.1"): (
        "AU PS 1.0.0 was seeded before IPS 2.0.1 (#47, #171). IPS 2.0.1 is STORE_ONLY with "
        "fetchDependencies, so its resources are not installed either way; move it ahead of AU PS 1.0.0 "
        "in a roll that is happening anyway, then drop this exception."
    ),
}

# ref -> that package's declared dependencies {package: version}, read on demand;
# None when the package is not on the registry yet and may not be (PackageReader).
Declared = Callable[[str], "dict[str, str] | None"]
# Opens a URL for reading, as a binary stream.
Opener = Callable[[str], IO[bytes]]


class SeedError(Exception):
    pass


# ---------------------------------------------------------------- what the catalogue wants


def file_name(data: dict, entry: dict) -> str:
    stem = data["packages"][entry["package"]].get("smile_file_stem")
    if not stem:
        raise SeedError(f"{entry['package']}: a package with a smile entry needs smile_file_stem in packages "
                        "(the file is smile/module-config/packages/package-<stem>-<version>.json)")
    return f"package-{stem}-{entry['version']}.json"


def package_json(entry: dict) -> str:
    """The package spec Smile reads, key for key as the seed has always written it."""
    smile = entry.get("smile", {})
    spec = {
        "name": entry["package"],
        "version": entry["version"],
        "installMode": smile.get("install_mode", "STORE_AND_INSTALL"),
        "fetchDependencies": smile.get("fetch_dependencies", False),
    }
    url = c.seed_package_url(entry)
    if url:
        spec["packageUrl"] = url
    return json.dumps(spec, indent=2) + "\n"


def wanted(data: dict) -> dict[str, tuple[dict, str]]:
    """ref -> (entry, file name) for each smile entry that is not retired, in catalogue order."""
    out: dict[str, tuple[dict, str]] = {}
    names: dict[str, str] = {}
    for e in c.smile_entries(data):
        name = file_name(data, e)
        if name in names:
            raise SeedError(f"{c.entry_ref(e)} and {names[name]} both render {name}")
        names[name] = c.entry_ref(e)
        out[c.entry_ref(e)] = (e, name)
    for u in data.get("smile_unseeded_files", []):
        if u["file"] in names:
            raise SeedError(f"smile_unseeded_files: {u['file']} is also the file of {names[u['file']]}")
    return out


def entry_for_file(data: dict, name: str) -> dict | None:
    """The igs.yaml entry, retired or not, whose package file is name."""
    for e in data["entries"]:
        stem = data["packages"].get(e["package"], {}).get("smile_file_stem")
        if stem and f"package-{stem}-{e['version']}.json" == name:
            return e
    return None


def retired_file(data: dict, name: str) -> bool:
    e = entry_for_file(data, name)
    return e is not None and "retired" in e


def leaving(data: dict, name: str, where: str) -> str:
    """Why a package file the seed or mappedFiles names may go: its entry is retired.
    Anything else is a mistake to report, not a removal to make."""
    e = entry_for_file(data, name)
    if e is not None and "retired" in e:
        return f"{c.entry_ref(e)} is retired"
    if e is not None:
        raise SeedError(f"{where} {name}, but {c.entry_ref(e)} no longer targets smile; an entry leaves aucore "
                        "only when it is retired: set retired on it (ADR 0005), or put smile back in its targets")
    raise SeedError(f"{where} {name}, which no igs.yaml entry renders; an entry leaves aucore only when it is "
                    "retired: restore the entry and set retired on it (ADR 0005). A smile_file_stem cannot "
                    "change once its package is seeded")


def kept_for_other_nodes(data: dict, multinode_text: str, files: list[str]) -> list[str]:
    """Package files a node other than aucore still names that are not in files:
    each must be a retired entry's file, which stays mounted as it is (aucore no
    longer seeds it). multinode_text holds aucore's rendered seed."""
    out: list[str] = []
    for m in mapped.SEEDED_FILE.finditer(multinode_text):
        name = m.group(1)
        if name in files or name in out:
            continue
        if not retired_file(data, name):
            raise SeedError(f"{MULTINODE} names {name}, which is neither a smile entry, a retired entry's file, "
                            "nor in smile_unseeded_files; a node would start pointing at a file that is not mounted")
        out.append(name)
    return out


# ---------------------------------------------------------------- seed order


def resolve(data: dict, smile: set[str], dependent: str, package: str, version: str) -> str | None:
    """The smile entry that serves a dependency dependent declares: itself, or
    through an override whose `for` names dependent (an override reviewed for
    other dependents does not apply, as in ig_catalogue.dependency_problems)."""
    r = c.ref(package, version)
    if r in smile:
        return r
    for o in data.get("dependency_overrides", []):
        if c.ref(o["package"], o["version"]) == r and dependent in o["for"] and o["served_by"] in smile:
            return o["served_by"]
    return None


def requirements(data: dict, refs: list[str], declared: Declared) -> dict[str, set[str]]:
    """ref -> the smile entries it declares, directly or through an override;
    empty for a ref whose package.json is not readable yet (declared gives None)."""
    smile = set(wanted(data))
    return {r: {d for p, v in (declared(r) or {}).items() if (d := resolve(data, smile, r, p, v)) and d != r}
            for r in refs}


def split(r: str) -> tuple[str, str]:
    package, _, version = r.partition("#")
    return package, version


def older(a: str, b: str) -> bool:
    """a is an older version of b's package."""
    (pa, va), (pb, vb) = split(a), split(b)
    return pa == pb and c.version_key(va) < c.version_key(vb)


def version_order_problems(seed: list[str]) -> list[str]:
    """Each package's seeded versions oldest first (ADR 0006). Offline."""
    out = []
    for i, r in enumerate(seed):
        later = [s for s in seed[:i] if older(r, s)]
        if later:
            out.append(f"{r} is seeded after {', '.join(later)}, a newer version of its package; older versions "
                       "install first so the newest is installed last (ADR 0006)")
    return out


def dependency_order_problems(data: dict, seed: list[str], declared: Declared) -> list[str]:
    """Each seeded entry after every seeded entry it declares, but for ORDER_EXCEPTIONS.
    Reads every seeded entry's package.json."""
    needs = requirements(data, seed, declared)
    unread = {r for r in seed if declared(r) is None}
    out, used = [], set()
    for i, r in enumerate(seed):
        for d in sorted(needs[r]):
            if d in seed and seed.index(d) > i:
                if (r, d) in ORDER_EXCEPTIONS:
                    used.add((r, d))
                else:
                    out.append(f"{r} is seeded before {d}, which it declares; a package installs after its "
                               "dependencies (reorder the seed by hand, which rolls aucore)")
    for r, d in ORDER_EXCEPTIONS:
        if (r, d) not in used and r not in unread:
            out.append(f"ORDER_EXCEPTIONS in scripts/smile_seed.py lists {r} before {d}, which the seed no longer "
                       "has; remove the exception")
    return out


def seed_order(data: dict, current: list[str], declared: Declared,
               missing: Callable[[list[str]], None] | None = None) -> list[str]:
    """The refs aucore seeds: the current ones, in their order, and the new ones
    placed by their constraints. current holds only wanted refs. declared is
    called only when there is a new entry to place; missing, when given, is
    called with the new refs first (the offline check refuses there)."""
    want = wanted(data)
    seed = list(current)
    problems = version_order_problems(seed)
    if problems:
        raise SeedError("; ".join(problems))
    new = [r for r in want if r not in seed]
    if not new:
        return seed
    if missing:
        missing(new)

    # What check_deps excuses, placement excuses too.
    needs = {r: {d for d in ds if (r, d) not in ORDER_EXCEPTIONS}
             for r, ds in requirements(data, list(want), declared).items()}

    # Among the new entries, dependencies and older versions first; otherwise catalogue order.
    pending, ordered = list(new), []
    while pending:
        ready = [r for r in pending
                 if not any(o != r and (o in needs[r] or older(o, r)) for o in pending)]
        if not ready:
            raise SeedError(f"new smile entries depend on each other in a cycle: {', '.join(pending)}")
        ordered.append(ready[0])
        pending.remove(ready[0])

    for r in ordered:
        after = [s for s in seed if older(s, r) or s in needs[r]]
        before = [s for s in seed if older(r, s) or r in needs[s]]
        pos = min(seed.index(s) for s in before) if before else len(seed)
        low = max(seed.index(s) for s in after) + 1 if after else 0
        if low > pos:
            raise SeedError(f"{r} cannot be placed in the seed: it must follow {', '.join(after)} "
                            f"and precede {', '.join(before)}; reorder the seed by hand, or record the "
                            "dependency it installs before in ORDER_EXCEPTIONS")
        seed.insert(pos, r)
    return seed


# ---------------------------------------------------------------- declared dependencies


def dependency_url(entry: dict, log: Callable[[str], None]) -> str:
    """Where to read an entry's package.json: its https smile.package_url, else its
    source. A file: package_url is a path inside the Smile pod, which this script
    cannot read, so the same package id and version is read from the registry
    (or the source) instead, and the run says so."""
    url = c.package_url(entry)
    seed_url = entry.get("smile", {}).get("package_url", "")
    if seed_url.startswith("file:"):
        log(f"note: {c.entry_ref(entry)} is seeded from {seed_url}, which cannot be read from here; reading its "
            f"declared dependencies from {url}, the same package id and version")
    return url


def open_url(url: str) -> IO[bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": c.USER_AGENT, "Accept": "*/*"})
    return urllib.request.urlopen(req, timeout=120)  # noqa: S310 (https URLs from the catalogue)


def read_declared(stream: IO[bytes]) -> dict[str, str]:
    """The dependencies package/package.json declares, read from a .tgz stream.
    Stops at package.json, which FHIR packages usually carry first, so the rest
    of the package is not downloaded."""
    with tarfile.open(fileobj=stream, mode="r|gz") as tar:
        for member in tar:
            if member.name == "package/package.json":
                f = tar.extractfile(member)
                if f is None:
                    break
                deps = json.load(f).get("dependencies") or {}
                if not isinstance(deps, dict):
                    raise c.CatalogueError("package.json dependencies is not an object")
                return {str(k): str(v) for k, v in deps.items()}
    raise c.CatalogueError("no package/package.json in the package")


class PackageReader:
    """Declared: reads each smile entry's declared dependencies once, when asked.

    An entry read from packages.fhir.org that the registry does not list yet is
    skipped (None, with a note) when it may not be there yet: it is planned, or
    seeded from a file: URL, staged before the registry had it (#157). This is
    the tolerance ig_catalogue.py --check-deps has, which also fails a planned
    version still missing after its expected date. Any other failure, and any
    failure for a version the registry lists, stops the run."""

    def __init__(self, data: dict, opener: Opener = open_url, log: Callable[[str], None] | None = None,
                 files: c.Files | None = None):
        self.entries = {c.entry_ref(e): e for e in c.smile_entries(data)}
        self.opener = opener
        self.files = files
        self.log = log or (lambda line: print(line, file=sys.stderr))
        self.cache: dict[str, dict[str, str] | None] = {}
        self.skipped: list[str] = []

    def __call__(self, r: str) -> dict[str, str] | None:
        if r not in self.cache and "vendored_file" in self.entries[r]:
            # The committed package, which ig_catalogue.py --check holds to its sha256.
            entry = self.entries[r]
            self.log(f"reading declared dependencies of {r} from {entry['vendored_file']}")
            try:
                self.cache[r] = c.declared_dependencies(c.vendored_bytes(entry, self.files))
            except (OSError, ValueError, tarfile.TarError, c.CatalogueError) as err:
                raise SeedError(f"{r}: could not read package.json from {entry['vendored_file']} ({err})") from err
        if r not in self.cache:
            entry = self.entries[r]
            url = dependency_url(entry, self.log)
            self.log(f"reading declared dependencies of {r} from {url}")
            try:
                with self.opener(url) as stream:
                    self.cache[r] = read_declared(stream)
            except Exception as err:  # noqa: BLE001 (any failure here stops the run with its cause)
                why = self.not_published_yet(entry)
                if not why:
                    raise SeedError(f"{r}: could not read package.json from {url} ({err})") from err
                self.log(f"note: {r} is {why} and not on packages.fhir.org yet; its declared dependencies are "
                         "not checked, and not used to place entries, until it is")
                self.cache[r] = None
                self.skipped.append(r)
        return self.cache[r]

    def not_published_yet(self, entry: dict) -> str | None:
        """Why an entry may be missing from the registry (planned, or seeded from
        a file: URL), when it is read from there and the registry does not list it."""
        seed_url = entry.get("smile", {}).get("package_url", "")
        if not c.is_registry(entry) or seed_url.startswith("https://"):
            return None
        why = "planned" if "planned" in entry else "seeded from a file: URL" if seed_url.startswith("file:") else None
        if not why:
            return None
        try:
            with self.opener(f"{c.REGISTRY}/{entry['package']}") as stream:
                versions = json.load(stream).get("versions") or {}
        except Exception:  # noqa: BLE001 (the registry cannot say: the original failure stands)
            return None
        return None if entry["version"] in versions else why


# ---------------------------------------------------------------- simplified-multinode.yaml


def read_seed(text: str) -> tuple[int, int, list[str]]:
    """(line index, indent, file names) of aucore's startup_installation_specs."""
    line, indent, value = find_node_package_spec_line(text, NODE)
    if line < 0:
        raise SeedError(f"{MULTINODE}: no {SPEC_KEY} for node {NODE}")
    names = []
    for spec in value.split():
        if not spec.startswith(SEED_PREFIX):
            raise SeedError(f"{NODE} seed spec {spec} is not under {SEED_PREFIX}")
        names.append(spec.removeprefix(SEED_PREFIX))
    return line, indent, names


def render_multinode(text: str, names: list[str]) -> str:
    line, indent, _ = read_seed(text)
    lines = text.split("\n")
    value = " ".join(SEED_PREFIX + n for n in names)
    lines[line] = f'{" " * indent}{SPEC_KEY}: "{value}"'
    out = "\n".join(lines)
    config = yaml.safe_load(out)["cdrNodes"][NODE]["modules"]["persistence"]["config"]
    if config.get(SPEC_KEY) != value:
        raise SeedError(f"{MULTINODE}: the rendered {NODE} {SPEC_KEY} does not read back as written")
    return out


# ---------------------------------------------------------------- values-common.yaml mappedFiles


class MappedBlock:
    """values-common.yaml's top-level mappedFiles, line by line. A package
    registration is exactly two lines, `<indent>package-<...>.json:` and
    `<deeper indent>path: <SEEDING>`; every other line is kept as it is.
    Anything this cannot edit line by line raises SeedError."""

    def __init__(self, text: str):
        self.lines = text.split("\n")
        heads = [i for i, x in enumerate(self.lines) if re.fullmatch(r"mappedFiles:[ \t]*(#.*)?", x)]
        if len(heads) != 1:
            raise SeedError(f"{VALUES}: expected one top-level `mappedFiles:` line with its entries below it, "
                            f"found {len(heads)}")
        self.start = heads[0]
        end = self.start + 1
        while end < len(self.lines) and not self._top_level(self.lines[end]):
            end += 1
        # Comments and blank lines at column 0 just before the next key lead into it.
        while end > self.start + 1 and (self.lines[end - 1] == "" or self.lines[end - 1].startswith("#")):
            end -= 1
        self.end = end
        self.items: list[tuple[str | None, list[str]]] = []  # (registered name or None, lines)
        self.child = self.path_indent = None
        self._parse()

    @staticmethod
    def _top_level(line: str) -> bool:
        return bool(line) and line[0] not in " \t#"

    def _fail(self, i: int, why: str):
        raise SeedError(f"{VALUES} line {i + 1}: {why}; edit mappedFiles by hand or make it plain "
                        f"`  package-<...>.json:` + `    path: {SEEDING}` pairs")

    def _parse(self):
        current = None  # "package" or "other": the key the deeper lines belong to
        i = self.start + 1
        while i < self.end:
            line = self.lines[i]
            body = line.strip()
            if not body or body.startswith("#"):
                self.items.append((None, [line]))
                i += 1
                continue
            lead = line[:len(line) - len(line.lstrip(" \t"))]
            if "\t" in lead:
                self._fail(i, "a tab in the indentation")
            indent = len(lead)
            if self.child is None:
                self.child = indent
            if indent < self.child:
                self._fail(i, "a line indented less than the mappedFiles entries")
            if indent > self.child:
                if current != "other":
                    self._fail(i, "a package registration with more than its path line")
                self.items.append((None, [line]))
                i += 1
                continue
            key = re.fullmatch(r"(['\"]?)(package-[^\s:'\"]*\.json)\1:(.*)", body)
            if not key:
                current = "other"
                self.items.append((None, [line]))
                i += 1
                continue
            name, rest = key.group(2), key.group(3).strip()
            if key.group(1) or not PACKAGE_FILE.fullmatch(name) or (rest and not rest.startswith("#")):
                self._fail(i, f"{name} is not a plain package registration")
            nxt = self.lines[i + 1] if i + 1 < self.end else ""
            m = re.fullmatch(r"( +)path: (\S+)", nxt)
            if not m or len(m.group(1)) <= indent:
                self._fail(i, f"{name} is not followed by its `path:` line")
            if m.group(2) != SEEDING:
                self._fail(i + 1, f"{name} is mounted at {m.group(2)}, not {SEEDING}")
            self.path_indent = self.path_indent or len(m.group(1))
            if name in self.registered():
                self._fail(i, f"{name} is registered twice")
            self.items.append((name, [line, nxt]))
            current = "package"
            i += 2

    def registered(self) -> list[str]:
        return [name for name, _ in self.items if name]

    def render(self, names: list[str]) -> str:
        """Registrations for names: the registered ones keep their lines and places,
        the others go, and new ones follow the last registration."""
        child = self.child if self.child is not None else 2
        path_indent = self.path_indent or child + 2
        out: list[str] = []
        insert_at = None
        for name, lines in self.items:
            if name is None or name in names:
                out.extend(lines)
            if name:
                insert_at = len(out)
        registered = self.registered()
        new = [x for n in names if n not in registered for x in (f"{' ' * child}{n}:", f"{' ' * path_indent}path: {SEEDING}")]
        at = len(out) if insert_at is None else insert_at
        out[at:at] = new
        return "\n".join(self.lines[:self.start + 1] + out + self.lines[self.end:])


def render_values(text: str, names: list[str]) -> str:
    """values-common.yaml with exactly names registered as package specs, and
    nothing else in the file changed (checked by parsing both)."""
    out = MappedBlock(text).render(names)
    try:
        before = mapped.load_yaml(text, str(VALUES))
        after = mapped.load_yaml(out, str(VALUES))
        got = mapped.registered_packages(out)
    except (mapped.RenderError, yaml.YAMLError) as err:
        raise SeedError(str(err)) from None
    if sorted(got) != sorted(names):
        raise SeedError(f"{VALUES}: the rendered mappedFiles would register {', '.join(sorted(got))}, "
                        f"not {', '.join(sorted(names))}")
    for doc, regs in ((before, MappedBlock(text).registered()), (after, got)):
        doc["mappedFiles"] = {k: v for k, v in (doc.get("mappedFiles") or {}).items() if k not in regs}
    if before != after:
        raise SeedError(f"{VALUES}: rendering the package registrations would change something else in the file")
    return out


# ---------------------------------------------------------------- vendored packages: copyFiles and Terraform


def vendored_smile(data: dict) -> list[dict]:
    """The smile entries (not retired) whose package is committed, in catalogue order."""
    return [e for e in c.smile_entries(data) if "vendored_file" in e]


def copy_path(entry: dict) -> str:
    """The object a vendored package is uploaded to in the customerlib bucket,
    as copyFiles names it: beside the generator jars, under /smile/."""
    return f"{COPY_PREFIX}{c.vendored_name(entry)}"


class CopySources:
    """aucore's copyFiles.customerlib.sources in simplified-multinode.yaml, line by
    line. A source whose path is /smile/<name>.tgz is a vendored package's; this
    adds and drops those and keeps every other line (the generator jars, comments)
    as it is. Anything it cannot edit line by line raises SeedError."""

    def __init__(self, text: str):
        self.text = text
        self.lines = text.split("\n")
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        node = root
        self.items: list[tuple[str | None, list[str]]] = []  # (package file name or None, lines)
        self.at = self.indent = None
        for key in ("cdrNodes", NODE, "copyFiles", "customerlib", "sources"):
            node = self._child(node, key)
            if node is None:
                return
        if not isinstance(node, yaml.SequenceNode) or node.flow_style or not node.value:
            raise SeedError(f"{MULTINODE}: {NODE} copyFiles.customerlib.sources is not a block list of sources")
        starts = [item.start_mark.line for item in node.value]
        self.indent = node.value[0].start_mark.column
        self.buckets = set()
        for i, item in enumerate(node.value):
            if not isinstance(item, yaml.MappingNode) or item.flow_style or item.start_mark.column != self.indent:
                raise SeedError(f"{MULTINODE} line {starts[i] + 1}: a copyFiles source this script cannot edit")
            fields = {k.value: v.value for k, v in item.value if isinstance(v, yaml.ScalarNode)}
            # Up to the next source, so a comment between two sources stays with
            # the one above it; the last ends with its own last line.
            end = starts[i + 1] - 1 if i + 1 < len(starts) else max(v.end_mark.line for _, v in item.value)
            self.buckets.add(fields.get("bucket"))
            path = fields.get("path", "")
            name = path.removeprefix(COPY_PREFIX) if path.startswith(COPY_PREFIX) and path.endswith(".tgz") else None
            if name and (set(fields) != {"type", "bucket", "path"} or fields["type"] != "s3"):
                raise SeedError(f"{MULTINODE} line {starts[i] + 1}: the package source {path} is not a plain "
                                "type/bucket/path s3 source")
            self.items.append((name, self.lines[starts[i]:end + 1]))
        self.first = starts[0]
        self.last = max(v.end_mark.line for _, v in node.value[-1].value)
        if len(self.buckets) != 1 or None in self.buckets:
            raise SeedError(f"{MULTINODE}: {NODE}'s copyFiles sources name {len(self.buckets)} buckets; they share "
                            "one, the customerlib bucket Terraform uploads to")
        self.bucket = next(iter(self.buckets))

    @staticmethod
    def _child(node, key):
        if not isinstance(node, yaml.MappingNode):
            return None
        for k, v in node.value:
            if k.value == key:
                return v
        return None

    def names(self) -> list[str]:
        return [n for n, _ in self.items if n]

    def render(self, names: list[str]) -> str:
        """The file with exactly names as package sources: the present ones keep
        their lines and places, the others go, new ones follow the last source."""
        if self.indent is None:
            if names:
                raise SeedError(f"{MULTINODE}: {NODE} has no copyFiles.customerlib.sources to add "
                                f"{', '.join(names)} to; add the customerlib block by hand first")
            return self.text
        out = [x for n, lines in self.items if n is None or n in names for x in lines]
        dash, key = " " * (self.indent - 2), " " * self.indent
        for n in names:
            if n not in self.names():
                out += [f"{dash}- type: s3", f"{key}bucket: {self.bucket}", f"{key}path: {COPY_PREFIX}{n}"]
        return "\n".join(self.lines[:self.first] + out + self.lines[self.last + 1:])


def render_copy_sources(text: str, names: list[str]) -> str:
    """simplified-multinode.yaml with aucore's package sources exactly names,
    and nothing else in the file changed (checked by parsing both)."""
    block = CopySources(text)
    out = block.render(names)
    if out == text:
        return out

    def without_packages(doc: str) -> tuple[dict, list]:
        data = yaml.safe_load(doc)
        sources = data["cdrNodes"][NODE]["copyFiles"]["customerlib"]["sources"]
        packages = [s["path"].removeprefix(COPY_PREFIX) for s in sources
                    if str(s.get("path", "")).startswith(COPY_PREFIX) and str(s["path"]).endswith(".tgz")]
        data["cdrNodes"][NODE]["copyFiles"]["customerlib"]["sources"] = [
            s for s in sources if s.get("path", "").removeprefix(COPY_PREFIX) not in packages]
        return data, packages

    before, _ = without_packages(text)
    after, got = without_packages(out)
    if got != [n for n in block.names() if n in names] + [n for n in names if n not in block.names()]:
        raise SeedError(f"{MULTINODE}: the rendered copyFiles would fetch {', '.join(got) or 'no package'}, "
                        f"not {', '.join(names)}")
    if before != after:
        raise SeedError(f"{MULTINODE}: rendering the copyFiles package sources would change something else")
    return out


TF_HEADER = """\
# GENERATED by scripts/smile_seed.py from igs.yaml. Do not edit by hand: edit
# igs.yaml, run the script and commit both. CI (Validate IG Catalogue,
# smile_seed.py --check) fails a pull request whose copy here is stale.
#
# One object per vendored IG package aucore seeds (vendored_file in igs.yaml,
# ADR 0005, third amendment): the committed ig-packages/<package>-<version>.tgz,
# uploaded to the customerlib bucket under the key aucore's copyFiles fetches
# into customerlib (smile/module-config/simplified-multinode.yaml), where its
# seed installs it with a file: packageUrl. The bucket is local.customerlib_bucket
# (main.tf).
#
# Apply this before merging a catalogue change that adds one: the merge rolls
# aucore through Argo CD, and a pod whose copyFiles object is missing does not
# start (the old pod keeps serving).
"""


def tf_name(entry: dict) -> str:
    return "ig_package_" + re.sub(r"[^a-z0-9]+", "_", c.vendored_name(entry).removesuffix(".tgz").lower()).strip("_")


def render_tf(entries: list[dict]) -> str:
    out = [TF_HEADER]
    names: dict[str, str] = {}
    for e in entries:
        name = tf_name(e)
        if name in names:
            raise SeedError(f"{c.entry_ref(e)} and {names[name]} both name the Terraform resource {name}")
        names[name] = c.entry_ref(e)
        src = f"../../{e['vendored_file']}"
        out.append(
            f'\nresource "aws_s3_object" "{name}" {{\n'
            f"  bucket = local.customerlib_bucket\n"
            f'  key    = "{copy_path(e).removeprefix("/")}"\n'
            f'  source = "{src}"\n'
            f'  etag   = filemd5("{src}")\n'
            f"  tags   = local.tags\n"
            f"}}\n"
        )
    return "".join(out)


# ---------------------------------------------------------------- the files


# Repository-relative path -> new content, or None to delete.
Writes = dict[Path, "str | None"]


def render(data: dict, root: Path, declared: Declared,
           missing: Callable[[list[str]], None] | None = None) -> tuple[Writes, list[str]]:
    """The seed for the catalogue, rendered from what is under root, in memory.
    Returns the files that change and a line per change. Writes nothing."""
    want = wanted(data)
    by_name = {name: r for r, (_, name) in want.items()}
    unseeded = [u["file"] for u in data.get("smile_unseeded_files", [])]
    packages_dir = root / PACKAGES
    writes: Writes = {}
    changes: list[str] = []

    def read(rel: Path) -> str:
        return (root / rel).read_text(encoding="utf-8")

    multinode_text = read(MULTINODE)
    _, _, current = read_seed(multinode_text)
    current_refs, dropped = [], []
    for name in current:
        if name in by_name:
            current_refs.append(by_name[name])
        elif name in unseeded and not retired_file(data, name):
            raise SeedError(f"{NODE} seeds {name}, which smile_unseeded_files says {NODE} does not seed")
        else:
            dropped.append((name, leaving(data, name, f"{NODE} seeds")))
    seed = [want[r][1] for r in seed_order(data, current_refs, declared, missing)]
    new_multinode = render_multinode(multinode_text, seed)
    vendored = vendored_smile(data)
    sources = [c.vendored_name(e) for e in vendored]
    before = CopySources(new_multinode).names()
    new_multinode = render_copy_sources(new_multinode, sources)
    if new_multinode != multinode_text:
        writes[MULTINODE] = new_multinode
    for name in sources:
        if name not in before:
            changes.append(f"{NODE} copyFiles fetches {COPY_PREFIX}{name} into customerlib")
    for name in before:
        if name not in sources:
            changes.append(f"{NODE} copyFiles no longer fetches {COPY_PREFIX}{name}")
    tf = render_tf(vendored)
    if not (root / TF_FILE).exists() or read(TF_FILE) != tf:
        writes[TF_FILE] = tf
        changes.append(f"rendered {TF_FILE}")

    # Package files: one per wanted entry, the unseeded ones and the retired ones
    # another node still names as they are, no others.
    files = [name for _, name in want.values()] + unseeded
    for name in unseeded:
        if not (packages_dir / name).is_file():
            raise SeedError(f"smile_unseeded_files: {PACKAGES / name} does not exist")
    kept = kept_for_other_nodes(data, new_multinode, files)
    for name in kept:
        if not (packages_dir / name).is_file():
            raise SeedError(f"{MULTINODE} names {name}, a retired entry's file, but {PACKAGES / name} does not exist")
    files += kept
    for name, why in dropped:
        stays = "; it stays mounted, since another node's seed names it" if name in kept else ""
        changes.append(f"{NODE} no longer seeds {name} ({why}{stays})")
    for name in seed:
        if name not in current:
            changes.append(f"{NODE} seeds {name}")

    values_text = read(VALUES)
    block = MappedBlock(values_text)
    for name in block.registered():
        if name not in files:
            leaving(data, name, f"{VALUES} mounts")
    new_values = render_values(values_text, files)
    if new_values != values_text:
        writes[VALUES] = new_values
        changes.append(f"updated the mappedFiles in {VALUES}")

    for _, (entry, name) in want.items():
        path = packages_dir / name
        text = package_json(entry)
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            writes[PACKAGES / name] = text
            changes.append(f"wrote {PACKAGES / name}")
    for path in sorted(packages_dir.glob("package-*.json")):
        if path.name not in files:
            # A mounted or seeded file went through leaving() above; this one was neither.
            writes[PACKAGES / path.name] = None
            changes.append(f"removed {PACKAGES / path.name}")

    def overlay(rel: str) -> str | None:
        p = Path(rel)
        if p in writes:
            return writes[p]
        return read(p) if (root / p).exists() else None

    try:
        after = mapped.render(root, overlay)
    except mapped.RenderError as err:
        raise SeedError(f"{MAPPED_OUT}: {err}") from None
    if after != overlay(str(MAPPED_OUT)):
        writes[MAPPED_OUT] = after
        changes.append(f"rendered {MAPPED_OUT}")
    return writes, changes


def new_file_mode() -> int:
    """The mode open() would give a new file: 0666 less the umask."""
    umask = os.umask(0)
    os.umask(umask)
    return 0o666 & ~umask


def write(root: Path, writes: Writes) -> None:
    """Apply rendered changes, each file replaced whole (a temporary file renamed
    over it), keeping a replaced file's mode; a new file gets the usual one."""
    for rel, text in writes.items():
        path = root / rel
        if text is None:
            path.unlink(missing_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else new_file_mode()
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def generate(data: dict, root: Path, declared: Declared) -> list[str]:
    """Render the seed from the catalogue, then write it under root. Returns what changed."""
    writes, changes = render(data, root, declared)
    write(root, writes)
    return changes


# ---------------------------------------------------------------- checks


def diff(root: Path, writes: Writes) -> list[str]:
    """Unified diffs of the committed files (a/) against the render (b/)."""
    out: list[str] = []
    for rel in sorted(writes):
        path = root / rel
        old = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.exists() else []
        new = (writes[rel] or "").splitlines(keepends=True)
        out.extend(difflib.unified_diff(old, new, f"a/{rel}", f"b/{rel}"))
        if not out[-1:] or not out[-1].endswith("\n"):
            out.append("\n")
    return out


def check(data: dict, root: Path = REPO_ROOT) -> list[str]:
    """Render and diff against root. Offline: an entry the seed lacks is reported
    instead of placed, and a package's versions out of order in the seed fail
    the render. Dependency order needs package.json reads: check_deps."""
    def offline(_: str) -> dict[str, str]:
        raise AssertionError("unreachable: missing() refuses first")

    def missing(new: list[str]) -> None:
        raise SeedError(f"{NODE} does not seed {', '.join(new)}; run python scripts/smile_seed.py "
                        "(it reads declared dependencies from packages.fhir.org to place them) and commit the result")

    writes, _ = render(data, root, offline, missing)
    return diff(root, writes)


def check_deps(data: dict, declared: Declared, root: Path = REPO_ROOT) -> list[str]:
    """Every seeded entry installs after the seeded entries it declares (network)."""
    want = wanted(data)
    by_name = {name: r for r, (_, name) in want.items()}
    _, _, current = read_seed((root / MULTINODE).read_text(encoding="utf-8"))
    unknown = [n for n in current if n not in by_name]
    if unknown:
        return [f"{NODE} seeds {', '.join(unknown)}, which no smile entry renders; run --check first"]
    return dependency_order_problems(data, [by_name[n] for n in current], declared)


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="exit 1 when the committed seed differs from what igs.yaml renders (offline)")
    mode.add_argument("--check-deps", action="store_true",
                      help="exit 1 when a seeded entry installs before a dependency it declares (network)")
    args = parser.parse_args(argv)
    try:
        data = c.load_file()
        # Not c.problems(): its seed cross-check reads the files this run is about to write.
        found = c.schema_problems(data) or c.rule_problems(data, seeded=[])
        if found:
            for p in found:
                print(p, file=sys.stderr)
            print("igs.yaml has problems; fix them first (python scripts/ig_catalogue.py --check)", file=sys.stderr)
            return 1
        if args.check:
            found = check(data)
            if found:
                print("The Smile seed is out of step with igs.yaml; run python scripts/smile_seed.py and commit "
                      "the result. Committed (a/) against rendered (b/):", file=sys.stderr)
                sys.stderr.writelines(found)
                return 1
            multinode_text = (REPO_ROOT / MULTINODE).read_text(encoding="utf-8")
            seeded = read_seed(multinode_text)[2]
            unseeded = [u["file"] for u in data.get("smile_unseeded_files", [])]
            kept = kept_for_other_nodes(data, multinode_text, [name for _, name in wanted(data).values()] + unseeded)
            print(f"Smile seed in step with igs.yaml: {NODE} seeds {len(seeded)} packages, "
                  f"{len(unseeded) + len(kept)} more mounted unseeded"
                  + (f" ({len(kept)} retired, still named by another node: {', '.join(kept)})" if kept else ""))
            return 0
        if args.check_deps:
            reader = PackageReader(data)
            found = check_deps(data, reader)
            for p in found:
                print(p, file=sys.stderr)
            if found:
                return 1
            skipped = f"; not checked yet: {', '.join(reader.skipped)}" if reader.skipped else ""
            print(f"Smile seed order: each {NODE} seed entry installs after the entries it declares "
                  f"({len(ORDER_EXCEPTIONS)} recorded exception{skipped})")
            return 0
        changes = generate(data, REPO_ROOT, PackageReader(data))
        for line in changes:
            print(line)
        print("Smile seed unchanged" if not changes else f"{len(changes)} changes; commit them with igs.yaml")
        return 0
    except (SeedError, c.CatalogueError, mapped.RenderError, OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
