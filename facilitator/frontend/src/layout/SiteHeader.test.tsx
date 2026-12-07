import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, test } from "vitest";
import { SiteHeader } from "./SiteHeader";

function serveChain(name: string) {
  const meta = document.createElement("meta");
  meta.name = "facilitator-chain";
  meta.content = name;
  document.head.append(meta);
}

function renderHeader() {
  render(
    <MemoryRouter>
      <SiteHeader />
    </MemoryRouter>,
  );
  return screen.getByRole("banner");
}

describe("SiteHeader", () => {
  afterEach(() => {
    document.head.querySelectorAll('meta[name="facilitator-chain"]').forEach((meta) => {
      meta.remove();
    });
  });

  test.each([
    ["mainnet", "Mainnet"],
    ["refinery", "Refinery"],
  ])("shows the %s chain next to the logo", (name, label) => {
    serveChain(name);

    const header = renderHeader();

    expect(header.querySelector(".chain-badge")).toHaveTextContent(label);
    expect(header.querySelector(".chain-badge")).toHaveClass(`chain-badge--${name}`);
  });

  test.each([["testnet"], ["toString"]])("shows no badge for the unknown chain %s", (name) => {
    serveChain(name);

    expect(renderHeader().querySelector(".chain-badge")).toBeNull();
  });

  test("shows no badge when the page names no chain", () => {
    expect(renderHeader().querySelector(".chain-badge")).toBeNull();
  });
});
