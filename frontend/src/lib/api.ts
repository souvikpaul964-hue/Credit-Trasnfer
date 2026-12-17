const BASE = "/api";

// FastAPI errors: `detail` is a plain string for HTTPException (400/409/422
// from routers) but an ARRAY of {loc,msg,...} objects for pydantic 422.
// Arrays must be formatted — new Error(array).message would render
// "[object Object]" in the UI.
function fmtDetail(detail: unknown, fallback: string): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((e: any) =>
        `${Array.isArray(e?.loc) ? e.loc.join(".") : "error"}: ${e?.msg ?? JSON.stringify(e)}`
      )
      .join("; ");
  }
  // Phase 3: approval blockers come back as {message, blocks:[{code,...}]} —
  // show the message; the UI re-fetches the structured blocks for display.
  if (detail && typeof detail === "object" && "message" in detail) {
    const msg = (detail as { message?: unknown }).message;
    if (typeof msg === "string" && msg) return msg;
  }
  return fallback;
}

// ----- session-wide 401 handling (Phase 1) ----------------------------------
// Any API 401 (except a failed login attempt) means the session is gone:
// App clears the current user and shows the sign-in screen.
let unauthorizedHandler: (() => void) | null = null;
export function onUnauthorized(fn: (() => void) | null): void {
  unauthorizedHandler = fn;
}

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    // Phase 2 CSRF: cookie-authenticated writes must carry this custom
    // header (a cross-site form post cannot set it without CORS approval).
    // Bearer-token callers are unaffected; same-origin fetch keeps cookies.
    headers: {
      "Content-Type": "application/json",
      "X-Requested-With": "XMLHttpRequest",
      ...(init?.headers || {}),
    },
    ...init,
  });
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("/auth/login")) {
      unauthorizedHandler?.();
    }
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = fmtDetail(body.detail, JSON.stringify(body));
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  if (res.status === 204) return undefined as T;
  return res.json();
}

/**
 * Shared URL builder — PATH FIRST, query string LAST.
 * Path segments must never be appended after `?...`: FastAPI would parse
 * them as query values (e.g. analysis_id="1/pdf" → HTTP 422).
 */
export function apiUrl(
  path: string,
  params?: Record<string, string | number | null | undefined>,
): string {
  const qs = new URLSearchParams();
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v === undefined || v === null || v === "") continue;
      qs.set(k, String(v));
    }
  }
  const s = qs.toString();
  return s ? `${path}?${s}` : path;
}

