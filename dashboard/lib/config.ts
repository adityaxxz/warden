// Public configuration only: nothing here is a secret (D-35: the browser talks to the API with the
// session cookie; no tokens or keys ever reach client code).

export const SITE_URL = "https://warden.adra.pw";
export const PUBLIC_API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
export const SIGN_IN_URL = `${PUBLIC_API_URL}/auth/github/login`;
export const APP_SLUG = process.env.NEXT_PUBLIC_GITHUB_APP_SLUG ?? "warden-adra";
export const INSTALL_URL = `https://github.com/apps/${APP_SLUG}/installations/new`;
export const SESSION_COOKIE = "warden_session";
