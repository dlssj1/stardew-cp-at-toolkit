"""
模块 H.5：第 5 标签页子页 2 —— 【大图切块 / 原版整图批量转 CP】可视化工作台

功能亮点：
1. 三种模式无缝切换 + 智能双向自动识别：
   - 拖入真正的原版整图（命中标准宽度且文件名含关键字或与原版非空格吻合度达标）自动切入/切回「原版整图自动认格」；
   - 拖入韩网/非标拼图（哪怕刚好 128/256/384 宽但几乎与原版不吻合）自动切到「自动找缝隙切块」并说明原因；
   - 支持手动切换「按网格切分」（自定义 行×列）；
2. 轻量分页预览（默认每页 30 项，避免几百格整图撑爆 Windows 画布或卡顿）：
   - 提供「上一页 / 第 X/Y 页 / 下一页」切换，全选/全不选与最终导出均作用于全部项；
   - 每张卡片展示 NEAREST 清晰缩略图、勾选框、尺寸、合格/红字超限状态（超限默认取消勾选）；
   - 每张卡片带「✂ 拆分此块」与超限专属「✂ 裁至标准格」，操作后完整保留全部页所有卡片状态；
   - 顶部全局搜索过滤框（中英/ID 实时过滤下拉，严格保留每张卡片已选目标绝不冲掉）；
3. 批量安全导出 CP（严格 Action="EditImage" + 精确 ToArea，同目标多块自动生成带 Vanilla 首项的 GMCM）。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from src.misc_catalog import (
    MiscTargetInfo,
    MiscVanillaCatalog,
    filter_target_labels,
)
from src.misc_cp_packager import is_left_aligned_target
from src.misc_slicer import (
    SAFE_MISC_CATEGORY_IDS,
    SHEET_SPEC_BY_LABEL,
    SHEET_SPEC_BY_TARGET,
    STANDARD_MISC_SHEETS,
    DetectedMiscSlice,
    MiscBatchItem,
    build_misc_batch_cp_pack,
    crop_slice_to_target,
    detect_changed_sheet_cells,
    detect_recommended_slicer_mode,
    slice_misc_collage_auto,
    slice_misc_collage_grid,
)

SLICER_MISC_SEASON_OPTIONS: list[tuple[str, list[str]]] = [
    ("全季节（四季通用）", []),
    ("Spring（春季）", ["Spring"]),
    ("Summer（夏季）", ["Summer"]),
    ("Fall（秋季）", ["Fall"]),
    ("Winter（冬季）", ["Winter"]),
]

OTHER_CELL_CAT_LABEL = "其他物品格（原版图集）"

SAFE_CAT_SHORT_LABELS: dict[str, str] = {
    "crop_seed": "作物 / 种子 (16×16)",
    "crop_growth": "农田生长 (128×32)",
    "fish": "鱼类 (16×16)",
    "artisan": "工匠产品 (16×16)",
    "weapon": "武器 (16×16)",
}

DEFAULT_PAGE_SIZE = 30


def _guess_season_label(filename: str) -> str:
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


def _make_pixel_thumbnail(img: Image.Image, max_w: int = 72, max_h: int = 56) -> Image.Image:
    """使用 NEAREST 最近邻缩放生成清晰的像素画预览图（小图适度放大，大图等比缩小）。"""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    if w <= 0 or h <= 0:
        return Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    if w <= 24 and h <= 24:
        scale = min(max_w // w, max_h // h, 3)
        scale = max(1, scale)
        return rgba.resize((w * scale, h * scale), Image.Resampling.NEAREST)
    if w <= max_w and h <= max_h:
        return rgba
    ratio = min(max_w / w, max_h / h)
    nw = max(1, int(round(w * ratio)))
    nh = max(1, int(round(h * ratio)))
    return rgba.resize((nw, nh), Image.Resampling.NEAREST)


@dataclass
class MiscSliceCardModel:
    """全量切块数据模型（跨页持久保存勾选状态、分类选择、目标选择，不因翻页丢失）。"""

    slice_item: DetectedMiscSlice
    enabled: bool
    cat_label: str
    target_label: str
    other_target: MiscTargetInfo | None = None


@dataclass
class MiscSliceRowState:
    """当前页正在展示的单张卡片控件引用（最多 page_size 张）。"""

    global_index: int
    slice_item: DetectedMiscSlice
    enabled_var: tk.BooleanVar
    cat_label_var: tk.StringVar
    target_label_var: tk.StringVar
    other_target: MiscTargetInfo | None = None
    target_combo: ttk.Combobox | None = None


class MiscSlicerTab(ttk.Frame):
    """第 5 标签页的子页 2：杂项大图切块 / 原版整图自动认格批量转 CP。"""

    def __init__(
        self,
        parent: tk.Misc,
        catalog: MiscVanillaCatalog,
        vanilla_dir: Path,
        default_output_dir: Path,
        project_root: Path,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        super().__init__(parent, padding=8)
        self.catalog = catalog
        self.vanilla_dir = Path(vanilla_dir)
        self.default_output_dir = Path(default_output_dir)
        self.project_root = Path(project_root)

        # 建立 5 类安全局部杂项的下拉索引
        self.safe_cat_labels: list[str] = []
        self.cat_id_by_label: dict[str, str] = {}
        self.cat_label_by_id: dict[str, str] = {}
        self.targets_by_cat_id: dict[str, list[MiscTargetInfo]] = {}
        self.target_by_cat_and_label: dict[tuple[str, str], MiscTargetInfo] = {}

        for cid in SAFE_MISC_CATEGORY_IDS:
            cat = self.catalog.get_category(cid)
            if not cat.available:
                continue
            lbl = SAFE_CAT_SHORT_LABELS[cid]
            self.safe_cat_labels.append(lbl)
            self.cat_id_by_label[lbl] = cid
            self.cat_label_by_id[cid] = lbl
            self.targets_by_cat_id[cid] = list(cat.items)
            for t in cat.items:
                self.target_by_cat_and_label[(cid, t.selector_label)] = t

        self.current_png_path: Path | None = None
        self.last_output_dir: Path | None = None
        self.page_size: int = max(1, int(page_size))
        self.current_page: int = 0
        self.all_rows: list[MiscSliceCardModel] = []
        self.row_states: list[MiscSliceRowState] = []
        self._photo_refs: list[ImageTk.PhotoImage] = []

        # 顶部控制变量
        self.png_path_var = tk.StringVar(value="（尚未选择杂项大图 PNG，可直接把整图或拼图拖进本页）")
        self.mode_var = tk.StringVar(value="sheet_diff")  # "sheet_diff" | "auto" | "grid"
        self.sheet_labels: list[str] = [s.display_label for s in STANDARD_MISC_SHEETS]
        self.sheet_var = tk.StringVar(value=self.sheet_labels[0])
        self.merge_gap_var = tk.IntVar(value=0)
        self.grid_rows_var = tk.IntVar(value=1)
        self.grid_cols_var = tk.IntVar(value=4)
        self.search_var = tk.StringVar(value="")

        # 底部导出设置
        self.mod_name_var = tk.StringVar(value="")
        self.author_var = tk.StringVar(value="Player")
        self.season_var = tk.StringVar(value="全季节（四季通用）")
        self.output_var = tk.StringVar(value=str(self.default_output_dir))
        self.status_var = tk.StringVar(
            value="提示：拖入原版整图可自动对比只导修改格；拖入韩网拼图可自动找缝隙或按网格切块批量导出 CP"
        )

        self._build_ui()

    # =========================================================================
    # 界面搭建
    # =========================================================================
    def _build_ui(self) -> None:
        # 1. 选图行
        top_row = ttk.Frame(self)
        top_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(top_row, text="源大图 PNG：").pack(side=tk.LEFT)
        ttk.Entry(top_row, textvariable=self.png_path_var, state="readonly").pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 6)
        )
        ttk.Button(top_row, text="选择大图 PNG...", command=self.choose_png).pack(side=tk.RIGHT)

        # 2. 模式与搜索控制区
        ctrl_box = ttk.LabelFrame(self, text="切块 / 认格模式与全局目标搜索", padding=(8, 4))
        ctrl_box.pack(fill=tk.X, pady=(0, 4))

        row1 = ttk.Frame(ctrl_box)
        row1.pack(fill=tk.X, pady=(0, 3))
        ttk.Radiobutton(
            row1,
            text="原版整图自动认格（对比只导修改项）",
            value="sheet_diff",
            variable=self.mode_var,
            command=self._on_mode_changed,
        ).pack(side=tk.LEFT, padx=(0, 6))
        self.sheet_combo = ttk.Combobox(
            row1,
            textvariable=self.sheet_var,
            values=self.sheet_labels,
            state="readonly",
            width=40,
        )
        self.sheet_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.sheet_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_sheet_changed())

        row2 = ttk.Frame(ctrl_box)
        row2.pack(fill=tk.X, pady=(0, 3))
        ttk.Radiobutton(
            row2,
            text="自动找缝隙切块（韩网/散图拼图）",
            value="auto",
            variable=self.mode_var,
            command=self._on_mode_changed,
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(row2, text="合并间距(px):").pack(side=tk.LEFT)
        ttk.Spinbox(row2, from_=0, to=12, width=3, textvariable=self.merge_gap_var).pack(
            side=tk.LEFT, padx=(2, 12)
        )

        ttk.Radiobutton(
            row2,
            text="按网格切分",
            value="grid",
            variable=self.mode_var,
            command=self._on_mode_changed,
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Spinbox(row2, from_=1, to=32, width=3, textvariable=self.grid_rows_var).pack(
            side=tk.LEFT
        )
        ttk.Label(row2, text="行×").pack(side=tk.LEFT, padx=2)
        ttk.Spinbox(row2, from_=1, to=32, width=3, textvariable=self.grid_cols_var).pack(
            side=tk.LEFT
        )
        ttk.Label(row2, text="列").pack(side=tk.LEFT, padx=(2, 8))

        ttk.Button(row2, text="重新认格 / 切块", command=self.reslice_current).pack(side=tk.RIGHT)

        row3 = ttk.Frame(ctrl_box)
        row3.pack(fill=tk.X)
        ttk.Label(row3, text="全局搜索过滤（中英/ID，保留各卡已选项）：").pack(side=tk.LEFT)
        ttk.Entry(row3, textvariable=self.search_var, width=26).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 6)
        )
        self.search_var.trace_add("write", lambda *_: self._apply_global_search_filter())
        ttk.Button(
            row3, text="清空搜索", width=8, command=lambda: self.search_var.set("")
        ).pack(side=tk.RIGHT)

        # 3. 中间可滚动分页像素缩略图卡片列表
        header = ttk.Frame(self)
        header.pack(fill=tk.X, pady=(0, 2))
        self.count_label = ttk.Label(
            header,
            text="切块预览列表（尚未载入图片）",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.count_label.pack(side=tk.LEFT)

        ttk.Button(header, text="全不选", width=7, command=lambda: self._toggle_all(False)).pack(
            side=tk.RIGHT, padx=(4, 0)
        )
        ttk.Button(header, text="全选", width=6, command=lambda: self._toggle_all(True)).pack(
            side=tk.RIGHT, padx=(8, 0)
        )

        # 轻量分页控件（每页 30 项，彻底避免几百张卡片撑爆 Windows 画布或卡死）
        self.next_page_btn = ttk.Button(
            header, text="下一页", width=7, command=self.next_page, state=tk.DISABLED
        )
        self.next_page_btn.pack(side=tk.RIGHT, padx=(4, 0))
        self.page_label = ttk.Label(header, text="第 1/1 页")
        self.page_label.pack(side=tk.RIGHT, padx=(4, 4))
        self.prev_page_btn = ttk.Button(
            header, text="上一页", width=7, command=self.prev_page, state=tk.DISABLED
        )
        self.prev_page_btn.pack(side=tk.RIGHT)

        scroll_box = ttk.Frame(self, relief="sunken", borderwidth=1)
        scroll_box.pack(fill=tk.BOTH, expand=True, pady=(0, 4))

        self.canvas = tk.Canvas(scroll_box, bg="#FAFAFA", highlightthickness=0)
        scrollbar = ttk.Scrollbar(scroll_box, orient=tk.VERTICAL, command=self.canvas.yview)
        self.cards_frame = ttk.Frame(self.canvas)

        self.cards_frame.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas_window = self.canvas.create_window((0, 0), window=self.cards_frame, anchor="nw")
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(self.canvas_window, width=e.width),
        )
        self.canvas.bind(
            "<Enter>",
            lambda _e: self.canvas.bind_all("<MouseWheel>", self._on_mousewheel),
        )
        self.canvas.bind(
            "<Leave>",
            lambda _e: self.canvas.unbind_all("<MouseWheel>"),
        )

        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self._show_placeholder(
            "把原版整图（如 weapons.png / springobjects.png / Objects_2.png / crops.png）\n"
            "或非标韩网散图拼图拖到这里，即可自动认格或切块并一键打包为 1.6 CP！"
        )

        # 4. 底部批量导出设置
        export_box = ttk.Frame(self)
        export_box.pack(fill=tk.X, pady=(0, 2))
        export_box.columnconfigure(1, weight=2)
        export_box.columnconfigure(3, weight=1)
        export_box.columnconfigure(5, weight=1)

        ttk.Label(export_box, text="Mod 名称：").grid(row=0, column=0, sticky=tk.W, pady=2)
        ttk.Entry(export_box, textvariable=self.mod_name_var).grid(
            row=0, column=1, sticky=tk.EW, padx=(2, 8), pady=2
        )
        ttk.Label(export_box, text="作者：").grid(row=0, column=2, sticky=tk.W, pady=2)
        ttk.Entry(export_box, textvariable=self.author_var, width=10).grid(
            row=0, column=3, sticky=tk.EW, padx=(2, 8), pady=2
        )
        ttk.Label(export_box, text="季节：").grid(row=0, column=4, sticky=tk.W, pady=2)
        ttk.Combobox(
            export_box,
            textvariable=self.season_var,
            values=[lbl for lbl, _ in SLICER_MISC_SEASON_OPTIONS],
            state="readonly",
            width=14,
        ).grid(row=0, column=5, sticky=tk.EW, padx=(2, 0), pady=2)

        ttk.Label(export_box, text="输出目录：").grid(row=1, column=0, sticky=tk.W, pady=2)
        ttk.Entry(export_box, textvariable=self.output_var, state="readonly").grid(
            row=1, column=1, columnspan=4, sticky=tk.EW, padx=(2, 6), pady=2
        )
        ttk.Button(export_box, text="更改目录...", command=self._choose_output_dir).grid(
            row=1, column=5, sticky=tk.EW, pady=2
        )

        btn_row = ttk.Frame(self)
        btn_row.pack(fill=tk.X, pady=(2, 2))
        self.export_btn = ttk.Button(
            btn_row,
            text="一键导出 CP 模组（EditImage）",
            command=self.export_selected_slices,
            state=tk.DISABLED,
        )
        self.export_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.open_btn = ttk.Button(
            btn_row,
            text="打开输出文件夹",
            command=self._open_output_dir,
            state=tk.DISABLED,
        )
        self.open_btn.pack(side=tk.LEFT)

        ttk.Label(self, textvariable=self.status_var, foreground="#4A6572").pack(anchor=tk.W)

    # =========================================================================
    # 载入与双向智能模式识别
    # =========================================================================
    def choose_png(self) -> None:
        initial = (
            str(self.project_root / "samples")
            if (self.project_root / "samples").is_dir()
            else str(self.project_root)
        )
        file_path = filedialog.askopenfilename(
            title="请选择 1 张杂项大图 PNG（原版整图或散图拼图）",
            initialdir=initial,
            filetypes=[("PNG 图片", "*.png"), ("所有文件", "*.*")],
        )
        if file_path:
            self.load_png(Path(file_path))

    def load_png(self, png_path: Path) -> None:
        if not png_path.is_file() or png_path.suffix.lower() != ".png":
            self.status_var.set("提示：请选择有效的 .png 图片文件。")
            return
        try:
            with Image.open(png_path) as img:
                w, h = img.size
        except Exception as exc:
            messagebox.showerror("读取失败", f"无法打开 PNG 图片：{exc}")
            return

        self.current_png_path = png_path
        self.png_path_var.set(f"{png_path}  ({w}×{h})")
        self.mod_name_var.set(png_path.stem)
        self.season_var.set(_guess_season_label(png_path.name))

        # 双向智能模式识别：
        # - 命中原版标准整图 -> 自动切入/切回 sheet_diff 并选中对应原版图集；
        # - 判定为韩网/非标拼图 -> 自动切到 auto 并在状态栏给出原因。
        rec = detect_recommended_slicer_mode(
            png_path, filename=png_path.name, vanilla_dir=self.vanilla_dir
        )
        if rec.mode == "sheet_diff" and rec.sheet_target:
            spec = SHEET_SPEC_BY_TARGET.get(rec.sheet_target.lower())
            if spec is not None:
                self.sheet_var.set(spec.display_label)
            self.mode_var.set("sheet_diff")
        else:
            self.mode_var.set("auto")

        self.reslice_current(extra_status_prefix=rec.reason)

    def _on_mode_changed(self) -> None:
        if self.current_png_path is not None:
            self.reslice_current()

    def _on_sheet_changed(self) -> None:
        if self.mode_var.get() == "sheet_diff" and self.current_png_path is not None:
            self.reslice_current()

    def reslice_current(self, extra_status_prefix: str = "") -> None:
        if self.current_png_path is None:
            return
        mode = self.mode_var.get()
        try:
            if mode == "sheet_diff":
                spec = SHEET_SPEC_BY_LABEL.get(self.sheet_var.get()) or STANDARD_MISC_SHEETS[0]
                detected = detect_changed_sheet_cells(
                    mod_image=self.current_png_path,
                    sheet_target=spec.cp_target,
                    vanilla_dir=self.vanilla_dir,
                    catalog=self.catalog,
                )
            elif mode == "grid":
                rows = max(1, int(self.grid_rows_var.get()))
                cols = max(1, int(self.grid_cols_var.get()))
                detected = slice_misc_collage_grid(
                    self.current_png_path, rows=rows, cols=cols, trim_transparent=False
                )
            else:
                gap = max(0, int(self.merge_gap_var.get()))
                detected = slice_misc_collage_auto(
                    self.current_png_path, merge_gap=gap, min_size=6
                )
        except Exception as exc:
            self.all_rows.clear()
            self.current_page = 0
            self._show_placeholder(f"处理失败：{exc}")
            self._update_header_and_pager()
            self.export_btn.config(state=tk.DISABLED)
            self.status_var.set(f"提示：{exc}")
            return

        if not detected:
            empty_msg = (
                "对比本地原版图集未发现任何像素修改（图片与原版完全一致）。"
                if mode == "sheet_diff"
                else "未检测到有效切块（可能是全透明图，或可切换「按网格切分」重试）。"
            )
            self.all_rows.clear()
            self.current_page = 0
            self._show_placeholder(empty_msg)
            self._update_header_and_pager()
            self.export_btn.config(state=tk.DISABLED)
            self.status_var.set(empty_msg)
            return

        # 构造全量数据模型列表（默认超限块取消勾选）
        models: list[MiscSliceCardModel] = []
        for idx_seq, sl in enumerate(detected, start=1):
            sl.index = idx_seq
            cat_lbl, tgt_lbl, other_tgt = self._infer_default_assignment(sl)
            resolved = self._resolve_row_target(cat_lbl, tgt_lbl, other_tgt)
            final_tgt_lbl = resolved.selector_label if resolved else ""
            is_over = (
                (sl.width > resolved.width or sl.height > resolved.height)
                if resolved is not None
                else False
            )
            models.append(
                MiscSliceCardModel(
                    slice_item=sl,
                    enabled=not is_over,
                    cat_label=cat_lbl,
                    target_label=final_tgt_lbl,
                    other_target=other_tgt,
                )
            )

        self.all_rows = models
        self.current_page = 0
        self._render_current_page()

        over_cnt = self._count_oversized_all()
        over_note = f"（其中 {over_cnt} 块超限已默认取消勾选）" if over_cnt else ""
        base_msg = f"共识别 {len(self.all_rows)} 项{over_note}，每页显示 {self.page_size} 项，导出时将包含全部已勾选页。"
        self.status_var.set(f"{extra_status_prefix} {base_msg}".strip())

    def _infer_default_assignment(
        self,
        sl: DetectedMiscSlice,
    ) -> tuple[str, str, MiscTargetInfo | None]:
        """为新切出的卡片推断默认分类与默认目标项。"""
        if sl.target is not None:
            if sl.is_other_cell or sl.target.category_id == "other_sheet_cell":
                return OTHER_CELL_CAT_LABEL, sl.target.selector_label, sl.target
            cat_lbl = self.cat_label_by_id.get(sl.target.category_id)
            if cat_lbl:
                return cat_lbl, sl.target.selector_label, None

        if sl.width > 24 and sl.height <= 36 and "crop_growth" in self.cat_label_by_id:
            cid = "crop_growth"
        elif "crop_seed" in self.cat_label_by_id:
            cid = "crop_seed"
        elif self.safe_cat_labels:
            cid = self.cat_id_by_label[self.safe_cat_labels[0]]
        else:
            return "", "", None

        items = self.targets_by_cat_id.get(cid, [])
        return self.cat_label_by_id[cid], (items[0].selector_label if items else ""), None

    def _resolve_row_target(
        self,
        cat_label: str,
        target_label: str,
        other_target: MiscTargetInfo | None,
    ) -> MiscTargetInfo | None:
        if cat_label == OTHER_CELL_CAT_LABEL and other_target is not None:
            return other_target
        cid = self.cat_id_by_label.get(cat_label)
        if not cid:
            return None
        found = self.target_by_cat_and_label.get((cid, target_label))
        if found is not None:
            return found
        items = self.targets_by_cat_id.get(cid, [])
        return items[0] if items else None

    # =========================================================================
    # 分页渲染与翻页控制
    # =========================================================================
    def total_pages(self) -> int:
        if not self.all_rows:
            return 1
        return max(1, math.ceil(len(self.all_rows) / self.page_size))

    def prev_page(self) -> None:
        if self.current_page > 0:
            self.current_page -= 1
            self._render_current_page()

    def next_page(self) -> None:
        if self.current_page + 1 < self.total_pages():
            self.current_page += 1
            self._render_current_page()

    def _count_oversized_all(self) -> int:
        cnt = 0
        for model in self.all_rows:
            tgt = self._resolve_row_target(model.cat_label, model.target_label, model.other_target)
            if tgt is not None and (
                model.slice_item.width > tgt.width or model.slice_item.height > tgt.height
            ):
                cnt += 1
        return cnt

    def _update_header_and_pager(self) -> None:
        total_items = len(self.all_rows)
        if total_items == 0:
            self.count_label.config(text="切块预览列表（共 0 项）")
            self.page_label.config(text="第 1/1 页")
            self.prev_page_btn.config(state=tk.DISABLED)
            self.next_page_btn.config(state=tk.DISABLED)
            return

        checked_cnt = sum(1 for m in self.all_rows if m.enabled)
        over_cnt = self._count_oversized_all()
        over_txt = f" | 超限 {over_cnt} 项" if over_cnt else ""
        self.count_label.config(
            text=f"切块预览：共 {total_items} 项（已勾 {checked_cnt} 项{over_txt}）"
        )

        pages = self.total_pages()
        self.current_page = min(max(0, self.current_page), pages - 1)
        self.page_label.config(text=f"第 {self.current_page + 1}/{pages} 页")
        self.prev_page_btn.config(state=tk.NORMAL if self.current_page > 0 else tk.DISABLED)
        self.next_page_btn.config(state=tk.NORMAL if (self.current_page + 1) < pages else tk.DISABLED)

    def _render_current_page(self) -> None:
        for child in self.cards_frame.winfo_children():
            child.destroy()
        self.row_states.clear()
        self._photo_refs.clear()

        if not self.all_rows:
            self._update_header_and_pager()
            self.export_btn.config(state=tk.DISABLED)
            return

        # 重建连续序号
        for seq, model in enumerate(self.all_rows, start=1):
            model.slice_item.index = seq

        pages = self.total_pages()
        self.current_page = min(max(0, self.current_page), pages - 1)
        start_idx = self.current_page * self.page_size
        end_idx = min(len(self.all_rows), start_idx + self.page_size)
        query = self.search_var.get()

        for global_idx in range(start_idx, end_idx):
            model = self.all_rows[global_idx]
            sl = model.slice_item
            resolved_target = self._resolve_row_target(
                model.cat_label, model.target_label, model.other_target
            )
            if resolved_target is not None:
                model.target_label = resolved_target.selector_label

            is_over = (
                (sl.width > resolved_target.width or sl.height > resolved_target.height)
                if resolved_target is not None
                else False
            )

            card = ttk.Frame(self.cards_frame, padding=6, relief="groove", borderwidth=1)
            card.pack(fill=tk.X, padx=4, pady=3)

            # 左侧清晰像素缩略图
            thumb = _make_pixel_thumbnail(sl.image)
            photo = ImageTk.PhotoImage(thumb)
            self._photo_refs.append(photo)
            tk.Label(
                card,
                image=photo,
                bg="#FDECEC" if is_over else "#E6ECF0",
                width=76,
                height=60,
            ).pack(side=tk.LEFT, padx=(0, 8))

            body = ttk.Frame(card)
            body.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

            enabled_var = tk.BooleanVar(value=model.enabled)
            cat_var = tk.StringVar(value=model.cat_label)
            target_var = tk.StringVar(value=model.target_label)

            # 勾选框变化立即同步回全量数据模型，确保翻页不丢状态
            enabled_var.trace_add(
                "write",
                lambda *_args, g_i=global_idx, var=enabled_var: self._sync_enabled(g_i, var),
            )

            # 顶行：勾选框 + 尺寸/状态 + 拆分/裁切按钮
            top_line = ttk.Frame(body)
            top_line.pack(fill=tk.X)

            diff_hint = f"  变化 {sl.diff_ratio:.0%}" if sl.diff_ratio is not None else ""
            chk_text = f"块 #{sl.index}   {sl.width}×{sl.height}{diff_hint}"
            ttk.Checkbutton(top_line, text=chk_text, variable=enabled_var).pack(side=tk.LEFT)

            ttk.Button(
                top_line,
                text="✂ 拆分此块",
                width=10,
                command=lambda g_i=global_idx: self.split_single_card(g_i),
            ).pack(side=tk.RIGHT)

            if is_over and resolved_target is not None:
                ttk.Button(
                    top_line,
                    text=f"✂ 裁至 {resolved_target.width}×{resolved_target.height}",
                    width=13,
                    command=lambda g_i=global_idx: self.crop_single_card(g_i),
                ).pack(side=tk.RIGHT, padx=(0, 6))

            # 中行：合格 / 红字超限提示
            if resolved_target is None:
                status_txt = "⚠ 请先选择有效目标分类与目标项"
                status_fg = "#B71C1C"
            elif is_over:
                status_txt = (
                    f"⚠ 超出标准格 {resolved_target.width}×{resolved_target.height}！"
                    f"请点「✂ 拆分此块」、手动点「✂ 裁至标准格」或取消勾选"
                )
                status_fg = "#B71C1C"
            else:
                if sl.width == resolved_target.width and sl.height == resolved_target.height:
                    status_txt = f"✓ 尺寸正好 {resolved_target.width}×{resolved_target.height}（EditImage 安全局部补丁）"
                else:
                    align_txt = (
                        "左对齐、底部踩地"
                        if is_left_aligned_target(resolved_target)
                        else "水平居中、底部踩地"
                    )
                    status_txt = (
                        f"✓ 合格：将自动{align_txt}贴入 {resolved_target.width}×{resolved_target.height}"
                    )
                status_fg = "#1B5E20"

            tk.Label(
                body,
                text=status_txt,
                fg=status_fg,
                font=("Microsoft YaHei UI", 8, "bold" if is_over else "normal"),
                anchor="w",
            ).pack(fill=tk.X, pady=(2, 2))

            # 底行：分类选择 + 目标项选择
            pick_line = ttk.Frame(body)
            pick_line.pack(fill=tk.X)

            cat_options = list(self.safe_cat_labels)
            if model.other_target is not None:
                cat_options = [OTHER_CELL_CAT_LABEL] + cat_options

            cat_combo = ttk.Combobox(
                pick_line,
                textvariable=cat_var,
                values=cat_options,
                state="readonly",
                width=18,
            )
            cat_combo.pack(side=tk.LEFT, padx=(0, 6))

            combo_values = self._compute_combo_values(
                model.cat_label, query, model.target_label, model.other_target
            )
            target_combo = ttk.Combobox(
                pick_line,
                textvariable=target_var,
                values=combo_values,
                state="readonly",
                width=34,
            )
            target_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)

            cat_combo.bind(
                "<<ComboboxSelected>>",
                lambda _e, g_i=global_idx, c_var=cat_var: self._on_card_category_changed(
                    g_i, c_var.get()
                ),
            )
            target_combo.bind(
                "<<ComboboxSelected>>",
                lambda _e, g_i=global_idx, t_var=target_var: self._on_card_target_changed(
                    g_i, t_var.get()
                ),
            )

            self.row_states.append(
                MiscSliceRowState(
                    global_index=global_idx,
                    slice_item=sl,
                    enabled_var=enabled_var,
                    cat_label_var=cat_var,
                    target_label_var=target_var,
                    other_target=model.other_target,
                    target_combo=target_combo,
                )
            )

        self._update_header_and_pager()
        self.export_btn.config(state=tk.NORMAL)
        self.canvas.yview_moveto(0.0)

    def _sync_enabled(self, global_index: int, var: tk.BooleanVar) -> None:
        if 0 <= global_index < len(self.all_rows):
            self.all_rows[global_index].enabled = bool(var.get())
            self._update_header_and_pager()

    def _compute_combo_values(
        self,
        cat_label: str,
        query: str,
        current_label: str,
        other_tgt: MiscTargetInfo | None,
    ) -> list[str]:
        if cat_label == OTHER_CELL_CAT_LABEL and other_tgt is not None:
            return [other_tgt.selector_label]
        cid = self.cat_id_by_label.get(cat_label)
        if not cid:
            return []
        items = self.targets_by_cat_id.get(cid, [])
        vals, _keep = filter_target_labels(items, query=query, current_label=current_label)
        return vals

    # =========================================================================
    # 搜索过滤 & 卡片交互（跨页完整保留所有卡片状态）
    # =========================================================================
    def _apply_global_search_filter(self) -> None:
        """顶部搜索框实时过滤当前页卡片的下拉候选，严格保留每张卡片已选目标绝不冲掉。"""
        query = self.search_var.get()
        for row in self.row_states:
            if row.target_combo is None:
                continue
            cur = row.target_label_var.get()
            vals = self._compute_combo_values(
                row.cat_label_var.get(), query, cur, row.other_target
            )
            row.target_combo["values"] = vals
            if cur:
                row.target_label_var.set(cur)

    def _on_card_category_changed(self, global_index: int, new_cat_lbl: str) -> None:
        if not (0 <= global_index < len(self.all_rows)):
            return
        model = self.all_rows[global_index]
        model.cat_label = new_cat_lbl
        new_target = self._resolve_row_target(new_cat_lbl, "", model.other_target)
        model.target_label = new_target.selector_label if new_target else ""
        is_over = (
            (model.slice_item.width > new_target.width or model.slice_item.height > new_target.height)
            if new_target is not None
            else False
        )
        model.enabled = not is_over
        self._render_current_page()

    def _on_card_target_changed(self, global_index: int, new_tgt_lbl: str) -> None:
        if not (0 <= global_index < len(self.all_rows)):
            return
        model = self.all_rows[global_index]
        model.target_label = new_tgt_lbl
        new_target = self._resolve_row_target(model.cat_label, new_tgt_lbl, model.other_target)
        is_over = (
            (model.slice_item.width > new_target.width or model.slice_item.height > new_target.height)
            if new_target is not None
            else False
        )
        model.enabled = not is_over
        self._render_current_page()

    def split_single_card(self, global_index: int) -> None:
        """弹窗把粘连单块按 行×列 细分为多块，并严格保留全部页所有其他卡片的编辑状态。"""
        if not (0 <= global_index < len(self.all_rows)):
            return
        model = self.all_rows[global_index]
        sl = model.slice_item

        dlg = tk.Toplevel(self)
        dlg.title(f"拆分块 #{sl.index} ({sl.width}×{sl.height})")
        dlg.transient(self.winfo_toplevel())
        dlg.grab_set()
        dlg.resizable(False, False)

        frm = ttk.Frame(dlg, padding=12)
        frm.pack(fill=tk.BOTH, expand=True)
        ttk.Label(
            frm, text=f"将当前块（{sl.width}×{sl.height}）按网格拆分为多个独立小块："
        ).grid(row=0, column=0, columnspan=4, sticky=tk.W, pady=(0, 8))

        rows_var = tk.IntVar(value=max(1, round(sl.height / 16)) if sl.height > 20 else 1)
        cols_var = tk.IntVar(value=max(1, round(sl.width / 16)) if sl.width > 20 else 2)
        trim_var = tk.BooleanVar(value=True)

        ttk.Label(frm, text="行数：").grid(row=1, column=0, sticky=tk.W)
        ttk.Spinbox(frm, from_=1, to=20, width=5, textvariable=rows_var).grid(
            row=1, column=1, padx=(4, 12)
        )
        ttk.Label(frm, text="列数：").grid(row=1, column=2, sticky=tk.W)
        ttk.Spinbox(frm, from_=1, to=20, width=5, textvariable=cols_var).grid(
            row=1, column=3, padx=(4, 0)
        )
        ttk.Checkbutton(frm, text="切出后自动裁掉四周纯透明留白", variable=trim_var).grid(
            row=2, column=0, columnspan=4, sticky=tk.W, pady=(8, 10)
        )

        result_box: dict[str, tuple[int, int, bool] | None] = {"val": None}

        def _ok() -> None:
            result_box["val"] = (
                max(1, int(rows_var.get())),
                max(1, int(cols_var.get())),
                bool(trim_var.get()),
            )
            dlg.destroy()

        btns = ttk.Frame(frm)
        btns.grid(row=3, column=0, columnspan=4, sticky=tk.E)
        ttk.Button(btns, text="取消", command=dlg.destroy).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(btns, text="确认拆分", command=_ok).pack(side=tk.RIGHT)

        self.wait_window(dlg)
        if result_box["val"] is None:
            return

        r_cnt, c_cnt, do_trim = result_box["val"]
        try:
            sub_slices = slice_misc_collage_grid(
                sl.image, rows=r_cnt, cols=c_cnt, trim_transparent=do_trim
            )
        except Exception as exc:
            messagebox.showerror("拆分失败", f"网格拆分失败：{exc}")
            return
        if not sub_slices:
            messagebox.showwarning("拆分结果为空", "拆出的网格全为透明，已保留原块。")
            return

        replacement: list[MiscSliceCardModel] = []
        for sub in sub_slices:
            if model.cat_label and model.cat_label != OTHER_CELL_CAT_LABEL:
                c_l, t_l, o_t = model.cat_label, model.target_label, None
            else:
                c_l, t_l, o_t = self._infer_default_assignment(sub)
            res_tgt = self._resolve_row_target(c_l, t_l, o_t)
            is_over = (
                (sub.width > res_tgt.width or sub.height > res_tgt.height)
                if res_tgt is not None
                else False
            )
            replacement.append(
                MiscSliceCardModel(
                    slice_item=sub,
                    enabled=not is_over,
                    cat_label=c_l,
                    target_label=res_tgt.selector_label if res_tgt else "",
                    other_target=o_t,
                )
            )

        self.all_rows[global_index : global_index + 1] = replacement
        self._render_current_page()
        self.status_var.set(f"已将原块拆分为 {len(sub_slices)} 个小块，全部页其余卡片设置已完整保留。")

    def crop_single_card(self, global_index: int) -> None:
        """用户手动点击「✂ 裁至标准格」时，仅裁剪该单块并完整保留全部页其他卡片状态。"""
        if not (0 <= global_index < len(self.all_rows)):
            return
        model = self.all_rows[global_index]
        target = self._resolve_row_target(model.cat_label, model.target_label, model.other_target)
        if target is None:
            return

        sl = model.slice_item
        cropped_img = crop_slice_to_target(sl.image, target)
        model.slice_item = DetectedMiscSlice(
            index=sl.index,
            box=sl.box,
            image=cropped_img,
            width=cropped_img.size[0],
            height=cropped_img.size[1],
            target=sl.target,
            diff_ratio=sl.diff_ratio,
            is_other_cell=sl.is_other_cell,
        )
        model.enabled = True
        self._render_current_page()
        align_desc = "左对齐踩地" if is_left_aligned_target(target) else "水平居中踩地"
        self.status_var.set(
            f"已将块 #{global_index + 1} 手动裁至标准格 {target.width}×{target.height}（{align_desc}）并自动勾选。"
        )

    def _toggle_all(self, checked: bool) -> None:
        """全选 / 全不选作用于全部页的所有项（不仅限于当前页）。"""
        for model in self.all_rows:
            model.enabled = checked
        for row in self.row_states:
            row.enabled_var.set(checked)
        self._update_header_and_pager()

    # =========================================================================
    # 批量导出 CP（汇总全部页已勾选项）
    # =========================================================================
    def export_selected_slices(self) -> None:
        selected_items: list[MiscBatchItem] = []
        oversized_msgs: list[str] = []

        for model in self.all_rows:
            if not model.enabled:
                continue
            target = self._resolve_row_target(
                model.cat_label,
                model.target_label,
                model.other_target,
            )
            if target is None:
                continue
            sl = model.slice_item
            if sl.width > target.width or sl.height > target.height:
                oversized_msgs.append(
                    f"  - 块 #{sl.index}（{target.display_name}）：{sl.width}×{sl.height} 超出 {target.width}×{target.height}"
                )
            selected_items.append(
                MiscBatchItem(
                    target=target,
                    source_image=sl.image,
                    style_name=f"Slice{sl.index}",
                )
            )

        if not selected_items:
            messagebox.showwarning("未勾选切块", "请至少勾选 1 个合规切块后再导出！")
            return

        if oversized_msgs:
            messagebox.showerror(
                "尺寸超限拦截（禁止静默裁剪）",
                "以下已勾选切块尺寸超出对应目标标准格，已中止导出：\n\n"
                + "\n".join(oversized_msgs[:12])
                + ("\n  ..." if len(oversized_msgs) > 12 else "")
                + "\n\n请先点卡片右侧的「✂ 拆分此块」、手动点「✂ 裁至标准格」，或取消勾选超限项。",
            )
            return

        mod_name = self.mod_name_var.get().strip() or (
            self.current_png_path.stem if self.current_png_path else "MiscBatchPack"
        )
        author = self.author_var.get().strip() or "Player"
        seasons = dict(SLICER_MISC_SEASON_OPTIONS).get(self.season_var.get(), [])
        output_root = Path(self.output_var.get())
        mode_label = (
            "原版整图自动认格转 CP"
            if self.mode_var.get() == "sheet_diff"
            else "杂项大图切块批量转 CP"
        )

        try:
            result = build_misc_batch_cp_pack(
                items=selected_items,
                mod_name=mod_name,
                author=author,
                seasons=seasons,
                output_root=output_root,
                mode_label=mode_label,
            )
        except Exception as exc:
            messagebox.showerror("导出失败", f"批量导出 CP 失败：{exc}")
            self.status_var.set(f"导出失败：{exc}")
            return

        self.last_output_dir = result.cp_dir
        self.open_btn.config(state=tk.NORMAL)

        gmcm_line = (
            f"\nGMCM 选款菜单：{', '.join(result.gmcm_keys)}（含 Vanilla 首项）"
            if result.gmcm_keys
            else ""
        )
        self.status_var.set(
            f"导出成功！共 {result.total_slices} 块 -> {result.unique_targets} 个目标：{result.cp_dir.name}"
        )
        messagebox.showinfo(
            "杂项 CP 批量导出成功",
            f"已成功生成 1.6 CP 内容包（全部安全 EditImage，无 Load 覆写）：\n{result.cp_dir}\n\n"
            f"共导出 {result.total_slices} 个切块，覆盖 {result.unique_targets} 个原版目标格。{gmcm_line}\n"
            f"已同步写出中文 转换报告.txt。",
        )

    def _show_placeholder(self, text: str) -> None:
        for child in self.cards_frame.winfo_children():
            child.destroy()
        self.row_states.clear()
        self._photo_refs.clear()
        tk.Label(
            self.cards_frame,
            text=text,
            font=("Microsoft YaHei UI", 10),
            fg="#607D8B",
            bg="#FAFAFA",
            justify=tk.CENTER,
            pady=36,
        ).pack(fill=tk.BOTH, expand=True)

    def _on_mousewheel(self, event) -> None:
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _choose_output_dir(self) -> None:
        folder = filedialog.askdirectory(title="请选择输出目录", initialdir=self.output_var.get())
        if folder:
            self.output_var.set(str(Path(folder)))

    def _open_output_dir(self) -> None:
        target = self.last_output_dir or Path(self.output_var.get())
        if target.exists():
            os.startfile(target)
