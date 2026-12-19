"""
模块 1.1：Content Patcher (CP) Mod 解析器

这个文件只负责一件事：
读懂一个 CP Mod 文件夹里的 manifest.json 和 content.json，
把里面的 Load 规则提取出来，并把 {{season}} 展开成春、夏、秋、冬 4 条具体任务。
"""

from dataclasses import dataclass, field
from pathlib import Path
import re
import sys

import json5  # 专门用来读取带注释、末尾逗号的星露谷 JSON 文件

# 定义四个季节：(CP 文件名里常用的小写, AT 的 texture.json 里要求的首字母大写)
SEASONS = [
    ("spring", "Spring"),
    ("summer", "Summer"),
    ("fall", "Fall"),
    ("winter", "Winter"),
]

# 用正则表达式匹配 {{season}}，忽略大小写和括号里多余的空格（例如 {{Season}} 也能认出来）
SEASON_TOKEN_PATTERN = re.compile(r"\{\{\s*season\s*\}\}", re.IGNORECASE)

# 用来检查字符串里是否还有其他还没支持的 {{...}} 变量（例如 ConfigSchema 配色变量）
ANY_TOKEN_PATTERN = re.compile(r"\{\{[^}]+\}\}")


@dataclass
class ModManifest:
    """用来存放 CP Mod 的“身份证”信息（来自 manifest.json）。"""

    name: str
    author: str
    version: str
    description: str
    unique_id: str
    content_pack_for: str


@dataclass
class RectArea:
    """表示 CP 中 FromArea / ToArea 的矩形区域（像素坐标）。"""

    x: int
    y: int
    width: int
    height: int

    def to_crop_box(self) -> tuple[int, int, int, int]:
        """转成 Pillow 的 crop 所需的 (左, 上, 右, 下) 元组。"""
        return (self.x, self.y, self.x + self.width, self.y + self.height)


@dataclass
class LoadTask:
    """
    一条已经整理好的“图片替换/局部编辑任务”。
    既支持 Action="Load"（整张替换），也支持 Action="EditImage"（从大图切块贴到指定位置）。
    """

    target: str                       # 游戏原版资源路径，统一用斜杠，例如 "Buildings/Water Obelisk"
    source_image: Path                # Mod 里那张源图片的真实电脑路径
    seasons: list[str]                # 生效季节，如 ["Spring"]；空列表 [] 代表四季通用
    log_name: str = ""                # 规则的备注名（方便出报告时看懂是哪一条）
    action: str = "Load"              # "Load" 或 "EditImage"
    from_area: RectArea | None = None # EditImage 专用：从源大图里裁切哪一块
    to_area: RectArea | None = None   # EditImage 专用：贴到原版贴图的哪个位置
    patch_mode: str = "Replace"       # EditImage 专用："Replace"(覆盖) 或 "Overlay"(透明叠加)
    variant_key: str = ""             # 来自 ConfigSchema 多配色时记录款式名（如 "Style=Pink"）


@dataclass
class SkippedEntry:
    """记录被跳过的规则和中文原因，后面写转换报告会用到。"""

    description: str         # 被跳过的规则简述
    reason: str              # 为什么跳过（大白话）


@dataclass
class ParsedCPMod:
    """整个 CP Mod 解析完成后的打包结果。"""

    mod_dir: Path
    manifest: ModManifest
    tasks: list[LoadTask] = field(default_factory=list)
    skipped: list[SkippedEntry] = field(default_factory=list)


def load_json5_file(file_path: Path) -> dict:
    """
    读取一个星露谷风格的 JSON 文件。
    注意用 encoding="utf-8-sig"，可以自动去掉很多 Mod 文件开头隐藏的 BOM 字符，防止报错。
    """
    text = file_path.read_text(encoding="utf-8-sig")
    return json5.loads(text)


def normalize_target(raw_target: str) -> str:
    """把游戏资源路径统一整理成正斜杠格式，并去掉首尾空格。"""
    return raw_target.strip().replace("\\", "/")


def parse_manifest(mod_dir: Path) -> ModManifest:
    """读取并解析 CP Mod 的 manifest.json。"""
    manifest_path = mod_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"在这个文件夹里找不到 manifest.json：{mod_dir}")

    data = load_json5_file(manifest_path)

    # 读取 ContentPackFor 里的 UniqueID，确认它是不是 Content Patcher 的内容包
    pack_for = data.get("ContentPackFor") or {}
    pack_for_id = str(pack_for.get("UniqueID", "")).strip()

    return ModManifest(
        name=str(data.get("Name", mod_dir.name)).strip(),
        author=str(data.get("Author", "Unknown")).strip(),
        version=str(data.get("Version", "1.0.0")).strip(),
        description=str(data.get("Description", "")).strip(),
        unique_id=str(data.get("UniqueID", "")).strip(),
        content_pack_for=pack_for_id,
    )


