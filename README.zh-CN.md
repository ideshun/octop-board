<div align="center">

<img src="./icon.png" width="84" height="84" alt="Octop Board Icon" />

# Octop Board

**面向 [Octop](https://github.com/TencentCloud/Octop) 的多专家控制总台、实时会话监控、异步任务看板与语音播报扩展**

[![Release](https://img.shields.io/github/v/release/ideshun/octop-board?style=flat-square)](https://github.com/ideshun/octop-board/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Zero-Patch Extension](https://img.shields.io/badge/Octop-octop.extensions-000000?style=flat-square)](https://github.com/TencentCloud/Octop)

[English](./README.md) | 简体中文 | [日本語](./README.ja.md)

</div>

---

## 简介

**Octop Board** 是专为 **Octop** 打造的零侵入服务端扩展与配套专家工具集。无需修改 Octop 主仓库任何代码，即可为多专家工作空间补齐集中式任务编排、实时会话态势观测、AI 智能拆解与润色，以及事件驱动的语音播报能力。

> **设计理念**：项目参考并借鉴了开源 Agent 生态中的成熟多智能体协作实践（包括 Hermes Agent 的任务队列与 Triage 自动拆解机制，以及 OpenClaw 生态的多 Agent 舰队态势与会话总控台思路），并围绕 Octop 原生的 `octop.extensions` 架构、JWT 鉴权体系、`AppRuntime` 与 `VoiceManager` 进行了深度原生集成。

---

## 核心特性

### 1. 零侵入原生融合
- **标准扩展接入**：通过 Python `octop.extensions` 入口点自动挂载 `/board`、`/api/board/*` 与 `/ws/board`，无需修改或维护 Octop 主仓代码。
- **侧边栏集成与右侧容器内嵌**：提供 `nav_items(server, user)` 钩子与多语言标题（中文「看板」、英文「Board」、日文「ボード」等），点击侧边栏直接在 Dashboard 右侧容器无缝展示（`/ext/board`，配套通用机制见 [TencentCloud/Octop#3383](https://github.com/TencentCloud/Octop/pull/3383)；任意版本 Octop 均可直接访问 `/board` 使用）。
- **鉴权与视觉一致**：与 Octop 主站同源运行，自动复用登录态 JWT 与滑动续期，并对齐 Octop Design System v3 与 `PageShell` 排版，实时同步深浅色模式、品牌色板与界面语言。
- **独立持久化存储**：使用独立 WAL 模式 SQLite 数据库（`~/.octop/board.db`）和独立配置文件（`~/.octop/board.config.json`），不改动 Octop 控制面数据库表结构，升级零冲突。

### 2. 多入口异步任务看板与智能梳理（Triage）
- **两排总览布局（支持单排切换）**：默认上排 4 列（`待梳理`、`待办`、`就绪`、`执行中`）、下排 3 列（`待验收`、`已阻塞`、`已完成`），每列独立滚动条并支持 HTML5 拖拽流转。
- **7 阶段任务状态机**：
  - **待梳理（`Triage`）**：原始想法收集箱，支持一键或自动 **AI 智能拆解**，将宏观目标拆为 2–5 张带 `depends_on` 前置依赖链的「待办」子任务。
  - **待办（`Todo`）**：已明确但暂不自动执行的备选池，不消耗 Token。
  - **就绪（`Ready`）**：自动派工队列；后台调度器按优先级、前置依赖完成态与单专家 WIP 并发上限自动派发。
  - **执行中（`In Progress`）**：实时展示专家流式思考预览与当前工具调用状态。
  - **待验收（`Review`）**：人工验收与工具审批关卡——默认进入只读验收态（防误改，支持一键解锁编辑）、完整 Markdown 渲染、一键验收通过，或填写补充指令打回重派。
  - **已阻塞（`Blocked`）**：执行异常或专家主动上报卡点，触发紧急语音告警。
  - **已完成（`Done`）**：确认结单，并自动解锁依赖该卡片的下游任务。
- **三种任务创建入口**：
  1. 在 `/board` 界面直接新建（内置 **✨ AI 润色**、按供应商分组的模型下拉选择与 Markdown 实时预览）；
  2. 启用配套专家工具插件后，在任意聊天窗口、QQ/Slack/飞书等 IM 群聊或定时任务中通过自然语言让专家创建/拆解任务；
  3. 在「会话监控」中将任意专家的现有对话一键 **转为看板任务**。
- **完整专家会话衔接**：每张派发任务绑定一条标准 Octop Dashboard 会话线程（不抢占你当前 1:1 聊天指针），完整落库历史消息，点击「打开专家会话 ↗」即可在 `/chat/{agentId}/{threadId}` 查看全过程或直接接管对话。

### 3. 专家态势与实时会话监控
- **顶部实时态势条**：聚合在线/忙碌专家数、执行中/待验收/阻塞统计、实时活跃会话数、今日/近 7 天及单任务卡 Token 用量、定时任务数，并支持折叠专家栏腾出视野。
- **专家实时状态矩阵**：带鉴权专家头像、语义化运行态指示灯、活跃会话数与一键筛选。
- **独立「会话监控」视图**：集中查看全部专家进行中与最近的对话（来源通道、Token 消耗、活跃时间），支持直达会话或一键转任务。
- **可收起/关闭实时活动流**：右侧实时审计事件流，支持一键关闭、边缘把手快速展开及未读数字徽标。

### 4. 事件驱动语音播报
- **双引擎无缝降级**：优先复用 Octop 服务端已配置的 TTS（`POST /api/voice/tts`），未配置或请求失败时自动降级浏览器本地 Web Speech API（零额外成本）。
- **分专家声线映射**：支持按 `agent_id=voice_id` 配置不同专家音色，实现多专家分声线汇报。
- **优先级队列与防风暴机制**：
  - **P0（紧急插队 + 提示音）**：人工审批（HITL）、任务失败、阻塞告警；
  - **P1（顺序播报）**：任务完成、待验收、已派发、智能拆解完成；
  - **P2（按需开启）**：常规建卡与手工移动；
  - 支持可配置 **防风暴时间窗合并**、**勿扰静音时段** 及顶栏一键解锁浏览器自动播放限制。

---

## 安装指南

### 1. 安装服务端扩展（启用 `/board` 总控台）

将扩展包安装到运行 Octop 的同一 Python 虚拟环境中：

```bash
# 方式 A：直接安装 GitHub Release 发布的 Wheel 包（推荐）
uv pip install --python /path/to/octop/.venv/bin/python --no-deps \
  https://github.com/ideshun/octop-board/releases/download/v0.2.0/octop_board-0.2.0-py3-none-any.whl

# 方式 B：本地源码开发态安装
uv pip install --python /path/to/octop/.venv/bin/python --no-deps -e ./octop-board
```

重启 Octop 服务后，在已登录 Octop 的浏览器中直接访问 **`http://<Octop地址>:<端口>/board`**（本机默认 `http://127.0.0.1:18088/board`）。

### 2. 安装配套专家工具插件（可选）

安装后可向专家暴露 6 个工具（`board_list`、`board_show`、`board_create`、`board_comment`、`board_block`、`board_complete`），使专家能在普通对话、IM 群聊或任务执行过程中自主读写看板：

- **通过 Octop 网页后台**：进入 **系统管理 → 插件管理 → 安装**，粘贴 [Releases](https://github.com/ideshun/octop-board/releases) 中的插件包直链（`octop-board-plugin-v0.2.0.zip`）。
- **通过命令行**：
  ```bash
  octop plugin install ./octop-board --force
  ```

安装完成后，在 **个性化 → 插件** 中为需要的专家勾选启用 **Octop Board** 即可。

---

## 配置说明

安装配套插件后，可直接在 **系统管理 → 插件管理 → 看板 → 设置** 中可视化配置（持久化至 `~/.octop/board.config.json`），也支持通过环境变量覆盖（**优先级：环境变量 > 配置文件 > 默认值**）：

| 配置项 / 环境变量 | 说明 | 默认值 | 生效方式 |
| --- | --- | --- | --- |
| 侧边栏入口（`nav_enabled` / `nav_label_zh` / `nav_label_en` / `nav_group` / `nav_icon`） | 开关侧边栏入口、自定义中英文名称、分组（`top`/`control`/`settings`/`admin`）与图标 | 开启、「看板」/ `Board`、`top` | 即时生效 |
| 页面挂载路径（`nav_path`） | 自定义看板访问路径（禁止 `/api`、`/ws`、`/chat`、`/admin` 等系统保留前缀） | `/board` | 需重启 Octop |
| `OCTOP_BOARD_DB`（`db_path`） | 看板 SQLite 数据库文件路径 | `~/.octop/board.db` | 需重启 Octop |
| `OCTOP_BOARD_POLL_SECONDS`（`poll_seconds`） | 后台调度器轮询间隔（秒，`0.5`–`60`） | `3.0` | 即时热更新 |

---

## 本地开发与验证

```bash
# 代码检查与格式校验
ruff check .
ruff format --check .

# 运行单元测试（需在包含 Octop 的 Python 环境中执行）
pytest -v

# 校验前端模块语法
node --check src/octop_board/web/markdown.js
node --check src/octop_board/web/voice.js
node --check src/octop_board/web/app.js
node --check ui/dist/settings.js

# 构建发布产物（wheel / sdist / 纯净插件 ZIP）
python scripts/pack_plugin.py
```

---

## 交流与联系

QQ 群：

- **Harness 交流**：`1032295728`
- **Octop 交流 & 反馈**：`967323892`

---

## 开源协议

本项目基于 [MIT License](./LICENSE) 开源。
