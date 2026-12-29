"""Structured tariff eligibility, winning-quote provenance, and monotonic site restrictions.

Pure Python stdlib only. Evaluates general unconditional public EUR/kWh reference
eligibility strictly from structured source fields, OCPI tariff/restriction objects,
and canonical enums — never from free-text comments, descriptions, or parking-floor
heuristics. Fails closed on explicit non-kWh units and malformed/invalid inputs,
while preserving full numeric precision through classification and conflict detection.
"""
from __future__ import annotations

import math
import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Tuple

OSM_ACCESS_FIELDS: Tuple[str, ...] = ("access", "access:charging_station")
OSM_VEHICLE_FIELDS: Tuple[str, ...] = ("motorcar", "vehicle", "motor_vehicle")
OSM_RESTRICTED_ACCESS_VALUES = frozenset({
    "private", "customers", "customer", "permit", "no", "delivery", "employees", "employee",
    "staff", "forestry", "agricultural", "residents", "resident", "destination", "discouraged",
    "military", "members",
})

OCM_RESTRICTED_USAGE_TITLES = frozenset({
    "privately owned", "privately owned - notice required",
    "private - for staff, visitors or customers", "private - restricted access",
    "restricted", "private",
})
OCM_RESTRICTED_USAGE_IDS = frozenset({2, 3, 6})
OCM_NON_OPERATIONAL_STATUS_TITLES = frozenset({
    "not operational", "non-operational", "non operational", "planned for future date", "planned",
    "removed (decommissioned)", "removed (duplicate listing)", "removed", "decommissioned",
    "temporarily unavailable", "out of service", "inoperative",
})
OCM_NON_OPERATIONAL_STATUS_IDS = frozenset({30, 100, 150, 200, 210})

OCPI_PUBLIC_PARKING_RESTRICTIONS = frozenset({"EV_ONLY", "PLUGGED"})
OCPI_BAY_LEVEL_PARKING_RESTRICTIONS = frozenset({"DISABLED", "MOTORCYCLES"})
OCPI_ALLOWED_TARIFF_TYPES = frozenset({"", "REGULAR", "AD_HOC_PAYMENT"})
OCPI_NON_ENERGY_DIMENSIONS = frozenset({"TIME", "FLAT", "PARKING_TIME"})
ALLOWED_ENERGY_UNITS = frozenset({"kwh", "energy"})

_NUMERIC_STR_RE = re.compile(r"^\d+(?:[.,]\d+)?$")
_CLEAN_OSM_ZERO_RE = re.compile(r"^(?:0(?:[.,]0+)?(?:\s*(?:€|eur)(?:\s*/\s*kwh)?)?|free|gratis|gratuita|gratuito)$", re.I)
_CLEAN_OSM_KWH_RE = re.compile(
    r"^(?:(?:€|eur)\s*(\d+(?:[.,]\d+)?)\s*/\s*kwh|(\d+(?:[.,]\d+)?)\s*(?:€|eur)\s*/\s*kwh)$",
    re.I,
)
_EXPLICIT_KWP_RE = re.compile(r"(?:/|\bper\s+|\bpor\s+|\d\s*)?\bkwp\b", re.I)
_EXPLICIT_BARE_KW_RE = re.compile(r"(?:(?:€|eur)\s*/?\s*kw|/\s*kw|\b(?:per|por)\s+kw|\d\s*kw)(?![a-z])", re.I)
_EXPLICIT_TIME_OR_SESSION_UNIT_RE = re.compile(
    r"(?:/|\bper\s+|\bpor\s+)\s*(?:h|hr|hrs|hour|hours|hora|horas|min|mins|minute|minutes|"
    r"minuto|minutos|s|sec|secs|second|seconds|segundo|segundos|session|sesi[oó]n|"
    r"charge|carga|day|d[ií]a|month|mes|year|a[ñn]o|flat|start|connection|conexi[oó]n)\b",
    re.I,
)
_NON_EUR_CURRENCY_RE = re.compile(r"(?:\$|£|\b(?:usd|gbp|chf|cad|aud|jpy|sek|nok|dkk|pln)\b)", re.I)
_UNICODE_MINUS_NUM_RE = re.compile(r"(?:\u2212\s*(?:€|eur)?\s*\d|(?:€|eur)\s*\u2212\s*\d)", re.I)
_LEADING_NEG_NUM_RE = re.compile(r"^\s*(?:(?:€|eur)\s*)?[-−–—]\s*(?:(?:€|eur)\s*)?\d", re.I)
_ATTACHED_NEG_NUM_RE = re.compile(r"(?:^|[\s(;,:]|(?:€|eur)\s*)[-−–—]\d", re.I)
_OSM_COND_ACCESS_KEY_RE = re.compile(r"^(?:access|motorcar|vehicle|motor_vehicle)(?::.*)?[:_]conditional$", re.I)
_OSM_COND_FEE_KEY_RE = re.compile(r"^fee(?::.*)?[:_]conditional$", re.I)
_OSM_COND_CHARGE_KEY_RE = re.compile(r"^charge(?::.*)?[:_]conditional$", re.I)
_VALENCIA_SOLAR_RE = re.compile(r"(?:produccion\s+fv|disponibilidad\s+del\s+sol)", re.I)
_VALENCIA_NIGHT_RE = re.compile(r"(?:carga\s+lenta\s+nocturna|\bnocturn[ao]\b)", re.I)
_VALENCIA_UNAVAILABLE_RE = re.compile(r"\bno\s+disponible\b", re.I)
_OCM_CONDITIONAL_COST_RE = re.compile(r"(?:@|;|\bafter\b|\bfirst\b|\bdespu[eé]s\b|\bprimer[ao]?\b|\+)", re.I)


def _fold(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(ch for ch in text if not unicodedata.combining(ch)).strip().lower()


def _slug_token(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _fold(value)).strip("_") or "unknown"


def _camel_to_snake(key: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key or "")).strip().lower()


def _norm_url(url: Any) -> str:
    return str(url or "").strip().rstrip("/")


def _as_list(value: Any) -> Tuple[List[Any], bool]:
    """Return (list_value, is_malformed). Never raises on non-iterable values."""
    if value is None:
        return [], False
    if isinstance(value, list):
        return value, False
    return [], True


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _has_negative_price_text(text: Any) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    return bool(
        _UNICODE_MINUS_NUM_RE.search(text)
        or _LEADING_NEG_NUM_RE.search(text)
        or _ATTACHED_NEG_NUM_RE.search(text)
    )


