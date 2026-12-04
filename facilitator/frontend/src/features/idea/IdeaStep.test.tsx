import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, vi } from "vitest";
import type { Project, ProjectChanges } from "../../api/types";
import { ideaDraftStore } from "../../state/ideaDraftStore";
import { queryKeys } from "../../state/queries";
import {
  applyingChanges,
  CSRF_TOKEN,
  ok,
  type FakeApi,
  type FakeReply,
  type RecordedRequest,
} from "../../test/fakeApi";
import {
  briefedProjectFixture,
  catalogFixture,
  interviewFixture,
  planFixture,
  PROJECT_ID,
  proposal,
  question,
} from "../../test/fixtures";
import {
  closePage,
  closePageWithPageHideOnly,
  hidePage,
  restorePageFromCache,
  showPage,
} from "../../test/pageLifecycle";
import { renderApp, test } from "../../test/renderApp";
import { AUTOSAVE_DELAY_MS } from "./useIdeaDraft";

const emptyIdeaProject = () => briefedProjectFixture({ step: "idea", name: "", description: "" });

const DESCRIPTION = "A simple website for my bakery, so people can see what we sell and when we're open.";

const GALLERY_DESCRIPTION = "A website for my bakery, with a photo gallery.";

const IDEA_DRAFT_KEY = `facilitator.idea-draft.${PROJECT_ID}`;

/** Never answers, like a request still on its way when the page is reloaded. */
const unanswered = () => new Promise<FakeReply>(() => undefined);

/** The project as the facilitator holds it, changed by the saves a test lets it apply. */
function facilitatorProject(initial: Project) {
  let project = initial;
  return {
    get current() {
      return project;
    },
    apply(request: RecordedRequest) {
      project = { ...project, ...(request.body as ProjectChanges) };
    },
  };
}

/** Lets requests that the last event started reach the fake API. */
async function settle() {
  await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
}

/** Replaces the page with a fresh one, as a reload does; requests still on their way keep running. */
function reloadPage() {
  cleanup();
  showPage();
  return renderApp();
}

/** The step 3 saves the facilitator received, in order. */
function ideaSaves(api: FakeApi) {
  return api.requestsTo("PATCH", "project/").map(({ body, keepalive }) => ({ body, keepalive }));
}

/** Types into the app name without user-event, whose delays wait on timers that Vitest's fake timers hold. */
function typeName(text: string) {
  fireEvent.change(screen.getByLabelText("App name"), { target: { value: text } });
}

function typeDescription(text: string) {
  fireEvent.change(screen.getByLabelText("What do you want to build?"), { target: { value: text } });
}

afterEach(() => {
  vi.useRealTimers();
});

