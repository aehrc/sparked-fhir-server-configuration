#!/usr/bin/env python3
"""Keep each package's unversioned default the newest copy on aucore.

HAPI FHIR resolves a canonical URL without a version to the most recently
updated resource with that URL (JpaPersistedResourceValidationSupport, HAPI
8.10.0). Installing an older version of a package after a newer one therefore
makes the older content the answer to every unversioned request, and nothing
undoes it: a restart re-runs the startup installs, but an unchanged resource is
not written again, so it keeps its old lastUpdated.

igs.yaml names the version that should answer (`unversioned_default: true` on a
smile entry). For each such entry this script lists the package's canonical
resources of the types the server stores (from its CapabilityStatement; on
aucore that is StructureDefinition, Questionnaire and StructureMap, since its
whitelist leaves out ValueSet, CodeSystem and ConceptMap, which then resolve
from the package cache's highest version) and checks that the default version
is the most recently updated copy of each URL. With --apply it re-saves each one that is not, without
changing its content:

  1. PATCH the resource to add a marker tag. A tag change is a change, so
     HAPI writes a new version (a write with nothing changed is suppressed).
  2. PATCH it again to remove the marker, with `X-Meta-Snapshot-Mode: TAG`,
     which makes HAPI drop the tag rather than keep it. That is another new
     version, now the newest, with the content it had before.

Both steps are JSON Patch, not PUT, because aucore validates every FHIR request
body (request_validating.enabled) and rejects a PUT of these resources: the
validator sends their obligation bindings to tx.dev.hl7.org.au, which cannot
evaluate a `not-in` filter on the obligation CodeSystem, so a PUT of a resource
the server already holds fails with 422. A JSON Patch body is not a FHIR
resource, so the request validator does not see it. Each patch starts with a
`test` of the versionId it read, so a resource that changed in between is left
alone and the next round tries again.

A patch does not clear the validator's StructureDefinition cache, which never
expires: HAPI clears it on a PUT that changes a StructureDefinition, on any
package install, and on a restart. So after any re-save the script calls
Smile's package install for the default package, STORE_ONLY with no
dependencies. The package is already stored, so the install writes nothing,
but it clears the cache and the validator resolves the default again. Without
this, $validate kept answering with the older version after a successful
re-save (12 Dec 2026).

The checked resource set comes from the package on packages.fhir.org (or the
https URL Smile installs it from), so a new release that sets
unversioned_default is covered without changing this script.

  python scripts/restore_unversioned_defaults.py                    # check only
  python scripts/restore_unversioned_defaults.py --apply            # check and re-save
  python scripts/restore_unversioned_defaults.py --apply --wait-for-seed 3600 --rounds 4

--apply needs SMILECDR_AUTH_BASIC (base64 of user:password, a curator on
DEFAULT; the read-only consent service refuses everyone else). Reads are
anonymous. Exit status: 0 when every default is the newest copy at the end,
1 when one is not (or a default version is missing, or the cache clear
failed), 2 on a usage error.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ig_catalogue as cat  # noqa: E402

DEFAULT_FHIR_BASE = "https://smile.sparked-fhir.com/aucore/fhir/DEFAULT"
# Smile's package registry API for the same node (the one reload-ig-config uses).
DEFAULT_PACKAGE_API = "https://smile.sparked-fhir.com/aucore/package"
# Canonical types the validator resolves from the repository by URL, checked
# when the server stores them. SearchParameter is left out on purpose:
# re-saving one schedules a reindex, and search parameters are not resolved
# through this path.
TYPES = ("StructureDefinition", "ValueSet", "CodeSystem", "ConceptMap", "Questionnaire", "StructureMap")
TAG_SYSTEM = "https://sparked-fhir.com/fhir/CodeSystem/resave"
TAG_CODE = "unversioned-default"
USER_AGENT = "sparked-restore-unversioned-defaults"
WORKERS = 6
ATTEMPTS = 5  # per request; a dropped connection or a 5xx is retried


@dataclass(frozen=True)
class Canonical:
    type: str
    url: str
    version: str
    package: str  # package#version it comes from

    def label(self) -> str:
        return f"{self.type} {self.url}|{self.version}"


class Http:
    """The FHIR server, behind three calls a test can replace."""

    def __init__(self, base: str, auth: str | None, package_api: str | None = None):
        self.base = base.rstrip("/")
        self.auth = auth
        self.package_api = package_api.rstrip("/") if package_api else None

    def _request(self, method: str, path: str, body: dict | list | None = None, headers: dict | None = None,
                 content_type: str = "application/fhir+json", parse: bool = True) -> dict:
        h = {"Accept": "application/fhir+json", "User-Agent": USER_AGENT}
        if body is not None:
            h["Content-Type"] = content_type
        if self.auth and method != "GET":
            h["Authorization"] = f"Basic {self.auth}"
        h.update(headers or {})
        data = json.dumps(body).encode() if body is not None else None
        url = path if path.startswith(("https://", "http://")) else self.base + path
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        # A write is not retried: if it landed but the answer was lost, a retry
        # fails its versionId test. The next round re-reads and carries on.
        attempts = ATTEMPTS if method == "GET" else 1
        for attempt in range(attempts):
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 (fixed https base)
                    raw = resp.read()
                return json.loads(raw) if raw and parse else {}
            except urllib.error.HTTPError as e:
                if e.code < 500 or attempt == attempts - 1:
                    detail = e.read()[:500].decode(errors="replace")
                    raise RuntimeError(f"{method} {path}: HTTP {e.code} {detail}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt == attempts - 1:
                    raise RuntimeError(f"{method} {path}: {e}") from None
            time.sleep(3 * (attempt + 1))
        raise AssertionError("unreachable")

    def resource_types(self) -> set[str]:
        cs = self._request("GET", "/metadata")
        return {r.get("type") for rest in cs.get("rest", []) for r in rest.get("resource", [])}

    def search(self, rtype: str, params: dict) -> dict:
        # HAPI reuses the results of an identical search for a minute unless
        # told not to, which would hide a re-save from the check that follows.
        return self._request("GET", f"/{rtype}?{urllib.parse.urlencode(params)}", headers={"Cache-Control": "no-cache"})

    def read(self, rtype: str, rid: str) -> dict:
        return self._request("GET", f"/{rtype}/{urllib.parse.quote(rid, safe='')}")

    def clear_validation_cache(self, name: str, version: str) -> None:
        """Ask Smile to install a package it already stores: a no-op install
        that clears the validator caches."""
        if not self.package_api:
            raise RuntimeError("no package API to clear the validator cache with (--package-api)")
        spec = {"name": name, "version": version, "installMode": "STORE_ONLY", "fetchDependencies": False}
        # Only the status matters; the body is not read (sync_packages.py does not either).
        self._request("PUT", f"{self.package_api}/write/install/by-spec", spec,
                      {"Accept": "application/json"}, content_type="application/json", parse=False)

    def patch(self, rtype: str, rid: str, ops: list[dict], headers: dict | None = None) -> dict:
        return self._request("PATCH", f"/{rtype}/{urllib.parse.quote(rid, safe='')}", ops, headers,
                             content_type="application/json-patch+json")


# ---------------------------------------------------------------- catalogue side


def default_entries(data: dict) -> list[dict]:
    return [e for e in cat.smile_entries(data) if e.get("unversioned_default")]


def installed_entries(data: dict) -> list[dict]:
    """Smile entries whose resources are written to the repository."""
    return [e for e in cat.smile_entries(data)
            if e.get("smile", {}).get("install_mode", "STORE_AND_INSTALL") == "STORE_AND_INSTALL"]


def canonicals(tgz: bytes, package: str) -> list[Canonical]:
    """The top-level canonical resources of a package of the types in TYPES."""
    out = []
    with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as tar:
        for m in tar.getmembers():
            name = m.name
            if not (m.isfile() and name.startswith("package/") and name.count("/") == 1 and name.endswith(".json")):
                continue
            if name == "package/package.json" or name.startswith("package/.index"):
                continue
            f = tar.extractfile(m)
            try:
                r = json.load(f) if f else None
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("resourceType") in TYPES and r.get("url") and r.get("version"):
                out.append(Canonical(r["resourceType"], r["url"], r["version"], package))
    return sorted(out, key=lambda c: (c.type, c.url))


def package_canonicals(entry: dict, fetch: Callable[[str], bytes]) -> list[Canonical]:
    """The canonicals of the package Smile installs for the entry: its
    committed file when vendored, else the download held to its pin."""
    return canonicals(cat.package_bytes(entry, fetch), cat.entry_ref(entry))


# ---------------------------------------------------------------- server side


def copies(http: Http, c: Canonical) -> list[dict]:
    """Every copy of c.url on the server, most recently updated first."""
    bundle = http.search(c.type, {"url": c.url, "_sort": "-_lastUpdated", "_elements": "version", "_count": 50})
    out = []
    for e in bundle.get("entry", []) or []:
        r = e.get("resource") or {}
        meta = r.get("meta", {})
        marked = any(t.get("system") == TAG_SYSTEM for t in meta.get("tag", []) or [])
        out.append({"id": r.get("id"), "version": r.get("version"), "lastUpdated": meta.get("lastUpdated"),
                    "marked": marked})
    return out


@dataclass
class Finding:
    canonical: Canonical
    state: str  # ok | stale | missing | absent | error
    newest: str | None = None
    target_id: str | None = None


def check_one(http: Http, c: Canonical) -> Finding:
    found = copies(http, c)
    if not found:
        # The installer skips some resources (for example a CodeSystem HAPI
        # already carries); with no copy at all there is nothing to shadow.
        return Finding(c, "absent")
    if found[0]["version"] == c.version:
        if found[0]["marked"]:
            # A re-save that stopped between its two patches: newest, but still
            # carrying the marker tag. Re-saving drops it.
            return Finding(c, "stale", newest=c.version, target_id=found[0]["id"])
        return Finding(c, "ok", newest=c.version)
    match = [f for f in found if f["version"] == c.version]
    if not match:
        return Finding(c, "missing", newest=found[0]["version"])
    return Finding(c, "stale", newest=found[0]["version"], target_id=match[0]["id"])


def check(http: Http, items: list[Canonical]) -> list[Finding]:
    def one(c: Canonical) -> Finding:
        try:
            return check_one(http, c)
        except Exception as e:  # noqa: BLE001 (one unreadable resource must not stop the run)
            return Finding(c, "error", newest=f"{type(e).__name__}: {e}")
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(one, items))


def resave(http: Http, rtype: str, rid: str) -> None:
    """Make rtype/rid the newest copy of its URL without changing its content."""
    current = http.read(rtype, rid)
    if marker_index(current) is None:
        tags = current.get("meta", {}).get("tag") or []
        marker = {"system": TAG_SYSTEM, "code": TAG_CODE}
        add = {"op": "add", "path": "/meta/tag/-", "value": marker} if tags else \
            {"op": "add", "path": "/meta/tag", "value": [marker]}
        http.patch(rtype, rid, [version_test(current), add])
        current = http.read(rtype, rid)
    # HAPI may reorder tags on write, so find the marker again before removing it.
    i = marker_index(current)
    if i is None:
        raise RuntimeError(f"{rtype}/{rid}: the marker tag is not on the resource after adding it")
    http.patch(rtype, rid, [
        version_test(current),
        {"op": "test", "path": f"/meta/tag/{i}/system", "value": TAG_SYSTEM},
        {"op": "remove", "path": f"/meta/tag/{i}"},
    ], {"X-Meta-Snapshot-Mode": "TAG"})


def marker_index(resource: dict) -> int | None:
    tags = resource.get("meta", {}).get("tag") or []
    return next((i for i, t in enumerate(tags) if t.get("system") == TAG_SYSTEM), None)


def version_test(resource: dict) -> dict:
    return {"op": "test", "path": "/meta/versionId", "value": resource["meta"]["versionId"]}


# ---------------------------------------------------------------- the run


def probes(data: dict, fetch: Callable[[str], bytes], stored: set[str]) -> list[Canonical]:
    """One canonical per installed smile entry, of a type the server stores:
    when each is on the server, the startup install has reached every package
    (an install is additive). An entry with none of those types is skipped."""
    out = []
    for e in installed_entries(data):
        items = [c for c in package_canonicals(e, fetch) if c.type in stored]
        sds = [c for c in items if c.type == "StructureDefinition"]
        if sds or items:
            out.append((sds or items)[0])
    return out


def wait_for_seed(http: Http, items: list[Canonical], timeout: int, log, sleep=time.sleep) -> bool:
    waited = 0
    while True:
        waiting = []
        for c in items:
            versions = {f["version"] for f in copies(http, c)}
            if c.version not in versions:
                waiting.append(c.package)
        if not waiting:
            log(f"seed: every installed package is on the server ({len(items)} probes)")
            return True
        if waited >= timeout:
            log(f"seed: still waiting for {', '.join(waiting)} after {timeout} s")
            return False
        log(f"seed: waiting for {', '.join(waiting)}")
        sleep(60)
        waited += 60


def report(findings: list[Finding], log) -> tuple[list[Finding], list[Finding]]:
    stale = [f for f in findings if f.state == "stale"]
    missing = [f for f in findings if f.state in ("missing", "error")]
    counts = {s: sum(1 for f in findings if f.state == s) for s in ("ok", "stale", "missing", "absent", "error")}
    log(f"check: {counts['ok']} ok, {counts['stale']} shadowed by another version, "
        f"{counts['missing']} default version missing, {counts['absent']} not installed"
        + (f", {counts['error']} could not be read" if counts["error"] else ""))
    for f in findings:
        if f.state == "error":
            log(f"  unread:   {f.canonical.label()} ({f.newest})")
    for f in stale:
        why = "still carries the re-save marker tag" if f.newest == f.canonical.version else f"newest copy is {f.newest}"
        log(f"  shadowed: {f.canonical.label()} ({why})")
    for f in missing:
        if f.state == "missing":
            log(f"  missing:  {f.canonical.label()} (only other versions, newest {f.newest})")
    return stale, missing


def run(data: dict, http: Http, fetch: Callable[[str], bytes], apply: bool, rounds: int, settle: int,
        wait: int, log=print, sleep=time.sleep) -> int:
    entries = default_entries(data)
    log("unversioned defaults: " + ", ".join(cat.entry_ref(e) for e in entries))
    stored = http.resource_types()
    every = [c for e in entries for c in package_canonicals(e, fetch)]
    items = [c for c in every if c.type in stored]
    skipped = sorted({c.type for c in every} - stored)
    log(f"{len(items)} canonical resources to check"
        + (f"; the server does not store {', '.join(skipped)}, so those are not checked" if skipped else ""))
    seeded = True
    if wait:
        # Even if a package never arrives, restore what is there: one failed
        # install should not leave every default shadowed until the daily run.
        seeded = wait_for_seed(http, probes(data, fetch, stored), wait, log, sleep)
        # The probe resource of a package lands early in its install.
        sleep(settle)
    failed: list[str] = []
    # The package of a resource the run tried to re-save: its copy was on the
    # server, so the package is installed and the no-op install below stores
    # nothing. Counted on attempts, not successes: a patch whose answer was
    # lost may still have landed and changed what the validator should see.
    resaved_from: str | None = None
    for n in range(1, rounds + 1):
        stale, missing = report(check(http, items), log)
        if not stale and not missing:
            break
        if stale and not apply:
            log("check only: run with --apply to re-save the shadowed defaults")
            return 1
        if stale:
            log(f"round {n}: re-saving {len(stale)} resources")
            with ThreadPoolExecutor(WORKERS) as pool:
                failed = [msg for msg in pool.map(lambda f: try_resave(http, f), stale) if msg]
            resaved_from = resaved_from or stale[0].canonical.package
            for msg in failed:
                log(f"  re-save failed: {msg}")
        if n < rounds:
            # A startup install may still be writing copies; look again.
            sleep(settle)
    else:
        stale, missing = report(check(http, items), log)
    cleared = True
    if resaved_from:
        # The validator still holds the versions it resolved before the re-save.
        name, version = resaved_from.split("#", 1)
        try:
            http.clear_validation_cache(name, version)
            log(f"validator cache cleared (no-op STORE_ONLY install of {resaved_from})")
        except Exception as err:  # noqa: BLE001 (report it; the run then fails)
            cleared = False
            # A later run that finds nothing to re-save does not clear, so say how to do it by hand.
            log(f"could not clear the validator cache, so $validate may still answer with the older "
                f"version: {type(err).__name__}: {err}. Clear it with a reload-ig-config run of "
                f"{resaved_from} as a custom STORE_ONLY package with force_reinstall and skip_uninstall, "
                f"or restart the node")
    if not seeded:
        log("the seed wait timed out, so a package may not have installed; see the lines above")
    return 0 if seeded and cleared and not stale and not missing else 1


def try_resave(http: Http, f: Finding) -> str | None:
    try:
        resave(http, f.canonical.type, f.target_id)
        return None
    except Exception as e:  # noqa: BLE001 (report it and carry on with the rest)
        return f"{f.canonical.label()}: {type(e).__name__}: {e}"


def package_api_for(fhir_base: str, explicit: str | None) -> str | None:
    if explicit:
        return explicit
    return DEFAULT_PACKAGE_API if fhir_base.rstrip("/") == DEFAULT_FHIR_BASE else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--fhir-base", default=DEFAULT_FHIR_BASE)
    parser.add_argument("--package-api", default=None,
                        help="Smile package API of the node, used to clear the validator cache after a re-save "
                             f"(default {DEFAULT_PACKAGE_API} with the default --fhir-base)")
    parser.add_argument("--apply", action="store_true", help="re-save shadowed defaults (needs SMILECDR_AUTH_BASIC)")
    parser.add_argument("--rounds", type=int, default=1, help="check and re-save up to this many times")
    parser.add_argument("--settle", type=int, default=120, help="seconds between rounds")
    parser.add_argument("--wait-for-seed", type=int, default=0, metavar="SECONDS",
                        help="first wait until every installed smile entry is on the server")
    args = parser.parse_args(argv)
    for name, url in (("--fhir-base", args.fhir_base), ("--package-api", args.package_api or "https://")):
        if not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            parser.error(f"{name} must be https (or a local test server)")
    package_api = package_api_for(args.fhir_base, args.package_api)
    auth = os.environ.get("SMILECDR_AUTH_BASIC") or None
    if args.apply and not auth:
        parser.error("--apply needs SMILECDR_AUTH_BASIC")
    if auth:
        try:
            base64.b64decode(auth, validate=True)
        except ValueError:
            parser.error("SMILECDR_AUTH_BASIC is not base64")
    try:
        data = cat.load_file()
    except cat.CatalogueError as e:
        print(f"igs.yaml: {e}", file=sys.stderr)
        return 2
    cache: dict[str, bytes] = {}

    def fetch(url: str) -> bytes:
        if url not in cache:
            cache[url] = cat.http_get(url)
        return cache[url]

    return run(data, Http(args.fhir_base, auth, package_api), fetch, args.apply, max(1, args.rounds), args.settle,
               args.wait_for_seed)


if __name__ == "__main__":
    sys.exit(main())
