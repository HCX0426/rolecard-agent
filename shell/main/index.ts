/**
 * rolecard-agent 桌面壳（里程碑 D②，Electron）。
 *
 * 壳只做三件事：**窗口**、**本地后端的进程生命周期**、**原生能力桥**。界面仍是后端托管的
 * 那一份 `frontend/dist` —— 不为壳重写 UI，也不在壳里再存一份，否则"C/S 与 B/S 看到的是
 * 不是同一个东西"会变成下一个要修的架构问题。
 *
 * 本文件负责装配与生命周期：起后端 → 开两扇窗 → 托盘 → 原生桥（点气泡/点通知打开会话）
 * → 退出时回收自己 spawn 的那个进程。
 *
 * 关于"关窗口"的语义（D②-3 定）：**收起而不是退出**。这是一只放在桌面上的宠物，关掉控制台
 * 不该让它消失；真要退出走托盘的「退出」，只有那条路会回收后端进程。
 */
import { BrowserWindow, Notification, app, dialog, globalShortcut, ipcMain, shell } from "electron";
import { appendFileSync, renameSync, rmSync, statSync } from "node:fs";
import path from "node:path";

import {
  Backend,
  consoleUrl,
  consoleUrlAfterBoot,
  endpoint,
  markBackendBoot,
  servingAfterBoot,
  type BackendOptions,
  type Outcome,
} from "./backend";
import { canManageLoginItem, loginItemEnabled, setLoginItemEnabled, startedByLoginItem } from "./autostart";
import { Ollama } from "./ollama";
import { navigationVerdict, windowOpenVerdict } from "./navigation";
import {
  applyPetPrefs,
  createMainWindow,
  createPetWindow,
  movePetBy,
  onPetDockChanged,
  petDragEnded,
  petRetuck,
  petReveal,
  releasePetDock,
  setPetExpanded,
  setPetHitTestArmed,
  setPetHotRects,
  setPetContentRect,
} from "./windows";
import { createTray, type TrayHandle } from "./tray";
import {
  createUpdater,
  runPostInstallCleanup,
  updaterAvailable,
  type Updater,
  type UpdaterPrefs,
} from "./updater";
import { loadPetPrefs, savePetPrefs, type PetPrefs } from "./state";

/** 后端的启动配置：打包态用随包的 `resources/rolecard-backend/`，开发态由 backend.ts
 *  自己从仓库布局推（那里还管 cwd=仓库根）。日志两种形态都落盘 —— 打包态没有终端，
 *  而"进程归属"这类保证的判据就是日志里那一行。 */
function backendOptions(): BackendOptions {
  // log: logLine —— 意外退出/重启退避的决策流水进 shell.log（审计 #1：中途崩溃
  // 从前静默瘫痪到用户重启，连一行"它死了"都没有）。
  const shared = {
    logFile: path.join(app.getPath("userData"), "backend.log"),
    log: logLine,
    // 上次成功用的端口：**两种形态都记**，但只有打包态会真的用到它 —— 开发态的
    // `ROLECARD_API_PORT` / 常驻后端比"上次那格"更该作数（`backend.ts::probe` 的优先级）。
    // 落用户数据目录而不是安装目录：安装目录在别人机器上可能不可写。
    portFile: path.join(app.getPath("userData"), "backend-port.json"),
  };
  if (!app.isPackaged) return shared;
  return {
    ...shared,
    sidecarExe: path.join(process.resourcesPath, "rolecard-backend", "rolecard-backend.exe"),
    cwd: app.getPath("userData"),
  };
}

const backend = new Backend(backendOptions());

/**
 * 壳自己的一行流水，落在与 `backend.log` 同一个目录。
 *
 * 为什么值得有：打包态没有终端，而"这条保证到底兑现了没有"的判据往往就是一句日志 ——
 * 后端那侧早就为此把 stdout 落盘了（`[parent-watch] …`），壳这侧却一直只能靠猜。
 * 最典型的是系统通知：页面决定"这条是真的新到"之后调 `notify`，而**控制台在前台时它是
 * 故意不弹的**（红点就在他眼前，再拍一块 toast 只是噪音）。没有这一行，"没看到 toast"
 * 就永远分不清是"按设计抑制了"、"根本没调到"、还是"Windows 把它吞了"。
 */
const shellLogFile = path.join(app.getPath("userData"), "shell.log");

