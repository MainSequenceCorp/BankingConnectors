import { useCallback, useEffect, useState } from "react";
import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";
import { ApplicationCard, ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { Button, Field, Input, useFieldControlProps } from "@dev-mainsequence/command-center-sdk/controls";
import { ResourcePicker } from "@dev-mainsequence/command-center-sdk/views";
import { BankProvider, type BankGrant, type ConnectorRequest, type Provider } from "./BankProvider";
import { requestFrom } from "./transport";

const binding = "banking.finance.bank-reconciliation";
const root = "/api/connector/v1";
const query = "?binding=" + encodeURIComponent(binding);
type Source = { uid: string; company_uid: string; masked_label: string; adapter_key: string };
type Company = { uid: string; name: string };
type Manifest = { adapters: { key: string; label: string }[]; providers: Provider[] };
type Booking = { row_locator: number; booking_date?: string; signed_amount: string; currency_code: string; claim_token: string; commit_claim_token?: string };
type Access = { can_configure: boolean };

function CompanyPicker({ companies, value, onChange }: { companies: Company[]; value: string; onChange: (uid: string) => void }) {
  const { id, disabled } = useFieldControlProps();
  return <ResourcePicker id={id} disabled={disabled} ariaLabel="Operating company" value={value || null} onValueChange={onChange}
    placeholder="Select an operating company" fullWidth
    options={companies.map(company => ({ value: company.uid, label: company.name }))} />;
}

export function Configuration({ client }: { client: StaticSiteIframeClient }) {
  const [setup, setSetup] = useState<{ access: Access; manifest: Manifest; sources: Source[]; grants: BankGrant[]; companies: Company[] }>();
  const [ownedGrants, setOwnedGrants] = useState<BankGrant[]>([]);
  const [companyUid, setCompanyUid] = useState("");
  const [failure, setFailure] = useState("");
  const [pending, setPending] = useState(false);
  const [revision, setRevision] = useState(0);
  const [adapter, setAdapter] = useState("");
  const [identifier, setIdentifier] = useState("");
  const [label, setLabel] = useState("");
  const [bookings, setBookings] = useState<Booking[]>([]);
  const [upload, setUpload] = useState<{ source: string; file: File; confirmed: boolean }>();
  const [next, setNext] = useState<{ path: string; params: object; cursor: string }>();
  const [currency, setCurrency] = useState("");
  const [notice, setNotice] = useState("");
  const request: ConnectorRequest = useCallback(async <T,>(path: string, data?: object | FormData, signal?: AbortSignal) => {
    const form = data instanceof FormData;
    const response = await requestFrom(client)(root + path, {
      signal, method: data ? "POST" : "GET", headers: data && !form ? { "Content-Type": "application/json" } : undefined,
      body: form ? data : data ? JSON.stringify(data) : undefined,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => null);
      if (path === "/configuration/" && response.status === 403 && error?.error?.code === "erp_admission") {
        throw new Error("Banking is unavailable for this ERP session.");
      }
      throw new Error(error?.error?.message ?? error?.detail ?? "Banking configuration is unavailable.");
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
        if (access.can_configure) {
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
        setAdapter(current => current || manifest.adapters[0]?.key || "");
      } catch (error) {
        if (!controller.signal.aborted) { setSetup(undefined); setFailure(error instanceof Error ? error.message : "Configuration unavailable."); }
      }
    })();
    return () => controller.abort();
  }, [request, revision]);
  async function run(action: () => Promise<void>) {
    setPending(true); setFailure(""); setNotice("");
    try { await action(); setRevision(value => value + 1); }
    catch (error) { setFailure(error instanceof Error ? error.message : "Banking request failed."); }
    finally { setPending(false); }
  }
  return <ApplicationPageStack>
    <details>
      <summary>Setup guide</summary>
      <ol>
        <li>Choose the operating company that owns the account. If it is missing, check Business Directory → Operating companies.</li>
        <li>For a statement source, enter its name, identifier and currency, and select the file adapter.</li>
        <li>For a provider account, complete the bank's consent flow and check the masked account before connecting.</li>
      </ol>
      <p>Disconnect bank account closes the source. Posted Finance records remain available.</p>
    </details>
    {failure && <p role="alert">{failure} <Button onClick={() => setRevision(value => value + 1)}>Reload</Button></p>}
    {notice && <p role="status">{notice}</p>}
    {!setup && !failure && <p role="status">Loading bank connections…</p>}
    {!setup && ownedGrants.filter(grant => grant.state !== "closed").map(grant => <ApplicationCard key={grant.uid}>
      <p>{grant.masked_label} · {grant.state}</p>
      <Button disabled={pending} onClick={() => void run(async () => {
        await request("/connections/" + grant.uid + "/disconnect/", { binding, expected_generation: grant.generation, request_uid: crypto.randomUUID() });
      })}>Disconnect bank account</Button>
    </ApplicationCard>)}
    {setup && <>
      {setup.access.can_configure && <ApplicationCard>
        {setup.companies.length ? <Field label="Operating company" description="Select the company that will own the new bank account.">
          <CompanyPicker companies={setup.companies} value={companyUid} onChange={setCompanyUid} />
        </Field> : <p>No operating companies are available. Add one in Business Directory to configure a new bank account.</p>}
      </ApplicationCard>}
      {setup.manifest.providers.map(provider => <BankProvider key={provider.key + ":" + companyUid} provider={provider} binding={binding}
        companyUid={companyUid}
        canConfigure={setup.access.can_configure} connector={request} grants={setup.grants} busy={pending} run={run}
        onGrant={() => setRevision(value => value + 1)}
        onPreview={(path, connection) => preview(path, { binding, connection_uid: connection })} />)}
      {setup.access.can_configure && companyUid && <ApplicationCard header={<h2>Add a statement source</h2>}>
        <Field label="File adapter"><ResourcePicker ariaLabel="File adapter" value={adapter} onValueChange={setAdapter}
          options={setup.manifest.adapters.map(item => ({ value: item.key, label: item.label }))} /></Field>
        <Field label="Source account name"><Input value={label} onChange={e => setLabel(e.target.value)} /></Field>
        <Field label="Account identifier"><Input value={identifier} onChange={e => setIdentifier(e.target.value)} /></Field>
        <Field label="Currency"><Input value={currency} maxLength={3} onChange={e => setCurrency(e.target.value.toUpperCase())} /></Field>
        <Button disabled={pending || !adapter || !label || !identifier || !/^[A-Z]{3}$/.test(currency)} onClick={() => void run(async () => {
          await request("/banking/source-accounts/", { binding, operating_company_uid: companyUid, adapter_key: adapter,
            account_identifier: identifier, currency_code: currency, label });
          setLabel(""); setIdentifier(""); setNotice("Source account added.");
        })}>Add source account</Button>
      </ApplicationCard>}
      <ApplicationCard header={<h2>Bank connections</h2>}>
        {!setup.sources.length && <p>No source accounts configured.</p>}
        {setup.sources.map(source => {
          const grant = setup.grants.find(item => item.source_uid === source.uid && item.state !== "closed");
          const company = setup.companies.find(item => item.uid === source.company_uid);
          return <section key={source.uid}><h3>{source.masked_label}</h3>
            {company && <p>{company.name}</p>}
            <p>{grant?.state ?? "Disconnected"}</p>
            {setup.access.can_configure && <Button disabled={pending} onClick={() => void run(async () => {
              await request("/banking/source-accounts/" + source.uid + "/deliver/", {});
              setNotice("Source submitted for Finance account mapping.");
            })}>Submit source to Finance</Button>}
            {grant?.state === "active" && setup.manifest.adapters.some(item => item.key === source.adapter_key) && <>
              <Field label="Bank statement"><input type="file" onChange={event => {
                const file = event.target.files?.[0];
                setUpload(file ? { file, source: source.uid, confirmed: false } : undefined);
              }} /></Field>
              {upload?.source === source.uid && <label><input type="checkbox" checked={upload.confirmed}
                onChange={event => setUpload({ ...upload, confirmed: event.target.checked })} />
                I verified this statement belongs to {source.masked_label} if its account identifier is missing.
              </label>}
              <Button disabled={upload?.source !== source.uid || pending} onClick={() => void run(async () => {
                if (!upload || upload.source !== source.uid) return;
                const body = new FormData(); body.append("file", upload.file); body.append("confirm_account", String(upload.confirmed)); body.append("connection_uid", grant.uid);
                body.append("adapter_key", source.adapter_key);
                const statement = await request<{ uid: string }>("/banking/statements/", body);
                await preview("/sources/banking.transactions/preview/", { binding, connection_uid: grant.uid, statement_uid: statement.uid });
                setUpload(undefined);
              })}>Preview statement</Button>
            </>}
            {grant ? <Button disabled={pending} onClick={() => void run(async () => {
              await request("/connections/" + grant.uid + "/disconnect/", { binding, expected_generation: grant.generation, request_uid: crypto.randomUUID() });
            })}>Disconnect bank account</Button> : setup.manifest.adapters.some(item => item.key === source.adapter_key) &&
              <Button disabled={pending} onClick={() => void run(async () => {
                await request("/connections/", { binding, source_account_uid: source.uid, request_uid: crypto.randomUUID() });
              })}>Connect statement source</Button>}
          </section>;
        })}
      </ApplicationCard>
      {bookings.length > 0 && <ApplicationCard header={<h2>Selected source bookings</h2>}>
        {bookings.map(row => <div key={row.claim_token}>
          {row.booking_date ?? "Pending"} · {row.signed_amount} {row.currency_code}
          <Button disabled={pending} onClick={() => void run(async () => {
            await request("/banking/bookings/deliver/", { reference: crypto.randomUUID(), review: row.claim_token, commit: row.commit_claim_token });
            setNotice("Booking submitted for Finance review.");
          })}>Submit booking to Finance</Button></div>)}
        {next && <Button disabled={pending} onClick={() => void run(() => preview(next.path, next.params, next.cursor))}>More bookings</Button>}
      </ApplicationCard>}
    </>}
  </ApplicationPageStack>;
}
