"""
compiler/semantic/header_validator.py
Validates .h header files for illegal DSL content (process, hardware primitives,
register assignments, etc.) that should only appear in .c files.

Unsupported statements are extracted as fragments for preservation in
generated_unsupported_header_fragments.h rather than being silently dropped.
"""

from __future__ import annotations

import re
from typing import List, Dict, Tuple, Optional

from compiler.utils.diagnostics import Diagnostic


# ======================================================================
# UnsupportedFragment — represents a statement in .h that cannot be compiled
# ======================================================================

class UnsupportedFragment:
    """A fragment of .h source that is not supported in header files.

    These are extracted and preserved as comments in generated output.
    """
    __slots__ = (
        'source_file', 'start_line', 'end_line',
        'reason', 'original_text', 'category',
    )

    def __init__(
        self,
        source_file: str,
        start_line: int,
        end_line: int,
        reason: str,
        original_text: str,
        category: str,
    ) -> None:
        self.source_file = source_file
        self.start_line = start_line
        self.end_line = end_line
        self.reason = reason
        self.original_text = original_text
        self.category = category

    def to_dict(self) -> dict:
        return {
            'source_file': self.source_file,
            'start_line': self.start_line,
            'end_line': self.end_line,
            'reason': self.reason,
            'original_text': self.original_text,
            'category': self.category,
        }

    def __repr__(self) -> str:
        return (f"UnsupportedFragment({self.source_file}:{self.start_line}-{self.end_line}, "
                f"category={self.category})")


# ======================================================================
# Category mapping: pattern kind → human-readable category name
# ======================================================================

_CATEGORY_MAP: Dict[str, str] = {
    "register_assignment": "register_assignment",
    "bit_concat": "bit_concat",
}
# Fallback: kind=None patterns map to category by keyword

_PATTERN_CATEGORY: Dict[str, str] = {
    "process": "process",
    "Delay": "hardware_primitive",
    "send": "hardware_primitive",
    "Replace": "hardware_primitive",
    "Insert": "hardware_primitive",
    "remove": "hardware_primitive",
    "Enqueue": "hardware_primitive",
    "update": "hardware_primitive",
    "while": "control_flow",
    "for": "control_flow",
    "if": "control_flow",
    "switch": "control_flow",
}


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
    # Register/table field assignment
    (r'\b(Ds[A-Za-z0-9_]*)\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*=', ".h 文件中不允许出现寄存器赋值", "register_assignment"),
    # Bit concat assignment: xxx[hi:lo] = { ... }
    (r'\b(\w+)\s*\[\s*(\d+)\s*:\s*(\d+)\s*\]\s*=\s*\{', ".h 文件中不允许出现 bit concat 赋值", "bit_concat"),
    # While/for/if/switch statements
    (r'^\s*(while|for|if|switch)\s*\(', ".h 文件中不允许出现流程控制语句", None),
]


def _strip_comments(line: str) -> str:
    """Remove // and /* */ comments from a line, preserving string literals roughly."""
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
            break
        elif not in_string and not in_char and ch == '/' and i + 1 < len(line) and line[i + 1] == '*':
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
    if stripped.startswith('#'):
        return False
    if re.match(r'^\s*(typedef|extern|struct|enum|union|process)\s', stripped):
        return False
    if re.search(r'\)\s*\{', stripped):
        if re.match(r'^\s*(if|while|for|switch|process)\s*\(', stripped):
            return False
        return True
    return False


def _determine_category(pattern: str, kind: Optional[str], clean_line: str) -> str:
    """Determine the human-readable category for a forbidden pattern match."""
    if kind and kind in _CATEGORY_MAP:
        return _CATEGORY_MAP[kind]
    # Try to match against known keywords
    for kw, cat in _PATTERN_CATEGORY.items():
        if re.search(r'\b' + re.escape(kw) + r'\b', pattern, re.IGNORECASE):
            return cat
    # Generic fallbacks
    if re.search(r'\bprocess\b', clean_line):
        return "process"
    if re.search(r'\b(Delay|send|Replace|Insert|remove|Enqueue|update)\b', clean_line):
        return "hardware_primitive"
    if re.search(r'\b(while|for|if|switch)\s*\(', clean_line):
        return "control_flow"
    return "unsupported_statement"


