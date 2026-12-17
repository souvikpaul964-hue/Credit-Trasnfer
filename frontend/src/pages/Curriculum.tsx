import { useCallback, useEffect, useState } from "react";
import {
  api,
  AuthUser,
  Course,
  curriculumApi,
  publicApi,
  StudentCase,
  StudentGapRow,
  StudentGapsResult,
} from "../lib/api";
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
  Tabs,
  inputCls,
} from "../components/ui";
import { CreditCategoryBadge } from "../components/credit";

type Tab = "explorer" | "years" | "gaps" | "sources" | "versions";

type CurriculumVersion = {
  id: number;
  year: number;
  title_original: string;
  programme: string;
  track_code: string;
  university: string;
  department_original: string | null;
  format: string | null;
  marks_scheme: string | null;
  declared_total_credits: number | null;
  declared_total_marks: number | null;
  computed_total_credits: number | null;
  computed_total_marks: number | null;
  semester_count: number;
  course_count: number;
  validation: any;
  components: any[] | null;
};

type VersionDetail = CurriculumVersion & {
  semesters: {
    id: number;
    number: number;
    label: string;
    source_page: number | null;
    declared_total_credits: number | null;
    computed_total_credits: number | null;
    declared_total_marks: number | null;
    computed_total_marks: number | null;
    declared_l_hours_raw: string | null;
    courses: any[];
  }[];
};

type SourceRow = {
  id: number;
  file_path: string;
  file_name: string;
  sha256: string;
  status: string;
  curriculum_year: number | null;
  programme_title_detected: string | null;
  last_error: string | null;
  last_imported_at: string | null;
  runs: { id: number; status: string; triggered_by: string | null; message: string | null; error: string | null; created_at: string | null }[];
};

const TABS: { id: Tab; label: string }[] = [
  { id: "explorer", label: "Curriculum Explorer" },
  { id: "years", label: "Year Compare" },
  { id: "gaps", label: "Equivalence & Gaps" },
  { id: "sources", label: "Sources & Import" },
  { id: "versions", label: "Course Versions" },
];

