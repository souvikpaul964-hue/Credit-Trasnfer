import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, apiUrl, CaseReport, StudentCase } from "../lib/api";
import WorkflowStepper from "../components/WorkflowStepper";
import {
  Badge,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  InfoNote,
  LoadingBlock,
  MetricCard,
  PageHeader,
  ScoreMeter,
  StatusBadge,
  fmtNum,
  fmtScore,
  inputCls,
} from "../components/ui";

export default function Report() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [caseId, setCaseId] = useState(searchParams.get("case_id") || "");
  const [analysisId, setAnalysisId] = useState(searchParams.get("analysis_id") || "");
  const [report, setReport] = useState<CaseReport | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    api.get<StudentCase[]>("/students").then(setCases).catch(() => undefined);
  }, []);

  const load = useCallback(async (c: string, a: string) => {
    setErr("");
    setLoading(true);
    try {
      setReport(
        await api.get<CaseReport>(apiUrl(`/reports/case/${c}`, { analysis_id: a }))
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (caseId) load(caseId, analysisId);
  }, [caseId, analysisId, load]);

  const select = (key: "case_id" | "analysis_id", v: string) => {
    setSearchParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (v) p.set(key, v);
        else p.delete(key);
        return p;
      },
      { replace: true }
    );
    if (key === "case_id") setCaseId(v);
    else setAnalysisId(v);
  };

  const eq = report?.equations ?? [];
  const matches = report?.course_matches ?? [];
  const topics = report?.recovery_topics ?? [];
  const reentry = report?.reentry_assessment;
  const comparison = report?.curriculum_comparison;
  const creditCtx = report?.credit_context;
  const syllabus = report?.syllabus_outcome_analysis;
  const learningGaps = report?.student_learning_gaps;

  return (
    <div>
      <PageHeader
        title="End-to-End Case Report"
        subtitle="Final case-specific report for ONE student case and ONE analysis: course matches, Eq. 1–7 execution results or missing-evidence statuses, potential recovery topics and the conditional semester re-entry assessment. Decision support only — no automatic admission, credit award or progression decision."
      />
      <WorkflowStepper caseId={caseId} analysisId={analysisId} current={8} />
      {err && <ErrorNote message={err} />}

      <Card className="mb-6">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Student case">
            <select className={inputCls} value={caseId} onChange={(e) => select("case_id", e.target.value)} style={{ minWidth: 220 }}>
              <option value="">Select a case…</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Analysis">
            <input
              className={inputCls}
              value={analysisId}
              onChange={(e) => select("analysis_id", e.target.value)}
              placeholder="analysis id (optional)"
              style={{ minWidth: 160 }}
            />
          </Field>
          {report && (
            <div className="flex gap-2">
              <a className="text-xs text-wine hover:underline" href={apiUrl(`/api/reports/case/${caseId}/pdf`, { analysis_id: analysisId })} target="_blank" rel="noreferrer">PDF (internal)</a>
              <a className="text-xs text-wine hover:underline" href={apiUrl(`/api/reports/case/${caseId}/pdf`, { analysis_id: analysisId, share: "public" })} target="_blank" rel="noreferrer">PDF (public)</a>
              <a className="text-xs text-wine hover:underline" href={apiUrl(`/api/reports/case/${caseId}/csv`, { analysis_id: analysisId })} target="_blank" rel="noreferrer">CSV</a>
            </div>
          )}
        </div>
      </Card>

      {loading && <LoadingBlock label="Building case report…" />}

      {!loading && !report && <EmptyState message="Select a student case to build the end-to-end report." />}

      {!loading && report && (
        <div className="space-y-6">
          {/* Scope */}
          <Card title="Scope">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
              <MetricCard label="Case" value={report.scope.case_code} note={`case_id ${report.scope.case_id}`} />
              <MetricCard label="Analysis" value={report.scope.analysis_id ?? "—"} note="same analysis across every step" />
              <MetricCard label="Course matches" value={matches.length} note="candidate pairs, never approvals" />
              <MetricCard label="Recovery topics" value={topics.length} note="from the plan for THIS analysis" />
            </div>
            <p className="mt-3 text-xs text-ink-soft">
              {report.case.programme} · {report.case.previous_institution} → {report.case.target_institution} · interruption{" "}
              {report.case.interruption_months ?? "—"} months · status {report.case.status}
              {report.case.is_illustrative_demo ? " · ILLUSTRATIVE DEMO CASE" : ""}
            </p>
          </Card>

          {/* Student academic information (records of THIS case) */}
          <Card title="Student academic information (records of this case)">
            <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Role</th>
                    <th>Course</th>
                    <th>Institution</th>
                    <th className="text-right">Credits</th>
                    <th className="text-right">Hours</th>
                    <th>Grade (linked evidence)</th>
                    <th>Evidence state</th>
                    <th>Curriculum</th>
                    <th>Record flag</th>
                  </tr>
                </thead>
                <tbody>
                  {(report.records ?? []).length === 0 && (
                    <tr>
                      <td colSpan={9} className="text-xs italic text-ink-faint py-4">
                        No academic records are attached to this case yet.
                      </td>
                    </tr>
                  )}
                  {(report.records ?? []).map((r: any, i: number) => (
                    <tr key={i}>
                      <td className="text-xs">
                        <Badge tone={r.role === "source" ? "info" : "warn"}>{r.role}</Badge>
                      </td>
                      <td className="text-xs">
                        <span className="mono font-semibold">{r.course_code}</span>{" "}
                        <span className="text-ink-faint">{r.title}</span>
                      </td>
                      <td className="text-xs text-ink-soft">{r.institution ?? "—"}</td>
                      <td className="mono text-xs text-right">{r.credits ?? "—"}</td>
                      <td className="mono text-xs text-right">{r.workload_hours ?? "—"}</td>
                      <td className="text-xs">
                        {r.grade ? (
                          <>
                            <span className="mono font-semibold">{r.grade}</span>
                            {r.grade_point != null && (
                              <span className="text-ink-faint"> · GP {r.grade_point}</span>
                            )}
                            {r.pass_status && (
                              <span className="block text-[10px] text-ink-faint">{r.pass_status}</span>
                            )}
                          </>
                        ) : (
                          <span className="text-ink-faint">
                            {r.has_evidence ? "no grade printed" : "not recorded"}
                          </span>
                        )}
                      </td>
                      <td className="text-xs">
                        {r.has_evidence ? (
                          <>
                            <span className="block text-[10px] text-ink-soft">{r.evidence_provenance}</span>
                            <Badge tone={r.evidence_verification_state === "institution_verified" ? "success" : "warn"}>
                              {r.evidence_verification_state}
                            </Badge>
                          </>
                        ) : (
                          <span className="text-[10px] text-ink-faint italic">no linked evidence</span>
                        )}
                      </td>
                      <td className="text-xs">{r.curriculum_version ?? "—"}</td>
                      <td className="text-xs">
                        {r.verified ? <Badge tone="success">verified</Badge> : <span className="text-wine text-[10px]">unverified</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[11px] text-ink-faint mt-2">
              Grades are read only from linked marksheet evidence (provenance and state shown per record) — never inferred.
              Records without evidence show &quot;not recorded&quot;. The record flag is an operational demo flag, not
              independent university authentication; unverified records are never treated as earned credit.
            </p>
          </Card>

          {/* Research provenance */}
          {report.research_provenance && (
            <Card title="Research provenance & evidence states">
              {(() => {
                const rp = report.research_provenance;
                const rvf = rp.record_verified_flag ?? {};
                const pd = rp.prerequisite_decisions ?? {};
                const ca = rp.competency_assessments ?? {};
                const sa = rp.syllabus_authority ?? {};
                return (
                  <>
                    <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
                      <MetricCard
                        label="Evidence rows"
                        value={rp.evidence_rows ?? 0}
                        note={`institution-verified: ${rp.institution_authenticated_rows ?? 0}`}
                      />
                      <MetricCard
                        label="Records w/o evidence"
                        value={rp.records_without_evidence ?? 0}
                        note="grades never inferred for these"
                      />
                      <MetricCard
                        label="Simulated prereq decisions"
                        value={pd.simulated ?? 0}
                        tone="ochre"
                        note={`of ${pd.total ?? 0} stored decisions`}
                      />
                      <MetricCard
                        label="TEST ONLY assessments"
                        value={ca.test_only ?? 0}
                        tone="wine"
                        note={`of ${ca.total ?? 0} assessments`}
                      />
                    </div>
                    <div className="flex flex-wrap gap-2 mb-2 text-[11px] text-ink-soft">
                      <span className="mono">states: {JSON.stringify(rp.evidence_states ?? {})}</span>
                      <span className="mono">provenance: {JSON.stringify(rp.evidence_provenances ?? {})}</span>
                      <span className="mono">
                        record flags: {rvf.verified ?? 0}/{rvf.total ?? 0}
                      </span>
                      <span className="mono">
                        syllabus: linked {sa.linked_rows ?? 0} (provisional {sa.provisional_2026 ?? 0} / official {sa.official ?? 0})
                      </span>
                    </div>
                    <div className="space-y-1 text-[11px] text-ink-faint">
                      <p>{rvf.note}</p>
                      <p>{pd.note}</p>
                      <p>{ca.note}</p>
                      <p>{sa.note}</p>
                    </div>
                    <InfoNote message={rp.note ?? ""} />
                  </>
                );
              })()}
            </Card>
          )}

          {/* Curriculum comparison — Semester 1–3 structure */}
          <Card title="Curriculum comparison — source → target (full programme structure)">
            {!comparison?.available ? (
              <InfoNote message={comparison?.reason ?? "Curriculum comparison not available for this case."} />
            ) : (
              <>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <MetricCard
                    label="Source curriculum total"
                    value={comparison.totals?.source_computed_credits ?? "—"}
                    note={`full ${comparison.source?.year ?? "—"} programme — not student credits`}
                  />
                  <MetricCard
                    label="Target curriculum total"
                    value={comparison.totals?.target_computed_credits ?? "—"}
                    note={`full ${comparison.target?.year ?? "—"} programme — not student credits`}
                  />
                  <MetricCard
                    label="Credits delta"
                    value={comparison.totals?.credits_delta ?? "—"}
                    tone={Number(comparison.totals?.credits_delta) >= 0 ? "ochre" : "sage"}
                    note="target − source (structure fact, not a decision)"
                  />
                  <MetricCard
                    label="Marks scheme changed"
                    value={comparison.totals?.marks_scheme_changed ? "yes" : "no"}
                    note="declared marks scheme comparison"
                  />
                </div>
                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mt-4 mb-2">
                  This student&apos;s credits — recorded, earned and approved (kept separate from the curriculum totals above)
                </p>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <MetricCard
                    label="Recorded source credits"
                    value={creditCtx?.metrics?.source_curriculum_credits?.value ?? "—"}
                    note="credit weights of courses this student took — not earned"
                  />
                  <MetricCard
                    label="Verified earned credits"
                    value={creditCtx?.metrics?.verified_earned_credits?.value ?? "—"}
                    tone={Number(creditCtx?.metrics?.verified_earned_credits?.value) > 0 ? "sage" : "wine"}
                    note="requires verified pass evidence"
                  />
                  <MetricCard
                    label="Potential transferable"
                    value={creditCtx?.metrics?.potential_transferable_credits?.value ?? "—"}
                    note="candidate only — never approved"
                  />
                  <MetricCard
                    label="Faculty-approved transferable"
                    value={creditCtx?.metrics?.faculty_approved_transferable_credits?.value ?? "—"}
                    tone={Number(creditCtx?.metrics?.faculty_approved_transferable_credits?.value) > 0 ? "sage" : "wine"}
                    note="0 until an authorised faculty decision"
                  />
                </div>
                <p className="text-[11px] text-ink-faint mt-3">
                  {comparison.source?.title_original ?? "source"} → {comparison.target?.title_original ?? "target"} ·
                  comparison_id {comparison.comparison_id ?? "—"} {comparison.cached ? "(cached)" : "(fresh)"}
                </p>
                <InfoNote message={comparison.basis ?? "Structure comparison of the two full curricula (all semesters). It records facts — changed codes, recoded and removed courses — and never approves or denies credit."} />
                {creditCtx?.note && (
                  <InfoNote message={creditCtx.note} />
                )}
              </>
            )}
          </Card>

          {/* S3 detailed syllabus & outcome analysis */}
          <Card title="Detailed syllabus & learning-outcome analysis (Semester 3 only)">
            <div className="grid md:grid-cols-2 gap-4 mb-3">
              <div>
                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-2">
                  Previous courses (source) — linked {syllabus?.linked_source_count ?? 0}/{syllabus?.source_courses?.length ?? 0}
                </p>
                <div className="space-y-1">
                  {(syllabus?.source_courses ?? []).length === 0 && (
                    <p className="text-xs text-ink-faint italic">No source syllabus courses linked yet.</p>
                  )}
                  {(syllabus?.source_courses ?? []).map((c, i) => (
                    <div key={i} className="flex items-center gap-2 text-xs border-b border-rule/50 py-1">
                      <span className="mono font-semibold">{c.course_code}</span>
                      <span className="text-ink-faint flex-1 truncate">{c.title}</span>
                      {c.linked ? (
                        <Badge tone="success">{c.semester ? `Sem ${c.semester}` : "linked"} · {c.syllabus_outcome_count} COs</Badge>
                      ) : (
                        <span className="text-[10px] text-ink-faint italic">structure only</span>
                      )}
                    </div>
                  ))}
                </div>
              </div>
              <div>
                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-2">
                  Target courses — linked {syllabus?.linked_target_count ?? 0}/{syllabus?.target_courses?.length ?? 0}
                </p>
                <div className="space-y-1">
                  {(syllabus?.target_courses ?? []).length === 0 && (
                    <p className="text-xs text-ink-faint italic">No target syllabus courses linked yet.</p>
                  )}
                  {(syllabus?.target_courses ?? []).map((c, i) => (
                    <div key={i} className="flex items-center gap-2 text-xs border-b border-rule/50 py-1">
                      <span className="mono font-semibold">{c.course_code}</span>
                      <span className="text-ink-faint flex-1 truncate">{c.title}</span>
                      {c.linked ? (
                        <Badge tone={c.provisional ? "warn" : "success"}>
                          {c.provisional ? "PROVISIONAL" : "official"} · {c.syllabus_outcome_count} COs
                        </Badge>
                      ) : (
                        <span className="text-[10px] text-ink-faint italic">structure only</span>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            </div>
            <InfoNote message={syllabus?.note ?? "No syllabus linkage data."} />
            {syllabus?.linked_target_count ? <InfoNote message={syllabus.provisional_warning} /> : null}
          </Card>

          {/* Eq.1–7 */}
          <Card title="Equation execution results — Eq. 1 to Eq. 7">
            <InfoNote
              message={
                report.equations_scope?.note ??
                "Eq.1–Eq.5 scope and Eq.6/Eq.7 case rows are labelled per equation."
              }
            />
            <div className="overflow-x-auto mt-3">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Equation</th>
                    <th>Scope</th>
                    <th>Status</th>
                    <th className="text-right">Value</th>
                    <th>Missing-evidence reason / execution point</th>
                  </tr>
                </thead>
                <tbody>
                  {eq.map((e) => (
                    <tr key={e.equation}>
                      <td className="text-xs">
                        <span className="font-semibold">{e.label}</span>
                        <span className="block text-[10px] text-ink-faint">{e.execution_point}</span>
                      </td>
                      <td className="text-[10px] text-ink-faint">
                        {e.scope?.type === "selected_pair" ? (
                          <span className="mono font-semibold">
                            {e.scope.source_code} → {e.scope.target_code}
                          </span>
                        ) : e.scope?.type === "analysis_headline" ? (
                          <span>analysis headline</span>
                        ) : (
                          <span>case / analysis</span>
                        )}
                        {e.rows && e.rows.length > 0 && (
                          <span className="block text-ink-faint">{e.rows.length} row(s)</span>
                        )}
                      </td>
                      <td>
                        <StatusBadge value={e.status} />
                      </td>
                      <td className="text-right mono text-xs">
                        {e.value != null ? fmtScore(e.value) : "—"}
                        {e.severity != null && (
                          <span className="block text-[10px] text-ink-faint">
                            severity {fmtScore(e.severity)}
                          </span>
                        )}
                      </td>
                      <td className="text-xs text-ink-soft">
                        {e.reason ? (
                          <span className="text-wine">{e.reason}</span>
                        ) : (
                          <span className="text-ink-faint">computed from stored evidence</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>

          {/* Course matches */}
          <Card title="Course matches (candidates — not equivalences, not approvals)">
            <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Source → target</th>
                    <th>Tier</th>
                    <th>Eq. 1</th>
                    <th>Eq. 2</th>
                    <th>Eq. 3</th>
                    <th>Eq. 5</th>
                    <th>Pair status</th>
                    <th>AI recommendation</th>
                  </tr>
                </thead>
                <tbody>
                  {matches.length === 0 && (
                    <tr>
                      <td colSpan={8} className="text-xs italic text-ink-faint py-4">
                        No candidate pairs for this case yet — run the Credit Transfer Analysis first.
                      </td>
                    </tr>
                  )}
                  {matches.map((m) => (
                    <tr key={m.pair_id}>
                      <td className="text-xs">
                        <span className="mono font-semibold">{m.source_code} → {m.target_code}</span>
                        <span className="block text-[10px] text-ink-faint">
                          {m.source_title} → {m.target_title}
                        </span>
                        <span className="block text-[10px] text-ink-faint">
                          mappings {m.outcome_mappings.total} (covered {m.outcome_mappings.covered} / not {m.outcome_mappings.not_covered} / unresolved {m.outcome_mappings.unresolved}) · reviewer decisions {m.outcome_mappings.reviewer_decisions}
                        </span>
                      </td>
                      <td><Badge tone="neutral">{m.tier.replace(/_/g, " ")}</Badge></td>
                      <td className="mono text-xs">{m.eq1.value != null ? fmtScore(m.eq1.value) : <span className="text-wine">{m.eq1.status}</span>}</td>
                      <td className="mono text-xs">{m.eq2.value != null ? fmtScore(m.eq2.value) : <span className="text-wine">{m.eq2.status}</span>}</td>
                      <td className="mono text-xs">{m.eq3.value != null ? fmtScore(m.eq3.value) : <span className="text-wine">{m.eq3.status}</span>}</td>
                      <td className="mono text-xs">{m.eq5.value != null ? fmtScore(m.eq5.value) : <span className="text-wine">{m.eq5.status}</span>}</td>
                      <td><StatusBadge value={m.pair_status} /></td>
                      <td>
                        <Badge tone="ochre">{m.recommendation_category?.replace(/_/g, " ")}</Badge>
                        {m.insufficient_reason && (
                          <span className="block text-[10px] text-wine mt-1">{m.insufficient_reason}</span>
                        )}
                        {m.auto_approved ? (
                          <span className="block text-[10px] text-wine font-semibold mt-1">AUTO-APPROVED — must never happen</span>
                        ) : (
                          <span className="block text-[10px] text-ink-faint mt-1">requires faculty review; auto_approved=false</span>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Card>

          {/* Potential learning gaps (student-specific, advisory) */}
          <Card title="Potential learning gaps (student-specific, advisory)">
            {!learningGaps?.available ? (
              <InfoNote message={learningGaps?.reason ?? "Learning-gap analysis not available for this case."} />
            ) : (
              <>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
                  <MetricCard
                    label="Matching hypotheses"
                    value={learningGaps.summary?.potentially_equivalent ?? 0}
                    tone="ochre"
                    note="source courses with an advisory mapping — not equivalences, not credits"
                  />
                  <MetricCard
                    label="Insufficient evidence"
                    value={learningGaps.summary?.insufficient_evidence ?? 0}
                    tone="wine"
                    note="no verified pass evidence"
                  />
                  <MetricCard
                    label="New target requirements"
                    value={learningGaps.summary?.new_target_requirements ?? 0}
                    note="target-only courses (candidates)"
                  />
                  <MetricCard
                    label="Failed / incomplete"
                    value={learningGaps.summary?.failed_incomplete ?? 0}
                    tone="danger"
                    note="recorded non-pass results"
                  />
                </div>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
                  <MetricCard
                    label="Evidence-supported pairs"
                    value={matches.filter((m) => m.pair_status === "evidence_supported").length}
                    tone="sage"
                    note="Eq.5 ok — analytical candidates; faculty must confirm"
                  />
                  <MetricCard
                    label="Potential transferable (credits)"
                    value={creditCtx?.metrics?.potential_transferable_credits?.value ?? "—"}
                    note="could transfer — never approved"
                  />
                  <MetricCard
                    label="Faculty-approved transferable"
                    value={creditCtx?.metrics?.faculty_approved_transferable_credits?.value ?? "—"}
                    tone="wine"
                    note="0 until an authorised faculty decision"
                  />
                  <MetricCard
                    label="Course matches"
                    value={matches.length}
                    note="candidate pairs, never approvals"
                  />
                </div>
                <InfoNote message="Four different figures, never summed: matching hypotheses (advisory source→target mappings), evidence-supported Eq.5 pairs (analytical candidates), potential transferable credits (could transfer — not approved) and faculty-approved transferable credits (0 until an authorised decision)." />
                <div className="flex flex-wrap gap-2 mb-2 mt-3">
                  <Badge tone={learningGaps.faculty_approval_required ? "warn" : "neutral"}>
                    faculty approval required: {String(learningGaps.faculty_approval_required)}
                  </Badge>
                  <Badge tone={learningGaps.auto_approved ? "wine" : "success"}>
                    auto-approved: {String(learningGaps.auto_approved)}
                  </Badge>
                  <span className="mono text-[10px] text-ink-faint">
                    earned credits (pass evidence): {learningGaps.summary?.earned_credits_pass_evidence ?? 0}
                  </span>
                </div>
                {learningGaps.disclaimer && <InfoNote message={learningGaps.disclaimer} />}
              </>
            )}
          </Card>

          {/* Recovery topics */}
          <Card title="Potential recovery topics (Eq. 6 gap → Eq. 7 priority)">
            {topics.length === 0 ? (
              <EmptyState message="No recovery topics yet: competency gaps must first be assessed with validated assessments (Eq. 6) before a plan can prioritise topics (Eq. 7). No topic is invented." />
            ) : (
              <div className="overflow-x-auto">
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Topic / activity</th>
                      <th>Competency</th>
                      <th>Gap status</th>
                      <th className="text-right">Severity</th>
                      <th className="text-right">P_r (Eq. 7)</th>
                      <th>Validation method</th>
                    </tr>
                  </thead>
                  <tbody>
                    {topics.map((t) => (
                      <tr key={t.item_id}>
                        <td className="text-xs">
                          <span className="font-semibold">{t.title}</span>
                          <span className="block text-[10px] text-ink-faint">{t.rationale}</span>
                        </td>
                        <td className="mono text-xs">{t.competency_code || t.competency || "—"}</td>
                        <td><StatusBadge value={t.gap_status ?? "no_gap_assessed"} /></td>
                        <td className="text-right mono text-xs">{t.normalized_severity != null ? fmtScore(t.normalized_severity) : "—"}</td>
                        <td className="text-right mono text-xs">{t.priority_score != null ? fmtScore(t.priority_score) : "blocked"}</td>
                        <td className="text-xs text-ink-soft">{t.validation_method || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          {/* Re-entry */}
          <Card title="Conditional semester re-entry assessment">
            <div className="flex flex-wrap items-center gap-2 mb-3">
              <StatusBadge value={reentry?.status ?? "unknown"} />
              <span className="text-xs text-ink-soft">
                {reentry?.conditions_met ?? 0} / {reentry?.conditions_total ?? 0} evidenced conditions met
              </span>
              <Badge tone={Number(reentry?.institutionally_confirmed_met ?? 0) > 0 ? "success" : "wine"}>
                institutionally authenticated: {reentry?.institutionally_confirmed_met ?? 0}
              </Badge>
              <Badge tone="warn">research-demo conditions: {reentry?.research_demo_conditions ?? 0}</Badge>
            </div>
            <p className="text-sm text-ink mb-3">{reentry?.assessment}</p>
            <div className="grid md:grid-cols-2 gap-3">
              {(reentry?.conditions ?? []).map((cd) => (
                <div key={cd.id} className="border border-rule rounded-sm bg-white/60 p-3">
                  <div className="flex items-center gap-2">
                    <Badge tone={cd.met ? "sage" : "wine"}>{cd.met ? "MET" : "NOT MET"}</Badge>
                    <span className="text-xs font-semibold">{cd.label}</span>
                  </div>
                  <div className="flex items-center gap-2 mt-1">
                    <Badge
                      tone={
                        cd.basis === "institutional"
                          ? "success"
                          : cd.basis === "research_demo"
                          ? "warn"
                          : "neutral"
                      }
                    >
                      {cd.basis === "research_demo"
                        ? "research demo evidence"
                        : cd.basis === "institutional"
                        ? "institutional"
                        : "computed"}
                    </Badge>
                  </div>
                  <p className="text-[11px] text-ink-faint mt-1 mono">{cd.evidence}</p>
                  {cd.basis_note && <p className="text-[10px] text-ink-faint mt-1">{cd.basis_note}</p>}
                </div>
              ))}
            </div>
            <div className="mt-3 text-xs text-ink-soft">
              <KeyValueRow k="Verified earned credits" v={reentry?.academic_position?.verified_earned_credits} />
              <KeyValueRow k="Potential transferable (candidate only)" v={reentry?.academic_position?.potential_transferable_credits} />
              <KeyValueRow k="Faculty approved transferable" v={reentry?.academic_position?.faculty_approved_transferable_credits} />
              <KeyValueRow k="Target credits in evaluated Semesters 1–3" v={reentry?.academic_position?.target_requirement_credits} />
              <KeyValueRow k="Remaining — confirmed (approved only; evaluated Semesters 1–3)" v={reentry?.academic_position?.target_credits_still_required_confirmed} />
              <KeyValueRow k="Remaining — projected IF potential approved (evaluated Semesters 1–3)" v={reentry?.academic_position?.target_credits_still_required_if_potential_approved} />
            </div>
            <InfoNote message={reentry?.disclaimer ?? ""} />
          </Card>

          <div className="flex flex-wrap gap-2">
            <a className="text-xs text-wine hover:underline" href={`/outcomes?case_id=${caseId}&analysis_id=${analysisId}`}>← Outcomes</a>
            <a className="text-xs text-wine hover:underline" href={`/equivalence?case_id=${caseId}&analysis_id=${analysisId}`}>Equivalence</a>
            <a className="text-xs text-wine hover:underline" href={`/competencies?case_id=${caseId}&analysis_id=${analysisId}`}>Competencies</a>
            <a className="text-xs text-wine hover:underline" href={`/recovery?case_id=${caseId}&analysis_id=${analysisId}`}>Recovery</a>
          </div>
        </div>
      )}
    </div>
  );
}

function KeyValueRow({ k, v }: { k: string; v: any }) {
  return (
    <p className="flex justify-between border-b border-rule/50 py-1">
      <span>{k}</span>
      <span className="mono">{v != null ? fmtNum(v, 1) : "—"}</span>
    </p>
  );
}
