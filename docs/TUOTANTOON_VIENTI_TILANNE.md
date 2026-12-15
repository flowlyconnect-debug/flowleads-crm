# Tuotantoon vienti – tilanne ja jatko

Päivitetty 3.12.2026. Tämä on jatkomuistio: kun käyttäjä sanoo
**"Jatka FlowLeadsin tuotantoon vientiä"**, lue tämä tiedosto ja jatka kohdasta
"Seuraavaksi". Päivitä tiedosto, kun kohtia valmistuu.

Liidien tuonti (Oikotie / n8n / CSV) on rajattu tämän työn ulkopuolelle; se tehdään erikseen.

## Tuotantoympäristö (Render, Frankfurt)

| Osa | Nimi | Tunniste |
|---|---|---|
| Web | `flowleads-crm-zv0a` | `srv-dbpm5tuc6qcc73deuce0`, https://flowleads.flowly.fi (oma domain 19.11.2026; vanha https://flowleads-crm-zv0a.onrender.com toimii yhä) |
| Ajastin (worker) | `flowleads-scheduler` | `srv-dbpmkh8u01pc73dqmud0` |
| Postgres 18 | `flowleads-db-zv0a` | `dpg-dbpm566c6qcc73derts0-a`, plan basic_256mb |
| Workspace | Matias's workspace | `tea-dbpm0kuc6qcc73deds50` |

- Molemmat palvelut deployaavat automaattisesti `main`-haarasta. Kirjautumissivu on `/auth/login`.
- Render-liitännällä (MCP) voi lukea palvelut, deployt ja lokit. Kantaan on vain lukuoikeus, ja
  ympäristömuuttujia ei voi lukea. Pyyntölokit (HTTP-statukset) eivät ole saatavilla.
- Komentojen ajo tuotannossa: Renderin dashboard → web-palvelu → Shell. Selaintyökalulla Shell ottaa
  vastaan vain yksittäiset näppäinpainallukset (`key`), ei `type`-syötettä.
- Kannassa 11.11.: 4 organisaatiota, 1 superadmin (2FA päällä), 3 adminia (2FA asettamatta, pakotetaan
  kirjautuessa), 3 hakuprofiilia (2 aktiivista). Liidejä ja kohteita ei ole (ks. alla).

## Tehty 11.11.2026

- Tarkastus: migraatiot ajan tasalla (`f4a5b6c7d8e9`), health-päätepisteet OK, HTTPS-ohjaus ja evästeliput
  kunnossa, julkinen rekisteröinti pois, ei virheitä web-palvelun lokeissa käyttöönoton jälkeen.
- PR #11 mergetty ja tuotannossa:
  - tietoturvaotsakkeet (`app/__init__.py::_register_security_headers`); lomakkeiden upotussivu
    `/forms/<token>/embed` on tarkoituksella ilman `X-Frame-Options`-otsaketta
  - pyyntöraja 16 Mt (`MAX_CONTENT_LENGTH_MB`) ja 413-käsittelijä
  - `healthCheckPath: /api/v1/health` tiedostossa `render.yaml`
  - ajastimen lokitus: apscheduler stdoutiin, varmuuskopioajolle aloitusrivi ja kaatumisen käsittely
  - `flask purge-leads [--with-listings] [--yes]` (`app/leads/purge.py`), oletuksena kuiva-ajo
  - `exports/*.zip` pois gitin seurannasta
- Tuotannosta poistettu käyttäjän pyynnöstä kaikki liidit ja koko kohdekatalogi: 45 liidiä,
  111 aktiviteettia, 45 tehtävää, 64 kohdetta, 44 osumaa. Audit-lokissa `leads_purged`.
- Testit: 669 läpi (`tests/test_security_headers.py`, `tests/test_purge_leads.py` uusina).

## Tehty 11.11.2026 (2): koko järjestelmän kartoitus ja korjaukset

Koko sovellus käytiin läpi selaimella (Playwright) paikallista Postgresia vasten kolmella roolilla
(superadmin, admin, user) sekä koodikatselmuksena. Korjaukset ovat `tests/test_audit_fixes.py`:n ja
päivitettyjen testien takana. Migraatio `a5b6c7d8e9f0` (ALV-oletus 25,5 %, `listing_matches.profile_id`
sallii NULLin).

- Tietoturva: `/api/v1/debug/last-error` oli tuotannossa auki ilman kirjautumista (nyt kiinni, ellei
  `DEBUG_DIAGNOSTICS=true`); kirjautumisen `next`-parametrin avoin uudelleenohjaus; tarjous-PDF:n
  otsake/alatunniste pystyi lukemaan palvelimen tiedostoja (`file://`); yritysrajoitus 2FA-koodille ja
  salasanan palautuspyynnölle.
- Toimimattomat toiminnot: automaation luonti/muokkaus (500), liidin arkistointi, liidin merkitseminen
  hävityksi (liidisivu ja massatoiminto), GDPR-anonymisointi (salasanatarkistus väärin päin, kuukausiajo
  kaatui Postgresissa), tarjouksen summat eivät päivittyneet tallennettaessa, sentit eivät kelvanneet uusille
  tarjousriveille, sähköpostimallin muokkaus loi kaksoiskappaleen, järjestelmämallien esikatselu (404),
  sekvenssin poisto (500), tietosuojaselosteen linkki kaatoi kaiken liidisähköpostin, ajastimen lähettämien
  viestien peruutuslinkki oli `http://None/...`, Mailgunin JSON-webhookit hylättiin, automaation "lähetä
  sähköposti" ja "lisää sekvenssiin" kaatuivat aina, järjestelmäilmoitukset (tarjous hyväksytty, GDPR-vienti)
  lähtivät SMTP:llä väärillä tunnuksilla (nyt Mailgun-API), kolme rikkinäistä "Luo…"-linkkiä.
- Superadmin: valittu organisaatio muistetaan istunnossa (`app/core/tenant.py`), eikä linkki, josta
  `organization_id` puuttuu, pääty enää 400-sivulle; `/dashboard` ilman parametria on organisaation valitsin.
- Navigaatio: sivupalkissa Tarjoukset, Lomakkeet, Sekvenssit ja Automaatiot; adminin asetuksissa Käyttäjät,
  Liidiasetukset, Tarjousasetukset, Kalenteri ja Webhookit (aiemmin ilman linkkiä).
- Kohteet: piilotettu kohde ei palaa toisen profiilin kautta; profiilin poisto säilyttää käsitellyt osumat;
  virheellinen isännöitsijän sähköposti ei enää hukkaa kohdetta; CSV-tuonti hyväksyy pilkulla erotetut
  remonttityypit.
- Kieli ja aika: käyttöliittymän ilmoitukset suomeksi (`app/core/messages_fi.py`, suodatin `fi_msg`),
  järjestelmän sähköpostimallit suomeksi, aikaleimat Suomen ajassa (suodatin `helsinki`), CSV-viennit
  avautuvat suomalaisessa Excelissä (BOM + puolipiste).

Tiedossa olevat, vielä avoimet (ei korjattu tässä):

- Organisaation datavienti (`app/gdpr/exports.py`) kirjoittaa ZIPin ajastimen levylle, jota web ei näe →
  lataus ei toimi Renderissä ennen kuin vienti tallennetaan S3:een. "Luo varmuuskopio nyt" webistä vaatii
  kirjoitusavaimen, jota webillä ei ole.
- Tehtävien eräpäivät tallennetaan käyttäjän kellonaikana ilman aikavyöhykemuunnosta (näkyvät oikein, mutta
  "myöhässä" ja muistutukset laukeavat 2–3 h myöhässä). Korjaus vaatii datamuunnoksen.
- Kojelaudan tehtäväluvut ovat koko organisaation, Tehtävät-sivu näyttää omat; voitettu/hävitty-raportit
  käyttävät `updated_at`-kenttää `stage_changed_at`:n sijaan.
- Sekvenssien avaus-/klikkaustilastot eivät päivity; `lead_no_activity`-automaatio laukeaa joka päivä;
  Slack/Teams-webhookin viestiteksti on aina "Uusi liidi"; automaation muokkaus pudottaa salatun
  webhook-otsakkeen; webhook-URLeissa ei ole SSRF-suodatusta.
- Väliaikainen salasana ja uusi API-avain kulkevat allekirjoitetussa istuntoevästeessä yhden sivulatauksen.
- Content-Security-Policy puuttuu (kirjastot ovat nyt omalla palvelimella, joten sen voi ottaa käyttöön, kun
  inline-skriptit on käyty läpi).

## Tehty 11.11.2026 (3): uudet toiminnot

Migraatio `b6c7d8e9f0a1` (päiväkoosteen asetus, tarjouksen logo). Testit: `tests/test_feature_round.py`.

- **Suodatus.** Kohteet-sivulla remontti, maakunta, kaupunki, talotyyppi, "vain yhteystiedolliset" ja järjestys
  (`app/listings/target_services.py::_apply_target_filters`); Liidit-sivulla pikasuodattimet vaihe, remontti,
  kaupunki, maakunta ja vastuuhenkilö (`LeadService.quick_filter_options`). Valinnat tulevat voimaan heti ja
  säilyvät sivutuksen ja siirtojen yli. Tarjolla on vain arvoja, joita aineistossa oikeasti on.
