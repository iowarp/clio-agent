"""Retained composer-answer identity and attachment payload contract.

Question validation and settlement will use the common Core Question commands.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from clio_agent.gact.types import ErrorEnvelope, ErrorInfo

logger = logging.getLogger(__name__)

__all__ = [
    "QuestionAnswerMessage",
]


@dataclass(frozen=True)
class QuestionAnswerMessage:
    """What acceptance needs to turn a composer message into a question's answer."""

    question_id: str
    model_text_prefix: str
    metadata: dict[str, Any]


def _refuse(status_code: int, error: str, message: str, **details: Any) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=error, message=message, details=details, recoverable=True)
        ).model_dump(exclude_none=True),
    )
