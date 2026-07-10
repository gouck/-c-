"""
compiler/utils/diagnostics.py
Unified Diagnostic structure for compiler errors and warnings.
"""

from dataclasses import dataclass, field
from typing import Optional, List, Tuple


@dataclass
class Diagnostic:
    """A single compiler diagnostic (error/warning/note).

    Carries optional source location so that error reports can show
    the exact file, line, column, and a source-line excerpt with a
    caret marker.
    """
    severity: str                # "error", "warning", "note"
    message: str                 # Human-readable message
    file: str = ""               # Source file path (or basename)
    line: int = 0                # 1-based line number; 0 = unknown
    column: int = 0              # 1-based column number; 0 = unknown
    source_line: str = ""        # The actual source line text (for display)
    hint: str = ""               # Optional hint / suggestion
    phase: str = ""              # Compiler phase where the error occurred
    error_code: str = ""         # Machine-readable error code (e.g., E_CODEGEN_INTERNAL)
    traceback_text: str = ""     # Internal Python traceback for unknown exceptions

    def has_location(self) -> bool:
        return self.line > 0

    def format_location(self) -> str:
        """Return a GCC-style location prefix like 'file.c:12:5:'."""
        parts = []
        if self.file:
            parts.append(self.file)
        if self.line > 0:
            parts.append(str(self.line))
            if self.column > 0:
                parts.append(str(self.column))
        if not parts:
            return ""
        return ":".join(parts) + ":"

    def format_full(self, with_source: bool = True) -> str:
        """Return a full human-readable diagnostic string."""
        lines = []
        loc = self.format_location()
        if loc:
            lines.append(loc)
        prefix = "  "
        if self.error_code:
            lines.append(f"{prefix}{self.severity} [{self.error_code}]: {self.message}")
        else:
            lines.append(f"{prefix}{self.severity}: {self.message}")
        if with_source and self.source_line:
            lines.append(f"  {self.source_line}")
            if self.column > 0:
                indent = "  " + " " * (self.column - 1)
                lines.append(f"{indent}^")
        if self.hint:
            lines.append(f"  hint: {self.hint}")
        return "\n".join(lines)

    def to_log_entry(self, index: int = 1) -> str:
        """Return a compact representation for error log files."""
        parts = [f"  [{index}] {self.message}"]
        if self.has_location():
            loc = self.format_location()
            if loc:
                parts.append(f"       位置：{loc}")
        if self.source_line:
            parts.append(f"       源码：{self.source_line}")
        if self.hint:
            parts.append(f"       提示：{self.hint}")
        return "\n".join(parts)

    def to_log_entry_full(self, index: int = 1) -> str:
        """Full log entry with all fields (for internal errors)."""
        lines = [f"[{index}]"]
        if self.phase:
            lines.append(f"    Phase    : {self.phase}")
        if self.has_location():
            lines.append(f"    Location : {self.format_location().rstrip(':')}")
        lines.append(f"    Severity : {self.severity}")
        if self.error_code:
            lines.append(f"    Code     : {self.error_code}")
        lines.append(f"    Message  : {self.message}")
        if self.source_line:
            lines.append(f"")
            lines.append(f"    Source:")
            lines.append(f"        {self.source_line}")
            if self.column > 0:
                indent = "        " + " " * (self.column - 1)
                lines.append(f"{indent}^")
        if self.hint:
            lines.append(f"")
            lines.append(f"    Hint:")
            lines.append(f"        {self.hint}")
        if self.traceback_text:
            lines.append(f"")
            lines.append(f"    Internal traceback:")
            for tb_line in self.traceback_text.strip().split('\n'):
                lines.append(f"        {tb_line}")
        return "\n".join(lines)


class DiagnosticError(Exception):
    """Exception wrapping a Diagnostic for structured error reporting.

    Raising DiagnosticError allows the pipeline to catch it and
    produce a well-formatted error log with source locations.
    """
    def __init__(self, diagnostic: Diagnostic, original: Optional[Exception] = None):
        super().__init__(str(diagnostic.message))
        self.diagnostic = diagnostic
        self.original = original


def diag_error(msg: str, file: str = "", line: int = 0, column: int = 0,
               source_line: str = "", hint: str = "") -> Diagnostic:
    """Convenience factory for an error diagnostic."""
    return Diagnostic("error", msg, file, line, column, source_line, hint)


def diag_warning(msg: str, file: str = "", line: int = 0, column: int = 0,
                 source_line: str = "", hint: str = "") -> Diagnostic:
    """Convenience factory for a warning diagnostic."""
    return Diagnostic("warning", msg, file, line, column, source_line, hint)


# ======================================================================
# Source-line lookup helper
# ======================================================================

# Module-level cache: (filepath, line_no) → source_line_text
_source_line_cache: dict = {}


def get_source_line(filepath: str, line_no: int) -> str:
    """Read a single line from *filepath* at 1-based *line_no*.

    Results are cached so repeated lookups are fast.
    """
    if not filepath or line_no <= 0:
        return ""
    key = (filepath, line_no)
    if key in _source_line_cache:
        return _source_line_cache[key]
    try:
        with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
            for i, ln in enumerate(f, 1):
                if i == line_no:
                    _source_line_cache[key] = ln.rstrip('\n\r')
                    return _source_line_cache[key]
    except OSError:
        pass
    _source_line_cache[key] = ""
    return ""


