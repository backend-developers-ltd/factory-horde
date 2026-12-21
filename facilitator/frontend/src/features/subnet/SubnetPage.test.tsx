import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, vi } from "vitest";
import { categoryLabel, scoreChartData, SERIES_COLORS } from "../../domain/scores";
import { SCORES_POLL_MS } from "../../state/polling";
import { type FakeReply, ok } from "../../test/fakeApi";
import {
  ALICE,
  BOB,
  briefedProjectFixture,
  catalogFixture,
  chainFixture,
  CHARLIE,
  DAVE,
  scoresFixture,
} from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";
import type { PastRound, Scores, SubnetMiner } from "../../api/types";

afterEach(() => {
  document.head.querySelectorAll('meta[name="facilitator-chain"]').forEach((meta) => {
    meta.remove();
  });
  vi.useRealTimers();
});

/** Names a chain in the page, as Django does in the `index.html` of a facilitator that follows one. */
function serveChain(name: string) {
  const meta = document.createElement("meta");
  meta.name = "facilitator-chain";
  meta.content = name;
  document.head.append(meta);
}

const BOB_IMAGE = `ghcr.io/example/other-factory@sha256:${"1".repeat(64)}`;

/** A past round in which each listed miner of the fixture took part with the given score. */
function pastRound(
  sequence: number,
  winner: string | null,
  scores: Partial<Record<"alice" | "bob", number | null>>,
  newVersions: string[] = [],
): PastRound {
  const miners = { alice: [ALICE, "example/factory"], bob: [BOB, "example/other-factory"] } as const;
  return {
    sequence,
    completed_at: `2026-10-0${sequence}T12:00:30Z`,
    winner,
    scores: Object.entries(scores).map(([name, score]) => {
      const [hotkey, factory] = miners[name as keyof typeof miners];
      return { hotkey, factory, score, categories: null, new_version: newVersions.includes(hotkey) };
    }),
  };
}

/** The dashboard as a validator that does not report categories sends it. */
function withoutCategories(subnet: Scores): Scores {
  return {
    ...subnet,
    latest: subnet.latest && {
      ...subnet.latest,
      miners: subnet.latest.miners.map((miner) => ({ ...miner, categories: null })),
    },
    history: subnet.history.map((round) => ({
      ...round,
      scores: round.scores.map((score) => ({ ...score, categories: null })),
    })),
  };
}

/** The fixture with Alice scored in the requirements and `visual-v1`, but not in `wayfinding-v1`, in round 2. */
function aliceWithoutWayfinding(): Scores {
  const subnet = scoresFixture();
  const categories = { "task-requirements": 0.7, "visual-v1": 0.5 };
  return {
    ...subnet,
    latest: subnet.latest && {
      ...subnet.latest,
      miners: subnet.latest.miners.map((miner) => (miner.hotkey === ALICE ? { ...miner, categories } : miner)),
    },
  };
}

function rowTexts(table: HTMLElement): string[][] {
  return within(table)
    .getAllByRole("row")
    .map((row) => within(row).queryAllByRole("cell").map((cell) => cell.textContent));
}

