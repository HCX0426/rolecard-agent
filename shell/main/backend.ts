/**
 * 本地后端进程的生命周期归属。
 *
 * 一条不可让的规矩：**只动本壳 spawn 出来的那个进程**。端口上已经是本程序自己的后端时，
 * 壳连它、用它，退出时**不碰它** —— 用户手动开的实例被壳杀掉，是我们赔不起的事故。
 *
 * 硬杀/崩溃那条路不靠这里：后端自己有父进程看门狗（`core/parent_watch.py`，
 * 靠下面注入的 `ROLECARD_PARENT_PID`），壳没机会执行清理时它自己走。
 */
import { spawn, type ChildProcess } from "node:child_process";
import {
  createWriteStream,
  existsSync,
  readFileSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { createConnection, createServer } from "node:net";
import path from "node:path";

/** 首选的端口：`run_api.py` 与开发期那几条脚本默认也在这儿。**它只是首选，不是事实**。 */
export const DEFAULT_PORT = 8000;

/** 首选端口被占时往上找几个。50 个足够越过"某人一口气开了十来个服务"这种形状；
 *  找满还不空就退回首选端口，让后端的 bind 失败出声（而不是在 8000–8050 之间无尽头地跳）。 */
const PORT_SCAN_SPAN = 50;

function envPort(): number {
  const raw = process.env.ROLECARD_API_PORT;
  const port = raw ? Number.parseInt(raw, 10) : NaN;
  return Number.isFinite(port) && port > 0 ? port : DEFAULT_PORT;
}

/**
 * 本壳实际要用的端口 —— **唯一事实源**。
 *
 * 从前这里是"永远 8000"（注释自称"开发期固定端口是团队约定"）。那条约定在装机版上是错的：
 * 别人机器上的 8000 被占是常事，而"被占"在这里会被当成"后端已经在跑了"，壳于是连上一个
 * 陌生服务，着陆页探活全绿、界面却打不开。现在换成三步：显式配置 → 上次成功的端口 →
 * 从首选往上找第一个空闲的，实际值记在这里，`endpoint()` / `consoleUrl()` / 子进程的
 * `RUN_API_PORT` / updater 全读它。`probe()` 成功一次之后端口不再变，那些读点不会中途换数。
 */
let activePort = envPort();

export function endpoint(): { host: string; port: number } {
  return { host: "127.0.0.1", port: activePort };
}

/**
 * 控制台地址：着陆页探活成功后跳这里，同时是导航护栏认的那一个 origin。
 * 界面由后端托管，所以壳里不复制一份 dist。
 */
export function consoleUrl(): string {
  return normalizeConsoleUrl(process.env.ROLECARD_BACKEND_URL, endpoint().host, endpoint().port);
}

/**
 * 把操作员写的 `ROLECARD_BACKEND_URL` 归一成一个**能解析的绝对 URL**。
 *
 * 为什么需要（2026-11-03 实测，不是推演）：`127.0.0.1:8000` 这种不带 scheme 的写法最自然
 * （`docs/开发流程.md`「桌宠壳怎么跑」的环境变量表就写着"连哪个端口 / 控制台地址"），而浏览器把它当**相对路径**
 * 解 —— 着陆页是 `file://` 页面，实测：
 *
 *     new URL("127.0.0.1:8000/", "file:///C:/x/index.html")
 *       -> file:///C:/x/127.0.0.1:8000/        origin = null
 *
 * 护栏**放行**（它看到的前缀是 `file://`），然后 `ERR_FILE_NOT_FOUND`：控制台永远打不开，
 * 界面停在「正在打开控制台…」。这个形状与 `R102-73` 那次"护栏把自己的终态拦了"看着一样、
 * 根因相反（那次是 deny，这次是 allow 到一个不存在的文件），所以先从真 URL 上量出来再动手。
 *
 * 只做机械补全，**不替操作员猜别的**：补完仍解析不出（实测 `"not a url"` →
 * `http://not a url` 会让 `new URL` 抛；注意 `"中文"` 反而**能**解析成 punycode，
 * 所以我没有拿它当例子 —— 这行注释里的每个形状都是量出来的）就照原样交出去，
 * 让着陆页那条 60s 超时的诊断文案出声（它列了 `ROLECARD_BACKEND_CMD` / `ROLECARD_PYTHON`
 * 等排查方向）—— 静默改回默认值会把"我配错了"变成"它自己连不上"，更难查。

 */
export function normalizeConsoleUrl(
  raw: string | undefined,
  host: string,
  port: number,
): string {
  const text = (raw ?? "").trim();
  let candidate: string;
  if (!text) {
    candidate = `http://${host}:${port}`;
  } else if (/^[a-z][a-z0-9+.-]*:\/\//i.test(text)) {
    // 已带 scheme ⇒ 原样：操作员显式写的优先（包括 https）。
    candidate = text;
  } else {
    // 没写 scheme：按 http:// 补（`//host:port` 那种协议相对写法也走这一路）。
    candidate = `http://${text.replace(/^\/+/, "")}`;
  }
  // **一律去掉尾斜杠**（2026-11-04 现测，不是口味）：唯一的消费方 `shell/web/index.html:131`
  // 拼的是 `${base}/` 与 `${base}/#/pet` —— base 带斜杠就跳成 `http://host//`。
  // 后端那侧救不了：界面是 `app.mount("/", StaticFiles(...))`（`api/main.py:490`），
  // StaticFiles 不把 `//` 规范化成 `/`，那就是一个真 404。
  // 护栏不受这一步影响：`new URL` 对带/不带尾斜杠给**同一个 origin**（实测
  // `http://127.0.0.1:8000` 与 `http://127.0.0.1:8000/` 的 origin 都是
  // `http://127.0.0.1:8000`），所以去掉斜杠只为导航正确，不改变放行判据。
  // 只在末尾是斜杠时去（`https://host/base/` → `https://host/base`），不碰路径中段。
  return candidate.replace(/\/+$/, "");
}



/** 端口上有人应答吗。只做 TCP 层判定 —— 着陆页还要发真请求，两者语义不同。 */
export function serving(timeoutMs = 300): Promise<boolean> {
  return portBusy(activePort, timeoutMs);
}

/**
 * 首次 `ensure()` 落定的 promise —— **回答"控制台在哪 / 后端在不在"之前必须等它**。
 *
 * 2026-12-26 真机：GAF 占着 8000，`probe()` 正把后端改到 8001；着陆页却先拿到默认 8000
 * 并缓存下来，探活又把占着 8000 的 GAF 当真（TCP 能连上）⇒ 跳转时护栏按 8001 判
 * "不是本机控制台 origin"拒绝，界面永远停在「已连接，正在打开控制台…」。更坏的一档是
 * 护栏还没来得及切到 8001 就直接放行到别人的页面。所以两个 IPC 入口都要先过这道闸。
 */
let backendBoot: Promise<unknown> = Promise.resolve();

/** 登记第一次 `ensure()`：在它完成前，控制台地址与探活都没有可信答案。 */
export function markBackendBoot(promise: Promise<unknown>): void {
  backendBoot = promise;
}

/** 等端口落定后再读控制台地址（`shell:backend-url` 走这一条）。 */
export async function consoleUrlAfterBoot(): Promise<string> {
  await backendBoot;
  return consoleUrl();
}

/** 等端口落定后再做 TCP 探活（`shell:backend-reachable` 走这一条）。 */
export async function servingAfterBoot(): Promise<boolean> {
  await backendBoot;
  return serving();
}

function portBusy(port: number, timeoutMs = 300): Promise<boolean> {
  return new Promise((resolve) => {
    const socket = createConnection({ host: "127.0.0.1", port });
    const done = (value: boolean) => {
      socket.destroy();
      resolve(value);
    };
    socket.setTimeout(timeoutMs);
    socket.once("connect", () => done(true));
    socket.once("timeout", () => done(false));
    socket.once("error", () => done(false));
  });
}

/** 这个端口上答的**是不是本程序的后端**：问一次免鉴权的 `/api/health`，看 `status` 是不是 `ok`。
 *  只回 200 不够（任何网页服务都可能 200），只连得上更不够。超时压得很短 —— 探活串在启动路上。 */
async function ours(port: number, timeoutMs = 1500): Promise<boolean> {
  try {
    const res = await fetch(`http://127.0.0.1:${port}/api/health`, {
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!res.ok) return false;
    const body = (await res.json()) as { status?: unknown };
    return body.status === "ok";
  } catch {
    // 连不上 / 不是 JSON / 超时：都归"不是我们的"
    return false;
  }
}

/** 试绑一下这个端口：能绑 = 空着（绑完立刻放）。比"先连一下看有没有人答"可靠 ——
 *  连接判定看不见防火墙/保留端口那一类失败，而它们恰恰会让子进程 bind 不上。 */
function canBind(port: number): Promise<boolean> {
  return new Promise((resolve) => {
    const server = createServer();
    server.once("error", () => resolve(false));
    server.listen(port, "127.0.0.1", () => {
      server.close(() => resolve(true));
    });
  });
}

export type Probe = {
  /** 探完之后实际用的端口（`endpoint().port` 读的就是它）。 */
  port: number;
  /** 本壳 spawn 之前端口上就已有**本程序**的后端 ⇒ 连它、退出时不动它。 */
  already: boolean;
  /** 首选端口被占、改用了别的端口时的解释（要落日志、要能看见）；没换端口就是 null。 */
  moved: string | null;
};

/** 上次成功用的端口（壳指过来的那份小 JSON；没有 / 坏了 / 形状不对都当"没记过"）。 */
function rememberedPort(file: string | undefined): number | null {
  if (!file || !existsSync(file)) return null;
  try {
    const raw = JSON.parse(readFileSync(file, "utf8")) as { port?: unknown };
    const port = typeof raw.port === "number" ? raw.port : NaN;
    return Number.isInteger(port) && port > 0 && port < 65536 ? port : null;
  } catch {
    // 写了一半 / 被别的东西占了名字：当没记过，下次成功时会重写
    return null;
  }
}

/** 记下这次真正用上的端口。写不进去只记一行 —— 记不住端口是"下次多跳一格"，不是故障。 */
function rememberPort(file: string | undefined, port: number, log?: (line: string) => void): void {
  if (!file) return;
  try {
    writeFileSync(file, `${JSON.stringify({ port })}\n`, "utf8");
  } catch (error) {
    log?.(`[shell] 端口记不下来（${file}）：${String(error).slice(0, 120)}`);
  }
}

/**
 * 定端口（`ensure()` 的第一步，`Backend` 之外不调）。
 *
 * 三步，顺序就是优先级：
 *   ① `ROLECARD_API_PORT` 显式给了：**照它用**，壳不另找 —— 只在它被占时把话说明白。
 *      显式配置的人要的是"就这个口"，替他换掉比连不上更难查。
 *   ② 端口上已经有本程序的后端（`/api/health` 认得出）：直接用它，不管它是哪儿来的 ——
 *      开发态那条"先起后端、再起壳"就是靠这条成立的，壳不该再 spawn 第二个。
 *   ③ 从首选往上找第一个空着的端口。被占用的是**别的程序**，不去连它。
 */
async function probe(
  options: BackendOptions,
): Promise<Probe> {
  const log = options.log;
  const saved = rememberedPort(options.portFile);
  if (process.env.ROLECARD_API_PORT) {
    const wanted = envPort();
    activePort = wanted;
    const already = await ours(wanted);
    if (!already && (await portBusy(wanted))) {
      log?.(
        `[shell] ROLECARD_API_PORT=${wanted} 上答的不是本程序的后端（/api/health 不对）——` +
          `不换端口、也不连它；后端起不来时换一个 ROLECARD_API_PORT 再来`,
      );
    }
    return { port: wanted, already, moved: null };
  }

  // 记下的端口只是**候选**：它可能早被别的程序拿走了，所以照样要试绑。
  const wanted = [
    ...new Set([saved, DEFAULT_PORT].filter((port): port is number => port !== null && port > 0)),
  ];
  const scan = Array.from({ length: PORT_SCAN_SPAN }, (_, i) => DEFAULT_PORT + i + 1);
  let skipped: number[] = [];
  for (const port of [...wanted, ...scan]) {
    if (await canBind(port)) {
      const moved =
        skipped.length > 0
          ? `端口 ${skipped.join("、")} 被别的程序占着，后端改用 ${port}`
          : null;
      activePort = port;
      if (moved) log?.(`[shell] ${moved}`);
      return { port, already: false, moved };
    }
    if (await ours(port)) {
      // 本程序自己的后端已经在跑（用户手起的那份，或开发态的常驻后端）：连它、不动它。
      // 壳从不起第二个 —— 两份后端共用一个库比连不上更糟。
      activePort = port;
      return { port, already: true, moved: null };
    }
    skipped = [...skipped, port];
  }
  // 整段都不空：回到首选端口，让子进程 bind 失败并把原因写进 backend.log（不无限往上找）。
  activePort = DEFAULT_PORT;
  log?.(
    `[shell] 端口 ${DEFAULT_PORT}–${DEFAULT_PORT + PORT_SCAN_SPAN} 都不空，仍按 ${DEFAULT_PORT} 起；` +
      `起不来的原因在 backend.log`,
  );
  return { port: DEFAULT_PORT, already: false, moved: null };
}

/**
 * 仓库根：开发态由编译产物位置（`shell/out/main/backend.js`）往上三级推。
 * 打包态没有仓库根 —— 后端是 `resources/rolecard-backend/` 里那个自包含可执行文件，
 * 由 index.ts 通过 `sidecarExe` 传进来。
 */
function repoRoot(): string {
  return path.resolve(__dirname, "..", "..", "..");
}

/** `ROLECARD_BACKEND_CMD` 的解析：支持引号，因为打包后的安装路径**一定**带空格
 *  （`C:\Program Files\...`），按空白裸切会把可执行文件切成两半。 */
function splitCommand(line: string): string[] {
  const out: string[] = [];
  const pattern = /"([^"]*)"|(\S+)/g;
  let match: RegExpExecArray | null = pattern.exec(line);
  while (match) {
    out.push(match[1] ?? match[2] ?? "");
    match = pattern.exec(line);
  }
  return out;
}

