import { randomBytes, randomUUID } from "node:crypto";

export const development = {
    label: "BankingConnectors",
    portSetting: "ERP_LOCAL_BANKING_PORT",
    defaultPort: 38793,
    entrypoint: ["api.app.main:create_local_app", "--factory"],
    migration: ["-c", "import os; from metatables import configure_local_client, upgrade_application; from src.banking_connectors.runtime import require_local; configure_local_client(); source = os.environ['BANKING_METATABLES_SOURCE_UID']; require_local(source); result = upgrade_application('src.banking_connectors.migrations:migration'); assert result['data_source_uid'] == source"],
    tokenSetting: "ERP_BANKING_LOCAL_TOKEN",
  sitePort: 38796,
};

const key = () => randomBytes(32).toString("base64url");

export function createCredentials() {
  return {
    ERP_BANKING_ERP_RELEASE_UID: randomUUID(),
    ERP_BANKING_ERP_WORKLOAD_UID: randomUUID(),
    ERP_BANKING_LOCAL_TOKEN: key(),
    BANKING_CLAIM_KEY: key(),
    // The ERP launcher restores existing credentials by name. Older installs can adopt their saved accounts.
    BANKING_ACCOUNT_KEY: "",
  };
}

export function environment({ credentials, apiOrigin, dataSourceUid }) {
  const { BANKING_CLAIM_KEY, BANKING_ACCOUNT_KEY, ...shared } = credentials;
  return { api: shared, connector: { ...shared, BANKING_CLAIM_KEY, ...(BANKING_ACCOUNT_KEY && { BANKING_ACCOUNT_KEY }), BANKING_METATABLES_SOURCE_UID: dataSourceUid, ERP_BANKING_ERP_LOCAL_ORIGIN: apiOrigin } };
}
