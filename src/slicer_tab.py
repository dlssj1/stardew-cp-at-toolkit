"""
模块 E.2：桌面小工具第 4 标签页 —— 「大图自动切块 + 缩略图预览」工作台

这个独立组件负责把 auto_slicer.py 的算法变成直观的可视化操作界面：
1. 载入任意多建筑 PNG 大图；
2. 自由切换“自动找缝隙 / 标准 houses.png / 按网格切分”三种模式并实时重切；
3. 以可滚动卡片列表展示每一块的像素缩略图、尺寸、勾选框、以及自动推荐的目标建筑；
4. 一键把所有勾选的建筑块打包生成 AT 模组、CP 模组，或两者同时生成！
"""

from dataclasses import dataclass
import os
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from src.at_writer import ATTextureEntry, DEFAULT_AT_MIN_VERSION, write_at_pack
from src.auto_slicer import (
    DetectedSlice,
    fit_slice_to_canvas,
    rank_buildings_by_size,
    slice_by_connected_components,
    slice_by_grid,
    slice_craftables_sheet,
)
from src.cp_furniture_writer import (
    CPFurnitureItem,
    FURNITURE_TYPE_OPTIONS,
    calc_tile_size,
    guess_furniture_type_label,
    write_cp_furniture_pack,
)
from src.cp_parser import ModManifest
from src.cp_writer import CPImageEntry, write_cp_pack
from src.craftable_packager import (
    CraftablePackItem,
    align_craftable_image,
    build_craftable_packs,
    crop_craftable_to_16x32,
    inspect_craftable_images,
)
from src.image_diff import split_houses_composite
from src.vanilla_lookup import BuildingOption, CraftableInfo, VanillaLookup

# 季节选项：界面显示 -> AT/CP 季节列表
SLICER_SEASON_OPTIONS: list[tuple[str, list[str]]] = [
    ("全季节（四季通用）", []),
    ("Spring（春季）", ["Spring"]),
    ("Summer（夏季）", ["Summer"]),
    ("Fall（秋季）", ["Fall"]),
    ("Winter（冬季）", ["Winter"]),
]


@dataclass
class SliceRowState:
    """记录界面上每一张缩略图卡片对应的切块与用户选择状态。"""

    slice_item: DetectedSlice
    enabled_var: tk.BooleanVar
    target_var: tk.StringVar                      # 建筑模式：目标建筑；家具模式：家具类别；工艺品模式：目标工艺品
    furniture_name_var: tk.StringVar | None = None  # 家具模式专用：自定义家具名称
    is_composite_greenhouse: bool = False         # 标记是否已自动合并 1.6 温室阴影
    target_combo: ttk.Combobox | None = None      # 工艺品模式专用：便于搜索框实时刷新下拉候选项


def build_building_cp_entries_and_config(
    building_slices: list[tuple[BuildingOption, Image.Image, int]],
    seasons: list[str],
) -> tuple[list[CPImageEntry], dict | None]:
    """
    将建筑切块按目标建筑分组生成 CPImageEntry 与可选 ConfigSchema：
    - 同建筑仅 1 块：按原样直接导出，不生成多余 ConfigSchema；
    - 同建筑有 2 块及以上：自动生成 ConfigSchema（含 Vanilla 还原项）及对应 When 条件，
      供游戏内 GMCM 菜单切换款式，避免 content.json 里多条同目标规则互相覆盖。
    """
    grouped: dict[str, list[tuple[BuildingOption, Image.Image, int]]] = {}
    for building, ready_img, slice_idx in building_slices:
        grouped.setdefault(building.item_name, []).append((building, ready_img, slice_idx))

    cp_entries: list[CPImageEntry] = []
    config_schema: dict[str, dict[str, str]] = {}
    used_keys: set[str] = set()

    for item_name, group in grouped.items():
        if len(group) == 1:
            building, ready_img, slice_idx = group[0]
            cp_entries.append(
                CPImageEntry(
                    target=building.cp_target,
                    source_image=ready_img,
                    asset_filename=f"{building.item_name}_{slice_idx}.png",
                    seasons=list(seasons),
                    to_area=building.to_area,
                )
            )
            continue

        clean_key = "".join(ch if ch.isalnum() else "_" for ch in item_name).strip("_") or "Building"
        config_key = f"{clean_key}_Style"
        suffix = 2
        while config_key.lower() in used_keys:
            config_key = f"{clean_key}_Style_{suffix}"
            suffix += 1
        used_keys.add(config_key.lower())

        style_values: list[str] = []
        used_vals: set[str] = set()
        for idx, (building, ready_img, slice_idx) in enumerate(group, start=1):
            val = f"Slice{slice_idx}"
            if val.lower() in used_vals:
                val = f"Style{idx}"
            used_vals.add(val.lower())
            style_values.append(val)

            cp_entries.append(
                CPImageEntry(
                    target=building.cp_target,
                    source_image=ready_img,
                    asset_filename=f"{building.item_name}_{slice_idx}.png",
                    seasons=list(seasons),
                    to_area=building.to_area,
                    when_extra={config_key: val},
                )
            )

        config_schema[config_key] = {
            "AllowValues": ", ".join(style_values + ["Vanilla"]),
            "Default": style_values[0],
            "Description": f"选择 {item_name} 的外观款式（选 Vanilla 还原原版）",
        }

    return cp_entries, (config_schema or None)


