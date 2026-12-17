import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AcademicRecordRow, Analysis, AnalysisDetail, Competency, CompetencyGap, CompetencyRequirement, GraphDependencies, StudentCase, api, competenciesApi } from "../lib/api";
import WorkflowStepper from "../components/WorkflowStepper";
import {
  Badge,
  Button,
  Card,
  Collapsible,
  EmptyState,
  EquationBlock,
  ErrorNote,
  Field,
  InfoNote,
  LoadingBlock,
  MetricCard,
  PageHeader,
  ScoreMeter,
  StatusBadge,
  SuccessNote,
  fmtNum,
  fmtScore,
  inputCls,
} from "../components/ui";
import { CHART_COLORS, ChartCard, GroupedBarChart } from "../components/charts";

/* Strict numeric form parse. Number("") and Number(" ") both evaluate to 0 —
 * that silent fallback once serialized an incorrect demonstrated_proficiency
 * of 0 while the field appeared filled. Invalid input must fail loudly and
 * never reach the request body. */
const parseFormNumber = (raw: string | null | undefined): { ok: boolean; value: number } => {
  const trimmed = (raw ?? "").trim();
  if (trimmed === "") return { ok: false, value: NaN };
  const n = Number(trimmed);
  return { ok: Number.isFinite(n), value: n };
};

