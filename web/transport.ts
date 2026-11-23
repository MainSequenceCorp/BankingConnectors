import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";
import { connectorRequest } from "@dev-mainsequence/erp-connector-base/transport";

export type ConnectorRequest = <T>(path: string, data?: object, signal?: AbortSignal) => Promise<T>;

export class BankingRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export function requestFrom(client: StaticSiteIframeClient) {
  return connectorRequest(client, import.meta.env.VITE_CONNECTOR_FASTAPI_RELEASE_UID, import.meta.env.DEV);
}