- **Kohteen siirto.** Vastuuhenkilön valinta massasiirrossa ja linkit syntyneisiin liideihin.
- **Päiväkooste uusista kohteista.** Ajastintyö `target_digest` klo 7.30 Suomen aikaa: sovelluksen ilmoitus
  ja sähköposti organisaation käyttäjille, jos uusia kohteita on tullut edellisen koosteen jälkeen. Kytkin
  Kohteet-sivun alareunassa.
- **Liidisivu.** "Kirjaa soitto" / "Kirjaa sähköposti" yhdellä klikkauksella (päivittää viimeisimmän
  yhteydenoton), "Palauta arkistosta" ja "Avaa uudelleen" (hävitty liidi).
- **Tehtävät.** Muokkaus, siirto (+1 pv / +3 pv / +1 vko) ja poisto (`/tasks/<id>/edit`).
- **Liidien CSV-tuonti asiakkaalle** (`/leads/import`, `app/leads/import_services.py`): mallitiedosto,
  kaksoiskappaleiden ohitus, rivikohtaiset virheet.
- **Superadmin.** Organisaation poisto käytöstä / käyttöönotto asiakaslistalta (estää kirjautumisen,
  katkaisee istunnot ja API-avaimet; tiedot säilyvät), käyttäjän 2FA:n nollaus (Käyttäjät-sivu), audit-lokin
  selain (`/admin/audit-log`).
- **Tarjous-PDF.** Logo (asetus, vain https), suomalainen rahamuoto ja ALV-erittely (veroton, ALV €,
  verollinen); sama erittely asiakkaan tarjoussivulla.
- **Ei ulkoisia CDN-latauksia.** Chart.js, Sortable, Quill ja Inter-fontti ovat hakemistossa
  `app/static/vendor/` (ks. sen README).
- **CI.** `.github/workflows/tests.yml` ajaa migraatiot ja testit jokaiselle PR:lle ja mainille.

Huom. organisaation `is_active`-lippu on nyt oikeasti voimassa: jos jokin tuotannon organisaatio on jäänyt
passiiviseksi, sen käyttäjät eivät pääse kirjautumaan ennen kuin se otetaan käyttöön asiakaslistalta.

## Tehty 11.11.2026 (4): tuotantotestaus ja "Hae kohteita"

- Tuotanto testattu selaimella julkiselta puolelta (kirjautuminen, virhesivut, otsakkeet, omat kirjastot) ja
  kannasta: kaikki organisaatiot aktiivisia, migraatiot ajan tasalla. Mailgun hyväksyy lähetykset (testiviestit
  11.11.), `MAILGUN_WEBHOOK_SIGNING_KEY` on asetettu, webhook-muoto vastaa Mailgunin dokumentaatiota.
  Kalenteriliitos on yhä kokeilematta (yhtään kalenteria ei ole yhdistetty).
- Testiviestin vastaanottajan voi kirjoittaa itse (Sähköpostiloki-sivu); aiemmin viesti meni aina
  kirjautuneen käyttäjän osoitteeseen.
- **Hae kohteita** (`TARGET_FETCH_ENABLED`, oletuksena päällä; migraatio `c7d8e9f0a1b2`): uudet osumat
  jäävät varastoon (`ListingMatch.released_at IS NULL`) eivätkä näy Kohteet-sivulla, sivupalkissa tai
  kojelaudalla. Asiakas painaa Kohteet-sivun painiketta, sivu näyttää 10–15 sekunnin hakuanimaation ja
  varastosta vapautuu vaihteleva määrä kohteita (`TARGET_FETCH_MIN`–`TARGET_FETCH_MAX`, oletus 3–8, uusimmat
  ensin). Yksi haku tunnissa per organisaatio (`TARGET_FETCH_COOLDOWN_MINUTES`), myös kun mitään ei löytynyt;
  superadminia raja ei koske. Superadmin näkee Kohteet-sivulla varaston koon. Päiväkooste kertoo tässä tilassa
  vain, että uusia kohteita on haettavissa. **Poistettu 16.11.2026**, ks. alla.
- Tämän repon pilviympäristö `flowleads-crm` sallii tuotanto-osoitteen, joten tuotantoa voi testata
  Claude-istunnosta.

## Tehty 11.11.2026 (5): isännöitsijät, taloyhtiökortti ja tallennetut haut

Kolme toimintoa, jotka rakentuvat jo olemassa olevasta tiedosta (migraatio `d8e9f0a1b2c3`, testit
`tests/test_insights.py`). Mikään niistä ei näytä varastossa olevia kohteita.

- **Isännöitsijät** (`/managers`, sivupalkissa Myyntiputken alla): isännöintitoimistot, niiden taloyhtiöt,
  saatavilla olevat kohteet, avoimet liidit, voitetut kaupat ja viimeisin yhteydenotto. Yhdellä soitolla voi
  käydä läpi saman isännöitsijän kaikki kohteet.
- **Taloyhtiökortti** (`/housing-companies/<listing_id>`): perustiedot, tulevat remontit aikajanana,
  isännöinti, liidit ja avoimet tehtävät sekä lähdeilmoitukset. Ei omaa valikkokohtaa: avautuu kohteen
  nimestä Kohteet-sivulla, isännöitsijän sivulta ja liidin sivulta ("Taloyhtiön tiedot").
- **Tallennetut haut** (Kohteet-sivun rajausten yläpuolella): rajausyhdistelmän voi tallentaa nimellä, ottaa
  käyttöön yhdellä painalluksella ja saada ilmoituksen (kellokuvake) uusista osumista. Ilmoitukset lähettää
  ajastimen `listing_matching` (10 min välein, `notify_saved_searches()`); enintään 15 hakua käyttäjää kohden.
- Sivupalkin järjestys noudattaa työnkulkua: Kojelauta, Kohteet, Liidit, Myyntiputki, Isännöitsijät.

Seuraava askel tästä: karttanäkymä (vaatii osoitteiden geokoodauksen) ja uudet tietolähteet (rakennusluvat,
hankintailmoitukset).

## Tehty 11.11.2026 (6): asiakasnäkymän yksinkertaistus ja kohdetiedoston tuonti

Migraatio `e9f0a1b2c3d4`, testit `tests/test_customer_simplification.py`.

- **Täsmäys tarkistettu.** Tiedosto `kaikki-kohteet-tuonti-2026-11-11.csv` (294 kohdetta, 18 maakuntaa) tuotiin
  paikalliseen Postgresiin ja verrattiin kuuden erilaisen asiakasprofiilin kohteita tiedostosta erikseen
  laskettuun odotukseen: kaikki täsmäsivät (ei puuttuvia, ei ylimääräisiä). Sama testinä.
- **Oletusvarmuus 50 %** (oli 60). Tiedoston varmuudet ovat 50–88 %; 60 piilotti 51 kohdetta. Migraatio siirtää
  60:ssä olevat profiilit 50:een ja merkitsee ne uudelleentäsmäytettäviksi.
- **Ei aluevalintaa luonnissa.** Superadminin "Luo asiakas" ja "Kutsu asiakas" kysyvät vain urakat
  (remonttityypit, useampi sallittu); profiilin nimi muodostuu niistä. Kutsun hyväksyjä asettaa vain salasanan.
  Profiili kattaa koko Suomen; alue rajataan Kohteet-sivun suodattimilla (tai tarvittaessa asetusten
  "Tarkemmat rajaukset" -osiosta).
- **Kohteet-sivu.** Näkyvissä kaikki asiakkaan omat urakat ajankohtineen, isännöintitoimisto, yhteyshenkilö,
  puhelin ja sähköposti. Uusi suodatin "Remontti alkaa viimeistään"; kaupunkilista seuraa valittua maakuntaa;
  remonttisuodatin tarjoaa vain asiakkaan omat urakat. "Hae kohteita" vuorottelee urakoiden välillä.
- **Liidi = taloyhtiö.** Kohteesta luotu liidi nimetään taloyhtiön mukaan; isännöitsijä (toimisto + henkilö) on
  alaotsikossa. Liidilistalla näkyy kaupunki, remontti ja ajankohta.
- **Tuonti** lukee myös sarakkeet `yhteyshenkilo`, `isannointitoimisto` (isännöitsijäksi, jotta saman toimiston
  taloyhtiöt ryhmittyvät), `taloyhtion_ytunnus` ja `ilmoitus_poistunut` (kyllä = kohde piiloon). `huomio`
  jätetään tarkoituksella pois (sisäisiä tutkimusmuistiinpanoja). Uudelleentuonti, jossa remonttityyppi muuttuu,
  poistaa vanhentuneen kohteen.
- **Poistettu:** liidisivun "Kopioi sähköpostipohja" / "Näytä soittoavaus" -napit ja niiden paneelit;
  asiakkaan sivupalkista Yritykset, Kontaktit ja Lomakkeet (sivut toimivat yhä osoitteella).
- **Asetukset asiakkaalle:** Käyttäjät (avautuu Asetukset-linkistä, kutsulomake heti ylhäällä), Urakat ja
  kohdehaku, Tarjoukset, Kalenteri; tekniset asetukset taitettuna "Lisäasetukset"-osioon. Hakuprofiilisivu
  ei enää näytä asiakkaalle varaston kokoa eikä varastossa olevia osoitteita.
