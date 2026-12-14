import type { PrivateToken, ShareToken } from "../api/types";

/** The public page of a build, which anyone holding the link can open. */
export function shareLinkUrl(shareToken: ShareToken, origin: string = window.location.origin): string {
  return `${origin}/b/${shareToken}`;
}

/** The owner's way back to the project: opening it makes the browser the project's owner. */
export function privateLinkUrl(privateToken: PrivateToken, origin: string = window.location.origin): string {
  return `${origin}/p/${privateToken}`;
}
