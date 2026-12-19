"""
模块 C.1：Alternative Textures (AT) 解析器 & AT 转 CP 转换流水线

这个文件负责两件事：
1. 读懂一个 [AT] Mod 文件夹里的 manifest.json、Textures/ 下所有 texture.json，
   同时兼容新版拆分图（texture_0.png...）和旧版整图（texture.png 按行裁切）；
2. 把解析出来的建筑贴图反向映射回 CP 的 Target（含农舍 ToArea），
   调用 cp_writer.py 生成规范的 [CP] Mod 和中文转换报告。
"""

from dataclasses import dataclass, field
from pathlib import Path
import re

from PIL import Image

from src.at_writer import AT_FRAMEWORK_ID, format_converted_description
from src.cp_parser import ModManifest, SkippedEntry, load_json5_file, parse_manifest
from src.cp_writer import CPImageEntry, write_cp_pack
from src.report import ConversionReport, ConvertedRecord, format_report_text, save_report
from src.vanilla_lookup import (
    CRAFTABLES_CP_TARGET,
    CRAFTABLE_TILE_HEIGHT,
    CRAFTABLE_TILE_WIDTH,
    BuildingOption,
    FenceInfo,
    VanillaLookup,
    get_craftable_at_to_cp_warning,
)


def _resolve_fence_or_gate(lookup_tool: VanillaLookup, item: ATVariationItem) -> FenceInfo | None:
    """尝试把一条 AT Craftable 解析为 1.6 原版栅栏（Wood/Stone/Iron/Hardwood Fence）或门（Gate）。"""
    if item.is_item_id:
        return (
            lookup_tool.get_fence_or_gate_by_id(item.item_name)
            or lookup_tool.get_fence_or_gate_by_name(item.item_name)
        )
    return (
        lookup_tool.get_fence_or_gate_by_name(item.item_name)
        or lookup_tool.get_fence_or_gate_by_id(item.item_name)
    )

# 用来匹配拆分图文件名 texture_0.png、texture_1.png ... 并提取编号用于排序
SPLIT_TEXTURE_PATTERN = re.compile(r"^texture_(\d+)\.png$", re.IGNORECASE)


@dataclass
class ATVariationItem:
    """从 AT 的一个 texture.json 里解析出的单个物品/季节项（可能含多款变体图）。"""

    at_type: str
    item_name: str
    seasons: list[str]
    texture_width: int
    texture_height: int
    variations: list[Path | Image.Image]  # 每一款变体的图片（文件路径或切好的内存图）
    source_folder: str                    # 来自 Textures/ 下的哪个子目录（方便写报告）
    variation_names: list[str] = field(default_factory=list)  # 可选：每款变体的自定义名称（来自 ManualVariations）
    is_item_id: bool = False              # True 表示 item_name 实际来自 texture.json 的 ItemId / CollectiveIds


@dataclass
class ParsedATMod:
    """整个 AT Mod 解析完成后的打包结果。"""

    mod_dir: Path
    manifest: ModManifest
    items: list[ATVariationItem] = field(default_factory=list)
    skipped: list[SkippedEntry] = field(default_factory=list)


def extract_at_variation_images(
    entry_dir: Path,
    texture_width: int,
    texture_height: int,
    declared_variations: int,
) -> list[Path | Image.Image]:
    """
    严格按照 docs/at-wiki/Creating-a-Content-Pack.md 提取该目录下的所有变体图片：
    - 规则 1：如果同时存在 texture.png 和 texture_#.png，AT 优先使用 texture.png；
    - 规则 2：如果使用 texture.png，按每行 TextureHeight 高、TextureWidth 宽切出每个变体；
    - 规则 3：否则读取所有 texture_0.png / texture_1.png ... 按编号从小到大排列。
    """
    single_png = entry_dir / "texture.png"
    if single_png.is_file():
        images: list[Path | Image.Image] = []
        with Image.open(single_png) as img:
            rgba = img.convert("RGBA")
            img_w, img_h = rgba.size

            # 计算整张图里竖着排了多少款变体
            max_rows = img_h // texture_height if texture_height > 0 else 1
            count = min(declared_variations, max_rows) if declared_variations > 0 else max_rows
            crop_w = min(texture_width, img_w) if texture_width > 0 else img_w

            for idx in range(max(1, count)):
                top = idx * texture_height
                bottom = min(top + texture_height, img_h)
                if bottom <= top:
                    break
                images.append(rgba.crop((0, top, crop_w, bottom)))
        return images

    # 找所有 split textures（texture_0.png, texture_1.png ...）并按数字编号排序
    numbered_files: list[tuple[int, Path]] = []
    for file_path in entry_dir.iterdir():
        if not file_path.is_file():
            continue
        match = SPLIT_TEXTURE_PATTERN.match(file_path.name)
        if match:
            numbered_files.append((int(match.group(1)), file_path))

    numbered_files.sort(key=lambda pair: pair[0])
    return [path for _, path in numbered_files]


