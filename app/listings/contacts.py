"""People and offices behind a housing company: the property management
office (isännöintitoimisto), the chair of the board and the maintenance
company. Shared catalogue data, like the listings themselves.

* Offices live in `PropertyManagerOffice`, keyed by `office_key(name)`, and are
  filled from listing import rows (isannointitoimisto_* columns), from an office
  list (`import_offices`, CSV on /admin/catalogue or the n8n API) and never
  overwritten with empty values.
* An office's switchboard and e-mail are given to its listings that have no
  contact of their own (`apply_office_contacts`, `Listing.contact_source ==
  OFFICE_SOURCE`). A manager's direct number on one listing is never spread to
  other listings: only a number several managers of the office share is taken
  as the office's own (`learn_office_phones`). A chain with a different number
  in every city has `PropertyManagerBranch` rows: a listing gets the number of
  the unit in its own city first, the office's own number otherwise.
* The board chair and the maintenance company are listing columns; a housing
  company with several listings shows the first value found
  (`company_contacts`).
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone

from app.extensions import db
from app.listings.housing import fold, normalize_ytunnus

MAX_OFFICE_ROWS = 5000
OFFICE_SOURCE = "toimisto"  # Listing.contact_source: the number is the office's, not the manager's own
_LEGAL_SUFFIXES = (" oy", " oyj", " ab", " ky", " tmi", " ay", " ltd")

# office CSV: canonical column -> accepted header spellings (folded, _ separated)
_OFFICE_ALIASES: dict[str, tuple[str, ...]] = {
    "name": ("isannointitoimisto", "toimisto", "nimi", "yritys", "isannointiyritys", "name"),
    "ytunnus": ("y_tunnus", "ytunnus", "business_id"),
    "osoite": ("osoite", "katuosoite", "address"),
    "postinumero": ("postinumero", "postinro", "zip"),
    "kaupunki": ("kaupunki", "postitoimipaikka", "paikkakunta", "city"),
    "puhelin": ("puhelin", "vaihde", "puh", "phone"),
    "email": ("sahkoposti", "email", "s_posti"),
    "website": ("www", "verkkosivu", "verkkosivut", "website", "kotisivu"),
    # the row's phone and e-mail are a unit's: they apply to listings in this city only
    "kohteiden_kaupunki": ("kohteiden_kaupunki", "kohteen_kaupunki", "toimipiste", "toimipisteen_kaupunki", "branch_city"),
}
_OFFICE_HEADERS = {alias: column for column, aliases in _OFFICE_ALIASES.items() for alias in aliases}
OFFICE_TEMPLATE_COLUMNS = ("isannointitoimisto", "y_tunnus", "osoite", "postinumero", "kaupunki", "puhelin", "sahkoposti", "www", "kohteiden_kaupunki")

# listing import columns that describe the office of the row's manager
LISTING_OFFICE_FIELDS = {
    "isannointitoimisto_ytunnus": "ytunnus",
    "isannointitoimisto_osoite": "osoite",
    "isannointitoimisto_postinumero": "postinumero",
    "isannointitoimisto_kaupunki": "kaupunki",
    "isannointitoimisto_puh": "puhelin",
    "isannointitoimisto_email": "email",
    "isannointitoimisto_www": "website",
}

_LIMITS = {"name": 255, "ytunnus": 20, "osoite": 255, "postinumero": 10, "kaupunki": 100, "puhelin": 50, "email": 255, "website": 500}


class OfficeImportError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def office_key(name) -> str:
    """'Isännöinti Kallio Oy' and 'ISÄNNÖINTI KALLIO' are the same office."""
    text = fold(name)
    for suffix in _LEGAL_SUFFIXES:
        if text.endswith(suffix):
            text = text[: -len(suffix)].strip()
            break
    return text[:255]


def city_key(name) -> str:
    return fold(name)[:100]


def _clean(value, field: str) -> str | None:
    text = " ".join(str(value or "").split())
    if not text:
        return None
    if field == "ytunnus":
        return normalize_ytunnus(text)
    if field == "email":
        return text if "@" in text and " " not in text else None
    if field == "website":
        if not re.match(r"^https?://", text, re.I):
            text = "https://" + text.lstrip("/")
        return text[: _LIMITS[field]]
    if field == "postinumero":
        digits = re.sub(r"\D", "", text)
        return digits[:5] or None
    return text[: _LIMITS[field]]


def upsert_office(data: dict, *, source: str | None = None, now: datetime | None = None):
    """Create or complete an office. Given values replace stored ones; empty
    values never erase anything. Returns the office or None (no name)."""
    from app.listings.models import PropertyManagerOffice

    name = _clean(data.get("name"), "name")
    key = office_key(name)
    if not key:
        return None
    now = now or datetime.now(timezone.utc)
    office = PropertyManagerOffice.query.filter_by(name_key=key).first()
    if office is None:
        office = PropertyManagerOffice(name_key=key, name=name, created_at=now, updated_at=now, source=source)
        db.session.add(office)
    changed = False
    branch_city = " ".join(str(data.get("kohteiden_kaupunki") or "").split())
    if city_key(branch_city):
        # a unit's number: stored for that city, the office's own number stays as it is
        db.session.flush()
        upsert_branch(office, branch_city, {"puhelin": data.get("puhelin"), "email": data.get("email")}, source=source, now=now)
        data = {key: value for key, value in data.items() if key not in ("puhelin", "email")}
    for field in ("ytunnus", "osoite", "postinumero", "kaupunki", "puhelin", "email", "website"):
        value = _clean(data.get(field), field)
        if value and getattr(office, field) != value:
            setattr(office, field, value)
            changed = True
    if changed:
        office.updated_at = now
        if source:
            office.source = source
    return office


def upsert_branch(office, city: str, data: dict, *, source: str | None = None, now: datetime | None = None):
    """The office's number (and e-mail) for listings in one city."""
    from app.listings.models import PropertyManagerBranch

    key = city_key(city)
    if office is None or not key:
        return None
    now = now or datetime.now(timezone.utc)
    branch = PropertyManagerBranch.query.filter_by(office_id=office.id, city_key=key).first()
    if branch is None:
        branch = PropertyManagerBranch(office_id=office.id, city_key=key, city=" ".join(city.split())[:100], created_at=now, updated_at=now, source=source)
        db.session.add(branch)
    for field, column in (("puhelin", "puhelin"), ("email", "email")):
        value = _clean(data.get(field), field)
        if value and getattr(branch, column) != value:
            setattr(branch, column, value)
            branch.updated_at = now
            if source:
                branch.source = source
    return branch