describe("step 3: name and idea", () => {
  test("points out an empty name and description and sends nothing to the factory", async ({ api }) => {
    api.serveWizard(catalogFixture(), emptyIdeaProject());
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Continue" }));

    expect(screen.getByLabelText("App name")).toHaveAccessibleDescription("Give your app a name.");
    expect(screen.getByLabelText("App name")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByLabelText("App name")).toHaveFocus();
    expect(screen.getByLabelText("What do you want to build?")).toHaveAccessibleDescription(
      "Describe what you want to build. Who will use it, and what should they be able to do? Plain words are fine.",
    );
    expect(api.changes()).toEqual([]);
  });

  test("points out only the field that is still empty", async ({ api }) => {
    api.serveWizard(catalogFixture(), emptyIdeaProject()).on("PATCH", "project/", applyingChanges(emptyIdeaProject()));
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("App name"), "Maple Street Bakery");
    await user.click(screen.getByRole("button", { name: "Continue" }));

    expect(screen.queryByText("Give your app a name.")).not.toBeInTheDocument();
    expect(screen.getByText("Describe what you want to build.")).toBeInTheDocument();
    expect(screen.getByLabelText("What do you want to build?")).toHaveFocus();
  });

  test("saves the name and description once typing pauses", async ({ api }) => {
    api.serveWizard(catalogFixture(), emptyIdeaProject()).on("PATCH", "project/", applyingChanges(emptyIdeaProject()));
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("App name"), "Bakery");

    await waitFor(() => {
      expect(api.changes()).toEqual([
        { method: "PATCH", path: "project/", body: { name: "Bakery", description: "" } },
      ]);
    });
  });

  test("keeps the typed text in the browser until the facilitator has saved it", async ({ api }) => {
    api.serveWizard(catalogFixture(), emptyIdeaProject()).on("PATCH", "project/", applyingChanges(emptyIdeaProject()));
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("App name"), "Bakery");

    expect(ideaDraftStore.read(PROJECT_ID)).toEqual({
      draft: { name: "Bakery", description: "" },
      bases: [{ name: "", description: "" }],
    });
    await waitFor(() => {
      expect(ideaDraftStore.read(PROJECT_ID)).toBeNull();
    });
    expect(api.changes()).toEqual([{ method: "PATCH", path: "project/", body: { name: "Bakery", description: "" } }]);
  });

  test.for<[string, object]>([
    [
      "kept in the browser",
      {
        draft: { name: "Maple Street Bakery", description: DESCRIPTION },
        bases: [
          { name: "", description: "" },
          { name: "Maple", description: "A website." },
        ],
      },
    ],
    [
      "kept in the browser with a single base",
      { draft: { name: "Maple Street Bakery", description: DESCRIPTION }, base: { name: "Maple", description: "A website." } },
    ],
  ])("shows and saves text %s while the facilitator still has a text it was based on", async ([, stored], { api }) => {
    const older = briefedProjectFixture({ step: "idea", name: "Maple", description: "A website." });
    localStorage.setItem(IDEA_DRAFT_KEY, JSON.stringify(stored));
    api.serveWizard(catalogFixture(), older).on("PATCH", "project/", applyingChanges(older));

    renderApp();

    expect(await screen.findByLabelText("App name")).toHaveValue("Maple Street Bakery");
    expect(screen.getByLabelText("What do you want to build?")).toHaveValue(DESCRIPTION);
    await waitFor(() => {
      expect(ideaDraftStore.read(PROJECT_ID)).toBeNull();
    });
    expect(api.changes()).toEqual([
      { method: "PATCH", path: "project/", body: { name: "Maple Street Bakery", description: DESCRIPTION } },
    ]);
  });

  test.for<[string, () => Project]>([
    ["that the facilitator already has", () => briefedProjectFixture({ step: "idea" })],
    [
      "once the facilitator has other text than it was based on",
      () => briefedProjectFixture({ step: "idea", description: GALLERY_DESCRIPTION }),
    ],
  ])("forgets text kept in the browser %s", async ([, facilitatorCopy], { api }) => {
    const project = facilitatorCopy();
    ideaDraftStore.write(PROJECT_ID, {
      draft: { name: "Maple Street Bakery", description: DESCRIPTION },
      bases: [
        { name: "Maple", description: "A website." },
        { name: "Maple Street", description: "A website." },
      ],
    });
    api.serveWizard(catalogFixture(), project);

    renderApp();

    expect(await screen.findByLabelText("App name")).toHaveValue(project.name);
    expect(screen.getByLabelText("What do you want to build?")).toHaveValue(project.description);
    expect(ideaDraftStore.read(PROJECT_ID)).toBeNull();
    await settle();
    expect(api.changes()).toEqual([]);
  });

  test("shows text saved elsewhere and sends nothing on leaving while nothing was typed", async ({ api }) => {
    const project = briefedProjectFixture({ step: "idea" });
    api.serveWizard(catalogFixture(), project);
    const { queryClient } = renderApp();
    const description = await screen.findByLabelText("What do you want to build?");

    api.on("GET", "project/", ok({ ...project, description: GALLERY_DESCRIPTION }));
    await act(() => queryClient.refetchQueries({ queryKey: queryKeys.project }));
    await waitFor(() => {
      expect(description).toHaveValue(GALLERY_DESCRIPTION);
    });
    hidePage();
    await settle();

    expect(ideaDraftStore.read(PROJECT_ID)).toBeNull();
    expect(api.changes()).toEqual([]);
  });

  test("shows text saved elsewhere once the typed text is saved", async ({ api }) => {
    const project = emptyIdeaProject();
    api.serveWizard(catalogFixture(), project).on("PATCH", "project/", applyingChanges(project));
    const { user, queryClient } = renderApp();
    await user.type(await screen.findByLabelText("App name"), "Bakery");
    await waitFor(() => {
      expect(ideaDraftStore.read(PROJECT_ID)).toBeNull();
    });

    api.on("GET", "project/", ok({ ...project, name: "Maple Street Bakery" }));
    await act(() => queryClient.refetchQueries({ queryKey: queryKeys.project }));

    await waitFor(() => {
      expect(screen.getByLabelText("App name")).toHaveValue("Maple Street Bakery");
    });
    expect(api.changes()).toEqual([{ method: "PATCH", path: "project/", body: { name: "Bakery", description: "" } }]);
  });

  test("keeps typed text the facilitator has not saved when its copy changes", async ({ api }) => {
    const project = emptyIdeaProject();
    api.serveWizard(catalogFixture(), project).on("PATCH", "project/", applyingChanges(project));
    const { queryClient } = renderApp();
    await screen.findByLabelText("App name");
    vi.useFakeTimers();

    typeName("Bakery");
    api.on("GET", "project/", ok({ ...project, name: "Maple Street Bakery" }));
    await act(() => queryClient.refetchQueries({ queryKey: queryKeys.project }));
    await act(() => vi.advanceTimersByTimeAsync(0));

    expect(screen.getByLabelText("App name")).toHaveValue("Bakery");
    expect(ideaDraftStore.read(PROJECT_ID)).toEqual({
      draft: { name: "Bakery", description: "" },
      bases: [{ name: "Maple Street Bakery", description: "" }],
    });
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    expect(ideaSaves(api)).toEqual([{ body: { name: "Bakery", description: "" }, keepalive: undefined }]);
  });

  test("keeps text typed after a save whose answer is still on its way when the page is reloaded", async ({ api }) => {
    const facilitator = facilitatorProject(briefedProjectFixture({ step: "idea", description: "" }));
    api
      .on("GET", "catalog/", ok(catalogFixture()))
      .on("GET", "project/", () => ok(facilitator.current))
      .once("PATCH", "project/", (request) => {
        facilitator.apply(request);
        return unanswered();
      })
      // The page-hide save reaches the facilitator only after the reloaded page has read the project.
      .once("PATCH", "project/", unanswered)
      .on("PATCH", "project/", (request) => {
        facilitator.apply(request);
        return ok(facilitator.current);
      });
    renderApp();
    await screen.findByLabelText("App name");
    vi.useFakeTimers();

    typeDescription("A bakery site");
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    typeDescription(GALLERY_DESCRIPTION);
    closePage();
    await act(() => vi.advanceTimersByTimeAsync(0));
    vi.useRealTimers();
    reloadPage();

    expect(await screen.findByLabelText("What do you want to build?")).toHaveValue(GALLERY_DESCRIPTION);
    await waitFor(() => {
      expect(facilitator.current.description).toBe(GALLERY_DESCRIPTION);
    });
    expect(ideaSaves(api)).toEqual([
      { body: { name: "Maple Street Bakery", description: "A bakery site" }, keepalive: undefined },
      { body: { name: "Maple Street Bakery", description: GALLERY_DESCRIPTION }, keepalive: true },
      { body: { name: "Maple Street Bakery", description: GALLERY_DESCRIPTION }, keepalive: undefined },
    ]);
  });

  test("keeps text typed after a save whose answer was lost when the page is reloaded", async ({ api }) => {
    const facilitator = facilitatorProject(briefedProjectFixture({ step: "idea", description: "" }));
    api
      .on("GET", "catalog/", ok(catalogFixture()))
      .on("GET", "project/", () => ok(facilitator.current))
      .once("PATCH", "project/", (request) => {
        facilitator.apply(request);
        throw new TypeError("Failed to fetch");
      })
      .on("PATCH", "project/", "offline");
    renderApp();
    await screen.findByLabelText("App name");
    vi.useFakeTimers();

    typeDescription("A bakery site");
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    typeDescription(GALLERY_DESCRIPTION);
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    closePage();
    await act(() => vi.advanceTimersByTimeAsync(0));
    vi.useRealTimers();
    api.on("PATCH", "project/", (request) => {
      facilitator.apply(request);
      return ok(facilitator.current);
    });
    reloadPage();

    expect(await screen.findByLabelText("What do you want to build?")).toHaveValue(GALLERY_DESCRIPTION);
    await waitFor(() => {
      expect(facilitator.current.description).toBe(GALLERY_DESCRIPTION);
    });
  });

  test("stops counting on a save that failed without an answer once a later save is applied", async ({ api }) => {
    const project = briefedProjectFixture({ step: "idea", description: "" });
    api
      .serveWizard(catalogFixture(), project)
      .once("PATCH", "project/", "offline")
      .on("PATCH", "project/", applyingChanges(project));
    renderApp();
    await screen.findByLabelText("App name");
    vi.useFakeTimers();

    typeDescription("A bakery site");
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    typeDescription(GALLERY_DESCRIPTION);
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    // The query cache hands the answer to the page in a timer.
    await act(() => vi.runOnlyPendingTimersAsync());
    typeName("Maple Street Bakery & Café");

    expect(ideaDraftStore.read(PROJECT_ID)).toEqual({
      draft: { name: "Maple Street Bakery & Café", description: GALLERY_DESCRIPTION },
      bases: [{ name: "Maple Street Bakery", description: GALLERY_DESCRIPTION }],
    });
  });

  test("sends the latest text last when the page is closed while earlier saves wait", async ({ api }) => {
    let answerFirstSave: (reply: FakeReply) => void = () => undefined;
    const project = emptyIdeaProject();
    api
      .serveWizard(catalogFixture(), project)
      .once("PATCH", "project/", () => new Promise<FakeReply>((resolve) => (answerFirstSave = resolve)))
      .on("PATCH", "project/", applyingChanges(project));
    renderApp();
    await screen.findByLabelText("App name");
    vi.useFakeTimers();

    typeName("Maple");
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    typeName("Maple Street");
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    typeName("Maple Street Bakery");
    closePage();
    answerFirstSave(ok({ ...project, name: "Maple" }));
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));

    expect(ideaSaves(api)).toEqual([
      { body: { name: "Maple", description: "" }, keepalive: undefined },
      { body: { name: "Maple Street Bakery", description: "" }, keepalive: true },
      { body: { name: "Maple Street Bakery", description: "" }, keepalive: undefined },
    ]);
  });

  test("sends a save still waiting for an earlier one at once when the page is hidden", async ({ api }) => {
    let answerFirstSave: (reply: FakeReply) => void = () => undefined;
    const project = emptyIdeaProject();
    api
      .serveWizard(catalogFixture(), project)
      .once("PATCH", "project/", () => new Promise<FakeReply>((resolve) => (answerFirstSave = resolve)))
      .on("PATCH", "project/", applyingChanges(project));
    renderApp();
    await screen.findByLabelText("App name");
    vi.useFakeTimers();

    typeName("Maple");
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    typeName("Maple Street");
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    hidePage();
    await act(() => vi.advanceTimersByTimeAsync(0));

    expect(ideaSaves(api)).toEqual([
      { body: { name: "Maple", description: "" }, keepalive: undefined },
      { body: { name: "Maple Street", description: "" }, keepalive: true },
    ]);
    answerFirstSave(ok({ ...project, name: "Maple" }));
    await act(() => vi.advanceTimersByTimeAsync(0));
  });

  test("sends the latest text again when an earlier save is answered after it", async ({ api }) => {
    let answerFirstSave: (reply: FakeReply) => void = () => undefined;
    const project = emptyIdeaProject();
    api
      .serveWizard(catalogFixture(), project)
      .once("PATCH", "project/", () => new Promise<FakeReply>((resolve) => (answerFirstSave = resolve)))
      .on("PATCH", "project/", applyingChanges(project));
    renderApp();
    await screen.findByLabelText("App name");
    vi.useFakeTimers();

    typeName("Maple");
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));
    typeName("Maple Street");
    hidePage();
    await act(() => vi.advanceTimersByTimeAsync(0));
    answerFirstSave(ok({ ...project, name: "Maple" }));
    await act(() => vi.advanceTimersByTimeAsync(0));
    showPage();
    hidePage();
    await act(() => vi.advanceTimersByTimeAsync(0));

    expect(screen.getByLabelText("App name")).toHaveValue("Maple Street");
    expect(ideaSaves(api)).toEqual([
      { body: { name: "Maple", description: "" }, keepalive: undefined },
      { body: { name: "Maple Street", description: "" }, keepalive: true },
      { body: { name: "Maple Street", description: "" }, keepalive: true },
    ]);
  });

  test.for<[string, () => void]>([
    ["closed", closePage],
    ["closed by a browser that fires only pagehide", closePageWithPageHideOnly],
    ["hidden", hidePage],
  ])("saves the latest text at once when the page is %s before typing pauses", async ([, leavePage], { api }) => {
    api.serveWizard(catalogFixture(), emptyIdeaProject()).on("PATCH", "project/", applyingChanges(emptyIdeaProject()));
    renderApp();
    const name = await screen.findByLabelText("App name");
    // user-event waits on timers that Vitest's fake timers hold, so the fields change directly.
    vi.useFakeTimers();

    fireEvent.change(name, { target: { value: "Maple Street Bakery" } });
    fireEvent.change(screen.getByLabelText("What do you want to build?"), { target: { value: "A shop site." } });
    leavePage();
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));

    const saves = api.requestsTo("PATCH", "project/").map(({ body, keepalive, headers }) => ({
      body,
      keepalive,
      csrfToken: headers.get("X-CSRFToken"),
    }));
    expect(saves).toEqual([
      { body: { name: "Maple Street Bakery", description: "A shop site." }, keepalive: true, csrfToken: CSRF_TOKEN },
    ]);
  });

  test.for<[string, () => void, () => void]>([
    ["shown again", hidePage, showPage],
    ["restored from the back-forward cache", closePageWithPageHideOnly, restorePageFromCache],
  ])("sends new text at once when the page is left after being %s", async ([, leavePage, returnToPage], { api }) => {
    api.serveWizard(catalogFixture(), emptyIdeaProject()).on("PATCH", "project/", applyingChanges(emptyIdeaProject()));
    renderApp();
    await screen.findByLabelText("App name");
    vi.useFakeTimers();

    typeName("Maple");
    leavePage();
    returnToPage();
    typeName("Maple Street");
    leavePage();
    await act(() => vi.advanceTimersByTimeAsync(AUTOSAVE_DELAY_MS));

    expect(ideaSaves(api)).toEqual([
      { body: { name: "Maple", description: "" }, keepalive: true },
      { body: { name: "Maple Street", description: "" }, keepalive: true },
    ]);
  });

  test("hands the brief to the factory and opens the interview", async ({ api }) => {
    const interviewProject = briefedProjectFixture({
      step: "interview",
      interview: interviewFixture({ status: "awaiting_reply" }),
    });
    api
      .serveWizard(catalogFixture(), emptyIdeaProject())
      .on("PATCH", "project/", applyingChanges(emptyIdeaProject()))
      .on("POST", "project/interview/", ok(interviewProject));
    const { user } = renderApp();

    await user.click(await screen.findByLabelText("App name"));
    await user.paste("Maple Street Bakery");
    await user.click(screen.getByLabelText("What do you want to build?"));
    await user.paste(DESCRIPTION);
    await user.click(screen.getByRole("button", { name: "Continue" }));

    expect(await screen.findByRole("heading", { level: 1, name: "A few questions before we build" })).toBeInTheDocument();
    expect(api.changes()).toEqual([
      { method: "PATCH", path: "project/", body: { name: "Maple Street Bakery", description: DESCRIPTION } },
      { method: "POST", path: "project/interview/", body: undefined },
    ]);
  });

  test.for<[string, { method: string; path: string; body: unknown }]>([
    ["Edit interview", { method: "POST", path: "project/interview/", body: undefined }],
    ["Review plan and cost", { method: "PATCH", path: "project/", body: { step: "review" } }],
  ])("saves the typed text before the brief card's %s button leaves the step", async ([button, move], { api }) => {
    const plan = proposal("A one-page site with opening hours.", true);
    const project = briefedProjectFixture({
      step: "idea",
      interview: interviewFixture({ status: "proposal", can_send: true, messages: [question("Any logo?"), plan] }),
      plan: planFixture({ message_id: plan.id }),
      can_review: true,
    });
    api
      .serveWizard(catalogFixture(), project)
      .on("PATCH", "project/", applyingChanges(project))
      .on("POST", "project/interview/", ok({ ...project, step: "interview" }));
    const { user } = renderApp();

    fireEvent.change(await screen.findByLabelText("What do you want to build?"), {
      target: { value: GALLERY_DESCRIPTION },
    });
    await user.click(screen.getByRole("button", { name: button }));

    await waitFor(() => {
      expect(api.changes()).toEqual([
        { method: "PATCH", path: "project/", body: { name: project.name, description: GALLERY_DESCRIPTION } },
        move,
      ]);
    });
  });

  test("keeps what was typed and allows another try when the factory is busy", async ({ api }) => {
    const project = briefedProjectFixture({ step: "idea" });
    api
      .serveWizard(catalogFixture(), project)
      .on("PATCH", "project/", applyingChanges(project))
      .once("POST", "project/interview/", {
        status: 503,
        body: { detail: "The factory is busy right now. Try again in a minute." },
      })
      .on("POST", "project/interview/", ok({ ...project, step: "interview" }));
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Continue" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The factory is busy right now. Try again in a minute.");
    expect(screen.getByLabelText("App name")).toHaveValue("Maple Street Bakery");
    expect(screen.getByLabelText("What do you want to build?")).toHaveValue(project.description);

    await user.click(screen.getByRole("button", { name: "Continue" }));

    expect(await screen.findByRole("heading", { level: 1, name: "A few questions before we build" })).toBeInTheDocument();
  });

  test("shows the facilitator's field errors next to the fields", async ({ api }) => {
    const project = briefedProjectFixture({ step: "idea" });
    api
      .serveWizard(catalogFixture(), project)
      .on("PATCH", "project/", { status: 400, body: { name: ["Ensure this field has no more than 120 characters."] } });
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Continue" }));

    expect(await screen.findByText("Ensure this field has no more than 120 characters.")).toBeInTheDocument();
    expect(screen.getByLabelText("App name")).toHaveAttribute("aria-invalid", "true");
    expect(api.requestsTo("POST", "project/interview/")).toEqual([]);
  });

  test("says how long to wait when the facilitator receives too many requests", async ({ api }) => {
    api.serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea" })).on("PATCH", "project/", {
      status: 429,
      body: { detail: "Request was throttled. Expected available in 3540 seconds." },
      headers: { "Retry-After": "3540" },
    });
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Continue" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The facilitator has received too many requests from your network. Try again in about 59 minutes.",
    );
  });

  test.for<[string, Partial<Project>, string]>([
    ["before the interview", {}, "Next: the factory asks a few questions"],
    [
      "during the interview",
      { interview: interviewFixture({ status: "question" }) },
      "Next: back to the interview. The factory will see what you changed.",
    ],
    [
      "after the factory closed the interview with a plan",
      { interview: interviewFixture({ status: "closed" }), plan: planFixture() },
      "Next: back to the interview. Your changes are added to the plan.",
    ],
    [
      "after the factory closed the interview without a plan",
      { interview: interviewFixture({ status: "closed" }) },
      "Next: back to the interview.",
    ],
  ])("says where Continue leads %s", async ([, overrides, hint], { api }) => {
    api.serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea", ...overrides }));

    renderApp();

    await screen.findByRole("button", { name: "Continue" });
    expect(screen.getByText(/^Next:/).textContent).toBe(hint);
  });

  test("limits the fields to the catalog's lengths", async ({ api }) => {
    api.serveWizard(catalogFixture(), emptyIdeaProject());

    renderApp();

    expect(await screen.findByLabelText("App name")).toHaveAttribute("maxlength", "120");
    expect(screen.getByLabelText("What do you want to build?")).toHaveAttribute("maxlength", "10000");
  });
});
