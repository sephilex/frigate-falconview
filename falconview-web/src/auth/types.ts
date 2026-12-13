/** Auth and config shapes read by the shell (subset of the upstream API). */

/** GET /api/profile */
export type Profile = {
  username: string;
  role?: string | null;
  allowed_cameras?: string[] | null;
};

/** The parts of GET /api/config the shell and live/playback views need. */
export type ShellCameraGroupConfig = {
  cameras: string[];
  icon?: string;
  order?: number;
};

export type ShellCameraConfig = {
  name?: string;
  friendly_name?: string | null;
  enabled?: boolean;
  enabled_in_config?: boolean;
  ui?: {
    order?: number;
    dashboard?: boolean;
    review?: boolean;
    timezone?: string;
    time_format?: "browser" | "12hour" | "24hour";
    unit_system?: "metric" | "imperial";
  } | null;
  detect?: {
    enabled?: boolean;
    width?: number;
    height?: number;
    fps?: number;
    annotation_offset?: number;
  } | null;
  record?: {
    enabled?: boolean;
    enabled_in_config?: boolean;
  } | null;
  snapshots?: {
    enabled?: boolean;
  } | null;
  notifications?: {
    enabled?: boolean;
    enabled_in_config?: boolean;
  } | null;
  audio?: {
    enabled?: boolean;
    enabled_in_config?: boolean;
  } | null;
  live?: {
    height?: number;
    quality?: number;
    streams?: Record<string, string>;
  } | null;
  onvif?: {
    host?: string;
    port?: number;
    autotracking?: {
      enabled?: boolean;
      enabled_in_config?: boolean;
    } | null;
  } | null;
  birdseye?: {
    enabled?: boolean;
    mode?: string;
    order?: number;
  } | null;
};

export type ShellConfig = {
  safe_mode?: boolean;
  cameras?: Record<string, ShellCameraConfig>;
  camera_groups?: Record<string, ShellCameraGroupConfig>;
  go2rtc?: {
    streams?: Record<string, string | string[]> | null;
  } | null;
  birdseye?: {
    enabled?: boolean;
    restream?: boolean;
    width?: number;
    height?: number;
    mode?: string;
  } | null;
  ui?: {
    timezone?: string;
    time_format?: "browser" | "12hour" | "24hour";
    unit_system?: "metric" | "imperial";
  } | null;
  auth?: { enabled?: boolean; roles?: Record<string, string[]> } | null;
};

export type AuthUser = {
  username: string;
  role: string;
};

export type AuthStatus =
  /** profile or config still loading */
  | "loading"
  /** both loaded, the user may use the app */
  | "ready"
  /** GET /api/profile answered 401, a login redirect is in progress */
  | "unauthenticated"
  /** profile or config failed for another reason */
  | "error";

export type AuthState = {
  status: AuthStatus;
  isLoading: boolean;
  /** true when the server requires login (upstream semantics) */
  isAuthenticated: boolean;
  user: AuthUser | null;
  isAdmin: boolean;
  /** cameras this user may see, in display order */
  allowedCameras: string[];
  canAccessCamera: (camera: string | undefined | null) => boolean;
  /** friendly name for display, falls back to the config key */
  cameraLabel: (camera: string) => string;
  config: ShellConfig | undefined;
  /** retries the profile and config requests after an error */
  retry: () => void;
};

export const ANONYMOUS_USERNAME = "anonymous";
export const ADMIN_ROLE = "admin";
/** Debug replay cameras are internal and never listed (frigate/const.py). */
export const REPLAY_CAMERA_PREFIX = "_replay_";
