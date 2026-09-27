"use client";

/**
 * The node canvas.
 *
 * Deliberately dependency-free: nodes are absolutely positioned divs inside a
 * CSS-transformed layer, edges are an SVG overlay in the same coordinate
 * space. Pointer events drive pan, drag and connect, so the whole editor is
 * ~300 lines of code we control rather than a graph library we fight.
 *
 * Coordinate spaces:
 *   screen  -> what the browser reports
 *   canvas  -> node positions stored in the workflow document
 * `toCanvas` converts between them using the current pan/zoom.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import {
  NODE_HEIGHT,
  NODE_META,
  NODE_WIDTH,
  STATUS_COLOR,
  edgePath,
  inputAnchor,
  outputAnchor,
} from "@/lib/graph";
import type {
  NodeExecution,
  ValidationIssue,
  WorkflowEdge,
  WorkflowNode,
} from "@/lib/types";

export interface PendingConnection {
  source: string;
  sourceHandle: string;
  x: number;
  y: number;
}

interface CanvasProps {
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  selectedId: string | null;
  issuesByNode: Record<string, ValidationIssue[]>;
  runStates: Record<string, NodeExecution>;
  activeEdgeIds: Set<string>;
  onSelect: (id: string | null) => void;
  onMoveNode: (id: string, position: { x: number; y: number }) => void;
  onConnect: (source: string, sourceHandle: string, target: string) => void;
  onDeleteNode: (id: string) => void;
  onDeleteEdge: (id: string) => void;
  onDropNodeType?: (type: string, position: { x: number; y: number }) => void;
}

const MIN_ZOOM = 0.35;
const MAX_ZOOM = 1.8;

export function WorkflowCanvas({
  nodes,
  edges,
  selectedId,
  issuesByNode,
  runStates,
  activeEdgeIds,
  onSelect,
  onMoveNode,
  onConnect,
  onDeleteNode,
  onDeleteEdge,
  onDropNodeType,
}: CanvasProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [view, setView] = useState({ x: 40, y: 20, zoom: 1 });
  const [pending, setPending] = useState<PendingConnection | null>(null);
  const [hoveredEdge, setHoveredEdge] = useState<string | null>(null);

  const dragRef = useRef<{
    nodeId: string;
    offsetX: number;
    offsetY: number;
  } | null>(null);
  const panRef = useRef<{ startX: number; startY: number; originX: number; originY: number } | null>(
    null,
  );

  const toCanvas = useCallback(
    (clientX: number, clientY: number) => {
      const rect = containerRef.current?.getBoundingClientRect();
      if (!rect) return { x: 0, y: 0 };
      return {
        x: (clientX - rect.left - view.x) / view.zoom,
        y: (clientY - rect.top - view.y) / view.zoom,
      };
    },
    [view],
  );

  // -- pan & zoom -------------------------------------------------------
  const handleWheel = useCallback((event: React.WheelEvent) => {
    if (!event.ctrlKey && !event.metaKey) {
      // Plain wheel scrolls the canvas; ctrl/cmd+wheel zooms, matching
      // every other design tool.
      setView((v) => ({ ...v, x: v.x - event.deltaX, y: v.y - event.deltaY }));
      return;
    }
    const rect = containerRef.current?.getBoundingClientRect();
    if (!rect) return;
    const pointerX = event.clientX - rect.left;
    const pointerY = event.clientY - rect.top;
    setView((v) => {
      const next = clamp(v.zoom * (event.deltaY > 0 ? 0.92 : 1.08), MIN_ZOOM, MAX_ZOOM);
      // Keep the point under the cursor fixed while zooming.
      const ratio = next / v.zoom;
      return {
        zoom: next,
        x: pointerX - (pointerX - v.x) * ratio,
        y: pointerY - (pointerY - v.y) * ratio,
      };
    });
  }, []);

  const handleBackgroundPointerDown = (event: React.PointerEvent) => {
    if (event.target !== event.currentTarget) return;
    onSelect(null);
    setPending(null);
    panRef.current = {
      startX: event.clientX,
      startY: event.clientY,
      originX: view.x,
      originY: view.y,
    };
    (event.currentTarget as HTMLElement).setPointerCapture(event.pointerId);
  };

  const handlePointerMove = (event: React.PointerEvent) => {
    if (panRef.current) {
      const pan = panRef.current;
      setView((v) => ({
        ...v,
        x: pan.originX + (event.clientX - pan.startX),
        y: pan.originY + (event.clientY - pan.startY),
      }));
      return;
    }
    if (dragRef.current) {
      const drag = dragRef.current;
      const point = toCanvas(event.clientX, event.clientY);
      onMoveNode(drag.nodeId, {
        x: Math.round(point.x - drag.offsetX),
        y: Math.round(point.y - drag.offsetY),
      });
      return;
    }
    if (pending) {
      const point = toCanvas(event.clientX, event.clientY);
      setPending({ ...pending, x: point.x, y: point.y });
    }
  };

  const endInteraction = () => {
    panRef.current = null;
    dragRef.current = null;
  };

  // Escape cancels a half-drawn connection; Delete removes the selection.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing =
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.isContentEditable);
      if (typing) return;
      if (event.key === "Escape") setPending(null);
      if ((event.key === "Delete" || event.key === "Backspace") && selectedId) {
        event.preventDefault();
        onDeleteNode(selectedId);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selectedId, onDeleteNode]);

  const startConnection = (node: WorkflowNode, handle: string) => {
    const anchor = outputAnchor(node, handle);
    setPending({ source: node.id, sourceHandle: handle, x: anchor.x, y: anchor.y });
  };

  const completeConnection = (targetId: string) => {
    if (!pending) return;
    if (pending.source !== targetId) {
      onConnect(pending.source, pending.sourceHandle, targetId);
    }
    setPending(null);
  };

  const nodeById = new Map(nodes.map((node) => [node.id, node]));

  return (
    <div
      ref={containerRef}
      className="canvas-grid relative h-full w-full overflow-hidden"
      onWheel={handleWheel}
      onPointerMove={handlePointerMove}
      onPointerUp={endInteraction}
      onPointerLeave={endInteraction}
      onDragOver={(event) => {
        if (onDropNodeType) event.preventDefault();
      }}
      onDrop={(event) => {
        const type = event.dataTransfer.getData("application/flowmesh-node");
        if (!type || !onDropNodeType) return;
        event.preventDefault();
        const point = toCanvas(event.clientX, event.clientY);
        onDropNodeType(type, {
          x: Math.round(point.x - NODE_WIDTH / 2),
          y: Math.round(point.y - NODE_HEIGHT / 2),
        });
      }}
    >
      {/* Background capture layer for panning and deselect. */}
      <div
        className="absolute inset-0 cursor-grab active:cursor-grabbing"
        onPointerDown={handleBackgroundPointerDown}
      />

      <div
        className="absolute left-0 top-0 origin-top-left"
        style={{
          transform: `translate(${view.x}px, ${view.y}px) scale(${view.zoom})`,
        }}
      >
        <svg
          className="pointer-events-none absolute left-0 top-0 overflow-visible"
          width={1}
          height={1}
        >
          <defs>
            <marker
              id="arrow"
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 0 L 10 5 L 0 10 z" fill="#4a5d86" />
            </marker>
            <marker
              id="arrow-active"
              viewBox="0 0 10 10"
              refX="9"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path d="M 0 0 L 10 5 L 0 10 z" fill="#34d399" />
            </marker>
          </defs>

          {edges.map((edge) => {
            const source = nodeById.get(edge.source);
            const target = nodeById.get(edge.target);
            if (!source || !target) return null;
            const from = outputAnchor(source, edge.source_handle);
            const to = inputAnchor(target);
            const active = activeEdgeIds.has(edge.id);
            const hovered = hoveredEdge === edge.id;
            const branchColor =
              edge.source_handle === "true"
                ? "#34d399"
                : edge.source_handle === "false"
                  ? "#f87171"
                  : "#4a5d86";
            return (
              <g key={edge.id}>
                {/* Fat invisible stroke so the edge is easy to hit. */}
                <path
                  d={edgePath(from, to)}
                  stroke="transparent"
                  strokeWidth={16}
                  fill="none"
                  className="pointer-events-auto cursor-pointer"
                  onPointerEnter={() => setHoveredEdge(edge.id)}
                  onPointerLeave={() => setHoveredEdge(null)}
                  onClick={() => onDeleteEdge(edge.id)}
                >
                  <title>Click to remove this connection</title>
                </path>
                <path
                  d={edgePath(from, to)}
                  stroke={hovered ? "#f87171" : active ? "#34d399" : branchColor}
                  strokeWidth={hovered ? 2.5 : active ? 2.5 : 1.8}
                  fill="none"
                  markerEnd={active ? "url(#arrow-active)" : "url(#arrow)"}
                  className={active ? "edge-active" : ""}
                />
                {edge.source_handle !== "default" ? (
                  <text
                    x={(from.x + to.x) / 2}
                    y={(from.y + to.y) / 2 - 8}
                    textAnchor="middle"
                    fontSize="11"
                    fill={branchColor}
                    className="font-mono"
                  >
                    {edge.source_handle}
                  </text>
                ) : null}
              </g>
            );
          })}

          {pending
            ? (() => {
                const source = nodeById.get(pending.source);
                if (!source) return null;
                const from = outputAnchor(source, pending.sourceHandle);
                return (
                  <path
                    d={edgePath(from, { x: pending.x, y: pending.y })}
                    stroke="#5b8cff"
                    strokeWidth={2}
                    strokeDasharray="5 5"
                    fill="none"
                  />
                );
              })()
            : null}
        </svg>

        {nodes.map((node) => (
          <NodeCard
            key={node.id}
            node={node}
            selected={node.id === selectedId}
            issues={issuesByNode[node.id] ?? []}
            runState={runStates[node.id]}
            connecting={Boolean(pending)}
            isConnectSource={pending?.source === node.id}
            onSelect={() => onSelect(node.id)}
            onStartDrag={(event) => {
              const point = toCanvas(event.clientX, event.clientY);
              dragRef.current = {
                nodeId: node.id,
                offsetX: point.x - node.position.x,
                offsetY: point.y - node.position.y,
              };
              onSelect(node.id);
            }}
            onStartConnection={(handle) => startConnection(node, handle)}
            onCompleteConnection={() => completeConnection(node.id)}
          />
        ))}
      </div>

      <CanvasControls
        zoom={view.zoom}
        onZoom={(delta) =>
          setView((v) => ({ ...v, zoom: clamp(v.zoom + delta, MIN_ZOOM, MAX_ZOOM) }))
        }
        onReset={() => setView({ x: 40, y: 20, zoom: 1 })}
        onFit={() => {
          const rect = containerRef.current?.getBoundingClientRect();
          if (!rect || nodes.length === 0) return;
          setView(fitView(nodes, rect.width, rect.height));
        }}
      />

      {pending ? (
        <div className="pointer-events-none absolute bottom-4 left-1/2 -translate-x-1/2 rounded-lg border border-accent/50 bg-surface px-3 py-1.5 text-xs text-ink">
          Click a node&rsquo;s left handle to connect · Esc to cancel
        </div>
      ) : null}
    </div>
  );
}

