"""Domain errors shared by tools, repositories, and front ends."""

from __future__ import annotations


class ToolError(Exception):
    """Structured tool failure (e.g. ``not_found``, ``invalid_argument``, ``unavailable``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        """JSON-friendly form for agents, the API, and MCP clients."""
        return {"error": self.code, "message": self.message}
