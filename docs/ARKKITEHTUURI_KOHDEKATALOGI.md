# Oikotie-kohdekatalogi – arkkitehtuuri

> Tämä on FlowLeadsin liidihankinnan nykyinen malli (marraskuu 2026). Se korvaa
> aiemman asiakaskohtaisen SearchJob-putken (Job Poller → Dispatcher → Lead Worker).

## Idea yhdellä lauseella

n8n kerää **kaikki** Oikotien myytävät kohteet jatkuvasti yhteen, kaikille asiakkaille
yhteiseen tietokantaan ja analysoi jokaisen kohteen **kerran** AI:lla. Asiakkaan
**hakuprofiili on pelkkä suodatin** (maakunnat + remonttityyppi + AI-varmuus), ja
CRM tekee profiiliin osuvista kohteista liidit.

Seuraukset:

- Oikotie-haku ja AI-kulu eivät kasva asiakasmäärän mukana, vaan ne tehdään kerran per kohde.
- Uusi asiakas tai profiili saa osumat heti jo kerätystä historiasta (viim. 30 pv).
- Asiakaskohtaisia ajoja, jobeja, jobitokeneita tai tuntien mittaisia n8n-suorituksia ei ole.

## Kokonaiskuva

```
            ┌──────────── n8n ────────────┐                 ┌──────────────── CRM (Flask) ────────────────┐
 Oikotie ──►│ Crawler   (1 h välein)      │──ingest────────►│ listings            (yhteinen katalogi)     │
            │ Analyzer  (10 min välein)   │◄─claim/save────►│ listing_renovations (AI: tulevat remontit)  │
 Finder/  ─►│ Enricher  (30 min välein)   │◄─claim/save────►│ listing_matches     (profiili × kohde)      │
 Asiakast.  └─────────────────────────────┘                 │ listing_crawl_state (keruun kursorit)       │
                                                            │ search_profiles     (suodattimet)           │
                                                            │        │ scheduler 10 min: rematch + liidit │
                                                            │        ▼                                    │
                                                            │ leads (asiakkaan oma pipeline)              │
                                                            └─────────────────────────────────────────────┘
```

Kaikki n8n:n kutsut CRM:ään menevät reitteihin `/api/v1/n8n/listings/*` ja käyttävät
headeria `X-N8N-Secret` (= Renderin `N8N_MASTER_SECRET`). n8n ei koskaan käytä
asiakkaan API-avainta. CRM luo liidit itse.

## Vaiheet

### 1. Keruu – Crawler (`n8n/workflows/flowleads-crawler.json`)

1. `GET /api/v1/n8n/listings/crawl-plan` palauttaa tehtävät:
   - **incremental** jokaiselle maakunnalle: aloitetaan uusimmista (`sortBy=published_sort_desc`, offset 0).
   - **full**-viipale enintään `LISTING_FULL_REGIONS_PER_RUN` (2) maakunnalle: jatketaan
     `listing_crawl_state.full_offset`-kursorista, enintään `LISTING_FULL_PAGES_PER_RUN` (30) sivua per ajo.
     Full pass on sekä alkutäyttö (backfill) että viikoittainen päivitys (`LISTING_FULL_REFRESH_DAYS` = 7).
2. Jokaiselle tehtävälle: Oikotien hakusivu (sijainnit + evästeet) → bootstrap (ota-token) → API-sivu → `POST /ingest`.
3. CRM päättää jatkon (`continue`):
   - incremental jatkuu niin kauan kuin sivulta tuli uusia kohteita (max `LISTING_INCREMENTAL_MAX_PAGES` = 10),
   - full jatkuu ajon viipaleen loppuun,
   - alle 24 kohteen sivu = viimeinen sivu.
4. Ingest tekee upsertin tunnisteella (`source`, `external_id` = Oikotie cardId). Jos kuvausteksti muuttui, kohde menee uudelleen analysoitavaksi.
5. **Poistuneet kohteet**: kun full pass valmistuu, kohde merkitään epäaktiiviseksi vain, jos se puuttui
   **kahdesta peräkkäisestä** full passista (`prev_full_started_at`). Yksi pass voi ohittaa kohteen, koska
   offsetit siirtyvät kesken passin. Jos kohde ilmestyy uudelleen, se aktivoituu.

### 1b. Tuonti muusta lähteestä (`app/listings/import_services.py`)

> **Tilanne 11.11.2026:** Oikotien bottisuojaus (DataDome) estää n8n Cloudin pyynnöt, myös vanhan Lead Workerin
> (403 + captcha jo hakusivulla). Crawler pysähtyy ensimmäiseen estoon eikä kierrä suojausta. Kohteita saadaan
> katalogiin toistaiseksi vain tuonnilla.

Katalogi ei ole sidottu Oikotiehen: kohteen voi tuoda mistä tahansa lähteestä, johon on käyttöoikeus
(lisensoitu datasyöte, kumppanin vienti, oma selvitys). Tuodulla kohteella `listings.source` on jokin muu kuin
`oikotie` (oletus `import`), ja siitä syntyvän liidin `source` on `import`.

- **CSV tai Excel (.xlsx)** (superadmin): `/admin/catalogue` → *Tuo kohteita tiedostosta*. Mallitiedosto:
  `/admin/catalogue/import-template.csv`. Erotin `;`, `,` tai sarkain; UTF-8, UTF-16 tai Windows-1252.
  Otsikkorivin yläpuolella saa olla otsikoita; virheilmoitusten rivinumero on tiedoston oma (`app/core/table_files.py`).
- **API** (automaattinen syöte): `POST /api/v1/n8n/listings/import` `{source, listings:[…]}`, sama rivimuoto.
- **Rivi, jolla on `remonttityyppi`** (yksi tai useampi, erotin `;`): tallennetaan analysoituna (varmuus 100, ellei
  `varmuus` anneta), täsmäytetään heti ja liidit syntyvät samassa kutsussa. Ei AI:ta eikä n8n:ää.
- **Rivi, jolla on vain `teksti`** (≥ 30 merkkiä): menee Analyzerin jonoon. `/analysis/claim` palauttaa sille
  `fetch_detail: false`, jolloin Analyzer analysoi tuodun tekstin eikä hae sivua.
