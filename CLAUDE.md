# FlowLeads CRM – notes for Claude

Multi-tenant Flask CRM (Python 3.11, SQLAlchemy, Alembic, APScheduler, Gunicorn on Render,
Postgres). UI and docs are in Finnish; the user writes in Finnish.

## Lead acquisition = shared Oikotie listing catalogue (read this first)

Full design: `docs/ARKKITEHTUURI_KOHDEKATALOGI.md`. In short:

- n8n crawls **all** Oikotie listings into one shared catalogue (`app/listings/`), analyses each
  listing **once** with AI into renovation types, and enriches contacts only for listings some
  profile matched.
- A `SearchProfile` (`app/search/models.py`) is just a **filter** (regions + renovation type(s) +
  `min_confidence`, optional cities / timing / build year / building type). Unknown listing values
  never exclude a listing.
- Matches (`ListingMatch`, status `pending`) do **not** become leads on their own. They wait on the
  customer's **Kohteet** page (`/targets`: `app/listings/target_routes.py`, `target_services.py`), where a
  user moves them to leads (`transfer_targets`) or hides them (`dismissed`). The available count is shown
  on the dashboard, in the sidebar and on `/admin/customers`. The scheduler job `listing_matching` (every
  10 min) only rematches profiles and joins same-taloyhtiö matches to existing leads. The old automatic
  conversion (`materialize_pending_matches`, `daily_lead_limit`) runs only with
  `LISTING_AUTO_CREATE_LEADS=true` (off by default; the older catalogue tests turn it on with the
  `auto_create_leads` fixture).
- A catalogue lead is **one housing company's renovation**, not a property manager: `Lead.company` is the
  taloyhtiö, the manager goes to `Lead.title`; leads are never merged by email (`match_by_email=False`); another apartment of the same taloyhtiö joins the existing
  lead (`ListingMatch.status == "merged"`).
- Onboarding (`app/admin/onboarding_services.py`, `invite_services.py`) creates an **active** profile and
  the ready-made email sequence (`app/sequences/defaults.py::ensure_default_sequences`) per customer: no API key,
  no SearchJob. It asks only the renovation types (urakat); regions
  default to "Koko Suomi" and the customer narrows the list with the Kohteet filters. Turning a profile on must go through
  `activate_profile()` so it is rematched. Billing is manual for now.
- **Oikotie blocks n8n Cloud since 11/2026** (DataDome 403 + captcha, the old Lead Worker too). The Crawler stops
  at the first block; never add bot-protection workarounds. Listings can come from any other source through
  `app/listings/import_services.py`: CSV upload on `/admin/catalogue` or `POST /api/v1/n8n/listings/import`.
  Rows with a renovation type are matched at once (targets on Kohteet); text-only rows go to the Analyzer (`fetch_detail: false`).
- **Kohteet = what fits the profile** (18.11.2026; no fixed count): a housing company is visible when its wanted renovation
  is **decided or planned** and starts within the profile's window (`SearchProfile.timing_within_years`, default
  `app/search/constants.py::DEFAULT_TIMING_YEARS` 2 = this year and the next two, set by onboarding/invites for new
  profiles only; migration `a0b1c2d3e4f5` is a no-op: existing customer profiles are never changed; empty = any year; unknown years never exclude; `services.roll_timing_windows()` rematches when the year
  turns). Only a need goes to the closed **Ennakoi** section under the list (`?tab=need` shows all). Each row says why in
  one sentence (`target_services.why_line`: furthest stage first, start year, estimate, contact), the start of the
  source quote (`_evidence_line`, never for register estimates), the manager's phone as a `tel:` link and the
  apartment count when `HousingCompany.apartments` is known. The less used filters
  (start year, building type, order, plain-language search, saved searches) sit under "Lisää hakuehtoja".
  Each renovation has a **stage** (`app/listings/stages.py`, `ListingRenovation.stage`: decided / planned / need; the
  Analyzer's `vaihe`, else rules on the evidence). Each match is scored (`housing.score_target`: stage 20, confidence 30,
  timing 20, contact 15, fresh 10, signals 5) and classified (`ListingMatch.tier`: A / B / C for decided or planned, **T**
  for only a need; `housing.classify`) for the order. `target_services.release_targets` still runs (`released_at`; NULL =
  waiting), with the defaults `TARGETS_VISIBLE_LIMIT` 0 (no cap), `TARGETS_MIN_TIER` C and `TARGETS_NEED_LIMIT` 0; a
  superadmin may still set a cap / lowest class per customer on `/admin/customers` (then swaps after
  `TARGETS_SWAP_AFTER_DAYS`). `TestingConfig` turns Ennakoi off (-1) for the older catalogue tests;
  `tests/test_profile_fit_targets.py`, `tests/test_target_release.py` (the optional cap) and `tests/test_renovation_stages.py`
  test the rest. Full table: architecture doc "Kuratoidut kohteet".
