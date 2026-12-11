<p align="center">
  <img src="docs/images/ai-storage-cleaner-icon.png" alt="AI Storage Cleaner Icon" width="120" />
</p>

# ai-storage-cleaner

一个给 Codex / AI Agent 使用的只读存储分析 skill，用来快速看清 macOS / Windows 电脑和外接盘里到底是什么占空间。

当前版本：`v1.3.0`

## ai-storage-cleaner

`ai-storage-cleaner` 是一个 macOS / Windows 只读存储分析 skill。它会扫描本机、系统级 `/Library/` 目录和可见外接盘，找出最占空间的目录、已卸载软件的孤儿残留、长期未打开的闲置应用、单个大文件和重复文件，并把可处理项分成三类：

- 🟢 可自动清理：细粒度应用缓存、开发包管理缓存（uv / npm / pnpm store / Xcode / Cursor 旧版 Agent 缓存等）。
- 🟡 需要确认：已卸载软件残留、视频素材、项目归档、聊天附件、浏览器 Profile / 端侧模型、系统级残留目录。
- 🔴 谨慎处理：重复安装的应用、长期未用/大体积应用候选，只给定位和只读可复制的彻底卸载命令，不在网页内直接卸载。

核心安全原则：扫描阶段只读；网页里的清理动作默认只把白名单路径移到废纸篓/回收站，不直接删除，且硬编码保护系统目录与聚合根目录。清空废纸篓/回收站始终由用户自己完成。

## 一键安装

### 方式一：让 AI 来安装（推荐）

把这个仓库地址发给 Codex 或你正在使用的 AI 编程助手：

```text
https://github.com/onebtcdesign/ai-storage-cleaner
```

然后对它说：

```text
请帮我安装这个 Codex skill 到 ~/.codex/skills/ai-storage-cleaner，并确认安装后可以被调用。
```

AI 会帮你 clone 仓库、复制 `ai-storage-cleaner/` 目录到本机 skill 目录，并检查安装结果。安装完成后重启 Codex。

### 方式二：手动安装

在这个仓库根目录运行：

```bash
mkdir -p ~/.codex/skills && rm -rf ~/.codex/skills/ai-storage-cleaner && cp -R ai-storage-cleaner ~/.codex/skills/ai-storage-cleaner
```

重启 Codex 后，直接说：

```text
请调用 ai-storage-cleaner 帮我分析电脑存储
```

## 怎么使用

通常不需要手动运行脚本，直接在 Codex / AI 助手里发起请求即可：

```text
帮我看看电脑存储
磁盘满了，帮我分析一下哪些东西占空间
清理空间，先生成一份安全报告
```

AI 会按 skill 流程自动执行：

```bash
cd ~/.codex/skills/ai-storage-cleaner
python3 scripts/scan.py > /tmp/storage_scan.json              # 完整扫描（含外接盘、大文件与查重）
# 或快速扫描主盘（约 5~15 秒）：
# python3 scripts/scan.py --quick > /tmp/storage_scan.json
python3 scripts/analyze.py /tmp/storage_scan.json /tmp/storage_analysis.json
python3 scripts/server.py /tmp/storage_analysis.json
```

`server.py` 会启动一个只绑定 `127.0.0.1` 的本地网页报告服务。报告支持：

- 🟢 绿灯项：在访达/资源管理器打开、单条移废纸篓/回收站、**勾选批量移废纸篓/回收站**。
- 🟡 黄灯项：自动标注 `已卸载残留` / `外接盘` / `系统级`；用户级安全候选支持勾选或单条移废纸篓，App 托管数据与系统目录只提供定位打开。
- 🔴 红灯项：自动识别重复/并行安装的应用（通过 `Info.plist` 辨别真实版本）和长期未用应用候选，只定位不直接删。
- **应用程序**：展示每个应用的**最后打开时间 / 闲置标签**与**本体 + 关联数据真实总占用**，支持按「全部 / 长期未用 / 含大量关联数据」筛选，并提供只读 **「卸载命令」** 复制弹窗。
- **实时闭环**：顶部支持 **「刷新余量」**（显示相对初始空闲空间的 `+X.X GB` 增量）与 **「打开废纸篓」**，侧边栏实时累计已移入废纸篓的体量。
- 大文件和重复文件：只提供打开路径，方便用户人工判断，不参与自动删除。

