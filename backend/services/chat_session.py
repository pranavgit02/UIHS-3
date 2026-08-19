from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ChatSessionState:
    active_candidate_ids: list[str] = field(default_factory=list)
    last_result_candidate_ids: list[str] = field(default_factory=list)
    active_role_id: str | None = None
    last_operation: str | None = None
    pending_disambiguation: dict[str, Any] | None = None

    def router_context(self) -> dict[str, Any]:
        pending_choices = []
        if self.pending_disambiguation:
            for item in list(self.pending_disambiguation.get("choices") or [])[:20]:
                pending_choices.append(
                    {
                        "candidate_id": item.get("candidate_id"),
                        "name": item.get("name"),
                        "applied_role": item.get("applied_role"),
                    }
                )
        return {
            "active_candidate_ids": self.active_candidate_ids[:20],
            "last_result_candidate_ids": self.last_result_candidate_ids[:100],
            "active_role_id": self.active_role_id,
            "last_operation": self.last_operation,
            "pending_disambiguation_choices": pending_choices,
        }
