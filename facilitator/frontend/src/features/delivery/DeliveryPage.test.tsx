import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, vi } from "vitest";
import { BUILD_POLL_MS } from "../../state/polling";
import { ok } from "../../test/fakeApi";
import { buildFixture, catalogFixture, completedBuildFixture, SHARE_TOKEN } from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";

const PATH = `/b/${SHARE_TOKEN}`;
const BUILD_PATH = `builds/${SHARE_TOKEN}/`;

afterEach(() => {
  vi.useRealTimers();
});

describe("delivery page", () => {
  test("shows the build under a header with only the logo", async ({ api }) => {
    api.on("GET", "catalog/", ok(catalogFixture())).on("GET", BUILD_PATH, ok(completedBuildFixture()));

    renderApp(PATH);

    await screen.findByRole("heading", { level: 1, name: "Your app is ready" });
    const header = screen.getByRole("banner");
    expect(within(header).getByRole("link", { name: "FactoryHorde" })).toHaveAttribute("href", "/");
    expect(within(header).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByText("Progress saved on this device")).not.toBeInTheDocument();
    expect(screen.queryByText(/Step \d of 6/)).not.toBeInTheDocument();
  });

  test("offers no website, versions, changes or private link", async ({ api }) => {
    api.on("GET", "catalog/", ok(catalogFixture())).on("GET", BUILD_PATH, ok(completedBuildFixture()));

    renderApp(PATH);

    await screen.findByRole("heading", { level: 1, name: "Your app is ready" });
    expect(screen.getByLabelText("Link to this page")).toHaveValue(`${window.location.origin}${PATH}`);
    expect(screen.queryByLabelText("Private link")).not.toBeInTheDocument();
    for (const name of ["Your website", "Change something", "Versions"]) {
      expect(screen.queryByRole("region", { name })).not.toBeInTheDocument();
    }
  });

  test("shows the working production line of a running build", async ({ api }) => {
    api.on("GET", "catalog/", ok(catalogFixture())).on("GET", BUILD_PATH, ok(buildFixture({ status: "running" })));

    renderApp(PATH);

    await screen.findByRole("heading", { level: 1, name: "Your app is being built" });
    expect(document.querySelector(".production-line")).toHaveClass("production-line--working");
  });

  test("lets anyone with the link download the app and read how to run it", async ({ api }) => {
    api.on("GET", "catalog/", ok(catalogFixture())).on("GET", BUILD_PATH, ok(completedBuildFixture()));

    renderApp(PATH);

    expect(await screen.findByRole("link", { name: "Download maple-street-bakery.zip" })).toHaveAttribute(
      "href",
      `/api/v0/builds/${SHARE_TOKEN}/archive/`,
    );
    expect(screen.getByRole("region", { name: "How to run it" })).toHaveTextContent("Unzip the file.");
    expect(screen.getByLabelText("Link to this page")).toHaveValue(`${window.location.origin}${PATH}`);
    expect(screen.getByText("Static website")).toBeInTheDocument();
  });

  test("names the factory that built the app", async ({ api }) => {
    api.on("GET", "catalog/", ok(catalogFixture())).on("GET", BUILD_PATH, ok(completedBuildFixture()));

    renderApp(PATH);

    const facts = await screen.findByRole("region", { name: "What was built" });
    expect(within(facts).getByText("Built by").nextElementSibling).toHaveTextContent(
      "5F3x…9aB · fh-miner-pipeline@1a2b3c…",
    );
  });

  test("tells anyone with the link what paid for the build", async ({ api }) => {
    const build = completedBuildFixture({ paid_with: "subscription_token" });
    api.on("GET", "catalog/", ok(catalogFixture())).on("GET", BUILD_PATH, ok(build));

    renderApp(PATH);

    const facts = await screen.findByRole("region", { name: "What was built" });
    expect(within(facts).getByText("Paid with").nextElementSibling).toHaveTextContent("A Claude subscription");
  });

  test("opens the plan at its title rather than at its first link", async ({ api }) => {
    const build = completedBuildFixture({ specification: "Opening hours, and a [map](https://example.com/map)." });
    api.on("GET", "catalog/", ok(catalogFixture())).on("GET", BUILD_PATH, ok(build));
    const { user } = renderApp(PATH);

    await user.click(await screen.findByRole("button", { name: "View the plan" }));

    const dialog = screen.getByRole("dialog", { name: "Maple Street Bakery" });
    expect(within(dialog).getByRole("heading", { name: "Maple Street Bakery" })).toHaveFocus();
  });

  test("never asks for the session's project or its conversation", async ({ api }) => {
    api.on("GET", "catalog/", ok(catalogFixture())).on("GET", BUILD_PATH, ok(completedBuildFixture()));

    renderApp(PATH);

    await screen.findByRole("heading", { level: 1, name: "Your app is ready" });
    expect(api.requests.map((request) => request.path).sort()).toEqual([BUILD_PATH, "catalog/"]);
    expect(screen.queryByRole("button", { name: "Read the conversation" })).not.toBeInTheDocument();
  });

  test("shows a failed build without a way to order it again", async ({ api }) => {
    api
      .on("GET", "catalog/", ok(catalogFixture()))
      .on("GET", BUILD_PATH, ok(buildFixture({ status: "failed", error: "The AI provider rejected the API key." })));

    renderApp(PATH);

    expect(await screen.findByText("The AI provider rejected the API key.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Back to/ })).not.toBeInTheDocument();
  });

  test("explains a link that leads to no build", async ({ api }) => {
    api
      .on("GET", "catalog/", ok(catalogFixture()))
      .on("GET", BUILD_PATH, { status: 404, body: { detail: "Not found." } });

    renderApp(PATH);

    expect(
      await screen.findByRole("heading", { level: 1, name: "This link doesn’t lead to a build" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Describe a new app" })).toHaveAttribute("href", "/try");
  });

  test("keeps the build up to date until it ends", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api
      .on("GET", "catalog/", ok(catalogFixture()))
      .once("GET", BUILD_PATH, ok(buildFixture({ status: "running", status_known: false })))
      .on("GET", BUILD_PATH, ok(completedBuildFixture()));
    renderApp(PATH);
    await screen.findByRole("heading", { level: 1, name: "The build’s state is unknown right now" });

    await act(() => vi.advanceTimersByTimeAsync(BUILD_POLL_MS));

    expect(await screen.findByRole("heading", { level: 1, name: "Your app is ready" })).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(BUILD_POLL_MS * 3));
    expect(api.requestsTo("GET", BUILD_PATH)).toHaveLength(2);
  });
});
