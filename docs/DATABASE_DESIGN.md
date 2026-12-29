# Database Design

Status: design document. It describes the target schema, and most of it is not built. Built so far (migrations 0001 to 0013): `tenants`, `tenant_settings`, `audit_events`, `users`, `roles`, `permissions`, `role_permissions`, `memberships`. Sections 20 to 22 record how the built parts differ from the design.

## 1. Final decisions

| Area | Decision |
|---|---|
| Primary database | PostgreSQL 16 with pgvector: relational data, vector search, full-text search, RLS |
| Cache and queue | Redis: cache, rate limiting, temporary session state, Celery broker |
| Future option | Qdrant only if measured scale or latency justifies it. Not in the MVP |
| Not used | MongoDB (not required for the MVP) |
| Structured business data | PostgreSQL tables queried with SQL: exact prices, availability, hours, FAQs |
| Unstructured knowledge | RAG over documents, policies, PDFs and descriptive content |
| Identity | One Keycloak realm for the MVP. Users identified by (issuer, sub). Memberships, roles and permissions live in PostgreSQL |
| Tenant isolation | tenant_id on every tenant-owned row, composite tenant-aware foreign keys, RLS enabled and forced |
| PII | TLS in transit, encryption at rest, AES-256-GCM field encryption for sensitive PII, keys outside the database (managed KMS in production), blind indexes for searchable fields |
| Embeddings | BGE-M3 candidate, 1024 dimensions, model and version stored with every embedding, validated before production |
| AI providers | Called only through provider interfaces (adapters), so business logic never imports a vendor SDK. LLM: Groq as the initial default. STT and TTS: configurable, chosen after latency and cost benchmarks in the Voice AI phase |
| Consent and leads | A lead cannot exist without explicit consent. Every lead references the granted consent record it was created from (see section 7) |
| Message encryption | Sensitive message content is field-encrypted (AES-256-GCM, envelope keys outside PostgreSQL, AWS KMS compatible; see section 15) |

## 2. Conventions

- Primary keys are uuid (gen_random_uuid()). High-volume append tables use bigint identity.
- All timestamps are timestamptz, stored and handled in UTC. The database time zone is UTC. Local times exist only in business hours and availability, with the IANA zone stored next to them.
- Every tenant-owned table has tenant_id uuid NOT NULL and UNIQUE (tenant_id, id).
- Child foreign keys are composite: (tenant_id, parent_id) references (tenant_id, id).
- Status columns use text with CHECK constraints (easier to migrate than enums).
- Money is numeric(12,2) plus an ISO 4217 currency code. Never float.
- Diagrams show key columns only. Composite keys and composite foreign keys cannot be drawn in Mermaid, so they are listed in section 9.
- Dotted relationship lines mean a soft reference with no foreign key.

## 3. ERD 1: Identity and tenancy

```mermaid
erDiagram
    tenants ||--|| tenant_settings : has
    tenants ||--o{ tenant_domains : verifies
    tenants ||--o{ widget_configs : configures
    tenants ||--o{ memberships : has
    tenants |o--o{ roles : defines
    users ||--o{ memberships : joins
    roles ||--o{ memberships : assigned
    roles ||--o{ role_permissions : grants
    permissions ||--o{ role_permissions : included_in

    tenants {
        uuid id PK
        text slug UK
        text name
        text status "active, suspended, deleted"
        timestamptz created_at
    }
    tenant_settings {
        uuid tenant_id PK, FK
        int retention_messages_days "default 180"
        int retention_widget_sessions_days "default 30"
        int retention_ai_traces_days "default 30"
        int retention_voice_events_days "default 30"
        int retention_audit_days "default 365"
        int retention_leads_days "default 365, added with the leads migration"
        bool voice_recording_enabled "default false"
        int voice_recording_retention_days "null while disabled"
        text default_language
        timestamptz updated_at
    }
    tenant_domains {
        uuid id PK
        uuid tenant_id FK
        text domain UK "globally unique"
        timestamptz verified_at
    }
    widget_configs {
        uuid id PK
        uuid tenant_id FK
        text name
        jsonb appearance
        bool is_active
        timestamptz created_at
    }
    users {
        uuid id PK
        text issuer "UK with subject"
        text subject "Keycloak sub"
        bytea email_ciphertext
        bytea email_blind_index
        text key_id
        timestamptz created_at
    }
    memberships {
        uuid id PK
        uuid tenant_id FK
        uuid user_id FK
        uuid role_id FK
        text status "invited, active, suspended"
    }
    roles {
        uuid id PK
        uuid tenant_id FK "null means system role"
        text name
    }
    permissions {
        uuid id PK
        text code UK "for example leads.read"
    }
    role_permissions {
        uuid role_id PK, FK
        uuid permission_id PK, FK
    }
```

- A user is global. Access exists only through a membership in a tenant.
- System roles (tenant_id null) are shared templates. Tenants can add their own roles.

## 4. ERD 2: Structured business data (queried with SQL, never RAG)

```mermaid
erDiagram
    tenants ||--o| business_profiles : describes
    tenants ||--o{ products : sells
    tenants ||--o{ services : offers
    tenants ||--o{ business_hours : opens
    tenants ||--o{ business_faqs : answers
    products |o--o{ product_prices : priced_by
    services |o--o{ product_prices : priced_by

    business_profiles {
        uuid tenant_id PK, FK
        text display_name
        text description
        text timezone "IANA zone"
        text currency "ISO 4217"
        text default_language
        text contact_email
        text contact_phone
    }
    products {
        uuid id PK
        uuid tenant_id FK
        text sku "UK per tenant"
        text name
        text description
        text availability_status "in_stock, limited, out_of_stock, discontinued"
        int stock_quantity "nullable"
        timestamptz availability_updated_at
        text status "draft, active, archived"
    }
    services {
        uuid id PK
        uuid tenant_id FK
        text name
        text description
        int duration_minutes
        bool requires_booking
        text status "draft, active, archived"
    }
    product_prices {
        uuid id PK
        uuid tenant_id FK
        uuid product_id FK "nullable"
        uuid service_id FK "nullable"
        numeric amount
        text currency
        text price_type "list, discount"
        timestamptz valid_from
        timestamptz valid_to "nullable"
    }
    business_hours {
        uuid id PK
        uuid tenant_id FK
        smallint day_of_week "0 to 6"
        time opens_at
        time closes_at
        bool is_closed
    }
    business_faqs {
        uuid id PK
        uuid tenant_id FK
        text question
        text answer
        text language
        text status "draft, published, archived"
        timestamptz updated_at
    }
```

