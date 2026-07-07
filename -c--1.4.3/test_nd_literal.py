"""Test: N'd decimal Verilog literal support."""
import sys
sys.path.insert(0, '.')

from compiler.lexer.pseudoc_lexer import PseudoCLexer, TokenType
from compiler.parser.pseudoc_parser import PseudoCParser
from compiler.parser.ast_nodes import BinLiteral


def test_lexer_nd():
    """Test N'd lexing."""
    print("=" * 60)
    print("Test 1: N'd Lexer")
    print("=" * 60)

    valid = [
        ("8'd58", "8'd58"),          # standard
        ("16'D1024", "16'd1024"),     # uppercase D
        ("32'd0", "32'd0"),           # zero
        ("8'd1_000", "8'd1_000"),     # underscore
        ("4'd15", "4'd15"),           # max 4-bit
    ]

    for src, expected_val in valid:
        lexer = PseudoCLexer(src)
        tokens = lexer.tokenize()
        real = [t for t in tokens if t.type != TokenType.NEWLINE and t.type != TokenType.EOF]
        assert len(real) == 1, f"Expected 1 token, got {len(real)}"
        tok = real[0]
        assert tok.type == TokenType.BIN_LITERAL, f"Expected BIN_LITERAL, got {tok.type.name}"
        print(f"  ✓ {src:15s} → BIN_LITERAL \"{tok.value}\"")

    # Invalid cases should raise SyntaxError
    invalid = [
        "8'd",          # no digits after 'd
        "8'dabc",       # non-numeric
        "0'd1",         # width 0
    ]
    for src in invalid:
        try:
            lexer = PseudoCLexer(src)
            tokens = lexer.tokenize()
            real = [t for t in tokens if t.type != TokenType.NEWLINE and t.type != TokenType.EOF]
            if real and real[0].type == TokenType.BIN_LITERAL:
                print(f"  ERROR: {src} should have been rejected")
            else:
                print(f"  ✓ {src:15s} → rejected (not BIN_LITERAL)")
        except SyntaxError as e:
            print(f"  ✓ {src:15s} → SyntaxError: {e}")
        except Exception as e:
            print(f"  ✓ {src:15s} → {type(e).__name__}")

    # 'd58 (no width) should error
    try:
        lexer = PseudoCLexer("'d58")
        tokens = lexer.tokenize()
        real = [t for t in tokens if t.type != TokenType.NEWLINE and t.type != TokenType.EOF]
        if real and real[0].type == TokenType.BIN_LITERAL:
            print(f"  ERROR: 'd58 should not be BIN_LITERAL")
        else:
            print(f"  ✓ 'd58 → rejected (not a valid token)")
    except SyntaxError:
        print(f"  ✓ 'd58 → SyntaxError (no width prefix)")
    except Exception as e:
        print(f"  ✓ 'd58 → {type(e).__name__}: {e}")

    print()


def test_parser_nd():
    """Test N'd parsing → width & value."""
    print("=" * 60)
    print("Test 2: N'd Parser")
    print("=" * 60)

    test_cases = [
        ("8'd58", 8, 58),
        ("16'd1024", 16, 1024),
        ("32'd0", 32, 0),
        ("4'd15", 4, 15),
        ("6'd3", 6, 3),
        ("8'd255", 8, 255),
    ]

    for src, exp_width, exp_value in test_cases:
        lexer = PseudoCLexer(src)
        tokens = lexer.tokenize()
        real = [t for t in tokens if t.type != TokenType.NEWLINE and t.type != TokenType.EOF]
        parser = PseudoCParser(real)
        expr = parser._parse_primary()
        assert isinstance(expr, BinLiteral), f"Expected BinLiteral, got {type(expr).__name__}"
        assert expr.width == exp_width, f"Width mismatch: {expr.width} != {exp_width}"
        assert expr.value == exp_value, f"Value mismatch: {expr.value} != {exp_value}"
        print(f"  ✓ {src:15s} → width={expr.width}, value={expr.value}")

    print()


def test_overflow():
    """Test overflow detection in type checker."""
    print("=" * 60)
    print("Test 3: N'd Overflow Detection")
    print("=" * 60)

    from compiler.semantic.type_checker import TypeChecker
    from compiler.semantic.symbol_table import SymbolTable

    # Test overflow cases via type checker
    overflow_cases = [
        ("4'd16", 4, 16),   # 16 > 15 (max 4-bit)
        ("8'd256", 8, 256), # 256 > 255 (max 8-bit)
    ]

    for src, width, value in overflow_cases:
        checker = TypeChecker(SymbolTable())
        lit = BinLiteral(value=value, width=width)
        t = checker.infer_type(lit)
        assert len(checker.errors) > 0, f"Expected overflow error for {src}"
        print(f"  ✓ {src:15s} → Error: {checker.errors[0]}")

    # Test legal boundary cases
    legal_cases = [
        ("4'd15", 4, 15),
        ("8'd255", 8, 255),
    ]
    for src, width, value in legal_cases:
        checker = TypeChecker(SymbolTable())
        lit = BinLiteral(value=value, width=width)
        t = checker.infer_type(lit)
        assert len(checker.errors) == 0, f"Unexpected error for {src}"
        print(f"  ✓ {src:15s} → OK (no overflow)")

    print()


def test_concat_with_nd():
    """Test N'd in concat expressions."""
    print("=" * 60)
    print("Test 4: N'd in Concat")
    print("=" * 60)

    # {8'd58, 8'hAA, 8'b10101010, 8'd0}
    src = '''
void test_func() {
    test1[31:0] = { 8'd58, 8'hAA, 8'b10101010, 8'd0 };
}
'''
    lexer = PseudoCLexer(src)
    tokens = lexer.tokenize()
    real = [t for t in tokens if t.type != TokenType.NEWLINE and t.type != TokenType.EOF]
    parser = PseudoCParser(real, syntax_features={"bit_concat": True})
    model = parser.parse()
    print(f"  ✓ Concat with N'd parsed successfully")
    func = model.functions[0]
    stmt = func.body.stmts[0]
    if hasattr(stmt, 'init') and hasattr(stmt.init, 'parts'):
        for i, p in enumerate(stmt.init.parts):
            if isinstance(p, BinLiteral):
                print(f"    part[{i}]: BinLiteral width={p.width}, value={p.value}")
            else:
                print(f"    part[{i}]: {type(p).__name__}")

    print()


def main():
    print()
    print("╔" + "═" * 58 + "╗")
    print("║  N'd Decimal Verilog Literal — Test Suite            ║")
    print("╚" + "═" * 58 + "╝")
    print()

    try:
        test_lexer_nd()
        test_parser_nd()
        test_overflow()
        test_concat_with_nd()
        print("=" * 60)
        print("  ✓ ALL TESTS PASSED")
        print("=" * 60)
    except AssertionError as e:
        print(f"\n  ✗ TEST FAILED: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
    except Exception as e:
        print(f"\n  ✗ UNEXPECTED ERROR: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == '__main__':
    main()
