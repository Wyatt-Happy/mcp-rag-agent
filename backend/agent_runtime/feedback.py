"""Closed, language-neutral receipts. Never pass provider prose to a status channel."""
from typing import Any

# phase -> public role, minimum and maximum count, localized receipt.
_PHASES = {
    "plan": ("orchestrator", 2, 32767, "已拆成 {count} 项，先处理条件齐备的部分。"),
    "compare": ("orchestrator", 0, 0, "我会分别核对资料，再整理差异。"),
    "inspect": ("orchestrator", 0, 0, "我在核对这项任务需要的信息。"),
    "direct": ("orchestrator", 0, 0, "我在整理答复。"),
    "inventory": ("orchestrator", 0, 0, "我会按文件分批整理，每批附上对应出处。"),
    "lookup": ("orchestrator", 0, 0, "我会先核对可用资料，再根据原文回答。"),
    "reuse": ("orchestrator", 0, 0, "我会重新核对上一轮用到的资料。"),
    "recall": ("orchestrator", 0, 0, "我在核对之前的提问。"),
    "resume": ("orchestrator", 0, 0, "已收到补充，继续处理这一项。"),
    "continue_work": ("orchestrator", 0, 0, "从上次中断的地方继续。"),
    "followup": ("orchestrator", 0, 0, "根据前面的查询结果，正在补查关联信息。"),
    "mixed": ("orchestrator", 0, 0, "这次需要结合多种来源，我会分别核对。"),
    "evidence": ("document", 1, 1000000, "已核验 {count} 段可引用的原文。"),
    "empty": ("document", 0, 0, "这次检索没有找到匹配的原文。"),
    "unavailable": ("document", 0, 0, "本次资料检索未能完成。"),
    "conflict": ("verify", 0, 0, "资料之间存在差异，需要分别说明。"),
    "missing": ("orchestrator", 0, 0, "还缺少必要条件，已暂缓这一项。"),
    "partial": ("orchestrator", 0, 0, "已确认部分结果，其余内容等待补充。"),
    "done": ("orchestrator", 0, 0, "已完成这一项。"),
    "blocked": ("orchestrator", 0, 0, "前置任务尚无可用结果，已暂缓这一项。"),
    "tool_ok": ("mcp", 0, 0, "已收到业务工具返回的结果。"),
    "tool_empty": ("mcp", 0, 0, "业务工具未查到匹配的记录。"),
    "tool_failed": ("mcp", 0, 0, "本次业务查询未取得可用结果。"),
    "no_live_read": ("orchestrator", 0, 0, "本轮没有匹配的实时查询入口。"),
    "web": ("web", 1, 1000000, "已取得 {count} 条公开搜索结果，尚需核对。"),
    "web_failed": ("web", 0, 0, "这次公开搜索未取得可用结果。"),
    "review": ("orchestrator", 1, 8, "首次检索未命中，正在同一范围内换个角度补查。"),
    "supplement": ("document", 1, 16, "还有 {count} 份指定资料缺少原文，正在单独补查。"),
    "gap": ("document", 1, 16, "仍有 {count} 份指定资料未取得可核对的原文。"),
    "summary": ("orchestrator", 1, 32767, "正在汇总前面 {count} 项的结果。"),
    "check": ("verify", 0, 0, "正在对照原问题核对各项结果。"),
    "adjust": ("orchestrator", 0, 0, "上一项发现了新线索，已调整下一步查询。"),
    "add": ("orchestrator", 0, 0, "有一项要求还缺依据，已安排补查。"),
    "unresolved": ("verify", 0, 0, "仍有内容未能核实，已保留可确认的结果。"),
}
_DEGRADED = {"empty", "unavailable", "conflict", "missing", "partial", "blocked", "gap",
             "tool_empty", "tool_failed", "web_failed", "no_live_read", "unresolved"}
_UNITS = {"files": ("document", "份文件"), "rows": ("verify", "行数据"),
          "pages": ("document", "页原文"), "items": ("orchestrator", "项记录")}
PUBLIC_STAGES = frozenset(_UNITS)


def to_activity(payload: object, sequence: int) -> dict[str, Any] | None:
    if (type(payload) is not dict or type(sequence) is not int or not 1 <= sequence < 2**53
            or set(payload) not in ({"phase", "count"}, {"phase", "count", "task_id"},
                                    {"phase", "count", "total", "task_id"})):
        return None
    phase, count, task = payload["phase"], payload["count"], payload.get("task_id")
    if type(phase) is not str or type(count) is not int:
        return None
    if "task_id" in payload and (type(task) is not int or not 1 <= task <= 32767):
        return None
    if phase in _UNITS:
        total = payload.get("total")
        if type(total) is not int or not 0 < count <= total < 2**53:
            return None
        role, unit = _UNITS[phase]
        label = f"已处理 {count}/{total} {unit}。"
    else:
        if phase not in _PHASES or "total" in payload:
            return None
        role, minimum, maximum, label = _PHASES[phase]
        if not minimum <= count <= maximum:
            return None
    return {"action_id": f"report:{sequence}", "kind": "narration", "role": role,
            "label": (f"第 {task} 项，" if task else "") + label.format(count=count),
            "status": "degraded" if phase in _DEGRADED else "completed",
            **({"task_id": task} if task is not None else {})}


def milestone(phase: str, count: int = 0, task_id: int | None = None, *, total: int | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"phase": phase, "count": count}
    if task_id is not None:
        payload["task_id"] = task_id
    if total is not None:
        payload["total"] = total
    if to_activity(payload, 1) is None:
        raise ValueError("Invalid milestone")
    return payload


def tool_phase(status: str) -> str:
    return ("tool_ok" if status == "ok" else "tool_empty" if status in {"no_record", "not_found"}
            else "tool_failed")
