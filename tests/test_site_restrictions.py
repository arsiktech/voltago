"""Offline unit and integration tests for structured site_restrictions (PR 1A)."""
from __future__ import annotations

import copy
import gzip
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import server  # noqa: E402
from scripts import canarias_enrichment as enrichment  # noqa: E402
from scripts import ingest_sources as ing  # noqa: E402
from scripts import site_restrictions as sr  # noqa: E402

CT = "https://canariasterecarga.com/es/"
OSM = "https://www.openstreetmap.org/node/"
TF_ADDR = "Calle Real 10, 38003 Santa Cruz de Tenerife"
GC_ADDR = "Calle Real 10, 35002 Las Palmas de Gran Canaria"
TF_LAT, TF_LON = 28.4682, -16.2546


def _codes(items: list[dict]) -> list[str]:
    return [e["code"] for e in items]


def _dup(x):
    return copy.deepcopy(x)


def _evse(eid: str, *, status: str = "AVAILABLE", rest: object = None, price: float | None = 0.39) -> dict:
    t = [{"tariff": {"elements": [{"price_components": [{"type": "ENERGY", "price": price}]}]}}] if price is not None else []
    row: dict = {"evse_id": eid, "status": status, "connectors": [{"id": eid, "standard": "IEC_62196_T2", "max_electric_power": 22000, "tariffs": t}]}
    return {**row, "parking_restrictions": rest} if rest is not None else row


def _reve(lid: str, name: str = "Mercadona Los Carpinteros", *, price: float = 0.39, evses: object = None) -> dict:
    es = [_evse(f"E{lid}", price=price)] if evses is None else evses
    return {"id": lid, "name": name, "address": TF_ADDR, "postal_code": "38003", "coordinates": {"latitude": str(TF_LAT), "longitude": str(TF_LON)}, "status": "AVAILABLE", "total_evse": len(es) if isinstance(es, list) else 0, "owner": {"name": "REPSOL SA"}, "evses": es}


def _ocm(pid: int, *, title: str = "Spain EV", usage: object = None, status: object = None, sid: object = 50) -> dict:
    return {
        "ID": pid, "UUID": f"u-{pid}", "UsageCost": "Free",
        "AddressInfo": {"Title": title, "AddressLine1": "Calle Real 5", "Town": "Madrid", "Postcode": "28001", "Latitude": 40.4168, "Longitude": -3.7038, "Country": {"ISOCode": "ES"}},
        "Connections": [{"ID": pid, "ConnectionType": {"Title": "Type 2 (Socket Only)"}, "StatusType": {"Title": "Operational", "IsOperational": True}, "PowerKW": 22.0, "Quantity": 2}],
        "NumberOfPoints": 2, "StatusTypeID": sid, "StatusType": status or {"Title": "Operational", "IsOperational": True},
        "UsageType": usage or {"Title": "Public"}, "MediaItems": None,
    }


def _conn(label: str, count: int, kw: float, url: str) -> dict:
    return {"label": label, "type": label, "count": count, "power_kw": kw, "status": "UNKNOWN", "source_url": url}


def _detail(url: str, *, name: str = "Hotel Atlantico", addr: str = TF_ADDR, access: str = "", desc: str = "", ports: int = 2, kw: float = 22.0) -> dict:
    return {"recognized": True, "source_url": url, "canonical_url": url, "name": f"Punto de Recarga – {name}", "station_name": name, "address": addr, "coordinates": None, "description": desc, "access": access, "hours": "", "contact": {"scope": "directory_contact"}, "connectors": [_conn("Type 2", ports, kw, url)], "port_count": ports, "bay_count": ports, "max_power_kw": kw, "photos": [], "tariff": {"text": "0,30 €/kWh", "conditions": [], "energy_eur_per_kwh": 0.30, "unconditional_free": False, "components": [{"type": "ENERGY", "price": 0.30, "unit": "kWh"}]}, "warnings": []}


def _marker(rid: str, url: str, *, name: str = "Hotel Atlantico", addr: str = TF_ADDR) -> dict:
    rows: list = []
    ing.add_record(rows, source=enrichment.SOURCE, source_url=url, name=name, address=addr, lat=TF_LAT, lon=TF_LON, price_min=0.0, connector_labels=[], reliability="directory-page", raw={"source_map_id": "4", "source_record_id": rid}, source_artifact=ing.FetchArtifact(b"", url, "m.json", "2026-10-18T00:00:00Z", 0, True, False, False))
    return rows[0]


