/**
 * 更新链的纯判据（审查 A-6 / A-8 的收口）。electron 接线在 `updater.ts`。
 *
 * 为什么抽成不 import electron 的独立模块（本仓既有姿势：`updateCacheCleanup.ts`、
 * `petDockGeometry.ts` 同规）：shell 没有测试框架、只有 tsc，而这些判据恰好是
 * typecheck 守不住的 —— 类型全对、一次失败弹两条 toast 正是这次的症状。
 *
 * ⚠ 本模块**只管这几条判据**，不管别的 toast：`update-available`（"发现新版本 X"）与
 * `update-downloaded`（"新版本已下载"）的文案在接线处各自成句（要带版本号、要带指引，
 * 而且 downloaded 不分来源都要出一声）。把它们也塞进判据函数会造出**两个 toast 的主人**
 * —— 那正是本模块要消灭的形状，我第一版就差点自己制造一个。
 */

/** 用户手点的那一轮处在哪个阶段；null = 开机那次顺手查（静默档，一声不出）。 */
export type ManualAction = "check" | "download" | null;

/**
 * 失败读数（A-8 的病根）。
 *
 * 前提从 electron-updater 编译产物坐实：`AppUpdater.js:271`（检查）与
 * `:439/:453 → :477`（下载）都是**先 `emit("error")`、再 throw**。所以同一次失败
 * 有两个认领者 —— `error` 监听器与调用方的 `.catch` 各弹一条 toast，用户点一次
 * 「检查更新」、断网时收到两条同名 toast。
 * 收口方式：**失败 toast 与状态读数只有监听器一个主人**；`.catch` 退化成
 * "记一条带 source 的日志 + 吞掉 rejection 防未捕获崩溃"，不再 notify。
 *
 * 第二个症状一起治：上下文从前是个布尔（`manualCheck`），手点检查成功后不清
 * （那是事实：接下来用户要点下载），于是**下载**失败时监听器拿着旧上下文弹
 * "检查更新失败" —— 检查明明成功了，文案在说谎。现在上下文带阶段
 * （见 `advanceStageOnDownload`），`failureOf` 按阶段给读数与消费。
 *
 * `action === null`（开机那次顺手查）保持静默：一声不出、只进状态行 —— 这条规则
 * 从前就有，这里原样搬进来，不改语义。
 *
 * 单主人换来的一个边界，写清楚免得下轮误判成 bug：`AppUpdater.js:451-457` 把
 * `dispatchError` 包在 try 里 —— 监听器链上有人抛时上游只 `_logger.warn`，然后
 * reject 那路被我们的 `.catch` 收成一条日志。这不丢**状态**读数：接线处的监听器
 * 先 `setState` 后 notify，执行到 notify 时状态已经落对了；可能丢的只是那一声
 * toast，而 notify 当前不会抛（Electron `Notification.show()`）。将来若给 toast
 * 加降级路径（比如托盘不可用时改走别处），要知道那个降级抛异常时上游不兜，而
 * `autoUpdater.logger = null` 映射到 NoOpLogger（AppUpdater.js:66 实测）——
 * 那一声 warn 也到不了 shell.log。真要把边界收掉，正确做法是让 toast 自身可观测，
 * 而不是在 reject 那一路重演一次读数（那又回到两个主人）。
 */
export type FailureReport = {
  /** 该不该出 toast（静默档不出）。 */
  shouldNotify: boolean;
  /** 报哪个阶段 —— 只有 shouldNotify 为真时有意义。 */
  stage: "check" | "download";
  /** 这一拍要不要消费掉手点上下文（不消费的话，一个陈旧的上下文会让之后的静默事件也弹窗）。 */
  consumesAction: boolean;
};

export function failureOf(action: ManualAction): FailureReport {
  if (action === null) return { shouldNotify: false, stage: "check", consumesAction: false };
  return { shouldNotify: true, stage: action, consumesAction: true };
}

/** 失败标题按阶段分：从前两种都写"检查更新失败"，下载失败被冒名成检查。 */
export function failureTitle(stage: "check" | "download"): string {
  return stage === "check" ? "检查更新失败" : "下载更新失败";
}

/**
 * 下载已开始 ⇒ 把手点上下文从 check **推进**到 download。
 *
 * 为什么需要这一步：`update-available` 之后上下文**故意不清**（用户接下来要点「下载更新」，
 * 那一轮的成败是他要的答案，而报哪个阶段靠它）。但下载未必是用户点的 ——
 * `autoDownload=true` 时检查成功就直接开始下载，谁都没点过第二下。此时若不推进阶段，
 * 下载失败会拿着旧的 `"check"` 报"检查更新失败"：**检查明明成功了，说谎没治全**。
 *
 * 客观证据是 `download-progress` 事件本身：一旦开始下载，后续失败就属于下载阶段，
 * 无论这一轮是谁发起的。
 *
 * 静默档必须保持静默：`null`（开机顺手查 + autoDownload）不该因为开始下载就变成
 * "用户要答案" —— 那会让自动下载失败弹出打扰人的 toast，而用户从没点过任何东西。
 */
