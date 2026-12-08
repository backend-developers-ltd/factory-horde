import { describe, expect, test } from "vitest";
import {
  factoryName,
  factoryStateText,
  formatAgo,
  formatBlock,
  formatIncentive,
  shortDigest,
  shortHotkey,
  shortImage,
} from "./factory";

const HOTKEY = "5F3xAbCdEfGhJkLmNpQrStUvWxYz123456789aBcDeXYZ9aB";
const DIGEST = "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6b7c8d9e0f1a2b";

describe("shortHotkey", () => {
  test.each([
    ["5F3xAbCd…XYZ9aB", "5F3x…9aB"],
    [HOTKEY, "5F3x…9aB"],
  ])("shortens %s to %s", (hotkey, expected) => {
    expect(shortHotkey(hotkey)).toBe(expected);
  });
});

describe("shortImage", () => {
  test.each([
    ["ghcr.io/owner/fh-miner-pipeline@sha256:1a2b3c4d…", "fh-miner-pipeline@1a2b3c…"],
    [`ghcr.io/owner/fh-miner-pipeline@sha256:${DIGEST}`, "fh-miner-pipeline@1a2b3c…"],
    [`ghcr.io/owner/team/fh-miner-oneshot@sha256:${DIGEST}`, "fh-miner-oneshot@1a2b3c…"],
  ])("shortens %s to %s", (image, expected) => {
    expect(shortImage(image)).toBe(expected);
  });
});

describe("factoryName", () => {
  test.each([
    [`ghcr.io/owner/fh-miner-pipeline@sha256:${DIGEST}`, "owner/fh-miner-pipeline"],
    [`ghcr.io/owner/team/fh-miner-oneshot@sha256:${DIGEST}`, "owner/team/fh-miner-oneshot"],
    ["ghcr.io/owner/fh-miner-pipeline", "owner/fh-miner-pipeline"],
  ])("names %s %s", (image, expected) => {
    expect(factoryName(image)).toBe(expected);
  });
});

describe("shortDigest", () => {
  test.each([
    [`ghcr.io/owner/fh-miner-pipeline@sha256:${DIGEST}`, "1a2b3c…"],
    ["ghcr.io/owner/fh-miner-pipeline", ""],
  ])("shortens the digest of %s to %s", (image, expected) => {
    expect(shortDigest(image)).toBe(expected);
  });
});

describe("formatIncentive", () => {
  test.each([
    [0.9, "90%"],
    [0.05, "5%"],
    [1, "100%"],
    [0.004, "0%"],
  ])("writes %d as %s", (incentive, expected) => {
    expect(formatIncentive(incentive)).toBe(expected);
  });
});

describe("factoryStateText", () => {
  test.each([
    ["in_use", "in use"],
    [null, ""],
  ] as const)("writes %s as %j", (state, expected) => {
    expect(factoryStateText(state)).toBe(expected);
  });
});

describe("formatBlock", () => {
  test.each([
    [1234567, "1\u202f234\u202f567"],
    [123456, "123\u202f456"],
    [999, "999"],
  ])("groups the digits of %d", (block, expected) => {
    expect(formatBlock(block)).toBe(expected);
  });
});

describe("formatAgo", () => {
  const now = Date.parse("2026-12-07T17:42:30Z");

  test.each([
    ["2026-12-07T17:42:00Z", "just now"],
    ["2026-12-07T17:40:00Z", "2 min ago"],
    ["2026-12-07T16:43:00Z", "59 min ago"],
    ["2026-12-07T16:40:00Z", "1 hour ago"],
    ["2026-12-07T14:40:00Z", "3 hours ago"],
  ])("writes a read at %s as %s", (readAt, expected) => {
    expect(formatAgo(readAt, now)).toBe(expected);
  });
});
