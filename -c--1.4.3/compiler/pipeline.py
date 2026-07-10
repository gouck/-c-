"""
compiler/pipeline.py
Compilation pipeline orchestrator for the 8m compiler.

Coordinates the six compilation phases:
    Phase 1 – Lexing (tab_lexer + pseudoc_lexer)
    Phase 2 – Parsing (regmap_parser + pseudo-C parser)
    Phase 3 – Semantic analysis (symbol table + type checking)
    Phase 4 – IR generation (占位)
    Phase 5 – Optimization (占位)
    Phase 6 – Code generation (C)
"""

from __future__ import annotations

import os
import re
import sys
import glob as _glob
from datetime import datetime
from typing import Dict, List, Optional

from compiler.lexer.tab_lexer import TabLexer
from compiler.lexer.pseudoc_lexer import PseudoCLexer, TokenType
from compiler.parser.regmap_parser import RegMapParser
from compiler.parser.pseudoc_parser import PseudoCParser, ParseError
from compiler.parser.ast_nodes import TranslationUnit, PseudoCModel, RegMapDef, SourceUnit, ProjectAST, FieldAccessExpr


class CompilationError(Exception):
    """Raised when compilation cannot proceed (validation errors, etc.)."""
    pass
from compiler.semantic.symbol_table import SymbolTable, SymbolTableBuilder
from compiler.semantic.type_checker import analyze
from compiler.codegen.cpp_reg_driver_gen import CRegDriverGenerator
from compiler.codegen.c_codegen import CCodeGenerator
from compiler.utils.diagnostics import Diagnostic, DiagnosticError, get_source_line


# ======================================================================
# 命名工具函数
# ======================================================================

def _file_stem(path: str) -> str:
    """Extract basename without extension."""
    import re
    name = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r'[^a-zA-Z0-9_]', '_', name)


# ======================================================================
# CompilerPipeline
# ======================================================================

