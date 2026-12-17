import { FormEvent, ReactNode, useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  ArrowRight,
  CheckCircle2,
  FileUp,
  History,
  Inbox,
  Plus,
  Send,
  UserCheck,
} from "lucide-react";
import {
  AuthUser,
  CaseDecisionView,
  CaseEvent,
  CaseSubmission,
  CurriculumYearOption,
  Decision,
  curriculumApi,
  decisionsApi,
  RecoveryTask,
  recoveryApi,
  StudentCase,
  studentsApi,
  usersApi,
} from "../lib/api";
import StudentResult from "./StudentResult";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  InfoNote,
  MetricCard,
  PageHeader,
  StatusBadge,
  SuccessNote,
  fmtDate,
  inputCls,
} from "../components/ui";
import CaseProgress from "../components/CaseProgress";
import CaseDocuments from "../components/CaseDocuments";
import ReviewPacket from "../components/ReviewPacket";
import PreliminaryGrades from "../components/PreliminaryGrades";
import { deriveNextAction, deriveProgress } from "../lib/progress";

const SUBMITTED_LIKE = new Set(["submitted", "open", "analysed", "awaiting_review"]);

function newCode(): string {
  return `APP-${Math.random().toString(36).slice(2, 7).toUpperCase()}`;
}

const TASK_STATE: Record<
  RecoveryTask["submission_state"],
  { label: string; tone: string }
> = {
  not_submitted: { label: "Not submitted", tone: "neutral" },
  awaiting_assessment: { label: "Submitted — awaiting assessment", tone: "info" },
  assessed_insufficient: { label: "Needs another attempt", tone: "danger" },
  verified: { label: "Verified complete", tone: "success" },
};

