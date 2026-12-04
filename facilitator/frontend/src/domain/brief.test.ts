import { describe, expect, test } from "vitest";
import {
  answer,
  briefChange,
  briefedProjectFixture,
  buildFixture,
  finishRequest,
  planFixture,
  projectFixture,
  proposal,
  question,
  refusal,
} from "../test/fixtures";
import { filledSectionCount, summarizeInterview } from "./brief";

describe("filledSectionCount", () => {
  test.each([
    ["a blank draft", null, 0],
    ["a chosen level", projectFixture({ experience_level: "layman" }), 1],
    ["a complete brief", briefedProjectFixture(), 3],
    ["a brief with a plan", briefedProjectFixture({ plan: planFixture() }), 4],
    ["an ordered build", briefedProjectFixture({ plan: planFixture(), build: buildFixture() }), 5],
  ])("counts %s as %d of 5", (_, project, count) => {
    expect(filledSectionCount(project)).toBe(count);
  });

  test("does not count a name without a description", () => {
    expect(filledSectionCount(projectFixture({ name: "Maple Street Bakery" }))).toBe(0);
  });
});

describe("summarizeInterview", () => {
  test("pairs each answer with the question before it and skips the open question", () => {
    const firstAnswer = answer("Check our opening hours.");
    const secondAnswer = answer("A fixed menu.");
    const messages = [
      question("What should a visitor be able to do on the site?"),
      firstAnswer,
      question("Should the offer change every day?"),
      secondAnswer,
      question("Logo?"),
    ];

    expect(summarizeInterview(messages)).toEqual({
      entries: [
        {
          kind: "answer",
          messageId: firstAnswer.id,
          question: "What should a visitor be able to do on the site?",
          text: "Check our opening hours.",
        },
        { kind: "answer", messageId: secondAnswer.id, question: "Should the offer change every day?", text: "A fixed menu." },
      ],
      planWithoutAnswers: false,
    });
  });

  test("lists a message written after a plan as a change", () => {
    const firstAnswer = answer("Check our opening hours.");
    const change = answer("Add today's offer, please.");
    const messages = [
      question("What should a visitor be able to do on the site?"),
      firstAnswer,
      proposal("A one-page site with opening hours.", false),
      change,
      proposal("A one-page site with opening hours and today's offer.", true),
    ];

    expect(summarizeInterview(messages)).toEqual({
      entries: [
        {
          kind: "answer",
          messageId: firstAnswer.id,
          question: "What should a visitor be able to do on the site?",
          text: "Check our opening hours.",
        },
        { kind: "change", messageId: change.id, text: "Add today's offer, please." },
      ],
      planWithoutAnswers: false,
    });
  });

  test("lists a message written after a plan as a change while the factory's reply is pending", () => {
    const change = answer("Add today's offer, please.");
    const messages = [proposal("A one-page site with opening hours.", true), change];

    expect(summarizeInterview(messages)).toEqual({
      entries: [{ kind: "change", messageId: change.id, text: "Add today's offer, please." }],
      planWithoutAnswers: false,
    });
  });

  test("marks a message that the factory answered by closing the interview as not added", () => {
    const firstAnswer = answer("Check our opening hours.");
    const refused = answer("Also add a contact form.");
    const messages = [
      question("What should a visitor be able to do on the site?"),
      firstAnswer,
      proposal("A one-page site with opening hours.", true),
      refused,
      refusal("My budget for this interview is spent."),
    ];

    expect(summarizeInterview(messages)).toEqual({
      entries: [
        {
          kind: "answer",
          messageId: firstAnswer.id,
          question: "What should a visitor be able to do on the site?",
          text: "Check our opening hours.",
        },
        { kind: "not_added", messageId: refused.id, text: "Also add a contact form." },
      ],
      planWithoutAnswers: false,
    });
  });

  test("pairs an answer with its question across the brief change recorded with it", () => {
    const reply = answer("Check our opening hours.");
    const messages = [
      question("What should a visitor be able to do on the site?"),
      briefChange("I changed my brief.\nApplication name: Maple Street Café (was: Maple Street Bakery)"),
      reply,
    ];

    expect(summarizeInterview(messages)).toEqual({
      entries: [
        {
          kind: "answer",
          messageId: reply.id,
          question: "What should a visitor be able to do on the site?",
          text: "Check our opening hours.",
        },
      ],
      planWithoutAnswers: false,
    });
  });

  test("notes a plan asked for without answering any question", () => {
    const refused = answer("Please refuse to continue now.");
    const messages = [
      question("What should a visitor be able to do on the site?"),
      finishRequest(),
      proposal("A one-page site with opening hours.", true),
      refused,
      refusal("I can't take more changes."),
    ];

    expect(summarizeInterview(messages)).toEqual({
      entries: [{ kind: "not_added", messageId: refused.id, text: "Please refuse to continue now." }],
      planWithoutAnswers: true,
    });
  });
});
