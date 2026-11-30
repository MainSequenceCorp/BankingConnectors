import { useCallback, useEffect, useRef, useState } from "react";
import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";
import { ApplicationCard, ApplicationPageStack, useCommandCenterViewport } from "@dev-mainsequence/command-center-sdk/layout";
import { Button } from "@dev-mainsequence/command-center-sdk/controls";
import { ResourceDetailShell, ResourceIconLabelCell } from "@dev-mainsequence/command-center-sdk/views";
import { BankProvider, type BankGrant, type Provider } from "./BankProvider";
import { FieldPicker, FormField } from "./FormField";
import { BankingRequestError, openBankPage, requestFrom, type ConnectorRequest } from "./transport";
import { AccountList } from "./AccountList";
import { AccountDetail, connectionLabel } from "./AccountDetail";
import { ChargeReconciliation } from "./ChargeReconciliation";
import "./configuration.css";

const binding = "banking.finance.bank-reconciliation";
const root = "/api/connector/v1";
const query = "?binding=" + encodeURIComponent(binding);
type Source = { uid: string; company_uid: string; masked_label: string; currency_code?: string };
type Company = { uid: string; name: string };
type Manifest = { providers: Provider[] };
type Access = { can_read: boolean; can_configure: boolean; erp_status: "ready" | "inactive" | "restricted" | "unavailable" };

