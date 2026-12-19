"""
模块 1.2：原版素材与数据反查器（Vanilla Lookup）

这个文件只负责一件事：
拿到 CP 规则里的 Target（比如 "Buildings/Water Obelisk" 或 "Portraits/Abigail"），
对照本地 vanilla/ 里的原版数据和贴图，回答两个问题：
1. 这个资源能不能转换成 AT？（不能就给出通俗的中文跳过原因）
2. 如果能转，它在 AT 里的 Type、ItemName、原版贴图路径、原版宽高分别是多少？
"""

from dataclasses import dataclass
from pathlib import Path
import re

from PIL import Image  # Pillow 库：用来读取 PNG 图片的像素宽高

from src.cp_parser import load_json5_file, normalize_target

# 提取 BigCraftables.json DisplayName 中的本地化键，例如 "[LocalizedText Strings\\BigCraftables:Keg_Name]" -> "Keg_Name"
BIG_CRAFTABLE_LOC_KEY_PATTERN = re.compile(r"Strings\\+BigCraftables:([A-Za-z0-9_]+)", re.IGNORECASE)

# 物品/小配件图集（如 Maps/springobjects、TileSheets/Objects_2），需单独提示，避免误判为“大地图”
UNSUPPORTED_OBJECT_SHEET_TARGETS: set[str] = {
    "maps/springobjects",
    "tilesheets/objects_2",
    "tilesheets/objects",
}

# AT 框架本身不支持的资源目录前缀 -> 对应的中文跳过原因
UNSUPPORTED_PREFIX_REASONS = {
    "portraits/": "AT 框架不支持修改人物立绘（Portraits）",
    "loosesprites/": "AT 框架不支持修改 UI 界面与杂项图标（LooseSprites）",
    "maps/": "AT 框架不支持修改大地图与地图图块（Maps）",
    "minigames/": "AT 框架不支持修改小游戏画面（Minigames）",
    "strings/": "这是游戏文字翻译文件（Strings），不是图片贴图",
    "data/": "这是游戏数据文件（Data），不是图片贴图",
    "fonts/": "AT 框架不支持修改字体文件（Fonts）",
    "effects/": "AT 框架不支持修改特效着色器（Effects）",
}


# 农舍 Buildings/houses.png 的 4 个等级切片坐标：(AT ItemName, (左, 上, 右, 下))
# 对照 vanilla/Data/Buildings.json：每级农舍尺寸为 160x144，竖着排 3 栋
# 对照 docs/at-wiki/Texture-Names.md：3 级农舍（带地下室）外观复用 2 级农舍贴图
FARMHOUSE_SLICES: list[tuple[str, tuple[int, int, int, int]]] = [
    ("Farmhouse_0", (0, 0, 160, 144)),
    ("Farmhouse_1", (0, 144, 160, 288)),
    ("Farmhouse_2", (0, 288, 160, 432)),
    ("Farmhouse_3", (0, 288, 160, 432)),
]

# 1.6 原版 TileSheets/Craftables 图集固定网格参数：宽 128px，每格 16×32，每行 8 格
CRAFTABLE_TILE_WIDTH = 16
CRAFTABLE_TILE_HEIGHT = 32
CRAFTABLE_SHEET_COLS = 8
CRAFTABLES_CP_TARGET = "TileSheets/Craftables"

# 1.6 原版栅栏与门（LooseSprites/Fence1/2/3/5，对照 Data/Fences.json）
# 4 张原版栅栏贴图均为 48×352；其中下半截 Y=128..352（48×224）为门（Gate）区域
FENCE_TEXTURE_WIDTH = 48
FENCE_TEXTURE_HEIGHT = 352
GATE_TEXTURE_WIDTH = 48
GATE_TEXTURE_HEIGHT = 224
GATE_TO_AREA: tuple[int, int, int, int] = (0, 128, 48, 224)
ALL_FENCE_CP_TARGETS = (
    "LooseSprites/Fence1, LooseSprites/Fence2, LooseSprites/Fence3, LooseSprites/Fence5"
)


