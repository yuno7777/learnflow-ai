"""Conversations belong to a user within a tenant. API keys have no personal history."""

import uuid
from typing import Any

from ..deps import Principal
from ..errors import NotFound
from ..models import Conversation
from .repository import TenantRepo


def owner_filters(principal: Principal) -> list[Any]:
    if principal.user is None:
        return [False]
    filters = [Conversation.user_id == principal.user.id]
    if principal.is_learner:
        filters.append(Conversation.learner_id == principal.learner_id)
    return filters


async def owned_conversation(
    repo: TenantRepo, principal: Principal, conversation_id: uuid.UUID, kind: str | None = None
) -> Conversation:
    query = repo.select(Conversation).where(
        Conversation.id == conversation_id, *owner_filters(principal)
    )
    if kind:
        query = query.where(Conversation.kind == kind)
    conversation = await repo.session.scalar(query)
    if conversation is None:
        raise NotFound("Conversation not found")
    return conversation
