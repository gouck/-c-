"""
compiler/semantic/name_validator.py
Checks user-defined names (process, variable, register, table, field, header declarations)
for conflicts with C language keywords.
"""

from __future__ import annotations

import re
from typing import List, Optional

from compiler.utils.diagnostics import Diagnostic
from compiler.parser.ast_nodes import (
    AssignStmt, CompoundAssignStmt, CompoundStmt, Expr, ForStmt,
    FunctionDef, GlobalVarDecl, IdentifierExpr, IncDecStmt, ProcessDef,
    PseudoCModel, StructDef, VarDeclStmt, IfStmt, WhileStmt, SwitchStmt,
    CaseStmt,
)

# C99/C11 keywords that cannot be used as user identifiers
_C_KEYWORDS: set = {
    "auto", "break", "case", "char", "const", "continue", "default", "do",
    "double", "else", "enum", "extern", "float", "for", "goto", "if",
    "inline", "int", "long", "register", "restrict", "return", "short",
    "signed", "sizeof", "static", "struct", "switch", "typedef", "union",
    "unsigned", "void", "volatile", "while",
    "_Bool", "_Complex", "_Imaginary",
}

# C keywords that the codegen already handles (sanitises with _ prefix)
# These should NOT be flagged as errors for reg_map fields.
_CODEGEN_HANDLED_KEYWORDS = {"static"}

# ---------------------------------------------------------------------------
# Header-file scanner (regex-based, no PseudoCLexer needed)
# ---------------------------------------------------------------------------

# Patterns for declarations in C header files
_RE_EXTERN_DECL = re.compile(
    r'^[ \t]*extern[ \t]+([\w\t *]+?)[ \t]+(\w+)[ \t]*;',
    re.MULTILINE,
)
_RE_FUNC_DECL = re.compile(
    r'^[ \t]*(?!(?:extern|static|typedef|struct|enum|union|#|//|/\*))[ \t]*'
    r'([\w\t *]+?)[ \t]+(\w+)[ \t]*\(([^)]*)\)[ \t]*;',
    re.MULTILINE,
)
_RE_STRUCT_DEF = re.compile(
    r'^[ \t]*struct[ \t]+(\w+)[ \t]*\{',
    re.MULTILINE,
)
_RE_TYPEDEF_STRUCT = re.compile(
    r'^\s*typedef\s+struct\s+\w*\s*\{[^}]*\}\s*(\w+)\s*;',
    re.MULTILINE | re.DOTALL,
)
# Pattern to extract struct body for field-name scanning
_RE_STRUCT_BODY = re.compile(
    r'(?:typedef\s+)?struct\s+(?:(\w+)\s*)?\{([^}]*(?:\{[^}]*\}[^}]*)*)\}',
    re.MULTILINE | re.DOTALL,
)
# Pattern for a single field declaration inside a struct body:
#   type name;  or  type name[bits];
_RE_FIELD_DECL = re.compile(
    r'(?:^|;)[ \t]*[\w\t *]+[ \t]+(\w+)[ \t]*(?:\[[^\]]*\])?[ \t]*;',
    re.MULTILINE,
)


def _col_of_group(text: str, match: re.Match, group_idx: int) -> int:
    """Calculate the 1-based column of a regex capture group within *text*."""
    start = match.start(group_idx)
    # Count newlines backwards from start to find line start
    line_start = text.rfind('\n', 0, start) + 1  # +1 because rfind returns -1
    return start - line_start + 1


