#!/usr/bin/env python3
"""Write smile/deploy/mapped-files.yaml, the Smile CDR chart's mappedFiles values.

The Smile CDR chart mounts each `mappedFiles` entry into the pod from a ConfigMap
whose name carries a hash of the file's content. Helm values cannot read files,
so the Argo CD Application (aehrc/sparked-argo apps/smilecdr.yaml) layers this
generated values file over smile/module-config/*.yaml, and smile/terraform/main.tf reads the
same file for the sdh-deps module's helm_chart_values (the cross-check), so this
script's list is the only list.

The bytes must match the source files exactly: a changed trailing newline is a new
ConfigMap name, a new pod template and a Smile CDR restart. Every write is parsed
back and compared byte for byte before it is kept.

The package specs mapped are the ones smile/module-config/values-common.yaml registers
under mappedFiles, which scripts/smile_seed.py writes from igs.yaml; the scripts
are SCRIPT_FILES below. A package already in the output keeps its place and a new
one follows the others, so adding a package changes no other entry's position.

--check proves the output is what values-common.yaml and the package files
render, and that every package file a node's startup_installation_specs names
is registered. It cannot tell a package that should be there from one removed
by hand from both files: that is scripts/smile_seed.py --check, which renders
the whole seed from igs.yaml. A package-*.json registration mounted anywhere but
the config_seeding directory is refused, not skipped.

Usage:
  python3 scripts/render_smile_mapped_files.py          # write the file
  python3 scripts/render_smile_mapped_files.py --check  # exit 1 if it is stale

To add or remove a package spec, edit igs.yaml and run scripts/smile_seed.py, which
runs this script. To add or remove a script, edit SCRIPT_FILES, run this script and
commit both. CI (validate-config.yml) runs --check on every pull request.
"""

import argparse
import re
import sys
from pathlib import Path
from typing import Callable

import yaml

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "smile" / "deploy" / "mapped-files.yaml"
VALUES = Path("smile") / "module-config" / "values-common.yaml"
MULTINODE = Path("smile") / "module-config" / "simplified-multinode.yaml"
PACKAGES = "smile/module-config/packages"
SEEDING = "/home/smile/smilecdr/classes/config_seeding"
# The one pattern for a package spec's file name, used with fullmatch here, in
# scripts/smile_seed.py and (anchored) in igs.schema.json's smile_unseeded_files.
PACKAGE_FILE = re.compile(r"package-[A-Za-z0-9.-]+\.json")
SEEDED_FILE = re.compile(r"classpath:/?config_seeding/(" + PACKAGE_FILE.pattern + r")(?=[\s\"']|$)")

# (name in the pod, source file relative to the repository root, mount directory),
# after the package specs. The order is the order of the output file only; Helm
# treats mappedFiles as a map.
SCRIPT_FILES = [
    # SMART post-authorize callback (post_authorize_script.file on smart_auth).
    ("smart-post-authorize.js", "smile/module-config/smart-post-authorize.js", SEEDING),
    # Consent service enforcing the read-only DEFAULT partition (ADR 0001),
    # consent_service.script.file on the aucore fhir_endpoint module.
    ("consent-default-readonly.js", "smile/module-config/consent-default-readonly.js", SEEDING),
]

# Reads a file relative to the repository root: its text, or None when it is
# missing. scripts/smile_seed.py passes one that sees the files it is about to
# write, so the whole render happens before anything is written.
Read = Callable[[str], "str | None"]


class RenderError(Exception):
    pass


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses a key given twice in one mapping; PyYAML would
    keep the last one silently, and Helm would mount one file twice or not at all.
    A `<<:` merge key is not a key: what it merges in may be overridden by the
    mapping's own keys, as YAML allows."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=True)
            if key in seen:
                raise RenderError(f"line {key_node.start_mark.line + 1}: key {key!r} given twice")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def load_yaml(text: str, where: str):
    try:
        return yaml.load(text, Loader=UniqueKeyLoader)  # noqa: S506 (a SafeLoader subclass)
    except RenderError as err:
        raise RenderError(f"{where}: {err}") from None


def reader(root: Path) -> Read:
    def read(rel: str) -> str | None:
        path = root / rel
        return path.read_text(encoding="utf-8") if path.exists() else None
    return read


def registered_packages(values_text: str) -> list[str]:
    """The package specs values-common.yaml mounts into config_seeding, in its order."""
    values = (load_yaml(values_text, str(VALUES)) or {}).get("mappedFiles") or {}
    out = []
    for name, f in values.items():
        if not (isinstance(name, str) and name.startswith("package-") and name.endswith(".json")):
            continue
        path = (f or {}).get("path") if isinstance(f, dict) else None
        if not PACKAGE_FILE.fullmatch(name) or path != SEEDING:
            raise RenderError(f"{VALUES}: mappedFiles {name} (path {path}) is not a package spec mounted at "
                              f"{SEEDING}; package specs are mounted there and nowhere else")
        out.append(name)
    return out


