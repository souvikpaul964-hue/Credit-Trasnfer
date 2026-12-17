import { Link } from "react-router-dom";

const STAGES = [
  { idx: 1, label: "Profile", path: (c: string, _a?: string) => `/students?case_id=${c}` },
  { idx: 2, label: "Records", path: (c: string, _a?: string) => `/records?case_id=${c}` },
  { idx: 3, label: "Analysis", path: (c: string, _a?: string) => `/analysis?case_id=${c}` },
  { idx: 4, label: "Outcomes", path: (c: string, a?: string) => `/outcomes?case_id=${c}&analysis_id=${a}` },
  { idx: 5, label: "Equivalence", path: (c: string, a?: string) => `/equivalence?case_id=${c}&analysis_id=${a}` },
  { idx: 6, label: "Competency gaps", path: (c: string, a?: string) => `/competencies?case_id=${c}&analysis_id=${a}` },
  { idx: 7, label: "Recovery", path: (c: string, a?: string) => `/recovery?case_id=${c}&analysis_id=${a}` },
  { idx: 8, label: "Report", path: (c: string, a?: string) => `/report?case_id=${c}&analysis_id=${a}` },
];

export default function WorkflowStepper({
  caseId,
  analysisId,
  current,
}: {
  caseId: string;
  analysisId: string;
  current: number;
}) {
  return (
    <nav aria-label="Recovery workflow" className="mb-6">
      <ol className="flex flex-wrap gap-1.5">
        {STAGES.map((s) => {
          const active = s.idx === current;
          const to = s.idx <= 3 ? s.path(caseId) : s.path(caseId, analysisId);
          const usable = Boolean(caseId) && (s.idx <= 3 || Boolean(analysisId));
          return (
            <li key={s.idx}>
              {usable ? (
                <Link
                  to={to}
                  className={`inline-flex items-center gap-1.5 rounded-sm border px-2.5 py-1 text-[11px] font-semibold transition-colors ${
                    active
                      ? "border-wine bg-wine text-white"
                      : "border-rule bg-white/60 text-ink-soft hover:border-wine hover:text-wine"
                  }`}
                >
                  <span className="mono opacity-70">{s.idx}</span>
                  {s.label}
                </Link>
              ) : (
                <span className="inline-flex items-center gap-1.5 rounded-sm border border-dashed border-rule px-2.5 py-1 text-[11px] text-ink-faint">
                  <span className="mono">{s.idx}</span>
                  {s.label}
                </span>
              )}
            </li>
          );
        })}
      </ol>
      <p className="mt-1.5 text-[10px] text-ink-faint">
        Same case_id and analysis_id are carried through every step; back/forward navigation never loses the
        case context. No step here approves credit or admission.
      </p>
    </nav>
  );
}