def _scan_header_for_keywords(content: str, filepath: str) -> List[Diagnostic]:
    """Scan a C header file's raw text for identifier/keyword conflicts.

    Handles files with ``#`` directives that cannot be tokenized by
    PseudoCLexer.
    """
    errors: List[Diagnostic] = []

    # Remove comments so they don't confuse the regexes
    cleaned = _strip_c_comments(content)

    for m in _RE_EXTERN_DECL.finditer(cleaned):
        name = m.group(2)
        if name in _C_KEYWORDS:
            line = content[:m.start()].count('\n') + 1
            col = _col_of_group(cleaned, m, 2)
            errors.append(Diagnostic(
                severity="error",
                message=f"header 变量名与 C 关键字冲突：{name}",
                file=filepath,
                line=line,
                column=col,
            ))

    for m in _RE_FUNC_DECL.finditer(cleaned):
        name = m.group(2)
        fline = content[:m.start()].count('\n') + 1
        fcol = _col_of_group(cleaned, m, 2)
        if name in _C_KEYWORDS:
            errors.append(Diagnostic(
                severity="error",
                message=f"header 函数名与 C 关键字冲突：{name}",
                file=filepath,
                line=fline,
                column=fcol,
            ))
        # Also check parameter names
        params_str = m.group(3)
        if params_str.strip():
            for param in params_str.split(','):
                param = param.strip()
                if not param:
                    continue
                # param looks like "uint32_t name" or "int *name" — get last word
                parts = param.split()
                if parts:
                    pname = parts[-1].lstrip('*')
                    if pname in _C_KEYWORDS:
                        errors.append(Diagnostic(
                            severity="error",
                            message=f"header 参数名与 C 关键字冲突：{pname}",
                            file=filepath,
                            line=fline,
                            column=fcol,
                        ))

    for m in _RE_STRUCT_DEF.finditer(cleaned):
        name = m.group(1)
        if name in _C_KEYWORDS:
            line = content[:m.start()].count('\n') + 1
            col = _col_of_group(cleaned, m, 1)
            errors.append(Diagnostic(
                severity="error",
                message=f"header 结构体名与 C 关键字冲突：{name}",
                file=filepath,
                line=line,
                column=col,
            ))

    # Scan inside struct bodies for field-name keyword conflicts
    for sm in _RE_STRUCT_BODY.finditer(cleaned):
        struct_name = sm.group(1) or "anonymous"
        body = sm.group(2)
        # Find field declarations: type name;
        for fm in _RE_FIELD_DECL.finditer(body):
            field_name = fm.group(1)
            if field_name in _C_KEYWORDS:
                # Calculate line: start of struct + offset within body
                base_line = content[:sm.start()].count('\n') + 1
                inner_offset = body[:fm.start()].count('\n')
                line = base_line + inner_offset
                # Calculate column of field name within the body
                col = _col_of_group(body, fm, 1)
                errors.append(Diagnostic(
                    severity="error",
                    message=f"header 字段名与 C 关键字冲突：{field_name}（结构体 {struct_name}）",
                    file=filepath,
                    line=line,
                    column=col,
                ))

    return errors


def _strip_c_comments(text: str) -> str:
    """Remove C-style comments (// and /* */) so regexes aren't confused."""
    # Remove /* ... */
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
    # Remove //
    text = re.sub(r'//[^\n]*', '', text)
    return text


# ---------------------------------------------------------------------------
# AST walker – scans for implicitly-declared variables on LHS of assignments
# ---------------------------------------------------------------------------

def _walk_ast_for_variable_names(
    node, source_file: str, errors: List[Diagnostic]
) -> None:
    """Recursively walk the AST looking for variable names that are C keywords.

    This catches patterns like ``const = 1;`` where the variable is
    auto-declared (not present in the top-level globals list).
    """
    if node is None:
        return

    # Check VarDeclStmt (explicit declaration)
    if isinstance(node, VarDeclStmt):
        if node.name in _C_KEYWORDS:
            errors.append(Diagnostic(
                severity="error",
                message=f"变量名与 C 关键字冲突：{node.name}",
                file=getattr(node, 'source_file', '') or source_file,
                line=getattr(node, 'lineno', 0),
                column=getattr(node, 'col_offset', 0),
            ))

    # Check AssignStmt LHS (auto-declared variable)
    if isinstance(node, AssignStmt):
        _check_expr_for_keyword(node.lhs, source_file, errors)

    # Check CompoundAssignStmt LHS
    if isinstance(node, CompoundAssignStmt):
        _check_expr_for_keyword(node.lhs, source_file, errors)

    # Check IncDecStmt operand
    if isinstance(node, IncDecStmt):
        _check_expr_for_keyword(node.operand, source_file, errors)

    # Check ForStmt init (may contain VarDeclStmt)
    if isinstance(node, ForStmt):
        if isinstance(node.init, VarDeclStmt) and node.init.name in _C_KEYWORDS:
            errors.append(Diagnostic(
                severity="error",
                message=f"循环变量名与 C 关键字冲突：{node.init.name}",
                file=getattr(node.init, 'source_file', '') or source_file,
                line=getattr(node.init, 'lineno', 0),
                column=getattr(node.init, 'col_offset', 0),
            ))

    # Recurse into children
    for child in _get_ast_children(node):
        _walk_ast_for_variable_names(child, source_file, errors)


