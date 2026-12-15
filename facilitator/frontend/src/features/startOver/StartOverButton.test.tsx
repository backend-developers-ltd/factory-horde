import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect } from "vitest";
import { ideaDraftStore } from "../../state/ideaDraftStore";
import {
  briefedProjectFixture,
  buildFixture,
  catalogFixture,
  completedBuildFixture,
  PROJECT_ID,
  projectFixture,
  PRIVATE_TOKEN,
} from "../../test/fixtures";
import { ok, type FakeReply } from "../../test/fakeApi";
import { hidePage } from "../../test/pageLifecycle";
import { renderApp, test } from "../../test/renderApp";

const DRAFT_KEY = `facilitator.chat-draft.${PROJECT_ID}`;

describe("start over", () => {
  test("explains what is discarded before anything happens", async ({ api }) => {
    api.serveWizard(catalogFixture(), briefedProjectFixture());
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Start over" }));

    const dialog = screen.getByRole("dialog", { name: "Start over?" });
    expect(dialog).toHaveTextContent(
      "Your answers, your conversation with the factory and its plan will be discarded. You can't undo this.",
    );
    expect(api.changes()).toEqual([]);
  });

  test("opens with the focus on keeping the draft", async ({ api }) => {
    api.serveWizard(catalogFixture(), briefedProjectFixture());
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Start over" }));

    const dialog = screen.getByRole("dialog", { name: "Start over?" });
    expect(within(dialog).getByRole("button", { name: "Keep working" })).toHaveFocus();
  });

  test("keeps the draft when the customer changes their mind", async ({ api }) => {
    api.serveWizard(catalogFixture(), briefedProjectFixture());
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Start over" }));
    await user.click(screen.getByRole("button", { name: "Keep working" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByLabelText("App name")).toHaveValue("Maple Street Bakery");
    expect(api.changes()).toEqual([]);
  });

  test("discards the draft and opens an empty wizard", async ({ api }) => {
    localStorage.setItem(DRAFT_KEY, "An unsent answer");
    api.serveWizard(catalogFixture(), briefedProjectFixture()).on("DELETE", "project/", { status: 204 });
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Start over" }));
    await user.click(screen.getByRole("button", { name: "Discard and start over" }));

    expect(await screen.findByRole("heading", { level: 1, name: "First, how technical are you?" })).toBeInTheDocument();
    expect(screen.getAllByRole("radio").some((radio) => (radio as HTMLInputElement).checked)).toBe(false);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.changes()).toEqual([{ method: "DELETE", path: "project/", body: undefined }]);
    expect(localStorage.getItem(DRAFT_KEY)).toBeNull();
  });

  test("forgets the name and description kept in the browser", async ({ api }) => {
    ideaDraftStore.write(PROJECT_ID, {
      draft: { name: "Maple Street Bakery", description: "A shop site." },
      bases: [{ name: "Maple", description: "" }],
    });
    api
      .serveWizard(catalogFixture(), briefedProjectFixture({ step: "app_type" }))
      .on("DELETE", "project/", { status: 204 });
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Start over" }));
    await user.click(screen.getByRole("button", { name: "Discard and start over" }));

    expect(await screen.findByRole("heading", { level: 1, name: "First, how technical are you?" })).toBeInTheDocument();
    expect(ideaDraftStore.read(PROJECT_ID)).toBeNull();
  });

  test("does not save text typed on step 3 into a new draft", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea" }))
      .on("PATCH", "project/", ok(briefedProjectFixture({ step: "idea" })))
      .on("DELETE", "project/", { status: 204 });
    const { user } = renderApp();

    fireEvent.change(await screen.findByLabelText("App name"), { target: { value: "Maple Street Bakery & Café" } });
    await user.click(screen.getByRole("button", { name: "Start over" }));
    await user.click(screen.getByRole("button", { name: "Discard and start over" }));

    expect(await screen.findByRole("heading", { level: 1, name: "First, how technical are you?" })).toBeInTheDocument();
    await waitFor(() => {
      expect(api.changes()).toEqual([{ method: "DELETE", path: "project/", body: undefined }]);
    });
  });

  test("does not send text typed on step 3 when the page is hidden while the draft is discarded", async ({ api }) => {
    let answerDiscard: (reply: FakeReply) => void = () => undefined;
    api
      .serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea" }))
      .on("PATCH", "project/", ok(briefedProjectFixture({ step: "idea" })))
      .on("DELETE", "project/", () => new Promise<FakeReply>((resolve) => (answerDiscard = resolve)));
    const { user } = renderApp();

    fireEvent.change(await screen.findByLabelText("App name"), { target: { value: "Maple Street Bakery & Café" } });
    await user.click(screen.getByRole("button", { name: "Start over" }));
    await user.click(screen.getByRole("button", { name: "Discard and start over" }));
    hidePage();
    answerDiscard({ status: 204 });

    expect(await screen.findByRole("heading", { level: 1, name: "First, how technical are you?" })).toBeInTheDocument();
    expect(api.changes()).toEqual([{ method: "DELETE", path: "project/", body: undefined }]);
  });

  test("clears the level chosen on step 1", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), projectFixture({ experience_level: "intermediate" }))
      .on("DELETE", "project/", { status: 204 });
    const { user } = renderApp();

    expect(await screen.findByRole("radio", { name: "Intermediate" })).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Start over" }));
    await user.click(screen.getByRole("button", { name: "Discard and start over" }));

    await waitFor(() => {
      expect(screen.queryByRole("button", { name: "Start over" })).not.toBeInTheDocument();
    });
    expect(screen.getAllByRole("radio").filter((radio) => (radio as HTMLInputElement).checked)).toEqual([]);
    expect(screen.getByRole("button", { name: "Continue" })).toBeDisabled();
  });

  test("tells the customer that a paid project stays reachable by its private link", async ({ api }) => {
    const paid = briefedProjectFixture({
      step: "build",
      locked: true,
      build: completedBuildFixture(),
      private_token: PRIVATE_TOKEN,
    });
    api.serveWizard(catalogFixture(), paid);
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Start over" }));

    const dialog = screen.getByRole("dialog", { name: "Start over?" });
    expect(dialog).toHaveTextContent(
      "The wizard starts again from the first step, and this project is no longer shown here. Your private link brings it back with its conversation, so keep it before you continue:",
    );
    expect(within(dialog).getByText(`${window.location.origin}/p/${PRIVATE_TOKEN}`)).toBeInTheDocument();
    expect(dialog).not.toHaveTextContent("will be discarded");
  });

  test("shows why the draft could not be discarded", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), briefedProjectFixture({ step: "build", build: buildFixture() }))
      .on("DELETE", "project/", "offline");
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Start over" }));
    await user.click(screen.getByRole("button", { name: "Discard and start over" }));

    expect(await within(screen.getByRole("dialog")).findByRole("alert")).toHaveTextContent(
      "We couldn't reach the facilitator. Check your connection and try again.",
    );
  });
});