@dataclass(frozen=True)
class FenceInfo:
    """1.6 原版栅栏 / 门反查信息（对应 LooseSprites/Fence1/2/3/5）。"""

    item_name: str      # AT ItemName：Wood Fence / Stone Fence / Iron Fence / Hardwood Fence / Gate
    item_id: str        # 1.6 Data/Fences.json 里的物品 ID：322 / 323 / 324 / 298 / 325
    cp_target: str      # CP Target：LooseSprites/Fence1 / Fence2 / Fence3 / Fence5（门为四图逗号合集）
    width: int          # 48
    height: int         # 栅栏 352，门 224
    to_area: tuple[int, int, int, int] | None = None  # 门专用：(0, 128, 48, 224)
    is_gate: bool = False


VANILLA_FENCES_AND_GATES: tuple[FenceInfo, ...] = (
    FenceInfo("Wood Fence", "322", "LooseSprites/Fence1", FENCE_TEXTURE_WIDTH, FENCE_TEXTURE_HEIGHT),
    FenceInfo("Stone Fence", "323", "LooseSprites/Fence2", FENCE_TEXTURE_WIDTH, FENCE_TEXTURE_HEIGHT),
    FenceInfo("Iron Fence", "324", "LooseSprites/Fence3", FENCE_TEXTURE_WIDTH, FENCE_TEXTURE_HEIGHT),
    FenceInfo("Hardwood Fence", "298", "LooseSprites/Fence5", FENCE_TEXTURE_WIDTH, FENCE_TEXTURE_HEIGHT),
    FenceInfo(
        "Gate",
        "325",
        ALL_FENCE_CP_TARGETS,
        GATE_TEXTURE_WIDTH,
        GATE_TEXTURE_HEIGHT,
        to_area=GATE_TO_AREA,
        is_gate=True,
    ),
)

FENCE_BY_NAME: dict[str, FenceInfo] = {f.item_name.lower(): f for f in VANILLA_FENCES_AND_GATES}
FENCE_BY_ID: dict[str, FenceInfo] = {f.item_id.lower(): f for f in VANILLA_FENCES_AND_GATES}
FENCE_BY_TARGET: dict[str, FenceInfo] = {
    f.cp_target.lower(): f for f in VANILLA_FENCES_AND_GATES if not f.is_gate
}

# 特殊工艺品防坑名单（小写英文名）：
# 1. 箱子类：含开盖动画帧和/或箱子染色遮罩，AT 框架对箱子染色和开盖帧支持有限
CHEST_CRAFTABLE_NAMES: set[str] = {
    "chest",
    "stone chest",
    "big chest",
    "big stone chest",
    "junimo chest",
    "mini-shipping bin",
    "mini-fridge",
}

# 2. 已知带工作动画帧或独立绘制部件的机器（对照 1.6 BigCraftables 与 AT Wiki Texture-Exceptions）
ANIMATED_MACHINE_CRAFTABLE_NAMES: set[str] = {
    "furnace",
    "heavy furnace",
    "charcoal kiln",
    "wood chipper",
    "fish smoker",
    "incubator",
    "slime incubator",
    "ostrich incubator",
    "geode crusher",
    "loom",
    "auto-petter",
    "dehydrator",
    "bait maker",
    "campfire",
}


def get_craftable_warning(item_name: str) -> str:
    """
    CP 转 AT 用：判断原版工艺品是否属于需要防坑提醒的特殊项（箱子类 / 带工作动画帧机器 / 火盆）。
    返回通俗的中文警告提示；普通静态工艺品返回空字符串。
    """
    lower = item_name.strip().lower()
    if lower in CHEST_CRAFTABLE_NAMES:
        return (
            "⚠ 箱子类防坑提醒：已导出基础帧，但开盖动画帧与箱子染色（Recoloring）在 AT 中可能受限或失效"
        )
    if lower in ANIMATED_MACHINE_CRAFTABLE_NAMES or "brazier" in lower:
        extra = ""
        if lower in {"loom", "auto-petter"}:
            extra = "（AT Wiki 注明织布机纺轮/自动抚摸机机械臂需额外处理）"
        return (
            f"⚠ 工作动画帧防坑提醒：已导出静态基础帧，但工作状态动画/火焰/附加部件在 AT 中可能受限{extra}"
        )
    return ""


