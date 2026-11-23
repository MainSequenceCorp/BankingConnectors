# BankingConnectors

BankingConnectors parses statement files and issues scoped evidence for the
ERP Finance bank reconciliation workflow. Finance owns the bank account mapping,
matching, payments, allocations and ledger. See the
[provider-independent banking ADR](docs/adr/0001-provider-independent-banking-intake.md).

## Configuration site

In ERP, open **Settings → Connectors → Banking → Configure**. ERP opens a modal containing the Vite site built from this repository. The site uses its own FastAPI release and receives its delegated credential directly from Command Center. Closing the modal returns to ERP.

Build the site at the repository root with `npm ci` and `npm run build`. The ERP local launcher starts both the site and its API. In local development the site's Vite proxy forwards `/api/connector/` to its own FastAPI at `http://127.0.0.1:38793`. The setup instructions below apply to that API.

## Local pilot

Run `uv sync --locked` in the workbench checkout. Use a ready MetaTables local
SQLite runtime with the expected DataSource and a signed-in Main Sequence SDK.
Configure the following variables in the local process environment.

| Setting | Local value |
| --- | --- |
| `BANKING_METATABLES_SOURCE_UID` | Verified local DataSource for connector staging. |
| `ERP_USER_PREFERENCES_LOCAL_SCOPE_UID` | Match the ERP registry Environment UID. |
| `ERP_BANKING_ERP_RELEASE_UID`, `ERP_BANKING_ERP_WORKLOAD_UID` | Identity for the Finance claim destination. Use fixture IDs for an isolated run. |
| `ERP_BANKING_ERP_LOCAL_ORIGIN` | Loopback origin of the ERP API. |
| `ERP_BANKING_LOCAL_TOKEN` | Random peer token of at least 32 characters, supplied to the ERP API target for this release. |
| `BANKING_CLAIM_KEY`, `BANKING_ACCOUNT_KEY` | Two independent, persistent base64url-encoded 32-byte keys for this local scope. |

Apply the connector schema and start the API from the repository root.

```bash
uv run python -c 'import os; from metatables import configure_local_client, upgrade_application; from src.banking_connectors.runtime import require_local; configure_local_client(); require_local(os.environ["BANKING_METATABLES_SOURCE_UID"]); upgrade_application("src.banking_connectors.migrations:migration")'
uv run uvicorn api.app.main:create_local_app --factory --host 127.0.0.1 --port 38793
```

The ERP local launcher registers the Banking configuration site in the local
catalog. Turn it on in **Settings → Connectors**.
In **Banking → Configure**, choose the operating company for each new account.
ERP lists active companies from Business Directory. An empty directory leaves
Banking available and disables account creation until a company exists.
Run `uv run python -m src.banking_connectors.purge_local` to clear a batch of
up to 100 expired imports. The command retains the import identity and digest.

## ERP deployment registration

The local `jobs/register_connector.py` publishes the verified Banking configuration site after this repository's API and site deploy. Existing keys, releases and migration providers belong to this repository. The [connector authoring guide](https://github.com/MainSequenceCorp/ERPConnectorBase/blob/main/docs/build-a-connector.md) documents the shared registration protocol and package build. See [provider setup](docs/setup.md) for account configuration.

## Erste JSON pilot profile

The [synthetic JSON fixture](tests/fixtures/erste-george-json-v1.synthetic.json)
documents `erste_george_json_v1`. A UTF-8 JSON object has a `transactions` array
and an optional `accountIban`. If the account identifier is omitted, the operator
must confirm the source account. The limit is 10 MiB and 10,000 bookings.

| Field | Interpretation |
| --- | --- |
| `bookingDate`, `valueDate` | ISO dates. Booked rows require `bookingDate`. |
| `amount`, `currency` | Signed decimal and three-letter currency. Positive is an incoming receipt. |
| `status` | `booked` by default. `pending` rows can only be previewed. |
| `creditorReference`, `endToEndReference`, `remittanceInformation` | Optional evidence for matching. |
| `counterpartyName`, `counterpartyIban` | Optional counterparty evidence. The identifier is stored as a keyed fingerprint. |
| `correction` | Optional `reversal` or `correction` flag for manual review. |
| `bulkSummary` | Summary rows are rejected. Export individual bookings. |

George Business allows operators to choose export fields. Confirm the mapping
against an approved redacted export before using the adapter for real statements.
The reference CSV adapter uses the same row fields as column names and requires
an `accountIban` column for every row belonging to one source account.

## Optional Distyra sandbox

The provider wheel and its public interface build independently. With the base
environment prepared, install both wheels locally.

```bash
wheel_dir=$(mktemp -d)
uv build packages/provider-contracts --wheel --out-dir "$wheel_dir"
uv build providers/distyra --wheel --out-dir "$wheel_dir"
uv pip install --python .venv/bin/python --no-deps "$wheel_dir"/*.whl
```

Apply revision `0002` through the connector migration command above after
verifying the local MetaTables DataSource. The ERP API applies Finance revision
`0004` through its existing migration provider.

The connector uses `DYSTRA_API_KEY` as its credential name. To run locally
against the sandbox, supply a Distyra Connect test key under that name in the
process environment or the ignored local `.env`. For isolated test runners,
`BANKING_PROVIDER_DISTYRA_SANDBOX_KEY_FILE` can point to a private file containing
the key. The local connector validates the
`sk_test_` prefix and encrypts the key on the first operator request.
Scope it to `connect:read` and `connect:write`. File-only use is available
without the optional provider wheel or sandbox configuration.

The sandbox uses Distyra's API origin. Configure
`BANKING_PROVIDER_DISTYRA_AUTH_HOSTS` only if the documented sandbox authorization
host differs from the default allowlist. `BANKING_PROVIDER_DISTYRA_FIXTURE_ORIGIN`
selects an operator-configured loopback protocol fixture and should be unset
for the real sandbox. The local API rejects live keys. Hosted provider activation
is outside this pilot.

In **Finance → Bank reconciliation**, start a sandbox connection, complete the
simulated bank consent in the second tab and choose **Check connection**.
Select the approved synthetic account and explicitly map it to an existing
Finance account. Pull a dated range, review the synced rows, post a synthetic
receipt and verify the invoice allocation. Finish with **Disconnect bank
account**. The connector returns to the previously registered Finance release
to fence stale claims before revoking upstream consent.

The automated protocol-fixture flow uses the ERP API's existing private local
pilot test with `ERP_BANKING_CONNECTOR_PROJECT` set to this checkout and
`ERP_BANKING_PROVIDER_FIXTURE=1`. Its account and bank fixtures are disposable.
The real vendor sandbox verification uses the test key and its simulated consent
instead of the local protocol fixture.

[Distyra module ADR](docs/adr/0002-distyra-connect-provider.md)