function logLine(text: string): void {
  try {
    // 轮转与 backend.log 同一尺寸口径（8MB 留一代，`R102-64`）：桌宠长年驻留，
    // 导航放行/吸边/通知每次都写一行，不轮转就是无限长（2026-10-30 审计 #6）。
    try {
      const stat = statSync(shellLogFile);
      if (stat.size > 8 * 1024 * 1024) {
        rmSync(`${shellLogFile}.1`, { force: true });
        renameSync(shellLogFile, `${shellLogFile}.1`);
      }
    } catch {
      /* 文件不存在 = 第一次写，直接追加即可 */
    }
    // 落盘前把换行压成空格（`R102-71`）：`notify 弹出：${title}｜${body}` 那两格来自
    // 页面（角色名可被用户设、消息原文来自模型），都可能含换行 —— 一条消息就能在
    // shell.log 里**伪造出额外的日志行**。压在一行里是这里唯一要的语义：
    // 一行日志 = 一个事件；这个函数是 shell.log 的唯一写入口，收在这里就是全覆盖。
    // 再截一个上限（2026-10-30 安全审计 #7）：`导航被拒：${url}` 里的 url 完全由页面
    // 决定（AI 生成内容能塞超长链接），一条超长行 + 反复触发就能把壳的排障流水刷成
    // 同一条噪音、挤掉真实事件（诊断包也收这份日志）。500 字符够写清任何一条正常事件。
    const oneLine = text.replace(/[\r\n]+/g, " ").slice(0, 500);
    appendFileSync(shellLogFile, `${new Date().toISOString()} ${oneLine}\n`);
  } catch {
    /* 日志写不进去绝不该弄坏功能本身（目录被锁、磁盘满都是这里不该管的事） */
  }
}

/** 本地推理服务的进程（D③-b）。**退出时不跟着壳走**：Ollama 是共用的服务，壳只是替用户
 *  把它拉起来过一次，不该在关掉自己的窗口时把别人正在用的推理也断了。 */
const ollama = new Ollama();

let mainWin: BrowserWindow | null = null;
let petWin: BrowserWindow | null = null;
let tray: TrayHandle | null = null;
let quitting = false;
// 自动更新（设计稿 §3.3）：dev 态是 null，托盘条目随之整条不出现（updaterAvailable 的理由）。
let updater: Updater | null = null;

/** 桌宠偏好的**唯一真相**（自动置顶 / 透明度 / 显示消息内容 / 靠边隐藏，设计稿 §7.2 第 4 条
 *  与 §7.6）。托盘是它唯一的写入口；渲染端只能读，不能写 —— 页面能改"内容画不画"就等于让
 *  后端托管的那个源自己决定隐私开关，而开关的意义恰恰在于它握在用户手里。 */
let petPrefs: PetPrefs = loadPetPrefs();

const prefsText = (): string =>
  `置顶=${petPrefs.alwaysOnTop}｜不透明度=${petPrefs.opacity}｜显示内容=${petPrefs.showContent}` +
  `｜朗读=${petPrefs.voice}｜靠边隐藏=${petPrefs.dockEnabled}${petPrefs.docked ? `(${petPrefs.docked})` : ""}` +
  `｜面板自动收起=${petPrefs.panelAutoHideMs}ms`;

/** 把"窗表现在到底是什么样"记一行。**为什么值得记**：实测构造参数 `alwaysOnTop: true`
 *  和 `setAlwaysOnTop(true)`（默认 floating 档）都没能让窗真的带上 `WS_EX_TOPMOST`
 *  （量到 `0x280000`，缺 `0x8`），只有 `"screen-saver"` 档兑现了 —— 这种"要的是 A、拿到的
 *  是 B"的偏差光看请求值永远发现不了，打包态又没有终端。 */
function logPetWindow(win: BrowserWindow): void {
  logLine(`桌宠窗实际：置顶=${win.isAlwaysOnTop()}｜不透明度=${win.getOpacity()}`);
}

