import { useId, type ReactNode } from "react";
import type { Catalog, Project, WizardStep } from "../../api/types";
import { BRIEF_SECTIONS, summarizeInterview, type BriefSection, type InterviewEntry } from "../../domain/brief";
import { labelFor } from "../../domain/catalog";
import { formatMoney } from "../../domain/money";
import { stepInfo } from "../../domain/steps";
import { useStepNavigation, type StepNavigation } from "../../state/useStepNavigation";
import { ErrorNotice } from "../../ui/ErrorNotice";

export interface BriefProps {
  project: Project | null;
  catalog: Catalog;
  /** The wizard step on screen; its section is marked "Now". */
  currentStep: WizardStep;
}

/** The sections of the brief, each with what the customer entered and a way back to the step that changes it. */
export function BriefSections({ project, catalog, currentStep }: BriefProps) {
  const navigation = useStepNavigation();
  return (
    <div className="brief__body">
      <ol className="brief__sections" aria-label="Sections of your brief">
        {BRIEF_SECTIONS.map((section) => (
          <BriefSectionItem
            key={section.id}
            section={section}
            project={project}
            catalog={catalog}
            isCurrent={section.step === currentStep}
            navigation={navigation}
          />
        ))}
      </ol>
      <ErrorNotice error={navigation.error} />
    </div>
  );
}

interface BriefSectionItemProps {
  section: BriefSection;
  project: Project | null;
  catalog: Catalog;
  isCurrent: boolean;
  navigation: StepNavigation;
}

function BriefSectionItem({ section, project, catalog, isCurrent, navigation }: BriefSectionItemProps) {
  const hintId = useId();
  const content = project && sectionContent(section, project, catalog);
  const action = project && !isCurrent && content ? sectionAction(section, project) : null;
  return (
    <li className="brief-section">
      <div className="brief-section__head">
        <h3 className="label">{section.label}</h3>
        {isCurrent && <span className="pill">Now</span>}
        {action && (
          <button
            type="button"
            className="link-button brief-section__action"
            disabled={action.lockedReason !== null || navigation.isPending}
            aria-label={`${action.label} ${section.label.toLowerCase()}`}
            aria-describedby={action.lockedReason === null ? undefined : hintId}
            onClick={() => {
              navigation.goTo(action.step);
            }}
          >
            {action.label}
          </button>
        )}
      </div>
      {content ?? <p className="brief-section__placeholder muted">Step {stepInfo(section.step).number}</p>}
      {action?.lockedReason && (
        <p id={hintId} className="brief-section__hint muted">
          {action.lockedReason}
        </p>
      )}
    </li>
  );
}

interface SectionAction {
  label: string;
  step: WizardStep;
  /** Why the section cannot change any more, or null when it can. */
  lockedReason: string | null;
}

const CLOSED_INTERVIEW_REASON = "The factory has closed the interview, so this can't change any more.";

function sectionAction(section: BriefSection, project: Project): SectionAction | null {
  if (project.locked) {
    return null;
  }
  switch (section.id) {
    case "plan":
      return project.can_review ? { label: "Review", step: section.step, lockedReason: null } : null;
    case "about_you":
    case "app_type": {
      const closed = project.interview.status === "closed";
      return { label: "Edit", step: section.step, lockedReason: closed ? CLOSED_INTERVIEW_REASON : null };
    }
    case "idea":
    case "interview":
      return { label: "Edit", step: section.step, lockedReason: null };
  }
}

/** What the customer entered for the section, or null when it is still empty. */
function sectionContent(section: BriefSection, project: Project, catalog: Catalog): ReactNode {
  switch (section.id) {
    case "about_you":
      return project.experience_level === null ? null : (
        <p className="brief-section__value">{labelFor(catalog.experience_levels, project.experience_level)}</p>
      );
    case "app_type":
      return project.app_type === null ? null : (
        <p className="brief-section__value">{labelFor(catalog.app_types, project.app_type)}</p>
      );
    case "idea":
      return ideaContent(project);
    case "interview":
      return interviewContent(project);
    case "plan":
      return planContent(project);
  }
}

function ideaContent(project: Project): ReactNode {
  if (project.name.trim() === "" && project.description.trim() === "") {
    return null;
  }
  return (
    <>
      <p className="brief-section__value">{project.name}</p>
      <p className="brief-section__text muted">{project.description}</p>
    </>
  );
}

function interviewContent(project: Project): ReactNode {
  if (project.interview.messages.length === 0) {
    return null;
  }
  const { entries, planWithoutAnswers } = summarizeInterview(project.interview.messages);
  if (entries.length === 0 && !planWithoutAnswers) {
    return <p className="brief-section__text muted">No answers yet</p>;
  }
  return (
    <>
      {planWithoutAnswers && (
        <p className="brief-section__text muted">You asked for the plan without answering any questions.</p>
      )}
      {entries.length > 0 && (
        <dl className="brief-answers">
          {entries.map((entry) => (
            <div key={entry.messageId} className="brief-answers__pair">
              <dt className="muted">{entryLabel(entry)}</dt>
              <dd>{entry.text}</dd>
            </div>
          ))}
        </dl>
      )}
    </>
  );
}

function entryLabel(entry: InterviewEntry): string {
  switch (entry.kind) {
    case "answer":
      return entry.question;
    case "change":
      return "Your change to the plan";
    case "not_added":
      return "Not added to the plan: the factory closed the interview";
  }
}

function planContent(project: Project): ReactNode {
  if (project.plan === null) {
    return null;
  }
  const cost = project.plan.estimated_cost;
  return (
    <>
      <p className="brief-section__text">{project.plan.summary}</p>
      {cost && <p className="brief-section__text muted">Estimated cost: about {formatMoney(cost)}</p>}
    </>
  );
}
