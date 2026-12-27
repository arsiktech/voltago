#!/usr/bin/env python3
"""Crawlable Spanish city and station pages, and the dynamic sitemap."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import ingest_sources as ing  # noqa: E402
from scripts import seo_pages as sp  # noqa: E402


def station(id_: str, *, city: str = "València", sources=("DGT National Access Point charging registry",), price=None,
            free=False, name: str = "Estación Test", lat: float = 39.47) -> dict:
    return {
        "id": id_, "name": name, "address": "Carrer de Colón, 1", "city": city, "lat": lat, "lon": -0.37,
        "price_min": 0.0 if free else price, "is_free": free, "connector_labels": ["Type 2", "CCS2"], "max_power_kw": 50,
        "total_evse": 4, "charge_claim": {"source": sources[0]}, "raw": {"operator": "Iberdrola"},
        "sources": [{"name": name_, "url": "https://example.test/s", "evidence": "Listed.", "license": "CC BY"} for name_ in sources],
    }


def city_rows(n: int, city: str = "València") -> list:
    return [station(f"s{i}", city=city) for i in range(n)]


class SeoPagesTests(unittest.TestCase):
    def test_station_pages_only_for_corroborated_or_priced_stations(self) -> None:
        self.assertFalse(sp.has_page(station("a")))
        self.assertTrue(sp.has_page(station("b", sources=("DGT National Access Point charging registry", "OpenStreetMap public tags"))))
        self.assertTrue(sp.has_page(station("c", price=0.39)))
        self.assertTrue(sp.has_page(station("d", free=True)))

    def test_cities_need_five_stations_and_placeholders_are_not_cities(self) -> None:
        index = sp.SiteIndex(city_rows(5) + city_rows(4, "Alzira") + city_rows(6, "Spain"), "2026-10-24T19:55:00Z")
        self.assertEqual(list(index.cities), ["valencia"])
        self.assertEqual(index.city_names["valencia"], "València")

    def test_station_slug_is_stable_and_url_safe(self) -> None:
        slug = sp.station_slug(station("intel_x_1", name="Ñandú — Plaça Major!"))
        self.assertEqual(slug, sp.station_slug(station("intel_x_1", name="Ñandú — Plaça Major!")))
        self.assertRegex(slug, r"^nandu-placa-major-[0-9a-f]{8}$")

    def test_pages_never_claim_a_price_or_live_status_that_no_source_gives(self) -> None:
        record = station("p", sources=("DGT National Access Point charging registry", "OpenStreetMap public tags"))
        index = sp.SiteIndex(city_rows(5) + [record], None)
        page = sp.render_station(index, sp.station_digest(record))
        self.assertIn("Ninguna fuente publica el precio", page)
        self.assertIn("La disponibilidad en directo no se muestra aquí", page)
        self.assertNotIn("Disponible ahora", page)

    def test_free_claim_names_its_source(self) -> None:
        record = station("f", free=True, sources=("Feníe Energía public map (Gratuitos)",))
        index = sp.SiteIndex([record], None)
        self.assertIn("Gratis según Feníe Energía public map (Gratuitos)", sp.render_station(index, sp.station_digest(record)))

    def test_pages_declare_both_color_schemes_to_the_browser(self) -> None:
        # The CSS has dark colours; without the declaration the browser keeps its own UI light.
        index = sp.SiteIndex(city_rows(5), None)
        for page in (sp.render_index(index), sp.route(index, "/cargadores/atlantis")[2]):
            self.assertIn('<meta name="color-scheme" content="light dark">', page.split("<style>")[0])
            self.assertIn(":root{color-scheme:light dark}", page)

    def test_a_price_says_when_its_source_was_fetched(self) -> None:
        record = station("d", price=0.51, sources=("MapaREVE public OCPI snapshot",))
        record["sources"][0]["source_fetched_at"] = "2026-10-20T19:38:36Z"
        self.assertEqual(sp.price_text(record), "Desde 0.51 €/kWh según MapaREVE public OCPI snapshot (dato del 2026-10-20).")

    def test_hostile_text_is_escaped_including_json_ld(self) -> None:
        record = station("x", price=0.2, name='Evil</script><script>alert(1)</script>"')
        index = sp.SiteIndex([record], None)
        page = sp.render_station(index, sp.station_digest(record))
        self.assertNotIn("<script>alert(1)", page)
        self.assertEqual(page.count("</script>"), 1)  # only the JSON-LD block closes

    def test_sitemap_lists_home_index_cities_and_station_pages(self) -> None:
        priced = station("q", price=0.3)
        index = sp.SiteIndex(city_rows(5) + [priced], "2026-10-24T19:55:00Z")
        sitemap = sp.render_sitemap(index)
        for expected in (
            "https://voltago.app/",
            "https://voltago.app/cargadores",
            "https://voltago.app/changelog/",
            "https://voltago.app/coverage/",
            "https://voltago.app/calculadora-coste-recarga/",
            "https://voltago.app/comparar/electromaps/",
            "https://voltago.app/casos-de-uso/",
            "https://voltago.app/cargadores/valencia",
            f"https://voltago.app/cargador/{sp.station_slug(priced)}",
        ):
            self.assertIn(f"<loc>{expected}</loc>", sitemap)
        self.assertIn("<lastmod>2026-10-24</lastmod>", sitemap)
        self.assertEqual(sitemap.count("<loc>"), 9)

    def test_compare_electromaps_is_honest_and_grounded(self) -> None:
        index = sp.SiteIndex(city_rows(5), "2026-11-27T18:38:35Z")
        for path in ("/comparar/electromaps/", "/comparar/electromaps"):
            status, ctype, page, _headers = sp.route(index, path)
            self.assertEqual(status, 200, path)
            self.assertEqual(ctype, "text/html; charset=utf-8")
            self.assertIn('<link rel="canonical" href="https://voltago.app/comparar/electromaps/">', page)
            self.assertIn("Electromaps", page)
            self.assertIn("PlugShare", page)
            self.assertIn("no inicia ni cobra recargas", page)
            self.assertIn('href="/coverage/"', page)
            self.assertIn('<meta name="color-scheme" content="light dark">', page)
            self.assertIn('href="/calculadora-coste-recarga/"', page)

    def test_use_cases_covers_tenerife_canarias_dynamically(self) -> None:
        tenerife_rows = [
            dict(
                station(f"tf{i}", city="Adeje", price=0.38 if i < 2 else None, free=(i == 2),
                        sources=("Canarias te recarga public map", "MapaREVE public OCPI snapshot"),
                        lat=28.12),
                lon=-16.73,
                max_power_kw=50 if i == 0 else 22,
            )
            for i in range(5)
        ]
        gc_row = dict(
            station("gc1", city="Telde", price=0.32, sources=("Canarias te recarga public map",), lat=27.99),
            lon=-15.42,
            max_power_kw=50,
        )
        index = sp.SiteIndex(tenerife_rows + [gc_row], "2026-11-27T18:38:35Z")
        status, _, page, _ = sp.route(index, "/casos-de-uso/")
        self.assertEqual(status, 200)
        self.assertIn('<link rel="canonical" href="https://voltago.app/casos-de-uso/">', page)
        self.assertIn("Tenerife", page)
        self.assertIn("Canarias te recarga", page)
        self.assertIn('href="/cargadores/adeje"', page)
        self.assertIn("Gran Canaria", page)
        self.assertIn('href="/calculadora-coste-recarga/"', page)
        self.assertIn("Rango publicado", page)
        self.assertIn("0,32 €/kWh", page)

        # Sample datasets without Canary rows degrade honestly with no broken island city links.
        mainland_index = sp.SiteIndex(city_rows(5), "2026-10-07T10:38:22Z")
        status_m, _, mainland_page, _ = sp.route(mainland_index, "/casos-de-uso")
        self.assertEqual(status_m, 200)
        self.assertIn("Canarias te recarga", mainland_page)
        self.assertNotIn('href="/cargadores/adeje"', mainland_page)

    def test_p1_1_mapareve_end_to_end_max_price_from_raw_energy_prices(self) -> None:
        # Real MapaREVE OCPI payload -> parse_mapareve_public_pages -> dedupe -> merge_cross_source_duplicates
        reve_page = [{
            "data": [{
                "id": "reve-multi-1",
                "name": "DISA CRISTIANOS I",
                "address": "Av. Juan Carlos I, 10",
                "postal_code": "38650",
                "coordinates": {"latitude": "28.0533811", "longitude": "-16.7156587"},
                "status": "AVAILABLE",
                "total_evse": 1,
                "owner": {"name": "DISA ENERGÍA", "website": "https://disagrupo.es"},
                "evses": [{
                    "evse_id": "ES*DIS*E001*1",
                    "status": "AVAILABLE",
                    "status_updated_at": "2026-11-20T12:00:00Z",
                    "connectors": [{
                        "id": "conn-1",
                        "standard": "IEC_62196_T2_COMBO",
                        "format": "CABLE",
                        "max_electric_power": 50000,
                        "tariffs": [{
                            "tariff": {
                                "id": "t-1",
                                "currency": "EUR",
                                "elements": [{
                                    "price_components": [
                                        {"type": "ENERGY", "price": 0.25},
                                        {"type": "ENERGY", "price": 0.38},
                                    ]
                                }],
                            }
                        }],
                    }],
                }],
            }],
            "pagination": {"page": 1, "per_page": 20, "next": None, "total_count": 1, "total_pages": 1},
        }]
        parsed = ing.parse_mapareve_public_pages(reve_page)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["price_min"], 0.25)
        self.assertEqual(parsed[0]["raw"]["energy_prices"], [0.25, 0.38])

        # Also exercise cross-source merge with a higher-reliability DGT geometry-only row
        dgt_row = {
            **station("dgt_disa_1", city="Arona", sources=("DGT National Access Point charging registry",),
                      price=None, name="DISA CRISTIANOS I", lat=28.0533811),
            "lon": -16.7156587,
            "source": "DGT National Access Point charging registry",
            "source_url": "https://nap.dgt.es/s/disa-1",
            "reliability": "official-registry",
            "charge_claim": None,
            "connectors": [],
            "connector_labels": [],
            "max_power_kw": None,
        }
        deduped = ing.dedupe([dgt_row, parsed[0]])
        merged, _ = ing.merge_cross_source_duplicates(deduped)

        for label, rows in (("standalone", parsed), ("merged", merged)):
            with self.subTest(case=label):
                index = sp.SiteIndex(rows, "2026-11-27T18:38:35Z")
                self.assertAlmostEqual(index.price_stats["unconditional"]["max_eur"], 0.38, places=4)
                status, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
                self.assertEqual(status, 200)
                self.assertIn("0,38 €/kWh", page)
                self.assertIn("19,00 €", page)   # 50 kWh * 0.38, not 12,50 €

    def test_p1_2_osm_power_rating_note_and_outliers_excluded(self) -> None:
        # Ingest parser must not turn power ratings ("14,4kw", "22 kW") into €/kWh prices
        self.assertIsNone(ing.price_from_text("14,4kw"))
        self.assertIsNone(ing.price_from_text("14,4 kW"))
        self.assertIsNone(ing.price_from_text("22,0 kWp"))
        self.assertAlmostEqual(ing.price_from_text("0,25€/kWh"), 0.25)
        self.assertAlmostEqual(ing.price_from_text("€0.35 / kWh"), 0.35)
        self.assertAlmostEqual(ing.price_from_text("0.19/kWh"), 0.19)

        # Already-ingested Rubí 12 kW OSM row carrying price_min=14.4 from note "14,4kw"
        rubi_osm = {
            **station("osm_rubi", city="Rubí", sources=("OpenStreetMap public tags",), price=14.4, name="Rubí 12 kW", lat=41.49),
            "lon": 2.03,
            "free_condition": "14,4kw",
            "charge_claim": {"source": "OpenStreetMap public tags", "price_min": 14.4, "summary": "note: 14,4kw"},
            "raw": {"tags": {"note": "14,4kw"}},
            "sources": [{"name": "OpenStreetMap public tags", "url": "https://osm.test/1", "evidence": "OSM note 14,4kw"}],
        }
        # Low-power note ("3,7kw") <= 5.0 €/kWh must also be rejected as a power rating
        low_kw_osm = {
            **station("osm_lowkw", city="Rubí", sources=("OpenStreetMap public tags",), price=3.7, name="Schuko 3,7kw", lat=41.49),
            "lon": 2.04,
            "free_condition": "3,7kw",
            "charge_claim": {"source": "OpenStreetMap public tags", "price_min": 3.7, "summary": "note: 3,7kw"},
            "raw": {"tags": {"note": "3,7kw"}},
        }
        # Implausible >5.0 €/kWh outlier even without a kW note
        outlier = station("out1", city="Madrid", price=9.90, sources=("OpenStreetMap public tags",), lat=40.42)
        valid = station("ok1", city="València", price=0.35, sources=("MapaREVE public OCPI snapshot",))

        index = sp.SiteIndex([rubi_osm, low_kw_osm, outlier, valid], "2026-11-27T18:38:35Z")
        self.assertEqual(index.price_stats["unconditional"]["count"], 1)
        self.assertAlmostEqual(index.price_stats["unconditional"]["max_eur"], 0.35, places=4)
        self.assertEqual(index.price_stats["excluded_outlier_count"], 3)
        _, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
        self.assertNotIn("14,40 €/kWh", page)
        self.assertNotIn("720,00 €", page)
        self.assertNotIn("3,70 €/kWh", page)
        self.assertNotIn("9,90 €/kWh", page)
        self.assertIn("5,00 €/kWh", page)  # documents the transparent outlier cap

    def test_part2_conditional_only_catalogue_shows_unavailable_not_022(self) -> None:
        endolla_rows = [
            {
                **station(f"end{i}", city="Barcelona", price=0.22, sources=("Barcelona Endolla open data",)),
                "charge_claim": {
                    "type": "cheap",
                    "source": "Endolla official conditional tariff",
                    "price_min": 0.22,
                    "summary": "€0.22/kWh applies only to normal charging in a B:SM car park during 00:00–07:59 with a subscription.",
                },
            }
            for i in range(4)
        ]
        em_rows = [
            station(f"em{i}", city="València", price=0.20, sources=("Electromaps web-map API",))
            for i in range(3)
        ]
        index = sp.SiteIndex(endolla_rows + em_rows, "2026-11-27T18:38:35Z")
        self.assertEqual(index.price_stats["unconditional"]["count"], 0)
        _, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
        self.assertIn('id="calc-price"', page)
        self.assertIn('value=""', page)
        self.assertNotIn('value="0.22"', page)
        self.assertNotIn('value="0.20"', page)
        self.assertNotIn("Costes orientativos con los datos del catálogo", page)
        self.assertIn("Sin tarifa general", page)
        self.assertIn("no contiene actualmente tarifas generales sin condiciones", page)

    def test_part2_rounding_parity_half_up_server_and_js(self) -> None:
        self.assertEqual(sp._eur(0.305 * 25), "7,63 €")
        self.assertEqual(sp._eur(0.3225 * 50), "16,13 €")
        self.assertEqual(sp._eur(0.035 * 30), "1,05 €")
        self.assertEqual(sp._eur(0.305 * 50), "15,25 €")

        s1 = station("r1", price=0.30, sources=("MapaREVE public OCPI snapshot",))
        s2 = station("r2", price=0.31, sources=("MapaREVE public OCPI snapshot",))
        index = sp.SiteIndex([s1, s2], "2026-11-27T18:38:35Z")
        _, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
        self.assertIn("7,63 €", page)   # 25 kWh * 0.305 half-up
        self.assertIn("15,25 €", page)  # 50 kWh * 0.305

        # Execute the rendered JS fmtEur function in Node to prove cent-for-cent parity with Python _eur
        script_body = page.split("<script>", 1)[1].split("</script>", 1)[0]
        fmt_idx = script_body.index("function fmtEur")
        update_idx = script_body.index("function update")
        fmt_js = script_body[fmt_idx:update_idx]
        js_check = (
            fmt_js
            + "console.log(JSON.stringify(["
            + "fmtEur(0.305*25), fmtEur(0.3225*50), fmtEur(0.035*30), fmtEur(0.305*50), fmtEur(0.005*1)"
            + "]));"
        )
        out = subprocess.run(["node", "-e", js_check], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), ["7,63 €", "16,13 €", "1,05 €", "15,25 €", "0,01 €"])

    def test_part2_merged_record_undated_tariff_does_not_inherit_geometry_date(self) -> None:
        merged = {
            **station("m_date", city="València", price=0.35,
                      sources=("DGT National Access Point charging registry", "MapaREVE public OCPI snapshot")),
            "source": "DGT National Access Point charging registry",
            "source_fetched_at": "2026-11-20T10:00:00Z",
            "charge_claim": {"source": "MapaREVE public OCPI snapshot", "price_min": 0.35},
            "sources": [
                {"name": "DGT National Access Point charging registry", "url": "https://nap.dgt.es/1",
                 "source_fetched_at": "2026-11-20T10:00:00Z"},
                {"name": "MapaREVE public OCPI snapshot", "url": "https://mapareve.es/1"},
            ],
        }
        src_name, src_date = sp._price_source(merged)
        self.assertEqual(src_name, "MapaREVE public OCPI snapshot")
        self.assertIsNone(src_date)
        index = sp.SiteIndex([merged], "2026-11-27T18:38:35Z")
        _, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
        sources_section = page.split("Fuentes que aportan estas tarifas", 1)[1]
        self.assertNotIn("2026-11-20", sources_section)
        self.assertNotIn(">2026-11-27<", sources_section)
        self.assertIn("Fecha desconocida", sources_section)

    def test_part2_station_count_caption_matches_reference_count(self) -> None:
        endolla_rows = [
            {
                **station(f"end{i}", city="Barcelona", price=0.22, sources=("Barcelona Endolla open data",)),
                "charge_claim": {
                    "type": "cheap",
                    "source": "Endolla official conditional tariff",
                    "price_min": 0.22,
                    "summary": "€0.22/kWh applies only during 00:00–07:59 with a subscription.",
                },
            }
            for i in range(4)
        ]
        em_rows = [station(f"em{i}", price=0.20, sources=("Electromaps web-map API",)) for i in range(2)]
        uncond = [
            station("u1", price=0.40, sources=("MapaREVE public OCPI snapshot",)),
            station("u2", price=0.45, sources=("MapaREVE public OCPI snapshot",)),
            station("u3", price=0.50, sources=("MapaREVE public OCPI snapshot",)),
        ]
        index = sp.SiteIndex(endolla_rows + em_rows + uncond, "2026-11-27T18:38:35Z")
        _, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
        self.assertNotIn("Mediana publicada", page)
        self.assertIn('value="0.45"', page)
        self.assertIn("sobre las 3 estaciones de referencia", page)
        self.assertNotIn("sobre las 9 estaciones", page)
        self.assertIn("excluidas 6", page)

    def test_part2_dc_below_43kw_and_subcent_multiplication(self) -> None:
        dc24 = dict(
            station("dc24", price=0.45, sources=("MapaREVE public OCPI snapshot",)),
            connector_labels=["CCS2"],
            max_power_kw=24,
        )
        index = sp.SiteIndex([dc24], "2026-11-27T18:38:35Z")
        self.assertEqual(index.price_stats["ac"]["count"], 0)
        self.assertEqual(index.price_stats["fast"]["count"], 1)

        low = station("low1", price=0.035, sources=("València OpenData",))
        low_index = sp.SiteIndex([low], "2026-11-27T18:38:35Z")
        _, _, low_page, _ = sp.route(low_index, "/calculadora-coste-recarga/")
        self.assertIn('value="0.035"', low_page)
        self.assertIn("1,05 €", low_page)

    def test_r1_p1_1_valencia_committed_tariffs_survive_reingest(self) -> None:
        # Use the real committed València OpenData items from data/free_intelligence.json
        data = json.loads((ROOT / "data" / "free_intelligence.json").read_text(encoding="utf-8"))
        val_rows = [r for r in data["records"] if r.get("source") == "València OpenData"]
        self.assertEqual(len(val_rows), 12)
        features = []
        for row in val_rows:
            for item in (row.get("raw") or {}).get("items") or []:
                features.append({
                    "attributes": dict(item),
                    "geometry": {"x": row["lon"], "y": row["lat"]},
                })
        payload = json.dumps({"features": features}).encode("utf-8")
        reingested = []
        with patch.object(ing, "cached_fetch", return_value=payload):
            ing.source_valencia_municipal(reingested)
        self.assertEqual(len(reingested), 12)
        for rec in reingested:
            self.assertIn(rec["price_min"], (0.07, 0.19), rec.get("name"))
            self.assertEqual((rec.get("charge_claim") or {}).get("type"), "cheap")
        self.assertAlmostEqual(ing.price_from_text("0,19 €/kWp"), 0.19)
        self.assertAlmostEqual(ing.price_from_text("0,07€/kWp"), 0.07)
        self.assertAlmostEqual(ing.price_from_text("EUR 0.45/kW h"), 0.45)

    def test_r1_p1_2_calculator_uses_text_decimal_input_and_parses_spanish_comma(self) -> None:
        index = sp.SiteIndex([station("v1", price=0.19, sources=("València OpenData",))], "2026-11-27T18:38:35Z")
        _, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
        self.assertNotIn('type="number"', page)
        for field_id in ("calc-kwh", "calc-price", "calc-cons"):
            self.assertIn(f'id="{field_id}" type="text" inputmode="decimal"', page)
        script_body = page.split("<script>", 1)[1].split("</script>", 1)[0]
        p_idx = script_body.index("function parseRaw")
        u_idx = script_body.index("function update")
        helpers_js = script_body[p_idx:u_idx]
        js_probe = (
            helpers_js
            + "const el = v => ({value: v});"
            + "console.log(JSON.stringify({"
            + "comma: fmtEur(30 * parseRaw(el('0,39')).val),"
            + "dot: fmtEur(30 * parseRaw(el('0.39')).val),"
            + "tie: fmtEur(25 * parseRaw(el('0,305')).val),"
            + "neg: parseRaw(el('-10')).invalid,"
            + "sci: parseRaw(el('1e308')).invalid,"
            + "alpha: parseRaw(el('abc')).invalid,"
            + "multi: parseRaw(el('1,2,3')).invalid"
            + "}));"
        )
        out = json.loads(subprocess.run(["node", "-e", js_probe], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out, {
            "comma": "11,70 €", "dot": "11,70 €", "tie": "7,63 €",
            "neg": True, "sci": True, "alpha": True, "multi": True,
        })

    def test_r1_p1_3_nonempty_dgt_merge_preserves_mapareve_max_price(self) -> None:
        reve_page = [{
            "data": [{
                "id": "reve-dgt-1",
                "name": "DISA CRISTIANOS I",
                "address": "Av. Juan Carlos I, 10",
                "postal_code": "38650",
                "coordinates": {"latitude": "28.0533811", "longitude": "-16.7156587"},
                "status": "AVAILABLE",
                "total_evse": 1,
                "owner": {"name": "DISA ENERGÍA", "website": "https://disagrupo.es"},
                "evses": [{
                    "evse_id": "ES*DIS*E001*1",
                    "status": "AVAILABLE",
                    "status_updated_at": "2026-11-20T12:00:00Z",
                    "connectors": [{
                        "id": "conn-1",
                        "standard": "IEC_62196_T2_COMBO",
                        "format": "CABLE",
                        "max_electric_power": 50000,
                        "tariffs": [{
                            "tariff": {
                                "id": "t-1",
                                "currency": "EUR",
                                "elements": [{
                                    "price_components": [
                                        {"type": "ENERGY", "price": 0.25},
                                        {"type": "ENERGY", "price": 0.38},
                                    ]
                                }],
                            }
                        }],
                    }],
                }],
            }],
            "pagination": {"page": 1, "per_page": 20, "next": None, "total_count": 1, "total_pages": 1},
        }]
        parsed = ing.parse_mapareve_public_pages(reve_page)
        # Real DGT NAP record WITH non-empty official hardware inventory (overwrites MapaREVE connectors on merge)
        dgt_nonempty = {
            **station("dgt_real_1", city="Arona", sources=("DGT National Access Point charging registry",),
                      price=None, name="DISA CRISTIANOS I", lat=28.0533811),
            "lon": -16.7156587,
            "source": "DGT National Access Point charging registry",
            "source_url": "https://nap.dgt.es/s/disa-real-1",
            "reliability": "official-charger-location-price-unknown",
            "raw": {"official_hardware_inventory": True, "operator": "DISA ENERGÍA"},
            "charge_claim": None,
            "connectors": [
                {"type": "CCS2", "count": 2, "power_kw": 50.0, "source_url": "https://nap.dgt.es/s/disa-real-1"},
            ],
            "connector_labels": ["CCS2"],
            "max_power_kw": 50.0,
        }
        deduped = ing.dedupe([dict(dgt_nonempty), dict(parsed[0])])
        merged, _ = ing.merge_cross_source_duplicates(deduped)
        # Also test cross-source merge directly at ~15m offset (bypassing exact-coord dedupe)
        dgt_offset = {**dgt_nonempty, "id": "dgt_real_2", "lat": 28.05348}
        cross_merged, _ = ing.merge_cross_source_duplicates([dgt_offset, dict(parsed[0])])

        for label, rows in (("dedupe+merge", merged), ("cross-merge", cross_merged)):
            with self.subTest(case=label):
                index = sp.SiteIndex(rows, "2026-11-27T18:38:35Z")
                self.assertAlmostEqual(index.price_stats["unconditional"]["max_eur"], 0.38, places=4)
                _, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
                self.assertIn("0,38 €/kWh", page)
                self.assertIn("19,00 €", page)

    def test_r1_p1_4_mixed_connectors_attribute_ac_dc_strictly_and_free_ac_does_not_hide_paid_dc(self) -> None:
        mixed_paid = {
            **station("mix1", price=0.25, sources=("MapaREVE public OCPI snapshot",)),
            "connector_labels": ["Type 2", "CCS2"],
            "max_power_kw": 50.0,
            "connectors": [
                {"type": "Type 2", "power_kw": 22.0, "raw": {"energy_prices": [0.25]}},
                {"type": "CCS2", "power_kw": 50.0, "raw": {"energy_prices": [0.38]}},
            ],
        }
        idx_paid = sp.SiteIndex([mixed_paid], "2026-11-27T18:38:35Z")
        self.assertAlmostEqual(idx_paid.price_stats["unconditional_ac"]["median_eur"], 0.25, places=4)
        self.assertAlmostEqual(idx_paid.price_stats["unconditional_fast"]["median_eur"], 0.38, places=4)

        mixed_free_ac = {
            **station("mix2", free=True, sources=("MapaREVE public OCPI snapshot",)),
            "connector_labels": ["Type 2", "CCS2"],
            "max_power_kw": 50.0,
            "connectors": [
                {"type": "Type 2", "power_kw": 22.0, "raw": {"energy_prices": [0.0]}},
                {"type": "CCS2", "power_kw": 50.0, "raw": {"energy_prices": [0.38]}},
            ],
        }
        idx_mixed = sp.SiteIndex([mixed_free_ac], "2026-11-27T18:38:35Z")
        self.assertEqual(idx_mixed.price_stats["unconditional"]["count"], 1)
        self.assertAlmostEqual(idx_mixed.price_stats["unconditional_fast"]["median_eur"], 0.38, places=4)
        self.assertEqual(idx_mixed.price_stats["unconditional_ac"]["count"], 0)
        _, _, page, _ = sp.route(idx_mixed, "/calculadora-coste-recarga/")
        self.assertIn("0,38 €/kWh", page)

    def test_r1_p1_5_canarias_structured_conditional_tariff_excluded_from_reference(self) -> None:
        from scripts import canarias_details as cd
        from scripts import canarias_enrichment as ce

        url = "https://canariasterecarga.com/es/p-socios-1/"
        html_doc = (
            '<div id="page-header"><div class="page-title"><h1>Punto de Recarga – Club Socios</h1></div></div>'
            '<div id="page-content"><h1>Localización</h1><p>Calle Real 1</p>'
            '<h1>Conectores <span>2 plazas</span></h1><p>Type 2 x2 22 kW</p>'
            '<h1>Tarifa</h1><p>0,22 €/kWh solo socios con abono mensual</p></div>'
        )
        detail = cd.parse_canarias_detail(html_doc, url, fetched_at="2026-11-20T10:00:00Z")
        self.assertTrue(detail["recognized"])
        self.assertFalse(detail["tariff"]["usable_as_simple_energy_price"])
        self.assertTrue(detail["tariff"]["conditions"])

        rec = {
            "id": "canarias_socios_1",
            "name": "Estación Club Socios",
            "address": "Calle Real 1",
            "city": "Adeje",
            "lat": 28.12,
            "lon": -16.73,
            "source": ce.SOURCE,
            "source_url": url,
            "reliability": "directory-page",
            "price_min": None,
            "is_free": False,
            "connector_labels": ["Type 2"],
            "max_power_kw": 22.0,
            "raw": {"source_record_id": "socios-1"},
            "sources": [{"name": ce.SOURCE, "url": url, "evidence": "Listed."}],
            "source_integration": {},
        }
        artifact = ing.FetchArtifact(b"html", url, "canarias_details/x.html", "2026-11-20T10:00:00Z", 0, False, False, False, None)
        ce.apply_detail(rec, detail, artifact, ing)
        deduped = ing.dedupe([rec])
        merged, _ = ing.merge_cross_source_duplicates(deduped)
        index = sp.SiteIndex(merged, "2026-11-27T18:38:35Z")
        self.assertEqual(index.price_stats["unconditional"]["count"], 0)
        _, _, page, _ = sp.route(index, "/calculadora-coste-recarga/")
        self.assertNotIn('value="0.22"', page)
        self.assertIn('value=""', page)
        self.assertIn("Sin tarifa general", page)

    def test_r1_p1_6_currency_unit_sign_and_inequality_validation(self) -> None:
        # Non-EUR OCPI currency (USD 0.84) must be rejected by mapareve_energy_prices
        usd_connector = {
            "id": "conn-usd",
            "standard": "IEC_62196_T2_COMBO",
            "max_electric_power": 50000,
            "tariffs": [{
                "tariff": {
                    "id": "t-usd",
                    "currency": "USD",
                    "elements": [{"price_components": [{"type": "ENERGY", "price": 0.84}]}],
                }
            }],
        }
        self.assertEqual(ing.mapareve_energy_prices(usd_connector), [])

        # Text price parser validation
        for bad in ("-0.39 €/kWh", "$0.45/kWh", "USD 0.45/kWh", "0.35 €/kW", ">5.00 €/kWh", "<=0.25 €/kWh", "14,4kw", "22,0 kWp"):
            self.assertIsNone(ing.price_from_text(bad), f"Expected None for {bad!r}")
        for good, expected in (("0,19 €/kWp", 0.19), ("0,07€/kWp", 0.07), ("0,39 €/kWh", 0.39), ("EUR 0.45/kW h", 0.45)):
            self.assertAlmostEqual(ing.price_from_text(good), expected, msg=f"Failed for {good!r}")

        # Defensive rejection in seo_pages for already-ingested bad records
        bad_records = [
            {**station("b_usd", price=0.84, sources=("MapaREVE public OCPI snapshot",)), "currency": "USD"},
            {**station("b_neg", price=0.39, sources=("OpenStreetMap public tags",)),
             "charge_claim": {"source": "OpenStreetMap public tags", "summary": "-0.39 €/kWh"}},
            {**station("b_dlr", price=0.45, sources=("OpenStreetMap public tags",)),
             "charge_claim": {"source": "OpenStreetMap public tags", "summary": "$0.45/kWh"}},
            {**station("b_kw", price=0.35, sources=("OpenStreetMap public tags",)),
             "charge_claim": {"source": "OpenStreetMap public tags", "summary": "0.35 €/kW"}},
            {**station("b_ineq", price=5.00, sources=("OpenStreetMap public tags",)),
             "charge_claim": {"source": "OpenStreetMap public tags", "summary": ">5.00 €/kWh"}},
        ]
        good_rec = station("g1", price=0.39, sources=("MapaREVE public OCPI snapshot",))
        index = sp.SiteIndex(bad_records + [good_rec], "2026-11-27T18:38:35Z")
        self.assertEqual(index.price_stats["unconditional"]["count"], 1)
        self.assertAlmostEqual(index.price_stats["unconditional"]["max_eur"], 0.39, places=4)

    def test_r3_p1_1_datex2_dgt_merge_preserves_paid_dc_with_free_ac_and_avoids_dc_min_misattribution(self) -> None:
        import io

        def datex2_site(site_id: str, lat: float, lon: float, connector_xml: str) -> str:
            return f"""<?xml version="1.0" encoding="UTF-8"?>
