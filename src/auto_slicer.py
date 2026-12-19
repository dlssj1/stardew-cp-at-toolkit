"""
模块 E.1：纯本地大图自动切块引擎（Auto Slicer）

不需要联网、不需要 AI 模型，只靠 Pillow + numpy 实现：
1. 自动找透明缝隙切块（连通区域检测 + 邻近碎片合并）；
2. 自定义“几行×几列”网格切块（专治建筑紧贴在一起的矩阵大图）；
3. 按切块宽高自动推荐最接近的原版建筑；
4. 导出时自动按“水平居中 + 底部踩地”对齐到原版建筑的标准画布尺寸。
"""

from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from src.image_diff import ImageInput, open_rgba_image
from src.vanilla_lookup import BuildingOption


@dataclass
class DetectedSlice:
    """从大图里切出来的一块独立素材。"""

    index: int                           # 序号（从 1 开始）
    box: tuple[int, int, int, int]       # 在原大图中的 (左, 上, 右, 下) 像素坐标
    image: Image.Image                   # 切出来的 RGBA 子图
    width: int                           # 子图宽度
    height: int                          # 子图高度
    suggested_label: str = ""            # 程序按尺寸自动推荐的目标建筑（可选）


def _dilate_mask(mask: np.ndarray, radius: int) -> np.ndarray:
    """
    对二维布尔掩码做简单的正方形“膨胀”（向外胖一圈 radius 像素）。
    作用：把距离 <= radius*2 的零散小像素（如飘出来的树叶、星星）和主建筑粘成一块，
    避免一栋建筑被切得支离破碎。
    """
    if radius <= 0:
        return mask

    h, w = mask.shape
    padded = np.pad(mask, pad_width=radius, mode="constant", constant_values=False)
    dilated = np.zeros_like(mask, dtype=bool)

    # 用 numpy 切片平移做逻辑或，速度很快，完全不需要装 scipy/opencv
    for dy in range(-radius, radius + 1):
        for dx in range(-radius, radius + 1):
            y0 = radius + dy
            x0 = radius + dx
            dilated |= padded[y0 : y0 + h, x0 : x0 + w]

    return dilated


def _find_component_boxes(mask: np.ndarray) -> list[tuple[int, int, int, int]]:
    """
    经典 BFS（广度优先搜索）算法：
    在二维布尔矩阵里找出所有互不相连的“像素岛屿”，返回每个岛屿的最小外接矩形 (左, 上, 右, 下)。
    """
    h, w = mask.shape
    visited = np.zeros((h, w), dtype=bool)
    boxes: list[tuple[int, int, int, int]] = []

    # 直接用 numpy 找出所有非透明坐标，跳过大片的透明背景
    ys, xs = np.nonzero(mask)
    for start_y, start_x in zip(ys.tolist(), xs.tolist()):
        if visited[start_y, start_x]:
            continue

        # 发现一个新岛屿，开始向四周蔓延标记
        queue: deque[tuple[int, int]] = deque([(start_y, start_x)])
        visited[start_y, start_x] = True
        min_x = max_x = start_x
        min_y = max_y = start_y

        while queue:
            cy, cx = queue.popleft()
            if cx < min_x:
                min_x = cx
            if cx > max_x:
                max_x = cx
            if cy < min_y:
                min_y = cy
            if cy > max_y:
                max_y = cy

            # 检查上下左右 4 个邻居（配合膨胀后已经足够连成完整块）
            if cy > 0 and mask[cy - 1, cx] and not visited[cy - 1, cx]:
                visited[cy - 1, cx] = True
                queue.append((cy - 1, cx))
            if cy + 1 < h and mask[cy + 1, cx] and not visited[cy + 1, cx]:
                visited[cy + 1, cx] = True
                queue.append((cy + 1, cx))
            if cx > 0 and mask[cy, cx - 1] and not visited[cy, cx - 1]:
                visited[cy, cx - 1] = True
                queue.append((cy, cx - 1))
            if cx + 1 < w and mask[cy, cx + 1] and not visited[cy, cx + 1]:
                visited[cy, cx + 1] = True
                queue.append((cy, cx + 1))

        boxes.append((min_x, min_y, max_x + 1, max_y + 1))

    return boxes


