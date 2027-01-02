import { memo, useRef, useState, type FormEvent } from "react";
import { Link, useOutletContext, useParams } from "react-router";

import {
  useDeleteUpload,
  useDocumentAnalysis,
  useDocumentTitle,
  useReindexUploads,
  useUploadFile,
  useUploads,
  useUploadSearch,
} from "../api/hooks";
import type { Me, Role, UploadInfo } from "../api/types";
import { DocumentAnalysisPanel } from "../components/DocumentAnalysisPanel";
import { Card, EmptyState, ErrorBanner, Spinner } from "../components/ui";
import { formatDateTime } from "../format";

const formatSize = (bytes: number) =>
  bytes >= 1_000_000 ? `${(bytes / 1_000_000).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1000))} KB`;

/** Isolated search state so typing never re-renders the uploads table. */
function SearchCard({ workspaceId }: { workspaceId: string }) {
  const [query, setQuery] = useState("");
  const [submitted, setSubmitted] = useState("");
  const search = useUploadSearch(workspaceId, submitted);

  return (
    <Card title="Search documents">
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          setSubmitted(query.trim());
        }}
      >
        <input
          aria-label="Search documents"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="encryption key rotation"
        />
        <button type="submit" className="btn btn-secondary">
          Search
        </button>
      </form>
      {search.isFetching && <Spinner label="Searching…" />}
      {search.data && search.data.length === 0 && <p className="muted">No matching passages.</p>}
      {search.data && search.data.length > 0 && (
        <ul className="evidence-list">
          {search.data.map((hit) => (
            <li key={`${hit.upload_id}-${hit.locator}`}>
              <p className="small muted">
                {hit.filename} · {hit.locator}
              </p>
              <blockquote>{hit.text}</blockquote>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

const UploadsTable = memo(function UploadsTable({
  uploads,
  workspaceId,
  role,
  userId,
  deletePending,
  onAnalyze,
  onDelete,
}: {
  uploads: UploadInfo[];
  workspaceId: string;
  role: Role | undefined;
  userId: string;
  deletePending: boolean;
  onAnalyze: (uploadId: string) => void;
  onDelete: (uploadId: string) => void;
}) {
  return (
    <div className="table-wrap">
      <table className="table">
        <caption className="visually-hidden">Workspace documents</caption>
        <thead>
          <tr>
            <th scope="col">Document</th>
            <th scope="col" className="hide-narrow">
              Size
            </th>
            <th scope="col" className="hide-narrow">
              Passages
            </th>
            <th scope="col" className="hide-narrow">
              Uploaded
            </th>
            <th scope="col">
              <span className="visually-hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {uploads.map((u) => (
            <tr key={u.id}>
              <td>
                <strong>{u.title ?? u.filename}</strong>
                <div className="small muted">
                  {u.filename}
                  {u.pages ? ` · ${u.pages} page(s)` : ""}
                </div>
              </td>
              <td className="nowrap hide-narrow">{formatSize(u.size_bytes)}</td>
              <td className="hide-narrow">{u.chunks}</td>
              <td className="hide-narrow">
                <div>{u.uploaded_by}</div>
                <div className="small muted nowrap">{formatDateTime(u.created_at)}</div>
              </td>
              <td className="cell-actions">
                <button
                  type="button"
                  className="btn btn-secondary"
                  onClick={() => onAnalyze(u.id)}
                  aria-label={`Analyze ${u.filename} for AI and plagiarism`}
                >
                  Analyze
                </button>
                <Link
                  className="btn btn-ghost"
                  to={`/w/${workspaceId}/style?upload=${u.id}`}
                  aria-label={`Open ${u.filename} in the style studio`}
                >
                  Style
                </Link>
                {(role === "admin" || u.uploaded_by_id === userId) && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={deletePending}
                    onClick={() => onDelete(u.id)}
                    aria-label={`Delete ${u.filename}`}
                  >
                    Delete
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
});

export function UploadsPage() {
  useDocumentTitle("Documents");
  const { workspaceId = "" } = useParams();
  const me = useOutletContext<Me>();
  const role = me.memberships.find((m) => m.workspace_id === workspaceId)?.role;
  const uploads = useUploads(workspaceId);
  const uploadFile = useUploadFile(workspaceId);
  const deleteUpload = useDeleteUpload(workspaceId);
  const reindex = useReindexUploads(workspaceId);
  const fileInput = useRef<HTMLInputElement>(null);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const analysis = useDocumentAnalysis(workspaceId, selectedId);
  const canUpload = role === "analyst" || role === "admin";

  function onUpload(event: FormEvent) {
    event.preventDefault();
    const file = fileInput.current?.files?.[0];
    if (!file) return;
    uploadFile.mutate(file, {
      onSuccess: (created) => {
        if (fileInput.current) fileInput.current.value = "";
        setSelectedId(created.id);
      },
    });
  }

  return (
    <div className="stack">
      <div className="page-header">
        <div>
          <h1>Documents</h1>
          <p className="muted">
            Permitted documents researchers may search when a brief allows uploaded documents. Text-based PDF, .txt and
            .md only; scanned or encrypted PDFs are rejected.
          </p>
        </div>
      </div>

      <div className="docs-tools">
        {canUpload && (
          <Card title="Upload a document">
            <form className="row wrap" onSubmit={onUpload}>
              <input
                ref={fileInput}
                type="file"
                accept=".pdf,.txt,.md,application/pdf,text/plain"
                aria-label="Document file"
              />
              <button type="submit" className="btn btn-primary" disabled={uploadFile.isPending}>
                {uploadFile.isPending ? "Uploading…" : "Upload"}
              </button>
            </form>
            {uploadFile.isError && <ErrorBanner error={uploadFile.error} title="Upload rejected" />}
            {uploadFile.isSuccess && (
              <p className="small muted" role="status">
                Indexed {uploadFile.data.filename}: {uploadFile.data.chunks} searchable passage(s). Running AI &amp;
                plagiarism analysis below.
              </p>
            )}
          </Card>
        )}

        <SearchCard workspaceId={workspaceId} />
      </div>

      {selectedId && analysis.isPending && (
        <Card title="AI & plagiarism report">
          <Spinner label="Running ML AI-signal & plagiarism analysis…" />
        </Card>
      )}
      {selectedId && analysis.isError && (
        <ErrorBanner error={analysis.error} title="Could not analyze document" />
      )}
      {selectedId && analysis.data && (
        <DocumentAnalysisPanel
          analysis={analysis.data}
          workspaceId={workspaceId}
          onClose={() => setSelectedId(null)}
        />
      )}

      <Card
        title="Workspace documents"
        actions={
          canUpload && uploads.data && uploads.data.length > 0 ? (
            <button
              type="button"
              className="btn btn-secondary"
              disabled={reindex.isPending}
              onClick={() => reindex.mutate()}
              title="Rebuild passages so none ends mid-sentence (documents uploaded before this version)"
            >
              {reindex.isPending ? "Re-indexing…" : "Re-index documents"}
            </button>
          ) : undefined
        }
      >
        {reindex.data && (
          <p className="small muted" role="status" data-testid="reindex-status">
            Re-indexed {reindex.data.documents} document(s): {reindex.data.passages_before} passages became{" "}
            {reindex.data.passages_after}, each ending on a sentence or line.
          </p>
        )}
        {uploads.isPending && <Spinner />}
        {uploads.isError && <ErrorBanner error={uploads.error} title="Could not load documents" />}
        {uploads.data?.length === 0 && <EmptyState title="No documents yet" />}
        {uploads.data && uploads.data.length > 0 && (
          <UploadsTable
            uploads={uploads.data}
            workspaceId={workspaceId}
            role={role}
            userId={me.user_id}
            deletePending={deleteUpload.isPending}
            onAnalyze={setSelectedId}
            onDelete={(id) => {
              if (selectedId === id) setSelectedId(null);
              deleteUpload.mutate(id);
            }}
          />
        )}
      </Card>
    </div>
  );
}
