import { lazy, Suspense } from "react";
import { describeError } from "../../api/errorMessages";
import type { Scores } from "../../api/types";
import { shortHotkey } from "../../domain/factory";
import { factoryInUse, roundsWon, scoreChartData } from "../../domain/scores";
import { formatDateTime } from "../../domain/time";
import { PageShell } from "../../layout/PageShell";
import { SiteHeader } from "../../layout/SiteHeader";
import { servedChain } from "../../layout/chain";
import { useChain, useScores } from "../../state/queries";
import { MinersTable } from "./MinersTable";
import { RoundsWonCard } from "./RoundsWonCard";
import { FactoryInUseCard } from "./FactoryInUseCard";
import { TryItOutLink } from "./TryItOutLink";
import "./Subnet.css";

// The chart library is most of the page's code, so it loads only with the dashboard, not with the wizard.
const ScoreChart = lazy(() => import("./ScoreChart").then((module) => ({ default: module.ScoreChart })));

/** The home page: how the subnet's factories score, and the way into the wizard. */
export function SubnetPage() {
  return (
    <PageShell header={<SiteHeader />}>
      <div className="subnet">
        <section className="subnet-intro">
          <h1 className="subnet-intro__title">Factories that build apps</h1>
          <p className="subnet-intro__lead">
            Miners on the FactoryHorde subnet compete with software factories: programs that turn a description into a
            working app. Every round, a validator gives each factory the same tasks and scores the apps it builds.
          </p>
          {servedChain() && (
            <p className="subnet-intro__lead">
              Validators’ scores decide each miner’s share of the subnet’s incentive. The factory with the largest
              share is the one in use: it builds the apps you try here.
            </p>
          )}
          <TryItOutLink />
        </section>
        {servedChain() && <FactoryInUseCard />}
        <SubnetScores />
      </div>
    </PageShell>
  );
}

function SubnetScores() {
  const subnet = useScores();
  const inUse = factoryInUse(useChain().data);
  if (subnet.isPending) {
    return (
      <p className="muted" role="status">
        Loading the latest scores…
      </p>
    );
  }
  if (subnet.isError) {
    return (
      <div className="subnet-status">
        <p className="notice notice--error" role="alert">
          {describeError(subnet.error)}
        </p>
        <button type="button" className="button button--outline" onClick={() => void subnet.refetch()}>
          Try again
        </button>
      </div>
    );
  }
  const { latest } = subnet.data;
  if (!latest) {
    return <p className="muted subnet-status">No rounds have been reported yet. Scores appear here after the first one.</p>;
  }
  const winners = roundsWon(subnet.data);
  // the time of the latest fetch keeps rendering pure and moves the chart's week on with each refresh
  const chart = scoreChartData(subnet.data, subnet.dataUpdatedAt);
  return (
    <>
      {latest.stale && (
        <p className="notice notice--accent" role="status">
          No round has completed since {formatDateTime(latest.completed_at)}. The validator may have stopped
          reporting, so these scores may be out of date.
        </p>
      )}
      {latest.judge_mode === "fixture" && (
        <p className="notice notice--accent">
          This validator scores at random for testing, so these scores say nothing about the factories.
        </p>
      )}
      {chart.rows.length > 0 && (
        <Suspense
          fallback={
            <p className="muted" role="status">
              Loading the chart…
            </p>
          }
        >
          <ScoreChart data={chart} />
        </Suspense>
      )}
      {winners.length > 0 && <RoundsWonCard winners={winners} rounds={subnet.data.history.length} />}
      <MinersTable round={latest} inUse={inUse} />
      <ReportedBy subnet={subnet.data} />
    </>
  );
}

function ReportedBy({ subnet }: { subnet: Scores }) {
  if (!subnet.validator) {
    return null;
  }
  const { hotkey } = subnet.validator;
  return (
    <p className="muted subnet-source">
      Scores as reported by the validator{" "}
      <span className="mono" title={hotkey}>
        {shortHotkey(hotkey)}
      </span>
      .
    </p>
  );
}
