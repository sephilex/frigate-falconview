import {
  Globe,
  Mail,
  MessageCircle,
  MessageSquare,
  Send,
  Smartphone,
  Webhook,
} from "lucide-react";
import type { ChannelType } from "./types";

export function ChannelIcon({
  type,
  size = 18,
}: {
  type: ChannelType;
  size?: number;
}) {
  const props = { size, strokeWidth: 1.75, "aria-hidden": true as const };
  switch (type) {
    case "webhook":
      return <Webhook {...props} />;
    case "feishu":
      return <MessageSquare {...props} />;
    case "wecom":
      return <MessageCircle {...props} />;
    case "telegram":
      return <Send {...props} />;
    case "bark":
      return <Smartphone {...props} />;
    case "email":
      return <Mail {...props} />;
    case "webpush":
      return <Globe {...props} />;
  }
}
