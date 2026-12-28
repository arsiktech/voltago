"""Structured, deterministic physical/operational site restriction extraction and merge.

Stdlib-only helper for station-level access and operational restrictions across
OpenStreetMap, MapaREVE (OCPI 2.2.1), OpenChargeMap, and Canarias te recarga.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Tuple


def _invert(groups: Dict[str, Tuple[str, ...]]) -> Dict[str, str]:
    return {tok: code for code, toks in groups.items() for tok in toks}


_ONLY = r"(?:solo|unicamente|nomes)"
_REQ = r"(?:requiere|necesita|requereix|cal)"
_EXCL_PRE = r"(?:uso\s+exclusivo|us\s+exclusiu|exclusiv[oa]s?|exclusius?)"
_TO = r"(?:para\s+|a\s+|per\s+a\s+)?"
_OF = r"(?:de\s+|para\s+|a\s+|per\s+a\s+)?"


def _excl(en: str, es_ca: str, extra: str = "") -> re.Pattern[str]:
    parts = [
        rf"(?:{en})\s+only",
        rf"(?:only|exclusively|restricted)\s+(?:for|to)\s+(?:{en})",
        rf"for\s+(?:{en})\s+only",
        rf"{_ONLY}\s+{_TO}(?:{es_ca})",
        rf"(?:{es_ca})\s+(?:unicamente|solamente)",
        rf"{_EXCL_PRE}\s+{_OF}(?:{es_ca})",
    ]
    if extra:
        parts.append(extra)
    return re.compile(r"\b(?:" + "|".join(parts) + r")\b")


RESTRICTION_CODES = frozenset({
    "private", "customers", "employees", "residents", "permit", "destination",
    "no_access", "key_required", "membership_required", "disabled_only",
    "motorcycles_only", "taxis_only", "non_operational", "restricted",
})
OCPI_IGNORED_PARKING_RESTRICTIONS = frozenset({"EV_ONLY", "EVONLY", "PLUGGED"})
OCPI_PARKING_RESTRICTION_CODES = _invert({
    "customers": ("CUSTOMERS", "CUSTOMER", "GUESTS"), "disabled_only": ("DISABLED", "HANDICAPPED"),
    "motorcycles_only": ("MOTORCYCLES", "MOTORCYCLE", "TWO_WHEELERS"), "employees": ("EMPLOYEES", "EMPLOYEE", "STAFF"),
    "residents": ("RESIDENTS", "RESIDENT"), "permit": ("PERMIT", "PERMIT_HOLDERS"), "private": ("PRIVATE",), "taxis_only": ("TAXIS", "TAXI"),
})
OCPI_NON_OPERATIONAL_STATUSES = frozenset({"REMOVED", "INOPERATIVE", "OUTOFORDER", "OUT_OF_ORDER", "PLANNED", "CLOSED"})
OCM_NON_OPERATIONAL_STATUS_IDS = frozenset({30, 100, 150, 200, 210})
_OCM_USAGE_ID_FALLBACK: Dict[int, Tuple[str, ...]] = {2: ("private", "restricted"), 3: ("private",), 4: ("membership_required",), 6: ("private", "customers", "employees")}
_OSM_ACCESS_KEYS = ("access", "access:charging_station", "motorcar", "vehicle", "parking", "parking:access", "access:parking")
_OSM_TEXT_KEYS = ("note", "note:es", "note:ca", "description", "description:es", "description:ca")
_OSM_ACCESS_CODES = _invert({
    "private": ("private",), "customers": ("customers", "customer", "guests", "visitors"),
    "employees": ("employees", "employee", "staff"), "residents": ("residents", "resident"),
    "permit": ("permit", "permit_holders"), "destination": ("destination",), "no_access": ("no",),
    "membership_required": ("members", "member"), "key_required": ("key", "key_required"),
    "restricted": ("restricted", "delivery", "forestry", "agricultural", "military", "emergency", "bus", "psv", "hgv"),
    "taxis_only": ("taxi", "taxis"), "disabled_only": ("disabled",),
    "non_operational": ("disused", "abandoned", "demolished", "out_of_order", "outoforder", "inoperative", "closed"),
})
_TRUTHY = frozenset({"yes", "true", "1", "charging_station"})
_OSM_LIFECYCLE = (
    ("disused", _TRUTHY), ("abandoned", _TRUTHY), ("demolished", _TRUTHY),
    ("disused:amenity", {"charging_station"}), ("abandoned:amenity", {"charging_station"}), ("demolished:amenity", {"charging_station"}),
    ("operational_status", {"closed", "out_of_order", "outoforder", "broken", "inoperative", "non_operational", "removed", "disused", "abandoned", "demolished", "planned", "under_construction"}),
)
_CLAUSE_SPLIT_RE = re.compile(r"[.;!?\n|]+|\b(?:pero|però|but|however|sin\s+embargo|aunque|excepto|except|salvo|tot\s+i\s+que)\b", re.I)
_PREFIX_SEP_RE = re.compile(r"[,:;—–]|\s+-\s+|\b(?:and|y|e|i)\b")
_NEGATION_RE = re.compile(r"(?:^|\b)(?:no|not|non|never|without|sin|sense|ningun[oa]?|cap|no\s+(?:es|son|esta|estan|cal|hace\s+falta|requiere|necesita|es\s+necesari[oa]|longer)|ya\s+no|ja\s+no)\b", re.I)
_PRIVATE_CAR_RE = re.compile(r"\b(?:private\s+(?:vehicles?|cars?|evs?|automobiles?)|(?:vehiculos?|vehicles?|coches?|cotxes?|turismos?)\s+(?:privad[oa]?s?|privats?|privades))\b", re.I)
_CUST = r"clientes?|huespedes?|alojados?|clients?|hostes?|allotjats?"
_EMPL = r"empleados?|personal|trabajadores?|empleats?|treballadors?"
_RESI = r"residentes?|vecinos?|inquilinos?|residents?|veins?"
_MEMB = r"socios?|abonados?|miembros?|socis?|abonats?|membres?"

_TEXT_PATTERNS: Tuple[Tuple[str, re.Pattern[str], bool], ...] = (
    ("private", re.compile(r"\b(?:privad[oa]s?|privats?|private(?:ly)?|propiedad\s+privada|propietat\s+privada|cerrad[oa]\s+al\s+publico|tancat\s+al\s+public)\b"), True),
    ("private", re.compile(r"\b(?:not\s+(?:open\s+to\s+(?:the\s+)?|for\s+)?public|no\s+public\s+access|no\s+(?:es\s+(?:de\s+uso\s+|un\s+(?:parking|aparcamiento|cargador)\s+)?|para\s+uso\s+)?public[oa]?|no\s+abiert[oa]\s+al\s+publico|no\s+obert\s+al\s+public)\b"), False),
    ("customers", _excl(r"(?:hotel\s+)?(?:customers?|guests?|patrons?|shoppers?|clients?)", _CUST), True),
    ("employees", _excl(r"employees?|staff|workers?|personnel", _EMPL), True),
    ("residents", _excl(r"residents?|tenants?", _RESI), True),
    ("permit", re.compile(rf"\b(?:permit\s+(?:holders?\s+)?(?:only|required)|(?:by\s+)?permit\s+only|authori[sz]ation\s+required|authori[sz]ed\s+(?:vehicles?|personnel|users?)\s+only|{_ONLY}\s+(?:vehiculos?\s+|vehicles?\s+|personal\s+)?(?:autorizados?|autoritzats?)|(?:solo|nomes)\s+(?:con|amb)\s+(?:permiso|permis|autorizacion|autoritzacio)|{_REQ}\s+(?:permiso|permis|autorizacion|autoritzacio)|(?:permiso|permis)\s+(?:requerido|necesario|requerit|obligatorio|obligatori)|(?:autorizacion|autoritzacio)\s+(?:previa|requerida|necesaria|obligatoria))\b"), True),
    ("key_required", re.compile(rf"\b(?:(?:access\s+|rfid\s+)?key\s+required|requires?\s+(?:an?\s+)?(?:access\s+|rfid\s+)?key|key\s+(?:at|from)\s+reception|locked\s+gate|(?:gate|access)\s+code\s+required|(?:{_REQ}|se\s+necesita|pedir|solicitar|demanar)\s+(?:llave|clau|tarjeta\s+de\s+acceso|codigo\s+de\s+acceso|targeta\s+d[' ]?acces|codi\s+d[' ]?acces)|(?:llave|clau)\s+(?:necesaria|necessaria|obligatoria|en\s+recepcion|a\s+recepcio)|barrera\s+(?:cerrada|tancada))\b"), True),
    ("membership_required", _excl(r"(?:club\s+)?members?|subscribers?", _MEMB, rf"membership\s+required|{_REQ}\s+(?:membresia|suscripcion|subscripcio|ser\s+socio|ser\s+soci)"), True),
    ("non_operational", re.compile(r"\b(?:out\s+of\s+(?:order|service)|inoperative|inoperativ[oa]?|inoperatiu|broken|averiad[oa]s?|avariat|avariada|(?:permanently|temporarily)\s+closed|cerrad[oa]\s+(?:permanentemente|temporalmente)|tancat\s+(?:permanentment|temporalment)|under\s+construction|en\s+construccion|en\s+construccio|en\s+obras|en\s+obres|fuera\s+de\s+servicio|fora\s+de\s+servei|decommissioned|desmantelad[oa]|retirad[oa]|retirat|disused)\b"), True),
    ("non_operational", re.compile(r"\b(?:not\s+operational|non[\s-]+operational|no\s+operativ[oa]?|no\s+operatiu|no\s+funciona)\b"), False),
    ("restricted", re.compile(rf"\b(?:restricted\s+(?:access|parking|use|area|site)|access\s+restricted|(?:acceso|uso|parking|aparcamiento)\s+restringid[oa]|(?:acces|us|aparcament)\s+restringit|(?:uso\s+exclusivo|us\s+exclusiu)(?!\s+{_OF}(?:{_CUST}|{_EMPL}|{_RESI}|{_MEMB}|(?:vehiculos?|vehicles?|coches?|cotxes?)\s+electric[oa]?s?|ve\b|ev\b|recarga|carga|carrega)))\b"), True),
)

# Word boundaries prevent "Unrestricted", "Public - Unrestricted", and "Public - Notice Required" matches.
_OCM_TITLE_PATTERNS = tuple((c, re.compile(p)) for c, p in (
    ("private", r"\bprivate(?:ly)?\b"), ("restricted", r"\brestricted\b"),
    ("permit", r"\b(?:permit|authori[sz]ed\s+only|authori[sz]ation\s+required)\b"),
    ("customers", r"\b(?:customers?|visitors?|guests?|patrons?)\b"), ("employees", r"\b(?:staff|employees?|personnel)\b"),
    ("residents", r"\bresidents?\b"), ("membership_required", r"\b(?:membership\s+required|members?\s+only)\b"),
    ("key_required", r"\b(?:access\s+key\s+required|key\s+required)\b"),
))
_OCM_NON_OP_TITLE_RE = re.compile(r"\b(?:not\s+operational|non[\s-]+operational|temporarily\s+unavailable|planned\s+for\s+future|removed|decommissioned|out\s+of\s+(?:order|service)|inoperative)\b")


def _fold(v: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", v.casefold()) if not unicodedata.combining(c))


def _clean(v: Any, limit: int = 240) -> str:
    return re.sub(r"\s+", " ", v).strip()[:limit] if isinstance(v, str) else ""


def _norm_code(v: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", _fold(v)).strip("_") if isinstance(v, str) else ""


def _field_prio(f: str) -> int:
    return 3 if not f else 2 if f.startswith(("tags.note", "tags.description", "detail.description", "text")) else 1 if f == "detail.access" else 0


def _make(code: Any, *, source: Any = "", source_url: Any = "", field: Any = "", evidence: Any = "", scope: Any = "site") -> Optional[Dict[str, str]]:
    if not (norm := _norm_code(code)):
        return None
    s = "partial" if isinstance(scope, str) and scope.strip().casefold() == "partial" else "site"
    return {"code": norm, "scope": s, "source": _clean(source, 160), "source_url": _clean(source_url, 512), "field": _clean(field, 80), "evidence": _clean(evidence, 240)}


def _collector(source: Any, source_url: Any):
    out: List[Dict[str, str]] = []

    def add(code: Any, field: Any, evidence: Any, scope: Any = "site") -> None:
        if entry := _make(code, source=source, source_url=source_url, field=field, evidence=evidence, scope=scope):
            out.append(entry)

    return out, add


def normalize_site_restriction(entry: Any) -> Optional[Dict[str, str]]:
    """Normalize one restriction dict; return None on malformed input."""
    return _make(entry.get("code"), source=entry.get("source"), source_url=entry.get("source_url"), field=entry.get("field"), evidence=entry.get("evidence"), scope=entry.get("scope")) if isinstance(entry, dict) else None


def merge_site_restrictions(*inputs: Any) -> List[Dict[str, str]]:
    """Order-independent, deduplicated, monotonic union of restrictions."""
    best: Dict[Tuple[str, str, str], Dict[str, str]] = {}
    rank = lambda e: (0 if e["scope"] == "site" else 1, _field_prio(e["field"]), e["field"], e["evidence"])

    def ingest(raw: Any) -> None:
        if (norm := normalize_site_restriction(raw)) is not None:
            key = (norm["code"], norm["source"], norm["source_url"])
            if key not in best or rank(norm) < rank(best[key]):
                best[key] = norm

    for item in inputs:
        if isinstance(item, dict):
            ingest(item)
        elif isinstance(item, (list, tuple, set, frozenset)):
            for el in item:
                ingest(el)
    return sorted(best.values(), key=lambda e: (e["code"], 0 if e["scope"] == "site" else 1, e["source"], e["source_url"], e["field"], e["evidence"]))


def exclude_restriction_urls(restrictions: Any, excluded_urls: Iterable[Any]) -> List[Dict[str, str]]:
    """Return normalized restrictions excluding entries provenanced to excluded_urls."""
    blocked = {u.strip().rstrip("/") for u in excluded_urls if isinstance(u, str) and u.strip()}
    norm = merge_site_restrictions(restrictions)
    return [e for e in norm if e["source_url"].rstrip("/") not in blocked] if blocked else norm


def _is_negated(clause: str, start: int) -> bool:
    prefix = clause[:start]
    if not prefix.strip():
        return False
    seps = list(_PREFIX_SEP_RE.finditer(prefix))
    if seps and not re.match(r"^\s*(?:ni|nor)\b", tail := prefix[seps[-1].end():]):
        prefix = tail
    return bool(_NEGATION_RE.search(prefix[-40:]))


def extract_text_site_restrictions(text: Any, *, source: str = "", source_url: str = "", field: str = "text") -> List[Dict[str, str]]:
    """Extract ES/CA/EN physical/operational restrictions from free text."""
    if not (raw := _clean(text, 2000)):
        return []
    out, add = _collector(source, source_url)
    for clause in _CLAUSE_SPLIT_RE.split(_fold(raw)):
        if not (clause := clause.strip()):
            continue
        no_car = _PRIVATE_CAR_RE.sub(" ", clause)
        for code, pat, check_neg in _TEXT_PATTERNS:
            target = no_car if code == "private" else clause
            for m in pat.finditer(target):
                if not (check_neg and _is_negated(target, m.start())):
                    add(code, field, raw)
                    break
    return merge_site_restrictions(out)


def extract_osm_site_restrictions(tags: Any, *, source: str = "OpenStreetMap public tags", source_url: str = "") -> List[Dict[str, str]]:
    """Extract normalized site restrictions from OpenStreetMap element tags."""
    if not isinstance(tags, dict):
        return []
    out, add = _collector(source, source_url)
    for key in _OSM_ACCESS_KEYS:
        if isinstance(val := tags.get(key), str) and val.strip():
            for tok in val.split(";"):
                if code := _OSM_ACCESS_CODES.get(_norm_code(tok)):
                    add(code, f"tags.{key}", f"{key}={val.strip()}")
    for key, allowed in _OSM_LIFECYCLE:
        if isinstance(val := tags.get(key), str) and _norm_code(val) in allowed:
            add("non_operational", f"tags.{key}", f"{key}={val.strip()}")
    for key in _OSM_TEXT_KEYS:
        if isinstance(val := tags.get(key), str) and val.strip():
            out.extend(extract_text_site_restrictions(val, source=source, source_url=source_url, field=f"tags.{key}"))
    return merge_site_restrictions(out)


def _norm_ocpi(v: Any) -> str:
    return re.sub(r"[\s-]+", "_", v.strip().upper()) if isinstance(v, str) else ""


def _ocpi_tokens(v: Any) -> List[str]:
    items: Iterable[Any] = [v] if isinstance(v, str) else v if isinstance(v, (list, tuple, set)) else ()
    return [tok for x in items if (tok := _norm_ocpi(x))]


def extract_mapareve_site_restrictions(row: Any, *, source: str = "MapaREVE public OCPI snapshot", source_url: str = "") -> List[Dict[str, str]]:
    """Extract OCPI 2.2.1 parking restrictions and non-operational statuses."""
    if not isinstance(row, dict):
        return []
    out, add = _collector(source, source_url)
    if (st := _norm_ocpi(row.get("status"))) in OCPI_NON_OPERATIONAL_STATUSES:
        add("non_operational", "location.status", f"location status={st}")
    for tok in _ocpi_tokens(row.get("parking_restrictions")):
        if tok not in OCPI_IGNORED_PARKING_RESTRICTIONS and (code := OCPI_PARKING_RESTRICTION_CODES.get(tok)):
            add(code, "location.parking_restrictions", f"location parking_restrictions={tok}")
    evses = [e for e in row.get("evses") if isinstance(e, dict)] if isinstance(row.get("evses"), list) else []
    if not (total := len(evses)):
        return merge_site_restrictions(out)

    non_op_counts: Dict[str, int] = {}
    r_counts: Dict[str, int] = {}
    r_tokens: Dict[str, set[str]] = {}
    for evse in evses:
        if (st := _norm_ocpi(evse.get("status"))) in OCPI_NON_OPERATIONAL_STATUSES:
            non_op_counts[st] = non_op_counts.get(st, 0) + 1
        seen: set[str] = set()
        for tok in _ocpi_tokens(evse.get("parking_restrictions")):
            if tok not in OCPI_IGNORED_PARKING_RESTRICTIONS and (code := OCPI_PARKING_RESTRICTION_CODES.get(tok)):
                seen.add(code)
                r_tokens.setdefault(code, set()).add(tok)
        for code in seen:
            r_counts[code] = r_counts.get(code, 0) + 1

    if non_op := sum(non_op_counts.values()):
        scope, pre = ("site", f"All {total}") if non_op == total else ("partial", f"{non_op}/{total}")
        add("non_operational", "evses.status", f"{pre} EVSEs non-operational ({', '.join(f'{n} {k}' for k, n in sorted(non_op_counts.items()))})", scope)
    for code, count in sorted(r_counts.items()):
        scope, pre = ("site", f"All {total}") if count == total else ("partial", f"{count}/{total}")
        add(code, "evses.parking_restrictions", f"{pre} EVSEs parking_restrictions={', '.join(sorted(r_tokens[code]))}", scope)
    return merge_site_restrictions(out)


def _int_id(v: Any) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        s = v.strip()
        if s.isascii() and s.isdigit():
            try:
                return int(s)
            except ValueError:
                return None
    return None


def extract_ocm_site_restrictions(poi: Any, *, source: str = "OpenChargeMap public snapshot", source_url: str = "") -> List[Dict[str, str]]:
    """Extract normalized site restrictions from an OpenChargeMap POI or raw dict."""
    if not isinstance(poi, dict):
        return []
    out, add = _collector(source, source_url)
    u_raw = poi.get("UsageType")
    usage = u_raw if isinstance(u_raw, dict) else {}
    title = _clean(usage.get("Title") if isinstance(u_raw, dict) else u_raw)
    for key, raw_key, code in (("IsAccessKeyRequired", "UsageTypeIsAccessKeyRequired", "key_required"), ("IsMembershipRequired", "UsageTypeIsMembershipRequired", "membership_required")):
        if usage.get(key) is True or poi.get(raw_key) is True:
            add(code, f"UsageType.{key}", title or f"UsageType.{key}=true")
    if title:
        folded = _fold(title)
        for code, pat in _OCM_TITLE_PATTERNS:
            if (m := pat.search(folded)) and not _is_negated(folded, m.start()):
                add(code, "UsageType.Title", title)
    else:
        uid = _int_id(poi.get("UsageTypeID") if "UsageTypeID" in poi else usage.get("ID"))
        for code in _OCM_USAGE_ID_FALLBACK.get(uid or -1, ()):
            add(code, "UsageTypeID", f"UsageTypeID={uid}")

    status = poi.get("StatusType") if isinstance(poi.get("StatusType"), dict) else {}
    sid = _int_id(poi.get("StatusTypeID") if "StatusTypeID" in poi else status.get("ID"))
    stitle = _clean(status.get("Title") or poi.get("StatusTypeTitle"))
    is_op = status.get("IsOperational") if "IsOperational" in status else poi.get("StatusTypeIsOperational")
    if sid in OCM_NON_OPERATIONAL_STATUS_IDS:
        add("non_operational", "StatusTypeID", f"StatusTypeID={sid}" + (f" ({stitle})" if stitle else ""))
    elif is_op is False:
        add("non_operational", "StatusType.IsOperational", stitle or "StatusType.IsOperational=false")
    elif is_op is not True and stitle and _OCM_NON_OP_TITLE_RE.search(_fold(stitle)):
        add("non_operational", "StatusType.Title", stitle)
    return merge_site_restrictions(out)


def extract_canarias_site_restrictions(detail: Any, *, source: str = "Canarias te recarga public map", source_url: str = "") -> List[Dict[str, str]]:
    """Extract normalized site restrictions from a parsed Canarias detail dict."""
    if not isinstance(detail, dict):
        return []
    url = _clean(source_url or detail.get("canonical_url") or detail.get("source_url"), 512)
    out: List[Dict[str, str]] = []
    for key in ("access", "description"):
        if isinstance(text := detail.get(key), str) and text.strip():
            out.extend(extract_text_site_restrictions(text, source=source, source_url=url, field=f"detail.{key}"))
    return merge_site_restrictions(out)
