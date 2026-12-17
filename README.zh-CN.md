# ScriptMate CLI

[English](README.en.md) | **简体中文** | [仓库首页](README.md)

ScriptMate 是一个面向短视频工作流的“文案驱动高质量素材匹配引擎”。

也可以在浏览器里使用：运行 `scriptmate web`，或双击 `start-web.bat` / `start-web.command`，见[网页版说明](docs/web.md)。

现在也可作为独立 **MCP 服务**安装，接入支持本地 stdio MCP 的 AI 客户端，无需特定 Agent 或 Skill。运行 `scriptmate setup-mcp` 完成配置、生成真实接入文件，再用 `scriptmate check-mcp` 检查连接。参见[安装与分享说明](docs/mcp.md)和[仓库首页](README.md)。

它不试图替代剪辑软件，而是先把“找对素材”这件事做好：把一段文案变成结构化的素材方案包，让后续在任意剪辑工具里更容易完成剪辑。

## 产品介绍

![ScriptMate 封面](docs/assets/intro/01-cover-scriptmate-intro.png)

![ScriptMate 对比](docs/assets/intro/02-comparison-scriptmate-intro.png)

![ScriptMate 功能](docs/assets/intro/03-features-scriptmate-intro.png)

![ScriptMate 结尾](docs/assets/intro/04-ending-scriptmate-intro.png)

## 它能做什么

- 将文案拆成语义段落
- 判断每段更适合什么视觉表达
- 根据段落上下文搜索真实素材
- 优先利用本地素材库索引匹配自有素材
- 保持国家、叙事对象、比较关系一致
- 每段尽量给出至少 3 条真实候选素材
- 给出语义、技术规格、本地匹配等可复核评分细项
- 默认不降级，除非用户显式允许
- 默认优先给素材链接，而不是先把下载拖慢

## 输出内容

一次运行通常会得到：

- `analysis.json`：文案分段、角色、视觉策略
- `manifest.json`：主选、备选、评分、来源和链接
- `summary.md`：人工可读的匹配报告
- `review.html`：可离线打开的静态审核页，展示缩略图、主选/备选、评分细项和来源链接
- `segments_overview.csv`：适合批量筛选的总表
- `segments/<id>/`：每段的详细元数据和素材记录

## 快速开始

不想用命令行时，双击 `start-web.bat`（Windows）或 `start-web.command`（macOS），在浏览器里完成设置、粘贴文案和审阅，见[网页版说明](docs/web.md)。已安装时也可以运行 `.venv/bin/scriptmate web`。

```bash
bash scripts/bootstrap.sh
source .venv/bin/activate
.venv/bin/scriptmate --help
.venv/bin/scriptmate init --config config.toml
.venv/bin/scriptmate doctor --config config.toml
.venv/bin/scriptmate match --file sample.txt -o ./output --aspect 9:16
```

为了避免系统 PATH 中旧版本命令干扰，推荐优先使用 `.venv/bin/scriptmate`，或者先激活虚拟环境再使用 `scriptmate`。

## 常用命令

```bash
.venv/bin/scriptmate init --config config.toml
.venv/bin/scriptmate doctor --config config.toml
.venv/bin/scriptmate config-show --config config.toml
.venv/bin/scriptmate analyze --file sample.txt -o ./analysis
.venv/bin/scriptmate match --file sample.txt -o ./output --aspect 9:16 --resolution 1080
.venv/bin/scriptmate match --file sample.txt -o ./output --aspect 9:16 --library-root ./materials --library-meta ./materials.csv
.venv/bin/scriptmate library-index --root ./materials --metadata ./materials.csv --output ./materials/index.json
.venv/bin/scriptmate search "economic growth" --top 5 --source all --aspect 16:9 --resolution 4K
.venv/bin/scriptmate web
.venv/bin/scriptmate eval --root scriptmate-web-output
```

## 本地素材库与审核页

本地素材库适合管理自有拍摄素材、已授权素材、常用 B-roll 和品牌素材。使用 `--library-root` 后，ScriptMate 会自动建立并复用 `.scriptmate-library-index.json` 索引，记录文件路径、标题、描述、标签、分类、宽高、时长、画幅、方向、可检索文本和 fingerprint。

