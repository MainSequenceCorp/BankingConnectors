import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer as createHttpServer } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { buildStaticSiteIframeInitializeMessage } from "@dev-mainsequence/command-center-sdk/embed";
import { assertCommandCenterPageLayout, COMMAND_CENTER_LAYOUT_VIEWPORTS } from "@dev-mainsequence/command-center-sdk/layout/testing";
import { mainSequenceTheme, quartzLightTheme } from "@dev-mainsequence/command-center-sdk/theme";
import { createServer } from "vite";

export const ready = frame => frame.getByRole("region", { name: "Accounts", exact: true });

export async function exercise(frame) {
  await openAddBank(frame);
  await frame.getByRole("button", { name: "Operating company", exact: true }).click();
  await frame.getByRole("option").and(frame.locator("button:enabled")).first().click();
  await frame.getByRole("button", { name: "Find business banks", exact: true }).click();
  await frame.getByRole("button", { name: "Connect", exact: true }).waitFor();
}

const connectorRoot = "/api/connector/v1";
const binding = "banking.finance.bank-reconciliation";
const companyUid = "562e2439-2512-43ce-934e-852792e8072f";
const provider = { key: "distyra", adapter_key: "distyra_connect_v1", label: "Distyra Connect", mode: "sandbox" };
const retiredAdapters = [
  { key: "erste_george_json_v1", format: "json", label: "Erste George Business JSON" },
  { key: "reference_csv_v1", format: "csv", label: "Reference CSV" },
];
const legacyAccount = {
  uid: "legacy-source",
  company_uid: companyUid,
  adapter_key: "erste_george_json_v1",
  masked_label: "Operating account · •••• 3201",
};
const legacyGrant = { uid: "legacy-connection", source_uid: legacyAccount.uid, state: "active", generation: 1 };
const authorizedAccount = {
  key: "approved-account", masked_label: "•••• 7201", currency_code: "EUR",
  holder_name: "Alex Morgan", account_kind: "current", holder_type: "personal",
};
const otherAccount = {
  key: "other-account", masked_label: "•••• 2048", currency_code: "EUR",
  holder_name: "Northstar Austria GmbH", account_kind: "current", holder_type: "business",
};
const confirmedBankName = "Raiffeisen Austria";
const approvedSource = { uid: "approved-source", company_uid: companyUid, masked_label: "Bank account •••• 7201" };
const connection = {
  uid: "online-connection", source_uid: approvedSource.uid, state: "active", generation: 1,
  linked_at: "2026-11-03T18:30:00Z", last_synced_at: null, has_synced: false,
  sync_configuration: { mode: "manual" },
  adapter_key: provider.adapter_key, mode: provider.mode,
};
const authorizationPath = "/banking/providers/distyra/authorizations/";
const attemptPath = authorizationPath + "fixture-consent/";
const apiReleaseUid = "7bb2f7cb-4be5-4469-a9a8-3e84b75367b8";
const bankAuthorizationUrl = "https://bank.example.test/authorize";
const pendingAttempt = { uid: "fixture-consent", state: "pending", authorization_url: bankAuthorizationUrl };
const recoveredAttempt = {
  uid: pendingAttempt.uid, state: "active", bank_name: confirmedBankName,
  accounts: [authorizedAccount, otherAccount],
};
const linkOptionsPath = attemptPath + "link-options/";
const linkPath = attemptPath + "link/";
const financeAccount = {
  uid: "a32be9b7-7521-4410-bd1d-0171955008a9", display_name: "Northstar clearing account",
};
const syncPath = "/banking/providers/distyra/connections/" + connection.uid + "/sync/";
const previewPath = "/banking/providers/distyra/sync/fixture-run/preview/";
const bookingDeliveryPath = "/banking/bookings/deliver/";
const booking = {
  row_locator: 1,
  booking_status: "booked",
  booking_date: "2026-11-03",
  value_date: "2026-11-04",
  signed_amount: "-1250.50",
  currency_code: "EUR",
  counterparty_name: "Example Energy GmbH",
  remittance_text: "November service invoice",
  structured_reference: "RF5220261103",
  end_to_end_reference: "energy-2026-11",
  counterparty_fingerprint: "a".repeat(64),
  claim_token: "private-fixture-review-claim",
  commit_claim_token: "private-fixture-commit-claim",
};

