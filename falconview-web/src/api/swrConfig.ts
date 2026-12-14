/** App wide SWR options: the API fetcher and the global 401 handler. */
import type { SWRConfiguration } from "swr";
import { redirectToLogin } from "./authRedirect";
import { swrFetcher } from "./client";
import { isUnauthorizedError, shouldRetryHttpError } from "./errors";

/** Global SWR error handler: 401 only, never 403 (signed in, no access). */
export function handleSwrError(error: unknown): void {
  if (isUnauthorizedError(error)) redirectToLogin();
}

export const SWR_OPTIONS: SWRConfiguration = {
  fetcher: swrFetcher,
  onError: handleSwrError,
  shouldRetryOnError: shouldRetryHttpError,
};
