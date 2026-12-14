import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, vi } from "vitest";
import type { Build, Project, ProjectVersion } from "../../api/types";
import { BUILD_POLL_MS } from "../../state/polling";
import { ok } from "../../test/fakeApi";
import {
  briefedProjectFixture,
  buildFixture,
  BYOK,
  catalogFixture,
  completedBuildFixture,
  FREE,
  interviewFixture,
  planFixture,
  PRIVATE_TOKEN,
  versionFixture,
} from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";

const API_KEY = "sk-ant-api03-test-key";
const REQUEST_V2 = "Make the header navy and add an FAQ section";
const REQUEST_V3 = "Add a map under the contact section";

const VERSION_1 = versionFixture(1);
const VERSION_2 = versionFixture(2, { change_request: REQUEST_V2, finished_at: "2026-12-03T11:26:00Z", current: true });

/** The latest build when it is version 2: the first change, made in 6 minutes. */
function version2Build(overrides: Partial<Build> = {}): Build {
  return completedBuildFixture({
    share_token: VERSION_2.share_token,
    created_at: "2026-12-03T11:20:00Z",
    finished_at: "2026-12-03T11:26:00Z",
    progress: [
      { time: "2026-12-03T11:20:00Z", text: "Making the change" },
      { time: "2026-12-03T11:25:00Z", text: "Reviewing the result" },
    ],
    archive: VERSION_2.archive,
    site_url: VERSION_2.site_url,
    version: 2,
    base_version: 1,
    change_request: REQUEST_V2,
    ...overrides,
  });
}

/** A change of version 2 into version 3, as the latest build. */
function changeBuild(overrides: Partial<Build> = {}): Build {
  return buildFixture({
    share_token: "change-3-share-token",
    status: "running",
    created_at: "2026-12-03T11:40:00Z",
    deadline: "2026-12-03T12:40:00Z",
    progress: [
      { time: "2026-12-03T11:40:00Z", text: "Reading your site" },
      { time: "2026-12-03T11:41:00Z", text: "Making the change" },
    ],
    base_version: 2,
    change_request: REQUEST_V3,
    ...overrides,
  });
}

const failedChange = (overrides: Partial<Build> = {}) =>
  changeBuild({ status: "failed", error: "no result within 60 min", finished_at: "2026-12-03T12:40:00Z", ...overrides });

/** The owner's project once it has versions; a change can start unless the overrides say otherwise. */
function versionedProject(build: Build, versions: ProjectVersion[], overrides: Partial<Project> = {}): Project {
  return briefedProjectFixture({
    step: "build",
    locked: true,
    interview: interviewFixture({ status: "proposal" }),
    plan: planFixture(),
    can_review: false,
    build,
    versions,
    can_change: true,
    change_blocker: null,
    private_token: PRIVATE_TOKEN,
    ...overrides,
  });
}

const atVersion2 = () => versionedProject(version2Build(), [VERSION_2, VERSION_1]);

const changing = (overrides: Partial<Build> = {}) =>
  versionedProject(changeBuild(overrides), [VERSION_2, VERSION_1], {
    can_change: false,
    change_blocker: "A change is already being made.",
  });

function subtitleOf(title: string): string | null | undefined {
  return screen.getByRole("heading", { level: 1, name: title }).nextElementSibling?.textContent;
}

/** Each row of the versions card as its text, and the links it offers. */
function versionRows() {
  const card = screen.getByRole("region", { name: "Versions" });
  return within(card)
    .getAllByRole("listitem")
    .map((row) => ({
      text: row.textContent,
      links: within(row)
        .queryAllByRole("link")
        .map((link) => `${link.getAttribute("aria-label") ?? ""} → ${link.getAttribute("href") ?? ""}`),
    }));
}

/** The build facts as label and value pairs. */
function facts(name: string): [string, string][] {
  const card = screen.getByRole("region", { name });
  return within(card)
    .getAllByRole("term")
    .map((term) => [term.textContent, term.nextElementSibling?.textContent ?? ""]);
}

