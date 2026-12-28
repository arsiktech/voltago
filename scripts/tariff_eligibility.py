"""Spain catalogue tariff evidence for public reference prices.

The station's price_min is the existing discovery/ranking projection. A resolved
tariff binds that selection to the price source (which may not own the hardware).
Only reference_prices supplies unconditional, paid EUR/kWh observations.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable, Iterator, Literal, NotRequired, TypedDict


class EnergyRate(TypedDict):
    eur_per_kwh: float | None
    current: Literal["ac", "dc"] | None
    eligibility: Literal["eligible", "conditional", "invalid", "capped"]
    restrictions: dict
    evse_id: NotRequired[str | None]
    connector_id: NotRequired[str | None]
    tariff_id: NotRequired[str | None]


class ResolvedTariff(TypedDict):
    source: str
    source_url: str | None
    fetched_at: str | None
    price_min: float
    rates: list[EnergyRate]


# Accept a complete quote, not the first decimal near a unit. OSM/OCM prose
# beyond a quote is not evidence that the amount is available to everyone.
_AMOUNT = r"[0-9]+(?:[.,][0-9]+)?"
_QUOTE = re.compile(
    rf"(?:€|EUR)\s*({_AMOUNT})\s*/?\s*kW\s*h\b|"
    rf"({_AMOUNT})\s*(?:€|EUR)\s*/?\s*kW\s*h\b|"
    rf"({_AMOUNT})\s*/\s*kW\s*h\b", re.I)
_CONDITION = re.compile(
    r"@|\d{1,2}:\d{2}|\b(?:members?(?:ship)?|subscribers?|subscription|customers?|clients?|"
    r"guests?|private|conditional|night|off[- ]peak|only|socios?|clientes?|abonad[oa]s?|"
    r"suscripci[oó]n|nocturn[ao]|solo|s[oó]lo|m[ií]nim[oa]|hasta|desde)\b", re.I)
_INVALID = re.compile(r"[<>≤≥−$£¥]|(?:^|\s|€)-\s*\d|\b(?:USD|MXN|GBP|CAD|CHF|AUD)\b", re.I)
_ACCESS = {"private", "restricted", "customer", "customers", "members", "destination", "no"}


def _number(value):
    try:
        n = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return n if math.isfinite(n) else None


def _eur_energy(*parts):
    return all(str(p.get("currency", "EUR")).strip().upper() == "EUR"
               and str(p.get("unit", "kWh")).strip().lower() == "kwh" for p in parts)


def _restrictions(part):
    result = {}
    if part.get("restrictions"):
        restrictions = part["restrictions"]
        result.update(restrictions if isinstance(restrictions, dict) else {"restrictions": restrictions})
    for key in ("conditions", "conditional", "conditional_free", "has_non_energy_cost",
                "minimum_eur", "hour_eur", "hours_unpublished", "valid_from", "valid_until",
                "start_time", "end_time", "days", "day_of_week", "membership", "customer_only",
                "start_date_time", "end_date_time", "min_price", "max_price"):
        if part.get(key):
            result[key] = part[key]
    if part.get("usable_as_simple_energy_price") is False:
        result["usable_as_simple_energy_price"] = False
    return result


def _rate(value, restrictions, *, valid, current=None, **identity) -> EnergyRate:
    valid = valid and value is not None and 0 <= value <= 5
    return {
        "eur_per_kwh": value if valid else None,
        "current": current,
        "eligibility": "invalid" if not valid else "conditional" if restrictions else "eligible",
        "restrictions": restrictions,
        **identity,
    }


def _current(label):
    if label in {"CCS1", "CCS2", "CHAdeMO", "GB/T DC", "CCS (unspecified)"}:
        return "dc"
    if label in {"Type 1", "Type 2", "Schuko", "GB/T AC"}:
        return "ac"
    return None


def ocpi_energy_components(connector, label, evse_id) -> Iterator[tuple[float, EnergyRate]]:
    """Pair each discovery amount with its own terms before flattening OCPI.

    A time/session fee may occupy another element of the same tariff. An
    ENERGY restriction, in contrast, applies only to its own element.
    """
    if not isinstance(connector, dict):
        return
    power_type = str(connector.get("power_type") or "").upper().split("_")[0]
    current = power_type.lower() if power_type in {"AC", "DC"} else _current(label)
    for wrapper in connector.get("tariffs") or []:
        if not isinstance(wrapper, dict) or not isinstance(wrapper.get("tariff"), dict):
            continue
        tariff = wrapper["tariff"]
        elements = tariff.get("elements") or []
        if isinstance(elements, dict):
            elements = [elements]
        parts = [(element, pc) for element in elements if isinstance(element, dict)
                 for pc in element.get("price_components") or [] if isinstance(pc, dict)]
        common = {**_restrictions(connector), **_restrictions(wrapper), **_restrictions(tariff)}
        fees = [pc["type"] for _, pc in parts if str(pc.get("type")).upper() in
                {"TIME", "PARKING_TIME", "FLAT", "MINIMUM"} and _number(pc.get("price")) != 0]
        if fees:
            common["additional_charges"] = fees
        human = f'{wrapper.get("human", "")} {tariff.get("tariff_alt_text", "")}'
        if _CONDITION.search(human):
            common["conditional_text"] = True
        for element, pc in parts:
            if str(pc.get("type")).upper() != "ENERGY":
                continue
            value = _number(pc.get("price"))
            if value is None:
                continue
            valid = bool(tariff.get("currency") or wrapper.get("currency")) and _eur_energy(
                connector, wrapper, tariff, element, pc)
            terms = {**common, **_restrictions(element), **_restrictions(pc)}
            yield value, _rate(value, terms, valid=valid, current=current, evse_id=evse_id,
                               connector_id=connector.get("id"), tariff_id=tariff.get("id"))


def _text_terms(row, source, value, evidence):
    """Check original tags before a generated charge summary can hide them."""
    raw = row.get("raw") or {}
    if source != row.get("source") and row.get("source"):
        raw = {}  # e.g. DGT location with an OSM price
    tags = {**raw.get("tags"), **raw} if isinstance(raw.get("tags"), dict) else raw
    terms = {k: v for k, v in tags.items() if k.endswith(":conditional") and v}
    for key in ("access", "access:charging_station"):
        if str(tags.get(key) or "").lower() in _ACCESS:
            terms[key] = tags[key]
    if "openchargemap" not in source.casefold():
        text = tags.get("charge")
        if not text and not tags:
            # Older merged rows can retain only the source-specific evidence.
            match = re.search(r"\bcharge=(.*?); access=([^;]*)", evidence)
            if match:
                text = match[1]
                if match[2] in _ACCESS:
                    terms["access"] = match[2]
        notes = " ".join(str(tags.get(k) or "") for k in ("description", "note", "payment:app"))
        if _CONDITION.search(notes):
            terms["conditional_note"] = True
        text = text or tags.get("fee:conditional") or notes
    else:
        text = tags.get("UsageCost")
        if not text:
            match = re.search(r"OCM UsageCost: (.*?); Status:", evidence)
            text = match[1] if match else ""
        if _CONDITION.search(str(tags.get("UsageType") or evidence)):
            terms["conditional_access"] = True
    text = str(text or "").strip()
    if not value:
        if _CONDITION.search(text):
            terms["conditional_text"] = True
        return True, terms
    quote = _QUOTE.search(text)
    if not quote or _INVALID.search(text) or _number(next(g for g in quote.groups() if g)) != value:
        return False, terms
    if not _QUOTE.fullmatch(text):
        # Even an unrecognized qualifier cannot become an unqualified rate.
        terms["qualified_quote"] = text
    return True, terms


def _scalar_rate(row, source, value, evidence):
    claim = row.get("charge_claim") or {}
    details = row.get("tariff_details") or {}
    valid = _eur_energy(row, claim, details) and str(row.get("price_currency", "EUR")).upper() == "EUR"
    terms = {**_restrictions(row), **_restrictions(claim), **_restrictions(details)}
    raw = row.get("raw") or {}
    if source == row.get("source"):
        valid = valid and _eur_energy(raw)
    if "openstreetmap" in source.casefold() or "openchargemap" in source.casefold() or source.lower() == "osm":
        quoted, conditions = _text_terms(row, source, value, evidence)
        valid = valid and quoted
        terms.update(conditions)
    summary = str(claim.get("summary") or row.get("free_condition") or "")
    if value and (_INVALID.search(summary) or re.search(r"/\s*kW\b(?!\s*h\b)", summary, re.I)):
        valid = False
    if _CONDITION.search(summary) or "conditional" in source.casefold():
        terms["conditional_summary"] = True
    for part in details.get("components") or []:
        if not isinstance(part, dict):
            valid = False
        elif part.get("type") == "ENERGY":
            valid = valid and _eur_energy(part)
            terms.update(_restrictions(part))
        elif part.get("type") in {"TIME", "FLAT", "MINIMUM", "FREE_PERIOD"}:
            terms["additional_charges"] = True
    for window in row.get("pricing") or []:
        if isinstance(window, dict) and _number(window.get("price")) == value:
            valid = valid and _eur_energy(window)
            terms.update(_restrictions(window))
            if _CONDITION.search(str(window.get("human") or "")):
                terms["conditional_text"] = True
    # Never infer the tariff's current from somebody else's hardware.
    currents = {_current(label) for label in row.get("connector_labels") or []}
    hardware = (row.get("hardware_claim") or {}).get("source") or row.get("source")
    current = currents.pop() if len(currents) == 1 and hardware == source else None
    rate = _rate(value, terms, valid=valid, current=current)
    if rate["eligibility"] == "eligible" and "electromaps" in source.casefold():
        rate["eligibility"] = "capped"
    return rate


def _site_terms(row):
    terms = {}
    for key in ("access", "access_claim"):
        access = row.get(key) or {}
        if access.get("level") in _ACCESS or access.get("private_or_restricted"):
            terms["access"] = access.get("level") or "restricted"
    if row.get("price_claim_type") == "access_limited_free":
        terms["access"] = "restricted"
    # A corroborating station page may report a minimum/session condition.
    # Retain this warning without importing that page's energy amount.
    raw = row.get("raw") or {}
    overlay = row.get("canarias_detail_evidence") or {}
    detail = (raw.get("detail") or overlay.get("detail") or {}).get("tariff") or {}
    if restrictions := _restrictions(detail):
        terms["station_conditions"] = restrictions
    return terms


def _stored_rate_valid(rate, selected):
    if not isinstance(rate, dict) or not isinstance(rate.get("restrictions"), dict):
        return False
    amount = rate.get("eur_per_kwh")
    status = rate.get("eligibility")
    if status == "invalid":
        return amount is None
    return (status in ("eligible", "conditional", "capped")
            and type(amount) in (float, int) and max(0, selected) <= amount <= 5
            and not (status == "eligible" and rate["restrictions"]))


def resolved_tariff(row: dict, *, rates: list[EnergyRate] | None = None) -> ResolvedTariff | None:
    """Resolve just the selected claim. Raw arrays and alternatives are never prices.

    New builds carry the source's terms through both merges. Older catalogues
    support only their selected scalar and surviving evidence, not a reconstruction
    of per-connector prices from unattributed arrays.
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
    identity = {"source": source, "source_url": url, "price_min": value}
    # A compact candidate may still hold the original terms when the outer
    # projection has been stripped. Match every identity field, never just URL.
    owner = row
    if "resolved_tariff" not in row:
        owner = next((c for c in row.get("charge_price_claims") or []
                      if isinstance(c, dict) and "resolved_tariff" in c
                      and all(c.get(k) == v for k, v in identity.items())), row)
    if "resolved_tariff" in owner:
        stored = owner["resolved_tariff"]
        if not isinstance(stored, dict) or any(stored.get(k) != v for k, v in identity.items()):
            return None
        rates = stored.get("rates")
        if not isinstance(rates, list) or not rates or not all(_stored_rate_valid(r, value) for r in rates):
            return None
        fetched_at = stored.get("fetched_at")
    else:
        sources = row.get("sources") or []
        evidence = next((s for s in sources if s.get("name") == source
                         and str(s.get("url") or "").rstrip("/") == str(url or "").rstrip("/")), {})
        fetched_at = (claim.get("fetched_at") or claim.get("checked_at")
                      or (evidence.get("detail_fetched_at") if row.get("tariff_details") else None)
                      or evidence.get("source_fetched_at"))
        if (not fetched_at and len(sources) <= 1 and not row.get("merged_ids")
                and source == row.get("source") and url == row.get("source_url") and (not sources or evidence)):
            fetched_at = row.get("source_fetched_at")
        if rates is None:
            rates = [_scalar_rate(row, source, value, evidence.get("evidence") or "")]
    site = _site_terms(row)
    if site:
        rates = [{**rate, "eligibility": "conditional" if rate["eligibility"] == "eligible" else rate["eligibility"],
                  "restrictions": {**rate["restrictions"], **site}} for rate in rates]
    return {**identity, "fetched_at": fetched_at, "rates": rates}


def reference_prices(row: dict, current: str | None = None) -> list[float]:
    """Distinct paid, unconditional EUR/kWh rates, optionally scoped to ac or dc."""
    tariff = resolved_tariff(row)
    if not tariff:
        return []
    return sorted({r["eur_per_kwh"] for r in tariff["rates"]
                   if r["eligibility"] == "eligible" and not r["restrictions"]
                   and r["eur_per_kwh"] > 0 and (current is None or r["current"] == current)})


def eligibility_by_source(rows: Iterable[dict]) -> dict:
    """Count each priced station once. A mixed station can have excluded rates."""
    totals = {}
    for row in rows:
        tariff = resolved_tariff(row)
        if not tariff:
            continue
        counts = Counter(r["eligibility"] for r in tariff["rates"] if r["eur_per_kwh"] != 0)
        if not counts:
            continue
        group = totals.setdefault(tariff["source"], {
            "stations": 0, "eligible_stations": 0, "excluded_stations": 0, "tariffs": Counter(),
        })
        group["stations"] += 1
        group["eligible_stations" if counts["eligible"] else "excluded_stations"] += 1
        group["tariffs"].update(counts)
    return totals
