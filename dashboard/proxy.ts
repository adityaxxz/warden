import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE } from "./lib/config";

const API_URL = process.env.API_URL ?? "http://localhost:8000";

// App pages, an optimistic check only: no session cookie means signed out, so go to the landing
// page. Whether a cookie names a live session is decided by the API (`GET /me`) in each page.
//
// The landing page: someone who is signed in goes straight to their jobs. Here the API is asked
// first. The cookie alone is not enough: the jobs page sends an ended session back to the landing
// page, and the two would redirect to each other for ever.
export async function proxy(request: NextRequest) {
  const session = request.cookies.get(SESSION_COOKIE)?.value;
  if (request.nextUrl.pathname !== "/") {
    return session ? NextResponse.next() : NextResponse.redirect(new URL("/", request.url));
  }
  if (session && (await isLive(session))) {
    return NextResponse.redirect(new URL("/jobs", request.url));
  }
  return NextResponse.next();
}

/** When the API is slow or down, the landing page simply shows. */
async function isLive(session: string): Promise<boolean> {
  try {
    const me = await fetch(`${API_URL}/me`, {
      headers: { cookie: `${SESSION_COOKIE}=${session}` },
      cache: "no-store",
      signal: AbortSignal.timeout(2_500),
    });
    return me.ok;
  } catch {
    return false;
  }
}

export const config = {
  matcher: ["/", "/connect", "/repos/:path*", "/jobs/:path*", "/settings/:path*"],
};
