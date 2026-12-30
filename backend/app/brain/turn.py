"""Turn ka engine: teen phase, lease aur idempotency ke saath (design H, B3, B4).

Tx A  lease claim → idempotency (replay/409/takeover) → customer message → window
Phase B  koi DB connection nahi: LLM + tools (planning.py)
Tx C  lease abhi bhi hamari? → assistant message → stage/status → idempotency done

Ek turn ya poora likha jata hai ya kuch nahi (Tx C ek transaction). Phase B ke beech
crash ho to lease expire hoti hai aur wahi `client_message_id` dobara bhejne par
takeover hota hai (customer message dobara nahi likhta); teen koshish ke baad fixed
handoff jawab. Pending effects (handoff/consent/lead) usi Tx C me lagu hote hain
(effects.py); consent ka faisla sirf deterministic matcher karta hai (LLM nahi).

Logs/audit me kabhi message ka text nahi: sirf seq, stage, intent aur ginti.
"""

import json
import logging
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

from app.brain import consent as consent_rules
from app.brain import consent_flow, stages
from app.brain import repository as repo
from app.brain.consent_flow import PERM_CAPTURE, ConsentContext
from app.brain.conversations import (
    SessionFactory,
    message_row_key,
    tenant_tx,
)
from app.brain.effects import HANDOFF_REASON as effects_handoff_reason
from app.brain.effects import apply_effects, audit_denied
from app.brain.errors import (
    ConversationClosed,
    ConversationNotFound,
    DuplicateUnresolved,
    IdempotencyMismatch,
    InvalidInput,
    InvalidTransition,
    Superseded,
    TurnInProgress,
)
from app.brain.lifecycle import (
    PERM_CHAT,
    Actor,
    require_owner_or_reader,
    require_permission,
    require_transition,
)
from app.brain.llm import LlmMessage, LlmProvider
from app.brain.planning import PlanResult, handoff_result, run_planning
from app.brain.redaction import (
    CONTACT_PLACEHOLDER,
    PII_SEQ_KEY,
    find_names,
    redact_history,
)
from app.brain.stages import Stage, Status
from app.brain.state import ConsentState, TurnState
from app.brain.tools import ToolRegistry
from app.crypto import KeyProvider, decrypt, encrypt, request_hmac, verify_digest
from app.database.audit import record_audit_event
from app.request_context import get_request_id

logger = logging.getLogger("app.brain.turn")

CONTENT_MAX_CHARS: Final = 4000
CONTEXT_WINDOW_MESSAGES: Final = 12
DEFAULT_LEASE_SECONDS: Final = 120.0
MAX_ATTEMPTS: Final = 3
_PROMPTING: Final = frozenset({ConsentState.PROMPTED, ConsentState.AMBIGUOUS_ONCE})


@dataclass(frozen=True)
class TurnOutcome:
    customer_seq: int
    assistant_seq: int
    reply: str
    stage: str
    intent: str | None
    replayed: bool
    handoff_reason: str | None = None
    tool_calls_used: int = 0
    tokens_in: int = 0
    tokens_out: int = 0


@dataclass(frozen=True)
class _Claim:
    tenant_id: UUID
    actor: Actor
    conversation_id: UUID
    client_message_id: UUID
    lease_id: UUID
    customer_seq: int
    stage: Stage
    window: list[LlmMessage]
    forced_handoff: bool
    text: str
    consent: ConsentContext


def normalize_content(content: str) -> str:
    text_ = unicodedata.normalize("NFC", content).strip()
    if not text_ or len(text_) > CONTENT_MAX_CHARS:
        raise InvalidInput(f"content must be 1..{CONTENT_MAX_CHARS} characters")
    return text_


def _canonical(conversation_id: UUID, content: str) -> str:
    return json.dumps(
        {"conversation_id": str(conversation_id), "content": content},
        sort_keys=True,
        separators=(",", ":"),
    )


