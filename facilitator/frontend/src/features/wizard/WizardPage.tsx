import { useEffect } from "react";
import type { Catalog, Project } from "../../api/types";
import { PageShell } from "../../layout/PageShell";
import { PageLoadFailure, PageLoading } from "../../layout/PageStatus";
import { SavedNotice } from "../../layout/SavedNotice";
import { SiteHeader } from "../../layout/SiteHeader";
import { LeavingStepProvider } from "../../state/leavingStep";
import { useCatalog, useProject } from "../../state/queries";
import { useIsMobile } from "../../ui/useIsMobile";
import { AppTypeStep } from "../appType/AppTypeStep";
import { BriefBar, BriefCard } from "../brief/BriefCard";
import { BuildStep } from "../build/BuildStep";
import { ExperienceStep } from "../experience/ExperienceStep";
import { IdeaStep } from "../idea/IdeaStep";
import { InterviewStep } from "../interview/InterviewStep";
import { ReviewStep } from "../review/ReviewStep";
import { StartOverButton } from "../startOver/StartOverButton";
import type { WizardChrome } from "./StepLayout";

/** The app creation wizard at `/`, resumed from the session's project. */
export function WizardPage() {
  const catalog = useCatalog();
  const project = useProject();

  if (catalog.isError || project.isError) {
    const retry = () => {
      if (catalog.isError) {
        void catalog.refetch();
      }
      if (project.isError) {
        void project.refetch();
      }
    };
    return (
      <PageShell header={<SiteHeader />}>
        <PageLoadFailure error={catalog.error ?? project.error} onRetry={retry} />
      </PageShell>
    );
  }
  if (catalog.isPending || project.isPending) {
    return (
      <PageShell header={<SiteHeader />}>
        <PageLoading />
      </PageShell>
    );
  }
  return <WizardScreen catalog={catalog.data} project={project.data} />;
}

interface WizardScreenProps {
  catalog: Catalog;
  /** Null until the first change creates the project. */
  project: Project | null;
}

function WizardScreen({ catalog, project }: WizardScreenProps) {
  const isMobile = useIsMobile();
  const step = project?.step ?? "experience";
  const briefProps = { project, catalog, currentStep: step };
  const chrome: WizardChrome = {
    step,
    briefBar: isMobile ? <BriefBar {...briefProps} /> : null,
    briefCard: isMobile ? null : <BriefCard {...briefProps} />,
  };

  useEffect(() => {
    window.scrollTo({ top: 0 });
  }, [step]);

  return (
    <LeavingStepProvider>
      <PageShell
        header={
          <SiteHeader>
            {!isMobile && <SavedNotice />}
            {project && <StartOverButton project={project} appearance="link" />}
          </SiteHeader>
        }
        footer={
          isMobile && (
            <footer className="site-footer">
              <SavedNotice />
            </footer>
          )
        }
      >
        <StepScreen project={project} catalog={catalog} chrome={chrome} />
      </PageShell>
    </LeavingStepProvider>
  );
}

interface StepScreenProps {
  project: Project | null;
  catalog: Catalog;
  chrome: WizardChrome;
}

function StepScreen({ project, catalog, chrome }: StepScreenProps) {
  if (project === null || project.step === "experience") {
    return <ExperienceStep project={project} catalog={catalog} chrome={chrome} />;
  }
  const props = { project, catalog, chrome };
  switch (project.step) {
    case "app_type":
      return <AppTypeStep {...props} />;
    case "idea":
      return <IdeaStep {...props} />;
    case "interview":
      return <InterviewStep {...props} />;
    case "review":
      return <ReviewStep {...props} />;
    case "build":
      return <BuildStep {...props} />;
  }
}
