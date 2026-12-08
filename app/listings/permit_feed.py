"""Building-permit bulletins (Lupapiste RSS) -> listing catalogue.

A second, independent lead source next to the Oikotie crawler. Municipalities
publish their building-permit decisions as an RSS feed on Lupapiste
(https://kuulutukset.lupapiste.fi/rss/kuulutus?organization=<kuntanumero>-R,
about 130 municipalities incl. Helsinki, Vantaa, Tampere, Kuopio). Each item
names the work ("Rakennuksen linjasaneeraus ja/tai talotekniikan muuttaminen",
"Rakennuksen julkisivujen tai katon muutos ...") and the property, and links the
public decision PDF whose "Toimenpide" / "Lisäselvitykset" say exactly what is
done (e.g. "ilmavesilämpöpumpun asennus, lämmitysmuodon muutos").

Pipeline per bulletin:
    1. keep only renovation-type works (no new houses, demolitions, signs);
    2. skip bulletins already in the catalogue (source "lupapiste", external_id = bulletin id);
    3. look the property up in SYKE Ryhti (open data, CC BY 4.0) and keep it only
       when it holds an apartment building / rowhouse, i.e. a housing company;
    4. read Toimenpide + Lisäselvitykset from the decision PDF (no personal data is
       stored: applicants are redacted in the PDF and officials' names are not kept);
    5. map the text to REMONTTITYYPIT with keyword rules; when nothing matches the
       row goes to the n8n Analyzer as text (the existing import behaviour);
    6. find the housing company's name in PRH open data by street address;
    7. hand the rows to `import_services.import_listings` - the same path as a CSV
       upload, so matching, Kohteet and scoring work exactly as for any import.

Nothing here changes existing behaviour: the scheduler job only runs with
PERMIT_FEED_ENABLED=true, and `flask import-permits` runs it by hand.
"""

from __future__ import annotations

import io
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)

PERMIT_SOURCE = "lupapiste"
FEED_URL = "https://kuulutukset.lupapiste.fi/rss/kuulutus"
RYHTI_WFS = "https://paikkatiedot.ymparisto.fi/geoserver/ryhti_building/wfs"
PRH_COMPANIES = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies"
STAT_KUNTA_MAAKUNTA = (
    "https://data.stat.fi/api/classifications/v2/correspondenceTables/"
    "kunta_1_{year}0101%23maakunta_1_{year}0101/maps?lang=fi&format=json"
)
USER_AGENT = "FlowLeads-permit-feed/1.0"
_NS = "{https://www.lupapiste.fi/rss/extensions}"

# Municipalities whose Lupapiste building-control feed answered 200 on 2026-12-07
# (all 308 kuntanumerot were tried). Override with PERMIT_FEED_ORGANIZATIONS.
LUPAPISTE_MUNICIPALITIES: tuple[str, ...] = tuple(
    """020 010 018 019 047 051 052 071 072 079 091 097 105 106 108 143 145 146 153 151 171 177 181 186
    202 208 211 213 217 224 231 233 235 239 320 244 245 250 257 260 261 273 291 297 300 301 305 399 403
    418 420 425 426 430 433 436 441 475 484 494 495 498 500 505 508 529 536 541 543 561 563 309 578 581
    599 583 854 584 592 593 604 607 638 615 625 630 631 635 636 678 686 697 700 702 729 732 790 738 740
    742 746 747 748 791 753 758 765 777 832 834 837 846 849 857 858 859 892 895 908 092 915 922 931 934
    935 936 976 980""".split()
)

