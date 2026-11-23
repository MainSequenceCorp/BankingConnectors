# ADR 0001 · Provider-independent banking intake for ERP Finance

**Status** Proposed for implementation review

**Date** 18 November 2026

**Update, 23 November 2026.** [Distyra Connect](0002-distyra-connect-provider.md)
is the only provider for new connections. The retired manual statement workflow
below records the original design. Existing import evidence and Finance records
remain readable under their existing retention rules.

## Decision and pilot scope

Build a separate Python FastAPI service in `MainSequenceCorp/BankingConnectors`.
Each adapter delivers the same versioned bank transaction evidence.
ERP Finance owns canonical bank accounts and movements, invoice matching,
reconciliation and accounting. The first adapter is an optional helper for
Main Sequence GmbH's own Erste account, using a single-account George
Business JSON export. An operator explicitly approves each accounting action.
The bank-facing workflow reads statements. Payment initiation requires a
separate decision.

The pilot includes statement upload, account mapping, transaction review,
duplicate resolution, and posted customer receipts with optional invoice
allocations. Known payers can leave a balance unallocated. Unknown payers,
outgoing debits, bank fees, refunds, reversals and unsupported currencies
remain visible for review. The pilot links reversal evidence to an original
movement when supported by the evidence. It leaves accounting reversal to
Finance's existing explicit commands. Phase 2 adds read-only account consent
and bounded sync behind the same adapter interface. Payment initiation,
automatic posting, bank balance reconciliation and cash-flow reporting are
outside the pilot.

```mermaid
flowchart LR
    George["Erste George Business export"] --> Erste["Erste file adapter"]
    Other["Other bank file or accounts API"] --> Adapter["Additional adapter"]
    Erste --> Connector["BankingConnectors API and private evidence"]
    Adapter --> Connector
    Registry["ERP registry owns the connector installation"] -->|"Approved API release and installation identity"| Connector
    Registry --> Finance["ERP Finance intake and reconciliation"]
    Connector -->|"Normalized evidence and scoped claims"| Finance
    Finance --> Ledger["Existing invoices, payments, allocations and postings"]
    Finance --> Review["Finance bank reconciliation screen"]
```

## ERP registration and repository layout

**ERP owns connector installation.** An installation identifies one approved
connector API in an Organization Environment. The ERP registration tooling
stores a stable internal `installation_uid`. The Environment's runtime
`connectors.yaml` names the approved Main Sequence FastAPI `ResourceRelease`.
The published registry owns install and retire decisions. Shared ERP Settings
enables individual workflow bindings. BankingConnectors references the
ERP-issued installation UID to scope accounts, grants and evidence.

Register `banking` with the `finance.bank-reconciliation` workflow. ERP
validates the connector manifest's `erp.connector@v1` contract and
`banking.transactions` capability. Its publisher assigns the installation
identity and derives the binding key `banking.finance.bank-reconciliation`.
The release stays configured while the workflow is disabled in Settings.
Finance works with an empty registry.

```yaml
schema_version: 1
environment_uid: "00000000-0000-4000-8000-000000000001"
connectors:
  banking:
    release_uid: "00000000-0000-4000-8000-000000000002"
    workflows:
      - finance.bank-reconciliation
```

These UUIDs are placeholders. ERP's runtime publisher validates the actual
release, workload, manifest and Environment before serving the binding. It
can check the manifest before any account or connection exists.

### Adding a connector or a bank adapter

| Change | How to ship it | ERP effect |
| --- | --- | --- |
| Install BankingConnectors or another external ERP connector | Deploy its FastAPI release. Scaffold and publish one ERP registry entry for that release and its supported bindings. Enable the workflow in Shared Settings. | A new runtime registration for an existing workflow requires no ERP rebuild or redeployment. |
| Add Erste, a second bank file format, or a read-only provider to BankingConnectors | Implement `BankAdapterV1`, add the adapter key and factory to `src/banking_connectors/adapters/registry.py`, add conformance fixtures, and release a compatible BankingConnectors revision. | The existing ERP registration and Finance workflow cover the added adapter. Source account setup happens in BankingConnectors. Finance approves each new source mapping. |
| Add a new ERP business workflow | Implement the owning module's permissions, review and writes, then publish a binding to its supported contract. | Release ERP when it needs new workflow behavior. |

The connector adapter registry is an explicit allowlist shipped with the
connector code. The manifest reports its supported adapter keys, versions
and modes. A source account selects an adapter by key. Route reads through
that account's stored key and verify the selected adapter supports the
requested operation. ERP YAML points to connector APIs and workflow
bindings. It carries no adapter import paths or executable code.