- Exactly one of product_id or service_id is set on a price row. Overlapping validity ranges for the same item are rejected by an exclusion constraint.
- The agent reads price, availability and hours only through these tables. Availability carries a freshness timestamp so stale stock can be detected.
- FAQs are exact, published answers served by SQL and full-text search. They are not embedded in the MVP.

## 5. ERD 3: Knowledge base and RAG

```mermaid
erDiagram
    tenants ||--o{ documents : owns
    documents ||--o{ document_versions : versions
    document_versions ||--o{ document_chunks : contains
    document_versions ||--o{ ingestion_jobs : processed_by
    document_chunks ||--o{ chunk_embeddings : embedded_as
    embedding_models ||--o{ chunk_embeddings : produced

    documents {
        uuid id PK
        uuid tenant_id FK
        text title
        text source_type "upload, url, api"
        text status "active, archived"
        uuid created_by FK
        timestamptz created_at
    }
    document_versions {
        uuid id PK
        uuid tenant_id FK
        uuid document_id FK
        int version_no
        text content_hash
        text storage_uri
        text status "uploaded, validating, parsing, chunking, embedding, verifying, ready, active, superseded, failed, quarantined"
        timestamptz created_at
        timestamptz activated_at
    }
    ingestion_jobs {
        uuid id PK
        uuid tenant_id FK
        uuid document_version_id FK
        text stage
        text status "queued, running, succeeded, failed"
        int attempts
        text error_code
        timestamptz started_at
        timestamptz finished_at
    }
    document_chunks {
        uuid id PK
        uuid tenant_id FK
        uuid document_version_id FK
        int chunk_index
        text content
        text content_hash
        text section_path
        int page_from
        int page_to
        int token_count
        tsvector fts
    }
    embedding_models {
        uuid id PK
        text name "for example bge-m3"
        text version
        int dimension
        text provider
    }
    chunk_embeddings {
        uuid chunk_id PK, FK
        uuid embedding_model_id PK, FK
        uuid tenant_id FK
        int dimension "CHECK equals 1024"
        vector embedding "1024 dimensions"
        timestamptz created_at
    }
```

- A version moves through the ingestion states in order. Only a version that passed verification can become active, and activation (supersede the old version, activate the new one) happens in one transaction.
- Retrieval reads only chunks of the active version, so a half-ingested or failed upload is never searchable.
- Superseded versions are kept while any message citation points at them, so evidence stays traceable to its original source.
## 6. ERD 4: Conversations, messages and voice

```mermaid
erDiagram
    tenants ||--o{ conversations : owns
    conversations ||--o{ widget_sessions : connects_via
    conversations ||--o{ messages : contains
    conversations ||--o{ conversation_summaries : summarized_by
    conversations ||--o{ voice_sessions : has
    widget_sessions |o--o{ voice_sessions : carries
    voice_sessions ||--o{ voice_session_events : records
    voice_sessions |o--o{ messages : produced
    messages |o--o{ voice_session_events : built_from
    messages ||--o{ message_citations : cites
    document_chunks ||--o{ message_citations : evidence_for

    conversations {
        uuid id PK
        uuid tenant_id FK
        uuid widget_config_id FK
        text status "active, closed, handed_off"
        bigint last_seq "message counter"
        timestamptz started_at
        timestamptz last_activity_at
        timestamptz ended_at
        timestamptz expires_at "retention"
    }
    widget_sessions {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        text jti UK
        text channel "chat, voice"
        text origin
        text ip_hash
        timestamptz issued_at
        timestamptz expires_at
        timestamptz revoked_at
    }
    messages {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        bigint seq "UK per conversation"
        text role "customer, assistant, system, human_agent"
        text source "text, voice"
        text content
        text client_message_id "idempotency, nullable"
        uuid voice_session_id FK "nullable"
        timestamptz created_at
    }
    conversation_summaries {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        bigint up_to_seq
        text summary
        text model
        timestamptz created_at
    }
    message_citations {
        uuid message_id PK, FK
        uuid chunk_id PK, FK
        uuid tenant_id FK
        uuid document_version_id FK
        int rank
    }
    voice_sessions {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        uuid widget_session_id FK
        text status "connecting, active, reconnecting, ended, failed"
        text pipeline_version
        text stt_provider
        text tts_provider
        bool recording_enabled "default false"
        timestamptz started_at
        timestamptz ended_at
        text end_reason
    }
    voice_session_events {
        bigint id PK
        uuid tenant_id FK
        uuid voice_session_id FK
        int seq
        text event_type "segment_accepted, segment_rejected, segment_uncertain, overlap_detected, speaker_change, barge_in, turn_completed, reconnect, error"
        timestamptz occurred_at
        real speech_probability
        real noise_probability
        real speech_clarity
        real transcription_confidence "null if STT did not run"
        bool overlapping_speech
        int speaker_count_estimate
        real customer_speaker_confidence
        text audio_quality_status
        bool accepted_for_conversation
        text reason_code
        uuid message_id FK "nullable"
        jsonb detail
    }
```

- One conversation can have many widget sessions (reconnects, switching from chat to voice), so continuity survives a dropped connection.
- Voice events store scores and decisions only. No raw audio is stored. Rejected or uncertain segments are never transcribed or stored as text, so background speakers' words never reach the database.
- A customer turn is built from one or more accepted segments. The turn_completed event points to the message it produced.
## 7. ERD 5: Sales operations