<d2:payload xmlns:d2="http://datex2.eu/schema/3/d2Payload" xsi:type="egi:EnergyInfrastructureTablePublication"
 lang="es" modelBaseVersion="3" xmlns:com="http://datex2.eu/schema/3/common"
 xmlns:loc="http://datex2.eu/schema/3/locationReferencing" xmlns:egi="http://datex2.eu/schema/3/energyInfrastructure"
 xmlns:fac="http://datex2.eu/schema/3/facilities" xmlns:locx="http://datex2.eu/schema/3/locationExtension"
 xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <com:publicationTime>2026-11-20T10:00:00Z</com:publicationTime>
  <egi:energyInfrastructureTable id="ELECTROLINERAS" version="20261120">
    <egi:energyInfrastructureSite id="{site_id}" version="">
      <fac:name><com:values><com:value lang="es">Estación Mixta {site_id}</com:value></com:values></fac:name>
      <fac:lastUpdated>2026-11-20T09:00:00Z</fac:lastUpdated>
      <fac:locationReference xsi:type="loc:PointLocation">
        <loc:_locationReferenceExtension><loc:facilityLocation><locx:address>
          <locx:postcode>38001</locx:postcode>
          <locx:addressLine order="1"><locx:type>generalTextLine</locx:type><locx:text>
            <com:values><com:value lang="es">Dirección: Calle Principal 10</com:value></com:values>
          </locx:text></locx:addressLine>
          <locx:addressLine order="2"><locx:type>generalTextLine</locx:type><locx:text>
            <com:values><com:value lang="es">Municipio: Santa Cruz de Tenerife</com:value></com:values>
          </locx:text></locx:addressLine>
        </locx:address></loc:facilityLocation></loc:_locationReferenceExtension>
        <loc:coordinatesForDisplay>
          <loc:latitude>{lat}</loc:latitude>
          <loc:longitude>{lon}</loc:longitude>
        </loc:coordinatesForDisplay>
      </fac:locationReference>
      <fac:operator xsi:type="fac:OrganisationSpecification" id="ES*TST" version="">
        <fac:name><com:values><com:value lang="es">Operador Demo</com:value></com:values></fac:name>
      </fac:operator>
      <egi:typeOfSite>onstreet</egi:typeOfSite>
      <egi:energyInfrastructureStation id="{site_id}_1" version="">
        <egi:refillPoint xsi:type="egi:ElectricChargingPoint" id="RP1" version="">
          <fac:name><com:values><com:value lang="es">ES*TST*{site_id}</com:value></com:values></fac:name>
          {connector_xml}
        </egi:refillPoint>
      </egi:energyInfrastructureStation>
    </egi:energyInfrastructureSite>
  </egi:energyInfrastructureTable>