| Repository | Implementation location and owner |
| --- | --- |
| BankingConnectors | `api/app/main.py` serves shared connector routes. Within `src/banking_connectors/`, `contracts/` holds wire models and fixtures, `adapters/` holds the interface and implementations, `commands.py` implements operator provisioning, and `metatables/`, `migrations/` and `services/` own the source store and lifecycle. |
| MainSequenceERPAPI | `api/erp/finance/` serves banking management and Finance intake. `src/erp/finance/banking.py` owns matching and guarded transaction plans, with models and additive revisions in the existing Finance MetaTables provider. The shared ERP Settings API owns registration and admission. |
| ERP frontend | `src/erp/finance/` owns **Finance → Bank reconciliation**. Shared **Settings → Connectors** lists and enables the installation. Finance documents account mapping, uploading, review, errors, disconnect and recovery. |

Deploy the connector independently after local verification and approval.
Browser calls use Command Center delegation to the registration's exact
release. ERP and connector workload calls use authenticated Main Sequence
release transport. Servers derive actor and Environment from verified context
and compare the calling workload and destination against the binding.

## Data model

Use SQLAlchemy-authored `PlatformManagedMetaTable` models and owner-specific
Alembic providers. UIDs are UUID primary keys unless a composite key is shown.
Use UTC timestamps, calendar dates for banking dates, and decimal strings for
exact amounts. “UQ” denotes a database uniqueness constraint. Add indexes on
foreign keys and access paths listed below. Scope joins and mutations to the
verified Environment and owning account. Foreign keys are local to an owning
service. Cross-service IDs are validated references.

### BankingConnectors tables

Use namespace `banking-connectors`, physical prefix `banking_connectors__` and
logical IDs `banking_connectors.<suffix>`. The connector workload owns writes.
There is no connector-owned `Installation` table. Scope records using the
verified Environment and the ERP-owned installation reference. The shared
ERP admission response authorizes the exact installation, release and
workflow for the requested operation. A stored installation UID or a UID
supplied by a caller carries no admission authority.

| Model and table suffix | Required fields and constraints |
| --- | --- |
| `SourceAccount` · `source_account` | `uid, environment_uid, installation_uid, operating_company_uid, adapter_key, account_key_digest, masked_account_label, currency_code, state, version, created_at`. UQ `(environment_uid, installation_uid, adapter_key, account_key_digest)`. `installation_uid` references the ERP registry across the service boundary. For the file pilot derive an account fingerprint from the approved account identity using connector-owned keyed hashing. Encrypt any source identifier needed for later use. |
| `SourceConnection` · `source_connection` | `uid, source_account_uid, operating_company_uid, owner_actor_uid, generation, state, version, opened_at, closed_at?`. UQ `(source_account_uid, operating_company_uid, owner_actor_uid)`. States `opening, active, closing, closed`. A file connection is an explicitly authorized upload session with no bank credential. Use generation 1 on first open and increment only after the prior generation closes. |
| `GrantDelivery` · `grant_delivery` | `uid, connection_uid, generation, binding_key, binding_generation, destination_release_uid, destination_workload_uid, open_operation_uid, close_operation_uid, state, updated_at`. UQ on connection, grant generation, binding key, binding generation and destination release. Persist delivery intent before sending open. Track `open_pending, open_ack, close_pending, close_ack` across retries. |
| `StatementImport` · `statement_import` | `uid, source_account_uid, created_by_uid, sha256, adapter_version, format, state, account_validation, attempt_uid, lease_until?, row_count, booking_from?, booking_through?, diagnostics, created_at, purge_after`. UQ `(source_account_uid, sha256)`. States `staging, ready, rejected, purged`. Account validation records `identifier_match` or `operator_attested`. Accepted evidence is immutable. Keep the digest and outcome after purge. |
| `StatementEntry` · `statement_entry` | `uid, statement_uid, row_locator, evidence_sha256, normalized_payload, booking_status, booked_on?, created_at`. UQ `(statement_uid, row_locator)`. Row locator is the adapter-defined 1-based transaction ordinal in the accepted file. Store one row per booking. Use date and ordinal indexes for paging. |
| `ConnectorOperation` · `connector_operation` | `uid, environment_uid, installation_uid, actor_uid, operation, request_uid, request_sha256, connection_uid?, state, created_at, completed_at?`. UQ `(environment_uid, installation_uid, actor_uid, operation, request_uid)`. Retrying an open or disconnect resumes the original action. A changed digest with the same request UID conflicts. |

Banking starts and registers independently of company setup. In Configure, an
authorized operator chooses an active ERP operating company for each new account.
An empty directory displays an empty state and leaves account creation disabled.
The connector validates the selected company through ERP and stores its UID on
`SourceAccount.company_uid`. Provider consent uses the selected company on its
credential record. A repeated account identity cannot be reassigned to a
different company. Finance's operator confirms the mapping to a canonical
`BankAccount` for that same company.
An export with an account identifier must match the provisioned account. When an
accepted profile omits it, require the operator to explicitly confirm the
single-account export and record that attestation on the import.

