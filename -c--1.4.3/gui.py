'''
Author: TSN-Compiler 91383@tsn.local
Date: 2026-07-07 09:49:16
LastEditors: TSN-Compiler 91383@tsn.local
LastEditTime: 2026-07-10 15:55:27
FilePath: \-c--1.4.3\gui.py
Description: 这是默认设置,请设置`customMade`, 打开koroFileHeader查看配置 进行设置: https://github.com/OBKoro1/koro1FileHeader/wiki/%E9%85%8D%E7%BD%AE
'''
"""
gui.py — 八米编译器图形界面
单文件实现，基于 tkinter/ttk。
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import os
import sys
import shutil
import threading
from io import StringIO
from pathlib import Path


# ==================================================================
# 路径工具
# ==================================================================

def _get_base_dir() -> str:
    """获取应用根目录（exe 或脚本所在目录）。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    else:
        return os.path.dirname(os.path.abspath(__file__))


def _get_bundled_dir() -> str:
    """获取 PyInstaller 打包后的临时数据目录。"""
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS  # type: ignore[attr-defined]
    return os.path.dirname(os.path.abspath(__file__))


def _ensure_source_files() -> None:
    """确保 source/ 目录存在并包含必要的源文件。"""
    base = _get_base_dir()
    local_source = os.path.join(base, "source")
    bundled_source = os.path.join(_get_bundled_dir(), "source")
    if os.path.isdir(local_source) and os.path.isfile(os.path.join(local_source, "tinyReg.txt")):
        return
    if os.path.isdir(bundled_source):
        os.makedirs(local_source, exist_ok=True)
        for fname in os.listdir(bundled_source):
            src = os.path.join(bundled_source, fname)
            dst = os.path.join(local_source, fname)
            if os.path.isfile(src) and not os.path.exists(dst):
                shutil.copy2(src, dst)


def _get_default_path(filename: str) -> str:
    """获取源文件的默认路径（优先 source/ 目录）。"""
    base = _get_base_dir()
    # 优先用 source/ 下的文件
    candidate = os.path.join(base, "source", filename)
    if os.path.isfile(candidate):
        return os.path.normpath(candidate)
    # 回退到旧路径
    legacy = os.path.join(base, "..", "伪代码转c++", filename)
    return os.path.normpath(legacy)


def _resolve_spec_files_gui(spec_dir: str) -> tuple:
    """Scan a project directory for .h and .c files (GUI helper)."""
    import glob as _glob
    hs = sorted(_glob.glob(os.path.join(spec_dir, "*.h")))
    cs = sorted(_glob.glob(os.path.join(spec_dir, "*.c")))
    priority = ["globals.h", "types.h"]
    h_files = []
    for p in priority:
        path = os.path.join(spec_dir, p)
        if path in hs:
            h_files.append(path)
            hs.remove(path)
    h_files.extend(hs)
    return h_files, cs