export function advanceStageOnDownload(action: ManualAction): ManualAction {
  return action === "check" ? "download" : action;
}

/**
 * "已是最新"是不是这一轮的终态（A-8 同族的另一半）。
 *
 * 手点检查得到"没有更新"要回执（10-14 那条反馈：点了没反应）；开机那次不该弹。
 * 这是检查的**终态**，所以送达即消费上下文。下载阶段拿到 update-not-available
 * 不是这一拍的终态（那件事不是用户等的答案），null 更不是。
 */
export function isCheckTerminal(action: ManualAction): boolean {
  return action === "check";
}

/**
 * 退出时自动装的交接判据（审查 A-6）。
 *
 * `before-quit` 为了把退出交给安装器调了 `preventDefault()`。可 `doInstall` 的两条
 * 中止路（备份抛错、端口没空出来）从前只 `return` —— 没有任何人再触发一次退出。
 * 用户点「退出」看到的是：一个错误框，然后应用照旧活着，**既没退也没装**；而
 * `installing` 已复位，下一次退出会再走同一条死路（可重复）。
 *
 * 交接成立 ⇔ 开关开着 **且** 有下载好的等着装 **且** 这一轮没在装。
 * 不成立就照常退出 —— 这条同时挡住死循环：`quitAndInstall` 自己会再触发一次
 * `before-quit`，那时 `installing` 已置位 ⇒ 判 false ⇒ 走普通收尾。
 * 中止路上调 `app.quit()` 也不会循环：两条中止路都先 `setState({kind:"error"})`，
 * 而这里的第二条判据（kind 必须是 ready）当场不成立。
 */
export type QuitHandoffInput = {
  autoInstallOnQuit: boolean;
  /** 更新状态机的 kind（只有 "ready" 代表"有下载好的等着装"）。 */
  stateKind: string;
  installing: boolean;
};

export function shouldHandoffQuitToInstall(input: QuitHandoffInput): boolean {
  return input.autoInstallOnQuit && input.stateKind === "ready" && !input.installing;
}

/**
 * 中止安装之后该做什么（审查 A-6 的续 + 本轮备份挪位引入的新分支）。
 *
 * 备份挪到「停库 + 等端口空」之后（用户 2026-11-04 拍板：一致快照优先），于是两条中止路
 * （端口没空出来、备份抛错）**都发生在后端已被停掉之后**。中止后必须分档处理，否则
 * 修一个"回滚快照撕裂"换来一个"后端掉线"：
 *   - **退出触发**（`quitDriven`）：用户那一下是「退出」，装中止了就照常退 —— 交回退出，
 *     后端由 `before-quit` 的普通收尾处理，不在这儿拉（拉了立刻又被 stop 掉，白费）。
 *   - **手点「重启并更新」**（非 quitDriven）：应用要继续活着，可后端已被停 ⇒ 必须拉回来，
 *     否则用户看到"更新中止"对话框关掉后，应用活着但连不上后端。
 * `restartBackend` 走 `backend.ensure()`：它幂等（端口上已是本程序的后端就连它，是别的
 * 程序就换一个空闲口起自己的，不会双起也不会连错），且现在会复位 `quitting`，拉回的后端
 * 不失去崩溃自愈（见 backend.ts::probe）。
 *
 * 判据抽成纯函数是为了能被 node 直测（shell 没有测试框架）—— 这条分错档的后果是
 * "某个档位静默掉线"，typecheck 完全看不出来。
 */
export type AbortFollowUp = "release-quit" | "restart-backend";

export function abortFollowUp(quitDriven: boolean): AbortFollowUp {
  return quitDriven ? "release-quit" : "restart-backend";
}

/**
 * 中止读数的尾巴（对话框文案的最后一句）——与 `abortFollowUp` **同一个决定的另一半**。
 *
 * 为什么也住进判据模块：中止对话框从前那句"退出已交回应用，你刚才那一下「退出」照常生效"
 * 是**无条件**写的，而它只在退出触发那一档是真的；手点那一档应用根本没在退出。挪序之后
 * 两档的行为本就分岔（一个交回退出、一个拉回后端），文案必须跟着同一个 `followUp` 走 ——
 * 行为和读数各有主人、又各说各话，正是 A-8 那族"文案说谎"的形状。
 */
export function abortFollowUpNotice(followUp: AbortFollowUp): string {
  return followUp === "release-quit"
    ? "退出已交回应用，你刚才那一下「退出」照常生效。"
    : "应用继续运行，后端已拉回（这一轮更新中止，数据没动）。";
}

/**
 * 更新通道固定走正式版 feed：beta/预发布入口已退役（2026-12-26 审计）。
 * 常量和接线分开住，node 直测能钉住"没人再把 allowPrerelease 翻回 true"。
 */
export const UPDATER_FEED_CHANNEL = "latest" as const;
export const UPDATER_ALLOW_PRERELEASE = false;

/**
 * 定时检查的合法间隔（分钟）。与 magpie 的设置页同档：30 分钟 / 1 / 6 / 24 小时。
 *
 * 为什么默认 6 小时：本项目一天最多发几个版本，而一次检查要问 GitHub（未登录 60 次/小时
 * 的额度，按 IP 共享）。30 分钟档留给"我刚发了版，想看另一台机器什么时候收到"。
 */
