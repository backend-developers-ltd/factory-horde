import { useState } from "react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
  type DotItemDotProps,
  type TooltipContentProps,
  type TooltipValueType,
} from "recharts";
import { shortHotkey } from "../../domain/factory";
import type { Scores } from "../../api/types";
import { categoryLabel, formatScore, scoreChartData, type ScoreRow, type ScoreSeries } from "../../domain/scores";
import { formatDateTime } from "../../domain/time";

const HEIGHT = 320;
const SCORE_TICKS = [0, 0.25, 0.5, 0.75, 1];
// the selector's value for the total score; category names are never empty
const TOTAL = "";

function seriesName(series: ScoreSeries): string {
  return `${series.factory} · ${shortHotkey(series.hotkey)}`;
}

/**
 * Each drawn miner's total score, or its score in one chosen category, over the shown rounds; hovering a round lists
 * every drawn miner's score in it. A chosen category that the shown rounds no longer have falls back to the total.
 */
export function ScoreChart({ subnet }: { subnet: Scores }) {
  const [chosen, setChosen] = useState(TOTAL);
  const totals = scoreChartData(subnet);
  const category = totals.categories.includes(chosen) ? chosen : undefined;
  const { series, rows, hidden, categories } = category === undefined ? totals : scoreChartData(subnet, category);
  const measure = category === undefined ? "Scores" : `${categoryLabel(category)} scores`;
  return (
    <section className="card score-chart" aria-labelledby="scores-heading">
      <div className="score-chart__header">
        <div>
          <h2 id="scores-heading" className="card__title">
            Scores over time
          </h2>
          <p className="muted">In the 7 days up to the latest round</p>
        </div>
        {categories.length > 0 && (
          <label className="score-chart__measure">
            <span className="score-chart__measure-label">Show</span>
            <select
              className="score-chart__select"
              value={category ?? TOTAL}
              onChange={(event) => {
                setChosen(event.target.value);
              }}
            >
              <option value={TOTAL}>Total score</option>
              {categories.map((name) => (
                <option key={name} value={name}>
                  {categoryLabel(name)}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <div className="score-chart__plot" role="img" aria-label={`${measure} of ${series.length} miners over ${rows.length} rounds`}>
        <ResponsiveContainer width="100%" height={HEIGHT}>
          <LineChart data={rows} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
            <CartesianGrid vertical={false} />
            <XAxis dataKey="sequence" tickLine={false} minTickGap={24} />
            <YAxis domain={[0, 1]} ticks={SCORE_TICKS} tickFormatter={formatScore} tickLine={false} axisLine={false} width={44} />
            <Tooltip content={ScoreTooltip} />
            {series.length > 1 && <Legend iconType="plainline" />}
            {series.map((line) => (
              <Line
                key={line.hotkey}
                dataKey={`scores.${line.hotkey}`}
                name={seriesName(line)}
                stroke={line.color}
                strokeWidth={2}
                dot={scoreMarks(rows, line)}
                activeDot={{ r: 4 }}
                isAnimationActive={false}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
      {rows.some((row) => row.newVersions.length > 0) && (
        <p className="muted score-chart__note">
          <svg className="score-chart__ring-key" viewBox="0 0 12 12" aria-hidden="true">
            <circle cx="6" cy="6" r="4" />
          </svg>{" "}
          A ring marks a round in which the miner sent a new version of their factory.
        </p>
      )}
      {hidden > 0 && (
        <p className="muted score-chart__note">
          {hidden} more {hidden === 1 ? "miner is" : "miners are"} listed in the round’s table, not drawn.
        </p>
      )}
    </section>
  );
}

/**
 * Marks the scores a line alone does not show: a ring where the miner sent a new version of its factory,
 * and a dot for a score whose neighbouring rounds have none, which draws no line. Other scores need no mark.
 */
function scoreMarks(rows: ScoreRow[], series: ScoreSeries) {
  const scored = (index: number) => typeof rows[index]?.scores[series.hotkey] === "number";
  return function ScoreMark({ cx, cy, index }: DotItemDotProps) {
    if (cx === undefined || cy === undefined || !scored(index)) {
      return null;
    }
    if (rows[index]?.newVersions.includes(series.hotkey)) {
      return (
        <circle
          className="score-chart__version-ring"
          cx={cx}
          cy={cy}
          r={5}
          fill="var(--color-surface)"
          stroke={series.color}
          strokeWidth={2}
        />
      );
    }
    if (scored(index - 1) || scored(index + 1)) {
      return null;
    }
    return (
      <circle
        className="score-chart__isolated-dot"
        cx={cx}
        cy={cy}
        r={4}
        fill={series.color}
        stroke="var(--color-surface)"
        strokeWidth={2}
      />
    );
  };
}

/** Every drawn miner's value at the hovered round, the best first. */
function ScoreTooltip({ active, payload, label }: TooltipContentProps<TooltipValueType, string | number>) {
  const row = payload[0]?.payload as ScoreRow | undefined;
  if (!active || !row) {
    return null;
  }
  const entries = payload
    .filter((entry) => typeof entry.value === "number")
    .sort((a, b) => Number(b.value) - Number(a.value));
  return (
    <div className="score-tooltip">
      <p className="score-tooltip__title">
        Round {label} <span className="muted">· {formatDateTime(row.completed_at)}</span>
      </p>
      <ul className="score-tooltip__rows">
        {entries.map((entry) => (
          <li key={String(entry.dataKey)} className="score-tooltip__row">
            <svg className="score-tooltip__key" viewBox="0 0 14 2" aria-hidden="true">
              <line x1="0" y1="1" x2="14" y2="1" stroke={entry.color} strokeWidth="2" />
            </svg>
            <strong>{formatScore(Number(entry.value))}</strong>
            <span className="muted">
              {entry.name}
              {row.newVersions.includes(String(entry.dataKey).replace(/^scores\./, "")) && " · new version"}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
