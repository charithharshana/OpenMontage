"""Capability-level text-generation selector for scripts and prompts.

Provider discovery is automatic — any BaseTool with ``capability="text_generation"``
is picked up from the registry, so a new LLM provider needs only its tool file.
The selector keeps the same public contract as the media selectors:

- ``preferred_tool`` / ``hosting_provider`` / ``preferred_provider`` /
  ``allowed_providers`` / ``model`` are explicit routes and always win.
- ``operation="rank"`` returns scored rankings without generating.
- A ``OPENMONTAGE_LLM_PROVIDER`` pin governs generation requests only and
  fails closed, never rerouting to another provider.
"""

from __future__ import annotations

from typing import Any

from tools.base_tool import (
    BaseTool,
    Determinism,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolTier,
    ToolStatus,
)


class LLMSelector(BaseTool):
    name = "llm_selector"
    version = "0.1.0"
    tier = ToolTier.GENERATE
    capability = "text_generation"
    provider = "selector"
    stability = ToolStability.BETA
    runtime = ToolRuntime.HYBRID
    determinism = Determinism.STOCHASTIC
    agent_skills = []

    capabilities = [
        "text_generation",
        "script_generation",
        "prompt_generation",
        "provider_selection",
    ]
    supports = {
        "user_preference_routing": True,
        "usage_metadata": True,
    }
    best_for = [
        "script and prompt drafting across configured LLM providers",
        "preflight tool selection for text generation",
    ]

    input_schema = {
        "type": "object",
        "required": ["prompt"],
        "properties": {
            "prompt": {"type": "string", "minLength": 1},
            "system_prompt": {"type": "string"},
            "model": {
                "type": "string",
                "description": "Exact model ID; also acts as an explicit route.",
            },
            "preferred_tool": {
                "type": "string",
                "description": "Exact tool name; never falls back.",
            },
            "hosting_provider": {
                "type": "string",
                "description": "Required API host, e.g. a6.",
            },
            "preferred_provider": {
                "type": "string",
                "description": "Provider name or 'auto'.",
                "default": "auto",
            },
            "allowed_providers": {
                "type": "array",
                "items": {"type": "string"},
            },
            "temperature": {"type": "number", "minimum": 0, "maximum": 2},
            "max_tokens": {"type": "integer", "minimum": 1},
            "timeout_seconds": {"type": "number", "minimum": 1},
            "operation": {
                "type": "string",
                "enum": ["generate", "rank"],
                "default": "generate",
                "description": "rank returns scored provider rankings only.",
            },
            "output_path": {"type": "string"},
        },
    }

    def _providers(self) -> list[BaseTool]:
        """Auto-discover text-generation providers from the registry."""
        from tools.tool_registry import registry

        registry.ensure_discovered()
        return [
            tool
            for tool in registry.get_by_capability("text_generation")
            if tool.name != self.name
        ]

    @property
    def fallback_tools(self) -> list[str]:
        """Discovered providers; only pinned ones under an active pin."""
        from lib import provider_preferences as prefs

        providers = self._providers()
        pin = prefs.llm_pin()
        if pin is not None:
            return prefs.pinned_tool_names(providers, pin.provider)
        return [tool.name for tool in providers]

    @property
    def provider_matrix(self) -> dict[str, dict[str, str]]:
        matrix = {}
        for tool in self._providers():
            strength = ", ".join(tool.best_for) if tool.best_for else tool.name
            matrix[tool.provider] = {"tool": tool.name, "strength": strength}
        return matrix

    def get_status(self) -> ToolStatus:
        from lib import provider_preferences as prefs

        providers = self._providers()
        pin = prefs.llm_pin()
        if pin is not None:
            pinned = prefs.pinned_tools(providers, pin.provider)
            return (
                ToolStatus.AVAILABLE
                if any(tool.get_status() == ToolStatus.AVAILABLE for tool in pinned)
                else ToolStatus.UNAVAILABLE
            )
        return (
            ToolStatus.AVAILABLE
            if any(tool.get_status() == ToolStatus.AVAILABLE for tool in providers)
            else ToolStatus.UNAVAILABLE
        )

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        candidates = self._providers()
        if not candidates:
            return 0.0
        tool, _ = self._select_best_tool(
            inputs, candidates, self._prepare_task_context(inputs)
        )
        return tool.estimate_cost(inputs) if tool else 0.0

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        from lib import provider_preferences as prefs
        from lib.scoring import rank_providers
        from tools.provider_routing import filter_explicit_route

        task_context = self._prepare_task_context(inputs)
        providers = self._providers()
        pin, pinned = self._pin_scope(inputs, providers)
        candidates = filter_explicit_route(inputs, providers)
        if pin is not None:
            pinned_names = {tool.name for tool in pinned}
            candidates = [tool for tool in candidates if tool.name in pinned_names]

        if inputs.get("operation") == "rank":
            rankings = rank_providers(candidates, task_context)
            return ToolResult(
                success=True,
                data={
                    "rankings": self._serialize_rankings(candidates, rankings),
                    "explanation": "\n".join(r.explain() for r in rankings[:5]),
                    "normalized_task_context": task_context,
                },
            )

        tool, score = self._select_best_tool(inputs, candidates, task_context)
        if tool is None:
            if pin is not None:
                return ToolResult(
                    success=False,
                    error=prefs.pinned_unavailable_error(
                        pin, prefs.pinned_tool_names(providers, pin.provider)
                    ),
                )
            return ToolResult(success=False, error="No text generation provider available.")

        try:
            adapted = self._adapt_inputs(tool, inputs)
        except (ValueError, TypeError) as exc:
            return ToolResult(success=False, error=str(exc))
        result = tool.execute(adapted)
        if result.success:
            result.data.setdefault("selected_tool", tool.name)
            result.data["selected_provider"] = tool.provider
            if pin is not None:
                result.data["selection_reason"] = (
                    f"Pinned to provider '{pin.provider}' by {pin.env_var} "
                    f"({pin.source}); {tool.name} selected."
                )
            else:
                result.data["selection_reason"] = (
                    score.explain() if score else f"Selected {tool.provider} ({tool.name})"
                )
            if score:
                result.data["provider_score"] = score.to_dict()
            result.data.update(self._tool_context_payload(tool))
            result.data["alternatives_considered"] = [
                candidate.name
                for candidate in candidates
                if candidate.name != tool.name
                and candidate.get_status().value == "available"
            ]
        return result

    @staticmethod
    def _adapt_inputs(tool: BaseTool, inputs: dict[str, Any]) -> dict[str, Any]:
        """Keep only the inputs the selected provider declares."""
        properties = tool.input_schema.get("properties", {})
        return {key: value for key, value in inputs.items() if key in properties}

    def _pin_scope(self, inputs: dict[str, Any], providers: list[BaseTool]):
        """Provider pin that governs this request, if any."""
        from lib import provider_preferences as prefs
        from tools.provider_routing import explicit_route_conflicts_with_pin

        pin = prefs.llm_pin()
        if pin is None or not prefs.pin_applies("text_generation", inputs):
            return None, []
        pinned = prefs.pinned_tools(providers, pin.provider)
        if explicit_route_conflicts_with_pin(inputs, pin.provider, pinned):
            return None, []
        return pin, pinned

    def _select_best_tool(
        self,
        inputs: dict[str, Any],
        candidates: list[BaseTool],
        task_context: dict[str, Any],
    ) -> tuple[BaseTool | None, object]:
        from lib.scoring import rank_providers
        from tools.provider_routing import filter_explicit_route

        pin, pinned = self._pin_scope(inputs, candidates)
        if pin is not None:
            pinned_names = {tool.name for tool in pinned}
            candidates = [tool for tool in candidates if tool.name in pinned_names]

        candidates = filter_explicit_route(inputs, candidates)
        preferred = inputs.get("preferred_provider", "auto")
        allowed = set(inputs.get("allowed_providers") or [])
        if allowed:
            candidates = [tool for tool in candidates if tool.provider in allowed]

        rankings = rank_providers(candidates, task_context)

        tool_by_name: dict[str, BaseTool] = {}
        for tool in candidates:
            if tool.name not in tool_by_name and tool.get_status() == ToolStatus.AVAILABLE:
                tool_by_name[tool.name] = tool

        if preferred != "auto":
            for score_item in rankings:
                if (
                    score_item.provider == preferred
                    and score_item.tool_name in tool_by_name
                ):
                    return tool_by_name[score_item.tool_name], score_item

        for score_item in rankings:
            if score_item.tool_name in tool_by_name:
                return tool_by_name[score_item.tool_name], score_item

        return None, None

    def _prepare_task_context(self, inputs: dict[str, Any]) -> dict[str, Any]:
        from lib.scoring import normalize_task_context

        return normalize_task_context(
            inputs.get("task_context", {}),
            prompt=inputs.get("prompt", ""),
            capability=self.capability,
            operation=inputs.get("operation", "generate"),
        )

    @staticmethod
    def _tool_context_payload(tool: BaseTool) -> dict[str, Any]:
        info = tool.get_info()
        return {
            "selected_tool_agent_skills": info.get("agent_skills", []),
            "required_agent_skills": info.get("agent_skills", []),
            "selected_tool_usage_location": info.get("usage_location"),
            "selected_tool_best_for": info.get("best_for", []),
        }

    def _serialize_rankings(
        self, candidates: list[BaseTool], rankings: list[object]
    ) -> list[dict[str, Any]]:
        tool_by_name = {tool.name: tool for tool in candidates}
        serialized: list[dict[str, Any]] = []
        for score in rankings:
            item = score.to_dict()
            tool = tool_by_name.get(score.tool_name)
            if tool:
                info = tool.get_info()
                item["agent_skills"] = info.get("agent_skills", [])
                item["usage_location"] = info.get("usage_location")
                item["best_for"] = info.get("best_for", [])
                item["status"] = str(tool.get_status())
            serialized.append(item)
        return serialized
