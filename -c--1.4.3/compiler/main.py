"""
compiler/main.py
Command-line entry point for the 8m micro-compiler.

Usage:
    # 单文件模式
    python -m compiler.main <spec_file> <reg_files...> [-o OUTPUT_DIR] [--target c|rtl] [-v]

    # 工程模式（多文件伪代码工程）
    python -m compiler.main --project <spec_dir> <reg_files...> [-o OUTPUT_DIR] [--target c|rtl] [-v]
"""

from __future__ import annotations

import argparse
import os
import sys
import glob
from typing import List, Optional, Tuple


def _resolve_header_files(header_args: List[str]) -> List[str]:
    """Resolve --header arguments to a flat list of .h file paths."""
    files: List[str] = []
    for arg in header_args:
        if os.path.isdir(arg):
            found = sorted(glob.glob(os.path.join(arg, "*.h")))
            if not found:
                print(f"Warning: no .h files found in {arg}")
            files.extend(found)
        elif arg.endswith('.h') and os.path.isfile(arg):
            files.append(arg)
        else:
            print(f"Warning: --header {arg} is not a valid .h file, skipping")
    return files


def _merge_h_files(*sources: List[str]) -> List[str]:
    """Merge .h file lists, deduplicate (path-normalized), maintain stable order."""
    seen: set[str] = set()
    result: List[str] = []
    for src in sources:
        for h in src:
            norm = os.path.normpath(os.path.abspath(h))
            if norm not in seen:
                seen.add(norm)
                result.append(h)
    return result


def _resolve_reg_files(reg_args: List[str]) -> List[str]:
    """Resolve reg_file arguments to a flat list of reg file paths.

    Each argument can be:
      - a single .txt file → added directly
      - a directory → all *.txt files inside are added (sorted)
    """
    files: List[str] = []
    for arg in reg_args:
        if os.path.isdir(arg):
            found = sorted(glob.glob(os.path.join(arg, "*.txt")))
            if not found:
                print(f"Warning: no .txt files found in {arg}")
            files.extend(found)
        else:
            files.append(arg)
    return files


def _resolve_spec_files(spec_dir: str) -> Tuple[List[str], List[str]]:
    """Scan a project directory for .h and .c pseudo-code files.

    Returns:
        (h_files, c_files) — .h files first (globals, types, interfaces),
        then .c files.  Sorted for deterministic ordering.
    """
    all_h = sorted(glob.glob(os.path.join(spec_dir, "*.h")))
    all_c = sorted(glob.glob(os.path.join(spec_dir, "*.c")))

    # 确保 globals.h 和 types.h 排最前面
    priority = ["globals.h", "types.h"]
    h_files: List[str] = []
    for p in priority:
        path = os.path.join(spec_dir, p)
        if path in all_h:
            h_files.append(path)
            all_h.remove(path)
    h_files.extend(all_h)  # 其余 .h 按字母序

    return h_files, all_c


def _resolve_spec_files_from_args(spec_args: List[str]) -> List[str]:
    """Resolve --spec arguments to a flat list of .c file paths.

    Each argument can be:
      - a single .c file → added directly
      - a directory → all *.c files inside are added (sorted)
    """
    files: List[str] = []
    for arg in spec_args:
        if os.path.isdir(arg):
            found = sorted(glob.glob(os.path.join(arg, "*.c")))
            if not found:
                print(f"Warning: no .c files found in {arg}")
            files.extend(found)
        else:
            files.append(arg)
    return files


def _is_project_mode(spec_path: str) -> bool:
    """Detect if spec_path is a directory (project mode) or file (single mode)."""
    return os.path.isdir(spec_path)


