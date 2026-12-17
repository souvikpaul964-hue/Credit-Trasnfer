import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { BookMarked, ClipboardList } from "lucide-react";
import {
  api,
  AuthUser,
  CaseDecisionView,
  Decision,
  DecisionBlock,
  DecisionQueue,
  decisionsApi,
  StudentCase,
} from "../lib/api";
import {
  Badge,
  Button,
  Card,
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
  Tabs,
  fmtDate,
  fmtNum,
  inputCls,
} from "../components/ui";

/* Blocker codes → plain language. The raw code stays visible (auditability
 * and demo scripts read it), but the sentence a human reads leads. */
const BLOCKER_PLAIN: Record<string, string> = {
  case_archived: "This case is archived",
  no_analysis: "No analysis has been run yet",
  stale_analysis: "The analysis is out of date (evidence changed after the run)",
  policy_not_eligible: "The policy check does not allow approval",
  mandatory_policy_rule: "A mandatory policy rule failed",
  mandatory_recovery_incomplete: "Mandatory bridge tasks are not all verified",
};

function blockerLine(b: DecisionBlock): string {
  const plain = BLOCKER_PLAIN[b.code] || "Approval is blocked";
  const extra =
    b.code === "mandatory_policy_rule" && b.rule_code
      ? ` (${b.rule_code}${b.rule_status ? `: ${b.rule_status}` : ""})`
      : b.code === "mandatory_recovery_incomplete" && b.items?.length
        ? ` (${b.items.length} task(s))`
        : "";
  return `${plain} (${b.code}${extra}) — ${b.message}`;
}

/* Credit preview keys shown BEFORE publication — candidate vs remaining,
 * never summed, never presented as an approved transfer. */
const PREVIEW_KEYS: { key: string; label: string }[] = [
  {
    key: "potential_transferable_credits",
    label: "Candidate credits (potential transfer)",
  },
  {
    key: "target_credits_still_required_if_potential_approved",
    label: "Remaining target credits if the potential is approved",
  },
];

function CreditsStrip({ decision }: { decision: Decision }) {
  const c = decision.credits;
  return (
    <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
      <MetricCard
        label="Recognized (this decision)"
        value={fmtNum(decision.recognized_total, 1)}
        tone="sage"
        note="Course-level credits granted on approval."
      />
      <MetricCard
        label="Earned (verified pass evidence)"
        value={c.earned != null ? fmtNum(c.earned, 1) : "—"}
        tone="ink"
        note="Verified passing source evidence — separate from recognition."
      />
      <MetricCard
        label="Candidate (potential transfer)"
        value={c.candidate != null ? fmtNum(c.candidate, 1) : "—"}
        tone="ochre"
        note="Potential transferable target credits — never summed with earned."
      />
      <MetricCard
        label="Decision"
        value={<StatusBadge value={decision.decision} />}
        tone="wine"
        note={
          decision.reentry_semester
            ? `Re-entry: ${decision.reentry_semester}`
            : "No re-entry semester."
        }
      />
    </div>
  );
}

