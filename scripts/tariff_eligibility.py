"""Two-layer Spain charger site-access and tariff-provenance eligibility.

The station's ``price_min`` and ``access`` fields remain the existing discovery
and ranking projections. Public reference-price eligibility is evaluated from
two explicit, orthogonal layers:

1. ``site_restrictions`` (station-level physical access & availability):
   Extracted per contributing source BEFORE price selection and unioned
   monotonically across every merged source (``dedupe``,
   ``merge_cross_source_duplicates``, ``merge_source_details``,
   ``overlay_payload``). A physical access or operational restriction from ANY
   contributing source — even one with no price or a losing price — disqualifies
   every rate on that station from ``reference_prices`` and marks it excluded in
   ``eligibility_by_source``.

2. ``resolved_tariff`` (winning-quote tariff provenance):
   Binds only the selected price quote to its provider, URL, fetch timestamp,
   per-connector AC/DC current attribution, and per-rate tariff terms. Never
   resurrects discarded lower tariffs from connector arrays and never infers
   AC/DC current from another source's hardware.
"""
from __future__ import annotations

import copy
import json
import math
import re
import urllib.parse
from collections import Counter
from typing import Any, Iterable, Iterator, Literal, NotRequired, TypedDict


class EnergyRate(TypedDict):
    eur_per_kwh: float | None
    current: Literal["ac", "dc"] | None
    eligibility: Literal["eligible", "conditional", "invalid", "capped"]
    restrictions: dict[str, Any]
    evse_id: NotRequired[str | None]
    connector_id: NotRequired[str | None]
    tariff_id: NotRequired[str | None]


class ResolvedTariff(TypedDict):
    source: str
    source_url: str | None
    fetched_at: str | None
    price_min: float
    rates: list[EnergyRate]


# Accept a complete EUR/kWh quote, not the first decimal near a unit. OSM/OCM
# prose beyond a clean quote cannot become an unconditional public rate.
_AMOUNT = r"[0-9]+(?:[.,][0-9]+)?"
_QUOTE = re.compile(
    rf"(?:€|EUR)\s*({_AMOUNT})\s*(?:/\s*)?kW\s*h\b|"
    rf"({_AMOUNT})\s*(?:€|EUR)\s*(?:/\s*)?kW\s*h\b|"
    rf"({_AMOUNT})\s*/\s*kW\s*h\b",
    re.I,
)

# Physical site-access restrictions (Layer 1 — station-wide across all sources).
_RESTRICTED_ACCESS_VALUES = frozenset({
    "private", "restricted", "customer", "customers", "member", "members",
    "membership", "destination", "no", "permit", "employee", "employees",
    "staff", "resident", "residents", "delivery", "authorized", "authorised",
    "permit_holders", "guest", "guests", "tenant", "tenants", "client",
    "clients", "visitor", "visitors", "agricultural", "forestry", "military",
    "emergency", "official", "discouraged", "use_sidepath",
})
_OSM_ACCESS_KEYS = (
    "access", "access:charging_station", "motorcar", "motor_vehicle", "vehicle",
)
_OSM_CONDITIONAL_ACCESS_KEYS = frozenset(f"{key}:conditional" for key in _OSM_ACCESS_KEYS)
_AUTH_EXCLUSIVE_VALUES = frozenset({"only", "required", "mandatory"})
_OCM_ACCESS_LIMIT_RE = re.compile(
    r"private|restricted|permit|staff|visitor|customer|notice|required|membership|members", re.I,
)
_OCM_NON_OPERATIONAL_STATUS_IDS = frozenset({30, 100, 150, 200, 210})
_OCM_NON_OPERATIONAL_STATUS_RE = re.compile(
    r"\b(?:not\s+operational|non[-_ ]?operational|temporarily\s+unavailable|unavailable|"
    r"out\s+of\s+service|out\s+of\s+order|planned|removed|decommissioned)\b",
    re.I,
)
_SITE_ACCESS_NOTE_RE = re.compile(
    r"\b(?:private|privad[oa]s?|privat(?:s|da|des)?|residents?|residentes?|"
    r"staff|employees?|emplead[oa]s?|empleat(?:s|des)?|"
    r"trabajador(?:as?|es)?|treballador(?:s|es)?|"
    r"guests?|hu[eé]sped(?:es)?|hostes?|customers?|clients?|clientes?|"
    r"members?(?:ship)?|subscribers?|subscription|socios?|socis?|abonad[oa]s?|suscripci[oó]n|"
    r"permit\s+holders?|con\s+permiso|amb\s+perm[ií]s|permiso\s+(?:previo|requerido)|"
    r"acceso\s+restringido|acc[eéè]s\s+restringit|restricted\s+access|"
    r"uso\s+restringido|[uú]s\s+restringit|uso\s+exclusivo|[uú]s\s+exclusiu|"
    r"exclusiv[oa]\s+para|exclusiu\s+per\s+a|uso\s+interno|[uú]s\s+intern|"
    r"(?:personal|veh[ií]culos?)\s+autorizad[oa]s?|(?:personal|vehicles?)\s+autoritzat(?:s|des)?|"
    r"authorized\s+(?:only|personnel|vehicles?))\b",
    re.I,
)
_MUNICIPAL_SITE_LIMIT_RE = re.compile(
    r"\b(?:solar|sol|fv|pv|fotovoltaic[oa]|no\s+disponible|fuera\s+de\s+servicio|"
    r"averiad[oa]s?|no\s+operativ[oa]|inoperativ[oa]|unavailable|non[-_ ]?operational|"
    r"out\s+of\s+service|nocturn[ao]s?|overnight|night|"
    r"residentes?|residents?|privad[oa]s?|private|emplead[oa]s?|employees?|staff|"
    r"trabajador(?:as?|es)?|hu[eé]sped(?:es)?|guests?|clientes?|customers?|"
    r"socios?|members?(?:ship)?|acceso\s+restringido|uso\s+exclusivo)\b",
    re.I,
)
_OPERATIONAL_MUNICIPAL_STATUSES = frozenset({"OPEN", "AVAILABLE", "OPERATIONAL"})
_NON_OPERATIONAL_STATUSES = frozenset({
    "NON_OPERATIONAL", "OUT_OF_SERVICE", "OUTOFSERVICE", "OUT_OF_ORDER", "OUTOFORDER",
    "INOPERATIVE", "REMOVED", "PLANNED", "CLOSED", "DECOMMISSIONED",
})
_RESTRICTED_OCPI_PARKING = frozenset({"CUSTOMERS", "DISABLED", "MOTORCYCLES"})

