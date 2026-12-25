from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.config import get_settings
from app.services.llm_json import (
    LLMJSONError,
    classify_llm_exception,
    finish_reason,
    parse_json_object,
    repair_messages,
    response_content,
    safe_diagnostics,
)
from app.schemas.research_agent import (
    AgentBudgetRequest,
    NodeInputBinding,
    PlannedNode,
    PlannerAnalysis,
    PlannerPlan,
    ReplanOutput,
    ValidatedPlan,
)
from app.services.llm_service import get_llm_client
from app.services.research_agent.tools import (
    TOOL_REGISTRY,
    ToolExecutionError,
    ToolRegistry,
)


class PlanValidationError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: str = "AGENT_PLAN_INVALID",
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.details = details or {}


_DYNAMIC_SCHEMA = object()

_SEARCH_QUERY_MAX_LENGTH = 120

_TASK_QUERY_PATTERNS = (
    re.compile(
        r"(?m)^\s*(?:\d+[.)、]|[（(]\s*\d+\s*[)）]|[-*•])\s*\S"
    ),
    re.compile(r"(?:^|\s)\d+[.)、]\s*\S"),
    re.compile(r"[。！？!?]"),
    re.compile(
        r"^(?:请(?:你|帮我)?|帮我|麻烦你?|需要你|please\b)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:开展|进行|完成)\s*(?:一次|一项|一份|一篇)?\s*"
        r"(?:文献)?(?:调研|研究|综述|分析|报告)"
    ),
    re.compile(
        r"(?:搜索|检索|查找|寻找)\s*(?:本地|已有|相关|全部)?\s*"
        r"(?:论文|文献|资料|证据)"
    ),
    re.compile(
        r"(?:并|且|再)?\s*(?:总结|归纳|整理|比较|对比|提取)\s*"
        r"(?:其|论文的?|研究方法|主要结论|结论|方法|页码|证据|局限)"
    ),
    re.compile(
        r"\b(?:search|find|retrieve)\s+(?:the\s+)?(?:local\s+)?"
        r"(?:papers?|literature)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bsummari[sz]e\s+(?:the\s+)?(?:research\s+)?"
        r"(?:methods?|findings?|conclusions?|pages?)\b",
        re.IGNORECASE,
    ),
)

_SEARCH_QUERY_LEAD_PATTERNS = (
    re.compile(
        r"^(?:(?:研究|调研|检索|文献调研)?(?:任务|目标|要求)|"
        r"(?:research\s+)?(?:task|goal))\s*[:：]\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:完成|执行)?\s*(?:以下|如下)?\s*"
        r"(?:研究|调研|检索)?(?:任务|要求)\s*[:：]\s*"
    ),
    re.compile(
        r"^(?:请(?:你|帮我)?|帮我|麻烦你?|需要你|我想|我要)\s*"
    ),
    re.compile(r"^(?:围绕|针对|关于|对于|就|对)\s*"),
    re.compile(
        r"^(?:在|从)?\s*(?:本地|已有|当前)?\s*"
        r"(?:论文库|文献库|知识库)(?:中|里)?\s*"
        r"(?:搜索|检索|查找|寻找)?\s*"
    ),
    re.compile(
        r"^(?:搜索|检索|查找|寻找|找一下|找)\s*"
        r"(?:本地|已有|全部|相关)?\s*(?:论文|文献)(?:库|中)?\s*"
        r"(?:关于|有关|针对|中的)?\s*"
    ),
    re.compile(
        r"^(?:搜索|检索|查找|寻找)(?:一下)?\s*"
        r"(?=.+(?:相关|有关)?(?:论文|文献))"
    ),
    re.compile(
        r"^(?:开展|进行|做|完成)?\s*(?:一项|一次|一份)?\s*"
        r"(?:关于)?\s*(?:文献)?(?:调研|研究|分析|综述)"
        r"(?:任务)?\s*[：:，,]?\s*"
    ),
    re.compile(
        r"^(?:please\s+)?(?:conduct|perform|do|complete)\s+"
        r"(?:a|an)?\s*(?:literature\s+|research\s+)?"
        r"(?:review|survey|study|analysis)\s+(?:on|about|of)?\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:please\s+)?(?:research|investigate|analy[sz]e|study)\s+",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:please\s+)?(?:search|find|retrieve|look\s+up)\s+"
        r"(?:the\s+)?(?:local\s+)?(?:papers?|literature|library)"
        r"(?:\s+(?:for|about|on))?\s*",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:and\s+)?(?:summari[sz]e|compare|review|analy[sz]e|extract)"
        r"\s+(?:the\s+)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:\d+[.)、]|[（(]\s*\d+\s*[)）]|[-*•])\s*"
    ),
)

_SEARCH_QUERY_TAIL_PATTERNS = (
    re.compile(r"(?:\s+|[,，；;])\d+[.)、]\s*\S.*$"),
    re.compile(
        r"(?:[,，；;\s]+)?(?:开展|进行|完成|撰写|形成)\s*"
        r"(?:一次|一项|一份|一篇|相关)?[^，。；;]{0,20}"
        r"(?:调研|研究|综述|分析|报告).*$"
    ),
    re.compile(
        r"(?:[,，；;\s]+)?(?:搜索|检索|查找|寻找|搜集|汇总|梳理)\s*"
        r"(?:本地|已有|相关|全部)?\s*(?:论文|文献|资料|证据).*$"
    ),
    re.compile(
        r"(?:[,，；;\s]+)?(?:并|且|再)?\s*"
        r"(?:总结|归纳|梳理|比较|对比|分析|提取)\s*"
        r"(?:其|论文的?|研究方法|主要结论|结论|方法|页码|证据|局限).*$"
    ),
    re.compile(
        r"(?:[,，；;\s]+)?(?:and\s+)?(?:search|find|retrieve)\s+"
        r"(?:the\s+)?(?:local\s+)?(?:papers?|literature|library)\b.*$",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:[,，；;\s]+)?(?:and\s+)?"
        r"(?:summari[sz]e|compare|extract|report)\b.*$",
        re.IGNORECASE,
    ),
)

_UNRESOLVED_RESEARCH_TOPIC = "未明确研究主题"

_BACKGROUND_CLAUSE_PATTERNS = (
    re.compile(
        r"^(?:我(?:是|目前是|现在是|作为|来自|就读于|的专业是)|"
        r"本人|自己|作为一名|作为一个|我身为)"
    ),
    re.compile(
        r"^(?:i\s+am|i'm|as\s+an?\s+(?:\w+\s+){0,3}"
        r"(?:student|beginner|researcher)|my\s+(?:major|background)\s+is)\b",
        re.IGNORECASE,
    ),
)

