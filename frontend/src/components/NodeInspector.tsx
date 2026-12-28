"use client";

/**
 * Right rail: edit the selected node.
 *
 * Common fields get real form controls; the whole config is also editable as
 * JSON, because a declarative engine will always allow shapes a form cannot
 * express. The JSON editor only commits on valid parse, so the document in
 * memory is never left malformed.
 */

import { useState } from "react";

import { NODE_META } from "@/lib/graph";
import { prettyJson } from "@/lib/format";
import type { NodeType, ValidationIssue, WorkflowNode } from "@/lib/types";

/** A node config must be a JSON object, not a bare array, string or number. */
function isRecord(value: unknown): value is Record<string, unknown> {
  return (
    typeof value === "object" && value !== null && !Array.isArray(value)
  );
}

const ERROR_CATEGORIES = [
  "network",
  "timeout",
  "provider",
  "internal",
  "transform",
  "configuration",
] as const;

export function NodeInspector({
  node,
  issues,
  providers,
  onChange,
  onDelete,
}: {
  node: WorkflowNode | null;
  issues: ValidationIssue[];
  providers: string[];
  onChange: (node: WorkflowNode) => void;
  onDelete: (id: string) => void;
}) {
  if (!node) {
    return (
      <aside className="flex w-80 shrink-0 flex-col border-l border-edge bg-surface/60 p-4">
        <h2 className="text-xs font-semibold uppercase tracking-wide text-muted">
          Inspector
        </h2>
        <p className="mt-2 text-sm text-muted">
          Select a node to edit its configuration, retry policy and timeout.
        </p>
      </aside>
    );
  }

  const meta = NODE_META[node.type];
  const errors = issues.filter((issue) => issue.severity === "error");
  const warnings = issues.filter((issue) => issue.severity === "warning");

  const setConfig = (patch: Record<string, unknown>) =>
    onChange({ ...node, config: { ...node.config, ...patch } });

  return (
    <aside className="flex w-80 shrink-0 flex-col gap-4 overflow-y-auto border-l border-edge bg-surface/60 p-4">
      <div className="flex items-start gap-2">
        <span
          className="flex h-7 w-8 items-center justify-center rounded text-[11px] font-bold"
          style={{ backgroundColor: `${meta.color}22`, color: meta.color }}
        >
          {meta.glyph}
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-sm font-semibold">{meta.label}</div>
          <div className="font-mono text-[10px] text-muted">{node.id}</div>
        </div>
        <button
          className="btn btn-danger !px-2 !py-1 text-xs"
          onClick={() => onDelete(node.id)}
        >
          Delete
        </button>
      </div>

      {errors.length || warnings.length ? (
        <div className="space-y-1.5">
          {errors.map((issue, index) => (
            <div
              key={`e${index}`}
              className="rounded-lg border border-red-500/40 bg-red-500/10 px-2 py-1.5 text-[11px] text-red-200"
            >
              <span className="font-mono text-[10px] opacity-70">{issue.code}</span>
              <div>{issue.message}</div>
            </div>
          ))}
          {warnings.map((issue, index) => (
            <div
              key={`w${index}`}
              className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-2 py-1.5 text-[11px] text-amber-200"
            >
              <span className="font-mono text-[10px] opacity-70">{issue.code}</span>
              <div>{issue.message}</div>
            </div>
          ))}
        </div>
      ) : null}

      <Field label="Name">
        <input
          className="input"
          value={node.name}
          onChange={(event) => onChange({ ...node, name: event.target.value })}
        />
      </Field>

      <TypeSpecificFields
        node={node}
        providers={providers}
        setConfig={setConfig}
        onChange={onChange}
      />

      <details className="rounded-lg border border-edge bg-canvas/40 p-2">
        <summary className="cursor-pointer text-xs font-semibold text-muted">
          Raw config (JSON)
        </summary>
        <JsonEditor
          value={node.config}
          onCommit={(value) =>
            // Keep the previous config if the text parses to something that
            // is not an object; the editor still shows what was typed.
            onChange({ ...node, config: isRecord(value) ? value : node.config })
          }
        />
      </details>

      <div className="rounded-lg border border-edge bg-canvas/40 p-3">
        <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">
          Reliability
        </div>

        <Field label="Timeout (seconds)" hint="Blank uses the deployment default">
          <input
            className="input"
            type="number"
            min={0.1}
            step={0.5}
            value={node.timeout_seconds ?? ""}
            placeholder="default"
            onChange={(event) =>
              onChange({
                ...node,
                timeout_seconds: event.target.value
                  ? Number(event.target.value)
                  : null,
              })
            }
          />
        </Field>

        <Field label="Max attempts" hint="1 means no retry">
          <input
            className="input"
            type="number"
            min={1}
            max={5}
            value={node.retry.max_attempts}
            onChange={(event) =>
              onChange({
                ...node,
                retry: {
                  ...node.retry,
                  max_attempts: Math.max(1, Number(event.target.value) || 1),
                },
              })
            }
          />
        </Field>

        {node.retry.max_attempts > 1 ? (
          <>
            <Field label="Backoff (seconds)">
              <input
                className="input"
                type="number"
                min={0}
                step={0.1}
                value={node.retry.backoff_seconds}
                onChange={(event) =>
                  onChange({
                    ...node,
                    retry: {
                      ...node.retry,
                      backoff_seconds: Number(event.target.value) || 0,
                    },
                  })
                }
              />
            </Field>
            <Field
              label="Retry on"
              hint="Security and validation failures are never retried"
            >
              <div className="flex flex-wrap gap-1">
                {ERROR_CATEGORIES.map((category) => {
                  const active = node.retry.retry_on.includes(category);
                  return (
                    <button
                      key={category}
                      className={`chip ${
                        active
                          ? "border-accent/60 bg-accent/15 text-ink"
                          : "border-edge text-muted"
                      }`}
                      onClick={() =>
                        onChange({
                          ...node,
                          retry: {
                            ...node.retry,
                            retry_on: active
                              ? node.retry.retry_on.filter((c) => c !== category)
                              : [...node.retry.retry_on, category],
                          },
                        })
                      }
                    >
                      {category}
                    </button>
                  );
                })}
              </div>
            </Field>
          </>
        ) : null}

        <label className="mt-2 flex items-start gap-2 text-xs text-muted">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={node.continue_on_error}
            onChange={(event) =>
              onChange({ ...node, continue_on_error: event.target.checked })
            }
          />
          <span>
            Continue on error — downstream nodes still run with a null output
            instead of the whole run failing.
          </span>
        </label>
      </div>
    </aside>
  );
}

