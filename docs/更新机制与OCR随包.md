# 更新机制与 OCR 随包 · 设计稿

> 状态：**已全部落地（2026-10-13，§六 清单逐项勾完）**。本稿先钉事实与决策，实现分三笔提交。
> 触发：用户 2026-10-13 三连问（覆盖安装？检查更新按钮？增量/自动更新？）+ 一个
> 顺带挖出的 P0（装机版根本没有本地 OCR）。**都要做**——都做了。
>
> **前提变过三次，本稿结论以第三次为准**：
>
> 1. 2026-12-23：本仓定位改为**单机自用、不上公网**，`release.yml` 发布链与 tag 发布一起退役
>    （下文提到的「两条打包臂」一度只剩 `ci.yml` 的手动 `installer`）。
> 2. 2026-12-25：**发布路以另一个形状回来** —— `ci.yml` 加 `push.tags: v*` 触发器，
>    `--publish always` 让 electron-builder 直接建 Release，安装包与 `latest.yml` 同一次上传。
>    所以自动更新不再恒报「已是最新」：装好的机器点「检查更新」会拿到新 tag 那一版。
>    手动 dispatch 仍是 `--publish never`，试打不污染 Release 列表。
> 3. 2026-12-26：electron-builder 并发 publish 会竞争创建同 tag Release（v0.7.2 实测出现
>    两个），因此打包一律 `--publish never`；由 workflow 唯一的「发布到 GitHub Release」
>    步骤幂等 `gh release create`，再统一 `gh release upload` 安装包、`latest.yml`、
>    `.blockmap` 与 `SHA256SUMS`。自动更新的消费端当时未变，仍读同一份 `latest.yml`。
>
> 2026-12-26 发布链收口时，更新链的**消费端代码没改过一行**（`updater.ts` /
> `update_check.py`）；`electron-builder.yml` 的 `publish` 段仍保留，负责产出 `latest.yml`
> 与包内 `app-update.yml`，但不再让 builder 自己上传。`check_update_feed` 现按真实
> PowerShell 命令核 tag 触发器、`--publish never`、`gh release create/upload`、`latest.yml`
> 与 `SHA256SUMS` 的接线。
>
> **2026-12-26 审计后修订**：
> - **beta/预发布入口已退役**：发布链只发正式版 `latest.yml`，带预发布段的 tag 在版本闸被
>   拒绝；托盘与设置页不再提供通道切换（旧 `beta.yml` 在镜像 GenericProvider 下本就必 404）。
> - **升级前快照跟实际数据根**：先问后端 `/api/health` 的 `data_root`（含 `DATA_ROOT` 覆盖），
>   拿不到就按安装态环境变量 / `rolecard-agent.env` / 默认根回落；仍解析不到则中止更新。

---

## 一、P0 实锤：装机版没有本地 OCR（不是"要不要随包"，是"说好随包的没接上"）

三层证据（全部实测，非推测）：

1. **作者已拍板随包**：提交 `b87e36c`（10-03，标题「装机版终于有本地 OCR 了」）把
   `ocr-worker` 写进了 `shell/electron-builder.yml` 的 `extraResources`，且它是
   v0.3.0 / v0.4.0 / v0.4.1 三个 tag 的共同祖先 —— 配置早就在了。
2. **CI 从没构建过它**：`scripts/tools/build_ocr_worker.py` 的产物 `build/ocrworker/ocr-worker/`
   是 `extraResources` 的源，但当时的两条打包臂（release.yml 的 installer job、ci.yml 的
   windows-package job）里 **`ocr` 零命中**（这两条都已删：release.yml 于 2026-12-23、旧 ci.yml 于
   2026-12-25；今天的 `installer` 手动臂真的会建 `.venv-ocr` 并跑那支脚本）—— 当时从没跑过。
