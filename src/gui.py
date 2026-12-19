"""
模块 C.2：星露谷 1.6 CP / AT 三合一桌面工具箱（完整版）

界面包含 3 个标签页：
1. 【CP 转 AT】：拖入 [CP] 文件夹，支持单图建筑、季节变量、农舍自动切分、EditImage 大图裁剪；
2. 【AT 转 CP】：拖入 [AT] 文件夹，兼容新版拆分图与旧版整图切分，可选择导出第几款变体；
3. 【PNG 一键制包】：拖入单张 .png 图片，自动按文件名/尺寸匹配 37 种原版建筑，一键生成 AT 或 CP！

智能拖放路由：
无论停在哪个标签页，直接往窗口里拖东西就会自动识别：
- 拖 CP 文件夹 -> 自动切到【CP 转 AT】
- 拖 AT 文件夹 -> 自动切到【AT 转 CP】
- 拖 .png 图片 -> 自动切到【PNG 一键制包】
"""

import os
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from PIL import Image

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD

    HAS_TKDND = True
except ImportError:
    DND_FILES = None
    TkinterDnD = None
    HAS_TKDND = False

from src.at_parser import convert_at_to_cp
from src.at_writer import AT_FRAMEWORK_ID, ATTextureEntry, DEFAULT_AT_MIN_VERSION, write_at_pack
from src.cli import convert_cp_to_at
from src.cp_parser import ModManifest, parse_manifest
from src.cp_writer import CPImageEntry, write_cp_gmcm_multistyle_pack, write_cp_pack
from src.craftable_packager import (
    CraftablePackItem,
    build_craftable_packs,
    inspect_craftable_images,
)
from src.image_diff import split_houses_composite
from src.misc_tab import MiscCPTab
from src.report import format_report_text
from src.slicer_tab import AutoSlicerTab
from src.vanilla_lookup import BuildingOption, CraftableInfo, VanillaLookup
from src.win_drop import enable_faulthandler, install_global_crash_guard, parse_dnd_files

# 特殊复合大图模式标签（用于 272x432 同时包含 3 级农舍 + 2 状态温室的 houses.png）
COMPOSITE_HOUSES_LABEL = "★ 复合大图：农舍(0~3级) + 温室 自动拆分 (272x432)"

# 热门第三方 Mod 预设目标（仅 CP + GMCM 支持）：显示名 -> (Target, 宽, 高, Action)
EXTRA_CP_TARGETS: dict[str, tuple[str, int, int, str]] = {
    "★ Tractor Mod 拖拉机本体 (224x128，仅 CP/GMCM)": (
        "Mods/Pathoschild.TractorMod/Tractor",
        224,
        128,
        "EditImage",
    ),
    "★ Tractor Mod 拖拉机车库 (64x80，仅 CP/GMCM)": (
        "Mods/Pathoschild.TractorMod/Garage",
        64,
        80,
        "EditImage",
    ),
}

# 自动定位项目根目录（src/gui.py 的上一级的上一级）
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_VANILLA_DIR = PROJECT_ROOT / "vanilla"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"
CRASH_LOG_PATH = PROJECT_ROOT / "crash.log"

# 季节下拉框选项：界面显示文字 -> 传给 AT/CP 的季节列表
SEASON_OPTIONS: list[tuple[str, list[str]]] = [
    ("全季节（四季通用）", []),
    ("Spring（春季）", ["Spring"]),
    ("Summer（夏季）", ["Summer"]),
    ("Fall（秋季）", ["Fall"]),
    ("Winter（冬季）", ["Winter"]),
]


def guess_season_label_from_filename(filename: str) -> str:
    """根据 PNG 文件名里是否包含 spring/summer/fall/winter 自动猜测季节。"""
    lower = filename.lower()
    if "spring" in lower:
        return "Spring（春季）"
    if "summer" in lower:
        return "Summer（夏季）"
    if "fall" in lower or "autumn" in lower:
        return "Fall（秋季）"
    if "winter" in lower:
        return "Winter（冬季）"
    return "全季节（四季通用）"


def detect_mod_pack_type(folder: Path) -> str:
    """
    快速查看文件夹里的 manifest.json，判断它是 CP Mod 还是 AT Mod。
    返回："AT"、"CP" 或 "UNKNOWN"
    """
    if not (folder / "manifest.json").is_file():
        return "UNKNOWN"
    try:
        manifest = parse_manifest(folder)
    except Exception:
        return "UNKNOWN"

    pack_id = manifest.content_pack_for.lower()
    if pack_id == AT_FRAMEWORK_ID.lower():
        return "AT"
    if pack_id == "pathoschild.contentpatcher":
        return "CP"
    return "UNKNOWN"


