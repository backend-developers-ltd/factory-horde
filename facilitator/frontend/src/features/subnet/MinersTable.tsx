import type { BuildFactory, LatestRound } from "../../api/types";
import { shortDigest, shortHotkey } from "../../domain/factory";
import { categoryLabel, formatScore, isInUse, OUTCOME_LABELS, scoreCategories, scoreRank } from "../../domain/scores";
import { FactoryTags } from "./FactoryTags";

interface MinersTableProps {
  round: LatestRound;
  /** The factory in use on the chain the page names, if any. */
  inUse: BuildFactory | undefined;
}

/**
 * Every miner of the latest round, best first, the winner first among equal scores. When the validator reported
 * categories, the score column groups each miner's total with its score in each category.
 */
export function MinersTable({ round, inUse }: MinersTableProps) {
  const categories = scoreCategories(round.miners);
  const grouped = categories.length > 0;
  // without categories, the headers of a single header row
  const rowSpan = grouped ? 2 : undefined;
  // validators that compare the top factories head to head report each miner's rank
  const ranked = round.miners.some((miner) => miner.rank !== null);
  return (
    <section className="card subnet-table-card" aria-labelledby="miners-heading">
      <h2 id="miners-heading" className="card__title">
        Round {round.sequence}
      </h2>
      <div className="subnet-table__scroll">
        <table className="subnet-table">
          {grouped && (
            <>
              <colgroup span={3} />
              <colgroup span={1 + categories.length} />
              <colgroup />
            </>
          )}
          <thead>
            <tr>
              <th scope="col" rowSpan={rowSpan}>
                Rank
              </th>
              <th scope="col" rowSpan={rowSpan}>
                Factory
              </th>
              <th scope="col" rowSpan={rowSpan}>
                Miner
              </th>
              {grouped ? (
                <th scope="colgroup" colSpan={1 + categories.length} className="subnet-table__group">
                  Score
                </th>
              ) : (
                <th scope="col" className="subnet-table__number">
                  Score
                </th>
              )}
              <th scope="col" rowSpan={rowSpan}>
                Result
              </th>
            </tr>
            {grouped && (
              <tr>
                <th scope="col" className="subnet-table__number">
                  Total
                </th>
                {categories.map((category) => (
                  <th key={category} scope="col" className="subnet-table__number">
                    {categoryLabel(category)}
                  </th>
                ))}
              </tr>
            )}
          </thead>
          <tbody>
            {round.miners.map((miner) => (
              <tr key={miner.hotkey}>
                <td>{miner.rank ?? (miner.score === null ? "–" : scoreRank(round.miners, miner.score))}</td>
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
                <td className={grouped ? "subnet-table__number subnet-table__total" : "subnet-table__number"}>
                  {miner.score === null ? "–" : formatScore(miner.score)}
                </td>
                {categories.map((category) => {
                  const score = miner.categories?.[category];
                  return (
                    <td key={category} className="subnet-table__number">
                      {score === undefined ? "–" : formatScore(score)}
                    </td>
                  );
                })}
                <td>{OUTCOME_LABELS[miner.outcome]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {grouped && <p className="muted subnet-table__note">A miner’s total is the average of its scores in each check.</p>}
      {ranked && (
        <p className="muted subnet-table__note">
          Factories within 0.10 of the best total are compared in pairs on looks, function, build time and cost. Their
          points, out of 100, decide the rank among them. The others follow by total.
        </p>
      )}
    </section>
  );
}
