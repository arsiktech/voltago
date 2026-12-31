"""Offline Endolla listing proof through the Spain refresh and its independent gates."""
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]

import agent_mcp
import community
import ingest_sources as ingest
import runtime_refresh as runtime
import server
import test_official_national_sources as fixtures
from source_matrix import absence_proof, absence_unproven, column_fetches
from station_identity import distance_m
from station_retention import apply_retention, build_time
from test_public_hardening import _start_server, _stop_server
from test_station_retention import gate


def snapshot(*, missing=False, fallback=()):
    """Run the actual adapter, including its cache fallback, against local responses."""
    fixture = fixtures.BarcelonaEndollaTests
    locations = []
    for i in range(1 if missing else 0, 11):
        site = deepcopy(fixture.ONE_SITE["locations"][0])
        site["id"] = str(100 + i)
        site["stations"][0]["notes"] = f"Test garage {i}"
        site["coordinates"]["latitude"] = 41.38 + i * 0.00265
        locations.append(site)
    # Other on-street locations count towards the source population, not this tariff.
    locations.extend([{"onstreet_location": True}] * 90)
    responses = {
        ingest.BARCELONA_ENDOLLA_LOCATIONS_URL: ("locations.json", json.dumps({"locations": locations})),
        ingest.BARCELONA_ENDOLLA_STATUS_URL: ("status.json", '{"locations": []}'),
        ingest.BARCELONA_ENDOLLA_TARIFF_URL: ("tariff.html", fixture.TARIFF_HTML),
        ingest.BARCELONA_ENDOLLA_FAQ_URL: ("faq.html", fixture.UNIFIED_FAQ_HTML),
    }

    def fetch(url, **kwargs):
        name, body = responses[url]
        if name in fallback:
            raise TimeoutError("fixture")
        return body.encode()

    with tempfile.TemporaryDirectory() as tmp, patch.object(ingest, "CACHE", Path(tmp)), \
            patch.object(ingest, "fetch", fetch), patch.object(ingest, "FETCH_EVIDENCE", []):
        for name, body in responses.values():
            if name in fallback:
                cached = Path(tmp) / f"barcelona_endolla_{name}"
                cached.write_text(body, encoding="utf-8")
                os.utime(cached, (time.time() - 36 * 3600,) * 2)
        records = []
        ingest.source_barcelona_endolla(records)
        return {"generated_at": ingest.now_iso(), "records": records, "errors": [],
                "fetch_evidence": ingest.fetch_evidence_payload()}