_RESEARCH_INTENT_LEAD_PATTERNS = (
    re.compile(
        r"^(?:(?:请(?:你|帮我)?|帮我|麻烦你?)\s*)?"
        r"(?:(?:我)?(?:想|希望|想要|需要|打算|准备)\s*)?"
        r"(?:了解|学习|研究|分析|调查|调研|综述|梳理|总结|"
        r"比较|对比|评估|探讨|检索|搜索|查找|寻找|开展|进行|完成)"
        r"\s*(?:一下)?\s*(?:近年来|近年|近期|当前|目前|国内外)?\s*"
    ),
    re.compile(r"^(?:请(?:你|帮我)?|帮我|麻烦你?)\s*"),
    re.compile(
        r"^(?:and\s+)?(?:summari[sz]e|review|compare|extract|report)\b"
        r"(?:\s+(?:the|research|main|paper|papers))?\s*",
        re.IGNORECASE,
    ),
)

_EXPLICIT_RESEARCH_TOPIC_PATTERNS = (
    re.compile(
        r"(?:围绕|针对|关于|对于|就)\s*"
        r"([^，,。；;！？!?\n]{2,200}?)"
        r"(?=(?:开展|进行|做|完成)"
        r"(?:一次|一项|一份|一篇)?\s*(?:文献)?"
        r"(?:调研|研究|综述|分析|报告)|"
        r"[，,。；;！？!?\n]|$)"
    ),
)

_TOPIC_FACET_TAIL_PATTERNS = (
    re.compile(
        r"\s*的(?:基本)?(?:原理|概念|定义|背景)"
        r"(?:[和与及、].*)?$"
    ),
    re.compile(
        r"\s*(?:的)?(?:近年来的|近年|当前|目前)?"
        r"(?:研究)?(?:进展|现状|趋势|方向|空白)"
        r"(?:[和与及、].*)?$"
    ),
)

_GENERIC_TASK_TOPIC_VALUES = {
    "文献研究",
    "文献调研",
    "文献综述",
    "研究任务",
    "研究主题",
    "研究方法",
    "研究进展",
    "主要结论",
    "论文",
    "文献",
}


@dataclass(frozen=True)
class _ResolvedOutputPath:
    schema: dict[str, Any] | object
    terminal_is_array_element: bool


def _schema_placeholder(schema: dict[str, Any]) -> Any:
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    if "anyOf" in schema:
        candidates = [
            item
            for item in schema["anyOf"]
            if item.get("type") != "null"
        ]
        return _schema_placeholder(candidates[0]) if candidates else None
    schema_type = schema.get("type")
    if schema_type == "array":
        minimum = max(1, int(schema.get("minItems", 0)))
        item_schema = schema.get("items", {})
        placeholder = _schema_placeholder(item_schema)
        return [
            placeholder + index if isinstance(placeholder, int) else placeholder
            for index in range(minimum)
        ]
    if schema_type == "integer":
        return max(1, int(schema.get("minimum", 1)))
    if schema_type == "number":
        return max(1.0, float(schema.get("minimum", 1.0)))
    if schema_type == "boolean":
        return False
    if schema_type == "object":
        return {}
    minimum_length = max(1, int(schema.get("minLength", 1)))
    return "x" * minimum_length


def _dereference_schema(
    schema: dict[str, Any],
    root_schema: dict[str, Any],
) -> dict[str, Any]:
    current = schema
    visited: set[str] = set()
    while "$ref" in current:
        reference = current["$ref"]
        if (
            not isinstance(reference, str)
            or not reference.startswith("#/$defs/")
            or reference in visited
        ):
            return current
        visited.add(reference)
        definition_name = reference.removeprefix("#/$defs/")
        definition = root_schema.get("$defs", {}).get(definition_name)
        if not isinstance(definition, dict):
            return current
        current = definition
    return current


def _schema_variants(
    schema: dict[str, Any],
    root_schema: dict[str, Any],
) -> list[dict[str, Any]]:
    current = _dereference_schema(schema, root_schema)
    for keyword in ("anyOf", "oneOf"):
        variants = current.get(keyword)
        if isinstance(variants, list):
            expanded: list[dict[str, Any]] = []
            for variant in variants:
                if (
                    isinstance(variant, dict)
                    and variant.get("type") != "null"
                ):
                    expanded.extend(
                        _schema_variants(variant, root_schema)
                    )
            return expanded
    return [current]


def _schema_for_output_path(
    output_schema: dict[str, Any],
    output_key: str,
) -> _ResolvedOutputPath | None:
    segments = output_key.split(".")
    if segments and segments[0] == "data":
        segments = segments[1:]
    if not segments:
        return _ResolvedOutputPath(output_schema, False)

    current: list[tuple[dict[str, Any] | object, bool]] = [
        (output_schema, False)
    ]
    for segment in segments:
        resolved: list[tuple[dict[str, Any] | object, bool]] = []
        for schema, _ in current:
            if schema is _DYNAMIC_SCHEMA:
                resolved.append((_DYNAMIC_SCHEMA, False))
                continue
            for variant in _schema_variants(schema, output_schema):
                schema_type = variant.get("type")
                if schema_type == "array":
                    if not segment.isdigit():
                        continue
                    item_schema = variant.get("items")
                    if isinstance(item_schema, dict):
                        resolved.append((item_schema, True))
                    elif item_schema is True:
                        resolved.append((_DYNAMIC_SCHEMA, True))
                    continue
                if schema_type != "object":
                    continue
                properties = variant.get("properties", {})
                if (
                    isinstance(properties, dict)
                    and segment in properties
                    and isinstance(properties[segment], dict)
                ):
                    resolved.append((properties[segment], False))
                    continue
                additional = variant.get("additionalProperties")
                if additional is True:
                    resolved.append((_DYNAMIC_SCHEMA, False))
                elif isinstance(additional, dict):
                    resolved.append((additional, False))
        if not resolved:
            return None
        current = resolved

    for schema, terminal_is_array_element in current:
        if schema is _DYNAMIC_SCHEMA:
            return _ResolvedOutputPath(
                _DYNAMIC_SCHEMA,
                terminal_is_array_element,
            )
    if current:
        schema, terminal_is_array_element = current[0]
        return _ResolvedOutputPath(
            schema,
            terminal_is_array_element,
        )
    return None


def _validate_output_binding(
    node: PlannedNode,
    binding_name: str,
    binding: Any,
    source_node: PlannedNode,
    registry: ToolRegistry,
) -> NodeInputBinding:
    source_spec = registry.get(source_node.tool_name)
    source_schema = source_spec.output_schema.model_json_schema()
    resolved_path = _schema_for_output_path(
        source_schema,
        binding.output_key,
    )
    if resolved_path is None:
        raise PlanValidationError(
            f"Node {node.id} binding {binding_name!r} references "
            f"unknown output path {binding.output_key!r} for "
            f"{source_node.tool_name}.",
            code="AGENT_PLAN_UNKNOWN_OUTPUT_PATH",
            details={
                "node_id": node.id,
                "argument": binding_name,
                "source_node_id": source_node.id,
                "tool_name": source_node.tool_name,
                "output_key": binding.output_key,
            },
        )
    target_schema = resolved_path.schema
    if binding.max_items is None or target_schema is _DYNAMIC_SCHEMA:
        return binding
    target_is_array = any(
        variant.get("type") == "array"
        for variant in _schema_variants(target_schema, source_schema)
    )
    if target_is_array:
        return binding
    if resolved_path.terminal_is_array_element:
        return binding.model_copy(update={"max_items": None})
    raise PlanValidationError(
        f"Node {node.id} binding {binding_name!r} uses max_items, "
        f"but {binding.output_key!r} does not resolve to an array.",
        code="AGENT_PLAN_BINDING_MAX_ITEMS_NON_ARRAY",
        details={
            "node_id": node.id,
            "argument": binding_name,
            "source_node_id": source_node.id,
            "output_key": binding.output_key,
        },
    )


