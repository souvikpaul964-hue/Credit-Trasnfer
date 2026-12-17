import { useEffect, useState } from "react";
import {
  api,
  curriculumApi,
  recordsApi,
  studentsApi,
  AcademicRecordRow,
  AuthUser,
  Course,
  CurriculumVersionDetail,
  CurriculumYearOption,
  EvidenceReviewWorkspace,
  MarksheetPreview,
  StudentCase,
} from "../lib/api";
import { useSemesterAttach } from "../hooks/useSemesterAttach";
import { useRecordsSummary } from "../hooks/useCreditMetrics";
import {
  CreditCategorySection,
  CreditMetricStrip,
  CREDIT_METRIC_ORDER,
} from "../components/credit";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  InfoNote,
  PageHeader,
  SuccessNote,
  inputCls,
} from "../components/ui";

export default function Records({ user }: { user: AuthUser }) {
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [courses, setCourses] = useState<Course[]>([]);
  const [records, setRecords] = useState<AcademicRecordRow[]>([]);
  const [err, setErr] = useState("");
  const [form, setForm] = useState({ case_id: "", role: "source", verified: false });

  // Marksheet evidence preview / controlled import.
  const [preview, setPreview] = useState<MarksheetPreview | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [importBusy, setImportBusy] = useState(false);
  const [importNote, setImportNote] = useState("");
  const [importMsg, setImportMsg] = useState("");
  const [importError, setImportError] = useState("");
  const [confirmedCodes, setConfirmedCodes] = useState<string[]>([]);

  // Course-wise evidence review (human review / rejection / attestation).
  // Phase 2: the reviewer / attesting officer identity comes from the
  // authenticated session — the server records it, the UI never asks for it.
  const [reviewWs, setReviewWs] = useState<EvidenceReviewWorkspace | null>(null);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [reviewNote, setReviewNote] = useState("");
  const [attestInstitution, setAttestInstitution] = useState("");
  const [attestReference, setAttestReference] = useState("");
  const [reviewMsg, setReviewMsg] = useState("");
  const [reviewErr, setReviewErr] = useState("");

  // Cascading Year -> Semester picker (curriculum DB relationships).
  const [years, setYears] = useState<CurriculumYearOption[]>([]);
  const [yearsLoading, setYearsLoading] = useState(true);
  const [detail, setDetail] = useState<CurriculumVersionDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [yearId, setYearId] = useState("");
  const [semesterId, setSemesterId] = useState("");

  const load = () => {
    studentsApi.list().then(setCases);
    api.get<Course[]>("/courses").then(setCourses);
    recordsApi
      .list()
      .then(setRecords)
      .catch((e) => setErr(e.message));
  };
  useEffect(load, []);

  const loadReview = async () => {
    const caseId = Number(form.case_id);
    if (!caseId) {
      setReviewErr("Select a case first.");
      return;
    }
    setReviewBusy(true);
    setReviewErr("");
    setReviewMsg("");
    try {
      setReviewWs(await recordsApi.evidenceReviewWorkspace(caseId));
    } catch (e) {
      setReviewErr(e instanceof Error ? e.message : String(e));
    } finally {
      setReviewBusy(false);
    }
  };

  const doReview = async (
    recordId: number,
    decision: "human_reviewed" | "rejected",
  ) => {
    setReviewBusy(true);
    setReviewErr("");
    setReviewMsg("");
    try {
      const res = await recordsApi.reviewEvidence(recordId, {
        decision,
        note: reviewNote.trim() || null,
      });
      setReviewMsg(
        res.status === "already_recorded"
          ? `Already recorded (${res.state}) — no duplicate entry created.`
          : `Recorded: ${res.state} (was ${res.previous_state ?? "—"}), reviewer ${res.reviewer}, revision ${res.evidence_revision ?? "—"}.`,
      );
      await loadReview();
    } catch (e) {
      setReviewErr(e instanceof Error ? e.message : String(e));
    } finally {
      setReviewBusy(false);
    }
  };

  const doAttest = async (recordId: number) => {
    if (!attestInstitution.trim() || !attestReference.trim()) {
      setReviewErr(
        "Institutional attestation needs the institution and a reference — the attesting officer is your signed-in session.",
      );
      return;
    }
    setReviewBusy(true);
    setReviewErr("");
    setReviewMsg("");
    try {
      const res = await recordsApi.attestEvidence(recordId, {
        institution: attestInstitution.trim(),
        attestation_reference: attestReference.trim(),
        note: reviewNote.trim() || null,
      });
      setReviewMsg(
        res.status === "already_recorded"
          ? "This attestation was already recorded — no duplicate created."
          : `Institutional attestation recorded (${res.state}).`,
      );
      await loadReview();
    } catch (e) {
      setReviewErr(e instanceof Error ? e.message : String(e));
    } finally {
      setReviewBusy(false);
    }
  };

  // Bulk attach flow: API -> wrapper (recordsApi) -> hook -> UI.
  const attachState = useSemesterAttach(load);

  const runPreview = async () => {
    const caseId = Number(form.case_id);
    if (!caseId) {
      setImportError("Select a case first.");
      return;
    }
    setPreviewBusy(true);
    setImportError("");
    setImportMsg("");
    try {
      const data = await recordsApi.marksheetPreview(caseId);
      setPreview(data);
      setConfirmedCodes(
        (data.matches ?? []).filter((m) => m.importable).map((m) => m.course_code),
      );
    } catch (e) {
      setImportError(e instanceof Error ? e.message : String(e));
    } finally {
      setPreviewBusy(false);
    }
  };

  const runImport = async () => {
    const caseId = Number(form.case_id);
    if (!caseId) {
      setImportError("Select a case first.");
      return;
    }
    setImportBusy(true);
    setImportError("");
    setImportMsg("");
    try {
      const res = await recordsApi.importMarksheetEvidence({
        case_id: caseId,
        confirmed_codes: confirmedCodes,
        note: importNote.trim() || null,
      });
      setImportMsg(
        `Imported ${res.imported} transcription(s); skipped ${res.skipped_existing} already imported, ${res.skipped_unconfirmed} not confirmed, ${res.blocked} blocked by conflicts.`,
      );
      const data = await recordsApi.marksheetPreview(caseId);
      setPreview(data);
      setConfirmedCodes(
        (data.matches ?? []).filter((m) => m.importable).map((m) => m.course_code),
      );
      load();
    } catch (e) {
      setImportError(e instanceof Error ? e.message : String(e));
    } finally {
      setImportBusy(false);
    }
  };

  useEffect(() => {
    let cancelled = false;
    if (!yearId) {
      setDetail(null);
      setDetailLoading(false);
      return;
    }
    setDetailLoading(true);
    setErr("");
    curriculumApi
      .versionDetail(Number(yearId))
      .then((d) => {
        if (!cancelled) setDetail(d);
      })
      .catch((e) => {
        if (!cancelled) setErr(e.message);
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [yearId]);

  useEffect(() => {
    curriculumApi
      .years()
      .then(setYears)
      .catch((e) => setErr(e.message))
      .finally(() => setYearsLoading(false));
  }, []);

  const semesters = detail?.semesters ?? [];
  const semester = semesters.find((s) => String(s.id) === semesterId) || null;
  const semesterCourses = semester?.courses ?? [];
  const attachableCount = semesterCourses.filter((c) => c.course_version_id != null).length;

  // Credit-category view of the attached records (read-only, advisory).
  const summaryState = useRecordsSummary(null);

  const onYearChange = (v: string) => {
    setYearId(v);
    setSemesterId("");
    attachState.reset();
  };
  const onSemesterChange = (v: string) => {
    setSemesterId(v);
    attachState.reset();
  };

  const confirmAttach = async () => {
    if (!form.case_id || !semesterId || attachableCount === 0 || attachState.busy) return;
    const chosen = cases.find((x) => String(x.id) === form.case_id);
    const ok = confirm(
      `Attach ${attachableCount} course(s) from ${detail?.year ?? ""} · Semester ${semester?.number}` +
        `${semester?.label ? ` (${semester.label})` : ""} to ${chosen?.case_code ?? "the selected case"}` +
        ` as "${form.role}"${form.verified ? ", marked VERIFIED" : " (unverified)"}?\n\n` +
        `Existing records are skipped, never overwritten. No grades, marks, completion status ` +
        `or marksheet evidence are created.`
    );
    if (!ok) return;
    await attachState.attach(
      Number(form.case_id),
      Number(semesterId),
      form.role as "source" | "target",
      form.verified
    );
  };

  const r = attachState.result;
  const summary = r
    ? `${r.attached} records attached, ${r.existed} already existed, ${r.failed} failed. (${r.semester})`
    : "";

  return (
    <div>
      <PageHeader
        title="Academic Records"
        subtitle="Attach an entire semester's courses to a student case in one step. Choose case, role, curriculum year and semester — every linked course is attached with duplicate protection. No grades, verification or evidence are invented."
        actions={
          <a href="/api/records/export/csv" className="text-xs font-semibold uppercase tracking-wider px-4 py-2 min-h-[44px] rounded-sm border border-rule text-ink-soft hover:bg-paper-deep inline-flex items-center gap-1">
            Export CSV
          </a>
        }
      />
      {err && <ErrorNote message={err} />}

      {/* Credit-category view — credit-bearing, zero-credit audit and GPC
          courses are kept in strictly separate sections and never merged
          into a single credit total. */}
      {summaryState.error && (
        <div className="mb-6">
          <ErrorNote message={summaryState.error} />
        </div>
      )}

      <Card
        className="mb-6"
        title="Credit categories"
          titleExtra={
            <span className="text-[11px] text-ink-faint font-normal">
              {summaryState.data
                ? `${summaryState.data.counts.credit_bearing} credit-bearing · ${
                    summaryState.data.counts.zero_credit_audit
                  } audit · ${summaryState.data.counts.gpc} GPC · ${
                    summaryState.data.counts.unclassified_zero_credit
                  } flagged`
                : "loading…"}
            </span>
          }
        >
          <p className="text-xs text-ink-soft mb-3">
            A course is credit-bearing only when its stored credit value is above zero. Zero-credit
            courses are split into explicitly marked audit courses and GPC / qualifying courses; a
            zero-credit course without an explicit marker is flagged for manual review and is never
            assumed to be an audit. Workload hours are shown separately and are never treated as
            credits.
          </p>
          {summaryState.data ? (
            <>
              <div className="flex flex-wrap gap-2 mb-4 text-[11px]">
                <Badge tone="success">credit-bearing: {summaryState.data.counts.credit_bearing}</Badge>
                <Badge tone="wine">zero-credit audit: {summaryState.data.counts.zero_credit_audit}</Badge>
                <Badge tone="info">GPC / qualifying: {summaryState.data.counts.gpc}</Badge>
                <Badge tone="warn">flagged for review: {summaryState.data.counts.unclassified_zero_credit}</Badge>
              </div>
              {summaryState.data.classification_review.length > 0 && (
                <div className="mb-3">
                  <InfoNote
                    message={
                      <>
                        <p className="font-semibold mb-1">Manual classification review required</p>
                        <ul className="list-disc pl-4 space-y-0.5">
                          {summaryState.data.classification_review.map((r) => (
                            <li key={r.record_id}>
                              <span className="mono">{r.course_code ?? `#${r.record_id}`}</span> —{" "}
                              {r.review_reasons.join("; ")}
                            </li>
                          ))}
                        </ul>
                      </>
                    }
                  />
                </div>
              )}
            </>
          ) : (
            <p className="text-xs text-ink-faint">Loading credit categories…</p>
          )}
        </Card>

      <div className="grid lg:grid-cols-3 gap-6">
        <Card title="Attach semester records">
          <Field label="Student case">
            <select className={inputCls} value={form.case_id} onChange={(e) => setForm({ ...form, case_id: e.target.value })}>
              <option value="">Select…</option>
              {cases
                .filter((c) => !c.is_illustrative_demo)
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.case_code} — {c.name_or_alias}
                  </option>
                ))}
            </select>
          </Field>
          <Field label="Role">
            <select className={inputCls} value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}>
              <option value="source">source (prior learning)</option>
              <option value="target">target (programme requirement)</option>
            </select>
          </Field>

          <Field label="Curriculum year">
            <select className={inputCls} value={yearId} onChange={(e) => onYearChange(e.target.value)} disabled={yearsLoading}>
              <option value="">{yearsLoading ? "Loading years…" : "Select year…"}</option>
              {years.map((y) => (
                <option key={y.id} value={y.id}>
                  {y.year} — {y.title_original}
                </option>
              ))}
            </select>
          </Field>

          <Field label="Semester">
            <select
              className={inputCls}
              value={semesterId}
              onChange={(e) => onSemesterChange(e.target.value)}
              disabled={!yearId || detailLoading}
            >
              <option value="">
                {!yearId ? "Select a year first…" : detailLoading ? "Loading semesters…" : "Select semester…"}
              </option>
              {semesters.map((s) => (
                <option key={s.id} value={s.id}>
                  Semester {s.number}
                  {s.label ? ` — ${s.label}` : ""}
                </option>
              ))}
            </select>
          </Field>

          {detailLoading && <p className="text-xs text-ink-faint mb-3">Loading curriculum…</p>}

          {semester && !detailLoading && (
            <div className="mb-3 border border-rule bg-paper-deep/40 rounded-sm px-3 py-2 text-xs text-ink-soft">
              <p className="font-semibold">
                {detail?.year} · Semester {semester.number}
                {semester.label ? ` — ${semester.label}` : ""}
              </p>
              <p className="mt-1">
                <strong>{attachableCount}</strong> of {semesterCourses.length} course(s) will be
                attached as <strong>{form.role}</strong>
                {form.verified ? ", marked verified" : " (unverified)"}.
              </p>
              {semesterCourses.length - attachableCount > 0 && (
                <p className="text-ink-faint mt-0.5">
                  {semesterCourses.length - attachableCount} course(s) without a linked curriculum
                  version cannot be attached and will be reported as failed.
                </p>
              )}
            </div>
          )}

          {semesterId && !detailLoading && attachableCount === 0 && (
            <div className="mb-3">
              <EmptyState message="No courses with a linked curriculum version are available in this semester." />
            </div>
          )}

          <label className="flex items-center gap-2 text-sm mb-3">
            <input
              type="checkbox"
              checked={form.verified}
              onChange={(e) => setForm({ ...form, verified: e.target.checked })}
              disabled={!semesterId}
            />
            Mark attached records as verified
          </label>

          <Button
            onClick={confirmAttach}
            disabled={
              !form.case_id ||
              !semesterId ||
              attachableCount === 0 ||
              attachState.busy ||
              detailLoading
            }
          >
            {attachState.busy ? "Attaching…" : "Attach Semester Records"}
          </Button>

          {attachState.busy && (
            <p className="text-xs text-ink-faint mt-2">Attaching semester records…</p>
          )}
          {attachState.error && (
            <div className="mt-3">
              <ErrorNote message={attachState.error} />
            </div>
          )}
          {r && r.failed > 0 && (
            <div className="mt-3">
              <ErrorNote message={summary} />
            </div>
          )}
          {r && r.failed === 0 && r.attached > 0 && (
            <div className="mt-3">
              <SuccessNote message={summary} />
            </div>
          )}
          {r && r.failed === 0 && r.attached === 0 && (
            <div className="mt-3">
              <InfoNote message={summary} />
            </div>
          )}

          <p className="text-xs text-ink-faint mt-3">
            Bulk attach creates record links only — grades, marks, completion status and marksheet
            evidence are never invented, and existing records are never overwritten. Verification
            is opt-in: records are unverified unless you tick the checkbox.
          </p>
        </Card>

        <Card title="Marksheet evidence (grade cards)" className="lg:col-span-2">
          <p className="text-xs text-ink-soft mb-3 leading-relaxed">
            Preview links the stored 2023 grade-card transcription to this case&apos;s SOURCE
            records by exact course code, curriculum year, semester and printed credits.
            Import stores the transcribed grade exactly as printed and labels it
            "marksheet-transcribed" — it never marks a record verified, never invents a
            grade and never approves credit.
          </p>
          <div className="flex flex-wrap items-end gap-2">
            <Button variant="ghost" disabled={previewBusy} onClick={runPreview}>
              {previewBusy ? "Loading preview…" : "Preview marksheet evidence"}
            </Button>
            <Field label="Import note (optional)">
              <input
                className={inputCls}
                value={importNote}
                placeholder="Context for this import (recorded with your session identity)"
                onChange={(e) => setImportNote(e.target.value)}
              />
            </Field>
            <Button
              variant="primary"
              disabled={importBusy || !preview || confirmedCodes.length === 0}
              onClick={runImport}
            >
              {importBusy ? "Importing…" : "Import confirmed transcriptions"}
            </Button>
          </div>

          {importError ? (
            <div className="mt-3">
              <ErrorNote message={importError} />
            </div>
          ) : null}
          {importMsg && !importError ? (
            <div className="mt-3">
              <SuccessNote message={importMsg} />
            </div>
          ) : null}

          {preview && !preview.available ? (
            <p className="mt-3 text-xs text-ink-faint">{preview.message}</p>
          ) : null}

          {preview?.available ? (
            <div className="mt-4 space-y-3">
              <div className="flex flex-wrap gap-2 text-xs">
                <Badge tone="success">
                  {preview.totals?.importable_count ?? 0} exact match(es)
                </Badge>
                <Badge tone="neutral">
                  {preview.totals?.matchable_credit_total ?? 0} printed credits matchable
                </Badge>
                <Badge tone="wine">{preview.totals?.conflict_count ?? 0} conflict(s)</Badge>
                <Badge tone="neutral">
                  {preview.totals?.already_imported_count ?? 0} already imported
                </Badge>
                <Badge tone="neutral">
                  {preview.totals?.excluded_audit_count ?? 0} zero-credit audit(s) excluded
                </Badge>
              </div>
              <p className="text-[11px] text-ink-faint">
                {preview.expected_matches} graded subject(s) printed on the grade cards. Evidence
                states: course attached → marksheet-transcribed → human-reviewed →
                institution-verified. Each state must be reached explicitly.
              </p>
              <div className="overflow-x-auto">
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Import</th>
                      <th>Printed code</th>
                      <th>Course</th>
                      <th>Sem</th>
                      <th>Grade</th>
                      <th>Credit</th>
                      <th>Status</th>
                      <th>Issues</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(preview.matches ?? []).length === 0 && (
                      <tr>
                        <td colSpan={8} className="text-xs italic text-ink-faint py-4">
                          No matches found in this file.
                        </td>
                      </tr>
                    )}
                    {(preview.matches ?? []).map((m) => (
                      <tr key={`${m.course_code}-${m.record_id ?? "none"}`}>
                        <td>
                          <input
                            type="checkbox"
                            disabled={!m.importable}
                            checked={confirmedCodes.includes(m.course_code)}
                            onChange={(e) =>
                              setConfirmedCodes((prev) =>
                                e.target.checked
                                  ? [...prev, m.course_code]
                                  : prev.filter((c) => c !== m.course_code),
                              )
                            }
                          />
                        </td>
                        <td className="mono text-xs">{m.course_code}</td>
                        <td className="text-xs">{m.record_course_name ?? m.course_name}</td>
                        <td className="text-xs">{m.semester}</td>
                        <td className="text-xs">
                          {m.printed_grade ?? "—"}
                          {m.printed_grade_point != null ? ` (${m.printed_grade_point})` : ""}
                        </td>
                        <td className="text-xs">{m.printed_credit ?? "—"}</td>
                        <td>
                          <Badge
                            tone={
                              m.status === "exact_match"
                                ? "success"
                                : m.status === "already_imported"
                                  ? "neutral"
                                  : "wine"
                            }
                          >
                            {m.status.replace(/_/g, " ")}
                          </Badge>
                        </td>
                        <td className="text-[11px] text-ink-faint">
                          {m.issues.length ? m.issues.join("; ") : "—"}
                          {m.source_pdf_exists ? "" : " (source PDF missing)"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {(preview.excluded_audits ?? []).length ? (
                <div>
                  <p className="text-xs font-medium">Excluded zero-credit audits</p>
                  <ul className="text-[11px] text-ink-faint list-disc pl-5">
                    {(preview.excluded_audits ?? []).map((a) => (
                      <li key={a.record_id}>
                        <span className="mono">{a.course_code}</span> {a.course_name} — {a.reason}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </div>
          ) : null}
        </Card>

        <Card title="Course-wise evidence review" className="lg:col-span-2">
          <p className="text-xs text-ink-soft mb-3 leading-relaxed">
            Review each transcribed result against the stored grade-card PDF before it is used as
            evidence. Human review confirms the transcription only — it does not verify the
            academic record and is not an institutional attestation. Records are never marked
            verified here and no credit is approved.
          </p>
          <div className="flex flex-wrap items-end gap-2">
            <Button variant="ghost" disabled={reviewBusy} onClick={loadReview}>
              {reviewBusy ? "Loading…" : "Load evidence review"}
            </Button>
            <div className="text-xs text-ink-soft border border-rule rounded-sm px-3 py-2 bg-white/60">
              Recording as{" "}
              <span className="font-semibold text-wine">
                {user.full_name || user.username}
              </span>{" "}
              ({user.role}) — the reviewer identity comes from your signed-in
              session, not from a typed name.
            </div>
            <Field label="Note (optional)">
              <input
                className={inputCls}
                value={reviewNote}
                placeholder="Short review note"
                onChange={(e) => setReviewNote(e.target.value)}
              />
            </Field>
          </div>
          <div className="flex flex-wrap items-end gap-2 mt-2">
            <Field label="Institution">
              <input
                className={inputCls}
                value={attestInstitution}
                placeholder="Institution name"
                onChange={(e) => setAttestInstitution(e.target.value)}
              />
            </Field>
            <Field label="Attestation reference">
              <input
                className={inputCls}
                value={attestReference}
                placeholder="Document / verification reference"
                onChange={(e) => setAttestReference(e.target.value)}
              />
            </Field>
          </div>

          {reviewErr ? (
            <div className="mt-3">
              <ErrorNote message={reviewErr} />
            </div>
          ) : null}
          {reviewMsg ? (
            <div className="mt-3">
              <SuccessNote message={reviewMsg} />
            </div>
          ) : null}

          {reviewWs ? (
            <div className="mt-4">
              <div className="flex flex-wrap gap-2 text-xs mb-2">
                {Object.entries(reviewWs.counts).map(([k, v]) => (
                  <Badge key={k} tone={k === "rejected" ? "wine" : "neutral"}>
                    {k.replace(/_/g, " ")}: {v}
                  </Badge>
                ))}
              </div>
              <p className="text-[11px] text-ink-faint mb-2">{reviewWs.policy_note}</p>
              <div className="overflow-x-auto">
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Course</th>
                      <th>Sem</th>
                      <th>Printed grade</th>
                      <th>Credits</th>
                      <th>Pass</th>
                      <th>Document reference</th>
                      <th>State</th>
                      <th>Decision</th>
                    </tr>
                  </thead>
                  <tbody>
                    {reviewWs.rows.filter((r) => r.has_evidence).length === 0 && (
                      <tr>
                        <td colSpan={8} className="text-xs italic text-ink-faint py-4">
                          No evidence rows to review yet — import a marksheet first.
                        </td>
                      </tr>
                    )}
                    {reviewWs.rows
                      .filter((r) => r.has_evidence)
                      .map((r) => (
                        <tr key={r.record_id}>
                          <td className="text-xs">
                            <span className="mono">{r.course_code}</span> {r.course_title}
                          </td>
                          <td className="text-xs">{r.semester ?? "—"}</td>
                          <td className="text-xs">
                            {r.letter_grade ?? "—"}
                            {r.grade_point != null ? ` (${r.grade_point})` : ""}
                          </td>
                          <td className="text-xs">{r.credit_earned ?? "—"}</td>
                          <td className="text-xs">{r.pass_status ?? "—"}</td>
                          <td className="text-[11px] text-ink-faint">
                            {r.evidence_reference}
                            <br />
                            {r.current_revision != null
                              ? `revision ${r.current_revision}${(r.revisions?.length ?? 0) > 1 ? ` of ${r.revisions!.length}` : ""} · `
                              : ""}
                            {r.reviewed_by ? `reviewed by ${r.reviewed_by}` : ""}
                            {r.attested_by ? ` · attested by ${r.attested_by}` : ""}
                            {r.attestation_reference
                              ? ` · ref ${r.attestation_reference}`
                              : ""}
                          </td>
                          <td>
                            <Badge
                              tone={
                                r.state === "institution_verified"
                                  ? "success"
                                  : r.state === "human_reviewed"
                                    ? "success"
                                    : r.state === "rejected"
                                      ? "wine"
                                      : "neutral"
                              }
                            >
                              {r.state.replace(/_/g, " ")}
                            </Badge>
                            {!r.record_verified ? (
                              <p className="text-[11px] text-ink-faint mt-0.5">
                                academic record not verified
                              </p>
                            ) : null}
                          </td>
                          <td>
                            <div className="flex flex-col gap-1">
                              <Button
                                variant="ghost"
                                disabled={reviewBusy}
                                onClick={() => doReview(r.record_id, "human_reviewed")}
                              >
                                Mark human reviewed
                              </Button>
                              <Button
                                variant="ghost"
                                disabled={reviewBusy}
                                onClick={() => doReview(r.record_id, "rejected")}
                              >
                                Reject transcription
                              </Button>
                              <Button
                                variant="ghost"
                                disabled={reviewBusy}
                                onClick={() => doAttest(r.record_id)}
                              >
                                Record institutional attestation
                              </Button>
                            </div>
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
              <p className="text-[11px] text-ink-faint mt-2">
                Records without printed grade evidence (zero-credit audits) are not reviewable and
                never receive a grade.
              </p>
            </div>
          ) : null}
        </Card>

        <Card title={`Attached records (${records.length})`} className="lg:col-span-2">
          {records.length === 0 ? (
            <EmptyState message="No records attached." />
          ) : (
            <div className="overflow-x-auto">
            <table className="data w-full">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Case</th>
                  <th>Role</th>
                  <th>Course version</th>
                  <th>Verified</th>
                  <th>Evidence state</th>
                </tr>
              </thead>
              <tbody>
                {records.map((r) => {
                  const c = cases.find((x) => x.id === r.case_id);
                  const cv = courses.flatMap((x) => x.versions).find((v) => v.id === r.course_version_id);
                  const course = courses.find((x) => x.versions.some((v) => v.id === r.course_version_id));
                  return (
                    <tr key={r.id}>
                      <td className="mono text-xs">{r.id}</td>
                      <td className="text-xs">{c?.case_code || r.case_id}</td>
                      <td>
                        <Badge tone={r.role === "source" ? "success" : "wine"}>{r.role}</Badge>
                      </td>
                      <td className="text-xs">
                        {course?.course_code} {course?.title} · v{cv?.version_label} · {cv?.total_workload_hours}h · credits {cv?.credits}
                      </td>
                      <td>
                        {r.verified ? (
                          <Badge tone="success">human reviewed</Badge>
                        ) : (
                          <span className="text-ink-faint">not verified</span>
                        )}
                      </td>
                      <td className="text-xs">
                        {r.evidence_state && r.evidence_state !== "none" ? (
                          <>
                            <Badge
                              tone={
                                r.evidence_state === "institution_verified"
                                  ? "success"
                                  : r.evidence_state === "human_reviewed"
                                    ? "success"
                                    : "neutral"
                              }
                            >
                              {r.evidence_state.replace(/_/g, " ")}
                            </Badge>
                            {r.letter_grade ? (
                              <span className="ml-2 text-ink-faint">
                                grade {r.letter_grade}
                                {r.grade_point != null ? ` (${r.grade_point})` : ""} ·{" "}
                                {r.pass_status ?? "no pass status"} · {r.credit_earned ?? 0} credits
                              </span>
                            ) : null}
                          </>
                        ) : (
                          <span className="text-ink-faint">course attached only</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            </div>
          )}
        </Card>
      </div>

      {/* One table per credit category — never merged into one list. */}
      <div className="mt-8">
        <h2 className="text-xl font-semibold text-ink mb-1">Records by credit category</h2>
        <p className="text-xs text-ink-soft mb-4 max-w-3xl leading-relaxed">
          The attached records are separated into credit-bearing courses, zero-credit audit courses
          and GPC / qualifying courses. Every table states its own credit total; the categories are
          never summed together, because an audit or GPC course never carries credit.
        </p>

        <CreditCategorySection
          title="Credit-bearing courses"
          description="Courses whose stored credit value is above zero. Only these courses contribute to any credit total."
          section={summaryState.data?.sections.credit_bearing}
          emptyMessage="No credit-bearing records attached."
          tone="sage"
        />

        <CreditCategorySection
          title="Zero-credit audit courses"
          description="Courses explicitly marked as audit / non-credit. They carry no credit, so they never appear in a credit total, and they are never treated as failed or incomplete."
          section={summaryState.data?.sections.zero_credit_audit}
          emptyMessage="No zero-credit audit records attached."
          tone="wine"
        />

        <CreditCategorySection
          title="GPC / qualifying courses"
          description="GPC (General Professional / qualifying) courses. They keep their own category even at zero credits and are never reclassified as audit."
          section={summaryState.data?.sections.gpc}
          emptyMessage="No GPC records attached."
          tone="ink"
        />

        <CreditCategorySection
          title="Zero-credit courses needing review"
          description="Zero-credit courses without an explicit audit or GPC marker. These are NOT assumed to be audit courses — a faculty member must classify them manually."
          section={summaryState.data?.sections.unclassified_zero_credit}
          emptyMessage="No unclassified zero-credit records."
          tone="ochre"
        />
      </div>
    </div>
  );
}