The upload path streams and hashes original bytes into a private temporary
file, then validates and stages bounded rows. Mark ready only after the full
parse succeeds. Remove temporary files after success or rejection and clean
up abandoned temporaries when recovering expired leases.
The pilot accepts at most 10 MiB and 10,000 rows per file. File format and
explicit selected account are required. A failed or interrupted upload has
no previewable rows. A retry can take over after the prior staging lease
expires, clear its incomplete observations, and verify its attempt UID
before marking ready. Identical retries return the account-scoped import
outcome without a second set of observations. Report parse errors by code
and row locator. Strip raw values from diagnostics.

Discard raw upload bytes after parsing. In the pilot, purge normalized
connector observations 30 days after import, and expire review claims
within 15 minutes. Finance retains accepted evidence under its own
retention rules. Expired evidence requires a fresh upload and review.
Rehydrating a purged import uses the same account, digest and row locator.
Require an explicit re-upload and the original adapter profile. Finance
recognizes the same source identity.

```mermaid
erDiagram
    SOURCE_ACCOUNT ||--o{ SOURCE_CONNECTION : authorizes
    SOURCE_ACCOUNT ||--o{ STATEMENT_IMPORT : receives
    STATEMENT_IMPORT ||--o{ STATEMENT_ENTRY : stages
    SOURCE_CONNECTION ||--o{ GRANT_DELIVERY : records
    SOURCE_CONNECTION o|--o{ CONNECTOR_OPERATION : tracks
    SOURCE_ACCOUNT {
        uuid uid PK
        uuid environment_uid
        uuid installation_uid "ERP registry reference"
        string adapter_key
        string account_key_digest
    }
    SOURCE_CONNECTION {
        uuid uid PK
        uuid source_account_uid FK
        int generation
        string state
    }
    GRANT_DELIVERY {
        uuid uid PK
        uuid connection_uid FK
        int generation
        uuid destination_release_uid
    }
    CONNECTOR_OPERATION {
        uuid uid PK
        uuid installation_uid "ERP registry reference"
        uuid connection_uid FK
        uuid request_uid
    }
    STATEMENT_IMPORT {
        uuid uid PK
        uuid source_account_uid FK
        string sha256
    }
    STATEMENT_ENTRY {
        uuid uid PK
        uuid statement_uid FK
        int row_locator
        string evidence_sha256
    }
```

### ERP Finance tables

Use namespace `erp-finance`, physical prefix `erp_finance__` and logical
IDs `erp_finance.<suffix>`. Extend the existing Finance migration provider.

| Model and table suffix | Required fields and constraints |
| --- | --- |
| `BankAccount` · `bank_account` | `uid, environment_uid, operating_company_uid, currency_uid, account_fingerprint, masked_label, state, version, intake_version`. UQ `(environment_uid, account_fingerprint, currency_uid)` in the pilot. One account and currency has one owning company. Increment `intake_version` on writes that affect duplicate candidates and alias decisions. |
| `BankSourceAccountMap` · `bank_source_account_map` | `uid, environment_uid, installation_uid, source_account_uid, bank_account_uid, state, version, changed_by_uid, updated_at`. UQ `(environment_uid, installation_uid, source_account_uid)`. Retain mapping changes in Finance audit. Closing a map keeps history. Retargeting an account requires a new reviewed mapping and invalidates outstanding reviews. |
| `BankCounterpartyAlias` · `bank_counterparty_alias` | `uid, environment_uid, operating_company_uid, account_fingerprint, party_uid, state, version, approved_by_uid, approved_at`. UQ `(environment_uid, operating_company_uid, account_fingerprint)`. Only explicit review can establish an alias. A conflicting alias goes to review. |
| `BankMovement` · `bank_movement` | `uid, bank_account_uid, currency_uid?, currency_code, booking_date, value_date?, signed_amount, party_uid?, payment_uid?, reverses_movement_uid?, state, accepted_evidence, evidence_sha256, version, accepted_at, accepted_by_uid`. States `needs_review, unmatched, reconciled, reversal_review`. Store the approved references, counterparty label and fingerprint needed for later Finance review. Nullable currency UID supports unmapped currency codes. Unique nullable `payment_uid` prevents linking one Payment to two movements. Index `(bank_account_uid, booking_date, currency_code, signed_amount)`. |
| `BankMovementSource` · `bank_movement_source` | `uid, movement_uid, environment_uid, installation_uid, adapter_key, source_account_uid, identity_kind, identity_digest, statement_uid?, row_locator?, evidence_sha256, accepted_at`. UQ `(environment_uid, installation_uid, adapter_key, source_account_uid, identity_kind, identity_digest)`. Many source aliases can identify the same movement. Keep the accepted evidence digest when a provider reports a correction. |
| `BankReview` · `bank_review` | `uid, kind, environment_uid, actor_uid, bank_account_uid, evidence_sha256, account_intake_version, proposed_action_set, candidate_snapshot, expires_at, used_at?`. For `connector_intake` require `binding_key, binding_generation, source_account_uid, map_uid, map_version`. For `saved_movement` require `movement_uid, movement_version`. Snapshot captures the identity, versions and balances shown to the reviewer. |
| `BankIntakeOperation` · `bank_intake_operation` | `uid, environment_uid, actor_uid, operation, request_uid, request_sha256, result, completed_at`. UQ `(environment_uid, actor_uid, operation, request_uid)`. Save result in the same transaction as the effect. Replays return existing record IDs and status. |
| `BankGrantFence` · `bank_grant_fence` | `uid, environment_uid, installation_uid, binding_key, binding_generation, connection_uid, operating_company_uid, source_account_uid, actor_uid, generation, state, updated_at`. UQ on Environment, installation, binding key, binding generation and connection. Store the highest observed grant generation and its `open` or `closed` state. A closed tombstone fences any late open for that generation. |