def _validated_parameters(node: PlannedNode, registry: ToolRegistry) -> None:
    spec = registry.get(node.tool_name)
    candidate_arguments = dict(node.arguments)
    properties = spec.input_schema.model_json_schema().get("properties", {})
    for target, binding in node.input_bindings.items():
        if target not in properties:
            raise PlanValidationError(
                f"节点 {node.id} 的数据绑定目标 {target!r} 不是工具输入参数。",
                code="AGENT_PLAN_UNKNOWN_BINDING_TARGET",
                details={"node_id": node.id, "target": target},
            )
        if target in candidate_arguments:
            raise PlanValidationError(
                f"节点 {node.id} 的参数 {target!r} 同时存在静态值和数据绑定。",
                code="AGENT_PLAN_BINDING_ARGUMENT_CONFLICT",
                details={"node_id": node.id, "target": target},
            )
        candidate_arguments[target] = _schema_placeholder(properties[target])
    try:
        registry.validate_arguments(node.tool_name, candidate_arguments)
        if node.failure_strategy == "fallback_tool" and node.fallback_tool:
            fallback_spec = registry.get(node.fallback_tool)
            if fallback_spec.side_effect != "read_only":
                raise ToolExecutionError(
                    "替代工具必须是只读工具。",
                    code="AGENT_PLAN_WRITE_TOOL_FORBIDDEN",
                    retryable=False,
                )
            registry.validate_arguments(
                node.fallback_tool,
                node.fallback_arguments,
            )
    except ToolExecutionError as exc:
        raise PlanValidationError(
            f"节点 {node.id} 的参数不合法。",
            code="AGENT_PLAN_INVALID_PARAMETERS",
            details={"node_id": node.id, "cause": exc.code},
        ) from exc


def _validate_dag(
    nodes: list[PlannedNode],
    existing_node_ids: set[str],
) -> None:
    node_ids = {node.id for node in nodes}
    adjacency: dict[str, list[str]] = {node.id: [] for node in nodes}
    incoming: Counter[str] = Counter()
    for node in nodes:
        for dependency in node.depends_on:
            if dependency == node.id:
                raise PlanValidationError(
                    f"节点 {node.id} 不能依赖自身。",
                    code="AGENT_PLAN_SELF_DEPENDENCY",
                )
            if dependency not in node_ids and dependency not in existing_node_ids:
                raise PlanValidationError(
                    f"节点 {node.id} 依赖不存在的节点 {dependency}。",
                    code="AGENT_PLAN_UNKNOWN_DEPENDENCY",
                )
            if dependency in node_ids:
                adjacency[dependency].append(node.id)
                incoming[node.id] += 1

    ready = [node_id for node_id in node_ids if incoming[node_id] == 0]
    visited = 0
    while ready:
        current = ready.pop()
        visited += 1
        for target in adjacency[current]:
            incoming[target] -= 1
            if incoming[target] == 0:
                ready.append(target)
    if visited != len(node_ids):
        raise PlanValidationError(
            "计划包含循环依赖。",
            code="AGENT_PLAN_CYCLE",
        )
    for node in nodes:
        for input_name, binding in node.input_bindings.items():
            if binding.source_node_id not in node_ids and binding.source_node_id not in existing_node_ids:
                raise PlanValidationError(
                    f"节点 {node.id} 的输入 {input_name} 引用了不存在的节点。",
                    code="AGENT_PLAN_UNKNOWN_INPUT_SOURCE",
                )
            if binding.source_node_id not in node.depends_on:
                raise PlanValidationError(
                    f"节点 {node.id} 的输入 {input_name} 必须同时声明依赖。",
                    code="AGENT_PLAN_INPUT_DEPENDENCY_REQUIRED",
                )