- **Target access switch** (`Organization.targets_enabled`, superadmin toggles it on `/admin/customers`;
  `app/billing/services.py::targets_locked`, also true when the contract has ended): a locked customer still
  sees the target count (Kohteet header, sidebar, dashboard) but `/targets` renders `targets/locked.html` (a sales page:
  counts by renovation type / region from `locked_target_summary()`, empty skeleton rows, the plan card and "Ota kohteet
  käyttöön" = `POST /targets/request-access`, which emails the superadmins; it never opens the targets), the
  map and every target action redirect there, Isännöitsijät / taloyhtiökortti show only what is already a lead,
  and digests, saved-search alerts and same-taloyhtiö merges skip the organization; the Hakuprofiilit "Viimeisimmät
  osumat" list names only leads. Leads stay. Matching goes on, so the count stays current. Superadmins are never
  locked, but Kohteet tells them the customer is and `?customer_view=1` shows the customer's locked page. Tests: `tests/test_target_access.py`.
- **Optional modules are off by default** (`Organization.enabled_features`, keys in `app/admin/constants.py`:
  sequences, automations, ai_enrichment; `app/core/features.py`, template global `has_feature()`): a new customer
  gets none, and a superadmin ticks them per customer on `/admin/customers` ("Toiminnot käytössä") once a module
  is ready. Off = no nav item, no lead-page tab/AI cards, no AI report. `create_organization()` itself still
  enables all (tests rely on it); onboarding and invites clear them. Tests: `tests/test_optional_modules_off.py`.
- Kohteet has a filter bar (renovation, region, city, building type, contact info, sort; the region list always has all
  18 maakuntaa and a chosen region lists all its kunnat from `app/search/municipalities.py` plus the place names its
  targets carry, tests `tests/test_target_region_filter.py`; the default sort
  "Sopivimmat ensin" and the score chip come from `app/listings/fit_services.py`, which learns from the
  organization's transferred and hidden targets, tests `tests/test_target_fit.py`) and a daily
  digest of new targets (scheduler job `target_digest`, `send_target_digests()`, per-organization switch
  `OrganizationSettings.targets_digest_enabled`; the email lists the best new targets by name and reason,
  `new_target_rows()`, never contact details). After hiding, the page asks once why (`DISMISS_REASONS`,
  `ListingMatch.dismiss_reason`, `/targets/dismiss-reason`; optional, cleared on restore, not yet used by the
  fit model). Tests: `tests/test_target_row_and_reasons.py`. Transfers can set the lead owner and start an email sequence
  for the new leads in the same action (`sequences_for_transfer()`, `enroll_transferred_leads()`; leads without
  an email are skipped and reported).
  The same transfer can put the new leads on the **Soittolista** (`/tasks/calls`, `app/tasks/call_list.py`):
  open tasks of type `call`, the lead's automatic "Ota yhteyttä" task becomes the call; one-click outcomes
  (`record_call_outcome`) log a `call` activity and move the task on. Tests: `tests/test_call_list.py`.
  No call script on the list: the customers are sales professionals (user decision 12/2026).
- Read models over what an organization already sees (`app/listings/insight_services.py`,
  `insight_routes.py`): **Isännöitsijät** (`/managers`) and the **taloyhtiökortti**
  (`/housing-companies/<listing_id>`, opened from a target name, a manager page or a lead; no nav item).
  **Saved searches** on Kohteet (`SavedTargetSearch`, per user) are notified by `notify_saved_searches()` in the
  `listing_matching` job. Tests: `tests/test_insights.py`.
- **One housing company = one target** (`app/listings/housing.py`): `Listing.company_key` (normalised name + city;
  Y-tunnus only for nameless rows) groups listings on Kohteet, on the taloyhtiökortti (signal timeline) and in
  transfers/hiding. Each target has a score 0-100 (`housing.score_target`, stored in `ListingMatch.score`); the Kohteet "Sopivuus"
  (`fit_services.company_fit`) is that score × 0.9 plus the learned ±25, default sort "Sopivimmat ensin".
  Board chair / maintenance company / property-manager offices: `app/listings/contacts.py`. Map: `/targets/map`
  (`app/listings/geo.py`, vendored Leaflet). Plain-language search: `app/listings/nl_search.py`.
- Other customer modules: CRM export to HubSpot/Pipedrive (`app/integrations/`), monthly report
  (`app/analytics/monthly.py`), plans/monthly contract (no free trial, removed 16.11.2026) and public `/hinnasto` (`app/billing/`, one plan 149 €/kk in
  `plans.py`; an ended contract locks the targets like the access switch). Superadmin `/admin/system` and
  `flask system-check` show email/backup/key status. Backups fall back to a Python dump (`app/backups/logical.py`)
  when pg_dump is older than the server. Typed task times are Finnish time, stored UTC (`tasks/services.local_to_utc`).
- **Asiakasseuranta** (superadmin `/admin/activity`, `app/admin/activity_services.py`): what each customer does, to spot one
  that collects contacts to resell them. Daily counters `UsageDaily` via `app/core/usage.py::track(metric)` (page views of
  Kohteet / taloyhtiökortti / Isännöitsijä / kartta / liidi, transfers, rows exported as CSV, to a CRM or read by API;
  superadmins are never counted), logins with IP from the audit log, and catalogue leads with no work after 7 days. Signals
  (thresholds at the top of the module): export, unworked, views_day / views_ratio, ips, bulk; 1 = Seuraa, 2+ = Tarkista.
  Lead CSV exports are audited (`leads_exported`, `crm_file_exported`). Tests: `tests/test_customer_activity.py`.
- **Asiakastiedotteet** (superadmin `/admin/announcements`, `app/admin/announcement_services.py`): one e-mail through Mailgun
  to the customers' admins or all users, all or chosen customers; `{yritys}` = customer name, test to self first, replies go
  to the sender, history in `CustomerAnnouncement`. Needs `EMAIL_SENDING_ENABLED` and `MAILGUN_FROM_EMAIL`.
  Tests: `tests/test_announcements.py`.
- **Lead export limits** (`app/core/export_limits.py`): CSV / CRM file / CRM push only for admins, at most
  `EXPORT_DAILY_ROWS` (200) rows a day per customer (`Organization.export_daily_limit` on `/admin/customers`, 0 = none);
  refusals are audited (`export_blocked`). Daily `activity_alerts` job mails superadmins about customers turning
  "Tarkista". Tests: `tests/test_export_limits.py`, `tests/test_customer_activity.py`.
- **Off switches** (env, no deploy): `PROFILE_TIMING_WINDOW_ENABLED`, `USAGE_TRACKING_ENABLED`, `ACTIVITY_ALERTS_ENABLED`,
  `EXPORT_LIMITS_ENABLED`, `ANNOUNCEMENTS_ENABLED`. After a deploy: `flask smoke-check` (read-only, `app/admin/smoke.py`)
  and `python scripts/smoke_http.py <url>`. Browser tests: `tests/test_e2e_browser.py` (Playwright, CI installs it;
  locally `pip install playwright==1.63.0`, here `PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers`).
- **Data quality** (superadmin `/admin/data-quality`, `app/listings/quality.py`): coverage of contacts (on customers'
  targets), names, Y-tunnus, build year, publish date, renovation years / stages / "Muu remontti". `catalogue_health` also
  flags an Enricher that has not claimed contacts for matched listings (mail via the catalogue alert). Rules from the
  production data: a renovation dated in an earlier year without "going on" words is "mahdollisesti jo tehty" (timing 4 points,
  reason says so), more than `PAST_YEARS_KEPT` (1) year back it is no target (`stages.possibly_done` / `too_old`); the
  analyser's own notes ("Tarkista onko jo tehty") are stripped from evidence (`stages.clean_evidence`, model validator,
  `clean_old_evidence()`); `backfill_stages()` stores stages of older rows; phones / e-mails are normalised on save
  (`app/listings/normalize.py`, `normalize_old_contacts()`), offices group by `manager_key` (company form ignored).
  Tests: `tests/test_data_quality_rules.py`.
- Settings menu: `app/templates/_macros.html::settings_nav`. Sender + email templates are one page (`/settings/email`,
  myyjät keep the read-only `/settings/email-templates`), both daily digests are on `/settings/leads` ("Liidit ja
  koosteet"), Kalenteri shows only when Google/Outlook keys exist, the superadmin overview is `/admin/reports`
  (`/admin/dashboard` and `/admin/api-keys` redirect). Tests: `tests/test_settings_pages.py`.
- **One taloyhtiö across sources** (phase 1 of identify → forecast → categorise): `HousingCompany` /
  `HousingCompanyAddress` (`app/listings/models.py`), `app/listings/housing_registry.py::resolve(Candidate)` (Y-tunnus →
  name + municipality → street address, merges when a row proves two are one), keys in `app/listings/identity.py`.
  Listings, PRH companies and Ryhti buildings link via `housing_id`; a new source only needs an adapter that yields
  `Candidate`s. Phase 2: `app/listings/forecast.py` combines every source's observations into `HousingRenovation`
  (one row per type: stage, year, confidence; a done renovation cancels estimates, a permit decides a planned one,
  listing + register agreement adds 10). Phase 3: a resolved listing's `company_key` is `h:<housing id>`, so every
  "one taloyhtiö = one target" path groups across sources, and scoring, classes, the target row and matching read the
  company outlook (`housing.company_outlook` / `company_renovations`) when it exists. Superadmin `/admin/housing`.
  Tests: `tests/test_housing_registry.py`, `tests/test_forecast.py`, `tests/test_housing_targets.py`.
- **Public registers, internal only** (`app/registry/`, superadmin `/admin/registry`): Ryhti buildings/permits/addresses and
  PRH asunto-osakeyhtiöt are synced (`flask registry-sync`, job `registry_sync` only with `REGISTRY_SYNC_ENABLED`), linked
  building → taloyhtiö and turned into `RegistrySignal`s (permit / oil heating / age). `app/registry/publish.py` turns them
  into catalogue targets marked **"ennuste"** (`Listing.is_estimate`) only with `REGISTRY_TARGETS_PUBLISH`, and they are matched
  only for organizations with the `registry_targets` module (off for everyone). Every place that shows a renovation must
  keep the estimate visible. `REGISTRY_PUBLISH_KINDS` (prod `permit,heating`, no age estimates) and
  `REGISTRY_PUBLISH_UNLINKED_PERMITS` (prod `false`) narrow what is published. Details in the architecture doc ("Julkiset rekisterit"). Tests: `tests/test_registry.py`,
  `tests/test_registry_estimates.py`.
- `scripts/ryhti_permits_to_csv.py` (stdlib only, network) builds such a CSV from open data: recent building
  permits from SYKE Ryhti + PRH housing-company lookup by street address.
- **Permit bulletins** (`app/listings/permit_feed.py`): Lupapiste's public RSS of building-permit decisions
  (~130 municipalities) -> Ryhti building check (only kerros-/rivitalot) -> decision PDF "Toimenpide" /
  "Lisäselvitykset" -> keyword types -> taloyhtiö name (PRH by name, else the local `app/registry`: linked Ryhti
  building or the one company registered at the address; each daily run also names earlier unnamed targets) -> `import_listings(source="lupapiste")`. No personal data is
  kept from the PDF. The maakunta comes from the static kuntanumero table
  `app/search/municipalities.py::MUNICIPALITY_CODES` (no network; update it when municipalities merge).
  Scheduler job `permit_feed_import` only with `PERMIT_FEED_ENABLED=true`
  (`PERMIT_FEED_ORGANIZATIONS`, default all); by hand `flask import-permits [--kunta 091] [--dry-run]`.
  Tests: `tests/test_permit_feed.py` (network faked).
- **Naming address-only targets** (`app/listings/naming.py`): scheduler job `listing_naming` (daily 05:45 UTC and 5 min
  after a restart; `LISTING_NAMING_ENABLED`, default on) gives active nameless listings (any source except `ryhti`)
  the shared taloyhtiö's name, else the one register company (`app/registry`) at that address in that municipality.
  Office addresses (several companies) and names placing the company elsewhere are skipped; only `taloyhtio` and
  `ytunnus` are set. By hand: `flask name-listings [--source import] [--dry-run]`.
- n8n ↔ CRM API: `/api/v1/n8n/listings/*` (`app/listings/routes.py`), auth header `X-N8N-Secret`.
- n8n workflows: `n8n/workflows/flowleads-{crawler,analyzer,enricher}.json`. They are **generated**:
  edit `n8n/tools/build_catalogue_workflows.py` and run
  `python n8n/tools/build_catalogue_workflows.py`. Don't hand-edit the JSON. Oikotie/Finder/Asiakastieto
  nodes come from the production export `n8n/source/lead-worker-export.json` via
  `n8n/tools/build_workflows.py::build_worker()` (with its bug fixes).
- Renovation types: `app/search/constants.py::REMONTTITYYPIT` is the single source of truth (the
  Analyzer receives them from `/analysis/claim`). A type name must not contain `,` `;` or `|` (the import splits
  type cells on them). "Ilmanvaihdon puhdistus ja säätö" (cleaning, measuring, adjusting and renewing the units), "Yläpohjan lisäeristys", "Yleisten tilojen remontti" (common areas, 3.12.2026; "Huoneistoremontit" too) and the
  LVI types (Vesikalusteiden uusiminen / korjaaminen, Lämmitystaparemontti, Lämmityslaiteasennus, Lämpöjohtoverkoston
  vianetsintä / tasapainotus; "Lämmitysjärjestelmän remontti" was renamed Lämmitystaparemontti, old name still accepted
  via `RENAMED_REMONTTITYYPIT`) are also read from the
  listing's own text (`app/listings/text_types.py`: on `save_analysis` and, for older listings,
  `backfill_text_types()` in the `listing_matching` job; tests `tests/test_text_types.py`, `tests/test_common_area_types.py`). A new type needs a
  mark in `app/listings/pts.py` and words in `nl_search.py`. Regions: `FINNISH_REGIONS` (18 maakuntaa) and
  `app/listings/services.py::REGION_SLUGS`.

**Legacy, do not extend:** the per-profile SearchJob pipeline (`app/search/services.py`,
`/api/v1/n8n/jobs`, job tokens, heartbeats). Its scheduler jobs are off (`SEARCH_JOBS_ENABLED=false`)
and there is no n8n workflow for it any more. Profile fields `schedule_description` and
`crm_api_key` are unused.

## Production rollout handoff

When the user says **"Jatka FlowLeadsin tuotantoon vientiä"**, read `docs/TUOTANTOON_VIENTI_TILANNE.md`
(state of the Render deployment, what is done, what is next) and continue from its "Seuraavaksi" list.
Keep that file up to date as items are finished.

## Working on this repo

- Tests: `.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider` (≈6 min, all must pass).
  Catalogue tests: `tests/test_listings_catalogue.py`, `tests/test_catalogue_filters_and_onboarding.py`, `tests/test_targets.py` (Kohteet). n8n workflow e2e (needs Node.js):
  `tests/test_n8n_catalogue_e2e.py`, which runs the generated workflows with the mini n8n emulator in
  `tests/n8n_sim/` against a live local CRM. Re-run it after regenerating workflows.
- Front-end libraries (Chart.js, Sortable, Quill, IBM Plex Sans/Mono) are vendored in `app/static/vendor/`; do not add
  CDN links.
- UI system "v4" (`app/static/css/v4.css`, loaded last): flat surfaces with hairlines, IBM Plex Sans,
  figures in Plex Mono, text-only sidebar, the PTS strip (`app/listings/pts.py`,
  `components/pts.html`) for renovation years. **Never add or change colour values**: use the tokens of
  `design-system.css` only. Check new UI with `impeccable detect <url>` (no side-tab borders, nested
  cards, icon tiles above headings, text under 12px, lines over ~80 characters). CI (`.github/workflows/tests.yml`) runs migrations and the suite on every PR and on main.
- UI messages are Finnish: services raise English messages (shared with the JSON API) and
  `app/core/messages_fi.py` translates them when flashed. Timestamps are shown with the `helsinki` filter.
- Migrations: Alembic in `migrations/versions/`. Check with
  `DATABASE_URL=sqlite:///<tmp>.db flask --app run.py db upgrade` (and `downgrade`). Use
  `batch_alter_table` for drops (SQLite).
- Oikotie returns 403 to non-n8n machines, so scraping can't be verified locally. Use the mocks.
- The n8n Cloud instance has many unrelated workflows. **Never modify existing n8n workflows**;
  the user imports the generated JSON files themselves.
- Another Claude session may be editing UI files in this folder at the same time. Stage only your own
  changes (check `git diff` before committing).
