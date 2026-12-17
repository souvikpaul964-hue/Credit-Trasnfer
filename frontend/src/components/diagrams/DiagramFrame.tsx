import type { ReactNode } from "react";

/* ---------------------------------------------------------------------------
 * DiagramFrame — shared chrome for the five signature diagrams: title,
 * subtitle, legend (dot + text, never color alone) and a source caption.
 * Flat enterprise card, no gradients, reduced-motion safe.
 * ------------------------------------------------------------------------- */

export interface DiagramLegendEntry {
  /** Tailwind bg token class for the legend dot, e.g. "bg-violet". */
  dot: string;
  label: string;
}

export function DiagramFrame({
  title,
  subtitle,
  legend,
  caption,
  children,
}: {
  title: string;
  subtitle?: string;
  legend?: DiagramLegendEntry[];
  caption?: string;
  children: ReactNode;
}) {
  return (
    <figure className="rounded-lg border border-rule bg-card overflow-hidden">
      <header className="flex flex-wrap items-start justify-between gap-x-5 gap-y-2 border-b border-rule px-4 py-3 sm:px-5">
        <div className="min-w-0">
          <figcaption className="text-sm font-semibold text-ink">{title}</figcaption>
          {subtitle && (
            <p className="mt-0.5 text-[13px] leading-snug text-ink-soft">{subtitle}</p>
          )}
        </div>
        {legend && legend.length > 0 && (
          <ul className="flex flex-wrap items-center gap-x-4 gap-y-1">
            {legend.map((entry) => (
              <li key={entry.label} className="flex items-center gap-1.5">
                <span
                  className={`inline-block w-2.5 h-2.5 rounded-full ring-1 ring-ink/10 ${entry.dot}`}
                  aria-hidden
                />
                <span className="text-[12px] text-ink-soft">{entry.label}</span>
              </li>
            ))}
          </ul>
        )}
      </header>
      <div className="px-4 py-4 sm:px-5 sm:py-5">{children}</div>
      {caption && (
        <footer className="border-t border-rule bg-paper px-4 py-2.5 sm:px-5 text-[12px] leading-snug text-ink-faint">
          {caption}
        </footer>
      )}
    </figure>
  );
}