export default function Competencies() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [competencies, setCompetencies] = useState<Competency[]>([]);
  const [gaps, setGaps] = useState<CompetencyGap[]>([]);
  const [caseId, setCaseId] = useState(searchParams.get("case_id") || "");
  const [analysisId, setAnalysisId] = useState(searchParams.get("analysis_id") || "");
  const [analyses, setAnalyses] = useState<Analysis[]>([]);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [assessment, setAssessment] = useState({
    competency_id: "",
    assessment_type: "practical",
    demonstrated_proficiency: "",
    reviewer: "",
    evidence_notes: "",
    // Phase 7: faculty record the actual outcome — never hardcoded sufficient.
    validation_outcome: "sufficient",
  });
  const [detail, setDetail] = useState<AnalysisDetail | null>(null);
  const [records, setRecords] = useState<AcademicRecordRow[]>([]);
  const [newComp, setNewComp] = useState({ code: "", name: "", description: "", subject_area: "", scale_max: "4", is_illustrative_demo: false });
  const [requirements, setRequirements] = useState<CompetencyRequirement[]>([]);
  const [req, setReq] = useState({ competency_id: "", course_version_id: "", required_level: "", criticality: "3", urgency: "3" });
  // Phase 5: competency knowledge-graph dependency inspector
  const [graphTargetId, setGraphTargetId] = useState("");
  const [graphDeps, setGraphDeps] = useState<GraphDependencies | null>(null);
  const [graphErr, setGraphErr] = useState("");

  useEffect(() => {
    api.get<StudentCase[]>("/students").then(setCases).catch(() => undefined);
    api.get<Analysis[]>("/analysis").then(setAnalyses).catch(() => undefined);
    api.get<Competency[]>("/competencies").then(setCompetencies).catch(() => undefined);
    api.get<CompetencyRequirement[]>("/competencies/requirements").then(setRequirements).catch(() => undefined);
    setLoading(true);
    api
      .get<CompetencyGap[]>("/competencies/gaps")
      .then(setGaps)
      .catch((e) => setErr(e.message))
      .finally(() => setLoading(false));
  }, []);

  /* Target-course options for requirement entry come from the SELECTED
   * analysis's pairs (same case scope) joined with the case's records. */
  useEffect(() => {
    if (analysisId) {
      api
        .get<AnalysisDetail>(`/analysis/${analysisId}/detail`)
        .then(setDetail)
        .catch(() => setDetail(null));
    } else {
      setDetail(null);
    }
  }, [analysisId]);

  useEffect(() => {
    if (caseId) {
      api
        .get<AcademicRecordRow[]>(`/records?case_id=${caseId}`)
        .then(setRecords)
        .catch(() => setRecords([]));
    } else {
      setRecords([]);
    }
  }, [caseId]);

  const targetOptions = useMemo(() => {
    if (!detail?.pairs || records.length === 0) return [];
    const recById = new Map(records.map((r) => [r.id, r]));
    const seen = new Set<number>();
    const out: { courseVersionId: number; code: string | null; title: string | null }[] = [];
    for (const p of detail.pairs) {
      if (!p.target_record_id || seen.has(p.target_record_id)) continue;
      const rec = recById.get(p.target_record_id);
      if (!rec) continue;
      seen.add(p.target_record_id);
      out.push({ courseVersionId: rec.course_version_id, code: p.target_code, title: p.target_title });
    }
    return out;
  }, [detail, records]);

  useEffect(() => {
    if (!graphTargetId) { setGraphDeps(null); return; }
    const qs = new URLSearchParams({ course_version_id: graphTargetId });
    if (caseId) qs.set("case_id", caseId);
    api
      .get<GraphDependencies>(`/competencies/graph/dependencies?${qs.toString()}`)
      .then((d) => { setGraphDeps(d); setGraphErr(""); })
      .catch((e) => { setGraphDeps(null); setGraphErr(e.message || "Dependency graph unavailable"); });
  }, [graphTargetId, caseId]);

  const filterGaps = gaps.filter(
    (g) =>
      (!caseId || String(g.case_id) === caseId) &&
      (!analysisId || String(g.analysis_id) === analysisId)
  );

  /* Keep case_id / analysis_id in the URL in sync with the selections so
   * navigation to other workflow pages (and back here) preserves them. */
  const syncUrl = (nextCase: string, nextAnalysis: string) => {
    setSearchParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (nextCase) p.set("case_id", nextCase);
        else p.delete("case_id");
        if (nextAnalysis) p.set("analysis_id", nextAnalysis);
        else p.delete("analysis_id");
        return p;
      },
      { replace: true }
    );
  };

  /* An analysis must be selected as soon as its case is known: the
   * target-course dropdown, gap filtering, recompute and the navigation
   * links all depend on analysis_id. Auto-select the case's LATEST analysis
   * from the loaded list (no hardcoded ids) and repair mismatched/empty
   * URL state. */
  useEffect(() => {
    if (analyses.length === 0) return;
    if (caseId) {
      const inCase = analyses.filter((a) => String(a.case_id) === caseId);
      const valid = analysisId !== "" && inCase.some((a) => String(a.id) === analysisId);
      if (!valid) {
        const latest = inCase[inCase.length - 1];
        const next = latest ? String(latest.id) : "";
        setAnalysisId(next);
        syncUrl(caseId, next);
      }
    } else if (analysisId) {
      const owner = analyses.find((a) => String(a.id) === analysisId);
      if (owner) {
        const nextCase = String(owner.case_id);
        setCaseId(nextCase);
        syncUrl(nextCase, analysisId);
      } else {
        setAnalysisId("");
        syncUrl("", "");
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analyses, caseId, analysisId]);

  const recompute = async () => {
    if (!caseId || !analysisId) return;
    setErr("");
    setOk("");
    setBusy(true);
    try {
      await api.post("/competencies/gaps/compute", {
        case_id: Number(caseId),
        analysis_id: analysisId ? Number(analysisId) : undefined,
      });
      setGaps(await api.get<CompetencyGap[]>("/competencies/gaps"));
      setOk("Gaps recomputed from the selected analysis and assessments.");
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const submitAssessment = async () => {
    setErr("");
    setOk("");
    // Strict parse BEFORE any network call: empty/whitespace/NaN/out-of-range
    // input is rejected with an explicit error — never coerced to 0.
    const rawProf = (assessment.demonstrated_proficiency ?? "").trim();
    const prof = Number(rawProf);
    if (!caseId) {
      setErr("Select a case first. Nothing was saved.");
      return;
    }
    if (!assessment.competency_id) {
      setErr("Select a competency first. Nothing was saved.");
      return;
    }
    if (rawProf === "" || !Number.isFinite(prof) || prof < 0 || prof > scaleMax) {
      setErr(
        `Demonstrated proficiency must be a number between 0 and ${scaleMax} — received ${
          rawProf === "" ? "an empty value" : JSON.stringify(assessment.demonstrated_proficiency)
        }. Nothing was saved.`
      );
      return;
    }
    setBusy(true);
    try {
      await api.post("/competencies/assessments", {
        case_id: Number(caseId),
        competency_id: Number(assessment.competency_id),
        assessment_type: assessment.assessment_type,
        demonstrated_proficiency: prof,
        reviewer: assessment.reviewer || "faculty",
        evidence_notes: assessment.evidence_notes,
        validation_outcome: assessment.validation_outcome,
      });
      setGaps(await api.get<CompetencyGap[]>("/competencies/gaps"));
      setAssessment({ ...assessment, competency_id: "", demonstrated_proficiency: "" });
      setOk(
        "Assessment saved with the validated proficiency value. Existing gap rows (if any) were updated; gap rows for this analysis are created by “Recompute gaps” (Eq. 6/7)."
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const submitCompetency = async () => {
    setErr("");
    setOk("");
    setBusy(true);
    try {
      await api.post("/competencies", {
        code: newComp.code,
        name: newComp.name,
        description: newComp.description || null,
        subject_area: newComp.subject_area || null,
        scale_max: Number(newComp.scale_max) || 4,
        is_illustrative_demo: newComp.is_illustrative_demo,
      });
      setCompetencies(await api.get<Competency[]>("/competencies"));
      setNewComp({ code: "", name: "", description: "", subject_area: "", scale_max: "4", is_illustrative_demo: false });
      setOk("Competency registered in the competency register.");
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const submitRequirement = async () => {
    setErr("");
    setOk("");
    // Strict parse before any network call — Number("")/Number(" ") would
    // silently submit 0 for a level the user never entered.
    const level = parseFormNumber(req.required_level);
    const crit = parseFormNumber(req.criticality);
    const urg = parseFormNumber(req.urgency);
    if (!req.competency_id || !req.course_version_id) {
      setErr("Select a competency and a target course first. Nothing was saved.");
      return;
    }
    if (!level.ok || level.value < 0 || level.value > scaleMax) {
      setErr(
        `Required level must be a number between 0 and ${scaleMax} — received ${
          req.required_level.trim() === "" ? "an empty value" : JSON.stringify(req.required_level)
        }. Nothing was saved.`
      );
      return;
    }
    if (!crit.ok || crit.value < 1 || crit.value > 5 || !urg.ok || urg.value < 1 || urg.value > 5) {
      setErr("Criticality and urgency must be numbers between 1 and 5. Nothing was saved.");
      return;
    }
    setBusy(true);
    try {
      await api.post("/competencies/requirements", {
        competency_id: Number(req.competency_id),
        course_version_id: Number(req.course_version_id),
        required_level: level.value,
        criticality: crit.value,
        urgency: urg.value,
      });
      setRequirements(await api.get<CompetencyRequirement[]>("/competencies/requirements").catch(() => requirements));
      setOk(
        "Requirement recorded for the target course. Run “Recompute gaps” to evaluate Eq. 6 against this analysis — no level is inferred without an assessment."
      );
      setReq({ ...req, competency_id: "", required_level: "" });
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  /* Phase 3 lifecycle: retire/reactivate a requirement without deleting
   * it — historical gap rows keep it as provenance; retired requirements
   * produce no new Eq.6 gaps. Administrator-only server-side. */
  const toggleRequirementActive = async (r: CompetencyRequirement) => {
    setErr("");
    setOk("");
    setBusy(true);
    try {
      const next = r.is_active === false;
      await competenciesApi.patchRequirement(r.id, { is_active: next });
      setRequirements(await api.get<CompetencyRequirement[]>("/competencies/requirements").catch(() => requirements));
      setOk(
        next
          ? "Requirement reactivated — it will be included the next time gaps are recomputed."
          : "Requirement retired — it stays recorded for provenance but produces no new gaps. Affected analyses were marked stale."
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  /* Summary counts by gap_status (aggregation only). */
  const count = (s: string) => filterGaps.filter((g) => g.gap_status === s).length;
  const nAssessed = count("assessed_gap");
  const nNoGap = count("no_gap_assessed");
  const nPotential = count("potential_gap");
  const nUnassessed = filterGaps.filter((g) => g.gap_status === "unassessed" || g.gap_status === "insufficient_evidence").length;

  /* Proficiency scale — from the loaded competencies (normally 0–4). */
  const scaleMax = competencies.length > 0 ? Math.max(...competencies.map((c) => c.scale_max || 4), 4) : 4;

  /* Strict validation of the proficiency field — identical rules to the
   * submit-time guard, so the disabled state and the hint can never show a
   * value the request body would not actually carry. */
  const profParsed = parseFormNumber(assessment.demonstrated_proficiency);
  const profValid = profParsed.ok && profParsed.value >= 0 && profParsed.value <= scaleMax;
  const reqLevelParsed = parseFormNumber(req.required_level);
  const reqLevelValid = reqLevelParsed.ok && reqLevelParsed.value >= 0 && reqLevelParsed.value <= scaleMax;

  /* Required vs demonstrated — demonstrated null rows are excluded from the
   * bars (never plotted at 0) and counted as "not assessed" below. */
  const rdData = filterGaps
    .filter((g) => g.required_level != null || g.demonstrated_level != null)
    .map((g) => ({
      name: g.competency_code || `#${g.competency_id}`,
      required: Number(g.required_level),
      demonstrated: g.demonstrated_level != null ? Number(g.demonstrated_level) : null,
    }));
  const nNotAssessedOnChart = rdData.filter((d) => d.demonstrated == null).length;

  /* Severity & priority — only rows with real numeric values. */
  const sevData = filterGaps
    .filter((g) => g.normalized_severity != null || g.priority_score != null)
    .map((g) => ({
      name: g.competency_code || `#${g.competency_id}`,
      severity: g.normalized_severity != null ? Number(g.normalized_severity) : null,
      priority: g.priority_score != null ? Number(g.priority_score) : null,
    }));

  const exampleGap = filterGaps.find((g) => g.raw_gap != null) || null;

  const setCase = (v: string) => {
    setCaseId(v);
    setSearchParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (v) p.set("case_id", v);
        else p.delete("case_id");
        if (analysisId) p.set("analysis_id", analysisId);
        return p;
      },
      { replace: true }
    );
  };

  const setAnalysis = (v: string) => {
    setAnalysisId(v);
    setSearchParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (caseId) p.set("case_id", caseId);
        if (v) p.set("analysis_id", v);
        else p.delete("analysis_id");
        return p;
      },
      { replace: true }
    );
  };

  return (
    <div>
      <PageHeader
        title="Competency Gap Analysis"
        subtitle="Equation 6 distinguishes assessed gaps, no-gap results, potential gaps and unassessed competencies. Unassessed is never treated as level zero. Equation 7 priorities require valid normalised inputs."
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}
      <WorkflowStepper caseId={caseId} analysisId={analysisId} current={6} />

      <Card className="mb-6">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Filter by case">
            <select className={inputCls} value={caseId} onChange={(e) => setCase(e.target.value)} style={{ minWidth: 220 }}>
              <option value="">All cases</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Analysis (same case)" hint="Eq. 6 runs against THIS analysis's target course">
            <select className={inputCls} value={analysisId} onChange={(e) => setAnalysis(e.target.value)} style={{ minWidth: 260 }}>
              <option value="">Latest / any analysis</option>
              {analyses
                .filter((a) => !caseId || a.case_id === Number(caseId))
                .map((a) => (
                  <option key={a.id} value={a.id}>
                    #{a.id} — {cases.find((c) => c.id === a.case_id)?.case_code}
                  </option>
                ))}
            </select>
          </Field>
          <Button onClick={recompute} disabled={!caseId || !analysisId || busy}>
            {busy ? "Working…" : "Recompute gaps"}
          </Button>
          {!caseId && <span className="text-xs text-ink-faint">Select a case to recompute from its latest analysis.</span>}
          {caseId && !analysisId && (
            <span className="text-xs text-ink-faint">Select an analysis — gaps recompute from the selected case_id + analysis_id.</span>
          )}
        </div>
      </Card>
      {caseId && filterGaps.length === 0 && (
        <Card className="mb-6">
          <InfoNote message="No gap rows are stored yet for this selection. Gap rows (Eq. 6) are created only by “Recompute gaps”, which joins THIS analysis with the saved target-course requirements and validated assessments — saving an assessment alone only updates EXISTING gap rows, and demonstrated levels are NEVER inferred from grades." />
        </Card>
      )}

      {/* Summary strip */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
        <MetricCard label="Assessed gaps" value={nAssessed} tone="danger" note="Demonstrated < required (Eq. 6)." />
        <MetricCard label="No gap" value={nNoGap} tone="sage" note="Demonstrated ≥ required." />
        <MetricCard label="Potential gaps" value={nPotential} tone="ochre" note="Suspected but not yet assessed." />
        <MetricCard label="Unassessed / insufficient" value={nUnassessed} tone="wine" note="No demonstrated level — not scored." />
      </div>

      {loading && <LoadingBlock />}

      {/* Phase 5: dependency inspector (structured list + layered diagram) */}
      <Card className="mb-6" title="Academic dependencies for a target course">
        <p className="text-xs text-ink-faint italic mb-3">
          Evidence-backed paths only (configured requirements + documented prerequisites).
          An absent edge does not prove no dependency exists. This view explains relevance —
          it never creates gaps or scores.
        </p>
        <Field label="Target course (from selected analysis)">
          <select className={inputCls} value={graphTargetId} onChange={(e) => setGraphTargetId(e.target.value)} style={{ minWidth: 280 }}>
            <option value="">Choose a target course…</option>
            {targetOptions.map((t) => (
              <option key={t.courseVersionId} value={t.courseVersionId}>
                {t.code ?? "?"} — {t.title ?? ""}
              </option>
            ))}
          </select>
        </Field>
        {graphErr && <ErrorNote message={graphErr} />}
        {!graphTargetId && <p className="text-sm text-ink-faint italic mt-2">Select a case + analysis, then a target course, to inspect its competency and prerequisite dependencies.</p>}
        {graphDeps && (
          <div className="mt-4 space-y-4 text-sm">
            {graphDeps.has_cycle && (
              <InfoNote message={`Dependency cycle detected (${(graphDeps.cycles || []).length} cycle path(s)) — traversal stopped at revisited nodes; faculty review required.`} />
            )}
            {graphDeps.truncated && <InfoNote message="Traversal truncated by safety bounds — results are partial." />}
            <div>
              <p className="font-semibold text-wine">Competencies required</p>
              {(graphDeps.competencies_required || []).length === 0 ? (
                <p className="text-ink-faint italic">No configured competency requirements for this course (missing configuration stays unknown — not "none needed").</p>
              ) : (
                <ul className="list-disc ml-5 space-y-1">
                  {(graphDeps.student_evidence?.per_competency || graphDeps.competencies_required || []).map((c, i) => (
                    <li key={i}>
                      <strong>{c.competency_name || c.competency_code || `Competency ${c.competency_id}`}</strong>
                      {c.required_level != null && <> — required level {c.required_level}</>}
                      {c.authority && <> · <Badge tone={c.authority === "institution_confirmed" ? "success" : "warn"}>{c.authority.replace(/_/g, " ")}</Badge></>}
                      {c.evidence_state && <> · evidence: <Badge tone="neutral">{c.evidence_state.replace(/_/g, " ")}</Badge></>}
                      {(c.paths || []).map((p, j) => (
                        <span key={j} className="block text-[11px] text-ink-faint">path: {p.join(" → ")}</span>
                      ))}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <div>
              <p className="font-semibold text-wine">Prerequisite courses</p>
              <ul className="list-disc ml-5 space-y-1">
                {(graphDeps.direct_prerequisites || []).map((d) => (
                  <li key={`d-${d.course_version_row_id}`}>Direct: course version #{d.course_version_row_id} ({d.node?.version_label || "?"})</li>
                ))}
                {(graphDeps.indirect_prerequisites || []).map((d) => (
                  <li key={`i-${d.course_version_row_id}`}>Indirect: course version #{d.course_version_row_id} ({d.node?.version_label || "?"})</li>
                ))}
                {!(graphDeps.direct_prerequisites || []).length && !(graphDeps.indirect_prerequisites || []).length && (
                  <li className="text-ink-faint italic">No documented prerequisite edges resolved.</li>
                )}
              </ul>
            </div>
            {(graphDeps.unresolved || []).length > 0 && (
              <div>
                <p className="font-semibold text-wine">Unresolved evidence</p>
                <ul className="list-disc ml-5 text-ink-soft">
                  {(graphDeps.unresolved || []).map((u, i) => (
                    <li key={i}>{u.kind.replace(/_/g, " ")}{u.prerequisite_code ? `: ${u.prerequisite_code}` : ""}{u.reason ? ` — ${u.reason}` : ""}</li>
                  ))}
                </ul>
              </div>
            )}
            {/* Layered diagram alternative (accessible text lists above remain canonical) */}
            {graphDeps.competencies_required && graphDeps.competencies_required.length > 0 && (
              <svg viewBox="0 0 640 90" className="w-full max-w-2xl" role="img" aria-label="Dependency diagram: target course requires competencies">
                <rect x="10" y="30" width="170" height="34" rx="6" fill="#f3f4f6" stroke="#9ca3af" />
                <text x="95" y="51" textAnchor="middle" fontSize="12">Target course</text>
                {(graphDeps.competencies_required || []).slice(0, 4).map((c, i) => (
                  <g key={i}>
                    <line x1="180" y1="47" x2="260" y2={20 + i * 22} stroke="#9ca3af" />
                    <rect x="260" y={4 + i * 22} width="220" height="18" rx="5" fill="#fff7ed" stroke="#d97706" />
                    <text x="370" y={17 + i * 22} textAnchor="middle" fontSize="10">{(c.competency_name || c.competency_code || "Competency").slice(0, 34)}</text>
                  </g>
                ))}
              </svg>
            )}
          </div>
        )}
      </Card>

      {/* Required vs demonstrated */}
      <ChartCard
        title="Required vs demonstrated proficiency"
        subtitle={`Configured scale 0–${scaleMax}. Unassessed competencies are omitted from the bars — never drawn as zero.`}
        height={260}
        className="mb-6"
        titleExtra={<span className="text-xs text-ink-faint">Eq. 6 inputs · scale 0–{scaleMax}</span>}
      >
        {rdData.length === 0 ? (
          <EmptyState message="No proficiency data for the current selection. Run an analysis and compute gaps for a case." />
        ) : (
          <GroupedBarChart
            data={rdData}
            series={[
              { key: "required", name: `Required level (0–${scaleMax})`, color: CHART_COLORS.wine },
              { key: "demonstrated", name: `Demonstrated level (0–${scaleMax})`, color: CHART_COLORS.sage },
            ]}
            yDomain={[0, scaleMax]}
            yLabel={`Proficiency (0–${scaleMax})`}
            xLabel="Competency"
            height={240}
          />
        )}
        {nNotAssessedOnChart > 0 && (
          <p className="text-xs text-ochre mt-2">
            {nNotAssessedOnChart} competenc{ nNotAssessedOnChart === 1 ? "y has" : "ies have"} no demonstrated level —
            shown as “not assessed”, not zero.
          </p>
        )}
      </ChartCard>

      <div className="grid lg:grid-cols-2 gap-6">
        {/* Gaps table */}
        <Card title={`Competencies (${filterGaps.length})`} className="min-w-0">
          {filterGaps.length === 0 ? (
            <EmptyState message="No gap rows stored yet — click “Recompute gaps” above to create them from this analysis's target-course requirements and validated assessments." />
          ) : (
            <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Competency</th>
                    <th>Target course</th>
                    <th>Status</th>
                    <th>Req → Dem</th>
                    <th>Severity</th>
                    <th>C / U</th>
                    <th>Priority</th>
                    <th>Validation</th>
                  </tr>
                </thead>
                <tbody>
                  {filterGaps.map((g) => (
                    <tr key={g.id}>
                      <td className="text-xs">
                        <span className="mono font-semibold">{g.competency_code || `#${g.competency_id}`}</span>
                        <br />
                        {g.competency_name}
                        {g.competency?.subject_area && (
                          <span className="block text-[10px] text-ink-faint">{g.competency.subject_area}</span>
                        )}
                      </td>
                      <td className="text-xs">
                        <span className="mono font-semibold">{g.course_code || `cv#${g.course_version_id ?? "—"}`}</span>
                        <br />
                        {g.course_title}
                        {g.outcome_code && (
                          <span className="block text-[10px] text-ink-faint">{g.outcome_code} · {g.requirement_scope}</span>
                        )}
                        {g.syllabus_authority_class && (
                          <span className="block text-[10px] text-ochre italic">{g.syllabus_authority_class}</span>
                        )}
                      </td>
                      <td>
                        <StatusBadge value={g.gap_status} />
                      </td>
                      <td className="mono text-xs">
                        {fmtNum(g.required_level, 1)} →{" "}
                        {g.demonstrated_level != null ? (
                          fmtNum(g.demonstrated_level, 1)
                        ) : (
                          <span className="text-ochre italic">not assessed</span>
                        )}
                      </td>
                      <td className="w-24">
                        <ScoreMeter value={g.normalized_severity} height="h-1.5" color="bg-wine" showScale={false} />
                      </td>
                      <td className="mono text-xs" title="criticality / urgency (1–5)">
                        {g.criticality} / {g.urgency}
                      </td>
                      <td className="mono text-xs">{fmtScore(g.priority_score)}</td>
                      <td>
                        <StatusBadge value={g.validation_status} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {/* Evidence notes for the filtered set */}
          {filterGaps.some((g) => g.evidence_source) && (
            <div className="mt-3 space-y-1">
              {filterGaps
                .filter((g) => g.evidence_source)
                .map((g) => (
                  <p key={g.id} className="text-[11px] text-ink-faint">
                    <span className="mono">{g.competency_code || `#${g.competency_id}`}</span> evidence:{" "}
                    {g.evidence_source}
                  </p>
                ))}
            </div>
          )}
        </Card>

        <div className="space-y-6 min-w-0">
          {/* Severity & priority chart */}
          <ChartCard
            title="Gap severity & recovery priority"
            subtitle="Only computed Eq. 6/7 values are plotted — potential or unassessed rows have no severity and are omitted."
            height={220}
          >
            {sevData.length === 0 ? (
              <EmptyState message="No numeric severities — potential/unassessed rows are intentionally unscored." />
            ) : (
              <GroupedBarChart
                data={sevData}
                series={[
                  { key: "severity", name: "Normalised severity (Eq. 6)", color: CHART_COLORS.wine },
                  { key: "priority", name: "Priority P_r (Eq. 7)", color: CHART_COLORS.ochre },
                ]}
                yDomain={[0, 1]}
                yLabel="Score (0–1)"
                xLabel="Competency"
                height={200}
              />
            )}
          </ChartCard>

          {/* Assessment form */}
          <Card title="Record competency assessment">
            {!caseId ? (
              <EmptyState message="Select a case first." />
            ) : (
              <>
                <Field label="Competency" hint="Loaded from the competency register">
                  <select
                    className={inputCls}
                    value={assessment.competency_id}
                    onChange={(e) => setAssessment({ ...assessment, competency_id: e.target.value })}
                  >
                    <option value="">Select…</option>
                    {competencies.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.code} — {c.name} (scale 0–{c.scale_max})
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="Assessment type">
                  <select
                    className={inputCls}
                    value={assessment.assessment_type}
                    onChange={(e) => setAssessment({ ...assessment, assessment_type: e.target.value })}
                  >
                    <option value="theoretical">theoretical</option>
                    <option value="practical">practical</option>
                  </select>
                </Field>
                <Field
                  label="Demonstrated proficiency"
                  hint={
                    profValid
                      ? `On the configured 0–${scaleMax} scale — will submit ${profParsed.value}. Updates the demonstrated level and recalculates Eq. 6 / 7.`
                      : `On the configured 0–${scaleMax} scale. Enter a number — empty or invalid input is never submitted (no silent 0).`
                  }
                >
                  <input
                    className={inputCls}
                    type="number"
                    step="0.5"
                    min="0"
                    max={scaleMax}
                    autoComplete="off"
                    value={assessment.demonstrated_proficiency}
                    onChange={(e) => setAssessment({ ...assessment, demonstrated_proficiency: e.target.value })}
                  />
                </Field>
                <Field
                  label="Validation outcome"
                  hint="Only a faculty sufficient result demonstrates proficiency (Eq. 6). Insufficient/pending records preserve the attempt without closing the gap."
                >
                  <select
                    className={inputCls}
                    value={assessment.validation_outcome}
                    onChange={(e) => setAssessment({ ...assessment, validation_outcome: e.target.value })}
                    aria-label="Validation outcome"
                  >
                    <option value="sufficient">sufficient</option>
                    <option value="insufficient">insufficient</option>
                    <option value="pending">pending</option>
                  </select>
                </Field>
                <Field label="Reviewer">
                  <input
                    className={inputCls}
                    value={assessment.reviewer}
                    onChange={(e) => setAssessment({ ...assessment, reviewer: e.target.value })}
                  />
                </Field>
                <Field label="Evidence notes">
                  <textarea
                    className={inputCls}
                    rows={2}
                    value={assessment.evidence_notes}
                    onChange={(e) => setAssessment({ ...assessment, evidence_notes: e.target.value })}
                  />
                </Field>
                <Button
                  onClick={submitAssessment}
                  disabled={!caseId || !assessment.competency_id || !profValid || busy}
                >
                  {busy ? "Saving…" : "Save assessment & recalc"}
                </Button>
                <div className="mt-2">
                  <InfoNote message="Completing a bridge activity alone is not proof of competence — an assessment record with evidence is required before a validation status can change." />
                </div>
              </>
            )}
          </Card>

          {/* Competency + requirement entry — the missing Eq. 6 input step */}
          <Card title="Add competency & target-course requirement (Eq. 6 inputs)">
            {!caseId ? (
              <EmptyState message="Select a case first." />
            ) : (
              <>
                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                  1 · Register a competency
                </p>
                <div className="grid grid-cols-2 gap-2">
                  <Field label="Code">
                    <input
                      className={inputCls}
                      value={newComp.code}
                      onChange={(e) => setNewComp({ ...newComp, code: e.target.value })}
                      placeholder="e.g. C-DATA-01"
                    />
                  </Field>
                  <Field label="Name">
                    <input
                      className={inputCls}
                      value={newComp.name}
                      onChange={(e) => setNewComp({ ...newComp, name: e.target.value })}
                      placeholder="e.g. Data structures"
                    />
                  </Field>
                  <Field label="Subject area" hint="Leave blank if not configured — no area is assumed">
                    <input
                      className={inputCls}
                      value={newComp.subject_area}
                      onChange={(e) => setNewComp({ ...newComp, subject_area: e.target.value })}
                    />
                  </Field>
                  <Field label="Description">
                    <input
                      className={inputCls}
                      value={newComp.description}
                      onChange={(e) => setNewComp({ ...newComp, description: e.target.value })}
                    />
                  </Field>
                  <label className="flex items-center gap-2 text-sm min-h-[44px]">
                    <input
                      type="checkbox"
                      checked={newComp.is_illustrative_demo}
                      onChange={(e) => setNewComp({ ...newComp, is_illustrative_demo: e.target.checked })}
                    />
                    Illustrative/demo competency (excluded from production Eq. 6/7)
                  </label>
                  <Field label="Scale max" hint="Proficiency scale (normally 0–4)">
                    <input
                      className={inputCls}
                      type="number"
                      min={1}
                      max={10}
                      value={newComp.scale_max}
                      onChange={(e) => setNewComp({ ...newComp, scale_max: e.target.value })}
                    />
                  </Field>
                </div>
                <Button onClick={submitCompetency} disabled={!newComp.code || !newComp.name || busy}>
                  Register competency
                </Button>

                <div className="mt-4 pt-3 border-t border-rule">
                  <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                    2 · Require it on a target course of THIS analysis
                  </p>
                  {targetOptions.length === 0 ? (
                    <EmptyState
                      message={
                        !analysisId
                          ? "Select an analysis for this case — the target courses come from that analysis's pairs."
                          : !detail
                            ? "Loading the selected analysis…"
                            : (detail.pairs ?? []).length === 0
                              ? "The selected analysis has no target pairs — run the credit-transfer analysis for this case first, then recompute gaps."
                              : records.length === 0
                                ? "Loading this case's records…"
                                : "Target records for this analysis's pairs were not found among this case's records."
                      }
                    />
                  ) : (
                    <>
                      <Field label="Competency">
                        <select
                          className={inputCls}
                          value={req.competency_id}
                          onChange={(e) => setReq({ ...req, competency_id: e.target.value })}
                        >
                          <option value="">Select…</option>
                          {competencies.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.code} — {c.name}
                            </option>
                          ))}
                        </select>
                      </Field>
                      <Field label="Target course" hint="From the selected analysis's pairs (same case)">
                        <select
                          className={inputCls}
                          value={req.course_version_id}
                          onChange={(e) => setReq({ ...req, course_version_id: e.target.value })}
                        >
                          <option value="">Select…</option>
                          {targetOptions.map((t) => (
                            <option key={t.courseVersionId} value={t.courseVersionId}>
                              {t.code} — {t.title}
                            </option>
                          ))}
                        </select>
                      </Field>
                      <div className="grid grid-cols-3 gap-2">
                        <Field label="Required level" hint={`0–${scaleMax}`}>
                          <input
                            className={inputCls}
                            type="number"
                            step="0.5"
                            min={0}
                            max={scaleMax}
                            value={req.required_level}
                            onChange={(e) => setReq({ ...req, required_level: e.target.value })}
                          />
                        </Field>
                        <Field label="Criticality (1–5)">
                          <input
                            className={inputCls}
                            type="number"
                            min={1}
                            max={5}
                            value={req.criticality}
                            onChange={(e) => setReq({ ...req, criticality: e.target.value })}
                          />
                        </Field>
                        <Field label="Urgency (1–5)">
                          <input
                            className={inputCls}
                            type="number"
                            min={1}
                            max={5}
                            value={req.urgency}
                            onChange={(e) => setReq({ ...req, urgency: e.target.value })}
                          />
                        </Field>
                      </div>
                      <Button
                        onClick={submitRequirement}
                        disabled={!req.competency_id || !req.course_version_id || !reqLevelValid || busy}
                      >
                        Save requirement
                      </Button>
                      <div className="mt-2">
                        <InfoNote message="Requirements are faculty-recorded inputs to Eq. 6 — they never award or deny credit by themselves; demonstrated levels still need an evidence-backed assessment." />
                      </div>
                      <div className="mt-4 pt-3 border-t border-rule">
                        <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                          Recorded requirements
                        </p>
                        {requirements.length === 0 ? (
                          <EmptyState message="No competency requirements are recorded yet. Eq. 6/7 inputs stay unavailable until an authorized staff member records one above." />
                        ) : (
                          <ul className="space-y-1 text-sm">
                            {requirements.map((r) => {
                              const comp = competencies.find((c) => c.id === r.competency_id);
                              const target = targetOptions.find((t) => t.courseVersionId === r.course_version_id);
                              return (
                                <li key={r.id} className="border border-rule rounded-sm px-3 py-2">
                                  <span className="mono font-semibold">{comp ? comp.code : `#${r.competency_id}`}</span>
                                  {" — required level "}
                                  <span className="mono">{r.required_level}</span>
                                  {" · criticality "}
                                  <span className="mono">{r.criticality}</span>
                                  {" · urgency "}
                                  <span className="mono">{r.urgency}</span>
                                  {target ? ` · ${target.code}` : r.course_version_id ? ` · course version #${r.course_version_id}` : ""}
                                  {comp?.is_illustrative_demo && <span className="text-warning"> · illustrative</span>}
                                  {r.is_active === false && <span className="text-ochre"> · retired</span>}
                                  <button
                                    type="button"
                                    className="ml-2 min-h-[36px] px-2 text-xs font-semibold text-wine hover:underline focus-visible:outline-2 focus-visible:outline-violet"
                                    disabled={busy}
                                    onClick={() => toggleRequirementActive(r)}
                                  >
                                    {r.is_active === false ? "Reactivate" : "Retire"}
                                  </button>
                                </li>
                              );
                            })}
                          </ul>
                        )}
                      </div>
                    </>
                  )}
                </div>
              </>
            )}
          </Card>
        </div>
      </div>

      {/* Equation reference with a real example row */}
      {exampleGap && (
        <Card title="Equation reference (illustrated with a real row)" className="mt-6">
          <Collapsible title={`Eq. 6 & Eq. 7 for ${exampleGap.competency_code || `#${exampleGap.competency_id}`}`} defaultOpen>
            <EquationBlock
              name="Equation 6 — competency gap"
              formula="G_i = max(0, C_i^t − C_i^s)"
              result={`required=${fmtNum(exampleGap.required_level, 1)}, demonstrated=${
                exampleGap.demonstrated_level != null ? fmtNum(exampleGap.demonstrated_level, 1) : "not assessed"
              } → raw_gap=${exampleGap.raw_gap ?? "—"}, severity=${fmtScore(exampleGap.normalized_severity)}`}
              explanation="Raw gap preserved beside the normalised severity G/max(1, C^t) used by Equation 7. Demonstrated 0 is a real measurement; unassessed has no value at all."
            />
            <EquationBlock
              name="Equation 7 — recovery priority"
              formula="P_r = G × C × U  (C, U normalised from 1–5 via (x−1)/4)"
              result={`criticality=${exampleGap.criticality}, urgency=${exampleGap.urgency} → P_r=${
                exampleGap.priority_score != null ? exampleGap.priority_score : "blocked (missing factor)"
              }`}
              explanation="A zero factor yields zero priority (still requires human triage — the gap remains visible). Missing factors block scoring entirely; severity null blocks priority."
            />
          </Collapsible>
        </Card>
      )}

      <div className="mt-6 flex gap-4">
        <a className="text-wine text-xs hover:underline" href={`/equivalence?case_id=${caseId}&analysis_id=${analysisId}`}>
          ← Academic Equivalence (Eq. 5)
        </a>
        <a className="text-wine text-xs hover:underline" href={`/recovery?case_id=${caseId}&analysis_id=${analysisId}`}>
          Academic Recovery Plan (Eq. 7) →
        </a>
        <a className="text-wine text-xs hover:underline" href={`/report?case_id=${caseId}&analysis_id=${analysisId}`}>
          Final case report →
        </a>
      </div>
    </div>
  );
}