```mermaid
erDiagram
    tenants ||--o{ leads : owns
    conversations |o--o{ leads : originates
    leads ||--o{ lead_events : tracks
    consent_records ||--o| leads : authorizes_creation
    leads ||--o{ consent_records : later_grants_and_revocations
    conversations ||..o{ consent_records : soft_ref
    messages ||..o{ consent_records : soft_ref
    leads ||--o{ meeting_requests : requests
    consent_records ||--o{ meeting_requests : authorizes
    meeting_requests ||--o| meetings : schedules
    sales_representatives ||--o{ meetings : handles
    sales_representatives ||--o{ representative_availability : works
    sales_representatives |o--o{ handoff_events : receives
    conversations ||--o{ handoff_events : escalates
    memberships |o--o| sales_representatives : logs_in_as

    leads {
        uuid id PK
        uuid tenant_id FK
        uuid origin_conversation_id FK "nullable"
        uuid consent_record_id FK "NOT NULL, granted lead_capture consent"
        text status "new, contacted, converted, lost, anonymized"
        text qualification_status "unqualified, qualified, disqualified"
        jsonb qualification_data "non-PII answers"
        bytea name_ciphertext
        bytea email_ciphertext
        bytea email_blind_index
        bytea phone_ciphertext
        bytea phone_blind_index
        text key_id
        timestamptz created_at
        timestamptz anonymized_at
    }
    lead_events {
        bigint id PK
        uuid tenant_id FK
        uuid lead_id FK
        text event_type
        jsonb detail
        timestamptz created_at
    }
    consent_records {
        uuid id PK
        uuid tenant_id FK
        uuid lead_id FK "nullable: NULL on the grant a lead is created from"
        uuid revokes_consent_record_id FK "nullable, set only when action = revoked"
        uuid conversation_id "soft reference, no FK"
        uuid message_id "soft reference, no FK"
        text purpose "lead_capture, meeting_booking, marketing"
        text action "granted, revoked"
        text consent_text_version
        text consent_text_hash
        text channel "chat, voice"
        timestamptz recorded_at
    }
    meeting_requests {
        uuid id PK
        uuid tenant_id FK
        uuid lead_id FK
        uuid consent_record_id FK
        text status "requested, scheduled, declined, cancelled, expired"
        timestamptz window_start
        timestamptz window_end
        timestamptz created_at
    }
    meetings {
        uuid id PK
        uuid tenant_id FK
        uuid meeting_request_id FK "UK"
        uuid representative_id FK
        timestamptz starts_at
        timestamptz ends_at
        text status "scheduled, confirmed, completed, cancelled, no_show"
        text provider
        text external_event_id
    }
    sales_representatives {
        uuid id PK
        uuid tenant_id FK
        uuid membership_id FK "nullable, UK"
        text display_name
        bytea email_ciphertext
        text timezone
        text status "active, away, inactive"
    }
    representative_availability {
        uuid id PK
        uuid tenant_id FK
        uuid representative_id FK
        smallint day_of_week "0 to 6"
        time start_time
        time end_time
        timestamptz valid_from
        timestamptz valid_to
    }
    handoff_events {
        bigint id PK
        uuid tenant_id FK
        uuid conversation_id FK
        uuid representative_id FK "nullable"
        text event_type "requested, assigned, accepted, declined, completed, timed_out"
        text reason
        timestamptz created_at
    }
```

- Owner decision: a lead is never created without explicit consent. The backend first writes a consent_records row (purpose = lead_capture, action = granted, consent text version and hash, channel, conversation) from the customer's own confirmed answer, never from model output. Only then is the lead inserted, in the same transaction, with consent_record_id pointing to that row. There is no pending_consent lead state.
- The database enforces it: leads.consent_record_id is NOT NULL, and the composite foreign key (tenant_id, consent_record_id, consent_purpose, consent_action) references a unique key on consent_records (tenant_id, id, purpose, action), where consent_purpose and consent_action are generated columns fixed to 'lead_capture' and 'granted'. A lead therefore cannot point to another tenant's consent, a revocation, or a consent for another purpose.
- Consent rows stay append-only, so the grant that created a lead has lead_id = NULL. Later grants for the same lead (meeting_booking, marketing) carry lead_id.
- A meeting request must reference a granted consent record. The backend verifies this from the persisted record, never from model output.
- Revoking consent adds a new row (action = revoked, revokes_consent_record_id = the grant). Current consent is the grant without a matching revocation. Revoking lead_capture consent triggers lead anonymization.

## 8. ERD 6: AI traces, governance and reliability

```mermaid
erDiagram
    conversations ||--o{ agent_runs : triggers
    messages |o--o{ agent_runs : started_by
    prompt_versions ||--o{ agent_runs : uses
    agent_runs ||--o{ tool_invocations : invokes
    agent_runs ||--o{ retrieval_results : retrieves
    document_chunks ||--o{ retrieval_results : returned_as
    idempotency_keys |o--o{ tool_invocations : guards
    tenants ||--o{ audit_events : audits
    tenants ||--o{ outbox_events : emits
    tenants ||--o{ idempotency_keys : scopes
    tenants |o--o{ webhook_events : receives
    tenants |o--o{ evaluation_runs : evaluates
    conversations ||--o{ feedback : collects
    messages |o--o{ feedback : rates

    agent_runs {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        uuid trigger_message_id FK
        uuid prompt_version_id FK
        text workflow
        text status "running, completed, failed, timed_out, escalated"
        text model
        int input_tokens
        int output_tokens
        int latency_ms
        text error_code
        timestamptz started_at
        timestamptz finished_at
        timestamptz expires_at "30 days default"
    }
    tool_invocations {
        uuid id PK
        uuid tenant_id FK
        uuid agent_run_id FK
        text tool_name
        jsonb arguments_redacted
        text authorization_decision "allowed, denied"
        text denial_reason
        text outcome
        uuid idempotency_key_id FK "nullable"
        timestamptz created_at
        timestamptz expires_at
    }
    retrieval_results {
        uuid id PK
        uuid tenant_id FK
        uuid agent_run_id FK
        uuid chunk_id FK
        int rank
        real dense_score
        real lexical_score
        real rrf_score
        real rerank_score
        bool used_in_answer
        timestamptz expires_at
    }
    prompt_versions {
        uuid id PK
        text name "UK with version"
        int version
        text content_hash
        text template
        timestamptz created_at
    }
    audit_events {
        bigint id PK
        timestamptz created_at PK "partition key"
        uuid tenant_id FK
        text actor_type "user, widget, system, ai"
        uuid actor_user_id
        text action
        text resource_type
        text resource_id
        text outcome
        text request_id
        text ip_hash
        jsonb detail
    }
    outbox_events {
        bigint id PK
        uuid tenant_id FK
        text aggregate_type
        uuid aggregate_id
        text event_type
        jsonb payload
        text status "pending, published, failed"
        int attempts
        timestamptz available_at
        timestamptz published_at
        timestamptz created_at
    }
    idempotency_keys {
        uuid id PK
        uuid tenant_id FK
        text scope "for example meeting.create"
        text key "UK with tenant and scope"
        text request_hash
        int response_status
        jsonb response_body
        timestamptz locked_until
        timestamptz created_at
        timestamptz expires_at
    }
    webhook_events {
        uuid id PK
        uuid tenant_id FK "nullable until resolved"
        text provider "UK with external_event_id"
        text external_event_id
        text event_type
        bool signature_verified
        jsonb payload
        text status "received, processed, failed, ignored"
        timestamptz received_at
        timestamptz processed_at
        timestamptz expires_at
    }
    feedback {
        uuid id PK
        uuid tenant_id FK
        uuid conversation_id FK
        uuid message_id FK "nullable"
        smallint rating
        text comment
        timestamptz created_at
    }
    evaluation_runs {
        uuid id PK
        uuid tenant_id FK "null means platform suite"
        text suite
        text dataset_version
        text status
        jsonb metrics
        timestamptz started_at
        timestamptz finished_at
    }
```