export default function Curriculum({ user }: { user: AuthUser }) {
  const isAdmin = user.role === "admin";
  const [tab, setTab] = useState<Tab>("explorer");
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");

  // Explorer
  const [versions, setVersions] = useState<CurriculumVersion[]>([]);
  const [detail, setDetail] = useState<VersionDetail | null>(null);
  const [q, setQ] = useState("");

  // Year compare
  const [srcId, setSrcId] = useState("");
  const [tgtId, setTgtId] = useState("");
  const [yearResult, setYearResult] = useState<any>(null);

  // Gaps
  const [gSrc, setGSrc] = useState("");
  const [gTgt, setGTgt] = useState("");
  const [gaps, setGaps] = useState<any>(null);
  const [equiv, setEquiv] = useState<any>(null);

  // Student-specific gap analysis (case-bound, advisory)
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [sgCaseId, setSgCaseId] = useState("");
  const [studentGaps, setStudentGaps] = useState<StudentGapsResult | null>(null);
  const [studentBusy, setStudentBusy] = useState(false);

  // Sources
  const [sources, setSources] = useState<SourceRow[]>([]);
  const [importing, setImporting] = useState(false);
  const [importResults, setImportResults] = useState<any[] | null>(null);
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);

  // Detailed syllabus browser import (Phase 6)
  const [sylProgrammes, setSylProgrammes] = useState<any[]>([]);
  const [sylProgrammeId, setSylProgrammeId] = useState("");
  const [sylProgrammeName, setSylProgrammeName] = useState("");
  const [sylUniversityName, setSylUniversityName] = useState("");
  const [sylYear, setSylYear] = useState("2023");
  const [sylSemester, setSylSemester] = useState("3");
  const [sylAuthority, setSylAuthority] = useState("university_provided");
  const [sylFile, setSylFile] = useState<File | null>(null);
  const [sylPreview, setSylPreview] = useState<any>(null);
  const [sylBusy, setSylBusy] = useState("");
  const [sylDocs, setSylDocs] = useState<any[]>([]);

  // Curriculum structure import metadata + preview (dynamic governance)
  // Structure metadata is kept separate from the detailed-syllabus form so
  // the two workflows never share (or overwrite) each other's year,
  // programme or institution selection.
  const [structPreview, setStructPreview] = useState<any>(null);
  const [structBusy, setStructBusy] = useState(false);
  const [structAuthority, setStructAuthority] = useState("unknown");
  const [structResolve, setStructResolve] = useState(false);
  const [structProgrammeId, setStructProgrammeId] = useState("");
  const [structProgrammeName, setStructProgrammeName] = useState("");
  const [structInstitution, setStructInstitution] = useState("");
  const [structYear, setStructYear] = useState("");

  // Course versions (legacy compare)
  const [courses, setCourses] = useState<Course[]>([]);
  const [courseId, setCourseId] = useState("");
  const [vSrc, setVSrc] = useState("");
  const [vTgt, setVTgt] = useState("");
  const [cmpResult, setCmpResult] = useState<any>(null);

  const loadVersions = useCallback(() => {
    api.get<CurriculumVersion[]>("/curriculum/versions").then(setVersions).catch((e) => setErr(e.message));
  }, []);

  useEffect(() => {
    loadVersions();
    api.get<SourceRow[]>("/curriculum/sources").then(setSources).catch(() => undefined);
    api.get<Course[]>("/courses").then(setCourses).catch((e) => setErr(e.message));
    api.get<StudentCase[]>("/students").then(setCases).catch(() => undefined);
    publicApi
      .programmes()
      .then((r) => setSylProgrammes(r.programmes ?? []))
      .catch(() => undefined);
    api.get<any[]>("/syllabus/documents").then(setSylDocs).catch(() => undefined);
  }, [loadVersions]);

  const openVersion = async (id: number) => {
    setErr("");
    try {
      setDetail(await api.get<VersionDetail>(`/curriculum/versions/${id}`));
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const runYearCompare = async () => {
    setErr("");
    setYearResult(null);
    try {
      setYearResult(
        await api.get<any>(
          `/curriculum/compare-years?source=${srcId}&target=${tgtId}`
        )
      );
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const runGaps = async () => {
    setErr("");
    setOk("");
    setGaps(null);
    setEquiv(null);
    try {
      const built = await api.post<any>("/curriculum/equivalence/build", {
        source_version_id: Number(gSrc),
        target_version_id: Number(gTgt),
      });
      const [eq, gp] = await Promise.all([
        api.get<any>(`/curriculum/equivalence?source=${gSrc}&target=${gTgt}`),
        api.get<any>(`/curriculum/transfer-gaps?source=${gSrc}&target=${gTgt}`),
      ]);
      setEquiv(eq);
      setGaps(gp);
      setOk(
        built.created > 0
          ? `Built ${built.created} advisory mappings.`
          : "Mappings already present (cached)."
      );
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const runStudentGaps = async () => {
    setErr("");
    setStudentGaps(null);
    if (!sgCaseId || !gSrc || !gTgt || gSrc === gTgt) return;
    setStudentBusy(true);
    try {
      setStudentGaps(
        await curriculumApi.studentGaps(Number(sgCaseId), Number(gSrc), Number(gTgt))
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setStudentBusy(false);
    }
  };

  const runImport = async (force: boolean) => {
    setErr("");
    setOk("");
    setImporting(true);
    try {
      const res = await api.post<any>("/curriculum/import", { force });
      setImportResults(res.results);
      setSources(await api.get<SourceRow[]>("/curriculum/sources"));
      loadVersions();
      publicApi
        .programmes()
        .then((r) => setSylProgrammes(r.programmes ?? []))
        .catch(() => undefined);
      const failed = res.results.filter((r: any) => r.status === "failed");
      setOk(
        failed.length
          ? `Import finished with ${failed.length} failure(s).`
          : `Import finished: ${res.results
              .map((r: any) => `${r.source_path.split("/").pop()} [${r.status}]`)
              .join(" · ")}`
      );
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setImporting(false);
    }
  };

  /** Metadata only — used for the preview request (no stale bindings). */
  const structMetaFields = (): Record<string, string> => {
    const f: Record<string, string> = { document_authority: structAuthority };
    if (structProgrammeId) f.programme_id = structProgrammeId;
    else {
      if (structProgrammeName.trim()) f.programme_name = structProgrammeName.trim();
      if (structInstitution.trim()) f.institution_name = structInstitution.trim();
    }
    if (structYear.trim()) f.year = structYear.trim();
    return f;
  };

  /** Metadata + the binding produced by the reviewed preview. */
  const structFields = (): Record<string, string> => {
    const f = structMetaFields();
    if (structPreview?.detected?.sha256) f.expected_sha256 = structPreview.detected.sha256;
    if (structPreview?.preview_binding) f.preview_binding = structPreview.preview_binding;
    if (structPreview?.requires_conflict_resolution)
      f.resolve_conflicts = structResolve ? "true" : "false";
    return f;
  };

  /** A preview is usable only when it parsed, and it is discarded whenever
   *  the document or the reviewed metadata changes. */
  const structPreviewValid =
    !!structPreview &&
    structPreview.supported === true &&
    !!structPreview.preview_binding &&
    !!structPreview.detected?.sha256;

  const runStructurePreview = async () => {
    if (!uploadFile) return;
    setErr("");
    setOk("");
    setStructBusy(true);
    try {
      const res = await api.uploadWithFields<any>(
        "/curriculum/upload-preview",
        uploadFile,
        structMetaFields(),
      );
      setStructPreview(res);
      setStructResolve(false);
      if (!res.supported) setErr(res.error || "This PDF could not be parsed as a curriculum structure document.");
    } catch (e: any) {
      setStructPreview(null);
      setErr(e.message);
    } finally {
      setStructBusy(false);
    }
  };

  const runUpload = async () => {
    if (!uploadFile) return;
    // Defence in depth: the import is always bound to a reviewed preview.
    if (!structPreviewValid) {
      setErr("Run a successful structure preview before importing.");
      return;
    }
    setErr("");
    setOk("");
    setUploading(true);
    try {
      const res = await api.uploadWithFields<any>("/curriculum/upload", uploadFile, structFields());
      setImportResults(res.results);
      setSources(await api.get<SourceRow[]>("/curriculum/sources"));
      loadVersions();
      publicApi
        .programmes()
        .then((r) => setSylProgrammes(r.programmes ?? []))
        .catch(() => undefined);
      const mine = res.results.find((r: any) => r.status === "imported");
      setOk(
        mine
          ? `Uploaded "${res.saved_as}" and imported it (${res.results.length} file result(s); already-imported files are skipped).`
          : `Uploaded "${res.saved_as}". Import results: ${res.results
              .map((r: any) => `${r.source_path.split("/").pop()} [${r.status}]`)
              .join(" · ")}`
      );
      setUploadFile(null);
      setStructPreview(null);
      setStructResolve(false);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setUploading(false);
    }
  };

  const sylFields = (): Record<string, string> => {
    const f: Record<string, string> = {
      year: sylYear,
      semester: sylSemester,
      authority_class: sylAuthority,
    };
    if (sylProgrammeId) f.programme_id = sylProgrammeId;
    else {
      if (sylProgrammeName.trim()) f.programme_name = sylProgrammeName.trim();
      if (sylUniversityName.trim()) f.university_name = sylUniversityName.trim();
    }
    return f;
  };

  const runSyllabusPreview = async () => {
    if (!sylFile) return;
    setErr("");
    setOk("");
    setSylBusy("preview");
    try {
      const res = await api.uploadWithFields<any>("/syllabus/import-preview", sylFile, sylFields());
      setSylPreview(res);
    } catch (e: any) {
      setSylPreview(null);
      setErr(e.message);
    } finally {
      setSylBusy("");
    }
  };

  const runSyllabusImport = async () => {
    if (!sylFile) return;
    setErr("");
    setOk("");
    setSylBusy("import");
    try {
      const res = await api.uploadWithFields<any>("/syllabus/import", sylFile, sylFields());
      setOk(
        `Detailed syllabus imported: ${res.courses_inserted} course(s) added, ${res.courses_updated} updated, ${res.outcomes_written} outcome(s), ${res.modules_written} module(s). ${res.created_version ? "New curriculum version created. " : ""}${res.created_courses ? `${res.created_courses} curriculum course(s) created from the structure table. ` : ""}${res.analyses_marked_stale ? `${res.analyses_marked_stale} stored analysis result(s) marked stale.` : ""}`,
      );
      setSylPreview(null);
      setSylDocs(await api.get<any[]>("/syllabus/documents").catch(() => sylDocs));
      loadVersions();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setSylBusy("");
    }
  };

  const compareVersions = async () => {
    setErr("");
    setCmpResult(null);
    try {
      setCmpResult(
        await api.post("/curriculum/compare", {
          course_id: Number(courseId),
          source_version_label: vSrc,
          target_version_label: vTgt,
        })
      );
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const versionOptions = versions.map((v) => (
    <option key={v.id} value={v.id}>
      {v.year} — {v.title_original.slice(0, 60)}
    </option>
  ));

  const filteredDetail = detail
    ? {
        ...detail,
        semesters: detail.semesters.map((s) => ({
          ...s,
          courses: q
            ? s.courses.filter(
                (c: any) =>
                  c.course_code.toLowerCase().includes(q.toLowerCase()) ||
                  c.course_name.toLowerCase().includes(q.toLowerCase())
              )
            : s.courses,
        })),
      }
    : null;

  const section = (title: string, obj: any) => (
    <div className="mb-4">
      <p className="text-xs font-semibold uppercase tracking-wider text-wine mb-1">{title}</p>
      <div className="flex flex-wrap gap-1">
        {obj?.unchanged?.length > 0 && <Badge tone="success">unchanged: {obj.unchanged.join(", ")}</Badge>}
        {obj?.added?.length > 0 && <Badge tone="warn">added: {obj.added.join(", ")}</Badge>}
        {obj?.removed?.length > 0 && <Badge tone="danger">removed: {obj.removed.join(", ")}</Badge>}
        {obj?.modified?.length > 0 && (
          <Badge tone="wine">
            modified: {obj.modified.map((m: any) => (typeof m === "string" ? m : `${m.code} (${m.score})`)).join(", ")}
          </Badge>
        )}
        {obj?.potentially_equivalent?.length > 0 && (
          <Badge>
            equiv. wording:{" "}
            {obj.potentially_equivalent
              .map((m: any) => (typeof m === "string" ? m : `${m.source}≈${m.target} (${m.score})`))
              .join("; ")}
          </Badge>
        )}
        {obj?.requires_faculty_review?.length > 0 && (
          <Badge tone="danger">faculty review: {obj.requires_faculty_review.join(", ")}</Badge>
        )}
      </div>
    </div>
  );

  const course = courses.find((c) => String(c.id) === courseId);

  const instNames = [...new Set(versions.map((v) => v.university).filter(Boolean))];
  const yearRange = versions.length
    ? `${Math.min(...versions.map((v) => v.year))}–${Math.max(...versions.map((v) => v.year))}`
    : null;

  return (
    <div>
      <PageHeader
        title="Curriculum Intelligence"
        subtitle={
          versions.length === 0
            ? "No curricula imported yet — import your official curriculum PDFs below to get started."
            : `Imported curricula (${instNames.join(", ") || "institution from records"} · ${yearRange}), imported read-only from source PDFs. Every course keeps its source filename and page. Equivalence is advisory and title-level only unless detailed syllabus content is imported.`
        }
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      <Tabs
        tabs={TABS.map((t) => ({ key: t.id, label: t.label }))}
        active={tab}
        onChange={setTab}
        ariaLabel="Curriculum sections"
      />

      {/* ---------------- Explorer ---------------- */}
      {tab === "explorer" && (
        <div>
          {versions.length === 0 ? (
            <EmptyState message="No curricula imported yet. Open the Sources & Import tab and press Import." />
          ) : (
            <div className="grid md:grid-cols-2 gap-4 mb-6">
              {versions.map((v) => (
                <Card key={v.id}>
                  <div className="flex justify-between items-start gap-2">
                    <div>
                      <p className="text-lg font-semibold text-ink">{v.year}</p>
                      <p className="text-sm text-ink-soft">{v.title_original}</p>
                      <p className="text-xs text-ink-faint mt-1">
                        {v.department_original} · {v.format} · {v.marks_scheme}
                      </p>
                    </div>
                    <Button
                      onClick={() => openVersion(v.id)}
                    >
                      Open
                    </Button>
                  </div>
                  <div className="flex flex-wrap gap-1 mt-3">
                    <Badge>
                      credits {v.declared_total_credits} / {v.computed_total_credits}
                    </Badge>
                    <Badge>
                      marks {v.declared_total_marks} / {v.computed_total_marks}
                    </Badge>
                    <Badge tone={v.validation?.footer_matches_semester_marks ? "success" : "warn"}>
                      {v.validation?.footer_matches_semester_marks
                        ? "footer = semester sums"
                        : `source discrepancy: footer ${v.validation?.footer_declared_marks} vs sums ${v.validation?.semester_sum_marks}`}
                    </Badge>
                    <Badge>{v.semester_count} semesters · {v.course_count} courses</Badge>
                  </div>
                </Card>
              ))}
            </div>
          )}

          {filteredDetail && (
            <Card>
              <div className="flex flex-wrap justify-between items-center gap-3 mb-4">
                <div>
                  <p className="text-lg font-semibold text-ink">{filteredDetail.year} curriculum</p>
                  <p className="text-xs text-ink-faint">{filteredDetail.title_original}</p>
                </div>
                <input
                  className={`${inputCls} md:w-64`}
                  placeholder="Filter code or name…"
                  aria-label="Filter courses by code or name"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                />
              </div>
              {filteredDetail.semesters.map((s) => (
                <div key={s.id} className="mb-5">
                  <div className="flex flex-wrap items-center gap-2 mb-2">
                    <p className="text-xs font-semibold uppercase tracking-wider text-wine">
                      {s.label} (page {s.source_page})
                    </p>
                    <Badge>
                      credits {s.declared_total_credits} / {s.computed_total_credits}
                    </Badge>
                    <Badge>
                      marks {s.declared_total_marks} / {s.computed_total_marks}
                    </Badge>
                    {s.declared_l_hours_raw && (
                      <Badge tone="neutral">L/T/P {s.declared_l_hours_raw}/{(s as any).declared_t_hours_raw}/{(s as any).declared_p_hours_raw}</Badge>
                    )}
                  </div>
                  <div className="overflow-x-auto">
                    <table className="data w-full text-sm">
                      <thead>
                        <tr className="text-left text-xs uppercase tracking-wider text-ink-faint border-b border-line">
                          <th className="py-1 pr-3">Code</th>
                          <th className="py-1 pr-3">Name</th>
                          <th className="py-1 pr-3">Cr</th>
                          <th className="py-1 pr-3">CIA/TEE</th>
                          <th className="py-1 pr-3">Type</th>
                          <th className="py-1 pr-3">Page</th>
                        </tr>
                      </thead>
                      <tbody>
                        {s.courses.map((c: any) => (
                          <tr key={c.id} className="border-b border-line/50 align-top">
                            <td className="py-1 pr-3 font-mono text-xs">{c.course_code}</td>
                            <td className="py-1 pr-3">
                              {c.course_name}
                              {c.is_elective_group && c.elective_group && (
                                <div className="text-xs text-ink-faint mt-0.5">
                                  options:{" "}
                                  {c.elective_group.options
                                    .map((o: any) => `${o.option_label}. ${o.title}`)
                                    .join(" · ")}
                                </div>
                              )}
                            </td>
                            <td className="py-1 pr-3">{c.credits}</td>
                            <td className="py-1 pr-3 text-xs">
                              {c.cia_marks ?? "—"}/{c.tee_marks ?? "—"}
                            </td>
                            <td className="py-1 pr-3 text-xs">
                              {c.course_type ?? "—"}
                              {c.is_audit ? " (audit)" : ""}
                              {c.component_kind === "gpc" ? " (gpc)" : ""}
                            </td>
                            <td className="py-1 pr-3 text-xs">{c.source_page}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
              {filteredDetail.components && filteredDetail.components.length > 0 && (
                <div className="mt-2">
                  <p className="text-xs font-semibold uppercase tracking-wider text-wine mb-1">
                    Non-course components (verbatim)
                  </p>
                  {filteredDetail.components.map((c: any, i: number) => (
                    <p key={i} className="text-xs text-ink-soft">
                      [{c.kind}, p.{c.page}] {c.text}
                    </p>
                  ))}
                </div>
              )}
            </Card>
          )}
        </div>
      )}

      {/* ---------------- Year compare ---------------- */}
      {tab === "years" && (
        <div>
          <Card className="mb-6">
            <div className="grid md:grid-cols-3 gap-3 items-end">
              <Field label="Source year">
                <select className={inputCls} value={srcId} onChange={(e) => setSrcId(e.target.value)}>
                  <option value="">Select…</option>
                  {versionOptions}
                </select>
              </Field>
              <Field label="Target year">
                <select className={inputCls} value={tgtId} onChange={(e) => setTgtId(e.target.value)}>
                  <option value="">Select…</option>
                  {versionOptions}
                </select>
              </Field>
              <Button
                onClick={runYearCompare}
                disabled={!srcId || !tgtId || srcId === tgtId}
              >
                Compare years
              </Button>
            </div>
          </Card>
          {!yearResult ? (
            <EmptyState message="Pick two curriculum years to see structural changes: added / removed / recoded courses and code-reuse conflicts." />
          ) : (
            <Card>
              <div className="flex flex-wrap gap-2 mb-4">
                <Badge>
                  {yearResult.source.year} → {yearResult.target.year}
                </Badge>
                <Badge tone="warn">{yearResult.semantic_method}</Badge>
                <Badge tone="wine">{yearResult.content_status}</Badge>
                {yearResult.totals?.marks_scheme_changed && <Badge tone="warn">marks scheme changed</Badge>}
                {yearResult.cached !== undefined && (
                  <Badge tone={yearResult.cached ? "emerald" : "warn"}>
                    {yearResult.cached ? "Cached" : "Recomputed"}
                    {yearResult.fingerprint && <span className="ml-1 text-[9px]">(fp: {yearResult.fingerprint.slice(0, 8)})</span>}
                  </Badge>
                )}
              </div>
              <div className="flex flex-wrap gap-1 mb-4">
                {Object.entries(yearResult.counts || {}).map(([k, v]) => (
                  <Badge key={k}>
                    {k}: {String(v)}
                  </Badge>
                ))}
                <Badge tone="warn">
                  credits Δ {yearResult.totals?.credits_delta}
                </Badge>
              </div>

              <p className="text-xs font-semibold uppercase tracking-wider text-wine mb-1">
                Code reuse conflicts (same code, different content)
              </p>
              <div className="overflow-x-auto mb-4">
                <table className="data w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs uppercase tracking-wider text-ink-faint border-b border-line">
                      <th className="py-1 pr-3">Code</th>
                      <th className="py-1 pr-3">Source</th>
                      <th className="py-1 pr-3">Target</th>
                      <th className="py-1 pr-3">Title sim.</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(yearResult.code_reuse_conflicts || []).map((c: any) => (
                      <tr key={c.course_code} className="border-b border-line/50">
                        <td className="py-1 pr-3 font-mono text-xs">{c.course_code}</td>
                        <td className="py-1 pr-3">{c.source_name}</td>
                        <td className="py-1 pr-3">{c.target_name}</td>
                        <td className="py-1 pr-3">{c.title_similarity ?? "—"}</td>
                      </tr>
                    ))}
                    {(yearResult.code_reuse_conflicts || []).length === 0 && (
                      <tr>
                        <td colSpan={4} className="py-2 text-ink-faint text-xs">
                          None.
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>

              {[
                ["Recoded (title kept, code changed)", yearResult.recoded],
                ["Added", yearResult.added],
                ["Removed", yearResult.removed],
              ].map(([label, rows]: any) => (
                <div key={label} className="mb-3">
                  <p className="text-xs font-semibold uppercase tracking-wider text-wine mb-1">{label}</p>
                  <div className="flex flex-wrap gap-1">
                    {(rows || []).slice(0, 40).map((r: any) => (
                      <Badge key={r.course_code || `${r.source_code}->${r.target_code}`}>
                        {r.course_code
                          ? `${r.course_code} ${r.course_name}`
                          : `${r.source_code}→${r.target_code} ${r.course_name}`}
                      </Badge>
                    ))}
                    {(rows || []).length > 40 && <Badge>+{rows.length - 40} more</Badge>}
                    {(rows || []).length === 0 && <span className="text-xs text-ink-faint">None.</span>}
                  </div>
                </div>
              ))}

              <div className="mb-2">
                <p className="text-xs font-semibold uppercase tracking-wider text-wine mb-1">
                  Elective option titles
                </p>
                <div className="flex flex-wrap gap-1">
                  <Badge tone="success">+{yearResult.elective_options?.added?.length ?? 0} new</Badge>
                  <Badge tone="danger">−{yearResult.elective_options?.removed?.length ?? 0} dropped</Badge>
                </div>
              </div>
              <p className="text-xs text-ink-faint italic">{yearResult.disclaimer}</p>
            </Card>
          )}
        </div>
      )}

      {/* ---------------- Equivalence & gaps ---------------- */}
      {tab === "gaps" && (
        <div>
          <Card className="mb-6">
            <div className="grid md:grid-cols-3 gap-3 items-end">
              <Field label="Source year">
                <select className={inputCls} value={gSrc} onChange={(e) => setGSrc(e.target.value)}>
                  <option value="">Select…</option>
                  {versionOptions}
                </select>
              </Field>
              <Field label="Target year">
                <select className={inputCls} value={gTgt} onChange={(e) => setGTgt(e.target.value)}>
                  <option value="">Select…</option>
                  {versionOptions}
                </select>
              </Field>
              <Button
                onClick={runGaps}
                disabled={!gSrc || !gTgt || gSrc === gTgt}
              >
                Build &amp; show gaps
              </Button>
            </div>
          </Card>
          {!gaps ? (
            <EmptyState message="Build advisory equivalence mappings between two years and see source courses with no plausible target match." />
          ) : (
            <div className="grid lg:grid-cols-2 gap-4">
              <Card>
                <p className="text-lg font-semibold text-ink mb-2">Transfer gaps</p>
                <div className="flex flex-wrap gap-1 mb-3">
                  <Badge>mapped {gaps.summary.mapped}</Badge>
                  <Badge tone="warn">gaps {gaps.summary.gaps}</Badge>
                  <Badge>gap credits {gaps.summary.gap_credits} / {gaps.summary.source_total_credits}</Badge>
                </div>
                <div className="overflow-x-auto">
                  <table className="data w-full text-sm">
                    <thead>
                      <tr className="text-left text-xs uppercase tracking-wider text-ink-faint border-b border-line">
                        <th className="py-1 pr-3">Code</th>
                        <th className="py-1 pr-3">Name</th>
                        <th className="py-1 pr-3">Cr</th>
                        <th className="py-1 pr-3">Sem</th>
                      </tr>
                    </thead>
                    <tbody>
                      {gaps.gaps.map((g: any) => (
                        <tr key={g.id} className="border-b border-line/50">
                          <td className="py-1 pr-3 font-mono text-xs">{g.course_code}</td>
                          <td className="py-1 pr-3">{g.course_name}</td>
                          <td className="py-1 pr-3">{g.credits}</td>
                          <td className="py-1 pr-3">{g.semester ?? "—"}</td>
                        </tr>
                      ))}
                      {gaps.gaps.length === 0 && (
                        <tr>
                          <td colSpan={4} className="py-2 text-xs text-ink-faint">
                            No gaps — every source course has a plausible target match.
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
                <p className="text-xs text-ink-faint italic mt-3">{gaps.disclaimer}</p>
              </Card>
              <Card>
                <p className="text-lg font-semibold text-ink mb-2">
                  Equivalence mappings ({equiv?.count ?? 0})
                </p>
                <div className="flex flex-wrap gap-1 mb-3">
                  {Object.entries(
                    (equiv?.mappings || []).reduce((acc: any, m: any) => {
                      acc[m.classification] = (acc[m.classification] || 0) + 1;
                      return acc;
                    }, {})
                  ).map(([k, v]) => (
                    <Badge key={k}>
                      {k}: {String(v)}
                    </Badge>
                  ))}
                </div>
                <div className="overflow-x-auto max-h-[28rem] overflow-y-auto">
                  <table className="data w-full text-sm">
                    <thead>
                      <tr className="text-left text-xs uppercase tracking-wider text-ink-faint border-b border-line">
                        <th className="py-1 pr-3">Source</th>
                        <th className="py-1 pr-3">Target</th>
                        <th className="py-1 pr-3">Class</th>
                        <th className="py-1 pr-3">Sim.</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(equiv?.mappings || []).map((m: any) => (
                        <tr key={m.id} className="border-b border-line/50">
                          <td className="py-1 pr-3 text-xs">
                            {m.source.code} {m.source.name}
                          </td>
                          <td className="py-1 pr-3 text-xs">
                            {m.target.code} {m.target.name}
                          </td>
                          <td className="py-1 pr-3 text-xs">{m.classification}</td>
                          <td className="py-1 pr-3 text-xs">{m.scores?.title_similarity ?? "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="text-xs text-ink-faint italic mt-3">
                  Every mapping requires faculty review · content status:{" "}
                  {equiv?.mappings?.[0]?.content_status ?? "pending_detailed_syllabus"}
                </p>
              </Card>
            </div>
          )}

          {/* -------- Student-specific analysis (case-bound, advisory) -------- */}
          <Card className="mt-6">
            <p className="text-lg font-semibold text-ink mb-2">Student-specific gap analysis</p>
            <div className="grid md:grid-cols-3 gap-3 items-end">
              <Field label="Student case">
                <select
                  className={inputCls}
                  value={sgCaseId}
                  onChange={(e) => {
                    setSgCaseId(e.target.value);
                    setStudentGaps(null);
                  }}
                >
                  <option value="">Select…</option>
                  {cases.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.case_code} — {c.name_or_alias}
                    </option>
                  ))}
                </select>
              </Field>
              <div className="md:col-span-2">
                <Button
                  onClick={runStudentGaps}
                  disabled={!sgCaseId || !gSrc || !gTgt || gSrc === gTgt || studentBusy}
                >
                  {studentBusy ? "Analysing…" : "Run Student Analysis"}
                </Button>
                <p className="text-xs text-ink-faint mt-2">
                  Uses only records linked to the selected case (source & target roles) plus grade-card
                  evidence. Uses the source/target years selected above; if mappings available is 0,
                  run “Build & show gaps” first.
                </p>
              </div>
            </div>
          </Card>

          {studentGaps && (
            <div className="mt-4">
              <div className="border border-wine bg-wine/10 rounded-sm px-4 py-3 mb-4">
                <p className="text-sm font-semibold text-wine">
                  Faculty approval required — nothing below is an approved credit transfer.
                </p>
                <p className="text-xs text-ink-soft mt-1">
                  {studentGaps.case.case_code} · {studentGaps.case.name_or_alias} · source{" "}
                  {studentGaps.source.year} → target {studentGaps.target.year} · earned credits (pass
                  grade evidence only): {studentGaps.summary.earned_credits_pass_evidence} · target
                  credits not counted: {studentGaps.summary.target_credits_not_counted} · mappings
                  available: {studentGaps.summary.mappings_available}
                </p>
              </div>

              {(
                [
                  [
                    "A · Potentially equivalent — faculty review required",
                    studentGaps.potentially_equivalent,
                    "Potential matches only: requires_faculty_review = true, auto_approved = false, content status pending_detailed_syllabus.",
                  ],
                  [
                    "B · Unmatched previous courses — not backlog",
                    studentGaps.unmatched_previous_courses,
                    "Completed source courses with no target match — a curriculum fact, NOT a student backlog.",
                  ],
                  [
                    "C · New target requirement candidates — advisory only",
                    studentGaps.new_target_requirements,
                    "Positive-credit target courses absent from the student's passed source history — advisory candidates, NOT confirmed deficiencies.",
                  ],
                  [
                    "D · Failed / incomplete source courses",
                    studentGaps.failed_incomplete,
                    "Classified only from printed fail/incomplete/absent grade evidence.",
                  ],
                  [
                    "E · Insufficient evidence",
                    studentGaps.insufficient_evidence,
                    "No printed grade evidence — academic-record verification does not imply examination completion.",
                  ],
                  [
                    "F · Non-credit / audit courses (source)",
                    studentGaps.non_credit_audit,
                    "Zero-credit SOURCE audit courses — classified separately, never as failed or incomplete.",
                  ],
                  [
                    "G · Target non-credit / audit courses",
                    studentGaps.target_non_credit_audit,
                    "Zero-credit TARGET audit courses — listed separately; never failed, incomplete, a confirmed deficiency, or part of Section C.",
                  ],
                  [
                    "H · GPC / qualifying courses",
                    studentGaps.gpc_courses ?? [],
                    "GPC courses (source and target) keep their own category even at zero credits — never reclassified as audit, never counted as earned or transferable credit.",
                  ],
                  [
                    "I · Zero-credit courses needing classification review",
                    studentGaps.unclassified_zero_credit ?? [],
                    "Zero-credit courses WITHOUT an explicit audit or GPC marker — NOT assumed to be audit; manual classification review required.",
                  ],
                ] as [string, StudentGapRow[], string][]
              ).map(([title, rows, note]) => (
                <Card key={title} className="mb-4">
                  <div className="flex items-baseline justify-between gap-2 mb-1">
                    <p className="text-sm font-semibold">{title}</p>
                    <Badge tone={rows.length > 0 ? "warn" : "neutral"}>{rows.length}</Badge>
                  </div>
                  <p className="text-xs text-ink-faint mb-2">{note}</p>
                  {rows.length === 0 ? (
                    <p className="text-xs text-ink-faint">None.</p>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="data w-full text-sm">
                        <thead>
                          <tr className="text-left text-xs uppercase tracking-wider text-ink-faint border-b border-line">
                            <th className="py-1 pr-3">Course</th>
                            <th className="py-1 pr-3">Sem</th>
                            <th className="py-1 pr-3">Cr</th>
                            <th className="py-1 pr-3">Workload (h)</th>
                            <th className="py-1 pr-3">Credit category</th>
                            <th className="py-1 pr-3">Grade evidence</th>
                            <th className="py-1 pr-3">Verified</th>
                            <th className="py-1 pr-3">Classification / detail</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((r) => (
                            <tr
                              key={`${r.role}-${r.record_id ?? r.course_code}`}
                              className="border-b border-line/50"
                            >
                              <td className="py-1 pr-3 text-xs">
                                <span className="font-mono">{r.course_code}</span> {r.course_name}
                                {r.course_type && (
                                  <span className="text-ink-faint"> · {r.course_type}</span>
                                )}
                                {r.source_filename && (
                                  <span className="text-ink-faint">
                                    {" "}
                                    · {r.source_filename} p.{r.source_page ?? "?"}
                                  </span>
                                )}
                              </td>
                              <td className="py-1 pr-3 text-xs">{r.semester ?? "—"}</td>
                              <td className="py-1 pr-3 text-xs">{r.credits ?? "—"}</td>
                              <td className="py-1 pr-3 text-xs">{r.workload_hours ?? "—"}</td>
                              <td className="py-1 pr-3 text-xs">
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
                              <td className="py-1 pr-3 text-xs">
                                {r.letter_grade
                                  ? `${r.letter_grade}${
                                      r.marks_obtained != null
                                        ? ` (${r.marks_obtained}${
                                            r.marks_full != null ? `/${r.marks_full}` : ""
                                          })`
                                        : ""
                                    }${r.credit_earned != null ? ` · ${r.credit_earned} cr` : ""}`
                                  : (r.pass_status ?? "no grade evidence")}
                              </td>
                              <td className="py-1 pr-3 text-xs">
                                {r.verified == null ? "—" : r.verified ? "yes" : "no"}
                              </td>
                              <td className="py-1 pr-3 text-xs">
                                {r.targets.length > 0 ? (
                                  <span className="flex flex-wrap gap-1">
                                    {r.targets.map((t) => (
                                      <Badge key={t.course_code} tone="warn">
                                        → {t.course_code} · {t.mapping_classification} · faculty
                                        review · not approved
                                      </Badge>
                                    ))}
                                  </span>
                                ) : (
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
              ))}
              <p className="text-xs text-ink-faint italic mt-2">{studentGaps.disclaimer}</p>
            </div>
          )}
        </div>
      )}

      {/* ---------------- Sources & import ---------------- */}
      {tab === "sources" && (
        <div>
          <Card className="mb-6">
            <div className="flex flex-wrap items-center gap-3">
              <Button
                onClick={() => runImport(false)}
                disabled={importing || !isAdmin}
              >
                {importing ? "Importing…" : "Import PDFs (skip already-imported)"}
              </Button>
              <Button
                variant="secondary"
                onClick={() => runImport(true)}
                disabled={importing || !isAdmin}
              >
                Force re-import
              </Button>
              <span className="text-xs text-ink-faint">
                On-demand only — never runs at startup.
              </span>
            </div>
            {isAdmin ? (
              <div className="rule-line mt-4 pt-4">
                <p className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-2">
                  Upload a curriculum PDF
                </p>
                <div className="grid sm:grid-cols-3 gap-3 max-w-4xl mb-3">
                  <Field label="Programme (existing)">
                    <select
                      className={inputCls}
                      value={structProgrammeId}
                      onChange={(e) => {
                        setStructProgrammeId(e.target.value);
                        setStructPreview(null);
                        setStructResolve(false);
                      }}
                      aria-label="Structure programme"
                    >
                      <option value="">New programme…</option>
                      {sylProgrammes.map((p: any) => (
                        <option key={p.programme_id} value={p.programme_id}>
                          {p.programme_name}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field label="New programme name (if creating)">
                    <input
                      className={inputCls}
                      value={structProgrammeName}
                      disabled={!!structProgrammeId}
                      onChange={(e) => {
                        setStructProgrammeName(e.target.value);
                        setStructPreview(null);
                        setStructResolve(false);
                      }}
                      placeholder="Detected from the document when reliable"
                    />
                  </Field>
                  <Field label="Institution (if creating / correcting detection)">
                    <input
                      className={inputCls}
                      value={structInstitution}
                      disabled={!!structProgrammeId}
                      onChange={(e) => {
                        setStructInstitution(e.target.value);
                        setStructPreview(null);
                        setStructResolve(false);
                      }}
                      placeholder="Detected from the document when reliable"
                    />
                  </Field>
                  <Field label="Curriculum year (if detection is missing)">
                    <input
                      className={inputCls}
                      value={structYear}
                      onChange={(e) => {
                        setStructYear(e.target.value);
                        setStructPreview(null);
                        setStructResolve(false);
                      }}
                      aria-label="Structure curriculum year"
                    />
                  </Field>
                  <Field label="Document authority (explicit)">
                    <select
                      className={inputCls}
                      value={structAuthority}
                      onChange={(e) => {
                        setStructAuthority(e.target.value);
                        setStructPreview(null);
                        setStructResolve(false);
                      }}
                      aria-label="Structure document authority"
                    >
                      <option value="unknown">Unknown — not asserted official</option>
                      <option value="university_provided">University provided (official)</option>
                      <option value="reconstructed_provisional">Reconstructed provisional</option>
                    </select>
                  </Field>
                </div>
                <div className="flex flex-wrap items-center gap-3">
                  <input
                    type="file"
                    accept=".pdf,application/pdf"
                    className="text-xs"
                    aria-label="Curriculum PDF to upload and import"
                    onChange={(e) => {
                      setUploadFile(e.target.files?.[0] || null);
                      setStructPreview(null);
                      setStructResolve(false);
                    }}
                  />
                  <Button
                    variant="secondary"
                    onClick={runStructurePreview}
                    disabled={!uploadFile || structBusy || uploading}
                  >
                    {structBusy ? "Parsing…" : "Preview structure"}
                  </Button>
                  <Button
                    onClick={runUpload}
                    disabled={
                      !uploadFile ||
                      !structPreviewValid ||
                      uploading ||
                      importing ||
                      (!!structPreview?.requires_conflict_resolution && !structResolve)
                    }
                  >
                    {uploading ? "Uploading & importing…" : "Upload & import"}
                  </Button>
                </div>
                {!structPreviewValid && uploadFile && !structBusy && (
                  <p className="text-[11px] text-ink-faint mt-2">
                    Preview the document before importing — the import is bound to the
                    exact previewed file and reviewed metadata.
                  </p>
                )}
                {structPreview && (
                  <div className="mt-3">
                    {structPreview.supported ? (
                      <>
                        <div className="flex flex-wrap gap-1 mb-2">
                          <Badge tone="info">
                            {structPreview.detected.university_name || "institution not detected"} ·{" "}
                            {structPreview.detected.programme_title} ·{" "}
                            {structPreview.detected.effective_year ?? structPreview.detected.year_detected ?? "year ?"} ·{" "}
                            {structPreview.semesters?.length ?? 0} semester(s)
                          </Badge>
                          {structPreview.existing?.duplicate_document && (
                            <Badge tone="warn">already imported (same file hash)</Badge>
                          )}
                          {structPreview.existing?.curriculum_version_id && (
                            <Badge tone="neutral">
                              existing version: {structPreview.existing.course_count} course(s)
                            </Badge>
                          )}
                        </div>
                        {structPreview.conflicts?.length > 0 && (
                          <div className="mt-2">
                            <ErrorNote
                              message={`Metadata conflicts need explicit resolution before import: ${structPreview.conflicts.join(" · ")}`}
                            />
                            <label className="flex items-start gap-2 mt-2 text-xs">
                              <input
                                type="checkbox"
                                checked={structResolve}
                                onChange={(e) => setStructResolve(e.target.checked)}
                                aria-label="Resolve metadata conflicts using administrator-supplied values"
                              />
                              <span>
                                I reviewed these conflicts and confirm the administrator-supplied
                                institution/year values above should be used for this import.
                              </span>
                            </label>
                          </div>
                        )}
                        {structPreview.warnings?.length > 0 && (
                          <InfoNote
                            message={
                              <span>
                                {structPreview.warnings.map((w: string, i: number) => (
                                  <span key={i} className="block">• {w}</span>
                                ))}
                              </span>
                            }
                          />
                        )}
                        <div className="overflow-x-auto mt-2 max-h-64 overflow-y-auto">
                          <table className="data w-full">
                            <thead>
                              <tr>
                                <th>Sem</th><th>Code</th><th>Course</th><th>Credits</th><th>Type</th><th>L·T·P</th>
                              </tr>
                            </thead>
                            <tbody>
                              {structPreview.semesters?.flatMap((s: any) =>
                                (s.courses || []).map((c: any) => (
                                  <tr key={`${s.number}-${c.course_code}`}>
                                    <td>{s.number}</td>
                                    <td className="mono">{c.course_code}</td>
                                    <td>{c.course_name}</td>
                                    <td>{c.credits ?? "—"}</td>
                                    <td>{c.course_type ?? "—"}</td>
                                    <td>{c.lecture_hours ?? "—"}·{c.tutorial_hours ?? "—"}·{c.practical_hours ?? "—"}</td>
                                  </tr>
                                )),
                              )}
                            </tbody>
                          </table>
                        </div>
                      </>
                    ) : (
                      <ErrorNote message={structPreview.error || "This PDF could not be parsed as a curriculum structure document."} />
                    )}
                  </div>
                )}
                <p className="text-[11px] text-ink-faint mt-2">
                  The PDF is stored server-side and imported with the same extraction
                  as manually placed files (text-layer PDFs only; scanned PDFs need
                  manual transcription). Already-imported files are skipped by hash.
                  Institution, programme and year are detected from the document
                  when reliable; otherwise supply them above — nothing is guessed.
                </p>
              </div>
            ) : (
              <p className="text-[11px] text-ink-faint mt-3">
                Uploading and importing curricula is an administrator action. You can
                browse the imported sources below.
              </p>
            )}
            {importResults && (
              <div className="mt-3 flex flex-wrap gap-1">
                {importResults.map((r: any) => (
                  <Badge
                    key={r.source_path}
                    tone={
                      r.status === "imported" ? "success" : r.status === "failed" ? "danger" : "neutral"
                    }
                  >
                    {r.source_path.split("/").pop()} — {r.status}
                    {r.courses_imported ? ` (${r.courses_imported} courses)` : ""}
                  </Badge>
                ))}
              </div>
            )}
          </Card>

          <Card className="mb-6" title="Detailed syllabus import">
            <p className="text-xs text-ink-soft mb-3 max-w-3xl leading-relaxed">
              Import detailed syllabus PDFs (modules, outcomes, objectives) entirely
              in the browser: choose the programme, curriculum year and semester,
              preview exactly what was parsed, then confirm. Official curriculum
              structure rows are never overwritten — conflicts are reported for
              review. Reconstructed documents keep their provisional provenance.
            </p>
            {isAdmin ? (
              <>
                <div className="grid sm:grid-cols-3 gap-3 max-w-4xl">
                  <Field label="Programme">
                    <select
                      className={inputCls}
                      value={sylProgrammeId}
                      onChange={(e) => setSylProgrammeId(e.target.value)}
                      aria-label="Syllabus programme"
                    >
                      <option value="">New programme…</option>
                      {sylProgrammes.map((p: any) => (
                        <option key={p.programme_id} value={p.programme_id}>
                          {p.programme_name}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field label="New programme name (if creating)">
                    <input
                      className={inputCls}
                      value={sylProgrammeName}
                      disabled={!!sylProgrammeId}
                      onChange={(e) => setSylProgrammeName(e.target.value)}
                      placeholder="e.g. B.Tech Data Science"
                    />
                  </Field>
                  <Field label="University (if creating)">
                    <input
                      className={inputCls}
                      value={sylUniversityName}
                      disabled={!!sylProgrammeId}
                      onChange={(e) => setSylUniversityName(e.target.value)}
                      placeholder="Institution name"
                    />
                  </Field>
                  <Field label="Curriculum year">
                    <input
                      className={inputCls}
                      type="number"
                      value={sylYear}
                      onChange={(e) => setSylYear(e.target.value)}
                      aria-label="Syllabus curriculum year"
                    />
                  </Field>
                  <Field label="Semester">
                    <select
                      className={inputCls}
                      value={sylSemester}
                      onChange={(e) => setSylSemester(e.target.value)}
                      aria-label="Syllabus semester"
                    >
                      {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
                        <option key={n} value={n}>
                          Semester {n}
                        </option>
                      ))}
                    </select>
                  </Field>
                  <Field label="Document authority">
                    <select
                      className={inputCls}
                      value={sylAuthority}
                      onChange={(e) => setSylAuthority(e.target.value)}
                      aria-label="Syllabus authority"
                    >
                      <option value="university_provided">Official university document</option>
                      <option value="ai_reconstructed_provisional">
                        Reconstructed provisional draft (not university-issued)
                      </option>
                    </select>
                  </Field>
                </div>
                <div className="flex flex-wrap items-center gap-3 mt-3">
                  <input
                    type="file"
                    accept=".pdf,application/pdf"
                    className="text-xs"
                    aria-label="Detailed syllabus PDF to preview and import"
                    onChange={(e) => {
                      setSylFile(e.target.files?.[0] || null);
                      setSylPreview(null);
                    }}
                  />
                  <Button
                    variant="secondary"
                    onClick={runSyllabusPreview}
                    disabled={!sylFile || !!sylBusy}
                  >
                    {sylBusy === "preview" ? "Parsing…" : "Preview import"}
                  </Button>
                  <Button
                    onClick={runSyllabusImport}
                    disabled={!sylFile || !sylPreview?.supported || !!sylBusy}
                  >
                    {sylBusy === "import" ? "Importing…" : "Confirm import"}
                  </Button>
                </div>
                {sylPreview && (
                  <div className="mt-4">
                    <div className="flex flex-wrap gap-1 mb-2">
                      <Badge tone="info">
                        {sylPreview.detected.format} · {sylPreview.summary.sections} course(s) ·{" "}
                        {sylPreview.summary.total_modules} module(s) ·{" "}
                        {sylPreview.summary.total_outcomes} outcome(s)
                      </Badge>
                      {sylPreview.summary.will_create_version && (
                        <Badge tone="warn">will create curriculum version {sylPreview.detected.year}</Badge>
                      )}
                      {sylPreview.summary.duplicate_document && (
                        <Badge tone="warn">already imported (same file hash) — import updates in place</Badge>
                      )}
                      {sylPreview.summary.will_create_courses > 0 && (
                        <Badge tone="info">
                          {sylPreview.summary.will_create_courses} course(s) will be created from the structure table
                        </Badge>
                      )}
                    </div>
                    {sylPreview.warnings?.length > 0 && (
                      <InfoNote
                        message={
                          <span>
                            {sylPreview.warnings.map((w: string, i: number) => (
                              <span key={i} className="block">
                                • {w}
                              </span>
                            ))}
                          </span>
                        }
                      />
                    )}
                    <div className="overflow-x-auto mt-3 max-h-80 overflow-y-auto">
                      <table className="data w-full">
                        <thead>
                          <tr>
                            <th>Code</th>
                            <th>Course</th>
                            <th>Credits</th>
                            <th>Type</th>
                            <th>L·T·P</th>
                            <th>Modules</th>
                            <th>Outcomes</th>
                            <th>Status</th>
                          </tr>
                        </thead>
                        <tbody>
                          {sylPreview.courses.map((c: any) => (
                            <tr key={c.course_code}>
                              <td className="mono">{c.course_code}</td>
                              <td>
                                {c.course_name}
                                {c.mismatches?.length > 0 && (
                                  <span className="block text-[11px] text-red-600">
                                    {c.mismatches
                                      .map((m: any) => `${m.field}: official=${m.official ?? "—"} vs PDF=${m.extracted ?? "—"}`)
                                      .join("; ")}
                                  </span>
                                )}
                              </td>
                              <td>{c.credits ?? "—"}</td>
                              <td>{c.course_type ?? "—"}</td>
                              <td>
                                {c.lecture_hours ?? "—"}·{c.tutorial_hours ?? "—"}·{c.practical_hours ?? "—"}
                              </td>
                              <td>{c.modules?.length ?? 0}</td>
                              <td>{c.outcomes?.length ?? 0}</td>
                              <td>
                                <Badge
                                  tone={
                                    c.status === "matched"
                                      ? "success"
                                      : c.status === "mismatch"
                                        ? "danger"
                                        : "neutral"
                                  }
                                >
                                  {c.status}
                                </Badge>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
              </>
            ) : (
              <p className="text-[11px] text-ink-faint">
                Detailed syllabus importing is an administrator action.
              </p>
            )}
            <div className="mt-4 text-xs text-ink-soft">
              <span className="font-semibold">Detailed syllabus coverage:</span>{" "}
              {sylDocs.length === 0
                ? "no detailed syllabus documents imported yet."
                : `${sylDocs.length} document(s) · ${sylDocs.reduce((n: number, d: any) => n + (d.course_count ?? 0), 0)} course(s) with syllabus detail.`}
            </div>
          </Card>

          {sources.length === 0 ? (
            <EmptyState message="No source files discovered yet." />
          ) : (
            <Card>
              {sources.map((s) => (
                <div key={s.id} className="border-b border-line/60 py-3 last:border-0">
                  <div className="flex flex-wrap justify-between items-start gap-2">
                    <div>
                      <p className="text-sm font-semibold">{s.file_path}</p>
                      <p className="text-xs text-ink-faint">
                        {s.programme_title_detected ?? "—"} · sha256 {s.sha256.slice(0, 16)}…
                      </p>
                      {s.last_error && <p className="text-xs text-red-600 mt-1">{s.last_error}</p>}
                    </div>
                    <Badge
                      tone={
                        s.status === "imported"
                          ? "success"
                          : s.status === "failed"
                          ? "danger"
                          : "neutral"
                      }
                    >
                      {s.status}
                    </Badge>
                  </div>
                  {s.runs.length > 0 && (
                    <div className="flex flex-wrap gap-1 mt-2">
                      {s.runs.slice(0, 4).map((r) => (
                        <Badge key={r.id}>
                          {r.status} · {r.triggered_by ?? "?"} · {(r.created_at ?? "").slice(0, 16).replace("T", " ")}
                        </Badge>
                      ))}
                    </div>
                  )}
                </div>
              ))}
            </Card>
          )}
        </div>
      )}

      {/* ---------------- Course versions (legacy compare) ---------------- */}
      {tab === "versions" && (
        <div>
          <InfoNote message="Compare two versions of a single course (works for bridged Brainware courses too: pick a course, then its year labels). Automatic matches are candidates requiring evidence." />
          <Card className="my-4">
            <div className="grid md:grid-cols-4 gap-3 items-end">
              <Field label="Course">
                <select
                  className={inputCls}
                  value={courseId}
                  onChange={(e) => {
                    setCourseId(e.target.value);
                    setVSrc("");
                    setVTgt("");
                  }}
                >
                  <option value="">Select…</option>
                  {courses.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.course_code} — {c.title}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Source version">
                <select className={inputCls} value={vSrc} onChange={(e) => setVSrc(e.target.value)}>
                  <option value="">Select…</option>
                  {course?.versions.map((v) => (
                    <option key={v.id} value={v.version_label}>
                      {v.version_label}
                    </option>
                  ))}
                </select>
              </Field>
              <Field label="Target version">
                <select className={inputCls} value={vTgt} onChange={(e) => setVTgt(e.target.value)}>
                  <option value="">Select…</option>
                  {course?.versions.map((v) => (
                    <option key={v.id} value={v.version_label}>
                      {v.version_label}
                    </option>
                  ))}
                </select>
              </Field>
              <Button
                onClick={compareVersions}
                disabled={!courseId || !vSrc || !vTgt || vSrc === vTgt}
              >
                Compare
              </Button>
            </div>
          </Card>
          {!cmpResult ? (
            <EmptyState message="Select a course with two versions (e.g. BTD50115 Professional Ethics 2024 vs Blockchain Technology 2025) and compare." />
          ) : (
            <Card>
              <div className="flex flex-wrap gap-2 mb-4">
                <Badge>
                  {cmpResult.source_version} → {cmpResult.target_version}
                </Badge>
                <Badge tone="warn">{cmpResult.semantic_method}</Badge>
              </div>
              {section("Topics", cmpResult.topics)}
              {section("Outcomes", cmpResult.outcomes)}
              <div className="mb-4">
                <p className="text-xs font-semibold uppercase tracking-wider text-wine mb-1">Prerequisites</p>
                <div className="flex flex-wrap gap-1 mb-1">
                  <Badge>source: {cmpResult.prerequisites?.source_status ?? "unknown"}</Badge>
                  <Badge>target: {cmpResult.prerequisites?.target_status ?? "unknown"}</Badge>
                </div>
                <div className="flex flex-wrap gap-1">
                  {cmpResult.prerequisites?.unchanged?.length > 0 && (
                    <Badge tone="success">unchanged: {cmpResult.prerequisites.unchanged.join(", ")}</Badge>
                  )}
                  {cmpResult.prerequisites?.added?.length > 0 && (
                    <Badge tone="warn">added: {cmpResult.prerequisites.added.join(", ")}</Badge>
                  )}
                  {cmpResult.prerequisites?.removed?.length > 0 && (
                    <Badge tone="danger">removed: {cmpResult.prerequisites.removed.join(", ")}</Badge>
                  )}
                  {cmpResult.prerequisites?.note && <Badge tone="wine">{cmpResult.prerequisites.note}</Badge>}
                </div>
              </div>
              <p className="text-sm">
                Workload: {cmpResult.workload.source ?? "—"}h → {cmpResult.workload.target ?? "h"}
                {cmpResult.workload.changed ? " (changed)" : " (unchanged)"}
              </p>
              <p className="text-xs text-ink-faint mt-4 italic">{cmpResult.disclaimer}</p>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
