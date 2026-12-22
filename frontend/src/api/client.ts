// Same-origin JSON client. Cookies carry the session; unsafe methods send the CSRF token.

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly requestId: string | null;
  readonly details: unknown;

  constructor(status: number, code: string, message: string, requestId: string | null, details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

let csrfToken: string | null = null;

export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

type RequestOptions = {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  form?: FormData;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  /** Give up after this long, so a hung or sleeping server never leaves a spinner forever. */
  timeoutMs?: number;
};

/** Ordinary API calls; calls that wait on a model or an upload pass a longer timeout. */
export const DEFAULT_TIMEOUT_MS = 30_000;
export const SLOW_TIMEOUT_MS = 150_000;

const GATEWAY_STATUSES = new Set([502, 503, 504]);

function timeoutError(): ApiError {
  return new ApiError(0, "timeout", "The server took too long to answer. Check your connection and try again.", null);
}

function unavailableError(status: number, requestId: string | null): ApiError {
  return new ApiError(
    status,
    "server_unavailable",
    "The service is starting up or temporarily unavailable. Try again in a minute.",
    requestId,
  );
}

export async function api<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json", ...options.headers };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (method !== "GET" && csrfToken) {
    headers["X-CSRF-Token"] = csrfToken;
  }
  const timeout = AbortSignal.timeout(options.timeoutMs ?? (options.form ? SLOW_TIMEOUT_MS : DEFAULT_TIMEOUT_MS));
  const signal = options.signal ? AbortSignal.any([options.signal, timeout]) : timeout;

  let response: Response;
  let text: string;
  try {
    response = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      // FormData sets its own multipart Content-Type with the boundary.
      body: options.form ?? (options.body === undefined ? undefined : JSON.stringify(options.body)),
      signal,
    });
    text = response.status === 204 ? "" : await response.text();
  } catch (error) {
    if (timeout.aborted && !options.signal?.aborted) {
      throw timeoutError();
    }
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    throw new ApiError(0, "network_error", "Could not reach the server.", null);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      // A platform proxy's HTML page (a sleeping or restarting service) rather than the API.
      if (GATEWAY_STATUSES.has(response.status)) {
        throw unavailableError(response.status, response.headers.get("x-request-id"));
      }
      throw new ApiError(response.status, "invalid_response", "The server returned an invalid response.", null);
    }
  }
  if (!response.ok) {
    const error = (data as { error?: { code?: string; message?: string; request_id?: string; details?: unknown } })
      ?.error;
    if (!error && GATEWAY_STATUSES.has(response.status)) {
      throw unavailableError(response.status, response.headers.get("x-request-id"));
    }
    throw new ApiError(
      response.status,
      error?.code ?? "http_error",
      error?.message ?? `Request failed (HTTP ${response.status}).`,
      error?.request_id ?? response.headers.get("x-request-id"),
      error?.details,
    );
  }
  return data as T;
}

export function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

export type Download = { blob: Blob; filename: string; kind: string | null; sha256: string | null };

/** POST that returns a file (CSRF-protected because the server records the export). */
export async function download(path: string): Promise<Download> {
  const headers: Record<string, string> = { Accept: "text/markdown, application/json" };
  if (csrfToken) headers["X-CSRF-Token"] = csrfToken;
  let response: Response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers,
      credentials: "same-origin",
      signal: AbortSignal.timeout(DEFAULT_TIMEOUT_MS),
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "TimeoutError") throw timeoutError();
    throw new ApiError(0, "network_error", "Could not reach the server.", null);
  }
  if (!response.ok) {
    let error: { code?: string; message?: string; request_id?: string } | undefined;
    try {
      error = ((await response.json()) as { error?: typeof error }).error;
    } catch {
      error = undefined;
    }
    throw new ApiError(
      response.status,
      error?.code ?? "http_error",
      error?.message ?? `Download failed (HTTP ${response.status}).`,
      error?.request_id ?? response.headers.get("x-request-id"),
    );
  }
  const disposition = response.headers.get("content-disposition") ?? "";
  const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? "report.md";
  return {
    blob: await response.blob(),
    filename,
    kind: response.headers.get("x-export-kind"),
    sha256: response.headers.get("x-content-sha256"),
  };
}

/** Hand a blob to the browser as a file download. */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
