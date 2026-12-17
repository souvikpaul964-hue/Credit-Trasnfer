import { Link } from "react-router-dom";
import { MarksheetProfile, StudentGapRow, StudentGapsResult } from "../lib/api";
import { useStudentOverview } from "../hooks/useStudentOverview";
import { Badge, Button, Card, EmptyState, ErrorNote, LoadingBlock, MetricCard } from "./ui";
import { CreditCategoryBadge } from "./credit";

type EvidenceRef = { file: string; page: number | null };

const basename = (p: string) => p.split(/[\\/]/).pop() ?? p;

/** course_code → marksheet PDF + page, from every source-role gap row. */
function collectEvidence(gaps: StudentGapsResult): Map<string, EvidenceRef> {
  const map = new Map<string, EvidenceRef>();
  for (const r of allRows(gaps)) {
    if (r.role === "source" && r.source_filename) {
      map.set(r.course_code, { file: r.source_filename, page: r.source_page });
    }
  }
  return map;
}

function allRows(gaps: StudentGapsResult): StudentGapRow[] {
  return [
    ...gaps.potentially_equivalent,
    ...gaps.unmatched_previous_courses,
    ...gaps.new_target_requirements,
    ...gaps.failed_incomplete,
    ...gaps.insufficient_evidence,
    ...gaps.non_credit_audit,
    ...gaps.target_non_credit_audit,
    ...(gaps.gpc_courses ?? []),
    ...(gaps.unclassified_zero_credit ?? []),
  ];
}

/** Evidence-based earned credits per source semester (pass grades only). */
function earnedBySemester(gaps: StudentGapsResult): Map<number, number> {
  const map = new Map<number, number>();
  for (const r of allRows(gaps)) {
    if (r.role === "source" && r.semester != null && r.pass_status === "pass" && r.credit_earned) {
      map.set(r.semester, (map.get(r.semester) ?? 0) + r.credit_earned);
    }
  }
  return map;
}