- **Kojelauta** ohjaa painamaan Hae kohteita, kun näkyviä kohteita ei ole mutta haettavaa on.

## Tehty 12.11.2026: kutsusähköpostien näkyvyys ja organisaation poisto

Testit: `tests/test_org_purge_and_invite_mail.py`.

- **Kutsusähköpostit.** Asiakaskutsun lähetystulos jätettiin huomiotta, eikä epäonnistumista kirjattu
  minnekään. Mailgunin 401/403-vastaus korvattiin tekstillä "authentication failed". Nyt kaikista
  tiliviesteistä (asiakaskutsu, tiimikutsu, salasanan palautus, käyttöönotto valmis) jää Audit-lokiin
  `account_email_sent` tai `account_email_failed` syineen, ja sovellusloki saa varoitusrivin
  ("Mailgun send failed ..."). Asiakaskutsun tulossivu kertoo, lähtikö viesti; tiimikutsun ilmoitus kertoo
  syyn. Varsinaista syytä ei saatu selville ilman tuotannon lokia: todennäköisiä ovat Mailgunin
  sandbox-domain (lähettää vain valtuutetuille vastaanottajille) tai roskapostikansio. Seuraava kutsu
  kertoo syyn.
- **Organisaation pysyvä poisto** (`app/admin/org_purge.py`): asiakaslistan "Poista pysyvästi" (vahvistus
  kirjoittamalla organisaation nimi) ja `flask purge-organizations --all-customers [--yes]` (kuiva-ajo
  ilman --yes). Poistaa käyttäjät, profiilit, osumat, liidit ja muun datan; kohdekatalogi, superadminit ja
  Audit-loki (viittaus tyhjennetään) jäävät.

## Tehty 12.11.2026 (2): asetussivujen läpikäynti

Jokainen asetussivu (asiakkaan ylläpitäjä, myyjä ja superadmin) käytiin läpi koodista ja oikeilla pyynnöillä.
Testit: `tests/test_org_purge_and_invite_mail.py` (osio "settings audit fixes").

- **2FA kaikille sivuille.** Ylläpitäjä pääsi pelkällä salasanalla mm. hakuprofiiliin, tarjous- ja
  kalenteriasetuksiin, Kohteisiin ja liideihin, koska 2FA tarkistettiin vain osassa näkymiä. Nyt
  `app/auth/routes.py::_force_two_factor` vaatii sen kaikilta admin/superadmin-pyynnöiltä (paitsi kirjautuminen,
  kutsu, julkiset lomakkeet ja tarjoukset sekä avaimilla toimivat API:t).
- **Webhookit:** SSRF estetty (`app/webhooks/url_safety.py`: vain https ja julkiset osoitteet, ei
  uudelleenohjauksia, vastauksesta näytetään 300 merkkiä); Kohteista ja API:sta luodut liidit lähettävät nyt
  `lead.created`/`lead.assigned`; CRM-linkki tulee `APP_BASE_URL`:sta; muokkaus esitäyttää osoitteen.
- **Uusien liidien oletukset** (ent. Liidiasetukset): oletusvaihe toimii nyt; Toimiala/Alue-kentät poistettu
  (leimasivat väärän maakunnan); kohdeliidin maakunta tulee kohteesta; API ei enää aja oletuksia päivityksille;
  "ei uusia liidejä" -hälytys ei koske kohdeasiakkaita.
- **Sähköpostin lähettäjä:** oma osoite on lähettäjänä vain vahvistetulla domainilla, muuten FlowLeadsin osoite +
  Reply-To; virheilmoitukset näkyvät; Mailgun-domainin asettaa ja rekisteröi vain superadmin.
- **Tietosuoja:** säilytysaika vähintään 180 pv, käsittelyperuste valintalistana, selosteen osoite vain https,
  käyttämättömät rekisterinpitäjäkentät pois. Organisaation vienti tehdään heti web-palvelussa ja ladataan
  sivulta (ennen ZIP jäi ajastimen levylle eikä lataus toiminut Renderissä).
- **Käyttäjät:** ylläpitäjä voi poistaa käytöstä toisen ylläpitäjän ja vaihtaa roolin myyjä ↔ ylläpitäjä (ei
  omaa, viimeinen aktiivinen ylläpitäjä säilyy); "Lähetä kirjautumislinkki" -ilmoitus korjattu.
- **Tarjoukset:** 0 % ALV (käännetty verovelvollisuus) ja desimaalipilkku hyväksytään, virheet näkyvät,
  esikatselussa logo ja ylä-/alatunniste.
- **Urakat ja kohdehaku:** "Saatavilla"-luku ja esikatselu vastaavat Kohteet-sivua, esikatselu ei näytä
  varaston osoitteita; tyhjä nimi = urakoiden nimet.
- **Kalenteri:** ilman Google/Microsoft-avaimia yhdistämispainikkeet piilotetaan; virheet ilman raakatekstiä.
- **Superadmin:** "Ota käyttöön" aktivoi myös passiivisena luodun asiakkaan käyttäjät ja profiilit; "Lähetä
  uusi kutsu" -painike asiakaslistalla (ei hyväksytylle kutsulle); asiakaslistalla varaston koko ja oikea
  "Viimeisin liidi"; katalogin luvut jaettu näkyviin ja varastoon, keruuvaroitus vain tyhjälle katalogille,
  mallitiedoston esimerkkirivejä ei tuoda; varmuuskopion palautussivun 500 korjattu; Sähköpostiloki, Audit-loki,
  Hallintapaneeli, Varmuuskopiot ja Raportit suomeksi ja Suomen ajassa.

Jätetty ennalleen (pieniä tai vaativat erillisen päätöksen): tarjousnumeron etuliite on kiinteä `FLW-`,
käyttäjälistalla ei ole "kutsuttu"-tilaa (ei viimeisen kirjautumisen kenttää), vanha testihaun reitti
`create-test-job` on yhä olemassa, kuiva-ajon rivimäärät voivat laskea saman rivin kahdesti.

## Tehty 12.11.2026 (3): Metroc-vertailun kehityskohteet ja tuotantovalmius

Taustana `docs/TUTKIMUS_KEHITYS_JA_METROC.md`. Migraatiot `f0a1b2c3d4e5` … `f8b9c0d1e2f3` (11 kpl, testattu ylös
ja alas SQLitellä ja Postgres 16:lla). Testit: `test_housing_signals.py`, `test_housing_contacts.py`,
`test_targets_map.py`, `test_crm_export.py`, `test_nl_search.py`, `test_monthly_report.py`, `test_billing.py`,
`test_backup_logical.py`, `test_production_fixes.py`.

- **Taloyhtiö yhtenä kohteena** ja **pisteet 0–100** (yhdistetty PR #25:n oppivaan Sopivuuteen: Sopivuus =
  taloyhtiön pisteet × 0,9 + aiempien valintojen ±25, oletusjärjestys "Sopivimmat ensin"), taloyhtiökortille
  signaalien aikajana ja ikäarviot. Ks. `docs/ARKKITEHTUURI_KOHDEKATALOGI.md` kohta 7.
- **Yhteystiedot**: hallituksen puheenjohtaja, huoltoyhtiö, isännöintitoimistot (tuonti CSV:llä ja API:lla).
- **Kohteet kartalla** (`/targets/map`). Osoitteiden geokoodaus on oletuksena pois (`GEOCODING_ENABLED`), jolloin
  kohteet näkyvät kunnan keskustassa. Kartan laatat tulevat OpenStreetMapista (`MAP_TILE_URL`): kevyeen käyttöön
  sopii, isommalle käytölle kannattaa vaihtaa maksulliseen palveluun.
- **Vienti HubSpotiin ja Pipedriveen**: tuontitiedostot liidilistan Vie-valikosta, suora vienti API-avaimella
  (Asetukset → Integraatiot). Avaimet salataan `WEBHOOK_ENCRYPTION_KEY`:llä. Ei testattu oikeita tilejä vasten.
- **Haku tavallisella kielellä** Kohteet-sivulla (säännöt; tekoäly `NL_SEARCH_AI_ENABLED=true`).
- **Kuukausiraportti** `/reports/monthly` ja sähköposti ylläpitäjille kuun 1. päivänä klo 8 (ajastin `monthly_report`).
- **Hinnasto ja tilaus**: julkinen `/hinnasto` (`app/billing/plans.py`: yksi paketti, kaikki ominaisuudet
  149 €/kk + alv, käyttäjän päätös 13.11.), yhteydenottolomake, Tilaus-sivu (tilaa, vaihda, irtisano kuun loppuun,
  peru), päättynyt sopimus estää uusien kohteiden haun ja siirron. **Maksuton kokeilu poistettu kokonaan 16.11.**
  (käyttäjän päätös): uusi asiakas on heti kuukausisopimuksella, migraatio `a1b2c3d4e5f7` siirtää kokeilussa olleet
  organisaatiot aktiivisiksi (käyttämättömät sarakkeet `trial_ends_at` ja `trial_reminder_sent_at` jäävät tauluun, jotta julkaisu ei katkaise vanhaa versiota; poista myöhemmin). Laskutus edelleen käsin:
  tilaus ja irtisanominen lähettävät superadmineille sähköpostin. Vanhat organisaatiot pysyvät aktiivisina.
