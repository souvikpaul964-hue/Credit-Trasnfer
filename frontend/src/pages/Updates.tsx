import { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AlertTriangle, ArrowRight, CheckCircle2, Download } from "lucide-react";
import {
  AuthUser,
  CaseDecisionView,
  CaseEvent,
  RecoveryTask,
  StudentCase,
  decisionsApi,
  recoveryApi,
  studentsApi,
} from "../lib/api";
import { deriveNextAction, deriveProgress } from "../lib/progress";
import CaseProgress from "../components/CaseProgress";
import { Badge, Button, Card, EmptyState, ErrorNote, Field, PageHeader, fmtDate, inputCls } from "../components/ui";

/**
 * Updates: application progress from actual case events, faculty feedback,
 * additional-learning tasks and the published plan — no new lifecycle
 * model, no notifications infrastructure. Everything here is derived
 * from existing case/event/decision/recovery services.
 */
export default function UpdatesPage({ user }: { user: AuthUser }) {
  const [params, setParams] = useSearchParams();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [events, setEvents] = useState<CaseEvent[]>([]);
  const [decision, setDecision] = useState<CaseDecisionView | null>(null);
  const [tasks, setTasks] = useState<RecoveryTask[]>([]);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);

  const selectedId = params.get("case_id") || "";
  const selected = cases.find((c) => String(c.id) === selectedId) || cases[0] || null;

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const list = await studentsApi.list(false);
      setCases(list);
      const c = list.find((x) => String(x.id) === selectedId) || list[0] || null;
      if (!c) {
        setEvents([]);
        setDecision(null);
        setTasks([]);
        return;
      }
      const [ev, dec, tk] = await Promise.all([
        studentsApi.events(c.id).catch(() => [] as CaseEvent[]),
        decisionsApi.caseView(c.id).catch(() => null),
        recoveryApi.caseTasks(c.id).catch(() => ({ tasks: [] as RecoveryTask[] })),
      ]);
      setEvents(ev);
      setDecision(dec);
      setTasks(tk.tasks || []);
    } catch (e: any) {
      setErr(e.message || "Could not load your updates. Please refresh.");
    } finally {
      setLoading(false);
    }
  }, [selectedId]);

  useEffect(() => {
    load();
  }, [load]);

  if (loading) {
    return (
      <div>
        <PageHeader title="Updates" subtitle="Loading your application updates…" />
      </div>
    );
  }

  if (!selected) {
    return (
      <div>
        <PageHeader title="Updates" subtitle="Progress, feedback and your approved study plan will appear here." />
        {err && <ErrorNote message={err} />}
        <Card>
          <EmptyState message="You do not have an application yet. Start one and its progress will appear here." />
          <div className="mt-4">
            <Link to="/applications" className="inline-flex min-h-[52px] items-center justify-center rounded-sm bg-wine px-6 text-white font-semibold hover:bg-wine/90">
              Start my application <ArrowRight className="w-4 h-4 ml-2" aria-hidden />
            </Link>
          </div>
        </Card>
      </div>
    );
  }

  const progress = deriveProgress({ caseRow: selected, events });
  const next = deriveNextAction({ caseRow: selected, events });
  const latest = decision?.latest ?? null;
  const published = latest && latest.published_at ? latest : null;
  const openTasks = tasks.filter((t) => t.submission_state !== "verified");

  return (
    <div>
      <PageHeader
        title="Updates"
        subtitle="What is happening with your application, what faculty have said, and what you need to do next."
      />
      {err && <ErrorNote message={err} />}

      {cases.length > 1 && (
        <div className="max-w-sm mb-6">
          <Field label="Application">
            <select
              className={inputCls}
              value={String(selected.id)}
              onChange={(e) => setParams({ case_id: e.target.value })}
              aria-label="Choose application"
            >
              {cases.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.case_code} — {c.name_or_alias}
                </option>
              ))}
            </select>
          </Field>
        </div>
      )}

      {selected.correction_reason && selected.status === "action_required" && (
        <Card className="mb-6">
          <p className="flex items-start gap-2 text-sm">
            <AlertTriangle className="w-5 h-5 text-ochre shrink-0" aria-hidden />
            <span>
              <strong>Faculty feedback:</strong> <span className="italic">“{selected.correction_reason}”</span>
            </span>
          </p>
          <div className="mt-3">
            <Link
              to={`/applications?case_id=${selected.id}&step=3`}
              className="inline-flex min-h-[44px] items-center justify-center rounded-sm bg-wine px-5 text-white font-semibold hover:bg-wine/90"
            >
              Review and correct my information
            </Link>
          </div>
        </Card>
      )}

      <Card className="mb-6" title="Your progress">
        <CaseProgress progress={progress} />
        <p className="text-sm text-ink-soft mt-4">
          <strong className="text-ink">Next:</strong> {next.title} — {next.detail}
        </p>
      </Card>

      {published ? (
        <Card className="mb-6" title="Your approved study plan">
          <p className="flex items-center gap-2 font-semibold">
            <CheckCircle2 className="w-5 h-5 text-sage shrink-0" aria-hidden />
            {published.decision === "approved"
              ? "Approved by the university"
              : published.decision === "declined"
                ? "Not approved at this time"
                : "Returned for review — not a final decision"}
          </p>
          {published.reason && <p className="text-sm text-ink-soft mt-2">{published.reason}</p>}
          {published.reentry_semester && (
            <p className="text-sm mt-2">You can continue from: <strong>{published.reentry_semester}</strong></p>
          )}
          <div className="mt-4">
            <a
              href={decisionsApi.finalPdfUrl(selected.id)}
              target="_blank"
              rel="noreferrer"
              className="inline-flex min-h-[44px] items-center gap-2 rounded-sm bg-wine px-5 text-white font-semibold hover:bg-wine/90"
            >
              <Download className="w-4 h-4" aria-hidden /> Download my approved study plan (PDF)
            </a>
          </div>
        </Card>
      ) : (
        <Card className="mb-6" title="Your approved study plan">
          <EmptyState message="Not published yet. Your approved study plan will appear here after faculty review." />
        </Card>
      )}

      {tasks.length > 0 && (
        <Card className="mb-6" title="Additional learning">
          {openTasks.length === 0 ? (
            <p className="text-sm text-ink-soft flex items-center gap-2">
              <CheckCircle2 className="w-5 h-5 text-sage shrink-0" aria-hidden /> All additional learning submitted or assessed.
            </p>
          ) : (
            <ul className="space-y-2 text-sm">
              {openTasks.map((t) => (
                <li key={t.id} className="flex flex-wrap items-center gap-2">
                  <Badge tone="warn">{t.submission_state === "not_submitted" ? "To do" : "Submitted — being checked"}</Badge>
                  <span className="font-semibold">{t.title}</span>
                </li>
              ))}
            </ul>
          )}
          <p className="text-xs text-ink-faint mt-3">Submit your work from My Application.</p>
        </Card>
      )}

      <Card title="History">
        {events.length === 0 ? (
          <EmptyState message="No updates yet." />
        ) : (
          <ol className="space-y-2 text-sm">
            {[...events].reverse().map((e) => (
              <li key={e.id} className="flex flex-wrap gap-x-3 gap-y-0.5 border-b border-rule pb-2 last:border-0">
                <span className="text-ink-faint text-xs whitespace-nowrap pt-0.5">{fmtDate(e.created_at)}</span>
                <span>{e.event_type.replace(/_/g, " ")}</span>
              </li>
            ))}
          </ol>
        )}
      </Card>
    </div>
  );
}