def _sort_boxes_reading_order(
    boxes: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int, int]]:
    """按人类的阅读习惯排序：大致从上到下，同一排内从左到右。"""
    # 把 top 坐标按 40 像素粗分组当成“同一排”，再按 left 从左到右排
    return sorted(boxes, key=lambda b: (b[1] // 40, b[0]))


def slice_by_connected_components(
    image_source: ImageInput,
    merge_gap: int = 2,
    min_size: int = 16,
) -> list[DetectedSlice]:
    """
    模式 1：自动找透明缝隙切块（适合带透明间隔的多建筑拼图）。
    - merge_gap：允许合并的像素间距半径（默认 2，约等于 4px 内的漂浮小装饰会归入主建筑）；
    - min_size：过滤掉宽或高都小于该像素的零星噪点。
    """
    img = open_rgba_image(image_source)
    arr = np.array(img, dtype=np.uint8)
    raw_mask = arr[:, :, 3] > 0  # 所有非透明像素为 True

    if not np.any(raw_mask):
        return []

    # 先轻微膨胀把建筑内部的零星像素粘在一起，找外接框后再切回原图精准紧贴边缘
    work_mask = _dilate_mask(raw_mask, radius=max(0, merge_gap))
    rough_boxes = _find_component_boxes(work_mask)

    refined_boxes: list[tuple[int, int, int, int]] = []
    for left, top, right, bottom in rough_boxes:
        sub_alpha = raw_mask[top:bottom, left:right]
        ys, xs = np.nonzero(sub_alpha)
        if len(xs) == 0:
            continue
        # 收紧到真实非透明像素的精确边界
        exact_box = (
            left + int(xs.min()),
            top + int(ys.min()),
            left + int(xs.max()) + 1,
            top + int(ys.max()) + 1,
        )
        bw = exact_box[2] - exact_box[0]
        bh = exact_box[3] - exact_box[1]
        if bw >= min_size or bh >= min_size:
            refined_boxes.append(exact_box)

    refined_boxes = _sort_boxes_reading_order(refined_boxes)

    slices: list[DetectedSlice] = []
    for idx, box in enumerate(refined_boxes, start=1):
        cropped = img.crop(box)
        slices.append(
            DetectedSlice(
                index=idx,
                box=box,
                image=cropped,
                width=cropped.size[0],
                height=cropped.size[1],
            )
        )
    return slices


def slice_by_grid(
    image_source: ImageInput,
    rows: int,
    cols: int,
    trim_transparent: bool = False,
) -> list[DetectedSlice]:
    """
    模式 2：按“rows 行 × cols 列”均分切块（适合建筑紧贴在一起排成整齐矩阵的大图）。
    会自动跳过完全透明的空格子。
    """
    if rows <= 0 or cols <= 0:
        raise ValueError("行数和列数必须大于 0")

    img = open_rgba_image(image_source)
    w, h = img.size
    cell_w = w // cols
    cell_h = h // rows
    if cell_w <= 0 or cell_h <= 0:
        raise ValueError(f"图片尺寸 {w}x{h} 太小，无法按 {rows}x{cols} 网格切分")

    slices: list[DetectedSlice] = []
    idx = 1
    for r in range(rows):
        for c in range(cols):
            left = c * cell_w
            top = r * cell_h
            right = left + cell_w
            bottom = top + cell_h
            cell = img.crop((left, top, right, bottom))

            bbox = cell.getbbox()
            if bbox is None:
                continue  # 全透明空格子，跳过

            if trim_transparent:
                cell = cell.crop(bbox)
                box = (left + bbox[0], top + bbox[1], left + bbox[2], top + bbox[3])
            else:
                box = (left, top, right, bottom)

            slices.append(
                DetectedSlice(
                    index=idx,
                    box=box,
                    image=cell,
                    width=cell.size[0],
                    height=cell.size[1],
                )
            )
            idx += 1

    return slices


def slice_craftables_sheet(
    image_source: ImageInput,
    min_non_transparent_pixels: int = 4,
) -> list[tuple[int, DetectedSlice]]:
    """
    标准 TileSheets/Craftables 工艺品整图（宽 128、每行 8 列、每格 16×32）自动认格切块：
    - 同时兼容 1.5 较矮整图和 1.6 的 128×1472 全图；
    - 自动跳过全透明空格及非透明像素数 < min_non_transparent_pixels（默认 ≤ 3 像素）的越界画笔杂点；
    - 返回 [(sprite_index, DetectedSlice), ...]，供界面直接按 sprite_index 对号入座原版工艺品！
    """
    rgba = open_rgba_image(image_source)
    w, h = rgba.size
    if w != 128 or h < 32:
        raise ValueError(
            f"标准 Craftables 整图宽度应为 128px、高度至少 32px（当前为 {w}×{h}）"
        )

    arr = np.array(rgba, dtype=np.uint8)
    alpha_mask = arr[:, :, 3] > 0
    rows = h // 32
    cols = 8

    results: list[tuple[int, DetectedSlice]] = []
    seq = 1
    for r in range(rows):
        top = r * 32
        bottom = top + 32
        for c in range(cols):
            left = c * 16
            right = left + 16
            non_transparent = int(np.sum(alpha_mask[top:bottom, left:right]))
            if non_transparent < min_non_transparent_pixels:
                continue

            sprite_index = r * cols + c
            tile = rgba.crop((left, top, right, bottom))
            results.append(
                (
                    sprite_index,
                    DetectedSlice(
                        index=seq,
                        box=(left, top, right, bottom),
                        image=tile,
                        width=16,
                        height=32,
                    ),
                )
            )
            seq += 1

    return results


def rank_buildings_by_size(
    slice_w: int,
    slice_h: int,
    all_buildings: list[BuildingOption],
) -> list[BuildingOption]:
    """
    根据切出来的子图尺寸 (slice_w, slice_h)，把最接近的原版建筑排在前面：
    - 尺寸完全一致排最前；
    - 略小于等于原版尺寸（因为切掉了透明留白）且宽高差小的排前面；
    - 其余按宽高绝对差从小到大排序。
    """
    def score(b: BuildingOption) -> tuple[int, int, int]:
        exact_penalty = 0 if (b.width == slice_w and b.height == slice_h) else 1
        # 如果切块宽和高都不超过原版（可能是裁掉了四周透明边距），给予优先权重
        fits_inside = 0 if (slice_w <= b.width and slice_h <= b.height) else 1
        diff = abs(b.width - slice_w) + abs(b.height - slice_h)
        return (exact_penalty, fits_inside, diff)

    return sorted(all_buildings, key=score)


def fit_slice_to_canvas(
    slice_img: Image.Image,
    target_w: int,
    target_h: int,
) -> Image.Image:
    """
    把切出来的小图贴进原版建筑的标准尺寸画布 (target_w, target_h) 中：
    - 如果尺寸已经刚好一致，直接返回；
    - 如果切块比标准画布小（比如切掉了顶部/左右透明留白），按星露谷建筑规律
      做“水平居中 + 底部对齐（踩在地面上）”，避免游戏里建筑浮空！
    - 如果切块比标准画布大，保持原图不强行裁坏。
    """
    rgba = slice_img.convert("RGBA")
    sw, sh = rgba.size
    if sw == target_w and sh == target_h:
        return rgba
    if sw > target_w or sh > target_h:
        return rgba

    canvas = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    offset_x = (target_w - sw) // 2
    offset_y = target_h - sh  # 底部踩地对齐
    canvas.paste(rgba, (offset_x, offset_y))
    return canvas


# 直接运行这个文件时，用一张临时拼图（把 3 种不同建筑拼在一起）做自动切块自检
if __name__ == "__main__":
    from src.vanilla_lookup import VanillaLookup

    lookup = VanillaLookup("vanilla")
    all_buildings = lookup.list_all_buildings()

    # 造一张 400x200 的测试拼图：放进水之方尖碑、磨坊、水井，中间留出透明缝隙
    board = Image.new("RGBA", (420, 200), (0, 0, 0, 0))
    obelisk = Image.open("samples/[CP] Goroke's Water Obelisk/assets/Water Obelisk_spring.png").convert("RGBA")
    well = Image.open("vanilla/Buildings/Well.png").convert("RGBA")
    silo = Image.open("vanilla/Buildings/Silo.png").convert("RGBA")

    board.paste(obelisk, (10, 20))
    board.paste(well, (100, 50))
    board.paste(silo, (220, 10))

    print("=== 测试 1：带透明缝隙的多建筑拼图（自动连通块切分）===")
    found = slice_by_connected_components(board, merge_gap=2)
    print(f"自动切出 {len(found)} 块独立建筑：")
    for s in found:
        top3 = [b.display_label for b in rank_buildings_by_size(s.width, s.height, all_buildings)[:3]]
        print(f"  块 #{s.index} | 位置={s.box} | 紧凑尺寸={s.width}x{s.height} | 推荐前3：{top3}")

    print("\n=== 测试 2：紧贴排版的 3x1 网格切分（以 samples/houses.png 左半边为例）===")
    left_houses = Image.open("samples/houses.png").convert("RGBA").crop((0, 0, 160, 432))
    grid_found = slice_by_grid(left_houses, rows=3, cols=1)
    print(f"网格切出 {len(grid_found)} 块：")
    for s in grid_found:
        top3 = [b.display_label for b in rank_buildings_by_size(s.width, s.height, all_buildings)[:3]]
        print(f"  块 #{s.index} | 位置={s.box} | 尺寸={s.width}x{s.height} | 推荐前3：{top3}")
