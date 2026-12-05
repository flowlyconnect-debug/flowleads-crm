"""Oikotie / property metadata display helpers for lead detail."""

PROPERTY_INFO_FIELDS: tuple[tuple[str, str, bool], ...] = (
    ("taloyhtio", "Taloyhtiö", False),
    ("isannoitsija_yritys", "Isännöitsijäyritys", False),
    ("isannoitsija_puh", "Isännöitsijän puhelin", False),
    ("isannoitsija_email", "Isännöitsijän sähköposti", False),
    ("isannoitsija_henkilo", "Isännöitsijä (henkilö)", False),
    ("taloyhtio_ytunnus", "Taloyhtiön Y-tunnus", False),
    ("isannoitsija_ytunnus", "Y-tunnus", False),
    ("isannointitoimisto_ytunnus", "Isännöintitoimiston Y-tunnus", False),
    ("isannointitoimisto_osoite", "Isännöintitoimiston osoite", False),
    ("isannointitoimisto_puh", "Isännöintitoimiston vaihde", False),
    ("isannointitoimisto_www", "Isännöintitoimiston verkkosivut", True),
    ("hallitus_pj", "Hallituksen puheenjohtaja", False),
    ("hallitus_pj_puh", "Puheenjohtajan puhelin", False),
    ("hallitus_pj_email", "Puheenjohtajan sähköposti", False),
    ("huoltoyhtio", "Huoltoyhtiö", False),
    ("huoltoyhtio_puh", "Huoltoyhtiön puhelin", False),
    ("huoltoyhtio_email", "Huoltoyhtiön sähköposti", False),
    ("remonttityyppi", "Remonttityyppi", False),
    ("tulevat_remontit", "Tulevat remontit", False),
    ("kaupunki", "Kaupunki", False),
    ("osoite", "Osoite", False),
    ("hinta", "Hinta", False),
    ("talotyyppi", "Talotyyppi", False),
    ("rakennusvuosi", "Rakennusvuosi", False),
    ("asuntoja", "Asuntoja", False),
    ("remontin_ajankohta", "Remontin ajankohta", False),
)
# The listing's own address (oikotie_url / lahde_url) stays in the lead data
# for the CRM's own use but is never shown to the customer.


def _has_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def get_property_info_rows(ai_contact_info: dict | None) -> list[dict]:
    """Return non-empty property fields for CRM detail display."""
    if not ai_contact_info:
        return []

    rows: list[dict] = []
    for key, label, is_url in PROPERTY_INFO_FIELDS:
        value = ai_contact_info.get(key)
        if not _has_value(value):
            continue
        text = str(value).strip()
        row: dict = {"key": key, "label": label, "value": text}
        if is_url:
            row["is_url"] = True
            if not text.lower().startswith(("http://", "https://")):
                row["is_url"] = False  # never a javascript: or relative link
                rows.append(row)
                continue
            row["link_text"] = {"oikotie_url": "Avaa Oikotiessä", "isannointitoimisto_www": "Avaa verkkosivut"}.get(
                key, "Avaa lähde"
            )
        else:
            row["is_url"] = False
        rows.append(row)
    return rows
