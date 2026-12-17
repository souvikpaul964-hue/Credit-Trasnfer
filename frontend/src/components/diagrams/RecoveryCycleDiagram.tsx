import type { ComponentType } from "react";
import { ArrowDown, ArrowRight, ArrowUp, Check, Circle, HelpCircle, Undo2 } from "lucide-react";
import { DiagramFrame } from "./DiagramFrame";

/* ---------------------------------------------------------------------------
 * RecoveryCycleDiagram — port of the validated archify lifecycle candidate
 * (.archify/lifecycle-recovery-cycle- folder /candidate.json): five main stages,
 * the dashed "gap remains" validation loop, the "no gap" branch and the
 * alternative-pathway re-plan branch. Desktop grid / mobile stack.
 * ------------------------------------------------------------------------- */

type StageKind = "active" | "decision" | "success";

interface Stage {
  id: string;
  step: string;
  label: string;
  sub: string;
  kind: StageKind;
  /** Incoming transition from the previous main stage. */
  edge?: { label: string; emphasis?: boolean };
  note: string;
}

const KIND_STYLE: Record<StageKind, { border: string; icon: ComponentType<{ className?: string }>; iconColor: string; word: string }> = {
  active: { border: "border-l-violet", icon: Circle, iconColor: "text-violet", word: "recovery stage" },
  decision: { border: "border-l-ochre", icon: HelpCircle, iconColor: "text-ochre", word: "validation gate" },
  success: { border: "border-l-sage", icon: Check, iconColor: "text-sage", word: "outcome" },
};

const MAIN: Stage[] = [
  { id: "identify", step: "01", label: "Gap identification", sub: "missing outcomes", kind: "active", note: "The system identifies competencies the student's prior learning does not sufficiently support." },
  { id: "prioritize", step: "02", label: "Gap prioritization", sub: "scored by Eq. 7", kind: "active", edge: { label: "found" }, note: "Equation 7 scores each gap by severity, competency criticality and intervention urgency." },
  { id: "intervene", step: "03", label: "Intervention selection", sub: "feasible action chosen", kind: "active", edge: { label: "ranked" }, note: "Bridge module, competency assessment, laboratory activity, project-based intervention, or complete course." },
  { id: "validate", step: "04", label: "Competency validation", sub: "evidence reassessed", kind: "decision", edge: { label: "done" }, note: "Demonstrated competency is compared against the target programme's required level using assessments, projects, labs or structured demonstrations." },
  { id: "resolved", step: "05", label: "Gap resolved", sub: "requirement met", kind: "success", edge: { label: "shown", emphasis: true }, note: "Only evidence-based validation closes the pathway; completing a bridge activity alone never implies competency." },
];

function EdgeChip({ label, emphasis = false }: { label: string; emphasis?: boolean }) {
  return (
    <span
      className={`mono inline-flex items-center gap-1 rounded-sm border px-1.5 py-0.5 text-[10px] font-semibold ${
        emphasis ? "border-violet/45 bg-violet/10 text-wine-soft" : "border-rule bg-paper text-ink-soft"
      }`}
    >
      <ArrowRight className="w-3 h-3" aria-hidden />
      <span className="sr-only">transition: </span>
      {label}
    </span>
  );
}

function StageCard({ stage }: { stage: Stage }) {
  const style = KIND_STYLE[stage.kind];
  const Icon = style.icon;
  return (
    <div
      title={stage.note}
      className={`rounded-md border border-rule ${style.border} border-l-[3px] bg-card p-2.5 min-w-0 h-full`}
    >
      {stage.edge && (
        <div className="mb-1.5">
          <EdgeChip label={stage.edge.label} emphasis={stage.edge.emphasis} />
        </div>
      )}
      <div className="flex items-center justify-between gap-2">
        <span className="mono text-[10px] text-ink-faint">{stage.step}</span>
        <span className="flex items-center gap-1">
          <Icon className={`w-3.5 h-3.5 ${style.iconColor}`} aria-hidden />
          <span className="sr-only">{style.word}</span>
        </span>
      </div>
      <span className="block mt-1 text-[13px] font-semibold leading-tight text-ink break-words">
        {stage.label}
      </span>
      <span className="block mt-0.5 text-[12px] leading-snug text-ink-soft break-words">{stage.sub}</span>
      {stage.kind === "decision" && (
        <span className="mono inline-block mt-1.5 text-[9px] font-semibold uppercase tracking-wide rounded-sm bg-ochre/10 px-1.5 py-0.5 text-ochre-ink">
          gate
        </span>
      )}
    </div>
  );
}