export type BackendOptions = {
  /** 打包形态：随包后端的绝对路径（`resources/rolecard-backend/rolecard-backend.exe`）。 */
  sidecarExe?: string;
  /** 后端 stdout/stderr 的落盘位置（打包态唯一可查的日志）。 */
  logFile?: string;
  /** 打包态给后端的 cwd：用户数据目录，保证可写（安装目录不保证）。 */
  cwd?: string;
  /** 意外退出/重启决策的对外留痕（壳传 logLine 进来落 shell.log；不传就只打控制台）。 */
  log?: (line: string) => void;
  /** 上次成功用的端口记在这个文件里（壳传用户数据目录下的一份小 JSON）。
   *  不传 = 不记忆：开发态每次从 8000 找起，免得开发机被一份陈旧记录带跑。 */
  portFile?: string;
};

function backendCommand(
  options: BackendOptions,
): { program: string; args: string[]; cwd?: string } | null {
  const whole = process.env.ROLECARD_BACKEND_CMD?.trim();
  if (whole) {
    const [program, ...args] = splitCommand(whole);
    if (program && existsSync(program)) return { program, args };
    // 显式给了却指不到文件：不静默回落到开发态，否则"装了包却在跑仓库 venv"这种
    // 状态最难查。
    if (program) {
      console.error(`[shell] ROLECARD_BACKEND_CMD 指向的程序不存在：${program}`);
      return null;
    }
  }
  if (options.sidecarExe) {
    if (!existsSync(options.sidecarExe)) {
      console.error(`[shell] 随包后端不在预期位置：${options.sidecarExe}`);
      return null;
    }
    return { program: options.sidecarExe, args: [] };
  }
  const root = repoRoot();
  const python =
    process.env.ROLECARD_PYTHON ?? path.join(root, ".venv", "Scripts", "python.exe");
  const script = process.env.ROLECARD_API_SCRIPT ?? path.join(root, "scripts", "run_api.py");
  if (!existsSync(python) || !existsSync(script)) return null;
  return { program: python, args: [script], cwd: root };
}

