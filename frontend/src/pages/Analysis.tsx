import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ArrowRight, Play } from "lucide-react";
import { EquationFlowDiagram } from "../components/diagrams";
import {
  AcademicRecord,
  Analysis,
  AnalysisDetail,
  AnalysisPairBrief,
  AnalysisPairDetail,
  AnalysisPairExclusion,
  AnalysisRecordMeta,
  AnalysisTargetRequirement,
  Course,
  StudentCase,
  api,
} from "../lib/api";
import { useCaseCreditMetrics } from "../hooks/useCreditMetrics";
import {
  CreditMetricStrip,
  CREDIT_METRIC_ORDER,
} from "../components/credit";
import {
  Badge,
  Button,
  Card,
  Collapsible,
  CoverageBar,
  CoverageSegment,
  EmptyState,
  EquationBlock,
  ErrorNote,
  Field,
  InfoNote,
  KeyValue,
  LoadingBlock,
  MetricCard,
  PageHeader,
  RecommendationBadge,
  ScoreMeter,
  StatusBadge,
  fmtDate,
  fmtNum,
  fmtScore,
  inputCls,
} from "../components/ui";
import { CHART_COLORS, HorizontalScoreBars } from "../components/charts";

/* Eq.5 component key → human label + owning equation + weight key */
const EQ5_COMPONENTS: { key: string; label: string; eq: string; weightKey: string }[] = [
  { key: "S_sem", label: "Semantic similarity (Eq. 2)", eq: "Eq. 2", weightKey: "w_s" },
  { key: "S_lo", label: "Outcome coverage (Eq. 3)", eq: "Eq. 3", weightKey: "w_lo" },
  { key: "S_cog", label: "Cognitive compatibility", eq: "Bloom pairs", weightKey: "w_c" },
  { key: "S_work", label: "Workload compatibility (Eq. 1)", eq: "Eq. 1", weightKey: "w_w" },
  { key: "S_pre", label: "Prerequisite compatibility", eq: "Prerequisites", weightKey: "w_p" },
];

type CourseTypeSignal = {
  source_kind: string;
  target_kind: string;
  source_provenance?: string;
  target_provenance?: string;
  source_provenance_label?: string;
  target_provenance_label?: string;
  source_is_combined?: boolean;
  target_is_combined?: boolean;
  source_hours_conflict?: boolean;
  target_hours_conflict?: boolean;
  compatibility: "compatible" | "combined_review" | "mismatch" | "unknown";
  warning?: string | null;
  hours_conflict_note?: string | null;
  provenance_note?: string;
};

const COURSE_TYPE_LABEL: Record<CourseTypeSignal["compatibility"], string> = {
  compatible: "compatible",
  combined_review: "combined — review",
  mismatch: "type mismatch",
  unknown: "type unknown",
};

const COURSE_TYPE_TONE: Record<CourseTypeSignal["compatibility"], string> = {
  compatible: "success",
  combined_review: "info",
  mismatch: "warn",
  unknown: "neutral",
};

function parseCourseTypeSignal(signalsJson: string | null | undefined): CourseTypeSignal | null {
  if (!signalsJson) return null;
  try {
    const parsed = JSON.parse(signalsJson);
    return (parsed?.course_type as CourseTypeSignal) ?? null;
  } catch {
    return null;
  }
}