# Statistics Finland maakunta codes -> FINNISH_REGIONS (Ahvenanmaa 21 left out).
MAAKUNNAT = {
    "01": "Uusimaa",
    "02": "Varsinais-Suomi",
    "04": "Satakunta",
    "05": "Kanta-Häme",
    "06": "Pirkanmaa",
    "07": "Päijät-Häme",
    "08": "Kymenlaakso",
    "09": "Etelä-Karjala",
    "10": "Etelä-Savo",
    "11": "Pohjois-Savo",
    "12": "Pohjois-Karjala",
    "13": "Keski-Suomi",
    "14": "Etelä-Pohjanmaa",
    "15": "Pohjanmaa",
    "16": "Keski-Pohjanmaa",
    "17": "Pohjois-Pohjanmaa",
    "18": "Kainuu",
    "19": "Lappi",
}

# Lupapiste toimenpideteksti -> worth a look? (lower-case substrings)
_CANDIDATE_WORKS = (
    "linjasaneeraus",
    "talotekniikan",
    "julkisivujen tai katon",
    "energiakaivo",
    "perustusten",
    "kantavien rakenteiden",
)
# Bulletins whose own text says it is only about signs.
_SIGN_ONLY = re.compile(r"mainos|opaste", re.I)

# (pattern, REMONTTITYYPIT name). First hit per type wins; several types allowed.
_TYPE_RULES: tuple[tuple[re.Pattern, str], ...] = (
    (re.compile(r"linjasaneeraus|putkiremon|putkisto|viemär|käyttövesi|vesijohto|sukitus|pinnoitus", re.I), "Putkiremontti"),
    (
        re.compile(r"lämpöpump|maalämpö|energiakaivo|lämmitysmuo|lämmitysjärjestelm|kaukolämmö|öljylämmity", re.I),
        "Lämmitystaparemontti",
    ),
    (re.compile(r"julkisivu|parvek|ikkun|rappau|lisäeristy|tiilivuora", re.I), "Julkisivuremontti"),
    (re.compile(r"vesikat|katon uusi|kattoremon|katteen|kattorakente", re.I), "Katto- ja vesikattoremontti"),
    (re.compile(r"sähkö|aurinkopaneel|latauspist|latausasem", re.I), "Sähkö- ja tietoliikennejärjestelmät"),
    (re.compile(r"hissi|ilmanvaih|perustu|kantav", re.I), "Muu remontti"),
)
_CONFIDENCE_PDF = 85  # keyword in the decision's "Toimenpide" (or the bulletin's own note)
_CONFIDENCE_DETAIL = 75  # keyword only in the longer "Lisäselvitykset" text
_CONFIDENCE_FEED = 65  # keyword only in the bulletin's work category
_DETAIL_CHARS = 400  # later parts of Lisäselvitykset describe the building, not the work
# "Koskee vain asuntoa 6 A": one owner's flat, not a housing-company renovation
_SINGLE_FLAT = re.compile(r"koskee vain (yhtä )?(asunto|huoneisto)", re.I)


class PermitFeedError(Exception):
    pass


# --------------------------------------------------------------------------- http


def _http_get(url: str, params: dict | None = None, *, timeout: int = 60, retries: int = 3) -> bytes | None:
    """GET -> body bytes, None on 404. Raises PermitFeedError after retries."""
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    last = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            last = exc
        except Exception as exc:  # network errors, broken chunked responses
            last = exc
        time.sleep(1.5 * (attempt + 1))
    raise PermitFeedError(f"GET failed: {url[:160]} ({last})")


def _get_json(url: str, params: dict | None = None):
    body = _http_get(url, params)
    return json.loads(body.decode("utf-8")) if body else None


# --------------------------------------------------------------------------- feed


def _text(item, tag: str) -> str:
    return (item.findtext(_NS + tag) or "").strip()


def _parse_date(value: str) -> datetime | None:
    try:
        return parsedate_to_datetime(value) if value else None
    except (TypeError, ValueError):
        return None