function NodeCard({
  node,
  selected,
  issues,
  runState,
  connecting,
  isConnectSource,
  onSelect,
  onStartDrag,
  onStartConnection,
  onCompleteConnection,
}: {
  node: WorkflowNode;
  selected: boolean;
  issues: ValidationIssue[];
  runState?: NodeExecution;
  connecting: boolean;
  isConnectSource: boolean;
  onSelect: () => void;
  onStartDrag: (event: React.PointerEvent) => void;
  onStartConnection: (handle: string) => void;
  onCompleteConnection: () => void;
}) {
  const meta = NODE_META[node.type];
  const errors = issues.filter((issue) => issue.severity === "error");
  const warnings = issues.filter((issue) => issue.severity === "warning");
  const handles = node.type === "condition" ? ["true", "false"] : ["default"];
  const statusColor = runState ? STATUS_COLOR[runState.status] : null;

  return (
    <div
      className={`absolute select-none rounded-xl border bg-surface shadow-node transition-shadow ${
        selected ? "ring-2 ring-accent" : ""
      }`}
      style={{
        left: node.position.x,
        top: node.position.y,
        width: NODE_WIDTH,
        minHeight: NODE_HEIGHT,
        borderColor: errors.length ? "#f87171" : statusColor ?? "#2a3757",
      }}
      onPointerDown={(event) => {
        event.stopPropagation();
        if (connecting) return;
        onStartDrag(event);
      }}
      onClick={(event) => {
        event.stopPropagation();
        onSelect();
      }}
    >
      {/* Input handle */}
      {node.type !== "input" ? (
        <button
          title="Input"
          className={`absolute -left-2.5 top-1/2 h-5 w-5 -translate-y-1/2 rounded-full border-2 transition ${
            connecting && !isConnectSource
              ? "scale-125 border-accent bg-accent"
              : "border-edge bg-surfaceAlt hover:border-accent"
          }`}
          onPointerDown={(event) => event.stopPropagation()}
          onClick={(event) => {
            event.stopPropagation();
            onCompleteConnection();
          }}
        />
      ) : null}

      <div className="flex items-center gap-2 border-b border-edge px-3 py-2">
        <span
          className="flex h-6 w-7 items-center justify-center rounded text-[10px] font-bold"
          style={{ backgroundColor: `${meta.color}22`, color: meta.color }}
        >
          {meta.glyph}
        </span>
        <div className="min-w-0 flex-1">
          <div className="truncate text-sm font-medium">{node.name}</div>
          <div className="truncate font-mono text-[10px] text-muted">{node.id}</div>
        </div>
        {runState ? (
          <span
            className={`h-2.5 w-2.5 shrink-0 rounded-full ${
              runState.status === "RUNNING" ? "animate-pulse" : ""
            }`}
            style={{ backgroundColor: statusColor ?? undefined }}
            title={`${runState.status} · ${runState.attempts} attempt(s)`}
          />
        ) : null}
      </div>

      <div className="px-3 py-2 text-[11px] text-muted">
        {runState ? (
          <div className="flex items-center justify-between gap-2">
            <span style={{ color: statusColor ?? undefined }}>{runState.status}</span>
            <span className="font-mono">
              {runState.duration_ms !== null ? `${runState.duration_ms} ms` : "—"}
              {runState.attempts > 1 ? ` · ${runState.attempts}×` : ""}
            </span>
          </div>
        ) : (
          <div className="truncate">{meta.hint}</div>
        )}
        {errors.length ? (
          <div className="mt-1 truncate text-red-300" title={errors[0].message}>
            ⚠ {errors[0].message}
          </div>
        ) : warnings.length ? (
          <div className="mt-1 truncate text-amber-300" title={warnings[0].message}>
            {warnings[0].message}
          </div>
        ) : null}
      </div>

      {/* Output handles */}
      {node.type !== "output"
        ? handles.map((handle, index) => {
            const spacing = NODE_HEIGHT / (handles.length + 1);
            const color =
              handle === "true" ? "#34d399" : handle === "false" ? "#f87171" : "#5b8cff";
            return (
              <button
                key={handle}
                title={handle === "default" ? "Output" : `${handle} branch`}
                className="absolute -right-2.5 h-5 w-5 rounded-full border-2 transition hover:scale-125"
                style={{
                  top: spacing * (index + 1) - 10,
                  borderColor: color,
                  backgroundColor: isConnectSource ? color : "#18223d",
                }}
                onPointerDown={(event) => event.stopPropagation()}
                onClick={(event) => {
                  event.stopPropagation();
                  onStartConnection(handle);
                }}
              />
            );
          })
        : null}
    </div>
  );
}

