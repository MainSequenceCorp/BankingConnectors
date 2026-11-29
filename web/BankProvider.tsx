import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Badge, Button, Input, type ButtonSize } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationCard, ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { ResourceIconLabelCell } from "@dev-mainsequence/command-center-sdk/views";
import { AccountList } from "./AccountList";
import type { SyncConfiguration } from "./SyncConfiguration";
import { BankCountry } from "./BankCountry";
import { FieldPicker, FormField } from "./FormField";
import { BankingRequestError, type ConnectorRequest } from "./transport";

export type Provider = { key: string; adapter_key: string; mode: string };
export type BankGrant = {
  uid: string; source_uid: string; state: string; generation: number; masked_label?: string; adapter_key?: string; mode?: string;
  linked_at?: string | null; last_synced_at?: string | null; has_synced?: boolean;
  sync_configuration?: SyncConfiguration;
  schedule_revision?: string | null;
  latest_run_uid?: string | null; bank_name?: string;
  last_window?: { start: string; end: string; run_uid: string } | null;
};
type Choice = { key: string; name: string };
type Attempt = { uid: string; state: string; authorization_url?: string; approved_source_uid?: string };
type AuthorizedAccount = {
  key: string;
  masked_label: string | null;
  currency_code: string;
  holder_name?: string | null;
  account_kind?: "current" | null;
  holder_type?: "personal" | "business" | null;
};
type Consent = Attempt & { bank_name?: string | null; accounts?: AuthorizedAccount[] };
type ApprovalCheckIssue = { message: string; stopped: boolean };
type LinkOptions = {
  currency_code: string;
  approved_account_key?: string;
  approved_account_label?: string | null;
  approved_account_currency_code?: string | null;
};
type LinkOptionsLoad = {
  attemptUid: string;
  revision: number;
  options: LinkOptions | null;
};

const approvalCheckInterval = 8000;
const endedApproval = new Set(["error", "expired", "revoked", "cancelled"]);