- The LLM proposes, the backend authorizes. Every proposed tool call is recorded with the authorization decision, including denials.
- Outbox: a business change and its event are written in one transaction. A worker publishes pending events with FOR UPDATE SKIP LOCKED, so no change is lost and none is processed twice by two workers.
- Idempotency: the same key with the same request hash returns the stored response. The same key with a different hash is rejected.
- Webhooks: the unique (provider, external_event_id) rejects replays, and signatures are verified before processing.

## 9. Important constraints

| Table | Constraint | Purpose |
|---|---|---|
| every tenant table | UNIQUE (tenant_id, id) | target for composite foreign keys |
| users | UNIQUE (issuer, subject) | identity is issuer plus sub, never sub alone |
| memberships | UNIQUE (tenant_id, user_id) | one membership per user per tenant |
| memberships | constraint trigger: role.tenant_id is null or equals membership.tenant_id | composite FK is impossible with a nullable tenant_id |
| roles | unique (coalesce(tenant_id, zero uuid), name) | unique names for system and tenant roles |
| tenant_domains | UNIQUE (domain) | a domain maps to exactly one tenant |
| products | UNIQUE (tenant_id, sku) | no duplicate SKUs per tenant |
| services | UNIQUE (tenant_id, name) | no duplicate service names per tenant (as built, 0015) |
| product_prices | CHECK num_nonnulls(product_id, service_id) = 1; CHECK amount >= 0; EXCLUDE USING gist on (tenant_id, item, tstzrange(valid_from, valid_to)) | one item per row, no overlapping prices |
| business_hours | UNIQUE (tenant_id, day_of_week); CHECK day_of_week BETWEEN 0 AND 6; CHECK closes_at > opens_at unless is_closed | valid schedule, one row per weekday (as built, 0015) |
| document_versions | UNIQUE (tenant_id, document_id, version_no); partial UNIQUE (tenant_id, document_id) WHERE status = 'active' | one active version per document |
| document_chunks | UNIQUE (tenant_id, document_version_id, chunk_index) | stable chunk order |
| chunk_embeddings | PK (chunk_id, embedding_model_id); CHECK dimension = 1024; FK (embedding_model_id, dimension) to embedding_models (id, dimension) | embeddings of different models or dimensions cannot be mixed |
| messages | UNIQUE (tenant_id, conversation_id, seq); CHECK seq > 0; partial UNIQUE (tenant_id, conversation_id, client_message_id) WHERE client_message_id IS NOT NULL | ordering and duplicate-send protection |
| widget_sessions | UNIQUE (jti); CHECK expires_at > issued_at | token lookup and revocation |
| voice_session_events | UNIQUE (tenant_id, voice_session_id, seq) | ordered event log |
| consent_records | append-only; CHECK action IN ('granted','revoked') | immutable consent trail |
| meetings | UNIQUE (tenant_id, meeting_request_id); EXCLUDE USING gist on (tenant_id, representative_id, tstzrange(starts_at, ends_at)) WHERE status IN ('scheduled','confirmed') | no double booking, one meeting per request |
| idempotency_keys | UNIQUE (tenant_id, scope, key) | duplicate action protection |
| webhook_events | UNIQUE (provider, external_event_id) | replay protection |
| outbox_events | partial index (available_at) WHERE status = 'pending' | fast polling |

Exclusion constraints need the btree_gist extension.

## 10. Composite tenant-aware foreign keys

```sql
ALTER TABLE conversations ADD CONSTRAINT conversations_tenant_id_id_key UNIQUE (tenant_id, id);

ALTER TABLE messages
  ADD CONSTRAINT messages_conversation_fk
  FOREIGN KEY (tenant_id, conversation_id)
  REFERENCES conversations (tenant_id, id) ON DELETE CASCADE;

-- keep the lead when its conversation is purged (PostgreSQL 15 or newer)
ALTER TABLE leads
  ADD CONSTRAINT leads_conversation_fk
  FOREIGN KEY (tenant_id, origin_conversation_id)
  REFERENCES conversations (tenant_id, id) ON DELETE SET NULL (origin_conversation_id);
```

A message can never point to a conversation of another tenant, even if application code is wrong.

## 11. Row-Level Security and roles

```sql
ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON messages
  USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)
  WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid);
```

- The tenant context is set with set_config('app.tenant_id', value, true) at the start of each transaction, so it never leaks across pooled connections. If it is missing, no rows match (fail closed).
- app_owner runs migrations only (as built: section 27). app_runtime is not the owner, not a superuser and has no BYPASSRLS. app_maintenance is used for cross-tenant jobs and every run is audited.
- Tables where tenant_id is nullable (evaluation_runs, webhook_events before resolution) expose rows with a null tenant only to platform roles. Exception: system roles in `roles` are readable, not writable, by app_runtime (section 23).

## 12. Append-only tables

audit_events, consent_records and lead_events are append-only:

```sql
REVOKE UPDATE, DELETE, TRUNCATE ON audit_events, consent_records, lead_events FROM app_runtime;

CREATE FUNCTION forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;

CREATE TRIGGER consent_records_immutable
  BEFORE UPDATE OR DELETE ON consent_records
  FOR EACH ROW EXECUTE FUNCTION forbid_mutation();
```

- Design: audit_events is partitioned by month and expired partitions are dropped by app_maintenance. As built (section 29): no partitions yet; app_maintenance deletes expired rows under the table's own trigger.
- Because of partitioning, the primary key of audit_events includes created_at.
- consent_records has no automatic purge. A tenant offboarding purge is a separate, audited maintenance procedure to be designed in Phase 1, after the legal retention question below is answered.

## 13. Message sequence

```sql
UPDATE conversations SET last_seq = last_seq + 1
 WHERE tenant_id = $1 AND id = $2 RETURNING last_seq;
-- same transaction:
INSERT INTO messages (tenant_id, conversation_id, seq, ...) VALUES ($1, $2, <last_seq>, ...);
```

The row lock on the conversation serializes concurrent writers. UNIQUE (tenant_id, conversation_id, seq) is the backstop.

## 14. Retention

