from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import uuid


@dataclass
class RequestContext:
    """Normalized AWS request context propagated to service engines."""

    method: str
    path: str
    headers: dict[str, str]
    query_params: dict[str, list[str]]
    body: bytes
    account_id: str = "000000000000"
    region: str = "us-east-1"
    service: str = ""
    operation: str = ""
    protocol: str = ""
    request_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    extra: dict[str, Any] = field(default_factory=dict)

    def header(self, name: str, default: str = "") -> str:
        lower = name.lower()
        for k, v in self.headers.items():
            if k.lower() == lower:
                return v
        return default

