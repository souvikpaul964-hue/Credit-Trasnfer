import {
  Badge,
  Card,
  EmptyState,
  MetricCard,
  fmtNum,
} from "./ui";
import {
  CreditCategory,
  CreditMetric,
  RecordsSummaryRow,
  RecordsSummarySection,
} from "../lib/api";

/* ---------------------------------------------------------------------------
 * Credit-category presentation.
 *
 * The three stored course kinds stay strictly separate in the UI:
 *   credit_bearing        — carries credit
 *   zero_credit_audit     — carries no credit, tracked as audit
 *   gpc                   — carries no credit, tracked as GPC / qualifying
 *   unclassified_zero_credit — flagged for manual review, never assumed audit
 * ------------------------------------------------------------------------- */

export const CATEGORY_TONES: Record<CreditCategory, string> = {
  credit_bearing: "success",
  zero_credit_audit: "wine",
  gpc: "info",
  unclassified_zero_credit: "warn",
};

export function CreditCategoryBadge({ category, label }: { category: CreditCategory; label?: string | null }) {
  return <Badge tone={CATEGORY_TONES[category] ?? "neutral"}>{label || category.replace(/_/g, " ")}</Badge>;
}

/* ---------------------------------------------------------------------------
 * Metric strip — renders the separated metrics side by side. They are never
 * summed: each tile states its own unit (credits or courses).
 * ------------------------------------------------------------------------- */
export function CreditMetricStrip({
  metrics,
  order,
  className = "",
}: {
  metrics: Record<string, CreditMetric>;
  order: string[];
  className?: string;
}) {
  const tiles = order.map((k) => metrics[k]).filter(Boolean);
  if (tiles.length === 0) return null;
  return (
    <div className={`grid grid-cols-2 md:grid-cols-4 gap-3 ${className}`}>
      {tiles.map((m) => (
        <MetricCard
          key={m.key}
          label={m.label}
          value={fmtNum(m.value, 2)}
          tone={
            m.unit === "courses"
              ? m.key.includes("gpc")
                ? "ink"
                : m.key.includes("audit")
                  ? "wine"
                  : "ochre"
              : m.counts_as_earned
                ? "sage"
                : "ink"
          }
          note={
            <>
              {m.definition}
              <span className="block mt-1 text-ink-faint">
                {m.unit === "courses" ? "count · " : "credits · "}
                {m.basis}
              </span>
            </>
          }
        />
      ))}
    </div>
  );
}

/** The canonical metric order used everywhere the metrics are shown. */
export const CREDIT_METRIC_ORDER = [
  "source_curriculum_credits",
  "verified_earned_credits",
  "potential_transferable_credits",
  "faculty_approved_transferable_credits",
  "target_requirement_credits",
  "zero_credit_audit_requirements",
  "gpc_requirements",
];

/* ---------------------------------------------------------------------------
 * Records table for one credit category.
 * ------------------------------------------------------------------------- */
export function CreditCategoryTable({
  section,
  emptyMessage,
}: {
  section: RecordsSummarySection | undefined;
  emptyMessage: string;
}) {
  if (!section || section.rows.length === 0) {
    return <EmptyState message={emptyMessage} />;
  }
  return (
    <>
      <div className="flex flex-wrap gap-2 mb-2 text-[11px]">
        <Badge tone="neutral">{section.count} course(s)</Badge>
        <Badge tone="info">{fmtNum(section.credits, 2)} credits</Badge>
        {section.workload_hours > 0 && (
          <Badge tone="neutral">{fmtNum(section.workload_hours, 1)} workload hours</Badge>
        )}
      </div>
      <div className="overflow-x-auto">
        <table className="data w-full">
          <thead>
            <tr>
              <th>Record</th>
              <th>Course</th>
              <th>Role</th>
              <th>Category</th>
              <th>Credits</th>
              <th>Workload (h)</th>
              <th>Sem</th>
              <th>Classification basis</th>
            </tr>
          </thead>
          <tbody>
            {section.rows.map((row) => (
              <CreditRow key={row.record_id} row={row} />
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function CreditRow({ row }: { row: RecordsSummaryRow }) {
  return (
    <tr className="hover:bg-paper-deep/50">
      <td className="mono text-xs">{row.record_id}</td>
      <td className="text-xs">
        <span className="mono">{row.course_code ?? "—"}</span>
        {row.course_title ? <span className="text-ink-soft"> · {row.course_title}</span> : null}
      </td>
      <td>
        <Badge tone={row.role === "source" ? "success" : "wine"}>{row.role}</Badge>
      </td>
      <td>
        <CreditCategoryBadge category={row.credit_category} label={row.credit_category_label} />
        {row.needs_manual_review && (
          <span className="ml-1">
            <Badge tone="warn">review</Badge>
          </span>
        )}
      </td>
      <td className="mono text-xs">{row.credits ?? "—"}</td>
      <td className="mono text-xs">{row.workload_hours ?? "—"}</td>
      <td className="mono text-xs">{row.semester ?? "—"}</td>
      <td className="text-[11px] text-ink-soft">{row.classification_basis_label}</td>
    </tr>
  );
}

/* ---------------------------------------------------------------------------
 * Section shell used by the Records page and the Student Overview.
 * ------------------------------------------------------------------------- */
export function CreditCategorySection({
  title,
  description,
  section,
  emptyMessage,
  tone = "ink",
}: {
  title: string;
  description: string;
  section: RecordsSummarySection | undefined;
  emptyMessage: string;
  tone?: "ink" | "wine" | "ochre" | "sage" | "danger";
}) {
  return (
    <Card
      className="mb-6"
      title={title}
      titleExtra={
        section ? (
          <span className="text-[11px] text-ink-faint font-normal">
            {section.count} course(s) · {fmtNum(section.credits, 2)} credits
          </span>
        ) : undefined
      }
    >
      <p className="text-xs text-ink-soft mb-3">{description}</p>
      <CreditCategoryTable section={section} emptyMessage={emptyMessage} />
      {section && section.rows.some((r) => r.needs_manual_review) && (
        <ul className="mt-3 text-[11px] text-ink-faint list-disc pl-4 space-y-0.5">
          {section.rows
            .filter((r) => r.needs_manual_review)
            .flatMap((r) => r.review_reasons.map((reason) => `${r.course_code ?? r.record_id}: ${reason}`))
            .map((reason, i) => (
              <li key={i}>{reason}</li>
            ))}
        </ul>
      )}
    </Card>
  );
}
