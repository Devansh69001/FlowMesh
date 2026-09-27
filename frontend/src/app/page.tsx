"use client";

/**
 * Monitoring dashboard.
 *
 * Every figure comes from `GET /metrics/dashboard`, which aggregates
 * persisted execution rows. Where there is no data the backend returns null
 * and this page renders an em dash — it never shows a 0% that was really
 * "nothing has run yet".
 */

import Link from "next/link";
import { useEffect, useState } from "react";

import { Bar, EmptyState, ErrorNotice, Spinner, StatCard, StatusBadge } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import {
  formatDuration,
  formatNumber,
  formatPercent,
  relativeTime,
} from "@/lib/format";
import type { DashboardMetrics } from "@/lib/types";

const CATEGORY_COLOR: Record<string, string> = {
  validation: "#f59e0b",
  timeout: "#fb923c",
  network: "#38bdf8",
  provider: "#a78bfa",
  security: "#f87171",
  configuration: "#facc15",
  transform: "#34d399",
  cancelled: "#a1a1aa",
  internal: "#f472b6",
};

export default function DashboardPage() {
  const [metrics, setMetrics] = useState<DashboardMetrics | null>(null);
  const [windowDays, setWindowDays] = useState(30);
  const [loading, setLoading] = useState(true);
  const [errors, setErrors] = useState<string[]>([]);

  useEffect(() => {
    let cancelled = false;
    const load = async () => {
      try {
        const result = await api.dashboard(windowDays);
        if (!cancelled) {
          setMetrics(result);
          setErrors([]);
        }
      } catch (error) {
        if (!cancelled) {
          setErrors(
            error instanceof ApiError ? error.issues : [(error as Error).message],
          );
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };
    load();
    const timer = setInterval(load, 10_000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [windowDays]);

  if (loading && !metrics) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <Spinner label="Loading metrics…" />
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-6xl flex-1 p-6">
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <div>
          <h1 className="text-xl font-semibold">Dashboard</h1>
          <p className="text-sm text-muted">
            Live health of every workflow run, computed from persisted
            execution records.
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <select
            className="input !w-auto !py-1.5 text-xs"
            value={windowDays}
            onChange={(event) => setWindowDays(Number(event.target.value))}
          >
            {[1, 7, 30, 90].map((days) => (
              <option key={days} value={days}>
                Last {days} day{days > 1 ? "s" : ""}
              </option>
            ))}
          </select>
          <Link href="/workflows/new" className="btn btn-primary">
            + New workflow
          </Link>
        </div>
      </div>

      {errors.length ? (
        <div className="mb-4">
          <ErrorNotice
            title="Cannot load metrics"
            messages={errors}
            onDismiss={() => setErrors([])}
          />
        </div>
      ) : null}

      {!metrics ? null : metrics.executions_total === 0 ? (
        <EmptyState
          title="No runs recorded yet"
          body="Create a workflow and press Run, or seed the four shipped examples with `python -m scripts.seed_examples`. Metrics appear here as soon as something executes."
          action={
            <Link href="/workflows" className="btn btn-primary">
              Go to workflows
            </Link>
          }
        />
      ) : (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard
              label="Workflow success rate"
              value={formatPercent(metrics.success_rate)}
              sub={`${metrics.completed} completed of ${
                metrics.completed + metrics.failed + metrics.cancelled
              } finished`}
              tone={
                metrics.success_rate === null
                  ? "default"
                  : metrics.success_rate >= 0.9
                    ? "good"
                    : metrics.success_rate >= 0.6
                      ? "warn"
                      : "bad"
              }
            />
            <StatCard
              label="Failure rate"
              value={formatPercent(metrics.failure_rate)}
              sub={`${metrics.failed} failed · ${metrics.cancelled} cancelled`}
              tone={metrics.failed > 0 ? "bad" : "default"}
            />
            <StatCard
              label="Avg execution time"
              value={formatDuration(metrics.avg_duration_ms)}
              sub={`p95 ${formatDuration(metrics.p95_duration_ms)}`}
            />
            <StatCard
              label="Node success rate"
              value={formatPercent(metrics.node_success_rate)}
              sub={`${formatNumber(metrics.node_executions_total)} node records`}
            />
          </div>

          <div className="grid gap-3 lg:grid-cols-3">
            <div className="panel p-4 lg:col-span-2">
              <h2 className="mb-3 text-sm font-semibold">
                Executions per day
                <span className="ml-2 text-xs font-normal text-muted">
                  last {metrics.window_days} days · {metrics.executions_window} runs
                </span>
              </h2>
              {metrics.executions_by_day.length === 0 ? (
                <p className="py-6 text-center text-xs text-muted">
                  No runs in this window.
                </p>
              ) : (
                <DayChart data={metrics.executions_by_day} />
              )}
            </div>

            <div className="panel p-4">
              <h2 className="mb-3 text-sm font-semibold">Reliability</h2>
              <dl className="space-y-2.5 text-xs">
                <Row
                  label="Retry frequency"
                  value={
                    metrics.retry_rate === null
                      ? "—"
                      : `${metrics.retry_rate.toFixed(3)} extra attempts / node`
                  }
                />
                <Row label="Nodes that retried" value={formatNumber(metrics.nodes_retried)} />
                <Row label="Currently running" value={formatNumber(metrics.running)} />
                <Row label="Workflows saved" value={formatNumber(metrics.workflows_total)} />
                <Row label="LLM calls" value={formatNumber(metrics.llm_calls)} />
                <Row
                  label="Tokens"
                  value={formatNumber(metrics.token_usage?.total_tokens ?? 0)}
                />
              </dl>
              {metrics.llm_calls > 0 && metrics.token_usage_reported === false ? (
                <p className="mt-3 rounded-lg border border-edge bg-canvas/60 p-2 text-[10px] leading-relaxed text-muted">
                  Token counts include locally estimated figures (~4 chars per
                  token) because at least one provider did not report usage.
                  They are indicative, not billing data.
                </p>
              ) : null}
            </div>
          </div>

          <div className="grid gap-3 lg:grid-cols-2">
            <div className="panel p-4">
              <h2 className="mb-3 text-sm font-semibold">Failure categories</h2>
              {Object.keys(metrics.failure_categories).length === 0 ? (
                <p className="py-4 text-center text-xs text-state-completed">
                  No failures in this window.
                </p>
              ) : (
                <div className="space-y-2.5">
                  {Object.entries(metrics.failure_categories)
                    .sort((a, b) => b[1] - a[1])
                    .map(([category, count]) => (
                      <div key={category}>
                        <div className="mb-1 flex justify-between text-xs">
                          <span className="capitalize">{category}</span>
                          <span className="font-mono text-muted">{count}</span>
                        </div>
                        <Bar
                          value={count}
                          max={Math.max(...Object.values(metrics.failure_categories))}
                          color={CATEGORY_COLOR[category] ?? "#64748b"}
                        />
                      </div>
                    ))}
                </div>
              )}
            </div>

            <div className="panel p-4">
              <h2 className="mb-3 text-sm font-semibold">Top node failures</h2>
              {metrics.top_node_failures.length === 0 ? (
                <p className="py-4 text-center text-xs text-state-completed">
                  No node failures in this window.
                </p>
              ) : (
                <ul className="space-y-2">
                  {metrics.top_node_failures.map((failure) => (
                    <li
                      key={`${failure.workflow_id}:${failure.node_id}`}
                      className="rounded-lg border border-edge bg-canvas/40 p-2"
                    >
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="truncate font-medium">{failure.name}</span>
                        <span className="code shrink-0">{failure.node_type}</span>
                        <span className="shrink-0 font-mono text-red-300">
                          {failure.failures}×
                        </span>
                      </div>
                      {failure.last_error ? (
                        <p className="mt-1 truncate text-[10px] text-muted">
                          {failure.last_category ? (
                            <span className="code mr-1">{failure.last_category}</span>
                          ) : null}
                          {failure.last_error}
                        </p>
                      ) : null}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>

          <div className="panel p-4">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold">Recent executions</h2>
              <Link href="/executions" className="text-xs text-muted hover:text-ink">
                View all →
              </Link>
            </div>
            {metrics.recent_executions.length === 0 ? (
              <p className="py-4 text-center text-xs text-muted">Nothing yet.</p>
            ) : (
              <table className="w-full text-left text-xs">
                <thead className="text-[10px] uppercase tracking-wide text-muted">
                  <tr>
                    <th className="py-1.5 font-medium">Workflow</th>
                    <th className="py-1.5 font-medium">Status</th>
                    <th className="py-1.5 font-medium">Failure</th>
                    <th className="py-1.5 font-medium">Duration</th>
                    <th className="py-1.5 font-medium">When</th>
                  </tr>
                </thead>
                <tbody>
                  {metrics.recent_executions.map((execution) => (
                    <tr key={execution.id} className="border-t border-edge/60">
                      <td className="py-1.5">
                        <Link
                          href={`/executions/${execution.id}`}
                          className="hover:text-accent"
                        >
                          {execution.workflow_name || execution.workflow_id}
                        </Link>
                      </td>
                      <td className="py-1.5">
                        <StatusBadge status={execution.status} />
                      </td>
                      <td className="py-1.5 text-muted">
                        {execution.error_category ? (
                          <>
                            <span className="code">{execution.error_category}</span>
                            {execution.failed_node_id ? (
                              <span className="ml-1 font-mono text-[10px]">
                                @{execution.failed_node_id}
                              </span>
                            ) : null}
                          </>
                        ) : (
                          "—"
                        )}
                      </td>
                      <td className="py-1.5 font-mono">
                        {formatDuration(execution.duration_ms)}
                      </td>
                      <td className="py-1.5 text-muted">
                        {relativeTime(execution.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center justify-between">
      <dt className="text-muted">{label}</dt>
      <dd className="font-mono">{value}</dd>
    </div>
  );
}

function DayChart({
  data,
}: {
  data: { date: string; total: number; completed: number; failed: number }[];
}) {
  const max = Math.max(...data.map((d) => d.total), 1);
  return (
    <div className="flex h-44 items-end justify-start gap-1.5 overflow-x-auto">
      {data.map((day) => {
        const completedHeight = (day.completed / max) * 100;
        const failedHeight = (day.failed / max) * 100;
        const otherHeight =
          ((day.total - day.completed - day.failed) / max) * 100;
        return (
          <div
            key={day.date}
            className="flex min-w-[28px] max-w-[64px] flex-1 flex-col items-center gap-1"
            title={`${day.date}: ${day.total} run(s), ${day.completed} completed, ${day.failed} failed`}
          >
            <div className="flex h-36 w-full flex-col justify-end gap-0.5">
              {failedHeight > 0 ? (
                <div
                  className="w-full rounded-t bg-state-failed"
                  style={{ height: `${failedHeight}%` }}
                />
              ) : null}
              {otherHeight > 0 ? (
                <div
                  className="w-full bg-state-cancelled"
                  style={{ height: `${otherHeight}%` }}
                />
              ) : null}
              <div
                className="w-full rounded-b bg-state-completed"
                style={{ height: `${completedHeight}%` }}
              />
            </div>
            <span className="text-[9px] text-muted">{day.date.slice(5)}</span>
          </div>
        );
      })}
    </div>
  );
}
