---
name: ai-storage-cleaner
description: >
  macOS / Windows 只读存储分析助手（自动识别系统）。扫描整机磁盘与系统级残留占用，
  检测已卸载软件孤儿残留、应用最后打开时间与关联数据总占用，把每一项分成
  🟢可自动清理 / 🟡需人工判断 / 🔴谨慎清理 三级并给出可执行处置方案，生成简洁好看的
  交互式 HTML 报告，并可起本地服务在网页上勾选批量安全清理（默认只移废纸篓/回收站，
  不直接删）。扫描全程只读。务必在以下场景使用：用户说"存储分析""磁盘满了""C盘/硬盘满了"
  "空间不够""清理空间""清理磁盘""占空间""哪些东西占地方""帮我看看存储""看一下电脑存储/空间"
  "存储空间""电脑空间不够""内存满了/不够/不足""看下内存/存储"（中文口语里"内存"常指存储空间）
  "storage analysis""disk cleanup""清缓存""磁盘清理"；或用户抱怨电脑没空间、想知道什么东西
  吃硬盘、想要清理建议时。注意：若用户明确指运行内存/RAM（如"哪个进程吃内存""内存占用高"
  想看活动监视器），那是 RAM 不是存储，不属于本 skill。
---

# AI Storage Cleaner

对 macOS / Windows 做一次只读存储分析，产出以电脑名称命名的交互式 HTML 报告。流程：扫描本机/系统级目录/外接盘 → 自动分析分级（含孤儿残留与应用闲置度）→ 生成网页 → 勾选批量安全清理。

当前版本：`v1.3.0`

## 铁律

- **扫描全程只读。** 扫描/分析阶段只能跑统计、列目录、读元信息（df、du、diskutil、mdls、stat、ls）。绝对禁止 rm、mv、rmdir、清空回收站、改权限等任何写操作。
- **安全清理模式默认开启。** 网页按钮只能把白名单路径移到废纸篓/回收站，不能直接删除；清空废纸篓/回收站必须由用户自己完成。系统级 `/Library/*` 和聚合根目录（`~`、`~/Library`、`~/Library/Caches` 等）默认拒绝入废纸篓白名单。即使用户说"帮我删"，也要先让用户在报告或对话里明确确认清单，不擅自跑不可逆命令。
- **估算标注清楚。** 涉及"可释放空间"一律说明是估算值。
- **路径、命令保留原文不翻译。**

## 防踩坑安全检查清单（卸载应用 / 清开发工具前必做）

当用户要求进一步清理或彻底卸载某类软件时，先做只读核查再行动：
1. **卸载 `Xcode.app` 前**：先查 `xcode-select -p` 与 `/Library/Developer/CommandLineTools` 是否存在。若 `xcode-select` 指向 `Xcode.app`，必须先切到 `/Library/Developer/CommandLineTools`（或先安装独立 CommandLineTools），避免卸载后 `git` / `python3` / `clang` 报错；同时记得复查 `/Library/Developer/CoreSimulator` 系统级残留。
2. **清理 `nvm` 旧 Node.js 版本前**：先读 `~/.nvm/alias/default` 与各版本 `lib/node_modules`，保留默认版本中装着全局 CLI（如 `pnpm`、`vercel`、各类 AI CLI）的 Node，只删已被替代的旧版本。
3. **辨别同名 / 双版本应用**：如 `Lark.app` 与 `LarkSuite.app`，务必先读 `Contents/Info.plist` 的 `CFBundleIdentifier` / `CFBundleName` 区分国内版与海外版，严禁凭文件名猜测。
4. **删除 `~/Library/pnpm` / `~/.cache` 前**：不整包删除根目录；`pnpm` 只清 `~/Library/pnpm/store`，`~/.cache` 按子目录清理（避免误删用户自建本地运行时）。

## 执行流程

### Step 1 扫描（只读）

```bash
python3 scripts/scan.py > /tmp/storage_scan.json
```

支持快速模式与过滤参数（进度日志打到 `stderr`，不污染 `stdout` JSON）：
- `--quick`：快速模式（约 5~15 秒），只扫主盘目录、系统级 `/Library/`、应用元信息与孤儿残留，跳过外接盘深度扫描和全盘大文件/查重。用户只想快速看本机存储时推荐先跑 `--quick`。
- `--no-external`：跳过外接盘扫描。
- `--quiet`：关闭 `stderr` 进度输出。

`scan.py` 自动识别系统（`sys.platform`）：
- **macOS**：扫 `home`、`library`、`caches`、`dot_cache`（`~/.cache` 子目录）、`containers`、`group_containers`、`app_support`、系统级 `system_developer`（`/Library/Developer`）、`system_app_support`（`/Library/Application Support`）、`system_caches`（`/Library/Caches`）、`applications`、`downloads`、`dev_caches`，并枚举 `/Volumes` 下可见外接盘。
  - **应用元信息增强**：读取每个应用的 `Info.plist`（`bundle_id`、`display_name`）、`mdls kMDItemLastUsedDate`（最后打开时间与闲置天数），并聚合关联的 `Application Support / Containers / Caches` 计算真实总占用。
  - **孤儿残留检测（`orphans`）**：比对 `~/Library/Application Support` 与 `~/Library/Containers` 和已安装应用，自动标记疑似已卸载软件的残留目录。
  - **环境安全快照（`safety_checks`）**：只读记录 `xcode-select -p`、`CommandLineTools` 状态与 `nvm` 默认版本/全局包列表。
