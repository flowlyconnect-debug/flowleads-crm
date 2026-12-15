"""Every mainland municipality (kunta) of Finland by maakunta, 2025 division
(Kuhmoinen in Pirkanmaa, Iitti in Päijät-Häme, Heinävesi in Pohjois-Karjala).
The Kohteet filter offers all of them once a maakunta is chosen; place names
that occur in the listings themselves (villages, old municipality names) are
added to the list on top of these. Keys match `constants.FINNISH_REGIONS`."""

from __future__ import annotations

MUNICIPALITIES_BY_REGION: dict[str, tuple[str, ...]] = {
    "Uusimaa": (
        "Askola", "Espoo", "Hanko", "Helsinki", "Hyvinkää", "Inkoo", "Järvenpää", "Karkkila",
        "Kauniainen", "Kerava", "Kirkkonummi", "Lapinjärvi", "Lohja", "Loviisa", "Myrskylä",
        "Mäntsälä", "Nurmijärvi", "Pornainen", "Porvoo", "Pukkila", "Raasepori", "Sipoo",
        "Siuntio", "Tuusula", "Vantaa", "Vihti",
    ),
    "Varsinais-Suomi": (
        "Aura", "Kaarina", "Kemiönsaari", "Koski Tl", "Kustavi", "Laitila", "Lieto", "Loimaa",
        "Marttila", "Masku", "Mynämäki", "Naantali", "Nousiainen", "Oripää", "Paimio", "Parainen",
        "Pyhäranta", "Pöytyä", "Raisio", "Rusko", "Salo", "Sauvo", "Somero", "Taivassalo", "Turku",
        "Uusikaupunki", "Vehmaa",
    ),
    "Satakunta": (
        "Eura", "Eurajoki", "Harjavalta", "Huittinen", "Jämijärvi", "Kankaanpää", "Karvia",
        "Kokemäki", "Merikarvia", "Nakkila", "Pomarkku", "Pori", "Rauma", "Siikainen", "Säkylä",
        "Ulvila",
    ),
    "Kanta-Häme": (
        "Forssa", "Hattula", "Hausjärvi", "Humppila", "Hämeenlinna", "Janakkala", "Jokioinen",
        "Loppi", "Riihimäki", "Tammela", "Ypäjä",
    ),
    "Pirkanmaa": (
        "Akaa", "Hämeenkyrö", "Ikaalinen", "Juupajoki", "Kangasala", "Kihniö", "Kuhmoinen",
        "Lempäälä", "Mänttä-Vilppula", "Nokia", "Orivesi", "Parkano", "Pirkkala", "Punkalaidun",
        "Pälkäne", "Ruovesi", "Sastamala", "Tampere", "Urjala", "Valkeakoski", "Vesilahti", "Virrat",
        "Ylöjärvi",
    ),
    "Päijät-Häme": (
        "Asikkala", "Hartola", "Heinola", "Hollola", "Iitti", "Kärkölä", "Lahti", "Orimattila",
        "Padasjoki", "Sysmä",
    ),
    "Kymenlaakso": ("Hamina", "Kotka", "Kouvola", "Miehikkälä", "Pyhtää", "Virolahti"),
    "Etelä-Karjala": (
        "Imatra", "Lappeenranta", "Lemi", "Luumäki", "Parikkala", "Rautjärvi", "Ruokolahti",
        "Savitaipale", "Taipalsaari",
    ),
    "Etelä-Savo": (
        "Enonkoski", "Hirvensalmi", "Juva", "Kangasniemi", "Mikkeli", "Mäntyharju", "Pertunmaa",
        "Pieksämäki", "Puumala", "Rantasalmi", "Savonlinna", "Sulkava",
    ),
    "Pohjois-Savo": (
        "Iisalmi", "Joroinen", "Kaavi", "Keitele", "Kiuruvesi", "Kuopio", "Lapinlahti", "Leppävirta",
        "Pielavesi", "Rautalampi", "Rautavaara", "Siilinjärvi", "Sonkajärvi", "Suonenjoki", "Tervo",
        "Tuusniemi", "Varkaus", "Vesanto", "Vieremä",
    ),
    "Pohjois-Karjala": (
        "Heinävesi", "Ilomantsi", "Joensuu", "Juuka", "Kitee", "Kontiolahti", "Lieksa", "Liperi",
        "Nurmes", "Outokumpu", "Polvijärvi", "Rääkkylä", "Tohmajärvi",
    ),
    "Keski-Suomi": (
        "Hankasalmi", "Joutsa", "Jyväskylä", "Jämsä", "Kannonkoski", "Karstula", "Keuruu", "Kinnula",
        "Kivijärvi", "Konnevesi", "Kyyjärvi", "Laukaa", "Luhanka", "Multia", "Muurame", "Petäjävesi",
        "Pihtipudas", "Saarijärvi", "Toivakka", "Uurainen", "Viitasaari", "Äänekoski",
    ),
    "Etelä-Pohjanmaa": (
        "Alajärvi", "Alavus", "Evijärvi", "Ilmajoki", "Isojoki", "Isokyrö", "Karijoki", "Kauhajoki",
        "Kauhava", "Kuortane", "Kurikka", "Lappajärvi", "Lapua", "Seinäjoki", "Soini", "Teuva",
        "Vimpeli", "Ähtäri",
    ),
    "Pohjanmaa": (
        "Kaskinen", "Korsnäs", "Kristiinankaupunki", "Kruunupyy", "Laihia", "Luoto", "Maalahti",
        "Mustasaari", "Närpiö", "Pedersöre", "Pietarsaari", "Uusikaarlepyy", "Vaasa", "Vöyri",
    ),
    "Keski-Pohjanmaa": (
        "Halsua", "Kannus", "Kaustinen", "Kokkola", "Lestijärvi", "Perho", "Toholampi", "Veteli",
    ),
    "Pohjois-Pohjanmaa": (
        "Alavieska", "Haapajärvi", "Haapavesi", "Hailuoto", "Ii", "Kalajoki", "Kempele", "Kuusamo",
        "Kärsämäki", "Liminka", "Lumijoki", "Merijärvi", "Muhos", "Nivala", "Oulainen", "Oulu",
        "Pudasjärvi", "Pyhäjoki", "Pyhäjärvi", "Pyhäntä", "Raahe", "Reisjärvi", "Sievi", "Siikajoki",
        "Siikalatva", "Taivalkoski", "Tyrnävä", "Utajärvi", "Vaala", "Ylivieska",
    ),
    "Kainuu": (
        "Hyrynsalmi", "Kajaani", "Kuhmo", "Paltamo", "Puolanka", "Ristijärvi", "Sotkamo",
        "Suomussalmi",
    ),
    "Lappi": (
        "Enontekiö", "Inari", "Kemi", "Kemijärvi", "Keminmaa", "Kittilä", "Kolari", "Muonio",
        "Pelkosenniemi", "Pello", "Posio", "Ranua", "Rovaniemi", "Salla", "Savukoski", "Simo",
        "Sodankylä", "Tervola", "Tornio", "Utsjoki", "Ylitornio",
    ),
}


