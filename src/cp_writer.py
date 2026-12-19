"""
模块 B.1：Content Patcher (CP) 内容包生成器

这个文件与 at_writer.py 完全对称，只负责一件事：
把整理好的图片和目标信息，写成规范的星露谷 1.6 [CP] Mod 文件夹：
  [CP] Mod名/
  ├── manifest.json
  ├── content.json
  └── assets/
      └── *.png
"""

from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil

from PIL import Image

from src.at_writer import (
    LOCAL_CONVERSION_NOTICE,
    resolve_unique_pack_dir,
    sanitize_filename,
    write_json_pretty,
)

# Content Patcher 框架的官方 UniqueID
CP_FRAMEWORK_ID = "Pathoschild.ContentPatcher"

# 去掉名字开头已有的 [AT]/[CP]/(AT)/(CP) 前缀（忽略大小写，保留正文原有大小写）
MOD_TAG_PREFIX_PATTERN = re.compile(r"^(?:\s*[\[\(]\s*(?:AT|CP)\s*[\]\)]\s*)+", re.IGNORECASE)


@dataclass
class CPImageEntry:
    """
    一条准备写入 CP content.json 的图片规则。
    - action="Load"（默认且 to_area 为 None）：整张贴图替换
    - action="EditImage" 或 to_area 有值 (x, y, 宽, 高)：用 EditImage 替换（兼容 Tractor Mod 等动态贴图）
    - when_extra：额外附加的 When 条件字典，例如 {"Style": "tractor_pk"} 供 GMCM 下拉菜单控制
    """

    target: str                                     # 游戏目标路径，例如 "Buildings/Water Obelisk"
    source_image: Path | Image.Image                # 源图片（文件路径或内存图片）
    asset_filename: str                             # 保存到 assets/ 下的文件名，例如 "Water_Obelisk.png"
    seasons: list[str] = field(default_factory=list)  # 生效季节，如 ["Spring"]；空列表=全季节
    to_area: tuple[int, int, int, int] | None = None  # 可选：(x, y, width, height)
    action: str = ""                                # 可选强制指定 "Load" 或 "EditImage"；留空自动判断
    when_extra: dict[str, str] = field(default_factory=dict)  # 额外 When 条件（如 GMCM 选款开关）


def strip_mod_tag(name: str) -> str:
    """去掉名称开头多余的 [AT] 或 [CP] 标签。"""
    return MOD_TAG_PREFIX_PATTERN.sub("", name).strip()


def make_cp_folder_name(mod_name: str) -> str:
    """生成规范的 [CP] 文件夹名。"""
    clean = strip_mod_tag(mod_name)
    return sanitize_filename(f"[CP] {clean}")


def make_cp_manifest_dict(
    mod_name: str,
    author: str = "Player",
    version: str = "1.0.0",
    description: str = "",
    unique_id: str = "",
) -> dict:
    """组装符合星露谷 1.6 规范的 CP manifest.json 字典。"""
    clean_name = strip_mod_tag(mod_name) or "CustomMod"
    cp_name = f"[CP] {clean_name}"

    # 如果没传 UniqueID，就自动用“作者.Mod名.CP”拼一个合法 ID
    if unique_id:
        clean_id = re.sub(r"\.AT$", "", unique_id, flags=re.IGNORECASE)
        cp_unique_id = clean_id if clean_id.lower().endswith(".cp") else f"{clean_id}.CP"
    else:
        safe_author = re.sub(r"[^A-Za-z0-9_]", "", author) or "Player"
        safe_mod = re.sub(r"[^A-Za-z0-9_]", "", clean_name) or "CustomMod"
        cp_unique_id = f"{safe_author}.{safe_mod}.CP"

    final_desc = description or f"{clean_name} (Generated CP Pack)"
    if LOCAL_CONVERSION_NOTICE.lower() not in final_desc.lower():
        final_desc = f"{final_desc} {LOCAL_CONVERSION_NOTICE}"

    return {
        "Name": cp_name,
        "Author": author or "Player",
        "Version": version or "1.0.0",
        "Description": final_desc,
        "UniqueID": cp_unique_id,
        "MinimumApiVersion": "4.0.0",
        "ContentPackFor": {
            "UniqueID": CP_FRAMEWORK_ID,
        },
    }


