#!/usr/bin/env python3
"""Write sha256 on every igs.yaml entry that lacks one (ADR 0005, third amendment).

Run once, on 12 Dec 2026, to give the entries that predate the sha256 field
their pin; kept so the run can be repeated and read. Each value is computed
from the bytes downloaded from the entry's own source: its committed file
when it has vendored_file, its source URL when it has one, else
packages.fhir.org. Where the registry lists a SHA-1 for the version
(dist.shasum in the packument), the download must match it too. An entry
whose package cannot be read is reported and left without a pin.

igs.yaml is edited as text, as the watcher edits it, so comments and layout
survive: in a flow entry `, sha256: <hex>` goes after the version (or the
source), in a block entry a `sha256:` line does. The result is parsed back and
compared with the intended data before it is written. Re-render igs.json
afterwards (python scripts/ig_catalogue.py).

Usage:
  python scripts/backfill_sha256.py --dry-run    # print the pins; write nothing
  python scripts/backfill_sha256.py              # write them into igs.yaml
  python scripts/backfill_sha256.py --cache DIR  # keep each download in DIR
                                                 # (DIR/<package>-<version>.tgz)

Dependencies: PyYAML and jsonschema (events/requirements.txt).
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import sys
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ig_catalogue as c  # noqa: E402
import ig_watch as w  # noqa: E402


def registry_sha1(package: str, version: str, fetch: c.Fetch) -> str | None:
    """The SHA-1 packages.fhir.org lists for a version, when it lists one."""
    doc = json.loads(fetch(f"{c.REGISTRY}/{package}"))
    dist = ((doc.get("versions") or {}).get(version) or {}).get("dist") or {}
    sha1 = dist.get("shasum")
    return sha1.lower() if isinstance(sha1, str) else None


def pin(entry: dict, fetch: c.Fetch, cache: Path | None = None, meta: c.Fetch | None = None) -> str:
    """The sha256 of the entry's package, from its own source. meta reads the
    registry's packuments (fetch when not given)."""
    if "vendored_file" in entry:
        return hashlib.sha256(c.vendored_bytes(entry)).hexdigest()
    url = c.source_url(entry)
    body = fetch(url)
    if c.is_registry(entry):
        sha1 = registry_sha1(entry["package"], entry["version"], meta or fetch)
        if sha1 and hashlib.sha1(body).hexdigest() != sha1:  # noqa: S324 (the registry's own checksum)
            raise c.CatalogueError(f"{url}: the download's SHA-1 is not the {sha1} packages.fhir.org lists")
    manifest = c.package_manifest(body)
    if (manifest.get("name"), manifest.get("version")) != (entry["package"], entry["version"]):
        raise c.CatalogueError(f"{url}: the package names {manifest.get('name')}#{manifest.get('version')}")
    if cache:
        cache.mkdir(parents=True, exist_ok=True)
        (cache / c.vendored_name(entry)).write_bytes(body)
    return hashlib.sha256(body).hexdigest()


def add_pins(text: str, data: dict, pins: dict[str, str]) -> str:
    """igs.yaml with sha256 added to the entries pins names, by ref: the
    watcher's edit (ig_watch.edit_text), which parses the result back and
    compares it with the intended data."""
    return w.edit_text(text, data, w.Plan(pins=pins))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the pins; write nothing")
    parser.add_argument("--cache", type=Path, help="keep each download here")
    args = parser.parse_args(argv)

    text = c.CATALOGUE.read_text(encoding="utf-8")
    data = c.load(text)
    pins: dict[str, str] = {}
    failed = 0
    meta = functools.cache(c.http_get)
    for e in data["entries"]:
        if "sha256" in e:
            continue
        r = c.entry_ref(e)
        try:
            pins[r] = pin(e, c.http_get, args.cache, meta)
        except (OSError, ValueError, KeyError, c.CatalogueError, urllib.error.URLError) as err:
            print(f"not pinned: {r} ({err})", file=sys.stderr)
            failed += 1
            continue
        print(f"{r} {pins[r]}")
    if pins and not args.dry_run:
        c.CATALOGUE.write_text(add_pins(text, data, pins), encoding="utf-8")
        print(f"wrote {len(pins)} pins to igs.yaml; re-render igs.json with python scripts/ig_catalogue.py")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
