"""
模块 1.5（下）：命令行主入口与核心转换流水线

这个文件把前面写好的 5 个小积木串成一条完整流水线：
  1. cp_parser      -> 读懂 CP Mod，展开 {{season}}
  2. vanilla_lookup -> 查原版数据，筛掉不支持的类型
  3. image_diff     -> 像素对比，筛掉没真正修改的图
  4. at_writer      -> 写出规范的 [AT] 文件夹和 json/png
  5. report         -> 打印并保存中文转换报告

以后做 Phase 2 桌面 GUI 时，界面只需要直接调用这里的 convert_cp_to_at() 函数即可！
"""

import argparse
from pathlib import Path

from src.at_writer import ATTextureEntry, DEFAULT_AT_MIN_VERSION, write_at_pack
from src.cp_parser import LoadTask, SkippedEntry, parse_cp_mod
from src.image_diff import (
    ImageInput,
    apply_edit_image,
    compare_with_vanilla,
    crop_image,
    diff_tilesheet_cells,
)
from src.report import ConversionReport, ConvertedRecord, format_report_text, save_report
from src.vanilla_lookup import (
    CRAFTABLE_SHEET_COLS,
    CRAFTABLE_TILE_HEIGHT,
    CRAFTABLE_TILE_WIDTH,
    GATE_TEXTURE_HEIGHT,
    GATE_TEXTURE_WIDTH,
    GATE_TO_AREA,
    VanillaLookup,
)


def _boxes_intersect(
    box_a: tuple[int, int, int, int],
    box_b: tuple[int, int, int, int],
) -> bool:
    """判断两个 (左, 上, 右, 下) 像素矩形是否有交集。"""
    return not (
        box_a[2] <= box_b[0]
        or box_a[0] >= box_b[2]
        or box_a[3] <= box_b[1]
        or box_a[1] >= box_b[3]
    )


def _find_sources_for_cell(
    group_tasks: list[LoadTask],
    cell_box: tuple[int, int, int, int],
) -> str:
    """
    找出同一组 Load / EditImage 任务中实际覆盖到某一个工艺品格子的源文件名，
    让中文转换报告能精准标出每个工艺品来自哪张源图（如 Chest.png / furnace.png）。
    """
    matched: list[str] = []
    for task in group_tasks:
        if task.action == "Load" or task.to_area is None:
            matched.append(task.source_image.name)
        else:
            task_box = task.to_area.to_crop_box()
            if _boxes_intersect(task_box, cell_box):
                matched.append(task.source_image.name)
    unique_names = list(dict.fromkeys(matched))
    if not unique_names:
        unique_names = list(dict.fromkeys(t.source_image.name for t in group_tasks))
    return " + ".join(unique_names)


