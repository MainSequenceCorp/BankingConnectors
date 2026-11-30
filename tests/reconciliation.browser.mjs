// Run from the Finance live fixture with a connected Banking account and isolated local SQLite.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createServer as createVite } from "vite";
import { hostPage } from "./configuration.browser.mjs";

const [origin, finance, connection, company, currency, party, account, scenario = "single"] = process.argv.slice(2);
assert.ok(["single", "split"].includes(scenario));
const { chromium } = createRequire(import.meta.url)("playwright");
for (const address of [origin, finance]) assert.equal(new URL(address).hostname, "127.0.0.1");
const api = "/api/connector/v1";
const binding = "banking.finance.bank-reconciliation";
const queue = api + "/reconciliation/" + connection + "/";
const provider = api + "/banking/providers/distyra";
const fin = "/api/finance/v1";
const chargeLabel = "OPEN-AI";
const fixtures = scenario === "single"
  ? [{ name: "OA-123", amount: "24.00" }]
  : [{ name: "OA-123-A", amount: "10.00" }, { name: "OA-123-B", amount: "14.00" }];

async function call(address, path, json, expected = 200) {
  const response = await fetch(address + path, json === undefined ? undefined : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(json),
  });
  const data = await response.json();
  assert.equal(response.status, expected, JSON.stringify({ path, data }));
  return data;
}

async function postBill(input) {
  const bill = await call(finance, fin + "/invoices/", {
    name: input.name, kind: "vendor", request_uid: randomUUID(), party_uid: party,
    operating_company_uid: company, currency_uid: currency,
    document_date: "2024-03-01", due_date: "2024-03-05",
    lines: [{ description: "Local fixture subscription", unit_price: input.amount }],
  }, 201);
  return call(finance, fin + "/invoices/" + bill.uid + "/post/", { expected_version: bill.version });
}

const runSync = () => call(origin, provider + "/connections/" + connection + "/sync/", {
  binding, date_from: "2024-03-01", date_through: "2024-03-05", request_uid: randomUUID(),
}, 201);