- Pakolliset: `maakunta` sekä `taloyhtio` tai `osoite`. Tunniste (`tunniste`) on vapaaehtoinen: ilman sitä se
  lasketaan taloyhtiöstä, osoitteesta ja kaupungista, joten sama rivi päivittää eikä tuplaa.
- Virheelliset rivit raportoidaan (`errors`), muut tuodaan. Enintään 2000 riviä per tuonti.
- Tuodut kohteet eivät vanhene Oikotien "poistunut"-logiikalla; profiilin historiaikkuna (30 pv) koskee niitäkin.

### 2. Analyysi – Analyzer (`flowleads-analyzer.json`)

1. `POST /analysis/claim {limit: 20}` lukitsee kohteet (`analysis_status=processing`). Uusimmat tulevat ensin,
   joten tuoreet kohteet ohittavat alkutäytön. Vastauksessa tulee myös `remonttityypit` (CRM:n lista on ainoa totuus).
2. Per kohde: detaljisivu → teksti → **yksi AI-kutsu** (AI Agent + Claude Haiku 5.5), joka palauttaa taloyhtiön,
   isännöitsijän yhteystiedot ja **kaikki tulevat remontit luokiteltuna CRM:n remonttityyppeihin**
   (confidence 0–100, ajankohta, lainaus).
3. `POST /<id>/analysis` tallentaa tuloksen. CRM hylkää tuntemattomat tyypit ja rajaa confidencen.
   Heti tallennuksen jälkeen `match_listing` etsii osuvat profiilit.
4. Yrityskerrat lasketaan claimissa. `LISTING_MAX_ATTEMPTS` (3) jälkeen status on `failed`. Yli
   `LISTING_CLAIM_TIMEOUT_MINUTES` (30) jumissa ollut claim jaetaan uudelleen.
5. Analyzer hakee lisää eriä, kunnes jono tyhjenee tai ajoa on kulunut 7 min.

### 3. Täsmäytys ja liidit – CRM (`app/listings/services.py`)

- **Osuma** (`listing_matches`): profiili on aktiivinen, kohteen maakunta kuuluu profiilin alueisiin
  ("Koko Suomi" = kaikki), ja kohteella on jokin profiilin remonttityypeistä vähintään `min_confidence`-varmuudella.
- **Lisäsuodattimet** (kaikki valinnaisia, tyhjä = ei rajaa): `remonttityypit` (useampi tyyppi; `remonttityyppi` on
  listan ensimmäinen), `cities` (kaupungit, kirjainkoolla ei väliä), `timing_within_years` (remontti enintään N vuoden
  päässä, vertaa `listing_renovations.timing_year`), `build_year_min`/`build_year_max` ja `building_types`
  (`BUILDING_TYPES`). **Tuntematon arvo ei koskaan pudota kohdetta**: jos kohteen rakennusvuotta, talotyyppiä tai
  remontin vuotta ei tiedetä, kohde tulee mukaan. Logiikka: `_listing_passes` + `_best_renovation`.
- Asetussivun **esikatselu** (`POST /settings/search-profiles/preview`) laskee samalla funktiolla (`wanted_listings`),
  montako osumaa tallentamaton suodatin antaisi nyt.
- `match_listing(listing)` ajetaan, kun uusi kohde on analysoitu. `rematch_profile(profile)` ajetaan, kun
  profiili luodaan, **aktivoidaan** tai sen suodatin muuttuu (`needs_rematch=True`), ja se ottaa kohteet viimeiseltä
  `LISTING_MATCH_HISTORY_DAYS` (30) päivältä. Ei-aktiivisen profiilin lippu nollataan, joten aktivointi pitää tehdä
  `activate_profile()`-funktiolla (asettaa lipun takaisin).
- **Osuma ei muutu liidiksi itsestään.** Odottavat osumat (`status=pending`) näkyvät asiakkaan **Kohteet**-sivulla
  (`/targets`, `app/listings/target_routes.py` + `target_services.py`). Käyttäjä siirtää kohteen liidiksi
  (`transfer_targets` → `materialize_match`) tai piilottaa sen (`status=dismissed`, palautettavissa). Saatavilla
  olevien kohteiden määrä näkyy kojelaudassa, sivupalkissa ja superadminin asiakaslistassa (`count_targets`).
  Jos sama kohde osuu organisaation useaan profiiliin, se on yksi kohde.
- Vanha automaattinen luonti on jäljellä vain asetuksen takana: `LISTING_AUTO_CREATE_LEADS=true` saa
  `materialize_pending_matches()`-funktion tekemään odottavista osumista liidit uusimmat ensin, enintään profiilin
  `daily_lead_limit` (oletus 50, 0 = ei rajaa) per UTC-päivä. Oletuksena pois, jolloin päivärajalla ei ole merkitystä.
- Liidi luodaan `upsert_lead`-funktiolla (sama kuin API) ja liidireitityksellä:
  - `source=oikotie`, `source_ref=oikotie-<cardId>` (uniikki per organisaatio)
  - isännöitsijä = company
  - `gdpr_legal_basis=legitimate_interest`
  - kohteen tiedot `metadata`:ssa (`ai_contact_info`), jotka liidin sivu näyttää (`app/leads/property_info.py`)
- **Liidi = taloyhtiön remonttikohde, ei isännöitsijä.** Katalogi tunnistaa liidin vain Oikotie-viitteellä
  (`upsert_lead(..., match_by_email=False)`), koska sama isännöitsijän sähköposti on kymmenillä taloyhtiöillä.
- **Sama taloyhtiö, toinen asunto myynnissä**: jos profiililla on jo liidi samasta taloyhtiöstä (nimi + kaupunki),
  uusi osuma liitetään siihen (`status=merged`, liidille aktiviteettimerkintä). Uutta liidiä ei synny eikä päivärajaa
  kulu. Myöhemmin löytyvät yhteystiedot päivitetään yhteiseen liidiin.
- Osuman status pysyy `lead_created`, vaikka liidi poistettaisiin, joten poistettua liidiä ei luoda uudelleen.
- Ajastin (`app/scheduler.py`, `listing_matching`, 10 min) ajaa `rematch_profiles` + `merge_into_existing_leads`
  (saman taloyhtiön toinen asunto liittyy olemassa olevaan liidiin) ja `materialize_pending_matches` vain, jos
  `LISTING_AUTO_CREATE_LEADS` on päällä.

