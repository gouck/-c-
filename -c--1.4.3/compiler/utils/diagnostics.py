"""
compiler/utils/diagnostics.py
Unified Diagnostic structure for compiler errors and warnings.
"""

from dataclasses import dataclass, field
from typing import Optional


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
