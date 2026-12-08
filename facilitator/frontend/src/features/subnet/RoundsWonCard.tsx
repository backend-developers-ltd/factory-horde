import { shortHotkey } from "../../domain/factory";
import type { RoundsWon } from "../../domain/scores";

interface RoundsWonCardProps {
  winners: RoundsWon[];
  /** How many rounds are shown, and so counted. */
  rounds: number;
}

/** Which miners won the shown rounds, the most wins first. */
export function RoundsWonCard({ winners, rounds }: RoundsWonCardProps) {
  return (
    <section className="card subnet-table-card" aria-labelledby="rounds-won-heading">
      <div>
        <h2 id="rounds-won-heading" className="card__title">
          Rounds won
        </h2>
        <p className="muted">
          In the last {rounds} {rounds === 1 ? "round" : "rounds"}
        </p>
      </div>
      <div className="subnet-table__scroll">
        <table className="subnet-table">
          <thead>
            <tr>
              <th scope="col">Factory</th>
              <th scope="col">Miner</th>
              <th scope="col" className="subnet-table__number">
                Won
              </th>
              <th scope="col" className="subnet-table__number">
                Last won
              </th>
            </tr>
          </thead>
          <tbody>
            {winners.map((winner) => (
              <tr key={winner.hotkey}>
                <td>{winner.factory}</td>
                <td>
                  <span className="mono" title={winner.hotkey}>
                    {shortHotkey(winner.hotkey)}
                  </span>
                </td>
                <td className="subnet-table__number">{winner.wins}</td>
                <td className="subnet-table__number">Round {winner.lastWon}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
