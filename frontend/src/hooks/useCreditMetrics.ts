import { useCallback, useEffect, useState } from "react";
import {
  CaseCreditMetrics,
  DashboardCreditMetrics,
  RecordsSummary,
  creditsApi,
} from "../lib/api";

export type CreditMetricsState = {
  data: CaseCreditMetrics | null;
  loading: boolean;
  error: string | null;
  refresh: () => void;
};

/**
 * Loads the separated credit metrics for ONE case.
 * The seven metrics answer different questions and are never summed into a
 * single total-credit figure by this hook.
 */
export function useCaseCreditMetrics(caseId: number | null | undefined): CreditMetricsState {
  const [tick, setTick] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<CaseCreditMetrics | null>(null);

  useEffect(() => {
    let cancelled = false;
    if (caseId == null) {
      setData(null);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    creditsApi
      .caseMetrics(caseId)
      .then((d) => {
        if (!cancelled) setData(d);
      })
      .catch((e) => {
        if (!cancelled) setError(e?.message ?? "Could not load the credit metrics.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [caseId, tick]);

  const refresh = useCallback(() => setTick((t) => t + 1), []);

  return { data, loading, error, refresh };
}

export type DashboardCreditState = {
  data: DashboardCreditMetrics | null;
  loading: boolean;
  error: string | null;
  refresh: () => void;
};

/** Loads the dashboard credit statistics (course counts + credit figures). */
export function useDashboardCreditMetrics(): DashboardCreditState {
  const [tick, setTick] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<DashboardCreditMetrics | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    creditsApi
      .dashboard()
      .then((d) => {
        if (!cancelled) setData(d);
      })
      .catch((e) => {
        if (!cancelled) setError(e?.message ?? "Could not load the credit statistics.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [tick]);

  const refresh = useCallback(() => setTick((t) => t + 1), []);

  return { data, loading, error, refresh };
}

export type RecordsSummaryState = {
  data: RecordsSummary | null;
  loading: boolean;
  error: string | null;
  refresh: () => void;
};

/**
 * Loads the categorised academic-record summary.
 * Credit-bearing, zero-credit audit and GPC records are returned in separate
 * sections; zero-credit records without an explicit marker are flagged for
 * manual review instead of being assumed audit.
 */
export function useRecordsSummary(caseId?: number | null): RecordsSummaryState {
  const [tick, setTick] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<RecordsSummary | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    creditsApi
      .recordsSummary(caseId ?? undefined)
      .then((d) => {
        if (!cancelled) setData(d);
      })
      .catch((e) => {
        if (!cancelled) setError(e?.message ?? "Could not load the records summary.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [caseId, tick]);

  const refresh = useCallback(() => setTick((t) => t + 1), []);

  return { data, loading, error, refresh };
}