def _entry(code: str, src: str, url: str, field: str, ev: str, scope: str = "site") -> dict:
    return {"code": code, "scope": scope, "source": src, "source_url": url, "field": field, "evidence": ev}


class NormalizationAndMergeTests(unittest.TestCase):
    def test_malformed_inputs(self) -> None:
        fns = (sr.merge_site_restrictions, sr.extract_text_site_restrictions, sr.extract_osm_site_restrictions, sr.extract_mapareve_site_restrictions, sr.extract_ocm_site_restrictions, sr.extract_canarias_site_restrictions)
        for junk in (None, "", 0, 123, True, False, [], {}, ["bad", None, 42, {}, {"code": ""}, {"code": 99}, {"code": True}]):
            for fn in fns:
                self.assertEqual(fn(junk), [])

    def test_normalize_scope_and_fields(self) -> None:
        self.assertEqual(
            sr.normalize_site_restriction({"code": "  Key-Required ", "scope": "weird", "source": "  OCM  ", "source_url": 12, "field": ["x"], "evidence": "  RFID   key  "}),
            _entry("key_required", "OCM", "", "", "RFID key"),
        )

    def test_merge_order_independent_monotonic(self) -> None:
        p = _entry("non_operational", "REVE", "https://r", "evses.status", "1/2", "partial")
        s = _entry("non_operational", "REVE", "https://r", "location.status", "CLOSED")
        op = _entry("private", "OSM", OSM + "1", "tags.access", "access=private")
        on = _entry("private", "OSM", OSM + "1", "tags.note", "privado")
        cp = _entry("private", "OCM", "https://o/1", "UsageType.Title", "Private")
        ab = sr.merge_site_restrictions([p, on], [s, op, cp])
        self.assertEqual(ab, sr.merge_site_restrictions([s, op, cp], [p, on]))
        self.assertEqual(sr.merge_site_restrictions(sr.merge_site_restrictions([p], [on, s]), [op, cp]), sr.merge_site_restrictions([p], sr.merge_site_restrictions([on, s], [op, cp])))
        self.assertEqual(sr.merge_site_restrictions(ab, ab), ab)
        self.assertEqual([(e["code"], e["scope"], e["source"], e["field"]) for e in ab], [("non_operational", "site", "REVE", "location.status"), ("private", "site", "OCM", "UsageType.Title"), ("private", "site", "OSM", "tags.access")])

    def test_unrestricted_and_negated_non_false_positive(self) -> None:
        for phrase in (
            "Unrestricted", "Public - Unrestricted", "Public - Notice Required", "Open to the public, no restrictions",
            "Not private, no key required, no permit required", "Not customers only, no membership required",
            "No longer out of order", "Charging for private cars", "Sin restricción, abierto al público",
            "No es privado, no requiere llave ni permiso", "No es solo para clientes", "Uso exclusivo vehículos eléctricos",
            "Pago con tarjeta de crédito", "Para coches privados", "Ya no está fuera de servicio",
            "Sense restricció, obert al públic", "Accés lliure, no és privat, no cal clau ni permís",
        ):
            self.assertEqual(sr.extract_text_site_restrictions(phrase, source="t"), [], phrase)

    def test_contrast_clauses(self) -> None:
        for text, exp in (("Abierto al público, pero solo para clientes", ["customers"]), ("No es privado, solo clientes", ["customers"]), ("Obert al públic, però cal clau a recepció", ["key_required"])):
            self.assertEqual(_codes(sr.extract_text_site_restrictions(text, source="t")), exp)


