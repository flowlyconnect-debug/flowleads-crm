"""Ryhti building permits -> FlowLeads listing CSV (kokeilu).

Hakee SYKE:n Ryhti-rajapinnasta tuoreet rakennusluvat (oletuksena kerros- ja
rivitalojen "Muu muutostyö" -luvat), täydentää ne rakennuksen tiedoilla
(valmistumisvuosi, huoneistomäärä) ja osoitteella, päättelee maakunnan
kuntakoodista (Tilastokeskuksen luokitusrajapinta) ja yrittää löytää
taloyhtiön PRH:n avoimesta YTJ-rajapinnasta katuosoitteen perusteella.

Tulos on CSV, jonka voi viedä sellaisenaan /admin/catalogue -sivun
CSV-tuonnilla (app/listings/import_services.py).

Kaikki lähteet ovat avointa dataa (CC BY 4.0), ei API-avaimia. Vain
vakiokirjasto, joten skriptiä ei tarvitse ajaa sovelluksen virtuaaliympäristössä.

Esimerkit:
    python scripts/ryhti_permits_to_csv.py --since 2026-09-01 -o ryhti.csv
    python scripts/ryhti_permits_to_csv.py --since 2026-06-01 --kunta Tampere --kunta Helsinki
    python scripts/ryhti_permits_to_csv.py --since 2026-06-01 --only-matched --remonttityyppi ""

Huomio: luvasta ei näe, mikä remontti on kyseessä. Oletuksena rivit saavat
remonttityypin "Muu remontti" (--varmuus 50). Tyhjä --remonttityyppi jättää
tyypin pois, jolloin rivi menee n8n Analyzerille tekstin perusteella.
"""

from __future__ import annotations

import argparse
import csv
import http.client
import json
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

RYHTI_WFS = "https://paikkatiedot.ymparisto.fi/geoserver/ryhti_building/wfs"
PRH_COMPANIES = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies"
STAT_KUNTA_MAAKUNTA = (
    "https://data.stat.fi/api/classifications/v2/correspondenceTables/"
    "kunta_1_{year}0101%23maakunta_1_{year}0101/maps?lang=fi&format=json"
)
USER_AGENT = "flowleads-ryhti-import/0.1"

# Tilastokeskuksen maakuntakoodit -> FINNISH_REGIONS-nimet (Ahvenanmaa 21 puuttuu tarkoituksella).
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

# Taloyhtiömuodot PRH:n koodistossa: 2 = asunto-osakeyhtiö, 10 = keskinäinen kiinteistöosakeyhtiö.
HOUSING_COMPANY_FORMS = {"2", "10"}

CSV_COLUMNS = (
    "taloyhtio",
    "osoite",
    "kaupunki",
    "maakunta",
    "remonttityyppi",
    "varmuus",
    "ajankohta",
    "teksti",
    "rakennusvuosi",
    "talotyyppi",
    "julkaistu",
    "tunniste",
)


# --------------------------------------------------------------------------- http


def _get_json(url: str, params: dict | None = None, *, retries: int = 3):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    last_error = None
    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=120) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            last_error = exc
        except (urllib.error.URLError, http.client.HTTPException, OSError, json.JSONDecodeError) as exc:
            last_error = exc
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Haku epäonnistui: {url[:200]} ({last_error})")


def _quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _wfs(type_name: str, cql: str, *, page_size: int = 1000, sort_by: str | None = None) -> list[dict]:
    """All features matching a CQL filter, paged."""
    features: list[dict] = []
    start = 0
    while True:
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typeNames": f"ryhti_building:{type_name}",
            "outputFormat": "application/json",
            "count": page_size,
            "startIndex": start,
            "CQL_FILTER": cql,
        }
        if sort_by:
            params["sortBy"] = sort_by
        data = _get_json(RYHTI_WFS, params) or {}
        batch = [f.get("properties") or {} for f in data.get("features") or []]
        features.extend(batch)
        if len(batch) < page_size:
            return features
        start += page_size


def _wfs_in(type_name: str, field: str, values: list[str], *, chunk: int = 80) -> list[dict]:
    rows: list[dict] = []
    values = sorted(set(v for v in values if v))
    for i in range(0, len(values), chunk):
        part = values[i : i + chunk]
        cql = f"{field} IN ({','.join(_quote(v) for v in part)})"
        rows.extend(_wfs(type_name, cql, page_size=1000))
    return rows


# --------------------------------------------------------------------------- data


