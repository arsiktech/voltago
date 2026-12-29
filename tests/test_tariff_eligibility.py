#!/usr/bin/env python3
"""Focused tests proving all five algebraic invariants of tariff_eligibility."""
from __future__ import annotations

import ast
import copy
import gzip
import io
import itertools
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import ingest_sources as ing  # noqa: E402
import canarias_enrichment as enrichment  # noqa: E402
from canarias_details import parse_canarias_detail  # noqa: E402
import tariff_eligibility as te  # noqa: E402

LAT, LON = 28.41543, -16.54291
OFFSET_14M_LAT = 0.000126  # ~14.0 m at Tenerife latitude
FIXTURES = Path(__file__).parent / "fixtures" / "canarias_details"


def _reve_location(
    loc_id: str,
    name: str,
    lat: float,
    lon: float,
    evses: list,
    **extra,
) -> dict:
    row = {
        "id": loc_id,
        "name": name,
        "address": "Calle Valois 1",
        "postal_code": "38400",
        "coordinates": {"latitude": str(lat), "longitude": str(lon)},
        "status": "AVAILABLE",
        "total_evse": len(evses) if isinstance(evses, list) else 1,
        "owner": {"name": "Operator SA"},
        "evses": evses,
    }
    row.update(extra)
    return row


def _reve_evse(
    evse_id: str,
    price_components: list,
    *,
    currency: str = "EUR",
    element_restrictions: dict | None = None,
    tariff_restrictions: dict | None = None,
    tariff_type: str | None = None,
    parking_restrictions: list | str | None = None,
) -> dict:
    element: dict = {"price_components": price_components}
    if element_restrictions is not None:
        element["restrictions"] = element_restrictions
    tariff: dict = {"id": f"t-{evse_id}", "currency": currency, "elements": [element]}
    if tariff_restrictions is not None:
        tariff["restrictions"] = tariff_restrictions
    if tariff_type is not None:
        tariff["type"] = tariff_type
    evse: dict = {
        "evse_id": evse_id,
        "status": "AVAILABLE",
        "status_updated_at": "2026-09-16T13:48:10.288Z",
        "connectors": [
            {
                "id": f"c-{evse_id}",
                "standard": "IEC_62196_T2",
                "format": "SOCKET",
                "max_electric_power": 22000,
                "tariffs": [{"tariff": tariff}],
            }
        ],
    }
    if parking_restrictions is not None:
        evse["parking_restrictions"] = parking_restrictions
    return evse


def _parse_reve(rows: list) -> list:
    return ing.parse_mapareve_public_pages([{"data": rows, "pagination": {"next": None}}])


def _osm_record(
    osm_id: int,
    *,
    osm_type: str = "node",
    lat: float = LAT,
    lon: float = LON,
    name: str = "C.C. Mencey Bencomo",
    tags: dict | None = None,
) -> dict:
    node_tags = {"amenity": "charging_station", "motorcar": "yes", "socket:type2": "2", "name": name}
    if tags:
        node_tags.update(tags)
    elem: dict = {"type": osm_type, "id": osm_id, "tags": node_tags}
    if osm_type == "node":
        elem["lat"] = lat
        elem["lon"] = lon
    else:
        elem["center"] = {"lat": lat, "lon": lon}
    body = json.dumps({"version": 0.6, "elements": [elem]}).encode("utf-8")
    out: list = []
    with mock.patch.object(ing, "cached_overpass", return_value=body), \
            mock.patch.object(ing, "OVERPASS_TILE_PAUSE_SECONDS", 0):
        ing.source_osm(out)
    assert len(out) == 1, f"expected 1 OSM record, got {len(out)}"
    return out[0]


def _ocm_records(pois: list) -> list:
    tmpdir = Path(tempfile.mkdtemp())
    try:
        gz_path = tmpdir / "ocm_poi.json.gz"
        with gzip.open(gz_path, "wt", encoding="utf-8") as fh:
            for poi in pois:
                fh.write(json.dumps(poi) + "\n")
        out: list = []
        with mock.patch.object(ing, "CACHE", tmpdir):
            ing.source_openchargemap(out)
        return out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _ocm_poi(
    poi_id: int,
    *,
    lat: float = LAT,
    lon: float = LON,
    title: str = "C.C. Mencey Bencomo",
    usage_cost: object = "0.35 €/kWh",
    extra: dict | None = None,
) -> dict:
    poi: dict = {
        "ID": poi_id,
        "UUID": f"UUID-{poi_id}",
        "UsageCost": usage_cost,
        "DateLastVerified": ing.now_iso(),
        "AddressInfo": {
            "Title": title,
            "AddressLine1": "Calle Valois 1",
            "Town": "Puerto de la Cruz",
            "Postcode": "38400",
            "Latitude": lat,
            "Longitude": lon,
            "Country": {"ISOCode": "ES"},
        },
        "Connections": [
            {
                "ID": poi_id * 10,
                "ConnectionTypeID": 25,
                "ConnectionType": {"Title": "Type 2 (Socket Only)"},
                "StatusTypeID": 50,
                "StatusType": {"Title": "Operational", "IsOperational": True},
                "PowerKW": 22.0,
                "Quantity": 2,
            }
        ],
        "NumberOfPoints": 2,
    }
    if extra:
        poi.update(extra)
    return poi


def _dgt_record(*, lat: float = LAT, lon: float = LON, name: str = "C.C. Mencey Bencomo") -> dict:
    rows: list = []
    ing.add_record(
        rows,
        source="DGT National Access Point charging registry",
        source_url=ing.DGT_NAP_CATALOG_URL,
        name=name,
        address="Calle Valois 1",
        city="Puerto de la Cruz",
        lat=lat,
        lon=lon,
        price_min=None,
        free_condition="The national registry publishes no tariff; check the price in the operator app.",
        connector_labels=["Type 2"],
        max_power_kw=22.0,
        status="VERIFY",
        reliability="official-charger-location-price-unknown",
        raw={"nap_site_id": "ES-NAP-1", "corroboration_only": True, "official_hardware_inventory": True},
    )
    return rows[0]


