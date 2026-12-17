import type { ComponentType } from "react";
import { ArrowDown, ArrowUp, Database, Gavel, Landmark, Monitor, ShieldCheck, Sparkles, Target, UserCheck, BookOpen, Languages } from "lucide-react";
import { DiagramFrame } from "./DiagramFrame";

/* ---------------------------------------------------------------------------
 * FourLayerDiagram — port of the validated archify architecture candidate
 * (.archify/architecture-four-layer- folder /candidate.json): four labeled layers,
 * ten components, the "recommends only" emphasis edge and ABC as external.
 * Stacks vertically on every viewport; layer order matches the paper (§IV).
 * ------------------------------------------------------------------------- */

type NodeType = "frontend" | "backend" | "database" | "security" | "external";

const TYPE_STYLE: Record<NodeType, { icon: ComponentType<{ className?: string }>; color: string }> = {
  frontend: { icon: Monitor, color: "text-navy" },
  backend: { icon: Sparkles, color: "text-wine" },
  database: { icon: Database, color: "text-ochre" },
  security: { icon: ShieldCheck, color: "text-sage" },
  external: { icon: UserCheck, color: "text-ink-soft" },
};

interface Comp {
  id: string;
  type: NodeType;
  label: string;
  sub: string;
  tag?: string;
  icon?: ComponentType<{ className?: string }>;
  note: string;
}

const COMPS: Record<string, Comp> = {
  portal: { id: "portal", type: "frontend", label: "Re-entry portal", sub: "student · faculty · approver", note: "Single web portal for all three roles; every action is scoped by role permissions." },
  faculty: { id: "faculty", type: "external", icon: UserCheck, label: "Faculty review", sub: "validate competency", note: "Faculty assess bridge work and evidence before any decision moves forward." },
  approver: { id: "approver", type: "external", icon: Gavel, label: "Approver queue", sub: "publish or refuse", note: "The registrar publishes decisions or refuses with blocking conditions; PDFs are issued here." },
  recommendation: { id: "recommendation", type: "backend", icon: Sparkles, label: "Recommendation engine", sub: "AI proposes outcome", tag: "no final say", note: "Combines policy eligibility, equivalence scores and competency gaps into a weighted recommendation with an explanation trail." },
  semantic: { id: "semantic", type: "backend", icon: Languages, label: "Semantic matcher", sub: "course to outcome", note: "Maps source courses to target outcomes using embeddings plus keyword scoring." },
  competency: { id: "competency", type: "backend", icon: Target, label: "Competency analyzer", sub: "gap detection", note: "Diffs required competencies against the student's proven outcomes to size each gap." },
  curriculum: { id: "curriculum", type: "database", icon: BookOpen, label: "Curriculum store", sub: "courses · outcomes · versions", note: "Version-aware curriculum: courses, learning outcomes, prerequisites and programme structures." },
  policy: { id: "policy", type: "security", label: "Policy rules", sub: "versioned gate", tag: "institutional", note: "Institution-specific credit and eligibility rules, versioned and separate from the semantic model." },
  records: { id: "records", type: "database", label: "Academic records", sub: "grades · credits · evidence", note: "Verified academic profile: records, grades, credits, credentials and learning evidence." },
  abc: { id: "abc", type: "external", icon: Landmark, label: "Academic Bank of Credits", sub: "trusted credit source", note: "External ABC data is treated as a trusted source of credit information, never as policy." },
};

interface Layer {
  n: number;
  name: string;
  comps: string[];
}

const LAYERS: Layer[] = [
  { n: 4, name: "Academic Decision", comps: ["portal", "faculty", "approver"] },
  { n: 3, name: "Intelligent Information and Technology", comps: ["recommendation", "semantic", "competency"] },
  { n: 2, name: "Institutional Knowledge", comps: ["curriculum", "policy"] },
  { n: 1, name: "Student and Academic Profile", comps: ["records"] },
];

