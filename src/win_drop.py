"""
模块 H.1：tkinterdnd2 拖拽路径解析与全局异常 / C 级硬崩溃兜底日志

已彻底弃用不稳定的 ctypes SetWindowLongPtrW 窗口过程钩子，改由原生 Tcl/Tk 扩展
tkinterdnd2 (tkdnd) 负责拖拽，本模块专注提供：
1. parse_dnd_files()：通过 root.tk.splitlist 准确解析含中文、空格、圆括号、花括号、
   跨盘符路径以及多文件同时拖入的 event.data；
2. enable_faulthandler()：程序启动最开头启用 Python 内置 faulthandler，把 C 级硬崩溃
   线索写入根目录 crash.log；
3. install_global_crash_guard()：接管 sys.excepthook 与 Tk.report_callback_exception，
   任何未预料 Python 异常都写入 crash.log 并弹出中文提示框，绝不静默闪退。
"""

from collections.abc import Callable
from datetime import datetime
import faulthandler
from pathlib import Path
import sys
import tkinter as tk
from tkinter import messagebox
import traceback

# 保持 faulthandler 日志文件句柄在进程生命周期内常驻，避免被 GC 关闭
_FAULTHANDLER_FILE = None


def enable_faulthandler(log_path: Path) -> bool:
    """在程序启动最开头启用 Python 内置 faulthandler，将底层硬崩溃堆栈写入 crash.log。"""
    global _FAULTHANDLER_FILE
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        fh = log_path.open("a", encoding="utf-8")
        _FAULTHANDLER_FILE = fh
        faulthandler.enable(file=fh, all_threads=True)
        return True
    except Exception:
        return False


def parse_dnd_files(root: tk.Tk, raw_data: str) -> list[str]:
    """
    安全解析 tkinterdnd2 <<Drop>> 事件传入的 event.data：
    - 优先使用 Tcl 原生 root.tk.splitlist(raw_data)，精准处理带空格的花括号路径
      （例如 `{./assets/example (Craftables).png}`）与多文件列表；
    - 对包含字面花括号或非常规转义的路径，自动做稳妥回退，绝不抛异常。
    """
    if not raw_data:
        return []

    text = str(raw_data).strip()
    if not text:
        return []

    items: list[str] = []
    try:
        split_items = root.tk.splitlist(text)
        items = [str(item) for item in split_items]
    except tk.TclError:
        # 回退处理：万一路径里带有未配对花括号导致 Tcl splitlist 报错，按整条路径剥离外层花括号
        fallback = text
        if fallback.startswith("{") and fallback.endswith("}"):
            fallback = fallback[1:-1]
        items = [fallback]

    cleaned: list[str] = []
    for item in items:
        s = item.strip()
        if len(s) >= 2 and ((s[0] == "{" and s[-1] == "}") or (s[0] == '"' and s[-1] == '"')):
            s = s[1:-1]
        if s:
            cleaned.append(s)
    return cleaned


def write_crash_log(
    log_path: Path,
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb,
    context: str = "",
) -> Path:
    """将完整异常堆栈追加写入 crash.log（UTF-8 编码），便于排查问题。"""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    entry = (
        f"================ [{timestamp}] {context or 'Unhandled Exception'} ================\n"
        f"{tb_text}\n"
    )
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(entry)
    except Exception:
        pass
    return log_path


def install_global_crash_guard(root: tk.Tk, log_path: Path) -> Callable[[BaseException], None]:
    """
    安装“永不静默闪退”兜底机制：
    - 接管 sys.excepthook 与 root.report_callback_exception；
    - 写入完整错误栈到 crash.log，并弹出清晰中文错误框。
    返回单参异常处理函数，供拖拽回调异常捕获直接复用。
    """

    def _handle_exception(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb,
        context: str = "",
        show_dialog: bool = True,
    ) -> None:
        write_crash_log(log_path, exc_type, exc_value, exc_tb, context=context)
        if show_dialog:
            try:
                messagebox.showerror(
                    "程序发生异常（已记录日志）",
                    f"操作过程中遇到未预料的错误：\n\n{exc_type.__name__}: {exc_value}\n\n"
                    f"完整错误详情已保存到：\n{log_path}\n\n"
                    "程序不会闪退关闭，你可以继续其他操作或将该日志发给开发者排查。",
                )
            except Exception:
                pass

    def _tk_callback_exception(exc_type, exc_value, exc_tb) -> None:
        _handle_exception(exc_type, exc_value, exc_tb, context="Tkinter Callback Exception")

    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        _handle_exception(exc_type, exc_value, exc_tb, context="Unhandled Python Exception")

    root.report_callback_exception = _tk_callback_exception  # type: ignore[method-assign]
    sys.excepthook = _sys_excepthook

    def _on_single_error(exc: BaseException) -> None:
        _handle_exception(type(exc), exc, exc.__traceback__, context="Drag-and-Drop Exception")

    return _on_single_error