class CompilerGUI:
    """八米编译器主界面。"""

    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("八米编译器 v1.0")
        self.root.geometry("860x700")
        self.root.minsize(700, 500)
        self._log_buffer: StringIO = StringIO()
        _ensure_source_files()  # exe 首次运行时释放源文件
        self._build_ui()
        self._refresh_ext_list()

    # ==================================================================
    # 界面构建
    # ==================================================================

    def _build_ui(self) -> None:
        """构建完整界面布局。"""
        main = ttk.Frame(self.root, padding="10")
        main.pack(fill=tk.BOTH, expand=True)

        # ── 标题 ──
        title = ttk.Label(main, text="编译器 v1.0", font=("Microsoft YaHei", 16, "bold"))
        title.pack(pady=(0, 10))

        # ── 模式选择 ──
        mode_frame = ttk.LabelFrame(main, text=" 输出模式 ", padding="8")
        mode_frame.pack(fill=tk.X, pady=(0, 8))
        self._mode_var = tk.StringVar(value="single")
        ttk.Radiobutton(mode_frame, text="单文件", variable=self._mode_var,
                        value="single").pack(side=tk.LEFT, padx=(0, 15))
        ttk.Radiobutton(mode_frame, text="工程 (include/src)", variable=self._mode_var,
                        value="project").pack(side=tk.LEFT, padx=(0, 15))
        ttk.Radiobutton(mode_frame, text="合并 (merge-only)", variable=self._mode_var,
                        value="merge").pack(side=tk.LEFT)

        # ── 输入文件区 ──
        file_frame = ttk.LabelFrame(main, text=" 输入文件 ", padding="8")
        file_frame.pack(fill=tk.X, pady=(0, 8))

        # Spec 文件（单文件模式）或工程目录（project模式）
        self._spec_var = tk.StringVar(value=_get_default_path("8mSpec_0821.c"))
        sp_row = ttk.Frame(file_frame)
        sp_row.pack(fill=tk.X, pady=2)
        ttk.Label(sp_row, text="Spec 文件:", width=10).pack(side=tk.LEFT)
        self._spec_entry = ttk.Entry(sp_row, textvariable=self._spec_var)
        self._spec_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        ttk.Button(sp_row, text="文件...", command=self._browse_spec).pack(side=tk.RIGHT, padx=(0, 2))
        ttk.Button(sp_row, text="目录...", command=self._browse_spec_dir).pack(side=tk.RIGHT)

        # Reg 文件（支持多个，分号分隔）
        self._reg_var = tk.StringVar(value=_get_default_path("tinyReg.txt"))
        reg_row = ttk.Frame(file_frame)
        reg_row.pack(fill=tk.X, pady=2)
        ttk.Label(reg_row, text="Reg 文件:", width=10).pack(side=tk.LEFT)
        self._reg_entry = ttk.Entry(reg_row, textvariable=self._reg_var)
        self._reg_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        ttk.Button(reg_row, text="文件...", command=self._browse_reg).pack(side=tk.RIGHT, padx=(0, 2))
        ttk.Button(reg_row, text="目录...", command=self._browse_reg_dir).pack(side=tk.RIGHT)

        # Header 文件
        self._header_var = tk.StringVar(value="")
        hdr_row = ttk.Frame(file_frame)
        hdr_row.pack(fill=tk.X, pady=2)
        self._auto_hdr_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(hdr_row, text="自动同名.h", variable=self._auto_hdr_var,
                        command=self._on_auto_header).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Label(hdr_row, text="Header:", width=8).pack(side=tk.LEFT)
        self._header_entry = ttk.Entry(hdr_row, textvariable=self._header_var)
        self._header_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=5)
        ttk.Button(hdr_row, text="文件...", command=self._browse_header).pack(side=tk.RIGHT, padx=(0, 2))
        ttk.Button(hdr_row, text="目录...", command=self._browse_header_dir).pack(side=tk.RIGHT)

        # ── 扩展文件区 ──
        ext_frame = ttk.LabelFrame(main, text=" 扩展文件 (.ext) ", padding="8")
        ext_frame.pack(fill=tk.X, pady=(0, 8))

        ext_top = ttk.Frame(ext_frame)
        ext_top.pack(fill=tk.X)
        ttk.Label(ext_top, text="已加载的扩展：").pack(side=tk.LEFT)
        btn_remove = ttk.Button(ext_top, text="移除选中", command=self._remove_ext)
        btn_remove.pack(side=tk.RIGHT, padx=(4, 0))
        btn_import = ttk.Button(ext_top, text="导入 .ext...", command=self._import_ext)
        btn_import.pack(side=tk.RIGHT)

        # 扩展列表
        self._ext_list = tk.Listbox(ext_frame, height=4, font=("Consolas", 9))
        self._ext_list.pack(fill=tk.X, pady=(4, 0))
        scroll_ext = ttk.Scrollbar(ext_frame, orient=tk.VERTICAL, command=self._ext_list.yview)
        scroll_ext.pack(side=tk.RIGHT, fill=tk.Y)
        self._ext_list.config(yscrollcommand=scroll_ext.set)

        # ── 输出目录区 ──
        out_frame = ttk.LabelFrame(main, text=" 输出目录 ", padding="8")
        out_frame.pack(fill=tk.X, pady=(0, 8))
        out_row = ttk.Frame(out_frame)
        out_row.pack(fill=tk.X)
        self._out_var = tk.StringVar(value="./output")
        self._out_entry = ttk.Entry(out_row, textvariable=self._out_var)
        self._out_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 5))
        ttk.Button(out_row, text="浏览...", command=self._browse_output).pack(side=tk.RIGHT)

        # ── 按钮区 ──
        btn_frame = ttk.Frame(main)
        btn_frame.pack(fill=tk.X, pady=(0, 8))
        self._compile_btn = ttk.Button(btn_frame, text="  编  译  ", command=self._compile)
        self._compile_btn.pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(btn_frame, text="  清除日志  ", command=self._clear_log).pack(side=tk.LEFT)

        # ── 状态标签 ──
        self._status_var = tk.StringVar(value="● 就绪")
        self._status_label = ttk.Label(main, textvariable=self._status_var,
                                       foreground="gray", font=("Microsoft YaHei", 9))
        self._status_label.pack(anchor=tk.W, pady=(0, 6))

        # ── 日志区 ──
        log_frame = ttk.LabelFrame(main, text=" 输出日志 ", padding="4")
        log_frame.pack(fill=tk.BOTH, expand=True)
        self._log_text = tk.Text(log_frame, wrap=tk.WORD, font=("Consolas", 9),
                                 state=tk.DISABLED, bg="#1e1e1e", fg="#d4d4d4",
                                 insertbackground="white")
        self._log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll_log = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self._log_text.yview)
        scroll_log.pack(side=tk.RIGHT, fill=tk.Y)
        self._log_text.config(yscrollcommand=scroll_log.set)

    # ==================================================================
    # 文件浏览回调
    # ==================================================================

    def _browse_spec(self) -> None:
        paths = filedialog.askopenfilenames(
            title="选择 Spec 文件（可多选）",
            filetypes=[("C/伪C 文件", "*.c *.txt"), ("所有文件", "*.*")]
        )
        if paths:
            self._spec_var.set(";".join(os.path.normpath(p) for p in paths))
            self._on_auto_header()

    def _browse_spec_dir(self) -> None:
        path = filedialog.askdirectory(title="选择工程目录（含 .h/.c）")
        if path:
            self._spec_var.set(os.path.normpath(path))
            self._mode_var.set("project")

    def _browse_reg(self) -> None:
        paths = filedialog.askopenfilenames(
            title="选择 Reg 文件（可多选）",
            filetypes=[("TXT 文件", "*.txt"), ("所有文件", "*.*")]
        )
        if paths:
            current = self._reg_var.get().strip()
            new = ";".join(os.path.normpath(p) for p in paths)
            if current:
                self._reg_var.set(current + ";" + new)
            else:
                self._reg_var.set(new)

    def _browse_reg_dir(self) -> None:
        path = filedialog.askdirectory(title="选择 Reg 目录（含 .txt）")
        if path:
            current = self._reg_var.get().strip()
            if current:
                self._reg_var.set(current + ";" + os.path.normpath(path))
            else:
                self._reg_var.set(os.path.normpath(path))

    def _browse_header(self) -> None:
        paths = filedialog.askopenfilenames(
            title="选择 Header 文件（可多选）",
            filetypes=[("Header 文件", "*.h"), ("所有文件", "*.*")]
        )
        if paths:
            self._auto_hdr_var.set(False)
            current = self._header_var.get().strip()
            new = ";".join(os.path.normpath(p) for p in paths)
            if current:
                self._header_var.set(current + ";" + new)
            else:
                self._header_var.set(new)

    def _browse_header_dir(self) -> None:
        path = filedialog.askdirectory(title="选择 Header 目录")
        if path:
            self._auto_hdr_var.set(False)
            self._header_var.set(os.path.normpath(path))

    def _on_auto_header(self) -> None:
        """当勾选自动同名.h时，清空手动header输入。"""
        if self._auto_hdr_var.get():
            self._header_var.set("")

    def _browse_output(self) -> None:
        path = filedialog.askdirectory(title="选择输出目录")
        if path:
            self._out_var.set(os.path.normpath(path))

    # ==================================================================
    # 扩展管理
    # ==================================================================

    def _get_source_dir(self) -> str:
        """获取 source/ 目录的绝对路径。"""
        return os.path.join(_get_base_dir(), "source")

    def _import_ext(self) -> None:
        """导入 .ext 文件到 source/ 目录。"""
        files = filedialog.askopenfilenames(
            title="选择扩展文件",
            filetypes=[("扩展文件", "*.ext"), ("所有文件", "*.*")]
        )
        if not files:
            return
        source_dir = self._get_source_dir()
        os.makedirs(source_dir, exist_ok=True)
        copied = 0
        for f in files:
            dest = os.path.join(source_dir, os.path.basename(f))
            if os.path.abspath(f) != os.path.abspath(dest):
                shutil.copy2(f, dest)
                copied += 1
        self._refresh_ext_list()
        self._log(f"已导入 {copied} 个扩展文件到 {source_dir}")

    def _remove_ext(self) -> None:
        """移除选中的 .ext 文件。"""
        sel = self._ext_list.curselection()
        if not sel:
            messagebox.showinfo("提示", "请先在列表中选择要移除的扩展文件。")
            return
        item_text = self._ext_list.get(sel[0])
        fname = item_text.split()[1] if len(item_text.split()) > 1 else ""
        if not fname or not fname.endswith(".ext"):
            messagebox.showwarning("错误", "无法解析选中的文件名。")
            return
        if not messagebox.askyesno("确认移除", f"确定要删除 {fname} 吗？"):
            return
        filepath = os.path.join(self._get_source_dir(), fname)
        try:
            os.remove(filepath)
            self._log(f"已移除: {fname}")
        except OSError as e:
            messagebox.showerror("错误", f"删除失败: {e}")
        self._refresh_ext_list()

    def _refresh_ext_list(self) -> None:
        """刷新扩展列表显示。"""
        self._ext_list.delete(0, tk.END)
        source_dir = self._get_source_dir()
        if not os.path.isdir(source_dir):
            return
        for f in sorted(os.listdir(source_dir)):
            if not f.endswith(".ext") or f.upper().startswith("README"):
                continue
            info = self._parse_ext_info(os.path.join(source_dir, f))
            self._ext_list.insert(tk.END, info)

    def _parse_ext_info(self, filepath: str) -> str:
        """解析 .ext 文件，返回一行摘要信息。"""
        filename = os.path.basename(filepath)
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                text = f.read()
            # 尝试解析第一个定义块
            blocks = [b.strip() for b in text.split("\n---\n") if b.strip()]
            if not blocks:
                blocks = [text.strip()]
            parts = []
            for block in blocks:
                info = self._parse_block_info(block)
                if info:
                    parts.append(info)
            if parts:
                return f"✓ {filename:30s} {' | '.join(parts)}"
            return f"✓ {filename:30s} (空扩展)"
        except Exception:
            return f"✗ {filename:30s} (解析失败)"

    @staticmethod
    def _parse_block_info(block: str) -> str:
        """解析单个扩展定义块，返回 '类型: 关键字' 字符串。"""
        ext_type = ""
        keyword = ""
        operator = ""
        for line in block.split("\n"):
            line = line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            key, _, value = line.partition(":")
            key = key.strip()
            value = value.strip()
            if key == "类型":
                ext_type = value
            elif key == "关键字":
                keyword = value
            elif key == "操作符":
                operator = value
        if ext_type == "hardware_primitive":
            return f"硬件原语: {keyword}"
        elif ext_type == "statement":
            return f"控制流: {keyword}"
        elif ext_type == "expression":
            return f"表达式: {operator}"
        return ""

    # ==================================================================
    # 编译
    # ==================================================================

    def _compile(self) -> None:
        """启动编译线程。"""
        import glob as _glob

        spec = self._spec_var.get().strip()
        reg_raw = self._reg_var.get().strip()
        out_dir = self._out_var.get().strip()
        mode = self._mode_var.get()

        if not spec or not reg_raw:
            messagebox.showwarning("输入不完整", "请先选择 Spec 文件和 Reg 文件。")
            return

        # 解析 reg 文件列表（分号或换行分隔，支持目录展开）
        reg_parts = [r.strip() for r in reg_raw.replace("\n", ";").split(";") if r.strip()]
        reg_files = []
        for rp in reg_parts:
            if os.path.isdir(rp):
                reg_files.extend(sorted(_glob.glob(os.path.join(rp, "*.txt"))))
            else:
                reg_files.append(rp)

        project_mode = (mode == "project")
        merge_only = (mode == "merge")

        # 解析 header 文件
        h_files = []
        if not self._auto_hdr_var.get():
            hdr_raw = self._header_var.get().strip()
            if hdr_raw:
                for h in hdr_raw.replace("\n", ";").split(";"):
                    h = h.strip()
                    if os.path.isdir(h):
                        h_files.extend(sorted(_glob.glob(os.path.join(h, "*.h"))))
                    elif h:
                        h_files.append(h)
        else:
            # Auto-detect .h for each spec file
            spec_parts = [s.strip() for s in spec.replace("\n", ";").split(";") if s.strip()]
            for sp in spec_parts:
                if os.path.isfile(sp):
                    spec_base = os.path.splitext(sp)[0]
                    auto_h = spec_base + ".h"
                    if os.path.isfile(auto_h) and auto_h not in h_files:
                        h_files.append(auto_h)

        # 解析 spec 文件列表（分号或换行分隔，支持目录展开）
        spec_parts = [s.strip() for s in spec.replace("\n", ";").split(";") if s.strip()]
        if project_mode:
            # spec path is a directory
            spec_dir = spec_parts[0] if spec_parts else "."
            hd, cf = _resolve_spec_files_gui(spec_dir)
            h_files = list(dict.fromkeys(h_files + hd))  # dedup
            c_files = cf
        else:
            c_files = []
            for sp in spec_parts:
                if os.path.isdir(sp):
                    c_files.extend(sorted(_glob.glob(os.path.join(sp, "*.c"))))
                else:
                    c_files.append(sp)
        if not c_files:
            messagebox.showwarning("输入不完整", "未找到任何 .c 文件。")
            return

        # ── 模式边界检查 ──
        if mode == "single" and len(c_files) > 1:
            messagebox.showwarning(
                "单文件模式限制",
                "单文件模式只能选择一个伪代码 C 文件。\n"
                "多个 C 文件请使用「工程模式」或「合并模式」。"
            )
            return

        spec_path_for_pipeline = spec_parts[0] if spec_parts else c_files[0]

        self._refresh_ext_list()
        self._compile_btn.config(state=tk.DISABLED)
        self._status_var.set("● 编译中...")
        self._status_label.config(foreground="orange")
        self._clear_log()

        thread = threading.Thread(target=self._compile_thread,
                                  args=(spec_path_for_pipeline, reg_files, out_dir, h_files, c_files,
                                        project_mode, merge_only), daemon=True)
        thread.start()

    def _compile_thread(self, spec: str, reg_files: list, out_dir: str,
                        h_files: list, c_files: list,
                        project_mode: bool, merge_only: bool) -> None:
        """后台编译线程。"""
        try:
            from compiler.pipeline import CompilerPipeline
            pipeline = CompilerPipeline(
                spec_path=spec,
                reg_paths=reg_files,
                output_dir=out_dir,
                target="c",
                verbose=True,
                h_files=h_files,
                c_files=c_files,
                project_mode=project_mode,
                merge_only=merge_only,
            )
            old_stdout = sys.stdout
            sys.stdout = self._log_buffer = StringIO()
            pipeline.run()
            sys.stdout = old_stdout
            log_text = self._log_buffer.getvalue()
            self.root.after(0, self._compile_done, log_text)
        except Exception as e:
            import traceback
            err_msg = f"{e}\n{traceback.format_exc()}"
            self.root.after(0, self._compile_error, err_msg)

    def _compile_done(self, log_text: str) -> None:
        """编译完成回调（主线程）。"""
        self._log(log_text)
        # 列出生成文件 — 在 output 目录下查找最新的 build_* 子文件夹
        out_dir = self._out_var.get().strip()
        files_info = []
        build_dir = self._find_latest_build(out_dir)
        if build_dir:
            for name in sorted(os.listdir(build_dir)):
                fpath = os.path.join(build_dir, name)
                if os.path.isfile(fpath):
                    size = os.path.getsize(fpath)
                    files_info.append(f"  {fpath}  ({size} bytes)")
        if files_info:
            self._log("✓ 编译完成! 输出文件夹: " + build_dir)
            self._log("生成文件:\n" + "\n".join(files_info))
        else:
            self._log("✓ 编译完成! 输出文件夹: " + str(build_dir or out_dir))
        self._status_var.set("✓ 编译完成")
        self._status_label.config(foreground="green")
        self._compile_btn.config(state=tk.NORMAL)

    @staticmethod
    def _find_latest_build(out_dir: str) -> str:
        """在输出目录下查找最新的 build_* 子文件夹。"""
        if not os.path.isdir(out_dir):
            return out_dir
        builds = []
        for name in os.listdir(out_dir):
            full = os.path.join(out_dir, name)
            if os.path.isdir(full) and name.startswith("build_"):
                builds.append(full)
        if builds:
            # 按修改时间排序，返回最新的
            builds.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            return builds[0]
        return out_dir

    def _compile_error(self, err_msg: str) -> None:
        """编译错误回调（主线程）。"""
        self._log(f"✗ 编译失败:\n{err_msg}")
        self._status_var.set("✗ 编译失败")
        self._status_label.config(foreground="red")
        self._compile_btn.config(state=tk.NORMAL)

    # ==================================================================
    # 日志
    # ==================================================================

    def _log(self, text: str) -> None:
        """向日志区追加文本（线程安全）。"""
        self._log_text.config(state=tk.NORMAL)
        self._log_text.insert(tk.END, text + "\n")
        self._log_text.see(tk.END)
        self._log_text.config(state=tk.DISABLED)

    def _clear_log(self) -> None:
        """清空日志区。"""
        self._log_text.config(state=tk.NORMAL)
        self._log_text.delete("1.0", tk.END)
        self._log_text.config(state=tk.DISABLED)


if __name__ == "__main__":
    app = CompilerGUI()
    app.root.mainloop()
