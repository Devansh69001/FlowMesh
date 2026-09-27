"use client";

/** Left rail: the node catalogue, fetched from the backend registry. */

import { NODE_META } from "@/lib/graph";
import type { NodeType, NodeTypeSpec } from "@/lib/types";

const CATEGORY_ORDER = ["trigger", "model", "integration", "logic", "output"] as const;
const CATEGORY_LABEL: Record<string, string> = {
  trigger: "Trigger",
  model: "Models",
  integration: "Integrations",
  logic: "Logic & data",
  output: "Output",
};

export function NodePalette({
  specs,
  onAdd,
}: {
  specs: NodeTypeSpec[];
  onAdd: (type: NodeType) => void;
}) {
  const grouped = CATEGORY_ORDER.map((category) => ({
    category,
    items: specs.filter((spec) => spec.category === category),
  })).filter((group) => group.items.length > 0);

  return (
    <aside className="flex w-60 shrink-0 flex-col gap-4 overflow-y-auto border-r border-edge bg-surface/60 p-3">
      <div>
        <h2 className="text-xs font-semibold uppercase tracking-wide text-muted">
          Node palette
        </h2>
        <p className="mt-1 text-[11px] leading-relaxed text-muted/80">
          Drag onto the canvas, or click to add. The catalogue comes from the
          backend node registry, so it can never drift from what the engine can
          actually run.
        </p>
      </div>

      {grouped.map((group) => (
        <div key={group.category}>
          <div className="mb-1.5 text-[10px] font-semibold uppercase tracking-wider text-muted/70">
            {CATEGORY_LABEL[group.category] ?? group.category}
          </div>
          <div className="flex flex-col gap-1.5">
            {group.items.map((spec) => {
              const meta = NODE_META[spec.type];
              return (
                <button
                  key={spec.type}
                  draggable
                  onDragStart={(event) => {
                    event.dataTransfer.setData("application/flowmesh-node", spec.type);
                    event.dataTransfer.effectAllowed = "copy";
                  }}
                  onClick={() => onAdd(spec.type)}
                  title={spec.description}
                  className="group flex items-start gap-2 rounded-lg border border-edge bg-surfaceAlt/60 p-2 text-left transition hover:border-accent/60 hover:bg-accent/10"
                >
                  <span
                    className="mt-0.5 flex h-6 w-7 shrink-0 items-center justify-center rounded text-[10px] font-bold"
                    style={{ backgroundColor: `${meta.color}22`, color: meta.color }}
                  >
                    {meta.glyph}
                  </span>
                  <span className="min-w-0">
                    <span className="block text-xs font-medium">{spec.label}</span>
                    <span className="block truncate text-[10px] text-muted">
                      {meta.hint}
                    </span>
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      ))}

      <div className="mt-auto rounded-lg border border-edge bg-canvas/60 p-2 text-[10px] leading-relaxed text-muted">
        <div className="mb-1 font-semibold text-ink/80">Canvas shortcuts</div>
        Drag background to pan · ctrl/⌘ + wheel to zoom · click an output handle
        then an input handle to connect · click an edge to remove it · Delete
        removes the selected node.
      </div>
    </aside>
  );
}
