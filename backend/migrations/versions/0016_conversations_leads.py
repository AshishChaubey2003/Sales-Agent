"""P4 conversations, messages, consent, leads and supporting tables (R3 schema)

Design: claude docs `p4-0016-implementation-ready-design.md` and
`p4-0016-final-clarifications.md` (B1-B6 and the two corrections). Owner
decisions S1-S13 locked there. app_owner se chalti hai.

Eight tenant-scoped tables, har ek par forced RLS aur ek tenant_isolation policy,
har tenant FK `ON DELETE RESTRICT` (S7, 0015 ke CASCADE se alag, jaan-boojh kar:
tenant hard-delete pehle hi ruk jaye, cascade append-only triggers ko bypass na
kare). Kisi role ke paas DELETE/TRUNCATE nahi, sivaay app_maintenance ke, aur wo
bhi sirf transaction-local purge door ke peeche (S8). Consent aur lead ka rishta
ek-tarfa hai (B1): leads.consent_record_id -> consent_records, koi circular FK
nahi. Encrypted columns bytea hain (nonce||ciphertext||tag), saath me key id.

Revision ID: 0016
Revises: 0015
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

TENANT_MATCH = "tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid"

TABLES = (
    "conversations",
    "messages",
    "conversation_summaries",
    "consent_records",
    "idempotency_keys",
    "leads",
    "lead_events",
    "handoff_events",
)

# --- permissions (S2, S3, S6; count 5:13 = owner 5, admin 5, agent 3) ---
NEW_PERMISSIONS = (
    "sales_brain.chat",
    "conversations.read",
    "conversations.read_all",
    "leads.capture",
    "leads.manage",
)
# Har system role ka POORA set (0009 + 0015 ke codes + 0016 ke naye). 0015 ki
# tarah: role ke paas isse alag kuch ho to migration ruk jaati hai, chupchaap
# merge nahi karti. 0015 me ye full sets CI me pass ho chuke hain; yahan sirf
# 0016 ke codes jud'te hain.
_EXISTING = {
    "owner": (
        "tenant.read",
        "leads.read",
        "tenant_settings.read",
        "tenant_settings.update",
        "members.read",
        "members.manage",
        "business.read",
        "catalog.manage",
        "business_hours.manage",
        "business_profile.manage",
    ),
    "admin": (
        "tenant.read",
        "leads.read",
        "tenant_settings.read",
        "tenant_settings.update",
        "members.read",
        "business.read",
        "catalog.manage",
        "business_hours.manage",
        "business_profile.manage",
    ),
    "agent": ("tenant.read", "leads.read", "business.read"),
}
_ADDED = {
    "owner": NEW_PERMISSIONS,
    "admin": NEW_PERMISSIONS,
    "agent": ("sales_brain.chat", "conversations.read", "leads.capture"),
}
ROLES = {role: _EXISTING[role] + _ADDED[role] for role in _EXISTING}
FORCED_FOR_SEED = ("roles", "role_permissions")


def _array(codes: tuple[str, ...]) -> str:
    return "ARRAY[" + ", ".join(f"'{code}'" for code in sorted(codes)) + "]"


# --- tables (parents before children) ---
CREATE_TABLES = (
    # conversations: har turn ka ghar. last_seq message counter; turn_lease_id/
    # turn_lease_until worker lease (B3). expires_at app bharti hai (tenant ki
    # retention_messages_days). status='purged' sirf app_maintenance laga sakta
    # hai (purge ke baad PII-free stub bachta hai).
    """
