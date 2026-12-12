#!/usr/bin/env python3
"""Tests for restore_unversioned_defaults.py, against a fake FHIR server that
behaves like HAPI 8.10.0 where it matters: an identical PUT is a no-op, a tag
change is a new version, tags survive a PUT unless X-Meta-Snapshot-Mode: TAG,
and search sorts by lastUpdated."""

import hashlib
import io
import json
import os
import sys
import tarfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ig_catalogue as cat  # noqa: E402
import restore_unversioned_defaults as r  # noqa: E402


def tgz(resources: list[dict]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        files = {"package/package.json": {"name": "x", "version": "1"}}
        for res in resources:
            files[f"package/{res['resourceType']}-{res['url'].rsplit('/', 1)[1]}.json"] = res
        files["package/example/StructureDefinition-ignored.json"] = {
            "resourceType": "StructureDefinition", "url": "http://x/ignored", "version": "9"}
        for name, body in files.items():
            raw = json.dumps(body).encode()
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


def sd(name: str, version: str, rtype: str = "StructureDefinition") -> dict:
    return {"resourceType": rtype, "url": f"http://example.org/{rtype}/{name}", "version": version, "name": name}


class FakeHapi(r.Http):
    def __init__(self):
        super().__init__("https://fake", "auth")
        self.store: dict[tuple[str, str], dict] = {}
        self.clock = 0
        self.writes = 0
        self.cleared: list[tuple[str, str]] = []

    def clear_validation_cache(self, name, version):
        self.cleared.append((name, version))

    def add(self, res: dict) -> str:
        rid = str(len(self.store) + 1)
        self.clock += 1
        body = json.loads(json.dumps(res))
        body["id"] = rid
        body["meta"] = {"versionId": "1", "lastUpdated": f"{self.clock:06d}"}
        self.store[(res["resourceType"], rid)] = body
        return rid

    stored = {"StructureDefinition", "CodeSystem"}

    def resource_types(self):
        return set(self.stored)

    def search(self, rtype, params):
        hits = [b for (t, _), b in self.store.items() if t == rtype and b["url"] == params["url"]]
        hits.sort(key=lambda b: b["meta"]["lastUpdated"], reverse=True)
        return {"entry": [{"resource": {"id": b["id"], "version": b["version"], "meta": dict(b["meta"])}}
                          for b in hits]}

    def read(self, rtype, rid):
        return json.loads(json.dumps(self.store[(rtype, rid)]))

    def put(self, rtype, rid, body, headers=None):
        # aucore validates FHIR request bodies and rejects these resources.
        raise RuntimeError(f"PUT /{rtype}/{rid}: HTTP 422 request validation")

    def patch(self, rtype, rid, ops, headers=None):
        """JSON Patch with HAPI's tag rules: tags dropped by a write are kept
        unless X-Meta-Snapshot-Mode: TAG, new tags go first, and a write that
        changes nothing is suppressed."""
        old = self.store[(rtype, rid)]
        doc = json.loads(json.dumps(old))
        for op in ops:
            parts = op["path"].strip("/").split("/")
            parent = doc
            for k in parts[:-1]:
                parent = parent[int(k)] if isinstance(parent, list) else parent[k]
            last = parts[-1]
            if op["op"] == "test":
                got = parent[int(last)] if isinstance(parent, list) else parent.get(last)
                if got != op["value"]:
                    raise RuntimeError(f"PATCH /{rtype}/{rid}: HTTP 400 test failed at {op['path']}")
            elif op["op"] == "add":
                if isinstance(parent, list):
                    parent.append(op["value"]) if last == "-" else parent.insert(int(last), op["value"])
                else:
                    parent[last] = op["value"]
            elif op["op"] == "remove":
                del parent[int(last) if isinstance(parent, list) else last]
        old_tags = old["meta"].get("tag", [])
        new_tags = doc["meta"].get("tag", [])
        if (headers or {}).get("X-Meta-Snapshot-Mode") == "TAG":
            tags = new_tags
        else:
            tags = [t for t in new_tags if t not in old_tags] + old_tags
        strip = lambda d: {k: v for k, v in d.items() if k not in ("meta", "id")}  # noqa: E731
        if strip(old) == strip(doc) and tags == old_tags:
            return old  # suppressed no-op
        self.clock += 1
        self.writes += 1
        stored = {k: v for k, v in doc.items() if k != "meta"}
        stored["meta"] = {"versionId": str(int(old["meta"]["versionId"]) + 1), "lastUpdated": f"{self.clock:06d}"}
        if tags:
            stored["meta"]["tag"] = tags
        self.store[(rtype, rid)] = stored
        return stored

CATALOGUE = {
    "entries": [
        {"package": "p.core", "version": "2.0.0", "targets": ["smile"]},
        {"package": "p.core", "version": "3.0.0", "targets": ["smile"], "unversioned_default": True},
        {"package": "p.ext", "version": "1.0.0", "targets": ["smile"], "smile": {"install_mode": "STORE_ONLY"}},
    ],
}
NEW = [sd("patient", "3.0.0"), sd("condition", "3.0.0"), sd("codes", "3.0.0", "CodeSystem"),
       {"resourceType": "SearchParameter", "url": "http://example.org/sp", "version": "3.0.0"}]
OLD = [sd("patient", "2.0.0"), sd("condition", "2.0.0"), sd("codes", "2.0.0", "CodeSystem")]
PACKAGES = {"p.core#3.0.0": tgz(NEW), "p.core#2.0.0": tgz(OLD), "p.ext#1.0.0": tgz([sd("ext", "1.0.0")])}


def fetch(url: str) -> bytes:
    pkg, ver = url.rsplit("/", 2)[-2:]
    return PACKAGES[f"{pkg}#{ver}"]


class PackageReadTests(unittest.TestCase):
    def test_a_package_is_read_from_where_smile_gets_it_and_held_to_its_pin(self):
        e = {"package": "p.core", "version": "3.0.0", "targets": ["smile"],
             "smile": {"package_url": "https://hl7.org/fhir/p.core/3.0.0",
                       "package_sha256": hashlib.sha256(PACKAGES["p.core#3.0.0"]).hexdigest()}}
        self.assertEqual(len(r.package_canonicals(e, fetch)), 3)
        e["smile"]["package_sha256"] = "0" * 64
        with self.assertRaisesRegex(cat.CatalogueError, "smile.package_sha256"):
            r.package_canonicals(e, fetch)


class RestoreTests(unittest.TestCase):
    def server(self, order=("new", "old")) -> FakeHapi:
        s = FakeHapi()
        for which in order:
            for res in NEW if which == "new" else OLD:
                if res["resourceType"] != "SearchParameter":
                    s.add(res)
        return s

    def go(self, s, apply, rounds=1):
        lines = []
        code = r.run(CATALOGUE, s, fetch, apply, rounds, 0, 0, log=lines.append, sleep=lambda _: None)
        return code, "\n".join(lines)

    def newest(self, s, name, rtype="StructureDefinition"):
        return s.search(rtype, {"url": f"http://example.org/{rtype}/{name}"})["entry"][0]["resource"]["version"]

    def test_canonicals_skip_examples_and_search_parameters(self):
        items = r.canonicals(PACKAGES["p.core#3.0.0"], "p.core#3.0.0")
        self.assertEqual([(c.type, c.url.rsplit("/", 1)[1]) for c in items],
                         [("CodeSystem", "codes"), ("StructureDefinition", "condition"),
                          ("StructureDefinition", "patient")])

    def test_check_only_reports_shadowed_defaults_and_writes_nothing(self):
        s = self.server()
        code, out = self.go(s, apply=False)
        self.assertEqual(code, 1)
        self.assertIn("3 shadowed by another version", out)
        self.assertEqual(s.writes, 0)

    def test_apply_makes_the_default_newest_without_changing_it(self):
        s = self.server()
        before = {k: v for k, v in s.store.items() if v["version"] == "3.0.0"}
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 0, out)
        for name in ("patient", "condition"):
            self.assertEqual(self.newest(s, name), "3.0.0")
        self.assertEqual(self.newest(s, "codes", "CodeSystem"), "3.0.0")
        for key, old in before.items():
            now = s.store[key]
            self.assertNotIn("tag", now["meta"])
            self.assertEqual({k: v for k, v in now.items() if k != "meta"}, {k: v for k, v in old.items() if k != "meta"})
        self.assertEqual(s.writes, 6)  # two writes per shadowed resource

    def test_nothing_to_do_when_installed_in_order(self):
        s = self.server(order=("old", "new"))
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 0)
        self.assertEqual(s.writes, 0)
        self.assertIn("3 ok", out)

    def test_a_second_run_is_a_no_op(self):
        s = self.server()
        self.go(s, apply=True)
        writes = s.writes
        code, _ = self.go(s, apply=True)
        self.assertEqual((code, s.writes), (0, writes))

    def test_missing_default_fails_and_is_not_written(self):
        s = FakeHapi()
        for res in OLD:
            s.add(res)
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 1)
        self.assertIn("default version missing", out)
        self.assertEqual(s.writes, 0)

    def test_existing_tags_survive_the_resave(self):
        s = FakeHapi()
        tagged = dict(NEW[0], meta={"tag": [{"system": "http://keep", "code": "me"}]})
        rid = s.add(tagged)
        s.store[("StructureDefinition", rid)]["meta"]["tag"] = [{"system": "http://keep", "code": "me"}]
        s.add(OLD[0])
        r.resave(s, "StructureDefinition", rid)
        self.assertEqual(s.store[("StructureDefinition", rid)]["meta"]["tag"], [{"system": "http://keep", "code": "me"}])
        self.assertEqual(self.newest(s, "patient"), "3.0.0")

    def test_types_the_server_does_not_store_are_not_checked(self):
        s = self.server()
        s.stored = {"StructureDefinition"}
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 0, out)
        self.assertIn("does not store CodeSystem", out)
        self.assertEqual(self.newest(s, "codes", "CodeSystem"), "2.0.0")
        self.assertEqual(s.writes, 4)

    def test_a_half_finished_resave_is_finished(self):
        s = self.server()
        rid = next(k[1] for k, v in s.store.items() if v["version"] == "3.0.0" and v["name"] == "patient")
        s.patch("StructureDefinition", rid, [{"op": "add", "path": "/meta/tag",
                                               "value": [{"system": r.TAG_SYSTEM, "code": r.TAG_CODE}]}])
        # patch 1 landed, patch 2 never ran
        code, out = self.go(s, apply=False)
        self.assertIn("still carries the re-save marker tag", out)
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 0, out)
        self.assertNotIn("tag", s.store[("StructureDefinition", rid)]["meta"])

    def test_a_seed_timeout_still_restores_and_fails(self):
        s = self.server()
        s.store = {k: v for k, v in s.store.items() if v["name"] != "condition" or v["version"] != "2.0.0"}
        lines = []
        probe_missing = r.Canonical("StructureDefinition", "http://example.org/never", "1", "p.never#1")
        orig = r.probes
        r.probes = lambda *a: [probe_missing]
        try:
            code = r.run(CATALOGUE, s, fetch, True, 1, 0, 1, log=lines.append, sleep=lambda _: None)
        finally:
            r.probes = orig
        self.assertEqual(code, 1)
        self.assertEqual(self.newest(s, "patient"), "3.0.0", lines)
        self.assertTrue(any("seed wait timed out" in x for x in lines), lines)

    def test_a_failed_write_is_reported_not_raised(self):
        s = self.server()
        real = s.patch

        def flaky(rtype, rid, ops, headers=None):
            if s.store[(rtype, rid)].get("name") == "condition":
                raise RuntimeError("PATCH refused: HTTP 403")
            return real(rtype, rid, ops, headers)
        s.patch = flaky
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 1)
        self.assertIn("re-save failed", out)
        self.assertIn("HTTP 403", out)
        self.assertEqual(self.newest(s, "patient"), "3.0.0")

    def test_a_resource_changed_in_between_is_left_for_the_next_round(self):
        s = self.server()
        rid = next(k[1] for k, v in s.store.items() if v["version"] == "3.0.0" and v["name"] == "patient")
        real = s.read

        def racing(rtype, rid_):
            body = real(rtype, rid_)
            if rid_ == rid and body["meta"]["versionId"] == "1":
                body["meta"]["versionId"] = "0"  # someone wrote it after this read
            return body
        s.read = racing
        with self.assertRaisesRegex(RuntimeError, "test failed at /meta/versionId"):
            r.resave(s, "StructureDefinition", rid)
        self.assertEqual(s.store[("StructureDefinition", rid)]["meta"]["versionId"], "1")
        s.read = real
        r.resave(s, "StructureDefinition", rid)
        self.assertEqual(self.newest(s, "patient"), "3.0.0")
        self.assertNotIn("tag", s.store[("StructureDefinition", rid)]["meta"])

    def test_an_unexpected_error_is_reported_not_raised(self):
        s = self.server()
        real = s.read

        def broken(rtype, rid):
            body = real(rtype, rid)
            if body.get("name") == "condition":
                del body["meta"]["versionId"]
            return body
        s.read = broken
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 1)
        self.assertIn("KeyError", out)
        self.assertEqual(self.newest(s, "patient"), "3.0.0")

    def test_the_validator_cache_is_cleared_once_after_a_resave(self):
        s = self.server()
        lines = []
        code = r.run(CATALOGUE, s, fetch, True, 3, 0, 0, log=lines.append, sleep=lambda _: None)
        self.assertEqual(code, 0, lines)
        self.assertEqual(s.cleared, [("p.core", "3.0.0")])
        self.assertIn("validator cache cleared (no-op STORE_ONLY install of p.core#3.0.0)", lines)

    def test_check_only_never_clears(self):
        s = self.server()
        self.go(s, apply=False)
        self.assertEqual(s.cleared, [])

    def test_a_lost_patch_answer_still_clears(self):
        s = self.server()
        real = s.patch

        def lost(rtype, rid, ops, headers=None):
            real(rtype, rid, ops, headers)
            raise RuntimeError("PATCH: The read operation timed out")
        s.patch = lost
        code, out = self.go(s, apply=True)
        self.assertEqual(s.cleared, [("p.core", "3.0.0")], out)

    def test_the_cache_clear_request(self):
        sent = []

        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"<html>ok</html>"

        def urlopen(req, timeout):
            sent.append(req)
            return Resp()
        orig = r.urllib.request.urlopen
        r.urllib.request.urlopen = urlopen
        try:
            r.Http(r.DEFAULT_FHIR_BASE, "YTpi", r.DEFAULT_PACKAGE_API).clear_validation_cache("p.core", "3.0.0")
        finally:
            r.urllib.request.urlopen = orig
        req = sent[0]
        self.assertEqual(req.get_method(), "PUT")
        self.assertEqual(req.full_url, "https://smile.sparked-fhir.com/aucore/package/write/install/by-spec")
        self.assertEqual(json.loads(req.data), {"name": "p.core", "version": "3.0.0",
                                                "installMode": "STORE_ONLY", "fetchDependencies": False})
        self.assertEqual(req.get_header("Authorization"), "Basic YTpi")
        self.assertEqual(req.get_header("Content-type"), "application/json")

    def test_package_api_defaults_only_for_the_default_base(self):
        self.assertEqual(r.package_api_for(r.DEFAULT_FHIR_BASE + "/", None), r.DEFAULT_PACKAGE_API)
        self.assertIsNone(r.package_api_for("http://127.0.0.1:8080/fhir", None))
        self.assertEqual(r.package_api_for("http://127.0.0.1:8080/fhir", "http://127.0.0.1:8080/pkg"),
                         "http://127.0.0.1:8080/pkg")

    def test_the_cache_is_left_alone_when_nothing_was_resaved(self):
        s = self.server(order=("old", "new"))
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 0, out)
        self.assertEqual(s.cleared, [])

    def test_a_failed_cache_clear_fails_the_run(self):
        s = self.server()

        def refuse(name, version):
            raise RuntimeError("PUT /write/install/by-spec: HTTP 403")
        s.clear_validation_cache = refuse
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 1)
        self.assertIn("could not clear the validator cache", out)
        self.assertEqual(self.newest(s, "patient"), "3.0.0")

    def test_a_failed_read_fails_the_run_without_a_traceback(self):
        s = self.server(order=("old", "new"))
        real = s.search

        def flaky(rtype, params):
            if params["url"].endswith("/condition"):
                raise RuntimeError("Connection reset by peer")
            return real(rtype, params)
        s.search = flaky
        code, out = self.go(s, apply=True)
        self.assertEqual(code, 1)
        self.assertIn("1 could not be read", out)

    def test_probes_cover_installed_entries_only(self):
        items = r.probes(CATALOGUE, fetch, {"StructureDefinition"})
        self.assertEqual(sorted(c.package for c in items), ["p.core#2.0.0", "p.core#3.0.0"])

    def test_probes_only_use_types_the_server_stores(self):
        items = r.probes(CATALOGUE, fetch, {"CodeSystem"})
        self.assertEqual({c.type for c in items}, {"CodeSystem"})
        self.assertEqual(r.probes(CATALOGUE, fetch, {"Questionnaire"}), [])

    def test_waiting_for_the_seed_then_restoring(self):
        s = self.server()
        lines = []
        code = r.run(CATALOGUE, s, fetch, True, 1, 0, 60, log=lines.append, sleep=lambda _: None)
        self.assertEqual(code, 0, lines)
        self.assertTrue(any("every installed package is on the server" in x for x in lines), lines)

    def test_wait_for_seed_times_out_when_a_package_is_absent(self):
        s = FakeHapi()
        for res in NEW:
            if res["resourceType"] != "SearchParameter":
                s.add(res)
        lines = []
        ok = r.wait_for_seed(s, r.probes(CATALOGUE, fetch, {"StructureDefinition"}), 0, lines.append)
        self.assertFalse(ok)
        self.assertIn("p.core#2.0.0", lines[-1])

    def test_real_catalogue_names_its_defaults(self):
        data = r.cat.load_file()
        refs = [r.cat.entry_ref(e) for e in r.default_entries(data)]
        self.assertIn("hl7.fhir.au.core#3.0.0-preview1", refs)


if __name__ == "__main__":
    unittest.main()