def get_craftable_at_to_cp_warning(item_name: str) -> str:
    """
    AT 转 CP 用：判断原版工艺品是否属于箱子类或已知工作动画帧机器，分别给出精准防坑提醒。
    """
    lower = item_name.strip().lower()
    if lower in CHEST_CRAFTABLE_NAMES:
        return (
            "⚠ 箱子类防坑提醒：AT 通常仅含单帧静态图，开盖动画帧与箱子染色（Recoloring）在 CP 局部补丁下仍可能显示原版"
        )
    if lower in ANIMATED_MACHINE_CRAFTABLE_NAMES or "brazier" in lower:
        return (
            "⚠ 工作动画帧防坑提醒：AT 通常仅含单帧静态图，工作动画/火焰/附加部件帧在 CP 局部补丁下仍会显示原版"
        )
    return ""


@dataclass
class CraftableInfo:
    """1.6 原版工艺品（Data/BigCraftables.json）的一条完整反查信息。"""

    item_id: str      # 物品 ID（1.5 为数字字符串如 "130"，1.6 新增为字符串如 "BigChest"）
    item_name: str    # 1.6 原版英文名（用于 AT 的 ItemName），例如 "Chest"、"Furnace"
    sprite_index: int # TileSheets/Craftables 中的格子索引（从 0 开始）
    col: int          # 所在列（0~7）
    row: int          # 所在行（0~45+）
    x: int            # 像素左坐标（col * 16）
    y: int            # 像素上坐标（row * 32）
    width: int = CRAFTABLE_TILE_WIDTH
    height: int = CRAFTABLE_TILE_HEIGHT
    warning: str = "" # 特殊项防坑提醒（箱子/动画机器）
    is_duplicate_name: bool = False  # 是否存在多个不同 SpriteIndex 共用同一英文名（如 8 个 Rarecrow）
    zh_name: str = "" # 1.6 原版中文译名（来自 vanilla/Strings/BigCraftables.zh-CN.json，缺失时为空）

    @property
    def display_name(self) -> str:
        """报告与界面展示用名称：有中文译名时显示“中文名 (EnglishName)”，否则显示英文原名。"""
        if self.zh_name:
            return f"{self.zh_name} ({self.item_name})"
        return self.item_name

    @property
    def selector_label(self) -> str:
        """工作台下拉框显示文字，例如：小桶 (Keg) [ID:12] (16x32)。"""
        return f"{self.display_name} [ID:{self.item_id}] ({self.width}x{self.height})"

    def matches_query(self, query: str) -> bool:
        """支持按中文名、英文名、物品 ID 或格子编号做忽略大小写的模糊搜索。"""
        q = query.strip().lower()
        if not q:
            return True
        return (
            q in self.item_name.lower()
            or q in self.zh_name.lower()
            or q in self.item_id.lower()
            or q == str(self.sprite_index)
        )

    @property
    def crop_box(self) -> tuple[int, int, int, int]:
        """返回 Pillow crop 所需的 (左, 上, 右, 下) 像素区域。"""
        return (self.x, self.y, self.x + self.width, self.y + self.height)

    @property
    def to_area(self) -> tuple[int, int, int, int]:
        """返回 CP EditImage 所需的 (x, y, width, height) 区域。"""
        return (self.x, self.y, self.width, self.height)


@dataclass
class BuildingOption:
    """给 GUI“PNG 一键制包”下拉框使用的原版建筑选项。"""

    item_name: str                                    # 例如 "Water Obelisk" 或 "Farmhouse_1"
    cp_target: str                                    # 例如 "Buildings/Water Obelisk" 或 "Buildings/houses"
    width: int                                        # 原版宽度
    height: int                                       # 原版高度
    has_paint_mask: bool                              # 是否有原版涂装遮罩
    to_area: tuple[int, int, int, int] | None = None  # 若为农舍切片，记录 (x, y, 宽, 高)

    @property
    def display_label(self) -> str:
        """下拉框里给用户看的文字，例如：Water Obelisk (48x128)"""
        return f"{self.item_name} ({self.width}x{self.height})"