- **Windows**：扫 `user_profile`、`appdata_local`、`appdata_roaming`、`temp`、`downloads`、`program_files(_x86)`、`dev_caches`，并枚举所有盘符。
- **大文件 + 重复文件**（完整模式）：枚举 ≥50MB 的单个大文件，按「相同大小 → 头尾分块 sha1」找重复副本组。只读定位，不参与自动删除。

### Step 2 分析与分级

先用内置分析器生成第一版 analysis JSON，再由 agent 结合上下文复核、补充和改写：

```bash
python3 scripts/analyze.py /tmp/storage_scan.json /tmp/storage_analysis.json
```

`analyze.py`（v1.3.0）会自动：
- **消除父子重复计算**：自动过滤 `~/Library`、`~/Library/Caches`、`~/.cache`、`~/Library/pnpm` 等聚合根目录，并对父子路径去重。
- **主盘进度条精准隔离**：`summary.tier_stats` 严格只统计系统盘（排除 `/Volumes/*` 外接盘），避免外接盘体量撑爆概览页主盘进度条；外接盘单独记录在 `summary.external_stats`。
- **精准进程映射**：修复 `"google"` 子串误判，准确区分 Chrome、iTerm2、Gemini、Antigravity、Spotify、Cursor、Codex、Lark 等进程。
- **输出孤儿残留与系统级残留**：`已卸载残留` 带 `trash_paths` 进入黄灯方便一键确认移废纸篓；`/Library/*` 系统级残留标 `系统级`、只读定位不进网页删除白名单。
- **增强应用程序排行**：按「本体 + 关联数据」真实总占用排序，附带最后打开时间标签（`超 1 年未用` / `超 90 天未用` / `从未打开` / `近期使用`）与只读可复制的 `uninstall_cmd`（卸载 Xcode 时自动前置 `xcode-select` 切换提醒）。

之后看 `system.os` 读对应参考：macOS 读 [references/macos.md](references/macos.md)，Windows 读 [references/windows.md](references/windows.md)，复核 `/tmp/storage_scan.json` + `/tmp/storage_analysis.json`：
1. 核查神秘 UUID 容器或大型未知隐藏目录（只读 `ls` / `du` 深入一层确认归属）。
2. 核查三灯归类是否合理、无重复计算、`tier_stats` 均落在系统盘范围内。
3. 核查 `summary.overview` 是否为一句话结论（直接指出最大可释放大头和估算值，不重复卡片已有的总/已用/可用数字）。

### Step 3 生成交互报告

**默认用安全清理模式（`server.py`）打开报告**：
```bash
python3 scripts/server.py /tmp/storage_analysis.json   # 自动开浏览器，Ctrl+C 停
```

`server.py`（v1.3.0）起在 `127.0.0.1` + 随机端口 + 随机 token：
- 🟢 可清理 & 🟡 带白名单项：支持**单条移废纸篓**和**勾选批量移废纸篓**；侧边栏实时累计已移入废纸篓的体量。
- 顶部操作栏提供 **「刷新余量」**（`GET /disk`，对比初始空闲空间显示 `+X.X GB` 增量）与 **「打开废纸篓」**（`POST /action` `mode: "open_trash"`，提醒用户自主清空废纸篓）。
- **应用程序页签**：支持按「全部 / 长期未用 / 含大量关联数据」筛选，显示本体 + 关联数据真实总占用、最后使用日期，并提供只读 **「卸载命令」** 复制弹窗（网页本身绝不直接卸载应用）。
- **纵深安全防护**：`trash` 仅允许绿/黄灯白名单路径，且硬编码拒绝 `/`、`/Library/*`、`~`、`~/Library`、`~/Library/Caches` 等聚合/系统根目录。

仅当用户明确要留存只读静态文件时，才用静态模式：
```bash
python3 scripts/build_report.py /tmp/storage_analysis.json ~/Desktop/storage-report.html && open ~/Desktop/storage-report.html
```

### Step 4 对话里给摘要

报告生成后，在对话里用简洁的结论先行摘要告诉用户：主盘当前已用/可用、总可释放估算、最该先清的 2-3 项、最值得关注的闲置大软件或孤儿残留、风险最高的一项，并附上本地报告链接。用完后提醒可关闭本地服务。

## 依赖与运行前提

- 全部脚本仅用 **Python 3 标准库**，零第三方依赖。
- **macOS**：开箱即用（`python3`、`du`、`diskutil`、`mdls`、`osascript`），完整实测。
- **Windows**：需先装 Python 3（常用 `python` / `py -3`），代码已内置回收站 API，建议首次在真实 Windows 上核对路径与删除行为。

## 长期优化建议素材（写进报告 summary.long_term）

- 定期清理开发缓存：`uv cache clean`、`npm cache clean --force`、`pnpm store prune`、`brew cleanup --prune=all`
- 卸载大型开发/设计套件后顺手检查 `/Library/` 系统级残留，并确保保留独立的 `CommandLineTools`
- 聊天软件（Telegram / 微信）在客户端内设置媒体缓存自动清理周期
- 大文件归档到外置盘 / iCloud / NAS