def parse_when_seasons(when_block: dict | None) -> list[str]:
    """
    如果规则的 When 条件里指定了 Season（例如 "Spring" 或 "Spring, Summer"），
    把它整理成 AT 认识的季节列表，如 ["Spring", "Summer"]。
    如果没有写 Season 条件，返回空列表 []（代表全季节生效）。
    """
    if not isinstance(when_block, dict):
        return []

    # 忽略大小写查找 "Season" 这个键
    raw_season = None
    for key, value in when_block.items():
        if key.strip().lower() == "season":
            raw_season = value
            break

    if not raw_season:
        return []

    # 兼容写成字符串 "Spring, Summer" 或列表 ["Spring", "Summer"]
    if isinstance(raw_season, list):
        parts = [str(item).strip() for item in raw_season]
    else:
        parts = [part.strip() for part in str(raw_season).split(",")]

    # 只保留合法的四季名，并统一转成首字母大写
    valid_map = {lower: upper for lower, upper in SEASONS}
    result: list[str] = []
    for part in parts:
        matched = valid_map.get(part.lower())
        if matched and matched not in result:
            result.append(matched)
    return result


def parse_rect_area(raw_area: dict | None, field_name: str) -> RectArea | None:
    """
    解析 EditImage 里的 FromArea 或 ToArea 字典。
    格式示例：{"X": 0, "Y": 144, "Width": 160, "Height": 144}
    """
    if raw_area is None:
        return None
    if not isinstance(raw_area, dict):
        raise ValueError(f"{field_name} 格式不正确，应为包含 X/Y/Width/Height 的对象")

    # 忽略大小写读取四个坐标数字
    lower_map = {str(k).strip().lower(): v for k, v in raw_area.items()}
    try:
        x = int(str(lower_map.get("x", 0)).strip())
        y = int(str(lower_map.get("y", 0)).strip())
        width = int(str(lower_map.get("width", 0)).strip())
        height = int(str(lower_map.get("height", 0)).strip())
    except ValueError as exc:
        raise ValueError(f"{field_name} 包含非数字或暂不支持的动态坐标：{raw_area}") from exc

    if width <= 0 or height <= 0:
        raise ValueError(f"{field_name} 的宽高必须大于 0：{raw_area}")

    return RectArea(x=x, y=y, width=width, height=height)


# ConfigSchema 里常见代表“关闭/使用原版/跟随栅栏”的选项值（展开多配色时自动跳过）
DISABLED_CONFIG_VALUES = {"off", "false", "none", "vanilla", "default_vanilla", "followfence", "no", ""}


def parse_config_schema(raw_schema: dict | None) -> dict[str, list[str]]:
    """
    解析 content.json 里的 ConfigSchema，提取每个配置项的有效可选值列表。
    返回：{小写配置名: [有效值1, 有效值2, ...]}
    """
    if not isinstance(raw_schema, dict):
        return {}

    result: dict[str, list[str]] = {}
    for key, spec in raw_schema.items():
        if not isinstance(spec, dict):
            continue
        raw_allow = spec.get("AllowValues")
        values: list[str] = []
        if isinstance(raw_allow, list):
            values = [str(v).strip() for v in raw_allow]
        elif isinstance(raw_allow, str) and raw_allow.strip():
            values = [part.strip() for part in raw_allow.split(",")]
        elif spec.get("Default") is not None:
            values = [str(spec["Default"]).strip()]

        # 过滤掉明显代表“关闭/原版”的选项值
        active_values = [v for v in values if v.lower() not in DISABLED_CONFIG_VALUES]
        if active_values:
            result[str(key).strip().lower()] = active_values

    return result


def extract_when_variant_key(when_block: dict | None, config_schema: dict[str, list[str]]) -> tuple[bool, str]:
    """
    检查规则的 When 条件里是否引用了 ConfigSchema 选项：
    - 如果明确要求选项等于 Off/False/Vanilla -> 返回 (False, "") 表示跳过该关闭分支；
    - 如果指定了某个配色值（如 "Style": "Pink"）-> 返回 (True, "Style=Pink") 作为独立变体键；
    - 否则返回 (True, "")。
    """
    if not isinstance(when_block, dict):
        return True, ""

    parts: list[str] = []
    for k, v in when_block.items():
        key_clean = str(k).strip()
        key_lower = key_clean.lower()
        if key_lower == "season":
            continue
        if key_lower in config_schema:
            val_str = str(v).strip()
            if val_str.lower() in DISABLED_CONFIG_VALUES:
                return False, ""
            parts.append(f"{key_clean}={val_str}")
    return True, "|".join(parts)


