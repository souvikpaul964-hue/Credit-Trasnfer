import {
  AlertCircle,
  CheckCircle2,
  Circle,
  CircleDot,
  FileSearch,
  GitBranch,
  Gavel,
  Send,
  ScanText,
} from "lucide-react";
import { Progress, Stage, StageState } from "../lib/progress";

/* ---------------------------------------------------------------------------
 * Responsive application progress diagram.
 * Desktop: horizontal track. Mobile: vertical rail.
 * The current stage is marked with text ("Current"), an icon AND colour —
 * never colour alone. A correction request renders at the stage that
 * requested it. Bridge tasks appear only when the case actually has them.
 * ------------------------------------------------------------------------- */

const ICONS: Record<Stage["key"], typeof Send> = {
  submitted: Send,
  document: FileSearch,
  review: ScanText,
  bridge: GitBranch,
  decision: Gavel,
};

const STATE_TEXT: Record<StageState, string> = {
  done: "Done",
  current: "Current",
  todo: "Not started",
};

function stateClasses(state: StageState): string {
  if (state === "done") return "border-sage bg-sage/10 text-sage-ink";
  if (state === "current") return "border-violet bg-violet/10 text-wine-soft";
  return "border-rule bg-white/70 text-ink-faint";
}

function trackClasses(state: StageState): string {
  if (state === "done") return "bg-sage";
  if (state === "current") return "bg-violet";
  return "bg-rule";
}

function CorrectionNote({ text }: { text: string }) {
  return (
    <p className="mt-2 rounded-sm border border-violet/40 bg-violet/5 px-2.5 py-1.5 text-[11px] leading-snug text-ink">
      <span className="font-semibold text-wine">Reviewer request: </span>
      <span className="italic">“{text}”</span>
    </p>
  );
}

function StageBody({ stage }: { stage: Stage }) {
  const Icon = ICONS[stage.key];
  const isCurrent = stage.state === "current";
  return (
    <div
      className={`rounded-sm border px-3 py-2.5 h-full ${stateClasses(stage.state)} ${
        isCurrent ? "ring-1 ring-violet/40" : ""
      }`}
      aria-current={isCurrent ? "step" : undefined}
    >
      <div className="flex items-center gap-2">
        <span
          className={`inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full border ${
            stage.state === "done"
              ? "border-sage bg-sage text-white"
              : isCurrent
                ? "border-violet bg-violet text-white"
                : "border-rule bg-white text-ink-faint"
          }`}
          aria-hidden
        >
          <Icon className="w-3.5 h-3.5" />
        </span>
        <span className="text-[13px] font-semibold leading-tight text-ink">
          {stage.label}
        </span>
        {stage.state === "done" && (
          <CheckCircle2 className="w-3.5 h-3.5 text-sage shrink-0" aria-hidden />
        )}
        {isCurrent && <CircleDot className="w-3.5 h-3.5 text-violet shrink-0" aria-hidden />}
      </div>
      <p className="mt-1 flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider">
        {stage.state === "todo" && <Circle className="w-2.5 h-2.5" aria-hidden />}
        {STATE_TEXT[stage.state]}
        {stage.outcome === "approved" && " · approved"}
        {stage.outcome === "declined" && " · declined"}
        {stage.outcome === "returned" && " · returned (not final)"}
      </p>
      {stage.note && (
        <p className="mt-1 text-[11px] leading-snug text-ink-soft">{stage.note}</p>
      )}
      {stage.correction && <CorrectionNote text={stage.correction} />}
      {stage.outcome === "returned" && (
        <p className="mt-1 flex items-start gap-1 text-[11px] font-semibold text-danger">
          <AlertCircle className="w-3 h-3 mt-0.5 shrink-0" aria-hidden />
          Returned for review — not a final decision.
        </p>
      )}
    </div>
  );
}

export default function CaseProgress({ progress }: { progress: Progress }) {
  const { stages } = progress;

  return (
    <div>
      <p className="text-[11px] font-semibold uppercase tracking-wider text-ink-faint mb-3">
        Application progress — derived from this case’s actual data
      </p>

      {/* Desktop: horizontal */}
      <ol className="hidden md:flex items-stretch gap-2" aria-label="Application progress">
        {stages.map((s, i) => (
          <li key={s.key} className="flex-1 min-w-0 flex flex-col">
            <div
              className={`h-1.5 rounded-full mb-2 ${trackClasses(s.state)} ${
                i === 0 ? "" : "opacity-70"
              }`}
              aria-hidden
            />
            <StageBody stage={s} />
          </li>
        ))}
      </ol>

      {/* Mobile: vertical */}
      <ol className="md:hidden space-y-0" aria-label="Application progress">
        {stages.map((s, i) => (
          <li key={s.key} className="flex gap-3">
            <div className="flex flex-col items-center" aria-hidden>
              <span
                className={`mt-3 h-3 w-3 rounded-full border-2 ${
                  s.state === "done"
                    ? "border-sage bg-sage"
                    : s.state === "current"
                      ? "border-violet bg-violet"
                      : "border-rule bg-white"
                }`}
              />
              {i < stages.length - 1 && (
                <span
                  className={`w-0.5 flex-1 min-h-6 ${trackClasses(s.state)}`}
                />
              )}
            </div>
            <div className="flex-1 min-w-0 pb-3">
              <StageBody stage={s} />
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
