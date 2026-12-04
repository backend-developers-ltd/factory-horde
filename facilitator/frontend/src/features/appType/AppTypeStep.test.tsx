import { screen } from "@testing-library/react";
import { describe, expect } from "vitest";
import { applyingChanges } from "../../test/fakeApi";
import { catalogFixture, projectFixture } from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";

const appTypeStepProject = () => projectFixture({ step: "app_type", experience_level: "layman" });

describe("step 2: app type", () => {
  test("explains each app type in plain words", async ({ api }) => {
    api.serveWizard(catalogFixture(), appTypeStepProject());

    renderApp();

    expect(await screen.findByRole("radio", { name: "Static website" })).toHaveAccessibleDescription(
      "Pages that show information, like a menu, opening hours or a portfolio. No logins or stored data.",
    );
    expect(screen.getByRole("radio", { name: "Full-stack web app" })).toHaveAccessibleDescription(
      "An app where people sign in, enter data and see it saved, like a booking or inventory tool.",
    );
  });

  test("keeps Continue disabled until a type is chosen", async ({ api }) => {
    api.serveWizard(catalogFixture(), appTypeStepProject());

    renderApp();

    expect(await screen.findByRole("button", { name: "Continue" })).toBeDisabled();
  });

  test("allows one type at a time and moves on to the name and idea", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), appTypeStepProject())
      .on("PATCH", "project/", applyingChanges(appTypeStepProject()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("radio", { name: "Static website" }));
    await user.click(screen.getByRole("radio", { name: "Full-stack web app" }));
    expect(screen.getByRole("radio", { name: "Static website" })).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "Continue" }));

    expect(await screen.findByRole("heading", { level: 1, name: "What should we build?" })).toBeInTheDocument();
    expect(api.changes().at(-1)).toEqual({
      method: "PATCH",
      path: "project/",
      body: { app_type: "full_stack_web_app", step: "idea" },
    });
  });
});
