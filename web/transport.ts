import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";
import { connectorRequest } from "@dev-mainsequence/erp-connector-base/transport";

export type ConnectorRequest = <T>(path: string, data?: object, signal?: AbortSignal) => Promise<T>;

export class BankingRequestError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
    readonly authorizationRejected = false,
  ) {
    super(message);
  }
}

const startupReads = new Set(["/api/connector/v1/configuration/", "/api/connector/v1/connections/"]);
const startupRetry = { maxAttempts: 5, baseDelayMs: 3000, maxDelayMs: 8000 };

export function requestFrom(client: StaticSiteIframeClient) {
  const resourceReleaseUid = import.meta.env.VITE_CONNECTOR_FASTAPI_RELEASE_UID;
  const development = import.meta.env.DEV;
  const request = connectorRequest(client, resourceReleaseUid, development);
  if (development && window.parent === window.top) return request;

  return (path: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    if (method.toUpperCase() === "GET" && startupReads.has(path.split("?", 1)[0])) {
      return client.fetchFastApi({ resourceReleaseUid, path, retry: startupRetry }, init);
    }
    return request(path, init);
  };
}

export async function openBankPage(client: StaticSiteIframeClient, url: string, signal: AbortSignal) {
    const response = await client.sendPlatformRequest(new Request(
        new URL("/api/v1/command-center/embedded-static-sites/open-external/", window.location.origin),
        {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url }),
            signal,
        },
    ));
    return response.status === 204;
}
