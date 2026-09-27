/** Graph helpers shared by the editor: defaults, geometry, formatting. */

import type {
  NodeStatus,
  NodeType,
  RetryPolicy,
  WorkflowEdge,
  WorkflowGraph,
  WorkflowNode,
} from "./types";

export const NODE_WIDTH = 240;
export const NODE_HEIGHT = 92;

export const NODE_META: Record<
  NodeType,
  { label: string; color: string; glyph: string; hint: string }
> = {
  input: {
    label: "Input",
    color: "#38bdf8",
    glyph: "IN",
    hint: "Trigger payload, optionally schema-checked",
  },
  llm: {
    label: "LLM",
    color: "#a78bfa",
    glyph: "AI",
    hint: "Vendor-neutral model call",
  },
  http_request: {
    label: "HTTP Request",
    color: "#f59e0b",
    glyph: "API",
    hint: "Allowlisted outbound call",
  },
  json_transform: {
    label: "JSON Transform",
    color: "#34d399",
    glyph: "{ }",
    hint: "Declarative reshape + validation",
  },
  condition: {
    label: "Condition",
    color: "#f472b6",
    glyph: "IF",
    hint: "Branches to true / false",
  },
  logic: {
    label: "Logic",
    color: "#22d3ee",
    glyph: "fx",
    hint: "Sandboxed expressions",
  },
  output: {
    label: "Output",
    color: "#94a3b8",
    glyph: "OUT",
    hint: "Final result payload",
  },
};

export const STATUS_COLOR: Record<NodeStatus, string> = {
  QUEUED: "#64748b",
  RUNNING: "#38bdf8",
  WAITING: "#f59e0b",
  COMPLETED: "#34d399",
  FAILED: "#f87171",
  CANCELLED: "#a1a1aa",
  SKIPPED: "#6b7280",
};

export function defaultRetry(): RetryPolicy {
  return {
    max_attempts: 1,
    backoff_seconds: 0.5,
    backoff_multiplier: 2.0,
    max_backoff_seconds: 30.0,
    // Security and validation failures are deterministic, so they are
    // deliberately absent: retrying them only burns time.
    retry_on: ["network", "timeout", "provider", "internal"],
  };
}

/** Config presets that are valid the moment a node lands on the canvas. */
export function defaultConfig(type: NodeType): Record<string, unknown> {
  switch (type) {
    case "input":
      return {
        fields: [{ name: "text", type: "string", required: true }],
        sample_input: { text: "Hello from FlowMesh" },
      };
    case "llm":
      return {
        prompt: "Summarise the following:\n\n{{ input.text }}",
        temperature: 0.2,
        max_tokens: 512,
        response_format: "text",
      };
    case "http_request":
      return {
        method: "GET",
        url: "https://jsonplaceholder.typicode.com/posts/1",
        parse_json: true,
        timeout_seconds: 15,
      };
    case "json_transform":
      return { mapping: { result: "{{ input.text }}" } };
    case "condition":
      return {
        mode: "rules",
        match: "all",
        rules: [{ left: "{{ input.text }}", operator: "is_not_empty" }],
      };
    case "logic":
      return { expressions: { length: "len(input['text'])" } };
    case "output":
      return { label: "result", mapping: { value: "{{ input.text }}" } };
    default:
      return {};
  }
}

export function createNode(
  type: NodeType,
  position: { x: number; y: number },
  existingIds: string[],
): WorkflowNode {
  return {
    id: nextNodeId(type, existingIds),
    type,
    name: NODE_META[type].label,
    position,
    config: defaultConfig(type),
    retry: defaultRetry(),
    timeout_seconds: null,
    continue_on_error: false,
  };
}

/** Node ids must match ^[A-Za-z][A-Za-z0-9_-]{0,63}$ on the backend. */
export function nextNodeId(type: NodeType, existingIds: string[]): string {
  const base = type.replace(/[^a-z_]/g, "_");
  let index = 1;
  let candidate = base;
  while (existingIds.includes(candidate)) {
    index += 1;
    candidate = `${base}_${index}`;
  }
  return candidate;
}

export function emptyGraph(): WorkflowGraph {
  const input = createNode("input", { x: 120, y: 200 }, []);
  const output = createNode("output", { x: 560, y: 200 }, [input.id]);
  output.config = { label: "result", mapping: { value: "{{ input.text }}" } };
  return {
    nodes: [input, output],
    edges: [makeEdge(input.id, output.id)],
    settings: {
      max_parallelism: 4,
      execution_timeout_seconds: 300,
      fail_fast: true,
      allow_cycles: false,
      tags: [],
    },
  };
}

export function makeEdge(
  source: string,
  target: string,
  sourceHandle = "default",
): WorkflowEdge {
  return {
    id: `${source}:${sourceHandle}->${target}`,
    source,
    target,
    source_handle: sourceHandle,
    target_handle: "in",
    label: sourceHandle === "default" ? "" : sourceHandle,
  };
}

/** Where an edge leaves a node, in canvas coordinates. */
export function outputAnchor(node: WorkflowNode, handle: string) {
  const handles = node.type === "condition" ? ["true", "false"] : ["default"];
  const index = Math.max(0, handles.indexOf(handle));
  const spacing = NODE_HEIGHT / (handles.length + 1);
  return {
    x: node.position.x + NODE_WIDTH,
    y: node.position.y + spacing * (index + 1),
  };
}

export function inputAnchor(node: WorkflowNode) {
  return { x: node.position.x, y: node.position.y + NODE_HEIGHT / 2 };
}

/** Cubic bezier with horizontal control points, so edges read left-to-right. */
export function edgePath(
  from: { x: number; y: number },
  to: { x: number; y: number },
): string {
  const distance = Math.max(60, Math.abs(to.x - from.x) * 0.5);
  return `M ${from.x} ${from.y} C ${from.x + distance} ${from.y}, ${
    to.x - distance
  } ${to.y}, ${to.x} ${to.y}`;
}

export function wouldCreateCycle(
  edges: WorkflowEdge[],
  source: string,
  target: string,
): boolean {
  // Walking forward from `target`: if we can reach `source`, the new edge
  // closes a loop. Catching it here keeps the canvas honest before the
  // backend validator is consulted.
  const adjacency = new Map<string, string[]>();
  for (const edge of edges) {
    adjacency.set(edge.source, [...(adjacency.get(edge.source) ?? []), edge.target]);
  }
  const seen = new Set<string>();
  const queue = [target];
  while (queue.length) {
    const current = queue.shift() as string;
    if (current === source) return true;
    if (seen.has(current)) continue;
    seen.add(current);
    queue.push(...(adjacency.get(current) ?? []));
  }
  return false;
}
