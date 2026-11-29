import { useEffect, useState } from "react";
import { Button, Input, Textarea, type ButtonSize } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationCard, ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { ResourceDetailShell } from "@dev-mainsequence/command-center-sdk/views";
import { ChargeStatus, chargeLabel, type ChargeRow } from "./ChargeStatus";
import { FieldPicker, FormField } from "./FormField";
import type { ConnectorRequest } from "./transport";

type Party = { party_uid: string; label: string };
type Bill = {
  invoice_uid: string; reference: string; supplier_reference: string; document_date: string; remaining: string; currency_code: string;
};
type Payment = {
  payment_uid: string; reference: string; document_date: string; total: string; remaining: string; currency_code: string;
  applied_allocations: { allocation_uid: string; amount: string }[];
};
type Snapshot = {
  vendor?: Party; candidate_parties?: Party[]; candidate_bills?: Bill[]; candidate_payments?: Payment[];
  duplicate_candidates?: { movement_uid: string }[]; query?: { merchant_query?: string };
  issue?: string; next_cursor?: string; proposal?: { invoice_uid: string; amount: string; trusted: boolean };
  disposition?: { kind: string; reason: string };
};
type Charge = ChargeRow & {
  version: number; pending: boolean; correction: boolean; provisional: boolean;
  payment_uid?: string; merged_into_uid?: string; merge_candidates: ChargeRow[];
  alias?: { uid: string; version: number; party_uid: string; party_label: string } | null;
  review: Snapshot; transaction: Record<string, string | null>;
  changed_transaction?: Record<string, string | null>;
};
const fieldTitles = {
  value_date: "Value date", remittance_text: "Bank description", structured_reference: "Bank reference",
  end_to_end_reference: "End-to-end reference",
};
const issues: Record<string, string> = {
  stale_review: "Finance records changed. Recheck bills before confirming.",
  correction_review: "Finance already holds different evidence for this bank transaction.",
  duplicate_candidate: "Finance found a similar bank movement. Confirm whether it is the same booking.",
  finance_unavailable: "Finance could not confirm the result. Retry to check the original request.",
  finance_denied: "Finance denied the request. Check the current Finance permissions.",
  review_required: "This match needs a person to confirm it.",
  grant_closed: "Renew the bank consent and reload this review.",
};
const dispositionOptions = [
  { value: "bank_fee", label: "Bank fee" }, { value: "internal_transfer", label: "Internal transfer" }, { value: "other", label: "Other" },
];

