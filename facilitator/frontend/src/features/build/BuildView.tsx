import { useId, type ReactNode } from "react";
import type { AppType, Build, PrivateToken } from "../../api/types";
import { buildPhase, buildStopped, isBuildActive } from "../../domain/build";
import { labelFor } from "../../domain/catalog";
import { Columns } from "../../ui/Columns";
import { ArchiveCard } from "./ArchiveCard";
import { BuildFacts } from "./BuildFacts";
import { BuildHeadline } from "./BuildHeadline";
import { BuildTimeline } from "./BuildTimeline";
import { ProductionLine } from "./ProductionLine";
import { RunInstructions } from "./RunInstructions";
import { ShareLinkCard } from "./ShareLinkCard";
import "./Build.css";

interface BuildViewProps {
  build: Build;
  appTypes: readonly AppType[];
  /** Content above the headline, such as the wizard's step progress. */
  lead?: ReactNode;
  /** What the customer can do after a failed or cancelled build; the public build page offers nothing. */
  recovery?: ReactNode;
  /** A way to read the conversation behind the build; only its owner gets one, never the public build page. */
  conversation?: ReactNode;
  /** The token of the owner's private link; never on the public build page. */
  privateToken?: PrivateToken | null;
}

/** The state of a build and, once it is completed, its download and run instructions. */
export function BuildView({ build, appTypes, lead, recovery, conversation, privateToken }: BuildViewProps) {
  const phase = buildPhase(build);
  const appTypeLabel = labelFor(appTypes, build.app_type);
  const completed = build.status === "completed";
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
      {isBuildActive(build) && <ProductionLine working={phase === "running" || phase === "finishing"} />}
      {buildStopped(build) ? (
        <BuildProblem build={build}>{recovery}</BuildProblem>
      ) : (
        <>
          {completed && build.archive && <ArchiveCard archive={build.archive} siteUrl={build.site_url} />}
          <ShareLinkCard shareToken={build.share_token} hasDownload={completed} privateToken={privateToken} />
          {completed && <RunInstructions instructions={build.run_instructions} />}
        </>
      )}
    </Columns>
  );
}

interface BuildProblemProps {
  build: Build;
  /** A change that stopped leaves the earlier version, so it does not say that there is nothing to download. */
  change?: boolean;
  children: ReactNode;
}

/** Why a build or a change ended without a result, and what the owner can do next. */
export function BuildProblem({ build, change = false, children }: BuildProblemProps) {
  const titleId = useId();
  const failed = build.status === "failed";
  return (
    <section className="notice notice--error build-problem" aria-labelledby={titleId}>
      <h2 id={titleId} className="build-problem__title">
        {failed ? "The factory reported an error" : "Nothing was delivered"}
      </h2>
      {failed ? (
        <p className="build-problem__error">{build.error ?? "The factory did not say what went wrong."}</p>
      ) : (
        <p>
          {change
            ? "The change stopped before it finished."
            : "The build stopped before it finished, so there is nothing to download."}
        </p>
      )}
      {children}
    </section>
  );
}
