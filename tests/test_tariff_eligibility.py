#!/usr/bin/env python3
"""Tests for structured tariff eligibility, winning-source provenance, and monotonic site restrictions."""
from __future__ import annotations

import ast
import copy
import gzip
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import ingest_sources as ing  # noqa: E402
from scripts import canarias_enrichment as enrichment  # noqa: E402
from scripts import tariff_eligibility as te  # noqa: E402
from scripts.canarias_details import parse_canarias_detail  # noqa: E402

LAT, LON = 28.41543, -16.54291
LAT_14M = LAT + 0.000126  # ~14.0 m north
CANARIAS_URL = "https://canariasterecarga.com/es/p00246/"
OSM_URL = "https://www.openstreetmap.org/node/99887766"
OCM_URL = "https://map.openchargemap.io/?mode=details&id=554433"
DGT_URL = ing.DGT_NAP_CATALOG_URL
CANARIAS_FIXTURES = Path(__file__).parent / "fixtures" / "canarias_details"


def build_two_stage(rows):
    def fixture_source(records):
        records.extend(copy.deepcopy(rows))

    with mock.patch.object(ing, "ACTIVE_SOURCE_ADAPTERS", (fixture_source,)), \
            mock.patch.object(ing, "enrich_price_evidence", return_value={}), \
            mock.patch.object(ing, "policy_urlopen", side_effect=AssertionError("No network in fixture build")), \
            redirect_stdout(io.StringIO()):
        payload = ing.build_payload()
    assert payload["errors"] == [], payload["errors"]
    return payload["records"]


def make_mapareve_row(*, location_id="loc-1", name="Parking Central Norte", address="Calle Valois 1",
                      lat=LAT, lon=LON, elements=None, tariff_extra=None,
                      location_parking_restrictions=None, evse_parking_restrictions=None):
    tariff_body = {
        "id": f"tariff-{location_id}", "currency": "EUR",
        "elements": elements if elements is not None else [{"price_components": [{"type": "ENERGY", "price": 0.39}]}],
        **(tariff_extra or {}),
    }
    evse = {
        "evse_id": f"ES*TST*E{location_id}*1", "status": "AVAILABLE", "status_updated_at": "2026-10-15T10:00:00Z",
        "connectors": [{"id": f"conn-{location_id}", "standard": "IEC_62196_T2", "format": "SOCKET",
                        "max_electric_power": 22000, "tariffs": [{"tariff": tariff_body}]}],
    }
    if evse_parking_restrictions is not None:
        evse["parking_restrictions"] = list(evse_parking_restrictions)
    row = {
        "id": location_id, "name": name, "address": address, "postal_code": "38400",
        "coordinates": {"latitude": str(lat), "longitude": str(lon)}, "status": "AVAILABLE",
        "total_evse": 1, "owner": {"name": "Public Operator SA"}, "evses": [evse],
    }
    if location_parking_restrictions is not None:
        row["parking_restrictions"] = list(location_parking_restrictions)
    parsed = ing.parse_mapareve_public_pages([{"data": [row], "pagination": {"page": 1, "per_page": 20, "next": None}}])
    assert len(parsed) == 1
    return parsed[0]


def make_osm_row(*, price_min=None, tags=None, lat=LAT, lon=LON, name="Parking Central Norte", address="Calle Valois 1"):
    raw = {"amenity": "charging_station", "osm_type": "node", "osm_id": 99887766, "socket:type2": "2", **(tags or {})}
    rows = []
    ing.add_record(
        rows, source="OpenStreetMap public tags", source_url=OSM_URL, name=name, address=address,
        city="Puerto de la Cruz", lat=lat, lon=lon, price_min=price_min,
        free_condition="OSM tag" if price_min is not None else "OSM price missing",
        reliability="community-free" if price_min == 0 else "community-cost" if price_min is not None else "community-price-unknown",
        raw=raw, connectors=[ing.connector_ref("Type 2", count=2, power_kw=22, source_url=OSM_URL)],
    )
    return rows[0]


def make_ocm_row(*, price_min=None, raw_extra=None, lat=LAT, lon=LON, name="Parking Central Norte", address="Calle Valois 1"):
    raw = {"ID": 554433, "LastVerified": ing.now_iso(), **(raw_extra or {})}
    rows = []
    ing.add_record(
        rows, source="OpenChargeMap public snapshot", source_url=OCM_URL, name=name, address=address,
        city="Puerto de la Cruz", lat=lat, lon=lon, price_min=price_min, free_condition="OCM usage cost",
        reliability="community-cost" if price_min is not None else "community-price-unknown",
        raw=raw, connectors=[ing.connector_ref("Type 2", count=2, power_kw=22, source_url=OCM_URL)],
    )
    return rows[0]


