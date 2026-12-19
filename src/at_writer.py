"""
模块 1.4：Alternative Textures (AT) 内容包生成器

这个文件只负责一件事：
严格按照 docs/at-wiki/ 官方文档的规范，在 output/ 下创建完整的 [AT] Mod 文件夹，
生成顶层 manifest.json、每个物品/季节的子目录、texture.json 和拆分贴图 texture_0.png。
"""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import shutil

from PIL import Image

from src.cp_parser import ModManifest

# AT 框架的官方 UniqueID 和你确认的最低版本号
AT_FRAMEWORK_ID = "PeacefulEnd.AlternativeTextures"
DEFAULT_AT_MIN_VERSION = "8.1.1"

# Windows 文件/文件夹名中不允许出现的非法字符
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')

# 用来去掉原 Mod 文件夹名或 Mod 名开头已有的 [CP]/[AT]/(CP)/(AT) 标签（忽略大小写，保留正文大小写）
CP_PREFIX_PATTERN = re.compile(r"^(?:\s*[\[\(]\s*(?:CP|AT)\s*[\]\)]\s*)+", re.IGNORECASE)

# 统一追加的个人本地转换防二次分发声明
LOCAL_CONVERSION_NOTICE = "[Personal Local Conversion - Do NOT Redistribute]"

# 清理历史转换残留的套娃后缀，避免反复互转出现 (Converted to AT) (Converted from AT to CP)
CONVERSION_DESC_SUFFIX_PATTERN = re.compile(
    r"(?:\s*(?:\(Converted\s+(?:to\s+AT|from\s+AT\s+to\s+CP)\)|"
    r"\[Personal Local Conversion - Do NOT Redistribute\]))+\s*$",
    re.IGNORECASE,
)


def format_converted_description(raw_description: str, conversion_tag: str, fallback: str) -> str:
    """
    清理原 Description 末尾已有的转换套娃标签与声明，再统一拼上本次转换标签与本地转换声明，
    确保多次 CP <-> AT 互转也不会重复叠加。
    """
    cleaned = CONVERSION_DESC_SUFFIX_PATTERN.sub("", (raw_description or "").strip()).strip()
    if cleaned.lower() in {
        "converted from content patcher to alternative textures.",
        "converted from alternative textures to content patcher.",
    }:
        cleaned = ""
    base = f"{cleaned} ({conversion_tag})" if cleaned else fallback
    return f"{base} {LOCAL_CONVERSION_NOTICE}"


@dataclass
class ATTextureEntry:
    """
    一条准备写入 AT 内容包的贴图配置。
    对应 Textures/ 下的一个子文件夹（里面放 1 个 texture.json + 若干张 texture_#.png）。
    """

    at_type: str               # 例如 "Building"、"Craftable"
    item_name: str             # 例如 "Water Obelisk"、"Rarecrow"
    texture_width: int         # 原版贴图宽（像素）
    texture_height: int        # 原版贴图高（像素）
    seasons: list[str]                        # 生效季节，如 ["Spring"]；空列表代表全季节
    source_images: list[Path | Image.Image]   # 贴图列表：既可以是原文件路径，也可以是切好的内存图片
    has_paint_mask: bool = False              # 建筑在原版是否带涂装遮罩
    item_id: str = ""                         # 重名工艺品（如 Rarecrow）按 AT 规范填写 ItemId 精确区分


def sanitize_filename(name: str) -> str:
    """把名字里 Windows 不允许用作文件夹名的符号替换成下划线。"""
    cleaned = INVALID_FILENAME_CHARS.sub("_", name).strip().rstrip(".")
    return cleaned or "Unnamed"


def make_at_folder_name(source_folder_name: str) -> str:
    """
    把原 CP 文件夹名改成规范的 [AT] 文件夹名。
    例如："[CP] Goroke's Water Obelisk" -> "[AT] Goroke's Water Obelisk"
    """
    base_name = CP_PREFIX_PATTERN.sub("", source_folder_name).strip()
    return sanitize_filename(f"[AT] {base_name}")


