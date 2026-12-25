// jsonStore 原子写的真跑测试（node + 编译产物，不引测试框架 —— 与其余 test-*.cjs 同规）。
//
// 跑法（cwd=shell）：npm run test:jsonstore   （先 npm run build 再跑这里）
//
// 为什么值得单测：窗口位置、桌宠偏好、更新偏好三份文件都在"升级重启"这条路径上，而三个
// 读侧对坏文件一律回默认值 —— 写到一半被杀就是"用户的设置自己没了"，且没有任何报错。
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { readJsonOrNull, readJsonWithBackup, writeJsonAtomic } = require(
  path.join(__dirname, "..", "out", "main", "jsonStore.js"),
);

let pass = 0;
let fail = 0;
function check(name, fn) {
  try {
    fn();
    pass += 1;
    console.log(`  ok   ${name}`);
  } catch (error) {
    fail += 1;
    console.log(`  FAIL ${name}\n       ${String(error && error.message ? error.message : error)}`);
  }
}

function withDir(fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "rolecard-jsonstore-"));
  try {
    fn(dir);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

check("写出来能原样读回，且不留临时文件", () => {
  withDir((dir) => {
    const file = path.join(dir, "window-state.json");
    writeJsonAtomic(file, { main: { x: 10, y: 20, width: 800, height: 600 } });
    assert.deepEqual(readJsonOrNull(file), { main: { x: 10, y: 20, width: 800, height: 600 } });
    assert.equal(fs.existsSync(`${file}.tmp`), false, "临时文件必须被 rename 走");
  });
});

check("目录不存在时自己建", () => {
  withDir((dir) => {
    const file = path.join(dir, "nested", "deep", "pet-prefs.json");
    writeJsonAtomic(file, { dockEnabled: true });
    assert.deepEqual(readJsonOrNull(file), { dockEnabled: true });
  });
});

check("覆盖时旧内容留成 .bak", () => {
  withDir((dir) => {
    const file = path.join(dir, "pet-prefs.json");
    writeJsonAtomic(file, { panelAutoHideMs: 15000 });
    writeJsonAtomic(file, { panelAutoHideMs: 0 });
    assert.deepEqual(readJsonOrNull(file), { panelAutoHideMs: 0 });
    assert.deepEqual(readJsonOrNull(`${file}.bak`), { panelAutoHideMs: 15000 });
  });
});

check("主文件是半截 JSON 时退回 .bak，而不是回默认值", () => {
  withDir((dir) => {
    const file = path.join(dir, "updater-prefs.json");
    writeJsonAtomic(file, { channel: "stable", mirror: "https://a.example" });
    writeJsonAtomic(file, { channel: "beta", mirror: "" });
    // 模拟写到一半被杀：主文件只剩前 20 个字符
    fs.writeFileSync(file, JSON.stringify({ channel: "beta", mirror: "" }).slice(0, 20));
    assert.equal(readJsonOrNull(file), null, "坏文件必须判为读不出来");
    assert.deepEqual(
      readJsonWithBackup(file),
      { channel: "stable", mirror: "https://a.example" },
      "该退回 .bak 而不是默认值",
    );
  });
});

check("主文件与 .bak 都没有才是 null", () => {
  withDir((dir) => {
    assert.equal(readJsonWithBackup(path.join(dir, "absent.json")), null);
  });
});

console.log(`\njsonStore: ${pass} passed, ${fail} failed`);
process.exit(fail === 0 ? 0 : 1);
