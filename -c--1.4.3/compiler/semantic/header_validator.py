"""
compiler/semantic/header_validator.py
Validates .h header files for illegal DSL content (process, hardware primitives,
register assignments, etc.) that should only appear in .c files.
"""

from __future__ import annotations

import re
from typing import List, Dict

from compiler.utils.diagnostics import Diagnostic


# Patterns that are FORBIDDEN in .h files
# Each tuple: (regex, error_message_template, kind)
# kind: None (generic), "register_assignment", "bit_concat"
_FORBIDDEN_PATTERNS: List[tuple] = [
    (r'\bprocess\s+\w+\s*\(', ".h 文件中不允许出现 process 语句", None),
    (r'\bDelay\s*\(', ".h 文件中不允许出现硬件原语 Delay", None),
    (r'\bsend\s+\w', ".h 文件中不允许出现硬件原语 send", None),
    (r'\bReplace\s+Packet', ".h 文件中不允许出现硬件原语 Replace", None),
    (r'\bInsert\s+\w', ".h 文件中不允许出现硬件原语 Insert", None),
    (r'\bremove\s+Packet', ".h 文件中不允许出现硬件原语 remove", None),
    (r'\bEnqueue\s+\w', ".h 文件中不允许出现硬件原语 Enqueue", None),
    (r'\bupdate\s+\w+\s+using\b', ".h 文件中不允许出现硬件原语 update", None),
    # Register/table field assignment: captures DsXXX.field
    (r'\b(Ds[A-Za-z0-9_]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*=', ".h 文件中不允许出现寄存器赋值", "register_assignment"),
    # Bit concat assignment: xxx[hi:lo] = { ... }
    (r'\b(\w+)\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*=\s*\{', ".h 文件中不允许出现 bit concat 赋值", "bit_concat"),
    # While/for/if/switch statements (at line start, not function declarations)
    (r'^\s*(while|for|if|switch)\s*\(', ".h 文件中不允许出现流程控制语句", None),
]


def _strip_comments(line: str) -> str:
    """Remove // and /* */ comments from a line, preserving string literals roughly."""
    # Remove // comments
    in_string = False
    in_char = False
    result = []
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == '"' and (i == 0 or line[i - 1] != '\\'):
            in_string = not in_string
            result.append(ch)
        elif ch == "'" and (i == 0 or line[i - 1] != '\\'):
            in_char = not in_char
            result.append(ch)
        elif not in_string and not in_char and ch == '/' and i + 1 < len(line) and line[i + 1] == '/':
            break  # Rest of line is comment
        elif not in_string and not in_char and ch == '/' and i + 1 < len(line) and line[i + 1] == '*':
            # Block comment — skip until */
            i += 2
            while i < len(line):
                if line[i] == '*' and i + 1 < len(line) and line[i + 1] == '/':
                    i += 2
                    break
                i += 1
            continue
        else:
            result.append(ch)
        i += 1
    return ''.join(result)


def _is_function_definition(line: str) -> bool:
    """Check if a line looks like a C function definition (has ) followed by {)."""
    stripped = _strip_comments(line).strip()
    # Skip preprocessor lines
    if stripped.startswith('#'):
        return False
    # Skip typedef/struct/enum/extern/process
    if re.match(r'^\s*(typedef|extern|struct|enum|union|process)\s', stripped):
        return False
    # A function definition has ')' followed by '{' with optional whitespace
    if re.search(r'\)\s*\{', stripped):
        # But skip if it's something like 'if (...)', 'while (...)', 'for (...)'
        if re.match(r'^\s*(if|while|for|switch|process)\s*\(', stripped):
            return False
        return True
    return False


def validate_headers(header_paths: List[str]) -> List[Diagnostic]:
    """Validate all .h header files for illegal content.

    Args:
        header_paths: List of paths to .h files.

    Returns:
        List of Diagnostic objects for all found violations.
    """
    errors: List[Diagnostic] = []

    for hpath in header_paths:
        try:
            with open(hpath, 'r', encoding='utf-8') as f:
                lines = f.readlines()
        except Exception as e:
            errors.append(Diagnostic(
                severity="error",
                message=f"无法读取 header 文件：{e}",
                file=hpath,
            ))
            continue

        fname = hpath  # Use full path for display
        in_block_comment = False
        # Keep track of struct/typedef context
        in_struct = False
        brace_depth = 0

        for line_no, raw_line in enumerate(lines, 1):
            # Handle multi-line block comments
            stripped_raw = raw_line.strip()

            if in_block_comment:
                if '*/' in raw_line:
                    in_block_comment = False
                continue
            if '/*' in raw_line and '*/' not in raw_line:
                in_block_comment = True
                # Still check the part before /*
                comment_start = raw_line.index('/*')
                raw_line = raw_line[:comment_start]
            elif '/*' in raw_line and '*/' in raw_line:
                # Single-line block comment — remove it
                raw_line = re.sub(r'/\*.*?\*/', '', raw_line)

            # Remove // comments
            clean = _strip_comments(raw_line).strip()

            # Skip empty lines and preprocessor directives
            if not clean or clean.startswith('#'):
                continue

            # Track struct/typedef context
            if re.match(r'^\s*(typedef\s+)?struct\s', clean):
                in_struct = True
                brace_depth = clean.count('{') - clean.count('}')
                continue
            if in_struct:
                brace_depth += clean.count('{') - clean.count('}')
                if brace_depth <= 0:
                    in_struct = False
                continue  # Allow struct body content

            # ── Check forbidden patterns ──
            for pattern, msg_template, kind in _FORBIDDEN_PATTERNS:
                match = re.search(pattern, clean)
                if match:
                    col = match.start() + 1
                    if kind == "register_assignment":
                        # Extract DsPort.aft from captured groups
                        reg_name = match.group(1)
                        field_name = match.group(2)
                        msg = f"{msg_template} {reg_name}.{field_name}"
                    elif kind == "bit_concat":
                        var_name = match.group(1)
                        hi = match.group(2)
                        lo = match.group(3)
                        msg = f"{msg_template} {var_name}[{hi}:{lo}]"
                    else:
                        msg = msg_template
                    errors.append(Diagnostic(
                        severity="error",
                        message=msg,
                        file=fname,
                        line=line_no,
                        column=col,
                        source_line=raw_line.rstrip(),
                    ))
                    break  # One error per line is enough

            # Check for C function definition (not caught by patterns above)
            if _is_function_definition(clean):
                # Extract function name
                func_match = re.match(r'^\s*(?:\w+\s+)*(\w+)\s*\(', clean)
                func_name = func_match.group(1) if func_match else "unknown"
                col = func_match.start(1) + 1 if func_match else 1
                errors.append(Diagnostic(
                    severity="error",
                    message=f".h 文件中不允许出现 C 函数定义 {func_name}",
                    file=fname,
                    line=line_no,
                    column=col,
                    source_line=raw_line.rstrip(),
                ))

    return errors