class CPToATApp:
    """星露谷 CP / AT 三合一桌面小工具主窗口。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("星露谷 1.6 · CP / AT 双向美化工具箱")
        self.root.geometry("780x650")
        self.root.minsize(680, 560)

        # 加载原版建筑与 1.6 原版工艺品列表，供「PNG 一键制包」与「大图自动切块」使用
        self.lookup_tool = VanillaLookup(DEFAULT_VANILLA_DIR)
        self.all_buildings: list[BuildingOption] = self.lookup_tool.list_all_buildings()
        self.building_by_label: dict[str, BuildingOption] = {
            b.display_label: b for b in self.all_buildings
        }
        self.all_craftables: list[CraftableInfo] = self.lookup_tool.list_all_craftables()
        self.craftable_by_label: dict[str, CraftableInfo] = {
            c.selector_label: c for c in self.all_craftables
        }
        self.all_craftable_labels: list[str] = [c.selector_label for c in self.all_craftables]

        # --- 标签页 1（CP 转 AT）的状态 ---
        self.selected_cp_path: Path | None = None
        self.last_cp2at_output: Path | None = None
        self.selected_cp_var = tk.StringVar(value="（尚未选择 CP Mod 文件夹）")
        self.cp2at_output_var = tk.StringVar(value=str(DEFAULT_OUTPUT_DIR))
        self.cp2at_status_var = tk.StringVar(
            value="提示：把 [CP] Mod 文件夹拖进窗口，点击“开始转换”即可生成 [AT] Mod"
        )

        # --- 标签页 2（AT 转 CP）的状态 ---
        self.selected_at_path: Path | None = None
        self.last_at2cp_output: Path | None = None
        self.selected_at_var = tk.StringVar(value="（尚未选择 AT Mod 文件夹）")
        self.at2cp_output_var = tk.StringVar(value=str(DEFAULT_OUTPUT_DIR))
        self.at_use_gmcm_var = tk.BooleanVar(value=True)  # 默认开启：多变体自动生成 GMCM 菜单
        self.at_variation_var = tk.IntVar(value=1)  # 关闭 GMCM 时，单选第几款（从 1 开始）
        self.at2cp_status_var = tk.StringVar(
            value="提示：把 [AT] Mod 文件夹拖进窗口，点击“开始转换”即可生成 [CP] Mod"
        )

        # --- 标签页 3（PNG 一键制包，支持单张或多张 PNG / 散装 PNG 文件夹）的状态 ---
        self.selected_png_paths: list[Path] = []
        self.selected_png_size: tuple[int, int] | None = None
        self.last_png_output: Path | None = None
        self.png_path_var = tk.StringVar(value="（尚未选择 PNG 图片或多图文件夹）")
        self.png_target_kind_var = tk.StringVar(value="building")  # "building" | "craftable"
        self.png_craftable_search_var = tk.StringVar(value="")
        # 下拉默认包含：复合模式 + Tractor 等第三方预设 + 全部 37 种原版建筑
        self.all_png_target_labels: list[str] = (
            [COMPOSITE_HOUSES_LABEL]
            + list(EXTRA_CP_TARGETS.keys())
            + [b.display_label for b in self.all_buildings]
        )
        self.png_target_var = tk.StringVar(
            value=self.all_png_target_labels[0] if self.all_png_target_labels else ""
        )
        self.png_craftable_var = tk.StringVar(
            value=self.all_craftable_labels[0] if self.all_craftable_labels else ""
        )
        self.png_season_var = tk.StringVar(value="全季节（四季通用）")
        self.png_format_var = tk.StringVar(value="AT")  # "AT" / "CP" / "BOTH"
        self.png_mod_name_var = tk.StringVar(value="")
        self.png_author_var = tk.StringVar(value="Player")
        self.png_output_var = tk.StringVar(value=str(DEFAULT_OUTPUT_DIR))
        self.png_status_var = tk.StringVar(
            value="提示：把任意一张 .png 图片拖进窗口，程序会自动按尺寸帮你匹配原版建筑"
        )

        self._crash_handler = install_global_crash_guard(self.root, CRASH_LOG_PATH)
        self._dnd_enabled = False
        self._build_ui()
        self._bind_drag_and_drop()

    def _build_ui(self) -> None:
        """搭建顶部标题 + 三标签页（Notebook）。"""
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            outer,
            text="星露谷物语 1.6 · CP / AT 双向美化工具箱",
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(anchor=tk.W, pady=(0, 8))

        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        # 标签页 1：CP 转 AT
        self.tab_cp2at = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(self.tab_cp2at, text="  CP 转 AT  ")
        self._build_cp2at_tab(self.tab_cp2at)

        # 标签页 2：AT 转 CP
        self.tab_at2cp = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(self.tab_at2cp, text="  AT 转 CP  ")
        self._build_at2cp_tab(self.tab_at2cp)

        # 标签页 3：PNG 一键制包
        self.tab_png = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(self.tab_png, text="  PNG 一键制包（AT / CP）  ")
        self._build_png_tab(self.tab_png)

        # 标签页 4：大图自动切块（缩略图预览工作台）
        self.tab_slicer = AutoSlicerTab(
            self.notebook,
            all_buildings=self.all_buildings,
            vanilla_dir=DEFAULT_VANILLA_DIR,
            default_output_dir=DEFAULT_OUTPUT_DIR,
            project_root=PROJECT_ROOT,
            all_craftables=self.all_craftables,
        )
        self.notebook.add(self.tab_slicer, text="  大图自动切块（建筑 / 家具 / 工艺品）  ")

        # 标签页 5：杂项 PNG 一键转 CP
        self.tab_misc = MiscCPTab(
            self.notebook,
            vanilla_dir=DEFAULT_VANILLA_DIR,
            default_output_dir=DEFAULT_OUTPUT_DIR,
            project_root=PROJECT_ROOT,
        )
        self.notebook.add(self.tab_misc, text="  杂项 PNG 一键转 CP  ")

    # =========================================================================
    # 标签页 1：CP 转 AT
    # =========================================================================
    def _build_cp2at_tab(self, parent: ttk.Frame) -> None:
        self.cp_drop_zone = tk.Label(
            parent,
            text="把 [CP] Mod 文件夹拖到这里\n\n（支持单图建筑、季节变量、农舍自动切分、EditImage 大图裁剪）",
            font=("Microsoft YaHei UI", 11),
            bg="#F3F7FA",
            fg="#2C3E50",
            relief="ridge",
            bd=2,
            height=4,
            cursor="hand2",
        )
        self.cp_drop_zone.pack(fill=tk.X, pady=(0, 10))
        self.cp_drop_zone.bind("<Button-1>", lambda _event: self.choose_cp_folder())

        path_grid = ttk.Frame(parent)
        path_grid.pack(fill=tk.X, pady=(0, 8))
        path_grid.columnconfigure(1, weight=1)

        ttk.Label(path_grid, text="源 CP Mod：").grid(row=0, column=0, sticky=tk.W, pady=3)
        ttk.Entry(path_grid, textvariable=self.selected_cp_var, state="readonly").grid(
            row=0, column=1, sticky=tk.EW, padx=(4, 8), pady=3
        )
        ttk.Button(path_grid, text="选择文件夹...", command=self.choose_cp_folder).grid(
            row=0, column=2, pady=3
        )

        ttk.Label(path_grid, text="输出目录：").grid(row=1, column=0, sticky=tk.W, pady=3)
        ttk.Entry(path_grid, textvariable=self.cp2at_output_var, state="readonly").grid(
            row=1, column=1, sticky=tk.EW, padx=(4, 8), pady=3
        )
        ttk.Button(
            path_grid,
            text="更改目录...",
            command=lambda: self._choose_output_dir(self.cp2at_output_var),
        ).grid(row=1, column=2, pady=3)

        action_bar = ttk.Frame(parent)
        action_bar.pack(fill=tk.X, pady=(2, 8))

        self.cp_convert_btn = ttk.Button(
            action_bar, text="开始转换（CP → AT）", command=self.run_cp_to_at, state=tk.DISABLED
        )
        self.cp_convert_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.cp_open_btn = ttk.Button(
            action_bar,
            text="打开输出文件夹",
            command=lambda: self._open_dir(self.last_cp2at_output, self.cp2at_output_var.get()),
            state=tk.DISABLED,
        )
        self.cp_open_btn.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(action_bar, text="清空报告", command=self.clear_cp_report).pack(side=tk.RIGHT)

        ttk.Label(parent, text="转换报告：", font=("Microsoft YaHei UI", 10, "bold")).pack(
            anchor=tk.W, pady=(0, 4)
        )
        self.cp_report_box = scrolledtext.ScrolledText(
            parent, font=("Consolas", 10), wrap=tk.WORD, height=12, state=tk.DISABLED
        )
        self.cp_report_box.pack(fill=tk.BOTH, expand=True, pady=(0, 6))
        self._write_textbox(
            self.cp_report_box,
            "准备就绪。拖入任意 [CP] Mod 文件夹即可转换（也可以直接拖 [AT] 文件夹或 .png 图片，会自动切换标签页）。",
        )

        ttk.Label(parent, textvariable=self.cp2at_status_var, foreground="#4A6572").pack(anchor=tk.W)

    # =========================================================================
    # 标签页 2：AT 转 CP
    # =========================================================================
    def _build_at2cp_tab(self, parent: ttk.Frame) -> None:
        self.at_drop_zone = tk.Label(
            parent,
            text="把 [AT] Mod 文件夹拖到这里\n\n（自动兼容新版 texture_0.png 拆分图与旧版 texture.png 整图）",
            font=("Microsoft YaHei UI", 11),
            bg="#F3F7FA",
            fg="#2C3E50",
            relief="ridge",
            bd=2,
            height=4,
            cursor="hand2",
        )
        self.at_drop_zone.pack(fill=tk.X, pady=(0, 10))
        self.at_drop_zone.bind("<Button-1>", lambda _event: self.choose_at_folder())

        path_grid = ttk.Frame(parent)
        path_grid.pack(fill=tk.X, pady=(0, 8))
        path_grid.columnconfigure(1, weight=1)

        ttk.Label(path_grid, text="源 AT Mod：").grid(row=0, column=0, sticky=tk.W, pady=3)
        ttk.Entry(path_grid, textvariable=self.selected_at_var, state="readonly").grid(
            row=0, column=1, sticky=tk.EW, padx=(4, 8), pady=3
        )
        ttk.Button(path_grid, text="选择文件夹...", command=self.choose_at_folder).grid(
            row=0, column=2, pady=3
        )

        ttk.Label(path_grid, text="输出目录：").grid(row=1, column=0, sticky=tk.W, pady=3)
        ttk.Entry(path_grid, textvariable=self.at2cp_output_var, state="readonly").grid(
            row=1, column=1, sticky=tk.EW, padx=(4, 8), pady=3
        )
        ttk.Button(
            path_grid,
            text="更改目录...",
            command=lambda: self._choose_output_dir(self.at2cp_output_var),
        ).grid(row=1, column=2, pady=3)

        # 多变体处理：默认生成 GMCM 下拉菜单；取消勾选则只导出指定第 N 款
        var_row = ttk.Frame(parent)
        var_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Checkbutton(
            var_row,
            text="多变体时自动生成 GMCM 游戏内选款菜单（ConfigSchema）",
            variable=self.at_use_gmcm_var,
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Label(var_row, text="若不勾选，则仅导出第").pack(side=tk.LEFT)
        ttk.Spinbox(
            var_row,
            from_=1,
            to=99,
            width=4,
            textvariable=self.at_variation_var,
        ).pack(side=tk.LEFT, padx=3)
        ttk.Label(var_row, text="款").pack(side=tk.LEFT)

        action_bar = ttk.Frame(parent)
        action_bar.pack(fill=tk.X, pady=(2, 8))

        self.at_convert_btn = ttk.Button(
            action_bar, text="开始转换（AT → CP）", command=self.run_at_to_cp, state=tk.DISABLED
        )
        self.at_convert_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.at_open_btn = ttk.Button(
            action_bar,
            text="打开输出文件夹",
            command=lambda: self._open_dir(self.last_at2cp_output, self.at2cp_output_var.get()),
            state=tk.DISABLED,
        )
        self.at_open_btn.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(action_bar, text="清空报告", command=self.clear_at_report).pack(side=tk.RIGHT)

        ttk.Label(parent, text="转换报告：", font=("Microsoft YaHei UI", 10, "bold")).pack(
            anchor=tk.W, pady=(0, 4)
        )
        self.at_report_box = scrolledtext.ScrolledText(
            parent, font=("Consolas", 10), wrap=tk.WORD, height=11, state=tk.DISABLED
        )
        self.at_report_box.pack(fill=tk.BOTH, expand=True, pady=(0, 6))
        self._write_textbox(
            self.at_report_box,
            "准备就绪。拖入任意 [AT] Mod 文件夹即可转换为标准 1.6 [CP] Mod（含农舍与季节支持）。",
        )

        ttk.Label(parent, textvariable=self.at2cp_status_var, foreground="#4A6572").pack(anchor=tk.W)

    # =========================================================================
    # 标签页 3：PNG 一键制包（生成 AT / CP）
    # =========================================================================
    def _build_png_tab(self, parent: ttk.Frame) -> None:
        self.png_drop_zone = tk.Label(
            parent,
            text="把 1 张 / 多张 .png 图片，或整个散装 PNG 文件夹（如 tractor_L）拖到这里\n\n"
            "（多张同目标图片导出 CP 时自动生成 GMCM 选色菜单，导出 AT 时自动合并多变体）",
            font=("Microsoft YaHei UI", 10),
            bg="#F3F7FA",
            fg="#2C3E50",
            relief="ridge",
            bd=2,
            height=4,
            cursor="hand2",
        )
        self.png_drop_zone.pack(fill=tk.X, pady=(0, 10))
        self.png_drop_zone.bind("<Button-1>", lambda _event: self.choose_png_files())

        form = ttk.Frame(parent)
        form.pack(fill=tk.X, pady=(0, 8))
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="PNG 来源：").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.png_path_var, state="readonly").grid(
            row=0, column=1, sticky=tk.EW, padx=(4, 6), pady=4
        )
        png_pick_btns = ttk.Frame(form)
        png_pick_btns.grid(row=0, column=2, pady=4)
        ttk.Button(png_pick_btns, text="选 PNG...", command=self.choose_png_files).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(png_pick_btns, text="选多图文件夹...", command=self.choose_png_folder).pack(
            side=tk.LEFT
        )

        ttk.Label(form, text="目标类型：").grid(row=1, column=0, sticky=tk.W, pady=4)
        kind_frame = ttk.Frame(form)
        kind_frame.grid(row=1, column=1, columnspan=2, sticky=tk.W, padx=(4, 0), pady=4)
        ttk.Radiobutton(
            kind_frame,
            text="建筑 / 农舍 / 拖拉机",
            value="building",
            variable=self.png_target_kind_var,
            command=self._on_png_kind_changed,
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Radiobutton(
            kind_frame,
            text=f"工艺品（16×32，共 {len(self.all_craftables)} 种原版工艺品）",
            value="craftable",
            variable=self.png_target_kind_var,
            command=self._on_png_kind_changed,
        ).pack(side=tk.LEFT)

        self.png_target_label_widget = ttk.Label(form, text="目标建筑：")
        self.png_target_label_widget.grid(row=2, column=0, sticky=tk.W, pady=4)
        self.building_combo = ttk.Combobox(
            form,
            textvariable=self.png_target_var,
            values=self.all_png_target_labels,
            state="readonly",
        )
        self.building_combo.grid(row=2, column=1, columnspan=2, sticky=tk.EW, padx=(4, 0), pady=4)

        # 工艺品模式专用：搜索过滤框 + 182 种工艺品下拉选择器
        self.craftable_picker_frame = ttk.Frame(form)
        self.craftable_picker_frame.columnconfigure(1, weight=1)
        ttk.Label(self.craftable_picker_frame, text="搜索：").grid(row=0, column=0, sticky=tk.W, padx=(0, 4))
        self.png_craftable_search_entry = ttk.Entry(
            self.craftable_picker_frame,
            textvariable=self.png_craftable_search_var,
            width=18,
        )
        self.png_craftable_search_entry.grid(row=0, column=1, sticky=tk.EW, padx=(0, 8))
        self.png_craftable_search_var.trace_add("write", lambda *_: self._filter_png_craftables())
        self.craftable_combo = ttk.Combobox(
            self.craftable_picker_frame,
            textvariable=self.png_craftable_var,
            values=self.all_craftable_labels,
            state="readonly",
            width=32,
        )
        self.craftable_combo.grid(row=0, column=2, sticky=tk.EW)
        self.craftable_picker_frame.columnconfigure(2, weight=2)

        ttk.Label(form, text="生效季节：").grid(row=3, column=0, sticky=tk.W, pady=4)
        ttk.Combobox(
            form,
            textvariable=self.png_season_var,
            values=[label for label, _ in SEASON_OPTIONS],
            state="readonly",
        ).grid(row=3, column=1, sticky=tk.EW, padx=(4, 8), pady=4)

        ttk.Label(form, text="生成格式：").grid(row=4, column=0, sticky=tk.W, pady=4)
        fmt_frame = ttk.Frame(form)
        fmt_frame.grid(row=4, column=1, columnspan=2, sticky=tk.W, padx=(4, 0), pady=4)
        ttk.Radiobutton(fmt_frame, text="生成 AT 模组", value="AT", variable=self.png_format_var).pack(
            side=tk.LEFT, padx=(0, 14)
        )
        ttk.Radiobutton(fmt_frame, text="生成 CP 模组", value="CP", variable=self.png_format_var).pack(
            side=tk.LEFT, padx=(0, 14)
        )
        ttk.Radiobutton(
            fmt_frame, text="AT 和 CP 一起生成", value="BOTH", variable=self.png_format_var
        ).pack(side=tk.LEFT)

        ttk.Label(form, text="Mod 名称：").grid(row=5, column=0, sticky=tk.W, pady=4)
        name_author_frame = ttk.Frame(form)
        name_author_frame.grid(row=5, column=1, columnspan=2, sticky=tk.EW, padx=(4, 0), pady=4)
        name_author_frame.columnconfigure(0, weight=2)
        name_author_frame.columnconfigure(2, weight=1)
        ttk.Entry(name_author_frame, textvariable=self.png_mod_name_var).grid(
            row=0, column=0, sticky=tk.EW, padx=(0, 10)
        )
        ttk.Label(name_author_frame, text="作者：").grid(row=0, column=1, sticky=tk.W)
        ttk.Entry(name_author_frame, textvariable=self.png_author_var).grid(
            row=0, column=2, sticky=tk.EW, padx=(4, 0)
        )

        ttk.Label(form, text="输出目录：").grid(row=6, column=0, sticky=tk.W, pady=4)
        ttk.Entry(form, textvariable=self.png_output_var, state="readonly").grid(
            row=6, column=1, sticky=tk.EW, padx=(4, 8), pady=4
        )
        ttk.Button(
            form,
            text="更改目录...",
            command=lambda: self._choose_output_dir(self.png_output_var),
        ).grid(row=6, column=2, pady=4)

        png_bar = ttk.Frame(parent)
        png_bar.pack(fill=tk.X, pady=(4, 8))

        self.png_gen_btn = ttk.Button(
            png_bar, text="一键生成模组", command=self.run_png_generate, state=tk.DISABLED
        )
        self.png_gen_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.png_open_btn = ttk.Button(
            png_bar,
            text="打开输出文件夹",
            command=lambda: self._open_dir(self.last_png_output, self.png_output_var.get()),
            state=tk.DISABLED,
        )
        self.png_open_btn.pack(side=tk.LEFT)

        ttk.Label(parent, text="生成结果：", font=("Microsoft YaHei UI", 10, "bold")).pack(
            anchor=tk.W, pady=(0, 4)
        )
        self.png_result_box = scrolledtext.ScrolledText(
            parent, font=("Consolas", 10), wrap=tk.WORD, height=8, state=tk.DISABLED
        )
        self.png_result_box.pack(fill=tk.BOTH, expand=True, pady=(0, 6))
        self._write_textbox(
            self.png_result_box,
            "拖入一张 PNG 图片后，选择目标建筑和导出格式（AT 或 CP），点击“一键生成模组”即可。",
        )

        ttk.Label(parent, textvariable=self.png_status_var, foreground="#4A6572").pack(anchor=tk.W)

    # =========================================================================
    # 全自动智能拖放路由：PNG -> 制包；AT 文件夹 -> AT 转 CP；CP 文件夹 -> CP 转 AT
    # =========================================================================
    def _bind_drag_and_drop(self) -> None:
        """使用成熟的 tkinterdnd2 (tkdnd) 绑定拖拽；若环境缺失则平稳降级为手动选择。"""
        if not HAS_TKDND or DND_FILES is None:
            return
        if not hasattr(self.root, "drop_target_register") or not hasattr(self.root, "dnd_bind"):
            return
        try:
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<Drop>>", self._on_tkdnd_drop)
            self._dnd_enabled = True
        except Exception as exc:
            self._dnd_enabled = False
            self._crash_handler(exc)

    def _on_tkdnd_drop(self, event) -> None:
        """接收 tkinterdnd2 <<Drop>> 事件：先解析路径，再用 root.after(0, ...) 延后回主线程处理。"""
        raw_data = getattr(event, "data", "")
        dropped_paths = parse_dnd_files(self.root, raw_data)
        if dropped_paths:
            self.root.after(0, self._safe_handle_dropped_paths, dropped_paths)

    def _safe_handle_dropped_paths(self, dropped_items: list[str]) -> None:
        try:
            self._on_files_dropped(dropped_items)
        except Exception as exc:
            self._crash_handler(exc)

    def _on_files_dropped(self, dropped_items: list) -> None:
        if not dropped_items:
            return

        paths: list[Path] = []
        for item in dropped_items:
            if isinstance(item, bytes):
                try:
                    raw_path = item.decode("utf-8")
                except UnicodeDecodeError:
                    raw_path = item.decode("gbk", errors="replace")
            else:
                raw_path = str(item)
            cleaned = raw_path.strip().strip('"')
            if cleaned:
                paths.append(Path(cleaned))
        if not paths:
            return

        # 1. 如果拖进来的是 1 张或多张 .png 文件
        png_files = [p for p in paths if p.is_file() and p.suffix.lower() == ".png"]
        if png_files:
            current_tab = self.notebook.select()
            if len(png_files) == 1 and current_tab == str(self.tab_slicer):
                self.tab_slicer.load_png(png_files[0])
            elif current_tab == str(self.tab_misc):
                self.tab_misc.load_dropped_pngs(png_files)
            else:
                self.notebook.select(self.tab_png)
                self._set_selected_pngs(png_files)
            return

        path = paths[0]
        # 如果拖了文件夹里的 manifest.json / content.json，自动定位到父文件夹
        if path.is_file() and path.name.lower() in {"manifest.json", "content.json"}:
            path = path.parent

        # 2. 拖进来的是文件夹 -> 自动分辨是 AT Mod、CP Mod 还是散装 PNG 多图文件夹（如 tractor_L）！
        if path.is_dir():
            pack_type = detect_mod_pack_type(path)
            if pack_type == "AT":
                self.notebook.select(self.tab_at2cp)
                self._set_selected_at(path)
                return
            if pack_type == "CP":
                self.notebook.select(self.tab_cp2at)
                self._set_selected_cp(path)
                return
            # 没有 manifest.json，但里面直接放着多张 .png -> 自动进「PNG 一键制包」做 GMCM 多配色包！
            folder_pngs = sorted(path.glob("*.png"))
            if folder_pngs:
                if self.notebook.select() == str(self.tab_misc):
                    self.tab_misc.load_dropped_pngs(folder_pngs, suggested_mod_name=path.name)
                else:
                    self.notebook.select(self.tab_png)
                    self._set_selected_pngs(folder_pngs, suggested_mod_name=path.name)
                return
            self.notebook.select(self.tab_cp2at)
            self._set_selected_cp(path)
            return

        messagebox.showinfo("提示", f"暂不支持直接拖入文件：{path.name}\n请拖入 CP/AT 文件夹，或 .png 图片。")

    # =========================================================================
    # 通用工具函数
    # =========================================================================
    @staticmethod
    def _write_textbox(box: scrolledtext.ScrolledText, text: str) -> None:
        box.config(state=tk.NORMAL)
        box.delete("1.0", tk.END)
        box.insert(tk.END, text)
        box.config(state=tk.DISABLED)

    @staticmethod
    def _choose_output_dir(target_var: tk.StringVar) -> None:
        folder = filedialog.askdirectory(title="请选择输出目录", initialdir=target_var.get())
        if folder:
            target_var.set(str(Path(folder)))

    @staticmethod
    def _open_dir(primary_dir: Path | None, fallback_dir: str) -> None:
        target = primary_dir or Path(fallback_dir)
        if target.exists():
            os.startfile(target)

    # =========================================================================
    # 标签页 1 逻辑：CP 转 AT
    # =========================================================================
    def choose_cp_folder(self) -> None:
        initial = str(PROJECT_ROOT / "samples") if (PROJECT_ROOT / "samples").is_dir() else str(PROJECT_ROOT)
        folder = filedialog.askdirectory(title="请选择一个 [CP] Mod 文件夹", initialdir=initial)
        if folder:
            self._set_selected_cp(Path(folder))

    def _set_selected_cp(self, path: Path) -> None:
        self.selected_cp_path = path
        self.selected_cp_var.set(str(path))

        if (path / "manifest.json").is_file() and (path / "content.json").is_file():
            self.cp_drop_zone.config(
                text=f"已识别 CP Mod：{path.name}\n\n点击下方“开始转换（CP → AT）”即可生成",
                bg="#EAF7EE",
            )
            self.cp_convert_btn.config(state=tk.NORMAL)
            self.cp2at_status_var.set(f"就绪：{path.name}")
        else:
            self.cp_drop_zone.config(
                text=f"已选择：{path.name}\n（警告：缺少 manifest.json 或 content.json）",
                bg="#FFF8E6",
            )
            self.cp_convert_btn.config(state=tk.DISABLED)
            self.cp2at_status_var.set("提醒：该文件夹不是完整的 CP Mod。")

    def clear_cp_report(self) -> None:
        self._write_textbox(self.cp_report_box, "")
        self.cp2at_status_var.set("报告已清空。")

    def run_cp_to_at(self) -> None:
        if not self.selected_cp_path:
            return

        output_root = Path(self.cp2at_output_var.get())
        self.cp2at_status_var.set("正在转换中（CP → AT），请稍候...")
        self.root.update_idletasks()

        try:
            report = convert_cp_to_at(
                mod_dir=self.selected_cp_path,
                vanilla_dir=DEFAULT_VANILLA_DIR,
                output_root=output_root,
                at_min_version=DEFAULT_AT_MIN_VERSION,
            )
        except Exception as exc:
            error_msg = f"转换失败：{exc}"
            self._write_textbox(self.cp_report_box, error_msg)
            self.cp2at_status_var.set("转换出错，请查看上方提示。")
            messagebox.showerror("转换失败", error_msg)
            return

        self._write_textbox(self.cp_report_box, format_report_text(report))

        if report.output_dir:
            self.last_cp2at_output = report.output_dir
            self.cp_open_btn.config(state=tk.NORMAL)
            self.cp2at_status_var.set(
                f"转换完成！成功 {len(report.converted)} 项，跳过 {len(report.skipped)} 项。"
            )
            messagebox.showinfo(
                "CP → AT 转换完成",
                f"成功转换 {len(report.converted)} 项，跳过 {len(report.skipped)} 项！\n\n"
                f"输出目录：\n{report.output_dir}",
            )
        else:
            self.last_cp2at_output = None
            self.cp_open_btn.config(state=tk.DISABLED)
            self.cp2at_status_var.set("转换结束：没有可转换的素材，详情请看上方报告。")
            messagebox.showwarning("没有可转换项", "该 CP Mod 中没有可转换的素材，详见转换报告。")

    # =========================================================================
    # 标签页 2 逻辑：AT 转 CP
    # =========================================================================
    def choose_at_folder(self) -> None:
        initial = str(DEFAULT_OUTPUT_DIR) if DEFAULT_OUTPUT_DIR.is_dir() else str(PROJECT_ROOT)
        folder = filedialog.askdirectory(title="请选择一个 [AT] Mod 文件夹", initialdir=initial)
        if folder:
            self._set_selected_at(Path(folder))

    def _set_selected_at(self, path: Path) -> None:
        self.selected_at_path = path
        self.selected_at_var.set(str(path))

        has_manifest = (path / "manifest.json").is_file()
        has_textures = (path / "Textures").is_dir()
        if has_manifest and has_textures and detect_mod_pack_type(path) == "AT":
            self.at_drop_zone.config(
                text=f"已识别 AT Mod：{path.name}\n\n点击下方“开始转换（AT → CP）”即可生成",
                bg="#EAF7EE",
            )
            self.at_convert_btn.config(state=tk.NORMAL)
            self.at2cp_status_var.set(f"就绪：{path.name}")
        else:
            self.at_drop_zone.config(
                text=f"已选择：{path.name}\n（警告：不是有效的 AT 内容包，或缺少 Textures 文件夹）",
                bg="#FFF8E6",
            )
            self.at_convert_btn.config(state=tk.DISABLED)
            self.at2cp_status_var.set("提醒：该文件夹不是有效的 AT Mod。")

    def clear_at_report(self) -> None:
        self._write_textbox(self.at_report_box, "")
        self.at2cp_status_var.set("报告已清空。")

    def run_at_to_cp(self) -> None:
        if not self.selected_at_path:
            return

        output_root = Path(self.at2cp_output_var.get())
        # 界面上是 1 开始计数，底层索引从 0 开始
        try:
            var_idx = max(0, int(self.at_variation_var.get()) - 1)
        except Exception:
            var_idx = 0

        self.at2cp_status_var.set("正在转换中（AT → CP），请稍候...")
        self.root.update_idletasks()

        try:
            report = convert_at_to_cp(
                mod_dir=self.selected_at_path,
                vanilla_dir=DEFAULT_VANILLA_DIR,
                output_root=output_root,
                variation_index=var_idx,
                use_gmcm_for_variants=self.at_use_gmcm_var.get(),
            )
        except Exception as exc:
            error_msg = f"转换失败：{exc}"
            self._write_textbox(self.at_report_box, error_msg)
            self.at2cp_status_var.set("转换出错，请查看上方提示。")
            messagebox.showerror("转换失败", error_msg)
            return

        self._write_textbox(self.at_report_box, format_report_text(report))

        if report.output_dir:
            self.last_at2cp_output = report.output_dir
            self.at_open_btn.config(state=tk.NORMAL)
            self.at2cp_status_var.set(
                f"转换完成！成功 {len(report.converted)} 项，跳过 {len(report.skipped)} 项。"
            )
            messagebox.showinfo(
                "AT → CP 转换完成",
                f"成功转换 {len(report.converted)} 项，跳过 {len(report.skipped)} 项！\n\n"
                f"输出目录：\n{report.output_dir}",
            )
        else:
            self.last_at2cp_output = None
            self.at_open_btn.config(state=tk.DISABLED)
            self.at2cp_status_var.set("转换结束：没有可转换的素材，详情请看上方报告。")
            messagebox.showwarning("没有可转换项", "该 AT Mod 中没有可转换的素材，详见转换报告。")

    # =========================================================================
    # 标签页 3 逻辑：PNG 一键制包（支持单张 PNG、多张 PNG、或散装 PNG 文件夹）
    # =========================================================================
    def choose_png_files(self) -> None:
        initial = str(PROJECT_ROOT / "samples") if (PROJECT_ROOT / "samples").is_dir() else str(PROJECT_ROOT)
        file_paths = filedialog.askopenfilenames(
            title="请选择 1 张或多张 PNG 图片（可按 Ctrl 多选）",
            initialdir=initial,
            filetypes=[("PNG 图片", "*.png"), ("所有文件", "*.*")],
        )
        if file_paths:
            self._set_selected_pngs([Path(p) for p in file_paths])

    def choose_png_folder(self) -> None:
        initial = str(PROJECT_ROOT / "samples") if (PROJECT_ROOT / "samples").is_dir() else str(PROJECT_ROOT)
        folder = filedialog.askdirectory(title="请选择包含多张配色 PNG 的文件夹（如 tractor_L）", initialdir=initial)
        if not folder:
            return
        folder_path = Path(folder)
        pngs = sorted(folder_path.glob("*.png"))
        if not pngs:
            messagebox.showwarning("没有找到 PNG", f"文件夹 {folder_path.name} 里没有找到 .png 图片！")
            return
        self._set_selected_pngs(pngs, suggested_mod_name=folder_path.name)

    def _on_png_kind_changed(self) -> None:
        """在“建筑/农舍/拖拉机”与“工艺品（16×32）”目标类型之间切换界面控件。"""
        if self.png_target_kind_var.get() == "craftable":
            self.png_target_label_widget.config(text="目标工艺品：")
            self.building_combo.grid_remove()
            self.craftable_picker_frame.grid(row=2, column=1, columnspan=2, sticky=tk.EW, padx=(4, 0), pady=4)
            self._filter_png_craftables()
            if self.selected_png_paths:
                self._refresh_png_craftable_hint()
        else:
            self.png_target_label_widget.config(text="目标建筑：")
            self.craftable_picker_frame.grid_remove()
            self.building_combo.grid(row=2, column=1, columnspan=2, sticky=tk.EW, padx=(4, 0), pady=4)

    def _filter_png_craftables(self) -> None:
        """
        按中文名 / 英文名 / 物品 ID 实时过滤工艺品下拉列表；
        严格保留当前已选中的工艺品，绝不因搜索关键词不匹配而自动改写或重置为列表第一项。
        """
        query = self.png_craftable_search_var.get()
        matched = [c.selector_label for c in self.all_craftables if c.matches_query(query)]
        cur = self.png_craftable_var.get()
        if cur and cur not in matched:
            values = [cur] + matched
        else:
            values = matched if matched else ([cur] if cur else [])
        self.craftable_combo["values"] = values
        if cur:
            self.png_craftable_var.set(cur)
        elif values:
            self.png_craftable_var.set(values[0])

    def _refresh_png_craftable_hint(self) -> None:
        """工艺品模式下检查已选 PNG 是否超出 16×32，给出明确对齐或超限提示。"""
        if not self.selected_png_paths or not self.selected_png_size:
            return
        w, h = self.selected_png_size
        dummy_craftable = self.craftable_by_label.get(self.png_craftable_var.get()) or (
            self.all_craftables[0] if self.all_craftables else None
        )
        oversized = (
            inspect_craftable_images(
                [CraftablePackItem(dummy_craftable, p, p.name) for p in self.selected_png_paths]
            )
            if dummy_craftable
            else []
        )
        if oversized:
            over_desc = "、".join(f"{n}({ow}×{oh})" for n, ow, oh in oversized[:3])
            hint = f"⚠ 尺寸超限（超过 16×32）：{over_desc}，请先裁剪或改用「大图自动切块」"
            self.png_drop_zone.config(
                text=f"已载入 {len(self.selected_png_paths)} 张图片（首图 {w}×{h}）\n\n{hint}",
                bg="#FDECEC",
            )
            self.png_status_var.set(hint)
        else:
            align_note = (
                "尺寸正好 16×32"
                if (w == 16 and h == 32)
                else "小于 16×32 的图将自动水平居中、底部踩地对齐到 16×32"
            )
            multi_note = (
                f" | 共 {len(self.selected_png_paths)} 款（AT 合并变体 / CP 生成 GMCM 菜单）"
                if len(self.selected_png_paths) > 1
                else ""
            )
            hint = f"工艺品模式：{align_note}{multi_note}"
            self.png_drop_zone.config(
                text=f"已载入 {len(self.selected_png_paths)} 张图片（首图 {w}×{h}）\n\n{hint}",
                bg="#EAF7EE",
            )
            self.png_status_var.set(hint)

    def _set_selected_pngs(self, paths: list[Path], suggested_mod_name: str | None = None) -> None:
        valid_pngs = [p for p in paths if p.is_file() and p.suffix.lower() == ".png"]
        if not valid_pngs:
            self.png_status_var.set("提示：请选择有效的 .png 图片文件！")
            return

        first_png = valid_pngs[0]
        try:
            with Image.open(first_png) as img:
                w, h = img.size
        except Exception as exc:
            messagebox.showerror("图片读取失败", f"无法打开 PNG 图片：{exc}")
            return

        self.selected_png_paths = valid_pngs
        self.selected_png_size = (w, h)

        if len(valid_pngs) == 1:
            self.png_path_var.set(str(first_png))
            self.png_mod_name_var.set(suggested_mod_name or first_png.stem)
            self.png_season_var.set(guess_season_label_from_filename(first_png.name))
        else:
            self.png_path_var.set(f"已选 {len(valid_pngs)} 张 PNG（{first_png.parent.name}）")
            self.png_mod_name_var.set(suggested_mod_name or first_png.parent.name)
            self.png_season_var.set("全季节（四季通用）")

        lower_stem = (suggested_mod_name or first_png.stem).lower()
        exact_size_matches: list[BuildingOption] = []
        other_buildings: list[BuildingOption] = []
        name_matched: BuildingOption | None = None

        for b in self.all_buildings:
            if b.item_name.lower() in lower_stem:
                name_matched = b
            if b.width == w and b.height == h:
                exact_size_matches.append(b)
            else:
                other_buildings.append(b)

        ordered_labels = [b.display_label for b in (exact_size_matches + other_buildings)]

        # 0. 若已在工艺品模式，或所有载入图片尺寸均 <= 16×32，自动切到工艺品（16×32）模式并尝试按名匹配
        if self.png_target_kind_var.get() == "craftable" or (w <= 16 and h <= 32):
            self.png_target_kind_var.set("craftable")
            self._on_png_kind_changed()
            for c in self.all_craftables:
                if c.item_name.lower() in lower_stem or (c.zh_name and c.zh_name in lower_stem):
                    self.png_craftable_search_var.set("")
                    self.png_craftable_var.set(c.selector_label)
                    break
            self._refresh_png_craftable_hint()
            self.png_gen_btn.config(state=tk.NORMAL)
            return

        # 1. 优先检测是否命中 Tractor Mod 等第三方预设（如 224x128 魔法扫帚！）
        matched_extra_label: str | None = None
        for extra_label, (_t, ew, eh, _act) in EXTRA_CP_TARGETS.items():
            if (w == ew and h == eh) or ("tractor" in lower_stem and ew == 224):
                matched_extra_label = extra_label
                break

        if matched_extra_label:
            self.building_combo["values"] = (
                [matched_extra_label]
                + [k for k in EXTRA_CP_TARGETS if k != matched_extra_label]
                + ordered_labels
                + [COMPOSITE_HOUSES_LABEL]
            )
            self.png_target_var.set(matched_extra_label)
            self.png_format_var.set("CP")
            count_note = (
                f"共 {len(valid_pngs)} 款配色，将自动生成 GMCM 游戏内选款菜单！"
                if len(valid_pngs) > 1
                else "已自动匹配目标"
            )
            match_hint = f"已识别为 {matched_extra_label}（{count_note}）"
            self.png_drop_zone.config(
                text=f"已载入 {len(valid_pngs)} 张 PNG（尺寸 {w}x{h}）\n\n{match_hint}",
                bg="#EAF7EE",
            )
            self.png_gen_btn.config(state=tk.NORMAL)
            self.png_status_var.set(match_hint)
            return

        # 2. 检测是不是单张 272x432 的经典 houses.png 复合大图
        is_houses_composite = len(valid_pngs) == 1 and (
            (w == 272 and h == 432) or (w >= 160 and h == 432 and "house" in lower_stem)
        )
        if is_houses_composite:
            self.building_combo["values"] = (
                [COMPOSITE_HOUSES_LABEL] + list(EXTRA_CP_TARGETS.keys()) + ordered_labels
            )
            self.png_target_var.set(COMPOSITE_HOUSES_LABEL)
            has_gh = False
            if w >= 272:
                with Image.open(first_png) as probe_img:
                    has_gh = probe_img.convert("RGBA").crop((160, 0, 272, 320)).getbbox() is not None
            if has_gh:
                match_hint = "检测到 272x432 复合大图（含 3 级农舍 + 2 状态温室），将一键自动拆分！"
            else:
                match_hint = "检测到农舍复合大图（含 3 级农舍），将一键自动拆分为 Farmhouse_0~3！"
            self.png_drop_zone.config(
                text=f"已载入复合大图：{first_png.name}（尺寸 {w}x{h}）\n\n{match_hint}",
                bg="#EAF7EE",
            )
            self.png_gen_btn.config(state=tk.NORMAL)
            self.png_status_var.set(match_hint)
            return

        # 3. 普通原版建筑匹配（单张或多张配色）
        self.building_combo["values"] = (
            ordered_labels + list(EXTRA_CP_TARGETS.keys()) + [COMPOSITE_HOUSES_LABEL]
        )

        if name_matched:
            best = name_matched
            match_hint = f"已根据名称自动匹配：{best.item_name}"
        elif exact_size_matches:
            best = exact_size_matches[0]
            match_hint = f"找到 {len(exact_size_matches)} 个同尺寸（{w}x{h}）建筑，已默认选中：{best.item_name}"
        else:
            best = (exact_size_matches + other_buildings)[0]
            match_hint = f"图片尺寸为 {w}x{h}（未找到完全同尺寸建筑，请手动确认目标）"

        if len(valid_pngs) > 1:
            match_hint += f" | 共 {len(valid_pngs)} 张可选图（CP 生成 GMCM 菜单 / AT 合并多变体）"

        self.png_target_var.set(best.display_label)
        self.png_drop_zone.config(
            text=f"已载入 {len(valid_pngs)} 张图片（尺寸 {w}x{h}）\n\n{match_hint}",
            bg="#EAF7EE" if (name_matched or exact_size_matches) else "#FFF8E6",
        )
        self.png_gen_btn.config(state=tk.NORMAL)
        self.png_status_var.set(match_hint)

    def run_png_generate(self) -> None:
        if not self.selected_png_paths or not self.selected_png_size:
            return

        selected_label = self.png_target_var.get()
        mod_name = self.png_mod_name_var.get().strip() or self.selected_png_paths[0].stem
        author = self.png_author_var.get().strip() or "Player"
        output_root = Path(self.png_output_var.get())
        fmt = self.png_format_var.get()

        season_map = dict(SEASON_OPTIONS)
        seasons = season_map.get(self.png_season_var.get(), [])

        # 分支 0：工艺品（16×32）制包模式（支持单图、多图及散装配色文件夹）
        if self.png_target_kind_var.get() == "craftable":
            craftable = self.craftable_by_label.get(self.png_craftable_var.get())
            if not craftable:
                messagebox.showwarning("未选择工艺品", "请先搜索并选择一个 1.6 原版工艺品！")
                return

            pack_items = [
                CraftablePackItem(craftable=craftable, source_image=p, style_name=p.stem)
                for p in self.selected_png_paths
            ]
            oversized = inspect_craftable_images(pack_items)
            if oversized:
                over_lines = "\n".join(f"  - {n}：{ow}×{oh}" for n, ow, oh in oversized)
                messagebox.showerror(
                    "图片尺寸超出 16×32",
                    f"以下图片宽或高超出标准工艺品尺寸 16×32，为避免静默裁剪毁图已中止生成：\n\n{over_lines}\n\n"
                    "请先裁剪单图，或拖入「大图自动切块（工艺品模式）」切分后再导出。",
                )
                return

            try:
                res = build_craftable_packs(
                    items=pack_items,
                    mod_name=mod_name,
                    author=author,
                    seasons=seasons,
                    fmt=fmt,
                    output_root=output_root,
                    allow_oversized=False,
                )
            except Exception as exc:
                error_msg = f"工艺品制包失败：{exc}"
                self._write_textbox(self.png_result_box, error_msg)
                self.png_status_var.set("生成失败，请查看上方提示。")
                messagebox.showerror("生成失败", error_msg)
                return

            created_dirs = [d for d in (res.at_dir, res.cp_dir) if d is not None]
            logs = [
                f"目标工艺品：{craftable.display_name}（ID:{craftable.item_id} | 格 #{craftable.sprite_index} | 16×32）",
                f"包含图片：{len(pack_items)} 张（生效季节：{'、'.join(seasons) if seasons else '全季节'}）",
                "",
            ]
            if res.at_dir:
                logs.append(f"[AT 已生成] {res.at_dir}（Variations: {len(pack_items)}）")
            if res.cp_dir:
                gmcm_note = "已生成 GMCM 选款菜单" if len(pack_items) > 1 else "EditImage 局部补丁"
                logs.append(f"[CP 已生成] {res.cp_dir}（{gmcm_note}，不覆盖整张 TileSheets/Craftables）")
            if res.craftable_warnings:
                logs.append("")
                logs.extend(res.craftable_warnings)

            self.last_png_output = created_dirs[0]
            self.png_open_btn.config(state=tk.NORMAL)
            self._write_textbox(self.png_result_box, "\n".join(logs))
            self.png_status_var.set(f"工艺品一键制包成功！共生成 {len(created_dirs)} 个模组文件夹。")
            messagebox.showinfo("生成成功", "\n".join(f"已生成：{d}" for d in created_dirs))
            return

        # 分支 1：复合大图模式（272x432 自动拆出 Farmhouse_0~3 + Greenhouse）
        if selected_label == COMPOSITE_HOUSES_LABEL:
            self._generate_from_composite_houses(
                png_path=self.selected_png_paths[0],
                mod_name=mod_name,
                author=author,
                seasons=seasons,
                fmt=fmt,
                output_root=output_root,
            )
            return

        # 分支 2：第三方 Mod 预设目标（如 Tractor Mod 拖拉机本体/车库 -> 生成 CP + GMCM）
        if selected_label in EXTRA_CP_TARGETS:
            cp_target, ew, eh, action = EXTRA_CP_TARGETS[selected_label]
            try:
                if len(self.selected_png_paths) > 1:
                    cp_dir = write_cp_gmcm_multistyle_pack(
                        mod_name=mod_name,
                        target=cp_target,
                        style_images=[(p.stem, p) for p in self.selected_png_paths],
                        output_root=output_root,
                        author=author,
                        option_key="Style",
                        seasons=seasons,
                        action=action,
                    )
                else:
                    p0 = self.selected_png_paths[0]
                    cp_dir = write_cp_pack(
                        mod_name=mod_name,
                        entries=[
                            CPImageEntry(
                                target=cp_target,
                                source_image=p0,
                                asset_filename=p0.name,
                                seasons=seasons,
                                action=action,
                            )
                        ],
                        output_root=output_root,
                        author=author,
                    )
            except Exception as exc:
                messagebox.showerror("生成失败", f"生成失败：{exc}")
                return

            logs = [
                f"目标：{selected_label} -> {cp_target}",
                f"包含图片：{len(self.selected_png_paths)} 张（标准尺寸 {ew}x{eh}）",
                f"GMCM 菜单：{'已自动生成（可在游戏内自由切换 ' + str(len(self.selected_png_paths)) + ' 款配色）' if len(self.selected_png_paths) > 1 else '单图无需选款菜单'}",
                f"[CP 已生成] {cp_dir}",
            ]
            self.last_png_output = cp_dir
            self.png_open_btn.config(state=tk.NORMAL)
            self._write_textbox(self.png_result_box, "\n".join(logs))
            self.png_status_var.set("一键生成成功（已适配 GMCM 游戏内切款）！")
            messagebox.showinfo("生成成功", f"已生成 CP 模组：\n{cp_dir}")
            return

        # 分支 3：普通原版建筑模式（支持单张，也支持多张配色合并 AT 变体 / 生成 CP GMCM 菜单！）
        building = self.building_by_label.get(selected_label)
        if not building:
            messagebox.showwarning("未选择建筑", "请先选择一个目标建筑！")
            return

        created_dirs: list[Path] = []
        logs: list[str] = [
            f"源图片：共 {len(self.selected_png_paths)} 张（首图尺寸 {self.selected_png_size[0]}x{self.selected_png_size[1]}）",
            f"目标建筑：{building.item_name}（原版尺寸 {building.width}x{building.height}）",
            f"生效季节：{'、'.join(seasons) if seasons else '全季节'}",
            "",
        ]

        if self.selected_png_size != (building.width, building.height):
            logs.append(
                f"※ 提醒：你的 PNG 尺寸（{self.selected_png_size[0]}x{self.selected_png_size[1]}）"
                f"与原版尺寸（{building.width}x{building.height}）不同，进游戏时请检查对齐效果。\n"
            )

        try:
            if fmt in {"AT", "BOTH"}:
                safe_author = "".join(ch for ch in author if ch.isalnum()) or "Player"
                safe_mod = "".join(ch for ch in mod_name if ch.isalnum()) or "CustomMod"
                fake_manifest = ModManifest(
                    name=mod_name,
                    author=author,
                    version="1.0.0",
                    description=f"Custom {building.item_name} texture.",
                    unique_id=f"{safe_author}.{safe_mod}",
                    content_pack_for="Pathoschild.ContentPatcher",
                )
                entry = ATTextureEntry(
                    at_type="Building",
                    item_name=building.item_name,
                    texture_width=building.width,
                    texture_height=building.height,
                    seasons=seasons,
                    source_images=list(self.selected_png_paths),
                    has_paint_mask=building.has_paint_mask,
                )
                at_dir = write_at_pack(
                    cp_manifest=fake_manifest,
                    source_folder_name=mod_name,
                    entries=[entry],
                    output_root=output_root,
                    at_min_version=DEFAULT_AT_MIN_VERSION,
                )
                created_dirs.append(at_dir)
                logs.append(f"[AT 已生成] {at_dir}（共 {len(self.selected_png_paths)} 款变体）")

            if fmt in {"CP", "BOTH"}:
                if len(self.selected_png_paths) > 1:
                    cp_dir = write_cp_gmcm_multistyle_pack(
                        mod_name=mod_name,
                        target=building.cp_target,
                        style_images=[(p.stem, p) for p in self.selected_png_paths],
                        output_root=output_root,
                        author=author,
                        option_key="Style",
                        seasons=seasons,
                        to_area=building.to_area,
                    )
                    created_dirs.append(cp_dir)
                    logs.append(f"[CP 已生成] {cp_dir}（已自动生成 GMCM {len(self.selected_png_paths)} 款选色菜单）")
                else:
                    p0 = self.selected_png_paths[0]
                    cp_entry = CPImageEntry(
                        target=building.cp_target,
                        source_image=p0,
                        asset_filename=p0.name,
                        seasons=seasons,
                        to_area=building.to_area,
                    )
                    cp_dir = write_cp_pack(
                        mod_name=mod_name,
                        entries=[cp_entry],
                        output_root=output_root,
                        author=author,
                        description=f"Custom {building.item_name} texture.",
                    )
                    created_dirs.append(cp_dir)
                    logs.append(f"[CP 已生成] {cp_dir}")

        except Exception as exc:
            error_msg = f"生成失败：{exc}"
            self._write_textbox(self.png_result_box, error_msg)
            self.png_status_var.set("生成失败，请查看上方提示。")
            messagebox.showerror("生成失败", error_msg)
            return

        self.last_png_output = created_dirs[0]
        self.png_open_btn.config(state=tk.NORMAL)
        self._write_textbox(self.png_result_box, "\n".join(logs))
        self.png_status_var.set(f"一键生成成功！共生成 {len(created_dirs)} 个模组文件夹。")
        messagebox.showinfo("生成成功", "\n".join(f"已生成：{d}" for d in created_dirs))

    def _generate_from_composite_houses(
        self,
        png_path: Path,
        mod_name: str,
        author: str,
        seasons: list[str],
        fmt: str,
        output_root: Path,
    ) -> None:
        """专门处理 272x432 复合大图：一键拆分出农舍 0~3 级 + 温室（带 1.6 原版阴影）。"""
        try:
            farmhouse_slices, greenhouse_img = split_houses_composite(
                houses_image=png_path,
                vanilla_dir=DEFAULT_VANILLA_DIR,
            )
        except Exception as exc:
            error_msg = f"复合大图拆分失败：{exc}"
            self._write_textbox(self.png_result_box, error_msg)
            self.png_status_var.set("拆分失败，请检查图片尺寸。")
            messagebox.showerror("拆分失败", error_msg)
            return

        created_dirs: list[Path] = []
        included_names = [name for name, _ in farmhouse_slices]
        if greenhouse_img is not None:
            included_names.append("Greenhouse (已自动合并 1.6 原版阴影)")

        logs: list[str] = [
            f"源复合大图：{png_path.name}",
            f"自动拆分出：{', '.join(included_names)}",
            f"生效季节：{'、'.join(seasons) if seasons else '全季节'}",
            "",
        ]

        try:
            # 1. 生成 AT 模组（4 个农舍目录 + 可选 1 个温室目录）
            if fmt in {"AT", "BOTH"}:
                safe_author = "".join(ch for ch in author if ch.isalnum()) or "Player"
                safe_mod = "".join(ch for ch in mod_name if ch.isalnum()) or "CustomHouses"
                fake_manifest = ModManifest(
                    name=mod_name,
                    author=author,
                    version="1.0.0",
                    description="Custom Farmhouse & Greenhouse textures (auto-split).",
                    unique_id=f"{safe_author}.{safe_mod}",
                    content_pack_for="Pathoschild.ContentPatcher",
                )
                at_entries: list[ATTextureEntry] = []
                for item_name, slice_img in farmhouse_slices:
                    at_entries.append(
                        ATTextureEntry(
                            at_type="Building",
                            item_name=item_name,
                            texture_width=160,
                            texture_height=144,
                            seasons=seasons,
                            source_images=[slice_img],
                            has_paint_mask=True,
                        )
                    )
                if greenhouse_img is not None:
                    at_entries.append(
                        ATTextureEntry(
                            at_type="Building",
                            item_name="Greenhouse",
                            texture_width=240,
                            texture_height=320,
                            seasons=seasons,
                            source_images=[greenhouse_img],
                            has_paint_mask=False,
                        )
                    )
                at_dir = write_at_pack(
                    cp_manifest=fake_manifest,
                    source_folder_name=mod_name,
                    entries=at_entries,
                    output_root=output_root,
                    at_min_version=DEFAULT_AT_MIN_VERSION,
                )
                created_dirs.append(at_dir)
                logs.append(f"[AT 已生成] {at_dir}（共 {len(at_entries)} 个建筑贴图目录）")

            # 2. 生成 1.6 规范 CP 模组（自动把农舍给 Buildings/houses，把温室拆给 Buildings/Greenhouse）
            if fmt in {"CP", "BOTH"}:
                cp_entries: list[CPImageEntry] = [
                    CPImageEntry(
                        target="Buildings/houses",
                        source_image=png_path,
                        asset_filename="houses.png",
                        seasons=seasons,
                    )
                ]
                if greenhouse_img is not None:
                    cp_entries.append(
                        CPImageEntry(
                            target="Buildings/Greenhouse",
                            source_image=greenhouse_img,
                            asset_filename="Greenhouse.png",
                            seasons=seasons,
                        )
                    )
                cp_dir = write_cp_pack(
                    mod_name=mod_name,
                    entries=cp_entries,
                    output_root=output_root,
                    author=author,
                    description="Custom Farmhouse & Greenhouse textures (1.6 compatible).",
                )
                created_dirs.append(cp_dir)
                logs.append(f"[CP 已生成] {cp_dir}（已自动拆分为 1.6 农舍 + 温室规则）")

        except Exception as exc:
            error_msg = f"生成失败：{exc}"
            self._write_textbox(self.png_result_box, error_msg)
            self.png_status_var.set("生成失败，请查看上方提示。")
            messagebox.showerror("生成失败", error_msg)
            return

        self.last_png_output = created_dirs[0]
        self.png_open_btn.config(state=tk.NORMAL)
        self._write_textbox(self.png_result_box, "\n".join(logs))
        self.png_status_var.set(f"复合大图一键拆分生成成功！共生成 {len(created_dirs)} 个模组。")
        messagebox.showinfo("生成成功", "\n".join(f"已生成：{d}" for d in created_dirs))


def create_main_root() -> tk.Tk:
    """优先创建支持原生 tkdnd 拖拽的 TkinterDnD.Tk()；缺失时平稳降级为标准 tk.Tk()。"""
    if HAS_TKDND and TkinterDnD is not None:
        return TkinterDnD.Tk()
    return tk.Tk()


def main() -> None:
    enable_faulthandler(CRASH_LOG_PATH)
    root = create_main_root()
    CPToATApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