def expand_config_tokens(
    target_str: str,
    from_str: str,
    config_schema: dict[str, list[str]],
    base_variant_key: str,
) -> list[tuple[str, str, str]]:
    """
    如果 target 或 from_file 里使用了 ConfigSchema 变量（例如 assets/obelisk_{{Style}}.png），
    按所有有效可选值自动展开成多条候选任务 [(target, from_file, variant_key), ...]。
    """
    if not config_schema:
        return [(target_str, from_str, base_variant_key)]

    tokens_found = ANY_TOKEN_PATTERN.findall(target_str) + ANY_TOKEN_PATTERN.findall(from_str)
    matched_keys: list[str] = []
    for tok in tokens_found:
        inner = tok[2:-2].strip()
        inner_lower = inner.lower()
        if inner_lower in config_schema and inner_lower not in matched_keys:
            matched_keys.append(inner_lower)

    if not matched_keys:
        return [(target_str, from_str, base_variant_key)]

    expanded: list[tuple[str, str, str]] = [(target_str, from_str, base_variant_key)]
    for cfg_key in matched_keys:
        pattern = re.compile(r"\{\{\s*" + re.escape(cfg_key) + r"\s*\}\}", re.IGNORECASE)
        next_expanded: list[tuple[str, str, str]] = []
        for cur_t, cur_f, cur_v in expanded:
            for val in config_schema[cfg_key]:
                new_t = pattern.sub(val, cur_t)
                new_f = pattern.sub(val, cur_f)
                new_v = f"{cur_v}|{cfg_key}={val}" if cur_v else f"{cfg_key}={val}"
                next_expanded.append((new_t, new_f, new_v))
        expanded = next_expanded

    return expanded