class OsmSiteRestrictionsTests(unittest.TestCase):
    def test_structured_tags(self) -> None:
        osm = lambda tags: _codes(sr.extract_osm_site_restrictions(tags, source_url=OSM + "1"))
        self.assertEqual(osm({"access": "yes", "motorcar": "yes", "vehicle": "public", "parking": "surface"}), [])
        self.assertEqual(osm({"access": "public", "parking": "underground"}), [])
        for tags, exp in (({"access": "private"}, ["private"]), ({"access": "customers"}, ["customers"]), ({"access": "permit"}, ["permit"]), ({"access": "no"}, ["no_access"]), ({"access": "employees"}, ["employees"]), ({"access": "residents"}, ["residents"]), ({"access": "destination"}, ["destination"]), ({"motorcar": "no"}, ["no_access"]), ({"vehicle": "private"}, ["private"]), ({"parking": "customers"}, ["customers"]), ({"access": "customers;permit"}, ["customers", "permit"]), ({"disused": "yes"}, ["non_operational"]), ({"operational_status": "out_of_order"}, ["non_operational"])):
            self.assertEqual(osm(tags), exp)

    def test_multilingual_notes_and_malformed_values(self) -> None:
        got = sr.extract_osm_site_restrictions({"access": None, "motorcar": 42, "note:es": "Parking privado, requiere llave en recepción", "note:ca": "Només per a clients", "description": "Out of order"})
        self.assertEqual(_codes(got), ["customers", "key_required", "non_operational", "private"])
        self.assertEqual(sr.extract_osm_site_restrictions({"access": "yes", "note:es": "Sin restricción, abierto al público", "note:ca": "Obert al públic, sense restriccions", "description": "Public - Unrestricted"}), [])

    def test_source_osm_end_to_end(self) -> None:
        base = {"amenity": "charging_station", "socket:type2": "2", "socket:type2:output": "22 kW"}
        els = [
            ({"type": "node", "id": 1001, "lat": 39.47, "lon": -0.376, "tags": {**base, "name": "Hotel Private", "access": "private", "note:es": "Solo clientes del hotel"}}, None),
            ({"type": "node", "id": 1002, "lat": 39.475, "lon": -0.378, "tags": {**base, "name": "Plaza Public", "access": "yes", "parking": "surface", "note:es": "Abierto al público, sin restricción"}}, None),
        ]
        recs: list = []
        with patch.object(ing, "spain_tiles", return_value=[(39.0, -1.0, 40.0, 0.0)]), patch.object(ing, "osm_fetch_box", return_value=(els, [])):
            ing.source_osm(recs)
        by_id = {r["raw"]["osm_id"]: r for r in recs}
        self.assertEqual(_codes(by_id[1001]["site_restrictions"]), ["customers", "private"])
        self.assertNotIn("site_restrictions", by_id[1002])

    def test_source_osm_multilingual_note_precision_and_negation_scope(self) -> None:
        base = {"amenity": "charging_station", "socket:type2": "2", "socket:type2:output": "22 kW"}
        cases = [
            (2001, "note:es", "Abierto al público en general y a clientes del hotel", []),
            (2002, "note:es", "Abierto al público, gratuito para clientes del hotel", []),
            (2003, "note:ca", "Obert al públic per a vehicles privats, sense restriccions", []),
            (2004, "note:es", "Sin barreras y solo para clientes", ["customers"]),
            (2005, "note:ca", "Sense barreres i només per a clients", ["customers"]),
            (2006, "note", "No gate and customers only", ["customers"]),
        ]
        els = [({"type": "node", "id": oid, "lat": 39.47 + i * 0.002, "lon": -0.376, "tags": {**base, "name": f"S{oid}", k: text}}, None) for i, (oid, k, text, _) in enumerate(cases)]
        recs: list = []
        with patch.object(ing, "spain_tiles", return_value=[(39.0, -1.0, 40.0, 0.0)]), patch.object(ing, "osm_fetch_box", return_value=(els, [])):
            ing.source_osm(recs)
        by_id = {r["raw"]["osm_id"]: r for r in recs}
        for oid, _, text, expected in cases:
            got = _codes(by_id[oid].get("site_restrictions") or [])
            self.assertEqual(got, expected, text)

    def test_osm_string_detail_tag_survives_merge_and_build_payload(self) -> None:
        els = [({"type": "node", "id": 3001, "lat": 39.47, "lon": -0.376, "tags": {"amenity": "charging_station", "name": "Garage EV", "access": "private", "detail": "garage", "socket:type2": "2", "socket:type2:output": "22 kW"}}, None)]
        with patch.object(ing, "ACTIVE_SOURCE_ADAPTERS", (ing.source_osm,)), \
             patch.object(ing, "spain_tiles", return_value=[(39.0, -1.0, 40.0, 0.0)]), \
             patch.object(ing, "osm_fetch_box", return_value=(els, [])), \
             patch.object(ing, "enrich_price_evidence", return_value={}):
            payload = ing.build_payload()
        self.assertEqual(payload["errors"], [])
        self.assertEqual(len(payload["records"]), 1)
        self.assertEqual(_codes(payload["records"][0]["site_restrictions"]), ["private"])


