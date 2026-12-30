export interface Stats {
  conversations_total: number;
  conversations_active: number;
  conversations_handed_off: number;
  conversations_last_7_days: number;
  messages_total: number;
  leads_total: number;
  leads_last_7_days: number;
  handoffs_open: number;
}

export type ConversationStatus = "active" | "closed" | "handed_off";

export interface Conversation {
  id: string;
  channel: string;
  status: string;
  stage: string;
  message_count: number;
  started_at: string;
  last_activity_at: string;
  ended_at: string | null;
  created_by_me: boolean;
}

export interface StaffMessage {
  seq: number;
  role: string;
  content: string | null;
  intent: string | null;
  stage: string | null;
}

export interface ConversationDetail {
  conversation: Conversation;
  messages: StaffMessage[];
  redacted: boolean;
}

export interface Lead {
  id: string;
  conversation_id: string;
  status: string;
  qualification_status: string;
  created_at: string;
  anonymized: boolean;
  name: string | null;
  email: string | null;
  phone: string | null;
}

export type HandoffStatus = "open" | "acknowledged" | "resolved";

export interface Handoff {
  id: string;
  conversation_id: string;
  reason: string;
  status: string;
  created_at: string;
  acknowledged_at: string | null;
  resolved_at: string | null;
}

export interface WidgetKey {
  configured: boolean;
  public_key: string | null;
  allowed_origins: string[];
  enabled: boolean;
}

export interface WidgetUpdate {
  rotate?: boolean;
  allowed_origins?: string[];
  enabled?: boolean;
}

export interface TenantSettings {
  default_language: string;
  voice_recording_enabled: boolean;
  retention_messages_days: number;
  retention_widget_sessions_days: number;
  retention_ai_traces_days: number;
  retention_voice_events_days: number;
  retention_audit_days: number;
}

export type TenantSettingsPatch = Partial<
  Pick<
    TenantSettings,
    | "default_language"
    | "retention_messages_days"
    | "retention_widget_sessions_days"
    | "retention_ai_traces_days"
    | "retention_voice_events_days"
  >
>;

export interface Page<T> {
  items: T[];
  limit: number;
  offset: number;
}
