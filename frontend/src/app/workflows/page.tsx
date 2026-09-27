"use client";

/** Workflow library: list, search, open, duplicate-free create, delete. */

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { EmptyState, ErrorNotice, Spinner, StatusBadge } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { formatDuration, formatPercent, relativeTime } from "@/lib/format";
import type { ExecutionStatus, WorkflowSummary } from "@/lib/types";

interface Stats {
  executions: number;
  success_rate: number | null;
  avg_duration_ms: number | null;
  last_status: ExecutionStatus | null;
}

export default function WorkflowsPage() {
  const [items, setItems] = useState<WorkflowSummary[]>([]);
  const [stats, setStats] = useState<Record<string, Stats>>({});
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [errors, setErrors] = useState<string[]>([]);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);

  const load = useCallback(async (term: string) => {
    setLoading(true);
    try {
      const result = await api.listWorkflows({ search: term, limit: 100 });
      setItems(result.items);
      setErrors([]);

      // Per-workflow rollups, best-effort: a stats failure must not hide the
      // list itself.
      const entries = await Promise.all(
        result.items.map(async (workflow): Promise<[string, Stats | null]> => {
          try {
            return [workflow.id, await api.workflowStats(workflow.id)];
          } catch {
            return [workflow.id, null];
          }
        }),
      );
      const resolved: Record<string, Stats> = {};
      for (const [id, value] of entries) {
        if (value) resolved[id] = value;
      }
      setStats(resolved);
    } catch (error) {
      setErrors(error instanceof ApiError ? error.issues : [(error as Error).message]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => load(search), 250);
    return () => clearTimeout(timer);
  }, [search, load]);

  const remove = async (id: string) => {
    try {
      await api.deleteWorkflow(id);
      setConfirmingId(null);
      load(search);
    } catch (error) {
      setErrors(error instanceof ApiError ? error.issues : [(error as Error).message]);
    }
  };

  return (
    <div className="mx-auto w-full max-w-6xl flex-1 p-6">
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <div>
          <h1 className="text-xl font-semibold">Workflows</h1>
          <p className="text-sm text-muted">
            Saved graphs of LLM, API, transform and branching nodes.
          </p>
        </div>
        <input
          className="input ml-auto max-w-xs"
          placeholder="Search by name…"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        <Link href="/workflows/new" className="btn btn-primary">
          + New workflow
        </Link>
      </div>

      {errors.length ? (
        <div className="mb-4">
          <ErrorNotice messages={errors} onDismiss={() => setErrors([])} />
        </div>
      ) : null}

      {loading ? (
        <Spinner label="Loading workflows…" />
      ) : items.length === 0 ? (
        <EmptyState
          title={search ? "No workflows match that search" : "No workflows yet"}
          body={
            search
              ? "Try a different term, or clear the search box."
              : "Create one from scratch, or load the four shipped examples with: python -m scripts.seed_examples"
          }
          action={
            <Link href="/workflows/new" className="btn btn-primary">
              Create a workflow
            </Link>
          }
        />
      ) : (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {items.map((workflow) => {
            const stat = stats[workflow.id];
            return (
              <div
                key={workflow.id}
                className="panel flex flex-col gap-3 p-4 transition hover:border-accent/50"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <Link
                      href={`/workflows/${workflow.id}`}
                      className="block truncate text-sm font-semibold hover:text-accent"
                    >
                      {workflow.name}
                    </Link>
                    <p className="mt-0.5 line-clamp-2 text-xs text-muted">
                      {workflow.description || "No description"}
                    </p>
                  </div>
                  {stat?.last_status ? <StatusBadge status={stat.last_status} /> : null}
                </div>

                <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-muted">
                  <span>
                    {workflow.node_count} nodes · {workflow.edge_count} edges
                  </span>
                  <span>v{workflow.version}</span>
                  <span>updated {relativeTime(workflow.updated_at)}</span>
                </div>

                <div className="grid grid-cols-3 gap-2 rounded-lg bg-canvas/50 p-2 text-center">
                  <Metric label="Runs" value={stat ? String(stat.executions) : "—"} />
                  <Metric
                    label="Success"
                    value={stat ? formatPercent(stat.success_rate) : "—"}
                  />
                  <Metric
                    label="Avg time"
                    value={stat ? formatDuration(stat.avg_duration_ms) : "—"}
                  />
                </div>

                <div className="flex items-center gap-2">
                  <Link href={`/workflows/${workflow.id}`} className="btn flex-1 justify-center text-xs">
                    Open editor
                  </Link>
                  <Link
                    href={`/executions?workflow_id=${workflow.id}`}
                    className="btn text-xs"
                  >
                    Runs
                  </Link>
                  {confirmingId === workflow.id ? (
                    <>
                      <button
                        className="btn btn-danger text-xs"
                        onClick={() => remove(workflow.id)}
                      >
                        Confirm
                      </button>
                      <button
                        className="btn text-xs"
                        onClick={() => setConfirmingId(null)}
                      >
                        Cancel
                      </button>
                    </>
                  ) : (
                    <button
                      className="btn btn-danger text-xs"
                      onClick={() => setConfirmingId(workflow.id)}
                      title="Delete this workflow and its run history"
                    >
                      Delete
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-[10px] uppercase tracking-wide text-muted">{label}</div>
      <div className="text-xs font-semibold">{value}</div>
    </div>
  );
}