class StdlibOnlyGuardTests(unittest.TestCase):
    def test_tariff_eligibility_uses_only_python_stdlib(self) -> None:
        source_path = ROOT / "scripts" / "tariff_eligibility.py"
        tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertIn(alias.name.split(".")[0], sys.stdlib_module_names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                self.assertIn((node.module or "").split(".")[0], sys.stdlib_module_names)


class MapaReveOcpiRestrictionsTests(unittest.TestCase):
    def test_unconditional_eur_energy_and_zero_parking_are_eligible(self) -> None:
        row = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.38}]}])
        resolved = row["resolved_tariff"]
        self.assertTrue(resolved["reference_eligible"])
        self.assertEqual((resolved["price_min"], resolved["currency"], resolved["unit"], resolved["exclusion_reasons"]), (0.38, "EUR", "kWh", []))
        zero_parking = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.25}, {"type": "PARKING_TIME", "price": 0.0}]}])
        self.assertTrue(zero_parking["resolved_tariff"]["reference_eligible"])

    def test_ocpi_element_restrictions_block_reference_eligibility(self) -> None:
        cases = [
            ("time_window", {"start_time": "22:00", "end_time": "06:00"}, "ocpi_restriction:start_time"),
            ("day_of_week", {"day_of_week": ["SATURDAY", "SUNDAY"]}, "ocpi_restriction:day_of_week"),
            ("min_duration", {"min_duration": 3600}, "ocpi_restriction:min_duration"),
            ("max_duration", {"max_duration": 7200}, "ocpi_restriction:max_duration"),
            ("min_kwh", {"min_kwh": 10.0}, "ocpi_restriction:min_kwh"),
            ("max_kwh", {"max_kwh": 40.0}, "ocpi_restriction:max_kwh"),
            ("min_power", {"min_power": 11.0}, "ocpi_restriction:min_power"),
            ("max_power", {"max_power": 22.0}, "ocpi_restriction:max_power"),
            ("min_current", {"min_current": 16}, "ocpi_restriction:min_current"),
            ("max_current", {"max_current": 32}, "ocpi_restriction:max_current"),
            ("date_range", {"start_date": "2026-06-01", "end_date": "2026-09-01"}, "ocpi_restriction:start_date"),
            ("reservation", {"reservation": "RESERVATION"}, "ocpi_restriction:reservation"),
        ]
        for label, restriction, expected_code in cases:
            with self.subTest(case=label):
                row = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.22}], "restrictions": restriction}])
                resolved = row["resolved_tariff"]
                self.assertFalse(resolved["reference_eligible"])
                self.assertIn("ocpi_tariff_restrictions", resolved["exclusion_reasons"])
                self.assertIn(expected_code, resolved["exclusion_reasons"])
                self.assertEqual(row["connectors"][0]["raw"]["tariff_restrictions"], [restriction])

    def test_mixed_elements_extra_charges_non_eur_and_profile_types_fail_closed(self) -> None:
        mixed = make_mapareve_row(elements=[
            {"price_components": [{"type": "ENERGY", "price": 0.45}], "restrictions": {}},
            {"price_components": [{"type": "ENERGY", "price": 0.18}], "restrictions": {"start_time": "00:00", "end_time": "06:00"}},
        ])
        self.assertEqual(mixed["price_min"], 0.18)
        self.assertFalse(mixed["resolved_tariff"]["reference_eligible"])
        for label, elements, extra, reason in [
            ("flat_fee", [{"price_components": [{"type": "ENERGY", "price": 0.25}, {"type": "FLAT", "price": 1.0}]}], None, "ocpi_non_energy_component"),
            ("time_fee", [{"price_components": [{"type": "ENERGY", "price": 0.25}, {"type": "TIME", "price": 0.05}]}], None, "ocpi_non_energy_component"),
            ("non_eur", [{"price_components": [{"type": "ENERGY", "price": 0.25}]}], {"currency": "USD"}, "non_eur_currency"),
            ("profile_type", [{"price_components": [{"type": "ENERGY", "price": 0.25}]}], {"type": "PROFILE_CHEAP"}, "ocpi_tariff_type:PROFILE_CHEAP"),
            ("date_window", [{"price_components": [{"type": "ENERGY", "price": 0.25}]}], {"start_date_time": "2026-01-01T00:00:00Z"}, "ocpi_tariff_date_window"),
            ("tariff_restrictions", [{"price_components": [{"type": "ENERGY", "price": 0.25}]}], {"restrictions": {"day_of_week": ["MONDAY"]}}, "ocpi_tariff_restrictions"),
        ]:
            with self.subTest(case=label):
                row = make_mapareve_row(elements=elements, tariff_extra=extra)
                self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                self.assertIn(reason, row["resolved_tariff"]["exclusion_reasons"])


class OsmStructuredTagEligibilityTests(unittest.TestCase):
    def test_clean_unconditional_osm_tariffs_are_eligible(self) -> None:
        self.assertTrue(make_osm_row(price_min=0.0, tags={"fee": "no", "access": "yes", "motorcar": "yes"})["resolved_tariff"]["reference_eligible"])
        paid = make_osm_row(price_min=0.35, tags={"fee": "yes", "charge": "0.35 EUR/kWh", "access": "yes"})
        self.assertTrue(paid["resolved_tariff"]["reference_eligible"])
        self.assertEqual(paid["resolved_tariff"]["price_min"], 0.35)

    def test_conditional_and_non_kwh_osm_tags_are_excluded(self) -> None:
        cases = [
            ("fee_conditional", 0.0, {"fee": "no", "fee:conditional": "yes @ (stay > 2 hours)"}, "osm_fee_conditional"),
            ("charge_conditional", 0.25, {"fee": "yes", "charge": "0.25 EUR/kWh", "charge:conditional": "0.15 EUR/kWh @ (22:00-06:00)"}, "osm_charge_conditional"),
            ("access_conditional", 0.0, {"fee": "no", "access:conditional": "private @ (22:00-06:00)"}, "osm_access_conditional"),
            ("compound_charge", 0.25, {"fee": "yes", "charge": "0.25 EUR/kWh; 0.05 EUR/min after 2h"}, "osm_charge_conditional"),
            ("conditional_charge_at", 0.25, {"fee": "yes", "charge": "0.25 EUR/kWh @ (Mo-Fr 00:00-06:00)"}, "osm_charge_conditional"),
            ("range_charge", 0.25, {"fee": "yes", "charge": "0.25-0.45 EUR/kWh"}, "osm_charge_conditional"),
            ("non_kwh_hour_charge", 2.0, {"fee": "yes", "charge": "2.00 EUR/hour"}, "non_kwh_unit"),
            ("non_kwh_kwp_charge", 0.19, {"fee": "yes", "charge": "0,19 €/kWp"}, "non_kwh_unit"),
            ("fee_interval", 0.25, {"fee": "interval", "charge": "0.25 EUR/kWh"}, "osm_fee_conditional"),
            ("fee_yes_with_zero", 0.0, {"fee": "yes"}, "osm_fee_contradiction"),
        ]
        for label, price, tags, expected_reason in cases:
            with self.subTest(case=label):
                resolved = make_osm_row(price_min=price, tags=tags)["resolved_tariff"]
                self.assertFalse(resolved["reference_eligible"], resolved)
                self.assertIn(expected_reason, resolved["exclusion_reasons"])

    def test_osm_conditional_tag_survives_merge_under_price_unknown_official_primary(self) -> None:
        official_rows = []
        ing.add_record(
            official_rows, source="DGT National Access Point charging registry", source_url=DGT_URL,
            name="Parking Central Norte", address="Calle Valois 1", city="Puerto de la Cruz",
            lat=LAT, lon=LON, price_min=None, reliability="official-charger-location-price-unknown",
            raw={"corroboration_only": True},
        )
        osm = make_osm_row(price_min=0.0, tags={"fee": "no", "fee:conditional": "yes @ (Mo-Fr 08:00-20:00)"})
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                row = build_two_stage([osm, official_rows[0]] if reverse else [official_rows[0], osm])[0]
                self.assertEqual(row["source"], "DGT National Access Point charging registry")
                self.assertEqual(row["charge_claim"]["source"], "OpenStreetMap public tags")
                self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                self.assertIn("osm_fee_conditional", row["resolved_tariff"]["exclusion_reasons"])