export const api = {
  get: <T>(path: string) => req<T>(path),
  post: <T>(path: string, body?: unknown) =>
    req<T>(path, { method: "POST", body: body ? JSON.stringify(body) : undefined }),
  patch: <T>(path: string, body: unknown) =>
    req<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  put: <T>(path: string, body: unknown) =>
    req<T>(path, { method: "PUT", body: JSON.stringify(body) }),
  del: <T>(path: string) => req<T>(path, { method: "DELETE" }),
  upload: async <T>(path: string, file: File): Promise<T> => {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch(`${BASE}${path}`, {
      method: "POST",
      body: fd,
      headers: { "X-Requested-With": "XMLHttpRequest" },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(fmtDetail(body.detail, res.statusText));
    }
    return res.json();
  },
  /** Multipart upload with extra form fields (e.g. doc_type). */
  uploadWithFields: async <T>(
    path: string,
    file: File,
    fields: Record<string, string>,
    fileField = "file",
  ): Promise<T> => {
    const fd = new FormData();
    fd.append(fileField, file);
    for (const [k, v] of Object.entries(fields)) fd.append(k, v);
    const res = await fetch(`${BASE}${path}`, {
      method: "POST",
      body: fd,
      headers: { "X-Requested-With": "XMLHttpRequest" },
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(fmtDetail(body.detail, res.statusText));
    }
    return res.json();
  },
};

// ----- Case documents (UI uploads: marksheet scans + evidence files) --------

export type CaseDocument = {
  id: number;
  case_id: number;
  doc_type: "marksheet" | "evidence";
  original_filename: string;
  size_bytes: number;
  sha256: string;
  mime_type: string;
  uploaded_by: number | null;
  uploaded_by_name: string | null;
  created_at: string | null;
  // Present (true) when this upload matched an existing document in the
  // same case by SHA-256 and no new copy was stored.
  duplicate?: boolean;
};

export const documentsApi = {
  list: (caseId: number) => api.get<CaseDocument[]>(`/cases/${caseId}/documents`),
  upload: (caseId: number, file: File, docType: "marksheet" | "evidence") =>
    api.uploadWithFields<CaseDocument>(`/cases/${caseId}/documents`, file, {
      doc_type: docType,
    }),
  downloadUrl: (caseId: number, docId: number) =>
    apiUrl(`/cases/${caseId}/documents/${docId}/download`),
};

export type SystemStatus = {
  status: string;
  semantic_method: string;
  model_name: string | null;
  model_available: boolean;
  sbert_import_error: string | null;
  demo_data_notice: string;
  disclaimer: string;
  // Destructive case purge is server-disabled unless ACADEMIC_ALLOW_CASE_PURGE
  // is switched on. The UI only offers it when the server reports it enabled.
  case_purge_enabled: boolean;
  case_purge_env_flag: string;
};

export type StudentCase = {
  id: number;
  case_code: string;
  name_or_alias: string;
  anonymized: boolean;
  previous_institution: string;
  target_institution: string;
  programme: string;
  discipline: string | null;
  interruption_months: number | null;
  source_curriculum_version: string | null;
  target_curriculum_version: string | null;
  verified_records_summary: string | null;
  learning_evidence_notes?: string | null;
  // Phase 6: advisory student context only; never a feasibility/ranking input.
  pathway_preference_note?: string | null;
  status: string;
  is_illustrative_demo: boolean;
  // Phase 1: ownership, reviewer assignment and correction round-trip.
  user_id: number | null;
  assigned_faculty_id: number | null;
  correction_reason: string | null;
  // Optional Academic Bank of Credits ID supplied by the student.
  abc_id?: string | null;
  // Curriculum version selections: reviewer-pinned or student-proposed.
  source_curriculum_version_id?: number | null;
  target_curriculum_version_id?: number | null;
  curriculum_pin_status?: string;
  curriculum_pin_note?: string | null;
  // Soft delete: an archived case keeps every academic record, evidence row,
  // analysis and recovery plan. Only an explicit purge removes them.
  archived: boolean;
  archived_at: string | null;
};

// ----- auth (Phase 1) -------------------------------------------------------

export type AuthUser = {
  id: number;
  username: string;
  full_name: string;
  role: "student" | "faculty" | "admin";
  is_active?: boolean;
  must_change_password?: boolean;
  // Phase 3: explicit publication permission. An admin/faculty role alone
  // NEVER grants the right to publish a final decision.
  can_approve?: boolean;
};

export type UserEvent = {
  id: number;
  event_type: string;
  actor_user_id: number | null;
  detail: string | null;
  created_at: string | null;
};

export type LoginResult = {
  token: string;
  user: AuthUser;
};

export const authApi = {
  login: (username: string, password: string) =>
    api.post<LoginResult>("/auth/login", { username, password }),
  // Student self-signup: server forces role=student and returns a session.
  register: (body: { username: string; password: string; full_name: string }) =>
    api.post<LoginResult>("/auth/register", body),
  logout: () => api.post<void>("/auth/logout"),
  me: () => api.get<AuthUser>("/auth/me"),
  // Phase 6: first-time setup (only on a genuinely uninitialized install).
  setupStatus: () =>
    api.get<{ setup_required: boolean; initialized: boolean; institution_name: string | null }>(
      "/auth/setup/status",
    ),
  setup: (body: {
    username: string;
    password: string;
    full_name: string;
    institution_name: string;
    setup_token?: string;
  }) => api.post<LoginResult>("/auth/setup", body),
  changePassword: (current_password: string, new_password: string) =>
    api.post<void>("/auth/change-password", { current_password, new_password }),
};

export type CaseEvent = {
  id: number;
  case_id: number;
  event_type: string;
  actor_user_id: number | null;
  actor_username: string | null;
  actor_role: string | null;
  detail_json: string | null;
  created_at: string;
};

export type CaseSubmission = {
  id: number;
  case_id: number;
  submission_no: number;
  submitted_by: number | null;
  submitted_by_username: string | null;
  payload_json: string;
  created_at: string;
};

export const usersApi = {
  list: (role?: string) =>
    api.get<AuthUser[]>(role ? `/auth/users?role=${role}` : "/auth/users"),
  create: (body: {
    username: string;
    password: string;
    role: string;
    full_name?: string;
  }) => api.post<AuthUser>("/auth/users", body),
  setApprover: (id: number, can_approve: boolean) =>
    api.patch<AuthUser>(`/auth/users/${id}/approver`, { can_approve }),
  setActive: (id: number, is_active: boolean) =>
    api.patch<AuthUser>(`/auth/users/${id}`, { is_active }),
  resetPassword: (id: number, new_password: string, current_password: string) =>
    api.post<void>(`/auth/users/${id}/reset-password`, { new_password, current_password }),
  revokeSessions: (id: number) =>
    api.post<{ revoked: number }>(`/auth/users/${id}/revoke-sessions`),
  events: (id: number) => api.get<UserEvent[]>(`/auth/users/${id}/events`),
};

export type CasePurgeResult = {
  purged: {
    case_id: number;
    case_code: string;
    academic_records: number;
    academic_result_evidence: number;
    analyses: number;
    recovery_plans: number;
  };
  warning: string;
};

// API wrappers (API → client → wrapper → hook → UI). Pages call these
// instead of raw paths so endpoints stay in one place.
export const studentsApi = {
  list: (archived?: boolean) =>
    api.get<StudentCase[]>(
      archived === undefined ? "/students" : `/students?archived=${archived}`
    ),
  get: (id: number) => api.get<StudentCase>(`/students/${id}`),
  create: (body: {
    // Optional: the server generates a unique reference when omitted.
    case_code?: string;
    name_or_alias: string;
    previous_institution: string;
    target_institution: string;
    programme: string;
    status?: string;
    discipline?: string | null;
    interruption_months?: number | null;
    abc_id?: string | null;
    source_curriculum_version?: string | null;
    target_curriculum_version?: string | null;
    source_curriculum_version_id?: number | null;
    target_curriculum_version_id?: number | null;
  }) => api.post<StudentCase>("/students", body),
  update: (id: number, body: Record<string, unknown>) =>
    api.patch<StudentCase>(`/students/${id}`, body),
  // Student-proposed previous/intended curricula (never a reviewer pin).
  setProposedCurriculum: (
    id: number,
    body: { source_curriculum_version_id: number; target_curriculum_version_id: number },
  ) => api.put<StudentCase>(`/students/${id}/proposed-curriculum`, body),
  // Phase 1 lifecycle.
  submit: (id: number, body?: { notes?: string }) =>
    api.post<StudentCase>(`/students/${id}/submit`, body ?? {}),
  requestCorrection: (id: number, reason: string) =>
    api.post<StudentCase>(`/students/${id}/request-correction`, { reason }),
  assign: (id: number, facultyUserId: number) =>
    api.post<StudentCase>(`/students/${id}/assign`, {
      faculty_user_id: facultyUserId,
    }),
  events: (id: number) => api.get<CaseEvent[]>(`/students/${id}/events`),
  submissions: (id: number) =>
    api.get<CaseSubmission[]>(`/students/${id}/submissions`),
  archive: (id: number) => api.post<StudentCase>(`/students/${id}/archive`, {}),
  unarchive: (id: number) => api.post<StudentCase>(`/students/${id}/unarchive`, {}),
  // Separate, protected operation — never called by a normal delete.
  purge: (id: number, confirm_case_code: string) =>
    api.post<CasePurgeResult>(`/students/${id}/purge`, {
      confirm_case_code,
      purge_scope: "permanent",
    }),
};

// ----- Eligibility summary + reviewer packet (student/preliminary) ----------

export type EligibilitySubject = {
  course_code: string;
  target_course_version_id?: number | null;
  title: string;
  credits: number;
  semester: number | null;
  source_grade: string | null;
  grade_source?: string | null;
  source_credits: number | null;
  category: string;
  confidence: string;
  reason: string;
  provisional_syllabus?: boolean;
  source_provisional_syllabus?: boolean;
  shared_source_match?: boolean;
  shared_source_use_count?: number;
  zero_credit_completion?: string;
  matched_by?: string | null;
  exploratory_token_overlap?: number | null;
  workload_compatibility?: number | null;
  title_semantic_method?: string | null;
  title_semantic_score?: number | null;
  syllabus_semantic_score?: number | null;
  syllabus_semantic_method?: string | null;
  syllabus_semantic_status?: string | null;
  outcome_suggestions?: {
    target_outcome_code: string | null;
    suggested_source_outcome_code: string | null;
    similarity: number | null;
    method: string | null;
    auto_threshold_result: boolean | null;
    resolution: string | null;
  }[] | null;
  outcome_suggestions_status?: string | null;
  cognitive_suggestion?: { status?: string; value?: number | null } | null;
  prerequisite_preliminary?: {
    status?: string;
    value?: number | null;
    prerequisite_status?: string;
    satisfied?: string[];
    missing?: string[];
  } | null;
};

export type EligibilitySummary = {
  case_id: number;
  case_code: string;
  semantic?: { requested: boolean; mode: string; status: string | null; note?: string };
  source_year: number | null;
  completed_semester: number;
  target_year: number | null;
  join_semester: number;
  overall_status: string;
  totals: {
    credits_earned: number;
    credits_earned_verified?: number;
    credits_earned_preliminary?: number;
    credits_recorded_scale_unavailable?: number;
    transferable_credits: number;
    potential_credits?: number;
    candidate_carry_forward_credits?: number;
    shared_source_pending_credits?: number;
    bridge_credits: number;
    new_subject_credits?: number;
    grading_scale_status?: string | null;
    pending_credits: number;
    subjects_evaluated: number;
  };
  policy?: {
    overall_status: string | null;
    reason: string | null;
    blocking_failures: string[];
    results: {
      rule_code: string | null;
      name: string | null;
      status: string;
      explanation: string;
      mandatory: boolean;
    }[];
  };
  checklist: { key: string; label: string; status: string; detail: string }[];
  subjects: EligibilitySubject[];
  extra_subjects: {
    course_code: string;
    title: string;
    credits: number | null;
    semester: number | null;
    grade: string | null;
  }[];
  semester_summaries: {
    semester: number;
    subjects: number;
    graded: number;
    computed_sgpa: number | null;
  }[];
  // Phase 4: Curriculum evolution advisory
  evolution_advisory?: {
    status: "available" | "stale" | "no_analysis" | "preliminary";
    analysis_id: number | null;
    pairs: {
      pair_id: number | null;
      source_code: string | null;
      source_title: string | null;
      target_code: string | null;
      target_title: string | null;
      advisory: {
        available: boolean;
        skipped_reason?: string;
        curriculum_changes: string;
        potential_learning_requirements: string;
        provenance: {
          source: { authority: string; source_document: string | null; source_page: number | null; curriculum_version_id: number | null };
          target: { authority: string; source_document: string | null; source_page: number | null; curriculum_version_id: number | null };
        };
        detail_available: boolean;
        semantic_method: string | null;
        evidence_fingerprint: string | null;
        cognitive?: {
          status: string;
          value: number | null;
          counts: { unchanged: number; increased: number; decreased: number; unavailable: number };
          per_outcome: { code: string; source_bloom_level: number | null; target_bloom_level: number | null; direction: string; score: number | null }[];
        } | null;
        preliminary?: boolean;
        persisted?: boolean;
      };
    }[];
  };
};

export const eligibilityApi = {
  summary: (caseId: number, semantic = false) =>
    api.get<EligibilitySummary>(
      `/students/${caseId}/eligibility${semantic ? "?semantic=true" : ""}`,
    ),
  packet: (caseId: number) => api.get<any>(`/students/${caseId}/review-packet`),
  preliminary: (caseId: number) =>
    api.get<{
      diagnostics?: {
        unmatched: { course_code: string; grade?: string; name?: string | null; reason?: string }[];
        ambiguous_rows?: { course_code: string; grade?: string; name?: string | null; reason?: string; filename?: string }[];
        conflicts: { course_code: string; existing_grade?: string; extracted_grade?: string }[];
        needs_confirmation: string[];
        semester_conflicts: { printed_semester: number; evidence_semesters: number[] }[];
        printed_semesters: { semester: number; label?: string | null }[];
        skipped_verified: string[];
      };
      subjects: {
        academic_record_id: number;
        course_code: string;
        title: string;
        credits: number | null;
        semester: number | null;
        is_audit: boolean;
        verified_grade: string | null;
        current_grade: string | null;
      }[];
      grades: {
        course_code: string;
        grade: string;
        source?: string;
        confidence?: number | null;
        document_id?: number | null;
        page_number?: number | null;
        printed_credit?: number | null;
        printed_marks?: number | null;
        semester_number?: number | null;
      }[];
    }>(`/students/${caseId}/preliminary-grades`),
  savePreliminary: (
    caseId: number,
    grades: { course_code: string; grade: string | null; explicit?: boolean }[],
  ) => api.put<any>(`/students/${caseId}/preliminary-grades`, { grades }),
  verifyPreliminary: (caseId: number, courseCodes?: string[]) =>
    api.post<any>(`/students/${caseId}/preliminary-grades/verify`, {
      course_codes: courseCodes ?? null,
    }),
  extractDraft: (caseId: number, docId: number) =>
    api.post<any>(`/students/${caseId}/marksheet-drafts/${docId}`),
  extractDrafts: (caseId: number) =>
    api.post<any>(`/students/${caseId}/marksheet-drafts`),
};

export type GradeEntryInfo = {
  established: boolean;
  status: string;
  symbols: { symbol: string; is_fail: boolean }[];
  free_text_allowed: boolean;
  explanation: string;
};

export type PathwayCriteria = {
  policy_clear: number;
  credits_at_stake: number;
  prerequisite_satisfied: number | null;
  competency_evidence_configured: number;
  recovery_resources_available: number;
  learning_savings: number;
};

export type PathwayOption = {
  pathway: string;
  feasibility: string;
  explanation: string;
  criteria: PathwayCriteria;
  requires_faculty_review: boolean;
  confirmed: false;
  dominates: string[];
  dominated_by: string[];
  rank_note: string;
  alternatives?: {
    code: string;
    title: string;
    description: string;
    requires_additional_learning: boolean;
  }[];
};

export type PathwaySubject = {
  course_code: string;
  title: string | null;
  credits: number | null;
  canonical_status: string;
  category: string;
  prerequisite_satisfied: boolean | null;
  pathway_options: PathwayOption[];
};

export type PathwayContext = {
  case_id: number | null;
  audience: "registered" | "guest";
  status: "preliminary" | "analysis_backed";
  confirmed: false;
  requires_faculty_review: true;
  policy: {
    state: "clear" | "blocked_policy" | "insufficient_information";
    overall_status: string | null;
    blocking_failures: string[];
  };
  subjects: PathwaySubject[];
  case_pathway: {
    candidate_pathways: {
      pathway_id: string;
      selection_status?: string;
      selected_options: Record<string, PathwayOption>;
      additional_learning: number;
      feasible_subjects: string[];
      conditional: boolean;
      conditional_reasons: string[];
    }[];
    incomplete_subjects: string[];
    shared_source_conflicts: string[];
  };
  ranking_method: {
    method: string;
    provenance: string;
    criteria: string[];
  };
  fingerprint: string;
};

export type GuestAssessmentResponse = {
  indicative: true;
  disclaimer: string;
  source_version_id: number;
  target_version_id: number;
  subjects: any[];
  totals: Record<string, number | boolean>;
  policy: Record<string, unknown>;
  pathways: PathwayContext;
};

// Public curriculum structure for the guest pre-check (no login needed).
export const publicApi = {
  years: () => api.get<{ years: number[] }>("/public/curriculum/years"),
  programmes: () =>
    api.get<{
      programmes: {
        programme_id: number;
        programme_name: string;
        track_code: string;
        university: string | null;
        versions: { id: number; year: number; title: string }[];
      }[];
    }>("/public/curriculum/programmes"),
  subjectsByVersion: (versionId: number, upTo?: number) =>
    api.get<{
      year: number;
      version_id: number;
      version_title: string;
      subjects: {
        course_code: string;
        title: string;
        credits: number;
        semester: number | null;
        component_kind: string | null;
        is_audit: boolean;
      }[];
    }>(
      `/public/curriculum/subjects?version_id=${versionId}${upTo ? `&up_to=${upTo}` : ""}`,
    ),
  // Phase 3A: entry-only grading information (established-scale symbols or
  // free transcription when unverified) — never admin settings.
  gradingEntry: () =>
    api.get<GradeEntryInfo>("/public/curriculum/grading-entry"),
  guestAssessment: (payload: {
    source_version_id: number;
    target_version_id: number;
    completed_semester: number;
    grades: { course_code: string; grade: string }[];
    semantic?: boolean;
  }) => api.post<GuestAssessmentResponse>("/public/curriculum/guest-assessment", payload),
  guestPathways: (payload: {
    source_version_id: number;
    target_version_id: number;
    completed_semester: number;
    grades: { course_code: string; grade: string }[];
    semantic?: boolean;
  }) =>
    api.post<{
      indicative: true;
      disclaimer: string;
      pathways: PathwayContext;
    }>("/public/curriculum/guest-pathways", payload),
  subjects: (year: number, upTo?: number) =>
    api.get<{
      year: number;
      version_title: string;
      subjects: {
        course_code: string;
        title: string;
        credits: number;
        semester: number | null;
        component_kind: string | null;
        is_audit: boolean;
      }[];
    }>(`/public/curriculum/subjects?year=${year}${upTo ? `&up_to=${upTo}` : ""}`),
};

export type Course = {
  id: number;
  course_code: string;
  title: string;
  institution: string;
  programme: string | null;
  is_illustrative_demo: boolean;
  versions: {
    id: number;
    version_label: string;
    credits: number;
    total_workload_hours: number;
    grade: string | null;
    curriculum_version: string | null;
    description: string | null;
    syllabus_text: string | null;
    prerequisites_text: string | null;
    prerequisite_status?: "unknown" | "confirmed_none" | "listed";
    outcomes?: { id: number; outcome_code: string; description: string; bloom_level: number | null; importance_weight: number | null }[];
  }[];
};

export type Analysis = {
  id: number;
  case_id: number;
  policy_status: string | null;
  recommendation_category: string | null;
  recommendation_rationale: string | null;
  status: string;
  active_semantic_method: string | null;
  is_illustrative_demo: boolean;
  created_at: string;
  // Phase 2: reproducibility pins + staleness. A stale analysis is never
  // published; policy_version pins the exact rules consumed at run time.
  policy_version?: string | null;
  source_curriculum_version?: string | null;
  target_curriculum_version?: string | null;
  evidence_fingerprint?: string | null;
  stale?: boolean;
  stale_reason?: string | null;
};

export type PolicyRule = {
  id: number;
  rule_code: string;
  name: string;
  description: string | null;
  institution: string | null;
  programme: string | null;
  rule_type: string;
  config_json: string;
  version: string;
  enabled: boolean;
  mandatory: boolean;
  source_reference: string | null;
  is_illustrative_demo: boolean;
};

export type CompetencyGap = {
  id: number;
  case_id: number;
  competency_id: number;
  competency_code?: string | null;
  competency_name?: string | null;
  requirement_id: number | null;
  analysis_id: number | null;
  required_level: number;
  demonstrated_level: number | null;
  gap_status: string;
  raw_gap: number | null;
  normalized_severity: number | null;
  criticality: number;
  urgency: number;
  priority_score: number | null;
  evidence_source: string | null;
  recommended_intervention: string | null;
  validation_status: string;
  course_version_id?: number | null;
  course_code?: string | null;
  course_title?: string | null;
  outcome_id?: number | null;
  outcome_code?: string | null;
  requirement_scope?: string | null;
  syllabus_authority_class?: string | null;
  syllabus_provenance_note?: string | null;
  evolution_context?: { advisory_only: boolean; curriculum_changes: string; cognitive?: any; provenance?: any; evidence_fingerprint?: string | null } | null;
  competency?: { code: string; name: string; subject_area: string | null };
};

export type GraphDependencies = {
  status: string;
  target_course_version_id?: number;
  direct_prerequisites?: { course_version_row_id: number; node: { version_label?: string | null } | null; paths: string[][] }[];
  indirect_prerequisites?: { course_version_row_id: number; node: { version_label?: string | null } | null; paths: string[][] }[];
  competencies_required?: {
    competency_id: number | null;
    competency_code?: string | null;
    competency_name?: string | null;
    authority?: string | null;
    review_status?: string | null;
    required_level?: number | null;
    evidence_state?: string;
    paths?: string[][];
  }[];
  cycles?: string[][];
  has_cycle?: boolean;
  unresolved?: { kind: string; prerequisite_code?: string; reason?: string }[];
  truncated?: boolean;
  student_evidence?: { per_competency?: GraphDependencies["competencies_required"] } | null;
};

export type RecoveryPlan = {
  id: number;
  case_id: number;
  analysis_id?: number | null;
  status: string;
  summary: string | null;
  authorized_by?: number | null;
  authorized_by_username?: string | null;
  authorized_at?: string | null;
  supersedes_id?: number | null;
  pathway_selection_id?: number | null;
  generation_fingerprint?: string | null;
  created_at?: string;
  items: {
    id: number;
    competency_id?: number | null;
    gap_id?: number | null;
    resource_id?: number | null;
    activity_type: string;
    title: string;
    rationale: string | null;
    estimated_hours: number | null;
    learning_objective: string | null;
    validation_method: string | null;
    prerequisites?: string | null;
    priority_score: number | null;
    completion_status: string;
    assessment_criteria?: string | null;
    mandatory?: boolean;
  }[];
};

export type PathwaySelection = {
  id: number;
  case_id: number;
  analysis_id?: number | null;
  pathway_id: string;
  fingerprint: string;
  additional_learning?: number | null;
  conditional: boolean;
  selection_status: string;
  selected_by?: number | null;
  selected_by_username?: string | null;
  created_at?: string;
};

export const pathwayApi = {
  context: (caseId: number) => api.get<PathwayContext>(`/pathways/cases/${caseId}`),
  selections: (caseId: number) =>
    api.get<PathwaySelection[]>(`/pathways/cases/${caseId}/selection`),
  select: (caseId: number, pathwayId: string, fingerprint: string) =>
    api.post<PathwaySelection>(`/pathways/cases/${caseId}/selection`, {
      pathway_id: pathwayId,
      fingerprint,
    }),
};

// ---------------------------------------------------------------------------
// Phase 3: bridge recovery tasks + final decision workflow.
// Submission state and verified competency state are always SEPARATE facts:
// only a faculty assessment (latest one) can verify a task.
// ---------------------------------------------------------------------------

export type RecoveryTaskAssessment = {
  id: number;
  outcome: "sufficient" | "insufficient";
  explanation: string;
  score: number | null;
  resubmission_requested: boolean;
  assessed_by: number | null;
  assessed_by_username: string | null;
  created_at: string | null;
};

export type RecoveryTaskSubmission = {
  id: number;
  content: string;
  attachment_note: string | null;
  submitted_by: number | null;
  submitted_by_username: string | null;
  created_at: string | null;
  assessments: RecoveryTaskAssessment[];
};

export type RecoveryTask = {
  id: number;
  plan_id: number;
  plan_status?: string | null;
  competency_validation_status?: string | null;
  case_id: number | null;
  analysis_id: number | null;
  gap_id: number | null;
  competency_id: number | null;
  competency_code: string | null;
  competency_name: string | null;
  activity_type: string;
  title: string;
  rationale: string | null;
  learning_objective: string | null;
  validation_method: string | null;
  prerequisites: string | null;
  estimated_hours: number | null;
  priority_score: number | null;
  completion_status: string;
  assessment_criteria: string | null;
  mandatory: boolean;
  submission_state: "not_submitted" | "awaiting_assessment" | "assessed_insufficient" | "verified";
  verified: boolean;
  resubmission_requested: boolean;
  submission_count: number;
  assessment_count: number;
  submissions: RecoveryTaskSubmission[];
  created_at: string | null;
  updated_at: string | null;
};

export type RecoveryTaskLinkIn = {
  case_id: number;
  gap_id?: number | null;
  competency_id?: number | null;
  analysis_id?: number | null;
  title: string;
  assessment_criteria: string;
  mandatory?: boolean;
  rationale?: string | null;
  learning_objective?: string | null;
  validation_method?: string | null;
};

export type RecoverySubmissionIn = {
  content: string;
  attachment_note?: string | null;
};

export type RecoveryAssessmentIn = {
  outcome: "sufficient" | "insufficient";
  explanation: string;
  score?: number | null;
  request_resubmission?: boolean;
};

export type RecoveryResource = {
  id: number;
  code: string;
  title: string;
  activity_type: string;
  topics?: string | null;
  competency_codes?: string | null;
  estimated_hours?: number | null;
  prerequisites?: string | null;
  learning_objective?: string | null;
  validation_method?: string | null;
  institution?: string | null;
  programme?: string | null;
  curriculum_version_id?: number | null;
  authority_class?: string;
  is_illustrative_demo?: boolean;
  is_active?: boolean;
};

export const recoveryApi = {
  resources: () => api.get<RecoveryResource[]>("/recovery/resources"),
  createResource: (body: Omit<RecoveryResource, "id">) =>
    api.post<RecoveryResource>("/recovery/resources", body),
  patchResource: (id: number, body: Partial<RecoveryResource>) =>
    api.patch<RecoveryResource>(`/recovery/resources/${id}`, body),
  caseTasks: (caseId: number) =>
    api.get<{ case_id: number; tasks: RecoveryTask[] }>(`/recovery/case/${caseId}`),
  linkTask: (body: RecoveryTaskLinkIn) => api.post<RecoveryTask>("/recovery/tasks", body),
  submitTask: (itemId: number, body: RecoverySubmissionIn) =>
    api.post<RecoveryTask>(`/recovery/items/${itemId}/submissions`, body),
  assessSubmission: (submissionId: number, body: RecoveryAssessmentIn) =>
    api.post<RecoveryTask>(`/recovery/submissions/${submissionId}/assessments`, body),
  authorizePlan: (planId: number, itemIds?: number[] | null) =>
    api.post<RecoveryPlan>(`/recovery/plans/${planId}/authorize`, {
      item_ids: itemIds ?? null,
    }),
  revisePlan: (planId: number) =>
    api.post<RecoveryPlan>(`/recovery/plans/${planId}/revise`, {}),
  setItemCriteria: (itemId: number, assessmentCriteria: string) =>
    api.patch<RecoveryPlan>(`/recovery/items/${itemId}/criteria`, {
      assessment_criteria: assessmentCriteria,
    }),
};

export type DecisionBlock = {
  code: string;
  message: string;
  analysis_id?: number;
  rule_code?: string;
  rule_status?: string;
  policy_status?: string;
  items?: { item_id: number; title: string; completion_status: string }[];
};

export type RecognizedCredit = {
  id?: number;
  source_record_id?: number | null;
  pair_id?: number | null;
  course_code?: string | null;
  course_title?: string | null;
  credits: number;
  basis?: string | null;
};

export type CreditSeparation = {
  earned: number | null;
  candidate: number | null;
  recognized: number;
};

export type Decision = {
  id: number;
  case_id: number;
  analysis_id: number | null;
  decision: "approved" | "declined" | "returned";
  reason: string | null;
  reentry_semester: string | null;
  decided_by: { id: number | null; username: string | null; role: string | null };
  published_at: string | null;
  policy_version: string | null;
  evidence_fingerprint: string | null;
  recognized_items: RecognizedCredit[];
  recognized_total: number;
  credits: CreditSeparation;
  has_snapshot: boolean;
};

export type DecisionCaseBrief = {
  id: number;
  case_code: string;
  name_or_alias: string;
  programme: string | null;
  status: string;
  user_id: number | null;
  assigned_faculty_id: number | null;
  archived: boolean;
};

export type DecisionAnalysisBrief = {
  id: number;
  created_at: string | null;
  stale: boolean;
  stale_reason: string | null;
  policy_status: string | null;
  recommendation_category: string | null;
  policy_version: string | null;
  evidence_fingerprint: string | null;
} | null;

export type DecisionRecoverySummary = {
  mandatory_total: number;
  mandatory_verified: number;
  mandatory_incomplete: number;
};

export type DecisionContext = {
  readiness: {
    state: string;
    blockers: DecisionBlock[];
    ready: boolean;
    terminal_decision_published: boolean;
  };
  analysis: DecisionAnalysisBrief | null;
  selected_pathway: {
    id: number;
    pathway_id: string;
    fingerprint: string;
    conditional: boolean;
    additional_learning: number | null;
    selected_by_username: string | null;
    created_at: string | null;
  } | null;
  recovery: {
    plans: Array<Record<string, unknown>>;
    mandatory_incomplete: Array<Record<string, unknown>>;
  };
  validated_competencies: Array<Record<string, unknown>>;
  unresolved_gaps: Array<Record<string, unknown>>;
  shared_source_conflicts: Array<Record<string, unknown>>;
  credits: CreditSeparation;
  explanations: string[];
};

export type CaseDecisionView = {
  case: DecisionCaseBrief;
  analysis: DecisionAnalysisBrief;
  decisions: Decision[];
  latest: Decision | null;
  terminal: boolean;
  blockers: DecisionBlock[];
  ready: boolean;
  recovery: DecisionRecoverySummary;
  decision_context?: DecisionContext;
};

export type DecisionQueueItem = {
  case: DecisionCaseBrief;
  analysis: DecisionAnalysisBrief;
  recovery: DecisionRecoverySummary;
  blockers: DecisionBlock[];
  ready: boolean;
  latest_decision: Decision | null;
};

export type DecisionQueue = {
  items: DecisionQueueItem[];
  count: number;
};

export type DecisionIn = {
  decision: "approved" | "declined" | "returned";
  reason?: string | null;
  reentry_semester?: string | null;
  analysis_id?: number | null;
  recognized_items?: RecognizedCredit[] | null;
};

// The frozen publish-time snapshot: decision + recognized credits + the full
// report payload the final PDF renders from. Byte-identical forever.
export type DecisionSnapshot = {
  snapshot_version?: string;
  published_at?: string;
  published_by?: number | string | null;
  decision?: string;
  recognized_items?: RecognizedCredit[];
  credits?: CreditSeparation;
  report?: Record<string, unknown>;
};

export const decisionsApi = {
  queue: () => api.get<DecisionQueue>("/decisions/queue"),
  caseView: (caseId: number) => api.get<CaseDecisionView>(`/decisions/case/${caseId}`),
  publish: (caseId: number, body: DecisionIn) =>
    api.post<Decision>(`/decisions/case/${caseId}`, body),
  snapshot: (caseId: number) => api.get<DecisionSnapshot>(`/decisions/case/${caseId}/snapshot`),
  // Absolute path (not under /api) — the browser downloads the PDF directly.
  finalPdfUrl: (caseId: number) => `/api/reports/case/${caseId}/final/pdf`,
};

export type EvaluationRun = {
  id: number;
  name: string;
  dataset_id: string;
  dataset_version: string;
  purpose: string;
  config_json: string;
  results_json: string;
  created_at: string;
};

export type RunAudit = {
  dataset_id: string;
  dataset_version: string;
  content_fingerprint: string | null;
  purpose: string;
  splits_used: string[];
  selected_case_ids: number[];
  n_selected_cases: number;
  n_dataset_cases: number;
  thresholds: Record<string, number> | null;
  weights: Record<string, number> | null;
  eq5_mode: string | null;
  semantic_method: string | null;
  model_name: string | null;
  calibration_run_id: number | null;
  is_frozen: boolean;
  tuning_permitted: boolean;
  heldout_readiness: { ready: boolean; reason: string };
};

export type EvaluationRunDetail = {
  id: number;
  name: string;
  dataset_id: string;
  dataset_version: string;
  purpose: string;
  config: Record<string, unknown>;
  results: EvaluationResults | null;
  created_at: string;
  audit: RunAudit;
};

export type EvaluationCase = {
  id: number;
  dataset_id: string;
  dataset_version: string;
  split: string;
  source_title: string;
  target_title: string;
  source_description: string | null;
  target_description: string | null;
  expert_label: string;
  is_illustrative_demo: boolean;
  components_json: string | null;
  annotations?: EvaluationAnnotation[];
};

/* ---------------------------------------------------------------------------
 * Phase 9: Expert annotation types
 * ------------------------------------------------------------------------- */

export type EvaluationAnnotation = {
  id: number;
  case_id: number;
  reviewer_id: number;
  reviewer_username?: string | null;
  label: string;
  rationale: string | null;
  insufficient_evidence: boolean;
  hidden_during_review: boolean;
  created_at: string;
};

export type EvaluationAnnotationIn = {
  label: "equivalent" | "partial_bridge_needed" | "not_equivalent" | "insufficient_evidence";
  rationale: string;
  insufficient_evidence?: boolean;
  hidden_during_review?: boolean;
};

/* ---------------------------------------------------------------------------
 * Analysis detail types — mirror the raw dict returned by
 * GET /api/analysis/{id}/detail and the EquationResult envelope produced by
 * backend/app/engines/equations.py (single source of truth).
 * ------------------------------------------------------------------------- */

export type EquationStatus = "ok" | "insufficient_evidence" | "incomplete" | "provisional_incomplete";

export type EquationResult = {
  equation: string;
  status: EquationStatus;
  value: number | null;
  steps: string[];
  inputs: Record<string, any>;
  explanation: string;
  formula: string;
};

export type PolicyCheckResult = {
  rule_id: number;
  rule_code: string;
  rule_name: string;
  rule_type: string;
  mandatory: boolean;
  status: "pass" | "fail" | "review" | "insufficient_information";
  explanation: string;
  config: Record<string, any>;
};

export type PolicyEvaluation = {
  overall_status: "eligible" | "not_eligible" | "requires_review" | "insufficient_information";
  results: PolicyCheckResult[];
  blocking_failures: string[];
  // Phase 2: explicit reason (mandatory failure / no applicable rules) and
  // the exact policy versions consumed by this evaluation.
  reason?: string | null;
  policy_versions?: { rule_id: number; rule_code: string; version: string; is_illustrative_demo: boolean }[];
  policy_version?: string | null;
  note?: string;
};

export type WorkloadDetail = EquationResult & {
  equation: "eq1_workload";
  source_workload: number | null;
  target_workload: number | null;
  workload_notes: string[];
  credit_note: string;
};

export type SemanticDetail = {
  status: EquationStatus;
  method: "sentence-transformers" | "lexical_baseline" | null;
  model_name?: string | null;
  raw_cosine: number | null;
  bounded_score: number | null;
  explanation: string;
  steps: string[];
};

export type UncoveredDriver = {
  target_outcome_id: number;
  similarity: number | null;
  coverage_status: string;
};

export type CoverageDetail = {
  status: EquationStatus;
  /** "pair" = computed from that pair's mapping rows only;
   * "analysis_wide" = aggregate over every mapping row of the analysis. */
  scope?: "pair" | "analysis_wide";
  equation3: EquationResult | null;
  equation4: EquationResult | null;
  uncovered_drivers?: UncoveredDriver[];
  unresolved_outcome_ids?: number[];
  explanation?: string;
  partial_policy?: string;
  default_weight_notes?: string[];
};

export type PrerequisiteDetail = {
  status: EquationStatus;
  value: number | null;
  prerequisite_status: "unknown" | "confirmed_none" | "listed";
  prerequisite_status_source?: "explicit_field" | "derived_from_text";
  raw_ratio?: number;
  explanation: string;
  satisfied: string[];
  missing: string[];
};

export type EquivalenceDetail = {
  equation5: EquationResult;
  weight_normalization: EquationResult;
  mode: "strict" | "partial";
  S_cog_detail: EquationResult;
  S_pre_detail: PrerequisiteDetail;
};

export type OutcomeMappingDetail = {
  id: number;
  analysis_id: number;
  pair_id: number | null;
  target_outcome_id: number;
  source_outcome_id: number | null;
  similarity: number | null;
  partial_support: number | null;
  coverage_status: string;
  resolved_for_calc: boolean;
  covered_flag: boolean | null;
  reviewer_notes: string | null;
  evidence: string | null;
  importance_weight: number | null;
  target_outcome: { outcome_code: string | null; description: string | null; bloom_level: number | null } | null;
  source_outcome: { outcome_code: string | null; description: string | null; bloom_level: number | null } | null;
};

export type AnalysisGapSummary = {
  id: number;
  competency_code: string | null;
  competency_name: string | null;
  required_level: number;
  demonstrated_level: number | null;
  gap_status: string;
  raw_gap: number | null;
  normalized_severity: number | null;
  priority_score: number | null;
  criticality: number;
  urgency: number;
};

export type AnalysisSettings = {
  equivalence_weights?: Record<string, number>;
  equivalence_mode?: string;
  coverage_threshold?: number;
  partial_policy?: string;
  decision_bands?: Record<string, any>;
};

export type AnalysisDetail = {
  analysis: Analysis & {
    source_record_id: number | null;
    target_record_id: number | null;
    policy_detail_json: string | null;
    workload_json: string | null;
    semantic_json: string | null;
    coverage_json: string | null;
    equivalence_json: string | null;
    summary_json?: string | null;
  };
  policy: PolicyEvaluation | null;
  workload: WorkloadDetail | null;
  semantic: SemanticDetail | null;
  coverage: CoverageDetail | null;
  /** Analysis-wide Eq.3/Eq.4 over ALL pairs' mappings — stays incomplete
   * until every pair's outcomes are adjudicated. */
  analysis_wide_coverage?: CoverageDetail | null;
  equivalence: EquivalenceDetail | null;
  outcome_mappings: OutcomeMappingDetail[];
  pairs?: AnalysisPairDetail[];
  exclusions?: AnalysisPairExclusion[];
  summary?: AnalysisCaseSummary | null;
  competency_gaps: AnalysisGapSummary[];
  settings: AnalysisSettings | null;
};

export type AnalysisPairExclusion = {
  id: number;
  analysis_id: number;
  source_record_id: number | null;
  target_record_id: number | null;
  source_code: string | null;
  source_title: string | null;
  target_code: string | null;
  target_title: string | null;
  source_kind: string | null;
  target_kind: string | null;
  reason: string;
  bucket?: string;
  detail_json?: string | null;
};

export type AnalysisConflict = {
  target_record_id?: number;
  target_code?: string | null;
  target_title?: string | null;
  source_record_id?: number;
  source_code?: string | null;
  source_title?: string | null;
  source_codes?: (string | null)[];
  target_codes?: (string | null)[];
  source_count?: number;
  target_count?: number;
  note?: string;
  // "restructuring_many_to_one" = legitimate curriculum restructuring group;
  // "possible_duplicate_matching" = duplicate claims without restructuring
  // evidence. Either way the target course and its credits count once and the
  // target stays uncovered/unapproved.
  relationship?: "restructuring_many_to_one" | "possible_duplicate_matching";
  is_restructuring?: boolean;
  legitimate_restructuring?: boolean;
  counted_once?: boolean;
  target_counted_once?: boolean;
  covered?: boolean;
  approved?: boolean;
  auto_approved?: boolean;
  requires_faculty_review?: boolean;
  content_status?: string;
};

export type AnalysisRecordMeta = {
  record_id: number;
  code: string | null;
  title: string | null;
  role: string | null;
  kind: string | null;
  kind_provenance: string | null;
  kind_provenance_label: string | null;
  is_combined: boolean;
  hours_conflict: boolean;
  needs_classification_review: boolean;
  classification_review_reasons: string[];
  credit_category?: CreditCategory | null;
  credit_category_label?: string | null;
  credits?: number | null;
  workload_hours?: number | null;
  needs_credit_review?: boolean;
};

export type AnalysisCandidateRef = AnalysisPairBrief & {
  reason?: string | null;
  relationship?: string | null;
};

export type AnalysisTargetRequirement = AnalysisRecordMeta & {
  candidate_evidence: AnalysisCandidateRef[];
  candidate_count: number;
  candidate_kind: "direct" | "evidence_pending" | "restructuring" | "none";
  covered: boolean;
  approved: boolean;
  auto_approved: boolean;
  requires_faculty_review: boolean;
  content_status?: string;
};

export type AnalysisPairBrief = {
  pair_id?: number | null;
  source_record_id?: number | null;
  source_code?: string | null;
  source_title?: string | null;
  target_record_id?: number | null;
  target_code?: string | null;
  target_title?: string | null;
  tier?: string | null;
  eq5_status?: string | null;
  eq5_score?: number | null;
  pair_status?: string | null;
  recommendation_category?: string | null;
  requires_faculty_review?: boolean;
  auto_approved?: boolean;
  credit_category?: CreditCategory | "mixed_category" | "unknown";
};

export type AnalysisPairDetail = {
  id: number;
  analysis_id: number;
  source_record_id: number | null;
  target_record_id: number | null;
  source_code: string | null;
  source_title: string | null;
  target_code: string | null;
  target_title: string | null;
  source_credits: number | null;
  target_credits: number | null;
  source_verified: boolean;
  target_verified: boolean;
  tier: string;
  candidate_scores_json: string | null;
  signals_json: string | null;
  workload_json?: string | null;
  semantic_json?: string | null;
  coverage_json?: string | null;
  /** Parsed pair-scoped Eq.3/Eq.4 — valid once THIS pair is fully adjudicated,
   * regardless of other pairs. */
  coverage?: CoverageDetail | null;
  equivalence_json?: string | null;
  eq5_status: string | null;
  eq5_score: number | null;
  pair_status: string;
  insufficient_reason: string | null;
  recommendation_category: string | null;
  recommendation_rationale: string | null;
  requires_faculty_review: boolean;
  auto_approved: boolean;
};

export type AnalysisCaseSummary = {
  counts: {
    source_records_total: number;
    target_records_total: number;
    candidate_pairs: number;
    direct_candidates: number;
    restructuring_candidates: number;
    needs_data_pairs?: number;
    excluded_pairs?: number;
    excluded_cross_type_pairs: number;
    potential_equivalence_pairs: number;
    potential_equivalence_source_records: number;
    potential_equivalence_target_records: number;
    insufficient_evidence_pairs: number;
    unmatched_source_records: number;
    uncovered_target_requirements: number;
    classification_review_records: number;
    credit_bearing_candidates?: number;
    zero_credit_audit_candidates?: number;
    gpc_candidates?: number;
    mixed_category_candidates?: number;
    credit_classification_review_records?: number;
    many_to_one_target_conflicts?: number;
    one_to_many_source_conflicts?: number;
    restructuring_many_to_one_conflicts?: number;
    possible_duplicate_conflicts?: number;
    target_requirements_with_candidate_evidence?: number;
    target_requirements_with_restructuring_evidence?: number;
    target_requirements_without_candidate?: number;
    d2_target_credits_counted_once?: number;
    faculty_review_pending_pairs: number;
  };
  direct_candidates: AnalysisPairDetail[];
  restructuring_candidates: AnalysisPairDetail[];
  needs_data_pairs?: AnalysisPairExclusion[];
  excluded_pairs?: AnalysisPairExclusion[];
  excluded_cross_type_pairs: AnalysisPairExclusion[];
  excluded_reason_counts?: Record<string, number>;
  conflicts?: {
    many_to_one_targets?: AnalysisConflict[];
    one_to_many_sources?: AnalysisConflict[];
  };
  potential_equivalences: AnalysisPairDetail[];
  insufficient_evidence_pairs: AnalysisPairDetail[];
  unmatched_source_records: AnalysisRecordMeta[];
  uncovered_target_requirements: AnalysisRecordMeta[];
  // Section D split: D1 candidate evidence, D2 restructuring evidence,
  // D3 no candidate at all (disjoint; union == uncovered_target_requirements).
  target_requirements_d1?: AnalysisTargetRequirement[];
  target_requirements_d2?: AnalysisTargetRequirement[];
  target_requirements_d3?: AnalysisTargetRequirement[];
  section_labels?: Record<string, string>;
  classification_review: AnalysisRecordMeta[];
  credit_category_sections?: {
    credit_bearing?: AnalysisPairBrief[];
    zero_credit_audit?: AnalysisPairBrief[];
    gpc?: AnalysisPairBrief[];
    mixed_category?: AnalysisPairBrief[];
  };
  credit_category_counts?: {
    credit_bearing_candidates: number;
    zero_credit_audit_candidates: number;
    gpc_candidates: number;
    mixed_category_candidates: number;
  };
  credit_classification_review?: AnalysisRecordMeta[];
  faculty_review_pending_pairs: AnalysisPairDetail[];
  notes: string[];
};

export type AcademicRecord = {
  id: number;
  case_id: number;
  course_version_id: number;
  role: "source" | "target";
  verified: boolean;
  verification_note: string | null;
  // Linked marksheet evidence (present when the record has an evidence row).
  evidence_state?: string;
  evidence_provenance?: string | null;
  letter_grade?: string | null;
  grade_point?: number | null;
  credit_earned?: number | null;
  pass_status?: string | null;
  source_pdf_path?: string | null;
  source_page?: number | null;
  imported_by?: string | null;
};

export type LearningOutcome = {
  id: number;
  course_version_id: number;
  outcome_code: string;
  description: string;
  bloom_level: number | null;
  importance_weight: number | null;
};

export type Competency = {
  id: number;
  code: string;
  name: string;
  description: string | null;
  subject_area: string | null;
  scale_max: number;
  is_illustrative_demo: boolean;
};

export type CompetencyRequirement = {
  id: number;
  competency_id: number;
  course_version_id: number;
  outcome_id: number | null;
  required_level: number;
  criticality: number;
  urgency: number;
  is_active?: boolean;
};

export const competenciesApi = {
  patchRequirement: (
    id: number,
    body: Partial<Pick<CompetencyRequirement, "required_level" | "criticality" | "urgency" | "is_active">>,
  ) => api.patch<CompetencyRequirement>(`/competencies/requirements/${id}`, body),
};

/* ---------------------------------------------------------------------------
 * Evaluation results — parsed shapes for GET /api/evaluation/runs/{id}
 * ------------------------------------------------------------------------- */

export type EvalPerClass = { precision: number | null; recall: number | null; f1: number | null; support: number };

export type EvalMetrics = {
  confusion_matrix?: { labels: string[]; matrix: number[][] };
  accuracy: number | null;
  per_class: Record<string, EvalPerClass>;
  macro_f1: number | null;
  weighted_f1: number | null;
  n_evaluated: number;
};

export type EvalSplitBlock = {
  metrics: EvalMetrics;
  n_cases_in_split: number;
  n_expert_insufficient_evidence: number;
  n_abstained: number;
  n_evaluated: number;
  n_provisional: number;
  prediction_coverage: number | null;
  errors: Record<string, any>[];
  rows: Record<string, any>[];
};

export type EvalMethodResult = {
  method: string;
  n_total_cases: number;
  by_split: Record<string, EvalSplitBlock>;
};

export type EvalCommonSubsetBlock = {
  description: string;
  n_common: number;
  common_case_ids: number[];
  per_method: Record<string, { metrics: EvalMetrics; n_evaluated_on_common: number; n_provisional_on_common: number }>;
};

export type EvaluationResults = {
  status?: string;
  n_cases?: number;
  splits_included?: string[];
  methods: Record<string, EvalMethodResult>;
  common_subset_by_split: Record<string, EvalCommonSubsetBlock>;
  evaluated_case_ids_by_split?: Record<string, number[]>;
  metrics_scope: string;
  disclaimer: string;
};

export type EvaluationSummary = {
  n_cases: number;
  by_split: Record<string, number>;
  by_label?: Record<string, number>;
  illustrative_count: number;
  leakage_violations: Record<string, any>[];
  semantic_method: string;
  disclaimer?: string;
};


// ----- Real marksheets (Task 2: grade-card ingestion pipeline) -------------

export type MarksheetSubjectRow = {
  code: string;
  name: string;
  letter_grade: string | null;
  grade_point: number | null;
  marksheet_credit: number | null;
  curriculum_code: string | null;
  curriculum_name: string | null;
  curriculum_credit: number | null;
  classification: string;
  credit_comparison: string;
  notes: string[];
};

export type MarksheetSemester = {
  semester: number;
  academic_year: string;
  exam: string;
  source_pdf: string;
  result: string;
  sgpa: number | null;
  percentage: number | null;
  marks_full: number | null;
  marks_obtained: number | null;
  marksheet_credit_total: number;
  curriculum_credit_total: number | null;
  subjects: MarksheetSubjectRow[];
  curriculum_subjects_without_evidence: string[];
  audits_without_evidence: string[];
};

export type MarksheetProfile = {
  available: boolean;
  message?: string;
  student?: {
    case_id: number;
    case_code: string;
    name: string;
    institution: string;
    batch: string;
    batch_year: number;
    batch_verification: string;
    programme: string;
    curriculum_version_used: string;
    curriculum_version_note: string;
  };
  summary?: {
    pdfs_processed: number;
    subjects_extracted: number;
    exact_matches: number;
    possible_matches_review: number;
    unmatched: number;
    failed_incomplete: number;
    insufficient_data: number;
    credit_mismatches: number;
    records_linked_to_case: number;
    records_newly_created: number;
  };
  semesters?: MarksheetSemester[];
  credit_gap?: {
    semesters_covered: number[];
    earned_credits_verified: number;
    curriculum_credits_sem1_3: number;
    gap: number;
    basis: string;
    note: string;
  };
  curriculum_comparison?: {
    source_year: number;
    target_year: number;
    counts: Record<string, number>;
    totals: Record<string, any>;
    semantic_method: string;
    content_status: string;
    disclaimer: string;
  } | null;
  recovery?: {
    failed_or_incomplete_subjects: { code: string; name: string; grade: string | null }[];
    summary: string;
    recommendation: string;
  };
  limitations?: string[];
};

export const marksheetApi = {
  profile: () => api.get<MarksheetProfile>("/marksheet/profile"),
};


// ---------------------------------------------------------------------------
// Curriculum browsing (Year -> Semester -> Course) for the records picker.
// Backed by /api/curriculum/versions (+ /{id} detail); no data is hardcoded.
// ---------------------------------------------------------------------------

export type CurriculumYearOption = {
  id: number;
  year: number;
  title_original: string;
  programme: string;
  university?: string;
};

export type CurriculumCourseOption = {
  id: number;
  course_code: string;
  course_name: string;
  credits: number | null;
  course_type: string | null;
  component_kind: string | null;
  course_version_id: number | null;
  is_elective_group?: boolean;
  is_audit?: boolean;
};

export type CurriculumSemesterOption = {
  id: number;
  number: number;
  label: string | null;
  courses: CurriculumCourseOption[];
};

export type CurriculumVersionDetail = {
  id: number;
  year: number;
  title_original: string;
  programme: string;
  semesters: CurriculumSemesterOption[];
};

export const curriculumApi = {
  years: () => api.get<CurriculumYearOption[]>("/curriculum/versions"),
  versionDetail: (versionId: number) =>
    api.get<CurriculumVersionDetail>(`/curriculum/versions/${versionId}`),
  studentGaps: (caseId: number, sourceId: number, targetId: number) =>
    api.get<StudentGapsResult>(
      `/curriculum/student-gaps?case_id=${caseId}&source=${sourceId}&target=${targetId}`
    ),
};


// ---------------------------------------------------------------------------
// Academic records (attached course versions per case) + bulk semester attach.
// ---------------------------------------------------------------------------

export type AcademicRecordRow = {
  id: number;
  case_id: number;
  course_version_id: number;
  role: string;
  verified: boolean;
  /** none | marksheet_transcribed | human_reviewed | institution_verified */
  evidence_state?: string;
  evidence_provenance?: string | null;
  letter_grade?: string | null;
  grade_point?: number | null;
  credit_earned?: number | null;
  pass_status?: string | null;
  source_pdf_path?: string | null;
  source_page?: number | null;
  imported_by?: string | null;
};

export type MarksheetMatchRow = {
  course_code: string;
  course_name: string | null;
  semester: number | null;
  academic_year: string | null;
  printed_grade: string | null;
  printed_grade_point: number | null;
  printed_credit: number | null;
  record_id: number | null;
  course_version_id: number | null;
  record_course_name: string | null;
  record_credits: number | null;
  record_semester: number | null;
  record_curriculum_year: number | null;
  record_verified: boolean;
  evidence_state: string | null;
  issues: string[];
  status: string;
  importable: boolean;
  source_pdf: string | null;
  source_pdf_exists: boolean;
};

export type MarksheetPreview = {
  available: boolean;
  case_id?: number;
  message?: string;
  expected_matches?: number;
  matches?: MarksheetMatchRow[];
  conflicts?: MarksheetMatchRow[];
  already_imported?: MarksheetMatchRow[];
  excluded_audits?: {
    record_id: number;
    course_code: string;
    course_name: string | null;
    credits: number | null;
    reason: string;
  }[];
  unmatched_records?: {
    record_id: number;
    course_code: string;
    course_name: string | null;
    credits: number | null;
    reason: string;
  }[];
  totals?: {
    printed_credit_total?: number;
    matchable_credit_total?: number;
    importable_count?: number;
    conflict_count?: number;
    already_imported_count?: number;
    excluded_audit_count?: number;
  };
  semesters?: Record<
    string,
    {
      semester: number | null;
      academic_year: string | null;
      printed_subjects: number;
      printed_credit_total: number | null;
      subject_credit_sum: number;
      credit_totals_consistent: boolean;
      pdf: { path: string | null; exists: boolean; size_bytes: number | null; sha256: string | null; pages: number | null; state: string };
    }
  >;
  cross_check?: { artifact: string; differences: unknown[] };
  student?: Record<string, unknown>;
  extraction?: Record<string, unknown>;
};

export type EvidenceRevision = {
  revision: number;
  created_by: string | null;
  note: string | null;
  source_pdf_sha256: string | null;
  created_at: string | null;
};

export type EvidenceReviewRow = {
  record_id: number;
  course_version_id: number;
  course_code: string | null;
  course_title: string | null;
  semester: number | null;
  academic_year: string | null;
  letter_grade: string | null;
  grade_point: number | null;
  credit_earned: number | null;
  pass_status: string | null;
  printed_credits_record: number | null;
  provenance: string | null;
  state: string;
  // Phase 2: corrections append revisions; review decisions link the exact
  // revision they verified.
  current_revision?: number | null;
  revisions?: EvidenceRevision[];
  source_pdf_path: string | null;
  source_pdf_sha256: string | null;
  source_page: number | null;
  evidence_reference: string | null;
  imported_by: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
  attested_by: string | null;
  attested_institution: string | null;
  attestation_reference: string | null;
  record_verified: boolean;
  has_evidence: boolean;
  audit: {
    id: number;
    decision: string;
    reviewer: string;
    note: string | null;
    evidence_reference: string | null;
    previous_state: string | null;
    resulting_state: string | null;
    evidence_revision?: number | null;
    created_at: string | null;
  }[];
};

export type EvidenceReviewWorkspace = {
  case_id: number;
  rows: EvidenceReviewRow[];
  counts: Record<string, number>;
  states: Record<string, string>;
  policy_note?: string;
};

export type EvidenceReviewResult = {
  evidence_id: number;
  state: string;
  previous_state?: string;
  decision: string;
  status: string;
  reviewer: string;
  // Phase 2: the exact evidence revision this decision is linked to.
  evidence_revision?: number | null;
  audit_id: number | null;
};

export type EvidenceBackedRecord = {
  record_id: number;
  course_code: string | null;
  course_title: string | null;
  letter_grade: string | null;
  grade_point: number | null;
  credit_earned: number | null;
  pass_status: string | null;
  provenance: string | null;
  evidence_state: string | null;
  reviewed_by: string | null;
  attested_by: string | null;
  attestation_reference: string | null;
  record_verified: boolean;
  pass_state: boolean;
  pass_basis: string;
  counts_toward_s_pre: boolean;
};

export type MarksheetImportResult = {
  imported: number;
  imported_codes?: string[];
  skipped_existing: number;
  skipped_unconfirmed: number;
  blocked: number;
  blocked_codes?: string[];
  reviewer?: string;
  provenance?: string;
  verification_state?: string;
  reason?: string;
};

export type SemesterAttachResult = {
  attached: number;
  existed: number;
  failed: number;
  total: number;
  semester: string;
};

export const recordsApi = {
  list: (caseId?: number) =>
    api.get<AcademicRecordRow[]>(caseId != null ? `/records?case_id=${caseId}` : "/records"),
  attachSemester: (body: {
    case_id: number;
    semester_id: number;
    role: "source" | "target";
    verified?: boolean;
  }) => api.post<SemesterAttachResult>("/records/attach-semester", body),
  marksheetPreview: (caseId: number) =>
    api.get<MarksheetPreview>(`/records/marksheet/preview?case_id=${caseId}`),
  importMarksheetEvidence: (body: {
    case_id: number;
    confirmed_codes: string[];
    // Phase 2: the importing reviewer comes from the authenticated session;
    // these fields are optional and ignored by the server.
    reviewer?: string;
    note?: string | null;
  }) => api.post<MarksheetImportResult>("/records/marksheet/import", body),
  evidenceReviewWorkspace: (caseId: number) =>
    api.get<EvidenceReviewWorkspace>(`/records/evidence-review?case_id=${caseId}`),
  // Phase 2: reviewer identity is taken from the session on the server.
  reviewEvidence: (recordId: number, body: { decision: string; reviewer?: string; note?: string | null }) =>
    api.post<EvidenceReviewResult>(`/records/${recordId}/evidence-review`, body),
  attestEvidence: (
    recordId: number,
    body: {
      attested_by?: string;
      institution: string;
      attestation_reference: string;
      note?: string | null;
    },
  ) => api.post<EvidenceReviewResult>(`/records/${recordId}/evidence/attestation`, body),
};

// ---------------------------------------------------------------------------
// Faculty workspace (Phase 2): one assigned case, everything the reviewing
// faculty member needs in one read-only aggregation.
// ---------------------------------------------------------------------------

export type FacultyWorkspaceCase = {
  id: number;
  case_code: string;
  name_or_alias: string;
  application_status: string;
  programme: string | null;
  previous_institution: string | null;
  target_institution: string | null;
  source_curriculum_version: string | null;
  target_curriculum_version: string | null;
  assigned_faculty: { id: number; username: string; full_name: string | null } | null;
  is_illustrative_demo: boolean;
};

export type FacultyWorkspaceAnalysis = {
  id: number;
  status: string;
  stale: boolean;
  stale_reason: string | null;
  policy_status: string | null;
  policy_version: string | null;
  source_curriculum_version: string | null;
  target_curriculum_version: string | null;
  evidence_fingerprint: string | null;
  recommendation_category: string | null;
  created_at: string | null;
};

export type FacultyWorkspacePair = {
  pair_id: number;
  source_record_id: number | null;
  source_code: string | null;
  source_title: string | null;
  target_record_id: number | null;
  target_code: string | null;
  target_title: string | null;
  source_credits: number | null;
  target_credits: number | null;
  source_verified: boolean | null;
  target_verified: boolean | null;
  tier: string | null;
  pair_status: string | null;
  insufficient_reason: string | null;
  eq5_status: string | null;
  eq5_score: number | null;
  // Incomplete Eq.5 lists its missing components; scoring rules never change.
  eq5_missing_components: string[];
  eq5_explanation: string | null;
  requires_faculty_review: boolean | null;
  auto_approved: boolean | null;
  workload: Record<string, any> | null;
  semantic: Record<string, any> | null;
  coverage: Record<string, any> | null;
  prerequisite_summary: Record<string, any> | null;
  // Phase 4: Curriculum evolution evidence (matches AnalysisPair.evolution_json structure)
  evolution?: {
    skipped_reason?: string;
    evidence_fingerprint?: string;
    computed_at_run?: boolean;
    source?: {
      course_version_id: number;
      curriculum_offering_id: number;
      curriculum_version_id: number;
      version_label: string;
      authority_class: string;
      source_document: string | null;
      source_page: number | null;
    };
    target?: {
      course_version_id: number;
      curriculum_offering_id: number;
      curriculum_version_id: number;
      version_label: string;
      authority_class: string;
      source_document: string | null;
      source_page: number | null;
    };
    semantic_method?: string;
    evolution?: {
      source_version: string;
      target_version: string;
      topics: {
        unchanged: string[];
        added: string[];
        removed: string[];
        potentially_equivalent: { source: string; target: string; score: number }[];
      };
      outcomes: {
        unchanged: string[];
        modified: { code: string; score: number }[];
        added: string[];
        removed: string[];
        potentially_equivalent: { code: string; score: number }[];
        requires_faculty_review: string[];
      };
      prerequisites: {
        source_status: string;
        target_status: string;
        added: string[];
        removed: string[];
        unchanged: string[];
        note: string | null;
      };
      workload: { source: number; target: number; changed: boolean };
      practical_components_changed: boolean;
      assessment_description_changed: boolean;
      cognitive?: {
        status: string;
        value: number | null;
        per_outcome: { code: string; source_bloom_level: number | null; target_bloom_level: number | null; direction: string; score: number | null }[];
        explanation: string;
        counts: { unchanged: number; increased: number; decreased: number; unavailable: number };
      };
      disclaimer: string;
    };
  };
};

export type FacultyWorkspaceMapping = {
  mapping_id: number;
  pair_id: number | null;
  target_outcome: {
    id: number;
    outcome_code: string | null;
    description: string | null;
    bloom_level: number | null;
  };
  source_outcome: {
    id: number;
    outcome_code: string | null;
    description: string | null;
  } | null;
  similarity: number | null;
  coverage_status: string;
  resolved_for_calc: boolean;
  covered_flag: boolean | null;
  reviewer_notes: string | null;
};

export type FacultyWorkspacePrerequisite = {
  pair_id: number;
  assessments: {
    criterion: string;
    criterion_index: number;
    status: string;
    satisfied: boolean | null;
    source_record_id: number | null;
    reviewer: string | null;
    reviewed_at: string | null;
    notes: string | null;
    evidence_verified: boolean | null;
    evidence_basis: string | null;
  }[];
};

export type FacultyWorkspaceRecommendation = {
  pair_id: number;
  source_code: string | null;
  target_code: string | null;
  recommendation_category: string | null;
  recommendation_rationale: string | null;
  pair_status: string | null;
  requires_faculty_review: boolean | null;
  auto_approved: boolean | null;
};

export type FacultyWorkspace = {
  case: FacultyWorkspaceCase;
  analysis: FacultyWorkspaceAnalysis | null;
  policy: PolicyEvaluation | null;
  evidence: EvidenceReviewWorkspace;
  pairs: FacultyWorkspacePair[];
  outcome_mappings: FacultyWorkspaceMapping[];
  prerequisites: FacultyWorkspacePrerequisite[];
  faculty_recommendations: FacultyWorkspaceRecommendation[];
  equation_endpoints: Record<string, string | null>;
  note: string;
};

export const facultyWorkspaceApi = {
  load: (caseId: number, analysisId?: number) =>
    api.get<FacultyWorkspace>(
      `/analysis/faculty-workspace?case_id=${caseId}` +
        (analysisId != null ? `&analysis_id=${analysisId}` : ""),
    ),
};


// ---------------------------------------------------------------------------
// Student-specific academic gap analysis (advisory; faculty approval required).
// ---------------------------------------------------------------------------

export type StudentGapTargetRef = {
  course_code: string;
  course_name: string;
  mapping_classification: string;
  requires_faculty_review: boolean;
  auto_approved: boolean;
  content_status: string;
};

export type StudentGapRow = {
  record_id: number | null;
  course_code: string;
  course_name: string;
  credits: number | null;
  workload_hours?: number | null;
  semester: number | null;
  course_type: string | null;
  credit_category?: CreditCategory | null;
  credit_category_label?: string | null;
  needs_manual_review?: boolean;
  review_reasons?: string[];
  role: string;
  verified: boolean | null;
  letter_grade: string | null;
  grade_point: number | null;
  marks_obtained: number | null;
  marks_full: number | null;
  credit_earned: number | null;
  pass_status: string | null;
  source_filename: string | null;
  source_page: number | null;
  classification: string;
  reason: string;
  targets: StudentGapTargetRef[];
  requires_faculty_review: boolean | null;
  auto_approved: boolean | null;
  content_status: string | null;
  advisory?: boolean | null;
  confirmed_deficiency?: boolean | null;
};

export type StudentGapSummary = {
  source_records: number;
  target_records: number;
  potentially_equivalent: number;
  unmatched_previous_courses: number;
  new_target_requirements: number;
  failed_incomplete: number;
  insufficient_evidence: number;
  non_credit_audit: number;
  target_non_credit_audit: number;
  gpc_courses?: number;
  unclassified_zero_credit?: number;
  earned_credits_pass_evidence: number;
  target_credits_not_counted: number;
  mappings_available: number;
};

export type StudentGapsResult = {
  case: { id: number; case_code: string; name_or_alias: string };
  source: { id: number; year: number };
  target: { id: number; year: number };
  summary: StudentGapSummary;
  potentially_equivalent: StudentGapRow[];
  unmatched_previous_courses: StudentGapRow[];
  new_target_requirements: StudentGapRow[];
  failed_incomplete: StudentGapRow[];
  insufficient_evidence: StudentGapRow[];
  non_credit_audit: StudentGapRow[];
  target_non_credit_audit: StudentGapRow[];
  gpc_courses?: StudentGapRow[];
  unclassified_zero_credit?: StudentGapRow[];
  faculty_approval_required: boolean;
  auto_approved: boolean;
  content_status: string;
  disclaimer: string;
};


// ---------------------------------------------------------------------------
// Credit categories & separated credit metrics (read-only, advisory).
// Credit-bearing courses, zero-credit audit courses and GPC / qualifying
// courses are kept in strictly separate sections and are never summed into
// one "total credits" figure.
// ---------------------------------------------------------------------------

export type CreditCategory =
  | "credit_bearing"
  | "zero_credit_audit"
  | "gpc"
  | "unclassified_zero_credit";

export type CreditMetric = {
  key: string;
  label: string;
  value: number;
  unit: "credits" | "courses";
  definition: string;
  basis: string;
  counts_as_earned?: boolean;
};

export type CreditCounts = {
  source_records: number;
  target_records: number;
  source_credit_bearing: number;
  source_zero_credit_audit: number;
  source_gpc: number;
  target_credit_bearing: number;
  target_zero_credit_audit: number;
  target_gpc: number;
  classification_review_records: number;
};

export type CaseCreditMetrics = {
  case: { id: number; case_code: string; name_or_alias: string };
  metrics: Record<string, CreditMetric>;
  counts: CreditCounts;
  supporting: {
    earned_credits_on_unverified_records: number;
    unverified_earned_credits_note: string;
    latest_analysis_id: number | null;
    potential_target_records: number[];
    approved_target_records: number[];
  };
  notes: string[];
  disclaimer: string;
};

export type DashboardCreditTile = {
  key: string;
  label: string;
  value: number;
  unit: "credits" | "courses";
  definition: string;
};

export type DashboardCreditMetrics = {
  cases: number;
  tiles: DashboardCreditTile[];
  counts: Record<string, number>;
  per_case: {
    case_id: number;
    case_code: string;
    name_or_alias: string;
    is_illustrative_demo: boolean;
    metrics: Record<string, CreditMetric>;
    counts: CreditCounts;
  }[];
  notes: string[];
  disclaimer: string;
};

export type RecordsSummaryRow = {
  record_id: number;
  case_id: number;
  role: string;
  course_version_id: number;
  course_code: string | null;
  course_title: string | null;
  credits: number | null;
  workload_hours: number | null;
  credit_category: CreditCategory;
  credit_category_label: string;
  classification_basis: string;
  classification_basis_label: string;
  stored_component_kind: string | null;
  stored_course_type: string | null;
  stored_is_audit: boolean;
  needs_manual_review: boolean;
  review_reasons: string[];
  notes: string[];
  semester: number | null;
  verified: boolean;
  pass_status: string | null;
  letter_grade: string | null;
  credit_earned: number | null;
  source_filename: string | null;
};

export type RecordsSummarySection = {
  category: string;
  label: string | null;
  count: number;
  credits: number;
  workload_hours: number;
  rows: RecordsSummaryRow[];
};

export type RecordsSummary = {
  case_id: number | null;
  total_records: number;
  case_ids: number[];
  sections: Record<string, RecordsSummarySection>;
  counts: {
    total_records: number;
    credit_bearing: number;
    zero_credit_audit: number;
    gpc: number;
    unclassified_zero_credit: number;
    needs_manual_review: number;
  };
  classification_review: RecordsSummaryRow[];
  notes: string[];
};

export const creditsApi = {
  caseMetrics: (caseId: number) =>
    api.get<CaseCreditMetrics>(`/credits/case-metrics?case_id=${caseId}`),
  dashboard: () => api.get<DashboardCreditMetrics>("/credits/dashboard"),
  recordsSummary: (caseId?: number) =>
    api.get<RecordsSummary>(
      caseId != null ? `/credits/records-summary?case_id=${caseId}` : "/credits/records-summary"
    ),
};

export type EqVerificationCard = {
  equation_id: string;
  number: number;
  title: string;
  paper_section: string;
  paper_formula: string;
  paper_formula_latex: string;
  input_variables: { symbol: string; meaning: string; value: unknown }[];
  sample_input: Record<string, unknown>;
  sample_input_provenance: string;
  substitution: string;
  expected_value: number | null;
  expected_exact: string | null;
  expected_derivation: string;
  actual_value: number | null;
  actual_status: string;
  production_function: string;
  production_result: Record<string, any>;
  tolerance: number;
  verdict: string;
  explanation: string;
  notes: string[];
  secondary_checks: {
    name: string;
    expected: unknown;
    actual: unknown;
    verdict: string;
    note?: string;
  }[];
};

export type VerificationPayload = {
  demo_name: string;
  paper: { title: string; file: string };
  pair_used: Record<string, any>;
  read_only: boolean;
  db_writes: boolean;
  changes_nothing: string[];
  cards: EqVerificationCard[];
  summary: { total: number; passed: number; failed: number; all_passed: boolean };
  test_evidence: { available: boolean; note?: string; data?: any };
};

export type EquationScope = {
  type: string;
  pair_id?: number | null;
  source_code?: string | null;
  target_code?: string | null;
  pair_status?: string | null;
  note?: string;
};

export type EquationStatusRow = {
  equation: string;
  label: string;
  execution_point: string;
  status: string;
  value: number | null;
  reason: string | null;
  severity?: number | null;
  scope?: EquationScope | null;
  rows?: any[];
};

export type CourseMatch = {
  pair_id: number;
  source_code: string | null;
  source_title: string | null;
  target_code: string | null;
  target_title: string | null;
  tier: string;
  source_verified: boolean;
  target_verified: boolean;
  eq1: { status: string; value: number | null; reason: string | null };
  eq2: { status: string; value: number | null; reason: string | null };
  eq3: { status: string; value: number | null; reason: string | null };
  eq5: { status: string; value: number | null; reason: string | null };
  pair_status: string;
  recommendation_category: string | null;
  recommendation_rationale: string | null;
  insufficient_reason: string | null;
  outcome_mappings: { total: number; covered: number; not_covered: number; unresolved: number; reviewer_decisions: number };
  auto_approved: boolean;
  requires_faculty_review: boolean;
};

export type RecoveryTopic = {
  item_id: number;
  competency: string | null;
  competency_code: string | null;
  gap_status: string | null;
  normalized_severity: number | null;
  priority_score: number | null;
  title: string;
  activity_type: string;
  rationale: string | null;
  learning_objective: string | null;
  validation_method: string | null;
  estimated_hours: number | null;
  completion_status: string;
};

export type ReentryCondition = {
  id: string;
  label: string;
  met: boolean;
  evidence: string;
  basis?: string;
  basis_note?: string;
};

export type ReentryAssessment = {
  status: string;
  disclaimer: string;
  conditions: ReentryCondition[];
  conditions_met: number;
  conditions_total: number;
  institutionally_confirmed_met?: number;
  research_demo_conditions?: number;
  academic_position: Record<string, any>;
  assessment: string;
};

export type CaseReport = {
  generated_at: string;
  disclaimer: string;
  scope: { case_id: number; case_code: string; analysis_id: number | null; same_case_across_steps: boolean };
  case: Record<string, any>;
  records: any[];
  analysis: any;
  equations: EquationStatusRow[];
  equations_scope?: EquationScope;
  course_matches: CourseMatch[];
  curriculum_comparison?: CurriculumComparison;
  credit_context?: CreditContext;
  syllabus_outcome_analysis?: SyllabusOutcomeAnalysis;
  research_provenance?: Record<string, any>;
  student_learning_gaps?: StudentLearningGaps;
  recovery_topics: RecoveryTopic[];
  reentry_assessment: ReentryAssessment;
  competency_gaps: any[];
  recovery_plans: any[];
  assessments: any[];
};

/* ---------------------------------------------------------------------------
 * Detailed-syllabus intelligence for one analysis pair (read-only)
 * ------------------------------------------------------------------------- */

export type SyllabusIntelOutcome = {
  outcome_code: string;
  description: string;
  bloom_level: number | null;
  bloom_inferred: boolean | null;
  source_page: number | null;
};

export type SyllabusIntelModule = {
  module_index: number;
  module_type: string;
  title: string | null;
  hours: number | null;
};

export type SyllabusIntelSide = {
  role: string;
  course_version_id: number;
  course_code: string | null;
  course_title: string | null;
  learning_outcome_count: number;
  linked: boolean;
  reason?: string;
  syllabus?: {
    syllabus_course_id: number;
    course_name: string;
    authority_class: string;
    provisional: boolean;
    document_year: number | null;
    file_name: string | null;
    sha256: string | null;
    page_count: number | null;
    semester_number: number | null;
    credits: number | null;
    structure_match_status: string;
    objectives_text: string | null;
    prerequisites_text: string | null;
    textbooks_text: string | null;
    reconstruction_note: string | null;
    module_count: number;
    modules: SyllabusIntelModule[];
    outcomes: SyllabusIntelOutcome[];
  };
};

export type SyllabusIntelRecommendation = {
  target_outcome_code: string;
  target_description: string;
  target_page: number | null;
  target_bloom_level?: number | null;
  recommendation: string;
  label: string | null;
  disclaimer: string | null;
  provisional_warning?: string | null;
  primary_source_outcome_code: string | null;
  primary_source_basis: string | null;
  cosine_best_source_outcome_code?: string | null;
  cosine_best_similarity?: number | null;
  [k: string]: any;
};

export type SyllabusIntelAi = {
  available: boolean;
  reason?: string;
  pair_id?: string;
  kind?: string;
  credit_bearing?: boolean;
  audit_class?: string;
  audit_reference?: string;
  rationale?: string;
  label?: string | null;
  disclaimer?: string | null;
  summary?: { total_target_outcomes: number; by_recommendation: Record<string, number> };
  recommendations?: SyllabusIntelRecommendation[];
};

export type SyllabusIntel = {
  pair_id: number;
  analysis_id: number;
  case_id: number | null;
  source_code: string | null;
  target_code: string | null;
  pair_status: string;
  auto_approved: boolean;
  requires_faculty_review: boolean;
  source: SyllabusIntelSide;
  target: SyllabusIntelSide;
  ai_recommendations: SyllabusIntelAi;
  note: string;
  provisional_warning: string;
};

export function fetchPairSyllabusIntel(pairId: number): Promise<SyllabusIntel> {
  return api.get<SyllabusIntel>(`/analysis/pairs/${pairId}/syllabus-intel`);
}

/* ---------------------------------------------------------------------------
 * Evidence-linked prerequisite workflow (Equation 5 — S_pre)
 * ------------------------------------------------------------------------- */

export type PrerequisiteCandidate = {
  record_id: number | null;
  course_code: string | null;
  course_title: string | null;
  similarity: number;
  verified: boolean;
  evidence_basis: string | null;
  grade: string | null;
  /** Why this course was suggested (wording / subject area / evidence provenance). */
  reason?: string | null;
  /** Compound-criterion aspects this course appears to cover. */
  matched_aspects?: string[];
  missing_aspects?: string[];
  subject_areas?: string[];
  is_lab_variant?: boolean;
  /** Evidence attached to the candidate record (transcription, never verification). */
  evidence_provenance?: string | null;
  evidence_state?: string | null;
  letter_grade?: string | null;
  grade_point?: number | null;
  credit_earned?: number | null;
  pass_status?: string | null;
  /** Suggestions are advisory only — never applied automatically. */
  suggestion_only: boolean;
};

export type PrerequisiteAssessment = {
  criterion: string;
  criterion_index: number;
  status: "matched" | "provisional" | "unmatched" | string;
  satisfied: boolean;
  source_record_id: number | null;
  source_course_code: string | null;
  source_course_title: string | null;
  reviewer: string | null;
  reviewed_at: string | null;
  notes: string | null;
  evidence_verified: boolean | null;
  evidence_basis: string | null;
};

export type PrerequisiteAspectLink = {
  id: number;
  source_record_id: number | null;
  source_course_code: string | null;
  source_course_title: string | null;
  decision: string;
  content_support: string;
  content_terms: string | null;
  justification_note: string | null;
  evidence_verified: boolean;
  evidence_basis: string | null;
  record_verified: boolean;
  reviewer: string | null;
  reviewed_at: string | null;
  notes: string | null;
};

export type PrerequisiteAspect = {
  aspect: string;
  status: string;
  links: PrerequisiteAspectLink[];
  explanation: string;
};

export type PrerequisiteCriterion = {
  index: number;
  criterion: string;
  is_code_criterion: boolean;
  candidates: PrerequisiteCandidate[];
  assessment: PrerequisiteAssessment | null;
  status: "matched" | "unmatched" | "ambiguous" | "provisional" | "missing" | string;
  explanation: string;
  /** Per-aspect reviewer decisions for a compound criterion. */
  aspects?: PrerequisiteAspect[];
};

export type PrerequisiteSPre = {
  status: string;
  value: number | null;
  explanation: string;
  satisfied: string[];
  missing: string[];
  workflow?: string;
  prerequisite_status?: string;
  prerequisite_status_source?: string;
};

export type PairPrerequisites = {
  pair_id: number;
  analysis_id: number;
  target: {
    course_code: string | null;
    course_title: string | null;
    prerequisites_text: string | null;
    prerequisite_status: string;
  };
  criteria: PrerequisiteCriterion[];
  counts: Record<string, number>;
  S_pre: PrerequisiteSPre;
  assessments: PrerequisiteAssessment[];
  /** Source records carrying marksheet result evidence (review state shown). */
  evidence_backed_records?: EvidenceBackedRecord[];
  stored_eq5?: {
    eq5_status: string | null;
    eq5_score: number | null;
    pair_status: string | null;
    auto_approved: boolean;
    S_pre_detail: PrerequisiteSPre | null;
    equation5?: unknown;
  };
};

export function fetchPairPrerequisites(pairId: number): Promise<PairPrerequisites> {
  return api.get<PairPrerequisites>(`/analysis/pairs/${pairId}/prerequisites`);
}

export function postPairPrerequisiteAssessment(
  pairId: number,
  body: {
    criterion: string;
    satisfied: boolean;
    source_record_id?: number | null;
    reviewer: string;
    notes?: string | null;
  }
): Promise<PairPrerequisites> {
  return api.post<PairPrerequisites>(`/analysis/pairs/${pairId}/prerequisites/assess`, body);
}

export function postPairPrerequisiteAspectAssessment(
  pairId: number,
  body: {
    criterion: string;
    aspect: string;
    source_record_id?: number | null;
    decision: "supported" | "provisional" | "unsupported";
    reviewer: string;
    justification_note?: string | null;
    notes?: string | null;
  }
): Promise<PairPrerequisites> {
  return api.post<PairPrerequisites>(
    `/analysis/pairs/${pairId}/prerequisites/aspects/assess`,
    body,
  );
}

/* ---------------------------------------------------------------------------
 * Report extensions — curriculum comparison, S3 syllabus analysis, gaps
 * ------------------------------------------------------------------------- */

export type CurriculumComparison = {
  available: boolean;
  reason?: string;
  cached?: boolean;
  comparison_id?: number;
  totals?: Record<string, any>;
  source?: Record<string, any>;
  target?: Record<string, any>;
  /** Full-programme basis note — curriculum totals are NOT student credits. */
  basis?: string;
  [k: string]: any;
};

/** The student's own credit figures — explicitly separated from the
 * full-programme curriculum totals in CurriculumComparison. */
export type CreditContext = {
  available: boolean;
  reason?: string;
  metrics?: Record<string, CreditMetric>;
  supporting?: Record<string, any>;
  note?: string;
};

export type SyllabusOutcomeCourse = {
  role: string;
  course_code: string | null;
  title: string | null;
  semester: number | null;
  linked: boolean;
  verified: boolean;
  reason?: string;
  authority_class?: string;
  provisional?: boolean;
  document_year?: number | null;
  file_name?: string | null;
  structure_match_status?: string;
  syllabus_outcome_count?: number;
  module_count?: number;
  analysis_outcome_count?: number;
};

export type SyllabusOutcomeAnalysis = {
  source_courses: SyllabusOutcomeCourse[];
  target_courses: SyllabusOutcomeCourse[];
  linked_source_count: number;
  linked_target_count: number;
  note: string;
  provisional_warning: string;
};

export type StudentLearningGaps = {
  available: boolean;
  reason?: string;
  summary?: Record<string, number>;
  potentially_equivalent?: any[];
  unmatched_previous_courses?: any[];
  new_target_requirements?: any[];
  failed_incomplete?: any[];
  insufficient_evidence?: any[];
  faculty_approval_required?: boolean;
  auto_approved?: boolean;
  disclaimer?: string;
  [k: string]: any;
};