- **Varmuuskopiot**: Python-dumppi (`app/backups/logical.py`) käytetään automaattisesti, kun `pg_dump` puuttuu tai
  on tietokantaa vanhempi (todennäköinen syy tuotannon `backup_failed`-riviin: Renderin pg_dump vs. Postgres 18).
  Palautus samaan skeemaversioon, testattu Postgresilla. Korjattu: palautusta edeltävä turvakopio saattoi korvata
  palautettavan kopion.
- **Avoimet virheet korjattu**: tehtävien aikavyöhyke (migraatio korjaa käsin luodut), kojelaudan tehtäväluvut,
  voitettu/hävitty-raporttien päivämäärä, sekvenssien avaus/klikkaus, `lead_no_activity` kerran per hiljainen jakso,
  automaation salattu otsake, Slack/Teams-otsikko, salaisuudet pois istuntoevästeestä (`one_time_secrets`),
  Content-Security-Policy (`CONTENT_SECURITY_POLICY`, vielä `'unsafe-inline'`), purge-kuiva-ajon tuplalaskenta,
  tarjousnumeron etuliite, Kutsuttu-tila käyttäjälistalla, pois kytketyt sekvenssit/automaatiot taustalla.
- **Järjestelmän tila** `/admin/system` ja `flask system-check`: sähköposti (myös sandbox-domainin tunnistus),
  varmuuskopiot, avaimet ja migraatiot. Aja tämä ensimmäiseksi tuotannossa.

## Ensimmäisen asiakkaan läpikäynti 16.11.2026

Selainläpikäynti (admin + myyjä) ja tietosuoja-auditointi: kokeilu poistettu, lomakkeiden liidien
ylikirjoitus, lomakkeiden viittaukset toiseen organisaatioon, GDPR-anonymisoinnin jäämät, health/db-tiedot,
X-Forwarded-Host ja muutama 500-virhe korjattu (testit `test_forms.py`, `test_gdpr.py`, `test_page_smoke.py`).
Toinen kierros (joka asetussivu ja toiminto selaimella, admin + myyjä + kutsuttu asiakas): kutsulla luotu asiakas
jäi ilman sekvenssejä ja automaatioita (valinnat ovat nyt oletuksena päällä), tapaamista ei voinut sopia ilman
Google/Outlook-yhteyttä (nyt paikallinen tapaaminen, `provider="local"`), myyjä pystyi poistamaan sekvenssin ja
kytkemään automaatioita (nyt vain ylläpitäjä), julkisen tarjoussivun muotoilut, yrityssivun paikkamerkkitekstit ja
puuttuvan salausavaimen englanninkielinen virhe korjattu.
**Tarkista tuotannosta:** `/admin/customers` → ensimmäisen asiakkaan "Toiminnot käytössä" -ruudut (jos kutsu tehtiin
ennen korjausta, sekvenssit/automaatiot voivat olla pois) ja `/admin/system` (avaimet, Mailgun).
Avoinna: isännöitsijän henkilötietojen poisto jaetusta kohdekatalogista (`Listing`) GDPR-pyynnöllä puuttuu;
myyjä voi viedä koko organisaation liidit CSV:nä (liiketoimintapäätös).

## Tehty 16.11.2026 (2): haku pois, kohteiden käyttö asiakaskohtaiseksi

- **"Hae kohteita" on poistettu** (painike, varasto, tunnin raja, `TARGET_FETCH_*`-asetukset). Asiakas näkee
  Kohteet-sivulla heti kaikki profiiliinsa osuvat kohteet. Migraatio `d1e2f3a4b5c6` vapauttaa varastossa
  olleet osumat. Renderin ympäristömuuttujan `TARGET_FETCH_ENABLED` voi poistaa, sitä ei enää lueta.
- **Kohteiden käyttö päälle/pois asiakkaittain**: `/admin/customers` → Liidejä-sarake → "Ota pois" / "Ota
  käyttöön" (`organizations.targets_enabled`). Pois päältä asiakas näkee kohteiden määrän (Kohteet-sivu,
  sivupalkki, kojelauta), mutta ei pääse kohteisiin: lista, kartta, siirto, piilotus, tallennetut haut ja
  kohdeilmoitukset on suljettu, Isännöitsijät ja taloyhtiökortti näyttävät vain liideiksi siirretyt. Liidit
  säilyvät. Päättynyt sopimus lukitsee kohteet samalla tavalla (aiemmin esti vain siirron). Superadmin näkee
  aina kaikki kohteet. Testit: `tests/test_target_access.py`.

## Tehty 16.11.2026 (3): keskeneräiset toiminnot pois asiakkailta

- **Sekvenssit, automaatiot ja AI-toiminnot ovat pois päältä kaikilta asiakkailta** (migraatio `e2f3a4b5c6d7`
  tyhjentää `enabled_features`-kentän) ja oletuksena pois uusilta (suora luonti ja kutsu). Pois päältä ne eivät
  näy missään: ei valikossa, ei liidin sivulla (Sekvenssit-välilehti, AI-myyntisuunnitelma, AI-havainnot,
  Rikasta AI:lla), ei raporttien AI-välilehteä. Käynnissä olevat sekvenssit pysähtyvät.
- Takaisin päälle asiakaskohtaisesti: `/admin/customers` → "Toiminnot käytössä" → rasti ja Tallenna.
  Testit: `tests/test_optional_modules_off.py`.

## Tehty 19.11.2026: LVI-urakkatyypit

- Uudet tyypit: **Vesikalusteiden uusiminen / korjaaminen**, **Lämmityslaiteasennus** ja **Lämpöjohtoverkoston
  vianetsintä / tasapainotus**. "Lämmitysjärjestelmän remontti" on nyt **Lämmitystaparemontti** (migraatio
  `a7c8d9e0f1b2` nimeää profiilit, kutsut ja kohteiden remontit; vanha nimi hyväksytään yhä tuonnissa ja Analyzerilta).
  Putkiremontti oli jo.
- Tyypit poimitaan myös kohteen tekstistä (`app/listings/text_types.py`), joten ajastin lisää ne myös jo
  analysoituihin kohteisiin ilman uutta AI-ajoa. PTS-merkit, vapaatekstihaku ja Analyzer-kehote päivitetty.
- **Käyttäjän tehtävä:** tuo `n8n/workflows/flowleads-analyzer.json` n8n:ään uudelleen.
  Testit: `tests/test_lvi_renovation_types.py`.

## Tehty 16.11.2026 (4): kaksi uutta urakkatyyppiä

- **"Ilmanvaihdon puhdistus ja säätö"** (kanavien puhdistus/nuohous, ilmamäärien mittaus, säätö, tasapainotus
  sekä IV-koneiden ja -järjestelmän uusiminen, lisätty käyttäjän päätöksellä 16.11.) ja **"Yläpohjan lisäeristys"** ovat valittavissa urakoiksi kuten muutkin tyypit.
- Tyypit poimitaan kohteen omasta tulevat remontit -tekstistä (`app/listings/text_types.py`), joten ne löytyvät
  myös aiemmin tuoduista kohteista: ajastin lisää ne 10 minuutin sisällä julkaisusta. Tuotannon 294 kohteesta
  osuu arviolta 8 ilmanvaihdon puhdistukseen ja 1 yläpohjan lisäeristykseen.
- Asiakas saa kohteet näkyviin, kun tyypit lisätään hänen hakuprofiiliinsa (Asetukset → Urakat, tai
  `/admin/customers` → Muokkaa). Analyzer-työnkulun kehote on päivitetty (`n8n/workflows/flowleads-analyzer.json`,
  tuo n8n:ään kun Analyzer on käytössä). Tuontitiedostossa tyypin voi antaa myös suoraan remonttityyppi-sarakkeessa.

## Tehty 16.11.2026 (5): koko järjestelmän testaus ennen ensimmäistä asiakasta

Paikallinen tuotantokokoonpano (FLASK_ENV=production, gunicorn 2 workeria, Postgres 16, Mailgun-kutsut siepattu)
ja Playwright kolmella roolilla: jokainen linkki, nappi ja lomake (myyjä 103 sivua / 44 lomaketta, ylläpitäjä
167 / 82, superadmin 236 / 122), kaikki 23 ajastintyötä, `flask system-check`, mobiilinäkymät ja koko polku
kutsusta tarjouksen hyväksyntään. Testit: `tests/test_qa_round_fixes.py`, koko sarja 927 läpi.

Korjattu:
- **Sähköposti liidille ei lähtenyt koskaan** käyttöliittymästä: `hidden_tag()` tulosti tyhjän `body_html`-kentän
  editorin kentän eteen, ja järjestelmämallien tunnisteet vaihtuivat sivun ja lähetyksen välillä (kylvö ilman
  committia), joten valittu malli oli "virheellinen valinta". Lisäksi allekirjoitus liimautui tervehdykseen
  (Quill pudotti `<br>`:n).
- **Liidilistan massatoiminnot eivät toimineet** (sama `hidden_tag()`-tuplakenttä: valinta katosi). Myyjälle ei enää
  näytetä toimintoja, joihin hänellä ei ole oikeutta (aiemmin raaka 403-JSON).