class TurnService:
    def __init__(
        self,
        session_factory: SessionFactory,
        keys: KeyProvider,
        provider: LlmProvider,
        registry: ToolRegistry,
        *,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        window_messages: int = CONTEXT_WINDOW_MESSAGES,
    ) -> None:
        self._factory = session_factory
        self._keys = keys
        self._provider = provider
        self._registry = registry
        self._lease_seconds = lease_seconds
        self._window = window_messages

    # ---- public ---------------------------------------------------------------
    def send_message(
        self,
        tenant_id: UUID,
        actor: Actor,
        conversation_id: UUID,
        client_message_id: UUID,
        content: str,
    ) -> TurnOutcome:
        require_permission(actor, PERM_CHAT)
        text_ = normalize_content(content)
        claim = self._phase_a(
            tenant_id, actor, conversation_id, client_message_id, text_
        )
        if isinstance(claim, TurnOutcome):
            return claim
        try:
            planned = self._phase_b(claim)
            return self._phase_c(claim, planned)
        except Superseded:
            raise  # lease ab hamari nahi: saaf karne ko kuch nahi
        except Exception as error:
            logger.warning("turn failed type=%s", type(error).__name__)
            self._fail(claim)
            raise

    # ---- Tx A -----------------------------------------------------------------
    def _phase_a(
        self,
        tenant_id: UUID,
        actor: Actor,
        conversation_id: UUID,
        key: UUID,
        text_: str,
    ) -> "_Claim | TurnOutcome":
        digest, key_id = request_hmac(
            self._keys, _canonical(conversation_id, text_), tenant_id=tenant_id
        )
        lease_id = uuid.uuid4()
        with tenant_tx(self._factory, tenant_id) as session:
            conv = repo.fetch_conversation(session, tenant_id, conversation_id)
            if conv is None:
                raise ConversationNotFound("conversation not found")
            require_owner_or_reader(actor, conv.created_by_user_id)
            # Fast replay: lock nahi (lock order hamesha conversation → idempotency).
            known = repo.fetch_idempotency(session, tenant_id, key, lock=False)
            if known is not None and known.status == "done":
                self._verify(known, tenant_id, conversation_id, text_, digest)
                return self._replay(session, tenant_id, conversation_id, known, actor)
            claimed = repo.claim_lease(
                session, tenant_id, conversation_id, lease_id, self._lease_seconds
            )
            if claimed is None:
                self._explain_no_lease(session, tenant_id, conversation_id)
            if claimed is None:  # pragma: no cover  (_explain_no_lease raise karta hai)
                raise TurnInProgress("a turn is running", retry_after=1)
            repo.sweep_orphans(session, tenant_id, conversation_id)
            row = repo.fetch_idempotency(session, tenant_id, key, lock=True)
            forced = False
            if row is None:
                resumed = self._resume_without_key(
                    session, tenant_id, conversation_id, key, lease_id, actor
                )
                if resumed is not None:
                    return resumed
                seq = repo.reserve_seq(session, tenant_id, conversation_id)
                cipher, ckey = encrypt(
                    self._keys,
                    text_,
                    tenant_id=tenant_id,
                    table="messages",
                    column="content_ciphertext",
                    row_key=message_row_key(conversation_id, seq),
                )
                repo.insert_message(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=conversation_id,
                    seq=seq,
                    role="customer",
                    ciphertext=cipher,
                    key_id=ckey,
                    client_message_id=key,
                )
                repo.insert_idempotency(
                    session,
                    tenant_id=tenant_id,
                    key=key,
                    conversation_id=conversation_id,
                    request_hmac=digest,
                    key_id=key_id,
                    lease_id=lease_id,
                    lease_seconds=self._lease_seconds,
                    customer_seq=seq,
                )
            else:
                self._verify(row, tenant_id, conversation_id, text_, digest)
                if row.status == "done":  # do workers ki daud me doosra jeet gaya
                    repo.release_lease(session, tenant_id, conversation_id, lease_id)
                    return self._replay(session, tenant_id, conversation_id, row, actor)
                if row.status == "in_progress":  # expired wale sweep ho chuke
                    raise TurnInProgress("a turn is running", retry_after=1)
                forced = row.attempt >= MAX_ATTEMPTS
                repo.takeover_idempotency(
                    session,
                    row.id,
                    tenant_id,
                    lease_id,
                    self._lease_seconds,
                    bump_attempt=not forced,
                )
                seq = row.customer_seq
            window = self._load_window(session, tenant_id, conversation_id, seq)
            consent_ctx = self._consent_context(
                session, tenant_id, conversation_id, seq
            )
        return _Claim(
            tenant_id=tenant_id,
            actor=actor,
            conversation_id=conversation_id,
            client_message_id=key,
            lease_id=lease_id,
            customer_seq=seq,
            stage=Stage(claimed.stage),
            window=window,
            forced_handoff=forced,
            text=text_,
            consent=consent_ctx,
        )

    @staticmethod
    def _consent_context(
        session: Session, tenant_id: UUID, conversation_id: UUID, customer_seq: int
    ) -> ConsentContext:
        prompt = repo.fetch_consent_prompt(
            session, tenant_id, conversation_id, customer_seq
        )
        if prompt is not None and prompt.version != consent_rules.CONSENT_VERSION:
            prompt = None
        grant = repo.fetch_live_grant(session, tenant_id, conversation_id)
        lead = repo.fetch_lead_by_conversation(session, tenant_id, conversation_id)
        return ConsentContext(
            prompt_seq=prompt.seq if prompt else None,
            ambiguous=prompt.ambiguous if prompt else 0,
            has_grant=grant is not None,
            has_lead=lead is not None,
        )

    def _explain_no_lease(
        self, session: Session, tenant_id: UUID, conversation_id: UUID
    ) -> None:
        conv = repo.fetch_conversation(session, tenant_id, conversation_id)
        if conv is None:
            raise ConversationNotFound("conversation not found")
        if conv.status != Status.ACTIVE.value:
            raise ConversationClosed("conversation is not active")
        left = repo.lease_seconds_left(session, tenant_id, conversation_id)
        raise TurnInProgress("a turn is running", retry_after=left)

    def _verify(
        self,
        row: repo.IdempotencyRow,
        tenant_id: UUID,
        conversation_id: UUID,
        text_: str,
        digest: bytes,
    ) -> None:
        expected, _ = request_hmac(
            self._keys,
            _canonical(conversation_id, text_),
            tenant_id=tenant_id,
            key_id=row.request_hmac_key_id,
        )
        if not verify_digest(expected, row.request_hmac):
            raise IdempotencyMismatch("same key used with a different request")

    def _resume_without_key(
        self,
        session: Session,
        tenant_id: UUID,
        conversation_id: UUID,
        key: UUID,
        lease_id: UUID,
        actor: Actor,
    ) -> TurnOutcome | None:
        """Idempotency row purge ho gayi (24h) par customer message bacha hai."""
        seq = repo.fetch_customer_seq_by_client_id(
            session, tenant_id, conversation_id, key
        )
        if seq is None:
            return None
        reply_seq = repo.fetch_reply_seq(session, tenant_id, conversation_id, seq)
        repo.release_lease(session, tenant_id, conversation_id, lease_id)
        if reply_seq is None:
            raise DuplicateUnresolved("earlier attempt never finished; not re-run")
        return self._outcome(session, tenant_id, conversation_id, seq, reply_seq)

    def _replay(
        self,
        session: Session,
        tenant_id: UUID,
        conversation_id: UUID,
        row: repo.IdempotencyRow,
        actor: Actor,
    ) -> TurnOutcome:
        if row.assistant_seq is None:  # pragma: no cover  (DB CHECK: done ⇒ set)
            raise DuplicateUnresolved("stored reply is missing")
        return self._outcome(
            session, tenant_id, conversation_id, row.customer_seq, row.assistant_seq
        )

    def _outcome(
        self,
        session: Session,
        tenant_id: UUID,
        conversation_id: UUID,
        customer_seq: int,
        assistant_seq: int,
    ) -> TurnOutcome:
        reply = repo.fetch_message(session, tenant_id, conversation_id, assistant_seq)
        if (
            reply is None
            or reply.content_ciphertext is None
            or not reply.content_key_id
        ):
            raise ConversationNotFound("reply is no longer available")
        text_ = decrypt(
            self._keys,
            reply.content_ciphertext,
            reply.content_key_id,
            tenant_id=tenant_id,
            table="messages",
            column="content_ciphertext",
            row_key=message_row_key(conversation_id, assistant_seq),
        ).decode()
        meta = reply.meta or {}
        return TurnOutcome(
            customer_seq=customer_seq,
            assistant_seq=assistant_seq,
            reply=text_,
            stage=reply.stage or "",
            intent=reply.intent,
            replayed=True,
            handoff_reason=meta.get("handoff_reason"),
            tool_calls_used=int(meta.get("tool_calls_used", 0)),
            tokens_in=reply.tokens_in or 0,
            tokens_out=reply.tokens_out or 0,
        )

    def _load_window(
        self, session: Session, tenant_id: UUID, conversation_id: UUID, upto: int
    ) -> list[LlmMessage]:
        """LLM ko jaane wali history. Is turn ka customer message poora (details ke
        liye), baaki purana: capture wale message ki jagah placeholder (structured),
        phir email/phone/naam ki heuristic safai (pakki nahi)."""
        rows = repo.fetch_window(
            session, tenant_id, conversation_id, self._window, upto
        )
        # capture hue messages: capture wale turn ke assistant message ka marker
        captured_seqs = {
            int(m.meta[PII_SEQ_KEY])
            for m in rows
            if m.meta and isinstance(m.meta.get(PII_SEQ_KEY), int)
        }
        bodies: dict[int, str] = {}
        for m in rows:
            if m.content_ciphertext is None or not m.content_key_id:
                continue
            bodies[m.seq] = decrypt(
                self._keys,
                m.content_ciphertext,
                m.content_key_id,
                tenant_id=tenant_id,
                table="messages",
                column="content_ciphertext",
                row_key=message_row_key(conversation_id, m.seq),
            ).decode()
        names: set[str] = set()
        for m in rows:
            if m.role == "customer" and m.seq in bodies:
                names |= find_names(bodies[m.seq])
        window: list[LlmMessage] = []
        for m in rows:
            if m.seq not in bodies:
                continue
            body = bodies[m.seq]
            if m.seq != upto:
                if m.seq in captured_seqs and m.role == "customer":
                    body = CONTACT_PLACEHOLDER
                else:
                    body = redact_history(body, names)
            window.append(
                LlmMessage("user" if m.role == "customer" else "assistant", body)
            )
        return window

    # ---- Phase B --------------------------------------------------------------
    def _phase_b(self, claim: _Claim) -> PlanResult:
        state = TurnState(
            tenant_id=claim.tenant_id,
            conversation_id=claim.conversation_id,
            user_id=claim.actor.user_id,
            permissions=claim.actor.permissions,
            stage=claim.stage,
        )
        if claim.forced_handoff:
            return handoff_result(state, "attempts_exhausted")
        can_capture = PERM_CAPTURE in claim.actor.permissions
        pending = consent_flow.resolve_pending(
            state,
            claim.consent,
            text=claim.text,
            customer_seq=claim.customer_seq,
            can_capture=can_capture,
        )
        if pending is not None:  # consent ka jawab: LLM chalta hi nahi
            return pending
        planned = run_planning(self._provider, self._registry, state, claim.window)
        return consent_flow.after_planning(
            planned,
            claim.consent,
            can_capture=can_capture,
            previous_stage=claim.stage,
        )

    # ---- Tx C -----------------------------------------------------------------
    def _phase_c(self, claim: _Claim, planned: PlanResult) -> TurnOutcome:
        tenant_id, cid = claim.tenant_id, claim.conversation_id
        with tenant_tx(self._factory, tenant_id) as session:
            conv = repo.lock_owned_lease(session, tenant_id, cid, claim.lease_id)
            if conv is None:
                raise Superseded("turn lease was lost")
            old_stage = Stage(conv.stage)
            seq = repo.reserve_seq(session, tenant_id, cid)
            request_id = get_request_id()
            if consent_flow.DENIED_EVENT in planned.security_events:
                audit_denied(
                    session,
                    tenant_id=tenant_id,
                    actor=claim.actor,
                    conversation_id=cid,
                    request_id=request_id,
                    reason="missing_permission",
                )
            applied = apply_effects(
                session,
                keys=self._keys,
                tenant_id=tenant_id,
                conversation_id=cid,
                actor=claim.actor,
                effects=planned.state.effects,
                message_seq=seq,
                request_id=request_id,
            )
            new_stage = applied.stage or planned.state.stage
            reply = applied.reply or planned.reply
            status = stages.status_for(new_stage)
            if not stages.is_legal(old_stage, new_stage):
                raise InvalidTransition(
                    f"stage {old_stage.value} -> {new_stage.value} is not legal"
                )
            if status is not Status.ACTIVE:
                require_transition(Status.ACTIVE, status)
            cipher, ckey = encrypt(
                self._keys,
                reply,
                tenant_id=tenant_id,
                table="messages",
                column="content_ciphertext",
                row_key=message_row_key(cid, seq),
            )
            intent = None if planned.handoff_reason else planned.state.intent.value
            meta: dict[str, object] = {
                "handoff_reason": planned.handoff_reason,
                "tool_calls_used": planned.state.tool_calls_used,
                "llm_calls": planned.llm_calls,
            }
            if planned.contact_shared or applied.captured or applied.already_captured:
                meta[PII_SEQ_KEY] = claim.customer_seq  # is message me contact tha
            if planned.state.consent in _PROMPTING:  # agla message isi ka jawab hai
                meta["consent_prompt"] = consent_rules.CONSENT_VERSION
                meta["consent_prompt_seq"] = seq
                meta["ambig"] = int(
                    planned.state.consent is ConsentState.AMBIGUOUS_ONCE
                )
            repo.insert_message(
                session,
                tenant_id=tenant_id,
                conversation_id=cid,
                seq=seq,
                role="assistant",
                ciphertext=cipher,
                key_id=ckey,
                responds_to_seq=claim.customer_seq,
                intent=intent,
                stage=new_stage.value,
                meta_json=json.dumps(meta, sort_keys=True),
                tokens_in=planned.tokens_in,
                tokens_out=planned.tokens_out,
            )
            if new_stage is Stage.HUMAN_HANDOFF and not (
                planned.handoff_reason or applied.handoff_applied
            ):  # customer ne insaan maanga (intent): handoff event bhi zaroor
                repo.insert_handoff(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=cid,
                    reason=effects_handoff_reason,
                    message_seq=seq,
                    request_id=request_id,
                )
            if planned.handoff_reason:
                repo.insert_handoff(
                    session,
                    tenant_id=tenant_id,
                    conversation_id=cid,
                    reason=planned.handoff_reason,
                    message_seq=seq,
                    request_id=get_request_id(),
                )
            if not repo.finish_idempotency(
                session,
                tenant_id=tenant_id,
                key=claim.client_message_id,
                lease_id=claim.lease_id,
                assistant_seq=seq,
            ):
                raise Superseded("idempotency lease was lost")
            repo.finalize_conversation(
                session,
                tenant_id=tenant_id,
                conversation_id=cid,
                stage=new_stage.value,
                status=status.value,
            )
            record_audit_event(
                session,
                tenant_id=tenant_id,
                actor_type="user",
                actor_user_id=claim.actor.user_id,
                action="conversation.message",
                resource_type="conversation",
                resource_id=str(cid),
                request_id=get_request_id(),
                detail={
                    "customer_seq": claim.customer_seq,
                    "assistant_seq": seq,
                    "stage": new_stage.value,
                    "intent": intent,
                    "handoff_reason": planned.handoff_reason,
                    "tool_calls_used": planned.state.tool_calls_used,
                    "effects_applied": len(planned.state.effects),
                    "consent": planned.state.consent.value,
                    "captured": applied.captured,
                },
            )
        logger.info(
            "turn done stage=%s tools=%d llm_calls=%d handoff=%s",
            new_stage.value,
            planned.state.tool_calls_used,
            planned.llm_calls,
            planned.handoff_reason or "-",
            extra={"tenant_id": str(tenant_id)},
        )
        return TurnOutcome(
            customer_seq=claim.customer_seq,
            assistant_seq=seq,
            reply=reply,
            stage=new_stage.value,
            intent=intent,
            replayed=False,
            handoff_reason=planned.handoff_reason,
            tool_calls_used=planned.state.tool_calls_used,
            tokens_in=planned.tokens_in,
            tokens_out=planned.tokens_out,
        )

    def _fail(self, claim: _Claim) -> None:
        """Turn gira: lease chhodo aur idempotency 'failed' (retry takeover karega)."""
        try:
            with tenant_tx(self._factory, claim.tenant_id) as session:
                repo.release_lease(
                    session, claim.tenant_id, claim.conversation_id, claim.lease_id
                )
                repo.fail_idempotency(
                    session, claim.tenant_id, claim.client_message_id, claim.lease_id
                )
        except Exception as cleanup:  # noqa: BLE001
            logger.error("turn cleanup failed type=%s", type(cleanup).__name__)
