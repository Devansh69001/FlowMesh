"use client";

/** A single execution: summary, per-node log, input and final output. */

import Link from "next/link";
import { useParams } from "next/navigation";
import { Fragment, useEffect, useState } from "react";

import { ErrorNotice, Spinner, StatCard, StatusBadge } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import {
  formatDateTime,
  formatDuration,
  formatTime,
  prettyJson,
  summarise,
} from "@/lib/format";
import { NODE_META } from "@/lib/graph";
import type { Execution, NodeType } from "@/lib/types";

export default function ExecutionDetailPage() {
  const params = useParams<{ id: string }>();
  const [execution, setExecution] = useState<Execution | null>(null);
  const [loading, setLoading] = useState(true);
  const [errors, setErrors] = useState<string[]>([]);
  const [expanded, setExpanded] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setInterval> | null = null;

    const load = async () => {
      try {
        const result = await api.getExecution(params.id);
        if (cancelled) return;
        setExecution(result);
        setErrors([]);
        // Stop polling once the run reaches a terminal state.
        if (
          timer &&
          ["COMPLETED", "FAILED", "CANCELLED"].includes(result.status)
        ) {
          clearInterval(timer);
          timer = null;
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
    timer = setInterval(load, 2_000);
    return () => {
      cancelled = true;
      if (timer) clearInterval(timer);
    };
  }, [params.id]);

  if (loading) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <Spinner label="Loading execution…" />
      </div>
    );
  }

  if (!execution) {
    return (
      <div className="mx-auto w-full max-w-4xl p-6">
        <ErrorNotice title="Execution not found" messages={errors} />
        <Link href="/executions" className="btn mt-4">
          ← Back to executions
        </Link>
      </div>
    );
  }

  const running = !["COMPLETED", "FAILED", "CANCELLED"].includes(execution.status);
  const completedNodes = execution.node_executions.filter(
    (row) => row.status === "COMPLETED",
  ).length;
  const totalAttempts = execution.node_executions.reduce(
    (sum, row) => sum + row.attempts,
    0,
  );
  const tokens = execution.node_executions.reduce(
    (sum, row) => sum + (row.token_usage?.total_tokens ?? 0),
    0,
  );

  return (
    <div className="mx-auto w-full max-w-6xl flex-1 space-y-4 p-6">
      <div className="flex flex-wrap items-center gap-3">
        <Link href="/executions" className="text-sm text-muted hover:text-ink">
          ← Executions
        </Link>
        <h1 className="text-lg font-semibold">
          {execution.workflow_name || execution.workflow_id}
        </h1>
        <StatusBadge status={execution.status} />
        <span className="font-mono text-xs text-muted">
          {execution.id} · workflow v{execution.workflow_version}
        </span>
        <div className="ml-auto flex items-center gap-2">
          {running ? (
            <button
              className="btn btn-danger text-xs"
              onClick={async () => {
                try {
                  await api.cancelExecution(execution.id);
                } catch (error) {
                  setErrors(
                    error instanceof ApiError
                      ? error.issues
                      : [(error as Error).message],
                  );
                }
              }}
            >
              Cancel run
            </button>
          ) : null}
          <Link href={`/workflows/${execution.workflow_id}`} className="btn text-xs">
            Open workflow
          </Link>
        </div>
      </div>

      {errors.length ? (
        <ErrorNotice messages={errors} onDismiss={() => setErrors([])} />
      ) : null}

      {execution.error ? (
        <div className="rounded-xl border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-200">
          <div className="font-semibold">
            {execution.error_category ? (
              <span className="code mr-2">{execution.error_category}</span>
            ) : null}
            Run failed
            {execution.failed_node_id ? (
              <span className="ml-1 font-mono text-xs">
                at node {execution.failed_node_id}
              </span>
            ) : null}
          </div>
          <p className="mt-1">{execution.error}</p>
        </div>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          label="Duration"
          value={formatDuration(execution.duration_ms)}
          sub={`started ${formatDateTime(execution.started_at ?? execution.created_at)}`}
        />
        <StatCard
          label="Nodes completed"
          value={`${completedNodes} / ${execution.node_executions.length}`}
        />
        <StatCard
          label="Total attempts"
          value={String(totalAttempts)}
          sub={
            totalAttempts > completedNodes
              ? `${totalAttempts - completedNodes} retry attempt(s)`
              : "no retries"
          }
          tone={totalAttempts > completedNodes ? "warn" : "default"}
        />
        <StatCard label="Tokens" value={tokens ? String(tokens) : "—"} />
      </div>

      <div className="panel overflow-hidden">
        <div className="border-b border-edge px-4 py-2.5 text-sm font-semibold">
          Execution log
        </div>
        <table className="w-full text-left text-xs">
          <thead className="bg-surfaceAlt/60 text-[10px] uppercase tracking-wide text-muted">
            <tr>
              <th className="px-4 py-2 font-medium">Node</th>
              <th className="px-4 py-2 font-medium">Status</th>
              <th className="px-4 py-2 font-medium">Start</th>
              <th className="px-4 py-2 font-medium">End</th>
              <th className="px-4 py-2 font-medium">Duration</th>
              <th className="px-4 py-2 font-medium">Tries</th>
              <th className="px-4 py-2 font-medium">Output / error</th>
            </tr>
          </thead>
          <tbody>
            {execution.node_executions.map((row) => {
              const meta = NODE_META[row.node_type as NodeType];
              const open = expanded === row.node_id;
              return (
                <Fragment key={row.node_id}>
                  <tr
                    className="cursor-pointer border-t border-edge/60 hover:bg-surfaceAlt/40"
                    onClick={() => setExpanded(open ? null : row.node_id)}
                  >
                    <td className="px-4 py-2">
                      <span className="flex items-center gap-2">
                        <span
                          className="inline-block h-2 w-2 rounded-sm"
                          style={{ backgroundColor: meta?.color ?? "#64748b" }}
                        />
                        <span className="font-medium">{row.name}</span>
                        <span className="font-mono text-[10px] text-muted">
                          {row.node_id}
                        </span>
                      </span>
                    </td>
                    <td className="px-4 py-2">
                      <StatusBadge status={row.status} />
                      {row.branch ? (
                        <span className="ml-1 font-mono text-[10px] text-muted">
                          →{row.branch}
                        </span>
                      ) : null}
                    </td>
                    <td className="px-4 py-2 font-mono text-muted">
                      {formatTime(row.started_at)}
                    </td>
                    <td className="px-4 py-2 font-mono text-muted">
                      {formatTime(row.finished_at)}
                    </td>
                    <td className="px-4 py-2 font-mono">
                      {formatDuration(row.duration_ms)}
                    </td>
                    <td className="px-4 py-2 font-mono">
                      <span className={row.attempts > 1 ? "text-state-waiting" : ""}>
                        {row.attempts}/{row.max_attempts}
                      </span>
                    </td>
                    <td className="max-w-[360px] truncate px-4 py-2">
                      {row.error ? (
                        <span className="text-red-300">
                          {row.error_category ? (
                            <span className="code mr-1">{row.error_category}</span>
                          ) : null}
                          {summarise(row.error, 80)}
                        </span>
                      ) : (
                        <span className="text-muted">
                          {summarise(row.output_summary, 80)}
                        </span>
                      )}
                    </td>
                  </tr>
                  {open ? (
                    <tr className="bg-canvas/60">
                      <td colSpan={7} className="px-4 py-3">
                        <div className="grid gap-3 md:grid-cols-2">
                          <div>
                            <div className="label">Output summary (truncated)</div>
                            <pre className="max-h-56 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
                              {prettyJson(row.output_summary)}
                            </pre>
                          </div>
                          <div>
                            <div className="label">Node log</div>
                            <pre className="max-h-56 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
                              {row.logs.length ? row.logs.join("\n") : "no log lines"}
                            </pre>
                          </div>
                        </div>
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <div className="panel p-4">
          <h2 className="mb-2 text-sm font-semibold">Trigger input</h2>
          <pre className="max-h-64 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
            {prettyJson(execution.trigger_input)}
          </pre>
        </div>
        <div className="panel p-4">
          <h2 className="mb-2 text-sm font-semibold">Final output</h2>
          <pre className="max-h-64 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
            {prettyJson(execution.output)}
          </pre>
        </div>
      </div>

      {execution.metrics ? (
        <div className="panel p-4">
          <h2 className="mb-2 text-sm font-semibold">Run metrics</h2>
          <pre className="max-h-56 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
            {prettyJson(execution.metrics)}
          </pre>
        </div>
      ) : null}
    </div>
  );
}
