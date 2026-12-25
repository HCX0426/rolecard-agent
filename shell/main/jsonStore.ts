/**
 * JSON 小文件的原子写与容错读。
 *
 * 为什么不直接 `writeFileSync`：窗口位置、桌宠偏好、更新偏好三份文件都在**升级重启**
 * 这条路径上 —— 进程被杀正好落在写盘中间就是半截 JSON，而三个读侧对坏文件一律回默认值，
 * 用户看到的是"我的设置自己没了"。写临时文件 → fsync → rename 覆盖，磁盘上任何时刻都有
 * 一份完整内容；旧主文件另存 `.bak`，主文件真坏了还能从它读回来。
 *
 * 单独一个文件而不是写在 `state.ts` 里：`state.ts` 一 import 就摸 `electron` 的 `app`，
 * 而这里只想被 `node --test` 直接测。
 */
import { closeSync, existsSync, fsyncSync, mkdirSync, openSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";

export function writeJsonAtomic(filePath: string, data: unknown): void {
  mkdirSync(path.dirname(filePath), { recursive: true });
  const tmpPath = `${filePath}.tmp`;
  const fd = openSync(tmpPath, "w");
  try {
    writeFileSync(fd, JSON.stringify(data), "utf8");
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
  if (existsSync(filePath)) {
    renameSync(filePath, `${filePath}.bak`);
  }
  renameSync(tmpPath, filePath);
}

/** 读并解析；不存在、读不动、内容不完整都返回 null（调用方自己回默认值）。 */
export function readJsonOrNull(filePath: string): unknown {
  try {
    return JSON.parse(readFileSync(filePath, "utf8")) as unknown;
  } catch {
    return null;
  }
}

/** 主文件优先，坏了读 `.bak`；两个都不行才是 null。 */
export function readJsonWithBackup(filePath: string): unknown {
  return readJsonOrNull(filePath) ?? readJsonOrNull(`${filePath}.bak`);
}
