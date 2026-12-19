[English Version](#english-version)

---

# Stardew CP-AT Toolkit (星露谷 1.6 CP / AT 双向美化工具箱)

> [!CAUTION]
> **中文免责声明：**
> 本工具仅供个人在本地进行 Mod 格式转换与自用整理，严禁将转换后的任何第三方 Mod 资源二次分发、重新打包上传或用于商业用途，严禁侵占原作者版权。使用前请尊重并遵守原 Mod 作者的许可协议。
> 
> **English Disclaimer:**
> **Personal Local Conversion Only — Do NOT Redistribute.** This toolkit is intended strictly for personal, local mod format conversion. Do NOT re-upload, redistribute, repackage, or claim ownership of any converted third-party mod assets. Always respect original mod authors' permissions and licenses.

---

## 快速导航 / Quick Navigation
- [中文文档](#中文文档)
  - [项目简介](#项目简介)
  - [核心功能列表](#核心功能列表)
  - [环境安装与快速开始](#环境安装与快速开始)
  - [启动方式](#启动方式)
  - [原版素材准备](#原版素材准备重要)
- [English Documentation](#english-version)
  - [Overview](#overview)
  - [Features](#features)
  - [Installation & Quick Start](#installation--quick-start)
  - [Usage](#usage)
  - [Required Local Game Assets](#required-local-game-assets-important)

---

# 中文文档

## 项目简介
`stardew-cp-at-toolkit` 是专为《星露谷物语》（Stardew Valley 1.6）玩家打造的桌面级美化 Mod 格式双向转换与制包工具。

本项目采用纯本地离线运行架构，对源 Mod 目录严格采取**只读**策略，绝不修改、覆盖或删除任何原文件，确保玩家的 Mod 资产绝对安全。

---

## 核心功能列表
工具箱内置 5 个桌面标签页与智能交互机制：

1. **CP 转 AT（Content Patcher → Alternative Textures）**
   - 拖入 `[CP]` 文件夹即可转换。
   - 支持单图建筑、季节变量（`{{season}}`）、农舍自动切分。
   - 支持工艺品、围栏、大门精准识别。
   - 内置基于原版贴图逐像素 Diff 的 `EditImage` 自动裁剪功能。
2. **AT 转 CP（Alternative Textures → Content Patcher）**
   - 拖入 `[AT]` 文件夹即可转换。
   - 兼容新版拆分图与旧版整图切分。
   - 支持挑选变体导出，或自动生成带 `Vanilla` 还原项的 GMCM 选项。
3. **PNG 一键制包（One-Click PNG to AT / CP）**
   - 拖入单张 `.png` 贴图。
   - 按文件名与像素尺寸自动匹配原版建筑，一键生成规范的 AT 或 CP 模组包。
4. **大图自动切块（建筑 / 家具 / 工艺品）**
   - 载入多元素 PNG 拼图大图。
   - 支持连通域自动找缝隙、`houses.png` 标准切分、自定义网格切分三种模式。
   - 提供缩略图预览与推荐目标，批量导出 AT、CP 或独立家具包。
5. **杂项 PNG 一键转 CP（Misc PNG to CP）**
   - 支持作物/种子、农田生长作物、鱼类、工匠产品、武器等安全局部替换（`EditImage` + 精确 `ToArea`）。
   - 支持动物/宠物/马、世界地图、UI、户外地砖等整图替换与冲突风险提示。
   - 支持非标拼图自动切块与多图 GMCM 配置菜单。

### 附加特性
- **智能拖放（Smart Drag & Drop）**：基于 `tkinterdnd2`，直接将文件夹或 PNG 拖入窗口即可自动识别并切换至对应标签页。
- **安全只读机制（Read-Only & Non-Destructive）**：所有转换结果统一输出到独立的 `output/` 目录，绝不篡改原始输入文件，不删除已有输出目录。

---

## 环境安装与快速开始

本工具要求运行在 **Windows** 系统上，并已安装 **Python 3.10+**（安装 Python 时请勾选 **Add Python to PATH**）。

### 方式一：新手一键安装（推荐）
1. 双击项目根目录下的 `首次运行_一键安装依赖.bat`：脚本会自动创建 `.venv` 虚拟环境并安装全部运行依赖（仅首次运行需要）。
2. 安装完成后，以后直接双击 `启动工具.bat` 即可启动桌面工具箱！

### 方式二：终端手动安装
在终端（Terminal）中进入项目根目录，依次执行以下命令创建虚拟环境并安装依赖：

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

> **说明**：核心运行依赖仅包括 `Pillow`、`numpy`、`json5`、`tkinterdnd2`，整个工具箱完全本地离线运行，无需联网或任何 API 密钥。

---

## 启动方式

- **图形界面（无黑框，推荐）**：
  双击运行根目录下的 `启动工具.bat`（优先使用 `.venv\Scripts\pythonw.exe`，若未创建 `.venv` 则自动回退调用系统 `pythonw`）。
- **图形界面（调试排错模式）**：
  双击运行 `调试启动_排错用.bat`（优先使用 `.venv\Scripts\python.exe`，未创建 `.venv` 时回退调用系统 `python`），异常信息可在终端或 `crash.log` 中查看。
- **命令行模式**：
  在激活虚拟环境后，执行 `python -m src.cli --help`。

---

## 原版素材准备（重要）

> [!IMPORTANT]
> 本开源仓库**仅包含源代码**，不含任何《星露谷物语》原版游戏贴图/数据（`vanilla/`）以及第三方 Mod 样本（`samples/`）。

为了使贴图比对、Diff 裁剪与自动化制包功能正常运行，请按以下步骤准备本地游戏素材：
1. 确保您拥有合法正版《星露谷物语》1.6 游戏。
2. 使用 `StardewXnbHack` 等官方推荐的解包工具提取游戏 `Content/` 资源。
3. 在项目根目录下新建名为 `vanilla/` 的文件夹，并将解包得到的对应子目录放入其中：
   - `Animals/`
   - `Buildings/`
   - `Characters/`
   - `Data/`
   - `LooseSprites/`
   - `Maps/`
   - `Strings/`
   - `TileSheets/`

---
---

<div id="english-version"></div>

# English Documentation

## Overview
`stardew-cp-at-toolkit` is a desktop-grade mod format bi-directional conversion and packaging toolkit designed specifically for *Stardew Valley 1.6* players and modders.

The project runs completely offline and locally. It treats source mod directories with a strict **read-only** policy, ensuring that original files are never modified, overwritten, or deleted, keeping your mod assets completely safe.

---

## Features
The toolkit features 5 dedicated desktop tabs and smart interactive mechanisms:

1. **CP to AT (Content Patcher → Alternative Textures)**
   - Drag and drop any `[CP]` folder to convert.
   - Supports single-image buildings, seasonal variables (`{{season}}`), and automatic farmhouse slicing.
   - Intelligent recognition for craftables (BigCraftables), fences, and gates.
   - Built-in `EditImage` auto-cropping based on pixel-by-pixel diffing against vanilla textures.
2. **AT to CP (Alternative Textures → Content Patcher)**
   - Drag and drop any `[AT]` folder to convert.
   - Compatible with new split textures and legacy single-image layouts.
   - Supports selective variant exporting or auto-generation of GMCM options featuring a `Vanilla` fallback item.
3. **One-Click PNG to AT / CP**
   - Drop a standalone `.png` texture file.
   - Automatically matches vanilla buildings by filename and pixel dimensions, instantly generating a compliant AT or CP mod package.
4. **Auto-Slicing Sprite Sheets (Buildings / Furniture / Craftables)**
   - Load multi-element PNG sprite sheets.
   - Supports three modes: connected component gap detection, `houses.png` standard slicing, and custom grid slicing.
   - Provides thumbnail previews, target recommendations, and batch exporting for AT, CP, or standalone furniture packs.
5. **Misc PNG to CP (One-Click Local & Full Replacement)**
   - Supports safe local replacements (`EditImage` + precise `ToArea`) for crops/seeds, growing farm crops, fish, artisan goods, weapons, etc.
   - Supports full replacements and conflict risk warnings for animals/pets/horses, world maps, UI, outdoor tilesets, etc.
   - Supports non-standard sprite sheet auto-slicing and multi-image GMCM configuration menus.

### Additional Highlights
- **Smart Drag & Drop**: Powered by `tkinterdnd2`, simply drag folders or PNG files directly into the window to auto-detect and switch to the corresponding tab.
- **Read-Only & Non-Destructive**: All conversion outputs are saved exclusively to an isolated `output/` directory. Original inputs are never tampered with, and pre-existing output directories are never deleted.

---

## Installation & Quick Start

This toolkit requires **Windows** and **Python 3.10+** (make sure **Add Python to PATH** is checked when installing Python).

### Option 1: One-Click Setup (Recommended for Beginners)
1. Double-click `首次运行_一键安装依赖.bat` in the project root folder — it automatically creates a `.venv` virtual environment and installs all required dependencies (first-time setup only).
2. Once finished, simply double-click `启动工具.bat` anytime to launch the desktop toolkit.

### Option 2: Manual Terminal Setup
Open your terminal in the project root directory and run the following commands to create a virtual environment and install dependencies:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

> **Note**: Core dependencies are `Pillow`, `numpy`, `json5`, and `tkinterdnd2`. The entire toolkit runs 100% locally and offline — no internet connection or API keys are required.

---

## Usage

- **GUI Mode (No Console Window, Recommended)**:
  Double-click `启动工具.bat` (uses `.venv\Scripts\pythonw.exe` first, automatically falling back to system `pythonw` if `.venv` is not present).
- **GUI Mode (Debug / Troubleshooting Mode)**:
  Double-click `调试启动_排错用.bat` (uses `.venv\Scripts\python.exe` first, falling back to system `python` if `.venv` is not present), allowing error logs to be viewed in the terminal or `crash.log`.
- **CLI Mode**:
  After activating your virtual environment, run `python -m src.cli --help`.

---

## Required Local Game Assets (IMPORTANT)

> [!IMPORTANT]
> This open-source repository **contains source code only**. It does not include any *Stardew Valley* vanilla game textures/data (`vanilla/`) or third-party mod samples (`samples/`).

To ensure texture comparison, diff cropping, and automated packaging functions work properly, please prepare your local game assets as follows:
1. Ensure you own a legally purchased copy of *Stardew Valley 1.6*.
2. Extract the game's `Content/` resources using community-recommended unpacking tools such as `StardewXnbHack`.
3. Create a new folder named `vanilla/` in the project root directory, and place the unpacked subdirectories inside it:
   - `Animals/`
   - `Buildings/`
   - `Characters/`
   - `Data/`
   - `LooseSprites/`
   - `Maps/`
   - `Strings/`
   - `TileSheets/`

---

## License
This project is licensed under the [MIT License](LICENSE).