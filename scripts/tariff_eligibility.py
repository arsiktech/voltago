"""Unified fail-closed tariff eligibility, provenance, and site-access lattice.

Pure Python standard library only. Every public entry point fails closed on
missing supporting evidence, malformed types, or non-finite/overflow numbers
without raising uncaught exceptions.
"""
from __future__ import annotations

import math
import re
import unicodedata
import urllib.parse
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

STRUCTURED_VALIDATION_FAMILIES = frozenset({"mapareve", "osm", "ocm", "valencia_opendata"})
OCM_PUBLIC_USAGE_TYPE_IDS = frozenset({0, 1, 5})
OCM_OPERATIONAL_STATUS_TYPE_IDS = frozenset({0, 10, 20, 50, 75})
OCPI_PUBLIC_PARKING_RESTRICTIONS = frozenset({"EV_ONLY", "PLUGGED", "PUBLIC"})
OCPI_LOCATION_ACCESS_KEYS = ("access_type", "access", "access_restriction", "access_restrictions")
OCPI_ALLOWED_TARIFF_TYPES = frozenset({"", "REGULAR", "AD_HOC_PAYMENT"})
OSM_PUBLIC_ACCESS_VALUES = frozenset({"yes", "public", "permissive", "designated"})
OSM_NON_CAR_VEHICLE_KEYS = ("motorcycle", "bicycle", "bus", "hgv", "taxi", "scooter", "small_electric_vehicle")

_ACCESS_LIMIT_RE = re.compile(
    r"\b(?:private|staff|visitor|visitors|customer|customers|notice|required|membership|members|residents?|guests?|employees?|restricted|privad[oa]s?|clientes?|socios?|exclusiv[oa])\b",
    re.I,
)
_NON_OPERATIONAL_STATUS_RE = re.compile(
    r"\b(?:not\s+operational|unavailable|temporarily\s+unavailable|planned|removed|decommissioned|out\s*of\s*order|out\s*of\s*service|inoperative|closed|faulted|not\s+working|no\s+disponible|fuera\s+de\s+servicio)\b",
    re.I,
)
_NEGATIVE_SIGN_RE = re.compile(r"(?<![0-9eE])[-−–—]\s*(?:\d|[.,]\d)")
_NON_EUR_CURRENCY_RE = re.compile(
    r"(?:[$£¥]|(?<![a-z])(?:usd|gbp|chf|cad|aud|pln|sek|nok|dkk|czk|huf|ron|jpy|cny|us\$|ca\$|au\$|zl|z[łl]|kr)(?![a-z]))",
    re.I,
)
_NON_KWH_UNIT_RE = re.compile(
    r"(?:/\s*(?:kwp?|mw|w|h|hr|hrs|hour|hours|hora|horas|min|mins|minute|minutes|minuto|minutos|s|sec|day|d[ií]a|month|mes|session|sesi[oó]n|charge|carga|recarga|connection|conexi[oó]n|start|visit|plug)\b"
    r"|\b\d+(?:[.,]\d+)?\s*(?:kwp?|mw|w)\b"
    r"|\b(?:per|por)\s+(?:hour|hora|min|minute|minuto|session|sesi[oó]n|charge|carga|visit|day|d[ií]a)\b)",
    re.I,
)
_COMPOUND_OR_EXTRA_CHARGE_RE = re.compile(
    r"(?:[+;]|\b(?:plus|and|m[aá]s|after|despu[eé]s|then|luego|additional|extra|session|sesi[oó]n|minimum|m[ií]nimo|flat|parking|idle|overstay|activation|activaci[oó]n|connection|conexi[oó]n|start\s+fee|fee)\b)",
    re.I,
)
_CONDITIONAL_TEXT_RE = re.compile(
    r"(?:@|\b(?:first|primer[oa]?|member|members|membership|socio|socios|client|clients|cliente|clientes|customer|customers|staff|resident|residents|hotel|guest|guests|night|nocturn[oa]?|day|only|s[oó]lo|subscription|suscrip\w*|rfid|depend\w*|solar|variable|dynamic|varies|tbd|unknown|por\s+ver|limit\w*|m[aá]x\w*|hora|horas|hour|hours|min\w*|gratis\s+con)\b)",
    re.I,
)
_FREE_EXACT_RE = re.compile(
    r"^(?:free|gratis|gratuita|gratuito|0(?:[.,]0+)?(?:\s*(?:€|eur|euro|euros))?(?:\s*/\s*kwh)?|(?:€|eur)\s*0(?:[.,]0+)?(?:\s*/\s*kwh)?)$",
    re.I,
)
_EUR_KWH_PREFIX_RE = re.compile(r"^(?:€|eur)\s*((?:\d+(?:[.,]\d+)?|[.,]\d+)(?:e[+-]?\d+)?)\s*/\s*kwh$", re.I)
_EUR_KWH_SUFFIX_RE = re.compile(r"^((?:\d+(?:[.,]\d+)?|[.,]\d+)(?:e[+-]?\d+)?)\s*(?:€|eur|euro|euros)\s*/\s*kwh$", re.I)
_VALENCIA_UNAVAILABLE_OBS_RE = re.compile(r"\b(?:no\s+disponible|fuera\s+de\s+servicio|averiad[oa]|inoperativ[oa]|cerrad[oa])\b", re.I)
_VALENCIA_CONDITIONAL_OBS_RE = re.compile(r"\b(?:nocturn[oa]?|depende|sol|solar|horario|s[oó]lo|exclusiv[oa]|privad[oa]|resident\w*|client\w*|l[ií]mite|m[aá]x\w*)\b", re.I)
_PRICING_WINDOW_KEYS = frozenset({
    "valid_from", "valid_until", "hours_unpublished", "days", "day_of_week",
    "restrictions", "start_time", "end_time", "start_date", "end_date",
})