3. **注释里承诺的防线是假的**：`shell/electron-builder.yml` 里那句「少了这一条
   electron-builder 会当场报找不到源」**不成立**。源目录在 CI 上确实不存在，包却打
   成功了（v0.4.1 = 198 MB，不含 OCR），因为产物核对的判据只有 `Length -lt 60MB`，轻松通过。

**后果**：v0.3.0 至今所有装机版都没有本地 OCR。用户机器实测（10-13，0.4.1）：
安装目录 `resources/` 里只有 `rolecard-backend`，没有 `ocr-worker`；服务页 OCR 那行原文
「本机没有可用的本地 OCR：装机版这一包没带上 ocr-worker」。而云端 OCR 按隐私红线
**绝不默认启用** —— 于是「传图片/报告 → 本地 OCR → 入检索」这条核心卖点，在所有真实
用户那里一直是死的。

**体积账**（2026-10 当时本机实测，作历史快照）：`build/ocrworker/ocr-worker` 未压缩
**257.8 MB**（大头是 onnxruntime / cv2 / numpy 的 DLL，模型本身十几 MB）。随包后安装包
预估 **~330–380 MB**（NSIS LZMA 对这类 DLL 约压掉 30–40%）；当时不含 OCR 的包是 198 MB。
当前版体积以实际 `shell/release/` 产物为准，不再把随时漂移的读数抄进正文。

---

## 二、更新机制现状（回答三连问）

| 问题 | 现状 | 依据 |
|---|---|---|
| 覆盖安装会找旧安装吗 | 装到固定用户目录、就地覆盖，但每次弹向导（`oneClick: false`） | `shell/electron-builder.yml` 的 nsis 段 |
| 设置里有"检查更新"吗 | **没有**。只有一张 `ShellReleaseCard`，且它只列"本后端目录里有没有产物可下"，**从不比对版本** | `frontend/src/components/ShellReleaseCard.tsx` |
| 自动 / 增量更新 | **完全没有**。`shell/main/` 里无任何 `autoUpdater`；`shell/package.json` 无 `electron-updater` 依赖 | 全仓 grep |

---

## 三、决策

### 3.1 检查更新的事实源 = 双源，注入式

后端新增一个只读端点，比对"当前版本"与"最新版本"。最新版本的来源有两个，按可用性择一：

- **GitHub Releases**（在线，最准）：读 `HCX0426/rolecard-agent` 的 latest release tag。
  需要出网 —— 与 `scripts/tools/audit_deps.py` 同一条纪律：**要出网的判据不进 pytest，
  用注入式 fetcher 离线测**。默认 URL 走 config，可关（`UPDATE_CHECK_ENABLED`）。
- **本地 `shell_release_dir`**（离线，自托管部署方）：扫那份目录里最新产物的版本。

端点返回 `{current, latest, has_update, source, ...}`，**不下载、不安装** —— 只把
"有没有新版"从"没人知道"变成"打开就看到"。

### 3.2 增量更新：对这个项目性价比低，不做专门的增量

electron-updater 的 blockmap 差分只对**逐字节稳定**的部分有效。而本项目的体积大头是
随包后端（PyInstaller 每次重打，哪怕逻辑没变，二进制也常因时间戳/路径全变）——
差分对它基本失效，省不下多少。故**不单独优化增量**，交给 electron-updater 默认行为。

### 3.3 自动更新：做，但守三条红线

桌面壳接 `electron-updater`（GitHub provider）。三条不可让的约束：

