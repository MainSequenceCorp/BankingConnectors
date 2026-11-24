import { useEffect, useMemo, useRef, useState } from "react";
import { Button, type ButtonSize } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import type { BankGrant } from "./BankProvider";
import { AccountTime } from "./AccountList";
import { FieldPicker, FormField } from "./FormField";
import { AccountNextSync, type SyncConfiguration } from "./SyncConfiguration";
import type { ConnectorRequest } from "./transport";

export function AutomaticSync({ grant, binding, request, size, saved }: {
  grant: BankGrant; binding: string; request: ConnectorRequest; size: ButtonSize;
  saved: (config: SyncConfiguration, revision: string) => void;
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
  const changed = frequency !== (current?.cadence.kind ?? "off");
  useEffect(() => {
    setError("");
    setPreview(undefined);
    if (!changed) return;

    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void request<SyncConfiguration>(path + "preview/", { ...command, request_uid: crypto.randomUUID(), frequency }, controller.signal)
        .then(config => { if (!controller.signal.aborted) setPreview({ key: frequency, config }); })
        .catch(cause => { if (!controller.signal.aborted) setError(cause.message); });
    }, 150);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [request, path, command, frequency, changed]);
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
    <form onSubmit={event => { event.preventDefault(); if (changed && !busy && selected) void save(); }}>
      <ApplicationPageStack>
        <FormField label="Automatic sync" help="Banking has read-only access. Review automatically synced transactions in Sync history.">
          <FieldPicker ariaLabel="Automatic sync" presentation="auto" fullWidth value={frequency} options={[
            { value: "off", label: "Off", subtitle: "Sync manually when needed." },
            { value: "daily", label: "Daily at 00:00 UTC", subtitle: "Reads the previous day’s transactions." },
            { value: "weekly", label: "Mondays at 00:00 UTC", subtitle: "Reads the previous Monday through Sunday." },
          ]} onValueChange={value => { if (value === "off" || value === "daily" || value === "weekly") setFrequency(value); }} />
        </FormField>

        {!changed && <dl className="banking-facts"><dt>Next sync</dt><dd><AccountNextSync config={grant.sync_configuration} /></dd></dl>}
        {changed && selected && frequency === "off" && <p>Automatic reads will stop when you save.</p>}
        {changed && next && <p aria-live="polite">Next read covers <AccountTime value={next.window_start} timeZone={next.time_zone} fallback="Pending" /> to <AccountTime value={next.next_run_at} timeZone={next.time_zone} fallback="Pending" />.</p>}
        {error && <p role="alert">{error}</p>}
        {changed && <div className="banking-actions">
          <Button size={size} type="submit" variant="primary" disabled={busy || !selected}>{busy ? "Saving…" : "Save changes"}</Button>
          <Button size={size} type="button" variant="ghost" disabled={busy} onClick={() => setFrequency(current?.cadence.kind ?? "off")}>Cancel</Button>
        </div>}
      </ApplicationPageStack>
    </form>
  </section>;
}