class ValenciaAndCommittedDatasetTests(unittest.TestCase):
    def test_committed_free_intelligence_excludes_all_12_valencia_rows_with_zero_false_positives(self) -> None:
        records = json.loads((ROOT / "data" / "free_intelligence.json").read_text(encoding="utf-8"))["records"]
        valencia = [r for r in records if r.get("source") == "València OpenData"]
        self.assertEqual(len(valencia), 12)
        for row in valencia:
            resolved = te.resolve_station_tariff(row)
            self.assertFalse(resolved["reference_eligible"], row["id"])
            self.assertIn("non_kwh_unit:kwp", resolved["exclusion_reasons"])

        osm_public = [r for r in records if r.get("source") == "OpenStreetMap public tags"]
        self.assertEqual(len(osm_public), 94)
        self.assertEqual([(r["id"], te.resolve_station_tariff(r)["exclusion_reasons"]) for r in osm_public if not te.resolve_station_tariff(r)["reference_eligible"]], [])

        endolla = [r for r in records if r.get("source") == "Barcelona Endolla open data"]
        self.assertEqual(len(endolla), 2)
        for row in endolla:
            self.assertFalse(te.resolve_station_tariff(row)["reference_eligible"])
            self.assertIn("pricing_time_window", te.resolve_station_tariff(row)["exclusion_reasons"])

        unpriced = [r for r in records if r.get("price_min") is None]
        self.assertEqual(len(unpriced), 54)
        for row in unpriced:
            self.assertIn("no_published_tariff", te.resolve_station_tariff(row)["exclusion_reasons"])

    def test_valencia_structured_rules_and_clean_kwh_recovery(self) -> None:
        def valencia_rec(precio, potenc, obs, *, status="OPEN", price_min=0.19):
            rows = []
            ing.add_record(
                rows, source="València OpenData", source_url="https://geoportal.valencia.es/example",
                name="Municipal charger — Test", city="València", lat=39.47, lon=-0.37, price_min=price_min,
                status=status, reliability="official-cheap", raw={"items": [{"precio__iv": precio, "potenc_ia": potenc, "observacio": obs}]},
            )
            return rows[0]

        for label, rec, reason in [
            ("kwp_unit", valencia_rec("0,19 €/kWp", "7,5 kW", ""), "non_kwh_unit:kwp"),
            ("solar_potencia", valencia_rec("0,07 €/kWh", "Según produccion\nFV", ""), "valencia_solar_dependent"),
            ("solar_obs", valencia_rec("0,07 €/kWh", "7,5 kW", "Carga depende de la disponibilidad del sol"), "valencia_solar_dependent"),
            ("night_slow", valencia_rec("0,19 €/kWh", "7,5 kW", "Carga lenta nocturna"), "valencia_conditional_tariff"),
            ("no_disponible", valencia_rec("0,19 €/kWh", "7,5 kW", "No disponible"), "valencia_unavailable"),
            ("status_verify", valencia_rec("0,19 €/kWh", "7,5 kW", "", status="VERIFY"), "valencia_status_verify"),
        ]:
            with self.subTest(case=label):
                self.assertFalse(rec["resolved_tariff"]["reference_eligible"])
                self.assertIn(reason, rec["resolved_tariff"]["exclusion_reasons"])

        clean = valencia_rec("0,25 €/kWh", "22 kW", "", status="OPEN", price_min=0.25)
        self.assertTrue(clean["resolved_tariff"]["reference_eligible"])
        self.assertEqual(clean["resolved_tariff"]["price_min"], 0.25)


class MalformedInputFailureAndRecoveryTests(unittest.TestCase):
    def test_malformed_record_and_price_inputs_fail_closed_and_recover(self) -> None:
        for bad_record in (None, "not a dict", [], 42, 3.14):
            resolved = te.resolve_station_tariff(bad_record)
            self.assertFalse(resolved["reference_eligible"])
            self.assertIn("malformed_record", resolved["exclusion_reasons"])

        for bad_price in (-0.01, -5, float("nan"), float("inf"), float("-inf"), True, False, "abc", {"p": 0.2}, [0.2]):
            with self.subTest(bad_price=repr(bad_price)):
                rec = {"source": "OpenStreetMap public tags", "source_url": OSM_URL, "price_min": bad_price,
                       "charge_claim": {"source": "OpenStreetMap public tags", "url": OSM_URL, "price_min": bad_price}, "raw": {"fee": "yes"}}
                resolved = te.resolve_station_tariff(rec)
                self.assertFalse(resolved["reference_eligible"])
                self.assertIsNone(resolved["price_min"])
                self.assertIn("invalid_price", resolved["exclusion_reasons"])

        broken = {"source": "OpenStreetMap public tags", "price_min": 0.30, "charge_claim": "broken", "charge_price_claims": "broken",
                  "connectors": "broken", "raw": "broken", "pricing": "broken", "tariff_details": "broken", "site_access_restrictions": "broken"}
        self.assertFalse(te.resolve_station_tariff(broken)["reference_eligible"])

        recovered = {"source": "OpenStreetMap public tags", "source_url": OSM_URL, "price_min": 0.30,
                     "charge_claim": {"source": "OpenStreetMap public tags", "url": OSM_URL, "price_min": 0.30},
                     "raw": {"fee": "yes", "charge": "0.30 EUR/kWh"}}
        resolved_ok = te.resolve_station_tariff(recovered)
        self.assertTrue(resolved_ok["reference_eligible"])
        self.assertEqual((resolved_ok["price_min"], resolved_ok["exclusion_reasons"]), (0.30, []))

    def test_explicit_non_kwh_units_and_bad_ocpi_prices_fail_closed(self) -> None:
        for label, rec in [
            ("pricing_unit_min", {"source": "Test", "price_min": 0.05, "pricing": [{"price": 0.05, "unit": "min"}]}),
            ("pricing_unit_kwp", {"source": "Test", "price_min": 0.19, "pricing": [{"price": 0.19, "unit": "kWp"}]}),
            ("native_unit_hour", {"source": "Test", "price_min": 2.0, "price_native_unit": "hour"}),
            ("ocm_hourly", make_ocm_row(price_min=2.0, raw_extra={"UsageCost": "2 EUR/hour"})),
            ("ocm_kwp", make_ocm_row(price_min=0.19, raw_extra={"UsageCost": "0.19 €/kWp"})),
        ]:
            with self.subTest(case=label):
                resolved = te.resolve_station_tariff(rec)
                self.assertFalse(resolved["reference_eligible"])
                self.assertIn("non_kwh_unit", resolved["exclusion_reasons"])

        for bad in (-0.25, float("nan"), float("inf"), True, "not-a-number"):
            with self.subTest(bad=repr(bad)):
                row = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": bad}]}])
                self.assertIsNone(row["price_min"])
                self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                self.assertIn("invalid_price", row["resolved_tariff"]["exclusion_reasons"])