def parse_at_mod(mod_dir: Path | str) -> ParsedATMod:
    """解析一个 AT Mod 文件夹，返回身份证信息、所有贴图项以及跳过记录。"""
    mod_path = Path(mod_dir)
    if not mod_path.is_dir():
        raise NotADirectoryError(f"找不到 Mod 文件夹：{mod_path}")

    manifest = parse_manifest(mod_path)
    if manifest.content_pack_for.lower() != AT_FRAMEWORK_ID.lower():
        raise ValueError(
            f"这个 Mod 不是 Alternative Textures 内容包（ContentPackFor={manifest.content_pack_for!r}）"
        )

    textures_root = mod_path / "Textures"
    if not textures_root.is_dir():
        raise FileNotFoundError(f"在这个 AT Mod 里找不到 Textures 文件夹：{mod_path}")

    result = ParsedATMod(mod_dir=mod_path, manifest=manifest)

    # AT 允许在 Textures/ 下建任意多层子目录，用 rglob 递归找到所有 texture.json
    for tex_json_path in sorted(textures_root.rglob("texture.json")):
        entry_dir = tex_json_path.parent
        rel_folder = str(entry_dir.relative_to(textures_root))

        try:
            data = load_json5_file(tex_json_path)
        except Exception as exc:
            result.skipped.append(
                SkippedEntry(description=rel_folder, reason=f"读取 texture.json 失败：{exc}")
            )
            continue

        at_type = str(data.get("Type", "")).strip()
        seasons = [str(s).strip() for s in (data.get("Seasons") or []) if str(s).strip()]

        try:
            tex_w = int(data.get("TextureWidth", 0))
            tex_h = int(data.get("TextureHeight", 0))
        except (TypeError, ValueError):
            tex_w, tex_h = 0, 0

        # 统计声明了多少个变体（支持 Variations 或 ManualVariations，顺便读取自定义名称）
        manual_vars = data.get("ManualVariations")
        variation_names: list[str] = []
        if isinstance(manual_vars, list) and manual_vars:
            valid_manuals = [v for v in manual_vars if isinstance(v, dict) and v.get("Id", 0) != -1]
            declared_count = len(valid_manuals)
            for idx_m, mv in enumerate(valid_manuals, start=1):
                custom_n = str(mv.get("Name", "")).strip()
                variation_names.append(custom_n or f"Style{idx_m}")
        else:
            try:
                declared_count = int(data.get("Variations", 1))
            except (TypeError, ValueError):
                declared_count = 1

        # 读取 ItemName（也兼容 CollectiveNames / ItemId / CollectiveIds）
        item_names: list[str] = []
        is_item_id = False
        if data.get("ItemId"):
            item_names.append(str(data["ItemId"]).strip())
            is_item_id = True
        elif isinstance(data.get("CollectiveIds"), list):
            item_names.extend(str(n).strip() for n in data["CollectiveIds"] if str(n).strip())
            is_item_id = True
        elif data.get("ItemName"):
            item_names.append(str(data["ItemName"]).strip())
        elif isinstance(data.get("CollectiveNames"), list):
            item_names.extend(str(n).strip() for n in data["CollectiveNames"] if str(n).strip())

        if not item_names:
            result.skipped.append(
                SkippedEntry(
                    description=rel_folder,
                    reason="texture.json 缺少 ItemName / ItemId 字段，无法识别目标物品",
                )
            )
            continue

        # 提取所有变体图片（自动兼容 texture.png 和 texture_#.png）
        variation_imgs = extract_at_variation_images(entry_dir, tex_w, tex_h, declared_count)
        if not variation_imgs:
            result.skipped.append(
                SkippedEntry(
                    description=f"{rel_folder} ({', '.join(item_names)})",
                    reason="目录下找不到 texture.png 或 texture_0.png 图片文件",
                )
            )
            continue

        for name in item_names:
            result.items.append(
                ATVariationItem(
                    at_type=at_type,
                    item_name=name,
                    seasons=seasons,
                    texture_width=tex_w,
                    texture_height=tex_h,
                    variations=variation_imgs,
                    source_folder=rel_folder,
                    variation_names=variation_names,
                    is_item_id=is_item_id,
                )
            )

    return result