### 4. Yhteystiedot – Enricher (`flowleads-enricher.json`)

- Kohde menee yhteystietojonoon (`contact_status=pending`) vain, jos **jokin profiili osui siihen** eikä
  kohteella ole isännöitsijän puhelinta eikä sähköpostia. Kalliita Finder/Asiakastieto-hakuja ei siis tehdä turhaan.
- `POST /contacts/claim` → tuotannon Finder/Asiakastieto/AI-ketju (sama kuin vanhassa Lead Workerissa) → `POST /<id>/contacts`.
- CRM täydentää kohteen tyhjät kentät ja päivittää kaikki kohteesta tehdyt liidit (puhelin, sähköposti, yritys, verkkosivu).

### 5. Asiakkaan käyttöönotto (`app/admin/`)

- **Luo asiakas** (`onboarding_services.create_customer`): organisaatio + admin + aktiivinen profiili. Ei API-avainta
  eikä hakujobia. Admin saa väliaikaisen salasanan, joka on pakko vaihtaa ensikirjautumisessa
  (`users.must_change_password`, `/auth/change-password`).
- **Kutsu asiakas** (`invite_services`): asiakas asettaa itse salasanan ja valitsee alueet. Profiili on heti
  aktiivinen, eli erillistä "aktivoi lähde" -vaihetta ei tarvita. `activate_source` on jäljellä vain pois kytketyille profiileille.
- Kummassakin tapauksessa kohteet katalogin viime viikoilta tulevat Kohteet-sivulle seuraavalla `listing_matching`-ajolla (≤ 10 min).
- **Valinnaiset toiminnot** (`organizations.enabled_features`, `app/core/features.py`): sekvenssit, automaatiot ja
  AI-rikastus. Uudella organisaatiolla kaikki päällä; kutsuttu asiakas valitsee sallituista. Superadmin muuttaa
  asiakaslistasta. Superadminia ei rajata.
- Laskutus tehdään toistaiseksi käsin, CRM:ssä ei ole tilaustenhallintaa.

### 6. Valvonta ja säilytys

- **Kohdekatalogin tila** (`/admin/catalogue`, `catalogue_health()`): maakuntakohtainen keruun tila ja virheet, jonot
  sekä lista huomiota vaativista asioista.
- **Hälytys** (ajastin `catalogue_health_check`, 1 h): jos keruu tai analyysi on ollut pysähdyksissä yli
  `LISTING_STALE_HOURS` tai jossain maakunnassa on keruuvirhe, superadminit saavat sähköpostin, enintään kerran
  `LISTING_ALERT_INTERVAL_HOURS` aikana (kirjataan audit-lokiin `catalogue_alert_sent`).
- **Säilytys** (ajastin `listing_retention`, päivittäin): Oikotieltä poistuneet kohteet remontteineen ja osumineen
  poistetaan `LISTING_RETENTION_DAYS` päivän kuluttua poistumisesta. Asiakkaan liidit jäävät asiakkaan CRM:ään.

### 7. Taloyhtiö yhtenä kohteena, pisteet ja kartta

- **Taloyhtiön avain** (`app/listings/housing.py`): `listings.company_key` = `n:<nimi>|<kaupunki>` normalisoidusta
  nimestä ("As. Oy Kallio" = "Asunto Oy Kallio"), `y:<Y-tunnus>` vain riveille, joilla ei ole nimeä. Avain pidetään
  ajan tasalla SQLAlchemyn `before_flush`-kuuntelijalla; `reconcile_company_key` liittää nimettömän rivin saman
  Y-tunnuksen nimettyyn taloyhtiöön vain, jos Y-tunnus osoittaa yhteen nimeen (tuontitiedostoissa on ollut
  isännöitsijän Y-tunnus taloyhtiön sarakkeessa). Vanhat rivit saavat avaimen ajastimessa (`backfill_company_keys`).
- **Yksi kohde per taloyhtiö**: `_visible_match_ids` ryhmittelee taloyhtiön mukaan. Piilotus, palautus
  ja siirto liidiksi koskevat koko taloyhtiötä; siirrossa muut ilmoitukset yhdistyvät samaan liidiin. Taloyhtiö, jolla on jo liidi, ei näy
  kohteena; ajastin yhdistää sen uudet ilmoitukset liidiin (`merge_into_existing_leads`, organisaatiokohtainen).
- **Pisteet 0–100** (`score_target`): vaihe 20, varmuus 30, ajoitus 20, yhteystiedot 15, tuoreus 10, signaalit 5
  (ks. "Kuratoidut kohteet").
  Kohteet-sivun Sopivuus (`app/listings/fit_services.py::company_fit`) = pisteet × 0,9 + asiakkaan aiempien
  siirtojen ja piilotusten ±25; oletusjärjestys "Sopivimmat ensin". `listing_matches.score` tallentaa pohjapisteet
  (oma ajastintyö `target_scores` kerran tunnissa, uusille osumille heti: `rematch_profile` pisteyttää organisaation
  yhdellä ajolla ja `match_listing` laskee alkupisteet saman taloyhtiön muiden kohteiden kanssa). "Sopivimmat ensin"
  (`target_services._list_by_fit`) ei pisteytä kaikkia kohteita: se laskee jokaiselle parhaan mahdollisen Sopivuuden
  tallennetuista pisteistä ja opitun bonuksen ylärajasta (tyyppi, maakunta, vuosikymmen, `Preferences.bonus_upper_bound`)
  ja lopettaa, kun seuraava ei enää voi nousta sivulle (varmuusvara `_FIT_SLACK`). Järjestys on sama kuin kaikkien
  pisteyttämällä (`tests/test_scale_fixes.py`). Ikäarviot (putket 50 v, katto 35 v ...) näytetään taloyhtiökortilla erikseen eivätkä
  vaikuta pisteisiin.
- **Taloyhtiökortti**: pisteet, signaalien aikajana (ilmoitukset, remonttimaininnat, yhteystiedot, kohteen tila,
  liidin myyntityö) sekä hallituksen puheenjohtaja, huoltoyhtiö ja isännöintitoimiston tiedot.
