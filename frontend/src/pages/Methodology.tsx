import { Card, PageHeader } from "../components/ui";
import { FourLayerDiagram } from "../components/diagrams";

const EQS = [
  {
    n: 1,
    name: "Workload compatibility",
    formula: "S_work = 1 − |W_s − W_t| / max(W_s, W_t)",
    inputs: "Source & target total workload hours",
    output: "0–1 compatibility signal (not equivalence proof)",
    used: "Workload engine → Eq. 5 component",
    limit: "No universal credit↔hour conversion assumed; zero workloads ⇒ insufficient evidence.",
  },
  {
    n: 2,
    name: "Semantic similarity",
    formula: "S_sem = (e_s · e_t) / (‖e_s‖‖e_t‖) · bounded = clip((cos+1)/2, 0, 1)",
    inputs: "Course description / syllabus text",
    output: "Raw cosine in [−1,1] + bounded 0–1 score",
    used: "Semantic engine → Baseline B → Eq. 5",
    limit: "Bounding is not probability calibration; lexical fallback clearly labelled when SBERT unavailable.",
  },
  {
    n: 3,
    name: "Weighted outcome coverage",
    formula: "Coverage = Σ α_o·I(o covered) / Σ α_o",
    inputs: "Target outcomes with weights; resolved binary flags",
    output: "0–1 coverage",
    used: "Outcome engine → Eq. 5 (S_lo) → recovery context",
    limit: "Binary indicator per paper; threshold/reviewer resolution; similarity ≠ mastery.",
  },
  {
    n: 4,
    name: "Learning gap",
    formula: "Gap = 1 − Coverage",
    inputs: "Coverage from Eq. 3",
    output: "0–1 remaining difference",
    used: "Outcome engine",
    limit: "Coverage estimate only — not a complete inventory of missing knowledge.",
  },
  {
    n: 5,
    name: "Multi-factor equivalence",
    formula: "S_eq = w_s·S_sem + w_lo·S_lo + w_c·S_cog + w_w·S_work + w_p·S_pre",
    inputs: "Five 0–1 components + non-negative weights summing to 1",
    output: "Analytical equivalence signal (strict mode blocks on missing components)",
    used: "Equivalence engine → recommendation bands → Proposed method in Evaluation Lab",
    limit: "S_cog uses a documented Bloom 0–5 prototype operationalisation. Weights/thresholds unvalidated; calibrate on dev/validation only.",
  },
  {
    n: 6,
    name: "Competency gap",
    formula: "G_i = max(0, C_i^t − C_i^s)",
    inputs: "Required & demonstrated proficiency (0–4 scale)",
    output: "Raw gap + normalised severity; statuses: assessed / no-gap / potential / unassessed",
    used: "Competency engine → Eq. 7 → recovery",
    limit: "Unknown demonstrated proficiency ⇒ 'Not Assessed', never zero.",
  },
  {
    n: 7,
    name: "Recovery priority",
    formula: "P_r = G × C × U  (C, U: (x−1)/4 from 1–5)",
    inputs: "Normalised severity, criticality, urgency",
    output: "0–1 priority for ranking interventions",
    used: "Recovery engine",
    limit: "Multiplicative form collapses to 0 if any factor is 0; missing factors block scoring.",
  },
];

export default function Methodology() {
  return (
    <div>
      <PageHeader
        title="Methodology & Equations"
        subtitle="The seven research equations, their symbols, live implementation notes, and the end-to-end decision workflow. Full derivations with worked numeric examples: docs/EQUATIONS.md."
      />

      <div className="bg-danger/5 border border-danger/25 rounded-sm px-4 py-3 text-xs text-danger-ink mb-6">
        <strong>Warning:</strong> Weights and recommendation thresholds require empirical validation.
        This prototype does not constitute an official credit-transfer approval system. Final credit
        recognition and progression remain subject to authorised institutional review.
      </div>

      <div className="mb-6">
        <FourLayerDiagram />
      </div>

      <Card title="End-to-end workflow" className="mb-6">
        <ol className="text-sm space-y-1.5 list-decimal list-inside text-ink-soft">
          <li>Student profile</li>
          <li>Policy eligibility (hard gate — independent of similarity)</li>
          <li>Credit / workload normalisation (Eq. 1)</li>
          <li>Semantic comparison (Eq. 2)</li>
          <li>Learning-outcome mapping (Eq. 3 → Eq. 4)</li>
          <li>Academic equivalence (Eq. 5) — interpreted only after policy pass</li>
          <li>Competency-gap detection (Eq. 6)</li>
          <li>Recovery prioritisation (Eq. 7) → plan</li>
          <li>Competency validation (assessment evidence)</li>
          <li>Faculty review → human decision</li>
        </ol>
      </Card>

      <div className="space-y-4">
        {EQS.map((e) => (
          <Card key={e.n}>
            <div className="flex items-baseline gap-3 mb-2">
              <span className="font-display text-2xl text-wine">Eq. {e.n}</span>
              <h2 className="text-xl">{e.name}</h2>
            </div>
            <p className="mono text-sm bg-paper-deep px-3 py-2 rounded-sm mb-3">{e.formula}</p>
            <div className="grid md:grid-cols-2 gap-3 text-sm">
              <div>
                <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Inputs</p>
                <p className="text-ink-soft text-xs mt-1">{e.inputs}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Output</p>
                <p className="text-ink-soft text-xs mt-1">{e.output}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Used by</p>
                <p className="text-ink-soft text-xs mt-1">{e.used}</p>
              </div>
              <div>
                <p className="text-xs uppercase tracking-wider text-ink-faint font-semibold">Limitations</p>
                <p className="text-ink-soft text-xs mt-1">{e.limit}</p>
              </div>
            </div>
          </Card>
        ))}
      </div>

      <Card title="Concept distinctions" className="mt-6">
        <div className="grid md:grid-cols-2 gap-4 text-sm text-ink-soft">
          <div>
            <p className="font-semibold text-ink">Semantic similarity</p>
            <p className="text-xs">Textual closeness of courses. Not equivalence, not probability.</p>
          </div>
          <div>
            <p className="font-semibold text-ink">Workload compatibility</p>
            <p className="text-xs">Hour-similarity signal. Not interchangeable credits.</p>
          </div>
          <div>
            <p className="font-semibold text-ink">Learning-outcome coverage</p>
            <p className="text-xs">Weighted binary support of target outcomes by prior learning.</p>
          </div>
          <div>
            <p className="font-semibold text-ink">Overall equivalence</p>
            <p className="text-xs">Composite analytical signal after policy eligibility — decision support only.</p>
          </div>
          <div>
            <p className="font-semibold text-ink">Competency readiness</p>
            <p className="text-xs">Required proficiency demonstrated via assessment evidence.</p>
          </div>
          <div>
            <p className="font-semibold text-ink">Policy eligibility</p>
            <p className="text-xs">Institutional rules gate — overrides any similarity score.</p>
          </div>
        </div>
      </Card>
    </div>
  );
}
