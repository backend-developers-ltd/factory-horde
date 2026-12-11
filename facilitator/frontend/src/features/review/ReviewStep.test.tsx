import { screen, within } from "@testing-library/react";
import { describe, expect } from "vitest";
import type { Project } from "../../api/types";
import { ok } from "../../test/fakeApi";
import {
  briefedProjectFixture,
  buildFixture,
  BYOK,
  catalogFixture,
  FREE,
  interviewFixture,
  planFixture,
} from "../../test/fixtures";
import { renderApp, test } from "../../test/renderApp";
import { setViewport } from "../../test/viewport";

const API_KEY = "sk-ant-api03-test-key";
const STOCK_KEY = "stock-test-key-2024";
const EXAMPLE_STOCK = { provider: "example", label: "Example stock" };

function reviewProject(overrides: Partial<Project> = {}): Project {
  return briefedProjectFixture({
    step: "review",
    interview: interviewFixture({ status: "proposal", can_send: true }),
    plan: planFixture(),
    can_review: true,
    ...overrides,
  });
}

const startedProject = () =>
  reviewProject({ step: "build", locked: true, build: buildFixture({ status: "waiting", progress: [] }) });

function paymentMethods(): HTMLElement {
  return screen.getByRole("group", { name: "Payment method" });
}