function NodeCard({ comp }: { comp: Comp }) {
  const style = TYPE_STYLE[comp.type];
  const Icon = comp.icon ?? style.icon;
  return (
    <div
      title={comp.note}
      className="rounded-md border border-rule bg-card p-2.5 min-w-0"
    >
      <div className="flex items-center gap-1.5">
        <Icon className={`w-3.5 h-3.5 shrink-0 ${style.color}`} aria-hidden />
        <span className="text-[13px] font-semibold leading-tight text-ink break-words">
          {comp.label}
        </span>
        {comp.tag && (
          <span className="mono ml-auto shrink-0 text-[9px] font-semibold uppercase tracking-wide rounded-sm bg-paper-deep px-1.5 py-0.5 text-ink-soft">
            {comp.tag}
          </span>
        )}
      </div>
      <p className="mt-0.5 text-[12px] leading-snug text-ink-soft break-words">{comp.sub}</p>
    </div>
  );
}

/** Vertical edge between two layers: both directions with their labels. */
function Edge({ down, up, upNote }: { down: string; up: string; upNote?: string }) {
  return (
    <div className="flex flex-col items-center gap-0.5 py-1.5" aria-hidden>
      <span className="flex items-center gap-1.5 text-[12px] text-ink-soft">
        <ArrowDown className="w-3.5 h-3.5 text-ink-faint" />
        {down}
      </span>
      <span className="flex items-center gap-1.5 text-[12px] font-semibold text-wine">
        <ArrowUp className="w-3.5 h-3.5" />
        {up}
        {upNote && <span className="font-normal text-ink-faint">— {upNote}</span>}
      </span>
    </div>
  );
}

export function FourLayerDiagram() {
  return (
    <DiagramFrame
      title="Four-layer system architecture"
      subtitle="Who does what — and where AI authority stops."
      legend={[
        { dot: "bg-navy", label: "Web portal" },
        { dot: "bg-wine", label: "AI analysis" },
        { dot: "bg-ochre", label: "Knowledge store" },
        { dot: "bg-sage", label: "Policy gate" },
        { dot: "bg-ink-faint", label: "Human & external" },
      ]}
      caption="Source: system architecture, paper §IV — the engine recommends only; faculty validate and registrars publish."
    >
      <div className="space-y-1">
        {LAYERS.map((layer, i) => (
          <div key={layer.n}>
            <div className="rounded-md border border-rule bg-paper/70 p-2.5 sm:p-3">
              <div className="flex flex-wrap items-center gap-2 mb-2.5">
                <span className="mono text-[10px] font-semibold text-card bg-navy rounded-sm px-1.5 py-0.5">
                  L{layer.n}
                </span>
                <span className="text-[13px] font-semibold text-ink">
                  Layer {layer.n} — {layer.name}
                </span>
              </div>
              <div className="grid gap-2 sm:grid-cols-3">
                {layer.comps.map((id) => (
                  <NodeCard key={id} comp={COMPS[id]} />
                ))}
              </div>
            </div>
            {i === 0 && (
              <Edge down="requests analysis" up="recommends only" upNote="AI proposes — humans decide" />
            )}
            {i === 1 && <Edge down="policy gate · maps outcomes" up="finds gaps · vs requirements" />}
            {i === 2 && <Edge down="evidence & coverage" up="verified credits" />}
          </div>
        ))}

        {/* External ABC feeds Layer 1 from below. */}
        <div
          title={COMPS.abc.note}
          className="rounded-md border border-dashed border-rule bg-card p-2.5 flex items-center gap-2"
        >
          <Landmark className="w-3.5 h-3.5 shrink-0 text-ink-soft" aria-hidden />
          <div className="min-w-0">
            <span className="text-[13px] font-semibold text-ink">Academic Bank of Credits</span>
            <span className="ml-2 text-[12px] text-ink-soft">external · trusted credit source — never policy</span>
          </div>
          <span className="ml-auto hidden sm:flex items-center gap-1.5 text-[12px] font-semibold text-wine shrink-0">
            <ArrowUp className="w-3.5 h-3.5" aria-hidden />
            verified credits
          </span>
        </div>
      </div>
    </DiagramFrame>
  );
}