# Legacy OSM evidence format:
#   "OSM fee=...; charge=...; access=yes;private; operator=...; capacity=...; sockets=..."
# Preserve semicolon-separated OSM multi-value tags up to the next field delimiter.
_OSM_EVIDENCE_FIELD_LOOKAHEAD = (
    r"(?=;\s*(?:operator|capacity|sockets|fee|charge|"
    r"access(?::charging_station)?|motorcar|motor_vehicle|vehicle|"
    r"authentication:[a-z0-9_:-]+)\s*=|;\s*official\b|$)"
)
_OSM_EVIDENCE_ACCESS_RE = re.compile(
    rf"\b(access(?::charging_station)?|motorcar|motor_vehicle|vehicle)\s*=\s*(.*?){_OSM_EVIDENCE_FIELD_LOOKAHEAD}",
    re.I,
)
_OSM_EVIDENCE_AUTH_RE = re.compile(
    rf"\b(authentication:[a-z0-9_:-]+)\s*=\s*(.*?){_OSM_EVIDENCE_FIELD_LOOKAHEAD}",
    re.I,
)
_OSM_EVIDENCE_CHARGE_RE = re.compile(
    rf"\bcharge\s*=\s*(.*?){_OSM_EVIDENCE_FIELD_LOOKAHEAD}",
    re.I,
)

# Tariff-level conditions & invalid currency/unit guards (Layer 2 — per quote).
# Match OSM/tariff '@' conditions while avoiding false positives on email addresses.
_TARIFF_CONDITION_RE = re.compile(
    r"(?<!\w)@|@(?!\w[a-zA-Z0-9-]*(?:\.[a-zA-Z0-9-]+)+)|"
    r"\d{1,2}:\d{2}|"
    r"\+\s*[0-9]+(?:[.,][0-9]+)?\s*(?:€|EUR)\b|"
    r"\b(?:members?(?:ship)?|subscribers?|subscription|customers?|clients?|guests?|"
    r"private|conditional|night|off[- ]peak|only|socios?|socis?|clientes?|abonad[oa]s?|"
    r"suscripci[oó]n|nocturn[ao]s?|overnight|s[oó]lo|m[ií]nim[oa]|hasta|desde|"
    r"privad[oa]s?|privat(?:s|da|des)?|residentes?|residents?|staff|"
    r"emplead[oa]s?|empleat(?:s|des)?|trabajador(?:as?|es)?|treballador(?:s|es)?|"
    r"employees?|hu[eé]sped(?:es)?|hostes?|permit\s+holders?|con\s+permiso|amb\s+perm[ií]s|"
    r"acceso\s+restringido|acc[eéè]s\s+restringit|uso\s+exclusivo|[uú]s\s+exclusiu|"
    r"(?:personal|veh[ií]culos?)\s+autorizad[oa]s?|(?:personal|vehicles?)\s+autoritzat(?:s|des)?|"
    r"lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bados?|domingos?|"
    r"fin(?:es)?\s+de\s+semana|festivos?|laborables?|"
    r"dilluns|dimarts|dimecres|dijous|divendres|dissabtes?|diumenges?|caps?\s+de\s+setmana|festius?|"
    r"mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?|"
    r"weekends?|weekdays?|holidays?|"
    r"tarifa\s+valle|inicio\s+de\s+sesi[oó]n|start[- ]fee|"
    r"(?:per|por)[ -]+(?:min(?:ut[eo])?s?|h(?:ora|our)?s?|sesi[oó]n|session|charge|connection))\b|"
    r"/\s*(?:min(?:ut[eo])?s?|h(?:ora|our)?s?|hr|sesi[oó]n|session|sess[ií][oó]|carga|charge|conexi[oó]n|connection)\b",
    re.I,
)
_NON_ENERGY_UNIT_RE = re.compile(r"/\s*(?!kW\s*h\b)(?:[kMG]?W[ph]?|[kMG]?VA)\b", re.I)
_INVALID_PRICE_RE = re.compile(
    r"[<>≤≥−$£¥]|(?:^|\s|€)-\s*\d|\b(?:USD|MXN|GBP|CAD|CHF|AUD)\b", re.I,
)

_RESTRICTION_KEYS = (
    "conditions", "conditional", "conditional_free", "has_non_energy_cost",
    "minimum_eur", "hour_eur", "hours_unpublished", "valid_from", "valid_until",
    "start_time", "end_time", "start_date", "end_date", "days", "day_of_week",
    "membership", "customer_only", "start_date_time", "end_date_time",
    "min_price", "max_price", "min_kwh", "max_kwh", "min_current", "max_current",
    "min_power", "max_power", "min_duration", "max_duration", "reservation",
)
_PUBLIC_OCPI_TARIFF_TYPES = frozenset({"", "REGULAR", "AD_HOC_PAYMENT"})
_NON_ENERGY_CHARGE_TYPES = frozenset({"TIME", "PARKING_TIME", "FLAT", "MINIMUM"})


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return n if math.isfinite(n) else None