def _check_expr_for_keyword(expr, source_file: str, errors: List[Diagnostic]) -> None:
    """If *expr* is a bare IdentifierExpr that is a C keyword, report it."""
    if isinstance(expr, IdentifierExpr) and expr.name in _C_KEYWORDS:
        errors.append(Diagnostic(
            severity="error",
            message=f"变量名与 C 关键字冲突：{expr.name}",
            file=expr.source_file or source_file,
            line=expr.lineno,
            column=expr.col_offset,
        ))


def _get_ast_children(node):
    """Yield all direct AST-node children of *node*."""
    if isinstance(node, CompoundStmt):
        yield from node.stmts
    elif isinstance(node, (ProcessDef, FunctionDef)):
        if node.body:
            yield node.body
    elif isinstance(node, ForStmt):
        if node.init:
            yield node.init
        if node.cond:
            yield node.cond
        if node.incr:
            yield node.incr
        if node.body:
            yield node.body
    elif isinstance(node, VarDeclStmt):
        if node.init:
            yield node.init
    elif isinstance(node, IfStmt):
        if node.cond:
            yield node.cond
        if node.then_stmt:
            yield node.then_stmt
        if node.else_stmt:
            yield node.else_stmt
    elif isinstance(node, WhileStmt):
        if node.cond:
            yield node.cond
        if node.body:
            yield node.body
    elif isinstance(node, SwitchStmt):
        if node.expr:
            yield node.expr
        for case in node.cases:
            if case.stmt:
                yield case.stmt
    elif isinstance(node, CaseStmt):
        if node.stmt:
            yield node.stmt


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def validate_c_keyword_conflicts(
    spec_ast: Optional[PseudoCModel],
    reg_map,
    h_files: List[str],
    source_file: str = "",
) -> List[Diagnostic]:
    """Check all user-defined names for C keyword conflicts.

    Args:
        spec_ast: The PseudoCModel AST.
        reg_map: The RegMapDef with mem_tables and registers.
        h_files: List of header file paths (used for source location).
        source_file: Fallback source file name.

    Returns:
        List of Diagnostic objects for all keyword conflicts found.
    """
    errors: List[Diagnostic] = []

    # ── A. Check AST process / function / struct / global names ──
    if spec_ast:
        for proc in spec_ast.processes:
            if proc.name in _C_KEYWORDS:
                errors.append(Diagnostic(
                    severity="error",
                    message=f"process 名称与 C 关键字冲突：{proc.name}",
                    file=getattr(proc, 'source_file', '') or source_file,
                    line=getattr(proc, 'lineno', 0),
                    column=getattr(proc, 'col_offset', 0),
                ))

        for func in spec_ast.functions:
            if func.name in _C_KEYWORDS:
                errors.append(Diagnostic(
                    severity="error",
                    message=f"函数名与 C 关键字冲突：{func.name}",
                    file=getattr(func, 'source_file', '') or source_file,
                    line=getattr(func, 'lineno', 0),
                    column=getattr(func, 'col_offset', 0),
                ))

        for g in spec_ast.globals:
            if g.name in _C_KEYWORDS:
                errors.append(Diagnostic(
                    severity="error",
                    message=f"全局变量名与 C 关键字冲突：{g.name}",
                    file=getattr(g, 'source_file', '') or source_file,
                    line=getattr(g, 'lineno', 0),
                    column=getattr(g, 'col_offset', 0),
                ))

        for sdef in spec_ast.structs:
            if sdef.name in _C_KEYWORDS:
                errors.append(Diagnostic(
                    severity="error",
                    message=f"结构体名与 C 关键字冲突：{sdef.name}",
                    file=getattr(sdef, 'source_file', '') or source_file,
                    line=getattr(sdef, 'lineno', 0),
                    column=getattr(sdef, 'col_offset', 0),
                ))
            # Struct field names are checked by _scan_header_for_keywords
            # for .h files.  .c file structs are validated by the parser.

        # ── A1b. Check enum names and member names ──
        for edef in getattr(spec_ast, 'enums', []) or []:
            if edef.name in _C_KEYWORDS:
                errors.append(Diagnostic(
                    severity="error",
                    message=f"enum 名称与 C 关键字冲突：{edef.name}",
                    file=getattr(edef, 'source_file', '') or source_file,
                    line=getattr(edef, 'lineno', 0),
                    column=getattr(edef, 'col_offset', 0),
                ))
            seen_members: set[str] = set()
            for m in edef.members:
                if m.name in _C_KEYWORDS:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"enum 成员名与 C 关键字冲突：{m.name}",
                        file=getattr(m, 'source_file', '') or source_file,
                        line=getattr(m, 'lineno', 0),
                        column=getattr(m, 'col_offset', 0),
                    ))
                if m.name in seen_members:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"enum 成员重复：{m.name}（enum {edef.name}）",
                        file=getattr(m, 'source_file', '') or source_file,
                        line=getattr(m, 'lineno', 0),
                        column=getattr(m, 'col_offset', 0),
                    ))
                seen_members.add(m.name)

        # ── A1c. Check typedef names ──
        for td in getattr(spec_ast, 'typedefs', []) or []:
            if td.name in _C_KEYWORDS:
                errors.append(Diagnostic(
                    severity="error",
                    message=f"typedef 名与 C 关键字冲突：{td.name}",
                    file=getattr(td, 'source_file', '') or source_file,
                    line=getattr(td, 'lineno', 0),
                    column=getattr(td, 'col_offset', 0),
                ))
            if td.tag and td.tag in _C_KEYWORDS:
                errors.append(Diagnostic(
                    severity="error",
                    message=f"struct/enum tag 与 C 关键字冲突：{td.tag}",
                    file=getattr(td, 'source_file', '') or source_file,
                    line=getattr(td, 'lineno', 0),
                    column=getattr(td, 'col_offset', 0),
                ))
            for f in td.fields:
                if f.name in _C_KEYWORDS:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"typedef struct 字段名与 C 关键字冲突：{f.name}",
                        file=getattr(td, 'source_file', '') or source_file,
                        line=getattr(td, 'lineno', 0),
                        column=getattr(td, 'col_offset', 0),
                    ))
            seen_td_members: set[str] = set()
            for m in td.members:
                if m.name in _C_KEYWORDS:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"typedef enum 成员名与 C 关键字冲突：{m.name}",
                        file=getattr(m, 'source_file', '') or source_file,
                        line=getattr(m, 'lineno', 0),
                        column=getattr(m, 'col_offset', 0),
                    ))
                if m.name in seen_td_members:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"typedef enum 成员重复：{m.name}（typedef {td.name}）",
                        file=getattr(m, 'source_file', '') or source_file,
                        line=getattr(m, 'lineno', 0),
                        column=getattr(m, 'col_offset', 0),
                    ))
                seen_td_members.add(m.name)

        # ── A2. Walk all process/function bodies for auto-declared variables ──
        for proc in spec_ast.processes:
            _walk_ast_for_variable_names(proc, source_file, errors)
        for func in spec_ast.functions:
            _walk_ast_for_variable_names(func, source_file, errors)

    # ── B. Check reg_map table/register/field names ──
    if reg_map:
        for t in reg_map.mem_tables:
            for name in (t.name, t.full_name):
                if name and name in _C_KEYWORDS:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"寄存器/表名与 C 关键字冲突：{name}",
                        file=getattr(t, 'src_file', '') or source_file,
                        line=getattr(t, 'src_line', 0),
                        column=getattr(t, 'src_col', 0) or 1,
                    ))
            for f in t.fields:
                if f.name in _C_KEYWORDS and f.name not in _CODEGEN_HANDLED_KEYWORDS:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"寄存器字段名与 C 关键字冲突：{f.name}",
                        file=getattr(f, 'src_file', '') or source_file,
                        line=getattr(f, 'src_line', 0),
                        column=getattr(f, 'src_col', 0) or 1,
                    ))

        for r in reg_map.registers:
            for name in (r.name, r.full_name):
                if name and name in _C_KEYWORDS:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"寄存器/表名与 C 关键字冲突：{name}",
                        file=getattr(r, 'src_file', '') or source_file,
                        line=getattr(r, 'src_line', 0),
                        column=getattr(r, 'src_col', 0) or 1,
                    ))
            for f in r.fields:
                if f.name in _C_KEYWORDS and f.name not in _CODEGEN_HANDLED_KEYWORDS:
                    errors.append(Diagnostic(
                        severity="error",
                        message=f"寄存器字段名与 C 关键字冲突：{f.name}",
                        file=getattr(f, 'src_file', '') or source_file,
                        line=getattr(f, 'src_line', 0),
                        column=getattr(f, 'src_col', 0) or 1,
                    ))

    # ── C. Scan header files for extern/function/struct keyword conflicts ──
    for hf in h_files:
        try:
            with open(hf, 'r', encoding='utf-8', errors='replace') as fh:
                content = fh.read()
            errors.extend(_scan_header_for_keywords(content, hf))
        except OSError:
            pass

    return errors
