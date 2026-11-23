import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";
import { ApplicationCard, ApplicationPageStack, useCommandCenterViewport } from "@dev-mainsequence/command-center-sdk/layout";
import { Button, type ButtonSize } from "@dev-mainsequence/command-center-sdk/controls";
import { resolveResourceDetailTabs, type ResourceDetailTabDefinition } from "@dev-mainsequence/command-center-sdk/resource";
import { EntitySummary, ResourceDetailShell, ResourceIconLabelCell, ResourceStatusCell } from "@dev-mainsequence/command-center-sdk/views";
import { BankProvider, BankTransactionSync, type BankGrant, type Provider } from "./BankProvider";
import { FieldPicker, FormField } from "./FormField";
import { BankingRequestError, requestFrom, type ConnectorRequest } from "./transport";
import { AccountList, AccountTime } from "./AccountList";
import { AccountNextSync, AccountSyncConfiguration } from "./SyncConfiguration";
import { AutomaticSync } from "./AutomaticSync";
import "./configuration.css";

const binding = "banking.finance.bank-reconciliation";
const root = "/api/connector/v1";
const query = "?binding=" + encodeURIComponent(binding);
type Source = { uid: string; company_uid: string; masked_label: string; currency_code?: string };
type Company = { uid: string; name: string };
type Manifest = { providers: Provider[] };
type Booking = {
  row_locator: number;
  booking_status?: "booked" | "pending";
  booking_date?: string | null;
  value_date?: string | null;
  signed_amount?: string | null;
  currency_code?: string | null;
  counterparty_name?: string | null;
  remittance_text?: string | null;
  structured_reference?: string | null;
  end_to_end_reference?: string | null;
  correction?: "reversal" | "correction" | null;
  diagnostic?: string | null;
  claim_token: string | null;
  commit_claim_token: string | null;
};
type Access = { can_configure: boolean };

const bankingTabs: ResourceDetailTabDefinition<Access>[] = [
  { id: "connections", label: "Connections" },
  { id: "add-bank", label: "Add bank", isVisible: access => access.can_configure },
];

const bookingDiagnostics: Record<string, string> = {
  not_booked: "The bank has yet to book this transaction.",
  unknown_amount: "The bank did not provide a usable amount.",
  unstable_identity: "The bank did not provide a stable transaction reference.",
  invalid_booking: "The bank returned incomplete transaction details.",
  unexpected_currency: "The transaction currency differs from the connected account currency.",
};

function BookingSummary({ row, pending, actionSize, onSubmit }: { row: Booking; pending: boolean; actionSize: ButtonSize; onSubmit: () => void }) {
  const canSubmit = Boolean(row.claim_token && row.commit_claim_token);
  const amount = [row.signed_amount, row.currency_code].filter(Boolean).join(" ");
  const fields = [
    { key: "counterparty", label: "Counterparty", value: row.counterparty_name },
    { key: "booking-date", label: "Booking date", value: row.booking_date },
    { key: "value-date", label: "Value date", value: row.value_date },
    { key: "description", label: "Payment description", value: row.remittance_text },
    { key: "reference", label: "Payment reference", value: row.structured_reference },
    { key: "end-to-end", label: "End-to-end reference", value: row.end_to_end_reference },
  ].filter(field => Boolean(field.value));
  return <EntitySummary
    summary={{
      entity: { id: row.row_locator, type: "Bank transaction", title: amount || "Bank transaction" },
      badges: [
        ...(row.booking_status ? [{ key: "status", label: row.booking_status === "booked" ? "Booked" : "Pending" }] : []),
        ...(row.correction ? [{ key: "correction", label: row.correction === "reversal" ? "Reversal" : "Correction" }] : []),
      ],
      inline_fields: fields,
      highlight_fields: [],
      stats: [],
      summary_warning: row.diagnostic
        ? bookingDiagnostics[row.diagnostic] ?? "This transaction is unavailable for Finance review."
        : canSubmit ? null : "This transaction is unavailable for Finance review.",
    }}
    actions={canSubmit ? <Button size={actionSize} disabled={pending} onClick={onSubmit}>Submit booking to Finance</Button> : undefined}
  />;
}

