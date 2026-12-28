/**
 * Typed client for the FlowMesh API.
 *
 * Every call goes through `request`, which turns a non-2xx response into an
 * `ApiError` carrying the backend's structured detail (validation issues,
 * security refusals) so the UI can show the real reason instead of
 * "something went wrong".
 */

import type {
  DashboardMetrics,
  Execution,
  ExecutionStatus,
  ExecutionSummary,
  NodeExecution,
  NodeTypeSpec,
  SystemConfig,
  ValidationResult,
  Workflow,
  WorkflowGraph,
  WorkflowSummary,
} from "./types";

export const API_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000/api/v1";

/**
 * API key, when the backend requires one.
 *
 * NEXT_PUBLIC_* values are baked into the browser bundle, so this is only
 * appropriate for a single-user or trusted-network deployment. A real
 * multi-user setup should terminate auth at a proxy and let the browser
 * carry a session cookie instead of a shared key.
 */
const API_KEY = process.env.NEXT_PUBLIC_API_KEY ?? "";

function authHeaders(): Record<string, string> {
  return API_KEY ? { "X-API-Key": API_KEY } : {};
}

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(message: string, status: number, detail: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }

  /** Flatten the backend's detail shapes into readable lines. */
  get issues(): string[] {
    const detail = this.detail as
      | { issues?: { message: string }[]; message?: string }
      | undefined;
    if (detail?.issues?.length) return detail.issues.map((i) => i.message);
    if (detail?.message) return [detail.message];
    if (typeof this.detail === "string") return [this.detail];
    return [this.message];
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...authHeaders(),
        ...(init?.headers ?? {}),
      },
      cache: "no-store",
    });
  } catch (cause) {
    throw new ApiError(
      `Cannot reach the FlowMesh API at ${API_URL}. Is the backend running?`,
      0,
      String(cause),
    );
  }

  if (response.status === 204) return undefined as T;

  const text = await response.text();
  const body = text ? safeJson(text) : null;

  if (!response.ok) {
    if (response.status === 401) {
      throw new ApiError(
        "The API rejected this request: a valid API key is required. Set " +
          "NEXT_PUBLIC_API_KEY in frontend/.env.local and restart the dev server.",
        401,
        body,
      );
    }
    const detail =
      body && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : body;
    throw new ApiError(
      `${init?.method ?? "GET"} ${path} failed (${response.status})`,
      response.status,
      detail,
    );
  }
  return body as T;
}

function safeJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export const api = {
  // -- system ----------------------------------------------------------
  health: () => request<{ status: string; version: string }>("/health"),
  nodeTypes: () => request<NodeTypeSpec[]>("/system/node-types"),
  systemConfig: () => request<SystemConfig>("/system/config"),
  providers: () =>
    request<{ default: string; providers: Record<string, unknown>[] }>(
      "/system/providers",
    ),

  // -- workflows -------------------------------------------------------
  listWorkflows: (params: { limit?: number; search?: string } = {}) => {
    const query = new URLSearchParams();
    if (params.limit) query.set("limit", String(params.limit));
    if (params.search) query.set("search", params.search);
    const suffix = query.toString() ? `?${query}` : "";
    return request<{ items: WorkflowSummary[]; total: number }>(
      `/workflows${suffix}`,
    );
  },
  getWorkflow: (id: string) => request<Workflow>(`/workflows/${id}`),
  createWorkflow: (payload: {
    name: string;
    description?: string;
    graph: WorkflowGraph;
  }) =>
    request<Workflow>("/workflows", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateWorkflow: (
    id: string,
    payload: { name?: string; description?: string; graph?: WorkflowGraph },
  ) =>
    request<Workflow>(`/workflows/${id}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  deleteWorkflow: (id: string) =>
    request<void>(`/workflows/${id}`, { method: "DELETE" }),
  validateGraph: (graph: WorkflowGraph) =>
    request<ValidationResult>("/workflows/validate", {
      method: "POST",
      body: JSON.stringify({ graph }),
    }),

  // -- execution -------------------------------------------------------
  execute: (id: string, input: unknown, wait = true) =>
    request<Execution>(`/workflows/${id}/execute`, {
      method: "POST",
      body: JSON.stringify({ input, wait }),
    }),
  getExecution: (id: string) => request<Execution>(`/executions/${id}`),
  executionLog: (id: string) =>
    request<NodeExecution[]>(`/executions/${id}/log`),
  cancelExecution: (id: string) =>
    request<Execution>(`/executions/${id}/cancel`, { method: "POST" }),
  listExecutions: (
    params: {
      workflow_id?: string;
      status?: ExecutionStatus;
      limit?: number;
    } = {},
  ) => {
    const query = new URLSearchParams();
    if (params.workflow_id) query.set("workflow_id", params.workflow_id);
    if (params.status) query.set("status", params.status);
    query.set("limit", String(params.limit ?? 50));
    return request<ExecutionSummary[]>(`/executions?${query}`);
  },

  // -- metrics ---------------------------------------------------------
  dashboard: (windowDays = 30) =>
    request<DashboardMetrics>(`/metrics/dashboard?window_days=${windowDays}`),
  workflowStats: (id: string) =>
    request<{
      executions: number;
      completed: number;
      failed: number;
      success_rate: number | null;
      avg_duration_ms: number | null;
      last_status: ExecutionStatus | null;
    }>(`/workflows/${id}/stats`),
};
