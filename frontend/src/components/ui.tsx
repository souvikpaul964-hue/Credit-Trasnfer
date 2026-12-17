import { ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ChevronDown, Loader2 } from "lucide-react";

export function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4 mb-6">
      <div>
        <h1 className="text-3xl md:text-4xl">{title}</h1>
        {subtitle && <p className="text-ink-soft mt-1 max-w-2xl text-sm leading-relaxed">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

export function Card({
  children,
  className = "",
  title,
  titleExtra,
}: {
  children: ReactNode;
  className?: string;
  title?: string;
  titleExtra?: ReactNode;
}) {
  return (
    <section className={`card rounded-sm p-5 ${className}`}>
      {title && (
        <div className="flex flex-wrap items-baseline justify-between gap-2 mb-3 pb-2 border-b border-rule">
          <h2 className="text-[15px] font-bold text-ink">{title}</h2>
          {titleExtra && <div className="text-xs">{titleExtra}</div>}
        </div>
      )}
      {children}
    </section>
  );
}

export function Badge({ tone = "neutral", children }: { tone?: string; children: ReactNode }) {
  const tones: Record<string, string> = {
    neutral: "bg-paper-deep text-ink-soft",
    success: "bg-sage/15 text-sage-ink",
    danger: "bg-danger/10 text-danger-ink",
    warn: "bg-ochre/20 text-[#7a5a00]",
    wine: "bg-wine/10 text-wine-soft",
    info: "bg-ink/10 text-ink-soft",
  };
  return <span className={`badge ${tones[tone] || tones.neutral}`}>{children}</span>;
}

const STATUS_TONES: Record<string, string> = {
  // success family
  eligible: "success",
  ok: "success",
  pass: "success",
  no_gap_assessed: "success",
  validated: "success",
  equivalent: "success",
  auto_covered: "success",
  reviewer_covered: "success",
  confirmed_none: "success",
  ready: "success",
  verified: "success",
  sufficient: "success",
  completed: "success",
  // danger family
  not_eligible: "danger",
  fail: "danger",
  assessed_gap: "danger",
  not_equivalent: "danger",
  still_gap: "danger",
  auto_not_covered: "danger",
  reviewer_not_covered: "danger",
  not_covered: "danger",
  disputed: "danger",
  insufficient: "danger",
  // warn family
  requires_review: "warn",
  review: "warn",
  incomplete: "warn",
  partial: "warn",
  potential_gap: "warn",
  provisional_incomplete: "warn",
  partial_extension_treated_as_covered: "warn",
  partial_extension_requires_review: "warn",
  equivalent_review_required: "warn",
  partial_recognition_bridge: "warn",
  policy_review_required: "warn",
  in_progress: "warn",
  awaiting_review: "warn",
  pending: "warn",
  pending_faculty_adjudication: "warn",
  // wine family — insufficient / unknown / abstaining
  unassessed: "wine",
  unresolved: "wine",
  unresolved_no_source_evidence: "wine",
  not_started: "neutral",
  open: "neutral",
  analysed: "info",
};

export function StatusBadge({ value }: { value: string | null | undefined }) {
  if (value === null || value === undefined || value === "") return <Badge>—</Badge>;
  const v = value.toLowerCase();
  let tone = STATUS_TONES[v];
  if (!tone) {
    if (v.includes("insufficient")) tone = "wine";
    else if (v.includes("abstain")) tone = "wine";
    else if (v.includes("unresolved")) tone = "wine";
    else if (v.includes("unassessed")) tone = "wine";
    else tone = "neutral";
  }
  return <Badge tone={tone}>{value.replace(/_/g, " ")}</Badge>;
}

/**
 * Maps the five real recommendation categories produced by
 * backend analysis_service.decide_recommendation() to a tone and a
 * plain-language label. The category string comes from the API — this
 * mapping never invents an academic decision.
 */
export function RecommendationBadge({ value }: { value: string | null | undefined }) {
  if (!value) return <Badge>—</Badge>;
  const map: Record<string, { tone: string; label: string }> = {
    equivalent_review_required: { tone: "success", label: "Equivalent under thresholds" },
    partial_recognition_bridge: { tone: "warn", label: "Partial — bridge learning indicated" },
    not_equivalent: { tone: "danger", label: "Not equivalent under thresholds" },
    policy_review_required: { tone: "danger", label: "Policy gate — review required" },
    insufficient_evidence: { tone: "wine", label: "Insufficient evidence" },
  };
  const m = map[value];
  if (!m) return <Badge>{value.replace(/_/g, " ")}</Badge>;
  return (
    <Badge tone={m.tone}>
      {m.label}
      <span className="ml-1 normal-case font-normal opacity-70">({value.replace(/_/g, " ")})</span>
    </Badge>
  );
}

export function EmptyState({
  message,
  action,
}: {
  message: string;
  action?: ReactNode;
}) {
  return (
    <div className="border border-dashed border-rule rounded-sm p-8 text-center text-ink-faint text-sm space-y-3">
      <p>{message}</p>
      {action && <div className="flex justify-center">{action}</div>}
    </div>
  );
}

export function LoadingBlock({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="border border-rule rounded-sm p-8 flex items-center justify-center gap-3 text-ink-faint text-sm">
      <Loader2 className="w-4 h-4 animate-spin text-wine" aria-hidden />
      <span>{label}</span>
    </div>
  );
}

/* Persistent inline banner + transient toast: the banner stays for re-reading,
 * the toast makes feedback visible when the user is scrolled away. The ref
 * guards against duplicate toasts (StrictMode double-effects, re-renders). */
function useBannerToast(message: string, kind: "success" | "error") {
  const last = useRef("");
  useEffect(() => {
    if (message && message !== last.current) {
      last.current = message;
      toast(message, kind);
    }
    if (!message) last.current = "";
  }, [message, kind]);
}

export function ErrorNote({ message }: { message: string }) {
  useBannerToast(message, "error");
  return (
    <div role="alert" className="bg-danger/5 border border-danger/30 text-danger-ink text-sm rounded-sm px-4 py-3 mb-4">
      {message}
    </div>
  );
}

export function SuccessNote({ message }: { message: string }) {
  useBannerToast(message, "success");
  return (
    <div role="status" className="bg-sage/10 border border-sage/30 text-sage-ink text-sm rounded-sm px-4 py-3 mb-4">
      {message}
    </div>
  );
}

export function InfoNote({ message }: { message: ReactNode }) {
  return (
    <div className="bg-ochre/10 border border-ochre/30 text-[#7a5a00] text-xs rounded-sm px-3 py-2">
      {message}
    </div>
  );
}

export function Field({
  label,
  children,
  hint,
  error,
}: {
  label: string;
  children: ReactNode;
  hint?: string;
  error?: string;
}) {
  return (
    <label className="block text-sm mb-3">
      <span className="block text-ink-soft font-semibold mb-1">{label}</span>
      {children}
      {error ? (
        <span className="block text-xs text-danger mt-1 font-medium">{error}</span>
      ) : hint ? (
        <span className="block text-xs text-ink-faint mt-0.5">{hint}</span>
      ) : null}
    </label>
  );
}

export const inputCls =
  "w-full border border-rule bg-white rounded-sm px-3 py-2 text-sm text-ink placeholder:text-ink-faint hover:border-ink-faint transition-colors";

/* ---------------------------------------------------------------------------
 * Button — sentence case, sized for pointer and touch (min ~40px), one
 * loading treatment. Variant names are the public API used across pages.
 * ------------------------------------------------------------------------- */
export function Button({
  children,
  onClick,
  variant = "primary",
  type = "button",
  disabled,
  loading = false,
  size = "md",
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: "primary" | "secondary" | "ghost" | "danger";
  type?: "button" | "submit";
  disabled?: boolean;
  loading?: boolean;
  size?: "sm" | "md";
}) {
  const styles: Record<string, string> = {
    primary:
      "bg-wine text-white hover:bg-wine-soft border border-transparent disabled:opacity-50",
    secondary:
      "bg-white border border-rule text-ink hover:bg-paper-deep disabled:opacity-50",
    ghost:
      "bg-transparent border border-transparent text-ink-soft hover:bg-paper-deep hover:text-ink disabled:opacity-50",
    danger: "bg-danger text-white hover:bg-[#b91c1c] border border-transparent disabled:opacity-50",
  };
  const sizes: Record<string, string> = {
    sm: "text-xs px-2.5 py-1.5",
    md: "text-[13px] px-4 py-2.5",
  };
  return (
    <button
      type={type}
      onClick={onClick}
      disabled={disabled || loading}
      className={`inline-flex items-center justify-center gap-1.5 font-semibold rounded-sm transition-colors cursor-pointer disabled:cursor-not-allowed ${styles[variant]} ${sizes[size]}`}
    >
      {loading && <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden />}
      {children}
    </button>
  );
}

/* ---------------------------------------------------------------------------
 * MetricCard — compact labelled statistic used on dashboards and summary
 * strips. `tone` tints the accent rule; the number itself stays ink for
 * contrast. `value` renders verbatim (callers pass "—" for missing data —
 * never zero-fill).
 * ------------------------------------------------------------------------- */
export function MetricCard({
  label,
  value,
  note,
  tone = "ink",
  className = "",
}: {
  label: string;
  value: ReactNode;
  note?: ReactNode;
  tone?: "ink" | "wine" | "ochre" | "sage" | "danger";
  className?: string;
}) {
  const accent: Record<string, string> = {
    ink: "border-l-ink-soft",
    wine: "border-l-wine",
    ochre: "border-l-ochre",
    sage: "border-l-sage",
    danger: "border-l-danger",
  };
  return (
    <div className={`card rounded-sm p-4 border-l-2 ${accent[tone]} ${className}`}>
      <p className="text-[11px] font-semibold uppercase tracking-[0.12em] text-ink-faint">{label}</p>
      <p className="font-display text-2xl md:text-3xl mt-1 text-ink leading-tight break-words">{value}</p>
      {note && <p className="text-xs text-ink-faint mt-1 leading-snug">{note}</p>}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * ScoreMeter — horizontal 0..1 bar. A null/undefined value renders an
 * explicit "no score" state (never a zero bar). Status chip rides alongside.
 * ------------------------------------------------------------------------- */
export function ScoreMeter({
  value,
  label,
  status,
  showScale = true,
  height = "h-2.5",
  color = "bg-wine",
  max = 1,
}: {
  value: number | null | undefined;
  label?: string;
  status?: string | null;
  showScale?: boolean;
  height?: string;
  color?: string;
  max?: number;
}) {
  const hasValue = typeof value === "number" && Number.isFinite(value) && max > 0;
  const pct = hasValue ? Math.min(100, Math.max(0, (value! / max) * 100)) : 0;
  return (
    <div className="w-full">
      {(label || status) && (
        <div className="flex flex-wrap items-center justify-between gap-2 mb-1">
          {label && <span className="text-xs font-semibold uppercase tracking-wider text-ink-soft">{label}</span>}
          {status && <StatusBadge value={status} />}
        </div>
      )}
      {hasValue ? (
        <>
          <div
            className={`w-full ${height} bg-paper-deep rounded-full overflow-hidden border border-rule`}
            role="meter"
            aria-valuenow={Number(value!.toFixed(3))}
            aria-valuemin={0}
            aria-valuemax={max}
            aria-label={label || "score"}
          >
            <div className={`h-full ${color} rounded-full transition-all duration-500`} style={{ width: `${pct}%` }} />
          </div>
          <div className="flex justify-between mt-0.5">
            {showScale && <span className="text-[10px] mono text-ink-faint">0</span>}
            <span className="text-xs mono font-semibold text-ink">{value!.toFixed(3)}</span>
            {showScale && <span className="text-[10px] mono text-ink-faint">{max}</span>}
          </div>
        </>
      ) : (
        <div className="border border-dashed border-rule rounded-sm px-3 py-2 text-xs text-ink-faint italic">
          No score — insufficient evidence (not zero)
        </div>
      )}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * CoverageBar — stacked covered / not-covered / unresolved / other segments.
 * Unresolved is always visually distinct (hatched-look ochre outline) and
 * labelled, never lumped into "not covered".
 * ------------------------------------------------------------------------- */
export type CoverageSegment = { key: string; label: string; count: number; className: string };

export function CoverageBar({ segments, total }: { segments: CoverageSegment[]; total?: number }) {
  const sum = total ?? segments.reduce((a, s) => a + s.count, 0);
  if (sum <= 0) {
    return <div className="text-xs text-ink-faint italic py-2">No outcomes to display.</div>;
  }
  return (
    <div>
      <div
        className="flex w-full h-4 rounded-sm overflow-hidden border border-rule bg-paper-deep"
        role="img"
        aria-label={segments.map((s) => `${s.label}: ${s.count}`).join(", ")}
      >
        {segments
          .filter((s) => s.count > 0)
          .map((s) => (
            <div
              key={s.key}
              className={`${s.className} h-full border-r border-white/50 last:border-r-0`}
              style={{ width: `${(s.count / sum) * 100}%` }}
              title={`${s.label}: ${s.count}`}
            />
          ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 mt-2">
        {segments.map((s) => (
          <span key={s.key} className="inline-flex items-center gap-1.5 text-xs text-ink-soft">
            <span className={`inline-block w-2.5 h-2.5 rounded-sm border border-rule ${s.className}`} aria-hidden />
            {s.label}
            <span className="mono font-semibold">{s.count}</span>
          </span>
        ))}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Collapsible — progressive-disclosure panel. Default-closed so executive
 * summaries stay scannable while calculation detail remains one click away.
 * ------------------------------------------------------------------------- */
export function Collapsible({
  title,
  children,
  defaultOpen = false,
  meta,
}: {
  title: ReactNode;
  children: ReactNode;
  defaultOpen?: boolean;
  meta?: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="border border-rule rounded-sm bg-white/40">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="w-full flex items-center justify-between gap-3 px-4 py-2.5 text-left hover:bg-paper-deep/60 transition-colors"
      >
        <span className="flex flex-wrap items-center gap-2 min-w-0">
          <span className="text-sm font-semibold text-ink">{title}</span>
          {meta}
        </span>
        <ChevronDown
          className={`w-4 h-4 shrink-0 text-ink-faint transition-transform duration-200 ${open ? "rotate-180" : ""}`}
          aria-hidden
        />
      </button>
      {open && <div className="px-4 pb-4 border-t border-rule pt-3">{children}</div>}
    </div>
  );
}

export function EquationBlock({
  name,
  formula,
  result,
  steps,
  explanation,
}: {
  name: string;
  formula: string;
  result?: ReactNode;
  steps?: string[];
  explanation?: string;
}) {
  return (
    <div className="border-l-2 border-ochre bg-paper/60 pl-4 py-2 mb-3">
      <p className="text-xs font-semibold uppercase tracking-wider text-wine">{name}</p>
      <p className="mono text-sm mt-1 text-ink">{formula}</p>
      {result !== undefined && <p className="mono text-sm mt-1 font-semibold">Result: {result}</p>}
      {steps && steps.length > 0 && (
        <ol className="mt-2 space-y-0.5 text-xs text-ink-soft mono list-decimal list-inside">
          {steps.map((s, i) => (
            <li key={i}>{s}</li>
          ))}
        </ol>
      )}
      {explanation && <p className="text-xs text-ink-faint mt-2 italic">{explanation}</p>}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Small presentational helpers shared by analysis screens.
 * ------------------------------------------------------------------------- */
export function KeyValue({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="min-w-0">
      <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-ink-faint">{label}</p>
      <p className="text-sm text-ink mt-0.5 break-words">
        {value === null || value === undefined || value === "" ? (
          <span className="text-ink-faint italic">not recorded</span>
        ) : (
          value
        )}
      </p>
    </div>
  );
}

export function fmtScore(v: number | null | undefined, digits = 3): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return v.toFixed(digits);
}

export function fmtNum(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return v.toLocaleString(undefined, { maximumFractionDigits: digits });
}

export function fmtDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function fmtPct(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `${(v * 100).toFixed(digits)}%`;
}

/* ---------------------------------------------------------------------------
 * Toast — lightweight module-level notifications. Call toast(msg, kind)
 * from anywhere; mount <ToastHost /> once in the app shell. Errors stay
 * longer; every toast is announced (role=status / role=alert).
 * ------------------------------------------------------------------------- */
type ToastItem = { id: number; kind: "success" | "error" | "info"; message: string };
let toastItems: ToastItem[] = [];
let toastSeq = 0;
const toastListeners = new Set<(items: ToastItem[]) => void>();

function publishToasts() {
  for (const l of toastListeners) l(toastItems);
}

export function toast(message: string, kind: ToastItem["kind"] = "info") {
  const item: ToastItem = { id: ++toastSeq, kind, message };
  toastItems = [...toastItems, item];
  publishToasts();
  setTimeout(() => {
    toastItems = toastItems.filter((t) => t.id !== item.id);
    publishToasts();
  }, kind === "error" ? 6000 : 4000);
}

export function ToastHost() {
  const [items, setItems] = useState<ToastItem[]>(toastItems);
  useEffect(() => {
    toastListeners.add(setItems);
    return () => {
      toastListeners.delete(setItems);
    };
  }, []);
  if (items.length === 0) return null;
  const tones: Record<string, string> = {
    success: "border-sage/40 text-sage",
    error: "border-danger/40 text-danger",
    info: "border-wine/40 text-wine",
  };
  return (
    <div
      className="fixed bottom-4 right-4 z-50 flex flex-col gap-2 max-w-sm print:hidden"
      aria-live="polite"
    >
      {items.map((t) => (
        <div
          key={t.id}
          role={t.kind === "error" ? "alert" : "status"}
          className={`bg-white border ${tones[t.kind]} rounded-sm px-4 py-3 text-sm font-medium shadow-pop animate-[pageIn_0.2s_ease-out]`}
        >
          {t.message}
        </div>
      ))}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Dialog — modal for confirmations and focused forms. Esc and overlay
 * click close it (user control); focus moves in and returns on close.
 * ------------------------------------------------------------------------- */
export function Dialog({
  open,
  title,
  onClose,
  children,
  footer,
}: {
  open: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
}) {
  const ref = useState<{ el: HTMLDivElement | null }>({ el: null })[0];
  useEffect(() => {
    if (!open) return;
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
        return;
      }
      // Focus trap: Tab cycles inside the dialog (NN/g keyboard access).
      if (e.key === "Tab" && ref.el) {
        const focusables = ref.el.querySelectorAll<HTMLElement>(
          'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'
        );
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (e.shiftKey && (active === first || active === ref.el)) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && (active === last || active === ref.el)) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    ref.el?.querySelector<HTMLElement>("button, [href], input, select, textarea")?.focus();
    return () => {
      document.removeEventListener("keydown", onKey);
      previouslyFocused?.focus?.();
    };
  }, [open, onClose, ref]);
  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-ink/40 print:hidden"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={(el) => {
          ref.el = el;
        }}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="bg-white border border-rule rounded-sm shadow-pop w-full max-w-lg max-h-[85vh] overflow-y-auto"
      >
        <div className="flex items-center justify-between gap-3 px-5 py-4 border-b border-rule">
          <h2 className="text-[15px] font-bold text-ink">{title}</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close dialog"
            className="text-ink-faint hover:text-ink text-lg leading-none cursor-pointer"
          >
            ×
          </button>
        </div>
        <div className="px-5 py-4 text-sm text-ink">{children}</div>
        {footer && (
          <div className="flex justify-end gap-2 px-5 py-3 border-t border-rule bg-paper">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * Breadcrumb — where am I. Deep links keep working: each crumb with `to`
 * renders as a router link, the last crumb is plain text.
 * ------------------------------------------------------------------------- */
export function Breadcrumb({ items }: { items: { label: string; to?: string }[] }) {
  if (items.length === 0) return null;
  return (
    <nav aria-label="Breadcrumb" className="mb-3">
      <ol className="flex flex-wrap items-center gap-1.5 text-xs text-ink-faint">
        {items.map((it, i) => (
          <li key={`${it.label}-${i}`} className="flex items-center gap-1.5">
            {i > 0 && <span aria-hidden>/</span>}
            {it.to && i < items.length - 1 ? (
              <Link to={it.to} className="hover:text-wine hover:underline">
                {it.label}
              </Link>
            ) : (
              <span className={i === items.length - 1 ? "text-ink-soft font-semibold" : ""}>
                {it.label}
              </span>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

/* ---------------------------------------------------------------------------
 * Skeleton — loading placeholders that reserve space (no layout shift).
 * ------------------------------------------------------------------------- */
export function Skeleton({
  width = "100%",
  height = "1rem",
  className = "",
}: {
  width?: string;
  height?: string;
  className?: string;
}) {
  return (
    <span
      className={`skeleton block ${className}`}
      style={{ width, height }}
      aria-hidden
    />
  );
}

export function SkeletonRows({ rows = 4 }: { rows?: number }) {
  return (
    <div className="space-y-2 py-2" role="status" aria-label="Loading">
      {Array.from({ length: rows }, (_, i) => (
        <Skeleton key={i} height="1.25rem" width={i % 2 ? "92%" : "100%"} />
      ))}
    </div>
  );
}

/* ---------------------------------------------------------------------------
 * InfoTip — inline help. Hover or keyboard focus reveals the explanation;
 * never the only source of a critical fact (accessible text stays visible).
 * ------------------------------------------------------------------------- */
export function InfoTip({ text }: { text: string }) {
  return (
    <span className="relative group inline-flex align-middle ml-1">
      <span
        tabIndex={0}
        role="button"
        aria-label={`More info: ${text}`}
        className="inline-flex items-center justify-center w-4 h-4 rounded-full border border-rule text-[10px] font-bold text-ink-faint cursor-help hover:border-wine hover:text-wine"
      >
        ?
      </span>
      <span
        role="tooltip"
        className="pointer-events-none absolute bottom-full left-1/2 -translate-x-1/2 mb-1.5 w-56 rounded-sm border border-rule bg-white px-3 py-2 text-xs font-normal normal-case leading-snug text-ink-soft shadow-pop opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 transition-opacity z-40"
      >
        {text}
      </span>
    </span>
  );
}

/* ---------------------------------------------------------------------------
 * Tabs — one tablist implementation for every tabbed page. Active tab is
 * marked by border + text weight + aria-selected (never color alone).
 * ------------------------------------------------------------------------- */
export function Tabs<T extends string>({
  tabs,
  active,
  onChange,
  ariaLabel,
}: {
  tabs: { key: T; label: string; icon?: ReactNode; badge?: ReactNode }[];
  active: T;
  onChange: (key: T) => void;
  ariaLabel?: string;
}) {
  return (
    <div role="tablist" aria-label={ariaLabel} className="flex flex-wrap gap-1 border-b border-rule mb-4">
      {tabs.map((t) => {
        const isActive = active === t.key;
        return (
          <button
            key={t.key}
            role="tab"
            aria-selected={isActive}
            onClick={() => onChange(t.key)}
            className={`inline-flex items-center gap-2 px-4 py-2.5 text-[13px] font-semibold border-b-2 -mb-px transition-colors cursor-pointer ${
              isActive
                ? "border-violet text-wine"
                : "border-transparent text-ink-faint hover:text-ink-soft"
            }`}
          >
            {t.icon}
            {t.label}
            {t.badge}
          </button>
        );
      })}
    </div>
  );
}