1. **升级前备份数据根**：装新版前先把后端实际使用的数据根整目录快照（默认
   `%LOCALAPPDATA%\rolecard-agent\`；`DATA_ROOT` 覆盖时以 `/api/health` 报出的路径为准，
   留最近 2 份）。自动 schema 迁移（如嵌入器调序那类）失败的兜底全靠它。解析不到实际根
   或目录不存在 = 中止更新，不把"没找到根"当成"没数据可备份"。
   **落地时与设想有一处偏差（如实记）**：设想复用 `backup_data_root.py` 的
   `sqlite3.backup()`——那是因为它对着**活库**；壳的时序是"先停后端、后备份"，
   库安静下来时 `cpSync` 整目录（连 wal/shm、chroma、uploads）反而更完整，
   且快照是目录形态、还原 = 拷回去。备份失败 = 中止更新（红线本身不变）。
2. **后端干净退出**：更新走 `app.quit()` → `before-quit` → `backend.stop()`
   （`shell/main/backend.ts` 已有，taskkill /T /F 连进程树）。NSIS 覆盖安装时后端
   进程若还活着会文件占用失败 —— 这条必须在下载/安装前确认。
3. **默认用户确认制**：发现新版 → 托盘/界面提示 → 用户点"更新并重启"才下载+安装。
   本项目有真用户数据（SQLite + chroma + 记忆），默认不静默后台升级。
   **（10-14 订正：这条从"不可让"降为"默认值"——见 §3.5 的三档开关；但红线 1、2
   不受开关影响，自动装走的仍是同一个 `install()`。）**

### 3.4 装好/更新完要自动清临时文件（用户 2026-10-13 追加的规矩）

读源码 + 实测把"哪些是临时文件、能不能删"钉成三类，处置各不相同（判据在
`shell/main/updateCacheCleanup.ts`，十五条读数由 `shell/scripts/test-update-cache-cleanup.cjs`
真跑，是本机 full 门禁的「壳升级清理判据」那一步 —— 2026-12-25 起 CI 没有 frontend job 了）：

| 东西 | 处置 | 依据 |
|---|---|---|
| `pending/` 里**已装完**的新版安装包 | **删** | electron-updater 只在"下次下载 sha512 对不上"才清它（`DownloadedUpdateHelper.js:74-82`），装完不清；Windows 的 NsisUpdater 路径**零清理**。不删 = 每次升级永久泄漏一整个包（数百 MB） |
| `installer.exe`（差量下载基线） | **留** | NSIS 每次安装自己 `copyFile "$EXEPATH"` 写的（`installer.nsh:93`），是 `differentialDownloadInstaller` 的 oldFile（`AppUpdater.js:668`）；删了下次退化全量重下。且每次安装覆盖、不累积（实测本机这一份 = 今天装的那版，逐字节吻合） |
| 升级前的数据快照 | **不在这里管** | 它是回滚路径不是临时文件，寿命由 `BACKUP_KEEP`（留最近 2 份）定。把"清临时文件"读成"顺手删备份"是要出人命的读法 |

判据 = `pending/update-info.json` 的 `fileName` 里那个版本 **== 当前运行版本**
（update-info.json 没有版本字段，版本住在 fileName 里）。相等 ⇒ 正在跑的就是它 ⇒
"待装"使命结束。缓存目录名**不自己拼**（那是 app-builder-lib 的内部推导），读构建期
写进包内的 `app-update.yml` 的 `updaterCacheDirName` —— 抄一份就是第二个事实面。
保守优先：读不到 json / 解析不出版本 / 版本不是当前 / 删除抛错 —— 一律不动并如实记一行。
在**新版的每一次开机**跑（判据自己会沉默，不需要"是不是升级后第一次"这种记不住的状态）。

### 3.5 自动更新的三档开关（用户 2026-10-14 追加）

托盘「自动更新设置」子菜单三个勾选框，逐级放开，不是一个总开关：

| 档 | 默认 | 含义 |
|---|---|---|
| `checkOnStartup` | **开** | 开机静默查一次（只读请求，不惊动用户，有新版亮托盘状态行） |
| `autoDownload` | **关** | 查到新版就自己下（一整个几百 MB 的包，占带宽磁盘；当期大小看 `shell/release/` 产物） |
| `autoInstallOnQuit` | **关** | 已下载好的更新在**应用退出时**自动装上（不是"下完立刻装"——那会在用户正干活时重启掉） |

**为什么三档而不是一个**：检查 / 下载 / 装 三件事的打扰程度差着量级，一个开关管三件
等于"我允许它开机查一下"顺手买下了"它会自己重启我的程序"。

**为什么不用 electron-updater 自带的 `autoInstallOnAppQuit`**：那个标志会让 updater
自己在 quit 时直接 `quitAndInstall`，**绕过红线 1 与 2**（不备份、不等后端退干净）。
所以这里 `autoInstallOnAppQuit` 恒关，自动装由 `onQuitAttempt()` 走同一个 `install()`
—— 开关只接管"要不要问用户"，备份与干净退出不被绕过。偏好落
`%APPDATA%\rolecard-agent\updater-prefs.json`（与桌宠偏好同一形状：坏文件回默认、
不写盘直到用户第一次改动）。

**顺带修的一个真 bug（打包态实测逼出来的）**：`install()` 从前调
`quitAndInstall(false, true)`，读 `BaseUpdater.js:13-16` 与 `NsisUpdater.js:108-112`
才知道 `isSilent=false` 时 electron-updater **不给安装器传 `/S`** —— 这包是
`oneClick: false`，于是"重启并更新"会弹出 NSIS 向导等人点下一步，"退出时自动安装"
更是直接名不副实；且 `isSilent=false` 时第二参 `isForceRunAfter` 会被忽略。
改成 `quitAndInstall(true, true)`（`/S --force-run`，即手动装 0.4.2 用的那条，实测无向导）。

**验证边界（2026-10-13 当时）**：这三档开关的**运行时**证据只到"打包版真起了一次、开机检查
确实触发并优雅降级、带新子菜单的托盘构造成功"。`--dir` 产物里没有 `app-update.yml`
（只有真 nsis 包有），所以"查到新版 → 自动下 → 退出时自动装"这条完整链**当时还没被一次
真升级走过**，验收位在下一次发版（v0.4.3）。
**（2026-10-31 追记，已被 11-05 闭合取代）**：验收位此后**顺延未销**——v0.4.3 / v0.4.4 /
v0.5.0 / v0.5.1-beta.1 已发四版，完整链仍未被一次真升级走过；该待办随后于 2026-11-05 完成，
证据见本节下方追记。

#### 3.5.1 定时检查与自动下载节流（对齐 magpie 的更新模型）

上面三档只解决"要不要查/下/装"，还差两件 magpie 已做、本仓原先没有的事。两者都补上了：

| 项 | 值 | 依据 |
|---|---|---|
| 定时检查间隔 `checkIntervalMinutes` | 30 / 60 / 360 / 1440 分钟，默认 **360**（6 小时） | 应用挂在托盘里几天不重启是常态，只有开机检查的机器收不到"这中间发的那版" |
| 自动下载窗口 | **24 小时最多一次**，时间戳落 `update-fetched.json` | 一天查 4 次 × 上游一天 3 版 = 原先一天下三次数百 MB 整包 |

**为什么关掉 `autoUpdater.autoDownload`**：上游那个开关是"每次发现新版就整包下一次"，
管不住频率。所以 `applyPrefs()` 里它**恒关**，自动下载改由 `update-available` 里过一次
`shouldAutoDownload()`（判据在 `updateFeedback.ts`，可 node 直测）。手点「下载更新」
不受这个窗口限制——用户明确要了。

**为什么时间戳必须落盘**：节流窗口是 24 小时，而升到新版就是一次重启；只留内存的话升级
当天重启后又算"今天还没下过"，正好绕过节流。存不下只丢节流（退化成"每次都下"），
不打断用户。

**定时检查不做的事**：状态机处于 `downloading` / `ready` 时跳过这一拍（已在下的不该重开，
已下载好的等下次启动装）。检查本身仍是只读请求，与开机检查同档，所以默认就挂着；
关掉「启动时检查更新」不影响它（两件事）。

**间隔在哪改、改完何时生效**：托盘「自动更新设置 → 定时检查间隔」四个单选（每 30 分钟 /
每小时 / 每 6 小时 / 每天，见 `tray.ts` 的 `INTERVALS`）。`setPrefs()` 会先过一遍
`normalizeCheckInterval()` 的白名单再落盘，然后 `rescheduleIfRunning()` **当场**重排下一次
—— 否则用户把"每天"改成"每 30 分钟"还得等满一天才等到第一次。没挂定时器时它不顺手挂上
（那是 `startPeriodicCheck` 的活，`index.ts` 在窗口起来之后调一次）。

**验证边界**：这两条的真跑证据是 `shell/scripts/test-update-feedback.cjs` 的 25 条判据
（含间隔白名单、节流三态、开关关着/已下载好两档）；「定时器真的每 6 小时触发一次」
只能靠真机挂机观察，不在自动化覆盖内。
**（2026-11-05 追记）**：v0.6.0 发布（run 41968098454 四 job
全绿；供给侧验货在案：`latest.yml` version 0.6.0、exe 303,518,577B、sha512 齐）。
供给半边（feed 可拉、版本可读）至此实证过了；**消费半边仍未走**——它要一次真人点击：
装机版 0.5.1.0 下次开机检查即见 0.6.0（stable 通道的 `latest.yml` 现在指向它），
点「重启并更新」走完 = 这条链五发以来第一次全链真升级。「不静默装」是产品红线，
代理不许替用户点这一下。条目原文：**待真机升级验证，已发版 5 次未验**。
**（11-05 晚间更正，真机第一轮点击已执行）**：17:29 用户点了托盘「检查更新」—— 失败，
与每次开机检查同款 404（shell.log 在案：`download/v0.6.0/stable.yml 404`）。上午那句
「下次开机检查即见 0.6.0」**错了**，错因不是发布物缺文件，是**装机老壳本身带坏映射**：
asar 原文 `autoUpdater.channel = prefs.channel`（P10 旧接线，域内词 `stable` 直喂）⇒ 永远
找 `stable.yml`；仓内 11-04 的修复（stable→latest）装在 v0.6.0 里，而够不着 v0.6.0 的恰恰
是这台坏更新器 —— **自举死结**（修好的代码到不了需要它的机器）。受污染窗口实测：坏接线
`a64be3dc` 进过 v0.5.0 与 v0.5.1-beta.1 两版发布，v0.6.0 起干净。解法 = 供给侧一次性桥：
把 latest.yml 的**逐字节副本**手工挂成 v0.6.0 的资产名 `stable.yml`（挂法首试即踩 gh 按
basename 命名的坑，挂歪成 `stable_060.yml` 后删重传），老壳的通道取法「定位最新 Release
→ 请求 `download/<tag>/<channel>.yml`」于是命中（复验 stable.yml → 200、latest.yml → 200）。
桥只服务存量老壳（本机一台）；升到 v0.6.0 后新壳读 latest.yml。临时桥后来已撤下，
当前 Release 的 feed 资产只保留 `latest.yml`，没有 `stable.yml`。
条目更新为：**真机升级验证待走 —— 桥已搭，等用户第二次点击**（查到 0.6.0 → 自动下载 →
「重启并更新」静默装：`quitAndInstall(true,true)` 静默档 e8111f11 在 beta.1 之前，老壳带）。
**（11-05 深夜销账，本条闭合）**：第二次点击走完了 —— shell.log 全链在案：
`11:48:59 发现新版本 0.6.0` → `11:50:08 更新包下载完成` → `11:50:17 数据根已快照`（升级前
备份）→ `11:50:17 进入安装：quitAndInstall` → `11:51:11 新壳首启`；
装机 `ProductVersion = 0.6.0.0` 实测。五发以来第一次全链真升级：查到→自动下→退出时自动装
每一环都有运行时证据。**一处尾数如实记**：新壳首启的升级清理撞 EPERM（安装器进程句柄
还占着 pending 目录），按设计「删除失败，保留」—— 303MB 的 pending 等下次重启回收，
这条重试路本身就是判据（`cleanupConsumedPendingUpdate` 每次启动都跑，15/15 判据守着）。
条目原文更新为：**真机升级验证已完成（0.5.1-beta.1 → 0.6.0，2026-11-05），老壳当时经
临时 stable.yml 桥吃到正式版**。桥已撤下；新壳只读 `latest.yml`，当前 v0.6.0~v0.7.3 的
Release 资产里都没有 `stable.yml`。

#### 3.5.2 下载镜像（用户 2026-12-27 追加，对齐 magpie 的 `update mirror <prefix>`）

GitHub 在国内网络下常拉不动数百 MB 的整包。偏好键 `mirror`（`updater-prefs.json`，默认空 =
直连）填一个前缀，之后**清单与安装包都走它**。

| 项 | 直连（默认） | 镜像 |
|---|---|---|
| provider | `github` | `generic` |
| 清单 | `<owner>/<repo>` Release 的 `latest.yml` | `<prefix>/latest.yml` |
| 安装包 | Release 资产 | `<prefix>/<artifactName>` |
| 校验 | 清单里的 sha512 | 同一份 sha512（`Provider.js` 的 `resolveFiles` 先拒无校验和的条目） |
| Release Notes | 有 | **没有**（Atom feed 是 GitHub 专有） |

**为什么是 GenericProvider，而不是给 GitHubProvider 换个 host**：`setFeedURL` 确实有
`host`/`protocol` 两个覆盖点（`builder-util-runtime` 的 `githubUrl`），但
`GitHubProvider.js` 的 `computeGithubBasePath` 对任何非 `github.com` 的 host 都会拼出
`/api/v3/repos/<owner>/<repo>/releases/latest` —— 那是 GitHub Enterprise 的形状。镜像
要么同时假冒 GHE 的 API 与 Atom feed，要么走 GenericProvider。选后者：**镜像只要把
Release 资产原样铺在一个目录下**，不需要会讲 GitHub API。代价只是 Release Notes 没了。

**镜像该铺什么**（一份最小镜像）：`latest.yml`、`<artifactName>`（`.exe`）、
`<artifactName>.blockmap`（有就铺，差分下载用）。三个文件与 Release 里的逐字节相同即可
——`latest.yml` 里的 `sha512` 就是校验依据，镜像改一个字节都会在安装前被拒。

**在哪改**：托盘「自动更新设置 → 直连 GitHub / 改镜像（打开偏好文件）…」。托盘菜单承载
不了 URL 输入（`type:"input"` 只在 macOS 有效），所以「改镜像」打开
`%APPDATA%\rolecard-agent\updater-prefs.json` 让用户填 `mirror` 键。**每次展开菜单都从
磁盘重读**（`updater.reloadPrefs()`），改完点开菜单就看到新值，不用重启应用。

**坏值一律回直连**：`normalizeMirror` 只收能 `new URL()` 解析的 `http(s)` 地址，
`file:` 与相对路径一律回空串 —— 坏偏好不该让更新彻底不可用，也不该让偏好文件决定装什么。

**验证边界**：判据在 `test-update-feedback.cjs`（`normalizeMirror` 的三类坏值、
`mirrorFeed` 的 provider 选择、清单名与直连同一套）与 `test-update-backup.cjs`（实际数据根
解析、快照与失败中止）。**「镜像真能供一次更新」没有被真跑过** —— 本机没有可用的镜像
端点。第一次有人真用镜像时，按 §七 的链路验一次并回写本节。

---

## 四、OCR 随包修复方案（P0）

1. **两条打包臂都加 OCR 构建步骤**：在 `npm run package` 之前，建独立 `.venv-ocr`、
   装 `requirements/requirements-ocr.txt` + `requirements/requirements-package-ocr.txt`、
   跑 `scripts/tools/build_ocr_worker.py`。位置排在后端 sidecar 之后、electron-builder 之前。
2. **强判据替掉 60MB 弱判据**：electron-builder 的 `dir` target 会产出
   `shell/release/win-unpacked/resources/ocr-worker/ocr-worker.exe`。打包后直接
   `Test-Path` 它，不在就 throw —— 这才兑现"当场报"的承诺。（解 NSIS exe 更重，
   用 unpacked 目录等价且可靠。）
3. **前置闸**：打包前显式断言 `build/ocrworker/ocr-worker` 源目录存在。不依赖
   electron-builder 对缺失 extraResources 源的行为（注释里那句假设已被证伪）。
4. **体积判据同步上调**：60MB 那条改成"含 OCR 后应 > 250MB"级别的下界，作为第二道
   哨兵（读数，不是主判据）。

---

## 五、更新机制实现分解

- **后端**：新增 update-check 路由（config 加 2~3 个键：开关、GitHub 仓库标识、
  release 目录复用现有的 `shell_release_dir`）；版本比较用不引第三方的小函数
  （`packaging` 只在 dev 依赖，运行时不可用）。
- **前端**：`ShellReleaseCard` 旁边加"检查更新"能力（显示当前/最新、有更新时给下载链接）。
  拉不到就整卡不渲染，与现有 D②-4 卡片同一口径。
- **壳**：`shell/package.json` 加 `electron-updater`；`electron-builder.yml` 加
  `publish: {provider: github, owner, repo}`；新增 `shell/main/updater.ts` 接线
  （check / download / quitAndInstall），托盘加"检查更新"条目；升级前调数据备份；
  新版每次开机清已消费的 pending 下载（§3.4，判据在独立的 `updateCacheCleanup.ts`，
  不 import electron 以便真跑测试）；三档自动更新开关（§3.5，偏好落
  `updater-prefs.json`，托盘「自动更新设置」子菜单是它唯一的写入口）。

---

## 六、实施清单（分笔提交）

- [x] A. 设计稿入 `docs/` 并登记 `docs/README.md`（本文件）
- [x] B. P0：两条 workflow 接 OCR 构建 + 强判据 + 前置闸 → `65ff05a`
- [x] C. 后端 update-check 端点 + 离线测试（注入式 fetcher）→ `a37ec67`
- [x] D. 前端"检查更新"卡片 + vitest + dist 重建 → `a37ec67`（与源码同笔入库）
- [x] E. 壳 electron-updater + 数据备份 + 后端干净退出 + 门禁 `update feed parity` → `d556122`
- [x] F. 全量门禁：pytest 全绿 / ruff / mypy 149 文件 / check_consistency **72 条全过**
      （71→72，新增 update feed parity）/ 前端 vitest 402 / shell typecheck+build
- [x] G. 三笔提交已推送（`65ff05a` / `a37ec67` / `d556122`），push 触发的 CI 全绿；
      **P0 三道闸已被 dispatch 打包真跑验证**（run `38408788201`：②b 构建绿 → 前置闸绿 →
      NSIS 绿 → 产物核对「安装包 = 281.54 MB，ocr-worker 与 backend 点名在场，
      latest.yml 在场」）。第一次 dispatch（`38406037773`）红在 NSIS —— 那是
      publish 段让 electron-builder 在无 token 的 job 上尝试上传，`71ec11a` 修成
      `--publish never`（读 PublishManager.js 核实 never 不砍 latest.yml/app-update.yml）
      ——当时发布链被删，这一句成了**唯一**挡上传的保险。**2026-12-25 至 12-26 初**它只守着手动
      dispatch，tag 触发曾短暂走 `--publish always`；**2026-12-26 起**两档都 `--publish never`，
      创建 Release 与上传资产统一由 workflow 的单个步骤完成。
- [x] H. 升级后自动清临时文件（§3.4，用户 10-13 追加）：`updateCacheCleanup.ts` 纯函数 +
      十五条真跑读数进 full 门禁（「壳升级清理判据」步；CI 的 frontend job 已删）；
      对真实缓存目录实测不误删差量基线
- [x] I. 三档自动更新开关（§3.5，用户 10-14 追加）：`updater-prefs.json` + 托盘子菜单 +
       `before-quit` 接 `onQuitAttempt`；**顺带修掉 `quitAndInstall(false,…)` 不传 `/S`
       的静默安装 bug**（读 BaseUpdater.js/NsisUpdater.js 源码 + 打包版真起一次实测）
- [x] J. v0.4.2 已发布并本机升级验证（tag `v0.4.2`、Release run `38424120439` 全绿、
       装机版 `ocr-worker.exe` 真认出测试图、迁移守卫未误伤手动调过的端点序）

> **一处口径订正**：`65ff05a` 的提交标题写"空包三年"是笔误 —— 受影响的出货是
> v0.3.0（10-09）到 v0.4.1（10-10），约**四天**；缺陷的"年龄"以本稿 §一 的
> 三层证据为准（b87e36c 10-03 起配置在、出货包 10-09 起缺）。已推送的信息不改写，
> 正确事实以本稿为家。

## 七、验收判据

- **P0**：CI 打包后 `win-unpacked/resources/ocr-worker/ocr-worker.exe` 在场（强判据）；
  服务页 OCR 那行不再是"没带上 ocr-worker"。**已达成**（run `38408788201` 点名在场，
  安装包 281.54 MB）。
- **检查更新**：装 0.4.0 的人打开设置→关于，能看到"当前 0.4.0 · 最新 0.4.1，可下载"，
  不必再靠人来问（这正是本轮升级的原始痛点）。**已达成**（隔离后端实打端点：
  `latest=0.4.1 / has_update=false / error=null`，真出网解析 GitHub tag）。
- **自动更新**：托盘"检查更新"→ 有新版则提示 → 用户确认 → 备份数据 → 下载 → 干净退出
  后端 → quitAndInstall。任一步失败都不丢数据（备份在）。装完后新版的每次开机清掉
  已消费的 pending 下载（§3.4），差量基线 `installer.exe` 保留。三档开关（§3.5）
  默认只放开"开机检查"，下载与自动装都要用户显式打开。
  **验收边界（2026-10-13 当时）**：完整链"查到新版 → 自动下 → 退出时自动装"当时还没被一次
  真升级走过（`--dir` 产物没有 `app-update.yml`，装不了），验收位在下一次发版 v0.4.3。
  **（2026-11-05 已闭环）**：实际完成 0.5.1-beta.1 → 0.6.0 全链真升级，证据见 §3.5。
- **升级失败怎么还原（2026-10-31 补）**：升级流程在动库之前先把**整个数据根**
  快照到 `%LOCALAPPDATA%\rolecard-agent-update-backups\backup-<时间戳>`（`shell/main/updateDataRoot.ts`
  的 `snapshotDataRoot`，保留最近 `BACKUP_KEEP=2` 份；数据根按 `/api/health` 的 `data_root`
  解析，含 `DATA_ROOT` 覆盖）。还原路径：①装回旧版安装包覆盖程序；②把上面那份**目录快照**
  里的内容原样拷回实际数据根（默认 `%LOCALAPPDATA%\rolecard-agent`，目录对目录，不是 zip）。
  手工另做的 zip 备份（`scripts/tools/backup_data_root.py --dest`）用
  `--restore <zip> --into <空目录>` 还原。两条都是**手工路径**——失败升级的目标是"数据能
  回来"，自动还原刻意不做。
- 全部离线测试可跑（出网判据用注入式，断网不红）。