def parse_feed(xml_bytes: bytes) -> list[dict]:
    """Lupapiste RSS -> list of bulletins."""
    root = ET.fromstring(xml_bytes)
    out = []
    for item in root.iter("item"):
        site = _text(item, "rakennuspaikka")
        address, extra = split_site(site)
        out.append(
            {
                "id": (item.findtext("guid") or "").strip(),
                "lupatunnus": _text(item, "lupatunnus"),
                "work": _text(item, "toimenpideteksti") or (item.findtext("title") or "").strip(),
                "site": site,
                "address": address,
                "extra": extra,
                "kiinteistotunnus": _text(item, "kiinteistotunnus"),
                "kuntanumero": _text(item, "kuntanumero"),
                "decided_at": _parse_date(_text(item, "paatosPvm")),
                "decider": _text(item, "paattaja"),
                "pdf_url": _text(item, "asiakirjaLink"),
                "link": (item.findtext("link") or "").strip(),
            }
        )
    return [b for b in out if b["id"]]


def fetch_feed(municipality: str) -> list[dict]:
    body = _http_get(FEED_URL, {"organization": f"{municipality}-R", "lang": "fi"})
    return parse_feed(body) if body else []


def split_site(site: str) -> tuple[str, str]:
    """'Kirstinkatu 4, Julkisivukorjaus, ikkunoiden uusiminen' -> ('Kirstinkatu 4', 'Julkisivukorjaus, ...').
    A lone town name after the address ('Makasiininkatu 15, tampere') is dropped."""
    parts = [p.strip() for p in (site or "").split(",")]
    address = parts[0] if parts else ""
    extra = [p for p in parts[1:] if p and (" " in p or _describes_work(p))]
    return address, ", ".join(extra)


def _describes_work(text: str) -> bool:
    return bool(_SIGN_ONLY.search(text) or any(pattern.search(text) for pattern, _ in _TYPE_RULES)) or bool(
        re.search(r"korjau|uusi|muutos|saneera|remont|asennus|rakentam", text, re.I)
    )


def is_candidate(bulletin: dict) -> bool:
    work = bulletin["work"].lower()
    if not any(key in work for key in _CANDIDATE_WORKS):
        return False
    # "julkisivujen tai katon muutos, mainoslaitteet tai opasteet": drop the ones
    # that say they are about signs
    extra = bulletin["extra"]
    if extra and _SIGN_ONLY.search(extra) and not any(pattern.search(extra) for pattern, _ in _TYPE_RULES):
        return False
    return True


# --------------------------------------------------------------------------- PDF


