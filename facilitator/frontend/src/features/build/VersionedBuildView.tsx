import { useId, type ReactNode } from "react";
import type { Build, Catalog, Project } from "../../api/types";
import { buildPhase } from "../../domain/build";
import { labelFor } from "../../domain/catalog";
import { latestBuildState, versionFact, type VersionHistory } from "../../domain/versions";
import { Columns } from "../../ui/Columns";
import { ArchiveCard } from "./ArchiveCard";
import { BuildFacts } from "./BuildFacts";
import { BuildHeadline } from "./BuildHeadline";
import { BuildTimeline } from "./BuildTimeline";
import { BuildProblem } from "./BuildView";
import { ChangeCard } from "./ChangeCard";
import { ProductionLine } from "./ProductionLine";
import { RunInstructions } from "./RunInstructions";
import { ShareLinkCard } from "./ShareLinkCard";
import { VersionsCard } from "./VersionsCard";
import "./Build.css";

interface VersionedBuildViewProps {
  project: Project;
  /** The project's latest build. */
  build: Build;
  history: VersionHistory;
  catalog: Catalog;
  /** Content above the headline, such as the wizard's step progress. */
  lead?: ReactNode;
  /** A way to read the conversation behind the build. */
  conversation?: ReactNode;
}

/**
 * The owner's build page once the project has a version: the latest version, or the change being made to the
 * current one, or a change that ended without a new version; with every version and the way to ask for a change.
 */
export function VersionedBuildView({ project, build, history, catalog, lead, conversation }: VersionedBuildViewProps) {
  const phase = buildPhase(build);
  const state = latestBuildState(build);
  const appTypeLabel = labelFor(catalog.app_types, build.app_type);
  const { current } = history;
  const readyNumber = build.version ?? current.number;
  const changeCard = (
    <ChangeCard
      key={build.share_token}
      history={history}
      blocker={project.can_change ? null : project.change_blocker}
      methods={catalog.payment_methods}
      maxLength={catalog.limits.message_max_length}
      initialText={state === "not_made" ? (build.change_request ?? "") : ""}
    />
  );
  return (
    <Columns
      aside={
        <>
          <BuildTimeline build={build} />
          <BuildFacts
            build={build}
            appTypeLabel={appTypeLabel}
            conversation={conversation}
            version={versionFact(build, history)}
          />
        </>
      }
    >
      {lead}
      <BuildHeadline build={build} phase={phase} appTypeLabel={appTypeLabel} history={history} />
      {state === "changing" && <ProductionLine working={phase === "running" || phase === "finishing"} />}
      {state === "not_made" && (
        <BuildProblem build={build} change>
          <div className="build-problem__actions">
            <p>
              Nothing changed: version {current.number} is still your {history.noun}. You can ask again below.
            </p>
          </div>
        </BuildProblem>
      )}
      {state === "changing" && build.change_request !== null && <RequestNotice request={build.change_request} />}
      {state === "version" && build.archive ? (
        <ArchiveCard
          archive={build.archive}
          siteUrl={build.site_url}
          version={readyNumber > 1 ? readyNumber : undefined}
        />
      ) : (
        current.archive && (
          <ArchiveCard
            archive={current.archive}
            siteUrl={current.site_url}
            version={current.number}
            note={state === "changing" ? `Until then, version ${String(current.number)} is still here` : undefined}
          />
        )
      )}
      {state !== "changing" && changeCard}
      <VersionsCard build={build} history={history} />
      <ShareLinkCard
        shareToken={state === "version" ? build.share_token : current.share_token}
        hasDownload
        privateToken={project.private_token}
      />
      {state === "version" && <RunInstructions instructions={build.run_instructions} />}
    </Columns>
  );
}

/** The change the factory is making, shown back to the owner instead of a second request box. */
function RequestNotice({ request }: { request: string }) {
  const titleId = useId();
  return (
    <section className="notice change-request" aria-labelledby={titleId}>
      <h2 id={titleId} className="label">
        You asked for
      </h2>
      <blockquote className="change-request__text">{request}</blockquote>
      <p className="muted">You can ask for the next change once this one is done.</p>
    </section>
  );
}