describe("subnet dashboard", () => {
  test("is the home page and names the validator whose scores it shows", async ({ api }) => {
    api.on("GET", "scores/", ok(scoresFixture())).on("GET", "project/", ok(null));

    renderApp("/");

    expect(screen.getByRole("heading", { level: 1, name: "Factories that build apps" })).toBeInTheDocument();
    await screen.findByRole("region", { name: "Round 2" });
    expect(screen.getByText(/^Scores as reported/)).toHaveTextContent(
      "Scores as reported by the validator 5HGj…Maw.",
    );
  });

  test("ranks the latest round's miners, unscored last", async ({ api }) => {
    api.on("GET", "scores/", ok(withoutCategories(scoresFixture()))).on("GET", "project/", ok(null));

    renderApp("/");

    const round = await screen.findByRole("region", { name: "Round 2" });
    const table = within(round).getByRole("table");
    expect(within(table).getAllByRole("columnheader").map((header) => header.textContent)).toEqual([
      "Rank",
      "Factory",
      "Miner",
      "Score",
      "Result",
    ]);
    expect(rowTexts(table)).toEqual([
      [],
      ["1", "example/other-factory @111111…WinnerNew version", "5FHn…4ty UID 3", "0.90", "Scored"],
      ["2", "example/factory @aaaaaa…", "5Grw…tQY UID 2", "0.60", "Scored"],
      ["–", "example/fourth-factory @ffffff…", "5DAA…XFy UID 5", "–", "No result"],
    ]);
    expect(round).not.toHaveTextContent("average");
    expect(screen.queryByRole("region", { name: "Head-to-head" })).not.toBeInTheDocument();
  });

  test("compares the top factories head to head under the round, the most points first", async ({ api }) => {
    const subnet = scoresFixture();
    const compared: Record<string, Partial<SubnetMiner>> = {
      [BOB]: { rank: 2, build_seconds: 40, points: { total: 52.5, looks: 17.5, function: 35.0, speed: 0.0 } },
      [ALICE]: { rank: 1, build_seconds: 362, points: { total: 67.5, looks: 35.0, function: 17.5, speed: 7.5 } },
    };
    const latest = subnet.latest && {
      ...subnet.latest,
      miners: subnet.latest.miners.map((miner) => ({ ...miner, ...compared[miner.hotkey] })),
    };
    api.on("GET", "scores/", ok({ ...subnet, latest })).on("GET", "project/", ok(null));

    renderApp("/");

    const round = await screen.findByRole("region", { name: "Round 2" });
    expect(rowTexts(within(round).getByRole("table")).map((cells) => cells.slice(0, 2))).toEqual([
      [],
      [],
      ["2", "example/other-factory @111111…WinnerNew version"],
      ["1", "example/factory @aaaaaa…"],
      ["–", "example/fourth-factory @ffffff…"],
    ]);
    expect(round).toHaveTextContent("Their points, out of 100, decide the rank among them.");
    const headToHead = screen.getByRole("region", { name: "Head-to-head" });
    const table = within(headToHead).getByRole("table");
    expect(within(table).getAllByRole("columnheader").map((header) => header.textContent)).toEqual([
      "Rank",
      "Factory",
      "Points",
      "Build time",
      "Total",
      "Looks",
      "Function",
      "Speed",
    ]);
    expect(rowTexts(table)).toEqual([
      [],
      [],
      ["1", "example/factory @aaaaaa…", "67.5", "35.0", "17.5", "7.5", "6 min 2 s"],
      ["2", "example/other-factory @111111…WinnerNew version", "52.5", "17.5", "35.0", "0.0", "40 s"],
    ]);
  });

  test("lists each check's score beside the total under one score heading", async ({ api }) => {
    api.on("GET", "scores/", ok(aliceWithoutWayfinding())).on("GET", "project/", ok(null));

    renderApp("/");

    const round = await screen.findByRole("region", { name: "Round 2" });
    const table = within(round).getByRole("table");
    const headers = within(table).getAllByRole("columnheader");
    expect(headers.map((header) => [header.textContent, header.getAttribute("scope"), header.getAttribute("colspan")])).toEqual([
      ["Rank", "col", null],
      ["Factory", "col", null],
      ["Miner", "col", null],
      ["Score", "colgroup", "4"],
      ["Result", "col", null],
      ["Total", "col", null],
      ["Task requirements", "col", null],
      ["Visual v1", "col", null],
      ["Wayfinding v1", "col", null],
    ]);
    expect(rowTexts(table)).toEqual([
      [],
      [],
      ["1", "example/other-factory @111111…WinnerNew version", "5FHn…4ty UID 3", "0.90", "1.00", "0.90", "0.80", "Scored"],
      ["2", "example/factory @aaaaaa…", "5Grw…tQY UID 2", "0.60", "0.70", "0.50", "–", "Scored"],
      ["–", "example/fourth-factory @ffffff…", "5DAA…XFy UID 5", "–", "–", "–", "–", "No result"],
    ]);
    expect(round).toHaveTextContent("A miner’s total is the average of its scores in each check.");
  });

  test("gives tied miners the same rank and marks the winner among them", async ({ api }) => {
    // as the API sends them: Alice ties with Bob and won, so she comes first
    const order = [ALICE, BOB, DAVE];
    const subnet = scoresFixture();
    const latest = subnet.latest && {
      ...subnet.latest,
      winner: ALICE,
      miners: subnet.latest.miners
        .map((miner) => ({ ...miner, score: miner.hotkey === ALICE ? 0.9 : miner.score, new_version: false }))
        .sort((a, b) => order.indexOf(a.hotkey) - order.indexOf(b.hotkey)),
    };
    api.on("GET", "scores/", ok({ ...subnet, latest })).on("GET", "project/", ok(null));

    renderApp("/");

    const round = await screen.findByRole("region", { name: "Round 2" });
    expect(rowTexts(within(round).getByRole("table")).map((cells) => cells.slice(0, 2))).toEqual([
      [],
      [],
      ["1", "example/factory @aaaaaa…Winner"],
      ["1", "example/other-factory @111111…"],
      ["–", "example/fourth-factory @ffffff…"],
    ]);
  });

  test("draws and names a line per miner", async ({ api }) => {
    api.on("GET", "scores/", ok(scoresFixture())).on("GET", "project/", ok(null));

    renderApp("/");

    const chart = await screen.findByRole("region", { name: "Scores over time" });
    expect(chart).toHaveTextContent("In the 7 days up to the latest round");
    expect(within(chart).getByRole("img", { name: "Scores of 4 miners over 2 rounds" })).toBeInTheDocument();
    expect(chart.querySelectorAll(".recharts-line")).toHaveLength(4);
    expect(chart.querySelectorAll(".score-chart__isolated-dot")).toHaveLength(0);
    expect([...chart.querySelectorAll(".recharts-legend-item-text")].map((item) => item.textContent).sort()).toEqual([
      "example/factory · 5Grw…tQY",
      "example/fourth-factory · 5DAA…XFy",
      "example/other-factory · 5FHn…4ty",
      "example/third-factory · 5FLS…59Y",
    ]);
    expect(chart.querySelectorAll(".score-chart__version-ring")).toHaveLength(1);
    expect(chart).toHaveTextContent("A ring marks a round in which the miner sent a new version of their factory.");
  });

  test("shows the total or one check's scores, as the visitor chooses", async ({ api }) => {
    api.on("GET", "scores/", ok(scoresFixture())).on("GET", "project/", ok(null));
    const { user } = renderApp("/");

    const chart = await screen.findByRole("region", { name: "Scores over time" });
    const choice = within(chart).getByRole("combobox", { name: "Show" });
    expect(within(choice).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "Total score",
      "Task requirements",
      "Visual v1",
      "Wayfinding v1",
    ]);
    expect(choice).toHaveDisplayValue("Total score");
    expect(chart.querySelectorAll(".score-chart__isolated-dot")).toHaveLength(0);

    await user.selectOptions(choice, "Visual v1");

    expect(within(chart).getByRole("img", { name: "Visual v1 scores of 4 miners over 2 rounds" })).toBeInTheDocument();
    expect(chart.querySelectorAll(".recharts-line")).toHaveLength(4);
    // Alice has a visual-v1 score only in round 1, so it draws no line
    expect(chart.querySelectorAll(".score-chart__isolated-dot")).toHaveLength(1);
    expect(chart.querySelector(".score-chart__isolated-dot")).toHaveAttribute("fill", SERIES_COLORS[3]);
  });

  test("shows the total again when the chosen check is no longer in the shown rounds", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const subnet = scoresFixture();
    const withoutWayfinding = scoresFixture({
      history: subnet.history.map((round) => ({
        ...round,
        scores: round.scores.map((score) =>
          score.hotkey === BOB && round.sequence === 2
            ? { ...score, categories: { "task-requirements": 1.0, "visual-v1": 0.9 } }
            : score,
        ),
      })),
    });
    api
      .once("GET", "scores/", ok(subnet))
      .on("GET", "scores/", ok(withoutWayfinding))
      .on("GET", "project/", ok(null));
    const { user } = renderApp("/");
    const chart = await screen.findByRole("region", { name: "Scores over time" });
    await user.selectOptions(within(chart).getByRole("combobox", { name: "Show" }), "Wayfinding v1");
    expect(within(chart).getByRole("img", { name: "Wayfinding v1 scores of 4 miners over 2 rounds" })).toBeInTheDocument();

    await act(() => vi.advanceTimersByTimeAsync(SCORES_POLL_MS));

    expect(await within(chart).findByRole("img", { name: "Scores of 4 miners over 2 rounds" })).toBeInTheDocument();
    const choice = within(chart).getByRole("combobox", { name: "Show" });
    expect(choice).toHaveDisplayValue("Total score");
    expect(within(choice).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "Total score",
      "Task requirements",
      "Visual v1",
    ]);
  });

  test("offers no choice of scores when no shown round has categories", async ({ api }) => {
    api.on("GET", "scores/", ok(withoutCategories(scoresFixture()))).on("GET", "project/", ok(null));

    renderApp("/");

    const chart = await screen.findByRole("region", { name: "Scores over time" });
    expect(within(chart).getByRole("img", { name: "Scores of 4 miners over 2 rounds" })).toBeInTheDocument();
    expect(within(chart).queryByRole("combobox")).not.toBeInTheDocument();
  });

  test("marks a score between two rounds without one, which draws no line", async ({ api }) => {
    const subnet = scoresFixture({
      history: [
        pastRound(1, ALICE, { alice: 0.5, bob: null }),
        pastRound(2, BOB, { alice: 0.6, bob: 0.8 }),
        pastRound(3, ALICE, { alice: 0.7, bob: null }),
      ],
    });
    api.on("GET", "scores/", ok(subnet)).on("GET", "project/", ok(null));

    renderApp("/");

    const chart = await screen.findByRole("region", { name: "Scores over time" });
    expect(chart.querySelectorAll(".score-chart__isolated-dot")).toHaveLength(1);
    expect(chart.querySelector(".score-chart__isolated-dot")).toHaveAttribute("fill", SERIES_COLORS[1]);
    expect(chart.querySelectorAll(".score-chart__version-ring")).toHaveLength(0);
    expect(chart).not.toHaveTextContent("A ring marks");
  });

  test("tells who won the shown rounds", async ({ api }) => {
    const subnet = scoresFixture({
      history: [
        pastRound(1, BOB, { alice: 0.4, bob: 0.5 }),
        pastRound(2, ALICE, { alice: 0.7, bob: 0.5 }),
        pastRound(3, null, { alice: null, bob: null }),
        pastRound(4, ALICE, { alice: 0.8, bob: 0.6 }),
        pastRound(5, BOB, { alice: 0.6, bob: 0.8 }, [BOB]),
        pastRound(6, BOB, { alice: 0.6, bob: 0.9 }),
        pastRound(7, BOB, { bob: 0.9 }),
      ],
    });
    api.on("GET", "scores/", ok(subnet)).on("GET", "project/", ok(null));

    renderApp("/");

    const won = await screen.findByRole("region", { name: "Rounds won" });
    expect(won).toHaveTextContent("In the last 7 rounds");
    expect(rowTexts(within(won).getByRole("table"))).toEqual([
      [],
      ["example/other-factory", "5FHn…4ty", "4", "Round 7"],
      ["example/factory", "5Grw…tQY", "2", "Round 4"],
    ]);
  });

  test("lists winners with as many wins by their latest win first", async ({ api }) => {
    api.on("GET", "scores/", ok(scoresFixture())).on("GET", "project/", ok(null));

    renderApp("/");

    const won = await screen.findByRole("region", { name: "Rounds won" });
    expect(rowTexts(within(won).getByRole("table"))).toEqual([
      [],
      ["example/other-factory", "5FHn…4ty", "1", "Round 2"],
      ["example/factory", "5Grw…tQY", "1", "Round 1"],
    ]);
  });

  test("warns when no round has completed for a while", async ({ api }) => {
    const subnet = scoresFixture();
    api
      .on("GET", "scores/", ok({ ...subnet, latest: subnet.latest && { ...subnet.latest, stale: true } }))
      .on("GET", "project/", ok(null));

    renderApp("/");

    expect(
      await screen.findByText(
        "No round has completed since 1 Oct 2026, 16:00. The validator may have stopped reporting, so these scores may be out of date.",
      ),
    ).toBeInTheDocument();
  });

  test("shows and marks the factory in use, which builds the apps here, on a page that names a chain", async ({ api }) => {
    serveChain("mainnet");
    const chain = chainFixture({
      chain: "mainnet",
      factories: [
        { miner_hotkey: BOB, image: BOB_IMAGE, incentive: 0.8, state: "in_use" },
        { miner_hotkey: ALICE, image: `ghcr.io/example/factory@sha256:${"a".repeat(64)}`, incentive: 0.2, state: null },
      ],
    });
    api.on("GET", "scores/", ok(scoresFixture())).on("GET", "project/", ok(null)).on("GET", "chain/", ok(chain));

    renderApp("/");

    const card = await screen.findByRole("region", { name: "example/other-factory" });
    expect(card).toHaveTextContent("Builds the apps you try here");
    expect(card).toHaveTextContent("@111111…New version");
    expect(card).toHaveTextContent("Latest score0.90");
    expect(card).toHaveTextContent("Miner5FHn…4ty UID 3");
    expect(card).toHaveTextContent("Incentive80%");
    expect(card).toHaveTextContent("Latest round2 · 1 Oct 2026, 16:00");
    const round = await screen.findByRole("region", { name: "Round 2" });
    expect(rowTexts(within(round).getByRole("table")).map((cells) => cells[1])).toEqual([
      undefined,
      undefined,
      "example/other-factory @111111…Winner★ In useNew version",
      "example/factory @aaaaaa…",
      "example/fourth-factory @ffffff…",
    ]);
    expect(
      screen.getByText(
        "Validators’ scores decide each miner’s share of the subnet’s incentive. The factory with the largest share is the one in use: it builds the apps you try here.",
      ),
    ).toBeInTheDocument();
  });

  test("shows no score for the factory in use when its miner was scored with another image", async ({ api }) => {
    serveChain("mainnet");
    const newer = `ghcr.io/example/other-factory@sha256:${"2".repeat(64)}`;
    const chain = chainFixture({ factories: [{ miner_hotkey: BOB, image: newer, incentive: 1, state: "in_use" }] });
    api.on("GET", "scores/", ok(scoresFixture())).on("GET", "project/", ok(null)).on("GET", "chain/", ok(chain));

    renderApp("/");

    const card = await screen.findByRole("region", { name: "example/other-factory" });
    expect(card).toHaveTextContent("@222222…");
    expect(card).toHaveTextContent("Latest score–");
    expect(card).toHaveTextContent("Miner5FHn…4tyIncentive");
    expect(card).toHaveTextContent("Latest roundNot in round 2");
    await screen.findByRole("region", { name: "Round 2" });
    expect(screen.queryByText("In use")).not.toBeInTheDocument();
  });

  test("neither asks for the chain nor mentions the factory in use when the page names no chain", async ({ api }) => {
    api.on("GET", "scores/", ok(scoresFixture())).on("GET", "project/", ok(null));

    renderApp("/");

    await screen.findByRole("region", { name: "Round 2" });
    expect(screen.queryByText("Builds the apps you try here")).not.toBeInTheDocument();
    expect(screen.queryByText("In use")).not.toBeInTheDocument();
    expect(screen.queryByText(/the one in use/)).not.toBeInTheDocument();
    expect(api.requestsTo("GET", "chain/")).toEqual([]);
  });

  test("warns that a fixture validator's scores are random", async ({ api }) => {
    const subnet = scoresFixture();
    api
      .on("GET", "scores/", ok({ ...subnet, latest: subnet.latest && { ...subnet.latest, judge_mode: "fixture" } }))
      .on("GET", "project/", ok(null));

    renderApp("/");

    expect(
      await screen.findByText("This validator scores at random for testing, so these scores say nothing about the factories."),
    ).toBeInTheDocument();
  });

  test("tells why the factory in use has no score in the latest round", async ({ api }) => {
    serveChain("mainnet");
    const subnet = scoresFixture();
    const latest = subnet.latest && {
      ...subnet.latest,
      winner: null,
      miners: subnet.latest.miners.map((miner) => ({ ...miner, score: null, outcome: "submission_rejected" as const })),
    };
    const chain = chainFixture({ factories: [{ miner_hotkey: BOB, image: BOB_IMAGE, incentive: 1, state: "in_use" }] });
    api
      .on("GET", "scores/", ok({ ...subnet, latest }))
      .on("GET", "project/", ok(null))
      .on("GET", "chain/", ok(chain));

    renderApp("/");

    const card = await screen.findByRole("region", { name: "example/other-factory" });
    expect(await within(card).findByText("Factory failed", { exact: false })).toBeInTheDocument();
    expect(card).toHaveTextContent("Latest score–");
    expect(card).toHaveTextContent("Latest round2 · 1 Oct 2026, 16:00 · Factory failed");
  });

  test("waits for the scores before telling how the factory in use did", async ({ api }) => {
    serveChain("refinery");
    let answer: (reply: FakeReply) => void = () => undefined;
    const scores = new Promise<FakeReply>((resolve) => {
      answer = resolve;
    });
    api
      .on("GET", "scores/", () => scores)
      .on("GET", "project/", ok(null))
      .on("GET", "chain/", ok(chainFixture()));

    renderApp("/");

    const card = await screen.findByRole("region", { name: "owner/fh-miner-pipeline" });
    expect(card).toHaveTextContent("Latest score–");
    expect(card).toHaveTextContent("Latest roundLoading…");
    answer({ status: 503, body: { detail: "The facilitator is restarting." } });
    expect(await within(card).findByText("Scores not loaded")).toBeInTheDocument();
    expect(card).not.toHaveTextContent("No rounds reported yet");
  });

  test("says so when the facilitator has not chosen a factory from the chain", async ({ api }) => {
    serveChain("refinery");
    api
      .on("GET", "scores/", ok(scoresFixture()))
      .on("GET", "project/", ok(null))
      .on("GET", "chain/", ok(chainFixture({ factories: [] })));

    renderApp("/");

    expect(await screen.findByRole("region", { name: "No factory in use" })).toHaveTextContent(
      "The facilitator has not chosen a factory from the chain yet.",
    );
  });

  test("still invites visitors in before the first round", async ({ api }) => {
    api.on("GET", "scores/", ok({ validator: null, latest: null, history: [] })).on("GET", "project/", ok(null));

    renderApp("/");

    expect(
      await screen.findByText("No rounds have been reported yet. Scores appear here after the first one."),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Try it out" })).toHaveAttribute("href", "/try");
  });

  test("shows the factory in use before the first round", async ({ api }) => {
    serveChain("refinery");
    api
      .on("GET", "scores/", ok({ validator: null, latest: null, history: [] }))
      .on("GET", "project/", ok(null))
      .on("GET", "chain/", ok(chainFixture()));

    renderApp("/");

    const card = await screen.findByRole("region", { name: "owner/fh-miner-pipeline" });
    expect(await within(card).findByText("No rounds reported yet")).toBeInTheDocument();
    expect(card).toHaveTextContent("Incentive90%");
  });

  test("loads the scores again after a failure", async ({ api }) => {
    api
      .once("GET", "scores/", { status: 503, body: { detail: "The facilitator is restarting." } })
      .on("GET", "scores/", ok(scoresFixture()))
      .on("GET", "project/", ok(null));
    const { user } = renderApp("/");

    expect(await screen.findByRole("alert")).toHaveTextContent("The facilitator is restarting.");
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("region", { name: "Round 2" })).toBeInTheDocument();
  });

  test("refreshes the scores every minute", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const subnet = scoresFixture();
    api
      .once("GET", "scores/", ok({ ...subnet, latest: subnet.latest && { ...subnet.latest, sequence: 1 } }))
      .on("GET", "scores/", ok(subnet))
      .on("GET", "project/", ok(null));
    renderApp("/");
    await screen.findByRole("region", { name: "Round 1" });

    await act(() => vi.advanceTimersByTimeAsync(SCORES_POLL_MS));

    expect(await screen.findByRole("region", { name: "Round 2" })).toBeInTheDocument();
  });

  test("opens the wizard with Try it out", async ({ api }) => {
    api
      .on("GET", "scores/", ok(scoresFixture()))
      .serveWizard(catalogFixture(), null);
    const { user } = renderApp("/");

    await user.click(await screen.findByRole("link", { name: "Try it out" }));

    expect(await screen.findByRole("heading", { level: 1, name: "First, how technical are you?" })).toBeInTheDocument();
  });

  test("leads a visitor with a project back to it", async ({ api }) => {
    api
      .on("GET", "scores/", ok(scoresFixture()))
      .serveWizard(catalogFixture(), briefedProjectFixture({ step: "idea" }));
    const { user } = renderApp("/");

    await user.click(await screen.findByRole("link", { name: "Continue your project" }));

    expect(await screen.findByRole("heading", { level: 1, name: "What should we build?" })).toBeInTheDocument();
  });

  test("leaves unknown addresses for the dashboard", async ({ api }) => {
    api.on("GET", "scores/", ok(scoresFixture())).on("GET", "project/", ok(null));

    renderApp("/no-such-page");

    expect(await screen.findByRole("heading", { level: 1, name: "Factories that build apps" })).toBeInTheDocument();
  });
});