- **Yhteystiedot** (`app/listings/contacts.py`): `listings.hallitus_pj*`, `huoltoyhtio*` ja jaettu taulu
  `property_manager_offices` (Y-tunnus, osoite, vaihde, sähköposti, www). Tuonti: kohdetiedoston lisäsarakkeet,
  toimistolista `/admin/catalogue` tai `POST /api/v1/n8n/listings/managers/import`. Analyzer poimii huoltoyhtiön ja
  isännöitsijän nimen.
- **Kartta** (`/targets/map`, `app/listings/geo.py`): sijainti tuonnin koordinaateista (`lat`/`lon`), valinnaisesta
  osoitteen geokoodauksesta (`GEOCODING_ENABLED`, ajastin `geocode_listings`, Nominatim, kerran per kohde) tai kunnan /
  maakunnan keskipisteestä (`geo_data.py`, merkitään likimääräiseksi). Leaflet omalta palvelimelta, laatat
  `MAP_TILE_URL`.
- **Haku tavallisella kielellä** (`/targets/ask`, `app/listings/nl_search.py`): teksti → samat suodattimet kuin
  suodatinpalkissa; valinnainen tekoäly (`NL_SEARCH_AI_ENABLED`) saa palauttaa vain tarjolla olevia arvoja.

## Tietomalli (`app/listings/models.py`)

| Taulu | Sisältö |
|---|---|
| `listings` | Kohde (uniikki `source`+`external_id`): osoite, kaupunki, maakunta, hinta, kuvaus, `build_year`, `building_type`, `content_hash`, `first/last_seen_at`, `is_active`. Lisäksi analyysin tila ja isännöitsijätiedot sekä yhteystietojonon tila. |
| `listing_renovations` | Kohteen tulevat remontit: `remonttityyppi` (yksi `REMONTTITYYPIT`-arvoista), `confidence`, `timing`, `timing_year`, `evidence`. |
| `listing_matches` | Profiili × kohde (uniikki). `status` = pending/dismissed/lead_created/merged, `lead_id` (SET NULL), `lead_created_at`. |
| `listing_crawl_state` | Per maakunta: `full_offset`, `full_started_at`, `prev_full_started_at`, `full_completed_at`, `last_incremental_at`, `last_error`. |
| `search_profiles` (+) | `min_confidence` (60), `daily_lead_limit` (50), `needs_rematch` sekä lisäsuodattimet `remonttityypit`, `cities`, `timing_within_years`, `build_year_min/max`, `building_types`. |

Rakennusvuosi ja talotyyppi tulevat Oikotien kortista, jos kortissa on ne (`buildingData`), ja muuten AI-analyysistä
(`rakennusvuosi`, `talotyyppi`). Kortin arvo voittaa. **Kortin kenttänimet on tarkistettava ensimmäisestä oikeasta
Crawler-ajosta**, koska Oikotie ei vastaa kehityskoneelle; AI-polku toimii kortista riippumatta.

Migraatiot: `e3f4a5b6c7d8_add_listing_catalogue.py` ja `f4a5b6c7d8e9_add_profile_filters_and_onboarding.py`.

## API (`app/listings/routes.py`, kaikki vaativat `X-N8N-Secret`)

| Metodi ja polku | Kuka | Mitä |
|---|---|---|
| `GET /api/v1/n8n/listings/crawl-plan` | Crawler | `{tasks:[{maakunta, slug, mode, offset, max_pages}]}` |
| `POST /api/v1/n8n/listings/ingest` | Crawler | `{maakunta, mode, offset, page_in_run, listings:[{external_id,url,kaupunki,osoite,hinta,alue,description,published_at,build_year?,building_type?}], error?}` → `{created, updated, removed, continue, next_offset}` |
| `POST /api/v1/n8n/listings/import` | muu syöte | `{source?, listings:[{taloyhtio, osoite, kaupunki, maakunta, remonttityyppi? \| renovations?, timing?, description?, isannoitsija?, isannoitsija_puh?, isannoitsija_email?, build_year?, building_type?, url?, external_id?}]}` → `{created, updated, analysed, queued, matches, leads_created, errors}` |
| `POST /api/v1/n8n/listings/analysis/claim` | Analyzer | `{limit}` → `{listings:[…, source, fetch_detail], remonttityypit:[…], talotyypit:[…]}` |
| `POST /api/v1/n8n/listings/<id>/analysis` | Analyzer | `{status:"done", taloyhtio, isannoitsija, isannoitsija_puh, isannoitsija_email, rakennusvuosi, talotyyppi, tulevat_remontit, renovations:[{remonttityyppi, confidence, timing, evidence}]}` tai `{status:"failed", error}` |
| `POST /api/v1/n8n/listings/contacts/claim` | Enricher | `{limit}` → `{listings:[…]}` |
| `POST /api/v1/n8n/listings/<id>/contacts` | Enricher | `{status:"done", isannoitsija, phone, email, website, source}`, `{status:"not_found"}` tai `{status:"failed"}` |

## Asetukset (env, oletukset `app/config.py`)

| Muuttuja | Oletus | Merkitys |
|---|---|---|
| `LISTING_CRAWL_REGIONS` | `all` | `all` = koko Suomi; `active` = vain aktiivisten profiilien maakunnat |
| `LISTING_INCREMENTAL_MAX_PAGES` | 10 | incremental-sivujen yläraja per maakunta per ajo |
| `LISTING_FULL_PAGES_PER_RUN` | 30 | full passin sivuja per maakunta per ajo |
| `LISTING_FULL_REGIONS_PER_RUN` | 2 | montako maakuntaa full passissa per ajo |
| `LISTING_FULL_REFRESH_DAYS` | 7 | kuinka usein full pass ajetaan uudelleen |
| `LISTING_MATCH_HISTORY_DAYS` | 30 | uuden profiilin historiaikkuna |
| `LISTING_MAX_ATTEMPTS` | 3 | analyysin / yhteystietohaun yrityskerrat |
| `LISTING_CLAIM_TIMEOUT_MINUTES` | 30 | jumissa olevan claimin vapautus |
| `LISTING_RETENTION_DAYS` | 90 | poistuneen kohteen säilytysaika (0 = ei poisteta) |
| `LISTING_STALE_HOURS` | 6 | näin pitkä hiljaisuus keruussa/analyysissä = hälytys |
| `LISTING_ALERT_INTERVAL_HOURS` | 24 | hälytyssähköpostien vähimmäisväli |
| `SEARCH_JOBS_ENABLED` | `false` | vanhan SearchJob-putken ajastimet (pois päältä) |

