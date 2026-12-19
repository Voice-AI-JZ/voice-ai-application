import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ApiError, apiFetch } from "../../lib/api";
import { useRealtimeEvent } from "../../realtime/useRealtimeEvent";

export interface DocumentItem {
  id: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  status: "uploaded" | "queued" | "processing" | "ready" | "failed";
  version: number;
  chunk_count: number;
  error: string | null;
  created_at: string;
}

const STATUS_STYLE: Record<DocumentItem["status"], string> = {
  uploaded: "bg-slate-100 text-slate-700",
  queued: "bg-sky-50 text-sky-700",
  processing: "bg-indigo-50 text-indigo-700",
  ready: "bg-emerald-50 text-emerald-700",
  failed: "bg-rose-50 text-rose-700",
};

const STATUS_RANK: Record<DocumentItem["status"], number> = {
  uploaded: 0,
  queued: 1,
  processing: 2,
  ready: 3,
  failed: 3,
};

const STATUS_LABEL: Record<DocumentItem["status"], string> = {
  uploaded: "Uploaded",
  queued: "Queued",
  processing: "Processing",
  ready: "Ready",
  failed: "Failed",
};

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function DocumentStatusBadge({ doc }: { doc: Pick<DocumentItem, "status" | "error" | "chunk_count"> }) {
  return (
    <span
      data-testid="doc-status"
      title={doc.status === "failed" ? (doc.error ?? undefined) : doc.status === "ready" ? `${doc.chunk_count} chunks` : undefined}
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[doc.status]}`}
    >
      {(doc.status === "queued" || doc.status === "processing") && (
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-current" aria-hidden="true" />
      )}
      {STATUS_LABEL[doc.status]}
    </span>
  );
}

interface Props {
  /** API base for listing/downloading, e.g. /api/business/documents */
  basePath?: string;
  /** Owners upload and delete; receptionists only read. */
  canUpload?: boolean;
}

export function DocumentsPage({ basePath = "/api/business/documents", canUpload = true }: Props) {
  const [docs, setDocs] = useState<DocumentItem[] | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [toDelete, setToDelete] = useState<DocumentItem | null>(null);
  const [deleting, setDeleting] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const canDelete = canUpload;

  const reload = useCallback(async () => {
    try {
      setDocs(await apiFetch<DocumentItem[]>(basePath));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load documents");
    }
  }, [basePath]);

  useEffect(() => {
    void reload();
  }, [reload]);

  // Live ingestion status pushed over the WebSocket. Statuses only move forward, so a late event is ignored.
  useRealtimeEvent("document.status", (event) => {
    const next = event.status as DocumentItem["status"];
    setDocs((current) =>
      current?.map((d) =>
        d.id === event.document_id && STATUS_RANK[next] >= STATUS_RANK[d.status]
          ? {
              ...d,
              status: next,
              chunk_count: (event.chunk_count as number | undefined) ?? d.chunk_count,
              error: (event.error as string | null | undefined) ?? null,
            }
          : d,
      ) ?? current,
    );
  });

  // Status events missed while the socket was down are not replayed: re-fetch after a reconnect.
  useRealtimeEvent("connection.resumed", () => void reload());

  // Deleted elsewhere (another tab, or this one): drop the row without a reload.
  useRealtimeEvent("document.deleted", (event) => {
    setDocs((current) => current?.filter((d) => d.id !== event.document_id) ?? current);
  });

  async function confirmDelete() {
    if (!toDelete) return;
    const doc = toDelete;
    setError(null);
    setDeleting(true);
    try {
      await apiFetch(`${basePath}/${doc.id}`, { method: "DELETE" });
      setDocs((current) => current?.filter((d) => d.id !== doc.id) ?? current);
      setToDelete(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setDocs((current) => current?.filter((d) => d.id !== doc.id) ?? current); // already gone
        setToDelete(null);
      } else {
        setError(err instanceof ApiError ? err.message : "Delete failed");
      }
    } finally {
      setDeleting(false);
    }
  }

  async function upload(event: FormEvent) {
    event.preventDefault();
    if (!file) return;
    setError(null);
    setUploading(true);
    try {
      const form = new FormData();
      form.append("file", file);
      await apiFetch(basePath, { body: form });
      setFile(null);
      if (inputRef.current) inputRef.current.value = "";
      await reload();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Upload failed");
    } finally {
      setUploading(false);
    }
  }

  async function download(doc: DocumentItem) {
    setError(null);
    try {
      const { url } = await apiFetch<{ url: string }>(`${basePath}/${doc.id}/download`);
      const a = document.createElement("a");
      a.href = url;
      a.download = doc.filename;
      a.rel = "noopener";
      document.body.appendChild(a);
      a.click();
      a.remove();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Download failed");
    }
  }

  return (
    <div>
      <h1 className="text-2xl font-semibold">Knowledge base</h1>
      <p className="mt-1 text-sm text-slate-500">
        Documents here are indexed so the AI assistant and receptionists can answer callers&apos; questions.
      </p>

      {canUpload && (
        <form onSubmit={upload} className="card mt-5 flex flex-wrap items-center gap-3 p-4" aria-label="Upload document">
          <label htmlFor="doc-file" className="sr-only">
            Choose a document
          </label>
          <input
            ref={inputRef}
            id="doc-file"
            type="file"
            accept=".pdf,.docx,.txt,.md,.markdown"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            className="text-sm file:mr-3 file:rounded-lg file:border-0 file:bg-slate-100 file:px-3 file:py-2 file:text-sm file:font-medium hover:file:bg-slate-200"
          />
          <button type="submit" className="btn-primary" disabled={!file || uploading}>
            {uploading ? "Uploading…" : "Upload"}
          </button>
          <span className="text-xs text-slate-500">PDF, DOCX, TXT or Markdown · max 10 MB</span>
        </form>
      )}

      {error && (
        <p role="alert" className="mt-4 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">
          {error}
        </p>
      )}

      <div className="card mt-6 overflow-hidden">
        <table className="w-full text-left text-sm">
          <thead className="bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-4 py-3">Document</th>
              <th className="px-4 py-3">Size</th>
              <th className="px-4 py-3">Uploaded</th>
              <th className="px-4 py-3">Status</th>
              {canDelete && (
                <th className="px-4 py-3">
                  <span className="sr-only">Actions</span>
                </th>
              )}
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {docs === null ? (
              <tr>
                <td className="px-4 py-6 text-slate-500" colSpan={canDelete ? 5 : 4}>
                  Loading…
                </td>
              </tr>
            ) : docs.length === 0 ? (
              <tr>
                <td className="px-4 py-6 text-center text-slate-500" colSpan={canDelete ? 5 : 4}>
                  No documents uploaded yet.
                </td>
              </tr>
            ) : (
              docs.map((doc) => (
                <tr key={doc.id} data-testid={`doc-row-${doc.filename}`} className="hover:bg-slate-50">
                  <td className="px-4 py-3">
                    <button
                      type="button"
                      className="font-medium text-indigo-700 hover:underline"
                      onClick={() => void download(doc)}
                      title="Download"
                    >
                      {doc.filename}
                    </button>
                  </td>
                  <td className="px-4 py-3 text-slate-600">{formatBytes(doc.size_bytes)}</td>
                  <td className="px-4 py-3 text-slate-600">{new Date(doc.created_at).toLocaleString("en-GB")}</td>
                  <td className="px-4 py-3">
                    <DocumentStatusBadge doc={doc} />
                    {doc.status === "failed" && doc.error && <div className="mt-1 text-xs text-rose-600">{doc.error}</div>}
                  </td>
                  {canDelete && (
                    <td className="px-4 py-3 text-right">
                      <button
                        type="button"
                        className="text-sm font-medium text-rose-700 hover:underline"
                        onClick={() => setToDelete(doc)}
                        aria-label={`Delete ${doc.filename}`}
                      >
                        Delete
                      </button>
                    </td>
                  )}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      <ConfirmDialog
        open={toDelete !== null}
        title="Delete this document?"
        message={
          toDelete
            ? `"${toDelete.filename}" will be removed from the knowledge base. The AI assistant and receptionists will no longer find answers in it.`
            : undefined
        }
        confirmLabel={deleting ? "Deleting…" : "Delete"}
        cancelLabel="Keep"
        danger
        onConfirm={() => void confirmDelete()}
        onCancel={() => setToDelete(null)}
      />
    </div>
  );
}
