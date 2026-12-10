const API_BASE = (import.meta.env.VITE_API_BASE_URL ?? import.meta.env.VITE_API_URL ?? "http://127.0.0.1:8010").replace(/\/$/, "");
export { API_BASE };

const API_REQUEST_TIMEOUT_MS = 15_000;

export type ApiCacheClass = "public" | "private" | "mutation";

export type ApiRequestOptions = RequestInit & { timeoutMs?: number; cacheClass?: ApiCacheClass };

let unauthorizedHandler: (() => void) | null = null;
let authTokenProvider: (() => Promise<string | null>) | null = null;
let authRefreshProvider: (() => Promise<string | null>) | null = null;
let activeApiRequests = 0;
const apiLoadingListeners = new Set<() => void>();

function notifyApiLoadingListeners() { apiLoadingListeners.forEach((listener) => listener()); }
function beginApiRequest() { activeApiRequests += 1; notifyApiLoadingListeners(); }
function endApiRequest() { activeApiRequests = Math.max(0, activeApiRequests - 1); notifyApiLoadingListeners(); }

export function subscribeToApiLoading(listener: () => void) {
  apiLoadingListeners.add(listener);
  return () => apiLoadingListeners.delete(listener);
}

export function isApiLoading() { return activeApiRequests > 0; }

export async function trackApiRequest<T>(request: () => Promise<T>): Promise<T> {
  beginApiRequest();
  try { return await request(); } finally { endApiRequest(); }
}

export class ApiError extends Error {
  readonly status: number;
  readonly requestId: string | null;
  readonly isCsrfError = false;

  constructor(status: number, message: string, requestId: string | null = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.requestId = requestId;
  }
}

export function setUnauthorizedHandler(handler: (() => void) | null): void { unauthorizedHandler = handler; }
export function setAuthTokenProvider(provider: (() => Promise<string | null>) | null): void { authTokenProvider = provider; }
export function setAuthRefreshProvider(provider: (() => Promise<string | null>) | null): void { authRefreshProvider = provider; }
// Kept as a compatibility export for the V1 confirmation page. V2 authenticates
// with Cognito bearer tokens and does not use the legacy CSRF cookie contract.
export async function resolveCsrfToken(): Promise<null> { return null; }

async function readResponseBody(response: Response): Promise<unknown> {
  if (response.status === 204) return null;
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) {
    try { return await response.json(); } catch { return null; }
  }
  return response.text();
}

function errorMessage(body: unknown, fallback: string): string {
  if (typeof body !== "object" || body === null) return fallback;
  const candidate = body as { message?: unknown; detail?: unknown; code?: unknown };
  if (typeof candidate.message === "string" && candidate.message.trim()) return candidate.message;
  if (typeof candidate.detail === "string" && candidate.detail.trim()) return candidate.detail;
  if (typeof candidate.detail === "object" && candidate.detail !== null) {
    const structured = candidate.detail as { message?: unknown; reason?: unknown };
    if (typeof structured.message === "string" && structured.message.trim()) {
      return typeof structured.reason === "string" && structured.reason.trim()
        ? `${structured.message} (${structured.reason})`
        : structured.message;
    }
  }
  if (Array.isArray(candidate.detail)) {
    const messages = candidate.detail.map((item) => {
      if (typeof item !== "object" || item === null) return String(item);
      return String((item as { msg?: unknown }).msg ?? "Invalid value");
    });
    if (messages.length > 0) return messages.join("; ");
  }
  if (typeof candidate.code === "string" && candidate.code.trim()) return candidate.code;
  return fallback;
}