const cacheDir = await mkdtemp(join(tmpdir(), "banking-charge-browser-"));
let siteOrigin;
const host = createServer((_, response) => {
  response.setHeader("Content-Type", "text/html");
  response.end(hostPage(siteOrigin, false));
});
let site, browser;
try {
  host.listen(0, "127.0.0.1");
  await once(host, "listening");
  const hostOrigin = "http://127.0.0.1:" + host.address().port;
  process.env.CONNECTOR_LOCAL_API_ORIGIN = origin;
  process.env.VITE_LOCAL_SITE_HOST_ORIGIN = hostOrigin;
  site = await createVite({ cacheDir, server: { port: 0, hmr: false, watch: null } });
  await site.listen(0);
  siteOrigin = site.resolvedUrls.local[0].replace(/\/$/, "");
  browser = await chromium.launch({ headless: true, executablePath: process.env.CHROME_EXECUTABLE ?? "/opt/google/chrome/chrome" });

  const page = await browser.newPage({ viewport: { width: 1230, height: 920 } });
  page.setDefaultTimeout(20000);
  await page.goto(hostOrigin);
  const frame = page.frameLocator("iframe");
  await frame.getByRole("tab", { name: "Accounts", exact: true }).waitFor();
  await frame.getByRole("tab", { name: "Reconciliation", exact: true }).click();
  await frame.getByRole("button", { name: "Reconciliation settings", exact: true }).click();
  await frame.getByRole("button", { name: "Vendor reconciliation", exact: true }).click();
  await frame.getByRole("option", { name: /^Manual review/ }).click();
  await frame.getByRole("button", { name: "Save reconciliation settings" }).click();
  await frame.getByText("Reconciliation settings saved.").waitFor();
  assert.equal((await call(origin, queue + "settings/")).mode, "manual");

  const run = await runSync();
  const pageOfBookings = await call(origin, provider + "/sync/" + run.uid + "/preview/", { binding, connection_uid: connection });
  const [booking] = pageOfBookings.items;
  assert(booking.bank_charge_uid);
  assert.equal(booking.bank_charge_state, "queued");
  const blocked = await call(origin, api + "/banking/bookings/deliver/", {
    reference: randomUUID(), review: booking.claim_token, commit: booking.commit_claim_token,
  }, 409);
  assert.equal(blocked.error.code, "charge_review_required");
  await runSync();
  const pageOfCharges = await call(origin, queue + "charges/");
  assert.equal(pageOfCharges.pageInfo.totalItems, 1);
  assert.equal(pageOfCharges.items[0].uid, booking.bank_charge_uid);
  assert.equal((await call(origin, api + "/reconciliation/" + randomUUID() + "/charges/" + booking.bank_charge_uid + "/", undefined, 404)).error.code, "unknown_connection");

  await frame.getByRole("button", { name: "Back to reviews", exact: true }).click();
  await frame.getByText(chargeLabel, { exact: true }).click();
  await frame.getByRole("button", { name: "Analyze charge", exact: true }).click();
  await frame.getByText("Retry required", { exact: true }).waitFor();
  const movements = async () => (await call(finance, fin + "/bank-movements/?bank_account_uid=" + account)).items;
  const [movement] = await movements();
  assert.equal(movement.payment_uid, null);
  assert.equal((await call(finance, fin + "/payments/")).items.length, 0);
  await frame.getByRole("button", { name: "Retry", exact: true }).click();
  await frame.getByRole("heading", { name: "Confirm vendor", exact: true }).waitFor();
  assert.equal((await movements())[0].uid, movement.uid);
  await frame.getByRole("textbox", { name: "Vendor name", exact: true }).fill("OpenAI");
  await frame.getByRole("button", { name: "Search vendors", exact: true }).click();
  await frame.getByRole("button", { name: "Vendor", exact: true }).click();
  await frame.getByRole("option", { name: "OpenAI fixture vendor", exact: true }).click();
  await frame.getByRole("checkbox", { name: "Remember this merchant mapping" }).check();
  await frame.getByRole("button", { name: "Confirm vendor", exact: true }).click();
  const detail = queue + "charges/" + booking.bank_charge_uid + "/";
  await frame.getByText("Awaiting bill", { exact: true }).waitFor();
  const waiting = await call(origin, detail);
  assert.equal(waiting.review.vendor.party_uid, party);
  const [registration] = waiting.history.filter(event => event.action === "register");
  assert.equal(registration.result.movement_uid, movement.uid);
  const draft = await Promise.all(fixtures.map(postBill));
  await frame.getByRole("button", { name: "Recheck bills", exact: true }).click();

  const firstBill = fixtures[0];
  const firstAmount = frame.getByRole("textbox", { name: "Allocation for " + firstBill.name, exact: true });
  await firstAmount.fill((Number(firstBill.amount) + 1).toFixed(2));
  const ready = await call(origin, detail);
  const candidate = ready.review.candidate_bills.find(row => row.invoice_uid === draft[0].uid);
  assert.equal(candidate.supplier_reference, firstBill.name);
  assert.equal(candidate.version, draft[0].version);
  await frame.getByRole("button", { name: "Confirm allocation", exact: true }).click();
  await frame.getByRole("alert").filter({ hasText: "An allocation exceeds the bill’s outstanding balance." }).waitFor();
  assert.equal((await call(finance, fin + "/payments/")).items.length, 0);
  await firstAmount.fill(firstBill.amount);
  await frame.getByRole("button", { name: "Confirm allocation", exact: true }).click();
  await frame.getByText("Retry required", { exact: true }).waitFor();
  const [afterLostSettlement] = await movements();
  assert.equal(afterLostSettlement.uid, movement.uid);
  assert(afterLostSettlement.payment_uid);
  const committed = await call(finance, fin + "/payments/" + afterLostSettlement.payment_uid + "/");
  assert.equal(committed.allocations.length, 1);
  await frame.getByRole("button", { name: "Retry", exact: true }).click();
  if (scenario === "split") {
    await frame.getByText("Partially allocated", { exact: true }).waitFor();
    const partial = await call(origin, detail);
    assert.equal(Number(partial.remaining), 14);
    assert.equal(partial.payment_uid, afterLostSettlement.payment_uid);
    assert.equal(partial.history.filter(event => event.action === "settle").length, 1);

    const secondAmount = frame.getByRole("textbox", { name: "Allocation for OA-123-B", exact: true });
    await secondAmount.fill("14.00");
    const secondBill = await call(finance, fin + "/invoices/" + draft[1].uid + "/");
    await call(finance, fin + "/allocations/", {
      request_uid: randomUUID(), invoice_uid: secondBill.uid, payment_uid: partial.payment_uid, amount: "1.00",
      expected_invoice_version: secondBill.version, expected_payment_version: committed.version,
    }, 201);
    await frame.getByRole("button", { name: "Confirm allocation", exact: true }).click();
    await frame.getByText("Finance records changed. Recheck bills before confirming.", { exact: true }).waitFor();
    const afterStale = await call(finance, fin + "/payments/" + partial.payment_uid + "/");
    assert.equal(afterStale.allocations.length, 2);
    assert.equal(Number(afterStale.remaining), 13);
    await frame.getByRole("button", { name: "Recheck bills", exact: true }).click();
    await secondAmount.fill("13.00");
    await frame.getByRole("button", { name: "Confirm allocation", exact: true }).click();
  }
  await frame.getByText("Allocated", { exact: true }).waitFor();
  const allocated = await call(origin, detail);
  assert.equal(allocated.payment_uid, afterLostSettlement.payment_uid);
  assert.equal(Number(allocated.remaining), 0);
  const postedPayment = await call(finance, fin + "/payments/" + allocated.payment_uid + "/");
  assert.equal(postedPayment.kind, "vendor");
  assert.equal(postedPayment.allocations.length, scenario === "single" ? 1 : 3);
  assert.equal((await call(finance, fin + "/payments/")).items.length, 1);
  if (scenario === "single") {
    assert.equal(Number(postedPayment.allocations[0].amount), 24);
    const [settlement] = allocated.history.filter(event => event.action === "settle");
    assert.deepEqual(settlement.result.allocation_uids, [committed.allocations[0].uid]);
  }
  assert(postedPayment.allocations.some(allocation => allocation.uid === committed.allocations[0].uid));
  assert.equal((await movements()).length, 1);
  assert.equal(Number(postedPayment.total), 24);
  for (const bill of draft) assert.equal(Number((await call(finance, fin + "/invoices/" + bill.uid + "/")).remaining), 0);

  const touch = await browser.newPage({ viewport: { width: 390, height: 800 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
  touch.setDefaultTimeout(20000);
  await touch.goto(hostOrigin);
  const mobile = touch.frameLocator("iframe");
  await mobile.getByRole("tab", { name: "Reconciliation", exact: true }).tap();
  await mobile.getByRole("button", { name: "Queue status", exact: true }).tap();
  await mobile.getByRole("option", { name: "Completed", exact: true }).tap();
  await mobile.getByText(chargeLabel, { exact: true }).tap();
  await mobile.getByRole("heading", { name: chargeLabel, exact: true }).waitFor();
  await mobile.getByRole("button", { name: "Back to reviews", exact: true }).tap();
  await mobile.getByText(chargeLabel, { exact: true }).waitFor();
  await mobile.getByRole("tab", { name: "Accounts", exact: true }).tap();
  await mobile.getByRole("region", { name: "Accounts", exact: true }).waitFor();
  console.log("Verified " + scenario + " bill reconciliation on desktop and touch against local Finance.");
} finally {
  await browser?.close();
  await site?.close();
  host.closeAllConnections();
  if (host.listening) await new Promise(resolve => host.close(resolve));
  await rm(cacheDir, { recursive: true, force: true });
}