const erpNotices = {
  inactive: "Banking requires Finance to be active and Banking to be switched on in ERP. You can view or disconnect existing bank connections.",
  restricted: "Your ERP permissions limit what you can configure in Banking.",
  unavailable: "Banking could not check ERP access. You can view or disconnect your existing bank connections.",
};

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
  const [ownedGrants, setOwnedGrants] = useState<BankGrant[]>();
  const [bankCountries, setBankCountries] = useState<string[]>([]);
  const [tab, setTab] = useState("accounts");
  const [reviewAccount, setReviewAccount] = useState<string | null>(null);
  const [chargeUid, setChargeUid] = useState<string>();
  const [companyUid, setCompanyUid] = useState("");
  const [selectedUid, setSelectedUid] = useState<string | null>(null);
  const [screen, setScreen] = useState<"accounts" | "detail" | "add">("accounts");
  const [failure, setFailure] = useState<Error | null>(null);
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [notice, setNotice] = useState("");
  const openInCommandCenter = useCallback(
    (url: string, signal: AbortSignal) => openBankPage(client, url, signal),
    [client],
  );
  const listRef = useRef<HTMLDivElement>(null);
  const detailRef = useRef<HTMLHeadingElement>(null);
  const viewport = useCommandCenterViewport();
  const narrow = viewport.breakpoint === "xs" || viewport.breakpoint === "sm";
  const actionSize = viewport.coarsePointer ? "medium" : "small";
  const canConfigure = setup?.access.can_configure === true;
  const erpStatus = setup?.access.erp_status;
  const provider = setup?.manifest.providers[0];
  const grants = setup?.grants ?? ownedGrants ?? [];
  const accounts = grants.filter(grant => grant.state !== "closed" || setup?.sources.some(source => source.uid === grant.source_uid));
  const selected = accounts.find(grant => grant.uid === selectedUid) ?? accounts[0];
  const addingBank = screen === "add" && canConfigure;
  const showList = !narrow || (!addingBank && (screen !== "detail" || !selected));
  const showDetail = selected && !addingBank && (!narrow || screen === "detail");
  const accountSource = (grant: BankGrant) => setup?.sources.find(source => source.uid === grant.source_uid);
  const accountLabel = (grant: BankGrant) => accountSource(grant)?.masked_label || grant.masked_label || "Bank account";
  const selectedSource = selected && accountSource(selected);
  const company = setup?.companies.find(row => row.uid === selectedSource?.company_uid);

  function openAccount(uid: string) {
    setSelectedUid(uid); setScreen("detail"); setNotice("");
    if (narrow) requestAnimationFrame(() => detailRef.current?.focus());
  }
  function backToAccounts() {
    setScreen("accounts");
    requestAnimationFrame(() => {
      const list = listRef.current;
      (list?.querySelector<HTMLButtonElement>('[aria-current="true"]') ?? list?.querySelector<HTMLButtonElement>("button"))?.focus();
    });
  }
  function connected(grant: BankGrant) {
    setSetup(current => current && { ...current, grants: [...current.grants.filter(row => row.uid !== grant.uid), grant] });
    openAccount(grant.uid);
    setNotice("Account connected.");
  }

  const request: ConnectorRequest = useCallback(async <T,>(path: string, data?: object, signal?: AbortSignal) => {
    const response = await requestFrom(client)(root + path, {
      signal, method: data ? "POST" : "GET", headers: data ? { "Content-Type": "application/json" } : undefined,
      body: data ? JSON.stringify(data) : undefined,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      const code = error?.error?.code;
      const authorizationRejected = error?.error?.authorization_outcome === "rejected";
      if (path === "/configuration/" && response.status === 403 && code === "erp_admission") {
        throw new Error("Banking is unavailable for this ERP session.");
      }
      if (["provider_unavailable", "provider_key_missing", "provider_key_invalid"].includes(code)) {
        throw new Error("Online bank connections are unavailable in this environment.");
      }
      if (code === "unmapped_account") {
        throw new BankingRequestError("Couldn’t connect this account. Try again.", response.status);
      }
      if (code === "provider_billing") {
        const message = error?.error?.provider_code === "insufficient_credit"
          ? "Distyra’s prepaid balance is too low to start a new bank connection."
          : "Distyra declined the request for billing. Check Billing in the Distyra portal.";
        throw new BankingRequestError(
          message, response.status, code, authorizationRejected,
        );
      }
      throw new BankingRequestError(
        error?.error?.message ?? error?.detail ?? "Banking configuration is unavailable.",
        response.status, code, authorizationRejected,
      );
    }
    const result = await response.json();
    return result as T;
  }, [client]);
  useEffect(() => {
    const controller = new AbortController();
    const get = <T,>(path: string) => request<T>(path, undefined, controller.signal);
    void (async () => {
      try {
        const owned = get<{ items: BankGrant[] }>("/connections/" + query).then(grants => {
          if (!controller.signal.aborted) setOwnedGrants(grants.items);
          return grants.items;
        });
        const [access, grants] = await Promise.all([get<Access>("/configuration/"), owned]);
        if (controller.signal.aborted) return;
        const [manifest, sources] = access.can_read !== false
          ? await Promise.all([get<Manifest>("/manifest/"), get<{ items: Source[] }>("/banking/source-accounts/" + query)])
          : [{ providers: [] }, { items: [] }];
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
        setFailure(null); setSetup({ access, manifest, sources: sources.items, grants, companies });
      } catch (error) {
        if (!controller.signal.aborted) { setSetup(undefined); setFailure(error instanceof Error ? error : new Error("Configuration unavailable.")); }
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
    setPending(true); setFailure(null); setNotice("");
    try { await action(); setRevision(value => value + 1); }
    catch (error) { setFailure(error instanceof Error ? error : new Error("Banking request failed.")); }
    finally { setPending(false); }
  }
  return <ApplicationPageStack>
    {failure && <p role="alert" className="banking-actions">
      {failure.message}
      {failure instanceof BankingRequestError && failure.code === "provider_billing"
        ? <a href="https://portal.distyra.com/signin" target="_blank" rel="noreferrer noopener">Open Distyra portal</a>
        : <Button size={actionSize} variant="ghost" onClick={() => setRevision(value => value + 1)}>Reload</Button>}
    </p>}
    {notice && <p role="status">{notice}</p>}
    {erpStatus && erpStatus !== "ready" && <p role="status" className="banking-actions">
      {erpNotices[erpStatus]}
      {erpStatus === "unavailable" && <Button size={actionSize} variant="ghost" onClick={() => setRevision(value => value + 1)}>Retry</Button>}
    </p>}
    {!setup && !failure && <p role="status">{ownedGrants ? "Checking ERP access…" : "Loading bank connections…"}</p>}
    {(setup || ownedGrants) && <ResourceDetailShell embedded tabsLabel="Banking sections"
      tabs={[{ id: "accounts", label: "Accounts" }, ...(setup?.access.can_read ? [{ id: "reconciliation", label: "Reconciliation" }] : [])]}
      activeTabId={tab} onTabChange={setTab}>
    {tab === "reconciliation" && setup?.access.can_read && <ChargeReconciliation accounts={accounts} label={accountLabel}
      accountUid={reviewAccount} selectAccount={uid => { setReviewAccount(uid); setChargeUid(undefined); }}
      chargeUid={chargeUid} open={setChargeUid} request={request} size={actionSize} />}
    <div hidden={tab !== "accounts"} className="banking-workspace" data-split={!narrow && (accounts.length > 0 || addingBank)}>
      <div ref={listRef} hidden={!showList} className="banking-directory">
        <AccountList id="connected-accounts" title="Accounts" rows={accounts} getId={row => row.uid}
          empty="No bank connections yet" columns={[{ id: "account", header: "Account", renderCell: accountLabel }]} headerAction={canConfigure &&
            <Button size={actionSize} variant="primary" onClick={() => { setScreen("add"); setNotice(""); }}>Add bank</Button>}
          renderItem={grant => <Button size={actionSize} className="banking-account-choice"
            variant={selected?.uid === grant.uid && !addingBank ? "secondary" : "ghost"}
            aria-current={selected?.uid === grant.uid && !addingBank ? "true" : undefined}
            onClick={() => openAccount(grant.uid)}>
            <ResourceIconLabelCell label={accountLabel(grant)} meta={[grant.bank_name, accountSource(grant)?.currency_code, connectionLabel(grant)].filter(Boolean).join(" · ")} />
          </Button>} />
      </div>
      {showDetail && <div className="banking-detail">
        {narrow && <Button size={actionSize} variant="ghost" onClick={backToAccounts}>Back to accounts</Button>}
        <AccountDetail key={selected.uid + ":" + selected.generation} headingRef={detailRef}
          grant={selected} label={accountLabel(selected)} company={company && companyName(company)}
          currency={selectedSource?.currency_code} provider={provider} canConfigure={canConfigure}
          onCharge={uid => { setReviewAccount(selected.uid); setChargeUid(uid); setTab("reconciliation"); }}
          request={request} binding={binding} size={actionSize} refresh={() => setRevision(value => value + 1)}
          onScheduleSaved={(config, revision) => {
            setSetup(current => current && { ...current, grants: current.grants.map(row => row.uid === selected.uid
              ? { ...row, sync_configuration: config, schedule_revision: revision } : row) });
            setRevision(value => value + 1);
          }} />
      </div>}
      {setup && canConfigure && <section hidden={!addingBank} aria-label="Add bank" className="banking-detail">
        <Button size={actionSize} variant="ghost" onClick={backToAccounts}>Back to accounts</Button>
            <ApplicationPageStack>
              {!provider ? <ApplicationCard header={<h2>Find your bank</h2>}>
                <p>Online bank connections are unavailable in this environment.</p>
              </ApplicationCard> : <BankProvider key={[provider.key, provider.mode, companyUid].join(":")}
                provider={provider} binding={binding} companyUid={companyUid}
                companyPicker={setup.companies.length
                  ? <FormField label="Operating company" help="Choose the company that owns the bank account you are setting up." disabled={pending}>
                    <CompanyPicker companies={setup.companies} value={companyUid} onChange={setCompanyUid} />
                  </FormField>
                  : <p>No operating companies are available. Close Banking, then go to <strong>Settings → Operating companies</strong> and select <strong>New record</strong>.</p>}
                countries={bankCountries} connector={request} busy={pending} actionSize={actionSize} run={run} onConnected={connected}
                openInCommandCenter={window.parent !== window.top ? openInCommandCenter : undefined} />}
            </ApplicationPageStack>
      </section>}
    </div></ResourceDetailShell>}
  </ApplicationPageStack>;
}