function parseJson(value: string | null | undefined): Record<string, unknown> | null {
  if (!value) return null;
  try {
    const parsed = JSON.parse(value);
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

function evidenceLabel(p: AnalysisPairDetail): string {
  const scores = parseJson(p.candidate_scores_json);
  if (!scores) return p.tier;
  if (p.tier === "mapping") {
    const cls = scores.mapping_classification;
    return cls ? `official mapping · ${cls}` : "official mapping";
  }
  if (p.tier === "same_code") return "identical course code";
  if (p.tier === "exact_title") return "identical normalized title";
  if (p.tier === "semantic_strong" || p.tier === "semantic_partial") {
    const method = scores.semantic_method ? String(scores.semantic_method) : "semantic";
    const scope = scores.text_scope === "titles" ? "title text only" : "course text";
    return `${method} · ${scope}`;
  }
  return p.tier;
}

function CandidateTable({
  pairs,
  emptyMessage,
  showRestructuring = false,
}: {
  pairs: AnalysisPairDetail[];
  emptyMessage: string;
  showRestructuring?: boolean;
}) {
  if (!pairs.length) return <EmptyState message={emptyMessage} />;
  return (
    <div className="overflow-x-auto">
      <table className="data w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-ink-faint border-b border-rule">
            <th className="py-2 pr-3">Source</th>
            <th className="py-2 pr-3">Target</th>
            <th className="py-2 pr-3">Type</th>
            <th className="py-2 pr-3">Matching evidence</th>
            <th className="py-2 pr-3">Credits</th>
            <th className="py-2 pr-3">Workload</th>
            <th className="py-2 pr-3">Eq.5</th>
            <th className="py-2 pr-3">Status</th>
            <th className="py-2 pr-3">Review</th>
          </tr>
        </thead>
        <tbody>
          {pairs.map((p) => {
            const ct = parseCourseTypeSignal(p.signals_json);
            const workload = parseJson(p.workload_json);
            const group = parseJson(p.signals_json)?.restructuring as
              | {
                  source_group_codes?: string[];
                  evidence?: { evidence_note?: string; title_correspondence?: number };
                }
                | undefined;
            return (
              <tr key={p.id} className="border-b border-rule/60 align-top">
                <td className="py-2 pr-3">
                  <span className="mono">{p.source_code ?? p.source_record_id}</span>
                  <div className="text-xs text-ink-faint">{p.source_title}</div>
                  {!p.source_verified && (
                    <Badge tone="warn">
                      <span className="ml-1">unverified</span>
                    </Badge>
                  )}
                </td>
                <td className="py-2 pr-3">
                  <span className="mono">{p.target_code ?? p.target_record_id}</span>
                  <div className="text-xs text-ink-faint">{p.target_title}</div>
                </td>
                <td className="py-2 pr-3 text-xs">
                  {ct ? (
                    <>
                      <div className="mono">
                        {ct.source_kind} → {ct.target_kind}
                      </div>
                      <div className="mt-1">
                        <Badge tone={COURSE_TYPE_TONE[ct.compatibility] ?? "neutral"}>
                          {COURSE_TYPE_LABEL[ct.compatibility] ?? ct.compatibility}
                        </Badge>
                      </div>
                      {(ct.source_is_combined || ct.target_is_combined) && (
                        <div className="text-[11px] text-ink-faint mt-1">
                          combined theory + practical hours indicated
                        </div>
                      )}
                    </>
                  ) : (
                    <span className="text-ink-faint">—</span>
                  )}
                </td>
                <td className="py-2 pr-3 text-xs">
                  {evidenceLabel(p)}
                  {showRestructuring && group?.evidence?.evidence_note && (
                    <div className="text-[11px] text-ink-faint mt-1">{group.evidence.evidence_note}</div>
                  )}
                  {showRestructuring && group?.source_group_codes && (
                    <div className="text-[11px] text-ink-faint mt-1">
                      group: {group.source_group_codes.join(" + ")}
                    </div>
                  )}
                </td>
                <td className="py-2 pr-3 text-xs mono">
                  {p.source_credits != null ? p.source_credits : "—"} →{" "}
                  {p.target_credits != null ? p.target_credits : "—"}
                </td>
                <td className="py-2 pr-3 text-xs mono">
                  {workload?.source_workload != null ? fmtNum(workload.source_workload as number, 0) : "—"} →{" "}
                  {workload?.target_workload != null ? fmtNum(workload.target_workload as number, 0) : "—"}
                  {workload?.value != null && (
                    <div className="text-ink-faint">S_work {fmtScore(workload.value as number)}</div>
                  )}
                </td>
                <td className="py-2 pr-3 text-xs mono">
                  {p.eq5_score != null ? fmtScore(p.eq5_score) : "—"}
                  <div className="text-ink-faint">{p.eq5_status ?? "not calculated"}</div>
                </td>
                <td className="py-2 pr-3">
                  <Badge tone={p.pair_status === "evidence_supported" ? "sage" : "ochre"}>
                    {p.pair_status === "evidence_supported"
                      ? "evidence-supported"
                      : "insufficient evidence"}
                  </Badge>
                  {p.insufficient_reason && (
                    <div className="text-xs text-ink-faint mt-1">{p.insufficient_reason}</div>
                  )}
                </td>
                <td className="py-2 pr-3 text-xs">
                  <Badge tone="wine">faculty review</Badge>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function ExclusionTable({
  rows,
  emptyMessage,
  reasonLabel,
}: {
  rows: AnalysisPairExclusion[];
  emptyMessage: string;
  reasonLabel: string;
}) {
  if (!rows.length) return <EmptyState message={emptyMessage} />;
  return (
    <div className="overflow-x-auto">
      <table className="data w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-ink-faint border-b border-rule">
            <th className="py-2 pr-3">Source</th>
            <th className="py-2 pr-3">Target</th>
            <th className="py-2 pr-3">Types</th>
            <th className="py-2 pr-3">{reasonLabel}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((e) => (
            <tr key={e.id} className="border-b border-rule/60 align-top">
              <td className="py-2 pr-3">
                <span className="mono">{e.source_code}</span>
                <div className="text-xs text-ink-faint">{e.source_title}</div>
              </td>
              <td className="py-2 pr-3">
                <span className="mono">{e.target_code}</span>
                <div className="text-xs text-ink-faint">{e.target_title}</div>
              </td>
              <td className="py-2 pr-3 text-xs mono">
                {e.source_kind ?? "?"} → {e.target_kind ?? "?"}
              </td>
              <td className="py-2 pr-3 text-xs">
                <Badge tone={e.bucket === "needs_data" ? "warn" : "info"}>
                  {e.reason.replace(/_/g, " ")}
                </Badge>
                {e.bucket === "needs_data" && (
                  <div className="text-[11px] text-ink-faint mt-1">
                    hypothesis only — not a candidate, awaiting evidence
                  </div>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function RecordList({
  records,
  emptyMessage,
}: {
  records: AnalysisRecordMeta[];
  emptyMessage: string;
}) {
  if (!records.length) return <EmptyState message={emptyMessage} />;
  return (
    <ul className="text-sm space-y-1">
      {records.map((r) => (
        <li key={r.record_id} className="flex flex-wrap items-center gap-2">
          <span className="mono">{r.code ?? `#${r.record_id}`}</span>
          <span className="text-ink-soft">{r.title}</span>
          {r.kind && (
            <Badge tone="info">
              <span className="ml-1">{r.kind}</span>
            </Badge>
          )}
          {r.is_combined && (
            <Badge tone="warn">
              <span className="ml-1">combined</span>
            </Badge>
          )}
          {r.hours_conflict && (
            <Badge tone="warn">
              <span className="ml-1">classification review</span>
            </Badge>
          )}
        </li>
      ))}
    </ul>
  );
}

function coverageSegments(mappings: { covered_flag: boolean | null }[]): CoverageSegment[] {
  let covered = 0;
  let notCovered = 0;
  let unresolved = 0;
  for (const m of mappings) {
    if (m.covered_flag === true) covered++;
    else if (m.covered_flag === false) notCovered++;
    else unresolved++;
  }
  return [
    { key: "covered", label: "Covered", count: covered, className: "bg-sage" },
    { key: "uncovered", label: "Not covered", count: notCovered, className: "bg-wine" },
    { key: "unresolved", label: "Unresolved", count: unresolved, className: "bg-ochre/40" },
  ];
}

function findVersion(
  courses: Course[],
  versionId: number | null | undefined
): { course: Course; version: Course["versions"][number] } | null {
  if (versionId == null) return null;
  for (const c of courses) {
    const v = c.versions.find((x) => x.id === versionId);
    if (v) return { course: c, version: v };
  }
  return null;
}

function bloomChips(outcomes: Course["versions"][number]["outcomes"]) {
  if (!outcomes || outcomes.length === 0) return <span className="text-ink-faint italic text-xs">none recorded</span>;
  return (
    <div className="flex flex-wrap gap-1">
      {outcomes.map((o) => (
        <span
          key={o.id}
          className="badge bg-ink/8 text-ink-soft"
          title={`${o.outcome_code}: ${o.description}`}
        >
          {o.outcome_code}
          {o.bloom_level != null && <span className="ml-1 mono opacity-70">B{o.bloom_level}</span>}
        </span>
      ))}
    </div>
  );
}

function TargetRequirementList({
  title,
  note,
  records,
  emptyMessage,
}: {
  title: string;
  note: string;
  records: AnalysisTargetRequirement[];
  emptyMessage: string;
}) {
  return (
    <div className="mb-4">
      <h4 className="text-sm font-semibold mb-1">
        {title} <span className="text-ink-faint font-normal">({records.length})</span>
      </h4>
      <p className="text-xs text-ink-faint mb-2">{note}</p>
      {!records.length ? (
        <EmptyState message={emptyMessage} />
      ) : (
        <ul className="text-sm space-y-2">
          {records.map((r) => (
            <li key={r.record_id} className="border border-line rounded-sm px-3 py-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="mono">{r.code ?? `#${r.record_id}`}</span>
                <span className="text-ink-soft">{r.title}</span>
                {r.kind && <Badge tone="info">{r.kind}</Badge>}
                {typeof r.credits === "number" && r.credits > 0 && (
                  <Badge tone="neutral">{r.credits} cr</Badge>
                )}
                {r.candidate_kind === "direct" && <Badge tone="info">direct candidate</Badge>}
                {r.candidate_kind === "evidence_pending" && (
                  <Badge tone="warn">evidence pending</Badge>
                )}
                {r.candidate_kind === "restructuring" && (
                  <Badge tone="warn">restructuring evidence</Badge>
                )}
                <Badge tone="neutral">not covered</Badge>
                <Badge tone="neutral">faculty review required</Badge>
              </div>
              {r.candidate_evidence?.length > 0 && (
                <p className="text-xs text-ink-faint mt-1">
                  Hypothesis from{" "}
                  {r.candidate_evidence
                    .map(
                      (c) =>
                        `${c.source_code ?? "?"} (${c.tier ?? "?"}${
                          c.pair_status ? `, ${c.pair_status}` : ""
                        })`
                    )
                    .join(", ")}{" "}
                  — unapproved; target counted once.
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function AnalysisPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [analyses, setAnalyses] = useState<Analysis[]>([]);
  const [records, setRecords] = useState<AcademicRecord[]>([]);
  const [courses, setCourses] = useState<Course[]>([]);
  const [caseId, setCaseId] = useState(searchParams.get("case_id") || "");
  const [mode, setMode] = useState("");
  const [detail, setDetail] = useState<AnalysisDetail | null>(null);
  const [err, setErr] = useState("");
  const [bootErr, setBootErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [aiBusy, setAiBusy] = useState(false);
  const [aiRun, setAiRun] = useState<any>(null);
  const [aiTrace, setAiTrace] = useState<any>(null);

  const load = useCallback(() => {
    api.get<Analysis[]>("/analysis").then(setAnalyses).catch((e) => setBootErr(e.message));
  }, []);

  useEffect(() => {
    Promise.all([
      api.get<StudentCase[]>("/students"),
      api.get<AcademicRecord[]>("/records"),
      api.get<Course[]>("/courses"),
    ])
      .then(([s, r, c]) => {
        setCases(s);
        setRecords(r);
        setCourses(c);
      })
      .catch((e) => setBootErr(e.message));
    load();
  }, [load]);

  /* Deep link: ?analysis_id= opens that analysis's result dashboard */
  const open = useCallback(async (id: number) => {
    setErr("");
    setLoadingDetail(true);
    try {
      const d = await api.get<AnalysisDetail>(`/analysis/${id}/detail`);
      setDetail(d);
      setSearchParams(
        (prev) => {
          const p = new URLSearchParams(prev);
          p.set("analysis_id", String(id));
          p.set("case_id", String(d.analysis.case_id));
          return p;
        },
        { replace: true }
      );
      /* AI-first: surface the stored one-click run + equation trace (with the
         Semester-3 readiness summary) as soon as an analysis is opened. */
      try {
        const [sugs, trace] = await Promise.all([
          api.get<any>(`/analysis/${id}/ai-suggestions`),
          api.get<any>(`/analysis/${id}/equation-trace`),
        ]);
        if (sugs?.run?.stages?.length) {
          setAiRun({
            analysis_id: id,
            semantic_method: sugs.run.semantic_method,
            semantic_model: sugs.run.semantic_model,
            stages: sugs.run.stages,
            warnings: sugs.run.warnings || [],
            suggestions: sugs.suggestions || [],
          });
        } else {
          setAiRun(null);
        }
        setAiTrace(trace);
      } catch {
        /* advisory panel is optional — the strict result dashboard still loads */
      }
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoadingDetail(false);
    }
  }, [setSearchParams]);

  useEffect(() => {
    const id = searchParams.get("analysis_id");
    if (id && !detail) open(Number(id)).catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const run = async () => {
    if (!caseId) return;
    setBusy(true);
    setErr("");
    try {
      const a = await api.post<Analysis>("/analysis/run", {
        case_id: Number(caseId),
        eq5_mode: mode || undefined,
      });
      await open(a.id);
      load();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  /* One-click AI-provisional pipeline (advisory only; human decisions kept).
     Runs every stage server-side; open() then surfaces the stored run,
     equation trace and Semester-3 readiness summary. */
  const runAI = async () => {
    if (!caseId) return;
    setAiBusy(true);
    setErr("");
    try {
      const res = await api.post<any>("/analysis/ai/run", { case_id: Number(caseId) });
      await open(res.analysis_id);
      load();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setAiBusy(false);
    }
  };

  const studentCase = detail ? cases.find((c) => c.id === detail.analysis.case_id) ?? null : null;
  const srcRec = detail ? records.find((r) => r.id === detail.analysis.source_record_id) : null;
  const tgtRec = detail ? records.find((r) => r.id === detail.analysis.target_record_id) : null;
  const src = findVersion(courses, srcRec?.course_version_id);
  const tgt = findVersion(courses, tgtRec?.course_version_id);

  /* Separated credit metrics for the analysed case (never a single total). */
  const creditMetrics = useCaseCreditMetrics(detail?.analysis.case_id ?? null);

  const e5 = detail?.equivalence?.equation5;
  const eq1 = detail?.workload;
  const eq2 = detail?.semantic;
  const cov = detail?.coverage;
  const eq3 = cov?.equation3;
  const eq4 = cov?.equation4;
  const eq5Inputs = e5?.inputs || {};
  const components: Record<string, any> = eq5Inputs.components || {};
  const missing: string[] = eq5Inputs.missing_components || [];
  const contributions: Record<string, number> = eq5Inputs.contributions || {};
  const effWeights: Record<string, number> = eq5Inputs.effective_weights || {};
  const effWeightsAvail: Record<string, number> = eq5Inputs.effective_weights_over_available || {};
  const nAvailable = EQ5_COMPONENTS.filter(
    (c) => typeof components[c.key] === "number" && Number.isFinite(components[c.key])
  ).length;

  const compBars = EQ5_COMPONENTS.map((c) => ({
    name: c.label,
    value: typeof components[c.key] === "number" ? (components[c.key] as number) : null,
  }));

  const scoreStatus = e5?.status ?? null;
  const showScore = e5 != null && typeof e5.value === "number";

  return (
    <div>
      <PageHeader
        title="Credit Transfer Analysis"
        subtitle="Run the full policy-aware pipeline: eligibility gate → workload (Eq. 1) → semantic (Eq. 2) → outcome coverage (Eq. 3–4) → multi-factor equivalence (Eq. 5) → competency gaps (Eq. 6)."
      />
      {err && <ErrorNote message={err} />}
      {bootErr && <ErrorNote message={`Some reference data failed to load: ${bootErr}`} />}

      <div className="mb-6">
        <EquationFlowDiagram />
      </div>

      {/* ---------------- Run form ---------------- */}
      <Card className="mb-6">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Student case">
            <select
              className={inputCls}
              value={caseId}
              onChange={(e) => setCaseId(e.target.value)}
              style={{ minWidth: 280 }}
            >
              <option value="">Select…</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code} — {c.name_or_alias}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Eq. 5 mode" hint="strict = no unqualified score when components are missing">
            <select className={inputCls} value={mode} onChange={(e) => setMode(e.target.value)}>
              <option value="">Use setting (strict default)</option>
              <option value="strict">strict</option>
              <option value="partial">partial (provisional)</option>
            </select>
          </Field>
          <Button onClick={runAI} disabled={!caseId || aiBusy}>
            <Play className="w-3 h-3 inline mr-1" /> {aiBusy ? "Running AI…" : "Run Full AI Analysis"}
          </Button>
          <Button onClick={run} disabled={!caseId || busy} variant="ghost">
            <Play className="w-3 h-3 inline mr-1" /> {busy ? "Running…" : "Run analysis"}
          </Button>
          <span className="text-xs text-ink-faint">
            One click executes every equation stage (Eq. 1–7) for this case and
            stores the results — approvals stay human.
          </span>
        </div>
      </Card>

      {/* ---------------- AI-provisional pipeline + equation trace ---------------- */}
      {aiRun && aiTrace && (
        <Card
          className="mb-6"
          title="AI-provisional pipeline (advisory only — not faculty decisions)"
          titleExtra={
            <span className="text-xs text-ink-faint">
              semantic method: {aiRun.semantic_method} · analysis #{aiRun.analysis_id}
            </span>
          }
        >
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-2">
                Stage status
              </h3>
              <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Stage</th>
                    <th>Status</th>
                    <th>Detail</th>
                  </tr>
                </thead>
                <tbody>
                  {aiRun.stages.map((s: any, i: number) => (
                    <tr key={i}>
                      <td>{s.name}</td>
                      <td>{s.status}</td>
                      <td>{s.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
              {aiRun.warnings?.length > 0 && (
                <div className="mt-3">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-1">
                    Warnings
                  </h3>
                  <ul className="list-disc pl-5 text-xs text-ink-soft space-y-1">
                    {aiRun.warnings.map((w: string, i: number) => (
                      <li key={i}>{w}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
            <div>
              <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-2">
                Equation execution trace (read-only, production Eq. 1–7)
              </h3>
              <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Eq.</th>
                    <th>Purpose</th>
                    <th>Value / status</th>
                    <th>Scope</th>
                    <th>State</th>
                  </tr>
                </thead>
                <tbody>
                  {aiTrace.equations.map((e: any, i: number) => (
                    <tr key={i}>
                      <td>{e.equation}</td>
                      <td>{e.purpose}</td>
                      <td>
                        {typeof e.value === "number" ? e.value : "—"} ({e.status})
                      </td>
                      <td>{e.scope}</td>
                      <td>{e.state}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
              <p className="text-xs text-ink-faint mt-2">{aiTrace.scope_note}</p>
            </div>
          </div>
          {aiTrace.ai_provisional_pairs?.length > 0 && (
            <div className="mt-4 border-t pt-4">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-2">
                AI-provisional pairwise Eq. 1–5 (advisory estimates — stored separately, never qualified or approved)
              </h3>
              <p className="text-xs text-ink-soft mb-2">{aiTrace.ai_scope_note}</p>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs mb-3">
                {[
                  ["Pairs", aiTrace.ai_pair_summary?.pairs],
                  ["Eq. 1 scored", aiTrace.ai_pair_summary?.eq1_scored],
                  ["Eq. 2 scored", aiTrace.ai_pair_summary?.eq2_scored],
                  ["Eq. 3 scored", aiTrace.ai_pair_summary?.eq3_scored],
                  ["Eq. 4 scored", aiTrace.ai_pair_summary?.eq4_scored],
                  ["Eq. 5 provisional estimates", aiTrace.ai_pair_summary?.eq5_estimated],
                  ["Eq. 5 insufficient evidence", aiTrace.ai_pair_summary?.eq5_insufficient],
                  ["Human-qualified Eq. 5", aiTrace.ai_pair_summary?.human_qualified_eq5],
                ].map(([k, v]) => (
                  <div key={k} className="rounded bg-ink/5 px-2 py-1">
                    <span className="text-ink-faint">{k}: </span>
                    <span className="font-semibold">{v ?? 0}</span>
                  </div>
                ))}
              </div>
              <div className="overflow-x-auto">
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Pair</th>
                      <th>Eq. 1</th>
                      <th>Eq. 2</th>
                      <th>Eq. 3 (lower–upper)</th>
                      <th>Eq. 4 (lower–upper)</th>
                      <th>Eq. 5 (lower–upper)</th>
                      <th>Qualification</th>
                    </tr>
                  </thead>
                  <tbody>
                    {aiTrace.ai_provisional_pairs.map((r: any) => {
                      const e: any = r.equations;
                      const f = (v: any) =>
                        v == null ? "—" : typeof v === "number" ? fmtNum(v, 3) : String(v);
                      const rng = (o: any) =>
                        o == null ? "—" : `${f(o.lower)}–${f(o.upper)}`;
                      return (
                        <tr key={r.pair_id}>
                          <td className="mono">{r.pair_code}</td>
                          <td>
                            {f(e["Eq.1"].value)} <StatusBadge value={e["Eq.1"].status} />
                          </td>
                          <td>
                            {f(e["Eq.2"].value)} <StatusBadge value={e["Eq.2"].status} />
                          </td>
                          <td>
                            {rng(e["Eq.3"])} <StatusBadge value={e["Eq.3"].status} />
                          </td>
                          <td>
                            {rng(e["Eq.4"])} <StatusBadge value={e["Eq.4"].status} />
                          </td>
                          <td>
                            {rng(e["Eq.5"])} <StatusBadge value={e["Eq.5"].status} />
                          </td>
                          <td className="text-[10px]">{r.qualification}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="text-xs text-ink-faint mt-2">
                Eq. 3 uses ALL required target outcomes of the pair (uncertain kept in
                the denominator); Eq. 4 is the production learning gap from the
                pair-specific Eq. 3; Eq. 5 reuses the production formula and stored
                weights. Lower bounds count uncertain factors as not covered —
                subset coverage is never shown as full coverage.
              </p>
            </div>
          )}

          {/* Semester-3 readiness: one row per target course, paired or not */}
          {aiTrace.sem3_summary?.courses?.length > 0 && (
            <div className="mt-4 border-t pt-4">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-2">
                Semester-3 readiness (all target courses — paired and unmatched)
              </h3>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-xs mb-3">
                {[
                  ["Sem-3 targets", aiTrace.sem3_summary.counts?.sem3_targets],
                  ["Paired", aiTrace.sem3_summary.counts?.paired],
                  ["Unmatched (evidence pending)", aiTrace.sem3_summary.counts?.unmatched],
                  ["Eq. 5 provisional estimates", aiTrace.sem3_summary.counts?.eq5_provisional_estimate],
                  ["Eq. 5 incomplete", aiTrace.sem3_summary.counts?.eq5_insufficient_evidence],
                  ["Competency requirements", aiTrace.sem3_summary.counts?.competency_requirements],
                  ["UNASSESSED competencies", aiTrace.sem3_summary.counts?.competency_unassessed],
                ].map(([k, v]) => (
                  <div key={k} className="rounded bg-ink/5 px-2 py-1">
                    <span className="text-ink-faint">{k}: </span>
                    <span className="font-semibold">{v ?? 0}</span>
                  </div>
                ))}
              </div>
              <div className="overflow-x-auto">
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Target course</th>
                      <th>Pair</th>
                      <th>Eq. 1 / Eq. 2</th>
                      <th>Eq. 3 coverage (lower–upper)</th>
                      <th>Eq. 5 (lower–upper)</th>
                      <th>Unknown prerequisites</th>
                      <th>Competency (unassessed / total)</th>
                      <th>Evidence status</th>
                      <th>Next step</th>
                    </tr>
                  </thead>
                  <tbody>
                    {aiTrace.sem3_summary.courses.map((c: any) => {
                      const eq = c.eq || {};
                      const f = (v: any) =>
                        v == null ? "—" : typeof v === "number" ? fmtNum(v, 3) : String(v);
                      const rng = (o: any) =>
                        o == null ? "—" : `${f(o.lower)}–${f(o.upper)}`;
                      return (
                        <tr key={c.course_version_id}>
                          <td className="text-xs">
                            <span className="mono font-semibold">{c.course_code}</span>
                            <span className="block text-[10px] text-ink-faint">
                              {c.course_title}
                              {c.semester_number ? ` · sem ${c.semester_number}` : ""}
                            </span>
                          </td>
                          <td className="mono text-xs">{c.pair_code ?? "—"}</td>
                          <td className="text-xs">
                            {f(eq.eq1_workload?.value)} / {f(eq.eq2_semantic?.value)}
                          </td>
                          <td className="text-xs">
                            {rng(c.outcome_coverage)}{" "}
                            {c.outcome_coverage?.unresolved
                              ? `(${c.outcome_coverage.resolved}/${c.outcome_coverage.total})`
                              : ""}
                          </td>
                          <td className="text-xs">
                            {eq.eq5
                              ? `${f(eq.eq5.score_lower ?? eq.eq5.lower)}–${f(
                                  eq.eq5.score_upper ?? eq.eq5.upper,
                                )}`
                              : "—"}{" "}
                            {eq.eq5?.state && (
                              <StatusBadge value={eq.eq5.state} />
                            )}
                          </td>
                          <td className="text-[10px]">
                            {(c.unknown_prerequisites || []).length === 0
                              ? "—"
                              : (c.unknown_prerequisites || []).join("; ")}
                          </td>
                          <td className="text-xs">
                            {c.competency_counts?.unassessed ?? 0} /{" "}
                            {c.competency_counts?.total ?? 0}
                          </td>
                          <td className="text-[10px]">{c.evidence_status}</td>
                          <td className="text-[10px] text-ink-faint">{c.next_step}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              <p className="text-xs text-ink-faint mt-2">
                {aiTrace.sem3_summary.disclaimer}
              </p>
            </div>
          )}
          <div className="mt-3">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-1">
              AI-provisional suggestions (stored separately from human decisions)
            </h3>
            <p className="text-xs text-ink-soft">
              {(aiRun.suggestions || []).length} suggestion(s) —{" "}
              {(() => {
                const m: Record<string, number> = {};
                for (const s of aiRun.suggestions || [])
                  m[s.kind] = (m[s.kind] || 0) + 1;
                return Object.entries(m)
                  .map(([k, v]) => `${k}: ${v}`)
                  .join(" · ");
              })()}
            </p>
          </div>
        </Card>
      )}

      {loadingDetail && <LoadingBlock label="Loading analysis detail…" />}

      {/* ---------------- Result dashboard ---------------- */}
      {detail && !loadingDetail && (
        <div className="space-y-6">
          {/* A. Executive summary */}
          <Card
            title="Executive summary"
            titleExtra={
              <span className="text-xs text-ink-faint">
                Analysis #{detail.analysis.id} · {fmtDate(detail.analysis.created_at)}
              </span>
            }
          >
            <div className="grid md:grid-cols-3 gap-4 mb-4">
              <MetricCard
                label="Policy eligibility"
                value={
                  <span className="flex items-center gap-2 flex-wrap">
                    <StatusBadge value={detail.policy?.overall_status ?? detail.analysis.policy_status} />
                  </span>
                }
                note={
                  detail.policy?.blocking_failures?.length
                    ? `Blocking: ${detail.policy.blocking_failures.join("; ")}`
                    : "Configured policy rules evaluated against this case."
                }
                tone={detail.policy?.overall_status === "not_eligible" ? "danger" : "ink"}
              />
              <MetricCard
                label="Academic equivalence"
                value={<RecommendationBadge value={detail.analysis.recommendation_category} />}
                note="Category returned by the decision engine — not inferred from any single score."
                tone={
                  detail.analysis.recommendation_category === "equivalent_review_required"
                    ? "sage"
                    : detail.analysis.recommendation_category === "not_equivalent" ||
                        detail.analysis.recommendation_category === "policy_review_required"
                      ? "danger"
                      : "ochre"
                }
              />
              <MetricCard
                label="Overall equivalence score"
                value={
                  showScore ? (
                    <span className="mono">
                      {fmtScore(e5!.value)}
                      {scoreStatus === "provisional_incomplete" && (
                        <Badge tone="warn">
                          <span className="ml-1">provisional</span>
                        </Badge>
                      )}
                    </span>
                  ) : (
                    <span className="text-base font-body text-ink-faint italic leading-snug">
                      No unqualified score{scoreStatus === "incomplete" ? " — strict mode" : ""}
                    </span>
                  )
                }
                note={
                  showScore
                    ? "Analytical signal under configured thresholds — faculty confirmation required."
                    : e5?.explanation || "Eq. 5 did not produce a score."
                }
                tone={showScore ? "wine" : "ink"}
              />
            </div>

            <div className="grid md:grid-cols-3 gap-4 mb-4">
              <MetricCard
                label="Evidence completeness"
                value={`${nAvailable} of 5 Eq. 5 components`}
                note={
                  missing.length
                    ? `Missing (never zero-filled): ${missing.join(", ")}`
                    : "All multi-factor components available."
                }
                tone={missing.length ? "ochre" : "sage"}
              />
              <MetricCard
                label="Case"
                value={
                  <span>
                    {studentCase?.case_code ?? `#${detail.analysis.case_id}`}
                    {studentCase?.is_illustrative_demo && (
                      <Badge tone="warn">
                        <span className="ml-1">demo</span>
                      </Badge>
                    )}
                  </span>
                }
                note={
                  studentCase
                    ? `${studentCase.name_or_alias} · ${studentCase.programme}`
                    : "Case record not loaded."
                }
              />
              <MetricCard
                label="Human academic review"
                value={<Badge tone="wine">Required</Badge>}
                note="Decision support only — this system never awards credit."
                tone="wine"
              />
            </div>

            {detail.analysis.recommendation_rationale && (
              <p className="text-sm text-ink-soft leading-relaxed border-t border-rule pt-3">
                {detail.analysis.recommendation_rationale}
              </p>
            )}

            {/* Separated credit metrics for this case — seven figures that
                answer different questions, never summed into one total. */}
            {creditMetrics.data && (
              <div className="border-t border-rule pt-4 mt-4">
                <p className="font-semibold uppercase tracking-wider text-[10px] text-ink-faint mb-2">
                  Credit metrics — separated by category
                </p>
                <CreditMetricStrip
                  metrics={creditMetrics.data.metrics}
                  order={CREDIT_METRIC_ORDER}
                  className="mb-2"
                />
                <p className="text-[11px] text-ink-faint">{creditMetrics.data.disclaimer}</p>
              </div>
            )}
            {detail.policy?.blocking_failures?.length ? (
              <div className="mt-3">
                <ErrorNote message={`Mandatory policy rule(s) failed: ${detail.policy.blocking_failures.join("; ")}. A high equivalence score cannot override the policy gate.`} />
              </div>
            ) : null}
            <p className="text-xs text-ink-faint mt-2">
              Source → target:{" "}
              <span className="mono">
                {src ? `${src.course.course_code} ${src.version.version_label}` : `record #${detail.analysis.source_record_id ?? "—"}`}
              </span>{" "}
              →{" "}
              <span className="mono">
                {tgt ? `${tgt.course.course_code} ${tgt.version.version_label}` : `record #${detail.analysis.target_record_id ?? "—"}`}
              </span>{" "}
              · Semantic method: <span className="mono">{detail.analysis.active_semantic_method ?? "—"}</span>
            </p>
          </Card>

          {/* A2. Curriculum-aware candidate sections */}
          <Card
            title="Curriculum-aware candidate results"
            titleExtra={
              <span className="text-xs text-ink-faint">
                Candidates are hypotheses — never equivalences or approvals
              </span>
            }
          >
            {detail.summary ? (
              <>
                <div className="grid md:grid-cols-3 gap-4 mb-4">
                  <MetricCard
                    label="Direct course candidates"
                    value={detail.summary.counts.direct_candidates}
                    note={`${detail.summary.counts.source_records_total} source · ${detail.summary.counts.target_records_total} target records (unique)`}
                  />
                  <MetricCard
                    label="Curriculum restructuring"
                    value={detail.summary.counts.restructuring_candidates}
                    note="Combined previous course group → one target course (evidence required)"
                    tone="ink"
                  />
                  <MetricCard
                    label="Needs more data"
                    value={detail.summary.counts.needs_data_pairs ?? 0}
                    note="Plausible but unproven — awaiting syllabus / outcome evidence"
                    tone="ochre"
                  />
                  <MetricCard
                    label="Rejected pairs"
                    value={detail.summary.counts.excluded_pairs ?? 0}
                    note="Considered and rejected with an explicit reason"
                    tone="ochre"
                  />
                  <MetricCard
                    label="Potential equivalences"
                    value={detail.summary.counts.potential_equivalence_pairs}
                    note={`${detail.summary.counts.potential_equivalence_source_records} source / ${detail.summary.counts.potential_equivalence_target_records} target unique records · Eq.5 qualified`}
                    tone="sage"
                  />
                  <MetricCard
                    label="Unmatched previous courses (C)"
                    value={detail.summary.counts.unmatched_source_records}
                    note="no candidate AND no evidence-pending hypothesis"
                  />
                  <MetricCard
                    label="D1 · target reqs with candidate"
                    value={detail.summary.counts.target_requirements_with_candidate_evidence ?? 0}
                    note="direct hypotheses exist — not covered, not approved"
                    tone="ochre"
                  />
                  <MetricCard
                    label="D2 · target reqs with restructuring"
                    value={detail.summary.counts.target_requirements_with_restructuring_evidence ?? 0}
                    note="split/combined relationship — faculty review mandatory"
                    tone="ink"
                  />
                  <MetricCard
                    label="D3 · target reqs without candidate"
                    value={detail.summary.counts.target_requirements_without_candidate ?? 0}
                    note="no supported source candidate — remains uncovered"
                    tone="wine"
                  />
                </div>
                <InfoNote message="A candidate is a matching hypothesis, not an equivalent course. Potential equivalence requires a qualified Eq.5 result on a verified source record. Credits and workload are compatibility signals only, and every candidate stays faculty-review-only." />
                <p className="text-xs text-ink-faint mt-2">
                  Course types come from stored import classifications (or clearly-labelled
                  title/hour inferences), not independently verified official data.
                </p>

                {(detail.summary.classification_review ?? []).length > 0 && (
                  <div className="mt-3">
                    <InfoNote
                      message={`Manual classification review required for ${detail.summary.classification_review.length} course(s): ${detail.summary.classification_review
                        .map((r) => r.code)
                        .filter(Boolean)
                        .join(", ")}. The stored classification is preserved and never overridden.`}
                    />
                  </div>
                )}

                {/* Section A — direct candidates */}
                <div className="mt-5">
                  <h3 className="text-lg font-semibold text-ink mb-1">A. Direct course candidates</h3>
                  <p className="text-xs text-ink-faint mb-2">
                    Type-compatible pairs (theory–theory, lab–lab, project–project, audit–audit…).
                  </p>
                  <CandidateTable
                    pairs={(detail.pairs ?? []).filter((p) => p.tier !== "curriculum_restructuring")}
                    emptyMessage="No type-compatible direct candidates were generated."
                  />
                </div>

                {/* Section B — curriculum restructuring */}
                <div className="mt-6">
                  <h3 className="text-lg font-semibold text-ink mb-1">B. Curriculum restructuring candidates</h3>
                  <p className="text-xs text-ink-faint mb-2">
                    Structural evidence required (combined target course + previous theory+lab group).
                    Title similarity alone never creates one. Mandatory faculty review.
                  </p>
                  <CandidateTable
                    pairs={(detail.pairs ?? []).filter((p) => p.tier === "curriculum_restructuring")}
                    emptyMessage="No evidence-supported curriculum restructuring candidates."
                    showRestructuring
                  />
                </div>

                {/* Section B2 — needs more data (not candidates) */}
                <div className="mt-6">
                  <h3 className="text-lg font-semibold text-ink mb-1">B2. Needs more data (not candidates)</h3>
                  <p className="text-xs text-ink-faint mb-2">
                    Pairs that look plausible but have no syllabus, description or learning-outcome
                    evidence yet. They are hypotheses for evidence collection — not matches.
                  </p>
                  <ExclusionTable
                    rows={detail.summary.needs_data_pairs ?? []}
                    emptyMessage="No low-confidence hypotheses outstanding."
                    reasonLabel="Why more data is needed"
                  />
                </div>

                {/* Conflicts — one-to-many / many-to-one */}
                {(detail.summary.conflicts?.many_to_one_targets ?? []).length > 0 ||
                  (detail.summary.conflicts?.one_to_many_sources ?? []).length > 0 ? (
                  <div className="mt-6">
                    <h3 className="text-lg font-semibold text-ink mb-1">Multiplicity conflicts</h3>
                    <p className="text-xs text-ink-faint mb-2">
                      A previous course claimed by several targets, or a target claimed by
                      several previous courses. A restructuring group is a legitimate
                      many-to-one relationship; anything else is treated as possible
                      accidental duplicate matching. Either way the target course and its
                      target credits are counted exactly once, no target is marked covered
                      or approved, and faculty review is mandatory.
                    </p>
                    <ul className="text-sm space-y-2">
                      {(detail.summary.conflicts?.many_to_one_targets ?? []).map((c) => (
                        <li key={`mto-${c.target_record_id}`} className="border border-line rounded-sm px-3 py-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="mono">{c.target_code}</span>
                            <span className="text-ink-soft">claimed by</span>
                            <span className="mono">{(c.source_codes ?? []).join(", ")}</span>
                            <Badge tone={c.is_restructuring ? "warn" : "danger"}>
                              {c.is_restructuring
                                ? "restructuring many-to-one"
                                : "possible duplicate matching"}
                            </Badge>
                            <Badge tone="neutral">counted once</Badge>
                            <Badge tone="neutral">faculty review required</Badge>
                          </div>
                          <p className="text-xs text-ink-faint mt-1">{c.note}</p>
                        </li>
                      ))}
                      {(detail.summary.conflicts?.one_to_many_sources ?? []).map((c) => (
                        <li key={`otm-${c.source_record_id}`} className="border border-line rounded-sm px-3 py-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="mono">{c.source_code}</span>
                            <span className="text-ink-soft">points to</span>
                            <span className="mono">{(c.target_codes ?? []).join(", ")}</span>
                            <Badge tone="warn">split coverage</Badge>
                            <Badge tone="neutral">faculty review required</Badge>
                          </div>
                          <p className="text-xs text-ink-faint mt-1">{c.note}</p>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {/* Section C — previous courses without qualified coverage */}
                <div className="mt-6">
                  <h3 className="text-lg font-semibold text-ink mb-1">
                    C. Previous courses without qualified coverage{" "}
                    <span className="text-sm font-normal text-ink-faint">
                      ({(detail.summary.unmatched_source_records ?? []).length})
                    </span>
                  </h3>
                  <p className="text-xs text-ink-faint mb-2">
                    Previous curriculum courses with <strong>no supported candidate and no
                    restructuring hypothesis</strong>. A course whose only shortfall is missing
                    syllabus / outcome evidence is shown under “B2. Needs more data” above —
                    it is not treated as an unrelated unmatched course. Advisory listing only;
                    not a backlog and not a deficiency.
                  </p>
                  <RecordList
                    records={detail.summary.unmatched_source_records ?? []}
                    emptyMessage="Every previous course has at least one candidate or evidence-pending hypothesis."
                  />
                </div>

                {/* Section D — target requirements, split D1 / D2 / D3 */}
                <div className="mt-6">
                  <h3 className="text-lg font-semibold text-ink mb-1">
                    D. Target requirements{" "}
                    <span className="text-sm font-normal text-ink-faint">
                      ({(detail.summary.uncovered_target_requirements ?? []).length} without
                      approved coverage)
                    </span>
                  </h3>
                  <p className="text-xs text-ink-faint mb-3">
                    Target courses that no source course covers today, split by what evidence
                    exists. None of the three groups implies approved coverage — every entry
                    still requires faculty review, and nothing here marks a target covered.
                  </p>

                  <TargetRequirementList
                    title="D1 · Target requirements with candidate evidence"
                    note="One or more direct candidate hypotheses exist. A candidate is a matching hypothesis, not an equivalent course — no approved coverage is implied."
                    records={detail.summary.target_requirements_d1 ?? []}
                    emptyMessage="No target requirement has a direct candidate hypothesis."
                  />
                  <TargetRequirementList
                    title="D2 · Target requirements with restructuring evidence"
                    note="A split / combined curriculum relationship exists (previous theory+lab group → one combined target). Faculty review is mandatory; the target and its credits are counted once and are never marked covered or approved."
                    records={detail.summary.target_requirements_d2 ?? []}
                    emptyMessage="No target requirement has restructuring evidence."
                  />
                  <TargetRequirementList
                    title="D3 · Target requirements without any candidate"
                    note="No supported source candidate exists — these remain uncovered target requirements."
                    records={detail.summary.target_requirements_d3 ?? []}
                    emptyMessage="Every target requirement has at least one candidate or restructuring hypothesis."
                  />
                </div>

                {/* Section E — credit-category split of the candidates */}
                <div className="mt-6">
                  <h3 className="text-lg font-semibold text-ink mb-1">E. Candidates by credit category</h3>
                  <p className="text-xs text-ink-faint mb-2">
                    The same candidates, split by the credit category of the target requirement:
                    credit-bearing courses, zero-credit audit courses and GPC / qualifying courses.
                    An audit or GPC candidate never carries transferable credit, and the three groups
                    are never merged into one figure.
                  </p>
                  <div className="grid md:grid-cols-3 gap-4 mb-4">
                    <MetricCard
                      label="Credit-bearing candidates"
                      value={detail.summary.counts.credit_bearing_candidates ?? 0}
                      note="target requirement carries credit"
                      tone="sage"
                    />
                    <MetricCard
                      label="Zero-credit audit candidates"
                      value={detail.summary.counts.zero_credit_audit_candidates ?? 0}
                      note="audit requirement — carries no credit"
                      tone="wine"
                    />
                    <MetricCard
                      label="GPC candidates"
                      value={detail.summary.counts.gpc_candidates ?? 0}
                      note="GPC / qualifying requirement — carries no credit"
                      tone="ink"
                    />
                  </div>
                  {(
                    [
                      [
                        "E1 · Credit-bearing course candidates",
                        detail.summary.credit_category_sections?.credit_bearing ?? [],
                        "Candidates whose target requirement carries credit. These are the only candidates that can contribute to transferable credit.",
                      ],
                      [
                        "E2 · Zero-credit audit course candidates",
                        detail.summary.credit_category_sections?.zero_credit_audit ?? [],
                        "Candidates whose target requirement is a zero-credit audit course. Completion may be tracked, but no credit ever transfers.",
                      ],
                      [
                        "E3 · GPC / qualifying course candidates",
                        detail.summary.credit_category_sections?.gpc ?? [],
                        "Candidates whose target requirement is a GPC / qualifying course. GPC stays GPC even at zero credits and is never reclassified as audit.",
                      ],
                    ] as [string, AnalysisPairBrief[], string][]
                  ).map(([title, rows, note]) => (
                    <div key={title} className="mb-4">
                      <h4 className="text-sm font-semibold mb-1">{title}</h4>
                      <p className="text-xs text-ink-faint mb-2">{note}</p>
                      {rows.length === 0 ? (
                        <p className="text-xs text-ink-faint">None.</p>
                      ) : (
                        <div className="overflow-x-auto">
                          <table className="data w-full text-sm">
                            <thead>
                              <tr className="text-left text-xs uppercase tracking-wider text-ink-faint border-b border-line">
                                <th className="py-1 pr-3">Source</th>
                                <th className="py-1 pr-3">Target</th>
                                <th className="py-1 pr-3">Tier</th>
                                <th className="py-1 pr-3">Eq. 5</th>
                                <th className="py-1 pr-3">Status</th>
                                <th className="py-1 pr-3">Decision</th>
                              </tr>
                            </thead>
                            <tbody>
                              {rows.map((p, i) => (
                                <tr key={p.pair_id ?? `${p.source_code}-${p.target_code}-${i}`} className="border-b border-line/50">
                                  <td className="py-1 pr-3 text-xs">
                                    <span className="mono">{p.source_code ?? "—"}</span>{" "}
                                    <span className="text-ink-soft">{p.source_title ?? ""}</span>
                                  </td>
                                  <td className="py-1 pr-3 text-xs">
                                    <span className="mono">{p.target_code ?? "—"}</span>{" "}
                                    <span className="text-ink-soft">{p.target_title ?? ""}</span>
                                  </td>
                                  <td className="py-1 pr-3 text-xs">{p.tier ?? "—"}</td>
                                  <td className="py-1 pr-3 text-xs mono">{fmtScore(p.eq5_score)}</td>
                                  <td className="py-1 pr-3 text-xs">
                                    <StatusBadge value={p.pair_status} />
                                  </td>
                                  <td className="py-1 pr-3 text-xs">
                                    <RecommendationBadge value={p.recommendation_category} />
                                    <Badge tone="warn">faculty review · not approved</Badge>
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>
                  ))}
                  {(detail.summary.credit_classification_review ?? []).length > 0 && (
                    <div className="mt-3">
                      <InfoNote
                        message={`Credit-classification review required for ${(
                          detail.summary.credit_classification_review ?? []
                        ).length} course(s): ${(detail.summary.credit_classification_review ?? [])
                          .map((r) => r.code)
                          .filter(Boolean)
                          .join(", ")}. These records are not assumed to be audit courses and are never counted in a credit total.`}
                      />
                    </div>
                  )}
                </div>

                {((detail.exclusions ?? []).length > 0 ||
                  (detail.summary.excluded_pairs ?? []).length > 0) && (
                  <div className="mt-6">
                    <Collapsible
                      title={`Rejected / non-candidate pairs (${(
                        detail.exclusions ?? []
                      ).length || (detail.summary.excluded_pairs ?? []).length})`}
                    >
                      <p className="text-xs text-ink-faint mb-2">
                        Considered and rejected as candidates (no equation evaluated, no
                        equivalence implied). Listed for transparency only.
                      </p>
                      <ExclusionTable
                        rows={
                          (detail.exclusions ?? []).length > 0
                            ? (detail.exclusions ?? [])
                            : (detail.summary.excluded_pairs ?? [])
                        }
                        emptyMessage="Nothing was rejected."
                        reasonLabel="Reason"
                      />
                    </Collapsible>
                  </div>
                )}
              </>
            ) : (
              <EmptyState message="No multi-pair summary available (legacy single-pair analysis)." />
            )}
          </Card>

          {/* B. Visual equation breakdown */}
          <div>
            <h2 className="text-xl font-semibold text-ink mb-3">Equation breakdown</h2>
            <div className="grid lg:grid-cols-2 gap-4">
              {/* Eq 1 */}
              <Card title="Workload compatibility — Eq. 1">
                {eq1 ? (
                  <div className="space-y-3">
                    <ScoreMeter value={eq1.value} status={eq1.status} label="S_work" />
                    <div className="grid grid-cols-2 gap-3">
                      <KeyValue label="Source workload (hrs)" value={fmtNum(eq1.source_workload, 0)} />
                      <KeyValue label="Target workload (hrs)" value={fmtNum(eq1.target_workload, 0)} />
                    </div>
                    <p className="text-xs text-ink-soft">{eq1.explanation}</p>
                    {eq1.workload_notes?.length > 0 && (
                      <ul className="text-xs text-ink-faint space-y-0.5 list-disc list-inside">
                        {eq1.workload_notes.map((n, i) => (
                          <li key={i}>{n}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                ) : (
                  <EmptyState message="Workload comparison not computed for this analysis." />
                )}
              </Card>

              {/* Eq 2 */}
              <Card title="Semantic similarity — Eq. 2">
                {eq2 ? (
                  <div className="space-y-3">
                    <ScoreMeter value={eq2.bounded_score} status={eq2.status} label="S_sem (bounded)" />
                    <div className="grid grid-cols-2 gap-3">
                      <KeyValue
                        label="Raw cosine"
                        value={eq2.raw_cosine != null ? eq2.raw_cosine.toFixed(4) : null}
                      />
                      <KeyValue label="Method" value={eq2.method ?? "—"} />
                    </div>
                    {eq2.model_name && <KeyValue label="Model" value={eq2.model_name} />}
                    <InfoNote message="Bounded similarity in [0,1] from the raw cosine — a similarity measure, not a probability of equivalence." />
                    <p className="text-xs text-ink-soft">{eq2.explanation}</p>
                  </div>
                ) : (
                  <EmptyState message="Semantic comparison not computed (no description texts or model unavailable)." />
                )}
              </Card>

              {/* Eq 3 + 4 coverage */}
              <Card title="Learning-outcome coverage — Eq. 3–4">
                {cov?.status === "insufficient_evidence" ? (
                  <div className="space-y-3">
                    <StatusBadge value="insufficient_evidence" />
                    <p className="text-xs text-ink-soft">{cov.explanation}</p>
                    {cov.unresolved_outcome_ids?.length ? (
                      <p className="text-xs mono text-ink-faint">
                        Unresolved target outcome ids: {cov.unresolved_outcome_ids.join(", ")}
                      </p>
                    ) : null}
                    <InfoNote message="Unresolved outcomes are neither counted as covered nor as not covered — Eq. 3 refuses to score without evidence." />
                  </div>
                ) : cov ? (
                  <div className="space-y-3">
                    <ScoreMeter value={eq3?.value} status={cov.status} label="Coverage (Eq. 3)" />
                    <ScoreMeter value={eq4?.value} label="Learning gap (Eq. 4)" color="bg-ochre" />
                    <CoverageBar segments={coverageSegments(detail.outcome_mappings)} />
                    {cov.uncovered_drivers?.length ? (
                      <p className="text-xs text-ink-soft">
                        Uncovered drivers:{" "}
                        {cov.uncovered_drivers
                          .map((d) => `T${d.target_outcome_id} (${d.coverage_status.replace(/_/g, " ")})`)
                          .join(", ")}
                      </p>
                    ) : null}
                    {cov.default_weight_notes?.length ? (
                      <ul className="text-xs text-ink-faint list-disc list-inside">
                        {cov.default_weight_notes.map((n, i) => (
                          <li key={i}>{n}</li>
                        ))}
                      </ul>
                    ) : null}
                  </div>
                ) : (
                  <EmptyState message="Coverage not computed for this analysis." />
                )}
              </Card>

              {/* Eq 5 */}
              <Card
                title="Multi-factor equivalence — Eq. 5"
                className="lg:col-span-2"
                titleExtra={
                  <span className="flex items-center gap-2">
                    <Badge>{eq5Inputs.mode === "partial" ? "partial mode" : "strict mode"}</Badge>
                    {scoreStatus && <StatusBadge value={scoreStatus} />}
                  </span>
                }
              >
                <div className="grid lg:grid-cols-2 gap-6">
                  <div>
                    <p className="text-xs font-semibold uppercase tracking-wider text-ink-soft mb-2">
                      Component scores (raw, 0–1)
                    </p>
                    <HorizontalScoreBars data={compBars} max={1} color={CHART_COLORS.wine} valueLabel="Component score" height={190} />
                    {missing.length > 0 && (
                      <div className="mt-2 flex flex-wrap items-center gap-1.5">
                        <span className="text-xs text-wine font-semibold">Excluded (missing, never zero):</span>
                        {missing.map((m) => (
                          <Badge key={m} tone="wine">
                            {EQ5_COMPONENTS.find((c) => c.key === m)?.label ?? m}
                          </Badge>
                        ))}
                      </div>
                    )}
                  </div>
                  <div>
                    <p className="text-xs font-semibold uppercase tracking-wider text-ink-soft mb-2">
                      Weights & contributions (from the scoring run)
                    </p>
                    {nAvailable === 0 ? (
                      <EmptyState message="No components were available — no weights were applied." />
                    ) : (
                      <div className="overflow-x-auto">
                      <table className="data w-full">
                        <thead>
                          <tr>
                            <th>Component</th>
                            <th>Score</th>
                            <th>Eff. weight</th>
                            <th>Contribution</th>
                          </tr>
                        </thead>
                        <tbody>
                          {EQ5_COMPONENTS.filter((c) => !missing.includes(c.key)).map((c) => (
                            <tr key={c.key}>
                              <td className="text-xs">{c.label}</td>
                              <td className="mono text-xs">{fmtScore(components[c.key])}</td>
                              <td className="mono text-xs">
                                {fmtScore(
                                  effWeightsAvail[c.weightKey] != null
                                    ? effWeightsAvail[c.weightKey]
                                    : effWeights[c.weightKey]
                                )}
                              </td>
                              <td className="mono text-xs">
                                {contributions[c.key] != null ? fmtScore(contributions[c.key]) : "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      </div>
                    )}
                    {showScore && (
                      <p className="mt-3 text-sm">
                        <span className="font-semibold">S_eq = {fmtScore(e5!.value)}</span>
                        {scoreStatus === "provisional_incomplete" && (
                          <span className="text-warn"> — provisional: computed over available components only.</span>
                        )}
                        {scoreStatus === "ok" && (
                          <span className="text-ink-soft"> — all five components available.</span>
                        )}
                      </p>
                    )}
                    <p className="text-xs text-ink-faint mt-1">{e5?.explanation}</p>
                  </div>
                </div>

                {/* Cognitive + prerequisite sub-panels */}
                <div className="grid md:grid-cols-2 gap-4 mt-5 pt-4 border-t border-rule">
                  <div>
                    <p className="text-xs font-semibold uppercase tracking-wider text-ink-soft mb-2">
                      Cognitive compatibility (Bloom levels)
                    </p>
                    {detail.equivalence?.S_cog_detail ? (
                      <div className="space-y-2">
                        <ScoreMeter value={detail.equivalence.S_cog_detail.value} status={detail.equivalence.S_cog_detail.status} label="S_cog" color="bg-ochre" />
                        <p className="text-xs text-ink-soft">{detail.equivalence.S_cog_detail.explanation}</p>
                      </div>
                    ) : (
                      <EmptyState message="Not computed." />
                    )}
                  </div>
                  <div>
                    <p className="text-xs font-semibold uppercase tracking-wider text-ink-soft mb-2">
                      Prerequisite compatibility
                    </p>
                    {detail.equivalence?.S_pre_detail ? (
                      <div className="space-y-2">
                        <ScoreMeter value={detail.equivalence.S_pre_detail.value} status={detail.equivalence.S_pre_detail.status} label="S_pre" color="bg-sage" />
                        <div className="flex flex-wrap gap-2">
                          <Badge>status: {detail.equivalence.S_pre_detail.prerequisite_status.replace(/_/g, " ")}</Badge>
                          {detail.equivalence.S_pre_detail.raw_ratio != null && (
                            <Badge tone="neutral">satisfied ratio {fmtScore(detail.equivalence.S_pre_detail.raw_ratio)}</Badge>
                          )}
                        </div>
                        {detail.equivalence.S_pre_detail.satisfied.length > 0 && (
                          <p className="text-xs text-ink-soft">
                            Satisfied: <span className="mono">{detail.equivalence.S_pre_detail.satisfied.join(", ")}</span>
                          </p>
                        )}
                        {detail.equivalence.S_pre_detail.missing.length > 0 && (
                          <p className="text-xs text-wine">
                            Missing: <span className="mono">{detail.equivalence.S_pre_detail.missing.join(", ")}</span>
                          </p>
                        )}
                        <p className="text-xs text-ink-faint">{detail.equivalence.S_pre_detail.explanation}</p>
                      </div>
                    ) : (
                      <EmptyState message="Not computed." />
                    )}
                  </div>
                </div>
              </Card>
            </div>
          </div>

          {/* C. Source vs target comparison */}
          <div>
            <h2 className="text-xl font-semibold text-ink mb-3">Source vs target comparison</h2>
            {!src && !tgt ? (
              <EmptyState message="Source/target course records could not be resolved for this analysis." />
            ) : (
              <Card>
                <div className="grid md:grid-cols-[1fr_auto_1fr] gap-4 items-stretch">
                  {[src, tgt].map((side, idx) => (
                    <div key={idx} className={`p-4 rounded-sm border ${idx === 0 ? "border-rule bg-white/60" : "border-wine/30 bg-wine/5"}`}>
                      <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-ink-faint mb-2">
                        {idx === 0 ? "Source (previous learning)" : "Target (desired credit)"}
                      </p>
                      {side ? (
                        <div className="space-y-3">
                          <div>
                            <p className="text-lg font-semibold text-ink leading-tight">
                              {side.course.course_code} — {side.course.title}
                            </p>
                            <p className="text-xs text-ink-faint">{side.course.institution}</p>
                          </div>
                          <div className="grid grid-cols-2 gap-3">
                            <KeyValue label="Version" value={side.version.version_label} />
                            <KeyValue
                              label="Credits"
                              value={
                                side.version.credits != null ? (
                                  <span className="mono">{fmtNum(side.version.credits, 1)}</span>
                                ) : null
                              }
                            />
                            <KeyValue
                              label="Workload (hrs)"
                              value={
                                side.version.total_workload_hours != null ? (
                                  <span className="mono">{fmtNum(side.version.total_workload_hours, 0)}</span>
                                ) : null
                              }
                            />
                            <KeyValue
                              label="Grade"
                              value={
                                (idx === 0 ? srcRec?.letter_grade : tgtRec?.letter_grade) ??
                                side.version.grade
                              }
                            />
                            <KeyValue label="Curriculum" value={side.version.curriculum_version} />
                            <KeyValue label="Prerequisites" value={side.version.prerequisite_status?.replace(/_/g, " ")} />
                          </div>
                          <div>
                            <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                              Learning outcomes ({side.version.outcomes?.length ?? 0})
                            </p>
                            {bloomChips(side.version.outcomes)}
                          </div>
                          {side.version.prerequisites_text && (
                            <p className="text-xs text-ink-soft">
                              <span className="font-semibold">Prereq text:</span> {side.version.prerequisites_text}
                            </p>
                          )}
                          {side.version.description && (
                            <p className="text-xs text-ink-soft leading-relaxed">{side.version.description}</p>
                          )}
                          <div className="flex items-center gap-2 pt-1 border-t border-rule">
                            <Badge tone={idx === 0 ? (srcRec?.verified ? "success" : "warn") : tgtRec?.verified ? "success" : "warn"}>
                              {idx === 0
                                ? srcRec?.verified
                                  ? "record verified"
                                  : "record unverified"
                                : tgtRec?.verified
                                  ? "record verified"
                                  : "record unverified"}
                            </Badge>
                          </div>
                        </div>
                      ) : (
                        <EmptyState message="Course version not resolved." />
                      )}
                    </div>
                  ))}
                  {/* middle delta column */}
                  <div className="hidden md:flex flex-col items-center justify-center gap-3 px-2 text-center">
                    <ArrowRight className="w-5 h-5 text-wine" />
                    <div className="space-y-2 text-xs">
                      <p className="text-ink-faint uppercase tracking-wider text-[10px]">Δ Credits</p>
                      <p className="mono font-semibold">
                        {src && tgt ? fmtNum(tgt.version.credits - src.version.credits, 1) : "—"}
                      </p>
                      <p className="text-ink-faint uppercase tracking-wider text-[10px]">Δ Workload hrs</p>
                      <p className="mono font-semibold">
                        {src && tgt ? fmtNum(tgt.version.total_workload_hours - src.version.total_workload_hours, 0) : "—"}
                      </p>
                      <p className="text-ink-faint uppercase tracking-wider text-[10px]">Δ Outcomes</p>
                      <p className="mono font-semibold">
                        {src && tgt
                          ? fmtNum((tgt.version.outcomes?.length ?? 0) - (src.version.outcomes?.length ?? 0), 0)
                          : "—"}
                      </p>
                    </div>
                  </div>
                </div>
                <p className="text-[11px] text-ink-faint mt-3">
                  Missing fields are shown as “not recorded” — never as zero. Verification status comes from the academic
                  record, not from the equations.
                </p>
              </Card>
            )}
          </div>

          {/* D. Detailed calculations (progressive disclosure) */}
          <div>
            <h2 className="text-xl font-semibold text-ink mb-3">Detailed calculations</h2>
            <div className="space-y-3">
              {eq1 && (
                <Collapsible title="Eq. 1 — Workload compatibility" meta={<StatusBadge value={eq1.status} />}>
                  <EquationBlock
                    name="Equation 1"
                    formula={eq1.formula}
                    result={`${fmtScore(eq1.value)} (status: ${eq1.status})`}
                    steps={eq1.steps}
                    explanation={`${eq1.explanation} ${eq1.credit_note || ""}`}
                  />
                </Collapsible>
              )}
              {eq2 && (
                <Collapsible title="Eq. 2 — Semantic similarity" meta={<StatusBadge value={eq2.status} />}>
                  <EquationBlock
                    name={`Equation 2 (${eq2.method ?? "no method"})`}
                    formula="S_sem = clip((cosine + 1) / 2, 0, 1)"
                    result={`raw_cosine=${eq2.raw_cosine ?? "—"} · bounded=${fmtScore(eq2.bounded_score)}`}
                    steps={eq2.steps}
                    explanation={eq2.explanation}
                  />
                </Collapsible>
              )}
              {eq3 && (
                <Collapsible title="Eq. 3 — Weighted outcome coverage" meta={<StatusBadge value={eq3.status} />}>
                  <EquationBlock
                    name="Equation 3"
                    formula={eq3.formula}
                    result={`${fmtScore(eq3.value)} (status: ${eq3.status})`}
                    steps={eq3.steps}
                    explanation={eq3.explanation}
                  />
                </Collapsible>
              )}
              {eq4 && (
                <Collapsible title="Eq. 4 — Learning gap" meta={<StatusBadge value={eq4.status} />}>
                  <EquationBlock
                    name="Equation 4"
                    formula={eq4.formula}
                    result={`${fmtScore(eq4.value)} (status: ${eq4.status})`}
                    steps={eq4.steps}
                    explanation={eq4.explanation}
                  />
                </Collapsible>
              )}
              {e5 && (
                <Collapsible title="Eq. 5 — Multi-factor equivalence" meta={<StatusBadge value={e5.status} />} defaultOpen>
                  <EquationBlock
                    name="Equation 5"
                    formula={e5.formula}
                    result={`${e5.value != null ? fmtScore(e5.value) : "no unqualified score"} (status: ${e5.status})`}
                    steps={e5.steps}
                    explanation={e5.explanation}
                  />
                </Collapsible>
              )}
              {detail.equivalence?.weight_normalization && (
                <Collapsible title="Weight normalisation" meta={<StatusBadge value={detail.equivalence.weight_normalization.status} />}>
                  <EquationBlock
                    name="Weight normalisation"
                    formula={detail.equivalence.weight_normalization.formula}
                    result={fmtScore(detail.equivalence.weight_normalization.value)}
                    steps={detail.equivalence.weight_normalization.steps}
                    explanation={detail.equivalence.weight_normalization.explanation}
                  />
                </Collapsible>
              )}
              {detail.policy && (
                <Collapsible
                  title="Policy checks"
                  meta={<StatusBadge value={detail.policy.overall_status} />}
                >
                  <div className="overflow-x-auto">
                  <table className="data w-full">
                    <thead>
                      <tr>
                        <th>Rule</th>
                        <th>Type</th>
                        <th>Mandatory</th>
                        <th>Status</th>
                        <th>Explanation</th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.policy.results.map((r) => (
                        <tr key={r.rule_code}>
                          <td className="text-xs mono">{r.rule_code}</td>
                          <td className="text-xs">{r.rule_type.replace(/_/g, " ")}</td>
                          <td className="text-xs">{r.mandatory ? "yes" : "no"}</td>
                          <td>
                            <StatusBadge value={r.status} />
                          </td>
                          <td className="text-xs">{r.explanation}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  </div>
                  {detail.policy.note && <p className="text-[11px] text-ink-faint mt-2 italic">{detail.policy.note}</p>}
                </Collapsible>
              )}
            </div>
          </div>

          {/* E. Outcome mappings preview */}
          <Card
            title="Outcome mappings (Eq. 3 inputs)"
            titleExtra={
              <Link to={`/outcomes?case_id=${detail.analysis.case_id}&analysis_id=${detail.analysis.id}`} className="text-wine text-xs hover:underline">
                Open full mapping workspace →
              </Link>
            }
          >
            {detail.outcome_mappings.length === 0 ? (
              <EmptyState message="No outcome mappings recorded for this analysis." />
            ) : (
              <div className="overflow-x-auto">
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Target outcome</th>
                      <th>Source match</th>
                      <th>Similarity</th>
                      <th>Coverage status</th>
                      <th>Covered flag</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.outcome_mappings.map((m) => (
                      <tr key={m.id}>
                        <td className="text-xs">
                          {m.target_outcome?.outcome_code ?? `T${m.target_outcome_id}`}
                          <br />
                          <span className="text-ink-faint">{m.target_outcome?.description}</span>
                        </td>
                        <td className="text-xs">
                          {m.source_outcome ? (
                            <>
                              {m.source_outcome.outcome_code}
                              <br />
                              <span className="text-ink-faint">{m.source_outcome.description}</span>
                            </>
                          ) : (
                            <span className="text-ink-faint italic">no source evidence</span>
                          )}
                        </td>
                        <td className="mono text-xs">{fmtScore(m.similarity)}</td>
                        <td>
                          <StatusBadge value={m.coverage_status} />
                        </td>
                        <td className="mono text-xs">
                          {m.covered_flag == null ? <span className="text-ochre">unresolved</span> : String(m.covered_flag)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          {/* Competency gap strip */}
          {detail.competency_gaps.length > 0 && (
            <Card
              title="Competency gaps (Eq. 6 summary)"
              titleExtra={
                <Link to={`/competencies?case_id=${detail.analysis.case_id}&analysis_id=${detail.analysis.id}`} className="text-wine text-xs hover:underline">
                  Open gap analysis →
                </Link>
              }
            >
              <div className="flex flex-wrap gap-2">
                {detail.competency_gaps.map((g) => (
                  <span key={g.id} className="inline-flex items-center gap-2 border border-rule rounded-sm px-2.5 py-1.5 bg-white/60">
                    <span className="text-xs font-semibold mono">{g.competency_code ?? `#${g.id}`}</span>
                    <StatusBadge value={g.gap_status} />
                    <span className="text-[11px] mono text-ink-faint">
                      req {fmtNum(g.required_level, 1)}
                      {g.demonstrated_level != null ? ` → dem ${fmtNum(g.demonstrated_level, 1)}` : " → dem ?"}
                    </span>
                  </span>
                ))}
              </div>
            </Card>
          )}
        </div>
      )}

      {/* Stored analyses */}
      <Card title="Stored analyses" className="mt-6">
        {analyses.length === 0 ? (
          <EmptyState
            message="No analyses yet. Select a student case above and run the pipeline to produce the first result."
            action={<Button variant="ghost" onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}>Back to run form</Button>}
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="data w-full">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Case</th>
                  <th>Policy</th>
                  <th>Recommendation</th>
                  <th>Semantic</th>
                  <th>Run at</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {[...analyses].reverse().map((a) => (
                  <tr
                    key={a.id}
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        open(a.id);
                      }
                    }}
                    className={`focus-visible:outline-2 focus-visible:outline-violet ${
                      detail?.analysis.id === a.id
                        ? "bg-ochre/10"
                        : "hover:bg-paper-deep/50 cursor-pointer"
                    }`}
                    onClick={() => open(a.id)}
                  >
                    <td className="mono text-xs">{a.id}</td>
                    <td className="mono text-xs">{cases.find((c) => c.id === a.case_id)?.case_code ?? `#${a.case_id}`}</td>
                    <td>
                      <StatusBadge value={a.policy_status} />
                    </td>
                    <td className="text-xs">{a.recommendation_category?.replace(/_/g, " ")}</td>
                    <td className="text-xs mono">{a.active_semantic_method ?? "—"}</td>
                    <td className="text-xs text-ink-faint">{fmtDate(a.created_at)}</td>
                    <td>
                      <button
                        className="text-wine text-xs hover:underline"
                        onClick={(e) => {
                          e.stopPropagation();
                          open(a.id);
                        }}
                      >
                        open
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {!detail && !loadingDetail && analyses.length === 0 && (
        <p className="text-xs text-ink-faint mt-4">
          Tip: create a student case, attach source and target academic records, then run an analysis to see the
          full result dashboard.
        </p>
      )}
    </div>
  );
}
