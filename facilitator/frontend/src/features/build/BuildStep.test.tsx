import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, vi } from "vitest";
import type { Build, BuildStatus, Project } from "../../api/types";
import { buildStopped } from "../../domain/build";
import { BUILD_POLL_MS } from "../../state/polling";
import { applyingChanges, ok } from "../../test/fakeApi";
import {
  answer,
  briefedProjectFixture,
  buildFixture,
  catalogFixture,
  completedBuildFixture,
  interviewFixture,
  PIPELINE_FACTORY,
  planFixture,
  PRIVATE_TOKEN,
  proposal,
  question,
  questionWithOptions,
  SHARE_TOKEN,
} from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";

function buildProject(build: Build, overrides: Partial<Project> = {}): Project {
  const stopped = buildStopped(build);
  return briefedProjectFixture({
    step: "build",
    locked: !stopped,
    interview: interviewFixture({ status: "proposal" }),
    plan: planFixture(),
    can_review: stopped,
    build,
    private_token: PRIVATE_TOKEN,
    ...overrides,
  });
}

/** The links of "Save it now", each with its name, what it is for and the link itself. */
function savedLinks() {
  return within(screen.getByRole("region", { name: "Save it now" }))
    .getAllByRole("group")
    .map((group) => ({
      name: group.querySelector(".share-card__name")?.textContent,
      text: group.querySelector(".share-card__name + p")?.textContent,
      link: within(group).getByRole<HTMLInputElement>("textbox").value,
    }));
}

function timelineItems(): HTMLElement[] {
  return within(screen.getByRole("region", { name: "Build timeline" })).getAllByRole("listitem");
}

function timelineEntries(): string[] {
  return timelineItems().map((item) => item.textContent);
}

/** The classes draw each entry's marker: a check when done, the accent ring while in progress. */
function timelineItemClasses(): string[] {
  return timelineItems().map((item) => item.className);
}

/** The value of the build facts' “Paid with” row, or null when there is no such row. */
function paidWithShown(facts: HTMLElement): string | null {
  return within(facts).queryByText("Paid with")?.nextElementSibling?.textContent ?? null;
}

/** What the page says about a running build: the headline's subtitle and the timeline's entries or its note. */
function runningBuildSummary() {
  const heading = screen.getByRole("heading", { level: 1, name: "Your app is being built" });
  const timeline = screen.getByRole("region", { name: "Build timeline" });
  return {
    subtitle: heading.nextElementSibling?.textContent,
    timeline: within(timeline).queryAllByRole("listitem").map((item) => item.textContent),
    timelineNote: timeline.querySelector(".timeline__empty")?.textContent ?? null,
  };
}

afterEach(() => {
  vi.useRealTimers();
});

