"""
模块 1.3：图片像素差分器（Image Diff）

这个文件只负责一件事：
把 Mod 里的图片和原版图片放在一起，逐个像素做比对，
判断这张图“到底有没有真正改过”。
如果一模一样（没改过），后面就会自动跳过，不白白导出。
"""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image


@dataclass
class DiffResult:
    """像素比对的结果单。"""

    changed: bool                   # 是否真的有修改（True=改过，False=和原版一模一样）
    mod_size: tuple[int, int]       # Mod 图片的 (宽, 高)
    vanilla_size: tuple[int, int]   # 原版图片的 (宽, 高)
    size_matched: bool              # 两张图尺寸是否完全一致
    diff_pixels: int                # 发生变化的像素点个数（尺寸不同时记为 -1）
    total_pixels: int               # 图片总像素点数（宽 × 高）
    diff_ratio: float               # 变化的像素占比（0.0 到 1.0）


ImageInput = Path | str | Image.Image


def open_rgba_image(image_source: ImageInput) -> Image.Image:
    """
    统一打开一张图片并转成 RGBA 副本。
    既支持传入硬盘路径（Path / str），也支持直接传入已经在内存里切好的 Pillow Image 对象。
    """
    if isinstance(image_source, Image.Image):
        return image_source.convert("RGBA")
    with Image.open(image_source) as img:
        return img.convert("RGBA")


def crop_image(image_source: ImageInput, crop_box: tuple[int, int, int, int]) -> Image.Image:
    """
    从一张大图中按 (左, 上, 右, 下) 像素坐标切出一块子图。
    如果原图尺寸不够覆盖整个裁切区域，会先检查并抛出清晰提示。
    """
    img = open_rgba_image(image_source)
    left, top, right, bottom = crop_box
    width, height = img.size
    if right > width or bottom > height:
        raise ValueError(
            f"图片尺寸为 {width}x{height}，不足以裁切目标区域 {crop_box}"
        )
    return img.crop(crop_box)


def apply_edit_image(
    base_image: ImageInput,
    source_image: ImageInput,
    from_box: tuple[int, int, int, int] | None = None,
    to_pos: tuple[int, int] = (0, 0),
    patch_mode: str = "Replace",
) -> Image.Image:
    """
    模拟 Content Patcher 的 Action="EditImage"：
    1. 打开原版底图 base_image（作为画布）；
    2. 从 source_image 里按 from_box 切出需要的小块（不写 from_box 则取整张图）；
    3. 按 patch_mode 把切块贴到画布的 to_pos 坐标处：
       - "Replace"：直接覆盖替换（包含透明区域也会擦掉原版像素）
       - "Overlay"：透明叠加（切块透明的地方会透出原版底图）
    """
    canvas = open_rgba_image(base_image)
    patch = crop_image(source_image, from_box) if from_box else open_rgba_image(source_image)

    to_x, to_y = to_pos
    patch_w, patch_h = patch.size
    canvas_w, canvas_h = canvas.size

    # 如果要贴的位置超出了底图边界，按 CP 规则自动扩大透明画布
    new_w = max(canvas_w, to_x + patch_w)
    new_h = max(canvas_h, to_y + patch_h)
    if new_w != canvas_w or new_h != canvas_h:
        expanded = Image.new("RGBA", (new_w, new_h), (0, 0, 0, 0))
        expanded.paste(canvas, (0, 0))
        canvas = expanded

    if patch_mode.lower() == "overlay":
        # Overlay：透明叠加，保留底图露出来的部分
        canvas.alpha_composite(patch, dest=(to_x, to_y))
    else:
        # Replace（默认）：整块覆盖替换
        canvas.paste(patch, (to_x, to_y))

    return canvas


