#!/usr/bin/env python3
"""Render Smile CDR's package seed from the IG catalogue, igs.yaml (ADR 0005).

From the catalogue entries that target smile and are not retired, this writes:

  module-config/packages/package-<stem>-<version>.json  one package spec per entry
  module-config/simplified-multinode.yaml               aucore's startup_installation_specs
  module-config/values-common.yaml                      the mappedFiles registrations
  deploy/smilecdr/mapped-files.yaml                     through render_smile_mapped_files.py

terraform/main.tf names no package file: it reads deploy/smilecdr/mapped-files.yaml.

A merge to main is the deploy: Argo CD renders these files and rolls aucore, so
any byte this script changes restarts Smile CDR. It therefore keeps what is
already there in the order it is in, and only adds and drops:

  - An entry already seeded keeps its place. A new entry goes in just before
    the first seeded entry that has to follow it (a newer version of its
    package, or an entry that declares it), or at the end, and after every
    entry it has to follow (an older version of its package, or a dependency
    it declares). Older versions come first, so the newest is installed last
    (ADR 0006). "Older" is catalogue order: list a package's versions oldest
    first in igs.yaml. Placing a new entry reads every smile entry's declared
    dependencies from its package.json, so a run that adds one needs the
    network.
  - A newer version never replaces an older one. An entry leaves the seed, and
    its package file and registrations go, only when it is retired or removed
    from igs.yaml.
  - smile_unseeded_files in igs.yaml lists package files that are mounted but
    not seeded by aucore; they stay as they are.

Usage:
  python scripts/smile_seed.py           # write the files
  python scripts/smile_seed.py --check   # CI: exit 1 when the committed files differ from the render

Dependencies: PyYAML and jsonschema (events/requirements.txt).
"""

from __future__ import annotations

import argparse
import difflib
import filecmp
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402
import render_smile_mapped_files as mapped  # noqa: E402
from update_node_packages import find_node_package_spec_line  # noqa: E402

REPO_ROOT = c.REPO_ROOT
PACKAGES = Path("module-config") / "packages"
MULTINODE = Path("module-config") / "simplified-multinode.yaml"
VALUES = Path("module-config") / "values-common.yaml"
# What the generator owns, relative to the repository root; --check compares these.
OWNED = (Path("module-config"), Path("deploy") / "smilecdr")
NODE = c.SMILE_NODE
SEED_PREFIX = c.SEED_PREFIX
SEEDING = mapped.SEEDING
SPEC_KEY = "package_registry.startup_installation_specs"
PACKAGE_FILE = re.compile(r"^package-[a-z0-9.-]+\.json$")

# ref -> that package's declared dependencies {package: version}
Dependencies = dict[str, dict[str, str]]


class SeedError(Exception):
    pass


# ---------------------------------------------------------------- what the catalogue wants


def file_name(data: dict, entry: dict) -> str:
    stem = data["packages"][entry["package"]].get("smile_file_stem")
    if not stem:
        raise SeedError(f"{entry['package']}: a package with a smile entry needs smile_file_stem in packages "
                        "(the file is module-config/packages/package-<stem>-<version>.json)")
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
    url = smile.get("package_url") or (None if c.is_registry(entry) else entry["source"])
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


# ---------------------------------------------------------------- seed order


def resolve(data: dict, smile: set[str], package: str, version: str) -> str | None:
    """The smile entry that serves a declared dependency, directly or through an override."""
    r = c.ref(package, version)
    if r in smile:
        return r
    for o in data.get("dependency_overrides", []):
        if c.ref(o["package"], o["version"]) == r and o["served_by"] in smile:
            return o["served_by"]
    return None


def order_problems(data: dict, seed: list[str]) -> list[str]:
    """A package's seeded versions in catalogue order, oldest first (ADR 0006)."""
    out = []
    by_package: dict[str, list[str]] = {}
    for e in c.smile_entries(data):
        by_package.setdefault(e["package"], []).append(c.entry_ref(e))
    for package, refs in by_package.items():
        seeded = [r for r in seed if r in refs]
        if seeded != [r for r in refs if r in seeded]:
            out.append(f"{package}: seeded as {', '.join(seeded)}, but igs.yaml lists them as "
                       f"{', '.join(r for r in refs if r in seeded)}; older versions are seeded first "
                       "(ADR 0006), so list them oldest first in igs.yaml or reorder the seed by hand")
    return out