export function BankProvider({ provider, binding, companyUid, companyPicker, countries, connector, busy, actionSize, run, onConnected, openInCommandCenter }: {
  provider: Provider;
  binding: string;
  companyUid: string;
  companyPicker: ReactNode;
  countries: string[];
  connector: ConnectorRequest;
  busy: boolean;
  actionSize: ButtonSize;
  run: (action: () => Promise<void>) => Promise<void>;
  onConnected: (grant: BankGrant) => void;
  openInCommandCenter?: (url: string, signal: AbortSignal) => Promise<boolean>;
}) {
  const [country, setCountry] = useState("AT");
  const [banks, setBanks] = useState<Choice[] | null>(null);
  const [bank, setBank] = useState("");
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [consent, setConsent] = useState<Consent | null>(null);
  const [lookup, setLookup] = useState<"loading" | "ready" | "failed">("loading");
  const [lookupRevision, setLookupRevision] = useState(0);
  const [popupBlocked, setPopupBlocked] = useState(false);
  const [openingApproval, setOpeningApproval] = useState(false);
  const [handoff, setHandoff] = useState<"opening" | "opened" | "retry">();
  const [approvalIssue, setApprovalIssue] = useState<ApprovalCheckIssue>();
  const [linkOptionsLoad, setLinkOptionsLoad] = useState<LinkOptionsLoad>();
  const [linkOptionsRevision, setLinkOptionsRevision] = useState(0);
  const [linking, setLinking] = useState<string | null>(null);
  const [linkError, setLinkError] = useState("");
  const [receipt, setReceipt] = useState("");
  const startRequest = useRef<string | null>(null);
  const cancelRequest = useRef<string | null>(null);
  const linkRequests = useRef(new Map<string, string>());
  const linkInFlight = useRef(false);
  const connecting = useRef(false);
  const openingTab = useRef<Window | null>(null);
  const bankTab = useRef<Window | null>(null);
  const handoffRequest = useRef<AbortController | null>(null);
  const scope = { binding };
  const prefix = "/banking/providers/" + encodeURIComponent(provider.key);
  const query = "?binding=" + encodeURIComponent(binding);
  const companyQuery = query + "&operating_company_uid=" + encodeURIComponent(companyUid);
  const approvedSourceUid = attempt?.approved_source_uid;
  const pendingApproval = attempt?.state === "pending" && (!consent || consent.state === "pending");
  const checkApprovalUid = pendingApproval && !approvalIssue?.stopped ? attempt?.uid : undefined;
  const accounts = consent?.accounts ?? [];
  const linkOptionsUid = (approvedSourceUid || accounts.length > 0) ? attempt?.uid : undefined;
  const currentOptionsLoad = linkOptionsUid && linkOptionsLoad?.attemptUid === linkOptionsUid &&
    linkOptionsLoad.revision === linkOptionsRevision ? linkOptionsLoad : undefined;
  const linkOptions = currentOptionsLoad?.options;
  const savedAccountKey = linkOptions?.approved_account_key;
  const savedChoiceId = savedAccountKey ?? approvedSourceUid ?? (linkOptions?.approved_account_currency_code ? attempt?.uid : undefined);
  let accountChoices = accounts;
  if (savedChoiceId && linkOptions) {
    accountChoices = [accounts.find(account => account.key === savedAccountKey) ?? {
      key: savedChoiceId,
      masked_label: linkOptions.approved_account_label ?? null,
      currency_code: linkOptions.approved_account_currency_code ?? "",
    }];
  }
  const showAccessExplanation = !approvedSourceUid && consent?.state !== "active" && attempt?.state !== "cancelling";
  const showConnect = attempt
    ? attempt.state === "creating" || (pendingApproval && Boolean(attempt.authorization_url) && !popupBlocked && !openInCommandCenter)
    : !!banks?.length;
  const setupHeading = attempt ? "Bank authorization" : "Find your bank";

  const restoreAttempt = useCallback((saved: Consent | null) => {
    setAttempt(saved);
    if (saved?.state === "active") setConsent(saved);
  }, []);

  useEffect(() => {
    if (!companyUid) return;
    const controller = new AbortController();
    void connector<{ attempt: Consent | null }>(prefix + "/authorizations/" + companyQuery, undefined, controller.signal)
      .then(result => {
        if (controller.signal.aborted) return;
        restoreAttempt(result.attempt);
        setLookup("ready");
      }).catch(() => {
        if (!controller.signal.aborted) setLookup("failed");
      });
    return () => controller.abort();
  }, [companyUid, companyQuery, connector, lookupRevision, prefix, restoreAttempt]);

  useEffect(() => {
    if (!linkOptionsUid) return;
    const controller = new AbortController();
    void connector<LinkOptions>(
      prefix + "/authorizations/" + linkOptionsUid + "/link-options/" + query, undefined, controller.signal,
    ).then(options => {
      if (!controller.signal.aborted) setLinkOptionsLoad({ attemptUid: linkOptionsUid, revision: linkOptionsRevision, options });
    }).catch(() => {
      if (!controller.signal.aborted) setLinkOptionsLoad({ attemptUid: linkOptionsUid, revision: linkOptionsRevision, options: null });
    });
    return () => controller.abort();
  }, [connector, linkOptionsRevision, linkOptionsUid, prefix, query]);

  useEffect(() => () => {
    openingTab.current?.close();
    openingTab.current = null;
    handoffRequest.current?.abort();
  }, []);

  useEffect(() => {
    if (!checkApprovalUid) return;
    const controller = new AbortController();
    let checking = false;
    async function check() {
      if (checking || controller.signal.aborted || document.visibilityState !== "visible") return;
      checking = true;
      try {
        const updated = await connector<Consent>(prefix + "/authorizations/" + checkApprovalUid + "/" + query, undefined, controller.signal);
        if (controller.signal.aborted) return;
        if (endedApproval.has(updated.state)) {
          handoffRequest.current?.abort();
          setHandoff(undefined);
          setAttempt(null); setConsent(null); setPopupBlocked(false); setApprovalIssue(undefined);
          bankTab.current = null; startRequest.current = null;
          setReceipt("Bank approval ended. You can connect again.");
          return;
        }
        setApprovalIssue(undefined);
        setConsent(updated);
      } catch (error) {
        if (controller.signal.aborted) return;
        const stopped = error instanceof BankingRequestError && [403, 404, 409].includes(error.status);
        const message = stopped ? error.message : "Could not check bank approval. Banking will try again.";
        setApprovalIssue({ message, stopped });
      } finally {
        checking = false;
      }
    }
    const interval = window.setInterval(() => void check(), approvalCheckInterval);
    document.addEventListener("visibilitychange", check);
    window.addEventListener("focus", check);
    void check();
    return () => {
      controller.abort();
      window.clearInterval(interval);
      document.removeEventListener("visibilitychange", check);
      window.removeEventListener("focus", check);
    };
  }, [checkApprovalUid, connector, prefix, query]);

  async function listBanks() {
    setBanks(null);
    setBank("");
    const result = await connector<{ items: Choice[] }>(prefix + "/banks/" + companyQuery + "&country=" + encodeURIComponent(country));
    setBanks([...result.items].sort((left, right) => left.name.localeCompare(right.name)));
    setBank(result.items.length === 1 ? result.items[0].key : "");
    startRequest.current = null;
  }

  async function requestBankPage(url: string) {
    if (!openInCommandCenter || handoffRequest.current) return;
    const controller = new AbortController();
    handoffRequest.current = controller;
    setHandoff("opening");
    try {
      const opened = await openInCommandCenter(url, controller.signal);
      if (!controller.signal.aborted) setHandoff(opened ? "opened" : "retry");
    } catch {
      if (!controller.signal.aborted) setHandoff("retry");
    } finally {
      handoffRequest.current = null;
    }
  }

  function connect() {
    if (busy || connecting.current || lookup === "loading" || (!attempt && !bank)) return;
    if (bankTab.current && !bankTab.current.closed) {
      bankTab.current.focus();
      setApprovalIssue(undefined);
      return;
    }
    connecting.current = true;
    setOpeningApproval(true);
    // Reserve the tab during the click so the browser preserves the user gesture.
    const popup = openInCommandCenter ? null : window.open("about:blank", "_blank");
    if (popup) {
      popup.opener = null;
      openingTab.current = popup;
    }
    setPopupBlocked(false);
    void run(async () => {
      try {
        let current = attempt;
        if (!current && lookup === "failed") {
          const saved = await connector<{ attempt: Consent | null }>(prefix + "/authorizations/" + companyQuery);
          setLookup("ready");
          if (saved.attempt) {
            restoreAttempt(saved.attempt);
            return;
          }
        }
        if (!current) {
          startRequest.current ??= crypto.randomUUID();
          current = await connector<Attempt>(prefix + "/authorizations/", {
            ...scope, operating_company_uid: companyUid, country, bank, request_uid: startRequest.current,
          });
        } else if (current.state === "creating" || !current.authorization_url) {
          current = await connector<Attempt>(prefix + "/authorizations/" + current.uid + "/resume/", scope);
        }
        setAttempt(current);
        setConsent(null);
        setApprovalIssue(undefined);
        setReceipt("");
        if (!current.authorization_url) return;
        if (openInCommandCenter) {
          await requestBankPage(current.authorization_url);
        } else if (popup && !popup.closed) {
          popup.location.replace(current.authorization_url);
          bankTab.current = popup;
          openingTab.current = null;
        } else {
          setPopupBlocked(true);
        }
      } catch (error) {
        if (error instanceof BankingRequestError && error.authorizationRejected) clearAttempt();
        throw error;
      } finally {
        openingTab.current?.close();
        openingTab.current = null;
        connecting.current = false;
        setOpeningApproval(false);
      }
    });
  }

  function clearAttempt() {
    handoffRequest.current?.abort();
    setAttempt(null); setConsent(null); setLinkOptionsLoad(undefined);
    setApprovalIssue(undefined); setPopupBlocked(false); setLinkError("");
    setHandoff(undefined);
    bankTab.current = null;
    startRequest.current = null; cancelRequest.current = null;
    linkRequests.current.clear();
  }

  async function cancel() {
    if (!attempt) return;
    cancelRequest.current ??= crypto.randomUUID();
    setAttempt({ uid: attempt.uid, state: "cancelling" });
    setConsent(null);
    await connector<Attempt>(prefix + "/authorizations/" + attempt.uid + "/cancel/", {
      ...scope, request_uid: cancelRequest.current,
    });
    bankTab.current?.close();
    clearAttempt();
    setReceipt("Bank authorization cancelled.");
  }

  function selectAccount(account: AuthorizedAccount) {
    if (busy || linkInFlight.current || !attempt || !linkOptions) return;
    linkInFlight.current = true;
    const intent = JSON.stringify([attempt.uid, account.key]);
    const requestUid = linkRequests.current.get(intent) ?? crypto.randomUUID();
    linkRequests.current.set(intent, requestUid);
    setLinking(account.key);
    setLinkError("");
    void run(async () => {
      try {
        const grant = await connector<BankGrant>(prefix + "/authorizations/" + attempt.uid + "/link/", {
          ...scope, ...(savedChoiceId && !savedAccountKey ? {} : { account_key: account.key }), bank_account_uid: null, request_uid: requestUid,
        });
        if (grant.state !== "active") throw new Error("Couldn’t connect this account. Try again.");
        clearAttempt();
        setReceipt("");
        onConnected(grant);
      } catch (error) {
        setLinkError(error instanceof Error ? error.message : "Couldn’t connect this account. Try again.");
        setLinkOptionsRevision(current => current + 1);
      } finally {
        linkInFlight.current = false;
        setLinking(null);
      }
    });
  }

  if (linkOptionsUid) {
    return <ApplicationPageStack>
      {companyPicker}
      <AccountList id="authorized-accounts" title="Choose an account to connect" rows={accountChoices} getId={account => account.key}
        headerAction={<div className="banking-actions"><Badge variant="secondary">Read-only</Badge>
          {provider.mode === "sandbox" && <Badge variant="warning">Test mode</Badge>}</div>}
        empty={currentOptionsLoad?.options === null ? "Bank account details unavailable" : "Checking bank accounts…"}
        columns={[
          { id: "account", header: "Account", importance: "primary", renderCell: account =>
            <ResourceIconLabelCell label={account.masked_label || "Bank account"} meta={consent?.bank_name} /> },
          { id: "holder", header: "Account holder", importance: "secondary", renderCell: account =>
            <ResourceIconLabelCell label={account.holder_name || "Unavailable"}
              meta={account.holder_type === "personal" ? "Personal" : account.holder_type === "business" ? "Business" : undefined} /> },
          { id: "type", header: "Account type", importance: "secondary", getValue: account =>
            account.account_kind === "current" ? "Current account" : "Unavailable" },
          { id: "currency", header: "Currency", importance: "secondary", getValue: account => account.currency_code },
          { id: "link", header: "Action", importance: "secondary", renderCell: account => {
            const mismatch = Boolean(linkOptions && account.currency_code && account.currency_code !== linkOptions.currency_code);
            const label = account.masked_label || account.holder_name || "Bank account";
            return <div>
              <Button size={actionSize} disabled={busy || !linkOptions || mismatch} pending={linking === account.key}
                aria-label={`Link account ${label}`} onClick={() => selectAccount(account)}>Link account</Button>
              {mismatch && <p>This company uses {linkOptions?.currency_code}.</p>}
            </div>;
          } },
        ]} />
      {currentOptionsLoad?.options === null && <div className="banking-actions">
        <span role="alert">Couldn’t check your bank accounts.</span>
        <Button size={actionSize} variant="ghost" disabled={busy}
          onClick={() => setLinkOptionsRevision(current => current + 1)}>Retry</Button>
      </div>}
      {linkError && <p role="alert">{linkError}</p>}
      <div className="banking-actions"><Button size={actionSize} variant="ghost" disabled={busy}
        onClick={() => void run(cancel)}>Cancel bank authorization</Button></div>
    </ApplicationPageStack>;
  }

  return <>
    {receipt && <p role="status">{receipt}</p>}
    <ApplicationCard
      header={<><h2>{setupHeading}</h2><Badge variant="secondary">Read-only</Badge></>}
      footer={attempt || showConnect ? <div className="banking-actions">
        {openingApproval && handoff !== "opening" && <span role="status">Waiting for the bank approval page…</span>}
        {showConnect && <Button size={actionSize} variant="primary" disabled={busy || (!attempt && (!bank || lookup === "loading"))}
          onClick={connect}>Connect</Button>}
        {openInCommandCenter && pendingApproval && attempt.authorization_url && <Button size={actionSize} variant="primary"
          disabled={busy || handoff === "opening"} onClick={() => void requestBankPage(attempt.authorization_url!)}>
          Open bank page
        </Button>}
        {attempt && <Button size={actionSize} variant="ghost" disabled={busy || handoff === "opening"} onClick={() => void run(cancel)}>
          {attempt.state === "cancelling" ? "Retry authorization cancellation" : "Cancel bank authorization"}
        </Button>}
      </div> : undefined}
    >
      {provider.mode === "sandbox" && <div><Badge variant="warning">Test mode</Badge></div>}
      {showAccessExplanation && <p>
        Your bank may grant access to account details, balances, and transactions. Banking cannot move money. Banking reads account
        details so you can choose an account. You choose which dates to sync and which transactions to send to Finance.
      </p>}
      {companyPicker}
      {companyUid && !attempt && <>
        <BankCountry country={country} countries={countries} disabled={busy} onChange={value => {
          setCountry(value); setBanks(null); setBank(""); startRequest.current = null;
        }} />
        <div className="banking-actions"><Button size={actionSize} variant={banks?.length ? "ghost" : "primary"} disabled={busy || !/^[A-Z]{2}$/.test(country)}
          onClick={() => void run(listBanks)}>Find business banks</Button></div>
        {banks?.length === 0 && <p role="status">No business banks available for this country.</p>}
        {!!banks?.length && <FormField label="Business bank" help="Choose the bank where you hold this business account." disabled={busy}>
          <FieldPicker ariaLabel="Business bank" fullWidth searchable value={bank || null}
            placeholder="Search for your bank"
            options={banks.map(item => ({ label: item.name, value: item.key }))}
            onValueChange={value => { setBank(value); startRequest.current = null; }} />
        </FormField>}
        {lookup === "loading" && <p role="status">Checking for an existing connection…</p>}
        {lookup === "failed" && <div className="banking-actions">
          <span role="status">Couldn’t check for an existing bank approval.</span>
          <Button size={actionSize} variant="ghost" disabled={busy} onClick={() => {
            setLookup("loading"); setLookupRevision(current => current + 1);
          }}>Retry</Button>
        </div>}
      </>}
      {pendingApproval && !approvalIssue?.stopped && <p role="status">{attempt.authorization_url
        ? openInCommandCenter && handoff !== "opened"
          ? handoff === "opening" ? "Confirm opening the bank page in Command Center."
            : handoff === "retry" ? "The bank page did not open. Choose Open bank page to try again."
              : "Open the bank page to approve the connection."
          : "Approve the connection in the bank tab. Banking checks for approval automatically."
        : "Checking your existing bank approval…"}</p>}
      {approvalIssue && <p role="status">{approvalIssue.message}</p>}
      {pendingApproval && popupBlocked && attempt.authorization_url && <p>
        Your browser blocked the bank tab. <a href={attempt.authorization_url} target="_blank" rel="noreferrer noopener"
          onClick={() => { setPopupBlocked(false); setApprovalIssue(undefined); }}>Open bank page</a>
      </p>}
      {!approvedSourceUid && consent?.state === "active" && !accounts.length &&
        <p role="status">The bank approved access but returned no accounts.</p>}
    </ApplicationCard>
  </>;
}