def mapped_files(root: Path = ROOT, read: Read | None = None) -> list[tuple[str, str, str]]:
    """The package specs values-common.yaml registers, in the order the committed
    output lists them (new ones after, in values-common.yaml order), then SCRIPT_FILES."""
    read = read or reader(root)
    values_text = read(str(VALUES))
    if values_text is None:
        raise RenderError(f"{VALUES} does not exist")
    registered = registered_packages(values_text)
    out_text = read(str(OUT.relative_to(ROOT)))
    listed = list((load_yaml(out_text, str(OUT.relative_to(ROOT))) or {}).get("mappedFiles") or {}) \
        if out_text else []
    order = [n for n in listed if n in registered] + [n for n in registered if n not in listed]
    return [(n, f"{PACKAGES}/{n}", SEEDING) for n in order] + SCRIPT_FILES


def unmounted_seed_files(root: Path = ROOT, read: Read | None = None) -> list[str]:
    """Package specs a node's startup_installation_specs names that are not mounted."""
    read = read or reader(root)
    multinode = read(str(MULTINODE)) or ""
    mounted = {name for name, _, _ in mapped_files(root, read)}
    return sorted({m.group(1) for m in SEEDED_FILE.finditer(multinode)} - mounted)


HEADER = """\
# GENERATED by scripts/render_smile_mapped_files.py. Do not edit by hand: edit the
# source files under smile/module-config/ (or the list in the script), run the script and
# commit both. CI fails a pull request whose copy here is stale.
#
# Read by the Argo CD Application smilecdr (aehrc/sparked-argo apps/smilecdr.yaml)
# after smile/module-config/values-common.yaml, simplified-multinode.yaml and
# values-sparkey.yaml. Each `data` is the source file's exact bytes: the chart
# hashes it into a ConfigMap name, so any change here restarts Smile CDR.
"""


def block_scalar(text: str, indent: str) -> str:
    """A YAML literal block for text, or a double-quoted scalar when a block cannot hold it exactly."""
    lines = text.split("\n")
    plain_ok = (
        text.endswith("\n")
        and not text.endswith("\n\n")
        and "\r" not in text
        and not text.startswith((" ", "\n"))
        and all(line == line.rstrip(" \t") for line in lines)
    )
    if plain_ok:
        body = "\n".join((indent + line) if line else "" for line in lines[:-1])
        return "|\n" + body + "\n"
    return yaml.safe_dump(text, default_style='"', width=1 << 20).rstrip("\n").removesuffix("\n...") + "\n"


def render(root: Path = ROOT, read: Read | None = None) -> str:
    read = read or reader(root)
    files = mapped_files(root, read)
    sources = {}
    for name, src, _ in files:
        sources[name] = read(src)
        if sources[name] is None:
            raise RenderError(f"{src} does not exist, but mappedFiles registers {name}")
    out = [HEADER, "mappedFiles:\n"]
    for name, src, path in files:
        data = sources[name]
        out.append(f"  {name}:\n")
        out.append(f"    path: {path}\n")
        out.append("    data: " + block_scalar(data, "      "))
    text = "".join(out)
    parsed = load_yaml(text, "the rendered mapped files")["mappedFiles"]
    for name, _, path in files:
        if parsed[name]["data"] != sources[name] or parsed[name]["path"] != path:
            raise RenderError(f"{name} does not round-trip byte for byte")
    if len(parsed) != len(files):
        raise RenderError("duplicate names in the mapped files")
    return text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if the committed file is stale")
    args = ap.parse_args()

    try:
        count = len(mapped_files())
        text = render()
    except (RenderError, yaml.YAMLError) as err:
        print(f"render_smile_mapped_files: {err}", file=sys.stderr)
        return 1

    if args.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != text:
            print(f"{OUT.relative_to(ROOT)} is stale: run python3 scripts/render_smile_mapped_files.py and commit it", file=sys.stderr)
            return 1
        unmounted = unmounted_seed_files()
        if unmounted:
            print(f"{MULTINODE} seeds {', '.join(unmounted)}, which {VALUES} does not mount; a node would "
                  "start pointing at a missing file (scripts/smile_seed.py renders both from igs.yaml)",
                  file=sys.stderr)
            return 1
        print(f"{OUT.relative_to(ROOT)} is up to date ({count} files)")
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} ({count} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
