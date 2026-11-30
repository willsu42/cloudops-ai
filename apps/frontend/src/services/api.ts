// Typed client for the CloudOps AI API. Requests use relative URLs; in
// development Vite proxies them to the backend (see vite.config.ts).

export type CheckState = "ok" | "unavailable" | "missing" | "skipped";

export interface ReadyResponse {
  status: "ready" | "unavailable";
  checks: Record<string, CheckState>;
}

export type Readiness =
  | { kind: "ready"; checks: Record<string, CheckState> }
  | { kind: "unavailable"; checks: Record<string, CheckState> }
  | { kind: "network-error"; message: string };

function isReadyResponse(value: unknown): value is ReadyResponse {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return (
    (v.status === "ready" || v.status === "unavailable") &&
    typeof v.checks === "object" &&
    v.checks !== null
  );
}

/**
 * Fetch /health/ready. 200 and 503 are both valid API answers ("ready" and
 * "unavailable"). Anything else, including a failed request or an error from
 * the dev proxy when the API is down, means the API itself was not reached.
 */
export async function fetchReadiness(signal?: AbortSignal): Promise<Readiness> {
  let response: Response;
  try {
    response = await fetch("/health/ready", { signal, headers: { Accept: "application/json" } });
  } catch (error) {
    if (signal?.aborted) throw error;
    return { kind: "network-error", message: "Could not reach the API." };
  }
  if (response.status !== 200 && response.status !== 503) {
    return { kind: "network-error", message: `The API did not respond (HTTP ${response.status}).` };
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    return { kind: "network-error", message: "The API returned an unexpected response." };
  }
  if (!isReadyResponse(body)) {
    return { kind: "network-error", message: "The API returned an unexpected response." };
  }
  return body.status === "ready" && response.status === 200
    ? { kind: "ready", checks: body.checks }
    : { kind: "unavailable", checks: body.checks };
}

// ---------------------------------------------------------------------------
// Ask and sources (ADR 005). Shapes mirror app/api/ask.py and app/api/sources.py.

export interface Citation {
  chunk_id: string;
  label: string;
  source_key: string;
  title: string;
  heading_path: string[];
  start_line: number;
  end_line: number;
}

export interface Claim {
  text: string;
  citations: Citation[];
}

export interface Retrieved {
  chunk_id: string;
  label: string;
  source_key: string;
  title: string;
  service: string | null;
  heading_path: string[];
  start_line: number;
  end_line: number;
  score: number;
}

export interface AskResponse {
  abstained: boolean;
  summary: string;
  claims: Claim[];
  limitations: string[];
  retrieved: Retrieved[];
  llm_model: string | null;
  embedding_model: string;
}

export interface SourceChunk {
  chunk_id: string;
  heading_path: string[];
  start_line: number;
  end_line: number;
  text: string;
  chunker_version: string;
  embedding_model: string;
  document: {
    source_key: string;
    title: string;
    kind: string;
    service: string | null;
    source_url: string;
  };
  version: {
    source_repository: string;
    source_revision: string;
    source_file_url: string;
    content_sha256: string;
    retrieved_on: string;
    license: string;
    attribution: string;
  };
}

export type Result<T> = { ok: true; value: T } | { ok: false; message: string };

const UNEXPECTED = "The API returned an unexpected response.";

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

function isAskResponse(value: unknown): value is AskResponse {
  return (
    isObject(value) &&
    typeof value.abstained === "boolean" &&
    typeof value.summary === "string" &&
    Array.isArray(value.claims) &&
    value.claims.every(
      (c) => isObject(c) && typeof c.text === "string" && Array.isArray(c.citations),
    ) &&
    Array.isArray(value.limitations) &&
    Array.isArray(value.retrieved)
  );
}

function isSourceChunk(value: unknown): value is SourceChunk {
  return (
    isObject(value) &&
    typeof value.text === "string" &&
    Array.isArray(value.heading_path) &&
    typeof value.start_line === "number" &&
    typeof value.end_line === "number" &&
    isObject(value.document) &&
    isObject(value.version)
  );
}

/** The API's own `detail`, only when it is a short plain string (400/404/502/503 bodies). */
async function readDetail(response: Response): Promise<string | null> {
  try {
    const body: unknown = await response.json();
    if (isObject(body) && typeof body.detail === "string" && body.detail.length <= 200) {
      return body.detail;
    }
  } catch {
    // Not JSON (e.g. a dev proxy error page).
  }
  return null;
}

function askErrorMessage(status: number, detail: string | null): string {
  switch (status) {
    case 400:
      return detail ? `The question was rejected: ${detail}.` : "The question was rejected.";
    case 422:
      return "The question must be between 1 and 1000 characters.";
    case 502:
      return "Answer generation failed. Try again later.";
    case 503:
      return detail === "index not ready"
        ? "The document index is not ready. Run ingestion first."
        : "The database is unavailable.";
    default:
      return `The API did not respond (HTTP ${status}).`;
  }
}

async function requestJson<T>(
  input: string,
  init: RequestInit,
  guard: (value: unknown) => value is T,
  errorMessage: (status: number, detail: string | null) => string,
): Promise<Result<T>> {
  let response: Response;
  try {
    response = await fetch(input, init);
  } catch (error) {
    if (init.signal?.aborted) throw error;
    return { ok: false, message: "Could not reach the API." };
  }
  if (!response.ok) {
    return { ok: false, message: errorMessage(response.status, await readDetail(response)) };
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    return { ok: false, message: UNEXPECTED };
  }
  return guard(body) ? { ok: true, value: body } : { ok: false, message: UNEXPECTED };
}

export function ask(
  question: string,
  options: { services?: string[]; signal?: AbortSignal } = {},
): Promise<Result<AskResponse>> {
  const payload: { question: string; services?: string[] } = { question };
  if (options.services && options.services.length > 0) payload.services = options.services;
  return requestJson(
    "/api/ask",
    {
      method: "POST",
      signal: options.signal,
      headers: { Accept: "application/json", "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    },
    isAskResponse,
    askErrorMessage,
  );
}

export function fetchSource(chunkId: string, signal?: AbortSignal): Promise<Result<SourceChunk>> {
  return requestJson(
    `/api/sources/${encodeURIComponent(chunkId)}`,
    { signal, headers: { Accept: "application/json" } },
    isSourceChunk,
    (status) =>
      status === 404
        ? "This source is no longer available (it may have been re-indexed)."
        : status === 503
          ? "The database is unavailable."
          : `The API did not respond (HTTP ${status}).`,
  );
}