function Callout({
  icon: Icon,
  title,
  text,
  dashed = true,
}: {
  icon: ComponentType<{ className?: string }>;
  title: string;
  text: string;
  dashed?: boolean;
}) {
  return (
    <div
      className={`rounded-md ${dashed ? "border border-dashed border-rule" : "border border-rule"} bg-paper p-2.5 min-w-0`}
    >
      <div className="flex items-center gap-1.5">
        <Icon className="w-3.5 h-3.5 shrink-0 text-ink-soft" aria-hidden />
        <span className="text-[12px] font-semibold text-ink break-words">{title}</span>
      </div>
      <p className="mt-0.5 text-[12px] leading-snug text-ink-soft break-words">{text}</p>
    </div>
  );
}

const LEGEND = [
  { dot: "bg-violet", label: "Recovery stage" },
  { dot: "bg-ochre", label: "Validation gate" },
  { dot: "bg-sage", label: "Outcome" },
];

const CAPTION =
  "Source: adaptive recovery cycle, paper §III — completion never implies competency; only evidence closes the pathway.";

export function RecoveryCycleDiagram() {
  return (
    <DiagramFrame title="Adaptive recovery cycle" subtitle="Five stages, one evidence loop." legend={LEGEND} caption={CAPTION}>
      {/* Desktop: grid with the dashed loop row above and branches below. */}
      <div className="hidden lg:block">
        {/* Loop: validate (col 4) → intervene (col 3), dashed, above the chain. */}
        <div className="grid grid-cols-5 gap-2 mb-2">
          <div />
          <div />
          <div className="col-span-2 rounded-md border border-dashed border-ochre/60 bg-ochre/5 px-3 py-1.5 flex items-center justify-center gap-2">
            <Undo2 className="w-3.5 h-3.5 shrink-0 text-ochre" aria-hidden />
            <span className="text-[12px] font-semibold text-ink">
              gap remains
              <span className="font-normal text-ink-soft"> — validation drives another round</span>
            </span>
            <ArrowDown className="w-3.5 h-3.5 shrink-0 text-ochre" aria-hidden />
          </div>
          <div />
        </div>

        {/* Main chain. */}
        <div className="grid grid-cols-5 gap-2">
          {MAIN.map((stage) => (
            <StageCard key={stage.id} stage={stage} />
          ))}
        </div>

        {/* Branches below their origin stages. */}
        <div className="grid grid-cols-5 gap-2 mt-2">
          <Callout icon={Check} title="all outcomes met → no gap found" text="Prior learning already covers every required outcome — no recovery pathway opens." />
          <div />
          <div />
          <div className="col-span-2">
            <Callout
              icon={Undo2}
              title="re-plan instead → alternative pathway"
              text="Repeated failed validation recommends a different recovery mix; new priorities re-enter stage 02."
            />
          </div>
        </div>
      </div>

      {/* Mobile / tablet: vertical stack, same content in flow order. */}
      <div className="lg:hidden space-y-2">
        <StageCard stage={MAIN[0]} />
        <Callout icon={Check} title="all outcomes met → no gap found" text="Prior learning already covers every required outcome — no recovery pathway opens." />
        <StageCard stage={MAIN[1]} />
        <StageCard stage={MAIN[2]} />
        <StageCard stage={MAIN[3]} />
        <div className="rounded-md border border-dashed border-ochre/60 bg-ochre/5 px-3 py-2 flex items-center gap-2">
          <Undo2 className="w-3.5 h-3.5 shrink-0 text-ochre" aria-hidden />
          <span className="text-[12px] font-semibold text-ink break-words">
            gap remains <span className="font-normal text-ink-soft">— validation drives another round, back to stage 03</span>
          </span>
        </div>
        <Callout
          icon={Undo2}
          title="re-plan instead → alternative pathway"
          text="Repeated failed validation recommends a different recovery mix; new priorities re-enter stage 02."
        />
        <StageCard stage={MAIN[4]} />
      </div>

      {/* Accessibility: the loop and branch edges in text form for AT. */}
      <p className="sr-only">
        Transitions: gap identification then found leads to gap prioritization; ranked leads to intervention
        selection; done leads to competency validation; shown leads to gap resolved. If a gap remains,
        validation loops back to intervention selection. If all outcomes are met, no gap is found and no
        pathway opens. If validation repeatedly fails, an alternative pathway re-enters prioritization.
      </p>
      <span className="sr-only" aria-hidden="true">
        <ArrowUp />
      </span>
    </DiagramFrame>
  );
}