@dataclass
class VanillaAssetInfo:
    """查到的原版素材完整信息，后面做像素差分和生成 texture.json 都要用它。"""

    at_type: str                                   # AT 的 Type 字段，例如 "Building"、"Craftable"
    item_name: str                                 # AT 的 ItemName 字段，例如 "Water Obelisk" 或 "Chest"
    vanilla_image: Path                            # 原版 PNG 贴图路径，例如 vanilla/Buildings/houses.png
    texture_width: int                             # 原版贴图宽度（像素）
    texture_height: int                            # 原版贴图高度（像素）
    has_paint_mask: bool                           # 这个建筑在原版里是否有涂装遮罩（_PaintMask.png）
    crop_box: tuple[int, int, int, int] | None = None  # 若需要从复合图中切出子区域，填 (左, 上, 右, 下)
    sprite_index: int | None = None                # 工艺品图集中的格子索引（TileSheets/Craftables 专用）
    item_id: str = ""                              # 1.6 原版物品 ID（如 "130" 或 "BigChest"）
    warning: str = ""                              # 特殊项防坑提醒（如箱子类、带工作动画帧机器）
    is_duplicate_name: bool = False                # 是否为重名工艺品（如 8 个 Rarecrow），写出 AT 时需用 ItemId 区分
    zh_name: str = ""                              # 1.6 原版中文译名（缺失时为空）


@dataclass
class LookupResult:
    """
    反查结果：
    - supported=True 时，assets 列表里存放 1 个或多个素材（普通建筑 1 个，农舍 houses 为 4 个）
    - supported=False 时，skip_reason 写明中文跳过原因
    """

    supported: bool
    assets: list[VanillaAssetInfo] | None = None
    skip_reason: str = ""

    @property
    def asset(self) -> VanillaAssetInfo | None:
        """兼容旧写法：返回第一条素材信息。"""
        return self.assets[0] if self.assets else None


