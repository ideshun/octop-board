<div align="center">

<img src="./icon.png" width="84" height="84" alt="Octop Board Icon" />

# Octop Board

**[Octop](https://github.com/TencentCloud/Octop) 向けマルチエージェント統合コントロールパネル・セッション監視・非同期タスクボード・音声アナウンス拡張機能**

[![Release](https://img.shields.io/github/v/release/ideshun/octop-board?style=flat-square)](https://github.com/ideshun/octop-board/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg?style=flat-square)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Zero-Patch Extension](https://img.shields.io/badge/Octop-octop.extensions-000000?style=flat-square)](https://github.com/TencentCloud/Octop)

[English](./README.md) | [简体中文](./README.zh-CN.md) | 日本語

</div>

---

## 概要

**Octop Board** は、**Octop** 本体コードを一切変更せずに導入できるサーバー拡張機能およびエージェント用ツールセットです。非同期タスクボード、全エージェントのリアルタイムセッション監視、AI タスク分解・文章推敲、イベント駆動の音声アナウンスを単一の操作画面に統合します。

> **設計思想**：Hermes Agent のタスクキュー・自動トリアージ分解や、OpenClaw エコシステムのマルチエージェント運用ダッシュボードといった先進的な設計知見を参考にしつつ、Octop 標準の `octop.extensions`、JWT 認証、`AppRuntime`、`VoiceManager` にネイティブ適合させました。

---

## 主な機能

- **本体無改変のネイティブ統合**：Python エントリーポイント `octop.extensions` により `/board`・`/api/board/*`・`/ws/board` を自動マウントし、`nav_items(server, user)` によるサイドバー登録およびダッシュボード右ペイン埋め込み表示（`/ext/board`、[TencentCloud/Octop#3383](https://github.com/TencentCloud/Octop/pull/3383)）に対応。Octop の JWT 認証およびデザインシステム（ライト/ダーク・ブランドカラー・言語）をシームレスに継承し、専用 SQLite（`~/.octop/board.db`）と設定ファイル（`~/.octop/board.config.json`）で独立永続化します。
- **7 カラム非同期タスクボード＆AI トリアージ分解**：
  - 視認性の高い **2 段グリッド表示**（上段：`Triage / Todo / Ready / In Progress`、下段：`Review / Blocked / Done`、各列独立スクロール・単段切替・ドラッグ＆ドロップ対応）。
  - `Triage` カラムの大きな目標を AI が依存関係付きの子タスクへ自動分解。
  - タスク説明の **AI 推敲**、プロバイダー別モデル選択、Markdown プレビュー、レビュー時の読み取り専用保護＆指示付き再割り当てに対応。
  - 各カードは標準の Octop Dashboard スレッドに紐づき、実行履歴を完全投影して `/chat/{agentId}/{threadId}` からそのまま引き継ぎ可能です。
- **リアルタイム・セッション監視＆テレメトリ**：全エージェントの稼働状況、進行中および最近の会話一覧、トークン消費量、Cron 稼働状況を一元把握し、任意の会話からワンクリックでタスクカード化できます。
- **イベント駆動の音声アナウンス**：Octop サーバー側 TTS（`POST /api/voice/tts`）を優先利用し、未設定時や障害時はブラウザの Web Speech API へ自動フォールバック。エージェント別ボイス指定、P0/P1/P2 優先度制御、バースト統合ウィンドウ、静音時間帯に対応します。

---

## インストール

### 1. サーバー拡張のインストール（`/board` 有効化）

```bash
# GitHub Release からインストール（推奨）
uv pip install --python /path/to/octop/.venv/bin/python --no-deps \
  https://github.com/ideshun/octop-board/releases/download/v0.2.0/octop_board-0.2.0-py3-none-any.whl

# ローカルソースからの開発インストール
uv pip install --python /path/to/octop/.venv/bin/python --no-deps -e ./octop-board
```

Octop を再起動後、ログイン済みブラウザから **`http://<Octopホスト>:<ポート>/board`** を開きます。

### 2. エージェント用ツールプラグインのインストール（任意）

`board_list / board_show / board_create / board_comment / board_block / board_complete` の 6 ツールをエージェントに提供し、チャットや IM グループから自律的にボード操作できるようになります。

- **ダッシュボードから**：**管理 → プラグイン → URL からインストール** に [Releases](https://github.com/ideshun/octop-board/releases) の `octop-board-plugin-v0.2.0.zip` を指定します。
- **CLI から**：
  ```bash
  octop plugin install ./octop-board --force
  ```

---

## 設定と環境変数

**管理 → プラグイン → ボード → 設定** から GUI で設定できます（`~/.octop/board.config.json` に保存。優先順位：**環境変数 > 設定ファイル > デフォルト**）：

| 設定項目 / 環境変数 | 説明 | デフォルト | 反映 |
| --- | --- | --- | --- |
| サイドバー表示（`nav_enabled` / `nav_label_*` / `nav_group` / `nav_icon`） | サイドバー表示切替・多言語タイトル・グループ・アイコン設定 | 有効 / `ボード` / `top` | 即時反映 |
| ページパス（`nav_path`） | ボードの URL パス（`/api`・`/ws`・`/chat`・`/admin` 等の予約パス不可） | `/board` | 再起動が必要 |
| `OCTOP_BOARD_DB`（`db_path`） | SQLite データベースファイルの保存先 | `~/.octop/board.db` | 再起動が必要 |
| `OCTOP_BOARD_POLL_SECONDS`（`poll_seconds`） | バックグラウンドディスパッチャーのポーリング間隔（秒） | `3.0` | 即時ホットリロード |

---

## コミュニティ・お問い合わせ

QQ グループ：

- **Harness 交流**：`1032295728`
- **Octop 交流 & フィードバック**：`967323892`

---

## ライセンス

[MIT License](./LICENSE)
