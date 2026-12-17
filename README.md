# ScriptMate · 文案驱动的真实素材匹配

[![CI](https://github.com/zhangyiling108-code/scriptmate/actions/workflows/ci.yml/badge.svg)](https://github.com/zhangyiling108-code/scriptmate/actions/workflows/ci.yml)
[下载最新版](https://github.com/zhangyiling108-code/scriptmate/releases/latest) · [网页版说明](docs/web.md) · [MCP 安装与接入](docs/mcp.md) · [CLI 中文说明](README.zh-CN.md) · [English](README.en.md)

把短视频文案变成可审核的素材方案包：**文案分段 → 视觉策略 → 搜索真实图片/视频 → 评分与主选/备选 → 审阅、导出和来源链接**。适用于科普、行业分析、讲解视频的前期素材准备。

同一套引擎有三种用法，按习惯选一种即可：

| 用法 | 适合 | 入口 |
| --- | --- | --- |
| **网页版** | 不想敲命令，在浏览器里点选完成 | 双击 `start-web` 或运行 `scriptmate web` |
| **MCP 服务** | 在 Codex、Claude Code 等 AI 客户端里用对话调用 | `scriptmate setup-mcp` |
| **命令行** | 批量处理、脚本集成 | `scriptmate match` |

使用者提供自己的模型和素材源密钥；配置、缓存和结果都保存在自己的电脑上。

## 网页版（推荐）

### 安装并打开

**方式一：双击启动（无需命令行）**

1. 打开[最新发布页](https://github.com/zhangyiling108-code/scriptmate/releases/latest)，下载 **Source code (zip)** 并解压。
2. Windows 双击 `start-web.bat`；macOS 双击 `start-web.command`（首次如提示“无法验证开发者”，右键 → 打开）；Linux 在终端执行 `bash start-web.command`。
3. 首次会自动安装依赖（需要 [Python 3.9+](https://www.python.org/downloads/)，Windows 安装时勾选 “Add python.exe to PATH”），约一两分钟后浏览器自动打开。

**方式二：用 uv 安装**（同时包含网页版、MCP 和命令行）

先按 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/) 安装 uv，然后执行：

```bash
uv tool install --python 3.11 "copy-material-matcher[mcp] @ https://github.com/zhangyiling108-code/scriptmate/releases/download/v0.3.0/copy_material_matcher-0.3.0-py3-none-any.whl"
```

```bash
scriptmate web
```

若提示 `scriptmate` 不在 PATH，执行 `uv tool update-shell` 后重新打开终端。从 0.2.x 升级时，在安装命令里加 `--force`；已有配置不用改。

### 三步使用

1. **设置**：选模型服务商、粘贴 API Key、勾选素材源，每项都可以“测试连接”。已保存的 Key 只显示首尾几位。
2. **文案**：粘贴文案，选画面比例和每段候选数，开始匹配并查看进度。
3. **审阅**：看预览、评分分布和评审结论；可以改选主选、给素材打 1–5 分，导出最终选择表（CSV）、署名清单和离线审阅页。

“历史”页可回看以前的任务；“评分校准”页用你的打分检验模型评分准不准。默认只有本机能访问，开放到局域网时会自动启用访问令牌。[网页版完整说明](docs/web.md)

## 评分方式

在设置页选择，默认“自动”，不需要额外配置：

- **量表评分**（默认）：评审先写一句中文结论，再对照 5 档标准给出每档的概率。主选按“可直接使用概率”（评到 4–5 档的概率）把关；分布太分散的候选标为“建议人工复核”。只需要评分模型的 Key。
- **语义相似度评分 SSR**（高级，配置了向量模型时“自动”会改用它）：评审结论与参考句比较语义相似度，换算成 1–5 档的概率分布，校准更好。方法参考 Colgate-Palmolive 与 PyMC Labs 的论文 [arXiv:2510.08338](https://arxiv.org/abs/2510.08338)。向量模型推荐阿里云百炼 `text-embedding-v4`。
- **直接打分**（高级）：评审直接给 0–1 分，没有概率分布。

开启“让评分模型看图片”并安装 `ffmpeg` 后，视频会从预览片段均匀抽 4 帧交给评审，而不只看封面。在网页上给素材打分后，可以在“评分校准”页或用 `scriptmate eval` 对比 SSR 和直接打分哪个更接近你的判断。

## 在 AI 客户端里使用（MCP）

用上面的 uv 命令安装后：

```bash
scriptmate setup-mcp
```

```bash
scriptmate check-mcp
```

向导会让你选择完整匹配或仅搜索公开素材，隐藏输入 API Key，并生成 `config.toml`（本机私有配置）、`mcp-client.json`（通用客户端接入文件）、`mcp-codex.toml`，以及可直接复制的 Codex / Claude Code 添加命令。默认文件位于 `~/.config/scriptmate/`，接入文件不含密钥。看到 **“MCP 连接成功：发现 6 个工具”** 即表示服务正常；这一步不调用模型或素材源，也不消耗额度。

执行向导给出的添加命令，或把 `mcp-client.json` 里的 `command` 和 `args` 填进客户端的 MCP 设置，重新连接后就可以对 AI 客户端说：

> 使用 ScriptMate 为下面的文案匹配素材，比例 9:16，1080，每段 3 个候选。保留真实来源，不下载、不降级。开始后等待任务完成，再给我审核页路径和未匹配段落。

| 工具 | 作用 |
| --- | --- |
| `doctor` | 配置就绪、模型/素材源和核验范围；不显示密钥 |
| `analyze_script` | 分段和视觉/搜索策略 |
| `search_materials` | 单次真实素材搜索 |
| `match_script` | 启动完整匹配，返回任务 ID |
| `get_result` | 进度、摘要、分页候选和文件路径 |
| `cancel_match` | 取消任务并保留已有文件 |

[客户端接入、手动配置与排错](docs/mcp.md)

## 需要什么

| 想做的事 | 需要准备 |
| --- | --- |
| 仅搜索 NASA / Openverse / Wikimedia Commons 公开素材 | 网络即可，无需任何密钥 |
| 文案分段、完整素材匹配 | 自己的模型 API Key 和额度（如 DeepSeek、通义千问） |
| SSR 评分（可选，高级） | 再加一个向量模型的 Key（推荐阿里云百炼 `text-embedding-v4`）；默认的量表评分不需要 |
| 通用 B-roll 视频 | 可选 Pexels、Pixabay、Coverr 的免费素材源 Key |
| 看图核验 | 支持图片输入的评分模型，并在设置里开启 |
| 视频多帧核对 | 在开启看图的基础上安装 `ffmpeg` |

模型 API 费用与聊天客户端的订阅额度分别计算。公开素材库的题材范围有限；具体国家、主体、动作与比较关系仍需要人工审核。

## 得到什么

每次匹配生成一个素材方案包：`manifest.json`（主选、备选、评分、来源和链接）、`review.html`（可离线打开的审阅页）、`summary.md`、`segments_overview.csv`、`attributions.md`（署名清单）、`analysis.json` 和每段的 `segments/<id>/segment.json`。网页版另外保存你的改选和打分（`feedback.json`），并可导出最终选择表。

默认只给链接、不下载完整素材，所有降级默认关闭；没有达到质量门槛的主选会标为人工复核。完整视频动作、可剪辑片段和最终授权仍需人工确认。

## 更多文档

- [网页版说明](docs/web.md)
- [MCP 源码安装、手动配置、升级、卸载与排错](docs/mcp.md)
- [命令行使用](README.zh-CN.md)
- [模型与素材源配置](docs/config.md)
- [视觉核验范围](docs/open-media.md)
- [更新记录](CHANGELOG.md)
- [报告问题](https://github.com/zhangyiling108-code/scriptmate/issues)

开发验证使用 `python -m pip install '.[mcp,dev]'` 和 `python -m pytest tests -q`。命令行和网页版支持 Python 3.9+，MCP 需要 Python 3.10+。测试不消耗真实模型额度，真实账户与素材质量需要分别验证。
