# ADR 0002 · Distyra Connect provider

**Status:** Accepted for the local pilot. Implemented for local sandbox testing. Vendor sandbox and Erste consent pending.\
**Date:** 2026-11-19\
**Parent:** [ADR 0001 · Provider-independent banking intake](0001-provider-independent-banking-intake.md)

## Decision

Use Distyra Connect as the first live account-information provider in
BankingConnectors. The pilot reads booked transactions for one approved EUR
business current account owned by Main Sequence GmbH at Erste Bank Austria.
An authorized account holder gives consent at the bank. Finance reviews the
imported movements and owns the decision to match, post or allocate any
receipt. This decision covers a local pilot and its verification. Customer
onboarding, payment initiation and hosted rollout are outside the pilot.

Distyra provides the API and uses Enable Banking for consented PSD2
account information. Its business catalogue on 19 November 2026 listed
2,700 banks across 29 countries. The Austrian Erste entry is
`bnk_vmsogfv9jj`. The catalogue establishes bank-level support.
The exact George Business account and its returned transaction fields
still require a real consent test. Czechia, the UK and Switzerland are
outside the published footprint.
[Distyra terms](https://www.distyra.eu/tos) ·
[Business-bank catalogue](https://api.distyra.com/v1/connect/coverage) ·
[Country coverage](https://www.distyra.eu/connect)

## Pricing and pilot budget

| Item | Published Connect price or billing rule |
| --- | --- |
| First connection | The organization's first live connection is free for its first month. |
| Pay as you go | €5 per live bank connection per month, excluding VAT, with zero setup or platform fee and no minimum commitment. One connection is one consent with one bank and may cover several accounts. Budget €5/month after the free month for the pilot. Ten paid connections are €50/month before VAT. |
| Billing and renewal | Distyra charges part at the start of a paid connection month and the balance on the first transaction pull of that month. Replacement consent can inherit a paid month only when it meets Distyra's eligibility rules. For a consent we revoke, the month already started remains payable. |
| Enrichment | Fetch the raw feed with `enrich=false` and disable automatic enrichment for the pilot. Enrichment and underwriting have separate usage charges. |
| Committed pricing | The published committed option starts at a €300 monthly minimum. Use pay-as-you-go for the pilot. |

The live test can create a billable connection if the first-connection
allowance has already been used. The company owner approves the account
and prepaid budget before live consent. Sandbox and fixture testing use
synthetic data.
[Pricing](https://www.distyra.eu/pricing) ·
[Connect reference and billing rules](https://www.distyra.eu/reference/connect.md) ·
[Developer guide](https://www.distyra.eu/developers)

## Package and ERP registration

```text
Distyra Connect ──> Distyra provider wheel ──> BankingConnectors
                                            │
George JSON / reference CSV ────────────────┤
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
| Provider package | Add `providers/distyra/` with its own `pyproject.toml`, version, fixtures and tests. Build the optional `banking-provider-distyra` wheel. Register `provider_key=distyra` and `adapter_key=distyra_connect_v1` in the `banking_connectors.providers` Python entry-point group. The package owns API calls, vendor response types, normalization and error translation. |
| Shared provider interface | Publish the narrow versioned `BankAdapterV1` interface and generic request/response models from `packages/provider-contracts/`. Define descriptor, start/read consent, list accounts, read a transaction page and revoke methods. The host passes scoped configuration and receives typed results. |
| BankingConnectors host | Load reviewed pinned wheels, validate interface major version and reject duplicate provider or adapter keys. Catalog discovery exposes only available adapters. The host owns scope, authorization, storage, grant fencing, checkpoints, replay and claim issuance. The existing file adapters run through the same service. |
| ERP Finance | Reuse the canonical bank account, source mapping, review and accounting commands. Its routes and models depend on normalized banking evidence and the ERP binding. Distyra IDs, endpoints, credentials and consent rules stay in the connector. |

ERP's simple YAML registers the BankingConnectors release once. Shared ERP
Settings enables the Finance workflow. BankingConnectors presents the available
sources, including Distyra only when its wheel is installed and configured.
Without an installed wheel, the file pilot and Finance start normally. The
placeholder UIDs below are only for the registration example.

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

## Connect our Erste business account

1. The company owner configures `DYSTRA_API_KEY` with scopes
   `connect:read` and `connect:write`. The write scope opens and ends
   consent. Only BankingConnectors reads the credential. Distyra determines
   the mode from the key. The local sandbox runner requires a test key
   with the `sk_test_` prefix. The existing Main Sequence Production secret
   holds the live credential.
2. A Finance configuration operator chooses the operating company before
   selecting **Connect bank account**. BankingConnectors verifies the operator,
   Environment, installation, and selected ERP company. The consent keeps that
   company through account selection and grant creation. Recheck the Distyra bank list with
   `GET /v1/connect/aspsps?country=AT&psu_type=business` and select the
   approved bank by ID. Persist one pending attempt and use a persisted
   request UID as the outbound idempotency key. The API origin is
   `https://api.distyra.com`.
3. Use `POST /v1/connect/connections` to pin the bank before redirecting.
   The authorization attempt stores the returned `connection_id` before
   the browser opens the returned `authorization_url`. Verify the approved
   redirect origin. For the local pilot use the vendor's default return page
   and an operator-triggered **Check connection** in ERP. This works with
   a loopback local server and needs no public callback or webhook. After a
   lost create response, use the saved request for recovery. If the outcome
   stays uncertain, reconcile the pending attempt in the Distyra portal
   before issuing another create request.

   ```json
   {
     "country": "AT",
     "bank_id": "bnk_vmsogfv9jj",
     "psu_type": "business",
     "mode": "own"
   }
   ```

4. The authorized person signs in and grants consent in the bank-hosted
   flow. Verify completion through `GET /v1/connect/connections/{id}`.
   Require `active` with the saved connection ID, bank, country, holder
   type and mode. Persist `consent_expires_at`. Bank cancellation, a
   pending response or a browser redirect leaves the grant inactive.
5. Read `GET /v1/connect/connections/{id}/accounts?balances=false`. Pick
   the approved EUR current account and confirm the holder and masked
   suffix against the known account in George Business. Distyra returns
   `iban_masked`, a connection-local `account_id` and an opaque
   `account_key`. Use the existing explicit Finance mapping to select the
   canonical account already used for file imports. Require the operator
   to resolve any ambiguous or duplicated account identity before
   activation. A masked suffix alone provides insufficient evidence for
   automatic mapping. Persist the approved identity, open the Finance
   grant fence, then permit sync for just that account.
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

The file pilot's current Finance `Evidence` requires `statement_uid`,
`statement_sha256` and `row_locator`. Add negotiated support for API
source identity and preserve the existing file envelope through the
migration. Reuse Finance's review, source provenance and atomic commands.
API pulls only stage evidence for review.

- Fetch `GET /v1/connect/connections/{id}/transactions` for the approved
  `account_id`, with `enrich=false`. Start with explicit dates covering
  the pilot period and an existing known receipt. Use `resumable=true`
  when the selected window needs it and follow the single-use continuation
  immediately. Advance the checkpoint only after a complete,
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

## Local verification and acceptance

Use a private, ready MetaTables SQLite DataSource. Verify local mode,
`dialect=sqlite`, runtime readiness and the exact DataSource UID before
migration or any write. Run the ERP frontend, shared ERP API and
BankingConnectors API on loopback. Extend the existing
`tests/erp/finance/test_banking_pilot_live.py` harness with the Distyra provider
profile. Publish the simple YAML against the loopback release, activate
the workflow through Settings, and use disposable Finance fixtures.

| Stage | Run | Acceptance evidence |
| --- | --- | --- |
| Protocol fixture | Run the full host and Finance flow against synthetic Distyra responses. Exercise consent cancellation, one selected account among several, connection expiry, an incomplete pull, `429`, repeat reads, an unstable ID, and an API/file overlap. | One posted receipt after explicit review, balanced ledger, correct invoice allocation, and no second payment on replay. Verify no checkpoint advancement on an incomplete run. Verify stale claims fail after disconnect and an upstream revoke retry survives restart. |
| Distyra sandbox | Configure a sandbox key from the authorized organization's portal. Discover a supported sandbox bank/account from the sandbox catalogue or portal, complete the simulated consent and read a synthetic statement using the real service. Keep the ERP and MetaTables local. | Prove the real create, status, account and transaction contracts, verify the approved account filter, and revoke the test connection. Record the result using masked details and synthetic amounts. |
| Erste live read from local runner | Once separately authorized, use the live key and the approved Erste account via the bank-hosted consent route. Pull one bounded window containing an existing booked receipt. Compare its booking date, sign, currency, reference and amount with George Business, then re-read the overlap. Exercise the ERP reconciliation screens with a corresponding fixture, and end the pilot consent. | Confirm this exact bank product exposes usable booked transactions. Record only redacted field coverage, stable ID behavior, account mapping, quota and revocation. Use synthetic evidence for ledger posting and allocation tests. |

- [x] **D01 · Package.** Build the independent provider wheel and add the shared
  adapter interface, discovery, and compatibility checks. Prove the file pilot
  passes with the wheel both present and absent.
- [x] **D02 · Connect.** Add private credential and attempt storage. Implement
  bank discovery, authorization, verified account selection, expiry and renewal.
  Verify sandbox and live key separation.
- [x] **D03 · Sync.** Implement the bounded, restartable transaction reader.
  Verify complete coverage, exact-decimal normalization, status handling,
  stable and unstable identities, and safe retries.
- [x] **D04 · Finance.** Add the provider-independent evidence identity and
  migration. Verify explicit source mapping, multi-format duplicate review,
  atomic receipt and allocation, and disconnect fencing on private SQLite.
- [ ] **D05 · Verify the target.** Pass the Distyra sandbox from the local runner.
  Record bank consent, mapped account and field coverage from the separately
  authorized Erste read. Close the consent and record the redacted results
  before any rollout decision.

### Local pilot results

The ERP ran against a verified private MetaTables SQLite DataSource. The
file-only browser pilot passed in a Python environment with neither optional
wheel installed. A second run built and installed both wheels and published the
same BankingConnectors workflow through the simple ERP registry. It exercised
consent, explicit Finance account mapping, bounded transaction sync and review
against the loopback protocol fixture. Finance allocated a synthetic €7.10
receipt to the outstanding invoice and wrote balanced postings. Linking the
€120.00 file/API overlap kept the existing payment. Repeated previews and
requests did not create a new payment. The browser resumed an authorization
after reload and confirmed an already-recorded booking after reconnect.
The API test forced an upstream revocation failure, verified that stale
claims were fenced, restarted BankingConnectors, then completed revocation
on retry.

Disconnect fences the original Finance release even when the optional wheel is
missing. A pending upstream revocation can retry once the wheel is available.
The Main Sequence Production secret `DYSTRA_API_KEY` is live. The vendor
sandbox step requires a Distyra Connect test key. No live bank
consent or deployment was performed.

### Read-only verification against Distyra

On 19 November 2026, the installed adapter used the Main Sequence
`DYSTRA_API_KEY` in memory to call the official Connect API. Business
catalogue requests returned HTTP 200 and parsed 53 Austrian, 1,086 German
and 37 Dutch bank choices. The Austrian catalogue included the expected
Erste bank ID. A filtered connection-list request also returned HTTP 200
and an empty page for a fresh test reference. The test sent only GET
requests. Consent, account retrieval and transaction sync remain open
for vendor sandbox verification.
