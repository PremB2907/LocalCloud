from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from localcloud.core.context import RequestContext


ServiceHandler = Callable[[RequestContext], tuple[int, dict[str, str], bytes]]


@dataclass
class OperationSpec:
    service: str
    operation: str
    protocol: str
    status: str = "Implemented but unverified"
    notes: str = ""


class ServiceRegistry:
    """Registry of native LocalCloud services and operation metadata."""

    def __init__(self) -> None:
        self._services: dict[str, ServiceHandler] = {}
        self._operations: list[OperationSpec] = []
        self._op_keys: set[tuple[str, str]] = set()

    def register_service(self, name: str, handler: ServiceHandler, operations: list[OperationSpec]) -> None:
        self._services[name] = handler
        for op in operations:
            key = (op.service, op.operation)
            if key in self._op_keys:
                raise ValueError(f"Duplicate operation registration: {key}")
            self._op_keys.add(key)
            self._operations.append(op)

    def get_handler(self, service: str) -> ServiceHandler | None:
        return self._services.get(service)

    def list_services(self) -> list[str]:
        return sorted(self._services.keys())

    def compatibility_report(self) -> dict:
        return {
            "services": self.list_services(),
            "operations": [
                {
                    "service": op.service,
                    "operation": op.operation,
                    "protocol": op.protocol,
                    "status": op.status,
                    "notes": op.notes,
                }
                for op in self._operations
            ],
        }

