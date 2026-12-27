"""Offline finder ordering and price limits on the enriched rows sent to clients."""
import unittest
from unittest.mock import patch

import server


def station(name, price, distance=1, **fields):
    return dict(id=name, name=name, price_min=price, distance_km=distance,
                decision={"level": "verify"}, lead=True, reliability="official", **fields)


class FinderTests(unittest.TestCase):
    def test_equal_unlocated_rows_keep_source_order_across_refreshes(self):
        rows = [station("west", 0.19, None), station("east", 0.19, None)]
        self.assertEqual(sorted(rows, key=server.nearby_sort_key), rows)

    def test_equal_safety_prefers_cost_then_distance_without_promoting_a_lead(self):
        rows = [station("expensive", 0.39, 0.1, recommendation_score=120),
                station("unknown", None, 0.05), station("cheap", 0.19),
                station("free", 0, 3), station("near free", 0, 2),
                station("other currency", 0.01, 0.08, price_currency="GBP")]
        ready = {**rows[0], "id": "ready", "lead": False, "available": 1,
                 "verification": {"live_verified": True}, "decision": {"level": "go"}}
        ordered = sorted([*rows, ready], key=server.nearby_sort_key)
        self.assertEqual([s["id"] for s in ordered],
                         ["ready", "near free", "free", "cheap", "expensive", "unknown", "other currency"])

    def test_overview_compares_tariffs_before_truncation_and_keeps_cautions_last(self):
        rows = [station("paid", 0.2, score=120), station("free", 0),
                {**station("closed", 0, score=200), "decision": {"level": "avoid"}}]
        with patch.object(server, "overview_candidates", return_value=(rows, len(rows))):
            _, result = server.overview_response({}, 5, False)
        self.assertEqual([s["id"] for s in result["leads"]], ["free", "paid", "closed"])

    def test_an_inactive_free_window_is_not_a_free_result(self):
        scheduled = station("night", 0, is_free=True, current_price_min=0.36,
                            pricing=[{"valid_from": "22:00", "valid_until": "06:00"}],
                            price_window_status={"is_currently_within_standard": False})
        rows = [scheduled, station("reported", None, is_free=True)]
        with patch.object(server, "overview_candidates", return_value=(rows, len(rows))):
            _, free = server.overview_response({}, 0, False)
            _, broad = server.overview_response({}, 5, False)
        self.assertEqual([s["id"] for s in free["leads"]], ["reported"])
        self.assertEqual([s["id"] for s in broad["leads"]], ["reported", "night"])
        self.assertEqual(scheduled["price_min"], 0)

    def test_unpublished_hours_exclude_paid_and_free_offers_from_current_prices(self):
        verified = {"price_verified": True}
        active = station("active", 0.25, 0.3, verification=verified)
        for price, cap in ((0.22, 0.25), (0, 0)):
            with self.subTest(price=price):
                offer = station("offer", price, 4.0, verification=verified,
                                pricing=[{"price": price, "hours_unpublished": True}])
                server.attach_pricing_summary(offer)
                compact = server.compact_station_for_ui(offer)
                self.assertIsNone(server.finder_price(compact))
                self.assertEqual(sorted([compact, active], key=server.nearby_sort_key), [active, compact])
                with patch.object(server, "overview_candidates", return_value=([offer, active], 2)):
                    _, capped = server.overview_response({}, cap, False)
                self.assertEqual([s["id"] for s in capped["leads"]], ["active"] if cap else [])
                if price == 0:
                    free = server.apply_free_only_filter({"leads": [compact, station("free", 0)]})
                    self.assertEqual([s["id"] for s in free["leads"]], ["free"])
