/** Type definitions matching backend endpoints in frigate/api/falconview_notify.py. */

export type AlertsSection = "channels" | "rules" | "history";

export type ChannelType =
  "webhook" | "feishu" | "wecom" | "telegram" | "bark" | "email" | "webpush";

export type WebhookConfig = {
  url: string;
  headers: Record<string, string>;
  secret?: string | null;
  auth_header?: string | null;
};

export type FeishuConfig = {
  url: string;
  secret?: string | null;
};

export type WecomConfig = {
  url: string;
};

export type TelegramConfig = {
  bot_token: string;
  chat_id: string;
};

export type BarkConfig = {
  server_url: string;
  device_key: string;
};

export type EmailConfig = {
  smtp_host: string;
  smtp_port: number;
  use_tls: boolean;
  username: string;
  from_addr?: string | null;
  to_addrs: string[];
  password: string;
};

export type WebpushConfig = {
  target_users: string[];
};

export type NotifyChannel = {
  id: string;
  name: string;
  channel_type: ChannelType;
  enabled: boolean;
  config: Record<string, unknown>;
  has_secrets: boolean;
  created_at: number;
  updated_at: number;
};

export type ChannelCreatePayload = {
  name: string;
  channel_type: ChannelType;
  enabled: boolean;
  config: Record<string, unknown>;
};

export type ChannelUpdatePayload = {
  name?: string;
  enabled?: boolean;
  config?: Record<string, unknown>;
};

export type ChannelDeleteResponse = {
  success: boolean;
  id: string;
  updated_rules: number;
};

export type DeliveryStatus = "success" | "queued" | "failed" | "skipped";

export type ChannelActionResult = {
  success: boolean;
  delivery_id: string;
  status: DeliveryStatus;
  http_status: number | null;
  duration_ms: number;
  error_message: string | null;
};

export type RuleSeverity = "alert" | "detection" | "all";
export type RuleMediaMode = "none" | "snapshot";

export type NotifyRule = {
  id: string;
  name: string;
  enabled: boolean;
  cameras: string[];
  zones: string[];
  labels: string[];
  severity: RuleSeverity;
  days: number[];
  time_from: string;
  time_to: string;
  quiet_enabled: boolean;
  quiet_from: string;
  quiet_to: string;
  profiles: string[];
  channel_ids: string[];
  cooldown_seconds: number;
  media_mode: RuleMediaMode;
  created_at: number;
  updated_at: number;
};

export type RulePayload = {
  name: string;
  enabled: boolean;
  cameras: string[];
  zones: string[];
  labels: string[];
  severity: RuleSeverity;
  days: number[];
  time_from: string;
  time_to: string;
  quiet_enabled: boolean;
  quiet_from: string;
  quiet_to: string;
  profiles: string[];
  channel_ids: string[];
  cooldown_seconds: number;
  media_mode: RuleMediaMode;
};

export type RuleUpdatePayload = Partial<RulePayload>;

export type DeliveryRecord = {
  id: string;
  channel_id: string;
  channel_name: string;
  rule_id: string | null;
  rule_name: string;
  event_id: string | null;
  camera: string | null;
  summary: string;
  status: DeliveryStatus;
  http_status: number | null;
  duration_ms: number;
  error_message: string | null;
  is_test: boolean;
  created_at: number;
};

export type DeliveryHistoryResponse = {
  items: DeliveryRecord[];
  total: number;
  limit: number;
  offset: number;
};

export type HistoryQueryParams = {
  channel_id?: string;
  rule_id?: string;
  status?: DeliveryStatus | "";
  limit?: number;
  offset?: number;
};

export type MuteEntry = {
  camera: string | null;
  muted_until: number;
};

export type MuteSnapshot = {
  muted_all: boolean;
  global_muted_until: number | null;
  cameras: Record<string, number>;
  mutes: MuteEntry[];
};

export type MuteMutationResponse = MuteSnapshot & {
  success: boolean;
  camera: string | null;
  duration_minutes?: number;
  muted_until?: number;
  cleared?: number;
};

export type ValidationDetailItem = {
  type?: string;
  loc?: Array<string | number>;
  msg?: string;
};

export type ParsedValidationErrors = {
  fieldErrors: Record<string, string>;
  formError: string | null;
};