CREATE TABLE conversations (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    channel text NOT NULL,
    status text NOT NULL DEFAULT 'active',
    stage text NOT NULL DEFAULT 'greeting',
    last_seq bigint NOT NULL DEFAULT 0,
    summary_up_to_seq bigint NOT NULL DEFAULT 0,
    turn_lease_id uuid,
    turn_lease_until timestamptz,
    created_by_user_id uuid,
    started_at timestamptz NOT NULL DEFAULT now(),
    last_activity_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    ended_at timestamptz,
    expires_at timestamptz NOT NULL,
    purged_at timestamptz,
    CONSTRAINT conversations_pkey PRIMARY KEY (id),
    CONSTRAINT conversations_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT conversations_channel_check
        CHECK (channel IN ('internal', 'chat', 'voice')),
    CONSTRAINT conversations_status_check
        CHECK (status IN ('active', 'closed', 'handed_off', 'purged')),
    CONSTRAINT conversations_stage_check CHECK (stage IN ('greeting', 'discovery',
        'qualification', 'recommendation', 'objection_handling', 'lead_capture',
        'follow_up', 'human_handoff', 'closed')),
    CONSTRAINT conversations_last_seq_check CHECK (last_seq >= 0),
    CONSTRAINT conversations_lease_check
        CHECK ((turn_lease_id IS NULL) = (turn_lease_until IS NULL)),
    CONSTRAINT conversations_purged_check
        CHECK ((status = 'purged') = (purged_at IS NOT NULL))
)
""",
    # messages: append-only. content encrypted (customer/assistant); system/tool
    # rows ka payload sanitized meta me (kabhi values nahi). client_message_id
    # sirf customer rows par (idempotent retry, B4). responds_to_seq assistant row
    # par = jis customer seq ka jawab hai (B4 replay).
    """