def _extract_multiline_statement(
    lines: List[str], start_idx: int, raw_lines: List[str]
) -> Tuple[int, str]:
    """Extract a full multi-line statement starting at start_idx.

    For process/function definitions: captures from the opening line
    through the matching closing brace.
    For simple statements: captures the current line.
    For bit concat with braces: captures until matching }.

    Returns (end_line_1based, original_text).
    """
    raw = raw_lines[start_idx].rstrip('\n\r')

    # Detect if this is a brace-opening construct
    stripped = _strip_comments(raw).strip()

    is_process = bool(re.match(r'^\s*process\s', stripped))
    is_func = bool(_is_function_definition(raw))
    is_brace_block = bool(re.search(r'\{', stripped)) and (is_process or is_func or
        re.search(r'^\s*(if|while|for|switch)\s*\(', stripped))

    if not is_brace_block:
        # Simple single-line or multi-line concat
        # For bit concat like `xxx[31:0] = { \n 16'h0, \n 16'h1 \n };`
        if '{' in stripped and '}' not in stripped:
            brace_count = stripped.count('{') - stripped.count('}')
            end_idx = start_idx
            for j in range(start_idx + 1, len(raw_lines)):
                rj = raw_lines[j].rstrip('\n\r')
                brace_count += rj.count('{') - rj.count('}')
                end_idx = j
                if brace_count <= 0:
                    break
            text_lines = [raw_lines[i].rstrip('\n\r') for i in range(start_idx, end_idx + 1)]
            return end_idx + 1, '\n'.join(text_lines)
        return start_idx + 1, raw

    # Multi-line brace block: track brace depth
    brace_count = stripped.count('{') - stripped.count('}')
    end_idx = start_idx
    for j in range(start_idx + 1, len(raw_lines)):
        rj_raw = raw_lines[j]
        rj_clean = _strip_comments(rj_raw)
        brace_count += rj_clean.count('{') - rj_clean.count('}')
        end_idx = j
        if brace_count <= 0:
            break

    text_lines = [raw_lines[i].rstrip('\n\r') for i in range(start_idx, end_idx + 1)]
    return end_idx + 1, '\n'.join(text_lines)


def validate_headers(
    header_paths: List[str]
) -> Tuple[List[Diagnostic], List[UnsupportedFragment]]:
    """Validate all .h header files for illegal content.

    Args:
        header_paths: List of paths to .h files.

    Returns:
        Tuple of (fatal_errors, unsupported_fragments).
        - fatal_errors: Diagnostic objects for truly fatal issues (file read errors).
        - unsupported_fragments: UnsupportedFragment objects for statements
          that cannot be compiled but are preserved for user review.
    """
    fatal_errors: List[Diagnostic] = []
    fragments: List[UnsupportedFragment] = []

    for hpath in header_paths:
        try:
            with open(hpath, 'r', encoding='utf-8') as f:
                lines = f.readlines()
        except Exception as e:
            fatal_errors.append(Diagnostic(
                severity="error",
                message=f"无法读取 header 文件：{e}",
                file=hpath,
            ))
            continue

        fname = hpath
        in_block_comment = False
        in_struct = False
        brace_depth = 0
        # Track processed lines to avoid duplicate fragments
        processed_until: int = 0

        for line_no, raw_line in enumerate(lines, 1):
            line_idx = line_no - 1

            # Skip already-processed multi-line blocks
            if line_idx < processed_until:
                continue

            stripped_raw = raw_line.strip()

            # Handle multi-line block comments
            if in_block_comment:
                if '*/' in raw_line:
                    in_block_comment = False
                continue
            if '/*' in raw_line and '*/' not in raw_line:
                in_block_comment = True
                comment_start = raw_line.index('/*')
                raw_line = raw_line[:comment_start]
            elif '/*' in raw_line and '*/' in raw_line:
                raw_line = re.sub(r'/\*.*?\*/', '', raw_line)

            # Remove // comments
            clean = _strip_comments(raw_line).strip()

            # Skip empty lines and preprocessor directives
            if not clean or clean.startswith('#'):
                continue

            # Track struct/typedef context (allowed in .h)
            if re.match(r'^\s*(typedef\s+)?struct\s', clean):
                in_struct = True
                brace_depth = clean.count('{') - clean.count('}')
                continue
            if in_struct:
                brace_depth += clean.count('{') - clean.count('}')
                if brace_depth <= 0:
                    in_struct = False
                continue

            # ── Check forbidden patterns ──
            matched = False
            for pattern, msg_template, kind in _FORBIDDEN_PATTERNS:
                match = re.search(pattern, clean)
                if match:
                    col = match.start() + 1
                    if kind == "register_assignment":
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

                    category = _determine_category(pattern, kind, clean)

                    # Extract the full multi-line statement
                    end_line, original_text = _extract_multiline_statement(
                        lines, line_idx, lines
                    )
                    processed_until = end_line  # 0-based, so next line_idx to skip

                    fragment = UnsupportedFragment(
                        source_file=fname,
                        start_line=line_no,
                        end_line=end_line,
                        reason=msg,
                        original_text=original_text,
                        category=category,
                    )
                    fragments.append(fragment)
                    matched = True
                    break  # One match per line group

            if matched:
                continue

            # Check for C function definition (not caught by patterns above)
            if _is_function_definition(clean):
                func_match = re.match(r'^\s*(?:\w+\s+)*(\w+)\s*\(', clean)
                func_name = func_match.group(1) if func_match else "unknown"
                col = func_match.start(1) + 1 if func_match else 1

                end_line, original_text = _extract_multiline_statement(
                    lines, line_idx, lines
                )
                processed_until = end_line

                fragment = UnsupportedFragment(
                    source_file=fname,
                    start_line=line_no,
                    end_line=end_line,
                    reason=f".h 文件中不允许出现 C 函数定义 {func_name}",
                    original_text=original_text,
                    category="function_body",
                )
                fragments.append(fragment)

        # ── After normal scanning: detect truncated / malformed statements ──
        _check_truncated_statements(hpath, lines, fatal_errors, fragments)

    return fatal_errors, fragments


