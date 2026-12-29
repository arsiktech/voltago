"""Offline tariff evidence contracts. Selection and reference eligibility are separate."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
from itertools import permutations
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts import canarias_enrichment as canarias, ingest_sources as ing
from scripts.canarias_details import parse_canarias_detail
from scripts.tariff_eligibility import evaluate_record_tariff as evaluate, safe_finite_price
from test_tenerife_sources import reve_row

OSM = "OpenStreetMap public tags"
OCM = "OpenChargeMap public snapshot"
LAT, LON = 28.05, -16.71
BAD_PRICES = (True, False, float("nan"), float("inf"), -1, 10**400, "1e400", "", "1_2", "2..5", [], {})


def station(source, url, price, raw, reliability="community-cost"):
    rows = []
    ing.add_record(rows, source=source, source_url=url, name="Estación Gran Plaza", address="Calle Norte 11",
                   lat=LAT, lon=LON, price_min=price, raw=raw, reliability=reliability)
    return rows[0]


def osm(price=0, **tags):
    raw = {"osm_type": "node", "osm_id": 444, "fee": "no" if not price else "yes", **tags}
    return station(OSM, "https://www.openstreetmap.org/node/444", price, raw, "community-free" if not price else "community-cost")


def ocm(price=.23, **fields):
    return station(OCM, "https://map.openchargemap.io/?mode=details&id=445", price,
                   {"ID": 445, "UsageCost": "0,23 €/kWh", **fields})


def registry():
    return station("DGT National Access Point charging registry", ing.DGT_NAP_CATALOG_URL, None,
                   {"nap_site_id": "example"}, "official-charger-location-price-unknown")


def movem():
    row = osm(.25, red_movem_tariff_match=True)
    row["max_power_kw"] = 22.0
    row["charge_claim"].update(source="Red MOVEM official public-price regulation", url=ing.RED_MOVEM_TARIFF_URL)
    return row


def build(*inputs):
    def fixtures(rows):
        rows.extend(deepcopy(inputs))

    with patch.object(ing, "ACTIVE_SOURCE_ADAPTERS", [fixtures]), \
            patch.object(ing, "enrich_price_evidence", return_value={}), patch("sys.stdout", new=io.StringIO()):
        result = ing.build_payload()
    assert not result["errors"], result["errors"]
    row, = result["records"]
    return row


def roundtrip(row):
    return ing.dedupe([json.loads(json.dumps(row))])[0]


def is_eligible(row):
    return evaluate(row)["reference_eligible"]


def eligibility_by_id(rows):
    return {r["id"]: r["resolved_tariff"]["reference_eligible"] for r in rows}


def marker(code="p00246", star=False):
    url = f"https://canariasterecarga.com/es/{code}/"
    html = (ROOT / "tests" / "fixtures" / "canarias_details" / (code + ".html")).read_text()
    if star:
        html = html.replace('elementor-price-table__feature-inner"></div>', 'elementor-price-table__feature-inner">*</div>')
    page = parse_canarias_detail(html, url)
    row = station(canarias.SOURCE, url, .38, {"source_map_id": "4", "source_record_id": "1",
                  "tariff_basis": "popup_kwh_price", "marker_badge": "0,38€/kWh", "detail_url": url}, "directory-page")
    row.update(name=page["station_name"], address=page["address"])
    return row, page, ing.FetchArtifact(b"", url, "page.html", "2026-10-19T00:00:00Z", 0, False, False, False)


def location(price=.23):
    return reve_row("abc", "Estación Gran Plaza", LAT, LON, [{"type": "ENERGY", "price": price}])


def reve(row):
    return ing.parse_mapareve_public_pages([{"data": [row]}])[0]


def valencia(*sockets):
    features = [{"geometry": {"x": -.36, "y": 39.46},
                 "attributes": {"emplazamie": "Calle Norte 11", "precio__iv": "0,19 €/kWh", **s}}
                for s in sockets]
    rows = []
    with patch.object(ing, "cached_fetch", return_value=json.dumps({"features": features}).encode()):
        ing.source_valencia_municipal(rows)
    return rows[0]


class PriceSelectionTests(unittest.TestCase):
    def test_numeric_inputs_preserve_precision(self):
        for value in BAD_PRICES:
            self.assertIsNone(safe_finite_price(value))
        for value in (0, 1, .00001, ".39", "0,39", "2.5001e-1", "2,5001e-1"):
            self.assertEqual(safe_finite_price(value), float(str(value).replace(",", ".")))
        row = build(osm(.00001, charge="0.00001 EUR/kWh"))
        self.assertEqual((row["price_min"], row["price_claim_type"]), (.00001, "confirmed_cheap"))
        self.assertTrue(row["resolved_tariff"]["reference_eligible"])

    def test_conflict_threshold_in_both_merge_stages(self):
        for value, amount, low in (("0,39", .39, 0), (".39", .39, 0), ("2,5001e-1", .25001, .23),
                                   ("2.5001e-1", .25001, .23), (.25001, .25001, .23)):
            for offset in (0, .000126):
                high = ocm(amount, UsageCost=f"{amount} €/kWh")
                high["lat"] += offset
                high["price_min"] = high["charge_claim"]["price_min"] = value
                other = osm(low, charge="0.23 €/kWh") if low else osm()
                for pair in permutations([high, other]):
                    with self.subTest(value=value, offset=offset, first=pair[0]["source"]):
                        row = build(*pair)
                        self.assertEqual((row["price_min"], row["price_claim_type"]), (amount, "confirmed_paid"))
                        self.assertFalse(row["is_cheap"])
                        conflict = row["claim_conflict"]
                        self.assertEqual(conflict["level"], "mixed_sources")
                        self.assertEqual([x["price_min"] for x in conflict["charge_prices"]], [low, amount])
                        self.assertEqual(row["charge_claim"], high["charge_claim"])

    def test_lone_star_still_withholds_free(self):
        row, page, artifact = marker("p61008", star=True)
        self.assertEqual(page["tariff"]["conditions"], [""])
        self.assertFalse(page["tariff"]["unconditional_free"])
        canarias.apply_detail(row, page, artifact, ing)
        other = dict(osm(), name=row["name"], address=row["address"])
        for pair in permutations([row, other]):
            merged = build(*pair)
            self.assertIsNone(merged["price_min"])
            self.assertFalse(merged["is_free"])
            self.assertEqual(merged["claim_conflict"]["level"], "mixed_sources")
            self.assertEqual(merged["price_claim_type"], "price_unknown_lead")
            self.assertFalse(merged["resolved_tariff"]["reference_eligible"])

    def test_condition_truth_table(self):
        self.assertTrue(ing.tariff_has_conditions_or_cost({"conditions": [""]}))
        for kind in ("TIME", "MINIMUM", "FLAT", "ENERGY", "PARKING_TIME"):
            for value in (0, "0,00001"):
                result = ing.tariff_has_conditions_or_cost({"components": [{"type": kind, "price": value}]})
                self.assertEqual(result, bool(value) and kind in ("TIME", "MINIMUM", "FLAT"))

    def test_malformed_duplicate_cannot_hide_or_interrupt_following_rows(self):
        for details in (1, "bad", [], {"components": 1}, {"components": "bad"}, {"components": [1]},
                        {"conditions": 1}, {"components": [{"type": [], "price": 1}]}):
            for pair in permutations([osm(), dict(osm(), tariff_details=details)]):
                with self.subTest(details=details, first="tariff_details" in pair[0]):
                    rows = ing.dedupe([*pair, dict(osm(), lat=LAT + 1, id="following")])
                    self.assertEqual(eligibility_by_id(rows), {pair[0]["id"]: False, "following": True})
                    again = roundtrip(next(r for r in rows if r["id"] != "following"))
                    self.assertFalse(again["resolved_tariff"]["reference_eligible"])
            for pair in permutations([osm(), dict(registry(), tariff_details=details)]):
                self.assertFalse(roundtrip(build(*pair))["resolved_tariff"]["reference_eligible"])

    def test_malformed_prices_and_containers_do_not_stop_the_next_station(self):
        for value in BAD_PRICES:
            bad = osm()
            bad["price_min"] = bad["charge_claim"]["price_min"] = value
            rows = ing.dedupe([bad, dict(osm(), lat=LAT + 1, id="next")])
            self.assertEqual(eligibility_by_id(rows), {bad["id"]: False, "next": True})
        for key in ("raw", "charge_claim", "charge_price_claims", "claim_conflict", "sources", "connectors"):
            with self.subTest(key=key):
                rows = ing.dedupe([{**osm(), key: 1}, dict(osm(), lat=LAT + 1, id="next")])
                self.assertEqual(eligibility_by_id(rows), {osm()["id"]: False, "next": True})


class ReconciliationTests(unittest.TestCase):
    def test_movem_cap_survives_either_station_identity_and_merge_stage(self):
        for other in (registry(), ocm(None, UsageCost="")):
            for power in (11, 22, 22.0001, 50):
                for pair in permutations([movem(), dict(other, max_power_kw=power)]):
                    with self.subTest(power=power, sources=[r["source"] for r in pair]):
                        cross, count = ing.merge_cross_source_duplicates(list(pair))
                        self.assertEqual(count, 1)
                        for row in (ing.dedupe(list(pair))[0], cross[0], build(*pair)):
                            if other["source"] != OCM:
                                self.assertEqual(row["source"], other["source"])
                            for result in (row, roundtrip(row)):
                                quote = result["resolved_tariff"]
                                self.assertEqual(quote, evaluate(result))
                                self.assertEqual((quote["url"], quote["price_min"]), (ing.RED_MOVEM_TARIFF_URL, .25))
                                self.assertEqual(quote["reference_eligible"], power <= 22)
                                self.assertEqual("unverified_regulation" in quote["reasons"], power > 22)

    def test_movem_needs_valid_station_and_saved_quote_power(self):
        clean = build(dict(registry(), max_power_kw=11), movem())
        self.assertTrue(is_eligible(clean))
        self.assertEqual(clean["charge_price_claims"][0]["max_power_kw"], 22)
        for key in ("station", "quote"):
            for value in (None, 0, 50, *BAD_PRICES):
                with self.subTest(key=key, value=value):
                    row = deepcopy(clean)
                    target = row if key == "station" else row["charge_price_claims"][0]
                    target["max_power_kw"] = value
                    for decision in (evaluate(row), roundtrip(row)["resolved_tariff"]):
                        self.assertFalse(decision["reference_eligible"])
                        self.assertIn("unverified_regulation", decision["reasons"])

    def test_repriced_listing_does_not_resurrect_its_earlier_price(self):
        row = ing.dedupe([osm(.39, charge=".39 €/kWh")])[0]
        row["raw"]["charge"] = ".23 €/kWh"
        row["price_min"] = .23
        row["charge_claim"] = dict(row["charge_claim"], price_min=.23)
        self.assertEqual(roundtrip(row)["resolved_tariff"], evaluate(row))

    def test_new_page_supersedes_preserved_simple_tariff(self):
        original, page, artifact = marker()
        row = ing.dedupe([original])[0]
        self.assertTrue(row["resolved_tariff"]["reference_eligible"])
        before = deepcopy(row)
        canarias.apply_detail(row, page, artifact, ing)
        overlay = canarias.overlay_payload({"records": [before]}, [row], ing)[0]["records"][0]
        for result in (row, roundtrip(row), build(row), overlay, roundtrip(overlay)):
            self.assertEqual(result["tariff_details"]["minimum_eur"], 2)
            self.assertEqual(result["price_min"], .38)
            self.assertFalse(result["resolved_tariff"]["reference_eligible"])
            self.assertEqual(evaluate(result), result["resolved_tariff"])

    def test_malformed_live_details_restrict_a_saved_claim(self):
        row = ing.dedupe([marker()[0]])[0]
        self.assertTrue(is_eligible(row))
        row["tariff_details"] = {"components": 1}
        self.assertFalse(is_eligible(row))
        self.assertFalse(build(row)["resolved_tariff"]["reference_eligible"])

    def test_duplicate_and_equal_price_claims_merge_reasons_monotonically(self):
        clean = osm()
        for bad in (osm(charge="1 €/kWh"), ocm(0, UsageCost="3,7kw", DateLastVerified=ing.now_iso())):
            conditional = osm(**{"fee:conditional": "yes"})
            for inputs in ([clean, bad], [registry(), clean, bad], [registry(), conditional, bad]):
                expected = sorted({reason for r in inputs if r["price_min"] == 0 for reason in evaluate(r)["reasons"]})
                self.assertTrue(expected)
                for group in permutations(inputs):
                    merged = build(*group)
                    self.assertEqual(len(merged["charge_price_claims"]), 1 if bad["source"] == OSM else 2)
                    for result in (merged, roundtrip(merged)):
                        self.assertFalse(result["resolved_tariff"]["reference_eligible"])
                        self.assertEqual(result["resolved_tariff"]["reasons"], expected)

    def test_winner_is_independent_of_discarded_connector_prices(self):
        low, high = reve(location(0)), osm(.39, charge="0,39 €/kWh")
        for pair in permutations([low, high]):
            row = build(*pair)
            self.assertEqual(row["connectors"][0]["raw"]["energy_prices"], [0])
            for result in (row, roundtrip(row)):
                quote = result["resolved_tariff"]
                self.assertEqual((quote["source"], quote["url"], quote["price_min"]), (OSM, high["source_url"], .39))
                self.assertTrue(quote["reference_eligible"])
                self.assertEqual(result["charge_claim"], high["charge_claim"])
                self.assertEqual(quote, evaluate(result))

    def test_foreign_primary_keeps_exact_evidence_only(self):
        row = build(registry(), osm())
        self.assertNotEqual(row["source"], OSM)
        self.assertTrue(roundtrip(row)["resolved_tariff"]["reference_eligible"])
        row["charge_claim"] = dict(row["charge_claim"], url="https://www.openstreetmap.org/node/445")
        self.assertFalse(is_eligible(row))
        self.assertFalse(build(row)["resolved_tariff"]["reference_eligible"])

    def test_wrong_projected_identity_cannot_borrow_valid_evidence(self):
        for clean, urls in (
            (osm(), ["https://openstreetmap.org/" + suffix for suffix in
                     ("node/445", "way/444", "relation/444", "node/0", "node/444/extra")]),
            (ocm(), ["https://map.openchargemap.io/?id=444", "https://openchargemap.org/?id=0",
                     "https://openchargemap.org/", "https://openchargemap.org/?id=445&id=445",
                     "https://openchargemap.io/?id=445&id=999", "https://openchargemap.org/site/poi/details/999?id=445",
                     "https://openchargemap.io.example.org/?id=445", "https://[bad"]),
        ):
            self.assertTrue(is_eligible(clean))
            for url in urls:
                for row in (deepcopy(clean), ing.dedupe([clean])[0]):
                    with self.subTest(url=url, saved="charge_price_claims" in row):
                        row["charge_claim"] = dict(row["charge_claim"], url=url)
                        self.assertFalse(is_eligible(row))
                        self.assertFalse(roundtrip(row)["resolved_tariff"]["reference_eligible"])
            wrong_price = deepcopy(clean)
            wrong_price["charge_claim"]["price_min"] = .24
            self.assertFalse(is_eligible(wrong_price))
            for value in (0, True, 444.0, -1, []):
                bad = deepcopy(clean)
                bad["raw"]["osm_id" if clean["source"] == OSM else "ID"] = value
                self.assertFalse(is_eligible(bad))
        equivalent = ocm()
        equivalent["charge_claim"]["url"] = "https://openchargemap.org/site/poi/details/445"
        self.assertTrue(is_eligible(equivalent))


class StructuredSourceTests(unittest.TestCase):
    def test_conditional_access_outlives_the_osm_price(self):
        for value, reason in (("no @ (22:00-08:00)", "restricted_access"), (False, "malformed_evidence"),
                              ([], "malformed_evidence")):
            for price in (0, None):
                conditional = osm(price, fee="no" if price == 0 else "", **{"access:conditional": value})
                for winner in (ocm(), reve(location())):
                    for offset in (0, .000126):
                        for pair in permutations([winner, dict(conditional, lat=LAT + offset)]):
                            with self.subTest(value=value, price=price, winner=winner["source"], offset=offset):
                                row = build(*pair)
                                for result in (row, roundtrip(row)):
                                    self.assertEqual(result["charge_claim"], winner["charge_claim"])
                                    self.assertIn(reason, result["site_access_restrictions"])
                                    self.assertFalse(result["resolved_tariff"]["reference_eligible"])
                                    self.assertEqual(result["resolved_tariff"], evaluate(result))

    def test_access_containers_fail_closed_without_rejecting_stored_ocm_titles(self):
        for usage in (None, "Public", {"ID": 1}):
            self.assertTrue(is_eligible(roundtrip(ocm(UsageType=usage, StatusType={"ID": 50}))))
        self.assertTrue(is_eligible(ocm(StatusType=None)))
        for field in ("UsageType", "StatusType", "parking_restrictions", "access_restrictions", "evses"):
            for value in (True, 1, [1]):
                with self.subTest(field=field, value=value):
                    row = ocm(**{field: value})
                    for result in (evaluate(row), roundtrip(row)["resolved_tariff"]):
                        self.assertFalse(result["reference_eligible"])
                        self.assertIn("malformed_evidence", result["reasons"])
        self.assertFalse(is_eligible(ocm(StatusType="Operational")))

    def test_ocpi_bounds_dates_and_component_terms(self):
        cases = [
            ("min_price", {"excl_vat": 2.0, "incl_vat": 2.42}, "has_additional_cost"),
            ("min_price", {"excl_vat": 0, "incl_vat": .01}, "has_additional_cost"),
            ("max_price", {"excl_vat": 2}, "has_additional_cost"),
            ("max_price", {"incl_vat": 0}, "has_restrictions"),
            ("start_date_time", "2030-01-01T00:00:00Z", "has_restrictions"),
            ("end_date_time", "2020-01-01T00:00:00Z", "has_restrictions"),
            ("start_date_time", False, "malformed"), ("end_date_time", [], "malformed"),
            ("min_price", {"incl_vat": "0,0"}, "malformed"), ("vat", "1,5", "malformed"),
            ("vat", 101, "malformed"), ("step_size", 0, "malformed"),
            ("step_size", 1.5, "malformed"), ("step_size", "1", "malformed"),
        ]
        bad_bounds = [False, 1, [], {}, {"unknown": 0}, {"excl_vat": None}]
        bad_bounds.extend({"incl_vat": value} for value in BAD_PRICES)
        cases.extend((key, v, "malformed") for key in ("min_price", "max_price") for v in bad_bounds)
        cases.extend((key, v, "malformed") for key in ("vat", "step_size") for v in BAD_PRICES)
        for price in (0., .23):
            for key, value, reason in cases:
                with self.subTest(price=price, key=key, value=value):
                    item = location(price)
                    tariff = item["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]
                    target = tariff["elements"][0]["price_components"][0] if key in ("vat", "step_size") else tariff
                    target[key] = value
                    parsed = reve(item)
                    for decision in (evaluate(parsed), roundtrip(parsed)["resolved_tariff"]):
                        self.assertEqual(decision["price_min"], price)
                        self.assertFalse(decision["reference_eligible"])
                        self.assertIn(reason, decision["reasons"])

    def test_ocpi_zero_minimum_and_valid_component_metadata(self):
        for price in (0., .23):
            item = location(price)
            tariff = item["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]
            tariff.update(min_price={"excl_vat": 0, "incl_vat": 0}, max_price=None, start_date_time="", end_date_time=None)
            tariff["elements"][0]["price_components"][0].update(vat=21, step_size=1)
            row = reve(item)
            self.assertTrue(is_eligible(row))
            self.assertTrue(roundtrip(row)["resolved_tariff"]["reference_eligible"])

    def test_ocpi_minimum_on_another_evse_is_not_lost(self):
        row = location(0)
        clean = row["evses"][0]
        other = deepcopy(clean)
        other["connectors"][0]["tariffs"][0]["tariff"]["min_price"] = {"incl_vat": 2.42}
        for pair in permutations([clean, other]):
            result = roundtrip(reve(dict(row, evses=list(pair))))
            self.assertEqual(result["price_min"], 0)
            self.assertIn("has_additional_cost", result["resolved_tariff"]["reasons"])

    def test_ocpi_summary_must_cover_terms_and_cannot_contradict_them(self):
        for change in (None, {"min_price": {"excl_vat": 2}}, {"max_price": {"incl_vat": 0}},
                       {"end_date_time": "2020-01-01T00:00:00Z"}, {"vat": True}, {"step_size": 0}):
            with self.subTest(change=change):
                row = roundtrip(reve(location()))
                summary = row["raw"]["ocpi_tariff_summary"]
                if change is None:
                    summary.pop("schema_version", None)
                else:
                    summary.update(change)
                self.assertFalse(is_eligible(row))
                self.assertFalse(roundtrip(row)["resolved_tariff"]["reference_eligible"])

    def assert_restricted(self, row):
        for inputs in ([row], [osm(), row], [row, osm()]):
            merged = ing.dedupe(inputs)[0]
            for result in (merged, roundtrip(merged)):
                self.assertTrue(result["site_access_restrictions"])
                self.assertFalse(result["resolved_tariff"]["reference_eligible"])
                self.assertEqual(evaluate(result), result["resolved_tariff"])

    def test_only_complete_eur_energy_quotes(self):
        for text in ("0,23 €/kWh", "EUR 0.23/kWh", "0.23 EUR per kWh", "€0.23/kWh"):
            for row in (ocm(UsageCost=text), osm(.23, charge=text)):
                self.assertTrue(is_eligible(row), text)
        for text in ("3,7kw", "0.23 €/kW", "0.23 €/kWp", "0.23 €/h", "0.23 €/min", "0.23 €/session",
                     "0.23 USD/kWh", "0.23 €/kWh USD", "0.23/kWh", "0.23 €/kWh + 1 €/session",
                     "0.23 €/kWh; 0.10 €/min", *[sign + "0.23 €/kWh" for sign in "-−–—"]):
            for row in (ocm(UsageCost=text), osm(.23, charge=text)):
                self.assertFalse(is_eligible(row), text)
        for row in (osm(charge="0.23 EUR/kWh"), osm(.23, note="0.23 EUR/kWh"), osm(fee="yes", charge="0 €/kWh"),
                    osm(**{"fee:conditional": "yes @ (Mo-Fr)"})):
            self.assertFalse(is_eligible(row))
        self.assertTrue(is_eligible(ocm(0, UsageCost="Free")))

    def test_access_and_status_keys_are_independent(self):
        for access in ("private;customers", "yes;private", ["private"]):
            self.assert_restricted(osm(access=access))
        self.assert_restricted(osm(access="yes", **{"access:charging_station": "customers"}))
        self.assert_restricted(station("Feníe Energía public map (Gratuitos)", "https://example.org/a", None,
                                       {"propiedad": 2, "ownership_code": 1}))
        for fields in ({"UsageTypeID": 1, "UsageType": {"ID": 2}}, {"UsageTypeID": 2, "UsageType": {"ID": 1}},
                       {"StatusTypeID": 50, "StatusType": {"ID": 100}},
                       {"StatusTypeID": 100, "StatusType": {"ID": 50}},
                       {"IsOperational": False, "StatusType": {"IsOperational": True}},
                       {"IsOperational": True, "StatusType": {"IsOperational": False}}):
            self.assert_restricted(ocm(**fields))

    def test_ocm_adapter_preserves_conflicting_structured_fields(self):
        poi = {"ID": 445, "UsageCost": "0.23 €/kWh", "UsageTypeID": 1, "UsageType": {"Title": "Public", "ID": 2},
               "StatusTypeID": 50, "StatusType": {"Title": "Operational", "IsOperational": False},
               "AddressInfo": {"Title": "Estación Gran Plaza", "Latitude": LAT, "Longitude": LON},
               "Connections": [{"ConnectionType": {"Title": "Type 2"}, "PowerKW": 22}]}
        rows = []
        with patch.object(ing, "cached_fetch", return_value=None), \
                patch("gzip.open", return_value=io.StringIO(json.dumps(poi))):
            ing.source_openchargemap(rows)
        self.assert_restricted(rows[0])

    def test_ocpi_union_includes_every_access_key_and_evse(self):
        self.assertTrue(is_eligible(reve(dict(location(), access="PUBLIC"))))
        for key in ("access", "access_type", "access_restriction", "access_restrictions"):
            for public in ("PUBLIC", ""):
                row = dict(location(), access="PUBLIC", access_type=public)
                row[key] = "PRIVATE"
                parsed = reve(row)
                self.assert_restricted(parsed)
                paid = osm(.39, charge=".39 €/kWh")
                for pair in permutations([paid, dict(parsed, lat=LAT + .000126)]):
                    merged = roundtrip(build(*pair))
                    self.assertEqual(merged["charge_claim"], paid["charge_claim"])
                    self.assertTrue(merged["site_access_restrictions"])
                    self.assertFalse(is_eligible(merged))
        row = location()
        clean = dict(row["evses"][0], parking_restrictions=["EV_ONLY", "PLUGGED"])
        self.assertTrue(is_eligible(reve(dict(row, evses=[clean]))))
        private = dict(clean, parking_restrictions=["EV_ONLY", "CUSTOMERS"])
        for pair in permutations([clean, private]):
            self.assert_restricted(reve(dict(row, evses=list(pair))))

    def test_ocpi_tariff_components_and_restrictions(self):
        for kind in ("TIME", "PARKING_TIME", "FLAT"):
            for cost in (0., .00001):
                row = location()
                tariff = row["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]
                tariff["elements"][0]["price_components"].append({"type": kind, "price": cost})
                self.assertEqual(is_eligible(reve(row)), cost == 0)
        for change in ("element", "tariff", "currency", "type", "tariff_types", "two_prices"):
            row = location()
            other = deepcopy(row["evses"][0])
            tariff = other["connectors"][0]["tariffs"][0]["tariff"]
            if change in ("element", "tariff"):
                (tariff if change == "tariff" else tariff["elements"][0])["restrictions"] = {"start_time": "12:00"}
            elif change == "currency":
                tariff["currency"] = "USD"
            elif change == "two_prices":
                tariff["elements"][0]["price_components"].append({"type": "ENERGY", "price": .39})
            elif change == "tariff_types":
                row["tariff_types"] = ["PROFILE_GREEN"]
            else:
                tariff["type"] = "PROFILE_GREEN"
            for pair in permutations([row["evses"][0], other]):
                result = reve(dict(row, evses=list(pair)))
                self.assertEqual(result["price_min"], .23)
                self.assertFalse(is_eligible(result), change)

    def test_missing_corrupt_and_contradictory_ocpi_summaries(self):
        for bad in (None, {"has_non_eur_currency": True}, *({"energy_prices": [.23, x]} for x in BAD_PRICES)):
            row = ing.dedupe([reve(location())])[0]
            self.assertTrue(is_eligible(row))
            if bad is None:
                del row["raw"]["ocpi_tariff_summary"]
            else:
                row["raw"]["ocpi_tariff_summary"].update(bad)
            self.assertFalse(is_eligible(row))
            self.assertFalse(roundtrip(row)["resolved_tariff"]["reference_eligible"])

    def test_bad_ocpi_rows_do_not_stop_the_page(self):
        rows = [location(value) for value in BAD_PRICES]
        for key in ("tariffs", "tariff", "elements", "price_components"):
            item = location()
            connector = item["evses"][0]["connectors"][0]
            wrapper = connector["tariffs"][0]
            tariff = wrapper["tariff"]
            target = {"tariffs": connector, "tariff": wrapper, "elements": tariff,
                      "price_components": tariff["elements"][0]}[key]
            target[key] = 1
            rows.append(item)
        result = ing.parse_mapareve_public_pages([{"data": [*rows, location()]}])
        self.assertEqual(len(result), len(rows) + 1)
        self.assertEqual([is_eligible(r) for r in result], [False] * len(rows) + [True])

    def test_all_valencia_sockets_contribute_before_sampling(self):
        for count in (4, 5, 8, 15):
            clean = [{}] * (count - 1)
            self.assertTrue(is_eligible(valencia(*clean, {"observacio": "Disponible"})))
            for bad in ({"precio__iv": "0,19 €/kWp"}, {"precio__iv": "0,29 €/kWh"},
                        {"observacio": "No disponible"}, {"observacio": "Carga lenta nocturna"},
                        {"observacio": "Carga depende de la disponibilidad del sol"}):
                first, last = valencia(bad, *clean), valencia(*clean, bad)
                self.assertEqual(first["raw"]["valencia_tariff_summary"], last["raw"]["valencia_tariff_summary"])
                self.assertEqual(len(last["raw"]["items"]), 3)
                for row in (first, last):
                    self.assertFalse(is_eligible(row))
                    self.assertFalse(roundtrip(row)["resolved_tariff"]["reference_eligible"])

    def test_a_legacy_valencia_sample_is_never_complete_evidence(self):
        row = valencia({}, {}, {}, {"observacio": "No disponible"})
        row["raw"].pop("valencia_tariff_summary", None)
        self.assertEqual(len(row["raw"]["items"]), 3)
        for result in (evaluate(row), roundtrip(row)["resolved_tariff"]):
            self.assertFalse(result["reference_eligible"])
            self.assertIn("missing_valencia_tariff_summary", result["reasons"])


class CatalogueTests(unittest.TestCase):
    def test_committed_rows_agree_before_and_after_dedupe(self):
        rows = json.loads(ing.OUT.read_text())["records"]
        direct = {r["id"]: evaluate(r) for r in rows}
        self.assertEqual(len(direct), 162)
        self.assertEqual({r["id"]: r["resolved_tariff"] for r in ing.dedupe(rows)}, direct)
        eligible = [r for r in rows if direct[r["id"]]["reference_eligible"]]
        self.assertEqual(Counter((r["charge_claim"]["source"], r["price_min"]) for r in eligible),
                         {(OSM, 0): 90, ("Red MOVEM official public-price regulation", .25): 4})
        self.assertTrue(all(r["raw"]["fee"] == "no" for r in eligible if r["price_min"] == 0))
        excluded = ["unpriced" if r["price_min"] is None else r["source"] for r in rows
                    if not direct[r["id"]]["reference_eligible"]]
        self.assertEqual(Counter(excluded), {"unpriced": 54, "València OpenData": 12, "Barcelona Endolla open data": 2})

    def test_retained_evidence_does_not_change_listed_responses(self):
        meta = json.loads(ing.OUT.read_text())
        before = offline_responses(meta)
        retained = dict(osm(), id="gone", resolved_tariff={"reference_eligible": True})
        self.assertEqual(before, offline_responses(dict(meta, retained_records=[retained])))
        self.assertEqual(before["detail"][0], 200)
        self.assertEqual(before["intelligence"]["pagination"]["matched"], 162)
        for key in ("overview", "nearby"):
            self.assertTrue(before[key][1]["leads"])
        self.assertTrue(before["mcp"]["structured"]["chargers"])
        self.assertTrue(before["matrix"]["locations"])


def offline_responses(meta):
    """Make complete API outputs comparable across builds, including order and prices."""
    import agent_mcp
    import server
    from scripts import source_matrix

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 1, 12, tzinfo=timezone.utc).astimezone(tz)

    snapshot = "a" * 64
    empty = {"stations": [], "raw_count": 0, "cache": {}, "errors": []}
    here = {"lat": 39.47, "lon": -.37, "radius_km": 10}
    params = {k: [str(v)] for k, v in here.items()}
    with (patch.object(server, "datetime", Clock), patch("time.perf_counter", return_value=0),
          patch("time.time", return_value=Clock.now(timezone.utc).timestamp()),
          patch.object(server, "catalogue_detail_snapshot", return_value=snapshot),
          patch.object(server, "load_intelligence_meta", return_value=meta),
          patch.object(server, "_INTEL_ENRICHED", {}), patch.object(server, "CACHE", {}),
          patch.object(server, "fetch_mapareve", return_value=empty),
          patch.object(server, "fetch_gaia_live", return_value=empty),
          patch.object(server, "fetch_public_live", return_value={"stations": [], "feeds": {}}),
          patch.object(server, "ELECTROMAPS_DIRECT_ENABLED", False)):
        return {
            "overview": server.overview_response({}, 5., False),
            "intelligence": server.intelligence_response({}),
            "detail": server.station_detail_response({"id": [meta["records"][0]["id"]], "snapshot": [snapshot]}),
            "nearby": server.live_response(dict(params, include_leads=["true"])),
            "mcp": agent_mcp.find_chargers(here, server),
            "matrix": source_matrix.build_matrix(meta, server.SPAIN_BBOX, now=Clock.now(timezone.utc)),
        }