def split_houses_composite(
    houses_image: ImageInput,
    vanilla_dir: Path | str = "vanilla",
) -> tuple[list[tuple[str, Image.Image]], Image.Image | None]:
    """
    自动拆分 272x432 的经典 houses.png 复合大图（3 级农舍 + 可选 2 状态温室）：
    1. 左半边 (0..160, 0..432) 自动切出 4 个 160x144 农舍：
       Farmhouse_0、Farmhouse_1、Farmhouse_2、Farmhouse_3；
    2. 检查右半边 (160..272, 0..320) 是否有非透明像素（破损 + 修好温室）：
       - 如果有，把这块 112x320 无缝替换到 1.6 原版 Greenhouse.png（240x320）的左半边，
         自动保留原版右半边的地面阴影，得到完美的 1.6 温室贴图；
       - 如果右半边全透明，返回 None（说明这张图只画了农舍）。
    """
    src = open_rgba_image(houses_image)
    w, h = src.size
    if w < 160 or h < 432:
        raise ValueError(f"图片尺寸为 {w}x{h}，标准复合农舍大图至少应为 272x432（或纯农舍 160x432）")

    # 1. 切出 4 个农舍等级（2 级和 3 级共用最下面一栋）
    farmhouse_slices: list[tuple[str, Image.Image]] = [
        ("Farmhouse_0", src.crop((0, 0, 160, 144))),
        ("Farmhouse_1", src.crop((0, 144, 160, 288))),
        ("Farmhouse_2", src.crop((0, 288, 160, 432))),
        ("Farmhouse_3", src.crop((0, 288, 160, 432))),
    ]

    # 2. 检查右半边有没有画温室（宽够 272 且区域 (160, 0, 272, 320) 内存在非透明像素）
    greenhouse_img: Image.Image | None = None
    if w >= 272:
        gh_part = src.crop((160, 0, 272, 320))
        if gh_part.getbbox() is not None:
            vanilla_gh = Path(vanilla_dir) / "Buildings" / "Greenhouse.png"
            if vanilla_gh.is_file():
                # 拿 1.6 原版 Greenhouse.png（240x320）做底板，保留右半边阴影，替换左半边两座温室
                canvas = open_rgba_image(vanilla_gh)
            else:
                canvas = Image.new("RGBA", (240, 320), (0, 0, 0, 0))
            canvas.paste(gh_part, (0, 0))
            greenhouse_img = canvas

    return farmhouse_slices, greenhouse_img


def load_rgba_array(image_source: ImageInput) -> tuple[np.ndarray, tuple[int, int]]:
    """
    把一张图片读成 RGBA 格式的 numpy 数组，并清理透明像素里的“隐藏杂色”。
    返回：(三维数字矩阵 [高, 宽, 4], (宽, 高))
    """
    rgba_img = open_rgba_image(image_source)
    size = rgba_img.size  # (宽, 高)
    # 转成 numpy 数组，每个像素是 4 个 0~255 的整数
    arr = np.array(rgba_img, dtype=np.uint8)

    # 新手避坑小技巧：
    # 有些画图软件保存的“全透明像素（Alpha=0）”，底层可能残留不同的 RGB 颜色值。
    # 肉眼完全看不出来，但直接对比会误判成“有修改”。
    # 这里把所有全透明像素统一清零成 [0, 0, 0, 0]，就能彻底避免误判。
    transparent_mask = arr[:, :, 3] == 0
    arr[transparent_mask] = 0

    return arr, size


def compare_with_vanilla(mod_image: ImageInput, vanilla_image: ImageInput) -> DiffResult:
    """
    对比 Mod 图片和原版图片，返回详细的像素差分结果。
    """
    mod_arr, mod_size = load_rgba_array(mod_image)
    vanilla_arr, vanilla_size = load_rgba_array(vanilla_image)

    total_pixels = vanilla_size[0] * vanilla_size[1]

    # 如果两张图连宽高都不一样，那肯定是被改过了
    if mod_size != vanilla_size:
        return DiffResult(
            changed=True,
            mod_size=mod_size,
            vanilla_size=vanilla_size,
            size_matched=False,
            diff_pixels=-1,
            total_pixels=total_pixels,
            diff_ratio=1.0,
        )

    # 逐像素比对：只要一个像素的 R、G、B、A 四个数字里有任意一个不同，就标记为 True
    pixel_changed_mask = np.any(mod_arr != vanilla_arr, axis=-1)
    diff_pixels = int(np.sum(pixel_changed_mask))
    diff_ratio = diff_pixels / total_pixels if total_pixels > 0 else 0.0

    return DiffResult(
        changed=diff_pixels > 0,
        mod_size=mod_size,
        vanilla_size=vanilla_size,
        size_matched=True,
        diff_pixels=diff_pixels,
        total_pixels=total_pixels,
        diff_ratio=diff_ratio,
    )