def parse_cp_mod(mod_dir: Path | str) -> ParsedCPMod:
    """
    解析入口函数：传入 CP Mod 文件夹路径，返回完整的解析结果（身份证 + 有效任务 + 跳过记录）。
    """
    mod_path = Path(mod_dir)
    if not mod_path.is_dir():
        raise NotADirectoryError(f"找不到 Mod 文件夹：{mod_path}")

    # 第 1 步：读身份证（manifest.json）
    manifest = parse_manifest(mod_path)
    if manifest.content_pack_for.lower() != "pathoschild.contentpatcher":
        raise ValueError(
            f"这个 Mod 不是 Content Patcher 内容包（ContentPackFor={manifest.content_pack_for!r}）"
        )

    # 第 2 步：读修改规则（content.json）
    content_path = mod_path / "content.json"
    if not content_path.exists():
        raise FileNotFoundError(f"在这个文件夹里找不到 content.json：{mod_path}")

    content_data = load_json5_file(content_path)
    config_schema = parse_config_schema(content_data.get("ConfigSchema"))
    changes = content_data.get("Changes", [])

    result = ParsedCPMod(mod_dir=mod_path, manifest=manifest)

    # 第 3 步：逐条检查 Changes 里的每一项修改规则
    for index, change in enumerate(changes, start=1):
        if not isinstance(change, dict):
            continue

        action = str(change.get("Action", "")).strip()
        target = normalize_target(str(change.get("Target", "")))
        from_file = str(change.get("FromFile", "")).strip()
        log_name = str(change.get("LogName", f"第 {index} 条规则")).strip()

        # 若规则显式设置了 Enabled: false，跳过该关闭项
        raw_enabled = change.get("Enabled", True)
        if raw_enabled is False or (isinstance(raw_enabled, str) and raw_enabled.strip().lower() == "false"):
            result.skipped.append(
                SkippedEntry(
                    description=f"{log_name} ({target or '无目标'})",
                    reason="规则已设置为 Enabled=false，已跳过",
                )
            )
            continue

        # 当前版本支持 Action == "Load" 和 Action == "EditImage"
        action_lower = action.lower()
        if action_lower not in {"load", "editimage"}:
            result.skipped.append(
                SkippedEntry(
                    description=f"{log_name} ({target or '无目标'})",
                    reason=f"当前版本只支持 Action='Load' 和 'EditImage'，已跳过 Action='{action}'",
                )
            )
            continue

        normalized_action = "Load" if action_lower == "load" else "EditImage"

        # 如果是 EditImage，顺便解析 FromArea / ToArea / PatchMode
        from_area: RectArea | None = None
        to_area: RectArea | None = None
        patch_mode = "Replace"
        if normalized_action == "EditImage":
            try:
                from_area = parse_rect_area(change.get("FromArea"), "FromArea")
                to_area = parse_rect_area(change.get("ToArea"), "ToArea")
            except ValueError as exc:
                result.skipped.append(
                    SkippedEntry(
                        description=f"{log_name} ({target or '无目标'})",
                        reason=f"EditImage 区域解析失败：{exc}",
                    )
                )
                continue

            raw_mode = str(change.get("PatchMode", "Replace")).strip().lower()
            patch_mode = "Overlay" if raw_mode == "overlay" else "Replace"

        # 检查必填项是否齐全
        if not target or not from_file:
            result.skipped.append(
                SkippedEntry(
                    description=log_name,
                    reason="规则缺少 Target 或 FromFile 字段，无法转换",
                )
            )
            continue

        # 检查 When 条件中的 ConfigSchema 开关（如果明确是 Off/Vanilla 分支则跳过）
        when_ok, base_variant_key = extract_when_variant_key(change.get("When"), config_schema)
        if not when_ok:
            continue

        # 判断是否使用了 {{season}} 季节变量
        has_season_token = bool(
            SEASON_TOKEN_PATTERN.search(from_file) or SEASON_TOKEN_PATTERN.search(target)
        )

        if has_season_token:
            # 只要带了 {{season}}，就自动展开成春、夏、秋、冬 4 条具体任务
            season_candidates = []
            for lower_season, at_season in SEASONS:
                expanded_target = SEASON_TOKEN_PATTERN.sub(lower_season, target)
                expanded_from = SEASON_TOKEN_PATTERN.sub(lower_season, from_file)
                season_candidates.append((expanded_target, expanded_from, [at_season]))
        else:
            # 没用 {{season}} 变量，就看看 When 里有没有写限定季节
            seasons_from_when = parse_when_seasons(change.get("When"))
            season_candidates = [(target, from_file, seasons_from_when)]

        # 进一步展开 ConfigSchema 多配色变量（例如 {{Style}} -> Pink, Blue, Mint）
        candidates: list[tuple[str, str, list[str], str]] = []
        for s_target, s_from, s_seasons in season_candidates:
            for exp_t, exp_f, exp_var in expand_config_tokens(
                s_target, s_from, config_schema, base_variant_key
            ):
                candidates.append((exp_t, exp_f, s_seasons, exp_var))

        # 逐条校验展开后的候选任务
        for item_target, item_from, item_seasons, item_variant in candidates:
            # 如果替换完 {{season}} 和 ConfigSchema 后，还残留其他未知 {{...}} 变量，先跳过
            leftover_tokens = ANY_TOKEN_PATTERN.findall(item_target) + ANY_TOKEN_PATTERN.findall(item_from)
            if leftover_tokens:
                result.skipped.append(
                    SkippedEntry(
                        description=f"{item_target} <- {item_from}",
                        reason=f"包含暂未支持的动态变量：{', '.join(leftover_tokens)}",
                    )
                )
                continue

            # 拼接出图片在电脑上的完整路径，并确认文件真的存在
            image_path = mod_path / Path(item_from.replace("\\", "/"))
            if not image_path.is_file():
                result.skipped.append(
                    SkippedEntry(
                        description=f"{item_target} <- {item_from}",
                        reason=f"找不到源图片文件：{image_path.name}",
                    )
                )
                continue

            # 全部校验通过！若 Target 为逗号分隔的多目标（如四张栅栏图），拆分为逐条任务
            split_targets = [
                normalize_target(part) for part in item_target.split(",") if part.strip()
            ] or [item_target]
            for single_target in split_targets:
                result.tasks.append(
                    LoadTask(
                        target=single_target,
                        source_image=image_path,
                        seasons=item_seasons,
                        log_name=log_name,
                        action=normalized_action,
                        from_area=from_area,
                        to_area=to_area,
                        patch_mode=patch_mode,
                        variant_key=item_variant,
                    )
                )

    return result


# 下面的代码只有“直接运行这个文件”时才会执行，方便我们随时单独测试本模块
if __name__ == "__main__":
    # 如果命令行传了路径就用传入的，没传就默认测试你的水之方尖碑样本
    if len(sys.argv) > 1:
        sample_path = Path(sys.argv[1])
    else:
        sample_path = Path("samples/[CP] Goroke's Water Obelisk")

    parsed = parse_cp_mod(sample_path)

    print("=== Mod 身份证信息 ===")
    print(f"名称：{parsed.manifest.name}")
    print(f"作者：{parsed.manifest.author}")
    print(f"版本：{parsed.manifest.version}")
    print(f"UniqueID：{parsed.manifest.unique_id}")
    print()

    print(f"=== 解析出的 Load 任务（共 {len(parsed.tasks)} 条）===")
    for i, task in enumerate(parsed.tasks, start=1):
        season_text = ", ".join(task.seasons) if task.seasons else "全季节"
        print(f"  {i}. 目标={task.target} | 季节={season_text} | 图片={task.source_image}")

    if parsed.skipped:
        print()
        print(f"=== 被跳过的规则（共 {len(parsed.skipped)} 条）===")
        for item in parsed.skipped:
            print(f"  - {item.description}：{item.reason}")
