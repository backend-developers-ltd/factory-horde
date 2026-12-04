import type { Catalog, Interview, Project } from "../../api/types";
import { useFinishInterview, useRetryInterview, useSendMessage } from "../../state/projectMutations";
import { useStepNavigation } from "../../state/useStepNavigation";
import { ErrorNotice } from "../../ui/ErrorNotice";
import { ArrowRightIcon } from "../../ui/icons";
import { StepHeading } from "../../ui/StepHeading";
import { StepLayout, type WizardChrome } from "../wizard/StepLayout";
import { ChatLog } from "./ChatLog";
import { ClosedBanner } from "./ClosedBanner";
import { Composer } from "./Composer";
import { useChatDraft } from "./useChatDraft";
import "./Interview.css";

interface InterviewStepProps {
  project: Project;
  catalog: Catalog;
  chrome: WizardChrome;
}

/** Step 4: the chat in which the factory asks its questions and proposes a plan. */
export function InterviewStep({ project, catalog, chrome }: InterviewStepProps) {
  const { interview } = project;
  const [draft, setDraft] = useChatDraft(project.id);
  const sendMessage = useSendMessage();
  const finish = useFinishInterview();
  const navigation = useStepNavigation();
  const busy = sendMessage.isPending || finish.isPending;

  const sendDraft = (text: string) => {
    const unsent = draft;
    setDraft("");
    sendMessage.mutate(text, {
      onError: () => {
        setDraft(unsent);
      },
    });
  };

  return (
    <StepLayout chrome={chrome} aside={chrome.briefCard}>
      <StepHeading title="A few questions before we build" subtitle="Answer in your own words, or pick a suggestion." />
      <ChatLog
        interview={interview}
        plan={project.plan}
        onPickSuggestion={
          interview.can_send && !busy
            ? (text) => {
                sendMessage.mutate(text);
              }
            : undefined
        }
      />
      <FailedReply interview={interview} />
      {interview.status === "closed" ? (
        <ClosedBanner project={project} />
      ) : (
        <Composer
          value={draft}
          onChange={setDraft}
          onSend={sendDraft}
          canSend={interview.can_send && !busy}
          maxLength={catalog.limits.message_max_length}
          placeholder={interview.status === "proposal" ? "Add a detail or ask for a change" : "Type your answer"}
        />
      )}
      <ErrorNotice error={sendMessage.error ?? finish.error} />
      <div className="interview-actions">
        {project.can_review && (
          <button
            type="button"
            className="button button--primary"
            disabled={navigation.isPending}
            onClick={() => {
              navigation.goTo("review");
            }}
          >
            Review the plan
            <ArrowRightIcon className="button__icon" />
          </button>
        )}
        {interview.can_finish && (
          <>
            <button
              type="button"
              className="button button--outline"
              disabled={busy}
              onClick={() => {
                finish.mutate();
              }}
            >
              That’s enough, show me the plan
            </button>
            <p className="interview-actions__hint muted">
              The factory decides when it knows enough. You can stop at any time.
            </p>
          </>
        )}
      </div>
      <ErrorNotice error={navigation.error} />
    </StepLayout>
  );
}

/** The factory's reply did not arrive; the conversation is kept and the same turn can be asked for again. */
function FailedReply({ interview }: { interview: Interview }) {
  const retry = useRetryInterview();
  if (interview.status !== "failed") {
    return null;
  }
  return (
    <div className="notice notice--error error-notice" role="alert">
      <p>{interview.error ?? "The factory’s reply did not arrive."}</p>
      {interview.can_retry && (
        <button
          type="button"
          className="button button--outline"
          disabled={retry.isPending}
          onClick={() => {
            retry.mutate();
          }}
        >
          Try again
        </button>
      )}
      <ErrorNotice error={retry.error} />
    </div>
  );
}