def main(argv: Optional[List[str]] = None) -> int:
    """
    Main entry point for the 8m compiler.

    Args:
        argv: Command-line arguments (defaults to sys.argv[1:]).

    Returns:
        Exit code (0 on success, non-zero on error).
    """
    parser = argparse.ArgumentParser(
        prog="8mc",
        description="8m Micro-Compiler – compiles pseudo-C switch descriptions to C or RTL",
    )

    # 模式选择
    parser.add_argument(
        "--project", "-p",
        action="store_true",
        default=False,
        help="Project mode: treat spec_file as a directory containing .h/.c files",
    )
    parser.add_argument(
        "--merge-only",
        action="store_true",
        default=False,
        help="Merge all files into single output.c",
    )

    # spec files: positional (backward compat) + --spec (multi-file)
    parser.add_argument(
        "spec_file",
        nargs="?",
        default=None,
        help="Pseudo-C source file (single mode) or project directory (--project mode)",
    )
    parser.add_argument(
        "--spec",
        action="append",
        default=[],
        metavar="PATH",
        help="Additional pseudo-C .c file or directory. Repeatable.",
    )

    # reg files: positional + --reg
    parser.add_argument(
        "reg_files",
        nargs="*",
        default=[],
        help="tinyReg.txt file(s) and/or directory(ies) of .txt files",
    )
    parser.add_argument(
        "--reg",
        action="append",
        default=[],
        metavar="PATH",
        help="Additional register .txt file or directory. Repeatable.",
    )

    # Optional arguments
    parser.add_argument(
        "-o", "--output-dir",
        default="./output",
        help="Output directory for generated files (default: ./output)",
    )
    parser.add_argument(
        "--target",
        choices=["c", "rtl"],
        default="c",
        help="Target language for code generation (default: c)",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        default=False,
        help="Enable verbose output",
    )
    parser.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="PATH",
        help="Additional pseudo-C header file or directory. Can be used multiple times.",
    )

    args = parser.parse_args(argv)

    # Resolve all reg files: positional reg_files + --reg
    reg_files = _resolve_reg_files(args.reg_files + args.reg)
    if not reg_files:
        print("Error: no register files found.")
        return 1

    # Resolve explicit --header arguments
    explicit_headers = _resolve_header_files(args.header)

    # Determine spec files
    project_mode = args.project
    spec_from_pos = args.spec_file  # positional spec_file (single file or dir)
    spec_from_flag = _resolve_spec_files_from_args(args.spec)

    if spec_from_pos and _is_project_mode(spec_from_pos):
        project_mode = True

    print("8m Compiler v0.4.0")
    if project_mode:
        spec_dir = spec_from_pos if spec_from_pos else "."
        project_h, c_files_from_dir = _resolve_spec_files(spec_dir)
        if not c_files_from_dir and not spec_from_flag:
            print("Error: no .c files found in project directory.")
            return 1
        # Merge: directory .c files + --spec files, dedup
        c_files = list(dict.fromkeys(c_files_from_dir + spec_from_flag))
        # Merge headers: project priority first, then explicit, then rest
        priority = [h for h in project_h if os.path.basename(h) in ("globals.h", "types.h")]
        rest = [h for h in project_h if h not in priority]
        h_files = _merge_h_files(priority, explicit_headers, rest)
        if spec_from_pos:
            spec_path_for_pipeline = spec_from_pos  # directory
        else:
            spec_path_for_pipeline = c_files[0] if c_files else "."
        print(f"  Mode         : project ({len(c_files)} .c + {len(h_files)} .h)")
        if args.verbose:
            for hf in h_files:
                src = "(project)" if hf in project_h else "(explicit)"
                print(f"    H: {hf}  {src}")
            for cf in c_files:
                print(f"    C: {cf}")
    else:
        # Single-file mode: merge positional + --spec files
        if spec_from_pos:
            c_files = list(dict.fromkeys([spec_from_pos] + spec_from_flag))
        else:
            c_files = spec_from_flag
        if not c_files:
            print("Error: no spec file specified. Use positional arg or --spec.")
            return 1
        # ── mode boundary: single mode accepts only 1 .c ──
        if len(c_files) > 1 and not args.merge_only:
            print("Error: multiple spec .c files require --project or --merge-only.")
            print("       single mode accepts only one spec .c file.")
            return 1
        spec_path_for_pipeline = c_files[0]

        # Auto-detect .h from spec file
        spec_base = os.path.splitext(spec_path_for_pipeline)[0]
        auto_h = spec_base + ".h"
        auto_headers = [auto_h] if os.path.isfile(auto_h) else []
        if auto_headers and args.verbose:
            print(f"    Auto-detected .h: {auto_h}")
        h_files = _merge_h_files(explicit_headers, auto_headers)
        print(f"  Mode         : single file")
        print(f"  Spec file    : {spec_path_for_pipeline}")
        if args.verbose and explicit_headers:
            print(f"    Explicit headers: {len(explicit_headers)}")

    print(f"  Header(s)    : {len(h_files)} file(s)")
    for hf in h_files[:5]:
        print(f"    - {hf}")
    if len(h_files) > 5:
        print(f"    ... and {len(h_files)-5} more")
    print(f"  Register file(s): {len(reg_files)} file(s)")
    for rf in reg_files[:5]:
        print(f"    - {rf}")
    if len(reg_files) > 5:
        print(f"    ... and {len(reg_files)-5} more")
    print(f"  Output dir  : {args.output_dir}")
    print(f"  Target      : {args.target}")
    print(f"  Verbose     : {args.verbose}")

    from compiler.pipeline import CompilerPipeline, CompilationError
    pipeline = CompilerPipeline(
        spec_path=spec_path_for_pipeline,
        reg_paths=reg_files,
        output_dir=args.output_dir,
        target=args.target,
        verbose=args.verbose,
        h_files=h_files,
        c_files=c_files,
        project_mode=project_mode,
        merge_only=args.merge_only,
    )
    try:
        pipeline.run()
        return 0
    except CompilationError:
        return 1


if __name__ == "__main__":
    sys.exit(main())
