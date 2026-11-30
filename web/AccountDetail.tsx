import { useEffect, useState, type Ref } from "react";
import { Button, type ButtonSize } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { ResourceDetailShell, ResourceStatusCell } from "@dev-mainsequence/command-center-sdk/views";
import { AccountList, AccountTime } from "./AccountList";
import { AccountTransactions } from "./AccountTransactions";
import { AutomaticSync } from "./AutomaticSync";
import type { BankGrant, Provider } from "./BankProvider";
import { AccountNextSync, AccountSyncConfiguration, type SyncConfiguration } from "./SyncConfiguration";
import type { ConnectorRequest } from "./transport";

const tabs = [
  { id: "overview", label: "Overview" }, { id: "schedule", label: "Schedule" },
  { id: "transactions", label: "Transactions" }, { id: "history", label: "Sync history" },
];

export function connectionLabel(grant: BankGrant) {
  if (grant.state === "active") return grant.mode === "sandbox" ? "Connected in test mode" : "Connected";
  if (grant.state === "opening") return "Connection pending";
  if (grant.state === "closing") return "Disconnect pending";
  return "Disconnected";
}

type SyncWindow = NonNullable<BankGrant["last_window"]>;
function SyncHistory({ grant, binding, request, syncable, size, onSelect }: {
  grant: BankGrant; binding: string; request: ConnectorRequest; syncable: boolean;
  size: ButtonSize; onSelect: (window: SyncWindow) => void;
}) {
  const [windows, setWindows] = useState<SyncWindow[]>();
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  const runUid = grant.last_window?.run_uid;
  useEffect(() => {
    if (!syncable || !runUid) return;
    const controller = new AbortController();
    setError(""); setWindows(undefined);
    void request<{ items: SyncWindow[] }>("/connections/" + grant.uid + "/sync-history/?binding=" + encodeURIComponent(binding), undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) setWindows(data.items); })
      .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [grant.uid, runUid, binding, request, syncable, retry]);
  return <ApplicationPageStack>
    <dl className="banking-facts"><dt>Last sync</dt><dd><AccountTime value={grant.last_synced_at}
      fallback={grant.has_synced === false || (grant.has_synced === undefined && grant.linked_at) ? "No sync yet" : "Date unavailable"} /></dd></dl>
    {!syncable ? <p>Scheduled history is unavailable for this connection.</p> :
      error ? <div role="alert" className="banking-actions">{error}<Button size={size} onClick={() => setRetry(v => v + 1)}>Retry</Button></div> :
      !runUid || windows?.length === 0 ? <p>No recent scheduled reads.</p> :
      !windows ? <p role="status">Loading scheduled reads…</p> :
      <AccountList id="sync-history" title="Scheduled reads" rows={windows} getId={w => w.run_uid}
        columns={[
          { id: "period", header: "Period (UTC)", importance: "primary", renderCell: w => <><AccountTime value={w.start} timeZone="UTC" fallback="Unknown" /> – <AccountTime value={w.end} timeZone="UTC" fallback="Unknown" /></> },
          { id: "review", header: "Transactions", importance: "secondary", renderCell: w => <Button size={size} onClick={() => onSelect(w)}>View transactions</Button> },
        ]} />}
  </ApplicationPageStack>;
}

