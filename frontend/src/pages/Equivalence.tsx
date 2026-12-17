import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { CompetencyGraphDiagram } from "../components/diagrams";
import {
  api,
  Analysis,
  AnalysisDetail,
  PairPrerequisites,
  StudentCase,
  fetchPairPrerequisites,
  postPairPrerequisiteAspectAssessment,
  postPairPrerequisiteAssessment,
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
  LoadingBlock,
  PageHeader,
  ScoreMeter,
  StatusBadge,
  fmtScore,
  inputCls,
} from "../components/ui";

function parse(s: string | null | undefined): any {
  try {
    return s ? JSON.parse(s) : null;
  } catch {
    return null;
  }
}

const COMPONENTS = [
  { key: "S_sem", label: "S_sem — Eq. 2 semantic similarity" },
  { key: "S_lo", label: "S_lo — Eq. 3 outcome coverage" },
  { key: "S_cog", label: "S_cog — cognitive compatibility" },
  { key: "S_work", label: "S_work — Eq. 1 workload compatibility" },
  { key: "S_pre", label: "S_pre — documented prerequisite compatibility" },
];

const CRITERION_TONES: Record<string, string> = {
  matched: "success",
  unmatched: "neutral",
  ambiguous: "warn",
  provisional: "wine",
  missing: "wine",
};

