import { useEffect, useMemo, useState } from "react";
import { Button, type ButtonSize } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationCard, ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { defineResourceApplication, type ResourceListResult } from "@dev-mainsequence/command-center-sdk/resource";
import { ResourceDetailShell, ResourceIconLabelCell, ResourceListPage } from "@dev-mainsequence/command-center-sdk/views";
import { AccountTime } from "./AccountList";
import type { BankGrant } from "./BankProvider";
import { ChargeStatus, chargeLabel, type ChargeRow } from "./ChargeStatus";
import { ChargeReview } from "./ChargeReview";
import { FieldPicker, FormField } from "./FormField";
import type { ConnectorRequest } from "./transport";

type Mode = "off" | "manual" | "register" | "automatic";
type Settings = { mode: Mode; generation: number; next_check?: string };
type Alias = { uid: string; example: string; party_label: string; confirmed_at: string };
const modes = [
  { value: "off", label: "Off" },
  { value: "manual", label: "Manual review", meta: "Save booked debits for review. A person starts Finance registration." },
  { value: "register", label: "Automatic registration", meta: "Register booked debits and recheck bills. A person confirms payments." },
  { value: "automatic", label: "Automatic exact matches", meta: "Apply a unique full-balance match with a trusted bank reference." },
] as const;

function MerchantMappings({ base, request, size }: { base: string; request: ConnectorRequest; size: ButtonSize }) {
  const [page, setPage] = useState(0);
  const [result, setResult] = useState<{ items: Alias[]; has_next: boolean }>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError(""); setResult(undefined);
    void request<NonNullable<typeof result>>(base + "merchant-mappings/?page_index=" + page, undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setResult(data); })
      .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [base, page, request, refresh]);
  return <ApplicationCard header={<h3>Merchant mappings</h3>}>
    {error ? <p role="alert">{error} <Button size={size} onClick={() => setRefresh(value => value + 1)}>Retry</Button></p>
      : !result ? <p role="status">Loading merchant mappings…</p>
      : result.items.length ? <dl className="banking-facts">{result.items.map(alias =>
        <div key={alias.uid}><dt>{alias.example}</dt><dd>{alias.party_label} · <AccountTime value={alias.confirmed_at} fallback="Date unavailable" /></dd></div>
      )}</dl> : <p>No merchant mappings have been confirmed for this company and bank feed.</p>}
    {result?.items.length ? <p>To correct a mapping, search for the correct vendor in an open charge with that descriptor.</p> : null}
    {(page > 0 || result?.has_next) && <div className="banking-actions">
      <Button size={size} disabled={page === 0} onClick={() => setPage(page - 1)}>Previous mappings</Button>
      <Button size={size} disabled={!result?.has_next} onClick={() => setPage(page + 1)}>Next mappings</Button>
    </div>}
  </ApplicationCard>;
}

