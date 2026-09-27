"use client";

/**
 * The workflow editor.
 *
 * Owns the workflow document in React state, revalidates against the backend
 * as the graph changes (debounced), and drives execution. `id === "new"`
 * starts from a blank two-node graph and creates the workflow on first save.
 */

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ExecutionPanel } from "@/components/ExecutionPanel";
import { NodeInspector } from "@/components/NodeInspector";
import { NodePalette } from "@/components/NodePalette";
import { WorkflowCanvas } from "@/components/WorkflowCanvas";
import { ErrorNotice, Spinner } from "@/components/ui";
import { ApiError, api } from "@/lib/api";
import {
  createNode,
  emptyGraph,
  makeEdge,
  wouldCreateCycle,
} from "@/lib/graph";
import type {
  Execution,
  NodeExecution,
  NodeType,
  NodeTypeSpec,
  ValidationIssue,
  ValidationResult,
  WorkflowGraph,
  WorkflowNode,
} from "@/lib/types";

export default function WorkflowEditorPage() {
  const params = useParams<{ id: string }>();
  const router = useRouter();
  const isNew = params.id === "new";

  const [name, setName] = useState("Untitled workflow");
  const [description, setDescription] = useState("");
  const [graph, setGraph] = useState<WorkflowGraph>(() => emptyGraph());
  const [workflowId, setWorkflowId] = useState<string | null>(isNew ? null : params.id);
  const [version, setVersion] = useState(1);

  const [specs, setSpecs] = useState<NodeTypeSpec[]>([]);
  const [providers, setProviders] = useState<string[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [validation, setValidation] = useState<ValidationResult | null>(null);
  const [execution, setExecution] = useState<Execution | null>(null);

  const [loading, setLoading] = useState(!isNew);
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [errors, setErrors] = useState<string[]>([]);
  const [panelCollapsed, setPanelCollapsed] = useState(false);

  // -- initial load -----------------------------------------------------
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [nodeSpecs, config] = await Promise.all([
          api.nodeTypes(),
          api.systemConfig(),
        ]);
        if (cancelled) return;
        setSpecs(nodeSpecs);
        setProviders(config.llm.supported_providers);
      } catch (error) {
        if (!cancelled) setErrors(toMessages(error));
      }

      if (isNew) return;
      try {
        const workflow = await api.getWorkflow(params.id);
        if (cancelled) return;
        setName(workflow.name);
        setDescription(workflow.description);
        setGraph(workflow.graph);
        setWorkflowId(workflow.id);
        setVersion(workflow.version);
      } catch (error) {
        if (!cancelled) setErrors(toMessages(error));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [isNew, params.id]);

  // -- debounced validation --------------------------------------------
  const validateTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (validateTimer.current) clearTimeout(validateTimer.current);
    validateTimer.current = setTimeout(async () => {
      try {
        setValidation(await api.validateGraph(graph));
      } catch (error) {
        // A validation round-trip failure should not block editing; the save
        // path surfaces it loudly enough.
        console.warn("validation request failed", error);
      }
    }, 350);
    return () => {
      if (validateTimer.current) clearTimeout(validateTimer.current);
    };
  }, [graph]);

  // -- graph mutations --------------------------------------------------
  const mutate = useCallback((next: WorkflowGraph) => {
    setGraph(next);
    setDirty(true);
  }, []);

  const addNode = useCallback(
    (type: NodeType, position?: { x: number; y: number }) => {
      const node = createNode(
        type,
        position ?? { x: 320 + graph.nodes.length * 30, y: 140 + graph.nodes.length * 40 },
        graph.nodes.map((n) => n.id),
      );
      mutate({ ...graph, nodes: [...graph.nodes, node] });
      setSelectedId(node.id);
    },
    [graph, mutate],
  );

  const updateNode = useCallback(
    (updated: WorkflowNode) => {
      mutate({
        ...graph,
        nodes: graph.nodes.map((node) => (node.id === updated.id ? updated : node)),
      });
    },
    [graph, mutate],
  );

  const moveNode = useCallback(
    (id: string, position: { x: number; y: number }) => {
      // Position changes are frequent; keep them out of the dirty flag's way
      // by still marking dirty (they are persisted) but not revalidating
      // differently — validation is debounced anyway.
      setGraph((current) => ({
        ...current,
        nodes: current.nodes.map((node) =>
          node.id === id ? { ...node, position } : node,
        ),
      }));
      setDirty(true);
    },
    [],
  );

  const deleteNode = useCallback(
    (id: string) => {
      mutate({
        ...graph,
        nodes: graph.nodes.filter((node) => node.id !== id),
        edges: graph.edges.filter((edge) => edge.source !== id && edge.target !== id),
      });
      setSelectedId((current) => (current === id ? null : current));
    },
    [graph, mutate],
  );

  const connect = useCallback(
    (source: string, sourceHandle: string, target: string) => {
      const targetNode = graph.nodes.find((node) => node.id === target);
      if (targetNode?.type === "input") {
        setErrors(["An input node cannot receive connections."]);
        return;
      }
      if (wouldCreateCycle(graph.edges, source, target)) {
        setErrors([
          "That connection would create a cycle. Cyclic graphs are not supported by the engine.",
        ]);
        return;
      }
      const edge = makeEdge(source, target, sourceHandle);
      if (graph.edges.some((existing) => existing.id === edge.id)) return;
      mutate({ ...graph, edges: [...graph.edges, edge] });
    },
    [graph, mutate],
  );

  const deleteEdge = useCallback(
    (id: string) => {
      mutate({ ...graph, edges: graph.edges.filter((edge) => edge.id !== id) });
    },
    [graph, mutate],
  );

  // -- save / run -------------------------------------------------------
  /** Returns the persisted workflow id, or null when the save failed. */
  const save = useCallback(async (): Promise<string | null> => {
    setSaving(true);
    setErrors([]);
    try {
      if (workflowId) {
        const updated = await api.updateWorkflow(workflowId, {
          name,
          description,
          graph,
        });
        setVersion(updated.version);
        setDirty(false);
        return updated.id;
      }
      const created = await api.createWorkflow({ name, description, graph });
      setWorkflowId(created.id);
      setVersion(created.version);
      router.replace(`/workflows/${created.id}`);
      setDirty(false);
      return created.id;
    } catch (error) {
      setErrors(toMessages(error));
      return null;
    } finally {
      setSaving(false);
    }
  }, [workflowId, name, description, graph, router]);

  const run = useCallback(async () => {
    setErrors([]);
    // Always run what is on screen: save first when the document is new or
    // has unsaved edits, and use the id the save itself returned (state
    // updates are not visible until the next render).
    let targetId = workflowId;
    if (!targetId || dirty) {
      targetId = await save();
    }
    if (!targetId) return;

    const inputNode = graph.nodes.find((node) => node.type === "input");
    const sample =
      (inputNode?.config as { sample_input?: unknown } | undefined)?.sample_input ?? {};

    setRunning(true);
    try {
      const started = await api.execute(targetId, sample, false);
      setExecution(started);
      setPanelCollapsed(false);
      await pollExecution(started.id, setExecution);
    } catch (error) {
      setErrors(toMessages(error));
    } finally {
      setRunning(false);
    }
  }, [workflowId, dirty, save, graph.nodes]);

  const cancelRun = useCallback(async () => {
    if (!execution) return;
    try {
      await api.cancelExecution(execution.id);
    } catch (error) {
      setErrors(toMessages(error));
    }
  }, [execution]);

  // -- derived ----------------------------------------------------------
  const issuesByNode = useMemo(() => {
    const map: Record<string, ValidationIssue[]> = {};
    for (const issue of validation?.issues ?? []) {
      if (!issue.node_id) continue;
      (map[issue.node_id] ??= []).push(issue);
    }
    return map;
  }, [validation]);

  const runStates = useMemo(() => {
    const map: Record<string, NodeExecution> = {};
    for (const row of execution?.node_executions ?? []) map[row.node_id] = row;
    return map;
  }, [execution]);

  const activeEdgeIds = useMemo(() => {
    // An edge is "active" when its source completed and, for a condition,
    // the branch it carries is the one that was taken.
    const active = new Set<string>();
    for (const edge of graph.edges) {
      const source = runStates[edge.source];
      if (!source || source.status !== "COMPLETED") continue;
      if (source.branch && edge.source_handle !== source.branch) continue;
      const target = runStates[edge.target];
      if (target && (target.status === "SKIPPED" || target.status === "QUEUED")) continue;
      active.add(edge.id);
    }
    return active;
  }, [graph.edges, runStates]);

  const selectedNode = graph.nodes.find((node) => node.id === selectedId) ?? null;
  const hasErrors = (validation?.issues ?? []).some((i) => i.severity === "error");

  if (loading) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <Spinner label="Loading workflow…" />
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <header className="flex flex-wrap items-center gap-3 border-b border-edge bg-surface/60 px-4 py-2.5">
        <Link href="/workflows" className="text-sm text-muted hover:text-ink">
          ← Workflows
        </Link>
        <input
          className="input max-w-xs !py-1.5 text-sm font-medium"
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            setDirty(true);
          }}
        />
        <input
          className="input hidden max-w-md !py-1.5 text-sm lg:block"
          placeholder="Description"
          value={description}
          onChange={(event) => {
            setDescription(event.target.value);
            setDirty(true);
          }}
        />

        <div className="flex items-center gap-2 text-xs text-muted">
          <span>v{version}</span>
          {dirty ? <span className="text-state-waiting">unsaved</span> : null}
          {validation ? (
            <span
              className={hasErrors ? "text-state-failed" : "text-state-completed"}
            >
              {hasErrors
                ? `${validation.issues.filter((i) => i.severity === "error").length} error(s)`
                : "valid"}
            </span>
          ) : null}
        </div>

        <div className="ml-auto flex items-center gap-2">
          <button className="btn" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </button>
          <button
            className="btn btn-primary"
            onClick={run}
            disabled={running || hasErrors}
            title={hasErrors ? "Fix validation errors before running" : "Run with the input node's sample payload"}
          >
            {running ? "Running…" : "▶ Run"}
          </button>
          {workflowId ? (
            <Link href={`/executions?workflow_id=${workflowId}`} className="btn">
              History
            </Link>
          ) : null}
        </div>
      </header>

      {errors.length ? (
        <div className="px-4 pt-3">
          <ErrorNotice messages={errors} onDismiss={() => setErrors([])} />
        </div>
      ) : null}

      <div className="flex min-h-0 flex-1">
        <NodePalette specs={specs} onAdd={(type) => addNode(type)} />

        <div className="flex min-w-0 flex-1 flex-col">
          <div className="min-h-0 flex-1">
            <WorkflowCanvas
              nodes={graph.nodes}
              edges={graph.edges}
              selectedId={selectedId}
              issuesByNode={issuesByNode}
              runStates={runStates}
              activeEdgeIds={activeEdgeIds}
              onSelect={setSelectedId}
              onMoveNode={moveNode}
              onConnect={connect}
              onDeleteNode={deleteNode}
              onDeleteEdge={deleteEdge}
              onDropNodeType={(type, position) => addNode(type as NodeType, position)}
            />
          </div>

          <ExecutionPanel
            execution={execution}
            validation={validation}
            running={running}
            onCancel={cancelRun}
            onSelectNode={setSelectedId}
            collapsed={panelCollapsed}
            onToggle={() => setPanelCollapsed((value) => !value)}
          />
        </div>

        <NodeInspector
          node={selectedNode}
          issues={selectedId ? (issuesByNode[selectedId] ?? []) : []}
          providers={providers}
          onChange={updateNode}
          onDelete={deleteNode}
        />
      </div>
    </div>
  );
}

/** Poll until the run reaches a terminal state (or we give up waiting). */
async function pollExecution(
  executionId: string,
  onUpdate: (execution: Execution) => void,
  { intervalMs = 400, maxAttempts = 450 } = {},
) {
  for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
    const current = await api.getExecution(executionId);
    onUpdate(current);
    if (["COMPLETED", "FAILED", "CANCELLED"].includes(current.status)) return current;
  }
  return null;
}

function toMessages(error: unknown): string[] {
  if (error instanceof ApiError) return error.issues;
  return [(error as Error).message ?? "Unexpected error"];
}
