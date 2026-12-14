import type { Catalog, Project } from "../../api/types";
import { versionHistory } from "../../domain/versions";
import { useStepNavigation } from "../../state/useStepNavigation";
import { ErrorNotice } from "../../ui/ErrorNotice";
import { WizardLead, type WizardChrome } from "../wizard/StepLayout";
import { StepUnavailable } from "../wizard/StepUnavailable";
import { BuildView } from "./BuildView";
import { ConversationLink } from "./ConversationLink";
import { VersionedBuildView } from "./VersionedBuildView";

interface BuildStepProps {
  project: Project;
  catalog: Catalog;
  chrome: WizardChrome;
}

/** Step 6: the build that the customer paid for. */
export function BuildStep({ project, catalog, chrome }: BuildStepProps) {
  const navigation = useStepNavigation();

  if (project.build === null) {
    return (
      <StepUnavailable
        chrome={chrome}
        title="No build has started yet"
        subtitle="A build starts once you pay for the plan."
        target="review"
        actionLabel="Back to the plan"
      />
    );
  }

  const conversation = <ConversationLink interview={project.interview} plan={project.plan} />;
  const history = versionHistory(project);
  if (history !== null) {
    return (
      <VersionedBuildView
        project={project}
        build={project.build}
        history={history}
        catalog={catalog}
        lead={<WizardLead chrome={chrome} />}
        conversation={conversation}
      />
    );
  }

  // A failed or cancelled build unlocks the project, so the customer can change the plan or pay again.
  const target = project.can_review ? "review" : "interview";
  const recovery = !project.locked && (
    <div className="build-problem__actions">
      <button
        type="button"
        className="button button--outline"
        disabled={navigation.isPending}
        onClick={() => {
          navigation.goTo(target);
        }}
      >
        {target === "review" ? "Back to the plan" : "Back to the interview"}
      </button>
      <p>You can change the plan or start the build again.</p>
      <ErrorNotice error={navigation.error} />
    </div>
  );

  return (
    <BuildView
      build={project.build}
      appTypes={catalog.app_types}
      lead={<WizardLead chrome={chrome} />}
      recovery={recovery}
      conversation={conversation}
      privateToken={project.private_token}
    />
  );
}