describe("step 6: build and download", () => {
  test.for<[string, Partial<Build>, string, string]>([
    ["starting", { status: "starting" }, "Starting the build…", "Checking with the factory that it has your plan."],
    [
      "waiting",
      { status: "waiting" },
      "Waiting for the factory",
      "Maple Street Bakery · static website · The build starts as soon as the factory is free.",
    ],
    [
      "running",
      { status: "running" },
      "Your app is being built",
      "Maple Street Bakery · static website · The factory is working on your plan.",
    ],
    [
      "finishing",
      { status: "finishing" },
      "Almost ready",
      "Maple Street Bakery · static website · The factory has finished. Collecting the files…",
    ],
    ["cancelled", { status: "cancelled" }, "The build was cancelled", "Maple Street Bakery · static website"],
    [
      "unknown",
      { status: "running", status_known: false, deadline: "2026-12-03T11:15:00Z" },
      "The build’s state is unknown right now",
      "The factory hasn’t reported for a while. The build may still be running; this page keeps checking.",
    ],
  ])("tells the customer the build is %s", async ([, build, title, subtitle], { api }) => {
    api.serveWizard(catalogFixture(), buildProject(buildFixture(build)));

    renderApp();

    const heading = await screen.findByRole("heading", { level: 1, name: title });
    expect(heading.nextElementSibling?.textContent).toBe(subtitle);
    expect(heading.closest("[aria-live]")).toHaveAttribute("aria-live", "polite");
  });

  test.for<[string, () => Build, string | null]>([
    ["running", () => buildFixture({ status: "running" }), "production-line production-line--working"],
    ["waiting", () => buildFixture({ status: "waiting" }), "production-line"],
    ["completed", () => completedBuildFixture(), null],
    ["failed", () => buildFixture({ status: "failed", error: "Out of credit." }), null],
  ])("shows the production line of a %s build as it is", async ([, build, scene], { api }) => {
    api.serveWizard(catalogFixture(), buildProject(build()));

    renderApp();

    const heading = await screen.findByRole("heading", { level: 1 });
    const line = document.querySelector(".production-line");
    expect(line?.className ?? null).toBe(scene);
    if (line) {
      expect(line).toHaveAttribute("aria-hidden", "true");
      expect(line.closest("[aria-live]")).toBeNull();
      expect(heading.closest("[aria-live]")?.nextElementSibling).toBe(line);
    }
  });

  test.for<[string, Partial<Build>, ReturnType<typeof runningBuildSummary>]>([
    [
      "without progress or a time limit",
      { progress: [], deadline: null },
      {
        subtitle: "Maple Street Bakery · static website · The factory is working on your plan.",
        timeline: [],
        timelineNote: "Any progress the factory reports appears here.",
      },
    ],
    [
      "without progress, with a time limit",
      { progress: [], deadline: "2026-12-03T11:15:00Z" },
      {
        subtitle: "Maple Street Bakery · static website · The factory is working on your plan. It has until 11:15 to finish.",
        timeline: [],
        timelineNote: "Any progress the factory reports appears here.",
      },
    ],
    [
      "with progress and a time limit",
      { deadline: "2026-12-03T11:15:00Z" },
      {
        subtitle: "Maple Street Bakery · static website · The factory is working on your plan. It has until 11:15 to finish.",
        timeline: ["Planning the project10:15", "Writing the code (in progress)10:21"],
        timelineNote: null,
      },
    ],
  ])("describes a running build %s", async ([, build, summary], { api }) => {
    api.serveWizard(catalogFixture(), buildProject(buildFixture({ status: "running", ...build })));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Your app is being built" });
    expect(runningBuildSummary()).toEqual(summary);
  });

  test("marks up the time limit with its exact timestamp", async ({ api }) => {
    api.serveWizard(
      catalogFixture(),
      buildProject(buildFixture({ status: "running", deadline: "2026-12-03T11:15:00Z" })),
    );

    renderApp();

    const heading = await screen.findByRole("heading", { level: 1, name: "Your app is being built" });
    expect(heading.nextElementSibling?.querySelector("time")?.outerHTML).toBe(
      '<time datetime="2026-12-03T11:15:00Z">11:15</time>',
    );
  });

  test("shows the progress reported so far and offers both links before the build ends", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(buildFixture({ status: "running" })));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Your app is being built" });
    expect(timelineEntries()).toEqual(["Planning the project10:15", "Writing the code (in progress)10:21"]);
    expect(savedLinks()).toEqual([
      {
        name: "Private link · your way back",
        text: "There are no accounts yet. This link is the only way back to your project from another browser. Keep it to yourself: whoever has it can read your conversation and follow the build.",
        link: `${window.location.origin}/p/${PRIVATE_TOKEN}`,
      },
      {
        name: "Share link · to show others",
        text: "Shows this build’s page, and its ZIP file once it’s ready. It cannot open the site or change anything.",
        link: `${window.location.origin}/b/${SHARE_TOKEN}`,
      },
    ]);
    expect(screen.queryByRole("link", { name: /Download/ })).not.toBeInTheDocument();
  });

  test("shows no step in progress while the build's state is unknown", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(buildFixture({ status: "running", status_known: false })));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "The build’s state is unknown right now" });
    expect(timelineEntries()).toEqual(["Planning the project10:15", "Writing the code10:21"]);
    expect(timelineItemClasses()).toEqual([
      "timeline__item timeline__item--done",
      "timeline__item timeline__item--unknown",
    ]);
  });

  test("explains the empty timeline of a build that waits for the factory", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(buildFixture({ status: "waiting", progress: [] })));

    renderApp();

    expect(await screen.findByText("Any progress the factory reports appears here.")).toBeInTheDocument();
  });

  test("delivers the finished app with its file, link, instructions and timeline", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture()));

    renderApp();

    const heading = await screen.findByRole("heading", { level: 1, name: "Your app is ready" });
    expect(heading.nextElementSibling?.textContent).toBe("Maple Street Bakery · static website · built in 37 minutes");
    const archive = screen.getByRole("region", { name: "Your app" });
    const download = within(archive).getByRole("link", { name: "Download maple-street-bakery.zip" });
    expect(download).toHaveAttribute("href", `/api/v0/builds/${SHARE_TOKEN}/archive/`);
    expect(download).toHaveAttribute("download");
    expect(download).toHaveClass("button--primary");
    expect(within(archive).getByText("2.4 MB · ZIP archive")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Open your website/ })).not.toBeInTheDocument();
    expect(savedLinks()).toEqual([
      {
        name: "Private link · your way back",
        text: "There are no accounts yet. This link is the only way back to your project from another browser. Keep it to yourself: whoever has it can read your conversation, open the site and ask for changes.",
        link: `${window.location.origin}/p/${PRIVATE_TOKEN}`,
      },
      {
        name: "Share link · to show others",
        text: "Shows this version’s page and its ZIP file. It cannot open the site or change anything.",
        link: `${window.location.origin}/b/${SHARE_TOKEN}`,
      },
    ]);
    const instructions = screen.getByRole("region", { name: "How to run it" });
    expect(within(instructions).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Unzip the file.",
      "Open index.html in your browser to see the site.",
    ]);
    expect(timelineEntries()).toEqual([
      "Planning the project10:15",
      "Writing the code10:21",
      "Packing the files10:50",
      "Done10:52",
    ]);
    expect(within(screen.getByRole("region", { name: "Build timeline" })).getByText("37 minutes")).toBeInTheDocument();
  });

  test("opens the finished website in a new tab, with the file to download next to it", async ({ api }) => {
    const siteUrl = "/api/v0/project/builds/0b5e9a4c-1d2f-4e3a-8b7c-6d5e4f3a2b1c/site/";
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture({ site_url: siteUrl })));

    renderApp();

    const card = await screen.findByRole("region", { name: "Your website" });
    expect(
      within(card).getByText("Opens in a new tab. The address works for an hour; open it again from here any time."),
    ).toBeInTheDocument();
    const open = within(card).getByRole("link", { name: "Open your website" });
    expect(open).toHaveAttribute("href", siteUrl);
    expect(open).toHaveAttribute("target", "_blank");
    expect(open).toHaveAttribute("rel", "noopener noreferrer");
    expect(open).toHaveClass("button--primary");
    const download = within(card).getByRole("link", { name: "Download maple-street-bakery.zip" });
    expect(download).toHaveAttribute("href", `/api/v0/builds/${SHARE_TOKEN}/archive/`);
    expect(download).toHaveClass("button--outline");
    expect(within(card).getByText("2.4 MB · ZIP archive")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Your app" })).not.toBeInTheDocument();
  });

  test("tells the customer how to start when the factory sent no instructions", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture({ run_instructions: null })));

    renderApp();

    expect(
      await screen.findByText("The factory sent no instructions. Unzip the file and look for a README."),
    ).toBeInTheDocument();
  });

  test("copies each link with its own button", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture()));
    const { user } = renderApp();
    const privateLink = await screen.findByRole("group", { name: "Private link · your way back" });
    const shareLink = screen.getByRole("group", { name: "Share link · to show others" });

    await user.click(within(privateLink).getByRole("button", { name: "Copy link" }));

    expect(await navigator.clipboard.readText()).toBe(`${window.location.origin}/p/${PRIVATE_TOKEN}`);
    expect(within(privateLink).getByRole("button", { name: "Copied" })).toBeInTheDocument();
    expect(within(privateLink).getByRole("status")).toHaveTextContent("The link is copied.");
    expect(within(shareLink).getByRole("button", { name: "Copy link" })).toBeInTheDocument();
    expect(within(shareLink).getByRole("status")).toHaveTextContent("");

    await user.click(within(shareLink).getByRole("button", { name: "Copy link" }));

    expect(await navigator.clipboard.readText()).toBe(`${window.location.origin}/b/${SHARE_TOKEN}`);
    expect(within(shareLink).getByRole("button", { name: "Copied" })).toBeInTheDocument();
  });

  test("asks the owner to copy a link by hand when copying fails", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture()));
    const { user } = renderApp();
    const privateLink = await screen.findByRole("group", { name: "Private link · your way back" });
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("not allowed"));

    await user.click(within(privateLink).getByRole("button", { name: "Copy link" }));

    expect(await within(privateLink).findByRole("alert")).toHaveTextContent(
      "Copying didn’t work. Select the link and copy it yourself.",
    );
    expect(
      within(screen.getByRole("group", { name: "Share link · to show others" })).queryByRole("alert"),
    ).not.toBeInTheDocument();
  });

  test("shows what was built and opens its plan", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture()));
    const { user } = renderApp();

    const facts = await screen.findByRole("region", { name: "What was built" });
    expect(within(facts).getByText("Maple Street Bakery")).toBeInTheDocument();
    expect(within(facts).getByText("Static website")).toBeInTheDocument();
    await user.click(within(facts).getByRole("button", { name: "View the plan" }));

    const dialog = screen.getByRole("dialog", { name: "Maple Street Bakery" });
    expect(within(dialog).getByText("Opening hours for every day of the week")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("names the factory that built the app, with its full hotkey and image on hover", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture()));
    renderApp();

    const facts = await screen.findByRole("region", { name: "What was built" });
    const factory = within(facts).getByText("Built by").nextElementSibling;
    expect(factory).toHaveTextContent("5F3x…9aB · fh-miner-pipeline@1a2b3c…");
    expect(within(facts).getByText("5F3x…9aB")).toHaveAttribute("title", PIPELINE_FACTORY.miner_hotkey);
    expect(within(facts).getByText("fh-miner-pipeline@1a2b3c…")).toHaveAttribute("title", PIPELINE_FACTORY.image);
    expect(within(facts).queryByText("Factory")).not.toBeInTheDocument();
  });

  test("names the factory of a running build", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(buildFixture()));
    renderApp();

    const facts = await screen.findByRole("region", { name: "What is being built" });
    expect(within(facts).getByText("Factory").nextElementSibling).toHaveTextContent(
      "5F3x…9aB · fh-miner-pipeline@1a2b3c…",
    );
    expect(within(facts).queryByText("Built by")).not.toBeInTheDocument();
  });

  test("names no factory for a build that named none", async ({ api }) => {
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture({ factory: null })));
    renderApp();

    const facts = await screen.findByRole("region", { name: "What was built" });
    expect(within(facts).getAllByRole("term").map((term) => term.textContent)).toEqual([
      "Project",
      "App type",
      "Plan",
      "Interview",
    ]);
  });

  test.for<[string, Partial<Build>, string | null]>([
    ["a Claude subscription", { paid_with: "subscription_token" }, "A Claude subscription"],
    ["an OpenRouter API key", { paid_with: "openrouter_key" }, "An OpenRouter API key"],
    ["an Anthropic API key", { paid_with: "api_key" }, "An Anthropic API key"],
    [
      "the factory's own account",
      { paid_with: "runner" },
      "The factory’s own account (the key given was not used)",
    ],
    ["a free build", { payment_method: "free", paid_with: "api_key" }, "Free of charge"],
    ["nothing the factory has reported yet", { paid_with: null }, null],
  ])("says what paid for the build: %s", async ([, build, paidWith], { api }) => {
    api.serveWizard(catalogFixture(), buildProject(completedBuildFixture(build)));

    renderApp();

    const facts = await screen.findByRole("region", { name: "What was built" });
    expect(paidWithShown(facts)).toBe(paidWith);
  });

  test("lets the customer read the conversation after paying, without writing in it", async ({ api }) => {
    const earlierPlan = proposal("A one-page site with opening hours.", false);
    const currentPlan = proposal("A one-page site with opening hours and today's offer.", true);
    const paid = buildProject(completedBuildFixture(), {
      interview: interviewFixture({
        status: "proposal",
        messages: [
          questionWithOptions(
            "What should a visitor be able to do on the site?",
            ["Check opening hours", "Order online"],
            [
              { label: "Check opening hours", description: null, image_url: "/api/v0/project/interview/options/7/image/" },
              { label: "Order online", description: "Pay before picking up.", image_url: null },
            ],
          ),
          answer("Check our opening hours."),
          earlierPlan,
          answer("Please add today's offer."),
          currentPlan,
        ],
      }),
      plan: planFixture({
        message_id: currentPlan.id,
        summary: currentPlan.text,
        specification: "Opening hours and today's offer.",
      }),
    });
    api.serveWizard(catalogFixture(), paid);
    const { user } = renderApp();

    const facts = await screen.findByRole("region", { name: "What was built" });
    await user.click(within(facts).getByRole("button", { name: "Read the conversation" }));

    const dialog = screen.getByRole("dialog", { name: "Your conversation with the factory" });
    const log = within(dialog).getByRole("log", { name: "Conversation with the factory" });
    expect(Array.from(log.children, (entry) => entry.textContent)).toEqual([
      "The factory: What should a visitor be able to do on the site?Check opening hoursOrder online",
      "You: Check our opening hours.",
      "The factory: The factory’s planReplaced by a newer planA one-page site with opening hours.",
      "You: Please add today's offer.",
      "The factory: The factory’s planCurrent planA one-page site with opening hours and today's offer.Read the full planOpening hours and today's offer.",
    ]);
    expect(within(log).getByRole("img", { name: "Picture of “Check opening hours”" })).toHaveAttribute(
      "src",
      "/api/v0/project/interview/options/7/image/",
    );
    expect(within(dialog).queryByRole("textbox")).not.toBeInTheDocument();
    expect(within(dialog).getAllByRole("button").map((button) => button.textContent)).toEqual(["Close"]);

    await user.click(within(dialog).getByRole("button", { name: "Close" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test.for<[string, string]>([
    ["View the plan", "Maple Street Bakery"],
    ["Read the conversation", "Your conversation with the factory"],
  ])("opens “%s” at the dialog's title rather than at its first link", async ([action, title], { api }) => {
    const currentPlan = proposal("A one-page site with opening hours.", true);
    const specification = "Opening hours for every day of the week, and a [map](https://example.com/map).";
    const paid = buildProject(completedBuildFixture({ specification }), {
      interview: interviewFixture({
        status: "proposal",
        messages: [question("What should a visitor be able to do on the site?"), answer("Find us."), currentPlan],
      }),
      plan: planFixture({ message_id: currentPlan.id, specification }),
    });
    api.serveWizard(catalogFixture(), paid);
    const { user } = renderApp();

    const facts = await screen.findByRole("region", { name: "What was built" });
    await user.click(within(facts).getByRole("button", { name: action }));

    const dialog = screen.getByRole("dialog", { name: title });
    expect(within(dialog).getByRole("heading", { name: title })).toHaveFocus();
  });

  test("shows the conversation of a failed build without inviting changes in it", async ({ api }) => {
    const currentPlan = proposal("A one-page site with opening hours.", true);
    const failed = buildProject(
      buildFixture({ status: "failed", error: "The AI provider rejected the API key.", finished_at: "2026-12-03T10:22:00Z" }),
      {
        interview: interviewFixture({
          status: "proposal",
          can_send: true,
          messages: [question("What should a visitor be able to do on the site?"), answer("Find us."), currentPlan],
        }),
        plan: planFixture({ message_id: currentPlan.id, specification: "Opening hours for every day of the week." }),
      },
    );
    api.serveWizard(catalogFixture(), failed);
    const { user } = renderApp();

    const facts = await screen.findByRole("region", { name: "What was ordered" });
    await user.click(within(facts).getByRole("button", { name: "Read the conversation" }));

    const dialog = screen.getByRole("dialog", { name: "Your conversation with the factory" });
    const log = within(dialog).getByRole("log", { name: "Conversation with the factory" });
    expect(Array.from(log.children, (entry) => entry.textContent)).toEqual([
      "The factory: What should a visitor be able to do on the site?",
      "You: Find us.",
      "The factory: The factory’s planCurrent planA one-page site with opening hours.Read the full planOpening hours for every day of the week.",
    ]);
    expect(within(dialog).getAllByRole("button").map((button) => button.textContent)).toEqual(["Close"]);
  });

  test("shows the factory's error for a failed build and leads back to the plan", async ({ api }) => {
    const failed = buildProject(
      buildFixture({ status: "failed", error: "The AI provider rejected the API key.", finished_at: "2026-12-03T10:22:00Z" }),
    );
    api.serveWizard(catalogFixture(), failed).on("PATCH", "project/", applyingChanges(failed));
    const { user } = renderApp();

    expect(await screen.findByRole("heading", { level: 1, name: "The build failed" })).toBeInTheDocument();
    expect(screen.getByText("The AI provider rejected the API key.")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Download/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Save it now" })).not.toBeInTheDocument();
    expect(timelineEntries().at(-1)).toBe("Failed10:22");

    await user.click(screen.getByRole("button", { name: "Back to the plan" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Here’s the plan. Does it look right?" })).toBeInTheDocument();
    expect(api.changes()).toEqual([{ method: "PATCH", path: "project/", body: { step: "review" } }]);
  });

  test("leads back to the interview when the plan must be updated first", async ({ api }) => {
    const failed = buildProject(buildFixture({ status: "failed", error: "Out of credit." }), { can_review: false });
    api.serveWizard(catalogFixture(), failed).on("POST", "project/interview/", ok({ ...failed, step: "interview" }));
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Back to the interview" }));

    expect(api.changes()).toEqual([{ method: "POST", path: "project/interview/", body: undefined }]);
  });

  test.for<BuildStatus>(["running", "completed"])("offers no way back while the build is %s", async (status, { api }) => {
    api.serveWizard(catalogFixture(), buildProject(buildFixture({ status })));

    renderApp();

    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByRole("button", { name: /Back to/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit about you" })).not.toBeInTheDocument();
  });

  test("updates the build on its own until it ends", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api
      .serveWizard(catalogFixture(), buildProject(completedBuildFixture()))
      .once("GET", "project/", ok(buildProject(buildFixture({ status: "running" }))));
    renderApp();
    await screen.findByRole("heading", { level: 1, name: "Your app is being built" });

    await act(() => vi.advanceTimersByTimeAsync(BUILD_POLL_MS));

    expect(await screen.findByRole("heading", { level: 1, name: "Your app is ready" })).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(BUILD_POLL_MS * 3));
    expect(api.requestsTo("GET", "project/")).toHaveLength(2);
  });
});
