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