def seed_order(data: dict, current: list[str], dependencies: Callable[[], Dependencies]) -> list[str]:
    """The refs aucore seeds: the current ones still wanted, in their order, and the
    new ones placed by their constraints. dependencies is called only when there is
    a new entry to place."""
    want = wanted(data)
    seed = [r for r in current if r in want]
    problems = order_problems(data, seed)
    if problems:
        raise SeedError("; ".join(problems))
    new = [r for r in want if r not in seed]
    if not new:
        return seed

    declared = dependencies()
    smile = set(want)
    needs = {r: {d for p, v in declared.get(r, {}).items() if (d := resolve(data, smile, p, v)) and d != r}
             for r in want}
    catalogue = list(want)
    package = {r: want[r][0]["package"] for r in want}

    def older(a: str, b: str) -> bool:
        return package[a] == package[b] and catalogue.index(a) < catalogue.index(b)

    # Among the new entries, dependencies and older versions first; otherwise catalogue order.
    pending, ordered = list(new), []
    while pending:
        ready = [r for r in pending
                 if not any(o in pending and o != r and (o in needs[r] or older(o, r)) for o in pending)]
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
                            f"and precede {', '.join(before)}; reorder the seed by hand")
        seed.insert(pos, r)
    return seed


def fetch_dependencies(data: dict, fetch: c.Fetch = c.http_get) -> Dependencies:
    out: Dependencies = {}
    for e in c.smile_entries(data):
        url = c.package_url(e)
        print(f"reading declared dependencies of {c.entry_ref(e)} from {url}", file=sys.stderr)
        try:
            out[c.entry_ref(e)] = c.declared_dependencies(fetch(url))
        except Exception as err:  # noqa: BLE001 (any failure here stops the run with its cause)
            raise SeedError(f"{c.entry_ref(e)}: could not read package.json from {url} ({err})") from err
    return out


# ---------------------------------------------------------------- the files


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
    return "\n".join(lines)


def render_values(text: str, names: list[str]) -> str:
    """values-common.yaml with its package mappedFiles: the registered ones still
    wanted keep their order, new ones follow, and the rest of the block is untouched."""
    lines = text.split("\n")
    try:
        start = lines.index("mappedFiles:")
    except ValueError:
        raise SeedError(f"{VALUES}: no top-level mappedFiles") from None
    end = start + 1
    while end < len(lines) and (lines[end] == "" or lines[end][0] in " \t"):
        end += 1
    while end > start + 1 and lines[end - 1] == "":
        end -= 1
    path_line = f"    path: {SEEDING}"
    registered, first, keep = [], None, []
    i = start + 1
    while i < end:
        m = re.fullmatch(r"  (package-[^\s:]+\.json):", lines[i])
        if m:
            if i + 1 >= end or lines[i + 1] != path_line:
                raise SeedError(f"{VALUES}: mappedFiles {m.group(1)} is not followed by {path_line.strip()}")
            registered.append(m.group(1))
            first = len(keep) if first is None else first
            i += 2
            continue
        keep.append(lines[i])
        i += 1
    order = [n for n in registered if n in names] + [n for n in names if n not in registered]
    block = [x for n in order for x in (f"  {n}:", path_line)]
    first = len(keep) if first is None else first
    return "\n".join(lines[:start + 1] + keep[:first] + block + keep[first:] + lines[end:])


