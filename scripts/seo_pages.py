"""Crawlable Spanish pages for search engines: city lists, station pages and the sitemap.

Owner decisions (2026-10-24): Spanish URLs and text; a station gets its own page only when
two or more source families list it or a source publishes a price or free claim; a city gets
a page only with five or more stations. Pages never claim live availability or a price no
source publishes, and they link to the app for live status. Standard library only.
"""
from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
import statistics
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

try:
    from .spain_geography import point_in_spain
except ImportError:  # executed as a script from scripts/
    from spain_geography import point_in_spain

SITE_URL = os.environ.get("VOLTA_PUBLIC_URL", "https://voltago.app").rstrip("/")
CITY_MIN_STATIONS = 5
CITY_LIST_LIMIT = 400
FAST_POWER_MIN_KW = 43.0
# Transparent upper plausibility cap for Spanish public €/kWh tariffs (matches app max_price=5.0).
MAX_PLAUSIBLE_EUR_PER_KWH = 5.0
# City labels that are not a place (placeholders, regions, address fragments).
NOT_A_CITY = {"", "spain", "españa", "espana", "valencia province", "s/n", "sn", "?", "-"}
# Static public pages already served with canonical trailing slashes.
STATIC_SITEMAP_PATHS = ("/changelog/", "/coverage/")
# Spanish informational and tool pages rendered by this module (canonical trailing slash).
GUIDE_PATHS = ("/calculadora-coste-recarga/", "/comparar/electromaps/", "/casos-de-uso/")
GUIDE_NORMALIZED = frozenset(path.rstrip("/") for path in GUIDE_PATHS)
# Non-overlapping bounding boxes (south, west, north, east) for Canary Islands guides.
CANARY_ISLANDS: Tuple[Tuple[str, str, Tuple[float, float, float, float]], ...] = (
    ("tenerife", "Tenerife", (27.95, -16.95, 28.62, -16.10)),
    ("gran-canaria", "Gran Canaria", (27.70, -15.85, 28.20, -15.32)),
    ("lanzarote", "Lanzarote", (28.80, -13.92, 29.30, -13.35)),
    ("fuerteventura", "Fuerteventura", (28.00, -14.55, 28.78, -13.78)),
    ("la-palma", "La Palma", (28.43, -18.05, 28.87, -17.70)),
    ("la-gomera", "La Gomera", (28.00, -17.36, 28.23, -17.09)),
    ("el-hierro", "El Hierro", (27.62, -18.18, 27.86, -17.87)),
)
CANARY_ISLAND_SLUGS = frozenset({
    "tenerife", "gran-canaria", "lanzarote", "fuerteventura",
    "la-palma", "la-gomera", "el-hierro", "canarias", "islas-canarias",
})
_TRUNCATED_CITY_RE = re.compile(r"(?:^|\s)(?:de|del|de\s+la|de\s+los|de\s+las)$", re.I)
_CONDITIONAL_SUMMARY_RE = re.compile(
    r"\b(?:subscription|membership|subscriber|suscripci[oó]n|abonad[oa]s?|abono|socios?|solo\s+clientes?|night[- ]only|00:00|only to)\b",
    re.I,
)
_DC_CONNECTOR_RE = re.compile(r"\b(?:ccs1?|ccs2?|chademo|nacs|j3400|gb/t\s*dc|dc|supercharger)\b", re.I)
_AC_CONNECTOR_RE = re.compile(
    r"\b(?:type\s*[12]|j1772|schuko|wall\s*outlet|mennekes|cee|gb/t\s*ac|ac)\b",
    re.I,
)


def handles_path(path: str) -> bool:
    """Return True if this module serves the given request path."""
    normalized = path.rstrip("/") or "/"
    return (
        normalized == "/sitemap.xml"
        or normalized == "/cargadores"
        or normalized in GUIDE_NORMALIZED
        or path.startswith(("/cargadores/", "/cargador/"))
    )


def slugify(text: Any) -> str:
    folded = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", folded).strip("-")


def source_families(record: Dict[str, Any]) -> List[str]:
    names = []
    for source in record.get("sources") or []:
        if not isinstance(source, dict):
            continue
        name = str(source.get("name") or "").split(" (")[0].strip()
        if name and name not in names:
            names.append(name)
    return names


def has_page(record: Dict[str, Any], family_count: Optional[int] = None) -> bool:
    families = len(source_families(record)) if family_count is None else family_count
    return families >= 2 or record.get("price_min") is not None or bool(record.get("is_free"))


def station_digest(record: Dict[str, Any]) -> str:
    """The stable part of a station URL: a hash of the station ID, not of its name."""
    return hashlib.sha1(str(record.get("id")).encode("utf-8")).hexdigest()[:8]


def station_slug(record: Dict[str, Any]) -> str:
    return f"{slugify(record.get('name'))[:60].strip('-') or 'cargador'}-{station_digest(record)}"


def in_spain(record: Dict[str, Any]) -> bool:
    """Spanish pages only: an explicit other country, or a point outside Spain, is skipped."""
    raw = record.get("raw")
    raw = raw if isinstance(raw, dict) else {}
    country = str(record.get("country_code") or record.get("country") or raw.get("country_code") or "").upper()
    if country and country not in {"ES", "ESP"}:
        return False
    return point_in_spain(record.get("lat"), record.get("lon"))


# Fields a city list needs. The full record is fetched only when its station page is asked for,
# so a large disk-backed catalogue is never held in memory.
COMPACT_FIELDS = ("id", "name", "address", "city", "lat", "lon", "price_min", "is_free", "connector_labels",
                  "max_power_kw", "total_evse")


def city_label(record: Dict[str, Any]) -> Optional[str]:
    city = re.sub(r"\s+", " ", str(record.get("city") or "")).strip()
    if city.casefold() in NOT_A_CITY or len(slugify(city)) < 2 or city.isdigit():
        return None
    return city


def _island_for(lat: float, lon: float) -> Optional[str]:
    for key, _name, (south, west, north, east) in CANARY_ISLANDS:
        if south <= lat <= north and west <= lon <= east:
            return key
    return None


def _finite_positive(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) and val > 0 else None


def _is_truncated_city(label: str) -> bool:
    return bool(_TRUNCATED_CITY_RE.search(label.strip()))


def _value_token_pattern(value: float) -> str:
    """Regex matching a numeric value written with dot or comma decimal separators (e.g. 14.4 / 14,4)."""
    trimmed = f"{value:.4f}".rstrip("0").rstrip(".")
    if "." in trimmed:
        whole, frac = trimmed.split(".", 1)
        return rf"(?<![0-9]){re.escape(whole)}[,.]{re.escape(frac)}0*(?![0-9])"
    return rf"(?<![0-9]){re.escape(trimmed)}(?:[,.]0+)?(?![0-9])"


def _text_rejects_price_value(combined: str, num_pat: str) -> bool:
    """Return True if text indicates a numeric token is not a valid EUR/kWh energy price."""
    # Reject explicit negative sign (ASCII or Unicode minus), inequality (<, >, <=, >=, ≤, ≥), or non-EUR prefix.
    if re.search(
        rf"(?:[<>≤≥]=?|[-−]|\$|£|¥|\b(?:usd|gbp|chf|cad|aud|sek|nok|dkk|pln|czk)\b)\s*(?:€|\beur\b)?\s*{num_pat}",
        combined,
        re.I,
    ):
        return True
    # Reject trailing non-EUR currency after the number or after /kWh (e.g. "0.45/kWh USD", "0.45 USD/kWh", "0.45/kWh $").
    if re.search(
        rf"{num_pat}\s*(?:/\s*(?:kw\s*h|kwp)\b\s*)?(?:\(\s*)?(?:\$|£|¥|\b(?:usd|gbp|chf|cad|aud|sek|nok|dkk|pln|czk)\b)",
        combined,
        re.I,
    ):
        return True
    # Valid EUR energy tariff for this number (including València's explicit "€/kWp" and "EUR .../kW h").
    if re.search(
        rf"(?:(?:€|\beur\b)\s*{num_pat}\s*/?\s*(?:kw\s*h|kwp)\b|{num_pat}\s*(?:(?:€|\beur\b)\s*/?\s*(?:kw\s*h|kwp)\b|/\s*kw\s*h\b))",
        combined,
        re.I,
    ):
        return False
    # Ambiguous €/kW without 'h' or 'p' (e.g. "0.35 €/kW") or bare power rating ("14,4kw", "22,0 kWp").
    if re.search(rf"{num_pat}\s*(?:(?:€|\beur\b)\s*/\s*kw\b(?!\s*[hp])|kwp?\b(?!\s*h))", combined, re.I):
        return True
    if re.search(rf"(?:€|\beur\b)\s*{num_pat}\s*/\s*kw\b(?!\s*[hp])", combined, re.I):
        return True
    return False


def _looks_like_invalid_price_text(record: Dict[str, Any], value: float) -> bool:
    """Reject already-ingested prices backed by power notes, non-EUR currencies, negative signs, inequalities, or bare /kW."""
    raw_texts: List[str] = []
    raw = record.get("raw")
    if isinstance(raw, dict):
        # source_osm() stores OSM tags flat in raw={**tags, ...}; also inspect nested raw["tags"] if present.
        for container in (raw, raw.get("tags")):
            if not isinstance(container, dict):
                continue
            for key in ("charge", "fee:conditional", "payment:app", "description", "note"):
                val = container.get(key)
                if isinstance(val, str) and val.strip():
                    raw_texts.append(val)
    fallback_texts: List[str] = []
    for text in (record.get("free_condition"), (record.get("charge_claim") or {}).get("summary")):
        if isinstance(text, str) and text.strip():
            fallback_texts.append(text)
    for src in record.get("sources") or []:
        if isinstance(src, dict) and isinstance(src.get("evidence"), str) and src["evidence"].strip():
            fallback_texts.append(src["evidence"])
    if not raw_texts and not fallback_texts:
        return False
    num_pat = _value_token_pattern(value)
    # Check raw tag fields independently first so a synthesized free_condition
    # ("OpenStreetMap charge tag lists €3.70/kWh") cannot override a raw power/currency tag.
    if raw_texts and _text_rejects_price_value(" ".join(raw_texts), num_pat):
        return True
    if fallback_texts and _text_rejects_price_value(" ".join(fallback_texts), num_pat):
        return True
    return False


def _is_non_eur_currency(value: Any) -> bool:
    code = str(value or "").strip().upper()
    return bool(code) and code != "EUR"


