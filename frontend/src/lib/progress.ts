import { CaseEvent, Decision, RecoveryTask, StudentCase } from "./api";

/* ---------------------------------------------------------------------------
 * Student-facing progress derivation.
 *
 * Every value below comes from real case data (status + append-only case
 * events + recovery tasks + published decisions). Nothing is invented: no
 * invented percentages, no invented completed milestones. The status field
 * alone does NOT distinguish "document check" from "academic review" — when
 * no supporting event identifies the stage, the stage is shown as
 * "In review" instead of guessing.
 * ------------------------------------------------------------------------- */

export type StageState = "done" | "current" | "todo";

export type Stage = {
  key: "submitted" | "document" | "review" | "bridge" | "decision";
  label: string;
  state: StageState;
  /** Plain-language detail for the stage. */
  note?: string;
  /** Reviewer request shown AT the stage that requested it (never moved). */
  correction?: string | null;
  outcome?: "approved" | "declined" | "returned" | null;
};

export type Progress = {
  stages: Stage[];
  currentKey: string | null;
  /** True when submitted but no event identifies document vs academic review. */
  ambiguous: boolean;
  whoActsNext: string;
  nextStep: string;
};

export type ProgressInput = {
  caseRow: StudentCase;
  events: CaseEvent[];
  tasks?: RecoveryTask[] | null;
  latestDecision?: Decision | null;
  /** From GET /decisions/case/{id} — optional, only when it loaded. */
  terminal?: boolean | null;
  ready?: boolean | null;
  recoveryIncomplete?: boolean | null;
};

const lastOf = (events: CaseEvent[], type: string): CaseEvent | null => {
  let hit: CaseEvent | null = null;
  for (const e of events) {
    if (e.event_type === type && (!hit || e.created_at >= hit.created_at)) hit = e;
  }
  return hit;
};

const time = (e: CaseEvent | null): number => (e ? Date.parse(e.created_at) || 0 : 0);

