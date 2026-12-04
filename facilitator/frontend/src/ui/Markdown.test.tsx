import { render } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import { Markdown } from "./Markdown";

describe("Markdown", () => {
  test("shows an image's alt text instead of loading the image", () => {
    const { container } = render(<Markdown>{"Before ![Open the terminal](https://example.com/x.png) after"}</Markdown>);

    expect(container.innerHTML).toBe('<div class="markdown markdown--document"><p>Before Open the terminal after</p></div>');
  });

  test("drops raw HTML", () => {
    const { container } = render(<Markdown>{'Hello <img src="https://example.com/x.png"> world'}</Markdown>);

    expect(container.innerHTML).toBe('<div class="markdown markdown--document"><p>Hello  world</p></div>');
  });

  test("opens links in a new tab without telling the target where the visitor came from", () => {
    const { container } = render(<Markdown>{"[Docs](https://example.com/docs)"}</Markdown>);

    expect(container.innerHTML).toBe(
      '<div class="markdown markdown--document"><p><a href="https://example.com/docs" target="_blank" rel="noopener noreferrer">Docs</a></p></div>',
    );
  });
});
