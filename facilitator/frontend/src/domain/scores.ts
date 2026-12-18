import type { BuildFactory, ChainFactory, ChainStatus, MinerOutcome, PastRound, Scores, SubnetMiner } from "../api/types";

/** A score from 0 to 1 with two decimals: `0.75`. */
export function formatScore(score: number): string {
  return score.toFixed(2);
}

/** A scored miner's rank in its round: 1 and one more for each miner with a higher score, so ties share a rank. */
export function scoreRank(miners: readonly SubnetMiner[], score: number): number {
  return 1 + miners.filter((other) => other.score !== null && other.score > score).length;
}

/** The factory in use on the chain the page names, if it has one. */
export function factoryInUse(chain: ChainStatus | undefined): ChainFactory | undefined {
  return chain?.factories.find((factory) => factory.state === "in_use");
}

/** Whether a miner took part in a round with the factory that is in use now: the same miner and the same image. */
export function isInUse(miner: SubnetMiner, inUse: BuildFactory | undefined): boolean {
  return inUse?.miner_hotkey === miner.hotkey && inUse.image === miner.factory.image;
}

/** The category the validator scores every task's written requirements in. */
export const REQUIREMENTS_CATEGORY = "task-requirements";

/** A category's name for people: `visual-v1` reads "Visual v1". */
export function categoryLabel(category: string): string {
  const words = category.replaceAll("-", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** The categories any of these scores has: the written requirements first, then the checks by name. */
export function scoreCategories(scores: readonly { categories: Record<string, number> | null }[]): string[] {
  const names = new Set(scores.flatMap((score) => Object.keys(score.categories ?? {})));
  const checks = [...names].filter((name) => name !== REQUIREMENTS_CATEGORY).sort();
  return names.has(REQUIREMENTS_CATEGORY) ? [REQUIREMENTS_CATEGORY, ...checks] : checks;
}

export const OUTCOME_LABELS: Record<MinerOutcome, string> = {
  scored: "Scored",
  submission_rejected: "Factory failed",
  evaluation_unavailable: "Not evaluated",
  missing_result: "No result",
};

/**
 * Categorical line colours, warm to match the page and starting with its orange. The order is checked with the
 * dataviz palette validator against the white chart card: neighbouring colours stay apart for colour-blind readers,
 * so a series always takes the next slot, never a new hue. The ochre is low in contrast against white.
 */
export const SERIES_COLORS = [
  "#e8622c", // orange
  "#00849e", // teal
  "#dba32a", // ochre
  "#6b4c9a", // plum
  "#5b8c3a", // moss
  "#c75b84", // rose
  "#38609e", // slate blue
  "#a0522d", // sienna
] as const;

export interface ScoreSeries {
  hotkey: string;
  /** The factory's name in the latest round the miner took part in. */
  factory: string;
  color: string;
}

/** One chart row per round: each drawn miner's score (the total or the chosen category's), keyed by hotkey, and the miners with a new factory version. */
export interface ScoreRow {
  sequence: number;
  completed_at: string;
  scores: Record<string, number | null>;
  newVersions: string[];
}

export interface ScoreChartData {
  series: ScoreSeries[];
  rows: ScoreRow[];
  /** Miners that took part in the shown rounds but are not drawn. */
  hidden: number;
  /** The categories scored in the shown rounds, in the order `scoreCategories` gives. */
  categories: string[];
}

/** How far back from the latest round the score chart reaches. */
export const SCORE_CHART_PERIOD_MS = 7 * 24 * 60 * 60 * 1000;

/**
 * The rounds completed in the seven days up to the latest one and the miners to draw, at most one per colour:
 * the latest round's miners best first, then the others that took part most recently. Colours go by hotkey
 * order, so a miner keeps its colour while the same miners are drawn, whatever their ranks.
 *
 * The week ends at the latest round, a time the validator reported, because the visitor's clock may be wrong.
 * With a `category`, the rows hold each miner's score in that category instead of its total.
 */
export function scoreChartData(subnet: Scores, category?: string): ScoreChartData {
  const newest = subnet.history.at(-1);
  const since = newest === undefined ? 0 : Date.parse(newest.completed_at) - SCORE_CHART_PERIOD_MS;
  const history = subnet.history.filter((round) => Date.parse(round.completed_at) >= since);
  const factories = latestFactories(history);
  const recent = [...history].reverse().flatMap((round) => round.scores.map((score) => score.hotkey));
  const ranked = [...(subnet.latest?.miners.map((miner) => miner.hotkey) ?? []), ...recent];
  const everyone = [...new Set(ranked)];
  const drawn = everyone.slice(0, SERIES_COLORS.length).sort();
  return {
    series: SERIES_COLORS.flatMap((color, slot) => {
      const hotkey = drawn[slot];
      return hotkey === undefined ? [] : [{ hotkey, factory: factories.get(hotkey) ?? "", color }];
    }),
    rows: history.map((round) => ({
      sequence: round.sequence,
      completed_at: round.completed_at,
      scores: Object.fromEntries(
        drawn.map((hotkey) => {
          const score = round.scores.find((other) => other.hotkey === hotkey);
          return [hotkey, (category === undefined ? score?.score : score?.categories?.[category]) ?? null];
        }),
      ),
      newVersions: round.scores.filter((score) => score.new_version).map((score) => score.hotkey),
    })),
    hidden: everyone.length - drawn.length,
    categories: scoreCategories(history.flatMap((round) => round.scores)),
  };
}

export interface RoundsWon {
  hotkey: string;
  /** The factory's name in the latest round the miner took part in. */
  factory: string;
  wins: number;
  /** The number of the latest round the miner won. */
  lastWon: number;
}

/** The miners that won any shown round, the most wins first, then the most recent winner first. */
export function roundsWon(subnet: Scores): RoundsWon[] {
  const factories = latestFactories(subnet.history);
  const won = new Map<string, RoundsWon>();
  for (const round of subnet.history) {
    if (round.winner) {
      const earlier = won.get(round.winner);
      won.set(round.winner, {
        hotkey: round.winner,
        factory: factories.get(round.winner) ?? "",
        wins: (earlier?.wins ?? 0) + 1,
        lastWon: round.sequence,
      });
    }
  }
  return [...won.values()].sort((a, b) => b.wins - a.wins || b.lastWon - a.lastWon);
}

function latestFactories(history: PastRound[]): Map<string, string> {
  return new Map(history.flatMap((round) => round.scores.map((score) => [score.hotkey, score.factory] as const)));
}