export function hostPage(siteOrigin, light, nested = false) {
  const channel = "mainsequence.connector";
  const initialization = buildStaticSiteIframeInitializeMessage({
    channel,
    context: { themeId: light ? quartzLightTheme.id : mainSequenceTheme.id, themeMode: light ? "light" : "dark", userUid: "fixture-user" },
  });
  const connectorFrame = `<iframe title="Banking configuration" src="${siteOrigin}"
    sandbox="allow-forms allow-same-origin allow-scripts allow-popups allow-popups-to-escape-sandbox"></iframe>`;
  const frame = nested
    ? `<iframe title="ERP" sandbox="allow-forms allow-same-origin allow-scripts"
        srcdoc="${connectorFrame.replaceAll('"', '&quot;')}"></iframe>`
    : connectorFrame;
  return `<!doctype html>
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <style>body{margin:0}iframe{display:block;width:100%;height:100dvh;border:0}</style>
      <dialog aria-label="Open external link">
        <button type="button" id="cancel">Cancel</button>
        <button type="button" id="open">Open in new tab</button>
      </dialog>
      <script>
        addEventListener("message", event => {
          const frame = document.querySelector("iframe").contentWindow;
          const child = ${nested} ? frame.frames[0] : frame;
          const { type, payload } = event.data ?? {};
          if (event.origin !== ${JSON.stringify(siteOrigin)} || event.source !== child) return;
          const send = (type, payload) => child.postMessage({ channel: ${JSON.stringify(channel)}, version: 1, type, payload }, event.origin);
          if (type === "ready") child.postMessage(${JSON.stringify(initialization)}, event.origin);
          if (type === "fastapi-credential-request") {
            send("fastapi-credential-response", {
              requestId: payload.requestId, resourceReleaseUid: ${JSON.stringify(apiReleaseUid)},
              rpcUrl: ${JSON.stringify(siteOrigin)}, token: "test-credential",
              expiresAt: new Date(Date.now() + 120000).toISOString(),
            });
          }
          if (type === "platform-request" && payload.method === "POST" &&
              payload.path === "/api/v1/command-center/embedded-static-sites/open-external/") {
            const { url } = JSON.parse(payload.body);
            if (url !== ${JSON.stringify(bankAuthorizationUrl)}) throw new Error("Unexpected bank destination");
            const dialog = document.querySelector("dialog");
            const finish = status => {
              dialog.close();
              send("platform-response", { requestId: payload.requestId, status, headers: {}, body: "", bodyEncoding: "text" });
            };
            document.getElementById("cancel").onclick = () => finish(409);
            document.getElementById("open").onclick = () => {
              window.open(url, "_blank", "noopener,noreferrer");
              finish(204);
            };
            dialog.showModal();
          }
        });
      </script>
      ${frame}`;
}

async function openConfiguration(browser, hostOrigin, siteOrigin, online, viewport, {
  canConfigure = true, delayAuthorization = false, recoverApproval = false, resumeStaged = false, initialConnections = [],
  financeAccounts = [financeAccount], linkedFinanceAccountUid = null, accounts = recoveredAttempt.accounts,
  failFirstLink = false, authorizationBillingFailure = false, nested = false,
} = {}) {
  const mobile = viewport.width < 400;
  const context = await browser.newContext({ viewport, hasTouch: mobile, isMobile: mobile, timezoneId: "America/New_York" });
  await context.route(bankAuthorizationUrl, route => route.fulfill({
    contentType: "text/html",
    body: "<!doctype html><title>Bank authorization fixture</title><h1>Authorize fixture bank account</h1>",
  }));
  const page = await context.newPage();
  page.setDefaultTimeout(10_000);
  const pageErrors = [];
  page.on("pageerror", error => pageErrors.push(error.message));
  page.on("requestfailed", request => pageErrors.push(`${request.url()}: ${request.failure().errorText}`));
  const bankRequests = [];
  const requests = [];
  const coverageRequests = [];
  const linkRequests = [];
  const bookingRequests = [];
  const cancellationRequests = [];
  const resumeRequests = [];
  const statusChecks = [];
  const authorizationGate = Promise.withResolvers();
  let currentAttempt = recoverApproval ? { ...recoveredAttempt, accounts } : null;
  let bankAuthorized = recoverApproval || resumeStaged;
  let selected = resumeStaged ? authorizedAccount : null;
  const savedSource = () => ({ ...approvedSource, masked_label: "Bank account " + selected.masked_label });
  let connected = false;
  await page.route(`${siteOrigin}${connectorRoot}/**`, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.slice(connectorRoot.length);
    switch (path) {
      case "/configuration/": return route.fulfill({ json: { can_configure: canConfigure } });
      case "/connections/": return route.fulfill({ json: { items: online ? (connected ? [...initialConnections, connection] : initialConnections) : [legacyGrant] } });
      case "/manifest/":
        // An older API release must not bring back the retired setup options.
        return route.fulfill({ json: { adapters: online ? retiredAdapters : [], providers: online ? [provider] : [] } });
      case "/banking/source-accounts/":
        assert.equal(request.method(), "GET");
        return route.fulfill({ json: { items: online ? (selected ? [savedSource()] : []) : [legacyAccount] } });
      case "/operating-companies/":
        return route.fulfill({ json: { items: [{ uid: companyUid, name: "Northstar Austria" }], pageInfo: { hasNextPage: false } } });
      case "/banking/coverage/":
        coverageRequests.push(url.search);
        return route.fulfill({ json: { countries: ["AT", "DE"], items: [] } });
      case "/banking/providers/distyra/banks/":
        bankRequests.push(Object.fromEntries(url.searchParams));
        return route.fulfill({ json: { items: url.searchParams.get("country") === "AT" ? [
          { key: "fixture_erste", name: "Erste Bank" }, { key: "fixture_raiffeisen", name: "Raiffeisen Bank" },
        ] : [] } });
      case authorizationPath:
        if (request.method() === "GET") {
          const attempt = selected && !connected
            ? { uid: "fixture-consent", state: "approved", approved_source_uid: approvedSource.uid }
            : connected ? null : currentAttempt;
          return route.fulfill({ json: { attempt } });
        }
        requests.push(request.postDataJSON());
        if (delayAuthorization) await authorizationGate.promise;
        if (authorizationBillingFailure) return route.fulfill({
          status: 409,
          json: { error: {
            code: "provider_billing", message: "The bank data service declined this operation for billing",
            provider_code: "insufficient_credit", provider_request_id: "req_fixture",
            authorization_outcome: "rejected",
          } },
        });
        currentAttempt = pendingAttempt;
        return route.fulfill({ status: 201, json: pendingAttempt });
      case attemptPath:
        statusChecks.push(bankAuthorized);
        return route.fulfill({ json: { uid: pendingAttempt.uid, state: bankAuthorized ? "active" : "pending",
          bank_name: confirmedBankName,
          accounts: bankAuthorized ? accounts : [] } });
      case attemptPath + "resume/":
        resumeRequests.push(request.postDataJSON());
        return route.fulfill({ json: pendingAttempt });
      case attemptPath + "cancel/":
        currentAttempt = null;
        cancellationRequests.push(request.postDataJSON());
        return route.fulfill({ json: { uid: pendingAttempt.uid, state: "cancelled" } });
      case linkOptionsPath:
        assert.equal(request.method(), "GET");
        assert.equal(url.searchParams.get("binding"), binding);
        return route.fulfill({ json: {
          items: financeAccounts, currency_code: "EUR", linked_account_uid: linkedFinanceAccountUid,
          ...(selected ? { approved_account_key: selected.key, approved_account_label: savedSource().masked_label,
            approved_account_currency_code: selected.currency_code } : {}),
        } });
      case linkPath:
        assert.equal(request.method(), "POST");
        linkRequests.push(request.postDataJSON());
        selected = accounts.find(account => account.key === request.postDataJSON().account_key);
        assert.ok(selected);
        if (failFirstLink && linkRequests.length === 1) {
          return route.fulfill({ status: 503, json: { error: { code: "link_temporarily_unavailable", message: "Couldn’t connect this account. Try again." } } });
        }
        connected = true;
        return route.fulfill({ json: connection });
      case syncPath:
        bookingRequests.push({ path, body: request.postDataJSON() });
        return route.fulfill({ status: 201, json: { uid: "fixture-run", state: "ready", diagnostics: { eligible: 1, unstable_identity: 1 } } });
      case previewPath:
        bookingRequests.push({ path, body: request.postDataJSON() });
        return route.fulfill({ json: { items: [booking, {
          row_locator: 2, diagnostic: "unstable_identity", claim_token: null, commit_claim_token: null,
        }] } });
      case bookingDeliveryPath:
        bookingRequests.push({ path, body: request.postDataJSON() });
        return route.fulfill({ json: { accepted: 1 } });
      default: return route.fulfill({ status: 404, json: { error: { message: `Unexpected request ${path}` } } });
    }
  });
  const params = new URLSearchParams({ theme: mobile ? "light" : "dark", nested: String(nested) });
  await page.goto(`${hostOrigin}/banking-fixture?${params}`);
  const frame = nested
    ? page.frameLocator('iframe[title="ERP"]').frameLocator('iframe[title="Banking configuration"]')
    : page.frameLocator("iframe");
  try {
    await ready(frame).waitFor();
    assert.equal(await frame.getByRole("heading", { name: "Bank connections", exact: true }).count(), 0);
  } catch (error) {
    const body = await frame.locator("body").innerText({ timeout: 1000 }).catch(() => "Frame unavailable");
    throw new Error([body, ...pageErrors].join("\n"), { cause: error });
  }
  return {
    page, frame, bankRequests, requests, coverageRequests, linkRequests, bookingRequests, cancellationRequests, resumeRequests, statusChecks,
    releaseAuthorization: authorizationGate.resolve,
    authorizeAtBank: () => { bankAuthorized = true; },
  };
}