export function ChargeReview({ base, uid, request, size, enabled, back, changed }: {
  base: string; uid: string; request: ConnectorRequest; size: ButtonSize; enabled: boolean; back: () => void; changed: () => void;
}) {
  const path = base + "charges/" + uid + "/";
  const [charge, setCharge] = useState<Charge>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const [query, setQuery] = useState("");
  const [searchVendor, setSearchVendor] = useState(false);
  const [party, setParty] = useState("");
  const [remember, setRemember] = useState(false);
  const [payment, setPayment] = useState("create");
  const [amounts, setAmounts] = useState<Record<string, string>>({});
  const [disposition, setDisposition] = useState("");
  const [reason, setReason] = useState("");
  const [sourceChoice, setSourceChoice] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    void request<Charge>(path, undefined, controller.signal)
      .then(data => { if (!controller.signal.aborted) { setCharge(data); setPayment(data.payment_uid || "create"); } })
      .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [path, request, revision]);

  async function act(route: string, payload: object = {}, options: { keepAmounts?: boolean } = {}) {
    if (!charge) return;
    setBusy(true); setError("");
    try {
      const data = await request<Charge>(path + route + "/", { expected_version: charge.version, ...payload });
      setCharge(data); changed();
      if (!options.keepAmounts) { setPayment(data.payment_uid || "create"); setAmounts({}); }
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Banking could not update this charge."); }
    finally { setBusy(false); }
  }

  async function correctMapping() {
    if (!charge?.alias || !party) return;
    setBusy(true); setError("");
    try {
      await request(base + "merchant-mappings/" + charge.alias.uid + "/", {
        expected_version: charge.alias.version, charge_uid: uid, party_uid: party,
      });
      await act("vendor", { party_uid: party });
      setSearchVendor(false);
    } catch (cause) { setError(cause instanceof Error ? cause.message : "Banking could not correct the mapping."); }
    finally { setBusy(false); }
  }

  const review = charge?.review;
  const choices = review?.candidate_parties ?? [];
  const bills = review?.candidate_bills ?? [];
  const payments = review?.candidate_payments ?? [];
  const selectedPayment = payments.find(candidate => candidate.payment_uid === payment);
  const actionable = Boolean(enabled && charge && !["allocated", "other", "merged"].includes(charge.state));
  const sourceProblem = charge?.state === "source_review";
  const validAmounts = Object.entries(amounts).filter(([, value]) => value !== "");
  const amountsValid = validAmounts.every(([, value]) => /^\d{1,18}(\.\d{1,12})?$/.test(value) && /[1-9]/.test(value));
  const aliasConflict = Boolean(party && charge?.alias && charge.alias.party_uid !== party);
  const paymentOptions = [
    ...(!charge?.payment_uid ? [{ value: "create", label: "Create a vendor payment" }] : []),
    ...payments.filter(row => !charge?.payment_uid || charge.payment_uid === row.payment_uid).map(row => ({
      value: row.payment_uid, label: row.reference, meta: row.document_date + " · " + row.remaining + " " + row.currency_code + " available",
    })),
  ];
  const sourceOptions = [
    ...(review?.duplicate_candidates ?? []).map((candidate, index) => ({
      value: candidate.movement_uid, label: "Possible duplicate " + (index + 1), meta: "Finance reviewed for the same source, date and amount",
    })),
    ...(charge?.merge_candidates ?? []).map(candidate => ({ value: candidate.uid, label: chargeLabel(candidate), meta: candidate.booking_date + " · " + candidate.signed_amount + " " + candidate.currency_code })),
  ];
  return <ResourceDetailShell embedded summary={<div className="banking-account-heading">
    <h3>{charge ? chargeLabel(charge) : "Charge review"}</h3>{charge && <ChargeStatus state={charge.state} />}
  </div>}>
    <ApplicationPageStack>
      <div className="banking-actions"><Button size={size} onClick={back}>Back to reviews</Button></div>
      {error && <div role="alert" className="banking-actions">{error}
        <Button size={size} onClick={() => setRevision(value => value + 1)}>Reload review</Button></div>}
      {!charge && !error && <p role="status">Loading charge…</p>}
      {charge && <>
        <ApplicationCard header={<h4>Booked debit</h4>}>
          <dl className="banking-facts">
            <dt>Amount</dt><dd>{charge.signed_amount} {charge.currency_code}</dd>
            <dt>Booking date</dt><dd>{charge.booking_date}</dd>
            {Object.entries(fieldTitles).map(([key, label]) => charge.transaction[key] &&
              <div key={key}><dt>{label}</dt><dd>{charge.transaction[key]}</dd></div>)}
            {charge.remaining !== null && <><dt>Unallocated balance</dt><dd>{charge.remaining} {charge.currency_code}</dd></>}
          </dl>
        </ApplicationCard>
        {review?.issue && <p role="status">{issues[review.issue] ?? "Finance could not accept the request. Recheck the charge before continuing."}</p>}
        {review?.disposition && <p>{dispositionOptions.find(item => item.value === review.disposition?.kind)?.label ?? "Correction reviewed"} · {review.disposition.reason}</p>}
        {charge.state === "merged" && <p>This booking is associated with an existing Finance movement.</p>}
        {actionable && (charge.pending || charge.state === "retry") && <div className="banking-actions">
          <Button size={size} pending={busy} onClick={() => void act("analyze")}>Retry</Button>
        </div>}
        {actionable && !charge.pending && sourceProblem && <ApplicationCard header={<h4>Review booking identity</h4>}>
          <ApplicationPageStack>
            {charge.provisional && <p>The bank did not supply a stable reference. Link this observation to a verified booking when one is available.</p>}
            {charge.correction && <p>The bank reported a correction or changed the booking evidence.</p>}
            {charge.changed_transaction && <dl className="banking-facts">
              <dt>Latest bank amount</dt><dd>{charge.changed_transaction.signed_amount} {charge.changed_transaction.currency_code}</dd>
              <dt>Latest booking date</dt><dd>{charge.changed_transaction.booking_date}</dd>
              {charge.changed_transaction.counterparty_name && <><dt>Latest bank descriptor</dt><dd>{charge.changed_transaction.counterparty_name}</dd></>}
              {Object.entries(fieldTitles).map(([key, label]) => charge.changed_transaction?.[key] &&
                <div key={key}><dt>{label}</dt><dd>{charge.changed_transaction[key]}</dd></div>)}
            </dl>}
            {sourceOptions.length > 0 && <FormField label={charge.provisional ? "Verified booking" : "Possible duplicate"}>
              <FieldPicker fullWidth value={sourceChoice || null} onValueChange={setSourceChoice} options={sourceOptions} />
            </FormField>}
            {(charge.provisional || charge.correction || review?.issue === "correction_review" || review?.issue === "duplicate_candidate") &&
              <FormField label="Source decision reason"><Textarea value={reason} maxLength={500} onChange={event => setReason(event.target.value)} /></FormField>}
            <div className="banking-actions">
              {sourceChoice && <Button size={size} pending={busy} disabled={charge.provisional && !reason.trim()} onClick={() => void act("source", {
                mode: charge.provisional ? "merge_provisional" : "link_existing", movement_uid: sourceChoice, ...(charge.provisional ? { reason } : {}),
              })}>{charge.provisional ? "Merge verified booking" : "Link existing movement"}</Button>}
              {review?.issue === "duplicate_candidate" && <Button size={size} disabled={busy || !reason.trim()}
                onClick={() => void act("source", { mode: "register_distinct", reason })}>Register as distinct</Button>}
              {(charge.correction || review?.issue === "correction_review") && <Button size={size} disabled={busy || !reason.trim()}
                onClick={() => void act("source", { mode: "acknowledge_correction", reason })}>Record correction review</Button>}
            </div>
          </ApplicationPageStack>
        </ApplicationCard>}
        {actionable && !sourceProblem && !charge.pending && charge.state !== "retry" && <>
          {charge.state === "queued" ? <div className="banking-actions"><Button size={size} pending={busy} onClick={() => void act("analyze")}>Analyze charge</Button></div> :
            <ApplicationCard header={<h4>{review?.vendor && !searchVendor ? "Vendor bills and payments" : "Confirm vendor"}</h4>}>
              <ApplicationPageStack>
                {review?.vendor && <p>Vendor · {review.vendor.label}</p>}
                {charge.alias && <p>Merchant mapping · {charge.alias.party_label}</p>}
                {review?.vendor && !charge.payment_uid && !searchVendor && <div>
                  <Button size={size} onClick={() => setSearchVendor(true)}>Choose another vendor</Button>
                </div>}
                {(!review?.vendor || searchVendor) && !charge.payment_uid && <>
                  <form className="banking-review-search" onSubmit={event => {
                    event.preventDefault(); if (query.trim()) { setParty(""); void act("analyze", { merchant_query: query.trim() }); }
                  }}>
                    <FormField label="Vendor name"><Input value={query} maxLength={250} onChange={event => setQuery(event.target.value)} /></FormField>
                    <Button type="submit" size={size} pending={busy} disabled={!query.trim()}>Search vendors</Button>
                  </form>
                  {choices.length > 0 && <FormField label="Vendor">
                    <FieldPicker fullWidth value={party || null} onValueChange={setParty}
                      options={choices.map(row => ({ value: row.party_uid, label: row.label }))} />
                  </FormField>}
                  {!!party && <div className="banking-actions">
                    {!charge.alias && <label><input type="checkbox" checked={remember} onChange={event => setRemember(event.target.checked)} /> Remember this merchant mapping</label>}
                    <Button size={size} pending={busy} onClick={() => {
                      void act("vendor", { party_uid: party, remember }); setSearchVendor(false);
                    }}>Confirm vendor</Button>
                    {aliasConflict && <Button size={size} disabled={busy} onClick={() => void correctMapping()}>Correct merchant mapping</Button>}
                  </div>}
                </>}
                {review?.vendor && !searchVendor && <>
                  {!bills.length && <p>No posted bills with an outstanding balance are available for this vendor.</p>}
                  <div className="banking-actions"><Button size={size} pending={busy} onClick={() => void act("analyze")}>Recheck bills</Button></div>
                  {!review.issue && paymentOptions.length > 0 && <>
                    <FormField label="Vendor payment" disabled={busy}>
                      <FieldPicker fullWidth value={payment} onValueChange={setPayment} options={paymentOptions} />
                    </FormField>
                    {selectedPayment && <p>{selectedPayment.applied_allocations.length} existing allocations · {selectedPayment.remaining} {selectedPayment.currency_code} available</p>}
                    {review.proposal && <div className="banking-actions">
                      <span>{review.proposal.trusted ? "The bank reference matches a bill." : "The bank description mentions a bill reference."}</span>
                      <Button size={size} onClick={() => {
                        const proposal = review.proposal!;
                        setAmounts(current => ({ ...current, [proposal.invoice_uid]: proposal.amount }));
                      }}>Use suggested amount</Button>
                    </div>}
                    {bills.map(bill => <div key={bill.invoice_uid} className="banking-bill-choice">
                      <ResourceBill bill={bill} />
                      <FormField label={"Allocation for " + bill.reference} disabled={busy}>
                        <Input disabled={busy} inputMode="decimal" value={amounts[bill.invoice_uid] ?? ""} onChange={event =>
                          setAmounts(current => ({ ...current, [bill.invoice_uid]: event.target.value }))} />
                      </FormField>
                    </div>)}
                    <div><Button size={size} variant="primary" pending={busy}
                      disabled={busy || !amountsValid
                      || (!validAmounts.length && (Boolean(charge.payment_uid) || !selectedPayment?.applied_allocations.length))
                      || (payment !== "create" && !selectedPayment)}
                      onClick={() => void act("confirm", {
                        request_uid: crypto.randomUUID(), payment_uid: payment === "create" ? undefined : payment,
                        allocations: validAmounts.map(([invoice_uid, amount]) => ({ invoice_uid, amount })),
                      })}>Confirm allocation</Button></div>
                  </>}
                </>}
                {review?.next_cursor && <div><Button size={size} disabled={busy} onClick={() => void act("analyze", {
                  cursor: review.next_cursor, merchant_query: review.query?.merchant_query,
                }, { keepAmounts: true })}>More candidates</Button></div>}
              </ApplicationPageStack>
            </ApplicationCard>}
        </>}
        {actionable && !charge.pending && !charge.payment_uid && charge.state !== "retry" &&
          <ApplicationCard header={<h4>Record a non-bill charge</h4>}>
            <ApplicationPageStack>
              <FormField label="Purpose"><FieldPicker fullWidth value={disposition || null} onValueChange={setDisposition}
                options={dispositionOptions} /></FormField>
              {disposition && <>
                <FormField label="Reason"><Textarea maxLength={500} value={reason} onChange={event => setReason(event.target.value)} /></FormField>
                <div><Button size={size} pending={busy} disabled={!reason.trim()} onClick={() => void act("disposition", {
                  kind: disposition, reason,
                })}>Record disposition</Button></div>
              </>}
            </ApplicationPageStack>
          </ApplicationCard>}
      </>}
    </ApplicationPageStack>
  </ResourceDetailShell>;
}

function ResourceBill({ bill }: { bill: Bill }) {
  return <div><strong>{bill.reference}</strong>
    <div>{bill.supplier_reference !== bill.reference && <>{bill.supplier_reference} · </>}{bill.document_date} · {bill.remaining} {bill.currency_code} outstanding</div>
  </div>;
}
