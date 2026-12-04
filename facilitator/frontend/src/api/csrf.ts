const CSRF_COOKIE = "csrftoken";

/** Reads Django's CSRF token from the cookie that `GET catalog/` and the page itself set. */
export function readCsrfToken(cookieHeader: string = document.cookie): string | null {
  for (const cookie of cookieHeader.split(";")) {
    const [name, ...value] = cookie.trim().split("=");
    if (name === CSRF_COOKIE) {
      return decodeURIComponent(value.join("="));
    }
  }
  return null;
}
