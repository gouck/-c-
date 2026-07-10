"""
compiler/semantic/type_checker.py
Semantic type-checker for the 8m compiler.
Walks the AST, infers types for every expression node, and validates
assignment width compatibility.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Union

from compiler.parser.ast_nodes import (
    # types
    BitVectorType, BoolType, StructType, Type,
    # expressions
    IdentifierExpr, IntLiteral, BinLiteral, HexLiteral,
    BinaryOpExpr, UnaryOpExpr, FieldAccessExpr, BitSliceExpr,
    BitIndexExpr, FieldIndexExpr, CompositeFieldExpr,
    ConcatExpr, FunctionCallExpr, MaxMinExpr, RangeExpr, CompoundExpr,
    DesignatedInitExpr,
    Expr,
    # statements
    CompoundStmt, WhileStmt, ForStmt, IfStmt, SwitchStmt, CaseStmt,
    AssignStmt, CompoundAssignStmt, IncDecStmt,
    TableReadStmt, TableWriteStmt, ExprStmt, VarDeclStmt,
    DelayStmt, EnqueueStmt, ReplaceStmt, InsertStmt, RemoveStmt,
    SendStmt, ReturnStmt, BreakStmt,
    Stmt,
    # top-level
    FunctionDef, ProcessDef, PseudoCModel, TranslationUnit,
)
from compiler.semantic.symbol_table import Symbol, SymbolTable
from compiler.utils.diagnostics import Diagnostic, diag_error


# ======================================================================
# Public entry point
# ======================================================================

def analyze(ast: TranslationUnit, symbol_table: SymbolTable,
            syntax_features: Optional[Dict[str, bool]] = None) -> "TypeChecker":
    """
    Run semantic analysis on *ast* using *symbol_table*.

    Returns the TypeChecker instance so callers can inspect
    ``checker.errors`` and ``checker.warnings``.
    """
    checker = TypeChecker(symbol_table, syntax_features=syntax_features)
    checker.check(ast)
    return checker


# ======================================================================
# TypeChecker
# ======================================================================

class TypeChecker:
    """
    Walks the AST and performs type inference and compatibility checks.

    Usage:
        checker = TypeChecker(symtab)
        checker.check(translation_unit)
        if checker.errors:
            for e in checker.errors: print(e)
    """

    def __init__(self, symbol_table: SymbolTable,
                 syntax_features: Optional[Dict[str, bool]] = None) -> None:
        self.symtab: SymbolTable = symbol_table
        self.errors: List[str] = []       # soft errors（统计但不拦截）
        self.hard_errors: List[Diagnostic] = []  # hard errors（必须拦截）
        self.warnings: List[str] = []
        self.syntax_features: Dict[str, bool] = syntax_features or {}
        # per-function / per-process local scope
        self._local_scope: Optional[SymbolTable] = None
        # reg_map field index: name → set of field names
        self._reg_map_fields: Dict[str, set] = {}
        self._reg_map_names: set = set()  # all known register/table names

    @staticmethod
    def _make_diag(msg: str, node: Any = None, hint: str = "") -> Diagnostic:
        """Create a Diagnostic with location extracted from an AST node."""
        f = getattr(node, 'source_file', '') or ''
        l = getattr(node, 'lineno', 0) or 0
        c = getattr(node, 'col_offset', 0) or 0
        return Diagnostic("error", msg, file=f, line=l, column=c, hint=hint)

    # ==================================================================
    # Top-level entry
    # ==================================================================

    def check(self, ast: TranslationUnit) -> None:
        """Walk every function and process body in the AST."""
        # Build reg_map field index
        self._build_reg_map_index(ast.reg_map)
        if ast.model is not None:
            for func in ast.model.functions:
                self._check_function(func)
            for proc in ast.model.processes:
                self._check_process(proc)

    # ==================================================================
    # RegMap field index
    # ==================================================================

    def _build_reg_map_index(self, reg_map) -> None:
        """Build an index from register/table names to their field names."""
        self._reg_map_fields = {}
        self._reg_map_names = set()
        if reg_map is None:
            return
        # Known composite / alias field base names (from c_codegen.py _COMPOSITE_FIELDS, _FIELD_ALIASES)
        _KNOWN_COMPOSITE_BASES: Dict[str, set] = {
            "DsMacKey": {"fid", "macAddr"},
            "DsMacAging": {"aging"},
            "VlanIdCamCtl": {"vlanId"},
            "PriorAssignCtl": {"ip0Addr", "ip0Mask", "ip1Addr", "ip1Mask"},
            "LoopDetectCtl": {"loopMac"},
        }
        # Well-known DSL variables handled by codegen (not in reg_map)
        _KNOWN_DSL_VARS = {
            "DsMacLrn", "DsMacFwd", "DsMacAing", "DsDestPort",
        }
        # Alias variable → source table name mapping
        _ALIAS_TO_TABLE: Dict[str, str] = {
            "DsMacLrn": "DsMac", "DsMacFwd": "DsMac", "DsMacAing": "DsMacAging",
            "DsDestPort": "DsPort",
        }
        for t in reg_map.mem_tables:
            names = {t.name}
            if t.full_name and t.full_name != t.name:
                names.add(t.full_name)
            for n in names:
                self._reg_map_names.add(n)
                fields = self._reg_map_fields.setdefault(n, set())
                for f in t.fields:
                    fields.add(f.name)
                if n in _KNOWN_COMPOSITE_BASES:
                    fields.update(_KNOWN_COMPOSITE_BASES[n])
        for r in reg_map.registers:
            names = {r.name}
            if r.full_name and r.full_name != r.name:
                names.add(r.full_name)
            for n in names:
                self._reg_map_names.add(n)
                fields = self._reg_map_fields.setdefault(n, set())
                for f in r.fields:
                    fields.add(f.name)
                if n in _KNOWN_COMPOSITE_BASES:
                    fields.update(_KNOWN_COMPOSITE_BASES[n])
        # Add known DSL variables (already handled by codegen)
        for v in _KNOWN_DSL_VARS:
            if v not in self._reg_map_names:
                self._reg_map_names.add(v)
                self._reg_map_fields.setdefault(v, set())
            names = {r.name}
            if r.full_name and r.full_name != r.name:
                names.add(r.full_name)
            for n in names:
                self._reg_map_names.add(n)
                fields = self._reg_map_fields.setdefault(n, set())
                for f in r.fields:
                    fields.add(f.name)
                # Add known composite field bases
                if n in _KNOWN_COMPOSITE_BASES:
                    fields.update(_KNOWN_COMPOSITE_BASES[n])

    def _get_reg_map_fields(self, name: str) -> Optional[set]:
        """Return the set of field names for a register/table, or None if unknown."""
        _ALIAS_TO_TABLE = {
            "DsMacLrn": "DsMac", "DsMacFwd": "DsMac", "DsMacAing": "DsMacAging",
            "DsDestPort": "DsPort",
        }
        # Resolve known aliases first
        if name in _ALIAS_TO_TABLE:
            src = _ALIAS_TO_TABLE[name]
            if src in self._reg_map_fields and self._reg_map_fields[src]:
                return self._reg_map_fields[src]
        # Try exact match
        if name in self._reg_map_fields and self._reg_map_fields[name]:
            return self._reg_map_fields[name]
        # Try with Ds prefix / without Ds prefix
        if "Ds" + name in self._reg_map_fields:
            return self._reg_map_fields["Ds" + name]
        if name.startswith("Ds") and name[2:] in self._reg_map_fields:
            return self._reg_map_fields[name[2:]]
        # Return empty set for known names (avoid None → skips check)
        if name in self._reg_map_fields or name in _ALIAS_TO_TABLE:
            return set()
        return None

    def _is_reg_map_name(self, name: str) -> bool:
        """Check if a name refers to a register or table in the reg map."""
        if name in self._reg_map_names:
            return True
        # Known aliases
        if name in {"DsMacLrn", "DsMacFwd", "DsMacAing", "DsDestPort"}:
            return True
        # Try prefix/suffix variations
        if "Ds" + name in self._reg_map_names:
            return True
        if name.startswith("Ds") and name[2:] in self._reg_map_names:
            return True
        return False

    # ------------------------------------------------------------------
    # Function / Process
    # ------------------------------------------------------------------

    def _check_function(self, func: FunctionDef) -> None:
        """Check a function: create local scope for params, check body."""
        saved = self._local_scope
        self._local_scope = SymbolTable(parent=self.symtab)
        # register parameters as local variables
        for p in func.params:
            self._local_scope.define(Symbol(
                name=p.name, kind="variable", type=p.param_type,
            ))
        if func.body is not None:
            self._check_compound(func.body)
        self._local_scope = saved

    def _check_process(self, proc: ProcessDef) -> None:
        """Check a process: create local scope, check body."""
        saved = self._local_scope
        self._local_scope = SymbolTable(parent=self.symtab)
        if proc.body is not None:
            self._check_compound(proc.body)
        self._local_scope = saved

    # ==================================================================
    # Statement dispatch
    # ==================================================================

    def _check_statement(self, stmt: Optional[Stmt]) -> None:
        """Dispatch a single statement to its handler."""
        if stmt is None:
            return
        if isinstance(stmt, CompoundStmt):
            self._check_compound(stmt)
        elif isinstance(stmt, AssignStmt):
            self._check_assign(stmt)
        elif isinstance(stmt, CompoundAssignStmt):
            self._check_compound_assign(stmt)
        elif isinstance(stmt, IncDecStmt):
            self._check_inc_dec(stmt)
        elif isinstance(stmt, IfStmt):
            self._check_if(stmt)
        elif isinstance(stmt, WhileStmt):
            self._check_while(stmt)
        elif isinstance(stmt, ForStmt):
            self._check_for(stmt)
        elif isinstance(stmt, SwitchStmt):
            self._check_switch(stmt)
        elif isinstance(stmt, VarDeclStmt):
            self._check_var_decl(stmt)
        elif isinstance(stmt, TableReadStmt):
            self._check_table_read(stmt)
        elif isinstance(stmt, TableWriteStmt):
            self._check_table_write(stmt)
        elif isinstance(stmt, DelayStmt):
            self.infer_type(stmt.cycles)
        elif isinstance(stmt, ExprStmt):
            self.infer_type(stmt.expr)
        elif isinstance(stmt, ReturnStmt):
            if stmt.expr is not None:
                self.infer_type(stmt.expr)
        elif isinstance(stmt, (BreakStmt,)):
            pass
        elif isinstance(stmt, (ReplaceStmt, InsertStmt, RemoveStmt,
                               SendStmt, EnqueueStmt)):
            # hardware primitives — infer types for sub-expressions only
            for attr in ("target", "from_byte", "to_byte", "source",
                          "value", "position", "expr"):
                sub = getattr(stmt, attr, None)
                if sub is not None and not isinstance(sub, str):
                    try:
                        self.infer_type(sub)
                    except Exception:
                        pass

    # ------------------------------------------------------------------
    # Compound
    # ------------------------------------------------------------------

    def _check_compound(self, stmt: CompoundStmt) -> None:
        for s in stmt.stmts:
            self._check_statement(s)

    # ------------------------------------------------------------------
    # Assignment
    # ------------------------------------------------------------------

    def _check_assign(self, stmt: AssignStmt) -> None:
        """Check lhs = rhs for width compatibility."""
        lhs_t = self.infer_type(stmt.lhs)
        rhs_t = self.infer_type(stmt.rhs)
        lhs_w = self._type_width(lhs_t)
        rhs_w = self._type_width(rhs_t)

        # bit_concat strict mode: exact width match required
        bit_concat_enabled = self.syntax_features.get("bit_concat", False)

        if lhs_w is not None and rhs_w is not None:
            if bit_concat_enabled:
                # Strict mode: LHS width must equal RHS width exactly
                if isinstance(stmt.lhs, BitSliceExpr) and isinstance(stmt.rhs, ConcatExpr):
                    if rhs_w != lhs_w:
                        self.hard_errors.append(
                            self._make_diag(
                                f"bit concat width mismatch: lhs width={lhs_w}, rhs width={rhs_w}",
                                stmt)
                        )
                        return
                elif isinstance(stmt.rhs, DesignatedInitExpr):
                    # Designated init: skip width check (handled by codegen)
                    return
                elif isinstance(stmt.rhs, ConcatExpr):
                    # RHS is concat but LHS is not bit-slice: still check width
                    if rhs_w != lhs_w:
                        self.warnings.append(
                            f"bit concat width mismatch: lhs width={lhs_w}, rhs width={rhs_w}"
                        )
                elif rhs_w > lhs_w:
                    self.hard_errors.append(
                        self._make_diag(
                            f"Assignment RHS width ({rhs_w}) exceeds LHS width ({lhs_w}); "
                            f"high bits will be truncated.",
                            stmt)
                    )
            else:
                # Legacy/compat mode: warn on overflow only
                if rhs_w > lhs_w:
                    self.warnings.append(
                        f"Assignment RHS width ({rhs_w}) exceeds LHS width ({lhs_w}); "
                        f"high bits will be truncated."
                    )

    def _check_compound_assign(self, stmt: CompoundAssignStmt) -> None:
        """Check lhs op= rhs."""
        self.infer_type(stmt.lhs)
        self.infer_type(stmt.rhs)

    def _check_inc_dec(self, stmt: IncDecStmt) -> None:
        self.infer_type(stmt.operand)

    # ------------------------------------------------------------------
    # If / While / For
    # ------------------------------------------------------------------

    def _check_if(self, stmt: IfStmt) -> None:
        self.infer_type(stmt.cond)
        self._check_statement(stmt.then_stmt)
        if stmt.else_stmt is not None:
            self._check_statement(stmt.else_stmt)

    def _check_while(self, stmt: WhileStmt) -> None:
        self.infer_type(stmt.cond)
        self._check_statement(stmt.body)

    def _check_for(self, stmt: ForStmt) -> None:
        if stmt.init is not None:
            self._check_statement(stmt.init)
        if stmt.cond is not None:
            self.infer_type(stmt.cond)
        if stmt.incr is not None:
            self._check_statement(stmt.incr)
        if stmt.body is not None:
            self._check_statement(stmt.body)

    # ------------------------------------------------------------------
    # Switch / Case
    # ------------------------------------------------------------------

    def _check_switch(self, stmt: SwitchStmt) -> None:
        self.infer_type(stmt.expr)
        for cs in stmt.cases:
            if cs.value is not None:
                self.infer_type(cs.value)
            if cs.stmt is not None:
                self._check_statement(cs.stmt)

    # ------------------------------------------------------------------
    # 变量声明
    # ------------------------------------------------------------------

    def _check_var_decl(self, stmt: VarDeclStmt) -> None:
        """Register a local variable in the current process/function scope."""
        # Derive type from initializer if var_type is not set
        var_type = stmt.var_type
        if var_type is None and stmt.init is not None:
            var_type = self.infer_type(stmt.init)
        # Register in local scope
        if self._local_scope is not None:
            try:
                self._local_scope.define(Symbol(
                    name=stmt.name,
                    kind="variable",
                    type=var_type,
                    decl=stmt,
                ))
            except ValueError:
                self.errors.append(
                    f"Variable '{stmt.name}' already declared in this scope."
                )
        # Check initializer
        if stmt.init is not None:
            self.infer_type(stmt.init)

        # ── Width check for bit-slice var decl with concat RHS ──
        bit_concat_enabled = self.syntax_features.get("bit_concat", False)
        if bit_concat_enabled and stmt.hi_bit is not None and stmt.lo_bit is not None:
            if isinstance(stmt.init, ConcatExpr):
                lhs_w = stmt.hi_bit - stmt.lo_bit + 1
                # 仅当所有子表达式宽度可确定（非RangeExpr、非未知标识符）时才检查
                total_w = 0
                all_known = True
                for p in stmt.init.parts:
                    if isinstance(p, RangeExpr):
                        all_known = False
                        break
                    pt = self.infer_type(p)
                    pw = self._type_width(pt)
                    if pw is not None and pw > 0:
                        total_w += pw
                    elif isinstance(p, IntLiteral):
                        total_w += self._min_bits_for_value(p.value)
                    elif isinstance(p, (HexLiteral, BinLiteral)):
                        total_w += p.width if p.width > 0 else 1
                    else:
                        all_known = False
                        break
                if all_known and total_w > 0 and total_w != lhs_w:
                    self.hard_errors.append(
                        self._make_diag(
                            f"bit concat width mismatch: lhs width={lhs_w}, rhs width={total_w}",
                            stmt)
                    )

    # ------------------------------------------------------------------
    # Table read / write
    # ------------------------------------------------------------------

    def _check_table_read(self, stmt: TableReadStmt) -> None:
        """Verify the table exists and the index expression is valid."""
        if not self._is_reg_map_name(stmt.table_name):
            self.hard_errors.append(
                self._make_diag(f"寄存器/表不存在：{stmt.table_name}", stmt)
            )
        self.infer_type(stmt.index)

    def _check_table_write(self, stmt: TableWriteStmt) -> None:
        if not self._is_reg_map_name(stmt.table_name):
            self.hard_errors.append(
                self._make_diag(f"寄存器/表不存在：{stmt.table_name}", stmt)
            )
        self.infer_type(stmt.index)
        self.infer_type(stmt.value)

    # ==================================================================
    # Expression type inference
    # ==================================================================

    def infer_type(self, expr: Expr) -> Optional[Type]:
        """
        Derive the type of *expr* and return it.

        Returns None when the type cannot be determined (e.g. undefined
        identifier).  Errors are appended to ``self.errors``.
        """
        # ---- IdentifierExpr ----
        if isinstance(expr, IdentifierExpr):
            # Check if this looks like a register/table name but isn't known
            name = expr.name
            if (name.startswith("Ds") or name.endswith("Ctl")) and not self._is_reg_map_name(name):
                # Known .h struct instances — skip (PI, CtlAclQosLookup, ParserResult)
                _known_h_names = {"PI", "CtlAclQosLookup", "ParserResult",
                                  "PacketByte", "PacketByte0", "PacketByte5", "PacketByte6",
                                  "PacketByte11", "PacketByte12", "PacketByte13"}
                if name not in _known_h_names:
                    self.hard_errors.append(
                        self._make_diag(f"寄存器/表不存在：{name}", expr)
                    )
                    return None
            sym = self._lookup(expr.name)
            if sym is None:
                self.errors.append(f"Undefined identifier '{expr.name}'.")
                return None
            # enum_member: an integral constant — return uint32
            if sym.kind == "enum_member":
                return BitVectorType(width=32)
            if sym.type is not None:
                return sym.type
            if sym.bit_width is not None:
                hi, lo = sym.bit_width
                return BitVectorType(width=hi - lo + 1)
            # For tables / registers / structs — no simple type
            return None

        # ---- IntLiteral ----
        if isinstance(expr, IntLiteral):
            w = self._min_bits_for_value(expr.value)
            return BitVectorType(width=w)

        # ---- HexLiteral ----
        if isinstance(expr, HexLiteral):
            w = expr.width or expr.value.bit_length() or 1
            if expr.width > 0:
                max_val = (1 << expr.width) - 1
                if expr.value > max_val:
                    self.hard_errors.append(
                        self._make_diag(
                            f"Verilog literal overflow: {expr.width}'h{expr.value:X} "
                            f"does not fit in {expr.width} bits (max=0x{max_val:X})",
                            expr)
                    )
            return BitVectorType(width=w)

        # ---- BinLiteral ----
        if isinstance(expr, BinLiteral):
            # Overflow check: value must fit in declared width
            if expr.width > 0:
                max_val = (1 << expr.width) - 1
                if expr.value > max_val:
                    radix = getattr(expr, 'radix', 'd')
                    if radix == 'h':
                        val_str = f"{expr.width}'h{expr.value:X}"
                        max_str = f"0x{max_val:X}"
                    elif radix == 'b':
                        val_str = f"{expr.width}'b{expr.value:b}"
                        max_str = f"0b{max_val:b}"
                    else:
                        val_str = f"{expr.width}'d{expr.value}"
                        max_str = str(max_val)
                    self.hard_errors.append(
                        self._make_diag(
                            f"Verilog literal overflow: {val_str} "
                            f"does not fit in {expr.width} bits (max={max_str})",
                            expr)
                    )
            return BitVectorType(width=expr.width)

        # ---- BinaryOpExpr ----
        if isinstance(expr, BinaryOpExpr):
            lt = self.infer_type(expr.left)
            rt = self.infer_type(expr.right)
            lw = self._type_width(lt)
            rw = self._type_width(rt)

            # logical ops → BoolType
            if expr.op in ("&&", "||", "!", "==", "!=", "<", ">", "<=", ">="):
                return BoolType()

            # bitwise / arithmetic → max width
            if lw is not None and rw is not None:
                if expr.op in ("<<",):
                    # shift-left: width is left + shift amount
                    shift_amt = self._expr_to_int(expr.right)
                    if shift_amt is not None:
                        return BitVectorType(width=lw + shift_amt)
                    return BitVectorType(width=lw)
                return BitVectorType(width=max(lw, rw))
            if lw is not None:
                return BitVectorType(width=lw)
            if rw is not None:
                return BitVectorType(width=rw)
            return None

        # ---- UnaryOpExpr ----
        if isinstance(expr, UnaryOpExpr):
            ot = self.infer_type(expr.operand)
            if expr.op in ("!",):
                return BoolType()
            # ~, -, + → same type as operand
            if ot is not None:
                return ot
            ow = self._type_width(ot)
            if ow is not None:
                return BitVectorType(width=ow)
            return None

        # ---- FieldAccessExpr ----
        if isinstance(expr, FieldAccessExpr):
            if isinstance(expr.base, IdentifierExpr):
                parent = expr.base.name
                # Check reg_map fields first (hard error for non-existent fields)
                reg_fields = self._get_reg_map_fields(parent)
                if reg_fields is not None:
                    if expr.field not in reg_fields:
                        if not expr.field.startswith("__"):
                            self.hard_errors.append(
                                self._make_diag(
                                    f"字段不存在：{parent}.{expr.field}", expr)
                            )
                    return None
                # If parent looks like a register/table name but ISN'T in reg_map, flag it
                if (parent.startswith("Ds") or parent.endswith("Ctl")) and not self._is_reg_map_name(parent):
                    pass  # Skip — could be a user struct, let the normal check handle it

                fsym = self.symtab.lookup_field(parent, expr.field)
                if fsym is None and self._local_scope is not None:
                    fsym = self._local_scope.lookup_field(parent, expr.field)
                # If field not found directly, try resolving via parent's type
                if fsym is None:
                    parent_sym = self._lookup(parent)
                    if parent_sym is not None and parent_sym.type is not None:
                        type_name = None
                        if isinstance(parent_sym.type, StructType):
                            type_name = parent_sym.type.name
                        if type_name:
                            fsym = self.symtab.lookup_field(type_name, expr.field)
                            if fsym is None and self._local_scope is not None:
                                fsym = self._local_scope.lookup_field(type_name, expr.field)
                if fsym is not None:
                    if fsym.type is not None:
                        return fsym.type
                    if fsym.bit_width is not None:
                        hi, lo = fsym.bit_width
                        return BitVectorType(width=hi - lo + 1)
                # Only soft-error if the parent is NOT a reg_map name (already checked above)
                if reg_fields is None:
                    self.errors.append(
                        f"Field '{expr.field}' not found in '{parent}'."
                    )
            return None

        # ---- BitSliceExpr ----
        if isinstance(expr, BitSliceExpr):
            w = expr.hi_bit - expr.lo_bit + 1
            if w > 0:
                return BitVectorType(width=w)
            return BitVectorType(width=1)

        # ---- BitIndexExpr ----
        if isinstance(expr, BitIndexExpr):
            return BitVectorType(width=1)

        # ---- FieldIndexExpr ----
        if isinstance(expr, FieldIndexExpr):
            # field index (e.g. aging{idx}) — width depends on parent field
            if isinstance(expr.base, FieldAccessExpr):
                inner = self.infer_type(expr.base)
                return inner
            return BitVectorType(width=1)

        # ---- CompositeFieldExpr ----
        if isinstance(expr, CompositeFieldExpr):
            total_w = 0
            for fname in expr.fields:
                # try to look up each field
                parent = ""
                if isinstance(expr.base, IdentifierExpr):
                    parent = expr.base.name
                fsym = self.symtab.lookup_field(parent, fname)
                if fsym is not None and fsym.bit_width is not None:
                    hi, lo = fsym.bit_width
                    total_w += hi - lo + 1
            if total_w > 0:
                return BitVectorType(width=total_w)
            return None

        # ---- ConcatExpr ----
        if isinstance(expr, ConcatExpr):
            total_w = 0
            for p in expr.parts:
                pt = self.infer_type(p)
                pw = self._type_width(pt)
                if pw is not None:
                    total_w += pw
                elif isinstance(p, IntLiteral):
                    total_w += self._min_bits_for_value(p.value)
            if total_w > 0:
                return BitVectorType(width=total_w)
            return None

        # ---- FunctionCallExpr ----
        if isinstance(expr, FunctionCallExpr):
            # infer arg types
            for a in expr.args:
                self.infer_type(a)
            sym = self._lookup(expr.name)
            if sym is not None and sym.kind == "function":
                return sym.type  #  return type
            # built-in / unknown → use arg widths
            max_w = 0
            for a in expr.args:
                w = self.get_bit_width(a)
                if w is not None:
                    max_w = max(max_w, w)
            if max_w > 0:
                return BitVectorType(width=max_w)
            return None

        # ---- MaxMinExpr ----
        if isinstance(expr, MaxMinExpr):
            max_w = 0
            for a in expr.args:
                w = self.get_bit_width(a)
                if w is not None:
                    max_w = max(max_w, w)
            if max_w > 0:
                return BitVectorType(width=max_w)
            return None

        # ---- RangeExpr ----
        if isinstance(expr, RangeExpr):
            sw = self.get_bit_width(expr.start)
            ew = self.get_bit_width(expr.end)
            w = max(sw or 1, ew or 1)
            return BitVectorType(width=w)

        # ---- CompoundExpr ----
        if isinstance(expr, CompoundExpr):
            for e in expr.exprs:
                self.infer_type(e)
            return None

        return None

    # ==================================================================
    # Bit-width helpers
    # ==================================================================

    def get_bit_width(self, expr_or_type: Union[Expr, Type, None]) -> Optional[int]:
        """Return the bit-width of an expression or type."""
        if expr_or_type is None:
            return None
        if isinstance(expr_or_type, (BitVectorType, BoolType, StructType)):
            return self._type_width(expr_or_type)
        # treat as expression
        t = self.infer_type(expr_or_type)
        return self._type_width(t)

    @staticmethod
    def _type_width(t: Optional[Type]) -> Optional[int]:
        """Extract bit-width from a Type object."""
        if isinstance(t, BitVectorType):
            return t.width
        if isinstance(t, BoolType):
            return 1
        return None

    @staticmethod
    def _min_bits_for_value(value: int) -> int:
        """Minimum bits needed to represent *value* (1 for 0)."""
        if value == 0:
            return 1
        return value.bit_length()

    @staticmethod
    def _expr_to_int(e: Expr) -> Optional[int]:
        """Extract a constant integer from a literal expression."""
        if isinstance(e, IntLiteral):
            return e.value
        if isinstance(e, HexLiteral):
            return e.value
        if isinstance(e, BinLiteral):
            return e.value
        return None

    # ==================================================================
    # Symbol lookup (local → global)
    # ==================================================================

    def _lookup(self, name: str) -> Optional[Symbol]:
        """Look up *name* in local scope first, then global."""
        if self._local_scope is not None:
            sym = self._local_scope.lookup(name, recurse=False)
            if sym is not None:
                return sym
        return self.symtab.lookup(name, recurse=True)