class WinningSourceProvenanceTests(unittest.TestCase):
    def test_winning_038_never_resurrects_discarded_025_connector_energy_price(self) -> None:
        reve = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.25}]}])
        canarias_rows = []
        ing.add_record(
            canarias_rows, source=enrichment.SOURCE, source_url=CANARIAS_URL, name="Parking Central Norte",
            address="Calle Valois 1", city="Puerto de la Cruz", lat=LAT, lon=LON, price_min=0.38,
            free_condition="Canarias publishes €0.38/kWh", reliability="directory-page", connector_labels=[], connectors=[],
        )
        for lat_offset in (0.0, LAT_14M - LAT):
            for reverse in (False, True):
                with self.subTest(lat_offset=lat_offset, reverse=reverse):
                    c = copy.deepcopy(canarias_rows[0])
                    c["lat"] = LAT + lat_offset
                    row = build_two_stage([c, copy.deepcopy(reve)] if reverse else [copy.deepcopy(reve), c])[0]
                    self.assertEqual(row["connectors"][0]["raw"]["energy_prices"], [0.25])
                    self.assertEqual((row["charge_claim"]["source"], row["price_min"]), (enrichment.SOURCE, 0.38))
                    resolved = row["resolved_tariff"]
                    self.assertEqual((resolved["source"], resolved["source_url"], resolved["price_min"]), (enrichment.SOURCE, CANARIAS_URL, 0.38))
                    self.assertTrue(resolved["reference_eligible"])
                    self.assertTrue(resolved["eligibility_by_source"][enrichment.SOURCE]["winning"])
                    self.assertFalse(resolved["eligibility_by_source"][ing.MAPAREVE_PUBLIC_SOURCE]["winning"])
                    self.assertEqual(resolved["eligibility_by_source"][ing.MAPAREVE_PUBLIC_SOURCE]["price_min"], 0.25)

    def test_conditional_winning_038_never_falls_back_to_discarded_unconditional_025(self) -> None:
        reve = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.38}], "restrictions": {"start_time": "22:00", "end_time": "06:00"}}])
        canarias_rows = []
        ing.add_record(
            canarias_rows, source=enrichment.SOURCE, source_url=CANARIAS_URL, name="Parking Central Norte",
            address="Calle Valois 1", city="Puerto de la Cruz", lat=LAT, lon=LON, price_min=0.25,
            free_condition="Canarias publishes €0.25/kWh", reliability="directory-page",
        )
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                row = build_two_stage([canarias_rows[0], reve] if reverse else [reve, canarias_rows[0]])[0]
                self.assertEqual((row["charge_claim"]["source"], row["price_min"]), (ing.MAPAREVE_PUBLIC_SOURCE, 0.38))
                self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                self.assertIn("ocpi_tariff_restrictions", row["resolved_tariff"]["exclusion_reasons"])

    def test_canarias_enrichment_recomputes_resolved_tariff_on_update_and_hourly_conflict(self) -> None:
        url = "https://canariasterecarga.com/es/p53018/"
        detail = parse_canarias_detail((CANARIAS_FIXTURES / "p53018.html").read_text(), url)
        rows = []
        ing.add_record(
            rows, source=enrichment.SOURCE, source_url=url, name=detail["station_name"], address=detail["address"],
            lat=28.05, lon=-16.71, price_min=0.0, connector_labels=[], reliability="directory-page",
            raw={"source_map_id": "4", "source_record_id": "1"},
            source_artifact=ing.FetchArtifact(b"", url, "map.json", "2026-10-18T00:00:00Z", 0, True, False, False),
        )
        old, fresh = copy.deepcopy(rows[0]), copy.deepcopy(rows[0])
        self.assertTrue(old["resolved_tariff"]["reference_eligible"])
        enrichment.apply_detail(fresh, detail, ing.FetchArtifact(b"", url, "detail.html", "2026-10-19T00:00:00Z", 0, False, False, False), ing)
        self.assertFalse(fresh["resolved_tariff"]["reference_eligible"])
        self.assertIsNone(fresh["resolved_tariff"]["price_min"])

        old["charge_claim"] = {"source": "Official", "url": "https://official.example/1", "price_min": 0.0}
        old["sources"].append({"name": "Official", "url": "https://official.example/1"})
        old["resolved_tariff"] = te.resolve_station_tariff(old)
        overlaid = enrichment.overlay_payload({"records": [old]}, [fresh], ing)[0]["records"][0]
        self.assertIsNone(overlaid["price_min"])
        self.assertFalse(overlaid["resolved_tariff"]["reference_eligible"])
        self.assertIsNone(overlaid["resolved_tariff"]["price_min"])


