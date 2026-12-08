const ZH = {
  title: "Octop Board 控制总台设置",
  subtitle: "配置 Octop 侧边栏入口、页面路径，以及数据库与调度器运行参数（优先级：环境变量 > 配置文件 > 默认值）。",
  openBoard: "打开控制总台",
  sidebarSection: "侧边栏入口",
  navEnabled: "在 Octop 侧边栏显示入口",
  navEnabledHelp: "关闭后，Octop 侧边栏会隐藏入口，但直接访问页面 URL 仍可用。",
  navLabelZh: "中文菜单名称",
  navLabelEn: "英文菜单名称",
  navGroup: "侧边栏分组",
  navIcon: "侧边栏图标",
  navPath: "控制总台页面路径",
  navPathHelp: "默认 /board，修改后需重启 Octop 生效。不可使用 /api、/ws、/chat、/admin 等系统保留前缀。",
  navPathRestartWarn: "路径已保存为 {{saved}}，当前进程仍挂载在 {{mounted}}，重启 Octop 后切换到新路径。",
  runtimeSection: "运行与存储参数",
  pollSeconds: "调度轮询间隔（OCTOP_BOARD_POLL_SECONDS，秒）",
  pollHelpHot: "保存后立即热更新调度器轮询频率（0.5 ~ 60 秒），无需重启。",
  pollHelpEnv: "当前已被环境变量 OCTOP_BOARD_POLL_SECONDS={{env}} 覆盖（优先级高于此处配置）。",
  dbPath: "SQLite 数据库路径（OCTOP_BOARD_DB）",
  dbPathPlaceholder: "留空使用默认路径：{{defaultPath}}",
  dbPathHelp: "留空默认存储在 {{defaultPath}}；修改后需重启 Octop 生效。",
  dbPathEnv: "当前已被环境变量 OCTOP_BOARD_DB={{env}} 覆盖（优先级高于此处配置）。",
  dbPathRestartWarn: "新数据库路径已保存，当前进程仍在使用 {{active}}，重启 Octop 后生效。",
  envOverrideTag: "环境变量覆盖",
  hotApplyTag: "即时生效",
  restartTag: "修改需重启",
  statusSection: "当前生效状态",
  effectiveMount: "当前挂载路径",
  effectiveDb: "当前生效数据库",
  effectivePoll: "当前轮询间隔",
  configFile: "配置文件路径",
  save: "保存设置",
  resetDefaults: "恢复默认",
  saved: "设置已保存并立即同步侧边栏与轮询参数",
  savedNeedRestart: "设置已保存（部分路径变更需重启 Octop 后生效）",
  loadFailed: "无法读取 Octop Board 设置，请确认插件已加载。",
  saveFailed: "保存失败，请检查输入参数。",
  groups: {
    top: "主导航顶栏（推荐）",
    control: "控制台（Control）",
    settings: "设置（Settings）",
    admin: "管理（Admin）",
  },
  icons: {
    kanban: "看板（Kanban）",
    "layout-grid": "网格（Grid）",
    blocks: "积木（Blocks）",
    activity: "监控脉搏（Activity）",
    gauge: "仪表盘（Gauge）",
    compass: "罗盘（Compass）",
    "clipboard-list": "任务清单（Clipboard）",
  },
};