def fetch_permits(since: str, toimenpiteet: list[str], kunnat: list[str], tilat: set[str]) -> list[dict]:
    clauses = [f"paatospaivamaara >= {_quote(since)}"]
    clauses.append("(" + " OR ".join(f"toimenpiteen_laji = {_quote(t)}" for t in toimenpiteet) + ")")
    clauses.append("(paaasiallinen_kayttotarkoitus = 'Kerrostalo' OR paaasiallinen_kayttotarkoitus = 'Pientalo')")
    if kunnat:
        clauses.append("(" + " OR ".join(f"lupapaatoksen_kunta = {_quote(k)}" for k in kunnat) + ")")
    rows = _wfs("avoimet_lupa_rakennukset", " AND ".join(clauses), sort_by="pysyva_lupatunnus")
    return [r for r in rows if r.get("toimenpiteen_tila") in tilat]


def fetch_buildings(building_ids: list[str]) -> dict[str, dict]:
    """pysyvä rakennustunnus -> rakennus. Lupa- ja rakennusaineistoilla on eri
    rakennusavain, joten ne yhdistetään pysyvällä rakennustunnuksella."""
    return {r["pysyva_rakennustunnus"]: r for r in _wfs_in("avoimet_rakennukset", "pysyva_rakennustunnus", building_ids)}


