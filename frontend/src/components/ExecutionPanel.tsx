"use client";

/**
 * Bottom drawer: validation findings and the execution log.
 *
 * The log shows exactly what the backend persisted — node, status, start,
 * end, duration, attempts, a truncated output summary and the error. Secret
 * values are redacted server-side before they are ever written, so nothing
 * sensitive can appear here.
 */

import { Fragment, useState } from "react";

import { formatDuration, formatTime, prettyJson, summarise } from "@/lib/format";
import { NODE_META } from "@/lib/graph";
import { StatusBadge } from "@/components/ui";
import type {
  Execution,
  NodeType,
  ValidationResult,
} from "@/lib/types";

type Tab = "log" | "validation" | "result";

export function ExecutionPanel({
  execution,
  validation,
  running,
  onCancel,
  onSelectNode,
  collapsed,
  onToggle,
}: {
  execution: Execution | null;
  validation: ValidationResult | null;
  running: boolean;
  onCancel: () => void;
  onSelectNode: (nodeId: string) => void;
  collapsed: boolean;
  onToggle: () => void;
}) {
  const [tab, setTab] = useState<Tab>("log");
  const [expanded, setExpanded] = useState<string | null>(null);

  const errorCount = validation?.issues.filter((i) => i.severity === "error").length ?? 0;
  const warningCount =
    validation?.issues.filter((i) => i.severity === "warning").length ?? 0;

  return (
    <section
      className={`flex shrink-0 flex-col border-t border-edge bg-surface/80 transition-all ${
        collapsed ? "h-11" : "h-72"
      }`}
    >
      <header className="flex h-11 shrink-0 items-center gap-2 px-3">
        <TabButton active={tab === "log"} onClick={() => setTab("log")}>
          Execution log
          {execution ? (
            <span className="ml-1.5 text-[10px] text-muted">
              ({execution.node_executions.length})
            </span>
          ) : null}
        </TabButton>
        <TabButton active={tab === "validation"} onClick={() => setTab("validation")}>
          Validation
          {errorCount ? (
            <span className="ml-1.5 rounded-full bg-red-500/20 px-1.5 text-[10px] text-red-300">
              {errorCount}
            </span>
          ) : warningCount ? (
            <span className="ml-1.5 rounded-full bg-amber-500/20 px-1.5 text-[10px] text-amber-300">
              {warningCount}
            </span>
          ) : null}
        </TabButton>
        <TabButton active={tab === "result"} onClick={() => setTab("result")}>
          Result
        </TabButton>

        <div className="ml-auto flex items-center gap-2">
          {execution ? (
            <>
              <StatusBadge status={execution.status} />
              <span className="font-mono text-[11px] text-muted">
                {formatDuration(execution.duration_ms)}
              </span>
            </>
          ) : null}
          {running ? (
            <button className="btn btn-danger !py-1 text-xs" onClick={onCancel}>
              Cancel run
            </button>
          ) : null}
          <button className="btn !px-2 !py-1 text-xs" onClick={onToggle}>
            {collapsed ? "▲" : "▼"}
          </button>
        </div>
      </header>

      {collapsed ? null : (
        <div className="min-h-0 flex-1 overflow-auto px-3 pb-3">
          {tab === "log" ? (
            execution ? (
              <table className="w-full border-collapse text-left text-xs">
                <thead className="sticky top-0 bg-surface text-[10px] uppercase tracking-wide text-muted">
                  <tr>
                    <th className="py-1.5 pr-3 font-medium">Node</th>
                    <th className="py-1.5 pr-3 font-medium">Status</th>
                    <th className="py-1.5 pr-3 font-medium">Start</th>
                    <th className="py-1.5 pr-3 font-medium">End</th>
                    <th className="py-1.5 pr-3 font-medium">Duration</th>
                    <th className="py-1.5 pr-3 font-medium">Tries</th>
                    <th className="py-1.5 pr-3 font-medium">Output / error</th>
                  </tr>
                </thead>
                <tbody>
                  {execution.node_executions.map((row) => {
                    const meta = NODE_META[row.node_type as NodeType];
                    const open = expanded === row.node_id;
                    return (
                      <Fragment key={row.node_id}>
                        <tr
                          key={row.node_id}
                          className="cursor-pointer border-t border-edge/60 hover:bg-surfaceAlt/50"
                          onClick={() => {
                            setExpanded(open ? null : row.node_id);
                            onSelectNode(row.node_id);
                          }}
                        >
                          <td className="py-1.5 pr-3">
                            <span className="flex items-center gap-1.5">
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
                          <td className="py-1.5 pr-3">
                            <StatusBadge status={row.status} />
                            {row.branch ? (
                              <span className="ml-1 font-mono text-[10px] text-muted">
                                →{row.branch}
                              </span>
                            ) : null}
                          </td>
                          <td className="py-1.5 pr-3 font-mono text-muted">
                            {formatTime(row.started_at)}
                          </td>
                          <td className="py-1.5 pr-3 font-mono text-muted">
                            {formatTime(row.finished_at)}
                          </td>
                          <td className="py-1.5 pr-3 font-mono">
                            {formatDuration(row.duration_ms)}
                          </td>
                          <td className="py-1.5 pr-3 font-mono">
                            <span
                              className={row.attempts > 1 ? "text-state-waiting" : ""}
                            >
                              {row.attempts}/{row.max_attempts}
                            </span>
                          </td>
                          <td className="max-w-[320px] truncate py-1.5 pr-3">
                            {row.error ? (
                              <span className="text-red-300">
                                {row.error_category ? (
                                  <span className="code mr-1">{row.error_category}</span>
                                ) : null}
                                {summarise(row.error, 70)}
                              </span>
                            ) : (
                              <span className="text-muted">
                                {summarise(row.output_summary, 70)}
                              </span>
                            )}
                          </td>
                        </tr>
                        {open ? (
                          <tr className="bg-canvas/60">
                            <td colSpan={7} className="p-3">
                              <div className="grid gap-3 md:grid-cols-2">
                                <div>
                                  <div className="label">Output summary (truncated)</div>
                                  <pre className="max-h-40 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
                                    {prettyJson(row.output_summary)}
                                  </pre>
                                  {row.token_usage ? (
                                    <div className="mt-1 text-[10px] text-muted">
                                      tokens: {row.token_usage.total_tokens} (prompt{" "}
                                      {row.token_usage.prompt_tokens} / completion{" "}
                                      {row.token_usage.completion_tokens})
                                      {row.token_usage.reported === false
                                        ? " · locally estimated"
                                        : " · reported by provider"}
                                    </div>
                                  ) : null}
                                </div>
                                <div>
                                  <div className="label">Node log</div>
                                  <pre className="max-h-40 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
                                    {row.logs.length
                                      ? row.logs.join("\n")
                                      : "no log lines"}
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
            ) : (
              <p className="py-6 text-center text-xs text-muted">
                No run yet. Press <span className="code">Run</span> to execute this
                workflow with the input node&rsquo;s sample payload.
              </p>
            )
          ) : null}

          {tab === "validation" ? (
            validation ? (
              validation.issues.length === 0 ? (
                <p className="py-6 text-center text-xs text-state-completed">
                  Graph is valid — {validation.node_count} nodes,{" "}
                  {validation.edge_count} edges, {validation.execution_layers.length}{" "}
                  execution layer(s).
                </p>
              ) : (
                <ul className="space-y-1.5 py-2">
                  {validation.issues.map((issue, index) => (
                    <li
                      key={index}
                      className={`flex items-start gap-2 rounded-lg border px-2 py-1.5 text-xs ${
                        issue.severity === "error"
                          ? "border-red-500/40 bg-red-500/10 text-red-200"
                          : "border-amber-500/40 bg-amber-500/10 text-amber-200"
                      } ${issue.node_id ? "cursor-pointer" : ""}`}
                      onClick={() => issue.node_id && onSelectNode(issue.node_id)}
                    >
                      <span className="code shrink-0">{issue.code}</span>
                      <span>{issue.message}</span>
                    </li>
                  ))}
                </ul>
              )
            ) : (
              <p className="py-6 text-center text-xs text-muted">
                Validation runs automatically as you edit.
              </p>
            )
          ) : null}

          {tab === "result" ? (
            execution ? (
              <div className="py-2">
                {execution.error ? (
                  <div className="mb-2 rounded-lg border border-red-500/40 bg-red-500/10 p-2 text-xs text-red-200">
                    <span className="code mr-1">{execution.error_category}</span>
                    {execution.error}
                  </div>
                ) : null}
                <div className="label">Final output</div>
                <pre className="max-h-44 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
                  {prettyJson(execution.output)}
                </pre>
                {execution.metrics ? (
                  <>
                    <div className="label mt-2">Run metrics</div>
                    <pre className="max-h-32 overflow-auto rounded-lg bg-canvas p-2 font-mono text-[11px] text-muted">
                      {prettyJson(execution.metrics)}
                    </pre>
                  </>
                ) : null}
              </div>
            ) : (
              <p className="py-6 text-center text-xs text-muted">No run yet.</p>
            )
          ) : null}
        </div>
      )}
    </section>
  );
}

function TabButton({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      onClick={onClick}
      className={`rounded-lg px-2.5 py-1 text-xs transition ${
        active ? "bg-accent/15 text-ink" : "text-muted hover:bg-surfaceAlt hover:text-ink"
      }`}
    >
      {children}
    </button>
  );
}