def safe_finite_price(value: Any) -> Optional[float]:
    """Return a full-precision finite non-negative float, or None on any invalid/oversized input."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            num = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return (0.0 if num == 0.0 else num) if math.isfinite(num) and num >= 0 else None
    if isinstance(value, str):
        text = value.strip()
        if not text or not _NUMERIC_STR_RE.fullmatch(text):
            return None
        try:
            num = float(text.replace(",", "."))
        except (ValueError, OverflowError):
            return None
        return (0.0 if num == 0.0 else num) if math.isfinite(num) and num >= 0 else None
    return None


def non_kwh_unit_reasons(value: Any, *, field_unit: bool = False) -> List[str]:
    """Fail closed when an explicit unit or price string specifies a non-kWh unit or non-EUR currency."""
    if value is None or value == "":
        return []
    if field_unit:
        if not isinstance(value, str):
            return ["non_kwh_unit"]
        unit = value.strip().lower().lstrip("/")
        if not unit or unit in ALLOWED_ENERGY_UNITS:
            return []
        return sorted({"non_kwh_unit", f"non_kwh_unit:{_slug_token(unit)}"})
    if not isinstance(value, str):
        return ["non_kwh_unit"]
    text = value.strip()
    if not text:
        return []
    reasons: set[str] = set()
    if _EXPLICIT_KWP_RE.search(text):
        reasons.update({"non_kwh_unit", "non_kwh_unit:kwp"})
    elif _EXPLICIT_BARE_KW_RE.search(text):
        reasons.update({"non_kwh_unit", "non_kwh_unit:kw"})
    if _EXPLICIT_TIME_OR_SESSION_UNIT_RE.search(text):
        reasons.add("non_kwh_unit")
    if _NON_EUR_CURRENCY_RE.search(text):
        reasons.add("non_eur_currency")
    return sorted(reasons)


def _active_restriction_dict(restrictions: Any) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    if restrictions is None:
        return None, []
    if isinstance(restrictions, dict):
        active = {str(k): v for k, v in restrictions.items() if v not in (None, "", [], {})}
        if not active:
            return None, []
        return active, sorted({_camel_to_snake(k) for k in active})
    if isinstance(restrictions, (list, tuple)):
        return ({"raw": list(restrictions)}, ["raw"]) if restrictions else (None, [])
    return {"raw": str(restrictions)}, ["raw"]


def _normalize_ocpi_restriction_tokens(value: Any) -> Tuple[List[str], bool]:
    if value is None:
        return [], False
    if isinstance(value, str):
        raw_items: List[Any] = [value]
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        return [], True
    tokens: List[str] = []
    malformed = False
    for item in raw_items:
        if not isinstance(item, str):
            malformed = True
            continue
        for part in re.split(r"[;,]", item):
            tok = re.sub(r"[\s\-]+", "_", part.strip().upper())
            if tok:
                tokens.append(tok)
    return tokens, malformed


def _non_public_ocpi_tokens(value: Any) -> Tuple[List[str], bool]:
    tokens, malformed = _normalize_ocpi_restriction_tokens(value)
    non_public = sorted({tok for tok in tokens if tok not in OCPI_PUBLIC_PARKING_RESTRICTIONS})
    return non_public, malformed


def _empty_ocpi_summary() -> Dict[str, Any]:
    return {
        "energy_prices": [], "unconditional_energy_prices": [], "conditional_energy_prices": [],
        "has_restricted_elements": False, "restriction_keys": [], "restrictions": [],
        "restricted_evse_parking_restrictions": [],
        "non_energy_components": [], "non_eur_currencies": [], "tariff_types": [],
        "has_date_window": False, "has_malformed_components": False,
    }


def extract_ocpi_connector_tariff_info(
    connector: Any,
    *,
    evse_parking_restrictions: Any = None,
) -> Dict[str, Any]:
    """Extract full-precision OCPI tariff prices, element restrictions, and EVSE parking restrictions."""
    if not isinstance(connector, dict):
        return _empty_ocpi_summary()
    all_prices: set[float] = set()
    unconditional_prices: set[float] = set()
    conditional_prices: set[float] = set()
    restriction_keys: set[str] = set()
    restrictions_out: List[Dict[str, Any]] = []
    non_energy_components: List[Dict[str, Any]] = []
    non_eur_currencies: set[str] = set()
    tariff_types: set[str] = set()
    has_restricted = has_date_window = has_malformed = False

    evse_restr_tokens, evse_restr_bad = _non_public_ocpi_tokens(evse_parking_restrictions)
    conn_restr_tokens, conn_restr_bad = _non_public_ocpi_tokens(connector.get("parking_restrictions"))
    restricted_evse_tokens = sorted(set(evse_restr_tokens) | set(conn_restr_tokens))
    evse_restricted = bool(restricted_evse_tokens)
    if evse_restr_bad or conn_restr_bad:
        has_malformed = True

    raw_tariffs, tariffs_bad = _as_list(connector.get("tariffs"))
    if tariffs_bad:
        has_malformed = True

    for entry in raw_tariffs:
        if not isinstance(entry, dict):
            has_malformed = True
            continue
        tariff = entry.get("tariff") if isinstance(entry.get("tariff"), dict) else entry
        if not isinstance(tariff, dict):
            has_malformed = True
            continue
        tariff_conditional = False
        currency = tariff.get("currency")
        if currency not in (None, "") and str(currency).strip().upper() != "EUR":
            non_eur_currencies.add(str(currency).strip().upper())
            tariff_conditional = True
        t_type = str(tariff.get("type") or "").strip().upper()
        if t_type not in OCPI_ALLOWED_TARIFF_TYPES:
            tariff_types.add(t_type)
            tariff_conditional = True
        if tariff.get("start_date_time") or tariff.get("end_date_time"):
            has_date_window = tariff_conditional = True
        t_restr, t_keys = _active_restriction_dict(tariff.get("restrictions"))
        if t_restr is not None:
            has_restricted = tariff_conditional = True
            restriction_keys.update(t_keys)
            if t_restr not in restrictions_out:
                restrictions_out.append(t_restr)
        raw_elements = tariff.get("elements")
        if isinstance(raw_elements, dict):
            elements, elements_bad = [raw_elements], False
        else:
            elements, elements_bad = _as_list(raw_elements)
        if elements_bad:
            has_malformed = True
            continue
        for element in elements:
            if not isinstance(element, dict):
                has_malformed = True
                continue
            elem_conditional = tariff_conditional
            e_restr, e_keys = _active_restriction_dict(element.get("restrictions"))
            if e_restr is not None:
                has_restricted = elem_conditional = True
                restriction_keys.update(e_keys)
                if e_restr not in restrictions_out:
                    restrictions_out.append(e_restr)
            components, comps_bad = _as_list(element.get("price_components"))
            if comps_bad or element.get("price_components") is None:
                has_malformed = True
                continue
            elem_energy: List[float] = []
            elem_extra = False
            for comp in components:
                if not isinstance(comp, dict):
                    has_malformed = True
                    continue
                ctype = str(comp.get("type") or "").strip().upper()
                price = safe_finite_price(comp.get("price"))
                if ctype == "ENERGY":
                    if price is None:
                        has_malformed = True
                    else:
                        elem_energy.append(price)
                elif ctype in OCPI_NON_ENERGY_DIMENSIONS:
                    if price is None:
                        has_malformed = elem_extra = True
                        non_energy_components.append({"type": ctype, "price": None})
                    elif price > 0:
                        elem_extra = True
                        non_energy_components.append({"type": ctype, "price": price})
                else:
                    elem_extra = True
                    non_energy_components.append({"type": ctype or "UNKNOWN", "price": price})
            for price in elem_energy:
                all_prices.add(price)
                if elem_conditional or elem_extra or evse_restricted or has_malformed:
                    conditional_prices.add(price)
                else:
                    unconditional_prices.add(price)

    return {
        "energy_prices": sorted(all_prices),
        "unconditional_energy_prices": sorted(unconditional_prices),
        "conditional_energy_prices": sorted(conditional_prices),
        "has_restricted_elements": has_restricted,
        "restriction_keys": sorted(restriction_keys),
        "restrictions": restrictions_out,
        "restricted_evse_parking_restrictions": restricted_evse_tokens,
        "non_energy_components": non_energy_components,
        "non_eur_currencies": sorted(non_eur_currencies),
        "tariff_types": sorted(tariff_types),
        "has_date_window": has_date_window,
        "has_malformed_components": has_malformed,
    }


def summarize_ocpi_tariff_infos(infos: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Combine connector-level OCPI tariff summaries into one station-level summary."""
    all_p, uncond, cond = set(), set(), set()
    rkeys, evse_restrs, non_eur, ttypes = set(), set(), set(), set()
    restrs: List[Dict[str, Any]] = []
    non_energy: List[Dict[str, Any]] = []
    has_restr = has_date = has_bad = False
    for info in infos:
        if not isinstance(info, dict):
            has_bad = True
            continue
        for field, target in (
            ("energy_prices", all_p),
            ("unconditional_energy_prices", uncond),
            ("conditional_energy_prices", cond),
        ):
            vals, bad = _as_list(info.get(field))
            has_bad = has_bad or bad
            for p in vals:
                fp = safe_finite_price(p)
                if fp is not None:
                    target.add(fp)
        for field, target in (
            ("restriction_keys", rkeys),
            ("restricted_evse_parking_restrictions", evse_restrs),
            ("non_eur_currencies", non_eur),
            ("tariff_types", ttypes),
        ):
            vals, bad = _as_list(info.get(field))
            has_bad = has_bad or bad
            target.update(str(v) for v in vals if v not in (None, ""))
        rlist, bad = _as_list(info.get("restrictions"))
        has_bad = has_bad or bad
        for item in rlist:
            if isinstance(item, dict) and item not in restrs:
                restrs.append(item)
        nlist, bad = _as_list(info.get("non_energy_components"))
        has_bad = has_bad or bad
        for comp in nlist:
            if isinstance(comp, dict) and comp not in non_energy:
                non_energy.append(comp)
        has_restr = has_restr or bool(info.get("has_restricted_elements"))
        has_date = has_date or bool(info.get("has_date_window"))
        has_bad = has_bad or bool(info.get("has_malformed_components"))
    return {
        "energy_prices": sorted(all_p), "unconditional_energy_prices": sorted(uncond),
        "conditional_energy_prices": sorted(cond), "has_restricted_elements": has_restr,
        "restriction_keys": sorted(rkeys), "restrictions": restrs,
        "restricted_evse_parking_restrictions": sorted(evse_restrs),
        "non_energy_components": non_energy, "non_eur_currencies": sorted(non_eur),
        "tariff_types": sorted(ttypes), "has_date_window": has_date, "has_malformed_components": has_bad,
    }