def _norm_url(url: Any) -> str:
    return str(url or "").strip().rstrip("/")


def _alt_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return str(value.get("text") or "")
    if isinstance(value, list):
        return " ".join(_alt_text(item) for item in value)
    return str(value or "")


def _eur_energy(*parts: Any) -> bool:
    for part in parts:
        if not isinstance(part, dict):
            continue
        currency = str(part.get("currency", "EUR") or "").strip().upper()
        unit = str(part.get("unit", "kWh") or "").strip().lower()
        if currency != "EUR" or unit != "kwh":
            return False
    return True


def _restrictions(part: Any) -> dict[str, Any]:
    if not isinstance(part, dict):
        return {}
    result: dict[str, Any] = {}
    raw_restrictions = part.get("restrictions")
    if isinstance(raw_restrictions, dict):
        for k, v in raw_restrictions.items():
            if v not in (None, "", [], {}):
                result[k] = copy.deepcopy(v)
    elif raw_restrictions:
        result["restrictions"] = copy.deepcopy(raw_restrictions)
    for key in _RESTRICTION_KEYS:
        val = part.get(key)
        if val not in (None, "", [], {}, False):
            result[key] = copy.deepcopy(val)
    if part.get("usable_as_simple_energy_price") is False:
        result["usable_as_simple_energy_price"] = False
    return result


def _detail_tariff_restrictions(tariff: Any) -> dict[str, Any]:
    """Extract real tariff conditions/non-energy charges from a Canarias detail page.

    An unpriced page (``components == []`` and ``energy_eur_per_kwh is None``,
    such as 'call phone for tariff info') sets ``usable_as_simple_energy_price``
    to False only because it publishes no price — it does not report a session
    minimum or hourly surcharge.
    """
    if not isinstance(tariff, dict) or not tariff:
        return {}
    terms = _restrictions(tariff)
    components = tariff.get("components")
    if isinstance(components, list):
        fees = [
            str(c.get("type")).upper()
            for c in components
            if isinstance(c, dict) and (
                str(c.get("type") or "").upper() == "FREE_PERIOD"
                or (str(c.get("type") or "").upper() in _NON_ENERGY_CHARGE_TYPES
                    and _number(c.get("price", c.get("amount"))) != 0)
            )
        ]
        if fees:
            terms["additional_charges"] = sorted(set(fees))
    if (terms == {"usable_as_simple_energy_price": False}
            and isinstance(components, list) and not components
            and tariff.get("energy_eur_per_kwh") is None
            and not tariff.get("unconditional_free")
            and not _TARIFF_CONDITION_RE.search(str(tariff.get("text") or ""))):
        return {}
    return terms


