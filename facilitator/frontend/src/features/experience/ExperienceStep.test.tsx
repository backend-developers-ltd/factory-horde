import { screen, within } from "@testing-library/react";
import { describe, expect } from "vitest";
import { applyingChanges } from "../../test/fakeApi";
import { catalogFixture, projectFixture } from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";

const EXAMPLES_TITLE = "You’ll get questions like these";

describe("step 1: about you", () => {
  test("offers each level with who it is meant for", async ({ api }) => {
    api.serveWizard(catalogFixture(), null);

    renderApp();

    const layman = await screen.findByRole("radio", { name: "Layman" });
    expect(layman).toHaveAccessibleDescription(
      "I know what I want, not how it gets built. Plain words, please. Little or no technical experience · shop owner, office manager",
    );
    expect(screen.getAllByRole("radio").map((radio) => radio.getAttribute("value"))).toEqual([
      "layman",
      "intermediate",
      "expert",
    ]);
  });

  test("keeps Continue disabled until a level is chosen", async ({ api }) => {
    api.serveWizard(catalogFixture(), null).on("PATCH", "project/", applyingChanges(projectFixture()));
    const { user } = renderApp();

    const continueButton = await screen.findByRole("button", { name: "Continue" });
    expect(continueButton).toBeDisabled();

    await user.click(screen.getByRole("radio", { name: "Expert" }));

    expect(continueButton).toBeEnabled();
  });

  test("shows the example questions of the chosen level only", async ({ api }) => {
    api.serveWizard(catalogFixture(), null).on("PATCH", "project/", applyingChanges(projectFixture()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("radio", { name: "Layman" }));

    const examples = screen.getByRole("list", { name: EXAMPLES_TITLE });
    expect(within(examples).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "What should a visitor be able to do on your site?",
      "Do you have a logo or photos you'd like to use?",
      "Should people be able to contact you from the site?",
    ]);
  });

  test("replaces the previous choice with a new one", async ({ api }) => {
    api.serveWizard(catalogFixture(), null).on("PATCH", "project/", applyingChanges(projectFixture()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("radio", { name: "Layman" }));
    await user.click(screen.getByRole("radio", { name: "Intermediate" }));

    expect(screen.getByRole("radio", { name: "Layman" })).not.toBeChecked();
    expect(screen.getByRole("radio", { name: "Intermediate" })).toBeChecked();
    expect(screen.queryByText("What should a visitor be able to do on your site?")).not.toBeInTheDocument();
    expect(screen.getByText("Which pages should the site have?")).toBeInTheDocument();
  });

  test("saves the choice at once and stores it with the next step on Continue", async ({ api }) => {
    api.serveWizard(catalogFixture(), null).on("PATCH", "project/", applyingChanges(projectFixture()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("radio", { name: "Layman" }));
    await user.click(screen.getByRole("button", { name: "Continue" }));

    expect(await screen.findByRole("heading", { level: 1, name: "What kind of app do you need?" })).toBeInTheDocument();
    expect(api.changes()).toEqual([
      { method: "PATCH", path: "project/", body: { experience_level: "layman" } },
      { method: "PATCH", path: "project/", body: { experience_level: "layman", step: "app_type" } },
    ]);
  });

  test("keeps focus on the chosen level when the first choice creates the project", async ({ api }) => {
    api.serveWizard(catalogFixture(), null).on("PATCH", "project/", applyingChanges(projectFixture()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("radio", { name: "Layman" }));

    expect(await screen.findByRole("button", { name: "Start over" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "Layman" })).toHaveFocus();
  });

  test("shows the level saved earlier as chosen", async ({ api }) => {
    api.serveWizard(catalogFixture(), projectFixture({ experience_level: "expert" }));

    renderApp();

    expect(await screen.findByRole("radio", { name: "Expert" })).toBeChecked();
    expect(screen.getByText("Which framework and hosting target do you prefer?")).toBeInTheDocument();
  });
});
