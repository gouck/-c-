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
        """Return a full human-readable diagnostic string.

        Example output:
            file.c:12:5:
              bit concat width mismatch: lhs width=32, rhs width=36
              test1[31:0] = { testa[5:0], 2'b0 };
              ^
        """
        lines = []
        loc = self.format_location()
        if loc:
            lines.append(loc)
        lines.append(f"  {self.severity}: {self.message}")
        if with_source and self.source_line:
            lines.append(f"  {self.source_line}")
            if self.column > 0:
                # Build a caret line: spaces + ^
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


def diag_error(msg: str, file: str = "", line: int = 0, column: int = 0,
               source_line: str = "", hint: str = "") -> Diagnostic:
    """Convenience factory for an error diagnostic."""
    return Diagnostic("error", msg, file, line, column, source_line, hint)


def diag_warning(msg: str, file: str = "", line: int = 0, column: int = 0,
                 source_line: str = "", hint: str = "") -> Diagnostic:
    """Convenience factory for a warning diagnostic."""
    return Diagnostic("warning", msg, file, line, column, source_line, hint)