def extract_pdf_details(pdf_bytes: bytes) -> dict:
    """Toimenpide and Lisäselvitykset from a Lupapiste decision PDF."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        text = "\n".join((page.extract_text() or "") for page in reader.pages[:2])
    except Exception as exc:  # a broken / unexpected PDF must not stop the run
        logger.warning("Permit PDF could not be read: %s", exc)
        return {"toimenpide": "", "lisaselvitykset": ""}
    return parse_decision_text(text)


_DECISION_LABELS = (
    "Lisäselvitykset",
    "Suunnittelun vaativuus",
    "Ilmoitettu suunnittelija",
    "Lausunto",
    "Naapurien kuuleminen",
    "Liitteet",
    "Päätös",
)


def parse_decision_text(text: str) -> dict:
    """The decision's "Toimenpide" and "Lisäselvitykset" sections. Everything
    else (applicant, designers, officials) is ignored on purpose: no personal data."""

    def section(label: str, stops: tuple[str, ...]) -> str:
        match = re.search(rf"^{label}\s+(.*?)(?=^(?:{'|'.join(stops)})\b)", text or "", re.S | re.M)
        return re.sub(r"\s+", " ", match.group(1)).strip()[:1000] if match else ""

    toimenpide = section("Toimenpide", _DECISION_LABELS)
    lisaselvitykset = section("Lisäselvitykset", _DECISION_LABELS[1:])
    # "(VTJ-PRT 103186066S)" building ids are noise for a contractor
    lisaselvitykset = re.sub(r"\(?VTJ-PRT:? ?[0-9A-Z]+\)?", "", lisaselvitykset)
    lisaselvitykset = re.sub(r"\s+([,.])", r"\1", re.sub(r"\s{2,}", " ", lisaselvitykset)).strip(" ,")
    return {"toimenpide": toimenpide, "lisaselvitykset": lisaselvitykset}


def fetch_pdf_details(url: str) -> dict:
    if not url:
        return {"toimenpide": "", "lisaselvitykset": ""}
    try:
        body = _http_get(url, timeout=90)
    except PermitFeedError as exc:
        logger.warning("Permit PDF download failed: %s", exc)
        body = None
    return extract_pdf_details(body) if body else {"toimenpide": "", "lisaselvitykset": ""}


# --------------------------------------------------------------------------- classify


def classify(bulletin: dict, details: dict) -> list[dict]:
    """Renovations for import_listings, or [] when the text names no known type
    (the row then goes to the n8n Analyzer as text)."""
    primary = " ".join(p for p in (bulletin.get("extra"), details.get("toimenpide")) if p)
    secondary = (details.get("lisaselvitykset") or "")[:_DETAIL_CHARS]
    found: dict[str, int] = {}
    for pattern, name in _TYPE_RULES:
        if primary and pattern.search(primary):
            found[name] = _CONFIDENCE_PDF
    if not found:
        for pattern, name in _TYPE_RULES:
            if secondary and pattern.search(secondary):
                found.setdefault(name, _CONFIDENCE_DETAIL)
    work = bulletin.get("work", "")
    if not found and "energiakaivo" in work.lower():
        found["Lämmitystaparemontti"] = _CONFIDENCE_PDF
    if not found and not primary and not secondary:
        # no decision text available: fall back to the bulletin's category
        for pattern, name in _TYPE_RULES:
            if pattern.search(work):
                found[name] = _CONFIDENCE_FEED
                break
    if len(found) > 1:
        found.pop("Muu remontti", None)  # a named type says more than "other"
    timing = str(work_year(bulletin.get("decided_at")) or "")
    what = "; ".join(p for p in (details.get("toimenpide"), details.get("lisaselvitykset")) if p) or work
    decided = bulletin.get("decided_at")
    # "lupa myönnetty" makes app/listings/stages.py read the renovation as decided
    when = f" {decided.day}.{decided.month}.{decided.year}" if decided else ""
    evidence = f"Lupa myönnetty{when}: {what}"
    return [
        {"remonttityyppi": name, "confidence": conf, "timing": timing, "evidence": evidence[:2000]}
        for name, conf in found.items()
    ]


def is_single_flat(bulletin: dict, details: dict) -> bool:
    text = " ".join((bulletin.get("extra") or "", details.get("toimenpide") or "", details.get("lisaselvitykset") or ""))
    return bool(_SINGLE_FLAT.search(text))


def work_year(decided_at: datetime | None) -> int | None:
    """Permits granted in the autumn are mostly built the next year."""
    if not decided_at:
        return None
    return decided_at.year + 1 if decided_at.month >= 10 else decided_at.year


# --------------------------------------------------------------------------- Ryhti


def _quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def fetch_buildings(property_ids: list[str]) -> dict[str, list[dict]]:
    """kiinteistötunnus -> buildings on it (Ryhti open data)."""
    out: dict[str, list[dict]] = {}
    ids = sorted({p for p in property_ids if p})
    for i in range(0, len(ids), 60):
        part = ids[i : i + 60]
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typeNames": "ryhti_building:avoimet_rakennukset",
            "outputFormat": "application/json",
            "count": 2000,
            "CQL_FILTER": f"sijaintikiinteisto IN ({','.join(_quote(p) for p in part)})",
        }
        data = _get_json(RYHTI_WFS, params) or {}
        for feature in data.get("features") or []:
            props = feature.get("properties") or {}
            if props.get("elinkaaren_tila") in ("Purettu", "Poistettu"):
                continue
            out.setdefault(props.get("sijaintikiinteisto"), []).append(props)
    return out


def housing_company_building(buildings: list[dict]) -> dict | None:
    """The property's apartment building (Kerrostalo) or rowhouse (Pientalo with
    3+ flats) - i.e. something a taloyhtiö owns. Omakotitalot and business
    buildings are not catalogue targets."""
    best = None
    for b in buildings:
        usage = b.get("paaasiallinen_kayttotarkoitus")
        flats = b.get("huoneistojen_lukumaara") or 0
        if usage == "Kerrostalo":
            kind = "Kerrostalo"
        elif usage == "Pientalo" and flats >= 3:
            kind = "Rivitalo"
        else:
            continue
        candidate = {**b, "_kind": kind}
        if best is None or (kind == "Kerrostalo" and best["_kind"] != "Kerrostalo"):
            best = candidate
    return best


# --------------------------------------------------------------------------- regions

_region_cache: dict[str, str] = {}


def region_for(kuntanumero: str) -> str | None:
    if not _region_cache:
        year = datetime.now(timezone.utc).year
        for y in (year, year - 1):
            try:
                data = _get_json(STAT_KUNTA_MAAKUNTA.format(year=y))
            except PermitFeedError as exc:
                logger.warning("Municipality-region classification unavailable: %s", exc)
                data = None
            for item in data or []:
                match = re.search(r"/maps/(\d{3})/(\d{2})", item if isinstance(item, str) else json.dumps(item))
                if match and match.group(2) in MAAKUNNAT:
                    _region_cache[match.group(1)] = MAAKUNNAT[match.group(2)]
            if _region_cache:
                break
    return _region_cache.get(str(kuntanumero or "").zfill(3))


# --------------------------------------------------------------------------- PRH

_HOUSING_FORMS = {"2", "10"}  # asunto-osakeyhtiö, keskinäinen kiinteistöosakeyhtiö
_prh_cache: dict[str, list[dict]] = {}


def _fold(value) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _company_name(company: dict) -> str | None:
    names = [n for n in company.get("names") or [] if str(n.get("type")) == "1" and not n.get("endDate")]
    return names[0]["name"] if names else None


def _active_housing_company(company: dict) -> bool:
    forms = {str(f.get("type")) for f in company.get("companyForms") or [] if not f.get("endDate")}
    return bool(forms & _HOUSING_FORMS) and not company.get("endDate") and str(
        company.get("tradeRegisterStatus") or "1"
    ) in ("", "1")


def prh_search(street: str) -> list[dict]:
    key = _fold(street)
    if key not in _prh_cache:
        try:
            data = _get_json(PRH_COMPANIES, {"name": street}) or {}
        except PermitFeedError as exc:
            logger.warning("PRH lookup failed for %s: %s", street, exc)
            data = {}
        _prh_cache[key] = [c for c in data.get("companies") or [] if _active_housing_company(c)]
        time.sleep(0.3)
    return _prh_cache[key]


def _number_in(text: str, number: int) -> bool:
    match = re.match(r"(\d+)(?:-(\d+))?", text or "")
    if not match:
        return False
    low = int(match.group(1))
    return low <= number <= int(match.group(2) or low)


def _in_municipality(company: dict, municipality: str) -> bool:
    return municipality in {
        str(po.get("municipalityCode") or "").zfill(3)
        for a in company.get("addresses") or []
        for po in a.get("postOffices") or []
        if po.get("municipalityCode")
    }


def _has_any_municipality(company: dict) -> bool:
    return any(po.get("municipalityCode") for a in company.get("addresses") or [] for po in a.get("postOffices") or [])


def _letter_after(text: str) -> str:
    """'11b' / '11 B' -> 'b'; '11', '18-20', '10-12 tampere' -> ''."""
    match = re.match(r"\d+(?:-\d+)?\s*([a-zåäö])(?![a-zåäö])", text or "", re.I)
    return match.group(1).lower() if match else ""


def find_housing_company(address: str, municipality: str) -> dict | None:
    """Housing company whose name or visiting address is the building's street
    address ("Asunto Oy Irjalankatu 18-20" covers 19). A company registered in
    another municipality is never used; an unambiguous name match with no address
    on record at all is accepted."""
    match = re.match(r"(.+?)\s+(\d+.*)$", (address or "").strip())
    if not match:
        return None
    street, rest = match.group(1), match.group(2)
    number = int(re.match(r"\d+", rest).group(0))
    letter = _letter_after(rest)
    street_key = _fold(street)
    candidates = []
    for company in prh_search(street):
        raw_name = _company_name(company) or ""
        name = re.sub(r"[^a-z0-9 -]", "", unicodedata.normalize("NFKD", raw_name.lower()))
        compact = name.replace(" ", "")
        idx = compact.find(street_key)
        if idx >= 0:
            tail = compact[idx + len(street_key) :]
            # staircase letter in the name, e.g. "Asunto Oy Ulvilantie 11 a"
            first_digit = re.search(r"\d", name)
            name_letter = _letter_after(name[first_digit.start() :]) if first_digit else ""
            if _number_in(tail, number) and not (letter and name_letter and letter != name_letter):
                candidates.append(company)
                continue
        for a in company.get("addresses") or []:
            entrance = f"{a.get('buildingNumber') or ''} {a.get('entrance') or ''}".strip()
            if (
                a.get("type") == 1
                and _fold(a.get("street")) == street_key
                and _number_in(entrance, number)
                and not (letter and _letter_after(entrance) and _letter_after(entrance) != letter)
                and _in_municipality(company, municipality)
            ):
                candidates.append(company)
                break
    local = [c for c in candidates if _in_municipality(c, municipality)]
    if local:
        return local[0]
    unplaced = [c for c in candidates if not _has_any_municipality(c)]
    return unplaced[0] if len(candidates) == 1 and unplaced else None


# --------------------------------------------------------------------------- registry
#
# The PRH API is searched by name only, so it finds "As Oy Sisaruskuja 8" but
# not "Asunto Oy Sisarukset" registered at Sisaruskuja 8. The local register
# (app/registry: PRH housing companies with their street addresses, Ryhti
# buildings linked to companies) fills in, and grows every night.

# address registered for more companies than this is a property manager's office
_OFFICE_COMPANIES = 1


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
    """The housing company the register has linked to this Ryhti building."""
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


def registry_company_for_address(address: str | None, town: str | None) -> dict | None:
    """The one housing company registered at this street address in this
    municipality (PRH visiting address). An address shared by several
    companies is a property manager's office and names nobody; so does a
    company whose name places it in another town or at another address."""
    from app.listings.housing import fold
    from app.listings.identity import address_key
    from app.registry.models import RegistryHousingCompany
    from app.registry.sync import name_address_keys, name_town

    parts = _street_parts(address)
    if not parts or not town:
        return None
    street, low, high, letter = parts
    prefix = re.match(r"\s*(\S+)", address).group(1)
    rows = RegistryHousingCompany.query.filter(
        func.lower(RegistryHousingCompany.municipality) == town.strip().lower(),
        RegistryHousingCompany.street.ilike(f"{prefix}%"),
    ).all()
    at_address = []
    for company in rows:
        theirs = _street_parts(company.street)
        if not theirs or theirs[0] != street or theirs[2] < low or theirs[1] > high:
            continue
        at_address.append((company, theirs[3]))
    if len(at_address) != _OFFICE_COMPANIES:
        return None
    company, their_letter = at_address[0]
    if letter and their_letter and letter != their_letter:
        return None
    placed = name_town(company.name)
    if placed and placed != fold(town):
        return None
    named_keys = name_address_keys(company.name)
    if named_keys and not any(address_key(street, n) in named_keys for n in range(low, high + 1)):
        return None
    return _named(company.name, company.business_id)


def name_housing_company(bulletin: dict, building: dict) -> dict | None:
    """{"name", "business_id"} of the building's housing company: PRH by
    name, then the register by building, then by registered address."""
    company = find_housing_company(bulletin["address"], str(bulletin["kuntanumero"]).zfill(3))
    if company:
        return _named(_company_name(company), (company.get("businessId") or {}).get("value"))
    try:
        return registry_company_for_building(building.get("pysyva_rakennustunnus")) or registry_company_for_address(
            bulletin["address"], building.get("kunta")
        )
    except SQLAlchemyError:
        logger.warning("Register lookup failed for %s", bulletin["address"], exc_info=True)
        return None


def name_unnamed_listings(*, log=logger.info) -> int:
    """Daily: name earlier permit targets the register did not know yet (it
    fills up every night). Only the name and Y-tunnus are set; the shared
    taloyhtiö (housing_registry.resolve_listings) and contacts follow from them."""
    from app.extensions import db
    from app.listings.housing import reconcile_company_key
    from app.listings.models import HousingCompany, Listing

    named = 0
    unnamed = Listing.query.filter(
        Listing.source == PERMIT_SOURCE, Listing.is_active.is_(True), Listing.taloyhtio.is_(None)
    ).all()
    for listing in unnamed:
        # the shared taloyhtiö the listing was resolved to may know the name already
        housing = db.session.get(HousingCompany, listing.housing_id) if listing.housing_id else None
        company = (
            {"name": housing.name, "business_id": housing.business_id}
            if housing is not None and housing.name
            else registry_company_for_address(listing.osoite, listing.kaupunki)
        )
        if not company:
            continue
        listing.taloyhtio = company["name"][:255]
        listing.ytunnus = listing.ytunnus or company["business_id"]
        db.session.flush()
        reconcile_company_key(listing)
        named += 1
    db.session.commit()
    if named:
        log(f"Lupakohteita nimetty rekisterin avulla: {named}/{len(unnamed)}.")
    return named


# --------------------------------------------------------------------------- rows


def build_row(
    bulletin: dict, building: dict, details: dict, company: dict | None, maakunta: str, renovations: list[dict]
) -> dict:
    year = str(building.get("valmistumispaivamaara") or "")[:4]
    decided = bulletin.get("decided_at")
    decided_txt = f"{decided.day}.{decided.month}.{decided.year}" if decided else "?"
    flats = building.get("huoneistojen_lukumaara")
    what = "; ".join(p for p in (details.get("toimenpide"), details.get("lisaselvitykset"), bulletin.get("extra")) if p)
    parts = [
        f"Rakentamislupa myönnetty {decided_txt} ({bulletin['work']}).",
        f"Toimenpide: {what}." if what else "",
        f"Kohde: {building['_kind'].lower()} {bulletin['address']}"
        + (f", valmistunut {year}" if year.isdigit() else "")
        + (f", {flats} huoneistoa" if flats else "")
        + ".",
        f"Lämmitys: {building.get('lammitystapa')} / {building.get('lammitysenergian_lahde')}."
        if building.get("lammitystapa")
        else "",
        f"Taloyhtiö {company['name']} (Y-tunnus {company['business_id']})." if company else "",
        f"Lähde: Lupapisteen kuulutus {bulletin['lupatunnus']}; rakennustiedot SYKE Ryhti (CC BY 4.0).",
    ]
    return {
        "external_id": bulletin["id"][:50],
        "taloyhtio": company["name"] if company else None,
        "ytunnus": company["business_id"] if company else None,
        "osoite": bulletin["address"],
        "kaupunki": building.get("kunta") or "",
        "maakunta": maakunta,
        "description": " ".join(p for p in parts if p),
        "renovations": renovations,
        "build_year": year if year.isdigit() else None,
        "building_type": building["_kind"],
        "url": bulletin.get("pdf_url") or bulletin.get("link"),
        "published_at": decided.isoformat() if decided else None,
    }


# --------------------------------------------------------------------------- run


def configured_municipalities(app_config) -> list[str]:
    raw = (app_config.get("PERMIT_FEED_ORGANIZATIONS") or "").strip()
    if not raw or raw.lower() == "all":
        return list(LUPAPISTE_MUNICIPALITIES)
    return [code.strip().split("-")[0].zfill(3) for code in raw.split(",") if code.strip()]


def collect_rows(municipalities: list[str], *, known_ids: set[str] | None = None, log=logger.info) -> dict:
    """Fetch and enrich new renovation bulletins. Returns rows ready for
    import_listings plus counters. Pure data work, no database writes."""
    known_ids = known_ids or set()
    stats = {"feeds": 0, "bulletins": 0, "candidates": 0, "new": 0, "housing": 0, "rows": 0, "named": 0, "errors": 0}
    candidates: list[dict] = []
    for code in municipalities:
        try:
            bulletins = fetch_feed(code)
        except PermitFeedError as exc:
            stats["errors"] += 1
            log(f"Lupapiste {code}-R: {exc}")
            continue
        stats["feeds"] += 1
        stats["bulletins"] += len(bulletins)
        for b in bulletins:
            if not is_candidate(b):
                continue
            stats["candidates"] += 1
            if b["id"][:50] in known_ids:
                continue
            candidates.append(b)
        time.sleep(0.2)
    stats["new"] = len(candidates)
    if not candidates:
        return {"rows": [], "stats": stats}

    buildings = fetch_buildings([b["kiinteistotunnus"] for b in candidates])
    rows = []
    seen: set[str] = set()
    for b in candidates:
        building = housing_company_building(buildings.get(b["kiinteistotunnus"], []))
        if not building:
            continue
        maakunta = region_for(b["kuntanumero"] or b["kiinteistotunnus"][:3])
        if not maakunta:
            continue
        stats["housing"] += 1
        details = fetch_pdf_details(b["pdf_url"])
        if is_single_flat(b, details):
            continue
        renovations = classify(b, details)
        decision_text = " ".join((b["extra"], details["toimenpide"], details["lisaselvitykset"]))
        if not renovations and _SIGN_ONLY.search(decision_text):
            continue  # a sign or advert on the facade, not a renovation
        company = name_housing_company(b, building)
        row = build_row(b, building, details, company, maakunta, renovations)
        if row["external_id"] in seen:
            continue
        seen.add(row["external_id"])
        stats["named"] += bool(company)
        rows.append(row)
    stats["rows"] = len(rows)
    return {"rows": rows, "stats": stats}


def run_permit_feed(*, municipalities: list[str] | None = None, dry_run: bool = False, log=logger.info) -> dict:
    """Fetch new permit bulletins and import them into the catalogue."""
    from flask import current_app

    from app.listings.import_services import MAX_IMPORT_ROWS, import_listings
    from app.listings.models import Listing

    municipalities = municipalities or configured_municipalities(current_app.config)
    known = {
        external_id
        for (external_id,) in Listing.query.with_entities(Listing.external_id).filter(Listing.source == PERMIT_SOURCE)
    }
    collected = collect_rows(municipalities, known_ids=known, log=log)
    rows, stats = collected["rows"], collected["stats"]
    result = {"stats": stats, "import": None, "rows": rows if dry_run else None, "renamed": 0}
    if dry_run:
        return result
    if rows:
        totals = {"created": 0, "updated": 0, "analysed": 0, "queued": 0, "matches": 0, "leads_created": 0, "errors": []}
        for i in range(0, len(rows), MAX_IMPORT_ROWS):
            part = import_listings(rows[i : i + MAX_IMPORT_ROWS], source=PERMIT_SOURCE)
            for key, value in part.items():
                totals[key] = totals[key] + value
        result["import"] = totals
    # earlier targets the register did not know yet
    result["renamed"] = name_unnamed_listings(log=log)
    return result
