# ADR 0001 · Provider-independent banking intake for ERP Finance

**Status** Proposed

**Date** 18 November 2026

## Context and decision

Finance needs evidence of booked bank movements to reconcile invoices and
recorded payments. The first pilot uses Main Sequence GmbH's own Erste
account. The same ERP workflow must later accept other banks through direct
APIs, statement files, or account-information providers.

Build one Python BankingConnectors service with a versioned, provider-independent
contract for bank transaction evidence. Keep each file parser and API client
behind the same adapter interface. The Erste helper is a pilot adapter in this
repository. It can run against operator-exported George Business statements
before the service has any live banking authorization. Invoice management
works with the connector absent, disabled, or temporarily unavailable.
Payment initiation is outside this decision.

## Ownership and Main Sequence binding

| Owner | Responsibilities |
| --- | --- |
| BankingConnectors | Parse files, discover authorized accounts, manage provider consent and credentials, fetch bounded pages, normalize transactions, preserve source provenance, and issue scoped review evidence. |
| ERP Finance | Own the operating-company bank-account registry, source-account mappings, payer identity resolution, durable movement identities, duplicate review, invoice matching, recorded payments, allocations, reversals, and the accounting audit. |
| Shared ERP Settings | Discover the approved BankingConnectors installation, enable the optional Finance capability, and present connection and account-mapping status to authorized users. |

Use ERP ADR 0002's connector and intake boundaries. Expose a capability such
as `banking.transactions` under `erp.connector@v1`, with typed schemas for
account discovery where supported, preview, and Finance intake under `erp.intake@v1`. Finance resolves the exact
approved BankingConnectors release from server configuration for its
Organization Environment. Settings controls whether the installed binding may be used.
Bank or provider choices select adapter-owned configuration for a connection.
ERP's build requires neither a release UID nor a provider SDK.

A company banking administrator authorizes or selects business accounts.
Finance reviewers need the existing Finance permissions for the specific action
and company. An account mapping is an explicit, versioned Finance decision.
A bank account holder name, IBAN, or consent alone cannot grant Finance access.
Support multiple accounts and providers with separate scopes. Distinguish
unprovisioned, disabled, authorized, disconnected and unavailable states.

The connector owns a private MetaTables namespace, migration provider, and
encrypted provider credentials. Keep encryption key material separate
from provider values. Return masked identifiers and connection status to
Settings. Keep credentials, unredacted statements, and raw bank payloads out
of ordinary logs and browser responses. Limit access to any retained raw
evidence and apply an explicit retention policy. A future API release and
migration Job belong to this CodeRepository's exact Environment branch
and require approval after isolated local verification.

## Adapter and transaction contract

An adapter declares its capabilities and implements bounded transaction reads.
A file adapter reads a validated file for an explicitly selected account. An
API adapter can additionally discover authorized accounts and use its own
authorization and cursor handling. Attest the source account, adapter and
installation in either lane. Use opaque cursors and typed actionable outcomes
for invalid files, expired authorization, temporary failures, and partial
coverage. Advance a sync checkpoint only after the corresponding evidence is
durably accepted. Use bounded overlap and deliberate backfill to recover late
bookings and retries. Keep provider pagination tokens inside the connector.

Normalize each entry to a scoped source account and provider identifiers if
available, booking and value dates where supplied, signed Decimal amount as
a string, currency, booked or pending state, and available counterparty and
remittance fields. Keep structured payment references separate from free-text
remittance and preserve source provenance. State corrections, reversals and
missing fields explicitly. Pending records can inform review. Booked evidence
is required to record settlement. Unsupported currencies stay in review until
Finance supports them.

Finance gives each accepted movement a stable internal UUID. Scope a stable
upstream transaction ID by adapter, installation, and source account. A file
digest plus a stable row locator makes re-importing the exact file idempotent.
For overlapping exports and provider migrations, use account, dates, signed
amount, currency and reference as duplicate candidates. Two legitimate
movements can share these fields, so require review for ambiguous cases.
Preserve source aliases on the same Finance movement when a reviewer confirms
a cross-provider match. Store enough evidence to trace the match to either
source and to distinguish a bank correction from a duplicate delivery.

## Reconciliation and write safety

Resolve the mapped operating company and payer using known bank-account
aliases, structured references and invoice identifiers. Treat names and
free-text similarities as evidence for review. Return candidate invoices
with their current versions and outstanding amounts. Support full, partial
and combined payments, unmatched credits, overpayments, refunds and
reversals. Show the exact allocation and leave any unmatched remainder
unallocated. A name, amount, or date alone cannot authorize a posting.

Require an explicit reviewed decision for posting or allocating in the pilot.
Scope consent and review evidence to the verified actor, Environment, account,
installation, Finance release, operation, exact reviewed entries, and grant
generation. Finance rechecks account mapping, invoice versions and balances,
actor permissions, policy, duplicate identity and grant at commit. Use Finance
owner-authored transaction plans so source uniqueness, recorded payment,
allocation, ledger and audit commit together. If a first implementation
needs separate stages, give each its own review and replay boundary. Reuse
the existing Finance posting and reversal rules. Read saved state after an
uncertain request before retrying. [Finance API ADR](https://github.com/MainSequenceCorp/MainSequenceCRMAPI/blob/main/engineering/finance/adr/0001-finance-api.md)

Revoking a live grant stops new reads and closes its Finance write fence for
that generation. Finance validates the fence in the governed transaction on
the same DataSource as its writes. Persist closure until Finance acknowledges
it before reporting completion. Previously accepted Finance history remains
available. Reauthorization cannot resume an old review or alias a different
account automatically.

## Sequence and acceptance

1. Define the normalized schema and conformance fixtures. Build the optional
   Erste pilot helper for a confirmed George Business CSV or JSON layout.
   Start with synthetic or redacted fixtures. Inspect the authorized account's
   actual export fields, separators, and bulk-order detail before using it as
   pilot evidence. [George Business export guide](https://www.sparkasse.at/en/george-help/george-business/transactions-and-search/print-and-export/print---export-search-results)
2. Verify independent BankingConnectors, ERP Settings and Finance processes
   on ready private MetaTables SQLite. Exercise exact-file replay, overlapping
   statements, legitimate identical movements, stale reviews, partial and
   combined payments, unmatched funds, reversals, and failed transaction
   rollback. Check explicit audit links and invoice balances. Verify that
   Finance still invoices normally with BankingConnectors absent or disabled.
3. Add a second adapter with a different fixture format or provider sandbox.
   Run the same contract suite. Demonstrate switching or overlapping adapters
   on the same confirmed account without creating duplicate movements or
   changing invoice matching code.
4. Evaluate accounts-only synchronization for the same account once the
   file pilot is proven. Candidates from the discussion are Enable Banking,
   finAPI, or an approved direct bank API. Check real account coverage,
   consent renewal, available history, customer-account terms and economics
   before provider selection or rollout. Customer onboarding is a separate
   decision from the own-account pilot. [Enable Banking account information](https://enablebanking.com/accounts-api/) · [finAPI Access documentation](https://documentation.finapi.io/access)
