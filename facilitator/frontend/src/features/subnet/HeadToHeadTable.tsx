import type { BuildFactory, LatestRound } from "../../api/types";
import { shortDigest } from "../../domain/factory";
import { isInUse } from "../../domain/scores";
import { FactoryTags } from "./FactoryTags";

const PARTS = ["looks", "function", "speed", "cost"] as const;

const PART_LABELS: Record<(typeof PARTS)[number], string> = {
  looks: "Looks",
  function: "Function",
  speed: "Speed",
  cost: "Cost",
};

/** Points out of 100 with one decimal: `67.5`. */
function formatPoints(points: number): string {
  return points.toFixed(1);
}

/** A build time in minutes and seconds: `6 min 2 s`, or `40 s` under a minute. */
function formatBuildTime(seconds: number): string {
  const whole = Math.round(seconds);
  const minutes = Math.floor(whole / 60);
  return minutes > 0 ? `${minutes} min ${whole % 60} s` : `${whole} s`;
}

interface HeadToHeadTableProps {
  round: LatestRound;
  /** The factory in use on the chain the page names, if any. */
  inUse: BuildFactory | undefined;
}

/** The latest round's miners compared head to head, the most points first, with each part the validator compared. */
export function HeadToHeadTable({ round, inUse }: HeadToHeadTableProps) {
  const compared = round.miners
    .flatMap((miner) => (miner.points ? [{ miner, points: miner.points }] : []))
    .sort((a, b) => b.points.total - a.points.total);
  const parts = PARTS.filter((part) => compared.some(({ points }) => points[part] !== undefined));
  return (
    <section className="card subnet-table-card" aria-labelledby="head-to-head-heading">
      <div>
        <h2 id="head-to-head-heading" className="card__title">
          Head-to-head
        </h2>
        <p className="muted">The factories within 0.10 of the best total, compared in pairs</p>
      </div>
      <div className="subnet-table__scroll">
        <table className="subnet-table">
          <colgroup span={2} />
          <colgroup span={1 + parts.length} />
          <colgroup />
          <thead>
            <tr>
              <th scope="col" rowSpan={2}>
                Rank
              </th>
              <th scope="col" rowSpan={2}>
                Factory
              </th>
              <th scope="colgroup" colSpan={1 + parts.length} className="subnet-table__group">
                Points
              </th>
              <th scope="col" rowSpan={2} className="subnet-table__number">
                Build time
              </th>
            </tr>
            <tr>
              <th scope="col" className="subnet-table__number">
                Total
              </th>
              {parts.map((name) => (
                <th key={name} scope="col" className="subnet-table__number">
                  {PART_LABELS[name]}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {compared.map(({ miner, points }, index) => (
              <tr key={miner.hotkey}>
                <td>{miner.rank ?? index + 1}</td>
                <td>
                  {miner.factory.name} <span className="mono muted">@{shortDigest(miner.factory.image)}</span>
                  <FactoryTags
                    winner={miner.hotkey === round.winner}
                    inUse={isInUse(miner, inUse)}
                    newVersion={miner.new_version}
                  />
                </td>
                <td className="subnet-table__number subnet-table__total">{formatPoints(points.total)}</td>
                {parts.map((name) => {
                  const value = points[name];
                  return (
                    <td key={name} className="subnet-table__number">
                      {value === undefined ? "–" : formatPoints(value)}
                    </td>
                  );
                })}
                <td className="subnet-table__number">
                  {miner.build_seconds === null ? "–" : formatBuildTime(miner.build_seconds)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted subnet-table__note">Points are a factory’s average per pair, out of 100.</p>
    </section>
  );
}