## Vanha SearchJob-putki

`app/search/` -jobikoodi (`/api/v1/n8n/jobs`, jobitokenit, heartbeatit) on yhä koodissa ja testattu,
mutta ajastin ei luo jobeja (`SEARCH_JOBS_ENABLED=false`), eikä sille ole enää n8n-workflowta.
Hakuprofiilin vanhat kentät `schedule_description` ja `crm_api_key` ovat käyttämättömiä, eikä niitä näytetä lomakkeella.
Käyttöönotto ei enää luo hakujobeja eikä n8n-API-avaimia.
Kun katalogi on todettu tuotannossa toimivaksi, jobikoodin voi poistaa.

## Yksi taloyhtiö kaikista lähteistä (vaihe 1/3, 18.11.2026)

Tavoite: jokainen lähde (Oikotie, tuonnit, PRH, Ryhti ja myöhemmin esim. Hilma, Lupapiste, Varken avustukset)
kulkee saman putken läpi: **tunnistus → ennuste → kategorisointi asiakkaiden profiileihin**. Vaihe 1 tunnistaa.

- `HousingCompany` (`housing_companies`) on taloyhtiö lähteestä riippumatta; `HousingCompanyAddress` sen katuosoitteet
  (`identity.street_key`, esim. `koulukatu5`) kunnittain. Linkit: `Listing.housing_id`,
  `RegistryHousingCompany.housing_id`, `RegistryBuilding.housing_id`.
- `housing_registry.resolve(Candidate)`: sama sääntö kaikille lähteille. 1) Y-tunnus, 2) normalisoitu nimi samassa
  kunnassa (ei, jos Y-tunnukset eroavat), 3) katuosoite samassa kunnassa, kun nimet eivät ole ristiriidassa. Jos mikään
  ei osu, syntyy uusi yhtiö. Kun rivi osoittaa kaksi yhtiötä samaksi (Y-tunnus löytää yhden, nimi toisen), ne yhdistetään
  (`merge_companies`). Nimetön yhtiö (Ryhdin rakennus) saa nimen, kun ilmoitus samassa osoitteessa nimeää sen.
- Tiedot täydentävät, eivät korvaa; rakennuksen fyysisissä tiedoissa (vuosi, asunnot, tyyppi, sijainti) Ryhti voittaa.
- Ajot: `resolve_listings()` `listing_matching`-työssä (uudet ja uudelleennimetyt ilmoitukset; nimen tai kaupungin muutos
  nollaa `housing_id`:n), `resolve_registry()` rekisterihaun vaiheena `resolve`. Uusi lähde tarvitsee vain sovittimen,
  joka tekee riveistään `Candidate`-olioita.
- Superadmin: `/admin/housing` (Taloyhtiöt): määrät lähteittäin, montako on sekä ilmoituksessa että rekisterissä, haku.
- Mitattu Tampere, Nokia ja Pirkkala: 9 439 taloyhtiötä 32 sekunnissa; esittelyilmoitukset löysivät Ryhdin rakennuksen
  osoitteella ja PRH:n yhtiön nimellä.
- Testit: `tests/test_housing_registry.py`.

### Vaihe 2/3: ennuste taloyhtiötä kohden (`app/listings/forecast.py`, `HousingRenovation`)

Havainnot: ilmoitusten remonttimaininnat (vaihe, vuosi, varmuus, lainaus), ilmoitustekstin jo tehdyt remontit
(`done_renovations`: "putket uusittu 2015" = tehty-verbi, mennyt vuosi, ei tulevaisuuden sanaa; tyyppi saa lähimmän
vuoden) ja rakennusten rekisterisignaalit (lupa, öljylämmitys, ikä). Säännöt remonttityypeittäin:

1. Tehty remontti tyypin tavallisen välin sisällä (putki 50 v, katto 35, julkisivu 40, sähkö 50, lämmitys 25 ...)
   kumoaa saman tyypin ennusteet; ilmoituksen mainintaa se ei kumoa.
2. Muutostyölupa tekee suunnitellusta luvanvaraisesta remontista (putki, julkisivu, katto, lämmitys, yläpohja)
   päätetyn, eikä lupaa näytetä silloin erikseen "Muu remontti" -rivinä.
3. Vaihe = pisimmälle edennyt havainto, vuosi = sen aikaisin, varmuus = paras +10, kun ilmoitus ja rekisteri
   osoittavat samaan remonttiin (enintään 95). `estimate` = takana vain rekisteriarviot.
4. Julkaistuja ennustekohteita (`Listing.is_estimate`) ei lasketa kahteen kertaan.

Ajot: `compute_outlooks()` `listing_matching`-työssä muuttuneille (uusi tieto tai ilmoitus analysoitu edellisen
laskennan jälkeen) ja rekisterihaun vaiheena `outlook` kaikille rekisteriin liittyville. Superadmin `/admin/housing`
näyttää näkymän ja perusteet. Mitattu: 9 439 taloyhtiötä 1,3 sekunnissa. Testit: `tests/test_forecast.py`.

Kun taloyhtiön remonttityypit muuttuvat (tehty remontti kumosi yhden, uusi lähde toi toisen), sen ilmoitukset
täsmätään uudelleen (`forecast._rematch`).

### Vaihe 3/3: Kohteet taloyhtiötasolla

- **Ryhmittely:** tunnistetun ilmoituksen `company_key` on `h:<taloyhtiön id>` (`housing._refresh_keys`). Kaikki
  "yksi taloyhtiö = yksi kohde" -logiikka (Kohteet, siirto, piilotus, liidiin yhdistäminen, taloyhtiökortti) toimii
  siis lähteiden yli: Oikotie-ilmoitus, tuontirivi ja saman yhtiön rekisteriennuste ovat yksi kohde.
  Yhdistäminen (`merge_companies`) päivittää avaimet. Tunnistamaton ilmoitus käyttää edelleen nimeä ja kaupunkia.
