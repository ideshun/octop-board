# octop-board

结合 **Hermes 风格异步任务看板**、**OpenClaw Mission Control 多专家会话状态监控** 与 **事件驱动语音播报** 的 Octop 零侵入扩展包。

## 核心能力

1. **零改动 Octop 主仓接入**：通过 Octop 官方 `octop.extensions` 入口点自动挂载 `/board`（兼容 `/kanban` 302 跳转）、`/api/board/*` 与 `/ws/board`，同源复用 Octop 登录态、JWT 鉴权与 Design System v3 主题/色板配置。
2. **多入口任务创建与异步派工（Hermes 风格）**：
   - 看板 UI 直接创建、HTML5 跨列拖拽（默认两排总览 + 列内独立滚动条，支持切换单排）；
   - 配套 Harness `kind: tool` 插件（`board_list / board_show / board_create / board_comment / board_block / board_complete`），支持在任意对话、IM 群聊或定时任务中让专家直接建卡/拆解子任务/回写进度；
   - 支持在「会话监控」中将任意专家的现有会话一键转为看板任务。
   - 后台 Dispatcher 按优先级、前置依赖与单专家 WIP 上限异步派工，每张卡绑定标准 Octop Dashboard 会话线程并投影完整消息历史，可直接打开 `/chat/{agentId}/{threadId}` 查看或接管。
3. **专家实时会话状态监控（OpenClaw Fleet & Sessions 风格）**：
   - 顶部可折叠态势条 + 专家头像状态矩阵（在线/忙碌/离线/报错 + 活跃会话数）；
   - 独立「会话监控」视图展示所有专家实时进行中与最近会话（来源通道、Token 消耗、活跃时间），支持直达会话与一键转任务；
   - 可展开/收起/关闭的右侧实时活动流（Live Feed），带未读角标与边缘展开把手。
4. **事件驱动语音播报**：
   - 双引擎自动降级：优先复用 Octop `POST /api/voice/tts`（支持分专家 `voice_id` 声线），未配置或失败时无缝降级浏览器本地 Web Speech API；
   - 顶栏一键开关解锁浏览器自动播放限制，支持 P0/P1/P2 分级、防风暴时间窗合并与勿扰时段。

## 安装与使用

### 1. 安装服务端扩展（使 `/board` 生效）

```bash
uv pip install --python /path/to/octop/.venv/bin/python --no-deps -e ./plugins/octop-board
```

重启 Octop 后访问：`http://127.0.0.1:18088/board`

### 2. （可选）安装专家工具插件

```bash
octop plugin install ./plugins/octop-board --force
```

在 Octop「个性化 → 插件」中为需要的专家开启 `octop-board` 工具，即可在对话或 IM 群聊里通过自然语言建卡与更新任务。

## 环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `OCTOP_BOARD_DB` | 看板 SQLite 文件路径 | `~/.octop/board.db`（自动兼容迁移旧 `kanban.db`） |
| `OCTOP_BOARD_POLL_SECONDS` | 后台自动派发器轮询间隔（秒） | `3.0` |