| Data | Default | Mechanism |
|---|---|---|
| Raw voice recordings | Disabled. A feature and table are deferred until approved | tenant_settings.voice_recording_enabled = false |
| Conversations, messages, summaries, citations, feedback | 180 days, per tenant | purge by conversations.expires_at |
| Widget sessions | 30 days | purge after expiry or revocation |
| AI traces (agent_runs, tool_invocations, retrieval_results) | 30 days | expires_at |
| Voice session events | 30 days | expires_at |
| Audit events | 365 days | monthly partition drop |
| Leads | 365 days, per tenant | anonymize PII after expiry, keep non-PII stats |
| Consent records | immutable, no auto-purge | legal retention still to be confirmed (open item) |
| Outbox (published), idempotency keys, webhook events | 7 days, 24 hours, 30 days | expires_at |
| Superseded document versions | kept while cited | purge when no citation remains |

Validation: voice event retention must not exceed message retention.

## 15. PII encryption

- Fields: leads (name, email, phone), users.email, sales_representatives.email.
- AES-256-GCM, random 96-bit nonce per value. The authenticated data binds tenant_id, table, column and row id, so a ciphertext copied to another row fails to decrypt.
- Stored value: nonce, ciphertext and tag. A key_id column supports rotation.
- Envelope encryption: data keys are wrapped by a managed KMS in production. Keys never live in the database or Git. Local development uses a separate dev-only key supplied outside the repository.
- Blind index: HMAC-SHA-256 of the normalized value (lowercase email, E.164 phone) with a separate key per tenant. It supports equality search only. Per-tenant keys mean the same email in two tenants gives different indexes.
- Owner decision: sensitive message content is field-encrypted with the same AES-256-GCM envelope scheme (authenticated data binds tenant_id, conversation_id and message id). Keys live outside PostgreSQL and never in Git. The key provider is an interface: a local dev key file outside the repository now, AWS KMS when deployed.
- Trade-off: encrypted message content cannot be searched or indexed in PostgreSQL. Search and analytics over conversations must use non-sensitive derived fields (for example intent labels or summaries without PII).

## 16. Embeddings

- Candidate model: BGE-M3, 1024 dimensions.
- embedding_models records name, version and dimension. chunk_embeddings ties each vector to its model, and the composite foreign key plus CHECK stop incompatible dimensions.
- A model with a different dimension gets its own table, for example chunk_embeddings_768, never a mixed column.
- Re-embedding with a new model runs in the background. The old embeddings stay active until the new set passes retrieval evaluation.
- Before production: measure retrieval quality (Recall@K, Hit@K), latency, RAM and CPU on representative data.

## 17. Index plan

| Table | Index | Note |
|---|---|---|
| all tenant tables | tenant_id as the first column | tenant-scoped scans |
| conversations | (tenant_id, last_activity_at DESC) | dashboard list |
| messages | unique (tenant_id, conversation_id, seq) | history reads |
| widget_sessions | unique (jti); (tenant_id, expires_at) | auth lookup and purge |
| leads | (tenant_id, email_blind_index), (tenant_id, phone_blind_index) | duplicate detection |
| document_chunks | GIN (fts); (tenant_id, document_version_id) | lexical search |
| chunk_embeddings | HNSW (embedding vector_cosine_ops) | see benchmark note |
| audit_events | (tenant_id, created_at DESC) per partition | audit viewer |
| outbox_events | partial (available_at) WHERE status = 'pending' | worker polling |

Benchmark note: vector and full-text indexes combined with tenant and active-version filters can lose recall or speed. Measure first, then consider partial indexes or partitioning. These are not measured yet.

## 18. Cross-tenant security tests

1. As tenant A, SELECT, UPDATE and DELETE on every tenant table never touch tenant B rows.
2. With no tenant context set, every query returns zero rows.
3. Inserting a child row with another tenant's parent fails (composite FK).
4. Tenant context does not leak between two requests on the same pooled connection.
5. app_runtime is not the owner, not a superuser and has no BYPASSRLS.
6. app_runtime cannot UPDATE or DELETE audit_events, consent_records or lead_events.
7. Retrieval, structured business data queries, FAQs and message citations never return another tenant's rows.
8. The same email in two tenants produces different blind indexes. A blind index lookup does not cross tenants.
9. Outbox, idempotency keys and webhook events are tenant-isolated, and a replayed webhook is rejected.
10. A widget token for tenant A cannot read or write tenant B data.
11. Overlapping meetings for one representative are rejected, and two concurrent bookings cannot both succeed.
12. Schema lint: a catalog query proves that every table with tenant_id has RLS enabled, forced, and at least one policy.

## 19. Open items

- Legal retention period and erasure handling for consent records (needs legal review, not decided here).
- Which message fields count as "sensitive" for field encryption (proposal: the full text of customer messages and transcripts).
- Embedding resource usage (CPU, RAM) for BGE-M3 is unmeasured.
- STT, TTS and embedding provider choices (after benchmarks).

Resolved by the owner on 2026-12-22: lead retention (365 days), consent foreign key direction, message encryption, retention defaults, Groq as the initial LLM.

## 20. Audit events as built (migration 0005)

The first version of `audit_events` is a simple table without partitions.

- Why: the expected audit volume is small, and a plain table is easier to understand and test. The 365-day retention requirement is unchanged.
- Later: monthly partitioning can be added if data volume or retention operations justify it. Old months would then be removed by dropping a partition instead of deleting rows.
- `tenant_id` is a soft reference with no foreign key, so audit history outlives the tenant. Row-Level Security still applies to the column.
- `app_runtime` can only INSERT. It cannot SELECT, UPDATE, DELETE or TRUNCATE. A trigger also blocks UPDATE, DELETE and TRUNCATE for the owner role.
- `actor_type` also allows `platform_admin`, used while the temporary admin token exists.
- Only successful `POST /tenants` calls are audited so far. Denied and failed calls need a platform-level audit path and are not built yet.
- The 365-day purge is built in migration 0014 (section 29). The trigger still blocks every delete except the purge's own.

## 21. Row-Level Security on tenants as built (migration 0006)

Migration 0010 replaced the platform admin flag described here, see section 25.

- `tenants` has RLS enabled and forced.
- Policy `tenant_isolation` (SELECT only): a tenant context sees only its own tenant row. A tenant context cannot insert tenants.
- Policy `platform_admin_access` (all commands): rows are visible and writable only when `app.platform_admin` is `on` for the transaction. `POST /tenants` and `GET /tenants/{slug}` set it with `set_platform_admin`.
- With neither setting, the runtime role sees no tenant rows. Any other flag value (for example `yes`) grants nothing.
- Limit: the runtime role can set `app.platform_admin` itself. This protects against forgotten filters in application code. It does not protect against SQL injection or a compromised API process. Plan: replace it with a Keycloak-based platform role or a separate database role.

