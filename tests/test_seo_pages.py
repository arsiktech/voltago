#!/usr/bin/env python3
"""Crawlable Spanish city and station pages, and the dynamic sitemap."""
from __future__ import annotations

import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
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

    def test_calculator_uses_loaded_station_prices_and_never_invents_prices(self) -> None:
        ac = dict(station("ac1", price=0.20, sources=("València OpenData",)), max_power_kw=22)
        fast = dict(station("dc1", price=0.45, sources=("MapaREVE public OCPI snapshot",)), max_power_kw=150)
        mid = dict(station("ac2", price=0.30, sources=("València OpenData",)), max_power_kw=11)
        free_row = station("fr1", free=True, sources=("Lidl official free list",))
        index = sp.SiteIndex([ac, fast, mid, free_row], "2026-11-27T18:38:35Z")
        status, ctype, page, _headers = sp.route(index, "/calculadora-coste-recarga/")
        self.assertEqual(status, 200)
        self.assertEqual(ctype, "text/html; charset=utf-8")
        self.assertIn('<link rel="canonical" href="https://voltago.app/calculadora-coste-recarga/">', page)
        self.assertIn("0,30 €/kWh", page)
        self.assertIn("0,20 €/kWh", page)
        self.assertIn("0,45 €/kWh", page)
        self.assertIn("València OpenData", page)
        self.assertIn("MapaREVE public OCPI snapshot", page)
        self.assertIn("2026-11-27", page)
        self.assertIn('value="0.30"', page)

        # When no paid prices exist, the page must not invent a default tariff.
        unpriced_index = sp.SiteIndex(city_rows(5), "2026-11-27T18:38:35Z")
        status_empty, _, empty_page, _ = sp.route(unpriced_index, "/calculadora-coste-recarga")
        self.assertEqual(status_empty, 200)
        self.assertIn('id="calc-price"', empty_page)
        self.assertIn('value=""', empty_page)
        self.assertIn("no contiene tarifas numéricas por kWh", empty_page)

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

        # Sample datasets without Canary rows degrade honestly with no broken island city links.
        mainland_index = sp.SiteIndex(city_rows(5), "2026-10-07T10:38:22Z")
        status_m, _, mainland_page, _ = sp.route(mainland_index, "/casos-de-uso")
        self.assertEqual(status_m, 200)
        self.assertIn("Canarias te recarga", mainland_page)
        self.assertNotIn('href="/cargadores/adeje"', mainland_page)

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
                    ("/casos-de-uso/", "Tenerife y Canarias"),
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
