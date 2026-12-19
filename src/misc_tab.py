"""
模块 H.3：第 5 标签页【杂项 PNG 一键转 CP】双子页可视化工作台

内部包含 2 个紧凑子标签页（内嵌 ttk.Notebook）：
1. 子页 1【散图 / 多图转 CP】：
   - 9 大杂项分类（区分【局部安全 EditImage】与【整图 Load】）+ 保留已选项的实时搜索框；
   - 支持单图/框选多图/拖文件夹，并提供「+ 追加 PNG」按钮与「拖入图片时追加到当前列表（用于多配色 GMCM）」勾选框；
   - 农田生长作物（128×32）自动左对齐踩地，其余 16×16 局部图水平居中踩地，超限严格红字拦截；
   - 选中世界地图 / UI / 户外地砖时立刻显示醒目红字覆盖风险提醒并同步写入 转换报告.txt。
2. 子页 2【大图切块 / 原版整图批量转 CP】：
   - 挂载 MiscSlicerTab（原版整图自动对比认格 + 非标拼图自动/网格切块 + 缩略图卡片 + 同目标自动 GMCM）。
"""

from __future__ import annotations

import os
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from PIL import Image

from src.misc_catalog import (
    HIGH_RISK_OVERWRITE_WARNING,
    MiscCategoryData,
    MiscTargetInfo,
    MiscVanillaCatalog,
    filter_target_labels,
)
from src.misc_cp_packager import (
    build_misc_cp_pack,
    inspect_misc_images,
    is_left_aligned_target,
)
from src.misc_slicer_tab import MiscSlicerTab

MISC_SEASON_OPTIONS: list[tuple[str, list[str]]] = [
    ("全季节（四季通用）", []),
    ("Spring（春季）", ["Spring"]),
    ("Summer（夏季）", ["Summer"]),
    ("Fall（秋季）", ["Fall"]),
    ("Winter（冬季）", ["Winter"]),
]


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


def _merge_unique_png_paths(existing: list[Path], incoming: list[Path]) -> list[Path]:
    """按规范路径（忽略大小写）追加去重并保持原有顺序。"""
    merged: list[Path] = []
    seen: set[str] = set()
    for p in list(existing) + list(incoming):
        try:
            key = str(p.resolve()).lower()
        except Exception:
            key = str(p).lower()
        if key not in seen:
            seen.add(key)
            merged.append(p)
    return merged


