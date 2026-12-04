import { QueryClient } from "@tanstack/react-query";
import { ApiError } from "../api/client";

const MAX_QUERY_ATTEMPTS = 3;

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: shouldRetryQuery },
    },
  });
}

/** Retries network and server failures; a 4xx answer will not change on its own. */
function shouldRetryQuery(failureCount: number, error: Error): boolean {
  const isClientError = error instanceof ApiError && error.status < 500;
  return !isClientError && failureCount < MAX_QUERY_ATTEMPTS - 1;
}
