import { ReactNode, useEffect, useState } from "react";
import CaseDocuments from "../components/CaseDocuments";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  AlertTriangle,
  CheckCircle2,
  FileSearch,
  GitBranch,
  GitCompare,
  History as HistoryIcon,
  PlayCircle,
  XCircle,
} from "lucide-react";
import {
  api,
  Analysis,
  AuthUser,
  CaseEvent,
  CaseSubmission,
  FacultyWorkspace,
  facultyWorkspaceApi,
  pathwayApi,
  PathwaySelection,
  publicApi,
  RecoveryTask,
  recoveryApi,
  recordsApi,
  StudentCase,
  studentsApi,
} from "../lib/api";
import {
  Badge,
  Button,
  Card,
  Collapsible,
  EmptyState,
  ErrorNote,
  Field,
  InfoNote,
  KeyValue,
  LoadingBlock,
  PageHeader,
  StatusBadge,
  SuccessNote,
  Tabs,
  fmtDate,
  fmtNum,
  fmtScore,
  inputCls,
} from "../components/ui";

/* ---------------------------------------------------------------------------
 * Faculty workspace: ONE assigned case, selected once and kept across tabs.
 * Tabs: Evidence · Course Review · Bridge Tasks · History.
 * Supported review actions live here so the reviewer never reselects the
 * case: run analysis, evidence review decisions, bridge assessments and a
 * correction request. Eq.1–7 stay behind expandable "Calculation details".
 * ------------------------------------------------------------------------- */

const TABS = [
  { key: "evidence", label: "Evidence", icon: FileSearch },
  { key: "course", label: "Course Review", icon: GitCompare },
  { key: "bridge", label: "Bridge Tasks", icon: GitBranch },
  { key: "history", label: "History", icon: HistoryIcon },
] as const;

type TabKey = (typeof TABS)[number]["key"];

const TASK_STATE: Record<
  RecoveryTask["submission_state"],
  { label: string; tone: string }
> = {
  not_submitted: { label: "Not submitted", tone: "neutral" },
  awaiting_assessment: { label: "Awaiting your assessment", tone: "warn" },
  assessed_insufficient: { label: "Needs another attempt", tone: "danger" },
  verified: { label: "Verified complete", tone: "success" },
};

function PairCalcDetails({ pair, children }: { pair: any; children?: ReactNode }) {
  const w = pair.workload;
  const sem = pair.semantic;
  const cov = pair.coverage;
  return (
    <Collapsible
      title={`Calculation details — ${pair.source_code ?? "?"} → ${pair.target_code ?? "?"}`}
      meta={<span className="text-ink-faint">Eq. 1–7 traces</span>}
    >
      <div className="space-y-3">
        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-wine">
            Eq.1 — workload
          </p>
          {w ? (
            <>
              <p className="mono text-xs mt-1">
                {fmtNum(w.source_workload, 0)} h → {fmtNum(w.target_workload, 0)} h
                {w.value != null ? ` · ratio ${fmtScore(w.value, 3)}` : ""} ·{" "}
                <StatusBadge value={w.status} />
              </p>
              {Array.isArray(w.steps) && w.steps.length > 0 && (
                <ol className="mono text-[11px] text-ink-soft list-decimal list-inside mt-1">
                  {w.steps.map((s: string, i: number) => (
                    <li key={i}>{s}</li>
                  ))}
                </ol>
              )}
              {w.explanation && (
                <p className="text-[11px] text-ink-faint mt-1 italic">{w.explanation}</p>
              )}
            </>
          ) : (
            <p className="text-xs text-ink-faint italic">No workload result stored.</p>
          )}
        </div>

        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-wine">
            Eq.5 — structural equivalence
          </p>
          <p className="mono text-xs mt-1">
            <StatusBadge value={pair.eq5_status} />
            {pair.eq5_score != null && <> · score {fmtScore(pair.eq5_score, 3)}</>}
          </p>
          {pair.eq5_missing_components?.length ? (
            <p className="text-[11px] text-ink-faint mt-1">
              Missing components: {pair.eq5_missing_components.join(", ")} — shown as-is,
              scoring rules unchanged.
            </p>
          ) : null}
          {pair.eq5_explanation && (
            <p className="text-[11px] text-ink-faint mt-1 italic">{pair.eq5_explanation}</p>
          )}
        </div>

        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-wine">
            Semantic similarity (Eq.2)
          </p>
          {sem ? (
            <p className="mono text-xs mt-1">
              {fmtScore(sem.bounded_score ?? sem.raw_cosine, 3)}
              {sem.method ? ` · ${sem.method}` : ""} · <StatusBadge value={sem.status} />
            </p>
          ) : (
            <p className="text-xs text-ink-faint italic">No semantic score stored.</p>
          )}
        </div>

        <div>
          <p className="text-[11px] font-semibold uppercase tracking-wider text-wine">
            Eq.3 / Eq.4 — coverage
          </p>
          {cov ? (
            <>
              <p className="mono text-xs mt-1">
                <StatusBadge value={cov.status} />
                {cov.scope ? <> · scope {cov.scope}</> : null}
              </p>
              {Array.isArray(cov.steps) && cov.steps.length > 0 && (
                <ol className="mono text-[11px] text-ink-soft list-decimal list-inside mt-1">
                  {cov.steps.map((s: string, i: number) => (
                    <li key={i}>{s}</li>
                  ))}
                </ol>
              )}
              {cov.explanation && (
                <p className="text-[11px] text-ink-faint mt-1 italic">{cov.explanation}</p>
              )}
            </>
          ) : (
            <p className="text-xs text-ink-faint italic">No coverage result stored.</p>
          )}
        </div>

        {children}
      </div>
    </Collapsible>
  );
}

