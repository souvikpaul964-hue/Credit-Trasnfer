import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AlertTriangle, CheckCircle2, Info, XCircle } from "lucide-react";
import {
  AuthUser,
  EligibilitySubject,
  EligibilitySummary,
  StudentCase,
  api,
  eligibilityApi,
  studentsApi,
} from "../lib/api";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  MetricCard,
  PageHeader,
  inputCls,
} from "../components/ui";

/** Backend categories translated into the four student questions. */
const GROUPS: {
  key: string;
  title: string;
  hint: string;
  categories: string[];
}[] = [
  {
    key: "carry_forward",
    title: "Subjects you may carry forward",
    hint: "These look like they can move with you. Faculty confirm the final decision.",
    categories: ["direct_transfer", "potential_transfer"],
  },
  {
    key: "bridge_learning",
    title: "Bridge learning for part of a subject",
    hint: "You studied part of this subject before. Extra learning for the remaining part may be required before it counts.",
    categories: ["partial_bridge"],
  },
  {
    key: "new_subjects",
    title: "New subjects you may need to study",
    hint: "No matching subject was found in your previous studies. Faculty will confirm whether any short bridge learning applies, or whether the full subject must be studied.",
    categories: ["new_subject_needed", "bridge_needed"],
  },
  {
    key: "repeat",
    title: "Subjects to complete or repeat",
    hint: "These do not currently count toward your new course.",
    categories: ["not_equivalent"],
  },
  {
    key: "more_info",
    title: "We need more information",
    hint: "We cannot estimate these yet. Faculty review or more evidence is needed.",
    categories: ["insufficient_evidence", "unclassified_zero_credit"],
  },
  {
    key: "no_credit",
    title: "Subjects with no transfer credit",
    hint: "These subjects carry no transfer credits. Whether you have completed each one depends on your recorded evidence — see each subject below.",
    categories: ["audit", "gpc"],
  },
];

function groupOf(category: string): string {
  for (const g of GROUPS) if (g.categories.includes(category)) return g.key;
  return "more_info";
}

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

function StatusIcon({ status }: { status: string }) {
  if (status === "pass") return <CheckCircle2 className="w-5 h-5 text-sage shrink-0" aria-hidden />;
  if (status === "fail") return <XCircle className="w-5 h-5 text-danger shrink-0" aria-hidden />;
  return <AlertTriangle className="w-5 h-5 text-ochre shrink-0" aria-hidden />;
}

const ZERO_CREDIT_COMPLETION: Record<string, string> = {
  verified_grade_evidence:
    "Checked grade evidence is recorded for this subject. Faculty confirm completion under institutional rules — this subject carries no transfer credit.",
  recorded_grade_evidence:
    "A grade is recorded for this subject but completion is not yet confirmed. This subject carries no transfer credit.",
  recorded_unverified_grade_evidence:
    "Your entry records a grade for this subject — it is not yet checked, so completion is not confirmed. This subject carries no transfer credit.",
  matched_no_grade_evidence:
    "No grade is recorded yet for this subject — the office will confirm completion. This subject carries no transfer credit.",
  no_matched_previous_subject:
    "No previous subject matched this requirement yet. This subject carries no transfer credit.",
  recorded_fail_grade:
    "A fail grade is recorded for the matched previous subject. This subject carries no transfer credit.",
};

const MATCH_LABELS: Record<string, string> = {
  same_code: "Same subject code",
  exact_title: "Same subject name",
  content: "Syllabus content overlap",
  mapping: "Recorded curriculum mapping",
  semantic_strong: "Strong subject-name similarity",
  similar_title: "Similar subject name",
  partial_title: "Partly matching subject name",
  slot: "Same-semester subject (weakest match)",
};