describe("score chart data", () => {
  test("keeps a miner's colour when ranks change", () => {
    const subnet = scoresFixture();
    const reordered = scoresFixture({
      latest: subnet.latest && { ...subnet.latest, miners: [...subnet.latest.miners].reverse() },
    });

    const colours = (data: ReturnType<typeof scoreChartData>) =>
      Object.fromEntries(data.series.map((series) => [series.hotkey, series.color]));

    expect(colours(scoreChartData(reordered))).toEqual(colours(scoreChartData(subnet)));
    expect(colours(scoreChartData(subnet))).toEqual({
      [DAVE]: SERIES_COLORS[0],
      [BOB]: SERIES_COLORS[1],
      [CHARLIE]: SERIES_COLORS[2],
      [ALICE]: SERIES_COLORS[3],
    });
  });

  test("draws at most one miner per colour, preferring the latest round's best", () => {
    const hotkeys = Array.from({ length: 10 }, (_, index) => `5Miner${String(index).padStart(2, "0")}`);
    const subnet = scoresFixture({
      latest: null,
      history: [
        {
          sequence: 1,
          completed_at: "2026-10-01T14:00:30Z",
          winner: null,
          scores: hotkeys.map((hotkey, index) => ({
            hotkey,
            factory: `example/f${index}`,
            score: index / 10,
            categories: null,
            new_version: false,
          })),
        },
        {
          sequence: 2,
          completed_at: "2026-10-01T16:00:30Z",
          winner: null,
          scores: hotkeys
            .slice(2)
            .map((hotkey) => ({ hotkey, factory: "example/new", score: 0.5, categories: null, new_version: true })),
        },
      ],
    });

    const data = scoreChartData(subnet);

    expect(data.series.map((series) => series.hotkey)).toEqual(hotkeys.slice(2));
    expect(data.series[0]?.factory).toBe("example/new");
    expect(data.hidden).toBe(2);
    expect(data.rows).toHaveLength(2);
  });

  test("shows only the rounds completed in the seven days up to the latest one", () => {
    // the latest round completed at 2026-10-08T12:00:30Z
    const rounds = (firstCompletedAt: string) => [
      { ...pastRound(1, BOB, { bob: 0.5 }), completed_at: firstCompletedAt },
      pastRound(2, ALICE, { alice: 0.6 }),
      pastRound(8, ALICE, { alice: 0.7 }),
    ];

    const weekBefore = scoreChartData(scoresFixture({ latest: null, history: rounds("2026-10-01T12:00:30Z") }));
    const longer = scoreChartData(scoresFixture({ latest: null, history: rounds("2026-10-01T12:00:29.999Z") }));

    expect(weekBefore.rows.map((row) => row.sequence)).toEqual([1, 2, 8]);
    expect(weekBefore.series.map((series) => series.hotkey)).toEqual([BOB, ALICE]);
    expect(longer.rows.map((row) => row.sequence)).toEqual([2, 8]);
    expect(longer.series.map((series) => series.hotkey)).toEqual([ALICE]);
    expect(longer.hidden).toBe(0);
  });

  test("plots one check's scores, with gaps where a miner has none", () => {
    const data = scoreChartData(scoresFixture(), "wayfinding-v1");

    expect(data.categories).toEqual(["task-requirements", "visual-v1", "wayfinding-v1"]);
    expect(data.rows.map((row) => row.scores)).toEqual([
      { [ALICE]: null, [BOB]: null, [CHARLIE]: null, [DAVE]: null },
      { [ALICE]: null, [BOB]: 0.8, [CHARLIE]: null, [DAVE]: null },
    ]);
    expect(scoreChartData(scoresFixture()).rows.map((row) => row.scores[ALICE])).toEqual([0.75, 0.6]);
  });

  test("names checks it has never seen", () => {
    expect(["task-requirements", "visual-v1", "accessibility-v2"].map(categoryLabel)).toEqual([
      "Task requirements",
      "Visual v1",
      "Accessibility v2",
    ]);
  });
});