# ======================================================================
# FailedStatement — captures complete failed source statement
# ======================================================================

@dataclass
class FailedStatement:
    """A complete source statement that caused a compilation failure.

    Extracted from the original source file with surrounding context.
    """
    index: int = 0
    phase: str = ""
    error_code: str = ""
    category: str = ""
    source_file: str = ""
    line: int = 0
    column: int = 0
    end_line: int = 0
    reason: str = ""
    statement_text: str = ""       # 提取的完整失败语句
    pointer_line: str = ""         # ^ 指针行（可选）
    fragment_path: str = ""        # 片段文件相对路径
    fatal: bool = True


def extract_failed_statement(
    source_file: str,
    line: int,
    column: int = 0,
    mode: str = "auto",
    end_line: int = 0,
    extra_context: int = 2,
) -> Tuple[str, str]:
    """Extract the complete failed source statement from a file.

    Args:
        source_file: Path to the source file.
        line: 1-based error line.
        column: 1-based error column (for pointer).
        mode: "lexer_error" | "parser_error" | "semantic_error" |
              "header_syntax_error" | "codegen_error" | "auto"
        end_line: If > 0, the known end line of the statement.
        extra_context: Lines of context above/below for truncated cases.

    Returns:
        (statement_text, pointer_line) tuple.
        pointer_line has '^' at the column position.
    """
    if not source_file or line <= 0:
        return ("", "")

    try:
        with open(source_file, 'r', encoding='utf-8', errors='replace') as f:
            all_lines = f.readlines()
    except OSError:
        return ("", "")

    num_lines = len(all_lines)
    if num_lines == 0:
        return ("", "")

    line_idx = max(0, min(line - 1, num_lines - 1))

    # ── Build pointer line ──
    pointer = ""
    if 0 < column <= 120:
        raw = all_lines[line_idx].rstrip('\n\r')
        pointer = ' ' * (column - 1) + '^'

    # ── If end_line is known, extract that range ──
    if end_line > 0 and end_line >= line:
        end_idx = max(line_idx, min(end_line - 1, num_lines - 1))
        stmt_lines = [all_lines[i].rstrip('\n\r') for i in range(line_idx, end_idx + 1)]
        return ('\n'.join(stmt_lines), pointer)

    # ── Mode-specific extraction ──
    if mode in ("lexer_error", "parser_error", "header_syntax_error", "auto"):
        # Try to find enclosing block (process/function/if/while/for)
        start_idx = line_idx
        brace_depth = 0
        # Scan upward to find block start
        for i in range(line_idx, -1, -1):
            stripped = all_lines[i].strip()
            brace_depth += stripped.count('}') - stripped.count('{')
            if brace_depth > 0 and i < line_idx:
                start_idx = i
                brace_depth = 0
                break
            if re.match(r'^\s*(process|void|\w+\s+\w+\s*\(|if|while|for|switch)\b', stripped):
                start_idx = i
                break

        # Scan downward to find block end
        end_idx = line_idx
        brace_count = 0
        found_open = False
        for i in range(start_idx, num_lines):
            stripped = all_lines[i].strip()
            brace_count += stripped.count('{') - stripped.count('}')
            if brace_count > 0:
                found_open = True
            if found_open and brace_count <= 0 and i > line_idx:
                end_idx = i
                break
            if not found_open and ';' in stripped and i >= line_idx:
                end_idx = i
                break

        # If no block end found, use context
        if end_idx <= line_idx and mode in ("parser_error", "auto"):
            ctx_start = max(0, line_idx - extra_context)
            ctx_end = min(num_lines - 1, line_idx + extra_context)
            stmt_lines = [all_lines[i].rstrip('\n\r') for i in range(ctx_start, ctx_end + 1)]
            return ('\n'.join(stmt_lines), pointer)

        stmt_lines = [all_lines[i].rstrip('\n\r') for i in range(start_idx, end_idx + 1)]
        return ('\n'.join(stmt_lines), pointer)

    # ── semantic_error / codegen_error: extract single statement to ; ──
    if mode in ("semantic_error", "codegen_error"):
        # Find statement start (look backward for {, }, ; or line start)
        start_idx = line_idx
        for i in range(line_idx, -1, -1):
            stripped = all_lines[i].strip()
            if any(stripped.endswith(c) for c in ('{', '}', ';')) or not stripped:
                start_idx = i + 1
                break
        # Ensure start doesn't go past line_idx
        start_idx = min(start_idx, line_idx)

        # Find statement end (look forward for ; or })
        end_idx = line_idx
        for i in range(line_idx, num_lines):
            stripped = all_lines[i].strip()
            if stripped.endswith(';') or stripped.endswith('{') or stripped.endswith('}'):
                end_idx = i
                break
        # If no end found, use context
        if end_idx <= line_idx:
            end_idx = min(num_lines - 1, line_idx + 3)

        stmt_lines = [all_lines[i].rstrip('\n\r') for i in range(start_idx, end_idx + 1)]
        return ('\n'.join(stmt_lines), pointer)

    # Fallback: single line
    raw = all_lines[line_idx].rstrip('\n\r')
    return (raw, pointer)


# Import re at bottom to avoid circular issues
import re