function changeCard(): HTMLElement {
  return screen.getByRole("region", { name: "Change something" });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("step 6: changing a finished build", () => {
  test("presents version 2 with its site, the request box, every version and its facts", async ({ api }) => {
    api.serveWizard(catalogFixture(), atVersion2());

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Version 2 is ready" });
    expect(subtitleOf("Version 2 is ready")).toBe("Maple Street Bakery · static website · changed in 6 minutes");
    const site = screen.getByRole("region", { name: "Your website" });
    expect(within(site).getByText("Your website · version 2")).toBeInTheDocument();
    expect(within(site).getByRole("link", { name: "Open your website" })).toHaveAttribute("href", VERSION_2.site_url);
    expect(within(changeCard()).getByText(
      "Say what should be different. The factory changes only that and keeps the rest of your site. You get the result as version 3.",
    )).toBeInTheDocument();
    expect(within(changeCard()).getByLabelText("What should change?")).toHaveValue("");
    expect(within(changeCard()).getByLabelText("API key")).toHaveAccessibleDescription(
      "A Claude API key from Claude Console, or an OpenRouter API key. It pays for this change only and is never stored, so you paste it for every change.",
    );
    expect(within(changeCard()).queryByRole("radio")).not.toBeInTheDocument();
    expect(versionRows().map((row) => row.text)).toEqual([
      `Version 2current${REQUEST_V2}3 Dec 2026, 11:26OpenZIP`,
      "Version 1First build3 Dec 2026, 10:52OpenZIP",
    ]);
    expect(screen.getByLabelText("Private link")).toHaveValue(`${window.location.origin}/p/${PRIVATE_TOKEN}`);
    expect(screen.getByLabelText("Share link")).toHaveValue(`${window.location.origin}/b/${VERSION_2.share_token}`);
    expect(screen.getByRole("region", { name: "How to run it" })).toBeInTheDocument();
    expect(facts("What was built")).toEqual([
      ["Project", "Maple Street Bakery"],
      ["App type", "Static website"],
      ["Version", "2 of 2"],
      ["Change", REQUEST_V2],
      ["Plan", "View the plan"],
      ["Built by", "5F3x…9aB · fh-miner-pipeline@1a2b3c…"],
      ["Interview", "Read the conversation"],
    ]);
  });

  test("keeps the first version's page as it was, with the request box added", async ({ api }) => {
    const build = completedBuildFixture({ share_token: VERSION_1.share_token, site_url: VERSION_1.site_url, version: 1 });
    api.serveWizard(catalogFixture(), versionedProject(build, [{ ...VERSION_1, current: true }]));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Your app is ready" });
    expect(subtitleOf("Your app is ready")).toBe("Maple Street Bakery · static website · built in 37 minutes");
    const site = screen.getByRole("region", { name: "Your website" });
    expect(within(site).getByText("Your website")).toBeInTheDocument();
    expect(within(changeCard()).getByText(/You get the result as version 2\.$/)).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Versions" })).not.toBeInTheDocument();
    expect(facts("What was built").map(([label]) => label)).toEqual([
      "Project",
      "App type",
      "Plan",
      "Built by",
      "Interview",
    ]);
  });

  test("opens and downloads every version from the list", async ({ api }) => {
    const version3 = versionFixture(3, {
      change_request: REQUEST_V3,
      finished_at: "2026-12-03T12:10:00Z",
      current: true,
      site_url: null,
    });
    const build = version2Build({
      share_token: version3.share_token,
      version: 3,
      base_version: 2,
      change_request: REQUEST_V3,
      archive: version3.archive,
      site_url: null,
    });
    api.serveWizard(catalogFixture(), versionedProject(build, [version3, { ...VERSION_2, current: false }, VERSION_1]));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Version 3 is ready" });
    expect(versionRows()).toEqual([
      {
        text: `Version 3current${REQUEST_V3}3 Dec 2026, 12:10ZIP`,
        links: ["Download the ZIP of version 3 → /api/v0/builds/version-3-share-token/archive/"],
      },
      {
        text: `Version 2${REQUEST_V2}3 Dec 2026, 11:26OpenZIP`,
        links: [
          "Open version 2 → /api/v0/project/builds/version-2/site/",
          "Download the ZIP of version 2 → /api/v0/builds/version-2-share-token/archive/",
        ],
      },
      {
        text: "Version 1First build3 Dec 2026, 10:52OpenZIP",
        links: [
          "Open version 1 → /api/v0/project/builds/version-1/site/",
          "Download the ZIP of version 1 → /api/v0/builds/version-1-share-token/archive/",
        ],
      },
    ]);
    const list = screen.getByRole("region", { name: "Versions" });
    const open = within(list).getByRole("link", { name: "Open version 2" });
    expect(open).toHaveAttribute("target", "_blank");
    expect(open).toHaveAttribute("rel", "noopener noreferrer");
    expect(within(list).getByRole("link", { name: "Download the ZIP of version 2" })).toHaveAttribute("download");
    expect(within(list).getByText("current")).toHaveClass("pill");
  });

  test("speaks of the app when the current version has no website", async ({ api }) => {
    const current = { ...VERSION_2, site_url: null };
    api.serveWizard(
      catalogFixture(),
      versionedProject(failedChange(), [current, { ...VERSION_1, site_url: null }]),
    );

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "The change failed" });
    expect(subtitleOf("The change failed")).toBe("Maple Street Bakery · static website · your app is still version 2");
    expect(screen.getByText("Nothing changed: version 2 is still your app. You can ask again below.")).toBeInTheDocument();
    expect(within(changeCard()).getByText(/keeps the rest of your app\./)).toBeInTheDocument();
    const app = screen.getByRole("region", { name: "Your app" });
    expect(within(app).getByRole("link", { name: "Download maple-street-bakery.zip" })).toHaveAttribute(
      "href",
      "/api/v0/builds/version-2-share-token/archive/",
    );
  });

  test("sends the request with the key and then follows the change", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), atVersion2())
      .on("POST", "project/changes/", { status: 201, body: changing({ status: "waiting", progress: [] }) });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("What should change?"), REQUEST_V3);
    await user.type(screen.getByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Make the change" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Your change is being made" })).toBeInTheDocument();
    expect(api.changes()).toEqual([
      {
        method: "POST",
        path: "project/changes/",
        body: { text: REQUEST_V3, payment_method: "byok", api_key: API_KEY },
      },
    ]);
    expect(document.body.innerHTML).not.toContain(API_KEY);
  });

  test("lets the owner choose how to pay and asks for no key for a free change", async ({ api }) => {
    api
      .serveWizard(catalogFixture({ payment_methods: [BYOK, FREE] }), atVersion2())
      .on("POST", "project/changes/", { status: 201, body: changing() });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("What should change?"), REQUEST_V3);
    await user.click(within(changeCard()).getByRole("radio", { name: "Free of charge" }));
    expect(within(changeCard()).queryByLabelText("API key")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Make the change" }));

    await screen.findByRole("heading", { level: 1, name: "Your change is being made" });
    expect(api.changes()).toEqual([
      { method: "POST", path: "project/changes/", body: { text: REQUEST_V3, payment_method: "free" } },
    ]);
  });

  test("asks for the request and the key before sending anything", async ({ api }) => {
    api.serveWizard(catalogFixture(), atVersion2());
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("What should change?"), "   ");
    await user.click(screen.getByRole("button", { name: "Make the change" }));

    expect(screen.getByLabelText("What should change?")).toHaveAccessibleDescription("Write what should change.");
    expect(screen.getByLabelText("API key")).toHaveAccessibleDescription(/^Enter your API key\./);
    expect(api.changes()).toEqual([]);
  });

  test("shows the facilitator's objections on their fields and clears the key", async ({ api }) => {
    api.serveWizard(catalogFixture(), atVersion2()).on("POST", "project/changes/", {
      status: 400,
      body: {
        text: ["A change request can be at most 4000 characters long."],
        api_key: ["This key is not a Claude or OpenRouter API key."],
      },
    });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("What should change?"), REQUEST_V3);
    await user.type(screen.getByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Make the change" }));

    expect(await screen.findByText("A change request can be at most 4000 characters long.")).toBeInTheDocument();
    expect(screen.getByLabelText("What should change?")).toHaveAccessibleDescription(
      "A change request can be at most 4000 characters long.",
    );
    expect(screen.getByLabelText("What should change?")).toHaveValue(REQUEST_V3);
    expect(screen.getByLabelText("API key")).toHaveAccessibleDescription(
      /^This key is not a Claude or OpenRouter API key\./,
    );
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByText("The key field was cleared for your safety. Paste the key again to retry.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("shows why the change did not start and never shows the key again", async ({ api }) => {
    const detail = "We couldn't start the change: the factory is offline. Nothing was started — you can try again.";
    api.serveWizard(catalogFixture(), atVersion2()).on("POST", "project/changes/", { status: 502, body: { detail } });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("What should change?"), REQUEST_V3);
    await user.type(screen.getByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Make the change" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(detail);
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByText("The key field was cleared for your safety. Paste the key again to retry.")).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(API_KEY);
  });

  test("follows a change under way with version 2 still at hand", async ({ api }) => {
    api.serveWizard(catalogFixture(), changing());

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Your change is being made" });
    expect(subtitleOf("Your change is being made")).toBe(
      "Maple Street Bakery · static website · The factory is working on version 3. It has until 12:40 to finish.",
    );
    expect(document.querySelector(".production-line")).toHaveClass("production-line--working");
    const request = screen.getByRole("region", { name: "You asked for" });
    expect(request).toHaveTextContent(
      `You asked for${REQUEST_V3}You can ask for the next change once this one is done.`,
    );
    expect(screen.queryByRole("region", { name: "Change something" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("What should change?")).not.toBeInTheDocument();
    const site = screen.getByRole("region", { name: "Your website" });
    expect(within(site).getByText("Until then, version 2 is still here")).toBeInTheDocument();
    expect(within(site).getByText("Your website · version 2")).toBeInTheDocument();
    expect(within(site).getByRole("link", { name: "Open your website" })).toHaveAttribute("href", VERSION_2.site_url);
    expect(within(site).getByRole("link", { name: "Download maple-street-bakery.zip" })).toHaveAttribute(
      "href",
      VERSION_2.archive?.download_url,
    );
    expect(versionRows()).toEqual([
      { text: `Version 3in progress${REQUEST_V3}started 3 Dec 2026, 11:40`, links: [] },
      { text: `Version 2current${REQUEST_V2}3 Dec 2026, 11:26OpenZIP`, links: expect.any(Array) as unknown },
      { text: "Version 1First build3 Dec 2026, 10:52OpenZIP", links: expect.any(Array) as unknown },
    ]);
    expect(screen.getByLabelText("Share link")).toHaveValue(`${window.location.origin}/b/${VERSION_2.share_token}`);
    expect(screen.queryByRole("region", { name: "How to run it" })).not.toBeInTheDocument();
    expect(facts("What is being built").slice(0, 4)).toEqual([
      ["Project", "Maple Street Bakery"],
      ["App type", "Static website"],
      ["Version", "3, in progress"],
      ["Change", REQUEST_V3],
    ]);
    expect(
      within(screen.getByRole("region", { name: "Build timeline" }))
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["Reading your site11:40", "Making the change (in progress)11:41"]);
  });

  test.for<[string, Partial<Build>, string, string]>([
    [
      "starting",
      { status: "starting" },
      "Your change is being made",
      "Maple Street Bakery · static website · Checking with the factory that it has your change for version 3.",
    ],
    [
      "waiting",
      { status: "waiting" },
      "Your change is being made",
      "Maple Street Bakery · static website · Work on version 3 starts as soon as the factory is free.",
    ],
    [
      "running without a time limit",
      { status: "running", deadline: null },
      "Your change is being made",
      "Maple Street Bakery · static website · The factory is working on version 3.",
    ],
    [
      "finishing",
      { status: "finishing" },
      "Your change is being made",
      "Maple Street Bakery · static website · The factory has finished version 3. Collecting the files…",
    ],
    [
      "unknown",
      { status: "running", status_known: false },
      "The build’s state is unknown right now",
      "The factory hasn’t reported for a while. The build may still be running; this page keeps checking.",
    ],
  ])("tells the owner the change is %s", async ([, build, title, subtitle], { api }) => {
    api.serveWizard(catalogFixture(), changing(build));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: title });
    expect(subtitleOf(title)).toBe(subtitle);
  });

  test("keeps version 2 after a failed change and offers the request again with an empty key", async ({ api }) => {
    api.serveWizard(catalogFixture(), versionedProject(failedChange(), [VERSION_2, VERSION_1]));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "The change failed" });
    expect(subtitleOf("The change failed")).toBe("Maple Street Bakery · static website · your site is still version 2");
    const problem = screen.getByRole("region", { name: "The factory reported an error" });
    expect(problem).toHaveTextContent(
      "The factory reported an errorno result within 60 minNothing changed: version 2 is still your site. You can ask again below.",
    );
    expect(screen.queryByRole("button", { name: /Back to/ })).not.toBeInTheDocument();
    expect(document.querySelector(".production-line")).toBeNull();
    const site = screen.getByRole("region", { name: "Your website" });
    expect(within(site).getByText("Your website · version 2")).toBeInTheDocument();
    expect(within(site).queryByText(/Until then/)).not.toBeInTheDocument();
    expect(screen.getByLabelText("Share link")).toHaveValue(`${window.location.origin}/b/${VERSION_2.share_token}`);
    expect(within(changeCard()).getByLabelText("What should change?")).toHaveValue(REQUEST_V3);
    expect(within(changeCard()).getByLabelText("API key")).toHaveValue("");
    expect(versionRows()[0]).toEqual({ text: `Not made${REQUEST_V3}failed 3 Dec 2026, 12:40`, links: [] });
    expect(screen.getByRole("region", { name: "Versions" }).querySelector("li")).toHaveClass("version-row--muted");
    expect(facts("What was ordered").slice(2, 4)).toEqual([
      ["Version", "3, not made"],
      ["Change", REQUEST_V3],
    ]);
  });

  test("says that a cancelled change left the site as it was", async ({ api }) => {
    const cancelled = failedChange({ status: "cancelled", error: null });
    api.serveWizard(catalogFixture(), versionedProject(cancelled, [VERSION_2, VERSION_1]));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "The change was cancelled" });
    expect(subtitleOf("The change was cancelled")).toBe(
      "Maple Street Bakery · static website · your site is still version 2",
    );
    expect(screen.getByRole("region", { name: "Nothing was delivered" })).toHaveTextContent(
      "Nothing was deliveredThe change stopped before it finished.Nothing changed: version 2 is still your site. You can ask again below.",
    );
    expect(versionRows()[0]?.text).toBe(`Not made${REQUEST_V3}cancelled 3 Dec 2026, 12:40`);
  });

  test("says why no change can be asked for when the factory in use cannot make one", async ({ api }) => {
    const blocker = "The factory in use right now can't change an existing project. Check back later.";
    api.serveWizard(catalogFixture(), { ...atVersion2(), can_change: false, change_blocker: blocker });

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Version 2 is ready" });
    expect(changeCard()).toHaveTextContent(`Change something${blocker}`);
    expect(within(changeCard()).queryByRole("textbox")).not.toBeInTheDocument();
    expect(within(changeCard()).queryByRole("button")).not.toBeInTheDocument();
  });

  test("keeps today's page for a project without a version", async ({ api }) => {
    api.serveWizard(
      catalogFixture(),
      briefedProjectFixture({
        step: "build",
        locked: true,
        interview: interviewFixture({ status: "proposal" }),
        plan: planFixture(),
        build: completedBuildFixture(),
        change_blocker: "The build's files are not stored yet.",
      }),
    );

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Your app is ready" });
    expect(screen.queryByRole("region", { name: "Change something" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Versions" })).not.toBeInTheDocument();
    expect(screen.queryByText("The build's files are not stored yet.")).not.toBeInTheDocument();
  });

  test("checks on a change it started until the new version is ready", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const version3 = versionFixture(3, { change_request: REQUEST_V3, finished_at: "2026-12-03T11:52:00Z", current: true });
    const done = versionedProject(
      version2Build({
        share_token: version3.share_token,
        created_at: "2026-12-03T11:40:00Z",
        finished_at: "2026-12-03T11:52:00Z",
        version: 3,
        base_version: 2,
        change_request: REQUEST_V3,
        archive: version3.archive,
        site_url: version3.site_url,
      }),
      [version3, { ...VERSION_2, current: false }, VERSION_1],
    );
    api
      .serveWizard(catalogFixture(), done)
      .once("GET", "project/", ok(atVersion2()))
      .on("POST", "project/changes/", { status: 201, body: changing() });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("What should change?"), REQUEST_V3);
    await user.type(screen.getByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Make the change" }));
    await screen.findByRole("heading", { level: 1, name: "Your change is being made" });
    expect(api.requestsTo("GET", "project/")).toHaveLength(1);

    await act(() => vi.advanceTimersByTimeAsync(BUILD_POLL_MS));

    expect(await screen.findByRole("heading", { level: 1, name: "Version 3 is ready" })).toBeInTheDocument();
    expect(subtitleOf("Version 3 is ready")).toBe("Maple Street Bakery · static website · changed in 12 minutes");
    await act(() => vi.advanceTimersByTimeAsync(BUILD_POLL_MS * 3));
    expect(api.requestsTo("GET", "project/")).toHaveLength(2);
  });
});
