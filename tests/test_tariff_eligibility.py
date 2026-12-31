"""Two-layer site-access and tariff-provenance tests across Spain adapters, merges, and serving parity."""
from __future__ import annotations

import copy
import gzip
from importlib import import_module
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "tests")]

import agent_mcp
import canarias_enrichment as enrichment
import ingest_sources as ing
import server
import source_matrix
from canarias_details import parse_canarias_detail
from tariff_eligibility import (
    eligibility_by_source,
    reference_prices,
    resolved_tariff,
    site_restrictions,
)
from test_dgt_nap_ingest import FIXTURE
from test_ingest_tariff_conflicts import CANARIAS, REVE, record
from test_tenerife_sources import reve_pages, reve_row

CANARIAS_FIXTURES = Path(__file__).parent / "fixtures" / "canarias_details"
OFFSET_14M = 0.00013  # ~14.4 m north at Spain latitudes -> cross-source merge (not exact dedupe)


def osm(node_id=17, *, lat=39.47, lon=-0.37, **tags):
    node = {
        "type": "node",
        "id": node_id,
        "lat": lat,
        "lon": lon,
        "tags": {"amenity": "charging_station", "socket:type2": "1", **tags},
    }
    rows = []
    with patch.object(ing, "spain_tiles", return_value=[(39, -1, 40, 0)]), \
            patch.object(ing, "osm_fetch_box", return_value=([(node, None)], [])):
        ing.source_osm(rows)
    return rows[0]


def ocm(
    poi_id,
    cost,
    usage="Public",
    *,
    lat=39.47,
    lon=-0.37,
    name="Test",
    usage_extra=None,
    status_type=None,
    status_type_id=None,
):
    usage_obj = {"Title": usage, **(usage_extra or {})} if isinstance(usage, str) else usage
    poi = {
        "ID": poi_id,
        "UsageCost": cost,
        "UsageType": usage_obj,
        "AddressInfo": {"Title": name, "Latitude": lat, "Longitude": lon},
        "Connections": [{"ConnectionType": {"Title": "Type 2"}, "PowerKW": 22}],
    }
    if status_type is not None:
        poi["StatusType"] = status_type
    if status_type_id is not None:
        poi["StatusTypeID"] = status_type_id
    rows = []
    with tempfile.TemporaryDirectory() as cache, patch.object(ing, "CACHE", Path(cache)), \
            patch.object(ing, "cached_fetch", return_value=None):
        with gzip.open(ing.CACHE / "ocm_poi.json.gz", "wt", encoding="utf-8") as file:
            file.write(json.dumps(poi) + "\n")
        ing.source_openchargemap(rows)
    return rows[0]


def municipal(*sockets, lat=39.47, lon=-0.37):
    features = [
        {
            "geometry": {"x": lon, "y": lat},
            "attributes": {"emplazamie": "Test", "precio__iv": "0,19 €/kWh", **socket},
        }
        for socket in sockets
    ]
    rows = []
    with patch.object(ing, "cached_fetch", return_value=json.dumps({"features": features}).encode()):
        ing.source_valencia_municipal(rows)
    return rows[0]


def merge(*rows):
    merged, _ = ing.merge_cross_source_duplicates(ing.dedupe([copy.deepcopy(r) for r in rows]))
    only, = merged
    return json.loads(json.dumps(only, allow_nan=False))


def component(price, **extra):
    return {"type": "ENERGY", "price": price, **extra}


def reve(ac, dc=None, *, lat=39.47, lon=-0.37, name="Test", address=None, **restrictions):
    row = reve_row("a", name, lat, lon, [component(ac)])
    if address is not None:
        row["address"] = address
    connectors = row["evses"][0]["connectors"]
    if dc is not None:
        other = reve_row(
            "b", name, lat, lon, [component(dc)],
            power_watts=50000, standard="IEC_62196_T2_COMBO",
        )
        connectors.extend(other["evses"][0]["connectors"])
    connectors[0]["tariffs"][0]["tariff"]["elements"][0]["restrictions"] = restrictions
    return row


def parse(row):
    return ing.parse_mapareve_public_pages(reve_pages([row]))[0]


def canarias_enriched(code="p61008", *, lat=28.05, lon=-16.71, stale=False, access_text=None, description_text=None):
    url = f"https://canariasterecarga.com/es/{code}/"
    detail = parse_canarias_detail((CANARIAS_FIXTURES / f"{code}.html").read_text(encoding="utf-8"), url)
    if access_text is not None:
        detail["access"] = access_text
    if description_text is not None:
        detail["description"] = description_text
    rows = []
    ing.add_record(
        rows,
        source=enrichment.SOURCE,
        source_url=url,
        name=detail["station_name"],
        address=detail["address"],
        lat=lat,
        lon=lon,
        price_min=.5 if stale else 0,
        connector_labels=[],
        reliability="directory-page",
        raw={"source_map_id": "4", "source_record_id": "42"},
        source_artifact=ing.FetchArtifact(b"", url, "map.json", "2026-10-18T00:00:00Z", 0, True, False, False),
    )
    artifact = ing.FetchArtifact(
        b"", url, "detail.html",
        "2000-01-01T00:00:00Z" if stale else "2026-10-19T00:00:00Z",
        999999 if stale else 0, stale, stale, stale,
    )
    enrichment.apply_detail(rows[0], detail, artifact, ing)
    return rows[0]


