# 声笺 · Folio

一款面向 macOS 的**暖纸编辑阅读风 · 本地音视频知识采集与转录桌面工作台**。

## 核心特性

1. **原生 macOS 桌面窗口 + 菜单栏托盘（`声笺.app`）**
   - 融合透明标题栏 + 定制暖白纸笺 Retina 图标，支持从桌面、`/Applications`、启动台和 Spotlight 直接打开；
   - 单实例防双开、关闭窗口静默退回顶部菜单栏托盘、支持「登录时自动启动」；
   - 退出或重启时 2 秒内干净清理后台进程。
2. **暖纸白三栏编辑阅读台（见 [DESIGN.md](./DESIGN.md)）**
   - 左栏合集书架 + 中栏清爽条目流（`↑/↓` 切课、安全右键菜单、多选批处理）+ 右栏常驻精读画布（`⌘\` 专注阅读、`精读 / 带时间 / 对比 / 纯文本 / SRT` 切换、原位变形「复制全文」）；
   - 全局 **`⌘K` 万能面板**：毫秒级全文检索、粘贴 B 站 UP 主 UID / 收藏夹 / 合集 / YouTube / 小宇宙链接一键自动采集；全窗口拖拽导入本地音视频。
3. **单一 Python 异步运行时（零 Node.js / Playwright 依赖）**
   - `FastAPI + Uvicorn + asyncio + SQLite (WAL + FTS5)`；
   - 纯 Python 通义听悟直连（`httpx` + 原生 Chrome CDP 抓 Cookie）+ `yt-dlp` Python SDK + 本地 `ffmpeg` 音频提取 + 可选本地 `mlx-whisper` 离线适配器；
   - 敏感凭据（听悟授权、B 站 Cookie、LLM API Key）优先加密存入 **macOS Keychain**；静态服务严格隔离仅挂载 `web/`，拦截跨站 Origin 请求。
4. **文本质量闭环（双版本不毁原文）**
   - **点击时间戳回听原声**：阅读画布悬停段落点击 `▶ 时间戳`，弹出底部暖纸迷你播放器（Range 定位、±5s 微调、倍速）；
   - **原地编辑**：双击或点击段落「编辑」直接修改（`⌘↵` 保存），同步更新 `output/` Markdown 与 FTS5 搜索索引；
   - **受控 LLM 无损精校**：支持 DeepSeek / Gemini / Qwen 等任意 OpenAI 兼容接口，按块精校 + 字数防缩水护栏 + 红绿 Diff 对比视图 + 一键还原原文。

## 目录布局（缓存与资产物理分离）

- `/Applications/声笺.app`：正式安装的 macOS 应用（桌面同步有快捷方式）
- `output/`：干净整齐的 Markdown 知识库（带 YAML Frontmatter，可直接对接 Obsidian / iCloud / AI）
- `runtime/`：SQLite 数据库（`btq.db`）、结构化文稿 IR（`transcripts_ir/`）、本地音频缓存（`audio_cache/`）与运行日志（`server.log`）
- `web/`：前端静态资源（仅此目录对外提供 HTTP 静态访问）

## 快速开始

```bash
# 1. 创建虚拟环境并安装依赖（需 Python 3.10+ 与 ffmpeg）
python3 -m venv .venv
./.venv/bin/pip install -e .

# 2. 编译并安装原生 macOS 应用到 /Applications/声笺.app
./macos/build_app.sh

# 运行自动化测试
./.venv/bin/python -m pytest -v

# 命令行方式直接启动后端（默认端口 8790）
./.venv/bin/python -m btq_v2 8790
```

## 下一阶段规划（阶段三）

- 单篇 / 合集级 AI 结构化笔记提炼（与原文、精校版并列切换）
- 内置本地 MCP Server，让外部 AI 助手直接检索并引用「声笺」中的全部课程文稿
