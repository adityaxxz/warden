import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE } from "./lib/config";

// Optimistic check only: no session cookie means signed out, so go to the landing page. Whether a
// cookie names a live session is decided by the API (`GET /me`) in each page.
export function proxy(request: NextRequest) {
  if (!request.cookies.get(SESSION_COOKIE)) {
    return NextResponse.redirect(new URL("/", request.url));
  }
  return NextResponse.next();
}

export const config = {
  matcher: ["/connect", "/repos/:path*", "/jobs/:path*", "/settings/:path*"],
};
