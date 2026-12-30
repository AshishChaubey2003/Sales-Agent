"""Pending effects ko Tx C ke andar lagu karna (E-2). Ek hi transaction, ek hi session.

Fixed order: request_human_handoff → record_consent → capture_lead. Koi bhi step fail
ho to exception upar jaati hai aur poora Tx C rollback hota hai (consent + lead +
lead_events(created) + audit saath ya kuch nahi). Ye module khud commit nahi karta.

Permission `leads.capture` yahan dobara jaanchi jaati hai (registry ke baad), trusted
actor se: LLM ke args se kabhi nahi. Plaintext (email/phone/evidence) kabhi log ya audit
detail me nahi; audit me sirf id, flags aur ginti.
"""

import json
import logging
from dataclasses import dataclass, replace
from typing import Final, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.brain import consent
from app.brain import repository as repo
from app.brain.consent_flow import (
    CAPTURE_TOOL,
    CONSENT_TOOL,
    DENIED_EVENT,
    HANDOFF_TOOL,
    PERM_CAPTURE,
)
from app.brain.leads import ContactError, encrypt_lead, validate_contact
from app.brain.lifecycle import Actor
from app.brain.planning import HANDOFF_REPLY
from app.brain.stages import Stage
from app.brain.state import Effect
from app.crypto import KeyProvider, encrypt
from app.database.audit import record_audit_event

logger = logging.getLogger("app.brain.effects")

PERM_CHAT: Final = "sales_brain.chat"
HANDOFF_REASON: Final = "customer_request"
INVALID_DETAILS_REPLY: Final = (
    "I could not read those details. Please share your name and a valid email or "
    "phone number."
)
_ORDER: Final = {HANDOFF_TOOL: 0, CONSENT_TOOL: 1, CAPTURE_TOOL: 2}


class HandoffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Literal["customer_request"] = "customer_request"


class HandoffAck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = "pending"


def handoff_handler(_context: object, _args: HandoffArgs) -> HandoffAck:
    return HandoffAck()


class _ConsentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt_seq: int = Field(gt=0)
    evidence_seq: int = Field(gt=0)
    evidence: str = Field(min_length=1, max_length=consent.MAX_CHARS)


class _CaptureArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    email: str | None = None
    phone: str | None = None


@dataclass(frozen=True)
class EffectOutcome:
    """Effects ka asar: Tx C isse reply/stage badalta hai. Isme koi PII nahi."""

    stage: Stage | None = None
    reply: str | None = None
    handoff_applied: bool = False
    consent_id: UUID | None = None
    lead_id: UUID | None = None
    captured: bool = False
    already_captured: bool = False
    denied: bool = False


def audit_denied(
    session: Session,
    *,
    tenant_id: UUID,
    actor: Actor,
    conversation_id: UUID,
    request_id: str | None,
    reason: str,
) -> None:
    record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_type="user",
        actor_user_id=actor.user_id,
        action=DENIED_EVENT,
        resource_type="conversation",
        resource_id=str(conversation_id),
        outcome="denied",
        request_id=request_id,
        detail={"reason": reason},
    )


def apply_effects(
    session: Session,
    *,
    keys: KeyProvider,
    tenant_id: UUID,
    conversation_id: UUID,
    actor: Actor,
    effects: tuple[Effect, ...],
    message_seq: int,
    request_id: str | None,
) -> EffectOutcome:
    ordered = sorted(effects, key=lambda e: _ORDER[e.tool])
    outcome = EffectOutcome()
    for effect in ordered:
        if effect.tool == HANDOFF_TOOL:
            outcome = _handoff(
                session,
                outcome,
                tenant_id,
                conversation_id,
                actor,
                message_seq,
                request_id,
            )
        elif effect.tool == CONSENT_TOOL:
            outcome = _consent(
                session,
                keys,
                outcome,
                effect,
                tenant_id,
                conversation_id,
                actor,
                request_id,
            )
        else:
            outcome = _capture(
                session,
                keys,
                outcome,
                effect,
                tenant_id,
                conversation_id,
                actor,
                request_id,
            )
    return outcome


def _handoff(
    session: Session,
    outcome: EffectOutcome,
    tenant_id: UUID,
    conversation_id: UUID,
    actor: Actor,
    message_seq: int,
    request_id: str | None,
) -> EffectOutcome:
    if PERM_CHAT not in actor.permissions:
        raise PermissionError("handoff requires sales_brain.chat")  # registry rok chuka
    repo.insert_handoff(
        session,
        tenant_id=tenant_id,
        conversation_id=conversation_id,
        reason=HANDOFF_REASON,
        message_seq=message_seq,
        request_id=request_id,
    )
    return replace(
        outcome, stage=Stage.HUMAN_HANDOFF, reply=HANDOFF_REPLY, handoff_applied=True
    )


def _denied(
    session: Session,
    outcome: EffectOutcome,
    tenant_id: UUID,
    conversation_id: UUID,
    actor: Actor,
    request_id: str | None,
    reason: str,
    reply: str,
) -> EffectOutcome:
    audit_denied(
        session,
        tenant_id=tenant_id,
        actor=actor,
        conversation_id=conversation_id,
        request_id=request_id,
        reason=reason,
    )
    return _merge(outcome, reply=reply, denied=True)


def _merge(outcome: EffectOutcome, **change: object) -> EffectOutcome:
    """Handoff ka reply/stage sabse upar rehta hai; baaki effects use nahi badalte."""
    if outcome.handoff_applied:
        change.pop("reply", None)
        change.pop("stage", None)
    return replace(outcome, **change)


