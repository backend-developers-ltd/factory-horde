import { act, screen, within } from "@testing-library/react";
import { createElement } from "react";
import type * as ReactMarkdownModule from "react-markdown";
import { afterEach, describe, expect, vi } from "vitest";
import type { Interview, InterviewOption, Project } from "../../api/types";
import { INTERVIEW_POLL_MS } from "../../state/polling";
import { applyingChanges, ok } from "../../test/fakeApi";
import {
  answer,
  briefChange,
  briefedProjectFixture,
  catalogFixture,
  interviewFixture,
  planFixture,
  PROJECT_ID,
  proposal,
  question,
  questionWithOptions,
  refusal,
} from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";

const markdownRenders = vi.hoisted(() => ({ count: 0 }));

// Counts how often markdown is parsed; the rendering itself stays real.
vi.mock("react-markdown", async (importOriginal) => {
  const actual = await importOriginal<typeof ReactMarkdownModule>();
  return {
    ...actual,
    default: (options: ReactMarkdownModule.Options) => {
      markdownRenders.count += 1;
      return createElement(actual.default, options);
    },
  };
});

const DRAFT_KEY = `facilitator.chat-draft.${PROJECT_ID}`;

const firstQuestion = question("What should a visitor be able to do on the site?");
const firstAnswer = answer("Check our opening hours and see today's offer.");
const latestQuestion = question("Do you have a logo or photos you'd like to use?", [
  "Yes, I'll describe them",
  "No, pick something that fits",
  "Skip this one",
]);

const warm: InterviewOption = {
  label: "Warm and handmade",
  description: "Calm and homely, like the sign of an old bakery.",
  image_url: "/api/v0/project/interview/options/11/image/",
};
const clean: InterviewOption = {
  label: "Clean and modern",
  description: null,
  image_url: "/api/v0/project/interview/options/12/image/",
};
const plain: InterviewOption = { label: "Plain", description: "Just text, no pictures.", image_url: null };
const looksQuestion = questionWithOptions(
  "Which of these feels most like your bakery?",
  ["Warm and handmade", "Clean and modern", "Plain", "Show me others"],
  [warm, clean, plain],
);

function interviewProject(interview: Partial<Interview> = {}, overrides: Partial<Project> = {}): Project {
  return briefedProjectFixture({
    step: "interview",
    interview: interviewFixture({
      status: "question",
      can_send: true,
      can_finish: true,
      messages: [firstQuestion, firstAnswer, latestQuestion],
      ...interview,
    }),
    ...overrides,
  });
}

const awaitingProject = () =>
  interviewProject({ status: "awaiting_reply", can_send: false, can_finish: false });

function chatLog(): HTMLElement {
  return screen.getByRole("log", { name: "Conversation with the factory" });
}

function chatEntries(): string[] {
  return Array.from(chatLog().children, (entry) => entry.textContent);
}

afterEach(() => {
  vi.useRealTimers();
});

