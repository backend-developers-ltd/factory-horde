import { formatMinutes } from "../domain/time";
import { ApiError, NetworkError } from "./client";

const UNREACHABLE = "We couldn't reach the facilitator. Check your connection and try again.";
const SERVER_PROBLEM = "The facilitator ran into a problem. Try again in a moment.";
const TOO_MANY_REQUESTS = "The facilitator has received too many requests from your network.";
const UNKNOWN = "Something went wrong. Try again.";

const HTTP_TOO_MANY_REQUESTS = 429;
const SECONDS_PER_MINUTE = 60;

/** Error messages of a failed form submission, split into the form's own fields and the rest. */
export interface FormErrors<Field extends string> {
  fields: Partial<Record<Field, string>>;
  general: string | null;
}

/** A message for the user that explains why a request failed. */
export function describeError(error: unknown): string {
  if (error instanceof NetworkError) {
    return UNREACHABLE;
  }
  if (!(error instanceof ApiError)) {
    return UNKNOWN;
  }
  // The detail of a throttled request is the API framework's technical text, with a wait in seconds.
  if (error.status === HTTP_TOO_MANY_REQUESTS) {
    return `${TOO_MANY_REQUESTS} ${whenToRetry(error.retryAfterSeconds)}`;
  }
  if (error.detail !== null) {
    return error.detail;
  }
  const messages = Object.values(error.fieldErrors).flat();
  if (messages.length > 0) {
    return messages.join(" ");
  }
  return error.status >= 500 ? SERVER_PROBLEM : UNKNOWN;
}

/** Splits the errors of a failed request between the given form fields and a general message. */
export function formErrors<Field extends string>(
  error: Error | null,
  fields: readonly Field[],
): FormErrors<Field> {
  if (error === null) {
    return { fields: {}, general: null };
  }
  if (!(error instanceof ApiError) || error.detail !== null) {
    return { fields: {}, general: describeError(error) };
  }
  const known: Partial<Record<Field, string>> = {};
  const other: string[] = [];
  for (const [field, messages] of Object.entries(error.fieldErrors)) {
    if (isOneOf(field, fields)) {
      known[field] = messages.join(" ");
    } else {
      other.push(...messages);
    }
  }
  if (other.length > 0) {
    return { fields: known, general: other.join(" ") };
  }
  return { fields: known, general: Object.keys(known).length > 0 ? null : describeError(error) };
}

function whenToRetry(retryAfterSeconds: number | null): string {
  if (retryAfterSeconds === null) {
    return "Try again later.";
  }
  if (retryAfterSeconds <= SECONDS_PER_MINUTE) {
    return "Try again in a minute.";
  }
  return `Try again in about ${formatMinutes(Math.ceil(retryAfterSeconds / SECONDS_PER_MINUTE))}.`;
}

function isOneOf<Field extends string>(value: string, fields: readonly Field[]): value is Field {
  return (fields as readonly string[]).includes(value);
}