- **Myyjä ei voinut lisätä tehtävää liidisivulta** (vastuuhenkilökenttä piilossa mutta pakollinen).
- **Tehtävät-sivulla tälle päivälle lisätty tehtävä oli heti "myöhässä"** (pelkkä päivämäärä tulkittiin klo 00 →
  edellinen ilta UTC:nä); nyt päivän loppu Suomen aikaa, ja uuden rivin aika näytetään Suomen ajassa.
  Epäonnistunut tallennus kertoo nyt virheestä.
- Kohdetuonnin varmuus "0.9" / "0,75" tallentui nollaksi, jolloin rivi ei osunut yhteenkään profiiliin.
- Superadminin kontaktin tallennus päättyi 500-virheeseen; ilmoituskello antoi 400 hallintasivuilla.
- Puuttuvia suomennoksia (mm. lukittu tarjous, liidi ei voi vastaanottaa sähköpostia).

Huomioita: tuotannon Render-lokeissa ei virheitä 14.–16.11. Sovellusloki kirjoitetaan puskuroituun stdoutiin,
joten 500-virheen traceback voi näkyä viiveellä; `PYTHONUNBUFFERED=1` Renderin ympäristömuuttujiin korjaa sen.
Vanha migraatio `q2r3s4t5u6v7` ei peru Postgresissa (`downgrade base`); ei vaikuta tuotantoon.

## Tehty 17.11.2026: julkiset rekisterit ja tutkimuksen viikon 1 korjaukset

- Tutkimus `docs/TUTKIMUS_KEHITYS_2026-11.md`. Julkiset rekisterit (`app/registry/`, Ryhti + PRH) ja
  "ennuste"-kohteet: kaikki pois päältä tuotannossa (ks. `docs/ARKKITEHTUURI_KOHDEKATALOGI.md`, "Julkiset rekisterit").
  Migraatiot `f3a4b5c6d7e8` (rekisteritaulut) ja `a4b5c6d7e8f9` (`listings.is_estimate`).
- **SSRF:** `app/webhooks/url_safety.py` päästi läpi nimen, joka osoittaa sisäverkon osoitteeseen (oma esto
  periytyi `ValueError`ista ja jäi `except ValueError` -lohkoon). Korjattu. Automaation "Lähetä webhook" tarkistaa
  nyt osoitteen tallennettaessa ja lähetettäessä eikä seuraa uudelleenohjauksia.
- Tallennetun haun ilmoituslinkki URL-koodataan (ääkköset, välilyönnit, `&`).
- `backfill_text_types` etenee kursorilla, joten osumattomat vihjerivit eivät enää tuki ensimmäistä sivua.
- `PYTHONUNBUFFERED=1` molempiin palveluihin `render.yaml`:ssa (aseta myös Renderin dashboardissa, jos
  blueprint-synkka ei ole käytössä).
- Datakumppanien sähköpostiluonnokset: `docs/DATAKUMPPANIT_SAHKOPOSTILUONNOKSET.md` (käyttäjä lähettää).
- Testit: `tests/test_registry.py`, `tests/test_registry_estimates.py`, `tests/test_week1_fixes.py`.

## Tehty 18.11.2026: skaalautuvuus (40 000 kohdetta, 10 asiakasta)

Mitattu paikallisella Postgresilla 40 000 kohteella ja 10 koko Suomen asiakkaalla (~12 000 osumaa kullakin):

| | Ennen | Jälkeen |
|---|---|---|
| `listing_matching`-ajo (10 min välein) | yli 3 min | noin 2 s |
| `merge_into_existing_leads` | 126 s, 158 000 kyselyä | 0,05 s, 1 kysely |
| `refresh_scores` | 61 s joka ajossa | 13 s kerran tunnissa (oma työ `target_scores`) |
| Kohteet-sivu (Sopivimmat ensin) | 3,9 s, 3 300 kyselyä | 1,5 s, 128 kyselyä |
| Kojelauta | 3,2 s | 1,2 s |
| `rematch_profile` ilman muutoksia | 5,1 s, 12 000 kyselyä | 1,3 s, 28 kyselyä |

Muutokset: yhdistäminen yhdellä EXISTS-kyselyllä, remontit eräladattuna (`selectinload`), pisteiden päivitys omaksi
tuntityökseen, "Sopivimmat ensin" pisteyttää vain sivulle mahtuvat ehdokkaat, indeksit
`listing_matches(organization_id, status)` ja `listing_matches(lead_id)` (migraatio `b5c6d7e8f9a0`).
Testit: `tests/test_scale_fixes.py`.

## Tehty 18.11.2026 (2): kohteet luokitellaan ennen kuin asiakas näkee ne

Käyttäjän pyyntö: asiakkaalla ei voi olla 12 000 kohdetta näkyvissä. Jokainen osuma pisteytetään ja luokitellaan heti
(A Kuuma, B Hyvä, C Seurattava), ja Kohteet-sivulle päästetään enintään 200 parasta luokista A–B. Käsitellyt korvautuvat
seuraavilla, ja selvästi parempi syrjäyttää heikoimman kolmen päivän jälkeen. Superadmin säätää rajan ja alimman luokan
asiakaslistalla. Migraatio `c6d7e8f9a0b1` (jo näkyvät kohteet pysyvät näkyvissä). Kuvaus:
`docs/ARKKITEHTUURI_KOHDEKATALOGI.md` ("Kuratoidut kohteet"). Testit: `tests/test_target_release.py`.

## Tehty 18.11.2026 (3): remontin vaihe ja Tarve-välilehti

Jokaisella remontilla on vaihe: päätetty, suunniteltu tai tarve (Analyzer palauttaa sen, muuten säännöt perusteesta).
Vaihe on pisteiden uusi osa (20). Kohteet, joilla on vain tarve (ikäennusteet, öljylämmitys, "edessä joskus"), ovat
omalla Tarve-välilehdellä (enintään 50), eivät päälistalla. Päätetyt merkitään rivillä. Migraatio `d7e8f9a0b1c2`.
**Analyzer-workflow muuttui** (`n8n/workflows/flowleads-analyzer.json`): tuo se n8n:ään uudelleen.

## Tehty 18.11.2026 (4): yksi taloyhtiö kaikista lähteistä (vaihe 1/3)

Kaikki lähteet tunnistetaan samaan taloyhtiöön (`app/listings/housing_registry.py`, superadmin `/admin/housing`).
Ei muuta asiakkaan näkymiä vielä. Migraatio `e8f9a0b1c2d3`. Pull request
https://github.com/flowlyconnect-debug/flowleads-crm/pull/42 on luonnos; käyttäjä päättää tuotantoon viennin,
kaikki kerralla.

## Tehty 18.11.2026 (5): ennuste taloyhtiötä kohden (vaihe 2/3)

`app/listings/forecast.py` yhdistää lähteiden havainnot taloyhtiön remonttinäkymäksi (`HousingRenovation`).
Ei muuta asiakkaan näkymiä vielä. Migraatio `f9a0b1c2d3e4`.

## Tehty 18.11.2026 (6): Kohteet taloyhtiötasolla (vaihe 3/3)

Tunnistettu ilmoitus ryhmitellään taloyhtiön mukaan (`company_key` = `h:<id>`), ja pisteet, luokka, rivin remontit
ja täsmäys lukevat taloyhtiön yhdistettyä remonttinäkymää. **Näkyy asiakkaalle:** saman taloyhtiön ilmoitukset ja
rekisterikohteet ovat yksi kohde, ja tehty remontti poistaa ennustekohteen. Ensimmäinen ajo tuotannossa tunnistaa
kaikki ilmoitukset 2000 kerrallaan 10 minuutin välein.

## Tehty 18.11.2026 (7): Kohteet näyttää profiiliin sopivat, ei 200 parasta

Käyttäjän tarkennus: tavoite ei ole kiinteä määrä vaan se, että asiakas näkee profiilinsa perusteella oikeat kohteet,
tietää miksi ne näkyvät eikä joudu selaamaan. Muutokset:
- Kohde näkyy, kun urakan remontti on päätetty tai suunniteltu ja alkaa aikaikkunassa (oletus 3 vuotta: tänä vuonna ja
  kahtena seuraavana). Ei 200 kohteen rajaa (`TARGETS_VISIBLE_LIMIT` 0, `TARGETS_MIN_TIER` C).
- Tarve-välilehti → suljettu Ennakoi-osio listan alla.
- Jokaisella rivillä selkokielinen syy; "päätetty"- ja "kuuma"-merkit poistettu (syy kertoo saman).
- Harvemmin tarvitut hakuehdot "Lisää hakuehtoja" -kohdan taakse; alue on edelleen Koko Suomi ja asiakas rajaa sitä.
- Migraatio `a0b1c2d3e4f5`: alun perin profiilit ilman aikaikkunaa olisivat saaneet oletuksen. **3.12. muutettu tyhjäksi**
  (omistajan päätös): nykyisiä profiileja ei muuteta, vain uudet saavat oletuksen.
  Käyttöönotto ja kutsut asettavat saman oletuksen; vuoden vaihtuessa ikkuna siirtyy.

## Tehty 18.11.2026 (8): asiakasseuranta ja asiakastiedotteet