export function BankTransactionSync({
  provider, binding, connector, grant, busy, actionSize, run, onPreview,
}: {
  provider: Provider;
  binding: string;
  connector: ConnectorRequest;
  grant: BankGrant;
  busy: boolean;
  actionSize: ButtonSize;
  run: (action: () => Promise<void>) => Promise<void>;
  onPreview: (path: string) => Promise<void>;
}) {
  const [{ dateFrom, dateThrough }, setDates] = useState(() => {
    const date = new Date();
    date.setDate(date.getDate() - 1);
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    const yesterday = [year, month, day].join("-");
    return { dateFrom: yesterday, dateThrough: yesterday };
  });
  const [receipt, setReceipt] = useState("");
  const syncRequest = useRef<{ window: string; uid: string } | null>(null);
  const prefix = "/banking/providers/" + encodeURIComponent(provider.key);

  async function sync() {
    const window = [grant.uid, dateFrom, dateThrough].join("/");
    if (syncRequest.current?.window !== window) syncRequest.current = { window, uid: crypto.randomUUID() };
    const result = await connector<{ uid: string; diagnostics: Record<string, number> }>(
      prefix + "/connections/" + grant.uid + "/sync/",
      { binding, date_from: dateFrom, date_through: dateThrough, request_uid: syncRequest.current.uid },
    );
    await onPreview(prefix + "/sync/" + result.uid + "/preview/");
    setReceipt(result.diagnostics.eligible ? "Bookings are ready for review." : "No eligible bookings in this window.");
    syncRequest.current = null;
  }

  return <>
    {receipt && <p role="status">{receipt}</p>}
    <ApplicationCard
      header={<><h2>Sync bank transactions</h2><Badge variant="secondary">Read-only</Badge></>}
      footer={<Button size={actionSize} variant="primary" pending={busy} disabled={!dateFrom || !dateThrough || dateFrom > dateThrough}
        onClick={() => void run(sync)}>Sync and preview</Button>}
    >
      <FormField label="Bookings from" help="Choose the first booking date to include.">
        <Input type="date" value={dateFrom} onChange={event => setDates({ dateFrom: event.target.value, dateThrough })} />
      </FormField>
      <FormField label="Bookings through" help="Choose the last booking date to include, on or after the first date.">
        <Input type="date" value={dateThrough} onChange={event => setDates({ dateFrom, dateThrough: event.target.value })} />
      </FormField>
    </ApplicationCard>
  </>;
}
