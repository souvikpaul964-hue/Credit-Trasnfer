import { useEffect, useMemo, useState } from "react";
import { Badge, Button, Card, EmptyState, ErrorNote, Field, InfoNote, LoadingBlock, PageHeader, SuccessNote, inputCls } from "../components/ui";
import { api } from "../lib/api";

type DocRow = {
  id: number;
  file_name: string;
  sha256: string;
  page_count: number | null;
  year: number | null;
  authority_class: string;
  status: string;
  course_count: number;
};

type CourseRow = {
  id: number;
  course_code: string;
  course_name: string;
  credits: number | null;
  course_type: string | null;
  structure_match_status: string;
  authority_class: string;
  source_page: number | null;
};

type CourseDetail = CourseRow & {
  lecture_hours: number | null;
  tutorial_hours: number | null;
  practical_hours: number | null;
  cia_marks: number | null;
  tee_marks: number | null;
  total_marks: number | null;
  objectives_text: string | null;
  prerequisites_text: string | null;
  prerequisite_status?: string | null;
  textbooks_text: string | null;
  references_text: string | null;
  reconstruction_note: string | null;
  header_json: string | null;
  outcomes: {
    outcome_code: string;
    description: string;
    bloom_level: number | null;
    bloom_inferred: boolean;
    bloom_inference_method: string | null;
  }[];
  modules: {
    module_index: number;
    module_type: string;
    title: string | null;
    hours: number | null;
    content: string | null;
    source_page: number | null;
  }[];
};

function authorityTone(authority: string) {
  return authority === "university_provided" ? "success" : "warn";
}

function authorityLabel(authority: string) {
  return authority === "university_provided"
    ? "University-provided"
    : "AI-reconstructed provisional — NOT university-issued";
}

