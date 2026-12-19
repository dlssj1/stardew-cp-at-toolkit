"""
模块 G.1：星露谷 1.6 工艺品（16×32）一键制包与切块打包引擎

供工作台 3（PNG 一键制包）与工作台 4（大图自动切块）共同复用，保证规则完全统一：
1. 画布对齐防呆：<= 16×32 的散图自动水平居中、底部踩地对齐到透明 16×32 画布，绝不拉伸；
   超出 16×32 的图片绝不静默裁剪毁图，而是返回明确的尺寸超限告警；
2. 导出 AT 8.1.1：Type="Craftable"、16×32、同工艺品自动合并为 Variations: N；
   重名工艺品（如 8 个 Rarecrow）按 AT 规范写 ItemId；
3. 导出 CP：严禁 Load 覆盖整图，严格生成 Action="EditImage" + Target="TileSheets/Craftables"
   + 精确 16×32 ToArea；同一工艺品有多图时自动生成 GMCM ConfigSchema 下拉选款（含 Vanilla 还原项）；
4. 同步写出带箱子/工作动画帧防坑提醒的中文 转换报告.txt，且 manifest.json 末尾带单份本地转换声明。
"""

from dataclasses import dataclass, field
from pathlib import Path
import re

from PIL import Image

from src.at_writer import (
    ATTextureEntry,
    DEFAULT_AT_MIN_VERSION,
    format_converted_description,
    write_at_pack,
)
from src.cp_parser import ModManifest
from src.cp_writer import CPImageEntry, write_cp_pack
from src.image_diff import ImageInput, open_rgba_image
from src.report import ConversionReport, ConvertedRecord, save_report
from src.vanilla_lookup import (
    CRAFTABLES_CP_TARGET,
    CRAFTABLE_TILE_HEIGHT,
    CRAFTABLE_TILE_WIDTH,
    CraftableInfo,
    get_craftable_at_to_cp_warning,
    get_craftable_warning,
)


@dataclass
class CraftablePackItem:
    """一条准备打包的工艺品素材（单图、多配色散图或切块子图）。"""

    craftable: CraftableInfo
    source_image: ImageInput
    style_name: str  # 用于 GMCM 款式名与 assets/ 文件名，例如 "keg_pink" 或 "Slice1"


@dataclass
class CraftablePackResult:
    """工艺品打包完成后的汇总结果。"""

    at_dir: Path | None = None
    cp_dir: Path | None = None
    oversized_warnings: list[str] = field(default_factory=list)
    craftable_warnings: list[str] = field(default_factory=list)
    total_items: int = 0
    unique_craftables: int = 0


def align_craftable_image(
    image_source: ImageInput,
) -> tuple[Image.Image, bool, tuple[int, int]]:
    """
    把单张工艺品图对齐到标准的 16×32 透明画布：
    - 若宽高 <= 16×32：水平居中、底部踩地（offset_y = 32 - h）贴入透明 16×32 画布，绝不拉伸；
    - 若宽 > 16 或高 > 32：绝不静默裁剪毁图，原样返回并把 oversized 置为 True，由上层告警拦截。
    返回：(处理后的 RGBA Image, oversized 是否超限, 原始 (w, h))
    """
    rgba = open_rgba_image(image_source)
    w, h = rgba.size
    if w > CRAFTABLE_TILE_WIDTH or h > CRAFTABLE_TILE_HEIGHT:
        return rgba, True, (w, h)

    if w == CRAFTABLE_TILE_WIDTH and h == CRAFTABLE_TILE_HEIGHT:
        return rgba, False, (w, h)

    canvas = Image.new("RGBA", (CRAFTABLE_TILE_WIDTH, CRAFTABLE_TILE_HEIGHT), (0, 0, 0, 0))
    offset_x = (CRAFTABLE_TILE_WIDTH - w) // 2
    offset_y = CRAFTABLE_TILE_HEIGHT - h  # 底部踩地对齐
    canvas.paste(rgba, (offset_x, offset_y))
    return canvas, False, (w, h)