function GapSection({
  title,
  note,
  rows,
  badgeTone,
  headerBadge,
}: {
  title: string;
  note: string;
  rows: StudentGapRow[];
  badgeTone?: string;
  headerBadge?: string;
}) {
  return (
    <Card className="mb-4">
      <div className="flex items-baseline justify-between gap-2 mb-1">
        <p className="text-sm font-semibold">{title}</p>
        <span className="flex items-center gap-2">
          {headerBadge && <Badge tone="info">{headerBadge}</Badge>}
          <Badge tone={badgeTone ?? (rows.length > 0 ? "warn" : "neutral")}>{rows.length}</Badge>
        </span>
      </div>
      <p className="text-xs text-ink-faint mb-2">{note}</p>
      {rows.length === 0 ? (
        <p className="text-xs text-ink-faint">None.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="data w-full">
            <thead>
              <tr>
                <th>Course</th>
                <th>Sem</th>
                <th>Cr</th>
                <th>Workload (h)</th>
                <th>Credit category</th>
                <th>Grade evidence</th>
                <th>Marksheet source</th>
                <th>Detail</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={`${r.role}-${r.record_id ?? r.course_code}`} className="hover:bg-paper-deep/50">
                  <td className="text-xs">
                    <span className="mono">{r.course_code}</span> {r.course_name}
                    {r.course_type && <span className="text-ink-faint"> · {r.course_type}</span>}
                  </td>
                  <td className="mono text-xs">{r.semester ?? "—"}</td>
                  <td className="mono text-xs">{r.credits ?? "—"}</td>
                  <td className="mono text-xs">{r.workload_hours ?? "—"}</td>
                  <td className="text-[11px]">
                    {r.credit_category ? (
                      <CreditCategoryBadge
                        category={r.credit_category}
                        label={r.credit_category_label}
                      />
                    ) : (
                      <span className="text-ink-faint">—</span>
                    )}
                    {r.needs_manual_review && (
                      <span className="ml-1">
                        <Badge tone="warn">review</Badge>
                      </span>
                    )}
                  </td>
                  <td className="mono text-xs">
                    {r.letter_grade
                      ? `${r.letter_grade}${
                          r.marks_obtained != null
                            ? ` (${r.marks_obtained}${r.marks_full != null ? `/${r.marks_full}` : ""})`
                            : ""
                        }${r.credit_earned != null ? ` · ${r.credit_earned} cr` : ""}`
                      : (r.pass_status ?? "no grade evidence")}
                  </td>
                  <td className="text-[11px] mono text-ink-soft">
                    {r.source_filename ? (
                      <>
                        {r.source_filename} · p.{r.source_page ?? "?"}
                      </>
                    ) : (
                      <span className="text-ink-faint">not printed on grade card</span>
                    )}
                  </td>
                  <td className="text-xs">
                    {r.targets.length > 0 && (
                      <span className="flex flex-wrap gap-1 mb-1">
                        {r.targets.map((t) => (
                          <Badge key={t.course_code} tone="warn">
                            → {t.course_code} · {t.mapping_classification} · faculty review · not
                            approved
                          </Badge>
                        ))}
                      </span>
                    )}
                    {r.advisory && <Badge tone="info">advisory</Badge>}{" "}
                    {r.confirmed_deficiency && <Badge tone="danger">confirmed deficiency</Badge>}
                    {r.targets.length === 0 && !r.advisory && !r.confirmed_deficiency && (
                      <span className="text-ink-faint">{r.reason}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}

function SemesterResults({
  profile,
  evMap,
  earned,
}: {
  profile: MarksheetProfile;
  evMap: Map<string, EvidenceRef>;
  earned: Map<number, number>;
}) {
  const semesters = [...(profile.semesters ?? [])].sort((a, b) => a.semester - b.semester);
  if (semesters.length === 0) {
    return <EmptyState message="No semester results are stored for this student." />;
  }
  return (
    <div>
      {semesters.map((s) => {
        const earnedCr = earned.get(s.semester);
        return (
          <div key={s.semester} className="mb-5">
            <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 mb-2">
              <p className="font-display text-sm">
                Semester {s.semester} · {s.academic_year}
              </p>
              <Badge tone={s.result === "PP" ? "success" : "warn"}>Result {s.result}</Badge>
              {s.sgpa != null && <span className="text-[11px] mono text-ink-soft">SGPA {s.sgpa}</span>}
              <span className="text-[11px] text-ink-soft">
                {s.marksheet_credit_total} cr
                {s.curriculum_credit_total != null ? ` (curriculum ${s.curriculum_credit_total})` : ""}
              </span>
              {earnedCr != null && (
                <span className="text-[11px] text-sage font-semibold">
                  earned {earnedCr} cr (pass evidence)
                </span>
              )}
              <span className="text-[11px] text-ink-faint mono">{basename(s.source_pdf)}</span>
            </div>
            <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Code</th>
                    <th>Subject</th>
                    <th>Grade</th>
                    <th>Cr (card)</th>
                    <th>Marksheet evidence</th>
                  </tr>
                </thead>
                <tbody>
                  {s.subjects.map((r) => {
                    const ev = evMap.get(r.code);
                    return (
                      <tr key={r.code} className="hover:bg-paper-deep/50">
                        <td className="mono text-xs">{r.code}</td>
                        <td className="text-xs">{r.name}</td>
                        <td className="mono text-xs">
                          {r.letter_grade ?? "—"}
                          {r.grade_point != null ? ` (${r.grade_point})` : ""}
                        </td>
                        <td className="mono text-xs">{r.marksheet_credit ?? "—"}</td>
                        <td className="text-[11px] mono text-ink-soft">
                          {ev ? (
                            <>
                              {ev.file} · p.{ev.page ?? "?"}
                            </>
                          ) : (
                            <>
                              {basename(s.source_pdf)} · p.—
                            </>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        );
      })}
    </div>
  );
}

export default function StudentOverview() {
  const { loading, error, emptyCurriculum, studentCase, profile, gaps, refresh } =
    useStudentOverview();

  if (loading) return <LoadingBlock label="Loading student academic overview…" />;

  // Fresh installation (no curriculum imported yet): a valid initial state,
  // not a failure. Guide the administrator through first setup.
  if (emptyCurriculum) {
    return (
      <Card title="Student Academic Overview">
        <p className="font-display text-lg mb-1">Welcome to Academic Recovery</p>
        <p className="text-sm text-ink-soft leading-relaxed mb-4">
          This is a fresh installation — no curriculum has been imported yet, so
          there is nothing to analyse. That is expected right after setup.
          Complete these steps to get started:
        </p>
        <ol className="list-decimal ml-5 space-y-2 text-sm text-ink-soft mb-4">
          <li>
            <strong className="text-ink">Import the curriculum.</strong> Open{" "}
            <Link to="/curriculum" className="text-wine font-semibold hover:underline">
              Curriculum Intelligence → Sources &amp; Import
            </Link>{" "}
            and import the official programme PDFs (or upload new PDFs there) —
            entirely from the browser, no command line needed.
          </li>
          <li>
            <strong className="text-ink">Create a student case</strong> under
            Applications and attach the student’s semesters.
          </li>
          <li>
            <strong className="text-ink">Upload marksheets</strong> and verify
            grades, then run the analysis for faculty review.
          </li>
        </ol>
        <p className="text-xs text-ink-faint mb-4">
          Detailed syllabus PDFs are an optional later enhancement that an
          administrator can add once the core curriculum is imported.
        </p>
        <div className="flex flex-wrap gap-2">
          <Link to="/curriculum">
            <Button>Import curriculum</Button>
          </Link>
          <Button variant="ghost" onClick={refresh}>
            Reload
          </Button>
        </div>
      </Card>
    );
  }

  if (error) {
    const unreachable =
      /failed to fetch|networkerror|load failed/i.test(error);
    return (
      <Card title="Student Academic Overview">
        <ErrorNote
          message={
            unreachable
              ? "Could not reach the server. Check that the application backend is running, then retry."
              : `Could not load the overview. (${error})`
          }
        />
        <Button variant="ghost" onClick={refresh}>
          Retry
        </Button>
      </Card>
    );
  }

  if (!studentCase || !gaps) {
    return (
      <Card title="Student Academic Overview">
        <EmptyState
          message="No real student case is stored. Illustrative demo cases are excluded from this view — add a case or load the research database to see the academic overview."
          action={<Button variant="ghost" onClick={refresh}>Reload</Button>}
        />
      </Card>
    );
  }

  const s = gaps.summary;
  const evMap = collectEvidence(gaps);
  const earned = earnedBySemester(gaps);

  // Faculty-approved credits: only mappings explicitly approved (none of the
  // stored mappings are — every one still requires faculty review).
  const approvedRows = gaps.potentially_equivalent.filter(
    (r) => r.auto_approved === true || r.requires_faculty_review === false
  );
  const approvedCredits = approvedRows.reduce((sum, r) => sum + (r.credit_earned ?? 0), 0);

  const cmp = profile?.curriculum_comparison ?? null;
  const st = profile?.student;

  const tiles = [
    { label: "Earned credits (evidence)", value: s.earned_credits_pass_evidence, tone: "sage" as const, note: "pass-grade marksheet evidence only" },
    { label: "Potential equivalences", value: s.potentially_equivalent, tone: "ochre" as const, note: "awaiting faculty review — not approved" },
    { label: "Faculty-approved credits", value: approvedCredits, tone: "ink" as const, note: approvedRows.length > 0 ? `${approvedRows.length} row(s) approved` : "none approved yet" },
    { label: "Unmatched previous courses", value: s.unmatched_previous_courses, tone: "wine" as const, note: "advisory — NOT backlogs" },
    { label: "New target requirements", value: s.new_target_requirements, tone: "ochre" as const, note: "advisory — not confirmed deficiencies" },
    { label: "Source zero-credit audit", value: s.non_credit_audit, tone: "wine" as const, note: "zero-credit source courses (F) — no credit" },
    { label: "Target zero-credit audit", value: s.target_non_credit_audit, tone: "wine" as const, note: "zero-credit target courses (G) — no credit" },
    { label: "GPC / qualifying courses", value: s.gpc_courses ?? 0, tone: "ink" as const, note: "section H — kept separate from audit" },
    { label: "Zero-credit needing review", value: s.unclassified_zero_credit ?? 0, tone: "ochre" as const, note: "section I — never assumed audit" },
    { label: "Mappings available", value: s.mappings_available, tone: "sage" as const, note: `${gaps.source.year} ↔ ${gaps.target.year} stored equivalences` },
  ];

  return (
    <Card
      className="mb-6"
      title={`Student Academic Overview — ${studentCase.name_or_alias}`}
      titleExtra={
        <span className="text-[11px] text-ink-faint font-normal">
          {studentCase.case_code} · {studentCase.programme}
          {st ? ` · batch ${st.batch} · ${st.institution}` : ""} · real records only — no demo data
        </span>
      }
    >
      {/* Advisory banner — nothing here is an approved transfer. */}
      <div className="border border-wine bg-wine/10 rounded-sm px-4 py-3 mb-4">
        <p className="text-sm font-semibold text-wine">
          Advisory analysis — faculty approval remains the final authority; nothing below is an
          approved credit transfer or a confirmed deficiency.
        </p>
        <p className="text-xs text-ink-soft mt-1">
          {gaps.case.case_code} · {gaps.case.name_or_alias} · curriculum {gaps.source.year} →{" "}
          {gaps.target.year} · earned credits (pass evidence only):{" "}
          {s.earned_credits_pass_evidence} · target credits not counted:{" "}
          {s.target_credits_not_counted} · mappings available: {s.mappings_available}
        </p>
      </div>

      {/* Metric tiles */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">
        {tiles.map((t) => (
          <MetricCard key={t.label} label={t.label} value={t.value} tone={t.tone} note={t.note} />
        ))}
      </div>

      {/* Curriculum transition 2023 → 2026 */}
      <div className="rule-line pt-3 mb-5">
        <p className="font-semibold uppercase tracking-wider text-[10px] text-ink-faint mb-1">
          Curriculum transition analysis — {gaps.source.year} → {gaps.target.year}
        </p>
        {cmp ? (
          <p className="text-xs text-ink-soft">
            unchanged {cmp.counts.unchanged ?? 0} · recoded {cmp.counts.recoded ?? 0} ·
            code-reuse conflicts {cmp.counts.code_reuse_conflicts ?? 0} · added{" "}
            {cmp.counts.added ?? 0} · removed {cmp.counts.removed ?? 0}. {cmp.disclaimer}
          </p>
        ) : (
          <p className="text-xs text-ink-soft">
            Stored comparison counts are unavailable for this case — year transition shown from the
            curriculum versions themselves.
          </p>
        )}
        <p className="text-xs text-ink-faint mt-1">
          Evidence-based earned credits: {s.earned_credits_pass_evidence} · not counted toward
          target: {s.target_credits_not_counted} · faculty-approved: {approvedCredits}
        </p>
      </div>

      {/* Semester-wise results 1–3 with marksheet evidence references */}
      <Card className="mb-5" title="Semester-wise results (Semesters 1–3)">
        <p className="text-xs text-ink-faint mb-3">
          Grades and credits exactly as printed on the stored grade cards; the evidence column
          references the marksheet PDF and page held with each academic record.
        </p>
        {profile ? (
          <SemesterResults profile={profile} evMap={evMap} earned={earned} />
        ) : (
          <EmptyState message="No marksheet profile is available — semester results cannot be shown." />
        )}
      </Card>

      {/* Separated categories */}
      <GapSection
        title={`A · Potential equivalences (${gaps.source.year} → ${gaps.target.year})`}
        note="Potential matches only: requires_faculty_review = true, auto_approved = false, content status pending_detailed_syllabus. Kept strictly separate from approved credits."
        rows={gaps.potentially_equivalent}
        headerBadge="faculty review required"
      />

      <Card className="mb-4">
        <div className="flex items-baseline justify-between gap-2 mb-1">
          <p className="text-sm font-semibold">Faculty-approved credits</p>
          <Badge tone={approvedRows.length > 0 ? "success" : "neutral"}>{approvedCredits}</Badge>
        </div>
        <p className="text-xs text-ink-faint">
          Credits confirmed by faculty approval — distinct from the potential equivalences above.
        </p>
        {approvedRows.length === 0 ? (
          <p className="text-xs text-ink-soft mt-2">
            None yet — 0 credits are faculty-approved. Every stored equivalence mapping still
            requires faculty review; approval is recorded only by faculty, never automatically.
          </p>
        ) : (
          <div className="overflow-x-auto mt-2">
            <table className="data w-full">
              <thead>
                <tr>
                  <th>Course</th>
                  <th>Cr earned</th>
                  <th>Grade</th>
                </tr>
              </thead>
              <tbody>
                {approvedRows.map((r) => (
                  <tr key={r.record_id ?? r.course_code}>
                    <td className="mono text-xs">{r.course_code}</td>
                    <td className="mono text-xs">{r.credit_earned ?? "—"}</td>
                    <td className="mono text-xs">{r.letter_grade ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <GapSection
        title="B · Unmatched previous courses"
        note="Completed source courses with no target match — a curriculum fact, NOT a student backlog. Advisory listing only."
        rows={gaps.unmatched_previous_courses}
        badgeTone="wine"
        headerBadge="not backlogs"
      />

      <GapSection
        title="C · New target requirements"
        note="Positive-credit target courses absent from the student's passed source history — advisory candidates, NOT confirmed deficiencies."
        rows={gaps.new_target_requirements}
        headerBadge="advisory"
      />

      {gaps.failed_incomplete.length > 0 && (
        <GapSection
          title="D · Failed / incomplete source courses"
          note="Classified only from printed fail/incomplete/absent grade evidence."
          rows={gaps.failed_incomplete}
          badgeTone="danger"
        />
      )}

      {gaps.insufficient_evidence.length > 0 && (
        <GapSection
          title="E · Insufficient evidence"
          note="No printed grade evidence — academic-record verification does not imply examination completion."
          rows={gaps.insufficient_evidence}
        />
      )}

      <GapSection
        title="F · Source non-credit / audit courses"
        note="Zero-credit SOURCE courses — classified separately, never as failed, incomplete, or backlogs."
        rows={gaps.non_credit_audit}
        badgeTone="neutral"
        headerBadge="zero-credit source"
      />

      <GapSection
        title="G · Target non-credit / audit courses"
        note="Zero-credit TARGET audit courses — listed separately; never failed, incomplete, a confirmed deficiency, or part of the new target requirements."
        rows={gaps.target_non_credit_audit}
        badgeTone="neutral"
        headerBadge="zero-credit target"
      />

      <GapSection
        title="H · GPC / qualifying courses"
        note="GPC courses (source and target) keep their own category even at zero credits — they are never reclassified as audit, never counted as earned or transferable credit, and never auto-approved."
        rows={gaps.gpc_courses ?? []}
        badgeTone="info"
        headerBadge="GPC / qualifying"
      />

      <GapSection
        title="I · Zero-credit courses needing classification review"
        note="Zero-credit courses WITHOUT an explicit audit or GPC marker — NOT assumed to be audit courses. A faculty member must classify them manually before any decision."
        rows={gaps.unclassified_zero_credit ?? []}
        badgeTone="warn"
        headerBadge="manual review"
      />

      <div className="rule-line pt-3 mt-1">
        <p className="text-xs text-ink-faint italic">{gaps.disclaimer}</p>
        <p className="text-[11px] text-wine font-semibold mt-2">
          Remaining academic requirements shown here are advisory, not confirmed deficiencies.
          Faculty approval remains the final authority — this view never approves credit transfer.
        </p>
      </div>
    </Card>
  );
}