function CanvasControls({
  zoom,
  onZoom,
  onReset,
  onFit,
}: {
  zoom: number;
  onZoom: (delta: number) => void;
  onReset: () => void;
  onFit: () => void;
}) {
  return (
    <div className="absolute bottom-4 right-4 flex items-center gap-1 rounded-lg border border-edge bg-surface/90 p-1 backdrop-blur">
      <button className="btn !px-2 !py-1" onClick={() => onZoom(-0.15)} title="Zoom out">
        −
      </button>
      <span className="w-12 text-center font-mono text-xs text-muted">
        {Math.round(zoom * 100)}%
      </span>
      <button className="btn !px-2 !py-1" onClick={() => onZoom(0.15)} title="Zoom in">
        +
      </button>
      <button className="btn !px-2 !py-1 text-xs" onClick={onFit} title="Fit to view">
        Fit
      </button>
      <button className="btn !px-2 !py-1 text-xs" onClick={onReset} title="Reset view">
        Reset
      </button>
    </div>
  );
}

function fitView(nodes: WorkflowNode[], width: number, height: number) {
  const minX = Math.min(...nodes.map((n) => n.position.x));
  const minY = Math.min(...nodes.map((n) => n.position.y));
  const maxX = Math.max(...nodes.map((n) => n.position.x + NODE_WIDTH));
  const maxY = Math.max(...nodes.map((n) => n.position.y + NODE_HEIGHT));
  const padding = 80;
  const zoom = clamp(
    Math.min(
      (width - padding * 2) / Math.max(1, maxX - minX),
      (height - padding * 2) / Math.max(1, maxY - minY),
    ),
    MIN_ZOOM,
    1.2,
  );
  return {
    zoom,
    x: padding - minX * zoom + (width - padding * 2 - (maxX - minX) * zoom) / 2,
    y: padding - minY * zoom + (height - padding * 2 - (maxY - minY) * zoom) / 2,
  };
}

function clamp(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, value));
}
