import { describe, expect, test } from "vitest";
import type { BuildStatus, InterviewStatus } from "../api/types";
import { buildFixture, interviewFixture, projectFixture } from "../test/fixtures";
import { BUILD_POLL_MS, buildPollInterval, INTERVIEW_POLL_MS, projectPollInterval } from "./polling";

describe("projectPollInterval", () => {
  test.each<[InterviewStatus, number | false]>([
    ["awaiting_reply", INTERVIEW_POLL_MS],
    ["not_started", false],
    ["question", false],
    ["proposal", false],
    ["closed", false],
    ["failed", false],
  ])("while the interview is %s polls every %s ms", (status, interval) => {
    expect(projectPollInterval(projectFixture({ interview: interviewFixture({ status }) }))).toBe(interval);
  });

  test.each<[BuildStatus, number | false]>([
    ["starting", BUILD_POLL_MS],
    ["waiting", BUILD_POLL_MS],
    ["running", BUILD_POLL_MS],
    ["finishing", BUILD_POLL_MS],
    ["completed", false],
    ["failed", false],
    ["cancelled", false],
  ])("while the build is %s polls every %s ms", (status, interval) => {
    expect(projectPollInterval(projectFixture({ step: "build", build: buildFixture({ status }) }))).toBe(interval);
  });

  test("keeps polling a build whose state is unknown", () => {
    const build = buildFixture({ status: "running", status_known: false });

    expect(projectPollInterval(projectFixture({ step: "build", build }))).toBe(BUILD_POLL_MS);
  });

  test("does not poll before the project exists", () => {
    expect(projectPollInterval(null)).toBe(false);
  });

  test("uses the documented intervals", () => {
    expect([INTERVIEW_POLL_MS, BUILD_POLL_MS]).toEqual([2_000, 5_000]);
  });
});

describe("buildPollInterval", () => {
  test("polls an active build and stops at the end", () => {
    expect([
      buildPollInterval(buildFixture({ status: "waiting" })),
      buildPollInterval(buildFixture({ status: "completed" })),
      buildPollInterval(undefined),
    ]).toEqual([BUILD_POLL_MS, false, false]);
  });
});