export default function Decisions({ user }: { user: AuthUser }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [caseId, setCaseId] = useState(searchParams.get("case_id") || "");
  const [view, setView] = useState<CaseDecisionView | null>(null);
  const [queue, setQueue] = useState<DecisionQueue | null>(null);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [loading, setLoading] = useState(true);
  const [queueLoading, setQueueLoading] = useState(false);
  const [publishing, setPublishing] = useState<number | null>(null);
  const [form, setForm] = useState<Record<number, { decision: string; reason: string; reentry: string }>>({});

  const isApprover = Boolean(user.can_approve);

  // ----- Pending / Published views ----------------------------------------
  const defaultTab = isApprover ? "pending" : "published";
  const tab = (searchParams.get("q") as "pending" | "published" | null) || defaultTab;
  const setTab = (t: "pending" | "published") =>
    setSearchParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        p.set("q", t);
        return p;
      },
      { replace: true },
    );

  const [preview, setPreview] = useState<Record<number, Record<string, any>>>({});
  const [previewFor, setPreviewFor] = useState<number | null>(null);
  const [pubRows, setPubRows] = useState<{ c: StudentCase; v: CaseDecisionView }[]>([]);
  const [pubLoading, setPubLoading] = useState(false);

  /** Credit preview for one queue item, fetched just before publication. */
  const loadPreview = async (id: number) => {
    setPreviewFor(id);
    try {
      const rep = await api.get<any>(`/reports/case/${id}`);
      const m = (rep.credit_context && rep.credit_context.metrics) || {};
      setPreview((p) => ({ ...p, [id]: m }));
    } catch (e: any) {
      setErr(e.message);
    } finally {
      setPreviewFor(null);
    }
  };

  /** Published view: every case whose decision already left the queue. */
  const loadPublished = useCallback(async () => {
    setPubLoading(true);
    try {
      const candidates = cases.filter(
        (c) => c.status === "approved" || c.status === "declined",
      );
      const rows = await Promise.all(
        candidates.map((c) =>
          decisionsApi
            .caseView(c.id)
            .then((v) => ({ c, v }))
            .catch(() => null),
        ),
      );
      setPubRows(rows.filter((r): r is { c: StudentCase; v: CaseDecisionView } => r !== null));
    } finally {
      setPubLoading(false);
    }
  }, [cases]);

  useEffect(() => {
    if (tab === "published") void loadPublished();
  }, [tab, loadPublished]);

  const loadCases = useCallback(() => {
    setLoading(true);
    api
      .get<StudentCase[]>("/students")
      .then(setCases)
      .catch((e) => setErr(e.message))
      .finally(() => setLoading(false));
  }, []);
  useEffect(loadCases, [loadCases]);

  const loadView = useCallback(() => {
    if (!caseId) {
      setView(null);
      return;
    }
    decisionsApi
      .caseView(Number(caseId))
      .then(setView)
      .catch((e) => setErr(e.message));
  }, [caseId]);
  useEffect(loadView, [loadView]);

  const loadQueue = useCallback(() => {
    if (!isApprover) return;
    setQueueLoading(true);
    decisionsApi
      .queue()
      .then(setQueue)
      .catch((e) => setErr(e.message))
      .finally(() => setQueueLoading(false));
  }, [isApprover]);
  useEffect(loadQueue, [loadQueue]);

  const setCase = (v: string) => {
    setCaseId(v);
    setSearchParams(
      (prev) => {
        const p = new URLSearchParams(prev);
        if (v) p.set("case_id", v);
        else p.delete("case_id");
        return p;
      },
      { replace: true }
    );
  };

  const formFor = (caseRowId: number) =>
    form[caseRowId] || { decision: "approved", reason: "", reentry: "" };

  const publish = async (caseRowId: number) => {
    const f = formFor(caseRowId);
    setErr("");
    setOk("");
    setPublishing(caseRowId);
    try {
      const d = await decisionsApi.publish(caseRowId, {
        decision: f.decision as any,
        reason: f.reason.trim() || null,
        reentry_semester: f.decision === "approved" ? f.reentry.trim() || null : null,
      });
      setOk(
        `Decision published in one transaction: ${d.decision}` +
          (d.decision === "approved"
            ? ` — recognized ${fmtNum(d.recognized_total, 1)} credit(s), re-entry ${d.reentry_semester ?? "—"}.`
            : ` — ${d.reason ?? ""}`)
      );
      setForm((prev) => ({ ...prev, [caseRowId]: { decision: "approved", reason: "", reentry: "" } }));
      loadQueue();
      loadView();
    } catch (e: any) {
      setErr(e.message);
      loadQueue();
    } finally {
      setPublishing(null);
    }
  };

  return (
    <div>
      <PageHeader
        title="Final Decisions"
        subtitle="Approve, decline or return a case for review. Publication requires the explicit approver permission — an admin or faculty role alone is never enough. Approval freezes a snapshot: later analysis or evidence changes can never alter the published decision or its report."
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      {/* ----- Pending / Published tabs ----------------------------------- */}
      <Tabs
        tabs={[
          {
            key: "pending" as const,
            label: "Pending",
            icon: <ClipboardList className="w-4 h-4" aria-hidden />,
          },
          {
            key: "published" as const,
            label: "Published",
            icon: <BookMarked className="w-4 h-4" aria-hidden />,
          },
        ]}
        active={tab}
        onChange={setTab}
        ariaLabel="Decision views"
      />

      {/* ----- Approver queue (explicit can_approve permission) ------------- */}
      {tab === "pending" && isApprover && (
        <Card className="mb-6" title="Decision queue" titleExtra={<Badge tone="wine">approver</Badge>}>
          <InfoNote message="Ready = no approval blockers (policy, staleness, mandatory recovery). Decline and return-for-review stay possible on every non-terminal case." />
          {queueLoading && <LoadingBlock label="Loading queue…" />}
          {!queueLoading && (!queue || queue.items.length === 0) && (
            <EmptyState message="No open cases need a decision — every accessible case already has a terminal (approved/declined) decision." />
          )}
          {!queueLoading &&
            queue?.items.map((it) => {
              const f = formFor(it.case.id);
              return (
                <div
                  key={it.case.id}
                  className="border border-rule rounded-sm bg-white/60 p-4 mb-3 grid lg:grid-cols-[1fr_auto] gap-4"
                >
                  <div className="min-w-0 space-y-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-sm text-ink">
                        {it.case.case_code} — {it.case.name_or_alias}
                      </span>
                      <StatusBadge value={it.case.status} />
                      {it.ready ? (
                        <Badge tone="success">ready</Badge>
                      ) : (
                        <Badge tone="warn">{it.blockers.length} blocker(s)</Badge>
                      )}
                      {it.analysis && (
                        <Badge tone="info">
                          analysis #{it.analysis.id}
                          {it.analysis.stale ? " · stale" : ""}
                        </Badge>
                      )}
                      {it.latest_decision && (
                        <Badge tone="wine">last: {it.latest_decision.decision}</Badge>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-x-5 gap-y-1 text-[11px] text-ink-soft">
                      <span>
                        Policy: {it.analysis?.policy_status ?? "—"}
                      </span>
                      <span>
                        Mandatory recovery: {it.recovery.mandatory_verified}/
                        {it.recovery.mandatory_total} verified
                      </span>
                      <span>
                        Recommendation: {it.analysis?.recommendation_category ?? "—"}
                      </span>
                    </div>
                    {it.blockers.length > 0 && (
                      <ul className="text-[11px] text-danger space-y-0.5">
                        {it.blockers.map((b, i) => (
                          <li key={i}>• {blockerLine(b)}</li>
                        ))}
                      </ul>
                    )}

                    {/* Credit preview — shown BEFORE publication, on demand. */}
                    {preview[it.case.id] ? (
                      <div className="rounded-sm border border-rule bg-white/70 px-3 py-2 space-y-1">
                        <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">
                          Credit preview (before publication)
                        </p>
                        <div className="flex flex-wrap gap-x-5 gap-y-1 text-[11px] text-ink">
                          {PREVIEW_KEYS.map(({ key, label }) => {
                            const m = preview[it.case.id][key];
                            return (
                              <span key={key}>
                                <span className="font-semibold">{label}: </span>
                                {m && typeof m.value === "number"
                                  ? `${m.value}${m.unit ? ` ${m.unit}` : ""}`
                                  : "—"}
                              </span>
                            );
                          })}
                        </div>
                        <p className="text-[10px] text-ink-faint">
                          Candidate credits are potential only — recognized credits are granted
                          solely by the published decision.
                        </p>
                      </div>
                    ) : (
                      <button
                        className="text-[11px] text-wine hover:underline"
                        disabled={previewFor === it.case.id}
                        onClick={() => loadPreview(it.case.id)}
                      >
                        {previewFor === it.case.id
                          ? "Loading credit preview…"
                          : "Show credit preview →"}
                      </button>
                    )}
                  </div>
                  <div className="lg:w-80 space-y-2">
                    <div className="grid grid-cols-3 gap-2">
                      <label className="sr-only" htmlFor={`decision-kind-${it.case.id}`}>
                        Decision for {it.case.case_code}
                      </label>
                      <select
                        id={`decision-kind-${it.case.id}`}
                        aria-label={`Decision for ${it.case.case_code}`}
                        className={`${inputCls} text-xs`}
                        value={f.decision}
                        onChange={(e) =>
                          setForm((p) => ({
                            ...p,
                            [it.case.id]: { ...f, decision: e.target.value },
                          }))
                        }
                      >
                        <option value="approved">approve</option>
                        <option value="declined">decline</option>
                        <option value="returned">return</option>
                      </select>
                      <label className="sr-only" htmlFor={`decision-detail-${it.case.id}`}>
                        {f.decision === "approved"
                          ? `Re-entry semester for ${it.case.case_code}`
                          : `Reason for ${it.case.case_code}`}
                      </label>
                      <input
                        id={`decision-detail-${it.case.id}`}
                        aria-label={
                          f.decision === "approved"
                            ? `Re-entry semester for ${it.case.case_code}`
                            : `Reason for ${it.case.case_code}`
                        }
                        className={`${inputCls} text-xs col-span-2`}
                        placeholder={
                          f.decision === "approved" ? "re-entry semester (required)" : "reason (required)"
                        }
                        value={f.decision === "approved" ? f.reentry : f.reason}
                        onChange={(e) =>
                          setForm((p) => ({
                            ...p,
                            [it.case.id]: {
                              ...f,
                              ...(f.decision === "approved"
                                ? { reentry: e.target.value }
                                : { reason: e.target.value }),
                            },
                          }))
                        }
                      />
                    </div>
                    {f.decision !== "approved" && (
                      <>
                        <label className="sr-only" htmlFor={`decision-reason-${it.case.id}`}>
                          Reason for declining or returning {it.case.case_code}
                        </label>
                        <input
                          id={`decision-reason-${it.case.id}`}
                          aria-label={`Reason for declining or returning ${it.case.case_code}`}
                          className={`${inputCls} text-xs`}
                          placeholder="reason (required for decline/return)"
                          value={f.reason}
                          onChange={(e) =>
                            setForm((p) => ({ ...p, [it.case.id]: { ...f, reason: e.target.value } }))
                          }
                        />
                      </>
                    )}
                    <Button
                      onClick={() => publish(it.case.id)}
                      disabled={
                        publishing === it.case.id ||
                        (f.decision === "approved" ? !f.reentry.trim() : !f.reason.trim())
                      }
                    >
                      {publishing === it.case.id
                        ? "Publishing…"
                        : `Publish ${f.decision}`}
                    </Button>
                    <button
                      className="block text-[11px] text-wine hover:underline"
                      onClick={() => setCase(String(it.case.id))}
                    >
                      Open decision view →
                    </button>
                  </div>
                </div>
              );
            })}
        </Card>
      )}

      {tab === "pending" && !isApprover && (
        <InfoNote message="You do not hold the approver permission — open the Published tab to see your cases' published decisions. Role alone never grants publication authority." />
      )}

      {/* ----- Published view: decisions that left the queue --------------- */}
      {tab === "published" && (
        <Card title="Published decisions" titleExtra={<Badge tone="success">frozen snapshots</Badge>}>
          {pubLoading && <LoadingBlock label="Loading published decisions…" />}
          {!pubLoading && pubRows.length === 0 && (
            <EmptyState message="No published decisions yet — a decision appears here as soon as it leaves the pending queue." />
          )}
          {!pubLoading &&
            pubRows.map(({ c, v }) => {
              const d = v.latest;
              if (!d) return null;
              return (
                <div
                  key={c.id}
                  className="border border-rule rounded-sm bg-white/60 p-4 mb-3 space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-sm text-ink">
                        {c.case_code} — {c.name_or_alias}
                      </span>
                      <Badge
                        tone={
                          d.decision === "approved"
                            ? "success"
                            : d.decision === "declined"
                              ? "danger"
                              : "warn"
                        }
                      >
                        {d.decision}
                      </Badge>
                      <span className="text-[11px] text-ink-faint">
                        published {fmtDate(d.published_at)} · {v.decisions.length} decision(s) on
                        record
                      </span>
                    </div>
                    <button
                      className="text-[11px] text-wine hover:underline"
                      onClick={() => setCase(String(c.id))}
                    >
                      Open decision view →
                    </button>
                  </div>
                  <p className="text-sm text-ink-soft">
                    <span className="font-semibold text-ink">Reason: </span>
                    {d.reason ||
                      (d.decision === "approved"
                        ? `Approved — re-entry ${d.reentry_semester ?? "—"}.`
                        : "See the report for the full rationale.")}
                  </p>
                  <CreditsStrip decision={d} />
                  <div className="flex flex-wrap items-center gap-4">
                    <a
                      className="text-wine text-xs font-semibold uppercase tracking-wider hover:underline"
                      href={decisionsApi.finalPdfUrl(c.id)}
                    >
                      Download final report (PDF)
                    </a>
                    <span className="text-[11px] text-ink-faint">
                      Snapshot {d.has_snapshot ? "stored" : "missing"} — the published report
                      never changes.
                    </span>
                  </div>
                </div>
              );
            })}
        </Card>
      )}

      {/* ----- Per-case decision view --------------------------------------- */}
      <Card className="mt-6">
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Case" hint="Students see only their own cases — enforced server-side">
            <select
              className={`${inputCls} sm:min-w-[320px]`}
              value={caseId}
              onChange={(e) => setCase(e.target.value)}
            >
              <option value="">Select…</option>
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code} — {c.name_or_alias}
                </option>
              ))}
            </select>
          </Field>
        </div>
      </Card>

      {loading && <LoadingBlock label="Loading cases…" />}

      {!loading && !caseId && (
        <EmptyState message="Choose a case to see its decision history, blockers and the published final report." />
      )}

      {view && (
        <div className="mt-6 space-y-6">
          <Card
            title={`Decision history — ${view.case.case_code}`}
            titleExtra={
              <span className="flex flex-wrap items-center gap-2">
                <StatusBadge value={view.case.status} />
                {view.terminal ? (
                  <Badge tone="success">terminal decision published</Badge>
                ) : view.ready ? (
                  <Badge tone="info">ready for decision</Badge>
                ) : (
                  <Badge tone="warn">{view.blockers.length} blocker(s)</Badge>
                )}
              </span>
            }
          >
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
              <MetricCard
                label="Decisions on record"
                value={String(view.decisions.length)}
                tone="ink"
                note="Append-only history — returns keep the case decidable."
              />
              <MetricCard
                label="Latest analysis"
                value={view.analysis ? `#${view.analysis.id}` : "—"}
                tone="ochre"
                note={
                  view.analysis?.stale
                    ? `stale: ${view.analysis.stale_reason || "inputs changed"}`
                    : view.analysis
                      ? "fresh"
                      : "no analysis yet"
                }
              />
              <MetricCard
                label="Mandatory recovery"
                value={`${view.recovery.mandatory_verified} / ${view.recovery.mandatory_total}`}
                tone="sage"
                note={`${view.recovery.mandatory_incomplete} incomplete — blocks approval.`}
              />
              <MetricCard
                label="Terminal"
                value={view.terminal ? "yes" : "no"}
                tone="wine"
                note="Approved/declined is final; returned is not."
              />
            </div>

            {view.blockers.length > 0 && (
              <ul className="text-xs text-danger space-y-1 mb-4">
                {view.blockers.map((b, i) => (
                  <li key={i}>• {blockerLine(b)}</li>
                ))}
              </ul>
            )}

            {view.decisions.length === 0 ? (
              <EmptyState message="No decision has been published for this case yet." />
            ) : (
              <ol className="space-y-4">
                {[...view.decisions].reverse().map((d) => (
                  <li key={d.id} className="border border-rule rounded-sm bg-white/60 p-4 space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge tone={d.decision === "approved" ? "success" : d.decision === "declined" ? "danger" : "warn"}>
                          {d.decision}
                        </Badge>
                        <span className="text-xs text-ink-soft">
                          by {d.decided_by.username || "—"} ({d.decided_by.role || "—"})
                          {d.published_at && <> · {fmtDate(d.published_at)}</>}
                        </span>
                      </div>
                      <span className="mono text-[11px] text-ink-faint">
                        policy {d.policy_version || "—"} · evidence{" "}
                        {d.evidence_fingerprint ? `${d.evidence_fingerprint.slice(0, 12)}…` : "—"}
                      </span>
                    </div>
                    {d.reason && <p className="text-sm text-ink-soft">Reason: {d.reason}</p>}
                    <CreditsStrip decision={d} />
                    {d.recognized_items.length > 0 && (
                      <div className="overflow-x-auto">
                      <table className="data w-full text-xs mt-1">
                        <thead>
                          <tr className="text-left text-ink-faint border-b border-rule">
                            <th className="py-1 pr-3">Course</th>
                            <th className="py-1 pr-3 text-right">Credits</th>
                            <th className="py-1">Basis</th>
                          </tr>
                        </thead>
                        <tbody>
                          {d.recognized_items.map((r, i) => (
                            <tr key={i} className="border-b border-rule/50">
                              <td className="py-1 pr-3">
                                {r.course_code ? `${r.course_code} — ` : ""}
                                {r.course_title || "target course"}
                              </td>
                              <td className="py-1 pr-3 text-right mono">{fmtNum(r.credits, 1)}</td>
                              <td className="py-1 text-ink-faint">{r.basis || "—"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                      </div>
                    )}
                    <div className="flex flex-wrap gap-4 pt-1">
                      <a
                        className="text-wine text-xs hover:underline"
                        href={decisionsApi.finalPdfUrl(view.case.id)}
                      >
                        Download final report (PDF, frozen snapshot) →
                      </a>
                      <span className="text-[11px] text-ink-faint">
                        Snapshot {d.has_snapshot ? "stored" : "missing"} — the published report never
                        changes, even after new analyses.
                      </span>
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </Card>

          {view.decision_context && (
            <Card
              title="Explainable decision context"
              titleExtra={
                <span className="text-[11px] text-ink-faint">
                  canonical readiness · same computation everywhere
                </span>
              }
            >
              <div className="flex flex-wrap items-center gap-2 mb-3">
                <Badge
                  tone={
                    view.decision_context.readiness.state === "ready_for_decision"
                      ? "success"
                      : view.decision_context.readiness.state === "decision_published"
                        ? "info"
                        : "warn"
                  }
                >
                  {view.decision_context.readiness.state.replace(/_/g, " ")}
                </Badge>
                <span className="text-[11px] text-ink-faint">
                  Credits — earned: {view.decision_context.credits.earned ?? "—"} ·
                  candidate transferable: {view.decision_context.credits.candidate ?? "—"} ·
                  recognized{view.terminal ? " (published)" : " (proposed)"}:{" "}
                  {view.decision_context.credits.recognized ?? "—"}
                </span>
              </div>
              <div className="grid md:grid-cols-2 gap-3 text-xs text-ink-soft mb-3">
                <p>
                  <span className="font-semibold">Selected pathway: </span>
                  {view.decision_context.selected_pathway
                    ? `${view.decision_context.selected_pathway.pathway_id} by ${view.decision_context.selected_pathway.selected_by_username ?? "faculty"}${view.decision_context.selected_pathway.conditional ? " (conditional)" : ""}`
                    : "none authorized yet — candidates remain advisory"}
                </p>
                <p>
                  <span className="font-semibold">Recovery: </span>
                  {view.decision_context.recovery.mandatory_incomplete.length === 0
                    ? "no mandatory obligation incomplete on a live authorized plan"
                    : `${view.decision_context.recovery.mandatory_incomplete.length} mandatory item(s) incomplete`}
                  {" · "}
                  {view.decision_context.validated_competencies.length} validated
                  {" · "}
                  {view.decision_context.unresolved_gaps.length} unresolved gap(s)
                </p>
                {view.decision_context.shared_source_conflicts.length > 0 && (
                  <p className="md:col-span-2">
                    <span className="font-semibold">Shared-source conflicts: </span>
                    {view.decision_context.shared_source_conflicts.length} source course(s) paired
                    to multiple targets — a split needs recorded justification and may not exceed
                    the source credits.
                  </p>
                )}
              </div>
              <ul className="text-xs text-ink-soft space-y-1 list-disc pl-4">
                {view.decision_context.explanations.map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
              </ul>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
