/**
 * 升级前数据根解析与整目录快照（不 import electron，node 直测）。
 *
 * 为什么不能只认默认 `%LOCALAPPDATA%\rolecard-agent`：安装态支持环境变量 / 安装态
 * `rolecard-agent.env` 里的 `DATA_ROOT` 把后端数据根整体搬走（见 base/paths.py 与
 * scripts/run_api.py）。只快照默认根，轻则漏掉真实数据，重则把"默认根不存在"当成
 * "没数据可备份"而继续安装 —— 升级一旦迁移了库，用户就没有回滚路径。
 *
 * 解析顺序按"最接近正在运行的后端"排：
 *   1. 后端 `/api/health` 报出的 `data_root`（进程自己说的实际根，含 `.env` 覆盖）；
 *   2. 壳进程继承的 `DATA_ROOT`（壳 spawn 后端时透传，健康探活失败时仍可判）；
 *   3. 安装态 `%LOCALAPPDATA%\rolecard-agent.env` 的 `DATA_ROOT`；
 *   4. 默认 `%LOCALAPPDATA%\rolecard-agent`。
 * 任一路径一旦选出就必须是现存目录；解析不到或目录不存在一律抛错，调用方必须中止更新。
 */
import {
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  statSync,
} from "node:fs";
import os from "node:os";
import path from "node:path";

import { snapshotsToEvict } from "./updateCacheCleanup";

const APP_NAME = "rolecard-agent";
/** 数据根的备份保留份数：只留最近 N 份，装十次不会攒出十份几百 MB 的快照。 */
const BACKUP_KEEP = 2;

/**
 * 快照目录的**总体积**预算（R1031-29，2026-10-31）：份数闸拦不住"单份 8 GB"的数据根
 * —— 2 份就是 16 GB 静默吃盘。2 GiB 的取值依据：本产品是本地陪聊（文本 + 少量上传图片），
 * 本机实测数据根 8 MB、重度文档工作区按 10 GB 天花板算，2 GiB 覆盖"日常重度用户的一半
 * 快照"，同时给系统盘留出比"一整份快照"更硬的底线。**最新一份永远不删**（回滚路径），
 * 所以这份预算的失败形状是"超预算多留一晚"，不是"无路可退"。
 */
const BACKUP_MAX_BYTES = 2 * 1024 * 1024 * 1024;
const HEALTH_TIMEOUT_MS = 2000;

export type UpdateHealthFetch = (
  url: string,
  init: { signal: AbortSignal },
) => Promise<{ ok: boolean; status?: number; json: () => Promise<unknown> }>;

export type ResolveDataRootOptions = {
  port: number;
  localAppData: string | undefined;
  env?: NodeJS.ProcessEnv;
  fetchImpl?: UpdateHealthFetch;
  healthTimeoutMs?: number;
};

/** 从 `/api/health` 的响应体里取 `data_root`；形状不对回 null，不猜。 */
export function parseHealthDataRoot(payload: unknown): string | null {
  if (!payload || typeof payload !== "object") return null;
  const body = payload as Record<string, unknown>;
  if (body.status !== "ok") return null;
  if (typeof body.data_root !== "string") return null;
  const root = body.data_root.trim();
  return root === "" ? null : root;
}

/**
 * 按 `scripts/run_api.py::_load_dotenv` 的同一条规则从安装态 `.env` 读 `DATA_ROOT`：
 * 跳过空行/注释、剥一层成对引号、只认第一个非空值。
 */
export function parseDataRootFromEnv(envText: string): string | null {
  for (const raw of envText.split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const separator = line.indexOf("=");
    const key = line.slice(0, separator).trim();
    if (key !== "DATA_ROOT") continue;
    let value = line.slice(separator + 1).trim();
    if (
      value.length >= 2 &&
      value[0] === value[value.length - 1] &&
      (value[0] === '"' || value[0] === "'")
    ) {
      value = value.slice(1, -1);
    }
    if (value) return value;
  }
  return null;
}

function expandHome(raw: string): string {
  if (raw === "~") return os.homedir();
  if (raw.startsWith("~/") || raw.startsWith("~\\")) {
    return path.join(os.homedir(), raw.slice(2));
  }
  return raw;
}

/**
 * 与冻结态 `base/paths.py::user_data_root` 同一个基准：相对 `DATA_ROOT` 按
 * `_platform_data_root().parent`（Windows 即 `%LOCALAPPDATA%`）解析。
 */
export function resolveDataRootPath(raw: string, localAppData: string): string {
  const expanded = expandHome(raw.trim());
  return path.resolve(path.isAbsolute(expanded) ? expanded : path.join(localAppData, expanded));
}

function isDirectory(candidate: string): boolean {
  try {
    return statSync(candidate).isDirectory();
  } catch {
    return false;
  }
}

function requireExistingDataRoot(root: string, source: string): string {
  if (!isDirectory(root)) {
    throw new Error(`数据根不存在或不是目录（来源：${source}）：${root}`);
  }
  return root;
}

/**
 * 解析升级前要快照的实际数据根。解析失败/目录不存在都会抛错 —— 调用方必须把
 * "拿不到数据根"当失败，不能当成"没数据可备份"继续装。
 */