- **Pisteet, luokka ja rivin remontit** luetaan taloyhtiön näkymästä (`housing.company_outlook` /
  `company_renovations`, `OutlookRenovation`), kun se on laskettu: vaihe, vuosi, kahden lähteen varmuus, lähteet ja
  perusteet. Muuten ilmoitusten omat remontit kuten ennen.
- **Täsmäys:** `_best_renovation` hyväksyy vain remonttityypit, jotka ovat yhtiön näkymässä; tehty remontti poistaa
  siis ennustekohteen asiakkaalta.
- Testit: `tests/test_housing_targets.py`.

## Kuratoidut kohteet: profiiliin sopivat, selitettyinä (18.11.2026)

**Soitettavat ensin (22.12.2026).** Kohteet-sivu avautuu kohteisiin, joissa isännöitsijän tai hallituksen
puheenjohtajan puhelinnumero on tiedossa millä tahansa taloyhtiön ilmoituksella. Muut ovat välilehdellä "Numero puuttuu"
(`?tab=nophone`) ja siirtyvät soitettaviin, kun numero löytyy. Sivupalkin ja kojelaudan luku on soitettavien määrä. Jos
yhdelläkään ei ole numeroa, jakoa ei tehdä (`target_services.main_segment`). Ylläpidon asiakaslista laskee molemmat.

**Julkisivu vai ikkunat (22.12.2026).** Jos julkisivuremontiksi merkityn rivin oma todiste kertoo vain ikkunoista tai ovista,
tyyppi vaihtuu muotoon "Ikkuna- ja oviremontti" (`text_types.correct_facade_type`): tuonnissa ja analyysissa heti, vanhoille
riveille kerran ajastimen käynnistyessä. Liideihin ja piilotettuihin ei kosketa. Audit-lokissa `facade_types_corrected`.

Kohteet-sivu näyttää sen, mikä sopii asiakkaan profiiliin, ei kiinteää määrää parhaita. Taloyhtiö näkyy, kun
- sen remontti on asiakkaan urakka ja profiilin alueella (oletus Koko Suomi, asiakas rajaa suodattimilla),
- remontti on **päätetty tai suunniteltu** ja
- se alkaa profiilin aikaikkunassa (`SearchProfile.timing_within_years`, oletus 2 = tänä vuonna ja kahtena seuraavana,
  `DEFAULT_TIMING_YEARS`; tyhjä = ei rajaa; tuntematon vuosi ei sulje pois; vuoden vaihtuessa profiilit täsmätään
  uudelleen, `roll_timing_windows`).

Pelkät tarpeet ovat listan alla suljetussa **Ennakoi**-osiossa (5 parasta ja "Näytä kaikki" → `?tab=need`).
Jokaisella rivillä on yksi selkokielinen syy (`target_services.why_line`), esim. "Putkiremontti päätetty, alkaa 2027 ·
isännöitsijän puhelin ja sähköposti tiedossa". Harvemmin tarvitut hakuehdot (alkamisvuosi, talotyyppi, järjestys,
"Kerro mitä etsit", tallennetut haut) ovat "Lisää hakuehtoja" -kohdan takana. Pisteet ja luokat järjestävät listan.

### 1. Remontin vaihe (`app/listings/stages.py`, `ListingRenovation.stage`)

| Vaihe | Milloin | Esimerkkejä |
|---|---|---|
| Päätetty (`decided`) | taloyhtiö on päättänyt | yhtiökokous päätti, urakoitsija valittu tai kilpailutus käynnissä, työt alkaneet, lupa myönnetty |
| Suunniteltu (`planned`) | suunnitelmassa, ei päätetty | PTS tai suunnitelma vuodella, hankesuunnittelu tai kuntotutkimus käynnissä, "ei vielä päätetty, PTS 2029" |
| Tarve (`need`) | ei päätöstä eikä suunnitelmaa | "edessä lähivuosina", ikäennuste, öljylämmitys |

Analyzer palauttaa vaiheen kentässä `vaihe` (`paatetty` / `suunniteltu` / `tarve`, epävarmassa alempi). Kun sitä ei ole
(tuonti, vanhat rivit, rekisterit), vaihe luetaan perusteesta ja ajoituksesta säännöillä: päätössanat, paitsi kun ne
koskevat suunnittelua tai kuntotutkimusta ("hyväksyi hankesuunnittelun" = suunniteltu); vuosi tai suunnitelmasana =
suunniteltu; muuten tarve. Rekisteriennusteessa vain muutostyölupa on päätös. Tallennetaan flushissa
(`housing._refresh_keys`); vanhat NULL-rivit luetaan lennossa.

### 2. Pisteet 0–100 (`housing.score_target`, taloyhtiön kaikki ilmoitukset, vain asiakkaan urakat)

| Osa | Max | Laskenta |
|---|---|---|
| Vaihe | 20 | pisimmällä oleva remontti: päätetty 20, suunniteltu 10, tarve 0 |
| Varmuus | 30 | varmin remontti: varmuus % × 0,3 |
| Ajoitus | 20 | aikaisin vuosi: tänä tai ensi vuonna 20, kahden vuoden päästä 16, 3–4 v 10, myöhemmin 4; pelkkä "suunnitteilla" 8, ei tietoa 5 |
| Yhteystiedot | 15 | puhelin ja sähköposti 15, toinen 10, pelkkä nimi 4 (isännöitsijä tai hallituksen pj) |
| Tuoreus | 10 | uusin signaali alle 30 pv 10, alle 3 kk 6, vanhempi 2 |
| Signaalit | 5 | ilmoituksia + remonttityyppejä: 2 → 3, 3+ → 5 |

Kohteet-sivun Sopivuus = pisteet × 0,9 + asiakkaan siirroista ja piilotuksista opittu ±25 (`fit_services`).

### 3. Luokka (`housing.classify`, `ListingMatch.tier`)

- **A Kuuma**: päätetty tai suunniteltu, pisteet ≥ 70, alkaa kahden vuoden sisällä (ajoitus ≥ 16) ja puhelin tai sähköposti
  (yhteystiedot ≥ 10). Ennuste ei ole koskaan A.