async function pick(frame, field, option) {
  await frame.getByRole("button", { name: field, exact: true }).click();
  await frame.getByRole("option", { name: option, exact: true }).click();
}

async function openAddBank(frame) {
  await frame.getByRole("button", { name: "Add bank", exact: true }).click();
  const panel = frame.getByRole("region", { name: "Add bank", exact: true });
  await panel.waitFor();
  return panel;
}

async function verifyProviderDetailsAreHidden(frame) {
  assert.equal(await frame.getByText(/Distyra/i).count(), 0);
  assert.equal(await frame.locator('a[href*="distyra"]').count(), 0);
  assert.equal(await frame.getByRole("button", { name: "Resume bank authorization", exact: true }).count(), 0);
  assert.equal(await frame.getByRole("button", { name: "Check connection", exact: true }).count(), 0);
  assert.equal(await frame.getByText(/Upload a bank statement|Statement format|File adapter|Enable statement uploads/).count(), 0);
  assert.equal(await frame.getByRole("button", { name: /Add (a )?(statement|source) account/ }).count(), 0);
  assert.equal(await frame.locator('input[type="file"]').count(), 0);
}

async function verifyLayout({ page }, pointer) {
  const frame = page.frames().find(child => child.parentFrame() === page.mainFrame());
  assert.ok(frame);
  await assertCommandCenterPageLayout({
    evaluate: frame.evaluate.bind(frame),
    setViewportSize: page.setViewportSize.bind(page),
    viewportSize: page.viewportSize.bind(page),
  }, { viewports: COMMAND_CENTER_LAYOUT_VIEWPORTS.filter(viewport => viewport.pointer === pointer) });
}

async function verifyButtonSize(button, pointer) {
  const geometry = await button.evaluate(element => {
    const bounds = element.getBoundingClientRect();
    const label = document.createRange();
    label.selectNodeContents(element);
    return {
      width: bounds.width,
      height: bounds.height,
      labelWidth: label.getBoundingClientRect().width,
    };
  });
  assert.ok(geometry.width - geometry.labelWidth < 36, "Button should fit its label and padding");
  if (pointer === "coarse") {
    assert.ok(Math.min(geometry.width, geometry.height) >= 44, "Button should have a 44px touch target");
  } else {
    assert.ok(geometry.height <= 32, "Desktop button should use compact height");
  }
}

