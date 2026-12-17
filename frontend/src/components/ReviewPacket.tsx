import { useEffect, useState } from "react";
import { eligibilityApi } from "../lib/api";
import { Badge, Button, Card } from "./ui";

/**
 * Reviewer packet (admin interim now, assigned faculty later): the AI
 * preliminary evaluation plus exception flags, so the reviewer only checks
 * what is uncertain instead of evaluating everything manually. students
 * get a 403 from the API and this card simply does not render.
 */
export default function ReviewPacket({ caseId }: { caseId: number }) {
  const [packet, setPacket] = useState<any>(null);
  const [verifying, setVerifying] = useState(false);
  const [verifyMsg, setVerifyMsg] = useState("");

  useEffect(() => {
    let cancelled = false;
    eligibilityApi
      .packet(caseId)
      .then((p) => {
        if (!cancelled) setPacket(p);
      })
      .catch(() => {
        if (!cancelled) setPacket(null);
      });
    return () => {
      cancelled = true;
    };
  }, [caseId]);

  const prelimCodes: string[] = (packet?.eligibility?.subjects ?? [])
    .filter((s: any) => s.grade_source === "preliminary")
    .map((s: any) => s.course_code);

  const verifyAll = async () => {
    setVerifying(true);
    setVerifyMsg("");
    try {
      const res = await eligibilityApi.verifyPreliminary(caseId, prelimCodes);
      setVerifyMsg(`Verified ${res.verified?.length ?? 0} subject(s) against the marksheet.`);
      setPacket(await eligibilityApi.packet(caseId));
    } catch (ex: any) {
      setVerifyMsg(ex.message || "Verification failed. Please try again.");
    } finally {
      setVerifying(false);
    }
  };

  if (!packet) return null;
  const elig = packet.eligibility;
  const flags: any[] = packet.flags ?? [];

  return (
    <Card
      title="Reviewer packet — AI preliminary evaluation"
      titleExtra={<span className="text-ink-faint">check exceptions first, then decide</span>}
    >
      {elig && (
        <p className="text-sm text-ink-soft mb-3">
          Completed Semester {elig.completed_semester} ({elig.source_year ?? "—"}) →
          join Semester {elig.join_semester} of {elig.target_year ?? "—"} · Transferable{" "}
          <strong className="text-ink">{elig.totals.transferable_credits} credits</strong> ·
          Bridge {elig.totals.bridge_credits} · Still checking {elig.totals.pending_credits}
          {packet.case?.abc_id && (
            <> · ABC ID <span className="mono">{packet.case.abc_id}</span></>
          )}
        </p>
      )}

      {flags.length === 0 ? (
        <p className="text-sm text-ink-soft">No exception flags — evaluation is clean.</p>
      ) : (
        <ul className="space-y-1.5">
          {flags.map((f, i) => (
            <li key={i} className="flex flex-wrap items-center gap-2 text-sm">
              <Badge
                tone={
                  f.level === "blocker" || f.level === "missing"
                    ? "danger"
                    : f.level === "verify"
                      ? "info"
                      : "warn"
                }
              >
                {f.level}
              </Badge>
              <span>{f.text}</span>
            </li>
          ))}
        </ul>
      )}

      {packet.documents?.length > 0 && (
        <p className="text-xs text-ink-faint mt-3">
          Uploaded files:{" "}
          {packet.documents.map((d: any) => d.original_filename).join(", ")}
        </p>
      )}
      {prelimCodes.length > 0 && (
        <div className="mt-3">
          <Button onClick={verifyAll} disabled={verifying}>
            {verifying ? "Verifying…" : "Verify entered grades against marksheet"}
          </Button>
          <span className="text-xs text-ink-faint ml-2">
            {prelimCodes.length} entered grade(s) waiting for verification
          </span>
          {verifyMsg && <p className="text-sm mt-2">{verifyMsg}</p>}
        </div>
      )}
      <p className="text-xs text-ink-faint mt-2">
        Accept clean rows and correct exceptions in Records / Faculty Workspace,
        then publish the final decision from Decisions.
      </p>
    </Card>
  );
}
