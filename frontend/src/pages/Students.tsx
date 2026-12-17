import { FormEvent, useEffect, useState } from "react";
import { ArchiveRestore, Download, Plus, ShieldAlert, Trash2 } from "lucide-react";
import { api, studentsApi, StudentCase, SystemStatus } from "../lib/api";
import { Badge, Button, Card, EmptyState, ErrorNote, Field, InfoNote, PageHeader, StatusBadge, SuccessNote, inputCls } from "../components/ui";

const empty = {
  case_code: "",
  name_or_alias: "",
  previous_institution: "",
  target_institution: "",
  programme: "B.Tech Computer Science",
  discipline: "Computer Science",
  interruption_months: 0,
  status: "open",
};

export default function Students() {
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [form, setForm] = useState({ ...empty });
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [recFile, setRecFile] = useState<File | null>(null);
  const [purgeEnabled, setPurgeEnabled] = useState(false);
  const [showArchived, setShowArchived] = useState(true);

  const load = () => studentsApi.list().then(setCases).catch((e) => setErr(e.message));
  useEffect(() => {
    load();
    api
      .get<SystemStatus>("/system/status")
      .then((s) => setPurgeEnabled(Boolean(s?.case_purge_enabled)))
      .catch(() => setPurgeEnabled(false));
  }, []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setErr("");
    setOk("");
    try {
      await api.post("/students", {
        ...form,
        interruption_months: form.interruption_months ? Number(form.interruption_months) : null,
      });
      setForm({ ...empty });
      setOk("Case created.");
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  // Safe delete (archive): every academic record, evidence row, analysis and
  // recovery plan is kept and can be restored from this page.
  const archiveCase = async (c: StudentCase) => {
    const again = confirm(
      `Archive case ${c.case_code}?\n\n` +
        "Nothing is destroyed. The case is hidden from active work but keeps all of:\n" +
        "  • academic records and course mappings\n" +
        "  • marksheet evidence (grades, credits, pass status)\n" +
        "  • analysis results and recovery plans\n\n" +
        "To bring it back, tick \"Show archived case(s)\" below the table."
    );
    if (!again) return;
    setErr("");
    setOk("");
    try {
      await studentsApi.archive(c.id);
      setOk(
        `Case ${c.case_code} archived. Evidence preserved — restore it with ` +
          `"Show archived case(s)".`
      );
      setShowArchived(false);
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const restoreCase = async (c: StudentCase) => {
    setErr("");
    setOk("");
    try {
      await studentsApi.unarchive(c.id);
      setOk(`Case ${c.case_code} restored.`);
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  // Permanent destruction: removes the case, records, evidence, analyses and
  // recovery plans with no undo. Gated behind typing the exact case code.
  const purgeCase = async (c: StudentCase) => {
    if (!purgeEnabled) {
      setErr(
        "Permanent deletion is disabled on this server (ACADEMIC_ALLOW_CASE_PURGE=0). Use Archive instead."
      );
      return;
    }
    const warned = confirm(
      `PERMANENTLY DELETE case ${c.case_code}?\n\n` +
        "This destroys, with no undo and no backup:\n" +
        "  • the case itself\n" +
        "  • all academic records and course mappings\n" +
        "  • all marksheet evidence (grades, credits, pass status)\n" +
        "  • all analysis results and recovery plans\n\n" +
        "The Archive button in the row is the safe alternative — use it unless you truly need to remove this case."
    );
    if (!warned) return;
    const typed = window.prompt(
      `Type the case code exactly to confirm permanent deletion:`
    );
    if (typed === null) return;
    if (typed !== c.case_code) {
      setErr(`Purge cancelled — "${typed}" does not match case code ${c.case_code}.`);
      return;
    }
    setErr("");
    setOk("");
    try {
      const res = await studentsApi.purge(c.id, c.case_code);
      setOk(
        `Case ${c.case_code} permanently deleted (${res.purged.academic_records} record(s), ` +
          `${res.purged.academic_result_evidence} evidence row(s), ` +
          `${res.purged.analyses} analysis(es), ${res.purged.recovery_plans} plan(s)).`
      );
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const anonymize = async (c: StudentCase) => {
    await api.patch(`/students/${c.id}`, { anonymized: !c.anonymized });
    load();
  };

  const doImport = async () => {
    if (!file) return;
    setErr("");
    setOk("");
    try {
      const res = await api.upload<{ imported: number; row_errors: any[] }>("/students/import/csv", file);
      if (res.row_errors?.length) setErr(JSON.stringify(res.row_errors));
      setOk(`Imported ${res.imported} case(s).`);
      load();
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const doRecordsImport = async () => {
    if (!recFile) return;
    setErr("");
    setOk("");
    try {
      const res = await api.upload<{ imported?: number; created?: number; row_errors?: any[]; errors?: any[] }>(
        "/records/import/csv",
        recFile,
      );
      const problems = res.row_errors || res.errors;
      if (problems?.length) setErr(JSON.stringify(problems));
      setOk(`Imported ${res.imported ?? res.created ?? 0} academic record(s).`);
    } catch (ex: any) {
      setErr(ex.message);
    }
  };

  const visible = cases.filter((c) => !c.is_illustrative_demo && (showArchived || !c.archived));
  const archivedCount = cases.filter((c) => !c.is_illustrative_demo && c.archived).length;

  return (
    <div>
      <PageHeader
        title="Student Profiles"
        subtitle="Create, review, and anonymise academic-recovery research cases. No real personal data is required."
        actions={
          <>
            <a href="/api/students/export/csv" className="inline-flex items-center gap-1 text-xs font-semibold uppercase tracking-wider px-4 py-2 min-h-[44px] rounded-sm border border-rule text-ink-soft hover:bg-paper-deep">
              <Download className="w-3 h-3" /> Export CSV
            </a>
          </>
        }
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      <div className="grid lg:grid-cols-3 gap-6">
        <Card title="New case" className="lg:col-span-1">
          <form onSubmit={submit}>
            <Field label="Case code">
              <input className={inputCls} value={form.case_code} onChange={(e) => setForm({ ...form, case_code: e.target.value })} required placeholder="CASE-007" />
            </Field>
            <Field label="Name or anonymised alias">
              <input className={inputCls} value={form.name_or_alias} onChange={(e) => setForm({ ...form, name_or_alias: e.target.value })} required />
            </Field>
            <Field label="Previous institution">
              <input className={inputCls} value={form.previous_institution} onChange={(e) => setForm({ ...form, previous_institution: e.target.value })} required />
            </Field>
            <Field label="Target institution">
              <input className={inputCls} value={form.target_institution} onChange={(e) => setForm({ ...form, target_institution: e.target.value })} required />
            </Field>
            <Field label="Programme">
              <input className={inputCls} value={form.programme} onChange={(e) => setForm({ ...form, programme: e.target.value })} required />
            </Field>
            <Field label="Interruption (months)">
              <input type="number" className={inputCls} value={form.interruption_months} onChange={(e) => setForm({ ...form, interruption_months: Number(e.target.value) })} />
            </Field>
            <Button type="submit">
              <Plus className="w-3 h-3 inline mr-1" /> Create case
            </Button>
          </form>
          <div className="rule-line mt-5 pt-4">
            <p className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-2">CSV import</p>
            <input type="file" accept=".csv" onChange={(e) => setFile(e.target.files?.[0] || null)} className="text-xs" aria-label="CSV file to import as student cases" />
            <div className="mt-2">
              <Button variant="ghost" onClick={doImport} disabled={!file}>
                Import cases
              </Button>
            </div>
          </div>
          <div className="rule-line mt-5 pt-4">
            <p className="text-xs font-semibold uppercase tracking-wider text-ink-faint mb-2">
              Academic records CSV
            </p>
            <input type="file" accept=".csv" onChange={(e) => setRecFile(e.target.files?.[0] || null)} className="text-xs" aria-label="CSV file to import as academic records" />
            <div className="mt-2">
              <Button variant="ghost" onClick={doRecordsImport} disabled={!recFile}>
                Import records
              </Button>
            </div>
            <p className="text-[11px] text-ink-faint mt-2">
              Columns: case_code, role (source|target), course_code, course_title,
              institution, credits, total_workload_hours. Bad rows are reported
              per row; nothing is invented.
            </p>
          </div>
        </Card>

        <Card
          title={`Cases (${visible.filter((c) => !c.archived).length}${archivedCount ? `, ${archivedCount} archived` : ""})`}
          className="lg:col-span-2"
        >
          {archivedCount > 0 && (
            <div className="mb-3">
              <InfoNote message="Archived cases are kept in full — records, evidence, analyses and recovery plans are never deleted by archiving. Restore any of them below." />
            </div>
          )}
          {visible.length === 0 ? (
            <EmptyState message="No cases yet." />
          ) : (
            <div className="overflow-x-auto">
              <table className="data w-full">
                <thead>
                  <tr>
                    <th>Code</th>
                    <th>Alias</th>
                    <th>Pathway</th>
                    <th>Status</th>
                    <th>Flags</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {visible.map((c) => (
                    <tr key={c.id} className={c.archived ? "opacity-70" : undefined}>
                      <td className="mono text-xs">{c.case_code}</td>
                      <td>{c.anonymized ? `${c.name_or_alias} (anon)` : c.name_or_alias}</td>
                      <td className="text-xs text-ink-soft">
                        {c.previous_institution} → {c.target_institution}
                      </td>
                      <td>
                        <StatusBadge value={c.status} />
                      </td>
                      <td>
                        {c.is_illustrative_demo && <Badge tone="warn">demo</Badge>}{" "}
                        {c.anonymized && <Badge tone="wine">anon</Badge>}{" "}
                        {c.archived && <Badge tone="neutral">archived</Badge>}
                      </td>
                      <td className="space-x-2 whitespace-nowrap">
                        <button className="text-xs text-ink-soft hover:underline" onClick={() => anonymize(c)}>
                          {c.anonymized ? "De-anonymise" : "Anonymise"}
                        </button>
                        {c.archived ? (
                          <button
                            className="text-xs text-success hover:underline inline-flex items-center gap-1"
                            onClick={() => restoreCase(c)}
                            title="Restore case"
                          >
                            <ArchiveRestore className="w-3 h-3" /> Restore
                          </button>
                        ) : (
                          <button
                            className="text-xs text-ink-soft hover:underline inline-flex items-center gap-1"
                            onClick={() => archiveCase(c)}
                            title="Archive case (keeps all data, restorable)"
                          >
                            <ArchiveRestore className="w-3 h-3" /> Archive
                          </button>
                        )}
                        {purgeEnabled && (
                          <button
                            className="text-xs text-danger hover:underline inline-flex items-center gap-1 font-semibold"
                            onClick={() => purgeCase(c)}
                            title="Permanently delete case and all data"
                          >
                            <Trash2 className="w-3 h-3" /> Delete
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {archivedCount > 0 && (
            <label className="flex items-center gap-2 text-xs text-ink-soft mt-3">
              <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />
              Show {archivedCount} archived case(s)
            </label>
          )}
          {cases.some((c) => c.is_illustrative_demo) && (
            <p className="text-[11px] text-ink-faint mt-2">
              {cases.filter((c) => c.is_illustrative_demo).length} illustrative demo case(s) hidden —
              demo data is excluded from active student views.
            </p>
          )}
        </Card>
      </div>

      <div className="mt-6">
        <p className="text-xs text-ink-faint inline-flex items-center gap-1">
          <ShieldAlert className="w-3 h-3" />
          {purgeEnabled ? (
            <>
              <strong className="font-semibold text-ink-soft">Delete</strong> permanently removes the case
              with all records, evidence, analyses and recovery plans — type the case code to confirm.
              <strong className="font-semibold text-ink-soft">Archive</strong> keeps everything and can be
              restored at any time.
            </>
          ) : (
            <>
              Permanent deletion is disabled on this server (ACADEMIC_ALLOW_CASE_PURGE=0). Archiving a
              case keeps all academic evidence preserved.
            </>
          )}
        </p>
      </div>
    </div>
  );
}