def crop_craftable_to_16x32(image_source: ImageInput) -> Image.Image:
    """
    将略微超限的单块（如 15×33、18×32）以“水平居中、底部踩地保留”的方式裁切/补齐为标准 16×32：
    - 宽度 > 16：左右对称裁掉多余边缘，保留中间 16 像素；宽度 <= 16：水平居中贴入；
    - 高度 > 32：裁掉顶部多余像素，严格保留底部 32 像素（踩地不浮空）；高度 <= 32：底部对齐贴入。
    """
    rgba = open_rgba_image(image_source)
    w, h = rgba.size

    if w > CRAFTABLE_TILE_WIDTH:
        crop_left = (w - CRAFTABLE_TILE_WIDTH) // 2
        crop_right = crop_left + CRAFTABLE_TILE_WIDTH
        paste_x = 0
    else:
        crop_left = 0
        crop_right = w
        paste_x = (CRAFTABLE_TILE_WIDTH - w) // 2

    if h > CRAFTABLE_TILE_HEIGHT:
        crop_top = h - CRAFTABLE_TILE_HEIGHT
        crop_bottom = h
        paste_y = 0
    else:
        crop_top = 0
        crop_bottom = h
        paste_y = CRAFTABLE_TILE_HEIGHT - h

    cropped = rgba.crop((crop_left, crop_top, crop_right, crop_bottom))
    if cropped.size == (CRAFTABLE_TILE_WIDTH, CRAFTABLE_TILE_HEIGHT):
        return cropped

    canvas = Image.new("RGBA", (CRAFTABLE_TILE_WIDTH, CRAFTABLE_TILE_HEIGHT), (0, 0, 0, 0))
    canvas.paste(cropped, (paste_x, paste_y))
    return canvas


def inspect_craftable_images(
    items: list[CraftablePackItem],
) -> list[tuple[str, int, int]]:
    """
    预检查一组待打包工艺品图片，返回所有超出 16×32 尺寸的列表：[(style_name, w, h), ...]。
    供界面在生成前做防呆提示。
    """
    oversized: list[tuple[str, int, int]] = []
    for item in items:
        _, is_over, (w, h) = align_craftable_image(item.source_image)
        if is_over:
            oversized.append((item.style_name, w, h))
    return oversized


