import type { Timestamp } from "../api/types";

const MS_PER_MINUTE = 60_000;

const clockFormat = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

/** The local time of day as `HH:MM`. */
export function formatClockTime(timestamp: Timestamp): string {
  return clockFormat.format(new Date(timestamp));
}

/** Whole minutes between two timestamps, at least one. */
export function minutesBetween(start: Timestamp, end: Timestamp): number {
  const minutes = Math.round((Date.parse(end) - Date.parse(start)) / MS_PER_MINUTE);
  return Math.max(1, minutes);
}

/** A duration in words: `37 minutes`, `1 hour`, `2 hours 5 minutes`. */
export function formatMinutes(totalMinutes: number): string {
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours === 0) {
    return countOf(minutes, "minute");
  }
  return minutes === 0 ? countOf(hours, "hour") : `${countOf(hours, "hour")} ${countOf(minutes, "minute")}`;
}

function countOf(count: number, unit: string): string {
  return `${count} ${unit}${count === 1 ? "" : "s"}`;
}

const dateTimeFormat = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** A local date and time: `1 Oct 2026, 16:00`. */
export function formatDateTime(timestamp: Timestamp): string {
  return dateTimeFormat.format(new Date(timestamp));
}
