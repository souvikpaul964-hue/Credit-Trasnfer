import { useCallback, useEffect, useRef, useState } from "react";
import { CheckCircle2, Download, FileUp, Paperclip, XCircle } from "lucide-react";
import { CaseDocument, documentsApi, eligibilityApi } from "../lib/api";
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  SuccessNote,
  fmtDate,
  inputCls,
} from "./ui";
import { storeDiag } from "./PreliminaryGrades";

/** Human-readable byte size (files are capped at 10 MB server-side). */
function fmtSize(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

const ACCEPTED = ["pdf", "png", "jpg", "jpeg", "webp"];
const MAX_BYTES = 10 * 1024 * 1024;

type FileStatus = {
  name: string;
  state: "waiting" | "uploading" | "reading" | "done" | "duplicate" | "error";
  message?: string;
};

/**
 * Marksheet upload (wizard Step 2): one or several semester marksheets in
 * a single session, drag-and-drop or file picker. Each upload is checked
 * server-side (type, size, duplicate hash within this case) and readable
 * marksheets are then read automatically — the student does not trigger
 * extraction per document. A failed file never discards the others.
 */
export default function CaseDocuments({
  caseId,
  onAttached,
}: {
  caseId: number;
  onAttached?: () => void;
}) {
  const [docs, setDocs] = useState<CaseDocument[]>([]);
  const [docType, setDocType] = useState<"marksheet" | "evidence">("marksheet");
  const [statuses, setStatuses] = useState<FileStatus[]>([]);
  const [busy, setBusy] = useState(false);
  const [dragOver, setDragOver] = useState(false);
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);

  const load = useCallback(async () => {
    try {
      setDocs(await documentsApi.list(caseId));
    } catch {
      /* the card stays empty; upload errors surface inline */
    }
  }, [caseId]);

  useEffect(() => {
    load();
  }, [load]);

  // Student Home deep-links here (#case-documents): scroll the upload card
  // into view once this mounts (case detail data may render it late).
  useEffect(() => {
    if (window.location.hash === "#case-documents") {
      const t = setTimeout(() => {
        document
          .getElementById("case-documents")
          ?.scrollIntoView({ behavior: "smooth", block: "start" });
      }, 350);
      return () => clearTimeout(t);
    }
  }, []);

  const setStatus = (name: string, patch: Partial<FileStatus>) =>
    setStatuses((prev) =>
      prev.map((s) => (s.name === name ? { ...s, ...patch } : s)),
    );

  const uploadFiles = async (files: File[]) => {
    if (!files.length || busy) return;
    setBusy(true);
    setErr("");
    setOk("");
    // Client-side format/size validation with plain-language errors.
    const valid: File[] = [];
    const initial: FileStatus[] = [];
    for (const f of files) {
      const ext = (f.name.split(".").pop() || "").toLowerCase();
      if (!ACCEPTED.includes(ext)) {
        initial.push({
          name: f.name,
          state: "error",
          message: "This file type is not supported. Please upload a PDF, PNG, JPG or WEBP marksheet.",
        });
      } else if (f.size > MAX_BYTES) {
        initial.push({
          name: f.name,
          state: "error",
          message: "This file is larger than 10 MB. Please upload a smaller scan or photo.",
        });
      } else if (f.size === 0) {
        initial.push({ name: f.name, state: "error", message: "This file is empty." });
      } else {
        valid.push(f);
        initial.push({ name: f.name, state: "waiting" });
      }
    }
    setStatuses((prev) => [...initial, ...prev]);
    let uploaded = 0;
    let duplicates = 0;
    try {
      for (const f of valid) {
        setStatus(f.name, { state: "uploading" });
        try {
          const doc = await documentsApi.upload(caseId, f, docType);
          if ((doc as any).duplicate) {
            duplicates += 1;
            setStatus(f.name, {
              state: "duplicate",
              message: "This marksheet is already in your application — no second copy was saved.",
            });
          } else {
            uploaded += 1;
            setDocs((prev) => [doc, ...prev.filter((d) => d.id !== doc.id)]);
            setStatus(f.name, { state: "done", message: "Uploaded." });
          }
        } catch (ex: any) {
          setStatus(f.name, {
            state: "error",
            message: ex.message || "Upload failed. Please try again.",
          });
        }
      }
      if (docType === "marksheet" && uploaded > 0) {
        // Read every uploaded marksheet once, automatically. One unreadable
        // file reports its own problem without discarding the others.
        setStatuses((prev) =>
          prev.map((s) =>
            s.state === "done" ? { ...s, state: "reading", message: "Reading subjects and grades…" } : s,
          ),
        );
        try {
          const res = await eligibilityApi.extractDrafts(caseId);
          if (res.available) {
            storeDiag(caseId, {
              saved: res.saved,
              unmatched: res.unmatched,
              conflicts: res.conflicts,
              needs_confirmation: res.needs_confirmation,
              auto_attached_semesters: res.auto_attached_semesters,
              skipped_verified: res.skipped_verified,
              semester_conflicts: res.semester_conflicts,
              ambiguous_rows: res.ambiguous_rows,
              printed_semesters: res.printed_semesters,
            });
            setStatuses((prev) =>
              prev.map((s) =>
                s.state === "reading"
                  ? { ...s, state: "done", message: `Read ${res.saved?.length ?? 0} subject(s).` }
                  : s,
              ),
            );
            setOk(
              `Done — we read ${res.saved?.length ?? 0} subject(s) from your marksheet(s). ` +
                "Next, check anything flagged in Step 3.",
            );
          } else {
            setStatuses((prev) =>
              prev.map((s) =>
                s.state === "reading"
                  ? { ...s, state: "done", message: "Uploaded, but no grades could be read — you can tap grades in Step 3." }
                  : s,
              ),
            );
            setOk("Uploaded. We could not read grades automatically — you can tap them in Step 3.");
          }
        } catch {
          setStatuses((prev) =>
            prev.map((s) =>
              s.state === "reading"
                ? { ...s, state: "done", message: "Uploaded. Reading did not finish — use “Re-read” in Step 3 if needed." }
                : s,
            ),
          );
        }
        onAttached?.();
      } else if (uploaded > 0) {
        setOk(`Attached ${uploaded} file(s).`);
        onAttached?.();
      }
      if (duplicates > 0 && uploaded === 0) {
        setOk("This marksheet was already in your application — no new copy was saved.");
      }
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  };

  return (
    <div id="case-documents" className="scroll-mt-24">
      <Card
        title="Marksheets & documents"
        titleExtra={
          <span className="text-ink-faint">PDF, PNG, JPG or WEBP · up to 10 MB each · several semesters at once</span>
        }
      >
        {err && <ErrorNote message={err} />}
        {ok && <SuccessNote message={ok} />}

        <div
          role="button"
          tabIndex={0}
          aria-label="Upload marksheets: drag files here or press Enter to choose files"
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              inputRef.current?.click();
            }
          }}
          onDragOver={(e) => {
            e.preventDefault();
            setDragOver(true);
          }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragOver(false);
            uploadFiles([...(e.dataTransfer?.files || [])]);
          }}
          onClick={() => inputRef.current?.click()}
          className={`rounded-sm border-2 border-dashed px-4 py-6 text-center cursor-pointer transition-colors focus-visible:outline-2 focus-visible:outline-violet ${
            dragOver ? "border-violet bg-violet/5" : "border-rule bg-paper"
          }`}
        >
          <FileUp className="w-7 h-7 mx-auto text-wine" aria-hidden />
          <p className="font-semibold mt-2">Drag your marksheet files here</p>
          <p className="text-sm text-ink-soft mt-1">
            or click to choose files. You can select marksheets from several
            semesters together — we read each one automatically.
          </p>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept=".pdf,.png,.jpg,.jpeg,.webp"
            className="sr-only"
            aria-label="Marksheet files to upload"
            onChange={(e) => uploadFiles([...(e.target.files || [])])}
          />
        </div>

        <div className="flex flex-wrap items-end gap-3 mt-4">
          <Field label="Document type">
            <select
              className={inputCls}
              value={docType}
              onChange={(e) => setDocType(e.target.value as "marksheet" | "evidence")}
              aria-label="Document type"
            >
              <option value="marksheet">Marksheet</option>
              <option value="evidence">Evidence</option>
            </select>
          </Field>
          <Button variant="secondary" onClick={() => inputRef.current?.click()} disabled={busy}>
            {busy ? "Uploading…" : "Choose files"}
          </Button>
        </div>

        {statuses.length > 0 && (
          <ul className="mt-4 space-y-2" aria-label="Upload progress">
            {statuses.map((s, i) => (
              <li key={`${s.name}-${i}`} className="flex items-start gap-2 text-sm border border-rule rounded-sm px-3 py-2">
                {s.state === "error" ? (
                  <XCircle className="w-4 h-4 text-danger shrink-0 mt-0.5" aria-hidden />
                ) : s.state === "duplicate" ? (
                  <Paperclip className="w-4 h-4 text-ochre shrink-0 mt-0.5" aria-hidden />
                ) : (
                  <CheckCircle2
                    className={`w-4 h-4 shrink-0 mt-0.5 ${s.state === "done" ? "text-sage" : "text-ink-faint"}`}
                    aria-hidden
                  />
                )}
                <span className="min-w-0">
                  <span className="font-semibold break-all">{s.name}</span>
                  {s.message && <span className="block text-xs text-ink-soft mt-0.5">{s.message}</span>}
                </span>
                {(s.state === "uploading" || s.state === "reading") && (
                  <span className="ml-auto text-xs text-ink-faint shrink-0" role="status">
                    {s.state === "uploading" ? "Uploading…" : "Reading…"}
                  </span>
                )}
              </li>
            ))}
          </ul>
        )}

        <div className="rule-line mt-5 pt-4">
          <p className="text-sm font-semibold mb-2">Your uploaded files</p>
          {docs.length === 0 ? (
            <EmptyState message="No files yet. Upload at least one semester marksheet to continue." />
          ) : (
            <ul className="space-y-2">
              {docs.map((d) => (
                <li
                  key={d.id}
                  className="flex flex-wrap items-center gap-x-3 gap-y-1 border border-rule rounded-sm px-3 py-2 text-sm"
                >
                  <Paperclip className="w-4 h-4 text-ink-faint shrink-0" aria-hidden />
                  <span className="font-medium break-all min-w-0">{d.original_filename}</span>
                  <Badge tone={d.doc_type === "marksheet" ? "wine" : "neutral"}>{d.doc_type}</Badge>
                  {(d as any).duplicate && <Badge tone="warn">Already added</Badge>}
                  <span className="text-xs text-ink-faint mono">{fmtSize(d.size_bytes)}</span>
                  <span className="text-xs text-ink-faint">
                    {d.uploaded_by_name ?? "—"} · {fmtDate(d.created_at)}
                  </span>
                  <a
                    href={documentsApi.downloadUrl(caseId, d.id)}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex min-h-[44px] items-center gap-1.5 text-xs font-semibold text-wine hover:underline ml-auto"
                    aria-label={`Download ${d.original_filename}`}
                  >
                    <Download className="w-3.5 h-3.5" aria-hidden />
                    Download
                  </a>
                </li>
              ))}
            </ul>
          )}
          <p className="text-[11px] text-ink-faint mt-3">
            Files stay attached to your application only. Faculty can download
            them to verify your entries. Uploading the same file twice does
            not create a duplicate copy.
          </p>
        </div>
      </Card>
    </div>
  );
}
