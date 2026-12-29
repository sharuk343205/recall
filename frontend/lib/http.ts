/** The one place that talks to the API: base URL, API key, errors. */

/**
 * On this computer the API has its own port. Opened from anywhere else (the private phone
 * link), the same address serves both, so nothing has to be rebuilt when the address changes.
 */
function findApi(): string {
  if (process.env.NEXT_PUBLIC_API_URL) return process.env.NEXT_PUBLIC_API_URL;
  if (typeof window === "undefined" || ["localhost", "127.0.0.1"].includes(window.location.hostname)) {
    return "http://localhost:8000";
  }
  return window.location.origin;
}

export const API_BASE = findApi();

const KEY_STORAGE = "recall-api-key";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** The API key is kept in this browser only. Empty when the server needs none. */
export function getApiKey(): string {
  return typeof window === "undefined" ? "" : localStorage.getItem(KEY_STORAGE) ?? "";
}

export function setApiKey(key: string): void {
  if (key.trim()) localStorage.setItem(KEY_STORAGE, key.trim());
  else localStorage.removeItem(KEY_STORAGE);
}

/**
 * Browsers cannot set headers on a WebSocket, so the key travels as a subprotocol
 * (base64url, because subprotocols allow few characters).
 */
export function socketProtocols(): string[] {
  const key = getApiKey();
  if (!key) return ["recall"];
  const bytes = Array.from(new TextEncoder().encode(key), (b) => String.fromCharCode(b)).join("");
  const encoded = btoa(bytes).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  return ["recall", `key.${encoded}`];
}

async function errorMessage(res: Response): Promise<string> {
  if (!res.headers.get("content-type")?.includes("application/json")) {
    return `Server error (${res.status}). Please check that the backend is running.`;
  }
  const body = await res.json().catch(() => null);
  const detail = body?.detail ?? body?.message;
  // Validation errors arrive as a list of { msg, loc }.
  if (Array.isArray(detail)) return detail.map((d) => d.msg).join(". ");
  return typeof detail === "string" ? detail : `Request failed with status ${res.status}`;
}

/** fetch() with the API key added. Throws ApiError with a readable message. */
export async function apiFetch(path: string, options: RequestInit = {}): Promise<Response> {
  const headers = new Headers(options.headers);
  const key = getApiKey();
  if (key) headers.set("Authorization", `Bearer ${key}`);
  if (typeof options.body === "string") headers.set("Content-Type", "application/json");

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, { ...options, headers });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new Error("Can't reach the server. Check that the backend is running.");
  }
  if (!res.ok) throw new ApiError(res.status, await errorMessage(res));
  return res;
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  return (await apiFetch(path, options)).json();
}