async function openBankTab(page, connect, releaseAuthorization) {
  const [popup] = await Promise.all([page.context().waitForEvent("page"), connect.click()]);
  if (releaseAuthorization) {
    assert.equal(popup.url(), "about:blank");
    releaseAuthorization();
  }
  await popup.waitForURL(bankAuthorizationUrl);
  await popup.getByRole("heading", { name: "Authorize fixture bank account" }).waitFor();
  assert.equal(await popup.evaluate(() => window.opener === null), true);
  return popup;
}

function selectAccountButton(frame, label) {
  return frame.getByRole("button", { name: "Link account " + label, exact: true });
}

async function verifySelectionScreen(frame, count) {
  await frame.getByRole("heading", { name: "Choose an account to connect", exact: true }).waitFor();
  const accountActions = frame.getByRole("button", { name: /^Link account / });
  await accountActions.and(frame.locator("button:enabled")).first().waitFor();
  assert.deepEqual(await accountActions.allInnerTexts(), Array(count).fill("Link account"));
  assert.equal(await frame.getByRole("button", { name: /^(Select account\b|Finance account$|Link account$|Finish connection$)/ }).count(), 0);
  assert.equal(await frame.getByText(/Finance account will be created|Continue in Bank reconciliation/).count(), 0);
}

async function verifySyncClosed(frame, bookingRequests) {
  await frame.getByRole("tab", { name: "Overview", selected: true }).waitFor();
  assert.equal(await frame.getByLabel("Bookings from", { exact: true }).count(), 0);
  assert.deepEqual(bookingRequests, []);
}

async function verifyBookingPreview({ page, frame, bookingRequests }) {
  await frame.getByRole("tab", { name: "Transactions", exact: true }).click();
  const toggle = frame.getByRole("button", { name: "Sync transactions", exact: true });
  await page.clock.setFixedTime(new Date("2026-12-01T02:00:00Z"));
  await toggle.click();
  await frame.getByRole("button", { name: "Close date selection", expanded: true }).waitFor();
  assert.deepEqual(bookingRequests, []);
  const from = frame.getByLabel("Bookings from", { exact: true });
  const through = frame.getByLabel("Bookings through", { exact: true });
  const syncButton = frame.getByRole("button", { name: "Sync and preview", exact: true });
  assert.equal(await from.inputValue(), "2026-11-29");
  assert.equal(await through.inputValue(), "2026-11-29");
  assert.equal(await syncButton.isEnabled(), true);
  await from.fill(booking.booking_date);
  await through.fill(booking.value_date);
  await syncButton.click();
  const preview = frame.getByRole("region", { name: "Transactions ready for review", exact: true });
  for (const detail of [booking.counterparty_name, booking.booking_date, booking.value_date, booking.remittance_text,
    booking.structured_reference, booking.end_to_end_reference, "The bank did not provide a stable transaction reference."]) {
    await preview.getByText(detail, { exact: true }).waitFor();
  }
  const shown = await preview.innerText();
  assert.match(shown, /1250\.50|1,250\.50|1\.250,50/);
  assert.match(shown, /EUR|€/);
  for (const hidden of [booking.counterparty_fingerprint, booking.claim_token, booking.commit_claim_token, "unstable_identity"]) {
    assert.equal(shown.includes(hidden), false);
  }
  const submit = preview.getByRole("button", { name: "Submit booking to Finance", exact: true });
  assert.equal(await submit.count(), 1);
  await submit.click();
  await frame.getByText("Booking submitted for Finance review.", { exact: true }).waitFor();

  assert.equal(bookingRequests.length, 3);
  const [{ path: requestedSyncPath, body: { request_uid: requestUid, ...sync } }, previewRequest, delivery] = bookingRequests;
  assert.equal(requestedSyncPath, syncPath);
  assert.match(requestUid, /^[\da-f-]{36}$/);
  assert.deepEqual(sync, { binding, date_from: booking.booking_date, date_through: booking.value_date });
  assert.deepEqual(previewRequest, { path: previewPath, body: { binding, connection_uid: connection.uid } });
  assert.equal(delivery.path, bookingDeliveryPath);
  const { reference, ...tokens } = delivery.body;
  assert.match(reference, /^[\da-f-]{36}$/);
  assert.deepEqual(tokens, { review: booking.claim_token, commit: booking.commit_claim_token });
}

