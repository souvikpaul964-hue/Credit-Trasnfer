import { Link } from "react-router-dom";
import { ArrowDown, ArrowRight, Check, Circle, OctagonAlert } from "lucide-react";

/* ---------------------------------------------------------------------------
 * PipelineDiagram — the signature element: the paper's seven-stage decision
 * pipeline rendered from validated archify content
 * (.archify/workflow-decision-pipeline- folder /candidate.json).
 *
 * Horizontal on desktop, vertical on mobile. Each stage shows its state with
 * icon + border (never color alone) and is clickable when a deep link exists.
 * Optional per-stage `count` turns the strip into the dashboard funnel.
 * ------------------------------------------------------------------------- */

export type StageState = "done" | "current" | "pending" | "blocked";

export interface PipelineStage {
  key: string;
  label: string;
  state: StageState;
  /** Deep link to the tool for this stage (omitted = not interactive). */
  to?: string;
  /** Optional case count for the dashboard funnel. */
  count?: number;
}

const WRAP: Record<StageState, string> = {
  done: "border-sage/45 bg-white",
  current: "border-violet bg-white ring-2 ring-violet/25",
  pending: "border-rule bg-white",
  blocked: "border-danger/55 bg-white",
};

const TEXT: Record<StageState, string> = {
  done: "text-ink",
  current: "text-ink",
  pending: "text-ink-soft",
  blocked: "text-danger",
};

function StateIcon({ state }: { state: StageState }) {
  if (state === "done")
    return <Check className="w-3.5 h-3.5 text-sage shrink-0" aria-hidden />;
  if (state === "current")
    return (
      <span className="relative flex w-3.5 h-3.5 shrink-0" aria-hidden>
        <span className="absolute inline-flex w-full h-full rounded-full bg-violet opacity-40 animate-ping" />
        <span className="relative inline-flex w-3.5 h-3.5 rounded-full bg-violet" />
      </span>
    );
  if (state === "blocked")
    return <OctagonAlert className="w-3.5 h-3.5 text-danger shrink-0" aria-hidden />;
  return <Circle className="w-3.5 h-3.5 text-ink-faint shrink-0" aria-hidden />;
}

const STATE_WORD: Record<StageState, string> = {
  done: "completed",
  current: "in progress",
  pending: "not started",
  blocked: "blocked",
};

function StageCard({ stage, index }: { stage: PipelineStage; index: number }) {
  const inner = (
    <>
      <div className="flex items-center justify-between gap-2 mb-1">
        <span className="mono text-[10px] text-ink-faint">
          {String(index + 1).padStart(2, "0")}
        </span>
        <StateIcon state={stage.state} />
      </div>
      <span
        className={`block text-[13px] font-semibold leading-tight ${TEXT[stage.state]}`}
      >
        {stage.label}
      </span>
      <span className="sr-only">{STATE_WORD[stage.state]}</span>
      {stage.count !== undefined && (
        <span className="mono inline-block mt-1.5 text-[11px] font-semibold text-wine bg-paper-deep rounded-sm px-1.5 py-0.5">
          {stage.count}
        </span>
      )}
    </>
  );

  const cls = `block w-full rounded-sm border p-3 transition-colors ${WRAP[stage.state]} ${
    stage.to ? "hover:border-violet hover:bg-paper cursor-pointer" : ""
  }`;

  if (stage.to)
    return (
      <Link
        to={stage.to}
        className={cls}
        aria-label={`${stage.label} — ${STATE_WORD[stage.state]}`}
      >
        {inner}
      </Link>
    );
  return (
    <div className={cls} aria-label={`${stage.label} — ${STATE_WORD[stage.state]}`}>
      {inner}
    </div>
  );
}

function Connector() {
  return (
    <div
      className="flex shrink-0 items-center justify-center py-1 md:py-0 md:px-1 text-ink-faint"
      aria-hidden
    >
      <ArrowDown className="w-4 h-4 md:hidden" />
      <ArrowRight className="hidden md:block w-4 h-4" />
    </div>
  );
}

export function PipelineDiagram({
  stages,
  ariaLabel = "Decision pipeline",
}: {
  stages: PipelineStage[];
  ariaLabel?: string;
}) {
  return (
    <ol
      aria-label={ariaLabel}
      className="flex flex-col md:flex-row md:items-stretch md:flex-wrap gap-y-1"
    >
      {stages.map((s, i) => (
        <li key={s.key} className="flex flex-col md:flex-row md:items-stretch flex-1 min-w-[132px]">
          {i > 0 && <Connector />}
          <div className="flex-1 flex">
            <StageCard stage={s} index={i} />
          </div>
        </li>
      ))}
    </ol>
  );
}