def build_craftable_packs(
    items: list[CraftablePackItem],
    mod_name: str,
    author: str = "Player",
    seasons: list[str] | None = None,
    fmt: str = "BOTH",
    output_root: Path | str = "output",
    allow_oversized: bool = False,
    at_min_version: str = DEFAULT_AT_MIN_VERSION,
) -> CraftablePackResult:
    """
    将一组工艺品素材打包为 AT 8.1.1 和/或 CP 1.6 模组：
    - 同一工艺品（按 sprite_index 归组）自动合并多变体：AT 导出 texture_0..N，CP 生成 GMCM 下拉菜单；
    - 不同工艺品各自独立导出；
    - 默认 allow_oversized=False：只要存在宽>16 或高>32 的图片即抛出清晰 ValueError，绝不静默裁剪。
    """
    if not items:
        raise ValueError("至少需要提供 1 张工艺品图片才能制包")

    seasons_list = list(seasons or [])
    fmt_upper = fmt.strip().upper()
    if fmt_upper not in {"AT", "CP", "BOTH"}:
        raise ValueError(f"不支持的导出格式：{fmt}")

    # 第 1 步：逐张做 16×32 踩地对齐与尺寸超限检查
    aligned_records: list[tuple[CraftableInfo, Image.Image, str, tuple[int, int], bool]] = []
    oversized_warnings: list[str] = []

    for item in items:
        ready_img, is_over, orig_size = align_craftable_image(item.source_image)
        if is_over:
            msg = (
                f"⚠ 尺寸超限：{item.style_name}（目标：{item.craftable.display_name}）"
                f"原始尺寸为 {orig_size[0]}×{orig_size[1]}，超出标准工艺品 16×32（未做静默裁剪，请先裁剪或拆分）"
            )
            oversized_warnings.append(msg)
        aligned_records.append((item.craftable, ready_img, item.style_name, orig_size, is_over))

    if oversized_warnings and not allow_oversized:
        raise ValueError("\n".join(oversized_warnings))

    # 第 2 步：按 sprite_index 分组（同工艺品合并多变体，重名不同 ID 互不干扰）
    grouped: dict[int, tuple[CraftableInfo, list[tuple[Image.Image, str, tuple[int, int], bool]]]] = {}
    for craftable, ready_img, style_name, orig_size, is_over in aligned_records:
        if craftable.sprite_index not in grouped:
            grouped[craftable.sprite_index] = (craftable, [])
        grouped[craftable.sprite_index][1].append((ready_img, style_name, orig_size, is_over))

    result = CraftablePackResult(
        oversized_warnings=list(oversized_warnings),
        total_items=len(items),
        unique_craftables=len(grouped),
    )

    safe_author = re.sub(r"[^A-Za-z0-9_]", "", author) or "Player"
    safe_mod = re.sub(r"[^A-Za-z0-9_]", "", mod_name) or "CustomCraftables"
    out_root = Path(output_root)

    # 第 3 步：导出 AT 8.1.1 包
    if fmt_upper in {"AT", "BOTH"}:
        at_entries: list[ATTextureEntry] = []
        at_report = ConversionReport(
            source_mod_dir=out_root,
            mod_name=mod_name,
            title="工艺品制包报告（AT 8.1.1）",
        )
        for warn in oversized_warnings:
            at_report.warnings.append(warn)

        for craftable, variants in grouped.values():
            at_entries.append(
                ATTextureEntry(
                    at_type="Craftable",
                    item_name=craftable.item_name,
                    texture_width=CRAFTABLE_TILE_WIDTH,
                    texture_height=CRAFTABLE_TILE_HEIGHT,
                    seasons=list(seasons_list),
                    source_images=[img for img, _, _, _ in variants],
                    has_paint_mask=False,
                    item_id=craftable.item_id if craftable.is_duplicate_name else "",
                )
            )

            report_name = (
                f"{craftable.display_name} [ID:{craftable.item_id}]"
                if craftable.is_duplicate_name
                else craftable.display_name
            )
            notes: list[str] = [f"工艺品格 #{craftable.sprite_index}，共 {len(variants)} 款变体"]
            if craftable.is_duplicate_name:
                notes.append(f"重名工艺品已按 AT 规范使用 ItemId='{craftable.item_id}'")
            if any(orig != (16, 32) and not over for _, _, orig, over in variants):
                notes.append("小于 16×32 的图片已自动水平居中、底部踩地对齐")

            at_warn = get_craftable_warning(craftable.item_name)
            if at_warn:
                notes.append(at_warn)
                wline = f"{report_name}（格 #{craftable.sprite_index}）：{at_warn}"
                if wline not in at_report.warnings:
                    at_report.warnings.append(wline)
                if wline not in result.craftable_warnings:
                    result.craftable_warnings.append(wline)

            at_report.converted.append(
                ConvertedRecord(
                    item_name=report_name,
                    at_type="Craftable",
                    seasons=list(seasons_list),
                    source_file=" + ".join(sn for _, sn, _, _ in variants),
                    size_text="16x32",
                    diff_ratio=1.0,
                    note="；".join(notes),
                )
            )

        fake_manifest = ModManifest(
            name=mod_name,
            author=author,
            version="1.0.0",
            description="Custom Craftables pack.",
            unique_id=f"{safe_author}.{safe_mod}",
            content_pack_for="Pathoschild.ContentPatcher",
        )
        at_dir = write_at_pack(
            cp_manifest=fake_manifest,
            source_folder_name=mod_name,
            entries=at_entries,
            output_root=out_root,
            at_min_version=at_min_version,
        )
        at_report.output_dir = at_dir
        save_report(at_report, at_dir / "转换报告.txt")
        result.at_dir = at_dir

    # 第 4 步：导出 CP 1.6 包（严格 EditImage + 16×32 ToArea，严禁 Load；多图生成 GMCM）
    if fmt_upper in {"CP", "BOTH"}:
        cp_entries: list[CPImageEntry] = []
        config_schema: dict[str, dict] = {}
        cp_report = ConversionReport(
            source_mod_dir=out_root,
            mod_name=mod_name,
            title="工艺品制包报告（CP 1.6 EditImage）",
        )
        for warn in oversized_warnings:
            cp_report.warnings.append(warn)

        for craftable, variants in grouped.values():
            file_base = (
                f"{craftable.item_name}_{craftable.item_id}"
                if craftable.is_duplicate_name
                else craftable.item_name
            )
            report_name = (
                f"{craftable.display_name} [ID:{craftable.item_id}]"
                if craftable.is_duplicate_name
                else craftable.display_name
            )
            notes = [
                f"已生成 EditImage 局部补丁（格 #{craftable.sprite_index}，ToArea={craftable.x},{craftable.y},16×32）"
            ]
            if any(orig != (16, 32) and not over for _, _, orig, over in variants):
                notes.append("小于 16×32 的图片已自动水平居中、底部踩地对齐")

            if len(variants) > 1:
                option_key = re.sub(r"[^A-Za-z0-9_]", "", file_base) + "_Style"
                style_names: list[str] = []
                used_lower: set[str] = set()
                for idx_v, (_img, raw_sn, _orig, _over) in enumerate(variants, start=1):
                    clean_sn = raw_sn.replace(",", "_").strip() or f"Style{idx_v}"
                    cand = clean_sn
                    c_i = 2
                    while cand.lower() in used_lower or cand.lower() == "vanilla":
                        cand = f"{clean_sn}_{c_i}"
                        c_i += 1
                    used_lower.add(cand.lower())
                    style_names.append(cand)

                config_schema[option_key] = {
                    "AllowValues": ", ".join(["Vanilla"] + style_names),
                    "Default": style_names[0],
                    "Description": f"在游戏内 GMCM 菜单切换 {report_name} 的外观款式",
                }
                notes.append(f"已合并 {len(variants)} 款变体并生成 GMCM 菜单项 '{option_key}'")

                for (img, _raw_sn, _orig, _over), sn in zip(variants, style_names):
                    cp_entries.append(
                        CPImageEntry(
                            target=CRAFTABLES_CP_TARGET,
                            source_image=img,
                            asset_filename=f"{file_base}_{sn}.png",
                            seasons=list(seasons_list),
                            to_area=craftable.to_area,
                            action="EditImage",
                            when_extra={option_key: sn},
                        )
                    )
            else:
                img, _raw_sn, _orig, _over = variants[0]
                cp_entries.append(
                    CPImageEntry(
                        target=CRAFTABLES_CP_TARGET,
                        source_image=img,
                        asset_filename=f"{file_base}.png",
                        seasons=list(seasons_list),
                        to_area=craftable.to_area,
                        action="EditImage",
                    )
                )

            cp_warn = get_craftable_at_to_cp_warning(craftable.item_name)
            if cp_warn:
                notes.append(cp_warn)
                wline = f"{report_name}（格 #{craftable.sprite_index}）：{cp_warn}"
                if wline not in cp_report.warnings:
                    cp_report.warnings.append(wline)
                if wline not in result.craftable_warnings:
                    result.craftable_warnings.append(wline)

            cp_report.converted.append(
                ConvertedRecord(
                    item_name=report_name,
                    at_type="Craftable",
                    seasons=list(seasons_list),
                    source_file=" + ".join(sn for _, sn, _, _ in variants),
                    size_text="16x32",
                    diff_ratio=1.0,
                    note="；".join(notes),
                )
            )

        cp_dir = write_cp_pack(
            mod_name=mod_name,
            entries=cp_entries,
            output_root=out_root,
            author=author,
            description=format_converted_description(
                "Custom Craftables pack.",
                conversion_tag="Generated CP Pack",
                fallback="Custom Craftables pack (Generated CP Pack).",
            ),
            config_schema=config_schema or None,
        )
        cp_report.output_dir = cp_dir
        save_report(cp_report, cp_dir / "转换报告.txt")
        result.cp_dir = cp_dir

    return result
