import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, CheckCircle2 } from "lucide-react";
import { curriculumApi, eligibilityApi, recordsApi } from "../lib/api";
import GradeEntryControl, { useGradeEntryInfo } from "./GradeEntryControl";
import { Badge, Button, Card, EmptyState, ErrorNote, Field, SuccessNote, inputCls } from "./ui";

// Grade symbols/points are institution-specific and are never hard-coded
// into the student interface (Phase 3A): GradeEntryControl reads the
// established-scale endpoint, or offers free transcription as recorded.

// Confidence below this means "read with difficulty" — the student is
// asked to check it. It is a reading-quality signal, never academic
// certainty, and is never shown as a percentage claim about the grade.
const LOW_CONFIDENCE = 0.85;

type Subject = {
  academic_record_id: number;
  course_code: string;
  title: string;
  credits: number | null;
  semester: number | null;
  is_audit: boolean;
  verified_grade: string | null;
  current_grade: string | null;
};

type GradeProv = {
  grade: string;
  source?: string;
  confidence?: number | null;
  document_id?: number | null;
  page_number?: number | null;
  printed_marks?: number | null;
};

export type ExtractDiag = {
  saved?: string[];
  unmatched?: { course_code: string; grade?: string; name?: string | null; reason?: string }[];
  ambiguous_rows?: { course_code: string; grade?: string; name?: string | null; reason?: string; filename?: string }[];
  conflicts?: {
    course_code: string;
    existing_grade?: string;
    extracted_grade?: string;
  }[];
  needs_confirmation?: string[];
  auto_attached_semesters?: (number | null)[];
  skipped_verified?: string[];
  semester_conflicts?: { printed_semester: number; evidence_semesters: number[] }[];
  printed_semesters?: { semester: number; label?: string | null }[];
};

export const diagKey = (caseId: number) => `marksheet-diag:${caseId}`;

export function readDiag(caseId: number): ExtractDiag | null {
  try {
    const raw = sessionStorage.getItem(diagKey(caseId));
    return raw ? (JSON.parse(raw) as ExtractDiag) : null;
  } catch {
    return null;
  }
}

export function storeDiag(caseId: number, diag: ExtractDiag) {
  try {
    sessionStorage.setItem(diagKey(caseId), JSON.stringify(diag));
  } catch {
    /* diagnostics are a convenience; grades themselves live server-side */
  }
}

/**
 * Step 3 — Check Your Information. Automation-first selective review:
 * extracted grades are prefilled, only uncertain / missing / conflicting
 * subjects demand attention, everything else sits under one expandable
 * "View all extracted results" section. One bulk action confirms all
 * reviewed preliminary grades (provenance preserved server-side;
 * faculty-verified grades are never editable here).
 */