def validate_plan(
    plan: PlannerPlan,
    budget: AgentBudgetRequest,
    *,
    version: int,
    generated_by: str = "llm",
    registry: ToolRegistry = TOOL_REGISTRY,
    existing_nodes: list[PlannedNode] | None = None,
    edited_by_user: bool = False,
) -> ValidatedPlan:
    existing_nodes = existing_nodes or []
    existing_ids = {node.id for node in existing_nodes}
    all_nodes = [*existing_nodes, *plan.nodes]
    if len(all_nodes) > budget.max_nodes:
        raise PlanValidationError(
            f"计划节点数 {len(all_nodes)} 超过预算 {budget.max_nodes}。",
            code="AGENT_PLAN_NODE_BUDGET_EXCEEDED",
        )
    node_ids = [node.id for node in plan.nodes]
    if len(node_ids) != len(set(node_ids)):
        raise PlanValidationError(
            "计划节点 ID 必须唯一。",
            code="AGENT_PLAN_DUPLICATE_NODE_ID",
        )
    if existing_ids.intersection(node_ids):
        raise PlanValidationError(
            "重规划不能覆盖已持久化节点。",
            code="AGENT_PLAN_REPLAN_CONFLICT",
        )

    tool_counts = Counter(node.tool_name for node in all_nodes)
    for node in all_nodes:
        if node.failure_strategy == "fallback_tool" and node.fallback_tool:
            tool_counts[node.fallback_tool] += 1
    fallback_call_count = sum(
        node.failure_strategy == "fallback_tool"
        and node.fallback_tool is not None
        for node in all_nodes
    )
    arxiv_count = tool_counts.get("search_arxiv", 0)
    if arxiv_count > budget.max_arxiv_requests:
        raise PlanValidationError(
            f"计划中的 arXiv 请求数 {arxiv_count} 超过预算。",
            code="AGENT_PLAN_ARXIV_BUDGET_EXCEEDED",
        )
    if len(all_nodes) + fallback_call_count > budget.max_tool_calls:
        raise PlanValidationError(
            "计划最坏工具调用数 "
            f"{len(all_nodes) + fallback_call_count} 超过预算。",
            code="AGENT_PLAN_CALL_BUDGET_EXCEEDED",
        )
    llm_calls = 0
    nodes_by_id = {node.id: node for node in all_nodes}
    validated_nodes: list[PlannedNode] = []
    for node in plan.nodes:
        try:
            spec = registry.get(node.tool_name)
        except ToolExecutionError as exc:
            raise PlanValidationError(
                f"计划引用了未注册工具 {node.tool_name!r}。",
                code="AGENT_PLAN_UNREGISTERED_TOOL",
                details={"node_id": node.id, "tool_name": node.tool_name},
            ) from exc
        if spec.side_effect != "read_only":
            raise PlanValidationError(
                "自主计划只能包含只读工具。",
                code="AGENT_PLAN_WRITE_TOOL_FORBIDDEN",
            )
        llm_calls += spec.llm_calls_per_execution
        if node.failure_strategy == "fallback_tool" and node.fallback_tool:
            try:
                fallback_spec = registry.get(node.fallback_tool)
            except ToolExecutionError as exc:
                raise PlanValidationError(
                    f"计划引用了未注册替代工具 {node.fallback_tool!r}。",
                    code="AGENT_PLAN_UNREGISTERED_TOOL",
                    details={
                        "node_id": node.id,
                        "fallback_tool": node.fallback_tool,
                    },
                ) from exc
            if fallback_spec.side_effect != "read_only":
                raise PlanValidationError(
                    "计划中的替代工具必须是只读工具。",
                    code="AGENT_PLAN_WRITE_TOOL_FORBIDDEN",
                )
            llm_calls += fallback_spec.llm_calls_per_execution
        _validated_parameters(node, registry)
        normalized_bindings: dict[str, NodeInputBinding] = {}
        bindings_changed = False
        for binding_name, binding in node.input_bindings.items():
            source_node = nodes_by_id.get(binding.source_node_id)
            if source_node is not None:
                normalized_binding = _validate_output_binding(
                    node,
                    binding_name,
                    binding,
                    source_node,
                    registry,
                )
            else:
                normalized_binding = binding
            normalized_bindings[binding_name] = normalized_binding
            if normalized_binding != binding:
                bindings_changed = True
        if bindings_changed:
            node = node.model_copy(
                update={"input_bindings": normalized_bindings}
            )
        validated_nodes.append(node)
    for tool_name, count in tool_counts.items():
        spec = registry.get(tool_name)
        if count > spec.max_calls_per_run:
            raise PlanValidationError(
                f"工具 {tool_name} 的计划调用数超过单任务上限。",
                code="AGENT_PLAN_TOOL_LIMIT_EXCEEDED",
                details={
                    "tool_name": tool_name,
                    "count": count,
                    "max_calls_per_run": spec.max_calls_per_run,
                },
            )
    if llm_calls > budget.max_llm_calls:
        raise PlanValidationError(
            f"工具隐含 LLM 调用数 {llm_calls} 超过预算。",
            code="AGENT_PLAN_LLM_BUDGET_EXCEEDED",
        )
    _validate_dag(validated_nodes, existing_ids)
    return ValidatedPlan(
        version=version,
        topic=plan.analysis.topic,
        search_query=plan.analysis.search_query,
        research_question=plan.analysis.research_question,
        time_range=plan.analysis.time_range,
        analysis_dimensions=plan.analysis.analysis_dimensions,
        nodes=[*existing_nodes, *validated_nodes],
        generated_by=generated_by,
        edited_by_user=edited_by_user,
    )


def _looks_like_task_query(query: str) -> bool:
    return any(pattern.search(query) for pattern in _TASK_QUERY_PATTERNS)


def _trim_search_query(query: str) -> str:
    value = " ".join((query or "").split()).strip(
        " \t\r\n，,。；;：:、"
    )
    value = re.sub(r"\s*中的\s*", " ", value)
    value = re.sub(
        r"\s*(?:相关|有关)?(?:论文|文献|资料)\s*$",
        "",
        value,
    )
    value = " ".join(value.split()).strip(" \t\r\n，,。；;：:、")
    if len(value) > _SEARCH_QUERY_MAX_LENGTH:
        shortened = value[:_SEARCH_QUERY_MAX_LENGTH]
        if " " in shortened:
            shortened = shortened.rsplit(" ", 1)[0]
        value = shortened.strip(" \t\r\n，,。；;：:、")
    return value


def _trim_research_topic(value: str) -> str:
    topic = " ".join((value or "").split()).strip(
        " \t\r\n，,。；;：:、\"'“”‘’"
    )
    topic = re.sub(
        r"\s*(?:相关|有关)?(?:论文|文献|资料)\s*$",
        "",
        topic,
    )
    return " ".join(topic.split()).strip(
        " \t\r\n，,。；;：:、\"'“”‘’"
    )


def _looks_like_background_clause(value: str) -> bool:
    return any(
        pattern.search(value)
        for pattern in _BACKGROUND_CLAUSE_PATTERNS
    )


def _strip_research_task_tails(value: str) -> str:
    text = value
    for pattern in _SEARCH_QUERY_TAIL_PATTERNS:
        match = pattern.search(text)
        if match and match.start() > 0:
            text = text[:match.start()]
            break
    for pattern in _TOPIC_FACET_TAIL_PATTERNS:
        updated = pattern.sub("", text, count=1).strip()
        if updated != text:
            text = updated
            break
    return _trim_research_topic(text)


def _is_valid_research_topic(value: str) -> bool:
    if len(value) < 2 or len(value) > 200:
        return False
    if value in _GENERIC_TASK_TOPIC_VALUES:
        return False
    if _looks_like_background_clause(value):
        return False
    if _looks_like_task_query(value):
        return False
    if re.match(
        r"^(?:and\s+)?(?:summari[sz]e|review|compare|extract|report)\b",
        value,
        re.IGNORECASE,
    ):
        return False
    if re.fullmatch(
        r"[\W\d_]+",
        value,
        re.UNICODE,
    ):
        return False
    return True


def _strip_research_intent_leads(value: str) -> str:
    text = value.strip()
    changed = True
    while changed:
        changed = False
        for pattern in (
            *_RESEARCH_INTENT_LEAD_PATTERNS,
            *_SEARCH_QUERY_LEAD_PATTERNS,
        ):
            updated = pattern.sub("", text, count=1).strip()
            if updated != text:
                text = updated
                changed = True
                break
    return text


def _research_topic_candidates(goal: str) -> list[str]:
    normalized = " ".join((goal or "").split()).strip()
    if not normalized:
        return []
    candidates: list[str] = []
    for sentence in re.split(r"[。！？!?；;\n]+", normalized):
        sentence = re.sub(
            r"^\s*(?:\d+[.)、]|[（(]\s*\d+\s*[)）]|[-*•])\s*",
            "",
            sentence.strip(),
        )
        if not sentence:
            continue
        candidates.append(sentence)
        candidates.extend(
            clause.strip()
            for clause in re.split(r"[，,]", sentence)
            if clause.strip()
        )
    return candidates