class EndollaRetentionTests(unittest.TestCase):
    def setUp(self):
        self.baseline = snapshot()
        self.old = self.baseline["records"][0]

    def test_only_the_locations_listing_decides_absence(self):
        for detail in ("faq.html", "tariff.html", "status.json"):
            with self.subTest(detail=detail):
                candidate = snapshot(missing=True, fallback=[detail])
                self.assertEqual(column_fetches(candidate)["endolla"]["failed_parts"], 1)
                rebuilt, report = apply_retention(self.baseline, candidate)
                self.assertEqual(report["new"], [self.old["id"]])
                code, result = gate(self.baseline, rebuilt)
                self.assertEqual(code, 0, result["failures"])
                self.assertEqual(result["delta"]["missing_ids"], 0)

    def test_bad_location_evidence_cannot_be_replaced_by_fresh_details(self):
        candidate = snapshot(missing=True)
        now = build_time(candidate["generated_at"])
        listing, *details = candidate["fetch_evidence"]["artifacts"]
        for change in (None, {"fetched_at": "yesterday"}, {"fetched_at": (now - timedelta(hours=1)).isoformat()},
                       {"fetched_at": (now + timedelta(minutes=6)).isoformat()}, {"age_seconds": 3600},
                       {"cache_name": "barcelona_endolla_locations.json.bak"}, {"cache": {}}, {"cache": "invalid"},
                       {"cache": {**listing["cache"], "stale": True}}, {"cache": {**listing["cache"], "fallback": True}},
                       {"url": ingest.BARCELONA_ENDOLLA_STATUS_URL}, {"error": "TimeoutError"}):
            with self.subTest(change=change):
                candidate["fetch_evidence"]["artifacts"] = details if change is None else [dict(listing, **change), *details]
                self.assertTrue(absence_unproven(absence_proof(candidate, now), self.old))
        candidate["fetch_evidence"]["artifacts"] = [listing, *details]
        candidate["errors"] = [{"source": "source_barcelona_endolla", "error": "partial"}]
        self.assertTrue(absence_unproven(absence_proof(candidate, now), self.old))

    def test_gate_rechecks_the_retained_row_and_its_listing_proof(self):
        rebuilt, _ = apply_retention(self.baseline, snapshot(missing=True))
        edited = deepcopy(rebuilt)
        edited["retained_records"][0]["name"] = "Changed"
        self.assertIn("differs from its baseline", str(gate(self.baseline, edited)[1]["failures"]))
        rebuilt["fetch_evidence"]["artifacts"].pop(0)
        self.assertIn("absence is not proven", str(gate(self.baseline, rebuilt)[1]["failures"]))

    def test_unrelated_or_ambiguous_new_locations_do_not_take_over_the_id(self):
        for offsets in ((0.00265,), (-0.0001, 0.0001)):
            with self.subTest(offsets=offsets):
                candidate = snapshot(missing=True, fallback=["faq.html"])
                for i, offset in enumerate(offsets):
                    candidate["records"].append({**self.old, "id": f"other-{i}", "lat": self.old["lat"] + offset,
                                                 "raw": {"endolla_location_id": str(900 + i)}})
                rebuilt, report = apply_retention(self.baseline, candidate)
                self.assertEqual(report["keyless_renames"], {})
                self.assertEqual(report["new"], [self.old["id"]])
                self.assertFalse(any(row.get("merged_ids") for row in rebuilt["records"]))

    def runtime_bundle(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        seed = state / "runs" / "seed"
        seed.mkdir(parents=True)
        for name in runtime.BUNDLE:
            (seed / name).write_text("")
        (seed / "free_intelligence.json").write_text(json.dumps(self.baseline))
        runtime.publish_bundle(state, seed)
        current = state / "current" / "free_intelligence.json"
        self.enterContext(patch.dict(os.environ, VOLTA_INTELLIGENCE_DB=str(current)))
        self.enterContext(patch.object(server, "live_response", side_effect=AssertionError("unexpected live lookup")))
        self.enterContext(patch.object(server, "_KNOWN_IDS_CACHE", {"ts": 0, "ids": set()}))
        self.addCleanup(community.configure, community._DB_PATH, community._PHOTOS_DIR)
        community.configure(state / "community.db", state / "photos")
        return state, current

    def test_exact_import_checks_fetch_metadata_even_with_all_ids_present(self):
        state, current = self.runtime_bundle()
        original = current.resolve()
        path = state / "import.json"
        self.enterContext(patch.dict(server.RATE_BUCKETS, clear=True))
        httpd, thread = _start_server()
        self.addCleanup(_stop_server, httpd, thread)

        def statuses():
            codes = []
            for route in ("source-health", "sources", "location-sources?bbox=41.37,2.14,41.43,2.20"):
                with closing(HTTPConnection(*httpd.server_address, timeout=5)) as client:
                    client.request("GET", "/api/" + route)
                    with client.getresponse() as response:
                        response.read()
                        codes.append(response.status)
            return codes

        artifacts = self.baseline["fetch_evidence"]["artifacts"]
        locations, *_, faq = artifacts
        invalid = [
            [*artifacts[:-1], dict(faq, cache="invalid")],
            [dict(locations, cache=123), *artifacts[1:]],
            [{"cache_name": "osm_es_area_chargers_1.json", "cache": True}],
            [{"cache_name": "other.json", "cache": []}],
            [{"cache": False}], [{"cache": 0}], [{"cache": ""}], [{"cache": [1]}],
            [None], [42], {}, "invalid", None,
        ]
        for i, evidence in enumerate([{"artifacts": entries} for entries in invalid] + ["invalid"]):
            with self.subTest(case=i):
                candidate = {**self.baseline, "fetch_evidence": evidence}
                path.write_text(json.dumps(candidate))
                code = runtime.refresh(ROOT, state, 30, candidate_path=path)
                receipt = json.loads((state / "last.json").read_text())
                self.assertEqual((code, receipt["stage"], statuses()), (1, "delta", [200] * 3))
                self.assertIn("fetch_evidence", receipt["gate_failures"][0])
                self.assertFalse(receipt["promoted"])
                self.assertEqual(current.resolve(), original)
                # Direct reads of an older bad bundle must stay usable too.
                with patch.object(server, "load_intelligence_meta", return_value=candidate):
                    self.assertEqual(statuses(), [200] * 3)
                    self.assertIn(receipt["gate_failures"][0], server.source_health_summary()["intelligence"]["errors"])
                self.assertFalse(absence_proof(candidate, build_time(candidate["generated_at"]))["evidence"])

        # Older catalogues may omit cache metadata or record it as null.
        locations.pop("cache")
        faq["cache"] = None
        path.write_text(json.dumps(self.baseline))
        self.assertEqual(runtime.refresh(ROOT, state, 30, candidate_path=path), 0)
        self.assertNotEqual(current.resolve(), original)
        self.assertEqual(current.read_bytes(), path.read_bytes())
        self.assertEqual(statuses(), [200] * 3)

    def test_refresh_rejection_retention_and_return(self):
        state, current = self.runtime_bundle()
        real_stage = runtime.run_stage

        def refresh(candidate, *, rejected=False, strategy="auto", imported=False):
            def stage(root, run, name, argv, timeout):
                if name == "build":
                    Path(argv[argv.index("--out") + 1]).write_text(json.dumps(candidate))
                    return
                self.assertIn(name, {"delta", "canary"})
                return real_stage(root, run, name, argv, timeout)

            previous = current.resolve()
            path = state / "candidate.json" if imported else None
            if path:
                path.write_text(json.dumps(candidate))
            with patch.object(runtime, "run_stage", stage):
                code = runtime.refresh(ROOT, state, 30, strategy=strategy, candidate_path=path)
            receipt = json.loads((state / "last.json").read_text())
            self.assertEqual(code, int(rejected), receipt.get("gate_failures") or receipt.get("error"))
            if rejected:
                self.assertEqual(receipt["stage"], "delta")
                self.assertIn("zero missing IDs", receipt["error"])
                self.assertEqual(current.resolve(), previous)
                if strategy == "global" or imported:
                    self.assertNotIn("station_retention", receipt)
            else:
                self.assertTrue(receipt["promoted"])
                self.assertEqual(receipt["delta"]["delta"]["missing_ids"], 0)
            return receipt

        sid = self.old["id"]
        refresh(snapshot())
        community.record_checkin(sid, "charged", known_station=lambda key: key in server.known_station_ids())
        refresh({**snapshot(missing=True), "geographic_scope": "global"}, rejected=True, strategy="global")
        refresh(snapshot(missing=True), rejected=True, imported=True)
        refresh(snapshot(missing=True, fallback=["locations.json"]), rejected=True)
        candidate = snapshot(missing=True, fallback=["faq.html", "tariff.html", "status.json"])
        self.assertAlmostEqual(distance_m(self.old, candidate["records"][0]), 295, delta=1)
        receipt = refresh(candidate)
        self.assertEqual(receipt["station_retention"]["new"], [sid])
        self.assertEqual(receipt["station_retention"]["auto_retired"], [])
        self.assertEqual(receipt["station_retention"]["keyless_renames"], {})
        self.assertEqual(receipt["delta"]["rebuilt"]["records"], 10)
        floor = receipt["canary"]["source_family_threshold"]["baseline"][self.old["source"]]
        self.assertEqual((floor["reference"], floor["floor"], floor["current"]), (11, 10, 10))
        self.assertNotIn(sid, {row["id"] for row in server.load_all_leads()})
        self.assertNotIn(sid, {row["id"] for row in server.intelligence_response({})["records"]})
        server._KNOWN_IDS_CACHE["ts"] = 0
        community.record_checkin(sid, "occupied", known_station=lambda key: key in server.known_station_ids())
        view = agent_mcp.get_charger({"id": sid}, server)["structured"]
        self.assertEqual(view["community"]["checkins"], 2)
        self.assertEqual(view["decision"]["label"], "No longer listed")
        self.assertEqual(server.charger_listing_response({"ids": [sid]})[1]["chargers"][sid]["last_listed_at"],
                         view["no_longer_listed"]["last_listed_at"])
        self.assertFalse(view["evidence"]["live_verified"])
        self.assertIsNone(view["hardware"]["available_connectors"])
        self.assertIsNone(view["price"]["price_now_eur_kwh"])
        self.assertIsNone(view["price"]["lowest_published_eur_kwh"])
        self.assertEqual(refresh(snapshot())["station_retention"]["returned"], [sid])
        self.assertIsNone(server.retained_station(sid))
        self.assertIn(sid, {row["id"] for row in server.load_all_leads()})