async function verifyOnline(session) {
  const { page, frame, bankRequests, requests, coverageRequests, linkRequests, statusChecks,
    releaseAuthorization, authorizeAtBank } = session;
  const connectionsPanel = ready(frame);
  await connectionsPanel.getByText("No bank connections yet", { exact: true }).waitFor();
  const addBankPanel = await openAddBank(frame);
  await addBankPanel.getByRole("heading", { name: "Find your bank", exact: true }).waitFor();
  await frame.getByRole("button", { name: "Back to accounts", exact: true }).click();
  assert.equal(await frame.getByRole("button", { name: "Operating company", exact: true }).count(), 0);
  await connectionsPanel.getByRole("button", { name: "Add bank", exact: true }).click();
  await addBankPanel.waitFor();
  await pick(frame, "Operating company", "Northstar Austria");
  await verifyProviderDetailsAreHidden(frame);
  await pick(frame, "Bank country", "Germany");
  const findBanks = frame.getByRole("button", { name: "Find business banks", exact: true });
  await verifyButtonSize(findBanks, "fine");
  assert.match(await findBanks.getAttribute("class"), /\bcc-button--primary\b/);
  await findBanks.click();
  await frame.getByText("No business banks available for this country.", { exact: true }).waitFor();
  await pick(frame, "Bank country", "Austria");
  await findBanks.click();

  const bank = frame.getByRole("button", { name: "Business bank", exact: true });
  const connect = frame.getByRole("button", { name: "Connect", exact: true });
  await bank.waitFor();
  await verifyButtonSize(connect, "fine");
  assert.equal(await connect.isEnabled(), false);
  assert.match(await findBanks.getAttribute("class"), /\bcc-button--ghost\b/);
  await bank.press("Enter");
  const search = frame.getByRole("searchbox", { name: "Search options", exact: true });
  await search.fill("Raiff");
  await frame.getByRole("option", { name: "Raiffeisen Bank", exact: true }).waitFor();
  assert.equal(await frame.getByRole("option", { name: "Erste Bank", exact: true }).count(), 0);
  await search.press("Enter");
  await frame.getByRole("button", { name: "Back to accounts", exact: true }).click();
  await openAddBank(frame);
  assert.equal(await connect.isEnabled(), true);
  assert.match(await bank.innerText(), /Raiffeisen Bank/);
  await frame.getByText("Read-only", { exact: true }).waitFor();
  const accessDisclosure = frame.getByText(/Your bank may grant access to account details, balances, and transactions\./);
  await accessDisclosure.waitFor();
  assert.match(await accessDisclosure.innerText(), /Banking cannot move money\./);
  assert.deepEqual(requests, []);
  const bankTab = await openBankTab(page, connect, releaseAuthorization);
  assert.equal(await frame.getByRole("link", { name: "Open bank page", exact: true }).count(), 0);
  assert.equal(await frame.locator(`a[href="${bankAuthorizationUrl}"]`).count(), 0);

  assert.deepEqual(coverageRequests, [""]);
  assert.deepEqual(bankRequests, ["DE", "AT"].map(country => ({ binding, operating_company_uid: companyUid, country })));
  const [{ request_uid: requestUid, ...authorization }] = requests;
  assert.match(requestUid, /^[\da-f-]{36}$/);
  assert.deepEqual(authorization, { binding, operating_company_uid: companyUid, country: "AT", bank: "fixture_raiffeisen" });
  authorizeAtBank();
  await bankTab.close();
  await page.bringToFront();
  await verifySelectionScreen(frame, 2);
  const select = selectAccountButton(frame, authorizedAccount.masked_label);
  await verifyButtonSize(select, "fine");
  const cancel = frame.getByRole("button", { name: "Cancel bank authorization", exact: true });
  await verifyButtonSize(cancel, "fine");
  assert.match(await cancel.getAttribute("class"), /\bcc-button--ghost\b/);
  assert.ok(statusChecks.includes(true));
  for (const [account, holderType] of [[authorizedAccount, "Personal"], [otherAccount, "Business"]]) {
    const summary = frame.locator("[data-cc-data-table-row]").filter({ has: selectAccountButton(frame, account.masked_label) });
    for (const detail of [confirmedBankName, account.holder_name, "Current account", holderType, account.currency_code]) {
      await summary.getByText(detail, { exact: true }).waitFor();
    }
  }
  assert.deepEqual(linkRequests, []);
  const setupUrl = page.url();
  await select.click();
  await frame.getByRole("alert").waitFor();
  await verifySelectionScreen(frame, 1);
  assert.equal(linkRequests.length, 1);
  await select.click();
  await frame.getByRole("tab", { name: "Overview", exact: true, selected: true }).waitFor();
  await frame.getByText("Account connected.", { exact: true }).waitFor();
  await connectionsPanel.getByText(approvedSource.masked_label, { exact: true }).waitFor();
  await connectionsPanel.getByText("Connected in test mode", { exact: true }).waitFor();
  await connectionsPanel.getByRole("button", { name: "Add bank", exact: true }).waitFor();
  await verifySyncClosed(frame, session.bookingRequests);
  assert.equal(page.url(), setupUrl);
  assert.equal(page.context().pages().length, 1);
  assert.equal(requests.length, 1);
  assert.equal(linkRequests.length, 2);
  const { request_uid: linkRequestUid, ...connectionSelection } = linkRequests[0];
  assert.match(linkRequestUid, /^[\da-f-]{36}$/);
  assert.deepEqual(connectionSelection, { binding, account_key: authorizedAccount.key, bank_account_uid: null });
  assert.deepEqual(linkRequests[1], linkRequests[0]);

  // An ordinary reload still displays the linked account and its transaction actions.
  await page.reload();
  await connectionsPanel.getByText(approvedSource.masked_label, { exact: true }).waitFor();
  await verifySyncClosed(frame, session.bookingRequests);
  await verifyBookingPreview(session);
  await frame.getByRole("tab", { name: "Overview", exact: true }).click();
  assert.equal(await frame.getByRole("region", { name: "Transactions ready for review" }).count(), 0);
  assert.equal(await frame.getByLabel("Bookings from", { exact: true }).count(), 0);
}