Reuse Base's operating companies, parties and currencies. Reuse Finance's
`Invoice`, `Payment`, `Allocation`, `Posting` and `AuditEvent`. Bank
movements preserve evidence. Payment remains the accounting aggregate.
Invoice settlement continues to follow posted allocations and remaining
balance. Finance's route permissions apply at the module level. Each canonical
`BankAccount.company_uid` has a foreign key to the Base operating company.
The connector stores the same UID as an ERP-validated reference across the
service boundary. An installation can serve multiple companies. Reconciliation
derives company scope from the mapped account and checks it against the
connector's evidence. Invoice and payment matching uses the same company.
Existing account UIDs and company associations survive the schema migration.
[Finance API ADR](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/engineering/finance/adr/0001-finance-api.md)

```mermaid
erDiagram
    OPERATING_COMPANY ||--o{ BANK_ACCOUNT : owns
    OPERATING_COMPANY ||--o{ BANK_COUNTERPARTY_ALIAS : scopes
    PARTY ||--o{ BANK_COUNTERPARTY_ALIAS : identifies
    BANK_ACCOUNT ||--o{ BANK_SOURCE_ACCOUNT_MAP : receives
    BANK_ACCOUNT ||--o{ BANK_MOVEMENT : records
    BANK_MOVEMENT ||--o{ BANK_MOVEMENT_SOURCE : traces
    BANK_SOURCE_ACCOUNT_MAP ||--o{ BANK_REVIEW : scopes
    BANK_MOVEMENT o|--o| PAYMENT : reconciles
    PAYMENT ||--o{ ALLOCATION : funds
    INVOICE ||--o{ ALLOCATION : receives
    BANK_ACCOUNT {
        uuid uid PK
        uuid operating_company_uid
        int version
        int intake_version
    }
    BANK_SOURCE_ACCOUNT_MAP {
        uuid uid PK
        uuid bank_account_uid FK
        uuid installation_uid
        uuid source_account_uid
        int version
    }
    BANK_MOVEMENT {
        uuid uid PK
        uuid bank_account_uid FK
        uuid payment_uid FK
        uuid reverses_movement_uid FK
        string signed_amount
        string state
    }
    BANK_MOVEMENT_SOURCE {
        uuid uid PK
        uuid movement_uid FK
        string identity_kind
        string identity_digest
    }
```

## Adapter and evidence contract

`BankAdapterV1` declares `adapter_key, adapter_version, input_kinds` and
implements `parse_statement(input, selected_source_account)` for files, or
`list_accounts(connection)` and `read_transactions(account, from, through, cursor, limit)`
for read-only API adapters. Each yields `NormalizedTransactionV1`.
The service owns request authorization, paging, claims and persistence.

```json
{
  "schema_version": 1,
  "source_account_uid": "00000000-0000-4000-8000-000000000002",
  "source_identity": {
    "kind": "statement_row",
    "statement_sha256": "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb",
    "row_locator": 17
  },
  "booking_status": "booked",
  "booking_date": "2026-11-17",
  "value_date": "2026-11-17",
  "signed_amount": "150.00",
  "currency_code": "EUR",
  "end_to_end_reference": "INV-1042",
  "structured_reference": null,
  "remittance_text": "Invoice INV-1042",
  "counterparty": {
    "display_name": "Example Customer",
    "account_fingerprint": null
  },
  "correction": null
}
```