## 22. Identity tables as built (migration 0007)

- `users`, `roles`, `permissions`, `role_permissions`, `memberships` exist. Email columns on `users` are nullable and unused until field encryption exists. No plaintext email is stored.
- `roles`, `memberships` and `role_permissions` have forced RLS. A tenant sees only its own rows. Migration 0008 also made system roles (null tenant) readable, see section 23.
- `app_runtime` has SELECT only on `roles`, `memberships`, `permissions` and `role_permissions`, and in 0007 no privilege on `users` (section 23 adds three columns). Write grants will come with the APIs that need them.
- A trigger refuses a membership whose role belongs to another tenant, and another trigger keeps `roles.tenant_id` unchangeable.
- Seeded permission codes (an initial list, granted to system roles in section 24): `tenant.read`, `tenant_settings.read`, `tenant_settings.update`, `members.read`, `members.manage`, `leads.read`.

## 23. System role reads and user lookup as built (migration 0008)

- Decision (owner, 2026-12-29): `app_runtime` may read common system roles and their permissions, never change them.
- Policy `system_roles_read` (SELECT only) on `roles` shows null-tenant rows when a tenant context is set. Without a context nothing is visible. The matching policy on `role_permissions` follows the visible roles.
- `tenant_isolation` on `role_permissions` was narrowed to the tenant's own roles. The old expression followed role visibility and would have allowed writes to system roles once they became readable.
- `app_runtime` can SELECT `id`, `issuer` and `subject` on `users`. The email columns stay unreadable.
- System roles were seeded later, see section 24.

## 24. System roles as built (migration 0009)

| Role | Permissions |
|---|---|
| owner | all six seeded permissions |
| admin | all except `members.manage` |
| agent | `tenant.read`, `leads.read` |

- Approved by the owner on 2026-12-29. No existing user or membership is changed.
- `members.manage` is owner-only, so an admin cannot promote anyone. The member API (not built) must check it before every role change. Today `app_runtime` cannot write memberships at all.
- An existing system role with the same name is reused only if it ends up with exactly these permissions. Otherwise the migration stops and changes nothing.
- Rollback removes the three roles. It is refused while any membership uses one of them.

## 25. Platform role as built (migration 0010)

- Decision (owner, 2026-12-29): same API, separate PostgreSQL login for the platform admin endpoints.
- `app_platform` can SELECT `id`, `slug`, `name`, `status` and INSERT `slug`, `name` on `tenants`, and INSERT into `audit_events`. It has no other table rights and no BYPASSRLS.
- Policies `platform_read` and `platform_create` on `tenants` apply only to `app_platform`. The policy that trusted the `app.platform_admin` setting is gone, so that setting no longer grants anything.
- `app_runtime` lost INSERT on `tenants`. It still reads its own tenant row through `tenant_isolation`.
- `app_platform` chooses the tenant ID for its audit rows, because the policy on `audit_events` follows the `app.tenant_id` setting.
- The migration creates the role without a password. `app.database.provision` sets it, or removes it when `APP_PLATFORM_PASSWORD` is empty.
- Limit: the API process holds both passwords. This stops SQL injection in normal endpoints, not a full takeover of the process.

## 26. Security events as built (migration 0011)

- Decision (owner, 2026-12-29): store authenticated 403 denials only. 401 failures stay in the application logs, because anyone can cause them without logging in. Rate limiting now exists (P2-11); storing them is a separate task.
- Columns: `id`, `created_at`, `user_id`, `target_tenant_id`, `permission`, `request_id`. No token, issuer, subject or other personal data.
- `user_id` is null when the token is valid but no row in `users` matches it.
- `target_tenant_id` is what the client asked for. The tenant may not exist, so there is no foreign key. It is a separate table so that an outsider cannot add rows to another tenant's `audit_events`.
- `request_id` can come from the client's `X-Request-ID` header. It is not unique and is not proof of anything by itself.
- `app_runtime` can INSERT four columns and nothing else. It cannot set `id` or `created_at`. `app_platform` has no access. Triggers block UPDATE, DELETE and TRUNCATE for the owner role too.
- RLS is forced. The only policy is for INSERT and requires `target_tenant_id` to match the transaction's tenant setting.
- If the insert fails, the request is still answered with the same 403 and an error is logged. The event is lost in that case.
- No API or role for reading events exists yet, and no retention purge is built.

## 27. Schema owner as built (migration 0012)

| | app_user | app_owner | app_maintenance |
|---|---|---|---|
| Login | yes | yes | only while `APP_MAINTENANCE_PASSWORD` is set (0014, section 29) |
| Superuser, BYPASSRLS, CREATEROLE, CREATEDB, REPLICATION | yes | no | no |
| Owns | the database, plus objects nobody moved | 10 tables, 2 sequences, 20 indexes, 4 functions | nothing |
| Schema `public` | all | USAGE, CREATE | nothing beyond PUBLIC (USAGE); table grants from 0014 |

- `app_user` is the bootstrap superuser. PostgreSQL 16 does not let it lose that attribute, so it stays, and only `db-bootstrap` uses it.
- 0001 to 0012 run as superuser: they create roles, and 0009 writes rows that forced RLS would refuse for `app_owner`. Everything later runs as `app_owner`.
- 0012 moves a fixed list of objects by name. Rows, grants, policies, triggers and constraints stay the same; only owner and grantor change.
- Roles belong to the whole server. 0012 creates them if missing and stops if existing ones have other flags, memberships or rights.

### Who may run what

Before any step runs, the guard works out the whole path. Revisions up to 0012 need a superuser. Later ones need both the login and the current role to be `app_owner`, so `SET ROLE` is not enough. The guard wraps a private Alembic attribute; if Alembic changes it, migrations stop with an error. SQL made with `--sql` carries its own check. Nothing can stop a superuser who runs SQL by hand.

### Rules for migrations from 0013 on

1. Migrations run with `row_security = off`. A statement that RLS would filter fails, instead of changing zero rows.
2. To change rows in a forced-RLS table: `NO FORCE ROW LEVEL SECURITY`, change, `FORCE ROW LEVEL SECURITY`, in one migration.
3. Put foreign keys to forced-RLS tables in `CREATE TABLE`. Adding one later to an existing table needs rule 2 on the referenced table, and on its own table if that is forced too.
4. Give every grant explicitly. New tables and functions give nobody access. Do not add default privileges for tables.
5. Use identity columns, not `serial`, which would need an extra sequence grant.
6. New roles and extensions belong to `db-bootstrap`, not to migrations.
7. Do not keep a superuser-run script that writes to application tables.

