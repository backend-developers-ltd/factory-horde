import { screen, within } from "@testing-library/react";
import { describe, expect } from "vitest";
import type { Project } from "../../api/types";
import { applyingChanges, ok } from "../../test/fakeApi";
import {
  answer,
  briefedProjectFixture,
  buildFixture,
  catalogFixture,
  finishRequest,
  interviewFixture,
  planFixture,
  projectFixture,
  proposal,
  question,
  refusal,
} from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";
import { setViewport } from "../../test/viewport";

const firstQuestion = question("What should a visitor be able to do on the site?");
const firstAnswer = answer("Check our opening hours and see today's offer.");

function interviewProject(overrides: Partial<Project> = {}): Project {
  return briefedProjectFixture({
    step: "interview",
    interview: interviewFixture({
      status: "question",
      can_send: true,
      can_finish: true,
      messages: [firstQuestion, firstAnswer, question("Do you have a logo?")],
    }),
    ...overrides,
  });
}

function briefCard(): HTMLElement {
  return screen.getByRole("region", { name: "Your brief" });
}

function section(label: string): HTMLElement {
  return within(briefCard()).getByRole("heading", { name: label }).closest("li") as HTMLElement;
}

describe("your brief", () => {
  test("fills in as the customer goes and marks the current step", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject());

    renderApp();

    await screen.findByRole("region", { name: "Your brief" });
    expect(section("About you").textContent).toBe("About youEditLayman");
    expect(section("App type").textContent).toBe("App typeEditStatic website");
    expect(section("Name and idea").textContent).toBe(
      "Name and ideaEditMaple Street BakeryA simple website for my bakery, so people can see what we sell and when we're open.",
    );
    expect(within(section("Interview")).getByText("Now")).toBeInTheDocument();
    expect(within(section("Interview")).getByText(firstQuestion.text)).toBeInTheDocument();
    expect(within(section("Interview")).getByText(firstAnswer.text)).toBeInTheDocument();
    expect(section("Plan and cost")).toHaveTextContent("Step 5");
  });

  test("lists the changes asked for after a plan with the answers", async ({ api }) => {
    const current = proposal("A one-page site with opening hours and today's offer.", true);
    const project = interviewProject({
      interview: interviewFixture({
        status: "proposal",
        can_send: true,
        messages: [
          firstQuestion,
          firstAnswer,
          proposal("A one-page site with opening hours.", false),
          answer("Add today's offer, please."),
          current,
        ],
      }),
      plan: planFixture({ message_id: current.id }),
      can_review: true,
    });
    api.serveWizard(catalogFixture(), project);

    renderApp();

    await screen.findByRole("region", { name: "Your brief" });
    expect(section("Interview").textContent).toBe(
      "InterviewNow" +
        "What should a visitor be able to do on the site?Check our opening hours and see today's offer." +
        "Your change to the planAdd today's offer, please.",
    );
  });

  test("says when the plan was asked for without answers and which message it left out", async ({ api }) => {
    const current = proposal("A one-page site with opening hours.", true);
    const project = interviewProject({
      interview: interviewFixture({
        status: "closed",
        messages: [
          firstQuestion,
          finishRequest(),
          current,
          answer("Please refuse to continue now."),
          refusal("I can't take more changes."),
        ],
      }),
      plan: planFixture({ message_id: current.id }),
      can_review: true,
    });
    api.serveWizard(catalogFixture(), project);

    renderApp();

    await screen.findByRole("region", { name: "Your brief" });
    expect(section("Interview").textContent).toBe(
      "InterviewNow" +
        "You asked for the plan without answering any questions." +
        "Not added to the plan: the factory closed the interviewPlease refuse to continue now.",
    );
  });

  test("shows a blank brief before anything is chosen", async ({ api }) => {
    api.serveWizard(catalogFixture(), null);

    renderApp();

    await screen.findByRole("region", { name: "Your brief" });
    expect(within(section("About you")).getByText("Now")).toBeInTheDocument();
    expect(["App type", "Name and idea", "Interview", "Plan and cost"].map((label) => section(label).textContent)).toEqual([
      "App typeStep 2",
      "Name and ideaStep 3",
      "InterviewStep 4",
      "Plan and costStep 5",
    ]);
  });

  test.for<[string, string]>([
    ["about you", "experience"],
    ["app type", "app_type"],
    ["name and idea", "idea"],
  ])("goes back to change the %s", async ([label, step], { api }) => {
    api.serveWizard(catalogFixture(), interviewProject()).on("PATCH", "project/", applyingChanges(interviewProject()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: `Edit ${label}` }));

    expect(api.changes()).toEqual([{ method: "PATCH", path: "project/", body: { step } }]);
  });

  test("returns to the interview through the factory's brief check", async ({ api }) => {
    const reviewProject = interviewProject({ step: "idea" });
    api
      .serveWizard(catalogFixture(), reviewProject)
      .on("POST", "project/interview/", ok(interviewProject()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Edit interview" }));

    expect(await screen.findByRole("heading", { level: 1, name: "A few questions before we build" })).toBeInTheDocument();
    expect(api.changes()).toEqual([{ method: "POST", path: "project/interview/", body: undefined }]);
  });

  test("shows why a step cannot be opened", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), interviewProject({ step: "idea" }))
      .on("POST", "project/interview/", {
        status: 409,
        body: { detail: "Wait for the factory's reply before continuing." },
      });
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Edit interview" }));

    expect(await within(briefCard()).findByRole("alert")).toHaveTextContent(
      "Wait for the factory's reply before continuing.",
    );
  });

  test("locks the level and the app type once the factory closed the interview", async ({ api }) => {
    const closed = interviewProject({
      interview: interviewFixture({ status: "closed", messages: [firstQuestion, firstAnswer] }),
    });
    api.serveWizard(catalogFixture(), closed);

    renderApp();

    const editLevel = await screen.findByRole("button", { name: "Edit about you" });
    expect(editLevel).toBeDisabled();
    expect(editLevel).toHaveAccessibleDescription("The factory has closed the interview, so this can't change any more.");
    expect(screen.getByRole("button", { name: "Edit app type" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Edit name and idea" })).toBeEnabled();
  });

  test("hides every way back once the build is paid for", async ({ api }) => {
    setViewport("mobile");
    const paid = interviewProject({ step: "build", locked: true, plan: planFixture(), build: buildFixture() });
    api.serveWizard(catalogFixture(), paid);
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: /Your brief/ }));

    const sections = screen.getByRole("list", { name: "Sections of your brief" });
    expect(within(sections).getByText("Static website")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Edit/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Review/ })).not.toBeInTheDocument();
  });

  test("folds into a bar that counts the filled sections on phones", async ({ api }) => {
    setViewport("mobile");
    api.serveWizard(catalogFixture(), interviewProject({ step: "review", plan: planFixture(), can_review: true }));
    const { user } = renderApp();

    const toggle = await screen.findByRole("button", { name: "Your brief 4 of 5 filled" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("button", { name: "Edit about you" })).not.toBeInTheDocument();

    await user.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("button", { name: "Edit about you" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Your brief" })).not.toBeInTheDocument();
  });

  test("counts a blank draft as nothing filled", async ({ api }) => {
    setViewport("mobile");
    api.serveWizard(catalogFixture(), projectFixture());

    renderApp();

    expect(await screen.findByRole("button", { name: "Your brief 0 of 5 filled" })).toBeInTheDocument();
  });
});
