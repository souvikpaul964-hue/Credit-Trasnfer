import { FormEvent, useEffect, useState } from "react";
import { api, PolicyRule, publicApi, StudentCase } from "../lib/api";
import { Badge, Button, Card, EmptyState, ErrorNote, Field, PageHeader, StatusBadge, inputCls } from "../components/ui";

export default function Policies() {
  const [rules, setRules] = useState<PolicyRule[]>([]);
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [caseId, setCaseId] = useState("");
  const [evalResult, setEvalResult] = useState<any>(null);
  const [err, setErr] = useState("");
  const [editingId, setEditingId] = useState<number | null>(null);
  const [form, setForm] = useState({
    rule_code: "",
    name: "",
    description: "",
    source_reference: "",
    rule_type: "min_grade",
    institution: "",
    programme: "",
    version: "1",
    mandatory: true,
    enabled: true,
    is_illustrative_demo: false,
  });
  // Type-specific configuration fields (built into the rule config object
  // on submit — staff never edit raw JSON).
  const [cfg, setCfg] = useState({
    min_grade: "",
    max_credits: "",
    codes: "",
    min_credits: "",
    max_age: "",
    keywords: "",
    on_match: "review",
  });
  const [scopeOptions, setScopeOptions] = useState<{ institutions: string[]; programmes: string[] }>({
    institutions: [],
    programmes: [],
  });

  const load = () => {
    api.get<PolicyRule[]>("/policies").then(setRules).catch((e) => setErr(e.message));
    api.get<StudentCase[]>("/students").then(setCases);
  };
  useEffect(load, []);
  useEffect(() => {
    publicApi
      .programmes()
      .then((r) =>
        setScopeOptions({
          institutions: [...new Set(r.programmes.map((p) => p.university).filter(Boolean) as string[])],
          programmes: [...new Set(r.programmes.map((p) => p.programme_name))],
        }),
      )
      .catch(() => undefined);
  }, []);

  const buildConfig = (): Record<string, unknown> => {
    const codes = cfg.codes.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean);
    const keywords = cfg.keywords.split(",").map((s) => s.trim()).filter(Boolean);
    switch (form.rule_type) {
      case "min_grade":
        return { min_grade: cfg.min_grade.trim().toUpperCase() };
      case "max_transfer_credits":
        return { max_credits: Number(cfg.max_credits) };
      case "compulsory_courses":
        return { compulsory_course_codes: codes };
      case "prerequisite":
        return { prerequisites: codes.join(",") };
      case "residency":
        return { min_credits_at_target: Number(cfg.min_credits) };
      case "course_age":
        return { max_age_years: Number(cfg.max_age) };
      case "programme_restriction":
        return { restricted_keywords: keywords, on_match: cfg.on_match };
      default:
        return {};
    }
  };

  const validateConfig = (): string | null => {
    const c = buildConfig();
    if (form.rule_type === "min_grade" && !c.min_grade) return "Enter the minimum grade symbol from the established grading scale.";
    if (form.rule_type === "max_transfer_credits" && !(Number(cfg.max_credits) >= 0)) return "Enter the maximum transfer credits (0 or more).";
    if (form.rule_type === "compulsory_courses" && !(c.compulsory_course_codes as string[]).length) return "List at least one compulsory course code.";
    if (form.rule_type === "prerequisite" && !cfg.codes.trim()) return "List at least one prerequisite course code.";
    if (form.rule_type === "residency" && !(Number(cfg.min_credits) >= 0)) return "Enter the minimum credits required at the target institution.";
    if (form.rule_type === "course_age" && !(Number(cfg.max_age) >= 0)) return "Enter the maximum course age in years.";
    if (form.rule_type === "programme_restriction" && !(c.restricted_keywords as string[]).length) return "Enter at least one restricted keyword.";
    return null;
  };

  const cancelEdit = () => {
    setEditingId(null);
    setForm({
      rule_code: "", name: "", description: "", source_reference: "",
      rule_type: "min_grade", institution: "", programme: "", version: "1",
      mandatory: true, enabled: true, is_illustrative_demo: false,
    });
    setCfg({
      min_grade: "", max_credits: "", codes: "", min_credits: "",
      max_age: "", keywords: "", on_match: "review",
    });
  };

  const startEdit = (r: PolicyRule) => {
    let config: any = {};
    try {
      config = JSON.parse(r.config_json || "{}");
    } catch {
      config = {};
    }
    setEditingId(r.id);
    setForm({
      rule_code: r.rule_code,
      name: r.name,
      description: r.description ?? "",
      source_reference: r.source_reference ?? "",
      rule_type: r.rule_type,
      institution: r.institution ?? "",
      programme: r.programme ?? "",
      version: r.version,
      mandatory: r.mandatory,
      enabled: r.enabled,
      is_illustrative_demo: r.is_illustrative_demo,
    });
    setCfg({
      min_grade: String(config.min_grade ?? ""),
      max_credits: config.max_credits != null ? String(config.max_credits) : "",
      codes:
        r.rule_type === "compulsory_courses"
          ? ((config.compulsory_course_codes as string[] | undefined) ?? []).join("\n")
          : String(config.prerequisites ?? ""),
      min_credits:
        config.min_credits_at_target != null ? String(config.min_credits_at_target) : "",
      max_age: config.max_age_years != null ? String(config.max_age_years) : "",
      keywords: ((config.restricted_keywords as string[] | undefined) ?? []).join(", "),
      on_match: String(config.on_match ?? "review"),
    });
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setErr("");
    const invalid = validateConfig();
    if (invalid) {
      setErr(invalid);
      return;
    }
    try {
      if (editingId !== null) {
        await api.patch(`/policies/${editingId}`, {
          ...form,
          config: buildConfig(),
        });
        cancelEdit();
      } else {
        await api.post("/policies", {
          ...form,
          config: buildConfig(),
        });
        setForm({ ...form, rule_code: "", name: "" });
      }
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const removeRule = async (r: PolicyRule) => {
    if (!window.confirm(`Delete policy rule ${r.rule_code}? Existing analyses will be marked stale.`)) return;
    setErr("");
    try {
      await api.del(`/policies/${r.id}`);
      if (editingId === r.id) cancelEdit();
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const toggle = async (r: PolicyRule) => {
    let config: any = {};
    try {
      config = JSON.parse(r.config_json || "{}");
    } catch {
      /* keep */
    }
    setErr("");
    try {
      await api.patch(`/policies/${r.id}`, {
        rule_code: r.rule_code,
        name: r.name,
        description: r.description,
        institution: r.institution,
        programme: r.programme,
        rule_type: r.rule_type,
        config,
        version: r.version,
        enabled: !r.enabled,
        mandatory: r.mandatory,
        source_reference: r.source_reference,
        is_illustrative_demo: r.is_illustrative_demo,
      });
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const evaluate = async () => {
    if (!caseId) return;
    setErr("");
    try {
      setEvalResult(await api.post(`/policies/evaluate/${caseId}`));
    } catch (e: any) {
      setErr(e.message);
    }
  };

  return (
    <div>
      <PageHeader
        title="Policy Management"
        subtitle="Independent eligibility gate. A high Equation 5 score can never override a failed mandatory rule. Rules are scoped per institution and programme — verify against official policy documents before real use."
      />
      {err && <ErrorNote message={err} />}

      <div className="grid lg:grid-cols-3 gap-6">
        <Card title="Rules">
          <div className="space-y-3">
            {rules.length === 0 ? (
              <EmptyState message="No policy rules are loaded for this version." />
            ) : rules.map((r) => (
              <div key={r.id} className="border border-rule rounded-sm p-3 text-xs">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <span className="mono font-semibold">{r.rule_code}</span> — {r.name}
                    <span className="text-ink-faint"> · v{r.version}
                      {r.institution ? ` · ${r.institution}` : " · any institution"}
                      {r.programme ? ` · ${r.programme}` : ""}
                    </span>
                    <div className="mt-1 flex flex-wrap gap-1">
                      <Badge>{r.rule_type}</Badge>
                      {r.mandatory && <Badge tone="danger">mandatory</Badge>}
                      <Badge tone={r.enabled ? "success" : "neutral"}>{r.enabled ? "Active (enabled)" : "Disabled"}</Badge>
                      {r.is_illustrative_demo && <Badge tone="warn">illustrative</Badge>}
                    </div>
                  </div>
                  <div className="flex flex-col gap-1 shrink-0">
                    <button
                      className="text-wine hover:underline min-h-[44px]"
                      aria-pressed={r.enabled}
                      onClick={() => toggle(r)}
                    >
                      {r.enabled ? "disable" : "enable"}
                    </button>
                    <button className="text-wine hover:underline min-h-[44px]" onClick={() => startEdit(r)}>
                      edit
                    </button>
                    <button className="text-wine hover:underline min-h-[44px]" onClick={() => removeRule(r)}>
                      delete
                    </button>
                  </div>
                </div>
                <p className="text-ink-faint mt-2 mono">{r.config_json}</p>
                {r.source_reference && <p className="text-ink-faint mt-1 italic">{r.source_reference}</p>}
              </div>
            ))}
          </div>
        </Card>

        <Card title={editingId !== null ? "Edit rule" : "New rule"}>
          <form onSubmit={create}>
            <Field label="Rule code">
              <input className={inputCls} value={form.rule_code} onChange={(e) => setForm({ ...form, rule_code: e.target.value })} required />
            </Field>
            <Field label="Name">
              <input className={inputCls} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required />
            </Field>
            <Field label="Description" hint="What this rule checks and why (optional)">
              <input className={inputCls} value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </Field>
            <Field label="Source reference" hint="Official policy document / notification this rule comes from (optional — never invent one)">
              <input className={inputCls} value={form.source_reference} onChange={(e) => setForm({ ...form, source_reference: e.target.value })} />
            </Field>
            <Field label="Type">
              <select className={inputCls} value={form.rule_type} onChange={(e) => setForm({ ...form, rule_type: e.target.value })}>
                {["min_grade", "max_transfer_credits", "compulsory_courses", "prerequisite", "residency", "course_age", "evidence_required", "programme_restriction"].map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Institution scope" hint="Must match the case institution to apply">
              <select className={inputCls} value={form.institution} onChange={(e) => setForm({ ...form, institution: e.target.value })}>
                <option value="">Any institution</option>
                {scopeOptions.institutions.map((n) => (
                  <option key={n} value={n}>{n}</option>
                ))}
              </select>
            </Field>
            <Field label="Programme scope" hint="Optional — leave blank for all programmes">
              <select className={inputCls} value={form.programme} onChange={(e) => setForm({ ...form, programme: e.target.value })}>
                <option value="">Any programme</option>
                {scopeOptions.programmes.map((n) => (
                  <option key={n} value={n}>{n}</option>
                ))}
              </select>
            </Field>
            <Field label="Version" hint="Bumped automatically when an active rule changes">
              <input className={inputCls} value={form.version} onChange={(e) => setForm({ ...form, version: e.target.value })} required />
            </Field>
            {form.rule_type === "min_grade" && (
              <Field label="Minimum grade" hint="A symbol from the established grading scale (Settings). Without an established scale this rule stays insufficient_information.">
                <input className={inputCls} value={cfg.min_grade} onChange={(e) => setCfg({ ...cfg, min_grade: e.target.value })} required />
              </Field>
            )}
            {form.rule_type === "max_transfer_credits" && (
              <Field label="Maximum transfer credits">
                <input type="number" min="0" step="any" className={inputCls} value={cfg.max_credits} onChange={(e) => setCfg({ ...cfg, max_credits: e.target.value })} required />
              </Field>
            )}
            {form.rule_type === "compulsory_courses" && (
              <Field label="Compulsory course codes" hint="One per line or comma-separated, exactly as stored in the curriculum">
                <textarea className={inputCls} rows={3} value={cfg.codes} onChange={(e) => setCfg({ ...cfg, codes: e.target.value })} required />
              </Field>
            )}
            {form.rule_type === "prerequisite" && (
              <Field label="Prerequisite course codes" hint="Codes a student must already have completed (verified)">
                <textarea className={inputCls} rows={2} value={cfg.codes} onChange={(e) => setCfg({ ...cfg, codes: e.target.value })} required />
              </Field>
            )}
            {form.rule_type === "residency" && (
              <Field label="Minimum credits at target institution">
                <input type="number" min="0" step="any" className={inputCls} value={cfg.min_credits} onChange={(e) => setCfg({ ...cfg, min_credits: e.target.value })} required />
              </Field>
            )}
            {form.rule_type === "course_age" && (
              <Field label="Maximum course age (years)">
                <input type="number" min="0" step="1" className={inputCls} value={cfg.max_age} onChange={(e) => setCfg({ ...cfg, max_age: e.target.value })} required />
              </Field>
            )}
            {form.rule_type === "programme_restriction" && (
              <>
                <Field label="Restricted keywords" hint="Comma-separated; matched against the programme name">
                  <input className={inputCls} value={cfg.keywords} onChange={(e) => setCfg({ ...cfg, keywords: e.target.value })} required />
                </Field>
                <Field label="On match">
                  <select className={inputCls} value={cfg.on_match} onChange={(e) => setCfg({ ...cfg, on_match: e.target.value })}>
                    <option value="review">Send for review</option>
                    <option value="fail">Fail the rule</option>
                  </select>
                </Field>
              </>
            )}
            {form.rule_type === "evidence_required" && (
              <p className="text-xs text-ink-faint">
                This rule needs no parameters: it passes only when the student
                has verified academic records on file.
              </p>
            )}
            <label className="flex items-center gap-2 text-sm mb-2 min-h-[44px]">
              <input type="checkbox" checked={form.mandatory} onChange={(e) => setForm({ ...form, mandatory: e.target.checked })} /> Mandatory
            </label>
            <label className="flex items-center gap-2 text-sm mb-2 min-h-[44px]">
              <input type="checkbox" checked={form.is_illustrative_demo} onChange={(e) => setForm({ ...form, is_illustrative_demo: e.target.checked })} /> Illustrative/demo rule (not an official institutional rule)
            </label>
            <div className="flex flex-wrap gap-2">
              <Button type="submit">{editingId !== null ? "Save changes" : "Add rule"}</Button>
              {editingId !== null && (
                <Button variant="ghost" onClick={cancelEdit}>Cancel edit</Button>
              )}
            </div>
          </form>
        </Card>

        <Card title="Evaluate a case">
          <Field label="Case">
            <select className={inputCls} value={caseId} onChange={(e) => setCaseId(e.target.value)}>
              <option value="">Select…</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code}
                </option>
              ))}
            </select>
          </Field>
          <Button onClick={evaluate} disabled={!caseId}>
            Run policy check
          </Button>
          {evalResult && (
            <div className="mt-4">
              <p className="mb-2">
                Overall: <StatusBadge value={evalResult.overall_status} />
              </p>
              <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Rule</th>
                    <th>Status</th>
                    <th>Why</th>
                  </tr>
                </thead>
                <tbody>
                  {evalResult.results.map((r: any) => (
                    <tr key={r.rule_code}>
                      <td className="mono text-xs">{r.rule_code}</td>
                      <td>
                        <StatusBadge value={r.status} />
                      </td>
                      <td className="text-[11px]">{r.explanation}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              </div>
              {evalResult.blocking_failures?.length > 0 && (
                <p className="text-xs text-danger mt-2">
                  Blocking mandatory failures: {evalResult.blocking_failures.join(", ")}
                </p>
              )}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}