class VanillaLookup:
    """原版数据查询器。初始化时会加载一次 vanilla/Data/Buildings.json 缓存起来。"""

    def __init__(self, vanilla_dir: Path | str = "vanilla") -> None:
        self.vanilla_dir = Path(vanilla_dir)
        if not self.vanilla_dir.is_dir():
            raise NotADirectoryError(f"找不到原版素材目录：{self.vanilla_dir}")

        # 建立“原版贴图路径(小写) -> 建筑正式名称”的查表字典
        # 例如："buildings/water obelisk" -> "Water Obelisk"
        self.building_texture_to_name = self._load_building_index()

        # 加载 1.6 原版工艺品（Data/BigCraftables.json）反查表：
        # 支持 SpriteIndex / 英文原名 (ItemName) / 物品ID 互查
        (
            self.craftables_by_index,
            self.craftables_by_id,
            self.craftables_by_name,
        ) = self._load_craftables_index()

    def _load_building_index(self) -> dict[str, str]:
        """读取 vanilla/Data/Buildings.json，整理出所有原版建筑的贴图索引。"""
        buildings_json = self.vanilla_dir / "Data" / "Buildings.json"
        if not buildings_json.is_file():
            raise FileNotFoundError(f"找不到原版建筑数据文件：{buildings_json}")

        raw_data = load_json5_file(buildings_json)
        index: dict[str, str] = {}

        for building_id, info in raw_data.items():
            if not isinstance(info, dict):
                continue
            texture_path = info.get("Texture")
            if texture_path:
                # 统一转成正斜杠 + 小写，避免 Windows 大小写或反斜杠导致查不到
                key = normalize_target(str(texture_path)).lower()
                index[key] = str(building_id).strip()

        return index

    def _load_craftables_index(
        self,
    ) -> tuple[dict[int, CraftableInfo], dict[str, CraftableInfo], dict[str, list[CraftableInfo]]]:
        """
        读取 vanilla/Data/BigCraftables.json，建立 1.6 原版工艺品反查表：
        - craftables_by_index: SpriteIndex -> CraftableInfo
        - craftables_by_id: 物品ID(小写) -> CraftableInfo
        - craftables_by_name: 英文原名(小写) -> list[CraftableInfo]（按 SpriteIndex 升序）
        """
        by_index: dict[int, CraftableInfo] = {}
        by_id: dict[str, CraftableInfo] = {}
        by_name: dict[str, list[CraftableInfo]] = {}

        bc_json = self.vanilla_dir / "Data" / "BigCraftables.json"
        if not bc_json.is_file():
            return by_index, by_id, by_name

        # 可选加载 1.6 原版中文译名表（缺失时平稳降级为英文名，不报错）
        zh_strings: dict[str, str] = {}
        zh_json = self.vanilla_dir / "Strings" / "BigCraftables.zh-CN.json"
        if zh_json.is_file():
            try:
                raw_zh = load_json5_file(zh_json)
                if isinstance(raw_zh, dict):
                    zh_strings = {str(k): str(v).strip() for k, v in raw_zh.items() if v}
            except Exception:
                zh_strings = {}

        raw_data = load_json5_file(bc_json)
        for raw_id, info in raw_data.items():
            if not isinstance(info, dict):
                continue

            # 只收录使用默认 TileSheets/Craftables 图集的原版工艺品
            custom_tex = info.get("Texture")
            if custom_tex and normalize_target(str(custom_tex)).lower() != CRAFTABLES_CP_TARGET.lower():
                continue

            raw_index = info.get("SpriteIndex")
            if raw_index is None:
                continue
            try:
                sprite_index = int(raw_index)
            except (TypeError, ValueError):
                continue
            if sprite_index < 0:
                continue

            item_id = str(raw_id).strip()
            item_name = str(info.get("Name", "")).strip()
            if not item_name:
                continue

            zh_name = ""
            raw_display = str(info.get("DisplayName", "") or "")
            loc_match = BIG_CRAFTABLE_LOC_KEY_PATTERN.search(raw_display)
            if loc_match and zh_strings:
                zh_name = zh_strings.get(loc_match.group(1), "")

            col = sprite_index % CRAFTABLE_SHEET_COLS
            row = sprite_index // CRAFTABLE_SHEET_COLS
            entry = CraftableInfo(
                item_id=item_id,
                item_name=item_name,
                sprite_index=sprite_index,
                col=col,
                row=row,
                x=col * CRAFTABLE_TILE_WIDTH,
                y=row * CRAFTABLE_TILE_HEIGHT,
                warning=get_craftable_warning(item_name),
                zh_name=zh_name,
            )

            by_index[sprite_index] = entry
            by_id[item_id.lower()] = entry
            by_name.setdefault(item_name.lower(), []).append(entry)

        # 同名多格条目（如 Rarecrow、House Plant）按 SpriteIndex 升序排列，并打上重名标记
        for items in by_name.values():
            items.sort(key=lambda c: c.sprite_index)
            if len(items) > 1:
                for item in items:
                    item.is_duplicate_name = True

        return by_index, by_id, by_name

    def get_craftable_by_index(self, sprite_index: int) -> CraftableInfo | None:
        """按 TileSheets/Craftables 格子索引反查 1.6 原版工艺品。"""
        return self.craftables_by_index.get(sprite_index)

    def get_craftable_by_id(self, item_id: str) -> CraftableInfo | None:
        """按物品 ID（兼容带 (BC) 前缀或纯 ID）反查 1.6 原版工艺品。"""
        clean = item_id.strip()
        if clean.lower().startswith("(bc)"):
            clean = clean[4:].strip()
        return self.craftables_by_id.get(clean.lower())

    def get_craftable_by_name(self, item_name: str) -> CraftableInfo | None:
        """按 1.6 原版英文名（忽略大小写）反查工艺品；同名多格时返回首个主条目。"""
        matches = self.craftables_by_name.get(item_name.strip().lower())
        return matches[0] if matches else None

    def list_all_craftables(self) -> list[CraftableInfo]:
        """返回按 SpriteIndex 升序排列的全部 1.6 原版工艺品列表。"""
        return [self.craftables_by_index[idx] for idx in sorted(self.craftables_by_index)]

    def get_fence_or_gate_by_name(self, item_name: str) -> FenceInfo | None:
        """按 AT ItemName 反查 1.6 原版栅栏或门（Wood/Stone/Iron/Hardwood Fence、Gate）。"""
        return FENCE_BY_NAME.get(item_name.strip().lower())

    def get_fence_or_gate_by_id(self, item_id: str) -> FenceInfo | None:
        """按物品 ID（兼容 (O)322 / (BC)322 / 322）反查 1.6 原版栅栏或门。"""
        clean = item_id.strip()
        for prefix in ("(o)", "(bc)"):
            if clean.lower().startswith(prefix):
                clean = clean[len(prefix):].strip()
                break
        return FENCE_BY_ID.get(clean.lower())

    def lookup(self, target: str) -> LookupResult:
        """
        根据 CP 的 Target 路径查询原版素材信息。
        例如传入 "Buildings/Water Obelisk"、"TileSheets/Craftables" 或 "LooseSprites/Fence1"，返回 LookupResult。
        """
        clean_target = normalize_target(target)
        lower_target = clean_target.lower()

        # 第 0 关：优先识别物品/小配件图集（如 Maps/springobjects、TileSheets/Objects_2），避免误归类为大地图
        if lower_target in UNSUPPORTED_OBJECT_SHEET_TARGETS:
            return LookupResult(
                supported=False,
                skip_reason=f"暂不支持物品/小配件图集（{clean_target}）转换，需手动处理",
            )

        # 第 0.5 关：1.6 原版栅栏贴图（LooseSprites/Fence1/2/3/5），优先于 LooseSprites/ 跳过规则
        if lower_target in FENCE_BY_TARGET:
            return self._lookup_fence(lower_target)

        # 第 1 关：检查是不是 AT 框架本身就不支持的类型（如立绘、UI、大地图）
        for prefix, reason in UNSUPPORTED_PREFIX_REASONS.items():
            if lower_target.startswith(prefix):
                return LookupResult(supported=False, skip_reason=reason)

        # 第 2 关：Buildings/ 建筑类单图与农舍 houses 复合图
        if lower_target.startswith("buildings/"):
            return self._lookup_building(clean_target)

        # 第 3 关：TileSheets/Craftables 1.6 原版工艺品图集（16×32 逐格拆分）
        if lower_target == CRAFTABLES_CP_TARGET.lower():
            return self._lookup_craftables()

        # 其他目录（例如 TileSheets/furniture 家具图集、Animals/ 动物等），当前阶段先跳过并说明
        return LookupResult(
            supported=False,
            skip_reason=f"当前版本支持 Buildings 建筑、TileSheets/Craftables 工艺品与 LooseSprites/Fence1~5 栅栏，暂未处理 {clean_target} 类素材",
        )

    def _lookup_fence(self, lower_target: str) -> LookupResult:
        """处理 LooseSprites/Fence1/2/3/5 原版栅栏贴图反查。"""
        fence = FENCE_BY_TARGET[lower_target]
        filename = fence.cp_target.split("/", 1)[1] + ".png"
        vanilla_png = self.vanilla_dir / "LooseSprites" / filename
        if not vanilla_png.is_file():
            return LookupResult(
                supported=False,
                skip_reason=f"在原版目录中找不到栅栏贴图：{vanilla_png}",
            )

        with Image.open(vanilla_png) as img:
            width, height = img.size

        asset = VanillaAssetInfo(
            at_type="Craftable",
            item_name=fence.item_name,
            vanilla_image=vanilla_png,
            texture_width=width,
            texture_height=height,
            has_paint_mask=False,
            item_id=fence.item_id,
        )
        return LookupResult(supported=True, assets=[asset])

    def _lookup_craftables(self) -> LookupResult:
        """返回 1.6 原版 TileSheets/Craftables 中所有已知工艺品的 16×32 切片列表。"""
        vanilla_png = self.vanilla_dir / "TileSheets" / "Craftables.png"
        if not vanilla_png.is_file():
            return LookupResult(
                supported=False,
                skip_reason=f"在原版目录中找不到工艺品图集：{vanilla_png}",
            )
        if not self.craftables_by_index:
            return LookupResult(
                supported=False,
                skip_reason=f"在原版目录中找不到工艺品数据文件：{self.vanilla_dir / 'Data' / 'BigCraftables.json'}",
            )

        assets: list[VanillaAssetInfo] = []
        for info in self.list_all_craftables():
            assets.append(
                VanillaAssetInfo(
                    at_type="Craftable",
                    item_name=info.item_name,
                    vanilla_image=vanilla_png,
                    texture_width=info.width,
                    texture_height=info.height,
                    has_paint_mask=False,
                    crop_box=info.crop_box,
                    sprite_index=info.sprite_index,
                    item_id=info.item_id,
                    warning=info.warning,
                    is_duplicate_name=info.is_duplicate_name,
                    zh_name=info.zh_name,
                )
            )
        return LookupResult(supported=True, assets=assets)

    def _lookup_building(self, clean_target: str) -> LookupResult:
        """专门处理 Buildings/ 开头的建筑贴图反查。"""
        # 拿到 "Buildings/" 后面的文件名部分，例如 "Water Obelisk"
        relative_name = clean_target.split("/", 1)[1].strip()
        lower_name = relative_name.lower()

        # 特殊排除 1：涂装遮罩本身不是独立建筑
        if lower_name.endswith("_paintmask"):
            return LookupResult(
                supported=False,
                skip_reason="这是建筑涂装遮罩文件（_PaintMask），不是独立的建筑贴图",
            )

        # 特殊处理：houses.png 包含农舍 0~3 级多阶段，自动拆分为 Farmhouse_0..3 四个切片
        if lower_name == "houses":
            return self._lookup_farmhouse()

        # 在 vanilla/Buildings/ 下找对应的原版 PNG 贴图
        vanilla_png = self.vanilla_dir / "Buildings" / f"{relative_name}.png"
        if not vanilla_png.is_file():
            return LookupResult(
                supported=False,
                skip_reason=f"在原版目录中找不到对应建筑贴图：{vanilla_png}",
            )

        # 优先用 Buildings.json 查到的正式建筑名；查不到时（如 Mailbox）退回用文件名
        item_name = self.building_texture_to_name.get(clean_target.lower(), relative_name)

        # 用 Pillow 打开原版图片，读取准确的像素宽度和高度
        # 对照 AT 文档：TextureWidth / TextureHeight 必须填写原版贴图的尺寸
        with Image.open(vanilla_png) as img:
            width, height = img.size

        # 检查原版同目录下有没有对应的涂装遮罩文件（例如 Deluxe Barn_PaintMask.png）
        paint_mask_png = self.vanilla_dir / "Buildings" / f"{relative_name}_PaintMask.png"
        has_paint_mask = paint_mask_png.is_file()

        asset = VanillaAssetInfo(
            at_type="Building",
            item_name=item_name,
            vanilla_image=vanilla_png,
            texture_width=width,
            texture_height=height,
            has_paint_mask=has_paint_mask,
        )
        return LookupResult(supported=True, assets=[asset])

    def _lookup_farmhouse(self) -> LookupResult:
        """专门把 Buildings/houses 拆成 Farmhouse_0 ~ Farmhouse_3 四个独立的农舍切片。"""
        vanilla_png = self.vanilla_dir / "Buildings" / "houses.png"
        if not vanilla_png.is_file():
            return LookupResult(
                supported=False,
                skip_reason=f"在原版目录中找不到农舍贴图：{vanilla_png}",
            )

        has_paint_mask = (self.vanilla_dir / "Buildings" / "houses_PaintMask.png").is_file()
        slices: list[VanillaAssetInfo] = []
        for item_name, box in FARMHOUSE_SLICES:
            left, top, right, bottom = box
            slices.append(
                VanillaAssetInfo(
                    at_type="Building",
                    item_name=item_name,
                    vanilla_image=vanilla_png,
                    texture_width=right - left,   # 160
                    texture_height=bottom - top,  # 144
                    has_paint_mask=has_paint_mask,
                    crop_box=box,
                )
            )
        return LookupResult(supported=True, assets=slices)

    def list_all_buildings(self) -> list[BuildingOption]:
        """
        扫描 vanilla/Buildings/，列出所有支持一键制包的原版建筑清单
        （包含所有普通建筑 + Farmhouse_0 ~ Farmhouse_3 四个农舍选项）。
        """
        buildings_dir = self.vanilla_dir / "Buildings"
        if not buildings_dir.is_dir():
            return []

        options: list[BuildingOption] = []

        # 1. 加入农舍 0~3 级选项
        houses_png = buildings_dir / "houses.png"
        if houses_png.is_file():
            has_house_mask = (buildings_dir / "houses_PaintMask.png").is_file()
            for item_name, (left, top, right, bottom) in FARMHOUSE_SLICES:
                w, h = right - left, bottom - top
                options.append(
                    BuildingOption(
                        item_name=item_name,
                        cp_target="Buildings/houses",
                        width=w,
                        height=h,
                        has_paint_mask=has_house_mask,
                        to_area=(left, top, w, h),
                    )
                )

        # 2. 加入其余所有原版单图建筑（跳过 PaintMask、houses 和 Error 占位图）
        for png_file in sorted(buildings_dir.glob("*.png")):
            stem = png_file.stem
            lower_stem = stem.lower()
            if lower_stem.endswith("_paintmask") or lower_stem in {"houses", "error"}:
                continue

            cp_target = f"Buildings/{stem}"
            item_name = self.building_texture_to_name.get(cp_target.lower(), stem)
            with Image.open(png_file) as img:
                w, h = img.size
            has_mask = (buildings_dir / f"{stem}_PaintMask.png").is_file()

            options.append(
                BuildingOption(
                    item_name=item_name,
                    cp_target=cp_target,
                    width=w,
                    height=h,
                    has_paint_mask=has_mask,
                )
            )

        # 按名称字母排序，方便在下拉框里查找
        options.sort(key=lambda item: item.item_name.lower())
        return options