- Credits are positive and debits negative. Decimal text is finite, nonzero,
  and uses no exponent or binary floating point. Normalize insignificant
  trailing zeros in the evidence hash. Require a booking date on booked rows.
  Pending rows cannot be accepted as settled movements. Preserve the value
  date separately. Finance validates currency precision before posting.
- `source_identity` is a tagged union. Files use `(statement_sha256, row_locator)`.
  An API adapter can supply `{kind: provider_transaction, upstream_id}` only for
  IDs verified stable for a booked transaction within that source account.
  Source alias identity and normalized evidence have separate SHA-256 digests,
  computed over deterministic canonical UTF-8 JSON with sorted keys and fixed
  field encodings. Same source alias plus changed evidence opens a correction
  review and preserves the original posting.
- Keep structured payment references, source end-to-end references and
  free-text remittance separate. Optional correction evidence names the
  correction kind and the original source identity when known. Return masked
  account labels and review fields to the browser. No raw statement, full
  account identifiers, provider tokens or session data appear in responses or logs.
- The Erste adapter accepts one fixture-backed single-account JSON profile.
  Before writing the field map, obtain an authorized redacted example with the
  selected columns, dates, signs, references and bulk-order options. Record
  the exact accepted layout and parser version in a fixture manifest. Fail
  closed for unknown layouts, a declared account mismatch, or bulk summaries
  that lack individually identifiable bookings. Keep a separate warning
  when a supported layout lacks an optional field. [George Business export guide](https://www.sparkasse.at/en/george-help/george-business/transactions-and-search/print-and-export/print---export-search-results)

## HTTP and user workflow

Use the shared ERP `erp.connector@v1` and `erp.intake@v1` envelopes. The
following are the banking-specific v1 routes and payloads proposed for the
pilot. Cap preview and resolve at 50 entries. Commit one movement per
request. One movement can allocate to multiple invoices. Preview sorts by
original row ordinal. The opaque cursor binds the statement, actor,
connection, grant generation and next row ordinal.

| Service and route | Request and result |
| --- | --- |
| Connector `GET /api/connector/v1/manifest/` | Declares connector `banking`, contracts, `banking.transactions`, supported adapters and `statement_upload` mode. |
| Connector `GET /api/connector/v1/connections/` | Lists the verified person's mapped and authorized connection states, including pending disconnect. |
| Connector `GET /api/connector/v1/operating-companies/` | List active ERP companies for the authorized configuration operator. Account creation revalidates the selected UID. |
| Connector `GET /api/connector/v1/banking/source-accounts/` | Lists source account UIDs, masked labels, owning company, adapter and currency for the admitted installation. Supports Finance source mapping before a file connection exists. |
| Connector `POST /api/connector/v1/connections/` | `{binding_key, source_account_uid, request_uid}`. Confirms the Finance mapping and file access, then opens the exact Finance grant fence. Return connection UID and state. |
| Connector `POST /api/connector/v1/banking/statements/` | Multipart `connection_uid, adapter_key, file, confirm_account?`. Return `{statement_uid, state, row_count, booking_from, booking_through, diagnostics}`. `GET …/statements/{uid}/` recovers status when the UID is known. Re-upload the same bytes for the same account after a lost initial response. |
| Connector `POST /api/connector/v1/sources/banking.transactions/preview/` | `{binding_key, connection_uid, statement_uid, cursor?, limit}`. Returns reviewable normalized row summaries and per-row resolve and commit claims with separate purposes and bounded permitted action sets. |
| Connector `POST /api/connector/v1/claims/redeem/` | Exact authorized Finance workload sends `{claim, purpose, expected_actor_uid}`. Finance derives the actor from the verified person's request. Connector checks the authenticated workload and compares the actor to the claim before returning scoped canonical evidence and digest. |
| Connector `POST /api/connector/v1/connections/{uid}/disconnect/` | Owner sends `{request_uid, expected_generation}`. Returns pending or closed status. Client polls connections after an ambiguous response. |
| Finance `GET/POST /api/finance/v1/bank-accounts/` and `GET/PUT /api/finance/v1/bank-accounts/{uid}/source-mappings/` | List or create a company account and save versioned connector source mappings. Use masked labels, `expected_version` on mapping changes and scoped source IDs. |
| Finance `GET /api/finance/v1/intake/` and `POST /api/finance/v1/intake/resolve/` | Report supported workflow and actions. Resolve `{binding_key, claims[]}` to rows with `review_uid, outcome, allowed_actions, mapping_version, expires_at` and candidate parties, movements, Payments and invoices. Candidates contain record UID, version, matching evidence and balance where applicable. Unmapped and already recorded rows may return an outcome without a review. |
| Finance `POST /api/finance/v1/intake/commit/` | `{request_uid, commit_claim, review_uid, action, expected_mapping_version, party_uid?, target_movement_uid?, target_payment_uid?, separate_movement_reason?, allocations:[{invoice_uid, expected_version, amount}]}`. Return `{movement_uid, outcome, payment_uid?, allocation_uids, unallocated_amount?}`. |
| Finance `GET /api/finance/v1/intake/operations/{request_uid}/` | Read the verified actor's saved intake result for lost responses and safe retries. |
| Finance `GET /api/finance/v1/bank-movements/` | Paginate accepted evidence by company, account, period and state. |
| Finance `POST /api/finance/v1/bank-movements/{uid}/reconciliation/reviews/` and `POST …/reconciliation/` | The reviews route prepares a Finance-owned review over saved evidence. Commit takes the review UID, expected movement version, action, request UID and reviewed party/payment or allocations. This workflow remains available with the connector disabled. |
| Finance `POST /api/finance/v1/bank-movements/{uid}/counterparty-alias/` | `{party_uid, expected_movement_version, request_uid}`. Under `finance.configure`, save an explicitly reviewed company alias from the movement's existing account fingerprint. Return `409` on conflicting ownership. |
| Finance `POST /api/finance/v1/intake/grant-fences/` | Connector workload only. Receives `{operation_uid, binding_key, binding_generation, installation_uid, connection_uid, source_account_uid, generation, actor_uid, action}`. Resolve company from verified binding and source mapping. Return the idempotent open or close result. |

Review outcomes include `unmapped_account`, `already_recorded`,
`duplicate_candidate`, `needs_party`, `no_invoice`, `eligible` and
`manual_review`. Use `403` for denied operations, `404` for inaccessible
records, `409` for stale reviews, changed mappings, request conflicts,
retired bindings and closed grants, `422` for invalid statements and
unsupported actions, and `503` for unavailable connector calls.

The Finance screen offers an account selector and mapping status, upload
and validation summary, bank movement queue, and a review drawer with
source evidence, candidate parties and invoices, remaining balance and
allocation amounts. Use `finance.configure` for account and mapping
management, `finance.read` for review and browsing, `finance.write` for
recording evidence and linking, and `finance.post` for posting or allocating,
with company matching on source mappings, evidence, and reconciliation targets.

```mermaid
sequenceDiagram
    actor Operator
    participant Settings as ERP Settings and Registry
    participant Connector as BankingConnectors
    participant Finance as ERP Finance
    participant DB as Governed Finance DataSource
    Operator->>Settings: Enable published Finance binding
    Operator->>Finance: Confirm company account mapping
    Operator->>Connector: Open file connection
    Connector->>Finance: Open fenced grant for registered binding
    Finance->>DB: Persist open generation
    Operator->>Connector: Upload Erste JSON and preview rows
    Connector-->>Operator: Normalized summaries and scoped claims
    Operator->>Finance: Resolve row claim
    Finance->>Connector: Redeem resolve claim as Finance workload
    Finance-->>Operator: Review IDs, candidates, versions and balances
    Operator->>Finance: Confirm one action with request UID
    Finance->>Connector: Redeem commit claim and compare evidence digest
    Finance->>DB: Guard policy, binding, grant, mapping, identity and balances
    Finance->>DB: Commit movement, source, accounting effects and audit atomically
    Finance-->>Operator: Saved movement and accounting IDs
```

## Reconciliation and transaction rules

1. **Resolve source identity first.** An existing exact source alias and
   evidence digest returns the saved movement. A different partner adapter
   receives its own aliases for the same canonical bank account. Account,
   signed amount, currency, booking date and structured references generate
   possible duplicates. They never form a unique key. A reviewer either
   attaches the new source alias to the existing movement or confirms a
   separate movement with a recorded reason. Guard the account's
   `intake_version` in the write to detect newly accepted duplicates between
   preview and commit.
2. **Resolve party and invoices.** Rank exact reviewed counterparty aliases,
   structured payment references and exact invoice identifiers as separate
   evidence. Names, free text, date and amount can suggest candidates.
   Conflicting candidates require manual review. Candidate invoices must
   be posted and match company, party, kind and currency. Return their
   current versions, due dates and unallocated balances.
3. **Apply an explicit action.** `record_evidence` saves a booked movement
   without posting. `link_duplicate` attaches a source alias, without
   making a payment. `link_existing_payment` requires a reviewed posted
   Payment with compatible direction, exact total, company, party and
   currency, and no existing bank movement link. It emits no new postings
   and requires an empty allocations list.
   `post_customer_receipt` requires a booked credit, identified customer and
   supported company currency. Use the existing Finance exact-decimal rules
   and apply only the reviewed allocations. Duplicate invoice IDs, negative
   amounts, cross-company or cross-currency allocations, and over-allocation
   are invalid. For a EUR 150 credit, EUR 100 to one invoice and EUR 30 to
   another leaves EUR 20 available for later allocation through the
   existing Finance payment allocation workflow.
4. **Commit once in Finance.** Bind the claims to actor, Environment,
   installation, exact Finance release, binding and binding generation,
   connection, source account, grant generation, purpose, permitted
   actions, evidence digest and expiry. Redeem with the authorized workload.
   Recheck the selected action and fresh review, actor permission and
   company, active policy and exact binding, grant, mapping, account
   version, source alias, invoice and payment versions, and balances.
   Reuse Finance's existing validation and extract Finance-owned statement
   plans for creation, posting and allocation. Current route methods
   transact separately. Compose their plans in one governed Finance
   transaction with movement, source alias, existing audit and the
   operation result. Order locks consistently and fence invoice writes by
   version. A failed guarded step rolls back every effect.
5. **Recover by operation.** Compare the canonical request digest against
   the stored result for the same actor, Environment, route and request UID.
   Same request returns the previous outcome. A changed request with the
   same UID returns `409 request_conflict`. Look up the saved result before
   retrying after a timeout. Concurrent different requests for the same
   source resolve to its saved movement or require a fresh review.
6. **Handle exceptional bookings.** An unknown payer or unsupported currency
   leaves accepted evidence in review. A known payer without a linked
   Payment is `unmatched`. A movement with a reviewed Payment link is
   `reconciled`, with invoice allocations and any unallocated balance shown
   separately. A reversal is a separate booked movement with an optional
   reviewed link to its original. Preserve that
   evidence and the original allocations. Finance's existing void requires
   removing active allocations first. Reuse those explicit reversal flows
   under Finance permissions. A negative or partial reversal never becomes
   a positive customer Payment or triggers an automatic void.

## Disconnect and registration changes

The connector durably changes `active → closing` before sending close. It
stops reads and claim issuance and rejects stale attempts. Finance serializes
close with commits on the same governed lock, recording a closed tombstone
even when open has yet to arrive. Connector recovery retries every persisted
delivery intent, including unacknowledged opens, using the original target
and operation UID. Owner disconnect can finish after module disablement
or registration retirement. Recovery uses the immutable installation scope
of the source account and the original binding and target from the grant
delivery. Cleanup authority can close only the original generation.

```mermaid
sequenceDiagram
    actor Operator
    participant Connector as BankingConnectors
    participant Finance as ERP Finance
    participant DB as Governed Finance DataSource
    Operator->>Connector: Disconnect current generation
    Connector->>Connector: Persist closing and stop reads and claims
    Connector->>Finance: Close exact original binding and generation
    Finance->>DB: Take write lock and record closed tombstone
    DB-->>Finance: Durable close
    Finance-->>Connector: Idempotent acknowledgement
    Connector->>Connector: Persist delivery closure
    Connector-->>Operator: Disconnected
```

Report pending until Finance acknowledges all required closes. If a commit
wins the lock it may complete before closure. After acknowledgement no
previous grant or review can commit. Reconnection increments generation.
Retargeted registry bindings start with a fresh binding generation and
separate activation. Existing movements, invoices and posted payments
remain Finance records.

## Phase 2 · Read-only providers

Reuse `SourceAccount`, `SourceConnection`, Finance account mapping and source
aliases. Add connector-owned `ProviderAuthorizationAttempt` (UID, owner,
scope, expected generation, state digest, expiry, used time),
`ProviderCredential` (connection UID, generation, key ID, encrypted provider
credential, expiry, revocation status), and `SyncCheckpoint` (source account,
adapter, cursor, booked-through date, version). Keep encryption keys outside
the credential table. Add a connector-owned `SyncRun` with the source account,
requested coverage, operation UID, state, failure and observed coverage.
Store API observations under the run with their stable source IDs and row
evidence. Commit received observations and the checkpoint atomically in the
connector store. Page with opaque cursors, bounded overlap and explicit
backfill. Finance review and accounting use the same intake contract.

[Distyra Connect](0002-distyra-connect-provider.md) supplies bank discovery,
account-holder consent and transaction sync for business accounts. ADR 0002
defines the provider boundary and the credential modes. Finance maps each
authorized account explicitly and continues to own review and posting.

## Pilot implementation

The local pilot stores the open and close request IDs, original ERP target and
delivery state on `SourceConnection`. It uses one Finance destination per grant.
Finance stores its accepted evidence and operation outcome in the same guarded
transaction as the accounting writes. The reference CSV adapter exercises a
second input format under the same workflow.

The private SQLite run began with an empty connector registry, published the
simple YAML and enabled the Finance workflow in shared Settings. The ERP HTTP
test posted €120 and allocated €100 and €15. It verified the remaining €5,
balanced postings, rollback of an excessive allocation, replay, recovery,
reference CSV duplicate linking and retirement with an outstanding review.
The browser used the same APIs to allocate a further €7, save a counterparty
mapping and disconnect at mobile width.

The [local setup](../../README.md) describes the current connector configuration
and the retention command for historical imports.

## Implementation checklist

- [ ] **B01 · Contracts.** Add connector and Finance v1 models, JSON Schema
  and fixtures, capability manifest, canonical digest fixtures and signed
  decimal/date validation. Reject unsupported capabilities, cross-scope
  claims, altered evidence, wrong purpose and expiry.
- [ ] **B02 · Schema.** Add the connector and Finance models above, Alembic
  revisions, logical IDs, labels and column metadata. Verify schema and
  catalog locally on the intended private MetaTables SQLite DataSources.
  Prove that Finance policy, grant fences and accounting use one DataSource.
- [ ] **B03 · Erste adapter.** Capture and redact the selected account's
  actual JSON export, write the versioned field map and fixtures, and show
  coverage for account validation, booking dates, opposite signs, missing
  identifiers, overlapping exports, duplicate-looking real rows and bulk
  orders. Test that raw upload bytes are discarded.
- [ ] **B04 · Upload and review claims.** Implement file connections,
  statement ingestion, bounded replay and paging. Test identical restart
  retries, bad format, oversized file, partial parse, stale grant and
  rehydration of a purged import.
- [ ] **B05 · Registry and Settings.** Use the ERP-owned runtime YAML
  registration from ADR 0002's registry extension. Publish the exact local
  banking target and installation, then provision a source account under
  that scope. Reject unregistered installations and wrong-Environment
  requests. Exercise activation and connection separately and prove that
  ERP Finance works with no connector configured.
- [ ] **B06 · Finance account and review UI.** Add account and source mapping,
  party-alias review, bank movement queue and the explicit allocation
  drawer. Test actor and company isolation, rejected remapping, unknown
  payer, no invoice, unmatched movement and diagnostics. Document the
  Finance workflow in ERP's user guide.
- [ ] **B07 · Atomic reconciliation.** Implement evidence-only acceptance,
  duplicate linking, existing payment linking and receipt posting. Prove
  full, partial, combined and excess payments, same-key replay, cross-source
  duplicate review, reversals as evidence, stale versions, atomic rollback,
  and lost-response recovery. Verify journal entries and invoice balances.
- [ ] **B08 · Disconnect.** Implement durable original-target delivery
  state and Finance fences. Test commit-before-close, close-before-commit,
  close-before-open, outage and restart, late open, old review after
  reconnect and registry replacement.
- [x] **B09 · Portability.** Add a separately specified reference CSV
  adapter and fixture for the same transactions. Load it through the
  connector adapter catalog and the same ERP installation and binding.
  Demonstrate that overlapping evidence attaches to existing movements
  without another payment or an ERP release.
- [ ] **B10 · Local pilot sign-off.** Run the ERP site, ERP API and connector
  against verified local MetaTables SQLite. Record the redacted upload,
  reviewed allocations, invoice balances, explicit recovery and retirement
  evidence. Obtain approval before any hosted release or real-account rollout.
- [ ] **B11 · Read-only API follow-up.** Implement one approved live provider
  adapter and its consent, credential, sync run, checkpoint and revocation
  models. Verify local sandbox or approved own-account access and prove
  provider migration using the same canonical bank account.
- [ ] **B12 · Remove `BANKING_ACCOUNT_KEY`.** Match an account directly by
  the identifier its provider guarantees across consents, scoped to its
  Environment, installation, provider, mode, bank and currency. A changed or
  missing identifier requires separate evidence before reusing an existing link.
  Migrate existing links in place so their Finance mappings, consent history
  and sync schedules survive. Migrate the key's other uses in transaction
  deduplication and counterparty aliases, preserving historical matches and
  keeping full counterparty identifiers private. Verify reconnects and overlapping
  reads against migrated data with the key absent. Remove the key and its
  lookup, generation and grants from application code, launchers, deployment
  workflows, test fixtures, setup instructions and Environment secret stores
  once the migration is verified.

  Production starts with direct provider account matching. The Banking API
  uses one persistent application secret, `BANKING_CLAIM_KEY`, alongside the
  provider credential. Older local installations retain compatibility with
  previously issued transaction evidence and adopt account identifiers on
  reconnect without changing the Finance reference.