function updatePetPrefs(patch: Partial<PetPrefs>): void {
  petPrefs = { ...petPrefs, ...patch };
  // 关掉「靠边隐藏」时当场滑回贴边：关了却还藏着，等于这个开关只管下一次、不管这一次。
  if (patch.dockEnabled === false) {
    petPrefs = { ...petPrefs, docked: null };
    if (petWin) releasePetDock(petWin);
  }
  savePetPrefs(petPrefs);
  logLine(`桌宠偏好：${prefsText()}`);
  if (!petWin) return; // 桌宠收起时改的是"下次放出时用哪份偏好"，这里没什么可应用的
  applyPetPrefs(petWin, petPrefs);
  logPetWindow(petWin);
  // 「显示消息内容」是页面该画什么：告诉它一次，之后它自己 pull（见 preload）。
  petWin.webContents.send("shell:pet-content-visible", petPrefs.showContent);
  // 语音旗子同一个形状（页面 pull 首值、push 收变更）。两条**各自独立**发：合成一条
  // 会让"只想改语音"的那次也走一遍内容旗子的处理，语义就不再是一对一了。
  petWin.webContents.send("shell:pet-voice", petPrefs.voice);
  // 面板自动收起的秒数：同一个形状（页面 pull 首值、push 收变更）。**壳不计时** ——
  // "指针在不在面板上 / 在不在输入 / 她说不说话"只有页面知道，判据在 `lib/petPanel.ts`。
  petWin.webContents.send("shell:pet-auto-hide", petPrefs.panelAutoHideMs);
}

/** 桌宠/通知要求打开某个会话时，主窗的文档可能还在加载（着陆页→后端地址那次跳转）。
 *  攒一条就够：用户点的是"最新那一条"，第二条会覆盖它，也符合点完之后的预期。 */
let pendingThread: string | null = null;
let consoleReady = false;

// 打包态的 Windows 通知要 AppUserModelID 才不被系统丢弃；那个 ID 必须由安装包注册。
// dev 态故意不设：设一个没注册过的 ID 会让 toast 静默不显示，把"通知有没有写对"变成
// "为什么什么都没弹"。dev 用 Electron 默认的 ID，能正常弹。
if (app.isPackaged) app.setAppUserModelId("com.rolecardagent.desktop");

function report(outcome: Outcome): void {
  switch (outcome.kind) {
    case "already-serving":
      console.log(
        `[shell] ${endpoint().host}:${outcome.port} 上已有本程序的后端（不是本壳起的）→ 直接连它，退出时不动它`,
      );
      break;
    case "spawned":
      console.log(`[shell] 已拉起本地后端（pid ${outcome.pid}，端口 ${outcome.port}），退出时回收`);
      // 换了端口这件事**必须落 shell.log**：打包态没有终端，而"控制台为什么在 8012 上"
      // 只有这一行说得清（着陆页也会显示这个地址，两边对得上才查得动）。
      if (outcome.moved) logLine(outcome.moved);
      break;
    case "failed":
      // 不静默：着陆页会显示"没能启动"，但原因只有这里说得清。
      console.error(`[shell] 拉不起本地后端：${outcome.reason}`);
      logLine(`拉不起本地后端：${outcome.reason}`);
      break;
  }
}

/** 会话 id 是个不透明字符串（后端生成的 `s_…` / uuid，壳不认识它的格式）。
 *  这里只挡住"会让 toast 或窗口管理出洋相"的输入：空、超长、含空白与控制符。 */
function threadIdOf(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const id = value.trim();
  if (!id || id.length > 120 || /[\s\u0000-\u001f]/.test(id)) return null;
  return id;
}

function textOf(value: unknown, max: number): string {
  return typeof value === "string" ? value.trim().slice(0, max) : "";
}

/** 全局热键：唤起/收起控制台。选组合而不是单键，是因为它要能在任何应用头上抢下来而不撞车。 */
const HOTKEY = "CommandOrControl+Alt+R";

function showConsole(): void {
  if (!mainWin) return; // boot 完成之前（第二个实例抢跑）没有窗可显示
  if (mainWin.isMinimized()) mainWin.restore();
  mainWin.show();
  mainWin.focus();
}

/** 热键的动作：看不见就唤出来，正开着（在前台）就收回去。 */
function toggleConsole(): void {
  if (mainWin?.isVisible() && mainWin.isFocused()) mainWin.hide();
  else showConsole();
}

function tellConsole(threadId: string): void {
  if (!mainWin) return;
  if (!consoleReady) {
    pendingThread = threadId;
    return;
  }
  mainWin.webContents.send("shell:open-thread", threadId);
}

/** 把某条主动消息对应的那个会话摊到用户面前（桌宠气泡、系统通知共用这一条路）。 */
function openSession(threadId: string): void {
  showConsole();
  tellConsole(threadId);
}

function notify(title: string, body: string, threadId: string | null): void {
  // 用户正盯着控制台：铃铛红点就在他自己眼前跳，再拍一块系统 toast 只是噪音。
  if (mainWin?.isVisible() && mainWin.isFocused()) {
    logLine(`notify 抑制（控制台在前台）：${title}`);
    return;
  }
  const shot = new Notification({ title, body });
  if (threadId) shot.on("click", () => openSession(threadId));
  shot.show();
  logLine(`notify 弹出：${title}｜${body}｜thread=${threadId ?? "-"}`);
}