def _consent(
    session: Session,
    keys: KeyProvider,
    outcome: EffectOutcome,
    effect: Effect,
    tenant_id: UUID,
    conversation_id: UUID,
    actor: Actor,
    request_id: str | None,
) -> EffectOutcome:
    if PERM_CAPTURE not in actor.permissions:
        return _denied(
            session, outcome, tenant_id, conversation_id, actor, request_id,
            "missing_permission", consent.NO_CAPTURE_REPLY,
        )  # fmt: skip
    args = _ConsentArgs.model_validate(effect.args)
    conv = repo.fetch_conversation(session, tenant_id, conversation_id)
    if conv is None or not repo.fetch_prompt_evidence(
        session, tenant_id, conversation_id, args.prompt_seq, args.evidence_seq
    ):  # LLM ka label bina asli prompt/jawab ke grant nahi banata
        return _denied(
            session, outcome, tenant_id, conversation_id, actor, request_id,
            "no_matching_prompt", consent.NO_CONSENT_REPLY,
        )  # fmt: skip
    live = repo.fetch_live_grant(session, tenant_id, conversation_id)
    if live is not None:
        return _merge(outcome, consent_id=live.id)
    consent_id = uuid4()
    evidence, key_id = encrypt(
        keys,
        args.evidence,
        tenant_id=tenant_id,
        table="consent_records",
        column="evidence",
        row_key=consent_id,
    )
    repo.insert_consent(
        session,
        tenant_id=tenant_id,
        consent_id=consent_id,
        conversation_id=conversation_id,
        channel=conv.channel,
        version=consent.CONSENT_VERSION,
        text_hash=consent.CONSENT_HASH,
        prompt_seq=args.prompt_seq,
        evidence_seq=args.evidence_seq,
        evidence_ciphertext=evidence,
        evidence_key_id=key_id,
        actor_user_id=actor.user_id,
    )
    record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_type="user",
        actor_user_id=actor.user_id,
        action="consent.record",
        resource_type="consent",
        resource_id=str(consent_id),
        request_id=request_id,
        detail={
            "conversation_id": str(conversation_id),
            "version": consent.CONSENT_VERSION,
            "prompt_seq": args.prompt_seq,
            "evidence_seq": args.evidence_seq,
        },
    )
    return _merge(outcome, consent_id=consent_id)


def _capture(
    session: Session,
    keys: KeyProvider,
    outcome: EffectOutcome,
    effect: Effect,
    tenant_id: UUID,
    conversation_id: UUID,
    actor: Actor,
    request_id: str | None,
) -> EffectOutcome:
    if PERM_CAPTURE not in actor.permissions:
        return _denied(
            session, outcome, tenant_id, conversation_id, actor, request_id,
            "missing_permission", consent.NO_CAPTURE_REPLY,
        )  # fmt: skip
    args = _CaptureArgs.model_validate(effect.args)
    try:
        contact = validate_contact(args.name, args.email, args.phone)
    except ContactError:
        return _merge(outcome, reply=INVALID_DETAILS_REPLY)
    existing = repo.fetch_lead_by_conversation(session, tenant_id, conversation_id)
    if existing is not None:  # dobara capture: koi nayi row nahi, 500 nahi
        return _merge(
            outcome,
            reply=consent.ALREADY_CAPTURED_REPLY,
            already_captured=True,
            lead_id=existing.id,
        )
    grant = repo.fetch_live_grant(session, tenant_id, conversation_id)
    if (
        grant is None
        or grant.consent_text_version != consent.CONSENT_VERSION
        or grant.consent_text_hash != consent.consent_hash(grant.consent_text_version)
    ):  # revoked / badla hua wording / hai hi nahi
        return _denied(
            session, outcome, tenant_id, conversation_id, actor, request_id,
            "no_live_consent", consent.NO_CONSENT_REPLY,
        )  # fmt: skip
    lead_id = uuid4()
    sealed = encrypt_lead(keys, tenant_id, lead_id, contact)
    inserted = repo.insert_lead(
        session,
        tenant_id=tenant_id,
        lead_id=lead_id,
        conversation_id=conversation_id,
        consent_id=grant.id,
        name_ciphertext=sealed.name_ciphertext,
        email_ciphertext=sealed.email_ciphertext,
        phone_ciphertext=sealed.phone_ciphertext,
        email_blind_index=sealed.email_blind_index,
        phone_blind_index=sealed.phone_blind_index,
        key_id=sealed.key_id,
        blind_index_key_id=sealed.blind_index_key_id,
    )
    if not inserted:  # unique (conversation / grant) ne rok diya: safe already_captured
        return _merge(
            outcome, reply=consent.ALREADY_CAPTURED_REPLY, already_captured=True
        )
    repo.insert_lead_event(
        session,
        tenant_id=tenant_id,
        lead_id=lead_id,
        event_type="created",
        actor_user_id=actor.user_id,
        detail_json=json.dumps({"source": "chat"}),
    )
    record_audit_event(
        session,
        tenant_id=tenant_id,
        actor_type="user",
        actor_user_id=actor.user_id,
        action="lead.create",
        resource_type="lead",
        resource_id=str(lead_id),
        request_id=request_id,
        detail={
            "conversation_id": str(conversation_id),
            "consent_record_id": str(grant.id),
            "has_email": contact.email is not None,
            "has_phone": contact.phone is not None,
        },
    )
    return _merge(
        outcome,
        reply=consent.CAPTURED_REPLY,
        stage=Stage.FOLLOW_UP,
        captured=True,
        lead_id=lead_id,
    )