# 直接运行这个文件时，执行一组自检用例，看看支持和跳过是否都判断准确
if __name__ == "__main__":
    lookup_tool = VanillaLookup("vanilla")

    test_targets = [
        "Buildings/Water Obelisk",
        "Buildings/Deluxe Barn",
        "Buildings/houses",
        "Portraits/Abigail",
        "Maps/spring_outdoorsTileSheet",
        "LooseSprites/Cursors",
        "TileSheets/furniture",
    ]

    print(f"已从 Data/Buildings.json 加载 {len(lookup_tool.building_texture_to_name)} 个原版建筑索引\n")
    print("=== 原版素材反查自检 ===")
    for target in test_targets:
        res = lookup_tool.lookup(target)
        if res.supported and res.assets:
            print(f"  [支持] {target}（共拆出 {len(res.assets)} 项）")
            for asset in res.assets:
                mask_text = "有涂装遮罩" if asset.has_paint_mask else "无涂装遮罩"
                crop_text = f" | 切图区域={asset.crop_box}" if asset.crop_box else ""
                print(
                    f"         -> Type={asset.at_type} | ItemName={asset.item_name} "
                    f"| 尺寸={asset.texture_width}x{asset.texture_height} | {mask_text}{crop_text}"
                )
        else:
            print(f"  [跳过] {target}\n         -> 原因：{res.skip_reason}")