/** 托盘那个勾选框能做到的全部：让宠物在桌面上，或者不在。
 *  没有宠物窗时（`ROLECARD_PET=0` 启动）"打开"就是当场创建一扇 —— 勾选框不能是假的。 */
function setPetVisible(visible: boolean): void {
  if (!visible) {
    petWin?.hide();
    return;
  }
  if (!petWin) {
    petWin = createPetWindow(petPrefs); // 它自己在 ready-to-show 上 showInactive
    wireWindow(petWin);
  } else {
    petWin.showInactive();
  }
}

/** 两扇窗共用的接线：收起而非销毁 + 显隐变化要如实反映到托盘勾选 + 导航护栏（`R102-56`）。 */
function wireWindow(win: BrowserWindow): void {
  win.on("close", (event) => {
    if (quitting) return;
    event.preventDefault();
    win.hide();
  });
  win.on("show", () => tray?.refresh());
  win.on("hide", () => tray?.refresh());
  // 导航护栏（`R102-56`）：两扇窗都只该停在后端托管的本地着陆页（`file://`）。页面渲染的是
  // **AI 生成内容**（角色卡是第三方输入），提示注入塞一个 `<a target="_blank">` 或
  // `window.open` 就能把窗导航到远程内容 —— `sandbox: true` 挡得住代码执行，挡不住钓鱼页
  // 与它对后端的"已登录"二次调用。**合法目标不止着陆页**：探活成功后窗要导航去后端那一格
  // （控制台 `http://127.0.0.1:<端口>/`、桌宠同一 origin 的 `#/pet`）—— 批 13 只放 file://
  // 就把这条主路径拦死了（`R102-73`，第二十包装完控制台停在「正在打开控制台…」）。
  // 判据收在 `navigation.ts::navigationVerdict`：file:// 与后端那一个 origin 放行，其余拦。
  // 拦有两种因（远程目标 / 后端地址自己配坏了），日志分开写 —— 打包态没有终端，
  // logLine 是唯一证据，而"有东西想跑掉"与"我配错了"是两件要做不同事的事。
  win.webContents.setWindowOpenHandler(({ url }) => {
    // 判据一处（navigation.ts::windowOpenVerdict）：http/https 交给系统浏览器，其余仍拦。
    // 两支都 return deny —— 应用内**永远不开新窗**，"放出去"指的是外送系统浏览器。
    if (windowOpenVerdict(url) === "open-external") {
      logLine(`外链交系统浏览器：${url}`);
      // openExternal 会拒（系统没配处理 http 的程序）：不接住就是未处理 rejection，
      // 而打包态没有终端 —— 这行日志是"点了却没开"唯一的解释。
      void shell.openExternal(url).catch(() => logLine(`外链打不开：${url}`));
    } else {
      logLine(`导航被拒（新开窗）：${url}`);
    }
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", (event, url) => {
    const verdict = navigationVerdict(url, consoleUrl());
    if (verdict === "allow") {
      // 放行也留一行痕：真机冒烟靠这句判"控制台确实到了后端那一格"。批 13 那版把这条
      // 合法路径当成注入拦掉了（`R102-73`），而拦截有痕、放行无痕 ⇒ 屏幕上只剩一个转圈，
      // 日志里却看不出是护栏自己拦错了。
      logLine(`导航放行（页面跳转）：${url}`);
      return;
    }
    event.preventDefault();
    logLine(
      verdict === "deny-broken-backend"
        ? `导航被拒（后端地址本身解析不了，ROLECARD_BACKEND_URL 配错了？）：${url}`
        : `导航被拒（不是本机控制台 origin）：${url}`,
    );
  });

}

/**
 * IPC 的第一道（A-3，2026-11-04 审计）：sender 必须是应用自己那两扇窗。
 *
 * 页面渲染的是第三方角色卡（AI 生成内容），`sandbox: true` 挡的是 node，挡不住"页面里的
 * 脚本把桥方法挨个调一遍" —— 参数不可信是各 handler 已有的纪律，而**谁在说话**这道从前
 * 只有 `shell:renderer-ready` 有（它那道更严：只认控制台，见那里）。这里把其余 19 条通道
 * 统一收口：mainWin / petWin 的 webContents 才算数，第三方（或已销毁窗口）的一律当没听见
 * —— 返回 undefined 是安全侧的默认：真业务从不会走这条路，缺一拍不构成故障。
 *
 * 形参用结构类型 `{ sender: { id } }` 而不是引 electron 的两个 Event 类型：handle/on 两边
 * 的事件类型不同，但这一道只看 `sender.id`，结构形参两边都收得进，不引类型噪音。 */
