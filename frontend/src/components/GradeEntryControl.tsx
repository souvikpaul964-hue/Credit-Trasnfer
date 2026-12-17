import { useEffect, useState } from "react";
import { publicApi, type GradeEntryInfo } from "../lib/api";
import { inputCls } from "./ui";

/**
 * Dynamic grade entry (Phase 3A): symbols come ONLY from the canonical
 * grading-entry endpoint (established institutional scale). When no
 * authorized scale exists there are no tap buttons at all — the student
 * transcribes the grade exactly as printed, and it stays unverified.
 * Free transcription is always available alongside established symbols.
 * This component contains no grade list of its own.
 */

let cached: Promise<GradeEntryInfo> | null = null;
function loadEntry(): Promise<GradeEntryInfo> {
  if (!cached) {
    cached = publicApi.gradingEntry().catch(() => ({
      established: false,
      status: "unverified",
      symbols: [],
      free_text_allowed: true,
      explanation: "",
    }));
  }
  return cached;
}

export function useGradeEntryInfo(): GradeEntryInfo | null {
  const [info, setInfo] = useState<GradeEntryInfo | null>(null);
  useEffect(() => {
    let live = true;
    loadEntry().then((r) => {
      if (live) setInfo(r);
    });
    return () => {
      live = false;
    };
  }, []);
  return info;
}

export default function GradeEntryControl({
  courseCode,
  value,
  onChange,
  info,
}: {
  courseCode: string;
  value: string;
  onChange: (grade: string) => void;
  info: GradeEntryInfo | null;
}) {
  const [draft, setDraft] = useState(value || "");
  useEffect(() => setDraft(value || ""), [value]);

  const commitDraft = (raw: string) => {
    setDraft(raw);
    const cleaned = raw.trim().toUpperCase().slice(0, 8);
    if (cleaned) onChange(cleaned);
    else onChange("");
  };

  const symbols = info?.established ? info.symbols : [];
  return (
    <div className="mt-2 space-y-2">
      {symbols.length > 0 && (
        <div
          className="flex flex-wrap gap-1.5"
          role="group"
          aria-label={`Grade for ${courseCode}`}
        >
          {symbols.map((s) => {
            const active = value === s.symbol;
            return (
              <button
                key={s.symbol}
                type="button"
                aria-pressed={active}
                aria-label={`Grade ${s.symbol} for ${courseCode}`}
                onClick={() => onChange(s.symbol)}
                className={`min-h-[44px] min-w-[44px] px-3 rounded-sm border text-sm font-semibold transition-colors focus-visible:outline-2 focus-visible:outline-violet ${
                  active
                    ? "bg-navy text-white border-navy"
                    : "bg-white text-ink border-rule hover:border-navy"
                }`}
              >
                {s.symbol}
              </button>
            );
          })}
        </div>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <label className="text-xs text-ink-soft" htmlFor={`grade-free-${courseCode}`}>
          Grade as printed on your marksheet
        </label>
        <input
          id={`grade-free-${courseCode}`}
          className={`${inputCls} w-28 uppercase`}
          maxLength={8}
          autoComplete="off"
          aria-label={`Grade as printed for ${courseCode}`}
          placeholder={symbols.length ? "Other" : "e.g. as printed"}
          value={draft}
          onChange={(e) => commitDraft(e.target.value)}
        />
        {value && info?.established && !symbols.some((s) => s.symbol === value) && (
          <span className="text-[11px] text-ochre" role="note">
            Recorded as printed — not in the established scale, so pass/fail
            stays unclassified until the office verifies it.
          </span>
        )}
      </div>
    </div>
  );
}
