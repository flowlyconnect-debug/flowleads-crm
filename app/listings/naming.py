"""Name catalogue targets that only have an address, from the local register.

Many sources give only a street address: Lupapiste permit bulletins, imported
rows built from search snippets. Without the housing company's name no
property manager (and no phone number) can be found. The register
(app/registry: PRH housing companies with their visiting addresses, Ryhti
buildings linked to companies) knows the name of many of them and grows every
night, so a daily run names what it has learnt since.

Conservative on purpose: a wrong name sends a salesperson to the wrong
housing company. An address registered for several companies is a property
manager's office and names nobody; a company whose name places it in another
town or at another street address is not used either.
"""

from __future__ import annotations

import logging
import re

from sqlalchemy import func

logger = logging.getLogger(__name__)

# the register's own estimates are named by their building link instead
_SKIP_SOURCES = ("ryhti",)


def _street_parts(text: str | None) -> tuple[str, int, int, str] | None:
    """'Arvelantie 6-8' -> ('arvelantie', 6, 8, ''); 'MARJANIEMENTIE 66 B' ->
    ('marjaniementie', 66, 66, 'b'); 'Kaivokatu 21 talo 2' -> ('kaivokatu', 21, 21, '')."""
    from app.listings.housing import fold

    match = re.match(r"\s*(.*?[^\d\s])\s+(\d+)(?:\s*-\s*(\d+))?(?:\s*([a-zåäö])(?![a-zåäö]))?", text or "", re.I)
    if not match:
        return None
    street = fold(match.group(1)).replace(" ", "")
    low = int(match.group(2))
    high = int(match.group(3) or low)
    if not low <= high <= low + 20:
        high = low
    return street, low, high, (match.group(4) or "").lower()


def _named(name: str | None, business_id: str | None) -> dict | None:
    return {"name": name, "business_id": business_id} if name and business_id else None


def registry_company_for_building(building_id: str | None) -> dict | None:
    """The housing company the register has linked to this Ryhti building
    (pysyvä rakennustunnus)."""
    from app.registry.models import RegistryBuilding, RegistryHousingCompany

    if not building_id:
        return None
    company = (
        RegistryHousingCompany.query.join(
            RegistryBuilding, RegistryBuilding.housing_company_id == RegistryHousingCompany.id
        )
        .filter(RegistryBuilding.building_id == building_id)
        .first()
    )
    return _named(company.name, company.business_id) if company else None


class _TownCompanies:
    """Register companies of one municipality, by folded street name, loaded
    once per town (a run looks at thousands of listings)."""

    def __init__(self):
        self._towns: dict[str, dict[str, list[tuple[str, str, int, int, str]]]] = {}

    def at(self, town: str, street: str) -> list[tuple[str, str, int, int, str]]:
        from app.registry.models import RegistryHousingCompany

        key = town.strip().lower()
        if key not in self._towns:
            by_street: dict[str, list[tuple[str, str, int, int, str]]] = {}
            rows = RegistryHousingCompany.query.with_entities(
                RegistryHousingCompany.name, RegistryHousingCompany.business_id, RegistryHousingCompany.street
            ).filter(func.lower(RegistryHousingCompany.municipality) == key)
            for name, business_id, registered in rows:
                parts = _street_parts(registered)
                if parts:
                    by_street.setdefault(parts[0], []).append((name, business_id, parts[1], parts[2], parts[3]))
            self._towns[key] = by_street
        return self._towns[key].get(street, [])


def registry_company_for_address(address: str | None, town: str | None, *, cache: _TownCompanies | None = None) -> dict | None:
    """The one housing company registered at this street address in this
    municipality (PRH visiting address), or None."""
    from app.listings.housing import fold
    from app.listings.identity import address_key
    from app.registry.sync import name_address_keys, name_town

    parts = _street_parts(address)
    if not parts or not (town or "").strip():
        return None
    street, low, high, letter = parts
    candidates = (cache or _TownCompanies()).at(town, street)
    at_address = [c for c in candidates if not (c[3] < low or c[2] > high)]
    if len(at_address) != 1:
        return None  # unknown, or a property manager's office shared by several companies
    name, business_id, _low, _high, their_letter = at_address[0]
    if letter and their_letter and letter != their_letter:
        return None
    placed = name_town(name)
    if placed and placed != fold(town):
        return None
    named_keys = name_address_keys(name)
    if named_keys and not any(address_key(street, n) in named_keys for n in range(low, high + 1)):
        return None
    return _named(name, business_id)


def name_unnamed_listings(*, sources: list[str] | None = None, dry_run: bool = False, log=logger.info) -> dict:
    """Give active nameless listings the housing company's name and Y-tunnus:
    the shared taloyhtiö's name if it has one (app/listings/housing_registry.py),
    else the register's company at the address. Only those two fields are set;
    grouping (company_key, housing_id) and contacts follow from them.
    Returns {"checked", "named", "examples"}."""
    from app.extensions import db
    from app.listings.housing import reconcile_company_key
    from app.listings.models import HousingCompany, Listing

    query = Listing.query.filter(
        Listing.is_active.is_(True), Listing.taloyhtio.is_(None), Listing.source.notin_(_SKIP_SOURCES)
    )
    if sources:
        query = query.filter(Listing.source.in_(sources))
    unnamed = query.order_by(Listing.id).all()
    cache = _TownCompanies()
    housing_names = {
        housing_id: (name, business_id)
        for housing_id, name, business_id in db.session.query(
            HousingCompany.id, HousingCompany.name, HousingCompany.business_id
        ).filter(
            HousingCompany.id.in_({listing.housing_id for listing in unnamed if listing.housing_id}),
            HousingCompany.name.isnot(None),
            HousingCompany.name != "",
        )
    }
    named, examples = 0, []
    for listing in unnamed:
        if listing.housing_id in housing_names:
            name, business_id = housing_names[listing.housing_id]
            company = {"name": name, "business_id": business_id}
        else:
            company = registry_company_for_address(listing.osoite, listing.kaupunki, cache=cache)
        if not company:
            continue
        named += 1
        if len(examples) < 20:
            examples.append(f"{listing.kaupunki}: {listing.osoite} -> {company['name']}")
        if dry_run:
            continue
        listing.taloyhtio = company["name"][:255]
        listing.ytunnus = listing.ytunnus or company["business_id"]
        db.session.flush()
        reconcile_company_key(listing)
        if named % 200 == 0:
            db.session.commit()
    if dry_run:
        db.session.rollback()
    else:
        db.session.commit()
    if named:
        log(f"Nimettömiä kohteita nimetty rekisterin avulla: {named}/{len(unnamed)}" + (" (kuiva-ajo)" if dry_run else "") + ".")
    return {"checked": len(unnamed), "named": named, "examples": examples}
