import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { AuthUser, StudentCase, studentsApi } from "../lib/api";
import Account from "./Account";
import { Badge, Card, EmptyState, PageHeader } from "../components/ui";

/**
 * My Profile: account settings (reused Account page) kept separate from
 * application-specific academic information, which is read-only here and
 * edited through the guided application. Changing account details never
 * rewrites submitted application snapshots (server-side, by design).
 */
export default function ProfilePage({ user }: { user: AuthUser }) {
  const [cases, setCases] = useState<StudentCase[]>([]);

  useEffect(() => {
    studentsApi.list(false).then(setCases).catch(() => setCases([]));
  }, []);

  return (
    <div className="space-y-6">
      <PageHeader
        title="My Profile"
        subtitle="Your account and your study information. Application details are edited in My Application."
      />

      <Account user={user} />

      <Card title="Your studies">
        {cases.length === 0 ? (
          <EmptyState message="No application yet. Your previous studies and new curriculum will be shown here once you start." />
        ) : (
          <ul className="space-y-3">
            {cases.map((c) => (
              <li key={c.id} className="border-b border-rule pb-3 last:border-0 text-sm">
                <p className="font-semibold">
                  {c.programme || "Programme"} — {c.previous_institution || "—"} → {c.target_institution || "—"}
                </p>
                <p className="text-ink-soft mt-0.5">
                  Previous studies: {c.source_curriculum_version || "not selected yet"} · New curriculum:{" "}
                  {c.target_curriculum_version || "not selected yet"}
                  {c.curriculum_pin_status === "proposed" && " (waiting for faculty confirmation)"}
                  {c.curriculum_pin_status === "pinned" && " (confirmed by faculty)"}
                </p>
                <p className="mt-1.5 flex items-center gap-2">
                  <Badge tone={c.status === "draft" ? "neutral" : "info"}>{c.status.replace(/_/g, " ")}</Badge>
                  <Link className="text-wine font-semibold hover:underline" to={`/applications?case_id=${c.id}`}>
                    Open in My Application
                  </Link>
                </p>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