def extract_ocpi_parking_restrictions(location_row: Any) -> List[str]:
    """Extract canonical site-wide non-public OCPI parking/access enums from a location/EVSE payload."""
    if not isinstance(location_row, dict):
        return []
    found: set[str] = set()
    for field in ("parking_restrictions", "access_type", "access_restriction"):
        non_public, _ = _non_public_ocpi_tokens(location_row.get(field))
        found.update(non_public)
    raw_evses, _ = _as_list(location_row.get("evses"))
    evses = [e for e in raw_evses if isinstance(e, dict)]
    if evses:
        per_evse: List[set[str]] = []
        for evse in evses:
            non_public, _ = _non_public_ocpi_tokens(evse.get("parking_restrictions"))
            toks = set(non_public)
            # Any non-public enum other than bay-specific DISABLED/MOTORCYCLES restricts the whole site.
            found.update(toks - OCPI_BAY_LEVEL_PARKING_RESTRICTIONS)
            per_evse.append(toks)
        if all(per_evse):
            for toks in per_evse:
                found.update(toks)
    return sorted(found)


def summarize_valencia_items(items: Any) -> Dict[str, Any]:
    """Compute an order-invariant structured eligibility summary across ALL València group sockets."""
    reasons: set[str] = set()
    conditional = False
    item_list, bad = _as_list(items)
    if bad:
        return {"item_count": 0, "reasons": ["malformed_raw"], "conditional": False}
    for item in item_list:
        if not isinstance(item, dict):
            reasons.add("malformed_raw")
            continue
        precio_iv = item.get("precio__iv")
        if precio_iv is not None and not isinstance(precio_iv, str):
            reasons.add("invalid_price")
        elif isinstance(precio_iv, str) and precio_iv.strip():
            precio_s = precio_iv.strip()
            if _has_negative_price_text(precio_s):
                reasons.add("invalid_price")
            unit_r = non_kwh_unit_reasons(precio_s)
            reasons.update(unit_r)
            if not unit_r and not _CLEAN_OSM_ZERO_RE.fullmatch(precio_s) and not _CLEAN_OSM_KWH_RE.fullmatch(precio_s):
                reasons.add("non_kwh_unit")
        if _VALENCIA_SOLAR_RE.search(_fold(item.get("potenc_ia"))):
            reasons.add("valencia_solar_dependent")
            conditional = True
        obs = _fold(item.get("observacio"))
        if obs:
            if _VALENCIA_UNAVAILABLE_RE.search(obs):
                reasons.add("valencia_unavailable")
            if _VALENCIA_SOLAR_RE.search(obs):
                reasons.add("valencia_solar_dependent")
                conditional = True
            if _VALENCIA_NIGHT_RE.search(obs):
                reasons.add("valencia_conditional_tariff")
                conditional = True
    return {"item_count": len(item_list), "reasons": sorted(reasons), "conditional": conditional}


def _restr(source: str, source_url: str, kind: str, field: str, value: str, code: str) -> Dict[str, str]:
    return {
        "source": str(source or ""), "source_url": str(source_url or "").strip(),
        "kind": str(kind), "field": str(field), "value": str(value), "code": str(code),
    }