def _merge_restriction_value(left: Any, right: Any) -> Any:
    if left == right:
        return copy.deepcopy(left)
    if isinstance(left, dict) and isinstance(right, dict):
        out = {k: copy.deepcopy(v) for k, v in left.items()}
        for k, v in right.items():
            out[k] = _merge_restriction_value(out[k], v) if k in out else copy.deepcopy(v)
        return dict(sorted(out.items()))
    items: list[Any] = []
    for side in (left, right):
        for elem in (side if isinstance(side, list) else [side]):
            if elem not in items:
                items.append(copy.deepcopy(elem))
    try:
        return sorted(items, key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
    except TypeError:
        return items


def _merge_dicts(*dicts: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for mapping in dicts:
        if not isinstance(mapping, dict):
            continue
        for key, value in mapping.items():
            if value is None or value in ("", [], {}) or (value is False and key not in ("usable_as_simple_energy_price", "ocpi_publish")):
                continue
            if key in merged:
                merged[key] = _merge_restriction_value(merged[key], value)
            else:
                merged[key] = copy.deepcopy(value)
    return dict(sorted(merged.items()))


def _url_matches_hosts(url: Any, domains: tuple[str, ...]) -> bool:
    if not url:
        return False
    try:
        host = (urllib.parse.urlsplit(str(url)).hostname or "").lower()
    except ValueError:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in domains)


def _is_osm_name_or_url(name: Any, url: Any = "", evidence: Any = "") -> bool:
    name_cf = str(name or "").casefold()
    ev = str(evidence or "")
    return ("openstreetmap" in name_cf or name_cf == "osm"
            or _url_matches_hosts(url, ("openstreetmap.org",))
            or ev.startswith("OSM "))


def _is_ocm_name_or_url(name: Any, url: Any = "", evidence: Any = "") -> bool:
    name_cf = str(name or "").casefold()
    ev = str(evidence or "")
    return ("openchargemap" in name_cf
            or _url_matches_hosts(url, ("openchargemap.io", "openchargemap.org"))
            or ev.startswith("OCM "))


def _is_valencia_source(name: Any) -> bool:
    folded = str(name or "").casefold()
    return "valència opendata" in folded or "valencia opendata" in folded


def _split_semicolon_tokens(value: Any) -> list[str]:
    return [part.strip().lower() for part in str(value or "").split(";") if part.strip()]


def canarias_detail_restrictions(
    detail: Any,
    source_details: Any = None,
    *,
    stale: bool = False,
) -> dict[str, Any]:
    """Extract site-level restrictions from a Canarias detail page consistently.

    Used identically by both direct ``merge_source_details`` and
    ``canarias_enrichment.overlay_payload`` (and legacy record inspection) so
    both merge paths evaluate ``detail.access``, ``detail.description``, and
    ``detail.tariff`` with the exact same rules.
    """
    terms: dict[str, Any] = {}
    detail_dict = detail if isinstance(detail, dict) else {}
    sd_dict = source_details if isinstance(source_details, dict) else {}

    access_parts = [
        str(detail_dict.get("access") or ""),
        str(detail_dict.get("description") or ""),
        str(sd_dict.get("access") or ""),
        str(sd_dict.get("description") or ""),
    ]
    restriction_blob = " ".join(part for part in access_parts if part.strip())
    if restriction_blob and _SITE_ACCESS_NOTE_RE.search(restriction_blob):
        terms["detail_access"] = True

    if not stale:
        tariff_terms = _detail_tariff_restrictions(detail_dict.get("tariff"))
        if tariff_terms:
            terms["station_conditions"] = tariff_terms
    return terms


def extract_site_restrictions(row: dict[str, Any]) -> dict[str, Any]:
    """Extract station-level physical access and operational restrictions (Layer 1).

    Covers both fresh single-source records (before price selection or merge)
    and legacy already-merged rows that predate persisted ``site_restrictions``.
    """
    if not isinstance(row, dict):
        return {}
    terms: dict[str, Any] = {}

    # 1. Explicit station-level access / availability projections.
    for key in ("access", "access_claim"):
        access = row.get(key)
        if not isinstance(access, dict):
            continue
        level = str(access.get("level") or "").strip().lower()
        if level in _RESTRICTED_ACCESS_VALUES or access.get("private_or_restricted"):
            terms = _merge_dicts(terms, {"access_level": level or "restricted"})
    if row.get("price_claim_type") == "access_limited_free":
        terms = _merge_dicts(terms, {"access_level": "restricted"})
    if row.get("source_reported_unavailable"):
        terms = _merge_dicts(terms, {"unavailable": True})
    status_up = str(row.get("status") or "").strip().upper()
    if status_up in _NON_OPERATIONAL_STATUSES:
        terms = _merge_dicts(terms, {"status": row.get("status")})

    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    row_source = str(row.get("source") or "")
    row_url = str(row.get("source_url") or "")
    sources = [s for s in (row.get("sources") or []) if isinstance(s, dict)]

    # 2. OpenStreetMap tags (raw) and legacy OSM evidence strings (all sources).
    tags = {**raw.get("tags"), **raw} if isinstance(raw.get("tags"), dict) else raw
    is_osm_raw = _is_osm_name_or_url(row_source, row_url) or any(
        k in tags for k in ("osm_type", "osm_id", "amenity", "access:charging_station",
                            "motorcar", "motor_vehicle", "vehicle")
    ) or isinstance(raw.get("tags"), dict)
    if is_osm_raw:
        for key in _OSM_ACCESS_KEYS:
            val = tags.get(key)
            if val is not None and any(tok in _RESTRICTED_ACCESS_VALUES for tok in _split_semicolon_tokens(val)):
                terms = _merge_dicts(terms, {key: str(val).strip()})
        for key in _OSM_CONDITIONAL_ACCESS_KEYS:
            val = tags.get(key)
            if str(val or "").strip():
                terms = _merge_dicts(terms, {key: str(val).strip()})
        for key, val in tags.items():
            if str(key).startswith("authentication:") and any(
                tok in _AUTH_EXCLUSIVE_VALUES for tok in _split_semicolon_tokens(val)
            ):
                terms = _merge_dicts(terms, {str(key): str(val).strip()})
        osm_notes = " ".join(
            str(v) for k, v in tags.items()
            if str(k).split(":")[0] in ("description", "note") and v
        )
        if osm_notes and _SITE_ACCESS_NOTE_RE.search(osm_notes):
            terms = _merge_dicts(terms, {"restricted_note": True})

    for src in sources:
        ev = str(src.get("evidence") or "")
        if not ev or not _is_osm_name_or_url(src.get("name"), src.get("url"), ev):
            continue
        for match in _OSM_EVIDENCE_ACCESS_RE.finditer(ev):
            key = match.group(1).lower()
            val = match.group(2).strip()
            if any(tok in _RESTRICTED_ACCESS_VALUES for tok in _split_semicolon_tokens(val)):
                terms = _merge_dicts(terms, {key: val})
        for match in _OSM_EVIDENCE_AUTH_RE.finditer(ev):
            key = match.group(1).lower()
            val = match.group(2).strip()
            if any(tok in _AUTH_EXCLUSIVE_VALUES for tok in _split_semicolon_tokens(val)):
                terms = _merge_dicts(terms, {key: val})

    # 3. OpenChargeMap UsageType, access-key booleans, and non-operational status (raw + ALL sources).
    raw_usage_type = raw.get("UsageType")
    if isinstance(raw_usage_type, dict):
        ocm_usage = str(raw_usage_type.get("Title") or "").strip()
        if raw_usage_type.get("IsAccessKeyRequired") is True:
            terms = _merge_dicts(terms, {"ocm_access_key_required": True})
        if raw_usage_type.get("IsMembershipRequired") is True:
            terms = _merge_dicts(terms, {"ocm_membership_required": True})
    else:
        ocm_usage = str(raw_usage_type or "").strip()
    if ocm_usage and _OCM_ACCESS_LIMIT_RE.search(ocm_usage):
        terms = _merge_dicts(terms, {"ocm_usage_type": ocm_usage})
    if raw.get("UsageTypeIsAccessKeyRequired") is True:
        terms = _merge_dicts(terms, {"ocm_access_key_required": True})
    if raw.get("UsageTypeIsMembershipRequired") is True:
        terms = _merge_dicts(terms, {"ocm_membership_required": True})
    raw_status_type = raw.get("StatusType")
    if raw.get("StatusTypeIsOperational") is False or (
        isinstance(raw_status_type, dict) and raw_status_type.get("IsOperational") is False
    ):
        terms = _merge_dicts(terms, {"ocm_non_operational": True})
    raw_status_id = raw.get("StatusTypeID")
    if isinstance(raw_status_id, int) and not isinstance(raw_status_id, bool) and raw_status_id in _OCM_NON_OPERATIONAL_STATUS_IDS:
        terms = _merge_dicts(terms, {"ocm_status_id": raw_status_id})
    raw_status_title = str(raw.get("StatusTypeTitle") or (
        raw_status_type.get("Title") if isinstance(raw_status_type, dict) else ""
    ) or "").strip()
    if raw_status_title and _OCM_NON_OPERATIONAL_STATUS_RE.search(raw_status_title):
        terms = _merge_dicts(terms, {"ocm_status": raw_status_title})
    for src in sources:
        ev = str(src.get("evidence") or "")
        if not ev or not _is_ocm_name_or_url(src.get("name"), src.get("url"), ev):
            continue
        usage_match = re.search(r"\bUsage:\s*(.+)$", ev, re.I)
        if usage_match:
            usage_val = usage_match.group(1).strip()
            if _OCM_ACCESS_LIMIT_RE.search(usage_val):
                terms = _merge_dicts(terms, {"ocm_usage_type": usage_val})
        elif _OCM_ACCESS_LIMIT_RE.search(ev):
            terms = _merge_dicts(terms, {"ocm_usage_type": ev[:120]})
        status_match = re.search(r"\bStatus:\s*([^;]+)", ev, re.I)
        if status_match:
            status_val = status_match.group(1).strip()
            if _OCM_NON_OPERATIONAL_STATUS_RE.search(status_val):
                terms = _merge_dicts(terms, {"ocm_status": status_val})

    # 4. València OpenData municipal operational / solar / overnight / resident restrictions.
    has_valencia = _is_valencia_source(row_source) or any(
        _is_valencia_source(src.get("name")) for src in sources
    )
    if has_valencia:
        if _is_valencia_source(row_source) and status_up not in _OPERATIONAL_MUNICIPAL_STATUSES:
            terms = _merge_dicts(terms, {"municipal_status": row.get("status") or "unknown"})
        if _is_valencia_source(row_source) and isinstance(raw.get("items"), list):
            for socket in raw["items"]:
                if not isinstance(socket, dict):
                    continue
                sock_blob = " ".join(
                    str(socket.get(k) or "") for k in ("observacio", "potenc_ia", "tipo_carga", "status")
                )
                if _MUNICIPAL_SITE_LIMIT_RE.search(sock_blob):
                    terms = _merge_dicts(terms, {"municipal_restriction": True})
        for src in sources:
            if _is_valencia_source(src.get("name")):
                ev = str(src.get("evidence") or "")
                if _MUNICIPAL_SITE_LIMIT_RE.search(ev):
                    terms = _merge_dicts(terms, {"municipal_restriction": True})

    # 5. Canarias detail pages (raw.detail, canarias_detail_evidence, source_details, source_details_evidence).
    overlay = row.get("canarias_detail_evidence") if isinstance(row.get("canarias_detail_evidence"), dict) else {}
    sde = row.get("source_details_evidence") if isinstance(row.get("source_details_evidence"), dict) else {}
    detail_fetch = raw.get("detail_fetch") or overlay.get("fetch") or {}
    detail_stale = bool(
        (detail_fetch.get("cache") or {}).get("stale")
        if isinstance(detail_fetch, dict) else False
    ) or bool(sde.get("stale"))
    detail = raw.get("detail") or overlay.get("detail")
    terms = _merge_dicts(
        terms,
        canarias_detail_restrictions(detail, row.get("source_details"), stale=detail_stale),
    )
    popup_text = str(raw.get("popup_text") or "")
    if popup_text and _SITE_ACCESS_NOTE_RE.search(popup_text):
        terms = _merge_dicts(terms, {"detail_access": True})
    if not detail_stale and isinstance(sde.get("tariff_restrictions"), dict) and sde["tariff_restrictions"]:
        terms = _merge_dicts(terms, {"station_conditions": sde["tariff_restrictions"]})

    # 6. MapaREVE / OCPI location-level & EVSE-level publish, status, and parking_restrictions.
    if raw.get("publish") is False:
        terms = _merge_dicts(terms, {"ocpi_publish": False})
    loc_status = str(raw.get("location_status") or "").strip().upper()
    if loc_status in _NON_OPERATIONAL_STATUSES:
        terms = _merge_dicts(terms, {"status": raw.get("location_status")})
    evse_status_counts = raw.get("evse_status_counts")
    if isinstance(evse_status_counts, dict) and evse_status_counts:
        active_statuses = [
            str(st).strip().upper()
            for st, cnt in evse_status_counts.items()
            if isinstance(cnt, (int, float)) and not isinstance(cnt, bool) and cnt > 0
        ]
        if active_statuses and all(st in _NON_OPERATIONAL_STATUSES for st in active_statuses):
            terms = _merge_dicts(terms, {"evse_status": sorted(set(active_statuses))})
    parking_restrictions = raw.get("parking_restrictions")
    if isinstance(parking_restrictions, list):
        blocked = sorted({
            str(tok).strip().upper()
            for tok in parking_restrictions
            if str(tok).strip().upper() in _RESTRICTED_OCPI_PARKING
        })
        if blocked:
            terms = _merge_dicts(terms, {"parking_restrictions": blocked})

    return terms


def site_restrictions(row: dict[str, Any]) -> dict[str, Any]:
    """Return the full station-level physical access/availability restrictions."""
    if not isinstance(row, dict):
        return {}
    stored = row.get("site_restrictions") if isinstance(row.get("site_restrictions"), dict) else {}
    return _merge_dicts(stored, extract_site_restrictions(row))


def merge_site_restrictions(items: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Monotonically union station-level physical restrictions across merged rows."""
    merged: dict[str, Any] = {}
    for item in items:
        if isinstance(item, dict):
            merged = _merge_dicts(merged, site_restrictions(item))
    return merged


def _rate(
    value: float | None,
    restrictions: dict[str, Any],
    *,
    valid: bool,
    current: Literal["ac", "dc"] | None = None,
    **identity: Any,
) -> EnergyRate:
    valid = valid and value is not None and 0 <= value <= 5
    return {
        "eur_per_kwh": value if valid else None,
        "current": current,
        "eligibility": "invalid" if not valid else "conditional" if restrictions else "eligible",
        "restrictions": restrictions,
        **identity,
    }


def _current(label: Any) -> Literal["ac", "dc"] | None:
    if label in {"CCS1", "CCS2", "CHAdeMO", "GB/T DC", "CCS (unspecified)"}:
        return "dc"
    if label in {"Type 1", "Type 2", "Schuko", "GB/T AC"}:
        return "ac"
    return None


def ocpi_energy_components(
    connector: Any,
    label: Any,
    evse_id: Any,
    *,
    evse_status: Any = None,
    evse_parking_restrictions: Any = None,
) -> Iterator[tuple[float, EnergyRate]]:
    """Pair each OCPI 2.2.1 ENERGY discovery amount with its own tariff terms.

    A FLAT/TIME/PARKING_TIME/MINIMUM/FREE_PERIOD component may occupy another
    element of the same tariff; element-level TariffRestrictions apply only to
    their own element. EVSE-level operational status and parking restrictions
    apply to every connector on that EVSE.
    """
    if not isinstance(connector, dict):
        return
    evse_common: dict[str, Any] = {}
    evse_status_up = str(evse_status or "").strip().upper()
    if evse_status_up in _NON_OPERATIONAL_STATUSES:
        evse_common["evse_status"] = evse_status_up
    if isinstance(evse_parking_restrictions, list):
        blocked_pr = sorted({
            str(tok).strip().upper()
            for tok in evse_parking_restrictions
            if str(tok).strip().upper() in _RESTRICTED_OCPI_PARKING
        })
        if blocked_pr:
            evse_common["parking_restrictions"] = blocked_pr
    power_type = str(connector.get("power_type") or "").upper().split("_")[0]
    current: Literal["ac", "dc"] | None = (
        power_type.lower() if power_type in {"AC", "DC"} else _current(label)  # type: ignore[assignment]
    )
    for wrapper in connector.get("tariffs") or []:
        if not isinstance(wrapper, dict) or not isinstance(wrapper.get("tariff"), dict):
            continue
        tariff = wrapper["tariff"]
        elements = tariff.get("elements") or []
        if isinstance(elements, dict):
            elements = [elements]
        parts = [
            (element, pc)
            for element in elements if isinstance(element, dict)
            for pc in element.get("price_components") or [] if isinstance(pc, dict)
        ]
        common = {**evse_common, **_restrictions(connector), **_restrictions(wrapper), **_restrictions(tariff)}
        raw_type = tariff.get("type")
        norm_type = "" if raw_type is None else str(raw_type).strip().upper()
        if norm_type not in _PUBLIC_OCPI_TARIFF_TYPES:
            common["tariff_type"] = raw_type
        fees = [
            str(pc.get("type")).upper()
            for _, pc in parts
            if (
                str(pc.get("type") or "").strip().upper() == "FREE_PERIOD"
                or (str(pc.get("type") or "").strip().upper() in _NON_ENERGY_CHARGE_TYPES
                    and _number(pc.get("price")) != 0)
            )
        ]
        if fees:
            common["additional_charges"] = fees
        human = f'{wrapper.get("human", "")} {_alt_text(tariff.get("tariff_alt_text"))}'
        if _TARIFF_CONDITION_RE.search(human):
            common["conditional_text"] = True
        for element, pc in parts:
            if str(pc.get("type") or "").strip().upper() != "ENERGY":
                continue
            value = _number(pc.get("price"))
            if value is None:
                continue
            valid = bool(tariff.get("currency") or wrapper.get("currency")) and _eur_energy(
                connector, wrapper, tariff, element, pc,
            )
            terms = {**common, **_restrictions(element), **_restrictions(pc)}
            yield value, _rate(
                value,
                terms,
                valid=valid,
                current=current,
                evse_id=evse_id,
                connector_id=connector.get("id"),
                tariff_id=tariff.get("id"),
            )


def _text_terms(raw: dict[str, Any], source: str, value: float, evidence: str) -> tuple[bool, dict[str, Any]]:
    """Validate OSM/OCM quote units, currency, and quote-level conditions."""
    tags = {**raw.get("tags"), **raw} if isinstance(raw.get("tags"), dict) else raw
    terms: dict[str, Any] = {
        k: v for k, v in tags.items()
        if str(k).endswith(":conditional") and v
    }
    if "openchargemap" not in source.casefold():
        text = tags.get("charge")
        if not text and not tags:
            match = _OSM_EVIDENCE_CHARGE_RE.search(evidence)
            if match:
                text = match.group(1)
        notes = " ".join(
            str(v) for k, v in tags.items()
            if str(k).split(":")[0] in ("description", "note") or k == "payment:app"
        )
        if notes and _TARIFF_CONDITION_RE.search(notes):
            terms["conditional_note"] = True
        text = text or tags.get("fee:conditional") or notes
    else:
        text = tags.get("UsageCost")
        if not text:
            match = re.search(r"OCM UsageCost:\s*(.*?);\s*Status:", evidence, re.I)
            text = match.group(1) if match else ""
        usage = str(tags.get("UsageType") or "")
        if usage and _OCM_ACCESS_LIMIT_RE.search(usage):
            terms["conditional_access"] = True
        elif not usage and _OCM_ACCESS_LIMIT_RE.search(evidence):
            terms["conditional_access"] = True
    text_str = str(text or "").strip()
    if not value:
        if _TARIFF_CONDITION_RE.search(text_str):
            terms["conditional_text"] = True
        return True, terms
    quote = _QUOTE.search(text_str)
    if (not quote or _INVALID_PRICE_RE.search(text_str)
            or _number(next(g for g in quote.groups() if g)) != value):
        return False, terms
    if not _QUOTE.fullmatch(text_str):
        # Fail closed on any unrecognized qualifier around the quote.
        terms["qualified_quote"] = text_str
    return True, terms


def _municipal_terms(row: dict[str, Any], raw: dict[str, Any], value: float, evidence: str) -> tuple[bool, dict[str, Any]]:
    """Validate València OpenData socket price units and municipal notes."""
    terms: dict[str, Any] = {}
    if str(row.get("status") or "").strip().upper() not in _OPERATIONAL_MUNICIPAL_STATUSES:
        terms["status"] = row.get("status") or "unknown"
    if row.get("source_reported_unavailable"):
        terms["unavailable"] = True
    prices: list[float | None] = []
    valid = True
    notes = [evidence]
    for item in raw.get("items") or []:
        if not isinstance(item, dict):
            valid = False
            continue
        notes.extend(str(item.get(k) or "") for k in ("observacio", "potenc_ia", "tipo_carga", "status"))
        text = str(item.get("precio__iv") or "").strip()
        if not text:
            continue
        quote = _QUOTE.fullmatch(text)
        if not quote or not ("€" in text or "EUR" in text.upper()):
            valid = False
        else:
            prices.append(_number(next(g for g in quote.groups() if g)))
    if any(_INVALID_PRICE_RE.search(note) or _NON_ENERGY_UNIT_RE.search(note) for note in notes):
        valid = False
    if any(_TARIFF_CONDITION_RE.search(note) or _MUNICIPAL_SITE_LIMIT_RE.search(note) for note in notes):
        terms["conditional_note"] = True
    return valid and value in prices, terms


def _scalar_rate(
    row: dict[str, Any],
    source: str,
    url: str | None,
    value: float,
    evidence: str,
) -> EnergyRate:
    claim = row.get("charge_claim") or {}
    details = row.get("tariff_details") or {}
    valid = _eur_energy(row, claim, details) and str(row.get("price_currency", "EUR")).strip().upper() == "EUR"
    terms = {**_restrictions(row), **_restrictions(claim), **_restrictions(details)}
    # Two nodes or POIs from the same feed can share a station. Only the
    # primary URL owns raw; a different winner must use its own source evidence.
    raw: dict[str, Any] = {}
    if source == row.get("source") and _norm_url(url) == _norm_url(row.get("source_url")):
        raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    valid = valid and _eur_energy(raw)
    if "mapareve" in source.casefold():
        # OCPI feeds require parsed ocpi_energy_components provenance; a flattened
        # legacy scalar cannot prove Tariff.type, currency, fees, restrictions, or publish.
        valid = False
        terms["missing_ocpi_provenance"] = True
    elif "raw" not in row and "access_claim" not in row:
        # Stripped UI projections (compact/summary) drop site_restrictions and raw
        # provenance and must fail closed instead of promoting price_min.
        valid = False
        terms["missing_provenance"] = True
    elif _is_osm_name_or_url(source) or _is_ocm_name_or_url(source):
        quoted, conditions = _text_terms(raw, source, value, evidence)
        valid = valid and quoted
        terms.update(conditions)
    elif _is_valencia_source(source) and value:
        quoted, conditions = _municipal_terms(row, raw, value, evidence)
        valid = valid and quoted
        terms.update(conditions)
    summary = str(claim.get("summary") or row.get("free_condition") or "")
    if value and (_INVALID_PRICE_RE.search(summary) or _NON_ENERGY_UNIT_RE.search(summary)):
        valid = False
    if _TARIFF_CONDITION_RE.search(summary) or "conditional" in source.casefold():
        terms["conditional_summary"] = True
    for part in details.get("components") or []:
        if not isinstance(part, dict):
            valid = False
        else:
            ctype = str(part.get("type") or "").strip().upper()
            if ctype == "ENERGY":
                valid = valid and _eur_energy(part)
                terms.update(_restrictions(part))
            elif ctype == "FREE_PERIOD" or (ctype in _NON_ENERGY_CHARGE_TYPES and _number(part.get("price", part.get("amount"))) != 0):
                terms["additional_charges"] = True
    for window in row.get("pricing") or []:
        if isinstance(window, dict) and _number(window.get("price")) == value:
            valid = valid and _eur_energy(window)
            terms.update(_restrictions(window))
            if _TARIFF_CONDITION_RE.search(str(window.get("human") or "")):
                terms["conditional_text"] = True
    # Never infer the tariff's current from another source's hardware.
    currents = {_current(label) for label in row.get("connector_labels") or []}
    hardware = (row.get("hardware_claim") or {}).get("source") or row.get("source")
    current = currents.pop() if len(currents) == 1 and hardware == source else None
    rate = _rate(value, terms, valid=valid, current=current)
    if rate["eligibility"] == "eligible" and "electromaps" in source.casefold():
        rate["eligibility"] = "capped"
    return rate


def _stored_rate_valid(rate: Any, selected: float) -> bool:
    if not isinstance(rate, dict) or not isinstance(rate.get("restrictions"), dict):
        return False
    amount = rate.get("eur_per_kwh")
    status = rate.get("eligibility")
    if status == "invalid":
        return amount is None
    return (
        status in ("eligible", "conditional", "capped")
        and isinstance(amount, (int, float))
        and not isinstance(amount, bool)
        and math.isfinite(amount)
        and max(0.0, selected) <= amount <= 5.0
        and not (status == "eligible" and rate["restrictions"])
    )


def _identity_matches(stored: Any, source: str, url: str | None, value: float) -> bool:
    if not isinstance(stored, dict):
        return False
    return (
        stored.get("source") == source
        and _norm_url(stored.get("source_url")) == _norm_url(url)
        and _number(stored.get("price_min")) == value
    )


def invalid_resolved_tariff(
    source: str,
    url: str | None,
    price_min: float,
    *,
    fetched_at: str | None = None,
    reason: str = "invalid_provenance",
) -> ResolvedTariff:
    """Explicit fail-closed provenance tombstone when a stored tariff is corrupt or rejected."""
    return {
        "source": source,
        "source_url": url,
        "fetched_at": fetched_at,
        "price_min": price_min,
        "rates": [{
            "eur_per_kwh": None,
            "current": None,
            "eligibility": "invalid",
            "restrictions": {reason: True},
        }],
    }


def apply_site_restrictions_to_tariff(
    tariff: dict[str, Any] | None,
    site: dict[str, Any],
) -> dict[str, Any] | None:
    """Overlay station-level physical restrictions onto a resolved_tariff dict."""
    if not isinstance(tariff, dict) or not site:
        return tariff
    rates = tariff.get("rates")
    if not isinstance(rates, list):
        return tariff
    updated_rates = [
        {
            **rate,
            "eligibility": "conditional" if rate.get("eligibility") == "eligible" else rate.get("eligibility"),
            "restrictions": _merge_dicts(rate.get("restrictions") or {}, site),
        }
        if isinstance(rate, dict) else rate
        for rate in rates
    ]
    return {**tariff, "rates": updated_rates}


def resolved_tariff(row: dict[str, Any], *, rates: list[EnergyRate] | None = None) -> ResolvedTariff | None:
    """Resolve the winning quote (Layer 2) and overlay station restrictions (Layer 1).

    Raw connector arrays and losing alternatives are never resurrected as prices.
    Station-level ``site_restrictions`` apply on top of whichever quote won.
    """
    value = _number(row.get("price_min"))
    if value is None:
        return None
    claim = row.get("charge_claim") or {}
    source = claim.get("source") or row.get("source")
    if not claim.get("source") and ((row.get("claim_conflict") or {}).get("charge_prices")
                                    or row.get("charge_price_claims")):
        return None
    if not source or _number(claim.get("price_min", value)) != value:
        return None
    url = claim.get("url") or (row.get("source_url") if row.get("source") == source else None)
    identity: dict[str, Any] = {"source": source, "source_url": url, "price_min": value}

    owner = row
    if "resolved_tariff" not in row:
        owner = next(
            (
                c for c in row.get("charge_price_claims") or []
                if isinstance(c, dict) and "resolved_tariff" in c
                and _identity_matches(c, source, url, value)
            ),
            row,
        )
    if "resolved_tariff" in owner and rates is None:
        stored = owner["resolved_tariff"]
        if not _identity_matches(stored, source, url, value):
            return None
        stored_rates = stored.get("rates")
        if not isinstance(stored_rates, list) or not stored_rates or not all(
            _stored_rate_valid(r, value) for r in stored_rates
        ):
            return None
        resolved_rates: list[EnergyRate] = [
            {**r, "restrictions": copy.deepcopy(r["restrictions"])} for r in stored_rates
        ]
        fetched_at = stored.get("fetched_at")
    else:
        sources = [s for s in (row.get("sources") or []) if isinstance(s, dict)]
        evidence = next(
            (s for s in sources if s.get("name") == source and _norm_url(s.get("url")) == _norm_url(url)),
            {},
        )
        fetched_at = (
            claim.get("fetched_at")
            or claim.get("checked_at")
            or (evidence.get("detail_fetched_at") if row.get("tariff_details") else None)
            or evidence.get("source_fetched_at")
        )
        if (not fetched_at and len(sources) <= 1 and not row.get("merged_ids")
                and source == row.get("source") and _norm_url(url) == _norm_url(row.get("source_url"))
                and (not sources or evidence)):
            fetched_at = row.get("source_fetched_at")
        if rates is None:
            resolved_rates = [_scalar_rate(row, source, url, value, str(evidence.get("evidence") or ""))]
        else:
            resolved_rates = [
                {**r, "restrictions": copy.deepcopy(r["restrictions"])} for r in rates
            ]

    site = site_restrictions(row)
    if site:
        resolved_rates = [
            {
                **rate,
                "eligibility": "conditional" if rate["eligibility"] == "eligible" else rate["eligibility"],
                "restrictions": _merge_dicts(rate["restrictions"], site),
            }
            for rate in resolved_rates
        ]
    return {**identity, "fetched_at": fetched_at, "rates": resolved_rates}


def reference_prices(row: dict[str, Any], current: str | None = None) -> list[float]:
    """Distinct paid, unconditional EUR/kWh rates, optionally scoped to ac or dc."""
    if site_restrictions(row):
        return []
    tariff = resolved_tariff(row)
    if not tariff:
        return []
    return sorted({
        r["eur_per_kwh"]
        for r in tariff["rates"]
        if r["eligibility"] == "eligible"
        and not r["restrictions"]
        and r["eur_per_kwh"] is not None
        and r["eur_per_kwh"] > 0
        and (current is None or r["current"] == current)
    })


def eligibility_by_source(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Count each priced station once; track per-rate eligibility separately."""
    totals: dict[str, dict[str, Any]] = {}
    for row in rows:
        tariff = resolved_tariff(row)
        if not tariff:
            continue
        counts = Counter(r["eligibility"] for r in tariff["rates"] if r["eur_per_kwh"] != 0)
        if not counts:
            continue
        group = totals.setdefault(
            tariff["source"],
            {"stations": 0, "eligible_stations": 0, "excluded_stations": 0, "tariffs": Counter()},
        )
        group["stations"] += 1
        group["eligible_stations" if counts["eligible"] else "excluded_stations"] += 1
        group["tariffs"].update(counts)
    return totals