</d2:payload>"""

        ac_conn_xml = """<egi:connector>
            <egi:connectorType>iec62196T2</egi:connectorType>
            <egi:connectorFormat>socket</egi:connectorFormat>
            <egi:maxPowerAtSocket>22000.0</egi:maxPowerAtSocket>
          </egi:connector>"""
        dc_conn_xml = """<egi:connector>
            <egi:connectorType>iec62196T2COMBO</egi:connectorType>
            <egi:connectorFormat>cable</egi:connectorFormat>
            <egi:maxPowerAtSocket>50000.0</egi:maxPowerAtSocket>
          </egi:connector>"""

        def mapareve_mixed(loc_id: str, lat: float, lon: float, ac_price: float, dc_price: float) -> Dict[str, Any]:
            page = {
                "data": [{
                    "id": loc_id,
                    "name": f"Estación Mixta {loc_id}",
                    "address": "Calle Principal 10, Santa Cruz de Tenerife",
                    "postal_code": "38001",
                    "status": "AVAILABLE",
                    "coordinates": {"latitude": lat, "longitude": lon},
                    "owner": {"name": "Operador Demo"},
                    "evses": [
                        {
                            "evse_id": f"{loc_id}-AC",
                            "status": "AVAILABLE",
                            "connectors": [{
                                "id": "c-ac",
                                "standard": "IEC_62196_T2",
                                "max_electric_power": 22000,
                                "tariffs": [{"tariff": {"id": "t-ac", "currency": "EUR", "elements": [{"price_components": [{"type": "ENERGY", "price": ac_price}]}]}}],
                            }],
                        },
                        {
                            "evse_id": f"{loc_id}-DC",
                            "status": "AVAILABLE",
                            "connectors": [{
                                "id": "c-dc",
                                "standard": "IEC_62196_T2_COMBO",
                                "max_electric_power": 50000,
                                "tariffs": [{"tariff": {"id": "t-dc", "currency": "EUR", "elements": [{"price_components": [{"type": "ENERGY", "price": dc_price}]}]}}],
                            }],
                        },
                    ],
                }]
            }
            rows = ing.parse_mapareve_public_pages([page])
            self.assertEqual(len(rows), 1)
            return rows[0]

        # Subtest A: Free AC (0.0) + Paid DC (0.38) merged with real DATEX II DGT (AC + DC hardware)
        dgt_a = ing.nap_records_from_sites(
            ing.parse_dgt_nap_feed(io.BytesIO(datex2_site("MIXFREE", 28.4682, -16.2546, ac_conn_xml + dc_conn_xml).encode("utf-8")), minimum_sites=1)
        )[0]
        mr_a = mapareve_mixed("MIXFREE", 28.4682, -16.2546, 0.0, 0.38)
        for label, pipeline_rows in (
            ("dedupe+merge", ing.merge_cross_source_duplicates(ing.dedupe([dgt_a, mr_a]))[0]),
            ("cross-merge", ing.merge_cross_source_duplicates([dict(dgt_a), dict(mr_a)])[0]),
        ):
            with self.subTest(case="free-ac-paid-dc-dgt", stage=label):
                self.assertEqual(len(pipeline_rows), 1)
                idx = sp.SiteIndex(pipeline_rows, "2026-11-27T18:38:35Z")
                self.assertEqual(idx.price_stats["unconditional"]["count"], 1)
                self.assertAlmostEqual(idx.price_stats["unconditional"]["min_eur"], 0.38, places=4)
                self.assertAlmostEqual(idx.price_stats["unconditional"]["max_eur"], 0.38, places=4)
                self.assertEqual(idx.price_stats["unconditional_fast"]["count"], 1)
                self.assertAlmostEqual(idx.price_stats["unconditional_fast"]["min_eur"], 0.38, places=4)
                self.assertEqual(idx.price_stats["unconditional_ac"]["count"], 0)
                _, _, page, _ = sp.route(idx, "/calculadora-coste-recarga/")
                self.assertIn("19,00 €", page)

        # Subtest B: Paid AC (0.25) + Paid DC (0.38) merged with real DATEX II DGT listing ONLY DC hardware
        dgt_b = ing.nap_records_from_sites(
            ing.parse_dgt_nap_feed(io.BytesIO(datex2_site("DCONLY", 28.4700, -16.2600, dc_conn_xml).encode("utf-8")), minimum_sites=1)
        )[0]
        mr_b = mapareve_mixed("DCONLY", 28.4700, -16.2600, 0.25, 0.38)
        for label, pipeline_rows in (
            ("dedupe+merge", ing.merge_cross_source_duplicates(ing.dedupe([dgt_b, mr_b]))[0]),
            ("cross-merge", ing.merge_cross_source_duplicates([dict(dgt_b), dict(mr_b)])[0]),
        ):
            with self.subTest(case="paid-ac-dc-dgt-dconly", stage=label):
                self.assertEqual(len(pipeline_rows), 1)
                idx = sp.SiteIndex(pipeline_rows, "2026-11-27T18:38:35Z")
                self.assertEqual(idx.price_stats["unconditional_fast"]["count"], 1)
                self.assertAlmostEqual(idx.price_stats["unconditional_fast"]["min_eur"], 0.38, places=4)
                self.assertAlmostEqual(idx.price_stats["unconditional_fast"]["max_eur"], 0.38, places=4)
                self.assertEqual(idx.price_stats["unconditional_ac"]["count"], 1)
                self.assertAlmostEqual(idx.price_stats["unconditional_ac"]["min_eur"], 0.25, places=4)

        # Subtest C: Paid AC (0.25) + Paid DC (0.38) merged with real DATEX II DGT listing BOTH AC + DC hardware
        dgt_c = ing.nap_records_from_sites(
            ing.parse_dgt_nap_feed(io.BytesIO(datex2_site("BOTH", 28.4720, -16.2620, ac_conn_xml + dc_conn_xml).encode("utf-8")), minimum_sites=1)
        )[0]
        mr_c = mapareve_mixed("BOTH", 28.4720, -16.2620, 0.25, 0.38)
        merged_c, _ = ing.merge_cross_source_duplicates(ing.dedupe([dgt_c, mr_c]))
        idx_c = sp.SiteIndex(merged_c, "2026-11-27T18:38:35Z")
        self.assertEqual(idx_c.price_stats["unconditional_ac"]["count"], 1)
        self.assertAlmostEqual(idx_c.price_stats["unconditional_ac"]["median_eur"], 0.25, places=4)
        self.assertEqual(idx_c.price_stats["unconditional_fast"]["count"], 1)
        self.assertAlmostEqual(idx_c.price_stats["unconditional_fast"]["median_eur"], 0.38, places=4)

    def test_r3_p1_2_osm_adapter_flat_raw_unicode_inequality_minus_and_trailing_usd(self) -> None:
        # 1. Direct text parser: Unicode ≤, ≥, − (U+2212) and trailing USD / $ / GBP
        for bad in (
            "≤0.25 €/kWh",
            "≤ 0,25 €/kWh",
            "≥5.00 €/kWh",
            "−0.39 €/kWh",
            "− 0,39 €/kWh",
            "€−0.39/kWh",
            "0.45/kWh USD",
            "0.45 /kWh USD",
            "0.45/kWh $",
            "0.45/kWh (USD)",
            "0.45 USD/kWh",
            "0.45 $/kWh",
            "0.45/kWh GBP",
        ):
            self.assertIsNone(ing.price_from_text(bad), f"Expected None for {bad!r}")

        # 2. Real source_osm() adapter end-to-end with flat raw tags
        osm_elements = [
            ({"type": "node", "id": 101, "lat": 39.470, "lon": -0.376,
              "tags": {"amenity": "charging_station", "name": "Rubi Power", "socket:type2": "2", "note": "14,4kw"}}, None),
            ({"type": "node", "id": 102, "lat": 39.471, "lon": -0.376,
              "tags": {"amenity": "charging_station", "name": "Unicode LE", "socket:type2": "2", "charge": "≤0.25 €/kWh"}}, None),
            ({"type": "node", "id": 103, "lat": 39.472, "lon": -0.376,
              "tags": {"amenity": "charging_station", "name": "Unicode Minus", "socket:type2": "2", "charge": "−0.39 €/kWh"}}, None),
            ({"type": "node", "id": 104, "lat": 39.473, "lon": -0.376,
              "tags": {"amenity": "charging_station", "name": "Trailing USD", "socket:type2": "2", "charge": "0.45/kWh USD"}}, None),
            ({"type": "node", "id": 105, "lat": 39.474, "lon": -0.376,
              "tags": {"amenity": "charging_station", "name": "Valid EUR", "socket:type2": "2", "charge": "0,39 €/kWh", "note": "22 kW"}}, None),
        ]
        osm_records: List[Dict[str, Any]] = []
        with patch.object(ing, "spain_tiles", return_value=[(39.4, -0.4, 39.5, -0.3)]), \
             patch.object(ing, "osm_fetch_box", return_value=(osm_elements, [])):
            ing.source_osm(osm_records)
        by_name = {r["name"]: r for r in osm_records}
        self.assertIsNone(by_name["Rubi Power"]["price_min"])
        self.assertIsNone(by_name["Unicode LE"]["price_min"])
        self.assertIsNone(by_name["Unicode Minus"]["price_min"])
        self.assertIsNone(by_name["Trailing USD"]["price_min"])
        self.assertAlmostEqual(by_name["Valid EUR"]["price_min"], 0.39, places=4)
        # Confirm real source_osm emits tags flat in raw (not raw.tags)
        self.assertEqual(by_name["Valid EUR"]["raw"].get("charge"), "0,39 €/kWh")
        self.assertNotIn("tags", by_name["Valid EUR"]["raw"])

        # 3. Defensive seo_pages rejection on already-ingested OSM rows with REAL flat raw={**tags}
        #    and synthesized source_osm free_condition ("OpenStreetMap charge tag lists €.../kWh")
        def flat_osm_row(sid: str, price: float, raw_tags: Dict[str, Any]) -> Dict[str, Any]:
            return {
                **station(sid, price=price, sources=("OpenStreetMap public tags",)),
                "free_condition": f"OpenStreetMap charge tag lists €{price:.2f}/kWh",
                "charge_claim": {
                    "source": "OpenStreetMap public tags",
                    "price_min": price,
                    "summary": f"OpenStreetMap charge tag lists €{price:.2f}/kWh",
                },
                "raw": {**raw_tags, "osm_type": "node", "osm_id": 900},
                "sources": [{"name": "OpenStreetMap public tags", "url": f"https://www.openstreetmap.org/node/{sid}",
                             "evidence": f"OSM charge={raw_tags.get('charge')}; sockets=Type 2"}],
            }

        stale_bad_osm = [
            flat_osm_row("flat_kw", 3.7, {"note": "3,7kw"}),
            flat_osm_row("flat_ambig_kw", 0.35, {"charge": "0.35 €/kW"}),
            flat_osm_row("flat_le", 0.25, {"charge": "≤0.25 €/kWh"}),
            flat_osm_row("flat_minus", 0.39, {"charge": "−0.39 €/kWh"}),
            flat_osm_row("flat_usd_trail", 0.45, {"charge": "0.45/kWh USD"}),
            flat_osm_row("flat_usd_mid", 0.45, {"charge": "0.45 USD/kWh"}),
            flat_osm_row("flat_dlr_trail", 0.45, {"charge": "0.45/kWh $"}),
        ]
        valid_flat_osm = flat_osm_row("flat_ok", 0.39, {"charge": "0,39 €/kWh", "note": "22 kW"})
        idx = sp.SiteIndex(stale_bad_osm + [valid_flat_osm], "2026-11-27T18:38:35Z")
        self.assertEqual(idx.price_stats["unconditional"]["count"], 1)
        self.assertAlmostEqual(idx.price_stats["unconditional"]["min_eur"], 0.39, places=4)
        self.assertAlmostEqual(idx.price_stats["unconditional"]["max_eur"], 0.39, places=4)
        self.assertEqual(idx.price_stats["excluded_outlier_count"], len(stale_bad_osm))

    def test_p2_competitor_claims_accurate_and_discloses_electromaps_data(self) -> None:
        index = sp.SiteIndex(city_rows(5), "2026-11-27T18:38:35Z")
        _, _, page, _ = sp.route(index, "/comparar/electromaps/")
        self.assertIn("Apple CarPlay", page.split("Electromaps", 1)[1])
        self.assertNotIn("No vende llave RFID propia generalista para Europa", page)
        self.assertNotIn("consultar el mapa directamente en Apple CarPlay o Android Auto", page)
        self.assertIn("EVgo", page)
        self.assertIn("sin iniciar sesión", page)
        # Must disclose that Volta Go also incorporates bounded Electromaps data
        self.assertIn("atribuidos a Electromaps", page)

    def test_p2_changelog_and_coverage_have_canonical_tags(self) -> None:
        changelog = (ROOT / "frontend" / "public" / "changelog" / "index.html").read_text(encoding="utf-8")
        coverage = (ROOT / "frontend" / "public" / "coverage" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<link rel="canonical" href="https://voltago.app/changelog/">', changelog)
        self.assertIn('<link rel="canonical" href="https://voltago.app/coverage/">', coverage)

    def test_p2_use_cases_island_city_mapping_and_user_facing_empty_copy(self) -> None:
        rows = []
        for i in range(6):
            rows.append(dict(station(f"sct{i}", city="Santa Cruz de Tenerife", lat=28.46), lon=-16.25))
        for i in range(5):
            rows.append(dict(station(f"adj{i}", city="Adeje", lat=28.12), lon=-16.73))
            rows.append(dict(station(f"tfn{i}", city="Tenerife", lat=28.30), lon=-16.50))
            rows.append(dict(station(f"pdl{i}", city="Puerto de la", lat=28.41), lon=-16.55))
            rows.append(dict(station(f"lp{i}", city="Santa Cruz de la Palma", lat=28.68), lon=-17.78))
        # Province-mislabeled rows physically on La Palma
        for i in range(2):
            rows.append(dict(station(f"lpmis{i}", city="Santa Cruz de Tenerife", lat=28.65), lon=-17.85))
        index = sp.SiteIndex(rows, "2026-11-27T18:38:35Z")
        lp_city_keys = [ckey for ckey, _name, _cnt in index.canary_islands["la-palma"]["cities"]]
        self.assertIn("santa-cruz-de-la-palma", lp_city_keys)
        self.assertNotIn("santa-cruz-de-tenerife", lp_city_keys)
        tf_city_keys = [ckey for ckey, _name, _cnt in index.canary_islands["tenerife"]["cities"]]
        self.assertIn("santa-cruz-de-tenerife", tf_city_keys)
        self.assertIn("adeje", tf_city_keys)
        self.assertNotIn("tenerife", tf_city_keys)
        self.assertNotIn("puerto-de-la", tf_city_keys)

        # User-facing empty Canary state (no developer wording)
        mainland_index = sp.SiteIndex(city_rows(5), "2026-10-07T10:38:22Z")
        _, _, mainland_page, _ = sp.route(mainland_index, "/casos-de-uso/")
        self.assertNotIn("En este entorno está cargado el conjunto de muestra", mainland_page)

    def test_one_publisher_with_two_datasets_is_one_family(self) -> None:
        record = station("e", sources=("Barcelona Endolla location/details open data", "Barcelona Endolla port-status open data"),
                         city="Barcelona")
        index = sp.SiteIndex([record], None, families=lambda r: {"endolla"})
        self.assertEqual(index.stations, {})

    def test_a_renamed_station_keeps_its_url_through_a_redirect(self) -> None:
        record = station("r", price=0.3, name="Nuevo nombre")
        index = sp.SiteIndex([record], None)
        status, _type, _body, headers = sp.route(index, f"/cargador/nombre-antiguo-{sp.station_digest(record)}")
        self.assertEqual(status, 301)
        self.assertEqual(headers["Location"], f"/cargador/{sp.station_slug(record)}")
        self.assertEqual(sp.route(index, headers["Location"])[0], 200)

    def test_foreign_stations_get_no_spanish_page(self) -> None:
        paris = dict(station("fr", price=0.4, city="Paris", lat=48.85), lon=2.35, country_code="FR")
        lisbon = dict(station("pt", price=0.4, city="Lisboa", lat=38.72), lon=-9.14)
        index = sp.SiteIndex([paris, lisbon] + city_rows(5), None)
        self.assertEqual(index.stations, {})
        self.assertEqual(list(index.cities), ["valencia"])

    def test_full_records_come_from_the_lookup_not_the_index(self) -> None:
        record = station("l", price=0.3)
        calls = []
        index = sp.SiteIndex([record], None, lookup=lambda identifier: calls.append(identifier) or record)
        self.assertNotIn("sources", index.stations[sp.station_digest(record)])
        self.assertIn("<h1>Estación Test</h1>", sp.route(index, f"/cargador/{sp.station_slug(record)}")[2])
        self.assertEqual(calls, ["l"])

    def test_unknown_paths_are_404_pages(self) -> None:
        index = sp.SiteIndex(city_rows(5), None)
        self.assertEqual(sp.route(index, "/cargadores/atlantis")[0], 404)
        self.assertEqual(sp.route(index, "/cargador/nope-00000000")[0], 404)
        self.assertEqual(sp.route(index, "/calculadora-coste-recarga/")[0], 200)
        self.assertTrue(sp.handles_path("/calculadora-coste-recarga/"))
        self.assertEqual(sp.route(index, "/cargadores/valencia/")[0], 200)


class CrawlableRouteTests(unittest.TestCase):
    def test_server_serves_pages_and_sitemap_from_live_data(self) -> None:
        import server
        intel = {"generated_at": "2026-10-24T19:55:00Z", "records": city_rows(5) + [station("q", price=0.3)]}
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            with patch("server.load_intelligence_meta", return_value=intel):
                with urllib.request.urlopen(base + "/cargadores/valencia") as response:
                    self.assertEqual(response.headers["Content-Type"], "text/html; charset=utf-8")
                    self.assertIn("Puntos de recarga en València", response.read().decode())
                with urllib.request.urlopen(base + "/sitemap.xml") as response:
                    sitemap = response.read().decode()
                    self.assertIn("/cargadores/valencia", sitemap)
                    self.assertIn("<loc>https://voltago.app/changelog/</loc>", sitemap)
                    self.assertIn("<loc>https://voltago.app/coverage/</loc>", sitemap)
                    self.assertIn("<loc>https://voltago.app/calculadora-coste-recarga/</loc>", sitemap)
                    self.assertIn("<loc>https://voltago.app/comparar/electromaps/</loc>", sitemap)
                    self.assertIn("<loc>https://voltago.app/casos-de-uso/</loc>", sitemap)
                head = urllib.request.Request(base + "/sitemap.xml", method="HEAD")
                with urllib.request.urlopen(head) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.headers["Content-Type"], "application/xml; charset=utf-8")
                for guide_path, expected_text in (
                    ("/calculadora-coste-recarga/", "Calculadora de coste de recarga"),
                    ("/calculadora-coste-recarga", "Calculadora de coste de recarga"),
                    ("/comparar/electromaps/", "Volta Go frente a Electromaps y PlugShare"),
                    ("/comparar/electromaps", "Volta Go frente a Electromaps y PlugShare"),
                    ("/casos-de-uso/", "Tenerife y Canarias"),
                    ("/casos-de-uso", "Tenerife y Canarias"),
                ):
                    with urllib.request.urlopen(base + guide_path) as response:
                        self.assertEqual(response.status, 200, guide_path)
                        self.assertEqual(response.headers["Content-Type"], "text/html; charset=utf-8")
                        self.assertIn(expected_text, response.read().decode())
                    guide_head = urllib.request.Request(base + guide_path, method="HEAD")
                    with urllib.request.urlopen(guide_head) as response:
                        self.assertEqual(response.status, 200, f"HEAD {guide_path}")
                for missing_path in ("/cargador/nope-00000000", "/comparar/other", "/casos-de-uso/nope"):
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        urllib.request.urlopen(base + missing_path)
                    self.assertEqual(caught.exception.code, 404, missing_path)
                    caught.exception.close()
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