class MonotonicSiteAccessRestrictionsTests(unittest.TestCase):
    def assert_monotonic_restriction_invariant(self, restricted_row, public_row, expected_code):
        for label, offset in (("exact_coord", 0.0), ("proximity_14m", LAT_14M - LAT)):
            results = []
            for reverse in (False, True):
                with self.subTest(merge=label, reverse=reverse):
                    r, p = copy.deepcopy(restricted_row), copy.deepcopy(public_row)
                    p["lat"] = LAT + offset
                    row = build_two_stage([p, r] if reverse else [r, p])[0]
                    results.append(row)
                    self.assertEqual((row["charge_claim"]["source"], row["price_min"]), (ing.MAPAREVE_PUBLIC_SOURCE, 0.39))
                    self.assertTrue(row["resolved_tariff"]["site_access_restricted"])
                    self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                    self.assertIn("site_access_restricted", row["resolved_tariff"]["exclusion_reasons"])
                    self.assertIn(expected_code, row["resolved_tariff"]["exclusion_reasons"])
                    reve_entry = row["resolved_tariff"]["eligibility_by_source"][ing.MAPAREVE_PUBLIC_SOURCE]
                    self.assertTrue(reve_entry["winning"] and reve_entry["source_eligible"])
                    self.assertFalse(reve_entry["reference_eligible"])
                    self.assertIn(expected_code, reve_entry["reasons"])

                    rt = json.loads(json.dumps(row))
                    self.assertEqual(rt["site_access_restrictions"], row["site_access_restrictions"])
                    self.assertEqual(te.resolve_station_tariff(rt), row["resolved_tariff"])
                    re1 = ing.dedupe([copy.deepcopy(rt)])[0]
                    re2 = ing.dedupe([copy.deepcopy(re1)])[0]
                    self.assertEqual(re1["site_access_restrictions"], row["site_access_restrictions"])
                    self.assertEqual(re2["site_access_restrictions"], row["site_access_restrictions"])
                    self.assertEqual(re1["resolved_tariff"], row["resolved_tariff"])
                    self.assertEqual(re2["resolved_tariff"], row["resolved_tariff"])
            self.assertEqual(results[0]["site_access_restrictions"], results[1]["site_access_restrictions"])
            self.assertEqual(results[0]["resolved_tariff"], results[1]["resolved_tariff"])

    def test_osm_access_private_customers_and_motorcar_private_merge_monotonically(self) -> None:
        reve = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.39}]}])
        self.assert_monotonic_restriction_invariant(make_osm_row(price_min=None, tags={"access": "private"}), reve, "osm_access:private")
        self.assert_monotonic_restriction_invariant(make_osm_row(price_min=None, tags={"access": "customers"}), reve, "osm_access:customers")
        self.assert_monotonic_restriction_invariant(
            make_osm_row(price_min=0.16, tags={"fee": "yes", "charge": "0.16 EUR/kWh", "access": "yes", "motorcar": "private"}),
            reve, "osm_motorcar:private",
        )

    def test_osm_semicolon_multivalues_and_all_restricted_enums(self) -> None:
        multi = make_osm_row(price_min=0.0, tags={"fee": "no", "access": "private;customers", "motor_vehicle": "yes;employees"})
        self.assertEqual({r["code"] for r in multi["site_access_restrictions"]}, {"osm_access:private", "osm_access:customers", "osm_motor_vehicle:employees"})
        for field in ("access", "motorcar", "vehicle", "motor_vehicle"):
            for val in ("private", "customers", "permit", "no", "delivery", "employees", "forestry", "agricultural", "residents", "destination"):
                with self.subTest(field=field, val=val):
                    resolved = make_osm_row(price_min=0.0, tags={"fee": "no", field: val})["resolved_tariff"]
                    self.assertTrue(resolved["site_access_restricted"])
                    self.assertFalse(resolved["reference_eligible"])
                    self.assertIn(f"osm_{field}:{val}", resolved["exclusion_reasons"])

    def test_ocm_restricted_usage_types_and_non_operational_statuses_merge_monotonically(self) -> None:
        reve = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.39}]}])
        for usage in ("Privately Owned", "Privately Owned - Notice Required", "Private - For Staff, Visitors or Customers", "Restricted", "Private"):
            with self.subTest(usage=usage):
                ocm = make_ocm_row(price_min=None, raw_extra={"UsageType": usage})
                fwd = build_two_stage([copy.deepcopy(ocm), copy.deepcopy(reve)])[0]
                rev = build_two_stage([copy.deepcopy(reve), copy.deepcopy(ocm)])[0]
                self.assertEqual(fwd["site_access_restrictions"], rev["site_access_restrictions"])
                self.assertTrue(fwd["resolved_tariff"]["site_access_restricted"])
                self.assertFalse(fwd["resolved_tariff"]["reference_eligible"])

        for status_extra in (
            {"StatusTypeTitle": "Not Operational", "StatusTypeID": 100},
            {"StatusTypeTitle": "Planned For Future Date", "StatusTypeID": 150},
            {"StatusTypeTitle": "Removed (Decommissioned)", "StatusTypeID": 200},
            {"StatusType": {"Title": "Out of Service", "IsOperational": False}},
        ):
            with self.subTest(status=status_extra):
                ocm = make_ocm_row(price_min=None, raw_extra=status_extra)
                merged = build_two_stage([copy.deepcopy(reve), copy.deepcopy(ocm)])[0]
                self.assertTrue(merged["resolved_tariff"]["site_access_restricted"])
                self.assertFalse(merged["resolved_tariff"]["reference_eligible"])

        public_ocm = make_ocm_row(price_min=0.30, raw_extra={"UsageType": "Public", "StatusTypeTitle": "Operational", "StatusTypeID": 50})
        self.assertFalse(public_ocm["resolved_tariff"]["site_access_restricted"])
        self.assertTrue(public_ocm["resolved_tariff"]["reference_eligible"])

    def test_ocpi_parking_restrictions_and_no_prose_or_floor_heuristics(self) -> None:
        ev_only = make_mapareve_row(location_parking_restrictions=["EV_ONLY", "PLUGGED"])
        self.assertFalse(ev_only["resolved_tariff"]["site_access_restricted"])
        self.assertTrue(ev_only["resolved_tariff"]["reference_eligible"])
        for restricted_enum in ("CUSTOMERS", "DISABLED", "MOTORCYCLES", "PRIVATE", "EMPLOYEES", "RESIDENTS"):
            with self.subTest(enum=restricted_enum):
                row = make_mapareve_row(evse_parking_restrictions=[restricted_enum])
                self.assertTrue(row["resolved_tariff"]["site_access_restricted"])
                self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                self.assertIn(f"ocpi_parking:{restricted_enum.lower()}", row["resolved_tariff"]["exclusion_reasons"])

        prose_only = make_osm_row(price_min=0.0, tags={
            "fee": "no", "access": "yes", "level": "-2",
            "note": "Planta -1 solo clientes privados staff residents only",
            "description": "Underground floor -2 private members", "comment": "customers only",
        })
        self.assertNotIn("site_access_restrictions", prose_only)
        self.assertFalse(prose_only["resolved_tariff"]["site_access_restricted"])
        self.assertTrue(prose_only["resolved_tariff"]["reference_eligible"])

    def test_end_to_end_real_parsers_extract_structured_restrictions_and_eligibility(self) -> None:
        osm_payload = json.dumps({"elements": [
            {"type": "node", "id": 910001, "lat": LAT, "lon": LON,
             "tags": {"amenity": "charging_station", "name": "Parking Central Norte", "fee": "yes", "charge": "0.16 EUR/kWh", "motorcar": "private", "socket:type2": "2"}},
            {"type": "node", "id": 910002, "lat": LAT + 0.05, "lon": LON,
             "tags": {"amenity": "charging_station", "name": "Conditional Night Charger", "fee": "no", "fee:conditional": "yes @ (08:00-20:00)", "socket:type2": "2"}},
        ]}).encode("utf-8")
        osm_rows = []
        with mock.patch.object(ing, "cached_overpass", return_value=osm_payload), mock.patch.object(ing, "OVERPASS_TILE_PAUSE_SECONDS", 0):
            ing.source_osm(osm_rows)
        by_osm = {r["raw"]["osm_id"]: r for r in osm_rows}
        self.assertIn("osm_motorcar:private", by_osm[910001]["resolved_tariff"]["exclusion_reasons"])
        self.assertIn("osm_fee_conditional", by_osm[910002]["resolved_tariff"]["exclusion_reasons"])

        tmpdir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmpdir, ignore_errors=True))
        poi = {
            "ID": 777111, "UUID": "TEST-UUID", "UsageCost": "0.30 €/kWh",
            "AddressInfo": {"Title": "Private OCM Site", "AddressLine1": "Calle Valois 1", "Town": "Puerto de la Cruz", "Latitude": LAT, "Longitude": LON, "Country": {"ISOCode": "ES"}},
            "Connections": [{"ID": 1, "ConnectionType": {"Title": "Type 2 (Socket Only)"}, "PowerKW": 22, "Quantity": 2, "StatusType": {"Title": "Operational", "IsOperational": True}}],
            "NumberOfPoints": 2, "UsageTypeID": 3, "UsageType": {"ID": 3, "Title": "Privately Owned - Notice Required"},
            "StatusTypeID": 100, "StatusType": {"ID": 100, "Title": "Not Operational", "IsOperational": False},
        }
        with gzip.open(tmpdir / "ocm_poi.json.gz", "wt", encoding="utf-8") as fh:
            fh.write(json.dumps(poi) + "\n")
        ocm_rows = []
        with mock.patch.object(ing, "CACHE", tmpdir):
            ing.source_openchargemap(ocm_rows)
        self.assertIn("ocm_usage:privately_owned_notice_required", ocm_rows[0]["resolved_tariff"]["exclusion_reasons"])
        self.assertIn("ocm_status:not_operational", ocm_rows[0]["resolved_tariff"]["exclusion_reasons"])

        valencia_payload = json.dumps({"features": [
            {"attributes": {"emplazamie": "AV. BLASCO IBAÑEZ 26", "precio__iv": "0,19 €/kWp", "potenc_ia": "7,5 kW dia", "observacio": "Carga lenta nocturna"}, "geometry": {"x": -0.36248, "y": 39.47786}},
            {"attributes": {"emplazamie": "Mercado Castilla", "precio__iv": "0,07€/kWp", "potenc_ia": "Según produccion\nFV", "observacio": "Carga depende de la disponibilidad del sol"}, "geometry": {"x": -0.40366, "y": 39.46599}},
        ]}).encode("utf-8")
        valencia_rows = []
        with mock.patch.object(ing, "cached_fetch", return_value=valencia_payload):
            ing.source_valencia_municipal(valencia_rows)
        for vrow in valencia_rows:
            self.assertFalse(vrow["resolved_tariff"]["reference_eligible"])
            self.assertIn("non_kwh_unit:kwp", vrow["resolved_tariff"]["exclusion_reasons"])