def _extract_research_topic_from_goal(goal: str) -> str:
    """Extract the research subject without persona or task wrappers."""
    for raw in _research_topic_candidates(goal):
        if _looks_like_background_clause(raw):
            continue
        candidate = ""
        for pattern in _EXPLICIT_RESEARCH_TOPIC_PATTERNS:
            match = pattern.search(raw)
            if match is not None:
                candidate = match.group(1).strip()
                break
        if not candidate:
            candidate = _strip_research_intent_leads(raw)
        candidate = _strip_research_task_tails(candidate)
        if _is_valid_research_topic(candidate):
            return candidate
    return ""


def _compact_search_query(topic: str) -> str:
    query = _trim_research_topic(topic)
    query = re.sub(
        r"(?<=[A-Za-z0-9\u4e00-\u9fff])\s*"
        r"(?:中的|在|对于|关于|针对|以及|与|和|及)\s*"
        r"(?=[A-Za-z0-9\u4e00-\u9fff])",
        " ",
        query,
    )
    query = re.sub(r"\s*的\s*", " ", query)
    query = re.sub(
        r"\s+(?:and|in|for|of|on|with|about|to)\s+",
        " ",
        query,
        flags=re.IGNORECASE,
    )
    query = " ".join(query.split()).strip(
        " \t\r\n，,。；;：:、\"'“”‘’"
    )
    if len(query) > _SEARCH_QUERY_MAX_LENGTH:
        tokens = query.split()
        if len(tokens) == 1:
            return ""
        shortened: list[str] = []
        for token in tokens:
            if len(" ".join([*shortened, token])) > _SEARCH_QUERY_MAX_LENGTH:
                break
            shortened.append(token)
        query = " ".join(shortened)
    if (
        len(query) < 2
        or _looks_like_background_clause(query)
        or _looks_like_task_query(query)
    ):
        return ""
    return query


def _extract_search_query_from_goal(goal: str) -> str:
    topic = _extract_research_topic_from_goal(goal)
    return _compact_search_query(topic) if topic else ""


def _normalize_search_query(
    candidate: str | None,
    goal: str,
) -> str:
    normalized = _compact_search_query(
        _trim_research_topic(candidate or "")
    )
    if normalized:
        return normalized

    extracted = _extract_search_query_from_goal(goal)
    if extracted:
        return extracted

    return _UNRESOLVED_RESEARCH_TOPIC


def _prepare_plan_for_goal(
    plan: PlannerPlan,
    goal: str,
) -> PlannerPlan:
    """Attach a concise retrieval query without rewriting research metadata."""
    search_query = _normalize_search_query(
        plan.analysis.search_query,
        goal,
    )
    analysis = plan.analysis.model_copy(
        update={"search_query": search_query}
    )
    nodes: list[PlannedNode] = []
    for node in plan.nodes:
        arguments = dict(node.arguments)
        fallback_arguments = dict(node.fallback_arguments)
        if (
            node.tool_name == "search_local_papers"
            and "query" not in node.input_bindings
        ):
            arguments["query"] = search_query
        if node.fallback_tool == "search_local_papers":
            fallback_arguments["query"] = search_query
        nodes.append(
            node.model_copy(
                update={
                    "arguments": arguments,
                    "fallback_arguments": fallback_arguments,
                }
            )
        )
    return plan.model_copy(
        update={"analysis": analysis, "nodes": nodes}
    )


def _fallback_analysis(goal: str) -> PlannerAnalysis:
    normalized_goal = " ".join((goal or "").split()).strip()
    extracted_topic = _extract_research_topic_from_goal(
        normalized_goal
    )
    topic = extracted_topic or _UNRESOLVED_RESEARCH_TOPIC
    search_query = (
        _compact_search_query(extracted_topic)
        if extracted_topic
        else ""
    )
    return PlannerAnalysis(
        topic=topic,
        search_query=search_query or None,
        research_question=(
            f"围绕“{topic}”有哪些有可核验来源支持的研究发现、"
            "方法差异与研究空白？"
        ),
        time_range=None,
        analysis_dimensions=["研究问题", "方法", "结果", "局限"],
    )


def _initial_plan_budget(
    budget: AgentBudgetRequest,
) -> AgentBudgetRequest:
    """Leave one node slot available for a later controlled replan."""
    reserve = 1 if budget.max_nodes > 1 else 0
    initial_max_nodes = max(
        1,
        min(
            budget.max_nodes - reserve,
            budget.max_tool_calls,
        ),
    )
    if initial_max_nodes == budget.max_nodes:
        return budget
    return budget.model_copy(update={"max_nodes": initial_max_nodes})