def make_at_manifest_dict(
    cp_manifest: ModManifest,
    at_min_version: str = DEFAULT_AT_MIN_VERSION,
) -> dict:
    """根据原 CP 的 manifest 信息，组装出符合 AT 规范的 manifest.json 字典。"""
    clean_name = CP_PREFIX_PATTERN.sub("", cp_manifest.name).strip()
    at_name = f"[AT] {clean_name}"

    # 给 UniqueID 加上 .AT 后缀，避免和原版 CP Mod 的 UniqueID 冲突
    base_id = cp_manifest.unique_id or f"{cp_manifest.author}.{sanitize_filename(clean_name)}"
    at_unique_id = base_id if base_id.lower().endswith(".at") else f"{base_id}.AT"

    description = format_converted_description(
        cp_manifest.description,
        conversion_tag="Converted to AT",
        fallback="Converted from Content Patcher to Alternative Textures.",
    )

    return {
        "Name": at_name,
        "Author": cp_manifest.author,
        "Version": cp_manifest.version,
        "Description": description,
        "UniqueID": at_unique_id,
        "MinimumApiVersion": "4.0.0",
        "ContentPackFor": {
            "UniqueID": AT_FRAMEWORK_ID,
            "MinimumVersion": at_min_version,
        },
    }


def make_texture_json_dict(entry: ATTextureEntry) -> dict:
    """
    严格对照 docs/at-wiki/Creating-a-Content-Pack.md 生成 texture.json 的内容。
    - 重名工艺品（entry.item_id 有值）按 AT 官方规范写 ItemId，避免多个 Rarecrow 互相覆盖；
    - 其余常规物品写 ItemName；
    - 采用默认随机模式（只填 Variations 数量，不写 ManualVariations）。
    """
    data: dict = {}
    if entry.item_id:
        data["ItemId"] = entry.item_id
    else:
        data["ItemName"] = entry.item_name
    data["Type"] = entry.at_type

    # 只有在限定季节时才写入 Seasons 字段；不写代表全季节生效
    if entry.seasons:
        data["Seasons"] = entry.seasons

    data["TextureWidth"] = entry.texture_width
    data["TextureHeight"] = entry.texture_height
    data["Variations"] = len(entry.source_images)

    # 对照 Texture-Names.md：如果原版建筑带涂装遮罩，但我们没提供遮罩图，
    # 必须设置 IgnoreBuildingColorMask=true，AT 才能正常加载这张建筑贴图
    if entry.at_type == "Building" and entry.has_paint_mask:
        data["IgnoreBuildingColorMask"] = True

    return data


def make_texture_subfolder_name(entry: ATTextureEntry) -> str:
    """
    给 Textures/ 下的子目录起一个一目了然的名字。
    例如：Water Obelisk + ["Spring"] -> "Water Obelisk_Spring"
    重名工艺品带 item_id 时：Rarecrow + item_id="110" -> "Rarecrow_110"
    """
    base = f"{entry.item_name}_{entry.item_id}" if entry.item_id else entry.item_name
    if entry.seasons:
        suffix = "_".join(entry.seasons)
        raw_name = f"{base}_{suffix}"
    else:
        raw_name = base
    return sanitize_filename(raw_name)


def write_json_pretty(file_path: Path, data: dict) -> None:
    """把字典以漂亮、带缩进的 UTF-8 格式写成 JSON 文件。"""
    text = json.dumps(data, indent=2, ensure_ascii=False)
    file_path.write_text(text + "\n", encoding="utf-8")


def resolve_unique_pack_dir(output_base: Path, folder_name: str) -> Path:
    """
    检查目标输出目录是否已存在；若已存在，严禁删除旧目录，
    而是自动顺延后缀 _2、_3 ... 直到找到不存在的新目录名。
    """
    candidate = output_base / folder_name
    counter = 2
    while candidate.exists():
        candidate = output_base / f"{folder_name}_{counter}"
        counter += 1
    return candidate


