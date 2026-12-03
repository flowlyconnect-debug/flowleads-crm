# Uutta tuotannossa 3.12.2026

Tuotantoon vietiin 3.12.2026 viisi muutospakettia (PR:t #44–#48). Tässä raportissa kerrotaan, mitä uutta
tuli ja miten se testattiin. Asiakkaiden hakuprofiilit, liidit, tallennetut haut, käyttäjät ja asetukset
ovat täsmälleen samat kuin ennen vientiä: tarkistussummat on vertailtu jokaisen julkaisun jälkeen.

## Lyhyesti

- **Kohteet-sivu kertoo nyt, miksi kohde näkyy:** jokaisella taloyhtiöllä on remontin vaihe (päätetty,
  suunniteltu tai tarve), aloitusvuosi, pisteet 0–100 ja yhden lauseen perustelu. Pelkät tarpeet ovat
  erillisessä Ennakoi-osiossa.
- **Yksi taloyhtiö = yksi kohde kaikista lähteistä:** saman yhtiön ilmoitukset yhdistyvät, ja
  taloyhtiökortti näyttää pisteiden erittelyn ja signaalien aikajanan.
- **Superadminille uusia työkaluja:** Asiakasseuranta, Asiakastiedotteet, Datan laatu, Taloyhtiöt,
  Julkiset rekisterit, liidien viennin rajat ja savutesti.
- **Nopeampi ja vakaampi:** ajastimen kohdeajo vie noin 15 s aiemman 30 s:n sijaan, kojelauta on kevyempi ja
  palvelin palvelee useampaa pyyntöä yhtä aikaa.
- **Tietoturva:** webhookit eivät enää pääse sisäverkkoon, ja tiliviestien linkit eivät rikkoudu.

## Asiakkaalle näkyvät muutokset

### Kohteet-sivu (`/targets`)
- **Remontin vaihe:** päätetty / suunniteltu / tarve. Vaiheen palauttaa Analyzer, tai se luetaan
  perusteesta. Tuotannossa on nyt 272 päätettyä, 6 224 suunniteltua ja 112 tarvetta.
- **Perustelurivi jokaisella kohteella**, esimerkiksi "Putkiremontti päätetty, alkaa 2027 · isännöitsijän
  puhelin ja sähköposti tiedossa". Jos remontti on merkitty menneelle vuodelle, rivillä lukee
  "mahdollisesti jo tehty".
- **Pisteet 0–100**, joiden osat ovat vaihe 20, varmuus 30, ajoitus 20, yhteystiedot 15, tuoreus 10 ja
  signaalit 5. Lisäksi kohteella on luokka A / B / C, tai T, jos kyse on vain tarpeesta. Oletusjärjestys
  "Sopivimmat ensin" käyttää näitä pisteitä.
- **Ennakoi-osio** listan alla on oletuksena suljettu. Siinä ovat taloyhtiöt, joilla urakkaan sopiva
  remontti on vasta tarve.
- **"Lisää hakuehtoja"** kokoaa harvemmin käytetyt suodattimet: aloitusvuosi, talotyyppi, järjestys,
  haku tavallisella kielellä ja tallennetut haut.
- **Ei kiinteää enimmäismäärää:** kaikki profiiliin sopivat kohteet näkyvät. Superadmin voi edelleen
  asettaa asiakaskohtaisen rajan.
- **Nykyiset asiakkaat:** profiileihin ei lisätty aikaikkunaa (päätöksesi). Uudet profiilit saavat
  oletukseksi tämän ja kahden seuraavan vuoden.

### Taloyhtiökortti (`/housing-companies/<id>`)
- **Kohteen pisteet eriteltynä** osa kerrallaan: vaihe, varmuus, ajoitus, yhteystiedot, signaalit ja tuoreus.
- **"Tulevat remontit"** -aikajana sekä rakennusvuoteen perustuva arvio. Arvio on merkitty eikä vaikuta
  pisteisiin.
- **Signaalit aikajanalla:** milloin ilmoitus löytyi, mitkä remontit siinä mainittiin ja milloin kohde
  tuli saataville.

### Muut
- **Soittolista:** korjattu bugi, jossa myyjän siirtämän liidin puhelu meni liidin reitityksen
  käyttäjälle eikä siirtäjälle.
- **Puhelinnumerot ja sähköpostit** tallennetaan yhteen muotoon. Isännöintitoimistot ryhmittyvät
  Isännöitsijät-sivulla yhtiömuodosta riippumatta.
- **Tiliviestit** (kutsu, salasanan palautus, tiimikutsu): linkit muodostetaan `APP_BASE_URL`:sta, ja
  Mailgunin klikkiseuranta on niissä pois, jotta kertakäyttöinen linkki ei rikkoudu.
- **Uusi domain `flowleads.flowly.fi`** on lomakkeiden upotuskoodin, webhookien ja n8n-workflowien
  oletusosoite.
- **Pieniä korjauksia:** kaikki sivut käytiin läpi kolmella roolilla. Esimerkiksi sekvenssin
  tilastosivun "Muokkaa" näkyy vain adminille, ja Mailgunin yhteysvirhe näytetään suomeksi.

## Superadminin uudet työkalut (Asetukset)

| Sivu | Mitä tekee |
|---|---|
| **Asiakasseuranta** `/admin/activity` | Mitä kukin asiakas tekee: sivujen katselut, siirrot, viennit, kirjautumiset IP-osoitteineen ja työstämättömät liidit. Merkinnät "Seuraa" ja "Tarkista" auttavat huomaamaan asiakkaan, joka kerää yhteystietoja jälleenmyyntiin. Päivittäinen sähköposti, kun asiakas muuttuu tilaan "Tarkista". |
| **Asiakastiedotteet** `/admin/announcements` | Sähköposti asiakkaiden admineille tai kaikille käyttäjille. `{yritys}` korvautuu asiakkaan nimellä. Testiviesti ensin itselle, historia tallessa. |
| **Liidien viennin rajat** (asiakaslista) | CSV-, CRM-tiedosto- ja CRM-vienti vain adminille, enintään 200 riviä päivässä asiakasta kohden (säädettävissä, 0 = ei rajaa). Estetyt yritykset kirjataan Audit-lokiin. |
| **Datan laatu** `/admin/data-quality` | Kuinka kattavasti tiedossa ovat yhteystiedot, nimet, Y-tunnukset, rakennusvuodet, julkaisupäivät ja remonttien vaiheet. Hälyttää, jos Enricher ei hae yhteystietoja. |
| **Taloyhtiöt** `/admin/housing` | Yksi taloyhtiö kaikista lähteistä: haku nimellä, osoitteella tai Y-tunnuksella. Tuotannossa 3 706 yhtiötä ja 6 601 remonttiennustetta. |
| **Julkiset rekisterit** `/admin/registry` | Ryhti ja PRH. **Pois päältä**: ei synkronointia eikä ennustekohteita asiakkaille ennen kuin ne erikseen kytketään. |
| **Savutesti** | `flask smoke-check` ja `scripts/smoke_http.py <url>` deployn jälkeen. |

## Taustalla

- **Suorituskyky (#44):** tuotannon pätkiminen johtui ajastimen kohdeajosta, joka vei suuren osan
  tietokannan pienestä CPU-kiintiöstä. Ajo vie nyt noin 15 s aiemman 30 s:n sijaan, ja tietokannan CPU on
  noin 0,01–0,02 kiintiöstä 0,1. Kojelaudalta poistettiin noin 15 laskentaa, joita se ei näyttänyt.
- **Kapasiteetti:** Gunicornissa on 4 säiettä per worker, ja tuotannon kyselyillä on 30 s aikaraja.
- **Taloyhtiöiden tunnistus ja ennuste (#46):** ilmoitukset, tuonnit ja tulevaisuudessa PRH sekä Ryhti
  yhdistetään samaan taloyhtiöön, ja remonttinäkymä lasketaan taloyhtiötä kohden.
- **Tietoturva:** webhookien osoitetarkistus ei enää päästä läpi nimeä, joka osoittaa sisäverkkoon. Myös
  automaatioiden webhook tarkistetaan nyt. Tallennetun haun linkki URL-koodataan.
- **Vanhojen remonttien sääntö (#47):** sääntö, joka poistaisi listalta yli vuoden takana olevat remontit,
  on asetuksen `PAST_RENOVATIONS_EXCLUDED` takana ja pois päältä. Rivi näyttää silti "mahdollisesti jo tehty".
- **Palautus (#48):** ennen #47:ää poistuneet 390 kohdetta palautettiin hiljaisesti 16.47 UTC. Odottavia
  kohteita on asiakkaittain taas täsmälleen yhtä monta kuin ennen vientiä (yhteensä 6 479).

## Miten testattiin

| Testi | Tulos |
|---|---|
| Koko testisarja (1 113 testiä) nykyisellä mainilla | 1 111 läpi, 1 ohitettu, 1 kaatuu (`test_calendar.py::test_meeting_without_calendar_connection_is_local`; kaatui jo ennen vientiä, ei liity näihin muutoksiin) |
| Selaintestit (Chromium, oikea kirjautuminen kaksivaiheisella tunnistuksella) | 4/4 läpi: myyjä siirtää kohteen liidiksi ja soittolistalle, Kohteet mahtuu puhelimen näytölle, admin vie liidit CSV:nä, superadmin näkee asiakasseurannan ja lähettää testitiedotteen |
| n8n-workflowien e2e (Crawler → Analyzer → Enricher emulaattorissa) | 3/3 läpi |
| Uusien sivujen läpikäynti selaimella testiaineistolla, kolmella roolilla | 23 sivua: kaikki avautuvat ilman virheitä ja JavaScript-virheitä. Myyjä saa `/settings/leads`-sivulta 403, mikä on tarkoitus (vain admin). |
| Tuotanto, HTTP (`smoke_http.py`) jokaisen julkaisun jälkeen | 0 virhettä; julkiset sivut 200, suojatut ohjaavat kirjautumiseen |
| Tuotanto, Renderin lokit | Ei virheitä; kohdeajo ja palautus "executed successfully" |
| Tuotanto, tietokanta (vain luku) | Migraatio `b1c2d3e4f5a6`; kaikilla 6 608 remontilla on vaihe, kaikilla odottavilla kohteilla pisteet (keskiarvo 57); 3 709 ilmoitusta liitetty taloyhtiöön; profiilien, liidien, käyttäjien, tallennettujen hakujen ja asetusten tarkistussummat samat kuin ennen vientiä |

Kuvakaappaukset testiaineistolla on otettu Kohteet-sivusta, taloyhtiökortista, lukitusta Kohteet-sivusta ja
Taloyhtiöt-sivusta. Kaikki näyttivät oikeilta.

## Huomiot

1. **Yöllinen varmuuskopio epäonnistuu joka yö** (`BACKUP_S3_BUCKET` puuttuu). Ajastimen loki sanoo silti
   "executed successfully". Kiireellisin korjattava.
2. **Asiakasseuranta alkaa kertyä vasta nyt:** taulu `usage_daily` on tyhjä, koska kukaan asiakas ei ole
   kirjautunut vientien jälkeen (viimeisin kirjautuminen 12.05 UTC). Tarkista sivu muutaman päivän päästä.
3. **Sopivuusluku eroaa listalla ja kortilla:** listan "Sopivuus" on kortin pisteet × 0,9 plus asiakkaan
   omasta toiminnasta opittu ±25 (esim. kortilla 84 → listalla 76). Näin on suunniteltu, mutta asiakas voi
   ihmetellä eroa.
4. **Luokat (A/B/C/T) laskettiin ensimmäisen kerran 17.37 UTC** tunnin välein ajettavassa pisteytyksessä
   (`target_scores`, 22 s, ei virheitä). Tulos: A 208, B 3 743, C 2 421 ja T 107. Yhtään kohdetta ei poistunut
   (odottavia edelleen 6 479). Pelkät tarpeet siirtyivät Ennakoi-osioon, asiakkaittain 6–35 (21: 6, 22: 8,
   23: 35, 24: 35, 25: 9, 26: 8, 27: 6). Profiilien ja liidien tarkistussummat ovat ennallaan.

## Sinun tehtäväsi

1. Lisää S3-varmuuskopioiden asetukset Renderiin.
2. Aseta `APP_BASE_URL=https://flowleads.flowly.fi`, jotta sähköpostien linkit käyttävät uutta domainia.
3. Tuo `n8n/workflows/flowleads-analyzer.json` n8n:ään (uusi kenttä `vaihe`).
4. Sulje vanha PR #42, sillä sen sisältö meni tuotantoon #46:ssa.