CREATE TABLE messages (
    id bigint GENERATED ALWAYS AS IDENTITY,
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    conversation_id uuid NOT NULL,
    seq bigint NOT NULL,
    role text NOT NULL,
    client_message_id uuid,
    responds_to_seq bigint,
    content_ciphertext bytea,
    content_key_id text,
    intent text,
    stage text,
    meta jsonb,
    tokens_in integer,
    tokens_out integer,
    latency_ms integer,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT messages_pkey PRIMARY KEY (id),
    CONSTRAINT messages_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT messages_conversation_fk FOREIGN KEY (tenant_id, conversation_id)
        REFERENCES conversations (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT messages_tenant_id_conversation_id_seq_key
        UNIQUE (tenant_id, conversation_id, seq),
    CONSTRAINT messages_seq_check CHECK (seq > 0),
    CONSTRAINT messages_role_check
        CHECK (role IN ('customer', 'assistant', 'system', 'tool')),
    CONSTRAINT messages_client_message_check
        CHECK (role = 'customer' OR client_message_id IS NULL),
    CONSTRAINT messages_content_key_check
        CHECK ((content_ciphertext IS NULL) = (content_key_id IS NULL)),
    CONSTRAINT messages_content_required_check
        CHECK (role IN ('system', 'tool') OR content_ciphertext IS NOT NULL)
)
""",
    # conversation_summaries: append-only, hamesha encrypted (summary me PII dohra
    # sakta hai). id app banata hai (AAD ke liye), default sirf tests ke liye.
    """
CREATE TABLE conversation_summaries (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    conversation_id uuid NOT NULL,
    up_to_seq bigint NOT NULL,
    summary_ciphertext bytea NOT NULL,
    summary_key_id text NOT NULL,
    model text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT conversation_summaries_pkey PRIMARY KEY (id),
    CONSTRAINT conversation_summaries_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT conversation_summaries_conversation_fk
        FOREIGN KEY (tenant_id, conversation_id)
        REFERENCES conversations (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT conversation_summaries_window_key
        UNIQUE (tenant_id, conversation_id, up_to_seq),
    CONSTRAINT conversation_summaries_up_to_seq_check CHECK (up_to_seq > 0)
)
""",
    # consent_records: append-only, kabhi auto-purge nahi (S5, legal pending).
    # conversation_id soft ref (consent conversation se zyada jeeta hai). evidence
    # encrypted (customer ke apne shabd). consent_text_hash fixed wording ka hash
    # hai, customer text ka kabhi nahi. lead target key B1 ka FK target hai.
    """
CREATE TABLE consent_records (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    conversation_id uuid NOT NULL,
    revokes_consent_record_id uuid,
    purpose text NOT NULL,
    action text NOT NULL,
    channel text NOT NULL,
    consent_text_version text NOT NULL,
    consent_text_hash text NOT NULL,
    prompt_seq bigint NOT NULL,
    evidence_seq bigint NOT NULL,
    evidence_ciphertext bytea NOT NULL,
    evidence_key_id text NOT NULL,
    actor_user_id uuid,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT consent_records_pkey PRIMARY KEY (id),
    CONSTRAINT consent_records_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT consent_records_lead_target_key
        UNIQUE (tenant_id, id, conversation_id, purpose, action),
    CONSTRAINT consent_records_revokes_fk
        FOREIGN KEY (tenant_id, revokes_consent_record_id)
        REFERENCES consent_records (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT consent_records_purpose_check CHECK (purpose IN ('lead_capture')),
    CONSTRAINT consent_records_action_check CHECK (action IN ('granted', 'revoked')),
    CONSTRAINT consent_records_channel_check
        CHECK (channel IN ('internal', 'chat', 'voice')),
    CONSTRAINT consent_records_revoked_check
        CHECK ((action = 'revoked') = (revokes_consent_record_id IS NOT NULL)),
    CONSTRAINT consent_records_prompt_seq_check CHECK (prompt_seq > 0),
    CONSTRAINT consent_records_evidence_seq_check CHECK (evidence_seq > prompt_seq)
)
""",
    # idempotency_keys: ek turn ek key. key uuid (PII asambhav). request_hmac +
    # key id fingerprint (B2). lease ownership B3 ke saath. 24 ghante me expire.
    """
CREATE TABLE idempotency_keys (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    scope text NOT NULL,
    key uuid NOT NULL,
    conversation_id uuid NOT NULL,
    request_hmac bytea NOT NULL,
    request_hmac_key_id text NOT NULL,
    status text NOT NULL,
    lease_id uuid,
    lease_until timestamptz,
    attempt integer NOT NULL DEFAULT 1,
    customer_seq bigint NOT NULL,
    assistant_seq bigint,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    CONSTRAINT idempotency_keys_pkey PRIMARY KEY (id),
    CONSTRAINT idempotency_keys_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT idempotency_keys_scope_key UNIQUE (tenant_id, scope, key),
    CONSTRAINT idempotency_keys_conversation_fk
        FOREIGN KEY (tenant_id, conversation_id)
        REFERENCES conversations (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT idempotency_keys_scope_check CHECK (scope IN ('message_send')),
    CONSTRAINT idempotency_keys_status_check
        CHECK (status IN ('in_progress', 'done', 'failed')),
    CONSTRAINT idempotency_keys_attempt_check CHECK (attempt BETWEEN 1 AND 3),
    CONSTRAINT idempotency_keys_lease_check CHECK ((status = 'in_progress')
        = (lease_id IS NOT NULL AND lease_until IS NOT NULL)),
    CONSTRAINT idempotency_keys_done_check
        CHECK ((status = 'done') = (assistant_seq IS NOT NULL))
)
""",
    # leads: PII encrypted + per-tenant blind index. consent FK generated columns
    # se pakka karta hai purpose/action (B1). ek lead per conversation aur per
    # grant. PII write-once (trigger); anonymize = sab NULL (CHECK dono haal).
    """
CREATE TABLE leads (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    origin_conversation_id uuid NOT NULL,
    consent_record_id uuid NOT NULL,
    consent_purpose text GENERATED ALWAYS AS ('lead_capture') STORED,
    consent_action text GENERATED ALWAYS AS ('granted') STORED,
    status text NOT NULL DEFAULT 'new',
    qualification_status text NOT NULL DEFAULT 'unqualified',
    qualification_data jsonb NOT NULL DEFAULT '{}',
    name_ciphertext bytea,
    email_ciphertext bytea,
    phone_ciphertext bytea,
    email_blind_index bytea,
    phone_blind_index bytea,
    key_id text,
    blind_index_key_id text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    anonymized_at timestamptz,
    CONSTRAINT leads_pkey PRIMARY KEY (id),
    CONSTRAINT leads_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT leads_origin_conversation_key UNIQUE (tenant_id, origin_conversation_id),
    CONSTRAINT leads_consent_record_key UNIQUE (tenant_id, consent_record_id),
    CONSTRAINT leads_conversation_fk FOREIGN KEY (tenant_id, origin_conversation_id)
        REFERENCES conversations (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT leads_consent_fk
        FOREIGN KEY (tenant_id, consent_record_id, origin_conversation_id,
            consent_purpose, consent_action)
        REFERENCES consent_records (tenant_id, id, conversation_id, purpose, action)
        ON DELETE RESTRICT,
    CONSTRAINT leads_status_check
        CHECK (status IN ('new', 'contacted', 'converted', 'lost', 'anonymized')),
    CONSTRAINT leads_qualification_status_check
        CHECK (qualification_status IN ('unqualified', 'qualified', 'disqualified')),
    CONSTRAINT leads_pii_state_check CHECK (
        (status = 'anonymized' AND anonymized_at IS NOT NULL
            AND name_ciphertext IS NULL AND email_ciphertext IS NULL
            AND phone_ciphertext IS NULL AND email_blind_index IS NULL
            AND phone_blind_index IS NULL AND key_id IS NULL
            AND blind_index_key_id IS NULL)
        OR (status <> 'anonymized' AND anonymized_at IS NULL
            AND key_id IS NOT NULL AND blind_index_key_id IS NOT NULL
            AND (email_ciphertext IS NOT NULL OR phone_ciphertext IS NOT NULL)
            AND ((email_ciphertext IS NULL) = (email_blind_index IS NULL))
            AND ((phone_ciphertext IS NULL) = (phone_blind_index IS NULL)))
    )
)
""",
    # lead_events: append-only. anonymize ke 365 din baad purge (door).
    """
CREATE TABLE lead_events (
    id bigint GENERATED ALWAYS AS IDENTITY,
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    lead_id uuid NOT NULL,
    event_type text NOT NULL,
    detail jsonb,
    actor_type text NOT NULL,
    actor_user_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT lead_events_pkey PRIMARY KEY (id),
    CONSTRAINT lead_events_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT lead_events_lead_fk FOREIGN KEY (tenant_id, lead_id)
        REFERENCES leads (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT lead_events_type_check CHECK (event_type IN ('created', 'qualified',
        'disqualified', 'updated', 'handed_off', 'contacted', 'converted', 'lost',
        'consent_revoked', 'anonymized', 'pii_read')),
    CONSTRAINT lead_events_actor_check CHECK (actor_type IN ('system', 'user',
        'maintenance'))
)
""",
    # handoff_events: UPDATE sirf status/ack/resolved columns par (grant se);
    # DELETE conversation purge door se.
    """
CREATE TABLE handoff_events (
    id uuid NOT NULL DEFAULT gen_random_uuid(),
    tenant_id uuid NOT NULL REFERENCES tenants (id) ON DELETE RESTRICT,
    conversation_id uuid NOT NULL,
    reason text NOT NULL,
    status text NOT NULL DEFAULT 'open',
    message_seq bigint,
    audit_request_id text,
    acknowledged_by_user_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    acknowledged_at timestamptz,
    resolved_at timestamptz,
    CONSTRAINT handoff_events_pkey PRIMARY KEY (id),
    CONSTRAINT handoff_events_tenant_id_id_key UNIQUE (tenant_id, id),
    CONSTRAINT handoff_events_conversation_fk FOREIGN KEY (tenant_id, conversation_id)
        REFERENCES conversations (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT handoff_events_reason_check CHECK (reason IN ('customer_request',
        'low_confidence', 'tool_failure', 'policy', 'llm_unavailable',
        'validation_failed', 'consent_conflict', 'attempts_exhausted')),
    CONSTRAINT handoff_events_status_check
        CHECK (status IN ('open', 'acknowledged', 'resolved'))
)
""",
)

INDEXES = (
    "CREATE INDEX conversations_activity_idx ON conversations "
    "(tenant_id, last_activity_at DESC)",
    "CREATE INDEX conversations_status_idx ON conversations (tenant_id, status)",
    "CREATE INDEX conversations_owner_idx ON conversations "
    "(tenant_id, created_by_user_id, last_activity_at DESC)",
    "CREATE INDEX conversations_expiry_idx ON conversations "
    "(tenant_id, expires_at) WHERE status <> 'purged'",
    "CREATE UNIQUE INDEX messages_client_message_key ON messages "
    "(tenant_id, conversation_id, client_message_id) "
    "WHERE client_message_id IS NOT NULL",
    "CREATE INDEX messages_created_idx ON messages (tenant_id, created_at)",
    "CREATE INDEX consent_records_conversation_idx ON consent_records "
    "(tenant_id, conversation_id, recorded_at)",
    "CREATE UNIQUE INDEX consent_records_one_revocation_key ON consent_records "
    "(tenant_id, revokes_consent_record_id) "
    "WHERE revokes_consent_record_id IS NOT NULL",
    "CREATE INDEX idempotency_keys_conversation_idx ON idempotency_keys "
    "(tenant_id, conversation_id, status)",
    "CREATE INDEX idempotency_keys_expiry_idx ON idempotency_keys "
    "(tenant_id, expires_at)",
    "CREATE INDEX leads_email_index_idx ON leads (tenant_id, email_blind_index) "
    "WHERE email_blind_index IS NOT NULL",
    "CREATE INDEX leads_phone_index_idx ON leads (tenant_id, phone_blind_index) "
    "WHERE phone_blind_index IS NOT NULL",
    "CREATE INDEX leads_status_idx ON leads (tenant_id, status, created_at)",
    "CREATE INDEX lead_events_lead_idx ON lead_events (tenant_id, lead_id, created_at)",
    "CREATE INDEX handoff_events_status_idx ON handoff_events "
    "(tenant_id, status, created_at)",
)

# --- trigger functions ---
# Append-only (messages, conversation_summaries): UPDATE/TRUNCATE kabhi nahi.
# DELETE sirf app_maintenance, sirf app.conversation_purge = on, sirf us
# conversation ki rows jiska last_activity_at cutoff se purana hai. cutoff setting
# na ho to NULL -> door band (fail closed). Door R3 me bandh rehta hai jab tak
# retention job (baad me) use nahi karti; grants S8 ke hisaab se abhi hain.
FORBID_CONVERSATION_CHILD = """
CREATE FUNCTION forbid_conversation_child_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'app_maintenance'
       AND current_setting('app.conversation_purge', true) = 'on'
       AND EXISTS (SELECT 1 FROM conversations c
           WHERE c.tenant_id = OLD.tenant_id AND c.id = OLD.conversation_id
           AND c.last_activity_at
           < current_setting('app.conversation_purge_cutoff', true)::timestamptz)
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END
$$
"""

# consent_records: kuch bhi badalna/mitana mana, koi door nahi (S5).
FORBID_CONSENT = """
CREATE FUNCTION forbid_consent_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'consent_records is append-only';
END
$$
"""

# leads BEFORE INSERT: revoke ho chuki consent par nayi lead nahi (B5 race).
CHECK_CONSENT_NOT_REVOKED = """
CREATE FUNCTION check_lead_consent_not_revoked() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM consent_records r
               WHERE r.tenant_id = NEW.tenant_id
               AND r.revokes_consent_record_id = NEW.consent_record_id) THEN
        RAISE EXCEPTION 'consent for this lead has been revoked'
            USING ERRCODE = 'integrity_constraint_violation',
                  CONSTRAINT = 'leads_consent_not_revoked';
    END IF;
    RETURN NEW;
END
$$
"""

# leads BEFORE UPDATE: PII aur key columns write-once. Har column ya waisa hi
# rahe, ya non-NULL se NULL ho (erasure). Overwrite kabhi nahi (B5/H3).
GUARD_LEAD_PII = """
CREATE FUNCTION guard_lead_pii() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    col text;
    old_v bytea;
    new_v bytea;
BEGIN
    FOREACH col IN ARRAY ARRAY['name_ciphertext', 'email_ciphertext',
        'phone_ciphertext', 'email_blind_index', 'phone_blind_index'] LOOP
        EXECUTE format('SELECT ($1).%I, ($2).%I', col, col)
            INTO old_v, new_v USING OLD, NEW;
        IF old_v IS DISTINCT FROM new_v AND NOT (old_v IS NOT NULL AND new_v IS NULL)
        THEN
            RAISE EXCEPTION 'lead PII is write-once'
                USING ERRCODE = 'integrity_constraint_violation',
                      CONSTRAINT = 'leads_pii_write_once';
        END IF;
    END LOOP;
    IF (OLD.key_id IS DISTINCT FROM NEW.key_id
        AND NOT (OLD.key_id IS NOT NULL AND NEW.key_id IS NULL))
       OR (OLD.blind_index_key_id IS DISTINCT FROM NEW.blind_index_key_id
        AND NOT (OLD.blind_index_key_id IS NOT NULL AND NEW.blind_index_key_id IS NULL))
    THEN
        RAISE EXCEPTION 'lead PII is write-once'
            USING ERRCODE = 'integrity_constraint_violation',
                  CONSTRAINT = 'leads_pii_write_once';
    END IF;
    RETURN NEW;
END
$$
"""

# lead_events: UPDATE/TRUNCATE mana. DELETE sirf anonymized lead ke 365 din baad.
FORBID_LEAD_EVENT = """
CREATE FUNCTION forbid_lead_event_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'app_maintenance'
       AND current_setting('app.lead_purge', true) = 'on'
       AND EXISTS (SELECT 1 FROM leads l
                   WHERE l.tenant_id = OLD.tenant_id AND l.id = OLD.lead_id
                   AND l.status = 'anonymized'
                   AND l.anonymized_at < now() - interval '365 days')
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'lead_events is append-only';
END
$$
"""

# handoff_events DELETE: conversation purge door jaisa. UPDATE grant se bandha hai.
GUARD_HANDOFF_DELETE = """
CREATE FUNCTION guard_handoff_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'app_maintenance'
       AND current_setting('app.conversation_purge', true) = 'on'
       AND EXISTS (SELECT 1 FROM conversations c
           WHERE c.tenant_id = OLD.tenant_id AND c.id = OLD.conversation_id
           AND c.last_activity_at
           < current_setting('app.conversation_purge_cutoff', true)::timestamptz)
    THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'handoff_events may be deleted only by the purge door';
END
$$
"""

# idempotency_keys DELETE: sirf app_maintenance, sirf expire ho chuki rows.
GUARD_IDEMPOTENCY_DELETE = """
CREATE FUNCTION guard_idempotency_delete() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND current_user = 'app_maintenance'
       AND OLD.expires_at < now() THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'idempotency_keys may be deleted only when expired by maintenance';
END
$$
"""

# conversations: status='purged' sirf app_maintenance laga sakta hai.
GUARD_CONVERSATION_PURGE = """
CREATE FUNCTION guard_conversation_purge() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status = 'purged' AND current_user <> 'app_maintenance' THEN
        RAISE EXCEPTION 'only app_maintenance may purge a conversation';
    END IF;
    RETURN NEW;
END
$$
"""

TRIGGERS = (
    "CREATE TRIGGER messages_immutable BEFORE UPDATE OR DELETE ON messages "
    "FOR EACH ROW EXECUTE FUNCTION forbid_conversation_child_mutation()",
    "CREATE TRIGGER messages_no_truncate BEFORE TRUNCATE ON messages "
    "FOR EACH STATEMENT EXECUTE FUNCTION forbid_conversation_child_mutation()",
    "CREATE TRIGGER conversation_summaries_immutable BEFORE UPDATE OR DELETE "
    "ON conversation_summaries FOR EACH ROW "
    "EXECUTE FUNCTION forbid_conversation_child_mutation()",
    "CREATE TRIGGER conversation_summaries_no_truncate BEFORE TRUNCATE "
    "ON conversation_summaries FOR EACH STATEMENT "
    "EXECUTE FUNCTION forbid_conversation_child_mutation()",
    "CREATE TRIGGER consent_records_immutable BEFORE UPDATE OR DELETE "
    "ON consent_records FOR EACH ROW EXECUTE FUNCTION forbid_consent_mutation()",
    "CREATE TRIGGER consent_records_no_truncate BEFORE TRUNCATE ON consent_records "
    "FOR EACH STATEMENT EXECUTE FUNCTION forbid_consent_mutation()",
    "CREATE TRIGGER leads_consent_not_revoked BEFORE INSERT ON leads "
    "FOR EACH ROW EXECUTE FUNCTION check_lead_consent_not_revoked()",
    "CREATE TRIGGER leads_pii_write_once BEFORE UPDATE ON leads "
    "FOR EACH ROW EXECUTE FUNCTION guard_lead_pii()",
    "CREATE TRIGGER lead_events_immutable BEFORE UPDATE OR DELETE ON lead_events "
    "FOR EACH ROW EXECUTE FUNCTION forbid_lead_event_mutation()",
    "CREATE TRIGGER lead_events_no_truncate BEFORE TRUNCATE ON lead_events "
    "FOR EACH STATEMENT EXECUTE FUNCTION forbid_lead_event_mutation()",
    "CREATE TRIGGER handoff_events_delete_guard BEFORE DELETE ON handoff_events "
    "FOR EACH ROW EXECUTE FUNCTION guard_handoff_delete()",
    "CREATE TRIGGER handoff_events_no_truncate BEFORE TRUNCATE ON handoff_events "
    "FOR EACH STATEMENT EXECUTE FUNCTION guard_handoff_delete()",
    "CREATE TRIGGER idempotency_keys_delete_guard BEFORE DELETE ON idempotency_keys "
    "FOR EACH ROW EXECUTE FUNCTION guard_idempotency_delete()",
    "CREATE TRIGGER idempotency_keys_no_truncate BEFORE TRUNCATE ON idempotency_keys "
    "FOR EACH STATEMENT EXECUTE FUNCTION guard_idempotency_delete()",
    "CREATE TRIGGER conversations_purge_guard BEFORE UPDATE ON conversations "
    "FOR EACH ROW EXECUTE FUNCTION guard_conversation_purge()",
)

FUNCTIONS_TO_DROP = (
    "forbid_conversation_child_mutation()",
    "forbid_consent_mutation()",
    "check_lead_consent_not_revoked()",
    "guard_lead_pii()",
    "forbid_lead_event_mutation()",
    "guard_handoff_delete()",
    "guard_idempotency_delete()",
    "guard_conversation_purge()",
)

# --- grants (sirf app_runtime, aur purge ke liye app_maintenance; DELETE/TRUNCATE
# app_runtime ko kabhi nahi) ---
GRANTS = (
    # conversations
    "GRANT SELECT, INSERT ON conversations TO app_runtime",
    "GRANT UPDATE (status, stage, last_seq, summary_up_to_seq, turn_lease_id, "
    "turn_lease_until, last_activity_at, updated_at, ended_at) "
    "ON conversations TO app_runtime",
    "GRANT SELECT (id, tenant_id, status, last_activity_at, expires_at, purged_at) "
    "ON conversations TO app_maintenance",
    "GRANT UPDATE (status, purged_at, ended_at, turn_lease_id, turn_lease_until, "
    "updated_at) ON conversations TO app_maintenance",
    # messages
    "GRANT SELECT, INSERT ON messages TO app_runtime",
    "GRANT SELECT (id, tenant_id, conversation_id, created_at), DELETE "
    "ON messages TO app_maintenance",
    # conversation_summaries
    "GRANT SELECT, INSERT ON conversation_summaries TO app_runtime",
    "GRANT SELECT (id, tenant_id, conversation_id), DELETE "
    "ON conversation_summaries TO app_maintenance",
    # consent_records
    "GRANT SELECT, INSERT ON consent_records TO app_runtime",
    # idempotency_keys
    "GRANT SELECT, INSERT ON idempotency_keys TO app_runtime",
    "GRANT UPDATE (status, lease_id, lease_until, attempt, assistant_seq) "
    "ON idempotency_keys TO app_runtime",
    "GRANT SELECT (id, tenant_id, expires_at), DELETE "
    "ON idempotency_keys TO app_maintenance",
    # leads
    "GRANT SELECT, INSERT ON leads TO app_runtime",
    "GRANT UPDATE (status, qualification_status, qualification_data, updated_at, "
    "name_ciphertext, email_ciphertext, phone_ciphertext, email_blind_index, "
    "phone_blind_index, key_id, blind_index_key_id, anonymized_at) "
    "ON leads TO app_runtime",
    "GRANT SELECT (id, tenant_id, status, created_at, anonymized_at) "
    "ON leads TO app_maintenance",
    "GRANT UPDATE (status, anonymized_at, updated_at, name_ciphertext, "
    "email_ciphertext, phone_ciphertext, email_blind_index, phone_blind_index, "
    "key_id, blind_index_key_id) ON leads TO app_maintenance",
    # lead_events
    "GRANT SELECT, INSERT ON lead_events TO app_runtime",
    "GRANT SELECT (id, tenant_id, lead_id, created_at), "
    "INSERT (tenant_id, lead_id, event_type, detail, actor_type, created_at), DELETE "
    "ON lead_events TO app_maintenance",
    # handoff_events
    "GRANT SELECT, INSERT ON handoff_events TO app_runtime",
    "GRANT UPDATE (status, acknowledged_by_user_id, acknowledged_at, resolved_at, "
    "updated_at) ON handoff_events TO app_runtime",
    "GRANT SELECT (id, tenant_id, conversation_id), DELETE "
    "ON handoff_events TO app_maintenance",
    # retention job ko tenant ki message retention chahiye (0014 ne sirf audit di).
    "GRANT SELECT (retention_messages_days) ON tenant_settings TO app_maintenance",
)

FUNCTION_STATEMENTS = (
    FORBID_CONVERSATION_CHILD,
    FORBID_CONSENT,
    CHECK_CONSENT_NOT_REVOKED,
    GUARD_LEAD_PII,
    FORBID_LEAD_EVENT,
    GUARD_HANDOFF_DELETE,
    GUARD_IDEMPOTENCY_DELETE,
    GUARD_CONVERSATION_PURGE,
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for statement in CREATE_TABLES:
        op.execute(statement)
    for statement in INDEXES:
        op.execute(statement)
    for statement in FUNCTION_STATEMENTS:
        op.execute(statement)
    for statement in TRIGGERS:
        op.execute(statement)
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} "
            f"USING ({TENANT_MATCH}) WITH CHECK ({TENANT_MATCH})"
        )
    for statement in GRANTS:
        op.execute(statement)
    _seed_permissions()


def _seed_permissions() -> None:
    for table in FORCED_FOR_SEED:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    for code in NEW_PERMISSIONS:
        op.execute(
            f"INSERT INTO permissions (code) VALUES ('{code}') ON CONFLICT DO NOTHING"
        )
    for role, codes in ROLES.items():
        op.execute(
            "INSERT INTO role_permissions (role_id, permission_id) "
            "SELECT r.id, p.id FROM roles r, permissions p "
            f"WHERE r.tenant_id IS NULL AND r.name = '{role}' "
            f"AND p.code = ANY({_array(codes)}) ON CONFLICT DO NOTHING"
        )
        op.execute(
            f"""
DO $$
BEGIN
    IF (SELECT array_agg(p.code ORDER BY p.code COLLATE "C")
        FROM roles r
        JOIN role_permissions rp ON rp.role_id = r.id
        JOIN permissions p ON p.id = rp.permission_id
        WHERE r.tenant_id IS NULL AND r.name = '{role}')
       IS DISTINCT FROM {_array(codes)}
    THEN
        RAISE EXCEPTION 'system role {role} does not match the approved permissions';
    END IF;
END $$
"""
        )
    for table in FORCED_FOR_SEED:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Pehle seed hatao (role_permissions CASCADE se nahi jaati).
    for table in FORCED_FOR_SEED:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
    op.execute(
        "DELETE FROM role_permissions WHERE permission_id IN "
        f"(SELECT id FROM permissions WHERE code = ANY({_array(NEW_PERMISSIONS)}))"
    )
    op.execute(f"DELETE FROM permissions WHERE code = ANY({_array(NEW_PERMISSIONS)})")
    for table in FORCED_FOR_SEED:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    # Tables ulte dependency kram me: child pehle, parent (conversations) aakhir me.
    op.execute("DROP TABLE lead_events")
    op.execute("DROP TABLE leads")
    op.execute("DROP TABLE consent_records")
    op.execute("DROP TABLE handoff_events")
    op.execute("DROP TABLE conversation_summaries")
    op.execute("DROP TABLE idempotency_keys")
    op.execute("DROP TABLE messages")
    op.execute("DROP TABLE conversations")
    for function in FUNCTIONS_TO_DROP:
        op.execute(f"DROP FUNCTION {function}")