def convert_cp_to_at(
    mod_dir: Path | str,
    vanilla_dir: Path | str = "vanilla",
    output_root: Path | str = "output",
    at_min_version: str = DEFAULT_AT_MIN_VERSION,
) -> ConversionReport:
    """
    核心转换函数：传入一个 CP Mod 文件夹，执行全套转换并返回中文报告对象。
    """
    mod_path = Path(mod_dir)

    # 第 1 步：解析 CP Mod
    parsed = parse_cp_mod(mod_path)
    report = ConversionReport(
        source_mod_dir=mod_path,
        mod_name=parsed.manifest.name,
        skipped=list(parsed.skipped),  # 先把解析阶段跳过的记录收进来
    )

    # 第 2 步：加载原版数据索引
    lookup_tool = VanillaLookup(vanilla_dir)

    # 按 (目标路径小写, 季节元组, 款式变体键) 把任务归组：
    # - 同一款式的多个 EditImage 会按顺序叠合成一张效果图；
    # - 来自 ConfigSchema 的不同款式（variant_key 不同）会分别保留，最终合并成 AT 多变体！
    task_groups: dict[tuple[str, tuple[str, ...], str], list[LoadTask]] = {}
    for task in parsed.tasks:
        key = (task.target.lower(), tuple(task.seasons), task.variant_key)
        task_groups.setdefault(key, []).append(task)

    # 用字典按 (类型, 物品名, 季节元组) 分组，同一物品同季节有多张图会自动合并成多变体
    grouped_entries: dict[tuple[str, str, tuple[str, ...]], ATTextureEntry] = {}
    # 记录已加入的 Gate 图像字节指纹，防止逗号多目标（Fence1/2/3/5）反向转 AT 时重复展开为 16 个变体
    seen_gate_signatures: set[tuple[tuple[str, ...], bytes]] = set()

    for (_target_lower, season_tuple, variant_key), group_tasks in task_groups.items():
        first_task = group_tasks[0]
        season_label = "/".join(season_tuple) if season_tuple else "全季节"
        source_names = " + ".join(dict.fromkeys(t.source_image.name for t in group_tasks))
        group_desc = f"{first_task.target}（{season_label}）<- {source_names}"

        # 查原版：判断 AT 支不支持，并拿到 1 个或多个原版素材切片（普通建筑 1 个，农舍 4 个）
        lookup_res = lookup_tool.lookup(first_task.target)
        if not lookup_res.supported or not lookup_res.assets:
            report.skipped.append(
                SkippedEntry(description=group_desc, reason=lookup_res.skip_reason)
            )
            continue

        # 先把这一组里所有的 Load / EditImage 按顺序合成出“最终整张贴图”
        vanilla_base_path = lookup_res.assets[0].vanilla_image
        composed_image: ImageInput | None = None
        used_edit_image = False

        for task in group_tasks:
            if task.action == "Load":
                # Load 表示直接换掉整张底图
                composed_image = task.source_image
            else:
                # EditImage 表示在当前底图（如果之前没 Load 过，就拿原版贴图当底图）上局部贴图
                used_edit_image = True
                current_base = composed_image if composed_image is not None else vanilla_base_path
                from_box = task.from_area.to_crop_box() if task.from_area else None
                to_pos = (task.to_area.x, task.to_area.y) if task.to_area else (0, 0)
                try:
                    composed_image = apply_edit_image(
                        base_image=current_base,
                        source_image=task.source_image,
                        from_box=from_box,
                        to_pos=to_pos,
                        patch_mode=task.patch_mode,
                    )
                except ValueError as exc:
                    report.skipped.append(
                        SkippedEntry(
                            description=f"{task.target}（{season_label}）<- {task.source_image.name}",
                            reason=f"EditImage 合成失败：{exc}",
                        )
                    )
                    composed_image = None
                    break

        if composed_image is None:
            continue

        # 特殊识别：若针对 LooseSprites/Fence1/2/3/5 的这一组全是只修改门区域 (0, 128, 48, 224) 的 EditImage，
        # 自动切出 48×224 作为独立的 AT Gate（门）导出，并按像素指纹去重，避免逗号四目标重复生成 16 个变体！
        is_pure_gate_patch = (
            _target_lower
            in {
                "loosesprites/fence1",
                "loosesprites/fence2",
                "loosesprites/fence3",
                "loosesprites/fence5",
            }
            and all(
                t.action == "EditImage"
                and t.to_area is not None
                and (t.to_area.x, t.to_area.y, t.to_area.width, t.to_area.height) == GATE_TO_AREA
                for t in group_tasks
            )
        )
        if is_pure_gate_patch:
            gx, gy, gw, gh = GATE_TO_AREA
            gate_crop_box = (gx, gy, gx + gw, gy + gh)
            mod_gate = crop_image(composed_image, gate_crop_box)
            vanilla_gate = crop_image(vanilla_base_path, gate_crop_box)
            diff = compare_with_vanilla(mod_gate, vanilla_gate)
            if not diff.changed:
                report.skipped.append(
                    SkippedEntry(
                        description=f"Gate（{season_label}）<- {source_names}",
                        reason="与原版门贴图像素完全一致，未做修改，无需导出",
                    )
                )
                continue

            gate_sig = (season_tuple, mod_gate.tobytes())
            if gate_sig in seen_gate_signatures:
                continue
            seen_gate_signatures.add(gate_sig)

            notes: list[str] = []
            if variant_key:
                notes.append(f"多配色款式：{variant_key}")
            notes.append("已识别为栅栏门区域（48×224）局部补丁，独立导出为 Gate（多栅栏目标已自动去重）")

            group_key = ("Craftable", "Gate", season_tuple)
            if group_key not in grouped_entries:
                grouped_entries[group_key] = ATTextureEntry(
                    at_type="Craftable",
                    item_name="Gate",
                    texture_width=GATE_TEXTURE_WIDTH,
                    texture_height=GATE_TEXTURE_HEIGHT,
                    seasons=list(season_tuple),
                    source_images=[mod_gate],
                    has_paint_mask=False,
                )
            else:
                grouped_entries[group_key].source_images.append(mod_gate)

            report.converted.append(
                ConvertedRecord(
                    item_name="Gate",
                    at_type="Craftable",
                    seasons=list(season_tuple),
                    source_file=source_names,
                    size_text=f"{GATE_TEXTURE_WIDTH}x{GATE_TEXTURE_HEIGHT}",
                    diff_ratio=diff.diff_ratio,
                    note="；".join(notes),
                )
            )
            continue

        # 工艺品图集（TileSheets/Craftables）专用分支：一次载入整张图，按 16×32 逐格差分
        # 兼容 1.5 较矮图集（不越界），且只导出真正发生像素变化的原版工艺品
        is_craftables_sheet = (
            lookup_res.assets[0].at_type == "Craftable"
            and lookup_res.assets[0].sprite_index is not None
        )
        if is_craftables_sheet:
            asset_by_index = {
                a.sprite_index: a for a in lookup_res.assets if a.sprite_index is not None
            }
            changed_cells = diff_tilesheet_cells(
                mod_image=composed_image,
                vanilla_image=vanilla_base_path,
                tile_width=CRAFTABLE_TILE_WIDTH,
                tile_height=CRAFTABLE_TILE_HEIGHT,
                cols=CRAFTABLE_SHEET_COLS,
                indices=list(asset_by_index.keys()),
            )
            if not changed_cells:
                report.skipped.append(
                    SkippedEntry(
                        description=group_desc,
                        reason="与原版 TileSheets/Craftables 贴图像素完全一致，未做修改，无需导出",
                    )
                )
                continue

            for cell in changed_cells:
                asset = asset_by_index[cell.sprite_index]
                cell_source = _find_sources_for_cell(group_tasks, cell.crop_box)

                notes: list[str] = []
                if variant_key:
                    notes.append(f"多配色款式：{variant_key}")
                if used_edit_image:
                    notes.append("通过 EditImage 裁剪合成")
                notes.append(f"工艺品格 #{cell.sprite_index}")
                if asset.is_duplicate_name:
                    notes.append(f"重名工艺品已使用 ItemId='{asset.item_id}' 独立导出")
                base_display = f"{asset.zh_name} ({asset.item_name})" if asset.zh_name else asset.item_name
                display_name = (
                    f"{base_display} [ID:{asset.item_id}]"
                    if asset.is_duplicate_name
                    else base_display
                )
                if asset.warning:
                    notes.append(asset.warning)
                    warn_line = f"{display_name}（格 #{cell.sprite_index}）：{asset.warning}"
                    if warn_line not in report.warnings:
                        report.warnings.append(warn_line)

                # 重名工艺品（如 8 个 Rarecrow）按 item_id 分组，既不会互相覆盖，又能正常合并同一 ID 的多配色
                unique_ident = f"id:{asset.item_id}" if asset.is_duplicate_name else asset.item_name
                group_key = (asset.at_type, unique_ident, season_tuple)
                if group_key not in grouped_entries:
                    grouped_entries[group_key] = ATTextureEntry(
                        at_type=asset.at_type,
                        item_name=asset.item_name,
                        texture_width=asset.texture_width,
                        texture_height=asset.texture_height,
                        seasons=list(season_tuple),
                        source_images=[cell.mod_tile],
                        has_paint_mask=False,
                        item_id=asset.item_id if asset.is_duplicate_name else "",
                    )
                else:
                    grouped_entries[group_key].source_images.append(cell.mod_tile)

                report.converted.append(
                    ConvertedRecord(
                        item_name=display_name,
                        at_type=asset.at_type,
                        seasons=list(season_tuple),
                        source_file=cell_source,
                        size_text=f"{asset.texture_width}x{asset.texture_height}",
                        diff_ratio=cell.diff.diff_ratio,
                        note="；".join(notes),
                    )
                )
            continue

        # 逐个切片处理（普通建筑循环 1 次；农舍自动循环 Farmhouse_0 ~ Farmhouse_3）
        for asset in lookup_res.assets:
            item_desc = (
                f"{asset.item_name}（{season_label}）<- {source_names}"
                if asset.crop_box
                else group_desc
            )

            # 如果该素材需要切图（如农舍 houses.png），把合成后的图和原版图都切出对应那一格
            if asset.crop_box:
                try:
                    mod_ready = crop_image(composed_image, asset.crop_box)
                    vanilla_ready = crop_image(asset.vanilla_image, asset.crop_box)
                except ValueError as exc:
                    report.skipped.append(
                        SkippedEntry(description=item_desc, reason=f"切图失败：{exc}")
                    )
                    continue
            else:
                mod_ready = composed_image
                vanilla_ready = asset.vanilla_image

            # 第 3 步：像素差分，确认这一块确实和原版不一样
            diff = compare_with_vanilla(mod_ready, vanilla_ready)
            if not diff.changed:
                report.skipped.append(
                    SkippedEntry(
                        description=item_desc,
                        reason="与原版贴图像素完全一致，未做修改，无需导出",
                    )
                )
                continue

            # 收集额外提醒信息（例如 ConfigSchema 多配色、EditImage 合成、自动切分、涂装遮罩或尺寸变化）
            notes: list[str] = []
            if variant_key:
                notes.append(f"多配色款式：{variant_key}")
            if used_edit_image:
                notes.append("通过 EditImage 裁剪合成")
            if asset.crop_box:
                notes.append("已从复合大图自动切分")
            if asset.at_type == "Building" and asset.has_paint_mask:
                notes.append("已自动设置 IgnoreBuildingColorMask=true")
            if not diff.size_matched:
                notes.append(
                    f"Mod 图片尺寸 {diff.mod_size[0]}x{diff.mod_size[1]} 与原版 "
                    f"{diff.vanilla_size[0]}x{diff.vanilla_size[1]} 不同"
                )

            # 加入待写出的分组字典
            group_key = (asset.at_type, asset.item_name, season_tuple)
            if group_key not in grouped_entries:
                grouped_entries[group_key] = ATTextureEntry(
                    at_type=asset.at_type,
                    item_name=asset.item_name,
                    texture_width=asset.texture_width,
                    texture_height=asset.texture_height,
                    seasons=list(season_tuple),
                    source_images=[mod_ready],
                    has_paint_mask=asset.has_paint_mask,
                )
            else:
                grouped_entries[group_key].source_images.append(mod_ready)

            # 记一笔成功记录，供报告展示
            report.converted.append(
                ConvertedRecord(
                    item_name=asset.item_name,
                    at_type=asset.at_type,
                    seasons=list(season_tuple),
                    source_file=source_names,
                    size_text=f"{asset.texture_width}x{asset.texture_height}",
                    diff_ratio=diff.diff_ratio,
                    note="；".join(notes),
                )
            )

    # 第 4 步：只要有至少 1 项可转换内容，就写出 [AT] 文件夹并保存报告
    if grouped_entries:
        output_dir = write_at_pack(
            cp_manifest=parsed.manifest,
            source_folder_name=parsed.manifest.name or mod_path.name,
            entries=list(grouped_entries.values()),
            output_root=output_root,
            at_min_version=at_min_version,
        )
        report.output_dir = output_dir
        save_report(report, output_dir / "转换报告.txt")

    return report