describe("step 4: interview", () => {
  test("shows the whole conversation in order", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject());

    renderApp();

    await screen.findByRole("heading", { level: 1, name: "A few questions before we build" });
    expect(chatEntries()).toEqual([
      "The factory: What should a visitor be able to do on the site?",
      "You: Check our opening hours and see today's offer.",
      "The factory: Do you have a logo or photos you'd like to use?",
    ]);
  });

  test("announces new messages to screen readers", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject());

    renderApp();

    expect(await screen.findByRole("log")).toHaveAttribute("aria-live", "polite");
  });

  test("shows the latest question in bold", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject());

    renderApp();

    await screen.findByRole("log");
    expect(within(chatLog()).getByText(latestQuestion.text).tagName).toBe("STRONG");
    expect(within(chatLog()).getByText(firstQuestion.text).tagName).toBe("P");
  });

  test("sends a suggested answer when it is picked", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), interviewProject())
      .on("POST", "project/interview/messages/", ok(awaitingProject()));
    const { user } = renderApp();

    const suggestions = await screen.findByRole("group", { name: "Suggested answers" });
    expect(within(suggestions).getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Yes, I'll describe them",
      "No, pick something that fits",
      "Skip this one",
    ]);
    await user.click(within(suggestions).getByRole("button", { name: "Skip this one" }));

    expect(api.changes()).toEqual([
      { method: "POST", path: "project/interview/messages/", body: { text: "Skip this one" } },
    ]);
    expect(await screen.findByText(/The factory is preparing its reply/)).toBeInTheDocument();
  });

  test("shows the latest question's options as cards, and the other suggestions as chips", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject({ messages: [firstQuestion, firstAnswer, looksQuestion] }));

    renderApp();

    const cards = await screen.findByRole("list", { name: "Choices" });
    expect(within(cards).getAllByRole("listitem").map((card) => card.textContent)).toEqual([
      "Warm and handmadeCalm and homely, like the sign of an old bakery.Choose",
      "Clean and modernChoose",
      "PlainJust text, no pictures.Choose",
    ]);
    expect(within(cards).getAllByRole("button").map((button) => button.getAttribute("aria-label"))).toEqual([
      "Show the picture of “Warm and handmade” larger",
      "Choose “Warm and handmade”",
      "Show the picture of “Clean and modern” larger",
      "Choose “Clean and modern”",
      "Choose “Plain”",
    ]);
    expect(
      within(cards)
        .getAllByRole("img")
        .map((image) => [image.getAttribute("alt"), image.getAttribute("src")]),
    ).toEqual([
      ["Picture of “Warm and handmade”", warm.image_url],
      ["Picture of “Clean and modern”", clean.image_url],
    ]);
    const suggestions = screen.getByRole("group", { name: "Suggested answers" });
    expect(within(suggestions).getAllByRole("button").map((button) => button.textContent)).toEqual(["Show me others"]);
    expect(within(chatLog()).queryByRole("list", { name: "Choices offered" })).not.toBeInTheDocument();
  });

  test("sends the label of a picked option, like a suggested answer", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), interviewProject({ messages: [firstQuestion, firstAnswer, looksQuestion] }))
      .on("POST", "project/interview/messages/", ok(awaitingProject()));
    const { user } = renderApp();

    const pick = await screen.findByRole("button", { name: "Choose “Clean and modern”" });
    pick.focus();
    await user.keyboard("{Enter}");

    expect(api.changes()).toEqual([
      { method: "POST", path: "project/interview/messages/", body: { text: "Clean and modern" } },
    ]);
    expect(await screen.findByText(/The factory is preparing its reply/)).toBeInTheDocument();
  });

  test("opens an option's picture larger", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject({ messages: [firstQuestion, firstAnswer, looksQuestion] }));
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Show the picture of “Warm and handmade” larger" }));

    const dialog = screen.getByRole("dialog", { name: "Warm and handmade" });
    expect(within(dialog).getByRole("img", { name: "Picture of “Warm and handmade”" })).toHaveAttribute(
      "src",
      warm.image_url,
    );
    expect(dialog).toHaveTextContent(warm.description ?? "");
    expect(within(dialog).getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Close",
      "Choose “Warm and handmade”",
    ]);
    expect(within(dialog).getByRole("button", { name: "Close" })).toHaveFocus();
    await user.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.changes()).toEqual([]);
  });

  test("picks an option from its larger picture", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), interviewProject({ messages: [firstQuestion, firstAnswer, looksQuestion] }))
      .on("POST", "project/interview/messages/", ok(awaitingProject()));
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Show the picture of “Clean and modern” larger" }));
    const dialog = screen.getByRole("dialog", { name: "Clean and modern" });
    await user.click(within(dialog).getByRole("button", { name: "Choose “Clean and modern”" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(api.changes()).toEqual([
      { method: "POST", path: "project/interview/messages/", body: { text: "Clean and modern" } },
    ]);
    expect(await screen.findByText(/The factory is preparing its reply/)).toBeInTheDocument();
  });

  test("cannot pick an option from its larger picture while a message is being sent", async ({ api }) => {
    let release: (() => void) | undefined;
    api
      .serveWizard(catalogFixture(), interviewProject({ messages: [firstQuestion, firstAnswer, looksQuestion] }))
      .on(
        "POST",
        "project/interview/messages/",
        () =>
          new Promise((resolve) => {
            release = () => {
              resolve(ok(awaitingProject()));
            };
          }),
      );
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Choose “Plain”" }));
    await user.click(screen.getByRole("button", { name: "Show the picture of “Warm and handmade” larger" }));

    const dialog = screen.getByRole("dialog", { name: "Warm and handmade" });
    expect(within(dialog).getByRole("button", { name: "Choose “Warm and handmade”" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Choose “Clean and modern”" })).toBeDisabled();
    release?.();
    expect(await screen.findByText(/The factory is preparing its reply/)).toBeInTheDocument();
  });

  test("shows an earlier question's options as small pictures that cannot be picked", async ({ api }) => {
    api.serveWizard(
      catalogFixture(),
      interviewProject({ messages: [looksQuestion, answer("Warm and handmade"), latestQuestion] }),
    );

    renderApp();

    const offered = await within(await screen.findByRole("log")).findByRole("list", { name: "Choices offered" });
    expect(within(offered).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Warm and handmade",
      "Clean and modern",
      "Plain",
    ]);
    expect(within(offered).getAllByRole("img").map((image) => image.getAttribute("alt"))).toEqual([
      "Picture of “Warm and handmade”",
      "Picture of “Clean and modern”",
    ]);
    expect(within(offered).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Choices" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Choose/ })).not.toBeInTheDocument();
  });

  test("sends a typed answer and clears the draft", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), interviewProject())
      .on("POST", "project/interview/messages/", ok(awaitingProject()));
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("Your message to the factory"), "  We have photos of our bread.  ");
    expect(localStorage.getItem(DRAFT_KEY)).toBe("  We have photos of our bread.  ");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(api.changes()).toEqual([
      { method: "POST", path: "project/interview/messages/", body: { text: "We have photos of our bread." } },
    ]);
    expect(await screen.findByLabelText("Your message to the factory")).toHaveValue("");
    expect(localStorage.getItem(DRAFT_KEY)).toBeNull();
  });

  test("sends with Enter and adds a line with Shift+Enter", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), interviewProject())
      .on("POST", "project/interview/messages/", ok(awaitingProject()));
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("Your message to the factory"), "Bread{Shift>}{Enter}{/Shift}Cakes{Enter}");

    expect(api.changes()).toEqual([
      { method: "POST", path: "project/interview/messages/", body: { text: "Bread\nCakes" } },
    ]);
  });

  test("keeps an unsent answer for the next visit", async ({ api }) => {
    localStorage.setItem(DRAFT_KEY, "We open at seven");
    api.serveWizard(catalogFixture(), interviewProject());

    renderApp();

    expect(await screen.findByLabelText("Your message to the factory")).toHaveValue("We open at seven");
  });

  test("does not send an empty answer", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject());
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("Your message to the factory"), "   ");

    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });

  test("shows that the factory is preparing its reply and holds the next message", async ({ api }) => {
    api.serveWizard(catalogFixture(), awaitingProject());

    renderApp();

    expect(
      await screen.findByText("The factory is preparing its reply. This can take a few minutes."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    expect(screen.queryByRole("group", { name: "Suggested answers" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "That’s enough, show me the plan" })).not.toBeInTheDocument();
  });

  test("shows the factory's reply once it arrives", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const nextQuestion = question("Should people be able to contact you from the site?");
    api
      .serveWizard(catalogFixture(), awaitingProject())
      .once("GET", "project/", ok(awaitingProject()))
      .on(
        "GET",
        "project/",
        ok(interviewProject({ messages: [firstQuestion, firstAnswer, latestQuestion, answer("Yes"), nextQuestion] })),
      );
    renderApp();
    await screen.findByText(/The factory is preparing its reply/);

    await act(() => vi.advanceTimersByTimeAsync(INTERVIEW_POLL_MS));

    expect(await screen.findByText(nextQuestion.text)).toBeInTheDocument();
    expect(screen.queryByText(/The factory is preparing its reply/)).not.toBeInTheDocument();
    expect(api.requestsTo("GET", "project/")).toHaveLength(2);
  });

  test("stops asking for the project while nothing is pending", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api.serveWizard(catalogFixture(), interviewProject());
    renderApp();
    await screen.findByText(latestQuestion.text);

    await act(() => vi.advanceTimersByTimeAsync(INTERVIEW_POLL_MS * 3));

    expect(api.requestsTo("GET", "project/")).toHaveLength(1);
  });

  test("explains a failed reply and asks again without retyping", async ({ api }) => {
    const failed = interviewProject({
      status: "failed",
      can_send: false,
      can_finish: false,
      can_retry: true,
      error: "We couldn't reach the factory. Your conversation is saved — try again.",
    });
    api.serveWizard(catalogFixture(), failed).on("POST", "project/interview/retry/", ok(awaitingProject()));
    const { user } = renderApp();

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "We couldn't reach the factory. Your conversation is saved — try again.",
    );
    expect(chatEntries()).toHaveLength(3);
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(api.changes()).toEqual([{ method: "POST", path: "project/interview/retry/", body: undefined }]);
    expect(await screen.findByText(/The factory is preparing its reply/)).toBeInTheDocument();
  });

  test("lets the customer stop the questions while the factory asks", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), interviewProject())
      .on("POST", "project/interview/finish/", ok(awaitingProject()));
    const { user } = renderApp();

    expect(
      await screen.findByText("The factory decides when it knows enough. You can stop at any time."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "That’s enough, show me the plan" }));

    expect(api.changes()).toEqual([{ method: "POST", path: "project/interview/finish/", body: undefined }]);
  });

  test("marks the current plan, the replaced one and the end of the questions", async ({ api }) => {
    const oldPlan = proposal("A one-page site with opening hours.", false);
    const newPlan = proposal("A one-page site with opening hours and today's offer.", true);
    const project = interviewProject(
      {
        status: "proposal",
        can_finish: false,
        messages: [firstQuestion, firstAnswer, oldPlan, answer("Add today's offer, please."), newPlan],
      },
      { plan: planFixture({ message_id: newPlan.id, summary: newPlan.text }), can_review: true },
    );
    api.serveWizard(catalogFixture(), project);

    renderApp();

    await screen.findByRole("log");
    const oldCard = within(chatLog()).getByRole("article", { name: "Earlier plan" });
    const newCard = within(chatLog()).getByRole("article", { name: "Current plan" });
    expect(oldCard).toHaveTextContent(oldPlan.text);
    expect(newCard).toHaveTextContent(newPlan.text);
    expect(within(oldCard).getByText("Replaced by a newer plan")).toBeInTheDocument();
    expect(within(newCard).getByText("Current plan")).toBeInTheDocument();
    expect(within(newCard).getByText(/The factory has no more questions\./)).toBeInTheDocument();
    expect(within(newCard).getByText("Read the full plan")).toBeInTheDocument();
    expect(within(oldCard).queryByText("Read the full plan")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "That’s enough, show me the plan" })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Your message to the factory")).toHaveAttribute(
      "placeholder",
      "Add a detail or ask for a change",
    );
  });

  test("does not parse the plan again while the customer types", async ({ api }) => {
    const current = proposal("A one-page site with opening hours.", true);
    api.serveWizard(
      catalogFixture(),
      interviewProject(
        { status: "proposal", can_finish: false, messages: [firstQuestion, firstAnswer, current] },
        { plan: planFixture({ message_id: current.id }), can_review: true },
      ),
    );
    markdownRenders.count = 0;
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("Your message to the factory"), "Add a gallery");

    expect(screen.getByLabelText("Your message to the factory")).toHaveValue("Add a gallery");
    expect(markdownRenders.count).toBe(1);
  });

  test("opens the review once the plan can be reviewed", async ({ api }) => {
    const current = proposal("A one-page site with opening hours.", true);
    const project = interviewProject(
      { status: "proposal", can_finish: false, messages: [firstQuestion, firstAnswer, current] },
      { plan: planFixture({ message_id: current.id }), can_review: true },
    );
    api.serveWizard(catalogFixture(), project).on("PATCH", "project/", applyingChanges(project));
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Review the plan" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Here’s the plan. Does it look right?" })).toBeInTheDocument();
    expect(api.changes()).toEqual([{ method: "PATCH", path: "project/", body: { step: "review" } }]);
  });

  test("hides Review the plan until the plan can be reviewed", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject());

    renderApp();

    await screen.findByText(latestQuestion.text);
    expect(screen.queryByRole("button", { name: "Review the plan" })).not.toBeInTheDocument();
  });

  test("blocks the chat when the factory closes the interview and points to step 3", async ({ api }) => {
    const current = proposal("A one-page site with opening hours.", true);
    const project = interviewProject(
      {
        status: "closed",
        can_send: false,
        can_finish: false,
        messages: [firstQuestion, firstAnswer, current, answer("Add a map."), refusal("I can't take more changes.")],
      },
      { plan: planFixture({ message_id: current.id }), can_review: true },
    );
    api.serveWizard(catalogFixture(), project).on("PATCH", "project/", applyingChanges(project));
    const { user } = renderApp();

    const banner = await screen.findByRole("region", { name: "The factory has closed the interview" });
    expect(banner.textContent).toBe(
      "The factory has closed the interview" +
        "It accepts no more messages. To add details, add them to your description in step 3: they are added to the plan." +
        "Go to step 3: Name and idea" +
        "You can still review the latest plan and start the build.",
    );
    expect(screen.queryByLabelText("Your message to the factory")).not.toBeInTheDocument();
    expect(chatEntries()).toHaveLength(5);
    expect(screen.getByRole("button", { name: "Review the plan" })).toBeInTheDocument();

    await user.click(within(banner).getByRole("button", { name: "Go to step 3: Name and idea" }));

    expect(await screen.findByRole("heading", { level: 1, name: "What should we build?" })).toBeInTheDocument();
    expect(api.changes()).toEqual([{ method: "PATCH", path: "project/", body: { step: "idea" } }]);
  });

  test("offers to start over when the factory closed the interview before any plan", async ({ api }) => {
    const project = interviewProject({
      status: "closed",
      can_send: false,
      can_finish: false,
      messages: [firstQuestion, firstAnswer, refusal("My budget is used up.")],
    });
    api.serveWizard(catalogFixture(), project);
    const { user } = renderApp();

    const banner = await screen.findByRole("region", { name: "The factory has closed the interview" });
    expect(banner.textContent).toBe(
      "The factory has closed the interview" +
        "It accepts no more messages and closed before making a plan, so there is nothing to review or build. " +
        "You can start over with a new brief." +
        "Start over",
    );
    expect(within(banner).getAllByRole("button").map((button) => button.textContent)).toEqual(["Start over"]);
    await user.click(within(banner).getByRole("button", { name: "Start over" }));

    expect(screen.getByRole("dialog", { name: "Start over?" })).toBeInTheDocument();
  });

  test("shows brief changes in the conversation", async ({ api }) => {
    const change = briefChange("I changed my brief.\nApplication type: Full-stack web app (was: Static website)");
    api.serveWizard(
      catalogFixture(),
      interviewProject({ status: "awaiting_reply", can_send: false, messages: [firstQuestion, firstAnswer, change] }),
    );

    renderApp();

    expect(
      await screen.findByText(/Application type: Full-stack web app \(was: Static website\)/),
    ).toBeInTheDocument();
  });

  test("gives a typed answer back when it could not be sent", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject()).on("POST", "project/interview/messages/", "offline");
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("Your message to the factory"), "We have photos.");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "We couldn't reach the facilitator. Check your connection and try again.",
    );
    expect(screen.getByLabelText("Your message to the factory")).toHaveValue("We have photos.");
    expect(localStorage.getItem(DRAFT_KEY)).toBe("We have photos.");
  });

  test("shows why a message could not be sent", async ({ api }) => {
    api.serveWizard(catalogFixture(), interviewProject()).on("POST", "project/interview/messages/", {
      status: 409,
      body: { detail: "The factory is still preparing its reply." },
    });
    const { user } = renderApp();

    await user.click(await screen.findByRole("button", { name: "Skip this one" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("The factory is still preparing its reply.");
  });
});
