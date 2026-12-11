import { describe, expect } from "vitest";
import { CSRF_TOKEN, ok } from "../test/fakeApi";
import { briefedProjectFixture, catalogFixture } from "../test/fixtures";
import { test } from "../test/renderApp";
import { ApiKey } from "./apiKey";
import { ApiError, NetworkError } from "./client";
import { readCsrfToken } from "./csrf";
import { describeError, formErrors } from "./errorMessages";
import { facilitatorApi } from "./facilitatorApi";

describe("facilitator API client", () => {
  test("sends the CSRF token and the session cookie with changes", async ({ api }) => {
    api.on("PATCH", "project/", ok(briefedProjectFixture()));

    await facilitatorApi.updateProject({ name: "Maple Street Bakery" });

    const [request] = api.requests;
    expect(request?.headers.get("X-CSRFToken")).toBe(CSRF_TOKEN);
    expect(request?.headers.get("Content-Type")).toBe("application/json");
    expect(request?.credentials).toBe("same-origin");
    expect(request?.body).toEqual({ name: "Maple Street Bakery" });
  });

  test("sends the CSRF token with every unsafe method", async ({ api }) => {
    api
      .on("POST", "project/interview/", ok(briefedProjectFixture()))
      .on("DELETE", "project/", { status: 204 });

    await facilitatorApi.openInterview();
    await facilitatorApi.startOver();

    expect(api.requests.map((request) => [request.method, request.headers.get("X-CSRFToken")])).toEqual([
      ["POST", CSRF_TOKEN],
      ["DELETE", CSRF_TOKEN],
    ]);
  });

  test("reads without a CSRF token", async ({ api }) => {
    api.on("GET", "catalog/", ok(catalogFixture()));

    await facilitatorApi.getCatalog();

    expect(api.requests[0]?.headers.get("X-CSRFToken")).toBeNull();
    expect(api.requests[0]?.credentials).toBe("same-origin");
  });

  test("reads a session without a project as null", async ({ api }) => {
    api.on("GET", "project/", ok(null));

    await expect(facilitatorApi.getProject()).resolves.toBeNull();
  });

  test("reads the session's project", async ({ api }) => {
    api.on("GET", "project/", ok(briefedProjectFixture()));

    await expect(facilitatorApi.getProject()).resolves.toEqual(briefedProjectFixture());
  });

  test("raises field errors of a 400 answer", async ({ api }) => {
    api.on("PATCH", "project/", { status: 400, body: { name: ["Ensure this field has no more than 120 characters."] } });

    const error = await facilitatorApi.updateProject({ name: "x".repeat(121) }).catch((caught: unknown) => caught);

    expect(error).toEqual(
      new ApiError(400, null, { name: ["Ensure this field has no more than 120 characters."] }),
    );
  });

  test("raises the detail of a conflict", async ({ api }) => {
    api.on("POST", "project/interview/", { status: 409, body: { detail: "Wait for the factory's reply before continuing." } });

    const error = await facilitatorApi.openInterview().catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 409, detail: "Wait for the factory's reply before continuing." });
  });

  test("raises the wait of a throttled request", async ({ api }) => {
    api.on("PATCH", "project/", {
      status: 429,
      body: { detail: "Request was throttled. Expected available in 3540 seconds." },
      headers: { "Retry-After": "3540" },
    });

    const error = await facilitatorApi.updateProject({ name: "Maple Street Bakery" }).catch((caught: unknown) => caught);

    expect(error).toEqual(new ApiError(429, "Request was throttled. Expected available in 3540 seconds.", {}, 3540));
  });

  test("raises no wait when a throttled request does not say how long", async ({ api }) => {
    api.on("PATCH", "project/", { status: 429, body: { detail: "Request was throttled." } });

    const error = await facilitatorApi.updateProject({ name: "Maple Street Bakery" }).catch((caught: unknown) => caught);

    expect(error).toEqual(new ApiError(429, "Request was throttled.", {}, null));
  });

  test("raises a network error when no answer arrives", async ({ api }) => {
    api.on("GET", "catalog/", "offline");

    await expect(facilitatorApi.getCatalog()).rejects.toBeInstanceOf(NetworkError);
  });

  test("sends the API key once and then forgets it", async ({ api }) => {
    api.on("POST", "project/build/", { status: 201, body: briefedProjectFixture({ step: "build" }) });
    const apiKey = new ApiKey("sk-ant-secret");

    await facilitatorApi.startBuild({ paymentMethod: "byok", apiKey, stock: null });

    expect(api.requests[0]?.body).toEqual({ payment_method: "byok", api_key: "sk-ant-secret" });
    expect(apiKey.reveal()).toBe("");
  });

  test("sends a stock's key once and then forgets it", async ({ api }) => {
    api.on("POST", "project/build/", { status: 201, body: briefedProjectFixture({ step: "build" }) });
    const stockKey = new ApiKey("stock-secret");

    const stock = { provider: "example", apiKey: stockKey };

    await facilitatorApi.startBuild({ paymentMethod: "free", apiKey: null, stock });

    expect(api.requests[0]?.body).toEqual({
      payment_method: "free",
      stock: { provider: "example", api_key: "stock-secret" },
    });
    expect(stockKey.reveal()).toBe("");
  });

  test("starts a build without a key for methods that need none", async ({ api }) => {
    api.on("POST", "project/build/", { status: 201, body: briefedProjectFixture({ step: "build" }) });

    await facilitatorApi.startBuild({ paymentMethod: "free", apiKey: null, stock: null });

    expect(api.requests[0]?.body).toEqual({ payment_method: "free" });
  });
});

