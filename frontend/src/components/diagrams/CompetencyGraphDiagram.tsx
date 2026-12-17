import type { ComponentType } from "react";
import { ArrowRight, Database, GitBranch, Target, TrendingUp } from "lucide-react";
import { DiagramFrame } from "./DiagramFrame";

/* ---------------------------------------------------------------------------
 * CompetencyGraphDiagram — port of the validated archify dataflow candidate
 * (.archify/dataflow-competency-graph- folder /candidate.json): the emphasis chain
 * course → outcome → competency → prerequisite → target, plus the gap branch
 * (required + coverage → Eq. 6 gap → recovery path) and the parallel Eq. 2
 * semantic-match annotation.
 * ------------------------------------------------------------------------- */

interface Node {
  id: string;
  icon: ComponentType<{ className?: string }>;
  label: string;
  sub: string;
  tag?: string;
  edge?: { label: string; emphasis?: boolean };
  spine?: boolean;
  note: string;
}

interface StageCol {
  id: string;
  nodes: Node[];
}

const CHAIN_ICON = GitBranch;
const DB_ICON = Database;

const STAGES: StageCol[] = [
  {
    id: "source",
    nodes: [
      { id: "course", icon: DB_ICON, label: "Source course", sub: "prior learning", note: "The course the student already completed; its syllabus is the evidence base for recognition." },
    ],
  },
  {
    id: "outcomes",
    nodes: [
      { id: "outcomes", icon: CHAIN_ICON, label: "Learning outcomes", sub: "syllabus mapped", edge: { label: "syllabus mapped", emphasis: true }, note: "Outcomes extracted and mapped from the source syllabus against the target outcome set." },
    ],
  },
  {
    id: "competency",
    nodes: [
      { id: "competency", icon: Target, label: "Competency", sub: "proven capability", edge: { label: "proves", emphasis: true }, note: "Competencies the student demonstrates through mapped outcomes and assessment evidence." },
      { id: "required", icon: DB_ICON, label: "Required competency", sub: "target programme", note: "What the target programme demands: competencies derived from its curriculum and prerequisites." },
    ],
  },
  {
    id: "fit",
    nodes: [
      { id: "prereq", icon: CHAIN_ICON, label: "Prerequisite fit", sub: "compatibility check", edge: { label: "satisfies", emphasis: true }, note: "Prerequisite compatibility is scored alongside competency evidence (Equation 5)." },
      { id: "gap", icon: TrendingUp, label: "Competency gap", sub: "required vs shown", tag: "Eq. 6", edge: { label: "demands · coverage" }, note: "Equation 6 measures the gap between required and demonstrated proficiency; a positive gap opens recovery." },
    ],
  },
  {
    id: "pathway",
    nodes: [
      { id: "target", icon: DB_ICON, label: "Target course", sub: "programme requirement", edge: { label: "unlocks", emphasis: true }, note: "The course the student wants to enter; its outcomes and prerequisites define the requirements." },
      { id: "recovery", icon: CHAIN_ICON, label: "Recovery path", sub: "bridge recommended", edge: { label: "plans recovery" }, note: "When gaps remain, the graph hands off to recovery planning, prioritized by Equation 7." },
    ],
  },
];

function EdgeChip({ label, emphasis = false }: { label: string; emphasis?: boolean }) {
  return (
    <span
      className={`mono inline-flex items-center gap-1 rounded-sm border px-1.5 py-0.5 text-[10px] font-semibold ${
        emphasis ? "border-violet/45 bg-violet/10 text-wine-soft" : "border-rule bg-paper text-ink-soft"
      }`}
    >
      <ArrowRight className="w-3 h-3" aria-hidden />
      <span className="sr-only">flow: </span>
      {label}
    </span>
  );
}

function NodeCard({ node }: { node: Node }) {
  const Icon = node.icon;
  return (
    <div
      title={node.note}
      className={`rounded-md border bg-card p-2.5 min-w-0 h-full ${
        node.spine ? "border-violet ring-2 ring-violet/25" : "border-rule"
      }`}
    >
      {node.edge && (
        <div className="mb-1.5">
          <EdgeChip label={node.edge.label} emphasis={node.edge.emphasis} />
        </div>
      )}
      <div className="flex items-center gap-1.5">
        <Icon className="w-3.5 h-3.5 shrink-0 text-navy" aria-hidden />
        <span className="text-[13px] font-semibold leading-tight text-ink break-words">{node.label}</span>
        {node.tag && (
          <span className="mono ml-auto shrink-0 text-[9px] font-semibold rounded-sm bg-paper-deep px-1.5 py-0.5 text-ink-soft">
            {node.tag}
          </span>
        )}
      </div>
      <p className="mt-0.5 text-[12px] leading-snug text-ink-soft break-words">{node.sub}</p>
    </div>
  );
}

export function CompetencyGraphDiagram() {
  return (
    <DiagramFrame
      title="Competency graph"
      subtitle="Course → outcome → competency → prerequisite → target — every hop is evidence, not name matching."
      legend={[
        { dot: "bg-violet", label: "Competency chain" },
        { dot: "bg-rule", label: "Supporting flow" },
      ]}
      caption="Source: equivalence model, paper §III — Equation 6 sizes the gap; Equation 7 plans the recovery."
    >
      {/* Parallel semantic match (Eq. 2), runs above the whole chain. */}
      <div
        className="mb-3 rounded-md border border-dashed border-rule bg-paper px-3 py-1.5 text-center text-[12px] text-ink-soft"
        title="Equation 2 compares source and target course representations in parallel with the graph chain."
      >
        <span className="font-semibold text-ink">semantic match (Eq. 2)</span> runs source → target in parallel
      </div>

      <div className="grid gap-2 sm:grid-cols-3 lg:grid-cols-5">
        {STAGES.map((col) => (
          <div key={col.id} className="grid gap-2 content-start min-w-0">
            {col.nodes.map((node) => (
              <NodeCard key={node.id} node={node} />
            ))}
          </div>
        ))}
      </div>

      <p className="sr-only">
        Chain: source course maps to learning outcomes, which prove competency; competency satisfies
        prerequisite fit and unlocks the target course. Required competency demands a competency gap and
        proven competency coverage fills it; a positive gap plans a recovery path. Semantic match by
        Equation 2 runs from source to target in parallel.
      </p>
    </DiagramFrame>
  );
}
