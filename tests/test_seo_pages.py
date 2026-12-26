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
