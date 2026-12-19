"""
模块 H.4：杂项大图自动认格 + 非标拼图切块批量打包引擎（Misc Slicer）

支持两种杂项大图场景，全程只读原图、严禁 Load 覆盖整张图集、严禁删除旧输出目录：
1. 模式 A（原版标准整图自动对比认格）：
   - 支持 4 张原版图集：TileSheets/weapons（16×16）、Maps/springobjects（16×16）、
     TileSheets/Objects_2（16×16）、TileSheets/crops（128×32）；
   - 每行列数一律由本地 vanilla/ 对应真实 PNG 宽度除以单格宽实时计算，严禁硬编码；
   - 智能模式识别（detect_recommended_slicer_mode）：仅当图片宽度命中原版图集且
     （文件名含对应图集关键字，或与本地原版非空图格有足够比例完全吻合）时才自动切入原版整图模式；
     韩网非标拼图即使刚好 128/256/384 宽也会自动判为“自动找缝隙切块”；
   - 复用 src/image_diff.py 透明杂色清零 + 逐格差分，兼容 1.5 老版较矮整图不越界；
   - 不在 5 类杂项名单内但像素有变化的格，标记为“其他物品格 #index”并保留精确 ToArea。
2. 模式 B（非标拼图 / 韩网散图切块批量打包）：
   - 复用 src/auto_slicer.py 的连通块自动切分（默认间距 0、最小尺寸 6px 兼容小图标）与网格切分；
   - 提供显式手动裁切辅助函数（16×16 水平居中踩地，128×32 农田生长左对齐踩地；绝不静默裁剪）；
   - 批量导出：不同目标各自生成 Action="EditImage" + 精确 ToArea；
     同一目标命中 2 个及以上切块时，自动按目标分组生成带 Vanilla（首项）的 GMCM ConfigSchema 与 When 条件；
   - 存在超限已勾选切块时严格抛出 ValueError 拦截。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

import numpy as np
from PIL import Image

from src.at_writer import format_converted_description
from src.auto_slicer import slice_by_connected_components, slice_by_grid
from src.cp_parser import normalize_target
from src.cp_writer import CPImageEntry, write_cp_pack
from src.image_diff import ImageInput, diff_tilesheet_cells, open_rgba_image
from src.misc_catalog import (
    CROP_STRIP_HEIGHT,
    CROP_STRIP_WIDTH,
    OBJECT_TILE_HEIGHT,
    OBJECT_TILE_WIDTH,
    WEAPON_TILE_HEIGHT,
    WEAPON_TILE_WIDTH,
    MiscTargetInfo,
    MiscVanillaCatalog,
    _extract_localized_zh,
    _read_png_size,
    _resolve_target_png,
)
from src.misc_cp_packager import (
    _dedupe_style_names,
    align_image_to_canvas,
    crop_misc_image_to_canvas,
    is_left_aligned_target,
)
from src.report import ConversionReport, ConvertedRecord, save_report

# 5 类允许用于局部切块批量导出的安全杂项分类 ID
SAFE_MISC_CATEGORY_IDS: tuple[str, ...] = (
    "crop_seed",
    "crop_growth",
    "fish",
    "artisan",
    "weapon",
)


@dataclass(frozen=True)
class StandardSheetSpec:
    """原版标准整图自动认格支持的图集规格。"""

    cp_target: str
    display_label: str
    tile_width: int
    tile_height: int
    default_category_id: str


STANDARD_MISC_SHEETS: tuple[StandardSheetSpec, ...] = (
    StandardSheetSpec(
        cp_target="TileSheets/weapons",
        display_label="武器整图 (TileSheets/weapons.png · 16×16)",
        tile_width=WEAPON_TILE_WIDTH,
        tile_height=WEAPON_TILE_HEIGHT,
        default_category_id="weapon",
    ),
    StandardSheetSpec(
        cp_target="Maps/springobjects",
        display_label="原版物品总图 (Maps/springobjects.png · 16×16)",
        tile_width=OBJECT_TILE_WIDTH,
        tile_height=OBJECT_TILE_HEIGHT,
        default_category_id="crop_seed",
    ),
    StandardSheetSpec(
        cp_target="TileSheets/Objects_2",
        display_label="1.6 新增物品图 (TileSheets/Objects_2.png · 16×16)",
        tile_width=OBJECT_TILE_WIDTH,
        tile_height=OBJECT_TILE_HEIGHT,
        default_category_id="crop_seed",
    ),
    StandardSheetSpec(
        cp_target="TileSheets/crops",
        display_label="农田生长作物图 (TileSheets/crops.png · 128×32)",
        tile_width=CROP_STRIP_WIDTH,
        tile_height=CROP_STRIP_HEIGHT,
        default_category_id="crop_growth",
    ),
)

SHEET_SPEC_BY_TARGET: dict[str, StandardSheetSpec] = {
    spec.cp_target.lower(): spec for spec in STANDARD_MISC_SHEETS
}
SHEET_SPEC_BY_LABEL: dict[str, StandardSheetSpec] = {
    spec.display_label: spec for spec in STANDARD_MISC_SHEETS
}


@dataclass
class DetectedMiscSlice:
    """大图认格或拼图切块得到的一张待确认素材。"""

    index: int
    box: tuple[int, int, int, int]
    image: Image.Image
    width: int
    height: int
    target: MiscTargetInfo | None = None
    diff_ratio: float | None = None
    is_other_cell: bool = False


@dataclass
class MiscBatchItem:
    """一条准备参与批量导出的杂项切块任务。"""

    target: MiscTargetInfo
    source_image: ImageInput
    style_name: str


@dataclass
class MiscBatchPackResult:
    """杂项大图批量导出完成后的汇总结果。"""

    cp_dir: Path
    report_path: Path
    total_slices: int
    unique_targets: int
    gmcm_keys: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SlicerModeRecommendation:
    """自动识别大图应该走「原版整图自动认格」还是「自动找缝隙切块」的判定结果。"""

    mode: str  # "sheet_diff" | "auto"
    sheet_target: str | None  # mode="sheet_diff" 时命中的原版图集 Target
    reason: str


def _match_filename_sheet_keyword(filename: str) -> str | None:
    """按文件名关键字识别是否显式指向 4 张原版标准图集之一。"""
    lower = filename.lower()
    if "weapon" in lower:
        return "TileSheets/weapons"
    if "crop" in lower:
        return "TileSheets/crops"
    if "objects_2" in lower or "object_2" in lower or "objects2" in lower:
        return "TileSheets/Objects_2"
    if "springobject" in lower:
        return "Maps/springobjects"
    return None


def _count_matching_non_empty_vanilla_cells(
    mod_rgba: Image.Image,
    vanilla_png: Path,
    tile_w: int,
    tile_h: int,
) -> tuple[int, int]:
    """
    统计 mod_rgba 与原版图集在重叠高度范围内：
    (与原版像素完全一致的非空原版格数量, 重叠范围内的非空原版格总数)。
    只统计原版非透明的真实图格，避免空白透明格巧合重叠导致韩网拼图误判。
    """
    van_rgba = open_rgba_image(vanilla_png)
    mod_w, mod_h = mod_rgba.size
    van_w, van_h = van_rgba.size
    if mod_w != van_w or mod_h < tile_h or van_h < tile_h:
        return 0, 0

    cols = van_w // tile_w
    rows = min(mod_h, van_h) // tile_h
    if cols <= 0 or rows <= 0:
        return 0, 0

    mod_arr = np.array(mod_rgba, dtype=np.uint8)
    mod_arr[mod_arr[:, :, 3] == 0] = 0
    van_arr = np.array(van_rgba, dtype=np.uint8)
    van_arr[van_arr[:, :, 3] == 0] = 0

    non_empty_total = 0
    unchanged_non_empty = 0
    for r in range(rows):
        top = r * tile_h
        bottom = top + tile_h
        for c in range(cols):
            left = c * tile_w
            right = left + tile_w
            van_cell = van_arr[top:bottom, left:right]
            if not np.any(van_cell[:, :, 3] > 0):
                continue
            non_empty_total += 1
            mod_cell = mod_arr[top:bottom, left:right]
            if np.array_equal(mod_cell, van_cell):
                unchanged_non_empty += 1

    return unchanged_non_empty, non_empty_total


def detect_recommended_slicer_mode(
    image_source: ImageInput,
    filename: str = "",
    vanilla_dir: Path | str = "vanilla",
) -> SlicerModeRecommendation:
    """
    精准判定导入的大图应该进入「原版整图自动认格 (sheet_diff)」还是「自动找缝隙切块 (auto)」：
    仅当图片宽度命中本地原版标准图集真实宽度（weapons=128、Objects_2=128、crops=256、springobjects=384）
    且高度 >= 单格高度，并满足以下任一条件时，才推荐切入/切回原版整图模式：
      a) 文件名包含对应图集关键字（weapon / springobject / objects_2 / objects2 / crop）；
      b) 或与对应本地原版图集对比后，非空原版格的完全吻合占比达到合理比例（>= 15% 且至少 2 格），
         说明它确实是在原版底图上修改的，而非恰好同宽的韩网散图拼图。
    """
    v_dir = Path(vanilla_dir)
    name_hint = filename or (Path(image_source).name if isinstance(image_source, (str, Path)) else "")
    mod_rgba = open_rgba_image(image_source)
    mod_w, mod_h = mod_rgba.size

    # 1. 根据本地 vanilla/ 真实 PNG 宽度找出所有同宽且高度达标的候选原版图集
    candidates: list[tuple[StandardSheetSpec, Path]] = []
    for spec in STANDARD_MISC_SHEETS:
        van_png = _resolve_target_png(v_dir, spec.cp_target)
        van_size = _read_png_size(van_png)
        if van_size is None:
            continue
        van_w, _van_h = van_size
        if mod_w == van_w and mod_h >= spec.tile_height:
            candidates.append((spec, van_png))

    if not candidates:
        return SlicerModeRecommendation(
            mode="auto",
            sheet_target=None,
            reason=f"图片尺寸 {mod_w}×{mod_h} 非原版标准图集宽度，已自动切换为「自动找缝隙切块」模式。",
        )

    # 2. 条件 a：文件名明确含对应图集关键字且宽度匹配
    kw_target = _match_filename_sheet_keyword(name_hint)
    if kw_target is not None:
        for spec, _van_png in candidates:
            if spec.cp_target.lower() == kw_target.lower():
                return SlicerModeRecommendation(
                    mode="sheet_diff",
                    sheet_target=spec.cp_target,
                    reason=f"已按文件名与标准宽度（{mod_w}px）自动识别为原版整图：{spec.cp_target}。",
                )

    # 3. 条件 b：文件名无关键字（如改过名的原版底图），与各同宽原版图集比对非空原版格吻合度
    best_spec: StandardSheetSpec | None = None
    best_ratio = 0.0
    best_matched = 0
    best_total = 0

    for spec, van_png in candidates:
        matched, total = _count_matching_non_empty_vanilla_cells(
            mod_rgba, van_png, spec.tile_width, spec.tile_height
        )
        ratio = (matched / total) if total > 0 else 0.0
        if (ratio > best_ratio) or (ratio == best_ratio and matched > best_matched):
            best_spec = spec
            best_ratio = ratio
            best_matched = matched
            best_total = total

    min_cells = 2 if best_total < 20 else 3
    if best_spec is not None and best_matched >= min_cells and best_ratio >= 0.15:
        return SlicerModeRecommendation(
            mode="sheet_diff",
            sheet_target=best_spec.cp_target,
            reason=(
                f"与原版 {best_spec.cp_target} 对比有 {best_matched}/{best_total} 个原版格完全吻合"
                f"（{best_ratio:.0%}），已自动切入「原版整图自动认格」。"
            ),
        )

    # 4. 宽度巧合相同但既无原版文件名关键字、又与原版格几乎全不匹配 -> 判定为非标/韩网拼图
    return SlicerModeRecommendation(
        mode="auto",
        sheet_target=None,
        reason=(
            f"图片虽为 {mod_w}px 宽，但与原版标准图集几乎无吻合格子（疑似非标/韩网拼图），"
            f"已自动切换为「自动找缝隙切块」模式。"
        ),
    )


def guess_standard_sheet_target(
    image_source: ImageInput,
    filename: str = "",
    vanilla_dir: Path | str = "vanilla",
) -> str:
    """兼容辅助函数：返回最可能的原版图集 Target（未命中时回退按关键字或默认武器图集）。"""
    rec = detect_recommended_slicer_mode(image_source, filename=filename, vanilla_dir=vanilla_dir)
    if rec.sheet_target:
        return rec.sheet_target
    kw = _match_filename_sheet_keyword(filename)
    if kw:
        return kw
    try:
        rgba = open_rgba_image(image_source)
        w, _h = rgba.size
        if w == 384:
            return "Maps/springobjects"
        if w == 256:
            return "TileSheets/crops"
    except Exception:
        pass
    return "TileSheets/weapons"


def make_clean_target_naming(target: MiscTargetInfo) -> tuple[str, str]:
    """
    为目标生成干净、无连续下划线、无重复数字后缀的标识符：
    - 「其他物品格」：统一使用 Cell_{sprite_index}（选项名 Cell_74_Style，文件名 Cell_74.png），绝不出现 74_74.png；
    - 常规具名目标：连续非字母数字字符统一压缩为单个 _（如 "Melon / Melon Seeds" -> "Melon_Melon_Seeds"）。
    返回：(option_base, file_prefix)
    """
    if target.category_id == "other_sheet_cell":
        idx_part = str(target.sprite_index) if target.sprite_index is not None else "0"
        cell_base = f"Cell_{idx_part}"
        return cell_base, cell_base

    clean_base = re.sub(r"[^A-Za-z0-9]+", "_", target.item_name).strip("_")
    if not clean_base:
        if target.sprite_index is not None:
            cell_base = f"Cell_{target.sprite_index}"
            return cell_base, cell_base
        clean_base = "MiscItem"

    if target.sprite_index is not None and not clean_base.endswith(f"_{target.sprite_index}"):
        file_prefix = f"{clean_base}_{target.sprite_index}"
    else:
        file_prefix = clean_base

    return clean_base, file_prefix


def _build_catalog_slot_lookup(
    catalog: MiscVanillaCatalog,
    sheet_target: str,
) -> dict[int, MiscTargetInfo]:
    """从 MiscVanillaCatalog 的 5 类安全局部杂项中按 (sheet_target, sprite_index) 建立反查字典。"""
    norm_sheet = normalize_target(sheet_target).lower()
    lookup: dict[int, MiscTargetInfo] = {}
    for cat_id in SAFE_MISC_CATEGORY_IDS:
        cat = catalog.get_category(cat_id)
        for item in cat.items:
            if (
                item.sprite_index is not None
                and normalize_target(item.cp_target).lower() == norm_sheet
                and item.sprite_index not in lookup
            ):
                lookup[item.sprite_index] = item
    return lookup


def _build_other_object_name_lookup(
    catalog: MiscVanillaCatalog,
    sheet_target: str,
) -> dict[int, tuple[str, str, str]]:
    """
    从本地 vanilla/Data/Objects.json 读取非 5 类杂项（如矿物、宝石、料理、杂物）的物品信息，
    用于在标记“其他物品格 #index”时顺带附上准确的原版中文/英文名。
    返回：sprite_index -> (item_id, item_name, zh_name)
    """
    norm_sheet = normalize_target(sheet_target).lower()
    if norm_sheet not in {"maps/springobjects", "tilesheets/objects_2"}:
        return {}
    objects_data = getattr(catalog, "_objects_data", None)
    zh_objects = getattr(catalog, "_zh_objects", {}) or {}
    if not isinstance(objects_data, dict):
        return {}

    result: dict[int, tuple[str, str, str]] = {}
    for raw_id, info in objects_data.items():
        if not isinstance(info, dict):
            continue
        raw_tex = info.get("Texture")
        item_sheet = normalize_target(str(raw_tex)).lower() if raw_tex else "maps/springobjects"
        if item_sheet != norm_sheet:
            continue
        raw_idx = info.get("SpriteIndex")
        if raw_idx is None:
            continue
        try:
            idx = int(raw_idx)
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx in result:
            continue
        item_id = str(raw_id).strip()
        item_name = str(info.get("Name", "")).strip() or item_id
        zh_name = _extract_localized_zh(
            str(info.get("DisplayName", "") or ""),
            "Objects",
            zh_objects,
        )
        result[idx] = (item_id, item_name, zh_name)
    return result


def detect_changed_sheet_cells(
    mod_image: ImageInput,
    sheet_target: str,
    vanilla_dir: Path | str = "vanilla",
    catalog: MiscVanillaCatalog | None = None,
) -> list[DetectedMiscSlice]:
    """
    模式 A：原版标准整图自动对比认格（无需手切）。
    - 每行列数一律由本地 vanilla/ 对应真实 PNG 宽度除以单格宽实时计算；
    - 兼容 1.5 较矮整图（超出源图高度的格子安全跳过，绝不越界）；
    - 只挑出与原版发生像素变化的格子，并绑定精确 ToArea 与中文/英文名称；
    - 不在 5 类杂项内的变化格标记为“其他物品格 #index”，同样保留精确 ToArea 供用户勾选导出。
    """
    norm_sheet = normalize_target(sheet_target)
    spec = SHEET_SPEC_BY_TARGET.get(norm_sheet.lower())
    if spec is None:
        raise ValueError(f"暂不支持按标准整图认格的目标图集：{sheet_target}")

    v_dir = Path(vanilla_dir)
    vanilla_png = _resolve_target_png(v_dir, spec.cp_target)
    van_size = _read_png_size(vanilla_png)
    if van_size is None:
        raise FileNotFoundError(
            f"本地 vanilla 缺少原版图集文件：{spec.cp_target}.png，无法执行原版对比认格。"
        )

    van_w, _van_h = van_size
    cols = van_w // spec.tile_width
    if cols <= 0:
        raise ValueError(f"原版图集 {spec.cp_target}.png 宽度异常（{van_w}px），无法计算列数。")

    mod_rgba = open_rgba_image(mod_image)
    mod_w, mod_h = mod_rgba.size
    if mod_w != van_w:
        raise ValueError(
            f"导入图片宽度为 {mod_w}px，与原版 {spec.cp_target}.png 宽度（{van_w}px）不一致，"
            f"无法按标准整图自动认格；若为非标拼图，请切换到「自动找缝隙」或「按网格切分」模式。"
        )
    if mod_h < spec.tile_height:
        raise ValueError(
            f"导入图片高度为 {mod_h}px，小于单格高度 {spec.tile_height}px，无法识别有效格子。"
        )

    cat_obj = catalog if catalog is not None else MiscVanillaCatalog(v_dir)
    known_slots = _build_catalog_slot_lookup(cat_obj, spec.cp_target)
    other_objects = _build_other_object_name_lookup(cat_obj, spec.cp_target)

    changed_cells = diff_tilesheet_cells(
        mod_image=mod_rgba,
        vanilla_image=vanilla_png,
        tile_width=spec.tile_width,
        tile_height=spec.tile_height,
        cols=cols,
    )

    detected: list[DetectedMiscSlice] = []
    for seq, cell in enumerate(changed_cells, start=1):
        left, top, right, bottom = cell.crop_box
        to_area = (left, top, spec.tile_width, spec.tile_height)
        matched = known_slots.get(cell.sprite_index)

        if matched is not None:
            detected.append(
                DetectedMiscSlice(
                    index=seq,
                    box=cell.crop_box,
                    image=cell.mod_tile,
                    width=spec.tile_width,
                    height=spec.tile_height,
                    target=matched,
                    diff_ratio=cell.diff.diff_ratio,
                    is_other_cell=False,
                )
            )
        else:
            extra_info = other_objects.get(cell.sprite_index)
            if extra_info is not None:
                obj_id, obj_name, obj_zh = extra_info
                label_name = f"其他物品格 #{cell.sprite_index}"
                extra_zh = f"{obj_zh} / {obj_name}" if obj_zh else obj_name
            else:
                obj_id = str(cell.sprite_index)
                label_name = f"其他物品格 #{cell.sprite_index}"
                extra_zh = ""

            other_target = MiscTargetInfo(
                category_id="other_sheet_cell",
                item_id=obj_id,
                item_name=label_name,
                cp_target=spec.cp_target,
                mode="edit_image",
                width=spec.tile_width,
                height=spec.tile_height,
                to_area=to_area,
                sprite_index=cell.sprite_index,
                zh_name=extra_zh,
                subgroup="其他物品格",
                high_risk=False,
                vanilla_png=vanilla_png,
            )
            detected.append(
                DetectedMiscSlice(
                    index=seq,
                    box=cell.crop_box,
                    image=cell.mod_tile,
                    width=spec.tile_width,
                    height=spec.tile_height,
                    target=other_target,
                    diff_ratio=cell.diff.diff_ratio,
                    is_other_cell=True,
                )
            )

    return detected


def slice_misc_collage_auto(
    image_source: ImageInput,
    merge_gap: int = 0,
    min_size: int = 6,
) -> list[DetectedMiscSlice]:
    """
    模式 B-1：非标拼图 / 韩网散图自动找缝隙切块（复用 src/auto_slicer.py）。
    默认 merge_gap=0、min_size=6 兼容紧密排列的 16×16 小图标。
    """
    raw_slices = slice_by_connected_components(
        image_source=image_source,
        merge_gap=max(0, int(merge_gap)),
        min_size=max(1, int(min_size)),
    )
    return [
        DetectedMiscSlice(
            index=s.index,
            box=s.box,
            image=s.image,
            width=s.width,
            height=s.height,
        )
        for s in raw_slices
    ]


def slice_misc_collage_grid(
    image_source: ImageInput,
    rows: int,
    cols: int,
    trim_transparent: bool = False,
) -> list[DetectedMiscSlice]:
    """模式 B-2：按指定 行×列 网格切分大图（自动跳过全透明空格，复用 src/auto_slicer.py）。"""
    raw_slices = slice_by_grid(
        image_source=image_source,
        rows=rows,
        cols=cols,
        trim_transparent=trim_transparent,
    )
    return [
        DetectedMiscSlice(
            index=s.index,
            box=s.box,
            image=s.image,
            width=s.width,
            height=s.height,
        )
        for s in raw_slices
    ]


def crop_slice_to_target(image_source: ImageInput, target: MiscTargetInfo) -> Image.Image:
    """
    显式单块手动裁切函数（仅由用户点击「✂ 裁至标准格」时触发，绝不静默调用）：
    - 16×16 物品/武器：水平居中、底部踩地裁切；
    - 128×32 农田生长作物：左对齐、底部踩地裁切（保持生长阶段从左到右不位移）。
    """
    return crop_misc_image_to_canvas(
        image_source=image_source,
        target_width=target.width,
        target_height=target.height,
        align_left=is_left_aligned_target(target),
    )


def build_misc_batch_cp_pack(
    items: list[MiscBatchItem],
    mod_name: str,
    author: str = "Player",
    seasons: list[str] | None = None,
    output_root: Path | str = "output",
    mode_label: str = "杂项大图批量转 CP",
) -> MiscBatchPackResult:
    """
    杂项大图（模式 A 原版整图认格 / 模式 B 拼图切块）统一批量 CP 打包引擎：
    - 严格门禁：全部条目必须生成 Action="EditImage" + 精确 ToArea（严禁 Load）；
    - 超限拦截：只要有任意已勾选切块宽高超过目标格，立即抛出 ValueError 拦截，绝不静默裁剪；
    - 自动对齐：<= 目标格自动按目标规则对齐（16×16 居中踩地，128×32 农田生长左对齐踩地）；
    - 同目标防覆盖：同一 (Target, ToArea) 出现 2 个及以上切块时，自动生成带 Vanilla 首项的 GMCM 开关；
    - 复用 src/cp_writer.py 安全写出（撞名顺延 _2、单份本地声明、同步写出 转换报告.txt）。
    """
    if not items:
        raise ValueError("至少需要勾选 1 个有效切块才能生成 CP 内容包。")

    seasons_list = list(seasons or [])
    oversized_errors: list[str] = []
    aligned_items: list[tuple[MiscTargetInfo, Image.Image, str, tuple[int, int], bool]] = []

    # 第 1 步：逐项做安全门禁与画布对齐/超限检查
    for item in items:
        target = item.target
        if target.mode != "edit_image" or target.to_area is None:
            raise ValueError(
                f"安全拦截：批量大图切块仅允许安全局部替换（EditImage + 精确 ToArea），"
                f"禁止对 {target.cp_target} 使用 Load 覆盖整图！"
            )
        x, y, w, h = target.to_area
        if x < 0 or y < 0 or w <= 0 or h <= 0:
            raise ValueError(f"安全拦截：目标 {target.cp_target} 的 ToArea 非法：{target.to_area}")

        align_left = is_left_aligned_target(target)
        ready_img, is_over, orig_size = align_image_to_canvas(
            item.source_image, target.width, target.height, align_left=align_left
        )
        if is_over:
            oversized_errors.append(
                f"⚠ 尺寸超限拦截：{item.style_name}（目标：{target.display_name}）"
                f"尺寸为 {orig_size[0]}×{orig_size[1]}，超出标准格 {target.width}×{target.height}"
                f"（严禁静默裁剪毁图，请先拆分、手动点「裁至标准格」或取消勾选）"
            )
        else:
            padded = orig_size != (target.width, target.height)
            aligned_items.append((target, ready_img, item.style_name, orig_size, padded))

    if oversized_errors:
        raise ValueError("\n".join(oversized_errors))

    # 第 2 步：按 (target_lower, to_area) 分组，识别同目标多切块自动生成 GMCM
    GroupKey = tuple[str, tuple[int, int, int, int]]
    grouped: dict[GroupKey, tuple[MiscTargetInfo, list[tuple[Image.Image, str, tuple[int, int], bool]]]] = {}
    for target, ready_img, style_name, orig_size, padded in aligned_items:
        assert target.to_area is not None
        gkey: GroupKey = (normalize_target(target.cp_target).lower(), target.to_area)
        if gkey not in grouped:
            grouped[gkey] = (target, [])
        grouped[gkey][1].append((ready_img, style_name, orig_size, padded))

    cp_entries: list[CPImageEntry] = []
    config_schema: dict[str, dict[str, str]] = {}
    used_option_keys: set[str] = set()
    gmcm_keys: list[str] = []
    summary_notes: list[str] = []

    clean_mod_name = mod_name.strip() or "CustomMiscBatch"
    out_root = Path(output_root)
    report = ConversionReport(
        source_mod_dir=out_root,
        mod_name=clean_mod_name,
        title=f"{mode_label}报告（CP 1.6 EditImage）",
    )

    for target, variants in grouped.values():
        assert target.to_area is not None
        tx, ty, tw, th = target.to_area
        align_left = is_left_aligned_target(target)
        align_desc = "左对齐、底部踩地" if align_left else "水平居中、底部踩地"

        option_base, file_prefix = make_clean_target_naming(target)

        item_notes: list[str] = [
            f"EditImage 局部补丁（Target={target.cp_target}，ToArea=X:{tx},Y:{ty},{tw}×{th}）"
        ]
        if any(padded for _, _, _, padded in variants):
            item_notes.append(f"小于 {tw}×{th} 的切块已自动{align_desc}贴入透明画布（未拉伸）")

        if len(variants) > 1:
            # 同一目标 2 个及以上切块 -> 自动生成 GMCM 菜单（Vanilla 置首）
            base_opt = f"{option_base}_Style"
            option_key = base_opt
            suffix = 2
            while option_key.lower() in used_option_keys:
                if (
                    target.sprite_index is not None
                    and not option_base.endswith(f"_{target.sprite_index}")
                ):
                    cand = f"{option_base}_{target.sprite_index}_Style"
                    if cand.lower() not in used_option_keys:
                        option_key = cand
                        break
                option_key = f"{base_opt}_{suffix}"
                suffix += 1
            used_option_keys.add(option_key.lower())
            gmcm_keys.append(option_key)

            style_names = _dedupe_style_names([sn for _, sn, _, _ in variants])
            config_schema[option_key] = {
                "AllowValues": ", ".join(["Vanilla"] + style_names),
                "Default": style_names[0],
                "Description": f"在游戏内 GMCM 菜单切换 {target.display_name} 的外观款式（选 Vanilla 还原原版）",
            }
            item_notes.append(
                f"已自动合并 {len(style_names)} 款切块生成 GMCM 选项 '{option_key}'（含 Vanilla 首项）"
            )
            summary_notes.append(
                f"{target.display_name}：已合并 {len(style_names)} 块生成 GMCM 选项 {option_key}"
            )

            for (img, _raw_sn, _orig, _padded), sn in zip(variants, style_names):
                cp_entries.append(
                    CPImageEntry(
                        target=target.cp_target,
                        source_image=img,
                        asset_filename=f"{file_prefix}_{sn}.png",
                        seasons=list(seasons_list),
                        to_area=target.to_area,
                        action="EditImage",
                        when_extra={option_key: sn},
                    )
                )
        else:
            img, _raw_sn, _orig, _padded = variants[0]
            cp_entries.append(
                CPImageEntry(
                    target=target.cp_target,
                    source_image=img,
                    asset_filename=f"{file_prefix}.png",
                    seasons=list(seasons_list),
                    to_area=target.to_area,
                    action="EditImage",
                )
            )

        report.converted.append(
            ConvertedRecord(
                item_name=f"{target.display_name} -> {target.cp_target}",
                at_type="CP/EditImage",
                seasons=list(seasons_list),
                source_file=" + ".join(sn for _, sn, _, _ in variants),
                size_text=f"{tw}x{th} | ToArea=({tx},{ty},{tw},{th})",
                diff_ratio=1.0,
                note="；".join(item_notes),
            )
        )

    # 第 3 步：复用 src/cp_writer.py 安全写出（不删旧目录、撞名自动 _2、单份本地声明）
    desc_text = format_converted_description(
        f"Custom misc patch pack ({len(grouped)} targets, EditImage only).",
        conversion_tag="Generated CP Pack",
        fallback="Custom misc patch pack (Generated CP Pack).",
    )
    cp_dir = write_cp_pack(
        mod_name=clean_mod_name,
        entries=cp_entries,
        output_root=out_root,
        author=author.strip() or "Player",
        description=desc_text,
        config_schema=config_schema or None,
    )

    report.output_dir = cp_dir
    report_path = save_report(report, cp_dir / "转换报告.txt")

    return MiscBatchPackResult(
        cp_dir=cp_dir,
        report_path=report_path,
        total_slices=len(aligned_items),
        unique_targets=len(grouped),
        gmcm_keys=gmcm_keys,
        notes=summary_notes,
    )