def make_cp_change_dict(entry: CPImageEntry, final_asset_name: str) -> dict:
    """把一条 CPImageEntry 转成 content.json 的 Changes 列表里的单条规则。"""
    from_file = f"assets/{final_asset_name}"

    use_edit = (entry.action.lower() == "editimage") or (entry.to_area is not None)

    # 严格防护：TileSheets/Craftables 严禁使用 Load 整图覆盖，防止破坏 1.6 新增工艺品
    if entry.target.strip().replace("\\", "/").lower() == "tilesheets/craftables":
        if not use_edit or entry.to_area is None:
            raise ValueError(
                "TileSheets/Craftables 必须使用 Action='EditImage' 与精确 ToArea，严禁使用 Load 覆盖整张图"
            )

    if not use_edit:
        # 整张替换 -> Action: "Load"
        change: dict = {
            "Action": "Load",
            "Target": entry.target,
            "FromFile": from_file,
        }
    else:
        # EditImage（支持整图覆盖如 Tractor Mod，或带 ToArea 局部替换如单级农舍）
        change = {
            "Action": "EditImage",
            "Target": entry.target,
            "FromFile": from_file,
        }
        if entry.to_area is not None:
            x, y, width, height = entry.to_area
            change["ToArea"] = {
                "X": x,
                "Y": y,
                "Width": width,
                "Height": height,
            }
        change["PatchMode"] = "Replace"

    # 合并季节条件与 GMCM 选款条件到同一个 When 字典中
    when_block: dict[str, str] = {}
    if entry.seasons:
        when_block["Season"] = ", ".join(entry.seasons)
    for k, v in entry.when_extra.items():
        when_block[k] = v
    if when_block:
        change["When"] = when_block

    return change


def write_cp_pack(
    mod_name: str,
    entries: list[CPImageEntry],
    output_root: Path | str = "output",
    author: str = "Player",
    version: str = "1.0.0",
    description: str = "",
    unique_id: str = "",
    config_schema: dict | None = None,
) -> Path:
    """
    写出完整的 [CP] 内容包文件夹。
    如果传入 config_schema，会自动写入 content.json 顶部，供游戏内 GMCM 菜单自由切换款式！
    返回生成好的 [CP] 文件夹路径。
    """
    output_base = Path(output_root)
    pack_dir = resolve_unique_pack_dir(output_base, make_cp_folder_name(mod_name))
    assets_dir = pack_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    # 第 1 步：写出 manifest.json
    manifest_data = make_cp_manifest_dict(
        mod_name=mod_name,
        author=author,
        version=version,
        description=description,
        unique_id=unique_id,
    )
    write_json_pretty(pack_dir / "manifest.json", manifest_data)

    # 第 2 步：把所有图片写入 assets/，并收集对应的 Changes 规则
    changes: list[dict] = []
    used_names: set[str] = set()

    for entry in entries:
        raw_stem = sanitize_filename(Path(entry.asset_filename).stem)
        candidate = f"{raw_stem}.png"
        counter = 2
        while candidate.lower() in used_names:
            candidate = f"{raw_stem}_{counter}.png"
            counter += 1
        used_names.add(candidate.lower())

        dest_img = assets_dir / candidate
        if isinstance(entry.source_image, Image.Image):
            entry.source_image.save(dest_img, format="PNG")
        else:
            shutil.copy2(entry.source_image, dest_img)

        changes.append(make_cp_change_dict(entry, candidate))

    # 第 3 步：写出 content.json（星露谷 1.6 对应 CP Format 2.0.0）
    content_data: dict = {"Format": "2.0.0"}
    if config_schema:
        content_data["ConfigSchema"] = config_schema
    content_data["Changes"] = changes
    write_json_pretty(pack_dir / "content.json", content_data)

    return pack_dir