export default function Applications({ user }: { user: AuthUser }) {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [events, setEvents] = useState<CaseEvent[]>([]);
  const [submissions, setSubmissions] = useState<CaseSubmission[]>([]);
  const [tasks, setTasks] = useState<RecoveryTask[] | null>(null);
  const [decView, setDecView] = useState<CaseDecisionView | null>(null);
  const [faculty, setFaculty] = useState<AuthUser[]>([]);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");

  const [showNew, setShowNew] = useState(false);
  const [docVersion, setDocVersion] = useState(0);
  // Guided student wizard: step lives in the URL (?step=1..5) so a student
  // can leave and resume exactly where they were. Drafts persist server-side.
  const [curricula, setCurricula] = useState<CurriculumYearOption[]>([]);
  const [stuForm, setStuForm] = useState({
    institution: "",
    programme: "",
    sourceId: 0,
    targetId: 0,
    abc_id: "",
  });
  const [stuErr, setStuErr] = useState("");
  const [propForm, setPropForm] = useState({ sourceId: 0, targetId: 0 });
  const [preferenceNote, setPreferenceNote] = useState("");
  const [form, setForm] = useState({
    case_code: newCode(),
    name_or_alias: "",
    previous_institution: "",
    target_institution: "",
    programme: "B.Tech Computer Science",
    abc_id: "",
  });
  const [submitNotes, setSubmitNotes] = useState("");
  const [correctionReason, setCorrectionReason] = useState("");
  const [assignTo, setAssignTo] = useState("");
  const [taskDrafts, setTaskDrafts] = useState<Record<number, string>>({});

  // Selection lives in the URL: reopening or refreshing a case keeps context.
  const caseParam = searchParams.get("case_id") || "";
  const selected = useMemo(
    () => cases.find((c) => String(c.id) === caseParam) ?? null,
    [cases, caseParam],
  );

  const selectCase = useCallback(
    (id: number | null) => {
      setSearchParams(
        (prev) => {
          const p = new URLSearchParams(prev);
          if (id) p.set("case_id", String(id));
          else p.delete("case_id");
          return p;
        },
        { replace: false },
      );
    },
    [setSearchParams],
  );

  const stepParam = Number(searchParams.get("step") || "1");
  const step = Number.isFinite(stepParam) && stepParam >= 1 && stepParam <= 5 ? stepParam : 1;
  const goStep = useCallback(
    (n: number) => {
      setSearchParams(
        (prev) => {
          const p = new URLSearchParams(prev);
          p.set("step", String(Math.min(5, Math.max(1, n))));
          return p;
        },
        { replace: false },
      );
      window.scrollTo({ top: 0, behavior: "smooth" });
    },
    [setSearchParams],
  );

  const load = useCallback(() => {
    studentsApi
      .list()
      .then(setCases)
      .catch((e) => setErr(e.message));
  }, []);

  useEffect(() => {
    curriculumApi
      .years()
      .then((list) => {
        setCurricula(list);
        setStuForm((prev) => {
          if (prev.institution || !list.length) return prev;
          const first = list[0];
          return {
            ...prev,
            institution: first.university || "",
            programme: first.programme || "",
          };
        });
      })
      .catch(() => setCurricula([]));
  }, []);

  // Institution -> programme -> curriculum version choices, all from
  // stored academic data (nothing typed, nothing hard-coded).
  const institutions = useMemo(
    () => [...new Set(curricula.map((v) => v.university || "").filter(Boolean))],
    [curricula],
  );
  const programmesFor = (institution: string) =>
    [...new Set(curricula.filter((v) => (v.university || "") === institution).map((v) => v.programme))];
  const versionsFor = (institution: string, programme: string) =>
    curricula
      .filter((v) => (v.university || "") === institution && v.programme === programme)
      .sort((a, b) => a.year - b.year);
  const versionLabel = (v: CurriculumYearOption) =>
    `${v.year} curriculum${v.title_original && v.title_original !== String(v.year) ? ` — ${v.title_original}` : ""}`;

  const loadDetail = useCallback((id: number) => {
    setTasks(null);
    setDecView(null);
    studentsApi.events(id).then(setEvents).catch(() => setEvents([]));
    studentsApi.submissions(id).then(setSubmissions).catch(() => setSubmissions([]));
    recoveryApi
      .caseTasks(id)
      .then((r) => setTasks(r.tasks))
      .catch(() => setTasks(null));
    decisionsApi
      .caseView(id)
      .then(setDecView)
      .catch(() => setDecView(null));
  }, []);

  useEffect(() => {
    load();
    if (user.role === "admin") {
      usersApi
        .list("faculty")
        .then(setFaculty)
        .catch(() => setFaculty([]));
    }
  }, [load, user.role]);

  useEffect(() => {
    if (selected) {
      setPropForm({
        sourceId: selected.source_curriculum_version_id ?? 0,
        targetId: selected.target_curriculum_version_id ?? 0,
      });
      setPreferenceNote(selected.pathway_preference_note ?? "");
    }
  }, [selected?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (selected) loadDetail(selected.id);
    else {
      setEvents([]);
      setSubmissions([]);
      setTasks(null);
      setDecView(null);
    }
  }, [selected, loadDetail]);

  const flash = (msg: string) => {
    setErr("");
    setOk(msg);
  };

  const createCase = async (e: FormEvent) => {
    e.preventDefault();
    setErr("");
    setOk("");
    try {
      const created = await studentsApi.create({
        ...form,
        case_code: form.case_code.trim(),
        abc_id: form.abc_id.trim() ? form.abc_id.trim() : null,
      });
      setShowNew(false);
      setForm({ ...form, case_code: newCode(), name_or_alias: "", abc_id: "" });
      flash(
        created.status === "draft"
          ? `Application ${created.case_code} created as a draft. Submit it when ready.`
          : `Case ${created.case_code} created.`
      );
      selectCase(created.id);
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  // Student creation: no case code, no free-typed institution/programme.
  // The server generates the reference and stores the selections as
  // PROPOSED curricula (formal pinning stays a reviewer action); invalid
  // combinations (same version both ends, cross-programme, ...) are
  // rejected server-side and shown next to the field.
  const createStudentApplication = async (e: FormEvent) => {
    e.preventDefault();
    setStuErr("");
    setErr("");
    setOk("");
    if (!stuForm.institution) return setStuErr("Please choose your institution.");
    if (!stuForm.programme) return setStuErr("Please choose your programme.");
    if (!stuForm.sourceId) return setStuErr("Please choose your previous curriculum.");
    if (!stuForm.targetId) return setStuErr("Please choose your new curriculum.");
    if (stuForm.sourceId === stuForm.targetId)
      return setStuErr("Your previous and new curricula must be different. You are moving to a newer curriculum.");
    const source = curricula.find((v) => v.id === stuForm.sourceId);
    const target = curricula.find((v) => v.id === stuForm.targetId);
    if (!source || !target) return setStuErr("That curriculum selection is no longer available. Please choose again.");
    try {
      const created = await studentsApi.create({
        name_or_alias: user.full_name || user.username,
        previous_institution: stuForm.institution,
        target_institution: stuForm.institution,
        programme: stuForm.programme,
        discipline: "",
        source_curriculum_version: source.title_original || String(source.year),
        target_curriculum_version: target.title_original || String(target.year),
        source_curriculum_version_id: source.id,
        target_curriculum_version_id: target.id,
        abc_id: stuForm.abc_id.trim() ? stuForm.abc_id.trim() : null,
      });
      setShowNew(false);
      flash("Application started. Step 1 is saved — continue whenever you are ready.");
      // One atomic navigation: two sequential setSearchParams calls in the
      // same tick would each read the pre-navigation params and drop one key.
      setSearchParams({ case_id: String(created.id), step: "1" });
      load();
    } catch (ex: any) {
      setStuErr(ex.message || "Could not start your application. Please check your choices and try again.");
    }
  };

  const saveProposedCurriculum = async () => {
    if (!selected) return;
    setErr("");
    setOk("");
    if (!propForm.sourceId || !propForm.targetId) {
      setErr("Please choose both your previous curriculum and your new curriculum.");
      return;
    }
    if (propForm.sourceId === propForm.targetId) {
      setErr("Your previous and new curricula must be different.");
      return;
    }
    try {
      await studentsApi.setProposedCurriculum(selected.id, {
        source_curriculum_version_id: propForm.sourceId,
        target_curriculum_version_id: propForm.targetId,
      });
      flash("Saved. Faculty will confirm this selection during review.");
      load();
    } catch (ex: any) {
      setErr(ex.message || "Could not save your curriculum choices.");
    }
  };

  const savePreferenceNote = async () => {
    if (!selected) return;
    const note = preferenceNote.trim();
    if (note.length > 500) {
      setErr("Your pathway note must be 500 characters or fewer.");
      return;
    }
    setErr("");
    setOk("");
    try {
      await studentsApi.update(selected.id, {
        pathway_preference_note: note || null,
      });
      flash("Saved. Faculty can read this note, but it does not change eligibility or ranking.");
      load();
    } catch (ex: any) {
      setErr(ex.message || "Could not save your pathway note.");
    }
  };

  const run = async (fn: () => Promise<unknown>, msg: string) => {
    setErr("");
    setOk("");
    try {
      await fn();
      flash(msg);
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const doSubmit = (c: StudentCase) =>
    run(async () => {
      await studentsApi.submit(c.id, { notes: submitNotes || undefined });
      setSubmitNotes("");
    }, `Application ${c.case_code} submitted — the review team has been notified.`);

  const doResubmit = (c: StudentCase) =>
    run(async () => {
      await studentsApi.submit(c.id, { notes: submitNotes || "Resubmitted after correction." });
      setSubmitNotes("");
    }, `Application ${c.case_code} resubmitted — your response was recorded.`);

  const doCorrection = (c: StudentCase) =>
    run(async () => {
      await studentsApi.requestCorrection(c.id, correctionReason);
      setCorrectionReason("");
    }, `Correction requested on ${c.case_code}.`);

  const doAssign = (c: StudentCase) =>
    run(async () => {
      await studentsApi.assign(c.id, Number(assignTo));
    }, `Reviewer assigned to ${c.case_code}.`);

  const submitTask = async (task: RecoveryTask) => {
    const content = (taskDrafts[task.id] || "").trim();
    if (!content) return;
    setErr("");
    setOk("");
    try {
      await recoveryApi.submitTask(task.id, { content });
      setTaskDrafts((p) => ({ ...p, [task.id]: "" }));
      flash(`Work submitted for “${task.title}” — the reviewer will assess it.`);
      if (selected) loadDetail(selected.id);
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const canRequestCorrection =
    (user.role === "admin" || user.role === "faculty") &&
    selected &&
    SUBMITTED_LIKE.has(selected.status);

  // ----- derived view for the selected case -------------------------------
  const progressInput = selected
    ? {
        caseRow: selected,
        events,
        tasks,
        latestDecision: decView?.latest ?? null,
        terminal: decView?.terminal ?? null,
        ready: decView?.ready ?? null,
        recoveryIncomplete: (decView?.recovery.mandatory_incomplete ?? 0) > 0,
      }
    : null;
  const progress = progressInput ? deriveProgress(progressInput) : null;
  const nextAction = progressInput ? deriveNextAction(progressInput) : null;

  const latestDecision: Decision | null = decView?.latest ?? null;
  const showDecision =
    Boolean(decView && decView.decisions.length > 0 && latestDecision);

  const nextFor = (c: StudentCase): string => {
    if (c.status === "draft") return "Finish and submit your draft";
    if (c.status === "action_required") return "Respond to the correction request";
    if (c.status === "approved" || c.status === "declined") return "Decision published — view the report";
    if (!c.assigned_faculty_id) return "Waiting on the document check";
    return "Waiting on the academic review";
  };
  const whoFor = (c: StudentCase): string => {
    if (c.status === "draft" || c.status === "action_required") return "You (student)";
    if (c.status === "approved" || c.status === "declined") return "Nobody — final";
    return c.assigned_faculty_id ? "Faculty reviewer" : "Review team";
  };

  // ----- list view: search + status filter + KPI strip --------------------
  const [q, setQ] = useState("");
  const [statusFilter, setStatusFilter] = useState<
    "all" | "action" | "review" | "final"
  >("all");

  const kpi = {
    total: cases.length,
    action: cases.filter((c) => c.status === "draft" || c.status === "action_required").length,
    review: cases.filter((c) => SUBMITTED_LIKE.has(c.status)).length,
    final: cases.filter((c) => c.status === "approved" || c.status === "declined").length,
  };

  const filtered = cases.filter((c) => {
    const needle = q.trim().toLowerCase();
    const matchesQ =
      !needle ||
      c.case_code.toLowerCase().includes(needle) ||
      (c.name_or_alias ?? "").toLowerCase().includes(needle);
    const matchesS =
      statusFilter === "all" ||
      (statusFilter === "action" &&
        (c.status === "draft" || c.status === "action_required")) ||
      (statusFilter === "review" && SUBMITTED_LIKE.has(c.status)) ||
      (statusFilter === "final" &&
        (c.status === "approved" || c.status === "declined"));
    return matchesQ && matchesS;
  });

  // Guided wizard applies to the owning student's editable application.
  // Submitted/final student cases and all staff cases keep the existing
  // detail layout below (tasks, decision, history unchanged).
  const studentEditable =
    user.role === "student" &&
    !!selected &&
    (selected.status === "draft" || selected.status === "action_required");
  const WIZARD_STEPS = [
    "Your Studies",
    "Upload Marksheets",
    "Check Your Information",
    "See Your Expected Result",
    "Submit for Faculty Review",
  ];
  const WIZARD_NEXT = [
    "Continue to upload marksheets",
    "Continue to check your information",
    "Continue to expected result",
    "Continue to submit",
  ];

  return (
    <div>
      <PageHeader
        title={user.role === "student" ? "My Application" : "Applications"}
        subtitle={
          user.role === "student"
            ? "Your credit-transfer applications: current status, what happens next, who acts next, and one clear action."
            : user.role === "faculty"
              ? "Cases assigned to you: review and request corrections."
              : "All applications: assign reviewers and follow every case."
        }
        actions={
          (user.role === "student" || user.role === "admin") && (
            <Button onClick={() => setShowNew((v) => !v)}>
              <span className="inline-flex items-center gap-1.5">
                <Plus className="w-4 h-4" /> New application
              </span>
            </Button>
          )
        }
      />

      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      {showNew && user.role === "student" && (
        <Card className="mb-6">
          <h2 className="text-lg font-semibold text-ink mb-1">Start my application</h2>
          <p className="text-sm text-ink-soft mb-4">
            Step 1 — Your Studies. Choose from lists of curricula your
            university actually offers. Your application reference is created
            for you automatically, and faculty confirm your choices during
            review. You can stop and resume any time.
          </p>
          {stuErr && <ErrorNote message={stuErr} />}
          {curricula.length === 0 ? (
            <EmptyState message="Curricula are not available yet. Please check back later or contact the office — no application was created." />
          ) : (
            <form onSubmit={createStudentApplication} className="grid md:grid-cols-2 gap-x-6" noValidate>
              <Field label="Your institution">
                <select
                  className={inputCls}
                  value={stuForm.institution}
                  aria-label="Your institution"
                  onChange={(e) => {
                    const institution = e.target.value;
                    const progs = programmesFor(institution);
                    setStuForm({
                      ...stuForm,
                      institution,
                      programme: progs[0] || "",
                      sourceId: 0,
                      targetId: 0,
                    });
                  }}
                >
                  {institutions.map((name) => (
                    <option key={name} value={name}>{name}</option>
                  ))}
                </select>
              </Field>
              <Field label="Your programme">
                <select
                  className={inputCls}
                  value={stuForm.programme}
                  aria-label="Your programme"
                  onChange={(e) =>
                    setStuForm({ ...stuForm, programme: e.target.value, sourceId: 0, targetId: 0 })
                  }
                >
                  {programmesFor(stuForm.institution).map((p) => (
                    <option key={p} value={p}>{p}</option>
                  ))}
                </select>
              </Field>
              <Field label="Your previous curriculum" hint="The curriculum you studied under before.">
                <select
                  className={inputCls}
                  value={stuForm.sourceId || ""}
                  aria-label="Your previous curriculum"
                  onChange={(e) => setStuForm({ ...stuForm, sourceId: Number(e.target.value) })}
                >
                  <option value="" disabled>Choose your previous curriculum…</option>
                  {versionsFor(stuForm.institution, stuForm.programme).map((v) => (
                    <option key={v.id} value={v.id}>{versionLabel(v)}</option>
                  ))}
                </select>
              </Field>
              <Field label="Your new curriculum" hint="The curriculum you want to join now.">
                <select
                  className={inputCls}
                  value={stuForm.targetId || ""}
                  aria-label="Your new curriculum"
                  onChange={(e) => setStuForm({ ...stuForm, targetId: Number(e.target.value) })}
                >
                  <option value="" disabled>Choose your new curriculum…</option>
                  {versionsFor(stuForm.institution, stuForm.programme).map((v) => (
                    <option key={v.id} value={v.id}>{versionLabel(v)}</option>
                  ))}
                </select>
              </Field>
              <Field label="ABC ID (optional)" hint="12-digit Academic Bank of Credits ID. Leave blank if you do not have one.">
                <input
                  className={inputCls}
                  value={stuForm.abc_id}
                  onChange={(e) =>
                    setStuForm({ ...stuForm, abc_id: e.target.value.replace(/\D/g, "").slice(0, 12) })
                  }
                  placeholder="Example: 123456789012"
                  inputMode="numeric"
                  autoComplete="off"
                  spellCheck={false}
                  maxLength={12}
                />
              </Field>
              <div className="flex items-end gap-2 pb-3">
                <Button type="submit">Start my application</Button>
                <Button variant="ghost" onClick={() => setShowNew(false)}>Cancel</Button>
              </div>
            </form>
          )}
        </Card>
      )}

      {showNew && user.role !== "student" && (
        <Card className="mb-6">
          <h2 className="text-lg font-semibold text-ink mb-3">New application</h2>
          <form onSubmit={createCase} className="grid md:grid-cols-2 gap-x-6">
            <Field label="Case code" hint="Unique reference for this application.">
              <input
                className={inputCls}
                value={form.case_code}
                onChange={(e) => setForm({ ...form, case_code: e.target.value })}
                required
              />
            </Field>
            <Field label="Name / alias">
              <input
                className={inputCls}
                value={form.name_or_alias}
                onChange={(e) => setForm({ ...form, name_or_alias: e.target.value })}
                placeholder="Student name or alias"
                required
              />
            </Field>
            <Field label="Previous institution">
              <input
                className={inputCls}
                value={form.previous_institution}
                onChange={(e) =>
                  setForm({ ...form, previous_institution: e.target.value })
                }
                required
              />
            </Field>
            <Field label="Target institution">
              <input
                className={inputCls}
                value={form.target_institution}
                onChange={(e) => setForm({ ...form, target_institution: e.target.value })}
                required
              />
            </Field>
            <Field label="Programme">
              <input
                className={inputCls}
                value={form.programme}
                onChange={(e) => setForm({ ...form, programme: e.target.value })}
                required
              />
            </Field>
            <Field label="ABC ID (optional)" hint="12-digit Academic Bank of Credits ID. Leave blank if you do not have one.">
              <input
                className={inputCls}
                value={form.abc_id}
                onChange={(e) =>
                  setForm({ ...form, abc_id: e.target.value.replace(/\D/g, "").slice(0, 12) })
                }
                placeholder="Example: 123456789012"
                inputMode="numeric"
                autoComplete="off"
                spellCheck={false}
                maxLength={12}
              />
            </Field>
            <div className="flex items-end gap-2 pb-3">
              <Button type="submit">Create</Button>
              <Button variant="ghost" onClick={() => setShowNew(false)}>
                Cancel
              </Button>
            </div>
          </form>
          <p className="text-xs text-ink-faint">
            "Administrator-created cases enter the submitted review queue directly."
          </p>
        </Card>
      )}

      {/* ================= DETAIL (context preserved via ?case_id=) ========== */}
      {selected && progress && nextAction && (
        <div className="space-y-6 mb-6">
          {/* --- contextual next-action card: ONE clear primary action ------ */}
          <Card>
            {/* Detail header: context breadcrumb, case identity, status rail. */}
            <div className="flex flex-wrap items-start justify-between gap-3 pb-3 border-b border-rule">
              <div className="min-w-0">
                <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-ink-faint">
                  <Link to="/applications" className="text-wine hover:underline">
                    {user.role === "student" ? "My Applications" : "Applications"}
                  </Link>
                  <span className="mx-1.5 text-ink-faint">/</span>
                  Case detail
                </p>
                <h2 className="text-xl font-semibold text-ink mt-1 break-all">
                  {selected.case_code}
                </h2>
                <p className="text-sm text-ink-soft mt-0.5">
                  {selected.name_or_alias} · {selected.previous_institution} →{" "}
                  {selected.target_institution}
                </p>
              </div>
              <div className="flex items-center gap-2">
                <StatusBadge value={selected.status} />
                <Button variant="ghost" onClick={() => selectCase(null)}>
                  Close
                </Button>
              </div>
            </div>

            <div id="next-action" className="mt-4 rounded-sm border border-violet/40 bg-violet/5 p-4">
              <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-wine mb-2">
                Next action
              </p>
              <div className="flex items-start gap-3">
                <span
                  className={`mt-0.5 inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full ${
                    nextAction.kind === "decided"
                      ? "bg-sage text-white"
                      : nextAction.kind === "wait"
                        ? "bg-navy text-white"
                        : "bg-violet text-white"
                  }`}
                  aria-hidden
                >
                  {nextAction.kind === "decided" ? (
                    <CheckCircle2 className="w-4 h-4" />
                  ) : nextAction.kind === "wait" ? (
                    <ArrowRight className="w-4 h-4" />
                  ) : (
                    <Send className="w-4 h-4" />
                  )}
                </span>
                <div className="min-w-0 flex-1">
                  <p className="font-semibold text-ink">{nextAction.title}</p>
                  <p className="text-sm text-ink-soft mt-0.5 whitespace-pre-line">
                    {nextAction.detail}
                  </p>
                  <p className="text-xs text-ink-faint mt-1">{nextAction.who}</p>

                  {nextAction.kind === "submit" && user.role === "student" && !studentEditable && (
                    <div className="mt-3">
                      <Field label="Submission notes (optional)">
                        <textarea
                          className={inputCls}
                          rows={2}
                          value={submitNotes}
                          onChange={(e) => setSubmitNotes(e.target.value)}
                          placeholder="Anything the reviewer should know"
                        />
                      </Field>
                      <Button onClick={() => doSubmit(selected)}>
                        <span className="inline-flex items-center gap-1.5">
                          <Send className="w-4 h-4" />
                          Submit application
                        </span>
                      </Button>
                    </div>
                  )}

                  {nextAction.kind === "correct" && user.role === "student" && (
                    <div className="mt-3">
                      <Field label="Your response to the reviewer">
                        <textarea
                          className={inputCls}
                          rows={2}
                          value={submitNotes}
                          onChange={(e) => setSubmitNotes(e.target.value)}
                          placeholder="How you addressed the correction"
                        />
                      </Field>
                      <div className="flex flex-wrap gap-2">
                        <Button onClick={() => doResubmit(selected)}>
                          <span className="inline-flex items-center gap-1.5">
                            <Send className="w-4 h-4" />
                            Resubmit
                          </span>
                        </Button>
                        <Link
                          to={`/applications?case_id=${selected.id}&step=3`}
                          className="inline-flex min-h-[44px] items-center gap-1.5 text-sm font-semibold px-4 py-2 rounded-sm border border-rule text-ink-soft hover:bg-paper-deep focus-visible:outline-2 focus-visible:outline-violet"
                        >
                          <FileUp className="w-4 h-4" />
                          Check and fix my information
                        </Link>
                      </div>
                    </div>
                  )}
                </div>
              </div>
            </div>

            {selected.status === "action_required" && selected.correction_reason && (
              <div className="mt-3 rounded-sm border border-wine/40 bg-wine/5 px-3 py-2 text-sm">
                <span className="font-semibold text-wine">Reviewer request: </span>
                <span className="italic">“{selected.correction_reason}”</span>
              </div>
            )}
          </Card>

          {/* --- progress diagram ------------------------------------------ */}
          <Card>
            <CaseProgress progress={progress} />
          </Card>

          {/* --- guided student wizard (editable student application)------- */}
          {studentEditable && selected && (
            <Card>
              <h2 className="text-lg font-semibold text-ink mb-1">
                Finish your application in 5 steps
              </h2>
              <p className="text-sm text-ink-soft mb-4">
                Your progress is saved automatically — you can leave and come
                back any time. You do not need to finish a step perfectly
                before looking at the next one.
              </p>
              <ol className="flex flex-wrap gap-2 mb-5" aria-label="Application steps">
                {WIZARD_STEPS.map((label, i) => {
                  const n = i + 1;
                  const active = step === n;
                  return (
                    <li key={label}>
                      <button
                        type="button"
                        onClick={() => goStep(n)}
                        aria-current={active ? "step" : undefined}
                        aria-label={`Step ${n}: ${label}`}
                        className={`inline-flex min-h-[44px] items-center gap-2 rounded-sm px-3 py-2 text-sm font-semibold border focus-visible:outline-2 focus-visible:outline-violet ${
                          active
                            ? "bg-navy text-white border-navy"
                            : n < step
                              ? "bg-violet/10 text-ink border-violet/40"
                              : "bg-white text-ink-soft border-rule hover:border-navy"
                        }`}
                      >
                        <span
                          className={`inline-flex h-6 w-6 items-center justify-center rounded-full text-xs ${
                            active ? "bg-white text-navy" : "bg-paper-deep text-ink"
                          }`}
                          aria-hidden
                        >
                          {n}
                        </span>
                        {label}
                      </button>
                    </li>
                  );
                })}
              </ol>

              {step === 1 && (
                <div>
                  <h3 className="font-semibold mb-2">Step 1 — Your Studies</h3>
                  <p className="text-sm text-ink-soft mb-4">
                    Confirm where you studied before and the curriculum you
                    want to join. Faculty confirm this selection during
                    review — it is not final yet.
                  </p>
                  <dl className="grid sm:grid-cols-2 gap-x-6 gap-y-2 text-sm mb-4">
                    <div>
                      <dt className="text-ink-faint">Name</dt>
                      <dd className="font-medium">{selected.name_or_alias}</dd>
                    </div>
                    <div>
                      <dt className="text-ink-faint">Previous institution</dt>
                      <dd className="font-medium">{selected.previous_institution || "—"}</dd>
                    </div>
                    <div>
                      <dt className="text-ink-faint">Programme</dt>
                      <dd className="font-medium">{selected.programme || "—"}</dd>
                    </div>
                    <div>
                      <dt className="text-ink-faint">New curriculum institution</dt>
                      <dd className="font-medium">{selected.target_institution || "—"}</dd>
                    </div>
                  </dl>
                  {selected.curriculum_pin_status === "pinned" ? (
                    <p className="text-sm text-ink-soft border border-rule rounded-sm px-3 py-2">
                      Your curricula are confirmed by faculty: previous{" "}
                      <strong>{selected.source_curriculum_version || "—"}</strong>, new{" "}
                      <strong>{selected.target_curriculum_version || "—"}</strong>. They
                      can no longer be changed here.
                    </p>
                  ) : (
                    <>
                      <div className="grid md:grid-cols-2 gap-x-6">
                        <Field label="Your previous curriculum">
                          <select
                            className={inputCls}
                            value={propForm.sourceId || ""}
                            aria-label="Your previous curriculum"
                            onChange={(e) => setPropForm({ ...propForm, sourceId: Number(e.target.value) })}
                          >
                            <option value="" disabled>Choose your previous curriculum…</option>
                            {versionsFor(selected.previous_institution || "", selected.programme || "").map((v) => (
                              <option key={v.id} value={v.id}>{versionLabel(v)}</option>
                            ))}
                          </select>
                        </Field>
                        <Field label="Your new curriculum">
                          <select
                            className={inputCls}
                            value={propForm.targetId || ""}
                            aria-label="Your new curriculum"
                            onChange={(e) => setPropForm({ ...propForm, targetId: Number(e.target.value) })}
                          >
                            <option value="" disabled>Choose your new curriculum…</option>
                            {versionsFor(selected.previous_institution || "", selected.programme || "").map((v) => (
                              <option key={v.id} value={v.id}>{versionLabel(v)}</option>
                            ))}
                          </select>
                        </Field>
                      </div>
                      <p className="text-xs text-ink-faint mb-3">
                        Only curricula of your programme at your institution
                        are listed. Combinations that do not belong together
                        are refused automatically.
                      </p>
                      <Button onClick={saveProposedCurriculum}>Save my studies</Button>
                      {selected.curriculum_pin_status === "proposed" && (
                        <p className="text-sm text-ink-soft mt-3">
                          Currently selected (waiting for faculty confirmation):
                          previous <strong>{selected.source_curriculum_version || "—"}</strong>, new{" "}
                          <strong>{selected.target_curriculum_version || "—"}</strong>.
                        </p>
                      )}
                    </>
                  )}
                  <div className="mt-6 border-t border-rule pt-4">
                    <Field
                      label="Any pathway preference to share? (optional)"
                      hint="Up to 500 characters. This is context for faculty and never changes eligibility, feasibility or ranking."
                    >
                      <textarea
                        className={inputCls}
                        rows={3}
                        maxLength={500}
                        value={preferenceNote}
                        onChange={(e) => setPreferenceNote(e.target.value)}
                        placeholder="For example, a timetable constraint or preferred bridge format."
                        aria-label="Pathway preference for faculty"
                      />
                    </Field>
                    <div className="flex flex-wrap items-center gap-3 mt-2">
                      <Button
                        variant="ghost"
                        onClick={savePreferenceNote}
                        disabled={
                          !["draft", "action_required"].includes(selected.status)
                        }
                      >
                        Save pathway note
                      </Button>
                      <span className="text-xs text-ink-faint">
                        {preferenceNote.trim().length}/500 characters
                      </span>
                    </div>
                    {!["draft", "action_required"].includes(selected.status) && (
                      <p className="text-xs text-ink-faint mt-2">
                        Your application is no longer editable. The saved note remains visible to faculty.
                      </p>
                    )}
                  </div>
                </div>
              )}

              {step === 2 && (
                <div>
                  <h3 className="font-semibold mb-2">Step 2 — Upload Marksheets</h3>
                  <p className="text-sm text-ink-soft mb-3">
                    Upload one marksheet per semester. We read the subjects
                    and grades automatically — you will only check what we
                    could not read clearly.
                  </p>
                  <CaseDocuments
                    caseId={selected.id}
                    onAttached={() => {
                      setDocVersion((v) => v + 1);
                      load();
                    }}
                  />
                </div>
              )}

              {step === 3 && (
                <div>
                  <h3 className="font-semibold mb-2">Step 3 — Check Your Information</h3>
                  <PreliminaryGrades
                    key={docVersion}
                    caseId={selected.id}
                    onConfirmed={() => goStep(4)}
                  />
                </div>
              )}

              {step === 4 && (
                <div>
                  <h3 className="font-semibold mb-2">Step 4 — See Your Expected Result</h3>
                  <StudentResult user={user} embeddedCaseId={selected.id} />
                </div>
              )}

              {step === 5 && (
                <div>
                  <h3 className="font-semibold mb-2">Step 5 — Submit for Faculty Review</h3>
                  <dl className="grid sm:grid-cols-2 gap-x-6 gap-y-2 text-sm mb-4">
                    <div>
                      <dt className="text-ink-faint">Student</dt>
                      <dd className="font-medium">{selected.name_or_alias}</dd>
                    </div>
                    <div>
                      <dt className="text-ink-faint">Reference</dt>
                      <dd className="font-medium">{selected.case_code}</dd>
                    </div>
                    <div>
                      <dt className="text-ink-faint">Previous studies</dt>
                      <dd className="font-medium">
                        {selected.previous_institution || "—"} · {selected.programme || "—"} ·{" "}
                        {selected.source_curriculum_version || "not selected yet"}
                      </dd>
                    </div>
                    <div>
                      <dt className="text-ink-faint">Your new curriculum</dt>
                      <dd className="font-medium">
                        {selected.target_institution || "—"} ·{" "}
                        {selected.target_curriculum_version || "not selected yet"}
                        {selected.curriculum_pin_status === "proposed" ? " (waiting for faculty confirmation)" : ""}
                      </dd>
                    </div>
                  </dl>
                  <p className="text-sm text-ink-soft mb-3">
                    Your expected result (Step 4) stays an estimate until
                    faculty verify your marksheets. After you submit, faculty
                    review your studies, may ask you to correct something, and
                    an authorized person publishes your approved study plan.
                    You can watch this under <strong className="text-ink">Updates</strong>.
                  </p>
                  <Field label="Anything faculty should know? (optional)">
                    <textarea
                      className={inputCls}
                      rows={2}
                      value={submitNotes}
                      onChange={(e) => setSubmitNotes(e.target.value)}
                      placeholder="For example, a marksheet page that is hard to read."
                    />
                  </Field>
                  <div className="flex flex-wrap gap-2 mt-2">
                    <Button
                      onClick={() =>
                        selected.status === "action_required" ? doResubmit(selected) : doSubmit(selected)
                      }
                    >
                      <span className="inline-flex items-center gap-1.5">
                        <Send className="w-4 h-4" />
                        {selected.status === "action_required"
                          ? "Resubmit for faculty review"
                          : "Submit for faculty review"}
                      </span>
                    </Button>
                    <Button variant="ghost" onClick={() => goStep(1)}>
                      Back to Step 1 to make changes
                    </Button>
                  </div>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2 mt-6 pt-4 border-t border-rule">
                {step > 1 && (
                  <Button variant="ghost" onClick={() => goStep(step - 1)}>
                    Back — {WIZARD_STEPS[step - 2]}
                  </Button>
                )}
                {step < 5 && (
                  <Button onClick={() => goStep(step + 1)}>
                    {WIZARD_NEXT[step - 1]} <ArrowRight className="w-4 h-4 ml-1" aria-hidden />
                  </Button>
                )}
                <span className="text-xs text-ink-faint ml-auto" role="status">
                  Step {step} of 5 · saved on this device's application
                </span>
              </div>
            </Card>
          )}

          {/* --- My Tasks --------------------------------------------------- */}
          <Card
            title="My Tasks"
            titleExtra={
              <span className="text-ink-faint">
                requested work · prior feedback · one action each
              </span>
            }
          >
            {(() => {
              const items: ReactNode[] = [];
              if (selected.status === "action_required" && selected.correction_reason) {
                items.push(
                  <div
                    key="correction"
                    className="border border-violet/40 bg-violet/5 rounded-sm p-4 space-y-2"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge tone="danger">Correction requested</Badge>
                      <span className="text-sm font-semibold text-ink">
                        Respond to the reviewer’s request
                      </span>
                    </div>
                    <p className="text-xs text-ink-soft">
                      <span className="font-semibold">Prior feedback: </span>
                      <span className="italic">“{selected.correction_reason}”</span>
                    </p>
                    <Button
                      onClick={() =>
                        window.scrollTo({ top: 0, behavior: "smooth" })
                      }
                    >
                      Respond now <ArrowRight className="w-3.5 h-3.5" />
                    </Button>
                  </div>,
                );
              }
              if (tasks && tasks.length > 0) {
                for (const t of tasks) {
                  const st = TASK_STATE[t.submission_state];
                  const latestSub = t.submissions.length
                    ? t.submissions[t.submissions.length - 1]
                    : undefined;
                  const assessments = latestSub?.assessments ?? [];
                  const latestAssessment = assessments.length
                    ? assessments[assessments.length - 1]
                    : undefined;
                  items.push(
                    <div key={t.id} className="border border-rule rounded-sm p-4 space-y-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge tone={st.tone}>{st.label}</Badge>
                        <span className="text-sm font-semibold text-ink">{t.title}</span>
                        {t.mandatory && <Badge tone="wine">mandatory</Badge>}
                      </div>
                      {t.rationale && (
                        <p className="text-xs text-ink-soft">{t.rationale}</p>
                      )}
                      {t.competency_code && (
                        <p className="text-[11px] text-ink-faint">
                          Addresses competency {t.competency_name || t.competency_code}
                          {t.plan_status ? ` · plan ${t.plan_status.replace(/_/g, " ")}` : ""}
                        </p>
                      )}
                      {t.assessment_criteria ? (
                        <p className="text-xs text-ink-soft">
                          <span className="font-semibold">How you will be assessed: </span>
                          {t.assessment_criteria}
                        </p>
                      ) : (
                        <p className="text-xs text-ochre">
                          Assessment criteria are not configured yet — your submission
                          can be reviewed, but it cannot yet validate this competency.
                        </p>
                      )}
                      {t.competency_validation_status === "validated" && (
                        <p className="text-xs text-sage flex items-center gap-1">
                          <CheckCircle2 className="w-3.5 h-3.5" aria-hidden />
                          Competency validated by faculty assessment.
                        </p>
                      )}
                      {t.competency_validation_status === "still_gap" && !t.verified && (
                        <p className="text-xs text-ink-soft">
                          This competency still needs work — see the feedback below and submit an improved attempt.
                        </p>
                      )}
                      {latestAssessment && (
                        <p className="text-xs text-ink-soft">
                          <span className="font-semibold">
                            {latestAssessment.outcome === "sufficient"
                              ? "Verified: "
                              : "Feedback: "}
                          </span>
                          <span className="italic">
                            “{latestAssessment.explanation}”
                          </span>
                          {latestAssessment.assessed_by_username &&
                            ` — ${latestAssessment.assessed_by_username}`}
                        </p>
                      )}
                      {t.submission_state === "awaiting_assessment" && latestSub && (
                        <p className="text-xs text-ink-faint">
                          Submitted {fmtDate(latestSub.created_at)} — waiting for the
                          reviewer to assess it.
                        </p>
                      )}
                      {t.submission_state === "verified" && (
                        <p className="text-xs text-sage flex items-center gap-1">
                          <CheckCircle2 className="w-3.5 h-3.5" aria-hidden />
                          Verified completion — no further action needed.
                        </p>
                      )}
                      {(t.submission_state === "not_submitted" ||
                        t.submission_state === "assessed_insufficient") &&
                        user.role === "student" && (
                          <div>
                            <Field
                              label={
                                t.submission_state === "not_submitted"
                                  ? "Your work"
                                  : "Your improved submission"
                              }
                            >
                              <textarea
                                className={inputCls}
                                rows={2}
                                value={taskDrafts[t.id] ?? ""}
                                onChange={(e) =>
                                  setTaskDrafts((p) => ({ ...p, [t.id]: e.target.value }))
                                }
                                placeholder={
                                  t.assessment_criteria
                                    ? `Must satisfy: ${t.assessment_criteria}`
                                    : t.validation_method
                                      ? `Must satisfy: ${t.validation_method}`
                                      : "Describe or attach your work"
                                }
                              />
                            </Field>
                            <Button
                              disabled={!(taskDrafts[t.id] || "").trim()}
                              onClick={() => submitTask(t)}
                            >
                              Submit work
                            </Button>
                          </div>
                        )}
                    </div>,
                  );
                }
              }
              if (items.length === 0) {
                return (
                  <EmptyState message="No open tasks — nothing is waiting on you right now." />
                );
              }
              return <div className="space-y-3">{items}</div>;
            })()}
          </Card>

          {/* --- Case documents (marksheet / evidence uploads) -------------- */}
          {/* Editable student cases use the wizard above (Steps 2–3 host
              these same components); staff and submitted student cases
              keep the direct cards here. */}
          {!studentEditable && (
            <>
              <CaseDocuments
                caseId={selected.id}
                onAttached={() => setDocVersion((v) => v + 1)}
              />
              <PreliminaryGrades key={docVersion} caseId={selected.id} />
              <ReviewPacket caseId={selected.id} />
            </>
          )}

          {/* --- Final decision (published outcome first) -------------------- */}
          {showDecision && latestDecision && (
            <Card
              title="Final decision"
              titleExtra={
                <span className="text-ink-faint">
                  frozen snapshot · published {fmtDate(latestDecision.published_at)}
                </span>
              }
            >
              <div className="flex flex-wrap items-center gap-3 mb-3">
                <Badge
                  tone={
                    latestDecision.decision === "approved"
                      ? "success"
                      : latestDecision.decision === "declined"
                        ? "danger"
                        : "warn"
                  }
                >
                  {latestDecision.decision}
                </Badge>
                <span className="text-sm text-ink-soft">
                  {latestDecision.decision === "approved"
                    ? `Re-entry semester: ${latestDecision.reentry_semester ?? "—"}`
                    : latestDecision.decision === "returned"
                      ? "Returned for review — not a final decision."
                      : "Not approved."}
                </span>
              </div>
              <p className="text-sm text-ink mb-4">
                <span className="font-semibold">Reason: </span>
                {latestDecision.reason ||
                  (latestDecision.decision === "approved"
                    ? "Approved under the published policy thresholds."
                    : "See the full report for the detailed rationale.")}
              </p>

              <div className="grid grid-cols-2 md:grid-cols-3 gap-3 mb-4">
                <MetricCard
                  label="Recognized credits"
                  value={latestDecision.recognized_total}
                  tone="sage"
                  note="Granted by this decision (course-level)."
                />
                <MetricCard
                  label="Candidate credits"
                  value={
                    latestDecision.credits.candidate != null
                      ? latestDecision.credits.candidate
                      : "—"
                  }
                  tone="ochre"
                  note="Potential transfer — never added to recognized."
                />
                <MetricCard
                  label="Re-entry semester"
                  value={latestDecision.reentry_semester ?? "—"}
                  tone="ink"
                  note="Semester you re-enter the target programme."
                />
              </div>

              {latestDecision.recognized_items.length > 0 && (
                <div className="overflow-x-auto">
                <table className="data w-full mb-4">
                  <thead>
                    <tr>
                      <th>Recognized course</th>
                      <th className="text-right">Credits</th>
                      <th>Basis</th>
                    </tr>
                  </thead>
                  <tbody>
                    {latestDecision.recognized_items.map((r, i) => (
                      <tr key={i}>
                        <td className="text-xs">
                          {r.course_code ? `${r.course_code} — ` : ""}
                          {r.course_title || "target course"}
                        </td>
                        <td className="text-xs text-right mono">{r.credits}</td>
                        <td className="text-[11px] text-ink-faint">{r.basis || "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-4">
                <a
                  className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider px-4 py-2 rounded-sm bg-wine text-white hover:bg-wine-soft"
                  href={decisionsApi.finalPdfUrl(selected.id)}
                >
                  Download final report (PDF)
                </a>
                <span className="text-[11px] text-ink-faint">
                  {latestDecision.has_snapshot
                    ? "Snapshot stored — this report never changes, even after new analyses."
                    : "Snapshot missing — contact the office."}
                </span>
              </div>
            </Card>
          )}

          {/* --- history + submissions -------------------------------------- */}
          <div className="grid lg:grid-cols-2 gap-6">
            <Card>
              <div className="flex items-center gap-2 mb-2">
                <History className="w-4 h-4 text-wine" aria-hidden />
                <h3 className="text-[15px] font-bold text-ink">
                  Case history (append-only)
                </h3>
              </div>
              {events.length === 0 ? (
                <p className="text-sm text-ink-faint">No events yet.</p>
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

            <Card>
              <h3 className="text-[15px] font-bold text-ink mb-2">
                Retained submissions ({submissions.length})
              </h3>
              {submissions.length === 0 ? (
                <p className="text-sm text-ink-faint">Nothing submitted yet.</p>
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

          {/* --- staff review actions --------------------------------------- */}
          {canRequestCorrection && (
            <Card title="Review actions">
              <div className="border border-rule rounded-sm p-3 bg-white/60">
                <Field label="Reason for correction">
                  <textarea
                    className={inputCls}
                    rows={2}
                    value={correctionReason}
                    onChange={(e) => setCorrectionReason(e.target.value)}
                    placeholder="What must the student clarify or fix?"
                  />
                </Field>
                <div className="flex flex-wrap gap-2">
                  <Button
                    variant="ghost"
                    disabled={!correctionReason.trim()}
                    onClick={() => doCorrection(selected)}
                  >
                    Request correction
                  </Button>
                  <Button
                    variant="ghost"
                    onClick={() =>
                      navigate(`/faculty-workspace?case_id=${selected.id}`)
                    }
                  >
                    Open faculty workspace →
                  </Button>
                </div>
              </div>
            </Card>
          )}

          {user.role === "admin" && faculty.length > 0 && (
            <Card title="Assign a reviewer">
              <Field label="Assign faculty reviewer">
                <div className="flex gap-2">
                  <select
                    className={inputCls}
                    value={assignTo}
                    onChange={(e) => setAssignTo(e.target.value)}
                  >
                    <option value="">Choose reviewer…</option>
                    {faculty.map((f) => (
                      <option key={f.id} value={f.id}>
                        {f.full_name || f.username}
                      </option>
                    ))}
                  </select>
                  <Button variant="ghost" disabled={!assignTo} onClick={() => doAssign(selected)}>
                    <span className="inline-flex items-center gap-1.5">
                      <UserCheck className="w-4 h-4" /> Assign
                    </span>
                  </Button>
                </div>
              </Field>
            </Card>
          )}
        </div>
      )}

      {!selected && (
        <EmptyState
          message="Choose an application below to see its progress, tasks and decision."
        />
      )}

      {/* ================= CASE LIST (list template) ====================== */}
      <Card>
        <div className="flex items-center gap-2 mb-3">
          <Inbox className="w-4 h-4 text-wine" aria-hidden />
          <h2 className="text-lg font-semibold text-ink">
            {user.role === "faculty" ? "Assigned cases" : "Case list"}
          </h2>
          <span className="text-xs text-ink-faint ml-auto">
            server-filtered to your access
          </span>
        </div>

        {/* search + status filter */}
        <div className="flex flex-wrap items-end gap-x-4 gap-y-2 mb-3">
          <Field label="Search">
            <input
              className={inputCls}
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="Case code or name…"
              style={{ minWidth: 220 }}
            />
          </Field>
          <Field label="Show">
            <select
              className={inputCls}
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as typeof statusFilter)}
              style={{ minWidth: 190 }}
            >
              <option value="all">All cases ({kpi.total})</option>
              <option value="action">Needs action ({kpi.action})</option>
              <option value="review">In review ({kpi.review})</option>
              <option value="final">Final ({kpi.final})</option>
            </select>
          </Field>
        </div>

        {/* KPI strip */}
        <div className="flex flex-wrap gap-2 mb-3" aria-label="Case counts">
          {(
            [
              ["Total", kpi.total],
              ["Needs action", kpi.action],
              ["In review", kpi.review],
              ["Final", kpi.final],
            ] as const
          ).map(([label, value]) => (
            <span
              key={label}
              className="inline-flex items-center gap-1.5 rounded-sm border border-rule bg-paper px-2.5 py-1"
            >
              <span className="mono text-sm font-semibold text-ink">{value}</span>
              <span className="text-xs text-ink-soft">{label}</span>
            </span>
          ))}
        </div>

        {cases.length === 0 ? (
          <EmptyState message="Cases you own or are assigned to appear here." />
        ) : filtered.length === 0 ? (
          <EmptyState message="No cases match your search or filter — clear them to see every case." />
        ) : (
          <div className="overflow-x-auto">
            <table className="data w-full text-sm">
              <thead>
                <tr className="text-left text-xs uppercase tracking-wider text-ink-faint border-b border-rule">
                  <th className="py-2 pr-3">Code</th>
                  <th className="py-2 pr-3">Name</th>
                  <th className="py-2 pr-3">Status</th>
                  <th className="py-2 pr-3">What happens next</th>
                  <th className="py-2 pr-3">Who acts next</th>
                  <th className="py-2">Action</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((c) => (
                  <tr
                    key={c.id}
                    onClick={() => selectCase(c.id)}
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        selectCase(c.id);
                      }
                    }}
                    aria-selected={selected?.id === c.id}
                    className={`border-b border-rule/60 cursor-pointer hover:bg-violet/5 focus-visible:outline-2 focus-visible:outline-violet ${
                      selected?.id === c.id ? "bg-violet/10" : ""
                    }`}
                  >
                    <td className="py-2 pr-3 mono text-xs">{c.case_code}</td>
                    <td className="py-2 pr-3">{c.name_or_alias}</td>
                    <td className="py-2 pr-3">
                      <StatusBadge value={c.status} />
                      {c.status === "action_required" && (
                        <span className="block text-[11px] text-wine mt-0.5">
                          correction requested
                        </span>
                      )}
                    </td>
                    <td className="py-2 pr-3 text-xs text-ink-soft">{nextFor(c)}</td>
                    <td className="py-2 pr-3 text-xs text-ink-soft">{whoFor(c)}</td>
                    <td className="py-2">
                      <Button variant="ghost" onClick={() => selectCase(c.id)}>
                        {c.status === "draft"
                          ? "Resume draft"
                          : c.status === "action_required"
                            ? "Respond"
                            : "Open"}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="text-[11px] text-ink-faint mt-3">
          Showing {filtered.length} of {cases.length} case(s) — opening a case keeps
          it selected across this page: refresh or navigate back and the same case
          is waiting ({user.role === "student" ? "your cases" : "your access"}).
        </p>
      </Card>
    </div>
  );
}