class BreakerFixRound1RegressionTests(unittest.TestCase):
    """Fail-before / pass-after regressions covering all 6 P1 blocker classes."""

    def test_p1_1_preserves_full_float_precision_for_thresholds_and_conflicts(self) -> None:
        # €0.25001 must stay confirmed_paid (> 0.25) and trigger conflict (> 0.02) over OSM €0.23.
        reve = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.25001}]}])
        self.assertEqual(reve["price_min"], 0.25001)
        self.assertEqual(reve["price_claim_type"], "confirmed_paid")
        self.assertFalse(reve["is_cheap"])
        self.assertEqual(reve["resolved_tariff"]["price_min"], 0.25001)

        osm = make_osm_row(price_min=0.23, tags={"fee": "yes", "charge": "0.23 EUR/kWh", "access": "yes"})
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                merged = ing.dedupe([copy.deepcopy(osm), copy.deepcopy(reve)] if reverse else [copy.deepcopy(reve), copy.deepcopy(osm)])
                self.assertEqual(len(merged), 1)
                row = merged[0]
                self.assertEqual(row["price_min"], 0.25001)
                self.assertEqual(row["price_claim_type"], "confirmed_paid")
                self.assertFalse(row["is_cheap"])
                self.assertIn("claim_conflict", row)
                self.assertEqual(row["resolved_tariff"]["price_min"], 0.25001)

        # €0.00001 must stay confirmed_cheap (never rounded down to confirmed_free 0.0).
        tiny = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.00001}]}])
        self.assertEqual(tiny["price_min"], 0.00001)
        self.assertFalse(tiny["is_free"])
        self.assertEqual(tiny["price_claim_type"], "confirmed_cheap")
        self.assertEqual(tiny["resolved_tariff"]["price_min"], 0.00001)

    def test_p1_2a_restricted_evse_never_supplies_eligible_public_reference_price(self) -> None:
        def two_evse_row(evse_list):
            row = {
                "id": "mixed-evse", "name": "Mixed Site", "address": "Calle Valois 1", "postal_code": "38400",
                "coordinates": {"latitude": str(LAT), "longitude": str(LON)}, "status": "AVAILABLE",
                "total_evse": len(evse_list), "owner": {"name": "Public Operator SA"}, "evses": evse_list,
            }
            return ing.parse_mapareve_public_pages([{"data": [row], "pagination": {"page": 1, "per_page": 20, "next": None}}])[0]

        def make_evse(eid, price, restrs):
            return {
                "evse_id": eid, "status": "AVAILABLE", "status_updated_at": "2026-10-15T10:00:00Z",
                "parking_restrictions": list(restrs),
                "connectors": [{"id": f"c-{eid}", "standard": "IEC_62196_T2", "format": "SOCKET", "max_electric_power": 22000,
                                "tariffs": [{"tariff": {"id": f"t-{eid}", "currency": "EUR", "elements": [{"price_components": [{"type": "ENERGY", "price": price}]}]}}]}],
            }

        for restricted_enum in ("MOTORCYCLES", "DISABLED"):
            ev_restricted = make_evse("E1", 0.08, [restricted_enum])
            ev_public = make_evse("E2", 0.64, ["EV_ONLY"])
            for order in ([ev_restricted, ev_public], [ev_public, ev_restricted]):
                with self.subTest(restricted_enum=restricted_enum, first=order[0]["evse_id"]):
                    parsed = two_evse_row(order)
                    self.assertEqual(parsed["price_min"], 0.08)
                    resolved = parsed["resolved_tariff"]
                    self.assertFalse(resolved["reference_eligible"], resolved)
                    self.assertIn(f"ocpi_parking:{restricted_enum.lower()}", resolved["exclusion_reasons"])

        # When the EV_ONLY bay itself supplies the minimum price (0.35 < 0.64), it remains eligible.
        ev_moto_dear = make_evse("E1", 0.64, ["MOTORCYCLES"])
        ev_car_cheap = make_evse("E2", 0.35, ["EV_ONLY"])
        for order in ([ev_moto_dear, ev_car_cheap], [ev_car_cheap, ev_moto_dear]):
            parsed = two_evse_row(order)
            self.assertEqual(parsed["price_min"], 0.35)
            self.assertTrue(parsed["resolved_tariff"]["reference_eligible"])

    def test_p1_2b_nested_only_ocm_usage_and_status_ids_survive_and_exclude_on_merge(self) -> None:
        reve = make_mapareve_row(elements=[{"price_components": [{"type": "ENERGY", "price": 0.39}]}])
        for label, poi_patch, expected_code in [
            ("nested_usage_id_3", {"UsageType": {"ID": 3}, "StatusType": {"ID": 50, "Title": "Operational", "IsOperational": True}}, "ocm_usage:usagetypeid_3"),
            ("nested_status_id_100", {"UsageType": {"ID": 1, "Title": "Public"}, "StatusType": {"ID": 100}}, "ocm_status:statustypeid_100"),
        ]:
            with self.subTest(case=label):
                tmpdir = Path(tempfile.mkdtemp())
                self.addCleanup(lambda d=tmpdir: shutil.rmtree(d, ignore_errors=True))
                poi = {
                    "ID": 888111, "UUID": "NESTED-UUID", "UsageCost": "0.30 €/kWh",
                    "AddressInfo": {"Title": "Parking Central Norte", "AddressLine1": "Calle Valois 1", "Town": "Puerto de la Cruz",
                                    "Latitude": LAT, "Longitude": LON, "Country": {"ISOCode": "ES"}},
                    "Connections": [{"ID": 1, "ConnectionType": {"Title": "Type 2 (Socket Only)"}, "PowerKW": 22, "Quantity": 2,
                                     "StatusType": {"Title": "Operational", "IsOperational": True}}],
                    "NumberOfPoints": 2,
                    **poi_patch,
                }
                with gzip.open(tmpdir / "ocm_poi.json.gz", "wt", encoding="utf-8") as fh:
                    fh.write(json.dumps(poi) + "\n")
                ocm_rows = []
                with mock.patch.object(ing, "CACHE", tmpdir):
                    ing.source_openchargemap(ocm_rows)
                self.assertEqual(len(ocm_rows), 1)
                for reverse in (False, True):
                    pair = [copy.deepcopy(reve), copy.deepcopy(ocm_rows[0])] if reverse else [copy.deepcopy(ocm_rows[0]), copy.deepcopy(reve)]
                    merged = build_two_stage(pair)[0]
                    self.assertTrue(merged["resolved_tariff"]["site_access_restricted"])
                    self.assertFalse(merged["resolved_tariff"]["reference_eligible"])
                    self.assertIn(expected_code, merged["resolved_tariff"]["exclusion_reasons"])

    def test_p1_3_contradictory_osm_note_only_osm_and_bad_ocm_usage_cost_fail_closed(self) -> None:
        # Repro A & B via real source_osm parser + DGT-primary merge.
        osm_payload = json.dumps({"elements": [
            {"type": "node", "id": 920001, "lat": LAT, "lon": LON,
             "tags": {"amenity": "charging_station", "name": "Parking Central Norte", "fee": "no", "charge": "0.45 EUR/kWh", "socket:type2": "2"}},
            {"type": "node", "id": 920002, "lat": LAT + 0.05, "lon": LON,
             "tags": {"amenity": "charging_station", "name": "Staff Note Site", "fee": "yes", "note": "0.02 EUR/kWh for staff only", "socket:type2": "2"}},
        ]}).encode("utf-8")
        osm_rows = []
        with mock.patch.object(ing, "cached_overpass", return_value=osm_payload), mock.patch.object(ing, "OVERPASS_TILE_PAUSE_SECONDS", 0):
            ing.source_osm(osm_rows)
        by_id = {r["raw"]["osm_id"]: r for r in osm_rows}
        self.assertFalse(by_id[920001]["resolved_tariff"]["reference_eligible"])
        self.assertIn("osm_fee_charge_contradiction", by_id[920001]["resolved_tariff"]["exclusion_reasons"])
        self.assertFalse(by_id[920002]["resolved_tariff"]["reference_eligible"])
        self.assertIn("osm_unstructured_price", by_id[920002]["resolved_tariff"]["exclusion_reasons"])

        for osm_id, expected_reason in ((920001, "osm_fee_charge_contradiction"), (920002, "osm_unstructured_price")):
            osm_rec = by_id[osm_id]
            dgt_rows = []
            ing.add_record(
                dgt_rows, source="DGT National Access Point charging registry", source_url=DGT_URL,
                name=osm_rec["name"], address="Calle Valois 1", city="Puerto de la Cruz",
                lat=osm_rec["lat"], lon=osm_rec["lon"], price_min=None,
                reliability="official-charger-location-price-unknown", raw={"corroboration_only": True},
            )
            for reverse in (False, True):
                merged = build_two_stage([copy.deepcopy(osm_rec), copy.deepcopy(dgt_rows[0])] if reverse else [copy.deepcopy(dgt_rows[0]), copy.deepcopy(osm_rec)])[0]
                self.assertFalse(merged["resolved_tariff"]["reference_eligible"])
                self.assertIn(expected_reason, merged["resolved_tariff"]["exclusion_reasons"])

        # Repro C via real source_openchargemap parser: "3,7kw" and Unicode minus "−0.45 €/kWh".
        tmpdir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmpdir, ignore_errors=True))
        pois = [
            {"ID": 930001, "UUID": "KW-UUID", "UsageCost": "3,7kw",
             "AddressInfo": {"Title": "Bad kW OCM", "AddressLine1": "Calle 1", "Town": "València", "Latitude": 39.47, "Longitude": -0.37, "Country": {"ISOCode": "ES"}},
             "Connections": [{"ID": 1, "ConnectionType": {"Title": "Type 2 (Socket Only)"}, "PowerKW": 22, "Quantity": 1, "StatusType": {"Title": "Operational", "IsOperational": True}}],
             "NumberOfPoints": 1, "UsageType": {"ID": 1, "Title": "Public"}, "StatusType": {"ID": 50, "Title": "Operational", "IsOperational": True}},
            {"ID": 930002, "UUID": "MINUS-UUID", "UsageCost": "\u22120.45 €/kWh",
             "AddressInfo": {"Title": "Unicode Minus OCM", "AddressLine1": "Calle 2", "Town": "València", "Latitude": 39.48, "Longitude": -0.37, "Country": {"ISOCode": "ES"}},
             "Connections": [{"ID": 2, "ConnectionType": {"Title": "Type 2 (Socket Only)"}, "PowerKW": 22, "Quantity": 1, "StatusType": {"Title": "Operational", "IsOperational": True}}],
             "NumberOfPoints": 1, "UsageType": {"ID": 1, "Title": "Public"}, "StatusType": {"ID": 50, "Title": "Operational", "IsOperational": True}},
        ]
        with gzip.open(tmpdir / "ocm_poi.json.gz", "wt", encoding="utf-8") as fh:
            for p in pois:
                fh.write(json.dumps(p) + "\n")
        ocm_rows = []
        with mock.patch.object(ing, "CACHE", tmpdir):
            ing.source_openchargemap(ocm_rows)
        by_ocm = {r["raw"]["ID"]: r for r in ocm_rows}
        self.assertFalse(by_ocm[930001]["resolved_tariff"]["reference_eligible"])
        self.assertIn("non_kwh_unit:kw", by_ocm[930001]["resolved_tariff"]["exclusion_reasons"])
        self.assertFalse(by_ocm[930002]["resolved_tariff"]["reference_eligible"])
        self.assertIn("invalid_price", by_ocm[930002]["resolved_tariff"]["exclusion_reasons"])

    def test_p1_4_valencia_group_eligibility_is_order_invariant_beyond_three_sockets(self) -> None:
        good_sockets = [
            {"attributes": {"emplazamie": "C/ PRUEBA 10", "precio__iv": "0,30 €/kWh", "potenc_ia": "22 kW", "observacio": ""}, "geometry": {"x": -0.37, "y": 39.47}}
            for _ in range(3)
        ]
        bad_socket = {"attributes": {"emplazamie": "C/ PRUEBA 10", "precio__iv": "0,07 €/kWp", "potenc_ia": "7,5 kW", "observacio": ""}, "geometry": {"x": -0.37, "y": 39.47}}
        results = []
        for features in (good_sockets + [bad_socket], [bad_socket] + good_sockets):
            rows = []
            with mock.patch.object(ing, "cached_fetch", return_value=json.dumps({"features": features}).encode("utf-8")):
                ing.source_valencia_municipal(rows)
            self.assertEqual(len(rows), 1)
            results.append(rows[0]["resolved_tariff"])
            self.assertFalse(rows[0]["resolved_tariff"]["reference_eligible"])
            self.assertIn("non_kwh_unit:kwp", rows[0]["resolved_tariff"]["exclusion_reasons"])
        self.assertEqual(results[0], results[1])

    def test_p1_5_serialized_main_record_and_equal_price_ties_are_order_invariant(self) -> None:
        # Repro A: serialized origin/main deduplicated OSM record (charge_price_claims WITHOUT precomputed eligibility).
        osm_cond = make_osm_row(price_min=0.0, tags={"fee": "no", "fee:conditional": "yes @ (Mo-Fr 8:00-18:00)"})
        legacy_main_deduped = copy.deepcopy(osm_cond)
        legacy_main_deduped.pop("resolved_tariff", None)
        legacy_main_deduped["charge_price_claims"] = [{
            "price_min": 0.0,
            "source": "OpenStreetMap public tags",
            "source_url": OSM_URL,
            "charge_claim": dict(osm_cond["charge_claim"]),
            "free_condition": osm_cond["free_condition"],
        }]
        serialized = json.loads(json.dumps(legacy_main_deduped))
        direct_resolved = te.resolve_station_tariff(serialized)
        self.assertFalse(direct_resolved["reference_eligible"])
        self.assertIn("osm_fee_conditional", direct_resolved["exclusion_reasons"])
        after_dedupe = ing.dedupe([copy.deepcopy(serialized)])[0]
        self.assertFalse(after_dedupe["resolved_tariff"]["reference_eligible"])
        self.assertIn("osm_fee_conditional", after_dedupe["resolved_tariff"]["exclusion_reasons"])

        # Repro B: two equal-price OSM claims with different URLs must never flip eligibility with input order.
        url_clean = "https://www.openstreetmap.org/node/11111"
        url_cond = "https://www.openstreetmap.org/node/22222"
        claim_clean = {
            "price_min": 0.0, "source": "OpenStreetMap public tags", "source_url": url_clean,
            "charge_claim": {"type": "free", "source": "OpenStreetMap public tags", "url": url_clean, "price_min": 0.0, "summary": "fee=no"},
            "eligibility": {"source_eligible": True, "reasons": [], "unit": "kWh", "currency": "EUR", "conditional": False},
        }
        claim_cond = {
            "price_min": 0.0, "source": "OpenStreetMap public tags", "source_url": url_cond,
            "charge_claim": {"type": "free", "source": "OpenStreetMap public tags", "url": url_cond, "price_min": 0.0, "summary": "fee=no"},
            "eligibility": {"source_eligible": False, "reasons": ["osm_fee_conditional"], "unit": "kWh", "currency": "EUR", "conditional": True},
        }
        res_pair = []
        for ordered_claims in ([claim_clean, claim_cond], [claim_cond, claim_clean]):
            rec = {
                "source": "OpenStreetMap public tags", "source_url": url_cond, "price_min": 0.0,
                "charge_claim": dict(claim_cond["charge_claim"]),
                "charge_price_claims": copy.deepcopy(ordered_claims),
                "raw": {"fee": "no", "fee:conditional": "yes @ (Mo-Fr 8:00-18:00)"},
            }
            resolved = te.resolve_station_tariff(rec)
            self.assertFalse(resolved["reference_eligible"])
            self.assertIn("osm_fee_conditional", resolved["exclusion_reasons"])
            res_pair.append(resolved)
        self.assertEqual(res_pair[0], res_pair[1])

        # Dedupe of two equal-price OSM records (clean vs conditional) fails closed in BOTH input orders.
        osm_clean = make_osm_row(price_min=0.0, tags={"fee": "no"})
        osm_clean["source_url"] = osm_clean["charge_claim"]["url"] = url_clean
        osm_clean["sources"][0]["url"] = url_clean
        osm_c2 = make_osm_row(price_min=0.0, tags={"fee": "no", "fee:conditional": "yes @ (08:00-18:00)"})
        osm_c2["source_url"] = osm_c2["charge_claim"]["url"] = url_cond
        osm_c2["sources"][0]["url"] = url_cond
        for pair in ([osm_clean, osm_c2], [osm_c2, osm_clean]):
            merged = ing.dedupe(copy.deepcopy(pair))[0]
            self.assertFalse(merged["resolved_tariff"]["reference_eligible"])
            self.assertIn("osm_fee_conditional", merged["resolved_tariff"]["exclusion_reasons"])

    def test_p1_6_malformed_inputs_never_raise_or_abort_remaining_ingestion(self) -> None:
        # Gzipped OCM JSONL: malformed UsageTypeID=[] followed by a valid POI must process both without aborting.
        tmpdir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmpdir, ignore_errors=True))
        bad_poi = {
            "ID": 940001, "UUID": "BAD-LIST-ID", "UsageCost": "0.30 €/kWh", "UsageTypeID": [], "StatusTypeID": {},
            "AddressInfo": {"Title": "Malformed OCM", "AddressLine1": "Calle 1", "Town": "València", "Latitude": 39.47, "Longitude": -0.37, "Country": {"ISOCode": "ES"}},
            "Connections": [{"ID": 1, "ConnectionType": {"Title": "Type 2 (Socket Only)"}, "PowerKW": 22, "Quantity": 1, "StatusType": {"Title": "Operational", "IsOperational": True}}],
            "NumberOfPoints": 1, "UsageType": {"Title": "Public"}, "StatusType": {"Title": "Operational", "IsOperational": True},
        }
        good_poi = {
            "ID": 940002, "UUID": "GOOD-POI", "UsageCost": "0.30 €/kWh",
            "AddressInfo": {"Title": "Valid OCM", "AddressLine1": "Calle 2", "Town": "València", "Latitude": 39.48, "Longitude": -0.37, "Country": {"ISOCode": "ES"}},
            "Connections": [{"ID": 2, "ConnectionType": {"Title": "Type 2 (Socket Only)"}, "PowerKW": 22, "Quantity": 1, "StatusType": {"Title": "Operational", "IsOperational": True}}],
            "NumberOfPoints": 1, "UsageType": {"ID": 1, "Title": "Public"}, "StatusType": {"ID": 50, "Title": "Operational", "IsOperational": True},
        }
        with gzip.open(tmpdir / "ocm_poi.json.gz", "wt", encoding="utf-8") as fh:
            fh.write(json.dumps(bad_poi) + "\n")
            fh.write(json.dumps(good_poi) + "\n")
        ocm_rows = []
        with mock.patch.object(ing, "CACHE", tmpdir):
            ing.source_openchargemap(ocm_rows)
        self.assertEqual([r["raw"]["ID"] for r in ocm_rows], [940001, 940002])
        self.assertTrue(ocm_rows[1]["resolved_tariff"]["reference_eligible"])

        # Direct malformed shapes: components=1, evses=1, tariff_types=True, oversized int 10**400, unhashable tariff_basis.
        for label, bad_rec in [
            ("components_int", {"source": "Canarias te recarga public map", "price_min": 0.30, "tariff_details": {"components": 1}}),
            ("evses_int", {"source": ing.MAPAREVE_PUBLIC_SOURCE, "price_min": 0.30, "raw": {"evses": 1}}),
            ("tariff_types_bool", {"source": ing.MAPAREVE_PUBLIC_SOURCE, "price_min": 0.30, "raw": {"ocpi_tariff_summary": {"tariff_types": True}}}),
            ("oversized_int_price", {"source": "Test", "price_min": 10**400}),
            ("unhashable_tariff_basis", {"source": "Canarias te recarga public map", "price_min": 0.30, "raw": {"tariff_basis": ["bad"]}}),
            ("unhashable_usage_id", {"source": "OpenChargeMap public snapshot", "price_min": 0.30, "raw": {"UsageTypeID": [], "StatusTypeID": {}}}),
        ]:
            with self.subTest(case=label):
                resolved = te.resolve_station_tariff(bad_rec)
                self.assertIsInstance(resolved, dict)
                self.assertFalse(resolved["reference_eligible"])


if __name__ == "__main__":
    unittest.main()
