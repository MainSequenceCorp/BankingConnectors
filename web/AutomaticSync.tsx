import { useEffect, useMemo, useRef, useState } from "react";
import { Button, type ButtonSize } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import type { BankGrant } from "./BankProvider";
import { AccountTime } from "./AccountList";
import { FieldPicker, FormField } from "./FormField";
import type { SyncConfiguration } from "./SyncConfiguration";
import type { ConnectorRequest } from "./transport";

export function AutomaticSync({ grant, label, binding, request, size, close, saved }: {
  grant: BankGrant; label: string; binding: string; request: ConnectorRequest; size: ButtonSize;
  close: () => void; saved: (config: SyncConfiguration, revision: string) => void;
}) {
  const current = grant.sync_configuration?.mode === "scheduled" ? grant.sync_configuration : undefined;
  const [frequency, setFrequency] = useState<"off" | "daily" | "weekly">(current?.cadence.kind ?? "off");
  const [preview, setPreview] = useState<{ key: string; config: SyncConfiguration }>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const receipt = useRef<{ key: string; uid: string } | undefined>(undefined);
  const path = "/connections/" + grant.uid + "/automatic-sync/";
  const command = useMemo(() => ({ binding, expected_generation: grant.generation, expected_revision: grant.schedule_revision ?? null }),
    [binding, grant.generation, grant.schedule_revision]);
  useEffect(() => {
    setError("");

    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void request<SyncConfiguration>(path + "preview/", { ...command, request_uid: crypto.randomUUID(), frequency }, controller.signal)
        .then(config => { if (!controller.signal.aborted) setPreview({ key: frequency, config }); })
        .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    }, 150);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [request, path, command, frequency]);
  async function save() {
    setBusy(true); setError("");
    const saveKey = frequency;
    if (receipt.current?.key !== saveKey) receipt.current = { key: saveKey, uid: crypto.randomUUID() };
    const revision = receipt.current.uid;
    try {
      const config = await request<SyncConfiguration>(path, { ...command, frequency, request_uid: revision });
      saved(config, revision);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Couldn’t save the schedule.");
    } finally { setBusy(false); }
  }
  const selected = preview?.key === frequency ? preview.config : undefined;
  const next = selected?.mode === "scheduled" ? selected : undefined;
  return <section aria-label="Automatic sync settings">
    <form onSubmit={event => { event.preventDefault(); if (!busy && selected) void save(); }}>
      <ApplicationPageStack>
        <h2>Automatic sync · {label}</h2>
        <p>Daily reads run at 00:00 UTC. Weekly reads run on Mondays at 00:00 UTC. Transactions are read-only and available for review.</p>
        <FormField label="Automatic sync" help="Choose how often Banking checks this account for transactions.">
          <FieldPicker ariaLabel="Automatic sync frequency" value={frequency} options={[
            { value: "off", label: "Off" }, { value: "daily", label: "Daily" }, { value: "weekly", label: "Weekly" },
          ]} onValueChange={value => { if (value === "off" || value === "daily" || value === "weekly") setFrequency(value); }} />
        </FormField>

        {next && <p aria-live="polite">Next read covers <AccountTime value={next.window_start} timeZone={next.time_zone} fallback="Pending" /> to <AccountTime value={next.next_run_at} timeZone={next.time_zone} fallback="Pending" />.</p>}
        {error && <p role="alert">{error}</p>}
        <div className="banking-actions">
          <Button size={size} type="submit" variant="primary" disabled={busy || !selected || frequency === (current?.cadence.kind ?? "off")}>{busy ? "Saving…" : "Save changes"}</Button>
          <Button size={size} type="button" variant="ghost" disabled={busy} onClick={close}>Cancel</Button>
        </div>
      </ApplicationPageStack>
    </form>
  </section>;
}