describe("step 5: review and pay", () => {
  test("shows the plan with its full specification and the estimated cost", async ({ api }) => {
    api.serveWizard(catalogFixture(), reviewProject());

    renderApp();

    const plan = await screen.findByRole("article", { name: "Maple Street Bakery" });
    expect(within(plan).getByText("A single-page site with opening hours and today's offer.")).toBeInTheDocument();
    expect(within(plan).getByRole("heading", { name: "What's on the page" })).toBeInTheDocument();
    expect(within(plan).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Opening hours for every day of the week",
      "Today's offer",
    ]);
    expect(screen.getByText("about $5")).toBeInTheDocument();
    expect(screen.getByText("AI usage, charged by your provider")).toBeInTheDocument();
    expect(screen.getByText("Once the build starts, the plan is locked.")).toBeInTheDocument();
  });

  test("says when the factory did not estimate the cost", async ({ api }) => {
    api.serveWizard(catalogFixture(), reviewProject({ plan: planFixture({ estimated_cost: null }) }));

    renderApp();

    expect(await screen.findByText("The factory did not estimate the cost")).toBeInTheDocument();
  });

  test("lists the details added after the factory closed the interview", async ({ api }) => {
    const plan = planFixture({ later_changes: ["I changed my brief.\nDescription: Add a map to the bakery."] });
    api.serveWizard(catalogFixture(), reviewProject({ plan }));

    renderApp();

    expect(await screen.findByRole("heading", { name: "Added after the plan" })).toBeInTheDocument();
    expect(screen.getByText(/Description: Add a map to the bakery\./)).toBeInTheDocument();
  });

  test("offers only the payment methods in the catalog", async ({ api }) => {
    api.serveWizard(catalogFixture({ payment_methods: [BYOK] }), reviewProject());

    renderApp();

    await screen.findByRole("article", { name: "Maple Street Bakery" });
    expect(within(paymentMethods()).getAllByRole("radio").map((radio) => radio.getAttribute("value"))).toEqual([
      "byok",
    ]);
    expect(screen.getByRole("radio", { name: "Bring your own key" })).toBeChecked();
  });

  test("asks for an API key and explains who is responsible for it", async ({ api }) => {
    api.serveWizard(catalogFixture(), reviewProject());

    renderApp();

    expect(await screen.findByLabelText("API key")).toHaveAccessibleDescription(
      "We don’t check the key in advance. Giving a valid key for the AI provider the factory uses is your " +
        "responsibility. If the key is wrong, the build stops and tells you why.",
    );
  });

  test("rejects an empty key without starting a build", async ({ api }) => {
    api.serveWizard(catalogFixture(), reviewProject());
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("API key"), "   ");
    await user.click(screen.getByRole("button", { name: "Start the build" }));

    expect(screen.getByLabelText("API key")).toHaveAccessibleDescription(/^Enter your API key\./);
    expect(api.changes()).toEqual([]);
  });

  test("starts the build with the key and does not keep it", async ({ api }) => {
    api.serveWizard(catalogFixture(), reviewProject()).on("POST", "project/build/", {
      status: 201,
      body: startedProject(),
    });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Start the build" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Waiting for the factory" })).toBeInTheDocument();
    expect(api.changes()).toEqual([
      { method: "POST", path: "project/build/", body: { payment_method: "byok", api_key: API_KEY } },
    ]);
    expect(document.body.innerHTML).not.toContain(API_KEY);
  });

  test("shows why the build did not start and never shows the key again", async ({ api }) => {
    const detail = "We couldn't start the build: the factory is offline. Nothing was started — you can try again.";
    api.serveWizard(catalogFixture(), reviewProject()).on("POST", "project/build/", { status: 502, body: { detail } });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Start the build" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(detail);
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByText("The key field was cleared for your safety. Paste the key again to retry.")).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(API_KEY);
  });

  test("shows a rejected payment method next to the methods", async ({ api }) => {
    api.serveWizard(catalogFixture(), reviewProject()).on("POST", "project/build/", {
      status: 400,
      body: { payment_method: ["This payment method is not available."] },
    });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Start the build" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("This payment method is not available.");
  });

  test("builds free of charge without asking for a key", async ({ api }) => {
    api
      .serveWizard(catalogFixture({ payment_methods: [FREE] }), reviewProject())
      .on("POST", "project/build/", { status: 201, body: startedProject() });
    const { user } = renderApp();

    expect(await screen.findByText("AI usage, paid by the facilitator")).toBeInTheDocument();
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Start the build" }));

    expect(api.changes()).toEqual([{ method: "POST", path: "project/build/", body: { payment_method: "free" } }]);
  });

  test("asks for a key only for the methods that need one", async ({ api }) => {
    api.serveWizard(catalogFixture({ payment_methods: [BYOK, FREE] }), reviewProject());
    const { user } = renderApp();

    await user.click(await screen.findByRole("radio", { name: "Free of charge" }));
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Bring your own key" }));

    expect(screen.getByLabelText("API key")).toBeInTheDocument();
  });

  test("offers no stock photos when the catalog lists no stock", async ({ api }) => {
    api.serveWizard(catalogFixture(), reviewProject());

    renderApp();

    await screen.findByLabelText("API key");
    expect(screen.queryByLabelText("Stock photos (optional)")).not.toBeInTheDocument();
  });

  test("asks for a stock's key once the stock is picked, and refuses a blank one", async ({ api }) => {
    api.serveWizard(catalogFixture({ stocks: [EXAMPLE_STOCK] }), reviewProject());
    const { user } = renderApp();

    const picker = await screen.findByLabelText("Stock photos (optional)");
    expect(picker).toHaveValue("");
    expect(screen.queryByLabelText("Example stock API key")).not.toBeInTheDocument();
    await user.selectOptions(picker, "Example stock");
    await user.type(screen.getByLabelText("API key"), API_KEY);
    await user.click(screen.getByRole("button", { name: "Start the build" }));

    const stockKey = screen.getByLabelText("Example stock API key");
    expect(stockKey).toHaveAttribute("type", "password");
    expect(stockKey).toHaveAccessibleDescription("Enter your key for this stock. Used when the factory supports it");
    expect(api.changes()).toEqual([]);
  });

  test("sends the picked stock with its key whatever the payment method, and does not keep the key", async ({
    api,
  }) => {
    api
      .serveWizard(catalogFixture({ payment_methods: [FREE], stocks: [EXAMPLE_STOCK] }), reviewProject())
      .on("POST", "project/build/", { status: 201, body: startedProject() });
    const { user } = renderApp();

    await user.selectOptions(await screen.findByLabelText("Stock photos (optional)"), "Example stock");
    await user.type(screen.getByLabelText("Example stock API key"), STOCK_KEY);
    await user.click(screen.getByRole("button", { name: "Start the build" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Waiting for the factory" })).toBeInTheDocument();
    expect(api.changes()).toEqual([
      {
        method: "POST",
        path: "project/build/",
        body: { payment_method: "free", stock: { provider: "example", api_key: STOCK_KEY } },
      },
    ]);
    expect(document.body.innerHTML).not.toContain(STOCK_KEY);
  });

  test("shows a refused stock at the stock's key and clears both keys", async ({ api }) => {
    api.serveWizard(catalogFixture({ stocks: [EXAMPLE_STOCK] }), reviewProject()).on("POST", "project/build/", {
      status: 400,
      body: { stock: ["This stock is not available."] },
    });
    const { user } = renderApp();

    await user.type(await screen.findByLabelText("API key"), API_KEY);
    await user.selectOptions(screen.getByLabelText("Stock photos (optional)"), "Example stock");
    await user.type(screen.getByLabelText("Example stock API key"), STOCK_KEY);
    await user.click(screen.getByRole("button", { name: "Start the build" }));

    expect(await screen.findByText("This stock is not available.")).toBeInTheDocument();
    expect(screen.getByLabelText("Example stock API key")).toHaveValue("");
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(
      screen.getByText("The key fields were cleared for your safety. Paste the keys again to retry."),
    ).toBeInTheDocument();
  });

  test("says that no build can be ordered when no payment method is available", async ({ api }) => {
    api.serveWizard(catalogFixture({ payment_methods: [] }), reviewProject());

    renderApp();

    expect(
      await screen.findByText(/A build can’t be ordered at the moment because no payment method is available\./),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start the build" })).not.toBeInTheDocument();
  });

  test("goes back to the interview to change something", async ({ api }) => {
    api
      .serveWizard(catalogFixture(), reviewProject())
      .on("POST", "project/interview/", ok(reviewProject({ step: "interview" })));
    const { user } = renderApp();

    expect(await screen.findByText("Takes you back to the interview. Your answers stay.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Change something" }));

    expect(await screen.findByRole("heading", { level: 1, name: "A few questions before we build" })).toBeInTheDocument();
    expect(api.changes()).toEqual([{ method: "POST", path: "project/interview/", body: undefined }]);
  });

  test("puts the estimated cost above the plan on phones", async ({ api }) => {
    setViewport("mobile");
    api.serveWizard(catalogFixture(), reviewProject());

    renderApp();

    const plan = await screen.findByRole("article", { name: "Maple Street Bakery" });
    const cost = screen.getByRole("region", { name: "Estimated cost" });
    const payment = screen.getByRole("region", { name: "Payment" });
    expect(cost.compareDocumentPosition(plan)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(plan.compareDocumentPosition(payment)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });
});
