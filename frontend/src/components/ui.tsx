"use client";

/** Small presentational primitives shared across pages. */

import type { ReactNode } from "react";

import { STATUS_COLOR } from "@/lib/graph";
import type { NodeStatus } from "@/lib/types";

export function StatusBadge({ status }: { status: NodeStatus }) {
  const color = STATUS_COLOR[status] ?? "#64748b";
  return (
    <span
      className="chip"
      style={{
        color,
        borderColor: `${color}55`,
        backgroundColor: `${color}18`,
      }}
    >
      <span
        className={`h-1.5 w-1.5 rounded-full ${
          status === "RUNNING" ? "animate-pulse" : ""
        }`}
        style={{ backgroundColor: color }}
      />
      {status}
    </span>
  );
}

export function StatCard({
  label,
  value,
  sub,
  tone = "default",
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  tone?: "default" | "good" | "bad" | "warn";
}) {
  const toneClass = {
    default: "text-ink",
    good: "text-state-completed",
    bad: "text-state-failed",
    warn: "text-state-waiting",
  }[tone];

  return (
    <div className="panel p-4">
      <div className="text-xs uppercase tracking-wide text-muted">{label}</div>
      <div className={`mt-1.5 text-2xl font-semibold ${toneClass}`}>{value}</div>
      {sub ? <div className="mt-1 text-xs text-muted">{sub}</div> : null}
    </div>
  );
}

export function EmptyState({
  title,
  body,
  action,
}: {
  title: string;
  body: string;
  action?: ReactNode;
}) {
  return (
    <div className="panel flex flex-col items-center justify-center gap-3 p-10 text-center">
      <div className="text-sm font-semibold">{title}</div>
      <p className="max-w-md text-sm text-muted">{body}</p>
      {action}
    </div>
  );
}

export function ErrorNotice({
  title = "Something went wrong",
  messages,
  onDismiss,
}: {
  title?: string;
  messages: string[];
  onDismiss?: () => void;
}) {
  if (!messages.length) return null;
  return (
    <div className="rounded-xl border border-red-500/40 bg-red-500/10 p-3 text-sm">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="font-semibold text-red-200">{title}</div>
          <ul className="mt-1 list-disc space-y-0.5 pl-4 text-red-200/90">
            {messages.map((message, index) => (
              <li key={index}>{message}</li>
            ))}
          </ul>
        </div>
        {onDismiss ? (
          <button className="text-red-200/70 hover:text-red-100" onClick={onDismiss}>
            ✕
          </button>
        ) : null}
      </div>
    </div>
  );
}

export function Spinner({ label }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 text-sm text-muted">
      <span className="h-3 w-3 animate-spin rounded-full border-2 border-accent border-t-transparent" />
      {label ?? "Loading…"}
    </div>
  );
}

export function Bar({
  value,
  max,
  color,
}: {
  value: number;
  max: number;
  color: string;
}) {
  const pct = max > 0 ? Math.max(2, (value / max) * 100) : 0;
  return (
    <div className="h-2 w-full overflow-hidden rounded-full bg-canvas">
      <div
        className="h-full rounded-full transition-all"
        style={{ width: `${pct}%`, backgroundColor: color }}
      />
    </div>
  );
}
