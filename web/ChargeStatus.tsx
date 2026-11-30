import { ResourceStatusCell } from "@dev-mainsequence/command-center-sdk/views";

export const chargeStates = {
  queued: "Ready to analyze", source_review: "Source needs review", vendor_review: "Choose vendor",
  awaiting_bill: "Awaiting bill", ready: "Review allocation", retry: "Retry required",
  partial: "Partially allocated", allocated: "Allocated", other: "Disposition recorded", merged: "Merged",
};
export type ChargeState = keyof typeof chargeStates;
export type ChargeRow = {
  uid: string; merchant_descriptor: string; booking_date: string; signed_amount: string;
  currency_code: string; state: ChargeState; remaining: string | null;
};
export function chargeLabel(row: ChargeRow) {
  return row.merchant_descriptor || "Unknown merchant";
}

export function ChargeStatus({ state }: { state: ChargeState }) {
  return <ResourceStatusCell label={chargeStates[state]} tone={
    state === "allocated" ? "success" : state === "retry" || state === "source_review" || state === "partial" ? "warning" : "neutral"
  } />;
}