如果需要提前诊断素材库，可以单独运行：

```bash
.venv/bin/scriptmate library-index --root ./materials --metadata ./materials.csv
```

metadata 支持 CSV 或 JSONL，按相对路径匹配素材。CSV 示例：

```csv
path,title,description,tags,category
city/shanghai.mp4,上海城市天际线,中国城市经济与现代化镜头,china|economy|city,city
```

匹配结果会在 `manifest.json`、`segments_overview.csv`、`summary.md` 和 `review.html` 中保留评分细项，例如 `semantic_score`、`technical_score`、`local_match_score`、`aspect_fit`、`score_method` 和 `score_notes`。`review.html` 是静态文件，可直接在浏览器中打开，用于快速复核每段文案的主选、备选、缩略图/视频预览、评分理由和来源链接。

## 配置重点

核心配置分为几类：

- `[planner_model]`：负责文案分段和搜索策略规划，默认 `deepseek-v4-flash`
- `[judge_model]`：负责候选语义评分，默认 `deepseek-v4-flash`
  - 视觉核验可用 `deepseek-flash`，明确设置 `supports_vision=true` 并启用 `[judge].vision`；未读取画面的候选不会标为可直接使用。
- `[prefilter_model]`：可选的文本预筛模型。TypeSafe JEV 只按标题、描述和标签排序，最终画面分由视觉模型给出；使用 [config.typesafe.example.toml](config.typesafe.example.toml)，参见[接入说明与限制](docs/open-media.md#typesafe-jev)。
- `[judge]`：可选评分行为；`vision = true` 会把缩略图发给支持视觉的 judge 模型，通常会消耗更多 token
  - `require_visual_evidence=true`：仅实际读取图片的候选可自动选为主选。安装 `ffmpeg` 后视频按预览片段抽帧核对，否则只看封面；完整片段保留人工复核。
  - `scoring = "auto" | "rubric" | "ssr" | "direct"`：默认“自动”用量表评分，评审先写结论、再给出 1–5 档的概率，只需要评分模型；配置了 `[embedding_model]`（推荐阿里云百炼 `text-embedding-v4`）时改用 SSR，用向量相似度换算分布，见[配置说明](docs/config.md)。
- `[sources]`：当前内置自动搜索源，例如 `pexels`、`pixabay`、`coverr`、`nasa`
- `[[sources.extra]]`：用于声明国内素材库、付费素材库或未来扩展源
- `[library]`：可配置本地素材库根目录和 metadata 文件；也可通过 `--library-root`、`--library-meta` 临时覆盖
- `[matching]`：控制候选数量、搜索深度、画幅、分辨率、评分阈值
- 找素材时必须通过 `--aspect` 指定素材比例，支持 `9:16`、`16:9`、`4:3`、`3:4`、`1:1`
- `[generation]`：控制生成型 fallback，但默认不自动开启

## 它的差异化在哪里

ScriptMate 更适合：

- 科普视频
- 医疗健康讲解
- 宏观经济与行业分析
- 需要真人口播搭配 B-roll 的讲解内容

它的匹配逻辑更强调：

- 上下文优先，而不是单词命中
- 叙事正确，而不是“看起来差不多”
- 国家、主体、比较关系一致
- 自有素材优先通过本地索引参与匹配
- 评分原因透明，便于人工判断是否可用
- 输出结果便于人工快速筛选和复核

## 文档入口

- [更新说明](CHANGELOG.md)
- [英文说明](README.md)
- [使用说明](docs/usage.md)
- [网页版说明](docs/web.md)
- [配置说明](docs/config.md)
- [部署说明](docs/deployment.md)
- [开放素材库与视觉评分](docs/open-media.md)

## V1 当前范围

已包含：

- 文案分段与视觉策略判断
- Pexels + Pixabay + Coverr + NASA Images 搜索
- 本地素材库索引、缓存与多维度匹配
- 静态 HTML 审核页
- 国内/付费素材库的配置声明能力
- AI 语义评分与评分细项输出
- 面向下游剪辑的素材方案包输出
- 一键安装脚本和交互式配置流程

暂不包含：

- 自动成片作为主目标
- AI 配音
- 自动字幕
- 以真人口播视频为主的工作流
- 复杂图形界面审核系统
