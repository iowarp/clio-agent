"""Historical message-intent decoding and retained queue payload contracts.

These types do not persist, claim, consume or deliver inputs. Startup migration
may read legacy claimed/consumed states without inventing Core acknowledgements.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TypeVar

logger = logging.getLogger(__name__)
T = TypeVar("T")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


__all__ = []