def offices_for(names) -> dict:
    """{office_key: PropertyManagerOffice} for the given manager names."""
    from app.listings.models import PropertyManagerOffice

    keys = {office_key(name) for name in names if (name or "").strip()}
    keys.discard("")
    if not keys:
        return {}
    return {office.name_key: office for office in PropertyManagerOffice.query.filter(PropertyManagerOffice.name_key.in_(keys)).all()}


def office_for(name):
    return offices_for([name]).get(office_key(name))


def parse_office_csv(data: bytes) -> list[dict]:
    if not data or not data.strip():
        raise OfficeImportError("Tiedosto on tyhjä.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    header_line = text.lstrip().splitlines()[0]
    delimiter = max((";", ",", "\t"), key=header_line.count)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    header = next((row for row in reader if any(cell.strip() for cell in row)), None)
    if header is None:
        raise OfficeImportError("Tiedosto on tyhjä.")
    columns = [_OFFICE_HEADERS.get(re.sub(r"[^a-z0-9]+", "_", fold(cell)).strip("_")) for cell in header]
    if "name" not in columns:
        raise OfficeImportError("Tiedostosta puuttuu sarake 'isannointitoimisto'.")
    rows = []
    for cells in reader:
        if not any(cell.strip() for cell in cells):
            continue
        row = {}
        for column, cell in zip(columns, cells):
            if column and cell.strip() and column not in row:
                row[column] = cell.strip()
        rows.append(row)
        if len(rows) > MAX_OFFICE_ROWS:
            raise OfficeImportError(f"Tiedostossa on yli {MAX_OFFICE_ROWS} riviä. Jaa se pienempiin osiin.")
    return rows


def import_offices(rows, *, source: str = "import") -> dict:
    """Upsert an office list. Bad rows are reported, not fatal."""
    if not isinstance(rows, list):
        raise OfficeImportError("offices must be a list")
    if len(rows) > MAX_OFFICE_ROWS:
        raise OfficeImportError(f"At most {MAX_OFFICE_ROWS} offices per import.")
    from app.listings.models import PropertyManagerOffice

    result = {"created": 0, "updated": 0, "errors": []}
    for index, raw in enumerate(rows, start=1):
        if not isinstance(raw, dict):
            result["errors"].append({"row": index, "error": "Rivi ei ole kelvollinen."})
            continue
        key = office_key(raw.get("name") or raw.get("isannointitoimisto"))
        if not key:
            result["errors"].append({"row": index, "error": "Toimiston nimi puuttuu."})
            continue
        exists = PropertyManagerOffice.query.filter_by(name_key=key).first() is not None
        upsert_office({"name": raw.get("name") or raw.get("isannointitoimisto"), **raw}, source=source)
        db.session.flush()
        result["updated" if exists else "created"] += 1
    db.session.commit()
    return result


def office_template() -> str:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(OFFICE_TEMPLATE_COLUMNS)
    writer.writerow(
["Isännöinti Esimerkki Oy", "1234567-8", "Esimerkkikatu 1", "00100", "Helsinki", "09 123 4567", "info@esimerkki.fi", "www.esimerkki.fi", ""]
    )
    return out.getvalue()


def office_dict(office) -> dict:
    if office is None:
        return {}
    return {
        "name": office.name,
        "ytunnus": office.ytunnus or "",
        "osoite": ", ".join(p for p in (office.osoite, " ".join(p for p in (office.postinumero, office.kaupunki) if p)) if p),
        "puhelin": office.puhelin or "",
        "email": office.email or "",
        "website": office.website or "",
    }


def company_contacts(listings) -> dict:
    """The board chair and the maintenance company of a housing company: the
    first listing that names them, with the contact details of that listing."""

    def first(name_field: str, phone_field: str, email_field: str) -> dict:
        for listing in listings:
            name = (getattr(listing, name_field, None) or "").strip()
            if name:
                return {
                    "name": name,
                    "phone": (getattr(listing, phone_field, None) or "").strip(),
                    "email": (getattr(listing, email_field, None) or "").strip(),
                }
        for listing in listings:  # contact details without a name
            phone = (getattr(listing, phone_field, None) or "").strip()
            email = (getattr(listing, email_field, None) or "").strip()
            if phone or email:
                return {"name": "", "phone": phone, "email": email}
        return {}

    return {
        "chair": first("hallitus_pj", "hallitus_pj_puh", "hallitus_pj_email"),
        "maintenance": first("huoltoyhtio", "huoltoyhtio_puh", "huoltoyhtio_email"),
    }


# ---------------------------------------------------------------------------
# One office, many housing companies: the office's number for all its listings
# ---------------------------------------------------------------------------


def _blank(column):
    from sqlalchemy import func, or_

    return or_(column.is_(None), func.trim(column) == "")


def learn_office_phones() -> int:
    """A number that at least two different managers of an office use on their
    listings is the office's switchboard: store it on the office record when
    the office has no number yet. A number only one person uses is taken to be
    that person's own and is left alone. Returns the offices that got a number."""
    from app.listings.models import Listing, PropertyManagerOffice
    from app.listings.normalize import normalize_phone

    rows = (
        db.session.query(Listing.isannoitsija, Listing.isannoitsija_puh, Listing.isannoitsija_henkilo)
        .filter(Listing.is_active.is_(True), ~_blank(Listing.isannoitsija), ~_blank(Listing.isannoitsija_puh))
        .filter(db.or_(Listing.contact_source.is_(None), Listing.contact_source != OFFICE_SOURCE))
        .all()
    )
    seen: dict[str, dict] = {}
    for name, phone, person in rows:
        key, number, who = office_key(name), normalize_phone(phone), fold(person)
        if not key or not number or not who:
            continue
        entry = seen.setdefault(key, {"name": name.strip(), "phones": {}})
        entry["phones"].setdefault(number, set()).add(who)
    learned = 0
    for key, entry in seen.items():
        shared = sorted(((len(people), number) for number, people in entry["phones"].items() if len(people) >= 2), reverse=True)
        if not shared:
            continue
        office = PropertyManagerOffice.query.filter_by(name_key=key).first()
        if office is not None and (office.puhelin or "").strip():
            continue
        upsert_office({"name": entry["name"], "puhelin": shared[0][1]}, source="kohteet")
        learned += 1
    if learned:
        db.session.commit()
    return learned


def apply_office_contacts(*, limit: int = 5000) -> dict:
    """Listings without a phone number (or e-mail) get their office's. Leads
    already made from those listings are updated too. Safe to run repeatedly."""
    from app.listings.models import Listing, ListingMatch, PropertyManagerBranch, PropertyManagerOffice
    from app.listings.normalize import normalize_email, normalize_phone

    result = {"listings": 0, "leads": 0}
    branches: dict[tuple[int, str], PropertyManagerBranch] = {
        (branch.office_id, branch.city_key): branch
        for branch in PropertyManagerBranch.query.filter(
            db.or_(~_blank(PropertyManagerBranch.puhelin), ~_blank(PropertyManagerBranch.email))
        ).all()
    }
    with_branches = {office_id for office_id, _ in branches}
    offices = {
        office.name_key: office
        for office in PropertyManagerOffice.query.all()
        if (office.puhelin or "").strip() or (office.email or "").strip() or office.id in with_branches
    }
    if not offices:
        return result
    missing = db.and_(Listing.is_active.is_(True), ~_blank(Listing.isannoitsija), _blank(Listing.isannoitsija_puh))
    names = [name for (name,) in db.session.query(Listing.isannoitsija).filter(missing).distinct().all() if office_key(name) in offices]
    changed = []
    for start in range(0, len(names), 300):
        if len(changed) >= limit:
            break
        for listing in Listing.query.filter(missing, Listing.isannoitsija.in_(names[start : start + 300])).limit(limit - len(changed)).all():
            office = offices[office_key(listing.isannoitsija)]
            branch = branches.get((office.id, city_key(listing.kaupunki)))
            # the unit in the listing's own city first, the office's own number otherwise
            phone = normalize_phone((branch.puhelin if branch else None) or office.puhelin)
            email = normalize_email((branch.email if branch else None) or office.email)
            had_contact = listing.has_contact
            if phone:
                listing.isannoitsija_puh = phone[:50]
            if email and not (listing.isannoitsija_email or "").strip():
                listing.isannoitsija_email = email
            if not phone and (not email or had_contact):
                continue
            if not had_contact or not listing.contact_source:
                listing.contact_source = OFFICE_SOURCE
            changed.append(listing)
    if not changed:
        return result
    db.session.commit()
    result["listings"] = len(changed)
    ids = [listing.id for listing in changed]
    with_leads = set()
    for start in range(0, len(ids), 500):
        with_leads.update(
            listing_id
            for (listing_id,) in db.session.query(ListingMatch.listing_id)
            .filter(ListingMatch.listing_id.in_(ids[start : start + 500]), ListingMatch.lead_id.isnot(None))
            .distinct()
        )
    if with_leads:
        from app.listings.services import update_leads_from_listing

        for listing in changed:
            if listing.id in with_leads:
                result["leads"] += update_leads_from_listing(listing)
    return result


def offices_missing_phone(*, limit: int = 200) -> dict:
    """Offices whose listings have no phone number, the ones with most listings
    first: filling one number here gives it to every listing of the office."""
    from sqlalchemy import func

    from app.listings.models import Listing, ListingMatch, PropertyManagerOffice

    missing = db.and_(Listing.is_active.is_(True), ~_blank(Listing.isannoitsija), _blank(Listing.isannoitsija_puh))
    targets = (
        db.session.query(func.count(ListingMatch.id))
        .filter(ListingMatch.listing_id == Listing.id, ListingMatch.status == "pending")
        .correlate(Listing)
        .scalar_subquery()
    )
    groups: dict[str, dict] = {}
    spellings: dict[str, dict[str, int]] = {}
    query = db.session.query(Listing.isannoitsija, Listing.kaupunki, func.count(Listing.id), func.sum(targets)).filter(missing)
    for name, city, listings, waiting in query.group_by(Listing.isannoitsija, Listing.kaupunki):
        key = office_key(name)
        if not key:
            continue
        group = groups.setdefault(key, {"key": key, "name": name.strip(), "listings": 0, "targets": 0, "cities": {}})
        group["listings"] += listings
        group["targets"] += int(waiting or 0)
        town = " ".join((city or "").split())
        if town:
            group["cities"][town] = group["cities"].get(town, 0) + listings
        spellings.setdefault(key, {})
        spellings[key][name.strip()] = spellings[key].get(name.strip(), 0) + listings
    for key, group in groups.items():
        group["name"] = max(spellings[key].items(), key=lambda item: (item[1], item[0]))[0]  # the most common spelling
        group["cities"] = sorted(group["cities"].items(), key=lambda item: (-item[1], item[0]))
    rows = sorted(groups.values(), key=lambda g: (-g["listings"], g["name"].lower()))
    known = {office.name_key: office for office in PropertyManagerOffice.query.filter(PropertyManagerOffice.name_key.in_([g["key"] for g in rows[:limit]])).all()} if rows else {}
    for row in rows[:limit]:
        row["office"] = known.get(row["key"])
    return {
        "rows": rows[:limit],
        "offices": len(rows),
        "listings": sum(g["listings"] for g in rows),
        "shown_listings": sum(g["listings"] for g in rows[:limit]),
    }


def missing_offices_csv(*, limit: int = 2000) -> str:
    """The same list as an office import file: fill in the numbers, import it back."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow([*OFFICE_TEMPLATE_COLUMNS, "kohteita_ilman_numeroa", "kohteiden_kaupungit"])
    for row in offices_missing_phone(limit=limit)["rows"]:
        office = row["office"]
        writer.writerow(
            [
                row["name"],
                (office.ytunnus if office else "") or "",
                (office.osoite if office else "") or "",
                (office.postinumero if office else "") or "",
                (office.kaupunki if office else "") or "",
                "",
                (office.email if office else "") or "",
                (office.website if office else "") or "",
                "",
                row["listings"],
                ", ".join(f"{city} {count}" for city, count in row["cities"][:8]),
            ]
        )
    return out.getvalue()