### Why the fingerprint exists

A trigger runs with the rights of whoever changes the row. If `app_owner` stored a trigger and a superuser then wrote to that table, the trigger would run as superuser. Alembic writes to `alembic_version`, so a rollback as superuser would be enough.

`app/database/fingerprint.py` lists, from the catalogs only and with `search_path = pg_catalog`, everything not owned by a superuser: relations, columns, defaults, constraints, indexes with expressions, triggers, rules and views, policies, functions, operators, casts, transforms, types, inheritance, grants, default privileges, schemas, languages, extensions and event triggers. Since 0015 the operator, type and extension lists also skip superuser-owned entries, so an extension installed by `db-bootstrap` (`btree_gist`) does not change the fingerprint; `app_owner` has no CREATE on the database and cannot install extensions, so nothing it could plant is hidden by that. A second list takes every owned object of any kind from `pg_shdepend`, so an object type nobody thought of still shows up. The result must equal `fingerprint_0012.txt` before Alembic does anything as superuser.

Not included: planner statistics settings on columns, which hold numbers and no code, and rows in tables. A PostgreSQL version that prints definitions differently makes the check fail, which blocks the rollback rather than allowing it.

## 28. Tenant settings and tenant management as built (migration 0013)

- Every tenant has exactly one settings row. `POST /tenants` writes tenant, settings and audit event in one transaction. 0013 added default rows for older tenants and changed no existing row. The database itself does not force a new tenant to have settings; SQL run by hand can still skip it.
- All five retention columns must be greater than zero.
- `app_platform` can also INSERT `tenant_id` on `tenant_settings`, so every other value is the default, and UPDATE `status` on `tenants`. Policy `platform_change_status` allows only `active` and `suspended` and hides deleted tenants from updates.
- `app_runtime` lost INSERT on `tenant_settings` and can UPDATE only the columns the API changes.
- Closed settings: a tenant administrator who could shorten `retention_audit_days` could have the record of their own actions removed early; the purge (0014) also never goes below 365 days. `voice_recording_enabled` waits for approval (section 14).
- Marking a tenant as deleted has no endpoint. Offboarding needs its own design.
- Going back to 0012 keeps the added rows.

## 29. Audit purge as built (migration 0014)

Decisions (owner, 2026-12-29): hard minimum 365 days, `retention_audit_days` can only lengthen it; `security_events` is kept for now; orphan rows (no tenant row) are left alone; a manual one-off Compose job, no scheduler; the purge record stays in PostgreSQL plus JSON logs.

- `forbid_audit_mutation()` now lets a DELETE through only when all three hold: `current_user` is `app_maintenance`, the transaction set `app.audit_purge = on`, and the row is older than `greatest(retention_audit_days, 365)` days for its tenant. The function reads `tenant_settings` as the caller (no SECURITY DEFINER), so without `app.tenant_id` RLS returns no settings row and the delete is refused. UPDATE and TRUNCATE stay blocked for everyone, the superuser included.
- `app_maintenance` rights: SELECT `id`, `status` on `tenants`; SELECT `tenant_id`, `retention_audit_days` on `tenant_settings`; SELECT `id`, `tenant_id`, `created_at` and DELETE on `audit_events`; INSERT of the same nine columns `app_runtime` may insert. Policy `maintenance_reads_tenants` lets it list tenants; on the other two tables `tenant_isolation` applies, so it works one tenant per transaction. It owns nothing and has no memberships; `db-bootstrap` checks that.
- Login: 0012 created the role NOLOGIN. `db-bootstrap` sets LOGIN with `APP_MAINTENANCE_PASSWORD`, or NOLOGIN and no password when the variable is empty. Only `db-bootstrap` and `audit-purge` receive the variable.
- The job (`app/database/purge_audit.py`): per tenant one transaction with `lock_timeout 5s` and `statement_timeout 60s`, deletes in batches of 5000 by `id`, then inserts the purge record with `request_id` = run id. A tenant without a settings row is skipped. Dry run is the default. Failures write a `failure` record in a new transaction with the error type only.
- The purge record is younger than the floor, so the same run and later runs cannot delete it until it expires itself.
- Downgrade revokes everything, drops the policy and restores the 0005 function body, so `alembic downgrade 0012` gives the 0012 fingerprint exactly.
- Limit: roles are server-wide and 0012 checks that `app_maintenance` has no login and no rights anywhere. Once 0014 is applied in one database, 0012 cannot run on another database of the same server until the role is made NOLOGIN and its grants revoked. Tests park the role under another name while they build a second database.
- Not built: retention for `security_events`, a scheduler, a copy of the purge record outside the database, partitioning.

## 30. Business data as built (migration 0015, P3-1 PR A)

Owner decisions (2026-12-29): overlap of prices is stopped by the database (`btree_gist` plus an exclusion constraint); the profile currency is required with no default; contact email and phone are plain text; business hours are one row per weekday; the four permissions ship in 0015; product variants are deferred; one item may have prices in several currencies.

Tables: `business_profiles` (PK `tenant_id`, FK to `tenants` ON DELETE CASCADE), `products`, `services`, `product_prices`, `business_hours`. Every tenant-owned table has `UNIQUE (tenant_id, id)`, forced RLS and the `tenant_isolation` policy for all roles. Composite foreign keys `(tenant_id, product_id)` and `(tenant_id, service_id)` reference the parent's `(tenant_id, id)`, ON DELETE RESTRICT.