class MapaReveSiteRestrictionsTests(unittest.TestCase):
    def test_ev_only_and_plugged_ignored(self) -> None:
        row = _reve("open", "Plaza", evses=[_evse("E1", rest=["EV_ONLY", "PLUGGED"], price=None), _evse("E2", status="CHARGING", rest=["EV_ONLY"], price=None)])
        parsed = ing.parse_mapareve_public_pages([{"data": [row]}])
        self.assertEqual(len(parsed), 1)
        self.assertNotIn("site_restrictions", parsed[0])

    def test_partial_vs_all_evse_and_non_operational(self) -> None:
        partial = _reve("p1", "Mall", evses=[_evse("E1", status="OUT_OF_ORDER", rest=["EV_ONLY", "CUSTOMERS", "DISABLED"], price=None), _evse("E2", rest=["EV_ONLY", "CUSTOMERS"], price=None)])
        p_out = ing.parse_mapareve_public_pages([{"data": [partial]}])[0]
        self.assertEqual({(e["code"], e["scope"]) for e in p_out["site_restrictions"]}, {("customers", "site"), ("disabled_only", "partial"), ("non_operational", "partial")})

        all_down = _reve("d1", "Closed", evses=[{"evse_id": f"E{i}", "status": st, "parking_restrictions": ["MOTORCYCLES"], "connectors": []} for i, st in enumerate(("REMOVED", "INOPERATIVE", "PLANNED", "CLOSED", "OUTOFORDER"), 1)])
        d_out = ing.parse_mapareve_public_pages([{"data": [all_down]}])[0]
        self.assertEqual({(e["code"], e["scope"]) for e in d_out["site_restrictions"]}, {("motorcycles_only", "site"), ("non_operational", "site")})

    def test_empty_and_malformed_evses(self) -> None:
        for evses in ([], None, "invalid", [None, 123, {"status": None, "parking_restrictions": 42}]):
            self.assertEqual(sr.extract_mapareve_site_restrictions(_reve("e1", evses=evses)), [])


class OcmSiteRestrictionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self._tmp, ignore_errors=True))
        self._orig = ing.CACHE
        self.addCleanup(lambda: setattr(ing, "CACHE", self._orig))
        ing.CACHE = self._tmp

    def test_ocm_unrestricted_flags_titles_and_statuses(self) -> None:
        ocm_c = lambda **kw: _codes(sr.extract_ocm_site_restrictions(_ocm(200, **kw)))
        for title in ("Public", "Public - Pay At Location", "Unrestricted", "Public - Unrestricted", "Public - Notice Required", "(Unknown)"):
            self.assertEqual(ocm_c(usage={"Title": title, "IsAccessKeyRequired": False, "IsMembershipRequired": False}), [])
        self.assertEqual(ocm_c(usage={"Title": "Public - Unrestricted", "IsAccessKeyRequired": True, "IsMembershipRequired": True}), ["key_required", "membership_required"])
        self.assertEqual(ocm_c(usage={"Title": "Public", "IsAccessKeyRequired": "true", "IsMembershipRequired": 1}, status={"Title": "Operational", "IsOperational": "false"}, sid=True), [])
        for title, exp in (("Private", ["private"]), ("Private - Restricted Access", ["private", "restricted"]), ("Privately Owned - Notice Required", ["private"]), ("Private - For Staff, Visitors or Customers", ["customers", "employees", "private"]), ("Permit holders only", ["permit"]), ("Restricted", ["restricted"]), ("Public - Membership Required", ["membership_required"])):
            self.assertEqual(ocm_c(usage={"Title": title}), exp)
        for sid in (30, 100, 150, 200, 210):
            self.assertEqual(ocm_c(sid=sid, status={"Title": "NonOp", "IsOperational": None}), ["non_operational"])
        self.assertEqual(ocm_c(sid=50, status={"Title": "Operational", "IsOperational": False}), ["non_operational"])
        self.assertEqual(ocm_c(sid=0, status={"Title": "Unknown", "IsOperational": None}), [])

    def test_source_openchargemap_end_to_end(self) -> None:
        pois = [
            _ocm(9001, title="Unrestricted", usage={"Title": "Public - Unrestricted", "IsAccessKeyRequired": False, "IsMembershipRequired": False}),
            _ocm(9002, title="Private Key", usage={"Title": "Permit holders only", "IsAccessKeyRequired": True, "IsMembershipRequired": True}, sid=100, status={"Title": "Not Operational", "IsOperational": False}),
            _ocm(9003, title="Public Notice", usage={"Title": "Public - Notice Required", "IsAccessKeyRequired": False, "IsMembershipRequired": False}),
        ]
        with gzip.open(self._tmp / "ocm_poi.json.gz", "wt", encoding="utf-8") as fh:
            fh.writelines(json.dumps(p) + "\n" for p in pois)
        recs: list = []
        ing.source_openchargemap(recs)
        by_id = {r["raw"]["ID"]: r for r in recs}
        self.assertNotIn("site_restrictions", by_id[9001])
        self.assertNotIn("site_restrictions", by_id[9003])
        self.assertEqual((_codes(by_id[9002]["site_restrictions"]), by_id[9002]["is_free"]), (["key_required", "membership_required", "non_operational", "permit"], True))

    def test_ocm_unicode_digit_status_id_does_not_truncate_ingestion(self) -> None:
        for bad in ("²", "①", "9" * 5000):
            self.assertEqual(sr.extract_ocm_site_restrictions(_ocm(207, sid=bad, status={"Title": "Operational", "IsOperational": True})), [])
        pois = [
            {**_ocm(9101, title="Unicode Status", sid="²", status={"Title": "Operational", "IsOperational": True}), "UsageTypeID": "²"},
            _ocm(9102, title="Valid Private After", usage={"Title": "Private"}),
        ]
        with gzip.open(self._tmp / "ocm_poi.json.gz", "wt", encoding="utf-8") as fh:
            fh.writelines(json.dumps(p) + "\n" for p in pois)
        recs: list = []
        ing.source_openchargemap(recs)
        by_id = {r["raw"]["ID"]: r for r in recs}
        self.assertEqual(sorted(by_id), [9101, 9102])
        self.assertNotIn("site_restrictions", by_id[9101])
        self.assertEqual(_codes(by_id[9102]["site_restrictions"]), ["private"])