## 报告截图

以下截图使用脱敏 demo 数据渲染，不包含真实用户路径或扫描结果。

### 概览

![存储报告概览](docs/images/report-overview.jpg)

### 存储分析

![存储报告存储分析](docs/images/report-storage-analysis.jpg)

### 大文件

![存储报告大文件](docs/images/report-big-files.jpg)

### 重复文件

![存储报告重复文件](docs/images/report-duplicates.jpg)

## 手动生成静态报告

如果只想留存一份不能清理的静态 HTML 文件：

```bash
python3 scripts/build_report.py /tmp/storage_analysis.json ~/Desktop/storage-report.html
open ~/Desktop/storage-report.html
```

静态报告没有清理按钮，因为 `file://` 页面不能安全访问本机文件系统。

生成出来的 `storage-report.html` 含有本机路径和扫描数据，只作为用户本地结果留存，不应放进 skill 源码或开源仓库。源码里保留的是 `assets/report_template.html` 通用模板。

## 版本说明

### v1.3.0

- **扫描能力升级（`scan.py`）**：
  - 新增 `--quick` 快速扫描模式与 `--no-external` 参数，并向 `stderr` 输出阶段进度，避免长时间无响应感。
  - 新增 macOS `/Library/Developer`、`/Library/Application Support`、`/Library/Caches` 系统级扫描，不再漏掉大型模拟器/套件系统残留。
  - 新增应用程序 `Info.plist` 元信息（`bundle_id` / `display_name`）、`mdls` 最后打开时间与关联数据聚合统计（计算「本体 + 数据」真实总占用）。
  - 新增**已卸载软件孤儿残留检测**（`orphans`）与环境安全检查（`xcode-select` / `CommandLineTools` / `nvm`）。
- **分析引擎修复与增强（`analyze.py`）**：
  - 彻底修复父子目录重复计算（排除 `~/Library`、`~/Library/Caches`、`~/.cache`、`~/Library/pnpm` 等聚合根目录并做嵌套去重）。
  - 修复外接盘体量撑爆概览页主盘进度条的问题，`tier_stats` 严格按系统盘口径统计。
  - 修复进程推断误判（如 iTerm2 / Gemini / Antigravity 不再误标为 Google Chrome）。
  - 自动识别重复/并行应用、长期未用应用，并为应用生成只读可复制的彻底卸载命令（卸载 Xcode 自动附带 `xcode-select` 切换提示）。
- **报告与安全服务体验升级（`server.py` + `report_template.html`）**：
  - 新增**勾选批量移废纸篓**与全选/取消全选控制条。
  - 新增 `GET /disk` **「刷新余量」**（带释放增量徽章）与 **「打开废纸篓」** 快捷入口，侧边栏实时累计本次移入废纸篓体量。
  - 应用程序页签新增闲置筛选、本体+数据拆分显示、以及只读 **「卸载命令」** 复制弹窗。
  - `server.py` 增加聚合/系统根目录纵深防护，杜绝误删核心根目录。
- **规则沉淀（`SKILL.md` & `references/macos.md`）**：补充 Xcode `CommandLineTools` 切换、`nvm` 默认版本核查、`Info.plist` 辨别双版本应用等实战防踩坑清单。

### v1.1.0

- 报告改为左侧导航 + 右侧工作台的全屏交互界面。
- 新增「应用程序」模块，展示应用体积排行，并只提供定位/访问操作。
- 大文件、重复文件和应用排行都支持服务模式下的「访问」按钮。
- 强化开源边界：生成报告含本机路径，已加入忽略规则，不应提交到仓库。

### v1.0.0

- 初始版本：只读扫描、分级分析、HTML 报告和安全移入废纸篓/回收站。

## 依赖

脚本只使用 Python 3 标准库，不需要 `pip install`。

- macOS：依赖系统自带的 `du`、`diskutil`、`find`、`mdls`、`osascript`。
- Windows：需要先安装 Python 3，清理动作使用系统回收站 API。
