"use client";

/** Execution history, filterable by workflow and status. */

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { EmptyState, ErrorNotice, Spinner, StatusBadge } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import { formatDateTime, formatDuration } from "@/lib/format";
import type { ExecutionStatus, ExecutionSummary, WorkflowSummary } from "@/lib/types";

const STATUSES: ExecutionStatus[] = [
  "QUEUED",
  "RUNNING",
  "COMPLETED",
  "FAILED",
  "CANCELLED",
];

export default function ExecutionsPage() {
  return (
    <Suspense fallback={<div className="p-6"><Spinner /></div>}>
      <ExecutionsContent />
    </Suspense>
  );
}

function ExecutionsContent() {
  const searchParams = useSearchParams();
  const initialWorkflow = searchParams.get("workflow_id") ?? "";

  const [workflowId, setWorkflowId] = useState(initialWorkflow);
  const [status, setStatus] = useState<ExecutionStatus | "">("");
  // null means "not loaded yet", so the spinner is derived rather than
  // driven by a setState call inside an effect.
  const [rows, setRows] = useState<ExecutionSummary[] | null>(null);
  const [workflows, setWorkflows] = useState<WorkflowSummary[]>([]);
  const [errors, setErrors] = useState<string[]>([]);

  useEffect(() => {
    api
      .listWorkflows({ limit: 200 })
      .then((result) => setWorkflows(result.items))
      .catch(() => setWorkflows([]));
  }, []);

  useEffect(() => {
    // Defined inside the effect so the fetch is scoped to this subscription:
    // the cancelled flag stops a slow response from a previous filter
    // landing after the filter changed.
    let cancelled = false;

    const load = async () => {
      try {
        const result = await api.listExecutions({
          workflow_id: workflowId || undefined,
          status: status || undefined,
          limit: 100,
        });
        if (cancelled) return;
        setRows(result);
        setErrors([]);
      } catch (error) {
        if (cancelled) return;
        setErrors(
          error instanceof ApiError ? error.issues : [(error as Error).message],
        );
        setRows((current) => current ?? []);
      }
    };

    load();
    // Poll so an in-flight run's status updates without a manual refresh.
    const timer = setInterval(load, 5_000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [workflowId, status]);

  const loading = rows === null;

  return (
    <div className="mx-auto w-full max-w-6xl flex-1 p-6">
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <div>
          <h1 className="text-xl font-semibold">Executions</h1>
          <p className="text-sm text-muted">
            Every run, with its outcome and failure attribution.
          </p>
        </div>
        <div className="ml-auto flex items-center gap-2">
          <select
            className="input !w-auto !py-1.5 text-xs"
            value={workflowId}
            onChange={(event) => setWorkflowId(event.target.value)}
          >
            <option value="">All workflows</option>
            {workflows.map((workflow) => (
              <option key={workflow.id} value={workflow.id}>
                {workflow.name}
              </option>
            ))}
          </select>
          <select
            className="input !w-auto !py-1.5 text-xs"
            value={status}
            onChange={(event) => setStatus(event.target.value as ExecutionStatus | "")}
          >
            <option value="">Any status</option>
            {STATUSES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </div>
      </div>

      {errors.length ? (
        <div className="mb-4">
          <ErrorNotice messages={errors} onDismiss={() => setErrors([])} />
        </div>
      ) : null}

      {loading ? (
        <Spinner label="Loading executions…" />
      ) : (rows ?? []).length === 0 ? (
        <EmptyState
          title="No executions match"
          body="Run a workflow from the editor, or relax the filters above."
          action={
            <Link href="/workflows" className="btn btn-primary">
              Go to workflows
            </Link>
          }
        />
      ) : (
        <div className="panel overflow-hidden">
          <table className="w-full text-left text-xs">
            <thead className="bg-surfaceAlt/60 text-[10px] uppercase tracking-wide text-muted">
              <tr>
                <th className="px-4 py-2 font-medium">Workflow</th>
                <th className="px-4 py-2 font-medium">Status</th>
                <th className="px-4 py-2 font-medium">Failure</th>
                <th className="px-4 py-2 font-medium">Duration</th>
                <th className="px-4 py-2 font-medium">Started</th>
                <th className="px-4 py-2 font-medium" />
              </tr>
            </thead>
            <tbody>
              {(rows ?? []).map((execution) => (
                <tr
                  key={execution.id}
                  className="border-t border-edge/60 transition hover:bg-surfaceAlt/40"
                >
                  <td className="px-4 py-2">
                    <div className="font-medium">
                      {execution.workflow_name || execution.workflow_id}
                    </div>
                    <div className="font-mono text-[10px] text-muted">
                      {execution.id.slice(0, 8)}
                    </div>
                  </td>
                  <td className="px-4 py-2">
                    <StatusBadge status={execution.status} />
                  </td>
                  <td className="px-4 py-2 text-muted">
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
                  <td className="px-4 py-2 font-mono">
                    {formatDuration(execution.duration_ms)}
                  </td>
                  <td className="px-4 py-2 text-muted">
                    {formatDateTime(execution.created_at)}
                  </td>
                  <td className="px-4 py-2 text-right">
                    <Link
                      href={`/executions/${execution.id}`}
                      className="text-accent hover:underline"
                    >
                      Open log →
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