def _norm_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    stripped = "".join(ch for ch in unicodedata.normalize("NFKD", value) if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", stripped).strip().casefold()


def _as_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _norm_url(value: Any) -> str:
    return _as_str(value).rstrip("/")


def _checked_list(value: Any, *, allow_dict_wrap: bool = False) -> Tuple[List[Any], bool]:
    if value is None:
        return [], False
    if isinstance(value, list):
        return value, False
    if allow_dict_wrap and isinstance(value, dict):
        return [value], False
    return [], True


def safe_finite_price(value: Any) -> Optional[float]:
    """Parse a non-negative finite float price (dot/comma decimal & scientific) with full precision."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            num = float(value)
        except (OverflowError, ValueError, TypeError):
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text or text[0] in "-−–—":
            return None
        try:
            num = float(text.replace(",", "."))
        except (OverflowError, ValueError):
            return None
    else:
        return None
    if not math.isfinite(num) or num < 0.0:
        return None
    return 0.0 if num == 0.0 else num


def _safe_int_id(value: Any) -> Tuple[Optional[int], bool]:
    if value is None:
        return None, False
    if isinstance(value, bool):
        return None, True
    if isinstance(value, int):
        return (None, True) if abs(value) > 10**12 else (value, False)
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer() or abs(value) > 10**12:
            return None, True
        return int(value), False
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None, False
        try:
            parsed = int(text)
        except ValueError:
            return None, True
        return (None, True) if abs(parsed) > 10**12 else (parsed, False)
    return None, True


def _url_host(url: Any) -> str:
    text = _as_str(url)
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlsplit(text if "://" in text else f"//{text}")
    except ValueError:
        return ""
    return (parsed.hostname or "").strip(".").casefold()


def _host_matches(host: str, *domains: str) -> bool:
    return bool(host) and any(host == domain or host.endswith(f".{domain}") for domain in domains)


def claim_source_family(source: Any, url: Any = "") -> str:
    src_norm = _norm_text(source)
    host = _url_host(url)
    if not src_norm and not host:
        return "unknown"
    if "red movem" in src_norm or _host_matches(host, "dip-badajoz.es", "movembadajoz.es"):
        return "red_movem"
    if "endolla" in src_norm or _host_matches(host, "endolla.barcelona", "opendata-ajuntament.barcelona.cat"):
        return "endolla"
    if "mapareve" in src_norm or _host_matches(host, "mapareve.es"):
        return "mapareve"
    if "openchargemap" in src_norm or _host_matches(host, "openchargemap.io", "openchargemap.org"):
        return "ocm"
    if "openstreetmap" in src_norm or "overpass" in src_norm or _host_matches(host, "openstreetmap.org", "overpass-api.de"):
        return "osm"
    if "valencia opendata" in src_norm or "valencia municipal opendata" in src_norm or _host_matches(host, "geoportal.valencia.es"):
        return "valencia_opendata"
    if "canarias te recarga" in src_norm or _host_matches(host, "canariasterecarga.com"):
        return "canarias_te_recarga"
    if "acciona green smart charge" in src_norm or _host_matches(host, "moralejagreen.com"):
        return "moraleja"
    if "fenie" in src_norm or _host_matches(host, "fenieenergia.es"):
        return "fenie"
    if "lidl" in src_norm or _host_matches(host, "lidl.es"):
        return "lidl"
    return "other"


def meet_eligibility(
    a_eligible: bool, a_reasons: Iterable[str], b_eligible: bool, b_reasons: Iterable[str]
) -> Tuple[bool, List[str]]:
    """Commutative, associative, idempotent fail-closed meet over eligibility verdicts."""
    reasons: Set[str] = set()
    for seq in (a_reasons, b_reasons):
        if isinstance(seq, (list, tuple, set, frozenset)):
            for item in seq:
                reasons.add(item.strip() if isinstance(item, str) and item.strip() else "malformed_exclusion_reasons")
        elif seq is not None:
            reasons.add("malformed_exclusion_reasons")
    eligible = bool(a_eligible is True and b_eligible is True and not reasons)
    if not eligible and not reasons:
        reasons.add("ineligible_tariff")
    return eligible, sorted(reasons)


def parse_structured_eur_kwh_text(text: Any) -> Dict[str, Any]:
    """Validate OSM `charge` or OCM `UsageCost` strictly as free or EUR/kWh."""
    if text is None:
        return {"status": "empty", "price": None, "reasons": []}
    if not isinstance(text, str):
        return {"status": "invalid", "price": None, "reasons": ["malformed_price_text"]}
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return {"status": "empty", "price": None, "reasons": []}

    reasons: Set[str] = set()
    for regex, code in (
        (_NEGATIVE_SIGN_RE, "negative_price"),
        (_NON_EUR_CURRENCY_RE, "non_eur_currency"),
        (_NON_KWH_UNIT_RE, "non_kwh_unit"),
        (_COMPOUND_OR_EXTRA_CHARGE_RE, "compound_or_additional_charge"),
        (_CONDITIONAL_TEXT_RE, "conditional_tariff_text"),
    ):
        if regex.search(cleaned):
            reasons.add(code)
    if reasons:
        return {"status": "invalid", "price": None, "reasons": sorted(reasons)}

    candidate = cleaned.rstrip(".")
    if _FREE_EXACT_RE.fullmatch(candidate):
        return {"status": "free", "price": 0.0, "reasons": []}

    match = _EUR_KWH_PREFIX_RE.fullmatch(candidate) or _EUR_KWH_SUFFIX_RE.fullmatch(candidate)
    if match:
        raw_num = match.group(1)
        if not ("," in raw_num and "." in raw_num):
            parsed = safe_finite_price(raw_num.replace(",", "."))
            if parsed is not None:
                return {"status": "kwh_price", "price": parsed, "reasons": []}
    return {"status": "invalid", "price": None, "reasons": ["unparseable_price_text"]}


def _parse_ocpi_parking_restrictions(value: Any) -> Tuple[Set[str], bool]:
    if value is None:
        return set(), False
    if isinstance(value, str):
        restricted = {
            tok for part in value.split(";")
            if (tok := part.strip().upper()) and tok not in OCPI_PUBLIC_PARKING_RESTRICTIONS
        }
        return restricted, False
    if isinstance(value, list):
        restricted, bad = set(), False
        for item in value:
            if not isinstance(item, str):
                bad = True
                continue
            for part in item.split(";"):
                tok = part.strip().upper()
                if tok and tok not in OCPI_PUBLIC_PARKING_RESTRICTIONS:
                    restricted.add(tok)
        return restricted, bad
    return set(), True


def _collect_ocpi_access_tokens(value: Any) -> Tuple[Set[str], Set[str], bool]:
    all_tokens: Set[str] = set()
    restricted_tokens: Set[str] = set()
    bad = False
    if value is None:
        return all_tokens, restricted_tokens, False
    if isinstance(value, str):
        for part in value.split(";"):
            tok = part.strip().upper()
            if tok:
                all_tokens.add(tok)
                if tok != "PUBLIC":
                    restricted_tokens.add(tok)
        return all_tokens, restricted_tokens, False
    if isinstance(value, list):
        for item in value:
            if isinstance(item, str):
                for part in item.split(";"):
                    tok = part.strip().upper()
                    if tok:
                        all_tokens.add(tok)
                        if tok != "PUBLIC":
                            restricted_tokens.add(tok)
            else:
                bad = True
        return all_tokens, restricted_tokens, bad
    return all_tokens, restricted_tokens, True


def _parse_ocpi_location_access(
    row: Dict[str, Any],
    *,
    keys: Iterable[str] = OCPI_LOCATION_ACCESS_KEYS,
) -> Tuple[Optional[str], List[str], bool, bool]:
    """Monotonic union across ALL present OCPI access keys without short-circuiting."""
    all_tokens: Set[str] = set()
    restricted_tokens: Set[str] = set()
    bad = False
    for key in keys:
        if key not in row or row[key] is None:
            continue
        toks, restr, key_bad = _collect_ocpi_access_tokens(row[key])
        all_tokens.update(toks)
        restricted_tokens.update(restr)
        if key_bad:
            bad = True
    is_restricted = bool(restricted_tokens or bad)
    if restricted_tokens:
        primary: Optional[str] = sorted(restricted_tokens)[0]
    elif all_tokens:
        primary = sorted(all_tokens)[0]
    else:
        primary = None
    return primary, sorted(all_tokens), is_restricted, bad


def _has_nonempty_restrictions(value: Any) -> Tuple[bool, bool]:
    if value is None:
        return False, False
    if isinstance(value, (dict, list)):
        return bool(value), False
    return True, True


def summarize_ocpi_location(row: Any) -> Dict[str, Any]:
    """Build an order-invariant, full-precision OCPI tariff and restriction summary."""
    summary: Dict[str, Any] = {
        "energy_prices": [], "eligible_energy_prices": [], "ineligible_energy_prices": [],
        "currencies": [], "tariff_types": [], "parking_restrictions": [], "location_access": None,
        "location_access_values": [], "has_location_access_restriction": False,
        "all_evses_restricted": False, "has_tariff_restrictions": False, "has_non_energy_fee": False,
        "has_non_eur_currency": False, "has_restricted_tariff_type": False,
        "has_malformed_structure": False, "tariff_exclusion_reasons": [],
    }
    if not isinstance(row, dict):
        summary.update(has_malformed_structure=True, tariff_exclusion_reasons=["ocpi_malformed_structure"])
        return summary

    energy_prices: Set[float] = set()
    eligible_prices: Set[float] = set()
    ineligible_prices: Set[float] = set()
    currencies: Set[str] = set()
    tariff_types: Set[str] = set()
    parking_restrictions: Set[str] = set()
    tariff_reasons: Set[str] = set()

    def mark_bad(target: Set[str]) -> None:
        summary["has_malformed_structure"] = True
        target.add("ocpi_malformed_structure")

    loc_access, loc_access_values, loc_acc_restr, loc_acc_bad = _parse_ocpi_location_access(row)
    summary["location_access"] = loc_access
    summary["location_access_values"] = loc_access_values
    summary["has_location_access_restriction"] = bool(loc_acc_restr or loc_acc_bad)
    if loc_acc_restr or loc_acc_bad:
        tariff_reasons.add("ocpi_access_restricted")
        if loc_acc_bad:
            summary["has_malformed_structure"] = True

    loc_pr, loc_pr_bad = _parse_ocpi_parking_restrictions(row.get("parking_restrictions"))
    parking_restrictions.update(loc_pr)
    if loc_pr or loc_pr_bad:
        tariff_reasons.add("ocpi_parking_restriction")
        if loc_pr_bad:
            summary["has_malformed_structure"] = True

    evses_list, bad_evses = _checked_list(row.get("evses"))
    if bad_evses:
        mark_bad(tariff_reasons)

    evse_count = restricted_evse_count = 0
    for evse in evses_list:
        if not isinstance(evse, dict):
            mark_bad(tariff_reasons)
            continue
        evse_count += 1
        evse_pr, evse_pr_bad = _parse_ocpi_parking_restrictions(evse.get("parking_restrictions"))
        parking_restrictions.update(evse_pr)
        if evse_pr_bad:
            summary["has_malformed_structure"] = True
        _, _, evse_acc_restr, evse_acc_bad = _parse_ocpi_location_access(evse)
        if evse_acc_bad:
            summary["has_malformed_structure"] = True
        evse_restricted = bool(
            evse_pr or evse_pr_bad or evse_acc_restr or evse_acc_bad or loc_pr or loc_pr_bad or loc_acc_restr or loc_acc_bad
        )
        if evse_restricted:
            restricted_evse_count += 1

        conns, bad_conns = _checked_list(evse.get("connectors"))
        if bad_conns:
            mark_bad(tariff_reasons)
        for conn in conns:
            if not isinstance(conn, dict):
                mark_bad(tariff_reasons)
                continue
            tariffs, bad_tariffs = _checked_list(conn.get("tariffs"))
            if bad_tariffs:
                mark_bad(tariff_reasons)
            for wrapper in tariffs:
                if not isinstance(wrapper, dict):
                    mark_bad(tariff_reasons)
                    continue
                tariff = wrapper.get("tariff") if "tariff" in wrapper else wrapper
                if not isinstance(tariff, dict):
                    mark_bad(tariff_reasons)
                    continue

                quote_reasons: Set[str] = set()
                if evse_pr or evse_pr_bad or loc_pr or loc_pr_bad:
                    quote_reasons.add("ocpi_parking_restriction")
                if loc_acc_restr or loc_acc_bad or evse_acc_restr or evse_acc_bad:
                    quote_reasons.add("ocpi_access_restricted")

                curr = _as_str(tariff.get("currency")).upper()
                if curr:
                    currencies.add(curr)
                if curr != "EUR":
                    summary["has_non_eur_currency"] = True
                    quote_reasons.add("ocpi_non_eur_currency")

                raw_ttype = tariff.get("type")
                if raw_ttype is not None:
                    if isinstance(raw_ttype, str):
                        ttype = raw_ttype.strip().upper()
                        if ttype:
                            tariff_types.add(ttype)
                        if ttype not in OCPI_ALLOWED_TARIFF_TYPES:
                            summary["has_restricted_tariff_type"] = True
                            quote_reasons.add("ocpi_restricted_tariff_type")
                    else:
                        summary["has_malformed_structure"] = summary["has_restricted_tariff_type"] = True
                        quote_reasons.add("ocpi_restricted_tariff_type")

                t_restr, t_bad = _has_nonempty_restrictions(tariff.get("restrictions"))
                if t_restr or t_bad:
                    summary["has_tariff_restrictions"] = True
                    quote_reasons.add("ocpi_tariff_restrictions")
                    if t_bad:
                        summary["has_malformed_structure"] = True

                elements, bad_elems = _checked_list(tariff.get("elements"), allow_dict_wrap=True)
                if bad_elems:
                    mark_bad(quote_reasons)

                tariff_energy_prices: Set[float] = set()
                for element in elements:
                    if not isinstance(element, dict):
                        mark_bad(quote_reasons)
                        continue
                    e_restr, e_bad = _has_nonempty_restrictions(element.get("restrictions"))
                    if e_restr or e_bad:
                        summary["has_tariff_restrictions"] = True
                        quote_reasons.add("ocpi_tariff_restrictions")
                        if e_bad:
                            summary["has_malformed_structure"] = True
                    comps, bad_comps = _checked_list(element.get("price_components"))
                    if bad_comps:
                        mark_bad(quote_reasons)
                    for comp in comps:
                        if not isinstance(comp, dict) or not _as_str(comp.get("type")):
                            mark_bad(quote_reasons)
                            continue
                        ctype = _as_str(comp.get("type")).upper()
                        price_val = safe_finite_price(comp.get("price"))
                        if ctype == "ENERGY":
                            if price_val is None:
                                summary["has_malformed_structure"] = True
                                quote_reasons.add("ocpi_invalid_price")
                            else:
                                tariff_energy_prices.add(price_val)
                                energy_prices.add(price_val)
                        elif price_val is None or price_val > 0.0:
                            summary["has_non_energy_fee"] = True
                            quote_reasons.add("ocpi_additional_fee_component")
                            if price_val is None:
                                summary["has_malformed_structure"] = True

                if quote_reasons:
                    tariff_reasons.update(quote_reasons)
                    if not evse_restricted:
                        ineligible_prices.update(tariff_energy_prices)
                else:
                    eligible_prices.update(tariff_energy_prices)

    summary.update(
        energy_prices=sorted(energy_prices),
        eligible_energy_prices=sorted(eligible_prices),
        ineligible_energy_prices=sorted(ineligible_prices),
        currencies=sorted(currencies),
        tariff_types=sorted(tariff_types),
        parking_restrictions=sorted(parking_restrictions),
        all_evses_restricted=bool(
            loc_acc_restr or loc_pr or loc_pr_bad or (evse_count > 0 and restricted_evse_count == evse_count)
        ),
        tariff_exclusion_reasons=sorted(tariff_reasons),
    )
    return summary


def summarize_valencia_sockets(sockets: Any) -> Dict[str, Any]:
    """Aggregate ALL grouped València OpenData sockets before raw.items[:3] truncation."""
    summary: Dict[str, Any] = {
        "socket_count": 0, "raw_price_texts": [], "observacio_values": [], "valid_prices": [],
        "has_non_kwh_unit": False, "has_invalid_price_text": False, "has_unavailable_observacio": False,
        "has_conditional_observacio": False, "has_malformed_socket": False, "exclusion_reasons": [],
    }
    if not isinstance(sockets, list) or not sockets:
        summary.update(has_malformed_socket=True, exclusion_reasons=["missing_structured_tariff_evidence"])
        return summary

    raw_prices: Set[str] = set()
    obs_values: Set[str] = set()
    valid_prices: Set[float] = set()
    reasons: Set[str] = set()

    for socket in sockets:
        summary["socket_count"] += 1
        if not isinstance(socket, dict):
            summary["has_malformed_socket"] = True
            reasons.add("valencia_malformed_socket")
            continue

        raw_price = socket.get("precio__iv")
        if raw_price is not None and not isinstance(raw_price, str):
            summary["has_malformed_socket"] = summary["has_invalid_price_text"] = True
            reasons.add("valencia_malformed_socket")
        elif _as_str(raw_price):
            price_text = _as_str(raw_price)
            raw_prices.add(price_text)
            parsed = parse_structured_eur_kwh_text(price_text)
            if parsed["status"] in {"free", "kwh_price"} and parsed["price"] is not None:
                valid_prices.add(parsed["price"])
            else:
                summary["has_invalid_price_text"] = True
                for r in parsed["reasons"]:
                    if r == "non_kwh_unit":
                        summary["has_non_kwh_unit"] = True
                    reasons.add(f"valencia_{r}")

        raw_obs = socket.get("observacio")
        if raw_obs is not None and not isinstance(raw_obs, str):
            summary["has_malformed_socket"] = True
            reasons.add("valencia_malformed_socket")
        elif _as_str(raw_obs):
            obs_text = _as_str(raw_obs)
            obs_values.add(obs_text)
            if _VALENCIA_UNAVAILABLE_OBS_RE.search(obs_text):
                summary["has_unavailable_observacio"] = True
                reasons.add("valencia_unavailable_observacio")
            if _VALENCIA_CONDITIONAL_OBS_RE.search(obs_text):
                summary["has_conditional_observacio"] = True
                reasons.add("valencia_conditional_observacio")

    if not valid_prices and not reasons:
        summary["has_invalid_price_text"] = True
        reasons.add("valencia_missing_price_text")

    summary.update(
        raw_price_texts=sorted(raw_prices),
        observacio_values=sorted(obs_values),
        valid_prices=sorted(valid_prices),
        exclusion_reasons=sorted(reasons),
    )
    return summary


def extract_ocm_access_fields(poi: Any) -> Dict[str, Any]:
    """Collect the COMPLETE SET of all top-level and nested OCM access/status values."""
    fields: Dict[str, Any] = {
        "usage_type_ids": [], "usage_type_titles": [], "status_type_ids": [], "status_type_titles": [],
        "is_operational_values": [], "membership_required": False, "access_key_required": False,
        "malformed_fields": [],
    }
    if not isinstance(poi, dict):
        fields["malformed_fields"] = ["ocm_poi"]
        return fields

    usage_ids: Set[int] = set()
    usage_titles: Set[str] = set()
    status_ids: Set[int] = set()
    status_titles: Set[str] = set()
    operational_vals: Set[bool] = set()
    malformed: Set[str] = set()

    def add_id(val: Any, target: Set[int], label: str) -> None:
        if val is None:
            return
        parsed, bad = _safe_int_id(val)
        if bad:
            malformed.add(label)
        elif parsed is not None:
            target.add(parsed)

    def add_title(val: Any, target: Set[str], label: str) -> None:
        if val is None:
            return
        if isinstance(val, str):
            if val.strip():
                target.add(val.strip())
        else:
            malformed.add(label)

    def add_bool(val: Any, label: str, *, target_set: Optional[Set[bool]] = None, field_key: Optional[str] = None) -> None:
        if val is None:
            return
        if not isinstance(val, bool):
            malformed.add(label)
        elif target_set is not None:
            target_set.add(val)
        elif field_key and val:
            fields[field_key] = True

    add_id(poi.get("UsageTypeID"), usage_ids, "UsageTypeID")
    ut = poi.get("UsageType")
    if isinstance(ut, dict):
        add_id(ut.get("ID"), usage_ids, "UsageType.ID")
        add_title(ut.get("Title"), usage_titles, "UsageType.Title")
        add_bool(ut.get("IsMembershipRequired"), "UsageType.IsMembershipRequired", field_key="membership_required")
        add_bool(ut.get("IsAccessKeyRequired"), "UsageType.IsAccessKeyRequired", field_key="access_key_required")
    elif ut is not None:
        add_title(ut, usage_titles, "UsageType")

    add_id(poi.get("StatusTypeID"), status_ids, "StatusTypeID")
    add_title(poi.get("StatusTypeTitle"), status_titles, "StatusTypeTitle")
    st = poi.get("StatusType")
    if isinstance(st, dict):
        add_id(st.get("ID"), status_ids, "StatusType.ID")
        add_title(st.get("Title"), status_titles, "StatusType.Title")
        add_bool(st.get("IsOperational"), "StatusType.IsOperational", target_set=operational_vals)
    elif st is not None:
        add_title(st, status_titles, "StatusType")

    add_bool(poi.get("IsOperational"), "IsOperational", target_set=operational_vals)

    fields.update(
        usage_type_ids=sorted(usage_ids), usage_type_titles=sorted(usage_titles),
        status_type_ids=sorted(status_ids), status_type_titles=sorted(status_titles),
        is_operational_values=sorted(operational_vals), malformed_fields=sorted(malformed),
    )
    return fields


def _extract_osm_tokens(value: Any) -> Tuple[List[str], bool]:
    if value is None:
        return [], False
    if isinstance(value, str):
        return [part.strip().lower() for part in value.split(";") if part.strip()], False
    if isinstance(value, list):
        tokens: List[str] = []
        bad = False
        for item in value:
            if isinstance(item, str):
                tokens.extend(part.strip().lower() for part in item.split(";") if part.strip())
            else:
                bad = True
        return tokens, bad
    return [], True


def _apply_ocm_access_fields(fields: Any, reasons: Set[str]) -> None:
    if not isinstance(fields, dict):
        reasons.add("ocm_access_restricted")
        return

    malformed, bad_m = _checked_list(fields.get("malformed_fields"))
    if bad_m:
        reasons.add("ocm_access_restricted")
    for name in malformed:
        s = str(name)
        reasons.add("ocm_status_not_operational" if ("Status" in s or "Operational" in s) else "ocm_usage_type_restricted")

    uids, bad_u = _checked_list(fields.get("usage_type_ids"))
    if bad_u or any((p := _safe_int_id(v))[1] or (p[0] is not None and p[0] not in OCM_PUBLIC_USAGE_TYPE_IDS) for v in uids):
        reasons.add("ocm_usage_type_restricted")

    utitles, bad_ut = _checked_list(fields.get("usage_type_titles"))
    if bad_ut or any(not isinstance(t, str) or _ACCESS_LIMIT_RE.search(t) for t in utitles):
        reasons.add("ocm_access_restricted")

    for flag in ("membership_required", "access_key_required"):
        val = fields.get(flag)
        if val is True or (val is not None and not isinstance(val, bool)):
            reasons.add("ocm_access_restricted")

    sids, bad_s = _checked_list(fields.get("status_type_ids"))
    if bad_s or any((p := _safe_int_id(v))[1] or (p[0] is not None and p[0] not in OCM_OPERATIONAL_STATUS_TYPE_IDS) for v in sids):
        reasons.add("ocm_status_not_operational")

    stitles, bad_st = _checked_list(fields.get("status_type_titles"))
    if bad_st or any(not isinstance(t, str) or _NON_OPERATIONAL_STATUS_RE.search(t) for t in stitles):
        reasons.add("ocm_status_not_operational")

    ops, bad_ops = _checked_list(fields.get("is_operational_values"))
    if bad_ops or any(not isinstance(v, bool) or v is False for v in ops):
        reasons.add("ocm_status_not_operational")


def extract_site_access_restrictions(record: Any) -> List[str]:
    """Extract monotonic site-level physical access, vehicle, and operational restrictions."""
    if not isinstance(record, dict):
        return ["malformed_record"]
    reasons: Set[str] = set()

    existing, bad_existing = _checked_list(record.get("site_access_restrictions"))
    if bad_existing:
        reasons.add("malformed_site_access_restrictions")
    for item in existing:
        reasons.add(item.strip() if isinstance(item, str) and item.strip() else "malformed_site_access_restrictions")

    access = record.get("access")
    if isinstance(access, dict):
        if _as_str(access.get("level")).lower() == "restricted":
            reasons.add("access_restricted")
    elif access is not None:
        reasons.add("access_restricted")

    access_claim = record.get("access_claim")
    if isinstance(access_claim, dict):
        if access_claim.get("private_or_restricted") is True:
            reasons.add("access_restricted")
    elif access_claim is not None:
        reasons.add("access_restricted")

    if record.get("price_claim_type") == "access_limited_free":
        reasons.add("access_limited_free")
    if record.get("source_reported_unavailable"):
        reasons.add("source_reported_unavailable")
    if isinstance(record.get("parking"), dict) and _as_str(record["parking"].get("ownership")).lower() == "private":
        reasons.add("private_ownership_propiedad_2")

    raw = record.get("raw")
    if raw is None:
        return sorted(reasons)
    if not isinstance(raw, dict):
        reasons.add("malformed_raw")
        return sorted(reasons)

    for key in ("propiedad", "ownership_code"):
        if key not in raw or raw[key] is None:
            continue
        val = raw[key]
        if isinstance(val, bool) or not isinstance(val, (str, int, float)):
            reasons.add("private_ownership_propiedad_2")
        elif isinstance(val, float):
            if not math.isfinite(val) or not val.is_integer() or val == 2.0:
                reasons.add("private_ownership_propiedad_2")
        elif isinstance(val, int):
            if val == 2:
                reasons.add("private_ownership_propiedad_2")
        elif val.strip() == "2":
            reasons.add("private_ownership_propiedad_2")

    for key in ("access", "access:charging_station"):
        if key in raw and raw[key] is not None:
            tokens, bad = _extract_osm_tokens(raw[key])
            if bad or any(t not in OSM_PUBLIC_ACCESS_VALUES for t in tokens):
                reasons.add("osm_access_restricted")

    for key in ("access:conditional", "motorcar:conditional"):
        if key in raw and raw[key] not in (None, ""):
            reasons.add("osm_access_conditional")

    explicit_car_yes = False
    for key in ("motorcar", "car", "motor_vehicle", "vehicle"):
        if key not in raw or raw[key] is None:
            continue
        tokens, bad = _extract_osm_tokens(raw[key])
        if bad or any(t not in OSM_PUBLIC_ACCESS_VALUES for t in tokens):
            reasons.add("osm_vehicle_restricted")
        elif key in ("motorcar", "car") and tokens and all(t in OSM_PUBLIC_ACCESS_VALUES for t in tokens):
            explicit_car_yes = True

    if not explicit_car_yes:
        for key in OSM_NON_CAR_VEHICLE_KEYS:
            if key not in raw or raw[key] is None:
                continue
            tokens, bad = _extract_osm_tokens(raw[key])
            if bad or any(t in {"designated", "only"} for t in tokens):
                reasons.add("osm_vehicle_restricted")

    if raw.get("ocm_access_fields") is not None:
        _apply_ocm_access_fields(raw["ocm_access_fields"], reasons)
    if any(k in raw for k in ("UsageTypeID", "UsageType", "StatusTypeID", "StatusType", "StatusTypeTitle", "IsOperational")):
        _apply_ocm_access_fields(extract_ocm_access_fields(raw), reasons)

    ocpi_summary = raw.get("ocpi_tariff_summary")
    if ocpi_summary is not None:
        if not isinstance(ocpi_summary, dict):
            reasons.add("ocpi_parking_restriction")
        else:
            all_r = ocpi_summary.get("all_evses_restricted")
            if all_r is True or (all_r is not None and not isinstance(all_r, bool)):
                reasons.add("ocpi_parking_restriction")
            has_loc_acc_restr = ocpi_summary.get("has_location_access_restriction")
            if has_loc_acc_restr is True or (has_loc_acc_restr is not None and not isinstance(has_loc_acc_restr, bool)):
                reasons.add("ocpi_access_restricted")
            loc_acc = ocpi_summary.get("location_access")
            if loc_acc is not None:
                _, loc_restr, loc_bad = _collect_ocpi_access_tokens(loc_acc)
                if loc_restr or loc_bad:
                    reasons.add("ocpi_access_restricted")
            loc_acc_vals = ocpi_summary.get("location_access_values")
            if loc_acc_vals is not None:
                if not isinstance(loc_acc_vals, list):
                    reasons.add("ocpi_access_restricted")
                else:
                    _, vals_restr, vals_bad = _collect_ocpi_access_tokens(loc_acc_vals)
                    if vals_restr or vals_bad:
                        reasons.add("ocpi_access_restricted")

    if raw.get("parking_restrictions") is not None:
        pr, pr_bad = _parse_ocpi_parking_restrictions(raw["parking_restrictions"])
        if pr or pr_bad:
            reasons.add("ocpi_parking_restriction")
    if any(raw.get(k) is not None for k in ("access_type", "access_restriction", "access_restrictions")):
        _, _, acc_restr, acc_bad = _parse_ocpi_location_access(
            raw, keys=("access_type", "access_restriction", "access_restrictions"),
        )
        if acc_restr or acc_bad:
            reasons.add("ocpi_access_restricted")
    if raw.get("evses") is not None:
        evse_summary = summarize_ocpi_location(raw)
        if evse_summary["has_location_access_restriction"]:
            reasons.add("ocpi_access_restricted")
        if evse_summary["all_evses_restricted"] or evse_summary["has_malformed_structure"]:
            reasons.add("ocpi_parking_restriction")

    return sorted(reasons)


def merge_site_access_restrictions(items: Iterable[Any]) -> List[str]:
    """Monotonic, commutative, associative set-union of site-level restrictions."""
    reasons: Set[str] = set()
    for item in items:
        reasons.update(extract_site_access_restrictions(item))
    return sorted(reasons)


def _check_pricing_windows(pricing: Any, reasons: Set[str]) -> None:
    entries, bad = _checked_list(pricing)
    if bad:
        reasons.add("malformed_pricing_windows")
        return
    for entry in entries:
        if not isinstance(entry, dict):
            reasons.add("malformed_pricing_windows")
            continue
        if any(entry.get(k) not in (None, "", False, [], {}) for k in _PRICING_WINDOW_KEYS):
            reasons.add("conditional_pricing_window")
        if entry.get("currency") is not None and _as_str(entry.get("currency")).upper() != "EUR":
            reasons.add("non_eur_currency")
        if entry.get("unit") is not None and _as_str(entry.get("unit")).lower() != "kwh":
            reasons.add("non_kwh_unit")


def _check_tariff_details(tariff_details: Any, reasons: Set[str]) -> None:
    if tariff_details is None:
        return
    if not isinstance(tariff_details, dict):
        reasons.add("malformed_tariff_details")
        return
    conds, bad_conds = _checked_list(tariff_details.get("conditions"))
    if bad_conds:
        reasons.add("malformed_tariff_details")
    elif any(bool(item) for item in conds):
        reasons.add("tariff_has_conditions")
    for fee_key in ("hour_eur", "minimum_eur", "flat_eur"):
        if tariff_details.get(fee_key) is not None:
            fee_val = safe_finite_price(tariff_details[fee_key])
            if fee_val is None or fee_val > 0.0:
                reasons.add("tariff_additional_fee")
    comps, bad_comps = _checked_list(tariff_details.get("components"))
    if bad_comps:
        reasons.add("malformed_tariff_components")
    for comp in comps:
        if not isinstance(comp, dict):
            reasons.add("malformed_tariff_components")
        elif comp.get("type") is not None and not isinstance(comp.get("type"), str):
            reasons.add("malformed_tariff_components")
        elif _as_str(comp.get("type")).upper() in {"TIME", "MINIMUM", "FLAT", "PARKING_TIME"}:
            amt = safe_finite_price(comp.get("price") if "price" in comp else comp.get("amount"))
            if amt is None or amt > 0.0:
                reasons.add("tariff_additional_fee")
    if tariff_details.get("usable_as_simple_energy_price") is False and tariff_details.get("unconditional_free") is not True:
        reasons.add("tariff_not_simple_energy_price")


def _validate_ocpi_summary_for_price(summary: Any, price: float, reasons: Set[str]) -> None:
    if not isinstance(summary, dict):
        reasons.add("ocpi_malformed_structure")
        return
    list_fields = (
        "energy_prices", "eligible_energy_prices", "ineligible_energy_prices",
        "currencies", "tariff_types", "parking_restrictions", "tariff_exclusion_reasons",
        "location_access_values",
    )
    bool_fields = (
        "all_evses_restricted", "has_location_access_restriction",
        "has_tariff_restrictions", "has_non_energy_fee",
        "has_non_eur_currency", "has_restricted_tariff_type", "has_malformed_structure",
    )
    if any(summary.get(f) is not None and not isinstance(summary[f], list) for f in list_fields) or any(
        summary.get(f) is not None and not isinstance(summary[f], bool) for f in bool_fields
    ):
        reasons.add("ocpi_malformed_structure")
        return
    if summary.get("has_malformed_structure"):
        reasons.add("ocpi_malformed_structure")
    if summary.get("all_evses_restricted"):
        reasons.add("ocpi_parking_restriction")
    if summary.get("has_location_access_restriction"):
        reasons.add("ocpi_access_restricted")
    loc_acc = summary.get("location_access")
    if loc_acc is not None:
        _, loc_restr, loc_bad = _collect_ocpi_access_tokens(loc_acc)
        if loc_restr or loc_bad:
            reasons.add("ocpi_access_restricted")
    loc_acc_vals = summary.get("location_access_values")
    if loc_acc_vals is not None:
        _, vals_restr, vals_bad = _collect_ocpi_access_tokens(loc_acc_vals)
        if vals_restr or vals_bad:
            reasons.add("ocpi_access_restricted")
    for ttype in summary.get("tariff_types") or []:
        if not isinstance(ttype, str):
            reasons.add("ocpi_malformed_structure")
        elif ttype.strip().upper() not in OCPI_ALLOWED_TARIFF_TYPES:
            reasons.add("ocpi_restricted_tariff_type")

    def _prices(key: str) -> List[float]:
        vals: List[float] = []
        for item in summary.get(key) or []:
            parsed = safe_finite_price(item)
            if parsed is None:
                reasons.add("ocpi_malformed_structure")
            else:
                vals.append(parsed)
        return vals

    elig_prices = _prices("eligible_energy_prices")
    inelig_prices = _prices("ineligible_energy_prices")
    if not any(math.isclose(p, price, rel_tol=0.0, abs_tol=1e-12) for p in elig_prices) or any(
        math.isclose(p, price, rel_tol=0.0, abs_tol=1e-12) for p in inelig_prices
    ):
        added = False
        for item in summary.get("tariff_exclusion_reasons") or []:
            if isinstance(item, str) and item.strip():
                reasons.add(item.strip())
                added = True
        if not added:
            for flag, code in (
                ("has_tariff_restrictions", "ocpi_tariff_restrictions"),
                ("has_non_energy_fee", "ocpi_additional_fee_component"),
                ("has_non_eur_currency", "ocpi_non_eur_currency"),
                ("has_restricted_tariff_type", "ocpi_restricted_tariff_type"),
                ("parking_restrictions", "ocpi_parking_restriction"),
            ):
                if summary.get(flag):
                    reasons.add(code)
            if not reasons:
                reasons.add("ocpi_price_not_eligible")


def _validate_osm_raw_for_price(raw: Dict[str, Any], price: float, reasons: Set[str]) -> None:
    if raw.get("fee:conditional") not in (None, "") or raw.get("charge:conditional") not in (None, ""):
        reasons.add("osm_conditional_fee")
    has_fee, has_charge = raw.get("fee") is not None, raw.get("charge") is not None
    if not has_fee and not has_charge:
        reasons.add("missing_structured_tariff_evidence")
        return
    if (has_fee and not isinstance(raw["fee"], str)) or (has_charge and not isinstance(raw["charge"], str)):
        reasons.add("osm_malformed_price_tag")
        return

    fee_val, charge_val = _as_str(raw.get("fee")).lower(), _as_str(raw.get("charge"))
    fee_free, fee_paid = fee_val in {"no", "0", "free"}, fee_val == "yes"
    if fee_val and not (fee_free or fee_paid):
        reasons.add("osm_unsupported_fee_tag")

    if charge_val:
        parsed = parse_structured_eur_kwh_text(charge_val)
        if parsed["status"] == "invalid":
            reasons.update(f"osm_{r}" for r in parsed["reasons"])
        elif parsed["status"] == "free":
            if fee_paid:
                reasons.add("osm_fee_charge_contradiction")
            if price != 0.0:
                reasons.add("osm_price_mismatch")
        elif parsed["status"] == "kwh_price":
            c_price = parsed["price"]
            if (fee_free and c_price > 0.0) or (fee_paid and c_price == 0.0):
                reasons.add("osm_fee_charge_contradiction")
            if not math.isclose(c_price, price, rel_tol=0.0, abs_tol=1e-12):
                reasons.add("osm_price_mismatch")
    elif not fee_free or price != 0.0:
        reasons.add("osm_missing_structured_charge")


def _validate_ocm_raw_for_price(raw: Dict[str, Any], price: float, reasons: Set[str]) -> None:
    usage_cost = raw.get("UsageCost")
    if usage_cost is None:
        reasons.add("missing_structured_tariff_evidence")
        return
    if not isinstance(usage_cost, str):
        reasons.add("ocm_malformed_usage_cost")
        return
    parsed = parse_structured_eur_kwh_text(usage_cost)
    if parsed["status"] == "empty":
        reasons.add("missing_structured_tariff_evidence")
    elif parsed["status"] == "invalid":
        reasons.update(f"ocm_{r}" for r in parsed["reasons"])
    elif (parsed["status"] == "free" and price != 0.0) or (
        parsed["status"] == "kwh_price" and not math.isclose(parsed["price"], price, rel_tol=0.0, abs_tol=1e-12)
    ):
        reasons.add("ocm_price_mismatch")


def _validate_valencia_raw_for_price(raw: Dict[str, Any], price: float, reasons: Set[str]) -> None:
    summary = raw.get("valencia_tariff_summary")
    if summary is None and raw.get("items") is not None:
        summary = summarize_valencia_sockets(raw["items"])
    if summary is None:
        reasons.add("missing_structured_tariff_evidence")
        return
    if not isinstance(summary, dict):
        reasons.add("valencia_malformed_socket")
        return
    exclusions, bad_ex = _checked_list(summary.get("exclusion_reasons"))
    if bad_ex:
        reasons.add("valencia_malformed_socket")
        return
    for r in exclusions:
        reasons.add(r.strip() if isinstance(r, str) and r.strip() else "valencia_malformed_socket")
    for flag, code in (
        ("has_malformed_socket", "valencia_malformed_socket"),
        ("has_non_kwh_unit", "valencia_non_kwh_unit"),
        ("has_unavailable_observacio", "valencia_unavailable_observacio"),
        ("has_conditional_observacio", "valencia_conditional_observacio"),
    ):
        if summary.get(flag):
            reasons.add(code)
    if summary.get("has_invalid_price_text") and not reasons:
        reasons.add("valencia_invalid_price_text")
    valid_prices = summary.get("valid_prices")
    if not isinstance(valid_prices, list) or not any(
        (p := safe_finite_price(v)) is not None and math.isclose(p, price, rel_tol=0.0, abs_tol=1e-12)
        for v in valid_prices
    ):
        if not reasons:
            reasons.add("valencia_price_not_verified")


def _extract_osm_url_identity(url: str) -> Optional[Tuple[str, int]]:
    if not url:
        return None
    try:
        parsed_url = urllib.parse.urlsplit(url if "://" in url else f"//{url}")
    except ValueError:
        return None
    if not _host_matches((parsed_url.hostname or "").strip(".").casefold(), "openstreetmap.org"):
        return None
    m = re.fullmatch(r"/(node|way|relation)/(\d+)/?", parsed_url.path or "", re.I)
    if not m:
        return None
    oid, bad = _safe_int_id(m.group(2))
    if bad or oid is None or oid <= 0:
        return None
    return m.group(1).lower(), oid


def _extract_osm_raw_identity(raw: Dict[str, Any]) -> Optional[Tuple[str, int]]:
    osm_type = raw.get("osm_type")
    if not isinstance(osm_type, str):
        return None
    otype = osm_type.strip().lower()
    if otype not in {"node", "way", "relation"}:
        return None
    oid, bad = _safe_int_id(raw.get("osm_id"))
    if bad or oid is None or oid <= 0:
        return None
    return otype, oid


def _extract_ocm_url_id(url: str) -> Optional[int]:
    if not url:
        return None
    try:
        parsed_url = urllib.parse.urlsplit(url if "://" in url else f"//{url}")
    except ValueError:
        return None
    if not _host_matches((parsed_url.hostname or "").strip(".").casefold(), "openchargemap.io", "openchargemap.org"):
        return None
    ids = urllib.parse.parse_qs(parsed_url.query).get("id") or []
    if ids:
        if len(ids) != 1:
            return None
        oid, bad = _safe_int_id(ids[0])
        return None if (bad or oid is None or oid <= 0) else oid
    m = re.fullmatch(r"/site/poi/details/(\d+)/?", parsed_url.path or "", re.I)
    if m:
        oid, bad = _safe_int_id(m.group(1))
        return None if (bad or oid is None or oid <= 0) else oid
    return None


def _extract_ocm_raw_id(raw: Dict[str, Any]) -> Optional[int]:
    oid, bad = _safe_int_id(raw.get("ID"))
    if bad or oid is None or oid <= 0:
        return None
    return oid


def _claim_identity(claim: Dict[str, Any], fallback_record: Optional[Dict[str, Any]] = None) -> Tuple[str, str, Optional[float]]:
    cc = claim.get("charge_claim") if isinstance(claim.get("charge_claim"), dict) else {}
    source = _as_str(cc.get("source")) or _as_str(claim.get("source"))
    url = _norm_url(cc.get("url") or claim.get("source_url"))
    if isinstance(fallback_record, dict):
        source = source or _as_str(fallback_record.get("source"))
        url = url or _norm_url(fallback_record.get("source_url"))
    raw_price = claim.get("price_min")
    if raw_price is None and "price_min" in cc:
        raw_price = cc.get("price_min")
    return source, url, safe_finite_price(raw_price)


def evaluate_claim(claim: Any, *, record: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
    """Evaluate a single pricing claim under the unified fail-closed rules."""
    if not isinstance(claim, dict):
        return False, ["malformed_claim"]
    raw_cc = claim.get("charge_claim")
    if raw_cc is not None and not isinstance(raw_cc, dict):
        return False, ["malformed_charge_claim"]
    cc = raw_cc or {}

    raw_price = claim.get("price_min") if claim.get("price_min") is not None else cc.get("price_min")
    price = safe_finite_price(raw_price)
    if price is None:
        return False, ["invalid_price" if raw_price is not None else "unpriced"]
    if cc.get("price_min") is not None:
        cc_price = safe_finite_price(cc.get("price_min"))
        if cc_price is None or not math.isclose(cc_price, price, rel_tol=0.0, abs_tol=1e-12):
            return False, ["charge_claim_price_mismatch"]

    reasons: Set[str] = set()
    claim_type = _as_str(cc.get("type")).lower()
    if claim_type == "access_limited_free":
        reasons.add("access_limited_free")
    elif claim_type == "price_unknown":
        reasons.add("unpriced")

    source, url, _ = _claim_identity(claim, fallback_record=record)
    family = claim_source_family(source, url)

    rec_cc = record.get("charge_claim") if isinstance(record, dict) and isinstance(record.get("charge_claim"), dict) else {}
    record_matches_claim = isinstance(record, dict) and (
        claim is record
        or (
            _norm_text(_as_str(rec_cc.get("source")) or _as_str(record.get("source"))) == _norm_text(source)
            and _norm_url(rec_cc.get("url") or record.get("source_url")) == url
        )
    )
    if "pricing" in claim:
        _check_pricing_windows(claim.get("pricing"), reasons)
    elif record_matches_claim and "reference_eligible" not in claim and "pricing" in record:
        _check_pricing_windows(record.get("pricing"), reasons)
    if "tariff_details" in claim:
        _check_tariff_details(claim.get("tariff_details"), reasons)
    elif record_matches_claim and "reference_eligible" not in claim and "tariff_details" in record:
        _check_tariff_details(record.get("tariff_details"), reasons)

    if family == "endolla":
        reasons.add("endolla_conditional_tariff")
    elif family == "moraleja":
        reasons.add("access_limited_free")

    if "reference_eligible" in claim:
        pre_flag = claim.get("reference_eligible")
        pre_raw, bad_pre = _checked_list(claim.get("exclusion_reasons"))
        if not isinstance(pre_flag, bool) or bad_pre or any(not isinstance(r, str) for r in pre_raw):
            reasons.add("malformed_claim_eligibility")
            return False, sorted(reasons)
        return meet_eligibility(pre_flag, [r.strip() for r in pre_raw if r.strip()], not reasons, reasons)

    claim_raw = claim.get("raw") if isinstance(claim.get("raw"), dict) else {}
    record_raw = record.get("raw") if isinstance(record, dict) and isinstance(record.get("raw"), dict) else {}
    record_family = claim_source_family(record.get("source"), record.get("source_url")) if isinstance(record, dict) else "unknown"

    if family == "mapareve":
        if "ocpi_tariff_summary" in claim_raw:
            _validate_ocpi_summary_for_price(claim_raw.get("ocpi_tariff_summary"), price, reasons)
        elif record_family == "mapareve" and record_matches_claim and "ocpi_tariff_summary" in record_raw:
            _validate_ocpi_summary_for_price(record_raw.get("ocpi_tariff_summary"), price, reasons)
        elif record_family == "mapareve" and record_matches_claim and "evses" in record_raw:
            _validate_ocpi_summary_for_price(summarize_ocpi_location(record_raw), price, reasons)
        else:
            reasons.add("missing_structured_tariff_evidence")
    elif family == "osm":
        osm_url_ident = _extract_osm_url_identity(url)
        if any(k in claim_raw for k in ("fee", "charge", "fee:conditional", "charge:conditional")):
            claim_raw_ident = _extract_osm_raw_identity(claim_raw)
            if osm_url_ident is not None and claim_raw_ident is not None and osm_url_ident == claim_raw_ident:
                _validate_osm_raw_for_price(claim_raw, price, reasons)
            else:
                reasons.add("missing_structured_tariff_evidence")
        else:
            record_raw_ident = _extract_osm_raw_identity(record_raw)
            if (
                record_family == "osm"
                and osm_url_ident is not None
                and record_raw_ident is not None
                and osm_url_ident == record_raw_ident
            ):
                _validate_osm_raw_for_price(record_raw, price, reasons)
            else:
                reasons.add("missing_structured_tariff_evidence")
    elif family == "ocm":
        ocm_url_id = _extract_ocm_url_id(url)
        if "UsageCost" in claim_raw:
            claim_ocm_id = _extract_ocm_raw_id(claim_raw)
            if ocm_url_id is not None and claim_ocm_id is not None and ocm_url_id == claim_ocm_id:
                _validate_ocm_raw_for_price(claim_raw, price, reasons)
            else:
                reasons.add("missing_structured_tariff_evidence")
        else:
            record_ocm_id = _extract_ocm_raw_id(record_raw)
            if (
                record_family == "ocm"
                and ocm_url_id is not None
                and record_ocm_id is not None
                and ocm_url_id == record_ocm_id
            ):
                _validate_ocm_raw_for_price(record_raw, price, reasons)
            else:
                reasons.add("missing_structured_tariff_evidence")
    elif family == "valencia_opendata":
        if any(k in claim_raw for k in ("valencia_tariff_summary", "items")):
            _validate_valencia_raw_for_price(claim_raw, price, reasons)
        elif record_family == "valencia_opendata" and record_matches_claim:
            _validate_valencia_raw_for_price(record_raw, price, reasons)
        else:
            reasons.add("missing_structured_tariff_evidence")
    elif family == "canarias_te_recarga":
        has_detail = isinstance(claim.get("tariff_details"), dict) or (
            record_matches_claim and isinstance(record.get("tariff_details"), dict)
        )
        if not has_detail:
            basis = _as_str(
                claim_raw.get("tariff_basis")
                or (record_raw.get("tariff_basis") if record_family == "canarias_te_recarga" and record_matches_claim else "")
            )
            if basis in {"popup_hourly_price", "popup_conditional_gratis", "no_tariff_evidence"}:
                reasons.add(f"canarias_{basis}")

    return len(reasons) == 0, sorted(reasons)


def evaluate_record_tariff(record: Any) -> Dict[str, Any]:
    """Unified fail-closed tariff eligibility & winning-claim provenance evaluator."""
    if not isinstance(record, dict):
        return {
            "reference_eligible": False, "exclusion_reasons": ["malformed_record"], "price_min": None,
            "currency": None, "unit": None, "source": None, "source_url": None, "claim_type": None,
            "site_access_restrictions": ["malformed_record"],
        }

    site_restrictions = extract_site_access_restrictions(record)
    reasons: Set[str] = set(site_restrictions)

    raw_cc = record.get("charge_claim")
    if raw_cc is not None and not isinstance(raw_cc, dict):
        reasons.add("malformed_charge_claim")
        cc: Dict[str, Any] = {}
    else:
        cc = raw_cc or {}

    win_source = _as_str(cc.get("source")) or _as_str(record.get("source")) or None
    win_url = _norm_url(cc.get("url") or record.get("source_url")) or None
    win_claim_type = _as_str(cc.get("type")) or _as_str(record.get("price_claim_type")) or None

    raw_price = record.get("price_min")
    price = safe_finite_price(raw_price)
    if price is None:
        reasons.add("invalid_price" if raw_price is not None else "unpriced")
        _check_tariff_details(record.get("tariff_details"), reasons)
        _check_pricing_windows(record.get("pricing"), reasons)
        return {
            "reference_eligible": False, "exclusion_reasons": sorted(reasons), "price_min": None,
            "currency": None, "unit": None, "source": win_source, "source_url": win_url,
            "claim_type": win_claim_type, "site_access_restrictions": site_restrictions,
        }

    if cc.get("price_min") is not None:
        cc_price = safe_finite_price(cc.get("price_min"))
        if cc_price is None or not math.isclose(cc_price, price, rel_tol=0.0, abs_tol=1e-12):
            reasons.add("charge_claim_price_mismatch")

    claims_list, bad_claims = _checked_list(record.get("charge_price_claims"))
    matching_claims: List[Dict[str, Any]] = []
    if bad_claims:
        reasons.add("malformed_charge_price_claims")
    else:
        win_src_norm, win_url_norm = _norm_text(win_source), _norm_url(win_url)
        for item in claims_list:
            if not isinstance(item, dict):
                reasons.add("malformed_charge_price_claims")
                continue
            c_source, c_url, c_price = _claim_identity(item, fallback_record=record)
            if c_price is None or not math.isclose(c_price, price, rel_tol=0.0, abs_tol=1e-12):
                continue
            if (_norm_text(c_source) == win_src_norm) if win_src_norm else (c_url == win_url_norm):
                matching_claims.append(item)

    if matching_claims:
        v_elig, v_reasons = True, []
        for claim in matching_claims:
            c_elig, c_reasons = evaluate_claim(claim, record=record)
            v_elig, v_reasons = meet_eligibility(v_elig, v_reasons, c_elig, c_reasons)
        reasons.update(v_reasons)
    else:
        current: Dict[str, Any] = {"price_min": price, "source": win_source, "source_url": win_url, "charge_claim": cc}
        if "pricing" in record:
            current["pricing"] = record.get("pricing")
        if "tariff_details" in record:
            current["tariff_details"] = record.get("tariff_details")
        _, c_reasons = evaluate_claim(current, record=record)
        reasons.update(c_reasons)

    _check_pricing_windows(record.get("pricing"), reasons)
    _check_tariff_details(record.get("tariff_details"), reasons)
    if _as_str(cc.get("type")).lower() == "access_limited_free":
        reasons.add("access_limited_free")

    sorted_reasons = sorted(reasons)
    eligible = len(sorted_reasons) == 0
    non_eur = any(r.endswith("non_eur_currency") for r in reasons)
    non_kwh = any(r.endswith("non_kwh_unit") for r in reasons)
    currency = "EUR" if (eligible or not non_eur) else None
    unit = "kWh" if (eligible or (not non_eur and not non_kwh)) else None

    return {
        "reference_eligible": eligible,
        "exclusion_reasons": sorted_reasons,
        "price_min": price,
        "currency": currency,
        "unit": unit,
        "source": win_source,
        "source_url": win_url,
        "claim_type": win_claim_type,
        "site_access_restrictions": site_restrictions,
    }
