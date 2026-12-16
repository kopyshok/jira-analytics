"""Pydantic schemas для usage analytics."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class UsageEventIn(BaseModel):
    event_type: Literal["page_view", "heartbeat", "action"]
    path: str = Field(..., max_length=255)
    action_type: str | None = Field(None, max_length=64)
    entity_id: str | None = Field(None, max_length=36)
    at: datetime


class UsageEventBatchIn(BaseModel):
    events: list[UsageEventIn] = Field(..., max_length=100)


class UsageBatchResult(BaseModel):
    accepted: int
    rejected: int
