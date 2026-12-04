import type { Catalog, Project, ProjectChanges } from "../api/types";

export const CSRF_TOKEN = "test-csrf-token";

const API_ROOT = "/api/v0/";

type HttpMethod = "GET" | "PATCH" | "POST" | "DELETE";

export interface RecordedRequest {
  method: string;
  /** The path under the API root, e.g. `project/interview/`. */
  path: string;
  body: unknown;
  headers: Headers;
  credentials: RequestCredentials | undefined;
  keepalive: boolean | undefined;
}

export interface FakeReply {
  status: number;
  body?: unknown;
  headers?: Record<string, string>;
}

/** A reply, a function that makes one, or `"offline"` to fail as a request without an answer. */
export type Responder = FakeReply | "offline" | ((request: RecordedRequest) => FakeReply | Promise<FakeReply>);

export const ok = (body: unknown): FakeReply => ({ status: 200, body });

/** Answers `PATCH project/` like the backend: the project with the requested changes applied. */
export function applyingChanges(project: Project): Responder {
  let current = project;
  return (request) => {
    current = { ...current, ...(request.body as ProjectChanges) };
    return ok(current);
  };
}

/**
 * The facilitator API as seen by `fetch` in tests.
 *
 * Every request is recorded; a request with no responder is recorded as unexpected and fails the test.
 */
export class FakeApi {
  readonly requests: RecordedRequest[] = [];
  readonly unexpected: string[] = [];
  readonly #persistent = new Map<string, Responder>();
  readonly #queued = new Map<string, Responder[]>();

  /** Answers every matching request from now on. */
  on(method: HttpMethod, path: string, responder: Responder): this {
    this.#persistent.set(routeKey(method, path), responder);
    return this;
  }

  /** Answers the next matching request, ahead of the persistent responder. */
  once(method: HttpMethod, path: string, responder: Responder): this {
    const key = routeKey(method, path);
    this.#queued.set(key, [...(this.#queued.get(key) ?? []), responder]);
    return this;
  }

  /** Serves the catalog and the session's project, as the wizard loads them. */
  serveWizard(catalog: Catalog, project: Project | null): this {
    return this.on("GET", "catalog/", ok(catalog)).on("GET", "project/", ok(project));
  }

  requestsTo(method: HttpMethod, path: string): RecordedRequest[] {
    return this.requests.filter((request) => request.method === method && request.path === path);
  }

  /** The bodies of the requests that changed something, in the order they were sent. */
  changes(): { method: string; path: string; body: unknown }[] {
    return this.requests
      .filter((request) => request.method !== "GET")
      .map(({ method, path, body }) => ({ method, path, body }));
  }

  readonly fetch = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    const request = record(input, init);
    this.requests.push(request);
    const responder = this.#take(routeKey(request.method, request.path));
    if (responder === undefined) {
      this.unexpected.push(`${request.method} ${request.path}`);
      return jsonResponse({ status: 599, body: { detail: "The fake API has no responder for this request." } });
    }
    if (responder === "offline") {
      throw new TypeError("Failed to fetch");
    }
    return jsonResponse(typeof responder === "function" ? await responder(request) : responder);
  };

  #take(key: string): Responder | undefined {
    const queue = this.#queued.get(key);
    return queue?.shift() ?? this.#persistent.get(key);
  }
}

function routeKey(method: string, path: string): string {
  return `${method} ${path}`;
}

function record(input: RequestInfo | URL, init: RequestInit): RecordedRequest {
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  return {
    method: init.method ?? "GET",
    path: url.startsWith(API_ROOT) ? url.slice(API_ROOT.length) : url,
    body: typeof init.body === "string" ? JSON.parse(init.body) : undefined,
    headers: new Headers(init.headers),
    credentials: init.credentials,
    keepalive: init.keepalive,
  };
}

function jsonResponse({ status, body, headers = {} }: FakeReply): Response {
  if (body === undefined) {
    return new Response(null, { status, headers });
  }
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
}