function SubjectRow({ s }: { s: EligibilitySubject }) {
  const isZeroCredit = ["audit", "gpc", "unclassified_zero_credit"].includes(s.category);
  const completionText = ZERO_CREDIT_COMPLETION[s.zero_credit_completion ?? ""];
  const evidence: string[] = [];
  if (s.matched_by && MATCH_LABELS[s.matched_by]) {
    evidence.push(`How it was matched: ${MATCH_LABELS[s.matched_by]}.`);
  }
  if (s.exploratory_token_overlap != null) {
    evidence.push(
      `Syllabus topic overlap (exploratory): ${Math.round(s.exploratory_token_overlap * 100)}% of the new subject's topics also appear in the previous subject. Topic overlap alone is not academic equivalence.`
    );
  }
  if (s.workload_compatibility != null) {
    evidence.push(
      `Workload similarity: ${Math.round(s.workload_compatibility * 100)}% (lecture, tutorial and practical hours compared).`
    );
  }
  if (s.title_semantic_method) {
    evidence.push(
      s.title_semantic_method === "sentence-transformers"
        ? "Subject-name meaning comparison: AI embedding similarity (not just shared words)."
        : "Subject-name comparison: wording similarity only — run the detailed comparison for AI meaning similarity."
    );
  }
  if (s.syllabus_semantic_score != null) {
    evidence.push(
      `Syllabus meaning similarity: ${Math.round(s.syllabus_semantic_score * 100)}% (${s.syllabus_semantic_method === "sentence-transformers" ? "AI embeddings" : "wording fallback"}). Advisory only — not academic equivalence.`
    );
  }
  if (s.outcome_suggestions && s.outcome_suggestions.length > 0) {
    evidence.push(
      `Suggested learning-outcome matches: ${s.outcome_suggestions.map((o) => `${o.target_outcome_code ?? "?"} ← ${o.suggested_source_outcome_code ?? "no suggestion"}`).join("; ")}. These are suggestions for faculty review — not confirmed coverage.`
    );
  }
  if (s.cognitive_suggestion && s.cognitive_suggestion.status) {
    evidence.push(
      s.cognitive_suggestion.value != null
        ? `Cognitive-level comparison over the suggested matches: ${Math.round(Number(s.cognitive_suggestion.value) * 100)}% compatible (preliminary suggestion-based estimate).`
        : `Cognitive-level comparison over the suggested matches is unavailable (${s.cognitive_suggestion.status}).`
    );
  }
  if (s.prerequisite_preliminary?.status) {
    const p = s.prerequisite_preliminary;
    evidence.push(
      p.prerequisite_status === "unknown"
        ? "Prerequisite information for this new subject is not recorded — unknown, never assumed to be none."
        : p.prerequisite_status === "confirmed_none"
          ? "This new subject is recorded as having no prerequisites."
          : `Recorded prerequisites: satisfied from your previous subjects — ${(p.satisfied ?? []).join(", ") || "none"}; still to cover — ${(p.missing ?? []).join(", ") || "none"}.`
    );
  }
  return (
    <li className="border border-rule rounded-sm px-4 py-3">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="font-semibold break-words">{s.title}</span>
        <span className="text-xs text-ink-faint">
          {s.course_code}
          {s.semester ? ` · Semester ${s.semester}` : ""} · {s.credits} credits
        </span>
      </div>
      {isZeroCredit && completionText ? (
        <p className="text-sm text-ink-soft mt-1">{completionText}</p>
      ) : (
        <p className="text-sm text-ink-soft mt-1">
          {s.source_grade ? (
            <>
              Your grade: <strong className="text-ink">{s.source_grade}</strong>
              {s.grade_source === "preliminary" && (
                <span className="text-xs text-ink-faint"> (your entry — not yet checked by faculty)</span>
              )}
            </>
          ) : (
            "No grade checked yet"
          )}
        </p>
      )}
      <p className="text-sm text-ink-soft mt-0.5">{s.reason}</p>
      {s.category === "potential_transfer" && !s.shared_source_match && (
        <p className="text-xs text-ink-faint mt-1.5">
          Likely to carry forward — faculty will confirm whether it counts.
        </p>
      )}
      {s.shared_source_match && (
        <p className="flex items-start gap-1.5 text-xs text-ochre mt-1.5" role="note">
          <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden />
          <span>
            Shared previous subject: this previous subject also matches
            another new subject. Faculty will decide how it counts — its
            credits are not counted twice in the totals above.
          </span>
        </p>
      )}
      {evidence.length > 0 && (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs font-semibold text-wine min-h-[44px] inline-flex items-center">
            Why this estimate?
          </summary>
          <ul className="list-disc ml-5 mt-1 space-y-0.5 text-xs text-ink-soft">
            {evidence.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

/**
 * Step 4 — See Your Expected Result. A preliminary estimate built only
 * from the existing eligibility service: verified and preliminary
 * credits stay separate, potentially recognizable credits are never
 * presented as officially recognized, and subjects land in the four
 * plain-language groups. Missing institutional configuration produces
 * an honest "we need more information" state — nothing is invented.
 */
export default function StudentResult({
  user,
  embeddedCaseId,
}: {
  user: AuthUser;
  /** When set (wizard Step 4), show this case without the case picker. */
  embeddedCaseId?: number;
}) {
  const [params, setParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [summary, setSummary] = useState<EligibilitySummary | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const [semanticBusy, setSemanticBusy] = useState(false);
  const [semanticRan, setSemanticRan] = useState(false);
  // Phase 5: simplified competency/dependency view for the selected case
  const [skillsDeps, setSkillsDeps] = useState<any>(null);
  // Phase 6: preliminary pathway alternatives (advisory, non-binding)
  const [pathways, setPathways] = useState<any>(null);

  useEffect(() => {
    if (!summary?.case_id) { setPathways(null); return; }
    api
      .get<any>(`/pathways/cases/${summary.case_id}`)
      .then(setPathways)
      .catch(() => setPathways(null));
  }, [summary?.case_id]);

  useEffect(() => {
    const firstTarget = summary?.subjects?.find((s: any) => s.target_course_version_id);
    if (!summary || !firstTarget?.target_course_version_id) { setSkillsDeps(null); return; }
    api
      .get<any>(`/competencies/graph/dependencies?course_version_id=${firstTarget.target_course_version_id}&case_id=${summary.case_id}`)
      .then(setSkillsDeps)
      .catch(() => setSkillsDeps(null));
  }, [summary]);

  /* Explicit detailed assessment (Phase 3 final): only this button may load
   * the embedding model — normal page loads stay wording-only and fast. */
  const runDetailed = async () => {
    const id = selectedId || (cases[0] ? String(cases[0].id) : "");
    if (!id) return;
    setSemanticBusy(true);
    setErr("");
    try {
      setSummary(await eligibilityApi.summary(Number(id), true));
      setSemanticRan(true);
    } catch (e: any) {
      setErr(e.message || "Detailed comparison could not run.");
    } finally {
      setSemanticBusy(false);
    }
  };

  const selectedId = embeddedCaseId
    ? String(embeddedCaseId)
    : params.get("case_id") || "";

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const list = await studentsApi.list(false);
      setCases(list);
      const id = selectedId || (list[0] ? String(list[0].id) : "");
      if (!id) {
        setSummary(null);
        return;
      }
      setSummary(await eligibilityApi.summary(Number(id)));
    } catch (e: any) {
      setErr(e.message || "Could not load your result.");
      setSummary(null);
    } finally {
      setLoading(false);
    }
  }, [selectedId]);

  useEffect(() => {
    load();
  }, [load]);

  const policyMissing =
    !!summary &&
    (!summary.policy ||
      !summary.policy.results ||
      summary.policy.results.length === 0);

  const provisionalCount = summary
    ? summary.subjects.filter(
        (s) => s.provisional_syllabus || s.source_provisional_syllabus,
      ).length
    : 0;
  const groupStats = summary
    ? GROUPS.map((g) => {
        const items = summary.subjects.filter((s) => groupOf(s.category) === g.key);
        return {
          ...g,
          count: items.length,
          // Shared-source candidate credits are pending faculty allocation
          // and are excluded from the carry-forward total (shown in the
          // totals line instead) so the legend reconciles with the metrics.
          credits:
            items.reduce((acc, s) => acc + Number(s.credits || 0), 0) -
            items
              .filter(
                (s) =>
                  s.shared_source_match &&
                  (s.category === "direct_transfer" || s.category === "potential_transfer"),
              )
              .reduce((acc, s) => acc + Number(s.credits || 0), 0),
        };
      }).filter((g) => g.count > 0)
    : [];
  const groupTotal = groupStats.reduce((acc, g) => acc + g.count, 0);
  const candidateCarry =
    summary?.totals.candidate_carry_forward_credits ??
    (summary
      ? (summary.totals.transferable_credits ?? 0) +
        (summary.totals.potential_credits ?? 0) -
        (summary.totals.shared_source_pending_credits ?? 0)
      : 0);
  const gradingUnestablished =
    !!summary &&
    summary.totals.grading_scale_status != null &&
    summary.totals.grading_scale_status !== "established";

  return (
    <div>
      {!embeddedCaseId && (
        <PageHeader
          title={user.role === "student" ? "My Result" : "Eligibility Review"}
          subtitle="Your expected result: whether you can continue your studies, what you may carry forward, and what to do next."
        />
      )}
      {err && <ErrorNote message={err} />}

      {/* Persistent governance notice */}
      <div
        className="flex items-start gap-2 rounded-sm border border-violet/40 bg-violet/5 px-4 py-3 mb-6 text-sm"
        role="note"
      >
        <Info className="w-5 h-5 text-wine shrink-0" aria-hidden />
        <span>
          <strong>Expected result — not final university approval.</strong>{" "}
          This is an initial estimate from your uploaded marksheets. Faculty
          still need to verify your documents and may confirm or change these
          recommendations. Official credit recognition requires an authorized
          academic decision.
        </span>
      </div>

      {/* Explicit detailed assessment — the ONLY student action that may load
          the embedding model; page loads above never do. */}
      <div className="mb-6">
        <Button onClick={runDetailed} disabled={semanticBusy || loading}>
          {semanticBusy
            ? "Comparing subject meanings with AI… (first run may take ~15 seconds while the model loads)"
            : semanticRan
              ? "Re-run detailed meaning comparison"
              : "Run detailed comparison (AI meaning + outcome suggestions)"}
        </Button>
        <p className="text-xs text-ink-faint mt-2" role={semanticBusy ? "status" : undefined}>
          {summary?.semantic?.note ??
            "The quick estimate above compares wording only. The detailed comparison also uses AI meaning similarity when available and suggests learning-outcome matches for faculty — suggestions never confirm coverage."}
        </p>
      </div>

      {!embeddedCaseId && cases.length > 1 && (
        <div className="max-w-sm mb-6">
          <Field label="Application">
            <select
              className={inputCls}
              value={selectedId || (cases[0] ? String(cases[0].id) : "")}
              onChange={(e) => setParams({ case_id: e.target.value })}
              aria-label="Choose application"
            >
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code} — {c.name_or_alias}
                </option>
              ))}
            </select>
          </Field>
        </div>
      )}

      {loading && <p className="text-sm text-ink-soft">Loading your expected result…</p>}

      {!loading && cases.length === 0 && (
        <Card>
          <EmptyState message="No application yet. Start your application first, then your expected result will appear here." />
          <div className="mt-4">
            <Link
              to="/applications"
              className="inline-flex min-h-[52px] items-center justify-center rounded-sm bg-wine px-6 text-white font-semibold hover:bg-wine/90 focus-visible:outline-2 focus-visible:outline-violet"
            >
              Start my application
            </Link>
          </div>
        </Card>
      )}

      {summary && (
        <>
          <Card className="mb-6">
            <div aria-live="polite">
              <h2 className="text-lg font-semibold flex items-start gap-2">
                {summary.overall_status === "eligible" ? (
                  <>
                    <CheckCircle2 className="w-6 h-6 text-sage shrink-0" aria-hidden />
                    <span>
                      Can I continue my studies?{" "}
                      <span className="block text-sm font-normal text-ink-soft mt-1">
                        Based on current information, this looks possible —
                        faculty confirmation is still pending.
                      </span>
                    </span>
                  </>
                ) : summary.overall_status === "not_eligible_yet" ? (
                  <>
                    <XCircle className="w-6 h-6 text-danger shrink-0" aria-hidden />
                    <span>
                      Can I continue my studies?{" "}
                      <span className="block text-sm font-normal text-ink-soft mt-1">
                        Not yet with the current information. See what needs
                        work below.
                      </span>
                    </span>
                  </>
                ) : (
                  <>
                    <AlertTriangle className="w-6 h-6 text-ochre shrink-0" aria-hidden />
                    <span>
                      Can I continue my studies?{" "}
                      <span className="block text-sm font-normal text-ink-soft mt-1">
                        We need more information before this can be estimated
                        confidently.
                      </span>
                    </span>
                  </>
                )}
              </h2>
              <p className="text-sm text-ink-soft mt-2">
                Your previous studies: {summary.source_year ?? "—"} · New
                curriculum: {summary.target_year ?? "—"}
                {summary.completed_semester
                  ? ` · You have completed up to Semester ${summary.completed_semester} — your joining semester is decided by faculty`
                  : ""}
              </p>
            </div>

            {policyMissing && (
              <p className="flex items-start gap-2 rounded-sm border border-rule bg-paper px-3 py-2 text-sm text-ink-soft mt-4" role="note">
                <AlertTriangle className="w-4 h-4 text-ochre shrink-0 mt-0.5" aria-hidden />
                <span>
                  Your eligibility cannot be confirmed until university
                  policies are available. The estimates below use only the
                  academic information currently on file.
                </span>
              </p>
            )}

            {provisionalCount > 0 && (
              <p className="flex items-start gap-2 rounded-sm border border-rule bg-paper px-3 py-2 text-sm text-ink-soft mt-4" role="note">
                <AlertTriangle className="w-4 h-4 text-ochre shrink-0 mt-0.5" aria-hidden />
                <span>
                  Some estimates use syllabi that have not yet been
                  officially verified ({provisionalCount} subject
                  {provisionalCount === 1 ? "" : "s"}), so faculty may
                  change these estimates after checking the official
                  syllabus.
                </span>
              </p>
            )}

            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-4">
              <MetricCard
                label="Credits you have earned (checked)"
                value={summary.totals.credits_earned_verified ?? summary.totals.credits_earned}
                tone="ink"
                note="verified by the office"
              />
              <MetricCard
                label="Credits you have earned (your entries)"
                value={summary.totals.credits_earned_preliminary ?? 0}
                tone="ink"
                note={
                  gradingUnestablished
                    ? "from your marksheet — not yet verified; institutional passing rules are not configured yet"
                    : "from your marksheet — not yet verified"
                }
              />
              <MetricCard
                label="New credits that may carry forward (estimate)"
                value={candidateCarry}
                tone="sage"
                note="faculty confirm — shared-source credits below are not counted here"
              />
              <MetricCard
                label="Bridge learning (part subjects)"
                value={summary.totals.bridge_credits}
                tone="ochre"
                note="credits where part of the subject is new for you"
              />
            </div>
            <p className="text-xs text-ink-faint mt-2">
              New subjects to study: {summary.totals.new_subject_credits ?? 0} credits
              {(summary.totals.shared_source_pending_credits ?? 0) > 0 && (
                <> · Shared-source credits pending faculty decision: {summary.totals.shared_source_pending_credits} credits</>
              )}
              {(summary.totals.credits_recorded_scale_unavailable ?? 0) > 0 && (
                <> · Recorded credits awaiting an established grading scale: {summary.totals.credits_recorded_scale_unavailable} credits (not counted as verified earned yet)</>
              )}
              {" "}· Officially recognized credits: 0. Checked, preliminary and
              estimated credits are shown separately on purpose — nothing is
              officially recognized until faculty publish your approved study plan.
            </p>
          </Card>

          {groupTotal > 0 && (
            <Card className="mb-6" title="Your subjects at a glance">
              <div
                role="img"
                aria-label={`Subject distribution: ${groupStats.map((g) => `${g.title} ${g.count} subjects`).join(", ")}`}
                className="flex h-4 w-full overflow-hidden rounded-sm border border-rule"
              >
                {groupStats.map((g) => (
                  <div
                    key={g.key}
                    className={
                      g.key === "carry_forward"
                        ? "bg-sage"
                        : g.key === "bridge_learning"
                          ? "bg-ochre"
                          : g.key === "new_subjects"
                            ? "bg-wine"
                            : g.key === "repeat"
                              ? "bg-danger"
                              : "bg-ink-faint"
                    }
                    style={{ width: `${(g.count / groupTotal) * 100}%` }}
                  />
                ))}
              </div>
              <ul className="mt-3 space-y-1 text-sm text-ink-soft">
                {groupStats.map((g) => (
                  <li key={g.key}>
                    <span className="font-semibold text-ink">{g.title}:</span>{" "}
                    {g.count} subject{g.count === 1 ? "" : "s"} · {g.credits} credits
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card className="mb-6" title="Can I continue my studies? — checklist">
            <ul className="space-y-2.5">
              {summary.checklist.map((c) => (
                <li key={c.key} className="flex items-start gap-2 text-sm">
                  <StatusIcon status={c.status} />
                  <span>
                    <span className="font-semibold">{c.label}:</span>{" "}
                    <span className="text-ink-soft">{c.detail}</span>
                  </span>
                </li>
              ))}
              {summary.policy && summary.policy.results.length > 0 &&
                summary.policy.results.map((r, i) => (
                  <li key={r.rule_code ?? i} className="flex items-start gap-2 text-sm">
                    <StatusIcon status={r.status === "pass" ? "pass" : r.status === "fail" ? "fail" : "pending"} />
                    <span>
                      <span className="font-semibold">{r.name ?? r.rule_code}:</span>{" "}
                      <span className="text-ink-soft">{r.explanation}</span>
                    </span>
                  </li>
                ))}
            </ul>
          </Card>

          {/* Phase 4: Curriculum evolution advisory */}
          {summary.evolution_advisory && (
            <Card className="mb-6" title="Curriculum changes (advisory)">
              <p className="text-xs text-ink-faint italic mb-3">
                This section summarizes how the new curriculum differs from your previous
                curriculum year. It is advisory only — it does not change your eligibility
                estimate or credit calculations. Faculty review is required for any
                official decision.
              </p>
              {(() => {
                const evo = summary.evolution_advisory;
                if (!evo || evo.status === "no_analysis" || evo.status === "stale") {
                  return (
                    <div className="text-ink-faint italic">
                      {evo?.status === "stale" ? "A previous analysis exists but is stale — run a new detailed comparison." : "No curriculum evolution evidence available yet. Run a detailed comparison or wait for faculty analysis."}
                    </div>
                  );
                }
                if ((evo.status === "available" || evo.status === "preliminary") && evo.pairs?.length) {
                  return (
                    <div className="space-y-3">
                      {evo.pairs.map((pairEvo: any, idx: number) => (
                        <details key={idx} open={idx === 0}>
                          <summary className="cursor-pointer font-semibold text-sm min-h-[44px] inline-flex items-center gap-2">
                            {pairEvo.source_code ?? "?"} → {pairEvo.target_code ?? "?"}
                            <Badge tone="warn">advisory</Badge>
                            {evo.status === "preliminary" && <Badge tone="neutral">preliminary — not faculty analysed</Badge>}
                          </summary>
                          <div className="mt-3 space-y-2 text-sm">
                            <div className="grid sm:grid-cols-2 gap-2 text-[11px]">
                              <div>
                                <p className="font-semibold text-ink-faint">Source</p>
                                <p className="text-ink-soft">Authority: {pairEvo.advisory?.provenance?.source?.authority || "unknown"}</p>
                                {pairEvo.advisory?.provenance?.source?.source_document && <p className="text-ink-soft">Document: {pairEvo.advisory.provenance.source.source_document}</p>}
                              </div>
                              <div>
                                <p className="font-semibold text-ink-faint">Target</p>
                                <p className="text-ink-soft">Authority: {pairEvo.advisory?.provenance?.target?.authority || "unknown"}</p>
                                {pairEvo.advisory?.provenance?.target?.source_document && <p className="text-ink-soft">Document: {pairEvo.advisory.provenance.target.source_document}</p>}
                              </div>
                            </div>
                            {pairEvo.advisory?.curriculum_changes && (
                              <div>
                                <p className="font-semibold text-wine">Curriculum changes</p>
                                <p className="text-ink-soft">{pairEvo.advisory.curriculum_changes}</p>
                              </div>
                            )}
                            {pairEvo.advisory?.potential_learning_requirements && (
                              <div>
                                <p className="font-semibold text-ochre">Potential learning requirements</p>
                                <p className="text-ink-soft">{pairEvo.advisory.potential_learning_requirements}</p>
                              </div>
                            )}
                            {pairEvo.advisory?.detail_available && (
                              <p className="text-[10px] text-ink-faint italic">
                                Full evolution evidence (topic/outcome/prerequisite details) available in the
                                faculty Course Review tab.
                              </p>
                            )}
                          </div>
                        </details>
                      ))}
                    </div>
                  );
                }
                if ((evo.status === "available" || evo.status === "preliminary") && !evo.pairs?.length) {
                  return (
                    <div className="text-ink-faint italic">
                      Analysis available but no course pairs with evolution evidence.
                    </div>
                  );
                }
                // Fallback: check if any pair has a skipped_reason
                const anySkipped = evo.pairs?.some((p: any) => p.advisory?.skipped_reason);
                return (
                  <div className="text-ink-faint italic">
                    {anySkipped ? "Evolution evidence not available for some pairs." : "Evolution advisory not available."}
                  </div>
                );
              })()}
            </Card>
          )}

          {/* Phase 5: simplified skills/dependencies for the first target subject */}
          {skillsDeps && (
            <Card className="mb-6" title="Skills for your next subjects">
              <p className="text-xs text-ink-faint italic mb-3">
                Knowledge and skills your new subjects may require, and what faculty still
                need to verify. Nothing here is confirmed as achieved or missing until
                faculty review your evidence.
              </p>
              <ul className="space-y-2 text-sm">
                {(skillsDeps.student_evidence?.per_competency || skillsDeps.competencies_required || []).map((c: any, i: number) => (
                  <li key={i} className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold">{c.competency_name || c.competency_code || "Skill"}</span>
                    {c.evidence_state === "demonstrated" && <Badge tone="success">verified skill</Badge>}
                    {c.evidence_state && c.evidence_state !== "demonstrated" && c.evidence_state !== "unknown_evidence" && <Badge tone="warn">may need more learning — faculty to confirm</Badge>}
                    {(!c.evidence_state || c.evidence_state === "unknown_evidence") && <Badge tone="neutral">not yet verified</Badge>}
                  </li>
                ))}
                {!(skillsDeps.competencies_required || []).length && (
                  <li className="text-ink-faint italic">No configured skill requirements found for this subject yet.</li>
                )}
              </ul>
              <details className="mt-3">
                <summary className="cursor-pointer text-xs text-ink-faint min-h-[44px] inline-flex items-center">Why are these skills relevant?</summary>
                <ul className="list-disc ml-5 text-xs text-ink-soft mt-1 space-y-1">
                  {(skillsDeps.competencies_required || []).map((c: any, i: number) => (
                    <li key={i}>
                      {c.competency_name || c.competency_code} is required by the new subject
                      {c.required_level != null ? ` (required level ${c.required_level})` : ""}
                      {c.authority === "provisional" ? " — provisional suggestion, faculty to confirm" : ""}
                      {(c.paths || []).map((p: string[], j: number) => (
                        <span key={j} className="block">Evidence path: {p.join(" → ")}</span>
                      ))}
                    </li>
                  ))}
                  {(skillsDeps.direct_prerequisites || []).map((d: any, i: number) => (
                    <li key={`p${i}`}>Prerequisite subject before this one: course version #{d.course_version_row_id}</li>
                  ))}
                </ul>
              </details>
            </Card>
          )}

          {/* Phase 6: preliminary pathway alternatives */}
          {pathways && (
            <Card
              className="mb-6"
              title="Your possible pathways"
              titleExtra={
                <Badge
                  tone={
                    pathways.status === "analysis_backed" ? "success" : "warn"
                  }
                >
                  {pathways.status === "analysis_backed"
                    ? "Analysis-backed"
                    : "Preliminary"}
                </Badge>
              }
            >
              <p className="text-xs text-ink-faint italic mb-3">
                Preliminary, non-binding options based on the information currently on file.
                Faculty review and verified evidence are required for any official decision.
                Policy conditions apply independently — a strong subject match cannot override them.
              </p>
              {pathways.case_pathway && (
                <div className="mb-4 p-3 rounded-sm border border-ink-faint/20 bg-ink-faint/5">
                  <p className="font-semibold text-sm mb-2">Case-level pathway summary</p>
                  <ul className="list-disc ml-5 space-y-1 text-xs text-ink-soft">
                    {(Object.entries(pathways.case_pathway.feasibility_distribution || {}) as [string, number][]).map(([k, v], i: number) =>
                      v > 0 ? <li key={i}>{k.replace(/_/g, " ")}: {v} option(s)</li> : null
                    )}
                    {pathways.case_pathway.shared_source_conflicts?.length && (
                      <li className="text-ochre">
                        Shared-source conflicts: {pathways.case_pathway.shared_source_conflicts.join(", ")} — faculty allocation required
                      </li>
                    )}
                    {pathways.case_pathway.candidate_pathways?.length && (
                      <li>
                        Coherent preliminary route combinations: {pathways.case_pathway.candidate_pathways.length}
                        {pathways.case_pathway.incomplete_subjects?.length
                          ? ` · incomplete for ${pathways.case_pathway.incomplete_subjects.join(", ")}`
                          : ""}
                      </li>
                    )}
                    {pathways.case_pathway.notes?.map((n: string, i: number) => (
                      <li key={i} className="text-wine">{n}</li>
                    ))}
                  </ul>
                </div>
              )}
              <div className="space-y-4">
                {(pathways.subjects || []).map((s: any) => (
                  <div key={s.course_code}>
                    <p className="font-semibold text-sm">{s.course_code} — {s.title}</p>
                    <ul className="mt-1 space-y-1">
                      {(s.pathway_options || [])
                        .filter((o: any) => !o.feasibility.startsWith("unavailable_") && !o.feasibility.startsWith("blocked_"))
                        .map((o: any, i: number) => (
                          <li key={i} className="text-sm text-ink-soft">
                            <Badge tone={o.feasibility === "blocked_policy" ? "danger" : o.feasibility === "academically_feasible" ? "success" : "warn"}>
                              {o.pathway.replace(/_/g, " ")}
                            </Badge>{" "}
                            <span className="text-[11px]">{o.feasibility.replace(/_/g, " ")}</span>
                            <span className="block">{o.explanation}</span>
                          </li>
                        ))}
                    </ul>
                  </div>
                ))}
              </div>
              {pathways.case_pathway?.candidate_pathways?.length > 0 && (
                <details className="mt-3">
                  <summary className="cursor-pointer text-xs text-ink-faint min-h-[44px] inline-flex items-center">
                    See coherent route combinations ({pathways.case_pathway.candidate_pathways.length})
                  </summary>
                  <ul className="space-y-2 mt-2">
                    {pathways.case_pathway.candidate_pathways.map((candidate: any) => (
                      <li key={candidate.pathway_id} className="text-xs text-ink-soft border border-rule rounded-sm px-3 py-2">
                        <strong className="text-ink">{candidate.pathway_id.replace(/-/g, " ")}</strong>
                        {candidate.conditional && <Badge tone="warn">conditional</Badge>}
                        <span className="block mt-1">
                          Additional learning estimate: {candidate.additional_learning} subject unit(s)
                        </span>
                        {candidate.conditional_reasons?.map((reason: string) => (
                          <span key={reason} className="block text-ochre">{reason}</span>
                        ))}
                        {candidate.selected_options && (
                          <ul className="list-disc ml-5 mt-2 space-y-1 text-[11px]">
                            {Object.entries(candidate.selected_options).map(([courseCode, option]: [string, any]) => (
                              <li key={courseCode}>
                                <strong>{courseCode}</strong>: {PATHWAY_LABEL[option.pathway] ?? option.pathway.replace(/_/g, " ")}
                                <span className="ml-1">
                                  <Badge tone={pathwayTone(option.feasibility)}>
                                    {option.feasibility.replace(/_/g, " ")}
                                  </Badge>
                                </span>
                              </li>
                            ))}
                          </ul>
                        )}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
              {pathways.ranking_method && (
                <p className="text-[11px] text-ink-faint italic mt-3">
                  Ranking: {pathways.ranking_method.provenance}
                </p>
              )}
              <details className="mt-2">
                <summary className="cursor-pointer text-xs text-ink-faint min-h-[44px] inline-flex items-center">Blocked or unavailable options</summary>
                <ul className="list-disc ml-5 text-xs text-ink-soft mt-1">
                  {(pathways.subjects || []).flatMap((s: any) => (s.pathway_options || [])
                    .filter((o: any) => o.feasibility.startsWith("unavailable_") || o.feasibility.startsWith("blocked_"))
                    .map((o: any, i: number) => (
                      <li key={`${s.course_code}-${i}`}>{s.course_code}: {o.pathway.replace(/_/g, " ")} — {o.feasibility.replace(/_/g, " ")}</li>
                    )))}
                </ul>
              </details>
            </Card>
          )}

          {summary.subjects.length === 0 ? (
            <Card className="mb-6" title="Your subjects">
              <EmptyState message="No subjects to estimate yet. Upload your marksheets and confirm your information first — then your expected result will appear here." />
            </Card>
          ) : (
            GROUPS.map((g) => {
              const items = summary.subjects.filter(
                (s) => groupOf(s.category) === g.key,
              );
              if (!items.length) return null;
              return (
                <Card key={g.key} className="mb-6">
                  <details open={g.key === "carry_forward"}>
                    <summary className="cursor-pointer font-semibold text-base min-h-[44px] inline-flex items-center gap-2">
                      {g.title} ({items.length})
                    </summary>
                    <p className="text-sm text-ink-soft mt-2 mb-3">{g.hint}</p>
                    <ul className="space-y-3">
                      {items.map((s) => (
                        <SubjectRow key={`${s.semester}-${s.course_code}`} s={s} />
                      ))}
                    </ul>
                  </details>
                </Card>
              );
            })
          )}

          {summary.extra_subjects.length > 0 && (
            <Card className="mb-6" title="Extra subjects you studied">
              <p className="text-sm text-ink-soft mb-2">
                These subjects remain part of your academic history and are
                included in your earned-credits total above. No new-curriculum
                subject currently matches them, so they do not add to the
                carry-forward estimate:
              </p>
              <ul className="list-disc ml-5 space-y-1 text-sm text-ink-soft">
                {summary.extra_subjects.map((s) => (
                  <li key={s.course_code}>
                    {s.title} ({s.course_code}){s.grade ? ` — grade ${s.grade}` : ""}
                  </li>
                ))}
              </ul>
            </Card>
          )}

          <Card title="What should I do next?">
            <ul className="space-y-2 text-sm text-ink-soft">
              <li>
                <strong className="text-ink">1.</strong> Check the subjects
                above. If anything looks wrong, go back to Step 3 and correct it.
              </li>
              <li>
                <strong className="text-ink">2.</strong> Submit your application
                for faculty review when you are ready — your expected result
                does not change into an approval until faculty decide.
              </li>
              <li>
                <strong className="text-ink">3.</strong> After submission, track
                progress and any faculty feedback under <strong className="text-ink">Updates</strong>.
              </li>
            </ul>
            {!embeddedCaseId && (
              <div className="mt-4">
                <Link
                  to="/applications"
                  className="inline-flex min-h-[52px] items-center justify-center rounded-sm bg-wine px-6 text-white font-semibold hover:bg-wine/90 focus-visible:outline-2 focus-visible:outline-violet"
                >
                  Go to my application
                </Link>
              </div>
            )}
            <div className="mt-4">
              <Badge tone="info">Expected result — not final university approval</Badge>
            </div>
          </Card>
        </>
      )}
    </div>
  );
}