function PrerequisiteEvidence({
  pairId,
  onUpdated,
}: {
  pairId: number;
  onUpdated: () => void;
}) {
  const [data, setData] = useState<PairPrerequisites | null>(null);
  const [evidenceCriterion, setEvidenceCriterion] = useState("");
  const [reviewer, setReviewer] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [aspectRecord, setAspectRecord] = useState<Record<string, string>>({});
  const [aspectNote, setAspectNote] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    try {
      const loaded = await fetchPairPrerequisites(pairId);
      setData(loaded);
      setEvidenceCriterion((prev) => {
        const codes = loaded.criteria.map((c) => c.criterion);
        return codes.includes(prev) ? prev : codes[0] ?? "";
      });
    } catch (e: any) {
      setErr(e.message);
    }
  }, [pairId]);

  useEffect(() => {
    load();
  }, [load]);

  const assess = async (
    criterion: string,
    satisfied: boolean,
    sourceRecordId: number | null
  ) => {
    if (!reviewer.trim()) {
      setErr("Reviewer name is required — it is stored as provenance for the decision.");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      setData(
        await postPairPrerequisiteAssessment(pairId, {
          criterion,
          satisfied,
          source_record_id: sourceRecordId,
          reviewer: reviewer.trim(),
        })
      );
      onUpdated();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const assessAspect = async (
    criterion: string,
    aspect: string,
    decision: "supported" | "provisional" | "unsupported"
  ) => {
    if (!reviewer.trim()) {
      setErr("Reviewer name is required — it is stored as provenance for the decision.");
      return;
    }
    const key = `${criterion}::${aspect}`;
    const recordId = aspectRecord[key] ? Number(aspectRecord[key]) : null;
    if (decision !== "unsupported" && !recordId) {
      setErr("Select the source course whose evidence supports this aspect.");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      setData(
        await postPairPrerequisiteAspectAssessment(pairId, {
          criterion,
          aspect,
          source_record_id: recordId,
          decision,
          reviewer: reviewer.trim(),
          justification_note: aspectNote[key]?.trim() || null,
        })
      );
      onUpdated();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setBusy(false);
    }
  };

  const pre = data?.S_pre;

  return (
    <div className="mt-4 border-t border-paper-deep pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
          Prerequisite evidence — S_pre workflow (evidence-linked, reviewer-decided)
        </p>
        <div className="flex items-center gap-2">
          {pre && <StatusBadge value={pre.status} />}
          {pre && (
            <span className="mono text-xs text-ink-soft">
              S_pre = {typeof pre.value === "number" ? fmtScore(pre.value) : "—"}
            </span>
          )}
        </div>
      </div>

      {!data && !err && <p className="text-xs italic text-ink-faint">loading prerequisite evidence…</p>}
      {err && <ErrorNote message={err} />}

      {data && (
        <>
          <p className="text-xs text-ink-soft mb-2">
            Documented target prerequisites:{" "}
            <span className="mono">{data.target.prerequisites_text || "none recorded"}</span>{" "}
            <Badge tone="neutral">{data.target.prerequisite_status}</Badge>
          </p>

          {data.criteria.length === 0 ? (
            <EmptyState message="No documented prerequisites for this target course." />
          ) : (
            <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Prerequisite criterion</th>
                    <th>Status</th>
                    <th>Source-course evidence</th>
                    <th>Reviewer provenance</th>
                    <th>Decision</th>
                  </tr>
                </thead>
                <tbody>
                  {data.criteria.map((c) => (
                    <tr key={c.index}>
                      <td>
                        <span className="mono text-xs">{c.criterion}</span>
                        <p className="text-[11px] text-ink-faint mt-0.5">{c.explanation}</p>
                        {(c.aspects ?? []).length ? (
                          <div className="mt-2 space-y-2">
                            {(c.aspects ?? []).map((a) => {
                              const key = `${c.criterion}::${a.aspect}`;
                              const seen = new Set<number>();
                              const options = [
                                ...c.candidates.map((cand) => ({
                                  id: cand.record_id,
                                  code: cand.course_code,
                                  title: cand.course_title,
                                  hint: "suggested candidate",
                                })),
                                ...(data.evidence_backed_records ?? []).map((r) => ({
                                  id: r.record_id,
                                  code: r.course_code,
                                  title: r.course_title,
                                  hint: `evidence: ${r.evidence_state ?? "none"} · grade ${
                                    r.letter_grade ?? "—"
                                  }`,
                                })),
                              ].filter((o) => {
                                if (o.id == null || seen.has(o.id)) return false;
                                seen.add(o.id);
                                return true;
                              });
                              return (
                                <div key={a.aspect} className="border-l-2 border-paper-deep pl-2">
                                  <p className="text-[11px]">
                                    <span className="font-semibold">{a.aspect}</span>{" "}
                                    <Badge
                                      tone={
                                        a.status === "matched"
                                          ? "success"
                                          : a.status === "provisional"
                                            ? "wine"
                                            : a.status === "unsupported"
                                              ? "wine"
                                              : "neutral"
                                      }
                                    >
                                      {a.status.replace(/_/g, " ")}
                                    </Badge>
                                  </p>
                                  <p className="text-[11px] text-ink-faint">{a.explanation}</p>
                                  {a.links.map((ln) => (
                                    <p key={ln.id} className="text-[11px] text-ink-faint mt-0.5">
                                      <span className="mono">{ln.source_course_code}</span> ·{" "}
                                      {ln.decision} · content: {ln.content_support.replace(/_/g, " ")}
                                      {ln.content_terms ? ` (${ln.content_terms})` : ""} ·{" "}
                                      {ln.evidence_verified ? "evidence verified" : "evidence not verified"} ·{" "}
                                      {ln.reviewer ?? "no reviewer"}
                                      {ln.justification_note ? ` · "${ln.justification_note}"` : ""}
                                    </p>
                                  ))}
                                  <div className="flex flex-wrap items-center gap-1 mt-1">
                                    <select
                                      className="text-[11px] border border-paper-deep px-1 py-0.5 bg-paper"
                                      value={aspectRecord[key] ?? ""}
                                      onChange={(e) =>
                                        setAspectRecord((prev) => ({
                                          ...prev,
                                          [key]: e.target.value,
                                        }))
                                      }
                                    >
                                      <option value="">— select source course —</option>
                                      {options.map(
                                        (o) =>
                                          o.id != null ? (
                                            <option key={`${key}-${o.id}`} value={o.id}>
                                              {o.code} {o.title ? `— ${o.title}` : ""} ({o.hint})
                                            </option>
                                          ) : null,
                                      )}
                                    </select>
                                    <input
                                      className="text-[11px] border border-paper-deep px-1 py-0.5 bg-paper"
                                      placeholder="justification note"
                                      value={aspectNote[key] ?? ""}
                                      onChange={(e) =>
                                        setAspectNote((prev) => ({ ...prev, [key]: e.target.value }))
                                      }
                                    />
                                    <Button
                                      variant="ghost"
                                      disabled={busy}
                                      onClick={() => assessAspect(c.criterion, a.aspect, "supported")}
                                    >
                                      Link as supported
                                    </Button>
                                    <Button
                                      variant="ghost"
                                      disabled={busy}
                                      onClick={() =>
                                        assessAspect(c.criterion, a.aspect, "provisional")
                                      }
                                    >
                                      Link as provisional
                                    </Button>
                                    <Button
                                      variant="ghost"
                                      disabled={busy}
                                      onClick={() =>
                                        assessAspect(c.criterion, a.aspect, "unsupported")
                                      }
                                    >
                                      Not supported
                                    </Button>
                                  </div>
                                </div>
                              );
                            })}
                          </div>
                        ) : null}
                      </td>
                      <td>
                        <Badge tone={CRITERION_TONES[c.status] ?? "neutral"}>
                          {c.status.replace(/_/g, " ")}
                        </Badge>
                      </td>
                      <td className="text-xs">
                        {c.assessment?.source_course_code ? (
                          <>
                            <span className="mono">{c.assessment.source_course_code}</span>{" "}
                            {c.assessment.source_course_title ? (
                              <span className="text-ink-soft">{c.assessment.source_course_title}</span>
                            ) : null}
                            <br />
                            <Badge tone={c.assessment.evidence_verified ? "success" : "wine"}>
                              {c.assessment.evidence_verified ? "record verified" : "not verified"}
                            </Badge>{" "}
                            <span className="text-ink-faint">
                              {c.assessment.evidence_basis ?? "no evidence basis recorded"}
                            </span>
                          </>
                        ) : c.candidates.length > 0 ? (
                          <>
                            <span className="text-ink-faint">suggested candidates (suggestion only):</span>
                            <ul className="mt-1 space-y-1">
                              {c.candidates.map((cand) => (
                                <li key={`${cand.record_id}-${cand.course_code}`} className="text-[11px]">
                                  <span className="mono">{cand.course_code}</span>{" "}
                                  <span className="text-ink-faint">
                                    {cand.course_title ?? ""} · similarity {cand.similarity.toFixed(2)}
                                  </span>{" "}
                                  <Badge tone={cand.verified ? "success" : "wine"}>
                                    {cand.verified ? "verified" : "unverified"}
                                  </Badge>
                                  {cand.reason ? (
                                    <p className="text-ink-faint mt-0.5">{cand.reason}</p>
                                  ) : null}
                                  {cand.evidence_state && cand.evidence_state !== "none" ? (
                                    <p className="text-ink-faint mt-0.5">
                                      grade {cand.letter_grade ?? "—"}
                                      {cand.grade_point != null ? ` (${cand.grade_point})` : ""} ·{" "}
                                      {cand.pass_status ?? "no pass status"} ·{" "}
                                      {cand.evidence_state.replace(/_/g, " ")} ·{" "}
                                      {cand.verified ? "record verified" : "record NOT verified"}
                                    </p>
                                  ) : null}
                                </li>
                              ))}
                            </ul>
                          </>
                        ) : (
                          <span className="text-ink-faint">no linked evidence</span>
                        )}
                      </td>
                      <td className="text-xs">
                        {c.assessment?.reviewer ? (
                          <>
                            <span className="text-ink-soft">{c.assessment.reviewer}</span>
                            <br />
                            <span className="text-ink-faint text-[11px]">
                              {c.assessment.reviewed_at
                                ? new Date(c.assessment.reviewed_at).toLocaleString()
                                : "—"}
                            </span>
                            {c.assessment.notes ? (
                              <p className="text-[11px] text-ink-faint mt-0.5">{c.assessment.notes}</p>
                            ) : null}
                          </>
                        ) : (
                          <span className="text-ink-faint">not assessed</span>
                        )}
                      </td>
                      <td>
                        <div className="flex flex-col gap-1">
                          {c.candidates.map((cand) => (
                            <Button
                              key={`btn-${cand.record_id}-${cand.course_code}`}
                              variant="ghost"
                              disabled={busy}
                              onClick={() => assess(c.criterion, true, cand.record_id)}
                            >
                              Satisfied by {cand.course_code}
                            </Button>
                          ))}
                          <Button
                            variant="ghost"
                            disabled={busy}
                            onClick={() => assess(c.criterion, false, null)}
                          >
                            Not satisfied
                          </Button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {(data.evidence_backed_records ?? []).length ? (
            <div className="mt-4">
              <p className="text-xs text-ink-soft">
                Evidence-backed source records (marksheet evidence on file). Selecting one records
                the reviewer&apos;s decision only — it does not mark the prerequisite satisfied,
                and nothing counts toward S_pre until the record&apos;s own verification gate is
                met.
              </p>
              <div className="overflow-x-auto mt-2">
                <div className="flex flex-wrap items-end gap-2 mb-2">
                  <Field label="Criterion">
                    <select
                      className={inputCls}
                      value={evidenceCriterion}
                      onChange={(e) => setEvidenceCriterion(e.target.value)}
                    >
                      {data.criteria.map((c) => (
                        <option key={c.index} value={c.criterion}>
                          {c.criterion}
                        </option>
                      ))}
                    </select>
                  </Field>
                </div>
                <table className="data w-full">
                  <thead>
                    <tr>
                      <th>Course</th>
                      <th>Printed result</th>
                      <th>Evidence state</th>
                      <th>Pass state</th>
                      <th>Use as evidence</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(data.evidence_backed_records ?? []).map((r) => (
                      <tr key={`eb-${r.record_id}`}>
                        <td className="text-xs">
                          <span className="mono">{r.course_code}</span> {r.course_title}
                        </td>
                        <td className="text-xs">
                          {r.letter_grade ?? "—"}
                          {r.grade_point != null ? ` (${r.grade_point})` : ""} ·{" "}
                          {r.pass_status ?? "—"} · {r.credit_earned ?? 0} credits
                        </td>
                        <td>
                          <Badge
                            tone={
                              r.evidence_state === "institution_verified"
                                ? "success"
                                : r.evidence_state === "human_reviewed"
                                  ? "success"
                                  : r.evidence_state === "rejected"
                                    ? "wine"
                                    : "neutral"
                            }
                          >
                            {(r.evidence_state ?? "none").replace(/_/g, " ")}
                          </Badge>
                          {r.attestation_reference ? (
                            <p className="text-[11px] text-ink-faint mt-0.5">
                              attested: {r.attestation_reference}
                            </p>
                          ) : null}
                        </td>
                        <td className="text-[11px] text-ink-faint">{r.pass_basis}</td>
                        <td>
                          <Button
                            variant="ghost"
                            disabled={busy}
                            onClick={() => assess(evidenceCriterion, true, r.record_id)}
                          >
                            Use for this criterion
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ) : null}

          <div className="flex flex-wrap items-end gap-3 mt-3">
            <Field label="Reviewer (recorded as provenance)">
              <input
                className={inputCls}
                value={reviewer}
                onChange={(e) => setReviewer(e.target.value)}
                placeholder="Name / role of the reviewing faculty member"
                style={{ minWidth: 280 }}
              />
            </Field>
          </div>

          <p className="text-[11px] text-ink-faint mt-2">
            Suggestions are advisory only — a similar course name never satisfies a prerequisite.
            A satisfied verdict requires linked evidence that passes the verified-pass gate;
            otherwise it stays provisional and S_pre remains INCOMPLETE. No credit is approved here.
          </p>
        </>
      )}
    </div>
  );
}

export default function Equivalence() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [analyses, setAnalyses] = useState<Analysis[]>([]);
  const [caseId, setCaseId] = useState(searchParams.get("case_id") || "");
  const [analysisId, setAnalysisId] = useState(searchParams.get("analysis_id") || "");
  const [detail, setDetail] = useState<AnalysisDetail | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    api.get<StudentCase[]>("/students").then(setCases).catch(() => undefined);
    api.get<Analysis[]>("/analysis").then(setAnalyses).catch(() => undefined);
  }, []);

  const load = useCallback(async (id: string) => {
    setErr("");
    setLoading(true);
    try {
      setDetail(await api.get<AnalysisDetail>(`/analysis/${id}/detail`));
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  }, []);

  // Quiet refresh (no page-level spinner) after a prerequisite decision
  // rewrites the pair's stored Eq.5.
  const refreshQuiet = useCallback(async () => {
    if (!analysisId) return;
    try {
      setDetail(await api.get<AnalysisDetail>(`/analysis/${analysisId}/detail`));
    } catch {
      /* keep the last good payload */
    }
  }, [analysisId]);

  useEffect(() => {
    if (analysisId) load(analysisId);
  }, [analysisId, load]);

  const select = (key: "case_id" | "analysis_id", v: string) => {
    setSearchParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (v) p.set(key, v);
        else p.delete(key);
        return p;
      },
      { replace: true }
    );
    if (key === "case_id") setCaseId(v);
    else setAnalysisId(v);
  };

  const pairs = detail?.pairs ?? [];

  return (
    <div>
      <PageHeader
        title="Academic Equivalence — Eq. 5"
        subtitle="Multi-factor equivalence per candidate pair: S_eq = w_s·S_sem + w_lo·S_lo + w_c·S_cog + w_w·S_work + w_p·S_pre. Strict mode never zero-fills a missing component — the pair stays INCOMPLETE with the exact missing inputs listed. A candidate is never an equivalence and never an approval."
      />
      <WorkflowStepper caseId={caseId} analysisId={analysisId} current={5} />

      <div className="mb-6">
        <CompetencyGraphDiagram />
      </div>
      {err && <ErrorNote message={err} />}

      <Card className="mb-6">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Student case">
            <select className={inputCls} value={caseId} onChange={(e) => select("case_id", e.target.value)} style={{ minWidth: 220 }}>
              <option value="">Select a case…</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Analysis (same case)">
            <select className={inputCls} value={analysisId} onChange={(e) => select("analysis_id", e.target.value)} style={{ minWidth: 260 }}>
              <option value="">Select an analysis…</option>
              {analyses
                .filter((a) => !caseId || a.case_id === Number(caseId))
                .map((a) => (
                  <option key={a.id} value={a.id}>
                    #{a.id} — {cases.find((c) => c.id === a.case_id)?.case_code} ({a.recommendation_category?.replace(/_/g, " ")})
                  </option>
                ))}
            </select>
          </Field>
        </div>
      </Card>

      {loading && <LoadingBlock label="Loading equivalence results…" />}

      {!loading && pairs.length === 0 && (
        <EmptyState message="No candidate pairs for this analysis yet. Run the Credit Transfer Analysis first (step 3)." />
      )}

      {!loading && pairs.length > 0 && (
        <div className="space-y-6">
          <InfoNote message="Every value below is read from the stored production pipeline output for this exact analysis. Missing components are shown as INCOMPLETE — they are never invented, defaulted or zero-filled." />
          {pairs.map((p) => {
            const eq = parse(p.equivalence_json);
            const e5 = eq?.equation5 ?? null;
            const inputs = e5?.inputs ?? {};
            const components: Record<string, number | null> = inputs.components ?? {};
            const missing: string[] = inputs.missing_components ?? [];
            const wnorm = eq?.weight_normalization;
            const cog = eq?.S_cog_detail;
            const pre = eq?.S_pre_detail;
            return (
              <Card
                key={p.id}
                title={`${p.source_code} → ${p.target_code}`}
                titleExtra={
                  <span className="flex flex-wrap items-center gap-2">
                    <Badge tone="neutral">{p.tier.replace(/_/g, " ")}</Badge>
                    <StatusBadge value={e5?.status ?? p.eq5_status ?? "missing_evidence"} />
                    <Badge>{p.pair_status.replace(/_/g, " ")}</Badge>
                    <Badge tone="ochre">AI recommendation: {p.recommendation_category?.replace(/_/g, " ") ?? "—"}</Badge>
                  </span>
                }
              >
                <div className="grid md:grid-cols-2 gap-4">
                  <div>
                    <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-2">
                      Eq. 5 components (stored values)
                    </p>
                    <div className="space-y-2">
                      {COMPONENTS.map((c) => {
                        const v = components[c.key];
                        return (
                          <div key={c.key}>
                            <div className="flex justify-between text-xs">
                              <span className="text-ink-soft">{c.label}</span>
                              <span className="mono">{typeof v === "number" ? fmtScore(v) : "missing"}</span>
                            </div>
                            <ScoreMeter
                              value={typeof v === "number" ? v : null}
                              status={typeof v === "number" ? "ok" : "insufficient_evidence"}
                              height="h-1.5"
                              showScale={false}
                            />
                          </div>
                        );
                      })}
                    </div>
                    {missing.length > 0 && (
                      <p className="mt-2 text-xs text-wine">
                        INCOMPLETE — missing components (not zero-filled): {missing.join(", ")}
                      </p>
                    )}
                    <p className="mt-2 text-xs text-ink-soft">
                      S_eq = <span className="mono font-semibold">{typeof e5?.value === "number" ? fmtScore(e5.value) : "—"}</span>{" "}
                      ({e5?.status ?? "no score"})
                    </p>
                    {p.insufficient_reason && <p className="mt-1 text-xs text-ink-faint">{p.insufficient_reason}</p>}
                    {p.recommendation_rationale && (
                      <p className="mt-1 text-xs text-ink-soft">{p.recommendation_rationale}</p>
                    )}
                  </div>
                  <div className="space-y-3">
                    <div>
                      <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                        Cognitive detail (S_cog)
                      </p>
                      {cog ? (
                        <p className="text-xs text-ink-soft">
                          status {cog.status} · value {typeof cog.value === "number" ? fmtScore(cog.value) : "—"} — {cog.explanation}
                        </p>
                      ) : (
                        <p className="text-xs italic text-ink-faint">not computed (no outcome evidence)</p>
                      )}
                    </div>
                    <div>
                      <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                        Prerequisite detail (S_pre)
                      </p>
                      {pre ? (
                        <div className="text-xs text-ink-soft">
                          <StatusBadge value={pre.status} />{" "}
                          <span className="mono">{pre.prerequisite_status}</span> ({pre.prerequisite_status_source})
                          {typeof pre.value === "number" && <> · S_pre = {fmtScore(pre.value)}</>}
                          <p className="mt-1">{pre.explanation}</p>
                          {pre.missing?.length > 0 && (
                            <p className="mt-1">Missing codes: <span className="mono">{pre.missing.join(", ")}</span></p>
                          )}
                        </div>
                      ) : (
                        <p className="text-xs italic text-ink-faint">not computed (target prerequisites unknown)</p>
                      )}
                    </div>
                    <div>
                      <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                        Weight normalisation
                      </p>
                      {wnorm ? (
                        <p className="text-xs text-ink-soft mono">
                          raw {JSON.stringify(wnorm.raw_weights ?? wnorm)} → effective {JSON.stringify(wnorm.effective_weights ?? wnorm)}
                        </p>
                      ) : (
                        <p className="text-xs italic text-ink-faint">not stored</p>
                      )}
                    </div>
                    <p className="text-[11px] text-ink-faint">
                      Faculty review required: <span className="mono">{String(p.requires_faculty_review)}</span> · auto-approved:{" "}
                      <span className="mono">{String(p.auto_approved)}</span>
                    </p>
                  </div>
                </div>
                <PrerequisiteEvidence pairId={p.id} onUpdated={refreshQuiet} />
              </Card>
            );
          })}
        </div>
      )}

      <div className="mt-6 flex gap-2">
        <a className="text-wine text-xs hover:underline" href={`/outcomes?case_id=${caseId}&analysis_id=${analysisId}`}>
          ← Learning Outcome Mapping
        </a>
        <a className="text-wine text-xs hover:underline" href={`/competencies?case_id=${caseId}&analysis_id=${analysisId}`}>
          Competency Gap Analysis →
        </a>
      </div>
    </div>
  );
}