def write_at_pack(
    cp_manifest: ModManifest,
    source_folder_name: str,
    entries: list[ATTextureEntry],
    output_root: Path | str = "output",
    at_min_version: str = DEFAULT_AT_MIN_VERSION,
) -> Path:
    """
    写出完整的 [AT] 内容包文件夹。
    返回生成好的 [AT] 文件夹路径。
    """
    output_base = Path(output_root)
    pack_dir = resolve_unique_pack_dir(output_base, make_at_folder_name(source_folder_name))
    textures_dir = pack_dir / "Textures"
    textures_dir.mkdir(parents=True, exist_ok=True)

    # 第 1 步：写出顶层 manifest.json
    manifest_data = make_at_manifest_dict(cp_manifest, at_min_version=at_min_version)
    write_json_pretty(pack_dir / "manifest.json", manifest_data)

    # 第 2 步：逐条写出 Textures/<子目录>/texture.json 和拆分贴图 texture_0.png ...
    used_folder_names: set[str] = set()
    for entry in entries:
        folder_name = make_texture_subfolder_name(entry)

        # 防重名保险：万一出现同名子目录，自动加 _2、_3 避免互相覆盖
        unique_name = folder_name
        counter = 2
        while unique_name.lower() in used_folder_names:
            unique_name = f"{folder_name}_{counter}"
            counter += 1
        used_folder_names.add(unique_name.lower())

        entry_dir = textures_dir / unique_name
        entry_dir.mkdir(parents=True, exist_ok=True)

        # 写 texture.json
        texture_data = make_texture_json_dict(entry)
        write_json_pretty(entry_dir / "texture.json", texture_data)

        # 按 AT 新版推荐的 split textures 规范写出贴图：texture_0.png, texture_1.png ...
        for idx, src_img in enumerate(entry.source_images):
            dest_img = entry_dir / f"texture_{idx}.png"
            if isinstance(src_img, Image.Image):
                # 如果是内存里刚切好的图片（例如农舍切块），直接保存为无损 PNG
                src_img.save(dest_img, format="PNG")
            else:
                # 如果是整张原图文件，直接无损复制
                shutil.copy2(src_img, dest_img)

    return pack_dir


# 直接运行这个文件时，用你的水之方尖碑样本实际生成一次 [AT] 文件夹来验收
if __name__ == "__main__":
    from src.cp_parser import parse_cp_mod
    from src.image_diff import compare_with_vanilla
    from src.vanilla_lookup import VanillaLookup

    sample_dir = Path("samples/[CP] Goroke's Water Obelisk")
    parsed = parse_cp_mod(sample_dir)
    lookup_tool = VanillaLookup("vanilla")

    ready_entries: list[ATTextureEntry] = []
    for task in parsed.tasks:
        res = lookup_tool.lookup(task.target)
        if not res.supported or not res.asset:
            continue
        diff = compare_with_vanilla(task.source_image, res.asset.vanilla_image)
        if not diff.changed:
            continue
        ready_entries.append(
            ATTextureEntry(
                at_type=res.asset.at_type,
                item_name=res.asset.item_name,
                texture_width=res.asset.texture_width,
                texture_height=res.asset.texture_height,
                seasons=task.seasons,
                source_images=[task.source_image],
                has_paint_mask=res.asset.has_paint_mask,
            )
        )

    out_dir = write_at_pack(
        cp_manifest=parsed.manifest,
        source_folder_name=sample_dir.name,
        entries=ready_entries,
        output_root="output",
    )

    print(f"已成功生成 AT 内容包：{out_dir}\n")
    print("=== 生成的文件清单 ===")
    for file_path in sorted(out_dir.rglob("*")):
        rel = file_path.relative_to(out_dir)
        tag = "[目录]" if file_path.is_dir() else "[文件]"
        print(f"  {tag} {rel}")

    print("\n=== manifest.json 内容预览 ===")
    print((out_dir / "manifest.json").read_text(encoding="utf-8").strip())

    spring_json = out_dir / "Textures" / "Water Obelisk_Spring" / "texture.json"
    if spring_json.exists():
        print("\n=== Water Obelisk_Spring/texture.json 内容预览 ===")
        print(spring_json.read_text(encoding="utf-8").strip())