class CompilerPipeline:
    """
    Orchestrates the end-to-end compilation flow.

    Supports three output modes:
      - single file (default)
      - merge-only (--merge-only with --project)
      - project (--project without --merge-only)
    """

    def __init__(
        self,
        spec_path: str,
        reg_paths: List[str],
        output_dir: str,
        target: str = "c",
        verbose: bool = False,
        h_files: Optional[List[str]] = None,
        c_files: Optional[List[str]] = None,
        project_mode: bool = False,
        merge_only: bool = False,
    ) -> None:
        self.spec_path: str = spec_path
        self.reg_paths: List[str] = reg_paths
        self.output_dir: str = output_dir
        self.target: str = target
        self.verbose: bool = verbose
        self.h_files: List[str] = h_files or []
        self.c_files: List[str] = c_files or [spec_path]
        self.project_mode: bool = project_mode
        self.merge_only: bool = merge_only

        # backward compat: single reg_path
        self.reg_path: str = reg_paths[0] if reg_paths else ""

        # intermediate results
        self.reg_data: Optional[Dict] = None
        self.reg_map: Optional[RegMapDef] = None
        self.spec_tokens: List = []
        self.spec_ast: Optional[PseudoCModel] = None
        self.translation_unit: Optional[TranslationUnit] = None
        self.symtab: Optional[SymbolTable] = None

        # ── Multi-file support ──
        # Per-file ASTs: list of (file_path, PseudoCModel)
        self._per_file_asts: List[tuple] = []
        # SourceUnits for project mode
        self.source_units: List[SourceUnit] = []
        # ProjectAST (multi-file)
        self.project_ast: Optional[ProjectAST] = None

        # syntax feature flags from .ext files
        self.syntax_features: Dict[str, bool] = {}
        self.syntax_feature_configs: Dict[str, Dict[str, str]] = {}

        # ── Error collection / diagnostic review ──
        self.has_fatal_errors: bool = False
        self._header_fatal_errors: List[Diagnostic] = []
        self._collected_diagnostics: List[Diagnostic] = []

    # ==================================================================
    # Error log
    # ==================================================================

    def _write_error_log(self, phase: str, title: str,
                         errors, use_full: bool = False,
                         log_suffix: str = "error") -> str:
        """Write an error log file to output_dir and return the file path.

        errors can be List[str] or List[Diagnostic].
        If use_full=True, use to_log_entry_full for Diagnostic objects
        (includes traceback, hint, etc.).
        log_suffix: appended before .log to distinguish log types (e.g., "warning").
        """
        import os as _os
        import datetime as _dt

        ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        log_name = f"compile_{ts}_{log_suffix}.log"
        _os.makedirs(self.output_dir, exist_ok=True)
        log_path = _os.path.join(self.output_dir, log_name)

        lines: List[str] = []
        lines.append("=" * 50)
        lines.append(" 8m Compiler 错误日志")
        lines.append("=" * 50)
        lines.append(f"时间：{_dt.datetime.now():%Y-%m-%d %H:%M:%S}")
        lines.append(f"阶段：{phase}")
        lines.append(f"输出目录：{self.output_dir}")
        lines.append("")
        lines.append(f"错误类型：{title}")
        lines.append("")

        if errors:
            lines.append("-" * 50)
            lines.append(" 错误详情")
            lines.append("-" * 50)
            for i, err in enumerate(errors, 1):
                if hasattr(err, 'has_location'):
                    if use_full and hasattr(err, 'to_log_entry_full'):
                        lines.append(err.to_log_entry_full(i))
                    else:
                        loc = err.format_location()
                        if loc:
                            lines.append(f"  [{i}] {loc}")
                        lines.append(f"      error: {err.message}")
                        if err.source_line:
                            lines.append(f"      源码：{err.source_line}")
                        if err.hint:
                            lines.append(f"      提示：{err.hint}")
                        if err.traceback_text:
                            lines.append(f"      Traceback:")
                            for tb_line in err.traceback_text.strip().split('\n'):
                                lines.append(f"        {tb_line}")
                else:
                    lines.append(f"  [{i}] {err}")
            lines.append("")

        # Input files
        if self.reg_paths:
            lines.append(f"寄存器文件：{', '.join(self.reg_paths)}")
        if self.c_files:
            lines.append(f"伪代码文件：{', '.join(self.c_files)}")
        lines.append("")
        lines.append("=" * 50)
        lines.append(" 错误码：1")
        lines.append("=" * 50)

        content = "\n".join(lines) + "\n"
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(content)

        return log_path

    # ==================================================================
    # run
    # ==================================================================

    def run(self) -> None:
        """Execute all compilation phases in order.

        In error-collection mode: if a phase encounters fatal errors,
        subsequent phases still run (best-effort) to collect .c diagnostics.
        At the end, if any fatal error occurred, an error review package is
        generated and CompilationError is raised.
        """
        import traceback as _tb

        phases = [
            ("Phase 0: Header check", self._phase1_1_header_check),
            ("Phase 1: Lexing", self._phase1_lex),
            ("Phase 1.5: Extensions", self._phase1_5_extensions),
            ("Phase 2: Parsing", self._phase2_parse),
            ("Phase 2.5: Name check", self._phase2_5_name_check),
            ("Phase 3: Semantic analysis", self._phase3_semantic),
            ("Phase 4: IR generation", self._phase4_ir),
            ("Phase 5: Optimization", self._phase5_optimize),
            ("Phase 6: Code generation", self._phase6_codegen),
        ]

        current_phase = "Unknown"
        final_error: Optional[str] = None
        collected: list[tuple] = []  # (phase_name, exception_or_None)

        for name, phase_fn in phases:
            current_phase = name
            if self.verbose:
                print(f"  [{name}] ...")
            try:
                phase_fn()
            except DiagnosticError as e:
                self._handle_diagnostic_error(e, name)
                collected.append((name, e))
            except ParseError as e:
                self._handle_parse_error(e, name)
                collected.append((name, e))
            except SyntaxError as e:
                diag = self._handle_lex_error(e, name)
                collected.append((name, e))
            except CompilationError as e:
                # Phase raised its own abort (e.g., duplicate definitions in parser)
                # Record it but continue scanning if possible
                collected.append((name, e))
                self.has_fatal_errors = True
            except Exception as e:
                self._handle_unknown_exception(e, name)
                collected.append((name, e))
                # Unknown exceptions likely indicate structural issues; stop scanning
                self.has_fatal_errors = True
                break

        # ── If header had fatal errors but lex/parse haven't run yet, try them ──
        # (already handled above — each phase tries even after header errors)

        current_phase = "Post-scan"

        if self.has_fatal_errors or collected:
            # ── Emit error review output ──
            try:
                err_dir = self._emit_error_review_output(current_phase)
                print(f"编译失败，已生成错误审查目录：{err_dir}")
            except Exception as review_err:
                print(f"  (无法生成错误审查目录: {review_err})")

            # ── Build final error message ──
            parts = []
            for ph, exc in collected:
                parts.append(f"[{ph}] {exc}")
            final_msg = f"编译失败：{len(collected)} 个阶段发生错误"
            print(f"\nCompilation aborted: {final_msg}")
            raise CompilationError(final_msg) from (collected[0][1] if collected else None)

        if hasattr(self, '_output_subdir'):
            print(f"\nOutput directory: {self._output_subdir}")

    def _handle_diagnostic_error(self, e: "DiagnosticError", phase_name: str) -> None:
        """Log a DiagnosticError and write error log."""
        d = e.diagnostic
        d.phase = d.phase or phase_name
        self._build_basename_map()
        self._normalize_diagnostic_location(d)
        print(d.format_full(), flush=True)
        print()
        log_path = self._write_error_log(phase_name, d.message, [d], use_full=True)
        print(f"错误日志已生成：{log_path}", flush=True)
        self._record_error_review_diag(d)

    def _handle_unknown_exception(self, e: Exception, phase_name: str) -> None:
        """Log an unknown internal exception with whatever context we have."""
        import traceback as _tb
        diag = Diagnostic(
            severity="error",
            phase=phase_name,
            error_code="E_INTERNAL",
            message=f"编译器内部错误：{e}",
            hint="这是未被具体处理的内部异常，请查看 traceback 并提交给维护者。",
            traceback_text=_tb.format_exc(),
        )
        self._build_basename_map()
        self._normalize_diagnostic_location(diag)
        print(diag.format_full(), flush=True)
        print()
        log_path = self._write_error_log(phase_name, diag.message, [diag], use_full=True)
        print(f"错误日志已生成：{log_path}", flush=True)
        print("Compilation pipeline complete.")
        self._record_error_review_diag(diag)

    def _handle_parse_error(self, e: "ParseError", phase_name: str) -> None:
        """Log a ParseError as E_PARSE with proper source location."""
        # Build a diagnostic from the ParseError
        diag = Diagnostic(
            severity="error",
            phase=phase_name,
            error_code="E_PARSE",
            message=e.message,
            file=e.source_file or "",
            line=e.line,
            column=e.column,
            hint="",
        )
        # Fill source_line from original file
        if diag.file and diag.line > 0:
            diag.source_line = get_source_line(diag.file, diag.line)
        # Remap if the line is in the merged spec (source_file is empty)
        self._build_basename_map()
        self._normalize_diagnostic_location(diag)
        print(diag.format_full(), flush=True)
        print()
        log_path = self._write_error_log(phase_name, diag.message, [diag], use_full=True)
        print(f"错误日志已生成：{log_path}", flush=True)
        self._record_error_review_diag(diag)

    def _handle_lex_error(self, e: SyntaxError, phase_name: str) -> Diagnostic:
        """Log a lexer SyntaxError as E_LEX with proper source location.

        Returns the normalized Diagnostic for use in CompilationError message.
        """
        import re as _re
        msg = str(e)
        merged_line = 0
        merged_col = 0
        # Parse "at line N, column M" from the error message
        m = _re.search(r'at line (\d+), column (\d+)', msg)
        if m:
            merged_line = int(m.group(1))
            merged_col = int(m.group(2))
        # Extract just the core error (strip merged line info)
        core_msg = _re.sub(r'\s+at line \d+, column \d+', '', msg).strip()

        diag = Diagnostic(
            severity="error",
            phase=phase_name,
            error_code="E_LEX",
            message=f"词法错误：{core_msg}",
            file="",
            line=merged_line,
            column=merged_col,
            hint="",
        )
        self._build_basename_map()
        self._normalize_diagnostic_location(diag)
        # Rewrite message with normalized location
        if diag.file and diag.line > 0:
            loc = f"{diag.file}:{diag.line}"
            if diag.column > 0:
                loc += f":{diag.column}"
            diag.message = f"词法错误：{core_msg} at {loc}"
        # Fill source_line after normalization
        if not diag.source_line and diag.file and diag.line > 0:
            diag.source_line = get_source_line(diag.file, diag.line)
        print(diag.format_full(), flush=True)
        print()
        log_path = self._write_error_log(phase_name, diag.message, [diag], use_full=True)
        print(f"错误日志已生成：{log_path}", flush=True)
        # ── Register as unknown fragment ──
        self._record_error_review_diag(diag)
        self._register_unknown_fragment(
            source_file=diag.file,
            line=diag.line,
            column=diag.column,
            category="unknown_character",
            original_text=diag.source_line or core_msg,
            reason=f"词法无法识别字符：{core_msg}",
            status="fatal",
            marker=diag.column,
        )
        return diag

    def _record_error_review_diag(self, d: "Diagnostic") -> None:
        """Store a diagnostic for the error review output."""
        if not hasattr(self, '_error_review_diagnostics'):
            self._error_review_diagnostics: List[dict] = []
        self._error_review_diagnostics.append({
            'phase': d.phase,
            'error_code': d.error_code,
            'severity': d.severity,
            'message': d.message,
            'file': d.file,
            'line': d.line,
            'column': d.column,
            'source_line': d.source_line,
            'hint': d.hint,
            'traceback_text': d.traceback_text,
        })

    def _register_unknown_fragment(
        self, source_file: str = "", line: int = 0, column: int = 0,
        category: str = "unknown", original_text: str = "",
        reason: str = "", status: str = "fatal", marker: int = 0,
    ) -> None:
        """Register an unknown/unrecognized fragment for error review."""
        if not hasattr(self, '_unknown_fragments'):
            self._unknown_fragments: List[dict] = []
        self._unknown_fragments.append({
            'source_file': source_file,
            'line': line,
            'column': column,
            'category': category,
            'original_text': original_text,
            'reason': reason,
            'status': status,
            'marker': marker,
        })

    # ==================================================================
    # Phase 1 – Lexing (multi-file)
    # ==================================================================

    def _phase1_lex(self) -> None:
        """Lex all input files (multiple reg .txt, multiple .h/.c spec files)."""
        import os as _os

        # ── 1.  lex all reg files ──
        merged_data: Dict = {"config": {}, "mem_tables": [], "registers": []}
        self._individual_reg_data: List[Dict] = []
        first_config = True
        for rp in self.reg_paths:
            with open(rp, "r", encoding="utf-8") as f:
                reg_text = f.read()
            lexer = TabLexer(reg_text, source_file=rp)
            try:
                data = lexer.tokenize()
            except Exception as e:
                msg = f"ERROR: 寄存器文件解析失败: {_os.path.basename(rp)}\n  {e}"
                print(msg, flush=True)
                raise CompilationError(msg) from e
            self._individual_reg_data.append(data)
            if first_config:
                merged_data["config"] = data.get("config", {})
                first_config = False
            merged_data["mem_tables"].extend(data.get("mem_tables", []))
            merged_data["registers"].extend(data.get("registers", []))
            if self.verbose:
                print(f"    Reg file {_os.path.basename(rp)}: "
                      f"{len(data.get('mem_tables',[]))} tables, "
                      f"{len(data.get('registers',[]))} registers")
        self.reg_data = merged_data
        if self.verbose and len(self.reg_paths) > 1:
            total_t = len(self.reg_data.get("mem_tables", []))
            total_r = len(self.reg_data.get("registers", []))
            print(f"    Total merged: {total_t} tables, {total_r} registers")

        # ── 2.  lex all spec files (.h first, then .c) ──
        all_texts: List[str] = []
        # Build a source line map: merged_line -> (source_file, source_line)
        self._source_line_map: Dict[int, tuple] = {}
        merged_line_num = 1

        # ── Determine which .h files have fatal/unsupported fragments ──
        bad_header_files: set = set()
        bad_header_lines: dict = {}  # hpath -> set of line numbers to comment out
        for d in (getattr(self, '_header_fatal_errors', []) or []):
            if d.file:
                bad_header_files.add(d.file)
                bad_header_lines.setdefault(d.file, set()).add(d.line)
        for frag in (getattr(self, 'unsupported_header_fragments', []) or []):
            sf = getattr(frag, 'source_file', '')
            if sf:
                bad_header_files.add(sf)
                for ln in range(getattr(frag, 'start_line', 0), getattr(frag, 'end_line', 0) + 1):
                    bad_header_lines.setdefault(sf, set()).add(ln)

        for hf in self.h_files:
            with open(hf, "r", encoding="utf-8") as f:
                text = f.read()
            # If this .h has fatal/unsupported fragments, comment out bad lines
            # so the parser doesn't choke on them, but keep valid lines (struct, enum, typedef)
            is_bad = hf in bad_header_files
            bad_lines_set = bad_header_lines.get(hf, set()) if is_bad else set()

            # Filter .h files for the pseudo-C lexer.
            filtered_lines: List[str] = []
            in_brace = 0
            for line_idx, ln in enumerate(text.split('\n'), 1):
                stripped = ln.lstrip()
                in_brace += stripped.count('{') - stripped.count('}')

                # If this line is in a bad range, comment it out
                if line_idx in bad_lines_set:
                    filtered_lines.append(f"/* @8m-skip: {stripped[:60]} */")
                    continue

                # Skip preprocessor lines
                if stripped.startswith('#'):
                    continue
                # Skip extern declarations
                if in_brace <= 0 and re.match(r'extern\s', stripped):
                    continue
                # Skip standalone function declarations (;) outside braces
                if in_brace <= 0 and ';' in stripped and '(' in stripped and ')' in stripped:
                    continue
                # Keep everything else (struct, enum, typedef, globals)
                filtered_lines.append(ln)
            text = '\n'.join(filtered_lines)
            all_texts.append(f"/* @8m-file: {_os.path.basename(hf)} */\n{text}")
            # Count lines in this chunk (marker + filtered content)
            num_lines = text.count('\n') + 2
            fname = _os.path.basename(hf)
            for offset in range(num_lines):
                if offset == 0:
                    self._source_line_map[merged_line_num + offset] = (fname, 0)
                else:
                    self._source_line_map[merged_line_num + offset] = (fname, offset)
            merged_line_num += num_lines
        for cf in self.c_files:
            with open(cf, "r", encoding="utf-8") as f:
                text = f.read()
            all_texts.append(f"/* @8m-file: {_os.path.basename(cf)} */\n{text}")
            num_lines = text.count('\n') + 2
            fname = _os.path.basename(cf)
            for offset in range(num_lines):
                if offset == 0:
                    self._source_line_map[merged_line_num + offset] = (fname, 0)
                else:
                    self._source_line_map[merged_line_num + offset] = (fname, offset)
            merged_line_num += num_lines

        merged_spec = "\n".join(all_texts)
        spec_lexer = PseudoCLexer(merged_spec)
        tokens = spec_lexer.tokenize()
        self.spec_tokens = [t for t in tokens if t.type != TokenType.NEWLINE]
        if self.verbose:
            n_files = len(self.h_files) + len(self.c_files)
            print(f"    Spec files: {n_files} files ({len(self.h_files)} .h + {len(self.c_files)} .c)")
            print(f"    Merged tokens: {len(tokens)} ({len(self.spec_tokens)} non-NEWLINE)")
        self.unknown_keywords = getattr(spec_lexer, '_unknown_keywords', {})

    # ==================================================================
    # Phase 1.1 – Header file validation
    # ==================================================================

    def _phase1_1_header_check(self) -> None:
        """Validate .h header files for illegal DSL content.

        Unsupported statements (process, hardware primitives, register assignments,
        bit concat, etc.) are extracted as UnsupportedFragments and saved for later
        output to generated_unsupported_header_fragments.h.

        Only truly fatal errors (file read failures) abort compilation.
        """
        from compiler.semantic.header_validator import validate_headers
        if not self.h_files:
            return
        fatal_errors, fragments = validate_headers(self.h_files)
        # Always store fragments for codegen / error review
        self.unsupported_header_fragments = fragments

        # ── ALWAYS process unsupported fragments FIRST, even if fatal errors exist ──
        if fragments:
            self._write_unsupported_fragments_early()
            if self.verbose:
                print(f"    Header check: {len(fragments)} unsupported statement(s) detected "
                      f"(will be preserved in generated_unsupported_header_fragments.h)")
            frag_report: List[str] = []
            for i, frag in enumerate(fragments, 1):
                frag_report.append(
                    f"[{i}] .h 不支持语句已原样输出\n"
                    f"    源位置：{frag.source_file}:{frag.start_line}-{frag.end_line}\n"
                    f"    类型：{frag.category}\n"
                    f"    原因：{frag.reason}\n"
                    f"    状态：not compiled, emitted as comment\n"
                    f"    原始语句：\n"
                    f"{self._indent_text(frag.original_text, '        ')}"
                )
            log_path = self._write_error_log(
                "Phase 1.1: Header Check",
                "header 文件包含不支持的语句（已原样保留）",
                frag_report,
                use_full=False,
                log_suffix="unsupported_hdr",
            )
            print(f"Header 不支持语句报告：{log_path}", flush=True)
            if self.verbose:
                for i, frag in enumerate(fragments, 1):
                    print(f"    [{i}] {frag.source_file}:{frag.start_line}-{frag.end_line}  "
                          f"{frag.category}: {frag.reason}")

        # ── NOW check fatal errors ──
        if fatal_errors:
            for d in fatal_errors:
                d.phase = d.phase or "Phase 1.1: Header Check"
                print(d.format_full(), flush=True)
                print()
                self._record_error_review_diag(d)
                self._register_unknown_fragment(
                    source_file=d.file,
                    line=d.line,
                    column=d.column,
                    category="header_syntax_error",
                    original_text=d.source_line or d.message,
                    reason=d.message,
                    status="fatal",
                    marker=d.column,
                )
            log_path = self._write_error_log("Phase 1.1: Header Check",
                "header 文件读取失败或存在句法错误", fatal_errors)
            print(f"错误日志已生成：{log_path}", flush=True)
            # ── Flag as fatal but DO NOT raise — continue scanning .c files ──
            self.has_fatal_errors = True
            self._header_fatal_errors = fatal_errors

    def _write_unsupported_fragments_early(self) -> None:
        """Write generated_unsupported_header_fragments.h to output_dir immediately.

        Called from _phase1_1_header_check so the file exists even if later
        compilation phases fail.
        """
        import os as _os
        fragments = getattr(self, 'unsupported_header_fragments', []) or []
        if not fragments:
            return
        _os.makedirs(self.output_dir, exist_ok=True)
        content = self._build_unsupported_fragments_content(fragments)
        # Write to output_dir root
        out_path = _os.path.join(self.output_dir, "generated_unsupported_header_fragments.h")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
        if self.verbose:
            print(f"    不支持语句文件：{out_path} ({len(fragments)} fragment(s))")

    @staticmethod
    def _indent_text(text: str, indent: str) -> str:
        """Indent each line of text with the given prefix."""
        return '\n'.join(indent + line for line in text.split('\n'))

    @staticmethod
    def _build_unsupported_fragments_content(fragments: list) -> str:
        """Build the content string for generated_unsupported_header_fragments.h."""
        lines: List[str] = []
        lines.append("/*")
        lines.append(" * ============================================================")
        lines.append(" *  generated_unsupported_header_fragments.h")
        lines.append(" *  Auto-generated by 8m Compiler")
        lines.append(" *")
        lines.append(" *  WARNING: This file contains statements found in .h files")
        lines.append(" *  that are NOT supported by the 8m compiler. They have been")
        lines.append(" *  preserved here as comments for manual review.")
        lines.append(" *")
        lines.append(" *  These statements were NOT compiled. You must manually")
        lines.append(" *  migrate them to appropriate .c files if needed.")
        lines.append(" * ============================================================")
        lines.append(" */")
        lines.append("")
        lines.append("#ifndef _GENERATED_UNSUPPORTED_HEADER_FRAGMENTS_H_")
        lines.append("#define _GENERATED_UNSUPPORTED_HEADER_FRAGMENTS_H_")
        lines.append("")
        lines.append("/*")
        lines.append(" * This header is intentionally empty -- all content below is")
        lines.append(" * inside slash-star comments and safe to #include.")
        lines.append(" */")
        lines.append("")
        lines.append("#endif /* _GENERATED_UNSUPPORTED_HEADER_FRAGMENTS_H_ */")
        lines.append("")
        lines.append("")
        lines.append("/*")
        lines.append(" * ============================================================")
        lines.append(" *  UNSUPPORTED HEADER STATEMENTS (not compiled)")
        lines.append(" * ============================================================")
        lines.append(" */")

        for i, frag in enumerate(fragments, 1):
            if hasattr(frag, 'to_dict'):
                fd = frag.to_dict()
            else:
                fd = frag
            sf = fd.get('source_file', '')
            sl = fd.get('start_line', 0)
            el = fd.get('end_line', 0)
            reason = fd.get('reason', '')
            cat = fd.get('category', 'unsupported_statement')
            text = fd.get('original_text', '')
            lines.append("")
            lines.append("/*")
            lines.append(f" * ---- Fragment [{i}] ----")
            lines.append(f" * ============================================================")
            lines.append(f" * 8M_UNSUPPORTED_HEADER_STATEMENT_BEGIN")
            lines.append(f" * source   : {sf}:{sl}-{el}")
            lines.append(f" * status   : not compiled, emitted as original text")
            lines.append(f" * reason   : {reason}")
            lines.append(f" * category : {cat}")
            lines.append(f" * ============================================================")
            for txt_line in text.split('\n'):
                lines.append(f" {txt_line}")
            lines.append(f" * ============================================================")
            lines.append(f" * 8M_UNSUPPORTED_HEADER_STATEMENT_END")
            lines.append(f" * ============================================================")
            lines.append(" */")

        lines.append("")
        return '\n'.join(lines) + '\n'

    def _gen_unsupported_fragments_file(self, out_subdir: str) -> None:
        """Generate generated_unsupported_header_fragments.h in the build output.

        Copies the early-written file into the build subdirectory for reference.
        """
        import os as _os
        fragments = getattr(self, 'unsupported_header_fragments', []) or []
        if not fragments:
            return
        content = self._build_unsupported_fragments_content(fragments)
        # Write to build subdirectory root
        out_path = _os.path.join(out_subdir, "generated_unsupported_header_fragments.h")
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(content)
        # Also write to include/ if it exists
        inc_dir = _os.path.join(out_subdir, "include")
        if not _os.path.isdir(inc_dir):
            _os.makedirs(inc_dir, exist_ok=True)
        inc_path = _os.path.join(inc_dir, "generated_unsupported_header_fragments.h")
        with open(inc_path, "w", encoding="utf-8") as f:
            f.write(content)
        if self.verbose:
            print(f"    {out_path} ({len(fragments)} unsupported fragment(s))")

    # ==================================================================
    # Phase 1.5 – Extensions
    # ==================================================================

    def _phase1_5_extensions(self) -> None:
        """加载 source/ 目录下的所有 .ext 语法扩展文件"""
        from compiler.extension_loader import (
            load_extensions,
            get_keywords_from_extensions,
            get_hw_primitives_from_extensions,
            get_syntax_features_from_extensions,
        )
        import os as _os

        spec_abs = _os.path.abspath(self.spec_path)
        spec_dir = _os.path.dirname(spec_abs)
        # 候选目录：spec 文件自身目录 → 上级/source → 上上级/source
        candidates = [
            spec_dir,
            _os.path.join(_os.path.dirname(spec_dir), 'source'),
            _os.path.join(_os.path.dirname(_os.path.dirname(spec_dir)), 'source'),
        ]
        source_dir = ""
        for d in candidates:
            if _os.path.isdir(d):
                source_dir = d
                break
        if not source_dir:
            source_dir = spec_dir  # 最终回退

        self.loaded_extensions = load_extensions(source_dir)
        self.extra_keywords = get_keywords_from_extensions(self.loaded_extensions)
        self.extra_hw_primitives = get_hw_primitives_from_extensions(self.loaded_extensions)
        self.syntax_features = get_syntax_features_from_extensions(self.loaded_extensions)

        if self.verbose and self.loaded_extensions:
            print(f"    Loaded {len(self.loaded_extensions)} extensions:")
            for ext in self.loaded_extensions:
                print(f"      · {ext.name:20s} ({ext.ext_type:20s}) {ext.keyword or ext.operator}  {ext.description}")
            if self.syntax_features:
                print(f"    Syntax features: {self.syntax_features}")

    # ==================================================================
    # Phase 2 – Parsing
    # ==================================================================

    def _phase2_parse(self) -> None:
        """Parse all reg files and spec files into ASTs."""
        import os as _os

        # Parse each reg file individually
        self._individual_reg_maps: List[RegMapDef] = []
        for i, data in enumerate(self._individual_reg_data):
            parser = RegMapParser(data)
            reg_map = parser.parse()
            self._individual_reg_maps.append(reg_map)
            if self.verbose:
                label = _os.path.basename(self.reg_paths[i]) if i < len(self.reg_paths) else f"reg_{i}"
                print(f"    Reg map [{label}]: {len(reg_map.mem_tables)} tables, "
                      f"{len(reg_map.registers)} registers")

        # Merged register map (for symbol table & codegen)
        parser = RegMapParser(self.reg_data)
        self.reg_map = parser.parse()

        # ── Conflict detection: check for duplicate table/register names across reg files ──
        if len(self._individual_reg_maps) > 1:
            name_to_files: Dict[str, List[str]] = {}
            for i, rm in enumerate(self._individual_reg_maps):
                fname = _os.path.basename(self.reg_paths[i])
                for t in rm.mem_tables:
                    name_to_files.setdefault(t.name, []).append(fname)
                for r in rm.registers:
                    name_to_files.setdefault(r.name, []).append(fname)
            conflicts = {n: fs for n, fs in name_to_files.items() if len(fs) > 1}
            if conflicts:
                error_list = []
                for name, files in conflicts.items():
                    # Find line numbers for this table/register name
                    locs = []
                    for j, rm in enumerate(self._individual_reg_maps):
                        fn = _os.path.basename(self.reg_paths[j]) if j < len(self.reg_paths) else "reg_map"
                        if fn in files:
                            for t in rm.mem_tables:
                                if t.name == name and getattr(t, 'src_line', 0) > 0:
                                    locs.append(f"{fn} 第 {t.src_line} 行")
                                    break
                            else:
                                for r in rm.registers:
                                    if r.name == name and getattr(r, 'src_line', 0) > 0:
                                        locs.append(f"{fn} 第 {r.src_line} 行")
                                        break
                    loc_str = ", ".join(locs) if locs else ", ".join(files)
                    line = f"表/寄存器 '{name}' 在多个文件中重复定义: {loc_str}"
                    print(f"  · {line}")
                    error_list.append(line)
                msg = "ERROR: 多个寄存器文件中存在同名表/寄存器\n" + "\n".join(f"  · {e}" for e in error_list)
                print(msg, flush=True)
                log_path = self._write_error_log("Phase 2: Parsing",
                    "多个寄存器文件存在同名表/寄存器", error_list)
                print(f"错误日志已生成：{log_path}", flush=True)
                raise CompilationError(msg)

        # ── Field name validation: first character must be lowercase ──
        field_errors: List[str] = []
        for i, rm in enumerate(self._individual_reg_maps):
            fname = _os.path.basename(self.reg_paths[i]) if i < len(self.reg_paths) else "reg_map"
            for t in rm.mem_tables:
                for field in t.fields:
                    if field.name and field.name[0].isupper():
                        lowered = field.name[0].lower() + field.name[1:]
                        loc = f"文件 {fname}"
                        if getattr(field, 'src_line', 0) > 0:
                            loc += f" 第 {field.src_line} 行"
                        field_errors.append(
                            f"字段名 '{field.name}'（表 {t.name}）首字母必须小写，应改为 '{lowered}'\n"
                            f"  位置：{loc}"
                        )
            for r in rm.registers:
                for field in r.fields:
                    if field.name and field.name[0].isupper():
                        lowered = field.name[0].lower() + field.name[1:]
                        loc = f"文件 {fname}"
                        if getattr(field, 'src_line', 0) > 0:
                            loc += f" 第 {field.src_line} 行"
                        field_errors.append(
                            f"字段名 '{field.name}'（寄存器 {r.name}）首字母必须小写，应改为 '{lowered}'\n"
                            f"  位置：{loc}"
                        )
        if field_errors:
            detail = "\n".join(field_errors)
            msg = f"ERROR: 寄存器字段命名规范错误（首字母必须小写）：\n{detail}"
            print(msg, flush=True)
            log_path = self._write_error_log("Phase 2: Parsing",
                "寄存器字段命名规范错误", field_errors)
            print(f"错误日志已生成：{log_path}", flush=True)
            raise CompilationError(msg)

        if self.verbose and len(self._individual_reg_data) > 1:
            print(f"    Register map (merged): {len(self.reg_map.mem_tables)} tables, "
                  f"{len(self.reg_map.registers)} registers")

        # Pseudo-C → parse each .c file independently, then merge
        # First .c file sets the primary ast; additional .c files contribute
        spec_parser = PseudoCParser(self.spec_tokens, syntax_features=self.syntax_features,
                                     source_file=self.c_files[0] if self.c_files else "")
        self.spec_ast = spec_parser.parse()
        if self.verbose:
            print(f"    Pseudo-C model: {len(self.spec_ast.processes)} processes, "
                  f"{len(self.spec_ast.functions)} functions")

        # ── Duplicate process/function name check ──
        proc_names: Dict[str, list] = {}
        func_names: Dict[str, list] = {}
        if self.spec_ast:
            for proc in self.spec_ast.processes:
                proc_names.setdefault(proc.name, []).append(proc)
            for func in self.spec_ast.functions:
                func_names.setdefault(func.name, []).append(func)

        dup_errors: List[str] = []
        for name, procs in proc_names.items():
            if len(procs) > 1:
                dup_errors.append(f"重复的 process 名 '{name}'（出现 {len(procs)} 次）")
        for name, funcs in func_names.items():
            if len(funcs) > 1:
                dup_errors.append(f"重复的 function 名 '{name}'（出现 {len(funcs)} 次）")

        if dup_errors:
            detail = "\n".join(dup_errors)
            msg = f"ERROR: 重复的 process/function 定义：\n{detail}"
            print(msg, flush=True)
            log_path = self._write_error_log("Phase 2: Parsing", "重复定义", dup_errors)
            print(f"错误日志已生成：{log_path}", flush=True)
            raise CompilationError(msg)

        # ── Duplicate struct/global name check ──
        dup_type_errors: List[str] = []
        if self.spec_ast:
            struct_names: Dict[str, int] = {}
            for s in self.spec_ast.structs:
                struct_names[s.name] = struct_names.get(s.name, 0) + 1
            for name, cnt in struct_names.items():
                if cnt > 1:
                    dup_type_errors.append(f"重复的 struct 类型名 '{name}'（出现 {cnt} 次）")

            global_names: Dict[str, int] = {}
            for g in self.spec_ast.globals:
                global_names[g.name] = global_names.get(g.name, 0) + 1
            for name, cnt in global_names.items():
                if cnt > 1:
                    dup_type_errors.append(f"重复的全局变量名 '{name}'（出现 {cnt} 次）")

        if dup_type_errors:
            detail = "\n".join(dup_type_errors)
            msg = f"ERROR: 重复的类型/变量定义：\n{detail}"
            print(msg, flush=True)
            log_path = self._write_error_log("Phase 2: Parsing", "重复类型/变量定义", dup_type_errors)
            print(f"错误日志已生成：{log_path}", flush=True)
            raise CompilationError(msg)

        # ── Per-file parsing for multi-file inputs (all modes) ──
        if len(self.c_files) > 1:
            self._parse_per_file()

        # Build primary TranslationUnit
        self.translation_unit = TranslationUnit(
            model=self.spec_ast,
            reg_map=self.reg_map,
            globals=self.spec_ast.globals,
            structs=self.spec_ast.structs,
            enums=getattr(self.spec_ast, 'enums', []),
            typedefs=getattr(self.spec_ast, 'typedefs', []),
        )

        # Build ProjectAST with SourceUnits
        self.source_units = []
        if self._per_file_asts:
            for fpath, pmodel in self._per_file_asts:
                basename = _os.path.basename(fpath)
                tu = TranslationUnit(
                    model=pmodel,
                    reg_map=self.reg_map,
                    globals=pmodel.globals,
                    structs=pmodel.structs,
                    enums=getattr(pmodel, 'enums', []),
                    typedefs=getattr(pmodel, 'typedefs', []),
                )
                self.source_units.append(SourceUnit(path=fpath, basename=basename, ast=tu))
        if not self.source_units:
            # Single file: wrap it as a SourceUnit
            basename = _os.path.basename(self.c_files[0] if self.c_files else "merged.c")
            self.source_units.append(SourceUnit(
                path=self.c_files[0] if self.c_files else "",
                basename=basename,
                ast=self.translation_unit,
            ))
        self.project_ast = ProjectAST(
            sources=self.source_units,
            reg_map=self.reg_map,
            header_files=list(self.h_files),
        )

        # ── Pseudo-C field access name check ──
        self._check_field_access_names()

    # ==================================================================
    # Pseudo-C field access name validation
    # ==================================================================

    def _check_field_access_names(self) -> None:
        """Check that FieldAccessExpr.field starts with lowercase in pseudo-C.

        Whitelist (allowed uppercase):
          - reg_map table names (DsPort, DsVlan, ...)
          - reg_map register names (L2AgingCtl, PriorAssignCtl, ...)
          - struct type names (CtlAclQosLookup, PI, ...)
        """
        errors: List[str] = []

        def walk_stmt(stmt) -> None:
            """Recursively walk statements and check FieldAccessExpr."""
            if stmt is None:
                return
            from compiler.parser.ast_nodes import (
                CompoundStmt, IfStmt, WhileStmt, ForStmt, SwitchStmt, CaseStmt,
                AssignStmt, CompoundAssignStmt, ExprStmt, VarDeclStmt,
                ReturnStmt, TableReadStmt, TableWriteStmt, IncDecStmt,
                DelayStmt, ReplaceStmt, InsertStmt, RemoveStmt, SendStmt,
                EnqueueStmt, BinaryOpExpr, UnaryOpExpr, BitSliceExpr,
                BitIndexExpr, ConcatExpr, FunctionCallExpr,
            )

            def walk_expr(expr) -> None:
                if expr is None:
                    return
                if isinstance(expr, FieldAccessExpr):
                    _check_field(expr)
                elif isinstance(expr, BinaryOpExpr):
                    walk_expr(expr.left)
                    walk_expr(expr.right)
                elif isinstance(expr, UnaryOpExpr):
                    walk_expr(expr.operand)
                elif isinstance(expr, BitSliceExpr):
                    walk_expr(expr.base)
                elif isinstance(expr, BitIndexExpr):
                    walk_expr(expr.base)
                    walk_expr(expr.index)
                elif isinstance(expr, ConcatExpr):
                    for p in expr.parts:
                        walk_expr(p)
                elif isinstance(expr, FunctionCallExpr):
                    for a in expr.args:
                        walk_expr(a)

            def _check_field(fe: FieldAccessExpr) -> None:
                if not fe.field or not fe.field[0].isupper():
                    return
                # Check if base is a whitelisted name (table/register/struct)
                # Note: only the BASE name is whitelisted for uppercase, not the field
                base_name = ""
                if hasattr(fe, 'base') and hasattr(fe.base, 'name'):
                    base_name = fe.base.name
                elif hasattr(fe, 'obj') and hasattr(fe.obj, 'name'):
                    base_name = fe.obj.name
                lowered = fe.field[0].lower() + fe.field[1:]
                # Build location: lineno+col if available, else base.field
                src_file = self.c_files[0] if self.c_files else (self.spec_path or "")
                loc = f"{base_name}.{fe.field}" if base_name else fe.field
                if getattr(fe, 'lineno', 0) > 0:
                    loc = f"文件 {src_file} 第 {fe.lineno} 行"
                    if getattr(fe, 'col_offset', 0) > 0:
                        loc += f" 第 {fe.col_offset} 列"
                errors.append(
                    f"字段名 '{fe.field}' 首字母必须小写，应改为 '{lowered}'\n"
                    f"  位置：{loc}"
                )

            if isinstance(stmt, CompoundStmt):
                for s in stmt.stmts:
                    walk_stmt(s)
            elif isinstance(stmt, (IfStmt, WhileStmt)):
                walk_expr(stmt.cond)
                if isinstance(stmt, IfStmt):
                    walk_stmt(stmt.then_stmt)
                    if stmt.else_stmt:
                        walk_stmt(stmt.else_stmt)
                else:
                    walk_stmt(stmt.body)
            elif isinstance(stmt, ForStmt):
                if stmt.init: walk_stmt(stmt.init)
                if stmt.cond: walk_expr(stmt.cond)
                if stmt.incr: walk_stmt(stmt.incr)
                walk_stmt(stmt.body)
            elif isinstance(stmt, SwitchStmt):
                walk_expr(stmt.expr)
                for c in stmt.cases:
                    walk_stmt(c)
            elif isinstance(stmt, CaseStmt):
                walk_expr(stmt.value)
                walk_stmt(stmt.stmt)
            elif isinstance(stmt, (AssignStmt, CompoundAssignStmt)):
                walk_expr(stmt.lhs)
                walk_expr(stmt.rhs)
            elif isinstance(stmt, ExprStmt):
                walk_expr(stmt.expr)
            elif isinstance(stmt, VarDeclStmt):
                if stmt.init:
                    walk_expr(stmt.init)
            elif isinstance(stmt, ReturnStmt):
                if stmt.expr:
                    walk_expr(stmt.expr)
            elif isinstance(stmt, TableReadStmt):
                walk_expr(stmt.index)
            elif isinstance(stmt, TableWriteStmt):
                walk_expr(stmt.value)
                walk_expr(stmt.index)
            elif isinstance(stmt, IncDecStmt):
                walk_expr(stmt.operand)
            elif isinstance(stmt, (DelayStmt, ReplaceStmt, InsertStmt, RemoveStmt, SendStmt, EnqueueStmt)):
                pass  # primitives are comment-only, skip

        # Walk all functions and processes
        if self.spec_ast:
            for func in self.spec_ast.functions:
                if func.body:
                    walk_stmt(func.body)
            for proc in self.spec_ast.processes:
                if proc.body:
                    walk_stmt(proc.body)

        if errors:
            detail = "\n".join(errors)
            msg = f"ERROR: 伪C代码中字段访问命名规范错误（首字母必须小写）：\n{detail}"
            print(msg, flush=True)
            log_path = self._write_error_log("Phase 2: Parsing",
                "伪C字段访问命名规范错误", errors)
            print(f"错误日志已生成：{log_path}", flush=True)
            raise CompilationError(msg)

    # ==================================================================
    # Per-file parsing (project mode)
    # ==================================================================

    def _parse_per_file(self) -> None:
        """Parse each .c file individually for project mode source tracking."""
        import os as _os
        from compiler.lexer.pseudoc_lexer import PseudoCLexer, TokenType

        for cf in self.c_files:
            with open(cf, "r", encoding="utf-8") as f:
                text = f.read()
            text_with_marker = f"/* @8m-file: {_os.path.basename(cf)} */\n{text}"
            lexer = PseudoCLexer(text_with_marker)
            tokens = [t for t in lexer.tokenize() if t.type != TokenType.NEWLINE]
            parser = PseudoCParser(tokens, syntax_features=self.syntax_features, source_file=cf)
            pmodel = parser.parse()
            self._per_file_asts.append((cf, pmodel))
            if self.verbose:
                print(f"    Per-file [{_os.path.basename(cf)}]: "
                      f"{len(pmodel.processes)} processes, "
                      f"{len(pmodel.functions)} functions")

    def _resolve_source_line(self, merged_line: int) -> tuple:
        """Map a merged file line number back to (source_file, source_line)."""
        if hasattr(self, '_source_line_map') and merged_line in self._source_line_map:
            return self._source_line_map[merged_line]
        if self.c_files:
            return (os.path.basename(self.c_files[0]), merged_line)
        return ("", merged_line)

    def _normalize_diagnostic_location(self, d: "Diagnostic") -> None:
        """Remap a Diagnostic's file/line to original source file coordinates.

        Uses _source_line_map (merged-line → (basename, original_line))
        and _basename_to_fullpath (basename → full path).

        Only remaps if d.line is found in _source_line_map (merged line).
        If not found, the location is already normalized.
        """
        if not hasattr(self, '_source_line_map') or not self._source_line_map:
            return
        merged_line = d.line
        if merged_line <= 0:
            return
        if merged_line not in self._source_line_map:
            # Line is not from the merged spec — already normalized
            if d.file and d.line > 0:
                if not d.source_line:
                    d.source_line = get_source_line(d.file, d.line)
            return
        mapped_basename, orig_line = self._source_line_map[merged_line]
        if orig_line <= 0:
            return  # marker line, no source mapping
        d.line = orig_line
        # Resolve basename to full path
        btp = getattr(self, '_basename_to_fullpath', {})
        if mapped_basename in btp:
            d.file = btp[mapped_basename]
        elif mapped_basename and not d.file:
            d.file = mapped_basename
        # Fill source_line from original file if not already set
        if not d.source_line and d.file and d.line > 0:
            d.source_line = get_source_line(d.file, d.line)

    def _build_basename_map(self) -> None:
        """Build _basename_to_fullpath from known source files."""
        btp: dict = {}
        for fp in (getattr(self, 'c_files', []) or []) + (getattr(self, 'h_files', []) or []):
            btp[os.path.basename(fp)] = fp
        self._basename_to_fullpath = btp

    def _format_diagnostics(self, diags: list) -> str:
        """Format a list of Diagnostic objects with source location and context."""
        import os as _os2
        self._build_basename_map()
        lines = []
        file_cache: dict = {}
        for d in diags:
            # Normalize location first
            self._normalize_diagnostic_location(d)
            fname = d.file
            line_no = d.line
            # Read source line if not already set
            if not d.source_line and fname and line_no > 0:
                if fname not in file_cache:
                    for src_path in (self.c_files + self.h_files):
                        src_abs = _os2.path.abspath(src_path)
                        if (src_path == fname or _os2.path.basename(src_path) == fname
                                or src_abs == _os2.path.abspath(fname)
                                or src_path.endswith(fname)):
                            try:
                                with open(src_path, 'r', encoding='utf-8') as f:
                                    file_cache[fname] = f.read().split('\n')
                            except Exception:
                                file_cache[fname] = []
                            break
                    if fname not in file_cache:
                        file_cache[fname] = []
                file_lines = file_cache.get(fname, [])
                if 0 < line_no <= len(file_lines):
                    d.source_line = file_lines[line_no - 1].rstrip()
            lines.append(d.format_full())
            lines.append("")
        return "\n".join(lines)

    # ==================================================================
    # Phase 2.5 – C keyword conflict check
    # ==================================================================

    def _phase2_5_name_check(self) -> None:
        """Check user-defined names for C keyword conflicts."""
        from compiler.semantic.name_validator import validate_c_keyword_conflicts
        src_file = self.c_files[0] if self.c_files else (self.spec_path or "")
        errors = validate_c_keyword_conflicts(
            self.spec_ast, self.reg_map, list(self.h_files), src_file)
        if errors:
            # Remap merged-file line numbers back to original source lines
            self._remap_diagnostics(errors)
            for d in errors:
                print(d.format_full(), flush=True)
                print()
            log_path = self._write_error_log("Phase 2.5: Name Check",
                "C 关键字冲突", errors)
            print(f"错误日志已生成：{log_path}", flush=True)
            msg = f"ERROR: 发现 {len(errors)} 个 C 关键字冲突"
            raise CompilationError(msg)

    def _remap_diagnostics(self, diagnostics: List) -> None:
        """Remap Diagnostic line/file from merged-file coordinates to original
        source-file coordinates using ``_source_line_map``.

        Only remaps diagnostics originating from the merged pseudo-C spec
        (i.e., .c files).  Diagnostics from header scanner and reg_map
        already carry correct original-file coordinates.
        """
        self._build_basename_map()
        import os as _os3
        if not hasattr(self, '_source_line_map') or not self._source_line_map:
            return
        c_basenames: set = set()
        c_full_paths: set = set()
        for fp in self.c_files:
            c_basenames.add(_os3.path.basename(fp))
            c_full_paths.add(_os3.path.abspath(fp))
        for d in diagnostics:
            diag_bn = _os3.path.basename(d.file) if d.file else ""
            diag_abs = _os3.path.abspath(d.file) if d.file else ""
            if diag_bn not in c_basenames and diag_abs not in c_full_paths:
                continue  # reg_map or header scanner — already correct
            self._normalize_diagnostic_location(d)
                    # Keep column unchanged (from original token position)

    # ==================================================================
    # Phase 3 – Semantic analysis
    # ==================================================================

    def _phase3_semantic(self) -> None:
        if self.translation_unit is None:
            return  # Parse failed earlier
        builder = SymbolTableBuilder()
        self.symtab = builder.build(self.translation_unit)
        if self.verbose:
            print(f"    Symbol table: {len(self.symtab.symbols)} symbols")
        checker = analyze(self.translation_unit, self.symtab,
                          syntax_features=self.syntax_features)
        if self.verbose:
            print(f"    Type check: {len(checker.errors)} errors, "
                  f"{len(checker.hard_errors)} hard, {len(checker.warnings)} warnings")

        if checker.hard_errors:
            # Remap merged-file line numbers to original source lines
            self._remap_diagnostics(checker.hard_errors)
            # Resolve source locations and format diagnostics
            formatted = self._format_diagnostics(checker.hard_errors)
            msg = f"ERROR: 语义检查发现 {len(checker.hard_errors)} 个严重错误\n{formatted}"
            print(msg, flush=True)
            log_path = self._write_error_log("Phase 3: Semantic", "语义检查严重错误",
                                              checker.hard_errors)
            print(f"错误日志已生成：{log_path}", flush=True)
            # ── Record each hard error for error review ──
            for d in checker.hard_errors:
                self._record_error_review_diag(d)
                # Also register as unknown fragment
                self._register_unknown_fragment(
                    source_file=d.file,
                    line=d.line,
                    column=d.column,
                    category="semantic_error",
                    original_text=d.source_line or d.message,
                    reason=d.message,
                    status="fatal",
                    marker=d.column,
                )
            # Flag as fatal but continue — allow error review to collect all
            self.has_fatal_errors = True

    # ==================================================================
    # Phase 4 & 5 – 占位
    # ==================================================================

    def _phase4_ir(self) -> None:
        if self.verbose:
            print("    (placeholder)")

    def _phase5_optimize(self) -> None:
        if self.verbose:
            print("    (placeholder)")

    # ==================================================================
    # Phase 6 – Code generation (supports 3 modes)
    # ==================================================================

    def _report_unknown_syntax(self, keywords: set) -> None:
        print()
        print("=" * 55)
        print("  WARNING: 发现未注册的语法元素")
        print("=" * 55)
        for kw in sorted(keywords):
            print(f"  · {kw}")
        print()
        print("  请为每个新语法创建 .ext 扩展文件，放入 source/ 目录。")
        print("  文件格式参考: source/README.ext")
        print("=" * 55)
        print()

    def _phase6_codegen(self) -> None:
        if self.translation_unit is None:
            return  # Parse failed earlier
        # Skip codegen if fatal errors were collected — error review handles output
        if self.has_fatal_errors:
            if self.verbose:
                print("    (skipped — fatal errors present, see error review package)")
            return
        import os as _os

        # ── unknown syntax check ──
        loaded_kw_set = set()
        if hasattr(self, 'loaded_extensions') and self.loaded_extensions:
            loaded_kw_set = {e.keyword for e in self.loaded_extensions if e.keyword}
        if hasattr(self, 'unknown_keywords') and self.unknown_keywords:
            # unknown_keywords is now dict[str, list[(line, col)]] from the lexer
            if isinstance(self.unknown_keywords, set):
                # Backward compat: old-style set
                truly_unknown_set = self.unknown_keywords - loaded_kw_set
                unknown_loc: Dict[str, list] = {kw: [] for kw in truly_unknown_set}
            else:
                truly_unknown_set = {kw for kw in self.unknown_keywords if kw not in loaded_kw_set}
                unknown_loc = {kw: locs for kw, locs in self.unknown_keywords.items()
                               if kw in truly_unknown_set}
            reg_names = set()
            if self.reg_data:
                for t in self.reg_data.get('mem_tables', []):
                    reg_names.add(t.get('name', ''))
                for r in self.reg_data.get('registers', []):
                    reg_names.add(r.get('name', ''))
            known_ids = reg_names | {
                'Max', 'Max3', 'PacketByte', 'PacketByte0', 'PacketByte5',
                'PacketByte6', 'PacketByte11', 'PacketByte12', 'PacketByte13',
                'ParserResult', 'DsMacFwd', 'DsMacLrn', 'DsMacAing',
                'DsDestPort', 'Detect', 'Loop',
            }
            # 加入 reg_map 中所有 table/register 的 name 和 full_name
            if self.reg_map:
                for t in self.reg_map.mem_tables:
                    known_ids.add(t.name)
                    known_ids.add(t.full_name)
                    for attr in (t.name, t.full_name):
                        if attr.startswith('Ds') and len(attr) > 2:
                            known_ids.add(attr[2:])
                for r in self.reg_map.registers:
                    known_ids.add(r.name)
                    known_ids.add(r.full_name)
                    for attr in (r.name, r.full_name):
                        if attr.startswith('Ds') and len(attr) > 2:
                            known_ids.add(attr[2:])
            # 加入伪代码 .h 中定义的结构体名、enum 名、enum 成员名、typedef 名和全局变量（实例）名
            if self.spec_ast:
                for s in self.spec_ast.structs:
                    known_ids.add(s.name)
                for g in self.spec_ast.globals:
                    known_ids.add(g.name)
                for edef in getattr(self.spec_ast, 'enums', []) or []:
                    known_ids.add(edef.name)
                    for m in edef.members:
                        known_ids.add(m.name)
                for td in getattr(self.spec_ast, 'typedefs', []) or []:
                    known_ids.add(td.name)
                    if td.tag:
                        known_ids.add(td.tag)
                    for m in td.members:
                        known_ids.add(m.name)
            truly_unknown_set -= known_ids
            if truly_unknown_set:
                self._report_unknown_syntax(truly_unknown_set)
                # Build error list with location info
                error_list = []
                for kw in sorted(truly_unknown_set):
                    locs = unknown_loc.get(kw, [])
                    if locs:
                        # Map merged line to original file
                        loc_strs = []
                        for line_no, col_no in locs[:3]:  # Show first 3 locations
                            fname, real_line = self._resolve_source_line(line_no)
                            loc_strs.append(f"{fname}:{real_line}:{col_no}")
                        loc_info = ", ".join(loc_strs)
                        error_list.append(f"未知语法元素 '{kw}' 缺少 .ext 注册（位置: {loc_info}）")
                    else:
                        error_list.append(f"未知语法元素 '{kw}' 缺少 .ext 注册")
                msg_lines = ["ERROR: 发现未注册的语法元素，请创建对应 .ext 文件"]
                for kw in sorted(truly_unknown_set):
                    locs = unknown_loc.get(kw, [])
                    if locs:
                        fname, real_line = self._resolve_source_line(locs[0][0])
                        msg_lines.append(f"  · {kw}（首次出现在 {fname} 第 {real_line} 行）")
                    else:
                        msg_lines.append(f"  · {kw}")
                msg = "\n".join(msg_lines)
                print(msg, flush=True)
                log_path = self._write_error_log("Phase 6: Codegen",
                    "未注册的语法元素", error_list)
                print(f"错误日志已生成：{log_path}", flush=True)
                raise CompilationError(msg)

        _os.makedirs(self.output_dir, exist_ok=True)

        # ── output subfolder ──
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_subdir = _os.path.join(self.output_dir, f"build_{timestamp}")
        _os.makedirs(out_subdir, exist_ok=True)
        self._output_subdir = out_subdir

        # ── generated_unsupported_header_fragments.h ──
        self._gen_unsupported_fragments_file(out_subdir)

        # ── determine output names from source files ──
        reg_stems = [_file_stem(rp) for rp in self.reg_paths]
        drv_headers = [f"{rs}.h" for rs in reg_stems] if reg_stems else ["tinyReg.h"]

        # ── build generated_prototypes.h ──
        proto_lines: List[str] = []
        proto_lines.append("/* Auto-generated function/process prototypes */")
        proto_lines.append("#ifndef _GENERATED_PROTOTYPES_H_")
        proto_lines.append("#define _GENERATED_PROTOTYPES_H_")
        proto_lines.append("#include <stdint.h>")
        proto_lines.append("")
        proto_lines.append("/* Shared macros */")
        proto_lines.append("#define FIELD_INDEX_GET(parent, field, idx) \\")
        proto_lines.append("    ((idx) == 0 ? (parent).field##0 : \\")
        proto_lines.append("     (idx) == 1 ? (parent).field##1 : \\")
        proto_lines.append("     (idx) == 2 ? (parent).field##2 : \\")
        proto_lines.append("     (parent).field##3)")
        proto_lines.append("")
        proto_lines.append('#define Max(a, b) ((a) > (b) ? (a) : (b))')
        proto_lines.append('#define Max3(a, b, c) Max(Max(a, b), c)')
        proto_lines.append("")
        proto_lines.append("#ifdef __cplusplus")
        proto_lines.append('extern "C" {')
        proto_lines.append("#endif")
        if self.spec_ast:
            for func in self.spec_ast.functions:
                proto_lines.append(f"void {func.name}();")
            for proc in self.spec_ast.processes:
                proto_lines.append(f"void {proc.name}_tick();")
        proto_lines.append("#ifdef __cplusplus")
        proto_lines.append("}")
        proto_lines.append("#endif")
        proto_lines.append("")
        proto_lines.append("#endif /* _GENERATED_PROTOTYPES_H_ */")
        generated_prototypes = "\n".join(proto_lines)

        # ── generate CCodeGenerator ──
        codegen = CCodeGenerator(self.translation_unit, self.symtab,
                                 syntax_features=self.syntax_features,
                                 drv_header=drv_headers[0],
                                 drv_headers=drv_headers)

        # ── Append external function extern declarations to prototypes ──
        ext_funcs = codegen._collect_external_functions()
        if ext_funcs:
            ext_lines = codegen._gen_extern_decls(ext_funcs, record_status=False)
            if ext_lines:
                # Insert before the closing #endif
                proto_parts = generated_prototypes.rsplit("#endif", 1)
                if len(proto_parts) == 2:
                    generated_prototypes = proto_parts[0] + "\n".join(ext_lines) + "\n#endif" + proto_parts[1]

        # ================================================================
        #  MODE 1: single file  OR  merge-only
        # ================================================================
        if not self.project_mode or self.merge_only:
            # -- reg driver files (single reg, use merged map) --
            drv_gen = CRegDriverGenerator(self.reg_map)
            reg_h = drv_gen.generate_header(guard_suffix=reg_stems[0] if reg_stems else "tinyReg")
            reg_c = drv_gen.generate_source(header_name=reg_stems[0] if reg_stems else "tinyReg")

            h_path = _os.path.join(out_subdir, drv_headers[0])
            c_path = _os.path.join(out_subdir, f"{reg_stems[0]}.c" if reg_stems else "tinyReg.c")
            with open(h_path, "w", encoding="utf-8") as f:
                f.write(reg_h)
            with open(c_path, "w", encoding="utf-8") as f:
                f.write(reg_c)
            if self.verbose:
                print(f"    {h_path} ({len(reg_h)} bytes)")
                print(f"    {c_path} ({len(reg_c)} bytes)")

            # -- reg_drv_common.h --
            common_path = _os.path.join(out_subdir, "reg_drv_common.h")
            if "reg_drv_common.h" in reg_h:
                common_h = self._gen_common_header()
                with open(common_path, "w", encoding="utf-8") as f:
                    f.write(common_h)
                if self.verbose:
                    print(f"    {common_path} (shared macros)")

            if self.merge_only:
                # 合并模式：所有 .c 合成一个 merged.c
                main_code = codegen.generate()
                out_path = _os.path.join(out_subdir, "merged.c")
                with open(out_path, "w", encoding="utf-8") as f:
                    f.write(main_code)
                if self.verbose:
                    print(f"    {out_path} ({len(main_code)} bytes)")
            else:
                # 单文件模式：只输出 1 个 .c
                su = self.source_units[0] if self.source_units else None
                if su:
                    per_file_code = codegen.generate_source_single(su.ast, su.basename)
                else:
                    per_file_code = codegen.generate()
                spec_base = _os.path.basename(self.spec_path) if self.spec_path else "output.c"
                out_path = _os.path.join(out_subdir, spec_base)
                with open(out_path, "w", encoding="utf-8") as f:
                    f.write(per_file_code)
                if self.verbose:
                    print(f"    {out_path} ({len(per_file_code)} bytes)")

        # ================================================================
        #  MODE 2: project mode (include/ + src/) with per-file output
        # ================================================================
        if self.project_mode and not self.merge_only:
            inc_dir = _os.path.join(out_subdir, "include")
            src_dir = _os.path.join(out_subdir, "src")
            _os.makedirs(inc_dir, exist_ok=True)
            _os.makedirs(src_dir, exist_ok=True)

            # -- reg_drv_common.h --
            common_h = self._gen_common_header()
            with open(_os.path.join(inc_dir, "reg_drv_common.h"), "w", encoding="utf-8") as f:
                f.write(common_h)

            # -- generated_prototypes.h --
            with open(_os.path.join(inc_dir, "generated_prototypes.h"), "w", encoding="utf-8") as f:
                f.write(generated_prototypes)

            # -- generated_user_types.h (struct typedefs + extern declarations) --
            user_types_h = codegen.generate_user_types_h()
            with open(_os.path.join(inc_dir, "generated_user_types.h"), "w", encoding="utf-8") as f:
                f.write(user_types_h)

            # -- generated_user_globals.c (global variable definitions) --
            user_globals_c = codegen.generate_user_globals_c()
            with open(_os.path.join(src_dir, "generated_user_globals.c"), "w", encoding="utf-8") as f:
                f.write(user_globals_c)

            # -- Per-register driver files (use individual reg maps) --
            for i, rp in enumerate(self.reg_paths):
                rstem = _file_stem(rp)
                # Use individual reg map if available, else merged
                reg_map_for_file = self._individual_reg_maps[i] if i < len(self._individual_reg_maps) else self.reg_map
                drv_gen = CRegDriverGenerator(reg_map_for_file)
                reg_h = drv_gen.generate_header(guard_suffix=rstem)
                reg_c = drv_gen.generate_source(header_name=rstem)
                with open(_os.path.join(inc_dir, f"{rstem}.h"), "w", encoding="utf-8") as f:
                    f.write(reg_h)
                with open(_os.path.join(src_dir, f"{rstem}.c"), "w", encoding="utf-8") as f:
                    f.write(reg_c)

            # -- Header files: do NOT copy raw DSL .h to include/
            #    (they contain pseudo-C types like uint3/uint48 that aren't valid C)
            #    Struct/type definitions are generated by codegen inline.
            #    Only pass basenames for codegen to reference if needed.
            h_basenames: List[str] = []  # not included since structs are codegen'd

            # -- Per-spec .c files in src/ --
            for su in self.source_units:
                per_file_code = codegen.generate_source(su.ast, su.basename,
                    h_basenames=h_basenames)
                out_c_path = _os.path.join(src_dir, su.basename)
                with open(out_c_path, "w", encoding="utf-8") as f:
                    f.write(per_file_code)

            # -- Makefile --
            self._gen_makefile(out_subdir)

            if self.verbose:
                inc_files = _os.listdir(inc_dir)
                src_files = _os.listdir(src_dir)
                print(f"    Project: include/  ({len(inc_files)} files)")
                for fn in sorted(inc_files):
                    print(f"      {fn}")
                print(f"    Project: src/  ({len(src_files)} files)")
                for fn in sorted(src_files):
                    print(f"      {fn}")

        # ── Collect and report unsupported pseudo-C statements ──
        self._collect_and_report_unsupported_stmts(codegen, out_subdir)

        # ── Write semantic status log ──
        self._write_semantic_status_log(codegen, out_subdir)

    def _collect_and_report_unsupported_stmts(self, codegen, out_subdir: str) -> None:
        """Collect UnsupportedStmt nodes from AST and write an unsupported log."""
        from compiler.parser.ast_nodes import UnsupportedStmt as US

        all_unsupported: List[dict] = []

        def _walk_stmts(stmts):
            for s in (stmts or []):
                if isinstance(s, US):
                    all_unsupported.append({
                        'source_file': s.source_file,
                        'line': s.lineno,
                        'column': s.col_offset,
                        'category': s.category,
                        'reason': s.reason,
                        'original_text': s.original_text,
                    })
                # Recurse into compound statements
                if hasattr(s, 'stmts'):
                    _walk_stmts(getattr(s, 'stmts', []) or [])
                if hasattr(s, 'then_stmt'):
                    _walk_stmts([getattr(s, 'then_stmt', None)])
                if hasattr(s, 'else_stmt'):
                    _walk_stmts([getattr(s, 'else_stmt', None)])
                if hasattr(s, 'body'):
                    _walk_stmts([getattr(s, 'body', None)])
                if hasattr(s, 'cases'):
                    for c in (getattr(s, 'cases', []) or []):
                        _walk_stmts(getattr(c, 'stmts', []) or [])

        # Walk all processes and functions
        if self.spec_ast:
            for proc in self.spec_ast.processes:
                _walk_stmts(proc.body.stmts if proc.body else [])
            for func in self.spec_ast.functions:
                _walk_stmts(func.body.stmts if func.body else [])

        if not all_unsupported:
            return

        # Build report — differentiate hardware primitives vs unknown
        hw_categories = {
            "delay_primitive", "send_packet_primitive", "replace_primitive",
            "insert_primitive", "remove_primitive", "enqueue_primitive",
            "table_update_primitive", "hardware_primitive",
        }
        report: List[str] = []
        for i, u in enumerate(all_unsupported, 1):
            loc = u.get('source_file', '(unknown)')
            if u.get('line'):
                loc += f":{u['line']}"
                if u.get('column'):
                    loc += f":{u['column']}"
            cat = u.get('category', 'unknown_statement')
            if cat in hw_categories:
                label = "已识别但未建模硬件原语"
                status = "recognized hardware primitive, not modeled"
            else:
                label = "未知伪 C 语句"
                status = "not translated, emitted as TODO comment"
            report.append(
                f"[{i}] {label}\n"
                f"    源位置：{loc}\n"
                f"    类型：{cat}\n"
                f"    状态：{status}\n"
                f"    输出位置：{out_subdir}\n"
                f"    原始语句：\n"
                f"{self._indent_text(u.get('original_text', ''), '        ')}"
            )

        log_path = self._write_error_log(
            "Phase 6: Codegen",
            "伪 C 语句处理报告（硬件原语未建模 + 未知语句）",
            report,
            use_full=False,
            log_suffix="unsupported_stmts",
        )
        if self.verbose:
            print(f"不支持的伪 C 语句报告：{log_path}")
            for i, u in enumerate(all_unsupported, 1):
                print(f"    [{i}] {u.get('source_file','?')}:{u.get('line',0)}  "
                      f"{u.get('category','?')}")

    def _write_semantic_status_log(self, codegen, out_subdir: str) -> None:
        """Write semantic_status.log recording weak/placeholder semantics."""
        from compiler.utils.semantic_status import format_semantic_status_log
        records = getattr(codegen, 'semantic_status_records', [])
        if not records:
            return
        # Scan output files to find where generated code appears
        import os as _os
        out_files: "list[str]" = []
        for root, dirs, files in _os.walk(out_subdir):
            for fn in files:
                if fn.endswith('.c'):
                    out_files.append(_os.path.join(root, fn))
        # For each record, try to find generated_code in output files
        for r in records:
            for of_path in out_files:
                try:
                    with open(of_path, 'r', encoding='utf-8') as f:
                        lines = f.readlines()
                    for i, ln in enumerate(lines, 1):
                        if r.generated_code and r.generated_code in ln:
                            r.output_file = _os.path.relpath(of_path, _os.path.dirname(out_subdir))
                            r.output_line = i
                            break
                    if r.output_line:
                        break
                except Exception:
                    pass
        # Write the log
        log_path = _os.path.join(out_subdir, "semantic_status.log")
        log_text = format_semantic_status_log(records, output_dir=out_subdir)
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(log_text)
        print(f"语义状态日志已生成：{log_path}", flush=True)

    # ==================================================================
    # Error review output — preserves all input sources on failure
    # ==================================================================

    def _emit_error_review_output(self, phase_name: str) -> str:
        """Generate an error review directory with all input sources preserved.

        Called when compilation fails at any phase. Copies all .c, .h, and .txt
        input files into a structured error review directory along with
        diagnostic logs.

        Returns the path to the error review directory.
        """
        import os as _os
        import hashlib as _hashlib
        import json as _json
        import datetime as _dt
        import traceback as _tb

        # ── Determine error output directory ──
        base = self.output_dir.rstrip('/\\')
        err_dir = _os.path.join(base, "_err")
        if _os.path.isdir(err_dir):
            ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            err_dir = _os.path.join(base, f"_err_{ts}")
        _os.makedirs(err_dir, exist_ok=True)

        src_dir = _os.path.join(err_dir, "src")
        inc_dir = _os.path.join(err_dir, "include")
        reg_dir = _os.path.join(err_dir, "reg")
        diag_dir = _os.path.join(err_dir, "diagnostics")
        for d in (src_dir, inc_dir, reg_dir, diag_dir):
            _os.makedirs(d, exist_ok=True)

        # ── Manifest entries ──
        manifest: "list[dict]" = []

        def _sha256(filepath: str) -> str:
            try:
                h = _hashlib.sha256()
                with open(filepath, "rb") as f:
                    for chunk in iter(lambda: f.read(65536), b""):
                        h.update(chunk)
                return h.hexdigest()
            except Exception:
                return ""

        # ── Copy helper ──
        def _copy_input(src_path: str, dest_dir: str, role: str) -> str:
            """Copy a source file to dest_dir, handling name conflicts."""
            if not _os.path.isfile(src_path):
                return ""
            basename = _os.path.basename(src_path)
            dest_path = _os.path.join(dest_dir, basename)
            # Handle conflicts
            counter = 1
            name, ext = _os.path.splitext(basename)
            while _os.path.exists(dest_path):
                counter += 1
                dest_path = _os.path.join(dest_dir, f"{name}_{counter}{ext}")
            # Copy
            with open(src_path, "rb") as fsrc:
                with open(dest_path, "wb") as fdst:
                    fdst.write(fsrc.read())
            # Line count
            try:
                with open(src_path, "r", encoding="utf-8", errors="replace") as f:
                    lc = sum(1 for _ in f)
            except Exception:
                lc = 0
            manifest.append({
                "original_path": _os.path.abspath(src_path),
                "copied_path": _os.path.relpath(dest_path, err_dir),
                "role": role,
                "size": _os.path.getsize(src_path),
                "sha256": _sha256(src_path),
                "line_count": lc,
            })
            return dest_path

        # ── Copy all input files ──
        for cf in (getattr(self, 'c_files', []) or []):
            _copy_input(cf, src_dir, "c")
        for hf in (getattr(self, 'h_files', []) or []):
            _copy_input(hf, inc_dir, "header")
        for rp in (getattr(self, 'reg_paths', []) or []):
            _copy_input(rp, reg_dir, "reg")

        # ── Also copy spec_path if it's not in c_files ──
        sp = getattr(self, 'spec_path', '') or ''
        if sp and _os.path.isfile(sp) and sp not in (getattr(self, 'c_files', []) or []):
            _copy_input(sp, src_dir, "spec")

        # ── Copy unsupported fragments file if it exists ──
        uf_path = _os.path.join(self.output_dir, "generated_unsupported_header_fragments.h")
        if _os.path.isfile(uf_path):
            _copy_input(uf_path, diag_dir, "unsupported_fragments_file")

        # ── Write source manifest ──
        manifest_path = _os.path.join(diag_dir, "source_manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            _json.dump({
                "error_review_dir": _os.path.abspath(err_dir),
                "phase": phase_name,
                "timestamp": _dt.datetime.now().isoformat(),
                "files": manifest,
            }, f, indent=2, ensure_ascii=False)

        # ── Write compile_error.log ──
        error_log_content = self._build_error_review_log(phase_name)
        error_log_path = _os.path.join(diag_dir, "compile_error.log")
        with open(error_log_path, "w", encoding="utf-8") as f:
            f.write(error_log_content)

        # ── Write unknown_fragments.log ──
        unknown_log = self._build_unknown_fragments_log()
        unknown_path = _os.path.join(diag_dir, "unknown_fragments.log")
        with open(unknown_path, "w", encoding="utf-8") as f:
            f.write(unknown_log)

        # ── Write unsupported_fragments.log ──
        unsupported_log = self._build_unsupported_fragments_log()
        unsupported_path = _os.path.join(diag_dir, "unsupported_fragments.log")
        with open(unsupported_path, "w", encoding="utf-8") as f:
            f.write(unsupported_log)

        # ── Write source_index.log ──
        source_index = self._build_source_index_log()
        source_index_path = _os.path.join(diag_dir, "source_index.log")
        with open(source_index_path, "w", encoding="utf-8") as f:
            f.write(source_index)

        # ══════════════════════════════════════════════════════════
        # Extract and write failed_statements
        # ══════════════════════════════════════════════════════════
        from compiler.utils.diagnostics import extract_failed_statement

        frag_dir = _os.path.join(err_dir, "failed_statements")
        _os.makedirs(frag_dir, exist_ok=True)

        failed_list: "list[dict]" = []
        idx = [0]

        def _add_failed(sf, ln, col, ec, cat, reason, phase, mode="auto", el=0):
            idx[0] += 1
            stmt_text, pointer = extract_failed_statement(sf, ln, col, mode=mode, end_line=el)
            ext = 'hfrag' if (sf or '').endswith('.h') else ('rfrag' if (sf or '').endswith('.txt') else 'cfrag')
            safe_name = _os.path.basename(sf).replace('.', '_') if sf else 'unknown'
            safe_code = (ec or 'E').replace('/', '_').replace(' ', '_')
            fname = f"{idx[0]:03d}_{safe_code}_{safe_name}_L{ln}.{ext}"
            fpath = _os.path.join(frag_dir, fname)
            with open(fpath, "w", encoding="utf-8") as ff:
                ff.write(f"# 8M_FAILED_STATEMENT\n")
                ff.write(f"phase: {phase}\n")
                ff.write(f"error_code: {ec}\n")
                ff.write(f"category: {cat}\n")
                ff.write(f"source: {sf}:{ln}")
                if col > 0:
                    ff.write(f":{col}")
                ff.write(f"\nreason: {reason}\n")
                ff.write(f"fatal: true\n\n")
                ff.write(f"----- original statement -----\n")
                ff.write(stmt_text + '\n')
                if pointer:
                    ff.write(f"\n----- pointer -----\n")
                    ff.write(pointer + '\n')
            failed_list.append({
                'index': idx[0], 'phase': phase, 'error_code': ec,
                'category': cat, 'source_file': sf, 'line': ln, 'column': col,
                'end_line': el if el > 0 else ln, 'reason': reason,
                'statement_text': stmt_text, 'pointer_line': pointer,
                'fragment_path': _os.path.relpath(fpath, err_dir), 'fatal': True,
            })

        # From diagnostics
        for d in (getattr(self, '_error_review_diagnostics', []) or []):
            sf = d.get('file', '') or ''
            ln = d.get('line', 0) or 0
            if not sf or not ln:
                continue
            col = d.get('column', 0) or 0
            ec = d.get('error_code', 'E_UNKNOWN')
            msg = d.get('message', '')
            ph = d.get('phase', phase_name)
            mode = "auto"
            if 'E_LEX' in ec:
                mode = "lexer_error"
            elif 'E_PARSE' in ec:
                mode = "parser_error"
            elif 'E_HEADER' in ec:
                mode = "header_syntax_error"
            _add_failed(sf, ln, col, ec, ec.lower(), msg, ph, mode=mode)

        # From unknown fragments
        for uf in (getattr(self, '_unknown_fragments', []) or []):
            sf = uf.get('source_file', '') or ''
            ln = uf.get('line', 0) or 0
            if not sf or not ln:
                continue
            col = uf.get('column', 0) or 0
            cat = uf.get('category', 'unknown')
            reason = uf.get('reason', '')
            mode = "lexer_error" if "character" in cat else "auto"
            _add_failed(sf, ln, col, cat, cat, reason, phase_name, mode=mode)

        # From header unsupported fragments
        for frag in (getattr(self, 'unsupported_header_fragments', []) or []):
            sf = getattr(frag, 'source_file', '') or ''
            sl = getattr(frag, 'start_line', 0) or 0
            el = getattr(frag, 'end_line', 0) or 0
            if not sf or not sl:
                continue
            cat = getattr(frag, 'category', 'unsupported_header_fragment')
            reason = getattr(frag, 'reason', '')
            _add_failed(sf, sl, 1, "E_HEADER_UNSUPPORTED", cat, reason, phase_name,
                        mode="header_syntax_error", el=el)

        # Write failed_statements.log
        failed_log = self._build_failed_statements_log(failed_list)
        with open(_os.path.join(diag_dir, "failed_statements.log"), "w", encoding="utf-8") as f:
            f.write(failed_log)

        # Write error_summary.log
        summary_log = self._build_error_summary_log(phase_name, failed_list)
        with open(_os.path.join(diag_dir, "error_summary.log"), "w", encoding="utf-8") as f:
            f.write(summary_log)

        return _os.path.abspath(err_dir)

    def _build_error_review_log(self, phase_name: str) -> str:
        """Build content for diagnostics/compile_error.log."""
        import datetime as _dt
        lines: List[str] = []
        lines.append("=" * 60)
        lines.append(" 8m Compiler — Error Review Diagnostic")
        lines.append("=" * 60)
        lines.append(f"Timestamp : {_dt.datetime.now():%Y-%m-%d %H:%M:%S}")
        lines.append(f"Phase     : {phase_name}")
        lines.append(f"Status    : compilation failed")
        lines.append("")

        # Gather all diagnostic info
        all_diags: List[dict] = getattr(self, '_error_review_diagnostics', []) or []

        if all_diags:
            lines.append("-" * 60)
            lines.append(f" Total diagnostics: {len(all_diags)}")
            lines.append("-" * 60)
            for i, d in enumerate(all_diags, 1):
                lines.append(f"\n[{i}]")
                for key in ("phase", "error_code", "severity", "message",
                            "file", "line", "column", "source_line", "hint",
                            "traceback_text"):
                    val = d.get(key, "")
                    if val:
                        lines.append(f"  {key:14s}: {val}")
        else:
            lines.append("(No diagnostic details captured)")

        lines.append("")
        lines.append("=" * 60)
        return '\n'.join(lines) + '\n'

    def _build_unknown_fragments_log(self) -> str:
        """Build content for diagnostics/unknown_fragments.log."""
        import datetime as _dt
        lines: List[str] = []
        lines.append("=" * 60)
        lines.append(" 8m Compiler — Unknown / Unrecognized Fragments")
        lines.append("=" * 60)
        lines.append(f"Timestamp : {_dt.datetime.now():%Y-%m-%d %H:%M:%S}")
        lines.append("")

        # Use explicitly registered unknown fragments (E_LEX, semantic hard_errors, etc.)
        registered = getattr(self, '_unknown_fragments', []) or []

        if registered:
            lines.append(f"Total unknown/unrecognized items: {len(registered)}")
            lines.append("-" * 60)
            for i, f in enumerate(registered, 1):
                lines.append(f"\n[{i}] {f.get('category','?')}")
                loc = f.get('source_file', '?') or '?'
                if f.get('line'):
                    loc += f":{f['line']}"
                    if f.get('column'):
                        loc += f":{f['column']}"
                lines.append(f"    源位置：{loc}")
                lines.append(f"    状态：{f.get('status','?')}")
                lines.append(f"    原因：{f.get('reason','?')}")
                text = f.get('original_text', '')
                if text:
                    lines.append(f"    原始源码：")
                    for tl in text.split('\n'):
                        lines.append(f"        {tl}")
                    marker = f.get('marker', 0)
                    if marker and marker > 0:
                        lines.append(f"        {' ' * (marker - 1)}^")
        else:
            lines.append("(No unknown fragments detected)")

        lines.append("")
        lines.append("=" * 60)
        return '\n'.join(lines) + '\n'

    def _build_unsupported_fragments_log(self) -> str:
        """Build content for diagnostics/unsupported_fragments.log.

        Focuses on hardware primitives not modeled and other known-but-unmodeled items.
        """
        import datetime as _dt
        lines: List[str] = []
        lines.append("=" * 60)
        lines.append(" 8m Compiler — Known-but-Not-Modeled Items")
        lines.append("=" * 60)
        lines.append(f"Timestamp : {_dt.datetime.now():%Y-%m-%d %H:%M:%S}")
        lines.append("")

        # Collect from semantic_status_records (hardware_primitive / comment_statement)
        records = []
        # Try to get from codegen if available
        semantic = getattr(self, '_last_semantic_status_records', []) or []
        for r in semantic:
            if getattr(r, 'kind', '') in ('hardware_primitive', 'comment_statement'):
                records.append({
                    'name': getattr(r, 'name', '?'),
                    'source_file': getattr(r, 'source_file', ''),
                    'source_line': getattr(r, 'source_line', 0),
                    'source_text': getattr(r, 'source_text', ''),
                    'status': getattr(r, 'status', ''),
                    'kind': getattr(r, 'kind', ''),
                })

        if records:
            lines.append(f"Total known-but-not-modeled items: {len(records)}")
            lines.append("-" * 60)
            for i, r in enumerate(records, 1):
                lines.append(f"\n[{i}]")
                lines.append(f"  name        : {r.get('name','?')}")
                lines.append(f"  kind        : {r.get('kind','?')}")
                lines.append(f"  source_file : {r.get('source_file','?')}")
                lines.append(f"  source_line : {r.get('source_line',0)}")
                lines.append(f"  status      : {r.get('status','?')}")
                text = r.get('source_text', '')
                if text:
                    lines.append(f"  original    : {text}")
        else:
            lines.append("(No known-but-not-modeled items recorded)")

        lines.append("")
        lines.append("=" * 60)
        return '\n'.join(lines) + '\n'

    def _build_source_index_log(self) -> str:
        """Build source_index.log — per-file error index."""
        import datetime as _dt
        lines: List[str] = []
        lines.append("=" * 60)
        lines.append(" 8m Compiler — Source File Problem Index")
        lines.append("=" * 60)
        lines.append(f"Timestamp : {_dt.datetime.now():%Y-%m-%d %H:%M:%S}")
        lines.append("")

        # Gather all errors keyed by source file
        file_errors: dict[str, list] = {}
        diags = getattr(self, '_error_review_diagnostics', []) or []
        for d in diags:
            fpath = d.get('file', '') or '(unknown)'
            file_errors.setdefault(fpath, []).append({
                'code': d.get('error_code', 'E_UNKNOWN'),
                'line': d.get('line', 0),
                'column': d.get('column', 0),
                'message': d.get('message', ''),
                'source_line': d.get('source_line', ''),
            })

        unknown_frags = getattr(self, '_unknown_fragments', []) or []
        for uf in unknown_frags:
            fpath = uf.get('source_file', '') or '(unknown)'
            file_errors.setdefault(fpath, []).append({
                'code': uf.get('category', 'unknown'),
                'line': uf.get('line', 0),
                'column': uf.get('column', 0),
                'message': uf.get('reason', ''),
                'source_line': uf.get('original_text', ''),
                'marker': uf.get('marker', 0),
            })

        # ── Header unsupported fragments ──
        hdr_frags = getattr(self, 'unsupported_header_fragments', []) or []
        for frag in hdr_frags:
            fpath = getattr(frag, 'source_file', '') or '(unknown)'
            sl = getattr(frag, 'start_line', 0)
            el = getattr(frag, 'end_line', 0)
            loc_line = f"{sl}-{el}" if el > sl else str(sl)
            file_errors.setdefault(fpath, []).append({
                'code': 'unsupported_header_fragment',
                'line': sl,
                'column': 0,
                'message': f"{getattr(frag, 'reason', '')}，已输出到 generated_unsupported_header_fragments.h",
                'source_line': getattr(frag, 'original_text', ''),
                'marker': 0,
                'location_note': loc_line,
            })

        if not file_errors:
            lines.append("(No errors indexed)")
            lines.append("")
            lines.append("=" * 60)
            return '\n'.join(lines) + '\n'

        for fpath, errors in sorted(file_errors.items()):
            lines.append(f"文件：{fpath}")
            lines.append("-" * 40)
            for err in errors:
                loc = f"{fpath}"
                ln = err.get('location_note', '')
                if not ln and err.get('line'):
                    ln = str(err['line'])
                    if err.get('column'):
                        ln += f":{err['column']}"
                if ln:
                    loc += f":{ln}"
                lines.append(f"  [{err['code']}] {loc}")
                if err.get('source_line'):
                    raw_text = err['source_line']
                    if '\n' in raw_text:
                        for tl in raw_text.split('\n'):
                            lines.append(f"      {tl}")
                    else:
                        lines.append(f"      {raw_text.rstrip()}")
                    marker = err.get('marker', 0)
                    if marker and marker > 0:
                        lines.append(f"      {' ' * (marker - 1)}^")
                lines.append(f"      原因：{err.get('message', '?')}")
                lines.append("")
            lines.append("")

        lines.append("=" * 60)
        return '\n'.join(lines) + '\n'

    def _build_failed_statements_log(self, failed_list: "list[dict]") -> str:
        """Build content for diagnostics/failed_statements.log."""
        import datetime as _dt
        lines: List[str] = []
        lines.append("=" * 60)
        lines.append(" 8m Compiler — Failed Statements Report")
        lines.append("=" * 60)
        lines.append(f"Timestamp : {_dt.datetime.now():%Y-%m-%d %H:%M:%S}")
        lines.append(f"Total     : {len(failed_list)} failed statement(s)")
        lines.append("")

        for fs in failed_list:
            lines.append("-" * 60)
            lines.append(f"[{fs['index']}] {fs.get('error_code','?')} / {fs.get('category','?')}")
            lines.append(f"阶段：{fs.get('phase','?')}")
            lines.append(f"文件：{fs.get('source_file','?')}")
            loc = f"{fs.get('line',0)}"
            if fs.get('column', 0):
                loc += f":{fs['column']}"
            if fs.get('end_line', 0) > fs.get('line', 0):
                loc += f"-{fs['end_line']}"
            lines.append(f"位置：{loc}")
            lines.append(f"原因：{fs.get('reason','?')}")
            fp = fs.get('fragment_path', '')
            if fp:
                lines.append(f"片段：{fp}")
            lines.append("")
            lines.append("完整失败语句：")
            text = fs.get('statement_text', '')
            for tl in text.split('\n'):
                lines.append(f"    {tl}")
            ptr = fs.get('pointer_line', '')
            if ptr:
                lines.append(f"指针：")
                lines.append(f"    {ptr}")
            lines.append("")

        lines.append("=" * 60)
        return '\n'.join(lines) + '\n'

    def _build_error_summary_log(self, phase_name: str, failed_list: "list[dict]") -> str:
        """Build content for diagnostics/error_summary.log."""
        import datetime as _dt
        lines: List[str] = []
        lines.append("=" * 60)
        lines.append(" 8m Compiler — Error Summary")
        lines.append("=" * 60)
        lines.append(f"Timestamp : {_dt.datetime.now():%Y-%m-%d %H:%M:%S}")
        lines.append(f"Phase     : {phase_name}")
        lines.append(f"Status    : compilation failed")
        lines.append(f"Failed statements : {len(failed_list)}")
        lines.append("")

        # Group by error code
        by_code: dict[str, list] = {}
        for fs in failed_list:
            ec = fs.get('error_code', 'E_UNKNOWN')
            by_code.setdefault(ec, []).append(fs)
        for ec, items in sorted(by_code.items()):
            lines.append(f"  {ec}: {len(items)} occurrence(s)")
            for fs in items:
                lines.append(f"    - {fs.get('source_file','?')}:{fs.get('line',0)}  {fs.get('reason','?')[:80]}")
            lines.append("")

        lines.append("=" * 60)
        return '\n'.join(lines) + '\n'

    @staticmethod
    def _gen_common_header() -> str:
        macros = CRegDriverGenerator._gen_bitfield_macros()
        h = "#ifndef _REG_DRV_COMMON_H_\n#define _REG_DRV_COMMON_H_\n\n"
        h += "#include <stdint.h>\n\n"
        h += "\n".join(macros) + "\n\n"
        h += "#endif /* _REG_DRV_COMMON_H_ */\n"
        return h

    @staticmethod
    def _gen_makefile(out_dir: str) -> None:
        import os as _os
        src_dir = _os.path.join(out_dir, "src")
        src_files = sorted(_os.listdir(src_dir)) if _os.path.isdir(src_dir) else []
        src_objs = [fn.replace(".c", ".o") for fn in src_files if fn.endswith(".c")]
        mf = _os.path.join(out_dir, "Makefile")
        with open(mf, "w", encoding="utf-8") as f:
            f.write("CC = gcc\n")
            f.write("CFLAGS = -std=c11 -Wall -Wextra -Iinclude\n\n")
            f.write(f"OBJS = {' '.join(src_objs)}\n\n")
            f.write("all: output\n\n")
            f.write("output: $(OBJS)\n")
            f.write('\t$(CC) $(CFLAGS) -o $@ $^\n\n')
            for obj in src_objs:
                src = obj.replace(".o", ".c")
                f.write(f"{obj}: src/{src}\n")
                f.write(f'\t$(CC) $(CFLAGS) -c -o $@ $<\n\n')
            f.write("clean:\n")
            f.write('\trm -f $(OBJS) output\n')
            f.write("\n.PHONY: all clean\n")