describe("readCsrfToken", () => {
  test("finds the token among other cookies", () => {
    expect(readCsrfToken("sessionid=abc; csrftoken=tok%3Den; theme=paper")).toBe("tok=en");
  });

  test("returns null without the cookie", () => {
    expect(readCsrfToken("sessionid=abc")).toBeNull();
  });
});

describe("ApiKey", () => {
  test("never shows the key when logged or serialised", () => {
    const apiKey = new ApiKey("sk-ant-secret");

    expect(String(apiKey)).toBe("[hidden API key]");
    expect(JSON.stringify({ apiKey })).toBe('{"apiKey":"[hidden API key]"}');
  });

  test("counts a whitespace-only key as blank", () => {
    expect([new ApiKey("  ").isBlank, new ApiKey("sk-1").isBlank]).toEqual([true, false]);
  });
});

describe("error messages", () => {
  test("show the detail of the answer", () => {
    expect(describeError(new ApiError(502, "We couldn't start the build: runner offline.", {}))).toBe(
      "We couldn't start the build: runner offline.",
    );
  });

  test("explain a request without an answer", () => {
    expect(describeError(new NetworkError("GET catalog/ got no answer."))).toBe(
      "We couldn't reach the facilitator. Check your connection and try again.",
    );
  });

  test.each<[number | null, string]>([
    [3540, "Try again in about 59 minutes."],
    [3600, "Try again in about 1 hour."],
    [61, "Try again in about 2 minutes."],
    [60, "Try again in a minute."],
    [30, "Try again in a minute."],
    [null, "Try again later."],
  ])("explain a throttled request with a wait of %s seconds in plain words", (retryAfterSeconds, advice) => {
    const error = new ApiError(429, "Request was throttled.", {}, retryAfterSeconds);

    expect(describeError(error)).toBe(`The facilitator has received too many requests from your network. ${advice}`);
  });

  test("explain a throttled form submission in plain words", () => {
    const error = new ApiError(429, "Request was throttled. Expected available in 3540 seconds.", {}, 3540);

    expect(formErrors(error, ["name", "description"])).toEqual({
      fields: {},
      general: "The facilitator has received too many requests from your network. Try again in about 59 minutes.",
    });
  });

  test("explain a server failure without details", () => {
    expect(describeError(new ApiError(500, null, {}))).toBe("The facilitator ran into a problem. Try again in a moment.");
  });

  test("split field errors between the form and the rest", () => {
    const error = new ApiError(400, null, {
      name: ["This field may not be blank."],
      experience_level: ["Choose your experience level first."],
    });

    expect(formErrors(error, ["name", "description"])).toEqual({
      fields: { name: "This field may not be blank." },
      general: "Choose your experience level first.",
    });
  });
});
