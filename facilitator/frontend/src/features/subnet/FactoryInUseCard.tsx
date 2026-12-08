import type { BuildFactory, LatestRound } from "../../api/types";
import { factoryName, formatIncentive, shortDigest, shortHotkey } from "../../domain/factory";
import { factoryInUse, formatScore, isInUse, OUTCOME_LABELS } from "../../domain/scores";
import { formatDateTime } from "../../domain/time";
import { useChain, useScores } from "../../state/queries";
import { FactoryTags } from "./FactoryTags";

/**
 * The factory in use, which builds the apps tried here: the one with the most incentive on the chain the page names,
 * with how the shown validator scored it in its latest round. Shown only on a page that names a chain.
 */
export function FactoryInUseCard() {
  const chain = useChain();
  const subnet = useScores();
  // undefined until the scores are loaded, null when no round was reported
  const latest = subnet.data?.latest;
  if (!chain.data) {
    return null;
  }
  const inUse = factoryInUse(chain.data);
  if (!inUse) {
    return (
      <section className="card factory-card" aria-labelledby="factory-heading">
        <div className="factory-card__identity">
          <p className="factory-card__eyebrow">Builds the apps you try here</p>
          <h2 id="factory-heading" className="factory-card__name">
            No factory in use
          </h2>
          <p className="muted">The facilitator has not chosen a factory from the chain yet.</p>
        </div>
      </section>
    );
  }
  const scored = latest?.miners.find((miner) => isInUse(miner, inUse));
  return (
    <section className="card factory-card" aria-labelledby="factory-heading">
      <div className="factory-card__identity">
        <p className="factory-card__eyebrow">Builds the apps you try here</p>
        <h2 id="factory-heading" className="factory-card__name">
          {factoryName(inUse.image)}
        </h2>
        <p className="muted factory-card__digest">
          <span className="mono" title={inUse.image}>
            @{shortDigest(inUse.image)}
          </span>
          <FactoryTags inUse={false} newVersion={scored?.new_version ?? false} />
        </p>
      </div>
      <div className="factory-card__score">
        <p className="factory-card__label">Latest score</p>
        <p className="factory-card__score-value">{scored?.score == null ? "–" : formatScore(scored.score)}</p>
      </div>
      <dl className="factory-card__facts">
        <div>
          <dt className="factory-card__label">Miner</dt>
          <dd>
            <span className="mono" title={inUse.miner_hotkey}>
              {shortHotkey(inUse.miner_hotkey)}
            </span>
            {scored && <span className="muted"> UID {scored.uid}</span>}
          </dd>
        </div>
        <div>
          <dt className="factory-card__label">Incentive</dt>
          <dd>{formatIncentive(inUse.incentive)}</dd>
        </div>
        <div>
          <dt className="factory-card__label">Latest round</dt>
          <dd>
            <LatestRoundText round={latest} failed={subnet.isError} inUse={inUse} />
          </dd>
        </div>
      </dl>
    </section>
  );
}

interface LatestRoundTextProps {
  /** Undefined while the scores are not loaded, null when no round was reported. */
  round: LatestRound | null | undefined;
  /** Loading the scores failed; the scores below say so and offer to try again. */
  failed: boolean;
  inUse: BuildFactory;
}

/** How the factory in use took part in the latest round: its result there, or that it was not in it. */
function LatestRoundText({ round, failed, inUse }: LatestRoundTextProps) {
  if (round === undefined) {
    return <span className="muted">{failed ? "Scores not loaded" : "Loading…"}</span>;
  }
  if (round === null) {
    return <span className="muted">No rounds reported yet</span>;
  }
  const scored = round.miners.find((miner) => isInUse(miner, inUse));
  if (!scored) {
    return <span className="muted">Not in round {round.sequence}</span>;
  }
  return (
    <>
      {round.sequence}
      <span className="muted">
        {" "}
        · {formatDateTime(round.completed_at)}
        {scored.score === null && ` · ${OUTCOME_LABELS[scored.outcome]}`}
      </span>
    </>
  );
}
