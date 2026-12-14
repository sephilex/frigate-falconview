import type { ChannelType, RulePayload } from "./types";

/** Matches REDACTED_CREDENTIAL_SENTINEL in frigate/const.py. */
export const REDACTED_CREDENTIAL_SENTINEL = "__FRIGATE_SAVED_CREDENTIAL__";

/** Weekday numbers follow backend Sun=0..Sat=6 (frigate/notifications/engine.py). */
export const ALL_DAYS = [0, 1, 2, 3, 4, 5, 6] as const;
export const WEEKDAY_DAYS = [1, 2, 3, 4, 5] as const;
export const WEEKEND_DAYS = [0, 6] as const;

export const MUTE_PRESET_MINUTES = [15, 60, 240, 1440] as const;
export const MIN_MUTE_MINUTES = 1;
export const MAX_MUTE_MINUTES = 10080;

export const HISTORY_PAGE_SIZE = 50;

export const CHANNEL_TYPES: readonly ChannelType[] = [
  "webhook",
  "feishu",
  "wecom",
  "telegram",
  "bark",
  "email",
  "webpush",
];

export type SecretFieldSpec = {
  name: string;
  required: boolean;
};

export const CHANNEL_SECRET_SPECS: Readonly<
  Record<ChannelType, readonly SecretFieldSpec[]>
> = {
  webhook: [
    { name: "secret", required: false },
    { name: "auth_header", required: false },
  ],
  feishu: [
    { name: "url", required: true },
    { name: "secret", required: false },
  ],
  wecom: [{ name: "url", required: true }],
  telegram: [{ name: "bot_token", required: true }],
  bark: [{ name: "device_key", required: true }],
  email: [{ name: "password", required: true }],
  webpush: [],
};

export const DEFAULT_BARK_SERVER_URL = "https://api.day.app";
export const DEFAULT_SMTP_PORT = 465;
export const DEFAULT_RULE_VALUES: RulePayload = {
  name: "",
  enabled: true,
  cameras: [],
  zones: [],
  labels: [],
  severity: "alert",
  days: [...ALL_DAYS],
  time_from: "00:00",
  time_to: "24:00",
  quiet_enabled: false,
  quiet_from: "23:00",
  quiet_to: "06:30",
  profiles: [],
  channel_ids: [],
  cooldown_seconds: 60,
  media_mode: "snapshot",
};

export const MAX_COOLDOWN_SLIDER_SECONDS = 3600;
