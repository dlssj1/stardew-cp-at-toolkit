"""
模块 F.1：星露谷 1.6 CP 新增独立家具包生成器

这个文件只负责一件事：
把从大图里切出来的一组家具小图，自动对齐到 16×16 像素网格，
打包成完全不覆盖原版家具的星露谷 1.6 [CP] 独立家具 Mod。
放进 Mods/ 后，原版家具目录和 Happy Home Designer (HHD) 会自动收录它们！
"""

from dataclasses import dataclass
import math
from pathlib import Path
import re
import shutil

from PIL import Image

from src.at_writer import resolve_unique_pack_dir, sanitize_filename, write_json_pretty
from src.auto_slicer import fit_slice_to_canvas
from src.cp_writer import make_cp_folder_name, make_cp_manifest_dict

# 界面上常用的星露谷 1.6 家具类型：(中文显示名, Data/Furniture 里的官方英文类型)
FURNITURE_TYPE_OPTIONS: list[tuple[str, str]] = [
    ("摆件/植物/柜子 (decor)", "decor"),
    ("桌子 (table)", "table"),
    ("椅子/凳子 (chair)", "chair"),
    ("壁挂/挂画 (painting)", "painting"),
    ("地毯/垫子 (rug)", "rug"),
    ("衣柜/梳妆台 (dresser)", "dresser"),
    ("书架 (bookcase)", "bookcase"),
    ("台灯/落地灯 (lamp)", "lamp"),
]


@dataclass
class CPFurnitureItem:
    """一件准备写入 Data/Furniture 的自定义独立家具。"""

    display_name: str              # 游戏里显示的名字，例如 "森系衣柜" 或 "Forest Item 1"
    furniture_type: str            # 官方类型：decor / table / chair / painting / rug / bookcase / dresser / lamp
    image: Image.Image             # 切出来的家具小图（任意像素尺寸，写出前会自动对齐到 16px 格子）
    price: int = 500               # 商店/目录价格
    placement_restriction: int = 2 # 2 表示室内外都能放；-1 表示按类型默认


def calc_tile_size(pixel_w: int, pixel_h: int) -> tuple[int, int]:
    """
    把像素宽高向上取整换算成星露谷的格子数（1 格 = 16 像素）。
    例如：44×48 -> (3, 3) 格（对应 48×48 画布）；12×19 -> (1, 2) 格（对应 16×32 画布）。
    """
    tiles_w = max(1, math.ceil(pixel_w / 16))
    tiles_h = max(1, math.ceil(pixel_h / 16))
    return tiles_w, tiles_h


def calc_bounding_box(tiles_w: int, tiles_h: int, furniture_type: str) -> tuple[int, int]:
    """
    根据家具类型自动计算合理的“地面碰撞占地格子”（Bounding Box）：
    - 壁挂/挂画（painting）和地毯（rug）：占地和图片本身一样大；
    - 桌子类（table）：如果高度 >= 2，底部通常占 (宽, 高-1) 或 (宽, 1)；
    - 柜子/摆件/椅子/灯（decor/bookcase/chair/lamp/dresser）：底部脚占 (宽, 1)，
      这样人物可以从家具上半部分后面走过，有自然的立体遮挡感！
    """
    ftype = furniture_type.lower()
    if ftype in {"painting", "rug"}:
        return (tiles_w, tiles_h)
    if ftype == "table":
        return (tiles_w, max(1, tiles_h - 1))
    return (tiles_w, 1)


def guess_furniture_type_label(pixel_w: int, pixel_h: int) -> str:
    """根据切块的像素宽高，粗略帮用户猜一个最顺手的默认家具类别。"""
    tw, th = calc_tile_size(pixel_w, pixel_h)
    if tw == 1 and th == 1:
        return "摆件/植物/柜子 (decor)"
    if tw == 1 and th == 2 and pixel_h <= 22:
        return "椅子/凳子 (chair)"
    if tw >= 2 and th >= 3:
        return "书架 (bookcase)"
    return "摆件/植物/柜子 (decor)"


