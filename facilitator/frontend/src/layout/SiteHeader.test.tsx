import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, vi } from "vitest";
import type { ChainStatus } from "../api/types";
import { CHAIN_POLL_MS } from "../state/polling";
import { queryKeys } from "../state/queries";
import { ok } from "../test/fakeApi";
import { chainFixture, PIPELINE_FACTORY } from "../test/fixtures";
import { test } from "../test/renderApp";
import { SiteHeader } from "./SiteHeader";

const CHAIN_PATH = "chain/";

function serveChain(name: string) {
  const meta = document.createElement("meta");
  meta.name = "facilitator-chain";
  meta.content = name;
  document.head.append(meta);
}

function renderHeader() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <SiteHeader />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { header: screen.getByRole("banner"), queryClient, user };
}

/** The chain as read when no factory took the interview, with no factory in use. */
function chainWithoutFactoryInUse(): ChainStatus {
  const chain = chainFixture();
  return { ...chain, factories: chain.factories.map((factory) => ({ ...factory, state: null })) };
}

/** The cells of each factory row of the panel, in the order shown. */
function factoryRows(panel: HTMLElement): string[][] {
  return within(panel)
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent));
}

afterEach(() => {
  document.head.querySelectorAll('meta[name="facilitator-chain"]').forEach((meta) => {
    meta.remove();
  });
  vi.useRealTimers();
});

describe("SiteHeader", () => {
  test.for([
    ["mainnet", "Mainnet"],
    ["refinery", "Refinery"],
  ] as const)("shows the %s chain next to the logo", async ([name, label], { api }) => {
    serveChain(name);
    api.on("GET", CHAIN_PATH, ok(chainFixture({ chain: name })));

    const { header } = renderHeader();

    expect(header.querySelector(".chain-badge")).toHaveTextContent(label);
    expect(header.querySelector(".chain-badge")).toHaveClass(`chain-badge--${name}`);
    await within(header).findByRole("button", { name: /^SN11/ });
  });

  test.for(["testnet", "toString"])("shows no badge for the unknown chain %s", async (name, { api }) => {
    serveChain(name);

    const { header } = renderHeader();

    expect(header.querySelector(".chain-badge")).toBeNull();
    await act(() => Promise.resolve());
    expect(api.requests).toEqual([]);
  });

  test("shows no badge and asks for no factories when the page names no chain", async ({ api }) => {
    const { header } = renderHeader();

    expect(header.querySelector(".chain-badge")).toBeNull();
    await act(() => Promise.resolve());
    expect(api.requests).toEqual([]);
    expect(within(header).queryByRole("button")).not.toBeInTheDocument();
  });
});

describe("the factory in the header", () => {
  test("names the subnet and the factory in use", async ({ api }) => {
    serveChain("refinery");
    api.on("GET", CHAIN_PATH, ok(chainFixture()));

    const { header } = renderHeader();

    const line = await within(header).findByRole("button", { name: "SN11 · factory 5F3x…9aB" });
    expect(line).toHaveAttribute("aria-haspopup", "dialog");
    expect(api.requestsTo("GET", CHAIN_PATH)).toHaveLength(1);
  });

  test("says so when no factory is in use", async ({ api }) => {
    serveChain("refinery");
    api.on("GET", CHAIN_PATH, ok(chainWithoutFactoryInUse()));

    const { header } = renderHeader();

    expect(await within(header).findByRole("button", { name: "SN11 · no factory" })).toBeInTheDocument();
  });

  test("keeps only the badge when the factories cannot be read", async ({ api }) => {
    serveChain("refinery");
    api.on("GET", CHAIN_PATH, { status: 503, body: { detail: "Service unavailable." } });

    const { header, queryClient } = renderHeader();

    await waitFor(() => {
      expect(queryClient.getQueryState(queryKeys.chain)?.status).toBe("error");
    });
    expect(header.querySelector(".chain-badge")).toHaveTextContent("Refinery");
    expect(within(header).queryByRole("button")).not.toBeInTheDocument();
  });

  test("follows the factory in use as the chain changes", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    serveChain("refinery");
    api.once("GET", CHAIN_PATH, ok(chainFixture())).on("GET", CHAIN_PATH, ok(chainWithoutFactoryInUse()));
    const { header } = renderHeader();
    await within(header).findByRole("button", { name: "SN11 · factory 5F3x…9aB" });

    await act(() => vi.advanceTimersByTimeAsync(CHAIN_POLL_MS));

    expect(await within(header).findByRole("button", { name: "SN11 · no factory" })).toBeInTheDocument();
    expect(api.requestsTo("GET", CHAIN_PATH)).toHaveLength(2);
  });

  test("marks the parts of the line that a phone leaves out, keeping the hotkey", async ({ api }) => {
    serveChain("refinery");
    api.on("GET", CHAIN_PATH, ok(chainFixture()));

    const { header } = renderHeader();

    const line = await within(header).findByRole("button", { name: /5F3x…9aB/ });
    expect(line.querySelector(".factory-line__hotkey")).toHaveTextContent("5F3x…9aB");
    expect([...line.querySelectorAll(".factory-line__context")].map((part) => part.textContent)).toEqual([
      "SN11 ·",
      "factory",
    ]);
  });
});

describe("the factories panel", () => {
  test("lists the chain's factories best first and marks the one in use", async ({ api }) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-12-07T17:42:10Z"));
    serveChain("refinery");
    api.on("GET", CHAIN_PATH, ok(chainFixture()));
    const { header, user } = renderHeader();

    await user.click(await within(header).findByRole("button", { name: "SN11 · factory 5F3x…9aB" }));

    const panel = screen.getByRole("dialog", { name: "Factories on Refinery" });
    expect(within(panel).getByText(/^Refinery · subnet 11/).textContent).toBe(
      "Refinery · subnet 11 · block 1\u202f234\u202f567, 2 min ago",
    );
    expect(factoryRows(panel)).toEqual([
      ["5Dq1…k2P", "fh-miner-oneshot@9f8e7d…", "90%", "no interview"],
      ["★5F3x…9aB", "fh-miner-pipeline@1a2b3c…", "5%", "in use"],
      ["5Hm7…w4Z", "fh-miner-openhands@44aa0b…", "5%", ""],
    ]);
    const rows = within(panel).getAllByRole("row").slice(1);
    expect(rows.map((row) => row.classList.contains("chain-factories__row--in-use"))).toEqual([false, true, false]);
    expect(within(panel).getByText("5F3x…9aB")).toHaveAttribute("title", PIPELINE_FACTORY.miner_hotkey);
    expect(within(panel).getByText("fh-miner-pipeline@1a2b3c…")).toHaveAttribute("title", PIPELINE_FACTORY.image);

    await user.click(within(panel).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("says when the chain has not been read yet", async ({ api }) => {
    serveChain("mainnet");
    api.on(
      "GET",
      CHAIN_PATH,
      ok(chainFixture({ chain: "mainnet", netuid: 12, mechanism_id: 1, block: null, read_at: null, factories: [] })),
    );
    const { header, user } = renderHeader();

    await user.click(await within(header).findByRole("button", { name: "SN12 · no factory" }));

    const panel = screen.getByRole("dialog", { name: "Factories on Mainnet" });
    expect(within(panel).getByText("Mainnet · subnet 12 · not read yet")).toBeInTheDocument();
    expect(within(panel).getByText("No factories read yet.")).toBeInTheDocument();
    expect(within(panel).queryByRole("table")).not.toBeInTheDocument();
  });
});