def build_arg_parser() -> argparse.ArgumentParser:
    """配置命令行参数，方便在终端直接运行。"""
    parser = argparse.ArgumentParser(
        description="把星露谷物语 1.6 的 Content Patcher (CP) 美化 Mod 转换为 Alternative Textures (AT) 格式。"
    )
    parser.add_argument(
        "mod_dir",
        nargs="?",
        default="samples/[CP] Goroke's Water Obelisk",
        help="要转换的 CP Mod 文件夹路径（不填时默认测试水之方尖碑样本）",
    )
    parser.add_argument(
        "--vanilla",
        default="vanilla",
        help="解包后的 1.6 原版素材目录（默认：vanilla）",
    )
    parser.add_argument(
        "--output",
        default="output",
        help="转换结果的输出目录（默认：output）",
    )
    parser.add_argument(
        "--at-version",
        default=DEFAULT_AT_MIN_VERSION,
        help=f"manifest.json 中填写的 AT 最低版本（默认：{DEFAULT_AT_MIN_VERSION}）",
    )
    return parser


def main() -> None:
    """命令行程序入口。"""
    args = build_arg_parser().parse_args()
    report = convert_cp_to_at(
        mod_dir=args.mod_dir,
        vanilla_dir=args.vanilla,
        output_root=args.output,
        at_min_version=args.at_version,
    )
    print(format_report_text(report))
    if report.output_dir:
        print(f"\n转换报告已同步保存到：{report.output_dir / '转换报告.txt'}")


if __name__ == "__main__":
    main()
