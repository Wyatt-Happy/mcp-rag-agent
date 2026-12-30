"""Check the bundled runtime and the workspace's Python calls without importing either."""
from __future__ import annotations

import ast
import hashlib
import inspect
import json
import tomllib
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
PACKAGE = BACKEND / "agent_runtime"
ENTRYPOINTS = {
    "__init__", "capabilities", "catalog", "dispatch", "evidence", "execution", "feedback",
    "indexing", "mcp", "service", "web", "web_research", "web_document", "workspace_answer", "workspace_graph",
    "workspace_plan", "workspace_turn", "workspace_compare", "workspace_stream",
    "workspace_delivery", "workspace_verification", "quantity_rules", "conversation_recall",
}

# Includes functions re-exported through the conversation and agent modules.
HOST_CALLS = {
    "workspace_plan": ("plan_schema", "plan_prompt", "choose_structured_plan", "parse_plan"),
    "conversation_recall": ("needs_lookup", "lookup_request", "read_lookup", "requested_positions",
                            "select_request", "history_context", "first_mention", "follows_mention",
                            "addressed_messages", "digest_request", "occurrence_note", "reference_context"),
    "workspace_graph": ("run_understanding_graph", "run_task_graph", "missing_versions"),
    "workspace_turn": ("enrich_prompt", "final_goal", "reserve_summary", "summary_inputs"),
    "workspace_delivery": ("stage_inputs", "review_prompt", "next_step"),
    "quantity_rules": ("relation_question", "relation_operations", "relation_issues", "checked_unit_rate"),
    "workspace_verification": ("calculation_question", "checked_operations", "checked_reference", "stage_context",
                               "audit_issues", "audit_question", "revision_question", "present_equations",
                               "continuation_choice", "continuation_question"),
    "workspace_stream": ("continuation_prompt",),
    "workspace_answer": ("intent_prompt", "parse_intent", "mixed_answer_prompt", "claims_for",
                         "retain_verified_measurements"),
    "feedback": ("milestone", "tool_phase"),
    "answer_review": ("body_focus", "discussion_review", "calendar_interval", "publication_gap", "publication_note"),
    "web_sources": ("public_topic_parts", "public_search_notice", "search_approved", "uncovered_topic"),
    "web_research": ("concise_topic", "research", "calendar_dates"),
    "web_pages": ("read_page", "read_batch"),
}


def imports(data: bytes, filename: str) -> set[str]:
    """Collect relative imports, including optional and function-local imports."""
    required = set()
    for node in ast.walk(ast.parse(data, filename=filename)):
        if isinstance(node, ast.ImportFrom) and node.level == 1:
            if node.module:
                required.add(node.module.split(".")[0])
            else:
                required.update(alias.name for alias in node.names)
    return required


def signature(args: ast.arguments) -> inspect.Signature:
    """Reconstruct the binding rules without evaluating defaults or annotations."""
    param = inspect.Parameter
    positional = args.posonlyargs + args.args
    required = len(positional) - len(args.defaults)
    params = [param(arg.arg, param.POSITIONAL_ONLY if index < len(args.posonlyargs)
                    else param.POSITIONAL_OR_KEYWORD, default=param.empty if index < required else None)
              for index, arg in enumerate(positional)]
    if args.vararg:
        params.append(param(args.vararg.arg, param.VAR_POSITIONAL))
    params.extend(param(arg.arg, param.KEYWORD_ONLY, default=param.empty if default is None else None)
                  for arg, default in zip(args.kwonlyargs, args.kw_defaults))
    if args.kwarg:
        params.append(param(args.kwarg.arg, param.VAR_KEYWORD))
    return inspect.Signature(params)


def verify_host_calls(files: dict[str, bytes]) -> int:
    contracts = {}
    for module, names in HOST_CALLS.items():
        filename = f"{module}.py"
        tree = ast.parse(files[filename], filename=filename)
        definitions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
        for name in names:
            if name not in definitions:
                raise SystemExit(f"Missing synchronous function {module}.{name}")
            contracts[name] = (module, signature(definitions[name].args))

    seen = set()
    for path in ("conversation/services.py", "conversation/history_lookup.py",
                 "agents/web_search_agent.py", "conversation/answer_generation.py"):
        tree = ast.parse((BACKEND / path).read_bytes(), filename=path)
        seen.update(verify_calls_in(tree, path, contracts))

    # read_batch calls the supplied reader with different arguments for index and detail pages.
    pages = ast.parse(files["web_pages.py"], filename="web_pages.py")
    batch = next(node for node in pages.body if isinstance(node, ast.FunctionDef) and node.name == "read_batch")
    if verify_calls_in(batch, "web_pages.py", {"fetch": contracts["read_page"]}):
        seen.add("read_page")
    unused = contracts.keys() - seen
    if unused:
        raise SystemExit("Review missing host calls: " + ", ".join(sorted(unused)))
    return len(seen)


def verify_calls_in(tree: ast.AST, path: str, contracts: dict[str, tuple[str, inspect.Signature]]) -> set[str]:
    seen = set()
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
        if name not in contracts:
            continue
        module, target = contracts[name]
        try:
            if name == "read_batch":
                fetch = next((k.value for k in call.keywords if k.arg == "fetch"), None)
                if not isinstance(fetch, ast.Name) or fetch.id != "read_page":
                    raise TypeError("review the fetch callback before changing the page reader")
            if any(isinstance(arg, ast.Starred) for arg in call.args) or any(k.arg is None for k in call.keywords):
                raise TypeError("dynamic argument expansion requires contract review")
            target.bind(*call.args, **{k.arg: k.value for k in call.keywords})
        except TypeError as exc:
            raise SystemExit(f"{path}:{call.lineno} cannot call {module}.{name}: {exc}") from exc
        seen.add(name)
    return seen


def main() -> None:
    lock = json.loads((BACKEND / "agent-runtime.lock.json").read_text(encoding="utf-8"))
    package = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))
    if (lock["module"] != PACKAGE.name or lock["algorithm"] != "sha256"
            or lock["version"] != package["project"]["version"]):
        raise SystemExit("Runtime manifest does not match the package metadata")

    files = {p.name: p.read_bytes().replace(b"\r\n", b"\n") for p in PACKAGE.glob("*.py")}
    expected = lock["files"]
    mismatches = set(files) ^ set(expected)
    required = set(ENTRYPOINTS) | set(HOST_CALLS)
    for name, data in files.items():
        if hashlib.sha256(data).hexdigest() != expected.get(name):
            mismatches.add(name)
        required.update(imports(data, name))
    mismatches.update(f"{module}.py" for module in required if f"{module}.py" not in files)
    if mismatches:
        raise SystemExit("Missing, unexpected or modified modules: " + ", ".join(sorted(mismatches)))
    checked = verify_host_calls(files)
    print(f"Verified {len(files)} runtime modules and calls to {checked} functions.")


if __name__ == "__main__":
    main()