export default function Syllabus() {
  const [docs, setDocs] = useState<DocRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [year, setYear] = useState<number | null>(null);
  const [courses, setCourses] = useState<CourseRow[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [detail, setDetail] = useState<CourseDetail | null>(null);
  const [prereqText, setPrereqText] = useState("");
  const [prereqStatus, setPrereqStatus] = useState<"listed" | "confirmed_none" | "unknown">("unknown");
  const [prereqBusy, setPrereqBusy] = useState(false);
  const [prereqOk, setPrereqOk] = useState("");
  useEffect(() => {
    setPrereqText(detail?.prerequisites_text ?? "");
    // Read back the stored status (Phase 2 column) so a saved
    // confirmed_none survives reload; fall back to deriving from text
    // presence only for legacy rows without a stored status.
    const stored = detail?.prerequisite_status;
    setPrereqStatus(
      stored === "listed" || stored === "confirmed_none" || stored === "unknown"
        ? stored
        : detail?.prerequisites_text
          ? "listed"
          : "unknown"
    );
    setPrereqOk("");
  }, [detail?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const savePrerequisites = async () => {
    if (selected === null) return;
    const trimmed = prereqText.trim();
    if (prereqStatus === "listed" && !trimmed) {
      setError("Status “listed” needs prerequisite text — or choose confirmed_none / unknown.");
      return;
    }
    if (prereqStatus === "confirmed_none" && trimmed) {
      setError("Status “confirmed_none” must have empty prerequisite text.");
      return;
    }
    if (prereqStatus === "unknown" && trimmed) {
      setError("Status “unknown” must have empty text — use “listed” for documented prerequisite text.");
      return;
    }
    setPrereqBusy(true);
    setError(null);
    setPrereqOk("");
    try {
      const res = await api.patch<any>(`/syllabus/courses/${selected}/prerequisites`, {
        prerequisites_text: prereqText,
        prerequisite_status: prereqStatus,
      });
      setDetail(await api.get<CourseDetail>(`/syllabus/courses/${selected}`));
      setPrereqOk(
        `Saved. Linked course versions updated: ${res.updated_course_versions}; analyses marked stale: ${res.analyses_marked_stale}.`,
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setPrereqBusy(false);
    }
  };

  useEffect(() => {
    api
      .get<DocRow[]>("/syllabus/documents")
      .then((d) => {
        setDocs(d);
        if (d.length && year === null) setYear(d[0].year);
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (year === null) return;
    setSelected(null);
    setDetail(null);
    api
      .get<CourseRow[]>(`/syllabus/courses?year=${year}`)
      .then(setCourses)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [year]);

  useEffect(() => {
    if (selected === null) return;
    api
      .get<CourseDetail>(`/syllabus/courses/${selected}`)
      .then(setDetail)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, [selected]);

  const activeDoc = useMemo(
    () => (docs ?? []).find((d) => d.year === year) ?? null,
    [docs, year]
  );

  return (
    <div>
      <PageHeader
        title="Detailed Syllabus"
        subtitle="Detailed course content imported from supplied syllabus PDFs, linked to the imported curriculum versions. Content is read from isolated syllabus_* tables; the governed prerequisite editor below is the only write path and propagates explicitly to linked course versions. Provisional (reconstructed) documents are clearly flagged and are not university-issued."
      />

      {error && <ErrorNote message={error} />}

      <Card title="Source documents" className="mb-5">
        {docs === null ? (
          <LoadingBlock label="Loading syllabus documents…" />
        ) : docs.length === 0 ? (
          <EmptyState message="No detailed syllabus PDFs have been imported yet." />
        ) : (
          <div className="grid md:grid-cols-2 gap-4">
            {docs.map((d) => (
              <button
                key={d.id}
                type="button"
                onClick={() => setYear(d.year)}
                className={`text-left border rounded-sm p-4 transition-colors ${
                  year === d.year
                    ? "border-wine bg-wine/5"
                    : "border-rule hover:bg-paper-deep/60"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-display text-lg">{d.year}</span>
                  <Badge tone={authorityTone(d.authority_class)}>
                    {d.authority_class === "university_provided"
                      ? "University PDF"
                      : "Provisional (AI)"}
                  </Badge>
                </div>
                <p className="text-sm text-ink-soft mt-1 break-all">{d.file_name}</p>
                <p className="text-xs text-ink-faint mt-2 mono">
                  {d.course_count} courses · {d.page_count ?? "?"} pages · sha256 {d.sha256.slice(0, 12)}…
                </p>
                <p className="text-xs text-ink-faint mt-1">{authorityLabel(d.authority_class)}</p>
              </button>
            ))}
          </div>
        )}
      </Card>

      {activeDoc && (
        <div className="mb-5">
          <InfoNote
            message={
              activeDoc.authority_class === "university_provided"
                ? "This document is a university-provided PDF."
                : "Warning: this document is an AI-reconstructed provisional draft. It is not an official university syllabus and must not be treated as authority."
            }
          />
        </div>
      )}

      <div className="grid lg:grid-cols-5 gap-5">
        <Card title={`Courses${year ? ` — ${year}` : ""}`} className="lg:col-span-2">
          {courses.length === 0 ? (
            <EmptyState message="No courses for this year." />
          ) : (
            <ul className="divide-y divide-rule">
              {courses.map((c) => (
                <li key={c.id}>
                  <button
                    type="button"
                    onClick={() => setSelected(c.id)}
                    className={`w-full text-left px-2 py-2.5 transition-colors ${
                      selected === c.id ? "bg-wine/5" : "hover:bg-paper-deep/60"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="mono text-xs text-wine">{c.course_code}</span>
                      <Badge tone={c.structure_match_status === "matched" ? "success" : "warn"}>
                        {c.structure_match_status}
                      </Badge>
                    </div>
                    <p className="text-sm mt-0.5">{c.course_name}</p>
                    <p className="text-xs text-ink-faint mt-0.5">
                      {c.course_type ?? "—"} · {c.credits ?? "—"} credits
                    </p>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <div className="lg:col-span-3 space-y-4">
          {!detail ? (
            <Card>
              <EmptyState message="Select a course to view its detailed syllabus content." />
            </Card>
          ) : (
            <>
              <Card
                title={detail.course_name}
                titleExtra={<span className="mono text-wine">{detail.course_code}</span>}
              >
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm mb-4">
                  <Stat label="Type" value={detail.course_type} />
                  <Stat label="Credits" value={detail.credits} />
                  <Stat label="L / T / P" value={`${detail.lecture_hours ?? "—"} / ${detail.tutorial_hours ?? "—"} / ${detail.practical_hours ?? "—"}`} />
                  <Stat label="Marks (CIA/TEE/Total)" value={`${detail.cia_marks ?? "—"} / ${detail.tee_marks ?? "—"} / ${detail.total_marks ?? "—"}`} />
                </div>
                <div className="flex flex-wrap items-center gap-2 mb-3">
                  <Badge tone={authorityTone(detail.authority_class)}>
                    {detail.authority_class}
                  </Badge>
                  <Badge tone={detail.structure_match_status === "matched" ? "success" : "warn"}>
                    structure: {detail.structure_match_status}
                  </Badge>
                  {detail.source_page != null && (
                    <span className="text-xs text-ink-faint">source page {detail.source_page}</span>
                  )}
                </div>
                <Section label="Course objective" text={detail.objectives_text} />
                <div className="mt-3 border border-rule rounded-sm p-3">
                  <p className="text-xs font-semibold uppercase tracking-wider text-wine mb-2">
                    Prerequisites (staff configuration)
                  </p>
                  <p className="text-xs text-ink-faint mb-2">
                    Current documented text: {detail.prerequisites_text || "none recorded — not yet determined, never assumed to mean “no prerequisites”"}.
                    Saving updates linked course versions and marks affected analyses stale.
                  </p>
                  {prereqOk && <SuccessNote message={prereqOk} />}
                  <Field label="Prerequisite text">
                    <textarea
                      className={inputCls}
                      rows={2}
                      value={prereqText}
                      onChange={(e) => setPrereqText(e.target.value)}
                      aria-label="Prerequisite text"
                    />
                  </Field>
                  <Field label="Prerequisite status">
                    <select
                      className={inputCls}
                      value={prereqStatus}
                      onChange={(e) => setPrereqStatus(e.target.value as typeof prereqStatus)}
                      aria-label="Prerequisite status"
                    >
                      <option value="listed">listed — documented prerequisites above</option>
                      <option value="confirmed_none">confirmed_none — explicitly no prerequisites</option>
                      <option value="unknown">unknown — not yet determined</option>
                    </select>
                  </Field>
                  <Button onClick={savePrerequisites} disabled={prereqBusy}>
                    {prereqBusy ? "Saving…" : "Save prerequisites"}
                  </Button>
                </div>
                <Section label="Text books" text={detail.textbooks_text} />
                <Section label="Reference books" text={detail.references_text} />
                {detail.reconstruction_note && (
                  <div className="mt-3">
                    <InfoNote
                      message={
                        <>
                          <strong>Reconstruction note:</strong> {detail.reconstruction_note}
                        </>
                      }
                    />
                  </div>
                )}
              </Card>

              <Card title={`Course outcomes (${detail.outcomes.length})`}>
                {detail.outcomes.length === 0 ? (
                  <EmptyState message="No course outcomes extracted." />
                ) : (
                  <ul className="space-y-2 text-sm">
                    {detail.outcomes.map((o) => (
                      <li key={o.outcome_code} className="flex gap-3">
                        <span className="mono text-xs text-wine shrink-0 pt-0.5">{o.outcome_code}</span>
                        <span className="flex-1 text-ink-soft">{o.description}</span>
                        <span className="shrink-0">
                          <Badge tone="neutral">
                            Bloom {o.bloom_level ?? "—"}{o.bloom_inferred ? " (inferred)" : ""}
                          </Badge>
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
                <p className="text-[11px] text-ink-faint italic mt-3">
                  Bloom tiers are inferred from outcome wording only, never faculty-approved.
                </p>
              </Card>

              <Card title={`Modules (${detail.modules.length})`}>
                {detail.modules.length === 0 ? (
                  <EmptyState message="No modules extracted." />
                ) : (
                  <div className="space-y-3">
                    {detail.modules.map((m) => (
                      <div key={m.module_index} className="border-l-2 border-ochre pl-3">
                        <div className="flex flex-wrap items-baseline gap-2">
                          <span className="text-xs font-semibold uppercase tracking-wider text-wine">
                            {m.module_type} {m.module_index}
                          </span>
                          {m.title && <span className="text-sm font-medium">{m.title}</span>}
                          {m.hours != null && <span className="text-xs mono text-ink-faint">{m.hours}H</span>}
                        </div>
                        {m.content && <p className="text-xs text-ink-soft mt-1">{m.content}</p>}
                      </div>
                    ))}
                  </div>
                )}
              </Card>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string | number | null }) {
  return (
    <div>
      <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">{label}</p>
      <p className="text-sm text-ink mt-0.5">{value ?? "—"}</p>
    </div>
  );
}

function Section({ label, text }: { label: string; text: string | null }) {
  if (!text) return null;
  return (
    <div className="mt-3">
      <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">{label}</p>
      <p className="text-sm text-ink-soft mt-1 whitespace-pre-line">{text}</p>
    </div>
  );
}