export default function FacultyWorkspacePage({ user }: { user: AuthUser }) {
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [caseId, setCaseId] = useState("");
  const [ws, setWs] = useState<FacultyWorkspace | null>(null);
  const [events, setEvents] = useState<CaseEvent[]>([]);
  const [submissions, setSubmissions] = useState<CaseSubmission[]>([]);
  const [tasks, setTasks] = useState<RecoveryTask[]>([]);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [busy, setBusy] = useState(false);
  const [analysing, setAnalysing] = useState(false);
  const [correctionReason, setCorrectionReason] = useState("");
  const [pinVersions, setPinVersions] = useState<
    { id: number; label: string }[]
  >([]);
  const [pinSourceId, setPinSourceId] = useState("");
  const [pinTargetId, setPinTargetId] = useState("");
  const [pinBusy, setPinBusy] = useState(false);
  // Phase 6: pathway comparison for the selected case (advisory only)
  // Phase 7: faculty may select ONE candidate against the reviewed
  // fingerprint; selection binds later recovery-plan generation.
  const [pathways, setPathways] = useState<any>(null);
  const [pathwaySelections, setPathwaySelections] = useState<PathwaySelection[]>([]);
  const [pathwayMsg, setPathwayMsg] = useState("");
  const [pathwayBusy, setPathwayBusy] = useState(false);
  useEffect(() => {
    if (!caseId) { setPathways(null); setPathwaySelections([]); return; }
    api
      .get<any>(`/pathways/cases/${caseId}`)
      .then(setPathways)
      .catch(() => setPathways(null));
    pathwayApi
      .selections(Number(caseId))
      .then(setPathwaySelections)
      .catch(() => setPathwaySelections([]));
  }, [caseId, ws?.analysis?.id]);

  const selectPathway = async (pathwayId: string) => {
    if (!caseId || !pathways) return;
    setPathwayBusy(true);
    setPathwayMsg("");
    try {
      const sel = await pathwayApi.select(Number(caseId), pathwayId, pathways.fingerprint);
      setPathwaySelections((prev) => [
        sel,
        ...prev.map((s) => ({ ...s, selection_status: "superseded" })),
      ]);
      setPathwayMsg(
        `Selected ${sel.pathway_id}. Recovery plans generated from now on bind to this pathway; unselected candidates create no obligations.`
      );
    } catch (e: any) {
      setPathwayMsg(e.message || "Could not select this pathway.");
    } finally {
      setPathwayBusy(false);
    }
  };

  useEffect(() => {
    publicApi
      .programmes()
      .then((r) =>
        setPinVersions(
          r.programmes.flatMap((p) =>
            p.versions.map((v) => ({
              id: v.id,
              label: `${p.university ?? ""} · ${p.programme_name} · ${v.title}`,
            })),
          ),
        ),
      )
      .catch(() => setPinVersions([]));
  }, []);
  const selectedCase = cases.find((c) => String(c.id) === caseId) ?? null;
  useEffect(() => {
    if (selectedCase) {
      setPinSourceId(
        selectedCase.source_curriculum_version_id
          ? String(selectedCase.source_curriculum_version_id)
          : "",
      );
      setPinTargetId(
        selectedCase.target_curriculum_version_id
          ? String(selectedCase.target_curriculum_version_id)
          : "",
      );
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [caseId]);

  const confirmPins = async () => {
    if (!caseId || !pinSourceId || !pinTargetId) return;
    setPinBusy(true);
    setErr("");
    setOk("");
    try {
      await api.put<any>(`/students/${caseId}/curriculum-pins`, {
        source_curriculum_version_id: Number(pinSourceId),
        target_curriculum_version_id: Number(pinTargetId),
        note: "Confirmed in faculty workspace",
      });
      // The pins endpoint returns the updated case (not materialization
      // counts) — report only what was actually confirmed.
      flash("Curricula confirmed and pinned. Any missing target records were materialized by the server; existing analyses were marked stale if they depended on the previous selection.");
      const fresh = await studentsApi.list(false);
      setCases(fresh);
      await load(Number(caseId));
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setPinBusy(false);
    }
  };
  const [assess, setAssess] = useState<
    Record<number, { outcome: string; explanation: string; requestResubmission: boolean; score?: number }>
  >({});
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();

  const tab = (params.get("tab") as TabKey) || "evidence";
  const setTab = (t: TabKey) =>
    setParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        p.set("tab", t);
        return p;
      },
      { replace: true },
    );

  // The selector only offers cases this role may actually open; the server
  // enforces the same rule independently (403 on anything else).
  const visibleCases = cases.filter((c) =>
    user.role === "admin"
      ? true
      : user.role === "faculty"
        ? c.assigned_faculty_id === user.id
        : c.user_id === user.id,
  );

  useEffect(() => {
    studentsApi
      .list(false)
      .then(setCases)
      .catch((e) => setErr(e instanceof Error ? e.message : String(e)));
  }, []);

  const load = async (id: number) => {
    if (!id) return;
    setBusy(true);
    setErr("");
    try {
      setWs(await facultyWorkspaceApi.load(id));
      studentsApi.events(id).then(setEvents).catch(() => setEvents([]));
      studentsApi.submissions(id).then(setSubmissions).catch(() => setSubmissions([]));
      recoveryApi
        .caseTasks(id)
        .then((r) => setTasks(r.tasks))
        .catch(() => setTasks([]));
    } catch (e) {
      setWs(null);
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  // Deep link: /faculty-workspace?case_id=12&tab=course
  useEffect(() => {
    const c = params.get("case_id");
    if (c && Number(c) > 0) {
      setCaseId(c);
      void load(Number(c));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const flash = (msg: string) => {
    setErr("");
    setOk(msg);
  };

  /* ----- supported review actions (same case, no reselection) ------------ */
  const runAnalysis = async () => {
    if (!caseId) return;
    setAnalysing(true);
    setErr("");
    setOk("");
    try {
      const a = await api.post<Analysis>("/analysis/run", { case_id: Number(caseId) });
      flash(`Analysis #${a.id} run — policy and equation results refreshed.`);
      await load(Number(caseId));
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setAnalysing(false);
    }
  };

  const requestCorrection = async () => {
    if (!caseId || !correctionReason.trim()) return;
    setErr("");
    setOk("");
    try {
      await studentsApi.requestCorrection(Number(caseId), correctionReason.trim());
      setCorrectionReason("");
      flash("Correction requested — the student sees the request on My Applications.");
      await load(Number(caseId));
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const reviewEvidence = async (recordId: number, decision: "human_reviewed" | "rejected") => {
    setErr("");
    setOk("");
    try {
      await recordsApi.reviewEvidence(recordId, { decision });
      flash(
        decision === "human_reviewed"
          ? "Evidence marked human reviewed."
          : "Evidence marked rejected — the student can respond with a correction.",
      );
      await load(Number(caseId));
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const recordAssessment = async (submissionId: number) => {
    const a = assess[submissionId];
    if (!a || !a.explanation.trim()) return;
    setErr("");
    setOk("");
    try {
      await recoveryApi.assessSubmission(submissionId, {
        outcome: a.outcome as "sufficient" | "insufficient",
        explanation: a.explanation.trim(),
        score: a.score ?? null,
        request_resubmission: a.outcome === "insufficient" && a.requestResubmission,
      });
      setAssess((p) => ({ ...p, [submissionId]: { outcome: "sufficient", explanation: "", requestResubmission: false } }));
      flash("Assessment recorded — the student sees the feedback under My Tasks.");
      await load(Number(caseId));
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const a = ws?.analysis ?? null;
  const evRows = (ws?.evidence.rows ?? []).filter((r) => r.has_evidence);

  const header = ws ? (
    <>
      {/* ---- Case header: application status lives HERE, alone. ---- */}
      <Card title="Case & application" className="mb-6">
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <KeyValue label="Case" value={`${ws.case.case_code} — ${ws.case.name_or_alias}`} />
          <KeyValue label="Programme" value={ws.case.programme} />
          <KeyValue
            label="Application status"
            value={<StatusBadge value={ws.case.application_status} />}
          />
          <KeyValue
            label="Assigned faculty"
            value={
              ws.case.assigned_faculty
                ? ws.case.assigned_faculty.full_name || ws.case.assigned_faculty.username
                : null
            }
          />
          <KeyValue label="Previous institution" value={ws.case.previous_institution} />
          <KeyValue label="Target institution" value={ws.case.target_institution} />
          <KeyValue label="Source curriculum" value={ws.case.source_curriculum_version} />
          <KeyValue label="Target curriculum" value={ws.case.target_curriculum_version} />
        </div>
      </Card>

      {/* ---- Analysis header: status + reproducibility pins, separate. ---- */}
      <Card
        title="Analysis status (separate from the application)"
        className="mb-6"
        titleExtra={a ? <span className="text-ink-faint mono">analysis #{a.id}</span> : null}
      >
        {!a ? (
          <EmptyState message="No analysis has been run for this case yet — use “Run analysis” above; this workspace will then show its pinned policy and curriculum versions." />
        ) : (
          <div className="space-y-3">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
              <KeyValue label="Analysis status" value={<StatusBadge value={a.status} />} />
              <KeyValue label="Policy status" value={<StatusBadge value={a.policy_status} />} />
              <KeyValue label="Recommendation" value={a.recommendation_category || "—"} />
              <KeyValue label="Created" value={fmtDate(a.created_at)} />
              <KeyValue label="Pinned policy version" value={a.policy_version} />
              <KeyValue label="Source curriculum pin" value={a.source_curriculum_version} />
              <KeyValue label="Target curriculum pin" value={a.target_curriculum_version} />
              <KeyValue
                label="Evidence fingerprint"
                value={
                  a.evidence_fingerprint ? (
                    <span className="mono text-xs">{a.evidence_fingerprint}</span>
                  ) : null
                }
              />
            </div>
            {a.stale ? (
              <div className="rounded-sm border border-wine/40 bg-wine/5 px-3 py-2 text-sm">
                <span className="font-semibold text-wine">Stale result: </span>
                {a.stale_reason || "evidence changed after this analysis ran"} — publication
                (PDF/CSV) is blocked until a fresh run.
              </div>
            ) : (
              <p className="text-[11px] text-ink-faint">
                Not stale: this analysis still matches the current evidence fingerprint.
              </p>
            )}
          </div>
        )}
      </Card>
    </>
  ) : null;

  return (
    <div>
      <PageHeader
        title="Faculty Workspace"
        subtitle="One assigned case: evidence, course review, bridge tasks and history — the case stays selected across every tab. Review actions run here without reselecting the case. Decision support only; nothing here approves credit."
      />

      {err ? (
        <div className="mb-4">
          <ErrorNote message={err} />
        </div>
      ) : null}
      {ok ? (
        <div className="mb-4">
          <SuccessNote message={ok} />
        </div>
      ) : null}

      <Card title="Choose an assigned case" className="mb-6">
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-xs text-ink-soft">
            <span className="block mb-1 font-semibold uppercase tracking-wider">Case</span>
            <select
              className={`${inputCls} w-72`}
              value={caseId}
              onChange={(e) => setCaseId(e.target.value)}
            >
              <option value="">
                {visibleCases.length ? "Select a case…" : "No cases available for your role"}
              </option>
              {visibleCases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code} — {c.name_or_alias}
                  {c.assigned_faculty_id === user.id ? " (assigned to you)" : ""}
                </option>
              ))}
            </select>
          </label>
          <Button disabled={!caseId || busy} onClick={() => load(Number(caseId))}>
            {busy ? "Loading…" : "Open workspace"}
          </Button>
          {ws && (
            <span className="text-[11px] text-ink-faint pb-2">
              Case {ws.case.case_code} stays selected while you switch tabs.
            </span>
          )}
        </div>
        <p className="text-[11px] text-ink-faint mt-3">
          Access is enforced server-side:{" "}
          {user.role === "admin"
            ? "administrators may open any case."
            : user.role === "faculty"
              ? "faculty may open only cases assigned to them."
              : "students may open only their own case."}
        </p>
      </Card>

      {selectedCase && (
        <Card title="Curriculum confirmation" className="mb-6">
          <p className="text-sm text-ink-soft mb-3">
            {selectedCase.curriculum_pin_status === "proposed"
              ? "The student proposed these curricula — nothing is approved until you confirm. Analysis on a proposal is diagnostic only and cannot be approved."
              : selectedCase.curriculum_pin_status === "pinned"
                ? "Confirmed by a reviewer. Changing a selection re-pins the case, marks existing analyses stale, and materializes any missing target records."
                : selectedCase.curriculum_pin_status === "ambiguous"
                  ? "Awaiting confirmation — the stored curricula are ambiguous and cannot be trusted as-is. Select the correct previous-studies and new curricula below, then confirm."
                  : "Not yet confirmed. Select the previous-studies and new curricula, then confirm."}
          </p>
          {pinVersions.length === 0 && (
            <p className="text-sm text-danger mb-3">
              No stored curriculum versions are available to select. Import a curriculum first (Curriculum page) — selections are never invented here.
            </p>
          )}
          <div className="flex flex-wrap items-end gap-3">
            <Field label="Previous studies curriculum">
              <select
                className={`${inputCls} w-80 max-w-full`}
                value={pinSourceId}
                onChange={(e) => setPinSourceId(e.target.value)}
                aria-label="Previous studies curriculum"
              >
                <option value="">Select…</option>
                {pinVersions.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="New curriculum">
              <select
                className={`${inputCls} w-80 max-w-full`}
                value={pinTargetId}
                onChange={(e) => setPinTargetId(e.target.value)}
                aria-label="New curriculum"
              >
                <option value="">Select…</option>
                {pinVersions.map((v) => (
                  <option key={v.id} value={v.id}>
                    {v.label}
                  </option>
                ))}
              </select>
            </Field>
            <Button
              disabled={!pinSourceId || !pinTargetId || pinBusy}
              onClick={confirmPins}
            >
              {pinBusy ? "Confirming…" : "Confirm curricula"}
            </Button>
          </div>
          <p className="text-[11px] text-ink-faint mt-2">
            Server-enforced: only an administrator or the assigned faculty
            reviewer can confirm. If existing target records belong to a
            different curriculum version, they are preserved and flagged for
            review — never silently rewritten.
          </p>
        </Card>
      )}

      {busy && !ws ? <LoadingBlock label="Loading workspace…" /> : null}

      {ws ? (
        <div className="space-y-6">
          {header}

          {/* ---- review actions: same case, no reselection ---------------- */}
          <Card title="Review actions">
            <div className="flex flex-wrap items-center gap-3">
              <Button onClick={runAnalysis} disabled={analysing}>
                <span className="inline-flex items-center gap-1.5">
                  <PlayCircle className="w-4 h-4" />
                  {analysing ? "Running analysis…" : "Run analysis"}
                </span>
              </Button>
              <span className="text-[11px] text-ink-faint">
                Re-runs Eq.1–7, policy and coverage for this case and pins the versions used.
              </span>
            </div>
            <div className="mt-4 border border-rule rounded-sm p-3 bg-white/60 max-w-3xl">
              <Field label="Request a correction from the student">
                <textarea
                  className={inputCls}
                  rows={2}
                  value={correctionReason}
                  onChange={(e) => setCorrectionReason(e.target.value)}
                  placeholder="What must the student clarify or fix?"
                />
              </Field>
              <Button
                variant="ghost"
                disabled={!correctionReason.trim()}
                onClick={requestCorrection}
              >
                Request correction
              </Button>
            </div>
          </Card>

          {/* ---- tabs ------------------------------------------------------ */}
          <div>
            <Tabs
              tabs={TABS.map((t) => ({
                key: t.key,
                label: t.label,
                icon: <t.icon className="w-4 h-4" aria-hidden />,
                badge:
                  t.key === "bridge" && tasks.length > 0 ? (
                    <Badge tone="warn">{tasks.length}</Badge>
                  ) : undefined,
              }))}
              active={tab}
              onChange={setTab}
              ariaLabel="Case workspace sections"
            />

            <div role="tabpanel">
              {/* ================= EVIDENCE ============================== */}
              {tab === "evidence" && (
                <Card
                  title="Evidence review (with revision history)"
                  titleExtra={
                    <span className="text-ink-faint">
                      {Object.entries(ws.evidence.counts)
                        .map(([k, v]) => `${k.replace(/_/g, " ")}: ${v}`)
                        .join(" · ") || "no evidence rows"}
                    </span>
                  }
                >
                  {evRows.length === 0 ? (
                    <EmptyState message="No transcribed evidence for this case yet." />
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="data w-full">
                        <thead>
                          <tr>
                            <th>Course</th>
                            <th>Grade</th>
                            <th>Credits</th>
                            <th>State</th>
                            <th>Revision</th>
                            <th>Reviewed / attested by</th>
                            <th>Review action</th>
                          </tr>
                        </thead>
                        <tbody>
                          {evRows.map((r) => (
                            <tr key={r.record_id}>
                              <td className="text-xs">
                                <span className="mono">{r.course_code}</span> {r.course_title}
                              </td>
                              <td className="text-xs">
                                {r.letter_grade ?? "—"}
                                {r.grade_point != null ? ` (${r.grade_point})` : ""}
                              </td>
                              <td className="text-xs">{r.credit_earned ?? "—"}</td>
                              <td>
                                <Badge
                                  tone={
                                    r.state === "institution_verified"
                                      ? "success"
                                      : r.state === "human_reviewed"
                                        ? "success"
                                        : r.state === "rejected"
                                          ? "danger"
                                          : "neutral"
                                  }
                                >
                                  {r.state.replace(/_/g, " ")}
                                </Badge>
                              </td>
                              <td className="text-xs mono">{r.current_revision ?? "—"}</td>
                              <td className="text-[11px] text-ink-faint">
                                {r.reviewed_by ? `reviewed ${r.reviewed_by}` : "not reviewed"}
                                {r.attested_by ? ` · attested ${r.attested_by}` : ""}
                              </td>
                              <td>
                                <div className="flex gap-1.5">
                                  <Button
                                    variant="secondary"
                                    size="sm"
                                    onClick={() => reviewEvidence(r.record_id, "human_reviewed")}
                                  >
                                    <CheckCircle2 className="w-3 h-3" aria-hidden />
                                    Mark reviewed
                                  </Button>
                                  <Button
                                    variant="danger"
                                    size="sm"
                                    onClick={() => reviewEvidence(r.record_id, "rejected")}
                                  >
                                    <XCircle className="w-3 h-3" aria-hidden />
                                    Reject
                                  </Button>
                                </div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                  <p className="text-[11px] text-ink-faint mt-2">{ws.evidence.policy_note}</p>
                </Card>
              )}

              {/* Case documents (marksheet / evidence uploads) */}
              {tab === "evidence" && <CaseDocuments caseId={Number(caseId)} />}

              {/* ================= COURSE REVIEW ======================== */}
              {tab === "course" && (
                <div className="space-y-6">
                  <Card title="Policy evaluation (pinned versions)">
                    {!ws.policy ? (
                      <EmptyState message="No policy evaluation stored with this analysis." />
                    ) : (
                      <div className="space-y-3">
                        <div className="flex flex-wrap items-center gap-3 text-sm">
                          <span>Overall:</span>
                          <StatusBadge value={ws.policy.overall_status} />
                          <span className="mono text-xs text-ink-faint">
                            version {ws.policy.policy_version ?? "—"}
                          </span>
                        </div>
                        {ws.policy.reason ? (
                          <div className="rounded-sm border border-rule bg-paper/60 px-3 py-2 text-sm">
                            {ws.policy.reason}
                          </div>
                        ) : null}
                        {(ws.policy.policy_versions ?? []).length ? (
                          <div className="flex flex-wrap gap-2">
                            {(ws.policy.policy_versions ?? []).map((v) => (
                              <Badge key={`${v.rule_id}-${v.version}`} tone="neutral">
                                {v.rule_code} @ {v.version}
                                {v.is_illustrative_demo ? " (illustrative)" : ""}
                              </Badge>
                            ))}
                          </div>
                        ) : null}
                        {ws.policy.results.length ? (
                          <div className="overflow-x-auto">
                            <table className="data w-full">
                              <thead>
                                <tr>
                                  <th>Rule</th>
                                  <th>Mandatory</th>
                                  <th>Status</th>
                                  <th>Explanation</th>
                                </tr>
                              </thead>
                              <tbody>
                                {ws.policy.results.map((r) => (
                                  <tr key={r.rule_id}>
                                    <td className="text-xs">
                                      <span className="mono">{r.rule_code}</span> {r.rule_name}
                                    </td>
                                    <td className="text-xs">
                                      {r.mandatory ? (
                                        <Badge tone="wine">mandatory</Badge>
                                      ) : (
                                        <Badge tone="neutral">advisory</Badge>
                                      )}
                                    </td>
                                    <td>
                                      <StatusBadge value={r.status} />
                                    </td>
                                    <td className="text-[11px] text-ink-faint">
                                      {r.explanation}
                                    </td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        ) : (
                          <InfoNote message="No applicable policy rules for this case — the result is insufficient_information, never an implicit pass." />
                        )}
                      </div>
                    )}
                  </Card>

                  <Card
                    title="Course pairs — source vs target, side by side"
                    titleExtra={<span className="text-ink-faint">{ws.pairs.length} pair(s)</span>}
                  >
                    {ws.pairs.length === 0 ? (
                      <EmptyState message="No course pairs for this analysis." />
                    ) : (
                      <div className="space-y-3">
                        <div className="overflow-x-auto">
                          <table className="data w-full">
                            <thead>
                              <tr>
                                <th>Pair</th>
                                <th>Credits</th>
                                <th>Tier</th>
                                <th>Status</th>
                                <th>Workload (S→T hours / ratio)</th>
                                <th>Eq.5</th>
                                <th>Coverage</th>
                              </tr>
                            </thead>
                            <tbody>
                              {ws.pairs.map((p) => (
                                <tr key={p.pair_id}>
                                  <td className="text-xs">
                                    <span className="mono">{p.source_code}</span> →{" "}
                                    <span className="mono">{p.target_code}</span>
                                    <br />
                                    <span className="text-ink-faint">
                                      {p.source_title} → {p.target_title}
                                    </span>
                                  </td>
                                  <td className="text-xs">
                                    {p.source_credits ?? "—"} → {p.target_credits ?? "—"}
                                  </td>
                                  <td className="text-xs">{p.tier ?? "—"}</td>
                                  <td>
                                    <StatusBadge value={p.pair_status} />
                                    {p.requires_faculty_review ? (
                                      <Badge tone="warn">faculty review</Badge>
                                    ) : null}
                                  </td>
                                  <td className="text-xs mono">
                                    {p.workload ? (
                                      <>
                                        {fmtNum(p.workload.source_workload as number, 0)} →{" "}
                                        {fmtNum(p.workload.target_workload as number, 0)}
                                        {p.workload.value != null
                                          ? ` / ${fmtScore(p.workload.value as number, 3)}`
                                          : ""}
                                      </>
                                    ) : (
                                      "—"
                                    )}
                                  </td>
                                  <td className="text-xs">
                                    {p.eq5_status === "ok" ? (
                                      <Badge tone="success">ok {fmtScore(p.eq5_score, 3)}</Badge>
                                    ) : (
                                      <>
                                        <Badge tone="warn">{p.eq5_status ?? "unknown"}</Badge>
                                        {p.eq5_missing_components.length ? (
                                          <span className="block mt-1 text-[11px] text-ink-faint">
                                            missing: {p.eq5_missing_components.join(", ")} —
                                            shown as-is, scoring rules unchanged.
                                          </span>
                                        ) : null}
                                      </>
                                    )}
                                  </td>
                                  <td className="text-xs">
                                    <StatusBadge value={p.coverage?.status ?? null} />
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>

                        {/* Phase 4: Curriculum evolution evidence per pair */}
                        {ws.pairs.map((p) => (
                          p.evolution && (
                            <Collapsible
                              key={`evo-${p.pair_id}`}
                              title={`Curriculum evolution evidence — ${p.source_code ?? "?"} → ${p.target_code ?? "?"}`}
                              meta={<span className="text-ink-faint text-xs">Advisory evidence — not a decision</span>}
                            >
                              <div className="space-y-3 text-[11px]">
                                {(() => {
                                  const evo = p.evolution;
                                  if (!evo || evo.skipped_reason) {
                                    return (
                                      <div className="text-ink-faint italic">
                                        {evo?.skipped_reason ? `Skipped: ${evo.skipped_reason}` : "No evolution evidence (same curriculum version)."}
                                      </div>
                                    );
                                  }
                                  const e = evo.evolution!;
                                  const srcProv = evo.source ?? { authority_class: "", source_document: null, source_page: null, curriculum_version_id: null };
                                  const tgtProv = evo.target ?? { authority_class: "", source_document: null, source_page: null, curriculum_version_id: null };
                                  return (
                                    <>
                                      <div className="flex flex-wrap gap-1 mb-2">
                                        <Badge tone="warn">Advisory evidence — not a decision</Badge>
                                        {evo.semantic_method && <Badge tone="neutral">{evo.semantic_method}</Badge>}
                                      </div>
                                      <div className="grid sm:grid-cols-2 gap-2 text-xs">
                                        <div>
                                          <p className="font-semibold text-ink-faint">Source provenance</p>
                                          <p className="text-ink-soft">Authority: {srcProv.authority_class ? srcProv.authority_class.replace(/_/g, " ") : "unknown"}</p>
                                          {srcProv.source_document && <p className="text-ink-soft">Document: {srcProv.source_document}{srcProv.source_page ? `, p. ${srcProv.source_page}` : ""}</p>}
                                          {srcProv.curriculum_version_id && <p className="text-ink-soft mono">Curriculum version ID: {srcProv.curriculum_version_id}</p>}
                                        </div>
                                        <div>
                                          <p className="font-semibold text-ink-faint">Target provenance</p>
                                          <p className="text-ink-soft">Authority: {tgtProv.authority_class ? tgtProv.authority_class.replace(/_/g, " ") : "unknown"}</p>
                                          {tgtProv.source_document && <p className="text-ink-soft">Document: {tgtProv.source_document}{tgtProv.source_page ? `, p. ${tgtProv.source_page}` : ""}</p>}
                                          {tgtProv.curriculum_version_id && <p className="text-ink-soft mono">Curriculum version ID: {tgtProv.curriculum_version_id}</p>}
                                        </div>
                                      </div>
                                      <hr className="border-line/30" />
                                      {e.topics && (
                                        <div>
                                          <p className="font-semibold text-wine">Topics</p>
                                          <div className="flex flex-wrap gap-1 mt-1">
                                            {e.topics.added?.map((t: string) => <Badge key={t} tone="success">+ {t}</Badge>)}
                                            {e.topics.removed?.map((t: string) => <Badge key={t} tone="danger">− {t}</Badge>)}
                                            {e.topics.potentially_equivalent?.map((pe: any) => <Badge key={pe.source + pe.target} tone="warn">{pe.source} ≈ {pe.target} ({fmtScore(pe.score, 2)})</Badge>)}
                                            {e.topics.unchanged?.map((t: string) => <Badge key={t} tone="neutral">{t}</Badge>)}
                                            {(e.topics.added?.length || 0) + (e.topics.removed?.length || 0) + (e.topics.potentially_equivalent?.length || 0) + (e.topics.unchanged?.length || 0) === 0 && <span className="text-ink-faint italic">No topic changes</span>}
                                          </div>
                                        </div>
                                      )}
                                      {e.outcomes && (
                                        <div className="mt-3">
                                          <p className="font-semibold text-wine">Learning outcomes</p>
                                          <div className="flex flex-wrap gap-1 mt-1">
                                            {e.outcomes.added?.map((c: string) => <Badge key={c} tone="success">+ {c}</Badge>)}
                                            {e.outcomes.removed?.map((c: string) => <Badge key={c} tone="danger">− {c}</Badge>)}
                                            {e.outcomes.modified?.map((m: any) => <Badge key={m.code} tone="warn">{m.code} ({fmtScore(m.score, 2)})</Badge>)}
                                            {e.outcomes.potentially_equivalent?.map((pe: any) => <Badge key={pe.code} tone="warn">{pe.code} ({fmtScore(pe.score, 2)})</Badge>)}
                                            {e.outcomes.requires_faculty_review?.map((c: string) => <Badge key={c} tone="danger">review: {c}</Badge>)}
                                            {e.outcomes.unchanged?.map((c: string) => <Badge key={c} tone="neutral">{c}</Badge>)}
                                            {(e.outcomes.added?.length || 0) + (e.outcomes.removed?.length || 0) + (e.outcomes.modified?.length || 0) + (e.outcomes.potentially_equivalent?.length || 0) + (e.outcomes.requires_faculty_review?.length || 0) + (e.outcomes.unchanged?.length || 0) === 0 && <span className="text-ink-faint italic">No outcome changes</span>}
                                          </div>
                                        </div>
                                      )}
                                      {e.prerequisites && e.prerequisites.note && (
                                        <div className="mt-3">
                                          <p className="font-semibold text-wine">Prerequisites</p>
                                          <p className="text-ink-soft">{e.prerequisites.note}</p>
                                        </div>
                                      )}
                                      {e.prerequisites && !e.prerequisites.note && (
                                        <div className="mt-3">
                                          <p className="font-semibold text-wine">Prerequisites</p>
                                          <div className="flex flex-wrap gap-1 mt-1">
                                            {e.prerequisites.added?.map((c: string) => <Badge key={c} tone="success">+ {c}</Badge>)}
                                            {e.prerequisites.removed?.map((c: string) => <Badge key={c} tone="danger">− {c}</Badge>)}
                                            {e.prerequisites.unchanged?.map((c: string) => <Badge key={c} tone="neutral">{c}</Badge>)}
                                            {(e.prerequisites.added?.length || 0) + (e.prerequisites.removed?.length || 0) + (e.prerequisites.unchanged?.length || 0) === 0 && <span className="text-ink-faint italic">No prerequisite changes</span>}
                                          </div>
                                        </div>
                                      )}
                                      {e.workload && e.workload.changed && (
                                        <div className="mt-3">
                                          <p className="font-semibold text-wine">Workload</p>
                                          <p className="text-ink-soft">{e.workload.source} h → {e.workload.target} h</p>
                                        </div>
                                      )}
                                      {(e.practical_components_changed || e.assessment_description_changed) && (
                                        <div className="mt-3">
                                          <p className="font-semibold text-wine">Other changes</p>
                                          <div className="flex flex-wrap gap-1 mt-1">
                                            {e.practical_components_changed && <Badge tone="warn">Practical components changed</Badge>}
                                            {e.assessment_description_changed && <Badge tone="warn">Assessment description changed</Badge>}
                                          </div>
                                        </div>
                                      )}
                                      {e.cognitive && (
                                        <div className="mt-3">
                                          <p className="font-semibold text-wine">Cognitive (Bloom) evolution</p>
                                          <div className="flex flex-wrap gap-1 mt-1">
                                            {(e.cognitive.per_outcome || []).map((c: any) => (
                                              <Badge key={c.code} tone={c.direction === "increased" ? "warn" : c.direction === "decreased" ? "danger" : c.direction === "unavailable" ? "neutral" : "success"}>
                                                {c.code}: {c.direction}{c.direction !== "unavailable" ? ` (${c.source_bloom_level} → ${c.target_bloom_level})` : ""}
                                              </Badge>
                                            ))}
                                            {(!e.cognitive.per_outcome || e.cognitive.per_outcome.length === 0) && <span className="text-ink-faint italic">Cognitive evolution unavailable</span>}
                                          </div>
                                          <p className="text-[10px] text-ink-faint italic mt-1">{e.cognitive.explanation}</p>
                                        </div>
                                      )}
                                      <p className="text-[10px] text-ink-faint italic">{e.disclaimer}</p>
                                    </>
                                  );
                                })()}
                              </div>
                            </Collapsible>
                          )
                        ))}

                        {ws.pairs.map((p) => (
                          <PairCalcDetails key={`calc-${p.pair_id}`} pair={p} />
                        ))}

                        <div className="flex flex-wrap items-center gap-3 pt-1">
                          <Button
                            variant="ghost"
                            disabled={!a}
                            onClick={() =>
                              navigate(
                                `/analysis?case_id=${ws.case.id}&analysis_id=${a?.id ?? ""}`,
                              )
                            }
                          >
                            Open full analysis & Eq.1–7 traces
                          </Button>
                          <span className="text-[11px] text-ink-faint mono">
                            {Object.entries(ws.equation_endpoints)
                              .filter(([, v]) => v)
                              .map(([k, v]) => `${k}: ${v}`)
                              .join(" · ") || "no endpoints (no analysis yet)"}
                          </span>
                        </div>
                      </div>
                    )}
                  </Card>

                  <Card
                    title="Learning-outcome mappings"
                    titleExtra={
                      <span className="text-ink-faint">
                        {ws.outcome_mappings.length} mapping(s)
                      </span>
                    }
                  >
                    {ws.outcome_mappings.length === 0 ? (
                      <EmptyState message="No outcome mappings for this analysis." />
                    ) : (
                      <div className="overflow-x-auto">
                        <table className="data w-full">
                          <thead>
                            <tr>
                              <th>Target outcome</th>
                              <th>Source outcome</th>
                              <th>Similarity</th>
                              <th>Coverage</th>
                              <th>Resolved</th>
                              <th>Reviewer notes</th>
                            </tr>
                          </thead>
                          <tbody>
                            {ws.outcome_mappings.map((m) => (
                              <tr key={m.mapping_id}>
                                <td className="text-xs">
                                  <span className="mono">
                                    {m.target_outcome.outcome_code ?? `#${m.target_outcome.id}`}
                                  </span>{" "}
                                  {m.target_outcome.description}
                                </td>
                                <td className="text-xs">
                                  {m.source_outcome ? (
                                    <>
                                      <span className="mono">
                                        {m.source_outcome.outcome_code ?? `#${m.source_outcome.id}`}
                                      </span>{" "}
                                      {m.source_outcome.description}
                                    </>
                                  ) : (
                                    <span className="text-ink-faint italic">no source evidence</span>
                                  )}
                                </td>
                                <td className="text-xs mono">{fmtScore(m.similarity, 3)}</td>
                                <td>
                                  <StatusBadge value={m.coverage_status} />
                                </td>
                                <td className="text-xs">{m.resolved_for_calc ? "yes" : "no"}</td>
                                <td className="text-[11px] text-ink-faint">
                                  {m.reviewer_notes || "—"}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </Card>

                  <Card
                    title="Prerequisite assessments"
                    titleExtra={
                      <span className="text-ink-faint">
                        {ws.prerequisites.length} pair(s) with assessments
                      </span>
                    }
                  >
                    {ws.prerequisites.length === 0 ? (
                      <EmptyState message="No prerequisite assessments recorded yet — decide them on the Academic Equivalence page." />
                    ) : (
                      <div className="space-y-3">
                        {ws.prerequisites.map((pr) => {
                          const pair = ws.pairs.find((p) => p.pair_id === pr.pair_id);
                          return (
                            <Collapsible
                              key={pr.pair_id}
                              title={`${pair?.source_code ?? "?"} → ${pair?.target_code ?? "?"}`}
                              meta={
                                <span className="text-ink-faint">
                                  {pr.assessments.length} criterion / criteria
                                </span>
                              }
                            >
                              <table className="data w-full">
                                <thead>
                                  <tr>
                                    <th>Criterion</th>
                                    <th>Status</th>
                                    <th>Satisfied</th>
                                    <th>Reviewer</th>
                                    <th>Evidence</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {pr.assessments.map((as) => (
                                    <tr key={`${pr.pair_id}-${as.criterion_index}`}>
                                      <td className="text-xs">{as.criterion}</td>
                                      <td>
                                        <StatusBadge value={as.status} />
                                      </td>
                                      <td className="text-xs">
                                        {as.satisfied == null ? "—" : as.satisfied ? "yes" : "no"}
                                      </td>
                                      <td className="text-xs">
                                        {as.reviewer || (
                                          <span className="text-ink-faint italic">not decided</span>
                                        )}
                                      </td>
                                      <td className="text-[11px] text-ink-faint">
                                        {as.evidence_basis || "—"}
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </Collapsible>
                          );
                        })}
                      </div>
                    )}
                  </Card>

                  {pathways && (
                    <Card title="Academic pathways (Phase 6 — advisory)" titleExtra={<span className="text-ink-faint">recommendation ≠ decision</span>}>
                      <p className="text-[11px] text-ink-faint italic mb-2">
                        Policy: <strong>{pathways.policy?.state}</strong>
                        {pathways.policy?.overall_status ? ` (${pathways.policy.overall_status})` : ""}
                        {pathways.ranking_method?.provenance ? ` · ${pathways.ranking_method.provenance}` : ""}
                      </p>
                      {(() => {
                        const active = pathwaySelections.find((s) => s.selection_status === "selected");
                        const candidates = pathways.case_pathway?.candidate_pathways || [];
                        return (
                          <div className="mb-3 border border-rule rounded-sm p-3">
                            <p className="text-xs font-semibold text-ink mb-1">
                              Faculty pathway selection
                            </p>
                            {active ? (
                              <p className="text-[11px] text-ink-soft mb-2">
                                Selected: <strong>{active.pathway_id}</strong>
                                {active.conditional ? " (conditional — review its open items)" : ""}
                                {" "}by {active.selected_by_username ?? "faculty"} · additional learning {active.additional_learning ?? "—"}
                              </p>
                            ) : (
                              <p className="text-[11px] text-ink-faint mb-2">
                                No pathway selected yet — recovery obligations are only
                                created from a plan you authorize. Selecting below binds
                                future plan generation to that candidate.
                              </p>
                            )}
                            {pathwayMsg && <p className="text-[11px] text-ink-soft mb-2">{pathwayMsg}</p>}
                            <div className="flex flex-wrap gap-2">
                              {candidates.map((c: any) => (
                                <Button
                                  key={c.pathway_id}
                                  disabled={pathwayBusy || active?.pathway_id === c.pathway_id}
                                  onClick={() => selectPathway(c.pathway_id)}
                                >
                                  {active?.pathway_id === c.pathway_id
                                    ? `${c.pathway_id} (selected)`
                                    : `Select ${c.pathway_id}`}
                                </Button>
                              ))}
                              {candidates.length === 0 && (
                                <span className="text-[11px] text-ink-faint">
                                  No complete candidate pathway is available yet.
                                </span>
                              )}
                            </div>
                          </div>
                        );
                      })()}
                      <div className="space-y-3">
                        {(pathways.subjects || []).map((s: any) => (
                          <Collapsible key={s.course_code} title={`${s.course_code} — ${s.title || ""} (${s.canonical_status || ""})`}>
                            <ul className="space-y-2 text-[11px]">
                              {(s.pathway_options || []).map((o: any, i: number) => (
                                <li key={i}>
                                  <Badge tone={o.feasibility === "blocked_policy" ? "danger" : o.feasibility === "academically_feasible" ? "success" : "warn"}>
                                    {o.pathway.replace(/_/g, " ")}
                                  </Badge>{" "}
                                  <span className="text-ink-faint">{o.feasibility.replace(/_/g, " ")}</span>
                                  <span className="block text-ink-soft">{o.explanation}</span>
                                  <span className="block text-ink-faint italic">
                                    {o.rank_note}
                                    {o.dominates?.length ? ` · dominates: ${o.dominates.join(", ")}` : ""}
                                    {o.dominated_by?.length ? ` · dominated by: ${o.dominated_by.join(", ")}` : ""}
                                  </span>
                                  {s.evolution_context && (
                                    <span className="block text-ink-faint">Evolution: {s.evolution_context.curriculum_changes}</span>
                                  )}
                                </li>
                              ))}
                            </ul>
                          </Collapsible>
                        ))}
                      </div>
                    </Card>
                  )}

                  <Card
                    title="Faculty recommendations (advisory)"
                    titleExtra={
                      <span className="text-ink-faint">recommendations ≠ approved transfer</span>
                    }
                  >
                    {ws.faculty_recommendations.length === 0 ? (
                      <EmptyState message="No pairs to recommend on yet." />
                    ) : (
                      <div className="overflow-x-auto">
                        <table className="data w-full">
                          <thead>
                            <tr>
                              <th>Pair</th>
                              <th>Category</th>
                              <th>Rationale</th>
                              <th>Pair status</th>
                            </tr>
                          </thead>
                          <tbody>
                            {ws.faculty_recommendations.map((r) => (
                              <tr key={r.pair_id}>
                                <td className="text-xs mono">
                                  {r.source_code} → {r.target_code}
                                </td>
                                <td>
                                  {r.recommendation_category ? (
                                    <Badge tone="info">{r.recommendation_category}</Badge>
                                  ) : (
                                    <span className="text-ink-faint">—</span>
                                  )}
                                </td>
                                <td className="text-[11px] text-ink-faint">
                                  {r.recommendation_rationale || "—"}
                                </td>
                                <td>
                                  <StatusBadge value={r.pair_status} />
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </Card>
                </div>
              )}

              {/* ================= BRIDGE TASKS ========================= */}
              {tab === "bridge" && (
                <Card
                  title="Bridge tasks"
                  titleExtra={
                    <span className="text-ink-faint">
                      {tasks.length} task(s) · assessment is the only way a task becomes verified
                    </span>
                  }
                >
                  {tasks.length === 0 ? (
                    <EmptyState message="No bridge tasks are linked to this case yet — link one from Recovery Plans when the analysis indicates a partial recognition." />
                  ) : (
                    <div className="space-y-4">
                      {tasks.map((t) => {
                        const st = TASK_STATE[t.submission_state];
                        return (
                          <div key={t.id} className="border border-rule rounded-sm p-4 space-y-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <Badge tone={st.tone}>{st.label}</Badge>
                              <span className="text-sm font-semibold text-ink">{t.title}</span>
                              {t.mandatory && <Badge tone="wine">mandatory</Badge>}
                              <span className="text-[11px] text-ink-faint ml-auto">
                                {t.submission_count} submission(s) · {t.assessment_count}{" "}
                                assessment(s)
                              </span>
                            </div>
                            {t.rationale && <p className="text-xs text-ink-soft">{t.rationale}</p>}
                            {t.validation_method && (
                              <p className="text-[11px] text-ink-faint">
                                Validation: {t.validation_method}
                              </p>
                            )}
                            {t.assessment_criteria ? (
                              <p className="text-[11px] text-ink-soft">
                                <strong>Assessment criteria:</strong> {t.assessment_criteria}
                              </p>
                            ) : (
                              <p className="text-[11px] text-ochre">
                                No assessment criteria configured yet — a sufficient
                                assessment cannot validate this competency until faculty
                                sets criteria (Recovery Plans).
                              </p>
                            )}
                            {t.competency_validation_status && (
                              <p className="text-[11px] text-ink-faint">
                                Competency validation:{" "}
                                {t.competency_validation_status.replace(/_/g, " ")}
                              </p>
                            )}

                            {t.submissions.length === 0 ? (
                              <p className="text-xs text-ink-faint italic">
                                The student has not submitted work yet.
                              </p>
                            ) : (
                              <ol className="space-y-2">
                                {t.submissions.map((s) => {
                                  const latestA =
                                    s.assessments.length > 0
                                      ? s.assessments[s.assessments.length - 1]
                                      : null;
                                  const draft =
                                    assess[s.id] ?? {
                                      outcome: "sufficient",
                                      explanation: "",
                                      requestResubmission: false,
                                    };
                                  return (
                                    <li key={s.id} className="border-l-2 border-violet/40 pl-3">
                                      <p className="text-xs text-ink-soft">
                                        <span className="font-semibold">Submission #{s.id}</span>{" "}
                                        {s.submitted_by_username} · {fmtDate(s.created_at)}
                                      </p>
                                      <p className="text-xs text-ink mt-0.5 whitespace-pre-line">
                                        {s.content}
                                      </p>
                                      {s.attachment_note && (
                                        <p className="text-[11px] text-ink-faint">
                                          Attachment note: {s.attachment_note}
                                        </p>
                                      )}
                                      {latestA ? (
                                        <p className="text-xs mt-1">
                                          <Badge
                                            tone={
                                              latestA.outcome === "sufficient"
                                                ? "success"
                                                : "danger"
                                            }
                                          >
                                            {latestA.outcome}
                                          </Badge>{" "}
                                          <span className="italic text-ink-soft">
                                            “{latestA.explanation}”
                                          </span>{" "}
                                          <span className="text-ink-faint">
                                            — {latestA.assessed_by_username ?? "reviewer"}
                                            {latestA.resubmission_requested
                                              ? " · resubmission requested"
                                              : ""}
                                          </span>
                                        </p>
                                      ) : null}

                                      {!latestA || !t.verified ? (
                                        <div className="mt-2 grid md:grid-cols-[160px_1fr_auto] gap-2 items-end">
                                          <Field label="Outcome">
                                            <select
                                              className={inputCls}
                                              aria-label={`Assessment outcome for submission ${s.id}`}
                                              value={draft.outcome}
                                              onChange={(e) =>
                                                setAssess((p) => ({
                                                  ...p,
                                                  [s.id]: { ...draft, outcome: e.target.value },
                                                }))
                                              }
                                            >
                                              <option value="sufficient">sufficient</option>
                                              <option value="insufficient">insufficient</option>
                                            </select>
                                          </Field>
                                          <Field label="Explanation">
                                            <input
                                              className={inputCls}
                                              aria-label={`Assessment explanation for submission ${s.id}`}
                                              placeholder="Why this is (not) sufficient"
                                              value={draft.explanation}
                                              onChange={(e) =>
                                                setAssess((p) => ({
                                                  ...p,
                                                  [s.id]: { ...draft, explanation: e.target.value },
                                                }))
                                              }
                                            />
                                          </Field>
                                          <Field label="Score (optional)">
                                            <input
                                              className={inputCls}
                                              aria-label={`Assessment score for submission ${s.id}`}
                                              type="number"
                                              step="any"
                                              placeholder="As configured"
                                              value={draft.score ?? ""}
                                              onChange={(e) =>
                                                setAssess((p) => ({
                                                  ...p,
                                                  [s.id]: {
                                                    ...draft,
                                                    score: e.target.value === "" ? undefined : Number(e.target.value),
                                                  },
                                                }))
                                              }
                                            />
                                          </Field>
                                          <Button
                                            disabled={!draft.explanation.trim()}
                                            onClick={() => recordAssessment(s.id)}
                                          >
                                            Record assessment
                                          </Button>
                                          {draft.outcome === "insufficient" && (
                                            <label className="flex items-center gap-2 text-[11px] text-ink-soft md:col-span-3">
                                              <input
                                                type="checkbox"
                                                className="min-h-[20px] min-w-[20px]"
                                                aria-label={`Request resubmission for submission ${s.id}`}
                                                checked={!!draft.requestResubmission}
                                                onChange={(e) =>
                                                  setAssess((p) => ({
                                                    ...p,
                                                    [s.id]: { ...draft, requestResubmission: e.target.checked },
                                                  }))
                                                }
                                              />
                                              Request resubmission (proposes a revised plan for remaining gaps)
                                            </label>
                                          )}
                                        </div>
                                      ) : null}
                                    </li>
                                  );
                                })}
                              </ol>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </Card>
              )}

              {/* ================= HISTORY ============================== */}
              {tab === "history" && (
                <div className="space-y-6">
                  <Card title="Case history (append-only)">
                    {events.length === 0 ? (
                      <EmptyState message="No events recorded for this case yet." />
                    ) : (
                      <ol className="space-y-1.5 text-sm">
                        {events.map((ev) => (
                          <li key={ev.id} className="flex items-baseline gap-2">
                            <span className="mono text-xs text-ink-faint shrink-0">
                              {fmtDate(ev.created_at)}
                            </span>
                            <Badge tone="neutral">{ev.event_type.replace(/_/g, " ")}</Badge>
                            <span className="text-xs text-ink-soft">
                              {ev.actor_username ?? "system"}
                            </span>
                          </li>
                        ))}
                      </ol>
                    )}
                  </Card>

                  <Card title={`Retained submissions (${submissions.length})`}>
                    {submissions.length === 0 ? (
                      <EmptyState message="Nothing submitted yet." />
                    ) : (
                      <ul className="space-y-1 text-sm">
                        {submissions.map((s) => (
                          <li key={s.id} className="flex items-baseline gap-2">
                            <Badge tone="success">#{s.submission_no}</Badge>
                            <span className="text-xs text-ink-soft">
                              {s.submitted_by_username} · {fmtDate(s.created_at)}
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                    <InfoNote message="Every submission is stored as an immutable snapshot — previous versions are never overwritten." />
                  </Card>
                </div>
              )}
            </div>
          </div>
        </div>
      ) : !busy ? (
        <div className="flex items-start gap-2 text-sm text-ink-faint">
          <AlertTriangle className="w-4 h-4 mt-0.5" aria-hidden />
          <p>Choose a case above to open its workspace — the selection sticks across tabs.</p>
        </div>
      ) : null}
    </div>
  );
}
