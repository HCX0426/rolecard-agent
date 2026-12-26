// 升级前数据根解析与快照判据（node + 真实临时目录，不引测试框架）。
//
// 为什么要有它：自动更新只在"停后端 + 端口空出来"之后拍快照；如果只认默认
// %LOCALAPPDATA%\rolecard-agent，DATA_ROOT 搬走的数据根会被漏掉，甚至被当成
// "没数据可备份"继续安装。这里用真临时目录与注入的 health fetch 钉住：
//   · health 的 data_root 优先，且实际搬走的数据根会被快照；
//   · health 不可用时按 环境变量 → 安装态 rolecard-agent.env → 默认根 回落；
//   · 解析不到/目录不存在一律抛错，绝不静默放行；
//   · 快照保留份数上限仍生效。
//
// 跑法（cwd=shell）：npm run test:backup   （先 npm run build 再跑这里）
// 门禁：gate-manifest.json 的「壳升级前快照判据」步骤（full 档）。

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const {
  parseDataRootFromEnv,
  parseHealthDataRoot,
  resolveDataRootForUpdate,
  resolveDataRootPath,
  snapshotDataRoot,
} = require(path.join(__dirname, "..", "out", "main", "updateDataRoot.js"));

const tempRoots = [];
function tempDir(label) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), `rc-update-backup-${label}-`));
  tempRoots.push(dir);
  return dir;
}

let pass = 0;
let fail = 0;
async function check(name, fn) {
  try {
    await fn();
    pass += 1;
    console.log(`✅ ${name}`);
  } catch (error) {
    fail += 1;
    console.log(`❌ ${name} — ${error.message}`);
  }
}

function healthResponse(body, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => body };
}

