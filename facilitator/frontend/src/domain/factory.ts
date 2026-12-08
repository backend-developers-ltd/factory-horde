import type { FactoryState, Timestamp } from "../api/types";

const MS_PER_MINUTE = 60_000;

/** A narrow no-break space, the thin space that groups the digits of a block number. */
const THIN_SPACE = "\u202f";

const STATE_TEXTS: Record<FactoryState, string> = {
  in_use: "in use",
  no_interview: "no interview",
  preparing: "preparing",
  failed: "failed",
};

/** A miner hotkey shortened to its first 4 and last 3 characters: `5F3x…9aB`. */
export function shortHotkey(hotkey: string): string {
  return `${hotkey.slice(0, 4)}…${hotkey.slice(-3)}`;
}

/** An image reference shortened to its last path segment and the start of its digest: `fh-miner-pipeline@1a2b3c…`. */
export function shortImage(image: string): string {
  const at = image.lastIndexOf("@");
  const name = (at === -1 ? image : image.slice(0, at)).split("/").pop() ?? image;
  if (at === -1) {
    return name;
  }
  const digest = image.slice(at + 1);
  const hex = digest.slice(digest.indexOf(":") + 1);
  return `${name}@${hex.slice(0, 6)}…`;
}

/** An incentive share as a whole percentage: `0.05` becomes `5%`. */
export function formatIncentive(incentive: number): string {
  return `${Math.round(incentive * 100)}%`;
}

/** The state of a factory in words; empty for a factory the facilitator never asked about. */
export function factoryStateText(state: FactoryState | null): string {
  return state === null ? "" : STATE_TEXTS[state];
}

/** A block number with its digits grouped by thin spaces: `1 234 567`. */
export function formatBlock(block: number): string {
  return String(block).replace(/\B(?=(\d{3})+(?!\d))/g, THIN_SPACE);
}

/** How long ago a moment was, roughly: `just now`, `2 min ago`, `1 hour ago`, `3 hours ago`. */
export function formatAgo(timestamp: Timestamp, now: number): string {
  const minutes = Math.floor((now - Date.parse(timestamp)) / MS_PER_MINUTE);
  if (minutes < 1) {
    return "just now";
  }
  if (minutes < 60) {
    return `${minutes} min ago`;
  }
  const hours = Math.floor(minutes / 60);
  return `${hours} ${hours === 1 ? "hour" : "hours"} ago`;
}