def _connector_current(conn: Dict[str, Any]) -> Optional[str]:
    tokens = [
        str(conn.get(key)).strip()
        for key in ("type", "label", "current", "power_type")
        if isinstance(conn.get(key), str) and str(conn.get(key)).strip()
    ]
    has_dc = any(_DC_CONNECTOR_RE.search(tok) for tok in tokens)
    has_ac = any(_AC_CONNECTOR_RE.search(tok) and not _DC_CONNECTOR_RE.search(tok) for tok in tokens)
    if has_dc and not has_ac:
        return "dc"
    if has_ac and not has_dc:
        return "ac"
    return None


def _connector_valid_prices(conn: Dict[str, Any], record: Dict[str, Any]) -> Tuple[List[float], bool]:
    """Return (valid_positive_eur_prices, rejected_any) explicitly attached to a single connector."""
    if _is_non_eur_currency(conn.get("currency")):
        return [], True
    conn_raw = conn.get("raw") if isinstance(conn.get("raw"), dict) else {}
    if _is_non_eur_currency(conn_raw.get("currency")):
        return [], True
    raw_candidates: List[float] = []
    for key in ("price_kwh", "energy_price"):
        val = _finite_positive(conn.get(key))
        if val is not None:
            raw_candidates.append(val)
    for raw_price in conn_raw.get("energy_prices") or []:
        val = _finite_positive(raw_price)
        if val is not None:
            raw_candidates.append(val)
    if not raw_candidates:
        return [], False
    valid = [
        val for val in raw_candidates
        if val <= MAX_PLAUSIBLE_EUR_PER_KWH and not _looks_like_invalid_price_text(record, val)
    ]
    return valid, (len(valid) < len(raw_candidates))


def _station_price_bounds(record: Dict[str, Any]) -> Tuple[Optional[float], Optional[float], bool]:
    """Return (min_eur_kwh, max_eur_kwh, excluded_as_outlier) across all emitted EUR per-kWh tariff fields."""
    claim = record.get("charge_claim") if isinstance(record.get("charge_claim"), dict) else {}
    if _is_non_eur_currency(record.get("currency")) or _is_non_eur_currency(claim.get("currency")):
        return None, None, True
    candidates: List[float] = []
    rejected_any = False

    # Always inspect connector-level prices first so a free AC connector never hides a paid DC connector.
    for conn in record.get("connectors") or []:
        if not isinstance(conn, dict):
            continue
        c_valid, c_rej = _connector_valid_prices(conn, record)
        candidates.extend(c_valid)
        if c_rej:
            rejected_any = True

    # Always inspect top-level / preserved tariff fields too (including mixed free-AC + paid-DC
    # stations after official hardware replacement where is_free=True and DGT connectors lack prices);
    # _finite_positive() already ignores 0.0 so genuinely free stations yield no paid bounds.
    for key in ("price_min", "price_max"):
        val = _finite_positive(record.get(key))
        if val is not None:
            candidates.append(val)
    for key in ("price_min", "price_max"):
        val = _finite_positive(claim.get(key))
        if val is not None:
            candidates.append(val)
    for raw_price in record.get("energy_prices") or []:
        val = _finite_positive(raw_price)
        if val is not None:
            candidates.append(val)
    by_current = record.get("energy_prices_by_current")
    if isinstance(by_current, dict):
        for cur in ("ac", "dc"):
            for raw_price in by_current.get(cur) or []:
                val = _finite_positive(raw_price)
                if val is not None:
                    candidates.append(val)
    for entry in record.get("pricing") or []:
        if not isinstance(entry, dict):
            continue
        if _is_non_eur_currency(entry.get("currency")):
            rejected_any = True
            continue
        unit = str(entry.get("unit") or "kwh").strip().lower()
        if unit and unit != "kwh":
            continue
        for key in ("price", "price_kwh", "eur_per_kwh"):
            val = _finite_positive(entry.get(key))
            if val is not None:
                candidates.append(val)
    tariff_details = record.get("tariff_details")
    if isinstance(tariff_details, dict):
        if _is_non_eur_currency(tariff_details.get("currency")):
            rejected_any = True
        else:
            val = _finite_positive(tariff_details.get("energy_eur_per_kwh"))
            if val is not None:
                candidates.append(val)
            for comp in tariff_details.get("components") or []:
                if not isinstance(comp, dict) or str(comp.get("type") or "").upper() != "ENERGY":
                    continue
                if _is_non_eur_currency(comp.get("currency")):
                    rejected_any = True
                    continue
                unit = str(comp.get("unit") or "kwh").strip().lower()
                if unit and unit != "kwh":
                    continue
                val = _finite_positive(comp.get("price"))
                if val is not None:
                    candidates.append(val)
    raw = record.get("raw")
    if isinstance(raw, dict):
        if _is_non_eur_currency(raw.get("currency")):
            rejected_any = True
        else:
            for raw_price in raw.get("energy_prices") or []:
                val = _finite_positive(raw_price)
                if val is not None:
                    candidates.append(val)

    if not candidates:
        return None, None, rejected_any
    valid = [
        val for val in candidates
        if val <= MAX_PLAUSIBLE_EUR_PER_KWH and not _looks_like_invalid_price_text(record, val)
    ]
    if not valid:
        return None, None, True
    return min(valid), max(valid), False