function ConnectionStatus({ state, mode }: { state?: string; mode?: string }) {
  if (state === "active") return <ResourceStatusCell tone="success" label={mode === "sandbox" ? "Connected in test mode" : "Connected"} />;
  if (state === "opening") return <ResourceStatusCell tone="warning" label="Connection pending" />;
  if (state === "closing") return <ResourceStatusCell tone="warning" label="Disconnect pending" />;
  return <ResourceStatusCell label="Disconnected" />;
}

function companyName(company: Company): string | undefined {
  const name = company.name?.trim();
  const uuid = /\b(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\b/i;
  if (!name || /^(?:undefined|null)$/i.test(name) || uuid.test(name) || name.toLowerCase() === company.uid.toLowerCase()) {
    return undefined;
  }
  return name;
}

function CompanyPicker({ companies, value, onChange }: { companies: Company[]; value: string; onChange: (uid: string) => void }) {
  return <FieldPicker ariaLabel="Operating company" value={value || null} onValueChange={onChange}
    placeholder="Select an operating company" fullWidth presentation="auto" searchable
    options={companies.map(company => {
      const label = companyName(company);
      return { value: company.uid, label: label ?? "Operating company name unavailable", disabled: !label };
    })} />;
}

export function Configuration({ client }: { client: StaticSiteIframeClient }) {
  const [setup, setSetup] = useState<{ access: Access; manifest: Manifest; sources: Source[]; grants: BankGrant[]; companies: Company[] }>();
  const [ownedGrants, setOwnedGrants] = useState<BankGrant[]>([]);
  const [bankCountries, setBankCountries] = useState<string[]>([]);
  const [companyUid, setCompanyUid] = useState("");
  const [tabId, setTabId] = useState("connections");
  const [syncAccountUid, setSyncAccountUid] = useState<string | null>(null);
  const [scheduleUid, setScheduleUid] = useState<string | null>(null);
  const [history, setHistory] = useState<{ account: string; windows: { start: string; end: string; run_uid: string }[] }>();
  const [failure, setFailure] = useState("");
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [bookings, setBookings] = useState<Booking[]>([]);
  const [next, setNext] = useState<{ path: string; params: object; cursor: string }>();
  const [notice, setNotice] = useState("");
  const tabRegion = useRef<HTMLDivElement>(null);
  const focusTab = useRef(false);
  const actionSize = useCommandCenterViewport().coarsePointer ? "medium" : "small";
  const canConfigure = setup?.access.can_configure === true;
  const provider = setup?.manifest.providers[0];
  const grants = setup?.grants ?? ownedGrants;
  const syncableGrants = provider ? grants.filter(grant => grant.state === "active" &&
    grant.adapter_key === provider.adapter_key && (grant.mode ?? "sandbox") === provider.mode) : [];
  const syncAccount = syncableGrants.find(grant => grant.uid === syncAccountUid);
  const sources = setup?.sources;
  const accounts = useMemo(() => {
    const byUid = new Map(sources?.map(source => [source.uid, source]));
    return grants.flatMap(grant => {
      const source = byUid.get(grant.source_uid);
      if (!source && grant.state === "closed") return [];
      return [{ label: source?.masked_label || grant.masked_label || "Bank account", source, grant }];
    });
  }, [grants, sources]);
  const { activeTab, tabs } = resolveResourceDetailTabs(bankingTabs, {
    activeTabId: tabId,
    resource: { can_configure: canConfigure },
  });
  const activeTabId = activeTab?.id;
  const addingBank = activeTabId === "add-bank";

  useEffect(() => {
    if (!focusTab.current) return;
    focusTab.current = false;
    tabRegion.current?.querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')?.focus();
  }, [activeTabId]);

  function showTab(nextTabId: string) {
    if (activeTabId === nextTabId) return;
    focusTab.current = true;
    setTabId(nextTabId);
  }

  function showSync(accountUid: string | null) {
    setScheduleUid(null);
    setHistory(undefined);
    setSyncAccountUid(accountUid);
    setBookings([]);
    setNext(undefined);
    setNotice("");
  }

  function connected(grant: BankGrant) {
    setSetup(current => current && { ...current, grants: [...current.grants.filter(row => row.uid !== grant.uid), grant] });
    showSync(null);
    setNotice("Account connected.");
    showTab("connections");
  }

  const request: ConnectorRequest = useCallback(async <T,>(path: string, data?: object, signal?: AbortSignal) => {
    const response = await requestFrom(client)(root + path, {
      signal, method: data ? "POST" : "GET", headers: data ? { "Content-Type": "application/json" } : undefined,
      body: data ? JSON.stringify(data) : undefined,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      if (path === "/configuration/" && response.status === 403 && error?.error?.code === "erp_admission") {
        throw new Error("Banking is unavailable for this ERP session.");
      }
      if (["provider_unavailable", "provider_key_missing", "provider_key_invalid"].includes(error?.error?.code)) {
        throw new Error("Online bank connections are unavailable in this environment.");
      }
      if (error?.error?.code === "unmapped_account") {
        throw new BankingRequestError("Couldn’t connect this account. Try again.", response.status);
      }
      throw new BankingRequestError(error?.error?.message ?? error?.detail ?? "Banking configuration is unavailable.", response.status);
    }
    const result = await response.json();
    return result as T;
  }, [client]);
  async function preview(path: string, params: object, cursor?: string) {
    const page = await request<{ items: Booking[]; next_cursor?: string }>(path, { ...params, cursor });
    setBookings(previous => cursor ? [...previous, ...page.items] : page.items);
    setNext(page.next_cursor ? { path, params, cursor: page.next_cursor } : undefined);
    setNotice(page.items.length ? "" : "No bookings in this preview.");
  }
  useEffect(() => {
    const controller = new AbortController();
    const get = <T,>(path: string) => request<T>(path, undefined, controller.signal);
    void (async () => {
      try {
        const readGrants = async () => {
          const grants = await get<{ items: BankGrant[] }>("/connections/" + query);
          if (!controller.signal.aborted) setOwnedGrants(grants.items);
          return grants.items;
        };
        const access = await get<Access>("/configuration/").catch(async error => {
          // An owner can still disconnect after losing ordinary workflow access.
          if (!controller.signal.aborted) await readGrants();
          throw error;
        });
        if (controller.signal.aborted) return;
        const grants = await readGrants();
        const [manifest, sources] = await Promise.all([get<Manifest>("/manifest/"), get<{ items: Source[] }>("/banking/source-accounts/" + query)]);
        const companies: Company[] = [];
        if (access.can_configure && (manifest.providers.length || sources.items.length)) {
          let pageIndex = 0;
          let hasNextPage: boolean;
          do {
            const page = await get<{ items: Company[]; pageInfo: { hasNextPage: boolean } }>(
              "/operating-companies/?page_index=" + pageIndex,
            );
            companies.push(...page.items);
            hasNextPage = page.pageInfo.hasNextPage;
            pageIndex += 1;
          } while (hasNextPage && !controller.signal.aborted);
        }
        if (controller.signal.aborted) return;
        setCompanyUid(current => companies.some(company => company.uid === current) ? current : "");
        setFailure(""); setSetup({ access, manifest, sources: sources.items, grants, companies });
      } catch (error) {
        if (!controller.signal.aborted) { setSetup(undefined); setFailure(error instanceof Error ? error.message : "Configuration unavailable."); }
      }
    })();
    return () => controller.abort();
  }, [request, revision]);

  useEffect(() => {
    if (!canConfigure || !provider?.key) return;
    const controller = new AbortController();
    void request<{ countries: string[] }>("/banking/coverage/", undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setBankCountries(result.countries); })
      .catch(() => { if (!controller.signal.aborted) setBankCountries([]); });
    return () => controller.abort();
  }, [canConfigure, provider?.key, request]);

  async function run(action: () => Promise<void>) {
    setPending(true); setFailure(""); setNotice("");
    try { await action(); setRevision(value => value + 1); }
    catch (error) { setFailure(error instanceof Error ? error.message : "Banking request failed."); }
    finally { setPending(false); }
  }
  const addBank = canConfigure ? <Button size={actionSize} variant="primary" onClick={() => showTab("add-bank")}>Add bank</Button> : null;
  const canManageSchedule = (grant: BankGrant) => canConfigure && grant.state === "active" &&
    (syncableGrants.includes(grant) || grant.sync_configuration?.mode === "scheduled");
  const editingSchedule = accounts.find(({ grant }) => grant.uid === scheduleUid && canManageSchedule(grant));

  return <ApplicationPageStack>
      {failure && <p role="alert" className="banking-actions">
        <span>{failure}</span>
        <Button size={actionSize} variant="ghost" onClick={() => setRevision(value => value + 1)}>Reload</Button>
      </p>}
      {notice && <p role="status">{notice}</p>}
      <div ref={tabRegion}>
        <ResourceDetailShell embedded tabsLabel="Banking sections"
          tabs={tabs} activeTabId={activeTabId} onTabChange={setTabId}>
          <div hidden={addingBank}>
            <ApplicationPageStack>
              {!setup && !failure && <p role="status">Loading bank connections…</p>}
              {(setup || (failure && accounts.length > 0)) && <AccountList id="connected-accounts" title="Bank accounts"
                rows={accounts} getId={row => row.grant.uid} headerAction={addBank} empty="No bank connections yet"
                columns={[
                  { id: "account", header: "Account", importance: "primary", renderCell: ({ label, source }) => {
                    const company = setup?.companies.find(item => item.uid === source?.company_uid);
                    const meta = [company && companyName(company), source?.currency_code].filter(Boolean).join(" · ");
                    return <ResourceIconLabelCell label={label} meta={meta || undefined} />;
                  } },
                  { id: "status", header: "Status", importance: "secondary", renderCell: ({ grant }) =>
                    <ConnectionStatus state={grant.state} mode={grant.mode} /> },
                  { id: "linked", header: "Linked on", importance: "secondary", renderCell: ({ grant }) =>
                    <AccountTime value={grant.linked_at} fallback={grant.state === "opening" ? "Awaiting connection" : "Date unavailable"} /> },
                  { id: "sync-configuration", header: "Sync configuration", importance: "secondary", renderCell: ({ grant }) =>
                    <div className="banking-sync-configuration"><AccountSyncConfiguration config={grant.sync_configuration} />
                      {canManageSchedule(grant) && <Button variant="ghost" size={actionSize}
                        aria-expanded={scheduleUid === grant.uid} onClick={() => {
                          showSync(null); setScheduleUid(scheduleUid === grant.uid ? null : grant.uid);
                        }}>Automatic sync</Button>}
                    </div> },
                  { id: "last-sync", header: "Last sync", importance: "secondary", renderCell: ({ grant }) => {
                    const noSyncYet = grant.has_synced === false || (grant.has_synced === undefined && Boolean(grant.linked_at));
                    return <><AccountTime value={grant.last_synced_at} fallback={noSyncYet ? "No sync yet" : "Date unavailable"} />
                      {grant.last_window && syncableGrants.includes(grant) && <Button size={actionSize} variant="ghost" disabled={pending}
                        onClick={() => void run(async () => {
                          showSync(null);
                          const result = await request<{ items: NonNullable<typeof history>["windows"] }>("/connections/" + grant.uid + "/sync-history/" + query);
                          setHistory({ account: grant.uid, windows: result.items });
                        })}>Sync history</Button>}</>;
                  } },
                  { id: "next-sync", header: "Next sync", importance: "secondary", renderCell: ({ grant }) =>
                    <AccountNextSync config={grant.sync_configuration} /> },
                  { id: "actions", header: "Actions", importance: "secondary", renderCell: ({ grant }) =>
                    <div className="banking-actions">
                      {syncableGrants.includes(grant) && <Button size={actionSize} disabled={pending}
                        aria-expanded={syncAccount?.uid === grant.uid} aria-controls={syncAccount?.uid === grant.uid ? "transaction-sync" : undefined}
                        onClick={() => showSync(syncAccount?.uid === grant.uid ? null : grant.uid)}>Sync transactions</Button>}
                      {grant.state !== "closed" && <Button size={actionSize} variant="ghost" disabled={pending}
                        aria-label="Disconnect bank account" onClick={() => void run(async () => {
                          await request("/connections/" + grant.uid + "/disconnect/", { binding, expected_generation: grant.generation, request_uid: crypto.randomUUID() });
                          if (grant.uid === syncAccountUid) showSync(null);
                        })}>Disconnect</Button>}
                    </div> },
                ]} />}
              {syncAccount && provider && <div id="transaction-sync">
                <BankTransactionSync key={syncAccount.uid + ":" + syncAccount.generation} provider={provider} binding={binding} connector={request}
                  grant={syncAccount} accountLabel={accounts.find(row => row.grant.uid === syncAccount.uid)?.label || "Bank account"}
                  busy={pending} actionSize={actionSize} run={run}
                  onPreview={path => preview(path, { binding, connection_uid: syncAccount.uid })} />
              </div>}
              {editingSchedule && <AutomaticSync key={editingSchedule.grant.uid + ":" + editingSchedule.grant.generation}
                grant={editingSchedule.grant} label={editingSchedule.label} binding={binding} request={request} size={actionSize}
                close={() => setScheduleUid(null)} saved={(config, revision) => {
                  setSetup(current => current && { ...current, grants: current.grants.map(grant => grant.uid === scheduleUid
                    ? { ...grant, sync_configuration: config, schedule_revision: revision } : grant) });
                  setScheduleUid(null); setNotice(config.mode === "scheduled" ? "Automatic sync scheduled." : "Automatic sync turned off.");
                  setRevision(value => value + 1);
                }} />}
              {history && provider && <AccountList id="sync-history" title="Sync history" rows={history.windows} getId={w => w.run_uid} empty="No recent scheduled reads"
                columns={[
                  { id: "start", header: "From", importance: "primary", renderCell: w => <AccountTime value={w.start} timeZone="UTC" fallback="Unknown" /> },
                  { id: "end", header: "Until", importance: "secondary", renderCell: w => <AccountTime value={w.end} timeZone="UTC" fallback="Unknown" /> },
                  { id: "review", header: "Transactions", importance: "secondary", renderCell: w => <Button size={actionSize} disabled={pending}
                    onClick={() => void run(() => preview("/banking/providers/" + provider.key + "/sync/" + w.run_uid + "/preview/",
                      { binding, connection_uid: history.account }))}>View transactions</Button> },
                ]} />}
              {(syncAccount || history) && bookings.length > 0 && <ApplicationCard aria-label="Transactions ready for review" header={<h2>Transactions ready for review</h2>}
                footer={next && <Button size={actionSize} disabled={pending}
                  onClick={() => void run(() => preview(next.path, next.params, next.cursor))}>More bookings</Button>}>
                <ApplicationPageStack>
                  {bookings.map(row => <BookingSummary key={row.row_locator} row={row} pending={pending} actionSize={actionSize} onSubmit={() => void run(async () => {
                    await request("/banking/bookings/deliver/", { reference: crypto.randomUUID(), review: row.claim_token, commit: row.commit_claim_token });
                    setNotice("Booking submitted for Finance review.");
                  })} />)}
                </ApplicationPageStack>
              </ApplicationCard>}
            </ApplicationPageStack>
          </div>
          {setup && canConfigure && <div hidden={!addingBank}>
            <ApplicationPageStack>
              {!provider ? <ApplicationCard header={<h2>Find your bank</h2>}>
                <p>Online bank connections are unavailable in this environment.</p>
              </ApplicationCard> : <BankProvider key={[provider.key, provider.mode, companyUid].join(":")}
                provider={provider} binding={binding} companyUid={companyUid}
                companyPicker={setup.companies.length
                  ? <FormField label="Operating company" help="Choose the company that owns the bank account you are setting up." disabled={pending}>
                    <CompanyPicker companies={setup.companies} value={companyUid} onChange={setCompanyUid} />
                  </FormField>
                  : <p>No operating companies are available. Add one in Business Directory to configure a new bank account.</p>}
                countries={bankCountries} connector={request} busy={pending} actionSize={actionSize} run={run} onConnected={connected} />}
            </ApplicationPageStack>
          </div>}
        </ResourceDetailShell>
      </div>
  </ApplicationPageStack>;
}
