# BankingConnectors

BankingConnectors connects business bank accounts through Distyra and issues
scoped evidence for ERP Finance bank reconciliation. Finance owns bank account
mapping, matching, payments, allocations and the ledger. See the
[provider-independent banking ADR](docs/adr/0001-provider-independent-banking-intake.md).

## Connector development

For connector development, run `uv run --locked erp-connector-base copy-skills --path .` after updating the Base dependency. Project agents use the [connector-building skill](.agents/skills/erp_connector_base/build-erp-connectors/SKILL.md) and its bundled references.

## Configuration site

In ERP, open **Settings → Connectors → Banking → Configure**. ERP opens a modal containing the Vite site built from this repository. The site uses its own FastAPI release and receives its delegated credential directly from Command Center. Closing the modal returns to ERP.

Banking forwards the verified person to ERP for interactive Finance operations.
Its deployment workflow enables requester delegation, and ERP applies the
person's Finance permissions through Banking's registered API identity.

**Find your bank** lists banks available to connect in the current environment.
Accounts and bookings already recorded with Finance continue to be available
there. See the [setup guide](docs/setup.md).

Build the site at the repository root with `npm ci` and `npm run build`. The ERP local launcher starts both the site and its API. In local development the site's Vite proxy forwards `/api/connector/` to its own FastAPI at `http://127.0.0.1:38793`. The setup instructions below apply to that API.

## Local development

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
| `BANKING_CLAIM_KEY` | Persistent base64url-encoded 32-byte secret for Banking. |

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

Banking's deployment workflow runs its registration Job after the site deploys. The Job reports the release, revision and origin. ERP writes the Banking catalog row under the authenticated workload's branch.

The hosted Banking API resolves the active MetaTables DataSource and the ERP release in its Environment. The API reads the provider credential `DYSTRA_API_KEY` and one Banking-owned secret, `BANKING_CLAIM_KEY`. Preserve the claim key across deployments to keep existing consents and private transaction evidence usable. Accounts match on the identifier supplied by the provider, within the installation, provider, mode, bank and currency. Older local installations reuse their existing matching key when upgrading historical records. The scheduled Job calls the Banking API with its workload identity. The Job uses the platform's current-run startup endpoint to verify its run. Cron supplies `--sync` to process due accounts. The deployment runs the same Job without arguments to verify access to the API and storage, without requesting bank data.

Every push to `main` starts the Production deployment. Push from a personal GitHub account linked to Main Sequence. The platform uses that identity to authorize the API’s declared access to the ERP and MetaTables branches and its two secrets. Verify that the workflow for the pushed commit completes ERP registration and the sync check.

The local `jobs/register_connector.py` publishes the verified Banking configuration site after this repository's API and site deploy. Existing keys, releases and migration providers belong to this repository. The [connector authoring guide](https://github.com/MainSequenceCorp/ERPConnectorBase/blob/main/docs/build-a-connector.md) documents the shared registration protocol and package build. See [provider setup](docs/setup.md) for account configuration.

## Bank connection setup

The connector installs the Distyra provider and its shared interface with
`uv sync --locked` from this checkout.

Apply Banking migrations through revision `0007` with the connector migration command above after
verifying the local MetaTables DataSource. Finance uses its existing migration provider. Vendor reconciliation requires the
`erp.finance.bank-charges@v1` contract from [ERP API #7](https://github.com/MainSequenceCorp/MainSequenceERPAPI/issues/7).

Give the Banking API a Distyra Connect credential with `connect:read` and
`connect:write`. Set `DYSTRA_API_KEY` in the server process or point
`BANKING_PROVIDER_DISTYRA_KEY_FILE` at a private file readable by that process.
The signed-in local runner can also resolve an existing Main Sequence secret
by setting `BANKING_PROVIDER_DISTYRA_PLATFORM_SECRET_UID` in the ERP launcher's
ignored `.local/erp/dev-stack.env`. Banking checks the secret's name and
Environment using its verified checkout context and keeps the value in memory.
For local development, the Banking checkout also reads `DYSTRA_API_KEY` from
its ignored `.env`. A Main Sequence Environment secret is available to a
local Banking process only if explicitly supplied to that process.

Test keys with the `sk_test_` prefix select sandbox mode and live keys with the
`sk_` prefix select live mode. Set
`BANKING_PROVIDER_DISTYRA_EXPECTED_MODE` to `sandbox` or `live` to require a
specific mode. Existing `BANKING_PROVIDER_DISTYRA_SANDBOX_KEY_FILE` settings
can still supply sandbox keys. Restart the Banking API after changing its
credential configuration. Local ERP and MetaTables can use local SQLite in
either mode.

Use `BANKING_PROVIDER_DISTYRA_FIXTURE_ORIGIN` only for automated tests with a
sandbox key and a loopback protocol fixture. Configure
`BANKING_PROVIDER_DISTYRA_AUTH_HOSTS` if a documented authorization host needs
to be added to the allowlist. See the [setup guide](docs/setup.md) for the
account-holder authorization steps.

Production builds third-party wheels from the root `requirements.txt` before the repository source is available. The API and Jobs load the three private Python wheels from `vendor/` in the source layer. Regenerate the requirements with the command in its header and rebuild the corresponding vendored wheel when a private package changes.

The automated Finance test uses isolated SQLite and the loopback protocol
fixture. Set `ERP_BANKING_CONNECTOR_PROJECT` to this checkout when running it
from the ERP API checkout.

[Distyra module ADR](docs/adr/0002-distyra-connect-provider.md) · [Scheduled bank transaction sync ADR](docs/adr/0003-scheduled-bank-transaction-sync.md)

## Verify vendor reconciliation locally

From this checkout, run the local Finance integration fixture using the Finance
checkout's Python environment. This reuses its verified MetaTables SQLite
catalog, applies both repositories' migrations, and starts loopback ERP,
Banking, and Distyra fixture processes. Install the Banking site dependencies
and make Playwright and Chromium available to Node before running it.

```sh
/path/to/MainSequenceERPAPI/.venv/bin/python tests/run_reconciliation_local.py /path/to/MainSequenceERPAPI
```

The default case registers a €24 charge before the corresponding bill exists,
recovers lost Finance responses, and allocates the full charge to that bill.
Pass `--scenario split` to exercise partial allocation, stale bills, and
settlement across two bills. Both cases verify the completed queue on a touch
viewport and confirm that closing the grant stops further actions.
