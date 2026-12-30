"""Tool/MCP boundaries for research only; never an order router."""
from __future__ import annotations

from typing import Any, Protocol


class ResearchTool(Protocol):
    name: str

    def run(self, payload: dict[str, Any]) -> dict[str, Any]: ...


class MCPClient(Protocol):
    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


class FunctionResearchTool:
    def __init__(self, name: str, function) -> None:
        self.name = name
        self.function = function

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.function(payload)
        if not isinstance(result, dict):
            raise TypeError(f"Research tool {self.name} must return a dict")
        return result


class MCPResearchTool:
    def __init__(self, name: str, client: MCPClient) -> None:
        self.name = name
        self.client = client

    def run(self, payload: dict[str, Any]) -> dict[str, Any]:
        result = self.client.call_tool(self.name, payload)
        if not isinstance(result, dict):
            raise TypeError(f"MCP tool {self.name} must return a JSON object")
        return result