async function executeRequest(path: string, options: RequestInit, cacheClass: ApiCacheClass = "private"): Promise<Response> {
  const method = (options.method ?? "GET").toUpperCase();
  const headers = new Headers(options.headers);
  const isFormData = options.body instanceof FormData;
  if (options.body && !isFormData && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (!headers.has("X-Request-ID")) headers.set("X-Request-ID", crypto.randomUUID());
  // A public projection must not vary by a bearer token. Private and mutation
  // requests stay no-store even when a caller forgets to set a cache class.
  if (cacheClass !== "public" && authTokenProvider && !headers.has("Authorization")) {
    const token = await authTokenProvider();
    if (token) headers.set("Authorization", `Bearer ${token}`);
  }
  return fetch(`${API_BASE}${path}`, {
    ...options,
    cache: cacheClass === "public" ? "default" : "no-store",
    credentials: "omit",
    headers,
    method,
  });
}

export async function apiRequest<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  const { timeoutMs: timeoutOverride, cacheClass = "private", ...requestOptions } = options;
  const hasExplicitAuthorization = new Headers(requestOptions.headers).has("Authorization");
  const requestController = new AbortController();
  const externalSignal = options.signal;
  const forwardAbort = () => requestController.abort();
  if (externalSignal) {
    if (externalSignal.aborted) requestController.abort();
    else externalSignal.addEventListener("abort", forwardAbort, { once: true });
  }
  const timeoutId = setTimeout(() => requestController.abort(), timeoutOverride ?? API_REQUEST_TIMEOUT_MS);
  beginApiRequest();
  try {
    let response = await executeRequest(path, { ...requestOptions, signal: requestController.signal }, cacheClass);
    let body = await readResponseBody(response);
    // Cognito tokens are short-lived. If a request races token expiry,
    // refresh the session once and replay the request before treating the
    // response as a logged-out session. JSON/FormData requests are replayable;
    // callers that provide their own Authorization header remain untouched.
    if (response.status === 401 && !hasExplicitAuthorization && authRefreshProvider) {
      const refreshedToken = await authRefreshProvider();
      if (refreshedToken) {
        response = await executeRequest(path, { ...requestOptions, signal: requestController.signal }, cacheClass);
        body = await readResponseBody(response);
      }
    }
    if (response.status === 401) unauthorizedHandler?.();
    if (!response.ok) {
      const requestId = response.headers.get("X-Request-ID");
      const detail = errorMessage(body, `Request failed (${response.status})`);
      const message = response.status >= 500
        ? `Something went wrong on our side. Please try again shortly.${requestId ? ` Reference: ${requestId}` : ""}`
        : response.status === 429 ? "Too many requests. Please wait a moment and try again." : detail;
      throw new ApiError(response.status, message, requestId);
    }
    return body as T;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (error instanceof DOMException && error.name === "AbortError") throw new ApiError(408, "The request timed out. Please try again.");
    throw error;
  } finally {
    clearTimeout(timeoutId);
    externalSignal?.removeEventListener("abort", forwardAbort);
    endApiRequest();
  }
}

export async function uploadFile<T>(path: string, file: File, fieldName = "file"): Promise<T> {
  const formData = new FormData();
  formData.append(fieldName, file);
  try { return await apiRequest<T>(path, { method: "POST", body: formData }); }
  catch (error) {
    if (error instanceof ApiError) throw new ApiError(error.status, `Upload failed: ${error.message}${error.requestId ? ` (request ${error.requestId})` : ""}`, error.requestId);
    throw new Error(`Upload failed: ${error instanceof Error ? error.message : "Unknown upload error"}`);
  }
}

export async function downloadApiFile(path: string, fallbackFilename: string): Promise<void> {
  beginApiRequest();
  try {
    const response = await executeRequest(path, { method: "GET" });
    if (response.status === 401) unauthorizedHandler?.();
    if (!response.ok) {
      const body = await readResponseBody(response);
      throw new ApiError(response.status, errorMessage(body, `Download failed (${response.status})`), response.headers.get("X-Request-ID"));
    }
    const disposition = response.headers.get("content-disposition") ?? "";
    const filename = disposition.match(/filename="?([^";]+)"?/i)?.[1] ?? fallbackFilename;
    const href = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = href; link.download = filename; document.body.appendChild(link); link.click(); link.remove();
    URL.revokeObjectURL(href);
  } finally { endApiRequest(); }
}

/** Download a participant-owned V2 ticket through its short-lived S3 URL. */
export async function downloadPrivateTicket(registrationId: string, fallbackFilename: string): Promise<void> {
  const access = await apiRequest<{ downloadUrl?: string }>(`/registrations/${encodeURIComponent(registrationId)}/ticket`);
  if (!access.downloadUrl) throw new Error("The ticket is still being prepared. Please try again shortly.");
  const link = document.createElement("a");
  link.href = access.downloadUrl;
  link.download = fallbackFilename;
  link.target = "_blank";
  link.rel = "noreferrer";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

/** Download a guest V2 ticket using its confirmation credential. */
export async function downloadGuestTicket(registrationId: string, confirmationToken: string, fallbackFilename: string): Promise<void> {
  const access = await apiRequest<{ downloadUrl?: string }>(`/guest/registrations/${encodeURIComponent(registrationId)}/ticket`, {
    method: "POST",
    body: JSON.stringify({ confirmationToken }),
  });
  if (!access.downloadUrl) throw new Error("The ticket is still being prepared. Please try again shortly.");
  const link = document.createElement("a");
  link.href = access.downloadUrl;
  link.download = fallbackFilename;
  link.target = "_blank";
  link.rel = "noreferrer";
  document.body.appendChild(link);
  link.click();
  link.remove();
}