export function deriveProgress(input: ProgressInput): Progress {
  const { caseRow: c, events } = input;
  const status = (c.status || "").toLowerCase();

  const submittedDone =
    status !== "draft" &&
    (Boolean(lastOf(events, "submitted")) ||
      Boolean(lastOf(events, "resubmitted")) ||
      status !== "draft"); // admin-created cases start submitted

  const analysisRun = lastOf(events, "analysis_run");
  const assigned = lastOf(events, "assigned");
  const decisionEvent = lastOf(events, "decision_published");
  const lastCorrection = lastOf(events, "correction_requested");

  const correctionPending = status === "action_required" && Boolean(c.correction_reason);
  const latest = input.latestDecision ?? null;
  const terminal =
    input.terminal ?? (latest ? latest.decision === "approved" || latest.decision === "declined" : false);
  const returned = Boolean(latest && latest.decision === "returned" && !terminal);

  const tasks = input.tasks ?? null;
  const bridgeTasks = tasks && tasks.length > 0 ? tasks : null;
  const mandatory = bridgeTasks ? bridgeTasks.filter((t) => t.mandatory) : [];
  const mandatoryVerified = mandatory.filter((t) => t.verified).length;
  const bridgeAllVerified = mandatory.length > 0 && mandatoryVerified >= mandatory.length;

  // Which stage asked for the correction? The correction event's timestamp
  // against the first analysis run decides — never the status alone.
  const correctionStage: "document" | "review" | null = correctionPending
    ? analysisRun && time(analysisRun) <= time(lastCorrection)
      ? "review"
      : "document"
    : null;

  const ambiguous =
    submittedDone && !correctionPending && !analysisRun && !assigned && !terminal;

  const stages: Stage[] = [];

  stages.push({
    key: "submitted",
    label: "Submitted",
    state: submittedDone ? "done" : "current",
    note: submittedDone
      ? `Submitted${lastOf(events, "resubmitted") ? " (resubmitted after correction)" : ""}.`
      : "Draft — not submitted yet.",
  });

  if (ambiguous) {
    // Supporting data cannot tell document check from academic review.
    stages.push({
      key: "document",
      label: "In review",
      state: "current",
      note: "Submitted — the case data does not yet distinguish document check from academic review.",
    });
  } else {
    const docDone =
      submittedDone &&
      (Boolean(analysisRun) || Boolean(assigned) || terminal || correctionStage === "review");
    stages.push({
      key: "document",
      label: "Document check",
      state: !submittedDone ? "todo" : terminal || docDone ? "done" : "current",
      note: !submittedDone
        ? "Starts after submission."
        : terminal || docDone
          ? "Evidence and documents checked."
          : "Reviewer checks the submitted documents.",
      correction: correctionStage === "document" ? c.correction_reason : null,
    });

    stages.push({
      key: "review",
      label: "Academic review",
      state: !submittedDone ? "todo" : terminal ? "done" : docDone || correctionStage === "review" ? "current" : "todo",
      note: terminal
        ? "Academic review completed."
        : analysisRun
          ? "Analysis run — reviewer is evaluating equivalences."
          : assigned
            ? "Assigned faculty reviewer is reviewing."
            : docDone
              ? "Waiting for the reviewer to start."
              : "Starts once documents pass the check.",
      correction: correctionStage === "review" ? c.correction_reason : null,
    });
  }

  if (bridgeTasks) {
    stages.push({
      key: "bridge",
      label: "Bridge tasks",
      state: !submittedDone || !analysisRun ? "todo" : bridgeAllVerified || terminal ? "done" : "current",
      note:
        mandatory.length > 0
          ? `${mandatoryVerified} of ${mandatory.length} mandatory task(s) verified.`
          : `${bridgeTasks.length} task(s) on the plan.`,
    });
  }

  stages.push({
    key: "decision",
    label: "Final decision",
    state: terminal ? "done" : returned ? "current" : submittedDone ? "todo" : "todo",
    note: terminal
      ? latest?.decision === "approved"
        ? "Approved — recognized credits published."
        : "Declined — reason published."
      : returned
        ? "Returned for review — this is NOT a final decision."
        : "The approver publishes the decision once every blocker clears.",
    outcome: terminal && latest ? latest.decision : returned ? "returned" : null,
  });

  const current = stages.find((s) => s.state === "current") ?? null;

  // ----- who acts next ----------------------------------------------------
  let whoActsNext: string;
  let nextStep: string;
  if (status === "draft") {
    whoActsNext = "You (student)";
    nextStep = "Complete your draft and submit the application.";
  } else if (correctionPending) {
    whoActsNext = "You (student)";
    nextStep = "Address the reviewer's correction request and resubmit.";
  } else if (terminal) {
    whoActsNext = "Nobody — decision published";
    nextStep = "Your final decision and report are available below.";
  } else if (returned) {
    whoActsNext = "You (student)";
    nextStep = "The case was returned for review — respond and resubmit.";
  } else if (!analysisRun && !assigned) {
    whoActsNext = "Review team (document check)";
    nextStep = "A reviewer is checking your submitted documents.";
  } else if (!analysisRun) {
    whoActsNext = "Assigned faculty reviewer";
    nextStep = "The faculty reviewer is completing the academic review.";
  } else if (input.recoveryIncomplete) {
    whoActsNext = "You (student) — bridge tasks";
    nextStep = "Complete the mandatory bridge tasks so the case can be decided.";
  } else if (input.ready === false) {
    whoActsNext = "Faculty reviewer — resolve blockers";
    nextStep = "Blocking conditions must be resolved before a decision can be published.";
  } else {
    whoActsNext = "Approver";
    nextStep = "The approver reviews and publishes the final decision.";
  }

  return { stages, currentKey: current?.key ?? null, ambiguous, whoActsNext, nextStep };
}

/* ----- contextual next-action card --------------------------------------- */

export type NextAction = {
  kind: "submit" | "correct" | "wait" | "returned" | "decided" | "none";
  title: string;
  detail: string;
  who: string;
};

export function deriveNextAction(input: ProgressInput): NextAction {
  const p = deriveProgress(input);
  const c = input.caseRow;
  const status = (c.status || "").toLowerCase();
  const latest = input.latestDecision ?? null;
  const terminal =
    input.terminal ?? (latest ? latest.decision === "approved" || latest.decision === "declined" : false);

  if (terminal && latest) {
    return {
      kind: "decided",
      title:
        latest.decision === "approved"
          ? "Decision published: approved"
          : `Decision published: ${latest.decision}`,
      detail:
        latest.reason ||
        (latest.decision === "approved"
          ? `Re-entry ${latest.reentry_semester ?? "—"} · ${latest.recognized_total} credit(s) recognized.`
          : "See the reason and full report below."),
      who: "Nobody — the decision is final and published.",
    };
  }
  if (status === "draft") {
    return {
      kind: "submit",
      title: "Submit your application",
      detail:
        "Your application is a draft. Review the details and submit it to enter the review queue.",
      who: "You (student) act next.",
    };
  }
  if (status === "action_required" && c.correction_reason) {
    return {
      kind: "correct",
      title: "Correction requested by the reviewer",
      detail: `"${c.correction_reason}"`,
      who: "You (student) act next — respond and resubmit.",
    };
  }
  if (latest && latest.decision === "returned") {
    return {
      kind: "returned",
      title: "Returned for review — not a final decision",
      detail: latest.reason || "The approver returned the case for further review.",
      who: "You (student) act next.",
    };
  }
  return {
    kind: "wait",
    title: "Waiting on review",
    detail: p.nextStep,
    who: `${p.whoActsNext} act(s) next.`,
  };
}
