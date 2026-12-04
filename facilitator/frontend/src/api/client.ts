import { readCsrfToken } from "./csrf";
import type { FieldErrors } from "./types";

const API_ROOT = "/api/v0/";

type HttpMethod = "GET" | "PATCH" | "POST" | "DELETE";

/** The facilitator answered with an error status. */
export class ApiError extends Error {
  override readonly name = "ApiError";
  readonly status: number;
  /** The `detail` message of the response, when it has one. */
  readonly detail: string | null;
  readonly fieldErrors: FieldErrors;
  /** How long to wait before trying again, from the `Retry-After` header of a throttled request. */
  readonly retryAfterSeconds: number | null;

  constructor(
    status: number,
    detail: string | null,
    fieldErrors: FieldErrors,
    retryAfterSeconds: number | null = null,
  ) {
    super(detail ?? `The facilitator API answered with HTTP ${status}.`);
    this.status = status;
    this.detail = detail;
    this.fieldErrors = fieldErrors;
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

/** The request never got an answer, for example because the browser is offline. */
export class NetworkError extends Error {
  override readonly name = "NetworkError";
}

export interface RequestOptions {
  /** Lets the request complete after the page is closed; browsers allow 64 KiB of such bodies in flight. */
  keepalive?: boolean;
}

export async function requestJson<T>(
  method: HttpMethod,
  path: string,
  body?: unknown,
  options: RequestOptions = {},
): Promise<T> {
  const response = await send(method, path, body, options);
  return (await response.json()) as T;
}

export async function requestNoContent(method: HttpMethod, path: string): Promise<void> {
  await send(method, path);
}

async function send(method: HttpMethod, path: string, body?: unknown, options: RequestOptions = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(API_ROOT + path, {
      method,
      credentials: "same-origin",
      headers: requestHeaders(method, body !== undefined),
      body: body === undefined ? undefined : JSON.stringify(body),
      keepalive: options.keepalive,
    });
  } catch (error) {
    throw new NetworkError(`${method} ${path} got no answer.`, { cause: error });
  }
  if (!response.ok) {
    throw await toApiError(response);
  }
  return response;
}

function requestHeaders(method: HttpMethod, hasBody: boolean): Headers {
  const headers = new Headers({ Accept: "application/json" });
  if (hasBody) {
    headers.set("Content-Type", "application/json");
  }
  const csrfToken = method === "GET" ? null : readCsrfToken();
  if (csrfToken !== null) {
    headers.set("X-CSRFToken", csrfToken);
  }
  return headers;
}

async function toApiError(response: Response): Promise<ApiError> {
  const payload: unknown = await response.json().catch(() => null);
  const retryAfter = retryAfterSeconds(response.headers);
  if (!isRecord(payload)) {
    return new ApiError(response.status, null, {}, retryAfter);
  }
  if (typeof payload.detail === "string") {
    return new ApiError(response.status, payload.detail, {}, retryAfter);
  }
  return new ApiError(response.status, null, toFieldErrors(payload), retryAfter);
}

/** The facilitator sends `Retry-After` as a number of seconds, never as a date. */
function retryAfterSeconds(headers: Headers): number | null {
  const value = headers.get("Retry-After")?.trim();
  return value !== undefined && /^\d+$/.test(value) ? Number(value) : null;
}

function toFieldErrors(payload: Record<string, unknown>): FieldErrors {
  return Object.fromEntries(
    Object.entries(payload).map(([field, messages]) => [
      field,
      Array.isArray(messages) ? messages.map(String) : [String(messages)],
    ]),
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