def write_cp_furniture_pack(
    mod_name: str,
    items: list[CPFurnitureItem],
    output_root: Path | str = "output",
    author: str = "Player",
    version: str = "1.0.0",
    description: str = "",
) -> Path:
    """
    生成完整的星露谷 1.6 [CP] 新增独立家具包：
      [CP] Mod名/
      ├── manifest.json
      ├── content.json   （含 Load 加载各件贴图 + EditData 写入 Data/Furniture）
      └── assets/
          ├── item_1.png
          ├── item_2.png
          └── ...
    """
    output_base = Path(output_root)
    pack_dir = resolve_unique_pack_dir(output_base, make_cp_folder_name(mod_name))
    assets_dir = pack_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    # 第 1 步：写 manifest.json
    manifest_data = make_cp_manifest_dict(
        mod_name=mod_name,
        author=author,
        version=version,
        description=description or f"{mod_name} - Custom 1.6 Furniture Pack",
    )
    write_json_pretty(pack_dir / "manifest.json", manifest_data)

    # 第 2 步：把每件家具小图对齐到 16px 格子画布并保存，同时组装 Load 和 Data/Furniture 条目
    changes: list[dict] = []
    furniture_entries: dict[str, str] = {}

    # 给内部键名生成一个干净的英文前缀
    safe_prefix = re.sub(r"[^A-Za-z0-9_]", "", mod_name) or "Custom"

    for idx, item in enumerate(items, start=1):
        img = item.image.convert("RGBA")
        tw, th = calc_tile_size(img.size[0], img.size[1])
        canvas_w, canvas_h = tw * 16, th * 16

        # 底部踩地 + 水平居中贴进标准 16px 倍数画布，避免游戏里浮空或裁边
        aligned_img = fit_slice_to_canvas(img, canvas_w, canvas_h)

        asset_name = f"item_{idx}.png"
        aligned_img.save(assets_dir / asset_name, format="PNG")

        # 1.6 规范：先用 Load 注册自定义贴图路径 Mods/{{ModId}}/item_1
        texture_key = f"Mods/{{{{ModId}}}}/item_{idx}"
        changes.append(
            {
                "Action": "Load",
                "Target": texture_key,
                "FromFile": f"assets/{asset_name}",
            }
        )

        # 计算占地碰撞框，拼出严格符合 vanilla/Data/Furniture.json 的 10 段斜杠字符串
        bbox_w, bbox_h = calc_bounding_box(tw, th, item.furniture_type)
        entry_id = f"{{{{ModId}}}}_{safe_prefix}_{idx}"
        internal_name = f"{safe_prefix}_Furniture_{idx}"
        display_name = item.display_name.strip().replace("/", " ") or f"Furniture {idx}"

        # 字段顺序严格对照 vanilla/Data/Furniture.json：
        # 0:内部名 / 1:类型 / 2:图块尺寸(宽 高) / 3:占地尺寸(宽 高) / 4:旋转数(1)
        # / 5:价格 / 6:放置限制 / 7:显示名 / 8:图块编号(0) / 9:贴图路径 / 10:禁止随机商店售卖(false)
        furniture_entries[entry_id] = (
            f"{internal_name}/{item.furniture_type}/{tw} {th}/{bbox_w} {bbox_h}/"
            f"1/{item.price}/{item.placement_restriction}/{display_name}/0/{texture_key}"
        )

    # 第 3 步：追加一条 EditData 规则，把全部新家具一次性注册进游戏的 Data/Furniture
    changes.append(
        {
            "LogName": f"Add {len(furniture_entries)} custom furniture items",
            "Action": "EditData",
            "Target": "Data/Furniture",
            "Entries": furniture_entries,
        }
    )

    content_data = {
        "Format": "2.0.0",
        "Changes": changes,
    }
    write_json_pretty(pack_dir / "content.json", content_data)

    return pack_dir


# 直接运行这个文件时，拿你真实的 samples/병합용.png 做一次完整打包自检！
if __name__ == "__main__":
    import tempfile
    from src.auto_slicer import slice_by_connected_components

    sample_png = next(
        p for p in Path("samples").glob("*.png")
        if "houses" not in p.name and "Greenhouse" not in p.name
    )
    slices = slice_by_connected_components(sample_png, merge_gap=0, min_size=8)

    items = [
        CPFurnitureItem(
            display_name=f"森系家具 #{s.index}",
            furniture_type="decor",
            image=s.image,
        )
        for s in slices
    ]

    with tempfile.TemporaryDirectory() as tmp:
        out_dir = write_cp_furniture_pack(
            mod_name="Forest Furniture Set",
            items=items,
            output_root=tmp,
            author="Player",
        )
        print(f"测试源图：{sample_png.name}（共切出 {len(items)} 件家具）")
        print(f"已生成 1.6 CP 独立家具包：{out_dir}")
        print(f"assets/ 内图片数量：{len(list((out_dir / 'assets').glob('*.png')))}")
        print("\n=== content.json 末尾预览（Data/Furniture 条目）===")
        content_lines = (out_dir / "content.json").read_text(encoding="utf-8").splitlines()
        print("\n".join(content_lines[-26:]))