function fromOwnWindow(event: { sender: { id: number } }): boolean {
  const id = event.sender.id;
  if (mainWin && !mainWin.isDestroyed() && id === mainWin.webContents.id) return true;
  return Boolean(petWin && !petWin.isDestroyed() && id === petWin.webContents.id);
}

function boot(): void {
  ipcMain.handle("shell:backend-url", (event) => {
    if (!fromOwnWindow(event)) return;
    return consoleUrlAfterBoot();
  });
  ipcMain.handle("shell:backend-reachable", (event) => {
    if (!fromOwnWindow(event)) return;
    return servingAfterBoot();
  });
  // 更新偏好（设置→关于 的更新卡）：读 + 写两条。
  //
  // 为什么要有这条：此前「下载镜像」只能手改 `updater-prefs.json`（托盘菜单承载不了 URL
  // 输入，`type:"input"` 只在 macOS 有效），于是"改镜像"这条路径在本机之外基本走不通 ——
  // 而其他机器上恰恰是最需要它的地方。给了输入框之后还差一半：**页面得能看见改完的
  // 实际值**，否则坏 URL 被悄悄打回直连时用户以为自己已经切到镜像（读数分裂）。
  //
  // 写侧只认白名单键（`setPrefsFromView` 里过滤），且归一化与落盘都走壳里那一份
  // `setPrefs` —— 页面与托盘不各写一套。
  ipcMain.handle("shell:updater-prefs-get", (event) => {
    if (!fromOwnWindow(event)) return;
    if (!updater) return null;
    // 先重读磁盘：用户可能刚在编辑器或托盘里改过，内存副本画出来就是旧值。
    updater.reloadPrefs();
    return updater.prefsView();
  });
  ipcMain.handle("shell:updater-prefs-set", (event, patch: unknown) => {
    if (!fromOwnWindow(event)) return;
    if (!updater) return null;
    return updater.setPrefsFromView(patch as Partial<UpdaterPrefs>);
  });
  ipcMain.handle("shell:open-session", (event, value: unknown) => {
    if (!fromOwnWindow(event)) return;
    const id = threadIdOf(value);
    if (id) openSession(id);
  });
  ipcMain.handle("shell:notify", (event, title: unknown, body: unknown, value: unknown) => {
    if (!fromOwnWindow(event)) return;
    notify(textOf(title, 80), textOf(body, 200), threadIdOf(value));
  });
  // 桌宠悬停展开 / 收起（设计稿 §7.2）。参数只有一个布尔：**几何不让页面报**——
  // 工作区在哪、色片锚在哪个角只有主进程知道，交给后端托管的那个源就等于把"窗口能摆到哪"
  // 交了出去。非布尔一律不动窗（跟 `threadIdOf` / `textOf` 同一套"输入不可信"的写法）。
  ipcMain.handle("shell:pet-expanded", (event, value: unknown) => {
    if (!fromOwnWindow(event)) return;
    if (typeof value !== "boolean" || !petWin) return false;
    setPetExpanded(petWin, value);
    return true;
  });
  // 拖动桌宠：页面只报**增量**（`[dx, dy]`），摆哪、能不能出屏由壳定（`movePetBy`）。
  // 为什么不用 CSS 的 `-webkit-app-region: drag`：见 PetPage 里那段注释 —— 实测拖拽区
  // 会把鼠标事件整个吞掉，悬停展开就没法工作（那篇悬浮球实现说的"drag 与点击冲突"是同一件事）。
  ipcMain.on("shell:pet-drag", (event, value: unknown) => {
    if (!fromOwnWindow(event)) return;
    if (!petWin || !Array.isArray(value) || value.length !== 2) return;
    const [dx, dy] = value;
    if (typeof dx !== "number" || typeof dy !== "number" || !Number.isFinite(dx) || !Number.isFinite(dy)) return;
    movePetBy(petWin, dx, dy);
  });
  // 松手那一刻交给壳判边（§7.6）。**零参数**：吸哪条边、藏多深由壳按当前工作区量，而面板
  // 还摊着时它只记账 —— 真吸发生在面板收起那一瞬（见 windows.ts 的 `petDragEnded`）。
  ipcMain.on("shell:pet-drag-end", (event) => {
    if (!fromOwnWindow(event)) return;
    if (petWin) petDragEnded(petWin);
  });
  // 悬停 = 只把趴着的半只拉出来；离开 = 让它自己趴回去（面板开着时不动）。**零参数**。
  ipcMain.on("shell:pet-reveal", (event) => {
    if (!fromOwnWindow(event)) return;
    if (petWin) petReveal(petWin);
  });
  ipcMain.on("shell:pet-retuck", (event) => {
    if (!fromOwnWindow(event)) return;
    if (petWin) petRetuck(petWin);
  });
  // 桌宠的"只在画了像素的地方吃点击"（「桌宠透明区遮挡点击」）。两条通道：一条开关（这页会不会报），
  // 一条是"哪些矩形有东西"。**坐标与尺寸一概不报进来**的是后者反方向 —— 页面说的只是
  // "我在这儿画了东西"，摆窗的权力全在主进程。非数字 / 越界的矩形在 `setPetHotRects` 里丢掉。
  ipcMain.on("shell:pet-hittest", (event, value: unknown) => {
    if (!fromOwnWindow(event)) return;
    if (petWin && typeof value === "boolean") setPetHitTestArmed(petWin, value);
  });
  ipcMain.on("shell:pet-hot-rects", (event, value: unknown) => {
    if (!fromOwnWindow(event)) return;
    if (petWin) setPetHotRects(petWin, value);
  });
  // 桌宠上报"盒子里哪一块真的有像素"（`[x, y, w, h]`，画布坐标）。**报的仍只是位置**：
  // 壳据此算趴边该推出去多少 —— Live2D 的人物只占画布中间一小块（真机实测 44×166），
  // 按盒子算会把左右各约 58px 的透明边露在屏内 ⇒ 屏幕上零像素，用户看到"桌宠不见了"。
  // 同一份数还用来收窄点击命中区（点她周围的空气不再算点她，2026-11-01 用户报的那条）。
  // 报得不合法一律当没报（`normalizeContentRect` → null ⇒ 落旧常数），页面说错话不该把
  // 桌宠推出屏幕。摆窗的权力照旧一条都不给页面。
  ipcMain.on("shell:pet-content-rect", (event, value: unknown) => {
    if (!fromOwnWindow(event)) return;
    if (!petWin) return;
    setPetContentRect(petWin, value);
    // 留一行读数：内容边界**量不到**时页面报的是空数组，壳会退回"整盒"的旧兜底 ——
    // 那正是"桌宠趴边看不见"复发时唯一能归因的地方（打包态没有终端，日志是唯一出口）。
    logLine(`桌宠内容框上报：${JSON.stringify(value)}`);
  });
  // 桌宠页问"内容该不该画出来"（托盘「显示消息内容」）。**只有读**：写的那一侧只在托盘，
  // 页面能改它就不是隐私开关了，是后端托管的那个源自己把自己藏起来的手势。
  ipcMain.handle("shell:pet-content-visible", (event) => {
    if (!fromOwnWindow(event)) return;
    return petPrefs.showContent;
  });
  // 同一个形状：桌宠页问"朗读开着吗"（托盘「朗读消息」）。读音能不能关**只有用户说了算** ——
  // 页面拿到的是只读值，出声与否的最终裁决仍在页面侧（那还要叠上内容旗子那道闸）。
  ipcMain.handle("shell:pet-voice", (event) => {
    if (!fromOwnWindow(event)) return;
    return petPrefs.voice;
  });
  // 同上：面板自动收起的毫秒数，**只有读**。写入口只在托盘（与隐私旗子同一条理由：
  // 页面能改它，就等于把"这块面板在桌面上摊多久"交回给被画的那块东西自己决定）。
  ipcMain.handle("shell:pet-auto-hide", (event) => {
    if (!fromOwnWindow(event)) return;
    return petPrefs.panelAutoHideMs;
  });
  // 本地推理服务的进程（D③-b）。**三个方法都不收参数**：起停一个本机进程能碰到的东西比
  // 打开一个会话多得多，参数一旦是路径/命令，桥就成了任意执行入口。
  ipcMain.handle("shell:ollama-owner", (event) => {
    if (!fromOwnWindow(event)) return;
    return ollama.owner();
  });
  ipcMain.handle("shell:ollama-start", (event) => {
    if (!fromOwnWindow(event)) return;
    return ollama.start();
  });
  ipcMain.handle("shell:ollama-stop", (event) => {
    if (!fromOwnWindow(event)) return;
    return ollama.stop();
  });
  // 原生目录选择器（D②-6）。**零参数 + 路径由用户在对话框里选**：页面拿不到"指定任意路径"
  // 的能力，所以这条不构成新的口子。取消返回 null，由界面决定什么都不做。
  ipcMain.handle("shell:pick-directory", async (event) => {
    if (!fromOwnWindow(event)) return;
    const owner = BrowserWindow.fromWebContents(event.sender) ?? mainWin ?? undefined;
    const result = owner
      ? await dialog.showOpenDialog(owner, { properties: ["openDirectory", "createDirectory"] })
      : await dialog.showOpenDialog({ properties: ["openDirectory", "createDirectory"] });
    return result.canceled ? null : (result.filePaths[0] ?? null);
  });
  // 渲染端挂了监听才敢投递"要打开的会话"（早于监听 send 就是丢消息）。
  ipcMain.handle("shell:renderer-ready", (event) => {
    if (!mainWin || event.sender.id !== mainWin.webContents.id) return;
    consoleReady = true;
    if (pendingThread) {
      mainWin.webContents.send("shell:open-thread", pendingThread);
      pendingThread = null;
    }
  });

  markBackendBoot(backend.ensure().then(report));

  // 吸边状态一变就落库 + 记一行：判边在主进程（windows.ts），落库在这，两边各管一件事。
  onPetDockChanged((edge) => {
    if (edge === petPrefs.docked) return;
    petPrefs = { ...petPrefs, docked: edge };
    savePetPrefs(petPrefs);
    logLine(`桌宠吸边：${edge ?? "取消"}｜靠边隐藏=${petPrefs.dockEnabled}`);
  });

  // 开机自启带起来的那次启动：只放桌宠，不弹一扇控制台盖住用户刚打开的工作。
  mainWin = createMainWindow({ visible: !startedByLoginItem() });
  wireWindow(mainWin);
  // 真·跨文档跳转（着陆页 → 后端地址，以及后端地址换新地址）期间监听者不存在；
  // 页内 hash 变化（isInPlace）不能清，清了会把正常深链挤掉一次。
  mainWin.webContents.on("did-start-navigation", (_event, _url, isInPlace, isMainFrame) => {
    if (isMainFrame && !isInPlace) consoleReady = false;
  });

  // 自动更新（设计稿 §3.3）：只在打包态装配。顺序承重 —— updater 必须在 createTray **之前**
  // 建好（托盘按值捕获 controls.updater，晚建 = 菜单永远不出更新条目）；check() 却要留到
  // 托盘建好**之后**：checking 状态得有人监听重画，先查后建托盘会让菜单停在谎话上。
  if (updaterAvailable()) {
    // 升级后的临时文件清理（用户 10-13 的规矩）：在 check() 之前跑 —— 它只删
    // "版本 == 当前"的已装完下载，与本次要检查的更新无关，先清后查互不干扰。
    // 放在 updaterAvailable 里：dev 态没有 app-update.yml，也不该去猜缓存目录。
    runPostInstallCleanup(logLine);
    updater = createUpdater({
      log: logLine,
      stopBackend: () => backend.stop(),
      backendPort: () => endpoint().port,
      // 升级中止（备份抛错 / 端口没空出来）之后把后端拉回来 —— 这两条路都在 `stopBackend()`
      // **之后**（备份要拍安静库的快照，见 updater.ts 文件头红线 2/3 的顺序说明），中止时
      // 后端已经停了；手点那一档应用还要继续活着，不拉就是"应用开着却连不上后端"。
      // 不复用 `report()`：它那句 `already-serving` 的措辞（"不是本壳起的"）是给开机那一路
      // 写的，套到这里会把"我自己刚停掉又拉回来"说成别人的进程。`ensure()` 本身幂等，
      // 且现在会复位 `quitting`（backend.ts），拉回来的后端不失去崩溃自愈。
      restartBackend: () => {
        void backend.ensure().then((outcome) => {
          logLine(
            outcome.kind === "failed"
              ? `升级中止后拉回后端失败：${outcome.reason}`
              : `升级中止后拉回后端：${outcome.kind}`,
          );
        });
      },
      // 更新回执**绕过** notify() 里"控制台在前台就抑制"那条：那是防主动开口的噪音；
      // 这里的 toast 是用户自己点「检查更新/下载更新」要的答案，前台更要给。
      notify: (title, body) => {
        new Notification({ title, body }).show();
        logLine(`更新回执弹出：${title}｜${body}`);
      },
    });
  }

  tray = createTray({
    showConsole,
    petVisible: () => Boolean(petWin && petWin.isVisible()),
    setPetVisible,
    petPrefs: () => petPrefs,
    setPetPrefs: updatePetPrefs,
    canAutostart: canManageLoginItem,
    autostartEnabled: loginItemEnabled,
    setAutostart: setLoginItemEnabled,
    updater,
    // 托盘设置类条目的结果播报：与更新回执**同一条通道**（本仓唯一有真机显示证据的），
    // 也刻意绕开 notify() 的"前台就抑制" —— 这条是用户自己刚做的动作，前台更要给。
    notifyResult: (title, body) => {
      new Notification({ title, body }).show();
      logLine(`设置回执弹出：${title}｜${body}`);
    },
  });

  if (updater) {
    updater.onStateChange(() => tray?.refresh());
    // 开机检查由 `checkOnStartup` 偏好管（默认开）：它只是发一个只读请求，不惊动用户，
    // 有新版就亮托盘状态行。关掉它之后托盘的「检查更新」入口照在 —— 开关关掉的是
    // "自动"，不是"能查"。
    if (updater.prefs().checkOnStartup) updater.check("startup");
    // 定时检查（间隔 `checkIntervalMinutes`，默认 6 小时）：应用挂在托盘里几天不重启是常态，
    // 只有开机检查的机器永远收不到"这中间发的那版"。这一条也只发只读请求，与开机检查同档。
    updater.startPeriodicCheck();
  }

  // 全局热键：唤起/收起控制台。刻意不做"让角色开口"那种触发 —— 但**理由不是鉴权**（原先
  // 这里写的"那是要过 operator 鉴权的动作，而那个鉴权还不存在"两处都不成立，09-26 核对）：
  // operator 分族 09-21 就闭环了（`api/access.py` + `ROLE_OPERATOR`），而热键这条链是从
  // 127.0.0.1 发起的 —— `allowed()` 对**本机来源永远放行**，压根拦不住它；收件箱与
  // `/api/chat` 本身也都是使用者档，没有一条"现在就说"的操作员端点存在。
  // 真正的理由是产品侧的：主动开口由五个由头 + 防重复闸门 + 冷却共同决定（`core/anti_repeat.py`），
  // 一个"现在就说"的键等于绕过那一层，落下来的正是它要防的复读连击；而这一次生成本地要
  // 十几到一百几十秒，按下去时壳里还没有能显示它的窗口。想让她说话，桌宠面板的输入框就是那条路。
  // 注册失败（键被别的程序占了）只说一声，不影响启动。
  const registered = globalShortcut.register(HOTKEY, toggleConsole);
  if (!registered) console.warn(`[shell] 全局热键 ${HOTKEY} 被占用，注册失败（其余功能不受影响）`);

  // 桌宠是"能不能不看我"的开关：默认开，ROLECARD_PET=0 关掉（不为此加设置界面）。
  logLine(`桌宠偏好（本次启动读到）：${prefsText()}`);
  if (process.env.ROLECARD_PET !== "0") setPetVisible(true);
  // 上屏之后再量一次实际状态。听 `ready-to-show` 而不是 `show`：`showInactive()` 是在
  // 那个 handler **里面**同步发出 "show" 的，听 "show" 会量在 `applyPetPrefs` 之前
  // （第一版就是这么错的，日志里写下"实际：置顶=false"而偏好明明是 true）。
  // 注册顺序保证这条跑在 `createPetWindow` 里那条之后 —— 同一个事件，后注册的后触发。
  petWin?.once("ready-to-show", () => petWin && logPetWindow(petWin));
}

// 单实例：第二个实例直接退出（它没有自己的后端可管，留着只会两个壳抢同一个端口）。
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => showConsole());

  void app.whenReady().then(boot);

  app.on("window-all-closed", () => {
    // 关窗口是"收起"，所以这条只在真正退出之后到达；留着当兜底，别让壳变成没有窗也没有
    // 退出入口的僵尸。托盘的「退出」才是用户那侧唯一的退出入口。
    app.quit();
  });

  app.on("will-quit", () => globalShortcut.unregisterAll());

  app.on("before-quit", (event) => {
    // 「退出时自动装」开着且有已下载好的更新：这一轮退出交给安装器，不让它走普通 quit。
    // preventDefault 之后 doInstall 照常跑备份 + 等后端退干净（红线 2/3 不被开关绕过），
    // 最后 quitAndInstall 自己会再触发一次 before-quit —— 那时 installing 已置位，
    // onQuitAttempt 返回 false，走下面的普通收尾。
    if (updater?.onQuitAttempt()) {
      event.preventDefault();
      return;
    }
    quitting = true;
    backend.stop();
  });
}