class CrossSourceSiteAccessLayerTests(unittest.TestCase):
    """Layer 1: physical access restrictions from ANY source survive cross-source tariff replacement."""

    def test_osm_physical_restrictions_block_mapareve_price_in_both_orders_distances_and_repeated_merges(self):
        same_site = {"name": "C.C. Mencey Bencomo", "addr:street": "Calle Valois", "addr:housenumber": "1"}
        restricted_cases = [
            ("access_private_unpriced", {"access": "private"}),
            ("access_customers_unpriced", {"access": "customers"}),
            ("motorcar_private_unpriced", {"motorcar": "private"}),
            ("access_private_priced_lower", {**same_site, "access": "private", "charge": "0.20 €/kWh"}),
            ("access_customers_priced_lower", {**same_site, "access": "customers", "charge": "0.20 €/kWh"}),
            ("motorcar_private_priced_lower", {**same_site, "motorcar": "private", "charge": "0.20 €/kWh"}),
            ("access_private_free", {**same_site, "access": "private", "fee": "no"}),
            ("motorcar_private_free", {**same_site, "motorcar": "private", "fee": "no"}),
            ("auth_membership_only", {"authentication:membership_card": "only"}),
            ("access_conditional", {"access:conditional": "no @ (22:00-06:00)"}),
            ("note_huespedes", {"note": "Solo huéspedes del hotel"}),
            ("note_acceso_restringido", {"description": "Acceso restringido a trabajadores"}),
        ]
        for label, osm_tags in restricted_cases:
            for offset in (0.0, OFFSET_14M):
                for reverse in (False, True):
                    with self.subTest(case=label, offset=offset, reverse=reverse):
                        osm_row = osm(17, lat=39.47, lon=-0.37, **osm_tags)
                        reve_station = parse(reve(
                            .39, lat=39.47 + offset, lon=-0.37,
                            name="C.C. Mencey Bencomo", address="Calle Valois 1",
                        ))
                        pair = [reve_station, osm_row] if reverse else [osm_row, reve_station]
                        station = merge(*pair)
                        serialized = json.loads(json.dumps(station, allow_nan=False))
                        repeated = merge(serialized)
                        for candidate in (station, serialized, repeated):
                            self.assertEqual(candidate["price_min"], .39)
                            self.assertEqual(candidate["charge_claim"]["source"], REVE[0])
                            self.assertTrue(site_restrictions(candidate))
                            self.assertEqual(reference_prices(candidate), [])
                            self.assertEqual(eligibility_by_source([candidate]), {
                                REVE[0]: {
                                    "stations": 1,
                                    "eligible_stations": 0,
                                    "excluded_stations": 1,
                                    "tariffs": {"conditional": 1},
                                },
                            })

    def test_osm_public_merged_with_mapareve_stays_eligible_in_both_orders_distances_and_repeated_merges(self):
        same_site = {"name": "C.C. Mencey Bencomo", "addr:street": "Calle Valois", "addr:housenumber": "1"}
        for osm_tags in (
            {"access": "yes"},
            {"access": "public", "motorcar": "yes", "authentication:membership_card": "yes"},
            {"access": "yes", "note": "22 kW public street charger"},
            # Tariff-only OSM condition (Layer 2) does not poison MapaREVE's winning quote.
            {**same_site, "access": "yes", "charge": "0.20 €/kWh", "note": "Tarifa valle"},
        ):
            for offset in (0.0, OFFSET_14M):
                for reverse in (False, True):
                    with self.subTest(tags=osm_tags, offset=offset, reverse=reverse):
                        osm_row = osm(17, lat=39.47, lon=-0.37, **osm_tags)
                        reve_station = parse(reve(
                            .39, lat=39.47 + offset, lon=-0.37,
                            name="C.C. Mencey Bencomo", address="Calle Valois 1",
                        ))
                        pair = [reve_station, osm_row] if reverse else [osm_row, reve_station]
                        station = merge(*pair)
                        repeated = merge(json.loads(json.dumps(station, allow_nan=False)))
                        for candidate in (station, repeated):
                            self.assertEqual(site_restrictions(candidate), {})
                            self.assertEqual(reference_prices(candidate), [.39])
                            self.assertEqual(eligibility_by_source([candidate]), {
                                REVE[0]: {
                                    "stations": 1,
                                    "eligible_stations": 1,
                                    "excluded_stations": 0,
                                    "tariffs": {"eligible": 1},
                                },
                            })

    def test_osm_physical_restriction_blocks_all_rates_on_mixed_mapareve_station(self):
        osm_row = osm(17, access="private")
        reve_station = parse(reve(.21, .45, min_kwh=20))
        station = merge(osm_row, reve_station)
        self.assertEqual(reference_prices(station), [])
        self.assertEqual(eligibility_by_source([station]), {
            REVE[0]: {
                "stations": 1,
                "eligible_stations": 0,
                "excluded_stations": 1,
                "tariffs": {"conditional": 2},
            },
        })

    def test_semicolon_osm_access_tags_blocked_with_raw_and_in_legacy_evidence_without_raw(self):
        for access_value in ("yes;private", "yes; customers", "public;employees", "yes;permit"):
            with self.subTest(access=access_value):
                osm_row = osm(17, charge="0.39 €/kWh", access=access_value)
                merged = merge(osm_row)
                self.assertEqual(reference_prices(merged), [])
                # Legacy row without raw, site_restrictions, or resolved_tariff.
                legacy = copy.deepcopy(merged)
                for key in ("raw", "site_restrictions", "resolved_tariff", "charge_price_claims"):
                    legacy.pop(key, None)
                legacy["access"] = {"level": "public", "label": "Public", "note": "Legacy"}
                legacy["access_claim"] = {"level": "public", "private_or_restricted": False}
                self.assertTrue(site_restrictions(legacy))
                self.assertEqual(reference_prices(legacy), [])

                # Also when OSM semicolon access merged with MapaREVE €0.39 on a legacy row.
                cross = merge(osm(18, access=access_value), parse(reve(.39)))
                for key in ("raw", "site_restrictions", "resolved_tariff", "charge_price_claims"):
                    cross.pop(key, None)
                cross["access"] = {"level": "unknown", "label": "Unknown", "note": "Legacy"}
                cross["access_claim"] = {"level": "unknown", "private_or_restricted": False}
                self.assertTrue(site_restrictions(cross))
                self.assertEqual(reference_prices(cross), [])

    def test_legacy_ocm_restricted_secondary_blocks_non_restricted_primary_and_winning_claim(self):
        for usage in (
            "Privately Owned - Notice Required",
            "Public - Notice Required",
            "Private - For Staff, Visitors or Customers",
            "Public - Membership Required",
        ):
            for ocm_cost in ("", "0.20 €/kWh", "0.49 €/kWh"):
                with self.subTest(usage=usage, ocm_cost=ocm_cost):
                    primary = parse(reve(.39, name="Test"))
                    secondary = ocm(202, ocm_cost, usage=usage, name="Test")
                    merged = merge(primary, secondary)
                    self.assertEqual(reference_prices(merged), [])
                    self.assertEqual(eligibility_by_source([merged])[merged["charge_claim"]["source"]]["eligible_stations"], 0)

                    # Simulate a legacy merged row where the non-restricted primary won
                    # access/raw before site_restrictions or resolved_tariff existed.
                    legacy = copy.deepcopy(merged)
                    for key in ("site_restrictions", "resolved_tariff", "charge_price_claims"):
                        legacy.pop(key, None)
                    legacy["access"] = {"level": "public", "label": "Public", "note": "Primary won access"}
                    legacy["access_claim"] = {"level": "public", "private_or_restricted": False}
                    self.assertTrue(site_restrictions(legacy))
                    self.assertEqual(reference_prices(legacy), [])
                    self.assertEqual(reference_prices(merge(legacy)), [])

        # Control: unrestricted OCM usage types stay eligible.
        for usage in ("Public", "Public - Pay At Location"):
            with self.subTest(public_usage=usage):
                merged = merge(parse(reve(.39, name="Test")), ocm(203, "0.39 €/kWh", usage=usage, name="Test"))
                self.assertEqual(site_restrictions(merged), {})
                self.assertEqual(reference_prices(merged), [.39])

    def test_canarias_direct_merge_and_overlay_payload_are_symmetrical(self):
        scenarios = [
            ("detail_access_solo_clientes", "p61008", "Solo clientes del centro", None, False, []),
            ("detail_access_acceso_restringido", "p61008", "Acceso restringido", None, False, []),
            ("detail_description_huespedes", "p61008", "", "Uso exclusivo para huéspedes del hotel", False, []),
            ("detail_description_privado", "p61008", "", "Parking privado empleados", False, []),
            ("detail_tariff_minimum_eur", "p00246", None, None, False, []),
            ("detail_tariff_hourly_first_free", "p53018", None, None, False, []),
            ("detail_unconditional_free_public", "p61008", "", "", False, [.5]),
            ("detail_unpriced_call_for_info_public", "p00275", "", "", False, [.5]),
            ("detail_stale_tariff_does_not_block", "p00246", "", "", True, [.5]),
            ("detail_stale_with_restricted_access_still_blocks", "p00246", "Solo clientes", "", True, []),
        ]
        for label, code, access_text, desc_text, stale, expected in scenarios:
            with self.subTest(scenario=label):
                fresh = canarias_enriched(
                    code, stale=stale, access_text=access_text, description_text=desc_text,
                )
                primary = parse(reve(.5, lat=28.05, lon=-16.71, name=fresh["name"]))
                primary["address"] = fresh["address"]
                primary["reliability"] = "official-cheap"  # Ensures primary wins base over Canarias.

                # Path 1: direct merge (dedupe -> merge_source_details -> merge_cross_source_duplicates).
                with patch("scripts.canarias_details.page_identity_matches", return_value=(True, "same_site")):
                    direct = merge(primary, fresh)
                    direct_repeated = merge(direct)

                # Path 2: scoped overlay (canarias_enrichment.overlay_payload).
                baseline_row = copy.deepcopy(primary)
                baseline_row["merged_ids"] = [fresh["id"]]
                baseline_row["sources"] = [*baseline_row["sources"], copy.deepcopy(fresh["sources"][0])]
                baseline_row["sources"][-1]["evidence"] = "Canarias te recarga public map marker."
                with patch("scripts.canarias_details.page_identity_matches", return_value=(True, "same_site")):
                    overlaid = enrichment.overlay_payload({"records": [baseline_row]}, [fresh], ing)[0]["records"][0]
                    overlaid_repeated = merge(overlaid)

                for path_name, row in (
                    ("direct", direct),
                    ("direct_repeated", direct_repeated),
                    ("overlay", overlaid),
                    ("overlay_repeated", overlaid_repeated),
                ):
                    self.assertEqual(reference_prices(row), expected, f"{label} ({path_name})")
                self.assertEqual(bool(site_restrictions(direct)), bool(site_restrictions(overlaid)), label)
                self.assertEqual(eligibility_by_source([direct]), eligibility_by_source([overlaid]), label)

    def test_ocpi_location_publish_false_and_restricted_parking_block_rates(self):
        private_row = reve(.39)
        private_row["publish"] = False
        self.assertEqual(reference_prices(merge(parse(private_row))), [])

        customer_parking = reve(.39)
        customer_parking["parking_restrictions"] = ["CUSTOMERS"]
        self.assertEqual(reference_prices(merge(parse(customer_parking))), [])

        ev_only = reve(.39)
        ev_only["parking_restrictions"] = ["EV_ONLY", "PLUGGED"]
        self.assertEqual(reference_prices(merge(parse(ev_only))), [.39])

    def test_url_host_matching_rejects_arbitrary_substring_in_path_or_spoofed_host(self):
        spoofed_osm = record(("Other directory", "https://example.test/openstreetmap.org/node/1"), .39)
        spoofed_osm["sources"] = [{
            "name": "Other directory",
            "url": "https://example.test/openstreetmap.org/node/1",
            "evidence": "Public site; access=private; operator=None",
        }]
        self.assertEqual(site_restrictions(spoofed_osm), {})
        real_osm = copy.deepcopy(spoofed_osm)
        real_osm["sources"][0]["url"] = "https://www.openstreetmap.org/node/1"
        self.assertEqual(site_restrictions(real_osm), {"access": "private"})

        spoofed_ocm = record(("Other directory", "https://evil-openchargemap.io.example/poi/1"), .39)
        spoofed_ocm["sources"] = [{
            "name": "Other directory",
            "url": "https://evil-openchargemap.io.example/poi/1",
            "evidence": "Usage: Privately Owned - Notice Required",
        }]
        self.assertEqual(site_restrictions(spoofed_ocm), {})
        real_ocm = copy.deepcopy(spoofed_ocm)
        real_ocm["sources"][0]["url"] = "https://map.openchargemap.io/?mode=details&id=1"
        self.assertEqual(site_restrictions(real_ocm), {"ocm_usage_type": "Privately Owned - Notice Required"})

    def test_canarias_overlay_unions_restrictions_across_all_identity_matched_markers(self):
        # P1 #1: two colocated Canarias markers (different record IDs & detail URLs)
        # mapped to one €0.50 MapaREVE recipient; second marker's page says "Solo clientes".
        public_marker = canarias_enriched("p61008", access_text="", description_text="")
        public_marker["raw"]["source_record_id"] = "101"
        public_marker["id"] = "canarias-marker-101"

        restricted_marker = canarias_enriched("p61008", access_text="Solo clientes", description_text="")
        restricted_marker["raw"]["source_record_id"] = "102"
        restricted_marker["id"] = "canarias-marker-102"
        restricted_marker["source_url"] = "https://canariasterecarga.com/es/p61009/"
        restricted_marker["sources"][0]["url"] = "https://canariasterecarga.com/es/p61009/"
        restricted_marker["raw"]["detail"]["source_url"] = "https://canariasterecarga.com/es/p61009/"
        restricted_marker["raw"]["detail"]["canonical_url"] = "https://canariasterecarga.com/es/p61009/"

        for order_name, pair in (
            ("public_first", [public_marker, restricted_marker]),
            ("restricted_first", [restricted_marker, public_marker]),
        ):
            with self.subTest(order=order_name):
                primary = parse(reve(.5, lat=28.05, lon=-16.71, name=public_marker["name"]))
                primary["address"] = public_marker["address"]
                primary["merged_ids"] = [public_marker["id"], restricted_marker["id"]]
                primary["sources"] = [
                    *primary["sources"],
                    copy.deepcopy(public_marker["sources"][0]),
                    copy.deepcopy(restricted_marker["sources"][0]),
                ]
                with patch("scripts.canarias_details.page_identity_matches", return_value=(True, "same_site")):
                    overlaid = enrichment.overlay_payload({"records": [primary]}, pair, ing)[0]["records"][0]
                repeated = merge(json.loads(json.dumps(overlaid, allow_nan=False)))
                for row in (overlaid, repeated):
                    self.assertTrue(site_restrictions(row), order_name)
                    self.assertEqual(reference_prices(row), [], order_name)
                    self.assertEqual(eligibility_by_source([row])[REVE[0]]["eligible_stations"], 0, order_name)

        # Unmatched wrong-site secondary marker must NOT contaminate a public primary marker.
        wrong_site = copy.deepcopy(restricted_marker)
        wrong_site["raw"]["detail"]["station_name"] = "Other Island Charger"
        primary = parse(reve(.5, lat=28.05, lon=-16.71, name=public_marker["name"]))
        primary["address"] = public_marker["address"]
        primary["merged_ids"] = [public_marker["id"], wrong_site["id"]]
        primary["sources"] = [*primary["sources"], copy.deepcopy(public_marker["sources"][0])]

        def selective_identity(_old, detail):
            return (detail.get("station_name") != "Other Island Charger", "same_site")

        details_mod = import_module(enrichment.parse_canarias_detail.__module__)
        with patch.object(details_mod, "page_identity_matches", side_effect=selective_identity):
            clean = enrichment.overlay_payload({"records": [primary]}, [public_marker, wrong_site], ing)[0]["records"][0]
        self.assertEqual(site_restrictions(clean), {})
        self.assertEqual(reference_prices(clean), [.5])

    def test_mapareve_evse_parking_restrictions_and_non_operational_statuses_block_rates(self):
        # P1 #2: OCPI EVSE-level parking_restrictions and non-operational EVSE statuses.
        for pr in (["CUSTOMERS"], ["DISABLED"], ["MOTORCYCLES"]):
            with self.subTest(evse_parking=pr):
                r = reve(.39)
                r["evses"][0]["parking_restrictions"] = pr
                station = merge(parse(r))
                repeated = merge(json.loads(json.dumps(station, allow_nan=False)))
                for row in (station, repeated):
                    self.assertTrue(site_restrictions(row))
                    self.assertEqual(reference_prices(row), [])
                    self.assertEqual(eligibility_by_source([row])[REVE[0]]["eligible_stations"], 0)

        for status in ("REMOVED", "INOPERATIVE", "OUTOFORDER"):
            with self.subTest(evse_status=status):
                r = reve(.39)
                r["evses"][0]["status"] = status
                station = merge(parse(r))
                repeated = merge(json.loads(json.dumps(station, allow_nan=False)))
                for row in (station, repeated):
                    self.assertTrue(site_restrictions(row))
                    self.assertEqual(reference_prices(row), [])
                    self.assertEqual(eligibility_by_source([row])[REVE[0]]["eligible_stations"], 0)

        # Multi-EVSE: all EVSEs non-operational blocks whole station; one broken/restricted EVSE
        # beside one public operational EVSE excludes only the broken/restricted EVSE's rate.
        both_broken = reve(.39)
        second_evse = copy.deepcopy(both_broken["evses"][0])
        second_evse["evse_id"] = "ES*REP*Ea*2"
        both_broken["evses"][0]["status"] = "OUTOFORDER"
        second_evse["status"] = "INOPERATIVE"
        both_broken["evses"].append(second_evse)
        self.assertEqual(reference_prices(merge(parse(both_broken))), [])

        mixed_status = reve(.19)
        public_evse = copy.deepcopy(reve(.45)["evses"][0])
        public_evse["evse_id"] = "ES*REP*Ea*2"
        mixed_status["evses"][0]["status"] = "OUTOFORDER"
        mixed_status["evses"].append(public_evse)
        self.assertEqual(reference_prices(merge(parse(mixed_status))), [.45])

        mixed_pr = reve(.19)
        mixed_pr["evses"][0]["parking_restrictions"] = ["CUSTOMERS"]
        mixed_pr["evses"].append(copy.deepcopy(public_evse))
        self.assertEqual(reference_prices(merge(parse(mixed_pr))), [.45])

        # Control: EV_ONLY / PLUGGED stay eligible.
        ev_only = reve(.39)
        ev_only["evses"][0]["parking_restrictions"] = ["EV_ONLY", "PLUGGED"]
        self.assertEqual(reference_prices(merge(parse(ev_only))), [.39])

    def test_ocm_access_key_restricted_usage_and_non_operational_statuses_excluded_across_merges(self):
        # P1 #3: structured OCM UsageType booleans/titles and StatusTypeID/IsOperational.
        cases = [
            ("access_key_required", {"usage": "Public", "usage_extra": {"IsAccessKeyRequired": True}}),
            ("membership_required_bool", {"usage": "Public", "usage_extra": {"IsMembershipRequired": True}}),
            ("usage_restricted", {"usage": "Restricted"}),
            ("usage_permit_holders", {"usage": "Permit holders only"}),
            ("status_is_operational_false", {"status_type": {"Title": "Temporarily Unavailable", "IsOperational": False}}),
            ("status_id_30", {"status_type_id": 30}),
            ("status_id_100", {"status_type_id": 100}),
            ("status_id_150", {"status_type_id": 150}),
            ("status_id_200", {"status_type_id": 200}),
            ("status_id_210", {"status_type_id": 210}),
        ]
        for label, ocm_kwargs in cases:
            for offset in (0.0, OFFSET_14M):
                for reverse in (False, True):
                    with self.subTest(case=label, offset=offset, reverse=reverse):
                        ocm_row = ocm(
                            301, "", lat=39.47, lon=-0.37, name="C.C. Mencey Bencomo", **ocm_kwargs,
                        )
                        reve_station = parse(reve(
                            .39, lat=39.47 + offset, lon=-0.37,
                            name="C.C. Mencey Bencomo", address="Calle Valois 1",
                        ))
                        pair = [reve_station, ocm_row] if reverse else [ocm_row, reve_station]
                        station = merge(*pair)
                        repeated = merge(json.loads(json.dumps(station, allow_nan=False)))
                        for row in (station, repeated):
                            self.assertTrue(site_restrictions(row))
                            self.assertEqual(reference_prices(row), [])
                            self.assertEqual(eligibility_by_source([row])[REVE[0]]["eligible_stations"], 0)

        # Control: operational public OCM without access-key requirement stays eligible.
        public_ocm = ocm(
            302, "0.39 €/kWh", usage="Public", usage_extra={"IsAccessKeyRequired": False},
            status_type={"Title": "Operational", "IsOperational": True}, status_type_id=50,
            name="C.C. Mencey Bencomo",
        )
        merged_public = merge(public_ocm, parse(reve(.39, name="C.C. Mencey Bencomo")))
        self.assertEqual(site_restrictions(merged_public), {})
        self.assertEqual(reference_prices(merged_public), [.39])

    def test_explicit_es_ca_en_physical_restrictions_and_tariff_alt_text_qualifiers(self):
        # P1 #4a: ES/CA/EN physical site restrictions across note/note:es/note:ca/description.
        for tag_key, text in (
            ("note:es", "Solo con permiso"),
            ("note:es", "Solo vehículos autorizados"),
            ("note", "Permit holders only"),
            ("note:ca", "Accés restringit"),
            ("description", "Aparcament privat"),
            ("note:ca", "Ús exclusiu per al personal autoritzat"),
        ):
            for offset in (0.0, OFFSET_14M):
                for reverse in (False, True):
                    with self.subTest(tag=tag_key, text=text, offset=offset, reverse=reverse):
                        osm_row = osm(17, lat=39.47, lon=-0.37, **{tag_key: text})
                        reve_station = parse(reve(.39, lat=39.47 + offset, lon=-0.37))
                        pair = [reve_station, osm_row] if reverse else [osm_row, reve_station]
                        station = merge(*pair)
                        repeated = merge(json.loads(json.dumps(station, allow_nan=False)))
                        for row in (station, repeated):
                            self.assertTrue(site_restrictions(row))
                            self.assertEqual(reference_prices(row), [])
                            self.assertEqual(eligibility_by_source([row])[REVE[0]]["eligible_stations"], 0)

        # P1 #4b: conditional/fee qualifiers in OCPI tariff_alt_text exclude €0.19 AC while keeping €0.46 DC.
        for alt_text in (
            "Válida los domingos",
            "Tarifa de lunes a viernes",
            "Weekends",
            "0.19 €/kWh + 1 €/sesión",
            "0.19 €/kWh + 1 €/h",
        ):
            with self.subTest(alt_text=alt_text):
                row = reve(.19, .46)
                row["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["tariff_alt_text"] = [
                    {"language": "es", "text": alt_text},
                ]
                station = merge(parse(row))
                self.assertEqual(reference_prices(station), [.46])

        # Control: plain public tariff_alt_text remains eligible.
        clean = reve(.19, .46)
        clean["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["tariff_alt_text"] = [
            {"language": "es", "text": "0,19 €/kWh IVA incluido. Soporte: info@operador.es"},
        ]
        self.assertEqual(reference_prices(merge(parse(clean))), [.19, .46])

    def test_corrupt_or_missing_tariff_provenance_fails_closed_across_remerges_and_legacy_payloads(self):
        # P1 #5a: corrupting resolved_tariff stays failed-closed across re-merges.
        profile_fast = reve(.19)
        profile_fast["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["type"] = "PROFILE_FAST"
        usd_row = reve(.19)
        usd_row["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["currency"] = "USD"
        min_charge = reve(.19)
        min_charge["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["elements"].append(
            {"price_components": [{"type": "MINIMUM", "price": 2.0}]}
        )
        for label, raw_row in (("profile_fast", profile_fast), ("usd", usd_row), ("minimum", min_charge)):
            with self.subTest(corrupt=label):
                station = parse(raw_row)
                station["resolved_tariff"]["rates"] = None
                self.assertEqual(reference_prices(station), [])
                remerged = merge(station)
                self.assertEqual(reference_prices(remerged), [])
                self.assertEqual(eligibility_by_source([remerged]).get(REVE[0], {}).get("eligible_stations", 0), 0)
                self.assertEqual(reference_prices(merge(remerged)), [])

        # P1 #5b: legacy MapaREVE records from pre-PR build_payload() (without resolved_tariff)
        # cannot prove OCPI Tariff.type/currency/fees/restrictions/parking/publish and must fail closed.
        legacy_cases = [
            ("profile_cheap", lambda r: r["evses"][0]["connectors"][0]["tariffs"][0]["tariff"].update(type="PROFILE_CHEAP")),
            ("usd", lambda r: r["evses"][0]["connectors"][0]["tariffs"][0]["tariff"].update(currency="USD")),
            ("flat_fee", lambda r: r["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["elements"].append(
                {"price_components": [{"type": "FLAT", "price": 1.0}]})),
            ("time_limited", lambda r: r["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["elements"][0].update(
                restrictions={"start_time": "00:00", "end_time": "06:00"})),
            ("customer_parking", lambda r: r["evses"][0].update(parking_restrictions=["CUSTOMERS"])),
            ("unpublished", lambda r: r.update(publish=False)),
        ]
        for label, mutate in legacy_cases:
            with self.subTest(legacy_mapareve=label):
                r = reve(.19)
                mutate(r)
                legacy = parse(r)
                # Strip new PR #93 provenance fields to reproduce a legacy base build_payload() row.
                legacy.pop("resolved_tariff", None)
                legacy.pop("site_restrictions", None)
                legacy.get("raw", {}).pop("publish", None)
                legacy.get("raw", {}).pop("parking_restrictions", None)
                for c in legacy.get("charge_price_claims") or []:
                    c.pop("resolved_tariff", None)
                self.assertEqual(reference_prices(legacy), [])
                self.assertEqual(eligibility_by_source([legacy]).get(REVE[0], {}).get("eligible_stations", 0), 0)
                remerged = merge(legacy)
                self.assertEqual(reference_prices(remerged), [])
                self.assertEqual(eligibility_by_source([remerged]).get(REVE[0], {}).get("eligible_stations", 0), 0)


class AdapterEvidenceTests(unittest.TestCase):
    def test_committed_catalogue_valencia_and_all_162_records_have_zero_false_positives(self):
        data = json.loads((ROOT / "data/free_intelligence.json").read_text(encoding="utf-8"))
        records = data["records"]
        self.assertEqual(len(records), 162)
        valencia_rows = [r for r in records if r["source"] == "València OpenData"]
        self.assertEqual(len(valencia_rows), 12)
        self.assertTrue(all("€/kWp" in r["raw"]["items"][0]["precio__iv"] for r in valencia_rows))
        self.assertEqual([r["id"] for r in valencia_rows if reference_prices(r)], [])
        self.assertEqual([r["id"] for r in records if reference_prices(r)], [])

    def test_municipal_price_must_be_a_real_euro_energy_quote(self):
        for quote in ("0,19 €/kWp", "0.19 EUR/kW", "0.19 €/kVA", "0.19/kWh USD"):
            with self.subTest(quote=quote):
                row = municipal({"precio__iv": quote})
                self.assertEqual(reference_prices(merge(row)), [])
                self.assertNotIn("kWh-equivalent", row["sources"][0]["evidence"])
                if row["price_min"] is not None:
                    self.assertIn(quote, row["charge_claim"]["summary"])
        self.assertEqual(reference_prices(merge(municipal({"potenc_ia": "7,5 kW dia"}))), [.19])

    def test_municipal_conditions_and_units_survive_all_sockets_beyond_sample_of_three(self):
        for socket in (
            {"observacio": "Carga lenta nocturna"},
            {"observacio": "Overnight charging"},
            {"potenc_ia": "Según produccion\nFV"},
            {"observacio": "Solar PV dependent"},
            {"observacio": "Carga depende de la disponibilidad del sol"},
            {"observacio": "Solo residentes"},
            {"observacio": "No disponible"},
            {"observacio": "Fuera de servicio"},
            {"observacio": "Averiado"},
        ):
            with self.subTest(socket=socket):
                row = merge(municipal({}, {}, {}, socket))
                self.assertEqual(row["price_min"], .19)
                self.assertTrue(site_restrictions(row))
                self.assertEqual(reference_prices(row), [])
                self.assertEqual(row["resolved_tariff"]["rates"][0]["eligibility"], "conditional")
                # Even an unpriced municipal charger with a 4th-socket restriction blocks a merged MapaREVE rate.
                unpriced = municipal(
                    {"precio__iv": ""}, {"precio__iv": ""}, {"precio__iv": ""},
                    {"precio__iv": "", **socket},
                )
                self.assertIsNone(unpriced["price_min"])
                self.assertEqual(reference_prices(merge(unpriced, parse(reve(.39)))), [])

        # Unit rejection across socket #4 (dropped from raw["items"][:3]).
        self.assertEqual(reference_prices(merge(municipal({}, {}, {}, {"precio__iv": "0,19 €/kWp"}))), [])

    def test_legacy_municipal_evidence_and_status_can_veto_a_clean_summary(self):
        row = municipal({})
        row.pop("resolved_tariff", None)
        row.pop("site_restrictions", None)
        for status, note in (
            ("VERIFY", ""),
            ("NON_OPERATIONAL", ""),
            ("OPEN", "No disponible"),
            ("OPEN", "Fuera de servicio"),
            ("OPEN", "Averiado"),
            ("OPEN", "Carga lenta nocturna"),
            ("OPEN", "0.19 €/kWp"),
        ):
            with self.subTest(status=status, note=note):
                row["sources"][0]["evidence"] = note
                self.assertEqual(reference_prices({**row, "status": status}), [])
        row["sources"][0]["evidence"] = "0.19 €/kWh-equivalent"
        self.assertEqual(reference_prices({**row, "raw": {}}), [])

    def test_ocpi_only_regular_or_ad_hoc_tariffs_are_public(self):
        for kind in (
            None, "", "REGULAR", "regular", "AD_HOC_PAYMENT", "ad_hoc_payment",
            "PROFILE_CHEAP", "PROFILE_FAST", "PROFILE_GREEN", "PROFILE_OTHER", "UNKNOWN",
        ):
            with self.subTest(kind=kind):
                row = reve(.19, .45)
                row["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["type"] = kind
                station = merge(parse(row))
                self.assertEqual(station["price_min"], .19)
                if kind in (None, "", "REGULAR", "regular", "AD_HOC_PAYMENT", "ad_hoc_payment"):
                    self.assertEqual(reference_prices(station), [.19, .45])
                else:
                    self.assertEqual(reference_prices(station), [.45])
                    self.assertEqual(resolved_tariff(station)["rates"][0]["restrictions"]["tariff_type"], kind)

    def test_restrictions_in_osm_notes_and_ocpi_alt_text_and_email_at_handling(self):
        for note in (
            "Recarga privada", "Privados", "Plazas privadas", "Uso privado", "Residentes",
            "Staff", "Empleados", "Trabajadores", "Huéspedes", "Acceso restringido",
            "Tarifa valle", "Inicio de sesión 1 €", "Start fee 2 EUR",
            "+ 0,03 €/min", "0.02 EUR/minuto", "plus 2 cents per minute",
        ):
            for key in ("note", "description"):
                with self.subTest(osm=note, key=key):
                    self.assertEqual(reference_prices(merge(osm(charge="0.39 €/kWh", **{key: note}))), [])
            with self.subTest(ocpi=note):
                row = reve(.19, .45)
                tariff = row["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]
                tariff["tariff_alt_text"] = [{"language": "es", "text": note}]
                self.assertEqual(reference_prices(merge(parse(row))), [.45])

        # Email address '@' in tariff_alt_text or OSM note must not cause a false negative,
        # while genuine OSM/tariff '@' qualifiers stay fail-closed.
        clean_email = reve(.19)
        clean_email["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["tariff_alt_text"] = [
            {"language": "es", "text": "Tarifa pública estándar. Soporte: soporte@operador.es"},
        ]
        self.assertEqual(reference_prices(merge(parse(clean_email))), [.19])
        self.assertEqual(
            reference_prices(merge(osm(charge="0.39 €/kWh", note="Incidencias: info@operador.es"))),
            [.39],
        )
        at_qualifier = reve(.19, .45)
        at_qualifier["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]["tariff_alt_text"] = [
            {"language": "en", "text": "0.19 EUR/kWh @ (Mo-Fr 22:00-06:00)"},
        ]
        self.assertEqual(reference_prices(merge(parse(at_qualifier))), [.45])

    def test_osm_vehicle_access_and_authentication_limits(self):
        for key, value in (
            ("motorcar", "private"),
            ("vehicle", "customers"),
            ("access", "employees"),
            ("access", "permit"),
            ("access", "no"),
            ("motor_vehicle", "residents"),
            ("access:charging_station", "staff"),
            ("authentication:membership_card", "only"),
            ("authentication:rfid", "required"),
        ):
            with self.subTest(key=key, value=value):
                row = merge(osm(charge="0.39 €/kWh", **{key: value}))
                self.assertEqual(reference_prices(row), [])
                self.assertEqual(resolved_tariff(row)["rates"][0]["restrictions"][key], value)
        public = osm(charge="0.39 €/kWh", motorcar="yes", **{"authentication:membership_card": "yes"})
        self.assertEqual(reference_prices(merge(public)), [.39])

    def test_legacy_same_provider_uses_only_the_winning_url(self):
        for primary, winner, expected in (
            (osm(17, charge="0.39 €/kWh", fee="no"), osm(18, charge="0.39 €/kWh", access="customers"), []),
            (osm(17, charge="0.39 €/kWh", fee="no"), osm(18, charge="0.39 €/kWh", access=" Customers "), []),
            (ocm(101, "0.19 €/kWh"), ocm(102, "0.39 €/kWh"), [.39]),
            (ocm(101, "0.39 €/kWh"), ocm(102, "0.39 €/kWh", "Public - Membership Required"), []),
        ):
            with self.subTest(source=primary["source"], evidence=winner["sources"][0]["evidence"]):
                legacy = merge(primary, winner)
                self.assertEqual(legacy["source_url"], primary["source_url"])
                if primary["price_min"] == winner["price_min"]:
                    legacy["charge_claim"] = winner["charge_claim"]
                self.assertEqual(legacy["charge_claim"]["url"], winner["source_url"])
                self.assertEqual(legacy["price_min"], winner["price_min"])
                legacy.pop("resolved_tariff", None)
                legacy.pop("site_restrictions", None)
                for candidate in legacy["charge_price_claims"]:
                    candidate.pop("resolved_tariff", None)
                self.assertEqual(reference_prices(legacy), expected)
                self.assertEqual(reference_prices(merge(legacy)), expected)

    def test_legacy_osm_access_is_case_insensitive_without_raw_tags(self):
        primary = osm(17, charge="0.19 €/kWh")
        winner = osm(18, charge="0.39 €/kWh", access=" Customers ")
        row = merge(primary, winner)
        self.assertEqual(row["charge_claim"]["url"], winner["source_url"])
        for key in ("raw", "resolved_tariff", "site_restrictions", "charge_price_claims"):
            row.pop(key, None)
        self.assertEqual(reference_prices(row), [])


class TariffTests(unittest.TestCase):
    def test_flat_osm_conditions_survive_synthetic_summary_and_merge(self):
        for tags in (
            {"charge": "0,39 €/kWh solo socios"},
            {"charge": "0.39 EUR/kWh @ (Mo-Fr 18:00-20:00)"},
            {"charge": "0.39 €/kWh", "fee:conditional": "no @ (Sa-Su)"},
            {"charge": "0.39 €/kWh", "charge:conditional": "0.15 EUR/kWh @ night"},
            {"charge": "0.39 €/kWh", "access": "customers"},
            {"charge": "0.39 €/kWh", "note": "Members only"},
        ):
            with self.subTest(tags=tags):
                row = osm(**tags)
                self.assertEqual(row["raw"]["charge"], tags["charge"])
                self.assertNotIn("tags", row["raw"])
                self.assertEqual(row["price_min"], .39)
                rate, = merge(row)["resolved_tariff"]["rates"]
                self.assertEqual(rate["eligibility"], "conditional")
                self.assertTrue(rate["restrictions"])

    def test_legacy_and_fresh_bad_units_currencies_and_signs(self):
        for text, value in (
            ("3,7 kW hasta las 22:00", 3.7),
            ("Carga mínima 3,7 kWh", 3.7),
            ("0.35 €/kW", .35),
            ("0.35/kWh US$", .35),
            ("USD 0.35/kWh", .35),
            ("0.35/kWh (USD)", .35),
            ("0.35/kWh MXN", .35),
            ("≤0.35 €/kWh", .35),
            ("−0.35 €/kWh", .35),
            ("€−0.35/kWh", .35),
            ("≥ 0,35 EUR/kWh", .35),
        ):
            with self.subTest(text=text):
                row = osm(charge=text)
                self.assertEqual(reference_prices(merge(row)), [])
                legacy = record(
                    ("OpenStreetMap public tags", "https://example.test/17"),
                    value,
                    condition=f"OpenStreetMap charge tag lists €{value:.2f}/kWh",
                    raw={"note": text},
                )
                self.assertEqual(reference_prices(legacy), [])
        self.assertEqual(reference_prices(merge(osm(charge="0,39 €/kWh", note="22 kW"))), [.39])

    def test_ocpi_restrictions_belong_to_one_rate_and_never_promote_the_minimum(self):
        window = {"start_time": "00:00", "end_time": "06:00", "day_of_week": ["MONDAY"]}
        row = reve(.15, .55, **window)
        tariff = row["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]
        tariff["elements"].extend([
            {"price_components": [component(.2)], "restrictions": {"membership": "required"}},
            {"price_components": [component(.35)]},
        ])
        for station in (parse(row), merge(parse(row))):
            self.assertEqual(station["price_min"], .15)
            self.assertEqual(reference_prices(station), [.35, .55])
            self.assertEqual(reference_prices(station, "ac"), [.35])
            rates = resolved_tariff(station)["rates"]
            self.assertEqual(rates[0]["restrictions"], window)
            self.assertEqual(rates[1]["restrictions"], {"membership": "required"})
            self.assertEqual([r["eligibility"] for r in rates], ["conditional"] * 2 + ["eligible"] * 2)

    def test_ocpi_invalid_amount_currency_unit_or_extra_fee_never_falls_back_to_scalar(self):
        for level, fields in (
            ("tariff", {"currency": "USD"}),
            ("tariff", {"currency": None}),
            ("component", {"currency": "MXN"}),
            ("component", {"unit": "kW"}),
            ("component", {"price": -0.1}),
            ("component", {"price": 6}),
            ("component", {"price": True}),
        ):
            with self.subTest(level=level, fields=fields):
                row = reve(.35)
                tariff = row["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]
                target = tariff if level == "tariff" else tariff["elements"][0]["price_components"][0]
                target.update(fields)
                self.assertEqual(reference_prices(parse(row)), [])

        for fee_component in (
            {"type": "FLAT", "price": 1},
            {"type": "TIME", "price": 0.05},
            {"type": "PARKING_TIME", "price": 0.10},
            {"type": "MINIMUM", "price": 2.0},
            {"type": "FREE_PERIOD", "price": 0.0},
        ):
            with self.subTest(fee=fee_component):
                row = reve(.35)
                tariff = row["evses"][0]["connectors"][0]["tariffs"][0]["tariff"]
                tariff["elements"].append({"price_components": [fee_component]})
                self.assertEqual(reference_prices(merge(parse(row))), [])

    def test_bad_ocpi_sibling_cannot_downgrade_or_relabel_a_good_rate(self):
        row = reve(.35)
        connector = row["evses"][0]["connectors"][0]
        connector["tariffs"].append({
            "tariff": {"currency": "USD", "elements": {"price_components": [component(.12)]}},
        })
        self.assertEqual(ing.mapareve_energy_prices(connector), [.35])
        self.assertEqual(reference_prices(merge(parse(row))), [.35])

    def test_restricted_rate_stays_with_its_claim_after_another_source_wins(self):
        row = parse(reve(.19, .45, start_time="01:00"))
        first = merge(row)
        first.pop("resolved_tariff")
        self.assertEqual(reference_prices(first), [.45])
        other = []
        ing.add_record(
            other,
            source=CANARIAS[0],
            source_url=CANARIAS[1],
            name=row["name"],
            lat=row["lat"],
            lon=row["lon"],
            price_min=.38,
            connector_labels=[],
        )
        for result in (merge(first, *other), merge(*other, first)):
            self.assertEqual(reference_prices(result), [.38])
            self.assertEqual(reference_prices(result, "dc"), [])
            self.assertEqual(resolved_tariff(result)["source"], CANARIAS[0])

    def test_datex_inventory_never_reassigns_ac_rates_to_dc(self):
        site, = ing.parse_dgt_nap_feed(io.BytesIO(FIXTURE.encode()), minimum_sites=1)
        for ac, offset in ((0, 0), (.25, OFFSET_14M)):
            for kind in (None, "CCS2"):
                with self.subTest(ac=ac, offset=offset, inventory=kind):
                    ports = [c for c in site["connector_rows"] if not kind or c[0] == kind]
                    dgt, = ing.nap_records_from_sites([{**site, "connector_rows": ports}])
                    row = reve(ac, .48)
                    row.update(
                        name=dgt["name"],
                        address=dgt["address"],
                        postal_code="07006",
                        owner={"name": dgt["raw"]["operator"]},
                        coordinates={"latitude": str(dgt["lat"] + offset), "longitude": str(dgt["lon"])},
                    )
                    station = merge(merge(dgt, parse(row)))
                    self.assertEqual(station["connectors"], dgt["connectors"])
                    self.assertEqual(station["price_min"], ac)
                    self.assertEqual(reference_prices(station, "dc"), [.48])
                    self.assertEqual(reference_prices(station, "ac"), [ac] if ac else [])
                    selected = resolved_tariff(station)
                    self.assertEqual(selected["source"], REVE[0])
                    self.assertEqual(
                        [(r["current"], r["eur_per_kwh"]) for r in selected["rates"]],
                        [("ac", ac), ("dc", .48)],
                    )

    def test_nine_catalogue_conflicts_ignore_losing_connector_and_station_arrays(self):
        band = [.25, .30, .33, .38, .41, .48]
        cases = [("Hard Rock Hotel", .38, [band]), ("Twin", .28, [band, band])]
        cases.extend((f"Mixed {i}", .38, [[.35], [.39], [.39]]) for i in range(7))
        for name, winner, prices in cases:
            with self.subTest(name=name):
                losing = record(
                    REVE,
                    prices[0][0],
                    raw={"energy_prices": prices[0]},
                    connectors=[
                        ing.connector_ref(
                            "Type 2" if i == 0 else "CCS2",
                            connector_id=i,
                            source_url=REVE[1],
                            raw={"energy_prices": values},
                        )
                        for i, values in enumerate(prices)
                    ],
                )
                winning = record(CANARIAS, winner)
                winning["tariff_details"] = {"minimum_eur": 2, "conditions": ["Mínimo 2€"]}
                winning["sources"][0]["source_fetched_at"] = "2026-11-26"
                losing["sources"][0]["source_fetched_at"] = "2026-11-27"
                station = merge(losing, winning)
                self.assertTrue(station["connectors"][0]["raw"]["energy_prices"])
                self.assertEqual(station["price_min"], winner)
                legacy = json.loads(json.dumps(station))
                legacy.pop("resolved_tariff", None)
                for candidate in legacy["charge_price_claims"]:
                    candidate.pop("resolved_tariff", None)
                for row in (station, legacy, merge(legacy)):
                    selected = resolved_tariff(row)
                    self.assertEqual((selected["source"], selected["source_url"]), CANARIAS)
                    self.assertEqual(selected["fetched_at"], "2026-11-26")
                    rate, = selected["rates"]
                    self.assertEqual(rate["eur_per_kwh"], winner)
                    self.assertEqual(rate["eligibility"], "conditional")
                    self.assertEqual(reference_prices(row), [])

    def test_legacy_conflict_recovered_only_from_identified_winner(self):
        losing = record(
            REVE,
            .25,
            connectors=[ing.connector_ref("Type 2", source_url=REVE[1], raw={"energy_prices": [.25, .48]})],
        )
        winning = record(CANARIAS, .38, connector_labels=[])
        winning["sources"][0].update(source_fetched_at="2026-11-25", detail_fetched_at="2026-11-26")
        winning["tariff_details"] = {"energy_eur_per_kwh": .38}
        station = merge(losing, winning)
        self.assertEqual(reference_prices(station), [.38])
        self.assertEqual(reference_prices(station, "ac"), [])
        self.assertEqual(resolved_tariff(station)["fetched_at"], "2026-11-26")
        station["resolved_tariff"]["rates"][0]["eur_per_kwh"] = .25
        self.assertEqual(reference_prices(station), [])
        station["resolved_tariff"] = resolved_tariff(losing)
        self.assertEqual(reference_prices(station), [])
        station.pop("resolved_tariff")
        self.assertEqual(reference_prices(station), [.38])
        station.pop("charge_claim")
        self.assertEqual(reference_prices(station), [])

    def test_old_merged_osm_uses_only_exact_source_evidence(self):
        row = record(CANARIAS, .39)
        row["charge_claim"].update(source="OpenStreetMap public tags", url="https://example.test/1")
        row["sources"] += [
            {
                "name": "OpenStreetMap public tags",
                "url": "https://example.test/2",
                "source_fetched_at": "2026-11-27",
                "evidence": "OSM charge=0.39 EUR/kWh; access=yes",
            },
            {
                "name": "OpenStreetMap public tags",
                "url": "https://example.test/1",
                "evidence": "OSM charge=0.39 EUR/kWh; access=customers",
            },
        ]
        self.assertEqual(reference_prices(row), [])
        self.assertIsNone(resolved_tariff(row)["fetched_at"])
        row["sources"][-1]["evidence"] = "OSM charge=0.39 EUR/kWh; access=yes"
        self.assertEqual(reference_prices(row), [.39])

    def test_non_ocpi_conditions_and_capped_feeds_do_not_supply_a_reference(self):
        for row in [
            {**record(CANARIAS, .22), "pricing": [{"price": .22, "valid_from": "00:00"}]},
            {**record(CANARIAS, .22), "tariff_details": {"usable_as_simple_energy_price": False}},
            {**record(CANARIAS, .22), "price_currency": "MXN"},
            record(("Electromaps web-map API", "https://example.test/3"), .22),
            record(
                ("OpenChargeMap public snapshot", "https://example.test/4"),
                .22,
                raw={"UsageCost": "0.22 EUR/kWh", "UsageType": "Public - Membership Required"},
            ),
        ]:
            with self.subTest(source=row["source"]):
                self.assertEqual(reference_prices(merge(row)), [])

    def test_mixed_source_totals_distinguish_tariffs_and_stations(self):
        rows = [parse(reve(0)), parse(reve(0, .35))] + [parse(reve(.35)) for _ in range(148)]
        rows.append(record(CANARIAS, 0, condition="Free with RFID, parking level -2"))
        rows += [
            parse(reve(.21, .45, min_kwh=20)),
            parse(reve(.22, start_time="01:00")),
            parse(reve(.25, customer_only=True)),
        ]
        for i, row in enumerate(rows):
            row["id"] = str(i)
        self.assertEqual(
            eligibility_by_source(rows),
            {
                REVE[0]: {
                    "stations": 152,
                    "eligible_stations": 150,
                    "excluded_stations": 2,
                    "tariffs": {"eligible": 150, "conditional": 3},
                },
            },
        )


class MainRankingAndServingParityTests(unittest.TestCase):
    """Adding site_restrictions and resolved_tariff preserves origin/main serving and ranking."""

    def setUp(self):
        self._clear_server_caches()

    def tearDown(self):
        self._clear_server_caches()

    def _clear_server_caches(self):
        server._INTEL_ENRICHED.update(key=None, intel=None, intel_coords=None, seeds=None, seeds_coords=None)
        server._INTEL_SCOPED.clear()
        server.CACHE.clear()
        server.OVERVIEW_BYTES_CACHE.clear()
        server.OVERVIEW_BBOX_BYTES_CACHE.clear()
        agent_mcp._ID_INDEX.update(pool=None, index={})

    def _pair(self):
        a = merge(osm(17, lat=39.471, lon=-0.37, access="private"), parse(reve(.39, lat=39.471, lon=-0.37, name="Site A")))
        b = merge(osm(18, lat=39.475, lon=-0.37, access="yes"), parse(reve(.19, lat=39.475, lon=-0.37, name="Site B")))
        c = merge(osm(19, lat=39.472, lon=-0.37, fee="no", access="yes", name="Site C"))
        with_layers = [a, b, c]
        baseline = copy.deepcopy(with_layers)
        for row in baseline:
            row.pop("site_restrictions", None)
            row.pop("resolved_tariff", None)
            for claim in row.get("charge_price_claims") or []:
                claim.pop("resolved_tariff", None)
        return with_layers, baseline

    def test_compact_ui_projection_never_exposes_eligible_claim_for_restricted_station(self):
        # P1 #6: compact_station_for_ui & overview_response(compact=true) must not expose an
        # eligible nested resolved_tariff or let a restricted merged charger become eligible.
        restricted = merge(osm(17, lat=39.471, lon=-0.37, motor_vehicle="private"), parse(reve(.39, lat=39.471, lon=-0.37)))
        self.assertEqual(reference_prices(restricted), [])
        for claim in restricted.get("charge_price_claims") or []:
            if "resolved_tariff" in claim:
                self.assertTrue(all(r["eligibility"] != "eligible" for r in claim["resolved_tariff"]["rates"]))

        compact = server.compact_station_for_ui(restricted)
        self.assertNotIn("site_restrictions", compact)
        self.assertNotIn("resolved_tariff", compact)
        for claim in compact.get("charge_price_claims") or []:
            self.assertNotIn("resolved_tariff", claim)
        self.assertEqual(reference_prices(compact), [])
        self.assertEqual(eligibility_by_source([compact]).get(REVE[0], {}).get("eligible_stations", 0), 0)

        self._clear_server_caches()
        meta = {"generated_at": "2026-12-28T00:00:00Z", "records": [copy.deepcopy(restricted)]}
        with patch("server.load_intelligence_meta", return_value=meta):
            _, payload = server.overview_response(
                {"bbox": ["39.40,-0.45,39.55,-0.30"], "compact": ["true"]}, 5.0, False,
            )
        matching = [r for r in payload["leads"] if r["id"] == restricted["id"]]
        self.assertEqual(len(matching), 1)
        lead = matching[0]
        for claim in lead.get("charge_price_claims") or []:
            self.assertNotIn("resolved_tariff", claim)
        self.assertEqual(reference_prices(lead), [])
        self.assertEqual(eligibility_by_source([lead]).get(REVE[0], {}).get("eligible_stations", 0), 0)

        # Also verify compact projection of a non-OCPI (Canarias) restricted station fails closed.
        canarias_row = record(CANARIAS, .38)
        restricted_canarias = merge(
            osm(17, lat=canarias_row["lat"], lon=canarias_row["lon"], motor_vehicle="private"),
            canarias_row,
        )
        compact_canarias = server.compact_station_for_ui(restricted_canarias)
        self.assertEqual(reference_prices(compact_canarias), [])

    def test_nearby_overview_compact_summary_mcp_and_matrix_parity(self):
        with_layers, baseline = self._pair()
        empty_live = {"stations": [], "raw_count": 0, "cache": {}, "errors": []}

        # Compact & summary UI projections strip the new provenance layers identically.
        for rich, plain in zip(with_layers, baseline):
            compact_rich = server.compact_station_for_ui(rich)
            compact_plain = server.compact_station_for_ui(plain)
            self.assertNotIn("site_restrictions", compact_rich)
            self.assertNotIn("resolved_tariff", compact_rich)
            self.assertEqual(compact_rich, compact_plain)
            self.assertEqual(
                server.summary_station_for_ui(server._normalize_lead(copy.deepcopy(rich), "test"), "snap"),
                server.summary_station_for_ui(server._normalize_lead(copy.deepcopy(plain), "test"), "snap"),
            )

        # Nearby live_response ranking & decisions stay identical.
        def run_live(rows):
            self._clear_server_caches()
            leads = [server._normalize_lead(copy.deepcopy(r), "free/cheap intelligence DB") for r in rows]
            with patch("server.fetch_mapareve", return_value=empty_live), \
                    patch("server.fetch_gaia_live", return_value=empty_live), \
                    patch("server.fetch_public_live", return_value={"stations": [], "feeds": {}}), \
                    patch("server.load_all_leads", return_value=leads):
                _, payload = server.live_response({
                    "lat": ["39.47"], "lon": ["-0.37"], "radius_km": ["10"],
                    "max_price": ["5"], "include_leads": ["true"], "force": ["true"],
                })
            return payload

        live_rich = run_live(with_layers)
        live_base = run_live(baseline)
        self.assertEqual(
            [(s["id"], s["decision"], s["price_min"], s.get("is_free")) for s in live_rich["leads"]],
            [(s["id"], s["decision"], s["price_min"], s.get("is_free")) for s in live_base["leads"]],
        )

        # Overview (map-pin) ordering, candidate counts, and compact/summary payloads stay identical
        # with _INTEL_ENRICHED isolated between runs.
        def run_overview(rows, extra_params=None):
            self._clear_server_caches()
            meta = {"generated_at": "2026-12-28T00:00:00Z", "records": copy.deepcopy(rows)}
            params = {"bbox": ["39.40,-0.45,39.55,-0.30"], **(extra_params or {})}
            with patch("server.load_intelligence_meta", return_value=meta), \
                    patch("server._raw_seed_records", return_value=[]), \
                    patch("server.load_seed_leads", return_value=[]), \
                    patch("server.now_iso", return_value="2026-12-28T00:00:00Z"):
                _, payload = server.overview_response(params, 5.0, False)
            return payload

        for extra_params in ({}, {"compact": ["true"]}, {"compact": ["true"], "summary": ["true"]}):
            ov_rich = run_overview(with_layers, extra_params)
            ov_base = run_overview(baseline, extra_params)
            self.assertEqual([s["id"] for s in ov_rich["leads"]], [s["id"] for s in ov_base["leads"]])
            self.assertEqual(ov_rich["meta"]["candidate_records"], ov_base["meta"]["candidate_records"])
            if extra_params:
                self.assertEqual(ov_rich["leads"], ov_base["leads"])

        # Intelligence response keeps identical ids & prices.
        meta_rich = {"generated_at": "2026-12-28T00:00:00Z", "records": copy.deepcopy(with_layers)}
        meta_base = {"generated_at": "2026-12-28T00:00:00Z", "records": copy.deepcopy(baseline)}
        self._clear_server_caches()
        with patch("server.load_intelligence_meta", return_value=meta_rich):
            intel_rich = server.intelligence_response({"limit": ["10"]})
        self._clear_server_caches()
        with patch("server.load_intelligence_meta", return_value=meta_base):
            intel_base = server.intelligence_response({"limit": ["10"]})
        self.assertEqual([r["id"] for r in intel_rich["records"]], [r["id"] for r in intel_base["records"]])

        # Source matrix stays identical.
        bbox = {"latitude_sw": 39.40, "longitude_sw": -0.45, "latitude_ne": 39.55, "longitude_ne": -0.30}
        self.assertEqual(
            source_matrix.build_matrix(meta_rich, bbox),
            source_matrix.build_matrix(meta_base, bbox),
        )

        # MCP find_chargers & get_charger output stays identical.
        def run_mcp(rows):
            self._clear_server_caches()
            leads = [server._normalize_lead(copy.deepcopy(r), "free/cheap intelligence DB") for r in rows]
            meta = {"generated_at": "2026-12-28T00:00:00Z", "records": copy.deepcopy(rows)}
            with patch("server.fetch_mapareve", return_value=empty_live), \
                    patch("server.fetch_gaia_live", return_value=empty_live), \
                    patch("server.fetch_public_live", return_value={"stations": [], "feeds": {}}), \
                    patch("server.now_iso", return_value="2026-12-28T00:00:00Z"), \
                    patch("server.load_all_leads", return_value=leads), \
                    patch("server.load_intelligence_meta", return_value=meta), \
                    patch("server.load_seed_leads", return_value=[]):
                found = agent_mcp.find_chargers(
                    {"lat": 39.47, "lon": -0.37, "radius_km": 10, "max_price_eur_kwh": 5}, server,
                )
                detail = agent_mcp.get_charger({"id": rows[0]["id"]}, server)
            return found["structured"]["chargers"], detail["structured"]

        mcp_rich = run_mcp(with_layers)
        mcp_base = run_mcp(baseline)
        self.assertEqual(mcp_rich, mcp_base)


if __name__ == "__main__":
    unittest.main()