def _dedupe_sort_restrictions(entries: Iterable[Dict[str, str]]) -> List[Dict[str, str]]:
    unique: Dict[Tuple[str, str, str, str, str], Dict[str, str]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        code, field = str(entry.get("code") or "").strip(), str(entry.get("field") or "").strip()
        value, kind = str(entry.get("value") or "").strip(), str(entry.get("kind") or "").strip()
        source, raw_url = str(entry.get("source") or "").strip(), str(entry.get("source_url") or "").strip()
        if not code or not field:
            continue
        key = (code, field, value, source, _norm_url(raw_url))
        if key not in unique or raw_url < unique[key]["source_url"]:
            unique[key] = _restr(source, raw_url, kind or "structured_access", field, value, code)
    return [unique[key] for key in sorted(unique)]


def extract_site_access_restrictions(record: Any) -> List[Dict[str, str]]:
    """Extract monotonic structured physical access/vehicle/status restrictions from one record.

    Reads carried `site_access_restrictions` and structured source tags/enums only (OSM
    access/motorcar/vehicle/motor_vehicle + :conditional, OCM UsageType/StatusType, OCPI
    parking_restrictions, Spanish ownership_code/propiedad==2). Never inspects free-text
    notes, descriptions, comments, or parking-floor tags. Never raises on malformed data.
    """
    if not isinstance(record, dict):
        return []
    carried_list, _ = _as_list(record.get("site_access_restrictions"))
    found: List[Dict[str, str]] = [item for item in carried_list if isinstance(item, dict)]
    raw = record.get("raw")
    if not isinstance(raw, dict):
        return _dedupe_sort_restrictions(found)
    source, source_url = str(record.get("source") or ""), str(record.get("source_url") or "").strip()

    # 1. OSM structured access/vehicle tags (supports semicolon-delimited multi-values).
    for fields, kind in ((OSM_ACCESS_FIELDS, "osm_access"), (OSM_VEHICLE_FIELDS, "osm_vehicle")):
        for field in fields:
            val = raw.get(field)
            if isinstance(val, str) and val.strip():
                canon = "access" if field == "access:charging_station" else field
                for part in val.split(";"):
                    tok = part.strip().lower()
                    if tok in OSM_RESTRICTED_ACCESS_VALUES:
                        found.append(_restr(source, source_url, kind, field, tok, f"osm_{canon}:{tok}"))
    for key, val in raw.items():
        if isinstance(key, str) and _OSM_COND_ACCESS_KEY_RE.match(key) and isinstance(val, str) and val.strip():
            found.append(_restr(source, source_url, "osm_access_conditional", key, val.strip(), "osm_access_conditional"))

    # 2. OCM structured UsageType and non-operational StatusType (top-level or nested dict).
    usage_raw = raw.get("UsageType")
    usage_title = (
        str(usage_raw.get("Title") or "").strip() if isinstance(usage_raw, dict)
        else usage_raw.strip() if isinstance(usage_raw, str) else ""
    )
    usage_ids = [uid for uid in (raw.get("UsageTypeID"), usage_raw.get("ID") if isinstance(usage_raw, dict) else None) if _is_strict_int(uid)]
    restricted_uid = next((uid for uid in usage_ids if uid in OCM_RESTRICTED_USAGE_IDS), None)
    usage_low = usage_title.lower()
    if usage_low in OCM_RESTRICTED_USAGE_TITLES or usage_low.startswith(("private", "privately")) or restricted_uid is not None:
        label = usage_title or f"UsageTypeID={restricted_uid}"
        found.append(_restr(source, source_url, "ocm_usage_type", "UsageType", label, f"ocm_usage:{_slug_token(label)}"))

    status_obj = raw.get("StatusType")
    status_title = str(raw.get("StatusTypeTitle") or "").strip() if isinstance(raw.get("StatusTypeTitle"), str) else ""
    status_op = raw.get("StatusTypeIsOperational")
    if isinstance(status_obj, dict):
        if not status_title and isinstance(status_obj.get("Title"), str):
            status_title = status_obj["Title"].strip()
        if status_op is None:
            status_op = status_obj.get("IsOperational")
    status_ids = [sid for sid in (raw.get("StatusTypeID"), status_obj.get("ID") if isinstance(status_obj, dict) else None) if _is_strict_int(sid)]
    restricted_sid = next((sid for sid in status_ids if sid in OCM_NON_OPERATIONAL_STATUS_IDS), None)
    if status_op is False or status_title.lower() in OCM_NON_OPERATIONAL_STATUS_TITLES or restricted_sid is not None:
        label = status_title or f"StatusTypeID={restricted_sid}"
        found.append(_restr(source, source_url, "ocm_status_type", "StatusType", label, f"ocm_status:{_slug_token(label)}"))

    # 3. OCPI non-public parking_restrictions / access enums.
    for token in extract_ocpi_parking_restrictions(raw):
        found.append(_restr(source, source_url, "ocpi_parking_restriction", "parking_restrictions", token, f"ocpi_parking:{token.lower()}"))

    # 4. Spanish structured ownership_code / propiedad == "2" (private point).
    ownership_val = raw.get("propiedad") if raw.get("propiedad") is not None else raw.get("ownership_code")
    if isinstance(ownership_val, (str, int)) and not isinstance(ownership_val, bool) and str(ownership_val).strip() == "2":
        field = "propiedad" if "propiedad" in raw else "ownership_code"
        found.append(_restr(source, source_url, "ownership_code", field, "2", "ownership:private"))

    return _dedupe_sort_restrictions(found)


def merge_site_access_restrictions(items: Iterable[Any]) -> List[Dict[str, str]]:
    """Monotonically union structured site-level access restrictions across merged sources."""
    collected: List[Dict[str, str]] = []
    if not isinstance(items, (list, tuple, set)):
        try:
            items = list(items)
        except TypeError:
            return []
    for item in items:
        collected.extend(extract_site_access_restrictions(item))
    return _dedupe_sort_restrictions(collected)


def raw_belongs_to_claim(record: Dict[str, Any], claim_source: str, claim_url: str) -> bool:
    """True when `record['raw']` belongs to the source/URL that published the tariff claim."""
    rec_source, rec_url = str(record.get("source") or "").strip(), _norm_url(record.get("source_url"))
    norm_claim_url = _norm_url(claim_url)
    if not claim_source:
        return True
    cs_low, rs_low = claim_source.lower(), rec_source.lower()
    paired = (
        ("endolla" in cs_low and "endolla" in rs_low)
        or ("red movem" in cs_low and "openstreetmap" in rs_low)
        or ("acciona" in cs_low and "moraleja" in rs_low)
    )
    if norm_claim_url and rec_url and norm_claim_url != rec_url:
        return paired
    return bool(claim_source == rec_source or (norm_claim_url and rec_url and norm_claim_url == rec_url) or paired)


def _evaluate_ocpi_summary(summary: Dict[str, Any], price_val: Optional[float]) -> Tuple[List[str], bool]:
    reasons: set[str] = set()
    conditional = False
    if summary.get("has_restricted_elements"):
        reasons.add("ocpi_tariff_restrictions")
        conditional = True
        rkeys, bad = _as_list(summary.get("restriction_keys"))
        if bad:
            reasons.add("malformed_ocpi_summary")
        reasons.update(f"ocpi_restriction:{_camel_to_snake(str(k))}" for k in rkeys if k not in (None, ""))
    if summary.get("has_date_window"):
        reasons.add("ocpi_tariff_date_window")
        conditional = True
    ttypes, bad = _as_list(summary.get("tariff_types"))
    if bad:
        reasons.add("malformed_ocpi_summary")
    for t_type in ttypes:
        reasons.add(f"ocpi_tariff_type:{str(t_type).strip().upper()}")
        conditional = True
    non_energy, bad = _as_list(summary.get("non_energy_components"))
    if bad:
        reasons.add("malformed_ocpi_summary")
    for comp in non_energy:
        if isinstance(comp, dict):
            ctype = str(comp.get("type") or "UNKNOWN").strip().upper()
            reasons.update({"ocpi_non_energy_component", f"ocpi_non_energy_component:{ctype}"})
            conditional = True
        else:
            reasons.add("malformed_ocpi_summary")
    non_eur, bad = _as_list(summary.get("non_eur_currencies"))
    if bad:
        reasons.add("malformed_ocpi_summary")
    if non_eur:
        reasons.add("non_eur_currency")
    if summary.get("has_malformed_components"):
        reasons.add("invalid_price")
    cond_raw, bad_c = _as_list(summary.get("conditional_energy_prices"))
    uncond_raw, bad_u = _as_list(summary.get("unconditional_energy_prices"))
    evse_restrs, bad_e = _as_list(summary.get("restricted_evse_parking_restrictions"))
    if bad_c or bad_u or bad_e:
        reasons.add("malformed_ocpi_summary")
    cond_prices = [p for p in (safe_finite_price(x) for x in cond_raw) if p is not None]
    uncond_prices = [p for p in (safe_finite_price(x) for x in uncond_raw) if p is not None]
    price_not_unconditional = price_val is None or price_val not in uncond_prices
    if cond_prices and (not uncond_prices or price_not_unconditional):
        if evse_restrs:
            reasons.add("ocpi_evse_parking_restriction")
            for tok in evse_restrs:
                if isinstance(tok, str) and tok.strip():
                    reasons.add(f"ocpi_parking:{tok.strip().lower()}")
        if not evse_restrs or summary.get("has_restricted_elements"):
            reasons.add("ocpi_tariff_restrictions")
        conditional = True
    return sorted(reasons), conditional


def _evaluate_valencia_structured(record: Dict[str, Any], raw: Dict[str, Any]) -> Tuple[List[str], bool]:
    reasons: set[str] = set()
    conditional = False
    if str(record.get("status") or "").strip().upper() == "VERIFY":
        reasons.update({"valencia_status_verify", "valencia_unavailable"})
    vsummary = raw.get("valencia_tariff_summary")
    if vsummary is not None:
        if not isinstance(vsummary, dict):
            reasons.add("malformed_raw")
        else:
            vreasons, bad = _as_list(vsummary.get("reasons"))
            if bad:
                reasons.add("malformed_raw")
            reasons.update(str(r) for r in vreasons if isinstance(r, str) and r)
            conditional = conditional or bool(vsummary.get("conditional"))
    if raw.get("items") is not None:
        item_summary = summarize_valencia_items(raw.get("items"))
        reasons.update(item_summary["reasons"])
        conditional = conditional or bool(item_summary["conditional"])
    return sorted(reasons), conditional


def _evaluate_osm_structured(raw: Dict[str, Any], price_val: Optional[float]) -> Tuple[List[str], bool]:
    reasons: set[str] = set()
    conditional = False
    fee_raw = raw.get("fee")
    fee_val = ""
    if fee_raw is not None:
        if not isinstance(fee_raw, str):
            reasons.add("osm_fee_conditional")
            conditional = True
        else:
            fee_val = fee_raw.strip().lower()
            if fee_val == "yes" and price_val == 0.0:
                reasons.add("osm_fee_contradiction")
            elif fee_val not in {"", "no", "0", "free", "yes"}:
                reasons.add("osm_fee_conditional")
                conditional = True
    for key, val in raw.items():
        if not isinstance(key, str) or val in (None, ""):
            continue
        if _OSM_COND_FEE_KEY_RE.match(key):
            reasons.add("osm_fee_conditional")
            conditional = True
        if _OSM_COND_CHARGE_KEY_RE.match(key):
            reasons.add("osm_charge_conditional")
            conditional = True
        if _OSM_COND_ACCESS_KEY_RE.match(key):
            reasons.add("osm_access_conditional")
            conditional = True

    charge_raw = raw.get("charge")
    has_charge_tag = charge_raw not in (None, "")
    if has_charge_tag:
        if not isinstance(charge_raw, str):
            reasons.add("invalid_price")
        else:
            charge_s = charge_raw.strip()
            if _has_negative_price_text(charge_s):
                reasons.add("invalid_price")
            unit_reasons = non_kwh_unit_reasons(charge_s)
            reasons.update(unit_reasons)
            zero_match = _CLEAN_OSM_ZERO_RE.fullmatch(charge_s)
            kwh_match = _CLEAN_OSM_KWH_RE.fullmatch(charge_s)
            if zero_match:
                if fee_val == "yes":
                    reasons.add("osm_fee_contradiction")
                if price_val is not None and price_val != 0.0:
                    reasons.add("osm_price_mismatch")
            elif kwh_match:
                parsed_charge = safe_finite_price(kwh_match.group(1) or kwh_match.group(2))
                if parsed_charge is None:
                    reasons.add("invalid_price")
                else:
                    if fee_val in {"no", "0", "free"} and parsed_charge > 0:
                        reasons.add("osm_fee_charge_contradiction")
                    elif fee_val == "yes" and parsed_charge == 0.0:
                        reasons.add("osm_fee_contradiction")
                    if price_val is not None and parsed_charge != price_val:
                        reasons.add("osm_price_mismatch")
            else:
                if fee_val in {"no", "0", "free"}:
                    reasons.add("osm_fee_charge_contradiction")
                if not unit_reasons or any(sym in charge_s for sym in (";", "@", "+", "-", "–")):
                    reasons.add("osm_charge_conditional")
                    conditional = True
    elif price_val is not None:
        # Without a structured `charge` tag, only an explicit free `fee` tag can support €0.00.
        if price_val > 0 or fee_val not in {"no", "0", "free"}:
            reasons.add("osm_unstructured_price")

    return sorted(reasons), conditional


def _evaluate_ocm_usage_cost(raw: Dict[str, Any], price_val: Optional[float]) -> Tuple[List[str], bool]:
    reasons: set[str] = set()
    conditional = False
    if "UsageCost" not in raw:
        return [], False
    usage_cost = raw.get("UsageCost")
    if usage_cost is None or (isinstance(usage_cost, str) and not usage_cost.strip()):
        if price_val is not None:
            reasons.add("ocm_unstructured_price")
        return sorted(reasons), False
    if not isinstance(usage_cost, str):
        return ["invalid_price"], False
    usage_s = usage_cost.strip()
    if _has_negative_price_text(usage_s):
        reasons.add("invalid_price")
    unit_reasons = non_kwh_unit_reasons(usage_s)
    reasons.update(unit_reasons)
    if _OCM_CONDITIONAL_COST_RE.search(usage_s):
        reasons.add("ocm_conditional_tariff")
        conditional = True
    if _CLEAN_OSM_ZERO_RE.fullmatch(usage_s):
        if price_val is not None and price_val != 0.0:
            reasons.add("ocm_price_mismatch")
    else:
        kwh_match = _CLEAN_OSM_KWH_RE.fullmatch(usage_s)
        if kwh_match:
            parsed = safe_finite_price(kwh_match.group(1) or kwh_match.group(2))
            if parsed is None:
                reasons.add("invalid_price")
            elif price_val is not None and parsed != price_val:
                reasons.add("ocm_price_mismatch")
        elif price_val is not None and not reasons:
            reasons.add("ocm_conditional_tariff")
            conditional = True
    return sorted(reasons), conditional


def _evaluate_pricing_and_details(pricing: Any, tariff_details: Any) -> Tuple[List[str], bool]:
    reasons: set[str] = set()
    conditional = False
    if pricing is not None:
        pricing_list, bad = _as_list(pricing)
        if bad:
            reasons.add("malformed_pricing")
        for entry in pricing_list:
            if not isinstance(entry, dict):
                reasons.add("malformed_pricing")
                continue
            if entry.get("price") is not None and safe_finite_price(entry["price"]) is None:
                reasons.add("invalid_price")
            reasons.update(non_kwh_unit_reasons(entry.get("unit"), field_unit=True))
            cur = entry.get("currency")
            if cur not in (None, "") and str(cur).strip().upper() != "EUR":
                reasons.add("non_eur_currency")
            if any(entry.get(k) for k in ("valid_from", "valid_until", "start_time", "end_time", "days", "day_of_week")) or entry.get("hours_unpublished") is True:
                reasons.add("pricing_time_window")
                conditional = True
    if tariff_details is not None:
        if not isinstance(tariff_details, dict):
            reasons.add("malformed_tariff_details")
        else:
            if tariff_details.get("conditions"):
                reasons.add("tariff_conditions")
                conditional = True
            for extra_key in ("hour_eur", "minimum_eur"):
                if tariff_details.get(extra_key) is not None:
                    val = safe_finite_price(tariff_details[extra_key])
                    if val is None or val > 0:
                        reasons.add("non_kwh_component")
                        conditional = True
            components, bad = _as_list(tariff_details.get("components"))
            if bad:
                reasons.add("malformed_tariff_details")
            for comp in components:
                if not isinstance(comp, dict):
                    reasons.add("malformed_tariff_details")
                    continue
                ctype = str(comp.get("type") or "").strip().upper()
                cprice = safe_finite_price(comp.get("price"))
                if ctype == "ENERGY":
                    if comp.get("price") is not None and cprice is None:
                        reasons.add("invalid_price")
                    reasons.update(non_kwh_unit_reasons(comp.get("unit"), field_unit=True))
                elif ctype in {"TIME", "MINIMUM", "FLAT", "PARKING_TIME"}:
                    if cprice is None or cprice > 0:
                        reasons.add("non_kwh_component")
                        conditional = True
                elif ctype:
                    reasons.add("non_kwh_unit")
    return sorted(reasons), conditional


def _malformed_raw_structure_reasons(raw: Dict[str, Any]) -> List[str]:
    reasons: List[str] = []
    for key in ("UsageTypeID", "StatusTypeID"):
        val = raw.get(key)
        if val is not None and not _is_strict_int(val):
            reasons.append("malformed_raw")
    if raw.get("evses") is not None and not isinstance(raw.get("evses"), list):
        reasons.append("malformed_raw")
    return sorted(set(reasons))


def evaluate_claim_eligibility(record: Any, claim: Optional[Dict[str, Any]] = None, *, is_winning: bool = True) -> Dict[str, Any]:
    """Evaluate one tariff claim's structured eligibility (independent of site access restrictions)."""
    if not isinstance(record, dict):
        return {"source_eligible": False, "reasons": ["malformed_record"], "unit": None, "currency": None, "conditional": False}

    reasons: set[str] = set()
    conditional = False
    if claim is not None and not isinstance(claim, dict):
        reasons.add("malformed_charge_claim")
        claim_dict: Dict[str, Any] = {}
    else:
        claim_dict = claim or {}

    raw_price = claim_dict.get("price_min") if "price_min" in claim_dict else record.get("price_min")
    if is_winning and "price_min" in record and record.get("price_min") is None:
        raw_price = None
    price_val = safe_finite_price(raw_price)
    if raw_price is None:
        reasons.add("no_published_tariff")
    elif price_val is None:
        reasons.add("invalid_price")

    if claim_dict.get("type") == "access_limited_free" or (is_winning and record.get("price_claim_type") == "access_limited_free"):
        reasons.add("access_limited_free")
    if is_winning and record.get("source_reported_unavailable"):
        reasons.add("source_reported_unavailable")

    claim_source = str(claim_dict.get("source") or record.get("source") or "").strip()
    claim_url = _norm_url(claim_dict.get("url") or record.get("source_url"))
    cs_low = claim_source.lower()

    reasons.update(non_kwh_unit_reasons(claim_dict.get("unit"), field_unit=True))
    if is_winning:
        reasons.update(non_kwh_unit_reasons(record.get("price_native_unit"), field_unit=True))
    for cur_val in (claim_dict.get("currency"), record.get("price_currency") if is_winning else None):
        if cur_val not in (None, "") and str(cur_val).strip().upper() != "EUR":
            reasons.add("non_eur_currency")

    pricing = claim_dict.get("pricing") if "pricing" in claim_dict else (record.get("pricing") if is_winning else None)
    tariff_details = claim_dict.get("tariff_details") if "tariff_details" in claim_dict else (record.get("tariff_details") if is_winning else None)
    pd_reasons, pd_cond = _evaluate_pricing_and_details(pricing, tariff_details)
    reasons.update(pd_reasons)
    conditional = conditional or pd_cond

    raw = record.get("raw")
    if raw is not None and not isinstance(raw, dict):
        reasons.add("malformed_raw")
        raw_dict: Dict[str, Any] = {}
    else:
        raw_dict = raw or {}

    if raw_belongs_to_claim(record, claim_source, claim_url):
        reasons.update(_malformed_raw_structure_reasons(raw_dict))

        items_list, _ = _as_list(raw_dict.get("items"))
        is_valencia = (
            ("valencia" in _fold(claim_source) and "opendata" in _fold(claim_source))
            or "valencia_tariff_summary" in raw_dict
            or any(isinstance(it, dict) and ("precio__iv" in it or "potenc_ia" in it or "observacio" in it) for it in items_list)
        )
        if is_valencia:
            v_r, v_c = _evaluate_valencia_structured(record, raw_dict)
            reasons.update(v_r)
            conditional = conditional or v_c

        ocpi_summary = raw_dict.get("ocpi_tariff_summary")
        if ocpi_summary is not None and not isinstance(ocpi_summary, dict):
            reasons.add("malformed_ocpi_summary")
        elif isinstance(ocpi_summary, dict):
            o_r, o_c = _evaluate_ocpi_summary(ocpi_summary, price_val)
            reasons.update(o_r)
            conditional = conditional or o_c
        elif "mapareve" in cs_low or "ocpi" in cs_low or "tariffs" in raw_dict:
            infos: List[Dict[str, Any]] = []
            if "tariffs" in raw_dict:
                infos.append(extract_ocpi_connector_tariff_info({"tariffs": raw_dict.get("tariffs")}))
            conns_list, conns_bad = _as_list(record.get("connectors"))
            if conns_bad:
                reasons.add("malformed_connectors")
            for conn in conns_list:
                if not isinstance(conn, dict):
                    continue
                if claim_url and _norm_url(conn.get("source_url")) and _norm_url(conn.get("source_url")) != claim_url:
                    continue
                conn_raw = conn.get("raw") if isinstance(conn.get("raw"), dict) else {}
                conn_pr = conn.get("parking_restrictions") or conn_raw.get("parking_restrictions")
                if "tariffs" in conn:
                    infos.append(extract_ocpi_connector_tariff_info(conn, evse_parking_restrictions=conn_pr))
                elif isinstance(conn_raw.get("ocpi_tariff_summary"), dict):
                    infos.append(conn_raw["ocpi_tariff_summary"])
                elif "tariffs" in conn_raw:
                    infos.append(extract_ocpi_connector_tariff_info(conn_raw, evse_parking_restrictions=conn_pr))
            if infos:
                o_r, o_c = _evaluate_ocpi_summary(summarize_ocpi_tariff_infos(infos), price_val)
                reasons.update(o_r)
                conditional = conditional or o_c

        if "openstreetmap" in cs_low:
            osm_r, osm_c = _evaluate_osm_structured(raw_dict, price_val)
            reasons.update(osm_r)
            conditional = conditional or osm_c

        if "endolla" in cs_low and ("conditional" in cs_low or raw_dict.get("tariff_scope")):
            reasons.add("conditional_tariff_source")
            conditional = True

        if "canarias te recarga" in cs_low:
            tb = raw_dict.get("tariff_basis")
            if tb is not None and not isinstance(tb, str):
                reasons.add("malformed_raw")
            elif isinstance(tb, str) and tb in {"popup_conditional_gratis", "popup_hourly_price"}:
                reasons.add("canarias_conditional_tariff")
                conditional = True

        if "openchargemap" in cs_low:
            ocm_r, ocm_c = _evaluate_ocm_usage_cost(raw_dict, price_val)
            reasons.update(ocm_r)
            conditional = conditional or ocm_c

    sorted_reasons = sorted(reasons)
    source_eligible = price_val is not None and not sorted_reasons
    unit = "kWh" if (price_val is not None and not any(r.startswith("non_kwh") for r in sorted_reasons)) else None
    currency = "EUR" if (price_val is not None and "non_eur_currency" not in sorted_reasons) else None
    return {"source_eligible": source_eligible, "reasons": sorted_reasons, "unit": unit, "currency": currency, "conditional": conditional}


def _valid_preserved_eligibility(value: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(value, dict) or not isinstance(value.get("source_eligible"), bool):
        return None
    reasons_list, bad = _as_list(value.get("reasons"))
    if bad:
        return None
    return {
        "source_eligible": value["source_eligible"],
        "reasons": sorted({str(r) for r in reasons_list if isinstance(r, str) and r}),
        "unit": value.get("unit") if isinstance(value.get("unit"), str) else None,
        "currency": value.get("currency") if isinstance(value.get("currency"), str) else None,
        "conditional": bool(value.get("conditional")),
    }


def _claim_matches_winning(entry: Dict[str, Any], winning_source: Optional[str], winning_url: str, winning_price: Optional[float]) -> bool:
    if winning_price is None:
        return False
    entry_price = safe_finite_price(entry.get("price_min"))
    if entry_price is None or entry_price != winning_price:
        return False
    c_claim = entry.get("charge_claim") if isinstance(entry.get("charge_claim"), dict) else {}
    entry_url = _norm_url(entry.get("source_url") or c_claim.get("url"))
    entry_source = str(entry.get("source") or c_claim.get("source") or "").strip()
    if winning_url and entry_url:
        if winning_url != entry_url:
            return False
        return not (winning_source and entry_source and winning_source != entry_source)
    return bool(winning_source and entry_source and winning_source == entry_source)


def resolve_station_tariff(record: Any) -> Dict[str, Any]:
    """Compute winning-quote provenance and structured public reference eligibility via one unified evaluator.

    Strictly anchored to the exact winning `charge_claim` (source, URL, full-precision price,
    and owning raw/source fields). Never resurrects conflict-discarded tariffs from
    `connectors[].raw.energy_prices` or losing prices, evaluates serialized legacy records
    identically to fresh ingestion, and fails closed on ambiguous/conflicting equal-price claims.
    """
    if not isinstance(record, dict):
        return {
            "source": None, "source_url": None, "price_min": None, "currency": None, "unit": None,
            "reference_eligible": False, "exclusion_reasons": ["malformed_record"],
            "site_access_restricted": False, "site_access_restrictions": [], "eligibility_by_source": {},
        }

    malformed_reasons: set[str] = set()
    if record.get("site_access_restrictions") is not None and not isinstance(record["site_access_restrictions"], list):
        malformed_reasons.add("malformed_site_access_restrictions")
    site_restrictions = extract_site_access_restrictions(record)
    site_restricted = bool(site_restrictions)
    site_codes = ["site_access_restricted", *sorted({e["code"] for e in site_restrictions})] if site_restricted else []

    claim_raw = record.get("charge_claim")
    if claim_raw is not None and not isinstance(claim_raw, dict):
        malformed_reasons.add("malformed_charge_claim")
        claim: Dict[str, Any] = {}
    else:
        claim = claim_raw or {}
    if record.get("raw") is not None and not isinstance(record["raw"], dict):
        malformed_reasons.add("malformed_raw")

    winning_source = str(claim.get("source") or record.get("source") or "").strip() or None
    winning_url_raw = str(claim.get("url") or record.get("source_url") or "").strip()
    winning_url = _norm_url(winning_url_raw)
    raw_winning_price = (
        None if ("price_min" in record and record.get("price_min") is None)
        else claim.get("price_min") if "price_min" in claim else record.get("price_min")
    )
    winning_price = safe_finite_price(raw_winning_price)

    claims_list, claims_bad = _as_list(record.get("charge_price_claims"))
    if claims_bad:
        malformed_reasons.add("malformed_charge_price_claims")

    eligibility_by_source: Dict[str, Dict[str, Any]] = {}
    matched_winning_eligs: List[Dict[str, Any]] = []
    conflicting_equal_price_reasons: set[str] = set()

    for entry in claims_list:
        if not isinstance(entry, dict):
            malformed_reasons.add("malformed_charge_price_claims")
            continue
        c_claim = entry.get("charge_claim") if isinstance(entry.get("charge_claim"), dict) else {}
        c_source = str(entry.get("source") or c_claim.get("source") or "").strip()
        c_url_raw = str(entry.get("source_url") or c_claim.get("url") or "").strip()
        c_url = _norm_url(c_url_raw)
        c_price = safe_finite_price(entry.get("price_min"))
        is_win = _claim_matches_winning(entry, winning_source, winning_url, winning_price)

        preserved = _valid_preserved_eligibility(entry.get("eligibility"))
        if preserved is not None:
            c_elig = preserved
        elif raw_belongs_to_claim(record, c_source, c_url):
            # Serialized legacy claim without precomputed eligibility: evaluate against owning record.
            c_elig = evaluate_claim_eligibility(record, c_claim or entry, is_winning=is_win)
        else:
            c_elig = evaluate_claim_eligibility(entry, c_claim or entry, is_winning=False)

        if is_win:
            matched_winning_eligs.append(c_elig)
        elif winning_price is not None and c_price is not None and c_price == winning_price and not c_elig["source_eligible"]:
            conflicting_equal_price_reasons.add("conflicting_equal_price_claim")
            conflicting_equal_price_reasons.update(c_elig["reasons"])

        if c_source:
            combined = sorted(set(c_elig["reasons"]) | set(site_codes))
            view = {
                "source_url": c_url_raw or None, "price_min": c_price,
                "source_eligible": bool(c_elig["source_eligible"]),
                "reference_eligible": bool(c_elig["source_eligible"]) and not site_restricted and not combined,
                "reasons": combined, "winning": is_win,
            }
            existing = eligibility_by_source.get(c_source)
            if existing is None or (
                (is_win, not view["source_eligible"], c_price if c_price is not None else -1.0, c_url_raw)
                > (existing["winning"], not existing["source_eligible"], existing["price_min"] if existing["price_min"] is not None else -1.0, existing["source_url"] or "")
            ):
                eligibility_by_source[c_source] = view

    # Unified winning-quote evaluation: combine matched preserved claims, direct owning-record evaluation,
    # record-level winning constraints, and any conflicting equal-price claims monotonically.
    win_reasons: set[str] = set(malformed_reasons) | conflicting_equal_price_reasons
    for elig in matched_winning_eligs:
        win_reasons.update(elig["reasons"])

    raw_owned = raw_belongs_to_claim(record, winning_source or "", winning_url)
    if not matched_winning_eligs or raw_owned:
        direct = evaluate_claim_eligibility(record, claim if claim else None, is_winning=True)
        win_reasons.update(direct["reasons"])
    else:
        if record.get("price_claim_type") == "access_limited_free" or claim.get("type") == "access_limited_free":
            win_reasons.add("access_limited_free")
        if record.get("source_reported_unavailable"):
            win_reasons.add("source_reported_unavailable")
        pd_reasons, _ = _evaluate_pricing_and_details(record.get("pricing"), record.get("tariff_details"))
        win_reasons.update(pd_reasons)
        win_reasons.update(non_kwh_unit_reasons(record.get("price_native_unit"), field_unit=True))
        if record.get("price_currency") not in (None, "") and str(record.get("price_currency")).strip().upper() != "EUR":
            win_reasons.add("non_eur_currency")
        if raw_winning_price is None:
            win_reasons.add("no_published_tariff")
        elif winning_price is None:
            win_reasons.add("invalid_price")

    win_source_eligible = winning_price is not None and not win_reasons
    win_unit = None if (winning_price is None or any(r.startswith("non_kwh") for r in win_reasons)) else "kWh"
    win_currency = None if (winning_price is None or "non_eur_currency" in win_reasons) else "EUR"

    all_reasons = sorted(win_reasons | set(site_codes))
    reference_eligible = winning_price is not None and not site_restricted and not all_reasons
    if winning_source:
        eligibility_by_source[winning_source] = {
            "source_url": winning_url_raw or None, "price_min": winning_price,
            "source_eligible": win_source_eligible, "reference_eligible": reference_eligible,
            "reasons": all_reasons, "winning": True,
        }
    for restr in site_restrictions:
        r_source = restr.get("source") or ""
        if r_source and r_source not in eligibility_by_source:
            eligibility_by_source[r_source] = {
                "source_url": restr.get("source_url") or None, "price_min": None,
                "source_eligible": False, "reference_eligible": False,
                "reasons": sorted({"no_published_tariff", *site_codes}), "winning": False,
            }

    return {
        "source": winning_source, "source_url": winning_url_raw or None, "price_min": winning_price,
        "currency": win_currency, "unit": win_unit, "reference_eligible": reference_eligible,
        "exclusion_reasons": all_reasons, "site_access_restricted": site_restricted,
        "site_access_restrictions": site_restrictions,
        "eligibility_by_source": {k: eligibility_by_source[k] for k in sorted(eligibility_by_source)},
    }


def apply_station_tariff_eligibility(record: Dict[str, Any], items: Optional[Iterable[Any]] = None) -> Dict[str, Any]:
    """Attach monotonic `site_access_restrictions` (when present) and `resolved_tariff` to `record`."""
    if not isinstance(record, dict):
        return resolve_station_tariff(record)
    if items is None:
        extra: List[Any] = []
    elif isinstance(items, (list, tuple, set)):
        extra = list(items)
    else:
        try:
            extra = list(items)
        except TypeError:
            extra = []
    restrictions = merge_site_access_restrictions([record, *extra])
    if restrictions:
        record["site_access_restrictions"] = restrictions
    else:
        record.pop("site_access_restrictions", None)
    resolved = resolve_station_tariff(record)
    record["resolved_tariff"] = resolved
    return resolved
