"""
模块 1.5（上）：中文转换报告生成器

这个文件只负责一件事：
把一次转换的结果（转了什么、跳过了什么、为什么跳过）整理成一份
人类一眼就能看懂的中文报告，既能打印在终端里，也能保存成 转换报告.txt。
"""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from src.cp_parser import SkippedEntry


@dataclass
class ConvertedRecord:
    """记录一条成功转换的素材信息。"""

    item_name: str       # 物品/建筑名称，例如 "Water Obelisk"
    at_type: str         # AT 类型，例如 "Building"
    seasons: list[str]   # 生效季节，如 ["Spring"]；空列表代表全季节
    source_file: str     # 原 Mod 里的图片文件名
    size_text: str       # 尺寸说明，例如 "48x128"
    diff_ratio: float    # 与原版相比修改的像素占比
    note: str = ""       # 额外提示（例如尺寸不一致、已启用忽略涂装遮罩等）


@dataclass
class ConversionReport:
    """整次 CP <-> AT 转换的完整账单。"""

    source_mod_dir: Path
    mod_name: str
    output_dir: Path | None = None
    converted: list[ConvertedRecord] = field(default_factory=list)
    skipped: list[SkippedEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    title: str = "CP 转 AT 自动转换报告"


def format_report_text(report: ConversionReport) -> str:
    """把 ConversionReport 排版成清晰易读的中文文本。"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = [
        "========================================",
        f"   {report.title}",
        "========================================",
        f"生成时间：{now_str}",
        f"源 Mod 名称：{report.mod_name}",
        f"源 Mod 路径：{report.source_mod_dir}",
        f"输出目录：{report.output_dir if report.output_dir else '（无有效可转换项，未生成输出目录）'}",
        f"结果统计：成功转换 {len(report.converted)} 项，跳过 {len(report.skipped)} 项"
        + (f"，防坑提醒 {len(report.warnings)} 项" if report.warnings else ""),
        "",
        "【一、已成功转换的内容】",
    ]

    if report.converted:
        for idx, item in enumerate(report.converted, start=1):
            season_text = "、".join(item.seasons) if item.seasons else "全季节"
            line = (
                f"  {idx}. [{item.at_type}] {item.item_name} "
                f"（季节：{season_text} | 尺寸：{item.size_text} | "
                f"修改像素：{item.diff_ratio:.1%} | 来源：{item.source_file}）"
            )
            if item.note:
                line += f"  ※ {item.note}"
            lines.append(line)
    else:
        lines.append("  （无）")

    if report.warnings:
        lines.append("")
        lines.append("【⚠ 特殊项防坑提醒】")
        for idx, warn in enumerate(report.warnings, start=1):
            lines.append(f"  {idx}. {warn}")

    lines.append("")
    lines.append("【二、已跳过的内容及原因】")

    if report.skipped:
        for idx, entry in enumerate(report.skipped, start=1):
            lines.append(f"  {idx}. {entry.description}")
            lines.append(f"     原因：{entry.reason}")
    else:
        lines.append("  （无，所有规则均已成功转换！）")

    lines.append("========================================")
    return "\n".join(lines)


def save_report(report: ConversionReport, file_path: Path) -> Path:
    """把中文报告保存为 UTF-8 编码的 txt 文件。"""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    text = format_report_text(report)
    file_path.write_text(text + "\n", encoding="utf-8")
    return file_path
