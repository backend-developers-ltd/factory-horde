import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect } from "vitest";
import { ok, type FakeReply } from "../../test/fakeApi";
import { briefedProjectFixture, catalogFixture, completedBuildFixture, scoresFixture } from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";
import { setViewport } from "../../test/viewport";

describe("wizard page", () => {
  test("asks for the catalog and the project at the same time", async ({ api }) => {
    let answerCatalog: (reply: FakeReply) => void = () => undefined;
    api
      .on("GET", "catalog/", () => new Promise<FakeReply>((resolve) => (answerCatalog = resolve)))
      .on("GET", "project/", ok(null));
    renderApp();

    await waitFor(() => {
      expect(api.requests.map((request) => `${request.method} ${request.path}`)).toEqual([
        "GET catalog/",
        "GET project/",
      ]);
    });
    answerCatalog(ok(catalogFixture()));

    expect(await screen.findByRole("heading", { level: 1, name: "First, how technical are you?" })).toBeInTheDocument();
  });

  test("opens a blank draft at step 1 when the session has no project", async ({ api }) => {
    api.serveWizard(catalogFixture(), null);

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "First, how technical are you?" });
    expect(screen.getByText("Step 1 of 6")).toBeInTheDocument();
    expect(screen.getByText(/About you$/, { selector: ".step-progress__label" })).toBeInTheDocument();
    expect(screen.getAllByRole("radio").filter((radio) => (radio as HTMLInputElement).checked)).toEqual([]);
    expect(screen.queryByRole("button", { name: "Start over" })).not.toBeInTheDocument();
  });

  test("resumes the step and the answers stored in the project", async ({ api }) => {
    api.serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea" }));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "What should we build?" });
    expect(screen.getByText("Step 3 of 6")).toBeInTheDocument();
    expect(screen.getByLabelText("App name")).toHaveValue("Maple Street Bakery");
    expect(screen.getByLabelText("What do you want to build?")).toHaveValue(
      "A simple website for my bakery, so people can see what we sell and when we're open.",
    );
  });

  test.for([
    ["the first step", null],
    ["the build", briefedProjectFixture({ step: "build", build: completedBuildFixture() })],
  ] as const)("leads back to the scores from %s", async ([, project], { api }) => {
    api.serveWizard(catalogFixture(), project).on("GET", "scores/", ok(scoresFixture()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("link", { name: "Back to the scores" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Factories that build apps" })).toBeInTheDocument();
  });

  test("shows the header with the saved notice and Start over on desktop", async ({ api }) => {
    api.serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea" }));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "What should we build?" });
    const header = screen.getByRole("banner");
    expect(within(header).getByRole("link", { name: "FactoryHorde" })).toHaveAttribute("href", "/");
    expect(within(header).getByText("Progress saved on this device")).toBeInTheDocument();
    expect(within(header).getByRole("button", { name: "Start over" })).toBeInTheDocument();
    expect(screen.queryByRole("contentinfo")).not.toBeInTheDocument();
  });

  test("moves the saved notice to the footer on phones", async ({ api }) => {
    setViewport("mobile");
    api.serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea" }));

    renderApp();

    const footer = await screen.findByRole("contentinfo");
    expect(within(footer).getByText("Progress saved on this device")).toBeInTheDocument();
    expect(within(screen.getByRole("banner")).queryByText("Progress saved on this device")).not.toBeInTheDocument();
  });

  test("explains a failed load and loads again on request", async ({ api }) => {
    api.once("GET", "catalog/", { status: 503, body: { detail: "The facilitator is restarting." } });
    api.serveWizard(catalogFixture(), null);
    const { user } = renderApp();

    expect(await screen.findByRole("alert")).toHaveTextContent("The facilitator is restarting.");
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("heading", { level: 1, name: "First, how technical are you?" })).toBeInTheDocument();
  });

  test("loads both again when the catalog and the project failed", async ({ api }) => {
    api
      .once("GET", "catalog/", { status: 503, body: { detail: "The facilitator is restarting." } })
      .once("GET", "project/", "offline")
      .serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea" }));
    const { user, queryClient } = renderApp();

    await waitFor(() => {
      expect(queryClient.getQueryCache().getAll().map((query) => [query.queryKey, query.state.status])).toEqual([
        [["catalog"], "error"],
        [["project"], "error"],
      ]);
    });
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("heading", { level: 1, name: "What should we build?" })).toBeInTheDocument();
    expect(api.requests.map((request) => `${request.method} ${request.path}`)).toEqual([
      "GET catalog/",
      "GET project/",
      "GET catalog/",
      "GET project/",
    ]);
  });

  test("keeps the project request after a failed project load", async ({ api }) => {
    api.on("GET", "catalog/", ok(catalogFixture()));
    api.once("GET", "project/", "offline");
    api.on("GET", "project/", ok(briefedProjectFixture({ step: "idea" })));
    const { user } = renderApp();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "We couldn't reach the facilitator. Check your connection and try again.",
    );
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("heading", { level: 1, name: "What should we build?" })).toBeInTheDocument();
  });
});
