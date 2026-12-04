import type { InterviewMessage, Project, WizardStep } from "../api/types";

export type BriefSectionId = "about_you" | "app_type" | "idea" | "interview" | "plan";

/** A part of the customer's brief and the wizard step that fills it in. */
export interface BriefSection {
  id: BriefSectionId;
  label: string;
  step: WizardStep;
}

export const BRIEF_SECTIONS: readonly BriefSection[] = [
  { id: "about_you", label: "About you", step: "experience" },
  { id: "app_type", label: "App type", step: "app_type" },
  { id: "idea", label: "Name and idea", step: "idea" },
  { id: "interview", label: "Interview", step: "interview" },
  { id: "plan", label: "Plan and cost", step: "review" },
];

/**
 * A customer message of the interview: an answer to the factory's question, a change asked for after a plan, or
 * a message the factory answered by closing the interview, so that it never reached the plan.
 */
export type InterviewEntry =
  | { kind: "answer"; messageId: number; question: string; text: string }
  | { kind: "change"; messageId: number; text: string }
  | { kind: "not_added"; messageId: number; text: string };

export interface InterviewSummary {
  /** In the order the customer wrote them. */
  entries: InterviewEntry[];
  /** True when the customer asked for the plan without answering any of the factory's questions. */
  planWithoutAnswers: boolean;
}

/** The interview counts as filled in once it produced a plan, and the plan once a build was ordered. */
export function isSectionFilled(id: BriefSectionId, project: Project | null): boolean {
  if (project === null) {
    return false;
  }
  switch (id) {
    case "about_you":
      return project.experience_level !== null;
    case "app_type":
      return project.app_type !== null;
    case "idea":
      return project.name.trim() !== "" && project.description.trim() !== "";
    case "interview":
      return project.plan !== null;
    case "plan":
      return project.build !== null;
  }
}

export function filledSectionCount(project: Project | null): number {
  return BRIEF_SECTIONS.filter((section) => isSectionFilled(section.id, project)).length;
}

/** What the customer told the factory, each message classed by the factory messages before and after it. */
export function summarizeInterview(messages: readonly InterviewMessage[]): InterviewSummary {
  const entries = messages.flatMap((message, index): InterviewEntry[] => {
    if (message.kind !== "answer") {
      return [];
    }
    const reply = messages.slice(index + 1).find(isFromFactory);
    if (reply?.kind === "refusal") {
      return [{ kind: "not_added", messageId: message.id, text: message.text }];
    }
    // A brief change recorded together with the answer sits between the answer and its question.
    const asked = messages.slice(0, index).findLast(isFromFactory);
    return asked?.kind === "question"
      ? [{ kind: "answer", messageId: message.id, question: asked.text, text: message.text }]
      : [{ kind: "change", messageId: message.id, text: message.text }];
  });
  const askedForPlan = messages.some((message) => message.kind === "finish");
  return {
    entries,
    planWithoutAnswers: askedForPlan && entries.every((entry) => entry.kind !== "answer"),
  };
}

function isFromFactory(message: InterviewMessage): boolean {
  return message.author === "factory";
}