export type Outcome =
  /** `moved`：这次换了端口时那句人话（没换就是 null）。调用方要落日志、要让界面看得见。 */
  | { kind: "already-serving"; port: number; moved: string | null }
  | { kind: "spawned"; pid: number; port: number; moved: string | null }
  | { kind: "failed"; reason: string };

export class Backend {
  private child: ChildProcess | null = null;
  // -- 意外死亡的重启退避（2026-10-30 审计 #1：echoToConsole 那条轮转注释宣称的
  //    "崩溃后壳拉起后端"此前从未实现 —— 中途崩溃=控制台与桌宠静默瘫痪到用户重启）。
  private respawnTimer: ReturnType<typeof setTimeout> | null = null;
  private respawnAttempts = 0;
  private quitting = false;
  private spawnedAt = 0;

  /**
   * @param options.sidecarExe 打包形态下随包后端的绝对路径（开发态不传）
   * @param options.logFile    把后端的 stdout/stderr 落到文件：打包态没有终端，
   *   而"进程归属"这类保证的**判据就是日志里那一行**（`[parent-watch] …`），
   *   没有可查的日志，等于那条保证无法被验证。
   */
  constructor(
    private readonly options: BackendOptions & { logFile?: string } = {},
  ) {}

  /** 端口空着就拉起后端；已是本程序的后端就直接连。不等就绪 —— 着陆页自己重试。 */
  async ensure(): Promise<Outcome> {
    // `ensure()` 的语义是"我此刻要有一个后端在跑" ⇒ 复位 `stop()` 留下的我方回收旗子。
    // 不复位的话，被 `stopBackend()` 停掉、随后升级中止又拉回来的那个后端会带着
    // `quitting=true` 出生：它的 `exit` 事件被 `scheduleRespawn` 第一行短路，
    // "崩了不会自愈"的裸奔进程 = 把一次临时中止换来一个更糟的长期状态。
    // 开机启动与开发态启动重试循环里 quitting 本就是 false，这句是 no-op。
    this.quitting = false;
    // 端口在这里定，**不是**在模块加载时定：`probe()` 要试绑、要问 /api/health，
    // 而这两件事只有到了真要起后端那一刻才有意义（托盘/更新器可能在更早的地方问地址）。
    const picked = await probe(this.options);
    if (picked.already) return { kind: "already-serving", port: picked.port, moved: null };
    const command = backendCommand(this.options);
    if (!command) {
      return {
        kind: "failed",
        reason:
          "找不到本地后端的启动命令：设 ROLECARD_BACKEND_CMD（整条命令，路径带空格要加引号）或 " +
          "ROLECARD_PYTHON + ROLECARD_API_SCRIPT（开发态用仓库 .venv + scripts/run_api.py）",
      };
    }
    const child = spawn(command.program, command.args, {
      // 开发态按仓库根（后端里的相对路径 data/、frontend/dist 都按它写）；打包态
      // 一律按用户数据目录：安装目录可能不可写，任何残留的相对写都不该落进 Program Files。
      cwd: command.cwd ?? this.options.cwd,
      detached: false,
      windowsHide: true, // 不给桌宠旁边开一个黑框
      stdio: ["ignore", "pipe", "pipe"],
      env: {
        ...process.env,
        // 端口必须**同时**告诉子进程：run_api.py 认的是它自己的 RUN_API_PORT。
        // 不设就是"后端起在 8000、壳在探 8011"这种谁都没错却连不上的事故。
        // 读的是 `endpoint()`：`probe()` 刚写好的那个实际端口，壳与后端只有这一个数。
        RUN_API_PORT: String(endpoint().port),
        // 父进程看门狗的输入：壳被硬杀/崩溃时后端自己走（见本文件顶部注释）。
        ROLECARD_PARENT_PID: String(process.pid),
      },
    });
    if (!child.pid) {
      return { kind: "failed", reason: `启动 ${command.program} 失败：拿不到 pid` };
    }
    // spawn 本体的异步失败（EACCES/ENOEXEC/路径被锁）从前没有监听 —— 会以 unhandled
    // `error` event 的形式炸掉主进程，而调用侧的 try/catch 根本兜不到它（审计 #5）。
    child.on("error", (err: Error) => {
      this.options.log?.(`[shell] 后端进程错误：${err.message}`);
    });
    // 意外退出 → 按退避拉回。退出事件在 stop()（我方回收）时也发 —— 那时不重启。
    child.on("exit", (code, signal) => {
      // **只处理"仍是当前那个子进程"的退出**（identity guard）。2026-11-04 改升级中止路时
      // 读时序**推演**出的洞（不是线上观测到的事故）：`stopBackend()` 之后 `restartBackend()`
      // 走 `ensure()` 会把 `quitting` 复位并 spawn 新子进程，而端口是通过"连接被拒"探到空的
      // —— 那可以早于旧子进程 Node 侧 `exit` 回调（libuv 把它排在后续事件轮），于是迟到的
      // handler 可能在新子进程已就位之后才跑。从前这里无条件 `this.child = null`，那个迟到的 handler 会把**新**子进程的引用抹掉
      // （下次退出 `stop()` 看到 null 就不 taskkill ⇒ 孤儿后端活过退出），或走进
      // `scheduleRespawn` 误拉第三个。旧子进程被我们主动杀掉的退出不该碰当前状态：
      // `this.child !== child` 就是"这个 handler 说的已经不是现在这个后端了"，直接 return。
      // 崩溃自愈那条路不受影响：崩溃时 `this.child === child`（还是当前那个），照常往下走。
      if (this.child !== child) return;
      const ranMs = Date.now() - this.spawnedAt;
      // 稳跑满一分钟才把退避清零：否则"起 5 秒崩一次"会永远卡在最长退避上。
      if (ranMs > 60_000) this.respawnAttempts = 0;
      this.child = null;
      if (this.quitting) return;
      this.options.log?.(
        `[shell] 后端进程退出：code=${String(code)} signal=${String(signal)}（稳跑 ${Math.round(ranMs / 1000)}s）`,
      );
      this.scheduleRespawn();
    });
    this.echoToConsole(child);
    this.spawnedAt = Date.now();
    this.child = child;
    // 只记 spawn 成功的那个端口：连上别人（已是本程序）的那份不归本壳管，
    // 下次启动它要是没了，我们不该被一份"上次连的是 8012"的记录带偏。
    rememberPort(this.options.portFile, picked.port, this.options.log);
    return { kind: "spawned", pid: child.pid, port: picked.port, moved: picked.moved };
  }

