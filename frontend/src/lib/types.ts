/**
 * Types mirroring the backend Pydantic schemas.
 *
 * The backend is the source of truth for the workflow document; these types
 * exist so the editor cannot silently produce a shape the engine rejects.
 */

export type NodeType =
  | "input"
  | "llm"
  | "http_request"
  | "json_transform"
  | "condition"
  | "logic"
  | "output";

export type ExecutionStatus =
  | "QUEUED"
  | "RUNNING"
  | "WAITING"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED";

export type NodeStatus = ExecutionStatus | "SKIPPED";

export type ErrorCategory =
  | "validation"
  | "timeout"
  | "network"
  | "provider"
  | "security"
  | "configuration"
  | "transform"
  | "cancelled"
  | "internal";

export interface Position {
  x: number;
  y: number;
}

export interface RetryPolicy {
  max_attempts: number;
  backoff_seconds: number;
  backoff_multiplier: number;
  max_backoff_seconds: number;
  retry_on: ErrorCategory[];
}

export interface WorkflowNode {
  id: string;
  type: NodeType;
  name: string;
  position: Position;
  config: Record<string, unknown>;
  retry: RetryPolicy;
  timeout_seconds: number | null;
  continue_on_error: boolean;
}

export interface WorkflowEdge {
  id: string;
  source: string;
  target: string;
  source_handle: string;
  target_handle: string;
  label: string;
}

export interface WorkflowSettings {
  max_parallelism: number;
  execution_timeout_seconds: number;
  fail_fast: boolean;
  allow_cycles: boolean;
  tags: string[];
}

export interface WorkflowGraph {
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  settings: WorkflowSettings;
}

export interface Workflow {
  id: string;
  name: string;
  description: string;
  version: number;
  graph: WorkflowGraph;
  created_at: string;
  updated_at: string;
}

export interface WorkflowSummary {
  id: string;
  name: string;
  description: string;
  version: number;
  node_count: number;
  edge_count: number;
  created_at: string;
  updated_at: string;
}

export interface ValidationIssue {
  severity: "error" | "warning";
  code: string;
  message: string;
  node_id: string | null;
  edge_id: string | null;
  path: string | null;
}

export interface ValidationResult {
  valid: boolean;
  issues: ValidationIssue[];
  execution_layers: string[][];
  node_count: number;
  edge_count: number;
}

export interface TokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  reported?: boolean | null;
}

export interface NodeExecution {
  node_id: string;
  node_type: string;
  name: string;
  status: NodeStatus;
  attempts: number;
  max_attempts: number;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  output_summary: unknown;
  error: string | null;
  error_category: ErrorCategory | null;
  token_usage: TokenUsage | null;
  branch: string | null;
  logs: string[];
}

export interface Execution {
  id: string;
  workflow_id: string;
  workflow_name: string;
  workflow_version: number;
  status: ExecutionStatus;
  trigger_input: unknown;
  output: unknown;
  error: string | null;
  error_category: ErrorCategory | null;
  failed_node_id: string | null;
  metrics: Record<string, unknown> | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  node_executions: NodeExecution[];
}

export interface ExecutionSummary {
  id: string;
  workflow_id: string;
  workflow_name: string;
  status: ExecutionStatus;
  error_category: ErrorCategory | null;
  failed_node_id: string | null;
  created_at: string;
  duration_ms: number | null;
}

export interface NodeFailureStat {
  node_id: string;
  node_type: string;
  name: string;
  workflow_id: string;
  failures: number;
  last_error: string | null;
  last_category: ErrorCategory | null;
}

export interface DashboardMetrics {
  workflows_total: number;
  executions_total: number;
  executions_window: number;
  window_days: number;
  completed: number;
  failed: number;
  cancelled: number;
  running: number;
  /** null (not 0) when there is no data to compute a rate from. */
  success_rate: number | null;
  failure_rate: number | null;
  avg_duration_ms: number | null;
  p95_duration_ms: number | null;
  node_executions_total: number;
  node_success_rate: number | null;
  retry_rate: number | null;
  nodes_retried: number;
  failure_categories: Record<string, number>;
  top_node_failures: NodeFailureStat[];
  executions_by_day: { date: string; total: number; completed: number; failed: number }[];
  recent_executions: ExecutionSummary[];
  llm_calls: number;
  token_usage: TokenUsage;
  /** false means at least one figure is a local estimate, not vendor-reported. */
  token_usage_reported: boolean | null;
}

export interface NodeTypeSpec {
  type: NodeType;
  label: string;
  description: string;
  category: "trigger" | "model" | "integration" | "logic" | "output";
  config_schema: Record<string, unknown>;
  output_handles: string[];
  accepts_input: boolean;
  produces_output: boolean;
}

export interface SystemConfig {
  app_name: string;
  environment: string;
  version: string;
  limits: Record<string, number>;
  security: {
    http_allowlist: string[];
    allow_private_network: boolean;
    secrets: { name: string; configured: boolean }[];
  };
  llm: { default_provider: string; supported_providers: string[] };
}
