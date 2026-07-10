"""
compiler/parser/pseudoc_parser.py
Recursive-descent parser for the 8m pseudo-C DSL (8mSpec_0821.c).
Converts Token list → PseudoCModel AST.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple, Union

from compiler.lexer.pseudoc_lexer import Token, TokenType
from compiler.parser.ast_nodes import (
    # types
    BitVectorType, BoolType, StructType, ArrayType, Type,
    # expressions
    IdentifierExpr, IntLiteral, BinLiteral, HexLiteral,
    BinaryOpExpr, UnaryOpExpr, FieldAccessExpr, BitSliceExpr,
    BitIndexExpr, FieldIndexExpr, CompositeFieldExpr,
    ConcatExpr, FunctionCallExpr, MaxMinExpr, RangeExpr, CompoundExpr,
    FieldInitItem, DesignatedInitExpr,
    Expr,
    # statements
    CompoundStmt, WhileStmt, ForStmt, IfStmt, SwitchStmt, CaseStmt,
    AssignStmt, CompoundAssignStmt, IncDecStmt,
    TableReadStmt, TableWriteStmt, ExprStmt, VarDeclStmt,
    DelayStmt, EnqueueStmt, ReplaceStmt, InsertStmt, RemoveStmt,
    SendStmt, ReturnStmt, BreakStmt, UnsupportedStmt,
    Stmt,
    # top-level
    GlobalVarDecl, StructDef, FieldDecl, ParamDecl,
    ProcessDef, FunctionDef, PseudoCModel,
    EnumDecl, EnumMember, TypedefDecl,
)


# ======================================================================
# ParseError
# ======================================================================

class ParseError(Exception):
    """Error raised during parsing, with source location."""

    def __init__(self, message: str, token: Optional[Token] = None) -> None:
        self.message = message
        self.token = token
        self.line = getattr(token, 'line', 0)
        self.column = getattr(token, 'column', 0)
        self.value = getattr(token, 'value', '')
        sf = getattr(token, 'source_file', '') or getattr(token, 'file', '')
        self.source_file = sf
        if token is not None:
            loc = f" at line {self.line}, column {self.column}"
            near = f" near {self.value!r}"
        else:
            loc = ""
            near = ""
        super().__init__(f"ParseError{loc}{near}: {message}")


# ======================================================================
# Operator precedence table (higher int = tighter binding)
# ======================================================================

_PRECEDENCE: Dict[TokenType, int] = {
    # level 2  – ternary
    TokenType.QUESTION: 2,
    # level 3  – logical or
    TokenType.LOGICAL_OR: 3,
    # level 4  – logical and
    TokenType.LOGICAL_AND: 4,
    # level 5  – bitwise or
    TokenType.BITWISE_OR: 5,
    # level 6  – bitwise xor
    TokenType.BITWISE_XOR: 6,
    # level 7  – bitwise and
    TokenType.BITWISE_AND: 7,
    # level 8  – equality
    TokenType.EQ: 8,
    TokenType.NE: 8,
    # level 9  – comparison
    TokenType.LT: 9,
    TokenType.GT: 9,
    TokenType.LE: 9,
    TokenType.GE: 9,
    # level 10 – shift
    TokenType.SHIFT_LEFT: 10,
    TokenType.SHIFT_RIGHT: 10,
    # level 11 – additive
    TokenType.PLUS: 11,
    TokenType.MINUS: 11,
    # level 12 – multiplicative
    TokenType.STAR: 12,
    TokenType.SLASH: 12,
    TokenType.MOD: 12,
}

# Tokens that can appear as prefix unary operators
_UNARY_PREFIX: Dict[TokenType, str] = {
    TokenType.LOGICAL_NOT: "!",
    TokenType.RANGE: "~",          #  also used as bitwise-not
    TokenType.MINUS: "-",
    TokenType.PLUS: "+",
}

# Compound-assign token → stripped operator string
_COMPOUND_ASSIGN_OPS: Dict[TokenType, str] = {
    TokenType.ADD_ASSIGN: "+=",
    TokenType.SUB_ASSIGN: "-=",
    TokenType.AND_ASSIGN: "&=",
    TokenType.OR_ASSIGN: "|=",
}


# ======================================================================
# PseudoCParser
# ======================================================================

class PseudoCParser:
    """
    Recursive-descent parser for the 8m pseudo-C DSL.

    Usage:
        parser = PseudoCParser(tokens, syntax_features={"bit_concat": True})
        model = parser.parse()   # → PseudoCModel
    """

    def __init__(self, tokens: List[Token], syntax_features: Optional[Dict[str, bool]] = None,
                 source_file: str = "") -> None:
        self.tokens: List[Token] = tokens
        self.pos: int = 0
        self._in_switch: bool = False  #  context flag for case labels
        self.syntax_features: Dict[str, bool] = syntax_features or {}
        # Track whether bit_concat-related syntax was used (for warning when not enabled)
        self._bit_concat_used: bool = False
        self._warnings: List[str] = []
        self.source_file: str = source_file  # Source file name for AST location tracking

    # ==================================================================
    # Token helpers
    # ==================================================================

    def _peek(self) -> Token:
        """Return current token without consuming."""
        return self.tokens[self.pos]

    def _peek_type(self) -> TokenType:
        return self._peek().type

    def _advance(self) -> Token:
        """Consume and return current token."""
        t = self.tokens[self.pos]
        self.pos += 1
        return t

    def _check(self, ttype: TokenType) -> bool:
        """True if current token matches ttype."""
        return not self._eof() and self._peek_type() == ttype

    def _match(self, ttype: TokenType) -> bool:
        """If current matches ttype, consume and return True."""
        if self._check(ttype):
            self._advance()
            return True
        return False

    def _expect(self, ttype: TokenType) -> Token:
        """Consume token of ttype or raise ParseError."""
        if self._check(ttype):
            return self._advance()
        # lenient: treat NEWLINE / RBRACE / EOF / start-of-next-stmt as implicit semicolon
        if ttype == TokenType.SEMICOLON:
            if (self._check(TokenType.NEWLINE) or
                self._check(TokenType.RBRACE) or
                self._eof() or
                self._peek_type() in (TokenType.IDENTIFIER, TokenType.IF,
                    TokenType.WHILE, TokenType.FOR, TokenType.SWITCH,
                    TokenType.CASE, TokenType.DEFAULT, TokenType.RETURN,
                    TokenType.BREAK, TokenType.DELAY, TokenType.REPLACE,
                    TokenType.INSERT, TokenType.REMOVE, TokenType.SEND,
                    TokenType.ENQUEUE, TokenType.UPDATE, TokenType.PROCESS,
                    TokenType.VOID, TokenType.UINT_TYPE, TokenType.STRUCT,
                    TokenType.LBRACE, TokenType.INC, TokenType.DEC)):
                return Token(ttype, ";", self._peek().line, self._peek().column)
        actual = self._peek()
        raise ParseError(
            f"Expected {ttype.name}, got {actual.type.name}",
            actual,
        )

    def _eof(self) -> bool:
        return self.pos >= len(self.tokens) or self._peek_type() == TokenType.EOF

    def _skip_newlines(self) -> None:
        """Skip over NEWLINE tokens (used between statements)."""
        while self._check(TokenType.NEWLINE):
            self._advance()

    # ==================================================================
    # parse() – top-level entry
    # ==================================================================

    def parse(self) -> PseudoCModel:
        """
        Parse the token stream into a PseudoCModel.

        grammar:
            translation_unit → (global_decl | struct_def | process_def | function_def)*
        """
        processes: List[ProcessDef] = []
        functions: List[FunctionDef] = []
        globals: List[GlobalVarDecl] = []
        structs: List[StructDef] = []
        enums: List[EnumDecl] = []
        typedefs: List[TypedefDecl] = []

        while not self._eof():
            self._skip_newlines()
            if self._eof():
                break

            tt = self._peek_type()

            if tt == TokenType.UINT_TYPE or tt == TokenType.BOOL:
                # global variable declaration
                g = self._parse_global_var()
                if g is not None:
                    globals.append(g)
            elif tt == TokenType.STRUCT:
                structs.append(self._parse_struct())
            elif tt == TokenType.ENUM:
                enums.append(self._parse_enum())
            elif tt == TokenType.TYPEDEF:
                typedefs.append(self._parse_typedef())
            elif tt == TokenType.PROCESS:
                processes.append(self._parse_process())
            elif tt == TokenType.VOID or tt == TokenType.IDENTIFIER:
                # Could be: function, global var with typedef type, or process
                if tt == TokenType.IDENTIFIER:
                    # Peek: if IDENTIFIER IDENTIFIER [;=] → global var with typedef type
                    pk1 = self._peek_type_at(1)
                    if pk1 == TokenType.IDENTIFIER:
                        pk2 = self._peek_type_at(2)
                        if pk2 in (TokenType.SEMICOLON, TokenType.ASSIGN):
                            g = self._parse_global_var()
                            if g is not None:
                                globals.append(g)
                            continue
                # Otherwise try function
                if self._try_parse_function():
                    functions.append(self._parse_function())
                else:
                    raise ParseError("Unexpected token at top level", self._peek())
            else:
                raise ParseError(
                    f"Unexpected token at top level: {tt.name}",
                    self._peek(),
                )

        # Emit warnings for bit_concat syntax usage without .ext
        if self._bit_concat_used and not self.syntax_features.get("bit_concat", False):
            self._warnings.append(
                "bit_concat syntax is used (N'b/N'h literals, bit-slice concat, "
                "or LHS bit-slice assignment) but 'bit_concat' is not enabled by .ext. "
                "Create source/bit_concat.ext to enable this feature."
            )

        return PseudoCModel(
            name="8mSpec",
            processes=processes,
            functions=functions,
            globals=globals,
            structs=structs,
            enums=enums,
            typedefs=typedefs,
        )

    def _try_parse_function(self) -> bool:
        """Peek ahead: is this a function definition (void name (...)? """
        saved = self.pos
        try:
            if self._check(TokenType.VOID):
                self._advance()
            elif self._check(TokenType.IDENTIFIER):
                self._advance()
            else:
                return False
            # expect a function name (IDENTIFIER)
            if self._check(TokenType.IDENTIFIER):
                self._advance()
            else:
                return False
            # expect '('
            if self._check(TokenType.LPAREN):
                return True
            return False
        finally:
            self.pos = saved

    # ==================================================================
    # Global variable
    # ==================================================================

    def _parse_global_var(self) -> Optional[GlobalVarDecl]:
        """
        uint8  PacketByte[];
        uint16 piSrcPort[2:0] = channelId[2:0];
        """
        # type
        var_type = self._parse_type()
        name_tok = self._expect(TokenType.IDENTIFIER)

        init: Optional[Expr] = None

        if self._match(TokenType.LBRACKET):
            if self._match(TokenType.RBRACKET):
                # PacketByte[]
                pass
            else:
                # piSrcPort[2:0]
                _hi = self.parse_expression()
                self._expect(TokenType.COLON)
                _lo = self.parse_expression()
                self._expect(TokenType.RBRACKET)
                if self._match(TokenType.ASSIGN):
                    init = self.parse_expression()
        elif self._match(TokenType.ASSIGN):
            init = self.parse_expression()

        self._expect(TokenType.SEMICOLON)
        return GlobalVarDecl(name=name_tok.value, var_type=var_type, init=init,
                              lineno=name_tok.line, col_offset=name_tok.column, source_file=self.source_file)

    # ==================================================================
    # Type parsing
    # ==================================================================

    def _parse_type(self) -> Optional[Type]:
        """Parse a type: uintN, bool, or struct name."""
        tt = self._peek_type()
        if tt == TokenType.UINT_TYPE:
            tok = self._advance()
            width = int(tok.value[4:])  #  "uint8" → 8
            return BitVectorType(width=width)
        elif tt == TokenType.BOOL:
            self._advance()
            return BoolType()
        elif tt == TokenType.IDENTIFIER:
            # Could be a struct type name — consume and return StructType
            name = self._advance().value
            return StructType(name=name)
        return None

    @staticmethod
    def _type_to_str(t: Optional[Type]) -> str:
        """Convert a Type AST node back to its source string."""
        if t is None:
            return ""
        if isinstance(t, BitVectorType):
            return f"uint{t.width}"
        if isinstance(t, BoolType):
            return "bool"
        if isinstance(t, StructType):
            return t.name
        return ""

    # ==================================================================
    # Struct
    # ==================================================================

    def _parse_struct(self) -> StructDef:
        """struct Name { field; ... }"""
        self._expect(TokenType.STRUCT)
        name_tok = self._expect(TokenType.IDENTIFIER)
        self._expect(TokenType.LBRACE)
        self._skip_newlines()

        fields: List[FieldDecl] = []
        while not self._check(TokenType.RBRACE) and not self._eof():
            self._skip_newlines()
            if self._check(TokenType.RBRACE):
                break
            ftype = self._parse_type()
            fname_tok = self._expect(TokenType.IDENTIFIER)
            self._expect(TokenType.SEMICOLON)
            fields.append(FieldDecl(
                name=fname_tok.value,
                field_type=ftype,
            ))
            self._skip_newlines()

        self._expect(TokenType.RBRACE)
        # Optional trailing semicolon (standard C style, tolerated)
        if self._check(TokenType.SEMICOLON):
            self._advance()
        return StructDef(name=name_tok.value, fields=fields,
                         lineno=name_tok.line, col_offset=name_tok.column, source_file=self.source_file)

    def _parse_enum(self) -> EnumDecl:
        """enum Name { MEMBER [= expr], ... }  — with optional trailing comma/semicolon."""
        enum_tok = self._expect(TokenType.ENUM)
        name_tok = self._expect(TokenType.IDENTIFIER)
        self._expect(TokenType.LBRACE)
        self._skip_newlines()

        members: List[EnumMember] = []
        while not self._check(TokenType.RBRACE) and not self._eof():
            self._skip_newlines()
            if self._check(TokenType.RBRACE):
                break
            mem_tok = self._expect(TokenType.IDENTIFIER)
            mem_value: Optional[Expr] = None
            if self._check(TokenType.ASSIGN):
                self._advance()
                mem_value = self.parse_expression()
            members.append(EnumMember(
                name=mem_tok.value,
                value=mem_value,
                lineno=mem_tok.line, col_offset=mem_tok.column,
                source_file=self.source_file,
            ))
            # Optional comma
            if self._check(TokenType.COMMA):
                self._advance()
            self._skip_newlines()

        self._expect(TokenType.RBRACE)
        # Optional trailing semicolon
        if self._check(TokenType.SEMICOLON):
            self._advance()
        return EnumDecl(name=name_tok.value, members=members,
                        lineno=enum_tok.line, col_offset=enum_tok.column,
                        source_file=self.source_file)

    def _parse_typedef(self) -> TypedefDecl:
        """typedef (type | struct | enum) ... name ;

        Forms:
            typedef <type> <name> ;
            typedef struct [tag] { fields } <name> ;
            typedef enum [tag] { members } <name> ;
        """
        td_tok = self._expect(TokenType.TYPEDEF)

        # ── typedef struct ──
        if self._check(TokenType.STRUCT):
            self._advance()
            tag = ""
            if self._check(TokenType.IDENTIFIER):
                # Peek: if next is '{', it's a tag; if next is IDENTIFIER and then ';', it's a simple alias
                if self._peek_type_at(1) == TokenType.LBRACE:
                    tag_tok = self._advance()
                    tag = tag_tok.value
            self._expect(TokenType.LBRACE)
            self._skip_newlines()
            fields: List[FieldDecl] = []
            while not self._check(TokenType.RBRACE) and not self._eof():
                self._skip_newlines()
                if self._check(TokenType.RBRACE):
                    break
                ftype = self._parse_type()
                fname_tok = self._expect(TokenType.IDENTIFIER)
                self._expect(TokenType.SEMICOLON)
                fields.append(FieldDecl(name=fname_tok.value, field_type=ftype))
                self._skip_newlines()
            self._expect(TokenType.RBRACE)
            name_tok = self._expect(TokenType.IDENTIFIER)
            if self._check(TokenType.SEMICOLON):
                self._advance()
            return TypedefDecl(kind="struct", name=name_tok.value, tag=tag,
                               fields=fields,
                               lineno=td_tok.line, col_offset=td_tok.column,
                               source_file=self.source_file)

        # ── typedef enum ──
        if self._check(TokenType.ENUM):
            self._advance()
            tag = ""
            if self._check(TokenType.IDENTIFIER):
                if self._peek_type_at(1) == TokenType.LBRACE:
                    tag_tok = self._advance()
                    tag = tag_tok.value
            self._expect(TokenType.LBRACE)
            self._skip_newlines()
            members: List[EnumMember] = []
            while not self._check(TokenType.RBRACE) and not self._eof():
                self._skip_newlines()
                if self._check(TokenType.RBRACE):
                    break
                mem_tok = self._expect(TokenType.IDENTIFIER)
                mem_value: Optional[Expr] = None
                if self._check(TokenType.ASSIGN):
                    self._advance()
                    mem_value = self.parse_expression()
                members.append(EnumMember(
                    name=mem_tok.value, value=mem_value,
                    lineno=mem_tok.line, col_offset=mem_tok.column,
                    source_file=self.source_file,
                ))
                if self._check(TokenType.COMMA):
                    self._advance()
                self._skip_newlines()
            self._expect(TokenType.RBRACE)
            name_tok = self._expect(TokenType.IDENTIFIER)
            if self._check(TokenType.SEMICOLON):
                self._advance()
            return TypedefDecl(kind="enum", name=name_tok.value, tag=tag,
                               members=members,
                               lineno=td_tok.line, col_offset=td_tok.column,
                               source_file=self.source_file)

        # ── typedef <type> <name> ──
        # Parse type (can be uint32_t, uint32, bool, or a previously-defined typedef name)
        raw_type = ""
        target_type: Optional[Type] = None
        if self._check(TokenType.UINT_TYPE) or self._check(TokenType.BOOL):
            target_type = self._parse_type()
            raw_type = self._type_to_str(target_type)
        elif self._check(TokenType.IDENTIFIER):
            # Could be a C type like uint32_t, or a previously-defined typedef
            type_tok = self._advance()
            raw_type = type_tok.value
        else:
            raise ParseError("typedef 缺少类型名", self._peek())
        name_tok = self._expect(TokenType.IDENTIFIER)
        if self._check(TokenType.SEMICOLON):
            self._advance()
        return TypedefDecl(kind="alias", name=name_tok.value,
                           target_type=target_type, raw_type=raw_type,
                           lineno=td_tok.line, col_offset=td_tok.column,
                           source_file=self.source_file)
    # Process
    # ==================================================================

    def _parse_process(self) -> ProcessDef:
        """process name() { body }"""
        self._expect(TokenType.PROCESS)
        name_tok = self._expect(TokenType.IDENTIFIER)
        self._expect(TokenType.LPAREN)
        self._expect(TokenType.RPAREN)
        body: Optional[CompoundStmt] = None
        self._skip_newlines()
        if self._check(TokenType.LBRACE):
            body = self._parse_compound_stmt()
        return ProcessDef(name=name_tok.value, body=body,
                           lineno=name_tok.line, col_offset=name_tok.column, source_file=self.source_file)

    # ==================================================================
    # Function
    # ==================================================================

    def _parse_function(self) -> FunctionDef:
        """void name(params) { body }   or   void name() { body }"""
        # return type
        ret_type: Optional[Type] = None
        if self._check(TokenType.VOID):
            self._advance()
        else:
            ret_type = self._parse_type()

        name_tok = self._expect(TokenType.IDENTIFIER)
        self._expect(TokenType.LPAREN)

        # params (comma-separated identifiers)
        params: List[ParamDecl] = []
        if not self._check(TokenType.RPAREN):
            while True:
                pname = self._expect(TokenType.IDENTIFIER)
                params.append(ParamDecl(name=pname.value))
                if not self._match(TokenType.COMMA):
                    break
        self._expect(TokenType.RPAREN)

        body: Optional[CompoundStmt] = None
        self._skip_newlines()
        if self._check(TokenType.LBRACE):
            body = self._parse_compound_stmt()

        return FunctionDef(
            name=name_tok.value,
            params=params,
            return_type=ret_type,
            body=body,
            lineno=name_tok.line, col_offset=name_tok.column, source_file=self.source_file,
        )

    # ==================================================================
    # Compound statement
    # ==================================================================

    def _parse_compound_stmt(self) -> CompoundStmt:
        """{ stmt* }"""
        self._expect(TokenType.LBRACE)
        self._skip_newlines()
        stmts: List[Stmt] = []
        while not self._check(TokenType.RBRACE) and not self._eof():
            self._skip_newlines()
            if self._check(TokenType.RBRACE):
                break
            s = self._parse_statement()
            if s is not None:
                stmts.append(s)
            self._skip_newlines()
        self._expect(TokenType.RBRACE)
        return CompoundStmt(stmts=stmts)

    # ==================================================================
    # Statement dispatch
    # ==================================================================

    def _parse_statement(self) -> Optional[Stmt]:
        """Dispatch to the correct statement parser based on the first token."""
        self._skip_newlines()
        if self._eof():
            return None

        tt = self._peek_type()
        saved_pos = self.pos  # for rollback on unsupported stmt capture

        # -- block --
        if tt == TokenType.LBRACE:
            return self._parse_compound_stmt()

        # -- if / is --
        if tt == TokenType.IF:
            return self._parse_if()
        if tt == TokenType.IDENTIFIER and self._peek().value == "is":
            return self._parse_if(is_keyword=True)

        # -- while --
        if tt == TokenType.WHILE:
            return self._parse_while()

        # -- for --
        if tt == TokenType.FOR:
            return self._parse_for()

        # -- switch --
        if tt == TokenType.SWITCH:
            return self._parse_switch()

        # -- case / default (inside switch) --
        if tt == TokenType.CASE or tt == TokenType.DEFAULT:
            return self._parse_case()

        # -- return --
        if tt == TokenType.RETURN:
            self._advance()
            expr: Optional[Expr] = None
            if not self._check(TokenType.SEMICOLON):
                expr = self.parse_expression()
            self._expect(TokenType.SEMICOLON)
            return ReturnStmt(expr=expr)

        # -- break --
        if tt == TokenType.BREAK:
            self._advance()
            self._expect(TokenType.SEMICOLON)
            return BreakStmt()

        # -- empty statement --
        if tt == TokenType.SEMICOLON:
            self._advance()
            return None

        # -- hardware primitives (degradable) --
        if tt in (TokenType.DELAY, TokenType.ENQUEUE, TokenType.REPLACE,
                   TokenType.INSERT, TokenType.REMOVE, TokenType.SEND,
                   TokenType.UPDATE):
            try:
                return self._parse_hw_primitive()
            except ParseError as e:
                # Degrade to UnsupportedStmt — capture the raw statement text
                return self._capture_unsupported_statement(
                    reason=f"hardware primitive not modeled: {e.message}",
                    category="hardware_primitive",
                )

        # -- variable declaration / assignment / 表读取 / expression --
        if tt == TokenType.IDENTIFIER:
            try:
                return self._parse_ident_statement()
            except ParseError:
                # Degrade to UnsupportedStmt
                self.pos = saved_pos
                return self._capture_unsupported_statement(
                    reason="unknown pseudo-C statement",
                    category="unknown_statement",
                )

        # -- prefix inc/dec  e.g. ++x; --
        if tt in (TokenType.INC, TokenType.DEC):
            op_tok = self._advance()
            operand = self.parse_expression()
            self._expect(TokenType.SEMICOLON)
            return IncDecStmt(op=op_tok.value, operand=operand, prefix=True,
                              lineno=op_tok.line, col_offset=op_tok.column,
                              source_file=self.source_file)

        # -- expression statement (literal-starting, function call, etc.) --
        try:
            expr = self.parse_expression()
            self._expect(TokenType.SEMICOLON)
            return ExprStmt(expr=expr)
        except ParseError:
            self.pos = saved_pos
            return self._capture_unsupported_statement(
                reason="unknown pseudo-C statement",
                category="unknown_statement",
            )

    # ==================================================================
    # Unsupported statement capture
    # ==================================================================

    def _capture_unsupported_statement(
        self, reason: str = "", category: str = "unknown_statement",
        start_from: str = "",
    ) -> "UnsupportedStmt":
        """Capture the current line(s) as an UnsupportedStmt.

        Scans forward from current position to find a statement boundary
        (semicolon, closing brace, or EOF) and captures the raw token text.
        Does NOT consume tokens belonging to the next statement.

        If start_from is provided, it is prepended as the beginning of the
        captured text (used when the first token was already consumed).
        """
        start_tok = self._peek()
        line_no = start_tok.line if start_tok else 0
        col_no = start_tok.column if start_tok else 0

        # Collect raw text from tokens until statement boundary
        text_parts: List[str] = []
        if start_from:
            text_parts.append(start_from)
        brace_depth = 0
        paren_depth = 0
        consumed_count = 0
        max_scan = 200

        for _ in range(max_scan):
            if self._eof():
                break
            tok = self._peek()

            # Track nesting
            if tok.type == TokenType.LBRACE:
                brace_depth += 1
            elif tok.type == TokenType.RBRACE:
                brace_depth -= 1
                if brace_depth < 0:
                    break
            elif tok.type == TokenType.LPAREN:
                paren_depth += 1
            elif tok.type == TokenType.RPAREN:
                paren_depth -= 1
                if paren_depth < 0:
                    paren_depth = 0

            # Statement boundary
            if tok.type == TokenType.SEMICOLON and brace_depth <= 0 and paren_depth <= 0:
                text_parts.append(tok.value)
                self._advance()
                consumed_count += 1
                break
            elif tok.type == TokenType.RBRACE and brace_depth < 0:
                break
            elif tok.type in (TokenType.EOF,):
                break

            # Capture this token — add space before identifiers/keywords/literals
            val = tok.value
            if text_parts and val not in (';', ',', ')', ']', '}'):
                last = text_parts[-1]
                if last not in ('(', '[', '{', '.', ''):
                    text_parts.append(' ')
            text_parts.append(val)
            self._advance()
            consumed_count += 1

        if consumed_count == 0 and not self._eof() and not start_from:
            tok = self._advance()
            text_parts.append(tok.value)

        raw_text = ''.join(text_parts).strip()
        if not raw_text and start_tok:
            raw_text = start_tok.value

        return UnsupportedStmt(
            original_text=raw_text,
            reason=reason or "unknown pseudo-C statement",
            category=category,
            lineno=line_no,
            col_offset=col_no,
            source_file=self.source_file,
        )

    # ==================================================================
    # Identifier-started statement (var_decl, table_read, assignment, etc.)
    # ==================================================================

    def _parse_ident_statement(self) -> Stmt:
        """
        Dispatch an identifier-started statement.

        Patterns:
            IDENT [hi:lo] = expr ;       → VarDeclStmt
            IDENT = IDENT Table[expr] ;  → TableReadStmt
            IDENT = expr ;               → AssignStmt
            IDENT++ / IDENT-- ;          → IncDecStmt
            IDENT += expr ;              → CompoundAssignStmt
            IDENT (expr) ;               → ExprStmt (function call)
            other                        → ExprStmt
        """
        saved_pos = self.pos

        # -- 尝试变量声明模式: IDENT [ expr : expr ] = expr ; --
        if (self._check(TokenType.IDENTIFIER) and
                self._peek_type_at(1) == TokenType.LBRACKET):
            # Peek ahead to see if RHS is { .field = ... } (designated init)
            # If so, parse as AssignStmt instead of VarDeclStmt
            id_tok = self._advance()  # name
            self._advance()           # [
            self.pos = saved_pos
            try:
                result = self._parse_var_decl()
                # If the initializer is a DesignatedInitExpr, treat as AssignStmt
                if isinstance(result, VarDeclStmt) and isinstance(result.init, DesignatedInitExpr):
                    # Need hi/lo from the original parse — re-parse to get them
                    self.pos = saved_pos
                    name_tok = self._expect(TokenType.IDENTIFIER)
                    self._expect(TokenType.LBRACKET)
                    hi_expr = self.parse_expression()
                    self._expect(TokenType.COLON)
                    lo_expr = self.parse_expression()
                    self._expect(TokenType.RBRACKET)
                    self._expect(TokenType.ASSIGN)
                    rhs = self.parse_expression()  # DesignatedInitExpr
                    self._expect(TokenType.SEMICOLON)
                    # Extract constant hi/lo if possible
                    hi = hi_expr.value if isinstance(hi_expr, IntLiteral) else 0
                    lo = lo_expr.value if isinstance(lo_expr, IntLiteral) else 0
                    lhs = BitSliceExpr(
                        base=IdentifierExpr(name=name_tok.value, lineno=name_tok.line, col_offset=name_tok.column, source_file=self.source_file),
                        hi_bit=hi,
                        lo_bit=lo,
                        lineno=name_tok.line, col_offset=name_tok.column, source_file=self.source_file,
                    )
                    return AssignStmt(lhs=lhs, rhs=rhs, lineno=name_tok.line, col_offset=name_tok.column, source_file=self.source_file)
                return result
            except ParseError:
                self.pos = saved_pos

        # -- 解析左值表达式 --
        lhs = self.parse_expression()

        # -- 之后检查表读取模式: = IDENT Table[expr] --
        if (isinstance(lhs, IdentifierExpr) and
                self._check(TokenType.ASSIGN) and
                self._peek_type_at(1) == TokenType.IDENTIFIER):
            # peek further for Table keyword
            peek2 = self._peek_type_at(2)
            if peek2 == TokenType.TABLE:
                return self._parse_table_read(lhs.name)

        # -- Assignment --
        if self._check(TokenType.ASSIGN):
            self._advance()
            # Track bit_concat: LHS bit-slice assignment
            if isinstance(lhs, BitSliceExpr) and not self.syntax_features.get("bit_concat", False):
                self._bit_concat_used = True
            rhs = self.parse_expression()
            self._expect(TokenType.SEMICOLON)
            return AssignStmt(lhs=lhs, rhs=rhs,
                              lineno=getattr(lhs, 'lineno', 0) or self._peek().line,
                              col_offset=getattr(lhs, 'col_offset', 0) or self._peek().column,
                              source_file=self.source_file)

        # -- Compound assignment --
        for ctt, op_str in _COMPOUND_ASSIGN_OPS.items():
            if self._check(ctt):
                self._advance()
                rhs = self.parse_expression()
                self._expect(TokenType.SEMICOLON)
                return CompoundAssignStmt(op=op_str, lhs=lhs, rhs=rhs,
                                          lineno=self._peek().line, col_offset=self._peek().column,
                                          source_file=self.source_file)

        # -- 后缀自增/自减 --
        if self._check(TokenType.INC) or self._check(TokenType.DEC):
            op_tok = self._advance()
            self._expect(TokenType.SEMICOLON)
            return IncDecStmt(op=op_tok.value, operand=lhs, prefix=False)

        # ── Detect unknown multi-identifier statement ──
        # If the next token is another IDENTIFIER (not =, not an operator, not ;),
        # this is an unknown statement like "foo_unknown_statement abc def;".
        # Capture the entire line as UnsupportedStmt instead of splitting.
        if isinstance(lhs, IdentifierExpr) and self._peek_type() == TokenType.IDENTIFIER:
            # Capture from the first identifier to the semicolon
            return self._capture_unsupported_statement(
                reason="unknown pseudo-C statement",
                category="unknown_pseudoc_statement",
                start_from=lhs.name,
            )

        # -- 表达式语句 --
        self._expect(TokenType.SEMICOLON)
        return ExprStmt(expr=lhs)

    def _peek_type_at(self, offset: int) -> TokenType:
        """Peek token type at pos + offset (skip NEWLINE)."""
        idx = self.pos + offset
        # simple version: just look ahead
        actual_offset = 0
        i = self.pos
        while actual_offset < offset and i < len(self.tokens):
            if self.tokens[i].type != TokenType.NEWLINE:
                actual_offset += 1
            i += 1
        if i < len(self.tokens):
            return self.tokens[i].type
        return TokenType.EOF

    # ==================================================================
    # 变量声明
    # ==================================================================

    def _parse_var_decl(self) -> VarDeclStmt:
        """IDENT [ hi : lo ] = init ;"""
        name_tok = self._expect(TokenType.IDENTIFIER)
        self._expect(TokenType.LBRACKET)
        _hi = self.parse_expression()
        self._expect(TokenType.COLON)
        _lo = self.parse_expression()
        self._expect(TokenType.RBRACKET)
        self._expect(TokenType.ASSIGN)
        init = self.parse_expression()
        self._expect(TokenType.SEMICOLON)
        hi_val = self._expr_to_int(_hi)
        lo_val = self._expr_to_int(_lo)
        return VarDeclStmt(name=name_tok.value, init=init,
                           hi_bit=hi_val, lo_bit=lo_val,
                           lineno=name_tok.line, col_offset=name_tok.column,
                           source_file=self.source_file)

    # ==================================================================
    # Table read / write
    # ==================================================================

    def _parse_table_read(self, target_var: str) -> TableReadStmt:
        """target_var = table_name Table[ index ] ;   or   Table{ index }"""
        self._expect(TokenType.ASSIGN)
        table_name_tok = self._expect(TokenType.IDENTIFIER)
        self._expect(TokenType.TABLE)
        # support both Table[expr] and Table{expr}
        if self._check(TokenType.LBRACKET):
            self._advance()
            index = self.parse_expression()
            self._expect(TokenType.RBRACKET)
        elif self._check(TokenType.LBRACE):
            self._advance()
            index = self.parse_expression()
            self._expect(TokenType.RBRACE)
        else:
            raise ParseError("Expected '[' or '{' after Table", self._peek())
        self._expect(TokenType.SEMICOLON)
        return TableReadStmt(
            table_name=table_name_tok.value,
            index=index,
            target_var=target_var,
            lineno=table_name_tok.line, col_offset=table_name_tok.column,
            source_file=self.source_file,
        )

    def _parse_table_write(self) -> Stmt:
        """update TableName using value at addr ;"""
        start_pos = self.pos
        update_tok = self._expect(TokenType.UPDATE)
        table_name_tok = self._expect(TokenType.IDENTIFIER)
        self._expect(TokenType.USING)
        value = self.parse_expression()
        self._expect(TokenType.AT)
        # address expression (possibly {a}.{b} composite)
        addr = self.parse_expression()
        self._expect(TokenType.SEMICOLON)
        end_pos = self.pos
        # Reconstruct raw source text from token values with spaces
        _NO_LEADING_SPACE = {";", ",", ".", ")", "]", "}"}
        _ADD_TRAILING_SPACE = {","}
        raw_parts: List[str] = []
        for i in range(start_pos, end_pos):
            t = self.tokens[i]
            if t.type in (TokenType.NEWLINE,):
                raw_parts.append(" ")
                continue
            val = t.value
            # Add leading space if needed
            if raw_parts and val not in _NO_LEADING_SPACE:
                last = raw_parts[-1]
                if last not in _NO_LEADING_SPACE and last != " ":
                    raw_parts.append(" ")
            raw_parts.append(val)
            if val in _ADD_TRAILING_SPACE:
                raw_parts.append(" ")
        raw_text = "".join(raw_parts).strip()
        return TableWriteStmt(
            table_name=table_name_tok.value,
            index=addr,
            value=value,
            raw_text=raw_text,
            lineno=table_name_tok.line, col_offset=table_name_tok.column,
            source_file=self.source_file,
        )

    # ==================================================================
    # If / While / For
    # ==================================================================

    def _parse_if(self, is_keyword: bool = False) -> IfStmt:
        """if (cond) stmt [else stmt]   or   is(cond) stmt"""
        if is_keyword:
            self._advance()  #  consume "is"
        else:
            self._expect(TokenType.IF)
        self._expect(TokenType.LPAREN)
        cond = self.parse_expression()
        self._expect(TokenType.RPAREN)
        then_stmt = self._parse_statement()
        else_stmt: Optional[Stmt] = None
        if self._check(TokenType.ELSE):
            self._advance()
            else_stmt = self._parse_statement()
        return IfStmt(cond=cond, then_stmt=then_stmt, else_stmt=else_stmt)

    def _parse_while(self) -> WhileStmt:
        """while (cond) body"""
        self._expect(TokenType.WHILE)
        self._expect(TokenType.LPAREN)
        cond = self.parse_expression()
        self._expect(TokenType.RPAREN)
        body = self._parse_statement()
        return WhileStmt(cond=cond, body=body)

    def _parse_for(self) -> ForStmt:
        """for (init; cond; incr) body"""
        self._expect(TokenType.FOR)
        self._expect(TokenType.LPAREN)
        init: Optional[Stmt] = None
        if not self._check(TokenType.SEMICOLON):
            init = self._parse_statement()
        else:
            self._advance()
        cond: Optional[Expr] = None
        if not self._check(TokenType.SEMICOLON):
            cond = self.parse_expression()
        self._expect(TokenType.SEMICOLON)
        incr: Optional[Stmt] = None
        if not self._check(TokenType.RPAREN):
            incr_expr = self.parse_expression()
            incr = ExprStmt(expr=incr_expr)
        self._expect(TokenType.RPAREN)
        body = self._parse_statement()
        return ForStmt(init=init, cond=cond, incr=incr, body=body)

    # ==================================================================
    # Switch / Case
    # ==================================================================

    def _parse_switch(self) -> SwitchStmt:
        """switch (expr) { case* }"""
        self._expect(TokenType.SWITCH)
        self._expect(TokenType.LPAREN)
        expr = self.parse_expression()
        self._expect(TokenType.RPAREN)
        self._expect(TokenType.LBRACE)
        self._skip_newlines()

        cases: List[CaseStmt] = []
        old_in_switch = self._in_switch
        self._in_switch = True
        try:
            while not self._check(TokenType.RBRACE) and not self._eof():
                self._skip_newlines()
                if self._check(TokenType.RBRACE):
                    break
                cs = self._parse_case()
                if cs is not None:
                    cases.append(cs)
                self._skip_newlines()
        finally:
            self._in_switch = old_in_switch

        self._expect(TokenType.RBRACE)
        return SwitchStmt(expr=expr, cases=cases)

    def _parse_case(self) -> Optional[CaseStmt]:
        """
        case expr : stmt
        case expr ~ expr : stmt  (range case)
        default : stmt
        expr : stmt              (switch body without 'case' keyword)
        """
        # -- case keyword --
        if self._match(TokenType.CASE):
            return self._parse_case_body()
        # -- default --
        if self._match(TokenType.DEFAULT):
            self._expect(TokenType.COLON)
            stmt = self._parse_statement()
            return CaseStmt(value=None, stmt=stmt)
        # -- bare expr: in switch body --
        if self._in_switch:
            tt = self._peek_type()
            if tt in (TokenType.INT_LITERAL, TokenType.HEX_LITERAL,
                       TokenType.BIN_LITERAL, TokenType.IDENTIFIER):
                return self._parse_case_body()
        return None

    def _parse_case_body(self) -> CaseStmt:
        """Parse value [~ value] : stmt"""
        value: Expr = self.parse_expression()
        # range case: value ~ value
        if self._check(TokenType.RANGE):
            self._advance()  #  ~
            end_val = self.parse_expression()
            value = RangeExpr(start=value, end=end_val)
        self._expect(TokenType.COLON)
        stmt = self._parse_statement()
        return CaseStmt(value=value, stmt=stmt)

    # ==================================================================
    # 硬件原语
    # ==================================================================

    def _parse_hw_primitive(self) -> Stmt:
        """Dispatch: Delay / Enqueue / Replace / Insert / Remove / Send / Update."""
        tt = self._peek_type()

        if tt == TokenType.DELAY:
            return self._parse_delay()
        elif tt == TokenType.REPLACE:
            return self._parse_replace()
        elif tt == TokenType.INSERT:
            return self._parse_insert()
        elif tt == TokenType.REMOVE:
            return self._parse_remove()
        elif tt == TokenType.SEND:
            return self._parse_send()
        elif tt == TokenType.ENQUEUE:
            return self._parse_enqueue()
        elif tt == TokenType.UPDATE:
            return self._parse_table_write()
        else:
            raise ParseError(f"Unknown hardware primitive: {tt.name}", self._peek())

    def _parse_delay(self) -> DelayStmt:
        """Delay(expr);"""
        delay_tok = self._expect(TokenType.DELAY)
        self._expect(TokenType.LPAREN)
        cycles = self.parse_expression()
        self._expect(TokenType.RPAREN)
        self._expect(TokenType.SEMICOLON)
        return DelayStmt(cycles=cycles,
                         lineno=delay_tok.line, col_offset=delay_tok.column,
                         source_file=self.source_file)

    def _parse_replace(self) -> ReplaceStmt:
        """Replace X[from] to X[to] using source;   or   Replace X[pos] using source;"""
        repl_tok = self._expect(TokenType.REPLACE)
        # parse full expression: target[from_byte] (or target for no-index)
        target_expr = self.parse_expression()
        from_byte: Expr = IntLiteral(value=0)
        base_target: Expr = target_expr
        if isinstance(target_expr, BitIndexExpr):
            from_byte = target_expr.index  #  index is now Expr, use directly
            base_target = target_expr.base

        to_byte: Expr = IntLiteral(value=0)
        if self._match(TokenType.TO):
            to_expr = self.parse_expression()
            if isinstance(to_expr, BitIndexExpr):
                to_byte = to_expr.index
        else:
            to_byte = from_byte

        self._expect(TokenType.USING)
        source = self.parse_expression()
        self._expect(TokenType.SEMICOLON)
        return ReplaceStmt(
            target=base_target,
            from_byte=from_byte,
            to_byte=to_byte,
            source=source,
            lineno=repl_tok.line, col_offset=repl_tok.column,
            source_file=self.source_file,
        )

    def _parse_insert(self) -> InsertStmt:
        """Insert value after X[pos];"""
        ins_tok = self._expect(TokenType.INSERT)
        value = self.parse_expression()
        self._expect(TokenType.AFTER)
        target_expr = self.parse_expression()
        position: Expr = IntLiteral(value=0)
        base_target: Expr = target_expr
        if isinstance(target_expr, BitIndexExpr):
            position = target_expr.index  #  index is now Expr
            base_target = target_expr.base
        self._expect(TokenType.SEMICOLON)
        return InsertStmt(value=value, target=base_target, position=position,
                          lineno=ins_tok.line, col_offset=ins_tok.column,
                          source_file=self.source_file)

    def _parse_remove(self) -> RemoveStmt:
        """remove X[from] ... X[to];"""
        rem_tok = self._expect(TokenType.REMOVE)
        target_expr = self.parse_expression()
        from_byte: Expr = IntLiteral(value=0)
        base_target: Expr = target_expr
        if isinstance(target_expr, BitIndexExpr):
            from_byte = target_expr.index
            base_target = target_expr.base
        self._expect(TokenType.ELLIPSIS)
        to_expr = self.parse_expression()
        to_byte: Expr = IntLiteral(value=0)
        if isinstance(to_expr, BitIndexExpr):
            to_byte = to_expr.index
        self._expect(TokenType.SEMICOLON)
        return RemoveStmt(target=base_target, from_byte=from_byte, to_byte=to_byte,
                          lineno=rem_tok.line, col_offset=rem_tok.column,
                          source_file=self.source_file)

    def _parse_send(self) -> SendStmt:
        """send ... { expr, ... };  — consume natural language, extract values."""
        send_tok = self._expect(TokenType.SEND)
        # skip natural-language words until '{' or ';'
        while not self._check(TokenType.LBRACE) and not self._check(TokenType.SEMICOLON) and not self._eof():
            self._advance()
        if self._check(TokenType.SEMICOLON):
            self._advance()
            return SendStmt(expr=IdentifierExpr(name="send"),
                            lineno=send_tok.line, col_offset=send_tok.column,
                            source_file=self.source_file)
        # let parse_expression() handle the { ... } concat
        _fields = self.parse_expression()
        self._expect(TokenType.SEMICOLON)
        return SendStmt(expr=_fields,
                        lineno=send_tok.line, col_offset=send_tok.column,
                        source_file=self.source_file)

    def _parse_enqueue(self) -> EnqueueStmt:
        """Enqueue ... ;  — consume natural language, extract target."""
        enq_tok = self._expect(TokenType.ENQUEUE)
        # skip natural-language words until ';'
        target_parts: List[str] = []
        while not self._check(TokenType.SEMICOLON) and not self._eof():
            t = self._advance()
            target_parts.append(t.value)
        self._expect(TokenType.SEMICOLON)
        target_name = " ".join(target_parts) if target_parts else "enqueue"
        return EnqueueStmt(expr=IdentifierExpr(name=target_name),
                           lineno=enq_tok.line, col_offset=enq_tok.column,
                           source_file=self.source_file)

    # ==================================================================
    # Expression parsing (优先级攀升)
    # ==================================================================

    def parse_expression(self, min_prec: int = 0) -> Expr:
        """
        Pratt / precedence-climbing expression parser.

        Args:
            min_prec: Minimum precedence to continue (0 = parse all).
        """
        left = self._parse_primary()

        while not self._eof():
            # skip newlines between expression tokens (multi-line expressions)
            while self._check(TokenType.NEWLINE):
                self._advance()

            tt = self._peek_type()

            # -- 检查后缀运算符 (. , [ , { , ( , ++ , -- ) --
            if tt in (TokenType.DOT, TokenType.LBRACKET, TokenType.LBRACE,
                       TokenType.LPAREN, TokenType.INC, TokenType.DEC):
                left = self._parse_postfix(left)
                continue

            # -- 检查三元运算符 ? : --
            if tt == TokenType.QUESTION:
                prec = _PRECEDENCE.get(tt, 0)
                if prec < min_prec:
                    break
                cond = left
                self._advance()  #  consume '?'
                true_expr = self.parse_expression(0)
                self._expect(TokenType.COLON)
                false_expr = self.parse_expression(prec)
                left = BinaryOpExpr(
                    op="?:",
                    left=cond,
                    right=BinaryOpExpr(op=":", left=true_expr, right=false_expr),
                )
                continue

            # -- 二元运算符 --
            prec = _PRECEDENCE.get(tt, -1)
            if prec < min_prec:
                break
            op_tok = self._advance()
            right = self.parse_expression(prec + 1)
            left = BinaryOpExpr(op=op_tok.value, left=left, right=right)

        return left

    # ==================================================================
    # Primary expression
    # ==================================================================

    def _parse_primary(self) -> Expr:
        """Parse a primary (leaf) expression."""
        tt = self._peek_type()

        # -- Max/Min内置函数（必须在通用标识符之前检查） --
        if tt == TokenType.IDENTIFIER and self._peek().value in ("Max", "Min"):
            func_name = self._advance().value
            self._expect(TokenType.LPAREN)
            args: List[Expr] = []
            while not self._check(TokenType.RPAREN):
                args.append(self.parse_expression())
                if not self._match(TokenType.COMMA):
                    break
            self._expect(TokenType.RPAREN)
            return MaxMinExpr(func=func_name.lower(), args=args)

        # -- identifier --
        if tt == TokenType.IDENTIFIER:
            tok = self._advance()
            return IdentifierExpr(name=tok.value, lineno=tok.line, col_offset=tok.column, source_file=self.source_file)

        # -- 整数字面量 --
        if tt == TokenType.INT_LITERAL:
            tok = self._advance()
            return IntLiteral(value=int(tok.value.replace("_", "")))

        # -- 十六进制字面量 --
        if tt == TokenType.HEX_LITERAL:
            tok = self._advance()
            raw = tok.value.replace("_", "")
            if raw.startswith("0x") or raw.startswith("0X"):
                raw = raw[2:]
            val = int(raw, 16)
            width = len(raw) * 4  #  each hex digit = 4 bits
            return HexLiteral(value=val, width=width)

        # -- 二进制字面量（Verilog风格 N'b/N'h/N'd） --
        if tt == TokenType.BIN_LITERAL:
            tok = self._advance()
            v = tok.value
            # Track bit_concat usage for N'b/N'h/N'd literals
            if not self.syntax_features.get("bit_concat", False):
                self._bit_concat_used = True
            # parse N'bXXXX, N'hXXXX, or N'dXXXX
            val: int = 0
            width: int = 0
            radix: str = 'd'
            v_lower = v.lower()
            if "'b" in v_lower:
                width_str, _, bits = v_lower.partition("'b")
                width = int(width_str) if width_str.isdigit() else len(bits)
                bits = bits.replace("_", "").replace("?", "0")
                val = int(bits, 2)
                radix = 'b'
            elif "'h" in v_lower:
                width_str, _, hex_part = v_lower.partition("'h")
                width = int(width_str) if width_str.isdigit() else 0
                hex_part = hex_part.replace("_", "")
                val = int(hex_part, 16)
                radix = 'h'
            elif "'d" in v_lower:
                width_str, _, dec_part = v_lower.partition("'d")
                width = int(width_str) if width_str.isdigit() else 0
                dec_part = dec_part.replace("_", "")
                val = int(dec_part, 10)
                radix = 'd'
            return BinLiteral(value=val, width=width, radix=radix)

        # -- 括号表达式 --
        if tt == TokenType.LPAREN:
            self._advance()
            expr = self.parse_expression()
            self._expect(TokenType.RPAREN)
            return expr

        # -- 拼接: { expr, ... }  or  { expr, ..., expr }  or  { .field = val, ... } --
        if tt == TokenType.LBRACE:
            lb_tok = self._advance()  # consume '{', capture for location
            # Check for designated field initializer: { .field = value, .field = value }
            if self._check(TokenType.DOT):
                items: List[FieldInitItem] = []
                while not self._check(TokenType.RBRACE):
                    self._expect(TokenType.DOT)                    # .fieldName
                    field_tok = self._expect(TokenType.IDENTIFIER)
                    self._expect(TokenType.ASSIGN)                 # = value
                    val = self.parse_expression()
                    items.append(FieldInitItem(field=field_tok.value, expr=val))
                    # comma separator (optional after last field)
                    if not self._match(TokenType.COMMA):
                        break
                self._expect(TokenType.RBRACE)
                self._bit_concat_used = True
                return DesignatedInitExpr(items=items)

            # Track bit_concat usage
            if not self.syntax_features.get("bit_concat", False):
                self._bit_concat_used = True
            parts: List[Expr] = []
            if not self._check(TokenType.RBRACE):
                while True:
                    # check for ... (range) BEFORE parsing next expression
                    if self._check(TokenType.ELLIPSIS):
                        self._advance()
                        start_expr = parts.pop() if parts else IntLiteral(value=0)
                        self._match(TokenType.COMMA)  #  optional comma after ...
                        end_expr = self.parse_expression()
                        parts.append(RangeExpr(start=start_expr, end=end_expr))
                        break
                    parts.append(self.parse_expression())
                    if not self._match(TokenType.COMMA):
                        break
            self._expect(TokenType.RBRACE)
            return ConcatExpr(parts=parts, lineno=lb_tok.line, col_offset=lb_tok.column, source_file=self.source_file)

        # -- 一元前缀运算符 --
        if tt in _UNARY_PREFIX:
            op_tok = self._advance()
            operand = self.parse_expression(100)  #  high precedence to capture postfix
            return UnaryOpExpr(op=op_tok.value, operand=operand)

        raise ParseError(f"Unexpected token in expression: {tt.name}", self._peek())

    # ==================================================================
    # Postfix expression
    # ==================================================================

    def _parse_postfix(self, base: Expr) -> Expr:
        """
        Handle postfix operators after a primary:
            .field        → FieldAccessExpr
            .{ a, b }     → CompositeFieldExpr
            [ expr ]      → BitIndexExpr
            [ expr : expr ] → BitSliceExpr
            { expr }      → FieldIndexExpr
            ( args )      → FunctionCallExpr
        """
        tt = self._peek_type()

        if tt == TokenType.DOT:
            self._advance()
            if self._check(TokenType.LBRACE):
                # .{ field1[hi:lo], field2[hi:lo] }
                self._advance()
                field_names: List[str] = []
                while not self._check(TokenType.RBRACE):
                    ft = self._expect(TokenType.IDENTIFIER)
                    fname = ft.value
                    # optional index: [hi:lo]  or  {idx}
                    if self._check(TokenType.LBRACKET):
                        self._advance()
                        self.parse_expression()
                        if self._match(TokenType.COLON):
                            self.parse_expression()
                        self._expect(TokenType.RBRACKET)
                    elif self._check(TokenType.LBRACE):
                        self._advance()
                        self.parse_expression()
                        self._expect(TokenType.RBRACE)
                    field_names.append(fname)
                    self._match(TokenType.COMMA)
                self._expect(TokenType.RBRACE)
                return CompositeFieldExpr(base=base, fields=field_names)
            else:
                field_tok = self._expect(TokenType.IDENTIFIER)
                return FieldAccessExpr(base=base, field=field_tok.value,
                                       lineno=field_tok.line, col_offset=field_tok.column,
                                       source_file=self.source_file)

        if tt == TokenType.LBRACKET:
            self._advance()
            # distinguish BitIndexExpr vs BitSliceExpr
            saved = self.pos
            first = self.parse_expression()
            if self._check(TokenType.COLON):
                self._advance()
                second = self.parse_expression()
                self._expect(TokenType.RBRACKET)
                # BitSliceExpr: base[hi:lo]
                # Determine which is hi/lo: in the DSL, [hi:lo] or [index:width]
                # Convention: first=hi, second=lo
                hi_val = self._expr_to_int(first)
                lo_val = self._expr_to_int(second)
                if hi_val is not None and lo_val is not None:
                    return BitSliceExpr(base=base, hi_bit=hi_val, lo_bit=lo_val,
                                        lineno=self._peek().line, col_offset=self._peek().column,
                                        source_file=self.source_file)
                # 回退方案: keep as generic
                return BitSliceExpr(base=base, hi_bit=0, lo_bit=0,
                                    lineno=self._peek().line, col_offset=self._peek().column,
                                    source_file=self.source_file)
            else:
                self._expect(TokenType.RBRACKET)
                # BitIndexExpr: base[index] — index is now an expression
                return BitIndexExpr(base=base, index=first)

        if tt == TokenType.LBRACE:
            self._advance()
            idx = self.parse_expression()
            self._expect(TokenType.RBRACE)
            # FieldIndexExpr: base{idx}
            return FieldIndexExpr(base=base, index=idx)

        if tt == TokenType.LPAREN:
            self._advance()
            args: List[Expr] = []
            if not self._check(TokenType.RPAREN):
                while True:
                    args.append(self.parse_expression())
                    if not self._match(TokenType.COMMA):
                        break
            self._expect(TokenType.RPAREN)
            if isinstance(base, IdentifierExpr):
                return FunctionCallExpr(name=base.name, args=args,
                    lineno=base.lineno, col_offset=base.col_offset,
                    source_file=base.source_file)
            return FunctionCallExpr(name="<anon>", args=args)

        # postfix ++ / --
        if tt in (TokenType.INC, TokenType.DEC):
            op_tok = self._advance()
            return UnaryOpExpr(op="post" + op_tok.value, operand=base)

        return base

    # ==================================================================
    # Helpers
    # ==================================================================

    @staticmethod
    def _expr_to_int(e: Expr) -> Optional[int]:
        """从字面量表达式中提取整数值，或返回None"""
        if isinstance(e, IntLiteral):
            return e.value
        if isinstance(e, HexLiteral):
            return e.value
        return None