  /** 崩溃后按指数退避把后端拉回来：1s/2s/4s… 封顶 30s，连续 8 次不成就认输
   *  （留一句可操作的日志，别让退避循环永远空转）。进程稳跑满 60 秒视为稳定、清零。 */
  private scheduleRespawn(): void {
    if (this.quitting || this.respawnTimer) return;
    if (this.respawnAttempts >= 8) {
      this.options.log?.(
        "[shell] 后端连续 8 次拉回失败，停止自动重启 —— 查看 backend.log 后从托盘重启应用",
      );
      return;
    }
    const delay = Math.min(1000 * 2 ** this.respawnAttempts, 30_000);
    this.respawnAttempts += 1;
    const attempts = this.respawnAttempts;
    this.options.log?.(`[shell] 后端意外退出 —— ${delay}ms 后第 ${attempts} 次拉回`);
    this.respawnTimer = setTimeout(() => {
      this.respawnTimer = null;
      void this.ensure().then((outcome) => {
        if (outcome.kind === "failed") {
          this.options.log?.(`[shell] 第 ${attempts} 次拉回失败：${outcome.reason}`);
          this.scheduleRespawn();
        } else {
          this.respawnAttempts = 0; // spawned 或 already-serving 都算回到稳态
        }
      });
    }, delay);
    this.respawnTimer.unref?.(); // 退避计时器不该挡住壳自己的退出
  }

