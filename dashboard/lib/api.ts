import "server-only";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { SESSION_COOKIE } from "./config";
import type { Me } from "./types";

// Server-side reads: forward the signed-in user's session cookie to the API (D-35). The API decides
// what this account may see; the dashboard never holds tokens or keys.
const API_URL = process.env.API_URL ?? "http://localhost:8000";

export class ApiUnreachable extends Error {}

export type ApiResult<T> = { status: number; data: T | null; detail: string | null };

export async function apiGet<T>(path: string): Promise<ApiResult<T>> {
  const session = (await cookies()).get(SESSION_COOKIE)?.value;
  let res: Response;
  try {
    res = await fetch(`${API_URL}${path}`, {
      headers: session ? { cookie: `${SESSION_COOKIE}=${session}` } : {},
      cache: "no-store",
    });
  } catch {
    throw new ApiUnreachable(`Warden's API at ${API_URL} is unreachable`);
  }
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const detail =
      body && typeof body === "object" && "detail" in body ? String(body.detail) : res.statusText;
    return { status: res.status, data: null, detail };
  }
  return { status: res.status, data: body as T, detail: null };
}

/** The signed-in account, or a redirect: to the landing page when signed out, and to /connect
 * when the app is not installed anywhere yet (unless `allowNoInstall`). */
export async function requireAccount(opts: { allowNoInstall?: boolean } = {}): Promise<Me> {
  const me = await apiGet<Me>("/me");
  if (me.status === 401 || !me.data) redirect("/");
  if (!opts.allowNoInstall && me.data.installations === 0) redirect("/connect");
  return me.data;
}
