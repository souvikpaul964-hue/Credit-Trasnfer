import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, CheckCircle2, GraduationCap } from "lucide-react";
import { PathwayOption, PathwaySubject, publicApi } from "../lib/api";
import GradeEntryControl, { useGradeEntryInfo } from "../components/GradeEntryControl";
import { Badge, Button, Card, ErrorNote, Field, inputCls } from "../components/ui";

/**
 * Guest eligibility pre-check (no account). Programme/version selections
 * come from valid database offerings (explicit version ids); subjects
 * prefill from the selected source curriculum and the student taps grades.
 * Assessment is computed by the BACKEND preview endpoint, which reuses the
 * shared matcher/classifier/policy/grading services — this page contains
 * no academic decision logic of its own. Answers autosave in this browser;
 * signing up carries them into a real draft application. This is an
 * indicative estimate — the office verifies against the uploaded marksheet
 * before any final decision.
 */

type Subject = {
  course_code: string;
  title: string;
  credits: number;
  semester: number | null;
  component_kind: string | null;
  is_audit: boolean;
};

// Grade symbols are never listed here (Phase 3A): they come from the
// established-scale endpoint via GradeEntryControl, or free transcription.
const STORAGE_KEY = "guest-check-v1";

const PATHWAY_LABEL: Record<string, string> = {
  direct_reentry: "Re-enter with prior learning",
  partial_bridge: "Complete a focused bridge",
  competency_assessment: "Demonstrate the required competency",
  full_course_completion: "Complete the full subject",
  alternative_pathway: "Institution-supported alternative",
  further_review: "Faculty review",
};

const NON_VIABLE_FEASIBILITY = new Set([
  "unavailable_missing_configuration",
  "unavailable_missing_authorized_mechanism",
  "blocked_policy",
  "blocked_missing_prerequisites",
  "blocked_missing_competency_evidence",
  "review_required",
  "insufficient_information",
]);

function pathwayTone(feasibility: string): string {
  if (feasibility === "academically_feasible") return "success";
  if (feasibility.startsWith("potentially_feasible")) return "info";
  if (feasibility.startsWith("blocked")) return "danger";
  if (feasibility === "review_required") return "warn";
  if (NON_VIABLE_FEASIBILITY.has(feasibility)) return "neutral";
  return "neutral";
}

function isViableFeasibility(feasibility: string): boolean {
  return !NON_VIABLE_FEASIBILITY.has(feasibility);
}

type GuestDraft = {
  year: number;
  completed: number;
  grades: Record<string, string>;
  programmeId?: number;
  sourceVersionId?: number;
  targetVersionId?: number;
};

type ProgrammeOption = {
  programme_id: number;
  programme_name: string;
  university: string | null;
  versions: { id: number; year: number; title: string }[];
};

function loadDraft(): GuestDraft | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (typeof parsed?.year === "number") return parsed as GuestDraft;
  } catch {
    /* ignore corrupt storage */
  }
  return null;
}

