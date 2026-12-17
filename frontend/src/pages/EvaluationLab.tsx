import { useEffect, useState } from "react";
import {
  EvaluationAnnotation,
  EvaluationAnnotationIn,
  EvaluationCase,
  EvaluationResults,
  EvaluationRun,
  EvaluationRunDetail,
  EvaluationSummary,
  EvalSplitBlock,
  api,
} from "../lib/api";
import {
  Badge,
  Button,
  Card,
  Collapsible,
  EmptyState,
  ErrorNote,
  Field,
  InfoNote,
  KeyValue,
  LoadingBlock,
  MetricCard,
  PageHeader,
  StatusBadge,
  SuccessNote,
  fmtDate,
  fmtPct,
  fmtScore,
  inputCls,
} from "../components/ui";
import {
  CHART_COLORS,
  ChartCard,
  GroupedBarChart,
  methodColor,
  methodLabel,
  splitLabel,
} from "../components/charts";

const eq5Inputs = (c: EvaluationCase): string => {
  let n = 1; // text present => S_sem
  if (c.components_json) {
    try {
      const j = JSON.parse(c.components_json);
      if (j.source_workload != null && j.target_workload != null) n++;
      if (j.coverage != null) n++;
      if (j.source_bloom != null && j.target_bloom != null) n++;
      if (j.prereq_ratio != null) n++;
    } catch {
      /* malformed JSON => fewer inputs */
    }
  }
  return `${n}/5`;
};

function formatRowErrors(rows: any[]): string {
  return rows
    .map((r) => `row ${r.row ?? "?"} · ${r.column ?? "—"}: ${r.message ?? JSON.stringify(r)}`)
    .join(" | ");
}