async function verifyAccountScopedSync(session) {
  const { page, frame, bookingRequests } = session;
  await verifySyncClosed(frame, bookingRequests);
  const list = ready(frame);
  assert.equal(await list.getByRole("columnheader").count(), 0);
  const open = label => list.getByRole("button").filter({ hasText: label }).click();
  for (const reload of [false, true]) {
    if (reload) await page.reload();
    await open(otherAccount.masked_label);
    await frame.locator('time[datetime="2026-11-01T09:15:00Z"]').waitFor();
    const overview = frame.getByRole("tab", { name: "Overview" });
    await overview.press("ArrowRight");
    assert.equal(await overview.getAttribute("aria-selected"), "true");
    await frame.getByRole("tab", { name: "Schedule", exact: true }).press("Enter");
    await frame.getByRole("button", { name: "Automatic sync", exact: true }).getByText("Daily at 00:00 UTC").waitFor();
    assert.match(await frame.locator('time[datetime="2026-11-24T00:00:00Z"]').innerText(), /12:00\s*AM|00:00/i);
    await frame.getByRole("tab", {name:"Sync history"}).click();
    await frame.locator('time[datetime="2026-11-04T19:00:00Z"]').waitFor();
    await open(authorizedAccount.masked_label);
    await frame.locator('time[datetime="2026-11-03T18:30:00Z"]').waitFor();
    await frame.getByRole("tab", {name:"Sync history"}).click();
    await frame.getByText("No sync yet", {exact:true}).waitFor();
    await frame.getByRole("tab", {name:"Schedule",exact:true}).click();
    await frame.getByText("Not scheduled", {exact:true}).waitFor();
    assert.deepEqual(bookingRequests, []);
  }
  await open(otherAccount.masked_label);
  await frame.getByRole("tab", {name:"Transactions",exact:true}).click();
  await frame.getByRole("button", {name:"Sync transactions",exact:true}).click();
  await frame.getByLabel("Bookings from", {exact:true}).fill(booking.booking_date);
  await open(authorizedAccount.masked_label);
  await verifyBookingPreview(session);

}

async function verifyBlockedPopup({ page, frame, requests, cancellationRequests, resumeRequests }) {
  await openAddBank(frame);
  await pick(frame, "Operating company", "Northstar Austria");
  await frame.getByRole("button", { name: "Find business banks", exact: true }).click();
  await pick(frame, "Business bank", "Raiffeisen Bank");
  await frame.locator("body").evaluate(() => { window.open = () => null; });
  const connect = frame.getByRole("button", { name: "Connect", exact: true });
  await connect.click();
  const fallback = frame.getByRole("link", { name: "Open bank page", exact: true });
  await fallback.waitFor();
  assert.equal(await fallback.getAttribute("href"), bankAuthorizationUrl);
  assert.equal(await fallback.getAttribute("target"), "_blank");
  assert.equal(page.context().pages().length, 1);
  assert.equal(requests.length, 1);

  await page.reload();
  await openAddBank(frame);
  await pick(frame, "Operating company", "Northstar Austria");
  const bankTab = await openBankTab(page, connect);
  assert.equal(requests.length, 1);
  assert.deepEqual(resumeRequests, []);
  await frame.getByRole("button", { name: "Cancel bank authorization", exact: true }).click();
  await frame.getByText("Bank authorization cancelled.", { exact: true }).waitFor();
  assert.equal(cancellationRequests.length, 1);
  assert.equal(cancellationRequests[0].binding, binding);
  assert.match(cancellationRequests[0].request_uid, /^[\da-f-]{36}$/);
  if (!bankTab.isClosed()) await bankTab.close();
}

async function verifyAuthorizationBillingFailure({ page, frame, requests, releaseAuthorization }) {
  await exercise(frame);
  await pick(frame, "Business bank", "Erste Bank");
  const connect = frame.getByRole("button", { name: "Connect", exact: true });
  await connect.click();
  const waiting = frame.getByText("Waiting for the bank approval page…", { exact: true });
  await waiting.waitFor();
  releaseAuthorization();
  const alert = frame.getByRole("alert").filter({ hasText: "Distyra’s prepaid balance is too low" });
  await alert.waitFor();
  assert.equal(await alert.getByRole("link", { name: "Open Distyra portal" }).getAttribute("href"), "https://portal.distyra.com/signin");
  assert.equal(await alert.getByRole("button", { name: "Reload" }).count(), 0);
  assert.equal(await waiting.count(), 0);
  assert.equal(requests.length, 1);
  const [first] = requests;
  await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname.endsWith(authorizationPath) && response.request().method() === "POST"),
    connect.click(),
  ]);
  assert.equal(requests.length, 2);
  assert.notEqual(requests[1].request_uid, first.request_uid);
}

