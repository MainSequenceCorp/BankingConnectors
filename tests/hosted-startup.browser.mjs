// Build with VITE_COMMAND_CENTER_ORIGIN=http://127.0.0.1:41030 and the release UID below.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import {
  buildStaticSiteFastApiCredentialErrorMessage,
  buildStaticSiteFastApiCredentialResponseMessage,
  buildStaticSiteIframeInitializeMessage,
} from "@dev-mainsequence/command-center-sdk/embed";

const [, , dist] = process.argv;
assert.ok(dist, "Pass the built Banking site directory.");
const { chromium } = createRequire(import.meta.url)("playwright");
const host = "http://127.0.0.1:41030";
const erp = "http://127.0.0.1:41031";
const site = "http://127.0.0.1:41032";
const channel = "mainsequence.connector";
const resourceReleaseUid = "00000000-0000-4000-8000-000000000012";
const initialize = buildStaticSiteIframeInitializeMessage({
  channel,
  context: { themeId: "quartz-light", themeMode: "light", userUid: "fixture-user" },
});
const starting = buildStaticSiteFastApiCredentialErrorMessage({
  channel, requestId: "placeholder", resourceReleaseUid, code: "runtime_starting",
});
const ready = buildStaticSiteFastApiCredentialResponseMessage({
  channel, requestId: "placeholder",
  credential: { resourceReleaseUid, rpcUrl: site, token: "test-token", expiresAt: new Date(Date.now() + 600_000).toISOString() },
});
const hostPage = `<!doctype html>
<script>
  window.credentialRequests = 0;
  window.runtimeReady = false;
  addEventListener("message", event => {
    const child = document.querySelector("iframe").contentWindow.frames[0];
    if (event.origin !== ${JSON.stringify(site)} || event.source !== child) return;
    if (event.data?.type === "ready") child.postMessage(${JSON.stringify(initialize)}, event.origin);
    if (event.data?.type === "fastapi-credential-request") {
      window.credentialRequests += 1;
      const reply = window.runtimeReady ? ${JSON.stringify(ready)} : ${JSON.stringify(starting)};
      reply.payload.requestId = event.data.payload.requestId;
      child.postMessage(reply, event.origin);
    }
  });
</script>
<iframe title="ERP" src="${erp}"></iframe>`;
const api = "/api/connector/v1/";
const responses = {
  [api + "configuration/"]: { can_read: true, can_configure: true, erp_status: "ready" },
  [api + "connections/"]: { items: [] },
  [api + "manifest/"]: { providers: [{ key: "distyra", mode: "sandbox" }] },
  [api + "banking/source-accounts/"]: { items: [] },
  [api + "operating-companies/"]: { items: [], pageInfo: { hasNextPage: false } },
  [api + "banking/coverage/"]: { countries: ["AT"] },
};

const browser = await chromium.launch({ executablePath: process.env.CHROME_EXECUTABLE ?? "/opt/google/chrome/chrome" });
try {
  const page = await browser.newPage();
  await page.clock.install();
  await page.route(host + "/", route => route.fulfill({ contentType: "text/html", body: hostPage }));
  await page.route(erp + "/", route => route.fulfill({
    contentType: "text/html", body: `<!doctype html><iframe title="Banking" src="${site}"></iframe>`,
  }));
  await page.route(site + "/**", route => {
    const path = new URL(route.request().url()).pathname;
    if (Object.hasOwn(responses, path)) return route.fulfill({ json: responses[path] });
    assert.ok(!path.startsWith(api), `Unexpected API request: ${path}`);
    return route.fulfill({ path: resolve(dist, path === "/" ? "index.html" : "." + path) });
  });
  await page.goto(host);
  await page.waitForFunction(() => window.credentialRequests > 0);
  const banking = page.frameLocator('iframe[title="ERP"]').frameLocator('iframe[title="Banking"]');
  await banking.getByText("Loading bank connections…", { exact: true }).waitFor();
  assert.equal(await banking.getByRole("button", { name: "Reload", exact: true }).count(), 0);
  await page.clock.fastForward(2000);
  await page.evaluate(() => { window.runtimeReady = true; });
  await page.clock.fastForward(3000);
  await banking.getByRole("button", { name: "Add bank", exact: true }).press("Enter");
  await banking.getByRole("heading", { name: "Find your bank", exact: true }).waitFor();
  await banking.getByText(/Close Banking, then go to Settings → Operating companies and select New record/).waitFor();
  assert.ok(await page.evaluate(() => window.credentialRequests > 1));
  console.log("Hosted Banking recovered from runtime starting without a manual reload.");
} finally {
  await browser.close();
}
