"""
compiler/codegen/c_codegen.py
C code generator for the 8m compiler.
Walks the PseudoCModel AST and emits compilable C99 code.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from compiler.parser.ast_nodes import (
    BitVectorType, BoolType, StructType, Type,
    IdentifierExpr, IntLiteral, BinLiteral, HexLiteral,
    BinaryOpExpr, UnaryOpExpr, FieldAccessExpr, BitSliceExpr,
    BitIndexExpr, FieldIndexExpr, CompositeFieldExpr,
    ConcatExpr, FunctionCallExpr, MaxMinExpr, RangeExpr,
    Expr,
    CompoundStmt, WhileStmt, ForStmt, IfStmt, SwitchStmt, CaseStmt,
    AssignStmt, CompoundAssignStmt, IncDecStmt,
    TableReadStmt, TableWriteStmt, ExprStmt, VarDeclStmt,
    DelayStmt, EnqueueStmt, ReplaceStmt, InsertStmt, RemoveStmt,
    SendStmt, ReturnStmt, BreakStmt, UnsupportedStmt,
    Stmt,
    FunctionDef, ProcessDef, StructDef, GlobalVarDecl,
    FieldDecl, TranslationUnit,
    EnumDecl, EnumMember, TypedefDecl,
)
from compiler.semantic.symbol_table import SymbolTable
from compiler.codegen.cpp_reg_driver_gen import _sanitise_c_name
from compiler.utils.semantic_status import SemanticStatusRecord
from compiler.utils.diagnostics import Diagnostic, DiagnosticError, get_source_line


# ======================================================================
# Module-level helpers
# ======================================================================

def _get_source_line_for_node(node) -> str:
    """Get the source line text for an AST node."""
    if node is None:
        return ""
    sl = getattr(node, 'source_line', '') or ''
    if sl:
        return sl
    sf = getattr(node, 'source_file', '') or ''
    ln = getattr(node, 'lineno', 0) or getattr(node, 'line', 0) or 0
    if sf and ln > 0:
        return get_source_line(sf, ln)
    return ""


# C keywords that must be prefixed with __ in field access
_C_KEYWORDS = {"static", "const", "volatile", "register", "auto", "extern", "typedef", "enum"}

# Field name aliases: pseudo-C name → actual reg_drv.h field name
_FIELD_ALIASES: "dict[str, str]" = {
    "PriorAssignCtl.ip0Addr": "PriorAssignCtl.ip0AddrBit127To96",
    "PriorAssignCtl.ip0Mask": "PriorAssignCtl.ip0MaskBit127To96",
    "PriorAssignCtl.ip1Addr": "PriorAssignCtl.ip1AddrBit127To96",
    "PriorAssignCtl.ip1Mask": "PriorAssignCtl.ip1MaskBit127To96",
}

# Composite field map: parent.field → list of (sub_field_name, width)
# e.g. LoopDetectCtl.loopMac[47:0] = {loopMacHi[15:0], loopMacLo[31:0]}
# Auto-detected at runtime via _init_composite_fields()
_COMPOSITE_FIELDS: "dict[str, list[tuple[str, int]]]" = {
    "LoopDetectCtl.loopMac": [("loopMacHi", 16), ("loopMacLo", 32)],
}

# Table name aliases: pseudo-C name → actual reg_drv.h mem-array name
_TABLE_ALIASES: "dict[str, str]" = {
}

# Typo 自动纠正ions for known misspellings in 8mSpec
_NAME_CORRECTIONS: "dict[str, str]" = {
    "PacketBypte": "PacketByte",
    "DsMacAing": "DsMacAging",
}

# Known variable bit-widths used in concat expressions.
# These are derived from the DSL's domain knowledge (tinyReg field widths,
# explicit [hi:lo] annotations, etc.) where automatic width inference
# cannot reach (e.g. parser→switch cross-function variables).
_KNOWN_VAR_WIDTHS: "dict[str, int]" = {
    "prMacDa": 48,       # MAC destination address (6 bytes)
    "prMacSa": 48,       # MAC source address (6 bytes)
    "giFid": 12,         # FID from DsVlan.fid[11:0]
    "piFid": 12,         # same as giFid
    "prVlanId": 12,      # VLAN ID [11:0]
    "piVlanId": 12,      # VLAN ID (copy)
    "giVid": 12,         # VLAN ID (may be portVid or prVlanId)
    "piPortVid": 12,     # Port default VLAN ID
    "prVlanPrior": 3,    # VLAN priority [2:0]
    "piPrior": 2,        # Final priority [1:0]
    "piPortPrior": 2,    # Port priority [1:0]
    "piVlanPrior": 2,    # VLAN priority [1:0]
    "piDscpPrior": 2,    # DSCP priority [1:0]
    "piMacDaPrior": 2,   # MAC DA priority [1:0]
    "piIpAddrPrior": 2,  # IP address priority [1:0]
    "piVlanMember": 10,  # VLAN member bitmap
    "piFwdBmp": 10,      # Forwarding bitmap [9:0]
    "piUntagFlag": 10,   # Untag flag [9:0]
    "piSrcPort": 3,      # Source port [2:0]
    "piDestPort": 3,     # Destination port [2:0]
    "piPktLength": 14,   # Packet length
    "giPldOffset": 8,    # Payload offset
    "giHashIdx": 9,      # Hash index [8:0]
    "giLrnHash": 9,      # Learn hash index [8:0]
    "giLrnSubIdx": 2,    # Learn sub-index (way) [1:0]
    "piLoopTtl": 4,      # Loop detect TTL [3:0]
    "prLoopTtl": 4,      # Loop detect TTL (copy)
    "piPktTagged": 1,    # Packet tagged flag
    "prExistVlan": 1,    # Existing VLAN flag
    "piOutNoVlan": 1,    # Output no-VLAN flag
    "piIsLoopDetect": 1, # Is loop detection
    "prIsLoopDetection": 1,
    "prIsArp": 1,
    "prIsIpv4": 1,
    "prIsIpv6": 1,
    "piBcast": 1,        # Broadcast flag
    "piMcast": 1,        # Multicast flag
    "piBrgHit": 1,       # Bridge hit flag
    "piDiscard": 1,      # Discard flag
    "piFlooding": 1,     # Flooding flag
    "piLrnDisable": 1,
    "piAllowBrg2Src": 1,
    "giVlanHit": 1,
    "giLrnHit": 1,
    "giLrnNew": 1,
    "giLruLrn": 1,
    "piRmaMode": 1,
    "piPortMirror": 1,
    "piVlanMirror": 1,
    "piEgressFilter": 1,
    "piLeakyUcast": 1,
    "piLeakyMcast": 1,
    "piLeakyBcast": 1,
    "piLeakyArp": 1,
    "piLeakyMirror": 1,
    "pi1qBasedVlan": 1,
    "pi1qPriorEn": 1,
}


# ======================================================================
# CCodeGenerator
# ======================================================================

class CCodeGenerator:
    """从8m AST生成可编译的C99代码"""

    def __init__(self, ast: TranslationUnit, symbol_table: SymbolTable,
                 syntax_features: Optional[Dict[str, bool]] = None,
                 drv_header: str = "reg_drv.h",
                 drv_headers: Optional[List[str]] = None) -> None:
        self.ast = ast
        self.symtab = symbol_table
        self.syntax_features: Dict[str, bool] = syntax_features or {}
        self.drv_header: str = drv_header
        self.drv_headers: List[str] = drv_headers or [drv_header]
        self._indent_level: int = 0
        # per-process state tracking for nested-while FSMs
        self._process_vars: Dict[str, str] = {}
        self._fsm_state: int = 0
        self._in_process: bool = False
        self._declared_vars: set[str] = set()
        # Track variable bit widths inferred from assignments / declarations
        self._var_widths: Dict[str, int] = {}
        # Track table way bits: table_name → number of bits for the way index
        self._table_way_bits: Dict[str, int] = {}
        # Auto-detect composite fields from reg map
        self._init_composite_fields()
        # Semantic status records (weak semantics / placeholder semantics)
        self.semantic_status_records: List[SemanticStatusRecord] = []
        self._output_line_counter: int = 1  # current output line number
        # AST node context stack for error location tracking
        self._node_stack: list = []

    # ==================================================================
    # Node context & exception wrapping
    # ==================================================================

    from contextlib import contextmanager

    @contextmanager
    def _node_context(self, node):
        """Context manager that pushes *node* onto the internal stack
        so that any unhandled exception can be wrapped with source
        location information."""
        if node is not None:
            self._node_stack.append(node)
        try:
            yield
        except DiagnosticError:
            raise
        except Exception as e:
            current = self._node_stack[-1] if self._node_stack else node
            raise self._wrap_codegen_exception(e, current) from e
        finally:
            if node is not None and self._node_stack:
                self._node_stack.pop()

    def _wrap_codegen_exception(self, exc: Exception, node) -> "DiagnosticError":
        """Wrap an arbitrary exception into a DiagnosticError with source location."""
        import traceback as _tb
        src_file = getattr(node, 'source_file', '') or ''
        src_line = getattr(node, 'lineno', 0) or getattr(node, 'line', 0) or 0
        src_col = getattr(node, 'col_offset', 0) or getattr(node, 'column', 0) or 0
        src_text = _get_source_line_for_node(node)
        diag = Diagnostic(
            severity="error",
            phase="Phase 6: Code Generation",
            error_code="E_CODEGEN_INTERNAL",
            message=f"编译器内部错误：{exc}",
            file=src_file,
            line=src_line,
            column=src_col,
            source_line=src_text,
            hint="当前错误发生在代码生成阶段。请检查该语句相关变量是否缺少声明、位宽或类型。",
            traceback_text=_tb.format_exc(),
        )
        return DiagnosticError(diag, original=exc)

    def _init_composite_fields(self) -> None:
        """Scan reg_map for Hi/Lo field pairs and multi-part fields, add to _COMPOSITE_FIELDS."""
        if self.ast.reg_map is None:
            return
        import re
        for reg in self.ast.reg_map.registers:
            # -- Hi/Lo pairs: e.g. portMacHi + portMacLo → portMac --
            fields_by_base: Dict[str, List[tuple]] = {}
            for f in reg.fields:
                m = re.match(r'^(.+?)(Hi|Lo)$', f.name)
                if m:
                    base = m.group(1)
                    suf = m.group(2)
                    w = f.hi_bit - f.lo_bit + 1
                    if base not in fields_by_base:
                        fields_by_base[base] = []
                    fields_by_base[base].append((suf, w, f.name))
            for base, parts in fields_by_base.items():
                hi_part = next((p for p in parts if p[0] == 'Hi'), None)
                lo_part = next((p for p in parts if p[0] == 'Lo'), None)
                if hi_part and lo_part:
                    key = f"{reg.name}.{base}"
                    if key not in _COMPOSITE_FIELDS:
                        _COMPOSITE_FIELDS[key] = [
                            (hi_part[2], hi_part[1]),
                            (lo_part[2], lo_part[1]),
                        ]

            # -- Multi-part fields: Bit127To96, Bit95To64, Bit63To32, Bit31To0 --
            multi_parts: Dict[str, Dict[str, tuple]] = {}
            for f in reg.fields:
                m = re.match(r'^(.+?)Bit(\d+)To(\d+)$', f.name)
                if m:
                    base = m.group(1)
                    hi_bit = int(m.group(2))
                    lo_bit = int(m.group(3))
                    w = f.hi_bit - f.lo_bit + 1
                    if base not in multi_parts:
                        multi_parts[base] = {}
                    multi_parts[base][hi_bit] = (f.name, w, hi_bit, lo_bit)
            for base, parts_dict in multi_parts.items():
                if len(parts_dict) >= 2:
                    # Sort by hi_bit descending (MSB first)
                    sorted_parts = sorted(parts_dict.values(), key=lambda x: -x[2])
                    key = f"{reg.name}.{base}"
                    if key not in _COMPOSITE_FIELDS:
                        _COMPOSITE_FIELDS[key] = [(p[0], p[1]) for p in sorted_parts]

    # ==================================================================
    # helpers
    # ==================================================================

    @staticmethod
    def _is_packet_byte_index(name: str) -> "Optional[int]":
        """If name is 'PacketByte<N>', return N as int; else None."""
        import re
        m = re.match(r'^PacketByte(\d+)$', name)
        if m:
            return int(m.group(1))
        return None

    def _resolve_name(self, name: str) -> str:
        """Resolve an identifier name, converting PacketByte<N> → PacketByte[<N>]."""
        idx = self._is_packet_byte_index(name)
        if idx is not None:
            return f"PacketByte[{idx}]"
        # Apply typo corrections
        if name in _NAME_CORRECTIONS:
            name = _NAME_CORRECTIONS[name]
        return name

    def _get_bit_width(self, expr: Expr) -> "Optional[int]":
        """Determine the bit width of an expression, if known.
        
        Returns None when the width cannot be determined.
        """
        if isinstance(expr, BinLiteral):
            return expr.width
        if isinstance(expr, HexLiteral):
            return expr.width
        if isinstance(expr, IntLiteral):
            # Decimal literal without explicit width: cannot determine
            return None
        if isinstance(expr, BitSliceExpr):
            return expr.hi_bit - expr.lo_bit + 1
        if isinstance(expr, BitIndexExpr):
            return 1
        if isinstance(expr, FieldAccessExpr):
            # Check composite fields first
            if isinstance(expr.base, IdentifierExpr):
                comp_key = f"{expr.base.name}.{expr.field}"
                if comp_key in _COMPOSITE_FIELDS:
                    return sum(w for _, w in _COMPOSITE_FIELDS[comp_key])
            w = self._infer_field_width(expr)
            if w is not None:
                return w
            # Try symbol table
            if isinstance(expr.base, IdentifierExpr):
                full_key = f"{expr.base.name}.{expr.field}"
                # Check field alias
                if full_key in _FIELD_ALIASES:
                    resolved = _FIELD_ALIASES[full_key]
                    parts = resolved.split(".")
                    w = self._infer_field_width_from_name(parts[0], parts[-1])
                    if w is not None:
                        return w
                w = self._infer_field_width_from_name(expr.base.name, expr.field)
                if w is not None:
                    return w
            return None
        if isinstance(expr, IdentifierExpr):
            # Check tracked variable widths
            if expr.name in self._var_widths:
                return self._var_widths[expr.name]
            # Check known widths from domain knowledge
            if expr.name in _KNOWN_VAR_WIDTHS:
                return _KNOWN_VAR_WIDTHS[expr.name]
            return None
        if isinstance(expr, ConcatExpr):
            widths = [self._get_bit_width(p) for p in expr.parts]
            if all(w is not None for w in widths):
                return sum(widths)
            return None
        if isinstance(expr, BinaryOpExpr):
            if expr.op == "<<":
                # x << N: width = width(x) + N
                base_w = self._get_bit_width(expr.left)
                if base_w is not None and isinstance(expr.right, IntLiteral):
                    return base_w + expr.right.value
            return None
        return None

    def _infer_field_width(self, expr: "FieldAccessExpr") -> "Optional[int]":
        """Infer the bit-width of a field access expression from the symtab."""
        if not isinstance(expr.base, IdentifierExpr):
            return None
        return self._infer_field_width_from_name(expr.base.name, expr.field)

    def _infer_field_width_from_name(self, parent_name: str, field_name: str) -> "Optional[int]":
        """Look up a field's bit width from the symbol table."""
        sym = self.symtab.lookup(parent_name)
        if sym is None or sym.decl is None:
            return None
        # sym.decl is a MemTableDecl or RegisterDecl with .fields
        if not hasattr(sym.decl, 'fields'):
            return None
        for f in sym.decl.fields:
            if f.name == field_name:
                return f.hi_bit - f.lo_bit + 1
        return None

    def _track_var_width(self, name: str, width: int) -> None:
        """Record the bit width of a variable."""
        if name in _NAME_CORRECTIONS:
            name = _NAME_CORRECTIONS[name]
        self._var_widths[name] = width

    def _infer_table_way_bits(self, table_name: str) -> int:
        """Infer the number of way-index bits for a set-associative table.
        
        Heuristic: if a table has 4x the entries of a related table sharing
        the same prefix stem (e.g. DsMac 2048 vs DsMacAging 512), it is
        likely 4-way set-associative → way bits = 2.
        """
        if table_name in self._table_way_bits:
            return self._table_way_bits[table_name]
        sym = self.symtab.lookup(table_name)
        if sym is None or sym.decl is None:
            self._table_way_bits[table_name] = 0
            return 0
        if not hasattr(sym.decl, 'num_entries'):
            self._table_way_bits[table_name] = 0
            return 0
        my_entries = sym.decl.num_entries
        # Look for a table with the same prefix stem and 1/4 the entries
        for other_name, other_sym in self.symtab.symbols.items():
            if other_sym.kind != "table":
                continue
            if other_name == table_name:
                continue
            if not hasattr(other_sym.decl, 'num_entries'):
                continue
            # Check if names share a common prefix
            if table_name.startswith(other_name) or other_name.startswith(table_name):
                other_entries = other_sym.decl.num_entries
                if my_entries == other_entries * 4:
                    # 4-way set-associative
                    way_bits = 2
                    self._table_way_bits[table_name] = way_bits
                    return way_bits
        # Default: single-way (way bits = 0)
        self._table_way_bits[table_name] = 0
        return 0

    # ==================================================================
    # generate
    # ==================================================================

    def _collect_known_user_symbols(self) -> None:
        """Collect global variable names, enum member names, typedef names, and
        struct names that should NOT be auto-declared as local variables.

        Populates:
            self._user_global_names  — global variable names from .h files
            self._enum_member_names  — enum member names (standalone + typedef)
            self._typedef_names      — typedef names
            self._all_known_names    — union of all above
        """
        self._user_global_names: set[str] = set()
        self._enum_member_names: set[str] = set()
        self._typedef_names: set[str] = set()

        # ── Collect from TranslationUnit ──
        for g in getattr(self.ast, 'globals', []) or []:
            self._user_global_names.add(g.name)
        for e in getattr(self.ast, 'enums', []) or []:
            for m in e.members:
                self._enum_member_names.add(m.name)
        for td in getattr(self.ast, 'typedefs', []) or []:
            self._typedef_names.add(td.name)
            if td.tag:
                self._typedef_names.add(td.tag)
            if td.kind == "enum":
                for m in td.members:
                    self._enum_member_names.add(m.name)
        for s in getattr(self.ast, 'structs', []) or []:
            self._typedef_names.add(s.name)  # struct names also known

        # ── Collect from PseudoCModel (if different) ──
        if hasattr(self.ast, 'model') and self.ast.model:
            m = self.ast.model
            for g in getattr(m, 'globals', []) or []:
                self._user_global_names.add(g.name)
            for e in getattr(m, 'enums', []) or []:
                for em in e.members:
                    self._enum_member_names.add(em.name)
            for td in getattr(m, 'typedefs', []) or []:
                self._typedef_names.add(td.name)
                if td.tag:
                    self._typedef_names.add(td.tag)
                if td.kind == "enum":
                    for em in td.members:
                        self._enum_member_names.add(em.name)
            for s in getattr(m, 'structs', []) or []:
                self._typedef_names.add(s.name)

        self._all_known_names = (
            self._user_global_names | self._enum_member_names | self._typedef_names
        )

    def _pre_scan_var_widths(self) -> None:
        """Pre-scan the entire AST to infer variable bit-widths from assignments.
        
        This is called once before code generation to ensure that variable widths
        are available when generating concat expressions across function boundaries.
        """
        if self.ast.model is None:
            return
        
        def scan_stmt(stmt) -> None:
            if stmt is None:
                return
            if isinstance(stmt, AssignStmt):
                # Case 1: LHS is x[hi:lo] = rhs → x has width hi-lo+1
                if isinstance(stmt.lhs, BitSliceExpr) and isinstance(stmt.lhs.base, IdentifierExpr):
                    w = stmt.lhs.hi_bit - stmt.lhs.lo_bit + 1
                    self._track_var_width(stmt.lhs.base.name, w)
                # Case 2: LHS is plain variable, RHS is BITFIELD_GET (BitSliceExpr)
                elif isinstance(stmt.lhs, IdentifierExpr) and isinstance(stmt.rhs, BitSliceExpr):
                    w = stmt.rhs.hi_bit - stmt.rhs.lo_bit + 1
                    self._track_var_width(stmt.lhs.name, w)
                # Case 3: LHS is plain variable, RHS is ConcatExpr
                elif isinstance(stmt.lhs, IdentifierExpr) and isinstance(stmt.rhs, ConcatExpr):
                    w = self._get_bit_width(stmt.rhs)
                    if w is not None:
                        self._track_var_width(stmt.lhs.name, w)
            if isinstance(stmt, CompoundStmt):
                for s in stmt.stmts:
                    scan_stmt(s)
            if isinstance(stmt, IfStmt):
                scan_stmt(stmt.then_stmt)
                scan_stmt(stmt.else_stmt)
            if isinstance(stmt, WhileStmt):
                scan_stmt(stmt.body)
            if isinstance(stmt, ForStmt):
                scan_stmt(stmt.body)
            if isinstance(stmt, SwitchStmt):
                for cs in stmt.cases:
                    scan_stmt(cs)
            if isinstance(stmt, CaseStmt):
                scan_stmt(stmt.stmt)
            if isinstance(stmt, (FunctionDef, ProcessDef)):
                scan_stmt(stmt.body)

        for func in self.ast.model.functions:
            scan_stmt(func)
        for proc in self.ast.model.processes:
            scan_stmt(proc)

    def _emit_shared_macros(self, buf: List[str]) -> None:
        """Emit FIELD_INDEX_GET, Max, Max3 shared macros (hash1 is extern, not inline)."""
        buf.append("#define FIELD_INDEX_GET(parent, field, idx) \\")
        buf.append("    ((idx) == 0 ? (parent).field##0 : \\")
        buf.append("     (idx) == 1 ? (parent).field##1 : \\")
        buf.append("     (idx) == 2 ? (parent).field##2 : \\")
        buf.append("     (parent).field##3)")
        buf.append("")
        buf.append('#define Max(a, b) ((a) > (b) ? (a) : (b))')
        buf.append('#define Max3(a, b, c) Max(Max(a, b), c)')
        buf.append("")

    # ==================================================================
    # External function collection (hash1, crc32, etc.)
    # ==================================================================

    # Built-in macros/inlines that should NOT be treated as external functions
    _BUILTIN_FUNCTIONS = {"Max", "Max3", "FIELD_INDEX_GET", "BITFIELD_GET", "BITFIELD_SET"}

    def _collect_external_functions(self) -> "dict[str, dict]":
        """Walk the AST and find function calls to external (non-user-defined) functions.

        Returns a dict {function_name: {'max_args': int, 'calls': [(source_file, line, col, text), ...]}}.
        These functions need extern declarations, not inline bodies.
        """
        ext_funcs: "dict[str, dict]" = {}
        if self.ast.model is None:
            return ext_funcs

        # Build set of user-defined function/process names
        user_funcs: set[str] = set()
        for f in self.ast.model.functions:
            user_funcs.add(f.name)
        for p in self.ast.model.processes:
            user_funcs.add(p.name)

        def walk_expr(expr) -> None:
            if expr is None:
                return
            if isinstance(expr, FunctionCallExpr):
                name = expr.name
                if name not in user_funcs and name not in self._BUILTIN_FUNCTIONS:
                    n_args = len(expr.args) if expr.args else 0
                    if name not in ext_funcs:
                        ext_funcs[name] = {'max_args': n_args, 'calls': []}
                    else:
                        if n_args > ext_funcs[name]['max_args']:
                            ext_funcs[name]['max_args'] = n_args
                    # Record call site location
                    src_file = getattr(expr, 'source_file', '') or ''
                    src_line = getattr(expr, 'lineno', 0)
                    src_col = getattr(expr, 'col_offset', 0)
                    call_text = f"{name}(...)"
                    ext_funcs[name]['calls'].append((src_file, src_line, src_col, call_text))
            # Recurse into compound expressions
            if isinstance(expr, BinaryOpExpr):
                walk_expr(expr.left)
                walk_expr(expr.right)
            elif isinstance(expr, UnaryOpExpr):
                walk_expr(expr.operand)
            elif isinstance(expr, ConcatExpr):
                for p in expr.parts:
                    walk_expr(p)
            elif isinstance(expr, MaxMinExpr):
                for a in expr.args:
                    walk_expr(a)

        def walk_stmt(stmt) -> None:
            if stmt is None:
                return
            if isinstance(stmt, AssignStmt):
                walk_expr(stmt.lhs)
                walk_expr(stmt.rhs)
            elif isinstance(stmt, CompoundAssignStmt):
                walk_expr(stmt.lhs)
                walk_expr(stmt.rhs)
            elif isinstance(stmt, ExprStmt):
                walk_expr(stmt.expr)
            elif isinstance(stmt, VarDeclStmt):
                if stmt.init:
                    walk_expr(stmt.init)
            elif isinstance(stmt, IfStmt):
                walk_expr(stmt.cond)
                walk_stmt(stmt.then_stmt)
                if stmt.else_stmt:
                    walk_stmt(stmt.else_stmt)
            elif isinstance(stmt, WhileStmt):
                walk_expr(stmt.cond)
                walk_stmt(stmt.body)
            elif isinstance(stmt, ForStmt):
                if stmt.init:
                    walk_stmt(stmt.init)
                if stmt.cond:
                    walk_expr(stmt.cond)
                if stmt.incr:
                    walk_stmt(stmt.incr)
                if stmt.body:
                    walk_stmt(stmt.body)
            elif isinstance(stmt, SwitchStmt):
                walk_expr(stmt.expr)
                for cs in stmt.cases:
                    if cs.value:
                        walk_expr(cs.value)
                    if cs.stmt:
                        walk_stmt(cs.stmt)
            elif isinstance(stmt, CompoundStmt):
                for s in stmt.stmts:
                    walk_stmt(s)
            elif isinstance(stmt, ReturnStmt):
                if stmt.expr:
                    walk_expr(stmt.expr)
            elif isinstance(stmt, DelayStmt):
                walk_expr(stmt.cycles)
            elif isinstance(stmt, TableReadStmt):
                walk_expr(stmt.index)
            elif isinstance(stmt, TableWriteStmt):
                walk_expr(stmt.index)
                walk_expr(stmt.value)
            elif isinstance(stmt, (ReplaceStmt, InsertStmt, RemoveStmt)):
                pass  # HW primitives — skip

        for f in self.ast.model.functions:
            if f.body:
                walk_stmt(f.body)
        for p in self.ast.model.processes:
            if p.body:
                walk_stmt(p.body)

        return ext_funcs

    def _gen_extern_decls(self, ext_funcs: "dict[str, dict]", record_status: bool = True) -> List[str]:
        """Generate extern declarations for external functions.

        Args:
            ext_funcs: dict from _collect_external_functions.
            record_status: If True, append SemanticStatusRecord for each function.
        """
        lines: List[str] = []
        if not ext_funcs:
            return lines
        lines.append("/* External function declarations */")
        for fname in sorted(ext_funcs.keys()):
            info = ext_funcs[fname]
            n_args = info['max_args']
            args = ", ".join(f"uint32_t arg{i}" for i in range(n_args)) if n_args > 0 else "void"
            generated = f"extern uint32_t {fname}({args});"
            lines.append(generated)
            if record_status:
                calls = info.get('calls', [])
                if calls:
                    src_file, src_line, src_col, src_text = calls[0]
                else:
                    src_file, src_line, src_col, src_text = "", 0, 0, f"{fname}(...)"
                self.semantic_status_records.append(SemanticStatusRecord(
                    kind="external_function",
                    name=fname,
                    source_file=src_file,
                    source_line=src_line,
                    source_col=src_col,
                    source_text=src_text,
                    generated_code=generated,
                    status="extern 声明；编译器不生成函数体",
                    user_action="如需链接/运行，请在外部 C 文件或库中提供实现",
                ))
        lines.append("")
        return lines

    # ==================================================================
    # Cross-function shared variable detection & typing
    # ==================================================================

    def _compute_cross_func_vars(self) -> "set[str]":
        """Return the set of variable names that are shared across >1 function.

        These must be defined once globally (in generated_user_globals.c) and
        declared extern (in generated_user_types.h) for project mode.
        """
        # ── Build declared_names from ast.globals and ast.structs ──
        declared_names: set[str] = set()
        if hasattr(self.ast, 'structs') and self.ast.structs:
            for sdef in self.ast.structs:
                declared_names.add(sdef.name)
        if hasattr(self.ast, 'globals') and self.ast.globals:
            for g in self.ast.globals:
                declared_names.add(g.name)

        cross_func_vars: set[str] = set()
        if self.ast.model is not None:
            func_names: "dict[str, set[str]]" = {}
            for func in self.ast.model.functions:
                names: set[str] = set()
                if func.body is not None:
                    self._walk_collect_names(func.body, names)
                names = {n for n in names if " " not in n and not n.startswith("_")}
                func_names[func.name] = names
            all_names: "dict[str, int]" = {}
            for names in func_names.values():
                for n in names:
                    all_names[n] = all_names.get(n, 0) + 1
            for n, cnt in all_names.items():
                if cnt > 1:
                    cross_func_vars.add(n)

        # Also add well-known shared variables
        cross_func_vars.update({
            "piSrcPort", "piPktLength", "piDestPort",
            "piVlanId", "piPrior", "piOutNoVlan", "piPktTagged",
            "piIsLoopDetect", "piLoopTtl",
        })

        # ── Deduplicate ──
        cross_func_vars -= declared_names

        # Collect global table-read entry variable names
        all_global_tables: "dict[str, str]" = {}
        if self.ast.model is not None:
            for func in self.ast.model.functions:
                self._collect_table_read_types(func.body, all_global_tables)
            for proc in self.ast.model.processes:
                self._collect_table_read_types(proc.body, all_global_tables)
        all_global_tables.setdefault("DsDestPort", "DsPort_entry_t")
        cross_func_vars -= set(all_global_tables.keys())

        cross_func_vars -= {"PacketByte", "PacketByte0", "PacketByte5", "PacketByte6",
                            "PacketByte11", "PacketByte12", "PacketByte13"}
        cross_func_vars = {n for n in cross_func_vars if self._is_packet_byte_index(n) is None}
        _KNOWN_REGISTERS = {
            "L2AgingCtl", "L2LearnCtl", "LoopDetectCtl", "MirrorCtl",
            "PriorAssignCtl", "StormCfgCtl", "VlanIdCamCtl",
        }
        cross_func_vars -= _KNOWN_REGISTERS
        cross_func_vars = {n for n in cross_func_vars if not n.startswith("Ds") or n in {
            "DsDestPort", "DsMacFwd", "DsMacLrn", "DsMacAing",
        }}
        cross_func_vars = {n for n in cross_func_vars if not self._is_register_name(n)}

        # Exclude known user symbols (globals, enum members, typedefs, structs)
        if hasattr(self, '_all_known_names'):
            cross_func_vars -= self._all_known_names

        self._cross_func_vars = cross_func_vars
        return cross_func_vars

    def _cross_func_var_c_type(self, vname: str) -> str:
        """Return the C type for a cross-function shared variable."""
        w = _KNOWN_VAR_WIDTHS.get(vname, 0)
        # Also check _var_widths (populated during pre-scan)
        if w == 0 and hasattr(self, '_var_widths'):
            w = self._var_widths.get(vname, 0)
        if w <= 0:
            return "uint32_t"
        if w <= 8:
            return "uint8_t"
        elif w <= 16:
            return "uint16_t"
        elif w <= 32:
            return "uint32_t"
        else:
            return "uint64_t"

    # ==================================================================
    # Runtime I/O (split for multi-file projects)
    # ==================================================================

    def generate_runtime_io_h(self) -> str:
        """No-op: runtime_io layer removed (primitives are comment-only)."""
        return "/* runtime_io.h — not generated (primitives are comment-only) */\n"

    def generate_runtime_io_c(self) -> str:
        """No-op: runtime_io layer removed."""
        return "/* runtime_io.c — not generated (primitives are comment-only) */\n"

    def generate_source_single(self, translation_unit, basename: str = "") -> str:
        """Generate a standalone per-file .c with inline runtime I/O.

        For single-file mode with multiple .c inputs: each output .c is
        self-contained with its own runtime_io definitions.
        """
        saved_ast = self.ast
        saved_symtab = self.symtab
        try:
            self.ast = translation_unit
            if self.symtab is None:
                from compiler.semantic.symbol_table import SymbolTable
                self.symtab = SymbolTable()
            return self._generate_body(is_project_file=False, basename=basename)
        finally:
            self.ast = saved_ast
            self.symtab = saved_symtab

    def generate_source(self, translation_unit, basename: str = "",
                         h_basenames: Optional[List[str]] = None) -> str:
        """Generate per-file C code (without runtime I/O definitions).

        For project mode: each .c file gets its own code including
        #include \"runtime_io.h\" instead of inline runtime definitions.
        Includes all reg headers and user .h headers.
        """
        saved_ast = self.ast
        saved_symtab = self.symtab
        try:
            self.ast = translation_unit
            if self.symtab is None:
                from compiler.semantic.symbol_table import SymbolTable
                self.symtab = SymbolTable()
            return self._generate_body(is_project_file=True, basename=basename,
                                       h_basenames=h_basenames or [])
        finally:
            self.ast = saved_ast
            self.symtab = saved_symtab

    def generate(self) -> str:
        """Return the complete .c file for single-file / merge-only mode."""
        return self._generate_body(is_project_file=False)

    def _generate_body(self, is_project_file: bool = False, basename: str = "",
                        h_basenames: Optional[List[str]] = None) -> str:
        """Internal: generate the body of a .c file.

        Args:
            is_project_file: If True, use #include \"runtime_io.h\" instead of
                             inline runtime I/O definitions.
            basename: Source file basename for the header comment.
            h_basenames: List of .h filenames to include (project mode).
        """
        self._pre_scan_var_widths()
        self._collect_known_user_symbols()

        # Build typedef name set for _type_to_c resolution
        self._typedef_names: set[str] = set()
        self._typedef_map: dict[str, str] = {}  # alias_name → C_type
        all_typedefs = []
        if hasattr(self.ast, 'typedefs') and self.ast.typedefs:
            all_typedefs.extend(self.ast.typedefs)
        if hasattr(self.ast, 'model') and self.ast.model:
            for td in getattr(self.ast.model, 'typedefs', []) or []:
                all_typedefs.append(td)
        for td in all_typedefs:
            self._typedef_names.add(td.name)
            if td.kind == "alias":
                ct = self._map_type_name(td.raw_type)
                self._typedef_map[td.name] = ct
            elif td.kind == "struct":
                self._typedef_map[td.name] = td.name  # struct typedef: name IS the type
            elif td.kind == "enum":
                self._typedef_map[td.name] = td.name  # enum typedef: name IS the type

        buf: List[str] = []

        # Header comment
        if basename:
            buf.append(f"/* @8m-file: {basename} */")
        buf.append("/* =================================================== */")
        buf.append("/*  8m auto-generated C code                             */")
        buf.append("/* =================================================== */")
        buf.append("")

        if is_project_file:
            buf.append('#include "reg_drv_common.h"')
            buf.append('#include "generated_prototypes.h"')
            buf.append('#include "generated_user_types.h"')
            for dh in self.drv_headers:
                buf.append(f'#include "{dh}"')
            for hb in (h_basenames or []):
                buf.append(f'#include "{hb}"')
            buf.append("#include <stdint.h>")
            buf.append("#include <string.h>")
            buf.append("")
            buf.append("/* Global packet buffer */")
            buf.append("extern uint8_t PacketByte[512];")
            buf.append("")
            buf.append("static inline uint64_t _concat_range(uint32_t s, uint32_t e) {")
            buf.append("    uint64_t result = 0;")
            buf.append("    for (uint32_t i = s; i <= e; i++)")
            buf.append("        result = (result << 8) | PacketByte[i];")
            buf.append("    return result;")
            buf.append("}")
            buf.append("")
        else:
            # Single/merge mode: include everything inline
            buf.append(f'#include "{self.drv_header}"')
            buf.append("#include <stdint.h>")
            buf.append("#include <string.h>")
            buf.append("")
            buf.append("/* =================================================== */")
            buf.append("/*  8m auto-generated C code                             */")
            buf.append("/* =================================================== */")
            buf.append("")
            self._emit_shared_macros(buf)
            buf.append("/* Global packet buffer */")
            buf.append("extern uint8_t PacketByte[512];")
            buf.append("")
            buf.append("static inline uint64_t _concat_range(uint32_t s, uint32_t e) {")
            buf.append("    uint64_t result = 0;")
            buf.append("    for (uint32_t i = s; i <= e; i++)")
            buf.append("        result = (result << 8) | PacketByte[i];")
            buf.append("    return result;")
            buf.append("}")
            buf.append("")

        # External function declarations (hash1 etc.) — both modes
        ext_funcs = self._collect_external_functions()
        if ext_funcs:
            buf.extend(self._gen_extern_decls(ext_funcs))

        # structs — only emitted inline for single-file mode
        if not is_project_file:
            if hasattr(self.ast, 'structs') and self.ast.structs:
                for sdef in self.ast.structs:
                    buf.extend(self._gen_struct(sdef))
                # Generate struct instances (CtlAclQosLookup_t CtlAclQosLookup; etc.)
                for sdef in self.ast.structs:
                    buf.append(f"{sdef.name}_t {sdef.name};")
            # enums — only emitted inline for single-file mode
            if hasattr(self.ast, 'enums') and self.ast.enums:
                for edef in self.ast.enums:
                    buf.extend(self._gen_enum(edef))
            # typedefs — only emitted inline for single-file mode
            if hasattr(self.ast, 'typedefs') and self.ast.typedefs:
                for td in self.ast.typedefs:
                    buf.extend(self._gen_typedef(td))

        # ---- collect all 表读取 entry variables across ALL functions/processes ----
        all_global_tables: "dict[str, str]" = {}  #  var_name → entry_type
        if self.ast.model is not None:
            for func in self.ast.model.functions:
                self._collect_table_read_types(func.body, all_global_tables)
            for proc in self.ast.model.processes:
                self._collect_table_read_types(proc.body, all_global_tables)
        # Also add DsDestPort (special egress variable)
        all_global_tables.setdefault("DsDestPort", "DsPort_entry_t")

        # ---- declare 表读取 entry variables as GLOBAL (file scope) ----
        if all_global_tables:
            buf.append("/* Global table-read entry variables */")
            for vname in sorted(all_global_tables.keys()):
                entry_type = all_global_tables[vname]
                buf.append(f"{entry_type} {vname};")
            buf.append("")

        # ---- collect cross-function shared variables ----
        cross_func_vars = self._compute_cross_func_vars()

        if not is_project_file and cross_func_vars:
            buf.append("/* Cross-function shared variables (parser → switchX → egress) */")
            for vname in sorted(cross_func_vars):
                ct = self._cross_func_var_c_type(vname)
                buf.append(f"{ct} {vname} = 0;")
            buf.append("")

        # ---- generate globals from .h files (ast.globals) ----
        # In project mode, globals are in generated_user_globals.c, not inline
        if not is_project_file and hasattr(self.ast, 'globals') and self.ast.globals:
            declared_globals: set[str] = set()
            for g in self.ast.globals:
                # Skip PacketByte (already declared extern)
                if g.name == "PacketByte":
                    continue
                # Skip register names / aliases
                if self._is_register_name(g.name):
                    continue
                # Skip already-declared
                if g.name in declared_globals:
                    continue
                ct = self._type_to_c(g.var_type)
                # For struct/enum typedef types, skip = 0 (invalid C init for structs)
                if ct in self._typedef_names:
                    buf.append(f"{ct} {g.name};")
                else:
                    buf.append(f"{ct} {g.name} = 0;")
                declared_globals.add(g.name)
            if declared_globals:
                buf.append("")

        # Store for later use in _gen_function / _gen_process_tick
        self._cross_func_vars = cross_func_vars

        # forward declarations
        if self.ast.model is not None:
            for proc in self.ast.model.processes:
                buf.append(f"void {proc.name}_tick(void);")
            for func in self.ast.model.functions:
                if func.name == "parser":
                    params_str = "uint8_t *PacketByte"
                else:
                    params_str = ", ".join(f"uint8_t {p.name}" for p in func.params) if func.params else "void"
                buf.append(f"void {func.name}({params_str});")
            buf.append("")

        # functions
        if self.ast.model is not None:
            for func in self.ast.model.functions:
                buf.extend(self._gen_function(func))
            for proc in self.ast.model.processes:
                buf.extend(self._gen_process_tick(proc))

        return "\n".join(buf) + "\n"

    # ==================================================================
    # 缩进辅助
    # ==================================================================

    def _indent(self, code: str, level: int = 1) -> str:
        prefix = "    " * (self._indent_level + level)
        return prefix + code

    # ==================================================================
    # Type mapping
    # ==================================================================

    def _type_to_c(self, t: Optional[Type]) -> str:
        """Map AST type to C type string."""
        if isinstance(t, BitVectorType):
            w = t.width
            if w <= 8:
                return "uint8_t"
            elif w <= 16:
                return "uint16_t"
            elif w <= 32:
                return "uint32_t"
            elif w <= 64:
                return "uint64_t"
            return "uint64_t"
        if isinstance(t, BoolType):
            return "uint8_t"
        if isinstance(t, StructType):
            # If the name is a typedef alias, resolve to mapped C type
            if hasattr(self, '_typedef_map') and t.name in self._typedef_map:
                mapped = self._typedef_map[t.name]
                if mapped != t.name:
                    return mapped  # alias like my_u32 → uint32_t
            # If the name is a typedef struct/enum name, use it directly
            if hasattr(self, '_typedef_names') and t.name in self._typedef_names:
                return t.name
            return f"{t.name}_t"
        return "uint32_t"

    # ==================================================================
    # Struct generation
    # ==================================================================

    def _gen_struct(self, sdef: StructDef) -> List[str]:
        lines: List[str] = []
        lines.append(f"typedef struct {{")
        for f in sdef.fields:
            ct = self._type_to_c(f.field_type)
            c_name = _sanitise_c_name(f.name)
            lines.append(f"    {ct} {c_name};")
        lines.append(f"}} {sdef.name}_t;")
        lines.append("")
        return lines

    # ==================================================================
    # Enum generation
    # ==================================================================

    def _gen_enum(self, edef: "EnumDecl") -> List[str]:
        """Generate typedef enum { ... } Name; from an EnumDecl AST node."""
        lines: List[str] = []
        lines.append("typedef enum")
        lines.append("{")
        auto_val = 0
        for m in edef.members:
            c_name = self._sanitize_enum_member(m.name)
            if m.value is not None:
                val_str = self._gen_expr(m.value)
                lines.append(f"    {c_name} = {val_str},")
                if isinstance(m.value, IntLiteral):
                    auto_val = m.value.value + 1
            else:
                lines.append(f"    {c_name},")
                auto_val += 1
        lines.append(f"}} {edef.name};")
        lines.append("")
        return lines

    @staticmethod
    def _sanitize_enum_member(name: str) -> str:
        """Sanitize an enum member name to valid C identifier.

        Unlike _sanitise_c_name, this does NOT lowercase the first letter
        (enum members conventionally use ALL_CAPS).  Only applies:
          1. Digit prefix → add '_'
          2. C keyword → add '__'
        """
        import re
        s = re.sub(r'[^a-zA-Z0-9_]', '_', name)
        if s and s[0].isdigit():
            s = '_' + s
        if s in _C_KEYWORDS:
            s = '__' + s
        return s

    # ==================================================================
    # Typedef generation
    # ==================================================================

    # Mapping from pseudo-C type names to standard C types
    _TYPE_MAP = {
        "uint8": "uint8_t", "uint16": "uint16_t", "uint32": "uint32_t",
        "uint64": "uint64_t", "uint48": "uint64_t",
        "uint3": "uint8_t", "uint2": "uint8_t", "uint4": "uint8_t",
        "uint6": "uint8_t", "uint12": "uint16_t",
        "bool": "uint8_t",
        "uint8_t": "uint8_t", "uint16_t": "uint16_t",
        "uint32_t": "uint32_t", "uint64_t": "uint64_t",
        "int": "int",
    }

    @classmethod
    def _map_type_name(cls, raw: str) -> str:
        """Map a pseudo-C type name to a standard C type name."""
        return cls._TYPE_MAP.get(raw, raw)

    def _gen_typedef(self, td: "TypedefDecl") -> List[str]:
        """Generate C typedef from a TypedefDecl AST node."""
        lines: List[str] = []
        if td.kind == "alias":
            ct = self._map_type_name(td.raw_type)
            lines.append(f"typedef {ct} {td.name};")
        elif td.kind == "struct":
            lines.append("typedef struct")
            lines.append("{")
            for f in td.fields:
                ct = self._type_to_c(f.field_type)
                c_name = _sanitise_c_name(f.name)
                lines.append(f"    {ct} {c_name};")
            lines.append(f"}} {td.name};")
        elif td.kind == "enum":
            lines.append("typedef enum")
            lines.append("{")
            auto_val = 0
            for m in td.members:
                c_name = self._sanitize_enum_member(m.name)
                if m.value is not None:
                    val_str = self._gen_expr(m.value)
                    lines.append(f"    {c_name} = {val_str},")
                    if isinstance(m.value, IntLiteral):
                        auto_val = m.value.value + 1
                else:
                    lines.append(f"    {c_name},")
                    auto_val += 1
            lines.append(f"}} {td.name};")
        lines.append("")
        return lines

    # ==================================================================
    # 函数生成
    # ==================================================================

    def _gen_function(self, func: FunctionDef) -> List[str]:
        lines: List[str] = []
        ret = self._type_to_c(func.return_type) if func.return_type else "void"
        # parser function takes 包缓冲区 pointer
        if func.name == "parser":
            params = "uint8_t *PacketByte"
        else:
            params = ", ".join(f"uint8_t {p.name}" for p in func.params)
        lines.append(f"{ret} {func.name}({params}) {{")
        self._indent_level += 1

        # Step 1: collect all VarDeclStmt names (recursively)
        all_var_decl_names: set[str] = set()
        if func.body is not None:
            self._collect_all_var_names(func.body, all_var_decl_names)

        # Remove cross-function globals from local var-decls (already declared global)
        if hasattr(self, '_cross_func_vars'):
            all_var_decl_names -= self._cross_func_vars

        # Step 2: collect all TableReadStmt target_var names + types
        table_read_names: set[str] = set()
        table_target_types: "dict[str, str]" = {}
        if func.body is not None:
            self._collect_table_read_names(func.body, table_read_names)
            self._collect_table_read_types(func.body, table_target_types)

        # Step 3: compute undeclared, excluding params + 变量声明 + 表读取 names
        declared_in_body: set[str] = set()
        for p in func.params:
            declared_in_body.add(p.name)
        declared_in_body |= all_var_decl_names
        declared_in_body |= table_read_names

        undeclared: set[str] = set()
        if func.body is not None:
            undeclared = self._collect_undeclared(func.body)
            undeclared -= declared_in_body
            undeclared -= table_read_names
            undeclared = {n for n in undeclared if " " not in n}
            # Filter out known user symbols (globals, enum members, typedefs)
            if hasattr(self, '_all_known_names'):
                undeclared -= self._all_known_names

        # egress special: PacketByte is an array, DsPort/DsDestPort are now GLOBAL
        if func.name == "egress":
            if "PacketByte" in undeclared:
                undeclared.discard("PacketByte")
            if "DsDestPort" in undeclared:
                undeclared.discard("DsDestPort")
            if "DsPort" in undeclared:
                undeclared.discard("DsPort")

        # Step 4: promote all VarDeclStmt variables to function top
        for vname in sorted(all_var_decl_names):
            if self._is_register_name(vname):
                continue
            lines.append(self._indent(f"uint32_t {vname} = 0; /* var-decl */"))

        # Step 4b: 表读取 entry variables are now GLOBAL — skip local declaration

        # Step 5: declare 自动声明 variables
        for vname in sorted(undeclared):
            if self._is_register_name(vname):
                continue
            lines.append(self._indent(f"uint32_t {vname} = 0; /* auto-declared */"))

        # Step 6: record all declared names for _gen_var_decl dedup
        self._declared_vars = set()
        self._declared_vars |= all_var_decl_names
        self._declared_vars |= undeclared

        # Step 7: generate body (VarDeclStmt → assignment-only if already declared)
        if func.body is not None:
            for s in func.body.stmts:
                lines.append(self._indent(self._gen_statement(s)))
        self._indent_level -= 1
        lines.append("}")
        lines.append("")
        return lines

    # ==================================================================
    # Process → tick function
    # ==================================================================

    def _gen_process_tick(self, proc: ProcessDef) -> List[str]:
        """Convert process to tick function with optional FSM."""
        lines: List[str] = []
        lines.append(f"void {proc.name}_tick(void) {{")
        self._indent_level += 1
        self._in_process = True
        self._process_vars = {}  #  reset per-process variable registry

        # collect static variables
        static_vars = self._collect_static_vars(proc.body)
        # Filter out known user symbols (globals, enum members, typedefs)
        if hasattr(self, '_all_known_names'):
            static_vars = {k: v for k, v in static_vars.items()
                           if k not in self._all_known_names}

        # collect VarDeclStmt names (recursively)
        all_pvar_names: set[str] = set()
        if proc.body is not None:
            self._collect_all_var_names(proc.body, all_pvar_names)
        all_pvar_names -= set(static_vars.keys())  #  exclude already-static
        # Filter out register names and aliases
        all_pvar_names = {n for n in all_pvar_names if not self._is_register_name(n)}

        # collect & declare undeclared variables (as static in process)
        undeclared: set[str] = set()
        if proc.body is not None:
            undeclared = self._collect_undeclared(proc.body)
            undeclared -= set(static_vars.keys())
            undeclared -= all_pvar_names
            undeclared = {n for n in undeclared if " " not in n}
            # Filter out known user symbols (globals, enum members, typedefs)
            if hasattr(self, '_all_known_names'):
                undeclared -= self._all_known_names

        for vname in sorted(undeclared):
            if self._is_register_name(vname):
                continue
            lines.append(self._indent(f"static uint32_t {vname} = 0; /* auto-declared */"))

        # promote VarDeclStmt variables (static, since process)
        for vname in sorted(all_pvar_names):
            if self._is_register_name(vname):
                continue
            lines.append(self._indent(f"static uint32_t {vname} = 0; /* var-decl */"))
        self._process_vars.update({n: "uint32_t" for n in all_pvar_names})

        # 表读取 entry variables are now GLOBAL — skip local declaration

        # detect nested while loops for FSM
        has_nested_while = self._has_nested_while(proc.body)
        if has_nested_while:
            lines.append(self._indent("static int _state = 0;"))
            for vname, vtype in static_vars.items():
                lines.append(self._indent(f"static {vtype} {vname} = 0;"))
                self._process_vars[vname] = vtype
            lines.append(self._indent("switch (_state) {"))
            self._indent_level += 1
            # Unwrap outer while(1) if present
            fsm_body = proc.body
            pre_while_stmts: list = []
            if (proc.body is not None and
                    isinstance(proc.body, CompoundStmt)):
                # Find the first while(1) at the top level
                outer_idx = -1
                for i, s in enumerate(proc.body.stmts):
                    if (isinstance(s, WhileStmt) and s.cond is not None and
                            isinstance(s.cond, IntLiteral) and
                            s.cond.value == 1):
                        outer_idx = i
                        break
                if outer_idx >= 0:
                    pre_while_stmts = list(proc.body.stmts[:outer_idx])
                    # Use the while(1) body as the FSM body
                    outer_while = proc.body.stmts[outer_idx]
                    fsm_body = outer_while.body
                    # Prepend pre-while statements
                    if pre_while_stmts and fsm_body is not None:
                        if isinstance(fsm_body, CompoundStmt):
                            fsm_body = CompoundStmt(
                                stmts=pre_while_stmts + list(fsm_body.stmts))
                        else:
                            fsm_body = CompoundStmt(
                                stmts=pre_while_stmts + [fsm_body])
            # Build flat FSM states from the (unwrapped) process body
            fsm_states = self._build_fsm_states(fsm_body)
            for state_id, state_stmts in enumerate(fsm_states):
                lines.append(self._indent(f"case {state_id}:", level=0))
                self._indent_level += 1
                for s in state_stmts:
                    lines.append(self._indent(s))
                self._indent_level -= 1
            self._indent_level -= 1
            lines.append(self._indent("}"))
        else:
            for vname, vtype in static_vars.items():
                lines.append(self._indent(f"static {vtype} {vname} = 0;"))
                self._process_vars[vname] = vtype
            # simple tick: remove outer while(1)
            if (proc.body is not None and len(proc.body.stmts) == 1 and
                    isinstance(proc.body.stmts[0], WhileStmt)):
                wstmt = proc.body.stmts[0]
                if isinstance(wstmt.body, CompoundStmt):
                    for s in wstmt.body.stmts:
                        lines.append(self._indent(self._gen_statement(s)))
                else:
                    lines.append(self._indent(self._gen_statement(wstmt.body)))
            elif proc.body is not None:
                for s in proc.body.stmts:
                    lines.append(self._indent(self._gen_statement(s)))

        self._in_process = False
        self._indent_level -= 1
        lines.append("}")
        lines.append("")
        return lines

    def _has_nested_while(self, stmt: Optional[Stmt]) -> bool:
        """Check if a statement tree contains a while inside a while."""
        if stmt is None:
            return False
        if isinstance(stmt, CompoundStmt):
            return any(self._has_nested_while(s) for s in stmt.stmts)
        if isinstance(stmt, WhileStmt):
            if stmt.body is not None:
                if self._has_while_inside(stmt.body):
                    return True
            return False
        if isinstance(stmt, (IfStmt, ForStmt)):
            # check body
            pass
        return False

    def _has_while_inside(self, stmt: Optional[Stmt]) -> bool:
        """Check if there's any WhileStmt inside this statement."""
        if stmt is None:
            return False
        if isinstance(stmt, WhileStmt):
            return True
        if isinstance(stmt, CompoundStmt):
            return any(self._has_while_inside(s) for s in stmt.stmts)
        if isinstance(stmt, IfStmt):
            return (self._has_while_inside(stmt.then_stmt) or
                    self._has_while_inside(stmt.else_stmt))
        if isinstance(stmt, ForStmt):
            return self._has_while_inside(stmt.body)
        return False

    # ==================================================================
    # VarDecl / TableRead name collection (recursive, for promotion)
    # ==================================================================

    def _collect_all_var_names(self, stmt: "Optional[Stmt]", names: "set[str]") -> None:
        """Recursively collect all VarDeclStmt names in a statement tree."""
        if stmt is None:
            return
        if isinstance(stmt, VarDeclStmt):
            names.add(stmt.name)
        elif isinstance(stmt, CompoundStmt):
            for s in stmt.stmts:
                self._collect_all_var_names(s, names)
        elif isinstance(stmt, IfStmt):
            self._collect_all_var_names(stmt.then_stmt, names)
            self._collect_all_var_names(stmt.else_stmt, names)
        elif isinstance(stmt, WhileStmt):
            self._collect_all_var_names(stmt.body, names)
        elif isinstance(stmt, ForStmt):
            self._collect_all_var_names(stmt.body, names)
        elif isinstance(stmt, SwitchStmt):
            for cs in stmt.cases:
                self._collect_all_var_names(cs.stmt, names)
        elif isinstance(stmt, CaseStmt):
            self._collect_all_var_names(stmt.stmt, names)

    def _collect_table_read_names(self, stmt: "Optional[Stmt]", names: "set[str]") -> None:
        """Recursively collect all TableReadStmt target_var names."""
        if stmt is None:
            return
        if isinstance(stmt, TableReadStmt):
            names.add(stmt.target_var)
        elif isinstance(stmt, CompoundStmt):
            for s in stmt.stmts:
                self._collect_table_read_names(s, names)
        elif isinstance(stmt, IfStmt):
            self._collect_table_read_names(stmt.then_stmt, names)
            self._collect_table_read_names(stmt.else_stmt, names)
        elif isinstance(stmt, WhileStmt):
            self._collect_table_read_names(stmt.body, names)
        elif isinstance(stmt, ForStmt):
            self._collect_table_read_names(stmt.body, names)
        elif isinstance(stmt, SwitchStmt):
            for cs in stmt.cases:
                self._collect_table_read_names(cs.stmt, names)
        elif isinstance(stmt, CaseStmt):
            self._collect_table_read_names(stmt.stmt, names)

    def _collect_table_read_types(self, stmt: "Optional[Stmt]", types: "dict[str, str]") -> None:
        """Recursively collect TableReadStmt target_var → entry_type mapping."""
        if stmt is None:
            return
        if isinstance(stmt, TableReadStmt):
            actual_table = _TABLE_ALIASES.get(stmt.table_name, stmt.table_name)
            entry_type = f"{actual_table}_entry_t"
            types[stmt.target_var] = entry_type
        elif isinstance(stmt, CompoundStmt):
            for s in stmt.stmts:
                self._collect_table_read_types(s, types)
        elif isinstance(stmt, IfStmt):
            self._collect_table_read_types(stmt.then_stmt, types)
            self._collect_table_read_types(stmt.else_stmt, types)
        elif isinstance(stmt, WhileStmt):
            self._collect_table_read_types(stmt.body, types)
        elif isinstance(stmt, ForStmt):
            self._collect_table_read_types(stmt.body, types)
        elif isinstance(stmt, SwitchStmt):
            for cs in stmt.cases:
                self._collect_table_read_types(cs.stmt, types)
        elif isinstance(stmt, CaseStmt):
            self._collect_table_read_types(stmt.stmt, types)

    # ==================================================================
    # VarDecl name collection (to avoid redeclaration in processes)
    # ==================================================================

    def _collect_local_names(self, stmt: "Optional[Stmt]", names: "set[str]") -> None:
        """Collect variable names from VarDeclStmt nodes in a statement tree."""
        if stmt is None:
            return
        if isinstance(stmt, VarDeclStmt):
            names.add(stmt.name)
        elif isinstance(stmt, TableReadStmt):
            names.add(stmt.target_var)
        elif isinstance(stmt, CompoundStmt):
            for s in stmt.stmts:
                self._collect_local_names(s, names)
        elif isinstance(stmt, IfStmt):
            self._collect_local_names(stmt.then_stmt, names)
            self._collect_local_names(stmt.else_stmt, names)
        elif isinstance(stmt, WhileStmt):
            self._collect_local_names(stmt.body, names)
        elif isinstance(stmt, ForStmt):
            self._collect_local_names(stmt.body, names)
        elif isinstance(stmt, SwitchStmt):
            for cs in stmt.cases:
                self._collect_local_names(cs.stmt, names)
        elif isinstance(stmt, CaseStmt):
            self._collect_local_names(stmt.stmt, names)

    # ==================================================================
    # Undeclared variable collection
    # ==================================================================

    def _collect_undeclared(self, stmt: "Optional[Stmt]") -> "set[str]":
        """Collect identifiers used in *stmt* that are not in the symbol table."""
        names: set[str] = set()
        if stmt is None:
            return names
        self._walk_collect_names(stmt, names)
        # filter out already-declared symbols
        declared: set[str] = set()
        for n in names:
            sym = self.symtab.lookup(n)
            if sym is not None:
                declared.add(n)
            # known external / table-array names
            if n.endswith("_mem") or n in (
                "PacketByte", "hash1", "enqueue_packet", "send_packet",
            ):
                declared.add(n)
            # PacketByte<N> identifiers are array element references, not variables
            if self._is_packet_byte_index(n) is not None:
                declared.add(n)
            # Cross-function shared variables (already declared global)
            if hasattr(self, '_cross_func_vars') and n in self._cross_func_vars:
                declared.add(n)
            # Register names and aliases (should not be auto-declared as local vars)
            if self._is_register_name(n):
                declared.add(n)
            # Known user symbols: globals, enum members, typedef names, struct names
            if hasattr(self, '_all_known_names') and n in self._all_known_names:
                declared.add(n)
        # filter out multi-word identifiers (natural-language residue from hw primitives)
        names = {n for n in names if " " not in n}
        # 自动纠正 common typo: PacketBypte → PacketByte, DsMacAing → DsMacAging
        if "PacketBypte" in names:
            names.discard("PacketBypte")
            names.add("PacketByte")
        if "DsMacAing" in names:
            names.discard("DsMacAing")
            names.add("DsMacAging")
        return names - declared

    def _walk_collect_names(self, node: Any, names: set[str]) -> None:
        """Recursively collect all IdentifierExpr names from an AST subtree."""
        if node is None:
            return
        if isinstance(node, IdentifierExpr):
            name = node.name
            if name in _NAME_CORRECTIONS:
                name = _NAME_CORRECTIONS[name]
            names.add(name)
            return
        if isinstance(node, (IntLiteral, HexLiteral, BinLiteral, str, int, bool)):
            return
        if isinstance(node, list):
            for item in node:
                self._walk_collect_names(item, names)
            return
        # Collect VarDeclStmt names (which are strings, skipped by the check above)
        from compiler.parser.ast_nodes import VarDeclStmt, AssignStmt
        if isinstance(node, VarDeclStmt):
            names.add(node.name)
            if node.init is not None:
                self._walk_collect_names(node.init, names)
            if node.var_type is not None:
                self._walk_collect_names(node.var_type, names)
            return
        # Collect AssignStmt LHS names
        if isinstance(node, AssignStmt):
            if isinstance(node.lhs, IdentifierExpr):
                names.add(node.lhs.name)
            self._walk_collect_names(node.lhs, names)
            self._walk_collect_names(node.rhs, names)
            return
        # dataclass or other object with __dict__
        if hasattr(node, "__dataclass_fields__"):
            for fname in node.__dataclass_fields__:
                val = getattr(node, fname, None)
                if val is not None:
                    self._walk_collect_names(val, names)
        elif hasattr(node, "__dict__"):
            for val in vars(node).values():
                self._walk_collect_names(val, names)

    # ==================================================================
    # Static variable collection
    # ==================================================================

    def _collect_static_vars(self, body: Optional[Stmt]) -> Dict[str, str]:
        vars_: Dict[str, str] = {}
        if body is None:
            return vars_
        self._walk_for_vars(body, vars_)
        return vars_

    def _walk_for_vars(self, stmt: Stmt, vars_: Dict[str, str]) -> None:
        if isinstance(stmt, VarDeclStmt):
            if not self._is_register_name(stmt.name):
                ct = self._type_to_c(stmt.var_type) if stmt.var_type else "uint32_t"
                vars_[stmt.name] = ct
        elif isinstance(stmt, AssignStmt):
            if isinstance(stmt.lhs, IdentifierExpr):
                name = stmt.lhs.name
                if name not in vars_ and not self._is_register_name(name):
                    vars_[name] = "uint32_t"
        elif isinstance(stmt, CompoundStmt):
            for s in stmt.stmts:
                self._walk_for_vars(s, vars_)
        elif isinstance(stmt, (IfStmt,)):
            self._walk_for_vars(stmt.then_stmt, vars_)
            if stmt.else_stmt:
                self._walk_for_vars(stmt.else_stmt, vars_)
        elif isinstance(stmt, WhileStmt):
            if stmt.body:
                self._walk_for_vars(stmt.body, vars_)
        elif isinstance(stmt, ForStmt):
            if stmt.body:
                self._walk_for_vars(stmt.body, vars_)

    def _build_fsm_states(self, stmt: Optional[Stmt]) -> List[List[str]]:
        """Flatten a process body with while loops into FSM states.

        Each state is a list of C statement strings (no case labels).
        The caller generates ``case N:`` around each state.

        Approach:
          1. Linearise the compound stmt, breaking at while boundaries.
          2. A ``while (cond) { body }`` becomes two states:
             state_check: if (!cond) goto after;  (falls through to body_state)
             state_body:  body; break;
          3. An ``if (cond) { ... while ... }`` becomes:
             if (cond) { _state = while_check; }  (cond false → skip to next)
             followed by the while states, then the after-while state.
        """
        if stmt is None:
            return []
        if isinstance(stmt, CompoundStmt):
            return self._linearise_fsm(stmt.stmts)
        # Single statement — wrap in state 0
        return [[self._gen_statement(stmt), "break;"]]

    def _linearise_fsm(self, stmts: list) -> List[List[str]]:
        """Linearise a list of statements into FSM states.

        Scans for ``while`` and ``if (...) { ... while ... }`` patterns
        and splits them into multiple states.
        """
        states: List[List[str]] = []   # output states
        pending: List[str] = []         # lines for current "pre-while" state

        i = 0
        while i < len(stmts):
            s = stmts[i]

            if isinstance(s, WhileStmt):
                # Flush pending as state
                if pending:
                    states.append(pending)
                    pending = []
                # Split the while into check + body states
                w_states = self._while_to_fsm_states(s)
                states.extend(w_states)
                i += 1
                continue

            if isinstance(s, IfStmt) and self._has_while_inside(s):
                # if (cond) { ... while(loop) { body } ... after }
                cond_c = self._gen_expr(s.cond)
                # Flush pending as state
                if pending:
                    states.append(pending)
                    pending = []

                # Split the then-branch
                then_before, then_while, then_after = self._split_then_branch(s.then_stmt)

                if then_while is not None:
                    # Calculate where to jump when outer if condition is false
                    # (skip: 1 pre-while state + 2 while states + 1 after state)
                    skip_count = 0
                    if then_before: skip_count += 1
                    skip_count += 2  # while check + while body
                    if then_after: skip_count += 1
                    skip_target = len(states) + skip_count

                    # State: check outer condition
                    st_check: List[str] = []
                    st_check.append(
                        f"if (!({cond_c})) {{ _state = {skip_target}; break; }}")
                    states.append(st_check)

                    # Add pre-while statements from then-branch as state
                    if then_before:
                        st_pre: List[str] = []
                        for bs in then_before:
                            st_pre.append(self._gen_statement(bs))
                        states.append(st_pre)

                    # While states: check + body
                    w_states = self._while_to_fsm_states(then_while)
                    states.extend(w_states)

                    # After-while statements from then-branch
                    if then_after:
                        st_after: List[str] = []
                        for bs in then_after:
                            st_after.append(self._gen_statement(bs))
                        st_after.append("_state = 0;")
                        st_after.append("break;")
                        states.append(st_after)
                else:
                    pending.append(self._gen_statement(s))

                i += 1
                continue

            # Plain statement — accumulate in pending
            pending.append(self._gen_statement(s))
            i += 1

        # Flush remaining pending
        if pending:
            states.append(pending)

        # Ensure every state ends with break or state transition
        for st in states:
            if st and not any("break;" in ln or "_state =" in ln or "return" in ln for ln in st):
                st.append("break;")

        return states

    def _while_to_fsm_states(self, wstmt: "WhileStmt") -> List[List[str]]:
        """Convert a while loop into FSM states: [check_state, body_state].

        For ``while(1)``: check_state is empty (always runs), body is the loop.
        For ``while(cond)``: check_state checks cond; body_state executes body.
        """
        cond_c = self._gen_expr(wstmt.cond) if wstmt.cond is not None else "1"
        body_lines: List[str] = []
        if wstmt.body is not None:
            if isinstance(wstmt.body, CompoundStmt):
                for bs in wstmt.body.stmts:
                    body_lines.append(self._gen_statement(bs))
            else:
                body_lines.append(self._gen_statement(wstmt.body))

        is_infinite = (wstmt.cond is not None and
                       isinstance(wstmt.cond, IntLiteral) and
                       wstmt.cond.value == 1)

        if is_infinite:
            # while(1) — body state only
            return [[], body_lines + ["break;"]]
        else:
            # while(cond) — check_state + body_state
            check_state: List[str] = [f"if (!({cond_c})) {{ _state += 2; break; }}"]
            body_state: List[str] = body_lines + ["break;"]
            return [check_state, body_state]

    def _split_then_branch(self, then_stmt: Optional[Stmt]):
        """Split a then-branch into (pre_while, while_stmt, post_while).

        Returns (list_of_pre_stmts, WhileStmt_or_None, list_of_post_stmts).
        """
        if then_stmt is None:
            return ([], None, [])
        if isinstance(then_stmt, WhileStmt):
            return ([], then_stmt, [])
        if isinstance(then_stmt, CompoundStmt):
            # Find the first WhileStmt
            for i, s in enumerate(then_stmt.stmts):
                if isinstance(s, WhileStmt):
                    return (list(then_stmt.stmts[:i]), s, list(then_stmt.stmts[i+1:]))
        return ([], None, [])

    # ==================================================================
    # Statement generation
    # ==================================================================

    def _gen_statement(self, stmt: Stmt) -> str:
        """Dispatch to specific statement generators."""
        with self._node_context(stmt):
            return self._gen_statement_impl(stmt)

    def _gen_statement_impl(self, stmt: Stmt) -> str:
        """Actual statement dispatch (called within _node_context)."""
        if isinstance(stmt, CompoundStmt):
            return self._gen_compound(stmt)
        if isinstance(stmt, IfStmt):
            return self._gen_if(stmt)
        if isinstance(stmt, WhileStmt):
            return self._gen_while(stmt)
        if isinstance(stmt, ForStmt):
            return self._gen_for(stmt)
        if isinstance(stmt, SwitchStmt):
            return self._gen_switch(stmt)
        if isinstance(stmt, CaseStmt):
            return self._gen_case(stmt)
        if isinstance(stmt, AssignStmt):
            return self._gen_assign(stmt)
        if isinstance(stmt, CompoundAssignStmt):
            return self._gen_compound_assign(stmt)
        if isinstance(stmt, IncDecStmt):
            return self._gen_inc_dec(stmt)
        if isinstance(stmt, VarDeclStmt):
            return self._gen_var_decl(stmt)
        if isinstance(stmt, TableReadStmt):
            return self._gen_table_read(stmt)
        if isinstance(stmt, TableWriteStmt):
            return self._gen_table_write(stmt)
        if isinstance(stmt, DelayStmt):
            return self._gen_delay(stmt)
        if isinstance(stmt, ReplaceStmt):
            return self._gen_replace(stmt)
        if isinstance(stmt, InsertStmt):
            return self._gen_insert(stmt)
        if isinstance(stmt, RemoveStmt):
            return self._gen_remove(stmt)
        if isinstance(stmt, SendStmt):
            return self._gen_send(stmt)
        if isinstance(stmt, EnqueueStmt):
            return self._gen_enqueue(stmt)
        if isinstance(stmt, ReturnStmt):
            return self._gen_return(stmt)
        if isinstance(stmt, BreakStmt):
            return "break;"
        if isinstance(stmt, ExprStmt):
            return self._gen_expr(stmt.expr) + ";"
        if isinstance(stmt, UnsupportedStmt):
            return self._gen_unsupported(stmt)
        return "/* TODO: " + type(stmt).__name__ + " */;"

    # ------------------------------------------------------------------
    # Compound
    # ------------------------------------------------------------------

    def _gen_compound(self, stmt: CompoundStmt) -> str:
        parts = ["{"]
        self._indent_level += 1
        for s in stmt.stmts:
            parts.append(self._indent(self._gen_statement(s)))
        self._indent_level -= 1
        parts.append(self._indent("}", level=0))
        return "\n".join(parts)

    # ------------------------------------------------------------------
    # If / While / For
    # ------------------------------------------------------------------

    def _gen_if(self, stmt: IfStmt) -> str:
        cond = self._gen_expr(stmt.cond)
        then_s = self._gen_statement(stmt.then_stmt)
        if stmt.else_stmt:
            else_s = self._gen_statement(stmt.else_stmt)
            return f"if ({cond}) {then_s} else {else_s}"
        return f"if ({cond}) {then_s}"

    def _gen_while(self, stmt: WhileStmt) -> str:
        cond = self._gen_expr(stmt.cond)
        body = self._gen_statement(stmt.body) if stmt.body else ";"
        return f"while ({cond}) {body}"

    def _gen_for(self, stmt: ForStmt) -> str:
        init_c = self._gen_for_clause(stmt.init)
        cond_c = self._gen_expr(stmt.cond) if stmt.cond else ""
        incr_c = self._gen_for_clause(stmt.incr)
        body = self._gen_statement(stmt.body) if stmt.body else ";"
        return f"for ({init_c}; {cond_c}; {incr_c}) {body}"

    def _gen_for_clause(self, opt_stmt: Optional[Stmt]) -> str:
        """Generate a for-loop init/incr clause (no trailing semicolon)."""
        if opt_stmt is None:
            return ""
        if isinstance(opt_stmt, AssignStmt):
            lhs = self._gen_expr(opt_stmt.lhs)
            rhs = self._gen_expr(opt_stmt.rhs)
            return f"{lhs} = {rhs}"
        if isinstance(opt_stmt, IncDecStmt):
            op = opt_stmt.op
            operand = self._gen_expr(opt_stmt.operand)
            return f"{op}{operand}" if opt_stmt.prefix else f"{operand}{op}"
        if isinstance(opt_stmt, ExprStmt):
            return self._gen_expr(opt_stmt.expr)
        # 回退方案: strip trailing semicolon
        s = self._gen_statement(opt_stmt)
        return s.rstrip(";")

    # ------------------------------------------------------------------
    # Switch / Case
    # ------------------------------------------------------------------

    def _gen_switch(self, stmt: SwitchStmt) -> str:
        expr = self._gen_expr(stmt.expr)
        parts = [f"switch ({expr}) {{"]
        self._indent_level += 1
        for cs in stmt.cases:
            parts.append(self._indent(self._gen_case(cs)))
        self._indent_level -= 1
        parts.append(self._indent("}", level=0))
        return "\n".join(parts)

    def _gen_case(self, stmt: CaseStmt) -> str:
        if stmt.value is None:
            label = "default:"
        elif isinstance(stmt.value, RangeExpr):
            s_val = self._gen_expr(stmt.value.start)
            e_val = self._gen_expr(stmt.value.end)
            # Expand range into individual case labels for C99 compatibility
            # Only expand if range is small enough (<= 32 values)
            try:
                s_int = int(stmt.value.start.value) if hasattr(stmt.value.start, 'value') else None
                e_int = int(stmt.value.end.value) if hasattr(stmt.value.end, 'value') else None
            except (TypeError, ValueError):
                s_int = e_int = None
            if s_int is not None and e_int is not None and e_int - s_int <= 32:
                if isinstance(stmt.value.start, HexLiteral):
                    cases = [f"case 0x{v:x}:" for v in range(s_int, e_int + 1)]
                else:
                    cases = [f"case {v}:" for v in range(s_int, e_int + 1)]
                label = " ".join(cases)
            else:
                label = f"case {s_val} ... {e_val}:"  #  GCC extension 回退方案
        else:
            label = f"case {self._gen_expr(stmt.value)}:"
        body = self._gen_statement(stmt.stmt) if stmt.stmt else ";"
        return f"{label} {body} break;"

    # ------------------------------------------------------------------
    # Assignment
    # ------------------------------------------------------------------

    def _gen_assign(self, stmt: AssignStmt) -> str:
        # Track variable widths from assignments
        self._track_width_from_assign(stmt)

        # FieldIndexExpr on LHS → switch/case assignment
        if isinstance(stmt.lhs, FieldIndexExpr):
            return self._gen_field_index_assign(stmt)

        # BitIndexExpr on LHS → BITFIELD_SET(base, idx, idx, rhs)
        if isinstance(stmt.lhs, BitIndexExpr):
            base = self._gen_expr(stmt.lhs.base)
            idx = self._gen_expr(stmt.lhs.index)
            rhs = self._gen_expr(stmt.rhs)
            return f"BITFIELD_SET({base}, {idx}, {idx}, {rhs});"

        # Register concat assignment: RegName[hi:lo] = { part1, part2, ... }
        if (isinstance(stmt.lhs, BitSliceExpr) and
                isinstance(stmt.lhs.base, IdentifierExpr) and
                isinstance(stmt.rhs, ConcatExpr)):
            reg_name = stmt.lhs.base.name
            if self._is_register_name(reg_name):
                return self._gen_register_concat_assign(
                    reg_name, stmt.lhs.hi_bit, stmt.lhs.lo_bit, stmt.rhs)

        lhs = self._gen_expr(stmt.lhs)
        rhs = self._gen_expr(stmt.rhs)

        # BITFIELD_SET when LHS is a BitSliceExpr
        if isinstance(stmt.lhs, BitSliceExpr):
            base = self._gen_expr(stmt.lhs.base)
            return f"BITFIELD_SET({base}, {stmt.lhs.hi_bit}, {stmt.lhs.lo_bit}, {rhs});"

        return f"{lhs} = {rhs};"

    # ------------------------------------------------------------------
    # Register concat assignment helper
    # ------------------------------------------------------------------

    def _is_register_name(self, name: str) -> bool:
        """Check if a name corresponds to a register in the reg map."""
        if self.ast.reg_map is None:
            return False
        alias_map = {"TcamAclQosMacKey": "DsTcamAclQosMacKey"}
        lookup = alias_map.get(name, name)
        for reg in self.ast.reg_map.registers:
            if reg.name == lookup or reg.full_name == lookup:
                return True
            if reg.name == name or reg.full_name == name:
                return True
        return False

    def _find_register(self, name: str):
        """Find a RegisterDecl by name (or full_name). Returns (RegisterDecl, c_name)."""
        if self.ast.reg_map is None:
            return None, name
        # Apply known aliases
        alias_map = {"TcamAclQosMacKey": "DsTcamAclQosMacKey"}
        lookup = alias_map.get(name, name)
        for reg in self.ast.reg_map.registers:
            if reg.name == lookup or reg.full_name == lookup:
                return reg, reg.name
        # Try fuzzy match
        for reg in self.ast.reg_map.registers:
            if reg.name == name or reg.full_name == name:
                return reg, reg.name
        return None, name

    def _gen_register_concat_assign(
        self, reg_name: str, lh_hi: int, lh_lo: int, concat: "ConcatExpr"
    ) -> str:
        """Generate structured assignment: Reg[hi:lo] = { part, part, ... }.

        Maps concatenation parts (left-to-right = MSB-to-LSB) to register fields
        (sorted by absolute bit position, highest first).
        Handles wide parts that span multiple fields.
        """
        reg, c_reg_name = self._find_register(reg_name)
        if reg is None or reg is None:
            lhs = c_reg_name
            rhs = self._gen_concat(concat)
            return f"/* unknown register {c_reg_name} */ BITFIELD_SET({lhs}, {lh_hi}, {lh_lo}, {rhs});"

        lhs_width = lh_hi - lh_lo + 1

        # -- Build field list sorted by abs_hi descending --
        field_entries = []
        for f in reg.fields:
            abs_hi = f.offset * 32 + f.hi_bit
            abs_lo = f.offset * 32 + f.lo_bit
            width = abs_hi - abs_lo + 1
            field_entries.append((abs_hi, abs_lo, width, f))
        field_entries.sort(key=lambda x: x[0], reverse=True)

        # -- Filter: keep non-reserved fields, excluding reserve/rsv/pad --
        # Special: rsv1 and rsv0 are part of the compact key (1-2 bits each)
        def _is_compact_reserved(name: str) -> bool:
            """True if field should be excluded from compact key mapping."""
            nl = name.lower()
            # Only exclude fields that are clearly large padding/reserve areas
            # Small rsv fields (1-2 bits) are explicitly included via the concat parts
            if nl in ("reserve0", "reserved0", "reserved"):
                return True
            if nl.startswith("__pad"):
                return True
            return False

        compact_fields = [(h, l, w, f) for h, l, w, f in field_entries
                          if not _is_compact_reserved(f.name)]
        compact_total = sum(w for _, _, w, _ in compact_fields)

        # -- Build concat part list (left-to-right = MSB-to-LSB) --
        concat_parts = []  # type: List[Tuple[str, int, Any]]
        rhs_total = 0
        for p in concat.parts:
            p_expr = self._gen_expr(p)
            pw = self._get_bit_width(p) or 0
            rhs_total += pw
            concat_parts.append((p_expr, pw, p))  # (C_expr, width, original_AST)

        # Width check
        if rhs_total != lhs_width:
            return (f"/* concat width mismatch: {c_reg_name}[{lh_hi}:{lh_lo}] "
                    f"expects {lhs_width} bits, got {rhs_total} bits */")

        lines: List[str] = []
        lines.append(f"/* {c_reg_name}[{lh_hi}:{lh_lo}] compact concat ({lhs_width} bits) */")
        lines.append(f"memset(&{c_reg_name}, 0, sizeof({c_reg_name}));")

        # -- Map concat parts to fields: parts left→right (MSB), fields high→low --
        # Use a bit-stream approach:
        #   parts produce a stream of bits (MSB first)
        #   fields consume the stream (highest field first)

        part_idx = 0          # current concat part
        part_bit_offset = 0   # bits already consumed from current part (from LSB side)

        for f_abs_hi, f_abs_lo, f_width, f_obj in compact_fields:
            cname = _sanitise_c_name(f_obj.name)
            field_remaining = f_width  # bits left to fill in this field
            field_exprs: List[str] = []  # pieces that compose this field's value

            while field_remaining > 0 and part_idx < len(concat_parts):
                part_expr, part_width, part_ast = concat_parts[part_idx]
                part_available = part_width - part_bit_offset  # bits still available from this part

                if part_available <= 0:
                    part_idx += 1
                    part_bit_offset = 0
                    continue

                take = min(field_remaining, part_available)

                # Extract the slice from the part: bits [src_hi : src_lo]
                src_hi = part_width - part_bit_offset - 1
                src_lo = part_width - part_bit_offset - take

                # Generate the extracted value for this field piece.
                # If the original AST is a BitSliceExpr, unwrap to avoid double BITFIELD_GET.
                if isinstance(part_ast, BitSliceExpr):
                    # base[orig_hi:orig_lo]; we want base[orig_lo + src_hi : orig_lo + src_lo]
                    base_expr = self._gen_expr(part_ast.base)
                    actual_hi = part_ast.lo_bit + src_hi
                    actual_lo = part_ast.lo_bit + src_lo
                    if actual_hi == actual_lo:
                        piece = f"BITFIELD_GET({base_expr}, {actual_hi}, {actual_hi})"
                    else:
                        piece = f"BITFIELD_GET({base_expr}, {actual_hi}, {actual_lo})"
                elif isinstance(part_ast, (IntLiteral, BinLiteral, HexLiteral)):
                    # Literal value: extract bits directly
                    if take == part_width and part_bit_offset == 0:
                        piece = part_expr  # whole literal
                    else:
                        # Compute shifted literal value
                        shifted_val = (int(part_ast.value) >> src_lo) & ((1 << take) - 1)
                        piece = f"0x{shifted_val:x}"
                else:
                    # General expression: wrap with BITFIELD_GET
                    if take == part_width and part_bit_offset == 0:
                        piece = part_expr
                    elif src_hi == src_lo:
                        piece = f"BITFIELD_GET({part_expr}, {src_hi}, {src_hi})"
                    else:
                        piece = f"BITFIELD_GET({part_expr}, {src_hi}, {src_lo})"

                field_exprs.append((piece, take, src_lo))
                field_remaining -= take
                part_bit_offset += take

                if part_bit_offset >= part_width:
                    part_idx += 1
                    part_bit_offset = 0

            # Compose the field value from pieces
            if not field_exprs:
                continue  # field stays 0 (from memset)

            if len(field_exprs) == 1:
                piece, take, _ = field_exprs[0]
                if take == f_width:
                    lines.append(f"{c_reg_name}.{cname} = {piece};")
                else:
                    lines.append(f"{c_reg_name}.{cname} = {piece};  /* {take}/{f_width} bits */")
            else:
                # Multiple pieces: shift and OR them
                # Pieces were collected left-to-right (MSB-to-LSB within the field)
                # Build: ((piece0 << shift0) | (piece1 << shift1) | ...)
                shift = 0
                composed_parts = []
                for piece, take, _ in reversed(field_exprs):  # LSB first for shift build
                    if shift > 0:
                        composed_parts.append(f"(({piece}) << {shift})")
                    else:
                        composed_parts.append(f"({piece})")
                    shift += take
                composed = " | ".join(reversed(composed_parts))
                lines.append(f"{c_reg_name}.{cname} = {composed};")

        # -- Warn about excluded reserved fields --
        excluded = [(h, l, w, f) for h, l, w, f in field_entries
                    if _is_compact_reserved(f.name)]
        for h, l, w, f in excluded:
            pass  # silent — excluded reserved fields stay 0 from memset

        return "\n".join(lines) + "\n"

    def _track_width_from_assign(self, stmt: "AssignStmt") -> None:
        """Infer variable bit-width from the assignment statement."""
        # Case 1: LHS is x[hi:lo] = rhs → x has width hi-lo+1
        if isinstance(stmt.lhs, BitSliceExpr) and isinstance(stmt.lhs.base, IdentifierExpr):
            w = stmt.lhs.hi_bit - stmt.lhs.lo_bit + 1
            self._track_var_width(stmt.lhs.base.name, w)
            return
        # Case 2: LHS is plain variable, RHS is BITFIELD_GET (BitSliceExpr)
        if isinstance(stmt.lhs, IdentifierExpr):
            if isinstance(stmt.rhs, BitSliceExpr):
                w = stmt.rhs.hi_bit - stmt.rhs.lo_bit + 1
                self._track_var_width(stmt.lhs.name, w)
                return
            # Case 3: RHS is ConcatExpr → sum of known part widths
            if isinstance(stmt.rhs, ConcatExpr):
                w = self._get_bit_width(stmt.rhs)
                if w is not None:
                    self._track_var_width(stmt.lhs.name, w)
                return

    def _gen_compound_assign(self, stmt: CompoundAssignStmt) -> str:
        lhs = self._gen_expr(stmt.lhs)
        rhs = self._gen_expr(stmt.rhs)
        op = stmt.op  #  "+=", "-=", "&=", "|="
        return f"{lhs} {op} {rhs};"

    def _gen_inc_dec(self, stmt: IncDecStmt) -> str:
        op = stmt.op  #  "++" or "--"
        # If operand is a BitSliceExpr, generate read-modify-write
        if isinstance(stmt.operand, BitSliceExpr):
            base = self._gen_expr(stmt.operand.base)
            hi = stmt.operand.hi_bit
            lo = stmt.operand.lo_bit
            return (
                f"{{ uint32_t _tmp = BITFIELD_GET({base}, {hi}, {lo}); "
                f"_tmp{op}; "
                f"BITFIELD_SET({base}, {hi}, {lo}, _tmp); }}"
            )
        # If operand is a FieldIndexExpr, we can't inc/dec it directly
        if isinstance(stmt.operand, FieldIndexExpr):
            operand = self._gen_expr(stmt.operand)
            return f"{{ uint32_t _tmp = {operand}; _tmp{op}; /* TODO: write back */ }}"
        operand = self._gen_expr(stmt.operand)
        if stmt.prefix:
            return f"{op}({operand});"
        return f"({operand}){op};"

    # ------------------------------------------------------------------
    # 变量声明
    # ------------------------------------------------------------------

    def _gen_var_decl(self, stmt: VarDeclStmt) -> str:
        # -- 寄存器结构体拼接赋值: RegName[hi:lo] = ConcatExpr --
        if (stmt.init is not None and isinstance(stmt.init, ConcatExpr) and
                self._is_register_name(stmt.name)):
            hi = stmt.hi_bit if stmt.hi_bit is not None else 0
            lo = stmt.lo_bit if stmt.lo_bit is not None else 0
            return self._gen_register_concat_assign(stmt.name, hi, lo, stmt.init)

        # already declared in this function → only emit assignment
        if stmt.name in self._declared_vars:
            if stmt.init:
                return f"{stmt.name} = {self._gen_expr(stmt.init)};"
            return ";"
        # in process context and already declared static → only emit assignment
        if self._in_process and stmt.name in self._process_vars:
            if stmt.init:
                init_val = self._gen_expr(stmt.init)
                return f"{stmt.name} = {init_val};"
            return f"/* {stmt.name} already declared static */;"
        # cross-function global variable → only emit assignment (no local decl)
        if hasattr(self, '_cross_func_vars') and stmt.name in self._cross_func_vars:
            if stmt.init:
                init_val = self._gen_expr(stmt.init)
                return f"{stmt.name} = {init_val};"
            return f"/* {stmt.name} is global */;"

        self._declared_vars.add(stmt.name)
        ct = self._type_to_c(stmt.var_type) if stmt.var_type else "uint32_t"
        if stmt.init:
            init_val = self._gen_expr(stmt.init)
            return f"{ct} {stmt.name} = {init_val};"
        return f"{ct} {stmt.name};"

    # ------------------------------------------------------------------
    # Table read / write
    # ------------------------------------------------------------------

    def _gen_table_read(self, stmt: TableReadStmt) -> str:
        """DsMac = DsMac Table[idx] → entry copy (variable declared at function top)."""
        idx = self._gen_table_index(stmt.table_name, stmt.index)
        actual_table = _TABLE_ALIASES.get(stmt.table_name, stmt.table_name)
        return (
            f"memcpy(&{stmt.target_var}, &{actual_table}_mem[{idx}], "
            f"sizeof({actual_table}_entry_t));"
        )

    def _gen_table_write(self, stmt: TableWriteStmt) -> str:
        """update Table using value at index — emit as TODO unsupported comment."""
        if stmt.raw_text:
            raw = stmt.raw_text
        else:
            actual_table = _TABLE_ALIASES.get(stmt.table_name, stmt.table_name)
            idx_str = self._gen_expr(stmt.index)
            val_str = self._gen_expr(stmt.value)
            raw = f"update {actual_table} using {val_str} at {idx_str};"
        # Record semantic status
        self.semantic_status_records.append(SemanticStatusRecord(
            kind="comment_statement",
            name="update",
            source_file=getattr(stmt, 'source_file', '') or '',
            source_line=getattr(stmt, 'lineno', 0),
            source_col=getattr(stmt, 'col_offset', 0),
            source_text=raw,
            generated_code="",
            status="仅保留为注释；不执行真实表写入",
            user_action="如需行为模型，请手写 C 实现或扩展 compiler/codegen",
        ))
        return self._gen_unsupported_comment(
            original_text=raw,
            reason="table update primitive is not modeled",
            category="table_update_primitive",
            source_file=getattr(stmt, 'source_file', '') or '',
            lineno=getattr(stmt, 'lineno', 0),
            col_offset=getattr(stmt, 'col_offset', 0),
        )

    def _gen_table_index(self, table_name: str, index_expr: Expr) -> str:
        """Generate a C expression for a table memory index.
        
        Handles ConcatExpr indices for multi-way set-associative tables
        (e.g. DsMac with {hash, way}) by computing the correct bit shift
        from the table structure.
        """
        if isinstance(index_expr, ConcatExpr) and len(index_expr.parts) == 2:
            way_bits = self._infer_table_way_bits(table_name)
            if way_bits > 0:
                part0 = self._gen_expr(index_expr.parts[0])
                part1 = self._gen_expr(index_expr.parts[1])
                return f"((uint64_t)({part0}) << {way_bits}) | ({part1})"
        # Fall back to generic expression generation
        return self._gen_expr(index_expr)

    # ------------------------------------------------------------------
    # Delay
    # ------------------------------------------------------------------

    def _gen_delay(self, stmt: DelayStmt) -> str:
        cycles_txt = self._gen_expr(stmt.cycles)
        raw = f"Delay({cycles_txt});"
        self.semantic_status_records.append(SemanticStatusRecord(
            kind="hardware_primitive",
            name="Delay",
            source_file=getattr(stmt, 'source_file', '') or '',
            source_line=getattr(stmt, 'lineno', 0),
            source_col=getattr(stmt, 'col_offset', 0),
            source_text=f"Delay({cycles_txt})",
            generated_code="",
            status="仅保留为注释；不执行真实延迟",
            user_action="如需运行级仿真，请补充 delay 行为模型",
        ))
        return self._gen_unsupported_comment(
            original_text=raw,
            reason="delay primitive is not modeled",
            category="delay_primitive",
            source_file=getattr(stmt, 'source_file', '') or '',
            lineno=getattr(stmt, 'lineno', 0),
            col_offset=getattr(stmt, 'col_offset', 0),
        )

    # ------------------------------------------------------------------
    # 硬件原语
    # ------------------------------------------------------------------

    def _gen_replace(self, stmt: ReplaceStmt) -> str:
        target = self._gen_expr(stmt.target)
        fb = self._gen_expr(stmt.from_byte)
        tb = self._gen_expr(stmt.to_byte)
        src = self._gen_expr(stmt.source)
        raw = f"Replace {target}[{fb}] to {target}[{tb}] using {src};"
        self.semantic_status_records.append(SemanticStatusRecord(
            kind="hardware_primitive",
            name="Replace",
            source_file=getattr(stmt, 'source_file', '') or '',
            source_line=getattr(stmt, 'lineno', 0),
            source_col=getattr(stmt, 'col_offset', 0),
            source_text=f"Replace {target}[{fb}] to {target}[{tb}] using {src}",
            generated_code="",
            status="仅保留为注释；不执行真实包修改",
            user_action="如需运行级仿真，请补充 replace_packet 行为模型",
        ))
        return self._gen_unsupported_comment(
            original_text=raw,
            reason="replace packet primitive is not modeled",
            category="replace_primitive",
            source_file=getattr(stmt, 'source_file', '') or '',
            lineno=getattr(stmt, 'lineno', 0),
            col_offset=getattr(stmt, 'col_offset', 0),
        )

    def _is_simple_lvalue(self, expr: Expr) -> bool:
        """Check if an expression can have its address taken."""
        if isinstance(expr, IdentifierExpr):
            return True
        if isinstance(expr, FieldAccessExpr):
            return True
        if isinstance(expr, BitSliceExpr):
            return False
        if isinstance(expr, BitIndexExpr):
            return False
        if isinstance(expr, BinaryOpExpr):
            return False
        if isinstance(expr, ConcatExpr):
            return False
        if isinstance(expr, IntLiteral):
            return False
        if isinstance(expr, HexLiteral):
            return False
        return True

    def _gen_insert(self, stmt: InsertStmt) -> str:
        val = self._gen_expr(stmt.value)
        pos = self._gen_expr(stmt.position)
        target = self._gen_expr(stmt.target)
        raw = f"Insert {val} after {target}[{pos}];"
        self.semantic_status_records.append(SemanticStatusRecord(
            kind="hardware_primitive", name="Insert",
            source_file=getattr(stmt, 'source_file', '') or '',
            source_line=getattr(stmt, 'lineno', 0),
            source_col=getattr(stmt, 'col_offset', 0),
            source_text=f"Insert {val} after {target}[{pos}]",
            generated_code="",
            status="仅保留为注释；不执行真实包修改",
            user_action="如需运行级仿真，请补充 insert_packet 行为模型",
        ))
        return self._gen_unsupported_comment(
            original_text=raw,
            reason="insert packet primitive is not modeled",
            category="insert_primitive",
            source_file=getattr(stmt, 'source_file', '') or '',
            lineno=getattr(stmt, 'lineno', 0),
            col_offset=getattr(stmt, 'col_offset', 0),
        )

    def _gen_remove(self, stmt: RemoveStmt) -> str:
        target = self._gen_expr(stmt.target)
        fb = self._gen_expr(stmt.from_byte)
        tb = self._gen_expr(stmt.to_byte)
        raw = f"remove {target}[{fb}] ... {target}[{tb}];"
        self.semantic_status_records.append(SemanticStatusRecord(
            kind="hardware_primitive", name="remove",
            source_file=getattr(stmt, 'source_file', '') or '',
            source_line=getattr(stmt, 'lineno', 0),
            source_col=getattr(stmt, 'col_offset', 0),
            source_text=f"remove {target}[{fb}] ... {target}[{tb}]",
            generated_code="",
            status="仅保留为注释；不执行真实包修改",
            user_action="如需运行级仿真，请补充 remove_packet 行为模型",
        ))
        return self._gen_unsupported_comment(
            original_text=raw,
            reason="remove packet primitive is not modeled",
            category="remove_primitive",
            source_file=getattr(stmt, 'source_file', '') or '',
            lineno=getattr(stmt, 'lineno', 0),
            col_offset=getattr(stmt, 'col_offset', 0),
        )

    def _gen_enqueue(self, stmt: EnqueueStmt) -> str:
        expr_name = self._gen_expr(stmt.expr) if stmt.expr else "PacketByte"
        raw = f"Enqueue {expr_name};"
        self.semantic_status_records.append(SemanticStatusRecord(
            kind="hardware_primitive", name="Enqueue",
            source_file=getattr(stmt, 'source_file', '') or '',
            source_line=getattr(stmt, 'lineno', 0),
            source_col=getattr(stmt, 'col_offset', 0),
            source_text="Enqueue ...",
            generated_code="",
            status="仅保留为注释；不执行真实入队",
            user_action="如需运行级仿真，请补充 enqueue_packet 行为模型",
        ))
        return self._gen_unsupported_comment(
            original_text=raw,
            reason="enqueue primitive is not modeled",
            category="enqueue_primitive",
            source_file=getattr(stmt, 'source_file', '') or '',
            lineno=getattr(stmt, 'lineno', 0),
            col_offset=getattr(stmt, 'col_offset', 0),
        )

    def _gen_send(self, stmt: SendStmt) -> str:
        """Comment-only: send ... packet {...}; preserved as TODO unsupported."""
        raw = "send packet { ... };"
        self.semantic_status_records.append(SemanticStatusRecord(
            kind="hardware_primitive", name="send",
            source_file=getattr(stmt, 'source_file', '') or '',
            source_line=getattr(stmt, 'lineno', 0),
            source_col=getattr(stmt, 'col_offset', 0),
            source_text="send packet {...}",
            generated_code="",
            status="仅保留为注释；不执行真实发送",
            user_action="如需运行级仿真，请补充 send_packet 行为模型",
        ))
        return self._gen_unsupported_comment(
            original_text=raw,
            reason="send packet primitive is not modeled",
            category="send_packet_primitive",
            source_file=getattr(stmt, 'source_file', '') or '',
            lineno=getattr(stmt, 'lineno', 0),
            col_offset=getattr(stmt, 'col_offset', 0),
        )

    def _gen_send_packet_buffer(self, concat: "ConcatExpr") -> str:
        """Build a local uint8_t buffer from concat parts, then send_packet.

        Each concat part (left-to-right = MSB-to-LSB) is written byte-by-byte
        into a zero-initialized buffer, then send_packet(buffer, sizeof(buffer)).
        """
        lines: List[str] = []

        # Calculate total width and buffer size
        total_bits = 0
        for p in concat.parts:
            pw = self._get_bit_width(p) or 0
            total_bits += pw
        buf_bytes = max((total_bits + 7) // 8, 64)  # at least 64 bytes for ethernet
        buf_name = "_send_buf"

        lines.append(f"{{")
        lines.append(f"    uint8_t {buf_name}[{buf_bytes}] = {{0}};")

        # Walk through parts left-to-right (MSB-first), filling bytes
        byte_offset = 0   # current byte position in buffer
        bit_in_byte = 7    # current bit position in current byte (7=MSB, 0=LSB)

        for p in concat.parts:
            pw = self._get_bit_width(p) or 0
            if pw <= 0:
                continue

            if isinstance(p, (IntLiteral, HexLiteral, BinLiteral)):
                # Literal: write bits from MSB to LSB
                val = p.value
                for b in range(pw - 1, -1, -1):
                    bit_val = (val >> b) & 1
                    if bit_val:
                        lines.append(f"    {buf_name}[{byte_offset}] |= (1U << {bit_in_byte});")
                    bit_in_byte -= 1
                    if bit_in_byte < 0:
                        bit_in_byte = 7
                        byte_offset += 1
            elif isinstance(p, BitSliceExpr):
                # Bit slice: expr[hi:lo], write byte-by-byte via BITFIELD_GET
                base_c = self._gen_expr(p.base)
                for b in range(p.hi_bit, p.lo_bit - 1, -1):
                    remain = p.hi_bit - b
                    bit_in_part = b - p.lo_bit
                    # Extract one bit
                    if bit_in_byte == 7:
                        lines.append(f"    if (BITFIELD_GET({base_c}, {b}, {b})) {buf_name}[{byte_offset}] |= 0x80;")
                    elif bit_in_byte == 0:
                        lines.append(f"    if (BITFIELD_GET({base_c}, {b}, {b})) {buf_name}[{byte_offset}] |= 1;")
                        byte_offset += 1
                        bit_in_byte = 7
                        continue
                    else:
                        lines.append(f"    if (BITFIELD_GET({base_c}, {b}, {b})) {buf_name}[{byte_offset}] |= (1U << {bit_in_byte});")
                    bit_in_byte -= 1
                    if bit_in_byte < 0:
                        bit_in_byte = 7
                        byte_offset += 1
            elif isinstance(p, FieldAccessExpr):
                # Field access: e.g. LoopDetectCtl.loopMacHi
                # Try to resolve to actual C expression
                field_w = self._get_bit_width(p) or 0
                field_c = self._gen_expr(p)
                if field_w > 0:
                    # Write the field byte-by-byte (MSB first)
                    num_bytes = (field_w + 7) // 8
                    for byte_i in range(num_bytes - 1, -1, -1):
                        src_hi = min((byte_i + 1) * 8 - 1, field_w - 1)
                        src_lo = byte_i * 8
                        if src_hi == src_lo:
                            lines.append(f"    {buf_name}[{byte_offset}] = BITFIELD_GET({field_c}, {src_hi}, {src_hi});")
                        else:
                            lines.append(f"    {buf_name}[{byte_offset}] = BITFIELD_GET({field_c}, {src_hi}, {src_lo});")
                        byte_offset += 1
                else:
                    # Unknown width — write 8 bytes (max possible)
                    for _ in range(8):
                        lines.append(f"    {buf_name}[{byte_offset}] = 0; /* unknown field width */")
                        byte_offset += 1
            else:
                # Generic expression: generate the expression and write byte-by-byte
                pexpr = self._gen_expr(p)
                pw2 = self._get_bit_width(p) or 8
                num_bytes = (pw2 + 7) // 8
                for byte_i in range(num_bytes - 1, -1, -1):
                    src_lo = byte_i * 8
                    src_hi = min(src_lo + 7, pw2 - 1)
                    if src_hi == src_lo:
                        lines.append(f"    {buf_name}[{byte_offset}] = BITFIELD_GET({pexpr}, {src_hi}, {src_hi});")
                    else:
                        lines.append(f"    {buf_name}[{byte_offset}] = BITFIELD_GET({pexpr}, {src_hi}, {src_lo});")
                    byte_offset += 1

        lines.append(f"    send_packet({buf_name}, sizeof({buf_name}));")
        lines.append(f"}}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Return
    # ------------------------------------------------------------------

    def _gen_return(self, stmt: ReturnStmt) -> str:
        if stmt.expr:
            return f"return {self._gen_expr(stmt.expr)};"
        return "return;"

    # ── Hardware primitive categories (known but not modeled) ──
    _HW_PRIMITIVE_CATEGORIES = {
        "delay_primitive",
        "send_packet_primitive",
        "replace_primitive",
        "insert_primitive",
        "remove_primitive",
        "enqueue_primitive",
        "table_update_primitive",
        "hardware_primitive",
    }

    def _gen_hardware_not_modeled(
        self, original_text: str, reason: str, category: str = "hardware_primitive",
        source_file: str = "", lineno: int = 0, col_offset: int = 0
    ) -> str:
        """Generate HARDWARE_PRIMITIVE_NOT_MODELED comment block.

        For recognized-but-unmodeled hardware primitives (Delay, send, update,
        Enqueue, Replace, Insert, remove). These are NOT "unknown" — they are
        known semantics that the compiler does not model in C.
        """
        safe_text = original_text.replace('*/', '*\\/').replace('/*', '/\\*')
        source_loc = source_file or "(unknown)"
        if lineno > 0:
            source_loc += f":{lineno}"
            if col_offset > 0:
                source_loc += f":{col_offset}"

        lines: List[str] = []
        lines.append("/* HARDWARE_PRIMITIVE_NOT_MODELED")
        lines.append(f" * source   : {source_loc}")
        lines.append(f" * category : {category}")
        lines.append(" * status   : recognized hardware primitive, not modeled")
        lines.append(f" * reason   : {reason}")
        lines.append(" * original :")
        for txt_line in safe_text.split('\n'):
            lines.append(f" *     {txt_line}")
        lines.append(" */")
        lines.append(";")
        return '\n'.join(lines)

    def _gen_unsupported_comment(
        self, original_text: str, reason: str, category: str = "unknown_statement",
        source_file: str = "", lineno: int = 0, col_offset: int = 0
    ) -> str:
        """Route to the correct comment format based on category.

        - Hardware primitive categories → HARDWARE_PRIMITIVE_NOT_MODELED
        - Unknown / truly unsupported → TODO_UNSUPPORTED_PSEUDOC_BEGIN
        """
        # Route hardware primitives to the NOT_MODELED format
        if category in self._HW_PRIMITIVE_CATEGORIES:
            return self._gen_hardware_not_modeled(
                original_text=original_text,
                reason=reason,
                category=category,
                source_file=source_file,
                lineno=lineno,
                col_offset=col_offset,
            )

        # Truly unknown → TODO_UNSUPPORTED_PSEUDOC
        safe_text = original_text.replace('*/', '*\\/').replace('/*', '/\\*')
        source_loc = source_file or "(unknown)"
        if lineno > 0:
            source_loc += f":{lineno}"
            if col_offset > 0:
                source_loc += f":{col_offset}"

        lines = []
        lines.append("/* TODO_UNSUPPORTED_PSEUDOC_BEGIN")
        lines.append(f" * source : {source_loc}")
        lines.append(" * status : not translated, emitted as TODO comment")
        lines.append(f" * reason : {reason}")
        lines.append(f" * category: {category}")
        lines.append(" * original:")
        for txt_line in safe_text.split('\n'):
            lines.append(f" *     {txt_line}")
        lines.append(" * TODO_UNSUPPORTED_PSEUDOC_END")
        lines.append(" */")
        lines.append(";")
        return '\n'.join(lines)

    def _gen_unsupported(self, stmt: "UnsupportedStmt") -> str:
        """Generate a TODO comment block for an UnsupportedStmt AST node."""
        return self._gen_unsupported_comment(
            original_text=stmt.original_text,
            reason=stmt.reason or "unknown pseudo-C statement",
            category=stmt.category,
            source_file=stmt.source_file or "",
            lineno=stmt.lineno,
            col_offset=stmt.col_offset,
        )

    # ==================================================================
    # 表达式生成
    # ==================================================================

    def _gen_expr(self, expr: Expr) -> str:
        """Translate an AST expression to a C expression string."""
        with self._node_context(expr):
            return self._gen_expr_impl(expr)

    def _gen_expr_impl(self, expr: Expr) -> str:
        """Actual expression translation."""
        if isinstance(expr, IdentifierExpr):
            return self._resolve_name(expr.name)
        if isinstance(expr, IntLiteral):
            return str(expr.value)
        if isinstance(expr, HexLiteral):
            v = expr.value
            if expr.width is not None and expr.width > 0:
                hex_digits = (expr.width + 3) // 4
                return f"0x{v:0{hex_digits}x}"
            elif v == 0:
                return "0x0"
            else:
                hex_digits = (v.bit_length() + 3) // 4
                return f"0x{v:0{hex_digits}x}"
        if isinstance(expr, BinLiteral):
            # Output as hex for readability: 8'd58 → 0x3A, 6'd3 → 0x3
            v = expr.value
            if v == 0:
                return "0"
            hex_width = (expr.width + 3) // 4 if expr.width > 0 else (v.bit_length() + 3) // 4
            return f"0x{v:0{hex_width}x}"
        if isinstance(expr, BinaryOpExpr):
            return self._gen_binary(expr)
        if isinstance(expr, UnaryOpExpr):
            return self._gen_unary(expr)
        if isinstance(expr, FieldAccessExpr):
            return self._gen_field_access(expr)
        if isinstance(expr, BitSliceExpr):
            return self._gen_bit_slice(expr)
        if isinstance(expr, BitIndexExpr):
            return self._gen_bit_index(expr)
        if isinstance(expr, FieldIndexExpr):
            return self._gen_field_index(expr)
        if isinstance(expr, CompositeFieldExpr):
            return self._gen_composite_field(expr)
        if isinstance(expr, ConcatExpr):
            return self._gen_concat(expr)
        if isinstance(expr, FunctionCallExpr):
            return self._gen_func_call(expr)
        if isinstance(expr, MaxMinExpr):
            return self._gen_maxmin(expr)
        if isinstance(expr, RangeExpr):
            return self._gen_range(expr)
        return f"/* TODO: {type(expr).__name__} */"

    # ------------------------------------------------------------------
    # Binary / Unary
    # ------------------------------------------------------------------

    def _gen_binary(self, expr: BinaryOpExpr) -> str:
        left = self._gen_expr(expr.left)
        right = self._gen_expr(expr.right)
        op = expr.op

        # == with CompositeFieldExpr → use helper comparison
        if op == "==":
            if isinstance(expr.left, CompositeFieldExpr) and isinstance(expr.right, ConcatExpr):
                return self._gen_composite_compare(expr.left, expr.right)

        if op == "?:":  #  outer ternary
            inner = expr.right
            if isinstance(inner, BinaryOpExpr) and inner.op == ":":
                return f"({left} ? {self._gen_expr(inner.left)} : {self._gen_expr(inner.right)})"
            return f"({left} ? /* TODO */ : /* TODO */)"
        if op == "<<":
            return f"((uint32_t)({left}) << ({right}))"
        if op == ">>":
            return f"((uint32_t)({left}) >> ({right}))"
        return f"({left} {op} {right})"

    def _gen_unary(self, expr: UnaryOpExpr) -> str:
        op = expr.op
        operand = self._gen_expr(expr.operand)
        if op.startswith("post"):
            actual_op = op[4:]  #  "++" or "--"
            # If operand is a BitSliceExpr, generate read-modify-write
            if isinstance(expr.operand, BitSliceExpr):
                base = self._gen_expr(expr.operand.base)
                hi = expr.operand.hi_bit
                lo = expr.operand.lo_bit
                return (
                    f"({{ uint32_t _tmp = BITFIELD_GET({base}, {hi}, {lo}); "
                    f"uint32_t _res = _tmp{actual_op}; "
                    f"BITFIELD_SET({base}, {hi}, {lo}, _tmp); _res; }})"
                )
            # If operand is a FieldIndexExpr, generate read-modify-write
            if isinstance(expr.operand, FieldIndexExpr):
                if isinstance(expr.operand.base, FieldAccessExpr):
                    parent = self._gen_expr(expr.operand.base.base)
                    field = expr.operand.base.field
                    idx_c = self._gen_expr(expr.operand.index) if expr.operand.index is not None else "0"
                    return (
                        f"({{ uint32_t _tmp = FIELD_INDEX_GET({parent}, {field}, {idx_c}); "
                        f"uint32_t _res = _tmp{actual_op}; "
                        f"switch ({idx_c} & 0x3) {{ "
                        f"case 0: {parent}.{field}0 = _tmp; break; "
                        f"case 1: {parent}.{field}1 = _tmp; break; "
                        f"case 2: {parent}.{field}2 = _tmp; break; "
                        f"case 3: {parent}.{field}3 = _tmp; break; }} _res; }})"
                    )
            return f"({operand}{actual_op})"
        return f"({op}{operand})"

    # ------------------------------------------------------------------
    # 字段访问 / 位切片 / 位索引
    # ------------------------------------------------------------------

    def _gen_field_access(self, expr: FieldAccessExpr) -> str:
        base = self._gen_expr(expr.base)
        field = expr.field
        # check composite field map first
        if isinstance(expr.base, IdentifierExpr):
            full_key = f"{expr.base.name}.{field}"
            if full_key in _COMPOSITE_FIELDS:
                return self._gen_composite_expr(full_key)
            if full_key in _FIELD_ALIASES:
                field = _FIELD_ALIASES[full_key].split(".")[-1]
        field = self._sanitize_field_name(field)
        return f"{base}.{field}"

    @staticmethod
    def _sanitize_field_name(name: str) -> str:
        """Sanitize a register field name to valid C identifier.
        Delegates to the shared _sanitise_c_name from cpp_reg_driver_gen.
        """
        return _sanitise_c_name(name)

    def _gen_composite_expr(self, comp_key: str) -> str:
        """Generate a C expression combining multiple sub-fields into one value.
        e.g. LoopDetectCtl.loopMac → ((loopMacHi & 0xFFFF) << 32) | (loopMacLo & 0xFFFFFFFF)
        For >64-bit composites, uses __uint128_t (GCC/Clang extension).
        """
        parts = _COMPOSITE_FIELDS.get(comp_key, [])
        if not parts:
            return "0"
        parent = comp_key.split(".")[0]
        terms = []
        total_w = sum(w for _, w in parts)
        shift = total_w
        uint_type = "__uint128_t" if total_w > 64 else "uint64_t"
        for sub_name, sub_w in parts:
            shift -= sub_w
            mask = (1 << sub_w) - 1
            terms.append(f"(({uint_type})({parent}.{sub_name} & 0x{mask:X}ULL) << {shift})")
        return "(" + " | ".join(terms) + ")"

    def _gen_bit_slice(self, expr: BitSliceExpr) -> str:
        hi = expr.hi_bit
        lo = expr.lo_bit
        base_expr = expr.base

        # Check if base is a composite field access
        if isinstance(base_expr, FieldAccessExpr) and isinstance(base_expr.base, IdentifierExpr):
            comp_key = f"{base_expr.base.name}.{base_expr.field}"
            if comp_key in _COMPOSITE_FIELDS:
                return self._gen_composite_bit_slice(comp_key, hi, lo)

        # Check if base is a field access where bit-slice exceeds field width
        if isinstance(base_expr, FieldAccessExpr) and isinstance(base_expr.base, IdentifierExpr):
            actual_w = self._get_field_width_from_regmap(
                base_expr.base.name, base_expr.field)
            slice_w = hi - lo + 1
            if actual_w is not None and actual_w > 0:
                # If slice width equals field width, just return the field value
                if slice_w == actual_w:
                    return self._gen_expr(base_expr)
                # Clamp hi/lo to field's bit range [actual_w-1 : 0]
                if hi >= actual_w:
                    offset = hi - (actual_w - 1)
                    hi = actual_w - 1
                    lo = max(0, lo - offset)
                if lo >= actual_w:
                    lo = actual_w - 1
                if lo < 0:
                    lo = 0
                if hi < 0:
                    return "0"

        base = self._gen_expr(base_expr)
        if hi == lo:
            return f"BITFIELD_GET({base}, {hi}, {hi})"
        return f"BITFIELD_GET({base}, {hi}, {lo})"

    def _get_field_width_from_regmap(self, parent: str, field: str) -> "Optional[int]":
        """Look up a field's bit-width from the reg map."""
        if self.ast.reg_map is None:
            return None
        # Known aliases for variable names → table names
        _PARENT_ALIASES = {"DsDestPort": "DsPort"}
        lookup = _PARENT_ALIASES.get(parent, parent)
        # Check registers
        for reg in self.ast.reg_map.registers:
            if reg.name == lookup:
                for f in reg.fields:
                    if f.name == field:
                        return f.hi_bit - f.lo_bit + 1
        # Check mem_tables
        for mt in self.ast.reg_map.mem_tables:
            if mt.name == lookup:
                for f in mt.fields:
                    if f.name == field:
                        return f.hi_bit - f.lo_bit + 1
        return None

    def _gen_composite_bit_slice(self, comp_key: str, hi: int, lo: int) -> str:
        """Generate BITFIELD_GET on a composite field, splitting across sub-fields."""
        parts = _COMPOSITE_FIELDS.get(comp_key, [])
        if not parts:
            return "0"
        parent = comp_key.split(".")[0]
        total_w = sum(w for _, w in parts)

        # Find which sub-field(s) the [hi:lo] range falls into
        # Sub-fields from MSB to LSB
        abs_hi = total_w - 1  # highest absolute bit
        result_terms = []     # list of (expr, width_of_this_term)
        slice_width = hi - lo + 1

        for sub_name, sub_w in parts:
            abs_lo = abs_hi - sub_w + 1
            if hi >= abs_lo and lo <= abs_hi:
                # This sub-field is at least partially covered
                sub_hi = min(hi, abs_hi) - abs_lo
                sub_lo = max(lo, abs_lo) - abs_lo
                term_w = sub_hi - sub_lo + 1
                if sub_hi == sub_lo:
                    result_terms.append(
                        (f"BITFIELD_GET({parent}.{sub_name}, {sub_hi}, {sub_lo})", term_w))
                else:
                    result_terms.append(
                        (f"BITFIELD_GET({parent}.{sub_name}, {sub_hi}, {sub_lo})", term_w))
            abs_hi = abs_lo - 1

        if len(result_terms) == 1:
            return result_terms[0][0]

        # If slice covers the entire composite field, return composite expression directly
        if slice_width == total_w:
            return self._gen_composite_expr(comp_key)

        # Multiple terms: shift and OR, LSB first
        # Compute shift for each term = sum of widths of all terms to its right
        composed = []
        accumulated_shift = 0
        for expr_str, term_w in reversed(result_terms):
            if accumulated_shift > 0:
                composed.append(f"((uint64_t)({expr_str}) << {accumulated_shift})")
            else:
                composed.append(f"(uint64_t)({expr_str})")
            accumulated_shift += term_w

        combined = " | ".join(reversed(composed))

        # If the result fits in uint64_t, return directly
        if slice_width <= 64:
            return f"(({combined}) & 0x{(1 << slice_width) - 1:X}ULL)"

        # For >64 bit results, we can't fit in a single expression.
        # Return low 64 bits with a warning comment.
        return f"/* WARNING: {slice_width}-bit slice exceeds 64 bits; truncating */ (({combined}) & 0xFFFFFFFFFFFFFFFFULL)"

    def _gen_bit_index(self, expr: BitIndexExpr) -> str:
        base = self._gen_expr(expr.base)
        idx = self._gen_expr(expr.index)
        # PacketByte is an array → use array subscript, not bit shift
        if isinstance(expr.base, IdentifierExpr) and expr.base.name == "PacketByte":
            return f"{base}[{idx}]"
        # If base is a table name, access _mem array: DsMacValid[idx] → DsMacValid_mem[idx]
        if isinstance(expr.base, IdentifierExpr):
            sym = self.symtab.lookup(expr.base.name)
            if sym is not None and sym.kind == "table":
                actual_table = _TABLE_ALIASES.get(expr.base.name, expr.base.name)
                return f"{actual_table}_mem[{idx}]"
        return f"((({base}) >> ({idx})) & 1)"

    # ------------------------------------------------------------------
    # 字段索引（aging{idx}）
    # ------------------------------------------------------------------

    def _gen_field_index(self, expr: FieldIndexExpr) -> str:
        """aging{idx} -> FIELD_INDEX_GET macro."""
        if isinstance(expr.base, FieldAccessExpr):
            parent = self._gen_expr(expr.base.base)
            field = expr.base.field
            idx_c = self._gen_expr(expr.index) if expr.index is not None else "0"
            return f"FIELD_INDEX_GET({parent}, {field}, {idx_c})"
        # If base is a table name: DsMacValid{idx} → DsMacValid_mem[idx]
        if isinstance(expr.base, IdentifierExpr):
            sym = self.symtab.lookup(expr.base.name)
            if sym is not None and sym.kind == "table":
                actual_table = _TABLE_ALIASES.get(expr.base.name, expr.base.name)
                idx_c = self._gen_expr(expr.index) if expr.index is not None else "0"
                return f"{actual_table}_mem[{idx_c}]"
        return f"{self._gen_expr(expr.base)}"

    def _gen_field_index_assign(self, stmt: AssignStmt) -> str:
        """aging{idx} = val → switch(idx & 3) { case 0: aging0 = val; break; ... }"""
        fiexpr = stmt.lhs  #  FieldIndexExpr
        if isinstance(fiexpr.base, FieldAccessExpr):
            parent = self._gen_expr(fiexpr.base.base)
            field = fiexpr.base.field
            idx_c = self._gen_expr(fiexpr.index) if fiexpr.index is not None else "0"
            rhs = self._gen_expr(stmt.rhs)
            lines = [f"switch ({idx_c} & 0x3) {{"]
            for i in range(4):
                lines.append(f"    case {i}: {parent}.{field}{i} = {rhs}; break;")
            lines.append("}")
            return "\n".join(lines)
        # If base is a table name: DsMacValid{idx} = val → memcpy
        if isinstance(fiexpr.base, IdentifierExpr):
            sym = self.symtab.lookup(fiexpr.base.name)
            if sym is not None and sym.kind == "table":
                actual_table = _TABLE_ALIASES.get(fiexpr.base.name, fiexpr.base.name)
                idx_c = self._gen_expr(fiexpr.index) if fiexpr.index is not None else "0"
                rhs = self._gen_expr(stmt.rhs)
                return f"memcpy(&{actual_table}_mem[{idx_c}], &{rhs}, sizeof({actual_table}_entry_t));"
        return "/* FieldIndex assign */;"

    # ------------------------------------------------------------------
    # 复合字段（.{fid, macAddr}）
    # ------------------------------------------------------------------

    def _gen_composite_field(self, expr: CompositeFieldExpr) -> str:
        """DsMacKey.{fid{i}, macAddr{i}} → helper function calls."""
        base = self._gen_expr(expr.base)
        field_names = expr.fields
        if "macAddr" in field_names or "fid" in field_names:
            return f"/* {base} composite {{{', '.join(field_names)}}} — use DsMacKey_ helper */"
        return f"{base}"

    def _gen_composite_compare(self, composite: CompositeFieldExpr, concat: ConcatExpr) -> str:
        """DsMacKey.{fid, macAddr} == {giFid, prMacDa} → two helper comparisons."""
        base = self._gen_expr(composite.base)
        fields = composite.fields
        parts = concat.parts
        conds: List[str] = []
        for i, fname in enumerate(fields):
            if i < len(parts):
                part_c = self._gen_expr(parts[i])
                if fname.startswith("fid"):
                    conds.append(f"(DsMacKey_get_fid(&({base}), i) == ({part_c}))")
                elif fname.startswith("macAddr"):
                    conds.append(f"(DsMacKey_get_macAddr(&({base}), i) == ({part_c}))")
        if conds:
            return "(" + " && ".join(conds) + ")"
        return f"/* composite compare on {base} */"

    # ------------------------------------------------------------------
    # Concat
    # ------------------------------------------------------------------

    def _gen_concat(self, expr: ConcatExpr) -> str:
        """{a, b, c} → ((a & mask_a) << shift_a) | ((b & mask_b) << shift_b) | (c & mask_c).

        Each part is masked to its declared bit-width before shifting.
        The leftmost part goes to the highest bits (MSB), rightmost to LSB.

        When widths are unknown for a part, defaults to 8 (byte-level concat).
        Reports an error if total width exceeds 64 bits.
        """
        if not expr.parts:
            return "0"

        bit_concat_enabled = self.syntax_features.get("bit_concat", False)

        parts: List[str] = []
        part_widths: List[int] = []  #  bit widths of each part (0 = unknown)

        for p in expr.parts:
            if isinstance(p, RangeExpr):
                # Try to expand static range: PacketByte0..PacketByte5 → individual bytes
                expanded = self._expand_range(p)
                if expanded is not None:
                    parts.extend(expanded)
                    part_widths.extend([8] * len(expanded))  # each byte is 8 bits
                else:
                    parts.append(self._gen_dynamic_range(p))
                    part_widths.append(0)  # unknown width
            else:
                part_expr = self._gen_expr(p)
                w = self._get_bit_width(p)
                pw = w if w is not None else 0

                # In bit_concat mode, mask each part to its declared width
                if bit_concat_enabled and pw > 0:
                    mask = (1 << pw) - 1
                    part_expr = f"(({part_expr}) & 0x{mask:X}ULL)"

                parts.append(part_expr)
                part_widths.append(pw)

        if len(parts) == 1:
            return parts[0]

        # Calculate total width
        known_widths = [w for w in part_widths if w > 0]
        total_known = sum(known_widths)

        # Check > 64 bit limitation
        if total_known > 64:
            print(f"WARNING: bit concat wider than 64 bits (total={total_known}) is not supported yet. "
                  f"Parts may be truncated.")
            # Still generate code but with a comment
            return f"/* WARNING: concat width {total_known} > 64 */ 0"

        # Build from right (LSB) to left (MSB)
        result = parts[-1]
        shift = 0
        for i, p in enumerate(reversed(parts[:-1])):
            part_idx = len(parts) - 2 - i
            pw = part_widths[part_idx + 1] if part_idx + 1 < len(part_widths) else 0
            # Use actual width if known, otherwise default to byte-level (8)
            w = pw if pw > 0 else 8
            shift += w
            result = f"((uint64_t)({p}) << {shift}) | ({result})"

        return result

    # ------------------------------------------------------------------
    # 函数调用 / MaxMin
    # ------------------------------------------------------------------

    def _gen_func_call(self, expr: FunctionCallExpr) -> str:
        if expr.name == "parser" and not expr.args:
            return "parser(PacketByte)"
        args = ", ".join(self._gen_expr(a) for a in expr.args)
        # If the callee is a process (not a function), emit _tick suffix
        callee_name = expr.name
        if self.ast.model is not None:
            for proc in self.ast.model.processes:
                if proc.name == callee_name:
                    callee_name = f"{callee_name}_tick"
                    break
        return f"{callee_name}({args})"

    def _gen_maxmin(self, expr: MaxMinExpr) -> str:
        args = [self._gen_expr(a) for a in expr.args]
        if len(args) == 2:
            a, b = args
            op = ">" if expr.func == "max" else "<"
            return f"(({a}){op}({b})?({a}):({b}))"
        if len(args) == 3:
            a, b, c = args
            op = ">" if expr.func == "max" else "<"
            return f"(({a}){op}({b})?(({a}){op}({c})?({a}):({c})):(({b}){op}({c})?({b}):({c})))"
        return args[0] if args else "0"

    # ------------------------------------------------------------------
    # Range
    # ------------------------------------------------------------------

    def _gen_range(self, expr: RangeExpr) -> str:
        s = self._gen_expr(expr.start)
        e = self._gen_expr(expr.end)
        return f"/* range {s}..{e} */"

    def _expand_range(self, expr: "RangeExpr") -> "Optional[List[str]]":
        """
        Try to expand a RangeExpr into individual byte parts.
        
        Handles:
          PacketByte0..PacketByte5  → ["PacketByte[0]", "PacketByte[1]", ..., "PacketByte[5]"]
          PacketByte[offset+12]..PacketByte[offset+15] → None (dynamic, use _gen_dynamic_range)
          
        Returns None if expansion is not possible (dynamic range).
        """
        s_idx = None
        e_idx = None
        
        # Check if start is a static PacketByte<N>
        if isinstance(expr.start, IdentifierExpr):
            s_idx = self._is_packet_byte_index(expr.start.name)
        elif isinstance(expr.start, IntLiteral):
            s_idx = expr.start.value
        
        # Check if end is a static PacketByte<N>
        if isinstance(expr.end, IdentifierExpr):
            e_idx = self._is_packet_byte_index(expr.end.name)
        elif isinstance(expr.end, IntLiteral):
            e_idx = expr.end.value
        
        if s_idx is not None and e_idx is not None and s_idx <= e_idx:
            return [f"PacketByte[{i}]" for i in range(s_idx, e_idx + 1)]
        
        return None

    def _gen_dynamic_range(self, expr: "RangeExpr") -> str:
        """
        Generate code for a dynamic range like PacketByte[offset+12]..PacketByte[offset+15].
        Extracts the index expressions and calls _concat_range(start_idx, end_idx).
        """
        def _extract_index(e):
            """Extract the index expression from PacketByte[...] BitIndexExpr."""
            from compiler.parser.ast_nodes import BitIndexExpr, IdentifierExpr
            if isinstance(e, BitIndexExpr):
                base = e.base
                if isinstance(base, IdentifierExpr) and base.name == "PacketByte":
                    return self._gen_expr(e.index)
            # Try to resolve identifier to PacketByte[N]
            if isinstance(e, IdentifierExpr):
                idx = self._is_packet_byte_index(e.name)
                if idx is not None:
                    return str(idx)
            return self._gen_expr(e)
        
        start_idx = _extract_index(expr.start)
        end_idx = _extract_index(expr.end)
        return f"_concat_range({start_idx}, {end_idx})"

    # ==================================================================
    # User types / globals generation (project mode)
    # ==================================================================

    def generate_user_types_h(self) -> str:
        """Generate 'generated_user_types.h' content."""
        # Populate known symbols and typedef names so _type_to_c works correctly
        self._collect_known_user_symbols()
        # Build typedef_map (alias → C type) for type resolution
        self._typedef_map = {}
        all_typedefs = []
        if hasattr(self.ast, 'typedefs') and self.ast.typedefs:
            all_typedefs.extend(self.ast.typedefs)
        if hasattr(self.ast, 'model') and self.ast.model:
            for td in getattr(self.ast.model, 'typedefs', []) or []:
                all_typedefs.append(td)
        for td in all_typedefs:
            if td.kind == "alias":
                ct = self._map_type_name(td.raw_type)
                self._typedef_map[td.name] = ct
            elif td.kind in ("struct", "enum"):
                self._typedef_map[td.name] = td.name

        lines: List[str] = []
        lines.append("/* Auto-generated user types and extern declarations */")
        lines.append("#ifndef _GENERATED_USER_TYPES_H_")
        lines.append("#define _GENERATED_USER_TYPES_H_")
        lines.append("")
        lines.append("#include <stdint.h>")
        lines.append("")

        # -- Struct typedefs --
        structs = getattr(self.ast, 'structs', None) or []
        if structs:
            lines.append("/* Struct type definitions */")
            for sdef in structs:
                lines.extend(self._gen_struct(sdef))
            # Extern instances
            lines.append("/* Struct instances (extern) */")
            for sdef in structs:
                lines.append(f"extern {sdef.name}_t {sdef.name};")
            lines.append("")

        # -- Enum type definitions --
        enums = getattr(self.ast, 'enums', None) or []
        if enums:
            lines.append("/* Enum type definitions */")
            for edef in enums:
                lines.extend(self._gen_enum(edef))

        # -- Typedef definitions --
        typedefs = getattr(self.ast, 'typedefs', None) or []
        if typedefs:
            lines.append("/* Typedef definitions */")
            for td in typedefs:
                lines.extend(self._gen_typedef(td))

        # -- Global variable extern declarations --
        globals_list = getattr(self.ast, 'globals', None) or []
        if globals_list:
            lines.append("/* Global variable extern declarations */")
            for g in globals_list:
                if g.name == "PacketByte":
                    continue
                ct = self._type_to_c(g.var_type)
                lines.append(f"extern {ct} {g.name};")
            lines.append("")

        # -- Cross-function shared variable extern declarations --
        cross_vars = self._compute_cross_func_vars()
        if cross_vars:
            lines.append("/* Cross-function shared variable extern declarations */")
            for vname in sorted(cross_vars):
                ct = self._cross_func_var_c_type(vname)
                lines.append(f"extern {ct} {vname};")
            lines.append("")

        lines.append("#endif /* _GENERATED_USER_TYPES_H_ */")
        return "\n".join(lines) + "\n"

    def generate_user_globals_c(self) -> str:
        """Generate 'generated_user_globals.c' content."""
        # Populate typedef names (same as generate_user_types_h)
        self._collect_known_user_symbols()
        self._typedef_map = {}
        all_typedefs = []
        if hasattr(self.ast, 'typedefs') and self.ast.typedefs:
            all_typedefs.extend(self.ast.typedefs)
        if hasattr(self.ast, 'model') and self.ast.model:
            for td in getattr(self.ast.model, 'typedefs', []) or []:
                all_typedefs.append(td)
        for td in all_typedefs:
            if td.kind == "alias":
                ct = self._map_type_name(td.raw_type)
                self._typedef_map[td.name] = ct
            elif td.kind in ("struct", "enum"):
                self._typedef_map[td.name] = td.name

        lines: List[str] = []
        lines.append("/* Auto-generated user global variable definitions */")
        lines.append('#include "generated_user_types.h"')
        lines.append("")

        # -- Struct instances --
        structs = getattr(self.ast, 'structs', None) or []
        if structs:
            lines.append("/* Struct instances */")
            for sdef in structs:
                lines.append(f"{sdef.name}_t {sdef.name};")
            lines.append("")

        # -- Global variable definitions --
        globals_list = getattr(self.ast, 'globals', None) or []
        if globals_list:
            lines.append("/* Global variables */")
            for g in globals_list:
                if g.name == "PacketByte":
                    continue
                ct = self._type_to_c(g.var_type)
                if ct in self._typedef_names:
                    lines.append(f"{ct} {g.name};")
                else:
                    lines.append(f"{ct} {g.name} = 0;")
            lines.append("")

        # -- Cross-function shared variable definitions --
        cross_vars = self._compute_cross_func_vars()
        if cross_vars:
            lines.append("/* Cross-function shared variables */")
            for vname in sorted(cross_vars):
                ct = self._cross_func_var_c_type(vname)
                lines.append(f"{ct} {vname} = 0;")
            lines.append("")

        return "\n".join(lines) + "\n"
        
        start_idx = _extract_index(expr.start)
        end_idx = _extract_index(expr.end)
        return f"_concat_range({start_idx}, {end_idx})"
