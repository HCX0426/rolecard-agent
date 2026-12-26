/**
 * 打包提速配置的判据：压缩级别默认 3、Electron 语言包裁到 4 份。
 *
 * 为什么要有这条：这两个值是「省多少时间 / 省多少体积」的手感旋钮，改错了
 * 不会报错，只会让每次打包多等几分钟或安装包大一大圈。这里把它们钉住，
 * 顺带守住「改压缩级别必须留可覆盖的口子」——用户要极限压缩时仍能一行环境
 * 变量切回去，不必改代码。
 */

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const { DEFAULT_COMPRESSION_LEVEL, buildEnv } = require("./run-electron-builder.cjs");

const shellDir = path.resolve(__dirname, "..");
const builderConfig = fs.readFileSync(path.join(shellDir, "electron-builder.yml"), "utf8");

let passed = 0;
const t = (name, fn) => {
  try {
    fn();
    passed += 1;
  } catch (e) {
    console.error(`FAIL ${name}\n  ${e.message}`);
    process.exitCode = 1;
  }
};

t("默认用 level 3（速度优先）", () => {
  assert.equal(DEFAULT_COMPRESSION_LEVEL, "3");
  assert.equal(buildEnv({}).ELECTRON_BUILDER_COMPRESSION_LEVEL, "3");
});

t("允许用环境变量覆盖压缩级别，非法值回退 3", () => {
  assert.equal(
    buildEnv({ ELECTRON_BUILDER_COMPRESSION_LEVEL: "9" }).ELECTRON_BUILDER_COMPRESSION_LEVEL,
    "9",
 );
  assert.equal(
    buildEnv({ ELECTRON_BUILDER_COMPRESSION_LEVEL: "abc" }).ELECTRON_BUILDER_COMPRESSION_LEVEL,
    "3",
 );
});

t("Electron 语言包裁到 4 份", () => {
  assert.match(builderConfig, /electronLanguages:/);
  // 只取 electronLanguages: 到下一个顶层键（行首非空白的 "key:"）之间的内容 ——
  // 否则会把后面 files/win 块里的列表项也扫进来。
  const block = builderConfig
    .split("electronLanguages:")[1]
    .split(/\n(?=[A-Za-z])/)[0];
  const languages = [...block.matchAll(/^\s*-\s*(\S+)\s*$/gm)].map((m) => m[1]);
  assert.deepEqual(languages.sort(), ["en-US", "ja", "ko", "zh-CN"]);
});

console.log(`\n${passed} 条判据通过`);