export async function resolveDataRootForUpdate(
  options: ResolveDataRootOptions,
): Promise<string> {
  const localAppData = options.localAppData?.trim();
  if (!localAppData) {
    throw new Error("LOCALAPPDATA 未设置，无法定位安装态数据根与升级快照目录");
  }
  const env = options.env ?? process.env;
  const fetchImpl: UpdateHealthFetch =
    options.fetchImpl ??
    ((url, init) => fetch(url, init));

  let healthPayload: unknown = null;
  let healthProblem = "未取得 /api/health";
  try {
    const response = await fetchImpl(`http://127.0.0.1:${options.port}/api/health`, {
      signal: AbortSignal.timeout(options.healthTimeoutMs ?? HEALTH_TIMEOUT_MS),
    });
    if (response.ok) {
      healthPayload = await response.json();
      healthProblem = "响应里没有可用的 data_root";
    } else {
      healthProblem = `HTTP ${response.status ?? "?"}`;
    }
  } catch (error) {
    healthProblem = String(error).slice(0, 120);
  }
  const fromHealth = parseHealthDataRoot(healthPayload);
  if (fromHealth) {
    return requireExistingDataRoot(
      resolveDataRootPath(fromHealth, localAppData),
      "后端 /api/health 的 data_root",
    );
  }

  const fromProcessEnv = (env.DATA_ROOT ?? "").trim();
  if (fromProcessEnv) {
    return requireExistingDataRoot(
      resolveDataRootPath(fromProcessEnv, localAppData),
      "环境变量 DATA_ROOT",
    );
  }

  const envFile = path.join(localAppData, `${APP_NAME}.env`);
  if (existsSync(envFile)) {
    let envText = "";
    try {
      envText = readFileSync(envFile, "utf8");
    } catch (error) {
      throw new Error(`读不到安装态配置文件 ${envFile}：${String(error).slice(0, 120)}`);
    }
    const fromEnvFile = parseDataRootFromEnv(envText);
    if (fromEnvFile) {
      return requireExistingDataRoot(
        resolveDataRootPath(fromEnvFile, localAppData),
        `${envFile} 的 DATA_ROOT`,
      );
    }
  }

  return requireExistingDataRoot(
    path.resolve(localAppData, APP_NAME),
    `默认数据根（/api/health 不可用：${healthProblem}）`,
  );
}

/** 递归量目录字节（清理读数与快照裁剪共用）。 */
export function dirBytes(target: string): number {
  try {
    const stat = statSync(target);
    if (stat.isFile()) return stat.size;
    let total = 0;
    for (const child of readdirSync(target)) total += dirBytes(path.join(target, child));
    return total;
  } catch {
    return 0;
  }
}

/**
 * 把解析出的实际数据根整目录快照到 `%LOCALAPPDATA%\rolecard-agent-update-backups`。
 * 失败直接抛错；不再返回 null 让调用方把"没找到根"误读成"没有数据"。
 * 名字里的时间戳是 ISO 段（字典序 = 时间序）；保留份数与总体积双上限，刚写的这份永远
 * 不删（它就是回滚路径）。裁法复用 updateCacheCleanup.snapshotsToEvict。
 */
export function snapshotDataRoot(
  localAppData: string | undefined,
  dataRoot: string,
  log: (text: string) => void,
): string {
  const base = localAppData?.trim();
  if (!base) {
    throw new Error("LOCALAPPDATA 未设置，无法定位升级快照目录");
  }
  if (!isDirectory(dataRoot)) {
    throw new Error(`数据根不存在或不是目录：${dataRoot}`);
  }
  const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  const backupRoot = path.join(base, `${APP_NAME}-update-backups`);
  const relativeToDataRoot = path.relative(dataRoot, backupRoot);
  if (
    relativeToDataRoot === "" ||
    (!relativeToDataRoot.startsWith("..") && !path.isAbsolute(relativeToDataRoot))
  ) {
    throw new Error(`升级快照目录不能位于数据根内部：${backupRoot} ∈ ${dataRoot}`);
  }
  const dest = path.join(backupRoot, `backup-${stamp}`);
  mkdirSync(dest, { recursive: true });
  try {
    cpSync(dataRoot, dest, { recursive: true });
  } catch (error) {
    // 半截快照不能留成"看起来可回滚"的目录；删掉残件再把原错抛给调用方中止更新。
    rmSync(dest, { recursive: true, force: true });
    throw error;
  }
  const all = readdirSync(backupRoot).filter((name) => name.startsWith("backup-")).sort();
  const sizeOf = (name: string): number => dirBytes(path.join(backupRoot, name));
  const doomed = snapshotsToEvict(all, sizeOf, BACKUP_MAX_BYTES, BACKUP_KEEP);
  for (const name of doomed) {
    rmSync(path.join(backupRoot, name), { recursive: true, force: true });
    log(`升级快照已裁：${name}（份数/体积双上限，最新一份永远保留）`);
  }
  log(`数据根已快照：${dest}`);
  return dest;
}