def fallback_plan(
    goal: str,
    budget: AgentBudgetRequest | None = None,
) -> PlannerPlan:
    budget = budget or AgentBudgetRequest()
    initial_budget = _initial_plan_budget(budget)
    analysis = _fallback_analysis(goal)
    comparison_goal = bool(
        re.search(
            r"\u6bd4\u8f83|\u5bf9\u6bd4|compare|versus|\bvs\b",
            goal,
            re.IGNORECASE,
        )
    )
    candidates: list[PlannedNode] = [
        PlannedNode(
            id="search_local",
            tool_name="search_local_papers",
            arguments={
                "query": analysis.search_query or analysis.topic,
                "limit": 6,
            },
            depends_on=[],
            reason="使用现有混合检索寻找可定位页码和 Chunk 的本地全文证据。",
            completion_condition="返回本地全文证据及对应论文 ID。",
            retry_limit=1,
        )
    ]
    # The planner reserves one call for comparison (including one repair),
    # one call for the final report, and one call for plan generation.
    if comparison_goal and budget.max_llm_calls >= 4:
        candidates.append(
            PlannedNode(
                id="compare_local",
                tool_name="compare_papers",
                arguments={
                    "topic": analysis.topic,
                    "include_future_work": True,
                },
                depends_on=["search_local"],
                reason=(
                    "将全库检索得到的真实论文 ID 自动绑定到多论文比较工具，"
                    "避免手工填写或推测论文范围。"
                ),
                completion_condition="对命中的 2 至 5 篇真实本地论文完成证据比较。",
                retry_limit=0,
                input_bindings={
                    "paper_ids": {
                        "source_node_id": "search_local",
                        "output_key": "result_paper_ids",
                        "max_items": 5,
                    }
                },
            )
        )
        candidates.append(
            PlannedNode(
                id="draft_outline",
                tool_name="generate_research_outline",
                arguments={"topic": analysis.topic},
                depends_on=["compare_local"],
                reason="读取比较结果中的首篇真实本地论文 ID，生成可回溯证据大纲。",
                completion_condition="为比较命中论文生成带真实 Chunk 的证据大纲。",
                retry_limit=0,
                input_bindings={
                    "paper_id": {
                        "source_node_id": "compare_local",
                        "output_key": "selected_paper_ids.0",
                    }
                },
            )
        )
    else:
        candidates.append(
            PlannedNode(
                id="analyze_local",
                tool_name="analyze_paper_evidence",
                arguments={
                    "topic": analysis.topic[:200],
                    "focus_query": analysis.search_query or analysis.topic,
                    "include_future_work": True,
                },
                depends_on=["search_local"],
                reason=(
                    "先对语义确认的直接相关论文执行可追溯单篇分析；"
                    "语义判断不足时会退化为原文证据摘录，不强制多论文比较。"
                ),
                completion_condition=(
                    "返回真实论文、页码和 Chunk 引用；模型失败时保留"
                    "确定性原文证据。"
                ),
                retry_limit=0,
                input_bindings={
                    "paper_id": {
                        "source_node_id": "search_local",
                        "output_key": "result_paper_ids.0",
                    }
                },
            )
        )
    candidates.extend(
        [
            PlannedNode(
                id="paper_structure",
                tool_name="get_paper_structure",
                arguments={
                    "max_pages": 5,
                    "max_elements_per_page": 10,
                    "include_text": True,
                },
                depends_on=["search_local"],
                reason="读取首篇真实命中论文的页面和结构化元素。",
                completion_condition="返回真实页面、章节和 Chunk 关联。",
                retry_limit=0,
                input_bindings={
                    "paper_id": {
                        "source_node_id": "search_local",
                        "output_key": "result_paper_ids.0",
                    }
                },
            ),
            PlannedNode(
                id="inspect_library",
                tool_name="inspect_local_library",
                arguments={"query": "", "limit": 20},
                depends_on=[],
                reason="先确认本地论文库规模与可用状态，避免在空库上执行无效检索。",
                completion_condition="获得本地论文总数及可用论文元数据。",
                retry_limit=0,
            ),
            PlannedNode(
                id="verify_references",
                tool_name="get_verifiable_references",
                arguments={"paper_ids": []},
                depends_on=["inspect_library"],
                reason="读取现有 References 服务中可关联本地正文的引用元数据。",
                completion_condition="返回可核验或明确标记不可核验的参考文献。",
                retry_limit=0,
            ),
            PlannedNode(
                id="inspect_citation_graph",
                tool_name="get_citation_graph",
                arguments={"limit": 50, "min_citations": 0},
                depends_on=["inspect_library"],
                reason="读取现有本地引用图，帮助识别当前语料中的核心论文。",
                completion_condition="返回引用图节点与统计，不生成不存在的关系。",
                retry_limit=0,
            ),
            PlannedNode(
                id="inspect_knowledge_graph",
                tool_name="explore_knowledge_graph",
                arguments={"query": "", "limit": 100},
                depends_on=["search_local"],
                reason=(
                    "读取首篇真实命中论文周边的方法、数据集、结论与跨论文关系，"
                    "只接受带页码、Chunk 和证据文本的图谱边。"
                ),
                completion_condition="返回可定位证据的科研实体与关系子图。",
                retry_limit=0,
                input_bindings={
                    "paper_id": {
                        "source_node_id": "search_local",
                        "output_key": "result_paper_ids.0",
                    }
                },
            ),
        ]
    )
    nodes = candidates[:initial_budget.max_nodes]
    allowed_ids = {node.id for node in nodes}
    dependent_nodes = []
    for node in nodes:
        dependencies = [
            dependency
            for dependency in node.depends_on
            if dependency in allowed_ids
        ]
        bindings = {
            argument: binding
            for argument, binding in node.input_bindings.items()
            if binding.source_node_id in allowed_ids
        }
        if len(bindings) != len(node.input_bindings):
            continue
        dependent_nodes.append(
            node.model_copy(
                update={
                    "depends_on": dependencies,
                    "input_bindings": bindings,
                }
            )
        )
    return PlannerPlan(analysis=analysis, nodes=dependent_nodes)


def _extract_json(content: str) -> dict[str, Any]:
    return parse_json_object(content)


def _normalize_binding_dependencies(plan: PlannerPlan) -> PlannerPlan:
    nodes = []
    for node in plan.nodes:
        arguments = {
            name: value
            for name, value in node.arguments.items()
            if name not in node.input_bindings
        }
        dependencies = list(dict.fromkeys(
            [
                *node.depends_on,
                *(
                    binding.source_node_id
                    for binding in node.input_bindings.values()
                ),
            ]
        ))
        nodes.append(
            node.model_copy(
                update={
                    "depends_on": dependencies,
                    "arguments": arguments,
                }
            )
        )
    return plan.model_copy(update={"nodes": nodes})