- `business_profiles.timezone` must be in `pg_timezone_names` (trigger `business_profiles_timezone`, function `check_business_timezone()` owned by `app_owner`, error reported with constraint name `business_profiles_timezone_check`); `currency` and `product_prices.currency` match `^[A-Z]{3}$`.
- `product_prices`: exactly one of `product_id`, `service_id`; `amount numeric(12,2) >= 0`; `price_type` list or discount; `valid_to IS NULL OR valid_to > valid_from`; `EXCLUDE USING gist (tenant_id, coalesce(product_id, service_id), price_type, tstzrange(valid_from, valid_to, '[)'))` named `product_prices_no_overlap`. A discount may overlap a list price; a second currency for the same item and period may not. Prices are history: `app_runtime` may update only `valid_to` and `updated_at`.
- `business_hours`: `day_of_week` 0 (Monday) to 6; a closed day has no times, an open day has both and `closes_at > opens_at`; `UNIQUE (tenant_id, day_of_week)`.
- Statuses: products and services `draft`, `active`, `archived`; product availability `in_stock`, `limited`, `out_of_stock`, `discontinued`; `stock_quantity >= 0`.
- Indexes: `(tenant_id, status)` on products and services; `(tenant_id, product_id, valid_from)` and `(tenant_id, service_id, valid_from)` on prices; the unique and exclusion constraints.
- Grants: `app_runtime` SELECT and INSERT on all five, UPDATE on listed columns only (never `id`, `tenant_id`, `created_at`; on prices only `valid_to`, `updated_at`). No DELETE or TRUNCATE for anyone but the owner. `app_platform` and `app_maintenance`: nothing.
- Permissions: `business.read`, `catalog.manage`, `business_hours.manage`, `business_profile.manage`; owner and admin hold all four, agent holds `business.read`. The seed lifts FORCE on `roles` and `role_permissions` while it runs (rule 1 of section 27) and refuses a system role that already holds anything else.
- `btree_gist` is created by `db-bootstrap` (`install_extensions`), never by a migration; 0015 checks `pg_extension` first and stops with "run db-bootstrap first". The fingerprint ignores superuser-owned extensions, operators and types (section 27).
- Downgrade removes the four permissions and their role rows, drops the five tables (with their rows: backup first) and the trigger function, and gives exactly 0014, then 0012.
- The APIs and the read model are built (P3-1 PR B to D, see README). Not built yet: FAQs, availability feeds, variants, holidays, retention for business data, and a separate read-only database role for an out-of-process agent.

## 31. Conversations, leads and encryption as built (migration 0016, P4 R3)

Eight tenant-scoped tables for the Sales Brain: `conversations`, `messages`, `conversation_summaries`, `consent_records`, `idempotency_keys`, `leads`, `lead_events`, `handoff_events`. Every one: `ENABLE` + `FORCE ROW LEVEL SECURITY`, policy `tenant_isolation` (the section 11 expression), `UNIQUE (tenant_id, id)`, owned by `app_owner`, and `tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT`. The RESTRICT is a deliberate deviation from 0015's CASCADE (owner decision S7): a tenant with conversations or leads cannot be hard-deleted, so a cascade can never bypass the append-only triggers; tenant offboarding stays a separate, explicit procedure.

- **Consent to lead (one-directional).** There is no `consent_records.lead_id`; the link is `leads.consent_record_id`. `leads` carries generated columns `consent_purpose = 'lead_capture'` and `consent_action = 'granted'` and a five-column FK `(tenant_id, consent_record_id, origin_conversation_id, consent_purpose, consent_action)` to a UNIQUE key on `consent_records (tenant_id, id, conversation_id, purpose, action)`. A lead therefore cannot point at another tenant's consent, a revocation, a different conversation's consent, or any non-granted row. `origin_conversation_id` is NOT NULL so the FK is always enforced (a NULL FK column would skip the check). `UNIQUE (tenant_id, origin_conversation_id)` and `UNIQUE (tenant_id, consent_record_id)` give one lead per conversation and per grant.
- **Consent revocation race.** A revocation is a new `consent_records` row (`action='revoked'`, `revokes_consent_record_id` the grant, one revocation per grant). A `BEFORE INSERT` trigger on `leads` refuses a lead whose grant already has a revocation. Lead creation and revocation both lock the grant row `FOR UPDATE`, so the two orderings are serialized: either the lead is created and then anonymized, or the revocation lands first and the lead insert is refused. Consent rows are immutable (no door).
- **Append-only with maintenance purge doors (S8).** `messages`, `conversation_summaries`, `consent_records`, `lead_events` reject UPDATE/TRUNCATE. DELETE is refused for everyone except, for conversation content and `lead_events`, `app_maintenance` through a transaction-local door: `current_user = 'app_maintenance'`, `app.conversation_purge = 'on'` (or `app.lead_purge`), and the parent conversation's `last_activity_at` older than `app.conversation_purge_cutoff` (or the lead anonymized over 365 days). `consent_records` has no door. The doors ship in 0016; the retention job is a later milestone (R6).
- **Write-once PII.** `leads` holds `name/email/phone` ciphertext, per-tenant `email/phone` blind indexes, `key_id` and `blind_index_key_id`. A `BEFORE UPDATE` trigger lets each PII/key column stay the same or go non-NULL → NULL (erasure), never be overwritten. A CHECK pins the two states: live (keys present, email or phone present, blind index matches its ciphertext) or anonymized (all NULL, `status='anonymized'`, `anonymized_at` set).
- **Idempotency and leases.** `conversations` has `turn_lease_id`/`turn_lease_until`; `idempotency_keys` has `lease_id`/`lease_until`/`attempt` (1..3), `request_hmac`+`request_hmac_key_id`, `customer_seq`/`assistant_seq`. `messages.client_message_id` (customer rows) has a partial unique index, and `messages.responds_to_seq` links an assistant reply to its customer turn for replay. These support the three-phase turn and crash recovery designed in the P4 docs; the runtime engine is a later milestone.
- **Encryption.** AES-256-GCM, 96-bit nonce, AAD binding `tenant|table|column|row`; blind index and request HMAC are per-tenant HKDF of a separate `index_root`. Keys live outside the database and Git in a key file; `app/crypto` holds the provider, field helpers and `check_keys`. Nothing in PostgreSQL ever holds a key.
- **Grants.** `app_runtime`: SELECT, INSERT on all eight; column-scoped UPDATE on `conversations`, `idempotency_keys`, `leads`, `handoff_events`; never DELETE or TRUNCATE. `app_maintenance`: the purge DELETEs plus the column-scoped SELECT/UPDATE the purge and anonymize jobs need, and `SELECT (retention_messages_days)` on `tenant_settings`. `app_platform`: nothing.
- **Permissions.** `sales_brain.chat`, `conversations.read`, `conversations.read_all`, `leads.capture`, `leads.manage` (owner 5, admin 5, agent 3 → `sales_brain.chat`, `conversations.read`, `leads.capture`). The seed lifts FORCE on `roles`/`role_permissions` while it runs and refuses a system role that already holds anything unexpected. Downgrade removes exactly these 5 permissions and 13 role rows (`owner_rollback_smoke` asserts `9:22` cumulatively with 0015's `4:9`), drops the eight tables in dependency order and the trigger functions, and gives exactly 0015, then 0012.
- Not built in R3: the Sales Brain runtime (state machine, tools, Groq), the conversation/lead APIs, and the retention/anonymize jobs. The schema and the encryption foundation support them.