function AccountQueue({ grant, request, size, openUid, open }: {
  grant: BankGrant; request: ConnectorRequest; size: ButtonSize;
  openUid?: string; open: (uid?: string) => void;
}) {
  const base = "/reconciliation/" + grant.uid + "/";
  const [settings, setSettings] = useState<Settings>();
  const [mode, setMode] = useState<Mode>("off");
  const [section, setSection] = useState<"queue" | "settings" | "mappings">("queue");
  const [filter, setFilter] = useState("open");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [reload, setReload] = useState(0);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    void request<Settings>(base + "settings/", undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) { setSettings(data); setMode(data.mode); } })
      .catch(cause => { if (!controller.signal.aborted) { setError(cause.message); setSettings(undefined); } });
    return () => controller.abort();
  }, [base, request, reload]);
  const definition = useMemo(() => defineResourceApplication<ChargeRow, string>({
    id: "vendor-charge-queue", label: "Vendor charges", itemLabel: "charge", getId: row => row.uid,
    adapter: { list: ({ pageIndex, pageSize, signal }) => request<ResourceListResult<ChargeRow>>(
      base + "charges/?" + new URLSearchParams({ page_index: String(pageIndex), page_size: String(pageSize), state: filter }),
      undefined, signal,
    ) },
    columns: [
      { id: "merchant", header: "Bank descriptor", importance: "primary", renderCell: row =>
        <ResourceIconLabelCell label={chargeLabel(row)} meta={row.booking_date} /> },
      { id: "amount", header: "Amount", importance: "secondary", renderCell: row => row.signed_amount + " " + row.currency_code },
      { id: "state", header: "Review", importance: "secondary", renderCell: row => <ChargeStatus state={row.state} /> },
    ],
  }), [base, filter, request]);
  async function run(action: () => Promise<void>) {
    setBusy(true); setError(""); setNotice("");
    try { await action(); setRevision(value => value + 1); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Banking could not complete this request."); }
    finally { setBusy(false); }
  }
  return <ApplicationPageStack>
    {error && <div role="alert" className="banking-actions">{error}
      {!settings && <Button size={size} onClick={() => setReload(value => value + 1)}>Retry</Button>}</div>}
    {!settings && !error && <p role="status">Checking Finance reconciliation…</p>}
    {notice && <p role="status">{notice}</p>}
    {settings && <>
      {!openUid && <div className="banking-actions">
        {section !== "queue" && <Button size={size} onClick={() => { setSection("queue"); setRevision(value => value + 1); }}>Back to reviews</Button>}
        {section !== "settings" && <Button size={size} onClick={() => setSection("settings")}>Reconciliation settings</Button>}
        {section !== "mappings" && <Button size={size} onClick={() => setSection("mappings")}>Merchant mappings</Button>}
      </div>}
      <div hidden={Boolean(openUid) || section !== "queue"}>
        <ResourceListPage key={filter} embedded definition={definition} refreshKey={revision} refreshable
          searchable={false} pageSize={20} onRowActivate={row => open(row.uid)}
          headerAccessory={<FormField label="Queue status"><FieldPicker fullWidth
            value={filter} onValueChange={setFilter}
            options={[{ value: "open", label: "Needs review" }, { value: "awaiting_bill", label: "Awaiting bill" },
              { value: "retry", label: "Retry required" }, { value: "completed", label: "Completed" }, { value: "all", label: "All charges" }]} /></FormField>}
          emptyContent={settings.mode === "off" ? "Enable vendor reconciliation in Reconciliation settings to collect booked debits."
            : "No charges match this view. Sync transactions from Accounts to collect new booked debits."} />
      </div>
      {!openUid && section === "settings" && <ApplicationCard header={<h3>Reconciliation settings</h3>}>
        <ApplicationPageStack>
          <FormField label="Vendor reconciliation" disabled={busy}>
            <FieldPicker fullWidth value={mode} onValueChange={value => setMode(value as Mode)} options={modes} />
          </FormField>
          <dl className="banking-facts"><dt>Next check</dt><dd>
            <AccountTime value={settings.next_check} fallback="No check scheduled" />
          </dd></dl>
          <div className="banking-actions">
            <Button size={size} pending={busy} disabled={settings.mode === mode} onClick={() => void run(async () => {
              const data = await request<Settings>(base + "settings/", { mode, expected_generation: settings.generation });
              setSettings(data); setNotice("Reconciliation settings saved.");
            })}>Save reconciliation settings</Button>
            {settings.mode !== "off" && <Button size={size} disabled={busy} onClick={() => void run(async () => {
              const data = await request<{ charge: ChargeRow | null }>(base + "analyze/", {});
              if (data.charge) { open(data.charge.uid); setSection("queue"); }
              else setNotice("No charges are due for analysis.");
            })}>Analyze now</Button>}
          </div>
        </ApplicationPageStack>
      </ApplicationCard>}
      {!openUid && section === "mappings" && <MerchantMappings base={base} request={request} size={size} />}
      {openUid && <ChargeReview key={openUid} base={base} uid={openUid} enabled={settings.mode !== "off"}
        request={request} size={size} back={() => open()} changed={() => setRevision(value => value + 1)} />}
    </>}
  </ApplicationPageStack>;
}

export function ChargeReconciliation({ accounts, label, accountUid, selectAccount, chargeUid, open, request, size }: {
  accounts: BankGrant[]; label: (grant: BankGrant) => string; accountUid: string | null;
  selectAccount: (uid: string) => void; chargeUid?: string; open: (uid?: string) => void;
  request: ConnectorRequest; size: ButtonSize;
}) {
  const active = accounts.filter(grant => grant.state === "active" && grant.adapter_key);
  const account = active.find(grant => grant.uid === accountUid) ?? active[0];
  return <ResourceDetailShell embedded summary={<h2>Vendor reconciliation</h2>}>
    {!account ? <p>Connect a bank account to review vendor charges.</p> : <>
      {!chargeUid && <FormField label="Bank account">
        <FieldPicker fullWidth value={account.uid} onValueChange={selectAccount}
          options={active.map(grant => ({ value: grant.uid, label: label(grant), meta: grant.bank_name }))} />
      </FormField>}
      <AccountQueue key={account.uid + ":" + account.generation} grant={account} request={request}
        size={size} openUid={chargeUid} open={open} />
    </>}
  </ResourceDetailShell>;
}