- **B Hyvä**: päätetty tai suunniteltu, pisteet ≥ 50.
- **C Seurattava**: päätetty tai suunniteltu, heikompi.
- **T Tarve**: vain tarve. Näytetään **Ennakoi**-osiossa, ei koskaan päälistalla.

### 4. Läpipäästö (`target_services.release_targets`, `released_at`; NULL = jonossa)

Kaksi listaa: **päälista** (päätetyt ja suunnitellut) ja **Ennakoi** (tarpeet). Oletuksena kaikki profiiliin sopivat
näkyvät: `TARGETS_VISIBLE_LIMIT` 0 (ei rajaa), `TARGETS_MIN_TIER` C, `TARGETS_NEED_LIMIT` 0 (-1 = ei Ennakoi-osiota,
jolloin tarve on päälistalla C:nä). Superadmin voi silti asettaa asiakkaalle ylärajan tai alimman luokan. Asiakaskohtaisesti `/admin/customers` (`targets_visible_limit`,
`targets_min_tier`). Parhaat ensin; saman taloyhtiön uusi ilmoitus liittyy näkyvään kohteeseen ilman paikkaa.
Siirto ja piilotus täyttävät heti; täydellä listalla selvästi parempi (parempi luokka tai +10 pistettä) vaihtaa paikkaa
heikoimman sellaisen kanssa, joka on ollut näkyvissä `TARGETS_SWAP_AFTER_DAYS` (3) päivää käsittelemättä.
"Uusi" = näkyviin päästetty (päiväkooste, tallennetut haut, "uusi"-merkki; vain päälista). Sivupalkin luku on päälistan.

Ajot: täsmäyksen jälkeen, `listing_matching` (10 min), `target_scores` (tunti), siirto, piilotus ja asetusmuutos.
Testit: `tests/test_profile_fit_targets.py`, `tests/test_renovation_stages.py`, `tests/test_target_release.py`.

## Julkiset rekisterit (Ryhti, PRH): vain sisäinen, ei asiakkaille

`app/registry/` hakee avoimen datan (CC BY 4.0, ei avainta), yhdistää sen ja laskee siitä remonttisignaaleja.
**Mikään ei näy asiakkaille:** se ei luo `Listing`-, `ListingMatch`- eikä kohderivejä. Superadmin näkee tilan ja
esikatselun sivulla `/admin/registry` (asetusvalikko → Julkiset rekisterit). Signaalien julkaisu katalogiin on
erillinen myöhempi vaihe (tarvitsee "ennuste"-merkinnän Kohteet-sivulle, jotta arviota ei luule tosiasiaksi).

| Vaihe | Lähde | Mitä |
|---|---|---|
| `buildings` | Ryhti `ryhti_building/.../avoimet_rakennukset` | Kerrostalot ja pientalot, joissa on vähintään 3 asuntoa (= rivitalo), käytössä. Valmistumisvuosi, julkisivu, rakentamistapa, lämmitys, huoneistot, sijainti. Muutosten haku `aikaleima_utc`:n mukaan. |
| `permits` | Ryhti `avoimet_lupa_rakennukset` | Muutostyöluvat ("Muu muutostyö", "Uudelleen rakentamiseen verrattava muutostyö") viimeisen 24 kk ajalta. Yhdistyy rakennukseen pysyvällä rakennustunnuksella (lupavaiheen `rakennusavain` on eri). |
| `addresses` | Ryhti `open_address` | Osoitteet rakennuksille, joilla niitä ei vielä ole (100 rakennusta per kutsu, `REGISTRY_ADDRESS_BATCH_LIMIT` per ajo). |
| `prh` | PRH YTJ v3 `companies?companyForm=AOY&location=<kunta>` | Rekisteröidyt asunto-osakeyhtiöt, enintään `REGISTRY_PRH_LOCATIONS_PER_RUN` kuntaa per ajo, kukin enintään viikoittain. |
| `link` | – | Rakennus → taloyhtiö, ensimmäinen osuva sääntö voittaa: 1) `name`: yhtiön nimessä oleva katuosoite ("As Oy Härmälänkatu 13", myös "Koulukatu 5-7") nimen kunnassa ("Kangasalan …"), muuten yhtiön kunnassa tai koko maassa, jos osoite on vain yhdessä kunnassa; 2) `listing`: katalogin kohde samassa osoitteessa nimeää yhtiön (Y-tunnus tai nimi); 3) `prh_address`: yhtiön rekisteröity katuosoite, jos kukaan muu yhtiö ei ole samassa osoitteessa (yhteinen osoite = isännöintitoimisto) eikä nimi sijoita yhtiötä muualle; 4) `name_street`: nimi on katu ("As Oy Valkoseläntie") ja kadun talot ovat yhdellä kiinteistöllä; 5) `property`: yhdistetyn talon kiinteistön muut talot, jos kiinteistöllä on vain yksi yhtiö. Osoitteissa on sekä suomen- että ruotsinkielinen kadunnimi. |
| `signals` | – | `permit` (avoin muutostyölupa, tyyppi "Muu remontti", varmuus 70), `heating` (öljylämmitys → lämmitysjärjestelmän remontti, 50), `age` (tyypillinen korjausikä `housing._AGE_HINTS`, 30/25; betonielementtijulkisivu 1960–85 45 ja 25 vuoden ikkuna). |

### Ennustekohteet (`app/registry/publish.py`, vaihe `publish`)

Signaalit voi julkaista katalogiin kohteiksi, jotka on merkitty ennusteiksi (`Listing.is_estimate`, `source="ryhti"`,
yksi kohde per rakennus, nimenä yhdistetty taloyhtiö). Kaksi lukkoa:

1. Julkaisu tapahtuu vain, kun `REGISTRY_TARGETS_PUBLISH=true`.
2. Ennustekohde täsmätään vain organisaatioille, joilla on toiminto "Ennustekohteet" (`registry_targets`,
   `/admin/customers` → Toiminnot käytössä; `listings/services.py::estimates_allowed`). Oletuksena se on pois kaikilta.