def _has_structured_tariff_conditions(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    if obj.get("usable_as_simple_energy_price") is False:
        return True
    if obj.get("conditional") is True or obj.get("has_non_energy_cost") is True or obj.get("conditional_free") is True:
        return True
    conditions = obj.get("conditions")
    if isinstance(conditions, (list, tuple, set)) and any(str(c).strip() for c in conditions):
        return True
    if isinstance(conditions, str) and conditions.strip():
        return True
    for key in ("hour_eur", "minimum_eur"):
        if _finite_positive(obj.get(key)) is not None:
            return True
    for comp in obj.get("components") or []:
        if isinstance(comp, dict) and str(comp.get("type") or "").upper() in {"TIME", "MINIMUM", "FLAT", "FREE_PERIOD"}:
            return True
    return False


def _tariff_caveat(record: Dict[str, Any], source_name: str) -> Optional[str]:
    """Identify tariffs that skew a general public median: structured conditions first, then text/ingest rules."""
    raw = record.get("raw") if isinstance(record.get("raw"), dict) else {}
    detail_tariff = (raw.get("detail") or {}).get("tariff") if isinstance(raw.get("detail"), dict) else None
    claim = record.get("charge_claim") if isinstance(record.get("charge_claim"), dict) else {}
    for structured in (record.get("tariff_details"), detail_tariff, claim):
        if _has_structured_tariff_conditions(structured):
            return "conditional"
    access = record.get("access") if isinstance(record.get("access"), dict) else {}
    access_claim = record.get("access_claim") if isinstance(record.get("access_claim"), dict) else {}
    if (
        access.get("level") == "restricted"
        or access_claim.get("level") == "restricted"
        or record.get("price_claim_type") == "access_limited_free"
    ):
        return "conditional"
    low_src = source_name.casefold()
    summary = str(claim.get("summary") or record.get("free_condition") or "")
    if "conditional" in low_src or _CONDITIONAL_SUMMARY_RE.search(summary):
        return "conditional"
    if "electromaps" in low_src:
        return "capped"
    return None


def _charging_current(record: Dict[str, Any], power_kw: Optional[float]) -> Optional[str]:
    """Classify a station's charging current using connector types first, falling back to power only when unknown."""
    tokens: List[str] = []
    for label in record.get("connector_labels") or []:
        if isinstance(label, str) and label.strip():
            tokens.append(label.strip())
    for conn in record.get("connectors") or []:
        if not isinstance(conn, dict):
            continue
        for key in ("type", "label", "current", "power_type"):
            val = conn.get(key)
            if isinstance(val, str) and val.strip():
                tokens.append(val.strip())
    has_dc = any(_DC_CONNECTOR_RE.search(tok) for tok in tokens)
    has_ac = any(_AC_CONNECTOR_RE.search(tok) and not _DC_CONNECTOR_RE.search(tok) for tok in tokens)
    if has_dc and not has_ac:
        return "dc"
    if has_ac and not has_dc:
        return "ac"
    if has_dc and has_ac:
        return "both"
    if power_kw is not None:
        return "dc" if power_kw >= FAST_POWER_MIN_KW else "ac"
    return None


def _price_source(record: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    """Return (tariff_source_name, fetch_date_or_None) without inheriting dates from other merged sources."""
    claim = record.get("charge_claim") or {}
    source = str(claim.get("source") or record.get("source") or "Fuente pública").strip() or "Fuente pública"
    sources = [entry for entry in (record.get("sources") or []) if isinstance(entry, dict)]
    matched_entries = [entry for entry in sources if entry.get("name") == source]
    fetched = next((entry.get("source_fetched_at") for entry in matched_entries if entry.get("source_fetched_at")), None)
    if not fetched:
        fetched = claim.get("fetched_at") or claim.get("checked_at")
    if not fetched:
        # Only fall back to top-level source_fetched_at on single-source records belonging to this
        # exact tariff source; merged records must not inherit a geometry-only source's fetch date.
        other_sources = [entry for entry in sources if entry.get("name") and entry.get("name") != source]
        if not other_sources and (not record.get("source") or record.get("source") == source):
            fetched = record.get("source_fetched_at")
    return source, (_date(fetched) if fetched else None)


def _summarize_prices(min_values: List[float], max_values: Optional[List[float]] = None) -> Dict[str, Any]:
    if not min_values:
        return {"count": 0, "min_eur": None, "p25_eur": None, "median_eur": None, "p75_eur": None, "max_eur": None}
    ordered = sorted(min_values)
    highs = max_values if max_values else min_values
    n = len(ordered)
    return {
        "count": n,
        "min_eur": round(ordered[0], 4),
        "p25_eur": round(ordered[n // 4], 4),
        "median_eur": round(float(statistics.median(ordered)), 4),
        "p75_eur": round(ordered[(3 * (n - 1)) // 4], 4),
        "max_eur": round(max(highs), 4),
    }


class SiteIndex:
    """Cities, station pages, and price/regional summaries for one data version."""

    def __init__(
        self,
        records: Iterable[Dict[str, Any]],
        generated_at: Optional[str],
        *,
        families: Optional[Callable[[Dict[str, Any]], Iterable[str]]] = None,
        lookup: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None,
    ) -> None:
        self.generated_at = generated_at
        count_families = (lambda record: len(set(families(record)))) if families else (lambda record: len(source_families(record)))
        by_city: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        spellings: Dict[str, Counter] = defaultdict(Counter)
        self.stations: Dict[str, Dict[str, Any]] = {}
        kept: Dict[str, Dict[str, Any]] = {}

        total_spanish = 0
        free_count = 0
        paid_mins: List[float] = []
        paid_maxs: List[float] = []
        uncond_mins: List[float] = []
        uncond_maxs: List[float] = []
        ac_mins: List[float] = []
        ac_maxs: List[float] = []
        uncond_ac_mins: List[float] = []
        uncond_ac_maxs: List[float] = []
        fast_mins: List[float] = []
        fast_maxs: List[float] = []
        uncond_fast_mins: List[float] = []
        uncond_fast_maxs: List[float] = []
        conditional_count = 0
        capped_count = 0
        excluded_outlier_count = 0
        by_source_mins: Dict[str, List[float]] = defaultdict(list)
        by_source_maxs: Dict[str, List[float]] = defaultdict(list)
        by_source_latest: Dict[str, str] = {}
        by_source_caveat: Dict[str, str] = {}
        free_sources: Counter = Counter()

        island_acc: Dict[str, Dict[str, Any]] = {
            key: {"key": key, "name": name, "total": 0, "free": 0, "fast": 0,
                  "price_mins": [], "price_maxs": [], "sources": Counter(), "city_keys": Counter()}
            for key, name, _bbox in CANARY_ISLANDS
        }

        for record in records:
            lat, lon = record.get("lat"), record.get("lon")
            if isinstance(lat, bool) or isinstance(lon, bool) or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            if not in_spain(record):
                continue
            total_spanish += 1
            compact = {key: record.get(key) for key in COMPACT_FIELDS}
            compact["families"] = count_families(record)
            compact["price_text"] = price_text(record)
            compact["page"] = has_page(record, compact["families"])
            compact["slug"] = station_slug(record)
            label = city_label(record)
            city_key = slugify(label) if label else None
            if label and city_key:
                by_city[city_key].append(compact)
                spellings[city_key][label] += 1
            if compact["page"]:
                self.stations[station_digest(record)] = compact
                if lookup is None:
                    kept[str(record.get("id"))] = record

            is_free = bool(record.get("is_free"))
            price_lo, price_hi, rejected_outlier = _station_price_bounds(record)
            if rejected_outlier:
                excluded_outlier_count += 1
            power = _finite_positive(record.get("max_power_kw"))
            current = _charging_current(record, power)
            caveat: Optional[str] = None
            if is_free:
                free_count += 1
                src_name, _src_date = _price_source(record)
                free_sources[src_name] += 1
            if price_lo is not None and price_hi is not None:
                src_name, src_date = _price_source(record)
                caveat = _tariff_caveat(record, src_name)
                if caveat == "conditional":
                    conditional_count += 1
                elif caveat == "capped":
                    capped_count += 1
                paid_mins.append(price_lo)
                paid_maxs.append(price_hi)
                if caveat is None:
                    uncond_mins.append(price_lo)
                    uncond_maxs.append(price_hi)

                # Attribute AC/DC presets strictly from per-connector tariffs when present,
                # or preserved per-current tariffs after official hardware replacement (e.g. DGT DATEX II);
                # fall back to station-level tariff ONLY for purely AC or purely DC stations.
                conn_ac: List[float] = []
                conn_dc: List[float] = []
                has_connector_prices = False
                for conn in record.get("connectors") or []:
                    if not isinstance(conn, dict):
                        continue
                    c_prices, _ = _connector_valid_prices(conn, record)
                    if not c_prices:
                        continue
                    has_connector_prices = True
                    c_cur = _connector_current(conn)
                    if c_cur == "ac":
                        conn_ac.extend(c_prices)
                    elif c_cur == "dc":
                        conn_dc.extend(c_prices)
                if not has_connector_prices:
                    by_current = record.get("energy_prices_by_current")
                    if isinstance(by_current, dict) and any(
                        isinstance(by_current.get(cur), list) and by_current.get(cur)
                        for cur in ("ac", "dc")
                    ):
                        has_connector_prices = True
                        for cur, target in (("ac", conn_ac), ("dc", conn_dc)):
                            for raw_val in by_current.get(cur) or []:
                                val = _finite_positive(raw_val)
                                if (
                                    val is not None
                                    and val <= MAX_PLAUSIBLE_EUR_PER_KWH
                                    and not _looks_like_invalid_price_text(record, val)
                                ):
                                    target.append(val)
                if has_connector_prices:
                    if conn_ac:
                        ac_mins.append(min(conn_ac))
                        ac_maxs.append(max(conn_ac))
                        if caveat is None:
                            uncond_ac_mins.append(min(conn_ac))
                            uncond_ac_maxs.append(max(conn_ac))
                    if conn_dc:
                        fast_mins.append(min(conn_dc))
                        fast_maxs.append(max(conn_dc))
                        if caveat is None:
                            uncond_fast_mins.append(min(conn_dc))
                            uncond_fast_maxs.append(max(conn_dc))
                elif current == "dc":
                    fast_mins.append(price_lo)
                    fast_maxs.append(price_hi)
                    if caveat is None:
                        uncond_fast_mins.append(price_lo)
                        uncond_fast_maxs.append(price_hi)
                elif current == "ac":
                    ac_mins.append(price_lo)
                    ac_maxs.append(price_hi)
                    if caveat is None:
                        uncond_ac_mins.append(price_lo)
                        uncond_ac_maxs.append(price_hi)

                by_source_mins[src_name].append(price_lo)
                by_source_maxs[src_name].append(price_hi)
                if caveat and src_name not in by_source_caveat:
                    by_source_caveat[src_name] = caveat
                if src_date and src_date > by_source_latest.get(src_name, ""):
                    by_source_latest[src_name] = src_date

            island_key = _island_for(float(lat), float(lon))
            if island_key is not None:
                slot = island_acc[island_key]
                slot["total"] += 1
                if is_free:
                    slot["free"] += 1
                if power is not None and power >= FAST_POWER_MIN_KW:
                    slot["fast"] += 1
                if price_lo is not None and price_hi is not None and caveat is None:
                    slot["price_mins"].append(price_lo)
                    slot["price_maxs"].append(price_hi)
                for src in source_families(record):
                    slot["sources"][src] += 1
                if city_key:
                    slot["city_keys"][city_key] += 1

        self.cities = {key: rows for key, rows in by_city.items() if len(rows) >= CITY_MIN_STATIONS}
        self.city_names = {key: spellings[key].most_common(1)[0][0] for key in self.cities}
        self._lookup = lookup or kept.get
        self.total_spanish_stations = total_spanish
        self.free_stations = free_count

        # Assign each Canary city page only to the island containing the majority of its stations,
        # preventing province-name leakage (e.g. "Santa Cruz de Tenerife" on La Palma).
        city_primary_island: Dict[str, Optional[str]] = {}
        for ckey, crows in self.cities.items():
            counts = Counter(
                isl for r in crows
                if (isl := _island_for(float(r["lat"]), float(r["lon"]))) is not None
            )
            if counts:
                top_island, top_count = counts.most_common(1)[0]
                city_primary_island[ckey] = top_island if top_count * 2 >= len(crows) else None
            else:
                city_primary_island[ckey] = None

        source_rows = []
        for src_name, vals in sorted(by_source_mins.items(), key=lambda item: (-len(item[1]), item[0].casefold())):
            summary = _summarize_prices(vals, by_source_maxs[src_name])
            source_rows.append({
                "source": src_name,
                "count": summary["count"],
                "min_eur": summary["min_eur"],
                "median_eur": summary["median_eur"],
                "max_eur": summary["max_eur"],
                "latest_fetched": by_source_latest.get(src_name),
                "caveat": by_source_caveat.get(src_name),
            })

        self.price_stats: Dict[str, Any] = {
            "total_spanish": total_spanish,
            "free_count": free_count,
            "conditional_count": conditional_count,
            "capped_count": capped_count,
            "excluded_outlier_count": excluded_outlier_count,
            "paid": _summarize_prices(paid_mins, paid_maxs),
            "unconditional": _summarize_prices(uncond_mins, uncond_maxs),
            "ac": _summarize_prices(ac_mins, ac_maxs),
            "unconditional_ac": _summarize_prices(uncond_ac_mins, uncond_ac_maxs),
            "fast": _summarize_prices(fast_mins, fast_maxs),
            "unconditional_fast": _summarize_prices(uncond_fast_mins, uncond_fast_maxs),
            "by_source": source_rows,
            "free_sources": free_sources.most_common(6),
        }

        self.canary_islands: Dict[str, Dict[str, Any]] = {}
        for key, _name, _bbox in CANARY_ISLANDS:
            slot = island_acc[key]
            linked_cities = [
                (ckey, self.city_names[ckey], len(self.cities[ckey]))
                for ckey, _cnt in slot["city_keys"].most_common()
                if (
                    ckey in self.cities
                    and ckey not in CANARY_ISLAND_SLUGS
                    and not _is_truncated_city(self.city_names[ckey])
                    and city_primary_island.get(ckey) == key
                )
            ]
            self.canary_islands[key] = {
                "key": key,
                "name": slot["name"],
                "total": slot["total"],
                "free": slot["free"],
                "fast": slot["fast"],
                "prices": _summarize_prices(slot["price_mins"], slot["price_maxs"]),
                "top_sources": slot["sources"].most_common(6),
                "cities": linked_cities,
            }

    def city_of(self, record: Dict[str, Any]) -> Optional[str]:
        label = city_label(record)
        return slugify(label) if label and slugify(label) in self.cities else None

    def full_record(self, digest: str) -> Optional[Dict[str, Any]]:
        compact = self.stations.get(digest)
        return self._lookup(str(compact["id"])) if compact else None


def _e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _date(value: Optional[str]) -> str:
    return str(value or "")[:10] or "fecha desconocida"


def price_text(record: Dict[str, Any]) -> str:
    source, fetched_date = _price_source(record)
    dated = f" (dato del {fetched_date})" if fetched_date else ""
    if record.get("is_free"):
        return f"Gratis según {source}{dated}. Comprueba las condiciones antes de ir."
    if record.get("price_min") is not None:
        return f"Desde {record['price_min']:.2f} €/kWh según {source}{dated}."
    return "Ninguna fuente publica el precio. Compruébalo en la app del operador."


def _hardware(record: Dict[str, Any]) -> str:
    parts = []
    labels = record.get("connector_labels") or []
    if labels:
        parts.append(", ".join(labels))
    if record.get("max_power_kw"):
        parts.append(f"hasta {record['max_power_kw']:g} kW")
    if record.get("total_evse"):
        parts.append(f"{record['total_evse']} puntos")
    return " · ".join(parts) or "Conectores no publicados"


STYLE = """
:root{color-scheme:light dark}
*{box-sizing:border-box}
body{font:16px/1.55 system-ui,-apple-system,sans-serif;margin:0;color:#0e1512;background:#f5f6f4}
main{max-width:860px;margin:0 auto;padding:24px 16px 48px}
a{color:#0d6b37;text-underline-offset:.18em}
a:focus-visible,button:focus-visible,input:focus-visible,summary:focus-visible{outline:2px solid #0e1512;outline-offset:2px}
h1{font-size:1.65rem;line-height:1.22;margin:.25em 0 .45em}
h2{font-size:1.25rem;line-height:1.3;margin:1.6em 0 .5em}
h3{font-size:1.05rem;line-height:1.35;margin:1.1em 0 .35em}
p{margin:0 0 .85em}
.muted{color:#5a6560}
.topnav{display:flex;flex-wrap:wrap;align-items:center;gap:4px 14px;padding-bottom:14px;margin-bottom:18px;border-bottom:1px solid rgba(14,21,18,.1);font-size:.94rem}
.topnav a{display:inline-flex;align-items:center;min-height:44px;text-decoration:none}
.topnav a:hover{text-decoration:underline}
.topnav .brand{font-weight:700;color:inherit;margin-right:auto}
.topnav a[aria-current="page"]{font-weight:700;text-decoration:underline}
.card{background:#fff;border:1px solid rgba(14,21,18,.1);border-radius:12px;padding:16px;margin:12px 0}
.notice{border-left:3px solid #0d6b37;background:rgba(13,107,55,.06);border-radius:0 10px 10px 0;padding:10px 14px;margin:12px 0;font-size:.95rem}
ul.list{list-style:none;padding:0;margin:10px 0}
ul.list li{background:#fff;border:1px solid rgba(14,21,18,.1);border-radius:10px;padding:10px 14px;margin:8px 0}
ul.bullets{padding-left:1.25rem;margin:.4em 0 .9em}
ul.bullets li+li{margin-top:.4em}
.cta{display:inline-flex;align-items:center;min-height:44px;background:#0e1512;color:#fff;padding:10px 16px;border-radius:10px;text-decoration:none;font-weight:600;margin:4px 8px 4px 0}
.cta.secondary{background:#fff;color:#0e1512;border:1px solid rgba(14,21,18,.2)}
.metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin:12px 0}
.metric{background:#fff;border:1px solid rgba(14,21,18,.1);border-radius:12px;padding:12px 14px}
.metric dt{font-size:.82rem;color:#5a6560;margin:0}
.metric dd{font-size:1.35rem;font-weight:700;font-variant-numeric:tabular-nums;margin:4px 0 0}
.form-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:12px 0}
.field{display:flex;flex-direction:column;gap:6px}
.field label{font-size:.9rem;font-weight:600}
.field input{min-height:44px;padding:8px 12px;border:1px solid rgba(14,21,18,.24);border-radius:10px;background:#fff;color:#0e1512;font:inherit;font-variant-numeric:tabular-nums;width:100%}
.presets{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 6px}
.preset-btn{min-height:40px;padding:6px 12px;border-radius:999px;border:1px solid rgba(14,21,18,.2);background:#f5f6f4;color:#0e1512;font:inherit;font-size:.88rem;cursor:pointer}
.preset-btn[aria-pressed="true"]{background:#0d6b37;border-color:#0d6b37;color:#fff;font-weight:600}
.result-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-top:14px}
.result-box{background:#f5f6f4;border:1px solid rgba(14,21,18,.1);border-radius:10px;padding:12px 14px}
.result-label{font-size:.82rem;color:#5a6560}
.result-value{font-size:1.45rem;font-weight:700;font-variant-numeric:tabular-nums;margin-top:2px}
.error-msg{color:#a42622;font-size:.92rem;font-weight:600;margin:8px 0 0}
.table-wrap{overflow-x:auto;border:1px solid rgba(14,21,18,.1);border-radius:12px;background:#fff;margin:12px 0}
table{border-collapse:collapse;width:100%;text-align:left;font-size:.94rem}
th,td{padding:11px 13px;border-bottom:1px solid rgba(14,21,18,.1);vertical-align:top}
thead th{background:rgba(14,21,18,.04);font-size:.85rem;font-weight:700}
tbody tr:last-child>*{border-bottom:0}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}
.chip{display:inline-flex;align-items:center;min-height:40px;padding:6px 12px;border-radius:999px;border:1px solid rgba(14,21,18,.14);background:#fff;text-decoration:none;font-size:.92rem}
details{margin:6px 0}
footer{margin-top:36px;padding-top:16px;border-top:1px solid rgba(14,21,18,.1);font-size:.9rem}
@media (max-width:640px){
  .metrics,.form-grid,.result-grid{grid-template-columns:1fr}
  .topnav .brand{flex-basis:100%;margin-right:0}
}
@media (prefers-color-scheme:dark){
  body{background:#0b0f0d;color:#edf1ee}
  a{color:#5fd393}
  a:focus-visible,button:focus-visible,input:focus-visible,summary:focus-visible{outline-color:#edf1ee}
  .muted,.metric dt,.result-label{color:#9aa59f}
  .topnav,footer{border-color:rgba(237,241,238,.12)}
  .card,ul.list li,.metric,.table-wrap,.chip,.cta.secondary{background:#141a17;border-color:rgba(237,241,238,.14);color:#edf1ee}
  .notice{border-color:#5fd393;background:rgba(95,211,147,.08)}
  .field input,.preset-btn,.result-box{background:#0b0f0d;border-color:rgba(237,241,238,.2);color:#edf1ee}
  .preset-btn[aria-pressed="true"]{background:#5fd393;border-color:#5fd393;color:#0b0f0d}
  .error-msg{color:#ff9b96}
  thead th{background:rgba(237,241,238,.06)}
  th,td{border-color:rgba(237,241,238,.12)}
  .cta{background:#edf1ee;color:#0b0f0d}
}
"""


def _format_price_input(value: float) -> str:
    """Format a €/kWh tariff preserving sub-cent precision while keeping at least 2 decimals."""
    raw = f"{value:.4f}"
    whole, frac = raw.split(".")
    frac = frac.rstrip("0")
    if len(frac) < 2:
        frac = frac.ljust(2, "0")
    return f"{whole}.{frac}"


def _round_cents_half_up(value: float) -> Decimal:
    return Decimal(f"{value:.10f}").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _eur(value: Optional[float]) -> str:
    return "—" if value is None else f"{_round_cents_half_up(value):.2f}".replace(".", ",") + " €"


def _eur_kwh(value: Optional[float]) -> str:
    return "—" if value is None else _format_price_input(value).replace(".", ",") + " €/kWh"


def _int(value: int) -> str:
    return f"{int(value):,}".replace(",", ".")


def _nav(current: str) -> str:
    links = (
        ("/cargadores", "Ciudades"),
        ("/calculadora-coste-recarga/", "Calculadora"),
        ("/comparar/electromaps/", "Comparativa"),
        ("/casos-de-uso/", "Casos de uso"),
        ("/coverage/", "Cobertura"),
    )
    items = ['<a class="brand" href="/">Volta Go</a>']
    for href, label in links:
        attr = ' aria-current="page"' if href == current else ""
        items.append(f'<a href="{href}"{attr}>{_e(label)}</a>')
    return f'<nav class="topnav" aria-label="Navegación de Volta Go">{"".join(items)}</nav>'


def _page(title: str, description: str, path: str, body: str, json_ld: Optional[Dict[str, Any]] = None) -> str:
    ld = ""
    if json_ld:
        ld = '<script type="application/ld+json">' + json.dumps(json_ld, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026") + "</script>"
    return (
        '<!doctype html><html lang="es"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        # STYLE has light and dark colours. Tell the browser before the CSS arrives, so the UI
        # it draws itself (scrollbars, the canvas behind the page) uses the same scheme.
        '<meta name="color-scheme" content="light dark">'
        f"<title>{_e(title)}</title><meta name=\"description\" content=\"{_e(description)}\">"
        f'<link rel="canonical" href="{_e(SITE_URL + path)}"><style>{STYLE}</style>{ld}</head>'
        f"<body><main>{body}"
        '<footer class="muted">Volta Go reúne fuentes públicas de puntos de recarga en España. '
        "La disponibilidad en directo y los precios se comprueban en la app y en el punto de recarga. "
        '<a href="/cargadores">Todas las ciudades</a> · '
        '<a href="/calculadora-coste-recarga/">Calculadora de coste</a> · '
        '<a href="/comparar/electromaps/">Comparativa</a> · '
        '<a href="/casos-de-uso/">Casos de uso</a> · '
        '<a href="/coverage/">Cobertura y fuentes</a> · '
        '<a href="/">Abrir Volta Go</a></footer>'
        "</main></body></html>"
    )


def render_index(index: SiteIndex) -> str:
    rows = sorted(index.cities, key=lambda key: index.city_names[key].casefold())
    items = "".join(f'<li><a href="/cargadores/{key}">{_e(index.city_names[key])}</a> '
                    f'<span class="muted">· {len(index.cities[key])} puntos</span></li>' for key in rows)
    body = (f"<h1>Puntos de recarga por ciudad</h1><p class=\"muted\">{len(rows)} ciudades con al menos "
            f"{CITY_MIN_STATIONS} puntos de recarga. Datos de {_date(index.generated_at)}.</p><ul class=\"list\">{items}</ul>")
    return _page("Puntos de recarga para coches eléctricos por ciudad | Volta Go",
                 "Puntos de recarga para coches eléctricos en España por ciudad, con fuentes públicas.",
                 "/cargadores", body)


def render_city(index: SiteIndex, key: str) -> Optional[str]:
    rows = index.cities.get(key)
    if rows is None:
        return None
    name = index.city_names[key]
    ordered = sorted(rows, key=lambda r: (not r["page"], -r["families"], str(r.get("name") or "")))
    items = []
    for record in ordered[:CITY_LIST_LIMIT]:
        title = _e(record.get("name") or "Punto de recarga")
        if record["page"]:
            title = f'<a href="/cargador/{record["slug"]}">{title}</a>'
        families = record["families"]
        items.append(f"<li><strong>{title}</strong><br><span class=\"muted\">{_e(record.get('address') or '')}</span><br>"
                     f"{_e(_hardware(record))} · {_e(record['price_text'])} "
                     f"<span class=\"muted\">· {families} fuente{'s' if families != 1 else ''}</span></li>")
    more = (f"<p class=\"muted\">Se muestran {CITY_LIST_LIMIT} de {len(rows)}. Abre el mapa para verlos todos.</p>"
            if len(rows) > CITY_LIST_LIMIT else "")
    free = sum(1 for r in rows if r.get("is_free"))
    body = (f"<h1>Puntos de recarga en {_e(name)}</h1>"
            f"<p>{len(rows)} puntos de recarga conocidos en {_e(name)}"
            f"{f', {free} con carga gratuita según alguna fuente' if free else ''}. Datos de {_date(index.generated_at)}.</p>"
            '<p><a class="cta" href="/">Ver disponibilidad en el mapa</a></p>'
            f'<ul class="list">{"".join(items)}</ul>{more}')
    return _page(f"Puntos de recarga en {name} | Volta Go",
                 f"{len(rows)} puntos de recarga para coches eléctricos en {name}, con conectores, potencia y fuentes públicas.",
                 f"/cargadores/{key}", body)


def render_station(index: SiteIndex, digest: str) -> Optional[str]:
    compact = index.stations.get(digest)
    record = index.full_record(digest)
    if compact is None or record is None:
        return None
    slug = compact["slug"]
    name = str(record.get("name") or "Punto de recarga")
    city_key = index.city_of(record)
    city = index.city_names.get(city_key, city_label(record) or "") if city_key else (city_label(record) or "")
    city_html = f'<a href="/cargadores/{city_key}">{_e(city)}</a>' if city_key else _e(city)
    operator = (record.get("raw") or {}).get("operator")
    sources = []
    for source in record.get("sources") or []:
        label = _e(source.get("name") or "Fuente")
        url = str(source.get("url") or "")
        link = f'<a href="{_e(url)}" rel="nofollow noopener">{label}</a>' if url.startswith("https://") else label
        licence = f" · Licencia: {_e(source['license'])}" if source.get("license") else ""
        attribution = f" · {_e(source['attribution'])}" if source.get("attribution") else ""
        fetched = f" · consultado {_date(source.get('source_fetched_at') or record.get('source_fetched_at'))}"
        evidence = f"<details><summary>Detalle de la fuente (en inglés)</summary>{_e(source.get('evidence'))}</details>" \
            if source.get("evidence") else ""
        sources.append(f"<li>{link}<span class=\"muted\">{attribution}{licence}{fetched}</span>{evidence}</li>")
    raw_directions = str((record.get("navigation") or {}).get("google") or "")
    directions = (raw_directions if raw_directions.startswith("https://")
                  else f"https://www.google.com/maps/search/?api=1&query={record['lat']:.6f},{record['lon']:.6f}")
    body = (f"<p class=\"muted\">{city_html}</p><h1>{_e(name)}</h1>"
            f"<p>{_e(record.get('address') or '')}</p>"
            f'<div class="card"><p><strong>Precio:</strong> {_e(price_text(record))}</p>'
            f"<p><strong>Conectores:</strong> {_e(_hardware(record))}</p>"
            + (f"<p><strong>Operador:</strong> {_e(operator)}</p>" if operator else "")
            + "<p class=\"muted\">La disponibilidad en directo no se muestra aquí; ábrelo en Volta Go o en la app del operador.</p></div>"
            f'<p><a class="cta" href="/">Abrir en Volta Go</a><a class="cta" href="{_e(directions)}" rel="nofollow noopener">Cómo llegar</a></p>'
            f"<h2>Fuentes ({len(sources)})</h2><ul class=\"list\">{''.join(sources)}</ul>"
            f"<p class=\"muted\">Datos de {_date(index.generated_at)}.</p>")
    address = {"@type": "PostalAddress", "streetAddress": record.get("address") or "", "addressCountry": "ES"}
    if city:
        address["addressLocality"] = city
    json_ld = {"@context": "https://schema.org", "@type": "Place", "name": name, "address": address,
               "geo": {"@type": "GeoCoordinates", "latitude": record["lat"], "longitude": record["lon"]},
               "url": f"{SITE_URL}/cargador/{slug}"}
    where = f" en {city}" if city else ""
    return _page(f"{name}{where} · punto de recarga | Volta Go",
                 f"Punto de recarga {name}{where}: conectores, potencia, precio publicado y {len(sources)} fuentes públicas.",
                 f"/cargador/{slug}", body, json_ld)


def render_calculator(index: SiteIndex) -> str:
    stats = index.price_stats
    paid = stats["paid"]
    ref = stats["unconditional"]
    ac = stats["unconditional_ac"]
    fast = stats["unconditional_fast"]
    free_count = stats["free_count"]
    excluded_non_ref = stats["conditional_count"] + stats["capped_count"]
    excluded_outliers = stats["excluded_outlier_count"]
    data_date = _date(index.generated_at)

    # Every paid preset tariff comes exclusively from unconditional, uncapped, valid stations in
    # the loaded dataset. Conditional subscriber tariffs and <=0.25 €/kWh-capped Electromaps rows
    # never become a default or reference tariff.
    presets: List[Tuple[str, float, str]] = []
    if ref["count"] > 0 and ref["median_eur"] is not None:
        presets.append((
            f"Referencia del catálogo ({_eur_kwh(ref['median_eur'])})",
            ref["median_eur"],
            f"Mediana de entrada de {_int(ref['count'])} estaciones de referencia del catálogo del {data_date} "
            "(excluyendo tarifas condicionales por suscripción, registros de Electromaps limitados a ≤0,25 €/kWh "
            "y valores atípicos; no es la mediana global del mercado en España).",
        ))
        if ac["count"] > 0 and ac["median_eur"] is not None:
            presets.append((
                f"Corriente alterna AC ({_eur_kwh(ac['median_eur'])})",
                ac["median_eur"],
                f"Mediana de {_int(ac['count'])} estaciones de referencia con conectores de corriente alterna (AC) en el catálogo del {data_date}.",
            ))
        if fast["count"] > 0 and fast["median_eur"] is not None:
            presets.append((
                f"Corriente continua DC / rápida ({_eur_kwh(fast['median_eur'])})",
                fast["median_eur"],
                f"Mediana de {_int(fast['count'])} estaciones de referencia con conectores DC o carga rápida ≥43 kW en el catálogo del {data_date}.",
            ))
        if ref["count"] > 1 and ref["min_eur"] is not None and ref["min_eur"] != ref["median_eur"]:
            presets.append((
                f"Mínima de referencia ({_eur_kwh(ref['min_eur'])})",
                ref["min_eur"],
                f"Tarifa numérica más baja entre las {_int(ref['count'])} estaciones de referencia del catálogo del {data_date}.",
            ))
    if free_count > 0:
        presets.append((
            "Gratis (0,00 €/kWh)",
            0.0,
            f"{_int(free_count)} puntos constan como gratuitos según alguna fuente del catálogo del {data_date}. Comprueba condiciones de acceso o aparcamiento.",
        ))

    default_kwh = 30.0
    default_consumption = 16.0
    has_unconditional = ref["count"] > 0 and ref["median_eur"] is not None
    # Multiply exact tariff first; round half-up to cents only when formatting euros for display.
    default_price: Optional[float] = ref["median_eur"] if has_unconditional else None
    if has_unconditional:
        default_basis = presets[0][2]
    elif paid["count"] > 0:
        default_basis = (
            f"El catálogo cargado del {data_date} no contiene actualmente tarifas generales sin condiciones "
            f"(constan {_int(excluded_non_ref)} estaciones con tarifa condicional por suscripción o limitada a ≤0,25 €/kWh, "
            "excluidas de la referencia). Introduce manualmente la tarifa €/kWh de tu operador."
        )
    else:
        default_basis = (
            f"El catálogo cargado del {data_date} no contiene tarifas numéricas por kWh. "
            "Introduce la tarifa €/kWh que publique el operador de tu estación."
        )

    initial_cost = _eur(default_kwh * default_price) if default_price is not None else "—"
    initial_km = f"{round((default_kwh / default_consumption) * 100)} km"
    initial_per_100 = _eur(default_consumption * default_price) if default_price is not None else "—"
    price_attr = _format_price_input(default_price) if default_price is not None else ""

    preset_buttons = ""
    if presets:
        btns = []
        for idx, (label, val, basis) in enumerate(presets):
            pressed = "true" if (has_unconditional and idx == 0) else "false"
            btns.append(
                f'<button type="button" class="preset-btn" data-price="{_format_price_input(val)}" '
                f'data-basis="{_e(basis)}" aria-pressed="{pressed}">{label}</button>'
            )
        preset_buttons = (
            '<div class="presets" role="group" aria-label="Tarifas de referencia del catálogo de Volta Go">'
            + "".join(btns)
            + "</div>"
        )

    range_metric = (
        f"{_eur_kwh(ref['min_eur'])} – {_eur_kwh(ref['max_eur'])}"
        if has_unconditional and ref["min_eur"] is not None and ref["max_eur"] is not None
        else "Sin tarifa general"
    )
    metrics_html = (
        '<dl class="metrics">'
        f'<div class="metric"><dt>Estaciones de referencia (€/kWh)</dt><dd>{_int(ref["count"])}</dd></div>'
        f'<div class="metric"><dt>Rango de referencia</dt><dd>{range_metric}</dd></div>'
        f'<div class="metric"><dt>Puntos gratuitos reportados</dt><dd>{_int(free_count)}</dd></div>'
        "</dl>"
    )

    scope_notice = (
        '<div class="notice"><strong>Qué miden estas cifras:</strong> resumen únicamente las estaciones con tarifa numérica '
        "general por kWh cargadas en el catálogo de Volta Go, no una media representativa de toda la recarga pública en España. "
        "Los registros de <strong>Electromaps por encima de 0,25 €/kWh no se ingieren</strong> en este catálogo, y las "
        "<strong>tarifas condicionales con suscripción</strong> (como la tarifa nocturna de Barcelona Endolla) se excluyen "
        "de la referencia y se señalan en la tabla de fuentes. Además, se descartan automáticamente valores atípicos superiores a "
        f"{_eur_kwh(MAX_PLAUSIBLE_EUR_PER_KWH)} y notas que expresan potencia (kW) en lugar de tarifa por kWh. "
        "Para un cálculo exacto, introduce la tarifa vigente de tu operador.</div>"
    )

    ref_table_html = ""
    if has_unconditional and ref["min_eur"] is not None and ref["median_eur"] is not None and ref["max_eur"] is not None:
        ref_rows = []
        for kwh in (10, 25, 50):
            ref_rows.append(
                f"<tr><th scope=\"row\">{kwh} kWh</th>"
                f"<td class=\"num\">{_eur(kwh * ref['min_eur'])}</td>"
                f"<td class=\"num\">{_eur(kwh * ref['median_eur'])}</td>"
                f"<td class=\"num\">{_eur(kwh * ref['max_eur'])}</td></tr>"
            )
        excl_parts = []
        if excluded_non_ref:
            excl_parts.append(f"excluidas {_int(excluded_non_ref)} con tarifa condicional o limitada en ingesta")
        if excluded_outliers:
            excl_parts.append(f"{_int(excluded_outliers)} descartadas por valor atípico o nota de potencia")
        excl_note = f" ({'; '.join(excl_parts)})" if excl_parts else ""
        ref_table_html = (
            "<h2>Costes orientativos con los datos del catálogo</h2>"
            f"<p class=\"muted\">Calculados multiplicando kWh por el mínimo ({_eur_kwh(ref['min_eur'])}), "
            f"la mediana de entrada ({_eur_kwh(ref['median_eur'])}) y el máximo publicado en estación ({_eur_kwh(ref['max_eur'])}) "
            f"sobre las {_int(ref['count'])} estaciones de referencia en España con tarifa por kWh en el catálogo del {data_date}{excl_note}.</p>"
            '<div class="table-wrap" role="region" aria-label="Costes orientativos según tarifas de referencia" tabindex="0">'
            "<table><thead><tr><th scope=\"col\">Energía cargada</th>"
            f"<th scope=\"col\" class=\"num\">Mínimo ({_eur_kwh(ref['min_eur'])})</th>"
            f"<th scope=\"col\" class=\"num\">Referencia catálogo ({_eur_kwh(ref['median_eur'])})</th>"
            f"<th scope=\"col\" class=\"num\">Máximo ({_eur_kwh(ref['max_eur'])})</th></tr></thead>"
            f"<tbody>{''.join(ref_rows)}</tbody></table></div>"
        )

    source_table_html = ""
    if stats["by_source"]:
        src_rows = []
        for row in stats["by_source"][:12]:
            dated = row["latest_fetched"] or "Fecha desconocida"
            note = ""
            if row.get("caveat") == "conditional":
                note = ' <span class="muted">(excluida de la referencia: tarifa condicional / suscripción)</span>'
            elif row.get("caveat") == "capped":
                note = ' <span class="muted">(excluida de la referencia: ingesta limitada a ≤0,25 €/kWh)</span>'
            src_rows.append(
                f"<tr><th scope=\"row\">{_e(row['source'])}{note}</th>"
                f"<td class=\"num\">{_int(row['count'])}</td>"
                f"<td class=\"num\">{_eur_kwh(row['min_eur'])} – {_eur_kwh(row['max_eur'])}</td>"
                f"<td class=\"num\">{_eur_kwh(row['median_eur'])}</td>"
                f"<td class=\"num\">{_e(dated)}</td></tr>"
            )
        source_table_html = (
            "<h2>Fuentes que aportan estas tarifas</h2>"
            "<p class=\"muted\">Solo se incluyen estaciones en España cuya fuente publica una tarifa numérica válida por kWh. "
            "Los puntos sin precio publicado nunca se estiman ni se cuentan como gratuitos; si una fuente de tarifa no indica fecha de consulta, se muestra como fecha desconocida.</p>"
            '<div class="table-wrap" role="region" aria-label="Fuentes con tarifas publicadas" tabindex="0">'
            "<table><thead><tr><th scope=\"col\">Fuente</th><th scope=\"col\" class=\"num\">Estaciones</th>"
            "<th scope=\"col\" class=\"num\">Rango</th><th scope=\"col\" class=\"num\">Mediana entrada</th>"
            "<th scope=\"col\" class=\"num\">Fecha fuente</th></tr></thead>"
            f"<tbody>{''.join(src_rows)}</tbody></table></div>"
        )
    else:
        source_table_html = (
            "<h2>Origen de los datos</h2>"
            f"<p class=\"muted\">En el conjunto de datos cargado ({data_date}) no hay estaciones con tarifa numérica válida de pago por kWh. "
            "Puedes introducir manualmente cualquier tarifa €/kWh o consultar el inventario de fuentes en "
            '<a href="/coverage/">Cobertura y fuentes</a>.</p>'
        )

    calc_script = (
        "<script>(function(){"
        "var kwhEl=document.getElementById('calc-kwh');"
        "var priceEl=document.getElementById('calc-price');"
        "var consEl=document.getElementById('calc-cons');"
        "var costOut=document.getElementById('out-cost');"
        "var kmOut=document.getElementById('out-km');"
        "var per100Out=document.getElementById('out-per100');"
        "var basisEl=document.getElementById('calc-basis');"
        "var errEl=document.getElementById('calc-error');"
        "var buttons=Array.prototype.slice.call(document.querySelectorAll('.preset-btn'));"
        "function parseRaw(el){var s=String(el.value||'').trim();if(!s)return {empty:true,invalid:false,val:null};if(!/^[0-9]+(?:[.,][0-9]+)?$/.test(s))return {empty:false,invalid:true,val:null};var v=Number(s.replace(',','.'));if(!isFinite(v)||v<0||v>100000)return {empty:false,invalid:true,val:null};return {empty:false,invalid:false,val:v};}"
        "function fmtEur(v){if(v===null)return '—';var c=Math.floor(Number((v*100).toFixed(8))+0.5);return (c/100).toFixed(2).replace('.',',')+' €';}"
        "function update(){"
        "var rk=parseRaw(kwhEl),rp=parseRaw(priceEl),rc=parseRaw(consEl);"
        "var badCons=rc.invalid||(rc.val!==null&&rc.val<=0);"
        "if(rk.invalid||rp.invalid||badCons){"
        "errEl.textContent='Introduce valores numéricos válidos (0 o superior para energía y tarifa; mayor que 0 para consumo).';"
        "errEl.hidden=false;"
        "}else{errEl.textContent='';errEl.hidden=true;}"
        "var kwh=rk.val,price=rp.val,cons=(!badCons)?rc.val:null;"
        "costOut.textContent=(kwh!==null&&price!==null)?fmtEur(kwh*price):'—';"
        "kmOut.textContent=(kwh!==null&&cons!==null&&cons>0)?Math.round((kwh/cons)*100)+' km':'—';"
        "per100Out.textContent=(price!==null&&cons!==null&&cons>0)?fmtEur(cons*price):'—';"
        "}"
        "buttons.forEach(function(btn){btn.addEventListener('click',function(){"
        "priceEl.value=btn.getAttribute('data-price')||'';"
        "basisEl.textContent=btn.getAttribute('data-basis')||'';"
        "buttons.forEach(function(b){b.setAttribute('aria-pressed',b===btn?'true':'false');});"
        "update();"
        "});});"
        "priceEl.addEventListener('input',function(){"
        "buttons.forEach(function(b){b.setAttribute('aria-pressed','false');});"
        "basisEl.textContent='Tarifa personalizada introducida manualmente.';"
        "update();"
        "});"
        "kwhEl.addEventListener('input',update);"
        "consEl.addEventListener('input',update);"
        "update();"
        "})();</script>"
    )

    body = (
        _nav("/calculadora-coste-recarga/")
        + "<h1>Calculadora de coste de recarga de coche eléctrico</h1>"
        + f"<p>Estima cuánto cuesta cargar tu coche eléctrico usando las tarifas por kWh disponibles en el catálogo de Volta Go "
        + f"(catálogo del {data_date}) o introduciendo la tarifa exacta del operador que vayas a utilizar.</p>"
        + metrics_html
        + scope_notice
        + '<section class="card" aria-labelledby="calc-heading">'
        + '<h2 id="calc-heading" style="margin-top:0">Calcula tu sesión</h2>'
        + (f"<p class=\"muted\">Elige una referencia del catálogo cargado o escribe tu propia tarifa en €/kWh:</p>{preset_buttons}" if presets else "")
        + '<form id="charge-calc" onsubmit="return false" novalidate>'
        + '<div class="form-grid">'
        + '<div class="field"><label for="calc-kwh">Energía a cargar (kWh)</label>'
        + f'<input id="calc-kwh" type="text" inputmode="decimal" autocomplete="off" spellcheck="false" value="{int(default_kwh)}"></div>'
        + '<div class="field"><label for="calc-price">Tarifa (€/kWh)</label>'
        + f'<input id="calc-price" type="text" inputmode="decimal" autocomplete="off" spellcheck="false" value="{_e(price_attr)}" placeholder="0,00"></div>'
        + '<div class="field"><label for="calc-cons">Consumo medio (kWh/100 km)</label>'
        + f'<input id="calc-cons" type="text" inputmode="decimal" autocomplete="off" spellcheck="false" value="{int(default_consumption)}"></div>'
        + "</div></form>"
        + '<p id="calc-error" class="error-msg" role="alert" hidden></p>'
        + f'<p id="calc-basis" class="muted" style="font-size:.9rem">{_e(default_basis)}</p>'
        + '<div class="result-grid" role="status" aria-live="polite">'
        + f'<div class="result-box"><div class="result-label">Coste estimado</div><div id="out-cost" class="result-value">{initial_cost}</div></div>'
        + f'<div class="result-box"><div class="result-label">Autonomía aproximada</div><div id="out-km" class="result-value">{initial_km}</div></div>'
        + f'<div class="result-box"><div class="result-label">Coste por 100 km</div><div id="out-per100" class="result-value">{initial_per_100}</div></div>'
        + "</div>"
        + '<noscript><p class="muted" style="margin-top:10px">Activa JavaScript para recalcular al instante; abajo tienes los costes precalculados con los datos del catálogo.</p></noscript>'
        + '<div class="notice"><strong>Qué no incluye este cálculo:</strong> posibles tarifas de aparcamiento, cobros por minuto, cuotas de inicio de sesión o recargos por ocupación. Volta Go no cobra ni inicia recargas; comprueba siempre el precio final en la app del operador antes de enchufar.</div>'
        + "</section>"
        + ref_table_html
        + source_table_html
        + '<p><a class="cta" href="/">Buscar puntos por precio en el mapa</a>'
        + '<a class="cta secondary" href="/cargadores">Ver ciudades en España</a></p>'
        + calc_script
    )
    json_ld = {
        "@context": "https://schema.org",
        "@type": "WebApplication",
        "name": "Calculadora de coste de recarga de coche eléctrico | Volta Go",
        "applicationCategory": "UtilitiesApplication",
        "operatingSystem": "Web",
        "inLanguage": "es",
        "url": f"{SITE_URL}/calculadora-coste-recarga/",
    }
    return _page(
        "Calculadora de coste de recarga de coche eléctrico | Volta Go",
        "Calcula el coste de recargar un coche eléctrico con las tarifas por kWh disponibles en el catálogo de Volta Go en España.",
        "/calculadora-coste-recarga/",
        body,
        json_ld,
    )


def render_compare_electromaps(index: SiteIndex) -> str:
    body = (
        _nav("/comparar/electromaps/")
        + "<h1>Volta Go frente a Electromaps y PlugShare</h1>"
        + "<p>Comparativa honesta de qué resuelve cada herramienta para buscar cargadores de coche eléctrico en España, "
        + "dónde es más fuerte cada una y qué limitaciones tiene Volta Go.</p>"
        + '<div class="notice"><strong>En resumen:</strong> Volta Go es un mapa gratuito sin registro centrado en reunir registros oficiales y datos abiertos con fuente y fecha en cada precio, pero <strong>no inicia ni cobra recargas</strong>. Si necesitas activar y pagar desde la misma app o usar llavero RFID, Electromaps cubre ese paso; si priorizas el histórico internacional de <em>check-ins</em> y fotos de conductores, PlugShare destaca ahí.</div>'
        + '<div class="notice"><strong>Transparencia sobre fuentes:</strong> Volta Go también muestra anotaciones de precio comunitario con fecha y datos públicos atribuidos a Electromaps en determinadas zonas de España (detallados en <a href="/coverage/">Cobertura y fuentes</a>). Volta Go no está afiliada ni es un servicio oficial de Electromaps ni de PlugShare.</div>'
        + "<h2>Comparativa directa</h2>"
        + '<div class="table-wrap" role="region" aria-label="Comparativa entre Volta Go, Electromaps y PlugShare" tabindex="0">'
        + "<table><thead><tr>"
        + '<th scope="col">Criterio</th>'
        + '<th scope="col">Volta Go</th>'
        + '<th scope="col">Electromaps</th>'
        + '<th scope="col">PlugShare</th>'
        + "</tr></thead><tbody>"
        + "<tr><th scope=\"row\">Qué hace mejor</th>"
        + "<td>Buscar cargadores y comparar precios publicados con fuente y fecha explícitas, sin crear cuenta.</td>"
        + "<td>Localizar puntos, planificar rutas y activar/pagar recargas en su red compatible en España y Europa.</td>"
        + "<td>Mapa colaborativo internacional con gran volumen de <em>check-ins</em>, fotos y avisos recientes de conductores.</td></tr>"
        + "<tr><th scope=\"row\">Iniciar y pagar recarga</th>"
        + "<td><strong>No.</strong> Enlaza a la fuente o al operador; no procesa pagos ni activa sesiones.</td>"
        + "<td><strong>Sí</strong> en estaciones compatibles mediante la app o llavero/tarjeta RFID (Electropass).</td>"
        + "<td><em>Pay with PlugShare</em> solo está documentado en ubicaciones participantes concretas (como estaciones EVgo en California, EE. UU.); en España funciona sobre todo como directorio y comunidad.</td></tr>"
        + "<tr><th scope=\"row\">Cuenta para consultar el mapa</th>"
        + "<td>No. Búsqueda, mapa y filtros funcionan sin iniciar sesión.</td>"
        + "<td>El mapa web se puede consultar sin iniciar sesión; se requiere cuenta para activar o pagar recargas, guardar favoritos y ver historial.</td>"
        + "<td>El mapa es consultable sin cuenta; requiere registro para publicar <em>check-ins</em> o guardar viajes.</td></tr>"
        + "<tr><th scope=\"row\">Transparencia de fuentes y precios</th>"
        + "<td>Cada precio muestra su fuente y fecha; un precio desconocido nunca se marca como gratis y el aparcamiento se separa de la recarga. Inventario público en <a href=\"/coverage/\">/coverage/</a>.</td>"
        + "<td>Combina datos de operadores conectados y aportaciones de su comunidad; las tarifas dependen del operador y del método de pago.</td>"
        + "<td>Principalmente reportes de la comunidad y datos de redes; la precisión del precio depende de los avisos recientes.</td></tr>"
        + "<tr><th scope=\"row\">Estado en tiempo real</th>"
        + "<td>Limitado a feeds públicos conectados (p. ej. MapaREVE, Barcelona Endolla o Spirii AFIR España); el resto son datos de catálogo.</td>"
        + "<td>Estado en tiempo real en estaciones conectadas a su plataforma de interoperabilidad.</td>"
        + "<td>Estado en redes compatibles complementado con <em>check-ins</em> recientes de usuarios.</td></tr>"
        + "<tr><th scope=\"row\">Llavero o tarjeta RFID</th>"
        + "<td>No vende ni gestiona llaves RFID.</td>"
        + "<td>Sí (Electropass físico en formato llavero o tarjeta; consulta precio vigente en su tienda oficial).</td>"
        + "<td>Enfoque de directorio y comunidad; consulta en plugshare.com las opciones disponibles en tu región.</td></tr>"
        + "<tr><th scope=\"row\">Plataformas y coche conectado</th>"
        + "<td>Web / PWA en voltago.app y app nativa para iPhone.</td>"
        + "<td>Web, iOS (con Apple CarPlay) y Android, con planificador de rutas.</td>"
        + "<td>Web, iOS, Android, Apple CarPlay y Android Auto, con planificador de viajes.</td></tr>"
        + "</tbody></table></div>"
        + "<h2>Cuándo conviene usar cada una</h2>"
        + '<div class="card"><h3>Elige Volta Go si…</h3>'
        + '<ul class="bullets">'
        + "<li>Quieres comprobar rápido qué puntos públicos, municipales o gratuitos existen en una zona de España sin crear una cuenta.</li>"
        + "<li>Prefieres ver <strong>de qué fuente oficial sale cada dato y de qué fecha es</strong> (DGT NAP, MapaREVE, Canarias te recarga, Endolla, València, Madrid, Zaragoza, ICAEN, Navarra, Castilla y León, OpenStreetMap) antes de conducir hasta allí.</li>"
        + "<li>Quieres filtrar por tope en €/kWh sin que los cargadores con tarifa desconocida se cuelen como gratuitos.</li>"
        + "</ul></div>"
        + '<div class="card"><h3>Elige Electromaps si…</h3>'
        + '<ul class="bullets">'
        + "<li>Quieres localizar un cargador, planificar una ruta (incluyendo soporte de Apple CarPlay) y <strong>empezar y pagar la carga</strong> desde la misma aplicación o con un llavero RFID (Electropass) en redes compatibles.</li>"
        + "<li>Necesitas consultar reseñas de una comunidad consolidada en España y Europa o descargar facturas de tus sesiones.</li>"
        + "</ul></div>"
        + '<div class="card"><h3>Elige PlugShare si…</h3>'
        + '<ul class="bullets">'
        + "<li>Viajas con frecuencia fuera de España y quieres apoyarte en un gran histórico internacional de <em>check-ins</em>, fotos y notas prácticas de otros conductores.</li>"
        + "<li>Te interesa cruzar opiniones recientes de fiabilidad en destino o usar Android Auto junto con su capa comunitaria.</li>"
        + "</ul></div>"
        + "<h2>Por qué muchos conductores combinan más de una app</h2>"
        + "<p>Ningún directorio cubre el 100 % de los operadores ni garantiza que un poste no haya fallado hace cinco minutos. "
        + "Un flujo habitual es descubrir opciones baratas o gratuitas y verificar fuentes oficiales en Volta Go, estimar el coste en la "
        + '<a href="/calculadora-coste-recarga/">calculadora de recarga</a> y abrir la app del operador (o una app de pago como Electromaps) al llegar al punto.</p>'
        + '<p class="muted">Comparativa revisada en diciembre de 2026. Las funciones, cobertura y tarifas de Electromaps y PlugShare pueden cambiar; '
        + 'consulta siempre <a href="https://www.electromaps.com/" rel="nofollow noopener">electromaps.com</a> y '
        + '<a href="https://www.plugshare.com/" rel="nofollow noopener">plugshare.com</a> para confirmar sus condiciones actuales.</p>'
        + '<p><a class="cta" href="/">Abrir el mapa de Volta Go</a>'
        + '<a class="cta secondary" href="/coverage/">Ver fuentes y límites de Volta Go</a></p>'
    )
    return _page(
        "Volta Go frente a Electromaps y PlugShare | Comparativa honesta",
        "Comparativa clara entre Volta Go, Electromaps y PlugShare para encontrar puntos de recarga en España: fuentes, pagos, registro y límites.",
        "/comparar/electromaps/",
        body,
    )


def render_use_cases(index: SiteIndex) -> str:
    data_date = _date(index.generated_at)
    tenerife = index.canary_islands["tenerife"]
    canarias_total = sum(island["total"] for island in index.canary_islands.values())
    canarias_free = sum(island["free"] for island in index.canary_islands.values())
    canarias_fast = sum(island["fast"] for island in index.canary_islands.values())

    if canarias_total > 0:
        tenerife_summary = (
            '<dl class="metrics">'
            f'<div class="metric"><dt>Puntos en Tenerife</dt><dd>{_int(tenerife["total"])}</dd></div>'
            f'<div class="metric"><dt>Carga rápida (≥43 kW) en Tenerife</dt><dd>{_int(tenerife["fast"])}</dd></div>'
            f'<div class="metric"><dt>Total en Canarias</dt><dd>{_int(canarias_total)}</dd></div>'
            "</dl>"
            f"<p class=\"muted\">Cifras del catálogo cargado del {data_date} "
            f"({_int(canarias_free)} puntos gratuitos reportados y {_int(canarias_fast)} rápidos ≥43 kW en el archipiélago). "
            "La disponibilidad en directo debe comprobarse en el mapa o en la app del operador.</p>"
        )
    else:
        tenerife_summary = (
            '<div class="notice">En este momento no hay puntos de Canarias cargados en el resumen de esta página. '
            'Puedes abrir el mapa para explorar las islas o revisar el estado de las fuentes documentadas para Canarias '
            '(<strong>Canarias te recarga</strong>, <strong>DGT NAP</strong>, <strong>MapaREVE</strong>, listas públicas y OpenStreetMap) '
            'en <a href="/coverage/">Cobertura y fuentes</a>.</div>'
        )

    tenerife_city_links = ""
    if tenerife["cities"]:
        chips = "".join(
            f'<a class="chip" href="/cargadores/{ckey}">{_e(cname)} ({count})</a>'
            for ckey, cname, count in tenerife["cities"][:12]
        )
        tenerife_city_links = (
            "<h3>Municipios de Tenerife con página propia</h3>"
            f'<div class="chips">{chips}</div>'
        )

    other_islands = [
        index.canary_islands[key]
        for key, _name, _bbox in CANARY_ISLANDS
        if key != "tenerife" and index.canary_islands[key]["total"] > 0
    ]
    islands_table_html = ""
    if other_islands:
        rows = []
        for isl in other_islands:
            city_html = ", ".join(
                f'<a href="/cargadores/{ckey}">{_e(cname)}</a>'
                for ckey, cname, _cnt in isl["cities"][:4]
            ) or "Ver en el mapa"
            price_str = (
                f"{_eur_kwh(isl['prices']['min_eur'])} – {_eur_kwh(isl['prices']['max_eur'])}"
                if isl["prices"]["count"] > 0 else "Según operador"
            )
            rows.append(
                f"<tr><th scope=\"row\">{_e(isl['name'])}</th>"
                f"<td class=\"num\">{_int(isl['total'])}</td>"
                f"<td class=\"num\">{_int(isl['fast'])}</td>"
                f"<td class=\"num\">{_int(isl['free'])}</td>"
                f"<td class=\"num\">{price_str}</td>"
                f"<td>{city_html}</td></tr>"
            )
        islands_table_html = (
            "<h2>Cobertura documentada en el resto de Canarias</h2>"
            '<div class="table-wrap" role="region" aria-label="Cobertura por isla en Canarias" tabindex="0">'
            "<table><thead><tr><th scope=\"col\">Isla</th><th scope=\"col\" class=\"num\">Puntos</th>"
            "<th scope=\"col\" class=\"num\">≥43 kW</th><th scope=\"col\" class=\"num\">Gratis</th>"
            "<th scope=\"col\" class=\"num\">Rango publicado</th><th scope=\"col\">Municipios</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>"
        )
    else:
        islands_table_html = (
            "<h2>Resto del archipiélago canario</h2>"
            "<p>La cobertura documentada de Volta Go cubre todo el territorio español, incluidas "
            "<strong>Gran Canaria, Lanzarote, Fuerteventura, La Palma, La Gomera y El Hierro</strong>, "
            "a través del mapa público <strong>Canarias te recarga</strong>, el registro nacional <strong>DGT NAP</strong>, "
            "<strong>MapaREVE</strong> y fuentes abiertas como OpenStreetMap y OpenChargeMap.</p>"
        )

    body = (
        _nav("/casos-de-uso/")
        + "<h1>Guías y casos de uso para cargar tu coche eléctrico</h1>"
        + "<p>Cómo planificar recargas reales usando la cobertura y las fuentes públicas que Volta Go documenta, "
        + "empezando por <strong>Tenerife y las Islas Canarias</strong> y siguiendo por uso urbano y viajes en España.</p>"
        + "<h2>Tenerife y Canarias: rutas clave y qué revisar antes de salir</h2>"
        + tenerife_summary
        + '<div class="card"><h3>1. Eje Norte–Sur de Tenerife (TF-5 y TF-1: Santa Cruz / La Laguna ↔ Costa Adeje / Arona)</h3>'
        + "<p>La mayor concentración de cargadores documentados en Tenerife se reparte entre el área metropolitana "
        + "(Santa Cruz de Tenerife y San Cristóbal de La Laguna), el corredor norte (Puerto de la Cruz y La Orotava) "
        + "y el sur turístico y entorno del aeropuerto (Granadilla de Abona, Adeje y Arona).</p>"
        + '<ul class="bullets">'
        + "<li><strong>Conector y potencia:</strong> muchos puntos urbanos y hoteleros son de corriente alterna (Type 2 de 7,4 a 22 kW); para paradas breves en ruta, filtra por carga rápida (CCS2 ≥43 kW).</li>"
        + "<li><strong>Aparcamiento aparte:</strong> en centros comerciales, hoteles y parkings públicos la energía puede anunciarse barata o gratuita mientras el parking es de pago o exclusivo para clientes.</li>"
        + "<li><strong>Subidas al interior y al Teide:</strong> el desnivel aumenta mucho el consumo en subida (aunque recuperes energía al bajar). Sal con margen suficiente y ten localizado un punto alternativo antes de iniciar el ascenso.</li>"
        + "</ul>"
        + tenerife_city_links
        + "</div>"
        + '<div class="card"><h3>2. Qué fuentes documentan Canarias en Volta Go</h3>'
        + '<ul class="bullets">'
        + "<li><strong>Canarias te recarga:</strong> mapa público autonómico cuyas fichas de estación se enriquecen en Volta Go con conectores, potencia, horarios, avisos de acceso y tarifa publicada cuando consta.</li>"
        + "<li><strong>DGT National Access Point (NAP) y MapaREVE:</strong> registro nacional de puntos de recarga y tarifas/estado OCPI públicos en todo el ámbito español.</li>"
        + "<li><strong>Listas públicas y corroboración abierta:</strong> tiendas con recarga gratuita publicada (como Lidl donde aplica), Feníe Energía, OpenStreetMap y OpenChargeMap.</li>"
        + "</ul>"
        + '<p class="muted">Volta Go nunca inventa tarifas ni convierte un cargador con condiciones de acceso o tarifa por horas en gratuito.</p></div>'
        + islands_table_html
        + "<h2>Otros casos de uso en España</h2>"
        + '<div class="card"><h3>Recarga urbana y compras diarias (gratis o bajo coste)</h3>'
        + "<p>Si puedes cargar mientras haces la compra o aparcas en ciudad, filtra en Volta Go por puntos gratuitos o fija un tope máximo en €/kWh. "
        + "El catálogo incluye redes municipales y autonómicas abiertas como <strong>València OpenData</strong>, <strong>Barcelona Endolla</strong>, "
        + "<strong>Madrid</strong>, <strong>Zaragoza</strong>, <strong>ICAEN Cataluña</strong>, <strong>Navarra IDENA</strong> y <strong>Castilla y León</strong>, "
        + "además de listas públicas de supermercados como Lidl.</p>"
        + '<p>Antes de desplazarte, revisa en la ficha si el punto tiene límite de tiempo, requisito de cliente o tarifa de parking independiente, y calcula el coste en la '
        + '<a href="/calculadora-coste-recarga/">calculadora de coste de recarga</a>.</p></div>'
        + '<div class="card"><h3>Viajes por carretera: corroborar antes de llegar</h3>'
        + "<p>Para trayectos largos conviene priorizar estaciones corroboradas por dos o más fuentes independientes y confirmar el estado en tiempo real en la app del operador antes de desviarte. "
        + 'Si quieres saber cuándo conviene complementar Volta Go con una app de pago o comunidad, revisa nuestra <a href="/comparar/electromaps/">comparativa con Electromaps y PlugShare</a>.</p></div>'
        + '<p><a class="cta" href="/">Explorar el mapa de Volta Go</a>'
        + '<a class="cta secondary" href="/cargadores">Ver todas las ciudades</a>'
        + '<a class="cta secondary" href="/coverage/">Estado de fuentes y cobertura</a></p>'
    )
    return _page(
        "Casos de uso de recarga eléctrica: Tenerife, Canarias y España | Volta Go",
        "Guías prácticas para cargar tu coche eléctrico en Tenerife, Islas Canarias y España usando las fuentes públicas y cobertura documentada de Volta Go.",
        "/casos-de-uso/",
        body,
    )


def render_sitemap(index: SiteIndex) -> str:
    lastmod = _date(index.generated_at) if index.generated_at else None
    urls = [
        SITE_URL + "/",
        SITE_URL + "/cargadores",
        *(SITE_URL + path for path in STATIC_SITEMAP_PATHS),
        *(SITE_URL + path for path in GUIDE_PATHS),
    ]
    urls += [f"{SITE_URL}/cargadores/{key}" for key in sorted(index.cities)]
    urls += [f"{SITE_URL}/cargador/{compact['slug']}" for compact in sorted(index.stations.values(), key=lambda c: c["slug"])]
    tag = f"<lastmod>{lastmod}</lastmod>" if lastmod else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "".join(f"  <url><loc>{_e(url)}</loc>{tag}</url>\n" for url in urls) + "</urlset>\n")


def not_found_page() -> str:
    return _page("Página no encontrada | Volta Go", "Página no encontrada.", "/cargadores",
                 '<h1>Página no encontrada</h1><p>Puede que este punto de recarga ya no esté en las fuentes públicas. '
                 '<a href="/cargadores">Ver todas las ciudades</a>.</p>')


def route(index: SiteIndex, path: str) -> Tuple[int, str, str, Dict[str, str]]:
    """(status, content type, body, extra headers) for a crawlable path."""
    path = path.rstrip("/") or "/"
    html_type = "text/html; charset=utf-8"
    if path == "/sitemap.xml":
        return 200, "application/xml; charset=utf-8", render_sitemap(index), {}
    if path == "/cargadores":
        return 200, html_type, render_index(index), {}
    if path == "/calculadora-coste-recarga":
        return 200, html_type, render_calculator(index), {}
    if path == "/comparar/electromaps":
        return 200, html_type, render_compare_electromaps(index), {}
    if path == "/casos-de-uso":
        return 200, html_type, render_use_cases(index), {}
    match = re.fullmatch(r"/cargadores/([a-z0-9-]+)", path)
    if match:
        page = render_city(index, match.group(1))
        return (200, html_type, page, {}) if page else (404, html_type, not_found_page(), {})
    # A station is found by the hash of its ID; a renamed station's old URL redirects.
    match = re.fullmatch(r"/cargador/(?:[a-z0-9-]*-)?([0-9a-f]{8})", path)
    compact = index.stations.get(match.group(1)) if match else None
    if compact is not None and path != f"/cargador/{compact['slug']}":
        return 301, html_type, "", {"Location": f"/cargador/{compact['slug']}"}
    page = render_station(index, match.group(1)) if compact is not None else None
    if page is None:
        return 404, html_type, not_found_page(), {}
    return 200, html_type, page, {}
