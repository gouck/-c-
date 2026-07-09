"""
compiler/utils/semantic_status.py
Semantic status record for tracking "weak semantics" (extern, comment-only,
hardware primitives) during compilation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List


@dataclass
class SemanticStatusRecord:
    """A record of a "weak semantic" construct in the generated code.

    These are constructs that produce valid C but have no real behavioral
    model — they are extern declarations, comment-only statements, or
    hardware primitives preserved as comments.
    """
    kind: str             # external_function | comment_statement | hardware_primitive
    name: str             # short identifier (function name, primitive name)
    source_file: str = ""       # original DSL file
    source_line: int = 0        # original DSL line
    source_col: int = 0         # original DSL column
    source_text: str = ""       # original DSL text
    output_file: str = ""       # generated C file
    output_line: int = 0        # line number in generated C file
    generated_code: str = ""    # the generated C code line(s)
    status: str = ""            # human-readable status description
    user_action: str = ""       # what the user should do

    _KIND_LABELS = {
        "external_function": "外部函数声明 external_function",
        "comment_statement": "注释保留语句 comment_statement",
        "hardware_primitive": "硬件/包原语 hardware_primitive",
    }

    _STATUS_MESSAGES = {
        "external_function": "extern 声明；编译器不生成函数体",
        "comment_statement": "仅保留为注释；不执行真实操作",
        "hardware_primitive": "仅保留为注释；不执行真实硬件行为",
    }

    _USER_ACTIONS = {
        "external_function": "如需链接/运行，请在外部 C 文件或库中提供实现",
        "comment_statement": "如需行为模型，请手写 C 实现或扩展 compiler/codegen",
        "hardware_primitive": "如需运行级仿真，请补充硬件行为模型",
    }


def format_semantic_status_log(records: List[SemanticStatusRecord],
                                output_dir: str = "",
                                timestamp: str = "") -> str:
    """Format a list of SemanticStatusRecord into a human-readable log file.

    Returns the complete log text.
    """
    from datetime import datetime as _dt
    if not timestamp:
        timestamp = _dt.now().strftime("%Y-%m-%d %H:%M:%S")

    lines: List[str] = []
    lines.append("=" * 50)
    lines.append(" 8m Compiler 语义状态日志")
    lines.append("=" * 50)
    lines.append(f"时间：{timestamp}")
    if output_dir:
        lines.append(f"输出目录：{output_dir}")
    lines.append("")

    if not records:
        lines.append("（无弱语义 / 占位语义记录）")
        lines.append("")
        return "\n".join(lines)

    # Group by kind
    from collections import OrderedDict
    grouped: "OrderedDict[str, list]" = OrderedDict()
    kind_order = ["external_function", "comment_statement", "hardware_primitive"]
    for k in kind_order:
        grouped[k] = []
    for r in records:
        if r.kind not in grouped:
            grouped[r.kind] = []
        grouped[r.kind].append(r)

    for kind, recs in grouped.items():
        if not recs:
            continue
        label = SemanticStatusRecord._KIND_LABELS.get(kind, kind)
        lines.append("-" * 50)
        lines.append(f" {label}")
        lines.append("-" * 50)

        for i, r in enumerate(recs, 1):
            lines.append(f"[{i}] {r.name}")
            if r.source_file or r.source_line:
                loc = f"{r.source_file}"
                if r.source_line:
                    loc += f":{r.source_line}"
                    if r.source_col:
                        loc += f":{r.source_col}"
                lines.append(f"    原始位置：{loc}")
            if r.source_text:
                lines.append(f"    原始语句：{r.source_text}")
            if r.output_file or r.output_line:
                oloc = f"{r.output_file}"
                if r.output_line:
                    oloc += f":{r.output_line}"
                lines.append(f"    生成位置：{oloc}")
            if r.generated_code:
                lines.append(f"    生成代码：{r.generated_code}")
            status = r.status or SemanticStatusRecord._STATUS_MESSAGES.get(kind, "")
            if status:
                lines.append(f"    当前状态：{status}")
            action = r.user_action or SemanticStatusRecord._USER_ACTIONS.get(kind, "")
            if action:
                lines.append(f"    用户动作：{action}")
            lines.append("")

    return "\n".join(lines)
