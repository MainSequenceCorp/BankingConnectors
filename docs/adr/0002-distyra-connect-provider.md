# ADR 0002 · Distyra Connect provider

**Status:** Accepted.\
**Date:** 2026-11-19\
**Parent:** [ADR 0001 · Provider-independent banking intake](0001-provider-independent-banking-intake.md)

## Decision

Use Distyra Connect as the sole provider for new banking connections.
BankingConnectors reads booked transactions for supported EUR business accounts
owned by the selected operating company. An authorized account holder gives
consent at the bank. Finance reviews imported movements and decides whether to
match, post or allocate a receipt.

Banking presents banks and account actions in its configuration site. The
connector owns provider configuration, bank IDs, and the credential mode.
The bank catalogue supplies current country and institution coverage. An
account becomes available for selection after the bank authorizes access.
[Distyra terms](https://www.distyra.eu/tos) ·
[Business-bank catalogue](https://api.distyra.com/v1/connect/coverage) ·
[Country coverage](https://www.distyra.eu/connect)

## Live connections

Distyra can bill for live connections and transaction pulls under its current
terms. The connector requests the raw feed with `enrich=false`. Sandbox and
fixture accounts return synthetic data.
[Pricing](https://www.distyra.eu/pricing) ·
[Connect reference and billing rules](https://www.distyra.eu/reference/connect.md) ·
[Developer guide](https://www.distyra.eu/developers)

## Package and ERP registration

```text
Distyra Connect ──> Distyra provider wheel ──> BankingConnectors
                                            │
                                            │ normalized evidence and grant
ERP Settings ──> banking release ───────────┤
                                            ▼
                                      ERP Finance
                                       account mapping
                                       review and matching
                                       payments and ledger
```

| Boundary | Implementation |
| --- | --- |
| Provider package | The connector installs its repository-owned `providers/distyra/` package with the root dependencies. It registers `provider_key=distyra` and `adapter_key=distyra_connect_v1` in the `banking_connectors.providers` Python entry-point group. The package owns API calls, vendor response types, normalization and error translation. |
| Shared provider interface | Publish the narrow versioned `BankAdapterV1` interface and generic request/response models from `packages/provider-contracts/`. Define descriptor, start/read consent, list accounts, read a transaction page and revoke methods. The host passes scoped configuration and receives typed results. |
| BankingConnectors host | Validate interface major version and reject duplicate provider or adapter keys. Catalog discovery exposes available adapters. The host owns scope, authorization, storage, grant fencing, checkpoints, replay and claim issuance. |
| ERP Finance | Reuse the canonical bank account, source mapping, review and accounting commands. Its routes and models depend on normalized banking evidence and the ERP binding. Distyra IDs, endpoints, credentials and consent rules stay in the connector. |

ERP's simple YAML registers the BankingConnectors release once. Shared ERP
Settings enables the Finance workflow. BankingConnectors presents available
banks when the provider is configured. Finance reads saved
records when Banking cannot open a new connection. The placeholder UIDs below
are only for the registration example.

```yaml
schema_version: 1
environment_uid: "00000000-0000-4000-8000-000000000001"
connectors:
  banking:
    release_uid: "00000000-0000-4000-8000-000000000002"
    workflows:
      - finance.bank-reconciliation
```

[ERP connector registry ADR](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/engineering/architecture/adr/0002-provider-connectors-and-intake-ports.md)

## Credentials and account authorization

1. Supply a server-side Distyra Connect credential with `connect:read` and
   `connect:write`. BankingConnectors reads `DYSTRA_API_KEY` from its server
   process or a private file specified by `BANKING_PROVIDER_DISTYRA_KEY_FILE`.
   Local development can also read the Banking checkout's ignored `.env`.
   The key selects sandbox or live mode. An optional
   `BANKING_PROVIDER_DISTYRA_EXPECTED_MODE` setting requires the configured
   key to match the requested mode. The local runner can use either mode
   with local SQLite. Supply any credential from a Main Sequence Environment
   explicitly to the local process.
2. A Finance configuration operator chooses the operating company before
   selecting **Connect**. BankingConnectors verifies the operator,
   Environment, installation, and selected ERP company. The consent keeps that
   company through account selection and grant creation. BankingConnectors
   rechecks the selected bank against business account providers for the
   selected country. It persists one pending attempt and uses its request UID
   as the outbound idempotency key. Distyra's `own` connection mode requests
   access to the company's own account. The credential determines whether
   the connection is sandbox or live.
3. Use `POST /v1/connect/connections` to pin the bank before redirecting.
   The authorization attempt stores the returned `connection_id` before
   the browser opens the returned `authorization_url`. Verify the approved
   redirect origin. **Connect** opens the bank tab directly and ERP checks
   for approval automatically when the operator returns. The vendor's
   default return page works with a loopback local server. After a
   lost create response, use the saved request for recovery. If the outcome
   stays uncertain, reconcile the pending attempt in the Distyra portal
   before issuing another create request.

4. The authorized person signs in and grants consent in the bank-hosted
   flow. Verify completion through `GET /v1/connect/connections/{id}`.
   Require `active` with the saved connection ID, bank, country, holder
   type and mode. Persist `consent_expires_at`. Bank cancellation, a
   pending response or a browser redirect leaves the grant inactive.
   The 20-minute ERP deadline limits opening the bank authorization link.
   After that deadline, account selection and Finance setup can continue
   when a fresh check of the exact saved consent confirms it is still
   active and unexpired. Recovery returns no bank authorization link and
   does not create another consent.
5. Read `GET /v1/connect/connections/{id}/accounts?balances=false`. Pick
   the approved EUR account and confirm the holder and masked suffix
   against the selected company's bank details. Distyra returns
   `iban_masked`, a connection-local `account_id` and an opaque
   `account_key`. Keep masked suffixes for display and resolve ambiguous
   identities before activation. The operator explicitly selects one authorized
   account, including when the bank returns a single account or setup resumes.
   That selection saves the verified identity, reuses the existing Finance mapping
   or matches the account fingerprint within the company and currency, creating
   an account if needed. Banking opens the grant and then shows **Connected**
   under **Connections**.
6. Verify consent renewal against the same mapped account. A new consent
   returns a new connection ID and usually a new `account_id`. Accept a
   stable `account_key` across reconnects when its documented basis is
   `iban` or `bank_identifier` and the company, currency and approved
   account still agree. Require explicit remapping review for a missing
   or heuristic key or changed account. Close the old Finance generation
   before enabling the replacement. Enter a fresh local grant generation
   and preserve earlier Finance evidence.

[Connect API reference](https://www.distyra.eu/reference/connect.md) ·
[Authentication and key management](https://www.distyra.eu/reference/authentication.md)

## Storage and reconciliation

| Model | Owner and required fields |
| --- | --- |
| `ProviderCredential` | Connector-owned private MetaTable keyed by Environment, installation, company, provider and test/live mode. Store a version, active state and encrypted API key with key ID. Scope decryption to the connector workload using a key held outside the credential table. |
| `ProviderAuthorizationAttempt` | Connector-owned. Store actor, scope, request UID, bank ID, exact provider connection ID, generation, status and expiry. Record consumed status so retry and replay converge on one local result. Authorization links stay out of logs and accounting records. |
| `SourceAccount` and `SourceConnection` | Reuse the shared records. Store connection identity and account mapping under the approved grant. Keep the provider identifiers and credential reference private. Source connection tracks its generation, expiry, and original Finance fence destination. |
| `ProviderRun`, `ProviderCheckpoint`, `ProviderObservation` | Connector-owned. Store the grant generation, request UID, requested and completed coverage, run lease, status, source identity, normalized row and evidence digest. Consume each single-use continuation in memory. On interruption, retry the original window and publish observations and the checkpoint only after a complete read under the same grant fence. |
| `BankMovementSource` | Finance-owned provenance. Use the shared tagged identity with `statement_row` for files and `provider_transaction` for verified stable entries. Scope the unique identity to Environment, installation, source account and identity kind. Existing file rows backfill their digest and row locator through an additive migration. |

Historical Finance file evidence keeps its `statement_uid`,
`statement_sha256` and `row_locator`. API pulls stage evidence for Finance
review using Finance's existing source provenance and atomic commands.

- Fetch `GET /v1/connect/connections/{id}/transactions` for the approved
  `account_id`, with `enrich=false` and an explicit date range. Use
  `resumable=true` when the selected window needs it and follow the single-use
  continuation immediately. Advance the checkpoint only after a complete,
  non-truncated read. Split incomplete windows into smaller dates.
  Overlap subsequent windows to cover late bookings and boundary repeats.
  Respect `Connect-Fetch-Remaining`, `429` and the documented four
  unattended fetches per UTC day, shared with live balance reads.
- Parse JSON amounts as Decimal. Require explicit `BOOK`, a booking date,
  known direction and the expected currency for normal booked evidence.
  Carry `value_date`, structured reference and remittance separately.
  Keep missing or pending status and unknown direction in review diagnostics.
  Finance alone decides whether an eligible booking can record a payment.
- Scope a stable source identity to the approved account and the bank
  entry reference. Require `id_source=entry_reference` and verify stability
  over repeated reads before relying on it. Keep an independent evidence
  digest. A changed payload on the same identity opens a correction review.
  Rows without a stable ID stay in review without automatic duplicate
  merging. Date, amount and remittance can flag a candidate. Finance resolves
  file/API overlaps explicitly so two similar bookings can remain distinct.
- On disconnect, persist `closing` and stop new reads and claims. Close the
  original Finance fence and retain a durable retry until it acknowledges.
  Use idempotent `DELETE /v1/connect/connections/{id}` to revoke the exact
  upstream consent and persist that outcome separately. Report upstream
  revocation pending when it needs retry. Review claims from a closed
  generation cannot commit. Existing Finance records remain available.

[Connect account, transaction and revocation contracts](https://www.distyra.eu/reference/connect.md)

## Verification

Use a private, ready MetaTables SQLite DataSource. Verify local mode,
`dialect=sqlite`, runtime readiness and the exact DataSource UID before
migration or any write. Run the ERP frontend, shared ERP API and
BankingConnectors API on loopback with disposable Finance fixtures. The protocol
fixture uses a sandbox credential and exercises consent cancellation, account
selection, expiry, incomplete pulls, rate limits, duplicate review and replay.
Verify Finance posting balances and that the disconnect fence rejects stale
claims after restart. A vendor sandbox key exercises the same consent and
account APIs with synthetic data.

### Previous local verification

A private MetaTables SQLite run with the loopback protocol fixture exercised
consent, explicit account mapping, bounded sync and Finance review. Finance
allocated a synthetic €7.10 receipt to the outstanding invoice and wrote
balanced postings. Linking the €120.00 overlap with historical file evidence
kept the existing payment. Repeated previews and requests did not create
a new payment. The browser resumed an authorization
after reload and confirmed an already-recorded booking after reconnect.
The API test forced an upstream revocation failure, verified that stale
claims were fenced, restarted BankingConnectors, then completed revocation
on retry.

### Read-only verification against Distyra

On 19 November 2026, the installed adapter used the Main Sequence
`DYSTRA_API_KEY` in memory to call the official Connect API. Business
catalogue requests returned HTTP 200 and parsed 53 Austrian, 1,086 German
and 37 Dutch bank choices. A filtered connection-list request returned HTTP
200 and an empty page for a fresh test reference. This verification covered
bank discovery and connection listing.
