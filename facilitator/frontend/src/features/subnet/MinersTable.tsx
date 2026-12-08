import type { BuildFactory, LatestRound } from "../../api/types";
import { shortDigest, shortHotkey } from "../../domain/factory";
import { formatScore, isInUse, OUTCOME_LABELS, scoreRank } from "../../domain/scores";
import { FactoryTags } from "./FactoryTags";

interface MinersTableProps {
  round: LatestRound;
  /** The factory in use on the chain the page names, if any. */
  inUse: BuildFactory | undefined;
}

/** Every miner of the latest round, best first, the winner first among equal scores. */
export function MinersTable({ round, inUse }: MinersTableProps) {
  return (
    <section className="card subnet-table-card" aria-labelledby="miners-heading">
      <h2 id="miners-heading" className="card__title">
        Round {round.sequence}
      </h2>
      <div className="subnet-table__scroll">
        <table className="subnet-table">
          <thead>
            <tr>
              <th scope="col">Rank</th>
              <th scope="col">Factory</th>
              <th scope="col">Miner</th>
              <th scope="col" className="subnet-table__number">
                Score
              </th>
              <th scope="col">Result</th>
            </tr>
          </thead>
          <tbody>
            {round.miners.map((miner) => (
              <tr key={miner.hotkey}>
                <td>{miner.score === null ? "–" : scoreRank(round.miners, miner.score)}</td>
                <td>
                  {miner.factory.name} <span className="mono muted">@{shortDigest(miner.factory.image)}</span>
                  <FactoryTags
                    winner={miner.hotkey === round.winner}
                    inUse={isInUse(miner, inUse)}
                    newVersion={miner.new_version}
                  />
                </td>
                <td>
                  <span className="mono" title={miner.hotkey}>
                    {shortHotkey(miner.hotkey)}
                  </span>{" "}
                  <span className="muted">UID {miner.uid}</span>
                </td>
                <td className="subnet-table__number">{miner.score === null ? "–" : formatScore(miner.score)}</td>
                <td>{OUTCOME_LABELS[miner.outcome]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
