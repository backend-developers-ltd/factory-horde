import type { PrivateToken, ShareToken } from "../api/types";

/** The public page of a build, which anyone holding the link can open. */
export function shareLinkUrl(shareToken: ShareToken, origin: string = window.location.origin): string {
  return `${origin}/b/${shareToken}`;
}

export function privateLinkUrl(privateToken: PrivateToken, origin: string = window.location.origin): string {
  return `${origin}/p/${privateToken}`;
}