def convert_at_to_cp(
    mod_dir: Path | str,
    vanilla_dir: Path | str = "vanilla",
    output_root: Path | str = "output",
    variation_index: int = 0,
    use_gmcm_for_variants: bool = True,
) -> ConversionReport:
    """
    核心转换函数：把一个 [AT] Mod 文件夹自动转换为规范的 [CP] Mod 文件夹。
    - 当 use_gmcm_for_variants=True（默认）且某个 AT 物品有多款变体时：
      导出全部变体，并自动在 content.json 生成 ConfigSchema 供游戏内 GMCM 菜单自由切换！
    - 当 use_gmcm_for_variants=False 时：只导出第 variation_index 款。
    """
    mod_path = Path(mod_dir)
    parsed = parse_at_mod(mod_path)

    report = ConversionReport(
        source_mod_dir=mod_path,
        mod_name=parsed.manifest.name,
        skipped=list(parsed.skipped),
        title="AT 转 CP 自动转换报告",
    )

    # 建立“建筑 ItemName(小写) -> BuildingOption”的反向查表字典
    lookup_tool = VanillaLookup(vanilla_dir)
    building_map: dict[str, BuildingOption] = {
        b.item_name.lower(): b for b in lookup_tool.list_all_buildings()
    }

    cp_entries: list[CPImageEntry] = []
    config_schema: dict[str, dict] = {}

    # 预扫描：检查包内是否同时包含任意原版栅栏（Fence1/2/3/5），
    # 以便 Gate 生成 GMCM 选款时默认设为 FollowFence，避免无意覆盖栅栏自带门
    has_any_fence_in_pack = any(
        it.at_type.lower() == "craftable"
        and (fg := _resolve_fence_or_gate(lookup_tool, it)) is not None
        and not fg.is_gate
        for it in parsed.items
    )

    for item in parsed.items:
        season_label = "/".join(item.seasons) if item.seasons else "全季节"
        item_desc = f"[{item.at_type}] {item.item_name}（{season_label}）<- {item.source_folder}"
        at_type_lower = item.at_type.lower()
        force_gmcm_with_follow_fence = False

        # 当前版本支持 Building 建筑、Craftable 工艺品以及原版栅栏/门
        if at_type_lower == "building":
            building = building_map.get(item.item_name.lower())
            if not building:
                report.skipped.append(
                    SkippedEntry(
                        description=item_desc,
                        reason=f"在原版建筑列表中找不到 '{item.item_name}'（可能是第三方 Mod 建筑）",
                    )
                )
                continue
            resolved_name = building.item_name
            file_base_name = building.item_name
            report_item_name = building.item_name
            cp_target = building.cp_target
            to_area = building.to_area
            force_action = ""
            extra_type_notes: list[str] = []
            if building.to_area is not None:
                extra_type_notes.append("已自动转为 EditImage 局部替换农舍对应等级")
        elif at_type_lower == "craftable":
            fence_or_gate = _resolve_fence_or_gate(lookup_tool, item)
            if fence_or_gate is not None:
                resolved_name = fence_or_gate.item_name
                file_base_name = fence_or_gate.item_name
                report_item_name = fence_or_gate.item_name
                cp_target = fence_or_gate.cp_target
                to_area = fence_or_gate.to_area
                force_action = "EditImage" if fence_or_gate.is_gate else ""
                extra_type_notes = []
                if fence_or_gate.is_gate:
                    extra_type_notes.append(
                        "已强制转为 EditImage 局部补丁（同步覆盖 4 张栅栏图的门区域 ToArea=0,128,48×224），不覆盖栅栏本体"
                    )
                    if has_any_fence_in_pack and use_gmcm_for_variants:
                        force_gmcm_with_follow_fence = True
                        gate_warn = (
                            "Gate（门）：CP 模式下门与栅栏共用 LooseSprites/Fence1/2/3/5 下半区（Y=128..352，48×224）；"
                            "因包内同时包含栅栏，已将 GMCM 选项 Gate_Style 默认设为 FollowFence（默认沿用各栅栏自带门，可在游戏内按需切换覆盖全部 4 种栅栏的独立门款式）"
                        )
                    else:
                        gate_warn = (
                            "Gate（门）：CP 模式下门与栅栏共用 LooseSprites/Fence1/2/3/5 下半区（Y=128..352，48×224），"
                            "已强制使用 EditImage 局部补丁同步覆盖 4 张栅栏图的门区域且不覆盖栅栏本体"
                        )
                    extra_type_notes.append("⚠ " + gate_warn)
                    if gate_warn not in report.warnings:
                        report.warnings.append(gate_warn)
                else:
                    extra_type_notes.append(f"原版栅栏贴图（{cp_target}，48×352）")
            else:
                if item.is_item_id:
                    craftable = (
                        lookup_tool.get_craftable_by_id(item.item_name)
                        or lookup_tool.get_craftable_by_name(item.item_name)
                    )
                else:
                    craftable = (
                        lookup_tool.get_craftable_by_name(item.item_name)
                        or lookup_tool.get_craftable_by_id(item.item_name)
                    )
                if not craftable:
                    report.skipped.append(
                        SkippedEntry(
                            description=item_desc,
                            reason=(
                                f"在 1.6 原版工艺品（TileSheets/Craftables）与原版栅栏/门列表中均找不到 '{item.item_name}'"
                                "（可能是第三方 Mod 物品）"
                            ),
                        )
                    )
                    continue
                resolved_name = craftable.item_name
                file_base_name = (
                    f"{craftable.item_name}_{craftable.item_id}"
                    if craftable.is_duplicate_name
                    else craftable.item_name
                )
                report_item_name = (
                    f"{craftable.display_name} [ID:{craftable.item_id}]"
                    if craftable.is_duplicate_name
                    else craftable.display_name
                )
                cp_target = CRAFTABLES_CP_TARGET
                to_area = craftable.to_area
                force_action = "EditImage"
                extra_type_notes = [
                    f"已自动转为 EditImage 局部补丁（格 #{craftable.sprite_index}，ToArea={craftable.x},{craftable.y},16×32）"
                ]
                if (
                    item.texture_width > 0
                    and item.texture_height > 0
                    and (item.texture_width != CRAFTABLE_TILE_WIDTH or item.texture_height != CRAFTABLE_TILE_HEIGHT)
                ):
                    extra_type_notes.append(
                        f"原 AT 贴图声明尺寸 {item.texture_width}x{item.texture_height} 与标准工艺品 16x32 不同"
                    )
                at2cp_warn = get_craftable_at_to_cp_warning(craftable.item_name)
                if at2cp_warn:
                    extra_type_notes.append(at2cp_warn)
                    warn_line = f"{report_item_name}（格 #{craftable.sprite_index}）：{at2cp_warn}"
                    if warn_line not in report.warnings:
                        report.warnings.append(warn_line)
        else:
            report.skipped.append(
                SkippedEntry(
                    description=item_desc,
                    reason=f"当前版本 AT 转 CP 支持 Building 建筑、Craftable 工艺品与栅栏/门，暂未处理 Type='{item.at_type}'",
                )
            )
            continue

        total_vars = len(item.variations)
        season_suffix = "_" + "_".join(s.lower() for s in item.seasons) if item.seasons else ""

        # 分支 A：多款变体 + 开启 GMCM（或 Gate 与 Wood Fence 共存时强制生成 FollowFence 菜单）
        if (total_vars > 1 or force_gmcm_with_follow_fence) and use_gmcm_for_variants:
            option_key = re.sub(r"[^A-Za-z0-9_]", "", file_base_name) + "_Style"
            style_names: list[str] = []
            used_style: set[str] = set()
            for v_idx in range(total_vars):
                raw_n = (
                    item.variation_names[v_idx]
                    if v_idx < len(item.variation_names)
                    else f"Style{v_idx + 1}"
                )
                clean_n = raw_n.replace(",", "_").strip() or f"Style{v_idx + 1}"
                cand = clean_n
                c_i = 2
                while cand.lower() in used_style:
                    cand = f"{clean_n}_{c_i}"
                    c_i += 1
                used_style.add(cand.lower())
                style_names.append(cand)

            # 如果同一个物品分了多个季节，合并到同一个 GMCM 选项里，不会重复建 4 个开关！
            if option_key not in config_schema:
                if force_gmcm_with_follow_fence:
                    allow_list = ["FollowFence"] + style_names
                    default_val = "FollowFence"
                    desc_text = (
                        "在游戏内 GMCM 菜单切换 Gate 门外观（默认 FollowFence 沿用各栅栏自带门，避免覆盖）"
                    )
                else:
                    allow_list = ["Vanilla"] + style_names
                    default_val = style_names[0]
                    desc_text = f"在游戏内 GMCM 菜单切换 {report_item_name} 的外观款式"
                config_schema[option_key] = {
                    "AllowValues": ", ".join(allow_list),
                    "Default": default_val,
                    "Description": desc_text,
                }
            else:
                existing = [s.strip() for s in config_schema[option_key]["AllowValues"].split(",")]
                for sn in style_names:
                    if sn not in existing:
                        existing.append(sn)
                config_schema[option_key]["AllowValues"] = ", ".join(existing)

            for v_img, style_name in zip(item.variations, style_names):
                asset_filename = f"{file_base_name}{season_suffix}_{style_name}.png"
                cp_entries.append(
                    CPImageEntry(
                        target=cp_target,
                        source_image=v_img,
                        asset_filename=asset_filename,
                        seasons=list(item.seasons),
                        to_area=to_area,
                        action=force_action,
                        when_extra={option_key: style_name},
                    )
                )

            notes: list[str] = [f"已导出全部 {total_vars} 款变体，并自动生成 GMCM 菜单项 '{option_key}'"]
            notes.extend(extra_type_notes)

            report.converted.append(
                ConvertedRecord(
                    item_name=report_item_name,
                    at_type=item.at_type,
                    seasons=list(item.seasons),
                    source_file=item.source_folder,
                    size_text=f"{item.texture_width}x{item.texture_height}",
                    diff_ratio=1.0,
                    note="；".join(notes),
                )
            )
            continue

        # 分支 B：单变体，或用户手动关闭了 GMCM -> 按指定编号导出 1 款
        picked_idx = variation_index if 0 <= variation_index < total_vars else 0
        picked_img = item.variations[picked_idx]
        asset_filename = f"{file_base_name}{season_suffix}.png"

        cp_entries.append(
            CPImageEntry(
                target=cp_target,
                source_image=picked_img,
                asset_filename=asset_filename,
                seasons=list(item.seasons),
                to_area=to_area,
                action=force_action,
            )
        )

        notes = []
        if total_vars > 1:
            notes.append(f"原 AT 共 {total_vars} 款变体，已导出第 {picked_idx + 1} 款")
        notes.extend(extra_type_notes)

        report.converted.append(
            ConvertedRecord(
                item_name=report_item_name,
                at_type=item.at_type,
                seasons=list(item.seasons),
                source_file=item.source_folder,
                size_text=f"{item.texture_width}x{item.texture_height}",
                diff_ratio=1.0,
                note="；".join(notes),
            )
        )

    if cp_entries:
        output_dir = write_cp_pack(
            mod_name=parsed.manifest.name or mod_path.name,
            entries=cp_entries,
            output_root=output_root,
            author=parsed.manifest.author,
            version=parsed.manifest.version,
            description=format_converted_description(
                parsed.manifest.description,
                conversion_tag="Converted from AT to CP",
                fallback="Converted from Alternative Textures to Content Patcher.",
            ),
            unique_id=parsed.manifest.unique_id,
            config_schema=config_schema or None,
        )
        report.output_dir = output_dir
        save_report(report, output_dir / "转换报告.txt")

    return report


# 直接运行这个文件时，拿之前生成的 [AT] Goroke's Water Obelisk 反向转回 CP 做闭环验证！
if __name__ == "__main__":
    import tempfile
    from src.cp_parser import parse_cp_mod

    at_sample = Path("output/[AT] Goroke's Water Obelisk")
    if not at_sample.is_dir():
        raise SystemExit("请先运行一次 CP 转 AT 生成 output/[AT] Goroke's Water Obelisk 再测！")

    with tempfile.TemporaryDirectory() as tmp:
        rep = convert_at_to_cp(at_sample, output_root=tmp)
        print(format_report_text(rep))

        if rep.output_dir:
            print("\n=== 生成的 CP content.json 预览 ===")
            print((rep.output_dir / "content.json").read_text(encoding="utf-8").strip())

            # 闭环验证：再用 cp_parser 读一遍刚刚 AT 转出来的 CP！
            parsed_back = parse_cp_mod(rep.output_dir)
            print(
                f"\n[CP -> AT -> CP 闭环验证通过] "
                f"重新解析出 {len(parsed_back.tasks)} 条任务，跳过 {len(parsed_back.skipped)} 条！"
            )
