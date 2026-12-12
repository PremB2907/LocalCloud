from __future__ import annotations

from fnmatch import fnmatch
from typing import Any


def _as_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        return [str(v) for v in val]
    return [str(val)]


def _matches_any(patterns: list[str], value: str) -> bool:
    return any(fnmatch(value, pat) for pat in patterns)


def evaluate_policies(policies: list[dict[str, Any]], action: str, resource: str = "*") -> tuple[bool, str]:
    """Evaluate IAM policy documents with explicit Deny precedence."""
    allowed = False
    for doc in policies:
        for stmt in doc.get("Statement", []):
            effect = stmt.get("Effect", "")
            actions = _as_list(stmt.get("Action"))
            resources = _as_list(stmt.get("Resource", "*"))
            if _matches_any(actions, action) and _matches_any(resources, resource):
                if effect == "Deny":
                    return False, f"Explicitly denied by policy statement for {action}"
                if effect == "Allow":
                    allowed = True
    if allowed:
        return True, "Allowed"
    return False, f"Implicitly denied: no Allow statement matched {action} on {resource}"

