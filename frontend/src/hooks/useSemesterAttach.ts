import { useCallback, useState } from "react";
import { SemesterAttachResult, recordsApi } from "../lib/api";

export type SemesterAttachState = {
  busy: boolean;
  result: SemesterAttachResult | null;
  error: string | null;
  attach: (
    caseId: number,
    semesterId: number,
    role: "source" | "target",
    verified?: boolean
  ) => Promise<boolean>;
  reset: () => void;
};

/**
 * Bulk semester attachment state (API -> wrapper -> hook -> UI).
 * Returns true only when the backend accepted the batch (counts may be
 * partial: attached/existed/failed are reported by the caller from `result`).
 */
export function useSemesterAttach(onAttached?: () => void): SemesterAttachState {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<SemesterAttachResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reset = useCallback(() => {
    setResult(null);
    setError(null);
  }, []);

  const attach = useCallback(
    async (caseId: number, semesterId: number, role: "source" | "target", verified = false) => {
      setBusy(true);
      setError(null);
      setResult(null);
      try {
        const res = await recordsApi.attachSemester({
          case_id: caseId,
          semester_id: semesterId,
          role,
          verified,
        });
        setResult(res);
        onAttached?.();
        return true;
      } catch (e: any) {
        setError(e?.message ?? "Bulk attachment failed.");
        return false;
      } finally {
        setBusy(false);
      }
    },
    [onAttached]
  );

  return { busy, result, error, attach, reset };
}
