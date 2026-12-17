import { Fragment, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import {
  Badge,
  Card,
  Collapsible,
  EmptyState,
  EquationBlock,
  ErrorNote,
  InfoNote,
  LoadingBlock,
  MetricCard,
  ScoreMeter,
  StatusBadge,
  fmtPct,
  fmtScore,
} from "./ui";

type SimState = "covered" | "not_covered" | "unresolved";

interface SourceSide {
  provenance: string;
  authority_class?: string;
  sha256: string;
  page_count: number | null;
  course_code: string;
  course_name: string;
  credits?: number | null;
  weekly_ltp: { lecture_hours: number | null; tutorial_hours: number | null; practical_hours: number | null };
  outcome_count: number;
  label?: string;
}

interface StoredSuggestion {
  source_outcome_id: number;
  target_outcome_id: number;
  similarity: number | null;
  method: string | null;
  is_best_match: boolean;
  counts_toward_coverage: boolean;
}

interface TargetOutcomeBlock {
  outcome_id: number;
  outcome_code: string;
  description: string;
  source_page: number | null;
  bloom_level: number | null;
  bloom_inferred: boolean;
  bloom_uncertainty_note: string | null;
  suggested_source_outcomes: {
    source_outcome_id: number;
    source_outcome_code: string;
    source_description: string;
    source_page: number | null;
    similarity: number | null;
    method: string | null;
    is_best_match: boolean;
    counts_toward_coverage: boolean;
    source_bloom_level: number | null;
    bloom_uncertainty: boolean;
  }[];
  supporting_modules: {
    module_index: number;
    module_type: string;
    title: string | null;
    source_page: number | null;
    overlap: number | null;
    method: string | null;
  }[];
  faculty_adjudication_pending: boolean;
  coverage_status: string;
  covered_flag: boolean | null;
}

interface MatrixEntry {
  target_outcome_id: number;
  target_outcome_code: string;
  pairs: {
    source_outcome_id: number;
    source_outcome_code: string;
    source_description: string;
    similarity: number | null;
    method: string | null;
    is_best: boolean;
    clears_coverage_threshold: boolean;
  }[];
}

interface EqResultLike {
  status?: string;
  value?: number | null;
  formula?: string;
  steps?: string[];
  explanation?: string;
}

interface AiRecommendation {
  target_outcome_id: number;
  target_outcome_code: string;
  target_description: string;
  target_page: number | null;
  target_bloom_level: number | null;
  target_bloom_inferred: boolean;
  recommendation: "LIKELY_COVERED" | "POSSIBLE_GAP" | "UNCERTAIN";
  label: string;
  disclaimer: string;
  provisional_warning: string;
  primary_source_outcome_id: number;
  primary_source_outcome_code: string;
  primary_source_basis: string;
  supporting_source_outcomes: {
    source_outcome_id: number;
    source_outcome_code: string;
    source_description: string;
    source_page: number | null;
    similarity: number | null;
    method: string | null;
    cognitive_compatibility: number | null;
    source_bloom_level: number | null;
    target_bloom_level: number | null;
    module_chain_similarity: number | null;
    linked_source_module_indices: number[];
    objective_bridge_to_matched_module: boolean;
    objective_bridge_terms: string[];
    objective_bridge_rare_terms: string[];
    objective_clause: string | null;
    target_term_support: number;
    candidate: boolean;
  }[];
  supporting_source_modules: {
    module_index: number;
    module_type: string;
    title: string | null;
    hours: number | null;
    content: string | null;
    source_page: number | null;
    module_similarity: number | null;
    method: string | null;
    serves_source_outcome: string | null;
    evidence_role: string;
  }[];
  target_modules: {
    module_index: number;
    module_type: string;
    title: string | null;
    hours: number | null;
    source_page: number | null;
    outcome_similarity: number | null;
  }[];
  target_module_index: number;
  target_module_similarity: number | null;
  module_chain_similarity: number | null;
  cosine_best_source_outcome_code: string;
  cosine_best_similarity: number | null;
  best_co_similarity: number | null;
  term_support: {
    target_terms: string[];
    supported_terms: string[];
    absent_terms: string[];
    support_ratio: number;
  };
  absent_target_terms: string[];
  absent_target_concepts: string[];
  evidence_conflicts: { kind: string; source_outcome_code: string; detail: string }[];
  concept_gap: boolean;
  depth_gap: boolean;
  concept_support: {
    target_concepts: string[];
    supported_concepts: string[];
    absent_concepts: string[];
    absent_words: string[];
    concept_support_ratio: number;
    candidate_concept_support: number;
    corpus_concept_support_ratio: number;
    label: string;
  };
  cognitive_evidence: {
    source_bloom_level: number | null;
    target_bloom_level: number | null;
    source_bloom_inferred: boolean;
    target_bloom_inferred: boolean;
    compatibility: number | null;
    compatibility_best_across_candidates: number | null;
    compatible: boolean;
    contradicted: boolean;
    bloom_status: string;
    note: string;
  };
  rationale: string;
  uncertainty: string;
  suggested_simulation_state: "covered" | "unresolved";
  approves_outcome: boolean;
  awards_credit: boolean;
  faculty_adjudication_pending: boolean;
  source_provenance: string;
  target_provenance: string;
  source_authority_class: string;
  target_authority_class: string;
  source_sha256: string;
  target_sha256: string;
  source_page_count: number | null;
  target_page_count: number | null;
}

interface PairSummary {
  pair_id: string;
  source_course_code: string;
  target_course_code: string;
  source_year: number;
  target_year: number;
  kind: string;
  credit_bearing: boolean;
  audited_similarity: number | null;
  audited_similarity_label: string;
  audit_class: string;
  audit_reference: string;
  rationale: string;
  source_course_name: string;
  target_course_name: string;
  source_credits: number | null;
  target_credits: number | null;
  source_outcome_count: number;
  target_outcome_count: number;
  source_weekly_ltp: Record<string, number | null>;
  target_weekly_ltp: Record<string, number | null>;
}

interface PairsPayload {
  experimental: boolean;
  provisional_label: string;
  semester: string;
  pairs: PairSummary[];
  pair_count: number;
  credit_bearing_pair_count: number;
  audit_pair_count: number;
  note: string;
}

interface SemesterSummary {
  analysed_pair_count: number;
  credit_bearing_pair_count: number;
  audit_pair_count: number;
  target_outcome_total: number;
  by_recommendation: {
    LIKELY_COVERED: number;
    POSSIBLE_GAP: number;
    UNCERTAIN: number;
  };
  source_credit_total: number;
  target_credit_total: number;
  credit_awarded: boolean;
  credit_note: string;
  eligibility_note: string;
  additional_learning_topics: {
    pair_id: string;
    source_course_code: string;
    target_course_code: string;
    target_outcome_code: string;
    basis: string;
    note: string;
  }[];
  missing_2026_evidence: {
    course_code: string;
    course_name: string;
    credits: number | null;
    outcome_count: number;
    reason: string;
  }[];
  metadata_gaps: {
    pair_id: string;
    course_code: string;
    missing: string[];
    note: string;
  }[];
  pairs: {
    pair_id: string;
    source_course_code: string;
    target_course_code: string;
    kind: string;
    credit_bearing: boolean;
    recommendation_counts: {
      LIKELY_COVERED: number;
      POSSIBLE_GAP: number;
      UNCERTAIN: number;
    };
    equation1_workload: number | null;
    equation2_semantic: number | null;
  }[];
}

interface BridgePayload {
  experimental: boolean;
  provisional_label: string;
  disclaimer: string;
  pair: {
    pair_id: string;
    source_course_code: string;
    target_course_code: string;
    kind: string;
    credit_bearing: boolean;
    audited_similarity: number | null;
    audited_similarity_label: string;
    audit_class: string;
    audit_reference: string;
    rationale: string;
    source_credits: number | null;
    target_credits: number | null;
  };
  credit_awarded: boolean;
  credit_transfer_note: string;
  ai_recommendations: AiRecommendation[];
  ai_recommendation_label: string;
  ai_recommendation_disclaimer: string;
  ai_recommendation_credit_awarded: boolean;
  ai_recommendation_approves_outcomes: boolean;
  ai_recommendation_summary: {
    likely_covered: number;
    possible_gap: number;
    uncertain: number;
    note: string;
  };
  scenario: { id: number; name: string; status: string; coverage_threshold: number };
  source: SourceSide;
  target: SourceSide;
  target_outcomes: TargetOutcomeBlock[];
  similarity_matrix: MatrixEntry[];
  default_outcome_weights: { value: number; label: string; note: string };
  equations: {
    equation1: EqResultLike & { basis?: string; source_weekly_ltp?: Record<string, number | null>; target_weekly_ltp?: Record<string, number | null> };
    equation2: EqResultLike & { bounded_score?: number | null; method?: string };
    equation3_status: string;
    equation3_explanation: string;
    equation5_strict: { equation5: EqResultLike; mode: string };
    equation5_partial: { equation5: EqResultLike; mode: string };
    missing_eq5_components: string[];
  };
  stored_suggestions: StoredSuggestion[];
}

interface SimPayload {
  experimental: boolean;
  provisional_label: string;
  simulation_label: string;
  credit_awarded: boolean;
  db_writes: boolean;
  decisions: Record<string, string>;
  resolved_count: number;
  unresolved_count: number;
  all_resolved: boolean;
  unresolved_outcome_ids: number[];
  weights_assumption: { value: number; label: string; note: string };
  equation3: EqResultLike | null;
  equation4: EqResultLike | null;
  equation3_status: string;
  equation3_explanation: string;
  simulated_eq5: { equation5: EqResultLike; mode: string } | null;
  simulated_eq5_missing_components: string[];
  simulated_eq5_note: string;
  components: Record<string, { value: number | null; status?: string; source: string }>;
  source: { provenance: string; course_code: string; sha256: string; page_count: number | null };
  target: { provenance: string; course_code: string; sha256: string; page_count: number | null; label: string };
}

const DECISION_OPTIONS: { key: SimState; label: string }[] = [
  { key: "covered", label: "Covered" },
  { key: "not_covered", label: "Not covered" },
  { key: "unresolved", label: "Unresolved" },
];

function ltpText(ltp?: Record<string, number | null>): string {
  if (!ltp) return "—";
  const l = ltp.lecture_hours ?? "—";
  const t = ltp.tutorial_hours ?? "—";
  const p = ltp.practical_hours ?? "—";
  return `L/T/P ${l}/${t}/${p}`;
}

const RECOMMENDATION_TONE: Record<string, string> = {
  LIKELY_COVERED: "success",
  POSSIBLE_GAP: "danger",
  UNCERTAIN: "warn",
};

function RecommendationBadge({ value }: { value: string }) {
  return <Badge tone={RECOMMENDATION_TONE[value] ?? "neutral"}>{value}</Badge>;
}

/* The AI never decides coverage. It can only pre-fill the simulation
   controls, and UNCERTAIN / POSSIBLE_GAP always pre-fill as "unresolved" —
   never as "not covered". The backend state is authoritative; the guard
   below is a safety net so a future label can never become "not_covered". */
export function aiSuggestionToSimulationState(
  recommendation: string,
  backendState?: string
): SimState {
  const state = backendState ?? (recommendation === "LIKELY_COVERED" ? "covered" : "unresolved");
  if (state === "not_covered") return "unresolved";
  return state === "covered" ? "covered" : "unresolved";
}

export default function ProvisionalDsaDemo() {
  const [pairs, setPairs] = useState<PairSummary[]>([]);
  const [summary, setSummary] = useState<SemesterSummary | null>(null);
  const [pairId, setPairId] = useState<string>("");
  const [data, setData] = useState<BridgePayload | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  /* Simulation decisions are LOCAL and PER-PAIR: switching pairs never
     leaks a decision into another pair, and nothing is ever persisted. */
  const [decisionsByPair, setDecisionsByPair] = useState<
    Record<string, Record<number, SimState>>
  >({});
  const [sim, setSim] = useState<SimPayload | null>(null);
  const [simErr, setSimErr] = useState("");
  const [expanded, setExpanded] = useState<number | null>(null);
  const reqId = useRef(0);

  const decisions = pairId ? decisionsByPair[pairId] ?? {} : {};

  useEffect(() => {
    api
      .get<PairsPayload>("/syllabus/outcome-demo/pairs")
      .then((p) => {
        setPairs(p.pairs);
        if (p.pairs.length) setPairId((current) => current || p.pairs[0].pair_id);
      })
      .catch((e) => setErr(e.message));
    api
      .get<SemesterSummary>("/syllabus/outcome-demo/semester-summary")
      .then(setSummary)
      .catch(() => setSummary(null));
  }, []);

  useEffect(() => {
    if (!pairId) return;
    setLoading(true);
    setErr("");
    setSim(null);
    setExpanded(null);
    api
      .get<BridgePayload>(`/syllabus/outcome-demo?pair=${encodeURIComponent(pairId)}`)
      .then((d) => {
        setData(d);
        setDecisionsByPair((prev) => {
          if (prev[d.pair.pair_id]) return prev;
          const init: Record<number, SimState> = {};
          for (const t of d.target_outcomes) init[t.outcome_id] = "unresolved";
          return { ...prev, [d.pair.pair_id]: init };
        });
      })
      .catch((e) => setErr(e.message))
      .finally(() => setLoading(false));
  }, [pairId]);

  useEffect(() => {
    if (!data || !pairId) return;
    const id = ++reqId.current;
    setSimErr("");
    api
      .post<SimPayload>("/syllabus/outcome-demo/simulate", {
        pair: pairId,
        decisions: Object.fromEntries(
          Object.entries(decisions).map(([k, v]) => [String(k), v])
        ),
      })
      .then((r) => {
        if (id === reqId.current) setSim(r);
      })
      .catch((e) => {
        if (id === reqId.current) setSimErr(e.message);
      });
  }, [data, pairId, decisions]);

  const setDecision = (targetId: number, state: SimState) =>
    setDecisionsByPair((prev) => ({
      ...prev,
      [pairId]: { ...(prev[pairId] ?? {}), [targetId]: state },
    }));

  const resetAll = () => {
    const init: Record<number, SimState> = {};
    for (const t of data?.target_outcomes ?? []) init[t.outcome_id] = "unresolved";
    setDecisionsByPair((prev) => ({ ...prev, [pairId]: init }));
  };

  /* Pre-fill ONLY the simulated controls. No database write, no approval,
     no credit. UNCERTAIN / POSSIBLE_GAP pre-fill as "unresolved". */
  const applyAiSuggestions = () => {
    const next: Record<number, SimState> = {};
    for (const r of data?.ai_recommendations ?? []) {
      next[r.target_outcome_id] = aiSuggestionToSimulationState(
        r.recommendation,
        r.suggested_simulation_state
      );
    }
    setDecisionsByPair((prev) => ({ ...prev, [pairId]: next }));
  };

  const recFor = (targetId: number) =>
    data?.ai_recommendations.find((r) => r.target_outcome_id === targetId);

  if (loading) return <LoadingBlock label="Loading provisional research demo…" />;
  if (err || !data)
    return <ErrorNote message={err || "Provisional research demo unavailable."} />;

  const eq = data.equations;
  const unresolvedCount = sim ? sim.unresolved_count : data.target_outcomes.length;

  return (
    <div className="space-y-6" data-testid="provisional-dsa-demo">
      {/* Provenance banner — always visible on experimental results */}
      <div className="border-2 border-dashed border-wine/50 bg-wine/5 rounded-sm px-4 py-3 space-y-1">
        <p className="text-sm font-semibold text-wine">
          Provisional Research Demo — research simulation only
        </p>
        <p className="text-xs text-ink-soft">
          {data.disclaimer}
        </p>
        <p className="text-xs text-wine font-semibold">
          {data.provisional_label} · Simulated decisions are never persisted ·
          No academic credit is granted by anything on this panel.
        </p>
      </div>

      {/* Course-pair selector — audited 2023 -> 2026 pairs */}
      <Card
        title="Course pair — audited Semester III mapping"
        titleExtra={
          <span className="text-[11px] text-ink-faint">
            {pairs.length} pairs · zero-credit audits listed separately
          </span>
        }
      >
        <div className="space-y-2">
          <label
            htmlFor="dsa-demo-pair-select"
            className="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-faint"
          >
            Select source → target course pair
          </label>
          <select
            id="dsa-demo-pair-select"
            data-testid="course-pair-selector"
            value={pairId}
            onChange={(e) => setPairId(e.target.value)}
            className="w-full text-xs border border-rule rounded-sm bg-white px-2 py-2 text-ink"
          >
            {pairs.map((p) => (
              <option key={p.pair_id} value={p.pair_id}>
                {p.source_course_code} → {p.target_course_code} · {p.kind}
                {p.credit_bearing ? "" : " (zero-credit audit)"} ·{" "}
                {p.target_course_name}
              </option>
            ))}
          </select>
          <div className="flex flex-wrap gap-2 items-center text-[11px] text-ink-faint">
            <Badge tone="info">{data.pair.audit_class}</Badge>
            <span>
              audited course-level similarity{" "}
              {data.pair.audited_similarity != null
                ? fmtScore(data.pair.audited_similarity, 6)
                : "—"}
            </span>
            <span className="text-[10px]">{data.pair.audit_reference}</span>
          </div>
          <p className="text-[11px] text-ink-soft">{data.pair.rationale}</p>
          <p className="text-[11px] text-wine">{data.credit_transfer_note}</p>
        </div>
      </Card>

      {/* Semester-level evidence summary */}
      {summary && (
        <Card
          title={`Semester III evidence summary — research simulation only`}
          titleExtra={
            <span className="text-[11px] text-wine font-semibold">
              not an eligibility decision
            </span>
          }
        >
          <div className="space-y-3">
            <div className="flex flex-wrap gap-2 items-center text-xs">
              <Badge tone="info">{summary.analysed_pair_count} pairs</Badge>
              <Badge tone="neutral">
                {summary.credit_bearing_pair_count} credit-bearing
              </Badge>
              <Badge tone="wine">{summary.audit_pair_count} zero-credit audit</Badge>
              <Badge tone="neutral">
                {summary.target_outcome_total} target outcomes
              </Badge>
              <Badge tone="success">
                LIKELY_COVERED: {summary.by_recommendation.LIKELY_COVERED}
              </Badge>
              <Badge tone="danger">
                POSSIBLE_GAP: {summary.by_recommendation.POSSIBLE_GAP}
              </Badge>
              <Badge tone="warn">
                UNCERTAIN: {summary.by_recommendation.UNCERTAIN}
              </Badge>
            </div>
            <div className="overflow-x-auto">
              <table className="data w-full text-xs">
                <thead>
                  <tr>
                    <th>Pair</th>
                    <th>Kind</th>
                    <th>L / G / U</th>
                    <th>Eq.1 workload</th>
                    <th>Eq.2 semantic</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.pairs.map((p) => (
                    <tr key={p.pair_id}>
                      <td className="mono">
                        {p.source_course_code} → {p.target_course_code}
                      </td>
                      <td>
                        {p.kind}
                        {p.credit_bearing ? "" : " (0 cr)"}
                      </td>
                      <td className="mono">
                        {p.recommendation_counts.LIKELY_COVERED} /{" "}
                        {p.recommendation_counts.POSSIBLE_GAP} /{" "}
                        {p.recommendation_counts.UNCERTAIN}
                      </td>
                      <td className="mono">
                        {p.equation1_workload != null
                          ? fmtScore(p.equation1_workload, 3)
                          : "unscored"}
                      </td>
                      <td className="mono">{fmtScore(p.equation2_semantic, 6)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {summary.additional_learning_topics.length > 0 && (
              <div>
                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                  Possible additional-learning topics (from supported gaps)
                </p>
                <ul className="space-y-1 text-[11px]">
                  {summary.additional_learning_topics.map((t, i) => (
                    <li key={i} className="text-ink-soft">
                      <span className="mono">
                        {t.source_course_code} → {t.target_course_code}{" "}
                        {t.target_outcome_code}
                      </span>{" "}
                      — {t.basis}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {summary.missing_2026_evidence.length > 0 && (
              <div>
                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                  Missing official 2026 syllabus evidence
                </p>
                <ul className="space-y-1 text-[11px]">
                  {summary.missing_2026_evidence.map((m) => (
                    <li key={m.course_code} className="text-ink-soft">
                      <span className="mono">{m.course_code}</span>{" "}
                      {m.course_name} — no audited 2023 source with detailed
                      syllabus evidence
                    </li>
                  ))}
                </ul>
              </div>
            )}
            <div className="border border-dashed border-ink/30 bg-white/50 rounded-sm px-3 py-2 space-y-1 text-[11px]">
              <p className="text-ink-soft">
                Credits as syllabus facts only — source{" "}
                {summary.source_credit_total} / target {summary.target_credit_total}
                . {summary.credit_note}
              </p>
              <p className="text-wine font-semibold">{summary.eligibility_note}</p>
            </div>
          </div>
        </Card>
      )}

      {/* Pair provenance */}
      <div className="grid md:grid-cols-2 gap-4">
        <Card title={`Source · ${data.source.course_code} (${data.source.course_name})`}>
          <div className="space-y-1 text-xs">
            <p>
              <Badge tone="success">{data.source.provenance}</Badge>{" "}
              <span className="text-ink-faint">
                {data.source.page_count} pp · sha {data.source.sha256.slice(0, 12)}…
              </span>
            </p>
            <p className="text-ink-soft">
              {data.source.outcome_count} outcomes · {ltpText(data.source.weekly_ltp)} ·
              official detailed syllabus, 2023.
              {data.source.credits != null
                ? ` · ${data.source.credits} credits (syllabus fact, not a transfer).`
                : " · credits not declared in the imported syllabus."}
            </p>
          </div>
        </Card>
        <Card title={`Target · ${data.target.course_code} (${data.target.course_name})`}>
          <div className="space-y-1 text-xs">
            <p>
              <Badge tone="warn">{data.target.provenance}</Badge>{" "}
              <Badge tone="wine">{data.target.label ?? data.provisional_label}</Badge>
            </p>
            <p className="text-ink-faint">
              {data.target.page_count} pp · sha {data.target.sha256.slice(0, 12)}…
            </p>
            <p className="text-ink-soft">
              {data.target.outcome_count} outcomes · {ltpText(data.target.weekly_ltp)} ·
              AI-reconstructed provisional draft, 2026 — NOT university-issued.
              {data.target.credits != null
                ? ` · ${data.target.credits} credits (syllabus fact, not a transfer).`
                : ""}
            </p>
          </div>
        </Card>
      </div>

      {/* Existing equation results */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <MetricCard
          label="Eq. 1 · workload"
          value={fmtScore(eq.equation1.value)}
          tone="sage"
          note={`${eq.equation1.status ?? "—"} · ${eq.equation1.basis ?? ""}`}
        />
        <MetricCard
          label="Eq. 2 · course semantic"
          value={fmtScore(eq.equation2.bounded_score)}
          tone="ink"
          note={`${eq.equation2.status ?? "—"} · ${eq.equation2.method ?? ""}`}
        />
        <MetricCard
          label="Eq. 5 · strict"
          value={eq.equation5_strict.equation5.status ?? "—"}
          tone="ochre"
          note={
            eq.equation5_strict.equation5.status === "incomplete"
              ? `missing: ${eq.missing_eq5_components.join(", ")}`
              : fmtScore(eq.equation5_strict.equation5.value)
          }
        />
        <MetricCard
          label="Eq. 5 · partial"
          value={`${eq.equation5_partial.equation5.status ?? "—"} ${eq.equation5_partial.equation5.value != null ? `(${fmtScore(eq.equation5_partial.equation5.value)})` : ""}`}
          tone="wine"
          note="provisional — incomplete component set"
        />
      </div>

      {/* AI recommendation summary */}
      <div className="border border-dashed border-ink/30 bg-white/50 rounded-sm px-4 py-3 space-y-2">
        <p className="text-xs font-semibold text-ink">
          {data.ai_recommendation_label} — {data.ai_recommendation_disclaimer}
        </p>
        <div className="flex flex-wrap gap-2 items-center">
          <Badge tone="success">LIKELY_COVERED: {data.ai_recommendation_summary.likely_covered}</Badge>
          <Badge tone="danger">POSSIBLE_GAP: {data.ai_recommendation_summary.possible_gap}</Badge>
          <Badge tone="warn">UNCERTAIN: {data.ai_recommendation_summary.uncertain}</Badge>
          <span className="text-[11px] text-ink-faint">
            AI evidence distribution only — not an Equation 3 coverage value.
          </span>
        </div>
        <p className="text-[11px] text-ink-faint">{data.ai_recommendation_summary.note}</p>
      </div>

      {/* Target-outcome-centred matrix */}
      <Card
        title="Target-outcome matrix (provisional research demo)"
        titleExtra={
          <span className="text-[11px] text-ink-faint">
            threshold {fmtScore(data.scenario.coverage_threshold, 2)} · click a row for all
            alternatives + module evidence
          </span>
        }
      >
        <div className="overflow-x-auto">
          <table className="data w-full">
            <thead>
              <tr>
                <th className="w-[30%]">Target outcome (2026 · provisional)</th>
                <th>AI recommendation</th>
                <th>Suggested source outcomes (stored)</th>
                <th>All source alternatives (cosine similarity)</th>
                <th>Bloom</th>
                <th>State</th>
              </tr>
            </thead>
            <tbody>
              {data.target_outcomes.map((t) => {
                const matrixEntry = data.similarity_matrix.find(
                  (m) => m.target_outcome_id === t.outcome_id
                );
                const ai = recFor(t.outcome_id);
                const isOpen = expanded === t.outcome_id;
                return (
                  <Fragment key={t.outcome_id}>
                    <tr
                      className="hover:bg-paper-deep/40 cursor-pointer"
                      onClick={() => setExpanded(isOpen ? null : t.outcome_id)}
                    >
                      <td className="text-xs max-w-md">
                        <span className="mono font-semibold">{t.outcome_code}</span>{" "}
                        <span className="text-ink-faint">p.{t.source_page ?? "?"}</span>
                        <br />
                        {t.description}
                      </td>
                      <td className="text-xs space-y-1">
                        {ai ? (
                          <>
                            <RecommendationBadge value={ai.recommendation} />
                            <p className="text-[10px] text-ink-faint">
                              primary{" "}
                              <span className="mono">
                                {ai.primary_source_outcome_code}
                              </span>{" "}
                              · {ai.primary_source_basis}
                            </p>
                            <p className="text-[10px] text-ink-faint">
                              term support {fmtScore(ai.term_support.support_ratio, 2)}
                              {ai.cognitive_evidence.compatibility != null
                                ? ` · cognitive ${fmtScore(
                                    ai.cognitive_evidence.compatibility,
                                    2
                                  )}`
                                : ""}
                            </p>
                            <p className="text-[10px] text-ink-faint">
                              suggests: {ai.suggested_simulation_state}
                            </p>
                          </>
                        ) : (
                          <span className="text-ink-faint italic">none</span>
                        )}
                      </td>
                      <td className="text-xs space-y-1">
                        {t.suggested_source_outcomes.map((s) => (
                          <p key={s.source_outcome_id}>
                            <span className="mono">{s.source_outcome_code}</span>{" "}
                            <span className="mono font-semibold">
                              {fmtScore(s.similarity)}
                            </span>{" "}
                            {s.is_best_match && <Badge tone="info">best</Badge>}{" "}
                            {!s.is_best_match && (
                              <Badge tone="neutral">alt</Badge>
                            )}
                          </p>
                        ))}
                        {t.suggested_source_outcomes.length === 0 && (
                          <span className="text-ink-faint italic">none stored</span>
                        )}
                      </td>
                      <td className="text-xs">
                        <div className="flex flex-wrap gap-1">
                          {matrixEntry?.pairs.map((p) => (
                            <span
                              key={p.source_outcome_id}
                              className={`mono rounded-sm px-1.5 py-0.5 border ${
                                p.is_best
                                  ? "border-ink bg-ink/10"
                                  : p.clears_coverage_threshold
                                  ? "border-sage/60 bg-sage/10"
                                  : "border-rule bg-white/70"
                              }`}
                              title={`${p.source_outcome_code}: ${fmtScore(p.similarity)}${p.is_best ? " (best match)" : ""}${p.clears_coverage_threshold ? " (clears threshold)" : ""}`}
                            >
                              {p.source_outcome_code} {fmtScore(p.similarity)}
                            </span>
                          ))}
                        </div>
                        <p className="text-[10px] text-ink-faint mt-1">
                          all 4 source COs vs this target CO · click row for texts
                        </p>
                      </td>
                      <td>
                        {t.bloom_level != null ? (
                          <Badge tone="warn">
                            B{t.bloom_level} · inferred, uncertain
                          </Badge>
                        ) : (
                          <Badge>unknown</Badge>
                        )}
                      </td>
                      <td>
                        <StatusBadge value={t.coverage_status} />
                      </td>
                    </tr>
                    {isOpen && (
                      <tr className="bg-paper-deep/30">
                        <td colSpan={6} className="p-4 space-y-4">
                          {ai && (
                            <div className="border border-dashed border-ink/30 bg-white/70 rounded-sm p-3 space-y-2">
                              <div className="flex flex-wrap items-center gap-2">
                                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                                  AI recommendation & evidence
                                </p>
                                <RecommendationBadge value={ai.recommendation} />
                                <span className="text-[10px] text-ink-faint">
                                  {ai.label}
                                </span>
                              </div>
                              <p className="text-xs text-ink">{ai.rationale}</p>
                              <p className="text-[11px] text-ink-soft">
                                <span className="font-semibold">Uncertainty:</span>{" "}
                                {ai.uncertainty}
                              </p>
                              <p className="text-[10px] text-ink-faint">
                                {ai.provisional_warning} · source: {ai.source_provenance}{" "}
                                (sha {ai.source_sha256.slice(0, 12)}…, {ai.source_page_count} pp)
                                · target: {ai.target_provenance} (sha{" "}
                                {ai.target_sha256.slice(0, 12)}…, {ai.target_page_count} pp)
                                · faculty adjudication pending
                              </p>
                              {ai.supporting_source_outcomes.length > 0 && (
                                <div>
                                  <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                                    Supporting source outcomes (with provenance)
                                  </p>
                                  <ul className="space-y-1 text-[11px]">
                                    {ai.supporting_source_outcomes.map((s) => (
                                      <li
                                        key={s.source_outcome_id}
                                        className="border border-rule rounded-sm bg-white/60 px-2 py-1"
                                      >
                                        <span className="mono font-semibold">
                                          {s.source_outcome_code}
                                        </span>{" "}
                                        sim {fmtScore(s.similarity)}
                                        {s.module_chain_similarity != null
                                          ? ` · chain ${fmtScore(
                                              s.module_chain_similarity
                                            )}`
                                          : ""}
                                        {s.objective_bridge_to_matched_module ? (
                                          <Badge tone="info">objective bridge</Badge>
                                        ) : null}
                                        {s.candidate ? null : (
                                          <Badge tone="neutral">below candidate floor</Badge>
                                        )}
                                        <br />
                                        <span className="text-ink-soft">
                                          {s.source_description}
                                        </span>
                                        {s.objective_bridge_terms.length > 0 && (
                                          <span className="text-[10px] text-ink-faint">
                                            {" "}
                                            · bridge terms:{" "}
                                            {s.objective_bridge_terms.join(", ")}
                                            {s.objective_bridge_rare_terms.length > 0
                                              ? ` (rare: ${s.objective_bridge_rare_terms.join(
                                                  ", "
                                                )})`
                                              : ""}
                                            {s.objective_clause
                                              ? ` · clause: “${s.objective_clause}”`
                                              : ""}
                                          </span>
                                        )}
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                              {ai.supporting_source_modules.length > 0 && (
                                <div>
                                  <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                                    Supporting source modules (evidence)
                                  </p>
                                  <ul className="space-y-1 text-[11px]">
                                    {ai.supporting_source_modules.map((m) => (
                                      <li
                                        key={`${m.module_index}-${m.title}`}
                                        className="border border-rule rounded-sm bg-white/60 px-2 py-1"
                                      >
                                        <span className="mono font-semibold">
                                          {m.module_type} {m.module_index}
                                        </span>{" "}
                                        — {m.title || "(untitled)"}{" "}
                                        <span className="mono text-ink-faint">
                                          p.{m.source_page ?? "?"}
                                          {m.module_similarity != null
                                            ? ` · ${fmtScore(m.module_similarity)}`
                                            : ""}
                                        </span>
                                        <br />
                                        <span className="text-[10px] text-ink-faint">
                                          {m.evidence_role}
                                          {m.serves_source_outcome
                                            ? ` · serves ${m.serves_source_outcome}`
                                            : ""}
                                        </span>
                                      </li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                              <div className="border border-rule rounded-sm bg-white/60 px-2 py-1 text-[11px] space-y-1">
                                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                                  Concept evidence (decides the status)
                                </p>
                                <p>
                                  Concept support{" "}
                                  {fmtScore(ai.concept_support.concept_support_ratio, 2)}{" "}
                                  · corpus support{" "}
                                  {fmtScore(
                                    ai.concept_support.corpus_concept_support_ratio,
                                    2
                                  )}
                                </p>
                                <p className="text-ink-soft">
                                  Absent academic concepts:{" "}
                                  {ai.concept_support.absent_concepts.length
                                    ? ai.concept_support.absent_concepts.join(", ")
                                    : "none"}
                                </p>
                                <p className="text-[10px] text-ink-faint">
                                  Absent words (diagnostic only — never proof of a
                                  gap):{" "}
                                  {ai.concept_support.absent_words.length
                                    ? ai.concept_support.absent_words.join(", ")
                                    : "none"}
                                </p>
                              </div>
                              {ai.evidence_conflicts.length > 0 && (
                                <div className="border border-ochre/50 bg-ochre/10 rounded-sm px-2 py-1 text-[11px] space-y-1">
                                  <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[#7a5a00]">
                                    Conflicting evidence (surfaced, not hidden)
                                  </p>
                                  {ai.evidence_conflicts.map((c, i) => (
                                    <p key={i} className="text-ink-soft">
                                      {c.detail}
                                    </p>
                                  ))}
                                </div>
                              )}
                              {ai.absent_target_terms.length > 0 && (
                                <p className="text-[11px] text-wine">
                                  Absent target terms:{" "}
                                  {ai.absent_target_terms.join(", ")}
                                </p>
                              )}
                              <p className="text-[10px] text-ink-faint">
                                {ai.disclaimer} · approves_outcome=
                                {String(ai.approves_outcome)} · awards_credit=
                                {String(ai.awards_credit)}
                              </p>
                            </div>
                          )}
                          <div className="grid md:grid-cols-2 gap-4">
                            <div className="space-y-2">
                              <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                                All source outcomes (original text) — alternatives
                              </p>
                              {matrixEntry?.pairs.map((p) => (
                                <div
                                  key={p.source_outcome_id}
                                  className={`border rounded-sm p-2 text-xs ${
                                    p.is_best ? "border-ink/40 bg-white/80" : "border-rule bg-white/50"
                                  }`}
                                >
                                  <p className="flex items-center gap-2 flex-wrap">
                                    <span className="mono font-semibold">
                                      {p.source_outcome_code}
                                    </span>
                                    <span className="mono">{fmtScore(p.similarity)}</span>
                                    {p.is_best && <Badge tone="info">best match</Badge>}
                                    {p.clears_coverage_threshold && (
                                      <Badge tone="success">clears {fmtScore(data.scenario.coverage_threshold, 2)}</Badge>
                                    )}
                                  </p>
                                  <p className="text-ink-soft mt-1">{p.source_description}</p>
                                  <p className="text-[10px] text-ink-faint mt-1">
                                    method: {p.method ?? "—"} (suggestion only)
                                  </p>
                                </div>
                              ))}
                            </div>
                            <div className="space-y-3">
                              <div>
                                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                                  Module evidence (top overlaps, suggestion only)
                                </p>
                                {t.supporting_modules.length ? (
                                  <ul className="space-y-1 text-xs">
                                    {t.supporting_modules.map((m) => (
                                      <li key={m.module_index} className="border border-rule rounded-sm bg-white/60 px-2 py-1">
                                        <span className="mono font-semibold">
                                          {m.module_type} {m.module_index}
                                        </span>{" "}
                                        — {m.title || "(untitled)"}{" "}
                                        <span className="mono text-ink-faint">
                                          overlap {fmtScore(m.overlap)} · p.{m.source_page ?? "?"}
                                        </span>
                                        <br />
                                        <span className="text-[10px] text-ink-faint">
                                          {m.method}
                                        </span>
                                      </li>
                                    ))}
                                  </ul>
                                ) : (
                                  <p className="text-xs text-ink-faint italic">none</p>
                                )}
                              </div>
                              <div>
                                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                                  Bloom uncertainty
                                </p>
                                <p className="text-[11px] text-ink-soft">
                                  {t.bloom_uncertainty_note ||
                                    "Bloom level not inferred for this outcome."}
                                </p>
                              </div>
                            </div>
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="text-[11px] text-ink-faint mt-3">
          Stored suggestions are engine proposals only — faculty adjudication pending on
          every row; nothing here is marked covered in the database.
        </p>
      </Card>

      {/* Interactive simulated decisions */}
      <Card
        title="Simulated faculty decisions — RESEARCH SIMULATION"
        titleExtra={
          <span className="text-[11px] text-wine font-semibold">
            not saved · no academic credit · default Unresolved
          </span>
        }
      >
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2 border border-dashed border-ink/30 bg-white/50 rounded-sm px-3 py-2">
            <button
              type="button"
              onClick={applyAiSuggestions}
              disabled={!data.ai_recommendations.length}
              className="text-[11px] px-3 py-1 rounded-sm border border-ink bg-ink text-paper font-semibold disabled:opacity-40 disabled:cursor-not-allowed"
            >
              Apply AI Suggestions to Simulation
            </button>
            <button
              type="button"
              onClick={resetAll}
              className="text-[11px] px-3 py-1 rounded-sm border border-rule bg-white text-ink-soft hover:bg-paper-deep"
            >
              Reset all to Unresolved
            </button>
            <span className="text-[10px] text-ink-faint">
              Pre-fills the simulation controls only — LIKELY_COVERED → Covered;
              UNCERTAIN / POSSIBLE_GAP → Unresolved (never “Not covered”). No
              database write, no approval, no credit.
            </span>
          </div>
          {data.target_outcomes.map((t) => {
            const state = decisions[t.outcome_id] ?? "unresolved";
            const ai = recFor(t.outcome_id);
            return (
              <div
                key={t.outcome_id}
                className="flex flex-wrap items-center gap-3 border border-rule rounded-sm bg-white/60 px-3 py-2"
              >
                <span className="mono text-xs font-semibold w-16">{t.outcome_code}</span>
                <span className="text-xs text-ink-soft flex-1 min-w-[220px]">
                  {t.description.slice(0, 90)}
                  {t.description.length > 90 ? "…" : ""}
                </span>
                {ai && <RecommendationBadge value={ai.recommendation} />}
                <div className="flex gap-1" role="radiogroup" aria-label={`Simulation decision for ${t.outcome_code}`}>
                  {DECISION_OPTIONS.map((opt) => (
                    <button
                      key={opt.key}
                      type="button"
                      role="radio"
                      aria-checked={state === opt.key}
                      onClick={() => setDecision(t.outcome_id, opt.key)}
                      className={`text-[11px] px-2 py-1 rounded-sm border ${
                        state === opt.key
                          ? "bg-ink text-paper border-ink font-semibold"
                          : "bg-white border-rule text-ink-soft hover:bg-paper-deep"
                      }`}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>
            );
          })}
          <div className="flex items-center gap-3">
            <span className="text-[11px] text-ink-faint">
              Decisions live only in this browser session — POST /outcome-demo/simulate
              computes results without writing to the database. AI suggestions
              pre-fill these controls only; every row still requires faculty
              adjudication.
            </span>
          </div>
        </div>
      </Card>

      {/* Simulation result */}
      <Card title="Simulation result (Eq. 3 / Eq. 4 / Eq. 5)">
        {simErr && <ErrorNote message={simErr} />}
        {!sim ? (
          <LoadingBlock label="Computing simulation…" />
        ) : (
          <div className="space-y-4">
            <div className="flex flex-wrap gap-2 items-center">
              <Badge tone="wine">{sim.simulation_label}</Badge>
              <Badge tone="neutral">credit awarded: {String(sim.credit_awarded)}</Badge>
              <Badge tone="neutral">db writes: {String(sim.db_writes)}</Badge>
              <Badge tone="warn">{sim.provisional_label}</Badge>
            </div>

            {!sim.all_resolved ? (
              <div className="space-y-2">
                <InfoNote
                  message={`${sim.unresolved_count} of ${data.target_outcomes.length} target outcomes unresolved — Eq. 3 and Eq. 4 are NOT computed. Unresolved outcomes are never treated as not covered.`}
                />
                <p className="text-xs text-ink-soft">{sim.equation3_explanation}</p>
                <p className="text-[11px] text-ink-faint mono">
                  unresolved ids: {sim.unresolved_outcome_ids.join(", ") || "—"}
                </p>
              </div>
            ) : (
              <div className="space-y-4">
                <ScoreMeter value={sim.equation3?.value ?? null} status="ok" label="Simulated coverage (Eq. 3)" />
                <div className="grid md:grid-cols-2 gap-4">
                  <Collapsible title="Eq. 3 — simulated calculation" defaultOpen>
                    {sim.equation3 ? (
                      <EquationBlock
                        name="Equation 3 (simulation)"
                        formula={sim.equation3.formula ?? ""}
                        result={fmtScore(sim.equation3.value)}
                        steps={sim.equation3.steps ?? []}
                        explanation={sim.equation3.explanation ?? ""}
                      />
                    ) : (
                      <p className="text-xs">not computed</p>
                    )}
                  </Collapsible>
                  <Collapsible title="Eq. 4 — simulated learning gap" defaultOpen>
                    {sim.equation4 ? (
                      <EquationBlock
                        name="Equation 4 (simulation)"
                        formula={sim.equation4.formula ?? ""}
                        result={fmtScore(sim.equation4.value)}
                        steps={sim.equation4.steps ?? []}
                        explanation={sim.equation4.explanation ?? ""}
                      />
                    ) : (
                      <p className="text-xs">not computed</p>
                    )}
                  </Collapsible>
                </div>
                <InfoNote
                  message={`Outcome weights: ${fmtScore(sim.weights_assumption.value, 1)} applied equally — ${sim.weights_assumption.label.replace(/_/g, " ")}. ${sim.weights_assumption.note}`}
                />
              </div>
            )}

            {/* Simulated Eq.5 — only with ALL genuine component evidence */}
            <div className="border-t border-rule pt-3 space-y-2">
              <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                Simulated Eq. 5 (only with all component evidence)
              </p>
              {sim.simulated_eq5 ? (
                <EquationBlock
                  name="Equation 5 (simulation, strict)"
                  formula={sim.simulated_eq5.equation5.formula ?? ""}
                  result={fmtScore(sim.simulated_eq5.equation5.value)}
                  steps={sim.simulated_eq5.equation5.steps ?? []}
                  explanation={sim.simulated_eq5.equation5.explanation ?? ""}
                />
              ) : (
                <InfoNote message={sim.simulated_eq5_note} />
              )}
              <div className="overflow-x-auto">
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Component</th>
                      <th>Value</th>
                      <th>Evidence source</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(sim.components).map(([key, c]) => (
                      <tr key={key}>
                        <td className="mono text-xs font-semibold">{key}</td>
                        <td className="mono text-xs">
                          {c.value != null ? fmtScore(c.value) : (
                            <span className="text-wine font-semibold">not supplied</span>
                          )}
                        </td>
                        <td className="text-xs text-ink-soft">{c.source}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="text-[11px] text-ink-faint">
                Prerequisite compatibility is never invented when the prerequisite data
                is unknown/unscoreable; Bloom levels stay inferred and unapproved.
              </p>
            </div>
          </div>
        )}
      </Card>

                <p className="text-[11px] text-ink-faint">
        {data.default_outcome_weights.note}
      </p>
    </div>
  );
}