def _check_truncated_statements(
    hpath: str, lines: List[str],
    fatal_errors: List[Diagnostic],
    fragments: List[UnsupportedFragment],
) -> None:
    """Detect truncated or malformed statements that were not caught above.

    These are fatal header errors — the file is syntactically broken.
    """
    fname = hpath
    in_block_comment = False
    in_struct = False
    brace_depth = 0

    for line_no, raw_line in enumerate(lines, 1):
        line_idx = line_no - 1
        stripped = raw_line.strip()

        # Skip block comments
        if in_block_comment:
            if '*/' in raw_line:
                in_block_comment = False
            continue
        if '/*' in raw_line and '*/' not in raw_line:
            in_block_comment = True
            continue
        if '/*' in raw_line:
            raw_line = re.sub(r'/\*.*?\*/', '', raw_line)

        # Remove // comments
        clean = _strip_comments(raw_line).strip()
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
            continue

        # Detect truncated statement: line ends with identifier( but no ) and no {
        # e.g., "illegal_func("
        if re.match(r'^[A-Za-z_]\w*\s*\(\s*$', clean):
            # Truncated function call / definition
            diag = Diagnostic(
                severity="error",
                phase="Phase 1.1: Header Check",
                error_code="E_HEADER_SYNTAX",
                message=f".h 文件存在未闭合或截断语句：{clean}",
                file=fname,
                line=line_no,
                column=1,
                source_line=raw_line.rstrip(),
                hint="语句括号未闭合，可能是编辑截断",
            )
            fatal_errors.append(diag)
            fragments.append(UnsupportedFragment(
                source_file=fname,
                start_line=line_no,
                end_line=line_no,
                reason=".h 文件存在未闭合或截断语句",
                original_text=raw_line.rstrip(),
                category="truncated_statement",
            ))
            continue

        # Detect unbalanced parentheses on a single line
        open_parens = clean.count('(')
        close_parens = clean.count(')')
        if open_parens != close_parens and not clean.endswith('{'):
            # Could be truncated; check if it looks like a statement start
            if re.match(r'^[A-Za-z_]\w*\s*\(', clean):
                diag = Diagnostic(
                    severity="error",
                    phase="Phase 1.1: Header Check",
                    error_code="E_HEADER_SYNTAX",
                    message=f".h 文件存在括号不匹配语句：{clean[:60]}",
                    file=fname,
                    line=line_no,
                    column=1,
                    source_line=raw_line.rstrip(),
                    hint=f"开括号 {open_parens} 个，闭括号 {close_parens} 个",
                )
                fatal_errors.append(diag)
                fragments.append(UnsupportedFragment(
                    source_file=fname,
                    start_line=line_no,
                    end_line=line_no,
                    reason=".h 文件存在括号不匹配语句",
                    original_text=raw_line.rstrip(),
                    category="truncated_statement",
                ))

    # ── Check for unmatched braces at end of file ──
    total_open = sum(l.count('{') - l.count('}') for l in lines
                     if not l.strip().startswith('#'))
    if total_open != 0 and not in_struct:
        diag = Diagnostic(
            severity="error",
            phase="Phase 1.1: Header Check",
            error_code="E_HEADER_SYNTAX",
            message=f".h 文件大括号不匹配（净开 {total_open} 个）",
            file=fname,
            line=len(lines),
            column=1,
            hint="可能存在未闭合的 struct/process/function 定义",
        )
        fatal_errors.append(diag)
