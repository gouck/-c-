"""
compiler/codegen/tb_project_gen.py
TB Project Generator for the 8m compiler  --  Step 2: Bridge Layer.

Generates the output/NNN/tb_project/ directory with:
  verify.py           --  test entry point (scenario_A/B/C/D + min demo)
  README.md           --  project documentation
  Makefile            --  make help / make lib / make test / make clean
  bridge/
    tb_bridge.h       --  C99 snapshot struct + entry point declarations
    tb_bridge.c       --  C bridge implementation (override enqueue/send)
    tb_schema.json    --  DUT metadata + basic field list
    dut_wrapper.py    --  ctypes wrapper (DUTWrapper class)
  generated/
    observed_fields.py  --  Python constant: BASIC_FIELDS
  framework/          --  (placeholder for future steps)
  reports/            --  (placeholder for future steps)
"""

from __future__ import annotations

import json
import os
import re

# -- Canonical list of basic observable pipeline fields --
_BASIC_FIELDS = [
    "prIsIpv4",
    "prIsIpv6",
    "prIsArp",
    "prIsLoopDetection",
    "prVlanId",
    "prExistVlan",
    "prIpDscp",
    "giTpid",
    "piPortVid",
    "piAft",
    "giVlanHit",
    "giVlanTagged",
    "piDiscard",
    "piBcast",
    "piMcast",
    "piBrgHit",
    "piFlooding",
    "piFwdBmp",
    "piPrior",
    "giLrnHit",
    "giLrnNew",
    "giLruLrn",
    "piLrnDisable",
    "enq_cnt",
]

# -- Pipeline stage for each basic field --
_BASIC_FIELDS_STAGE: dict[str, str] = {
    "prIsIpv4": "Parser", "prIsIpv6": "Parser", "prIsArp": "Parser",
    "prIsLoopDetection": "Parser", "prVlanId": "Parser", "prExistVlan": "Parser",
    "prIpDscp": "Parser", "giTpid": "Parser",
    "piPortVid": "switchX", "piAft": "switchX", "giVlanHit": "switchX",
    "giVlanTagged": "switchX", "piDiscard": "switchX", "piBcast": "switchX",
    "piMcast": "switchX", "piBrgHit": "switchX", "piFlooding": "switchX",
    "piFwdBmp": "switchX", "piPrior": "switchX",
    "giLrnHit": "switchX", "giLrnNew": "switchX", "giLruLrn": "switchX",
    "piLrnDisable": "switchX",
    "enq_cnt": "Egress",
}


# ==================================================================
# Header parsers -- extract configurable names from c_project headers
# ==================================================================

def _parse_depth_macros(reg_drv_h_path: str) -> dict[str, int]:
    """Parse #define NAME_DEPTH N from reg_drv_tinyReg.h.
    Keys are uppercased for case-insensitive lookup.
    """
    depths = {}
    if not os.path.exists(reg_drv_h_path):
        return depths
    with open(reg_drv_h_path, "r", encoding="utf-8") as f:
        text = f.read()
    for m in re.finditer(r'#define\s+(\w+)_DEPTH\s+(\d+)', text):
        depths[m.group(1).upper()] = int(m.group(2))
    return depths


def _parse_mem_arrays(reg_drv_h_path: str, depths: dict[str, int]) -> list[dict]:
    """Parse reg_drv_tinyReg.h for memory-table structs (Xxx_entry_t).

    Returns list of register field entries + table-level entries.
    """
    registers = []
    tables = []
    if not os.path.exists(reg_drv_h_path):
        return registers, tables
    with open(reg_drv_h_path, "r", encoding="utf-8") as f:
        text = f.read()

    # Find typedef struct { ... } Name_entry_t;
    struct_pattern = re.compile(
        r'typedef\s+struct\s*\{([^}]*)\}\s*(\w+)_entry_t\s*;', re.DOTALL
    )
    for struct_match in struct_pattern.finditer(text):
        body = struct_match.group(1)
        table_name = struct_match.group(2)
        depth = depths.get(table_name.upper(), 0)

        table_fields = []
        for fm in re.finditer(
            r'(uint\d+_t|uint64_t)\s+(\w+)\s*:\s*(\d+)\s*;', body
        ):
            c_type = fm.group(1)
            field = fm.group(2)
            width = int(fm.group(3))
            if field.startswith("__pad"):
                continue
            # Strip __ prefix from C keywords
            orig_field = field
            if field.startswith("__") and len(field) > 2:
                field = field[2:]

            registers.append({
                "name": f"{table_name}.{field}",
                "kind": "register",
                "table": table_name,
                "field": field,
                "width": width,
                "depth": depth,
                "indexed": True,
            })
            table_fields.append({
                "name": field,
                "width": width,
            })

        if table_fields:
            tables.append({
                "name": table_name,
                "kind": "table",
                "depth": depth,
                "fields": table_fields,
            })

    return registers, tables


def _parse_singleton_regs(reg_drv_h_path: str) -> list[dict]:
    """Parse singleton registers: extern Xxx_t Xxx; from reg_drv_tinyReg.h.

    Scans for typedef struct { ... } Name_t; followed by extern Name_t Name;
    """
    registers = []
    if not os.path.exists(reg_drv_h_path):
        return registers
    with open(reg_drv_h_path, "r", encoding="utf-8") as f:
        text = f.read()

    # Pattern: typedef struct { ... } SomeName_t;
    #          extern SomeName_t SomeName;
    singleton_pattern = re.compile(
        r'typedef\s+struct\s*\{([^}]*)\}\s*(\w+)_t\s*;.*?extern\s+\2_t\s+\2\s*;', re.DOTALL
    )
    for sm in singleton_pattern.finditer(text):
        body = sm.group(1)
        reg_name = sm.group(2)
        # Skip _entry_t names (already parsed as mem arrays)
        if reg_name.endswith("_entry"):
            continue

        for fm in re.finditer(
            r'(uint\d+_t|uint64_t)\s+(\w+)\s*:\s*(\d+)\s*;', body
        ):
            field = fm.group(2)
            width = int(fm.group(3))
            if field.startswith("__pad"):
                continue
            if field.startswith("__") and len(field) > 2:
                field = field[2:]
            registers.append({
                "name": f"{reg_name}.{field}",
                "kind": "register",
                "table": reg_name,
                "field": field,
                "width": width,
                "depth": 0,
                "indexed": False,
            })

    return registers


def _parse_raw_word_arrays(reg_drv_h_path: str, depths: dict[str, int]) -> list[dict]:
    """Parse raw word-array tables (DsMacKey) with inline helpers.

    Detects structs with word[N] arrays + setter helpers like:
      static inline void DsMacKey_set_fid(DsMacKey_entry_t *e, int g, uint16_t fid)
      static inline void DsMacKey_set_macAddr(DsMacKey_entry_t *e, int g, uint64_t mac)

    Returns register entries + table entries.
    """
    registers = []
    tables = []
    if not os.path.exists(reg_drv_h_path):
        return registers, tables
    with open(reg_drv_h_path, "r", encoding="utf-8") as f:
        text = f.read()

    # Find word-array structs: typedef struct { ... uint32_t word[N]; } Name_entry_t;
    word_struct_pat = re.compile(
        r'typedef\s+struct\s*\{[^}]*uint32_t\s+word\[\d+\][^}]*\}\s*(\w+)_entry_t\s*;', re.DOTALL
    )
    for wm in word_struct_pat.finditer(text):
        table_name = wm.group(1)
        depth = depths.get(table_name.upper(), 0)

        # Find setter helpers for this table: Table_set_fieldName(...)
        setter_pat = re.compile(
            rf'static\s+inline\s+void\s+{table_name}_set_(\w+)\(\w+_entry_t\s*\*\s*\w+\s*,\s*int\s+\w+\s*,\s*(uint\d+_t|uint64_t)\s+(\w+)\)'
        )
        table_fields = []
        for sm in setter_pat.finditer(text):
            field = sm.group(1)
            c_type = sm.group(2)
            if field.startswith("__pad"):
                continue
            # Determine width from type
            if c_type == "uint16_t":
                width = 16
            elif c_type == "uint64_t":
                width = 64
            elif c_type == "uint32_t":
                width = 32
            else:
                width = 32  # default

            registers.append({
                "name": f"{table_name}.{field}",
                "kind": "register",
                "table": table_name,
                "field": field,
                "width": width,
                "depth": depth,
                "indexed": True,
                "raw_word": True,  # mark for special dispatch
            })
            table_fields.append({
                "name": field,
                "width": width,
            })

        if table_fields:
            tables.append({
                "name": table_name,
                "kind": "table",
                "depth": depth,
                "fields": table_fields,
            })

    return registers, tables


def _parse_globals_extern(globals_h_path: str) -> list[dict]:
    """Parse 8m_globals_extern.h to extract extern variable names with types."""
    globals_list = []
    if not os.path.exists(globals_h_path):
        return globals_list
    with open(globals_h_path, "r", encoding="utf-8") as f:
        text = f.read()
    for m in re.finditer(r'extern\s+(uint32_t|uint64_t)\s+(\w+)\s*;', text):
        globals_list.append({
            "name": m.group(2),
            "kind": "global",
            "width": 32 if m.group(1) == "uint32_t" else 64,
            "indexed": False,
        })
    return globals_list


def _build_config_schema(c_project_dir: str) -> dict:
    """Build the config section of tb_schema.json from c_project headers."""
    inc = os.path.join(c_project_dir, "include")
    reg_h = os.path.join(inc, "reg_drv_tinyReg.h")
    glob_h = os.path.join(inc, "8m_globals_extern.h")

    depths = _parse_depth_macros(reg_h)
    mem_regs, tables = _parse_mem_arrays(reg_h, depths)
    raw_regs, raw_tables = _parse_raw_word_arrays(reg_h, depths)
    singleton_regs = _parse_singleton_regs(reg_h)
    all_registers = mem_regs + raw_regs + singleton_regs
    all_tables = tables + raw_tables
    globals_list = _parse_globals_extern(glob_h)

    reg_names = {r["name"] for r in all_registers}

    return {
        "registers": all_registers,
        "globals": [g for g in globals_list if g["name"] not in reg_names],
        "tables": all_tables,
    }


# ==================================================================
# Main entry point
# ==================================================================


def generate_tb_project(
    run_dir: str,
    c_project_dir: str,
    verbose: bool = False,
) -> str:
    """Create the tb_project directory with full bridge layer.

    Args:
        run_dir:        output/NNN directory.
        c_project_dir:  output/NNN/c_project directory.
        verbose:        If True, print per-file creation messages.

    Returns:
        Absolute path to the created tb_project directory.
    """
    tb_dir = os.path.join(run_dir, "tb_project")

    # -- Parse c_project headers for config schema --
    config_schema = _build_config_schema(c_project_dir)
    # -- Patch trace instrumentation for TRACE_READ, auto-instrument, then scan --
    internal_all_vars = _scan_internal_all_vars(c_project_dir)
    _patch_trace_instr_for_read(c_project_dir)
    _auto_instrument_trace_vars(c_project_dir, internal_all_vars)
    _auto_instrument_trace_reads(c_project_dir, internal_all_vars)
    traced_vars = _scan_traced_vars(c_project_dir)

    # -- directory structure --
    dirs = [
        tb_dir,
        os.path.join(tb_dir, "bridge"),
        os.path.join(tb_dir, "framework"),
        os.path.join(tb_dir, "generated"),
        os.path.join(tb_dir, "reports"),
        os.path.join(tb_dir, "build"),
    ]
    for d in dirs:
        os.makedirs(d, exist_ok=True)

    # -- .gitkeep for empty placeholder dirs --
    for sub in ("reports",):
        _write_if_changed(os.path.join(tb_dir, sub, ".gitkeep"), "", verbose)

    # -- bridge/ files --
    _write_if_changed(
        os.path.join(tb_dir, "bridge", "tb_schema.json"),
        _gen_tb_schema_json(config_schema, traced_vars, internal_all_vars),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "bridge", "tb_bridge.h"),
        _gen_tb_bridge_h(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "bridge", "tb_bridge.c"),
        _gen_tb_bridge_c(config_schema),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "bridge", "dut_wrapper.py"),
        _gen_dut_wrapper_py(),
        verbose,
    )

    # -- generated/ files --
    _write_if_changed(
        os.path.join(tb_dir, "generated", "observed_fields.py"),
        _gen_observed_fields_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "generated", "repro_from_a.py"),
        _gen_repro_from_a_py(),
        verbose,
    )

    # -- framework/ files (Step 3: ABCD runner) --
    _write_if_changed(
        os.path.join(tb_dir, "framework", "__init__.py"),
        _gen_framework_init_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "scenario.py"),
        _gen_framework_scenario_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "packet.py"),
        _gen_framework_packet_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "config.py"),
        _gen_framework_config_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "compare.py"),
        _gen_framework_compare_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "report.py"),
        _gen_framework_report_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "runner.py"),
        _gen_framework_runner_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "coverage.py"),
        _gen_framework_coverage_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "html_report.py"),
        _gen_framework_html_report_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "trace.py"),
        _gen_framework_trace_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "framework", "trace_html.py"),
        _gen_framework_trace_html_py(),
        verbose,
    )

    # -- top-level files --
    _write_if_changed(
        os.path.join(tb_dir, "verify.py"),
        _gen_verify_py(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "README.md"),
        _gen_readme_md(),
        verbose,
    )
    _write_if_changed(
        os.path.join(tb_dir, "Makefile"),
        _gen_makefile(),
        verbose,
    )

    return tb_dir


# ==================================================================
# Schema & field generators
# ==================================================================


def _gen_tb_schema_json(config_schema: dict, traced_vars: list[str] | None = None, internal_all_vars: list[str] | None = None) -> str:
    """Generate bridge/tb_schema.json."""
    schema = {
        "dut": {
            "c_project_dir": "../c_project",
            "shared_library": "build/libtb_dut.so",
        },
        "entry_points": {
            "init": "tb_init",
            "process_packet": "tb_process_packet",
            "snapshot_basic": "tb_snapshot_basic",
        },
        "basic_fields": _BASIC_FIELDS,
        "basic_fields_stage": _BASIC_FIELDS_STAGE,
        "config": {
            "registers": config_schema["registers"],
            "globals": config_schema["globals"],
            "tables": config_schema.get("tables", []),
        },
        "traced_vars": traced_vars or [],
        "internal_all_vars": internal_all_vars or [],
    }
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


