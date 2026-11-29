"""Private connector models. Installation identity is an ERP reference."""

from datetime import date, datetime
from uuid import UUID

from metatables import PlatformManagedMetaTable
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMESPACE = "banking-connectors"


def col(description, type_, *args, **kwargs):
    return mapped_column(
        type_, *args, info={"label": description, "description": description}, **kwargs
    )


class Base(DeclarativeBase):
    metadata = MetaData()


class Private:
    __metatable_namespace__ = NAMESPACE
    __metatable_labels__ = ["banking", "connector"]
    uid: Mapped[UUID] = col("Record UID", Uuid(), primary_key=True)


class SourceAccount(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__source_account"
    __metatable_identifier__ = "banking_connectors.source_account"
    __metatable_description__ = (
        "One approved, masked external account with scoped identity and a versioned adapter."
    )
    __table_args__ = (
        UniqueConstraint("environment_uid", "installation_uid", "adapter_key", "fingerprint"),
        Index("ux_banking_provider_account", "environment_uid", "installation_uid", "provider",
              "provider_mode", "provider_bank", "currency_code", "provider_account_key", unique=True),
    )
    environment_uid: Mapped[UUID] = col("ERP Environment", Uuid())
    installation_uid: Mapped[UUID] = col("ERP connector installation", Uuid())
    company_uid: Mapped[UUID] = col("ERP operating company UID", Uuid())
    adapter_key: Mapped[str] = col("File adapter key", String(64))
    fingerprint: Mapped[str] = col("Stable Finance source reference", String(64))
    provider: Mapped[str | None] = col("Banking provider", String(64))
    provider_mode: Mapped[str | None] = col("Provider environment mode", String(16))
    provider_bank: Mapped[str | None] = col("Bank in the provider directory", String(128))
    provider_account_key: Mapped[str | None] = col("Account identifier supplied by the provider", String(512))
    masked_label: Mapped[str] = col("User label with masked account suffix", String(128))
    currency_code: Mapped[str] = col("Account currency", String(3))


class SourceConnection(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__source_connection"
    __metatable_identifier__ = "banking_connectors.source_connection"
    __metatable_description__ = (
        "A person's file upload authorization and its original Finance fence destination."
    )
    __table_args__ = (UniqueConstraint("source_uid", "actor_uid"), Index("ix_banking_schedule_due", "sync_due"))
    source_uid: Mapped[UUID] = col(
        "Source account", Uuid(), ForeignKey(SourceAccount.uid), index=True
    )
    actor_uid: Mapped[UUID] = col("Verified owner", Uuid())
    generation: Mapped[int] = col("File grant generation", Integer())
    binding_generation: Mapped[int] = col("ERP workflow generation", Integer())
    state: Mapped[str] = col("Opening, active, closing or closed", String(10))
    linked_at: Mapped[datetime | None] = col("UTC activation time of this connection generation", DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = col("UTC time of the most recent successful transaction sync in this generation", DateTime(timezone=True))
    sync_plan: Mapped[dict | None] = col("Authorized cadence and queued schedule changes", JSON(none_as_null=True))
    sync_revision: Mapped[UUID | None] = col("Last accepted schedule edit", Uuid())
    sync_start: Mapped[datetime | None] = col("Inclusive pending window start", DateTime(timezone=True))
    sync_due: Mapped[datetime | None] = col("Exclusive pending window end", DateTime(timezone=True))
    sync_retry: Mapped[datetime | None] = col("Earliest next attempted read", DateTime(timezone=True))
    sync_issue: Mapped[str | None] = col("Reason for a deferred or paused read", String(24))
    last_window: Mapped[dict | None] = col("Latest completed scheduled window and review reference", JSON(none_as_null=True))
    open_request_uid: Mapped[UUID] = col("Opening request identity", Uuid())
    close_request_uid: Mapped[UUID | None] = col("Closing request identity", Uuid())
    destination_uid: Mapped[UUID] = col("Original Finance API release", Uuid())
    destination_origin: Mapped[str | None] = col(
        "Original approved local Finance origin", String(250)
    )


class StatementImport(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__statement_import"
    __metatable_identifier__ = "banking_connectors.statement_import"
    __metatable_description__ = "One deduplicated upload for an account. Raw files are discarded."
    __table_args__ = (UniqueConstraint("source_uid", "sha256"),)
    source_uid: Mapped[UUID] = col(
        "Approved source account", Uuid(), ForeignKey(SourceAccount.uid), index=True
    )
    created_by_uid: Mapped[UUID] = col("Verified uploading person", Uuid())
    sha256: Mapped[str] = col("SHA-256 of original bytes", String(64))
    format: Mapped[str] = col("Statement format", String(8))
    adapter_key: Mapped[str] = col("Versioned adapter used to parse", String(64))
    account_validation: Mapped[str] = col("How the selected account was attested", String(24))
    state: Mapped[str] = col("Staging, ready or purged", String(10))
    row_count: Mapped[int] = col("Validated bookings", Integer())
    attempt_uid: Mapped[UUID] = col("Current staging lease owner", Uuid())
    lease_until: Mapped[datetime] = col("Staging lease expiry", DateTime(timezone=True))
    purge_after: Mapped[datetime] = col("Normalized evidence expiry", DateTime(timezone=True))


class StatementEntry(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__statement_entry"
    __metatable_identifier__ = "banking_connectors.statement_entry"
    __metatable_description__ = (
        "A normalized observation with stable source ordinal and content hash."
    )
    __table_args__ = (UniqueConstraint("statement_uid", "row_locator"),)
    statement_uid: Mapped[UUID] = col(
        "Owning statement", Uuid(), ForeignKey(StatementImport.uid), index=True
    )
    row_locator: Mapped[int] = col("Original one-based booking ordinal", Integer())
    evidence_sha256: Mapped[str] = col("Canonical evidence SHA-256", String(64))
    payload: Mapped[dict] = col("Normalized bank-independent evidence", JSON())


MODELS = (SourceAccount, SourceConnection, StatementImport, StatementEntry)


class ProviderCredential(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__provider_credential"
    __metatable_identifier__ = "banking_connectors.provider_credential"
    __metatable_description__ = (
        "Encrypted account-information API credential in one installation and company."
    )
    __table_args__ = (
        UniqueConstraint("environment_uid", "installation_uid", "company_uid", "provider", "mode"),
    )

    environment_uid: Mapped[UUID] = col("ERP Environment", Uuid())
    installation_uid: Mapped[UUID] = col("ERP connector installation", Uuid())
    company_uid: Mapped[UUID] = col("ERP operating company UID", Uuid())
    provider: Mapped[str] = col("Provider module key", String(32))
    mode: Mapped[str] = col("Provider credential mode", String(12))
    key_id: Mapped[str] = col("Credential envelope key ID", String(64))
    encrypted_key: Mapped[str] = col("Encrypted provider API key", String(1024))


class ProviderAuthorizationAttempt(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__provider_authorization"
    __metatable_identifier__ = "banking_connectors.provider_authorization"
    __metatable_description__ = "Actor-owned request and verified outcome for one bank consent."
    __table_args__ = (UniqueConstraint("credential_uid", "actor_uid", "request_uid"),)

    credential_uid: Mapped[UUID] = col(
        "Scoped provider credential", Uuid(), ForeignKey(ProviderCredential.uid)
    )
    actor_uid: Mapped[UUID] = col("Verified operator", Uuid())
    request_uid: Mapped[UUID] = col("Consent request UID", Uuid())
    binding_generation: Mapped[int] = col("ERP workflow generation", Integer())
    country: Mapped[str] = col("Bank country", String(2))
    bank: Mapped[str] = col("Selected provider bank", String(128))
    provider_reference: Mapped[str | None] = col("Provider connection reference", String(128))
    encrypted_url: Mapped[str | None] = col("Encrypted authorization link", String(8192))
    expires_at: Mapped[datetime] = col("Local authorization deadline", DateTime(timezone=True))
    state: Mapped[str] = col("Authorization lifecycle state", String(16))
    provider_failure: Mapped[dict | None] = mapped_column(
        JSON,
        info={
            "label": "Provider failure",
            "description": "Latest bank authorization failure with the sanitized provider code and request identifier.",
        },
    )
    start_lease_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        info={
            "label": "Authorization request lease expiry",
            "description": "UTC deadline until another request may resume the same bank authorization.",
        },
    )
    selected: Mapped[dict | None] = col("Approved account, expiry and connector source", JSON())


class ProviderGrant(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__provider_grant"
    __metatable_identifier__ = "banking_connectors.provider_grant"
    __metatable_description__ = (
        "Provider consent and account approved for one Finance grant generation."
    )
    __table_args__ = (
        UniqueConstraint("connection_uid", "generation"),
        UniqueConstraint("attempt_uid"),
    )

    connection_uid: Mapped[UUID] = col(
        "Shared connector grant", Uuid(), ForeignKey(SourceConnection.uid)
    )
    generation: Mapped[int] = col("Shared connector grant generation", Integer())
    attempt_uid: Mapped[UUID] = col(
        "Verified authorization attempt", Uuid(), ForeignKey(ProviderAuthorizationAttempt.uid)
    )
    expires_at: Mapped[datetime] = col("Bank consent expiry", DateTime(timezone=True))
    revoked: Mapped[bool] = col("Upstream revocation acknowledged", Boolean())


class ProviderRun(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__provider_run"
    __metatable_identifier__ = "banking_connectors.provider_run"
    __metatable_description__ = (
        "A bounded pull whose observations are visible only after complete verification."
    )
    __table_args__ = (UniqueConstraint("grant_uid", "request_uid"),)

    grant_uid: Mapped[UUID] = col("Owning provider grant", Uuid(), ForeignKey(ProviderGrant.uid))
    window_start: Mapped[datetime | None] = col("Inclusive scheduled UTC boundary", DateTime(timezone=True))
    window_end: Mapped[datetime | None] = col("Exclusive scheduled UTC boundary", DateTime(timezone=True))
    request_uid: Mapped[UUID] = col("Sync request UID", Uuid())
    attempt_uid: Mapped[UUID] = col("Current pull attempt", Uuid())
    state: Mapped[str] = col("Pull lifecycle state", String(16))
    date_from: Mapped[date] = col("Requested coverage start", Date())
    date_through: Mapped[date] = col("Requested coverage end", Date())
    lease_until: Mapped[datetime] = col("Current pull lease", DateTime(timezone=True))
    expires_at: Mapped[datetime] = col("Evidence retention deadline", DateTime(timezone=True))
    diagnostics: Mapped[dict] = col("Sanitized pull diagnostics and counts", JSON())


class ProviderObservation(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__provider_observation"
    __metatable_identifier__ = "banking_connectors.provider_observation"
    __metatable_description__ = (
        "A normalized bank observation and its evidence identity in a bounded pull."
    )
    __table_args__ = (UniqueConstraint("run_uid", "position"),)

    run_uid: Mapped[UUID] = col("Owning pull", Uuid(), ForeignKey(ProviderRun.uid))
    position: Mapped[int] = col("Row position for preview", Integer())
    identity: Mapped[str | None] = col("Bank entry identity digest", String(64))
    evidence_sha256: Mapped[str] = col("Canonical normalized evidence digest", String(64))
    payload: Mapped[dict] = col("Normalized transaction and sanitized diagnostic", JSON())


class ProviderCheckpoint(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__provider_checkpoint"
    __metatable_identifier__ = "banking_connectors.provider_checkpoint"
    __metatable_description__ = "Last completed coverage for one scoped provider grant."
    __table_args__ = (UniqueConstraint("grant_uid"),)

    grant_uid: Mapped[UUID] = col("Owning provider grant", Uuid(), ForeignKey(ProviderGrant.uid))
    completed_run_uid: Mapped[UUID] = col(
        "Latest completed pull", Uuid(), ForeignKey(ProviderRun.uid)
    )
    booked_through: Mapped[date] = col("Complete window upper boundary", Date())



class BankCharge(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__bank_charge"
    __metatable_identifier__ = "banking_connectors.bank_charge"
    __metatable_description__ = "A booked debit tracked through Finance registration and Banking vendor review."
    __table_args__ = (
        UniqueConstraint("source_uid", "identity_kind", "identity_key"),
        UniqueConstraint("movement_uid"),
        Index("ix_banking_charge_queue", "environment_uid", "owner_uid", "source_uid", "state", "booking_date"),
    )

    environment_uid: Mapped[UUID] = col("ERP Environment", Uuid())
    installation_uid: Mapped[UUID] = col("ERP Banking installation", Uuid())
    source_uid: Mapped[UUID] = col("Approved bank account", Uuid(), ForeignKey(SourceAccount.uid))
    company_uid: Mapped[UUID] = col("ERP operating company", Uuid())
    owner_uid: Mapped[UUID] = col("Verified account owner", Uuid())
    identity_kind: Mapped[str] = col("Stable provider or provisional identity", String(24))
    identity_key: Mapped[str] = col("Scoped source identity digest", String(64))
    evidence_sha256: Mapped[str] = col("Normalized transaction digest", String(64))
    booking_date: Mapped[date] = col("Bank booking date", Date())
    signed_amount: Mapped[str] = col("Exact booked debit", String(40))
    currency_code: Mapped[str] = col("Booking currency", String(3))
    merchant_descriptor: Mapped[str] = col("Merchant text printed by the bank", String(250))
    evidence: Mapped[dict] = col("Normalized Finance evidence and source provenance", JSON())
    changed_evidence: Mapped[dict | None] = col("Latest conflicting observation", JSON(none_as_null=True))
    movement_uid: Mapped[UUID | None] = col("Canonical Finance movement", Uuid())
    movement_version: Mapped[int | None] = col("Latest Finance movement version", Integer())
    merged_into_uid: Mapped[UUID | None] = col("Canonical Banking charge after a confirmed duplicate", Uuid())
    payment_uid: Mapped[UUID | None] = col("Linked Finance vendor payment", Uuid())
    remaining: Mapped[str | None] = col("Confirmed unallocated payment balance", String(40))
    state: Mapped[str] = col("Banking review status", String(24))
    version: Mapped[int] = col("Charge decision version", Integer())
    pending: Mapped[dict | None] = col("Immutable Finance request awaiting a definitive result", JSON(none_as_null=True))
    lease_until: Mapped[datetime | None] = col("Current processing lease expiry", DateTime(timezone=True))
    retry_at: Mapped[datetime | None] = col("Earliest scheduled recheck", DateTime(timezone=True))


class MerchantAlias(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__merchant_alias"
    __metatable_identifier__ = "banking_connectors.merchant_alias"
    __metatable_description__ = "A confirmed supplier identity for a normalized bank descriptor in one company and feed."
    __table_args__ = (
        UniqueConstraint("environment_uid", "installation_uid", "company_uid", "feed", "descriptor"),
    )

    environment_uid: Mapped[UUID] = col("ERP Environment", Uuid())
    installation_uid: Mapped[UUID] = col("ERP Banking installation", Uuid())
    company_uid: Mapped[UUID] = col("ERP operating company", Uuid())
    feed: Mapped[str] = col("Provider and adapter identity", String(180))
    descriptor: Mapped[str] = col("Normalized merchant descriptor", String(250))
    example: Mapped[str] = col("Original example descriptor", String(250))
    party_uid: Mapped[UUID] = col("Confirmed ERP vendor Party", Uuid())
    party_label: Mapped[str] = col("Vendor label at confirmation", String(511))
    actor_uid: Mapped[UUID] = col("Verifying person", Uuid())
    confirmed_at: Mapped[datetime] = col("Last confirmation time", DateTime(timezone=True))
    version: Mapped[int] = col("Alias decision version", Integer())


class ChargeReview(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__charge_review"
    __metatable_identifier__ = "banking_connectors.charge_review"
    __metatable_description__ = "Current vendor-charge question, Finance candidates and reviewed decisions."
    __table_args__ = (UniqueConstraint("charge_uid"),)

    charge_uid: Mapped[UUID] = col("Reviewed booked debit", Uuid(), ForeignKey(BankCharge.uid))
    version: Mapped[int] = col("Charge version behind the review", Integer())
    context: Mapped[dict] = col("Current question, supplier and Finance candidate snapshot", JSON())
    history: Mapped[list] = col("Confirmed Banking decisions and Finance outcomes", JSON())


class ChargeEnrollment(Private, PlatformManagedMetaTable, Base):
    __tablename__ = "banking_connectors__charge_enrollment"
    __metatable_identifier__ = "banking_connectors.charge_enrollment"
    __metatable_description__ = "The owner's vendor reconciliation choice on one exact bank consent."
    __table_args__ = (UniqueConstraint("connection_uid", "generation", "binding_generation"),)

    connection_uid: Mapped[UUID] = col("Verified source authorization", Uuid(), ForeignKey(SourceConnection.uid))
    generation: Mapped[int] = col("Provider grant generation", Integer())
    binding_generation: Mapped[int] = col("ERP binding generation", Integer())
    mode: Mapped[str] = col("Off, manual, scheduled registration or automatic exact settlement", String(16))
    mapping_version: Mapped[int] = col("Current Finance account mapping version", Integer())
    changed_at: Mapped[datetime] = col("Latest owner confirmation", DateTime(timezone=True))


MODELS = (
    *MODELS,
    ProviderCredential,
    ProviderAuthorizationAttempt,
    ProviderGrant,
    ProviderRun,
    ProviderObservation,
    ProviderCheckpoint,
    BankCharge,
    MerchantAlias,
    ChargeReview,
    ChargeEnrollment,
)
