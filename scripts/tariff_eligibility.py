"""Decide whether the selected charging price is an unconditional EUR/kWh reference.

Selection stays in ingestion. Carry the small source fields needed to verify a
quote when a different listing wins the station identity. Only exclusions are
cumulative. A previous positive decision is never an input to a new decision.
"""
from __future__ import annotations

import math
import re
from urllib.parse import parse_qsl, urlsplit

OSM = "OpenStreetMap public tags"
OCM = "OpenChargeMap public snapshot"
CANARIAS = "Canarias te recarga public map"
REVE = "MapaREVE public OCPI snapshot"
VALENCIA = "València OpenData"
MOVEM = "Red MOVEM official public-price regulation"
RED_MOVEM_TARIFF_URL = "https://www.dip-badajoz.es/toolsphp/descarga.php?fr=6&id=bop_2024-07-08000000_firmado.pdf"


def mapping(value):
    return value if isinstance(value, dict) else {}


def array(value):
    return value if isinstance(value, list) else []


def safe_finite_price(value) -> float | None:
    if isinstance(value, str):
        value = value.strip().replace(",", ".")
        if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
            return None
    elif type(value) not in (int, float):
        return None
    try:
        price = float(value)
    except (ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price >= 0 else None


def eur_per_kwh(text):
    """Match the entire structured price field, including both currency and unit."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(
        r"(?:(€|EUR)\s*)?([0-9]+(?:[.,][0-9]+)?|[.,][0-9]+)(?:\s*(€|EUR))?\s*(?:/|per\s+|por\s+)\s*kWh",
        text.strip(), re.I)
    if not match or bool(match[1]) == bool(match[3]):
        return None
    return safe_finite_price(match[2])


def _tokens(value):
    if value is None:
        return set()
    parts = value if isinstance(value, list) else [value]
    return {token.strip().upper() for part in parts for token in str(part).split(";") if token.strip()}


def _reasons(values):
    if not isinstance(values, list) or not all(isinstance(s, str) and s for s in values):
        return {"malformed_evidence"}
    return set(values)


def access_restrictions(fields: dict) -> set[str]:
    """Collect independent signals before adapters flatten provider-specific fields."""
    if not isinstance(fields, dict):
        return {"malformed_evidence"}
    reasons = set()
    conditional = fields.get("access:conditional", "")
    if not isinstance(conditional, str):
        reasons.add("malformed_evidence")
    elif conditional:
        reasons.add("restricted_access")
    for key in ("access", "access:charging_station", "access_type", "access_restriction",
                "access_restrictions", "parking_restrictions"):
        value = fields.get(key)
        if value is None:
            continue
        parts = value if isinstance(value, list) else [value]
        if not all(isinstance(part, str) for part in parts):
            reasons.add("malformed_evidence")
            parts = [part for part in parts if isinstance(part, str)]
        if key == "parking_restrictions":
            if _tokens(parts) - {"EV_ONLY", "PLUGGED"}:
                reasons.add("restricted_parking")
        elif _tokens(parts) - {"PUBLIC", "YES", "PERMISSIVE", "DESIGNATED"}:
            reasons.add("restricted_access")
    for key in ("propiedad", "ownership_code"):
        value = fields.get(key)
        if value is not None and type(value) not in (int, str):
            reasons.add("malformed_evidence")
        elif str(value).strip() == "2":
            reasons.add("private_ownership")
    for field, unrestricted in (("UsageType", "1"), ("StatusType", "50")):
        value = fields.get(field)
        # The Spanish adapter stores the usage title, the global one the object.
        if value is not None and not isinstance(value, dict) and not (field == "UsageType" and isinstance(value, str)):
            reasons.add("malformed_evidence")
        nested = mapping(value)
        for value in (fields.get(field + "ID"), nested.get("ID")):
            if value is not None and str(value).strip() != unrestricted:
                reasons.add("restricted_usage" if field == "UsageType" else "unavailable_status")
    for obj in (fields, mapping(fields.get("StatusType"))):
        if obj.get("IsOperational") is not None and obj["IsOperational"] is not True:
            reasons.add("not_operational")
    evses = fields.get("evses", [])
    if not isinstance(evses, list) or not all(isinstance(evse, dict) for evse in evses):
        reasons.add("malformed_evidence")
    return reasons


def site_restrictions(record):
    reasons = _reasons(record.get("site_access_restrictions", []))
    raw = record.get("raw", {})
    reasons.update(access_restrictions(raw))
    for evse in array(mapping(raw).get("evses")):
        reasons.update(access_restrictions(evse))
    access = mapping(record.get("access"))
    if (access.get("level") in ("restricted", "customer") or record.get("price_claim_type") == "access_limited_free"
            or mapping(record.get("parking")).get("ownership") == "private"):
        reasons.add("restricted_access")
    if record.get("source_reported_unavailable"):
        reasons.add("unavailable_status")
    saved = record.get("charge_price_claims", [])
    if not isinstance(saved, list) or not all(isinstance(c, dict) for c in saved):
        reasons.add("malformed_evidence")
    else:
        for claim in saved:
            reasons.update(access_restrictions(claim.get("raw", {})))
    # An unpriced contribution has no numeric claim to carry its exclusion.
    if record.get("price_min") is None and components(record.get("tariff_details", {})) is None:
        reasons.add("malformed_evidence")
    return reasons


def valencia_tariff_summary(sockets):
    prices = set()
    conditions = unavailable = invalid = False
    for socket in sockets:
        price = eur_per_kwh(socket.get("precio__iv"))
        if price is None:
            invalid = True
        else:
            prices.add(price)
        observation = socket.get("observacio")
        observation = "" if observation is None else str(observation).strip().casefold()
        if observation == "no disponible":
            unavailable = True
        elif observation not in ("", "disponible"):
            conditions = True
    return {"socket_count": len(sockets), "energy_prices": sorted(prices), "invalid_price": invalid,
            "has_conditions": conditions, "unavailable": unavailable}


def ocpi_summary(row):
    types = _tokens(row.get("tariff_types"))
    for evse in array(row.get("evses")):
        types.update(_tokens(mapping(evse).get("tariff_types")))
    # Older summaries discarded price bounds, validity windows and billing terms.
    return {"schema_version": 2, "energy_prices": [], "has_non_eur_currency": False, "has_restrictions": False,
            "has_additional_cost": False, "tariff_types": sorted(types), "malformed": False}


def _ocpi_amount(value):
    # REVE billing bounds and VAT use decimal points even when a displayed quote is localized.
    if isinstance(value, str) and "," in value:
        return None
    return safe_finite_price(value)


def _ocpi_term_flags(fields):
    flags = set()
    for key in ("start_date_time", "end_date_time"):
        value = fields.get(key)
        if value is not None and not isinstance(value, str):
            flags.add("malformed")
        elif value:
            flags.add("has_restrictions")
    for key in ("min_price", "max_price"):
        bound = fields.get(key)
        if bound is None:
            continue
        if key == "max_price":
            flags.add("has_restrictions")  # Even a zero cap modifies the energy tariff.
        if not isinstance(bound, dict) or not bound or set(bound) - {"excl_vat", "incl_vat"}:
            flags.add("malformed")
            continue
        for value in bound.values():
            amount = _ocpi_amount(value)
            if amount is None:
                flags.add("malformed")
            elif amount > 0:
                flags.add("has_additional_cost")
    if fields.get("vat") is not None:
        vat = _ocpi_amount(fields["vat"])
        if vat is None or vat > 100:
            flags.add("malformed")
    step = fields.get("step_size", 1)
    if type(step) is not int or step <= 0 or safe_finite_price(step) is None:
        flags.add("malformed")
    return flags


def ocpi_energy_prices(connector, summary=None):
    """Visit each component once for both the existing minimum and the complete evidence."""
    if summary is None:
        summary = ocpi_summary({})
    prices = []
    types = set(summary["tariff_types"]) | _tokens(mapping(connector).get("tariff_types"))
    for wrapper in array(mapping(connector).get("tariffs")):
        tariff = mapping(mapping(wrapper).get("tariff"))
        if tariff.get("currency") != "EUR" or mapping(wrapper).get("currency", "EUR") != "EUR":
            summary["has_non_eur_currency"] = True
        elements = tariff.get("elements")
        if isinstance(elements, dict):
            elements = [elements]
        if not array(elements):
            summary["malformed"] = True
        for obj in (mapping(wrapper), tariff):
            for flag in _ocpi_term_flags(obj):
                summary[flag] = True
            types.update(_tokens(obj.get("type")))
            types.update(_tokens(obj.get("tariff_types")))
            if obj.get("restrictions"):
                summary["has_restrictions"] = True
        for element in array(elements):
            element = mapping(element)
            if element.get("restrictions"):
                summary["has_restrictions"] = True
            components = array(element.get("price_components"))
            if not components:
                summary["malformed"] = True
            for component in components:
                component = mapping(component)
                for flag in _ocpi_term_flags(component):
                    summary[flag] = True
                kind = str(component.get("type") or "").upper()
                price = safe_finite_price(component.get("price"))
                if price is None or kind not in ("ENERGY", "FLAT", "TIME", "PARKING_TIME"):
                    summary["malformed"] = True
                elif kind == "ENERGY":
                    prices.append(price)
                elif price > 0:
                    summary["has_additional_cost"] = True
    if not prices:
        summary["malformed"] = True
    summary["tariff_types"] = sorted(types)
    return prices


def _summary_reasons(raw, field, price):
    summary = mapping(raw.get(field))
    if not summary:
        return {"missing_" + field}
    reasons = set()
    prices = array(summary.get("energy_prices"))
    if not prices or any(safe_finite_price(value) != price for value in prices):
        reasons.add("ambiguous_energy_price")
    if field == "ocpi_tariff_summary":
        if summary.get("schema_version") != 2:
            reasons.add("missing_ocpi_tariff_terms")
        reasons.update(_ocpi_term_flags(summary))
        flags = ("has_non_eur_currency", "has_restrictions", "has_additional_cost", "malformed")
        types = summary.get("tariff_types")
        if not isinstance(types, list) or any(t != "AD_HOC_PAYMENT" for t in types):
            reasons.add("restricted_tariff_type")
    else:
        flags = ("invalid_price", "has_conditions", "unavailable")
        if type(summary.get("socket_count")) is not int or summary["socket_count"] <= 0:
            reasons.add("missing_sockets")
    reasons.update(flag for flag in flags if summary.get(flag) is not False)
    return reasons


def url_identity(source, url):
    if not isinstance(url, str) or not url or re.search(r"[\s\\\x00-\x1f]", url):
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if not host or parsed.scheme not in ("http", "https") or parsed.netloc.lower() != host or parsed.fragment:
            return None
    except ValueError:
        return None
    path = parsed.path.removesuffix("/")
    if source == OSM:
        match = re.fullmatch(r"/(node|way|relation)/([1-9][0-9]*)", path)
        if host in ("openstreetmap.org", "www.openstreetmap.org") and match and not parsed.query:
            return match.groups()
        return None
    if source == OCM:
        if host not in ("openchargemap.io", "www.openchargemap.io", "map.openchargemap.io",
                        "openchargemap.org", "www.openchargemap.org", "map.openchargemap.org"):
            return None
        ids = [v for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k.lower() == "id"]
        if path:
            match = re.fullmatch(r"/site/poi/details/([1-9][0-9]*)", path)
            if not match:
                return None
            ids.append(match[1])
        return ids[0] if len(ids) == 1 and re.fullmatch(r"[1-9][0-9]*", ids[0]) else None
    if source == CANARIAS and host != "canariasterecarga.com":
        return None
    if source == REVE and host not in ("mapareve.es", "www.mapareve.es"):
        return None
    if source == VALENCIA and host != "geoportal.valencia.es":
        return None
    return host, path, parsed.query


def claim_key(row):
    claim = mapping(row.get("charge_claim"))
    source = str(claim.get("source") or row.get("source") or "")
    url = str(claim.get("url") or row.get("source_url") or "")
    return source, url_identity(source, url) or url.rstrip("/"), safe_finite_price(row.get("price_min"))


def components(tariff):
    if not isinstance(tariff, dict) or not isinstance(tariff.get("conditions", []), list):
        return None
    values = tariff.get("components", [])
    if not isinstance(values, list) or not all(isinstance(c, dict) and isinstance(c.get("type"), str) for c in values):
        return None
    return values


def _detail_reasons(details, price, source, identity):
    parts = components(details)
    if parts is None:
        return {"malformed_tariff_details"}
    reasons = set()
    if details.get("conditions") or details.get("unconditional_free") is False and price == 0:
        reasons.add("conditional_tariff")
    if "source_url" in details and url_identity(source, details["source_url"]) != identity:
        reasons.add("unmatched_tariff_details")
    for field in ("hour_eur", "minimum_eur"):
        if details.get(field) is not None and safe_finite_price(details[field]) != 0:
            reasons.add("additional_cost")
    if details.get("energy_eur_per_kwh") is not None and safe_finite_price(details["energy_eur_per_kwh"]) != price:
        reasons.add("ambiguous_energy_price")
    for component in parts:
        kind, value = component["type"], safe_finite_price(component.get("price"))
        if component.get("currency", "EUR") != "EUR" or value is None:
            reasons.add("malformed_tariff_details")
        elif kind == "ENERGY":
            if value != price or component.get("unit", "kWh") != "kWh":
                reasons.add("ambiguous_energy_price")
        elif kind not in ("TIME", "MINIMUM", "FLAT", "PARKING_TIME") or value > 0:
            reasons.add("additional_cost")
    if source == CANARIAS and not any(c["type"] == "ENERGY" for c in parts):
        reasons.add("missing_energy_price")
    return reasons


def _osm_identity(raw):
    number = raw.get("osm_id")
    if type(number) is int and number > 0 and raw.get("osm_type") in ("node", "way", "relation"):
        return raw["osm_type"], str(number)
    return None


def _movem_power_allowed(value):
    power = safe_finite_price(value)
    return power is not None and 0 < power <= 22


def restrict_movem_power(candidates, contributors):
    """Keep contrary power evidence even when another inventory supplies the station hardware."""
    for candidate in candidates:
        if candidate["source"] != MOVEM:
            continue
        powers = (row["max_power_kw"] for row in contributors if isinstance(row, dict) and "max_power_kw" in row)
        if any(not _movem_power_allowed(power) for power in powers):
            candidate["reasons"] = sorted(set(candidate.get("reasons", [])) | {"unverified_regulation"})


def _source_reasons(row, source, identity, price):
    raw = mapping(row.get("raw"))
    if source == "Endolla official conditional tariff":
        return {"conditional_tariff"}
    if source not in _EVIDENCE:
        return {"unsupported_tariff"}
    if source == MOVEM:
        if (identity == url_identity(MOVEM, RED_MOVEM_TARIFF_URL) and price == .25
                and raw.get("red_movem_tariff_match") is True and _movem_power_allowed(row.get("max_power_kw"))
                and _osm_identity(raw) and (row.get("source") == MOVEM or
                    (row.get("source") == OSM and url_identity(OSM, row.get("source_url")) == _osm_identity(raw)))):
            return set()
        return {"unverified_regulation"}
    if row.get("source") != source or url_identity(source, row.get("source_url")) != identity:
        return {"unmatched_claim"}
    if source == OSM:
        if _osm_identity(raw) != identity:
            return {"unmatched_claim"}
        if raw.get("fee:conditional") or raw.get("charge:conditional") or raw.get("access:conditional"):
            return {"conditional_tariff"}
        fee = str(raw.get("fee", "")).strip().lower()
        charge = raw.get("charge")
        if fee in ("no", "0", "free") and price == 0 and charge in (None, ""):
            return set()
        if (fee in ("no", "0", "free") and price != 0) or (fee == "yes" and not price):
            return {"contradictory_fee"}
        if eur_per_kwh(charge) == price:
            return set()
    elif source == OCM:
        if type(raw.get("ID")) is not int or str(raw["ID"]) != identity:
            return {"unmatched_claim"}
        cost = raw.get("UsageCost")
        if eur_per_kwh(cost) == price or (price == 0 and str(cost).strip().lower() in ("free", "gratis", "gratuito", "gratuita")):
            return set()
    elif source == REVE:
        return _summary_reasons(raw, "ocpi_tariff_summary", price)
    elif source == VALENCIA:
        return _summary_reasons(raw, "valencia_tariff_summary", price)
    elif source == CANARIAS:
        if raw.get("detail_url") and url_identity(source, raw["detail_url"]) != identity:
            return {"unmatched_claim"}
        if "tariff_details" in row:
            return set()  # Checked below for all sources, including projected quotes.
        basis = raw.get("tariff_basis")
        if basis == "popup_kwh_price" and eur_per_kwh(raw.get("marker_badge")) == price:
            return set()
        if basis == "popup_badge_gratis" and price == 0:
            return set()
    return {"unverified_energy_price"}


def quote_reasons(row):
    """Check one quote against its own source evidence, never the connector inventory."""
    claim = mapping(row.get("charge_claim"))
    source = claim.get("source")
    identity = url_identity(source, claim.get("url"))
    price = safe_finite_price(row.get("price_min"))
    reasons = _reasons(row.get("reasons", []))
    if row.get("reference_eligible") is False and not reasons:
        reasons.add("excluded_claim")
    if not identity or not isinstance(source, str) or price is None or safe_finite_price(claim.get("price_min")) != price:
        return reasons | {"unmatched_claim"}
    reasons.update(_source_reasons(row, source, identity, price))
    if "tariff_details" in row:
        reasons.update(_detail_reasons(row["tariff_details"], price, source, identity))
    return reasons


def quote_inputs(record):
    """Use live evidence first. Only an exact saved quote can supply a foreign listing's raw."""
    saved = [c for c in array(record.get("charge_price_claims")) if isinstance(c, dict)]
    current = record
    if saved:
        key = claim_key(record)
        match = next((c for c in saved if claim_key(c) == key), None)
        if record.get("source") == key[0]:
            # A new projection replaces this listing's old price. Existing
            # alternatives on an unchanged projection still feed conflict checks.
            if not match:
                saved = [c for c in saved if claim_key(c)[:2] != key[:2]]
        elif match and not (key[0] == MOVEM and record.get("source") == OSM):
            current = {**match, "charge_claim": record.get("charge_claim"), "price_min": record.get("price_min")}
            if "tariff_details" in record:
                current["tariff_details"] = record["tariff_details"]
    yield current
    yield from saved


# Save just enough structured data to recheck the selected source after either merge.
_EVIDENCE = {
    OSM: ("osm_type", "osm_id", "fee", "charge", "fee:conditional", "charge:conditional", "access:conditional"),
    OCM: ("ID", "UsageCost"),
    MOVEM: ("osm_type", "osm_id", "red_movem_tariff_match"),
    CANARIAS: ("detail_url", "tariff_basis", "marker_badge"),
    VALENCIA: ("valencia_tariff_summary",),
    REVE: ("ocpi_tariff_summary",),
}


def preserve_evidence(candidate, tariff):
    raw = mapping(candidate.get("raw"))
    source = tariff["source"]
    kept = {key: raw[key] for key in _EVIDENCE.get(source, ()) if key in raw}
    if kept:
        tariff["raw"] = kept
    if source == MOVEM:
        tariff["max_power_kw"] = candidate.get("max_power_kw")
    if "tariff_details" in candidate:
        tariff["tariff_details"] = candidate["tariff_details"]
    reasons = quote_reasons(candidate)
    if reasons:
        tariff["reasons"] = sorted(reasons)


def evaluate_record_tariff(record: dict) -> dict:
    record = mapping(record)
    claim = mapping(record.get("charge_claim"))
    price = safe_finite_price(record.get("price_min"))
    reasons = site_restrictions(record)
    # A foreign primary retains its own station power. The matched quote below
    # must independently prove that its original inventory also meets the cap.
    if claim.get("source") == MOVEM and not _movem_power_allowed(record.get("max_power_kw")):
        reasons.add("unverified_regulation")
    if price is None:
        reasons.add("missing_price")
    else:
        # The projection must prove itself. Other equal-price claims can only
        # restrict it, even when two providers quote the same amount.
        for row in quote_inputs(record):
            if safe_finite_price(row.get("price_min")) == price:
                reasons.update(quote_reasons(row))
    return {"source": claim.get("source"), "url": claim.get("url"), "price_min": price,
            "reference_eligible": not reasons, "reasons": sorted(reasons)}


def resolve(record, contributors=()):
    restrictions = site_restrictions(record)
    for row in contributors:
        restrictions.update(site_restrictions(row))
    record["site_access_restrictions"] = sorted(restrictions)
    record["resolved_tariff"] = evaluate_record_tariff(record)