export function AccountDetail({ grant, label, headingRef, company, currency, provider, canConfigure, request, binding, size, refresh, onCharge, onScheduleSaved }: {
  grant: BankGrant; label: string; headingRef: Ref<HTMLHeadingElement>; company?: string; currency?: string;
  provider?: Provider; canConfigure: boolean; request: ConnectorRequest; binding: string; size: ButtonSize;
  refresh: () => void; onCharge: (uid: string) => void; onScheduleSaved: (config: SyncConfiguration, revision: string) => void;
}) {
  const [tab, setTab] = useState("overview");
  const [review, setReview] = useState<{ path: string; window?: SyncWindow }>();
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const syncable = Boolean(provider && grant.state === "active" && grant.adapter_key === provider.adapter_key && (grant.mode ?? "sandbox") === provider.mode);
  const canSchedule = canConfigure && grant.state === "active" && (syncable || grant.sync_configuration?.mode === "scheduled");
  const lastRun = grant.latest_run_uid ?? grant.last_window?.run_uid;
  const previewPath = (run: string) => "/banking/providers/" + provider!.key + "/sync/" + run + "/preview/";
  async function disconnect() {
    setBusy(true); setError("");
    try {
      await request("/connections/" + grant.uid + "/disconnect/", { binding, expected_generation: grant.generation, request_uid: crypto.randomUUID() });
      setConfirm(false); setNotice("Disconnect requested."); refresh();
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Couldn’t disconnect this account."); }
    finally { setBusy(false); }
  }
  return <ResourceDetailShell embedded tabsLabel="Account sections" tabs={tabs}
    summary={<div className="banking-account-heading"><h2 ref={headingRef} tabIndex={-1}>{label}</h2>
      <ResourceStatusCell label={connectionLabel(grant)} tone={grant.state === "active" ? "success" : grant.state === "closed" ? "neutral" : "warning"} /></div>}
    activeTabId={tab} onTabChange={id => { setTab(id); setConfirm(false); setNotice(""); setError(""); }}>
    {notice && <p role="status">{notice}</p>}
    {tab === "overview" && <ApplicationPageStack>
      <dl className="banking-facts">
        {grant.bank_name && <><dt>Bank</dt><dd>{grant.bank_name}</dd></>}
        {company && <><dt>Operating company</dt><dd>{company}</dd></>}
        {currency && <><dt>Currency</dt><dd>{currency}</dd></>}
        <dt>Linked on</dt><dd><AccountTime value={grant.linked_at} fallback={grant.state === "opening" ? "Awaiting connection" : "Date unavailable"} /></dd>
      </dl>
      <div><strong>Read-only access</strong><p>{grant.state === "active"
        ? "Banking can read account details and transactions. It cannot make payments."
        : "Transaction reads require an active bank connection."}</p></div>
      {error && <p role="alert">{error}</p>}
      {grant.state !== "closed" && <div className="banking-disconnect">
        {confirm && <p>Disconnect this account and stop future reads?</p>}
        <div className="banking-actions"><Button size={size} variant="danger" pending={busy}
          onClick={() => confirm ? void disconnect() : setConfirm(true)}>{grant.state === "closing" ? "Retry disconnect" : "Disconnect account"}</Button>
          {confirm && <Button size={size} variant="ghost" disabled={busy} onClick={() => setConfirm(false)}>Cancel</Button>}</div>
      </div>}
    </ApplicationPageStack>}
    {tab === "schedule" && <ApplicationPageStack>
      {canSchedule ? <AutomaticSync grant={grant} binding={binding} request={request} size={size} saved={(config, revision) => {
        onScheduleSaved(config, revision); setNotice(config.mode === "scheduled" ? "Automatic sync scheduled." : "Automatic sync turned off.");
      }} /> : <dl className="banking-facts">
        <dt>Automatic sync</dt><dd><AccountSyncConfiguration config={grant.sync_configuration} /></dd>
        <dt>Next sync</dt><dd><AccountNextSync config={grant.sync_configuration} /></dd>
      </dl>}
    </ApplicationPageStack>}
    {tab === "transactions" && (syncable && provider ? <ApplicationPageStack>
      {review?.window && <p>Scheduled period · <AccountTime value={review.window.start} timeZone="UTC" fallback="Unknown" /> – <AccountTime value={review.window.end} timeZone="UTC" fallback="Unknown" /></p>}
      <AccountTransactions grant={grant} provider={provider} binding={binding} request={request} size={size}
        path={review?.path ?? (lastRun ? previewPath(lastRun) : undefined)} onRead={path => setReview({ path })} refresh={refresh} onCharge={onCharge} />
    </ApplicationPageStack> : <p>Transaction reads are unavailable for this connection.</p>)}
    {tab === "history" && <SyncHistory grant={grant} binding={binding} request={request} syncable={syncable} size={size}
      onSelect={window => { setReview({ path: previewPath(window.run_uid), window }); setTab("transactions"); }} />}
  </ResourceDetailShell>;
}