(async () => {
  await check("health data_root：只认 status=ok 且非空字符串", () => {
    assert.equal(
      parseHealthDataRoot({ status: "ok", data_root: "  D:\\rolecard-data  " }),
      "D:\\rolecard-data",
    );
    assert.equal(parseHealthDataRoot({ status: "degraded", data_root: "D:\\x" }), null);
    assert.equal(parseHealthDataRoot({ status: "ok", data_root: 42 }), null);
    assert.equal(parseHealthDataRoot({ status: "ok" }), null);
    assert.equal(parseHealthDataRoot(null), null);
  });

  await check("安装态 .env：剥引号、跳过注释、只取第一个非空 DATA_ROOT", () => {
    const text = [
      "# DATA_ROOT=ignored",
      "OTHER=x",
      "DATA_ROOT=",
      ' DATA_ROOT = "D:\\moved root" ',
      "DATA_ROOT='second'",
    ].join("\n");
    assert.equal(parseDataRootFromEnv(text), "D:\\moved root");
    assert.equal(parseDataRootFromEnv("DATA_ROOT='D:\\single'"), "D:\\single");
    assert.equal(parseDataRootFromEnv("OTHER=x"), null);
  });

  await check("相对 DATA_ROOT 按 %LOCALAPPDATA% 解析（与冻结态 user_data_root 同基准）", () => {
    const base = tempDir("base");
    assert.equal(resolveDataRootPath("moved/data", base), path.resolve(base, "moved/data"));
    assert.equal(resolveDataRootPath("C:\\absolute\\root", base), path.resolve("C:\\absolute\\root"));
  });

  await check("health 的 data_root 优先于环境变量，并被实际快照", async () => {
    const localAppData = tempDir("health-local");
    const moved = path.join(localAppData, "moved-root");
    const fallback = path.join(localAppData, "env-root");
    fs.mkdirSync(path.join(moved, "sqlite"), { recursive: true });
    fs.writeFileSync(path.join(moved, "sqlite", "app.db"), "real-data");
    fs.writeFileSync(path.join(moved, "app.db-wal"), "wal");
    fs.mkdirSync(fallback, { recursive: true });
    fs.writeFileSync(path.join(fallback, "app.db"), "wrong-root");

    let requestedUrl = "";
    const root = await resolveDataRootForUpdate({
      port: 8123,
      localAppData,
      env: { DATA_ROOT: fallback },
      fetchImpl: async (url) => {
        requestedUrl = url;
        return healthResponse({ status: "ok", data_root: moved });
      },
    });
    assert.equal(requestedUrl, "http://127.0.0.1:8123/api/health");
    assert.equal(root, path.resolve(moved));

    const logs = [];
    const dest = snapshotDataRoot(localAppData, root, (line) => logs.push(line));
    assert.ok(dest.startsWith(path.join(localAppData, "rolecard-agent-update-backups")));
    assert.equal(fs.readFileSync(path.join(dest, "sqlite", "app.db"), "utf8"), "real-data");
    assert.equal(fs.readFileSync(path.join(dest, "app.db-wal"), "utf8"), "wal");
    assert.ok(logs.some((line) => line.includes("数据根已快照")));
  });

  await check("health 失败：回落到壳进程环境变量 DATA_ROOT", async () => {
    const localAppData = tempDir("env-local");
    const moved = path.join(localAppData, "moved");
    fs.mkdirSync(moved, { recursive: true });
    const root = await resolveDataRootForUpdate({
      port: 8000,
      localAppData,
      env: { DATA_ROOT: moved },
      fetchImpl: async () => {
        throw new Error("ECONNREFUSED");
      },
    });
    assert.equal(root, path.resolve(moved));
  });

  await check("health 与环境变量都不可用：读安装态 rolecard-agent.env 的 DATA_ROOT", async () => {
    const localAppData = tempDir("dotenv-local");
    const moved = path.join(localAppData, "dotenv-root");
    fs.mkdirSync(moved, { recursive: true });
    fs.writeFileSync(
      path.join(localAppData, "rolecard-agent.env"),
      `DATA_ROOT=${moved}\r\n`,
      "utf8",
    );
    const root = await resolveDataRootForUpdate({
      port: 8000,
      localAppData,
      env: {},
      fetchImpl: async () => healthResponse({ status: "down" }, 503),
    });
    assert.equal(root, path.resolve(moved));
  });

  await check("没有覆盖配置：回落到默认 %LOCALAPPDATA%/rolecard-agent", async () => {
    const localAppData = tempDir("default-local");
    const fallback = path.join(localAppData, "rolecard-agent");
    fs.mkdirSync(fallback, { recursive: true });
    const root = await resolveDataRootForUpdate({
      port: 8000,
      localAppData,
      env: {},
      fetchImpl: async () => healthResponse({ status: "ok" }),
    });
    assert.equal(root, path.resolve(fallback));
  });

  await check("解析不到数据根：抛错，绝不把 null 当没有数据放行", async () => {
    const localAppData = tempDir("missing-local");
    await assert.rejects(
      resolveDataRootForUpdate({
        port: 8000,
        localAppData,
        env: {},
        fetchImpl: async () => {
          throw new Error("ECONNREFUSED");
        },
      }),
      /数据根不存在或不是目录/,
    );
    await assert.rejects(
      resolveDataRootForUpdate({ port: 8000, localAppData: undefined, env: {} }),
      /LOCALAPPDATA 未设置/,
    );
  });

  await check("health 指到不存在的目录：直接失败，不偷偷改快照别的根", async () => {
    const localAppData = tempDir("bad-health-local");
    fs.mkdirSync(path.join(localAppData, "rolecard-agent"), { recursive: true });
    await assert.rejects(
      resolveDataRootForUpdate({
        port: 8000,
        localAppData,
        env: {},
        fetchImpl: async () =>
          healthResponse({ status: "ok", data_root: path.join(localAppData, "gone") }),
      }),
      /后端 \/api\/health 的 data_root/,
    );
  });

  await check("快照失败要抛错（数据根缺失 / LOCALAPPDATA 缺失）", () => {
    const localAppData = tempDir("snapshot-bad-local");
    assert.throws(
      () => snapshotDataRoot(localAppData, path.join(localAppData, "gone"), () => {}),
      /数据根不存在或不是目录/,
    );
    assert.throws(
      () => snapshotDataRoot(undefined, localAppData, () => {}),
      /LOCALAPPDATA 未设置/,
    );
  });

  await check("快照目录落在数据根内部时拒绝（防 cpSync 递归拷贝自己）", () => {
    const localAppData = tempDir("recursive-local");
    assert.throws(
      () => snapshotDataRoot(localAppData, localAppData, () => {}),
      /升级快照目录不能位于数据根内部/,
    );
  });

  await check("快照裁剪：超过 2 份时删最旧，刚写的这份永远保留", () => {
    const localAppData = tempDir("retention-local");
    const dataRoot = path.join(localAppData, "rolecard-agent");
    fs.mkdirSync(dataRoot, { recursive: true });
    fs.writeFileSync(path.join(dataRoot, "app.db"), "current");
    const backups = path.join(localAppData, "rolecard-agent-update-backups");
    for (const name of ["backup-2000-01-01T00-00-00", "backup-2001-01-01T00-00-00"]) {
      fs.mkdirSync(path.join(backups, name), { recursive: true });
      fs.writeFileSync(path.join(backups, name, "old.bin"), "old");
    }
    const dest = snapshotDataRoot(localAppData, dataRoot, () => {});
    const remaining = fs.readdirSync(backups).sort();
    assert.equal(remaining.length, 2);
    assert.ok(!remaining.includes("backup-2000-01-01T00-00-00"));
    assert.ok(remaining.includes("backup-2001-01-01T00-00-00"));
    assert.ok(remaining.includes(path.basename(dest)));
  });

  for (const dir of tempRoots) {
    fs.rmSync(dir, { recursive: true, force: true });
  }
  console.log(`\n升级前快照判据：${pass}/${pass + fail}${fail ? " 有失败" : ""}`);
  process.exit(fail === 0 ? 0 : 1);
})();
