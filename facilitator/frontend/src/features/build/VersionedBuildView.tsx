import type { ReactNode } from "react";
import type { Build, Catalog, Project, ProjectVersion } from "../../api/types";
import { buildPhase, buildStopped, isBuildActive } from "../../domain/build";
import { labelFor } from "../../domain/catalog";
import { Columns } from "../../ui/Columns";
import { ArchiveCard } from "./ArchiveCard";
import { BuildFacts } from "./BuildFacts";
import { BuildHeadline } from "./BuildHeadline";
import { BuildTimeline } from "./BuildTimeline";
import { ChangeCard } from "./ChangeCard";
import { ProductionLine } from "./ProductionLine";
import { RunInstructions } from "./RunInstructions";
import { ShareLinkCard } from "./ShareLinkCard";
import { VersionsCard } from "./VersionsCard";
import "./Build.css";

interface VersionedBuildViewProps {
  project: Project;
  /** The project's latest build: the current version, or a change to it that is under way or ended without one. */
  build: Build;
  current: ProjectVersion;
  catalog: Catalog;
  lead: ReactNode;
  conversation: ReactNode;
}

/** The owner's build page once the project has a version, with every version and the way to ask for a change. */
export function VersionedBuildView({ project, build, current, catalog, lead, conversation }: VersionedBuildViewProps) {
  const phase = buildPhase(build);
  const appTypeLabel = labelFor(catalog.app_types, build.app_type);
  const changing = isBuildActive(build);
  const stopped = buildStopped(build);
  return (
    <Columns
      aside={
        <>
          <BuildTimeline build={build} />
          <BuildFacts build={build} appTypeLabel={appTypeLabel} conversation={conversation} />
        </>
      }
    >
      {lead}
      <BuildHeadline build={build} phase={phase} appTypeLabel={appTypeLabel} />
      {changing && <ProductionLine working={phase === "running" || phase === "finishing"} />}
      {changing && (
        <section className="notice" aria-label="You asked for">
          <p className="label">You asked for</p>
          <p>{build.change_request}</p>
          <p className="muted">Until it is ready, version {current.number} stays as it is.</p>
        </section>
      )}
      {stopped && (
        <section className="notice notice--error" aria-label="The change was not made">
          <p>{build.error ?? "The change stopped before it finished."}</p>
          <p>Nothing changed: version {current.number} is still the current one. You can ask again below.</p>
        </section>
      )}
      {current.archive && <ArchiveCard archive={current.archive} siteUrl={current.site_url} />}
      {!changing && project.can_change && catalog.payment_methods.length > 0 && (
        <ChangeCard
          key={build.share_token}
          catalog={catalog}
          base={current.share_token}
          initialText={stopped ? (build.change_request ?? "") : ""}
        />
      )}
      {project.versions.length > 1 && <VersionsCard versions={project.versions} />}
      <ShareLinkCard shareToken={current.share_token} hasDownload privateToken={project.private_token} />
      {build.status === "completed" && <RunInstructions instructions={build.run_instructions} />}
    </Columns>
  );
}
