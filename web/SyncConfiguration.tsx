import { ResourceIconLabelCell } from "@dev-mainsequence/command-center-sdk/views";
import { AccountTime } from "./AccountList";

export type SyncConfiguration =
  | { mode: "manual" | "off" }
  | {
    mode: "scheduled";
    cadence: { kind: "daily" | "weekly"; local_time: string };
    time_zone: string;
    status: "active" | "paused";
    next_run_at: string | null;
    window_start?: string;
    issue?: string | null;
    retry_at?: string | null;
  };

export function AccountSyncConfiguration({ config }: { config?: SyncConfiguration }) {
  if (config?.mode === "manual") return <ResourceIconLabelCell label="Manual only" meta="Choose dates at each sync" />;
  if (config?.mode === "off") return <>Off</>;
  if (config?.mode !== "scheduled") return <>Configuration unavailable</>;
  const { cadence } = config;
  const frequency = cadence.kind === "daily"
    ? `Daily at ${cadence.local_time}`
    : `Mondays at ${cadence.local_time}`;
  return <ResourceIconLabelCell label={frequency} meta={`${config.time_zone} · Since the previous scheduled time`} />;
}

export function AccountNextSync({ config }: { config?: SyncConfiguration }) {
  if (config?.mode === "manual" || config?.mode === "off") return <>Not scheduled</>;
  if (config?.mode !== "scheduled") return <>Unknown</>;
  if (config.issue === "renew") return <>Paused · Check account access</>;
  if (config.status === "paused") return <>Paused</>;
  if (config.retry_at) return <>{config.issue === "quota" && <>Bank read limit reached<br /></>}Due <AccountTime value={config.next_run_at} timeZone={config.time_zone} fallback="Unknown" />
    <br />Retry <AccountTime value={config.retry_at} timeZone={config.time_zone} fallback="Pending" /></>;
  return <AccountTime value={config.next_run_at} timeZone={config.time_zone} fallback="Awaiting confirmation" />;
}