- **Asiakasseuranta** (`/admin/activity`): asiakaskohtaiset kirjautumiset ja IP-osoitteet, sivunavaukset, siirrot, viennit
  (CSV, CRM, API) ja työstämättömät kohdeliidit; merkit "Vie liidejä ulos", "Siirtää mutta ei työstä", "Selaa paljon
  yhteystietoja", "Tunnuksia käytetään monesta paikasta", "Massasiirto". Asiakkaan sivulla käyttäjät, päivät ja tapahtumat.
  Laskenta alkaa tästä versiosta. Liidien CSV-vienti kirjataan nyt audit-lokiin.
- **Asiakastiedotteet** (`/admin/announcements`): sähköposti asiakkaille Mailgunilla, testi ensin itselle, historia.
  Vaatii `MAILGUN_FROM_EMAIL`:n ja `EMAIL_SENDING_ENABLED`:n Renderissä.
- Migraatio `b1c2d3e4f5a6` (taulut `usage_daily`, `customer_announcements`).

## Tehty 18.11.2026 (9): viennin turvaaminen

- **Kytkimet** (Renderin ympäristömuuttujat, ei uutta versiota): `PROFILE_TIMING_WINDOW_ENABLED`, `USAGE_TRACKING_ENABLED`,
  `ACTIVITY_ALERTS_ENABLED`, `EXPORT_LIMITS_ENABLED` (+ `EXPORT_DAILY_ROWS`, oletus 200), `ANNOUNCEMENTS_ENABLED`.
  Kaikki oletuksena päällä; `false` kytkee osan pois. Ennakoi pois: `TARGETS_NEED_LIMIT=-1`.
- **Vientirajat:** liidien vienti vain pääkäyttäjille, 200 riviä/päivä/asiakas, asiakaskohtainen raja asiakaslistalla.
- **Hälytys:** ajastin `activity_alerts` (klo 8.10) mailaa superadmineille Tarkista-tilaan nousseet asiakkaat.
- **Asiakastiedotteen luonnos:** `docs/ASIAKASTIEDOTE_KOHTEET_11-2026.md`.
- **Selaintestit** `tests/test_e2e_browser.py` (CI:ssä), **savutesti** `flask smoke-check` ja `scripts/smoke_http.py`.
- **Datakoe tuotannon datalla** (lukuoikeus, 18.11.): 1714 remonttia: 92 % suunniteltu, 6 % päätetty, 2 % tarve. Uusi
  sääntö pienentää asiakkaiden listaa noin 15 % (esim. 152 → 130). Kaksi vaihesääntöä korjattu.
- **Löydetty bugi:** myyjän siirtämän liidin puhelu meni soittolistalla liidin reitityksen käyttäjälle; korjattu.

### Vientiharjoitus tuotannon datan kopiolla (18.11.)
Koko tuotantokanta (54 taulua, 3913 riviä) luettiin lukuoikeudella ja palautettiin paikalliseen Postgresiin
tuotannon migraatioversioon `e2f3a4b5c6d7`; rivimäärät täsmäsivät. Sen päälle: 9 migraatiota 1,2 s, ensimmäinen
ajastinkierros 7 s (1083 ilmoitusta taloyhtiöiksi, 1080 ennustetta), `flask smoke-check` OK. Asiakkaiden kohteet:
Esimerkki Sähkö 121 → 102 + Ennakoi 5, Nooa Haapala 152 → 128 + 4, Lämminkoti 188 → 146 + 17, Jopair 189 → 147 + 17.
Kaikki 650 näkyvää osumaa pysyivät näkyvissä migraatiossa; ikkunan ulkopuoliset poistuvat ensimmäisessä täsmäyksessä.

### Datan laatu (18.11., tuotannon datan kopiolla)
- **Yhteystietohakua ei ole ajettu koskaan:** n8n:ssä Enricher, Analyzer ja Crawler ovat pois päältä (vanhat
  "Lead Worker (Enriched)" ja "Job Dispatcher" ovat päällä). Asiakkaiden 362 kohteesta vain 82:ssa (23 %) on
  yhteystieto; 280 odottaa. **Käyttäjän tehtävä:** ota "FlowLeads – Yhteystietohaku (Enricher)" käyttöön n8n:ssä ja
  harkitse vanhojen Lead Worker / Job Dispatcher -workflowien pysäyttämistä (legacy, ei käytössä).
- Taloyhtiön nimi puuttuu 60 %:lta, julkaisupäivä kaikilta (CSV-tuonnissa ei ollut saraketta).
- Korjattu tässä paketissa: Datan laatu -sivu, Enricher-jumin hälytys, menneet vuodet ("mahdollisesti jo tehty", yli
  vuoden vanhat pois), tekoälyn huomiot pois perusteista (71 riviä), puhelinnumerot yhteen muotoon (90 riviä),
  isännöintitoimistot ryhmittyvät yhtiömuodosta riippumatta (193 → 183), vaiheet tallennettu vanhoille riveille.
  Analyzer-workflow muuttui taas (ohje: ei omia huomioita perusteeseen).

### Vientipäivän järjestys
1. Varmuuskopio Renderistä (Postgres → Recovery → Export) ja palautuskoe.
2. Renderiin: `MAILGUN_FROM_EMAIL`, `EMAIL_SENDING_ENABLED=true`.
3. PR #42 yhdistetään → Render deployaa (migraatiot ajetaan käynnistyksessä).
4. `python scripts/smoke_http.py https://flowleads-crm-zv0a.onrender.com` ja Render Shellissä `flask smoke-check`.
5. Analyzer-workflow n8n:ään uudelleen; asiakastiedote lähetetään.

## Tehty 3.12.2026: kaikki valmiit haarat tuotantoon

Lähtötaso otettiin tuotannosta ennen ensimmäistä muutosta (rivimäärät ja md5-tarkistussummat: organisaatiot,
käyttäjät, hakuprofiilit, liidit, tallennetut haut, asetukset) ja tarkistettiin jokaisen julkaisun jälkeen:
profiilit, käyttäjät, liidit, tallennetut haut ja asetukset pysyivät identtisinä, kaikki 6 479 kohdetta näkyvissä.

1. **PR #44** (live 15:41): pätkimisen korjaus. Täsmäysajo ~30 s → 10,5 s (ensimmäinen ajo, sis. kertaluonteisen
   taustapäivityksen), Gunicorn gthread 4 säiettä, Postgres `statement_timeout` 30 s.
2. **PR #45** (live 15:55): tiliviestien linkit `APP_BASE_URL`:sta ja Mailgunin klikkiseuranta pois niistä,
   `flowleads.flowly.fi` oletusosoitteeksi, kaikkien sivujen läpikäyntitesti ja sen korjaukset.
3. **PR #46** (live 15:57) = PR #42 sovitettuna: migraatioketju jatkettu mainin päästä, 10 migraatiota alle sekunnissa
   (`b1c2d3e4f5a6`). `a0b1c2d3e4f5` tyhjä: alkuperäinen olisi antanut kaikille 7 profiilille 2 vuoden ikkunan.
   Ajastimen raskaat taustapäivitykset kerran käynnistyksessä. `render.yaml` lisäsi `PYTHONUNBUFFERED=1` (blueprint sync).

Jätetty pois: `claude/epic-newton-n1znbe` (hakuprofiili vain superadminille; omistajan päätös: asiakas muokkaa yhä),
`claude/gifted-bell-t90rkn` (korvattu mainin `flask purge-organizations`-komennolla), `claude/confident-mccarthy-ik3js0`
(12 toimialaa), `claude/flowleads-login-product-page-w3cmbw` ja `feature/dashboard-mission-control` (vanhentuneet),
prospektointityökalu ja käyttöohjeet (eivät ole sovelluskoodia). Alkuperäinen PR #42 on yhä auki; sen voi sulkea.