Ennustekohteelle ei sovelleta profiilin `min_confidence`-rajaa (se koskee AI:n varmuutta ilmoitustekstistä) eikä
30 päivän historiaikkunaa. Taloyhtiöön yhdistämätön rakennus julkaistaan vain muutostyöluvan perusteella, ellei
`REGISTRY_PUBLISH_UNLINKED=true`. Uudelleenjulkaisu päivittää vain muuttuneet (`content_hash`) ja poistaa käytöstä
kohteet, joiden signaalit katosivat; odottavat osumat poistuvat samalla.

Merkintä näkyy asiakkaalle: Kohteet-rivillä sana "ennuste" (selitys hiiren alla) ja "N rakennusta samasta taloyhtiöstä",
aikajanalla (PTS) katkoviivainen merkki (`pts__m--estimate`; varma tieto voittaa saman vuoden ennusteen), Tiedot-osiossa
"· ennuste", taloyhtiökortilla ja Isännöitsijät-sivulla merkintä, aikajanalla "Ennuste: <tyyppi>" ilman lainausmerkkejä
ja liidin muistiinpanoissa "Ennuste (<tyyppi>): …". Jokaisen perusteen lopussa lukee "Arvio julkisista rekistereistä
(Syke Ryhti, PRH), ei varmistettu tieto."

Ajo: `flask registry-sync [--step ...]`, tai yöllä klo 1.40 ajastintyö `registry_sync`, kun `REGISTRY_SYNC_ENABLED=true`.
Rajaus `REGISTRY_MUNICIPALITIES` (kuntien nimet pilkuilla, tyhjä = koko Suomi). Koko Suomi on noin 160 000 rakennusta ja
100 000 yhtiötä (arviolta muutamia kymmeniä Mt): tarkista tietokannan levytila ennen kuin rajaus poistetaan.

Rajoitukset (todettu oikealla datalla 17.11.2026, Nokia ja Pirkkala):
- Ryhdin avoimessa datassa **ei ole korjauspäiviä**, joten ikäennuste ei tiedä, onko remontti jo tehty.
- Muutostyölupa ei kerro, mitä muutetaan.
- Noin 19 % rakennuksista yhdistyy taloyhtiöön (Tampere, Nokia ja Pirkkala: 1 722 / 9 021). Suurin este: 60 % yhtiöistä on
  rekisteröity isännöintitoimiston yhteiseen osoitteeseen, eikä niiden nimessä ole katuosoitetta. Yhdistämättömällä
  rakennuksella on silti osoite, josta yhtiön voi rikastaa myöhemmin (esim. Asiakastieto/Finder osoitteella).
- PRH:n `location` osuu yhtiön postiosoitteeseen, joten yhtiö löytyy sen kunnan haulla, jossa isännöitsijä on. Koko Suomen
  ajo kattaa kaikki.

Testit: `tests/test_registry.py` (mockattu rajapinta: synkka, delta, virheajo, yhdistämissäännöt, signaalit, ei
asiakkaille, superadmin-sivu, ajastintyö) ja `tests/test_registry_estimates.py` (julkaisun lukot, täsmäys vain toiminnon
saaneille, uudelleenjulkaisu, ennuste-merkinnät Kohteissa, aikajanalla ja liidillä).

## Testit

- `tests/test_targets.py`: Kohteet-sivu: osuma odottaa kohteena, siirto liidiksi, piilotus ja palautus, organisaatioiden
  eristys, kojelaudan ja asiakaslistan luvut.
- `tests/test_listings_catalogue.py`: keruu, poistot, jonot, täsmäytys, päiväraja, historiaikkuna, yhteystiedot ja API
  (automaattinen luonti päällä `auto_create_leads`-fixturella).
- `tests/test_catalogue_filters_and_onboarding.py`: lisäsuodattimet, esikatselu, liidi per taloyhtiö, säilytys,
  hälytys, salasanan vaihtopakko ja valinnaiset toiminnot.
- `tests/test_callable_targets.py`, `tests/test_facade_type_correction.py`: soitettavat ensin ja julkisivutyypin korjaus.
- `tests/test_listing_import.py`: CSV- ja API-tuonti, liidit tuoduista kohteista, virherivit.
- `tests/test_n8n_catalogue_e2e.py`: ajaa kolme generoitua n8n-workflowta node kerrallaan
  (`tests/n8n_sim/executor.js`, mini-n8n) oikeaa paikallista CRM-palvelinta vasten. Oikotie, Finder,
  Asiakastieto ja AI-vastaukset on mockattu (`tests/n8n_sim/mocks.js`). Testi ohitetaan, jos Node.js puuttuu.
  Simulaattori ei ole n8n: se löytää kytkentä- ja datavirheet, mutta oikea n8n-ajo pitää silti testata.

## Tunnetut riskit

- **Oikotie-skreippaus on hauras.** Jos markup tai API muuttuu, Crawler kirjaa virheen `listing_crawl_state.last_error`:iin.
- **Alkutäyttö**: koko Suomi on kymmeniä tuhansia kohteita. Keruu kestää noin 1–2 vrk (30 sivua × 2 maakuntaa per tunti),
  ja analyysi noin 300–400 kohdetta tunnissa, eli noin viikon. AI-kulu on suurin alkutäytössä, sen jälkeen pieni.
- **Alkutäyttö**: osumia voi tulla paljon, mutta ne kertyvät Kohteet-sivulle eivätkä tulvi pipelineen. `daily_lead_limit`
  vaikuttaa vain, jos `LISTING_AUTO_CREATE_LEADS` on päällä.
- **GDPR**: isännöitsijätiedot ovat B2B-tietoja, ja perusteena on oikeutettu etu. Poistuneet kohteet poistetaan
  `LISTING_RETENTION_DAYS` päivän jälkeen.
- **Valinnaisten toimintojen rajaus** estää sivut ja piilottaa valikkolinkit; taustalla automaatiot eivät laukea eikä
  sekvenssi lähetä viestejä, kun toiminto on pois (ilmoittautumiset odottavat ja jatkuvat, jos toiminto palautetaan).
- **Taloyhtiön tunnistus nimellä**: kirjoitusasun normalisointi kattaa yleiset muodot, mutta eri nimellä tai väärällä
  kaupungilla kirjattu sama taloyhtiö jää kahdeksi kohteeksi.
