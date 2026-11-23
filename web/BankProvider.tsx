import { useRef, useState } from "react";
import { Button, Field, Input } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationCard, ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { ResourcePicker } from "@dev-mainsequence/command-center-sdk/views";

export type Provider = { key: string; adapter_key: string; label: string; mode: string };
export type BankGrant = { uid: string; source_uid: string; state: string; generation: number; masked_label?: string; adapter_key?: string };
export type ConnectorRequest = <T,>(path: string, data?: object | FormData, signal?: AbortSignal) => Promise<T>;
type Choice = { key: string; name: string };
type Account = { uid: string; masked_label: string };
type Attempt = { uid: string; state: string; authorization_url?: string };
type Consent = Attempt & { accounts?: { key: string; masked_label: string | null; currency_code: string }[] };

export function BankProvider({ provider, binding, companyUid, canConfigure, connector, grants, busy, run, onGrant, onPreview }: {
  provider: Provider;
  binding: string;
  companyUid: string;
  canConfigure: boolean;
  connector: ConnectorRequest;
  grants: BankGrant[];
  busy: boolean;
  run: (action: () => Promise<void>) => Promise<void>;
  onGrant: (grant: BankGrant) => void;
  onPreview: (path: string, connection: string) => Promise<void>;
}) {
  const [country, setCountry] = useState("AT");
  const [banks, setBanks] = useState<Choice[]>([]);
  const [bank, setBank] = useState("");
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [consent, setConsent] = useState<Consent | null>(null);
  const [providerAccount, setProviderAccount] = useState("");
  const [grantUid, setGrantUid] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateThrough, setDateThrough] = useState("");
  const [receipt, setReceipt] = useState("");
  const startRequest = useRef<string | null>(null);
  const cancelRequest = useRef<string | null>(null);
  const openRequest = useRef<string | null>(null);
  const syncRequest = useRef<{ window: string; uid: string } | null>(null);
  const scope = { binding };
  const prefix = "/banking/providers/" + encodeURIComponent(provider.key);
  const query = "?binding=" + encodeURIComponent(binding);
  const companyQuery = query + "&operating_company_uid=" + encodeURIComponent(companyUid);
  const active = grants.filter(item => item.adapter_key === provider.adapter_key && item.state === "active");
  const chosenGrant = active.find(item => item.uid === grantUid) ?? active[0];

  async function listBanks() {
    const result = await connector<{ items: Choice[] }>(prefix + "/banks/" + companyQuery + "&country=" + encodeURIComponent(country));
    setBanks(result.items); setBank(result.items.length === 1 ? result.items[0].key : "");
    startRequest.current = null;
  }

  async function start() {
    startRequest.current ??= crypto.randomUUID();
    const result = await connector<Attempt>(prefix + "/authorizations/", {
      ...scope, operating_company_uid: companyUid, country, bank, request_uid: startRequest.current,
    });
    setAttempt(result); setConsent(null); setProviderAccount(""); setReceipt("");
  }

  function clearAttempt() {
    setAttempt(null); setConsent(null); setProviderAccount("");
    startRequest.current = null; cancelRequest.current = null; openRequest.current = null;
  }

  async function resume() {
    const result = await connector<{ attempt: Attempt | null }>(prefix + "/authorizations/" + companyQuery);
    clearAttempt();
    setAttempt(result.attempt);
    setReceipt(result.attempt ? "" : "No unfinished bank authorization.");
  }

  async function check() {
    if (!attempt) return;
    const updated = await connector<Consent>(prefix + "/authorizations/" + attempt.uid + "/" + query);
    setConsent(updated);
    setProviderAccount(updated.accounts?.length === 1 ? updated.accounts[0].key : "");
  }

  async function cancel() {
    if (!attempt) return;
    cancelRequest.current ??= crypto.randomUUID();
    setAttempt({ uid: attempt.uid, state: "cancelling" });
    setConsent(null); setProviderAccount("");
    await connector<Attempt>(prefix + "/authorizations/" + attempt.uid + "/cancel/", {
      ...scope, request_uid: cancelRequest.current,
    });
    clearAttempt();
    setReceipt("Bank authorization cancelled.");
  }

  async function openAccount() {
    if (!attempt || !providerAccount) return;
    const target = prefix + "/authorizations/" + attempt.uid;
    const source = await connector<{ uid: string }>(target + "/account/", { ...scope, account_key: providerAccount });
    openRequest.current ??= crypto.randomUUID();
    const grant = await connector<BankGrant>(target + "/grant/", {
      ...scope, source_account_uid: source.uid, request_uid: openRequest.current,
    });
    onGrant({ ...grant, adapter_key: provider.adapter_key });
    setGrantUid(grant.uid); clearAttempt(); setReceipt("Bank connection is active.");
  }

  async function sync() {
    if (!chosenGrant) return;
    const window = [chosenGrant.uid, dateFrom, dateThrough].join("/");
    if (syncRequest.current?.window !== window) syncRequest.current = { window, uid: crypto.randomUUID() };
    const result = await connector<{ uid: string; diagnostics: Record<string, number> }>(
      prefix + "/connections/" + chosenGrant.uid + "/sync/",
      { ...scope, date_from: dateFrom, date_through: dateThrough, request_uid: syncRequest.current.uid },
    );
    await onPreview(prefix + "/sync/" + result.uid + "/preview/", chosenGrant.uid);
    setReceipt(result.diagnostics.eligible ? "Bookings are ready for review." : "No eligible bookings in this window.");
    syncRequest.current = null;
  }

  return <ApplicationCard header={<h2>{provider.label}{provider.mode === "sandbox" ? " sandbox" : ""}</h2>}>
    <ApplicationPageStack>
      {receipt && <p role="status">{receipt}</p>}
      {canConfigure && companyUid && !attempt && <>
        <Button variant="secondary" disabled={busy} onClick={() => void run(resume)}>Resume bank authorization</Button>
        <Field label="Bank country code">
          <Input maxLength={2} value={country} onChange={event => { setCountry(event.target.value.toUpperCase()); setBanks([]); setBank(""); }} />
        </Field>
        <Button disabled={busy || !/^[A-Z]{2}$/.test(country)} onClick={() => void run(listBanks)}>Find business banks</Button>
        {banks.length > 0 && <>
          <Field label="Business bank"><ResourcePicker ariaLabel="Business bank" fullWidth value={bank}
            options={banks.map(item => ({ label: item.name, value: item.key }))}
            onValueChange={value => { setBank(value); startRequest.current = null; }} /></Field>
          <Button disabled={busy || !bank} onClick={() => void run(start)}>Connect bank account</Button>
        </>}
      </>}
      {canConfigure && attempt && <>
        {!consent?.accounts?.length && attempt.authorization_url &&
          <a href={attempt.authorization_url} target="_blank" rel="noreferrer noopener">Authorize at the bank</a>}
        {attempt.state !== "cancelling" && <Button disabled={busy} onClick={() => void run(check)}>Check connection</Button>}
        <Button variant="secondary" disabled={busy} onClick={() => void run(cancel)}>
          {attempt.state === "cancelling" ? "Retry authorization cancellation" : "Cancel bank authorization"}
        </Button>
        {consent && <p role="status">Consent {consent.state}.</p>}
        {consent?.accounts?.length ? <>
          <Field label="Approved provider account"><ResourcePicker ariaLabel="Approved provider account" fullWidth value={providerAccount}
            options={consent.accounts.map(row => ({ value: row.key, label: (row.masked_label ?? "Bank account") + " · " + row.currency_code }))}
            onValueChange={setProviderAccount} /></Field>
          <Button disabled={busy || !providerAccount} onClick={() => void run(openAccount)}>Open bank connection</Button>
        </> : null}
        {consent && ["error", "expired", "revoked", "cancelled"].includes(consent.state) &&
          <Button disabled={busy} onClick={clearAttempt}>Start fresh consent</Button>}
      </>}
      {chosenGrant && <>
        {active.length > 1 && <Field label="Bank connection"><ResourcePicker ariaLabel="Bank connection" fullWidth
          value={chosenGrant.uid} onValueChange={setGrantUid}
          options={active.map(row => ({ value: row.uid, label: row.masked_label ?? provider.label }))} /></Field>}
        <Field label="Bookings from"><Input type="date" value={dateFrom} onChange={event => setDateFrom(event.target.value)} /></Field>
        <Field label="Bookings through"><Input type="date" value={dateThrough} onChange={event => setDateThrough(event.target.value)} /></Field>
        <Button pending={busy} disabled={!dateFrom || !dateThrough || dateFrom > dateThrough} onClick={() => void run(sync)}>Sync and preview</Button>
      </>}
    </ApplicationPageStack>
  </ApplicationCard>;
}