class AutoSlicerTab(ttk.Frame):
    """可嵌入 Notebook 的「大图自动切块」标签页组件。"""

    def __init__(
        self,
        parent: tk.Misc,
        all_buildings: list[BuildingOption],
        vanilla_dir: Path,
        default_output_dir: Path,
        project_root: Path,
        all_craftables: list[CraftableInfo] | None = None,
    ) -> None:
        super().__init__(parent, padding=10)
        self.all_buildings = all_buildings
        self.building_by_label = {b.display_label: b for b in all_buildings}
        self.all_craftables: list[CraftableInfo] = (
            list(all_craftables)
            if all_craftables is not None
            else VanillaLookup(vanilla_dir).list_all_craftables()
        )
        self.craftable_by_label: dict[str, CraftableInfo] = {
            c.selector_label: c for c in self.all_craftables
        }
        self.craftable_by_index: dict[int, CraftableInfo] = {
            c.sprite_index: c for c in self.all_craftables
        }
        self.all_craftable_labels: list[str] = [c.selector_label for c in self.all_craftables]
        self.vanilla_dir = vanilla_dir
        self.project_root = project_root

        self.current_png_path: Path | None = None
        self.last_output_dir: Path | None = None
        self.row_states: list[SliceRowState] = []
        # 重要：tkinter 显示图片时必须把 PhotoImage 对象存在列表里，否则会被垃圾回收变空白！
        self._photo_refs: list[ImageTk.PhotoImage] = []

        # 顶部控制栏变量
        self.png_path_var = tk.StringVar(value="（尚未选择多建筑/多家具/多工艺品 PNG 大图）")
        self.asset_kind_var = tk.StringVar(value="building")  # "building" | "furniture" | "craftable"
        self.craftable_search_var = tk.StringVar(value="")
        self.mode_var = tk.StringVar(value="auto")  # "auto" | "houses" | "grid"
        self.merge_gap_var = tk.IntVar(value=2)
        self.grid_rows_var = tk.IntVar(value=1)
        self.grid_cols_var = tk.IntVar(value=4)
        self.grid_trim_var = tk.BooleanVar(value=False)

        # 底部导出设置变量
        self.mod_name_var = tk.StringVar(value="")
        self.author_var = tk.StringVar(value="Player")
        self.season_var = tk.StringVar(value="全季节（四季通用）")
        self.format_var = tk.StringVar(value="AT")  # "AT" | "CP" | "BOTH"
        self.output_var = tk.StringVar(value=str(default_output_dir))
        self.status_var = tk.StringVar(
            value="提示：先选“建筑 / 家具 / 工艺品”，再把多素材大 PNG 拖进本页即可自动切块预览"
        )

        self._build_ui()

    def _build_ui(self) -> None:
        # 1. 顶部：选图行
        top_row = ttk.Frame(self)
        top_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(top_row, text="源大图 PNG：").pack(side=tk.LEFT)
        ttk.Entry(top_row, textvariable=self.png_path_var, state="readonly").pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 8)
        )
        ttk.Button(top_row, text="选择大图 PNG...", command=self.choose_png).pack(side=tk.RIGHT)

        # 2. 切块模式与参数控制条
        ctrl_frame = ttk.LabelFrame(self, text="素材类型与切块设置", padding=(8, 4))
        ctrl_frame.pack(fill=tk.X, pady=(0, 6))

        kind_row = ttk.Frame(ctrl_frame)
        kind_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(kind_row, text="素材类型：").pack(side=tk.LEFT)
        ttk.Radiobutton(
            kind_row,
            text="建筑（替换原版，AT/CP）",
            value="building",
            variable=self.asset_kind_var,
            command=self._on_kind_changed,
        ).pack(side=tk.LEFT, padx=(4, 10))
        ttk.Radiobutton(
            kind_row,
            text="家具（1.6 CP 独立家具，HHD）",
            value="furniture",
            variable=self.asset_kind_var,
            command=self._on_kind_changed,
        ).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Radiobutton(
            kind_row,
            text="工艺品（替换原版 16×32，AT/CP）",
            value="craftable",
            variable=self.asset_kind_var,
            command=self._on_kind_changed,
        ).pack(side=tk.LEFT)

        # 工艺品模式专用搜索过滤条（切到工艺品模式时显示）
        self.craftable_filter_row = ttk.Frame(ctrl_frame)
        ttk.Label(
            self.craftable_filter_row,
            text="搜索工艺品（中文名 / 英文名 / ID，实时过滤下方下拉）：",
        ).pack(side=tk.LEFT)
        ttk.Entry(
            self.craftable_filter_row,
            textvariable=self.craftable_search_var,
            width=26,
        ).pack(side=tk.LEFT, padx=(4, 8))
        self.craftable_search_var.trace_add("write", lambda *_: self._filter_craftable_combos())
        ttk.Button(
            self.craftable_filter_row,
            text="清空搜索",
            width=8,
            command=lambda: self.craftable_search_var.set(""),
        ).pack(side=tk.LEFT)

        mode_row = ttk.Frame(ctrl_frame)
        mode_row.pack(fill=tk.X)

        ttk.Radiobutton(
            mode_row,
            text="自动找缝隙",
            value="auto",
            variable=self.mode_var,
            command=self._on_mode_changed,
        ).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Label(mode_row, text="合并间距(px):").pack(side=tk.LEFT)
        ttk.Spinbox(mode_row, from_=0, to=12, width=3, textvariable=self.merge_gap_var).pack(
            side=tk.LEFT, padx=(2, 12)
        )

        ttk.Radiobutton(
            mode_row,
            text="标准 houses(农舍+温室)",
            value="houses",
            variable=self.mode_var,
            command=self._on_mode_changed,
        ).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Radiobutton(
            mode_row,
            text="标准 Craftables(8列认格)",
            value="craftables_sheet",
            variable=self.mode_var,
            command=self._on_mode_changed,
        ).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Radiobutton(
            mode_row,
            text="按网格切",
            value="grid",
            variable=self.mode_var,
            command=self._on_mode_changed,
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Spinbox(mode_row, from_=1, to=20, width=3, textvariable=self.grid_rows_var).pack(
            side=tk.LEFT
        )
        ttk.Label(mode_row, text="行×").pack(side=tk.LEFT, padx=2)
        ttk.Spinbox(mode_row, from_=1, to=20, width=3, textvariable=self.grid_cols_var).pack(
            side=tk.LEFT
        )
        ttk.Label(mode_row, text="列").pack(side=tk.LEFT, padx=(2, 8))

        ttk.Button(mode_row, text="重新切块", command=self.reslice_current).pack(side=tk.RIGHT)

        # 3. 中间核心区：可滚动的缩略图卡片列表
        list_header = ttk.Frame(self)
        list_header.pack(fill=tk.X, pady=(0, 2))
        self.count_label = ttk.Label(
            list_header,
            text="切块预览列表（尚未载入图片）",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.count_label.pack(side=tk.LEFT)

        ttk.Button(list_header, text="全不选", width=7, command=lambda: self._toggle_all(False)).pack(
            side=tk.RIGHT, padx=(4, 0)
        )
        ttk.Button(list_header, text="全选", width=6, command=lambda: self._toggle_all(True)).pack(
            side=tk.RIGHT
        )

        scroll_container = ttk.Frame(self, relief="sunken", borderwidth=1)
        scroll_container.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

        self.canvas = tk.Canvas(scroll_container, bg="#FAFAFA", highlightthickness=0)
        scrollbar = ttk.Scrollbar(scroll_container, orient=tk.VERTICAL, command=self.canvas.yview)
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

        # 支持鼠标滚轮顺滑滚动缩略图列表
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

        self._show_empty_placeholder("把多建筑 PNG 大图拖到这里，或点击上方“选择大图 PNG...”开始自动切块。")

        # 4. 底部打包设置区
        export_frame = ttk.LabelFrame(self, text="批量导出设置", padding=(8, 6))
        export_frame.pack(fill=tk.X, pady=(0, 4))
        export_frame.columnconfigure(1, weight=1)
        export_frame.columnconfigure(3, weight=1)

        ttk.Label(export_frame, text="Mod 名称：").grid(row=0, column=0, sticky=tk.W, pady=2)
        ttk.Entry(export_frame, textvariable=self.mod_name_var).grid(
            row=0, column=1, sticky=tk.EW, padx=(4, 10), pady=2
        )
        ttk.Label(export_frame, text="作者：").grid(row=0, column=2, sticky=tk.W, pady=2)
        ttk.Entry(export_frame, textvariable=self.author_var).grid(
            row=0, column=3, sticky=tk.EW, padx=(4, 0), pady=2
        )

        ttk.Label(export_frame, text="生效季节：").grid(row=1, column=0, sticky=tk.W, pady=2)
        ttk.Combobox(
            export_frame,
            textvariable=self.season_var,
            values=[label for label, _ in SLICER_SEASON_OPTIONS],
            state="readonly",
        ).grid(row=1, column=1, sticky=tk.EW, padx=(4, 10), pady=2)

        ttk.Label(export_frame, text="导出格式：").grid(row=1, column=2, sticky=tk.W, pady=2)
        fmt_box = ttk.Frame(export_frame)
        fmt_box.grid(row=1, column=3, sticky=tk.W, padx=(4, 0), pady=2)
        ttk.Radiobutton(fmt_box, text="AT", value="AT", variable=self.format_var).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Radiobutton(fmt_box, text="CP", value="CP", variable=self.format_var).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Radiobutton(fmt_box, text="AT+CP", value="BOTH", variable=self.format_var).pack(
            side=tk.LEFT
        )

        btn_row = ttk.Frame(export_frame)
        btn_row.grid(row=2, column=0, columnspan=4, sticky=tk.EW, pady=(6, 0))

        self.export_btn = ttk.Button(
            btn_row,
            text="一键导出全部已勾选块",
            command=self.export_selected_slices,
            state=tk.DISABLED,
        )
        self.export_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.open_btn = ttk.Button(
            btn_row,
            text="打开输出文件夹",
            command=self._open_output,
            state=tk.DISABLED,
        )
        self.open_btn.pack(side=tk.LEFT, padx=(0, 8))

        ttk.Button(btn_row, text="更改输出目录...", command=self._choose_output).pack(side=tk.RIGHT)

        # 5. 状态栏
        ttk.Label(self, textvariable=self.status_var, foreground="#4A6572").pack(anchor=tk.W)

    def _on_mousewheel(self, event: tk.Event) -> None:
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_mode_changed(self) -> None:
        if self.mode_var.get() == "craftables_sheet" and self.asset_kind_var.get() != "craftable":
            self.asset_kind_var.set("craftable")
            self.craftable_filter_row.pack(fill=tk.X, pady=(4, 0))
        if self.current_png_path:
            self.reslice_current()

    def _filter_craftable_combos(self) -> None:
        """
        根据顶部搜索框关键词，实时更新所有工艺品卡片的下拉候选项；
        严格保留每张卡片已选中的工艺品（即使当前搜索词不包含它，也绝不清空或改写）。
        """
        query = self.craftable_search_var.get()
        matched = [c.selector_label for c in self.all_craftables if c.matches_query(query)]
        for row in self.row_states:
            if row.target_combo is not None:
                cur = row.target_var.get()
                if cur and cur not in matched:
                    values = [cur] + matched
                else:
                    values = matched if matched else ([cur] if cur else [])
                row.target_combo["values"] = values
                if cur:
                    row.target_var.set(cur)

    def _on_kind_changed(self) -> None:
        """在“建筑 / 家具 / 工艺品”之间切换时，自动调整最顺手的默认参数并刷新预览。"""
        kind = self.asset_kind_var.get()
        if kind == "craftable":
            self.craftable_filter_row.pack(fill=tk.X, pady=(4, 0))
            self.merge_gap_var.set(0)
            if self.mode_var.get() == "houses":
                self.mode_var.set("auto")
            self.status_var.set(
                "已切换为【工艺品（16×32）模式】：可分别指定不同工艺品，或多块选同一个工艺品自动合并多变体/GMCM。"
            )
        elif kind == "furniture":
            self.craftable_filter_row.pack_forget()
            # 家具拼图各件挨得很近，默认用 0 像素间距，并且切回“自动找缝隙”
            self.merge_gap_var.set(0)
            if self.mode_var.get() == "houses":
                self.mode_var.set("auto")
            self.format_var.set("CP")
            self.status_var.set("已切换为【家具模式】：导出将生成 1.6 CP 新增独立家具包（不覆盖原版）。")
        else:
            self.craftable_filter_row.pack_forget()
            self.merge_gap_var.set(2)
            self.status_var.set("已切换为【建筑模式】：可按尺寸匹配原版建筑，导出 AT 或 CP。")

        if self.current_png_path:
            self.reslice_current()

    def _toggle_all(self, checked: bool) -> None:
        for row in self.row_states:
            row.enabled_var.set(checked)

    def _choose_output(self) -> None:
        folder = filedialog.askdirectory(title="请选择输出目录", initialdir=self.output_var.get())
        if folder:
            self.output_var.set(str(Path(folder)))

    def _open_output(self) -> None:
        target = self.last_output_dir or Path(self.output_var.get())
        if target.exists():
            os.startfile(target)

    def _show_empty_placeholder(self, message: str) -> None:
        for widget in self.cards_frame.winfo_children():
            widget.destroy()
        self.row_states.clear()
        self._photo_refs.clear()
        ttk.Label(
            self.cards_frame,
            text=message,
            foreground="#607D8B",
            padding=30,
        ).pack()

    def choose_png(self) -> None:
        initial = str(self.project_root / "samples") if (self.project_root / "samples").is_dir() else str(self.project_root)
        file_path = filedialog.askopenfilename(
            title="请选择一张多建筑 PNG 大图",
            initialdir=initial,
            filetypes=[("PNG 图片", "*.png"), ("所有文件", "*.*")],
        )
        if file_path:
            self.load_png(Path(file_path))

    def load_png(self, path: Path) -> None:
        """载入一张新大图，自动挑选最合适的默认切块模式并立即预览。"""
        if not path.is_file() or path.suffix.lower() != ".png":
            self.status_var.set("提示：请拖入有效的 .png 图片文件！")
            return

        try:
            with Image.open(path) as img:
                w, h = img.size
        except Exception as exc:
            messagebox.showerror("图片读取失败", f"无法打开这张 PNG：{exc}")
            return

        self.current_png_path = path
        self.png_path_var.set(str(path))
        self.mod_name_var.set(path.stem)

        # 自动识别常见原版整图规格：
        # - 272x432：标准 houses 复合图 -> 建筑 + 标准 houses
        # - 宽 128 且高为 32 的整数倍且 >= 64：标准 TileSheets/Craftables 整图 -> 工艺品 + 8 列自动认格
        # - 宽 512 且高 >= 512：常见家具拼图 -> 家具 + 间距 0
        if w == 272 and h == 432:
            self.asset_kind_var.set("building")
            self.craftable_filter_row.pack_forget()
            self.mode_var.set("houses")
        elif w == 128 and h >= 64 and h % 32 == 0:
            self.asset_kind_var.set("craftable")
            self.craftable_filter_row.pack(fill=tk.X, pady=(4, 0))
            self.mode_var.set("craftables_sheet")
        elif w == 512 and h >= 512:
            self.asset_kind_var.set("furniture")
            self.craftable_filter_row.pack_forget()
            self.mode_var.set("auto")
            self.merge_gap_var.set(0)
            self.format_var.set("CP")
        else:
            if self.mode_var.get() == "craftables_sheet":
                self.mode_var.set("auto")
            else:
                self.mode_var.set("auto")

        self.reslice_current()

    def reslice_current(self) -> None:
        """按当前选中的模式和参数重新切分大图，并刷新缩略图卡片列表。"""
        if not self.current_png_path:
            return

        mode = self.mode_var.get()
        detected: list[tuple[DetectedSlice, str | None, bool]] = []
        # 元组格式：(切块对象, 预设建筑显示名或None, 是否为已合并阴影的标准温室)

        try:
            if mode == "houses":
                houses, gh = split_houses_composite(self.current_png_path, self.vanilla_dir)
                coords = [(0, 0, 160, 144), (0, 144, 160, 288), (0, 288, 160, 432), (0, 288, 160, 432)]
                for idx, ((name, im), box) in enumerate(zip(houses, coords), start=1):
                    label = f"{name} (160x144)"
                    detected.append(
                        (
                            DetectedSlice(idx, box, im, im.size[0], im.size[1], label),
                            label,
                            False,
                        )
                    )
                if gh is not None:
                    gh_label = "Greenhouse (240x320)"
                    detected.append(
                        (
                            DetectedSlice(len(detected) + 1, (160, 0, 272, 320), gh, gh.size[0], gh.size[1], gh_label),
                            gh_label,
                            True,
                        )
                    )
            elif mode == "craftables_sheet":
                indexed_slices = slice_craftables_sheet(self.current_png_path)
                for sprite_index, sl in indexed_slices:
                    matched_c = self.craftable_by_index.get(sprite_index)
                    preset = matched_c.selector_label if matched_c else None
                    detected.append((sl, preset, False))
            elif mode == "grid":
                rows = max(1, int(self.grid_rows_var.get()))
                cols = max(1, int(self.grid_cols_var.get()))
                raw_slices = slice_by_grid(
                    self.current_png_path,
                    rows=rows,
                    cols=cols,
                    trim_transparent=self.grid_trim_var.get(),
                )
                for s in raw_slices:
                    detected.append((s, None, False))
            else:
                gap = max(0, int(self.merge_gap_var.get()))
                # 家具/工艺品模式允许更小的小摆件（8px），建筑模式过滤 16px 以下噪点
                min_sz = 8 if self.asset_kind_var.get() in {"furniture", "craftable"} else 16
                raw_slices = slice_by_connected_components(
                    self.current_png_path,
                    merge_gap=gap,
                    min_size=min_sz,
                )
                for s in raw_slices:
                    detected.append((s, None, False))
        except Exception as exc:
            self._show_empty_placeholder(f"切块失败：{exc}")
            self.export_btn.config(state=tk.DISABLED)
            self.status_var.set(f"切块失败：{exc}")
            return

        if not detected:
            self._show_empty_placeholder("没有检测到有效建筑块（可能是整张全透明图，或尝试调小过滤参数）。")
            self.count_label.config(text="切块预览列表（共 0 块）")
            self.export_btn.config(state=tk.DISABLED)
            return

        self._render_cards(detected)
        self.count_label.config(text=f"切块预览列表（共切出 {len(detected)} 块，可取消勾选不需要的块）")
        self.export_btn.config(state=tk.NORMAL)
        self.status_var.set(
            f"切块完成！共识别出 {len(detected)} 块，请确认每块右侧的目标建筑后点击“一键导出”。"
        )

    def _render_cards(self, detected: list[tuple[DetectedSlice, str | None, bool]]) -> None:
        """把切出来的每一块渲染成带清晰像素缩略图的卡片（自动适配建筑模式与家具模式）。"""
        for widget in self.cards_frame.winfo_children():
            widget.destroy()
        self.row_states.clear()
        self._photo_refs.clear()

        kind = self.asset_kind_var.get()
        is_furniture = kind == "furniture"
        is_craftable = kind == "craftable"
        furniture_labels = [label for label, _ in FURNITURE_TYPE_OPTIONS]
        craftable_filtered = [
            c.selector_label
            for c in self.all_craftables
            if c.matches_query(self.craftable_search_var.get())
        ] or self.all_craftable_labels
        base_name = self.mod_name_var.get().strip() or "自定义家具"

        for slice_item, preset_label, is_gh in detected:
            card = ttk.Frame(self.cards_frame, padding=6, relief="groove", borderwidth=1)
            card.pack(fill=tk.X, padx=6, pady=4)

            # 生成最大 68x68 的清晰像素缩略图（NEAREST 保持像素画棱角锐利不糊）
            is_craftable_oversized = False
            if is_craftable:
                aligned_img, is_craftable_oversized, _orig = align_craftable_image(slice_item.image)
                if not is_craftable_oversized:
                    # 16×32 放大 2 倍为 32×64，预览更清晰
                    thumb = aligned_img.resize((32, 64), Image.Resampling.NEAREST)
                else:
                    thumb = slice_item.image.copy()
                    thumb.thumbnail((68, 68), Image.Resampling.NEAREST)
            else:
                thumb = slice_item.image.copy()
                thumb.thumbnail((68, 68), Image.Resampling.NEAREST)
            photo = ImageTk.PhotoImage(thumb)
            self._photo_refs.append(photo)

            thumb_label = tk.Label(
                card,
                image=photo,
                bg="#FDECEC" if is_craftable_oversized else "#E6ECF0",
                width=72,
                height=72,
            )
            thumb_label.pack(side=tk.LEFT, padx=(0, 10))

            # 中间勾选框 + 信息文字
            info_col = ttk.Frame(card)
            info_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

            enabled_var = tk.BooleanVar(value=not is_craftable_oversized)

            if is_craftable:
                header_row = ttk.Frame(info_col)
                header_row.pack(fill=tk.X)
                if is_craftable_oversized:
                    title_text = f"工艺品 #{slice_item.index}   原尺寸：{slice_item.width}×{slice_item.height}"
                    ttk.Checkbutton(header_row, text=title_text, variable=enabled_var).pack(side=tk.LEFT)
                    tk.Label(
                        header_row,
                        text="  ⚠ 超出 16×32！请点右侧「✂ 拆分此块」或取消勾选",
                        fg="#C62828",
                        font=("Microsoft YaHei UI", 9, "bold"),
                    ).pack(side=tk.LEFT)
                else:
                    title_text = (
                        f"工艺品 #{slice_item.index}   原尺寸：{slice_item.width}×{slice_item.height}   "
                        "✓ 自动水平居中、底部踩地对齐 16×32"
                    )
                    ttk.Checkbutton(header_row, text=title_text, variable=enabled_var).pack(side=tk.LEFT)

                ttk.Button(
                    header_row,
                    text="✂ 拆分此块",
                    width=10,
                    command=lambda idx=len(self.row_states): self.split_single_card(idx),
                ).pack(side=tk.RIGHT)
                if is_craftable_oversized:
                    ttk.Button(
                        header_row,
                        text="✂ 裁至 16×32",
                        width=12,
                        command=lambda idx=len(self.row_states): self.crop_single_craftable_card(idx),
                    ).pack(side=tk.RIGHT, padx=(0, 6))

                target_row = ttk.Frame(info_col)
                target_row.pack(fill=tk.X, pady=(6, 0))
                ttk.Label(target_row, text="目标工艺品：").pack(side=tk.LEFT)

                default_c = (
                    preset_label
                    if (preset_label and preset_label in self.craftable_by_label)
                    else (craftable_filtered[0] if craftable_filtered else "")
                )
                target_var = tk.StringVar(value=default_c)
                combo_vals = (
                    [default_c] + craftable_filtered
                    if (default_c and default_c not in craftable_filtered)
                    else craftable_filtered
                )
                c_combo = ttk.Combobox(
                    target_row,
                    textvariable=target_var,
                    values=combo_vals,
                    state="readonly",
                    width=36,
                )
                c_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

                self.row_states.append(
                    SliceRowState(
                        slice_item=slice_item,
                        enabled_var=enabled_var,
                        target_var=target_var,
                        is_composite_greenhouse=False,
                        target_combo=c_combo,
                    )
                )
            elif is_furniture:
                tw, th = calc_tile_size(slice_item.width, slice_item.height)
                title_text = (
                    f"家具 #{slice_item.index}   像素：{slice_item.width}×{slice_item.height}   "
                    f"自动对齐：{tw}×{th} 格（{tw * 16}×{th * 16}px）"
                )
                header_row = ttk.Frame(info_col)
                header_row.pack(fill=tk.X)
                ttk.Checkbutton(header_row, text=title_text, variable=enabled_var).pack(side=tk.LEFT)
                ttk.Button(
                    header_row,
                    text="✂ 拆分此块",
                    width=10,
                    command=lambda idx=len(self.row_states): self.split_single_card(idx),
                ).pack(side=tk.RIGHT)

                edit_row = ttk.Frame(info_col)
                edit_row.pack(fill=tk.X, pady=(6, 0))

                ttk.Label(edit_row, text="名称：").pack(side=tk.LEFT)
                name_var = tk.StringVar(value=f"{base_name} #{slice_item.index}")
                ttk.Entry(edit_row, textvariable=name_var, width=18).pack(
                    side=tk.LEFT, padx=(2, 10)
                )

                ttk.Label(edit_row, text="类别：").pack(side=tk.LEFT)
                default_type = guess_furniture_type_label(slice_item.width, slice_item.height)
                target_var = tk.StringVar(value=default_type)
                ttk.Combobox(
                    edit_row,
                    textvariable=target_var,
                    values=furniture_labels,
                    state="readonly",
                    width=22,
                ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(2, 0))

                self.row_states.append(
                    SliceRowState(
                        slice_item=slice_item,
                        enabled_var=enabled_var,
                        target_var=target_var,
                        furniture_name_var=name_var,
                        is_composite_greenhouse=False,
                    )
                )
            else:
                title_text = (
                    f"块 #{slice_item.index}   尺寸：{slice_item.width}×{slice_item.height}"
                    + ("   （已自动合并 1.6 温室阴影）" if is_gh else "")
                )
                header_row = ttk.Frame(info_col)
                header_row.pack(fill=tk.X)
                ttk.Checkbutton(header_row, text=title_text, variable=enabled_var).pack(side=tk.LEFT)
                ttk.Button(
                    header_row,
                    text="✂ 拆分此块",
                    width=10,
                    command=lambda idx=len(self.row_states): self.split_single_card(idx),
                ).pack(side=tk.RIGHT)

                # 按切块宽高把最匹配的原版建筑排到最前面
                ranked = rank_buildings_by_size(slice_item.width, slice_item.height, self.all_buildings)
                ranked_labels = [b.display_label for b in ranked]
                default_label = (
                    preset_label
                    if (preset_label and preset_label in self.building_by_label)
                    else ranked_labels[0]
                )

                target_row = ttk.Frame(info_col)
                target_row.pack(fill=tk.X, pady=(6, 0))
                ttk.Label(target_row, text="目标建筑：").pack(side=tk.LEFT)

                target_var = tk.StringVar(value=default_label)
                ttk.Combobox(
                    target_row,
                    textvariable=target_var,
                    values=ranked_labels,
                    state="readonly",
                    width=28,
                ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

                self.row_states.append(
                    SliceRowState(
                        slice_item=slice_item,
                        enabled_var=enabled_var,
                        target_var=target_var,
                        is_composite_greenhouse=is_gh,
                    )
                )

        # 滚动回顶部
        self.canvas.yview_moveto(0)

    def split_single_card(self, row_index: int) -> None:
        """
        弹出小窗口，把某一张粘连在一起的卡片按“行 × 列”再细分成多张独立卡片，
        并且保留其他卡片里用户已经填好的名称、类别和勾选状态！
        """
        if not (0 <= row_index < len(self.row_states)):
            return

        target_row = self.row_states[row_index]
        src_slice = target_row.slice_item

        # 弹窗询问横纵各拆几份（工艺品按 16px 猜列数，家具/建筑按 32px 猜列数）
        if self.asset_kind_var.get() == "craftable" and src_slice.width >= 32 and src_slice.width % 16 == 0:
            default_cols = src_slice.width // 16
        else:
            default_cols = src_slice.width // 32 if (src_slice.width >= 64 and src_slice.width % 32 == 0) else 2
        dialog = tk.Toplevel(self)
        dialog.title(f"拆分块 #{src_slice.index}")
        dialog.resizable(False, False)
        dialog.transient(self.winfo_toplevel())
        dialog.grab_set()

        body = ttk.Frame(dialog, padding=14)
        body.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            body,
            text=f"当前块尺寸：{src_slice.width} × {src_slice.height} 像素",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(anchor=tk.W, pady=(0, 8))

        input_row = ttk.Frame(body)
        input_row.pack(fill=tk.X, pady=(0, 10))

        cols_var = tk.IntVar(value=max(2, default_cols))
        rows_var = tk.IntVar(value=1)

        ttk.Label(input_row, text="横向拆成（列）：").pack(side=tk.LEFT)
        ttk.Spinbox(input_row, from_=1, to=20, width=4, textvariable=cols_var).pack(
            side=tk.LEFT, padx=(2, 12)
        )
        ttk.Label(input_row, text="纵向拆成（行）：").pack(side=tk.LEFT)
        ttk.Spinbox(input_row, from_=1, to=20, width=4, textvariable=rows_var).pack(
            side=tk.LEFT, padx=(2, 0)
        )

        ttk.Label(
            body,
            text="例如：96×46 的三连家具，选“横向拆成 3 列，纵向 1 行”即可完美分开！",
            foreground="#546E7A",
        ).pack(anchor=tk.W, pady=(0, 10))

        def do_split() -> None:
            try:
                cols = max(1, int(cols_var.get()))
                rows = max(1, int(rows_var.get()))
                if rows == 1 and cols == 1:
                    messagebox.showinfo("提示", "1 行 × 1 列不会产生拆分，请把行或列改成大于 1。", parent=dialog)
                    return
                sub_slices = slice_by_grid(src_slice.image, rows=rows, cols=cols, trim_transparent=True)
            except Exception as exc:
                messagebox.showerror("拆分失败", str(exc), parent=dialog)
                return

            if not sub_slices:
                messagebox.showwarning("提示", "拆分后没有检测到有效像素。", parent=dialog)
                return

            dialog.destroy()
            self._replace_card_with_sub_slices(row_index, sub_slices)

        btn_bar = ttk.Frame(body)
        btn_bar.pack(fill=tk.X)
        ttk.Button(btn_bar, text="确认拆分", command=do_split).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(btn_bar, text="取消", command=dialog.destroy).pack(side=tk.RIGHT)

    def _replace_card_with_sub_slices(
        self,
        row_index: int,
        sub_slices: list[DetectedSlice],
    ) -> None:
        """把 row_index 处的粘连卡片替换成拆分出的多张子卡片，并完整保留其他卡片的编辑状态。"""
        # 1. 先保存旧列表里每一项的状态快照
        snapshots: list[tuple[DetectedSlice, bool, str | None, str | None, bool]] = []
        for idx, state in enumerate(self.row_states):
            if idx == row_index:
                for sub in sub_slices:
                    snapshots.append((sub, True, None, None, False))
            else:
                snapshots.append(
                    (
                        state.slice_item,
                        state.enabled_var.get(),
                        state.target_var.get(),
                        state.furniture_name_var.get() if state.furniture_name_var else None,
                        state.is_composite_greenhouse,
                    )
                )

        # 2. 重新编号 1..N 并渲染卡片
        rebuilt: list[tuple[DetectedSlice, str | None, bool]] = []
        for new_idx, (sl, _en, preset_target, _fname, is_gh) in enumerate(snapshots, start=1):
            sl.index = new_idx
            rebuilt.append((sl, preset_target, is_gh))

        self._render_cards(rebuilt)

        # 3. 恢复其他卡片原有的勾选、名称和类别
        for state, (_sl, old_enabled, old_target, old_name, _is_gh) in zip(self.row_states, snapshots):
            state.enabled_var.set(old_enabled)
            if old_target:
                state.target_var.set(old_target)
            if old_name and state.furniture_name_var is not None:
                state.furniture_name_var.set(old_name)

        self.count_label.config(
            text=f"切块预览列表（共 {len(self.row_states)} 块，已将粘连块成功拆分为 {len(sub_slices)} 块）"
        )
        self.status_var.set(f"拆分成功！现在共有 {len(self.row_states)} 个独立素材块。")

    def crop_single_craftable_card(self, row_index: int) -> None:
        """
        将略微超限的工艺品单块（如 15×33）以“水平居中、底部踩地保留”的方式裁为标准 16×32，
        自动消除红字告警并勾选该块，同时保留其他所有卡片的编辑状态。
        """
        if not (0 <= row_index < len(self.row_states)):
            return

        snapshots: list[tuple[DetectedSlice, bool, str | None, str | None, bool]] = []
        for idx, state in enumerate(self.row_states):
            if idx == row_index:
                cropped_img = crop_craftable_to_16x32(state.slice_item.image)
                updated_slice = DetectedSlice(
                    index=state.slice_item.index,
                    box=state.slice_item.box,
                    image=cropped_img,
                    width=16,
                    height=32,
                    suggested_label=state.slice_item.suggested_label,
                )
                snapshots.append(
                    (updated_slice, True, state.target_var.get(), None, False)
                )
            else:
                snapshots.append(
                    (
                        state.slice_item,
                        state.enabled_var.get(),
                        state.target_var.get(),
                        state.furniture_name_var.get() if state.furniture_name_var else None,
                        state.is_composite_greenhouse,
                    )
                )

        rebuilt: list[tuple[DetectedSlice, str | None, bool]] = [
            (sl, preset_target, is_gh) for sl, _en, preset_target, _fn, is_gh in snapshots
        ]
        self._render_cards(rebuilt)

        for state, (_sl, old_enabled, old_target, old_name, _is_gh) in zip(self.row_states, snapshots):
            state.enabled_var.set(old_enabled)
            if old_target:
                state.target_var.set(old_target)
            if old_name and state.furniture_name_var is not None:
                state.furniture_name_var.set(old_name)

        self.status_var.set(f"已将块 #{row_index + 1} 以居中踩地方式裁至标准 16×32 并自动勾选！")

    def export_selected_slices(self) -> None:
        """把所有勾选的块一键打包（建筑模式导出 AT/CP，家具模式导出 1.6 CP 独立家具包）。"""
        selected_rows = [r for r in self.row_states if r.enabled_var.get()]
        if not selected_rows:
            messagebox.showwarning("没有勾选任何块", "请至少勾选 1 个要导出的素材块！")
            return

        mod_name = self.mod_name_var.get().strip() or (
            self.current_png_path.stem if self.current_png_path else "SlicedPack"
        )
        author = self.author_var.get().strip() or "Player"
        output_root = Path(self.output_var.get())

        # 分支 0：工艺品（16×32）模式 -> 导出 AT 8.1.1 和/或 CP 1.6（严格 EditImage + ToArea，同工艺品自动合并多变体/GMCM）
        if self.asset_kind_var.get() == "craftable":
            fmt = self.format_var.get()
            seasons = dict(SLICER_SEASON_OPTIONS).get(self.season_var.get(), [])
            pack_items: list[CraftablePackItem] = []
            for row in selected_rows:
                craftable = self.craftable_by_label.get(row.target_var.get())
                if not craftable:
                    continue
                pack_items.append(
                    CraftablePackItem(
                        craftable=craftable,
                        source_image=row.slice_item.image,
                        style_name=f"Slice{row.slice_item.index}",
                    )
                )

            if not pack_items:
                messagebox.showwarning("未指定工艺品", "请先为勾选的切块选择对应的 1.6 原版工艺品！")
                return

            oversized = inspect_craftable_images(pack_items)
            if oversized:
                over_lines = "\n".join(f"  - {n}：{ow}×{oh}" for n, ow, oh in oversized)
                messagebox.showerror(
                    "存在超出 16×32 的切块",
                    f"以下已勾选切块超出标准工艺品尺寸 16×32，为避免静默裁剪毁图已中止导出：\n\n{over_lines}\n\n"
                    "请先点击对应卡片的「✂ 拆分此块」细分，或取消勾选后再导出。",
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
                messagebox.showerror("导出失败", f"生成工艺品模组时出错：{exc}")
                self.status_var.set(f"导出失败：{exc}")
                return

            created_dirs = [d for d in (res.at_dir, res.cp_dir) if d is not None]
            if created_dirs:
                self.last_output_dir = created_dirs[0]
                self.open_btn.config(state=tk.NORMAL)
                self.status_var.set(
                    f"工艺品批量导出成功！已打包 {res.total_items} 个切块（涵盖 {res.unique_craftables} 种工艺品）。"
                )
                warn_note = (
                    "\n\n特殊项提醒：\n" + "\n".join(res.craftable_warnings)
                    if res.craftable_warnings
                    else ""
                )
                messagebox.showinfo(
                    "工艺品导出成功",
                    f"成功打包 {res.total_items} 个工艺品切块（共 {res.unique_craftables} 种原版工艺品）！\n\n"
                    + "\n".join(f"已生成：{d}" for d in created_dirs)
                    + warn_note,
                )
            return

        # 分支 1：家具模式 -> 生成 1.6 CP 新增独立家具包（直接适配 Happy Home Designer）
        if self.asset_kind_var.get() == "furniture":
            type_map = dict(FURNITURE_TYPE_OPTIONS)
            furniture_items: list[CPFurnitureItem] = []
            for row in selected_rows:
                display_name = (
                    row.furniture_name_var.get().strip()
                    if row.furniture_name_var
                    else f"{mod_name} #{row.slice_item.index}"
                )
                ftype = type_map.get(row.target_var.get(), "decor")
                furniture_items.append(
                    CPFurnitureItem(
                        display_name=display_name,
                        furniture_type=ftype,
                        image=row.slice_item.image,
                    )
                )
            try:
                cp_dir = write_cp_furniture_pack(
                    mod_name=mod_name,
                    items=furniture_items,
                    output_root=output_root,
                    author=author,
                )
            except Exception as exc:
                messagebox.showerror("导出失败", f"生成 CP 独立家具包时出错：{exc}")
                self.status_var.set(f"导出失败：{exc}")
                return

            self.last_output_dir = cp_dir
            self.open_btn.config(state=tk.NORMAL)
            self.status_var.set(
                f"家具包生成成功！共打包 {len(furniture_items)} 件独立家具（直接兼容 Happy Home Designer）。"
            )
            messagebox.showinfo(
                "家具包生成成功",
                f"成功生成 1.6 CP 独立家具包（共 {len(furniture_items)} 件家具）！\n\n"
                f"输出目录：\n{cp_dir}\n\n"
                "提示：直接复制到游戏 Mods/ 文件夹，打开 Happy Home Designer 或家具目录就能看到它们！",
            )
            return

        # 分支 2：建筑模式 -> 导出 AT / CP
        fmt = self.format_var.get()
        seasons = dict(SLICER_SEASON_OPTIONS).get(self.season_var.get(), [])

        # 按目标建筑整理 AT 变体（如果两块选了同一个建筑，自动合并成同一个 AT 目录下的多变体！）
        at_grouped: dict[str, ATTextureEntry] = {}
        building_slices: list[tuple[object, Image.Image, int]] = []

        for row in selected_rows:
            building = self.building_by_label.get(row.target_var.get())
            if not building:
                continue

            # 自动按“水平居中 + 底部踩地”对齐到原版建筑的标准画布尺寸
            ready_img = fit_slice_to_canvas(row.slice_item.image, building.width, building.height)

            if building.item_name not in at_grouped:
                at_grouped[building.item_name] = ATTextureEntry(
                    at_type="Building",
                    item_name=building.item_name,
                    texture_width=building.width,
                    texture_height=building.height,
                    seasons=list(seasons),
                    source_images=[ready_img],
                    has_paint_mask=building.has_paint_mask,
                )
            else:
                at_grouped[building.item_name].source_images.append(ready_img)

            building_slices.append((building, ready_img, row.slice_item.index))

        cp_entries, cp_config_schema = build_building_cp_entries_and_config(
            building_slices=building_slices,
            seasons=seasons,
        )

        created_dirs: list[Path] = []
        try:
            if fmt in {"AT", "BOTH"} and at_grouped:
                safe_author = "".join(ch for ch in author if ch.isalnum()) or "Player"
                safe_mod = "".join(ch for ch in mod_name if ch.isalnum()) or "SlicedBuildings"
                fake_manifest = ModManifest(
                    name=mod_name,
                    author=author,
                    version="1.0.0",
                    description="Multi-building AT pack generated by Auto Slicer.",
                    unique_id=f"{safe_author}.{safe_mod}",
                    content_pack_for="Pathoschild.ContentPatcher",
                )
                at_dir = write_at_pack(
                    cp_manifest=fake_manifest,
                    source_folder_name=mod_name,
                    entries=list(at_grouped.values()),
                    output_root=output_root,
                    at_min_version=DEFAULT_AT_MIN_VERSION,
                )
                created_dirs.append(at_dir)

            if fmt in {"CP", "BOTH"} and cp_entries:
                cp_dir = write_cp_pack(
                    mod_name=mod_name,
                    entries=cp_entries,
                    output_root=output_root,
                    author=author,
                    description="Multi-building CP pack generated by Auto Slicer.",
                    config_schema=cp_config_schema,
                )
                created_dirs.append(cp_dir)
        except Exception as exc:
            messagebox.showerror("导出失败", f"生成模组时出错：{exc}")
            self.status_var.set(f"导出失败：{exc}")
            return

        if created_dirs:
            self.last_output_dir = created_dirs[0]
            self.open_btn.config(state=tk.NORMAL)
            self.status_var.set(
                f"批量导出成功！已把 {len(selected_rows)} 个建筑块打包到 {len(created_dirs)} 个模组中。"
            )
            messagebox.showinfo(
                "导出成功",
                f"成功导出 {len(selected_rows)} 个建筑块！\n\n"
                + "\n".join(f"已生成：{d}" for d in created_dirs),
            )
