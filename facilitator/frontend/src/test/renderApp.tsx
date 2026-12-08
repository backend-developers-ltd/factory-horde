import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { test as base, expect, vi } from "vitest";
import { AppRoutes } from "../App";
import { WIZARD_PATH } from "../paths";
import { FakeApi } from "./fakeApi";

/** Renders the facilitator at `path`, by default the wizard, with a fresh query cache. */
export function renderApp(path = WIZARD_PATH) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { user, queryClient };
}

/** A test with `api`, a fake facilitator API installed as `fetch`; any request it cannot answer fails the test. */
export const test = base.extend<{ api: FakeApi }>({
  api: async ({}, provide) => {
    const api = new FakeApi();
    vi.stubGlobal("fetch", api.fetch);
    await provide(api);
    expect(api.unexpected).toEqual([]);
  },
});
