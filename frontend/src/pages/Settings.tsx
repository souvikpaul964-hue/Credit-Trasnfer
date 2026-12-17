import { useEffect, useState } from "react";
import { api, SystemStatus } from "../lib/api";
import { Badge, Button, Card, ErrorNote, Field, PageHeader, SuccessNote, inputCls } from "../components/ui";

export default function SettingsPage() {
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [weights, setWeights] = useState<Record<string, number>>({
    w_s: 0.3,
    w_lo: 0.3,
    w_c: 0.1,
    w_w: 0.1,
    w_p: 0.2,
  });
  const [bands, setBands] = useState({ eq: 0.8, partial: 0.55 });
  const [coverageThreshold, setCoverageThreshold] = useState(0.75);
  const [mode, setMode] = useState("strict");
  const [partialPolicy, setPartialPolicy] = useState("treat_as_not_covered");
  const [alternativePathwaysText, setAlternativePathwaysText] = useState("[]");
  const [assessmentMechanismsText, setAssessmentMechanismsText] = useState("[]");
  const [allocationRulesText, setAllocationRulesText] = useState("[]");
  const [allocForm, setAllocForm] = useState({
    code: "", title: "", institutions: "", programmes: "", active: true,
  });
  // Phase 7 §18: structured add-forms append validated entries to the JSON
  // lists below — administration never requires hand-editing JSON or SQL.
  const [altForm, setAltForm] = useState({ code: "", title: "", additional: false, active: true });
  const [mechForm, setMechForm] = useState({
    code: "", title: "", assessment_type: "practical",
    competency_codes: "", rubric: "", required_score: "", active: true,
  });

  const appendToListText = (
    text: string,
    entry: Record<string, unknown>,
    apply: (next: string) => void,
  ) => {
    let list: unknown[];
    try {
      list = JSON.parse(text);
    } catch {
      setErr("Fix the JSON above first, then add entries. Nothing was changed.");
      return;
    }
    if (!Array.isArray(list)) {
      setErr("The list above must be a JSON array before entries can be added.");
      return;
    }
    apply(JSON.stringify([...list, entry], null, 2));
    setErr("");
    setOk("Entry added to the list — review it, then save this configuration.");
  };

  const addAlternativeFromForm = () => {
    if (!altForm.code.trim() || !altForm.title.trim()) {
      setErr("Alternative pathway needs a code and a title. Nothing was added.");
      return;
    }
    appendToListText(
      alternativePathwaysText,
      {
        code: altForm.code.trim(),
        title: altForm.title.trim(),
        required_additional_learning: altForm.additional,
        active: altForm.active,
      },
      setAlternativePathwaysText,
    );
    setAltForm({ code: "", title: "", additional: false, active: true });
  };

  const addMechanismFromForm = () => {
    const codes = mechForm.competency_codes.split(",").map((c) => c.trim()).filter(Boolean);
    const score = mechForm.required_score.trim() === "" ? null : Number(mechForm.required_score);
    if (!mechForm.code.trim() || !mechForm.title.trim() || codes.length === 0) {
      setErr("Assessment mechanism needs code, title and at least one competency code. Nothing was added.");
      return;
    }
    if (!mechForm.rubric.trim() && score === null) {
      setErr("Assessment mechanism needs authorized criteria (rubric and/or required score). Nothing was added.");
      return;
    }
    if (score !== null && (!Number.isFinite(score) || score < 0)) {
      setErr("Required score must be a non-negative number. Nothing was added.");
      return;
    }
    appendToListText(
      assessmentMechanismsText,
      {
        code: mechForm.code.trim(),
        title: mechForm.title.trim(),
        assessment_type: mechForm.assessment_type,
        competency_codes: codes,
        ...(mechForm.rubric.trim() ? { rubric: mechForm.rubric.trim() } : {}),
        ...(score !== null ? { required_score: score } : {}),
        active: mechForm.active,
      },
      setAssessmentMechanismsText,
    );
    setMechForm({
      code: "", title: "", assessment_type: "practical",
      competency_codes: "", rubric: "", required_score: "", active: true,
    });
  };
  const addAllocationRuleFromForm = () => {
    if (!allocForm.code.trim() || !allocForm.title.trim()) {
      setErr("Allocation rule needs a code and a title. Nothing was added.");
      return;
    }
    const institutions = allocForm.institutions.split(",").map((c) => c.trim()).filter(Boolean);
    const programmes = allocForm.programmes.split(",").map((c) => c.trim()).filter(Boolean);
    appendToListText(
      allocationRulesText,
      {
        code: allocForm.code.trim(),
        title: allocForm.title.trim(),
        ...(institutions.length ? { applicable_institutions: institutions } : {}),
        ...(programmes.length ? { applicable_programmes: programmes } : {}),
        justification_required: true,
        active: allocForm.active,
      },
      setAllocationRulesText,
    );
    setAllocForm({ code: "", title: "", institutions: "", programmes: "", active: true });
  };

  const saveAllocationRules = async () => {
    setErr("");
    setOk("");
    let parsed: unknown;
    try {
      parsed = JSON.parse(allocationRulesText);
    } catch {
      setErr("Allocation rules must be a valid JSON array. Nothing was saved.");
      return;
    }
    if (!Array.isArray(parsed)) {
      setErr("Allocation rules must be a JSON array. Nothing was saved.");
      return;
    }
    try {
      await api.post("/settings/shared_source_allocation_rules", { value: parsed });
      setOk("Shared-source allocation rules saved — recorded in the settings revision history.");
    } catch (e: any) {
      setErr(e.message || "Could not save allocation rules.");
    }
  };

  const [pathwayLoadError, setPathwayLoadError] = useState("");
  const [pathwayLoadComplete, setPathwayLoadComplete] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");

  // ----- Grading scale (Phase 2: authorized configuration, never invented)
  const [scaleEstablished, setScaleEstablished] = useState(false);
  const [scaleRows, setScaleRows] = useState<{ grade: string; points: string; fail: boolean }[]>([
    { grade: "", points: "", fail: false },
  ]);
  const [scaleState, setScaleState] = useState<"none" | "unestablished" | "established">("none");

  const [scaleLoadError, setScaleLoadError] = useState("");

  useEffect(() => {
    api.get<SystemStatus>("/system/status").then(setStatus).catch(() => undefined);
    api
      .get<any[]>("/settings")
      .then((rows) => {
        // Load the other editable settings too (previously the form kept
        // its init defaults and would overwrite stored values on save).
        const byKey = (k: string) => rows.find((r) => r.key === k)?.value;
        const w = byKey("equivalence_weights");
        if (w && typeof w === "object") setWeights((prev) => ({ ...prev, ...w }));
        const m = byKey("equivalence_mode");
        if (typeof m === "string" && m) setMode(m);
        const ct = byKey("coverage_threshold");
        if (typeof ct === "number") setCoverageThreshold(ct);
        const pp = byKey("partial_policy");
        if (typeof pp === "string" && pp) setPartialPolicy(pp);
        const db = byKey("decision_bands");
        if (db && typeof db === "object") {
          if (typeof db.equivalent_threshold === "number")
            setBands((b) => ({ ...b, eq: db.equivalent_threshold }));
          if (typeof db.partial_threshold === "number")
            setBands((b) => ({ ...b, partial: db.partial_threshold }));
        }

        const alternativePathways = byKey("alternative_pathways");
        if (Array.isArray(alternativePathways)) {
          setAlternativePathwaysText(JSON.stringify(alternativePathways, null, 2));
        } else {
          setPathwayLoadError("Failed to load alternative pathways configuration.");
        }
        const assessmentMechanisms = byKey("competency_assessment_mechanisms");
        if (Array.isArray(assessmentMechanisms)) {
          setAssessmentMechanismsText(JSON.stringify(assessmentMechanisms, null, 2));
        } else {
          setPathwayLoadError("Failed to load competency assessment mechanisms configuration.");
        }
        const allocationRules = byKey("shared_source_allocation_rules");
        if (Array.isArray(allocationRules)) {
          setAllocationRulesText(JSON.stringify(allocationRules, null, 2));
        }
        setPathwayLoadComplete(true);

        const gs = rows.find((r) => r.key === "grading_scale");
        const value = gs?.value;
        const points = value?.points;
        const hasPoints = points && typeof points === "object" && Object.keys(points).length > 0;
        if (!hasPoints) {
          // No stored grades (incl. the {established:false} default):
          // honestly "Not configured", rows stay blank.
          setScaleState("none");
          setScaleEstablished(false);
          return;
        }
        // Load recorded rows even when not established, so re-saving can
        // never silently wipe a recorded-but-unestablished scale.
        const fails = new Set<string>(
          (value.fail_grades ?? []).map((g: string) => String(g).toUpperCase())
        );
        setScaleRows(
          Object.entries(points).map(([grade, pts]) => ({
            grade,
            points: String(pts),
            fail: fails.has(grade.toUpperCase()),
          }))
        );
        if (value.established) {
          setScaleState("established");
          setScaleEstablished(true);
        } else {
          setScaleState("unestablished");
          setScaleEstablished(false);
        }
      })
      .catch(() => {
        setScaleLoadError(
          "Could not load institution settings (administrator access required). Current configuration cannot be shown here."
        );
      });
  }, []);

  const saveGradingScale = async () => {
    setErr("");
    setOk("");
    const points: Record<string, number> = {};
    const failGrades: string[] = [];
    const seen = new Set<string>();
    for (const row of scaleRows) {
      const g = row.grade.trim().toUpperCase();
      const p = Number(row.points);
      if (!g) {
        setErr("Every grading-scale row needs a grade symbol (or remove the empty row).");
        return;
      }
      if (seen.has(g)) {
        setErr(`Duplicate grade symbol “${g}” in the grading scale.`);
        return;
      }
      seen.add(g);
      if (Number.isNaN(p) || p < 0 || p > 20) {
        setErr(`Grade “${g}” needs points between 0 and 20.`);
        return;
      }
      points[g] = p;
      if (row.fail) failGrades.push(g);
    }
    if (scaleEstablished && Object.keys(points).length === 0) {
      setErr("An established grading scale needs at least one grade.");
      return;
    }
    try {
      await api.post("/settings/grading_scale", {
        value: { established: scaleEstablished, points, fail_grades: failGrades },
      });
      setScaleState(scaleEstablished ? "established" : "unestablished");
      setOk(
        scaleEstablished
          ? "Grading scale established. SGPA and verified earned credits now use it."
          : "Grading scale marked not established. SGPA/verified credits remain unavailable until an authorized scale is established."
      );
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const savePathwayConfiguration = async () => {
    setErr("");
    setOk("");
    if (!pathwayLoadComplete) {
      setErr("Pathway configuration not loaded yet. Please wait or refresh the page.");
      return;
    }
    if (pathwayLoadError) {
      setErr("Previous load failed; refusing to save to avoid overwriting with defaults. Refresh to retry.");
      return;
    }
    try {
      const alternatives = JSON.parse(alternativePathwaysText);
      const mechanisms = JSON.parse(assessmentMechanismsText);
      if (!Array.isArray(alternatives) || !Array.isArray(mechanisms)) {
        setErr("Both pathway settings must be JSON arrays. Your text was left unchanged.");
        return;
      }
      // Atomic combined save: both lists are validated, then committed once.
      // A rejected second list can never leave the first half-saved.
      await api.post("/settings/pathway-configuration", {
        alternative_pathways: alternatives,
        competency_assessment_mechanisms: mechanisms,
      });
      setOk(
        "Saved. Pathway and assessment configuration now applies only where its recorded scope matches.",
      );
    } catch (e: any) {
      setErr(
        e instanceof SyntaxError
          ? "Check the JSON syntax. Your text was left unchanged."
          : e.message || "Could not save pathway configuration.",
      );
    }
  };

  const weightSum = Object.values(weights).reduce((a, b) => a + (Number(b) || 0), 0);

  const save = async () => {
    setErr("");
    setOk("");
    if (Object.values(weights).some((v) => Number(v) < 0) || weightSum <= 0) {
      setErr("Weights must be non-negative with a positive sum.");
      return;
    }
    try {
      const normalised: Record<string, number> = {};
      for (const [k, v] of Object.entries(weights)) normalised[k] = Number(v) / weightSum;
      await api.post("/settings/equivalence_weights", { value: normalised });
      await api.post("/settings/equivalence_mode", { value: mode });
      await api.post("/settings/coverage_threshold", { value: coverageThreshold });
      await api.post("/settings/partial_policy", { value: partialPolicy });
      await api.post("/settings/decision_bands", {
        value: { equivalent_threshold: bands.eq, partial_threshold: bands.partial, unvalidated: true },
      });
      setOk(`Saved. Effective weights (sum=1): ${JSON.stringify(normalised)} — unvalidated prototype defaults.`);
    } catch (e: any) {
      setErr(e.message);
    }
  };

  return (
    <div>
      <PageHeader
        title="Settings"
        subtitle="Configurable weights, decision bands, coverage threshold and model mode. All defaults are illustrative and unvalidated."
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      <div className="grid lg:grid-cols-3 gap-6">
        <Card title="Model status">
          {status ? (
            <div className="text-sm space-y-2">
              <p>
                Active method:{" "}
                <Badge tone={status.model_available ? "success" : "warn"}>{status.semantic_method}</Badge>
              </p>
              <p className="mono text-xs">model: {status.model_name || "none (lexical fallback)"}</p>
              {status.sbert_import_error && (
                <p className="text-xs text-danger mono break-all">{status.sbert_import_error}</p>
              )}
              <p className="text-xs text-ink-faint">{status.demo_data_notice}</p>
              <p className="text-xs text-ink-faint">{status.disclaimer}</p>
            </div>
          ) : (
            <p className="text-sm text-ink-faint">API unavailable.</p>
          )}
        </Card>

        <Card title="Equation 5 weights" className="lg:col-span-2">
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2 mb-2">
            {Object.entries(weights).map(([k, v]) => (
              <Field key={k} label={k}>
                <input
                  type="number"
                  step="0.05"
                  min="0"
                  className={inputCls}
                  value={v}
                  onChange={(e) => setWeights({ ...weights, [k]: Number(e.target.value) })}
                />
              </Field>
            ))}
          </div>
          <p className="text-xs mb-4 mono">
            raw sum = {weightSum.toFixed(4)} → effective ={" "}
            {weightSum > 0
              ? Object.entries(weights)
                  .map(([k, v]) => `${k}:${((v as number) / weightSum).toFixed(3)}`)
                  .join(" ")
              : "—"}
          </p>

          <div className="grid md:grid-cols-3 gap-3">
            <Field label="Eq. 5 mode" hint="strict blocks score when components missing">
              <select className={inputCls} value={mode} onChange={(e) => setMode(e.target.value)}>
                <option value="strict">strict (default)</option>
                <option value="partial">partial (provisional)</option>
              </select>
            </Field>
            <Field label="Coverage threshold (Eq. 3 auto)">
              <input type="number" step="0.05" min="0" max="1" className={inputCls} value={coverageThreshold} onChange={(e) => setCoverageThreshold(Number(e.target.value))} />
            </Field>
            <Field label="Partial policy (extension)">
              <select className={inputCls} value={partialPolicy} onChange={(e) => setPartialPolicy(e.target.value)}>
                <option value="treat_as_not_covered">treat_as_not_covered (default)</option>
                <option value="treat_as_covered">treat_as_covered</option>
                <option value="require_review">require_review</option>
              </select>
            </Field>
          </div>

          <div className="grid grid-cols-2 gap-3 mt-2">
            <Field label="Decision band: equivalent ≥" hint="unvalidated warning shown to users">
              <input type="number" step="0.05" className={inputCls} value={bands.eq} onChange={(e) => setBands({ ...bands, eq: Number(e.target.value) })} />
            </Field>
            <Field label="Decision band: partial ≥">
              <input type="number" step="0.05" className={inputCls} value={bands.partial} onChange={(e) => setBands({ ...bands, partial: Number(e.target.value) })} />
            </Field>
          </div>

          <Button onClick={save}>Save settings</Button>
          <p className="text-xs text-ink-faint mt-3">
            Calibrate weights/thresholds using development + validation data only — never the held-out test split.
          </p>
        </Card>

        <Card title="Institutional grading scale" className="lg:col-span-3">
          <p className="text-sm text-ink-soft mb-1">
            Status:{" "}
            <Badge tone={scaleState === "established" ? "success" : "warn"}>
              {scaleState === "established"
                ? "Active — established by an administrator"
                : scaleState === "unestablished"
                  ? "Incomplete — recorded but not established"
                  : "Not configured"}
            </Badge>
          </p>
          {scaleLoadError && <ErrorNote message={scaleLoadError} />}
          <p className="text-xs text-ink-faint mb-3">
            Nothing is pre-filled with assumed university rules. SGPA/CGPA and
            verified earned credits stay unavailable until an authorized
            administrator establishes a scale here. Enter the institution's
            own grade symbols, points, and which grades fail.
          </p>
          <div className="space-y-2 max-w-2xl">
            {scaleRows.map((row, i) => (
              <div key={i} className="flex flex-wrap items-end gap-2">
                <Field label="Grade symbol">
                  <input
                    className={inputCls}
                    value={row.grade}
                    aria-label={`Grade symbol row ${i + 1}`}
                    onChange={(e) =>
                      setScaleRows(scaleRows.map((r, j) => (j === i ? { ...r, grade: e.target.value } : r)))
                    }
                  />
                </Field>
                <Field label="Points">
                  <input
                    type="number"
                    step="0.1"
                    min="0"
                    max="20"
                    className={inputCls}
                    value={row.points}
                    aria-label={`Points row ${i + 1}`}
                    onChange={(e) =>
                      setScaleRows(scaleRows.map((r, j) => (j === i ? { ...r, points: e.target.value } : r)))
                    }
                  />
                </Field>
                <label className="flex items-center gap-2 text-sm pb-2 min-h-[44px]">
                  <input
                    type="checkbox"
                    checked={row.fail}
                    aria-label={`Failing grade row ${i + 1}`}
                    onChange={(e) =>
                      setScaleRows(scaleRows.map((r, j) => (j === i ? { ...r, fail: e.target.checked } : r)))
                    }
                  />
                  Failing grade
                </label>
                <Button
                  variant="ghost"
                  onClick={() => setScaleRows(scaleRows.filter((_, j) => j !== i))}
                  aria-label={`Remove grade row ${i + 1}`}
                >
                  Remove
                </Button>
              </div>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-3 mt-3">
            <Button
              variant="ghost"
              onClick={() => setScaleRows([...scaleRows, { grade: "", points: "", fail: false }])}
            >
              Add grade
            </Button>
            <label className="flex items-center gap-2 text-sm min-h-[44px]">
              <input
                type="checkbox"
                checked={scaleEstablished}
                onChange={(e) => setScaleEstablished(e.target.checked)}
              />
              Established (authorized institutional scale)
            </label>
            <Button onClick={saveGradingScale}>Save grading scale</Button>
          </div>
        </Card>

        <Card title="Authorized academic pathways" className="lg:col-span-3">
          <p className="text-sm text-ink-soft mb-4 max-w-3xl">
            These lists are the institution's authorization record. Empty means the
            route is unavailable. Scope fields are checked against the target
            curriculum before a route can affect feasibility or ranking.
          </p>
          {pathwayLoadError && <ErrorNote message={pathwayLoadError} />}
          {!pathwayLoadComplete && (
            <p className="text-xs text-ink-faint mb-2">Loading pathway configuration…</p>
          )}
          <div className="grid lg:grid-cols-2 gap-5">
            <Field
              label="Alternative pathways (JSON array)"
              hint="Each entry needs code, title and active. Optional scope: applicable_course_codes, applicable_curriculum_version_ids, applicable_institutions, applicable_programmes."
            >
              <textarea
                className={`${inputCls} font-mono text-xs`}
                rows={12}
                value={alternativePathwaysText}
                onChange={(e) => setAlternativePathwaysText(e.target.value)}
                aria-label="Alternative pathways JSON configuration"
                spellCheck={false}
                disabled={!pathwayLoadComplete}
              />
            </Field>
            <Field
              label="Competency assessment mechanisms (JSON array)"
              hint="Each entry needs code, title, assessment_type (theoretical or practical), competency_codes, authorized criteria (rubric and/or required_score) and active. The same optional scope fields apply."
            >
              <textarea
                className={`${inputCls} font-mono text-xs`}
                rows={12}
                value={assessmentMechanismsText}
                onChange={(e) => setAssessmentMechanismsText(e.target.value)}
                aria-label="Competency assessment mechanisms JSON configuration"
                spellCheck={false}
                disabled={!pathwayLoadComplete}
              />
            </Field>
          </div>
          <div className="grid lg:grid-cols-2 gap-5 mt-4">
            <div className="border border-rule rounded-sm p-3 space-y-2">
              <p className="text-xs font-semibold text-ink">Add an alternative pathway</p>
              <div className="grid grid-cols-2 gap-2">
                <Field label="Code">
                  <input className={inputCls} value={altForm.code} onChange={(e) => setAltForm({ ...altForm, code: e.target.value })} aria-label="Alternative pathway code" />
                </Field>
                <Field label="Title">
                  <input className={inputCls} value={altForm.title} onChange={(e) => setAltForm({ ...altForm, title: e.target.value })} aria-label="Alternative pathway title" />
                </Field>
              </div>
              <label className="flex items-center gap-2 text-xs text-ink-soft min-h-[44px]">
                <input type="checkbox" checked={altForm.additional} onChange={(e) => setAltForm({ ...altForm, additional: e.target.checked })} aria-label="Alternative requires additional learning" />
                Requires additional learning
              </label>
              <label className="flex items-center gap-2 text-xs text-ink-soft min-h-[44px]">
                <input type="checkbox" checked={altForm.active} onChange={(e) => setAltForm({ ...altForm, active: e.target.checked })} aria-label="Alternative pathway active" />
                Active
              </label>
              <Button onClick={addAlternativeFromForm} disabled={!pathwayLoadComplete}>
                Add alternative pathway
              </Button>
            </div>
            <div className="border border-rule rounded-sm p-3 space-y-2">
              <p className="text-xs font-semibold text-ink">Add an assessment mechanism</p>
              <div className="grid grid-cols-2 gap-2">
                <Field label="Code">
                  <input className={inputCls} value={mechForm.code} onChange={(e) => setMechForm({ ...mechForm, code: e.target.value })} aria-label="Assessment mechanism code" />
                </Field>
                <Field label="Title">
                  <input className={inputCls} value={mechForm.title} onChange={(e) => setMechForm({ ...mechForm, title: e.target.value })} aria-label="Assessment mechanism title" />
                </Field>
                <Field label="Type">
                  <select className={inputCls} value={mechForm.assessment_type} onChange={(e) => setMechForm({ ...mechForm, assessment_type: e.target.value })} aria-label="Assessment mechanism type">
                    <option value="practical">practical</option>
                    <option value="theoretical">theoretical</option>
                  </select>
                </Field>
                <Field label="Competency codes (comma separated)">
                  <input className={inputCls} value={mechForm.competency_codes} onChange={(e) => setMechForm({ ...mechForm, competency_codes: e.target.value })} aria-label="Mechanism competency codes" />
                </Field>
                <Field label="Rubric (criteria)">
                  <input className={inputCls} value={mechForm.rubric} onChange={(e) => setMechForm({ ...mechForm, rubric: e.target.value })} aria-label="Mechanism rubric" />
                </Field>
                <Field label="Required score">
                  <input className={inputCls} type="number" step="any" min="0" value={mechForm.required_score} onChange={(e) => setMechForm({ ...mechForm, required_score: e.target.value })} aria-label="Mechanism required score" />
                </Field>
              </div>
              <label className="flex items-center gap-2 text-xs text-ink-soft min-h-[44px]">
                <input type="checkbox" checked={mechForm.active} onChange={(e) => setMechForm({ ...mechForm, active: e.target.checked })} aria-label="Mechanism active" />
                Active
              </label>
              <Button onClick={addMechanismFromForm} disabled={!pathwayLoadComplete}>
                Add assessment mechanism
              </Button>
            </div>
          </div>
          <div className="grid lg:grid-cols-2 gap-5 mt-4">
            <Field
              label="Shared-source allocation rules (JSON array)"
              hint="Institution-authorized rules permitting one source course's credits to be split across targets. Empty means split allocation is unauthorized. Each entry needs code, title and an explicit active flag; optional scope: applicable_institutions, applicable_programmes, applicable_curriculum_version_ids."
            >
              <textarea
                className={`${inputCls} font-mono text-xs`}
                rows={8}
                value={allocationRulesText}
                onChange={(e) => setAllocationRulesText(e.target.value)}
                aria-label="Shared-source allocation rules JSON configuration"
                spellCheck={false}
                disabled={!pathwayLoadComplete}
              />
            </Field>
            <div className="border border-rule rounded-sm p-3 space-y-2">
              <p className="text-xs font-semibold text-ink">Add a shared-source allocation rule</p>
              <div className="grid grid-cols-2 gap-2">
                <Field label="Code">
                  <input className={inputCls} value={allocForm.code} onChange={(e) => setAllocForm({ ...allocForm, code: e.target.value })} aria-label="Allocation rule code" />
                </Field>
                <Field label="Title">
                  <input className={inputCls} value={allocForm.title} onChange={(e) => setAllocForm({ ...allocForm, title: e.target.value })} aria-label="Allocation rule title" />
                </Field>
                <Field label="Institutions (comma separated, optional)">
                  <input className={inputCls} value={allocForm.institutions} onChange={(e) => setAllocForm({ ...allocForm, institutions: e.target.value })} aria-label="Allocation rule institutions" />
                </Field>
                <Field label="Programmes (comma separated, optional)">
                  <input className={inputCls} value={allocForm.programmes} onChange={(e) => setAllocForm({ ...allocForm, programmes: e.target.value })} aria-label="Allocation rule programmes" />
                </Field>
              </div>
              <label className="flex items-center gap-2 text-xs text-ink-soft min-h-[44px]">
                <input type="checkbox" checked={allocForm.active} onChange={(e) => setAllocForm({ ...allocForm, active: e.target.checked })} aria-label="Allocation rule active" />
                Active
              </label>
              <Button onClick={addAllocationRuleFromForm} disabled={!pathwayLoadComplete}>
                Add allocation rule
              </Button>
            </div>
          </div>
          <div className="flex flex-wrap items-center gap-3 mt-4">
            <Button
              onClick={savePathwayConfiguration}
              disabled={!pathwayLoadComplete || !!pathwayLoadError}
            >
              Save pathway configuration
            </Button>
            <Button onClick={saveAllocationRules} disabled={!pathwayLoadComplete}>
              Save allocation rules
            </Button>
            <span className="text-xs text-ink-faint">
              Changes are recorded in the settings revision history.
            </span>
          </div>
        </Card>
      </div>
    </div>
  );
}