def fetch_addresses(keys: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for row in _wfs_in("open_address", "building_key", keys):
        out.setdefault(row.get("building_key"), []).append(row)
    for rows in out.values():
        rows.sort(key=lambda r: (r.get("address_number") or 99, r.get("address_fin") or ""))
    return out


def fetch_region_map() -> dict[str, str]:
    """kuntakoodi -> maakunnan nimi."""
    for year in (date.today().year, date.today().year - 1):
        data = _get_json(STAT_KUNTA_MAAKUNTA.format(year=year))
        if not data:
            continue
        mapping = {}
        for item in data:
            # Vastaus on lista URL-osoitteita, joiden lopussa .../maps/<kunta>/<maakunta>.
            text = item if isinstance(item, str) else json.dumps(item)
            match = re.search(r"/maps/(\d{3})/(\d{2})", text)
            if match and match.group(2) in MAAKUNNAT:
                mapping[match.group(1)] = MAAKUNNAT[match.group(2)]
        if mapping:
            return mapping
    raise RuntimeError("Kunta-maakunta-luokitusta ei saatu Tilastokeskukselta.")


# --------------------------------------------------------------------------- PRH


def _fold(value) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _company_name(company: dict) -> str | None:
    names = [n for n in company.get("names") or [] if str(n.get("type")) == "1" and not n.get("endDate")]
    return names[0]["name"] if names else None


def _is_active_housing_company(company: dict) -> bool:
    forms = {str(f.get("type")) for f in company.get("companyForms") or [] if not f.get("endDate")}
    if not forms & HOUSING_COMPANY_FORMS:
        return False
    if company.get("endDate"):
        return False
    status = str((company.get("tradeRegisterStatus") or "")).strip()
    return status in ("", "1")


_prh_cache: dict[str, list[dict]] = {}


def _prh_search(street: str) -> list[dict]:
    key = _fold(street)
    if key not in _prh_cache:
        try:
            data = _get_json(PRH_COMPANIES, {"name": street}) or {}
        except RuntimeError as exc:  # yksi epäonnistunut haku ei kaada koko ajoa
            print(f"PRH-haku epäonnistui ({street}): {exc}", file=sys.stderr)
            data = {}
        _prh_cache[key] = [c for c in data.get("companies") or [] if _is_active_housing_company(c)]
        time.sleep(0.3)  # kohteliaisuusviive avoimelle rajapinnalle
    return _prh_cache[key]


def _number_in(text: str, number: int) -> bool:
    """'19' / '18-20' / '4 A' sisältää numeron 19 / 19 / 4."""
    match = re.match(r"(\d+)(?:-(\d+))?", text or "")
    if not match:
        return False
    low = int(match.group(1))
    high = int(match.group(2)) if match.group(2) else low
    return low <= number <= high


def _in_municipality(company: dict, municipality: str) -> bool:
    codes = {
        str(po.get("municipalityCode") or "").zfill(3)
        for a in company.get("addresses") or []
        for po in a.get("postOffices") or []
        if po.get("municipalityCode")
    }
    return municipality in codes


def find_housing_company(addresses: list[dict]) -> dict | None:
    """Saman kunnan taloyhtiö, jonka nimi tai käyntiosoite vastaa jotakin
    rakennuksen osoitetta. Nimi "Asunto Oy Irjalankatu 18-20" kattaa numerot 18-20."""
    for addr in addresses:
        street = addr.get("address_name_fin")
        number = addr.get("number_part_of_address_number")
        municipality = str(addr.get("municipality_number") or "").zfill(3)
        if not street or number is None:
            continue
        street_key = _fold(street)
        candidates = []
        for company in _prh_search(street):
            name = re.sub(r"[^a-z0-9-]", "", unicodedata.normalize("NFKD", (_company_name(company) or "").lower()))
            idx = name.find(street_key)
            if idx >= 0 and _number_in(name[idx + len(street_key) :], int(number)):
                candidates.append(company)
                continue
            for a in company.get("addresses") or []:
                if a.get("type") == 1 and _fold(a.get("street")) == street_key:
                    if _number_in(str(a.get("buildingNumber") or ""), int(number)) and _in_municipality(
                        company, municipality
                    ):
                        candidates.append(company)
                        break
        # Saman kunnan taloyhtiö ensin. Isännöitsijän osoite voi olla muualla,
        # joten muuten kelpaa nimi, joka on yksiselitteinen koko maassa.
        local = [c for c in candidates if _in_municipality(c, municipality)]
        if local:
            return local[0]
        if len(candidates) == 1:
            return candidates[0]
    return None


# --------------------------------------------------------------------------- rows


def _year(value) -> str:
    return str(value)[:4] if value and str(value)[:4].isdigit() else ""


def _date(value) -> str:
    return str(value)[:10] if value else ""


def building_type(permit: dict, building: dict) -> str | None:
    usage = building.get("paaasiallinen_kayttotarkoitus") or permit.get("paaasiallinen_kayttotarkoitus")
    if usage == "Kerrostalo":
        return "Kerrostalo"
    apartments = building.get("huoneistojen_lukumaara") or permit.get("huoneistojen_lukumaara") or 0
    if usage == "Pientalo" and apartments >= 3:
        return "Rivitalo"
    return None  # omakoti- ja paritalot eivät ole taloyhtiöiden remontteja


def build_row(permit, building, addresses, regions, company, args) -> dict | None:
    talotyyppi = building_type(permit, building)
    if not talotyyppi or not addresses:
        return None
    addr = addresses[0]
    maakunta = regions.get(str(addr.get("municipality_number") or "").zfill(3))
    if not maakunta:
        return None
    rakennusvuosi = _year(building.get("valmistumispaivamaara"))
    tila = permit.get("toimenpiteen_tila")
    if tila == "Aloitettu":
        ajankohta = f"käynnissä (aloitettu {_date(permit.get('aloittamispaivamaara'))})"
    elif tila == "Valmistunut":
        ajankohta = f"valmistunut {_date(permit.get('valmistumispaivamaara'))}"
    else:
        ajankohta = f"lupa myönnetty {_date(permit.get('paatospaivamaara'))}"
    osoitteet = ", ".join(dict.fromkeys(a.get("address_fin") for a in addresses if a.get("address_fin")))
    huoneistot = building.get("huoneistojen_lukumaara")
    parts = [
        f"Rakennuslupa ({permit.get('toimenpiteen_laji')}, {tila.lower() if tila else 'tila tuntematon'}) "
        f"myönnetty {_date(permit.get('paatospaivamaara'))}: {talotyyppi.lower()} {osoitteet}, "
        f"{permit.get('lupapaatoksen_kunta') or ''}.",
        f"Valmistunut {rakennusvuosi}." if rakennusvuosi else "",
        f"{building.get('kerrosluku')} kerrosta, {huoneistot} huoneistoa." if huoneistot else "",
        f"Lämmitys: {building.get('lammitystapa')} / {building.get('lammitysenergian_lahde')}."
        if building.get("lammitystapa")
        else "",
        f"Julkisivu: {building.get('julkisivumateriaali')}." if building.get("julkisivumateriaali") else "",
        f"Taloyhtiö {_company_name(company)} (Y-tunnus {company['businessId']['value']})." if company else "",
        f"Lähde: Ryhti, lupatunnus {permit.get('pysyva_lupatunnus')}, rakennustunnus {permit.get('pysyva_rakennustunnus')}.",
    ]
    return {
        "taloyhtio": _company_name(company) if company else "",
        "osoite": addr.get("address_fin") or "",
        "kaupunki": permit.get("lupapaatoksen_kunta") or (addr.get("postal_office_fin") or "").title(),
        "maakunta": maakunta,
        "remonttityyppi": args.remonttityyppi,
        "varmuus": args.varmuus if args.remonttityyppi else "",
        "ajankohta": ajankohta,
        "teksti": " ".join(p for p in parts if p),
        "rakennusvuosi": rakennusvuosi,
        "talotyyppi": talotyyppi,
        "julkaistu": _date(permit.get("paatospaivamaara")),
        "tunniste": f"ryhti:{permit.get('pysyva_lupatunnus')}:{permit.get('pysyva_rakennustunnus')}",
    }


# --------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", required=True, help="Lupapäätökset tästä päivästä alkaen (YYYY-MM-DD).")
    parser.add_argument("--kunta", action="append", default=[], help="Rajaa kuntaan (voi toistaa).")
    parser.add_argument(
        "--toimenpide", action="append", default=None, help='Toimenpiteen laji (oletus "Muu muutostyö"; voi toistaa).'
    )
    parser.add_argument("--include-valmistuneet", action="store_true", help="Ota mukaan jo valmistuneet työt.")
    parser.add_argument("--min-rakennusvuosi", type=int, default=None)
    parser.add_argument("--max-rakennusvuosi", type=int, default=None)
    parser.add_argument("--remonttityyppi", default="Muu remontti", help='Tyhjä = rivi menee Analyzerille.')
    parser.add_argument("--varmuus", type=int, default=50)
    parser.add_argument("--no-prh", action="store_true", help="Älä hae taloyhtiöitä PRH:sta.")
    parser.add_argument("--only-matched", action="store_true", help="Vain rivit, joille löytyi taloyhtiö.")
    parser.add_argument("-o", "--output", default="-", help="CSV-tiedosto (oletus stdout).")
    args = parser.parse_args(argv)

    tilat = {"Suunniteltu", "Aloitettu"} | ({"Valmistunut"} if args.include_valmistuneet else set())
    toimenpiteet = args.toimenpide or ["Muu muutostyö"]

    log = lambda msg: print(msg, file=sys.stderr, flush=True)  # noqa: E731
    permits = fetch_permits(args.since, toimenpiteet, args.kunta, tilat)
    log(f"Lupia: {len(permits)}")
    # Sama rakennus voi saada monta lupaa: pidä uusin.
    latest: dict[str, dict] = {}
    for p in permits:
        key = p.get("pysyva_rakennustunnus")
        if key and (key not in latest or (p.get("paatospaivamaara") or "") > (latest[key].get("paatospaivamaara") or "")):
            latest[key] = p
    keys = list(latest)
    buildings = fetch_buildings(keys)
    addresses_by_avain = fetch_addresses([b.get("rakennusavain") for b in buildings.values()])
    addresses = {tunnus: addresses_by_avain.get(b.get("rakennusavain"), []) for tunnus, b in buildings.items()}
    regions = fetch_region_map()
    log(f"Rakennuksia: {len(keys)}, rakennustietoja: {len(buildings)}, osoitteellisia: {len(addresses)}")

    rows, matched, skipped = [], 0, 0
    for key, permit in latest.items():
        building = buildings.get(key, {})
        addrs = addresses.get(key, [])
        year = _year(building.get("valmistumispaivamaara"))
        if args.min_rakennusvuosi and (not year or int(year) < args.min_rakennusvuosi):
            skipped += 1
            continue
        if args.max_rakennusvuosi and (not year or int(year) > args.max_rakennusvuosi):
            skipped += 1
            continue
        if not building_type(permit, building) or not addrs:
            skipped += 1
            continue
        company = None if args.no_prh else find_housing_company(addrs)
        if args.only_matched and not company:
            skipped += 1
            continue
        row = build_row(permit, building, addrs, regions, company, args)
        if not row:
            skipped += 1
            continue
        matched += bool(company)
        rows.append(row)

    # Taloyhtiöllä voi olla monta rakennusta samassa osoitteessa: yksi rivi per
    # taloyhtiö (tai osoite, jos taloyhtiötä ei löytynyt), uusin lupa voittaa.
    rows.sort(key=lambda r: r["julkaistu"], reverse=True)
    unique: dict[tuple, dict] = {}
    for row in rows:
        unique.setdefault((row["kaupunki"], row["taloyhtio"] or row["osoite"]), row)
    rows = list(unique.values())
    matched = sum(1 for r in rows if r["taloyhtio"])
    out = sys.stdout if args.output == "-" else open(args.output, "w", newline="", encoding="utf-8-sig")
    try:
        writer = csv.DictWriter(out, fieldnames=CSV_COLUMNS, delimiter=";")
        writer.writeheader()
        writer.writerows(rows)
    finally:
        if out is not sys.stdout:
            out.close()
    log(f"Rivejä: {len(rows)} (taloyhtiö löytyi {matched}), ohitettu {skipped}")
    if len(rows) > 2000:
        log("Huom: CSV-tuonti ottaa enintään 2000 riviä kerralla. Rajaa --since tai --kunta.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