class MonotonicMergePreservationTests(unittest.TestCase):
    def _osm(self, tags: dict, price_min: float | None = None) -> dict:
        url = OSM + "777"
        rows: list = []
        ing.add_record(rows, source="OpenStreetMap public tags", source_url=url, name="Mercadona Los Carpinteros", address=TF_ADDR, city="Santa Cruz de Tenerife", lat=TF_LAT, lon=TF_LON, price_min=price_min, connector_labels=["Type 2"], max_power_kw=22.0, reliability="community-free" if price_min == 0 else "community-price-unknown", raw=dict(tags))
        rows[0]["site_restrictions"] = sr.extract_osm_site_restrictions(tags, source_url=url)
        return rows[0]

    def _merge_both(self, a: dict, b: dict) -> tuple[dict, dict]:
        m_ab, c_ab = ing.merge_cross_source_duplicates([_dup(a), _dup(b)])
        m_ba, c_ba = ing.merge_cross_source_duplicates([_dup(b), _dup(a)])
        self.assertEqual((c_ab, c_ba), (1, 1))
        self.assertEqual(m_ab[0]["site_restrictions"], m_ba[0]["site_restrictions"])
        return m_ab[0], m_ba[0]

    def test_osm_survives_mapareve_paid_merge(self) -> None:
        for tag in ("private", "customers"):
            osm = self._osm({"access": tag, "operator": "Repsol"})
            reve = ing.parse_mapareve_public_pages([{"data": [_reve("paid-1", price=0.39)]}])[0]
            m_ab, m_ba = self._merge_both(osm, reve)
            self.assertEqual((m_ab["price_min"], m_ba["price_min"], m_ab["charge_claim"]["source"]), (0.39, 0.39, ing.MAPAREVE_PUBLIC_SOURCE))
            self.assertEqual(_codes(m_ab["site_restrictions"]), [tag])
            d_ab, d_ba = ing.dedupe([_dup(osm), _dup(reve)])[0], ing.dedupe([_dup(reve), _dup(osm)])[0]
            self.assertEqual(d_ab["site_restrictions"], d_ba["site_restrictions"])
            self.assertEqual(_codes(d_ab["site_restrictions"]), [tag])

    def test_cross_source_unions_both_sources(self) -> None:
        osm = self._osm({"access": "customers", "operator": "Repsol"}, price_min=0.0)
        reve = ing.parse_mapareve_public_pages([{"data": [_reve("mix", evses=[_evse("E1", status="OUTOFORDER", rest=["EV_ONLY"]), _evse("E2", rest=["EV_ONLY"])])]}])[0]
        merged, _ = self._merge_both(osm, reve)
        self.assertEqual(merged["price_min"], 0.39)
        self.assertEqual([(e["code"], e["scope"]) for e in merged["site_restrictions"]], [("customers", "site"), ("non_operational", "partial")])

    def test_merge_source_details_filters_wrong_site(self) -> None:
        u1, u2, uw = CT + "p10001/", CT + "p10002/", CT + "p99999/"
        sd = lambda u, d, **kw: {"source_details": {"source_url": u, "notes": []}, "raw": {"detail": d}, **kw}
        base = {"id": "base-1", "name": "Hotel Atlantico", "address": TF_ADDR, "lat": TF_LAT, "lon": TF_LON, "price_min": 0.0}
        dw = _detail(uw, name="Otro Hotel Las Palmas", addr="Calle Triana 99, 35002 Las Palmas", access="Parking privado")
        ia = sd(u1, _detail(u1, access="Abierto al público"), price_min=None, tariff_details={"conditions": ["1h gratis"], "components": [{"type": "TIME", "price": 2.0}]})
        ib = sd(u2, _detail(u2, access="Solo clientes del hotel"), price_min=0.30)
        iw = sd(uw, dw, price_min=0.30, site_restrictions=sr.extract_canarias_site_restrictions(dw, source_url=uw))

        b_ab, b_ba = _dup(base), _dup(base)
        ing.merge_source_details([ia, ib, iw], b_ab)
        ing.merge_source_details([iw, ib, ia], b_ba)
        self.assertEqual(b_ab["site_restrictions"], b_ba["site_restrictions"])
        self.assertEqual(_codes(b_ab["site_restrictions"]), ["customers"])

    def test_rejected_canarias_detail_never_leaks_through_dedupe_or_cross_source_merge(self) -> None:
        def make_osm(name: str, addr: str = TF_ADDR) -> dict:
            rows: list = []
            ing.add_record(rows, source="OpenStreetMap public tags", source_url=OSM + "888", name=name, address=addr, city="Santa Cruz de Tenerife", lat=TF_LAT, lon=TF_LON, price_min=0.30, connector_labels=["Type 2"], max_power_kw=22.0, reliability="community-cost", raw={"access": "yes"})
            return rows[0]

        def make_ct(rid: str, url: str, name: str, addr: str, access: str) -> dict:
            rec = _marker(rid, url, name=name, addr=addr)
            art = ing.FetchArtifact(b"", url, "d.html", "2026-10-19T00:00:00Z", 0, False, False, False)
            enrichment.apply_detail(rec, _detail(url, name=name, addr=addr, access=access), art, ing)
            return rec

        osm_f1 = make_osm("C.C. Martianez Planta -1")
        ct_f2 = make_ct("81", CT + "p81002/", "C.C. Martianez Planta -2", TF_ADDR, "Parking privado, solo empleados")
        ct_gc = make_ct("82", CT + "p82002/", "C.C. Martianez Planta -1", GC_ADDR, "Parking privado, solo empleados")
        ct_match = make_ct("83", CT + "p83001/", "C.C. Martianez Planta -1", TF_ADDR, "Solo clientes del hotel")

        for bad in (ct_f2, ct_gc):
            for pair in ([osm_f1, bad], [bad, osm_f1]):
                d_row = ing.dedupe([_dup(x) for x in pair])[0]
                self.assertNotIn("site_restrictions", d_row)
                m_rows, m_cnt = ing.merge_cross_source_duplicates([_dup(x) for x in pair])
                self.assertEqual(m_cnt, 1)
                self.assertNotIn("site_restrictions", m_rows[0])
            base_copy = _dup(osm_f1)
            ing.record_merged_ids(base_copy, [base_copy, _dup(bad)])
            self.assertNotIn("site_restrictions", base_copy)

        # Matching floor -1 replacement retains customers while rejecting floor -2 private/employees.
        for trio in ([osm_f1, ct_f2, ct_match], [ct_f2, ct_match, osm_f1]):
            d_row = ing.dedupe([_dup(x) for x in trio])[0]
            self.assertEqual(_codes(d_row["site_restrictions"]), ["customers"])