export const UPDATE_CHECK_INTERVALS: readonly number[] = [30, 60, 360, 1440];

/** 白名单收窄：认不出的值（含坏文件里的字符串）一律回 6 小时，与通道枚举同一条纪律。 */
export function normalizeCheckInterval(value: unknown): number {
  return typeof value === "number" && UPDATE_CHECK_INTERVALS.includes(value) ? value : 360;
}

/** 自动下载的日节流窗口：开着的机器一天最多自己下一次（magpie 同款）。 */
export const AUTO_DOWNLOAD_WINDOW_MS = 24 * 60 * 60 * 1000;

/**
 * 下载镜像前缀（magpie 的 `update mirror <prefix>` 同款），空串 = 直连 GitHub。
 *
 * 为什么走 GenericProvider 而不是给 GitHubProvider 换个 host：`setFeedURL({provider:"github",
 * host, protocol})` 看着能覆盖，但 `GitHubProvider.js:26` 的 `computeGithubBasePath` 对任何
 * 非 github.com 的 host 都会拼出 `/api/v3/repos/<owner>/<repo>/releases/latest`（GitHub
 * Enterprise 形状），于是镜像必须同时假冒 GitHub Enterprise 的 API 与 Atom feed —— 一个
 * 只做「转发 Release 资产」的国内镜像根本过不了这一关。
 *
 * 换成 GenericProvider 后形状是纯静态的（`GenericProvider.js` 逐行核过）：
 *   - 清单 = `<prefix>/<channel>.yml`，Windows 无平台后缀（`Provider.js:40` 原话
 *     "for windows we use channel name without platform specifier"），通道固定 latest
 *     （beta 入口已退役）—— 与直连那档完全同一套文件名；
 *   - 安装包 = `<prefix>/` + `latest.yml` 里的 `path`（electron-builder 写进去的就是
 *     `<artifactName>`，仓根 `electron-builder.yml` 的 `artifactName` 保证它与 Release
 *     资产同名）→ `newUrlFromBase(path, baseUrl)` 拼成 `<prefix>/<artifactName>`；
 *   - sha512 仍按清单校验（`Provider.js:127` 起 `resolveFiles` 先拒无校验和的条目）。
 * 所以镜像只要做到「把 Release 的资产原样铺在一个目录下」就行，不需要会讲 GitHub API。
 *
 * 代价如实写：没有 Atom feed 也就没有 Release Notes（`GenericProvider` 不填 releaseName/
 * releaseNotes）。一个装不上更新的机器要 release notes 没有意义，这条换掉 API 兼容。
 *
 * 坏值一律回空串（= 直连）：坏偏好不该让更新彻底不可用，与间隔/通道同一条纪律。
 */
export function normalizeMirror(value: unknown): string {
  if (typeof value !== "string") return "";
  const trimmed = value.trim();
  if (trimmed === "") return "";
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return "";
  }
  // 只收 http(s)：`file:` 会把更新源变成任意本地路径（等于让偏好文件决定装什么）。
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return "";
  // 去掉尾部斜杠，免得拼出 `//latest.yml`。
  return trimmed.replace(/\/+$/, "");
}

/** 镜像下更新器要知道的三件套（拼 feed URL 与日志用）。 */
export type MirrorFeed = { provider: "generic"; url: string } | { provider: "github" };

/**
 * 偏好 → `setFeedURL` 的参数。空镜像返回 github（= 用打包时写进 `app-update.yml` 的
 * owner/repo，与发布链同一个事实面），非空返回 generic。
 */
export function mirrorFeed(mirror: string): MirrorFeed {
  return mirror === "" ? { provider: "github" } : { provider: "generic", url: mirror };
}

export type AutoDownloadInput = {
  autoDownload: boolean;
  /** 状态机已经拿着下载好的包（`ready`）—— 再下一次只是白耗带宽。 */
  alreadyReady: boolean;
  /** 上次**真正开始下载**的时间戳（毫秒）。从没下过是 null。 */
  lastDownloadAt: number | null;
  now: number;
};

/**
 * 自动下载要不要在这一次检查后就开始。
 *
 * 为什么需要节流：`autoDownload` 从前的实现是直接把开关交给 electron-updater，于是
 * **每次**检查发现新版就整包下一次（~281 MB）。一天查 4 次、上游一天发 3 版 = 一天下
 * 三次整包。magpie 的做法是「一天最多自己下一次，中间的检查只显示'有新版'」，这里照抄：
 * 手点「下载更新」**不受**这个窗口限制（用户明确要了），只有自动那一档受限。
 *
 * 时间戳落盘（`update-fetched.json`）：升到新版重启后窗口不该清零，否则"升级当天又下
 * 一次"——那正是节流要防的形状。
 */
export function shouldAutoDownload(input: AutoDownloadInput): boolean {
  if (!input.autoDownload || input.alreadyReady) return false;
  if (input.lastDownloadAt === null) return true;
  return input.now - input.lastDownloadAt >= AUTO_DOWNLOAD_WINDOW_MS;
}
