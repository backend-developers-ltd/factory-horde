import { screen, within } from "@testing-library/react";
import { describe, expect } from "vitest";
import type { Build, Project } from "../../api/types";
import {
  briefedProjectFixture,
  buildFixture,
  catalogFixture,
  completedBuildFixture,
  interviewFixture,
  planFixture,
  PRIVATE_TOKEN,
  versionFixture,
} from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";

const API_KEY = "sk-ant-api03-test-key";
const REQUEST = "Add a map under the contact section";
const VERSION_1 = versionFixture(1);
const VERSION_2 = versionFixture(2, { change_request: "Make the header navy", current: true });

function project(build: Build, overrides: Partial<Project> = {}): Project {
  return briefedProjectFixture({
    step: "build",
    locked: true,
    interview: interviewFixture({ status: "proposal" }),
    plan: planFixture(),
    build,
    versions: [VERSION_2, VERSION_1],
    can_change: true,
    private_token: PRIVATE_TOKEN,
    ...overrides,
  });
}

const atVersion2 = () =>
  project(completedBuildFixture({ share_token: VERSION_2.share_token, version: 2, change_request: VERSION_2.change_request }));

const change = (overrides: Partial<Build>) => buildFixture({ share_token: "change-share-token", change_request: REQUEST, ...overrides });

describe("step 6: changing a finished build", () => {
  test("sends the change with the key and clears the key after an error", async ({ api }) => {
    api.serveWizard(catalogFixture(), atVersion2()).on("POST", "project/changes/", {
      status: 502,
      body: { detail: "The factory is offline." },
    });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("What should change?"), REQUEST);
    await user.type(screen.getByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Make the change" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The factory is offline.");
    expect(api.changes()).toEqual([
      {
        method: "POST",
        path: "project/changes/",
        body: { text: REQUEST, base: VERSION_2.share_token, payment_method: "byok", api_key: API_KEY },
      },
    ]);
    expect(screen.getByLabelText("What should change?")).toHaveValue(REQUEST);
    expect(screen.getByLabelText("API key")).toHaveValue("");
  });

  test("shows the change under way with the current version still at hand", async ({ api }) => {
    api.serveWizard(catalogFixture(), project(change({ status: "running" }), { can_change: false }));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "Your change is being made" });
    expect(screen.getByRole("region", { name: "You asked for" })).toHaveTextContent(REQUEST);
    const site = screen.getByRole("region", { name: "Your website" });
    expect(within(site).getByRole("link", { name: "Open your website" })).toHaveAttribute("href", VERSION_2.site_url);
    expect(screen.getByRole("link", { name: "Download maple-street-bakery.zip" })).toHaveAttribute(
      "href",
      VERSION_2.archive?.download_url,
    );
    expect(screen.queryByRole("region", { name: "Change something" })).not.toBeInTheDocument();
  });

  test("shows a failed change with the request kept and the key empty", async ({ api }) => {
    api.serveWizard(catalogFixture(), project(change({ status: "failed", error: "no result within 60 min" })));

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "The change was not made" });
    expect(screen.getByRole("region", { name: "The change was not made" })).toHaveTextContent(
      "no result within 60 minNothing changed: version 2 is still the current one. You can ask again below.",
    );
    const card = screen.getByRole("region", { name: "Change something" });
    expect(within(card).getByLabelText("What should change?")).toHaveValue(REQUEST);
    expect(within(card).getByLabelText("API key")).toHaveValue("");
  });

  test("lists the versions newest first with their links", async ({ api }) => {
    api.serveWizard(catalogFixture(), atVersion2());

    renderApp();

    const list = await screen.findByRole("region", { name: "Versions" });
    expect(
      within(list)
        .getAllByRole("link")
        .map((link) => `${link.getAttribute("aria-label") ?? ""} → ${link.getAttribute("href") ?? ""}`),
    ).toEqual([
      "Open version 2 → /api/v0/project/builds/version-2/site/",
      "Download the ZIP of version 2 → /api/v0/builds/version-2-share-token/archive/",
      "Open version 1 → /api/v0/project/builds/version-1/site/",
      "Download the ZIP of version 1 → /api/v0/builds/version-1-share-token/archive/",
    ]);
  });

  test("offers the private link first, then the share link", async ({ api }) => {
    api.serveWizard(catalogFixture(), atVersion2());

    renderApp();

    const card = await screen.findByRole("region", { name: "Save it now" });
    expect(within(card).getAllByRole<HTMLInputElement>("textbox").map((field) => field.value)).toEqual([
      `${window.location.origin}/p/${PRIVATE_TOKEN}`,
      `${window.location.origin}/b/${VERSION_2.share_token}`,
    ]);
  });
});
