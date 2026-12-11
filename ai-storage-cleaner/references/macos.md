# macOS 数据布局与分级参考（v1.3.0）

分析 macOS 扫描结果时读这份。讲"东西存在哪、怎么辨认、归哪一级、有哪些防踩坑点"。

## 关键目录

| 目录 | 装什么 | 典型分级 |
|---|---|---|
| `~/Library/Caches/*`（按子目录） | 应用/工具缓存（Chrome、Homebrew、Spotify、Codex 等） | 🟢 可自动清（勿整包删 `~/Library/Caches`） |
| `~/.cache/uv`、`~/.npm`、`~/Library/pnpm/store` | 开发包管理缓存 | 🟢（注意只删 `pnpm/store`，不删整个 `~/Library/pnpm`） |
| `~/Library/Application Support/Cursor/CachedData`、`.../anysphere.cursor-agent-worker` | Cursor 字节码缓存与旧版 Agent CLI 残留 | 🟢（不碰 `User/globalStorage/state.vscdb`） |
| `~/Library/Developer/Xcode/DerivedData`、`iOS DeviceSupport`、`CoreSimulator` | Xcode 构建/调试符号/模拟器 | 🟢 |
| `/Library/Developer/CoreSimulator`、`/Library/Application Support/*` | 系统级模拟器运行时与大型套件残留（如 Adobe） | 🟡 标 `系统级`（需管理员权限，不走网页白名单） |
| `~/Library/Application Support/*`（无对应 `.app`） | 已卸载软件的孤儿残留（如 Comfy Desktop、Binance 等） | 🟡 标 `已卸载残留`（核实后可移废纸篓） |
| `~/Library/Containers/<UUID 或 bundleid>` | 沙盒应用数据（微信、Telegram、LarkSuite 等） | 🟡 优先走 App 内置存储空间管理 |
| `~/Library/Application Support/*`（在用 App） | Chrome Profile/端侧模型、Claude VM（`vm_bundles`）、Notion、Figma | 🟡 |
| `/Applications/*.app` | 应用本体（结合 `kMDItemLastUsedDate` 判断是否闲置） | 🔴 仅当重复/长期未用/大体积候选时上灯 |
| `/Library/Developer/CommandLineTools`、APFS 本地快照、系统文件 | 系统与基础开发工具链 | 不上灯，归蓝色"系统及其他"，**切勿误删** |

## 辨认"神秘 UUID 容器"与双版本应用

- **UUID 容器**：`~/Library/Containers/` 下 UUID 命名的大目录，`ls` 进 `Data/Documents/`、`Data/Library/` 找带 bundle id 的子目录辨认归属。
- **双版本应用**：遇到 `Lark.app` vs `LarkSuite.app` 等易混淆应用，读取 `Contents/Info.plist` 的 `CFBundleIdentifier` 与 `CFBundleName`（如 `com.electron.lark` + `Feishu` 实为国内版飞书，`com.larksuite.macos.lark` 才是海外版）。

## 高危卸载防踩坑

1. **卸载 `Xcode.app`**：先跑 `xcode-select -p`。若指向 `/Applications/Xcode.app/Contents/Developer`，必须先切到独立的 `/Library/Developer/CommandLineTools`（`sudo xcode-select --switch /Library/Developer/CommandLineTools`），否则 `git` 和 `python3` 会立刻失效。
2. **清理 `/Library/Developer/CoreSimulator/Caches/dyld`**：若终端提示 `Operation not permitted`，可在访达按 `⌘⇧G` 打开该路径拖入废纸篓，或在「系统设置 > 通用 > 储存空间 > 开发者」里删除。
3. **清理 `~/.nvm/versions/node/*`**：先查 `~/.nvm/alias/default` 与每个版本下的 `lib/node_modules`，不要误删承载全局 CLI（`pnpm`、`vercel` 等）的默认版本。

## 删除机制

`server.py` 在 macOS 用 `osascript` 调访达入废纸篓（首次弹自动化授权点允许），并支持「打开废纸篓」和 `GET /disk` 实时刷新余量。清空废纸篓始终由用户自己完成。
