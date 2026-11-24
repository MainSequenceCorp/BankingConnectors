import { useMemo, type ReactNode } from "react";
import {
  defineResourceApplication, type ResourceAdapter, type ResourceColumnDefinition,
} from "@dev-mainsequence/command-center-sdk/resource";
import { ResourceListPage } from "@dev-mainsequence/command-center-sdk/views";

export function AccountList<T>({ id, title, rows, getId, columns, headerAction, empty, renderItem }: {
  id: string;
  title: string;
  rows: readonly T[];
  getId: (row: T) => string;
  columns: ResourceColumnDefinition<T, ReactNode>[];
  renderItem?: (row: T) => ReactNode;
  headerAction?: ReactNode;
  empty?: string;
}) {
  const adapter = useMemo<ResourceAdapter<T, string>>(() => ({
    async list({ pageIndex, pageSize }) {
      const start = pageIndex * pageSize;
      return {
        items: rows.slice(start, start + pageSize),
        pageInfo: { pageIndex, pageSize, totalItems: rows.length, hasPreviousPage: pageIndex > 0, hasNextPage: start + pageSize < rows.length },
      };
    },
  }), [rows]);
  const definition = defineResourceApplication({ id, label: title, itemLabel: "account", adapter, getId, columns });
  return <div className="banking-account-list">
    <ResourceListPage embedded definition={definition} tablePresentation="auto" searchable={false}
      renderCard={renderItem} headerAccessory={headerAction} emptyContent={empty} />
  </div>;
}

const timeOptions: Intl.DateTimeFormatOptions = {
  year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short",
};
const timestampFormat = new Intl.DateTimeFormat(undefined, timeOptions);

export function AccountTime({ value, fallback, timeZone }: { value?: string | null; fallback: string; timeZone?: string }) {
  if (!value) return <>{fallback}</>;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return <>Date unavailable</>;
  try {
    const format = timeZone ? new Intl.DateTimeFormat(undefined, { ...timeOptions, timeZone }) : timestampFormat;
    return <time dateTime={value}>{format.format(date)}</time>;
  } catch (error) {
    if (error instanceof RangeError) return <>Date unavailable</>;
    throw error;
  }
}
