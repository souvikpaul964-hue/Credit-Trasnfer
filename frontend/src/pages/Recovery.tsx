import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { RecoveryCycleDiagram } from "../components/diagrams";
import {
  api,
  Analysis,
  AuthUser,
  CompetencyGap,
  RecoveryPlan,
  RecoveryResource,
  RecoveryTask,
  recoveryApi,
  StudentCase,
} from "../lib/api";
import WorkflowStepper from "../components/WorkflowStepper";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  InfoNote,
  KeyValue,
  LoadingBlock,
  MetricCard,
  PageHeader,
  StatusBadge,
  SuccessNote,
  fmtDate,
  fmtNum,
  inputCls,
} from "../components/ui";

const SUBMISSION_STATE_LABEL: Record<string, string> = {
  not_submitted: "not submitted",
  awaiting_assessment: "awaiting assessment",
  assessed_insufficient: "assessed — resubmit",
  verified: "verified",
};

function planProgress(p: RecoveryPlan) {
  const total = p.items.length;
  const completed = p.items.filter((i) => i.completion_status === "completed").length;
  const inProgress = p.items.filter((i) => i.completion_status === "in_progress").length;
  return { total, completed, inProgress };
}

function ItemCriteriaEditor({
  item,
  onSave,
}: {
  item: RecoveryPlan["items"][number];
  onSave: (criteria: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState(item.assessment_criteria || "");
  if (!open) {
    return (
      <button
        type="button"
        className="min-h-[44px] text-[11px] font-semibold text-wine hover:underline focus-visible:outline-2 focus-visible:outline-violet"
        onClick={() => setOpen(true)}
      >
        {item.assessment_criteria ? "Edit assessment criteria" : "Set assessment criteria"}
      </button>
    );
  }
  return (
    <div className="space-y-1">
      <label className="block text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
        Authorized assessment criteria
      </label>
      <textarea
        className={`${inputCls} text-xs`}
        rows={3}
        value={text}
        onChange={(e) => setText(e.target.value)}
        aria-label={`Assessment criteria for ${item.title}`}
        placeholder="Rubric the submitted work must satisfy"
      />
      <div className="flex gap-2">
        <Button disabled={text.trim().length < 3} onClick={() => { onSave(text.trim()); setOpen(false); }}>
          Save criteria
        </Button>
        <Button onClick={() => setOpen(false)}>Cancel</Button>
      </div>
    </div>
  );
}

function hoursOf(p: RecoveryPlan): { total: number | null; missing: number } {
  let total = 0;
  let missing = 0;
  for (const i of p.items) {
    if (typeof i.estimated_hours === "number" && Number.isFinite(i.estimated_hours)) total += i.estimated_hours;
    else missing++;
  }
  return { total: missing === p.items.length && p.items.length > 0 ? null : total, missing };
}

export default function Recovery({ user }: { user: AuthUser }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [plans, setPlans] = useState<RecoveryPlan[]>([]);
  const [caseId, setCaseId] = useState(searchParams.get("case_id") || "");
  const [analysisId, setAnalysisId] = useState(searchParams.get("analysis_id") || "");
  const [analyses, setAnalyses] = useState<Analysis[]>([]);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [loading, setLoading] = useState(true);
  const [generating, setGenerating] = useState(false);
  const [pendingItem, setPendingItem] = useState<number | null>(null);

  // Phase 3: bridge tasks (submission vs verified state) + gaps for linking.
  const [tasks, setTasks] = useState<RecoveryTask[]>([]);
  const [gaps, setGaps] = useState<CompetencyGap[]>([]);
  const [tasksLoading, setTasksLoading] = useState(false);
  const [taskBusy, setTaskBusy] = useState<string | null>(null);
  const [submittingFor, setSubmittingFor] = useState<number | null>(null);
  const [submitContent, setSubmitContent] = useState("");
  const [submitNote, setSubmitNote] = useState("");
  const [assessing, setAssessing] = useState<number | null>(null);
  const [assessOutcome, setAssessOutcome] = useState<"sufficient" | "insufficient">("sufficient");
  const [assessExplanation, setAssessExplanation] = useState("");
  const [assessResubmit, setAssessResubmit] = useState(false);
  const [linkOpen, setLinkOpen] = useState(false);
  const [linkGap, setLinkGap] = useState("");
  const [linkTitle, setLinkTitle] = useState("");
  const [linkCriteria, setLinkCriteria] = useState("");
  const [linkMandatory, setLinkMandatory] = useState(true);
  const [linkRationale, setLinkRationale] = useState("");

  // Resource catalogue (Phase 2): managed by administrators; plan
  // generation selects configured resources only — never fabricated content.
  const [resources, setResources] = useState<RecoveryResource[]>([]);
  const [resourcesLoadError, setResourcesLoadError] = useState("");
  const [resForm, setResForm] = useState({
    code: "",
    title: "",
    activity_type: "bridge_module",
    topics: "",
    competency_codes: "",
    estimated_hours: "",
    learning_objective: "",
    validation_method: "",
    prerequisites: "",
    institution: "",
    programme: "",
    curriculum_version_id: "",
    authority_class: "institution_configured",
    is_illustrative_demo: false,
  });
  const loadResources = useCallback(() => {
    recoveryApi
      .resources()
      .then((r) => {
        setResources(r);
        setResourcesLoadError("");
      })
      .catch(() => {
        // Distinguish a failed load from an honestly empty catalogue.
        setResources([]);
        setResourcesLoadError("Could not load the recovery resource catalogue. Showing no resources does not mean the catalogue is empty.");
      });
  }, []);
  useEffect(loadResources, [loadResources]);
  const createResource = async () => {
    setErr("");
    setOk("");
    if (!resForm.code.trim() || !resForm.title.trim()) {
      setErr("Resource code and title are required.");
      return;
    }
    try {
      await recoveryApi.createResource({
        code: resForm.code.trim(),
        title: resForm.title.trim(),
        activity_type: resForm.activity_type,
        topics: resForm.topics.trim() || null,
        competency_codes: resForm.competency_codes.trim() || null,
        estimated_hours: resForm.estimated_hours ? Number(resForm.estimated_hours) : null,
        learning_objective: resForm.learning_objective.trim() || null,
        validation_method: resForm.validation_method.trim() || null,
        prerequisites: resForm.prerequisites.trim() || null,
        institution: resForm.institution.trim() || null,
        programme: resForm.programme.trim() || null,
        curriculum_version_id: resForm.curriculum_version_id
          ? Number(resForm.curriculum_version_id)
          : null,
        authority_class: resForm.authority_class,
        is_illustrative_demo: resForm.is_illustrative_demo,
      });
      setOk("Recovery resource added to the catalogue.");
      setResForm({
        code: "",
        title: "",
        activity_type: "bridge_module",
        topics: "",
        competency_codes: "",
        estimated_hours: "",
        learning_objective: "",
        validation_method: "",
        prerequisites: "",
        institution: "",
        programme: "",
        curriculum_version_id: "",
        authority_class: "institution_configured",
        is_illustrative_demo: false,
      });
      loadResources();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  /* Phase 3 lifecycle: retire/reactivate a catalogue resource (admin).
   * Retired resources stay listed for provenance but are never selected
   * for new plans. */
  const toggleResourceActive = async (r: RecoveryResource) => {
    setErr("");
    setOk("");
    try {
      const next = r.is_active === false;
      await recoveryApi.patchResource(r.id, { is_active: next });
      setOk(
        next
          ? "Resource reactivated — it can be selected for new plans again."
          : "Resource retired — existing plans are unchanged; new plans will not select it."
      );
      loadResources();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const load = useCallback(() => {
    setLoading(true);
    Promise.all([
      api.get<StudentCase[]>("/students"),
      api.get<Analysis[]>("/analysis"),
      api.get<RecoveryPlan[]>("/recovery/plans"),
    ])
      .then(([s, a, p]) => {
        setCases(s);
        setAnalyses(a);
        setPlans(p);
      })
      .catch((e) => setErr(e.message))
      .finally(() => setLoading(false));
  }, []);
  useEffect(load, [load]);

  /* Bridge tasks are scoped to ONE case (permissions enforced server-side). */
  const loadTasks = useCallback(() => {
    if (!caseId) {
      setTasks([]);
      setGaps([]);
      return;
    }
    setTasksLoading(true);
    Promise.all([
      recoveryApi.caseTasks(Number(caseId)),
      api.get<CompetencyGap[]>(`/competencies/gaps?case_id=${caseId}`),
    ])
      .then(([t, g]) => {
        setTasks(t.tasks);
        setGaps(g);
      })
      .catch((e) => setErr(e.message))
      .finally(() => setTasksLoading(false));
  }, [caseId]);
  useEffect(loadTasks, [loadTasks]);

  const generate = async () => {
    if (!caseId) return;
    setErr("");
    setOk("");
    setGenerating(true);
    try {
      await api.post(`/recovery/plans/generate/${caseId}`, {
        analysis_id: analysisId ? Number(analysisId) : undefined,
      });
      setOk("Recovery plan generated from the prioritised competency gaps of the selected analysis.");
      load();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setGenerating(false);
    }
  };

  const setStatus = async (planId: number, itemId: number, status: string) => {
    setErr("");
    setPendingItem(itemId);
    try {
      const updated = await api.patch<RecoveryPlan>(`/recovery/items/${itemId}/status`, {
        completion_status: status,
      });
      setPlans((prev) => prev.map((p) => (p.id === planId ? updated : p)));
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setPendingItem(null);
    }
  };

  // ----- Phase 7 lifecycle actions -----------------------------------------

  const authorize = async (planId: number) => {
    setErr("");
    setOk("");
    try {
      const updated = await recoveryApi.authorizePlan(planId);
      setPlans((prev) => prev.map((p) => (p.id === planId ? updated : p)));
      setOk("Plan authorized — its items are now mandatory recovery obligations until faculty assessment validates them.");
      loadTasks();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const revise = async (planId: number) => {
    setErr("");
    setOk("");
    try {
      const revision = await recoveryApi.revisePlan(planId);
      setPlans((prev) => [revision, ...prev]);
      setOk("Revision proposed for the competencies that remain unresolved. Authorize it to supersede the previous plan.");
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const saveCriteria = async (planId: number, itemId: number, criteria: string) => {
    setErr("");
    setOk("");
    try {
      const updated = await recoveryApi.setItemCriteria(itemId, criteria);
      setPlans((prev) => prev.map((p) => (p.id === planId ? updated : p)));
      setOk("Assessment criteria saved — sufficient assessments can now validate the competency.");
    } catch (e: any) {
      setErr(e.message);
    }
  };

  // ----- Phase 3 actions ----------------------------------------------------

  const canLink = user.role === "faculty" || user.role === "admin";
  // Mirrors the server rule: only the owning student (or an admin) submits.
  const canSubmit = user.role === "student" || user.role === "admin";

  const doSubmit = async (taskId: number) => {
    if (!submitContent.trim()) return;
    setErr("");
    setOk("");
    setTaskBusy(`submit-${taskId}`);
    try {
      await recoveryApi.submitTask(taskId, {
        content: submitContent.trim(),
        attachment_note: submitNote.trim() || null,
      });
      setOk("Submission recorded — append-only history; verification still requires a faculty assessment.");
      setSubmittingFor(null);
      setSubmitContent("");
      setSubmitNote("");
      loadTasks();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setTaskBusy(null);
    }
  };

  const doAssess = async (submissionId: number) => {
    if (!assessExplanation.trim()) return;
    setErr("");
    setOk("");
    setTaskBusy(`assess-${submissionId}`);
    try {
      await recoveryApi.assessSubmission(submissionId, {
        outcome: assessOutcome,
        explanation: assessExplanation.trim(),
        request_resubmission: assessOutcome === "insufficient" && assessResubmit,
      });
      setOk(
        assessOutcome === "sufficient"
          ? "Assessment recorded — the task is now verified by the LATEST assessment."
          : "Assessment recorded — the student can resubmit; earlier submissions are kept."
      );
      setAssessing(null);
      setAssessExplanation("");
      setAssessResubmit(false);
      setAssessOutcome("sufficient");
      loadTasks();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setTaskBusy(null);
    }
  };

  const doLink = async () => {
    if (!caseId || !linkTitle.trim() || !linkCriteria.trim()) return;
    setErr("");
    setOk("");
    setTaskBusy("link");
    try {
      await recoveryApi.linkTask({
        case_id: Number(caseId),
        gap_id: linkGap ? Number(linkGap) : null,
        analysis_id: analysisId ? Number(analysisId) : undefined,
        title: linkTitle.trim(),
        assessment_criteria: linkCriteria.trim(),
        mandatory: linkMandatory,
        rationale: linkRationale.trim() || null,
      });
      setOk("Bridge task linked to the competency gap. Duplicates for the same gap are refused until verified.");
      setLinkOpen(false);
      setLinkGap("");
      setLinkTitle("");
      setLinkCriteria("");
      setLinkRationale("");
      setLinkMandatory(true);
      loadTasks();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setTaskBusy(null);
    }
  };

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

  /* Same case + same analysis scope; plans from other cases/analyses are
   * hidden, never deleted. */
  const visiblePlans = plans.filter(
    (p) =>
      (!caseId || p.case_id === Number(caseId)) &&
      (!analysisId || p.analysis_id === Number(analysisId))
  );

  return (
    <div>
      <PageHeader
        title="Academic Recovery Plan"
        subtitle="Deterministic, evidence-linked recommendations mapped to the configured recovery resource catalogue below. Completing an activity is never treated as proof of competence — validation requires the listed method."
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}
      <WorkflowStepper caseId={caseId} analysisId={analysisId} current={7} />

      <div className="mb-6">
        <RecoveryCycleDiagram />
      </div>

      <Card className="mb-6">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Generate for case" hint="Requires computed competency gaps for the case">
            <select className={inputCls} value={caseId} onChange={(e) => setCase(e.target.value)} style={{ minWidth: 280 }}>
              <option value="">Select…</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code} — {c.name_or_alias}
                  {c.is_illustrative_demo ? " (illustrative demo)" : ""}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Analysis (same case)" hint="Plan is scoped to ONE analysis so the case context is never lost">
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
          <Button onClick={generate} disabled={!caseId || generating}>
            {generating ? "Generating…" : "Generate plan"}
          </Button>
        </div>
        {cases.find((c) => c.id === Number(caseId))?.is_illustrative_demo && (
          <p className="text-xs text-ochre mt-3">
            Illustrative demo case — non-academic. Recovery shown here is a research
            demonstration only: it cannot create pathway selections, authorize
            obligations, or validate competencies for any production decision.
          </p>
        )}
      </Card>

      <Card title="Recovery resource catalogue" className="mb-6">
        {resourcesLoadError ? (
          <EmptyState message={resourcesLoadError} />
        ) : resources.length === 0 ? (
          <EmptyState message="No recovery resources are configured yet. Plans generated now will fall back to diagnostic-assessment / faculty-review items only. An administrator can add bridge modules, laboratory activities, projects, assessments and materials below." />
        ) : (
          <ul className="space-y-2 mb-4">
            {resources.map((r) => (
              <li key={r.id} className="border border-rule rounded-sm px-3 py-2 text-sm">
                <span className="mono font-semibold">{r.code}</span> — {r.title}{" "}
                <Badge>{r.activity_type}</Badge>
                {r.is_illustrative_demo && <Badge tone="warn">illustrative</Badge>}
                {r.is_active === false && <Badge tone="warn">retired</Badge>}
                {r.authority_class && (
                  <Badge tone="info">{r.authority_class.replace(/_/g, " ")}</Badge>
                )}
                {r.institution && (
                  <Badge tone="neutral">institution: {r.institution}</Badge>
                )}
                {r.programme && <Badge tone="neutral">programme: {r.programme}</Badge>}
                {r.curriculum_version_id && (
                  <Badge tone="neutral">cv: {r.curriculum_version_id}</Badge>
                )}
                {user.role === "admin" && (
                  <button
                    type="button"
                    className="min-h-[44px] px-2 text-xs font-semibold text-wine hover:underline focus-visible:outline-2 focus-visible:outline-violet"
                    onClick={() => toggleResourceActive(r)}
                  >
                    {r.is_active === false ? "Reactivate" : "Retire"}
                  </button>
                )}
                {r.competency_codes && (
                  <span className="text-ink-faint"> · competencies: {r.competency_codes}</span>
                )}
                {r.estimated_hours != null && (
                  <span className="text-ink-faint"> · ~{r.estimated_hours}h</span>
                )}
                {r.topics && <div className="text-ink-soft mt-1">Topics: {r.topics}</div>}
                {r.learning_objective && (
                  <div className="text-ink-soft mt-1">Objective: {r.learning_objective}</div>
                )}
                {r.validation_method && (
                  <div className="text-ink-soft mt-1">Validation: {r.validation_method}</div>
                )}
                {r.prerequisites && (
                  <div className="text-ink-faint mt-1">Prerequisites: {r.prerequisites}</div>
                )}
              </li>
            ))}
          </ul>
        )}
        {user.role === "admin" && (
          <div className="grid md:grid-cols-2 gap-3">
            <Field label="Resource code">
              <input className={inputCls} value={resForm.code} onChange={(e) => setResForm({ ...resForm, code: e.target.value })} />
            </Field>
            <Field label="Title">
              <input className={inputCls} value={resForm.title} onChange={(e) => setResForm({ ...resForm, title: e.target.value })} />
            </Field>
            <Field label="Activity type">
              <select className={inputCls} value={resForm.activity_type} onChange={(e) => setResForm({ ...resForm, activity_type: e.target.value })}>
                {["bridge_module", "lab", "practical", "programming", "project", "assessment", "reading", "review"].map((t) => (
                  <option key={t} value={t}>{t}</option>
                ))}
              </select>
            </Field>
            <Field label="Topics" hint="Comma-separated topics covered by this resource">
              <input className={inputCls} value={resForm.topics} onChange={(e) => setResForm({ ...resForm, topics: e.target.value })} />
            </Field>
            <Field label="Competency codes" hint="Comma-separated codes this resource addresses">
              <input className={inputCls} value={resForm.competency_codes} onChange={(e) => setResForm({ ...resForm, competency_codes: e.target.value })} />
            </Field>
            <Field label="Estimated hours">
              <input type="number" min="0" step="any" className={inputCls} value={resForm.estimated_hours} onChange={(e) => setResForm({ ...resForm, estimated_hours: e.target.value })} />
            </Field>
            <Field label="Validation method" hint="How completion is assessed — completing the activity alone never proves competence">
              <input className={inputCls} value={resForm.validation_method} onChange={(e) => setResForm({ ...resForm, validation_method: e.target.value })} />
            </Field>
            <Field label="Learning objective">
              <input className={inputCls} value={resForm.learning_objective} onChange={(e) => setResForm({ ...resForm, learning_objective: e.target.value })} />
            </Field>
            <Field label="Prerequisites">
              <input className={inputCls} value={resForm.prerequisites} onChange={(e) => setResForm({ ...resForm, prerequisites: e.target.value })} />
            </Field>
            <Field label="Institution scope" hint="Leave blank for an institution-agnostic resource">
              <input className={inputCls} value={resForm.institution} onChange={(e) => setResForm({ ...resForm, institution: e.target.value })} />
            </Field>
            <Field label="Programme scope" hint="Leave blank to apply across programmes">
              <input className={inputCls} value={resForm.programme} onChange={(e) => setResForm({ ...resForm, programme: e.target.value })} />
            </Field>
            <Field label="Curriculum version id" hint="Optional database id; leave blank for a general resource">
              <input type="number" min="1" className={inputCls} value={resForm.curriculum_version_id} onChange={(e) => setResForm({ ...resForm, curriculum_version_id: e.target.value })} />
            </Field>
            <Field label="Authority class" hint="Production provenance for this catalogue entry">
              <select className={inputCls} value={resForm.authority_class} onChange={(e) => setResForm({ ...resForm, authority_class: e.target.value })}>
                <option value="institution_configured">Institution configured</option>
                <option value="university_provided">University provided</option>
              </select>
            </Field>
            <label className="flex items-center gap-2 text-sm min-h-[44px]">
              <input
                type="checkbox"
                checked={resForm.is_illustrative_demo}
                onChange={(e) => setResForm({ ...resForm, is_illustrative_demo: e.target.checked })}
              />
              Illustrative/demo resource (not an official institutional resource)
            </label>
            <div>
              <Button onClick={createResource}>Add resource</Button>
            </div>
          </div>
        )}
      </Card>

      {loading && <LoadingBlock label="Loading recovery plans…" />}

      {!loading && visiblePlans.length === 0 && (
        <EmptyState
          message="No recovery plans yet for this case + analysis. Compute competency gaps first (Eq. 6), then generate a plan (Eq. 7)."
          action={<Button variant="ghost" onClick={() => window.scrollTo({ top: 0, behavior: "smooth" })}>Choose a case</Button>}
        />
      )}

      {!loading && visiblePlans.length > 0 && (
        <div className="space-y-6">
          {visiblePlans.map((p) => {
            const c = cases.find((x) => x.id === p.case_id);
            const { total, completed, inProgress } = planProgress(p);
            const hours = hoursOf(p);
            const sorted = [...p.items].sort((a, b) => {
              const av = a.priority_score != null && Number.isFinite(a.priority_score) ? a.priority_score : -1;
              const bv = b.priority_score != null && Number.isFinite(b.priority_score) ? b.priority_score : -1;
              return bv - av;
            });
            return (
              <Card
                key={p.id}
                title={`Plan #${p.id} — case ${c?.case_code || p.case_id} · analysis #${p.analysis_id ?? "—"}`}
                titleExtra={
                  <span className="flex flex-wrap items-center gap-2">
                    <StatusBadge value={p.status} />
                    <Badge>{p.items.length} items</Badge>
                    {p.created_at && <span className="text-ink-faint">{fmtDate(p.created_at)}</span>}
                  </span>
                }
              >
                {/* Progress + stats strip */}
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
                  <MetricCard
                    label="Activity progress"
                    value={`${completed} / ${total}`}
                    tone={completed === total && total > 0 ? "sage" : "ink"}
                    note={`${inProgress} in progress — completion ≠ validation.`}
                  />
                  <div className="card rounded-sm p-4 border-l-2 border-l-ochre">
                    <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-faint">Completion bar</p>
                    <div className="mt-2 flex h-2.5 rounded-full overflow-hidden border border-rule bg-paper-deep" role="img" aria-label={`${completed} of ${total} activities completed`}>
                      <div className="bg-sage h-full" style={{ width: `${total ? (completed / total) * 100 : 0}%` }} />
                      <div className="bg-ochre h-full" style={{ width: `${total ? (inProgress / total) * 100 : 0}%` }} />
                    </div>
                    <div className="flex gap-3 mt-1.5 text-[10px] text-ink-faint">
                      <span><span className="inline-block w-2 h-2 bg-sage rounded-sm mr-1" />completed</span>
                      <span><span className="inline-block w-2 h-2 bg-ochre rounded-sm mr-1" />in progress</span>
                      <span><span className="inline-block w-2 h-2 bg-paper-deep border border-rule rounded-sm mr-1" />not started</span>
                    </div>
                  </div>
                  <MetricCard
                    label="Estimated time"
                    value={hours.total != null ? `${fmtNum(hours.total, 1)} hrs` : "not estimated"}
                    tone="ochre"
                    note={
                      hours.total == null
                        ? "No item carries an hours estimate."
                        : hours.missing > 0
                          ? `${hours.missing} item(s) without estimate.`
                          : "Sum of item estimates."
                    }
                  />
                  <MetricCard
                    label="Plan status"
                    value={<StatusBadge value={p.status} />}
                    note="Backend plan state — not derived from item completion."
                  />
                </div>

                {p.summary && <p className="text-sm text-ink-soft leading-relaxed mb-2">{p.summary}</p>}
                <div className="mb-4 space-y-2">
                  <InfoNote message="Marking an activity completed tracks study progress only. Competency validation requires the listed validation method and a recorded assessment — completion alone never proves competence." />
                  <p className="text-[11px] text-ink-faint">
                    {p.status === "proposed" && "Proposed — no obligations until assigned faculty authorizes this plan."}
                    {p.status === "authorized" && `Authorized by ${p.authorized_by_username ?? "faculty"}${p.authorized_at ? ` · ${fmtDate(p.authorized_at)}` : ""} — items below are mandatory until validated.`}
                    {p.status === "superseded" && "Superseded by a revised plan — history preserved, no new work accepted here."}
                    {p.pathway_selection_id ? ` · Bound to selected pathway #${p.pathway_selection_id}.` : ""}
                    {p.supersedes_id ? ` · Revises plan #${p.supersedes_id}.` : ""}
                  </p>
                  {canLink && p.status === "proposed" && (
                    <div className="flex flex-wrap gap-2">
                      <Button onClick={() => authorize(p.id)}>Authorize plan (all items mandatory)</Button>
                    </div>
                  )}
                  {canLink && p.status === "authorized" && (
                    <div className="flex flex-wrap gap-2">
                      <Button onClick={() => revise(p.id)}>Propose revision for remaining gaps</Button>
                    </div>
                  )}
                </div>

                {/* Ordered activity list */}
                <ol className="space-y-3">
                  {sorted.map((it, idx) => (
                    <li
                      key={it.id}
                      className="border border-rule rounded-sm bg-white/60 p-4 grid md:grid-cols-[auto_1fr_auto] gap-4 items-start"
                    >
                      <div className="flex md:flex-col items-center gap-2 md:w-16">
                        <span className="font-display text-2xl text-wine leading-none">{idx + 1}</span>
                        <span className="mono text-[11px] text-ink-faint" title="Eq. 7 priority score">
                          P_r {it.priority_score != null ? it.priority_score.toFixed(3) : "—"}
                        </span>
                      </div>
                      <div className="min-w-0 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge tone="wine">{it.activity_type.replace(/_/g, " ")}</Badge>
                          <StatusBadge value={it.completion_status} />
                          {it.mandatory && <Badge tone="wine">mandatory</Badge>}
                        </div>
                        {it.assessment_criteria ? (
                          <p className="text-xs text-ink-soft">
                            <span className="font-semibold">Assessment criteria:</span> {it.assessment_criteria}
                          </p>
                        ) : (
                          <p className="text-xs text-ochre">
                            No assessment criteria configured — faculty must set them before this work can validate a competency.
                          </p>
                        )}
                        {canLink && p.status !== "superseded" && (
                          <ItemCriteriaEditor
                            item={it}
                            onSave={(criteria) => saveCriteria(p.id, it.id, criteria)}
                          />
                        )}
                        <p className="font-semibold text-sm text-ink">{it.title}</p>
                        {it.rationale && <p className="text-xs text-ink-soft">{it.rationale}</p>}
                        {it.learning_objective && (
                          <p className="text-xs text-ink-faint">
                            <span className="font-semibold">Objective:</span> {it.learning_objective}
                          </p>
                        )}
                        {it.prerequisites && (
                          <p className="text-xs text-ink-faint">
                            <span className="font-semibold">Prerequisites:</span> {it.prerequisites}
                          </p>
                        )}
                        <div className="flex flex-wrap gap-x-5 gap-y-1 pt-1">
                          <KeyValue
                            label="Estimated hours"
                            value={it.estimated_hours != null ? <span className="mono">{fmtNum(it.estimated_hours, 1)}</span> : null}
                          />
                          <div className="min-w-0 flex-1">
                            <KeyValue
                              label="Validation requirement"
                              value={it.validation_method || <span className="text-ink-faint italic">not specified</span>}
                            />
                          </div>
                        </div>
                      </div>
                      <div className="w-40">
                        <label className="block text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                          Completion
                        </label>
                        <select
                          className={`${inputCls} text-xs`}
                          value={it.completion_status}
                          disabled={pendingItem === it.id || p.status === "superseded"}
                          onChange={(e) => setStatus(p.id, it.id, e.target.value)}
                          aria-label={`Study progress for ${it.title}`}
                        >
                          <option value="not_started">not started</option>
                          <option value="in_progress">in progress</option>
                          {user.role !== "student" && <option value="completed">completed</option>}
                        </select>
                        {user.role === "student" && (
                          <p className="text-[10px] text-ink-faint mt-1">Completed is recorded by faculty assessment.</p>
                        )}
                        {pendingItem === it.id && <p className="text-[10px] text-ink-faint mt-1">Saving…</p>}
                      </div>
                    </li>
                  ))}
                  {p.items.length === 0 && <EmptyState message="This plan has no activities — competency gaps may be missing or unscored." />}
                </ol>
                <div className="mt-3 flex gap-4">
                  <a className="text-wine text-xs hover:underline" href={`/competencies?case_id=${caseId}&analysis_id=${analysisId}`}>
                    ← Competency Gap Analysis (Eq. 6)
                  </a>
                  <a className="text-wine text-xs hover:underline" href={`/report?case_id=${caseId}&analysis_id=${analysisId}`}>
                    Final case report →
                  </a>
                </div>
              </Card>
            );
          })}
        </div>
      )}

      {/* Phase 3: bridge recovery tasks — submission vs verified are SEPARATE */}
      {caseId && (
        <div className="mt-10 space-y-4">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 className="text-xl font-semibold text-ink">Bridge Recovery Tasks</h2>
              <p className="text-xs text-ink-soft max-w-2xl">
                Students submit against a task; only the assigned faculty member&apos;s latest
                assessment verifies it. Earlier submissions and assessments are kept forever —
                a resubmission never erases history.
              </p>
            </div>
            {canLink && (
              <Button variant="ghost" onClick={() => setLinkOpen((v) => !v)}>
                {linkOpen ? "Close" : "Link bridge task"}
              </Button>
            )}
          </div>

          {linkOpen && canLink && (
            <Card title="Link a bridge task to a competency gap">
              <div className="grid md:grid-cols-2 gap-4">
                <Field label="Competency gap" hint="One unverified task per gap — duplicates get 409">
                  <select className={inputCls} value={linkGap} onChange={(e) => setLinkGap(e.target.value)}>
                    <option value="">No gap (manual task)</option>
                    {gaps.map((g) => (
                      <option key={g.id} value={g.id}>
                        #{g.id} {g.competency_code || `competency ${g.competency_id}`} —{" "}
                        {g.competency_name || g.gap_status}
                      </option>
                    ))}
                  </select>
                </Field>
                <Field label="Title">
                  <input
                    className={inputCls}
                    value={linkTitle}
                    onChange={(e) => setLinkTitle(e.target.value)}
                    placeholder="e.g. Bridge module: Data Structures lab"
                  />
                </Field>
                <Field label="Assessment criteria (rubric)" hint="What the student must satisfy for verification">
                  <textarea
                    className={inputCls}
                    rows={3}
                    value={linkCriteria}
                    onChange={(e) => setLinkCriteria(e.target.value)}
                    placeholder="e.g. Pass a supervised lab covering stacks, queues and trees with ≥ 70%."
                  />
                </Field>
                <div className="space-y-3">
                  <Field label="Rationale (optional)">
                    <input
                      className={inputCls}
                      value={linkRationale}
                      onChange={(e) => setLinkRationale(e.target.value)}
                    />
                  </Field>
                  <label className="flex items-center gap-2 text-xs text-ink-soft">
                    <input
                      type="checkbox"
                      checked={linkMandatory}
                      onChange={(e) => setLinkMandatory(e.target.checked)}
                    />
                    Mandatory — approval is blocked until verified
                  </label>
                </div>
              </div>
              <div className="mt-4">
                <Button
                  onClick={doLink}
                  disabled={taskBusy === "link" || !linkTitle.trim() || !linkCriteria.trim()}
                >
                  {taskBusy === "link" ? "Linking…" : "Link task"}
                </Button>
              </div>
            </Card>
          )}

          {tasksLoading && <LoadingBlock label="Loading bridge tasks…" />}

          {!tasksLoading && tasks.length === 0 && (
            <EmptyState message="No bridge tasks for this case yet. Faculty can link a task to a competency gap above; generated recovery activities appear as tasks once they carry assessment criteria." />
          )}

          {!tasksLoading &&
            tasks.map((t) => {
              const stateTone =
                t.submission_state === "verified"
                  ? "success"
                  : t.submission_state === "assessed_insufficient"
                    ? "danger"
                    : t.submission_state === "awaiting_assessment"
                      ? "warn"
                      : "neutral";
              return (
                <Card
                  key={t.id}
                  title={`Task #${t.id} — ${t.title}`}
                  titleExtra={
                    <span className="flex flex-wrap items-center gap-2">
                      {t.mandatory && <Badge tone="wine">mandatory</Badge>}
                      <Badge tone={stateTone}>
                        {SUBMISSION_STATE_LABEL[t.submission_state] || t.submission_state}
                      </Badge>
                      <StatusBadge value={t.completion_status} />
                      {t.verified && <Badge tone="success">verified</Badge>}
                    </span>
                  }
                >
                  <div className="grid md:grid-cols-2 gap-x-6 gap-y-2 text-xs">
                    <KeyValue
                      label="Competency"
                      value={
                        t.competency_code
                          ? `${t.competency_code} — ${t.competency_name || ""}`
                          : <span className="text-ink-faint italic">not linked</span>
                      }
                    />
                    <KeyValue
                      label="Gap"
                      value={t.gap_id ? `#${t.gap_id}` : <span className="text-ink-faint">—</span>}
                    />
                    <div className="md:col-span-2">
                      <KeyValue
                        label="Assessment criteria"
                        value={t.assessment_criteria || <span className="text-ink-faint italic">none recorded</span>}
                      />
                    </div>
                    {t.validation_method && (
                      <div className="md:col-span-2">
                        <KeyValue label="Validation requirement" value={t.validation_method} />
                      </div>
                    )}
                    {t.rationale && (
                      <div className="md:col-span-2 text-ink-soft">{t.rationale}</div>
                    )}
                  </div>

                  {/* Append-only submission history */}
                  <div className="mt-4 space-y-3">
                    {t.submissions.length === 0 && (
                      <p className="text-xs text-ink-faint">No submissions yet.</p>
                    )}
                    {t.submissions.map((s) => (
                      <div key={s.id} className="border border-rule rounded-sm bg-white/60 p-3">
                        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-faint">
                          <span>
                            Submission #{s.id} by{" "}
                            <span className="font-semibold text-ink-soft">
                              {s.submitted_by_username || `user ${s.submitted_by}`}
                            </span>
                            {s.created_at && <> · {fmtDate(s.created_at)}</>}
                          </span>
                          <span>{s.assessments.length} assessment(s)</span>
                        </div>
                        <p className="text-sm text-ink mt-1 whitespace-pre-wrap">{s.content}</p>
                        {s.attachment_note && (
                          <p className="text-xs text-ink-faint mt-1">Note: {s.attachment_note}</p>
                        )}
                        {s.assessments.map((a) => (
                          <div
                            key={a.id}
                            className={`mt-2 border-l-2 pl-3 py-1 text-xs ${
                              a.outcome === "sufficient" ? "border-sage" : "border-danger"
                            }`}
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              <Badge tone={a.outcome === "sufficient" ? "success" : "danger"}>
                                {a.outcome}
                              </Badge>
                              {a.resubmission_requested && <Badge tone="warn">resubmission requested</Badge>}
                              {a.score != null && <span className="mono">score {fmtNum(a.score, 1)}</span>}
                              <span className="text-ink-faint">
                                by {a.assessed_by_username || `user ${a.assessed_by}`}
                                {a.created_at && <> · {fmtDate(a.created_at)}</>}
                              </span>
                            </div>
                            <p className="text-ink-soft mt-1">{a.explanation}</p>
                          </div>
                        ))}

                        {/* Faculty assessment form — latest assessment decides */}
                        {canLink && !t.verified && (
                          <div className="mt-3 border-t border-rule pt-3">
                            {assessing === s.id ? (
                              <div className="space-y-2">
                                <div className="flex flex-wrap items-center gap-3">
                                  <label className="text-xs text-ink-soft">
                                    Outcome{" "}
                                    <select
                                      className={`${inputCls} text-xs ml-1`}
                                      value={assessOutcome}
                                      onChange={(e) => setAssessOutcome(e.target.value as any)}
                                    >
                                      <option value="sufficient">sufficient</option>
                                      <option value="insufficient">insufficient</option>
                                    </select>
                                  </label>
                                  {assessOutcome === "insufficient" && (
                                    <label className="flex items-center gap-1.5 text-xs text-ink-soft">
                                      <input
                                        type="checkbox"
                                        checked={assessResubmit}
                                        onChange={(e) => setAssessResubmit(e.target.checked)}
                                      />
                                      request resubmission
                                    </label>
                                  )}
                                </div>
                                <Field label="Explanation (required)">
                                  <textarea
                                    className={inputCls}
                                    rows={2}
                                    placeholder="Explanation (required)"
                                    value={assessExplanation}
                                    onChange={(e) => setAssessExplanation(e.target.value)}
                                  />
                                </Field>
                                <div className="flex gap-2">
                                  <Button
                                    onClick={() => doAssess(s.id)}
                                    disabled={taskBusy === `assess-${s.id}` || !assessExplanation.trim()}
                                  >
                                    {taskBusy === `assess-${s.id}` ? "Saving…" : "Record assessment"}
                                  </Button>
                                  <Button variant="ghost" onClick={() => setAssessing(null)}>
                                    Cancel
                                  </Button>
                                </div>
                              </div>
                            ) : (
                              <Button variant="ghost" onClick={() => setAssessing(s.id)}>
                                Assess this submission
                              </Button>
                            )}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>

                  {/* Student (or admin) submission form */}
                  {canSubmit && !t.verified && (
                    <div className="mt-4 border-t border-rule pt-3">
                      {submittingFor === t.id ? (
                        <div className="space-y-2">
                          <Field label="Work completed against the assessment criteria (required)">
                            <textarea
                              className={inputCls}
                              rows={3}
                              placeholder="Describe the work you completed against the assessment criteria (required)"
                              value={submitContent}
                              onChange={(e) => setSubmitContent(e.target.value)}
                            />
                          </Field>
                          <Field label="Attachment note (optional)">
                            <input
                              className={inputCls}
                              placeholder="Attachment note (optional) — file path / repository link"
                              value={submitNote}
                              onChange={(e) => setSubmitNote(e.target.value)}
                            />
                          </Field>
                          <div className="flex gap-2">
                            <Button
                              onClick={() => doSubmit(t.id)}
                              disabled={taskBusy === `submit-${t.id}` || !submitContent.trim()}
                            >
                              {taskBusy === `submit-${t.id}` ? "Submitting…" : "Submit work"}
                            </Button>
                            <Button variant="ghost" onClick={() => setSubmittingFor(null)}>
                              Cancel
                            </Button>
                          </div>
                        </div>
                      ) : (
                        <Button variant="ghost" onClick={() => setSubmittingFor(t.id)}>
                          {t.submission_count > 0 ? "Submit again" : "Submit work"}
                        </Button>
                      )}
                    </div>
                  )}
                </Card>
              );
            })}

          <div className="flex gap-4">
            <a className="text-wine text-xs hover:underline" href="/decisions">
              Final decision queue →
            </a>
          </div>
        </div>
      )}
    </div>
  );
}
