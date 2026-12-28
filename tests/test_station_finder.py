"""Offline finder ordering and price limits on the enriched rows sent to clients."""
import unittest
from unittest.mock import patch

import server


def station(name, price, distance=1, **fields):
    return dict(id=name, name=name, price_min=price, distance_km=distance,
                decision={"level": "verify"}, lead=True, reliability="official", **fields)


class FinderTests(unittest.TestCase):
    def test_nearby_uses_source_and_safety_then_distance_score_and_id(self):
        near = station("near", 0.10, 0.1, verification={"price_verified": True})
        far = {**station("far", 0, 9, is_free=True, recommendation_score=120),
               "reliability": "directory", "verification": {"price_verified": False}}
        self.assertEqual(server.nearby_sort_key(near), (1, 2, 0.1, 0, "near"))
        self.assertEqual(server.nearby_sort_key(far), (1, 2, 9, -120, "far"))
        live = {**near, "lead": False, "distance_km": 10, "available": 1,
                "verification": {"live_verified": True}}
        rows = [far, near, station("tie-b", 0, 1), station("tie-a", 0.20, 1),
                station("higher-score", 0.25, 1, recommendation_score=20)]
        for level in ("avoid", "lead", "verify", "check", "go"):
            rows.append({**live, "id": level, "decision": {"level": level}})
        ordered = sorted(rows, key=server.nearby_sort_key)
        self.assertEqual([s["id"] for s in ordered], [
            "go", "check", "verify", "lead", "avoid", "near", "higher-score", "tie-a", "tie-b", "far",
        ])

    def test_unlocated_overview_orders_by_score_and_keeps_source_order_for_ties(self):
        rows = [station("free", 0, None, score=1), station("west", 0.19, None, score=10),
                station("east", 0.19, None, score=10)]
        with patch.object(server, "overview_candidates", return_value=(rows, len(rows))):
            _, result = server.overview_response({}, 5, False)
        self.assertEqual([s["id"] for s in result["leads"]], ["west", "east", "free"])

    def test_an_inactive_free_window_is_not_a_free_result(self):
        scheduled = station("night", 0, is_free=True, current_price_min=0.36,
                            pricing=[{"valid_from": "22:00", "valid_until": "06:00"}],
                            price_window_status={"is_currently_within_standard": False})
        rows = [scheduled, station("reported", None, is_free=True)]
        with patch.object(server, "overview_candidates", return_value=(rows, len(rows))):
            _, free = server.overview_response({}, 0, False)
            _, capped = server.overview_response({}, 0.25, False)
            _, broad = server.overview_response({}, 5, False)
        self.assertEqual([s["id"] for s in free["leads"]], ["reported"])
        self.assertEqual([s["id"] for s in capped["leads"]], ["reported"])
        self.assertEqual([s["id"] for s in broad["leads"]], ["night", "reported"])
        self.assertEqual(server.finder_price(scheduled), 0.36)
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