class MiscCPTab(ttk.Frame):
    """第 5 标签页：杂项 PNG 一键转 CP（双子页：散图/多图 + 大图切块/原版整图批量）。"""

    def __init__(
        self,
        parent: ttk.Notebook,
        vanilla_dir: Path,
        default_output_dir: Path,
        project_root: Path,
    ) -> None:
        super().__init__(parent, padding=6)
        self.vanilla_dir = Path(vanilla_dir)
        self.default_output_dir = Path(default_output_dir)
        self.project_root = Path(project_root)

        # 只读扫描本地 vanilla/ 资产与 1.6 数据表（双子页共享同一份词典，零重复开销）
        self.catalog = MiscVanillaCatalog(self.vanilla_dir)
        self.categories: list[MiscCategoryData] = self.catalog.list_categories()
        self.category_by_display: dict[str, MiscCategoryData] = {}
        self.category_display_labels: list[str] = []
        for cat in self.categories:
            count_tag = f"{len(cat.items)} 项" if cat.available else "暂不可用"
            label = f"{cat.title}  [{count_tag}]"
            self.category_display_labels.append(label)
            self.category_by_display[label] = cat

        # 子页 1 状态变量
        self.selected_png_paths: list[Path] = []
        self.last_output_dir: Path | None = None
        self.current_category: MiscCategoryData = self.categories[0]
        self.current_target_by_label: dict[str, MiscTargetInfo] = {}

        self.category_var = tk.StringVar(value=self.category_display_labels[0])
        self.search_var = tk.StringVar(value="")
        self.target_var = tk.StringVar(value="")
        self.png_path_var = tk.StringVar(value="（尚未选择 PNG 图片或多图文件夹）")
        self.append_on_drop_var = tk.BooleanVar(value=False)
        self.season_var = tk.StringVar(value="全季节（四季通用）")
        self.mod_name_var = tk.StringVar(value="")
        self.author_var = tk.StringVar(value="Player")
        self.output_var = tk.StringVar(value=str(self.default_output_dir))
        self.target_detail_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(
            value="提示：在本页直接拖入 1 张 / 多张 PNG 或纯 PNG 文件夹即可打包为 1.6 CP（多图自动生成 GMCM 选款）"
        )

        self._build_ui()
        self._apply_category(self.current_category)

    # =========================================================================
    # 双子页界面构建
    # =========================================================================
    def _build_ui(self) -> None:
        self.sub_notebook = ttk.Notebook(self)
        self.sub_notebook.pack(fill=tk.BOTH, expand=True)

        # 子页 1：散图 / 多图转 CP
        self.subtab_single = ttk.Frame(self.sub_notebook, padding=8)
        self.sub_notebook.add(self.subtab_single, text="  散图 / 多图转 CP  ")
        self._build_single_subtab(self.subtab_single)

        # 子页 2：大图切块 / 原版整图批量转 CP
        self.subtab_slicer = MiscSlicerTab(
            self.sub_notebook,
            catalog=self.catalog,
            vanilla_dir=self.vanilla_dir,
            default_output_dir=self.default_output_dir,
            project_root=self.project_root,
        )
        self.sub_notebook.add(self.subtab_slicer, text="  大图切块 / 原版整图批量转 CP  ")

    def _build_single_subtab(self, parent: ttk.Frame) -> None:
        # 1. 顶部选择区：分类 + 实时搜索 + 目标条目
        top_box = ttk.LabelFrame(parent, text="1. 选择杂项分类与原版目标（基于本地 vanilla/ 实时读取）", padding=6)
        top_box.pack(fill=tk.X, pady=(0, 5))
        top_box.columnconfigure(1, weight=1)

        ttk.Label(top_box, text="杂项分类：").grid(row=0, column=0, sticky=tk.W, pady=2)
        self.category_combo = ttk.Combobox(
            top_box,
            textvariable=self.category_var,
            values=self.category_display_labels,
            state="readonly",
        )
        self.category_combo.grid(row=0, column=1, columnspan=2, sticky=tk.EW, padx=(4, 0), pady=2)
        self.category_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_category_selected())

        ttk.Label(top_box, text="搜索目标：").grid(row=1, column=0, sticky=tk.W, pady=2)
        search_row = ttk.Frame(top_box)
        search_row.grid(row=1, column=1, columnspan=2, sticky=tk.EW, padx=(4, 0), pady=2)
        search_row.columnconfigure(0, weight=1)
        search_row.columnconfigure(2, weight=2)

        self.search_entry = ttk.Entry(search_row, textvariable=self.search_var, width=20)
        self.search_entry.grid(row=0, column=0, sticky=tk.EW, padx=(0, 6))
        self.search_var.trace_add("write", lambda *_: self._on_search_changed())

        ttk.Label(search_row, text="目标项：").grid(row=0, column=1, sticky=tk.W, padx=(0, 4))
        self.target_combo = ttk.Combobox(
            search_row,
            textvariable=self.target_var,
            values=[],
            state="readonly",
            width=36,
        )
        self.target_combo.grid(row=0, column=2, sticky=tk.EW)
        self.target_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_target_selected())

        ttk.Label(
            top_box,
            textvariable=self.target_detail_var,
            foreground="#2C5282",
        ).grid(row=2, column=0, columnspan=3, sticky=tk.W, pady=(3, 0))

        # 2. 动态告警横幅区（缺文件提示 / 高危整图覆盖红字提醒 / 局部尺寸超限红字拦截）
        self.notice_banner = tk.Label(
            parent,
            text="",
            font=("Microsoft YaHei UI", 9),
            bg="#FFF8E6",
            fg="#8A5300",
            relief="solid",
            bd=1,
            justify=tk.LEFT,
            anchor="w",
            padx=8,
            pady=3,
            wraplength=690,
        )
        self.risk_banner = tk.Label(
            parent,
            text=HIGH_RISK_OVERWRITE_WARNING,
            font=("Microsoft YaHei UI", 9, "bold"),
            bg="#FDECEC",
            fg="#B71C1C",
            relief="solid",
            bd=1,
            justify=tk.LEFT,
            anchor="w",
            padx=8,
            pady=4,
            wraplength=690,
        )
        self.oversize_banner = tk.Label(
            parent,
            text="",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg="#FDECEC",
            fg="#B71C1C",
            relief="solid",
            bd=1,
            justify=tk.LEFT,
            anchor="w",
            padx=8,
            pady=4,
            wraplength=690,
        )

        # 3. 拖入区 + PNG 选择
        self.drop_zone = tk.Label(
            parent,
            text="把 1 张 / 多张 .png 图片，或纯 PNG 文件夹直接拖到这里（当前停在本页不会跳回第 3 页）\n"
            "多张同目标 PNG 自动生成 GMCM 下拉选款菜单（含 Vanilla 还原项）",
            font=("Microsoft YaHei UI", 9),
            bg="#F3F7FA",
            fg="#2C3E50",
            relief="ridge",
            bd=2,
            height=3,
            cursor="hand2",
        )
        self.drop_zone.pack(fill=tk.X, pady=(0, 5))
        self.drop_zone.bind("<Button-1>", lambda _e: self.choose_png_files())

        # 4. 打包参数表单
        form = ttk.Frame(parent)
        form.pack(fill=tk.X, pady=(0, 4))
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="PNG 来源：").grid(row=0, column=0, sticky=tk.W, pady=2)
        ttk.Entry(form, textvariable=self.png_path_var, state="readonly").grid(
            row=0, column=1, sticky=tk.EW, padx=(4, 6), pady=2
        )
        pick_btns = ttk.Frame(form)
        pick_btns.grid(row=0, column=2, pady=2)
        ttk.Button(pick_btns, text="选 PNG...", command=self.choose_png_files).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(pick_btns, text="+ 追加 PNG", command=self.append_png_files).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(pick_btns, text="选文件夹...", command=self.choose_png_folder).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(pick_btns, text="清空", command=self.clear_selected_pngs).pack(side=tk.LEFT)

        ttk.Checkbutton(
            form,
            text="拖入图片时追加到当前列表（用于多配色 GMCM，自动去重）",
            variable=self.append_on_drop_var,
        ).grid(row=1, column=1, columnspan=2, sticky=tk.W, padx=(4, 0), pady=(0, 2))

        ttk.Label(form, text="生效季节：").grid(row=2, column=0, sticky=tk.W, pady=2)
        season_name_row = ttk.Frame(form)
        season_name_row.grid(row=2, column=1, columnspan=2, sticky=tk.EW, padx=(4, 0), pady=2)
        season_name_row.columnconfigure(0, weight=1)
        season_name_row.columnconfigure(2, weight=2)
        season_name_row.columnconfigure(4, weight=1)

        ttk.Combobox(
            season_name_row,
            textvariable=self.season_var,
            values=[label for label, _ in MISC_SEASON_OPTIONS],
            state="readonly",
            width=18,
        ).grid(row=0, column=0, sticky=tk.EW, padx=(0, 8))
        ttk.Label(season_name_row, text="Mod 名称：").grid(row=0, column=1, sticky=tk.W)
        ttk.Entry(season_name_row, textvariable=self.mod_name_var).grid(
            row=0, column=2, sticky=tk.EW, padx=(4, 8)
        )
        ttk.Label(season_name_row, text="作者：").grid(row=0, column=3, sticky=tk.W)
        ttk.Entry(season_name_row, textvariable=self.author_var, width=10).grid(
            row=0, column=4, sticky=tk.EW, padx=(4, 0)
        )

        ttk.Label(form, text="输出目录：").grid(row=3, column=0, sticky=tk.W, pady=2)
        ttk.Entry(form, textvariable=self.output_var, state="readonly").grid(
            row=3, column=1, sticky=tk.EW, padx=(4, 6), pady=2
        )
        ttk.Button(form, text="更改目录...", command=self._choose_output_dir).grid(
            row=3, column=2, sticky=tk.EW, pady=2
        )

        # 5. 操作按钮栏
        btn_bar = ttk.Frame(parent)
        btn_bar.pack(fill=tk.X, pady=(2, 4))

        self.gen_btn = ttk.Button(
            btn_bar, text="一键生成 CP 模组", command=self.run_generate, state=tk.DISABLED
        )
        self.gen_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.open_btn = ttk.Button(
            btn_bar, text="打开输出文件夹", command=self._open_output_dir, state=tk.DISABLED
        )
        self.open_btn.pack(side=tk.LEFT)

        # 6. 生成报告输出框 + 底部状态栏
        self.result_box = scrolledtext.ScrolledText(
            parent, font=("Consolas", 9), wrap=tk.WORD, height=5, state=tk.DISABLED
        )
        self.result_box.pack(fill=tk.BOTH, expand=True, pady=(0, 3))
        self._write_result(
            "准备就绪。选择上方杂项分类与原版目标，拖入 1 张或多张 PNG 图片后点击“一键生成 CP 模组”。\n"
            "• 安全局部替换类：严格生成 Action=EditImage + 精确 ToArea（绝不 Load 覆盖整张图集）。\n"
            "• 整图替换类：生成 Action=Load，世界地图 / UI / 户外地砖将自动附加高冲突风险提醒。"
        )

        ttk.Label(parent, textvariable=self.status_var, foreground="#4A6572").pack(anchor=tk.W)

    # =========================================================================
    # 分类 / 搜索 / 目标切换逻辑（子页 1）
    # =========================================================================
    def _on_category_selected(self) -> None:
        cat = self.category_by_display.get(self.category_var.get())
        if cat is None:
            return
        self._apply_category(cat)

    def _apply_category(self, cat: MiscCategoryData) -> None:
        self.current_category = cat
        self.current_target_by_label = {t.selector_label: t for t in cat.items}

        self.search_var.set("")
        labels = [t.selector_label for t in cat.items]

        if cat.available:
            self.target_combo.config(state="readonly", values=labels)
            self.target_var.set(labels[0])
        else:
            self.target_combo.config(state="disabled", values=[cat.unavailable_message])
            self.target_var.set(cat.unavailable_message)

        self._refresh_banners_and_state()

    def _on_search_changed(self) -> None:
        """实时搜索：严格保留当前已选项，绝不因搜索词不匹配冲掉当前选中项。"""
        if not self.current_category.available:
            return
        values, keep_val = filter_target_labels(
            items=self.current_category.items,
            query=self.search_var.get(),
            current_label=self.target_var.get(),
        )
        self.target_combo["values"] = values
        self.target_var.set(keep_val)

    def _on_target_selected(self) -> None:
        self._refresh_banners_and_state()

    def get_selected_target(self) -> MiscTargetInfo | None:
        if not self.current_category.available:
            return None
        return self.current_target_by_label.get(self.target_var.get())

    def _refresh_banners_and_state(self) -> None:
        cat = self.current_category
        target = self.get_selected_target()

        for banner in (self.notice_banner, self.risk_banner, self.oversize_banner):
            banner.pack_forget()

        if cat.notice:
            if not cat.available:
                self.notice_banner.config(bg="#FDECEC", fg="#B71C1C", text=cat.notice)
            else:
                self.notice_banner.config(bg="#FFF8E6", fg="#8A5300", text=cat.notice)
            self.notice_banner.pack(before=self.drop_zone, fill=tk.X, pady=(0, 4))

        if cat.high_risk:
            self.risk_banner.pack(before=self.drop_zone, fill=tk.X, pady=(0, 4))

        if target is None:
            self.target_detail_var.set(cat.unavailable_message)
            self.gen_btn.config(state=tk.DISABLED)
            return

        if target.mode == "edit_image" and target.to_area is not None:
            x, y, w, h = target.to_area
            align_note = "左对齐踩地" if is_left_aligned_target(target) else "居中踩地"
            self.target_detail_var.set(
                f"Target: {target.cp_target} | Action: EditImage ({align_note}) | "
                f"ToArea: X={x}, Y={y}, {w}×{h} | 允许最大尺寸：{w}×{h}"
            )
        else:
            risk_tag = "【高冲突风险整图覆盖】" if target.high_risk else "整图替换"
            self.target_detail_var.set(
                f"Target: {target.cp_target} | Action: Load ({risk_tag}) | 原版参考尺寸：{target.width}×{target.height}"
            )

        if not self.selected_png_paths:
            self.drop_zone.config(
                text="把 1 张 / 多张 .png 图片，或纯 PNG 文件夹直接拖到这里（当前停在本页不会跳回第 3 页）\n"
                "多张同目标 PNG 自动生成 GMCM 下拉选款菜单（含 Vanilla 还原项）",
                bg="#F3F7FA",
            )
            self.gen_btn.config(state=tk.DISABLED)
            return

        inspections = inspect_misc_images(
            target, [(p.name, p) for p in self.selected_png_paths]
        )
        oversized = [ins for ins in inspections if ins.oversized]
        padded = [ins for ins in inspections if ins.padded_to_canvas]
        mismatched = [ins for ins in inspections if ins.size_mismatch_load]

        first_size = inspections[0].original_size
        count = len(inspections)

        if oversized:
            detail = "、".join(
                f"{ins.style_name}({ins.original_size[0]}×{ins.original_size[1]})"
                for ins in oversized[:4]
            )
            msg = (
                f"⚠ 尺寸超限拦截（禁止静默裁剪毁图）：{detail} 超出目标标准格 "
                f"{target.width}×{target.height}，请先将图片调整至 ≤ {target.width}×{target.height} 后再导出！"
            )
            self.oversize_banner.config(text=msg)
            self.oversize_banner.pack(before=self.drop_zone, fill=tk.X, pady=(0, 4))
            self.drop_zone.config(
                text=f"已载入 {count} 张 PNG（首图 {first_size[0]}×{first_size[1]}）\n{msg}",
                bg="#FDECEC",
            )
            self.status_var.set(msg)
            self.gen_btn.config(state=tk.NORMAL)
            return

        if target.mode == "edit_image":
            if padded:
                align_desc = (
                    "左对齐、底部踩地" if is_left_aligned_target(target) else "水平居中、底部踩地"
                )
                hint = (
                    f"尺寸合规：小于 {target.width}×{target.height} 的图片将自动{align_desc}贴入标准画布（不拉伸）"
                )
            else:
                hint = f"尺寸正好匹配 {target.width}×{target.height}（EditImage 安全局部补丁）"
            bg_color = "#EAF7EE"
        else:
            if mismatched:
                diff_text = "、".join(
                    f"{ins.style_name}({ins.original_size[0]}×{ins.original_size[1]})"
                    for ins in mismatched[:3]
                )
                hint = f"提醒：输入尺寸 {diff_text} 与原版 {target.width}×{target.height} 不同，请确认对齐效果"
                bg_color = "#FFF8E6"
            else:
                hint = f"尺寸与原版 {target.width}×{target.height} 完全一致（Action=Load）"
                bg_color = "#EAF7EE"

        if count > 1:
            hint += f" | 共 {count} 款将自动生成 GMCM 菜单（含 Vanilla）"

        self.drop_zone.config(
            text=f"已载入 {count} 张 PNG（首图 {first_size[0]}×{first_size[1]}）\n{hint}",
            bg=bg_color,
        )
        self.status_var.set(hint)
        self.gen_btn.config(state=tk.NORMAL)

    # =========================================================================
    # PNG 载入、追加与双子页拖拽路由
    # =========================================================================
    def load_dropped_pngs(
        self,
        png_paths: list[Path],
        suggested_mod_name: str | None = None,
    ) -> None:
        """
        供主窗口 _on_files_dropped 在停留在第 5 页时直接派发 PNG / 纯 PNG 文件夹：
        - 停留在「子页 2（大图切块 / 原版整图）」时，直接将单张大图载入 MiscSlicerTab 预览；
        - 停留在「子页 1（散图 / 多图）」时，按勾选状态替换或追加到当前列表。
        """
        valid = [p for p in png_paths if p.is_file() and p.suffix.lower() == ".png"]
        if not valid:
            self.status_var.set("提示：未检测到有效的 .png 图片文件。")
            return

        if self.sub_notebook.select() == str(self.subtab_slicer):
            self.subtab_slicer.load_png(valid[0])
            if len(valid) > 1:
                self.subtab_slicer.status_var.set(
                    f"已载入首张大图 {valid[0].name} 进行切块/认格（如需一次拖入多张散图做 GMCM，请切回「散图 / 多图转 CP」子页）。"
                )
            return

        append_mode = bool(self.append_on_drop_var.get()) and bool(self.selected_png_paths)
        self._apply_single_pngs(valid, append=append_mode, suggested_mod_name=suggested_mod_name)

    def _apply_single_pngs(
        self,
        valid_pngs: list[Path],
        append: bool = False,
        suggested_mod_name: str | None = None,
    ) -> None:
        try:
            with Image.open(valid_pngs[0]) as img:
                _ = img.size
        except Exception as exc:
            messagebox.showerror("图片读取失败", f"无法读取 PNG 图片：{exc}")
            return

        if append:
            final_list = _merge_unique_png_paths(self.selected_png_paths, valid_pngs)
        else:
            final_list = _merge_unique_png_paths([], valid_pngs)

        self.selected_png_paths = final_list
        if len(final_list) == 1:
            self.png_path_var.set(str(final_list[0]))
            if not append or not self.mod_name_var.get().strip():
                self.mod_name_var.set(suggested_mod_name or final_list[0].stem)
            self.season_var.set(_guess_season_label(final_list[0].name))
        else:
            names_preview = "、".join(p.name for p in final_list[:3])
            if len(final_list) > 3:
                names_preview += " ..."
            self.png_path_var.set(f"已选 {len(final_list)} 张 PNG（{names_preview}）")
            if not append or not self.mod_name_var.get().strip():
                self.mod_name_var.set(suggested_mod_name or final_list[0].parent.name)
            if not append:
                self.season_var.set("全季节（四季通用）")

        self._refresh_banners_and_state()

    def choose_png_files(self) -> None:
        initial = str(self.project_root / "samples") if (self.project_root / "samples").is_dir() else str(self.project_root)
        files = filedialog.askopenfilenames(
            title="请选择 1 张或多张 PNG 图片（多图自动生成 GMCM 菜单）",
            initialdir=initial,
            filetypes=[("PNG 图片", "*.png"), ("所有文件", "*.*")],
        )
        if files:
            self._apply_single_pngs([Path(f) for f in files], append=False)

    def append_png_files(self) -> None:
        """在现有列表基础上追加 1 张或多张 PNG（自动去重，便于凑多配色生成 GMCM）。"""
        initial = str(self.project_root / "samples") if (self.project_root / "samples").is_dir() else str(self.project_root)
        files = filedialog.askopenfilenames(
            title="请选择要追加到当前列表的 PNG 图片（可多选，自动去重）",
            initialdir=initial,
            filetypes=[("PNG 图片", "*.png"), ("所有文件", "*.*")],
        )
        if files:
            self._apply_single_pngs([Path(f) for f in files], append=True)

    def choose_png_folder(self) -> None:
        initial = str(self.project_root / "samples") if (self.project_root / "samples").is_dir() else str(self.project_root)
        folder = filedialog.askdirectory(title="请选择包含多张 PNG 的文件夹", initialdir=initial)
        if not folder:
            return
        folder_path = Path(folder)
        pngs = sorted(folder_path.glob("*.png"))
        if not pngs:
            messagebox.showwarning("未找到 PNG", f"文件夹 {folder_path.name} 中没有 .png 图片！")
            return
        self._apply_single_pngs(pngs, append=False, suggested_mod_name=folder_path.name)

    def clear_selected_pngs(self) -> None:
        self.selected_png_paths = []
        self.png_path_var.set("（尚未选择 PNG 图片或多图文件夹）")
        self.status_var.set("已清空当前选择的 PNG。")
        self._refresh_banners_and_state()

    def _choose_output_dir(self) -> None:
        folder = filedialog.askdirectory(title="请选择输出目录", initialdir=self.output_var.get())
        if folder:
            self.output_var.set(str(Path(folder)))

    def _open_output_dir(self) -> None:
        target = self.last_output_dir or Path(self.output_var.get())
        if target.exists():
            os.startfile(target)

    def _write_result(self, text: str) -> None:
        self.result_box.config(state=tk.NORMAL)
        self.result_box.delete("1.0", tk.END)
        self.result_box.insert(tk.END, text)
        self.result_box.config(state=tk.DISABLED)

    # =========================================================================
    # 一键生成 CP 模组（子页 1）
    # =========================================================================
    def run_generate(self) -> None:
        target = self.get_selected_target()
        if target is None:
            messagebox.showwarning("目标不可用", self.current_category.unavailable_message or "请先选择有效的原版目标。")
            return
        if not self.selected_png_paths:
            messagebox.showwarning("未选择图片", "请先拖入或选择至少 1 张 PNG 图片！")
            return

        inspections = inspect_misc_images(target, [(p.name, p) for p in self.selected_png_paths])
        oversized = [ins for ins in inspections if ins.oversized]
        if oversized:
            lines = "\n".join(
                f"  - {ins.style_name}：{ins.original_size[0]}×{ins.original_size[1]}"
                for ins in oversized
            )
            messagebox.showerror(
                "尺寸超限拦截（禁止静默裁剪）",
                f"以下图片超出目标「{target.display_name}」的标准格尺寸 {target.width}×{target.height}，"
                f"为避免静默裁剪毁图已中止导出：\n\n{lines}\n\n"
                f"请先将图片调整至 ≤ {target.width}×{target.height} 后重试。",
            )
            return

        mod_name = self.mod_name_var.get().strip() or self.selected_png_paths[0].stem
        author = self.author_var.get().strip() or "Player"
        seasons = dict(MISC_SEASON_OPTIONS).get(self.season_var.get(), [])
        output_root = Path(self.output_var.get())

        try:
            result = build_misc_cp_pack(
                target=target,
                images=[(p.stem, p) for p in self.selected_png_paths],
                mod_name=mod_name,
                author=author,
                seasons=seasons,
                output_root=output_root,
            )
        except Exception as exc:
            err = f"生成失败：{exc}"
            self._write_result(err)
            self.status_var.set("生成失败，请查看上方提示。")
            messagebox.showerror("生成失败", err)
            return

        self.last_output_dir = result.cp_dir
        self.open_btn.config(state=tk.NORMAL)

        logs: list[str] = [
            f"[CP 已生成] {result.cp_dir}",
            f"目标路径：{result.target.cp_target} | Action：{result.action}",
            f"尺寸 / 区域：{f'ToArea={result.to_area}' if result.to_area else f'整图 Load（原版 {result.target.width}×{result.target.height}）'}",
            f"生效季节：{'、'.join(seasons) if seasons else '全季节'} | 包含图片：{result.image_count} 张",
            f"转换报告：{result.report_path}",
        ]
        if result.has_gmcm:
            logs.append(
                f"GMCM 菜单：已自动生成（{result.gmcm_option_key}: Vanilla, {', '.join(result.gmcm_styles)}）"
            )
        if result.warnings:
            logs.append("")
            logs.append("【重要风险 / 对齐提醒】")
            logs.extend(result.warnings)

        self._write_result("\n".join(logs))
        self.status_var.set(f"杂项 CP 模组生成成功：{result.cp_dir.name}")
        messagebox.showinfo(
            "杂项 CP 生成成功",
            f"已成功生成 CP 内容包：\n{result.cp_dir}\n\n已同步写出 转换报告.txt。",
        )
