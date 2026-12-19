"""
模块 H.2：杂项 PNG 一键打包为星露谷 1.6 CP 内容包核心引擎

核心规则与防呆底线：
1. 安全局部替换类（mode="edit_image"，及所有受保护原版图集）：
   - 严禁使用 Load 覆盖整张图集，强制生成 Action="EditImage" + 精确 ToArea；
   - 画布对齐防呆：<= 目标尺寸自动水平居中、底部踩地贴入标准透明画布（绝不拉伸）；
   - 超出目标尺寸时严禁静默裁剪毁图，直接返回超限明细并在打包时抛出 ValueError 拦截。
2. 整图替换类（mode="load"）：
   - 生成 Action="Load"，按原版 PNG 真实尺寸检查并给出尺寸对齐提示；
   - 若命中高危分类（世界地图 / UI 界面 / 户外地砖），强制将高冲突覆盖风险提醒写入结果与 转换报告.txt。
3. 复用 src/cp_writer.py 安全写出：
   - 绝不删除已有输出目录，撞名自动顺延 _2；
   - manifest.json 末尾带单份 [Personal Local Conversion - Do NOT Redistribute]；
   - 支持生效季节；同一目标拖入多张 PNG 时自动生成 GMCM ConfigSchema（含 Vanilla 还原项）；
   - 每次导出同步生成中文 转换报告.txt。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

from PIL import Image

from src.at_writer import format_converted_description
from src.cp_parser import normalize_target
from src.cp_writer import CPImageEntry, write_cp_pack
from src.image_diff import ImageInput, open_rgba_image
from src.misc_catalog import (
    HIGH_RISK_CATEGORY_IDS,
    HIGH_RISK_OVERWRITE_WARNING,
    PROTECTED_ATLAS_TARGETS,
    MiscTargetInfo,
)
from src.report import ConversionReport, ConvertedRecord, save_report


@dataclass
class MiscImageInspection:
    """单张输入 PNG 针对目标的预检结果。"""

    style_name: str
    original_size: tuple[int, int]
    target_size: tuple[int, int]
    oversized: bool = False
    padded_to_canvas: bool = False
    size_mismatch_load: bool = False


@dataclass
class MiscPackResult:
    """杂项 CP 打包完成后的汇总结果。"""

    cp_dir: Path
    report_path: Path
    target: MiscTargetInfo
    action: str
    to_area: tuple[int, int, int, int] | None
    image_count: int
    has_gmcm: bool
    gmcm_option_key: str = ""
    gmcm_styles: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def is_left_aligned_target(target: MiscTargetInfo) -> bool:
    """
    判断目标是否需要“左对齐 + 底部踩地”而非水平居中：
    农田生长作物（TileSheets/crops，128×32）按阶段从左往右排列，
    小于 128 宽的图片（如 96×32 向日葵、112×32 虞美人）必须左对齐贴入，严禁水平居中导致阶段错位。
    """
    return (
        target.category_id == "crop_growth"
        or normalize_target(target.cp_target).lower() == "tilesheets/crops"
    )


def align_image_to_canvas(
    image_source: ImageInput,
    target_width: int,
    target_height: int,
    align_left: bool = False,
) -> tuple[Image.Image, bool, tuple[int, int]]:
    """
    将单张局部补丁图对齐到标准透明画布 (target_width, target_height)：
    - 若 w <= target_width 且 h <= target_height：
      不拉伸，底部踩地（offset_y = target_height - h）贴入透明画布；
      align_left=True 时左对齐（offset_x = 0，农田生长 128×32 专用）；
      align_left=False 时水平居中（offset_x = (target_width - w) // 2，16×16 物品/武器通用）；
    - 若 w > target_width 或 h > target_height：
      严禁静默裁剪毁图，原样返回并标记 oversized=True。
    返回：(处理后的 RGBA Image, oversized 是否超限, 原始 (w, h))
    """
    rgba = open_rgba_image(image_source)
    w, h = rgba.size
    if w > target_width or h > target_height:
        return rgba, True, (w, h)

    if w == target_width and h == target_height:
        return rgba, False, (w, h)

    canvas = Image.new("RGBA", (target_width, target_height), (0, 0, 0, 0))
    offset_x = 0 if align_left else (target_width - w) // 2
    offset_y = target_height - h
    canvas.paste(rgba, (offset_x, offset_y))
    return canvas, False, (w, h)


def crop_misc_image_to_canvas(
    image_source: ImageInput,
    target_width: int,
    target_height: int,
    align_left: bool = False,
) -> Image.Image:
    """
    显式手动裁切辅助函数（仅供用户手动点击「裁至标准格」按钮时调用，绝不静默执行）：
    - align_left=False（16×16 物品/武器）：宽超限时左右居中裁切，高超限时保留底部踩地；不足则居中踩地补透明；
    - align_left=True（128×32 农田生长）：宽超限时保留左侧 0..128，高超限时保留底部踩地；不足则左对齐踩地补透明。
    """
    rgba = open_rgba_image(image_source)
    w, h = rgba.size

    if w > target_width:
        crop_left = 0 if align_left else (w - target_width) // 2
        crop_right = crop_left + target_width
        paste_x = 0
    else:
        crop_left = 0
        crop_right = w
        paste_x = 0 if align_left else (target_width - w) // 2

    if h > target_height:
        crop_top = h - target_height
        crop_bottom = h
        paste_y = 0
    else:
        crop_top = 0
        crop_bottom = h
        paste_y = target_height - h

    cropped = rgba.crop((crop_left, crop_top, crop_right, crop_bottom))
    if cropped.size == (target_width, target_height):
        return cropped

    canvas = Image.new("RGBA", (target_width, target_height), (0, 0, 0, 0))
    canvas.paste(cropped, (paste_x, paste_y))
    return canvas


def inspect_misc_images(
    target: MiscTargetInfo,
    images: list[tuple[str, ImageInput]],
) -> list[MiscImageInspection]:
    """
    预检查一组待打包 PNG 图片与选定目标的尺寸关系，供界面实时防呆与打包前拦截复用。
    """
    results: list[MiscImageInspection] = []
    for style_name, img_src in images:
        rgba = open_rgba_image(img_src)
        w, h = rgba.size
        if target.mode == "edit_image":
            is_over = (w > target.width) or (h > target.height)
            is_padded = (not is_over) and ((w != target.width) or (h != target.height))
            results.append(
                MiscImageInspection(
                    style_name=style_name,
                    original_size=(w, h),
                    target_size=(target.width, target.height),
                    oversized=is_over,
                    padded_to_canvas=is_padded,
                    size_mismatch_load=False,
                )
            )
        else:
            results.append(
                MiscImageInspection(
                    style_name=style_name,
                    original_size=(w, h),
                    target_size=(target.width, target.height),
                    oversized=False,
                    padded_to_canvas=False,
                    size_mismatch_load=(w != target.width) or (h != target.height),
                )
            )
    return results


def _dedupe_style_names(raw_names: list[str]) -> list[str]:
    """整理并去重 GMCM 款式名（去除逗号、避开 Vanilla 保留字与大小写撞名）。"""
    result: list[str] = []
    used_lower: set[str] = set()
    for idx, raw in enumerate(raw_names, start=1):
        clean = raw.replace(",", "_").strip() or f"Style{idx}"
        cand = clean
        counter = 2
        while cand.lower() in used_lower or cand.lower() == "vanilla":
            cand = f"{clean}_{counter}"
            counter += 1
        used_lower.add(cand.lower())
        result.append(cand)
    return result


def _validate_target_guardrails(target: MiscTargetInfo) -> tuple[str, tuple[int, int, int, int] | None]:
    """
    核心防呆门禁：
    - 凡是局部替换类（mode="edit_image"）或受保护原版图集，必须严格输出 Action="EditImage" 且携带合法 ToArea，
      严禁任何路径退化为 Action="Load" 覆写整张图集！
    """
    norm_target = normalize_target(target.cp_target).lower()
    must_edit = (target.mode == "edit_image") or (norm_target in PROTECTED_ATLAS_TARGETS)

    if must_edit:
        if target.to_area is None:
            raise ValueError(
                f"安全拦截：图集目标 {target.cp_target} 必须使用 Action='EditImage' 与精确 ToArea，严禁使用 Load 覆盖整图！"
            )
        x, y, w, h = target.to_area
        if x < 0 or y < 0 or w <= 0 or h <= 0:
            raise ValueError(f"安全拦截：目标 {target.cp_target} 的 ToArea 非法：{target.to_area}")
        return "EditImage", (int(x), int(y), int(w), int(h))

    return "Load", None


def build_misc_cp_pack(
    target: MiscTargetInfo,
    images: list[tuple[str, ImageInput]],
    mod_name: str,
    author: str = "Player",
    seasons: list[str] | None = None,
    output_root: Path | str = "output",
) -> MiscPackResult:
    """
    将 1 张或多张 PNG 打包成规范的星露谷 1.6 [CP] 杂项替换内容包。
    - 单图：直接生成单条 Change；
    - 多图：自动生成带 Vanilla 还原项的 GMCM ConfigSchema；
    - 局部类超限图：严格抛出 ValueError 拦截，绝不静默裁剪；
    - 高危整图类（世界地图 / UI / 户外地砖）：强制写入覆盖风险提醒到结果与 转换报告.txt。
    """
    if not images:
        raise ValueError("至少需要选择 1 张 PNG 图片才能生成 CP 内容包。")

    action, to_area = _validate_target_guardrails(target)
    seasons_list = list(seasons or [])
    is_high_risk = target.high_risk or (target.category_id in HIGH_RISK_CATEGORY_IDS)

    # 第 1 步：逐张做画布防呆（局部类）或尺寸检查（整图类）
    prepared_images: list[tuple[str, Image.Image, tuple[int, int], bool]] = []
    oversized_errors: list[str] = []
    notes: list[str] = []
    warnings: list[str] = []

    align_left = is_left_aligned_target(target)
    for raw_name, img_src in images:
        if action == "EditImage":
            aligned_img, is_over, orig_size = align_image_to_canvas(
                img_src, target.width, target.height, align_left=align_left
            )
            if is_over:
                oversized_errors.append(
                    f"⚠ 尺寸超限拦截：{raw_name} 尺寸为 {orig_size[0]}×{orig_size[1]}，"
                    f"超出目标「{target.display_name}」允许的最大尺寸 {target.width}×{target.height}（严禁静默裁剪毁图，请先调整图片尺寸）"
                )
            else:
                padded = orig_size != (target.width, target.height)
                prepared_images.append((raw_name, aligned_img, orig_size, padded))
        else:
            rgba = open_rgba_image(img_src)
            orig_size = rgba.size
            mismatch = orig_size != (target.width, target.height)
            prepared_images.append((raw_name, rgba, orig_size, mismatch))

    if oversized_errors:
        raise ValueError("\n".join(oversized_errors))

    # 收集对齐 / 尺寸提示与高危整图覆盖风险提醒
    if action == "EditImage":
        assert to_area is not None
        notes.append(
            f"已生成安全局部补丁（Action=EditImage，Target={target.cp_target}，"
            f"ToArea=X:{to_area[0]}, Y:{to_area[1]}, {to_area[2]}×{to_area[3]}）"
        )
        if any(flag for _, _, _, flag in prepared_images):
            align_desc = "左对齐、底部踩地" if align_left else "水平居中、底部踩地"
            notes.append(
                f"小于 {target.width}×{target.height} 的图片已自动{align_desc}贴入标准透明画布（未拉伸）"
            )
    else:
        notes.append(
            f"已生成整图替换规则（Action=Load，Target={target.cp_target}，原版尺寸 {target.width}×{target.height}）"
        )
        mismatched = [
            f"{sn}({osize[0]}×{osize[1]})"
            for sn, _, osize, flag in prepared_images
            if flag
        ]
        if mismatched:
            mismatch_msg = (
                f"提醒：以下图片尺寸与原版 {target.width}×{target.height} 不同："
                f"{'、'.join(mismatched)}，进游戏时请检查对齐或高清缩放效果。"
            )
            notes.append(mismatch_msg)
            warnings.append(mismatch_msg)

    if is_high_risk:
        warnings.append(HIGH_RISK_OVERWRITE_WARNING)

    # 第 2 步：组装 CPImageEntry 与可选 GMCM ConfigSchema（多图自动生成含 Vanilla 还原项）
    cp_entries: list[CPImageEntry] = []
    config_schema: dict[str, dict] | None = None
    gmcm_option_key = ""
    gmcm_styles: list[str] = []

    base_file_stem = re.sub(r"[^A-Za-z0-9_]", "_", target.item_name).strip("_") or "MiscAsset"

    if len(prepared_images) > 1:
        gmcm_option_key = "Style"
        gmcm_styles = _dedupe_style_names([sn for sn, _, _, _ in prepared_images])
        config_schema = {
            gmcm_option_key: {
                "AllowValues": ", ".join(["Vanilla"] + gmcm_styles),
                "Default": gmcm_styles[0],
                "Description": f"在游戏内 GMCM 菜单自由切换 {target.display_name} 的外观款式（选 Vanilla 可还原原版）",
            }
        }
        notes.append(
            f"已为 {len(gmcm_styles)} 张图片自动生成 GMCM 下拉选款菜单（选项名 '{gmcm_option_key}'，含 Vanilla 还原项）"
        )
        for (_, img, _, _), style_name in zip(prepared_images, gmcm_styles):
            cp_entries.append(
                CPImageEntry(
                    target=target.cp_target,
                    source_image=img,
                    asset_filename=f"{base_file_stem}_{style_name}.png",
                    seasons=list(seasons_list),
                    to_area=to_area,
                    action=action,
                    when_extra={gmcm_option_key: style_name},
                )
            )
    else:
        raw_name, img, _, _ = prepared_images[0]
        cp_entries.append(
            CPImageEntry(
                target=target.cp_target,
                source_image=img,
                asset_filename=f"{raw_name or base_file_stem}.png",
                seasons=list(seasons_list),
                to_area=to_area,
                action=action,
            )
        )

    # 第 3 步：复用 src/cp_writer.py 安全写出（不删旧目录、撞名自动 _2、单份本地声明）
    clean_mod_name = mod_name.strip() or target.item_name
    desc_text = format_converted_description(
        f"Custom {target.item_name} ({target.cp_target}) texture.",
        conversion_tag="Generated CP Pack",
        fallback=f"Custom {target.item_name} (Generated CP Pack).",
    )
    cp_dir = write_cp_pack(
        mod_name=clean_mod_name,
        entries=cp_entries,
        output_root=Path(output_root),
        author=author.strip() or "Player",
        description=desc_text,
        config_schema=config_schema,
    )

    # 第 4 步：同步写出中文 转换报告.txt（含目标路径、Action、ToArea/尺寸、季节、覆盖风险提醒）
    if to_area is not None:
        size_desc = f"{target.width}x{target.height} | ToArea=({to_area[0]},{to_area[1]},{to_area[2]},{to_area[3]})"
    else:
        size_desc = f"原版 {target.width}x{target.height}"

    report = ConversionReport(
        source_mod_dir=Path(output_root),
        mod_name=clean_mod_name,
        output_dir=cp_dir,
        title=f"杂项 PNG 一键转 CP 转换报告（{action}）",
    )
    report.converted.append(
        ConvertedRecord(
            item_name=f"{target.display_name} -> {target.cp_target}",
            at_type=f"CP/{action}",
            seasons=list(seasons_list),
            source_file=" + ".join(sn for sn, _, _, _ in prepared_images),
            size_text=size_desc,
            diff_ratio=1.0,
            note="；".join(notes),
        )
    )
    for w_msg in warnings:
        report.warnings.append(w_msg)

    report_path = save_report(report, cp_dir / "转换报告.txt")

    return MiscPackResult(
        cp_dir=cp_dir,
        report_path=report_path,
        target=target,
        action=action,
        to_area=to_area,
        image_count=len(prepared_images),
        has_gmcm=config_schema is not None,
        gmcm_option_key=gmcm_option_key,
        gmcm_styles=gmcm_styles,
        warnings=warnings,
        notes=notes,
    )