def generate(data: dict, root: Path, dependencies: Callable[[], Dependencies]) -> list[str]:
    """Write the seed under root from the catalogue. Returns what changed."""
    want = wanted(data)
    by_name = {name: r for r, (_, name) in want.items()}
    unseeded = [u["file"] for u in data.get("smile_unseeded_files", [])]
    packages_dir = root / PACKAGES
    changes: list[str] = []

    multinode_text = (root / MULTINODE).read_text(encoding="utf-8")
    _, _, current = read_seed(multinode_text)
    current_refs = []
    for name in current:
        if name in by_name:
            current_refs.append(by_name[name])
        elif name in unseeded:
            raise SeedError(f"{NODE} seeds {name}, which smile_unseeded_files says {NODE} does not seed")
        else:
            changes.append(f"{NODE} no longer seeds {name} (retired or not in igs.yaml)")
    seed = [want[r][1] for r in seed_order(data, current_refs, dependencies)]
    for name in seed:
        if name not in current:
            changes.append(f"{NODE} seeds {name}")
    new_multinode = render_multinode(multinode_text, seed)

    # Package files: one per wanted entry, the unseeded ones as they are, no others.
    files = [name for _, name in want.values()] + unseeded
    for name in unseeded:
        if not (packages_dir / name).is_file():
            raise SeedError(f"smile_unseeded_files: {PACKAGES / name} does not exist")
    for name in re.findall(r"classpath:/?config_seeding/(package-[^\s\"']+\.json)", new_multinode):
        if name not in files:
            raise SeedError(f"{MULTINODE} names {name}, which is neither a smile entry nor in smile_unseeded_files; "
                            "a node would start pointing at a file that is not mounted")
    for _, (entry, name) in want.items():
        path = packages_dir / name
        text = package_json(entry)
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            changes.append(f"wrote {PACKAGES / name}")
            path.write_text(text, encoding="utf-8")
    for path in sorted(packages_dir.glob("package-*.json")):
        if path.name not in files:
            changes.append(f"removed {PACKAGES / path.name}")
            path.unlink()

    if new_multinode != multinode_text:
        (root / MULTINODE).write_text(new_multinode, encoding="utf-8")
    values_text = (root / VALUES).read_text(encoding="utf-8")
    new_values = render_values(values_text, files)
    if new_values != values_text:
        changes.append(f"updated the mappedFiles in {VALUES}")
        (root / VALUES).write_text(new_values, encoding="utf-8")

    out = root / mapped.OUT.relative_to(mapped.ROOT)
    before = out.read_text(encoding="utf-8") if out.exists() else ""
    after = mapped.render(root)
    if after != before:
        changes.append(f"rendered {out.relative_to(root)}")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(after, encoding="utf-8")
    return changes


# ---------------------------------------------------------------- check


def tree_diff(committed: Path, rendered: Path) -> list[str]:
    """Unified diffs of every file under OWNED that differs between the two roots."""
    out: list[str] = []
    for top in OWNED:
        names = {p.relative_to(committed) for p in (committed / top).rglob("*") if p.is_file()}
        names |= {p.relative_to(rendered) for p in (rendered / top).rglob("*") if p.is_file()}
        for rel in sorted(names):
            a, b = committed / rel, rendered / rel
            if a.exists() and b.exists() and filecmp.cmp(a, b, shallow=False):
                continue
            old = a.read_text(encoding="utf-8").splitlines(keepends=True) if a.exists() else []
            new = b.read_text(encoding="utf-8").splitlines(keepends=True) if b.exists() else []
            out.extend(difflib.unified_diff(old, new, f"a/{rel}", f"b/{rel}"))
            if not out[-1:] or not out[-1].endswith("\n"):
                out.append("\n")
    return out


def check(data: dict, root: Path = REPO_ROOT) -> list[str]:
    """Render into a copy of root and diff it against root. No network: an entry the
    seed lacks is reported instead of placed."""
    def offline() -> Dependencies:
        seeded = set(read_seed((root / MULTINODE).read_text(encoding="utf-8"))[2])
        missing = [r for r, (_, name) in wanted(data).items() if name not in seeded]
        raise SeedError(f"{NODE} does not seed {', '.join(missing)}; run python scripts/smile_seed.py "
                        "(it reads declared dependencies from packages.fhir.org to place them) and commit the result")

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp)
        for top in OWNED:
            shutil.copytree(root / top, copy / top)
        generate(data, copy, offline)
        return tree_diff(root, copy)


# ---------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true",
                        help="exit 1 when the committed seed differs from what igs.yaml renders")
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
            diff = check(data)
            if diff:
                print("The Smile seed is out of step with igs.yaml; run python scripts/smile_seed.py and commit "
                      "the result. Committed (a/) against rendered (b/):", file=sys.stderr)
                sys.stderr.writelines(diff)
                return 1
            seeded = read_seed((REPO_ROOT / MULTINODE).read_text(encoding="utf-8"))[2]
            print(f"Smile seed in step with igs.yaml: {NODE} seeds {len(seeded)} packages, "
                  f"{len(data.get('smile_unseeded_files', []))} more mounted unseeded")
            return 0
        changes = generate(data, REPO_ROOT, lambda: fetch_dependencies(data))
        for line in changes:
            print(line)
        print("Smile seed unchanged" if not changes else f"{len(changes)} changes; commit them with igs.yaml")
        return 0
    except (SeedError, c.CatalogueError, OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