class CanariasOverlaySiteRestrictionsTests(unittest.TestCase):
    def _enriched(self, rid: str, url: str, *, name: str = "Hotel Atlantico", addr: str = TF_ADDR, access: str = "", desc: str = "", ports: int = 2, kw: float = 22.0) -> dict:
        rec = _marker(rid, url, name=name, addr=addr)
        enrichment.apply_detail(rec, _detail(url, name=name, addr=addr, access=access, desc=desc, ports=ports, kw=kw), ing.FetchArtifact(b"", url, "d.html", "2026-10-19T00:00:00Z", 0, False, False, False), ing)
        return rec

    def _overlay(self, old: dict, fresh: list[dict]) -> dict:
        return enrichment.overlay_payload({"records": [old]}, fresh, ing)[0]["records"][0]

    def test_apply_detail_restrictions_and_public_safe(self) -> None:
        r = self._enriched("10", CT + "p10010/", name="Hotel Sol", access="EN CONSTRUCCIÓN", desc="Solo clientes del hotel")
        self.assertEqual(_codes(r["site_restrictions"]), ["customers", "non_operational"])
        o = self._enriched("11", CT + "p10011/", name="Plaza Libre", access="Abierto al público, sin restricción", desc="No es privado")
        self.assertNotIn("site_restrictions", o)

    def test_overlay_multi_marker_order_independent(self) -> None:
        old = _marker("50", CT + "p50001/")
        old["merged_ids"] = ["a-rich", "a-rest"]
        ca = self._enriched("50", CT + "p50001/", access="Abierto al público")
        ca["id"], ca["connectors"] = "a-rich", [_conn("CCS2", 1, 50.0, ca["source_url"]), _conn("Type 2", 2, 22.0, ca["source_url"])]
        cb = self._enriched("50", CT + "p50002/", access="Solo clientes del hotel", ports=1, kw=7.4)
        cb["id"] = "a-rest"
        r_ab, r_ba = self._overlay(old, [_dup(ca), _dup(cb)]), self._overlay(old, [_dup(cb), _dup(ca)])
        self.assertEqual((r_ab["max_power_kw"], r_ab["site_restrictions"]), (22.0, r_ba["site_restrictions"]))
        self.assertEqual(_codes(r_ab["site_restrictions"]), ["customers"])

    def test_overlay_rejects_cross_island_contamination(self) -> None:
        old = _marker("60", CT + "p60001/")
        old["merged_ids"] = ["a-tf", "a-gc"]
        valid_tf = self._enriched("60", CT + "p60001/", access="Abierto al público")
        valid_tf["id"] = "a-tf"
        bogus_gc = self._enriched("60", CT + "p60099/", addr=GC_ADDR, access="Parking privado, solo empleados")
        bogus_gc["id"], bogus_gc["connectors"] = "a-gc", [_conn("CCS2", 2, 150.0, bogus_gc["source_url"]), _conn("Type 2", 2, 22.0, bogus_gc["source_url"])]
        row = self._overlay(old, [bogus_gc, valid_tf])
        self.assertNotIn("site_restrictions", row)
        self.assertEqual(row["address"], TF_ADDR)
        bogus_far = {**bogus_gc, "lat": 28.1235, "lon": -15.4363}
        self.assertNotIn("site_restrictions", self._overlay(old, [bogus_far, valid_tf]))

    def test_overlay_preserves_baseline_restrictions(self) -> None:
        old = _marker("70", CT + "p70001/")
        old["site_restrictions"] = sr.extract_osm_site_restrictions({"access": "private"}, source_url=OSM + "70")
        self.assertEqual(_codes(self._overlay(old, [self._enriched("70", CT + "p70001/", access="Abierto al público")])["site_restrictions"]), ["private"])

    def test_overlay_rejects_street_number_and_postcode_conflicts_and_is_deterministic(self) -> None:
        # Natural alias via dedupe() for public Calle Real 10 refreshed with conflicting Calle Real 92 (private).
        m1 = _marker("90", CT + "p90010/", name="Hotel Atlantico", addr=TF_ADDR)
        m2 = _marker("91", CT + "p90092/", name="Hotel Atlantico", addr="Calle Real 92, 38003 Santa Cruz de Tenerife")
        baseline_row = ing.dedupe([m1, m2])[0]
        good_10 = self._enriched("90", CT + "p90010/", name="Hotel Atlantico", addr=TF_ADDR, access="Abierto al público")
        bad_92 = self._enriched("91", CT + "p90092/", name="Hotel Atlantico", addr="Calle Real 92, 38003 Santa Cruz de Tenerife", access="Parking privado")
        bad_92["id"] = m2["id"]
        bad_pc = self._enriched("91", CT + "p90093/", name="Otro Sitio", addr="Avenida Anaga 5, 38001 Santa Cruz de Tenerife", access="Parking privado")
        bad_pc["id"] = m2["id"]

        for bad in (bad_92, bad_pc):
            for order in ([good_10, bad], [bad, good_10]):
                row = self._overlay(baseline_row, [_dup(x) for x in order])
                self.assertNotIn("site_restrictions", row)
                self.assertEqual(row["address"], TF_ADDR)
            # Only conflicting marker -> held, baseline preserved without contamination.
            cand, rep = enrichment.overlay_payload({"records": [_dup(baseline_row)]}, [_dup(bad)], ing)
            self.assertEqual(rep["primary_identity_held"], [baseline_row["id"]])
            self.assertNotIn("site_restrictions", cand["records"][0])

        # Equal-hardware matched contributions select identical metadata/sources in either order.
        old = _marker("95", CT + "p95001/")
        old["merged_ids"] = ["eq-a", "eq-b"]
        ea = self._enriched("95", CT + "p95001/", name="Hotel Atlantico Norte", addr=TF_ADDR, access="Abierto al público")
        eb = self._enriched("95", CT + "p95002/", name="Hotel Atlantico Sur", addr="Calle Real, 10, 38003 Santa Cruz de Tenerife", access="Solo clientes")
        ea["id"], eb["id"] = "eq-a", "eq-b"
        r_ab = self._overlay(old, [_dup(ea), _dup(eb)])
        r_ba = self._overlay(old, [_dup(eb), _dup(ea)])
        self.assertEqual((r_ab["name"], r_ab["address"], r_ab["sources"], r_ab["site_restrictions"]), (r_ba["name"], r_ba["address"], r_ba["sources"], r_ba["site_restrictions"]))
        self.assertEqual(_codes(r_ab["site_restrictions"]), ["customers"])


class ServerContractCompatibilityTests(unittest.TestCase):
    def test_compact_and_summary_server_contract(self) -> None:
        r = sr.extract_osm_site_restrictions({"access": "private"}, source_url=OSM + "42")
        st = {"id": "intel_1", "name": "Test", "lat": 39.47, "lon": -0.37, "price_min": 0.39, "is_free": False, "is_cheap": False, "source": "OSM", "source_url": OSM + "42", "sources": [{"name": "OSM", "url": OSM + "42"}], "raw": {"access": "private"}, "site_restrictions": r}
        compact, summary = server.compact_station_for_ui(st), server.summary_station_for_ui(st, "snap")
        self.assertEqual(compact["site_restrictions"], r)
        self.assertNotIn("raw", compact)
        self.assertNotIn("site_restrictions", summary)
        self.assertEqual(summary["id"], "intel_1")


if __name__ == "__main__":
    unittest.main()
