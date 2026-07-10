"""
compiler/parser/ast_nodes.py
AST node definitions for the 8m compiler.
All nodes are implemented as Python dataclasses with full type annotations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Union


# ---------------------------------------------------------------------------
# Type system
# ---------------------------------------------------------------------------

@dataclass
class BitVectorType:
    """Unsigned bit-vector type of a given width (e.g. bit<8>)."""
    width: int


@dataclass
class BoolType:
    """Boolean type."""
    pass


@dataclass
class StructType:
    """User-defined struct type."""
    name: str
    fields: List["FieldDecl"] = field(default_factory=list)


@dataclass
class ArrayType:
    """Fixed-size array type."""
    base_type: Union[BitVectorType, BoolType, StructType, "ArrayType"]
    size: int


# Convenience union
Type = Union[BitVectorType, BoolType, StructType, ArrayType]


# ---------------------------------------------------------------------------
# Expressions
# ---------------------------------------------------------------------------

@dataclass
class IdentifierExpr:
    """Variable or parameter reference."""
    name: str
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class IntLiteral:
    """Decimal 整数字面量."""
    value: int


@dataclass
class BinLiteral:
    """Binary / Verilog-style literal (e.g. 0b1010, 4'd10, 8'hFF)."""
    value: int
    width: int
    radix: str = 'd'  # 'b', 'd', or 'h'


@dataclass
class HexLiteral:
    """Hexadecimal literal (e.g. 0xFF)."""
    value: int
    width: Optional[int] = None


@dataclass
class BinaryOpExpr:
    """Binary operation expression (e.g. a + b)."""
    op: str
    left: "Expr"
    right: "Expr"


@dataclass
class UnaryOpExpr:
    """Unary operation expression (e.g. ~a, !a)."""
    op: str
    operand: "Expr"


@dataclass
class FieldAccessExpr:
    """Struct field access (e.g. hdr.field)."""
    base: "Expr"
    field: str
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class BitSliceExpr:
    """Bit-slice of an expression (e.g. data[7:0])."""
    base: "Expr"
    hi_bit: int
    lo_bit: int
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class BitIndexExpr:
    """Single-bit index (e.g. data[3])."""
    base: "Expr"
    index: "Expr"


@dataclass
class FieldIndexExpr:
    """Field index (e.g. aging{idx}, vlanId{i})."""
    base: "Expr"
    index: "Expr"


@dataclass
class CompositeFieldExpr:
    """Composite field reference."""
    base: "Expr"
    fields: List[str] = field(default_factory=list)


@dataclass
class ConcatExpr:
    """Bit 拼接 expression."""
    parts: List["Expr"] = field(default_factory=list)
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class FieldInitItem:
    """Single field initialization in a designated initializer: .field = expr"""
    field: str
    expr: "Expr"


@dataclass
class DesignatedInitExpr:
    """Designated field initializer: { .field1 = expr1, .field2 = expr2, ... }"""
    items: List[FieldInitItem] = field(default_factory=list)


@dataclass
class FunctionCallExpr:
    """Function call expression."""
    name: str
    args: List["Expr"] = field(default_factory=list)
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class MaxMinExpr:
    """max() / min() built-in expression."""
    func: str  #  "max" or "min"
    args: List["Expr"] = field(default_factory=list)


@dataclass
class RangeExpr:
    """Range expression (e.g. 0..7)."""
    start: "Expr"
    end: "Expr"


@dataclass
class CompoundExpr:
    """Compound expression grouping."""
    exprs: List["Expr"] = field(default_factory=list)


Expr = Union[
    IdentifierExpr, IntLiteral, BinLiteral, HexLiteral,
    BinaryOpExpr, UnaryOpExpr, FieldAccessExpr, BitSliceExpr,
    BitIndexExpr, FieldIndexExpr, CompositeFieldExpr,
    ConcatExpr, FunctionCallExpr, MaxMinExpr, RangeExpr, CompoundExpr,
]


# ---------------------------------------------------------------------------
# Statements
# ---------------------------------------------------------------------------

@dataclass
class CompoundStmt:
    """Block statement: { stmt1; stmt2; ... }."""
    stmts: List["Stmt"] = field(default_factory=list)


@dataclass
class WhileStmt:
    """while (cond) body."""
    cond: Expr
    body: "Stmt"


@dataclass
class ForStmt:
    """for (init; cond; incr) body."""
    init: Optional["Stmt"] = None
    cond: Optional[Expr] = None
    incr: Optional["Stmt"] = None
    body: Optional["Stmt"] = None


@dataclass
class IfStmt:
    """if (cond) then_stmt [else else_stmt]."""
    cond: Expr
    then_stmt: "Stmt"
    else_stmt: Optional["Stmt"] = None


@dataclass
class SwitchStmt:
    """switch (expr) { cases... }."""
    expr: Expr
    cases: List["CaseStmt"] = field(default_factory=list)


@dataclass
class CaseStmt:
    """case value: stmt  /  default: stmt."""
    value: Optional[Expr] = None  #  None means default
    stmt: Optional["Stmt"] = None


@dataclass
class AssignStmt:
    """Simple assignment: lhs = rhs."""
    lhs: Expr
    rhs: Expr
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class CompoundAssignStmt:
    """Compound assignment: lhs op= rhs (e.g. +=, &=, |=)."""
    op: str
    lhs: Expr
    rhs: Expr
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class IncDecStmt:
    """Increment / decrement: ++var, --var, var++, var--."""
    op: str      #  "++" or "--"
    operand: Expr
    prefix: bool = True
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class TableReadStmt:
    """Table read statement (e.g. DsMac = DsMac Table[idx])."""
    table_name: str       #  表名 (如 "DsMac")
    index: Expr           #  索引表达式 (如 giHashIdx)
    target_var: str       #  赋值目标变量名，伪C语法左侧的变量名
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class TableWriteStmt:
    """Table write statement."""
    table_name: str
    index: Expr
    value: Expr
    raw_text: str = ""  # original source text for comment output
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class ExprStmt:
    """Expression used as a statement."""
    expr: Expr


@dataclass
class VarDeclStmt:
    """变量声明 statement."""
    name: str
    var_type: Optional[Type] = None
    init: Optional[Expr] = None
    # Bit-slice range for declarations like x[31:0] = expr
    hi_bit: Optional[int] = None
    lo_bit: Optional[int] = None
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class DelayStmt:
    """Delay statement (simulation)."""
    cycles: Expr
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class EnqueueStmt:
    """Enqueue packet statement."""
    expr: Expr
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class ReplaceStmt:
    """Replace packet bytes: Replace X[from_byte] to X[to_byte] using source."""
    target: Expr           #  目标数组 (如 IdentifierExpr("PacketByte"))
    from_byte: Expr        #  起始字节位置
    to_byte: Expr          #  结束字节位置
    source: Expr           #  替换用的值
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class InsertStmt:
    """Insert bytes into packet: Insert value after X[pos]."""
    value: Expr            #  要插入的值
    target: Expr           #  目标数组
    position: Expr         #  在哪个字节后插入
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class RemoveStmt:
    """Remove packet bytes: remove X[from_byte] ... X[to_byte]."""
    target: Expr           #  目标数组
    from_byte: Expr        #  起始字节
    to_byte: Expr          #  结束字节
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class SendStmt:
    """Send packet statement."""
    expr: Expr
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class ReturnStmt:
    """Return statement."""
    expr: Optional[Expr] = None


@dataclass
class BreakStmt:
    """Break statement."""
    pass


@dataclass
class UnsupportedStmt:
    """A pseudo-C statement that cannot be translated but is preserved as a TODO comment.

    These are degradable statements (unknown syntax, unimplemented primitives, etc.)
    that do not prevent the rest of the AST from being parsed.
    """
    original_text: str            # 原始伪 C 文本（单行或多行）
    reason: str = ""              # 为什么不支持（简短人类可读描述）
    category: str = "unknown_statement"  # 分类标签
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""
    # Optional: if the statement was partially parsed
    partial_ast: Optional[Any] = None


Stmt = Union[
    CompoundStmt, WhileStmt, ForStmt, IfStmt, SwitchStmt, CaseStmt,
    AssignStmt, CompoundAssignStmt, IncDecStmt,
    TableReadStmt, TableWriteStmt, ExprStmt, VarDeclStmt,
    DelayStmt, EnqueueStmt, ReplaceStmt, InsertStmt, RemoveStmt,
    SendStmt, ReturnStmt, BreakStmt, UnsupportedStmt,
]


# ---------------------------------------------------------------------------
# Top-level declarations
# ---------------------------------------------------------------------------

@dataclass
class FieldDecl:
    """A field declaration within a struct, memory table, or register."""
    name: str
    field_type: Optional[Type] = None
    width: Optional[int] = None
    offset: int = 0                       #  Word 内偏移 (tinyReg.txt Offset 列)
    hi_bit: int = 0                       #  高位
    lo_bit: int = 0                       #  低位
    description: str = ""                 #  字段描述
    read_trigger: bool = False            #  (MemReg) 读触发
    write_trigger: bool = False           #  (MemReg) 写触发
    read_only: bool = False               #  (Register) 只读
    read_indicate: bool = False           #  (Register) 读指示
    write_indicate: bool = False          #  (Register) 写指示
    write_one_indicate: bool = False      #  (Register) 写1指示
    default_value: Optional[str] = None   #  (Register) 默认值，如 "4'b0"
    src_line: int = 0                     #  源文件行号
    src_col: int = 0                      #  源文件列号（字段名起始列）
    src_file: str = ""                    #  源文件名


@dataclass
class GlobalVarDecl:
    """Global variable declaration."""
    name: str
    var_type: Optional[Type] = None
    init: Optional[Expr] = None
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class StructDef:
    """Struct type definition."""
    name: str
    fields: List[FieldDecl] = field(default_factory=list)
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class EnumMember:
    """A single member of an enum definition."""
    name: str
    value: Optional["Expr"] = None  #  None means auto-increment
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class EnumDecl:
    """Enum type definition."""
    name: str
    members: List[EnumMember] = field(default_factory=list)
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class ParamDecl:
    """Function / process parameter declaration."""
    name: str
    param_type: Optional[Type] = None
    direction: str = "in"  #  "in", "out", "inout"


@dataclass
class ProcessDef:
    """Process (thread-like entity) definition."""
    name: str
    params: List[ParamDecl] = field(default_factory=list)
    body: Optional[CompoundStmt] = None
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class FunctionDef:
    """Function definition."""
    name: str
    params: List[ParamDecl] = field(default_factory=list)
    return_type: Optional[Type] = None
    body: Optional[CompoundStmt] = None
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class TypedefDecl:
    """Typedef declaration (alias, struct, or enum)."""
    kind: str = "alias"  #  "alias" | "struct" | "enum"
    name: str = ""                         # typedef 名（别名/类型名）
    target_type: Optional[Type] = None     # 基础别名: 目标类型
    raw_type: str = ""                     # 基础别名: 原始类型字符串
    tag: str = ""                          # struct/enum: tag 名（可选）
    fields: List[FieldDecl] = field(default_factory=list)   # typedef struct: 字段
    members: List["EnumMember"] = field(default_factory=list)  # typedef enum: 成员
    lineno: int = 0
    col_offset: int = 0
    source_file: str = ""


@dataclass
class PseudoCModel:
    """Top-level pseudo-C model declaration."""
    name: str
    processes: List[ProcessDef] = field(default_factory=list)
    functions: List[FunctionDef] = field(default_factory=list)
    globals: List[GlobalVarDecl] = field(default_factory=list)
    structs: List[StructDef] = field(default_factory=list)
    enums: List[EnumDecl] = field(default_factory=list)
    typedefs: List["TypedefDecl"] = field(default_factory=list)


@dataclass
class MemTableDecl:
    """Memory table declaration (from tinyReg.txt)."""
    name: str
    full_name: str
    num_entries: int
    words: int
    addr_bits: int
    decode_pattern: str
    description: str
    fields: List[FieldDecl] = field(default_factory=list)
    src_line: int = 0
    src_col: int = 0
    src_file: str = ""


@dataclass
class RegisterDecl:
    """Register declaration (from tinyReg.txt)."""
    name: str
    full_name: str
    words: int
    decode_pattern: str
    description: str
    fields: List[FieldDecl] = field(default_factory=list)
    src_line: int = 0
    src_col: int = 0
    src_file: str = ""


@dataclass
class RegMapDef:
    """Top-level register map definition, containing all tables and registers."""
    mem_tables: List[MemTableDecl] = field(default_factory=list)
    registers: List[RegisterDecl] = field(default_factory=list)


@dataclass
class TranslationUnit:
    """The root of the entire compilation – the complete program."""
    model: Optional[PseudoCModel] = None
    reg_map: Optional[RegMapDef] = None
    globals: List[GlobalVarDecl] = field(default_factory=list)
    structs: List[StructDef] = field(default_factory=list)
    enums: List[EnumDecl] = field(default_factory=list)
    typedefs: List[TypedefDecl] = field(default_factory=list)


@dataclass
class SourceUnit:
    """A single source file within a multi-file project."""
    path: str                                    # original file path
    basename: str                                # just the filename
    ast: TranslationUnit                         # per-file AST


@dataclass
class ProjectAST:
    """Multi-file project AST – aggregates all source units."""
    sources: List[SourceUnit] = field(default_factory=list)
    reg_map: Optional[RegMapDef] = None
    header_files: List[str] = field(default_factory=list)