const EN = {
  title: "Octop Board Settings",
  subtitle: "Configure Octop sidebar navigation, page path, SQLite DB path, and dispatcher polling (precedence: env > config file > default).",
  openBoard: "Open Board",
  sidebarSection: "Sidebar Entry",
  navEnabled: "Show in Octop sidebar",
  navEnabledHelp: "Hides the sidebar shortcut when disabled; the direct URL remains reachable.",
  navLabelZh: "Menu Label (Chinese)",
  navLabelEn: "Menu Label (English)",
  navGroup: "Sidebar Section",
  navIcon: "Sidebar Icon",
  navPath: "Board Page URL Path",
  navPathHelp: "Defaults to /board. Restart Octop after changing. Reserved prefixes (/api, /ws, /chat, /admin, etc.) are disallowed.",
  navPathRestartWarn: "Saved path is {{saved}}, while this server is mounted at {{mounted}}. Restart Octop to switch.",
  runtimeSection: "Runtime & Storage",
  pollSeconds: "Dispatcher Poll Interval (OCTOP_BOARD_POLL_SECONDS, sec)",
  pollHelpHot: "Applied live immediately on save (0.5 - 60s), no restart required.",
  pollHelpEnv: "Overridden by environment variable OCTOP_BOARD_POLL_SECONDS={{env}} (takes precedence).",
  dbPath: "SQLite Database Path (OCTOP_BOARD_DB)",
  dbPathPlaceholder: "Leave empty for default: {{defaultPath}}",
  dbPathHelp: "Defaults to {{defaultPath}}. Restart Octop after changing.",
  dbPathEnv: "Overridden by environment variable OCTOP_BOARD_DB={{env}} (takes precedence).",
  dbPathRestartWarn: "New DB path saved, while this process is still using {{active}}. Restart Octop to apply.",
  envOverrideTag: "Env override",
  hotApplyTag: "Hot reload",
  restartTag: "Restart required",
  statusSection: "Effective Runtime State",
  effectiveMount: "Mounted Path",
  effectiveDb: "Effective DB",
  effectivePoll: "Effective Poll",
  configFile: "Config File",
  save: "Save Settings",
  resetDefaults: "Reset Defaults",
  saved: "Settings saved; sidebar and poll interval updated immediately",
  savedNeedRestart: "Settings saved (restart Octop to apply path changes)",
  loadFailed: "Could not load Octop Board settings. Ensure the plugin is loaded.",
  saveFailed: "Failed to save settings. Please check your input.",
  groups: {
    top: "Primary Top Bar (Recommended)",
    control: "Control",
    settings: "Settings",
    admin: "Admin",
  },
  icons: {
    kanban: "Kanban",
    "layout-grid": "Layout Grid",
    blocks: "Blocks",
    activity: "Activity",
    gauge: "Gauge",
    compass: "Compass",
    "clipboard-list": "Clipboard List",
  },
};

export const css = `
.octop-board-settings {
  margin: 16px 0 24px;
}
.octop-board-settings-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}
.octop-board-settings-title {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}
.octop-board-settings-sub {
  margin: 4px 0 0;
  color: var(--fn-text-tertiary, rgba(0,0,0,0.55));
  font-size: 13px;
  line-height: 1.5;
}
.octop-board-settings-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 0 16px;
}
.octop-board-settings-section-title {
  margin: 18px 0 12px;
  font-size: 14px;
  font-weight: 600;
}
.octop-board-settings-label-row {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.octop-board-settings-meta {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 8px 16px;
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--fn-bg-subtle, rgba(127, 127, 127, 0.08));
  font-size: 12px;
  margin-bottom: 18px;
}
.octop-board-settings-meta-k {
  color: var(--fn-text-tertiary, rgba(0,0,0,0.55));
  margin-bottom: 2px;
}
.octop-board-settings-meta-v {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  word-break: break-all;
}
`;

function fmt(template, vars) {
  return String(template || "").replace(/\{\{(\w+)\}\}/g, (_, k) => String(vars?.[k] ?? ""));
}