def region_municipalities(region: str) -> tuple[str, ...]:
    """The municipalities of one maakunta; empty for an unknown name."""
    return MUNICIPALITIES_BY_REGION.get((region or "").strip(), ())


# Statistics Finland kuntanumero -> municipality name, mainland only (Ahvenanmaa
# left out like above). From geo.stat.fi tilastointialueet:kunta4500k_2026, plus
# Pertunmaa (588), which permits issued before its merger can still carry. Used
# by the permit bulletins to find a building's maakunta without a network call.
MUNICIPALITY_CODES: dict[str, str] = {
    "005": "Alajärvi", "009": "Alavieska", "010": "Alavus", "016": "Asikkala", "018": "Askola",
    "019": "Aura", "020": "Akaa", "046": "Enonkoski", "047": "Enontekiö", "049": "Espoo",
    "050": "Eura", "051": "Eurajoki", "052": "Evijärvi", "061": "Forssa", "069": "Haapajärvi",
    "071": "Haapavesi", "072": "Hailuoto", "074": "Halsua", "075": "Hamina", "077": "Hankasalmi",
    "078": "Hanko", "079": "Harjavalta", "081": "Hartola", "082": "Hattula", "086": "Hausjärvi",
    "090": "Heinävesi", "091": "Helsinki", "092": "Vantaa", "097": "Hirvensalmi", "098": "Hollola",
    "102": "Huittinen", "103": "Humppila", "105": "Hyrynsalmi", "106": "Hyvinkää",
    "108": "Hämeenkyrö", "109": "Hämeenlinna", "111": "Heinola", "139": "Ii", "140": "Iisalmi",
    "142": "Iitti", "143": "Ikaalinen", "145": "Ilmajoki", "146": "Ilomantsi", "148": "Inari",
    "149": "Inkoo", "151": "Isojoki", "152": "Isokyrö", "153": "Imatra", "165": "Janakkala",
    "167": "Joensuu", "169": "Jokioinen", "171": "Joroinen", "172": "Joutsa", "176": "Juuka",
    "177": "Juupajoki", "178": "Juva", "179": "Jyväskylä", "181": "Jämijärvi", "182": "Jämsä",
    "186": "Järvenpää", "202": "Kaarina", "204": "Kaavi", "205": "Kajaani", "208": "Kalajoki",
    "211": "Kangasala", "213": "Kangasniemi", "214": "Kankaanpää", "216": "Kannonkoski",
    "217": "Kannus", "218": "Karijoki", "224": "Karkkila", "226": "Karstula", "230": "Karvia",
    "231": "Kaskinen", "232": "Kauhajoki", "233": "Kauhava", "235": "Kauniainen",
    "236": "Kaustinen", "239": "Keitele", "240": "Kemi", "241": "Keminmaa", "244": "Kempele",
    "245": "Kerava", "249": "Keuruu", "250": "Kihniö", "256": "Kinnula", "257": "Kirkkonummi",
    "260": "Kitee", "261": "Kittilä", "263": "Kiuruvesi", "265": "Kivijärvi", "271": "Kokemäki",
    "272": "Kokkola", "273": "Kolari", "275": "Konnevesi", "276": "Kontiolahti", "280": "Korsnäs",
    "284": "Koski Tl", "285": "Kotka", "286": "Kouvola", "287": "Kristiinankaupunki",
    "288": "Kruunupyy", "290": "Kuhmo", "291": "Kuhmoinen", "297": "Kuopio", "300": "Kuortane",
    "301": "Kurikka", "304": "Kustavi", "305": "Kuusamo", "309": "Outokumpu", "312": "Kyyjärvi",
    "316": "Kärkölä", "317": "Kärsämäki", "320": "Kemijärvi", "322": "Kemiönsaari", "398": "Lahti",
    "399": "Laihia", "400": "Laitila", "402": "Lapinlahti", "403": "Lappajärvi",
    "405": "Lappeenranta", "407": "Lapinjärvi", "408": "Lapua", "410": "Laukaa", "416": "Lemi",
    "418": "Lempäälä", "420": "Leppävirta", "421": "Lestijärvi", "422": "Lieksa", "423": "Lieto",
    "425": "Liminka", "426": "Liperi", "430": "Loimaa", "433": "Loppi", "434": "Loviisa",
    "435": "Luhanka", "436": "Lumijoki", "440": "Luoto", "441": "Luumäki", "444": "Lohja",
    "445": "Parainen", "475": "Maalahti", "480": "Marttila", "481": "Masku", "483": "Merijärvi",
    "484": "Merikarvia", "489": "Miehikkälä", "491": "Mikkeli", "494": "Muhos", "495": "Multia",
    "498": "Muonio", "499": "Mustasaari", "500": "Muurame", "503": "Mynämäki", "504": "Myrskylä",
    "505": "Mäntsälä", "507": "Mäntyharju", "508": "Mänttä-Vilppula", "529": "Naantali",
    "531": "Nakkila", "535": "Nivala", "536": "Nokia", "538": "Nousiainen", "541": "Nurmes",
    "543": "Nurmijärvi", "545": "Närpiö", "560": "Orimattila", "561": "Oripää", "562": "Orivesi",
    "563": "Oulainen", "564": "Oulu", "576": "Padasjoki", "577": "Paimio", "578": "Paltamo",
    "580": "Parikkala", "581": "Parkano", "583": "Pelkosenniemi", "584": "Perho",
    "588": "Pertunmaa", "592": "Petäjävesi", "593": "Pieksämäki", "595": "Pielavesi",
    "598": "Pietarsaari", "599": "Pedersöre", "601": "Pihtipudas", "604": "Pirkkala",
    "607": "Polvijärvi", "608": "Pomarkku", "609": "Pori", "611": "Pornainen", "614": "Posio",
    "615": "Pudasjärvi", "616": "Pukkila", "619": "Punkalaidun", "620": "Puolanka",
    "623": "Puumala", "624": "Pyhtää", "625": "Pyhäjoki", "626": "Pyhäjärvi", "630": "Pyhäntä",
    "631": "Pyhäranta", "635": "Pälkäne", "636": "Pöytyä", "638": "Porvoo", "678": "Raahe",
    "680": "Raisio", "681": "Rantasalmi", "683": "Ranua", "684": "Rauma", "686": "Rautalampi",
    "687": "Rautavaara", "689": "Rautjärvi", "691": "Reisjärvi", "694": "Riihimäki",
    "697": "Ristijärvi", "698": "Rovaniemi", "700": "Ruokolahti", "702": "Ruovesi", "704": "Rusko",
    "707": "Rääkkylä", "710": "Raasepori", "729": "Saarijärvi", "732": "Salla", "734": "Salo",
    "738": "Sauvo", "739": "Savitaipale", "740": "Savonlinna", "742": "Savukoski",
    "743": "Seinäjoki", "746": "Sievi", "747": "Siikainen", "748": "Siikajoki",
    "749": "Siilinjärvi", "751": "Simo", "753": "Sipoo", "755": "Siuntio", "758": "Sodankylä",
    "759": "Soini", "761": "Somero", "762": "Sonkajärvi", "765": "Sotkamo", "768": "Sulkava",
    "777": "Suomussalmi", "778": "Suonenjoki", "781": "Sysmä", "783": "Säkylä", "785": "Vaala",
    "790": "Sastamala", "791": "Siikalatva", "831": "Taipalsaari", "832": "Taivalkoski",
    "833": "Taivassalo", "834": "Tammela", "837": "Tampere", "844": "Tervo", "845": "Tervola",
    "846": "Teuva", "848": "Tohmajärvi", "849": "Toholampi", "850": "Toivakka", "851": "Tornio",
    "853": "Turku", "854": "Pello", "857": "Tuusniemi", "858": "Tuusula", "859": "Tyrnävä",
    "886": "Ulvila", "887": "Urjala", "889": "Utajärvi", "890": "Utsjoki", "892": "Uurainen",
    "893": "Uusikaarlepyy", "895": "Uusikaupunki", "905": "Vaasa", "908": "Valkeakoski",
    "915": "Varkaus", "918": "Vehmaa", "921": "Vesanto", "922": "Vesilahti", "924": "Veteli",
    "925": "Vieremä", "927": "Vihti", "931": "Viitasaari", "934": "Vimpeli", "935": "Virolahti",
    "936": "Virrat", "946": "Vöyri", "976": "Ylitornio", "977": "Ylivieska", "980": "Ylöjärvi",
    "981": "Ypäjä", "989": "Ähtäri", "992": "Äänekoski",
}

_REGION_BY_NAME = {name: region for region, names in MUNICIPALITIES_BY_REGION.items() for name in names}


def region_for_municipality_code(code: str) -> str | None:
    """The maakunta of a kuntanumero ("91" and "091" both work); None if unknown."""
    name = MUNICIPALITY_CODES.get(str(code or "").strip().zfill(3))
    return _REGION_BY_NAME.get(name) if name else None