async function verifyCommandCenterHandoff({ page, frame, requests }) {
  await openAddBank(frame);
  await pick(frame, "Operating company", "Northstar Austria");
  await frame.getByRole("button", { name: "Find business banks", exact: true }).click();
  await pick(frame, "Business bank", "Erste Bank");
  await frame.getByRole("button", { name: "Connect", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Open external link" });
  await dialog.waitFor();
  assert.equal(page.context().pages().length, 1);
  await dialog.getByRole("button", { name: "Cancel", exact: true }).click();
  await frame.getByText("The bank page did not open. Choose Open bank page to try again.", { exact: true }).waitFor();
  await frame.getByRole("button", { name: "Open bank page", exact: true }).click();
  await dialog.waitFor();
  const [bankTab] = await Promise.all([
    page.waitForEvent("popup"),
    dialog.getByRole("button", { name: "Open in new tab", exact: true }).click(),
  ]);
  await bankTab.getByRole("heading", { name: "Authorize fixture bank account" }).waitFor();
  await frame.getByText("Approve the connection in the bank tab. Banking checks for approval automatically.", { exact: true }).waitFor();
  assert.equal(requests.length, 1);
  await bankTab.close();
}

async function verifyRecoveredApproval({ page, frame, requests, resumeRequests, cancellationRequests, linkRequests, statusChecks }) {
  const panel = await openAddBank(frame);
  await pick(frame, "Operating company", "Northstar Austria");
  await verifySelectionScreen(frame, 2);
  assert.equal(await panel.getByRole("button", { name: "Connect", exact: true }).count(), 0);
  assert.equal(await panel.getByRole("link", { name: "Open bank page", exact: true }).count(), 0);
  assert.equal(page.context().pages().length, 1);
  assert.deepEqual([requests, resumeRequests, cancellationRequests, linkRequests, statusChecks], [[], [], [], [], []]);

  await selectAccountButton(frame, otherAccount.masked_label).press("Enter");
  await frame.getByRole("tab", { name: "Overview", selected: true }).waitFor();
  await frame.getByRole("heading", { name: "Bank account " + otherAccount.masked_label, exact: true }).waitFor();
  assert.equal(linkRequests.length, 1);
  assert.equal(linkRequests[0].account_key, otherAccount.key);
  assert.equal(linkRequests[0].bank_account_uid, null);
}

async function verifyStagedApproval({ frame, requests, resumeRequests, linkRequests }) {
  await openAddBank(frame);
  await pick(frame, "Operating company", "Northstar Austria");
  await verifySelectionScreen(frame, 1);
  assert.deepEqual(linkRequests, []);
  await selectAccountButton(frame, approvedSource.masked_label).click();
  await frame.getByRole("tab", { name: "Overview", exact: true, selected: true }).waitFor();
  await frame.getByRole("heading", { name: approvedSource.masked_label, exact: true }).waitFor();
  assert.deepEqual([requests, resumeRequests], [[], []]);
  assert.equal(linkRequests.length, 1);
  const [{ request_uid: requestUid, ...selection }] = linkRequests;
  assert.match(requestUid, /^[\da-f-]{36}$/);
  assert.deepEqual(selection, { binding, account_key: authorizedAccount.key, bank_account_uid: null });
}

async function verifyUnavailable({ frame, bankRequests, requests, coverageRequests }) {
  const connections = ready(frame);
  await connections.getByText(legacyAccount.masked_label, { exact: true }).waitFor();
  await connections.getByText(legacyAccount.masked_label, {exact:true}).click();
  await frame.getByRole("tab", {name:"Schedule",exact:true}).click();
  await frame.getByText("Configuration unavailable", {exact:true}).waitFor();
  await frame.getByRole("tab", {name:"Overview",exact:true}).click();
  await frame.getByRole("button", { name: "Disconnect account", exact: true }).waitFor();
  await frame.getByRole("button", {name:"Back to accounts",exact:true}).click();
  const addBank = await openAddBank(frame);
  await addBank.getByText("Online bank connections are unavailable in this environment.", { exact: true }).waitFor();
  await verifyProviderDetailsAreHidden(frame);
  assert.equal(await frame.getByRole("button", { name: "Find business banks", exact: true }).count(), 0);
  assert.equal(await frame.getByRole("button", { name: "Connect", exact: true }).count(), 0);
  assert.equal(await frame.getByRole("button", { name: "Disconnect account", exact: true }).count(), 0);
  assert.deepEqual(coverageRequests, []);
  assert.deepEqual(bankRequests, []);
  assert.deepEqual(requests, []);
  assert.ok(await frame.locator("body").evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
}

async function verifyExistingConnectionWithoutSetupAccess({ frame, bankRequests, requests }) {
  const connections = ready(frame);
  await connections.getByText(legacyAccount.masked_label, { exact: true }).waitFor();
  await frame.getByRole("button", { name: "Disconnect account", exact: true }).waitFor();
  assert.equal(await frame.getByRole("tab", { name: "Add bank", exact: true }).count(), 0);
  assert.equal(await frame.getByRole("button", { name: "Add bank", exact: true }).count(), 0);
  assert.deepEqual(bankRequests, []);
  assert.deepEqual(requests, []);
}

async function verifyMobileSetup({ page, frame, authorizeAtBank, linkRequests, bookingRequests }) {
  const connections = ready(frame);
  const addBank = connections.getByRole("button", { name: "Add bank", exact: true });
  await addBank.waitFor();
  await verifyButtonSize(addBank, "coarse");
  await verifyLayout({ page }, "coarse");
  await addBank.tap();
  await frame.getByRole("region", { name: "Add bank", exact: true }).waitFor();
  await pick(frame, "Operating company", "Northstar Austria");
  await frame.getByRole("button", { name: "Bank country", exact: true }).waitFor();
  const help = frame.getByRole("button", { name: "Help for Bank country", exact: true });
  const tooltip = frame.getByRole("tooltip").filter({ hasText: "Choose the country where the bank account is held." });
  await help.tap();
  await tooltip.waitFor();
  await help.press("Escape");
  await tooltip.waitFor({ state: "hidden" });
  await verifyLayout({ page }, "coarse");

  const findBanks = frame.getByRole("button", { name: "Find business banks", exact: true });
  await verifyButtonSize(findBanks, "coarse");
  await findBanks.tap();
  await pick(frame, "Business bank", "Raiffeisen Bank");
  const connect = frame.getByRole("button", { name: "Connect", exact: true });
  await verifyButtonSize(connect, "coarse");
  const bankTab = await openBankTab(page, connect);
  authorizeAtBank();
  await bankTab.close();
  await page.bringToFront();
  await verifySelectionScreen(frame, 1);
  const select = selectAccountButton(frame, authorizedAccount.masked_label);
  await frame.getByText(authorizedAccount.holder_name, { exact: true }).waitFor();
  await verifyButtonSize(select, "coarse");
  await verifyButtonSize(frame.getByRole("button", { name: "Cancel bank authorization", exact: true }), "coarse");
  await verifyLayout({ page }, "coarse");
  assert.deepEqual(linkRequests, []);
  await select.tap();
  await frame.getByRole("tab", { name: "Overview", exact: true, selected: true }).waitFor();
  await verifySyncClosed(frame, bookingRequests);
  await frame.getByText("Linked on", {exact:true}).waitFor();
  await frame.getByRole("tab", {name:"Schedule",exact:true}).click();
  await frame.getByText("Not scheduled", {exact:true}).waitFor();
  await frame.getByRole("button", {name:"Back to accounts"}).tap();
  await connections.getByText(approvedSource.masked_label, {exact:true}).tap();
  await frame.getByRole("tab", {name:"Overview",selected:true}).waitFor();
  await verifyLayout({ page }, "coarse");
  assert.equal(linkRequests.length, 1);
  const [{ request_uid: requestUid, ...selection }] = linkRequests;
  assert.match(requestUid, /^[\da-f-]{36}$/);
  assert.deepEqual(selection, { binding, account_key: authorizedAccount.key, bank_account_uid: null });
}

async function main() {
  const { chromium } = createRequire(import.meta.url)("playwright");
  const cacheDir = await mkdtemp(join(tmpdir(), "banking-browser-"));
  let siteOrigin;
  const host = createHttpServer((request, response) => {
    response.setHeader("Content-Type", "text/html; charset=utf-8");
    const params = new URL(request.url, "http://localhost").searchParams;
    response.end(hostPage(siteOrigin, params.get("theme") === "light", params.get("nested") === "true"));
  });
  let server;
  let browser;
  try {
    host.listen(0, "127.0.0.1");
    await once(host, "listening");
    const hostOrigin = `http://127.0.0.1:${host.address().port}`;
    server = await createServer({
      root: fileURLToPath(new URL("../", import.meta.url)), cacheDir,
      define: {
        "import.meta.env.VITE_LOCAL_SITE_HOST_ORIGIN": JSON.stringify(hostOrigin),
        "import.meta.env.VITE_COMMAND_CENTER_ORIGIN": JSON.stringify(hostOrigin),
        "import.meta.env.VITE_CONNECTOR_FASTAPI_RELEASE_UID": JSON.stringify(apiReleaseUid),
      },
      server: { hmr: false, watch: null },
    });
    await server.listen(0);
    siteOrigin = server.resolvedUrls.local[0].replace(/\/$/, "");
    browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_EXECUTABLE ?? "/opt/google/chrome/chrome" });
    await verifyCommandCenterHandoff(await openConfiguration(
      browser, hostOrigin, siteOrigin, true, { width: 1280, height: 900 }, { nested: true },
    ));
    const online = await openConfiguration(
      browser, hostOrigin, siteOrigin, true, { width: 1280, height: 900 }, { delayAuthorization: true, failFirstLink: true },
    );
    await verifyOnline(online);
    await verifyLayout(online, "fine");
    await verifyAccountScopedSync(await openConfiguration(
      browser, hostOrigin, siteOrigin, true, { width: 1280, height: 900 }, { initialConnections: [
        { ...connection, uid: "alternate-connection", source_uid: "alternate-source", masked_label: otherAccount.masked_label,
          linked_at: "2026-11-01T09:15:00Z", last_synced_at: "2026-11-04T19:00:00Z", has_synced: true,
          sync_configuration: { mode: "scheduled", status: "active", cadence: { kind: "daily", local_time: "00:00" },
            time_zone: "UTC", next_run_at: "2026-11-24T00:00:00Z" } },
        { ...connection, masked_label: authorizedAccount.masked_label },
      ] },
    ));
    const weeklySession = await openConfiguration(browser, hostOrigin, siteOrigin, true, { width: 375, height: 812 }, {
      initialConnections: [{ ...connection, sync_configuration: { mode: "scheduled", status: "paused",
        cadence: { kind: "weekly", local_time: "00:00" }, time_zone: "UTC", next_run_at: null } }],
    });
    await ready(weeklySession.frame).getByRole("button", {name:/Bank account/}).click();
    await weeklySession.frame.getByRole("tab", {name:"Schedule",exact:true}).click();
    await weeklySession.frame.getByText("Mondays at 00:00 UTC", {exact:true}).waitFor();
    await weeklySession.frame.getByText("Paused", {exact:true}).waitFor();
    assert.deepEqual(weeklySession.bookingRequests, []);
    await verifyRecoveredApproval(await openConfiguration(
      browser, hostOrigin, siteOrigin, true, { width: 1280, height: 900 }, { recoverApproval: true },
    ));
    await verifyStagedApproval(await openConfiguration(
      browser, hostOrigin, siteOrigin, true, { width: 1280, height: 900 },
      { resumeStaged: true, linkedFinanceAccountUid: financeAccount.uid },
    ));
    await verifyBlockedPopup(await openConfiguration(browser, hostOrigin, siteOrigin, true, { width: 1280, height: 900 }));
    await verifyAuthorizationBillingFailure(await openConfiguration(
      browser, hostOrigin, siteOrigin, true, { width: 1280, height: 900 },
      { delayAuthorization: true, authorizationBillingFailure: true },
    ));
    const unavailable = await openConfiguration(browser, hostOrigin, siteOrigin, false, { width: 375, height: 812 });
    await verifyUnavailable(unavailable);
    await verifyExistingConnectionWithoutSetupAccess(await openConfiguration(
      browser, hostOrigin, siteOrigin, false, { width: 1280, height: 900 }, { canConfigure: false },
    ));
    await verifyMobileSetup(await openConfiguration(
      browser, hostOrigin, siteOrigin, true, { width: 375, height: 812 }, { financeAccounts: [], accounts: [authorizedAccount] },
    ));
    console.log("Banking configuration verified connection and setup tabs, compact actions, read-only disclosure, bank authorization, inline account linking and retries, booking review, popup fallback, and SDK layouts.");
  } finally {
    await browser?.close();
    await server?.close();
    host.close();
    await rm(cacheDir, { recursive: true, force: true });
  }
}

if (import.meta.main) await main();
