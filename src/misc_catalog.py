"""
模块 H.1：杂项原版资产只读扫描与分类词典（Misc Catalog）

严格遵循“读本地 vanilla/ 数据表干活，绝不硬编码猜列数、绝不编造假数据”的原则：
1. 安全局部替换类（Action="EditImage" + 精确 ToArea，严禁 Load 整图）：
   - crop_seed:   作物图标 / 种子（16×16，读 Data/Objects.json，Category ∈ {-75,-79,-80,-74}）
   - crop_growth: 农田生长作物（128×32，读 Data/Crops.json，Target=TileSheets/crops）
   - fish:        鱼类（16×16，读 Data/Objects.json，Category == -4）
   - artisan:     工匠产品（16×16，读 Data/Objects.json，Category == -26）
   - weapon:      武器（16×16，读 Data/Weapons.json，Target=TileSheets/weapons）
   * 所有图集每行列数均由本地真实原版 PNG 宽度除以单格宽度实时计算。
2. 整图替换类（Action="Load"，按原版 PNG 真实尺寸提示对齐）：
   - animal:      动物 / 宠物 / 马（扫描 vanilla/Animals/*.png，自动细分农场动物、宠物、马）
   - world_map:   世界地图（扫描 vanilla/LooseSprites/ 世界地图及季节变体） [高覆盖冲突风险]
   - ui:          UI 界面贴图（扫描 vanilla/LooseSprites/，排除 Fence1/2/3/5 与世界地图） [高覆盖冲突风险]
   - terrain:     户外地砖与地形贴图（扫描 vanilla/Maps/ 下的地砖/室内/地形图集） [高覆盖冲突风险]

若本地 vanilla/ 缺少某类原版文件，平稳降级并如实记录缺失清单，绝不崩溃或编造假数据。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re

from PIL import Image

from src.cp_parser import load_json5_file, normalize_target

# 1.6 原版 Objects.json 物品分类常量
CATEGORY_VEGETABLE = -75
CATEGORY_FRUIT = -79
CATEGORY_FLOWER = -80
CATEGORY_SEED = -74
CATEGORY_FISH = -4
CATEGORY_ARTISAN = -26

CROP_SEED_CATEGORIES: dict[int, str] = {
    CATEGORY_VEGETABLE: "蔬菜",
    CATEGORY_FRUIT: "水果",
    CATEGORY_FLOWER: "花",
    CATEGORY_SEED: "种子",
}

# 标准局部格尺寸
OBJECT_TILE_WIDTH = 16
OBJECT_TILE_HEIGHT = 16
WEAPON_TILE_WIDTH = 16
WEAPON_TILE_HEIGHT = 16
# TileSheets/crops.png 每个作物生长条为 8 阶段×16px = 128px 宽，高 32px
CROP_STRIP_WIDTH = 128
CROP_STRIP_HEIGHT = 32

# 严禁使用 Load 整图覆盖的图集目标（小写正斜杠）
PROTECTED_ATLAS_TARGETS: frozenset[str] = frozenset(
    {
        "maps/springobjects",
        "tilesheets/objects_2",
        "tilesheets/crops",
        "tilesheets/weapons",
        "tilesheets/craftables",
    }
)

# 强制显示覆盖冲突风险提醒的高危整图分类
HIGH_RISK_CATEGORY_IDS: frozenset[str] = frozenset({"world_map", "ui", "terrain"})

HIGH_RISK_OVERWRITE_WARNING = (
    "⚠ 整图覆盖高冲突风险提醒：当前目标属于【世界地图 / UI 界面 / 户外地砖】整图替换（Action=Load），"
    "极易与其他大型地图、UI 美化 Mod 或游戏版本更新发生冲突覆盖，建议同类美化只装一套，并在游戏更新后检查贴图兼容性。"
)

# 排除栅栏（已有独立工作台支持）与非中文外语后缀贴图
EXCLUDED_LOOSE_SPRITES_LOWER: frozenset[str] = frozenset(
    {"fence1", "fence2", "fence3", "fence5", "error"}
)
FOREIGN_LOCALE_SUFFIX_RE = re.compile(
    r"\.(de-DE|es-ES|fr-FR|hu-HU|it-IT|ja-JP|ko-KR|pt-BR|ru-RU|tr-TR)$",
    re.IGNORECASE,
)

# 提取 [LocalizedText Strings\Objects:Key_Name] / [LocalizedText Strings\Weapons:Key_Name]
LOCALIZED_KEY_RE = re.compile(r"Strings\\+([A-Za-z0-9_]+):([A-Za-z0-9_.-]+)", re.IGNORECASE)

# 常见 UI 贴图置顶排序优先级（方便玩家快速找到）
COMMON_UI_PRIORITY: dict[str, int] = {
    "cursors": 1,
    "cursors_1_6": 2,
    "cursors2": 3,
    "cursors.zh-cn": 4,
    "billboard": 5,
    "billboard.zh-cn": 6,
    "junimonote": 7,
    "junimonote.zh-cn": 8,
    "letterbg": 9,
    "textbox": 10,
    "chatbox": 11,
    "logo": 12,
    "stardewpanorama": 13,
    "specialordersboard": 14,
    "forgemenu": 15,
    "emotemenu": 16,
    "bundlesprites": 17,
    "daybg": 18,
    "nightbg": 19,
    "cloudy_ocean_bg": 20,
    "cloudy_ocean_bg_night": 21,
    "prizeticketmenu": 22,
    "playerstatuslist": 23,
    "jojacdform": 24,
    "font_bold": 25,
    "font_colored": 26,
}

# 分类定义顺序：(category_id, 显示名, 模式, 是否高风险)
CATEGORY_DEFINITIONS: tuple[tuple[str, str, str, bool], ...] = (
    ("crop_seed", "【局部安全】1. 作物图标 / 种子 (16×16)", "edit_image", False),
    ("crop_growth", "【局部安全】2. 农田生长作物 (128×32)", "edit_image", False),
    ("fish", "【局部安全】3. 鱼类 (16×16)", "edit_image", False),
    ("artisan", "【局部安全】4. 工匠产品 (16×16)", "edit_image", False),
    ("weapon", "【局部安全】5. 武器 (16×16)", "edit_image", False),
    ("animal", "【整图 Load】6. 动物 / 宠物 / 马", "load", False),
    ("world_map", "【整图 Load · 高风险】7. 世界地图", "load", True),
    ("ui", "【整图 Load · 高风险】8. UI 界面贴图", "load", True),
    ("terrain", "【整图 Load · 高风险】9. 户外地砖与地形贴图", "load", True),
)


@dataclass(frozen=True)
class MiscTargetInfo:
    """杂项 CP 替换的一条原版目标元数据。"""

    category_id: str
    item_id: str
    item_name: str
    cp_target: str
    mode: str  # "edit_image" 或 "load"
    width: int
    height: int
    to_area: tuple[int, int, int, int] | None = None
    sprite_index: int | None = None
    zh_name: str = ""
    subgroup: str = ""
    high_risk: bool = False
    vanilla_png: Path | None = None

    @property
    def display_name(self) -> str:
        """展示名：有官方中文译名时显示“中文名 (EnglishName)”，否则显示英文原名。"""
        if self.zh_name and self.zh_name != self.item_name:
            return f"{self.zh_name} ({self.item_name})"
        return self.item_name

    @property
    def selector_label(self) -> str:
        """下拉框可读标签。"""
        prefix = f"[{self.subgroup}] " if self.subgroup else ""
        if self.mode == "edit_image":
            id_part = f" [ID:{self.item_id}]" if self.item_id else ""
            idx_part = f" [格#{self.sprite_index}]" if self.sprite_index is not None else ""
            return f"{prefix}{self.display_name}{id_part}{idx_part} ({self.width}×{self.height})"
        return f"{prefix}{self.display_name} [{self.cp_target}] ({self.width}×{self.height})"

    def matches_query(self, query: str) -> bool:
        """支持按中文名、英文名、ID、格子编号、子分组、目标路径模糊搜索（忽略大小写）。"""
        q = query.strip().lower()
        if not q:
            return True
        if (
            q in self.item_name.lower()
            or q in self.zh_name.lower()
            or q in self.item_id.lower()
            or q in self.cp_target.lower()
            or q in self.subgroup.lower()
            or q in self.selector_label.lower()
        ):
            return True
        if self.sprite_index is not None and q == str(self.sprite_index):
            return True
        return False


@dataclass
class MiscCategoryData:
    """单个杂项分类的扫描结果（含平稳降级与缺失清单信息）。"""

    category_id: str
    title: str
    mode: str  # "edit_image" | "load"
    high_risk: bool = False
    items: list[MiscTargetInfo] = field(default_factory=list)
    missing_files: list[str] = field(default_factory=list)
    skipped_missing_count: int = 0
    notice: str = ""

    @property
    def available(self) -> bool:
        return len(self.items) > 0

    @property
    def unavailable_message(self) -> str:
        if self.available:
            return ""
        if self.missing_files:
            return f"本地 vanilla 缺少对应原版文件，暂不可用（缺少：{', '.join(self.missing_files)}）"
        return "本地 vanilla 缺少对应原版文件，暂不可用"


def filter_target_labels(
    items: list[MiscTargetInfo],
    query: str,
    current_label: str = "",
) -> tuple[list[str], str]:
    """
    实时搜索过滤函数：
    严格保留当前已选项 current_label，绝不因搜索词不匹配把用户当前选中项冲掉或重置为第一项。
    返回：(过滤后的下拉选项列表, 应保持的当前选中值)
    """
    valid_labels = {item.selector_label for item in items}
    matched = [item.selector_label for item in items if item.matches_query(query)]
    keep_current = current_label if (current_label and current_label in valid_labels) else ""

    if keep_current:
        if keep_current not in matched:
            return [keep_current] + matched, keep_current
        return matched, keep_current

    if matched:
        return matched, matched[0]
    return [], ""


def _read_png_size(png_path: Path) -> tuple[int, int] | None:
    """只读读取本地原版 PNG 的真实 (宽, 高)；文件不存在或损坏时返回 None。"""
    if not png_path.is_file():
        return None
    try:
        with Image.open(png_path) as img:
            return img.size
    except Exception:
        return None


def _load_zh_string_table(vanilla_dir: Path, table_name: str) -> tuple[dict[str, str], bool]:
    """
    只读加载 vanilla/Strings/<table_name>.zh-CN.json。
    返回：(键->中文名 字典, 文件是否存在)
    """
    zh_path = vanilla_dir / "Strings" / f"{table_name}.zh-CN.json"
    if not zh_path.is_file():
        return {}, False
    try:
        raw = load_json5_file(zh_path)
        if isinstance(raw, dict):
            return {str(k): str(v).strip() for k, v in raw.items() if v is not None}, True
    except Exception:
        pass
    return {}, False


def _extract_localized_zh(display_name: str, expected_table: str, zh_table: dict[str, str]) -> str:
    """从 1.6 DisplayName 的 [LocalizedText Strings\\Table:Key] 解析原版中文名。"""
    if not display_name or not zh_table:
        return ""
    match = LOCALIZED_KEY_RE.search(display_name)
    if not match:
        return ""
    table_name, key = match.group(1), match.group(2)
    if table_name.lower() != expected_table.lower():
        return ""
    return zh_table.get(key, "")


def _resolve_target_png(vanilla_dir: Path, cp_target: str) -> Path:
    """将 CP Target（如 TileSheets/Objects_2）映射到 vanilla/ 下的实际 PNG 路径。"""
    clean = normalize_target(cp_target)
    parts = [p for p in clean.split("/") if p]
    if not parts:
        return vanilla_dir / "__missing__.png"
    rel = Path(*parts)
    if rel.suffix.lower() != ".png":
        rel = rel.with_suffix(".png")
    return vanilla_dir / rel


class MiscVanillaCatalog:
    """
    只读扫描本地 vanilla/ 资产与 1.6 JSON 数据表，构建 9 大杂项分类词典。
    """

    def __init__(self, vanilla_dir: Path | str = "vanilla") -> None:
        self.vanilla_dir = Path(vanilla_dir)
        self.categories: dict[str, MiscCategoryData] = {}
        self.missing_required_files: list[str] = []
        self.missing_optional_zh_files: list[str] = []

        # 缓存已读取的图集尺寸，避免重复打开同一张 PNG
        self._sheet_size_cache: dict[str, tuple[int, int] | None] = {}

        # 读取可选官方中文译名表（严禁编造或 AI 翻译原版物品名）
        self._zh_objects, has_zh_objects = _load_zh_string_table(self.vanilla_dir, "Objects")
        self._zh_weapons, has_zh_weapons = _load_zh_string_table(self.vanilla_dir, "Weapons")
        self._zh_farm_animals, has_zh_animals = _load_zh_string_table(
            self.vanilla_dir, "FarmAnimals"
        )
        if not has_zh_objects:
            self.missing_optional_zh_files.append("Strings/Objects.zh-CN.json")
        if not has_zh_weapons:
            self.missing_optional_zh_files.append("Strings/Weapons.zh-CN.json")
        if not has_zh_animals:
            self.missing_optional_zh_files.append("Strings/FarmAnimals.zh-CN.json")

        # 预载 Data/Objects.json（供作物/种子、鱼类、工匠产品及农田生长作物共享）
        self._objects_data: dict | None = self._safe_load_json("Data/Objects.json")

        # 依次构建 9 大分类
        self.categories["crop_seed"] = self._build_objects_category(
            category_id="crop_seed",
            title=CATEGORY_DEFINITIONS[0][1],
            allowed_categories=set(CROP_SEED_CATEGORIES.keys()),
            subgroup_map=CROP_SEED_CATEGORIES,
        )
        self.categories["crop_growth"] = self._build_crop_growth_category()
        self.categories["fish"] = self._build_objects_category(
            category_id="fish",
            title=CATEGORY_DEFINITIONS[2][1],
            allowed_categories={CATEGORY_FISH},
            subgroup_map={CATEGORY_FISH: "鱼类"},
        )
        self.categories["artisan"] = self._build_objects_category(
            category_id="artisan",
            title=CATEGORY_DEFINITIONS[3][1],
            allowed_categories={CATEGORY_ARTISAN},
            subgroup_map={CATEGORY_ARTISAN: "工匠产品"},
        )
        self.categories["weapon"] = self._build_weapons_category()
        self.categories["animal"] = self._build_animals_category()
        world_map_cat, world_map_stems = self._build_world_map_category()
        self.categories["world_map"] = world_map_cat
        self.categories["ui"] = self._build_ui_category(world_map_stems)
        self.categories["terrain"] = self._build_terrain_category()

        # 汇总全局缺失的关键原版资产清单（去重保序）
        seen_missing: set[str] = set()
        for cat_id, _, _, _ in CATEGORY_DEFINITIONS:
            cat = self.categories[cat_id]
            for mf in cat.missing_files:
                if mf not in seen_missing:
                    seen_missing.add(mf)
                    self.missing_required_files.append(mf)

    def _safe_load_json(self, rel_path: str) -> dict | None:
        file_path = self.vanilla_dir / rel_path
        if not file_path.is_file():
            return None
        try:
            data = load_json5_file(file_path)
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _get_sheet_size(self, cp_target: str) -> tuple[int, int] | None:
        key = normalize_target(cp_target).lower()
        if key not in self._sheet_size_cache:
            png_path = _resolve_target_png(self.vanilla_dir, cp_target)
            self._sheet_size_cache[key] = _read_png_size(png_path)
        return self._sheet_size_cache[key]

    def list_categories(self) -> list[MiscCategoryData]:
        """按预设顺序返回全部 9 个杂项分类。"""
        return [self.categories[cat_id] for cat_id, _, _, _ in CATEGORY_DEFINITIONS]

    def get_category(self, category_id: str) -> MiscCategoryData:
        return self.categories[category_id]

    # ------------------------------------------------------------------
    # 1 / 3 / 4：Data/Objects.json 派生分类（作物/种子、鱼类、工匠产品）
    # ------------------------------------------------------------------
    def _build_objects_category(
        self,
        category_id: str,
        title: str,
        allowed_categories: set[int],
        subgroup_map: dict[int, str],
    ) -> MiscCategoryData:
        cat = MiscCategoryData(
            category_id=category_id,
            title=title,
            mode="edit_image",
            high_risk=False,
        )
        if self._objects_data is None:
            cat.missing_files.append("Data/Objects.json")
            cat.notice = cat.unavailable_message
            return cat

        missing_sheets: list[str] = []
        skipped_missing = 0
        items: list[MiscTargetInfo] = []

        for raw_id, info in self._objects_data.items():
            if not isinstance(info, dict):
                continue
            raw_cat = info.get("Category")
            if raw_cat not in allowed_categories:
                continue

            raw_idx = info.get("SpriteIndex")
            if raw_idx is None:
                continue
            try:
                sprite_index = int(raw_idx)
            except (TypeError, ValueError):
                continue
            if sprite_index < 0:
                continue

            raw_tex = info.get("Texture")
            cp_target = normalize_target(str(raw_tex)) if raw_tex else "Maps/springobjects"

            # 严禁硬编码图集列数：必须由真实原版 PNG 宽度除以 16 计算！
            sheet_size = self._get_sheet_size(cp_target)
            if sheet_size is None:
                rel_png = f"{cp_target}.png"
                if rel_png not in missing_sheets:
                    missing_sheets.append(rel_png)
                skipped_missing += 1
                continue

            sheet_w, sheet_h = sheet_size
            cols = sheet_w // OBJECT_TILE_WIDTH
            if cols <= 0:
                continue
            col = sprite_index % cols
            row = sprite_index // cols
            x = col * OBJECT_TILE_WIDTH
            y = row * OBJECT_TILE_HEIGHT
            if x + OBJECT_TILE_WIDTH > sheet_w or y + OBJECT_TILE_HEIGHT > sheet_h:
                continue

            item_id = str(raw_id).strip()
            item_name = str(info.get("Name", "")).strip() or item_id
            zh_name = _extract_localized_zh(
                str(info.get("DisplayName", "") or ""),
                "Objects",
                self._zh_objects,
            )

            items.append(
                MiscTargetInfo(
                    category_id=category_id,
                    item_id=item_id,
                    item_name=item_name,
                    cp_target=cp_target,
                    mode="edit_image",
                    width=OBJECT_TILE_WIDTH,
                    height=OBJECT_TILE_HEIGHT,
                    to_area=(x, y, OBJECT_TILE_WIDTH, OBJECT_TILE_HEIGHT),
                    sprite_index=sprite_index,
                    zh_name=zh_name,
                    subgroup=subgroup_map.get(raw_cat, ""),
                    high_risk=False,
                    vanilla_png=_resolve_target_png(self.vanilla_dir, cp_target),
                )
            )

        items.sort(key=lambda t: (t.cp_target.lower(), t.sprite_index or 0, t.item_id))
        cat.items = items
        cat.missing_files = missing_sheets
        cat.skipped_missing_count = skipped_missing

        if not items:
            cat.notice = cat.unavailable_message
        elif missing_sheets:
            cat.notice = (
                f"提示：本地 vanilla 缺少 {', '.join(missing_sheets)}，"
                f"当前仅显示已有图集的 {len(items)} 项（其余 {skipped_missing} 项解包原版贴图后自动可用）。"
            )
        return cat

    # ------------------------------------------------------------------
    # 2：Data/Crops.json 农田生长作物（TileSheets/crops，128×32 生长条）
    # ------------------------------------------------------------------
    def _build_crop_growth_category(self) -> MiscCategoryData:
        cat = MiscCategoryData(
            category_id="crop_growth",
            title=CATEGORY_DEFINITIONS[1][1],
            mode="edit_image",
            high_risk=False,
        )
        crops_data = self._safe_load_json("Data/Crops.json")
        if crops_data is None:
            cat.missing_files.append("Data/Crops.json")
            cat.notice = cat.unavailable_message
            return cat

        missing_sheets: list[str] = []
        skipped_missing = 0
        items: list[MiscTargetInfo] = []

        for seed_id, info in crops_data.items():
            if not isinstance(info, dict):
                continue
            raw_idx = info.get("SpriteIndex")
            if raw_idx is None:
                continue
            try:
                sprite_index = int(raw_idx)
            except (TypeError, ValueError):
                continue
            if sprite_index < 0:
                continue

            raw_tex = info.get("Texture")
            cp_target = normalize_target(str(raw_tex)) if raw_tex else "TileSheets/crops"
            sheet_size = self._get_sheet_size(cp_target)
            if sheet_size is None:
                rel_png = f"{cp_target}.png"
                if rel_png not in missing_sheets:
                    missing_sheets.append(rel_png)
                skipped_missing += 1
                continue

            sheet_w, sheet_h = sheet_size
            # 由真实 TileSheets/crops.png 宽度除以 128 计算每行生长条列数
            cols = sheet_w // CROP_STRIP_WIDTH
            if cols <= 0:
                continue
            col = sprite_index % cols
            row = sprite_index // cols
            x = col * CROP_STRIP_WIDTH
            y = row * CROP_STRIP_HEIGHT
            if x + CROP_STRIP_WIDTH > sheet_w or y + CROP_STRIP_HEIGHT > sheet_h:
                continue

            seed_key = str(seed_id).strip()
            harvest_id = str(info.get("HarvestItemId", "") or "").strip()

            seed_obj = (self._objects_data or {}).get(seed_key) if self._objects_data else None
            harvest_obj = (self._objects_data or {}).get(harvest_id) if self._objects_data else None

            harvest_name = (
                str(harvest_obj.get("Name", "")).strip()
                if isinstance(harvest_obj, dict)
                else ""
            )
            seed_name = (
                str(seed_obj.get("Name", "")).strip()
                if isinstance(seed_obj, dict)
                else ""
            )
            item_name = harvest_name or seed_name or f"Crop_{seed_key}"
            if seed_name and harvest_name and seed_name.lower() != harvest_name.lower():
                # 兼容同图不同种（如四季野生种子共用 SpriteIndex 23），保留种子名方便检索
                item_name = f"{harvest_name} / {seed_name}"

            zh_name = ""
            if isinstance(harvest_obj, dict):
                zh_name = _extract_localized_zh(
                    str(harvest_obj.get("DisplayName", "") or ""),
                    "Objects",
                    self._zh_objects,
                )
            if not zh_name and isinstance(seed_obj, dict):
                zh_name = _extract_localized_zh(
                    str(seed_obj.get("DisplayName", "") or ""),
                    "Objects",
                    self._zh_objects,
                )

            seasons_raw = info.get("Seasons")
            season_tag = (
                "/".join(str(s) for s in seasons_raw)
                if isinstance(seasons_raw, list) and seasons_raw
                else "全季"
            )

            items.append(
                MiscTargetInfo(
                    category_id="crop_growth",
                    item_id=seed_key,
                    item_name=item_name,
                    cp_target=cp_target,
                    mode="edit_image",
                    width=CROP_STRIP_WIDTH,
                    height=CROP_STRIP_HEIGHT,
                    to_area=(x, y, CROP_STRIP_WIDTH, CROP_STRIP_HEIGHT),
                    sprite_index=sprite_index,
                    zh_name=zh_name,
                    subgroup=season_tag,
                    high_risk=False,
                    vanilla_png=_resolve_target_png(self.vanilla_dir, cp_target),
                )
            )

        items.sort(key=lambda t: (t.sprite_index or 0, t.item_id))
        cat.items = items
        cat.missing_files = missing_sheets
        cat.skipped_missing_count = skipped_missing
        if not items:
            cat.notice = cat.unavailable_message
        return cat

    # ------------------------------------------------------------------
    # 5：Data/Weapons.json 武器（TileSheets/weapons，16×16）
    # ------------------------------------------------------------------
    def _build_weapons_category(self) -> MiscCategoryData:
        cat = MiscCategoryData(
            category_id="weapon",
            title=CATEGORY_DEFINITIONS[4][1],
            mode="edit_image",
            high_risk=False,
        )
        weapons_data = self._safe_load_json("Data/Weapons.json")
        if weapons_data is None:
            cat.missing_files.append("Data/Weapons.json")
            cat.notice = cat.unavailable_message
            return cat

        missing_sheets: list[str] = []
        skipped_missing = 0
        items: list[MiscTargetInfo] = []

        for raw_id, info in weapons_data.items():
            if not isinstance(info, dict):
                continue
            raw_idx = info.get("SpriteIndex")
            if raw_idx is None:
                continue
            try:
                sprite_index = int(raw_idx)
            except (TypeError, ValueError):
                continue
            if sprite_index < 0:
                continue

            raw_tex = info.get("Texture")
            cp_target = normalize_target(str(raw_tex)) if raw_tex else "TileSheets/weapons"
            sheet_size = self._get_sheet_size(cp_target)
            if sheet_size is None:
                rel_png = f"{cp_target}.png"
                if rel_png not in missing_sheets:
                    missing_sheets.append(rel_png)
                skipped_missing += 1
                continue

            sheet_w, sheet_h = sheet_size
            cols = sheet_w // WEAPON_TILE_WIDTH
            if cols <= 0:
                continue
            col = sprite_index % cols
            row = sprite_index // cols
            x = col * WEAPON_TILE_WIDTH
            y = row * WEAPON_TILE_HEIGHT
            if x + WEAPON_TILE_WIDTH > sheet_w or y + WEAPON_TILE_HEIGHT > sheet_h:
                continue

            item_id = str(raw_id).strip()
            item_name = str(info.get("Name", "")).strip() or item_id
            zh_name = _extract_localized_zh(
                str(info.get("DisplayName", "") or ""),
                "Weapons",
                self._zh_weapons,
            )

            items.append(
                MiscTargetInfo(
                    category_id="weapon",
                    item_id=item_id,
                    item_name=item_name,
                    cp_target=cp_target,
                    mode="edit_image",
                    width=WEAPON_TILE_WIDTH,
                    height=WEAPON_TILE_HEIGHT,
                    to_area=(x, y, WEAPON_TILE_WIDTH, WEAPON_TILE_HEIGHT),
                    sprite_index=sprite_index,
                    zh_name=zh_name,
                    subgroup="武器",
                    high_risk=False,
                    vanilla_png=_resolve_target_png(self.vanilla_dir, cp_target),
                )
            )

        items.sort(key=lambda t: (t.sprite_index or 0, t.item_id))
        cat.items = items
        cat.missing_files = missing_sheets
        cat.skipped_missing_count = skipped_missing
        if not items:
            cat.notice = cat.unavailable_message
        return cat

    # ------------------------------------------------------------------
    # 6：Animals/*.png 动物 / 宠物 / 马（整图 Load）
    # ------------------------------------------------------------------
    def _build_animals_category(self) -> MiscCategoryData:
        cat = MiscCategoryData(
            category_id="animal",
            title=CATEGORY_DEFINITIONS[5][1],
            mode="load",
            high_risk=False,
        )
        animals_dir = self.vanilla_dir / "Animals"
        if not animals_dir.is_dir():
            cat.missing_files.append("Animals/")
            cat.notice = cat.unavailable_message
            return cat

        # 读取 FarmAnimals.json 与 Pets.json 辅助精确细分“农场动物 / 宠物 / 马”
        pet_targets: set[str] = set()
        farm_animal_zh: dict[str, str] = {}

        pets_data = self._safe_load_json("Data/Pets.json")
        if pets_data:
            for pet_info in pets_data.values():
                if not isinstance(pet_info, dict):
                    continue
                for breed in pet_info.get("Breeds") or []:
                    if isinstance(breed, dict) and breed.get("Texture"):
                        pet_targets.add(normalize_target(str(breed["Texture"])).lower())

        farm_data = self._safe_load_json("Data/FarmAnimals.json")
        if farm_data:
            for animal_info in farm_data.values():
                if not isinstance(animal_info, dict):
                    continue
                zh = _extract_localized_zh(
                    str(animal_info.get("DisplayName", "") or ""),
                    "FarmAnimals",
                    self._zh_farm_animals,
                )
                for field_name in ("Texture", "BabyTexture", "HarvestedTexture"):
                    raw_t = animal_info.get(field_name)
                    if raw_t:
                        norm_t = normalize_target(str(raw_t)).lower()
                        if zh:
                            suffix = "（幼年）" if field_name == "BabyTexture" else (
                                "（剪毛后）" if field_name == "HarvestedTexture" else ""
                            )
                            farm_animal_zh[norm_t] = f"{zh}{suffix}"

        items: list[MiscTargetInfo] = []
        for png_file in sorted(animals_dir.glob("*.png")):
            stem = png_file.stem
            lower_stem = stem.lower()
            if lower_stem == "error":
                continue
            size = _read_png_size(png_file)
            if size is None:
                continue
            w, h = size
            cp_target = f"Animals/{stem}"
            lower_target = cp_target.lower()

            if lower_stem == "horse" or lower_stem.startswith("horse"):
                subgroup = "马"
            elif (
                lower_target in pet_targets
                or re.match(r"^(cat|dog|turtle)\d*$", lower_stem) is not None
            ):
                subgroup = "宠物"
            else:
                subgroup = "农场动物"

            items.append(
                MiscTargetInfo(
                    category_id="animal",
                    item_id=stem,
                    item_name=stem,
                    cp_target=cp_target,
                    mode="load",
                    width=w,
                    height=h,
                    to_area=None,
                    zh_name=farm_animal_zh.get(lower_target, ""),
                    subgroup=subgroup,
                    high_risk=False,
                    vanilla_png=png_file,
                )
            )

        subgroup_order = {"农场动物": 0, "宠物": 1, "马": 2}
        items.sort(key=lambda t: (subgroup_order.get(t.subgroup, 9), t.item_name.lower()))
        cat.items = items
        if not items:
            cat.missing_files.append("Animals/*.png")
            cat.notice = cat.unavailable_message
        return cat

    # ------------------------------------------------------------------
    # 7：世界地图（LooseSprites/map*，整图 Load，高覆盖冲突风险）
    # ------------------------------------------------------------------
    def _build_world_map_category(self) -> tuple[MiscCategoryData, set[str]]:
        cat = MiscCategoryData(
            category_id="world_map",
            title=CATEGORY_DEFINITIONS[6][1],
            mode="load",
            high_risk=True,
        )
        loose_dir = self.vanilla_dir / "LooseSprites"
        if not loose_dir.is_dir():
            cat.missing_files.append("LooseSprites/")
            cat.notice = cat.unavailable_message
            return cat, set()

        # 收集 WorldMap.json 中引用的基础贴图名（如 map, map_island）
        world_map_stems: set[str] = set()
        wm_data = self._safe_load_json("Data/WorldMap.json")
        if wm_data:
            for region in wm_data.values():
                if not isinstance(region, dict):
                    continue
                for bt in region.get("BaseTexture") or []:
                    if isinstance(bt, dict) and bt.get("Texture"):
                        norm = normalize_target(str(bt["Texture"]))
                        if norm.lower().startswith("loosesprites/"):
                            world_map_stems.add(norm.split("/", 1)[1].lower())

        items: list[MiscTargetInfo] = []
        matched_stems: set[str] = set()

        for png_file in sorted(loose_dir.glob("*.png")):
            stem = png_file.stem
            lower_stem = stem.lower()
            if FOREIGN_LOCALE_SUFFIX_RE.search(stem):
                continue

            base_stem = lower_stem[:-6] if lower_stem.endswith(".zh-cn") else lower_stem
            is_world_map = (
                base_stem in world_map_stems
                or base_stem == "map"
                or base_stem.startswith("map_")
                or base_stem.startswith("farm_ranching_map")
            )
            if not is_world_map:
                continue

            size = _read_png_size(png_file)
            if size is None:
                continue
            w, h = size
            matched_stems.add(lower_stem)
            if base_stem.startswith("farm_ranching_map"):
                subgroup = "牧场地图叠层"
            elif lower_stem.endswith(".zh-cn"):
                subgroup = "中文世界地图"
            else:
                subgroup = "世界地图"

            items.append(
                MiscTargetInfo(
                    category_id="world_map",
                    item_id=stem,
                    item_name=stem,
                    cp_target=f"LooseSprites/{stem}",
                    mode="load",
                    width=w,
                    height=h,
                    to_area=None,
                    subgroup=subgroup,
                    high_risk=True,
                    vanilla_png=png_file,
                )
            )

        items.sort(
            key=lambda t: (
                0 if t.subgroup in {"世界地图", "中文世界地图"} else 1,
                t.item_name.lower(),
            )
        )
        cat.items = items
        if not items:
            cat.missing_files.append("LooseSprites/map*.png")
            cat.notice = cat.unavailable_message
        return cat, matched_stems

    # ------------------------------------------------------------------
    # 8：UI 界面贴图（LooseSprites/*.png，排除 Fence1/2/3/5 与世界地图）
    # ------------------------------------------------------------------
    def _build_ui_category(self, world_map_stems: set[str]) -> MiscCategoryData:
        cat = MiscCategoryData(
            category_id="ui",
            title=CATEGORY_DEFINITIONS[7][1],
            mode="load",
            high_risk=True,
        )
        loose_dir = self.vanilla_dir / "LooseSprites"
        if not loose_dir.is_dir():
            cat.missing_files.append("LooseSprites/")
            cat.notice = cat.unavailable_message
            return cat

        items: list[MiscTargetInfo] = []
        for png_file in sorted(loose_dir.glob("*.png")):
            stem = png_file.stem
            lower_stem = stem.lower()

            # 严格排除 Fence1/2/3/5、世界地图与非中文外语重复图
            if lower_stem in EXCLUDED_LOOSE_SPRITES_LOWER:
                continue
            if lower_stem in world_map_stems:
                continue
            if FOREIGN_LOCALE_SUFFIX_RE.search(stem):
                continue

            size = _read_png_size(png_file)
            if size is None:
                continue
            w, h = size
            subgroup = "中文UI" if lower_stem.endswith(".zh-cn") else "UI贴图"

            items.append(
                MiscTargetInfo(
                    category_id="ui",
                    item_id=stem,
                    item_name=stem,
                    cp_target=f"LooseSprites/{stem}",
                    mode="load",
                    width=w,
                    height=h,
                    to_area=None,
                    subgroup=subgroup,
                    high_risk=True,
                    vanilla_png=png_file,
                )
            )

        items.sort(
            key=lambda t: (
                COMMON_UI_PRIORITY.get(t.item_name.lower(), 999),
                t.item_name.lower(),
            )
        )
        cat.items = items
        if not items:
            cat.missing_files.append("LooseSprites/*.png")
            cat.notice = cat.unavailable_message
        return cat

    # ------------------------------------------------------------------
    # 9：户外地砖与地形贴图（Maps/*.png，排除 springobjects，整图 Load，高风险）
    # ------------------------------------------------------------------
    def _build_terrain_category(self) -> MiscCategoryData:
        cat = MiscCategoryData(
            category_id="terrain",
            title=CATEGORY_DEFINITIONS[8][1],
            mode="load",
            high_risk=True,
        )
        maps_dir = self.vanilla_dir / "Maps"
        if not maps_dir.is_dir():
            cat.missing_files.append("Maps/（如 spring_outdoorsTileSheet.png、townInterior.png、walls_and_floors.png）")
            cat.notice = cat.unavailable_message
            return cat

        items: list[MiscTargetInfo] = []
        for png_file in sorted(maps_dir.glob("*.png")):
            stem = png_file.stem
            lower_stem = stem.lower()
            # springobjects 是物品图标图集，严禁混入整图替换的地砖分类
            if lower_stem in {"springobjects", "error"}:
                continue
            if FOREIGN_LOCALE_SUFFIX_RE.search(stem):
                continue

            size = _read_png_size(png_file)
            if size is None:
                continue
            w, h = size

            if "outdoorstilesheet" in lower_stem:
                subgroup = "户外地形"
            elif "towninterior" in lower_stem:
                subgroup = "室内贴图"
            elif "walls_and_floors" in lower_stem:
                subgroup = "墙纸地板"
            else:
                subgroup = "地图图集"

            items.append(
                MiscTargetInfo(
                    category_id="terrain",
                    item_id=stem,
                    item_name=stem,
                    cp_target=f"Maps/{stem}",
                    mode="load",
                    width=w,
                    height=h,
                    to_area=None,
                    subgroup=subgroup,
                    high_risk=True,
                    vanilla_png=png_file,
                )
            )

        priority = {"户外地形": 0, "室内贴图": 1, "墙纸地板": 2, "地图图集": 3}
        items.sort(key=lambda t: (priority.get(t.subgroup, 9), t.item_name.lower()))
        cat.items = items
        if not items:
            cat.missing_files.append("Maps/*.png")
            cat.notice = cat.unavailable_message
        return cat
