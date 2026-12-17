import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Circle,
  FileUp,
  XCircle,
} from "lucide-react";
import {
  AuthUser,
  EligibilitySummary,
  StudentCase,
  curriculumApi,
  documentsApi,
  eligibilityApi,
  recordsApi,
  studentsApi,
} from "../lib/api";
import { deriveNextAction, deriveProgress } from "../lib/progress";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  MetricCard,
  PageHeader,
  SuccessNote,
} from "../components/ui";

const GUEST_KEY = "guest-check-v1";

type GuestDraft = { year: number; completed: number; grades: Record<string, string> };

function loadGuest(): GuestDraft | null {
  try {
    const raw = localStorage.getItem(GUEST_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return typeof parsed?.year === "number" && typeof parsed?.completed === "number"
      ? (parsed as GuestDraft)
      : null;
  } catch {
    return null;
  }
}

/**
 * Student home: one plain-language screen — am I eligible, what happens
 * next, upload status. Technical case pages stay behind "My Application".
 */
export default function StudentHome({ user }: { user: AuthUser }) {
  const navigate = useNavigate();
  const [cases, setCases] = useState<StudentCase[]>([]);
  const [summary, setSummary] = useState<EligibilitySummary | null>(null);
  const [marksheetCount, setMarksheetCount] = useState<number | null>(null);
  const [nextTitle, setNextTitle] = useState("");
  const [nextDetail, setNextDetail] = useState("");
  const [stages, setStages] = useState<{ key: string; label: string; state: string; note?: string }[]>([]);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const [busy, setBusy] = useState(false);
  const [guest, setGuest] = useState<GuestDraft | null>(loadGuest);

  const load = useCallback(async () => {
    try {
      const list = await studentsApi.list(false);
      setCases(list);
      const c = list[0] ?? null;
      if (!c) {
        setSummary(null);
        return;
      }
      const [sum, docs, events] = await Promise.all([
        eligibilityApi.summary(c.id).catch(() => null),
        documentsApi.list(c.id).catch(() => []),
        studentsApi.events(c.id).catch(() => []),
      ]);
      setSummary(sum);
      setMarksheetCount(docs.filter((d) => d.doc_type === "marksheet").length);
      const progress = deriveProgress({ caseRow: c, events });
      setStages(progress.stages);
      const action = deriveNextAction({ caseRow: c, events });
      setNextTitle(action.title);
      setNextDetail(action.detail);
    } catch (e: any) {
      setErr(e.message || "Could not load your home. Please refresh.");
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const saveGuestCheck = async () => {
    if (!guest) return;
    setBusy(true);
    setErr("");
    setOk("");
    try {
      const years = await curriculumApi.years().catch(() => []);
      // Source and target must come from the SAME programme group —
      // picking them independently across all curricula produces invalid
      // cross-programme pairs when several programmes exist.
      const groupOf = (v: (typeof years)[number]) => `${v.university || ""}|${v.programme}`;
      const groups = new Map<string, typeof years>();
      for (const v of years) {
        const g = groups.get(groupOf(v)) || [];
        g.push(v);
        groups.set(groupOf(v), g);
      }
      const group =
        [...groups.values()].find((g) => g.some((v) => v.year === guest.year) && g.length > 1) ||
        [...groups.values()].find((g) => g.some((v) => v.year === guest.year)) ||
        years;
      const sourceVersion = group.find((v) => v.year === guest.year);
      const targetVersion = group.length
        ? group.reduce((a, b) => (b.year >= a.year ? b : a))
        : undefined;
      // No case code is invented here — the server generates the reference.
      const created = await studentsApi.create({
        name_or_alias: user.full_name || user.username,
        previous_institution: sourceVersion?.university || targetVersion?.university || "",
        target_institution: targetVersion?.university || sourceVersion?.university || "",
        programme: sourceVersion?.programme || targetVersion?.programme || "",
        discipline: "",
        source_curriculum_version:
          sourceVersion?.title_original || (sourceVersion ? String(sourceVersion.year) : ""),
        // No version selected -> no year label is invented (never the
        // current calendar year, never a hardcoded curriculum year).
        target_curriculum_version: targetVersion?.title_original || "",
        source_curriculum_version_id: sourceVersion?.id,
        target_curriculum_version_id: targetVersion?.id,
      });
      if (sourceVersion) {
        const detail = await curriculumApi.versionDetail(sourceVersion.id);
        for (const sem of detail.semesters) {
          if (sem.number <= guest.completed) {
            await recordsApi.attachSemester({
              case_id: created.id,
              semester_id: sem.id,
              role: "source",
            });
          }
        }
      }
      // Persist the guest-tapped grades too (not just subjects) so the
      // preliminary result survives signup without re-tapping.
      const entries = Object.entries(guest.grades)
        .filter(([, g]) => g)
        .map(([course_code, grade]) => ({ course_code, grade }));
      let gradesSaved = entries.length === 0;
      if (entries.length) {
        try {
          await eligibilityApi.savePreliminary(created.id, entries);
          gradesSaved = true;
        } catch {
          gradesSaved = false;
        }
      }
      if (gradesSaved) {
        try {
          localStorage.removeItem(GUEST_KEY);
        } catch {
          /* ignore */
        }
        setGuest(null);
      }
      setOk(
        gradesSaved
          ? "Saved! Your subjects and grades are now in your application. Next: upload your marksheet photos."
          : "Subjects saved, but your tapped grades could not be saved. Please tap grades again in your application grade panel.",
      );
      await load();
    } catch (e: any) {
      setErr(e.message || "Could not save your check. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  const currentCase = cases[0] ?? null;
  const overall = summary?.overall_status;

  return (
    <div>
      <PageHeader
        title={`Hello, ${(user.full_name || user.username).split(" ")[0]}`}
        subtitle="Your credit transfer application, in simple steps. You only see your own information here."
      />
      {err && <ErrorNote message={err} />}
      {ok && <SuccessNote message={ok} />}

      {guest && !currentCase && (
        <Card className="mb-6">
          <h2 className="text-lg font-semibold mb-1">Finish saving your check</h2>
          <p className="text-sm text-ink-soft mb-3">
            You checked Semester 1–{guest.completed} before signing up. Save those
            subjects into your account now — you will not need to type them again.
          </p>
          <Button onClick={saveGuestCheck} disabled={busy}>
            {busy ? "Saving…" : "Save my check to my account"}
          </Button>
        </Card>
      )}

      {!currentCase && !guest && (
        <Card className="mb-6">
          <h2 className="text-lg font-semibold mb-2">Start your application</h2>
          <p className="text-sm text-ink-soft mb-4">
            First, tell us about your course. Then upload your marksheet. The office
            will check it and show your result here.
          </p>
          <Link
            to="/applications"
            className="inline-flex min-h-[52px] items-center justify-center rounded-sm bg-wine px-6 text-white font-semibold hover:bg-wine/90 transition-colors focus-visible:outline-2 focus-visible:outline-violet"
          >
            Start my application
            <ArrowRight className="w-4 h-4 ml-2" aria-hidden />
          </Link>
        </Card>
      )}

      {currentCase && (
        <>
          <Card className="mb-6">
            <div aria-live="polite">
              {overall === "eligible" ? (
                <p className="flex items-center gap-2 text-lg font-semibold">
                  <CheckCircle2 className="w-6 h-6 text-sage shrink-0" aria-hidden />
                  You look eligible for credit transfer
                </p>
              ) : overall === "not_eligible_yet" ? (
                <p className="flex items-center gap-2 text-lg font-semibold">
                  <XCircle className="w-6 h-6 text-danger shrink-0" aria-hidden />
                  Some subjects need work first
                </p>
              ) : (
                <p className="flex items-center gap-2 text-lg font-semibold">
                  <AlertTriangle className="w-6 h-6 text-ochre shrink-0" aria-hidden />
                  We are still checking your application
                </p>
              )}
              <p className="text-sm text-ink-soft mt-2">
                This is a preliminary idea until the office verifies your marksheet.
                Final transfer is confirmed in My Result after review.
              </p>
            </div>
            {summary && (
              <>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-4">
                  <MetricCard label="Credits earned (checked)" value={summary.totals.credits_earned_verified ?? summary.totals.credits_earned} tone="ink" note="verified by the office" />
                  <MetricCard label="Credits earned (your entries)" value={summary.totals.credits_earned_preliminary ?? 0} tone="ink" note="not yet verified" />
                  <MetricCard label="Credits you may keep" value={summary.totals.transferable_credits + (summary.totals.potential_credits ?? 0)} tone="sage" note="estimate — faculty confirm" />
                  <MetricCard label="Additional learning" value={summary.totals.bridge_credits} tone="ochre" note="credits you may need to study" />
                </div>
                <p className="text-xs text-ink-faint mt-2">
                  Checked, preliminary and estimated credits are kept separate.
                  Only your approved study plan (under Updates) counts officially.
                </p>
              </>
            )}
            {(currentCase.status === "draft" || currentCase.status === "action_required") && (
              <div className="mt-4">
                <Link
                  to={`/applications?case_id=${currentCase.id}&step=1`}
                  className="inline-flex min-h-[52px] items-center justify-center rounded-sm bg-wine px-6 text-white font-semibold hover:bg-wine/90 transition-colors focus-visible:outline-2 focus-visible:outline-violet"
                >
                  Continue my application
                  <ArrowRight className="w-4 h-4 ml-2" aria-hidden />
                </Link>
              </div>
            )}
            <div className="flex flex-wrap gap-2 mt-4">
              <Link
                to={`/my-result?case_id=${currentCase.id}`}
                className="inline-flex min-h-[52px] items-center justify-center rounded-sm bg-wine px-6 text-white font-semibold hover:bg-wine/90 transition-colors"
              >
                See my full result
                <ArrowRight className="w-4 h-4 ml-2" aria-hidden />
              </Link>
              <Link
                to={`/applications?case_id=${currentCase.id}`}
                className="inline-flex min-h-[52px] items-center justify-center rounded-sm border border-rule px-6 font-semibold text-ink hover:border-wine transition-colors"
              >
                Open my application
              </Link>
            </div>
          </Card>

          {nextTitle && (
            <Card className="mb-6" title="What to do next">
              <p className="font-semibold">{nextTitle}</p>
              <p className="text-sm text-ink-soft mt-1">{nextDetail}</p>
              <p className="text-sm mt-3 flex items-center gap-2">
                <FileUp className="w-4 h-4 text-wine shrink-0" aria-hidden />
                Marksheet files uploaded: <strong>{marksheetCount ?? "…"}</strong>
              </p>
              {marksheetCount === 0 && (
                <div className="mt-3">
                  <Link
                    to={`/applications?case_id=${currentCase.id}&step=2`}
                    className="inline-flex min-h-[52px] items-center justify-center rounded-sm bg-wine px-6 text-white font-semibold hover:bg-wine/90 transition-colors focus-visible:outline-2 focus-visible:outline-violet"
                  >
                    <FileUp className="w-4 h-4 mr-2" aria-hidden />
                    Upload my marksheet now
                  </Link>
                  <p className="text-xs text-ink-faint mt-2">
                    In your application, open Step 2, drop your marksheet
                    files there, and we will read them automatically.
                  </p>
                </div>
              )}
            </Card>
          )}

          {stages.length > 0 && (
            <Card className="mb-6" title="Your progress">
              <ol className="space-y-2">
                {stages.map((s) => (
                  <li key={s.key} className="flex items-start gap-2 text-sm">
                    {s.state === "done" ? (
                      <CheckCircle2 className="w-5 h-5 text-sage shrink-0" aria-hidden />
                    ) : (
                      <Circle className="w-5 h-5 text-ink-faint shrink-0" aria-hidden />
                    )}
                    <span>
                      <span className="font-semibold">{s.label}</span>
                      {s.note && <span className="text-ink-soft"> — {s.note}</span>}
                    </span>
                  </li>
                ))}
              </ol>
            </Card>
          )}
        </>
      )}

      <Card title="How it works">
        <ol className="list-decimal ml-5 space-y-1.5 text-sm text-ink-soft">
          <li>You fill your course details and upload marksheet photos.</li>
          <li>Our system makes a first check instantly.</li>
          <li>The office verifies your marksheet and confirms the final result.</li>
          <li>If a subject is missing, you will see a bridge course to complete.</li>
        </ol>
        <div className="mt-3">
          <Badge tone="info">Preliminary results are estimates — not official approval</Badge>
        </div>
        {!currentCase && (
          <p className="text-sm mt-3">
            <button type="button" className="text-wine font-semibold hover:underline" onClick={() => navigate("/applications")}>
              Start my application
            </button>
          </p>
        )}
      </Card>
    </div>
  );
}