def _scan_traced_vars(c_project_dir: str) -> list[str]:
    """Scan c_project/src/*.c for TRACE_VAR(name, ...) patterns, return list of variable names."""
    import glob
    names = set()
    src_dir = os.path.join(c_project_dir, "src")
    if not os.path.isdir(src_dir):
        return []
    for cf in glob.glob(os.path.join(src_dir, "*.c")):
        with open(cf, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
        for m in re.finditer(r'TRACE_VAR\((\w+),', text):
            names.add(m.group(1))
    return sorted(names)


def _scan_internal_all_vars(c_project_dir: str) -> list[str]:
    """Scan c_project/include/8m_trace_extern.h for extern uint32_t g_trace_XXX; patterns.
    Returns variable names with g_trace_ prefix stripped (g_trace_piDiscard -> piDiscard).
    """
    import glob
    names = set()
    inc_dir = os.path.join(c_project_dir, "include")
    if not os.path.isdir(inc_dir):
        return []
    for hf in glob.glob(os.path.join(inc_dir, "*trace_extern*")) + glob.glob(os.path.join(inc_dir, "*trace*extern*")):
        with open(hf, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read()
        for m in re.finditer(r'extern\s+uint\d+_t\s+g_trace_(\w+)\s*;', text):
            names.add(m.group(1))
    return sorted(names)


def _patch_trace_instr_for_read(c_project_dir: str) -> None:
    """Patch trace_instr.h and trace_instr.c to add TRACE_READ macro and read event API."""
    inc_dir = os.path.join(c_project_dir, "include")
    src_dir = os.path.join(c_project_dir, "src")
    h_path = os.path.join(inc_dir, "trace_instr.h")
    c_path = os.path.join(src_dir, "trace_instr.c")

    # Patch trace_instr.h: add read API + TRACE_READ macro
    if os.path.exists(h_path):
        with open(h_path, "r", encoding="utf-8", errors="ignore") as f:
            h_content = f.read()
        if "TRACE_READ" not in h_content:
            # Insert read API before TRACE_VAR macro
            read_decls = (
                "\n/* TRACE_READ -- record a read event and return the value */\n"
                "extern void tb_trace_read_record(const char *file, int line, const char *func,\n"
                "                                 const char *name, uint64_t value);\n"
                "extern int  tb_trace_read_count(void);\n"
                "extern const char* tb_trace_read_get_file(int idx);\n"
                "extern int  tb_trace_read_get_line(int idx);\n"
                "extern const char* tb_trace_read_get_func(int idx);\n"
                "extern const char* tb_trace_read_get_name(int idx);\n"
                "extern uint64_t tb_trace_read_get_value(int idx);\n"
                "extern void tb_trace_read_clear(void);\n"
                '#define TRACE_READ(var) \\\n'
                '    (tb_trace_read_record(__FILE__, __LINE__, __func__, #var, (uint64_t)(var)), (var))\n'
            )
            h_content = h_content.replace(
                "#define TRACE_VAR(var, new_val)",
                read_decls + "\n#define TRACE_VAR(var, new_val)"
            )
            with open(h_path, "w", encoding="utf-8") as f:
                f.write(h_content)

    # Patch trace_instr.c: add read buffer implementation
    if os.path.exists(c_path):
        with open(c_path, "r", encoding="utf-8", errors="ignore") as f:
            c_content = f.read()
        if "g_tb_trace_reads" not in c_content:
            read_impl = (
                "\n/* ---- Read event buffer ---- */\n"
                "typedef struct {\n"
                "    const char *file;\n"
                "    int line;\n"
                "    const char *func;\n"
                "    const char *name;\n"
                "    uint64_t value;\n"
                "} tb_trace_read_event_t;\n\n"
                "static tb_trace_read_event_t g_tb_trace_reads[TRACE_BUF_SIZE];\n"
                "static int g_tb_trace_read_count = 0;\n\n"
                "void tb_trace_read_record(const char *file, int line, const char *func,\n"
                "                          const char *name, uint64_t value) {\n"
                "    if (g_tb_trace_read_count >= TRACE_BUF_SIZE) return;\n"
                "    int i = g_tb_trace_read_count++;\n"
                "    g_tb_trace_reads[i].file = file;\n"
                "    g_tb_trace_reads[i].line = line;\n"
                "    g_tb_trace_reads[i].func = func;\n"
                "    g_tb_trace_reads[i].name = name;\n"
                "    g_tb_trace_reads[i].value = value;\n"
                "}\n"
                "int tb_trace_read_count(void) { return g_tb_trace_read_count; }\n"
                "const char* tb_trace_read_get_file(int idx) { return (idx>=0&&idx<g_tb_trace_read_count)?g_tb_trace_reads[idx].file:NULL; }\n"
                "int tb_trace_read_get_line(int idx) { return (idx>=0&&idx<g_tb_trace_read_count)?g_tb_trace_reads[idx].line:-1; }\n"
                "const char* tb_trace_read_get_func(int idx) { return (idx>=0&&idx<g_tb_trace_read_count)?g_tb_trace_reads[idx].func:NULL; }\n"
                "const char* tb_trace_read_get_name(int idx) { return (idx>=0&&idx<g_tb_trace_read_count)?g_tb_trace_reads[idx].name:NULL; }\n"
                "uint64_t tb_trace_read_get_value(int idx) { return (idx>=0&&idx<g_tb_trace_read_count)?g_tb_trace_reads[idx].value:0; }\n"
                "void tb_trace_read_clear(void) { g_tb_trace_read_count = 0; }\n"
            )
            # Insert read buffer implementation BEFORE tb_trace_clear
            # so that g_tb_trace_read_count is declared before use
            if "tb_trace_clear(void)" in c_content:
                # Insert read_impl before tb_trace_clear
                c_content = c_content.replace(
                    "void tb_trace_clear(void)",
                    read_impl + "void tb_trace_clear(void)"
                )
                # Now patch tb_trace_clear to also clear the read buffer
                c_content = re.sub(
                    r"void tb_trace_clear\(void\)\s*\{",
                    "void tb_trace_clear(void) {\n    g_tb_trace_read_count = 0;",
                    c_content
                )
            with open(c_path, "w", encoding="utf-8") as f:
                f.write(c_content)


def _auto_instrument_trace_reads(c_project_dir: str, internal_all_vars: list[str]) -> None:
    """Auto-instrument C source with TRACE_READ() for internal variables in RHS/conditions.

    Wraps internal_all_vars with TRACE_READ() in:
      - if/else if conditions
      - switch conditions
      - TRACE_VAR RHS expressions
      - Assignment RHS expressions
    Does NOT wrap:
      - TRACE_VAR/TRACE_READ LHS
      - Already wrapped variables
      - Function/macro names
      - Struct field accesses
      - Variables in ignoVars
    """
    import glob
    all_vars = set(internal_all_vars)
    # Exclude non-business vars from reading
    _SKIP_READ = {"i", "j", "k", "idx", "n", "tmp", "_tmp", "ret", "rc", "val",
                  "PacketByte", "PacketByte0", "PacketByte1", "pkt",
                  "piDscpPrio", "piVlanPrio"}
    target_vars = all_vars - _SKIP_READ
    if not target_vars:
        return

    src_dir = os.path.join(c_project_dir, "src")
    if not os.path.isdir(src_dir):
        return

    # Build regex pattern for variable names to wrap
    var_pattern = re.compile(r'\b(' + '|'.join(re.escape(v) for v in sorted(target_vars, key=len, reverse=True)) + r')\b')

    for cf in glob.glob(os.path.join(src_dir, "*.c")):
        with open(cf, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()

        modified = False
        new_lines = []
        for line in lines:
            stripped = line.strip()
            # Skip declarations, includes, defines
            if stripped.startswith('#') or stripped.startswith('//') or stripped.startswith('/*'):
                new_lines.append(line)
                continue
            # Skip lines already containing TRACE_READ
            if 'TRACE_READ' in stripped:
                new_lines.append(line)
                continue
            # Skip lines without any target vars
            if not var_pattern.search(stripped):
                new_lines.append(line)
                continue

            # Process if/switch conditions
            # if (var) or if (expr && var) -> wrap var in TRACE_READ
            new_line = line
            # Find variables in if/else if/switch conditions
            if_match = re.match(r'^(\s*)(else\s+)?if\s*\((.+)\)\s*\{?\s*$', stripped)
            switch_match = re.match(r'^(\s*)(switch|case)\s*\((.+)\)\s*\{?\s*$', stripped)
            if if_match or switch_match:
                # Only wrap condition part
                prefix = stripped[:stripped.find('(')+1] if '(' in stripped else stripped
                cond_start = stripped.find('(') + 1
                cond_end = stripped.rfind(')')
                if cond_start > 0 and cond_end > cond_start:
                    cond = stripped[cond_start:cond_end]
                    # Wrap each target var in TRACE_READ
                    def _wrap_cond(m):
                        v = m.group(0)
                        # Don't wrap if inside TRACE_READ, function call, or struct access
                        return f'TRACE_READ({v})'
                    new_cond = var_pattern.sub(_wrap_cond, cond)
                    new_line = stripped[:cond_start] + new_cond + stripped[cond_end:]
                    if new_line != stripped:
                        # Preserve indentation
                        indent = re.match(r'^(\s*)', line).group(1)
                        new_line = indent + new_line.lstrip() + '\n'

            # Wrap target vars in TRACE_VAR RHS
            trace_match = re.match(r'^(\s*)TRACE_VAR\((\w+),\s*(.+)\);\s*$', stripped)
            if trace_match:
                indent, lhs, rhs = trace_match.group(1), trace_match.group(2), trace_match.group(3)
                def _wrap_rhs(m):
                    v = m.group(0)
                    if v == lhs:  # Don't wrap LHS variable
                        return v
                    return f'TRACE_READ({v})'
                new_rhs = var_pattern.sub(_wrap_rhs, rhs)
                if new_rhs != rhs:
                    new_line = f'{indent}TRACE_VAR({lhs}, {new_rhs});\n'

            # Wrap target vars in regular assignment RHS (simple)
            assign_match = re.match(r'^(\s*)(\w+)\s*=\s*(.+);\s*$', stripped)
            if assign_match and 'TRACE_VAR' not in stripped:
                indent, lhs2, rhs2 = assign_match.group(1), assign_match.group(2), assign_match.group(3)
                if lhs2 in target_vars:
                    # Don't wrap LHS
                    def _wrap_rhs2(m):
                        v = m.group(0)
                        if v == lhs2:
                            return v
                        return f'TRACE_READ({v})'
                    new_rhs2 = var_pattern.sub(_wrap_rhs2, rhs2)
                    if new_rhs2 != rhs2:
                        new_line = f'{indent}{lhs2} = {new_rhs2};\n'

            if new_line != line:
                modified = True
            new_lines.append(new_line)

        if modified:
            with open(cf, "w", encoding="utf-8") as f:
                f.writelines(new_lines)


def _auto_instrument_trace_vars(c_project_dir: str, internal_all_vars: list[str]) -> None:
    """Auto-instrument C source files with TRACE_VAR() for variables in internal_all_vars.

    Scans c_project/src/*.c for simple assignment statements involving variables
    from internal_all_vars, and rewrites them as TRACE_VAR(var, expr).

    Rules (conservative):
      - Only matches: var = expr;  (simple assignment, not compound)
      - var must be in internal_all_vars
      - Line must not already contain TRACE_VAR
      - Line must not start with: for / if / while / switch / return / #
      - LHS must be a plain identifier (no array[index], struct.field, *ptr)
    """
    import glob
    all_vars = set(internal_all_vars)
    src_dir = os.path.join(c_project_dir, "src")
    if not os.path.isdir(src_dir):
        return

    # Keywords / patterns to skip at line start
    _SKIP_STARTS = ('for', 'if', 'while', 'switch', 'return', '#', '//', '/*', '}')
    # Regex for simple assignment:  ^(indent)var = expr;
    _ASSIGN_RE = re.compile(r'^(\s*)([A-Za-z_]\w*)\s*=\s*(.+);\s*$')

    for cf in glob.glob(os.path.join(src_dir, "*.c")):
        with open(cf, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.readlines()

        modified = False
        has_include = any("trace_instr.h" in line for line in lines)

        new_lines = []
        for line in lines:
            stripped = line.strip()
            # Skip lines already containing TRACE_VAR
            if 'TRACE_VAR' in stripped:
                new_lines.append(line)
                continue
            # Skip non-assignment lines
            m = _ASSIGN_RE.match(line.rstrip('\n'))
            if not m:
                new_lines.append(line)
                continue
            indent, lhs, rhs = m.group(1), m.group(2), m.group(3)
            # Check lhs is in target vars
            if lhs not in all_vars:
                new_lines.append(line)
                continue
            # Skip if lhs starts with g_trace_
            if lhs.startswith('g_trace_'):
                new_lines.append(line)
                continue
            # Skip if line starts with control-flow keyword
            skip = False
            for kw in _SKIP_STARTS:
                if stripped.startswith(kw):
                    skip = True
                    break
            if skip:
                new_lines.append(line)
                continue
            # Skip if rhs is empty or looks like a compound assignment in disguise
            if not rhs or rhs == ';':
                new_lines.append(line)
                continue
            # Rewrite as TRACE_VAR(var, expr)
            new_lines.append(f'{indent}TRACE_VAR({lhs}, {rhs});\n')
            modified = True

        if not modified:
            continue

        # Add trace_instr.h include if needed
        if not has_include:
            # Insert after last #include line, or at top
            insert_at = 0
            for i, line in enumerate(new_lines):
                if line.strip().startswith('#include'):
                    insert_at = i + 1
            new_lines.insert(insert_at, '#include "../include/trace_instr.h"\n')

        with open(cf, "w", encoding="utf-8") as f:
            f.writelines(new_lines)


def _gen_observed_fields_py() -> str:
    """Generate generated/observed_fields.py."""
    fields_repr = json.dumps(_BASIC_FIELDS)
    return (
        "# Auto-generated by 8m compiler  --  do not edit\n"
        "# Basic pipeline observable fields for snapshot_basic()\n"
        "\n"
        f"BASIC_FIELDS = {fields_repr}\n"
    )


# ==================================================================
# generated/repro_from_a.py
# ==================================================================

def _gen_repro_from_a_py() -> str:
    """Generate generated/repro_from_a.py -- A mismatch pool -> D directed tests."""
    return r'''"""
generated/repro_from_a.py -- Convert A mismatch pool into D/B/C directed test cases.

Usage (from verify.py):
    from generated.repro_from_a import make_repro_cases

    def scenario_D(ctx):
        ...
        # Replay A crash/mismatch pool as D directed tests:
        yield from make_repro_cases(ctx, scenario="D")

Or run standalone to inspect:  python generated/repro_from_a.py
"""

from __future__ import annotations

import json
import os
from typing import Any

from framework.scenario import TestCase


def _find_tb_dir() -> str:
    """Locate tb_project root from this file's location."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_a_mismatch_pool(path: str | None = None) -> list[dict]:
    """Read a_mismatch_pool.jsonl, return list of failure dicts.

    Args:
        path: Optional path to a_mismatch_pool.jsonl.  If None, searches
              reports/data/a_mismatch_pool.jsonl relative to tb_project root.

    Returns:
        List of mismatch dicts with keys: name, seed, packet_hex, config,
        expected, mismatches, error.
    """
    if path is None:
        path = os.path.join(_find_tb_dir(), "reports", "data",
                            "a_mismatch_pool.jsonl")
    results: list[dict] = []
    if not os.path.exists(path):
        return results
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                results.append(json.loads(line))
    return results


def _packet_hex_to_bytes(pkt_hex: str) -> bytes:
    """Convert hex string (optional spaces) to bytes."""
    clean = pkt_hex.replace(" ", "").replace("\n", "").replace("\r", "")
    if len(clean) % 2 != 0:
        clean = clean[:-1]  # truncate odd-length gracefully
    return bytes.fromhex(clean) if clean else b""


def _classify_failure(m: dict) -> str:
    """Return 'crash' or 'mismatch' based on mismatch dict."""
    error = m.get("error", "")
    mismatches = m.get("mismatches", [])
    if error and ("crash" in error.lower() or "access violation" in error.lower()
                  or "segfault" in error.lower()):
        return "crash"
    for mm in mismatches:
        if mm.get("field") == "crash":
            return "crash"
    return "mismatch"


def make_repro_cases(ctx: Any, scenario: str | list[str] = "D",
                     scenarios=None, path: str | None = None):
    """Yield TestCase objects from the A mismatch pool.

    Each generated case preserves:
      - original packet (hex -> bytes)
      - original config dict
      - original expected (if any)
      - original seed in tags
      - packet_signature from the failure record

    Args:
        ctx:      TestContext instance (from runner).
        scenario: "D" (default), "B", "C", or a list ["D","B"].
        scenarios: deprecated alias for scenario (backward compat).
        path:     Optional path to a_mismatch_pool.jsonl.

    Yields:
        TestCase objects ready for the runner.
    """
    pool = load_a_mismatch_pool(path)
    # Backward compat: if scenarios is given and scenario is default "D", use scenarios
    if scenarios is not None and scenario == "D":
        scenario = scenarios
    if isinstance(scenario, str):
        sc_list = [scenario]
    else:
        sc_list = list(scenario)

    for m in pool:
        name = m.get("name", "unknown")
        # Build a clean case name
        short_name = (name[len("A_seed_"):] if name.startswith("A_seed_")
                      else name)
        failure_type = _classify_failure(m)
        tags = ["repro", "from_A", failure_type]
        if m.get("seed") is not None:
            tags.append(f"orig_seed_{m['seed']}")

        pkt_hex = m.get("packet_hex", "")
        packet = _packet_hex_to_bytes(pkt_hex)
        config = m.get("config", {"registers": {}, "globals": {}, "tables": {}})
        expected = m.get("expected", None)

        description = (
            f"REPRO: {name} ({failure_type}) "
            f"error={m.get('error','') or m.get('mismatches',[])}"
        )
        sig = m.get("packet_signature", {})
        if sig:
            description += f" sig={{{sig.get('outer_ethertype','?')}/{sig.get('vlan_mode','?')}}}"

        for sc in sc_list:
            yield TestCase(
                name=f"{sc}_repro_A_{short_name}",
                scenario=sc,
                packet=packet,
                config=config,
                expected=expected,
                tags=tags,
                description=description[:256],
            )


# -- Standalone dump --
if __name__ == "__main__":
    pool = load_a_mismatch_pool()
    print(f"A mismatch pool: {len(pool)} entries")
    for i, m in enumerate(pool):
        print(f"  [{i+1}] {m.get('name','?')} seed={m.get('seed','?')} "
              f"error={m.get('error','') or m.get('mismatches',[])}")
        pkt = m.get("packet_hex", "")
        print(f"       packet_len={len(pkt)//2 if pkt else 0}")
        cfg = m.get("config", {})
        n_regs = len(cfg.get("registers", {}))
        n_globs = len(cfg.get("globals", {}))
        n_tbls = len(cfg.get("tables", {}))
        print(f"       config: {n_regs} registers, {n_globs} globals, {n_tbls} tables")
    print(f"\nTo replay as D directed tests, add to verify.py:")
    print(f"  from generated.repro_from_a import make_repro_cases")
    print(f'  yield from make_repro_cases(ctx, scenario="D")')
'''


# ==================================================================
# C bridge: tb_bridge.h
# ==================================================================


def _gen_tb_bridge_h() -> str:
    """Generate bridge/tb_bridge.h  --  C99 snapshot struct + API."""
    field_members = "\n".join(f"    int {f};" for f in _BASIC_FIELDS)

    return f"""/* Auto-generated by 8m compiler  --  do not edit */
#ifndef _TB_BRIDGE_H_
#define _TB_BRIDGE_H_

#include <stdint.h>

#ifdef __cplusplus
extern "C" {{
#endif

/* Snapshot of basic pipeline observables after forward_tick() */
typedef struct tb_snapshot_basic_t {{
{field_members}
}} tb_snapshot_basic_t;

/* Initialize DUT state (zero PacketByte, reset parser globals) */
void tb_init(void);

/* Inject one packet into the DUT and run forward_tick() */
void tb_process_packet(uint8_t *pkt, int len, int src_port);

/* Capture pipeline observables into out */
void tb_snapshot_basic(tb_snapshot_basic_t *out);

/* Generic config writer (32-bit): kind="register"|"global",
   name="DsPort.portVid"|"piDestPort", index=0 for scalar/singleton.
   Returns: 0=success, -1=unknown, -2=index<0, -3=index>=depth, -4=singleton index!=0 */
int tb_set_u32(const char *kind, const char *name, int index, uint32_t value);

/* Generic config writer (64-bit): for uint64_t globals and wide register fields.
   Same error codes as tb_set_u32. */
int tb_set_u64(const char *kind, const char *name, int index, uint64_t value);

/* C-level trace buffer access (from trace_instr.c TRACE_VAR instrumentation) */
int bridge_trace_count(void);
const char* bridge_trace_get_file(int idx);
int  bridge_trace_get_line(int idx);
const char* bridge_trace_get_func(int idx);
const char* bridge_trace_get_name(int idx);
uint64_t bridge_trace_get_old(int idx);
uint64_t bridge_trace_get_new(int idx);
void bridge_trace_clear(void);

/* C-level read event buffer access (from trace_instr.c TRACE_READ instrumentation) */
int bridge_trace_read_count(void);
const char* bridge_trace_read_get_file(int idx);
int  bridge_trace_read_get_line(int idx);
const char* bridge_trace_read_get_func(int idx);
const char* bridge_trace_read_get_name(int idx);
uint64_t bridge_trace_read_get_value(int idx);
void bridge_trace_read_clear(void);

#ifdef __cplusplus
}}
#endif

#endif /* _TB_BRIDGE_H_ */
"""


# ==================================================================
# C bridge: tb_bridge.c
# ==================================================================


def _gen_tb_bridge_c(config_schema: dict) -> str:
    """Generate bridge/tb_bridge.c -- bridge implementation with tb_set_u32.

    Reads parser globals (extern) and trace variables (g_trace_*) to fill
    the snapshot.  Generates dispatch for tb_set_u32 from config_schema.
    """
    # Map each basic field to its C accessor expression
    field_exprs = {
        "prIsIpv4":          "prIsIpv4",
        "prIsIpv6":          "prIsIpv6",
        "prIsArp":           "prIsArp",
        "prIsLoopDetection": "prIsLoopDetection",
        "prVlanId":          "prVlanId",
        "prExistVlan":       "prExistVlan",
        "prIpDscp":          "prIpDscp",
        "giTpid":            "g_trace_giTpid",
        "piPortVid":         "g_trace_piPortVid",
        "piAft":             "g_trace_piAft",
        "giVlanHit":         "g_trace_giVlanHit",
        "giVlanTagged":      "g_trace_giVlanTagged",
        "piDiscard":         "g_trace_piDiscard",
        "piBcast":           "g_trace_piBcast",
        "piMcast":           "g_trace_piMcast",
        "piBrgHit":          "g_trace_piBrgHit",
        "piFlooding":        "g_trace_piFlooding",
        "piFwdBmp":          "g_trace_piFwdBmp",
        "piPrior":           "piPrior",
        "giLrnHit":          "g_trace_giLrnHit",
        "giLrnNew":          "g_trace_giLrnNew",
        "giLruLrn":          "g_trace_giLruLrn",
        "piLrnDisable":      "g_trace_piLrnDisable",
        "enq_cnt":           "g_tb_enq",
    }

    snapshot_lines = []
    for f in _BASIC_FIELDS:
        expr = field_exprs.get(f, "0")
        snapshot_lines.append(f"    out->{f} = ({expr});")

    snapshot_body = "\n".join(snapshot_lines)

    # -- Build tb_set_u32 dispatch body (32-bit only) --
    dispatch_u32_lines = []
    # -- Build tb_set_u64 dispatch body (64-bit only) --
    dispatch_u64_lines = []

    # C keywords get __ prefix in struct
    _C_KW = {"static", "const", "volatile", "register", "auto", "extern", "typedef", "enum"}

    # Collect 64-bit global names to exclude from u32 dispatch
    u64_global_names = {g["name"] for g in config_schema.get("globals", []) if g.get("width", 32) > 32}

    for reg in config_schema.get("registers", []):
        name = reg["name"]
        table = reg["table"]
        field = reg["field"]
        indexed = reg.get("indexed", False)
        depth = reg.get("depth", 0)
        width = reg.get("width", 32)
        is_raw = reg.get("raw_word", False)
        c_field = f"__{field}" if field in _C_KW else field

        if width > 32 or (is_raw and field == "macAddr"):
            # 64-bit path
            dispatch_u64_lines.append(
                f'    if (strcmp(kind, "register") == 0 && strcmp(name, "{name}") == 0) {{'
            )
            if indexed:
                if depth > 0:
                    dispatch_u64_lines.append(f'        if (index < 0) return -2;')
                    dispatch_u64_lines.append(f'        if (index >= {depth}) return -3;')
                if is_raw and field == "macAddr":
                    dispatch_u64_lines.append(
                        f'        {table}_set_macAddr(&{table}_mem[index], 0, value); return 0;'
                    )
                else:
                    dispatch_u64_lines.append(
                        f'        {table}_mem[index].{c_field} = value; return 0;'
                    )
            else:
                dispatch_u64_lines.append(f'        if (index != 0) return -4;')
                dispatch_u64_lines.append(
                    f'        {table}.{c_field} = value; return 0;'
                )
            dispatch_u64_lines.append('    }')
        else:
            # 32-bit path
            dispatch_u32_lines.append(
                f'    if (strcmp(kind, "register") == 0 && strcmp(name, "{name}") == 0) {{'
            )
            if indexed:
                if depth > 0:
                    dispatch_u32_lines.append(f'        if (index < 0) return -2;')
                    dispatch_u32_lines.append(f'        if (index >= {depth}) return -3;')
                if is_raw and field == "fid":
                    dispatch_u32_lines.append(
                        f'        {table}_set_fid(&{table}_mem[index], 0, (uint16_t)(value & 0xFFF)); return 0;'
                    )
                else:
                    dispatch_u32_lines.append(
                        f'        {table}_mem[index].{c_field} = (uint32_t)(value); return 0;'
                    )
            else:
                dispatch_u32_lines.append(f'        if (index != 0) return -4;')
                dispatch_u32_lines.append(
                    f'        {table}.{c_field} = (uint32_t)(value); return 0;'
                )
            dispatch_u32_lines.append('    }')

    # Global setters: split by width
    for g in config_schema.get("globals", []):
        gname = g["name"]
        gwidth = g.get("width", 32)
        if gwidth > 32:
            # 64-bit global
            dispatch_u64_lines.append(
                f'    if (strcmp(kind, "global") == 0 && strcmp(name, "{gname}") == 0) {{'
            )
            dispatch_u64_lines.append(f'        if (index != 0) return -4;')
            dispatch_u64_lines.append(f'        {gname} = value; return 0;')
            dispatch_u64_lines.append('    }')
        else:
            # 32-bit global
            dispatch_u32_lines.append(
                f'    if (strcmp(kind, "global") == 0 && strcmp(name, "{gname}") == 0) {{'
            )
            dispatch_u32_lines.append(f'        if (index != 0) return -4;')
            dispatch_u32_lines.append(f'        {gname} = (uint32_t)(value); return 0;')
            dispatch_u32_lines.append('    }')

    dispatch_u32_body = "\n".join(dispatch_u32_lines) if dispatch_u32_lines else "    (void)kind; (void)name; (void)index; (void)value;"
    dispatch_u64_body = "\n".join(dispatch_u64_lines) if dispatch_u64_lines else "    (void)kind; (void)name; (void)index; (void)value;"

    return f"""/* Auto-generated by 8m compiler  --  do not edit */
#include "tb_bridge.h"

#include <string.h>

/* -- c_project headers (include path provided by Makefile) -- */
#include "8m_runtime.h"
#include "8m_globals_extern.h"
#include "8m_trace_extern.h"
#include "reg_drv_tinyReg.h"

/* -- Forward declarations from c_project -- */
void forward_tick(void);

/* -- Global packet buffer (required by c_project; defined here) -- */
uint8_t PacketByte[512];

/* -- Private counters -- */
static int g_tb_enq;

/* -- Override weak symbols from 8m_common.c -- */
void enqueue_packet(void *pkt, int len) {{
    (void)pkt; (void)len;
    g_tb_enq++;
}}

void send_packet(void *pkt, int len) {{
    (void)pkt; (void)len;
    /* no-op: egress handled by snapshot observation */
}}

/* -- Parser globals reset (inlined  --  no dependency on switch_api_gen) -- */
static void _tb_reset_parser_globals(void) {{
    prExistVlan = 0;
    prIpDa = 0;
    prIpDscp = 0;
    prIpSa = 0;
    prIsArp = 0;
    prIsIpv4 = 0;
    prIsIpv6 = 0;
    prIsLoopDetection = 0;
    prLoopTtl = 0;
    prMacDa = 0;
    prMacSa = 0;
    prVlanId = 0;
    prVlanPrior = 0;
}}

/* -- Public API -- */

void tb_init(void) {{
    memset(PacketByte, 0, sizeof(PacketByte));
    g_tb_enq = 0;
    _tb_reset_parser_globals();
}}

void tb_process_packet(uint8_t *pkt, int len, int src_port) {{
    g_tb_enq = 0;
    if (len > (int)sizeof(PacketByte)) {{
        len = (int)sizeof(PacketByte);
    }}
    memcpy(PacketByte, pkt, (size_t)len);
    piSrcPort = (uint32_t)src_port;
    piPktLength = (uint32_t)len;
    _tb_reset_parser_globals();
    forward_tick();
}}

void tb_snapshot_basic(tb_snapshot_basic_t *out) {{
    if (!out) return;
{snapshot_body}
}}

/* -- Generic config writer -- */

int tb_set_u32(const char *kind, const char *name, int index, uint32_t value) {{
    if (!kind || !name) return -1;
{dispatch_u32_body}
    return -1;  /* unknown kind/name */
}}

/* -- 64-bit config writer -- */

int tb_set_u64(const char *kind, const char *name, int index, uint64_t value) {{
    if (!kind || !name) return -1;
{dispatch_u64_body}
    return -1;  /* unknown kind/name */
}}

/* -- C-level trace buffer access (delegates to trace_instr.c) -- */

#include "trace_instr.h"

int bridge_trace_count(void)               {{ return tb_trace_count(); }}
const char* bridge_trace_get_file(int i)   {{ return tb_trace_get_file(i); }}
int  bridge_trace_get_line(int i)           {{ return tb_trace_get_line(i); }}
const char* bridge_trace_get_func(int i)   {{ return tb_trace_get_func(i); }}
const char* bridge_trace_get_name(int i)   {{ return tb_trace_get_name(i); }}
uint64_t bridge_trace_get_old(int i)        {{ return tb_trace_get_old(i); }}
uint64_t bridge_trace_get_new(int i)        {{ return tb_trace_get_new(i); }}
void bridge_trace_clear(void)              {{ tb_trace_clear(); }}

/* -- C-level read event buffer access (delegates to trace_instr.c) -- */
int bridge_trace_read_count(void)               {{ return tb_trace_read_count(); }}
const char* bridge_trace_read_get_file(int i)   {{ return tb_trace_read_get_file(i); }}
int  bridge_trace_read_get_line(int i)           {{ return tb_trace_read_get_line(i); }}
const char* bridge_trace_read_get_func(int i)   {{ return tb_trace_read_get_func(i); }}
const char* bridge_trace_read_get_name(int i)   {{ return tb_trace_read_get_name(i); }}
uint64_t bridge_trace_read_get_value(int i)      {{ return tb_trace_read_get_value(i); }}
void bridge_trace_read_clear(void)              {{ tb_trace_read_clear(); }}
"""


# ==================================================================
# Python: dut_wrapper.py
# ==================================================================


def _gen_dut_wrapper_py() -> str:
    """Generate bridge/dut_wrapper.py  --  ctypes wrapper for libtb_dut.so."""
    # Build ctypes field list
    ctypes_fields = "\n".join(
        f'        ("{f}", ctypes.c_int),' for f in _BASIC_FIELDS
    )

    return ('''"""
bridge/dut_wrapper.py  --  ctypes wrapper for libtb_dut.so.
Auto-generated by 8m compiler  --  do not edit.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys


# -- Resolve paths --
_BRIDGE_DIR = os.path.dirname(os.path.abspath(__file__))
_TB_DIR = os.path.dirname(_BRIDGE_DIR)
_SCHEMA_PATH = os.path.join(_BRIDGE_DIR, "tb_schema.json")


def _load_schema():
    """Load tb_schema.json."""
    with open(_SCHEMA_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


_schema = _load_schema()
_ENTRY_POINTS = _schema["entry_points"]
_BASIC_FIELDS = _schema["basic_fields"]


class TbSnapshotBasic(ctypes.Structure):
    """C tb_snapshot_basic_t mirror."""
    _fields_ = [@F@
    ]


class DUTWrapper:
    """Minimal ctypes wrapper around libtb_dut.so.

    Usage:
        dut = DUTWrapper()
        dut.init()
        dut.process_packet(raw_bytes, src_port=0)
        snap = dut.snapshot_basic()
        print(snap["prIsIpv4"])
    """

    def __init__(self, lib_path: str | None = None):
        if lib_path is None:
            lib_path = os.path.join(_TB_DIR, _schema["dut"]["shared_library"])
        if not os.path.exists(lib_path):
            raise FileNotFoundError(
                "Shared library not found: " + repr(lib_path) + "\\n"
                "  Run 'make lib' in " + repr(_TB_DIR) + " first."
            )
        self._lib = ctypes.CDLL(lib_path)

        # -- Signatures --
        self._lib.tb_init.argtypes = []
        self._lib.tb_init.restype = None

        self._lib.tb_process_packet.argtypes = [
            ctypes.POINTER(ctypes.c_uint8),
            ctypes.c_int,
            ctypes.c_int,
        ]
        self._lib.tb_process_packet.restype = None

        self._lib.tb_snapshot_basic.argtypes = [
            ctypes.POINTER(TbSnapshotBasic),
        ]
        self._lib.tb_snapshot_basic.restype = None

        self._lib.tb_set_u32.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        self._lib.tb_set_u32.restype = ctypes.c_int

        self._lib.tb_set_u64.argtypes = [
            ctypes.c_char_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_uint64,
        ]
        self._lib.tb_set_u64.restype = ctypes.c_int

        self._lib.bridge_trace_count.argtypes = []
        self._lib.bridge_trace_count.restype = ctypes.c_int
        self._lib.bridge_trace_get_file.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_get_file.restype = ctypes.c_char_p
        self._lib.bridge_trace_get_line.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_get_line.restype = ctypes.c_int
        self._lib.bridge_trace_get_func.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_get_func.restype = ctypes.c_char_p
        self._lib.bridge_trace_get_name.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_get_name.restype = ctypes.c_char_p
        self._lib.bridge_trace_get_old.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_get_old.restype = ctypes.c_uint64
        self._lib.bridge_trace_get_new.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_get_new.restype = ctypes.c_uint64
        self._lib.bridge_trace_clear.argtypes = []
        self._lib.bridge_trace_clear.restype = None

        # Read event API
        self._lib.bridge_trace_read_count.argtypes = []
        self._lib.bridge_trace_read_count.restype = ctypes.c_int
        self._lib.bridge_trace_read_get_name.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_read_get_name.restype = ctypes.c_char_p
        self._lib.bridge_trace_read_get_value.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_read_get_value.restype = ctypes.c_uint64
        self._lib.bridge_trace_read_get_file.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_read_get_file.restype = ctypes.c_char_p
        self._lib.bridge_trace_read_get_line.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_read_get_line.restype = ctypes.c_int
        self._lib.bridge_trace_read_get_func.argtypes = [ctypes.c_int]
        self._lib.bridge_trace_read_get_func.restype = ctypes.c_char_p
        self._lib.bridge_trace_read_clear.argtypes = []
        self._lib.bridge_trace_read_clear.restype = None

    def init(self) -> None:
        """Reset DUT to initial state."""
        self._lib.tb_init()

    def process_packet(self, pkt: bytes, src_port: int = 0) -> None:
        """Inject a raw Ethernet frame and run forward_tick()."""
        buf = (ctypes.c_uint8 * len(pkt))(*pkt)
        self._lib.tb_process_packet(buf, len(pkt), src_port)

    def set_u32(self, kind: str, name: str, value: int, index: int = 0) -> None:
        """Write a uint32 config value to the DUT.

        Args:
            kind:  "register" or "global"
            name:  e.g. "DsPort.portVid" or "piDestPort"
            value: the value to write
            index: array index (0 for scalar)

        Raises RuntimeError if the C bridge returns non-zero.
        """
        rc = self._lib.tb_set_u32(
            kind.encode("utf-8"),
            name.encode("utf-8"),
            index,
            value,
        )
        if rc != 0:
            raise RuntimeError(
                "tb_set_u32 failed: kind=" + repr(kind) + " name=" + repr(name) +
                " index=" + str(index) + " value=" + str(value) + " rc=" + str(rc)
            )

    def set_u64(self, kind: str, name: str, value: int, index: int = 0) -> None:
        """Write a uint64 config value to the DUT.

        Args:
            kind:  "register" or "global"
            name:  e.g. "prMacDa" or "DsMacKey.macAddr"
            value: the 64-bit value to write
            index: array index (0 for scalar)

        Raises RuntimeError if the C bridge returns non-zero.
        """
        rc = self._lib.tb_set_u64(
            kind.encode("utf-8"),
            name.encode("utf-8"),
            index,
            ctypes.c_uint64(value),
        )
        if rc != 0:
            raise RuntimeError(
                "tb_set_u64 failed: kind=" + repr(kind) + " name=" + repr(name) +
                " index=" + str(index) + " value=0x" + format(value, "016X") + " rc=" + str(rc)
            )

    def trace_count(self) -> int:
        """Return number of C-level trace events captured."""
        return self._lib.bridge_trace_count()

    def trace_get_source(self, idx: int) -> dict | None:
        """Return C-level trace event at index idx, or None if out of bounds."""
        if idx < 0 or idx >= self.trace_count():
            return None
        return {
            "file": self._lib.bridge_trace_get_file(idx).decode("utf-8", errors="replace"),
            "line": self._lib.bridge_trace_get_line(idx),
            "func": self._lib.bridge_trace_get_func(idx).decode("utf-8", errors="replace"),
            "name": self._lib.bridge_trace_get_name(idx).decode("utf-8", errors="replace"),
            "old":  self._lib.bridge_trace_get_old(idx),
            "new":  self._lib.bridge_trace_get_new(idx),
        }

    def trace_clear(self) -> None:
        """Clear the C-level trace buffer."""
        self._lib.bridge_trace_clear()

    # -- Read event API --
    def trace_read_count(self) -> int:
        return self._lib.bridge_trace_read_count()

    def trace_read_get_name(self, idx: int) -> str | None:
        if idx < 0 or idx >= self.trace_read_count():
            return None
        return self._lib.bridge_trace_read_get_name(idx).decode("utf-8", errors="replace")

    def trace_read_get_value(self, idx: int) -> int:
        return self._lib.bridge_trace_read_get_value(idx)

    def trace_read_get_file(self, idx: int) -> str:
        return self._lib.bridge_trace_read_get_file(idx).decode("utf-8", errors="replace")

    def trace_read_get_line(self, idx: int) -> int:
        return self._lib.bridge_trace_read_get_line(idx)

    def trace_read_get_func(self, idx: int) -> str:
        return self._lib.bridge_trace_read_get_func(idx).decode("utf-8", errors="replace")

    def trace_read_clear(self) -> None:
        self._lib.bridge_trace_read_clear()

    def snapshot_basic(self) -> dict:
        """Return basic pipeline observables as a dict."""
        snap = TbSnapshotBasic()
        self._lib.tb_snapshot_basic(ctypes.byref(snap))
        result = dict()
        for f in _BASIC_FIELDS:
            result[f] = getattr(snap, f)
        return result
'''.replace("@F@", ctypes_fields))


# ==================================================================
# verify.py (updated  --  loads lib, sends demo packet, prints snapshot)
# ==================================================================


def _gen_verify_py() -> str:
    """Generate verify.py -- test entry point using ABCD runner."""
    return r'''"""
verify.py -- 8m L2 Switch Testbench Entry Point
===============================================
EDIT THE FOUR SCENARIO FUNCTIONS BELOW to control:
  - Packet templates (DA, SA, VLAN, EtherType, payload, ...)
  - CPU register configuration (LoopDetectCtl, StormCfgCtl, L2AgingCtl, ...)
  - Traffic patterns (unicast flood, known MAC, multicast, broadcast, ...)

Do NOT edit framework/ or bridge/ modules -- those are auto-generated.

FORMAL ABCD SEMANTICS:
           Random Packet    Fixed/Specific Packet
Random Cfg     A                  B
Fixed Cfg      C                  D

The default scenario functions below are SMOKE PLACEHOLDERS.
Replace them with real multi-seed / multi-packet tests for production use.

A-coverage reports (reports/data/a_coverage.json, reports/html/a_coverage.html)
only collect data from scenario A cases.
"""

from __future__ import annotations

from framework.runner import run, TestContext
from framework.scenario import TestCase


# ==================================================================
# Scenario A: random config + IPv4 unicast
# ==================================================================

def scenario_A(ctx: TestContext):
    """A = random config + random packet (coverage-driven).

    Two-phase generation:
      Phase 1 (directed): cover missing packet combos from a_uncovered.json
      Phase 2 (random):   structured random to explore remaining space

    If a_uncovered.json exists, reads uncovered_packet_combos and generates
    directed packets for each missing combo before falling back to random.
    Otherwise uses a built-in default directed pool for key combos.

    Number of seeds controlled by A_MAX_SEEDS env var (default 160).
    Set A_MAX_SEEDS=1 for quick smoke, or =300 for full coverage.
    """
    import os as _os
    import json as _json
    import random as _random_mod

    max_seeds = int(_os.environ.get("A_MAX_SEEDS", "160"))
    _reports_dir = _os.path.join(_os.path.dirname(__file__), "reports", "data")
    _uncovered_path = _os.path.join(_reports_dir, "a_uncovered.json")

    # ================================================================
    # Core helpers
    # ================================================================
    def _combo_to_family(dims: dict) -> str:
        inner = dims.get("inner_ethertype", "")
        outer = dims.get("outer_ethertype", "")
        etype = inner if inner and inner != "none" else outer
        fm = {"0x0800":"ipv4","0x0806":"arp","0x86DD":"ipv6","0x8899":"loop"}
        return fm.get(etype, "unknown")

    def _combo_key(dims: dict) -> tuple:
        """Deterministic, hashable key for dedup across stages."""
        return (
            dims.get("vlan_mode","untagged"),
            dims.get("outer_ethertype",""),
            dims.get("inner_ethertype","none"),
            dims.get("dmac_type","unicast"),
            dims.get("dscp_bin","n/a"),
            dims.get("vid_bin","none"),
            dims.get("len_bin","eq_64"),
        )

    _seen_keys: set[tuple] = set()

    def _combo_to_packet(dims: dict, pkt_factory, seed: int):
        """Build an Ethernet frame matching combo dimensions.
        Returns (packet_bytes, tags_list, name_suffix)."""
        rng = _random_mod.Random(seed)
        family = _combo_to_family(dims)
        dmac_type = dims.get("dmac_type","unicast")
        vlan_mode = dims.get("vlan_mode","untagged")
        vid_bin = dims.get("vid_bin","none")
        len_bin = dims.get("len_bin","eq_64")
        dscp_bin = dims.get("dscp_bin","n/a")

        if dmac_type == "broadcast":     dmac = pkt_factory.mac_broadcast()
        elif dmac_type == "multicast":   dmac = pkt_factory._random_mac_multicast(rng)
        else:                            dmac = pkt_factory._random_mac_unicast(rng)
        smac = pkt_factory._random_mac_unicast(rng)

        tagged = (vlan_mode == "tagged"); tpid = 0x8100
        vid = {"vid_0":0,"vid_1":1,"vid_4095":4095}.get(vid_bin,
              rng.randint(2,4094) if vid_bin=="vid_normal" else 0)

        _voh = 4 if tagged else 0; _ehb = 14
        if len_bin == "lt_64":     target_len = rng.randint(40,63)
        elif len_bin == "gt_64":   target_len = rng.choice([96,128,200])
        else:                      target_len = 64
        min_len = target_len

        dscp = {"dscp_0":0,"dscp_nonzero":rng.randint(1,15),"dscp_high":rng.randint(32,63)}.get(dscp_bin,0)

        if family == "ipv4":
            pkt = pkt_factory.build_ipv4_frame(dmac,smac,dscp=dscp,ttl=64,
                payload_len=max(0,target_len-_ehb-_voh-20),
                tagged=tagged,vid=vid,tpid=tpid,min_len=min_len)
        elif family == "arp":
            pkt = pkt_factory.build_arp_frame(dmac,smac,tagged=tagged,vid=vid,tpid=tpid,min_len=min_len)
        elif family == "ipv6":
            pkt = pkt_factory.build_ipv6_frame(dmac,smac,tagged=tagged,vid=vid,tpid=tpid,min_len=min_len)
        elif family == "loop":
            pkt = pkt_factory.build_loop_frame(dmac,smac,ttl=rng.randint(0,15),
                tagged=tagged,vid=vid,tpid=tpid,min_len=min_len)
        else:
            # Use dims' outer/inner ethertype for deterministic coverage
            u_et_hex = dims.get("inner_ethertype","") if tagged else dims.get("outer_ethertype","")
            try: u_etype = int(u_et_hex, 16) if u_et_hex.startswith("0x") else 0x88B5
            except (ValueError, AttributeError): u_etype = 0x88B5
            pkt = pkt_factory.build_unknown_frame(dmac,smac,ethertype=u_etype,
                tagged=tagged,vid=vid,tpid=tpid,min_len=min_len)

        tags = ["A", family, "tagged" if tagged else "untagged", dmac_type, vid_bin]
        if family == "ipv4": tags.append(dscp_bin)
        tags.append(len_bin)

        np = [family, "tagged" if tagged else "untagged"]
        if family == "ipv4": np.append(dscp_bin)
        np.extend([vid_bin, dmac_type, len_bin])
        return pkt, tags, "_".join(np)

    # ================================================================
    # Cross-config override helpers
    # ================================================================
    # Per-row counter for deterministic bit toggling (mutable dict, no global needed)
    _cross_row_cnt: dict[str, int] = {}

    def _packet_cross_row_from_dims(dims: dict) -> str:
        """Map combo dims to cross-coverage row key."""
        family = _combo_to_family(dims)
        vlan = dims.get("vlan_mode", "untagged")
        if family in ("ipv6", "loop", "unknown"):
            fm = {"ipv6": "IPv6", "loop": "Loop", "unknown": "Unknown"}[family]
            return f"{fm} + any"
        proto = "IPv4" if family == "ipv4" else "ARP"
        tag = "tagged" if vlan == "tagged" else "untagged"
        return f"{proto} + {tag}"

    def _packet_cross_row_from_tags(tags: list, meta: dict = None) -> str:
        """Map tags/meta to cross-coverage row key."""
        if meta:
            family = meta.get("family", "")
            vlan = "tagged" if meta.get("tagged") else "untagged"
        else:
            family = ""
            vlan = "untagged"
            for t in tags:
                if t in ("ipv4", "arp", "ipv6", "loop", "unknown"):
                    family = t
                elif t in ("tagged", "untagged"):
                    vlan = t
        if family in ("ipv6", "loop", "unknown"):
            fm = {"ipv6": "IPv6", "loop": "Loop", "unknown": "Unknown"}[family]
            return f"{fm} + any"
        if family == "ipv4":
            return f"IPv4 + {vlan}"
        if family == "arp":
            return f"ARP + {vlan}"
        return "Unknown + any"

    def _apply_cross_config_overrides(cfg: dict, case_idx: int, row_key: str) -> dict:
        """Deterministically override ipDscpEn / LoopDetectCtl.en / L2LearnCtl.lruEn
        using per-row cycling counter with phase offsets to guarantee 0/1 coverage
        for ALL rows even with as few as 2 cases per row."""
        cnt = _cross_row_cnt.get(row_key, 0)
        _cross_row_cnt[row_key] = cnt + 1

        # Phase-offset cycling: each bit toggles with different starting phase.
        # With just 2 cases per row, all three bits see both 0 and 1.
        ipDscpEn = (cnt + 0) % 2
        loopEn = (cnt + 1) % 2
        lruEn = (cnt + 2) % 2

        if "registers" not in cfg:
            cfg["registers"] = {}
        regs = cfg["registers"]
        regs["PriorAssignCtl.ipDscpEn"] = ipDscpEn
        regs["LoopDetectCtl.en"] = loopEn
        regs["L2LearnCtl.lruEn"] = lruEn
        return cfg

    def _emit_a_case(ctx, dims: dict, seed: int, kind: str):
        """Emit a single A case with proper kind prefix in name and tags."""
        pkt, tags, suffix = _combo_to_packet(dims, ctx.pkt, seed)
        tags = ["A", kind] + tags[1:]  # replace family-as-second with kind
        name = f"A_{kind}_{suffix}_seed{seed}"
        cfg = ctx.cfg.random_full(seed)
        row_key = _packet_cross_row_from_dims(dims)
        cfg = _apply_cross_config_overrides(cfg, seed, row_key)
        yield ctx.case(name=name, scenario="A", packet=pkt,
                        config=cfg, seed=seed, tags=tags)

    def _add_target_once(targets: list[dict], dims: dict) -> bool:
        """Add dims to targets if its combo_key hasn't been seen. Returns True if added."""
        ck = _combo_key(dims)
        if ck in _seen_keys:
            return False
        _seen_keys.add(ck)
        targets.append(dims)
        return True

    # ================================================================
    # Stage 1: required basis targets (~14, compressed coverage)
    # ================================================================
    def _build_required_basis_targets() -> list[dict]:
        """Deterministic compact set covering all basic dimensions in ~14 cases."""
        t: list[dict] = []
        # Each line: (family, vlan, dmac, vid, len, dscp) — covers multiple bins
        specs = [
            # untagged, all 5 families × different dmac/len combos
            ("ipv4","untagged","unicast",   "none","lt_64","dscp_0"),
            ("ipv4","untagged","multicast", "none","eq_64","dscp_nonzero"),
            ("ipv4","untagged","broadcast", "none","gt_64","dscp_high"),
            ("arp", "untagged","unicast",   "none","eq_64","n/a"),
            ("arp", "untagged","broadcast", "none","lt_64","n/a"),
            ("ipv6","untagged","multicast", "none","gt_64","n/a"),
            ("ipv6","untagged","broadcast", "none","lt_64","n/a"),
            ("loop","untagged","unicast",   "none","gt_64","n/a"),
            ("loop","untagged","broadcast", "none","eq_64","n/a"),
            ("unknown","untagged","multicast","none","lt_64","n/a"),
            ("unknown","untagged","broadcast","none","eq_64","n/a"),
            # tagged, covering all vid bins + remaining families
            ("ipv4","tagged","broadcast","vid_0",    "lt_64","dscp_0"),
            ("ipv4","tagged","unicast",  "vid_1",    "eq_64","dscp_nonzero"),
            ("ipv4","tagged","multicast","vid_4095", "gt_64","dscp_high"),
            ("arp", "tagged","broadcast","vid_normal","eq_64","n/a"),
            ("arp", "tagged","unicast",  "vid_0",    "lt_64","n/a"),
            ("ipv6","tagged","multicast","vid_1",    "gt_64","n/a"),
            ("ipv6","tagged","broadcast","vid_normal","lt_64","n/a"),
            ("loop","tagged","unicast",  "vid_4095", "eq_64","n/a"),
            ("loop","tagged","broadcast","vid_0",    "gt_64","n/a"),
            ("unknown","tagged","multicast","vid_1", "lt_64","n/a"),
            ("unknown","tagged","broadcast","vid_normal","eq_64","n/a"),
        ]
        _fe = {"ipv4":"0x0800","arp":"0x0806","ipv6":"0x86DD","loop":"0x8899","unknown":"0x88B5"}
        for fam, vlan, dmac, vidb, lenb, dscpb in specs:
            inner = _fe[fam] if vlan=="tagged" else "none"
            outer = "0x8100" if vlan=="tagged" else _fe[fam]
            _add_target_once(t, {"outer_ethertype":outer,"vlan_mode":vlan,
                "inner_ethertype":inner,"dmac_type":dmac,"vid_bin":vidb,
                "len_bin":lenb,"dscp_bin":dscpb})
        return t

    # ================================================================
    # Stage 2: required combo targets (high-value, ~70 entries)
    # ================================================================
    def _build_required_combo_targets(target_cnt: int) -> list[dict]:
        """Build deterministic high-value combos covering all families × dmac × vlan × vid × len × dscp."""
        t: list[dict] = []
        families = ["ipv4","arp","ipv6","loop","unknown"]
        fe = {"ipv4":"0x0800","arp":"0x0806","ipv6":"0x86DD","loop":"0x8899","unknown":"0x88B5"}
        vids = ["vid_0","vid_1","vid_normal","vid_4095"]
        lens = ["lt_64","eq_64","gt_64"]
        dscps = ["dscp_0","dscp_nonzero","dscp_high"]
        dmacs = ["broadcast","multicast","unicast"]
        vlans = [("tagged","0x8100"), ("untagged",None)]

        for fam in families:
            dlist = dscps if fam=="ipv4" else ["n/a"]
            for vlan_mode, vlan_outer in vlans:
                for dmac in dmacs:
                    vlist = vids if vlan_mode=="tagged" else ["none"]
                    for vidb in vlist:
                        for dscp in dlist:
                            for lenb in lens:
                                if len(t) >= target_cnt: return t
                                inner = fe[fam] if vlan_mode=="tagged" else "none"
                                outer = "0x8100" if vlan_mode=="tagged" else fe[fam]
                                _add_target_once(t, {
                                    "outer_ethertype":outer,"vlan_mode":vlan_mode,
                                    "inner_ethertype":inner,"dmac_type":dmac,
                                    "vid_bin":vidb,"len_bin":lenb,"dscp_bin":dscp})
        return t

    # ================================================================
    # Load missing combos from uncovered report
    # ================================================================
    _missing_combos: list[dict] = []
    if _os.path.exists(_uncovered_path):
        try:
            with open(_uncovered_path, "r", encoding="utf-8") as f:
                raw = _json.load(f).get("uncovered_packet_combos", [])
            for c in raw:
                if isinstance(c, str):
                    c = _json.loads(c)
                if isinstance(c, dict) and c not in _missing_combos:
                    _missing_combos.append(c)
        except Exception:
            pass

    def _balanced_select(targets: list[dict], budget: int) -> list[dict]:
        """Round-robin select across (family, vlan, dmac, len) buckets."""
        if budget <= 0 or not targets: return []
        buckets: dict[tuple,list[dict]] = {}
        for t in targets:
            k = (_combo_to_family(t), t.get("vlan_mode","u"), t.get("dmac_type","u"), t.get("len_bin","e"))
            buckets.setdefault(k,[]).append(t)
        sel: list[dict] = []
        bkeys = list(buckets.keys()); ptrs = {k:0 for k in bkeys}
        while len(sel) < budget and bkeys:
            added = False
            for k in bkeys:
                if ptrs[k] < len(buckets[k]):
                    sel.append(buckets[k][ptrs[k]]); ptrs[k] += 1; added = True
                    if len(sel) >= budget: break
            if not added: break
        return sel

    # ================================================================
    # Three-stage deterministic coverage scheduling
    # ================================================================
    _stage1 = _build_required_basis_targets()
    # Stage 2: cover as many required combos as possible, leave ~10 for Stage 3
    _stage2_budget = max(0, max_seeds - len(_stage1) - max(8, max_seeds // 20))
    _stage2 = _build_required_combo_targets(_stage2_budget)
    _stage3_budget = max_seeds - len(_stage1) - len(_stage2)

    # Stage 3: fill from missing combos (balanced) then random
    _stage3: list[dict] = []
    if _missing_combos and _stage3_budget > 0:
        for dims in _balanced_select(_missing_combos, _stage3_budget):
            if len(_stage3) >= _stage3_budget: break
            if _combo_key(dims) not in _seen_keys:
                _seen_keys.add(_combo_key(dims))
                _stage3.append(dims)
    # Pad with random_structured if not enough Stage3
    _stage3_random_cnt = _stage3_budget - len(_stage3)

    _seed = 0

    # Emit Stage 1
    for dims in _stage1:
        yield from _emit_a_case(ctx, dims, _seed, "basis")
        _seed += 1

    # Emit Stage 2
    for dims in _stage2:
        yield from _emit_a_case(ctx, dims, _seed, "reqcombo")
        _seed += 1

    # Emit Stage 3: missing combos
    for dims in _stage3:
        yield from _emit_a_case(ctx, dims, _seed, "directed")
        _seed += 1

    # Emit Stage 3 remainder: structured random
    for i in range(_stage3_random_cnt):
        pkt, meta = ctx.pkt.random_structured(_seed)
        tags = ["A","random"] + meta.get("tags",["A"])[1:]
        np = ["A","random",meta.get("family","r"),
              "tagged" if meta.get("tagged") else "untagged"]
        if meta.get("family")=="ipv4": np.append(meta.get("dscp_bin",""))
        np.append(meta.get("vid_bin","")); np.append(meta.get("dmac_type",""))
        np.append(f"seed{_seed}")
        cfg = ctx.cfg.random_full(_seed)
        row_key = _packet_cross_row_from_tags(tags, meta)
        cfg = _apply_cross_config_overrides(cfg, _seed, row_key)
        yield ctx.case(name="_".join(np), scenario="A", packet=pkt,
                        config=cfg, seed=_seed, tags=tags)
        _seed += 1


# ==================================================================
# Scenario B: random config + fixed packet
# ==================================================================

def scenario_B(ctx: TestContext):
    """B = random config + fixed/specific packet.

    Fixed packet, multiple random configs.
    Used for output clustering and config-difference analysis.
    Number of seeds controlled by B_MAX_SEEDS env var, default 64.
    """
    import os as _os

    max_seeds = int(_os.environ.get("B_MAX_SEEDS", "64"))

    fixed_pkt = ctx.pkt.ipv4_unicast()

    for seed in range(max_seeds):
        cfg = ctx.cfg.random_full(seed + 10000)

        yield TestCase(
            name=f"B_ipv4_unicast_cfg_seed{seed}",
            scenario="B",
            packet=fixed_pkt,
            config=cfg,
            seed=seed,
            tags=["B", "fixed_packet", "random_config", "ipv4", "unicast"],
            description="Random config + fixed IPv4 unicast packet",
        )


# ==================================================================
# Scenario C: fixed config + varied packet
# ==================================================================

def scenario_C(ctx: TestContext):
    """C = fixed/specific config + random/varied packet.

    Fixed config, multiple packet variants.
    Used for packet-difference analysis.
    Number of seeds controlled by C_MAX_SEEDS env var, default 64.
    """
    import os as _os

    max_seeds = int(_os.environ.get("C_MAX_SEEDS", "64"))

    fixed_cfg = ctx.cfg.fixed_default()

    for seed in range(max_seeds):
        pkt, meta = ctx.pkt.random_structured(seed + 20000)

        yield TestCase(
            name=f"C_fixed_cfg_pkt_seed{seed}",
            scenario="C",
            packet=pkt,
            config=fixed_cfg,
            seed=seed,
            tags=["C", "fixed_config", "random_packet"],
            description="Fixed config + varied packet",
        )


# ==================================================================
# Scenario D: fixed config + expected checks + register write demo
# ==================================================================

def scenario_D(ctx: TestContext):
    """Default smoke placeholder for D.

    Formal D means: FIXED/SPECIFIC config + FIXED/SPECIFIC packet.
    Demonstrates indexed register, singleton, 64-bit global writes.
    """
    cfg = ctx.cfg.fixed_default()

    # Indexed register: port 0 VID = 100
    cfg["registers"]["DsPort.portVid"] = {"0": 100}

    # Singleton register: disable loop detect + storm control
    cfg["registers"]["LoopDetectCtl.en"] = 0
    cfg["registers"]["StormCfgCtl.enable"] = 0

    # Global: source port
    cfg["globals"]["piSrcPort"] = 0

    # 64-bit global: MAC addresses (may be overwritten by parser, just demo write)
    cfg["globals"]["prMacDa"] = 0x001122334455
    cfg["globals"]["prMacSa"] = 0x00AABBCCDDEE

    yield TestCase(
        name="D_expected_ipv4",
        scenario="D",
        packet=ctx.pkt.ipv4_unicast(),
        config=cfg,
        expected={
            "prIsIpv4": 1,
            "giTpid": 0x0800,
        },
        tags=["smoke", "ipv4", "expected", "config"],
        description="Config write (indexed+singleton+64bit) + IPv4, checks prIsIpv4 and giTpid",
    )

    # NOTE: More examples (table format, DsMacKey) are documented in README.md.
    # To test invalid config names or index out-of-bounds, add a case here
    # and check reports/data/failures.jsonl after running.

    # ---- A failure replay ----
    # Uncomment to replay A mismatch/crash pool as D directed tests:
    # from generated.repro_from_a import make_repro_cases
    # yield from make_repro_cases(ctx, scenario="D")


# ==================================================================
# Main: hand off to the runner
# ==================================================================

if __name__ == "__main__":
    import sys
    scenarios = {
        "A": scenario_A,
        "B": scenario_B,
        "C": scenario_C,
        "D": scenario_D,
    }
    sys.exit(run(scenarios))
'''


# ==================================================================
# framework/__init__.py
# ==================================================================


def _gen_framework_init_py() -> str:
    """Generate framework/__init__.py."""
    return (
        "# framework -- 8m testbench framework modules\n"
        "# Auto-generated by 8m compiler -- do not edit\n"
    )


# ==================================================================
# framework/scenario.py
# ==================================================================


def _gen_framework_scenario_py() -> str:
    """Generate framework/scenario.py -- TestCase dataclass + normalize."""
    return r'''"""
framework/scenario.py -- TestCase dataclass and case normalization.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator, List, Union


@dataclass
class TestCase:
    """A single test case to be executed by the runner.

    Attributes:
        name:        Human-readable case name (used in reports).
        scenario:    Which scenario this belongs to ("A"/"B"/"C"/"D").
        packet:      Raw Ethernet frame bytes to inject.
        src_port:    Source port number (default 0).
        config:      Chip configuration dict (applied before packet).
        expected:    Dict of field->value to check after processing.
        tags:        Free-form labels for filtering/reporting.
        seed:        Optional RNG seed for reproducibility.
        description: Longer description of what this case tests.
    """
    name: str
    scenario: str = ""
    packet: bytes = b""
    src_port: int = 0
    config: dict = field(default_factory=dict)
    expected: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    seed: int | None = None
    description: str = ""


def normalize_cases(
    scenario_name: str,
    produced: Any,
) -> List[TestCase]:
    """Normalize a scenario function's output into a list of TestCase.

    Supports:
      - None / empty             -> []
      - single TestCase          -> [case]
      - list[TestCase]           -> as-is
      - generator (yield)        -> list(produced)

    Also fills in case.scenario if empty.
    """
    if produced is None:
        return []

    # Generator
    if hasattr(produced, '__iter__') and hasattr(produced, '__next__'):
        produced = list(produced)

    if isinstance(produced, TestCase):
        cases = [produced]
    elif isinstance(produced, list):
        cases = produced
    else:
        raise TypeError(
            f"Scenario '{scenario_name}' returned unsupported type "
            f"{type(produced).__name__}. "
            f"Expected: None, TestCase, list[TestCase], or generator."
        )

    for c in cases:
        if not isinstance(c, TestCase):
            raise TypeError(
                f"Scenario '{scenario_name}' list contains non-TestCase: "
                f"{type(c).__name__}"
            )
        if not c.scenario:
            c.scenario = scenario_name

    return cases
'''


# ==================================================================
# framework/packet.py
# ==================================================================


def _gen_framework_packet_py() -> str:
    """Generate framework/packet.py -- PacketFactory (stateless)."""
    return r'''"""
framework/packet.py -- PacketFactory for building Ethernet frames.
All methods return 64-byte Ethernet frames (padded if needed).
Stateless: every call uses local MACs, never mutates factory defaults.
"""

from __future__ import annotations


def _mac_to_bytes(mac: str) -> bytes:
    """Convert "xx:xx:xx:xx:xx:xx" to 6 bytes."""
    return bytes(int(x, 16) for x in mac.split(":"))


_DEFAULT_DMAC = "00:11:22:33:44:55"
_DEFAULT_SMAC = "00:aa:bb:cc:dd:ee"


class PacketFactory:
    """Build Ethernet frames for test injection.

    All methods pad frames to at least 64 bytes.
    Default MACs: dmac=00:11:22:33:44:55  smac=00:aa:bb:cc:dd:ee

    The factory is **stateless**: passing dmac/smac to any builder does
    NOT change the defaults for subsequent calls.
    """

    def __init__(self,
                 dmac: str = _DEFAULT_DMAC,
                 smac: str = _DEFAULT_SMAC):
        self._default_dmac = dmac
        self._default_smac = smac

    # -- helpers --

    def _resolve_mac(self, dmac: str | None, smac: str | None) -> tuple[str, str]:
        """Return (actual_dmac, actual_smac) using defaults for None."""
        return (
            dmac if dmac is not None else self._default_dmac,
            smac if smac is not None else self._default_smac,
        )

    def _mk_pkt(self, ethertype: int, payload: bytes = b"",
                dmac: str | None = None, smac: str | None = None,
                min_len: int = 64) -> bytes:
        """Assemble DMAC + SMAC + EtherType + payload, pad to min_len."""
        actual_dmac, actual_smac = self._resolve_mac(dmac, smac)
        hdr = (_mac_to_bytes(actual_dmac) +
               _mac_to_bytes(actual_smac) +
               ethertype.to_bytes(2, 'big'))
        pkt = bytearray(hdr + payload)
        if len(pkt) < min_len:
            pkt.extend(b'\x00' * (min_len - len(pkt)))
        return bytes(pkt)

    def _ipv4_payload(self, proto: int = 0x11,
                      src_ip: bytes | None = None,
                      dst_ip: bytes | None = None) -> bytes:
        """Minimal 20-byte IPv4 header."""
        if src_ip is None:
            src_ip = b'\xc0\xa8\x01\x01'
        if dst_ip is None:
            dst_ip = b'\xc0\xa8\x01\x02'
        hdr = bytearray(20)
        hdr[0] = 0x45                       # Version=4, IHL=5
        hdr[1] = 0x00                       # DSCP+ECN
        hdr[2:4] = (20).to_bytes(2, 'big')  # Total length
        hdr[4:6] = (0).to_bytes(2, 'big')   # Identification
        hdr[6:8] = (0x4000).to_bytes(2, 'big')  # Flags+Fragment
        hdr[8] = 64                         # TTL
        hdr[9] = proto                      # Protocol
        hdr[10:12] = (0).to_bytes(2, 'big') # Header checksum
        hdr[12:16] = src_ip                 # Src IP
        hdr[16:20] = dst_ip                 # Dst IP
        return bytes(hdr)

    # -- public packet builders (all stateless) --

    def ipv4_unicast(self,
                     dmac: str | None = None,
                     smac: str | None = None,
                     src_ip: bytes | None = None,
                     dst_ip: bytes | None = None) -> bytes:
        """Standard IPv4 unicast frame (EtherType=0x0800)."""
        ip_payload = self._ipv4_payload(src_ip=src_ip, dst_ip=dst_ip)
        return self._mk_pkt(0x0800, ip_payload, dmac=dmac, smac=smac)

    def vlan_ipv4(self, vid: int = 100,
                  dmac: str | None = None,
                  smac: str | None = None) -> bytes:
        """IPv4 frame with 802.1Q VLAN tag.

        Correct wire format:
          DMAC(6) + SMAC(6) + TPID=0x8100(2) + TCI(2) + EtherType=0x0800(2) + IPv4

        TCI = PCP(3b)=0 | DEI(1b)=0 | VID(12b)
        """
        tci = vid & 0xFFF   # PCP=0, DEI=0, VID in low 12 bits
        ip_payload = self._ipv4_payload()
        # _mk_pkt puts DMAC+SMAC+0x8100, so payload = TCI + inner-EtherType + IPv4
        payload = tci.to_bytes(2, 'big') + b'\x08\x00' + ip_payload
        return self._mk_pkt(0x8100, payload, dmac=dmac, smac=smac)

    def arp(self,
            dmac: str | None = None,
            smac: str | None = None) -> bytes:
        """ARP frame (EtherType=0x0806)."""
        # Minimal ARP payload (28 bytes)
        arp_payload = bytearray(28)
        arp_payload[0:2] = (1).to_bytes(2, 'big')       # Hardware=Ethernet
        arp_payload[2:4] = (0x0800).to_bytes(2, 'big')  # Protocol=IPv4
        arp_payload[4] = 6     # HW addr len
        arp_payload[5] = 4     # Proto addr len
        arp_payload[6:8] = (1).to_bytes(2, 'big')       # Operation=Request
        return self._mk_pkt(0x0806, bytes(arp_payload), dmac=dmac, smac=smac)

    def broadcast_ipv4(self,
                       smac: str | None = None) -> bytes:
        """Broadcast IPv4 frame (dmac=ff:ff:ff:ff:ff:ff).

        Delegates to ipv4_unicast, does NOT mutate factory defaults.
        """
        return self.ipv4_unicast(dmac="ff:ff:ff:ff:ff:ff", smac=smac)

    def unknown_eth(self,
                    ethertype: int = 0x88B5,
                    dmac: str | None = None,
                    smac: str | None = None) -> bytes:
        """Frame with an unknown/non-IP EtherType (default 0x88B5)."""
        return self._mk_pkt(ethertype, dmac=dmac, smac=smac)

    def ipv6(self,
             dmac: str | None = None,
             smac: str | None = None) -> bytes:
        """Minimal IPv6 frame (EtherType=0x86DD) with 40-byte IPv6 header."""
        # IPv6 header: Version=6, zero traffic class/flow, payload=0, NH=UDP, HL=64
        ipv6_hdr = bytearray(40)
        ipv6_hdr[0:4] = (6 << 28).to_bytes(4, 'big')  # Version=6, TC/Flow=0
        ipv6_hdr[4:6] = (0).to_bytes(2, 'big')         # Payload length = 0
        ipv6_hdr[6] = 0x11                              # Next Header = UDP
        ipv6_hdr[7] = 64                                # Hop Limit
        # Src addr: 2001:db8::1
        ipv6_hdr[8:24] = b'\x20\x01\x0d\xb8\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x01'
        # Dst addr: 2001:db8::2
        ipv6_hdr[24:40] = b'\x20\x01\x0d\xb8\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02'
        return self._mk_pkt(0x86DD, bytes(ipv6_hdr), dmac=dmac, smac=smac)

    # -- MAC address helpers (static) --

    @staticmethod
    def mac_broadcast() -> str:
        """Return broadcast MAC address."""
        return "ff:ff:ff:ff:ff:ff"

    @staticmethod
    def _random_mac_unicast(rng) -> str:
        """Generate a random unicast MAC."""
        m = ":".join(f"{rng.randint(0,255):02x}" for _ in range(6))
        return f"{int(m[0:2],16) & 0xFE:02x}{m[2:]}"

    @staticmethod
    def _random_mac_multicast(rng) -> str:
        """Generate a random multicast MAC (non-broadcast)."""
        m = ":".join(f"{rng.randint(0,255):02x}" for _ in range(6))
        m = f"{int(m[0:2],16) | 0x01:02x}{m[2:]}"
        if m == "ff:ff:ff:ff:ff:ff":
            m = "01:00:5e:00:00:01"
        return m

    # -- structured packet builders (stateless) --

    def _make_tagged_payload(self, tpid: int, vid: int, inner_etype: int,
                              inner_payload: bytes) -> bytes:
        """Build VLAN-tagged payload: TCI + inner_EtherType + inner_payload."""
        tci = (vid & 0xFFF)  # PCP=0, DEI=0
        return tci.to_bytes(2, 'big') + inner_etype.to_bytes(2, 'big') + inner_payload

    def build_ipv4_frame(self, dmac: str, smac: str,
                          dscp: int = 0, ttl: int = 64,
                          payload_len: int = 0, proto: int = 0x11,
                          tagged: bool = False, vid: int = 0,
                          tpid: int = 0x8100, min_len: int = 64) -> bytes:
        """Build an IPv4 Ethernet frame with explicit dimensions.

        Returns raw Ethernet frame bytes.
        """
        src_ip = b'\xc0\xa8\x01\x01'
        dst_ip = b'\xc0\xa8\x01\x02'
        ip_hdr = bytearray(20)
        ip_hdr[0] = 0x45
        ip_hdr[1] = (dscp << 2) & 0xFC
        ip_hdr[2:4] = (20 + payload_len).to_bytes(2, 'big')
        ip_hdr[4:6] = (0).to_bytes(2, 'big')
        ip_hdr[6:8] = (0x4000).to_bytes(2, 'big')
        ip_hdr[8] = ttl
        ip_hdr[9] = proto
        ip_hdr[10:12] = (0).to_bytes(2, 'big')
        ip_hdr[12:16] = src_ip
        ip_hdr[16:20] = dst_ip
        ip_data = b'\x00' * payload_len if payload_len > 0 else b''
        ip_payload = bytes(ip_hdr) + ip_data
        if tagged:
            tp = self._make_tagged_payload(tpid, vid, 0x0800, ip_payload)
            return self._mk_pkt(tpid, tp, dmac=dmac, smac=smac, min_len=min_len)
        return self._mk_pkt(0x0800, ip_payload, dmac=dmac, smac=smac, min_len=min_len)

    def build_arp_frame(self, dmac: str, smac: str,
                         tagged: bool = False, vid: int = 0,
                         tpid: int = 0x8100, min_len: int = 64) -> bytes:
        """Build an ARP Ethernet frame."""
        arp_body = bytearray(28)
        arp_body[0:2] = (1).to_bytes(2, 'big')
        arp_body[2:4] = (0x0800).to_bytes(2, 'big')
        arp_body[4] = 6
        arp_body[5] = 4
        arp_body[6:8] = (1).to_bytes(2, 'big')
        arp_body = bytes(arp_body)
        if tagged:
            tp = self._make_tagged_payload(tpid, vid, 0x0806, arp_body)
            return self._mk_pkt(tpid, tp, dmac=dmac, smac=smac, min_len=min_len)
        return self._mk_pkt(0x0806, arp_body, dmac=dmac, smac=smac, min_len=min_len)

    def build_ipv6_frame(self, dmac: str, smac: str,
                          tagged: bool = False, vid: int = 0,
                          tpid: int = 0x8100, min_len: int = 64) -> bytes:
        """Build an IPv6 Ethernet frame."""
        ipv6_hdr = bytearray(40)
        ipv6_hdr[0:4] = (6 << 28).to_bytes(4, 'big')
        ipv6_hdr[4:6] = (0).to_bytes(2, 'big')
        ipv6_hdr[6] = 0x11
        ipv6_hdr[7] = 64
        ipv6_hdr[8:24] = b'\x20\x01\x0d\xb8\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x01'
        ipv6_hdr[24:40] = b'\x20\x01\x0d\xb8\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02'
        ipv6_hdr = bytes(ipv6_hdr)
        if tagged:
            tp = self._make_tagged_payload(tpid, vid, 0x86DD, ipv6_hdr)
            return self._mk_pkt(tpid, tp, dmac=dmac, smac=smac, min_len=min_len)
        return self._mk_pkt(0x86DD, ipv6_hdr, dmac=dmac, smac=smac, min_len=min_len)

    def build_loop_frame(self, dmac: str, smac: str,
                          ttl: int = 5,
                          tagged: bool = False, vid: int = 0,
                          tpid: int = 0x8100, min_len: int = 64) -> bytes:
        """Build a Loop-detection frame (EtherType 0x8899)."""
        payload = bytes([0, 0, 0, ttl])
        if tagged:
            tp = self._make_tagged_payload(tpid, vid, 0x8899, payload)
            return self._mk_pkt(tpid, tp, dmac=dmac, smac=smac, min_len=min_len)
        return self._mk_pkt(0x8899, payload, dmac=dmac, smac=smac, min_len=min_len)

    def build_unknown_frame(self, dmac: str, smac: str,
                             ethertype: int = 0x88B5,
                             tagged: bool = False, vid: int = 0,
                             tpid: int = 0x8100, min_len: int = 64) -> bytes:
        """Build a frame with unknown/non-IP EtherType."""
        payload = bytes(16)  # dummy payload
        if tagged:
            tp = self._make_tagged_payload(tpid, vid, ethertype, payload)
            return self._mk_pkt(tpid, tp, dmac=dmac, smac=smac, min_len=min_len)
        return self._mk_pkt(ethertype, payload, dmac=dmac, smac=smac, min_len=min_len)

    # -- two-level structured random packet builder (seed-reproducible) --

    def random_structured(self, seed: int = 0) -> tuple:
        """Generate a structured random Ethernet frame with metadata.

        Returns (packet_bytes, meta_dict) where meta_dict contains:
          family, ethertype, tagged, tpid, vid, vid_bin,
          dmac_type, dscp, dscp_bin, ttl, len_bin, tags
        Fully reproducible from seed.
        """
        import random as _random_mod
        rng = _random_mod.Random(seed)

        # === Level 1: pick packet family ===
        families = ["ipv4", "arp", "ipv6", "loop", "unknown"]
        fam_weights = [40, 20, 20, 10, 10]  # base weights (overridden by caller)

        # Allow weighted targeting via _family_weights attr (set by scenario_A)
        if hasattr(self, '_family_weights') and self._family_weights:
            w = self._family_weights
            if len(w) == 5:
                fam_weights = w

        family = rng.choices(families, weights=fam_weights, k=1)[0]

        # === Level 2: pick dimensions ===

        # VLAN: tagged/untagged, TPID, VID
        tagged = rng.random() < 0.50
        tpid = rng.choice([0x8100, 0x88A8]) if tagged else 0
        vid_bucket = rng.choice(["vid_0", "vid_1", "vid_normal", "vid_4095"])
        if vid_bucket == "vid_0":
            vid = 0
        elif vid_bucket == "vid_1":
            vid = 1
        elif vid_bucket == "vid_4095":
            vid = 4095
        else:
            vid = rng.randint(2, 4094)

        # DMAC type
        dmac_type = rng.choice(["unicast", "multicast", "broadcast"])
        if dmac_type == "unicast":
            dmac = self._random_mac_unicast(rng)
        elif dmac_type == "multicast":
            dmac = self._random_mac_multicast(rng)
        else:
            dmac = self.mac_broadcast()

        # SMAC (always unicast)
        smac = self._random_mac_unicast(rng)

        # Length bucket
        len_bin = rng.choice(["lt_64", "eq_64", "gt_64"])
        if len_bin == "lt_64":
            min_len = rng.randint(32, 63)
        elif len_bin == "eq_64":
            min_len = 64
        else:
            min_len = rng.randint(65, 256)

        # DSCP (only for IPv4)
        dscp = 0
        dscp_bin = "n/a"
        ttl = 64

        # === Build the packet ===
        if family == "ipv4":
            dscp_bucket = rng.choice(["dscp_0", "dscp_nonzero", "dscp_high"])
            if dscp_bucket == "dscp_0":
                dscp = 0
            elif dscp_bucket == "dscp_nonzero":
                dscp = rng.randint(1, 15)
            else:
                dscp = rng.randint(32, 63)
            dscp_bin = dscp_bucket
            ttl = rng.choice([0, 1, 64, rng.randint(2, 255)])
            payload_len = rng.randint(0, min(32, max(0, min_len - 34)))
            pkt = self.build_ipv4_frame(
                dmac, smac, dscp=dscp, ttl=ttl, payload_len=payload_len,
                tagged=tagged, vid=vid, tpid=tpid, min_len=min_len)

        elif family == "arp":
            pkt = self.build_arp_frame(
                dmac, smac, tagged=tagged, vid=vid, tpid=tpid, min_len=min_len)

        elif family == "ipv6":
            pkt = self.build_ipv6_frame(
                dmac, smac, tagged=tagged, vid=vid, tpid=tpid, min_len=min_len)

        elif family == "loop":
            loop_ttl = rng.randint(0, 15)
            pkt = self.build_loop_frame(
                dmac, smac, ttl=loop_ttl,
                tagged=tagged, vid=vid, tpid=tpid, min_len=min_len)

        else:  # unknown
            u_etype = rng.choice([0x88B5, 0x1234])
            pkt = self.build_unknown_frame(
                dmac, smac, ethertype=u_etype,
                tagged=tagged, vid=vid, tpid=tpid, min_len=min_len)

        # === Build metadata ===
        etype_map = {"ipv4": "0x0800", "arp": "0x0806", "ipv6": "0x86DD",
                      "loop": "0x8899", "unknown": "0x88B5"}
        outer_etype = f"0x{tpid:04X}" if tagged else etype_map.get(family, "0x0000")
        inner_etype = etype_map.get(family, "0x0000")
        if family == "unknown":
            inner_etype = f"0x{u_etype:04X}"

        tags = ["A", family]
        if tagged:
            tags.append("tagged")
        else:
            tags.append("untagged")
        tags.append(dmac_type)
        tags.append(vid_bucket)
        if family == "ipv4":
            tags.append(dscp_bin)

        meta = {
            "family": family,
            "ethertype": outer_etype,
            "inner_ethertype": inner_etype,
            "tagged": tagged,
            "tpid": tpid,
            "vid": vid,
            "vid_bin": vid_bucket,
            "dmac_type": dmac_type,
            "dscp": dscp,
            "dscp_bin": dscp_bin,
            "ttl": ttl,
            "len_bin": len_bin,
            "tags": tags,
            "seed": seed,
        }
        return pkt, meta

    # -- legacy random builder (backward compat) --

    def random(self, seed: int = 0) -> bytes:
        """Legacy random packet builder.  Prefer random_structured() for coverage."""
        pkt, _ = self.random_structured(seed)
        return pkt
'''


# ==================================================================
# framework/config.py
# ==================================================================


def _gen_framework_config_py() -> str:
    """Generate framework/config.py -- ConfigFactory + apply_config."""
    return r'''"""
framework/config.py -- ConfigFactory for chip register configuration.

Supports three config sections:
  registers: {"DsPort.portVid": 100, "DsPort.aft": {"0": 1}}  (field-level)
  globals:   {"piDestPort": 0, "prIsIpv4": 1}
  tables:    {"DsPort": {"0": {"portVid": 100, "aft": 1}}}     (table-level)
"""

from __future__ import annotations

import json
import os
import random
from typing import Any


class ConfigFactory:
    """Build configuration dicts for chip registers."""

    def fixed_default(self) -> dict:
        """Return an empty but well-structured config."""
        return {"registers": {}, "globals": {}, "tables": {}}

    def random_minimal(self, seed: int | None = None) -> dict:
        """Alias for random_full."""
        return self.random_full(seed or 42)

    def random_full(self, seed: int = 0) -> dict:
        """Generate a full random config covering registers/globals/tables.

        Uses seed for reproducibility.  Reads width/depth from tb_schema.json.
        """
        rng = random.Random(seed)

        # Load schema
        schema_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "bridge", "tb_schema.json")
        schema_regs = []
        schema_globs = []
        schema_tables = []
        try:
            with open(schema_path, "r", encoding="utf-8") as f:
                sc = json.load(f)
            cfg = sc.get("config", {})
            schema_regs = cfg.get("registers", [])
            schema_globs = cfg.get("globals", [])
            schema_tables = cfg.get("tables", [])
        except Exception:
            pass

        result_regs = {}
        result_globs = {}
        result_tables = {}

        # Random registers: indexed get a few random indices, singletons 50% chance
        for reg in schema_regs:
            name = reg["name"]
            width = reg.get("width", 32)
            depth = reg.get("depth", 0)
            indexed = reg.get("indexed", False)
            max_val = (1 << min(width, 32)) - 1

            if indexed and depth > 0:
                # Pick 1 to min(3, depth) random indices
                n_idx = rng.randint(1, min(3, depth))
                indices = rng.sample(range(depth), n_idx)
                entry = {}
                for idx in indices:
                    entry[str(idx)] = rng.randint(0, max_val)
                if entry:
                    result_regs[name] = entry
            else:
                # Singleton: 50% chance
                if rng.random() < 0.50:
                    result_regs[name] = rng.randint(0, max_val)

        # Random globals: use safe, bounded ranges.
        # All globals are 32-bit internal signals. Generating full 32-bit random
        # values can cause table-index out-of-bounds when the code uses these
        # globals before the parser/switch overwrites them.
        # We clamp to 0..255 (8-bit) to safely cover all port/VLAN/priority
        # semantics while still providing randomization.
        for g in schema_globs:
            name = g["name"]
            width = g.get("width", 32)
            if rng.random() < 0.50:
                safe_max = min((1 << min(width, 32)) - 1, 255)
                result_globs[name] = rng.randint(0, safe_max)

        # Random tables: 1-3 indices per table, 1-3 fields per index
        for t in schema_tables:
            tname = t["name"]
            depth = t.get("depth", 0)
            fields = t.get("fields", [])
            if depth <= 0 or not fields:
                continue
            n_idx = rng.randint(1, min(3, depth))
            indices = rng.sample(range(depth), n_idx)
            table_entry = {}
            for idx in indices:
                n_fields = rng.randint(1, min(3, len(fields)))
                chosen = rng.sample(fields, n_fields)
                row = {}
                for f in chosen:
                    fname = f["name"]
                    fwidth = f.get("width", 32)
                    row[fname] = rng.randint(0, (1 << min(fwidth, 48)) - 1)
                table_entry[str(idx)] = row
            if table_entry:
                result_tables[tname] = table_entry

        return {
            "registers": result_regs,
            "globals": result_globs,
            "tables": result_tables,
        }

    def fixed(self, name: str = "default") -> dict:
        """Return a named preset config."""
        presets = {
            "default": {"registers": {}, "globals": {}, "tables": {}},
        }
        preset = presets.get(name, {"registers": {}, "globals": {}, "tables": {}})
        return {
            "registers": dict(preset.get("registers", {})),
            "globals": dict(preset.get("globals", {})),
            "tables": dict(preset.get("tables", {})),
        }


def apply_config(dut: Any, config: dict) -> None:
    """Apply a config dict to the DUT, auto-selecting set_u32/set_u64 by width.

    Widths are read from bridge/tb_schema.json at import time.
    """
    if not config:
        return

    # Lazy-load width map from schema
    schema_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "bridge", "tb_schema.json")
    _width_map = {}
    try:
        with open(schema_path, "r", encoding="utf-8") as f:
            sc = json.load(f)
        for r in sc.get("config", {}).get("registers", []):
            _width_map[r["name"]] = r.get("width", 32)
        for g in sc.get("config", {}).get("globals", []):
            _width_map[g["name"]] = g.get("width", 32)
    except Exception:
        pass  # fallback: use set_u32

    def _write(kind: str, name: str, value: int, index: int):
        w = _width_map.get(name, 32)
        if w > 32:
            dut.set_u64(kind, name, value, index)
        else:
            dut.set_u32(kind, name, value, index)

    # -- Apply registers --
    registers = config.get("registers", {}) or {}
    for name, val in registers.items():
        if isinstance(val, dict):
            for idx_str, v in val.items():
                _write("register", name, int(v), int(idx_str))
        else:
            _write("register", name, int(val), 0)

    # -- Apply globals --
    globals_cfg = config.get("globals", {}) or {}
    for name, val in globals_cfg.items():
        if isinstance(val, dict):
            for idx_str, v in val.items():
                _write("global", name, int(v), int(idx_str))
        else:
            _write("global", name, int(val), 0)

    # -- Apply tables (convert to register writes) --
    tables_cfg = config.get("tables", {}) or {}
    for table_name, rows in tables_cfg.items():
        for idx_str, fields in rows.items():
            for field_name, val in fields.items():
                reg_name = f"{table_name}.{field_name}"
                _write("register", reg_name, int(val), int(idx_str))


def iter_config_writes(config: dict, schema_path: str | None = None) -> list[dict]:
    """Expand a config dict into a flat list of individual write records.

    Each record: {"kind": "register"|"global", "name": "...",
                   "index": int, "value": int, "width": int}

    Widths are read from tb_schema.json by default.
    """
    writes = []
    if not config:
        return writes

    # Auto-discover schema path from this file's location
    if schema_path is None:
        import os as _os
        _this = _os.path.dirname(_os.path.abspath(__file__))
        _tb = _os.path.dirname(_this)  # framework/ -> tb_project/
        schema_path = _os.path.join(_tb, "bridge", "tb_schema.json")

    # Lazy-load width map
    _wmap = {}
    try:
        with open(schema_path, "r", encoding="utf-8") as f:
            sc = json.load(f)
        for r in sc.get("config", {}).get("registers", []):
            _wmap[r["name"]] = r.get("width", 32)
        for g in sc.get("config", {}).get("globals", []):
            _wmap[g["name"]] = g.get("width", 32)
    except Exception:
        pass

    registers = config.get("registers", {}) or {}
    for name, val in registers.items():
        w = _wmap.get(name, 32)
        if isinstance(val, dict):
            for idx_str, v in val.items():
                writes.append({"kind": "register", "name": name, "index": int(idx_str), "value": int(v), "width": w})
        else:
            writes.append({"kind": "register", "name": name, "index": 0, "value": int(val), "width": w})

    globals_cfg = config.get("globals", {}) or {}
    for name, val in globals_cfg.items():
        w = _wmap.get(name, 32)
        if isinstance(val, dict):
            for idx_str, v in val.items():
                writes.append({"kind": "global", "name": name, "index": int(idx_str), "value": int(v), "width": w})
        else:
            writes.append({"kind": "global", "name": name, "index": 0, "value": int(val), "width": w})

    tables_cfg = config.get("tables", {}) or {}
    for table_name, rows in tables_cfg.items():
        for idx_str, fields in rows.items():
            for field_name, val in fields.items():
                reg_name = f"{table_name}.{field_name}"
                w = _wmap.get(reg_name, 32)
                writes.append({"kind": "register", "name": reg_name, "index": int(idx_str), "value": int(val), "width": w})

    return writes
'''


# ==================================================================
# framework/compare.py
# ==================================================================


def _gen_framework_compare_py() -> str:
    """Generate framework/compare.py -- snapshot comparison."""
    return r'''"""
framework/compare.py -- Compare actual vs expected snapshot fields.
"""

from __future__ import annotations

from typing import Any


def compare_snapshot(actual: dict, expected: dict) -> dict:
    """Compare actual snapshot fields against expected values.

    Args:
        actual:   Dict from dut.snapshot_basic().
        expected: Dict of field_name -> expected_value.

    Returns:
        {"pass": bool, "mismatches": [{"field":..., "expected":..., "actual":...}]}
    """
    if not expected:
        return {"pass": True, "mismatches": []}

    mismatches = []
    for field, exp_val in expected.items():
        act_val = actual.get(field)
        if act_val != exp_val:
            mismatches.append({
                "field": field,
                "expected": exp_val,
                "actual": act_val,
            })

    return {
        "pass": len(mismatches) == 0,
        "mismatches": mismatches,
    }
'''


# ==================================================================
# framework/report.py
# ==================================================================


def _gen_framework_report_py() -> str:
    """Generate framework/report.py -- JSON/JSONL report writer."""
    return r'''"""
framework/report.py -- Minimal JSON / JSONL report writer.

Output files:
  reports/data/summary.json   -- per-scenario + total summary
  reports/data/cases.jsonl    -- one JSON object per case
  reports/data/failures.jsonl -- only failed cases
"""

from __future__ import annotations

import json
import os
from typing import Any


def ensure_reports_dir(tb_dir: str) -> str:
    """Create and return reports/data/ absolute path."""
    data_dir = os.path.join(tb_dir, "reports", "data")
    os.makedirs(data_dir, exist_ok=True)
    return data_dir


def write_json(path: str, obj: Any) -> None:
    """Write obj as pretty-printed JSON to path."""
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
        f.write("\n")


def write_jsonl(path: str, rows: list[dict]) -> None:
    """Append rows as JSONL (one JSON object per line)."""
    with open(path, "a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def summarize_results(results: list[dict]) -> dict:
    """Compute summary from a list of per-case result dicts.

    Each result dict has keys:
      name, scenario, pass, mismatches, actual (optional), packet_len, src_port

    Returns:
      {"scenarios": {scenario: {total, pass, fail}},
       "total": {total, pass, fail},
       "cases": [...]}
    """
    by_scenario: dict[str, dict] = {}
    total_all = 0
    pass_all = 0

    for r in results:
        sc = r.get("scenario", "?")
        if sc not in by_scenario:
            by_scenario[sc] = {"total": 0, "pass": 0, "fail": 0}
        by_scenario[sc]["total"] += 1
        total_all += 1
        if r.get("pass"):
            by_scenario[sc]["pass"] += 1
            pass_all += 1
        else:
            by_scenario[sc]["fail"] += 1

    return {
        "scenarios": by_scenario,
        "total": {
            "total": total_all,
            "pass": pass_all,
            "fail": total_all - pass_all,
        },
        "cases": results,
    }
'''


# ==================================================================
# framework/coverage.py
# ==================================================================


def _gen_framework_coverage_py() -> str:
    """Generate framework/coverage.py -- A-coverage collector."""
    return r'''"""
framework/coverage.py -- CoverageCollector for A-class random scenarios.

Collects coverage across five dimensions:
  1. Case statistics (total/pass/fail/seeds)
  2. Packet header bins (ethertype, vlan, dmac_type, len, dscp, vid)
  3. Config coverage (registers/globals/tables written vs schema)
  4. Snapshot field value coverage (seen_zero / seen_nonzero / distinct)
  5. Tag frequency
"""

from __future__ import annotations

import json
import os
from typing import Any


class CoverageCollector:
    """Collect A-scenario coverage data across multiple cases."""

    # -- Internal register coverage constants --
    _IGNORED_VARS: dict[str, str] = {
        "i": "循环变量，非业务内部寄存器",
        "j": "循环变量，非业务内部寄存器",
        "k": "循环变量，非业务内部寄存器",
        "idx": "循环变量，非业务内部寄存器",
        "n": "循环变量，非业务内部寄存器",
        "tmp": "临时变量，非业务内部寄存器",
        "_tmp": "临时变量，非业务内部寄存器",
        "ret": "返回值变量，非业务内部寄存器",
        "rc": "返回值变量，非业务内部寄存器",
        "val": "临时变量，非业务内部寄存器",
        "PacketByte": "PacketByte 派生变量",
        "PacketByte0": "PacketByte 派生变量",
        "PacketByte1": "PacketByte 派生变量",
        "pkt": "PacketByte 派生变量",
        "piDscpPrio": "规格错拼变量，已由 piDscpPrior 替代",
        "piVlanPrio": "规格错拼变量，已由 piVlanPrior 替代",
    }

    def __init__(self):
        # -- Case stats --
        self.total = 0
        self.pass_count = 0
        self.fail_count = 0
        self.seeds_seen: set[int] = set()
        self.failed_seeds: set[int] = set()

        # -- Packet bins --
        self.ethertype_bins: dict[str, int] = {}
        self.vlan_bins: dict[str, int] = {"tagged": 0, "untagged": 0}
        self.inner_ethertype_bins: dict[str, int] = {}
        self.dmac_type_bins: dict[str, int] = {"unicast": 0, "multicast": 0, "broadcast": 0}
        self.pkt_len_bins: dict[str, int] = {"lt_64": 0, "eq_64": 0, "gt_64": 0}
        self.dscp_bins: dict[str, int] = {"dscp_0": 0, "dscp_nonzero": 0, "dscp_high": 0}
        self.vid_bins: dict[str, int] = {"vid_0": 0, "vid_1": 0, "vid_normal": 0, "vid_4095": 0}

        # -- Config coverage --
        self.registers_written: set[str] = set()
        self.globals_written: set[str] = set()
        self.tables_written: set[str] = set()
        self.table_fields_written: dict[str, set[str]] = {}  # table -> {field}
        self.indexed_indices_seen: dict[str, set[int]] = {}  # "DsPort.portVid" -> {0,1,...}

        # -- Snapshot coverage --
        self.field_seen_zero: dict[str, bool] = {}
        self.field_seen_nonzero: dict[str, bool] = {}
        self.field_distinct: dict[str, set[int]] = {}
        # Per-field value counts: field_name -> {value: count}
        self._snap_value_counts: dict[str, dict[int, int]] = {}

        # -- Config value distribution --
        # register_name -> {"values": {v: count}, "total_writes": N}
        self._config_value_counts: dict[str, dict] = {}

        # -- Packet x Config cross coverage --
        # matrix_name -> {title, rows, cols, matrix: {row: {col: count}}}
        self._cross_data: dict[str, dict] = {}
        self._init_cross_matrices()

        # -- C internal change coverage (from trace instrumentation) --
        # _internal_writes: name -> {write_count, locations, values}
        self._internal_writes: dict[str, dict] = {}
        # _internal_changes: name -> {change_count, locations, old_to_new} (only old!=new)
        self._internal_changes: dict[str, dict] = {}
        self._internal_total_changes: int = 0
        # _internal_reads: name -> {read_count, locations, values}
        self._internal_reads: dict[str, dict] = {}

        # -- Tag coverage --
        self.tag_counts: dict[str, int] = {}

        # -- Packet combo coverage --
        # combo_key (JSON str) -> {hit_count, first_seed, first_case, pass_count, fail_count}
        self.packet_combo_coverage: dict[str, dict] = {}

        # -- Schema (lazy-loaded) --
        self._schema: dict | None = None
        self._basic_fields: list[str] = []
        self._basic_fields_stage: dict[str, str] = {}
        self._schema_registers: list[dict] = []
        self._schema_globals: list[dict] = []
        self._schema_tables: list[dict] = []
        self._traced_vars: set[str] = set()
        self._internal_all_vars: set[str] = set()
        self._all_trace_event_names: set[str] = set()
        self._read_vars: set[str] = set()  # populated from schema

    def _load_schema(self, tb_dir: str):
        """Load tb_schema.json if not already loaded."""
        if self._schema is not None:
            return
        schema_path = os.path.join(tb_dir, "bridge", "tb_schema.json")
        try:
            with open(schema_path, "r", encoding="utf-8") as f:
                self._schema = json.load(f)
            self._basic_fields = self._schema.get("basic_fields", [])
            self._basic_fields_stage = self._schema.get("basic_fields_stage", {})
            self._traced_vars = set(self._schema.get("traced_vars", []))
            self._internal_all_vars = set(self._schema.get("internal_all_vars", []))
            self._read_vars = set(self._schema.get("read_vars", []))
            cfg = self._schema.get("config", {})
            self._schema_registers = cfg.get("registers", [])
            self._schema_globals = cfg.get("globals", [])
            self._schema_tables = cfg.get("tables", [])
        except Exception:
            self._schema = {}
            self._basic_fields = []
            self._schema_registers = []
            self._schema_globals = []
            self._schema_tables = []

    # -- Packet parsing --

    def _parse_packet(self, pkt: bytes):
        """Parse Ethernet header bins from raw packet bytes."""
        if len(pkt) < 14:
            return
        # EtherType
        etype = (pkt[12] << 8) | pkt[13]
        etype_hex = f"0x{etype:04X}"
        self.ethertype_bins[etype_hex] = self.ethertype_bins.get(etype_hex, 0) + 1

        # VLAN detection
        if etype == 0x8100:
            self.vlan_bins["tagged"] += 1
            if len(pkt) >= 18:
                tci = (pkt[14] << 8) | pkt[15]
                vid = tci & 0xFFF
                inner_etype = (pkt[16] << 8) | pkt[17]
                self.inner_ethertype_bins[f"0x{inner_etype:04X}"] = \
                    self.inner_ethertype_bins.get(f"0x{inner_etype:04X}", 0) + 1
                # VID bins
                if vid == 0:
                    self.vid_bins["vid_0"] += 1
                elif vid == 1:
                    self.vid_bins["vid_1"] += 1
                elif vid == 4095:
                    self.vid_bins["vid_4095"] += 1
                else:
                    self.vid_bins["vid_normal"] += 1
        else:
            self.vlan_bins["untagged"] += 1

        # DMAC type
        if len(pkt) >= 6:
            b0 = pkt[0]
            if b0 == 0xFF and pkt[0:6] == b'\xff\xff\xff\xff\xff\xff':
                self.dmac_type_bins["broadcast"] += 1
            elif b0 & 0x01:
                self.dmac_type_bins["multicast"] += 1
            else:
                self.dmac_type_bins["unicast"] += 1

        # Packet length bins
        plen = len(pkt)
        if plen < 64:
            self.pkt_len_bins["lt_64"] += 1
        elif plen == 64:
            self.pkt_len_bins["eq_64"] += 1
        else:
            self.pkt_len_bins["gt_64"] += 1

        # DSCP bins (IPv4 only: untagged 0x0800 or VLAN inner 0x0800)
        ip_start = 14
        is_ipv4 = (etype == 0x0800)
        if etype == 0x8100 and len(pkt) >= 18:
            inner = (pkt[16] << 8) | pkt[17]
            is_ipv4 = (inner == 0x0800)
            ip_start = 18
        if is_ipv4 and len(pkt) >= ip_start + 16:
            dscp = (pkt[ip_start + 1] >> 2) & 0x3F
            if dscp == 0:
                self.dscp_bins["dscp_0"] += 1
            else:
                self.dscp_bins["dscp_nonzero"] += 1
            if dscp >= 32:
                self.dscp_bins["dscp_high"] += 1

    def _build_packet_signature(self, pkt: bytes) -> dict:
        """Build a packet_signature dict used for combo coverage and repro records.

        Fields:
          outer_ethertype, vlan_mode, inner_ethertype, dmac_type,
          len_bin, dscp_bin, vid_bin
        """
        sig = {
            "outer_ethertype": "unknown",
            "vlan_mode": "untagged",
            "inner_ethertype": "none",
            "dmac_type": "unicast",
            "len_bin": "eq_64",
            "dscp_bin": "n/a",
            "vid_bin": "none",
        }
        if len(pkt) < 14:
            return sig

        etype = (pkt[12] << 8) | pkt[13]
        sig["outer_ethertype"] = f"0x{etype:04X}"

        # VLAN detection
        inner_etype = None
        vid = None
        if etype == 0x8100 and len(pkt) >= 18:
            sig["vlan_mode"] = "tagged"
            tci = (pkt[14] << 8) | pkt[15]
            vid = tci & 0xFFF
            inner_etype = (pkt[16] << 8) | pkt[17]
            sig["inner_ethertype"] = f"0x{inner_etype:04X}"
            # VID bin
            if vid == 0:
                sig["vid_bin"] = "vid_0"
            elif vid == 1:
                sig["vid_bin"] = "vid_1"
            elif vid == 4095:
                sig["vid_bin"] = "vid_4095"
            else:
                sig["vid_bin"] = "vid_normal"
        else:
            sig["vlan_mode"] = "untagged"
            sig["inner_ethertype"] = "none"
            sig["vid_bin"] = "none"
            inner_etype = etype  # inner == outer for non-VLAN

        # DMAC type
        if len(pkt) >= 6:
            b0 = pkt[0]
            if b0 == 0xFF and pkt[0:6] == b'\xff\xff\xff\xff\xff\xff':
                sig["dmac_type"] = "broadcast"
            elif b0 & 0x01:
                sig["dmac_type"] = "multicast"
            else:
                sig["dmac_type"] = "unicast"

        # Length bin
        plen = len(pkt)
        if plen < 64:
            sig["len_bin"] = "lt_64"
        elif plen == 64:
            sig["len_bin"] = "eq_64"
        else:
            sig["len_bin"] = "gt_64"

        # DSCP bin (only for effective IPv4)
        effective_etype = inner_etype if inner_etype is not None else etype
        if effective_etype == 0x0800:
            ip_start = 14 if etype != 0x8100 else 18
            if len(pkt) >= ip_start + 16:
                dscp = (pkt[ip_start + 1] >> 2) & 0x3F
                if dscp == 0:
                    sig["dscp_bin"] = "dscp_0"
                else:
                    sig["dscp_bin"] = "dscp_nonzero"
                    if dscp >= 32:
                        sig["dscp_bin"] = "dscp_high"

        return sig

    def _record_packet_combo(self, case_name: str, seed: int | None,
                             passed: bool, sig: dict):
        """Record a packet combo hit for combo coverage."""
        # Build a stable combo_key from the signature
        combo_key = json.dumps({
            "outer_ethertype": sig["outer_ethertype"],
            "vlan_mode": sig["vlan_mode"],
            "inner_ethertype": sig["inner_ethertype"],
            "dmac_type": sig["dmac_type"],
            "len_bin": sig["len_bin"],
            "dscp_bin": sig["dscp_bin"],
            "vid_bin": sig["vid_bin"],
        }, sort_keys=True)
        entry = self.packet_combo_coverage.get(combo_key)
        if entry is None:
            entry = {
                "combo_key": combo_key,
                "hit_count": 0,
                "first_seed": seed,
                "first_case": case_name,
                "pass_count": 0,
                "fail_count": 0,
                "signature": sig,
            }
            self.packet_combo_coverage[combo_key] = entry
        entry["hit_count"] += 1
        if passed:
            entry["pass_count"] += 1
        else:
            entry["fail_count"] += 1

    @staticmethod
    def _build_valid_combo_targets() -> set[str]:
        """Compute the set of all valid packet combo keys (no invalid cartesian products).

        Rules:
          - untagged: inner_ethertype=none, vid_bin=none
          - tagged (0x8100): inner_ethertype in known IP/non-IP types, vid_bin in 4 vid bins
          - IPv4 effective ethertype: dscp in [dscp_0, dscp_nonzero, dscp_high]
          - non-IPv4 effective ethertype: dscp_bin=n/a
        """
        import json as _json
        outer_types = ["0x0800", "0x0806", "0x8100", "0x86DD", "0x8899", "0x88B5"]
        inner_types = ["0x0800", "0x0806", "0x86DD", "0x8899", "0x88B5"]
        dmac_types = ["unicast", "multicast", "broadcast"]
        len_bins = ["lt_64", "eq_64", "gt_64"]
        dscp_bins_ipv4 = ["dscp_0", "dscp_nonzero", "dscp_high"]
        vid_bins = ["vid_0", "vid_1", "vid_normal", "vid_4095"]

        combos: set[str] = set()

        for outer in outer_types:
            if outer == "0x8100":
                # Tagged: inner_ethertype in inner_types, vid in vid_bins
                for inner in inner_types:
                    is_ipv4 = (inner == "0x0800")
                    dscp_list = dscp_bins_ipv4 if is_ipv4 else ["n/a"]
                    for vid_bin in vid_bins:
                        for dmac in dmac_types:
                            for lbin in len_bins:
                                for dscp in dscp_list:
                                    combo_key = _json.dumps({
                                        "outer_ethertype": outer,
                                        "vlan_mode": "tagged",
                                        "inner_ethertype": inner,
                                        "dmac_type": dmac,
                                        "len_bin": lbin,
                                        "dscp_bin": dscp,
                                        "vid_bin": vid_bin,
                                    }, sort_keys=True)
                                    combos.add(combo_key)
            else:
                # Untagged: inner=none, vid_bin=none
                is_ipv4 = (outer == "0x0800")
                dscp_list = dscp_bins_ipv4 if is_ipv4 else ["n/a"]
                for dmac in dmac_types:
                    for lbin in len_bins:
                        for dscp in dscp_list:
                            combo_key = _json.dumps({
                                "outer_ethertype": outer,
                                "vlan_mode": "untagged",
                                "inner_ethertype": "none",
                                "dmac_type": dmac,
                                "len_bin": lbin,
                                "dscp_bin": dscp,
                                "vid_bin": "none",
                            }, sort_keys=True)
                            combos.add(combo_key)

        return combos

    # -- Config parsing --

    def _reg_to_table_field(self, name: str) -> tuple[str, str] | None:
        """'DsPort.keepVlanTag' -> ('DsPort', 'keepVlanTag'), or None."""
        if '.' not in name:
            return None
        parts = name.split('.', 1)
        table = parts[0]
        field = parts[1]
        # Check if table is known
        for t in self._schema_tables:
            if t["name"] == table:
                return (table, field)
        return None

    def _parse_config(self, config: dict):
        """Record which config items were written."""
        registers = config.get("registers", {}) or {}
        for name, val in registers.items():
            self.registers_written.add(name)
            if isinstance(val, dict):
                indices = self.indexed_indices_seen.setdefault(name, set())
                for k, v in val.items():
                    indices.add(int(k))
                    self._record_config_value(name, int(v))
            else:
                self._record_config_value(name, int(val))
            # Also map register -> table field
            tf = self._reg_to_table_field(name)
            if tf:
                fields_set = self.table_fields_written.setdefault(tf[0], set())
                fields_set.add(tf[1])

        globals_cfg = config.get("globals", {}) or {}
        for name in globals_cfg:
            self.globals_written.add(name)

        tables = config.get("tables", {}) or {}
        for tname, rows in tables.items():
            self.tables_written.add(tname)
            fields_set = self.table_fields_written.setdefault(tname, set())
            for idx_str, fields in rows.items():
                for fname in fields:
                    fields_set.add(fname)

    # -- Snapshot parsing --

    def _init_cross_matrices(self):
        """Initialize the 6 Packet x Config cross coverage matrices."""
        self._CROSS_MATRICES = [
            {"name": "DsPort.aft", "title": "Packet × AFT",
             "cols": ["aft=0", "aft=1", "aft=2", "aft=3"],
             "reg_key": "DsPort.aft", "tbl": "DsPort", "fld": "aft"},
            {"name": "DsPort.lrnDisable", "title": "Packet × lrnDisable",
             "cols": ["lrnDisable=0", "lrnDisable=1"],
             "reg_key": "DsPort.lrnDisable", "tbl": "DsPort", "fld": "lrnDisable"},
            {"name": "PriorAssignCtl.ipDscpEn", "title": "Packet × ipDscpEn",
             "cols": ["ipDscpEn=0", "ipDscpEn=1"],
             "reg_key": "PriorAssignCtl.ipDscpEn", "tbl": "", "fld": "ipDscpEn"},
            {"name": "LoopDetectCtl.en", "title": "Packet × LoopDetect",
             "cols": ["loopEn=0", "loopEn=1"],
             "reg_key": "LoopDetectCtl.en", "tbl": "", "fld": "loopEn"},
            {"name": "DsVlan.egressFilter", "title": "Packet × egressFilter",
             "cols": ["egressFilter=0", "egressFilter=1"],
             "reg_key": "DsVlan.egressFilter", "tbl": "DsVlan", "fld": "egressFilter"},
            {"name": "L2LearnCtl.lruEn", "title": "Packet × lruEn",
             "cols": ["lruEn=0", "lruEn=1"],
             "reg_key": "L2LearnCtl.lruEn", "tbl": "", "fld": "lruEn"},
        ]
        self._PACKET_ROWS = [
            "IPv4 + tagged", "IPv4 + untagged", "ARP + tagged", "ARP + untagged",
            "Loop + any", "IPv6 + any", "Unknown + any",
        ]
        for cm in self._CROSS_MATRICES:
            name = cm["name"]
            self._cross_data[name] = {
                "title": cm["title"],
                "packet_row_keys": list(self._PACKET_ROWS),
                "config_col_keys": list(cm["cols"]),
                "matrix": {r: {c: 0 for c in cm["cols"]} for r in self._PACKET_ROWS},
                "covered": 0, "total": 0,
            }

    def _build_pkt_row(self, sig: dict) -> str:
        """Map packet_signature to a cross-coverage row key."""
        outer = sig.get("outer_ethertype", "")
        inner = sig.get("inner_ethertype", "none")
        etype = inner if inner and inner != "none" else outer
        vlan = sig.get("vlan_mode", "untagged")
        if etype == "0x0800":
            proto = "IPv4"
        elif etype == "0x0806":
            proto = "ARP"
        elif etype == "0x86DD":
            return "IPv6 + any"
        elif etype in ("0x8899",):
            return "Loop + any"
        elif etype == "0x88B5":
            return "Unknown + any"
        else:
            return "Unknown + any"
        if proto in ("IPv4", "ARP"):
            tag = "tagged" if vlan == "tagged" else "untagged"
            return f"{proto} + {tag}"
        return f"{proto} + any"

    def _extract_cfg_val(self, config: dict, reg_key: str, tbl: str, fld: str) -> list[int]:
        """Extract config values for a register field from config dict.

        Checks config["registers"][reg_key] and config["tables"][tbl][*][fld].
        Returns list of int values written.
        """
        vals = []
        # registers section
        regs = config.get("registers", {}) or {}
        if reg_key in regs:
            v = regs[reg_key]
            if isinstance(v, dict):
                for vv in v.values():
                    vals.append(int(vv))
            else:
                vals.append(int(v))
        # tables section
        tables = config.get("tables", {}) or {}
        if tbl and tbl in tables:
            for idx_str, fields in tables[tbl].items():
                if fld in fields:
                    vals.append(int(fields[fld]))
        return vals

    def _record_cross(self, pkt_sig: dict, config: dict):
        """Record one A-case into all Packet x Config cross matrices."""
        if not pkt_sig or not config:
            return
        row = self._build_pkt_row(pkt_sig)
        for cm in self._CROSS_MATRICES:
            name = cm["name"]
            vals = self._extract_cfg_val(config, cm["reg_key"], cm["tbl"], cm["fld"])
            if not vals:
                continue
            data = self._cross_data[name]
            matrix = data["matrix"].get(row)
            if matrix is None:
                continue
            for v in vals:
                col = f"{cm['fld']}={v}"
                if col in matrix:
                    matrix[col] += 1

    def record_internal_trace_events(self, events: list[dict]):
        """Record C-level instrumentation events for A-class internal coverage.

        Each event: {name, old, new, file, line, func}
        Tracks ALL writes in _internal_writes, only old!=new in _internal_changes.
        """
        if not events:
            return
        for ev in events:
            name = ev.get("name", "")
            if not name:
                continue
            self._all_trace_event_names.add(name)
            old_v = ev.get("old", 0)
            new_v = ev.get("new", 0)
            f = ev.get("file", "")
            l = ev.get("line", 0)
            fn = ev.get("func", "")

            # -- Record ALL writes (even if old==new) --
            wentry = self._internal_writes.setdefault(name, {
                "write_count": 0, "locations": [], "values": {},
            })
            wentry["write_count"] += 1
            wentry["values"][str(new_v)] = wentry["values"].get(str(new_v), 0) + 1
            found_w = False
            for loc in wentry["locations"]:
                if loc.get("file") == f and loc.get("line") == l and loc.get("func") == fn:
                    loc["count"] = loc.get("count", 0) + 1
                    found_w = True
                    break
            if not found_w:
                wentry["locations"].append({"file": f, "line": l, "func": fn, "count": 1})

            # -- Record CHANGES (old != new only) --
            if old_v == new_v:
                continue
            entry = self._internal_changes.setdefault(name, {
                "change_count": 0, "old_to_new": {}, "locations": [],
            })
            entry["change_count"] += 1
            self._internal_total_changes += 1
            trans = f"{old_v}->{new_v}"
            entry["old_to_new"][trans] = entry["old_to_new"].get(trans, 0) + 1
            found_c = False
            for loc in entry["locations"]:
                if loc.get("file") == f and loc.get("line") == l and loc.get("func") == fn:
                    loc["count"] = loc.get("count", 0) + 1
                    found_c = True
                    break
            if not found_c:
                entry["locations"].append({"file": f, "line": l, "func": fn, "count": 1})

    def record_internal_read_events(self, events: list[dict]):
        """Record C-level TRACE_READ events for read coverage.

        Each event: {name, value, file, line, func}
        """
        if not events:
            return
        for ev in events:
            name = ev.get("name", "")
            if not name:
                continue
            f = ev.get("file", "")
            l = ev.get("line", 0)
            fn = ev.get("func", "")
            v = ev.get("value", 0)
            entry = self._internal_reads.setdefault(name, {
                "read_count": 0, "locations": [], "values": {},
            })
            entry["read_count"] += 1
            entry["values"][str(v)] = entry["values"].get(str(v), 0) + 1
            found = False
            for loc in entry["locations"]:
                if loc.get("file") == f and loc.get("line") == l and loc.get("func") == fn:
                    loc["count"] = loc.get("count", 0) + 1
                    found = True
                    break
            if not found:
                entry["locations"].append({"file": f, "line": l, "func": fn, "count": 1})

    def _record_config_value(self, name: str, value: int):
        """Record a single config register write value."""
        entry = self._config_value_counts.setdefault(name, {"values": {}, "total_writes": 0})
        entry["total_writes"] += 1
        vc = entry["values"]
        vc[str(value)] = vc.get(str(value), 0) + 1

    def _mark_snapshot_globals(self, actual: dict):
        """Mark globals_written for any schema global observed in snapshot."""
        for g in self._schema_globals:
            gname = g["name"]
            if gname in actual:
                self.globals_written.add(gname)

    def _parse_snapshot(self, actual: dict):
        """Record snapshot field value coverage and per-value counts."""
        for fname, value in actual.items():
            if value == 0:
                self.field_seen_zero[fname] = True
            else:
                self.field_seen_nonzero[fname] = True
            distinct = self.field_distinct.setdefault(fname, set())
            if len(distinct) < 32:
                distinct.add(int(value))
            # Per-value frequency counting
            vc = self._snap_value_counts.setdefault(fname, {})
            v = int(value)
            vc[v] = vc.get(v, 0) + 1

    # -- Main record method --

    def record(self, case: Any, actual: dict, passed: bool,
               mismatches: list, error: str = "", tb_dir: str = ""):
        """Record one A-case result into all coverage dimensions."""
        self._load_schema(tb_dir)
        self.total += 1
        if passed:
            self.pass_count += 1
        else:
            self.fail_count += 1

        seed = getattr(case, "seed", None)
        if seed is not None:
            self.seeds_seen.add(seed)
            if not passed:
                self.failed_seeds.add(seed)

        pkt = getattr(case, "packet", b"")
        pkt_sig = {}
        if pkt:
            self._parse_packet(pkt)
            pkt_sig = self._build_packet_signature(pkt)
            self._record_packet_combo(
                case_name=getattr(case, "name", "?"),
                seed=seed,
                passed=passed,
                sig=pkt_sig,
            )

        config = getattr(case, "config", {}) or {}
        self._parse_config(config)
        if pkt_sig:
            self._record_cross(pkt_sig, config)

        if actual:
            self._parse_snapshot(actual)
            self._mark_snapshot_globals(actual)

        for tag in (getattr(case, "tags", []) or []):
            self.tag_counts[tag] = self.tag_counts.get(tag, 0) + 1

    # -- Report generation --

    def _pct(self, written: int, total: int) -> float:
        return round(written / total * 100, 1) if total > 0 else 0.0

    def _read_target(self) -> float:
        """Read A_COVERAGE_TARGET env var, return target (0.0-1.0)."""
        import os as _os
        try:
            v = float(_os.environ.get("A_COVERAGE_TARGET", "1.0"))
            if 0.0 <= v <= 1.0:
                return v
        except Exception:
            pass
        return 1.0

    def _build_combo_summary(self) -> dict:
        """Compute combo coverage summary: covered/total/uncovered combos."""
        valid_combos = self._build_valid_combo_targets()
        covered_combos = set(self.packet_combo_coverage.keys())
        uncovered = valid_combos - covered_combos
        total = len(valid_combos)
        covered = len(covered_combos & valid_combos)
        pct = round(covered / total * 100, 1) if total > 0 else 0.0
        return {
            "total_combos": total,
            "covered_combos": covered,
            "uncovered_combos": len(uncovered),
            "combo_coverage_percent": pct,
            "uncovered_combo_keys": sorted(uncovered),
        }

    def _build_cross_summary(self) -> dict:
        """Build Packet x Config cross coverage summary for a_coverage.json."""
        result = {}
        for cm in self._CROSS_MATRICES:
            name = cm["name"]
            data = self._cross_data.get(name, {})
            matrix = data.get("matrix", {})
            rows = data.get("packet_row_keys", [])
            cols = data.get("config_col_keys", [])
            total = len(rows) * len(cols) if rows and cols else 0
            covered = sum(1 for r in rows for c in cols if matrix.get(r, {}).get(c, 0) > 0)
            pct = round(covered / total * 100, 1) if total > 0 else 0.0
            result[name] = {
                "title": cm["title"],
                "packet_row_keys": rows,
                "config_col_keys": cols,
                "matrix": {r: dict(matrix.get(r, {})) for r in rows},
                "covered": covered, "total": total, "covered_percent": pct,
            }
        return result

    def _build_internal_variable_json(self) -> dict:
        """Build internal_variable_coverage dict for a_coverage.json.
        Classifies all variables into: changed, unchanged, untraced.
        changed   = instrumented vars that had old!=new events
        unchanged = instrumented vars with no old!=new events
        untraced  = vars in internal_all_vars but not instrumented
        """
        changed = set(self._internal_changes.keys())
        # Merge any runtime-seen names into all_vars
        all_vars = self._internal_all_vars | self._all_trace_event_names | changed
        traced = self._traced_vars
        unchanged = sorted(traced - changed)
        untraced = sorted(all_vars - traced)
        total = len(all_vars)

        change_counts = {k: v["change_count"] for k, v in self._internal_changes.items()}
        locations = {}
        values = {}
        for name, entry in self._internal_changes.items():
            locs = sorted(entry["locations"], key=lambda x: -x["count"])[:5]
            locations[name] = locs
            o2n = dict(sorted(entry["old_to_new"].items(), key=lambda x: -x[1])[:8])
            values[name] = {"old_to_new": o2n}

        return {
            "total": total,
            "changed": sorted(changed),
            "unchanged": unchanged,
            "untraced": untraced,
            "change_counts": change_counts,
            "locations": locations,
            "values": values,
        }

    def _build_internal_change_json(self) -> dict:
        """Build internal_change_coverage dict for a_coverage.json (backward compat)."""
        changed = []
        change_counts = {}
        locations = {}
        values = {}
        for name, entry in self._internal_changes.items():
            if entry["change_count"] == 0:
                continue
            changed.append(name)
            change_counts[name] = entry["change_count"]
            locs = sorted(entry["locations"], key=lambda x: -x["count"])[:5]
            locations[name] = locs
            o2n = dict(sorted(entry["old_to_new"].items(), key=lambda x: -x[1])[:8])
            values[name] = {"old_to_new": o2n}
        return {
            "changed": sorted(changed),
            "change_counts": change_counts,
            "locations": locations,
            "values": values,
            "total_changed": self._internal_total_changes,
        }

    def _build_internal_register_json(self) -> dict:
        """Build internal_register_coverage for a_coverage.json.
        Classifies internal_all_vars into: written, read, changed, unwritten, unread,
        write_only, read_only, covered, ignored.
        written = ALL vars that had TRACE_VAR events (including old==new)
        changed = vars with old!=new TRACE_VAR events
        read = vars with TRACE_READ events
        """
        all_vars = self._internal_all_vars | self._all_trace_event_names
        ignored_set = set(self._IGNORED_VARS.keys()) & all_vars
        business_vars = all_vars - ignored_set

        written = set(self._internal_writes.keys()) & business_vars
        read = set(self._internal_reads.keys()) & business_vars
        changed = {k for k, v in self._internal_changes.items() if k in business_vars and v.get("change_count", 0) > 0}
        unwritten = business_vars - written
        unread = business_vars - read
        write_only = written - read
        read_only = read - written
        covered = written & read

        write_counts = {k: v["write_count"] for k, v in self._internal_writes.items() if k in written}
        read_counts = {k: v["read_count"] for k, v in self._internal_reads.items() if k in read}
        change_examples = {}
        locations_out = {}
        for name in business_vars:
            wentry = self._internal_writes.get(name, {})
            wlocs = sorted(wentry.get("locations", []), key=lambda x: -x.get("count", 0))[:5]
            rentry = self._internal_reads.get(name, {})
            rlocs = sorted(rentry.get("locations", []), key=lambda x: -x.get("count", 0))[:5]
            centry = self._internal_changes.get(name, {})
            clocs = sorted(centry.get("locations", []), key=lambda x: -x.get("count", 0))[:5]
            locations_out[name] = {
                "reads": [{"file": l.get("file",""), "line": l.get("line",0), "func": l.get("func",""), "count": l.get("count",0)} for l in rlocs],
                "writes": [{"file": l.get("file",""), "line": l.get("line",0), "func": l.get("func",""), "count": l.get("count",0)} for l in wlocs],
                "changes": [{"file": l.get("file",""), "line": l.get("line",0), "func": l.get("func",""), "count": l.get("count",0)} for l in clocs],
            }
            if name in self._internal_changes:
                o2n = dict(sorted(centry.get("old_to_new", {}).items(), key=lambda x: -x[1])[:3])
                change_examples[name] = o2n

        return {
            "total": len(business_vars),
            "written": sorted(written), "read": sorted(read), "changed": sorted(changed),
            "unwritten": sorted(unwritten), "unread": sorted(unread),
            "write_only": sorted(write_only), "read_only": sorted(read_only),
            "covered": sorted(covered),
            "ignored": sorted(ignored_set),
            "ignored_reasons": {k: v for k, v in self._IGNORED_VARS.items() if k in ignored_set},
            "write_counts": write_counts, "read_counts": read_counts,
            "change_counts": {k: v["change_count"] for k, v in self._internal_changes.items() if k in changed},
            "change_examples": change_examples,
            "locations": locations_out,
            "value_bins": {},
        }
        """Build internal_change_coverage dict for a_coverage.json."""
        changed = []
        change_counts = {}
        locations = {}
        values = {}
        for name, entry in self._internal_changes.items():
            if entry["change_count"] == 0:
                continue
            changed.append(name)
            change_counts[name] = entry["change_count"]
            # top locations
            locs = sorted(entry["locations"], key=lambda x: -x["count"])[:5]
            locations[name] = locs
            # top old->new transitions
            o2n = dict(sorted(entry["old_to_new"].items(), key=lambda x: -x[1])[:8])
            values[name] = {"old_to_new": o2n}
        return {
            "changed": sorted(changed),
            "change_counts": change_counts,
            "locations": locations,
            "values": values,
            "total_changed": self._internal_total_changes,
        }

    def _build_cross_uncovered(self) -> dict[str, list[str]]:
        """Return uncovered Packet x Config combinations for a_uncovered.json."""
        uncovered: dict[str, list[str]] = {}
        for cm in self._CROSS_MATRICES:
            name = cm["name"]
            title = cm["title"]
            data = self._cross_data.get(name, {})
            matrix = data.get("matrix", {})
            rows = data.get("packet_row_keys", [])
            cols = data.get("config_col_keys", [])
            missing = []
            for r in rows:
                for c in cols:
                    if matrix.get(r, {}).get(c, 0) == 0:
                        missing.append(f"{r} x {c}")
            if missing:
                uncovered[title] = missing
        return uncovered

    def build_coverage_json(self) -> dict:
        """Build a_coverage.json dict with coverage_percent."""
        reg_total = len(self._schema_registers)
        reg_written = len(self.registers_written)
        glb_total = len(self._schema_globals)
        glb_written = len(self.globals_written)
        tbl_total = len(self._schema_tables)
        tbl_written = len(self.tables_written)
        # Table fields
        tf_total = sum(len(t.get("fields",[])) for t in self._schema_tables)
        tf_written = sum(len(v) for v in self.table_fields_written.values())
        # Packet bins: count bins with count > 0 vs total bins present
        all_bin_dicts = [self.ethertype_bins, self.vlan_bins, self.dmac_type_bins,
                         self.pkt_len_bins, self.dscp_bins, self.vid_bins]
        pb_total = sum(len(d) for d in all_bin_dicts)
        pb_covered = sum(1 for d in all_bin_dicts for v in d.values() if v > 0)
        # Snapshot fields
        sf_total = len(self._basic_fields)
        sf_covered = sum(1 for f in self._basic_fields
                        if self.field_seen_nonzero.get(f) or self.field_seen_zero.get(f))

        reg_pct = self._pct(reg_written, reg_total)
        glb_pct = self._pct(glb_written, glb_total)
        tbl_pct = self._pct(tbl_written, tbl_total)
        tf_pct  = self._pct(tf_written, tf_total)
        pb_pct  = self._pct(pb_covered, pb_total) if pb_total > 0 else 0.0
        sf_pct  = self._pct(sf_covered, sf_total)
        # Combo coverage (informational, not in core overall)
        combo_summary = self._build_combo_summary()
        combo_pct = combo_summary.get("combo_coverage_percent", 0.0)
        # Core 6-dimension overall (registers+globals+tables+table_fields+packet_bins+snapshot_fields)
        items = [reg_pct, glb_pct, tbl_pct, tf_pct, pb_pct, sf_pct]
        overall = round(sum(items) / len(items), 1) if items else 0.0

        target = self._read_target()
        target_pct = round(target * 100, 1)
        target_met = overall >= target_pct

        return {
            "case_stats": {
                "total": self.total,
                "pass": self.pass_count,
                "fail": self.fail_count,
                "unique_seeds": len(self.seeds_seen),
                "failed_seeds": sorted(self.failed_seeds),
            },
            "coverage_target": {
                "target": target,
                "target_percent": target_pct,
                "met": target_met,
            },
            "coverage_percent": {
                "registers_percent": reg_pct,
                "globals_percent": glb_pct,
                "tables_percent": tbl_pct,
                "table_fields_percent": tf_pct,
                "packet_bins_percent": pb_pct,
                "snapshot_fields_percent": sf_pct,
                "combo_coverage_percent": combo_pct,
                "core_overall_percent": overall,
                "overall_percent": overall,
            },
            "packet_coverage": {
                "ethertype": self.ethertype_bins,
                "vlan": self.vlan_bins,
                "inner_ethertype": self.inner_ethertype_bins,
                "dmac_type": self.dmac_type_bins,
                "packet_len": self.pkt_len_bins,
                "dscp": self.dscp_bins,
                "vid": self.vid_bins,
            },
            "config_coverage": {
                "registers_written": sorted(self.registers_written),
                "registers_total": reg_total,
                "globals_written": sorted(self.globals_written),
                "globals_total": glb_total,
                "tables_written": sorted(self.tables_written),
                "tables_total": tbl_total,
                "table_fields_written": {
                    k: sorted(v) for k, v in self.table_fields_written.items()
                },
                "indexed_indices_seen": {
                    k: sorted(v) for k, v in self.indexed_indices_seen.items()
                },
            },
            "snapshot_coverage": {
                fname: {
                    "stage": self._basic_fields_stage.get(fname, ""),
                    "seen_zero": self.field_seen_zero.get(fname, False),
                    "seen_nonzero": self.field_seen_nonzero.get(fname, False),
                    "distinct_count": len(self.field_distinct.get(fname, set())),
                    "distinct_values": sorted(self.field_distinct.get(fname, set())),
                    "zero_count": self._snap_value_counts.get(fname, {}).get(0, 0),
                    "nonzero_count": sum(c for v, c in self._snap_value_counts.get(fname, {}).items() if v != 0),
                    "top_values": dict(sorted(
                        self._snap_value_counts.get(fname, {}).items(),
                        key=lambda x: -x[1]
                    )[:32]),
                }
                for fname in self._basic_fields
            },
            "tag_coverage": self.tag_counts,
            "config_value_distributions": {
                name: {
                    "values": dict(sorted(info["values"].items(), key=lambda x: -int(x[1]))[:32]),
                    "total_writes": info["total_writes"],
                }
                for name, info in self._config_value_counts.items()
            },
            "packet_config_cross_coverage": self._build_cross_summary(),
            "internal_change_coverage": self._build_internal_change_json(),
            "internal_variable_coverage": self._build_internal_variable_json(),
            "internal_register_coverage": self._build_internal_register_json(),
            "packet_combo_coverage": [
                {
                    "combo_key": v["combo_key"],
                    "signature": v["signature"],
                    "hit_count": v["hit_count"],
                    "first_seed": v["first_seed"],
                    "first_case": v["first_case"],
                    "pass_count": v["pass_count"],
                    "fail_count": v["fail_count"],
                }
                for v in self.packet_combo_coverage.values()
            ],
            "packet_combo_summary": self._build_combo_summary(),
        }

    def build_uncovered_json(self) -> dict:
        """Build a_uncovered.json: items in schema but never touched."""
        # Uncovered registers
        uncovered_regs = []
        for r in self._schema_registers:
            if r["name"] not in self.registers_written:
                uncovered_regs.append(r["name"])
        # Uncovered globals
        uncovered_globals = []
        for g in self._schema_globals:
            if g["name"] not in self.globals_written:
                uncovered_globals.append(g["name"])
        # Uncovered tables / fields
        uncovered_tables = []
        for t in self._schema_tables:
            tname = t["name"]
            written_fields = self.table_fields_written.get(tname, set())
            schema_fields = {f["name"] for f in t.get("fields", [])}
            missing = schema_fields - written_fields
            if tname not in self.tables_written or missing:
                uncovered_tables.append({
                    "name": tname,
                    "written": tname in self.tables_written,
                    "fields_total": len(schema_fields),
                    "fields_written": len(written_fields),
                    "fields_missing": sorted(missing) if missing else [],
                })
        # Uncovered snapshot fields (never seen nonzero)
        uncovered_fields = []
        for fname in self._basic_fields:
            if not self.field_seen_nonzero.get(fname, False) and not self.field_seen_zero.get(fname, False):
                uncovered_fields.append(fname)
        # Uncovered packet bins
        uncovered_pkt_bins = {}
        all_etype = set(self.ethertype_bins.keys()) | {"0x0800", "0x8100", "0x0806", "0x86DD", "0x88B5"}
        for e in sorted(all_etype):
            if e not in self.ethertype_bins:
                uncovered_pkt_bins.setdefault("ethertype", []).append(e)
        for key in ("tagged", "untagged"):
            if not self.vlan_bins.get(key):
                uncovered_pkt_bins.setdefault("vlan", []).append(key)
        for key in ("unicast", "multicast", "broadcast"):
            if not self.dmac_type_bins.get(key):
                uncovered_pkt_bins.setdefault("dmac_type", []).append(key)
        for key in ("lt_64", "eq_64", "gt_64"):
            if not self.pkt_len_bins.get(key):
                uncovered_pkt_bins.setdefault("packet_len", []).append(key)
        for key in ("dscp_0", "dscp_nonzero", "dscp_high"):
            if not self.dscp_bins.get(key):
                uncovered_pkt_bins.setdefault("dscp", []).append(key)
        for key in ("vid_0", "vid_1", "vid_normal", "vid_4095"):
            if not self.vid_bins.get(key):
                uncovered_pkt_bins.setdefault("vid", []).append(key)

        n_uncov = len(uncovered_regs) + len(uncovered_globals) + len(uncovered_tables) + len(uncovered_fields) + sum(len(v) for v in uncovered_pkt_bins.values())
        target = self._read_target()
        target_pct = round(target * 100, 1)
        # overall from build_coverage_json (recompute quickly including combo)
        reg_pct = self._pct(len(self.registers_written), len(self._schema_registers))
        glb_pct = self._pct(len(self.globals_written), len(self._schema_globals))
        tbl_pct = self._pct(len(self.tables_written), len(self._schema_tables))
        all_bin_dicts = [self.ethertype_bins, self.vlan_bins, self.dmac_type_bins,
                         self.pkt_len_bins, self.dscp_bins, self.vid_bins]
        pb_cov = sum(1 for d in all_bin_dicts for v in d.values() if v > 0)
        pb_tot = sum(len(d) for d in all_bin_dicts)
        tf_tot = sum(len(t.get("fields",[])) for t in self._schema_tables)
        tf_wrt = sum(len(v) for v in self.table_fields_written.values())
        sf_cov = sum(1 for f in self._basic_fields if self.field_seen_nonzero.get(f) or self.field_seen_zero.get(f))
        # Combo coverage (informational, not in core overall)
        valid_combos = self._build_valid_combo_targets()
        combo_cov = len(set(self.packet_combo_coverage.keys()) & valid_combos)
        combo_tot = len(valid_combos)
        combo_pct2 = self._pct(combo_cov, combo_tot)
        overall2 = round((reg_pct+glb_pct+tbl_pct+self._pct(tf_wrt,tf_tot)+self._pct(pb_cov,pb_tot)+self._pct(sf_cov,len(self._basic_fields)))/6, 1)
        # Uncovered packet combos
        uncovered_combos_list = sorted(valid_combos - set(self.packet_combo_coverage.keys()))
        return {
            "summary": {
                "uncovered_registers_count": len(uncovered_regs),
                "uncovered_globals_count": len(uncovered_globals),
                "uncovered_tables_count": len(uncovered_tables),
                "uncovered_packet_bins_count": sum(len(v) for v in uncovered_pkt_bins.values()),
                "uncovered_snapshot_fields_count": len(uncovered_fields),
                "uncovered_packet_combos_count": len(uncovered_combos_list),
                "core_coverage_complete": n_uncov == 0,
                "combo_coverage_complete": len(uncovered_combos_list) == 0,
                "coverage_target_percent": target_pct,
                "coverage_target_met": overall2 >= target_pct,
            },
            "registers": uncovered_regs,
            "globals": uncovered_globals,
            "tables": uncovered_tables,
            "snapshot_fields": uncovered_fields,
            "packet_bins": uncovered_pkt_bins,
            "uncovered_packet_combos": uncovered_combos_list,
            "uncovered_packet_config_cross": self._build_cross_uncovered(),
        }


# -- Module-level helper for runner to compute packet signatures --
def build_packet_signature(pkt: bytes) -> dict:
    """Standalone packet signature builder (same logic as CoverageCollector._build_packet_signature).

    Returns a dict with: outer_ethertype, vlan_mode, inner_ethertype,
    dmac_type, len_bin, dscp_bin, vid_bin.
    """
    sig = {
        "outer_ethertype": "unknown",
        "vlan_mode": "untagged",
        "inner_ethertype": "none",
        "dmac_type": "unicast",
        "len_bin": "eq_64",
        "dscp_bin": "n/a",
        "vid_bin": "none",
    }
    if len(pkt) < 14:
        return sig

    etype = (pkt[12] << 8) | pkt[13]
    sig["outer_ethertype"] = f"0x{etype:04X}"

    inner_etype = None
    if etype == 0x8100 and len(pkt) >= 18:
        sig["vlan_mode"] = "tagged"
        tci = (pkt[14] << 8) | pkt[15]
        vid = tci & 0xFFF
        inner_etype = (pkt[16] << 8) | pkt[17]
        sig["inner_ethertype"] = f"0x{inner_etype:04X}"
        if vid == 0:
            sig["vid_bin"] = "vid_0"
        elif vid == 1:
            sig["vid_bin"] = "vid_1"
        elif vid == 4095:
            sig["vid_bin"] = "vid_4095"
        else:
            sig["vid_bin"] = "vid_normal"
    else:
        sig["vlan_mode"] = "untagged"
        sig["inner_ethertype"] = "none"
        sig["vid_bin"] = "none"
        inner_etype = etype

    if len(pkt) >= 6:
        b0 = pkt[0]
        if b0 == 0xFF and pkt[0:6] == b'\\xff\\xff\\xff\\xff\\xff\\xff':
            sig["dmac_type"] = "broadcast"
        elif b0 & 0x01:
            sig["dmac_type"] = "multicast"
        else:
            sig["dmac_type"] = "unicast"

    plen = len(pkt)
    if plen < 64:
        sig["len_bin"] = "lt_64"
    elif plen == 64:
        sig["len_bin"] = "eq_64"
    else:
        sig["len_bin"] = "gt_64"

    effective_etype = inner_etype if inner_etype is not None else etype
    if effective_etype == 0x0800:
        ip_start = 14 if etype != 0x8100 else 18
        if len(pkt) >= ip_start + 16:
            dscp = (pkt[ip_start + 1] >> 2) & 0x3F
            if dscp == 0:
                sig["dscp_bin"] = "dscp_0"
            else:
                sig["dscp_bin"] = "dscp_nonzero"
                if dscp >= 32:
                    sig["dscp_bin"] = "dscp_high"

    return sig
'''


# ==================================================================
# framework/html_report.py
# ==================================================================


def _gen_framework_html_report_py() -> str:
    """Generate framework/html_report.py -- A-coverage HTML report (Chinese UI)."""
    return r'''"""
framework/html_report.py -- Generate self-contained a_coverage.html (zh-CN).

Reads a_coverage.json, a_uncovered.json, a_mismatch_pool.jsonl
and produces a single self-contained Chinese HTML file.
"""

from __future__ import annotations

import json
import os
from typing import Any


def _escape_html(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _hex_dump(data: bytes, max_len: int = 128) -> str:
    d = data[:max_len] if len(data) > max_len else data
    suffix = "..." if len(data) > max_len else ""
    return d.hex() + suffix


def _collapsible(title: str, content: str) -> str:
    return (
        f"<details><summary>{_escape_html(title)}</summary>"
        f"<pre style='font-size:11px;overflow-x:auto'>{_escape_html(content)}</pre>"
        f"</details>"
    )


# ---------------------------------------------------------------------------
# Chinese-readable combo key / packet signature formatters
# ---------------------------------------------------------------------------

_ETYPE_ZH = {
    "0x0800": "IPv4", "0x0806": "ARP", "0x8100": "VLAN",
    "0x86DD": "IPv6", "0x8899": "LoopDetect", "0x88B5": "Unknown",
}
_VLAN_ZH = {"tagged": "tagged", "untagged": "untagged"}
_DMAC_ZH = {"unicast": "unicast", "multicast": "multicast", "broadcast": "broadcast"}
_LEN_ZH = {"lt_64": "<64B", "eq_64": "=64B", "gt_64": ">64B"}
_DSCP_ZH = {"dscp_0": "DSCP=0", "dscp_nonzero": "DSCP>0", "dscp_high": "DSCP>=32", "n/a": "n/a"}
_VID_ZH = {"vid_0": "VID=0", "vid_1": "VID=1", "vid_normal": "VID(1..4094)", "vid_4095": "VID=4095", "none": ""}


def _format_combo_key_zh(combo_key: str) -> str:
    """Convert a JSON combo_key into a readable Chinese/English description.

    Example input:
      {"outer_ethertype":"0x0800","vlan_mode":"untagged","inner_ethertype":"none",...}
    Output:
      "IPv4 + untagged + unicast + =64B + DSCP>0"
    """
    try:
        obj = json.loads(combo_key)
    except Exception:
        return combo_key  # fallback: raw key

    outer = _ETYPE_ZH.get(obj.get("outer_ethertype", ""), obj.get("outer_ethertype", "?"))
    vlan = _VLAN_ZH.get(obj.get("vlan_mode", ""), obj.get("vlan_mode", "?"))
    inner = obj.get("inner_ethertype", "none")
    if inner and inner != "none":
        inner_zh = _ETYPE_ZH.get(inner, inner)
        vlan = f"{vlan}({inner_zh})"

    dmac = _DMAC_ZH.get(obj.get("dmac_type", ""), obj.get("dmac_type", "?"))
    llen = _LEN_ZH.get(obj.get("len_bin", ""), obj.get("len_bin", "?"))
    dscp = _DSCP_ZH.get(obj.get("dscp_bin", ""), obj.get("dscp_bin", "?"))
    vid = _VID_ZH.get(obj.get("vid_bin", ""), obj.get("vid_bin", "?"))

    parts = [outer, vlan, dmac, llen]
    if dscp and dscp != "n/a":
        parts.append(dscp)
    if vid:
        parts.append(vid)
    return " + ".join(p for p in parts if p)


def _format_packet_sig_zh(sig: dict) -> str:
    """Format a packet_signature dict into a short readable string."""
    outer = _ETYPE_ZH.get(sig.get("outer_ethertype", ""), sig.get("outer_ethertype", "?"))
    vlan = sig.get("vlan_mode", "untagged")
    inner = sig.get("inner_ethertype", "none")
    if inner and inner != "none":
        inner_zh = _ETYPE_ZH.get(inner, inner)
        vlan = f"{vlan}({inner_zh})"
    dmac = sig.get("dmac_type", "?")
    return f"{outer} + {vlan} + {dmac}"


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def generate_a_html(data_dir: str, html_dir: str):
    """Generate reports/html/a_coverage.html from data files."""
    os.makedirs(html_dir, exist_ok=True)

    cov_path = os.path.join(data_dir, "a_coverage.json")
    uncov_path = os.path.join(data_dir, "a_uncovered.json")
    pool_path = os.path.join(data_dir, "a_mismatch_pool.jsonl")

    coverage = {}
    uncovered = {}
    mismatches = []

    if os.path.exists(cov_path):
        with open(cov_path, "r", encoding="utf-8") as f:
            coverage = json.load(f)
    if os.path.exists(uncov_path):
        with open(uncov_path, "r", encoding="utf-8") as f:
            uncovered = json.load(f)
    if os.path.exists(pool_path):
        with open(pool_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    mismatches.append(json.loads(line))

    html = _build_html(coverage, uncovered, mismatches)
    out_path = os.path.join(html_dir, "a_coverage.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


# ---------------------------------------------------------------------------
# HTML builder
# ---------------------------------------------------------------------------


def _fmt_hex_value(v) -> str:
    """Format a value as 0xHEX if integer, else return as-is."""
    if isinstance(v, bool):
        return str(v)
    try:
        iv = int(v)
        if iv < 0:
            return str(iv)
        if iv < 0x10000:
            return f"0x{iv:04X}"
        return f"0x{iv:X}"
    except (ValueError, TypeError):
        return str(v)


def _fmt_count_value(count, val) -> str:
    """Format as 'count*0xHEX' for numeric values, else 'count*val'."""
    return f"{count}*{_fmt_hex_value(val)}"


def _fmt_change_count(count, old_v, new_v) -> str:
    """Format as 'count*0xOLD->0xNEW' for change statistics."""
    return f"{count}*{_fmt_hex_value(old_v)}->{_fmt_hex_value(new_v)}"


def _format_val_list(vals: dict, max_inline: int = 8) -> str:
    """Format a {value: count} dict as inline CSV + foldable details for overflow.

    Values displayed as 'count*0xHEX' using unified formatting.
    When len(vals) <= max_inline: show all inline.
    When len(vals) >  max_inline: show first max_inline inline, rest in
      <details class='more-values'><summary>+N more</summary>...</details>
    """
    if not vals:
        return "-"
    items = sorted(vals.items(), key=lambda x: -int(x[1]))
    if len(items) <= max_inline:
        return ", ".join(_fmt_count_value(v, k) for k, v in items)
    # First N inline, rest in foldable
    inline = ", ".join(_fmt_count_value(v, k) for k, v in items[:max_inline])
    rest_items = items[max_inline:]
    rest_str = ", ".join(_fmt_count_value(v, k) for k, v in rest_items)
    n_rest = len(rest_items)
    fold = (
        f" <details class='more-values'>"
        f"<summary>+{n_rest} more</summary>"
        f"{rest_str}"
        f"</details>"
    )
    return inline + fold


def _build_html(coverage: dict, uncovered: dict, mismatches: list) -> str:
    cs = coverage.get("case_stats", {})
    pc = coverage.get("packet_coverage", {})
    cc = coverage.get("config_coverage", {})
    sc = coverage.get("snapshot_coverage", {})
    tc = coverage.get("tag_coverage", {})

    total = cs.get("total", 0)
    passed = cs.get("pass", 0)
    failed = cs.get("fail", 0)

    cp = coverage.get("coverage_percent", {})
    overall = cp.get("overall_percent", 0)
    reg_pct = cp.get("registers_percent", 0)
    glb_pct = cp.get("globals_percent", 0)
    tbl_pct = cp.get("tables_percent", 0)
    tf_pct  = cp.get("table_fields_percent", 0)
    pb_pct  = cp.get("packet_bins_percent", 0)
    sf_pct  = cp.get("snapshot_fields_percent", 0)
    combo_pct = cp.get("combo_coverage_percent", 0)

    uc_summary = uncovered.get("summary", {})
    core_complete = uc_summary.get("core_coverage_complete", False)
    combo_complete = uc_summary.get("combo_coverage_complete", False)
    target_met = uc_summary.get("coverage_target_met", False)

    ct = coverage.get("coverage_target", {})
    target_pct = ct.get("target_percent", 100.0)

    n_unwritten_regs = len(uncovered.get("registers", []))
    n_unwritten_glbs = len(uncovered.get("globals", []))
    n_unwritten_tbls = len(uncovered.get("tables", []))
    n_unwritten_fields = uc_summary.get("uncovered_snapshot_fields_count", 0)
    n_uncovered_combos = uc_summary.get("uncovered_packet_combos_count", 0)

    # -- Classify mismatches --
    crash_list = []
    mismatch_list = []
    other_list = []
    for m in mismatches:
        ft = m.get("failure_type", "")
        err = m.get("error", "")
        if ft == "crash":
            crash_list.append(m)
        elif ft == "mismatch":
            mismatch_list.append(m)
        elif err and ("crash" in err.lower() or "access violation" in err.lower()):
            crash_list.append(m)
        else:
            for mm in m.get("mismatches", []):
                if mm.get("field") == "crash":
                    crash_list.append(m)
                    break
            else:
                mismatch_list.append(m)

    # ==================================================================
    # CSS
    # ==================================================================
    parts = []
    parts.append("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset='UTF-8'>")
    parts.append("<title>A类随机覆盖发现报告 - 8m L2 Switch</title>")
    parts.append("<style>")
    parts.append("body{font-family:'Microsoft YaHei','PingFang SC',system-ui,sans-serif;background:#1a1a2e;color:#e0e0e0;margin:20px;max-width:1320px;margin-left:auto;margin-right:auto;overflow-x:hidden}")
    parts.append("h1{color:#00d4ff;font-size:26px;margin-bottom:4px}")
    parts.append("h2{color:#00d4ff;border-bottom:1px solid #333;padding-bottom:4px;margin-top:28px}")
    parts.append("h3{color:#00ccdd;margin-top:16px}")
    parts.append("table{border-collapse:collapse;width:100%;margin:8px 0}")
    parts.append("th,td{border:1px solid #333;padding:6px 10px;text-align:left;font-size:13px}")
    parts.append("th{background:#16213e;color:#00d4ff} td{background:#0f3460}")
    parts.append(".pass{color:#00ff88} .fail{color:#ff4466} .warn{color:#ffaa33}")
    parts.append("details{margin:8px 0;background:#0f3460;padding:8px;border-radius:4px}")
    parts.append("summary{cursor:pointer;color:#00d4ff;font-size:14px}")
    parts.append("pre{background:#1a1a2e;padding:8px;border-radius:4px;color:#aaa;white-space:pre-wrap;word-break:break-word;overflow-x:auto;max-height:360px}")
    parts.append(".stat-box{display:inline-block;margin:6px 10px;padding:14px 22px;background:#16213e;border-radius:10px;text-align:center;min-width:100px}")
    parts.append(".stat-val{font-size:26px;font-weight:bold;color:#00d4ff}")
    parts.append(".stat-label{font-size:12px;color:#aab;margin-top:2px}")
    parts.append(".scroll-box{max-height:420px;overflow:auto;border:1px solid #333;border-radius:4px;margin:6px 0}")
    parts.append(".scroll-box table{margin:0}")
    parts.append(".finder-block{background:#16213e;border-left:4px solid #00d4ff;padding:12px 16px;border-radius:6px;margin:10px 0}")
    parts.append(".finder-block h3{margin:0 0 6px 0;color:#00d4ff;font-size:15px}")
    parts.append(".finder-ok{color:#00ff88;font-weight:bold}")
    parts.append(".more-values{background:transparent;margin:2px 0;padding:0;border:none}")
    parts.append(".more-values summary{color:#00d4ff;font-size:11px;cursor:pointer}")
    parts.append(".more-values[open] summary{display:none}")
    parts.append(".more-values[open]::before{content:'- 收起';color:#00d4ff;font-size:11px;cursor:pointer}")
    parts.append("</style></head><body>")

    # ==================================================================
    # 1. 覆盖总览
    # ==================================================================
    parts.append("<h1>A类随机覆盖发现报告</h1>")
    parts.append("<div style='margin:12px 0'>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{total}</div><div class='stat-label'>总用例数</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val pass'>{passed}</div><div class='stat-label'>通过</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val fail'>{failed}</div><div class='stat-label'>失败</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val pass'>{'是' if core_complete else '否'}</div><div class='stat-label'>核心覆盖完成</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val warn'>{'是' if combo_complete else '否'}</div><div class='stat-label'>报文组合覆盖完成</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{overall}%</div><div class='stat-label'>核心覆盖率</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{combo_pct}%</div><div class='stat-label'>报文组合覆盖率</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{n_unwritten_regs}</div><div class='stat-label'>未写寄存器</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{n_uncovered_combos}</div><div class='stat-label'>未覆盖报文组合</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val fail'>{len(crash_list)}</div><div class='stat-label'>crash</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val warn'>{len(mismatch_list)}</div><div class='stat-label'>mismatch</div></div>")
    parts.append("</div>")

    # ==================================================================
    # 2. A类发现结果
    # ==================================================================
    parts.append("<h2>A类发现结果</h2>")

    # 2a. 哪些配置项没写过
    ur = uncovered.get("registers", [])
    ug = uncovered.get("globals", [])
    ut = uncovered.get("tables", [])
    uf = uncovered.get("snapshot_fields", [])
    upb = uncovered.get("packet_bins", {})

    n_cfg_uncovered = len(ur) + len(ug) + len(ut) + len(uf)
    if n_cfg_uncovered > 0:
        parts.append("<div class='finder-block'>")
        parts.append(f"<h3>未覆盖的配置项 / 状态变量 ({n_cfg_uncovered} 项)</h3>")
        if ur:
            items = "".join(f"<li>{_escape_html(r)}</li>" for r in ur)
            parts.append(f"<details><summary>未写寄存器 ({len(ur)} 个)</summary><div class='scroll-box'><ul style='columns:3;margin:8px;padding-left:20px;color:#ccc;font-size:12px'>{items}</ul></div></details>")
        if ug:
            items = "".join(f"<li>{_escape_html(g)}</li>" for g in ug)
            parts.append(f"<details><summary>未写全局变量 ({len(ug)} 个)</summary><div class='scroll-box'><ul style='columns:3;margin:8px;padding-left:20px;color:#ccc;font-size:12px'>{items}</ul></div></details>")
        if uf:
            items = "".join(f"<li>{_escape_html(f)}</li>" for f in uf)
            parts.append(f"<details><summary>未观察到的状态变量 ({len(uf)} 个)</summary><div class='scroll-box'><ul style='columns:3;margin:8px;padding-left:20px;color:#ccc;font-size:12px'>{items}</ul></div></details>")
        if ut:
            parts.append("<details><summary>未完全覆盖的表</summary><div class='scroll-box'><table><tr><th>表名</th><th>已写</th><th>字段总数</th><th>已写字段</th><th>缺失字段</th></tr>")
            for t in ut:
                parts.append(f"<tr><td>{_escape_html(t.get('name','?'))}</td><td>{t.get('written',False)}</td><td>{t.get('fields_total',0)}</td><td>{t.get('fields_written',0)}</td><td>{', '.join(t.get('fields_missing',[]))}</td></tr>")
            parts.append("</table></div></details>")
        parts.append("</div>")
    else:
        parts.append("<div class='finder-block'><h3>核心维度覆盖</h3><p class='finder-ok'>核心维度和核心报文桶已全量覆盖。</p></div>")

    # 2b. 哪些报文组合没覆盖
    upc = uncovered.get("uncovered_packet_combos", [])
    if upc:
        parts.append("<div class='finder-block'>")
        parts.append(f"<h3>未覆盖的报文组合 ({len(upc)} 个)</h3>")
        parts.append("<div class='scroll-box'><table><tr><th>#</th><th>报文组合描述</th></tr>")
        for i, ck in enumerate(upc[:200]):
            desc = _format_combo_key_zh(ck)
            parts.append(f"<tr><td>{i+1}</td><td style='font-size:12px'>{_escape_html(desc)}</td></tr>")
        if len(upc) > 200:
            parts.append(f"<tr><td colspan='2' style='color:#888'>... 还有 {len(upc)-200} 个未覆盖组合</td></tr>")
        parts.append("</table></div></div>")
    else:
        parts.append("<div class='finder-block'><h3>报文组合覆盖</h3><p class='finder-ok'>所有有效报文组合均已覆盖。</p></div>")

    # 2b2. 报文 × 配置 交叉未覆盖组合
    cross_uncov = uncovered.get("uncovered_packet_config_cross", {})
    if cross_uncov:
        parts.append("<div class='finder-block'>")
        parts.append(f"<h3>报文 × 配置 未覆盖组合 ({sum(len(v) for v in cross_uncov.values())} 项)</h3>")
        for title, missing in cross_uncov.items():
            parts.append(f"<details><summary>{_escape_html(title)}: {len(missing)} missing</summary>")
            items = "".join(f"<li>{_escape_html(m)}</li>" for m in missing[:20])
            if len(missing) > 20:
                items += f"<li>... and {len(missing)-20} more</li>"
            parts.append(f"<ul style='color:#ffaa33;font-size:12px'>{items}</ul></details>")
        parts.append("</div>")

    # 2c. 哪些 case 崩了或 mismatch
    if crash_list or mismatch_list or other_list:
        parts.append("<div class='finder-block'>")
        n_fail = len(crash_list) + len(mismatch_list) + len(other_list)
        parts.append(f"<h3>A类失败用例 ({n_fail} 个)</h3>")
        if crash_list:
            parts.append(f"<details open><summary>crash ({len(crash_list)} 个)</summary><div class='scroll-box'><table>")
            parts.append("<tr><th>#</th><th>seed</th><th>用例名</th><th>阶段</th><th>报文特征</th><th>疑似原因</th><th>复现命令</th><th>错误</th></tr>")
            for i, m in enumerate(crash_list):
                sig_zh = _format_packet_sig_zh(m.get("packet_signature", {}))
                err = m.get("error", "")[:100]
                stage = m.get("crash_stage", "process_packet")
                suspected = m.get("suspected_reason", "")[:80]
                repro_cmd = m.get("repro_command", "")
                repro_cell = f"<code style='font-size:10px'>{_escape_html(repro_cmd)}</code>" if repro_cmd else "-"
                parts.append(
                    f"<tr style='background:#fff0f0'>"
                    f"<td>{i+1}</td><td>{m.get('seed','?')}</td>"
                    f"<td>{_escape_html(m.get('name','?'))}</td>"
                    f"<td style='font-size:11px;color:#cc3333'>{_escape_html(stage)}</td>"
                    f"<td style='font-size:11px'>{_escape_html(sig_zh)}</td>"
                    f"<td style='font-size:11px;color:#cc6600'>{_escape_html(suspected)}</td>"
                    f"<td>{repro_cell}</td>"
                    f"<td style='font-size:11px;color:#ff4466'>{_escape_html(err)}</td>"
                    f"</tr>")
            parts.append("</table></div></details>")
        if mismatch_list:
            parts.append(f"<details><summary>mismatch ({len(mismatch_list)} 个)</summary><div class='scroll-box'><table><tr><th>seed</th><th>用例名</th><th>报文特征</th><th>差异</th></tr>")
            for m in mismatch_list[:50]:
                sig_zh = _format_packet_sig_zh(m.get("packet_signature", {}))
                diffs = ", ".join(mm.get("field","?") for mm in m.get("mismatches", [])[:5])
                parts.append(f"<tr><td>{m.get('seed','?')}</td><td>{_escape_html(m.get('name','?'))}</td><td style='font-size:11px'>{_escape_html(sig_zh)}</td><td style='font-size:11px'>{_escape_html(diffs)}</td></tr>")
            parts.append("</table></div></details>")
        parts.append("</div>")
    else:
        parts.append("<div class='finder-block'><h3>A类失败用例</h3><p class='finder-ok'>当前没有 A 类 crash / mismatch。</p></div>")

    # ==================================================================
    # 3. 配置写入覆盖 (Config Coverage) -- grouped by table name
    # ==================================================================
    parts.append("<h2>配置写入覆盖</h2>")
    parts.append("<p style='font-size:12px;color:#888'>以下统计 testbench 随机写过的配置字段；不代表 C 代码已功能性读取。</p>")
    parts.append("<table><tr><th>类别</th><th>已写入项数</th><th>总项数</th></tr>")
    parts.append(f"<tr><td>寄存器</td><td>{len(cc.get('registers_written',[]))}</td><td>{cc.get('registers_total',0)}</td></tr>")
    parts.append(f"<tr><td>全局变量</td><td>{len(cc.get('globals_written',[]))}</td><td>{cc.get('globals_total',0)}</td></tr>")
    parts.append(f"<tr><td>表</td><td>{len(cc.get('tables_written',[]))}</td><td>{cc.get('tables_total',0)}</td></tr>")
    parts.append("</table>")

    cvd_cfg = coverage.get("config_value_distributions", {})
    _table_regs_cfg: dict[str, list[tuple[str, int, str]]] = {}
    for reg_name in sorted(cc.get("registers_written", [])):
        if '.' not in reg_name:
            continue
        tbl, fld = reg_name.split('.', 1)
        vinfo = cvd_cfg.get(reg_name, {})
        tw = vinfo.get("total_writes", 0)
        vals = vinfo.get("values", {})
        val_str = _format_val_list(vals, max_inline=8)
        _table_regs_cfg.setdefault(tbl, []).append((fld, tw, val_str))

    for tbl in sorted(_table_regs_cfg):
        regs = _table_regs_cfg[tbl]
        tbl_info = ""
        for t in cc.get("tables_written", []):
            if t == tbl or (isinstance(t, dict) and t.get("name") == tbl):
                tbl_info = f" (written)"
                break
        parts.append(f"<details><summary>{_escape_html(tbl)} ({len(regs)} fields){tbl_info}</summary>")
        parts.append("<div class='scroll-box'><table><tr><th>字段</th><th>总写入</th><th>值分布</th></tr>")
        for fld, tw, val_str in regs:
            vinfo = cvd_cfg.get(f"{tbl}.{fld}", {})
            vals = vinfo.get("values", {})
            skewed = False
            if vals and len(vals) >= 2:
                total = sum(int(v) for v in vals.values())
                max_pct = max(int(v) for v in vals.values()) / max(total, 1)
                if max_pct > 0.70:
                    skewed = True
            row_style = "background:#3a2a00" if skewed else ""
            parts.append(f"<tr style='{row_style}'><td style='font-family:monospace;font-size:12px'>{_escape_html(fld)}</td>"
                         f"<td>{tw}</td><td style='font-size:11px'>{val_str}</td></tr>")
        parts.append("</table></div></details>")
    parts.append("<p style='font-size:11px;color:#888;margin-top:8px'>Green: balanced | Yellow: skewed (>70% single value) | Red: always zero</p>")

    # ==================================================================
    # 4. 报文基础覆盖
    # ==================================================================
    parts.append("<h2>报文基础覆盖</h2>")
    parts.append("<table><tr><th>维度</th><th>覆盖项</th><th>命中次数</th></tr>")
    for dim, bins in [("EtherType", pc.get("ethertype", {})),
                       ("VLAN 模式", pc.get("vlan", {})),
                       ("内层 EtherType", pc.get("inner_ethertype", {})),
                       ("DMAC 类型", pc.get("dmac_type", {})),
                       ("包长", pc.get("packet_len", {})),
                       ("DSCP", pc.get("dscp", {})),
                       ("VID", pc.get("vid", {}))]:
        for b, c in sorted(bins.items()):
            parts.append(f"<tr><td>{dim}</td><td>{b}</td><td>{c}</td></tr>")
    parts.append("</table>")

    # ==================================================================
    # 5. 报文头组合覆盖
    # ==================================================================
    combo_summary = coverage.get("packet_combo_summary", {})
    combo_list = coverage.get("packet_combo_coverage", [])
    if combo_list is not None and (combo_summary or combo_list):
        parts.append("<h2>报文头组合覆盖</h2>")
        csum = combo_summary or {}
        cc_total = csum.get("total_combos", 0)
        cc_cov = csum.get("covered_combos", 0)
        cc_uncov = csum.get("uncovered_combos", 0)
        cc_pct = csum.get("combo_coverage_percent", 0)
        parts.append("<table><tr><th>指标</th><th>数值</th></tr>")
        parts.append(f"<tr><td>有效组合总数</td><td>{cc_total}</td></tr>")
        parts.append(f"<tr><td>已覆盖组合数</td><td>{cc_cov}</td></tr>")
        parts.append(f"<tr><td>未覆盖组合数</td><td>{cc_uncov}</td></tr>")
        parts.append(f"<tr><td>组合覆盖率</td><td>{cc_pct}%</td></tr>")
        parts.append("</table>")

        if combo_list:
            displayed = combo_list[:60]
            parts.append(f"<details open><summary>Top 命中组合（共 {len(combo_list)} 个，显示前 {len(displayed)} 个）</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>组合描述</th><th>命中次数</th><th>通过</th><th>失败</th><th>首个种子</th></tr>")
            for cb in displayed:
                sig = cb.get("signature", {})
                desc = _format_packet_sig_zh(sig)
                # Append dscp/vid/length details
                if sig.get("dscp_bin") and sig["dscp_bin"] != "n/a":
                    desc += f" + {_DSCP_ZH.get(sig['dscp_bin'], sig['dscp_bin'])}"
                if sig.get("vid_bin") and sig["vid_bin"] != "none":
                    desc += f" + {_VID_ZH.get(sig['vid_bin'], sig['vid_bin'])}"
                if sig.get("len_bin"):
                    desc += f" + {_LEN_ZH.get(sig['len_bin'], sig['len_bin'])}"
                parts.append(f"<tr><td style='font-size:11px'>{_escape_html(desc)}</td>"
                             f"<td>{cb.get('hit_count',0)}</td>"
                             f"<td>{cb.get('pass_count',0)}</td>"
                             f"<td>{cb.get('fail_count',0)}</td>"
                             f"<td>{cb.get('first_seed','-')}</td></tr>")
            parts.append("</table></div></details>")

        # Uncovered combos (with readable descriptions)
        if upc:
            parts.append(f"<details><summary>未覆盖组合（{len(upc)} 个，显示前 150 个）</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>#</th><th>组合描述</th></tr>")
            for i, ck in enumerate(upc[:150]):
                desc = _format_combo_key_zh(ck)
                parts.append(f"<tr><td>{i+1}</td><td style='font-size:11px'>{_escape_html(desc)}</td></tr>")
            if len(upc) > 150:
                parts.append(f"<tr><td colspan='2' style='color:#888'>... 还有 {len(upc)-150} 个未覆盖组合</td></tr>")
            parts.append("</table></div></details>")

    # ==================================================================
    # 6. 报文 × 配置 交叉覆盖 (Packet x Config Cross Coverage)
    # ==================================================================
    cross_data = coverage.get("packet_config_cross_coverage", {})
    if cross_data:
        parts.append("<h2>报文 × 配置 交叉覆盖</h2>")
        for mat_name, mat in cross_data.items():
            title = mat.get("title", mat_name)
            cov = mat.get("covered", 0)
            tot = mat.get("total", 0)
            pct = mat.get("covered_percent", 0)
            rows = mat.get("packet_row_keys", [])
            cols = mat.get("config_col_keys", [])
            matrix = mat.get("matrix", {})
            parts.append(f"<details open><summary>{_escape_html(title)} ({cov}/{tot}, {pct}%)</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>Packet Type</th>")
            for c in cols:
                parts.append(f"<th>{_escape_html(c)}</th>")
            parts.append("</tr>")
            for r in rows:
                parts.append(f"<tr><td>{_escape_html(r)}</td>")
                for c in cols:
                    cnt = matrix.get(r, {}).get(c, 0)
                    if cnt > 0:
                        parts.append(f"<td style='background:#0a3a1a;color:#00ff88'>HIT {cnt}</td>")
                    else:
                        parts.append(f"<td style='background:#3a0a0a;color:#ff4466'>MISS</td>")
                parts.append("</tr>")
            parts.append("</table></div></details>")

    # ==================================================================
    # 7. 状态变量覆盖 (Snapshot Coverage) -- grouped by stage from schema
    # ==================================================================
    parts.append("<h2>状态快照覆盖</h2>")
    # Group fields by stage
    stage_groups: dict[str, list[str]] = {}
    for fname in sc:
        st = sc[fname].get("stage", "") or "Other"
        stage_groups.setdefault(st, []).append(fname)
    # Display in consistent order: Parser -> switchX -> Egress -> Other
    stage_order = ["Parser", "switchX", "Egress"]
    for st in stage_order:
        if st not in stage_groups:
            continue
        stage_groups.setdefault(st, [])
    for st in sorted(stage_groups):
        if st in stage_order:
            continue
        stage_order.append(st)

    for st in stage_order:
        fields = stage_groups.get(st, [])
        if not fields:
            continue
        parts.append(f"<details open><summary>{_escape_html(st)} ({len(fields)} fields)</summary>")
        parts.append("<div class='scroll-box'><table><tr><th>变量名</th><th>零值次数</th><th>非零次数</th><th>不同值数</th><th>典型值</th></tr>")
        for fname in sorted(fields):
            finfo = sc.get(fname, {})
            zc = finfo.get("zero_count", 0)
            nzc = finfo.get("nonzero_count", 0)
            dc = finfo.get("distinct_count", 0)
            top_vals = finfo.get("top_values", {})
            top_str = _format_val_list(top_vals, max_inline=8)
            seen_z = finfo.get("seen_zero", False)
            seen_nz = finfo.get("seen_nonzero", False)
            if seen_z and seen_nz:
                row_style = "background:#0a3a1a"
                flag = ""
            elif seen_nz and not seen_z:
                row_style = "background:#3a2a00"
                flag = ""
            elif seen_z and not seen_nz:
                row_style = "background:#3a0a0a"
                flag = " <span style='color:#ff4466' title='always zero'>WARN</span>"
            else:
                row_style = ""
                flag = ""
            parts.append(f"<tr style='{row_style}'><td style='font-family:monospace'>{fname}{flag}</td>"
                         f"<td>{zc}</td><td>{nzc}</td><td>{dc}</td>"
                         f"<td style='font-size:11px'>{top_str}</td></tr>")
        parts.append("</table></div></details>")

    # ==================================================================
    # 7.5 内部寄存器覆盖统计 (Internal Register Coverage)
    # ==================================================================
    parts.append("<h2>内部寄存器覆盖统计</h2>")
    irc = coverage.get("internal_register_coverage", {})
    if irc:
        n_total = irc.get("total", 0)
        n_written = len(irc.get("written", []))
        n_read = len(irc.get("read", []))
        n_covered = len(irc.get("covered", []))
        n_wo = len(irc.get("write_only", []))
        n_ro = len(irc.get("read_only", []))
        n_unw = len(irc.get("unwritten", []))
        n_unr = len(irc.get("unread", []))
        n_changed = len(irc.get("changed", []))
        n_ignored = len(irc.get("ignored", []))
        parts.append("<div style='margin:8px 0'>")
        parts.append(f"<span class='stat-box' style='min-width:70px;padding:6px 10px'><div class='stat-val'>{n_total}</div><div class='stat-label'>寄存器总数</div></span>")
        parts.append(f"<span class='stat-box' style='min-width:70px;padding:6px 10px'><div class='stat-val pass'>{n_written}</div><div class='stat-label'>已写</div></span>")
        parts.append(f"<span class='stat-box' style='min-width:70px;padding:6px 10px'><div class='stat-val'>{n_read}</div><div class='stat-label'>已读</div></span>")
        parts.append(f"<span class='stat-box' style='min-width:70px;padding:6px 10px'><div class='stat-val pass'>{n_covered}</div><div class='stat-label'>既写又读</div></span>")
        parts.append(f"<span class='stat-box' style='min-width:70px;padding:6px 10px'><div class='stat-val warn'>{n_wo}</div><div class='stat-label'>只写未读</div></span>")
        parts.append(f"<span class='stat-box' style='min-width:70px;padding:6px 10px'><div class='stat-val warn'>{n_ro}</div><div class='stat-label'>只读未写</div></span>")
        parts.append(f"<span class='stat-box' style='min-width:70px;padding:6px 10px'><div class='stat-val fail'>{n_unw}</div><div class='stat-label'>未写</div></span>")
        parts.append(f"<span class='stat-box' style='min-width:70px;padding:6px 10px'><div class='stat-val'>{n_unr}</div><div class='stat-label'>未读</div></span>")
        parts.append("</div>")

        locs = irc.get("locations", {})
        wc = irc.get("write_counts", {})
        rc = irc.get("read_counts", {})
        ce = irc.get("change_examples", {})
        cc = irc.get("change_counts", {})

        # 1. Covered (written + read)
        covered_list = irc.get("covered", [])
        if covered_list:
            parts.append(f"<details open><summary>已写且已读 ({len(covered_list)})</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>变量名</th><th>写次数</th><th>读次数</th><th>典型变化</th><th>写位置</th><th>读位置</th></tr>")
            for name in sorted(covered_list, key=lambda n: -wc.get(n,0)):
                wr = wc.get(name, 0)
                rd = rc.get(name, 0)
                ex = ce.get(name, {})
                ex_str = ", ".join(_fmt_count_value(v, k) for k, v in list(ex.items())[:3]) if ex else "-"
                loc_list = locs.get(name, {}).get("writes", [])[:2]
                loc_str = "; ".join(f"{l['file']}:{l['line']}" for l in loc_list) if loc_list else "-"
                read_loc_list = locs.get(name, {}).get("reads", [])[:2]
                read_loc_str = "; ".join(f"{l['file']}:{l['line']}" for l in read_loc_list) if read_loc_list else "-"
                parts.append(f"<tr><td style='font-family:monospace'>{_escape_html(name)}</td><td>{wr}</td><td>{rd}</td>"
                             f"<td style='font-size:11px'>{_escape_html(ex_str)}</td><td style='font-size:10px'>{_escape_html(loc_str)}</td>"
                             f"<td style='font-size:10px'>{_escape_html(read_loc_str)}</td></tr>")
            parts.append("</table></div></details>")

        # 2. Write-only
        wo_list = irc.get("write_only", [])
        if wo_list:
            parts.append(f"<details><summary>只写未读 ({len(wo_list)})</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>变量名</th><th>写次数</th><th>典型变化</th><th>写位置</th><th>风险</th></tr>")
            for name in sorted(wo_list, key=lambda n: -wc.get(n,0)):
                wr = wc.get(name, 0)
                ex = ce.get(name, {})
                ex_str = ", ".join(_fmt_count_value(v, k) for k, v in list(ex.items())[:3]) if ex else "-"
                loc_list = locs.get(name, {}).get("writes", [])[:2]
                loc_str = "; ".join(f"{l['file']}:{l['line']}" for l in loc_list) if loc_list else "-"
                parts.append(f"<tr><td style='font-family:monospace'>{_escape_html(name)}</td><td>{wr}</td>"
                             f"<td style='font-size:11px'>{_escape_html(ex_str)}</td><td style='font-size:10px'>{_escape_html(loc_str)}</td>"
                             f"<td style='color:#ffaa33;font-size:11px'>被赋值但当前未观察到后续功能读取</td></tr>")
            parts.append("</table></div></details>")

        # 3. Read-only
        ro_list = irc.get("read_only", [])
        if ro_list:
            parts.append(f"<details><summary>只读未写 ({len(ro_list)})</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>变量名</th><th>读次数</th><th>风险</th></tr>")
            for name in sorted(ro_list):
                rd = rc.get(name, 0)
                parts.append(f"<tr><td style='font-family:monospace'>{_escape_html(name)}</td><td>{rd}</td>"
                             f"<td style='color:#ffaa33;font-size:11px'>被使用但未观察到写入，可能依赖默认值</td></tr>")
            parts.append("</table></div></details>")

        # 4. Unwritten
        unw_list = irc.get("unwritten", [])
        if unw_list:
            parts.append(f"<details><summary>未写 ({len(unw_list)})</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>变量名</th><th>说明</th></tr>")
            for name in sorted(unw_list):
                parts.append(f"<tr><td style='font-family:monospace'>{_escape_html(name)}</td><td style='color:#888'>当前 A 类测试未触发写入</td></tr>")
            parts.append("</table></div></details>")

        # 5. Unread
        unr_list = irc.get("unread", [])
        if unr_list:
            parts.append(f"<details><summary>未读 ({len(unr_list)})</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>变量名</th><th>说明</th></tr>")
            for name in sorted(unr_list):
                parts.append(f"<tr><td style='font-family:monospace'>{_escape_html(name)}</td><td style='color:#888'>当前 A 类测试未触发读取</td></tr>")
            parts.append("</table></div></details>")

        # 6. Change details (merged from old C internal section)
        changed_list = irc.get("changed", [])
        if changed_list:
            sorted_changed = sorted(changed_list, key=lambda n: -cc.get(n, 0))
            parts.append(f"<details><summary>变化明细 ({len(changed_list)})</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>变量名</th><th>变化次数</th><th>典型变化</th><th>文件位置</th><th>函数</th></tr>")
            for name in sorted_changed:
                cnt = cc.get(name, 0)
                ex = ce.get(name, {})
                ex_str = ", ".join(_fmt_count_value(v, k) for k, v in list(ex.items())[:4]) if ex else "-"
                loc_list = locs.get(name, {}).get("changes", [])[:2]
                loc_parts = []
                func_parts = []
                for l in loc_list:
                    loc_parts.append(f"{l.get('file','?')}:{l.get('line',0)}")
                    func_parts.append(l.get('func', '?'))
                loc_str = "; ".join(loc_parts) if loc_parts else "-"
                func_str = "; ".join(func_parts) if func_parts else "-"
                parts.append(f"<tr><td style='font-family:monospace'>{_escape_html(name)}</td><td>{cnt}</td>"
                             f"<td style='font-size:11px'>{_escape_html(ex_str)}</td>"
                             f"<td style='font-size:10px'>{_escape_html(loc_str)}</td>"
                             f"<td style='font-size:10px'>{_escape_html(func_str)}</td></tr>")
            parts.append("</table></div></details>")

        # 7. Ignored
        ign_list = irc.get("ignored", [])
        ign_reasons = irc.get("ignored_reasons", {})
        if ign_list:
            parts.append(f"<details><summary>忽略变量 ({len(ign_list)})</summary>")
            parts.append("<div class='scroll-box'><table><tr><th>变量名</th><th>忽略原因</th></tr>")
            for name in sorted(ign_list):
                reason = ign_reasons.get(name, "循环变量/临时变量，非业务寄存器")
                parts.append(f"<tr><td style='font-family:monospace'>{_escape_html(name)}</td><td style='color:#888'>{_escape_html(reason)}</td></tr>")
            parts.append("</table></div></details>")
    else:
        parts.append("<p style='color:#ffaa33'>内部寄存器覆盖数据未生成。请确认 trace instrumentation 已启用。</p>")

    # ==================================================================
    # 9. A失败池与复现入口
    # ==================================================================
    parts.append("<h2>A类失败池</h2>")
    if mismatches:
        parts.append(f"<p>共 <b>{len(mismatches)}</b> 条 A 类失败记录</p>")
        parts.append("<div class='scroll-box'><table><tr><th>#</th><th>seed</th><th>类型</th><th>报文特征</th><th>错误摘要</th></tr>")
        for i, m in enumerate(mismatches):
            ft = m.get("failure_type", "?")
            sig_zh = _format_packet_sig_zh(m.get("packet_signature", {}))
            err = m.get("error", "") or str(m.get("mismatches", []))
            err_short = err[:100]
            color = "#ff4466" if ft == "crash" else "#ffaa33"
            parts.append(f"<tr><td>{i+1}</td><td>{m.get('seed','?')}</td><td style='color:{color}'>{ft}</td><td style='font-size:11px'>{_escape_html(sig_zh)}</td><td style='font-size:11px;max-width:300px;word-break:break-all'>{_escape_html(err_short)}</td></tr>")
        parts.append("</table></div>")
    else:
        parts.append("<p class='finder-ok'>当前没有 A 类 crash / mismatch。</p>")

    parts.append("<h2>A失败复现入口</h2>")
    parts.append(
        "<div class='finder-block'>"
        "<p style='margin:4px 0'>将 A 类失败自动转为 D 类定向测试，请在 <code>verify.py</code> 中取消注释：</p>"
        "<pre style='margin:6px 0;font-size:13px;color:#aaa;overflow-x:auto;white-space:pre-wrap;max-height:none'>"
        "from generated.repro_from_a import make_repro_cases\n"
        '# 在 scenario_D(ctx) 中取消注释:\n'
        'yield from make_repro_cases(ctx, scenario="D")\n'
        "</pre>"
        "<p style='margin:4px 0;font-size:12px;color:#888'>"
        "另见: <code>generated/repro_from_a.py</code> (可独立运行), "
        "<code>reports/data/a_repro_cases.json</code> (机器可读)</p></div>"
    )

    parts.append("</body></html>")
    return "\n".join(parts)
'''


# ==================================================================
# framework/trace.py
# ==================================================================


def _gen_framework_trace_py() -> str:
    """Generate framework/trace.py -- B/C/D phase-level trace collector."""
    return r'''"""
framework/trace.py -- TraceCollector for B/C/D phase-level tracing.

Records config writes and snapshot deltas per case.
Outputs bcd_trace.json and bcd_trace_events.jsonl.
"""

from __future__ import annotations

import json
import os
from typing import Any


class TraceCollector:
    """Collect phase-level trace events for B/C/D scenarios only."""

    def __init__(self):
        self._cases: list[dict] = []
        self._events: list[dict] = []
        self._current_case: dict | None = None

    # -- Case lifecycle --

    def begin_case(self, case: Any):
        self._current_case = {
            "name": case.name,
            "scenario": case.scenario or "?",
            "pass": None,
            "error": None,
            "event_count": 0,
            "tags": case.tags or [],
            "description": case.description or "",
            "seed": case.seed,
        }
        self._add_event("init", "meta", "case_begin", 0, None, None, "runner.py", "run")

    def end_case(self, passed: bool, mismatches: list, error: str = "",
                 final_snapshot: dict | None = None):
        if not self._current_case:
            return
        self._current_case["pass"] = passed
        self._current_case["error"] = error or None
        if final_snapshot:
            for fname, val in final_snapshot.items():
                self._add_event("snapshot", "snapshot", fname, 0, None, val,
                                "runner.py", "end_case")
        # Count events AFTER final_snapshot events are added
        self._current_case["event_count"] = sum(
            1 for e in self._events if e.get("case_name") == self._current_case["name"]
        )
        self._cases.append(self._current_case)
        self._current_case = None

    # -- Event recording --

    def _add_event(self, phase: str, kind: str, name: str, index: int,
                   old_val: Any, new_val: Any, source_file: str, source_func: str):
        if not self._current_case:
            return
        ev = {
            "case_name": self._current_case["name"],
            "scenario": self._current_case["scenario"],
            "phase": phase,
            "kind": kind,
            "name": name,
            "index": index,
            "old": old_val,
            "new": new_val,
            "changed": old_val != new_val,
            "source": {
                "file": source_file,
                "function": source_func,
            },
        }
        self._events.append(ev)

    def record_config_write(self, kind: str, name: str, index: int, value: int,
                            width: int, rc: int = 0):
        """Record a single config write event."""
        self._add_event("apply_config", kind, name, index, None, value,
                        "tb_bridge.c",
                        "tb_set_u64" if width > 32 else "tb_set_u32")

    def record_snapshot_delta(self, phase: str, before: dict, after: dict):
        """Record field-level changes between two snapshots."""
        all_fields = set(before.keys()) | set(after.keys())
        for fname in sorted(all_fields):
            old_v = before.get(fname)
            new_v = after.get(fname)
            if old_v != new_v:
                self._add_event(phase, "snapshot", fname, 0, old_v, new_v,
                                "c_project", "forward_tick")

    def record_c_trace_event(self, case_name: str, file: str, line: int,
                             func: str, name: str, old_val: int, new_val: int):
        """Record a C-level TRACE_VAR instrumentation event."""
        if not self._current_case:
            return
        ev = {
            "case_name": case_name,
            "scenario": self._current_case["scenario"],
            "phase": "process_packet",
            "kind": "c_trace",
            "name": name,
            "index": 0,
            "old": old_val,
            "new": new_val,
            "changed": old_val != new_val,
            "source": {
                "file": file,
                "line": line,
                "func": func,
            },
        }
        self._events.append(ev)

    # -- Report generation --

    def build_trace_json(self) -> dict:
        return {
            "summary": {
                "total_cases": len(self._cases),
                "pass": sum(1 for c in self._cases if c.get("pass")),
                "fail": sum(1 for c in self._cases if not c.get("pass")),
                "total_events": len(self._events),
            },
            "cases": self._cases,
            "events": self._events,
        }

    def write_reports(self, data_dir: str):
        """Write bcd_trace.json and bcd_trace_events.jsonl."""
        os.makedirs(data_dir, exist_ok=True)
        trace_json = self.build_trace_json()
        with open(os.path.join(data_dir, "bcd_trace.json"), "w", encoding="utf-8") as f:
            json.dump(trace_json, f, indent=2, ensure_ascii=False)
            f.write("\n")
        with open(os.path.join(data_dir, "bcd_trace_events.jsonl"), "w", encoding="utf-8") as f:
            for ev in self._events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")


class BConfigSweepCollector:
    """Collect detailed per-case data for B = random config + fixed packet.

    Each B case captures: packet, config, actual snapshot, trace_events,
    read_events, mismatches.  Trace/read events are kept in original order
    with sequence numbers.
    """

    def __init__(self):
        self._cases: list[dict] = []
        self._current: dict | None = None
        self._trace_seq: int = 0
        self._read_seq: int = 0

    def begin_case(self, case: Any, packet_hex: str = "",
                   packet_sig: dict | None = None):
        self._current = {
            "scenario": "B",
            "case_name": case.name,
            "seed": case.seed,
            "pass": None,
            "failure_type": "",
            "tags": list(case.tags or []),
            "description": case.description or "",
            "packet_hex": packet_hex,
            "packet_signature": packet_sig or {},
            "packet_len": len(case.packet) if hasattr(case, 'packet') and case.packet else 0,
            "src_port": case.src_port,
            "config": {},
            "actual": {},
            "mismatches": [],
            "trace_events": [],
            "read_events": [],
            "error": "",
        }
        self._trace_seq = 0
        self._read_seq = 0

    def set_config(self, config: dict):
        if self._current:
            self._current["config"] = config

    def set_actual(self, actual: dict):
        if self._current:
            self._current["actual"] = actual

    def add_trace_event(self, name: str, old_v: int, new_v: int,
                        file: str = "", line: int = 0, func: str = ""):
        if not self._current:
            return
        self._trace_seq += 1
        self._current["trace_events"].append({
            "seq": self._trace_seq,
            "name": name,
            "old": old_v,
            "new": new_v,
            "file": file,
            "line": line,
            "func": func,
            "phase": "process_packet",
        })

    def add_read_event(self, name: str, val: int,
                       file: str = "", line: int = 0, func: str = ""):
        if not self._current:
            return
        self._read_seq += 1
        self._current["read_events"].append({
            "seq": self._read_seq,
            "name": name,
            "value": val,
            "file": file,
            "line": line,
            "func": func,
            "phase": "process_packet",
        })

    def end_case(self, passed: bool, mismatches: list,
                 actual: dict | None = None, error: str = ""):
        if not self._current:
            return
        self._current["pass"] = passed
        self._current["mismatches"] = mismatches
        self._current["error"] = error
        self._current["failure_type"] = "crash" if error and "crash" in str(error).lower() else ("mismatch" if mismatches else "")
        if actual:
            self._current["actual"] = actual
        self._cases.append(self._current)
        self._current = None

    def build_report(self) -> dict:
        cases = self._cases
        # Summaries
        pass_n = sum(1 for c in cases if c.get("pass"))
        crash_n = sum(1 for c in cases if c.get("failure_type") == "crash")
        mismatch_n = sum(1 for c in cases if c.get("failure_type") == "mismatch")
        trace_n = sum(len(c.get("trace_events", [])) for c in cases)
        read_n = sum(len(c.get("read_events", [])) for c in cases)
        files = set()
        funcs = set()
        for c in cases:
            for ev in c.get("trace_events", []):
                if ev.get("file"): files.add(ev["file"])
                if ev.get("func"): funcs.add(ev["func"])
            for ev in c.get("read_events", []):
                if ev.get("file"): files.add(ev["file"])
                if ev.get("func"): funcs.add(ev["func"])
        # Packet groups
        pkt_groups: dict[str, dict] = {}
        for c in cases:
            sig_str = json.dumps(c.get("packet_signature", {}), sort_keys=True)
            if sig_str not in pkt_groups:
                pkt_groups[sig_str] = {
                    "packet_signature": c.get("packet_signature", {}),
                    "packet_hex": c.get("packet_hex", ""),
                    "case_names": [],
                }
            pkt_groups[sig_str]["case_names"].append(c.get("case_name", ""))

        # --- Unified value formatter: integers -> hex display ---
        def _fmt_val_hex(v) -> str:
            """Convert an integer to 0xHEX string for display. Non-integers kept as-is."""
            if isinstance(v, bool):
                return str(v)
            if isinstance(v, int):
                return f"0x{v:X}" if v >= 0 else str(v)
            if isinstance(v, float) and v == int(v):
                return f"0x{int(v):X}"
            if isinstance(v, str):
                # Try parsing as decimal integer
                try:
                    iv = int(v)
                    if not v.startswith("0x") and not v.startswith("0X"):
                        return f"0x{iv:X}"
                except (ValueError, TypeError):
                    pass
                # Already hex string?
                if v.startswith("0x") or v.startswith("0X"):
                    return v
            return str(v)

        def _fmt_dict_hex(d: dict) -> dict:
            """Return a copy of dict with all integer values converted to hex display strings."""
            result = {}
            for k, v in d.items():
                if isinstance(v, dict):
                    result[k] = _fmt_dict_hex(v)
                elif isinstance(v, list):
                    result[k] = [_fmt_val_hex(x) if isinstance(x, (int, float)) else x for x in v]
                elif isinstance(v, (int, float)):
                    result[k] = _fmt_val_hex(v)
                else:
                    result[k] = v
            return result

        # --- Output clustering: group cases by actual snapshot ---
        def _make_actual_sig(actual: dict) -> str:
            """Stable signature from actual output values."""
            if not actual:
                return "no_output"
            return json.dumps(dict(sorted(actual.items())), sort_keys=True, default=str)

        clusters: dict[str, dict] = {}
        for i, c in enumerate(cases):
            sig = _make_actual_sig(c.get("actual", {}))
            if sig not in clusters:
                clusters[sig] = {
                    "cluster_id": f"cluster_{len(clusters)}",
                    "signature": sig,
                    "case_count": 0,
                    "cases": [],
                    "representative_case": c.get("case_name", ""),
                    "status_summary": {"pass": 0, "mismatch": 0, "crash": 0},
                    "actual_summary": c.get("actual", {}),
                    "actual_summary_display": _fmt_dict_hex(c.get("actual", {})),
                }
            cl = clusters[sig]
            cl["case_count"] += 1
            cl["cases"].append(c.get("case_name", ""))
            if c.get("failure_type") == "crash":
                cl["status_summary"]["crash"] += 1
            elif c.get("failure_type") == "mismatch":
                cl["status_summary"]["mismatch"] += 1
            else:
                cl["status_summary"]["pass"] += 1
        output_clusters = sorted(clusters.values(), key=lambda x: -x["case_count"])

        # --- Per-case enhanced ---
        per_case_enhanced = []
        for i, c in enumerate(cases):
            sig = _make_actual_sig(c.get("actual", {}))
            cid = clusters[sig]["cluster_id"]
            # Extract key config values (non-empty register values)
            regs = c.get("config", {}).get("registers", {})
            key_cfg = {}
            for rn, rv in regs.items():
                if isinstance(rv, dict):
                    for idx, v in rv.items():
                        key_cfg[f"{rn}[{idx}]"] = v
                elif rv is not None:
                    key_cfg[rn] = rv
            # changed global count
            changed_globals = sum(1 for ev in c.get("trace_events", []) if ev.get("new") != ev.get("old"))
            per_case_enhanced.append({
                "case_id": i,
                "case_name": c.get("case_name", ""),
                "output_cluster_id": cid,
                "config_hash": hash(json.dumps(c.get("config", {}), sort_keys=True, default=str)) & 0xFFFFFFFF,
                "status": "crash" if c.get("failure_type") == "crash" else ("mismatch" if c.get("failure_type") == "mismatch" else "pass"),
                "changed_global_count": changed_globals,
                "changed_internal_count": changed_globals,
                "read_var_count": len(c.get("read_events", [])),
                "key_config_values": key_cfg,
                "key_config_values_display": {k: _fmt_val_hex(v) for k, v in key_cfg.items()},
            })

        # --- Config diff summary ---
        # Collect all config field values across cases, grouped by cluster
        config_diff_summary = []
        _all_cfg_fields: dict[str, dict] = {}  # field_name -> {cluster_id: {value: count}}
        for i, c in enumerate(cases):
            sig = _make_actual_sig(c.get("actual", {}))
            cid = clusters[sig]["cluster_id"]
            regs = c.get("config", {}).get("registers", {})
            for rn, rv in regs.items():
                if isinstance(rv, dict):
                    for idx, v in rv.items():
                        fname = f"{rn}[{idx}]"
                        _all_cfg_fields.setdefault(fname, {}).setdefault(cid, {})
                        vk = f"0x{int(v):X}" if isinstance(v, (int, float)) else str(v)
                        _all_cfg_fields[fname][cid][vk] = _all_cfg_fields[fname][cid].get(vk, 0) + 1
                elif rv is not None:
                    _all_cfg_fields.setdefault(rn, {}).setdefault(cid, {})
                    vk = f"0x{int(rv):X}" if isinstance(rv, (int, float)) else str(rv)
                    _all_cfg_fields[rn][cid][vk] = _all_cfg_fields[rn][cid].get(vk, 0) + 1

        for fname, cluster_dist in sorted(_all_cfg_fields.items()):
            # Aggregate values across all clusters
            all_vals: dict[str, int] = {}
            for cid, vd in cluster_dist.items():
                for vk, cnt in vd.items():
                    all_vals[vk] = all_vals.get(vk, 0) + cnt
            # Heuristic: if a field's values distribute differently across clusters, it may affect output
            may_affect = len(cluster_dist) > 1 and len(all_vals) > 1
            config_diff_summary.append({
                "name": fname,
                "values": dict(sorted(all_vals.items(), key=lambda x: -x[1])),
                "cluster_distribution": cluster_dist,
                "may_affect_output": may_affect,
            })

        return {
            "summary": {
                "case_count": len(cases),
                "pass_count": pass_n,
                "crash_count": crash_n,
                "mismatch_count": mismatch_n,
                "trace_event_count": trace_n,
                "read_event_count": read_n,
                "files": sorted(files),
                "functions": sorted(funcs),
                "cluster_count": len(output_clusters),
            },
            "packet_groups": list(pkt_groups.values()),
            "cases": cases,
            "output_clusters": output_clusters,
            "config_diff_summary": config_diff_summary,
            "per_case_enhanced": per_case_enhanced,
        }

    def write_reports(self, data_dir: str):
        """Write b_config_sweep.json and b_config_sweep_events.jsonl."""
        import os as _os
        _os.makedirs(data_dir, exist_ok=True)
        report = self.build_report()
        # Main JSON
        with open(_os.path.join(data_dir, "b_config_sweep.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
            f.write("\n")
        # Events JSONL (interleaved trace + read)
        with open(_os.path.join(data_dir, "b_config_sweep_events.jsonl"), "w", encoding="utf-8") as f:
            for c in report["cases"]:
                cn = c.get("case_name", "?")
                for ev in c.get("trace_events", []):
                    ev_out = {"case_name": cn, "scenario": "B", "event_type": "WRITE"}
                    ev_out.update(ev)
                    f.write(json.dumps(ev_out, ensure_ascii=False) + "\n")
                for ev in c.get("read_events", []):
                    ev_out = {"case_name": cn, "scenario": "B", "event_type": "READ"}
                    ev_out.update(ev)
                    f.write(json.dumps(ev_out, ensure_ascii=False) + "\n")


class CPacketSweepCollector:
    """Collect detailed per-case data for C = fixed config + varied packet.

    Each C case captures: packet, config, actual snapshot, trace_events,
    read_events, mismatches.  Trace/read events are kept in original order
    with sequence numbers.
    """

    def __init__(self):
        self._cases: list[dict] = []
        self._current: dict | None = None
        self._trace_seq: int = 0
        self._read_seq: int = 0

    def begin_case(self, case: Any, packet_hex: str = "",
                   packet_sig: dict | None = None):
        self._current = {
            "scenario": "C",
            "case_name": case.name,
            "seed": case.seed,
            "pass": None,
            "failure_type": "",
            "tags": list(case.tags or []),
            "description": case.description or "",
            "packet_hex": packet_hex,
            "packet_signature": packet_sig or {},
            "packet_len": len(case.packet) if hasattr(case, 'packet') and case.packet else 0,
            "src_port": case.src_port,
            "config": {},
            "actual": {},
            "mismatches": [],
            "trace_events": [],
            "read_events": [],
            "error": "",
        }
        self._trace_seq = 0
        self._read_seq = 0

    def set_config(self, config: dict):
        if self._current:
            self._current["config"] = config

    def set_actual(self, actual: dict):
        if self._current:
            self._current["actual"] = actual

    def add_trace_event(self, name: str, old_v: int, new_v: int,
                        file: str = "", line: int = 0, func: str = ""):
        if not self._current:
            return
        self._trace_seq += 1
        self._current["trace_events"].append({
            "seq": self._trace_seq,
            "name": name,
            "old": old_v,
            "new": new_v,
            "file": file,
            "line": line,
            "func": func,
            "phase": "process_packet",
        })

    def add_read_event(self, name: str, val: int,
                       file: str = "", line: int = 0, func: str = ""):
        if not self._current:
            return
        self._read_seq += 1
        self._current["read_events"].append({
            "seq": self._read_seq,
            "name": name,
            "value": val,
            "file": file,
            "line": line,
            "func": func,
            "phase": "process_packet",
        })

    def end_case(self, passed: bool, mismatches: list,
                 actual: dict | None = None, error: str = ""):
        if not self._current:
            return
        self._current["pass"] = passed
        self._current["mismatches"] = mismatches
        self._current["error"] = error
        self._current["failure_type"] = "crash" if error and "crash" in str(error).lower() else ("mismatch" if mismatches else "")
        if actual:
            self._current["actual"] = actual
        self._cases.append(self._current)
        self._current = None

    def build_report(self) -> dict:
        cases = self._cases
        # Summaries
        pass_n = sum(1 for c in cases if c.get("pass"))
        crash_n = sum(1 for c in cases if c.get("failure_type") == "crash")
        mismatch_n = sum(1 for c in cases if c.get("failure_type") == "mismatch")
        trace_n = sum(len(c.get("trace_events", [])) for c in cases)
        read_n = sum(len(c.get("read_events", [])) for c in cases)
        files = set()
        funcs = set()
        for c in cases:
            for ev in c.get("trace_events", []):
                if ev.get("file"): files.add(ev["file"])
                if ev.get("func"): funcs.add(ev["func"])
            for ev in c.get("read_events", []):
                if ev.get("file"): files.add(ev["file"])
                if ev.get("func"): funcs.add(ev["func"])

        # Fixed config summary (all C cases share same config)
        fixed_cfg_summary = {}
        if cases:
            cfg0 = cases[0].get("config", {})
            regs = cfg0.get("registers", {})
            fixed_cfg_summary = {
                "register_count": len(regs),
                "registers": regs,
                "globals": cfg0.get("globals", {}),
            }

        # --- Packet distribution ---
        pkt_dist = {
            "ethertype": {},
            "tagged": 0, "untagged": 0,
            "dmac_type": {},
            "vid_bins": {},
            "dscp_bins": {},
            "len_bins": {},
        }
        for c in cases:
            sig = c.get("packet_signature", {})
            et = sig.get("outer_ethertype", "?")
            pkt_dist["ethertype"][et] = pkt_dist["ethertype"].get(et, 0) + 1
            vlan = sig.get("vlan_mode", "untagged")
            if vlan == "tagged":
                pkt_dist["tagged"] += 1
            else:
                pkt_dist["untagged"] += 1
            dmac = sig.get("dmac_type", "?")
            pkt_dist["dmac_type"][dmac] = pkt_dist["dmac_type"].get(dmac, 0) + 1
            vidb = sig.get("vid_bin", "?")
            pkt_dist["vid_bins"][vidb] = pkt_dist["vid_bins"].get(vidb, 0) + 1
            dscpb = sig.get("dscp_bin", "n/a")
            pkt_dist["dscp_bins"][dscpb] = pkt_dist["dscp_bins"].get(dscpb, 0) + 1
            lenb = sig.get("len_bin", "?")
            pkt_dist["len_bins"][lenb] = pkt_dist["len_bins"].get(lenb, 0) + 1

        # --- Unified value formatter ---
        def _fmt_val_hex(v) -> str:
            if isinstance(v, bool):
                return str(v)
            if isinstance(v, int):
                return f"0x{v:X}" if v >= 0 else str(v)
            if isinstance(v, float) and v == int(v):
                return f"0x{int(v):X}"
            if isinstance(v, str):
                try:
                    iv = int(v)
                    if not v.startswith("0x") and not v.startswith("0X"):
                        return f"0x{iv:X}"
                except (ValueError, TypeError):
                    pass
                if v.startswith("0x") or v.startswith("0X"):
                    return v
            return str(v)

        def _fmt_dict_hex(d: dict) -> dict:
            result = {}
            for k, v in d.items():
                if isinstance(v, dict):
                    result[k] = _fmt_dict_hex(v)
                elif isinstance(v, list):
                    result[k] = [_fmt_val_hex(x) if isinstance(x, (int, float)) else x for x in v]
                elif isinstance(v, (int, float)):
                    result[k] = _fmt_val_hex(v)
                else:
                    result[k] = v
            return result

        # --- Output clustering: group cases by actual snapshot ---
        def _make_actual_sig(actual: dict) -> str:
            if not actual:
                return "no_output"
            return json.dumps(dict(sorted(actual.items())), sort_keys=True, default=str)

        clusters: dict[str, dict] = {}
        for i, c in enumerate(cases):
            sig = _make_actual_sig(c.get("actual", {}))
            if sig not in clusters:
                clusters[sig] = {
                    "cluster_id": f"cluster_{len(clusters)}",
                    "signature": sig,
                    "case_count": 0,
                    "cases": [],
                    "representative_case": c.get("case_name", ""),
                    "status_summary": {"pass": 0, "mismatch": 0, "crash": 0},
                    "actual_summary": c.get("actual", {}),
                    "actual_summary_display": _fmt_dict_hex(c.get("actual", {})),
                }
            cl = clusters[sig]
            cl["case_count"] += 1
            cl["cases"].append(c.get("case_name", ""))
            if c.get("failure_type") == "crash":
                cl["status_summary"]["crash"] += 1
            elif c.get("failure_type") == "mismatch":
                cl["status_summary"]["mismatch"] += 1
            else:
                cl["status_summary"]["pass"] += 1
        output_clusters = sorted(clusters.values(), key=lambda x: -x["case_count"])

        # --- Per-case enhanced ---
        per_case_enhanced = []
        for i, c in enumerate(cases):
            sig = _make_actual_sig(c.get("actual", {}))
            cid = clusters[sig]["cluster_id"]
            changed_globals = sum(1 for ev in c.get("trace_events", []) if ev.get("new") != ev.get("old"))
            per_case_enhanced.append({
                "case_id": i,
                "case_name": c.get("case_name", ""),
                "output_cluster_id": cid,
                "status": "crash" if c.get("failure_type") == "crash" else ("mismatch" if c.get("failure_type") == "mismatch" else "pass"),
                "changed_global_count": changed_globals,
                "changed_internal_count": changed_globals,
                "read_var_count": len(c.get("read_events", [])),
                "packet_signature": c.get("packet_signature", {}),
            })

        # --- Packet diff summary ---
        # Collect packet field values across cases, grouped by cluster
        packet_diff_summary = []
        _all_pkt_fields: dict[str, dict] = {}
        for i, c in enumerate(cases):
            sig = _make_actual_sig(c.get("actual", {}))
            cid = clusters[sig]["cluster_id"]
            psig = c.get("packet_signature", {})
            # Flatten key fields
            for fk in ["outer_ethertype", "vlan_mode", "inner_ethertype", "dmac_type", "len_bin", "dscp_bin", "vid_bin"]:
                fv = psig.get(fk, "?")
                if fv and fv != "?" and fv != "none":
                    _all_pkt_fields.setdefault(fk, {}).setdefault(cid, {})
                    vk = str(fv)
                    _all_pkt_fields[fk][cid][vk] = _all_pkt_fields[fk][cid].get(vk, 0) + 1

        for fname in sorted(_all_pkt_fields.keys()):
            cluster_dist = _all_pkt_fields[fname]
            all_vals: dict[str, int] = {}
            for cid, vd in cluster_dist.items():
                for vk, cnt in vd.items():
                    all_vals[vk] = all_vals.get(vk, 0) + cnt
            may_affect = len(cluster_dist) > 1 and len(all_vals) > 1
            packet_diff_summary.append({
                "name": fname,
                "values": dict(sorted(all_vals.items(), key=lambda x: -x[1])),
                "cluster_distribution": cluster_dist,
                "may_affect_output": may_affect,
            })

        return {
            "scenario": "C",
            "summary": {
                "case_count": len(cases),
                "pass_count": pass_n,
                "crash_count": crash_n,
                "mismatch_count": mismatch_n,
                "trace_event_count": trace_n,
                "read_event_count": read_n,
                "files": sorted(files),
                "functions": sorted(funcs),
                "cluster_count": len(output_clusters),
            },
            "fixed_config_summary": fixed_cfg_summary,
            "packet_distribution": pkt_dist,
            "output_clusters": output_clusters,
            "packet_diff_summary": packet_diff_summary,
            "per_case_enhanced": per_case_enhanced,
            "cases": cases,
        }

    def write_reports(self, data_dir: str):
        """Write c_packet_sweep.json and c_packet_sweep_events.jsonl."""
        import os as _os
        _os.makedirs(data_dir, exist_ok=True)
        report = self.build_report()
        # Main JSON
        with open(_os.path.join(data_dir, "c_packet_sweep.json"), "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)
            f.write("\n")
        # Events JSONL (interleaved trace + read)
        with open(_os.path.join(data_dir, "c_packet_sweep_events.jsonl"), "w", encoding="utf-8") as f:
            for c in report["cases"]:
                cn = c.get("case_name", "?")
                for ev in c.get("trace_events", []):
                    ev_out = {"case_name": cn, "scenario": "C", "event_type": "WRITE"}
                    ev_out.update(ev)
                    f.write(json.dumps(ev_out, ensure_ascii=False) + "\n")
                for ev in c.get("read_events", []):
                    ev_out = {"case_name": cn, "scenario": "C", "event_type": "READ"}
                    ev_out.update(ev)
                    f.write(json.dumps(ev_out, ensure_ascii=False) + "\n")
'''


# ==================================================================
# framework/trace_html.py
# ==================================================================


def _gen_framework_trace_html_py() -> str:
    """Generate framework/trace_html.py -- BCD trace HTML report."""
    return r'''"""
framework/trace_html.py -- Generate self-contained bcd_trace.html.
"""

from __future__ import annotations

import json
import os
from typing import Any


def _esc(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def generate_bcd_html(data_dir: str, html_dir: str):
    """Generate reports/html/bcd_trace.html from bcd_trace.json."""
    os.makedirs(html_dir, exist_ok=True)
    trace_path = os.path.join(data_dir, "bcd_trace.json")
    if not os.path.exists(trace_path):
        return
    with open(trace_path, "r", encoding="utf-8") as f:
        trace = json.load(f)

    html = _build_html(trace)
    out_path = os.path.join(html_dir, "bcd_trace.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def _build_html(trace: dict) -> str:
    summary = trace.get("summary", {})
    cases = trace.get("cases", [])
    events = trace.get("events", [])

    # Build event lookup by case name
    ev_by_case: dict[str, list] = {}
    for ev in events:
        cn = ev.get("case_name", "?")
        ev_by_case.setdefault(cn, []).append(ev)

    parts = []
    parts.append("<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>")
    parts.append("<title>BCD Trace Report - 8m L2 Switch</title>")
    parts.append("<style>")
    parts.append("body{font-family:system-ui,sans-serif;background:#1a1a2e;color:#e0e0e0;margin:20px;max-width:1280px;margin-left:auto;margin-right:auto;overflow-x:hidden}")
    parts.append("h1,h2{color:#00d4ff} table{border-collapse:collapse;width:100%;margin:8px 0}")
    parts.append("th,td{border:1px solid #333;padding:4px 8px;text-align:left;font-size:13px}")
    parts.append("th{background:#16213e;color:#00d4ff} td{background:#0f3460}")
    parts.append(".pass{color:#00ff88} .fail{color:#ff4466}")
    parts.append("details{margin:8px 0;background:#0f3460;padding:8px;border-radius:4px}")
    parts.append("summary{cursor:pointer;color:#00d4ff}")
    parts.append("pre{background:#1a1a2e;padding:8px;border-radius:4px;color:#aaa;white-space:pre-wrap;word-break:break-word;overflow-x:auto;max-height:360px}")
    parts.append(".stat-box{display:inline-block;margin:8px;padding:12px 20px;background:#16213e;border-radius:8px;text-align:center}")
    parts.append(".stat-val{font-size:24px;font-weight:bold;color:#00d4ff}")
    parts.append(".changed{color:#ffaa00}")
    parts.append(".scroll-table{max-height:480px;overflow:auto}")
    parts.append("</style></head><body>")

    # Overview
    total_c = summary.get("total_cases", 0)
    pass_c = summary.get("pass", 0)
    fail_c = summary.get("fail", 0)
    total_ev = summary.get("total_events", 0)
    parts.append("<h1>BCD Trace Report</h1>")
    parts.append("<div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{total_c}</div>BCD Cases</div>")
    parts.append(f"<div class='stat-box'><div class='stat-val pass'>{pass_c}</div>Passed</div>")
    parts.append(f"<div class='stat-box'><div class='stat-val fail'>{fail_c}</div>Failed</div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{total_ev}</div>Events</div>")
    parts.append("</div>")

    # Case List
    parts.append("<h2>Case List</h2>")
    parts.append("<div class='scroll-table'><table><tr><th>Scenario</th><th>Name</th><th>Pass</th><th>Events</th><th>Tags</th><th>Description</th></tr>")
    for c in cases:
        sc = c.get("scenario", "?")
        name = c.get("name", "?")
        ok = c.get("pass", False)
        ec = c.get("event_count", 0)
        tags = ", ".join(c.get("tags", []))
        desc = c.get("description", "")
        cls = "pass" if ok else "fail"
        parts.append(f"<tr><td>{_esc(sc)}</td><td>{_esc(name)}</td><td class='{cls}'>{ok}</td><td>{ec}</td><td>{_esc(tags)}</td><td>{_esc(desc)}</td></tr>")
    parts.append("</table></div>")

    # Config Writes (all apply_config events)
    cfg_events = [e for e in events if e.get("phase") == "apply_config"]
    parts.append("<h2>Config Writes</h2>")
    if cfg_events:
        parts.append("<div class='scroll-table'><table><tr><th>Case</th><th>Kind</th><th>Name</th><th>Index</th><th>Value</th><th>Source</th></tr>")
        for ev in cfg_events:
            parts.append(
                f"<tr><td>{_esc(ev.get('case_name','?'))}</td>"
                f"<td>{_esc(ev.get('kind','?'))}</td>"
                f"<td>{_esc(ev.get('name','?'))}</td>"
                f"<td>{ev.get('index',0)}</td>"
                f"<td>{ev.get('new','?')}</td>"
                f"<td>{_esc(ev.get('source',{}).get('file','?'))}</td></tr>"
            )
        parts.append("</table></div>")
    else:
        parts.append("<p>No config write events.</p>")

    # Snapshot Deltas
    snap_events = [e for e in events if e.get("kind") == "snapshot" and e.get("changed")]
    parts.append("<h2>Snapshot Deltas</h2>")
    if snap_events:
        parts.append("<div class='scroll-table'><table><tr><th>Case</th><th>Phase</th><th>Field</th><th>Old</th><th>New</th></tr>")
        for ev in snap_events:
            parts.append(
                f"<tr><td>{_esc(ev.get('case_name','?'))}</td>"
                f"<td>{_esc(ev.get('phase','?'))}</td>"
                f"<td>{_esc(ev.get('name','?'))}</td>"
                f"<td>{ev.get('old','?')}</td>"
                f"<td class='changed'>{ev.get('new','?')}</td></tr>"
            )
        parts.append("</table></div>")
    else:
        parts.append("<p>No snapshot delta events.</p>")

    # Per-case trace details
    parts.append("<h2>Per-Case Trace Details</h2>")
    for c in cases:
        cn = c.get("name", "?")
        ok = c.get("pass", False)
        cevs = ev_by_case.get(cn, [])
        err = c.get("error")
        cls = "pass" if ok else "fail"
        parts.append(f"<details><summary class='{cls}'>[{c.get('scenario','?')}] {_esc(cn)} ({len(cevs)} events)</summary>")
        if err:
            parts.append(f"<p class='fail'>Error: {_esc(err)}</p>")
        if cevs:
            parts.append("<table><tr><th>Phase</th><th>Kind</th><th>Name</th><th>Old</th><th>New</th><th>Source</th></tr>")
            for ev in cevs:
                ch = "changed" if ev.get("changed") else ""
                src = ev.get("source", {})
                if ev.get("kind") == "c_trace":
                    src_str = f"{src.get('file','?')}:{src.get('line',0)} {src.get('func','?')}"
                else:
                    src_str = src.get("function", src.get("file", "?"))
                parts.append(
                    f"<tr class='{ch}'><td>{_esc(ev.get('phase','?'))}</td>"
                    f"<td>{_esc(ev.get('kind','?'))}</td>"
                    f"<td style='font-family:monospace'>{_esc(ev.get('name','?'))}</td>"
                    f"<td>{ev.get('old','?')}</td>"
                    f"<td>{ev.get('new','?')}</td>"
                    f"<td style='font-family:monospace;font-size:11px'>{_esc(src_str)}</td></tr>"
                )
            parts.append("</table>")
        parts.append("</details>")
    if not cases:
        parts.append("<p>No B/C/D cases to trace.</p>")

    parts.append("</body></html>")
    return "\n".join(parts)


def generate_b_config_sweep_html(data_dir: str, html_dir: str):
    """Generate reports/html/b_config_sweep.html from b_config_sweep.json."""
    os.makedirs(html_dir, exist_ok=True)
    sweep_path = os.path.join(data_dir, "b_config_sweep.json")
    if not os.path.exists(sweep_path):
        return
    with open(sweep_path, "r", encoding="utf-8") as f:
        report = json.load(f)
    html = _build_b_sweep_html(report)
    out_path = os.path.join(html_dir, "b_config_sweep.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def _build_b_sweep_html(report: dict) -> str:
    summary = report.get("summary", {})
    cases = report.get("cases", [])
    pkt_groups = report.get("packet_groups", [])

    def _fmt_val_hex(v) -> str:
        """Convert integer to 0xHEX for display; non-integers kept as-is."""
        if isinstance(v, bool):
            return str(v)
        if isinstance(v, int):
            return f"0x{v:X}" if v >= 0 else str(v)
        if isinstance(v, float) and v == int(v):
            return f"0x{int(v):X}"
        if isinstance(v, str):
            try:
                iv = int(v)
                if not v.startswith("0x") and not v.startswith("0X"):
                    return f"0x{iv:X}"
            except (ValueError, TypeError):
                pass
            if v.startswith("0x") or v.startswith("0X"):
                return v
        return str(v)

    parts = []
    parts.append("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='UTF-8'>")
    parts.append("<title>B 类多配置对比报告 - 8m L2 Switch</title>")
    parts.append("<style>")
    parts.append("body{font-family:system-ui,sans-serif;background:#1a1a2e;color:#e0e0e0;margin:20px;max-width:1320px;margin-left:auto;margin-right:auto}")
    parts.append("h1,h2{color:#00d4ff} table{border-collapse:collapse;width:100%;margin:8px 0}")
    parts.append("th,td{border:1px solid #333;padding:4px 8px;text-align:left;font-size:13px}")
    parts.append("th{background:#16213e;color:#00d4ff} td{background:#0f3460}")
    parts.append(".pass{color:#00ff88} .fail{color:#ff4466}")
    parts.append("details{margin:8px 0;background:#0f3460;padding:8px;border-radius:4px}")
    parts.append("summary{cursor:pointer;color:#00d4ff}")
    parts.append("pre{background:#1a1a2e;padding:8px;border-radius:4px;color:#aaa;white-space:pre-wrap;word-break:break-word;overflow-x:auto;max-height:360px}")
    parts.append(".stat-box{display:inline-block;margin:8px;padding:12px 20px;background:#16213e;border-radius:8px;text-align:center}")
    parts.append(".stat-val{font-size:24px;font-weight:bold;color:#00d4ff}")
    parts.append(".scroll-box{max-height:480px;overflow:auto}")
    parts.append(".cfg-detail summary{font-size:13px;color:#00d4ff;padding:4px 0}")
    parts.append(".cfg-detail .sub-details{margin-left:16px;background:#0a2640;padding:4px 8px;border-radius:3px}")
    parts.append("</style></head><body>")

    # ================================================================
    # 1. B 类报告概览
    # ================================================================
    parts.append("<h1>B 类多配置对比报告</h1>")
    parts.append("<p style='color:#888;font-size:13px'>B = 随机配置 + 特定报文。同一固定报文在不同随机配置下的路径对比。</p>")

    parts.append("<h2>总览</h2><div>")
    stats = [
        ("B case 总数", summary.get("case_count", 0)),
        ("pass", summary.get("pass_count", 0)),
        ("crash", summary.get("crash_count", 0)),
        ("mismatch", summary.get("mismatch_count", 0)),
        ("trace event 总数", summary.get("trace_event_count", 0)),
        ("read event 总数", summary.get("read_event_count", 0)),
        ("涉及 C 文件数", len(summary.get("files", []))),
        ("涉及函数数", len(summary.get("functions", []))),
    ]
    for label, val in stats:
        cls = "fail" if label in ("crash", "mismatch") and val > 0 else ""
        parts.append(f"<div class='stat-box'><div class='stat-val {cls}'>{val}</div><div class='stat-label' style='font-size:11px;color:#888'>{label}</div></div>")
    parts.append("</div>")

    # ================================================================
    # 2. 固定报文摘要
    # ================================================================
    parts.append("<h2>固定报文摘要</h2>")
    if pkt_groups:
        for pg in pkt_groups:
            sig = pg.get("packet_signature", {})
            phex = pg.get("packet_hex", "")
            cnames = pg.get("case_names", [])
            sig_str = ", ".join(f"{k}={v}" for k, v in sig.items())
            parts.append(f"<details><summary>报文: {_esc(sig_str)} ({len(cnames)} cases)</summary>")
            parts.append(f"<p style='font-size:11px;color:#888'>涉及 case: {_esc(', '.join(cnames[:10]))}{'...' if len(cnames)>10 else ''}</p>")
            parts.append(f"<pre>{_esc(phex)}</pre>")
            parts.append("</details>")
    else:
        parts.append("<p style='color:#888'>无固定报文数据</p>")

    # ================================================================
    # 3. 输出模式聚类
    # ================================================================
    clusters = report.get("output_clusters", [])
    enhanced = report.get("per_case_enhanced", [])
    cid_map = {e.get("case_name",""): e.get("output_cluster_id","") for e in enhanced}
    parts.append("<h2>输出模式聚类</h2>")
    if clusters:
        parts.append(f"<p style='font-size:13px;color:#888'>共 {len(clusters)} 个输出模式</p>")
        parts.append("<div class='scroll-box'><table>")
        parts.append("<tr><th>输出模式</th><th>Case 数量</th><th>状态统计</th><th>代表 Case</th><th>输出摘要</th></tr>")
        for cl in clusters:
            cid = cl.get("cluster_id", "?")
            cnt = cl.get("case_count", 0)
            st = cl.get("status_summary", {})
            st_str = f"pass:{st.get('pass',0)} mismatch:{st.get('mismatch',0)} crash:{st.get('crash',0)}"
            rep = cl.get("representative_case", "?")
            asum_raw = cl.get("actual_summary_display", cl.get("actual_summary", {}))
            asum_str = ", ".join(f"{k}={v}" for k, v in sorted(asum_raw.items())[:8]) if asum_raw else "-"
            case_list = cl.get("cases", [])
            parts.append(
                f"<tr><td style='font-family:monospace'>{_esc(cid)}</td>"
                f"<td>{cnt}</td><td style='font-size:11px'>{_esc(st_str)}</td>"
                f"<td style='font-size:11px'>{_esc(rep)}</td>"
                f"<td style='font-size:11px'>{_esc(asum_str)}</td></tr>")
            if len(case_list) > 1:
                parts.append(
                    f"<tr><td colspan='5' style='font-size:11px;color:#888'>"
                    f"包含 case: {_esc(', '.join(case_list[:20]))}"
                    f"{'...' if len(case_list)>20 else ''}</td></tr>")
        parts.append("</table></div>")
    else:
        parts.append("<p style='color:#888'>无输出模式数据</p>")

    # ================================================================
    # 4. Case 配置详情（折叠模块）
    # ================================================================
    parts.append("<h2>Case 配置详情</h2>")
    parts.append("<p style='font-size:12px;color:#888'>每个 case 的完整配置，包含 Registers / Globals / Tables。单击展开查看。</p>")

    # Build lookup for per_case_enhanced
    pce_map = {e.get("case_name",""): e for e in enhanced}

    for i, c in enumerate(cases):
        cn = c.get("case_name", "?")
        ok = c.get("pass", False)
        cls = "pass" if ok else "fail"
        pce = pce_map.get(cn, {})
        cid = pce.get("output_cluster_id", "-")
        tn = len(c.get("trace_events", []))
        rn = len(c.get("read_events", []))
        seed = c.get("seed", "-")

        # Summary line
        summary_line = f"[{i+1}] {_esc(cn)} | {_esc(cid)} | {'pass' if ok else 'FAIL'} | trace={tn} read={rn} | seed={seed}"
        parts.append(f"<details class='cfg-detail'><summary class='{cls}'>{summary_line}</summary>")

        # -- 4a. 关键配置摘要 --
        parts.append("<p style='font-size:13px;color:#00d4ff;margin-top:8px'>关键配置摘要</p>")
        kcfg = pce.get("key_config_values_display", pce.get("key_config_values", {}))
        if kcfg:
            max_display = 120
            kitems = list(kcfg.items())
            display_items = kitems[:max_display]
            parts.append("<div class='scroll-box'><table>")
            parts.append("<tr><th>配置项</th><th>值</th></tr>")
            for k, v in display_items:
                vd = _fmt_val_hex(v) if not isinstance(v, str) or not v.startswith("0x") else v
                parts.append(f"<tr><td style='font-family:monospace;font-size:11px'>{_esc(k)}</td><td style='font-family:monospace;font-size:11px'>{_esc(str(vd))}</td></tr>")
            parts.append("</table></div>")
            if len(kitems) > max_display:
                parts.append(f"<p style='font-size:11px;color:#888'>仅显示前 {max_display} 项，完整配置见下方 Registers / Globals / Tables 或 JSON 文件。</p>")
        else:
            parts.append("<p style='font-size:11px;color:#888'>无关键配置摘要</p>")

        # -- 4b. Registers --
        regs = c.get("config", {}).get("registers", {})
        n_regs = len(regs)
        parts.append(f"<details class='sub-details'><summary>Registers（{n_regs} 类）</summary>")
        if regs:
            parts.append("<div class='scroll-box'><table>")
            parts.append("<tr><th>寄存器</th><th>索引</th><th>值</th></tr>")
            _reg_entries = []
            for rn, rv in sorted(regs.items()):
                if isinstance(rv, dict):
                    for idx, val in sorted(rv.items(), key=lambda x: int(x[0]) if x[0].isdigit() else x[0]):
                        _reg_entries.append((rn, idx, val))
                else:
                    _reg_entries.append((rn, "-", rv))
            for rn, idx, val in _reg_entries:
                vd = _fmt_val_hex(val)
                parts.append(
                    f"<tr><td style='font-family:monospace;font-size:11px'>{_esc(rn)}</td>"
                    f"<td style='font-size:11px'>{_esc(str(idx))}</td>"
                    f"<td style='font-family:monospace;font-size:11px'>{_esc(vd)}</td></tr>")
            parts.append("</table></div>")
        else:
            parts.append("<p style='font-size:11px;color:#888'>（空）</p>")
        parts.append("</details>")

        # -- 4c. Globals --
        glbs = c.get("config", {}).get("globals", {})
        n_glbs = len(glbs)
        parts.append(f"<details class='sub-details'><summary>Globals（{n_glbs} 类）</summary>")
        if glbs:
            parts.append("<div class='scroll-box'><table>")
            parts.append("<tr><th>全局变量</th><th>值</th></tr>")
            for gn, gv in sorted(glbs.items()):
                vd = _fmt_val_hex(gv) if not isinstance(gv, dict) else str(gv)
                parts.append(
                    f"<tr><td style='font-family:monospace;font-size:11px'>{_esc(gn)}</td>"
                    f"<td style='font-family:monospace;font-size:11px'>{_esc(vd)}</td></tr>")
            parts.append("</table></div>")
        else:
            parts.append("<p style='font-size:11px;color:#888'>（空）</p>")
        parts.append("</details>")

        # -- 4d. Tables --
        tbls = c.get("config", {}).get("tables", {})
        n_tbls = len(tbls)
        parts.append(f"<details class='sub-details'><summary>Tables（{n_tbls} 类）</summary>")
        if tbls:
            parts.append("<div class='scroll-box'><table>")
            parts.append("<tr><th>表.字段</th><th>索引</th><th>值</th></tr>")
            _tbl_entries = []
            for tn, rows in sorted(tbls.items()):
                if isinstance(rows, dict):
                    for idx_str, fields in sorted(rows.items(), key=lambda x: int(x[0]) if x[0].isdigit() else x[0]):
                        if isinstance(fields, dict):
                            for fn, val in sorted(fields.items()):
                                _tbl_entries.append((f"{tn}[{idx_str}].{fn}", "-", val))
                        else:
                            _tbl_entries.append((f"{tn}[{idx_str}]", "-", fields))
            for label, idx, val in _tbl_entries:
                vd = _fmt_val_hex(val)
                parts.append(
                    f"<tr><td style='font-family:monospace;font-size:11px'>{_esc(label)}</td>"
                    f"<td style='font-size:11px'>{_esc(str(idx))}</td>"
                    f"<td style='font-family:monospace;font-size:11px'>{_esc(vd)}</td></tr>")
            parts.append("</table></div>")
        else:
            parts.append("<p style='font-size:11px;color:#888'>（空）</p>")
        parts.append("</details>")

        parts.append("</details>")  # end of per-case config detail

    # ================================================================
    # 5. B Case 总表
    # ================================================================
    parts.append("<h2>B Case 总表</h2>")
    parts.append("<div class='scroll-box'><table>")
    parts.append("<tr><th>#</th><th>case 名</th><th>seed</th><th>pass</th><th>输出模式</th><th>packet 摘要</th><th>trace</th><th>read</th><th>涉及函数</th><th>说明</th></tr>")
    for i, c in enumerate(cases):
        ok = c.get("pass", False)
        cls = "pass" if ok else "fail"
        sig = c.get("packet_signature", {})
        sig_short = sig.get("inner_ethertype","") or sig.get("outer_ethertype","")
        tn = len(c.get("trace_events", []))
        rn = len(c.get("read_events", []))
        funcs = sorted(set(ev.get("func","") for ev in c.get("trace_events",[]) if ev.get("func")))
        desc = c.get("description", "")
        cid = cid_map.get(c.get("case_name",""), "-")
        parts.append(
            f"<tr><td>{i+1}</td><td>{_esc(c.get('case_name','?'))}</td>"
            f"<td>{c.get('seed','?')}</td><td class='{cls}'>{ok}</td>"
            f"<td style='font-family:monospace;font-size:10px'>{_esc(cid)}</td>"
            f"<td style='font-size:11px'>{_esc(sig_short)}</td>"
            f"<td>{tn}</td><td>{rn}</td>"
            f"<td style='font-size:11px'>{_esc(', '.join(funcs[:4]))}{'...' if len(funcs)>4 else ''}</td>"
            f"<td style='font-size:11px'>{_esc(desc)}</td></tr>")
    parts.append("</table></div>")

    # ================================================================
    # 6. 原始 Trace 时间线
    # ================================================================
    parts.append("<h2>原始 Trace 时间线</h2>")
    for i, c in enumerate(cases):
        cn = c.get("case_name", "?")
        ok = c.get("pass", False)
        cls = "pass" if ok else "fail"
        traces = c.get("trace_events", [])
        reads = c.get("read_events", [])
        all_evs = [("WRITE", t) for t in traces] + [("READ", r) for r in reads]
        parts.append(f"<details><summary class='{cls}'>[{i+1}] {_esc(cn)} (WRITE:{len(traces)}, READ:{len(reads)})</summary>")
        if all_evs:
            parts.append("<div class='scroll-box'><table>")
            parts.append("<tr><th>seq</th><th>类型</th><th>变量名</th><th>old</th><th>new/value</th><th>文件</th><th>行号</th><th>函数</th><th>phase</th></tr>")
            for etype, ev in all_evs:
                nv = ev.get('new', ev.get('value', '-'))
                old_disp = _fmt_val_hex(ev.get('old', '-')) if ev.get('old') not in (None, '-') else ev.get('old','-')
                new_disp = _fmt_val_hex(nv) if nv not in (None, '-') else nv
                parts.append(
                    f"<tr><td>{ev.get('seq','?')}</td><td>{etype}</td>"
                    f"<td style='font-family:monospace'>{_esc(ev.get('name','?'))}</td>"
                    f"<td>{old_disp}</td><td>{new_disp}</td>"
                    f"<td style='font-size:11px'>{_esc(ev.get('file',''))}</td>"
                    f"<td>{ev.get('line','-')}</td>"
                    f"<td style='font-size:11px'>{_esc(ev.get('func',''))}</td>"
                    f"<td>{_esc(ev.get('phase',''))}</td></tr>")
            parts.append("</table></div>")
        else:
            parts.append("<p style='color:#888'>无 trace 事件</p>")
        parts.append("</details>")

    parts.append("<hr style='border-color:#333;margin-top:20px'>")
    parts.append("<p style='font-size:11px;color:#666'>")
    parts.append("原始数据：<code>reports/data/b_config_sweep.json</code><br>")
    parts.append("原始事件：<code>reports/data/b_config_sweep_events.jsonl</code>")
    parts.append("</p>")
    parts.append("</body></html>")
    return "\n".join(parts)


def generate_c_packet_sweep_html(data_dir: str, html_dir: str):
    """Generate reports/html/c_packet_sweep.html from c_packet_sweep.json."""
    os.makedirs(html_dir, exist_ok=True)
    sweep_path = os.path.join(data_dir, "c_packet_sweep.json")
    if not os.path.exists(sweep_path):
        return
    with open(sweep_path, "r", encoding="utf-8") as f:
        report = json.load(f)
    html = _build_c_sweep_html(report)
    out_path = os.path.join(html_dir, "c_packet_sweep.html")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)


def _build_c_sweep_html(report: dict) -> str:
    summary = report.get("summary", {})
    fixed_cfg = report.get("fixed_config_summary", {})
    pkt_dist = report.get("packet_distribution", {})
    clusters = report.get("output_clusters", [])
    pkt_diff = report.get("packet_diff_summary", [])
    per_case = report.get("per_case_enhanced", [])
    cases = report.get("cases", [])

    def _fmt_val_hex(v) -> str:
        if isinstance(v, bool):
            return str(v)
        if isinstance(v, int):
            return f"0x{v:X}" if v >= 0 else str(v)
        if isinstance(v, float) and v == int(v):
            return f"0x{int(v):X}"
        if isinstance(v, str):
            try:
                iv = int(v)
                if not v.startswith("0x") and not v.startswith("0X"):
                    return f"0x{iv:X}"
            except (ValueError, TypeError):
                pass
            if v.startswith("0x") or v.startswith("0X"):
                return v
        return str(v)

    parts = []
    parts.append("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='UTF-8'>")
    parts.append("<title>C类报文扫描报告 - 8m L2 Switch</title>")
    parts.append("<style>")
    parts.append("body{font-family:'Microsoft YaHei','PingFang SC',system-ui,sans-serif;background:#1a1a2e;color:#e0e0e0;margin:20px;max-width:1320px;margin-left:auto;margin-right:auto;overflow-x:hidden}")
    parts.append("h1{color:#00d4ff;font-size:26px;margin-bottom:4px}")
    parts.append("h2{color:#00d4ff;border-bottom:1px solid #333;padding-bottom:4px;margin-top:28px}")
    parts.append("table{border-collapse:collapse;width:100%;margin:8px 0}")
    parts.append("th,td{border:1px solid #333;padding:6px 10px;text-align:left;font-size:13px}")
    parts.append("th{background:#16213e;color:#00d4ff} td{background:#0f3460}")
    parts.append(".pass{color:#00ff88} .fail{color:#ff4466} .warn{color:#ffaa33}")
    parts.append("details{margin:8px 0;background:#0f3460;padding:8px;border-radius:4px}")
    parts.append("summary{cursor:pointer;color:#00d4ff;font-size:14px}")
    parts.append("pre{background:#1a1a2e;padding:8px;border-radius:4px;color:#aaa;white-space:pre-wrap;word-break:break-word;overflow-x:auto;max-height:360px}")
    parts.append(".stat-box{display:inline-block;margin:6px 10px;padding:14px 22px;background:#16213e;border-radius:10px;text-align:center;min-width:100px}")
    parts.append(".stat-val{font-size:26px;font-weight:bold;color:#00d4ff}")
    parts.append(".stat-label{font-size:12px;color:#aab;margin-top:2px}")
    parts.append(".scroll-box{max-height:480px;overflow:auto;border:1px solid #333;border-radius:4px;margin:6px 0}")
    parts.append(".scroll-box table{margin:0}")
    parts.append("</style></head><body>")

    # === 1. C 类报告概览 ===
    parts.append("<h1>C类报文扫描报告</h1>")
    total_c = summary.get("case_count", 0)
    pass_c = summary.get("pass_count", 0)
    crash_c = summary.get("crash_count", 0)
    mismatch_c = summary.get("mismatch_count", 0)
    clus_n = summary.get("cluster_count", 0)
    trace_n = summary.get("trace_event_count", 0)
    read_n = summary.get("read_event_count", 0)
    parts.append("<div style='margin:12px 0'>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{total_c}</div><div class='stat-label'>C类用例数</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val pass'>{pass_c}</div><div class='stat-label'>通过</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val fail'>{crash_c}</div><div class='stat-label'>crash</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val warn'>{mismatch_c}</div><div class='stat-label'>mismatch</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{clus_n}</div><div class='stat-label'>输出模式</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{trace_n}</div><div class='stat-label'>trace events</div></div>")
    parts.append(f"<div class='stat-box'><div class='stat-val'>{read_n}</div><div class='stat-label'>read events</div></div>")
    parts.append("</div>")

    # === 2. 固定配置摘要 ===
    parts.append("<h2>固定配置摘要</h2>")
    if fixed_cfg:
        regs = fixed_cfg.get("registers", {})
        glbs = fixed_cfg.get("globals", {})
        parts.append(f"<p>寄存器数量: {len(regs)}, 全局变量数量: {len(glbs)}</p>")
    else:
        parts.append("<p style='color:#888'>固定配置为空（默认配置）</p>")

    # === 3. 报文类型分布 ===
    parts.append("<h2>报文类型分布</h2>")
    parts.append("<table><tr><th>报文字段</th><th>取值分布</th></tr>")
    if pkt_dist:
        et = pkt_dist.get("ethertype", {})
        et_str = ", ".join(f"{c}*{v}" for v, c in et.items())
        parts.append(f"<tr><td>EtherType</td><td>{_esc(et_str) if et_str else '-'}</td></tr>")
        tagged = pkt_dist.get("tagged", 0)
        untagged = pkt_dist.get("untagged", 0)
        parts.append(f"<tr><td>VLAN 模式</td><td>tagged: {tagged}, untagged: {untagged}</td></tr>")
        dmac = pkt_dist.get("dmac_type", {})
        dmac_str = ", ".join(f"{c}*{v}" for v, c in dmac.items())
        parts.append(f"<tr><td>DMAC 类型</td><td>{_esc(dmac_str) if dmac_str else '-'}</td></tr>")
        vid = pkt_dist.get("vid_bins", {})
        vid_str = ", ".join(f"{c}*{v}" for v, c in vid.items())
        parts.append(f"<tr><td>VID 分布</td><td>{_esc(vid_str) if vid_str else '-'}</td></tr>")
        dscp = pkt_dist.get("dscp_bins", {})
        dscp_str = ", ".join(f"{c}*{v}" for v, c in dscp.items())
        parts.append(f"<tr><td>DSCP 分布</td><td>{_esc(dscp_str) if dscp_str else '-'}</td></tr>")
        length = pkt_dist.get("len_bins", {})
        len_str = ", ".join(f"{c}*{v}" for v, c in length.items())
        parts.append(f"<tr><td>包长分布</td><td>{_esc(len_str) if len_str else '-'}</td></tr>")
    parts.append("</table>")

    # === 4. 输出模式聚类 ===
    parts.append("<h2>输出模式聚类</h2>")
    if clusters:
        parts.append(f"<p style='font-size:13px;color:#888'>共 {len(clusters)} 个输出模式</p>")
        parts.append("<div class='scroll-box'><table>")
        parts.append("<tr><th>输出模式</th><th>Case 数量</th><th>状态统计</th><th>代表 Case</th><th>输出摘要</th></tr>")
        for cl in clusters:
            cid = cl.get("cluster_id", "?")
            cnt = cl.get("case_count", 0)
            st = cl.get("status_summary", {})
            st_str = f"pass:{st.get('pass',0)} mismatch:{st.get('mismatch',0)} crash:{st.get('crash',0)}"
            rep = cl.get("representative_case", "-")
            ad = cl.get("actual_summary_display", cl.get("actual_summary", {}))
            ad_items = []
            for k, v in list(ad.items())[:8]:
                ad_items.append(f"{_esc(k)}={_esc(str(v))}")
            ad_str = ", ".join(ad_items)
            parts.append(
                f"<tr><td>{_esc(cid)}</td><td>{cnt}</td><td style='font-size:11px'>{_esc(st_str)}</td>"
                f"<td style='font-size:11px'>{_esc(rep)}</td><td style='font-size:11px'>{ad_str}</td></tr>")
        parts.append("</table></div>")
    else:
        parts.append("<p style='color:#888'>无输出模式数据</p>")

    # === 5. 报文差异分析 ===
    parts.append("<h2>报文差异分析</h2>")
    if pkt_diff:
        parts.append(f"<p style='font-size:13px;color:#888'>共 {len(pkt_diff)} 个报文字段</p>")
        parts.append("<div class='scroll-box'><table>")
        parts.append("<tr><th>报文字段</th><th>取值分布</th><th>输出模式分布</th><th>疑似影响输出</th></tr>")
        for pd in pkt_diff:
            name = pd.get("name", "?")
            vals = pd.get("values", {})
            val_str = ", ".join(f"{c}*{v}" for v, c in list(vals.items())[:8])
            if len(vals) > 8:
                val_str += f" ... (+{len(vals)-8})"
            cdist = pd.get("cluster_distribution", {})
            cdist_parts = []
            for cid, vd in cdist.items():
                vd_str = ", ".join(f"{c}*{v}" for v, c in list(vd.items())[:4])
                cdist_parts.append(f"{cid}: {vd_str}")
            cdist_str = "; ".join(cdist_parts[:3])
            may = pd.get("may_affect_output", False)
            may_cell = "<span style='color:#ff6644;font-weight:bold'>是</span>" if may else "<span style='color:#888'>否</span>"
            parts.append(
                f"<tr><td style='font-family:monospace;font-size:12px'>{_esc(name)}</td>"
                f"<td style='font-size:11px'>{_esc(val_str)}</td>"
                f"<td style='font-size:11px'>{_esc(cdist_str)}</td>"
                f"<td>{may_cell}</td></tr>")
        parts.append("</table></div>")
    else:
        parts.append("<p style='color:#888'>无报文差异数据</p>")

    # === 6. C Case 总表 ===
    parts.append("<h2>C Case 总表</h2>")
    parts.append("<div class='scroll-box'><table>")
    parts.append("<tr><th>#</th><th>case 名</th><th>seed</th><th>pass</th><th>输出模式</th><th>报文摘要</th><th>trace</th><th>read</th><th>涉及函数</th><th>说明</th></tr>")
    for i, c in enumerate(cases):
        ok = c.get("pass", False)
        cls = "pass" if ok else "fail"
        cn = c.get("case_name", "?")
        seed = c.get("seed", "-")
        sig = c.get("packet_signature", {})
        sig_str = ", ".join(f"{k}={v}" for k, v in sig.items())
        # Find cluster for this case
        cid = ""
        for pce in per_case:
            if pce.get("case_name") == cn:
                cid = pce.get("output_cluster_id", "")
                break
        traces = c.get("trace_events", [])
        reads = c.get("read_events", [])
        funcs = set()
        for ev in traces + reads:
            f = ev.get("func", "")
            if f:
                funcs.add(f)
        func_str = ", ".join(sorted(funcs)[:3])
        desc = c.get("description", "")
        parts.append(
            f"<tr class='{cls}'><td>{i+1}</td><td style='font-size:11px'>{_esc(cn)}</td>"
            f"<td>{seed}</td><td class='{cls}'>{'OK' if ok else 'FAIL'}</td>"
            f"<td style='font-size:10px'>{_esc(cid)}</td>"
            f"<td style='font-size:10px'>{_esc(sig_str[:80])}</td>"
            f"<td>{len(traces)}</td><td>{len(reads)}</td>"
            f"<td style='font-size:10px'>{_esc(func_str)}</td>"
            f"<td style='font-size:11px'>{_esc(desc[:40])}</td></tr>")
    parts.append("</table></div>")

    # === 7. 原始 Trace 时间线 ===
    parts.append("<h2>原始 Trace 时间线</h2>")
    for i, c in enumerate(cases):
        cn = c.get("case_name", "?")
        ok = c.get("pass", False)
        cls = "pass" if ok else "fail"
        traces = c.get("trace_events", [])
        reads = c.get("read_events", [])
        all_evs = [("WRITE", t) for t in traces] + [("READ", r) for r in reads]
        parts.append(f"<details><summary class='{cls}'>[{i+1}] {_esc(cn)} (WRITE:{len(traces)}, READ:{len(reads)})</summary>")
        if all_evs:
            parts.append("<div class='scroll-box'><table>")
            parts.append("<tr><th>seq</th><th>类型</th><th>变量名</th><th>old</th><th>new/value</th><th>文件</th><th>行号</th><th>函数</th><th>phase</th></tr>")
            for etype, ev in all_evs:
                nv = ev.get('new', ev.get('value', '-'))
                old_disp = _fmt_val_hex(ev.get('old', '-')) if ev.get('old') not in (None, '-') else ev.get('old','-')
                new_disp = _fmt_val_hex(nv) if nv not in (None, '-') else nv
                parts.append(
                    f"<tr><td>{ev.get('seq','?')}</td><td>{etype}</td>"
                    f"<td style='font-family:monospace'>{_esc(ev.get('name','?'))}</td>"
                    f"<td>{old_disp}</td><td>{new_disp}</td>"
                    f"<td style='font-size:11px'>{_esc(ev.get('file',''))}</td>"
                    f"<td>{ev.get('line','-')}</td>"
                    f"<td style='font-size:11px'>{_esc(ev.get('func',''))}</td>"
                    f"<td>{_esc(ev.get('phase',''))}</td></tr>")
            parts.append("</table></div>")
        else:
            parts.append("<p style='color:#888'>无 trace 事件</p>")
        parts.append("</details>")

    parts.append("<hr style='border-color:#333;margin-top:20px'>")
    parts.append("<p style='font-size:11px;color:#666'>")
    parts.append("原始数据：<code>reports/data/c_packet_sweep.json</code><br>")
    parts.append("原始事件：<code>reports/data/c_packet_sweep_events.jsonl</code>")
    parts.append("</p>")
    parts.append("</body></html>")
    return "\n".join(parts)
'''


# ==================================================================
# framework/runner.py
# ==================================================================


def _gen_framework_runner_py() -> str:
    return r'''"""
framework/runner.py -- TestContext and ABCD runner loop.

Usage (from verify.py):
    from framework.runner import run, TestContext
    def scenario_A(ctx): ...
    ...
    if __name__ == "__main__":
        raise SystemExit(run({"A": scenario_A, ...}))
"""

from __future__ import annotations

import os
import sys
from typing import Any, Callable

from framework.scenario import TestCase, normalize_cases
from framework.packet import PacketFactory
from framework.config import ConfigFactory, apply_config
from framework.compare import compare_snapshot
from framework.report import ensure_reports_dir, write_json, write_jsonl, summarize_results
from framework.coverage import CoverageCollector, build_packet_signature
from framework.trace import TraceCollector
from framework.config import iter_config_writes


def _gen_a_repro_json(data_dir: str, mismatches: list) -> None:
    """Write reports/data/a_repro_cases.json from mismatch pool entries.

    Each entry contains: name, original_seed, scenario_suggested ("D"),
    packet_hex, config, expected, error, mismatches, failure_type, packet_signature.
    """
    import json as _json
    repro_cases = []
    for m in mismatches:
        failure_type = m.get("failure_type") or "mismatch"
        if not m.get("failure_type"):
            err = m.get("error", "")
            if err and ("crash" in err.lower() or "access violation" in err.lower()
                         or "segfault" in err.lower()):
                failure_type = "crash"
            for mm in m.get("mismatches", []):
                if mm.get("field") == "crash":
                    failure_type = "crash"
        entry = {
            "name": m.get("name", ""),
            "original_seed": m.get("seed"),
            "scenario_suggested": "D",
            "packet_hex": m.get("packet_hex", ""),
            "config": m.get("config", {}),
            "expected": m.get("expected"),
            "error": m.get("error", ""),
            "mismatches": m.get("mismatches", []),
            "failure_type": failure_type,
            "packet_signature": m.get("packet_signature", {}),
        }
        repro_cases.append(entry)
    path = os.path.join(data_dir, "a_repro_cases.json")
    with open(path, "w", encoding="utf-8") as f:
        _json.dump(repro_cases, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"  Repro cases: {path} ({len(repro_cases)} entries)")


class TestContext:
    """Context passed to each scenario function.

    Provides access to:
      - dut:    DUTWrapper instance
      - pkt:    PacketFactory for building Ethernet frames
      - cfg:    ConfigFactory for building config dicts
    """

    def __init__(self, dut: Any):
        self.dut = dut
        self.pkt = PacketFactory()
        self.cfg = ConfigFactory()

    def case(self, **kwargs) -> TestCase:
        """Shorthand to create a TestCase."""
        return TestCase(**kwargs)

    @staticmethod
    def expect(**fields) -> dict:
        """Shorthand to create an expected dict."""
        return dict(fields)


def _guess_crash_reason(sig: dict, trace_events: list) -> str:
    """Heuristic: guess why a packet caused a C-level crash."""
    reasons = []
    vlan = sig.get("vlan_mode", "")
    outer = sig.get("outer_ethertype", "")
    inner = sig.get("inner_ethertype", "none")
    dmac = sig.get("dmac_type", "")
    vid_b = sig.get("vid_bin", "")
    dscp_b = sig.get("dscp_bin", "")

    effective = inner if inner != "none" else outer
    if effective == "0x0800":
        if vlan == "tagged" and dmac in ("multicast", "broadcast"):
            reasons.append("tagged IPv4 multicast/broadcast path")
        if dscp_b in ("dscp_nonzero", "dscp_high"):
            reasons.append("non-zero DSCP")
    elif effective == "0x86DD":
        reasons.append("IPv6 processing path")
    elif effective == "0x0806":
        reasons.append("ARP processing path")
    elif effective == "0x8899":
        reasons.append("Loop-detection path")

    if vlan == "tagged":
        reasons.append("VLAN tagged")
        if vid_b == "vid_0":
            reasons.append("VID=0 (priority-tagged)")
        elif vid_b == "vid_4095":
            reasons.append("VID=4095 (boundary)")

    if dmac == "multicast":
        reasons.append("multicast forwarding table lookup")
    elif dmac == "broadcast":
        reasons.append("broadcast flood path")

    # Trace-based heuristics
    trace_names = [t.get("name","") for t in trace_events[-5:]] if trace_events else []
    suspect_vars = {"piFwdBmp","piMcast","giVid","giVlanIdx","piVlanMember",
                    "piEgressFilter","giLrnHit","piBrgHit","piDiscard"}
    for tn in trace_names:
        if tn in suspect_vars:
            reasons.append(f"recent trace: {tn}")

    if not reasons:
        return "unknown (check repro file for details)"
    suspected = "possible causes: " + "; ".join(reasons[:4])
    if "access violation" in str(trace_events):
        suspected += " (access violation suggests out-of-bounds table/index access)"
    return suspected


def _write_crash_repro_file(repro_dir: str, entry: dict) -> str:
    """Write a standalone crash repro .py file. Returns the file path."""
    import os as _os, json as _json
    _os.makedirs(repro_dir, exist_ok=True)
    seed = entry.get("seed", 0)
    name = entry.get("name", f"crash_seed{seed}")
    safe_name = "".join(c if c.isalnum() or c in "_-" else "_" for c in name)[:80]
    fname = f"A_crash_{safe_name}.py"
    fpath = _os.path.join(repro_dir, fname)

    pkt_hex = entry.get("packet_hex", "")
    config = entry.get("config", {})
    sig = entry.get("packet_signature", {})
    src_port = entry.get("src_port", 0)
    error = entry.get("error", "")
    suspected = entry.get("suspected_reason", "")
    tags = entry.get("tags", [])

    code = (
        f'"""\n'
        f'Standalone crash repro: {name}\n'
        f'Seed: {seed}\n'
        f'Tags: {tags}\n'
        f'Suspected reason: {suspected}\n'
        f'Original error: {error}\n\n'
        f'Usage:  python {fname}\n'
        f'"""\n'
        f'import os, sys, json as _json\n\n'
        f'_tb_dir = os.path.dirname(os.path.abspath(__file__))\n'
        f'_parent = os.path.dirname(_tb_dir)\n'
        f'if _parent not in sys.path:\n'
        f'    sys.path.insert(0, _parent)\n\n'
        f'from bridge.dut_wrapper import DUTWrapper\n\n'
        f'pkt_hex = "{pkt_hex}"\n'
        f'config = {_json.dumps(config, indent=2)}\n'
        f'src_port = {src_port}\n\n'
        f'print("="*60)\n'
        f'print(f"Repro: {name}")\n'
        f'print(f"Seed: {seed}")\n'
        f'print(f"Tags: {tags}")\n'
        f'print(f"Packet len: {{len(bytes.fromhex(pkt_hex))}}")\n'
        f'print("="*60)\n\n'
        f'dut = DUTWrapper()\n'
        f'dut.init()\n\n'
        f'from framework.config import apply_config\n'
        f'apply_config(dut, config)\n'
        f'print("Config applied OK.")\n\n'
        f'try:\n'
        f'    dut.process_packet(bytes.fromhex(pkt_hex), src_port)\n'
        f'    print("process_packet OK (no crash!)")\n'
        f'    snap = dut.snapshot_basic()\n'
        f'    print("Snapshot:", _json.dumps(snap, indent=2, default=str))\n'
        f'except Exception as e:\n'
        f'    print(f"CRASH: {{e}}")\n'
        f'    import traceback\n'
        f'    traceback.print_exc()\n'
        f'    print("\\n--- Packet signature ---")\n'
        f'    from framework.coverage import build_packet_signature\n'
        f'    sig = build_packet_signature(bytes.fromhex(pkt_hex))\n'
        f'    print(_json.dumps(sig, indent=2))\n\n'
        f'# Try trace events\n'
        f'try:\n'
        f'    n = dut.trace_count()\n'
        f'    print(f"\\nTrace events ({{n}}):")\n'
        f'    for i in range(n):\n'
        f'        s = dut.trace_get_source(i)\n'
        f'        if s:\n'
        f'            print(f"  {{s[\'name\']}}: {{s[\'old\']}} -> {{s[\'new\']}} @ {{s[\'file\']}}:{{s[\'line\']}}")\n'
        f'    dut.trace_clear()\n'
        f'except Exception:\n'
        f'    pass\n'
    )
    with open(fpath, "w", encoding="utf-8") as f:
        f.write(code)
    return fpath


def run(scenarios: dict[str, Callable]) -> int:
    """Execute A/B/C/D scenario functions, collect results, write reports.

    Args:
        scenarios: dict mapping scenario name ("A","B","C","D") to callable.

    Returns:
        0 if all cases pass, 1 if any failure.
    """
    # -- Find tb_project root --
    _this_dir = os.path.dirname(os.path.abspath(__file__))
    _tb_dir = os.path.dirname(_this_dir)  # framework/ -> tb_project/

    # -- Ensure import path for bridge/ --
    if _tb_dir not in sys.path:
        sys.path.insert(0, _tb_dir)

    # -- Try to load DUT --
    try:
        from bridge.dut_wrapper import DUTWrapper
    except ImportError as e:
        print(f"ERROR: Cannot import bridge.dut_wrapper: {e}")
        print("Make sure tb_project/bridge/ exists.")
        return 1

    try:
        dut = DUTWrapper()
    except FileNotFoundError as e:
        print(f"ERROR: Shared library not found: {e}")
        print(f"Please build it first:  cd {_tb_dir} && make lib")
        return 1
    except Exception as e:
        print(f"ERROR loading DUT: {e}")
        return 1

    # -- Prepare report directory --
    data_dir = ensure_reports_dir(_tb_dir)
    # Clear previous per-run artifacts. A mismatch/repro files must not
    # survive from an earlier run, otherwise HTML may show stale failures.
    for fname in (
        "cases.jsonl",
        "failures.jsonl",
        "a_mismatch_pool.jsonl",
        "a_repro_cases.json",
    ):
        p = os.path.join(data_dir, fname)
        if os.path.exists(p):
            os.remove(p)

    ctx = TestContext(dut)
    all_results: list[dict] = []
    order = ["A", "B", "C", "D"]

    # -- A-coverage collector --
    a_cov = CoverageCollector()
    a_mismatches: list[dict] = []

    # -- B/C/D trace collector --
    bcd_trace = TraceCollector()

    # -- B config-sweep collector (detailed per-case for B only) --
    from framework.trace import BConfigSweepCollector
    b_collector = BConfigSweepCollector()

    # -- C packet-sweep collector (detailed per-case for C only) --
    from framework.trace import CPacketSweepCollector
    c_collector = CPacketSweepCollector()

    print("=" * 60)
    print("  8m L2 Switch Testbench -- ABCD Runner")
    print("=" * 60)
    print()

    for sc_name in order:
        scenario_fn = scenarios.get(sc_name)
        if scenario_fn is None:
            print(f"  Scenario {sc_name}: (not defined -- skipped)")
            continue

        # -- Collect cases from scenario function --
        try:
            produced = scenario_fn(ctx)
            cases = normalize_cases(sc_name, produced)
        except Exception as e:
            print(f"  Scenario {sc_name}: ERROR collecting cases: {e}")
            all_results.append({
                "name": f"{sc_name}_error",
                "scenario": sc_name,
                "pass": False,
                "mismatches": [{"field": "exception", "expected": "", "actual": str(e)}],
                "error": str(e),
            })
            continue

        if not cases:
            print(f"  Scenario {sc_name}: 0 cases (empty)")
            continue

        # -- Run each case --
        sc_results = []
        for case in cases:
            dut.init()

            is_bcd = (case.scenario or sc_name) in ("B", "C", "D")
            snap_after_init = dut.snapshot_basic() if is_bcd else {}

            if is_bcd:
                bcd_trace.begin_case(case)

            try:
                apply_config(dut, case.config)
                # Trace config writes for B/C/D
                if is_bcd:
                    for cw in iter_config_writes(case.config):
                        bcd_trace.record_config_write(
                            cw["kind"], cw["name"], cw.get("index", 0),
                            cw["value"], cw.get("width", 32))
            except Exception as e:
                result = {
                    "name": case.name,
                    "scenario": case.scenario or sc_name,
                    "pass": False,
                    "mismatches": [{"field": "config", "expected": "", "actual": str(e)}],
                    "error": str(e),
                    "packet_len": len(case.packet),
                    "src_port": case.src_port,
                    "tags": case.tags,
                    "description": case.description,
                    "crash_stage": "apply_config",
                }
                if case.seed is not None:
                    result["seed"] = case.seed
                sc_results.append(result)

                # -- A-coverage: record config failure --
                if (case.scenario or sc_name) == "A":
                    a_cov.record(case, {}, False,
                                 [{"field": "config", "expected": "", "actual": str(e)}],
                                 error=str(e), tb_dir=_tb_dir)
                    a_mismatches.append({
                        "name": case.name,
                        "scenario": "A",
                        "seed": case.seed,
                        "tags": case.tags,
                        "description": case.description,
                        "packet_hex": case.packet.hex() if case.packet else "",
                        "packet_signature": build_packet_signature(case.packet) if case.packet else {},
                        "config": case.config,
                        "expected": case.expected,
                        "actual": {},
                        "mismatches": [{"field": "config", "expected": "", "actual": str(e)}],
                        "error": str(e),
                        "failure_type": "mismatch",
                        "crash_stage": "apply_config",
                    })
                if is_bcd:
                    bcd_trace.end_case(False, [{"field": "config", "expected": "", "actual": str(e)}],
                                       error=str(e))
                continue

            snap_before_pkt = dut.snapshot_basic() if is_bcd else {}
            _crash_stage = "process_packet"
            try:
                dut.process_packet(case.packet, case.src_port)
            except OSError as e:
                # -- Safe post-crash trace collection (best-effort, don't mask crash) --
                _crash_trace_events = []
                _crash_read_events = []
                _crash_actual = {}
                try:
                    n_t = dut.trace_count()
                    for i in range(n_t):
                        src = dut.trace_get_source(i)
                        if src:
                            _crash_trace_events.append({
                                "name": src["name"], "old": src["old"], "new": src["new"],
                                "file": src["file"], "line": src["line"], "func": src["func"],
                            })
                    n_r = dut.trace_read_count()
                    for i in range(n_r):
                        nm = dut.trace_read_get_name(i)
                        if nm:
                            _crash_read_events.append({
                                "name": nm, "value": dut.trace_read_get_value(i),
                                "file": dut.trace_read_get_file(i) or "",
                                "line": dut.trace_read_get_line(i),
                                "func": dut.trace_read_get_func(i) or "",
                            })
                    dut.trace_clear()
                except Exception:
                    pass
                try:
                    _crash_actual = dut.snapshot_basic()
                except Exception:
                    pass

                # -- Heuristic: suspected crash reason --
                _sig = build_packet_signature(case.packet) if case.packet else {}
                _suspected = _guess_crash_reason(_sig, _crash_trace_events)
                import traceback as _tb
                _tb_str = _tb.format_exc()

                # Build enriched crash record
                _crash_entry = {
                    "name": case.name, "scenario": "A", "seed": case.seed,
                    "tags": case.tags, "description": case.description,
                    "packet_hex": case.packet.hex() if case.packet else "",
                    "packet_signature": _sig,
                    "packet_len": len(case.packet), "src_port": case.src_port,
                    "config": case.config, "expected": case.expected,
                    "actual": _crash_actual,
                    "mismatches": [{"field": "crash", "expected": "", "actual": str(e)}],
                    "error": str(e),
                    "failure_type": "crash",
                    "crash_stage": _crash_stage,
                    "traceback": _tb_str,
                    "suspected_reason": _suspected,
                    "trace_events": _crash_trace_events,
                }
                a_mismatches.append(_crash_entry)

                # A-coverage recording
                a_cov.record(case, {}, False,
                             [{"field":"crash","expected":"","actual":str(e)}],
                             error=str(e), tb_dir=_tb_dir)

                result = {
                    "name": case.name, "scenario": case.scenario or sc_name,
                    "pass": False,
                    "mismatches": [{"field":"crash","expected":"","actual":str(e)}],
                    "error": "C crash: " + str(e),
                    "packet_len": len(case.packet), "src_port": case.src_port,
                    "tags": case.tags, "description": case.description,
                    "crash_stage": _crash_stage,
                }
                if case.seed is not None:
                    result["seed"] = case.seed
                sc_results.append(result)

                if is_bcd:
                    bcd_trace.end_case(False, [{"field":"crash","expected":"","actual":str(e)}],
                                       error=str(e))
                continue
            except Exception as e:
                _crash_stage = "process_packet"
                _sig = build_packet_signature(case.packet) if case.packet else {}
                import traceback as _tb
                _crash_entry = {
                    "name": case.name, "scenario": "A", "seed": case.seed,
                    "tags": case.tags,
                    "packet_hex": case.packet.hex() if case.packet else "",
                    "packet_signature": _sig,
                    "packet_len": len(case.packet), "src_port": case.src_port,
                    "config": case.config, "expected": case.expected,
                    "mismatches": [{"field":"crash","expected":"","actual":str(e)}],
                    "error": str(e), "failure_type": "crash",
                    "crash_stage": _crash_stage, "traceback": _tb.format_exc(),
                    "suspected_reason": _guess_crash_reason(_sig, []),
                }
                a_mismatches.append(_crash_entry)
                result = {"name": case.name, "pass": False,
                    "error": str(e), "crash_stage": _crash_stage}
                if case.seed is not None: result["seed"] = case.seed
                sc_results.append(result)
                continue
            actual = dut.snapshot_basic()

            # -- C-level instrumentation events (for all scenarios) --
            n_trace = dut.trace_count()
            trace_events = []
            for i in range(n_trace):
                src = dut.trace_get_source(i)
                if src:
                    trace_events.append({
                        "name": src["name"], "old": src["old"], "new": src["new"],
                        "file": src["file"], "line": src["line"], "func": src["func"],
                    })

            # -- Read C-level read events (TRACE_READ instrumentation) --
            read_events = []
            try:
                n_reads = dut.trace_read_count()
                for i in range(n_reads):
                    name = dut.trace_read_get_name(i)
                    if name:
                        read_events.append({
                            "name": name,
                            "value": dut.trace_read_get_value(i),
                            "file": dut.trace_read_get_file(i) or "",
                            "line": dut.trace_read_get_line(i),
                            "func": dut.trace_read_get_func(i) or "",
                        })
            except Exception:
                pass  # read API not available yet

            dut.trace_clear()

            # -- B/C/D trace: record trace events --
            if is_bcd:
                for ev in trace_events:
                    bcd_trace.record_c_trace_event(
                        case_name=case.name,
                        file=ev["file"], line=ev["line"], func=ev["func"],
                        name=ev["name"], old_val=ev["old"], new_val=ev["new"],
                    )

            # -- B/C/D trace: snapshot delta --
            if is_bcd:
                bcd_trace.record_snapshot_delta("process_packet", snap_before_pkt, actual)

            cmp_result = compare_snapshot(actual, case.expected)
            result = {
                "name": case.name,
                "scenario": case.scenario or sc_name,
                "pass": cmp_result["pass"],
                "mismatches": cmp_result["mismatches"],
                "packet_len": len(case.packet),
                "src_port": case.src_port,
                "tags": case.tags,
                "description": case.description,
            }
            if case.seed is not None:
                result["seed"] = case.seed
            sc_results.append(result)

            # -- A-coverage recording --
            if (case.scenario or sc_name) == "A":
                a_cov.record_internal_trace_events(trace_events)
                a_cov.record_internal_read_events(read_events)
                a_cov.record(case, actual, cmp_result["pass"],
                             cmp_result.get("mismatches", []),
                             error="", tb_dir=_tb_dir)
                if not cmp_result["pass"]:
                    a_mismatches.append({
                        "name": case.name,
                        "scenario": "A",
                        "seed": case.seed,
                        "tags": case.tags,
                        "description": case.description,
                        "packet_hex": case.packet.hex() if case.packet else "",
                        "packet_signature": build_packet_signature(case.packet) if case.packet else {},
                        "config": case.config,
                        "expected": case.expected,
                        "actual": actual,
                        "mismatches": cmp_result.get("mismatches", []),
                        "error": "",
                        "failure_type": "mismatch",
                    })

            # -- B/C/D trace: end case --
            if is_bcd:
                bcd_trace.end_case(cmp_result["pass"] if 'cmp_result' in dir() else False,
                                   cmp_result.get("mismatches", []) if 'cmp_result' in dir() else [],
                                   final_snapshot=actual if 'actual' in dir() else {})

            # -- B config-sweep: collect detailed per-case data --
            if (case.scenario or sc_name) == "B":
                pkt_sig = build_packet_signature(case.packet) if case.packet else {}
                b_collector.begin_case(case,
                    packet_hex=case.packet.hex() if case.packet else "",
                    packet_sig=pkt_sig)
                b_collector.set_config(case.config)
                b_collector.set_actual(actual)
                for ev in trace_events:
                    b_collector.add_trace_event(
                        ev["name"], ev["old"], ev["new"],
                        ev.get("file",""), ev.get("line",0), ev.get("func",""))
                for ev in read_events:
                    b_collector.add_read_event(
                        ev["name"], ev.get("value",0),
                        ev.get("file",""), ev.get("line",0), ev.get("func",""))
                b_collector.end_case(cmp_result["pass"],
                    cmp_result.get("mismatches", []), actual=actual)

            # -- C packet-sweep: collect detailed per-case data --
            if (case.scenario or sc_name) == "C":
                pkt_sig = build_packet_signature(case.packet) if case.packet else {}
                c_collector.begin_case(case,
                    packet_hex=case.packet.hex() if case.packet else "",
                    packet_sig=pkt_sig)
                c_collector.set_config(case.config)
                c_collector.set_actual(actual)
                for ev in trace_events:
                    c_collector.add_trace_event(
                        ev["name"], ev["old"], ev["new"],
                        ev.get("file",""), ev.get("line",0), ev.get("func",""))
                for ev in read_events:
                    c_collector.add_read_event(
                        ev["name"], ev.get("value",0),
                        ev.get("file",""), ev.get("line",0), ev.get("func",""))
                c_collector.end_case(cmp_result["pass"],
                    cmp_result.get("mismatches", []), actual=actual)

        # -- Print per-scenario summary --
        sc_pass = sum(1 for r in sc_results if r["pass"])
        sc_fail = len(sc_results) - sc_pass
        print(f"  Scenario {sc_name}: {len(sc_results)} total, "
              f"{sc_pass} pass, {sc_fail} fail")

        all_results.extend(sc_results)

        # -- Write per-scenario cases to JSONL (streaming) --
        write_jsonl(os.path.join(data_dir, "cases.jsonl"), sc_results)

    # -- Write failures JSONL --
    failures = [r for r in all_results if not r["pass"]]
    if failures:
        write_jsonl(os.path.join(data_dir, "failures.jsonl"), failures)

    # -- Write summary --
    summary = summarize_results(all_results)
    write_json(os.path.join(data_dir, "summary.json"), summary)

    # -- Terminal summary --
    print()
    print("  TOTAL: {total} cases, {pass_} pass, {fail} fail".format(
        total=summary["total"]["total"],
        pass_=summary["total"]["pass"],
        fail=summary["total"]["fail"],
    ))
    if failures:
        print(f"  {len(failures)} FAILURE(S):")
        for f in failures:
            print(f"    [{f['scenario']}] {f['name']}")
            for m in f.get("mismatches", []):
                print(f"      {m['field']}: expected={m['expected']}, "
                      f"actual={m['actual']}")
    print()
    print(f"  Reports written to: {data_dir}")
    print()

    # -- Write A-coverage reports --
    a_cov_json = a_cov.build_coverage_json()
    a_uncov_json = a_cov.build_uncovered_json()
    write_json(os.path.join(data_dir, "a_coverage.json"), a_cov_json)
    write_json(os.path.join(data_dir, "a_uncovered.json"), a_uncov_json)

    # Always write current-run A mismatch/repro artifacts. When there are
    # no A failures, a_mismatch_pool.jsonl is empty and a_repro_cases.json
    # contains [].

    # -- Generate standalone crash repro files --
    _crash_entries = [m for m in a_mismatches if m.get("failure_type") == "crash"]
    if _crash_entries:
        _repro_dir = os.path.join(_tb_dir, "repros")
        for entry in _crash_entries:
            try:
                fpath = _write_crash_repro_file(_repro_dir, entry)
                entry["repro_file"] = fpath
                entry["repro_command"] = f"python {os.path.relpath(fpath, _tb_dir)}"
            except Exception:
                pass
        print(f"  Crash repro files: {_repro_dir} ({len(_crash_entries)} files)")
    write_jsonl(os.path.join(data_dir, "a_mismatch_pool.jsonl"), a_mismatches)
    _gen_a_repro_json(data_dir, a_mismatches)

    # -- Generate A-coverage HTML --
    try:
        from framework.html_report import generate_a_html
        html_dir = os.path.join(_tb_dir, "reports", "html")
        generate_a_html(data_dir, html_dir)
        print(f"  A-coverage HTML: {os.path.join(html_dir, 'a_coverage.html')}")
    except Exception as e:
        print(f"  (A-coverage HTML skipped: {e})")

    # -- Write BCD trace reports --
    bcd_trace.write_reports(data_dir)
    try:
        from framework.trace_html import generate_bcd_html
        generate_bcd_html(data_dir, html_dir)
        print(f"  BCD trace HTML: {os.path.join(html_dir, 'bcd_trace.html')}")
    except Exception as e:
        print(f"  (BCD trace HTML skipped: {e})")

    # -- Write B config-sweep reports --
    b_collector.write_reports(data_dir)
    try:
        from framework.trace_html import generate_b_config_sweep_html
        generate_b_config_sweep_html(data_dir, html_dir)
        print(f"  B config-sweep HTML: {os.path.join(html_dir, 'b_config_sweep.html')}")
    except Exception as e:
        print(f"  (B config-sweep HTML skipped: {e})")

    # -- Write C packet-sweep reports --
    c_collector.write_reports(data_dir)
    try:
        from framework.trace_html import generate_c_packet_sweep_html
        generate_c_packet_sweep_html(data_dir, html_dir)
        print(f"  C packet-sweep HTML: {os.path.join(html_dir, 'c_packet_sweep.html')}")
    except Exception as e:
        print(f"  (C packet-sweep HTML skipped: {e})")

    return 0 if not failures else 1
'''


# ==================================================================
# README.md
# ==================================================================


def _gen_readme_md() -> str:
    """Generate README.md for the tb_project (updated for Step 5)."""
    return """# tb_project -- 8m L2 Switch Testbench

This directory contains the **testbench project** for verifying the 8-port
L2 switch chip compiler output (`c_project/`).

## Structure

```
tb_project/
|-- verify.py          <- YOU EDIT THIS -- test scenarios A/B/C/D
|-- README.md          <- this file
|-- Makefile           <- make help / make lib / make test / make clean
|-- build/             <- build artifacts (libtb_dut.so)
|-- bridge/            <- C-to-Python ctypes bridge
|   |-- tb_bridge.h    <- C snapshot struct + API declarations
|   |-- tb_bridge.c    <- C bridge implementation
|   |-- tb_schema.json <- DUT metadata + field list
|   |-- dut_wrapper.py <- ctypes Python wrapper (DUTWrapper)
|-- framework/         <- test framework (ABCD runner + coverage)
|   |-- runner.py      <- TestContext + run() loop
|   |-- scenario.py    <- TestCase dataclass + normalize
|   |-- packet.py      <- PacketFactory (ipv4_unicast, vlan, arp, ...)
|   |-- config.py      <- ConfigFactory + apply_config
|   |-- compare.py     <- snapshot comparison
|   |-- report.py      <- JSON/JSONL report writer
|   |-- coverage.py    <- A-class coverage collector
|   |-- html_report.py <- A coverage HTML report generator
|-- generated/         <- auto-generated Python modules
|   |-- observed_fields.py
|-- reports/           <- test run output
    |-- data/
    |   |-- summary.json
    |   |-- cases.jsonl
    |   |-- failures.jsonl
    |   |-- a_coverage.json
    |   |-- a_uncovered.json
    |   |-- a_mismatch_pool.jsonl
    |-- html/
        |-- a_coverage.html
```

## Quick Start

```bash
cd output/NNN/tb_project

# 1. Build the C shared library
make lib

# 2. Run all A/B/C/D scenarios
make test
```

## Formal ABCD Semantics

Default verify.py contains only **smoke placeholders**.
Replace `scenario_A/B/C/D` with real tests for production use.

|                | Random Packet | Fixed/Specific Packet |
|----------------|---------------|-----------------------|
| Random Config  | A             | B                     |
| Fixed Config   | C             | D                     |

- **A** = random config + random packet (coverage-driven)
- **B** = random config + fixed/specific packet
- **C** = fixed/specific config + random packet
- **D** = fixed/specific config + fixed/specific packet

The `scenario` field in TestCase controls which report category a case
belongs to. A-coverage reports only collect `scenario="A"` cases.

## How to Write Tests

Edit `verify.py` and fill in the four scenario functions.
Each receives a `ctx: TestContext` with:

| Attribute    | Type            | Purpose                              |
|--------------|-----------------|--------------------------------------|
| `ctx.dut`    | DUTWrapper      | device-under-test (init/process/snapshot) |
| `ctx.pkt`    | PacketFactory   | build Ethernet frames                |
| `ctx.cfg`    | ConfigFactory   | build chip config dicts              |

### Building test cases

```python
def scenario_A(ctx):
    pkt = ctx.pkt.ipv4_unicast()
    cfg = ctx.cfg.random_minimal()
    yield TestCase(
        name="my_test",
        scenario="A",
        packet=pkt,
        config=cfg,
        expected={"prIsIpv4": 1, "giTpid": 0x0800},
        tags=["smoke", "ipv4"],
    )
```

A scenario function can:
- Return `None` (no cases)
- Return a single `TestCase`
- Return a `list[TestCase]`
- `yield` multiple `TestCase` objects

### Multi-seed A coverage example

```python
def scenario_A(ctx):
    for seed in range(10000):
        pkt = ctx.pkt.ipv4_unicast()  # replace with random packet later
        cfg = ctx.cfg.random_minimal(seed)
        yield TestCase(
            name=f"A_seed_{seed}",
            scenario="A",
            packet=pkt,
            config=cfg,
            seed=seed,
            tags=["A", "random", "coverage"],
        )
```

(Full random packet generation via `PacketFactory.random()` is planned
for a future step.)

## A Coverage Report

Running `make test` automatically generates A-class coverage reports:

| File | Description |
|------|-------------|
| `reports/data/a_coverage.json` | Coverage data: case_stats, packet_coverage, config_coverage, snapshot_coverage, tag_coverage |
| `reports/data/a_uncovered.json` | Items never touched: registers, globals, tables, snapshot_fields, packet_bins |
| `reports/data/a_mismatch_pool.jsonl` | Failed A-cases with full packet_hex, config, expected, actual snapshot, mismatches, error, failure_type, packet_signature |
| `reports/data/a_repro_cases.json` | Machine-readable repro case list derived from mismatch pool. Empty `[]` when no A failures. |
| `reports/html/a_coverage.html` | Self-contained HTML report for human review |

### How to use a_uncovered.json

- Lists every register / global / table-field / snapshot-field / packet-bin
  that was **not** hit by A-class random tests.
- Use it to adjust random weights in scenario_A, or to create
  B/C/D directed tests targeting specific uncovered items.

### How to use a_mismatch_pool.jsonl

- `a_mismatch_pool.jsonl` is JSONL: one A failure record per line.
- Each line includes: `name, seed, tags, packet_hex, config, expected, actual, mismatches, error, failure_type, packet_signature`
- `a_repro_cases.json` is generated from the mismatch pool for machine-readable B/C/D replay.
- If there are no A failures, `a_mismatch_pool.jsonl` is empty and `a_repro_cases.json` contains `[]`.

**Note:** `a_coverage.html` is an A-class overview. For B/C/D per-case trace,
see `reports/html/bcd_trace.html` and `reports/data/bcd_trace.json`.

## Config Reference

`config` dict supports three sections, auto width selection
(<=32 bit uses `tb_set_u32`, >32 bit uses `tb_set_u64`):

```python
def scenario_D(ctx):
    cfg = ctx.cfg.fixed_default()

    # Indexed register (field-level, index -> value)
    cfg["registers"]["DsPort.portVid"] = {"0": 100, "1": 200}

    # Scalar singleton register
    cfg["registers"]["LoopDetectCtl.en"] = 0

    # 32-bit global
    cfg["globals"]["piSrcPort"] = 0

    # 64-bit global (auto uses tb_set_u64)
    cfg["globals"]["prMacDa"] = 0x001122334455

    # Table format (alternative syntax)
    cfg["tables"]["DsPort"] = {"0": {"portVid": 100, "aft": 1}}

    # DsMacKey raw word-array table (fid=12bit u32, macAddr=48bit u64)
    cfg["tables"]["DsMacKey"] = {
        "0": {"fid": 1, "macAddr": 0x001122334455}
    }

    yield TestCase(name="demo", scenario="D",
                   packet=ctx.pkt.ipv4_unicast(),
                   config=cfg)
```

## Current Status

**Step 4-8 completed:**
- config apply (registers/globals/tables/singleton/u64/DsMacKey)
- A coverage report (a_coverage.json / a_uncovered.json / a_coverage.html)
- BCD phase-level trace (bcd_trace.json / bcd_trace.html)
- C source-level instrumentation (TRACE_VAR macro, file:line:func)
- Random packet + config generators (PacketFactory.random / ConfigFactory.random_full)
- Multi-seed A coverage loop with A_MAX_SEEDS / A_COVERAGE_TARGET env vars

### Running A Coverage

```bash
# Quick smoke (1 seed, ~2 seconds)
A_MAX_SEEDS=1 make test

# Moderate coverage (1000 seeds, default)
make test

# Full coverage with 95% target
A_MAX_SEEDS=10000 A_COVERAGE_TARGET=0.95 make test
```

| Env Var | Default | Description |
|---------|---------|-------------|
| `A_MAX_SEEDS` | 1000 | Number of random seeds for scenario A |
| `A_COVERAGE_TARGET` | 1.0 | Target coverage (0.0-1.0) |

### Coverage Target vs Coverage Complete

- **core_coverage_complete**: registers / globals / tables / table_fields / packet_bins / snapshot_fields 全部覆盖（6 个核心维度 uncovered_count 均为 0）
- **combo_coverage_complete**: 所有有效报文组合都已至少命中一次
- **coverage_target_met**: 核心覆盖率（core_overall_percent）是否达到 A_COVERAGE_TARGET
- 以上字段出现在 a_uncovered.json 的 summary 中。

### BCD Trace Report

| File | Description |
|------|-------------|
| `reports/data/bcd_trace.json` | Per-case summary + all events |
| `reports/data/bcd_trace_events.jsonl` | One JSON event per line |
| `reports/html/bcd_trace.html` | Self-contained HTML trace viewer |

Only scenario B/C/D cases are traced. A cases use A coverage report instead.

### A Coverage vs BCD Trace

| Report | Scope | Purpose |
|--------|-------|---------|
| A Coverage | scenario A | What was covered / uncovered / failed |
| BCD Trace | scenarios B/C/D | What changed, when, by whom (phase-level) |

## Error handling

- Invalid names -> -1, recorded in failures.jsonl
- Index < 0 -> -2, index >= depth -> -3
- Scalar/singleton index != 0 -> -4
"""


# ==================================================================
# Makefile
# ==================================================================


def _gen_makefile() -> str:
    """Generate Makefile with lib / test / clean / help targets."""
    return r"""# Auto-generated by 8m Compiler  --  tb_project Makefile
# Builds libtb_dut.so from c_project sources + bridge layer.

CC       = gcc
CFLAGS   = -std=c99 -w -fcommon -fPIC
INCLUDES = -I../c_project/include -Ibridge

# -- c_project sources (exclude switch_api_gen.c -- reg writes via tb_bridge) --
C_SRCS   = $(wildcard ../c_project/src/*.c)
C_SRCS  := $(filter-out ../c_project/src/switch_api_gen.c, $(C_SRCS))
C_SRCS  += bridge/tb_bridge.c

C_OBJS   = $(patsubst ../c_project/src/%.c,build/c_%.o,$(filter ../c_project/src/%,$(C_SRCS)))
C_OBJS  += $(patsubst bridge/%.c,build/bridge_%.o,$(filter bridge/%,$(C_SRCS)))

TARGET   = build/libtb_dut.so

.PHONY: help lib test clean

help:
	@echo "make help"
	@echo "make lib"
	@echo "make test"
	@echo "make clean"

lib: $(TARGET)
	@echo "  [OK] $(TARGET) built."

$(TARGET): $(C_OBJS) | build
	$(CC) -shared -o $@ $^

build:
	mkdir -p build

build/c_%.o: ../c_project/src/%.c | build
	$(CC) $(CFLAGS) $(INCLUDES) -c -o $@ $<

build/bridge_%.o: bridge/%.c | build
	$(CC) $(CFLAGS) $(INCLUDES) -c -o $@ $<

test: lib
	python verify.py

clean:
	rm -rf build
"""


# ==================================================================
# Utility
# ==================================================================


def _write_if_changed(path: str, content: str, verbose: bool) -> None:
    """Write content to path, only if different from existing file."""
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            existing = f.read()
        if existing == content:
            if verbose:
                print(f"    {path} (unchanged)")
            return
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    if verbose:
        print(f"    {path} ({len(content)} bytes)")

