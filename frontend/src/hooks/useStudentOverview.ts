import { useCallback, useEffect, useState } from "react";
import {
  MarksheetProfile,
  StudentCase,
  StudentGapsResult,
  curriculumApi,
  marksheetApi,
  studentsApi,
} from "../lib/api";

export type StudentOverviewData = {
  studentCase: StudentCase | null;
  profile: MarksheetProfile | null;
  gaps: StudentGapsResult | null;
};

export type StudentOverviewState = StudentOverviewData & {
  loading: boolean;
  error: string | null;
  /** True when the database has no curriculum versions yet (fresh install). */
  emptyCurriculum: boolean;
  refresh: () => void;
};

const EMPTY: StudentOverviewData = { studentCase: null, profile: null, gaps: null };

/**
 * Loads everything the Student Academic Overview needs:
 *   students list (real cases only) → marksheet profile → curriculum versions
 *   → student gap analysis for the marksheet-linked case.
 * Illustrative demo cases are never selected — active student views show
 * stored database records only.
 */
export function useStudentOverview(): StudentOverviewState {
  const [tick, setTick] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [emptyCurriculum, setEmptyCurriculum] = useState(false);
  const [data, setData] = useState<StudentOverviewData>(EMPTY);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setEmptyCurriculum(false);

    (async () => {
      try {
        const cases = await studentsApi.list();
        const realCases = cases.filter((c) => !c.is_illustrative_demo);
        if (realCases.length === 0) {
          if (!cancelled) setData(EMPTY);
          return;
        }

        const profile = await marksheetApi.profile().catch(() => null);

        // Prefer the case the marksheet pipeline verified against; otherwise
        // the first real (non-demo) case in the database.
        const linkedId = profile?.available ? profile.student?.case_id : undefined;
        const studentCase =
          realCases.find((c) => c.id === linkedId) ?? realCases[0];

        const versions = await curriculumApi.years();
        if (versions.length === 0) {
          // Fresh installation: no curriculum imported yet. This is a valid
          // initial state, not a server failure — surface it separately so
          // the UI can show the setup guide instead of an error.
          if (!cancelled) {
            setEmptyCurriculum(true);
            setData(EMPTY);
          }
          return;
        }

        // Transition years come from the stored curriculum comparison
        // (2023 → 2026); fall back to the oldest/newest stored versions.
        const years = versions.map((v) => v.year);
        const cmp = profile?.curriculum_comparison ?? null;
        const sourceYear = cmp?.source_year ?? Math.min(...years);
        const targetYear = cmp?.target_year ?? Math.max(...years);
        const source = versions.find((v) => v.year === sourceYear);
        const target = versions.find((v) => v.year === targetYear);
        if (!source || !target) {
          throw new Error(
            `Curriculum versions for the ${sourceYear} → ${targetYear} transition were not found.`
          );
        }

        const gaps = await curriculumApi.studentGaps(studentCase.id, source.id, target.id);
        if (!cancelled) setData({ studentCase, profile, gaps });
      } catch (e: any) {
        if (!cancelled) setError(e?.message ?? "Could not load the student overview.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [tick]);

  const refresh = useCallback(() => setTick((t) => t + 1), []);

  return { ...data, loading, error, emptyCurriculum, refresh };
}
