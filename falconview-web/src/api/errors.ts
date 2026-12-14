/** Helpers for reading HTTP errors raised by axios through SWR. */
import { isAxiosError } from "axios";

/** HTTP status of a failed request, or undefined for network errors. */
export function httpStatus(error: unknown): number | undefined {
  return isAxiosError(error) ? error.response?.status : undefined;
}

/** True only for 401. 403 means signed in without permission and never
 * sends the user to the login page. */
export function isUnauthorizedError(error: unknown): boolean {
  return httpStatus(error) === 401;
}

/** Returns false for deterministic 4xx client errors (except 408/429). */
export function shouldRetryHttpError(error: unknown): boolean {
  const status = httpStatus(error);
  if (status !== undefined && status >= 400 && status < 500) {
    return status === 408 || status === 429;
  }
  return true;
}
