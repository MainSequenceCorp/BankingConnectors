import { useCallback, useEffect, useState } from "react";
import { Button, type ButtonSize } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { EntitySummary } from "@dev-mainsequence/command-center-sdk/views";
import { BankTransactionSync, type BankGrant, type Provider } from "./BankProvider";
import { chargeStates, type ChargeState } from "./ChargeStatus";
import { BankingRequestError, type ConnectorRequest } from "./transport";

type Booking = {
  row_locator: number;
  bank_charge_uid?: string;
  bank_charge_state?: ChargeState;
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
const bookingDiagnostics: Record<string, string> = {
  not_booked: "The bank has yet to book this transaction.",
  unknown_amount: "The bank did not provide a usable amount.",
  unstable_identity: "The bank did not provide a stable transaction reference.",
  invalid_booking: "The bank returned incomplete transaction details.",
  unexpected_currency: "The transaction currency differs from the connected account currency.",
};

function BookingSummary({ row, pending, actionSize, onSubmit, onCharge }: { row: Booking; pending: boolean; actionSize: ButtonSize; onSubmit: () => void; onCharge: (uid: string) => void }) {
  const canSubmit = Boolean(!row.bank_charge_uid && row.claim_token && row.commit_claim_token);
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
        ...(row.bank_charge_state ? [{ key: "charge-review", label: chargeStates[row.bank_charge_state] }] : []),
        ...(row.correction ? [{ key: "correction", label: row.correction === "reversal" ? "Reversal" : "Correction" }] : []),
      ],
      inline_fields: fields,
      highlight_fields: [],
      stats: [],
      summary_warning: row.diagnostic
        ? bookingDiagnostics[row.diagnostic] ?? "This transaction is unavailable for Finance review."
        : canSubmit || row.bank_charge_uid ? null : "This transaction is unavailable for Finance review.",
    }}
    actions={row.bank_charge_uid ? <Button size={actionSize} onClick={() => onCharge(row.bank_charge_uid!)}>Open charge review</Button> : canSubmit ? <Button size={actionSize} disabled={pending} onClick={onSubmit}>Submit booking to Finance</Button> : undefined}
  />;
}

type BookingPage = { items: Booking[]; next_cursor?: string };

export function AccountTransactions({ grant, provider, binding, size, request, path, onRead, refresh, onCharge }: {
  grant: BankGrant; provider: Provider; binding: string; size: ButtonSize; request: ConnectorRequest;
  path?: string; onRead: (path: string) => void; refresh: () => void; onCharge: (uid: string) => void;
}) {
  const [manual, setManual] = useState(false);
  const [page, setPage] = useState<BookingPage>();
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [revision, retry] = useState(0);
  const read = useCallback((path: string, cursor?: string, signal?: AbortSignal) =>
    request<BookingPage>(path, { binding, connection_uid: grant.uid, cursor }, signal), [binding, grant.uid, request]);

  useEffect(() => {
    const controller = new AbortController();
    setPage(undefined); setError(""); setNotice("");
    if (path) void read(path, undefined, controller.signal)
      .then(result => { if (!controller.signal.aborted) setPage(result); })
      .catch(cause => {
        if (!controller.signal.aborted) setError(cause instanceof BankingRequestError && cause.status === 404
          ? "This transaction preview is no longer available." : cause.message);
      });
    return () => controller.abort();
  }, [path, read, revision]);

  async function run(action: () => Promise<void>) {
    setBusy(true); setError(""); setNotice("");
    try { await action(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : "Couldn’t complete the request."); }
    finally { setBusy(false); }
  }

  return <ApplicationPageStack>
    <div className="banking-actions"><Button size={size} aria-expanded={manual} disabled={busy}
      onClick={() => setManual(!manual)}>{manual ? "Close date selection" : "Sync transactions"}</Button></div>
    {manual && <BankTransactionSync provider={provider} grant={grant} connector={request} binding={binding}
      busy={busy} actionSize={size} run={run} onPreview={async nextPath => {
        onRead(nextPath); setManual(false); refresh();
      }} />}
    {error && <div role="alert" className="banking-actions">{error}
      {path && !page && <Button size={size} onClick={() => retry(value => value + 1)}>Retry preview</Button>}</div>}
    {notice && <p role="status">{notice}</p>}
    {!path && !manual && <p>{grant.has_synced ? "Choose a period to sync and review transactions." : "No transactions synced yet."}</p>}
    {path && !page && !error && <p role="status">Loading transactions…</p>}
    {page && <section aria-label="Transactions ready for review"><ApplicationPageStack>
      {page.items.length === 0 && <p>No transactions in this sync.</p>}
      {page.items.map(row => <BookingSummary key={row.row_locator} row={row} onCharge={onCharge} pending={busy} actionSize={size} onSubmit={() => void run(async () => {
        await request("/banking/bookings/deliver/", { reference: crypto.randomUUID(), review: row.claim_token, commit: row.commit_claim_token });
        setNotice("Booking submitted for Finance review.");
      })} />)}
      {page.next_cursor && path && <Button size={size} disabled={busy} onClick={() => void run(async () => {
        const more = await read(path, page.next_cursor);
        setPage({ ...more, items: [...page.items, ...more.items] });
      })}>More bookings</Button>}
    </ApplicationPageStack></section>}
  </ApplicationPageStack>;
}
