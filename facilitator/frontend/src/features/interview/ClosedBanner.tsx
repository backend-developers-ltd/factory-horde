import { useId } from "react";
import type { Project } from "../../api/types";
import { useStepNavigation } from "../../state/useStepNavigation";
import { ErrorNotice } from "../../ui/ErrorNotice";
import { StartOverButton } from "../startOver/StartOverButton";

/** Replaces the message field once the factory refuses to continue the interview. */
export function ClosedBanner({ project }: { project: Project }) {
  const titleId = useId();
  return (
    <section className="notice notice--accent closed-banner" aria-labelledby={titleId}>
      <h2 id={titleId} className="closed-banner__title">
        The factory has closed the interview
      </h2>
      {project.plan === null ? <ClosedWithoutPlan project={project} /> : <ClosedWithPlan />}
    </section>
  );
}

/** Details written in step 3 after the refusal become later changes of the plan. */
function ClosedWithPlan() {
  const navigation = useStepNavigation();
  return (
    <>
      <p>
        It accepts no more messages. To add details, add them to your description in step 3: they are added to the
        plan.
      </p>
      <button
        type="button"
        className="link-button"
        disabled={navigation.isPending}
        onClick={() => {
          navigation.goTo("idea");
        }}
      >
        Go to step 3: Name and idea
      </button>
      <ErrorNotice error={navigation.error} />
      <p>You can still review the latest plan and start the build.</p>
    </>
  );
}

function ClosedWithoutPlan({ project }: { project: Project }) {
  return (
    <>
      <p>
        It accepts no more messages and closed before making a plan, so there is nothing to review or build. You can
        start over with a new brief.
      </p>
      <StartOverButton project={project} appearance="button" />
    </>
  );
}
