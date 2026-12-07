"""Shared Oikotie listing catalogue.

One row per Oikotie listing, shared by every organization. n8n crawls Oikotie
continuously into this catalogue (Crawler), analyses each listing once with AI
into renovation types (Analyzer) and looks up isännöitsijä contacts only for
listings some active profile actually wants (Contact Enricher). Search
profiles are filters over the catalogue: a match is recorded in
`listing_matches` and turned into a lead in that organization's CRM.
See docs/ARKKITEHTUURI_KOHDEKATALOGI.md.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    JSON,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.extensions import db

ANALYSIS_STATUSES = ("pending", "processing", "done", "failed")
# none = contacts not needed (yet) / already known from the listing itself.
CONTACT_STATUSES = ("none", "pending", "processing", "done", "not_found")
# pending = available on the customer's Kohteet page; dismissed = hidden there
# by the customer; lead_created / merged = moved to a lead.
MATCH_STATUSES = ("pending", "dismissed", "lead_created", "merged")
CRAWL_MODES = ("incremental", "full")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Listing(db.Model):
    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("source", "external_id", name="uq_listing_source_external_id"),
        Index("ix_listings_analysis_queue", "analysis_status", "is_active"),
        Index("ix_listings_contact_queue", "contact_status", "is_active"),
        Index("ix_listings_maakunta_active", "maakunta", "is_active"),
        Index("ix_listings_company_key", "company_key"),
        Index("ix_listings_company_name_key", "company_name_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(30), default="oikotie", nullable=False)
    external_id: Mapped[str] = mapped_column(String(50), nullable=False)
    url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    maakunta: Mapped[str] = mapped_column(String(50), nullable=False)
    kaupunki: Mapped[str | None] = mapped_column(String(100), nullable=True)
    osoite: Mapped[str | None] = mapped_column(String(255), nullable=True)
    hinta: Mapped[str | None] = mapped_column(String(50), nullable=True)
    alue: Mapped[str | None] = mapped_column(String(50), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # From the Oikotie card when present, otherwise from the AI analysis.
    build_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    building_type: Mapped[str | None] = mapped_column(String(30), nullable=True)

    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # AI analysis (one call per listing, all renovation types at once)
    analysis_status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    analysis_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    analysis_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    analysis_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Extracted from the listing page by the analyzer, then completed by the
    # contact enricher (Finder / Asiakastieto) when a profile needs it.
    taloyhtio: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tulevat_remontit: Mapped[str | None] = mapped_column(Text, nullable=True)
    isannoitsija: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # contact person at the property management office (isännöitsijä by name)
    isannoitsija_henkilo: Mapped[str | None] = mapped_column(String(255), nullable=True)
    isannoitsija_puh: Mapped[str | None] = mapped_column(String(50), nullable=True)
    isannoitsija_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    isannoitsija_website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    contact_source: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # the housing company's business ID (Y-tunnus), when the source gives it
    ytunnus: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # other people to reach at the housing company: the chair of the board
    # (hallituksen puheenjohtaja; a natural person, processed on legitimate
    # interest like the manager) and the maintenance company (huoltoyhtiö)
    hallitus_pj: Mapped[str | None] = mapped_column(String(255), nullable=True)
    hallitus_pj_puh: Mapped[str | None] = mapped_column(String(50), nullable=True)
    hallitus_pj_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    huoltoyhtio: Mapped[str | None] = mapped_column(String(255), nullable=True)
    huoltoyhtio_puh: Mapped[str | None] = mapped_column(String(50), nullable=True)
    huoltoyhtio_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # map position (app/listings/geo.py). geo_precision: "source" (given by the
    # import) or "address" (geocoded); NULL = not known, the map then uses the
    # town's centre. geocoded_at = last geocoding attempt, also a failed one.
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    geo_precision: Mapped[str | None] = mapped_column(String(10), nullable=True)
    geocoded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # One housing company across listings and sources (app/listings/housing.py):
    # "y:<Y-tunnus>" or "n:<name>|<city>"; NULL = the listing stands alone.
    company_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    company_name_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # An estimate, not a fact: a target published from the public registers
    # (app/registry/publish.py, source "ryhti"). Shown as "Ennuste" everywhere
    # and matched only for organizations with the "registry_targets" module.
    is_estimate: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    # the taloyhtiö this listing is about (app/listings/housing_registry.py);
    # NULL = not resolved yet, reset when the name, Y-tunnus or city changes
    housing_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("housing_companies.id", ondelete="SET NULL"), nullable=True, index=True
    )

    contact_status: Mapped[str] = mapped_column(String(20), default="none", nullable=False)
    contact_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    contact_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

    renovations: Mapped[list["ListingRenovation"]] = relationship(
        "ListingRenovation",
        back_populates="listing",
        cascade="all, delete-orphan",
    )
    # the taloyhtiö across sources and its combined outlook (housing_registry, forecast)
    housing: Mapped["HousingCompany | None"] = relationship("HousingCompany", foreign_keys=[housing_id])
    # phone numbers and e-mails put in one form (app/listings/normalize.py); NULL = rows from before
    contacts_normalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @validates("isannoitsija_puh", "hallitus_pj_puh", "huoltoyhtio_puh")
    def _normalize_phone(self, _key, value):
        from app.listings.normalize import normalize_phone

        return normalize_phone(value)

    @validates("isannoitsija_email", "hallitus_pj_email", "huoltoyhtio_email")
    def _normalize_email(self, _key, value):
        from app.listings.normalize import normalize_email

        return normalize_email(value)

    @property
    def source_ref(self) -> str:
        return f"{self.source}-{self.external_id}"

    @property
    def has_contact(self) -> bool:
        return bool((self.isannoitsija_puh or "").strip() or (self.isannoitsija_email or "").strip())


class ListingRenovation(db.Model):
    """An upcoming (not already done) renovation the AI found in a listing,
    classified into exactly one of app.search.constants.REMONTTITYYPIT."""

    __tablename__ = "listing_renovations"
    __table_args__ = (Index("ix_listing_renovations_type_conf", "remonttityyppi", "confidence"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    remonttityyppi: Mapped[str] = mapped_column(String(100), nullable=False)
    confidence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    timing: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # first year mentioned in `timing` (e.g. "PTS 2027-2029" -> 2027), if any
    timing_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence: Mapped[str | None] = mapped_column(Text, nullable=True)
    # decided / planned / need (app/listings/stages.py), set on flush from the
    # evidence and timing; NULL on rows saved before the column (read on the fly)
    stage: Mapped[str | None] = mapped_column(String(10), nullable=True)

    listing: Mapped[Listing] = relationship("Listing", back_populates="renovations")

    @validates("evidence")
    def _clean_evidence(self, _key, value):
        from app.listings.stages import clean_evidence

        return clean_evidence(value)

    @property
    def is_estimate(self) -> bool:
        return bool(self.listing is not None and self.listing.is_estimate)


class ListingMatch(db.Model):
    """A listing that satisfies a search profile. Created as "pending": it is
    shown on the organization's Kohteet page until a user moves it to a lead
    (app/listings/target_services.py) or hides it. Status stays
    "lead_created" even if the lead is later deleted, so a deleted lead is
    never silently recreated."""

    __tablename__ = "listing_matches"
    __table_args__ = (
        UniqueConstraint("profile_id", "listing_id", name="uq_listing_match_profile_listing"),
        Index("ix_listing_matches_status", "status", "profile_id"),
        # every Kohteet query filters by organization and status
        Index("ix_listing_matches_org_status", "organization_id", "status"),
        # FK with ON DELETE SET NULL, and same-taloyhtiö lead lookups
        Index("ix_listing_matches_lead_id", "lead_id"),
        # curated release: the organization's waiting and visible matches
        Index("ix_listing_matches_release", "organization_id", "status", "released_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("organizations.id"), nullable=False, index=True
    )
    # NULL once the profile is deleted: handled matches outlive their profile.
    profile_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("search_profiles.id", ondelete="CASCADE"), nullable=True, index=True
    )
    listing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("listings.id", ondelete="CASCADE"), nullable=False, index=True
    )
    lead_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("leads.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    confidence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    lead_created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # When the match became visible on Kohteet; NULL = classified but waiting
    # (below the customer's class, or beyond the visible limit), see
    # target_services.release_targets.
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # why the customer hid the target (target_services.DISMISS_REASONS); optional
    dismiss_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # 0-100, app/listings/housing.py::score_target over the housing company's
    # listings; refreshed by the scheduler (timing and freshness drift)
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A Kuuma / B Hyvä / C Seurattava (housing.classify), with the score. Only
    # the allowed classes are released to Kohteet (released_at), best first.
    tier: Mapped[str | None] = mapped_column(String(1), nullable=True)

    listing: Mapped[Listing] = relationship("Listing")
    profile: Mapped["SearchProfile | None"] = relationship("SearchProfile")  # noqa: F821


class SavedTargetSearch(db.Model):
    """A filter combination on the Kohteet page that a user saved under a
    name: one click applies it, and (optionally) the user is notified when new
    targets match it."""

    __tablename__ = "saved_target_searches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("organizations.id"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    # query-string parameters of /targets: search, profile_id and the filter keys
    params: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    notify: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class CrawlState(db.Model):
    """Per-maakunta crawl cursor. Incremental crawls always start from the
    newest listings; the full pass (backfill + weekly refresh, which also
    detects removed listings) advances `full_offset` a few pages per run so no
    single n8n execution has to walk a whole region."""

    __tablename__ = "listing_crawl_state"
    __table_args__ = (UniqueConstraint("source", "maakunta", name="uq_crawl_state_source_maakunta"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(30), default="oikotie", nullable=False)
    maakunta: Mapped[str] = mapped_column(String(50), nullable=False)
    full_offset: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    full_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # start of the previous full pass; listings unseen since then were missed
    # by two passes in a row and are marked removed
    prev_full_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    full_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_incremental_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PropertyManagerOffice(db.Model):
    """An isännöintitoimisto (property management office), shared by every
    organization like the catalogue. Listings name the office in
    `Listing.isannoitsija`; this row adds what a salesperson needs to work the
    office as a whole: business ID, address, switchboard, email and website.
    Filled from import files (listing rows or an office list) and the API."""

    __tablename__ = "property_manager_offices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # app/listings/contacts.py::office_key(name): lowercase, no legal form
    name_key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    ytunnus: Mapped[str | None] = mapped_column(String(20), nullable=True)
    osoite: Mapped[str | None] = mapped_column(String(255), nullable=True)
    postinumero: Mapped[str | None] = mapped_column(String(10), nullable=True)
    kaupunki: Mapped[str | None] = mapped_column(String(100), nullable=True)
    puhelin: Mapped[str | None] = mapped_column(String(50), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    website: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source: Mapped[str | None] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class PropertyManagerBranch(db.Model):
    """A chain's unit in one city: the number that answers for the office's
    housing companies there. Listings in other cities use the office's own
    number, when it has one (app/listings/contacts.py)."""

    __tablename__ = "property_manager_branches"
    __table_args__ = (UniqueConstraint("office_id", "city_key", name="uq_property_manager_branch_office_city"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    office_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("property_manager_offices.id", ondelete="CASCADE"), nullable=False, index=True
    )
    city_key: Mapped[str] = mapped_column(String(100), nullable=False)  # contacts.city_key(city)
    city: Mapped[str] = mapped_column(String(100), nullable=False)
    puhelin: Mapped[str | None] = mapped_column(String(50), nullable=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source: Mapped[str | None] = mapped_column(String(50), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)


class HousingCompany(db.Model):
    """One taloyhtiö, whatever the source: every catalogue listing and every
    public-register row is resolved to one of these
    (app/listings/housing_registry.py: Y-tunnus, then name and municipality,
    then street address). A company may be nameless (known only by the
    address of a register building) until a source names it."""

    __tablename__ = "housing_companies"
    __table_args__ = (
        Index("ix_housing_companies_name", "name_key", "municipality_key"),
        Index("ix_housing_companies_municipality", "municipality_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    business_id: Mapped[str | None] = mapped_column(String(12), unique=True, nullable=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    name_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    municipality: Mapped[str | None] = mapped_column(String(100), nullable=True)
    municipality_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    build_year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    building_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    apartments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lon: Mapped[float | None] = mapped_column(Float, nullable=True)
    # every source that has told about this company ("oikotie", "import", "ryhti", "prh", ...)
    sources: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    # when the renovation outlook (HousingRenovation, app/listings/forecast.py) was last computed
    outlook_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    addresses: Mapped[list["HousingCompanyAddress"]] = relationship(
        "HousingCompanyAddress", back_populates="company", cascade="all, delete-orphan"
    )
    outlook: Mapped[list["HousingRenovation"]] = relationship(
        "HousingRenovation", order_by="HousingRenovation.confidence.desc()", viewonly=True
    )


class HousingCompanyAddress(db.Model):
    """A street address of a housing company ("koulukatu5", identity.street_key)
    in a municipality: how a nameless register building and a listing find
    the same company."""

    __tablename__ = "housing_company_addresses"
    __table_args__ = (
        UniqueConstraint("housing_id", "address_key", name="uq_housing_company_address"),
        Index("ix_housing_company_addresses_key", "address_key", "municipality_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    housing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("housing_companies.id", ondelete="CASCADE"), nullable=False
    )
    address_key: Mapped[str] = mapped_column(String(120), nullable=False)
    municipality_key: Mapped[str | None] = mapped_column(String(100), nullable=True)

    company: Mapped[HousingCompany] = relationship("HousingCompany", back_populates="addresses")


class HousingRenovation(db.Model):
    """What is coming at a housing company, one row per renovation type,
    combined from every source (app/listings/forecast.py): the furthest stage,
    the expected year, a confidence that rises when independent sources agree,
    and the evidence with its source."""

    __tablename__ = "housing_renovations"
    __table_args__ = (
        UniqueConstraint("housing_id", "remonttityyppi", name="uq_housing_renovation_type"),
        Index("ix_housing_renovations_type_stage", "remonttityyppi", "stage"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    housing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("housing_companies.id", ondelete="CASCADE"), nullable=False, index=True
    )
    remonttityyppi: Mapped[str] = mapped_column(String(100), nullable=False)
    stage: Mapped[str] = mapped_column(String(10), nullable=False)  # decided / planned / need
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    confidence: Mapped[int] = mapped_column(Integer, nullable=False)
    estimate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # only register estimates behind it
    sources: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # [{"source", "stage", "year", "confidence", "text"}], strongest first
    evidence: Mapped[list | None] = mapped_column(JSON, nullable=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)

