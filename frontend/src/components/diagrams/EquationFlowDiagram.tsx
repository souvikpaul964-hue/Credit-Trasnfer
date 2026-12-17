import type { ComponentType } from "react";
import { ArrowRight, Database, ShieldCheck, Sparkles } from "lucide-react";
import { DiagramFrame } from "./DiagramFrame";

/* ---------------------------------------------------------------------------
 * EquationFlowDiagram — port of the validated archify dataflow candidate
 * (.archify/dataflow-equation-flow- folder /candidate.json): how Equations 1–7
 * combine into one explainable recommendation. Five stage columns; the
 * decision spine (Eq. 5 → policy gate → recommendation) is ringed; cross-stage
 * relations live in edge chips and sublabels so nothing crosses on screen.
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

const STAGES: { id: string; label: string; nodes: Node[] }[] = [
  {
    id: "inputs",
    label: "Inputs",
    nodes: [
      { id: "pair", icon: Database, label: "Course pair", sub: "source and target", note: "The source and target course records: credits, hours, topics, outcomes, level and structure." },
      { id: "evidence", icon: Database, label: "Student evidence", sub: "grades · projects", note: "Assessment performance, project work and laboratory results demonstrating proficiency." },
      { id: "required", icon: Database, label: "Required set", sub: "target programme", note: "Competencies and outcomes the target programme requires." },
    ],
  },
  {
    id: "components",
    label: "Component scores",
    nodes: [
      { id: "workload", icon: Sparkles, label: "Workload match", sub: "hours vs credits", tag: "Eq. 1", edge: { label: "course inputs" }, note: "Equation 1: workload compatibility between source and target courses." },
      { id: "semantic", icon: Sparkles, label: "Semantic similarity", sub: "text + keywords", note: "Equation 2: semantic similarity between source and target course representations." },
      { id: "coverage", icon: Sparkles, label: "Outcome coverage", sub: "weighted targets", note: "Equation 3: weighted coverage of target learning outcomes by source outcomes." },
      { id: "level", icon: Sparkles, label: "Level & prereq", sub: "Scog · Spre", note: "Cognitive-level compatibility and prerequisite compatibility, scored alongside the equations." },
    ],
  },
  {
    id: "scores",
    label: "Scores",
    nodes: [
      { id: "equivalence", icon: Sparkles, label: "Equivalence score", sub: "Swork · Ssem · Slo · Scog · Spre", tag: "Eq. 5", edge: { label: "Swork · Ssem · Slo · Scog/Spre", emphasis: true }, spine: true, note: "Equation 5: multi-factor academic equivalence combining the component scores." },
      { id: "gap", icon: Sparkles, label: "Learning gap", sub: "from Eq. 3 coverage", tag: "Eq. 4", edge: { label: "coverage" }, note: "Equation 4: remaining learning gap derived from target-outcome coverage." },
      { id: "comp_gap", icon: Sparkles, label: "Competency gap", sub: "evidence vs required", tag: "Eq. 6", edge: { label: "demands · shown" }, note: "Equation 6: competency gap between required and demonstrated proficiency." },
    ],
  },
  {
    id: "priority",
    label: "Priority",
    nodes: [
      { id: "priority", icon: Sparkles, label: "Recovery priority", sub: "severity · criticality · urgency", tag: "Eq. 7", edge: { label: "severity" }, note: "Equation 7: recovery priority from gap severity, competency criticality and intervention urgency." },
    ],
  },
  {
    id: "decision",
    label: "Decision",
    nodes: [
      { id: "gate", icon: ShieldCheck, label: "Policy gate", sub: "eligibility rules", edge: { label: "scored by Eq. 5", emphasis: true }, spine: true, note: "Institutional policy conditions gate the score; a blocked case never reaches publication." },
      { id: "recommendation", icon: Sparkles, label: "Recommendation", sub: "cites every input", edge: { label: "eligible · priorities · remaining gap", emphasis: true }, spine: true, note: "The explainable recommendation cites every component score, gap and priority for the reviewer." },
    ],
  },
];

function EdgeChip({ label, emphasis = false }: { label: string; emphasis?: boolean }) {
  return (
    <span
      className={`mono inline-flex items-center gap-1 rounded-sm border px-1.5 py-0.5 text-[10px] font-semibold break-words ${
        emphasis ? "border-violet/45 bg-violet/10 text-wine-soft" : "border-rule bg-paper text-ink-soft"
      }`}
    >
      <ArrowRight className="w-3 h-3 shrink-0" aria-hidden />
      <span className="sr-only">feeds: </span>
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

export function EquationFlowDiagram() {
  return (
    <DiagramFrame
      title="Equation flow: inputs to decision"
      subtitle="How Equations 1–7 combine into one explainable recommendation."
      legend={[
        { dot: "bg-violet", label: "Decision spine (Eq. 5 → gate → recommendation)" },
        { dot: "bg-rule", label: "Equation input" },
      ]}
      caption="Source: academic equivalence model, paper §III — institutional weights live with policy; every component score is shown to the reviewer."
    >
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
        {STAGES.map((stage) => (
          <div key={stage.id} className="min-w-0">
            <div className="mono mb-1.5 text-[10px] font-semibold uppercase tracking-wide text-ink-faint">
              {stage.label}
            </div>
            <div className="grid gap-2 content-start">
              {stage.nodes.map((node) => (
                <NodeCard key={node.id} node={node} />
              ))}
            </div>
          </div>
        ))}
      </div>

      <p className="sr-only">
        Inputs: course pair, student evidence and the required set. Component scores: Equation 1 workload,
        Equation 2 semantic similarity, Equation 3 outcome coverage, plus level and prerequisite
        compatibility. Scores: Equation 5 combines the component scores into an equivalence score;
        Equation 4 derives the learning gap from coverage; Equation 6 compares evidence with requirements.
        Equation 7 ranks remaining gaps by severity. The policy gate checks eligibility before an
        explainable recommendation is produced that cites every input.
      </p>
    </DiagramFrame>
  );
}