export default function PreliminaryGrades({
  caseId,
  onConfirmed,
}: {
  caseId: number;
  onConfirmed?: () => void;
}) {
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [prov, setProv] = useState<Record<string, GradeProv>>({});
  const [grades, setGrades] = useState<Record<string, string>>({});
  const [diag, setDiag] = useState<ExtractDiag | null>(() => readDiag(caseId));
  // Subjects the student deliberately tapped this session. Only these may
  // resolve an extraction conflict; bulk-confirming prefilled values is
  // refused server-side while a conflict is unresolved.
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [filling, setFilling] = useState(false);
  const [years, setYears] = useState<number[]>([]);
  const [attachYear, setAttachYear] = useState(0);
  const [attachSem, setAttachSem] = useState(1);
  const gradeEntry = useGradeEntryInfo();

  const load = useCallback(async () => {
    try {
      const res = await eligibilityApi.preliminary(caseId);
      setSubjects(res.subjects);
      // Durable server diagnostics are authoritative (survive refresh,
      // re-login and resume); session diagnostics only fill gaps.
      const serverDiag = (res as any).diagnostics as ExtractDiag | undefined;
      if (serverDiag && ((serverDiag.unmatched?.length ?? 0) > 0 || (serverDiag.conflicts?.length ?? 0) > 0 || (serverDiag.semester_conflicts?.length ?? 0) > 0 || (serverDiag.ambiguous_rows?.length ?? 0) > 0 || (serverDiag.needs_confirmation?.length ?? 0) > 0)) {
        setDiag((prev) => ({ ...serverDiag, saved: prev?.saved, auto_attached_semesters: prev?.auto_attached_semesters }));
      }
      const init: Record<string, string> = {};
      for (const s of res.subjects) {
        if (s.current_grade) init[s.course_code] = s.current_grade;
      }
      setGrades(init);
      const pmap: Record<string, GradeProv> = {};
      for (const g of res.grades || []) pmap[g.course_code] = g;
      setProv(pmap);
      setLoaded(true);
    } catch {
      setLoaded(true);
    }
  }, [caseId]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    curriculumApi
      .years()
      .then((list) => {
        const ys = [...new Set(list.map((v) => v.year))];
        setYears(ys);
        setAttachYear(ys.includes(2023) ? 2023 : ys[0] ?? 0);
      })
      .catch(() => setYears([]));
  }, []);

  const fillFromUpload = async () => {
    setFilling(true);
    setErr("");
    setOk("");
    try {
      const res = await eligibilityApi.extractDrafts(caseId);
      if (!res.available) {
        setErr(
          res.message ||
            "Could not read grades from the uploaded files. You can tap grades manually below.",
        );
        return;
      }
      const d: ExtractDiag = {
        saved: res.saved,
        unmatched: res.unmatched,
        conflicts: res.conflicts,
        needs_confirmation: res.needs_confirmation,
        auto_attached_semesters: res.auto_attached_semesters,
        skipped_verified: res.skipped_verified,
        semester_conflicts: res.semester_conflicts,
        ambiguous_rows: res.ambiguous_rows,
        printed_semesters: res.printed_semesters,
      };
      setDiag(d);
      storeDiag(caseId, d);
      setOk(
        `We read ${res.saved?.length ?? 0} subject(s) from your marksheet. ` +
          "Please check only the items flagged below, then confirm all.",
      );
      await load();
    } catch (ex: any) {
      setErr(ex.message || "Could not read grades from the uploaded file.");
    } finally {
      setFilling(false);
    }
  };

  const attachSemester = async () => {
    if (!attachYear) return;
    setBusy(true);
    setErr("");
    setOk("");
    try {
      const versions = await curriculumApi.years();
      const ver = versions.find((v) => v.year === attachYear);
      if (!ver) throw new Error("No curriculum found for that year.");
      const detail = await curriculumApi.versionDetail(ver.id);
      const sem = detail.semesters.find((s) => s.number === attachSem);
      if (!sem) throw new Error("That semester was not found in the selected curriculum.");
      await recordsApi.attachSemester({ case_id: caseId, semester_id: sem.id, role: "source" });
      setOk("Semester added. Now check its subjects below.");
      await load();
    } catch (ex: any) {
      setErr(ex.message || "Could not add semester. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  const conflictByCode = useMemo(() => {
    const m = new Map<string, NonNullable<ExtractDiag["conflicts"]>[number]>();
    for (const c of diag?.conflicts || []) m.set(c.course_code, c);
    return m;
  }, [diag]);

  const needsConfirmation = useMemo(
    () => new Set(diag?.needs_confirmation || []),
    [diag],
  );

  const reasonFor = (s: Subject): string | null => {
    if (s.verified_grade || s.is_audit) return null;
    const g = prov[s.course_code];
    if (conflictByCode.has(s.course_code)) {
      const c = conflictByCode.get(s.course_code)!;
      return `Two different grades were found: ${c.existing_grade ?? "—"} (kept for now) and ${c.extracted_grade ?? "—"} (new reading). Please tap the correct grade.`;
    }
    if (!grades[s.course_code] && !s.current_grade)
      return "We could not read a grade for this subject. Please tap the grade printed on your marksheet.";
    if (needsConfirmation.has(s.course_code))
      return "This grade was hard to read, so please confirm it.";
    if (g?.confidence != null && g.confidence < LOW_CONFIDENCE && g.source === "upload_extract")
      return "This grade was hard to read, so please confirm it.";
    return null;
  };

  const attention = subjects.filter((s) => reasonFor(s) !== null);
  const routine = subjects.filter((s) => reasonFor(s) === null);
  const matchedCount = subjects.filter(
    (s) => s.current_grade && !s.verified_grade,
  ).length;
  const unmatched = diag?.unmatched || [];
  const ambiguousRows = diag?.ambiguous_rows || [];

  const save = async () => {
    setBusy(true);
    setErr("");
    setOk("");
    try {
      const payload = subjects
        .filter((s) => !s.is_audit && !s.verified_grade)
        .map((s) => ({
          course_code: s.course_code,
          grade: grades[s.course_code] ?? null,
          explicit: !!touched[s.course_code],
        }));
      await eligibilityApi.savePreliminary(caseId, payload);
      setTouched({});
      await load();
      setOk("Confirmed. You can now see your expected result.");
      onConfirmed?.();
    } catch (ex: any) {
      setErr(ex.message || "Could not save. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  const gradeControl = (s: Subject) => (
    <GradeEntryControl
      courseCode={s.course_code}
      info={gradeEntry}
      value={grades[s.course_code] ?? ""}
      onChange={(letter) => {
        setGrades((prev) => ({ ...prev, [s.course_code]: letter }));
        setTouched((prev) => ({ ...prev, [s.course_code]: true }));
      }}
    />
  );

  const subjectRow = (s: Subject, showReason: boolean) => {
    const g = prov[s.course_code];
    const reason = reasonFor(s);
    return (
      <div key={s.academic_record_id} className="border-b border-rule pb-3 last:border-b-0">
        <p className="text-sm font-semibold break-words">
          {s.title}
          <span className="text-ink-faint font-normal">
            {" "}· {s.course_code} · {s.credits ?? "—"} credits
            {s.semester ? ` · Semester ${s.semester}` : ""}
          </span>
        </p>
        {s.verified_grade ? (
          <p className="mt-1.5">
            <Badge tone="success">Office verified: {s.verified_grade}</Badge>
          </p>
        ) : s.is_audit ? (
          <p className="text-xs text-ink-faint mt-1">Audit subject — no grade needed.</p>
        ) : (
          <>
            <p className="text-xs text-ink-soft mt-1">
              {grades[s.course_code]
                ? `Read from your marksheet: ${grades[s.course_code]}`
                : "No grade read yet"}
              {g?.printed_marks != null ? ` · Marks printed: ${g.printed_marks}` : ""}
              {g?.page_number ? ` · Page ${g.page_number} of your marksheet` : ""}
            </p>
            {showReason && reason && (
              <p className="flex items-start gap-1.5 text-xs text-ochre mt-1.5" role="note">
                <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden />
                <span>{reason}</span>
              </p>
            )}
            {gradeControl(s)}
          </>
        )}
      </div>
    );
  };

  const attachBar = (
    <div className="rule-line mt-5 pt-4">
      <p className="text-sm font-semibold mb-2">A semester is missing?</p>
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Admission year">
          <select
            className={inputCls}
            value={attachYear || ""}
            onChange={(e) => setAttachYear(Number(e.target.value))}
            aria-label="Admission year"
          >
            {years.map((y) => (
              <option key={y} value={y}>
                Started in {y}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Semester">
          <select
            className={inputCls}
            value={attachSem}
            onChange={(e) => setAttachSem(Number(e.target.value))}
            aria-label="Semester to add"
          >
            {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
              <option key={n} value={n}>
                Semester {n}
              </option>
            ))}
          </select>
        </Field>
        <Button onClick={attachSemester} disabled={busy || !attachYear}>
          Add this semester
        </Button>
      </div>
      <p className="text-[11px] text-ink-faint mt-2">
        Only use this if a finished semester did not appear automatically from your marksheet.
      </p>
    </div>
  );

  if (!loaded) return null;

  const hasExtraction =
    matchedCount > 0 || (diag?.saved?.length ?? 0) > 0 || unmatched.length > 0;

  return (
    <Card
      title="Check your information"
      titleExtra={<span className="text-ink-faint">your entries — faculty will verify later</span>}
    >
      <p className="text-sm text-ink-soft mb-3">
        We read your marksheet automatically. You only need to check the items
        flagged below — everything else is already filled in. Correct any
        grade by tapping the right letter or typing it exactly as printed,
        then confirm all at once.
        {gradeEntry && !gradeEntry.established && (
          <span className="block text-xs text-ink-faint mt-1">{gradeEntry.explanation}</span>
        )}
      </p>

      {hasExtraction && (
        <div className="rounded-sm border border-rule bg-paper px-4 py-3 mb-4 text-sm" aria-label="Marksheet reading summary">
          <p className="flex items-center gap-2 font-semibold">
            <CheckCircle2 className="w-4 h-4 text-sage shrink-0" aria-hidden />
            What we found in your marksheet
          </p>
          <ul className="mt-2 space-y-1 text-ink-soft">
            <li>{matchedCount} subject(s) matched to your previous curriculum and filled in automatically.</li>
            <li>{attention.length} subject(s) need your confirmation (listed first below).</li>
            {unmatched.length > 0 && (
              <li>
                {unmatched.length} subject(s) could not be matched to your selected
                curriculum — they are kept below for review, not deleted.
              </li>
            )}
            {(diag?.auto_attached_semesters || []).filter((n) => n != null).length > 0 && (
              <li>
                Semester(s) {(diag!.auto_attached_semesters || []).filter((n) => n != null).join(", ")} were
                added automatically from your marksheet subjects.
              </li>
            )}
          </ul>
        </div>
      )}

      <div className="mb-4">
        <Button variant="secondary" onClick={fillFromUpload} disabled={filling}>
          {filling ? "Reading your marksheet…" : "Re-read my uploaded marksheet"}
        </Button>
      </div>
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      {subjects.length === 0 ? (
        <>
          <EmptyState message="No subjects yet. Upload your marksheet first — its subjects will appear here automatically. If a semester is missing, add it below." />
          {attachBar}
        </>
      ) : (
        <>
          {attention.length > 0 && (
            <div>
              <h3 className="text-sm font-semibold mb-3">
                Please check these {attention.length} item(s)
              </h3>
              <div className="space-y-4">{attention.map((s) => subjectRow(s, true))}</div>
            </div>
          )}

          {unmatched.length > 0 && (
            <div className="mt-5">
              <h3 className="text-sm font-semibold mb-2">Subjects we could not match</h3>
              <ul className="space-y-2 text-sm text-ink-soft">
                {unmatched.map((u, i) => (
                  <li key={`${u.course_code}-${i}`} className="border border-rule rounded-sm px-3 py-2">
                    <span className="font-semibold text-ink">{u.course_code}</span>
                    {u.name && <span className="text-ink-soft"> — {u.name}</span>}
                    {u.grade ? ` — read grade ${u.grade}` : ""}
                    <span className="block text-xs mt-0.5">
                      {u.reason || "Not found in your selected previous curriculum."}{" "}
                      If this subject belongs to a different semester, add that
                      semester below and re-read your marksheet.
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {ambiguousRows.length > 0 && (
            <details className="mt-5">
              <summary className="min-h-[44px] inline-flex items-center text-sm font-semibold text-wine cursor-pointer focus-visible:outline-2 focus-visible:outline-violet">
                Rows we read but did not count as subjects ({ambiguousRows.length})
              </summary>
              <p className="text-xs text-ink-faint mt-2">
                These lines looked like subject rows but were missing the
                printed credit/marks structure of a result row — they may be
                grading legends or an unusual layout. They are kept here for
                inspection and are never counted as subjects.
              </p>
              <ul className="space-y-2 text-sm text-ink-soft mt-2">
                {ambiguousRows.map((a, i) => (
                  <li key={`${a.course_code}-${i}`} className="border border-rule rounded-sm px-3 py-2">
                    <span className="font-semibold text-ink">{a.course_code}</span>
                    {a.name && <span> — {a.name}</span>}
                    {a.grade ? ` — read grade ${a.grade}` : ""}
                    {a.filename && <span className="block text-xs mt-0.5">{a.filename}</span>}
                  </li>
                ))}
              </ul>
            </details>
          )}

          {(diag?.semester_conflicts?.length ?? 0) > 0 && (
            <div className="mt-5">
              <h3 className="text-sm font-semibold mb-2">Semester needs your confirmation</h3>
              <ul className="space-y-2">
                {(diag?.semester_conflicts || []).map((sc, i) => (
                  <li key={i} className="flex items-start gap-2 border border-rule rounded-sm px-3 py-2 text-sm text-ink-soft">
                    <AlertTriangle className="w-4 h-4 text-ochre shrink-0 mt-0.5" aria-hidden />
                    <span>
                      Your marksheet says <strong className="text-ink">Semester {sc.printed_semester}</strong>,
                      but the subjects read from it belong to{" "}
                      <strong className="text-ink">
                        Semester {(sc.evidence_semesters || []).join(", ")}
                      </strong>{" "}
                      in your selected curriculum. We have <strong className="text-ink">not</strong> added
                      them to a guessed semester. If the printed semester is
                      right, add that semester below and re-read your marksheet;
                      otherwise upload the marksheet for the semester it belongs to.
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {routine.length > 0 && (
            <details className="mt-5">
              <summary className="min-h-[44px] inline-flex items-center text-sm font-semibold text-wine cursor-pointer focus-visible:outline-2 focus-visible:outline-violet">
                View all extracted results ({routine.length} subject(s) already filled in)
              </summary>
              <div className="space-y-4 mt-3">
                {routine.map((s) => subjectRow(s, false))}
              </div>
            </details>
          )}

          <div className="flex flex-wrap items-center gap-3 mt-5">
            <Button onClick={save} disabled={busy}>
              {busy ? "Confirming…" : "Confirm all & view expected result"}
            </Button>
            <Link to={`/my-result?case_id=${caseId}`} className="text-sm font-semibold text-wine hover:underline">
              Open My Result
            </Link>
          </div>
          <p className="text-xs text-ink-faint mt-2">
            Confirming saves your entries as preliminary (not yet checked by
            faculty). Grades already verified by the office cannot be changed here.
          </p>
          {attachBar}
        </>
      )}
    </Card>
  );
}