export function createSettingsPanel(host) {
  const React = host.React;
  const { useEffect, useState, createElement: h } = React;
  const { Alert, Button, Divider, Form, Input, InputNumber, Select, Space, Spin, Switch, Tag } = host.ui;
  const msg = host.message;
  const dict = String(host.locale || "").toLowerCase().startsWith("zh") ? ZH : EN;

  function BoardSettingsPanel() {
    const [form] = Form.useForm();
    const [data, setData] = useState(null);
    const [loading, setLoading] = useState(true);
    const [saving, setSaving] = useState(false);
    const [error, setError] = useState("");

    const fetchSettings = async () => {
      const payload = await host.request();
      setData(payload);
      if (payload?.config) {
        form.setFieldsValue(payload.config);
      }
      return payload;
    };

    useEffect(() => {
      let alive = true;
      setLoading(true);
      setError("");
      fetchSettings()
        .catch((err) => {
          if (alive) setError(err instanceof Error ? err.message : dict.loadFailed);
        })
        .finally(() => {
          if (alive) setLoading(false);
        });
      return () => {
        alive = false;
      };
    }, []);

    const handleSave = async (values) => {
      setSaving(true);
      try {
        await host.request({
          method: "PUT",
          body: JSON.stringify(values),
        });
        const next = await fetchSettings();
        window.dispatchEvent(new Event("octop:extension-nav-updated"));
        const needRestart = Boolean(next?.restart_required?.nav_path || next?.restart_required?.db_path);
        msg.success(needRestart ? dict.savedNeedRestart : dict.saved);
      } catch (err) {
        msg.error(err instanceof Error ? err.message : dict.saveFailed);
      } finally {
        setSaving(false);
      }
    };

    const handleResetDefaults = () => {
      form.setFieldsValue({
        nav_enabled: true,
        nav_label_zh: "任务看板",
        nav_label_en: "Board",
        nav_path: "/board",
        nav_group: "top",
        nav_icon: "kanban",
        db_path: "",
        poll_seconds: 3.0,
      });
    };

    if (loading) {
      return h("div", { style: { padding: "24px 0", textAlign: "center" } }, h(Spin, null));
    }
    if (error || !data) {
      return h(Alert, { type: "error", showIcon: true, message: error || dict.loadFailed });
    }

    const eff = data.effective || {};
    const env = data.env_overrides || {};
    const restart = data.restart_required || {};
    const cfg = data.config || {};

    return h(
      "section",
      { className: "octop-board-settings" },
      h(
        "div",
        { className: "octop-board-settings-header" },
        h(
          "div",
          null,
          h("h4", { className: "octop-board-settings-title" }, dict.title),
          h("p", { className: "octop-board-settings-sub" }, dict.subtitle),
        ),
        h(
          Button,
          {
            onClick: () => window.open(eff.mounted_path || "/board", "_blank", "noopener,noreferrer"),
          },
          dict.openBoard,
        ),
      ),

      restart.nav_path
        ? h(Alert, {
            style: { marginBottom: 12 },
            type: "warning",
            showIcon: true,
            message: fmt(dict.navPathRestartWarn, {
              saved: cfg.nav_path,
              mounted: eff.mounted_path,
            }),
          })
        : null,

      restart.db_path
        ? h(Alert, {
            style: { marginBottom: 12 },
            type: "warning",
            showIcon: true,
            message: fmt(dict.dbPathRestartWarn, {
              active: eff.active_db_path,
            }),
          })
        : null,

      h(
        Form,
        {
          form,
          layout: "vertical",
          initialValues: cfg,
          onFinish: handleSave,
        },
        h("div", { className: "octop-board-settings-section-title" }, dict.sidebarSection),
        h(
          Form.Item,
          {
            name: "nav_enabled",
            label: dict.navEnabled,
            valuePropName: "checked",
            extra: dict.navEnabledHelp,
          },
          h(Switch, null),
        ),
        h(
          "div",
          { className: "octop-board-settings-grid" },
          h(
            Form.Item,
            {
              name: "nav_label_zh",
              label: dict.navLabelZh,
              rules: [{ required: true, max: 40 }],
            },
            h(Input, { maxLength: 40, placeholder: "任务看板" }),
          ),
          h(
            Form.Item,
            {
              name: "nav_label_en",
              label: dict.navLabelEn,
              rules: [{ required: true, max: 40 }],
            },
            h(Input, { maxLength: 40, placeholder: "Board" }),
          ),
        ),
        h(
          "div",
          { className: "octop-board-settings-grid" },
          h(
            Form.Item,
            {
              name: "nav_group",
              label: dict.navGroup,
              rules: [{ required: true }],
            },
            h(Select, {
              options: ["top", "control", "settings", "admin"].map((value) => ({
                value,
                label: dict.groups[value],
              })),
            }),
          ),
          h(
            Form.Item,
            {
              name: "nav_icon",
              label: dict.navIcon,
              rules: [{ required: true }],
            },
            h(Select, {
              options: [
                "kanban",
                "layout-grid",
                "blocks",
                "activity",
                "gauge",
                "compass",
                "clipboard-list",
              ].map((value) => ({
                value,
                label: dict.icons[value],
              })),
            }),
          ),
        ),
        h(
          Form.Item,
          {
            name: "nav_path",
            label: h(
              "span",
              { className: "octop-board-settings-label-row" },
              h("span", null, dict.navPath),
              h(Tag, { color: "default" }, dict.restartTag),
            ),
            extra: dict.navPathHelp,
            rules: [{ required: true }],
          },
          h(Input, { maxLength: 64, placeholder: "/board" }),
        ),

        h(Divider, { style: { margin: "16px 0" } }),
        h("div", { className: "octop-board-settings-section-title" }, dict.runtimeSection),

        h(
          Form.Item,
          {
            name: "poll_seconds",
            label: h(
              "span",
              { className: "octop-board-settings-label-row" },
              h("span", null, dict.pollSeconds),
              env.poll_seconds
                ? h(Tag, { color: "orange" }, `${dict.envOverrideTag}: ${env.poll_seconds}`)
                : h(Tag, { color: "green" }, dict.hotApplyTag),
            ),
            extra: env.poll_seconds
              ? fmt(dict.pollHelpEnv, { env: env.poll_seconds })
              : dict.pollHelpHot,
            rules: [{ required: true }],
          },
          h(InputNumber, { min: 0.5, max: 60, step: 0.5, style: { width: "100%", maxWidth: 220 } }),
        ),

        h(
          Form.Item,
          {
            name: "db_path",
            label: h(
              "span",
              { className: "octop-board-settings-label-row" },
              h("span", null, dict.dbPath),
              env.db_path
                ? h(Tag, { color: "orange" }, dict.envOverrideTag)
                : h(Tag, { color: "default" }, dict.restartTag),
            ),
            extra: env.db_path
              ? fmt(dict.dbPathEnv, { env: env.db_path })
              : fmt(dict.dbPathHelp, { defaultPath: eff.default_db_path || "~/.octop/board.db" }),
          },
          h(Input, {
            allowClear: true,
            maxLength: 512,
            placeholder: fmt(dict.dbPathPlaceholder, {
              defaultPath: eff.default_db_path || "~/.octop/board.db",
            }),
          }),
        ),

        h(
          "div",
          { className: "octop-board-settings-meta" },
          h(
            "div",
            null,
            h("div", { className: "octop-board-settings-meta-k" }, dict.effectiveMount),
            h("div", { className: "octop-board-settings-meta-v" }, eff.mounted_path || "/board"),
          ),
          h(
            "div",
            null,
            h("div", { className: "octop-board-settings-meta-k" }, dict.effectivePoll),
            h("div", { className: "octop-board-settings-meta-v" }, `${eff.active_poll_seconds ?? eff.poll_seconds ?? 3}s`),
          ),
          h(
            "div",
            null,
            h("div", { className: "octop-board-settings-meta-k" }, dict.effectiveDb),
            h("div", { className: "octop-board-settings-meta-v" }, eff.active_db_path || eff.db_path || ""),
          ),
          h(
            "div",
            null,
            h("div", { className: "octop-board-settings-meta-k" }, dict.configFile),
            h("div", { className: "octop-board-settings-meta-v" }, eff.config_path || ""),
          ),
        ),

        h(
          Space,
          null,
          h(Button, { type: "primary", htmlType: "submit", loading: saving }, dict.save),
          h(Button, { onClick: handleResetDefaults, disabled: saving }, dict.resetDefaults),
        ),
      ),
    );
  }

  return BoardSettingsPanel;
}
