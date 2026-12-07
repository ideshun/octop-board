# octop-kanban

结合 **Hermes 风格异步任务看板**、**OpenClaw Mission Control 多专家实时总控台** 与 **事件驱动语音播报** 的 Octop 零侵入扩展包。

## 核心能力

1. **零改动 Octop 主仓接入**：通过 Octop 官方 `octop.extensions` Python 入口点挂载 `/kanban` 前端页面、`/api/kanban/*` REST API 与 `/ws/kanban` 实时 WebSocket，同源自动复用 Octop 登录态与 JWT 鉴权。
2. **Hermes 风格异步任务看板**：
   - 独立 SQLite（WAL）持久化 `~/.octop/kanban.db`（支持 `OCTOP_KANBAN_DB` 覆盖）。
   - 7 列流转：`triage` / `todo` / `ready` / `in_progress` / `review` / `blocked` / `done`，支持多看板与 HTML5 拖拽。
   - 后台 Dispatcher 自动巡检 `ready` 列任务，按优先级、前置依赖与单专家 WIP 并发上限自动派发给对应专家；每张任务卡绑定独立会话 `thread_id`，可一键跳转 `/chat/{agentId}/{threadId}` 接管对话或处理工具审批。
   - 配套 Harness `kind: tool` 插件（`plugin.yaml` + `main.py`），提供 `kanban_list / kanban_show / kanban_create / kanban_comment / kanban_block / kanban_complete` 工具供专家自主读写看板。
3. **OpenClaw Mission Control 实时态势总控**：
   - 实时聚合在线专家状态矩阵（运行/忙碌/离线/报错）、活跃会话、任务列分布、今日与近 7 天 Token 用量、单任务卡 Token 成本、定时任务状态与实时活动流（Live Feed）。
4. **事件驱动语音播报**：
   - 双引擎自动降级：优先复用 Octop 服务端 `POST /api/voice/tts`（沿用管理员语音配置，支持分专家 `voice_id` 声线映射），未配置或失败时自动降级浏览器本地 Web Speech API。
   - 顶栏一键开关解锁浏览器自动播放限制；支持 P0（紧急告警/审批/失败插队）/ P1（完成/待验收）/ P2（常规动态）分级、防风暴时间窗合并与勿扰静音时段。

## 安装与使用

### 1. 安装服务端扩展（使 `/kanban` 生效）

在运行 Octop 的同一 Python 环境中安装本包（开发态建议 editable）：

```bash
uv pip install --python /path/to/octop/.venv/bin/python --no-deps -e ./plugins/octop-kanban
```

重启 Octop 服务后，访问同域地址即可使用：

- `http://127.0.0.1:18088/kanban`

### 2. （可选）安装专家工具插件

让专家在执行任务时也能自主调用 `kanban_*` 工具：

```bash
octop plugin install ./plugins/octop-kanban --force
```

然后在 Octop 「个性化 → 插件」中为需要的专家开启 `octop-kanban` 工具。

## 环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `OCTOP_KANBAN_DB` | 看板 SQLite 文件路径 | `~/.octop/kanban.db` |
| `OCTOP_KANBAN_POLL_SECONDS` | 后台自动派发器轮询间隔（秒） | `3.0` |

## 本地测试

```bash
pytest
```