def write_cp_gmcm_multistyle_pack(
    mod_name: str,
    target: str,
    style_images: list[tuple[str, Path | Image.Image]],
    output_root: Path | str = "output",
    author: str = "Player",
    version: str = "1.0.0",
    description: str = "",
    option_key: str = "Style",
    seasons: list[str] | None = None,
    to_area: tuple[int, int, int, int] | None = None,
    action: str = "",
    include_vanilla_option: bool = True,
) -> Path:
    """
    专门把“同一目标的多张可选配色图”打包成带 GMCM（ConfigSchema）下拉菜单的 CP Mod！
    参数 style_images：[(款式名, 图片路径或Image), ...]
    例如：5 张不同颜色的魔法扫帚 -> 自动生成 AllowValues="Vanilla, tractor_Lb, ..., tractor_pk"！
    """
    if not style_images:
        raise ValueError("至少需要提供 1 张图片才能生成多选配色 CP 包")

    # 整理去重后的款式名列表（不能含逗号，因为 AllowValues 用逗号分隔）
    cleaned_styles: list[tuple[str, Path | Image.Image]] = []
    used_style_names: set[str] = set()
    for raw_name, img in style_images:
        clean = raw_name.replace(",", "_").strip() or "Style"
        candidate = clean
        idx = 2
        while candidate.lower() in used_style_names:
            candidate = f"{clean}_{idx}"
            idx += 1
        used_style_names.add(candidate.lower())
        cleaned_styles.append((candidate, img))

    allow_values = [name for name, _ in cleaned_styles]
    default_value = allow_values[0]
    if include_vanilla_option and "vanilla" not in used_style_names:
        allow_values = ["Vanilla"] + allow_values

    config_schema = {
        option_key: {
            "AllowValues": ", ".join(allow_values),
            "Default": default_value,
            "Description": "在游戏内 Mod Options (GMCM) 菜单中自由切换外观款式",
        }
    }

    entries: list[CPImageEntry] = []
    for style_name, img in cleaned_styles:
        entries.append(
            CPImageEntry(
                target=target,
                source_image=img,
                asset_filename=f"{style_name}.png",
                seasons=list(seasons or []),
                to_area=to_area,
                action=action,
                when_extra={option_key: style_name},
            )
        )

    return write_cp_pack(
        mod_name=mod_name,
        entries=entries,
        output_root=output_root,
        author=author,
        version=version,
        description=description or f"{mod_name} (Supports GMCM Style Selection)",
        config_schema=config_schema,
    )


# 直接运行这个文件时，在临时目录生成一个测试 CP 包，并用 cp_parser 反向验证它是否合法
if __name__ == "__main__":
    import tempfile
    from src.cp_parser import parse_cp_mod

    spring_png = Path("samples/[CP] Goroke's Water Obelisk/assets/Water Obelisk_spring.png")

    with tempfile.TemporaryDirectory() as tmp:
        out_dir = write_cp_pack(
            mod_name="My Fountain Obelisk",
            author="Tester",
            entries=[
                CPImageEntry(
                    target="Buildings/Water Obelisk",
                    source_image=spring_png,
                    asset_filename="Water_Obelisk_spring.png",
                    seasons=["Spring"],
                )
            ],
            output_root=tmp,
        )

        print(f"已生成测试 CP 包：{out_dir}\n")
        print("=== manifest.json ===")
        print((out_dir / "manifest.json").read_text(encoding="utf-8").strip())
        print("\n=== content.json ===")
        print((out_dir / "content.json").read_text(encoding="utf-8").strip())

        # 用我们自己写的 cp_parser 反向读一遍，验证 100% 规范可读！
        parsed_back = parse_cp_mod(out_dir)
        print(f"\n[反向验证通过] cp_parser 成功解析出 {len(parsed_back.tasks)} 条任务，"
              f"跳过 {len(parsed_back.skipped)} 条！")