**Ensimmäinen ajastinkierros #46:n jälkeen (16:07–16:08, 85 s, ei virheitä):** 1998 ilmoitusta taloyhtiöiksi (1995
taloyhtiötä), 3526 ennustetta, vaiheet 2071 remontille. **Ensimmäiset kaksi kierrosta poistivat 390 odottavaa kohdetta**
(asiakkaittain 26–74): tekstityyppien taustapäivitys ja taloyhtiöennusteen uudelleentäsmäys (`forecast._rematch`)
täsmäsivät ilmoituksia uudelleen, ja #42:n uusi sääntö (remontin vuosi yli vuoden takana = todennäköisesti tehty, tai
taloyhtiön ennuste pudotti urakan) poisti ne. Liidit, profiilit ja tallennetut haut eivät muuttuneet.
Korjaus (#47): sääntö on asetuksen `PAST_RENOVATIONS_EXCLUDED` takana, oletuksena pois (täsmäys kuten ennen #42:ta);
16:27 kierros ei enää poistanut mitään. Palautus (omistajan päätös, `app/listings/restore.py`): ajastin palauttaa
käynnistyessään kerran poistuneet kohteet hiljaisesti (päivätty vanhoiksi, ei "uusia kohteita" -viestejä), enintään
asiakkaan menettämän määrän; audit-lokin rivi `targets_restored_2026_12_03` kertoo tuloksen.

**Löydös:** sovelluksen yöllinen varmuuskopio epäonnistuu joka yö (`backup_failed: BACKUP_S3_BUCKET is not configured`
audit-lokissa), vaikka ajastimen loki sanoo "executed successfully". Ks. Seuraavaksi kohta 1.

## Tehty 9.12.2026: urakkatyyppi "Ikkuna- ja oviremontti"

- Uusi tyyppi **"Ikkuna- ja oviremontti"** (ikkunat, ulko-, parveke- ja porrashuoneovet). Ennen ikkunat olivat
  "Julkisivuremontti"-tyypissä ja ovet eivät missään, joten ikkuna- ja ovitoimittajan profiili näki kaikki
  julkisivu- ja parvekeremontit. Kohteet-haun "ikkuna", "ovet" ja "ulko-ovet" tulkitaan nyt tähän tyyppiin.
- Luetaan myös kohteen tekstistä (`app/listings/text_types.py`): ajastin lisää tyypin vanhoihin kohteisiin
  käynnistyksen jälkeen (lisää vain; vanha Julkisivuremontti-rivi jää). Tehdyt työt ("ikkunat vaihdettu 2015"),
  lukitus, ovipuhelimet, oviautomatiikka ja ikkunanpesu eivät mene siihen. Lupakuulutuksissa "ikkun" / "ulko-ov" /
  "parvekeov" antavat tämän tyypin (julkisivukorjaus + ikkunat = molemmat).
- Korjattu samalla: vesikaluste- ja patterisanoissa oli ``:n tilalla backspace-merkkejä, joten "hanat" ja
  "patterit" eivät tunnistuneet tekstistä.
- **Kohteet-haku ("Kerro mitä etsit", `app/listings/nl_search.py`)** ymmärtää arkikieltä: remppa, lvi-saneeraus,
  maalämmön/kaukolämmön taivutukset, yhdyssanat (betonijulkisivut, ilmalämpöpumput), hissit/pihat/salaojat
  (= Muu remontti), talon koko ("yli 20 asuntoa", "isot taloyhtiöt"), pääkaupunkiseutu = Uusimaa, luhtitalo/rt/ok-talo,
  "heti", "kahden vuoden sisällä", "2027-2028", lajittelut "isoimmat"/"aikaisimmat". Tarkin osuma voittaa
  ("yläpohjan lisäeristys" ei ole enää kattoremontti). Taloyhtiön nimi ("As Oy ...") ja katuosoite haetaan
  sellaisenaan ("Lukkotie 3" ei ole lukkoremontti). Toinen remonttityyppi näytetään "Ei tunnistettu" -rivillä.
- Analyzer-kehote erottaa ikkunat/ovet julkisivusta: vaatii `n8n/workflows/flowleads-analyzer.json`:n
  uudelleentuonnin. Asiakkaan profiiliin valitaan "Ikkuna- ja oviremontti". Testit: `tests/test_window_door_types.py`.

## Tehty 3.12.2026 (2): urakat "huoneistot, yleiset tilat ja muut"

- Uusi urakkatyyppi **"Yleisten tilojen remontti"** (porrashuoneet, saunaosasto, pesu- ja pyykkitupa,
  kuivaus- ja kerhohuone, väestönsuoja, kellari- ja varastotilat). Aiemmin nämä menivät "Muu remontti" -tyyppiin.
- Yleiset tilat ja **"Huoneistoremontit"** (kylpyhuone-, keittiö- ja pintaremontit) luetaan myös kohteen omasta
  tekstistä (`app/listings/text_types.py`); linjasaneerauksen kylpyhuoneet, hanat, ikkunat, lukitus ja ilmanvaihto
  eivät mene niihin. Ajastin lisää tyypit vanhoihin kohteisiin käynnistyksen jälkeen (lisää vain, ei poista).
  Vanha "Muu remontti" -rivi jää paikalleen, joten "muut"-profiili näkee kohteen yhä.
- Analyzer-kehote tarkennettu (huoneisto / yleiset tilat / muu, esim. hissit ja pihat = Muu). Uusi tyyppi tulee
  Analyzerille CRM:stä heti; tarkennettu kehote vaatii `n8n/workflows/flowleads-analyzer.json`:n uudelleentuonnin.
- Asiakkaan profiiliin valitaan Huoneistoremontit + Yleisten tilojen remontti + Muu remontti
  (`/admin/customers` → Muokkaa tai asiakkaan Asetukset → Urakat). Testit: `tests/test_common_area_types.py`.

## Tehty 6.–7.12.2026: yhteystietojen kattavuus

- **Soittolistan lopputulokset** (PR 58): tarjouspyyntö luo tarjousluonnoksen, tapaaminen menee kalenteriin,
  "Ei kiinnostunut" syyn kanssa siirtää liidin Hävitty-vaiheeseen, uusi "Soita uudelleen" päivällä ja kellonajalla.
- **Toimiston numero kaikille toimiston kohteille** (PR 59, `app/listings/contacts.py`): vähintään kahden saman
  toimiston isännöitsijän yhteinen numero tulkitaan vaihteeksi ja annetaan toimiston numerottomille kohteille
  (`contact_source = "toimisto"`); yhden henkilön omaa numeroa ei jaeta. Pääkäyttäjän sivu
  `/admin/catalogue/offices` listaa toimistot ilman numeroa suurimmasta alkaen (tallennus riveittäin tai CSV).
  Tuotannossa 6.12.: numerollisia kohteita 278 → 447 (5 319:stä), soitettavia odottavia osumia 507 → 1 279.
- **Toimipisteen numero kaupungin mukaan** (7.12., taulu `property_manager_branches`): ketjulle (Oiva, Kodin
  Isännöinti, REIM ...) voi tallentaa eri numeron eri kaupunkeihin; kohde saa ensin oman kaupunkinsa yksikön
  numeron, muuten toimiston yleisen. Hallintasivulla kaupunkivalinta, CSV:ssä sarake `kohteiden_kaupunki`.
- **Enricher ei toimi n8n Cloudista (todettu käsiajolla 7.12., ajo 95539):** Finder.fi palauttaa AWS WAF
  -haastesivun ja Asiakastiedon haku piirtyy vasta selaimessa, joten työnkulku pysähtyy ensimmäiseen kohteeseen
  omaan tarkistukseensa. Suojauksia ei kierretä. Enricherin kytkeminen päälle ei siis auta; jokainen ajo vain
  kuluttaa 10 kohteen yrityskerran (`LISTING_MAX_ATTEMPTS = 3`). Pidä se pois päältä, kunnes lähteet on vaihdettu.
- **Varsinainen pullonkaula on tuontidata:** 3 140 aktiivisella kohteella on vain osoite ja hakutuloksen
  tiivistelmä, ei taloyhtiön eikä isännöitsijän nimeä. Niille ei löydy yhteystietoa millään haulla; nimet pitää
  saada mukaan jo tuontiriveille. Noin 1 010 kohteella on isännöitsijän nimi ilman numeroa (toimistolista auttaa),
  noin 720:llä vain taloyhtiön nimi.

## Tehty 7.12.2026 (2): Lupapisteen lupakuulutukset ja liidisivun korjaukset

- **Toinen kohdelähde: rakennuslupapäätökset** (`app/listings/permit_feed.py`): Lupapisteen julkinen RSS
  (~128 kuntaa) -> Ryhti (vain kerros- ja rivitalot) -> päätös-PDF:n toimenpide -> urakkatyypit -> PRH:n
  taloyhtiönimi -> `import_listings(source="lupapiste")`. Näyttö kirjataan "Lupa myönnetty ...", joten vaihe on
  `decided`. Koko maan kuivaharjoitus: 69 taloyhtiökohdetta (12 nimellä) yhdestä haun ikkunasta. Ajastin
  (`permit_feed_import`, klo 05:15 UTC) on **pois päältä**, kunnes `PERMIT_FEED_ENABLED=true`. Käsin:
  `flask import-permits --dry-run` (Renderin Shell). Myös `scripts/ryhti_permits_to_csv.py` CSV-tuontiin.
- **Liidisivun korjaukset (PR 52:n korjausosa):** katalogiliidi nimetään taloyhtiön ja remontin mukaan
  (`Lead.target_name`), isännöitsijä näkyy yhteyshenkilönä; automaattitehtävät eivät erääntyisi viikonloppuna
  ja ensimmäinen tehtävä nimeää kohteen; jumiin jäänyt AI-rikastus näkyy 15 min jälkeen ja sen voi ajaa uudelleen;
  loput englanninkieliset ilmoitukset suomeksi (`app/core/labels_fi.py`).
- **Sähköpostipohja ja soittorunko poistettu kokonaan** (`app/leads/playbook.py`): asiakkaat kirjoittavat
  omat myyntitekstinsä. PR 52:n remonttiaiheiset myyntitekstit jätettiin pois.

## Tehty 8.12.2026: lupakohteiden automaattinen nimeäminen

- Ensimmäinen oikea ajo 8.12.: 67 kohdetta, 176 osumaa. Vain 10 sai taloyhtiön nimen, koska PRH:n rajapinta
  haetaan vain nimellä ("As Oy Sisaruskuja 8" löytyy, "Asunto Oy Sisarukset" osoitteessa Sisaruskuja 8 ei).
- Nyt nimi haetaan automaattisesti myös paikallisesta rekisteristä (`app/registry`): ensin rakennustunnuksella
  rekisterin rakennus→taloyhtiö-linkistä, sitten taloyhtiöstä, jonka PRH-osoite on täsmälleen tämä osoite samassa
  kunnassa. Osoite, jolla on monta yhtiötä (isännöintitoimisto), ei nimeä ketään, eikä yhtiö, jonka nimi kertoo
  toisen kaupungin tai osoitteen.
- Jokainen päivittäinen ajo nimeää myös aiemmat nimettömät lupakohteet, kun rekisteri oppii ne. PRH-synkka
  on 8.12. aakkosissa L:ssä (~40 kuntaa yössä), joten Tampere, Porvoo, Vantaa ym. täyttyvät muutamassa yössä.
  Arvio heti: 10 → noin 17 nimettyä.

## Tehty 8.12.2026 (2): koko katalogin automaattinen nimeäminen

- Sama rekisterilogiikka koskee nyt kaikkia lähteitä (`app/listings/naming.py`): 3 140 tuodulla kohteella oli vain
  osoite, ja 3 051 niistä odotti asiakkaiden Kohteet-sivuilla. Ajastimen työ `listing_naming` ajetaan joka aamu
  05:45 UTC ja 5 min jokaisen uudelleenkäynnistyksen jälkeen. Karkea arvio heti: noin 110 nimeä; lisää kun PRH-synkka
  ehtii Turkuun, Tampereelle, Vantaalle ja Ouluun (~700 nimetöntä kohdetta). Pois päältä: `LISTING_NAMING_ENABLED=false`.
  Käsin: `flask name-listings --dry-run`.

## Tehty 8.12.2026 (3): rekisterin luvat ja öljylämmitys ennustekohteiksi

- Rekisterin täyttyminen nopeammaksi ajastimen asetuksilla: `REGISTRY_ADDRESS_BATCH_LIMIT=20000` (oli 5 000
  osoitetta yössä) ja `REGISTRY_PRH_LOCATIONS_PER_RUN=80` (oli 25 kuntaa). Yöajo arviolta noin tunti, valmis ennen
  02:00 UTC varmuuskopiota.
- Uudet asetukset (`app/registry/publish.py`): `REGISTRY_PUBLISH_KINDS` (oletus `permit,heating,age`) ja
  `REGISTRY_PUBLISH_UNLINKED_PERMITS` (oletus `true`). Tuotannossa `permit,heating` ja `false`: julkaistaan
  muutoslupa vain rakennukselle, jonka taloyhtiö tunnetaan, ja öljylämmitteiset talot "tarve"-vaiheen ennusteina.
  Ikäarviot (~90 000 rakennusta) jäävät pois. `REGISTRY_TARGETS_PUBLISH=true`, julkaisu ajetaan yöllä
  rekisterisynkan lopussa (23:40 UTC).
- Asiakas näkee ennusteet vain, jos superadmin on kytkenyt sille moduulin `registry_targets` (`/admin/customers`).
  Ryhti kertoo luvasta vain "muu muutostyö", joten lupaennusteet osuvat vain profiileihin, joissa on "Muu remontti".

## Seuraavaksi

Käyttäjän tehtävät (vaativat tilejä ja avaimia):

0. **Uusi domain `flowleads.flowly.fi` (19.11.2026; koodin oletukset tuotannossa 3.12.).** Analyzer-workflow (uusi kenttä `vaihe`) pitää myös tuoda n8n:ään uudelleen. Vaihda Renderin web-palvelun `APP_BASE_URL`
   arvoon `https://flowleads.flowly.fi` (ajastin perii sen). Siitä tulevat sähköpostien linkit (koosteet,
   sekvenssien peruutuslinkit, kuukausiraportti). Vaihda samalla Mailgunin webhook-osoite ja, jos
   kalenteriavaimet on asetettu, `GOOGLE_REDIRECT_URI` / `MICROSOFT_REDIRECT_URI` sekä OAuth-sovellusten
   osoitteet. Tuo n8n Cloudiin uudelleen generoidut työnkulut (CRM-osoite on nyt uusi domain). Vanha
   https://flowleads-crm-zv0a.onrender.com toimii yhä, joten mikään ei ole rikki ennen vaihtoa.
1. (Tehty, tarkistettu 8.12.) **Varmuuskopiot** toimivat: `BACKUP_S3_*` asetettu (kirjoitusavain ajastimella,
   lukuavain webillä), ja `audit_logs` näyttää `backup_created` joka yö 5.12. alkaen (pg_dump). Palautuskoe on
   vielä tekemättä.
2. (Tehty, tarkistettu 8.12.) **Redis:** `REDIS_URL` on asetettu webille ja ajastimelle.
3. **Ympäristömuuttujat** (tarkistettu 8.12. nimien osalta): Mailgun-avaimet, `MAILGUN_WEBHOOK_SIGNING_KEY`,
   `N8N_MASTER_SECRET`, `CALENDAR_ENCRYPTION_KEY` ja `WEBHOOK_ENCRYPTION_KEY` löytyvät webiltä. `OPENAI_API_KEY` ja
   `SENTRY_DSN` eivät näy palvelun omissa muuttujissa (voivat tulla ympäristöryhmästä): tarkista dashboardista.
4. **Sähköposti.** Mailgun-muuttujat on asetettu, mutta `email_logs` on yhä tyhjä (8.12.). Aja
   `flask send-test-email` ja testaa kutsu- ja salasananpalautusviestit.
5. **Renderin health check** käyttöön: blueprint-synkka tai polku käsin palvelun asetuksiin.
5b. (Tehty 8.12.) **Lupakuulutukset päällä.** Tuotannon kuiva-ajo: 128 syötettä, 67 taloyhtiökohdetta (10 nimellä),
   0 virhettä. Ajastimella `PERMIT_FEED_ENABLED=true`; ajo joka aamu 05:15 UTC. Tarkista ensimmäisen ajon loki
   (`permit_feed`) ja kohteet `/admin/catalogue`-sivulta (lähde `lupapiste`).

0. **Aja `flask system-check`** Renderin Shellissä (tai avaa `/admin/system`): se kertoo kohdat 1–5 kerralla.
   Hinta on päätetty: kaikki 149 €/kk + alv (`app/billing/plans.py`).

Claude voi tehdä:

6. Tarkistaa klo 02 UTC jälkeen ajastimen lokista rivit `Scheduled backup starting` / `completed` / `failed`.
   Ennen lokituskorjausta ajastin ei kirjoittanut yöllä mitään.
7. (Tehty) `pg_dump`-versio-ongelma: Python-dumppi otetaan käyttöön automaattisesti; `/admin/system` näyttää
   kumpaa käytetään.
8. (Tehty) `purge-leads`-kuiva-ajon tuplalaskenta.
9. (Tehty) CI: `.github/workflows/tests.yml`. Halutessa mainin suojaus GitHubissa niin, että punainen ajo estää yhdistämisen.
10. (Osittain) Content-Security-Policy on käytössä; `'unsafe-inline'` poistuu, kun inline-skriptit siirretään
    tiedostoihin.

Suositeltavat, ei kiireelliset: oma domain (päivitä `APP_BASE_URL`), Postgresin IP-sallintalistan rajaus
(nyt `0.0.0.0/0`), Sentry, käyttöehdot ja DPA, laskutusprosessi, juuren vanhojen suunnitelmadokumenttien siivous.

## Huomioitavaa

- Kartoituksen korjaukset muuttivat myös tiedostoa `app/auth/routes.py`; alkuperäisen koneen commitoimattomat
  2FA-sivun muutokset pitää yhdistää siihen käsin.

- Alkuperäisellä koneella on commitoimatta toisen session muutoksia, jotka eivät ole gitissä eivätkä siis
  muilla koneilla: 2FA-sivu (`app/auth/routes.py`, `app/static/css/auth-card.css`,
  `app/templates/auth/two_fa_setup.html`, `tests/test_auth_pages.py`) ja n8n-rakentaja (`n8n/README.md`,
  `n8n/tools/build_catalogue_workflows.py`, `tests/test_n8n_catalogue_e2e.py`). Käyttäjä pyysi jättämään ne.
- Käyttäjä kirjoittaa suomeksi; vastaa suomeksi.

## 15.12.2026: jo tehdyt ja päättyneet remontit pois Kohteista (haara `fix/vanhat-remontit`)

- `app/listings/finished.py`: remontti ei ole kohde, jos teksti kertoo vain tehdystä työstä ("lämmönvaihdin uusittu
  2007") tai suunnitelman **loppuvuosi** on ohi. Voimassa oleva suunnitelma ("2024-2028"), päätetty ja epäselvä jäävät.
  Loppuvuosi vanhenee vasta seuraavan vuoden 1.7., joten vuodenvaihde ei poista kohteita.
- Tekstitunnistus (`text_types.py`) ohittaa tehdyt työt eikä enää lue vuodeksi eurosummaa, kokouspäivää tai muun,
  jo tehdyn työn vuotta.
- Ajastin siivoaa kerran päivässä (`clean_finished_targets`); ensimmäinen ajo käynnistyksen jälkeen poistaa arviolta
  29 kohdetta (65 asiakaskohtaista riviä) ja korjaa noin 33 remontin vuoden. Poistetut [profiili, kohde] -parit ovat
  audit-lokin rivillä `finished_targets_removed`. Liideihin ja piilotettuihin ei kosketa.
- Kytkin: `FINISHED_RENOVATIONS_EXCLUDED=false`. Vanha `PAST_RENOVATIONS_EXCLUDED` pysyy pois päältä.
