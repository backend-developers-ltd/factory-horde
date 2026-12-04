import { describe, expect, test } from "vitest";
import { formatFileSize } from "./fileSize";
import { formatMoney } from "./money";
import { formatClockTime, formatMinutes, minutesBetween } from "./time";

describe("formatMoney", () => {
  test.each([
    [{ amount: "5.00", currency: "USD" }, "$5"],
    [{ amount: "5.50", currency: "USD" }, "$5.50"],
    [{ amount: "1200", currency: "USD" }, "$1,200"],
    [{ amount: "12", currency: "EUR" }, "€12"],
  ])("formats %o as %s", (money, expected) => {
    expect(formatMoney(money)).toBe(expected);
  });
});

describe("formatFileSize", () => {
  test.each([
    [512, "512 bytes"],
    [24_400, "24 KB"],
    [2_400_000, "2.4 MB"],
    [120_000_000, "120 MB"],
    [3_200_000_000, "3.2 GB"],
  ])("formats %d bytes as %s", (bytes, expected) => {
    expect(formatFileSize(bytes)).toBe(expected);
  });
});

describe("time", () => {
  test("shows the time of day as HH:MM", () => {
    expect(formatClockTime("2026-12-03T09:05:00Z")).toBe("09:05");
  });

  test("counts whole minutes, at least one", () => {
    expect([
      minutesBetween("2026-12-03T10:15:00Z", "2026-12-03T10:52:00Z"),
      minutesBetween("2026-12-03T10:15:00Z", "2026-12-03T10:15:20Z"),
    ]).toEqual([37, 1]);
  });

  test.each([
    [1, "1 minute"],
    [37, "37 minutes"],
    [60, "1 hour"],
    [125, "2 hours 5 minutes"],
  ])("writes %d minutes as %s", (minutes, expected) => {
    expect(formatMinutes(minutes)).toBe(expected);
  });
});
