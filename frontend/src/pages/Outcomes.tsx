import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, Analysis, AnalysisDetail, AnalysisPairDetail, CoverageDetail, OutcomeMappingDetail, StudentCase, SyllabusIntel, SyllabusIntelSide, fetchPairSyllabusIntel } from "../lib/api";
import ProvisionalDsaDemo from "../components/ProvisionalDsaDemo";
import WorkflowStepper from "../components/WorkflowStepper";
import {
  Badge,
  Button,
  Card,
  Collapsible,
  CoverageBar,
  EmptyState,
  EquationBlock,
  ErrorNote,
  Field,
  InfoNote,
  LoadingBlock,
  MetricCard,
  PageHeader,
  ScoreMeter,
  StatusBadge,
  SuccessNote,
  fmtPct,
  fmtScore,
  inputCls,
} from "../components/ui";

export default function Outcomes() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [analyses, setAnalyses] = useState<Analysis[]>([]);
  const [analysisId, setAnalysisId] = useState(searchParams.get("analysis_id") || "");
  const [mappings, setMappings] = useState<OutcomeMappingDetail[]>([]);
  const [coverage, setCoverage] = useState<CoverageDetail | null>(null);
  const [detailPairs, setDetailPairs] = useState<AnalysisPairDetail[]>([]);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [loading, setLoading] = useState(false);
  const [pendingId, setPendingId] = useState<number | null>(null);
  const [expanded, setExpanded] = useState<number | null>(null);
  const [query, setQuery] = useState("");
  const [draftSupport, setDraftSupport] = useState<Record<number, string>>({});
  const [draftNotes, setDraftNotes] = useState<Record<number, string>>({});
  const [caseId, setCaseId] = useState(searchParams.get("case_id") || "");
  const [pairFilter, setPairFilter] = useState("");
  const [intel, setIntel] = useState<SyllabusIntel | null>(null);
  const [intelLoading, setIntelLoading] = useState(false);
  const [intelErr, setIntelErr] = useState("");

  useEffect(() => {
    api.get<StudentCase[]>("/students").then(setCases).catch(() => undefined);
    api.get<Analysis[]>("/analysis").then(setAnalyses).catch((e) => setErr(e.message));
  }, []);

  const loadMappings = useCallback(async (id: string) => {
    setErr("");
    setLoading(true);
    try {
      const d = await api.get<AnalysisDetail>(`/analysis/${id}/detail`);
      setMappings(d.outcome_mappings || []);
      /* Analysis-wide scope is separately labelled and stays incomplete until
       * every pair's outcomes are adjudicated (pair cards below carry the
       * selected pair's own Eq.3/Eq.4). */
      setCoverage(d.analysis_wide_coverage ?? d.coverage);
      setDetailPairs(d.pairs || []);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (analysisId) loadMappings(analysisId);
  }, [analysisId, loadMappings]);

  const resolve = async (m: OutcomeMappingDetail, covered: boolean | null) => {
    setOk("");
    setErr("");
    setPendingId(m.id);
    try {
      const supportRaw = draftSupport[m.id];
      const support = supportRaw !== undefined && supportRaw !== "" ? Number(supportRaw) : undefined;
      await api.post(`/analysis/mappings/${m.id}/resolve`, {
        covered,
        partial_support: support !== undefined && Number.isFinite(support) ? support : m.partial_support,
        reviewer_notes: draftNotes[m.id] !== undefined ? draftNotes[m.id] : m.reviewer_notes,
      });
      if (analysisId) {
        /* Resolve already recomputed this pair server-side; a full reload
         * refreshes both the pair cards and the analysis-wide coverage. */
        await loadMappings(analysisId);
      }
      setOk(covered === null ? "Override cleared — auto-threshold decision restored." : `Reviewer decision saved: covered = ${covered}.`);
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setPendingId(null);
    }
  };

  const recompute = async () => {
    if (!analysisId) return;
    setErr("");
    setOk("");
    try {
      await api.post(`/analysis/${analysisId}/recompute-coverage`);
      await loadMappings(analysisId);
      setOk("Coverage recomputed per pair and analysis-wide.");
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const loadIntel = async (pairId: number) => {
    setIntelErr("");
    setIntel(null);
    setIntelLoading(true);
    try {
      setIntel(await fetchPairSyllabusIntel(pairId));
    } catch (e: any) {
      setIntelErr(e.message);
    } finally {
      setIntelLoading(false);
    }
  };

  /* Counts derived from mapping list (aggregation only — no scoring). */
  let covered = 0;
  let notCovered = 0;
  let unresolved = 0;
  for (const m of mappings) {
    if (m.covered_flag === true) covered++;
    else if (m.covered_flag === false) notCovered++;
    else unresolved++;
  }
  const total = mappings.length;
  const coverageValue = coverage?.equation3?.value ?? null;

  /* Pair-scoped view of the ACTUAL Credit Transfer Analysis pairs: per-pair
   * AI recommendation, evidence and reviewer decision counts. Mappings are
   * grouped by pair_id so nothing leaks between pairs. */
  const pairRows = useMemo(() => {
    const byPair = new Map<number, { total: number; covered: number; notCovered: number; unresolved: number; reviewer: number }>();
    for (const m of mappings) {
      const pid = m.pair_id ?? 0;
      const cur = byPair.get(pid) ?? { total: 0, covered: 0, notCovered: 0, unresolved: 0, reviewer: 0 };
      cur.total += 1;
      if (m.covered_flag === true) cur.covered += 1;
      else if (m.covered_flag === false) cur.notCovered += 1;
      else cur.unresolved += 1;
      if (m.coverage_status.startsWith("reviewer_")) cur.reviewer += 1;
      byPair.set(pid, cur);
    }
    return (detailPairs ?? []).map((p) => ({ pair: p, counts: byPair.get(p.id) ?? { total: 0, covered: 0, notCovered: 0, unresolved: 0, reviewer: 0 } }));
  }, [mappings, detailPairs]);

  /* Selected pair's OWN Eq.3/Eq.4 — computed server-side from only that
   * pair's mapping rows, so a fully adjudicated pair scores even while other
   * pairs remain unresolved. Not hardcoded to any pair id. */
  const selPair = pairFilter ? detailPairs.find((p) => String(p.id) === pairFilter) : undefined;
  const selCov = selPair?.coverage ?? null;
  const selEq3 = selCov?.equation3?.value ?? null;
  const selEq4 = selCov?.equation4?.value ?? null;
  const selUnresolved = selCov?.unresolved_outcome_ids?.length ?? 0;
  const selPairLabel = selPair ? `#${selPair.id} ${selPair.source_code} → ${selPair.target_code}` : null;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    const pid = pairFilter ? Number(pairFilter) : null;
    return mappings.filter((m) => {
      if (pid && (m.pair_id ?? 0) !== pid) return false;
      if (!q) return true;
      return (
        (m.target_outcome?.outcome_code ?? "").toLowerCase().includes(q) ||
        (m.target_outcome?.description ?? "").toLowerCase().includes(q) ||
        (m.source_outcome?.outcome_code ?? "").toLowerCase().includes(q) ||
        (m.source_outcome?.description ?? "").toLowerCase().includes(q) ||
        (m.coverage_status ?? "").toLowerCase().includes(q)
      );
    });
  }, [mappings, query, pairFilter]);

  return (
    <div>
      <PageHeader
        title="Learning Outcome Mapping"
        subtitle="Binary coverage indicator per Equation 3, computed PER COURSE PAIR from that pair's own mapping rows — a fully adjudicated pair gets its own valid Eq. 3 / Eq. 4 even while other pairs stay unresolved. Automatic threshold matches are suggestions only; only explicit faculty reviewer decisions adjudicate, and unresolved outcomes are never treated as not covered. Analysis-wide coverage stays incomplete until every pair is adjudicated. Similarity alone is never proof of mastery."
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}
      <WorkflowStepper caseId={caseId} analysisId={analysisId} current={4} />

      <Card className="mb-6">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Student case">
            <select
              className={inputCls}
              value={caseId}
              onChange={(e) => {
                setCaseId(e.target.value);
                setSearchParams(
                  (prev) => {
                    const p = new URLSearchParams(prev);
                    if (e.target.value) p.set("case_id", e.target.value);
                    else p.delete("case_id");
                    return p;
                  },
                  { replace: true }
                );
              }}
              style={{ minWidth: 180 }}
            >
              <option value="">All cases</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Analysis">
            <select
              className={inputCls}
              value={analysisId}
              onChange={(e) => {
                setAnalysisId(e.target.value);
                setSearchParams(
                  (prev) => {
                    const p = new URLSearchParams(prev);
                    if (e.target.value) p.set("analysis_id", e.target.value);
                    else p.delete("analysis_id");
                    return p;
                  },
                  { replace: true }
                );
              }}
              style={{ minWidth: 320 }}
            >
              <option value="">Select an analysis…</option>
              {analyses
                .filter((a) => !caseId || a.case_id === Number(caseId))
                .map((a) => {
                  const c = cases.find((x) => x.id === a.case_id);
                  return (
                    <option key={a.id} value={a.id}>
                      #{a.id} — case {c?.case_code || a.case_id} ({a.recommendation_category?.replace(/_/g, " ")})
                    </option>
                  );
                })}
            </select>
          </Field>
          {analysisId && (
            <Button variant="ghost" onClick={recompute} disabled={loading}>
              Recompute coverage
            </Button>
          )}
          <Field label="Filter by course pair" hint="Mappings are pair-scoped — nothing leaks between pairs">
            <select className={inputCls} value={pairFilter} onChange={(e) => setPairFilter(e.target.value)} style={{ minWidth: 260 }}>
              <option value="">All pairs</option>
              {(detailPairs ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  #{p.id} {p.source_code} → {p.target_code}
                </option>
              ))}
            </select>
          </Field>
        </div>
      </Card>

      {/* The ACTUAL Credit Transfer Analysis pairs that produced these
          mappings — AI recommendation, evidence and reviewer decision state,
          scoped to the selected case and analysis. */}
      {pairRows.length > 0 && (
        <Card title="Credit Transfer Analysis pairs behind these mappings" className="mb-6">
          <div className="overflow-x-auto">
            <table className="data w-full">
              <thead>
                <tr>
                  <th>Course pair</th>
                  <th>Tier</th>
                  <th>AI recommendation</th>
                  <th>Eq. 5</th>
                  <th>Mappings C/N/U</th>
                  <th>Reviewer decisions</th>
                  <th>Supporting evidence / reason</th>
                  <th>Detailed syllabus</th>
                </tr>
              </thead>
              <tbody>
                {pairRows.map(({ pair, counts }) => (
                  <tr key={pair.id}>
                    <td className="text-xs">
                      <span className="mono font-semibold">{pair.source_code} → {pair.target_code}</span>
                      <span className="block text-[10px] text-ink-faint">
                        {pair.source_title} → {pair.target_title}
                      </span>
                      <span className="block text-[10px] text-ink-faint">
                        source verified: {String(pair.source_verified)} · auto_approved: {String(pair.auto_approved)}
                      </span>
                    </td>
                    <td><Badge tone="neutral">{pair.tier.replace(/_/g, " ")}</Badge></td>
                    <td><Badge tone="ochre">{(pair.recommendation_category || "—").replace(/_/g, " ")}</Badge></td>
                    <td>
                      <StatusBadge value={pair.eq5_status ?? "missing_evidence"} />
                      <span className="block mono text-[10px] mt-0.5">{pair.eq5_score != null ? pair.eq5_score.toFixed(3) : "no score"}</span>
                    </td>
                    <td className="mono text-xs">{counts.total} = {counts.covered}✓ / {counts.notCovered}✗ / {counts.unresolved}?</td>
                    <td className="mono text-xs">{counts.reviewer}</td>
                    <td className="text-xs text-ink-soft">
                      {pair.insufficient_reason ? (
                        <span className="text-wine">{pair.insufficient_reason}</span>
                      ) : (
                        <span className="text-ink-faint">evidence-supported candidate</span>
                      )}
                      {pair.recommendation_rationale && (
                        <span className="block text-[10px] text-ink-faint mt-1">{pair.recommendation_rationale}</span>
                      )}
                    </td>
                    <td onClick={(e) => e.stopPropagation()}>
                      <Button variant="ghost" onClick={() => loadIntel(pair.id)} disabled={intelLoading}>
                        Inspect
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-[11px] text-ink-faint mt-3">
            Candidate ≠ equivalence ≠ approval. AI recommendations are decision support only; the reviewer decisions recorded on the mappings below
            are the only non-automatic inputs that change Eq. 3/4 and Eq. 5.
          </p>
        </Card>
      )}

      {/* Detailed-syllabus intelligence: real imported S3 content + advisory
          AI recommendations. S1–2 sides honestly report "unavailable". */}
      {intelLoading && <LoadingBlock label="Loading detailed syllabus…" />}
      {intelErr && <ErrorNote message={intelErr} />}
      {intel && !intelLoading && (
        <Card
          title={`Detailed syllabus & AI recommendations — ${intel.source_code} → ${intel.target_code}`}
          className="mb-6"
        >
          <div className="grid md:grid-cols-2 gap-4">
            <IntelSide side={intel.source} />
            <IntelSide side={intel.target} />
          </div>
          <div className="mt-4 pt-3 border-t border-rule">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                AI recommendation (advisory, evidence-linked)
              </span>
              {intel.ai_recommendations.available && (
                <>
                  <Badge tone="warn">
                    {intel.ai_recommendations.summary?.total_target_outcomes ??
                      intel.ai_recommendations.recommendations?.length ??
                      0}{" "}
                    target outcomes
                  </Badge>
                  <span className="text-[10px] text-ink-faint">
                    audited pair {intel.ai_recommendations.pair_id} · {intel.ai_recommendations.kind} · audit class{" "}
                    {intel.ai_recommendations.audit_class}
                  </span>
                </>
              )}
            </div>
            {!intel.ai_recommendations.available ? (
              <p className="text-xs text-ink-faint mt-2 italic">{intel.ai_recommendations.reason}</p>
            ) : (
              <>
                <div className="flex flex-wrap gap-2 mt-2">
                  {Object.entries(intel.ai_recommendations.summary?.by_recommendation ?? {}).map(([k, v]) => (
                    <Badge key={k} tone={k === "LIKELY_COVERED" ? "success" : k === "POSSIBLE_GAP" ? "wine" : "warn"}>
                      {k.replace(/_/g, " ")}: {v}
                    </Badge>
                  ))}
                </div>
                <div className="overflow-x-auto mt-2">
                  <table className="data w-full">
                    <thead>
                      <tr>
                        <th>Target CO</th>
                        <th>Recommendation</th>
                        <th>Eq. 3 indicator (cross-reference)</th>
                        <th>Primary source CO</th>
                        <th>Evidence basis</th>
                        <th className="text-right">Cosine best</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(intel.ai_recommendations.recommendations ?? []).map((r) => (
                        <tr key={r.target_outcome_code}>
                          <td className="text-xs max-w-xs">
                            <span className="mono font-semibold">{r.target_outcome_code}</span>
                            <span className="block text-[10px] text-ink-faint">{r.target_description}</span>
                          </td>
                          <td>
                            <Badge tone={r.recommendation === "LIKELY_COVERED" ? "success" : r.recommendation === "POSSIBLE_GAP" ? "wine" : "warn"}>
                              {(r.recommendation || "—").replace(/_/g, " ")}
                            </Badge>
                          </td>
                          <td className="text-[10px]">
                            {/* Cross-reference only: the advisory label above is a
                                multi-signal suggestion; Eq. 3 is the weighted
                                coverage indicator with its own threshold. */}
                            <Badge
                              tone={
                                r.eq3_indicator?.eq3_indicator === "covered"
                                  ? "success"
                                  : r.eq3_indicator?.eq3_indicator === "not_covered"
                                    ? "wine"
                                    : "warn"
                              }
                            >
                              {(r.eq3_indicator?.eq3_indicator || "unresolved").replace(/_/g, " ")}
                            </Badge>
                            <span className="block text-[10px] text-ink-faint">
                              {r.eq3_indicator?.decision_source === "human_reviewer"
                                ? "human decision"
                                : r.eq3_indicator?.decision_source === "ai_provisional"
                                  ? "AI-provisional"
                                  : "no analysis decision"}
                              {r.eq3_indicator?.similarity != null
                                ? ` · sim ${Number(r.eq3_indicator.similarity).toFixed(3)} @ ${r.eq3_indicator.coverage_threshold}`
                                : ""}
                            </span>
                          </td>
                          <td className="mono text-xs">{r.primary_source_outcome_code ?? "—"}</td>
                          <td className="text-[10px] text-ink-faint">{r.primary_source_basis ?? "—"}</td>
                          <td className="mono text-xs text-right">
                            {r.cosine_best_source_outcome_code ?? "—"}
                            {r.cosine_best_similarity != null ? ` (${r.cosine_best_similarity.toFixed(3)})` : ""}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="text-[10px] text-ink-faint mt-1">
                  {(intel.ai_recommendations.recommendations ?? [])[0]?.eq3_indicator?.note}
                </p>
                {intel.ai_recommendations.rationale && (
                  <p className="text-[11px] text-ink-faint mt-2">
                    Audited rationale: {intel.ai_recommendations.rationale}
                  </p>
                )}
              </>
            )}
            <div className="mt-3 space-y-1">
              <InfoNote message={intel.note} />
              {intel.target.syllabus?.provisional && <InfoNote message={intel.provisional_warning} />}
            </div>
          </div>
        </Card>
      )}

      {loading && <LoadingBlock label="Loading outcome mappings…" />}

      {!loading && mappings.length === 0 && (
        <EmptyState message="Select an analysis with outcome mappings (requires source & target learning outcomes on the course versions)." />
      )}

      {!loading && mappings.length > 0 && (
        <>
          {/* Summary strip */}
          <div className="grid grid-cols-2 md:grid-cols-5 gap-3 mb-6">
            <MetricCard label="Mapped outcomes" value={total} note="Target outcomes with a mapping row." />
            <MetricCard label="Covered" value={covered} tone="sage" note="Auto or reviewer covered." />
            <MetricCard label="Not covered" value={notCovered} tone="danger" note="Auto or reviewer not covered." />
            <MetricCard label="Unresolved" value={unresolved} tone="ochre" note="Insufficient evidence — excluded from Eq. 3." />
            <MetricCard
              label="Analysis-wide coverage (Eq. 3)"
              value={coverageValue != null ? fmtPct(coverageValue) : "—"}
              tone="wine"
              note={
                coverageValue != null
                  ? "All pairs' mappings adjudicated — weighted, from the backend."
                  : "Incomplete — requires every pair's outcomes to be adjudicated. Unresolved never counts as not covered."
              }
            />
          </div>

          {/* Selected pair's own Eq.3 / Eq.4 — pair-scoped, any analysis/pair. */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-6">
            <MetricCard
              label="Selected Pair Coverage (Eq.3)"
              value={
                !selPair
                  ? "—"
                  : selEq3 != null
                    ? fmtScore(selEq3)
                    : "insufficient evidence"
              }
              tone={selEq3 != null ? "sage" : "ochre"}
              note={
                !selPair
                  ? "Select a course pair to see its own Eq. 3."
                  : selEq3 != null
                    ? `${selPairLabel}: every target outcome in this pair is adjudicated — computed from this pair's rows only. Does not approve credit.`
                    : `${selPairLabel}: ${selUnresolved} outcome(s) in this pair unresolved — insufficient evidence; unresolved is never treated as not covered.`
              }
            />
            <MetricCard
              label="Selected Pair Learning Gap (Eq.4)"
              value={
                !selPair
                  ? "—"
                  : selEq4 != null
                    ? fmtScore(selEq4)
                    : "insufficient evidence"
              }
              tone={selEq4 != null ? "wine" : "ochre"}
              note={
                !selPair
                  ? "Select a course pair to see its own Eq. 4."
                  : selEq4 != null
                    ? `${selPairLabel}: Gap = 1 − Coverage from the selected pair's qualified Eq. 3.`
                    : `${selPairLabel}: Eq. 4 only computes from a qualified Eq. 3 — pairs with unresolved outcomes stay incomplete.`
              }
            />
          </div>

          <Card title="Coverage distribution" className="mb-6">
            <CoverageBar
              segments={[
                { key: "covered", label: "Covered", count: covered, className: "bg-sage" },
                { key: "uncovered", label: "Not covered", count: notCovered, className: "bg-wine" },
                { key: "unresolved", label: "Unresolved", count: unresolved, className: "bg-ochre/40" },
              ]}
            />
            {unresolved > 0 && (
              <div className="mt-3">
                <InfoNote message={`${unresolved} outcome(s) lack source evidence. They are unresolved — neither covered nor not covered — and Eq. 3 stays incomplete until a reviewer decides or evidence is added.`} />
              </div>
            )}
          </Card>

          {/* Searchable mapping table */}
          <Card
            title="Target outcomes"
            titleExtra={
              <input
                type="search"
                placeholder="Search outcomes…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                className={`${inputCls} w-56`}
                aria-label="Search outcomes"
              />
            }
          >
            <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Target</th>
                    <th>Best source match</th>
                    <th>Similarity</th>
                    <th>Status</th>
                    <th>α</th>
                    <th>Reviewer</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((m) => (
                    <Fragment key={m.id}>
                      <tr
                        tabIndex={0}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setExpanded(expanded === m.id ? null : m.id);
                          }
                        }}
                        aria-expanded={expanded === m.id}
                        className="hover:bg-paper-deep/40 cursor-pointer focus-visible:outline-2 focus-visible:outline-violet"
                        onClick={() => setExpanded(expanded === m.id ? null : m.id)}
                      >
                        <td className="text-xs max-w-xs">
                          <span className="mono font-semibold">{m.target_outcome?.outcome_code ?? `T${m.target_outcome_id}`}</span>
                          <span className="block text-[10px] text-ink-faint">pair #{m.pair_id ?? "—"}</span>
                          <br />
                          {m.target_outcome?.description}
                        </td>
                        <td className="text-xs max-w-xs">
                          {m.source_outcome ? (
                            <>
                              <span className="mono">{m.source_outcome.outcome_code}</span>
                              <br />
                              <span className="text-ink-faint">{m.source_outcome.description}</span>
                            </>
                          ) : (
                            <span className="text-ink-faint italic">no source evidence</span>
                          )}
                        </td>
                        <td className="w-28">
                          <ScoreMeter value={m.similarity} height="h-1.5" color="bg-ink-soft" showScale={false} />
                        </td>
                        <td>
                          <StatusBadge value={m.coverage_status} />
                        </td>
                        <td className="mono text-xs">{fmtScore(m.importance_weight ?? 1, 2)}</td>
                        <td onClick={(e) => e.stopPropagation()}>
                          <div className="flex flex-col gap-1">
                            <div className="flex gap-1">
                              <Button variant="ghost" onClick={() => resolve(m, true)} disabled={pendingId === m.id}>
                                Covered
                              </Button>
                              <Button variant="ghost" onClick={() => resolve(m, false)} disabled={pendingId === m.id}>
                                Not
                              </Button>
                              <Button variant="ghost" onClick={() => resolve(m, null)} disabled={pendingId === m.id}>
                                Clear
                              </Button>
                            </div>
                            {pendingId === m.id && <span className="text-[10px] text-ink-faint">Saving…</span>}
                          </div>
                        </td>
                      </tr>
                      {expanded === m.id && (
                        <tr className="bg-paper-deep/30">
                          <td colSpan={6} className="p-4">
                            <div className="grid md:grid-cols-3 gap-4">
                              <div className="space-y-2">
                                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                                  Target outcome
                                </p>
                                <p className="text-xs">
                                  <span className="mono font-semibold">{m.target_outcome?.outcome_code}</span>
                                  {m.target_outcome?.bloom_level != null && (
                                    <Badge tone="neutral">
                                      <span className="ml-1">Bloom B{m.target_outcome.bloom_level}</span>
                                    </Badge>
                                  )}
                                </p>
                                <p className="text-xs text-ink-soft">{m.target_outcome?.description}</p>
                                <p className="text-xs text-ink-faint">
                                  Importance weight α: <span className="mono">{fmtScore(m.importance_weight, 3)}</span>
                                </p>
                              </div>
                              <div className="space-y-2">
                                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                                  Source outcome
                                </p>
                                {m.source_outcome ? (
                                  <>
                                    <p className="text-xs">
                                      <span className="mono font-semibold">{m.source_outcome.outcome_code}</span>
                                      {m.source_outcome.bloom_level != null && (
                                        <Badge tone="neutral">
                                          <span className="ml-1">Bloom B{m.source_outcome.bloom_level}</span>
                                        </Badge>
                                      )}
                                    </p>
                                    <p className="text-xs text-ink-soft">{m.source_outcome.description}</p>
                                  </>
                                ) : (
                                  <p className="text-xs text-ink-faint italic">
                                    No source outcome matched — this is why the mapping may be unresolved.
                                  </p>
                                )}
                                <p className="text-xs">
                                  Similarity: <span className="mono font-semibold">{fmtScore(m.similarity)}</span>
                                  <span className="text-ink-faint"> (bounded, not a probability)</span>
                                </p>
                                <p className="text-xs">
                                  Partial support (reviewer, 0–1):{" "}
                                  <span className="mono">{fmtScore(m.partial_support)}</span>
                                </p>
                              </div>
                              <div className="space-y-2">
                                <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                                  Evidence & decision state
                                </p>
                                <p className="text-xs">
                                  Coverage status: <StatusBadge value={m.coverage_status} />
                                  {m.coverage_status.startsWith("reviewer_") && (
                                    <span className="block text-[11px] text-ink-faint italic mt-1">
                                      Reviewer decision — reviewer identity/attestation is not captured in this
                                      system; this is not an approved institutional finding and approves no credit.
                                    </span>
                                  )}
                                </p>
                                <p className="text-xs">
                                  Resolved for calculation:{" "}
                                  <span className="mono">{m.resolved_for_calc ? "yes" : "no"}</span>
                                </p>
                                <p className="text-xs">
                                  Covered flag:{" "}
                                  {m.covered_flag == null ? (
                                    <span className="text-ochre font-semibold">unresolved</span>
                                  ) : (
                                    <span className="mono">{String(m.covered_flag)}</span>
                                  )}
                                </p>
                                <div>
                                  <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                                    Evidence
                                  </p>
                                  <p className="text-xs text-ink-soft bg-white/60 border border-rule rounded-sm p-2">
                                    {m.evidence || <span className="italic text-ink-faint">none recorded</span>}
                                  </p>
                                </div>
                                <div>
                                  <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint mb-1">
                                    Reviewer notes (existing)
                                  </p>
                                  <p className="text-xs text-ink-soft">
                                    {m.reviewer_notes || <span className="italic text-ink-faint">none</span>}
                                  </p>
                                </div>
                              </div>
                            </div>
                            {/* Inline resolve form */}
                            <div className="mt-4 pt-3 border-t border-rule grid md:grid-cols-3 gap-3 items-end">
                              <Field label="Partial support (0–1)" hint="Optional fractional coverage input for this mapping">
                                <input
                                  className={inputCls}
                                  type="number"
                                  min={0}
                                  max={1}
                                  step={0.05}
                                  value={draftSupport[m.id] ?? (m.partial_support != null ? String(m.partial_support) : "")}
                                  onChange={(e) => setDraftSupport({ ...draftSupport, [m.id]: e.target.value })}
                                />
                              </Field>
                              <Field label="Reviewer notes">
                                <input
                                  className={inputCls}
                                  value={draftNotes[m.id] ?? m.reviewer_notes ?? ""}
                                  onChange={(e) => setDraftNotes({ ...draftNotes, [m.id]: e.target.value })}
                                  placeholder="Rationale for the decision…"
                                />
                              </Field>
                              <div className="flex gap-2">
                                <Button onClick={() => resolve(m, true)} disabled={pendingId === m.id}>
                                  Save & cover
                                </Button>
                                <Button variant="ghost" onClick={() => resolve(m, false)} disabled={pendingId === m.id}>
                                  Save & not cover
                                </Button>
                                <Button variant="ghost" onClick={() => resolve(m, null)} disabled={pendingId === m.id}>
                                  Clear override
                                </Button>
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  ))}
                  {filtered.length === 0 && (
                    <tr>
                      <td colSpan={6}>
                        <EmptyState message={`No outcomes match “${query}”.`} />
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            <p className="text-[11px] text-ink-faint mt-3">
              Click a row to inspect evidence, Bloom levels and reviewer state. Reviewer decisions always override the
              auto-threshold and trigger a coverage recompute.
            </p>
          </Card>

          {/* Coverage result — analysis-wide scope (pair's own result is in the
              Selected Pair cards above) */}
          <Card title="Analysis-wide coverage result (live)" className="mt-6">
            {coverage?.status === "ok" && coverage.equation3 ? (
              <>
                <ScoreMeter value={coverage.equation3.value} status="ok" label="Analysis-wide coverage" />
                <div className="mt-4 grid md:grid-cols-2 gap-4">
                  <Collapsible title="Eq. 3 — calculation steps" defaultOpen>
                    <EquationBlock
                      name="Equation 3"
                      formula={coverage.equation3.formula}
                      result={fmtScore(coverage.equation3.value)}
                      steps={coverage.equation3.steps}
                      explanation={coverage.equation3.explanation}
                    />
                  </Collapsible>
                  <Collapsible title="Eq. 4 — learning gap" defaultOpen>
                    {coverage.equation4 ? (
                      <EquationBlock
                        name="Equation 4"
                        formula={coverage.equation4.formula}
                        result={fmtScore(coverage.equation4.value)}
                        steps={coverage.equation4.steps}
                        explanation={coverage.equation4.explanation}
                      />
                    ) : (
                      <p className="text-xs text-ink-faint">Not computed.</p>
                    )}
                  </Collapsible>
                </div>
                {coverage.partial_policy && (
                  <p className="text-xs text-ink-faint mt-3">
                    Partial-support policy: <span className="mono">{coverage.partial_policy.replace(/_/g, " ")}</span>
                  </p>
                )}
              </>
            ) : coverage?.status === "insufficient_evidence" ? (
              <div className="space-y-3">
                <StatusBadge value="insufficient_evidence" />
                <p className="text-sm text-ink-soft">{coverage.explanation}</p>
                {coverage.unresolved_outcome_ids?.length ? (
                  <p className="text-xs mono text-ink-faint">
                    Unresolved target outcome ids: {coverage.unresolved_outcome_ids.join(", ")}
                  </p>
                ) : null}
                <InfoNote message="Analysis-wide Eq. 3 refuses a score while ANY outcome across ANY pair is unresolved. Each pair's own Eq. 3 / Eq. 4 is shown in the Selected Pair cards above — select a pair there. Resolve the rows above (or add source evidence) to complete the analysis-wide result." />
              </div>
            ) : (
              <EmptyState message="Coverage not available for this analysis." />
            )}
          </Card>
        </>
      )}

          <div className="mt-4 flex flex-wrap gap-4">
            <a className="text-wine text-xs hover:underline" href={`/equivalence?case_id=${caseId}&analysis_id=${analysisId}`}>
              Academic Equivalence (Eq. 5) →
            </a>
            <a className="text-wine text-xs hover:underline" href={`/competencies?case_id=${caseId}&analysis_id=${analysisId}`}>
              Competency Gap Analysis (Eq. 6) →
            </a>
            <a className="text-wine text-xs hover:underline" href={`/report?case_id=${caseId}&analysis_id=${analysisId}`}>
              Final case report →
            </a>
          </div>

          {/* Clearly separated experimental panel — reads ONLY the provisional
              outcome-bridge tables; never touches production OutcomeMapping. */}
          <div className="mt-10 pt-6 border-t-2 border-dashed border-wine/40">
            <ProvisionalDsaDemo />
          </div>
    </div>
  );
}

function IntelSide({ side }: { side: SyllabusIntelSide }) {
  const s = side.syllabus;
  return (
    <div className="border border-rule rounded-sm bg-white/60 p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
          {side.role === "source" ? "Previous course (source)" : "Target course"}
        </span>
        {s ? (
          s.provisional ? (
            <Badge tone="warn">PROVISIONAL · {s.document_year}</Badge>
          ) : (
            <Badge tone="success">University provided · {s.document_year}</Badge>
          )
        ) : (
          <Badge tone="neutral">No detailed syllabus</Badge>
        )}
      </div>
      <p className="text-xs font-semibold mt-1">
        <span className="mono">{side.course_code}</span> — {side.course_title || s?.course_name || "—"}
      </p>
      {!s ? (
        <p className="text-xs text-ink-faint mt-2 italic">{side.reason}</p>
      ) : (
        <>
          <p className="text-[10px] text-ink-faint mt-1">
            {s.file_name}
            {s.page_count ? ` · ${s.page_count} pp` : ""} · semester {s.semester_number ?? "—"} · {s.credits ?? "—"} cr ·{" "}
            {s.module_count} modules · {s.outcomes.length} Course Outcomes
          </p>
          {s.structure_match_status && s.structure_match_status !== "unchecked" && (
            <p className="text-[10px] text-ink-faint">structure match vs official: {s.structure_match_status}</p>
          )}
          {s.reconstruction_note && <p className="text-[10px] text-ochre mt-1">{s.reconstruction_note}</p>}
          {s.objectives_text && (
            <Collapsible title="Objectives" meta={`${s.objectives_text.length} chars`}>
              <p className="text-xs text-ink-soft whitespace-pre-wrap">{s.objectives_text}</p>
            </Collapsible>
          )}
          {s.prerequisites_text && (
            <p className="text-[11px] text-ink-faint mt-1">Prerequisites: {s.prerequisites_text}</p>
          )}
          <div className="overflow-x-auto mt-2">
            <table className="data w-full">
              <thead>
                <tr>
                  <th>CO</th>
                  <th>Bloom</th>
                  <th>Outcome (verbatim from syllabus)</th>
                </tr>
              </thead>
              <tbody>
                {s.outcomes.map((o) => (
                  <tr key={o.outcome_code}>
                    <td className="mono text-xs font-semibold">{o.outcome_code}</td>
                    <td className="mono text-[10px]">
                      {o.bloom_level != null ? `B${o.bloom_level}${o.bloom_inferred ? "*" : ""}` : "—"}
                    </td>
                    <td className="text-[11px]">{o.description}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {s.outcomes.some((o) => o.bloom_inferred) && (
            <p className="text-[10px] text-ink-faint mt-1">
              * Bloom level inferred by the syllabus importer — not printed in the PDF.
            </p>
          )}
        </>
      )}
    </div>
  );
}