def _build(rows: list) -> list:
    def fixture_source(records: list) -> None:
        records.extend(copy.deepcopy(rows))

    with mock.patch.object(ing, "ACTIVE_SOURCE_ADAPTERS", (fixture_source,)), \
            mock.patch.object(ing, "enrich_price_evidence", return_value={}), \
            mock.patch.object(ing, "policy_urlopen", side_effect=AssertionError("No network in tests")), \
            redirect_stdout(io.StringIO()):
        payload = ing.build_payload()
    assert payload["errors"] == [], payload["errors"]
    return payload["records"]


class PureStdlibTests(unittest.TestCase):
    def test_tariff_eligibility_uses_pure_stdlib_imports_only(self) -> None:
        source = (ROOT / "scripts" / "tariff_eligibility.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertTrue(imported.issubset(sys.stdlib_module_names), imported - sys.stdlib_module_names)

    def test_claim_source_family_uses_parsed_hostname_not_substring(self) -> None:
        self.assertEqual(te.claim_source_family("", "https://canariasterecarga.com/es/p1"), "canarias_te_recarga")
        self.assertEqual(te.claim_source_family("", "https://evil.example/?ref=canariasterecarga.com"), "other")
        self.assertEqual(te.claim_source_family("", "https://canariasterecarga.com.evil.example/es/p1"), "other")
        self.assertEqual(te.claim_source_family("", "https://evil.example/moralejagreen.com"), "other")
        self.assertEqual(te.claim_source_family("", "https://moralejagreen.com/servicios/"), "moraleja")


class Invariant1PriceParsingParityTests(unittest.TestCase):
    def test_safe_finite_price_preserves_precision_and_rejects_invalid(self) -> None:
        self.assertEqual(te.safe_finite_price(".39"), 0.39)
        self.assertEqual(te.safe_finite_price("0,39"), 0.39)
        self.assertEqual(te.safe_finite_price(",39"), 0.39)
        self.assertEqual(te.safe_finite_price("2.5001e-1"), 0.25001)
        self.assertEqual(te.safe_finite_price("2,5001e-1"), 0.25001)
        self.assertEqual(te.safe_finite_price(0.25001), 0.25001)
        self.assertEqual(te.safe_finite_price(0.00001), 0.00001)
        self.assertEqual(te.safe_finite_price("0,00001"), 0.00001)
        self.assertEqual(te.safe_finite_price(" 0 "), 0.0)
        self.assertEqual(te.safe_finite_price(0), 0.0)
        for bad in (
            True, False, None, "", "   ", float("nan"), "nan", float("inf"), "inf",
            "-inf", -0.01, "-0.39", "-0,39", "−0.39", "−0,39", "–0.39", "—0.39",
            "1,234.56", "1,2,3", 10**400, "1e500", [], {},
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(te.safe_finite_price(bad))

    def test_mapareve_dot_and_comma_39_alongside_osm_free_in_both_orders_exact_and_14m(self) -> None:
        for raw_price in (".39", "0,39"):
            for offset in (0.0, OFFSET_14M_LAT):
                for reverse in (False, True):
                    with self.subTest(raw_price=raw_price, offset=offset, reverse=reverse):
                        reve = _parse_reve([_reve_location(
                            "loc-39", "C.C. Mencey Bencomo", LAT, LON,
                            [_reve_evse("E1", [{"type": "ENERGY", "price": raw_price}])],
                        )])[0]
                        osm = _osm_record(101, lat=LAT + offset, lon=LON, tags={"fee": "no"})
                        rows = [reve, osm]
                        result = _build(rows[::-1] if reverse else rows)
                        self.assertEqual(len(result), 1)
                        row = result[0]
                        self.assertEqual(row["price_min"], 0.39)
                        self.assertEqual(row["price_claim_type"], "confirmed_paid")
                        self.assertFalse(row["is_free"])
                        self.assertFalse(row["is_cheap"])
                        self.assertEqual(row["claim_conflict"]["level"], "mixed_sources")
                        prices = sorted(c["price_min"] for c in row["claim_conflict"]["charge_prices"])
                        self.assertEqual(prices, [0.0, 0.39])
                        self.assertTrue(row["resolved_tariff"]["reference_eligible"])
                        self.assertEqual(row["resolved_tariff"]["price_min"], 0.39)

    def test_mapareve_25001_sci_comma_and_numeric_preserve_precision_and_conflict_with_osm_23(self) -> None:
        for raw_price in ("2.5001e-1", "2,5001e-1", 0.25001):
            for reverse in (False, True):
                with self.subTest(raw_price=raw_price, reverse=reverse):
                    reve = _parse_reve([_reve_location(
                        "loc-25001", "C.C. Mencey Bencomo", LAT, LON,
                        [_reve_evse("E1", [{"type": "ENERGY", "price": raw_price}])],
                    )])[0]
                    osm = _osm_record(102, lat=LAT, lon=LON, tags={"fee": "yes", "charge": "0.23 €/kWh"})
                    rows = [reve, osm]
                    merged = ing.dedupe(rows[::-1] if reverse else rows)
                    self.assertEqual(len(merged), 1)
                    row = merged[0]
                    self.assertEqual(row["price_min"], 0.25001)
                    self.assertEqual(row["price_claim_type"], "confirmed_paid")
                    self.assertFalse(row["is_cheap"])
                    self.assertEqual(row["claim_conflict"]["level"], "mixed_sources")
                    self.assertEqual(row["resolved_tariff"]["price_min"], 0.25001)
                    self.assertTrue(row["resolved_tariff"]["reference_eligible"])

    def test_mapareve_00001_stays_confirmed_cheap_not_confirmed_free(self) -> None:
        reve = _parse_reve([_reve_location(
            "loc-00001", "C.C. Mencey Bencomo", LAT, LON,
            [_reve_evse("E1", [{"type": "ENERGY", "price": 0.00001}])],
        )])[0]
        self.assertEqual(reve["price_min"], 0.00001)
        self.assertFalse(reve["is_free"])
        self.assertTrue(reve["is_cheap"])
        self.assertEqual(reve["price_claim_type"], "confirmed_cheap")
        self.assertEqual(reve["raw"]["energy_prices"], [0.00001])
        self.assertTrue(reve["resolved_tariff"]["reference_eligible"])


class Invariant2CommutativeLatticeTests(unittest.TestCase):
    def test_identical_url_mapareve_tie_is_order_invariant_with_and_without_dgt(self) -> None:
        clean = _parse_reve([_reve_location(
            "loc-a", "C.C. Mencey Bencomo", LAT, LON,
            [_reve_evse("E1", [{"type": "ENERGY", "price": 0.39}])],
        )])[0]
        restricted = _parse_reve([_reve_location(
            "loc-b", "C.C. Mencey Bencomo", LAT, LON,
            [_reve_evse("E2", [{"type": "ENERGY", "price": 0.39}], element_restrictions={"start_time": "21:00"})],
        )])[0]
        dgt = _dgt_record()

        for include_dgt in (False, True):
            base_rows = [dgt, clean, restricted] if include_dgt else [clean, restricted]
            verdicts = []
            for perm in itertools.permutations(base_rows):
                merged = ing.dedupe([copy.deepcopy(r) for r in perm])
                self.assertEqual(len(merged), 1)
                row = merged[0]
                rt = row["resolved_tariff"]
                self.assertFalse(rt["reference_eligible"], f"include_dgt={include_dgt}")
                self.assertEqual(rt["exclusion_reasons"], ["ocpi_tariff_restrictions"])
                self.assertEqual(rt["price_min"], 0.39)
                # Round-trip JSON + repeated dedupe must stay identical.
                rt_again = ing.dedupe([json.loads(json.dumps(row))])[0]["resolved_tariff"]
                self.assertEqual(rt_again, rt)
                verdicts.append((rt["reference_eligible"], tuple(rt["exclusion_reasons"])))
            self.assertEqual(len(set(verdicts)), 1)

    def test_distinct_url_osm_tie_is_order_invariant_with_and_without_dgt(self) -> None:
        clean = _osm_record(201, tags={"fee": "no"})
        conditional = _osm_record(202, tags={"fee": "no", "fee:conditional": "yes @ (Mo-Fr 8:00-18:00)"})
        dgt = _dgt_record()

        for include_dgt in (False, True):
            base_rows = [dgt, clean, conditional] if include_dgt else [clean, conditional]
            verdicts = []
            for perm in itertools.permutations(base_rows):
                merged = ing.dedupe([copy.deepcopy(r) for r in perm])
                self.assertEqual(len(merged), 1)
                row = merged[0]
                rt = row["resolved_tariff"]
                self.assertFalse(rt["reference_eligible"])
                self.assertEqual(rt["exclusion_reasons"], ["osm_conditional_fee"])
                rt_again = ing.dedupe([json.loads(json.dumps(row))])[0]["resolved_tariff"]
                self.assertEqual(rt_again, rt)
                verdicts.append((rt["reference_eligible"], tuple(rt["exclusion_reasons"])))
            self.assertEqual(len(set(verdicts)), 1)

    def test_meet_eligibility_algebraic_laws(self) -> None:
        a = (True, [])
        b = (False, ["r2", "r1"])
        c = (False, ["r3", "r1"])
        self.assertEqual(te.meet_eligibility(*a, *b), te.meet_eligibility(*b, *a))
        self.assertEqual(
            te.meet_eligibility(*te.meet_eligibility(*a, *b), *c),
            te.meet_eligibility(*a, *te.meet_eligibility(*b, *c)),
        )
        self.assertEqual(te.meet_eligibility(*b, *b), (False, ["r1", "r2"]))


class Invariant3FailClosedLegacyAndDatasetTests(unittest.TestCase):
    def _strip_new_fields(self, record: dict) -> dict:
        """Simulate a real serialized origin/main record without pre-evaluated eligibility."""
        legacy = copy.deepcopy(record)
        legacy.pop("resolved_tariff", None)
        legacy.pop("site_access_restrictions", None)
        if isinstance(legacy.get("charge_price_claims"), list):
            for claim in legacy["charge_price_claims"]:
                claim.pop("reference_eligible", None)
                claim.pop("exclusion_reasons", None)
        return legacy

    def test_legacy_serialized_ocm_merged_into_dgt_fails_closed_direct_and_dedupe(self) -> None:
        for bad_cost in ("0.35 €/kW", "0.35 €/kWh USD", "−0.45 €/kWh", "0.35 €/kWh + 1€ session"):
            with self.subTest(bad_cost=bad_cost):
                ocm = _ocm_records([_ocm_poi(301, usage_cost=bad_cost)])[0]
                dgt = _dgt_record()
                merged = ing.dedupe([dgt, ocm])[0]
                legacy = self._strip_new_fields(merged)
                # Serialized origin/main DGT primary has DGT raw (no UsageCost) and no pre-evaluated claim verdict.
                self.assertNotIn("UsageCost", legacy["raw"])
                direct = te.evaluate_record_tariff(legacy)
                deduped = ing.dedupe([copy.deepcopy(legacy)])[0]["resolved_tariff"]
                self.assertFalse(direct["reference_eligible"])
                self.assertIn("missing_structured_tariff_evidence", direct["exclusion_reasons"])
                self.assertEqual(deduped, direct)

    def test_legacy_serialized_deduped_osm_conditional_fails_closed_direct_and_dedupe(self) -> None:
        osm = _osm_record(302, tags={"fee": "no", "fee:conditional": "yes @ (Mo-Fr 8:00-18:00)"})
        deduped_once = ing.dedupe([osm])[0]
        legacy = self._strip_new_fields(deduped_once)
        direct = te.evaluate_record_tariff(legacy)
        deduped = ing.dedupe([copy.deepcopy(legacy)])[0]["resolved_tariff"]
        self.assertFalse(direct["reference_eligible"])
        self.assertIn("osm_conditional_fee", direct["exclusion_reasons"])
        self.assertEqual(deduped, direct)

    def test_legacy_serialized_osm_cross_type_same_id_fails_closed_while_same_type_stays_eligible(self) -> None:
        clean_node = _osm_record(444, osm_type="node", tags={"fee": "no"})
        # Genuine same-type same-ID legacy node/444 stays eligible.
        legacy_single = self._strip_new_fields(ing.dedupe([copy.deepcopy(clean_node)])[0])
        self.assertTrue(te.evaluate_record_tariff(legacy_single)["reference_eligible"])
        self.assertTrue(ing.dedupe([copy.deepcopy(legacy_single)])[0]["resolved_tariff"]["reference_eligible"])

        # BASE-serialized merged clean node/444 + conditional way/444 or relation/444 must fail closed.
        for other_type in ("way", "relation"):
            with self.subTest(other_type=other_type):
                cond_other = _osm_record(
                    444,
                    osm_type=other_type,
                    tags={"fee": "no", "fee:conditional": "yes @ (Mo-Fr 8:00-18:00)"},
                )
                merged = ing.dedupe([copy.deepcopy(clean_node), copy.deepcopy(cond_other)])[0]
                self.assertEqual(merged["raw"]["osm_type"], "node")
                self.assertEqual(merged["raw"]["osm_id"], 444)
                self.assertNotIn("fee:conditional", merged["raw"])
                legacy = self._strip_new_fields(merged)
                direct = te.evaluate_record_tariff(legacy)
                deduped = ing.dedupe([copy.deepcopy(legacy)])[0]["resolved_tariff"]
                self.assertFalse(direct["reference_eligible"])
                self.assertIn("missing_structured_tariff_evidence", direct["exclusion_reasons"])
                self.assertEqual(deduped, direct)

        # Missing osm_type or ambiguous OCM URL without ?id= also fails closed.
        missing_type = copy.deepcopy(legacy_single)
        missing_type["raw"].pop("osm_type", None)
        self.assertFalse(te.evaluate_record_tariff(missing_type)["reference_eligible"])
        self.assertIn("missing_structured_tariff_evidence", te.evaluate_record_tariff(missing_type)["exclusion_reasons"])

        ocm = _ocm_records([_ocm_poi(445, usage_cost="0.35 €/kWh", extra={"UsageTypeID": 1, "StatusTypeID": 50})])[0]
        legacy_ocm = self._strip_new_fields(ocm)
        legacy_ocm["source_url"] = "https://api.openchargemap.io/v3/poi/"
        legacy_ocm["charge_claim"]["url"] = "https://api.openchargemap.io/v3/poi/"
        self.assertFalse(te.evaluate_record_tariff(legacy_ocm)["reference_eligible"])
        self.assertIn("missing_structured_tariff_evidence", te.evaluate_record_tariff(legacy_ocm)["exclusion_reasons"])

    def test_legacy_serialized_mapareve_without_summary_fails_closed(self) -> None:
        reve = _parse_reve([_reve_location(
            "legacy-reve", "C.C. Mencey Bencomo", LAT, LON,
            [_reve_evse("E1", [{"type": "ENERGY", "price": 0.25}])],
        )])[0]
        legacy = self._strip_new_fields(reve)
        legacy["raw"].pop("ocpi_tariff_summary", None)
        direct = te.evaluate_record_tariff(legacy)
        deduped = ing.dedupe([copy.deepcopy(legacy)])[0]["resolved_tariff"]
        self.assertFalse(direct["reference_eligible"])
        self.assertIn("missing_structured_tariff_evidence", direct["exclusion_reasons"])
        self.assertEqual(deduped, direct)

    def test_fresh_valid_ocm_merged_into_dgt_preserves_verified_eligibility(self) -> None:
        ocm = _ocm_records([_ocm_poi(303, usage_cost="0.35 €/kWh", extra={"UsageTypeID": 1, "StatusTypeID": 50})])[0]
        dgt = _dgt_record()
        merged = ing.dedupe([dgt, ocm])[0]
        self.assertTrue(merged["resolved_tariff"]["reference_eligible"])
        roundtrip = json.loads(json.dumps(merged))
        self.assertTrue(te.evaluate_record_tariff(roundtrip)["reference_eligible"])
        self.assertTrue(ing.dedupe([roundtrip])[0]["resolved_tariff"]["reference_eligible"])

    def test_committed_free_intelligence_dataset_exact_counts_and_zero_false_positives(self) -> None:
        payload = json.loads((ROOT / "data" / "free_intelligence.json").read_text(encoding="utf-8"))
        records = payload["records"]
        self.assertEqual(len(records), 162)

        eligible_osm = 0
        eligible_movem = 0
        excluded_valencia = 0
        excluded_endolla = 0
        excluded_unpriced = 0

        for record in records:
            direct = te.evaluate_record_tariff(record)
            deduped = ing.dedupe([copy.deepcopy(record)])[0]["resolved_tariff"]
            self.assertEqual(direct, deduped, record["id"])

            source = record.get("source")
            cc_source = (record.get("charge_claim") or {}).get("source")
            if source == "València OpenData":
                self.assertFalse(direct["reference_eligible"], record["id"])
                self.assertIn("valencia_non_kwh_unit", direct["exclusion_reasons"])
                excluded_valencia += 1
            elif source == "Barcelona Endolla open data":
                self.assertFalse(direct["reference_eligible"], record["id"])
                excluded_endolla += 1
            elif record.get("price_min") is None:
                self.assertFalse(direct["reference_eligible"], record["id"])
                self.assertIn("unpriced", direct["exclusion_reasons"])
                excluded_unpriced += 1
            elif cc_source == "Red MOVEM official public-price regulation":
                self.assertTrue(direct["reference_eligible"], record["id"])
                self.assertEqual(direct["exclusion_reasons"], [])
                eligible_movem += 1
            elif source == "OpenStreetMap public tags":
                self.assertTrue(direct["reference_eligible"], record["id"])
                self.assertEqual(direct["exclusion_reasons"], [])
                eligible_osm += 1
            else:
                self.fail(f"Unexpected committed record source: {source} / {cc_source}")

        self.assertEqual(excluded_valencia, 12)
        self.assertEqual(eligible_osm, 90)
        self.assertEqual(eligible_movem, 4)
        self.assertEqual(excluded_endolla, 2)
        self.assertEqual(excluded_unpriced, 54)


class Invariant4StructuredValidationAndSiteRestrictionsTests(unittest.TestCase):
    def test_mapareve_ocpi_restrictions_currency_fees_and_per_evse_parking_restrictions(self) -> None:
        # Public access string + EV_ONLY / PLUGGED are eligible.
        public_row = _parse_reve([_reve_location(
            "pub-1", "Public EV", LAT, LON,
            [
                _reve_evse("E1", [{"type": "ENERGY", "price": 0.35}, {"type": "FLAT", "price": 0.0}], parking_restrictions=["EV_ONLY"]),
                _reve_evse("E2", [{"type": "ENERGY", "price": 0.35}], parking_restrictions=["PLUGGED"]),
            ],
            access="PUBLIC",
        )])[0]
        self.assertTrue(public_row["resolved_tariff"]["reference_eligible"])
        self.assertEqual(public_row["site_access_restrictions"], [])

        # Non-EUR, tariff/element restrictions, positive FLAT/TIME/PARKING_TIME all fail closed.
        ineligible_cases = [
            ("non_eur", [_reve_evse("E1", [{"type": "ENERGY", "price": 0.35}], currency="USD")], "ocpi_non_eur_currency"),
            ("elem_restr", [_reve_evse("E1", [{"type": "ENERGY", "price": 0.35}], element_restrictions={"day_of_week": ["SUNDAY"]})], "ocpi_tariff_restrictions"),
            ("tariff_restr", [_reve_evse("E1", [{"type": "ENERGY", "price": 0.35}], tariff_restrictions={"min_kwh": 5})], "ocpi_tariff_restrictions"),
            ("flat_fee", [_reve_evse("E1", [{"type": "ENERGY", "price": 0.35}, {"type": "FLAT", "price": 1.0}])], "ocpi_additional_fee_component"),
            ("time_fee", [_reve_evse("E1", [{"type": "ENERGY", "price": 0.35}, {"type": "TIME", "price": 0.05}])], "ocpi_additional_fee_component"),
            ("parking_fee", [_reve_evse("E1", [{"type": "ENERGY", "price": 0.35}, {"type": "PARKING_TIME", "price": 2.0}])], "ocpi_additional_fee_component"),
            ("profile_type", [_reve_evse("E1", [{"type": "ENERGY", "price": 0.35}], tariff_type="PROFILE_CHEAP")], "ocpi_restricted_tariff_type"),
        ]
        for label, evses, expected_reason in ineligible_cases:
            with self.subTest(label=label):
                row = _parse_reve([_reve_location(label, "Test", LAT, LON, evses)])[0]
                self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                self.assertIn(expected_reason, row["resolved_tariff"]["exclusion_reasons"])

        # Per-EVSE parking_restrictions: restricted EVSE supplies cheaper price_min in BOTH EVSE orders.
        for restriction in ("MOTORCYCLES", "DISABLED", "CUSTOMERS"):
            pub_evse = _reve_evse("E-pub", [{"type": "ENERGY", "price": 0.39}], parking_restrictions=["EV_ONLY"])
            restr_evse = _reve_evse("E-restr", [{"type": "ENERGY", "price": 0.15}], parking_restrictions=[restriction])
            for reverse in (False, True):
                with self.subTest(restriction=restriction, reverse=reverse):
                    evses = [restr_evse, pub_evse] if reverse else [pub_evse, restr_evse]
                    row = _parse_reve([_reve_location(f"mix-{restriction}", "Mixed", LAT, LON, evses)])[0]
                    self.assertEqual(row["price_min"], 0.15)
                    self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                    self.assertIn("ocpi_parking_restriction", row["resolved_tariff"]["exclusion_reasons"])

    def test_osm_and_ocm_structured_charge_and_usage_cost_validation(self) -> None:
        # Contradictory OSM fee=no + non-zero charge.
        contradictory = _osm_record(401, tags={"fee": "no", "charge": "0.35 €/kWh"})
        self.assertFalse(contradictory["resolved_tariff"]["reference_eligible"])
        self.assertIn("osm_fee_charge_contradiction", contradictory["resolved_tariff"]["exclusion_reasons"])

        # OSM fee=yes with price only in note (no structured charge tag).
        note_only = _osm_record(402, tags={"fee": "yes", "note": "0.25 €/kWh"})
        self.assertEqual(note_only["price_min"], 0.25)
        self.assertFalse(note_only["resolved_tariff"]["reference_eligible"])
        self.assertIn("osm_missing_structured_charge", note_only["resolved_tariff"]["exclusion_reasons"])

        # Consistent rejection across BOTH OSM charge AND OCM UsageCost.
        bad_texts = [
            "3,7kw",
            "0.35 €/kW",
            "2 €/h",
            "0.10 €/min",
            "1.50 €/session",
            "0.35 €/kWh USD",
            "0.35 USD/kWh",
            "0.35 €/kWh + 1€ session",
            "-0.45 €/kWh",
            "−0.45 €/kWh",  # U+2212
            "–0.45 €/kWh",  # U+2013
            "—0.45 €/kWh",  # U+2014
        ]
        for text in bad_texts:
            with self.subTest(text=text):
                parsed = te.parse_structured_eur_kwh_text(text)
                self.assertEqual(parsed["status"], "invalid")
                osm_row = _osm_record(410, tags={"fee": "yes", "charge": text})
                ocm_row = _ocm_records([_ocm_poi(410, usage_cost=text, extra={"UsageTypeID": 1, "StatusTypeID": 50})])[0]
                self.assertFalse(osm_row["resolved_tariff"]["reference_eligible"])
                self.assertFalse(ocm_row["resolved_tariff"]["reference_eligible"])

        # Valid EUR/kWh and Free accepted consistently across BOTH.
        for good_text, expected_price in (("0.35 €/kWh", 0.35), ("0,25€/kWh", 0.25), ("Free", 0.0)):
            with self.subTest(good_text=good_text):
                osm_tags = {"fee": "no"} if expected_price == 0.0 else {"fee": "yes", "charge": good_text}
                osm_row = _osm_record(420, tags=osm_tags)
                ocm_row = _ocm_records([_ocm_poi(420, usage_cost=good_text, extra={"UsageTypeID": 1, "StatusTypeID": 50})])[0]
                self.assertTrue(osm_row["resolved_tariff"]["reference_eligible"])
                self.assertTrue(ocm_row["resolved_tariff"]["reference_eligible"])

    def test_valencia_aggregates_all_sockets_before_truncation_order_invariantly(self) -> None:
        url = "https://geoportal.valencia.es/test"
        for total_sockets in (4, 5, 8, 15):
            clean_socket = {"emplazamie": "C/ Colon 1", "precio__iv": "0,19 €/kWh", "potenc_ia": "22 kW", "observacio": ""}
            kwp_socket = {"emplazamie": "C/ Colon 1", "precio__iv": "0,19 €/kWp", "potenc_ia": "22 kW", "observacio": ""}
            leading = [kwp_socket] + [dict(clean_socket) for _ in range(total_sockets - 1)]
            trailing = [dict(clean_socket) for _ in range(total_sockets - 1)] + [kwp_socket]
            summaries = []
            for label, sockets in (("leading", leading), ("trailing", trailing)):
                with self.subTest(total_sockets=total_sockets, position=label):
                    payload = {
                        "features": [
                            {"attributes": s, "geometry": {"x": -0.376, "y": 39.470}}
                            for s in sockets
                        ]
                    }
                    artifact = ing.FetchArtifact(
                        json.dumps(payload).encode("utf-8"), url, "valencia.json",
                        "2026-10-01T00:00:00Z", 0.0, False, False, False,
                    )
                    out: list = []
                    with mock.patch.object(ing, "cached_fetch", return_value=artifact):
                        ing.source_valencia_municipal(out)
                    self.assertEqual(len(out), 1)
                    row = out[0]
                    self.assertEqual(len(row["raw"]["items"]), 3)
                    self.assertEqual(row["raw"]["valencia_tariff_summary"]["socket_count"], total_sockets)
                    self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                    self.assertIn("valencia_non_kwh_unit", row["resolved_tariff"]["exclusion_reasons"])
                    summaries.append((row["raw"]["valencia_tariff_summary"], row["resolved_tariff"]))
            self.assertEqual(summaries[0], summaries[1])

    def test_contradictory_ocm_top_level_and_nested_ids_fail_closed_in_all_merge_orders(self) -> None:
        # No titles on UsageType / StatusType — contradictory nested IDs MUST NOT be short-circuited!
        cases = [
            ("usage_id_1_vs_3", {"UsageTypeID": 1, "UsageType": {"ID": 3}}, "ocm_usage_type_restricted"),
            ("status_id_50_vs_100", {"StatusTypeID": 50, "StatusType": {"ID": 100}}, "ocm_status_not_operational"),
            ("operational_true_vs_false", {"IsOperational": True, "StatusType": {"IsOperational": False}}, "ocm_status_not_operational"),
        ]
        for label, extra, expected_reason in cases:
            for offset in (0.0, OFFSET_14M_LAT):
                ocm = _ocm_records([_ocm_poi(501, lat=LAT + offset, usage_cost="", extra=extra)])[0]
                reve = _parse_reve([_reve_location(
                    f"pub-{label}", "C.C. Mencey Bencomo", LAT, LON,
                    [_reve_evse("E1", [{"type": "ENERGY", "price": 0.39}])],
                )])[0]
                dgt = _dgt_record(lat=LAT, lon=LON)
                for group in ([ocm, reve], [reve, ocm], [dgt, ocm, reve], [reve, dgt, ocm], [ocm, dgt, reve]):
                    with self.subTest(label=label, offset=offset, order=[r["source"] for r in group]):
                        built = _build(group)
                        self.assertEqual(len(built), 1)
                        row = built[0]
                        self.assertEqual(row["price_min"], 0.39)
                        self.assertIn(expected_reason, row["site_access_restrictions"])
                        self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                        self.assertIn(expected_reason, row["resolved_tariff"]["exclusion_reasons"])
                        # Survives JSON round-trip and repeated dedupe.
                        roundtrip = json.loads(json.dumps(row))
                        again = ing.dedupe([roundtrip])[0]
                        self.assertIn(expected_reason, again["site_access_restrictions"])
                        self.assertFalse(again["resolved_tariff"]["reference_eligible"])

    def test_osm_semicolon_list_access_ocpi_restricted_and_propiedad_2_propagate_monotonically(self) -> None:
        # Semicolon multi-values and list values on OSM access/motorcar.
        for access_val in ("private;customers", "yes;private", ["private"]):
            with self.subTest(access_val=access_val):
                osm = _osm_record(520, tags={"fee": "no", "access": access_val})
                self.assertIn("osm_access_restricted", osm["site_access_restrictions"])
                self.assertFalse(osm["resolved_tariff"]["reference_eligible"])

        # propiedad=2 private ownership propagates across merge with public MapaREVE.
        osm_priv = _osm_record(521, tags={"fee": "no", "propiedad": "2"})
        reve_pub = _parse_reve([_reve_location(
            "pub-prop2", "C.C. Mencey Bencomo", LAT, LON,
            [_reve_evse("E1", [{"type": "ENERGY", "price": 0.39}])],
        )])[0]
        for pair in ([osm_priv, reve_pub], [reve_pub, osm_priv]):
            row = _build(pair)[0]
            self.assertIn("private_ownership_propiedad_2", row["site_access_restrictions"])
            self.assertFalse(row["resolved_tariff"]["reference_eligible"])

        # OCPI non-public parking_restrictions propagates across merge with public OSM.
        reve_cust = _parse_reve([_reve_location(
            "ocpi-cust", "C.C. Mencey Bencomo", LAT, LON,
            [_reve_evse("E1", [{"type": "ENERGY", "price": 0.39}], parking_restrictions=["CUSTOMERS"])],
        )])[0]
        osm_pub = _osm_record(522, tags={"fee": "no"})
        for pair in ([reve_cust, osm_pub], [osm_pub, reve_cust]):
            row = _build(pair)[0]
            self.assertIn("ocpi_parking_restriction", row["site_access_restrictions"])
            self.assertFalse(row["resolved_tariff"]["reference_eligible"])

    def test_mapareve_private_access_with_public_or_empty_access_type_stays_restricted_monotonically(self) -> None:
        cases = [
            ("private_plus_public_type", {"access": "PRIVATE", "access_type": "PUBLIC"}),
            ("private_plus_empty_type", {"access": "PRIVATE", "access_type": ""}),
            ("public_plus_private_type", {"access": "PUBLIC", "access_type": "PRIVATE"}),
            ("empty_plus_private_type", {"access": "", "access_type": "PRIVATE"}),
            ("public_type_plus_access_restriction", {"access_type": "PUBLIC", "access_restriction": "CUSTOMERS"}),
        ]
        for label, extra in cases:
            reve = _parse_reve([_reve_location(
                f"priv-{label}", "C.C. Mencey Bencomo", LAT, LON,
                [_reve_evse("E1", [{"type": "ENERGY", "price": 0.39}])],
                **extra,
            )])[0]
            self.assertIn("ocpi_access_restricted", reve["site_access_restrictions"], label)
            self.assertFalse(reve["resolved_tariff"]["reference_eligible"], label)
            self.assertIn("ocpi_access_restricted", reve["resolved_tariff"]["exclusion_reasons"], label)

            osm_pub = _osm_record(530, tags={"fee": "no"})
            for reverse in (False, True):
                with self.subTest(label=label, reverse=reverse):
                    pair = [osm_pub, reve] if reverse else [reve, osm_pub]
                    built = _build(pair)
                    self.assertEqual(len(built), 1)
                    row = built[0]
                    self.assertIn("ocpi_access_restricted", row["site_access_restrictions"])
                    self.assertFalse(row["resolved_tariff"]["reference_eligible"])
                    self.assertIn("ocpi_access_restricted", row["resolved_tariff"]["exclusion_reasons"])

                    # Survives JSON round-trip and repeated dedupe monotonically.
                    roundtrip = json.loads(json.dumps(row))
                    again = ing.dedupe([roundtrip])[0]
                    self.assertIn("ocpi_access_restricted", again["site_access_restrictions"])
                    self.assertFalse(again["resolved_tariff"]["reference_eligible"])
                    self.assertIn("ocpi_access_restricted", again["resolved_tariff"]["exclusion_reasons"])

        # Direct raw evaluation without ocpi_tariff_summary also never short-circuits PUBLIC over PRIVATE.
        direct_restr = te.extract_site_access_restrictions({"raw": {"access": "PRIVATE", "access_type": "PUBLIC"}})
        self.assertTrue(direct_restr)
        self.assertIn("osm_access_restricted", direct_restr)


class Invariant5ProvenanceCanariasAndMalformedTests(unittest.TestCase):
    def test_resolved_tariff_keys_strictly_to_winning_claim_not_discarded_connector_prices(self) -> None:
        # MapaREVE at €0.25 (puts [0.25] into connectors[].raw.energy_prices) vs Canarias at €0.38.
        reve = _parse_reve([_reve_location(
            "reve-25", "C.C. Mencey Bencomo", LAT, LON,
            [_reve_evse("E1", [{"type": "ENERGY", "price": 0.25}], element_restrictions={"start_time": "21:00"})],
        )])[0]
        canarias_rows: list = []
        ing.add_record(
            canarias_rows,
            source=enrichment.SOURCE,
            source_url="https://canariasterecarga.com/es/p999/",
            name="C.C. Mencey Bencomo",
            address="Calle Valois 1",
            city="Puerto de la Cruz",
            lat=LAT,
            lon=LON,
            price_min=0.38,
            free_condition="Canarias te recarga publishes 0.38 €/kWh for this charger.",
            connector_labels=[],
            reliability="directory-page",
            raw={"tariff_basis": "popup_kwh_price"},
        )
        canarias = canarias_rows[0]
        for pair in ([reve, canarias], [canarias, reve]):
            row = _build(pair)[0]
            self.assertEqual(row["price_min"], 0.38)
            # Connectors came from MapaREVE and still hold discarded 0.25 in connectors[].raw.energy_prices.
            self.assertEqual(row["connectors"][0]["raw"]["energy_prices"], [0.25])
            rt = row["resolved_tariff"]
            self.assertEqual(rt["price_min"], 0.38)
            self.assertEqual(rt["source"], enrichment.SOURCE)
            self.assertTrue(rt["reference_eligible"])
            self.assertNotIn("0.25", json.dumps(rt))

    def test_canarias_enrichment_keeps_resolved_tariff_and_site_restrictions_in_sync(self) -> None:
        url = "https://canariasterecarga.com/es/p00246/"
        rows: list = []
        ing.add_record(
            rows,
            source=enrichment.SOURCE,
            source_url=url,
            name="C.C. Pasarela",
            lat=28.05,
            lon=-16.71,
            price_min=0.0,
            connector_labels=[],
            reliability="directory-page",
            raw={"source_map_id": "4", "source_record_id": "1", "tariff_basis": "popup_badge_gratis"},
            source_artifact=ing.FetchArtifact(b"", url, "map.json", "2026-10-18T00:00:00Z", 0, True, False, False),
        )
        base = rows[0]
        self.assertTrue(base["resolved_tariff"]["reference_eligible"])

        # _set_price updates resolved_tariff and preserves site_access_restrictions.
        with_restr = copy.deepcopy(base)
        with_restr["site_access_restrictions"] = ["ocm_usage_type_restricted"]
        enrichment._set_price(with_restr, 0.38, "0.38 €/kWh", ing)
        self.assertEqual(with_restr["resolved_tariff"]["price_min"], 0.38)
        self.assertEqual(with_restr["site_access_restrictions"], ["ocm_usage_type_restricted"])
        self.assertFalse(with_restr["resolved_tariff"]["reference_eligible"])

        # apply_detail with p00246 (Mínimo 2€) marks resolved_tariff ineligible.
        page_246 = parse_canarias_detail((FIXTURES / "p00246.html").read_text(encoding="utf-8"), url)
        art = ing.FetchArtifact(b"", url, "detail.html", "2026-10-19T00:00:00Z", 0, False, False, False)
        rec_246 = copy.deepcopy(base)
        enrichment.apply_detail(rec_246, page_246, art, ing)
        self.assertEqual(rec_246["resolved_tariff"]["price_min"], 0.38)
        self.assertFalse(rec_246["resolved_tariff"]["reference_eligible"])
        self.assertIn("tariff_additional_fee", rec_246["resolved_tariff"]["exclusion_reasons"])

        # overlay_payload preserves existing site_access_restrictions even when detail is unconditional free.
        url_free = "https://canariasterecarga.com/es/p61008/"
        page_free = parse_canarias_detail((FIXTURES / "p61008.html").read_text(encoding="utf-8"), url_free)
        fresh = copy.deepcopy(base)
        fresh["source_url"] = url_free
        fresh["sources"][0]["url"] = url_free
        enrichment.apply_detail(fresh, page_free, art, ing)
        self.assertTrue(fresh["resolved_tariff"]["reference_eligible"])

        old = copy.deepcopy(base)
        old["site_access_restrictions"] = ["ocm_usage_type_restricted"]
        candidate, _ = enrichment.overlay_payload({"records": [old]}, [fresh], ing)
        updated = candidate["records"][0]
        self.assertEqual(updated["site_access_restrictions"], ["ocm_usage_type_restricted"])
        self.assertFalse(updated["resolved_tariff"]["reference_eligible"])
        self.assertIn("ocm_usage_type_restricted", updated["resolved_tariff"]["exclusion_reasons"])

    def test_malformed_inputs_fail_closed_without_raising_and_feeds_continue(self) -> None:
        # Direct defensive checks on tariff_eligibility functions.
        self.assertFalse(te.evaluate_record_tariff("not-a-dict")["reference_eligible"])
        self.assertFalse(te.evaluate_record_tariff({"price_min": 10**400})["reference_eligible"])
        self.assertFalse(te.evaluate_record_tariff({
            "source": "MapaREVE public OCPI snapshot",
            "price_min": 0.35,
            "raw": {"ocpi_tariff_summary": {"tariff_types": True, "energy_prices": 1}},
        })["reference_eligible"])
        self.assertFalse(te.evaluate_record_tariff({
            "source": "Canarias te recarga public map",
            "price_min": 0.35,
            "tariff_details": {"components": 1},
        })["reference_eligible"])
        self.assertEqual(
            te.extract_site_access_restrictions({
                "raw": {"UsageTypeID": [], "UsageType": True, "StatusType": [1], "IsOperational": "yes", "evses": 1}
            }),
            ["ocm_status_not_operational", "ocm_usage_type_restricted", "ocpi_parking_restriction"],
        )
        self.assertTrue(te.summarize_ocpi_location({"evses": 1})["has_malformed_structure"])
        self.assertTrue(te.summarize_valencia_sockets("bad")["has_malformed_socket"])

        # OCM feed continuation: malformed POI followed by valid POI.
        bad_poi = _ocm_poi(601, usage_cost=123, extra={
            "UsageTypeID": [], "UsageType": True, "StatusType": [1], "IsOperational": "maybe",
        })
        good_poi = _ocm_poi(602, usage_cost="0.35 €/kWh", extra={"UsageTypeID": 1, "StatusTypeID": 50})
        ocm_out = _ocm_records([bad_poi, good_poi])
        by_id = {r["raw"]["ID"]: r for r in ocm_out}
        self.assertIn(602, by_id)
        self.assertTrue(by_id[602]["resolved_tariff"]["reference_eligible"])
        if 601 in by_id:
            self.assertFalse(by_id[601]["resolved_tariff"]["reference_eligible"])

        # MapaREVE feed continuation: malformed row (evses=1) followed by valid row.
        bad_reve = _reve_location("bad-1", "Bad", LAT, LON, evses=1)  # type: ignore[arg-type]
        bad_reve["owner"] = True
        good_reve = _reve_location("good-1", "Good", LAT, LON, [_reve_evse("E1", [{"type": "ENERGY", "price": 0.35}])])
        reve_out = _parse_reve([bad_reve, good_reve])
        by_loc = {r["raw"]["location_id"]: r for r in reve_out}
        self.assertFalse(by_loc["bad-1"]["resolved_tariff"]["reference_eligible"])
        self.assertTrue(by_loc["good-1"]["resolved_tariff"]["reference_eligible"])

        # OSM feed continuation: malformed tags followed by valid node.
        osm_payload = json.dumps({
            "version": 0.6,
            "elements": [
                {"type": "node", "id": 611, "lat": LAT, "lon": LON, "tags": {"fee": ["no"], "access": ["private"], "socket:type2": "1", "motorcar": "yes"}},
                {"type": "node", "id": 612, "lat": LAT + 0.01, "lon": LON, "tags": {"fee": "no", "socket:type2": "2", "motorcar": "yes"}},
            ],
        }).encode("utf-8")
        osm_out: list = []
        with mock.patch.object(ing, "cached_overpass", return_value=osm_payload), \
                mock.patch.object(ing, "OVERPASS_TILE_PAUSE_SECONDS", 0):
            ing.source_osm(osm_out)
        osm_by_id = {r["raw"]["osm_id"]: r for r in osm_out}
        self.assertFalse(osm_by_id[611]["resolved_tariff"]["reference_eligible"])
        self.assertTrue(osm_by_id[612]["resolved_tariff"]["reference_eligible"])

    def test_malformed_duplicate_canarias_tariff_details_does_not_abort_build(self) -> None:
        url = "https://canariasterecarga.com/es/p88888/"
        unrelated = _osm_record(799, lat=LAT + 0.05, lon=LON + 0.05, name="Unrelated Valid Charger", tags={"fee": "no"})

        def _canarias_row(tariff_details: object) -> dict:
            rows: list = []
            ing.add_record(
                rows,
                source=enrichment.SOURCE,
                source_url=url,
                name="C.C. Mencey Bencomo",
                address="Calle Valois 1",
                city="Puerto de la Cruz",
                lat=LAT,
                lon=LON,
                price_min=0.38,
                free_condition="Canarias te recarga publishes 0.38 €/kWh for this charger.",
                connector_labels=[],
                reliability="directory-page",
                raw={"tariff_basis": "popup_kwh_price"},
            )
            row = rows[0]
            row["tariff_details"] = tariff_details
            return row

        normal_td = {"components": [{"type": "ENERGY", "price": 0.38}], "conditions": []}
        malformed_variants = [
            ("components_int", {"components": 1}),
            ("tariff_details_int", 1),
            ("components_str", {"components": "bad"}),
            ("components_list_int", {"components": [1]}),
        ]
        for label, bad_td in malformed_variants:
            verdicts = []
            for reverse in (False, True):
                with self.subTest(label=label, reverse=reverse):
                    good_row = _canarias_row(copy.deepcopy(normal_td))
                    bad_row = _canarias_row(copy.deepcopy(bad_td))
                    pair = [bad_row, good_row] if reverse else [good_row, bad_row]
                    built = _build([*pair, copy.deepcopy(unrelated)])
                    self.assertEqual(len(built), 2)
                    by_src = {r["source"]: r for r in built}
                    self.assertIn("OpenStreetMap public tags", by_src)
                    self.assertTrue(by_src["OpenStreetMap public tags"]["resolved_tariff"]["reference_eligible"])
                    canarias = by_src[enrichment.SOURCE]
                    self.assertEqual(canarias["price_min"], 0.38)
                    self.assertFalse(canarias["resolved_tariff"]["reference_eligible"])
                    verdicts.append((
                        canarias["resolved_tariff"]["reference_eligible"],
                        tuple(canarias["resolved_tariff"]["exclusion_reasons"]),
                    ))
            self.assertEqual(len(set(verdicts)), 1)


if __name__ == "__main__":
    unittest.main()