  /** 后端的输出既要在壳的终端里看得见（开发态），也要落盘（打包态唯一可查的地方）。 */
  private echoToConsole(child: ChildProcess): void {
    const streams = [child.stdout, child.stderr].filter(
      (stream): stream is NonNullable<typeof stream> => Boolean(stream),
    );
    for (const stream of streams) {
      stream.setEncoding("utf8");
      stream.on("data", (chunk: string) => process.stdout.write(chunk));
    }
    const logPath = this.options.logFile;
    if (!logPath) return;
    let sink: ReturnType<typeof createWriteStream>;
    try {
      // 追加 + 8MB 轮转留一代（`R102-64`）：旧的"每次启动覆盖"会在崩溃后壳拉起后端的
      // 那一刻把崩溃现场日志整份抹掉 —— 抹掉的恰恰是最想看的东西。留 `.1` 一代与
      // `base/observability.py` 的 LocalTracer 同一尺寸口径，日志也不会无限长。
      try {
        const stat = statSync(logPath);
        if (stat.size > 8 * 1024 * 1024) {
          rmSync(`${logPath}.1`, { force: true });
          renameSync(logPath, `${logPath}.1`);
        }
      } catch {
        // 文件不存在 = 第一次启动，直接追加即可
      }
      sink = createWriteStream(logPath, { flags: "a" });
    } catch (error) {
      console.warn(`[shell] 后端日志落不了盘：${String(error)}`);
      return;
    }
    // 写失败的异步错误同理（磁盘满/文件被锁）：没有监听就是主进程未捕获异常（审计 #5）。
    sink.on("error", (err: Error) => {
      console.warn(`[shell] 后端日志写入失败：${err.message}`);
    });
    // end:false：两条流共用一个文件，任一条结束都不该关掉它（关掉另一条就写不进去了）。
    for (const stream of streams) stream.pipe(sink, { end: false });
  }

  /** 退出时回收：连子进程树一起（杀父不杀子会留下孤儿占着端口，下次启动就变谜）。 */
  stop(): void {
    this.quitting = true; // 我方回收：exit 事件不许触发重启退避
    if (this.respawnTimer) {
      clearTimeout(this.respawnTimer);
      this.respawnTimer = null;
    }
    const child = this.child;
    this.child = null;
    if (!child?.pid) return;
    if (process.platform === "win32") {
      spawn("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
      return;
    }
    child.kill("SIGTERM");
  }
}