function TypeSpecificFields({
  node,
  providers,
  setConfig,
  onChange,
}: {
  node: WorkflowNode;
  providers: string[];
  setConfig: (patch: Record<string, unknown>) => void;
  onChange: (node: WorkflowNode) => void;
}) {
  // Node config is arbitrary user-authored JSON validated server-side;
  // `unknown` here would force a cast at every single field read.
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const config = node.config as Record<string, any>;

  switch (node.type as NodeType) {
    case "llm":
      return (
        <>
          <Field label="Provider" hint="Blank uses the deployment default">
            <select
              className="input"
              value={(config.provider as string) ?? ""}
              onChange={(event) => setConfig({ provider: event.target.value || undefined })}
            >
              <option value="">(default)</option>
              {providers.map((provider) => (
                <option key={provider} value={provider}>
                  {provider}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Model">
            <input
              className="input"
              value={(config.model as string) ?? ""}
              placeholder="(provider default)"
              onChange={(event) => setConfig({ model: event.target.value })}
            />
          </Field>
          <Field label="System prompt">
            <textarea
              className="input min-h-[60px] font-mono text-xs"
              value={(config.system_prompt as string) ?? ""}
              onChange={(event) => setConfig({ system_prompt: event.target.value })}
            />
          </Field>
          <Field
            label="Prompt"
            hint="Use {{ input.field }} or {{ nodes.id.output.field }}"
          >
            <textarea
              className="input min-h-[120px] font-mono text-xs"
              value={(config.prompt as string) ?? ""}
              onChange={(event) => setConfig({ prompt: event.target.value })}
            />
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Temperature">
              <input
                className="input"
                type="number"
                min={0}
                max={2}
                step={0.1}
                value={config.temperature ?? 0.2}
                onChange={(event) => setConfig({ temperature: Number(event.target.value) })}
              />
            </Field>
            <Field label="Max tokens">
              <input
                className="input"
                type="number"
                min={1}
                max={8192}
                value={config.max_tokens ?? 512}
                onChange={(event) => setConfig({ max_tokens: Number(event.target.value) })}
              />
            </Field>
          </div>
          <Field label="Response format">
            <select
              className="input"
              value={(config.response_format as string) ?? "text"}
              onChange={(event) => setConfig({ response_format: event.target.value })}
            >
              <option value="text">text</option>
              <option value="json">json</option>
            </select>
          </Field>
          {config.response_format === "json" ? (
            <Field label="Required JSON keys" hint="Comma separated">
              <input
                className="input font-mono text-xs"
                value={(config.json_keys as string[] | undefined)?.join(", ") ?? ""}
                onChange={(event) =>
                  setConfig({
                    json_keys: event.target.value
                      .split(",")
                      .map((key) => key.trim())
                      .filter(Boolean),
                  })
                }
              />
            </Field>
          ) : null}
        </>
      );

    case "http_request":
      return (
        <>
          <Field label="Method">
            <select
              className="input"
              value={(config.method as string) ?? "GET"}
              onChange={(event) => setConfig({ method: event.target.value })}
            >
              {["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"].map((method) => (
                <option key={method} value={method}>
                  {method}
                </option>
              ))}
            </select>
          </Field>
          <Field label="URL" hint="Host must be on the server's HTTP allowlist">
            <input
              className="input font-mono text-xs"
              value={(config.url as string) ?? ""}
              onChange={(event) => setConfig({ url: event.target.value })}
            />
          </Field>
          <Field label="Headers" hint="Use {{ secrets.NAME }} for credentials">
            <JsonEditor
              value={config.headers ?? {}}
              onCommit={(value) => setConfig({ headers: value })}
              rows={4}
            />
          </Field>
          <Field label="Query parameters">
            <JsonEditor
              value={config.query ?? {}}
              onCommit={(value) => setConfig({ query: value })}
              rows={3}
            />
          </Field>
          {config.method !== "GET" && config.method !== "HEAD" ? (
            <Field label="JSON body">
              <JsonEditor
                value={config.json_body ?? {}}
                onCommit={(value) => setConfig({ json_body: value })}
                rows={5}
              />
            </Field>
          ) : null}
        </>
      );

    case "condition":
      return (
        <>
          <Field label="Mode">
            <select
              className="input"
              value={(config.mode as string) ?? "rules"}
              onChange={(event) => setConfig({ mode: event.target.value })}
            >
              <option value="rules">rules</option>
              <option value="expression">expression</option>
            </select>
          </Field>
          {(config.mode ?? "rules") === "expression" ? (
            <Field
              label="Expression"
              hint="Sandboxed: no imports, attributes or eval"
            >
              <textarea
                className="input min-h-[80px] font-mono text-xs"
                value={(config.expression as string) ?? ""}
                onChange={(event) => setConfig({ expression: event.target.value })}
              />
            </Field>
          ) : (
            <>
              <Field label="Match">
                <select
                  className="input"
                  value={(config.match as string) ?? "all"}
                  onChange={(event) => setConfig({ match: event.target.value })}
                >
                  <option value="all">all rules</option>
                  <option value="any">any rule</option>
                </select>
              </Field>
              <Field label="Rules">
                <JsonEditor
                  value={config.rules ?? []}
                  onCommit={(value) => setConfig({ rules: value })}
                  rows={6}
                />
              </Field>
            </>
          )}
        </>
      );

    case "logic":
      return (
        <Field
          label="Expressions"
          hint="{ name: expression } — later expressions can use earlier names"
        >
          <JsonEditor
            value={config.expressions ?? {}}
            onCommit={(value) => setConfig({ expressions: value })}
            rows={8}
          />
        </Field>
      );

    case "json_transform":
      return (
        <>
          <Field label="Mapping">
            <JsonEditor
              value={config.mapping ?? {}}
              onCommit={(value) => setConfig({ mapping: value })}
              rows={7}
            />
          </Field>
          <Field label="Schema" hint="Optional validation of the result">
            <JsonEditor
              value={config.schema ?? {}}
              onCommit={(value) => setConfig({ schema: value })}
              rows={5}
            />
          </Field>
          <Field label="On invalid">
            <select
              className="input"
              value={(config.on_invalid as string) ?? "fail"}
              onChange={(event) => setConfig({ on_invalid: event.target.value })}
            >
              <option value="fail">fail the node</option>
              <option value="annotate">annotate with _valid/_errors</option>
            </select>
          </Field>
        </>
      );

    case "input":
      return (
        <>
          <Field label="Fields" hint="Schema applied to the trigger payload">
            <JsonEditor
              value={config.fields ?? []}
              onCommit={(value) => setConfig({ fields: value })}
              rows={7}
            />
          </Field>
          <Field label="Sample input" hint="Used by 'Run'">
            <JsonEditor
              value={config.sample_input ?? {}}
              onCommit={(value) => setConfig({ sample_input: value })}
              rows={6}
            />
          </Field>
        </>
      );

    case "output":
      return (
        <>
          <Field label="Label" hint="Names this outcome in the result">
            <input
              className="input"
              value={(config.label as string) ?? ""}
              onChange={(event) => setConfig({ label: event.target.value })}
            />
          </Field>
          <Field label="Mapping">
            <JsonEditor
              value={config.mapping ?? {}}
              onCommit={(value) => setConfig({ mapping: value })}
              rows={7}
            />
          </Field>
        </>
      );

    default:
      return (
        <JsonEditor
          value={node.config}
          onCommit={(value) =>
            onChange({ ...node, config: isRecord(value) ? value : node.config })
          }
        />
      );
  }
}

function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="mb-3">
      <label className="label">{label}</label>
      {children}
      {hint ? <p className="mt-1 text-[10px] text-muted/80">{hint}</p> : null}
    </div>
  );
}

/** Commits only when the text parses, so the graph never holds bad JSON. */
function JsonEditor({
  value,
  onCommit,
  rows = 6,
}: {
  value: unknown;
  onCommit: (value: unknown) => void;
  rows?: number;
}) {
  const serialised = prettyJson(value);
  const [text, setText] = useState(serialised);
  const [error, setError] = useState<string | null>(null);
  const [focused, setFocused] = useState(false);
  const [lastSynced, setLastSynced] = useState(serialised);

  // Re-sync when the node changes underneath us, but never while the user is
  // mid-edit. Adjusting state during render is React's documented pattern
  // for this; doing it in an effect causes a cascading second render.
  if (!focused && serialised !== lastSynced) {
    setLastSynced(serialised);
    setText(serialised);
  }

  return (
    <div>
      <textarea
        className={`input font-mono text-xs ${error ? "border-red-500" : ""}`}
        style={{ minHeight: rows * 18 }}
        value={text}
        spellCheck={false}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        onChange={(event) => {
          const next = event.target.value;
          setText(next);
          try {
            onCommit(JSON.parse(next));
            setError(null);
          } catch (parseError) {
            setError((parseError as Error).message);
          }
        }}
      />
      {error ? <p className="mt-1 text-[10px] text-red-300">{error}</p> : null}
    </div>
  );
}