class ResearchPlanner:
    def __init__(
        self,
        *,
        registry: ToolRegistry = TOOL_REGISTRY,
    ) -> None:
        self.registry = registry
        self.last_llm_calls_used = 0
        self.last_llm_diagnostics: dict[str, Any] | None = None
        self.last_raw_content: str | None = None
        self.last_replan_decision: dict[str, Any] | None = None

    def _tool_catalog(self) -> str:
        return json.dumps(
            [
                {
                    "name": spec.name,
                    "description": spec.description,
                    "input_schema": spec.input_schema.model_json_schema(),
                    "output_schema": spec.output_schema.model_json_schema(),
                    "binding_rule": (
                        "output_key must resolve against this tool's "
                        "output_schema; data. is an optional prefix for "
                        "business fields, and unknown fields are forbidden"
                    ),
                    "side_effect": spec.side_effect,
                    "max_calls_per_run": spec.max_calls_per_run,
                }
                for spec in self.registry.specs()
            ],
            ensure_ascii=False,
        )

    def create_plan(
        self,
        goal: str,
        budget: AgentBudgetRequest,
    ) -> ValidatedPlan:
        self.last_llm_calls_used = 0
        self.last_llm_diagnostics = None
        self.last_raw_content = None
        initial_budget = _initial_plan_budget(budget)
        if budget.max_llm_calls <= 0:
            return validate_plan(
                fallback_plan(goal, budget),
                initial_budget,
                version=1,
                generated_by="fallback",
                registry=self.registry,
            )
        response = None
        content: str | None = None
        try:
            settings = get_settings()
            client = get_llm_client()
            response = client.chat.completions.create(
                model=settings.llm_model_name,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是科研 Agent 的结构化 Planner。只能从给定工具白名单"
                            "中选择工具。不得输出 Python、SQL、函数名或 API 路径。"
                            "只返回合法 JSON。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"研究目标：{goal}\n\n"
                            f"预算：最多 {initial_budget.max_nodes} 个节点、"
                            f"{budget.max_tool_calls} 次工具调用、"
                            f"{budget.max_arxiv_requests} 次 arXiv 请求。\n\n"
                            f"工具目录：{self._tool_catalog()}\n\n"
                            "请识别主题、核心研究问题、时间范围和分析维度，并生成"
                            "具有明确依赖的 DAG。节点 arguments 必须符合对应 Schema。"
                            "analysis.search_query 必须是简短、可直接用于论文检索的"
                            "主题词，只包含研究对象、方法名或核心术语；不得包含编号"
                            "任务、操作要求、页码要求或完整研究目标。"
                            "search_local_papers.arguments.query 必须使用该简短检索词，"
                            "不得复制完整 goal 或 research_question。"
                            "需要前序输出时使用 input_bindings，格式为"
                            '{"目标参数":{"source_node_id":"前序节点",'
                            '"output_key":"data.字段或数组.索引","max_items":5}}；'
                            "source_node_id 必须同时出现在 depends_on。"
                            "多论文比较应从 search_local_papers 的 result_paper_ids 绑定"
                            "最多 5 篇真实论文；运行时只会把语义判断为直接相关的"
                            "论文送入 compare_papers。若研究问题较窄、只需一篇"
                            "论文，或语义判断只确认一篇直接相关资料，应安排 "
                            "analyze_paper_evidence 单篇分析，不得强制多论文比较。"
                            "后续大纲可从比较或单篇分析结果的 "
                            "selected_paper_ids.0 绑定真实 paper_id。"
                            "最终报告应面向初学者，先解释核心概念，再按主题组织"
                            "证据、共同点、差异、局限和研究方向，并区分论文明确"
                            "结论与 Agent 归纳。"
                            "每个节点必须说明执行理由和完成条件。优先使用本地全文，"
                            "仅在需要时使用 arXiv。输出结构："
                            '{"analysis":{"topic":"...","search_query":"...",'
                            '"research_question":"...","time_range":null,'
                            '"analysis_dimensions":["..."]},'
                            '"nodes":[{"id":"node_id","tool_name":"...",'
                            '"arguments":{},"input_bindings":{},"depends_on":[],"reason":"...",'
                            '"completion_condition":"...","retry_limit":1}]}'
                        ),
                    },
                ],
                temperature=0,
                response_format={"type": "json_object"},
                timeout=60,
            )
            self.last_llm_calls_used = 1
            content = response_content(response)
            self.last_raw_content = content
            plan = _prepare_plan_for_goal(
                _normalize_binding_dependencies(
                    PlannerPlan.model_validate(_extract_json(content))
                ),
                goal,
            )
            return validate_plan(
                plan,
                initial_budget,
                version=1,
                generated_by="llm",
                registry=self.registry,
            )
        except Exception as exc:
            first_failure_kind = (
                "plan_validation_error"
                if isinstance(exc, PlanValidationError)
                else (
                    exc.kind
                    if isinstance(exc, LLMJSONError)
                    else (
                        "schema_validation_error"
                        if isinstance(exc, ValidationError)
                        else classify_llm_exception(exc)
                    )
                )
            )
            first_diagnostic = safe_diagnostics(
                stage="planner",
                attempt=self.last_llm_calls_used or 1,
                content=self.last_raw_content or content,
                finish_reason=finish_reason(response),
                failure_kind=first_failure_kind,
                error=exc,
            )
            if isinstance(exc, PlanValidationError):
                first_diagnostic["error_code"] = exc.code
                first_diagnostic["error"] = str(exc)
            if (
                isinstance(
                    exc,
                    (
                        LLMJSONError,
                        ValidationError,
                        PlanValidationError,
                    ),
                )
                and content
                and budget.max_llm_calls >= 4
            ):
                try:
                    self.last_llm_calls_used = 2
                    repair_constraints = (
                        f"Original research goal: {goal}\n"
                        f"Current initial plan node budget: "
                        f"{initial_budget.max_nodes} nodes "
                        "(one node slot remains reserved for controlled "
                        "replan).\n"
                        f"Other budgets: {budget.max_tool_calls} tool calls, "
                        f"{budget.max_arxiv_requests} arXiv requests.\n"
                        "Registered tools and schemas:\n"
                        f"{self._tool_catalog()}\n"
                        "Planning constraints: return one PlannerPlan JSON "
                        "object; use only registered read-only tools; keep "
                        "arguments valid for their input schemas; use an "
                        "acyclic dependency graph; every binding source must "
                        "be declared in depends_on; every output_key must "
                        "resolve against its source tool output schema and "
                        "respect the binding type rules."
                    )
                    if isinstance(exc, PlanValidationError):
                        repair_constraints += (
                            "\nValidation error code: "
                            f"{exc.code}\n"
                            f"Validation error: {exc}\n"
                            "Validation error details: "
                            f"{json.dumps(exc.details, ensure_ascii=False)}"
                            "\nRepair the original invalid plan so that it "
                            "passes the same complete validation. Do not "
                            "bypass node, tool, LLM, arXiv, DAG, parameter, "
                            "or binding constraints."
                        )
                    else:
                        repair_constraints += (
                            "\nPreserve the requested research goal and "
                            "every existing node. Keep only registered "
                            "tool names and valid binding sources."
                        )
                    repair_response = client.chat.completions.create(
                        model=settings.llm_model_name,
                        messages=repair_messages(
                            invalid_content=content,
                            schema_text=json.dumps(
                                PlannerPlan.model_json_schema(),
                                ensure_ascii=False,
                            ),
                            instruction=repair_constraints,
                        ),
                        temperature=0,
                        response_format={"type": "json_object"},
                        timeout=30,
                    )
                    response = repair_response
                    repaired_content = response_content(repair_response)
                    self.last_raw_content = repaired_content
                    repaired_plan = _prepare_plan_for_goal(
                        _normalize_binding_dependencies(
                            PlannerPlan.model_validate(
                                _extract_json(repaired_content)
                            )
                        ),
                        goal,
                    )
                    validated = validate_plan(
                        repaired_plan,
                        initial_budget,
                        version=1,
                        generated_by="llm",
                        registry=self.registry,
                    )
                    self.last_llm_diagnostics = {
                        "stage": "planner",
                        "attempts": [
                            first_diagnostic,
                            safe_diagnostics(
                                stage="planner",
                                attempt=2,
                                content=repaired_content,
                                finish_reason=finish_reason(response),
                                failure_kind="repair_succeeded",
                            ),
                        ],
                        "repaired": True,
                    }
                    return validated
                except Exception as repair_exc:
                    repair_failure_kind = (
                        "plan_validation_error"
                        if isinstance(repair_exc, PlanValidationError)
                        else (
                            repair_exc.kind
                            if isinstance(repair_exc, LLMJSONError)
                            else (
                                "schema_validation_error"
                                if isinstance(
                                    repair_exc,
                                    ValidationError,
                                )
                                else classify_llm_exception(repair_exc)
                            )
                        )
                    )
                    repair_diagnostic = safe_diagnostics(
                        stage="planner",
                        attempt=2,
                        content=self.last_raw_content,
                        finish_reason=finish_reason(response),
                        failure_kind=repair_failure_kind,
                        error=repair_exc,
                    )
                    if isinstance(repair_exc, PlanValidationError):
                        repair_diagnostic["error_code"] = repair_exc.code
                        repair_diagnostic["error"] = str(repair_exc)
                    self.last_llm_diagnostics = {
                        "stage": "planner",
                        "attempts": [
                            first_diagnostic,
                            repair_diagnostic,
                        ],
                        "repaired": False,
                        "fallback_used": True,
                    }
                    exc = repair_exc
            failure_kind = (
                "plan_validation_error"
                if isinstance(exc, PlanValidationError)
                else (
                    exc.kind
                    if isinstance(exc, LLMJSONError)
                    else (
                        "schema_validation_error"
                        if isinstance(exc, ValidationError)
                        else classify_llm_exception(exc)
                    )
                )
            )
            if self.last_llm_diagnostics is None:
                failure_diagnostic = safe_diagnostics(
                    stage="planner",
                    attempt=self.last_llm_calls_used or 1,
                    content=self.last_raw_content or content,
                    finish_reason=finish_reason(response),
                    failure_kind=failure_kind,
                    error=exc,
                )
                if isinstance(exc, PlanValidationError):
                    failure_diagnostic["error_code"] = exc.code
                    failure_diagnostic["error"] = str(exc)
                self.last_llm_diagnostics = failure_diagnostic
            self.last_llm_diagnostics["fallback_used"] = True
            fallback = fallback_plan(goal, budget)
            return validate_plan(
                fallback,
                initial_budget,
                version=1,
                generated_by="fallback",
                registry=self.registry,
            )

    def controlled_replan(
        self,
        existing: ValidatedPlan,
        *,
        budget: AgentBudgetRequest,
        source_node_id: str,
        result: dict[str, Any],
    ) -> ValidatedPlan | None:
        self.last_replan_decision = None
        existing_tools = {node.tool_name for node in existing.nodes}
        result_count = int(result.get("result_count") or 0)
        paper_ids = [
            int(item)
            for item in result.get("result_paper_ids", [])
            if isinstance(item, int) and item > 0
        ]
        relevance_summary = result.get("relevance_summary")
        if (
            isinstance(relevance_summary, dict)
            and relevance_summary.get("method") == "deepseek_batch"
        ):
            counts = relevance_summary.get("counts")
            if not isinstance(counts, dict):
                counts = relevance_summary
            if "direct" in counts:
                result_count = int(counts.get("direct") or 0)
                paper_ids = [
                    int(item)
                    for item in result.get(
                        "relevant_paper_ids",
                        [],
                    )
                    if isinstance(item, int) and item > 0
                ]
        search_query = " ".join(
            (existing.search_query or existing.topic or "").split()
        )[:200]
        if result_count < 2:
            if "search_arxiv" in existing_tools:
                self.last_replan_decision = {
                    "accepted": False,
                    "action": "none",
                    "reason": (
                        "计划中已经包含 search_arxiv，无需追加重复外部检索。"
                    ),
                    "error_category": "external_search_already_planned",
                    "external_search_requested": False,
                    "external_search_query": None,
                }
                return None
            if len(search_query) < 2:
                self.last_replan_decision = {
                    "accepted": False,
                    "action": "none",
                    "reason": (
                        "缺少可用于外部检索的研究主题，未触发 arXiv。"
                    ),
                    "error_category": "external_search_query_missing",
                    "external_search_requested": False,
                    "external_search_query": None,
                }
                return None
            nodes = [
                PlannedNode(
                    id="dynamic_external_search",
                    tool_name="search_arxiv",
                    arguments={
                        "query": search_query,
                        "field": "all",
                        "page": 1,
                        "page_size": 5,
                        "sort_by": "relevance",
                        "sort_order": "descending",
                    },
                    depends_on=[source_node_id],
                    reason=(
                        f"本地检索仅返回 {result_count} 条全文证据，按运行时条件"
                        "追加一次受控 arXiv 摘要检索。"
                    ),
                    completion_condition="获得外部题录与摘要，或明确记录外部搜索失败。",
                    retry_limit=1,
                )
            ]
            replan_reason = "本地全文证据不足，追加外部摘要搜索。"
            action = "external_search"
        elif result_count >= 2 and paper_ids and "generate_research_outline" not in existing_tools:
            nodes = [
                PlannedNode(
                    id="dynamic_outline",
                    tool_name="generate_research_outline",
                    arguments={
                        "paper_id": paper_ids[0],
                        "topic": existing.topic[:200],
                    },
                    depends_on=[source_node_id],
                    reason=(
                        f"本地检索已获得 {len(paper_ids)} 篇论文的证据，"
                        f"针对 paper_id={paper_ids[0]} 追加证据化大纲。"
                    ),
                    completion_condition="获得与真实 Chunk 关联的大纲证据。",
                    retry_limit=0,
                )
            ]
            replan_reason = "本地证据达到阈值，针对实际命中的论文追加证据大纲。"
            action = "outline"
        else:
            self.last_replan_decision = {
                "accepted": False,
                "action": "none",
                "reason": (
                    "本地证据或现有计划不满足追加研究节点的条件。"
                ),
                "error_category": "replan_not_applicable",
                "external_search_requested": False,
                "external_search_query": None,
            }
            return None

        plan = PlannerPlan(
            analysis=PlannerAnalysis(
                topic=existing.topic,
                search_query=existing.search_query,
                research_question=existing.research_question,
                time_range=existing.time_range,
                analysis_dimensions=existing.analysis_dimensions,
            ),
            nodes=nodes,
        )
        try:
            validated = validate_plan(
                plan,
                budget,
                version=existing.version + 1,
                generated_by="controlled_replan",
                registry=self.registry,
                existing_nodes=existing.nodes,
            )
        except PlanValidationError as exc:
            self.last_replan_decision = {
                "accepted": False,
                "action": action,
                "reason": str(exc),
                "error_category": exc.code,
                "external_search_requested": action == "external_search",
                "external_search_query": (
                    search_query
                    if action == "external_search"
                    else None
                ),
            }
            return None
        self.last_replan_decision = {
            "accepted": True,
            "action": action,
            "reason": replan_reason,
            "error_category": None,
            "external_search_requested": action == "external_search",
            "external_search_query": (
                search_query if action == "external_search" else None
            ),
        }
        return validated

    @staticmethod
    def replan_reason(
        existing: ValidatedPlan,
        *,
        source_node_id: str,
        result: dict[str, Any],
    ) -> str:
        result_count = int(result.get("result_count") or 0)
        relevance_summary = result.get("relevance_summary")
        if (
            isinstance(relevance_summary, dict)
            and relevance_summary.get("method") == "deepseek_batch"
        ):
            counts = relevance_summary.get("counts")
            if not isinstance(counts, dict):
                counts = relevance_summary
            if "direct" in counts:
                result_count = int(counts.get("direct") or 0)
        if result_count < 2:
            return (
                f"节点 {source_node_id} 仅返回 {result_count} 条全文证据，"
                "触发一次外部摘要检索。"
            )
        return (
            f"节点 {source_node_id} 返回 {result_count} 条全文证据，"
            "基于真实命中论文追加证据大纲。"
        )
