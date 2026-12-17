import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { PipelineDiagram, type PipelineStage } from "../components/diagrams";
import {
  Analysis,
  CompetencyGap,
  EvaluationRun,
  MarksheetProfile,
  RecoveryPlan,
  StudentCase,
  api,
} from "../lib/api";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  LoadingBlock,
  MetricCard,
  PageHeader,
  RecommendationBadge,
  StatusBadge,
  fmtDate,
  fmtNum,
  fmtScore,
} from "../components/ui";
import { CHART_COLORS, ChartCard, CountBarChart, DistributionPie } from "../components/charts";
import StudentOverview from "../components/StudentOverview";
import { useDashboardCreditMetrics } from "../hooks/useCreditMetrics";

/** Extract Eq. 5 score from the stored equivalence_json string (client parse only). */
function analysisScore(a: Analysis & { equivalence_json?: string | null }): number | null {
  const raw = (a as any).equivalence_json;
  if (!raw) return null;
  try {
    const j = JSON.parse(raw);
    const v = j?.equation5?.value;
    return typeof v === "number" && Number.isFinite(v) ? v : null;
  } catch {
    return null;
  }
}

export default function Dashboard() {
  const navigate = useNavigate();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [analyses, setAnalyses] = useState<(Analysis & { equivalence_json?: string | null })[]>([]);
  const [gaps, setGaps] = useState<CompetencyGap[]>([]);
  const [plans, setPlans] = useState<RecoveryPlan[]>([]);
  const [runs, setRuns] = useState<EvaluationRun[]>([]);
  const [ms, setMs] = useState<MarksheetProfile | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const creditStats = useDashboardCreditMetrics();

  useEffect(() => {
    // Each section loads independently: a section a role may not read (the
    // evaluation lab is administrator-only) must never blank the whole
    // dashboard for that role.
    const load = <T,>(p: Promise<T>, fallback: T): Promise<T> => p.catch(() => fallback);
    Promise.all([
      load(api.get<StudentCase[]>("/students"), []),
      load(api.get<(Analysis & { equivalence_json?: string | null })[]>("/analysis"), []),
      load(api.get<CompetencyGap[]>("/competencies/gaps"), []),
      load(api.get<RecoveryPlan[]>("/recovery/plans"), []),
      load(api.get<EvaluationRun[]>("/evaluation/runs"), []),
      load(api.get<MarksheetProfile>("/marksheet/profile"), null),
    ])
      .then(([c, a, g, p, r, m]) => {
        setCases(c);
        setAnalyses(a);
        setGaps(g);
        setPlans(p);
        setRuns(r);
        setMs(m);
      })
      .catch((e) => setErr(e.message))
      .finally(() => setLoading(false));
  }, []);

  const awaiting = analyses.filter((a) => a.status === "awaiting_review").length;
  const studentsWithGaps = new Set(gaps.filter((g) => g.gap_status === "assessed_gap").map((g) => g.case_id)).size;
  const plansPending = plans.filter((p) => p.status === "proposed").length;
  const assessedValidated = gaps.filter((g) => g.validation_status === "validated").length;
  const caseCode = (id: number) => cases.find((c) => c.id === id)?.case_code ?? `#${id}`;

  /* Latest analysis per recommendation category — pie clicks deep-link there. */
  const latestByCategory = new Map<string, Analysis>();
  for (const a of analyses) {
    const k = a.recommendation_category || "unknown";
    const cur = latestByCategory.get(k);
    if (!cur || new Date(a.created_at) > new Date(cur.created_at)) latestByCategory.set(k, a);
  }
  const recDist = Object.entries(
    analyses.reduce<Record<string, number>>((acc, a) => {
      const k = (a.recommendation_category || "unknown").replace(/_/g, " ");
      acc[k] = (acc[k] || 0) + 1;
      return acc;
    }, {})
  ).map(([name, value]) => ({ name, value }));

  const gapByStatus = Object.entries(
    gaps.reduce<Record<string, number>>((acc, g) => {
      acc[g.gap_status.replace(/_/g, " ")] = (acc[g.gap_status.replace(/_/g, " ")] || 0) + 1;
      return acc;
    }, {})
  ).map(([name, value]) => ({ name, value }));

  const priorityBars = gaps
    .filter((g) => g.priority_score != null)
    .sort((a, b) => (b.priority_score || 0) - (a.priority_score || 0))
    .slice(0, 6)
    .map((g) => ({
      name: g.competency_code || `C${g.competency_id}`,
      value: Number((g.priority_score || 0).toFixed(3)),
    }));

  const planByStatus = Object.entries(
    plans.reduce<Record<string, number>>((acc, p) => {
      acc[p.status.replace(/_/g, " ")] = (acc[p.status.replace(/_/g, " ")] || 0) + 1;
      return acc;
    }, {})
  ).map(([name, value]) => ({ name, value }));

  const runByPurpose = Object.entries(
    runs.reduce<Record<string, number>>((acc, r) => {
      acc[r.purpose.replace(/_/g, " ")] = (acc[r.purpose.replace(/_/g, " ")] || 0) + 1;
      return acc;
    }, {})
  ).map(([name, value]) => ({ name, value }));

  /* Signature funnel: the seven analysis stages of the decision pipeline,
     each with its live count from stored API data. */
  const scored = analyses.filter((a) => analysisScore(a) != null).length;
  const funnelStages: PipelineStage[] = [
    { key: "policy", label: "Policy eligibility", state: analyses.length > 0 ? "done" : "pending", to: "/policies" },
    { key: "credit", label: "Credit recognition", state: analyses.length > 0 ? "done" : "pending", count: analyses.length, to: "/analysis" },
    { key: "equivalence", label: "Academic equivalence", state: scored > 0 ? "done" : "pending", count: scored, to: "/equivalence" },
    { key: "gaps", label: "Competency gap detection", state: gaps.length > 0 ? "done" : "pending", count: gaps.length, to: "/competencies" },
    { key: "recovery", label: "Recovery planning", state: plans.length > 0 ? "done" : "pending", count: plans.length, to: "/recovery" },
    { key: "validation", label: "Competency validation", state: assessedValidated > 0 ? "done" : "pending", count: assessedValidated, to: "/competencies" },
    { key: "recommendation", label: "Academic recommendation", state: awaiting > 0 ? "current" : analyses.length > 0 ? "done" : "pending", count: awaiting, to: "/analysis" },
  ];

  const stats = [
    { label: "Student cases", value: cases.length, note: "stored cases", tone: "ink" as const, to: "/students" },
    { label: "Transfer analyses", value: analyses.length, note: "source ↔ target comparisons", tone: "wine" as const, to: "/analysis" },
    { label: "Awaiting review", value: awaiting, note: "human decision required", tone: "ochre" as const, to: "/analysis" },
    { label: "Students w/ assessed gaps", value: studentsWithGaps, note: "Eq. 6 assessed", tone: "danger" as const, to: "/competencies" },
    { label: "Recovery plans pending", value: plansPending, note: "proposed status", tone: "ochre" as const, to: "/recovery" },
    { label: "Validated competencies", value: assessedValidated, note: "post-assessment", tone: "sage" as const, to: "/competencies" },
    { label: "Evaluation runs", value: runs.length, note: "stored configurations", tone: "ink" as const, to: "/evaluation" },
  ];

  const recent = [...analyses].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime()).slice(0, 8);

  if (loading) return <LoadingBlock label="Loading dashboard…" />;

  return (
    <div>
      <PageHeader
        title="Dashboard"
        subtitle="Live statistics from the local research database. Every figure below is derived from stored API data — imported curricula and saved cases only, with no hardcoded values."
      />
      {err && (
        <div className="mb-6">
          <ErrorNote message={`Could not load data — is the backend reachable? (${err})`} />
        </div>
      )}

      {/* Stat tiles — links to the relevant workspace */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-8">
        {stats.map((s) => (
          <Link key={s.label} to={s.to} className="block group">
            <MetricCard
              label={s.label}
              value={s.value}
              note={
                <span className="group-hover:text-wine transition-colors">
                  {s.note} →
                </span>
              }
              tone={s.tone}
              className="h-full hover:shadow-md transition-shadow"
            />
          </Link>
        ))}
      </div>

      {/* Signature element: live funnel over the seven analysis stages. */}
      <div className="mb-8">
        <PipelineDiagram stages={funnelStages} ariaLabel="Decision pipeline funnel" />
      </div>

      {/* Credit statistics — course counts and credit figures are kept in
          separate categories and never summed into one total-credit number. */}
      {creditStats.data && (
        <Card
          className="mb-8"
          title="Credit statistics"
          titleExtra={
            <span className="text-[11px] text-ink-faint font-normal">
              {creditStats.data.cases} case(s) · advisory, nothing is auto-approved
            </span>
          }
        >
          <p className="text-xs text-ink-soft mb-4 max-w-4xl leading-relaxed">
            Credit-bearing courses, zero-credit audit courses and GPC / qualifying courses are
            counted separately. Audit and GPC courses carry no credit, so they never contribute to a
            credit total. Verified earned credits, potential transferable credits and
            faculty-approved credits are reported as separate figures and are never merged.
          </p>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">
            {creditStats.data.tiles.map((t) => (
              <MetricCard
                key={t.key}
                label={t.label}
                value={fmtNum(t.value, 2)}
                tone={
                  t.unit === "courses"
                    ? t.key.includes("gpc")
                      ? "ink"
                      : t.key.includes("audit")
                        ? "wine"
                        : t.key.includes("unclassified")
                          ? "ochre"
                          : "sage"
                    : t.key.includes("verified")
                      ? "sage"
                      : t.key.includes("approved")
                        ? "sage"
                        : "ink"
                }
                note={
                  <>
                    {t.definition}
                    <span className="block mt-1 text-ink-faint">
                      {t.unit === "courses" ? "count · " : "credits · "}
                      {t.key.replace(/_/g, " ")}
                    </span>
                  </>
                }
              />
            ))}
          </div>

          <p className="text-[11px] text-ink-faint">{creditStats.data.disclaimer}</p>
        </Card>
      )}

      {/* Student Academic Overview — real records only; loads independently so
          the statistics above stay available even if marksheet data fails. */}
      <div className="mb-8">
        <StudentOverview />
      </div>

      {/* Real grade cards — ingested marksheet pipeline (data, not hardcoded) */}
      {ms?.available && ms.student && ms.summary && (
        <Card
          className="mb-6"
          title={`Real grade cards — ${ms.student.name}`}
          titleExtra={
            <span className="text-[11px] text-ink-faint font-normal">
              {ms.student.case_code} · batch {ms.student.batch} · matched to {ms.student.curriculum_version_used}
            </span>
          }
        >
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3 mb-4">
            <MetricCard label="PDFs processed" value={ms.summary.pdfs_processed} tone="ink" note="grade cards" />
            <MetricCard label="Subjects extracted" value={ms.summary.subjects_extracted} tone="wine" note="semesters 1–3" />
            <MetricCard
              label="Earned credits"
              value={ms.credit_gap?.earned_credits_verified ?? 0}
              tone="sage"
              note={`curriculum ${ms.credit_gap?.curriculum_credits_sem1_3 ?? "—"} · gap ${ms.credit_gap?.gap ?? "—"}`}
            />
            <MetricCard label="Exact matches" value={ms.summary.exact_matches} tone="sage" note="code + title + credits" />
            <MetricCard
              label="Failed / incomplete"
              value={ms.summary.failed_incomplete}
              tone="danger"
              note="from printed letter grades"
            />
          </div>

          <div className="flex flex-wrap gap-2 mb-4 text-[11px]">
            <Badge tone="warn">review required: {ms.summary.possible_matches_review}</Badge>
            <Badge tone="wine">unmatched: {ms.summary.unmatched}</Badge>
            <Badge tone="neutral">insufficient data: {ms.summary.insufficient_data}</Badge>
            <Badge tone="neutral">credit mismatches: {ms.summary.credit_mismatches}</Badge>
            <Badge tone="info">records linked: {ms.summary.records_linked_to_case}</Badge>
          </div>

          {ms.semesters?.map((s) => (
            <div key={s.semester} className="mb-5">
              <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 mb-2">
                <p className="text-sm font-semibold text-ink">
                  Semester {s.semester} · {s.academic_year}
                </p>
                <Badge tone="success">Result {s.result}</Badge>
                {s.sgpa != null && <span className="text-[11px] text-ink-soft mono">SGPA {s.sgpa}</span>}
                {s.percentage != null && <span className="text-[11px] text-ink-soft">{s.percentage}%</span>}
                <span className="text-[11px] text-ink-soft">
                  {s.marksheet_credit_total} credits
                  {s.curriculum_credit_total != null ? ` (curriculum ${s.curriculum_credit_total})` : ""}
                </span>
                {s.marks_full != null && s.marks_obtained != null && (
                  <span className="text-[11px] text-ink-faint">
                    marks {s.marks_obtained}/{s.marks_full}
                  </span>
                )}
                <span className="text-[11px] text-ink-faint mono">{s.source_pdf}</span>
              </div>
              <div className="overflow-x-auto">
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Code</th>
                      <th>Subject</th>
                      <th>Grade</th>
                      <th>Cr (card)</th>
                      <th>Cr (curriculum)</th>
                      <th>Match</th>
                    </tr>
                  </thead>
                  <tbody>
                    {s.subjects.map((r) => (
                      <tr key={r.code} className="hover:bg-paper-deep/50">
                        <td className="mono text-xs">{r.code}</td>
                        <td className="text-xs">{r.name}</td>
                        <td className="mono text-xs">
                          {r.letter_grade ?? "—"}
                          {r.grade_point != null ? ` (${r.grade_point})` : ""}
                        </td>
                        <td className="mono text-xs">{r.marksheet_credit ?? "—"}</td>
                        <td className="mono text-xs">{r.curriculum_credit ?? "—"}</td>
                        <td>
                          <Badge
                            tone={
                              r.classification.startsWith("Exact")
                                ? "success"
                                : r.classification.startsWith("Possible")
                                  ? "warn"
                                  : r.classification.startsWith("Failed")
                                    ? "danger"
                                    : r.classification.startsWith("Unmatched")
                                      ? "wine"
                                      : "neutral"
                            }
                          >
                            {r.classification}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {s.curriculum_subjects_without_evidence.length > 0 && (
                <p className="text-[11px] text-ink-faint mt-1">
                  Curriculum subjects with no marksheet evidence:{" "}
                  {s.curriculum_subjects_without_evidence.join(", ")}
                </p>
              )}
              {s.audits_without_evidence.length > 0 && (
                <p className="text-[11px] text-ink-faint mt-1">
                  Audit components not printed on this grade card: {s.audits_without_evidence.join(", ")}
                </p>
              )}
            </div>
          ))}

          <div className="rule-line pt-3 grid md:grid-cols-2 gap-4 text-xs">
            <div>
              <p className="font-semibold uppercase tracking-wider text-[10px] text-ink-faint mb-1">
                Credit gap (semesters 1–3)
              </p>
              <p className="text-ink-soft">
                Earned {ms.credit_gap?.earned_credits_verified} of {ms.credit_gap?.curriculum_credits_sem1_3} curriculum
                credits → gap {ms.credit_gap?.gap}. {ms.credit_gap?.note}
              </p>
            </div>
            {ms.curriculum_comparison && (
              <div>
                <p className="font-semibold uppercase tracking-wider text-[10px] text-ink-faint mb-1">
                  Curriculum comparison {ms.curriculum_comparison.source_year} → {ms.curriculum_comparison.target_year}
                </p>
                <p className="text-ink-soft">
                  unchanged {ms.curriculum_comparison.counts.unchanged ?? 0} · recoded{" "}
                  {ms.curriculum_comparison.counts.recoded ?? 0} · code-reuse conflicts{" "}
                  {ms.curriculum_comparison.counts.code_reuse_conflicts ?? 0} · added{" "}
                  {ms.curriculum_comparison.counts.added ?? 0} · removed{" "}
                  {ms.curriculum_comparison.counts.removed ?? 0}.{" "}
                  {ms.curriculum_comparison.disclaimer}
                </p>
              </div>
            )}
          </div>

          <div className="mt-3 text-xs">
            <p className="font-semibold uppercase tracking-wider text-[10px] text-ink-faint mb-1">
              Academic recovery recommendations
            </p>
            <p className="text-ink-soft">{ms.recovery?.recommendation}</p>
          </div>

          {ms.limitations && ms.limitations.length > 0 && (
            <ul className="mt-3 text-[11px] text-ink-faint list-disc pl-4 space-y-0.5">
              {ms.limitations.map((l) => (
                <li key={l}>{l}</li>
              ))}
            </ul>
          )}
          <p className="text-[11px] text-wine font-semibold mt-3">
            Faculty approval remains the final authority — this view never approves credit transfer.
          </p>
        </Card>
      )}

      <div className="grid md:grid-cols-2 gap-6 mb-6">
        <ChartCard title="Recommendation distribution" subtitle="Click a slice to open the latest analysis in that category." height={260}>
          {recDist.length === 0 ? (
            <div className="h-full flex items-center justify-center">
              <EmptyState
                message="No analyses yet — run a credit-transfer analysis to populate this chart."
                action={<Button variant="ghost" onClick={() => navigate("/analysis")}>Go to analysis</Button>}
              />
            </div>
          ) : (
            <DistributionPie
              data={recDist}
              height={250}
              onSliceClick={(label) => {
                const cat = label.replace(/ /g, "_");
                const a = latestByCategory.get(cat) || latestByCategory.get("unknown");
                if (a) navigate(`/analysis?case_id=${a.case_id}&analysis_id=${a.id}`);
                else navigate("/analysis");
              }}
            />
          )}
        </ChartCard>

        <ChartCard title="Competency gap status (Eq. 6)" subtitle="Status counts from stored gap rows — unassessed is distinct from no-gap." height={260}>
          {gapByStatus.length === 0 ? (
            <div className="h-full flex items-center justify-center">
              <EmptyState
                message="No competency gaps computed yet."
                action={<Button variant="ghost" onClick={() => navigate("/competencies")}>Open gap analysis</Button>}
              />
            </div>
          ) : (
            <CountBarChart data={gapByStatus} color={CHART_COLORS.wine} height={240} yLabel="Count" xLabel="Gap status" onBarClick={() => navigate("/competencies")} />
          )}
        </ChartCard>
      </div>

      <div className="grid md:grid-cols-2 gap-6 mb-6">
        <ChartCard
          title="Top recovery priorities (Eq. 7)"
          subtitle="Highest computed P_r across cases. Unassessed competencies have no priority — they are not silently zero."
          height={240}
        >
          {priorityBars.length === 0 ? (
            <div className="h-full flex items-center justify-center">
              <EmptyState
                message="No scored priorities yet — compute gaps for a case."
                action={<Button variant="ghost" onClick={() => navigate("/competencies")}>Open competencies</Button>}
              />
            </div>
          ) : (
            <CountBarChart data={priorityBars} color={CHART_COLORS.ochre} height={220} yLabel="Priority P_r (0–1)" xLabel="Competency" onBarClick={() => navigate("/competencies")} />
          )}
        </ChartCard>

        <Card title="Recent analyses" titleExtra={<Link to="/analysis" className="text-wine text-xs hover:underline">All analyses →</Link>}>
          {recent.length === 0 ? (
            <EmptyState
              message="No analyses yet."
              action={<Button variant="ghost" onClick={() => navigate("/analysis")}>Run the first analysis</Button>}
            />
          ) : (
            <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Case</th>
                    <th>Policy</th>
                    <th>Recommendation</th>
                    <th>Score</th>
                    <th>Run at</th>
                  </tr>
                </thead>
                <tbody>
                  {recent.map((a) => (
                    <tr
                      key={a.id}
                      tabIndex={0}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          navigate(`/analysis?case_id=${a.case_id}&analysis_id=${a.id}`);
                        }
                      }}
                      className="hover:bg-paper-deep/50 cursor-pointer focus-visible:outline-2 focus-visible:outline-violet"
                      onClick={() => navigate(`/analysis?case_id=${a.case_id}&analysis_id=${a.id}`)}
                    >
                      <td className="mono text-xs">{caseCode(a.case_id)}</td>
                      <td>
                        <StatusBadge value={a.policy_status} />
                      </td>
                      <td className="text-xs">
                        <RecommendationBadge value={a.recommendation_category} />
                      </td>
                      <td className="mono text-xs font-semibold">{fmtScore(analysisScore(a))}</td>
                      <td className="text-[11px] text-ink-faint">{fmtDate(a.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>

      <div className="grid md:grid-cols-2 gap-6">
        <ChartCard title="Recovery plans by status" subtitle="Plan-level states from stored plans." height={200}>
          {planByStatus.length === 0 ? (
            <div className="h-full flex items-center justify-center">
              <EmptyState
                message="No recovery plans generated yet."
                action={<Button variant="ghost" onClick={() => navigate("/recovery")}>Open recovery plans</Button>}
              />
            </div>
          ) : (
            <CountBarChart data={planByStatus} color={CHART_COLORS.sage} height={180} yLabel="Count" xLabel="Plan status" onBarClick={() => navigate("/recovery")} />
          )}
        </ChartCard>

        <ChartCard title="Evaluation runs by purpose" subtitle="Calibration vs held-out runs stored in the lab." height={200}>
          {runByPurpose.length === 0 ? (
            <div className="h-full flex items-center justify-center">
              <EmptyState
                message="No evaluation runs yet."
                action={<Button variant="ghost" onClick={() => navigate("/evaluation")}>Open evaluation lab</Button>}
              />
            </div>
          ) : (
            <CountBarChart data={runByPurpose} color={CHART_COLORS.inkSoft} height={180} yLabel="Count" xLabel="Purpose" onBarClick={() => navigate("/evaluation")} />
          )}
        </ChartCard>
      </div>

      {!err && !loading && cases.length === 0 && (
        <Card className="mt-6">
          <EmptyState
            message="The database is empty. Add a student case (or re-run the backend seed) to begin — then record academic outcomes and run an analysis."
            action={<Button onClick={() => navigate("/students")}>Add a student case</Button>}
          />
        </Card>
      )}

      <p className="text-[11px] text-ink-faint mt-6">
        All tiles and charts aggregate stored API data only — no values are hardcoded in the frontend.
      </p>
    </div>
  );
}