export default function GuestCheck() {
  const [draft] = useState<GuestDraft | null>(loadDraft);
  const [programmes, setProgrammes] = useState<ProgrammeOption[]>([]);
  const [programmeId, setProgrammeId] = useState<number>(draft?.programmeId ?? 0);
  const [sourceVersionId, setSourceVersionId] = useState<number>(draft?.sourceVersionId ?? 0);
  const [targetVersionId, setTargetVersionId] = useState<number>(draft?.targetVersionId ?? 0);
  const [completed, setCompleted] = useState<number>(draft?.completed ?? 0);
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [grades, setGrades] = useState<Record<string, string>>(draft?.grades ?? {});
  const [assessment, setAssessment] = useState<any>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [semanticOptIn, setSemanticOptIn] = useState(false);
  const [semanticBusy, setSemanticBusy] = useState(false);
  const gradeEntry = useGradeEntryInfo();

  const programme = programmes.find((p) => p.programme_id === programmeId) ?? null;
  const sourceVersion = programme?.versions.find((v) => v.id === sourceVersionId) ?? null;

  useEffect(() => {
    publicApi
      .programmes()
      .then((r) => {
        const list = r.programmes ?? [];
        setProgrammes(list);
        const preferred =
          list.find((p) => /CSE/i.test(p.programme_name) && /DS|Data/i.test(p.programme_name)) ??
          list[0];
        if (preferred) {
          setProgrammeId((id) => id || preferred.programme_id);
          const vs = preferred.versions;
          const src =
            vs.find((v) => v.year === 2023) ?? vs[0];
          const tgt = vs[vs.length - 1];
          if (src) setSourceVersionId((id) => id || src.id);
          if (tgt) setTargetVersionId((id) => id || tgt.id);
        }
      })
      .catch(() => {
        setErr("Could not load course options. Please try again later.");
      });
  }, []);

  useEffect(() => {
    if (!sourceVersionId || completed <= 0) {
      setSubjects([]);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setErr("");
    publicApi
      .subjectsByVersion(sourceVersionId, completed)
      .then((r) => {
        if (!cancelled) setSubjects(r.subjects);
      })
      .catch((e: any) => {
        if (!cancelled) {
          setSubjects([]);
          setErr(e.message || "Could not load subjects. Please try again.");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [sourceVersionId, completed]);

  const runAssessment = async (semantic: boolean) => {
    if (!sourceVersionId || !targetVersionId || completed <= 0) return;
    const tapped = Object.entries(grades).filter(([, g]) => g);
    if (!tapped.length) return;
    if (semantic) setSemanticBusy(true);
    try {
      const r = await publicApi.guestAssessment({
        source_version_id: sourceVersionId,
        target_version_id: targetVersionId,
        completed_semester: completed,
        grades: tapped.map(([code, grade]) => ({ course_code: code, grade })),
        semantic,
      });
      setAssessment(r);
    } catch {
      setAssessment(null);
    } finally {
      if (semantic) setSemanticBusy(false);
    }
  };

  // Backend preview (debounced): same shared services as registered paths.
  // The default preview is wording-only; once the student explicitly opts
  // into detailed comparison, auto-runs pause and only the button re-runs.
  useEffect(() => {
    if (semanticOptIn) return;
    if (!sourceVersionId || !targetVersionId || completed <= 0) {
      setAssessment(null);
      return;
    }
    const tapped = Object.entries(grades).filter(([, g]) => g);
    if (!tapped.length) {
      setAssessment(null);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(() => {
      publicApi
        .guestAssessment({
          source_version_id: sourceVersionId,
          target_version_id: targetVersionId,
          completed_semester: completed,
          grades: tapped.map(([code, grade]) => ({ course_code: code, grade })),
          semantic: false,
        })
        .then((r) => {
          if (!cancelled) setAssessment(r);
        })
        .catch(() => {
          if (!cancelled) setAssessment(null);
        });
    }, 400);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [sourceVersionId, targetVersionId, completed, grades, semanticOptIn]);

  // Autosave in this browser so a distracted student can resume.
  useEffect(() => {
    if (!sourceVersion) return;
    try {
      localStorage.setItem(
        STORAGE_KEY,
        JSON.stringify({
          year: sourceVersion.year,
          completed,
          grades,
          programmeId,
          sourceVersionId,
          targetVersionId,
        }),
      );
    } catch {
      /* storage full/blocked — preview still works without saving */
    }
  }, [sourceVersion, completed, grades, programmeId, sourceVersionId, targetVersionId]);

  const bySemester = useMemo(() => {
    const map = new Map<number, Subject[]>();
    for (const s of subjects) {
      const sem = s.semester ?? 0;
      if (!map.has(sem)) map.set(sem, []);
      map.get(sem)!.push(s);
    }
    return [...map.entries()].sort((a, b) => a[0] - b[0]);
  }, [subjects]);

  const gradedSubjects = subjects.filter(
    (s) => !s.is_audit && grades[s.course_code],
  );
  const sgpaFor = (sem: number): number | null => {
    const row = (assessment?.semester_summaries ?? []).find(
      (s: any) => s.semester === sem,
    );
    return row && row.computed_sgpa != null ? Number(row.computed_sgpa) : null;
  };

  const clearAll = () => {
    setGrades({});
    setCompleted(0);
    try {
      localStorage.removeItem(STORAGE_KEY);
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="min-h-screen bg-paper px-4 py-8">
      <div className="w-full max-w-3xl mx-auto">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-6">
          <div className="flex items-center gap-3">
            <GraduationCap className="w-8 h-8 text-wine" aria-hidden />
            <div>
              <p className="font-display text-2xl leading-tight">Academic Recovery</p>
              <p className="text-xs text-ink-faint">
                Check your credit transfer idea — no account needed
              </p>
            </div>
          </div>
          <a href="/" className="text-sm font-semibold text-wine hover:underline">
            Sign in
          </a>
        </div>

        <Card className="mb-6">
          <h1 className="font-display text-2xl mb-1">Are you eligible for credit transfer?</h1>
          <p className="text-sm text-ink-soft mb-1">
            Answer two steps and tap your grades from your marksheet. You will
            see an idea in about 2–3 minutes.
          </p>
          <p className="text-xs text-ink-faint mb-4">
            এটি একটি ধারণা মাত্র — অফিস যাচাই করে চূড়ান্ত সিদ্ধান্ত দেবে।
            (This is only an estimate — the office confirms the final decision.)
          </p>
          {gradeEntry && !gradeEntry.established && (
            <p className="text-xs text-ink-soft mb-4" role="note">
              {gradeEntry.explanation}
            </p>
          )}

          <div className="grid sm:grid-cols-2 gap-4">
            <Field label="Your course" hint="Pick the programme you are studying.">
              <select
                className={inputCls}
                value={programmeId || ""}
                onChange={(e) => {
                  const id = Number(e.target.value);
                  setProgrammeId(id);
                  const p = programmes.find((x) => x.programme_id === id);
                  const vs = p?.versions ?? [];
                  setSourceVersionId(vs.find((v) => v.year === 2023)?.id ?? vs[0]?.id ?? 0);
                  setTargetVersionId(vs[vs.length - 1]?.id ?? 0);
                  setGrades({});
                }}
                aria-label="Your course"
              >
                {!programmes.length && <option value="">Loading courses…</option>}
                {programmes.map((p) => (
                  <option key={p.programme_id} value={p.programme_id}>
                    {p.programme_name}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Admission year" hint="Example: 2023 means you started this course in 2023.">
              <select
                className={inputCls}
                value={sourceVersionId || ""}
                onChange={(e) => setSourceVersionId(Number(e.target.value))}
                aria-label="Admission year"
              >
                {(programme?.versions ?? []).map((v) => (
                  <option key={v.id} value={v.id}>
                    Started in {v.year}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          <Field label="New course curriculum" hint="The revised course plan you want to move into (latest by default).">
            <select
              className={inputCls}
              value={targetVersionId || ""}
              onChange={(e) => setTargetVersionId(Number(e.target.value))}
              aria-label="New course curriculum"
            >
              {(programme?.versions ?? []).map((v) => (
                <option key={v.id} value={v.id}>
                  Curriculum {v.year}
                </option>
              ))}
            </select>
          </Field>

          <Field label="How many semesters have you finished?" hint="Tap the last semester you completed.">
            <div className="flex flex-wrap gap-2" role="group" aria-label="Completed semesters">
              {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
                <button
                  key={n}
                  type="button"
                  aria-pressed={completed === n}
                  onClick={() => setCompleted(n)}
                  className={`min-h-[52px] min-w-[52px] px-4 rounded-sm border text-base font-semibold transition-colors ${
                    completed === n
                      ? "bg-wine text-white border-wine"
                      : "bg-white text-ink border-rule hover:border-wine"
                  }`}
                >
                  Sem {n}
                </button>
              ))}
            </div>
          </Field>
        </Card>

        {err && <ErrorNote message={err} />}
        {loading && <p className="text-sm text-ink-soft mb-4">Loading your subjects…</p>}

        {completed > 0 && subjects.length === 0 && !loading && !err && (
          <Card className="mb-6">
            <p className="text-sm text-ink-soft">
              No subjects found for this selection. Please try another admission year.
            </p>
          </Card>
        )}

        {bySemester.map(([sem, subs]) => {
          const sgpa = sgpaFor(sem);
          const done = subs.filter((s) => s.is_audit || grades[s.course_code]).length;
          return (
            <Card key={sem} className="mb-6" title={`Semester ${sem}`}>
              <p className="text-xs text-ink-faint mb-3" aria-live="polite">
                {done} of {subs.length} subjects done
                {sgpa != null && <> · Your SGPA (from your taps): <span className="mono font-semibold text-ink">{sgpa}</span></>}
              </p>
              <div className="space-y-4">
                {subs.map((s) => (
                  <div key={s.course_code} className="border-b border-rule pb-3 last:border-b-0">
                    <p className="text-sm font-semibold break-words">
                      {s.title}
                      <span className="text-ink-faint font-normal"> · {s.course_code} · {s.credits} credits</span>
                    </p>
                    {s.is_audit ? (
                      <p className="text-xs text-ink-faint mt-1">Audit subject — no grade needed.</p>
                    ) : (
                      <GradeEntryControl
                        courseCode={s.course_code}
                        info={gradeEntry}
                        value={grades[s.course_code] ?? ""}
                        onChange={(g) =>
                          setGrades((prev) => ({ ...prev, [s.course_code]: g }))
                        }
                      />
                    )}
                  </div>
                ))}
              </div>
            </Card>
          );
        })}

        {completed > 0 && subjects.length > 0 && (
          <Card className="mb-6">
            <div aria-live="polite">
              <h2 className="text-lg font-semibold flex items-center gap-2">
                {assessment && Number(assessment.totals?.direct_transfer_credits ?? 0) + Number(assessment.totals?.potential_transfer_credits ?? 0) > 0 ? (
                  <CheckCircle2 className="w-5 h-5 text-sage shrink-0" aria-hidden />
                ) : (
                  <AlertTriangle className="w-5 h-5 text-ochre shrink-0" aria-hidden />
                )}
                Your idea so far
              </h2>
              {assessment ? (
                <>
                  <p className="text-sm text-ink-soft mt-2 leading-relaxed">
                    You have tapped grades for {gradedSubjects.length} subject(s). Our
                    estimate for Semester 1–{completed} in the new curriculum:{" "}
                    <strong className="text-ink">
                      {assessment.totals.direct_transfer_credits} credits likely transfer
                    </strong>
                    , {assessment.totals.potential_transfer_credits} credits possible after
                    office checking, {assessment.totals.partial_bridge_credits} credits may need bridge work for part of a subject
                    {Number(assessment.totals?.new_subject_credits ?? assessment.totals.bridge_needed_credits ?? 0) > 0 && (
                      <>, and {Number(assessment.totals?.new_subject_credits ?? assessment.totals.bridge_needed_credits ?? 0)} credits are new subjects to study</>
                    )}
                    {assessment.totals.insufficient_evidence_credits > 0 && (
                      <>, and {assessment.totals.insufficient_evidence_credits} credits need a grade first</>
                    )}
                    .
                  </p>
                  {assessment.policy?.note && (
                    <p className="text-xs text-ochre mt-2">{assessment.policy.note}</p>
                  )}
                  {Array.isArray(assessment.subjects) && assessment.subjects.length > 0 && (
                    <details className="mt-3">
                      <summary className="min-h-[44px] inline-flex items-center text-sm font-semibold text-wine cursor-pointer focus-visible:outline-2 focus-visible:outline-violet">
                        See how each subject was matched ({assessment.subjects.length})
                      </summary>
                      <ul className="space-y-2 mt-2 text-sm text-ink-soft">
                        {assessment.subjects.map((s: any, i: number) => (
                          <li key={`${s.course_code}-${i}`} className="border border-rule rounded-sm px-3 py-2">
                            <span className="font-semibold text-ink">{s.course_code}</span>
                            {" — "}
                            {s.source_course_code
                              ? `matched to your ${s.source_course_code} (${s.source_credits ?? "?"} credits${s.source_grade ? `, grade ${s.source_grade}` : ""})`
                              : "no matching previous subject found"}
                            {s.matched_by && <> · matched by {String(s.matched_by).replace(/_/g, " ")}</>}
                            {s.title_semantic_method && (
                              <> · title comparison: {s.title_semantic_method === "sentence-transformers" ? "AI meaning similarity" : "wording similarity (not AI)"}</>
                            )}
                            {s.syllabus_semantic_score != null && (
                              <> · syllabus meaning similarity {Math.round(Number(s.syllabus_semantic_score) * 100)}% ({s.syllabus_semantic_method === "sentence-transformers" ? "AI embeddings" : "wording fallback"})</>
                            )}
                            {Array.isArray(s.outcome_suggestions) && s.outcome_suggestions.length > 0 && (
                              <span className="block text-xs mt-0.5">
                                Suggested outcome matches (faculty to confirm): {s.outcome_suggestions.map((o: any) => `${o.target_outcome_code ?? "?"} ← ${o.suggested_source_outcome_code ?? "no suggestion"}`).join("; ")}
                              </span>
                            )}
                            {s.prerequisite_preliminary?.prerequisite_status === "unknown" && (
                              <span className="block text-xs mt-0.5">Prerequisite information for this subject is not recorded yet.</span>
                            )}
                            {s.eq1 != null
                              ? <> · workload similarity {Math.round(Number(s.eq1) * 100)}%</>
                              : <> · workload comparison needs stored hours</>}
                            {s.exploratory_token_overlap != null && (
                              <> · syllabus topic overlap {Math.round(Number(s.exploratory_token_overlap) * 100)}% (exploratory only)</>
                            )}
                            {s.provisional_syllabus && (
                              <span className="block text-xs text-ochre mt-0.5">
                                Based on provisional syllabus material — the office must verify it before any decision.
                              </span>
                            )}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                  {assessment.pathways?.error && (
                    <p className="text-sm text-ink-soft mt-4 border-t border-rule pt-4">
                      Preliminary routes are unavailable right now. Your credit
                      estimate above is unaffected; sign-in support can review
                      your subjects individually.
                    </p>
                  )}
                  {assessment.pathways && !assessment.pathways.error && (
                    <section className="mt-4 border-t border-rule pt-4" aria-labelledby="guest-pathways-heading">
                      <h3 id="guest-pathways-heading" className="font-semibold text-ink">
                        Possible next steps — preliminary
                      </h3>
                      <p className="text-xs text-ink-soft mt-1">
                        These routes come from the same academic services used after sign-in.
                        They are planning suggestions, not an approval, and faculty must check
                        your marksheet and evidence.
                      </p>
                      <div className="flex flex-wrap items-center gap-2 mt-2">
                        <Badge tone={assessment.pathways.policy.state === "clear" ? "success" : "warn"}>
                          Policy: {assessment.pathways.policy.state.replace(/_/g, " ")}
                        </Badge>
                        <span className="text-xs text-ink-faint">
                          {assessment.pathways.case_pathway.candidate_pathways.length} coherent route combination(s)
                        </span>
                      </div>
                      {assessment.pathways.case_pathway.incomplete_subjects.length > 0 && (
                        <p className="text-xs text-ochre mt-2">
                          A complete route is not available yet for{" "}
                          {assessment.pathways.case_pathway.incomplete_subjects.join(", ")}.
                        </p>
                      )}
                      <details className="mt-3">
                        <summary className="min-h-[44px] inline-flex items-center text-sm font-semibold text-wine cursor-pointer focus-visible:outline-2 focus-visible:outline-violet">
                          See the preliminary route for each subject
                        </summary>
                        <div className="space-y-3 mt-2">
                          {assessment.pathways.subjects.map((subject: PathwaySubject) => {
                            const viableOptions = subject.pathway_options.filter((o) => isViableFeasibility(o.feasibility));
                            const nonViableOptions = subject.pathway_options.filter((o) => !isViableFeasibility(o.feasibility));
                            return (
                              <div key={subject.course_code} className="border border-rule rounded-sm px-3 py-2">
                                <p className="text-sm font-semibold text-ink">
                                  {subject.course_code}
                                  {subject.title ? ` · ${subject.title}` : ""}
                                </p>
                                {viableOptions.length > 0 && (
                                  <ul className="space-y-2 mt-2">
                                    <li className="text-xs text-sage-ink font-semibold">Possible next steps</li>
                                    {viableOptions.map((option: PathwayOption, index: number) => (
                                      <li key={`${option.pathway}-${index}`} className="text-xs text-ink-soft">
                                        <span className="inline-flex flex-wrap items-center gap-2">
                                          <strong className="text-ink">
                                            {PATHWAY_LABEL[option.pathway] ?? option.pathway.replace(/_/g, " ")}
                                          </strong>
                                          <Badge tone={pathwayTone(option.feasibility)}>
                                            {option.feasibility.replace(/_/g, " ")}
                                          </Badge>
                                        </span>
                                        <span className="block mt-1">{option.explanation}</span>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                                {nonViableOptions.length > 0 && (
                                  <ul className="space-y-2 mt-2">
                                    <li className="text-xs text-ink-faint font-semibold">Not currently available</li>
                                    {nonViableOptions.map((option: PathwayOption, index: number) => (
                                      <li key={`${option.pathway}-${index}`} className="text-xs text-ink-faint">
                                        <span className="inline-flex flex-wrap items-center gap-2">
                                          <strong className="text-ink-faint">
                                            {PATHWAY_LABEL[option.pathway] ?? option.pathway.replace(/_/g, " ")}
                                          </strong>
                                          <Badge tone={pathwayTone(option.feasibility)}>
                                            {option.feasibility.replace(/_/g, " ")}
                                          </Badge>
                                        </span>
                                        <span className="block mt-1">{option.explanation}</span>
                                      </li>
                                    ))}
                                  </ul>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      </details>
                    </section>
                  )}
                  {assessment.grading_scale_status === "unverified_prototype_scale" && (
                    <p className="text-xs text-ink-faint mt-2">
                      SGPA is not shown yet because the institution has not established
                      its grading scale in this system.
                    </p>
                  )}
                </>
              ) : (
                <p className="text-sm text-ink-soft mt-2 leading-relaxed">
                  You have tapped grades for {gradedSubjects.length} subject(s).
                  {gradedSubjects.length === 0 &&
                    " Tap a grade for at least one subject to see your credit idea."}
                </p>
              )}
              <p className="text-xs text-ink-faint mt-2">
                {assessment?.disclaimer ??
                  "Transfer depends on the new course plan and office checking of your marksheet. This is an estimate, not a promise."}
              </p>
            </div>
            <div className="mt-4 border-t border-rule pt-3">
              <label className="flex items-center gap-2 text-sm min-h-[44px]">
                <input
                  type="checkbox"
                  checked={semanticOptIn}
                  onChange={(e) => setSemanticOptIn(e.target.checked)}
                />
                Also compare subject meanings with AI (detailed comparison)
              </label>
              {semanticOptIn && (
                <div className="flex flex-wrap items-center gap-3 mt-1">
                  <Button onClick={() => runAssessment(true)} disabled={semanticBusy}>
                    {semanticBusy
                      ? "Comparing meanings… (first run may take ~15 seconds)"
                      : "Run detailed comparison"}
                  </Button>
                  <span className="text-xs text-ink-faint" role={semanticBusy ? "status" : undefined}>
                    Uses AI meaning similarity when available, otherwise labelled wording
                    comparison. Outcome matches are suggestions only — never confirmed coverage.
                  </span>
                </div>
              )}
            </div>
            <div className="flex flex-wrap gap-3 mt-4">
              <Link
                to="/register"
                className="inline-flex min-h-[52px] items-center justify-center rounded-sm bg-wine px-6 text-white font-semibold hover:bg-wine/90 transition-colors"
              >
                Save my check — Create free student account
              </Link>
              <Button variant="ghost" onClick={clearAll}>
                Clear my answers
              </Button>
            </div>
            <p className="text-xs text-ink-faint mt-3">
              Your answers stay in this browser until you create an account. After
              signing up, upload your marksheet photos to finish your application.
            </p>
          </Card>
        )}

        <p className="text-xs text-ink-faint text-center">
          Academic Recovery — decision support only, not official credit approval.
        </p>
      </div>
    </div>
  );
}
