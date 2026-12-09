import { PUBLIC_API_URL } from "./config";

// Browser calls go straight to the API with the session cookie. The browser sets Origin itself,
// which the API checks on every change (CSRF guard); CORS allows only the dashboard's origin.

export type SendResult<T> = { ok: boolean; status: number; data: T | null; detail: string };

export async function apiFetch<T>(
  path: string,
  init: { method?: string; body?: unknown } = {},
): Promise<SendResult<T>> {
  let res: Response;
  try {
    res = await fetch(`${PUBLIC_API_URL}${path}`, {
      method: init.method ?? "GET",
      credentials: "include",
      headers: init.body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
    });
  } catch {
    return { ok: false, status: 0, data: null, detail: "Warden's API is unreachable. Try again shortly." };
  }
  const body: unknown = res.status === 204 ? null : await res.json().catch(() => null);
  const detail =
    body && typeof body === "object" && "detail" in body ? String(body.detail) : res.statusText;
  return { ok: res.ok, status: res.status, data: res.ok ? (body as T) : null, detail };
}