export default function EvaluationLab() {
  const [cases, setCases] = useState<EvaluationCase[]>([]);
  const [runs, setRuns] = useState<EvaluationRun[]>([]);
  const [summary, setSummary] = useState<EvaluationSummary | null>(null);
  const [runDetail, setRunDetail] = useState<EvaluationRunDetail | null>(null);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [running, setRunning] = useState(false);
  const [importing, setImporting] = useState(false);
  const [opening, setOpening] = useState(false);
  const [form, setForm] = useState({
    name: "",
    dataset_id: "",
    dataset_version: "",
    purpose: "calibration",
    eq5_mode: "strict",
    eq: 0.8,
    neq: 0.55,
  });
  const [file, setFile] = useState<File | null>(null);
  const [annotationCaseId, setAnnotationCaseId] = useState<number | null>(null);
  const [annotations, setAnnotations] = useState<EvaluationAnnotation[]>([]);
  const [annForm, setAnnForm] = useState<EvaluationAnnotationIn>({
    label: "equivalent",
    rationale: "",
    insufficient_evidence: false,
    hidden_during_review: false,
  } as EvaluationAnnotationIn);
  const [annEditing, setAnnEditing] = useState<EvaluationAnnotation | null>(null);

  const loadAnnotations = async (caseId: number) => {
    setAnnotationCaseId(caseId);
    const anns = await api.get<EvaluationAnnotation[]>(`/evaluation/cases/${caseId}/annotations`);
    setAnnotations(anns);
  };

  const openAnnModal = (caseId: number, existing?: EvaluationAnnotation) => {
    setAnnotationCaseId(caseId);
    if (existing) {
      setAnnEditing(existing);
      setAnnForm({
        label: existing.label as EvaluationAnnotationIn["label"],
        rationale: existing.rationale || "",
        insufficient_evidence: existing.insufficient_evidence,
        hidden_during_review: existing.hidden_during_review,
      });
    } else {
      setAnnEditing(null);
      setAnnForm({ label: "equivalent", rationale: "", insufficient_evidence: false, hidden_during_review: false });
    }
    loadAnnotations(caseId);
  };

  const submitAnnotation = async () => {
    if (!annotationCaseId) return;
    setErr("");
    setOk("");
    try {
      const payload: EvaluationAnnotationIn = {
        ...annForm,
        rationale: annForm.rationale,
      };
      if (annEditing) {
        await api.patch<EvaluationAnnotation>(`/evaluation/cases/${annotationCaseId}/annotations`, payload);
      } else {
        await api.post<EvaluationAnnotation>(`/evaluation/cases/${annotationCaseId}/annotations`, payload);
      }
      setOk("Annotation saved.");
      setAnnEditing(null);
      loadAnnotations(annotationCaseId);
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const adjudicateCase = async (caseId: number) => {
    setErr("");
    setOk("");
    try {
      await api.post<EvaluationCase>(`/evaluation/cases/${caseId}/adjudicate`, {});
      setOk("Case adjudicated — final label set from annotations.");
      load();
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const load = () => {
    api.get<EvaluationCase[]>("/evaluation/cases").then(setCases).catch((e) => setErr(e.message));
    api.get<EvaluationRun[]>("/evaluation/runs").then(setRuns).catch(() => undefined);
    api.get<EvaluationSummary>("/evaluation/summary").then(setSummary).catch(() => undefined);
  };
  useEffect(load, []);

  const run = async () => {
    setErr("");
    setOk("");
    setRunning(true);
    try {
      const r = await api.post<EvaluationRun>("/evaluation/runs", {
        name: form.name || `${form.purpose} run`,
        dataset_id: form.dataset_id,
        ...(form.dataset_version.trim() ? { dataset_version: form.dataset_version.trim() } : {}),
        purpose: form.purpose,
        eq5_mode: form.eq5_mode,
        thresholds: { equivalent_threshold: form.eq, not_equivalent_threshold: form.neq },
      });
      setOk(`Run #${r.id} stored with configuration snapshot.`);
      setRunDetail(await api.get<EvaluationRunDetail>(`/evaluation/runs/${r.id}`));
      load();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setRunning(false);
    }
  };

  const openRun = async (id: number) => {
    setErr("");
    setOpening(true);
    try {
      setRunDetail(await api.get<EvaluationRunDetail>(`/evaluation/runs/${id}`));
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setOpening(false);
    }
  };

  const doImport = async () => {
    if (!file) return;
    setErr("");
    setOk("");
    setImporting(true);
    try {
      const res = await api.upload<{ imported: number; row_errors: any[] }>("/evaluation/import-cases", file);
      if (res.row_errors?.length) setErr(`Import completed with row errors — ${formatRowErrors(res.row_errors)}`);
      else setOk(`Imported ${res.imported} labelled pair(s).`);
      load();
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setImporting(false);
    }
  };

  const results: EvaluationResults | null = runDetail?.results ?? null;
  const methods = results?.methods ?? {};
  const methodKeys = Object.keys(methods);
  const splits: string[] = results?.splits_included ?? Array.from(new Set(methodKeys.flatMap((m) => Object.keys(methods[m].by_split || {})))).sort();
  const audit = runDetail?.audit ?? null;

  /* Factual, metric-grounded highlights — numbers only, no superiority claims. */
  const highlights = splits.map((split) => {
    const rows = methodKeys.map((k) => {
      const b: EvalSplitBlock | undefined = methods[k]?.by_split?.[split];
      return {
        key: k,
        accuracy: b?.metrics?.accuracy ?? null,
        macroF1: b?.metrics?.macro_f1 ?? null,
        nEvaluated: b?.n_evaluated ?? 0,
        coverage: b?.prediction_coverage ?? null,
        provisional: b?.n_provisional ?? 0,
      };
    });
    const scored = rows.filter((r) => r.accuracy != null);
    const best = scored.length ? scored.reduce((a, b) => (b.accuracy! > a.accuracy! ? b : a)) : null;
    return { split, rows, best };
  });

  // ----- Annotation modal -----
  if (annotationCaseId !== null) {
    return (
      <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50" onClick={() => { setAnnotationCaseId(null); setAnnEditing(null); }}>
        <div className="bg-white rounded-lg shadow-xl max-w-2xl w-full mx-4 max-h-[80vh] overflow-y-auto" onClick={(e) => e.stopPropagation()}>
          <div className="flex items-center justify-between border-b border-rule p-4">
            <h3 className="text-lg font-semibold text-ink">
              {annEditing ? "Edit annotation" : "Add annotation"}
            </h3>
            <button className="text-ink-faint hover:text-ink text-xl leading-none p-1" onClick={() => { setAnnotationCaseId(null); setAnnEditing(null); }}>
              ×
            </button>
          </div>
          <div className="p-4 space-y-4">
            <Field label="Label">
              <select
                className={inputCls}
                value={annForm.label}
                onChange={(e) => setAnnForm({ ...annForm, label: e.target.value as EvaluationAnnotationIn["label"] })}
              >
                <option value="equivalent">equivalent</option>
                <option value="partial_bridge_needed">partial_bridge_needed</option>
                <option value="not_equivalent">not_equivalent</option>
                <option value="insufficient_evidence">insufficient_evidence</option>
              </select>
            </Field>
            <Field label="Rationale" hint="Required for audit trail">
              <textarea
                className={`${inputCls} text-xs`}
                rows={4}
                value={annForm.rationale}
                onChange={(e) => setAnnForm({ ...annForm, rationale: e.target.value })}
                placeholder="Explain the academic reasoning for this judgment..."
              />
            </Field>
            <label className="flex items-center gap-2 text-xs text-ink-soft min-h-[44px]">
              <input
                type="checkbox"
                checked={annForm.insufficient_evidence}
                onChange={(e) => setAnnForm({ ...annForm, insufficient_evidence: e.target.checked })}
              />
              Insufficient evidence
            </label>
            <label className="flex items-center gap-2 text-xs text-ink-soft min-h-[44px]">
              <input
                type="checkbox"
                checked={annForm.hidden_during_review}
                onChange={(e) => setAnnForm({ ...annForm, hidden_during_review: e.target.checked })}
              />
              Hidden during independent review (reduce anchoring)
            </label>
            <div className="flex justify-end gap-2 pt-2 border-t border-rule">
              <Button onClick={() => { setAnnotationCaseId(null); setAnnEditing(null); }}>Cancel</Button>
              <Button onClick={submitAnnotation} disabled={!annForm.rationale.trim()}>
                {annEditing ? "Save changes" : "Save annotation"}
              </Button>
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div>
      <PageHeader
        title="Research Evaluation Lab"
        subtitle="Baseline A (title lexical), Baseline B (semantic), and the proposed multi-factor method on identical cases and splits. Expert ‘insufficient evidence’ labels and model abstentions are reported separately — never merged into a single score."
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      <div className="bg-wine/5 border border-wine/25 rounded-sm px-4 py-3 text-xs text-wine mb-6">
        <strong>Dataset notice:</strong>{" "}
        {summary && summary.illustrative_count > 0
          ? `${summary.illustrative_count} of ${summary.n_cases} pairs are illustrative demo fixtures. `
          : `${summary ? summary.n_cases : 0} labelled pairs in the local dataset. `}
        Illustrative pairs demonstrate the workflow only and do not establish scientific validity.
        {summary && summary.leakage_violations?.length > 0 && (
          <span className="block mt-1 text-danger font-semibold">
            Leakage violations detected ({summary.leakage_violations.length}) — do not trust metrics until resolved.
          </span>
        )}
        {summary && (
          <span className="block mt-1 mono">
            semantic_method={summary.semantic_method} · splits:{" "}
            {Object.entries(summary.by_split || {})
              .map(([k, v]) => `${k}=${v}`)
              .join(", ")}
          </span>
        )}
      </div>

      <div className="grid lg:grid-cols-3 gap-6 mb-8">
        <Card title="Run evaluation">
          <Field label="Run name">
            <input className={inputCls} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="calibration v1" />
          </Field>
          <Field label="Dataset id">
            <input className={inputCls} value={form.dataset_id} onChange={(e) => setForm({ ...form, dataset_id: e.target.value })} placeholder="e.g. my-dataset-v1" />
          </Field>
          <Field
            label="Dataset version (optional)"
            hint="Required when the dataset has multiple versions; blank = use its single version automatically. Runs always target one immutable version."
          >
            <input
              className={inputCls}
              value={form.dataset_version}
              onChange={(e) => setForm({ ...form, dataset_version: e.target.value })}
              placeholder="e.g. v1"
            />
          </Field>
          <Field
            label="Purpose"
            hint="calibration uses dev+validation only; held-out requires a prior calibration run for the same dataset version and must match its frozen configuration"
          >
            <select className={inputCls} value={form.purpose} onChange={(e) => setForm({ ...form, purpose: e.target.value })}>
              <option value="calibration">calibration (dev + validation)</option>
              <option value="heldout_test">held-out test</option>
            </select>
          </Field>
          <Field label="Eq. 5 mode">
            <select className={inputCls} value={form.eq5_mode} onChange={(e) => setForm({ ...form, eq5_mode: e.target.value })}>
              <option value="strict">strict (abstains on missing components)</option>
              <option value="partial">partial (provisional if incomplete)</option>
            </select>
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="Eq ≥ → equivalent">
              <input type="number" step="0.05" className={inputCls} value={form.eq} onChange={(e) => setForm({ ...form, eq: Number(e.target.value) })} />
            </Field>
            <Field label="≤ → not equiv.">
              <input type="number" step="0.05" className={inputCls} value={form.neq} onChange={(e) => setForm({ ...form, neq: Number(e.target.value) })} />
            </Field>
          </div>
          <Button onClick={run} disabled={running}>
            {running ? "Running…" : "Run & store"}
          </Button>
        </Card>

        <Card title="Import expert-labelled pairs">
          <p className="text-xs text-ink-faint mb-2">
            CSV columns: dataset_id, split, source_title, target_title, source_description, target_description,
            expert_label — optional: dataset_version (default v1), group_key, institutions, components_json
            (see docs/DATA_FORMATS.md). Blank cells in required columns are rejected row-by-row; blank group_key
            derives a per-pair group.
          </p>
          <input type="file" accept=".csv" onChange={(e) => setFile(e.target.files?.[0] || null)} className="text-xs" aria-label="CSV file of expert-labelled pairs" />
          <div className="mt-3 flex gap-2">
            <Button onClick={doImport} disabled={!file || importing}>
              {importing ? "Importing…" : "Import"}
            </Button>
            <a href="/api/evaluation/export-cases" className="text-xs underline text-wine self-center">
              Export existing
            </a>
          </div>
        </Card>

        <Card title={`Labelled cases (${cases.length})`}>
          <div className="max-h-64 overflow-y-auto">
            <table className="data w-full">
              <thead>
                <tr>
                  <th>Split</th>
                  <th>Pair</th>
                  <th>Eq5 inputs</th>
                  <th>Expert label</th>
                  <th>Annotations</th>
                </tr>
              </thead>
              <tbody>
                {cases.map((c) => (
                  <tr key={c.id}>
                    <td className="mono text-[11px]">{splitLabel(c.split)}</td>
                    <td className="text-[11px]">
                      {c.source_title} → {c.target_title}
                    </td>
                    <td className="mono text-[11px]" title="Eq.5 components available for the proposed method">
                      {eq5Inputs(c)}
                    </td>
                    <td>
                      <StatusBadge value={c.expert_label} />
                    </td>
                    <td>
                      <Button
                        size="sm"
                        onClick={() => openAnnModal(c.id)}
                        aria-label={`Open annotations for ${c.source_title} → ${c.target_title}`}
                      >
                        {c.annotations?.length ? `${c.annotations.length} ann.` : "Add"}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      </div>

      <Card title="Stored runs" className="mb-6">
        {runs.length === 0 ? (
          <EmptyState message="No evaluation runs yet. Configure and run a calibration evaluation above." />
        ) : (
          <div className="overflow-x-auto">
            <table className="data w-full">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Name</th>
                  <th>Purpose</th>
                  <th>Dataset</th>
                  <th>Created</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr
                    key={r.id}
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        openRun(r.id);
                      }
                    }}
                    className={`focus-visible:outline-2 focus-visible:outline-violet ${
                      runDetail?.id === r.id
                        ? "bg-ochre/10"
                        : "hover:bg-paper-deep/50 cursor-pointer"
                    }`}
                    onClick={() => openRun(r.id)}
                  >
                    <td className="mono text-xs">{r.id}</td>
                    <td className="text-xs">{r.name}</td>
                    <td>
                      <Badge tone={r.purpose === "heldout_test" ? "wine" : "warn"}>{r.purpose}</Badge>
                    </td>
                    <td className="mono text-xs">
                      {r.dataset_id}
                      <span className="text-ink-faint">@{r.dataset_version}</span>
                    </td>
                    <td className="text-xs text-ink-faint">{fmtDate(r.created_at)}</td>
                    <td>
                      <button
                        className="text-wine text-xs hover:underline"
                        onClick={(e) => {
                          e.stopPropagation();
                          openRun(r.id);
                        }}
                      >
                        view
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {opening && <LoadingBlock label="Loading run detail…" />}

      {/* ---------------- Run detail ---------------- */}
      {runDetail && !opening && (
        <div className="space-y-6">
          {/* Run header strip */}
          <Card
            title={`Run #${runDetail.id} — ${runDetail.name}`}
            titleExtra={
              <span className="flex flex-wrap gap-2 items-center">
                <Badge tone={runDetail.purpose === "heldout_test" ? "wine" : "warn"}>{runDetail.purpose}</Badge>
                <Badge>
                  {runDetail.dataset_id}@{runDetail.dataset_version}
                </Badge>
                <span className="text-ink-faint text-xs">{fmtDate(runDetail.created_at)}</span>
              </span>
            }
          >
            <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
              <MetricCard
                label="Splits evaluated"
                value={splits.map(splitLabel).join(", ") || "—"}
                note="Splits are never combined into one score."
              />
              <MetricCard
                label="Eq. 5 mode"
                value={String(audit?.eq5_mode ?? (runDetail.config as any)?.eq5_mode ?? "—")}
                note="Frozen at run time."
              />
              <MetricCard
                label="Methods"
                value={methodKeys.length}
                note={methodKeys.map(methodLabel).join(" · ")}
              />
              <MetricCard
                label="Cases in run"
                value={String(results?.n_cases ?? audit?.n_selected_cases ?? "—")}
                note={audit ? `${audit.n_selected_cases} of ${audit.n_dataset_cases} in version` : undefined}
              />
              <MetricCard
                label="Frozen config"
                value={<Badge tone={audit?.is_frozen ? "wine" : "warn"}>{audit?.is_frozen ? "frozen" : "not frozen"}</Badge>}
                note={audit?.tuning_permitted ? "Tuning permitted." : "Tuning blocked after freeze."}
              />
            </div>
          </Card>

          {/* Audit card */}
          {audit && (
            <Card title="Run audit & freeze protocol">
              <p className="text-xs text-ink-faint mb-3">
                Computed from immutable stored state (identity, snapshot, run rows) — never from live settings.
              </p>
              <div className="grid md:grid-cols-2 gap-4">
                <div className="space-y-2">
                  <div className="flex flex-wrap gap-1.5">
                    <Badge tone={audit.is_frozen ? "wine" : "warn"}>{audit.is_frozen ? "config frozen" : "not frozen"}</Badge>
                    <Badge tone={audit.tuning_permitted ? "warn" : "wine"}>
                      {audit.tuning_permitted ? "tuning permitted" : "tuning blocked"}
                    </Badge>
                    <Badge tone={audit.purpose === "heldout_test" ? "wine" : "warn"}>purpose: {audit.purpose}</Badge>
                  </div>
                  {audit.calibration_run_id != null ? (
                    <p className="text-xs">
                      Frozen by calibration run{" "}
                      <button className="text-wine hover:underline mono" onClick={() => openRun(audit.calibration_run_id!)}>
                        #{audit.calibration_run_id}
                      </button>
                    </p>
                  ) : (
                    <p className="text-xs text-ink-faint">No prior calibration run linked (calibration run itself).</p>
                  )}
                  <div
                    className={`rounded-sm px-3 py-2 text-xs border ${
                      audit.heldout_readiness.ready
                        ? "bg-sage/10 border-sage/30 text-sage-ink"
                        : "bg-danger/5 border-danger/30 text-danger-ink"
                    }`}
                  >
                    <span className="font-semibold uppercase tracking-wider">
                      Held-out {audit.heldout_readiness.ready ? "ready" : "not ready"}:
                    </span>{" "}
                    {audit.heldout_readiness.reason}
                  </div>
                  <KeyValue
                    label="Content fingerprint"
                    value={<span className="mono text-[11px]">{audit.content_fingerprint ?? "missing (legacy run)"}</span>}
                  />
                  <KeyValue label="Splits used" value={audit.splits_used.map(splitLabel).join(", ") || "—"} />
                  <KeyValue
                    label="Selected cases"
                    value={
                      <span className="mono">
                        {audit.n_selected_cases} of {audit.n_dataset_cases}
                      </span>
                    }
                  />
                </div>
                <div className="space-y-2">
                  <KeyValue
                    label="Thresholds"
                    value={
                      <span className="mono">
                        equivalent ≥ {fmtScore(audit.thresholds?.equivalent_threshold, 2)} · not_equivalent ≤{" "}
                        {fmtScore(audit.thresholds?.not_equivalent_threshold, 2)}
                      </span>
                    }
                  />
                  <KeyValue
                    label="Eq. 5 weights (frozen)"
                    value={
                      audit.weights ? (
                        <span className="mono text-[11px]">
                          {Object.entries(audit.weights)
                            .map(([k, v]) => `${k}=${v}`)
                            .join(" · ")}
                        </span>
                      ) : null
                    }
                  />
                  <KeyValue
                    label="Semantic method"
                    value={
                      <span className="mono">
                        {audit.semantic_method}
                        {audit.model_name ? ` (${audit.model_name})` : ""}
                      </span>
                    }
                  />
                  <Collapsible title="Raw configuration JSON">
                    <pre className="text-[10px] mono bg-paper-deep p-3 rounded-sm overflow-x-auto max-h-64">
                      {JSON.stringify(runDetail.config, null, 2)}
                    </pre>
                  </Collapsible>
                </div>
              </div>
            </Card>
          )}

          {/* Results */}
          {results && (
            <Card title={`Results — ${runDetail.name}`}>
              <div className="space-y-1 mb-5">
                {results.disclaimer && <p className="text-xs text-wine">{results.disclaimer}</p>}
                {results.metrics_scope && <p className="text-xs text-ink-soft italic">{results.metrics_scope}</p>}
              </div>

              {/* Per-split sections — never combined */}
              {highlights.map(({ split, rows, best }) => {
                const splitHasData = rows.some((r) => r.nEvaluated > 0 || r.coverage != null);
                const chartData = rows.map((r) => ({
                  name: methodLabel(r.key),
                  accuracy: r.accuracy,
                  macro_f1: r.macroF1,
                  coverage: r.coverage,
                }));
                const coverageData = rows.map((r) => ({ name: methodLabel(r.key), value: r.coverage ?? 0 }));
                return (
                  <section key={split} className="mb-8 pt-5 border-t border-rule first:border-t-0 first:pt-0">
                    <div className="flex flex-wrap items-baseline gap-3 mb-3">
                      <h3 className="text-lg font-semibold text-ink">{splitLabel(split)} split</h3>
                      <span className="text-xs text-ink-faint mono">{split}</span>
                    </div>

                    {/* Comparison table */}
                    <div className="overflow-x-auto mb-4">
                      <table className="data w-full">
                        <thead>
                          <tr>
                            <th>Method</th>
                            <th>Evaluated</th>
                            <th>Abstained</th>
                            <th>Expert insufficient</th>
                            <th>Provisional</th>
                            <th>Coverage</th>
                            <th>Accuracy</th>
                            <th>Macro-F1</th>
                            <th>Weighted-F1</th>
                          </tr>
                        </thead>
                        <tbody>
                          {rows.map((r) => {
                            const b = methods[r.key]?.by_split?.[split];
                            return (
                              <tr key={r.key}>
                                <td className="text-xs font-semibold">
                                  <span
                                    className="inline-block w-2.5 h-2.5 rounded-sm mr-1.5 align-middle"
                                    style={{ background: methodColor(r.key) }}
                                    aria-hidden
                                  />
                                  {methodLabel(r.key)}
                                </td>
                                <td className="mono text-xs">{r.nEvaluated}</td>
                                <td className="mono text-xs">{b?.n_abstained ?? 0}</td>
                                <td className="mono text-xs">{b?.n_expert_insufficient_evidence ?? 0}</td>
                                <td className="mono text-xs">
                                  {r.provisional > 0 ? (
                                    <Badge tone="warn">{r.provisional} in denominators</Badge>
                                  ) : (
                                    "0"
                                  )}
                                </td>
                                <td className="mono text-xs">{fmtPct(r.coverage)}</td>
                                <td className="mono text-xs font-semibold">{fmtScore(r.accuracy)}</td>
                                <td className="mono text-xs font-semibold">{fmtScore(r.macroF1)}</td>
                                <td className="mono text-xs">{fmtScore(b?.metrics?.weighted_f1)}</td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>

                    {splitHasData ? (
                      <div className="grid lg:grid-cols-2 gap-4">
                        <ChartCard
                          title="Accuracy & macro-F1 by method"
                          subtitle={`${splitLabel(split)} · ${runDetail.dataset_id}@${runDetail.dataset_version} · provisional predictions included per metrics_scope`}
                          height={240}
                        >
                          <GroupedBarChart
                            data={chartData}
                            series={[
                              { key: "accuracy", name: "Accuracy", color: CHART_COLORS.wine },
                              { key: "macro_f1", name: "Macro-F1", color: CHART_COLORS.ochre },
                            ]}
                            yDomain={[0, 1]}
                            yLabel="Score (0–1)"
                            xLabel="Method"
                            height={220}
                            formatter={(v) => fmtScore(v)}
                          />
                        </ChartCard>
                        <ChartCard
                          title="Prediction coverage by method"
                          subtitle="Share of eligible cases receiving a prediction (abstentions reduce coverage)."
                          height={240}
                        >
                          <GroupedBarChart
                            data={coverageData}
                            series={[{ key: "value", name: "Prediction coverage", color: CHART_COLORS.sage }]}
                            yDomain={[0, 1]}
                            yLabel="Coverage (0–1)"
                            xLabel="Method"
                            height={220}
                            formatter={(v) => fmtPct(v)}
                          />
                        </ChartCard>
                      </div>
                    ) : (
                      <EmptyState message={`No evaluated predictions on the ${splitLabel(split)} split for this run.`} />
                    )}

                    {/* Factual highlight */}
                    {best && (
                      <div className="mt-3">
                        <InfoNote
                          message={`On the ${splitLabel(split)} split in this run, the highest recorded accuracy is ${fmtScore(
                            best.accuracy
                          )} (${methodLabel(best.key)}, ${best.nEvaluated} evaluated${
                            best.provisional > 0 ? `, ${best.provisional} provisional included` : ""
                          }). Compare coverage and provisional counts before interpreting any metric. Local research dataset — pipeline demonstration, not model validation.`}
                        />
                      </div>
                    )}

                    {/* Per-class + disagreements, collapsed */}
                    <div className="mt-3 space-y-2">
                      {rows.map((r) => {
                        const b = methods[r.key]?.by_split?.[split];
                        if (!b) return null;
                        const perClass = b.metrics?.per_class ?? {};
                        return (
                          <Collapsible
                            key={r.key}
                            title={`${methodLabel(r.key)} — per-class metrics & disagreements`}
                            meta={
                              <span className="flex gap-1">
                                <Badge>{b.n_evaluated} eval</Badge>
                                {b.n_abstained > 0 && <Badge tone="wine">{b.n_abstained} abstained</Badge>}
                              </span>
                            }
                          >
                            {Object.keys(perClass).length > 0 ? (
                              <table className="data w-full mb-3">
                                <thead>
                                  <tr>
                                    <th>Class</th>
                                    <th>Precision</th>
                                    <th>Recall</th>
                                    <th>F1</th>
                                    <th>Support</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {Object.entries(perClass).map(([cls, v]) => (
                                    <tr key={cls}>
                                      <td className="text-[11px]">{cls.replace(/_/g, " ")}</td>
                                      <td className="mono text-[11px]">{fmtScore(v.precision, 2)}</td>
                                      <td className="mono text-[11px]">{fmtScore(v.recall, 2)}</td>
                                      <td className="mono text-[11px]">{fmtScore(v.f1, 2)}</td>
                                      <td className="mono text-[11px]">{v.support}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            ) : (
                              <p className="text-xs text-ink-faint mb-2">No per-class metrics (no evaluated predictions).</p>
                            )}
                            {b.errors?.length > 0 ? (
                              <div>
                                <p className="text-[10px] uppercase tracking-wider text-danger mb-1">
                                  Disagreements ({b.errors.length} shown up to 50 stored)
                                </p>
                                <ul className="text-[11px] space-y-0.5">
                                  {b.errors.slice(0, 5).map((e, i) => (
                                    <li key={i} className="mono">
                                      #{e.case_id}: expert={String(e.expert_label).replace(/_/g, " ")} vs pred=
                                      {String(e.prediction).replace(/_/g, " ")} (score {fmtScore(e.score)})
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            ) : (
                              <p className="text-xs text-ink-faint">No disagreements stored for this method/split.</p>
                            )}
                          </Collapsible>
                        );
                      })}
                    </div>
                  </section>
                );
              })}

              {/* Common-subset comparison */}
              {results.common_subset_by_split && Object.keys(results.common_subset_by_split).length > 0 && (
                <div className="border border-wine/40 bg-wine/5 rounded-sm p-4 mt-4">
                  <p className="text-lg font-semibold text-ink mb-1">Common-subset comparison</p>
                  <p className="text-xs text-ink-faint mb-3">
                    Metrics on the identical case set where every requested method produced a valid prediction
                    (abstentions excluded). Distinct from per-method full-subset metrics above.
                  </p>
                  {Object.entries(results.common_subset_by_split).map(([split, comp]) => (
                    <div key={split} className="mb-4 pl-3 border-l-2 border-wine/40 last:mb-0">
                      <div className="flex flex-wrap gap-2 mb-2 items-center">
                        <span className="text-xs font-semibold uppercase tracking-wider text-wine">
                          {splitLabel(split)}
                        </span>
                        <Badge>{comp.n_common} common cases</Badge>
                      </div>
                      <p className="text-[10px] mono text-ink-faint mb-2">case ids: {comp.common_case_ids.join(", ")}</p>
                      <table className="data w-full text-xs">
                        <thead>
                          <tr>
                            <th>Method</th>
                            <th>Accuracy</th>
                            <th>Macro-F1</th>
                            <th>Weighted-F1</th>
                            <th>n evaluated</th>
                            <th>Provisional</th>
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(comp.per_method).map(([mname, pm]) => (
                            <tr key={mname}>
                              <td className="text-[11px] font-semibold">{methodLabel(mname)}</td>
                              <td className="mono text-[11px]">{fmtScore(pm.metrics?.accuracy)}</td>
                              <td className="mono text-[11px]">{fmtScore(pm.metrics?.macro_f1)}</td>
                              <td className="mono text-[11px]">{fmtScore(pm.metrics?.weighted_f1)}</td>
                              <td className="mono text-[11px]">{pm.n_evaluated_on_common}</td>
                              <td className="mono text-[11px]">{pm.n_provisional_on_common ?? 0}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ))}
                </div>
              )}

              {/* Confusion matrices */}
              <div className="mt-4">
                <Collapsible title="Confusion matrices (per method, per split)">
                  <div className="space-y-4">
                    {methodKeys.map((k) =>
                      splits.map((split) => {
                        const cm = methods[k]?.by_split?.[split]?.metrics?.confusion_matrix;
                        if (!cm) return null;
                        return (
                          <div key={`${k}-${split}`}>
                            <p className="text-xs font-semibold mb-1">
                              {methodLabel(k)} — {splitLabel(split)}
                            </p>
                            <table className="data w-auto text-[11px]">
                              <thead>
                                <tr>
                                  <th>pred \ expert</th>
                                  {cm.labels.map((l) => (
                                    <th key={l}>{l.replace(/_/g, " ")}</th>
                                  ))}
                                </tr>
                              </thead>
                              <tbody>
                                {cm.matrix.map((row, i) => (
                                  <tr key={i}>
                                    <td className="mono">{cm.labels[i].replace(/_/g, " ")}</td>
                                    {row.map((cell, j) => (
                                      <td key={j} className={`mono text-center ${i === j ? "font-semibold text-sage" : ""}`}>
                                        {cell}
                                      </td>
                                    ))}
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          </div>
                        );
                      })
                    )}
                  </div>
                </Collapsible>
              </div>
            </Card>
          )}
        </div>
      )}

      {runDetail && !results && !opening && (
        <EmptyState message="This run has no stored results payload (legacy snapshot)." />
      )}
    </div>
  );
}