@dataclass
class CellDiffResult:
    """图集逐格像素差分结果（用于 TileSheets/Craftables 等固定网格图集）。"""

    sprite_index: int
    crop_box: tuple[int, int, int, int]
    mod_tile: Image.Image
    diff: DiffResult


def diff_tilesheet_cells(
    mod_image: ImageInput,
    vanilla_image: ImageInput,
    tile_width: int = 16,
    tile_height: int = 32,
    cols: int = 8,
    indices: list[int] | None = None,
) -> list[CellDiffResult]:
    """
    对 TileSheets/Craftables 等固定网格图集按格做像素差分，只返回真正发生像素变化的格子：
    - 一次读取整张图转 RGBA numpy 数组，高效比对全部格子；
    - 兼容 1.5 老版较矮的整张图：超出 mod_image 宽高的格子自动跳过，绝不越界报错；
    - 同样自动清理全透明像素中的隐藏 RGB 杂色，避免误判。
    """
    mod_rgba = open_rgba_image(mod_image)
    vanilla_rgba = open_rgba_image(vanilla_image)
    mod_w, mod_h = mod_rgba.size
    van_w, van_h = vanilla_rgba.size

    mod_arr = np.array(mod_rgba, dtype=np.uint8)
    mod_arr[mod_arr[:, :, 3] == 0] = 0

    van_arr = np.array(vanilla_rgba, dtype=np.uint8)
    van_arr[van_arr[:, :, 3] == 0] = 0

    if indices is None:
        max_rows = van_h // tile_height
        indices = list(range(max_rows * cols))

    total_pixels = tile_width * tile_height
    changed_cells: list[CellDiffResult] = []

    for sprite_index in indices:
        if sprite_index < 0:
            continue
        col = sprite_index % cols
        row = sprite_index // cols
        left = col * tile_width
        top = row * tile_height
        right = left + tile_width
        bottom = top + tile_height

        # 兼容 1.5 较矮图集或超范围索引：只要超出原版或 Mod 任一方边界就安全跳过
        if right > van_w or bottom > van_h or right > mod_w or bottom > mod_h:
            continue

        mod_slice = mod_arr[top:bottom, left:right]
        van_slice = van_arr[top:bottom, left:right]
        pixel_changed_mask = np.any(mod_slice != van_slice, axis=-1)
        diff_pixels = int(np.sum(pixel_changed_mask))
        if diff_pixels <= 0:
            continue

        crop_box = (left, top, right, bottom)
        diff_res = DiffResult(
            changed=True,
            mod_size=(tile_width, tile_height),
            vanilla_size=(tile_width, tile_height),
            size_matched=True,
            diff_pixels=diff_pixels,
            total_pixels=total_pixels,
            diff_ratio=diff_pixels / total_pixels if total_pixels > 0 else 0.0,
        )
        changed_cells.append(
            CellDiffResult(
                sprite_index=sprite_index,
                crop_box=crop_box,
                mod_tile=mod_rgba.crop(crop_box),
                diff=diff_res,
            )
        )

    return changed_cells


# 直接运行这个文件时，用原版图和你的 4 张水之方尖碑季节图做自检
if __name__ == "__main__":
    vanilla_obelisk = Path("vanilla/Buildings/Water Obelisk.png")
    sample_assets = Path("samples/[CP] Goroke's Water Obelisk/assets")

    print("=== 像素差分自检 ===")

    # 测试 1：原版图跟自己比，应该判定为“无修改”
    self_check = compare_with_vanilla(vanilla_obelisk, vanilla_obelisk)
    status = "有修改" if self_check.changed else "无修改"
    print(
        f"  [对照组] 原版 vs 原版 -> {status} "
        f"(变化像素 {self_check.diff_pixels}/{self_check.total_pixels}, "
        f"占比 {self_check.diff_ratio:.1%})"
    )

    # 测试 2：样本的 4 张季节图分别跟原版比，应该全部判定为“有修改”
    for season_png in sorted(sample_assets.glob("*.png")):
        res = compare_with_vanilla(season_png, vanilla_obelisk)
        status = "有修改" if res.changed else "无修改"
        size_note = "尺寸一致" if res.size_matched else f"尺寸不同 {res.mod_size} vs {res.vanilla_size}"
        print(
            f"  [样本图] {season_png.name} -> {status} "
            f"({size_note}, 变化像素 {res.diff_pixels}/{res.total_pixels}, "
            f"占比 {res.diff_ratio:.1%})"
        )
