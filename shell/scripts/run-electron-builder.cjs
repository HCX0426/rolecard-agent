/**
 * 打包入口：默认用 7z level 3（速度优先）。
 *
 * electron-builder 硬编码 `-mx=9` 打 7z 包：250MB 的产物要 4 分半，
 * 而实测 level 3 约 1 分钟、安装包只大几 MB。对「自己装在自己机器上」的单机
 * 工具，这个交换是划算的。要极限压缩时设
 * ELECTRON_BUILDER_COMPRESSION_LEVEL=9（或 1-9 任意值）即可覆盖。
 */
const { spawnSync } = require('node:child_process');

const DEFAULT_COMPRESSION_LEVEL = '3';

function buildEnv(baseEnv = process.env) {
  const requested = String(baseEnv.ELECTRON_BUILDER_COMPRESSION_LEVEL ?? '').trim();
  const level = /^[1-9]$/.test(requested) ? requested : DEFAULT_COMPRESSION_LEVEL;
  return {
    ...baseEnv,
    ELECTRON_BUILDER_COMPRESSION_LEVEL: level,
  };
}

function run() {
  const cli = require.resolve('electron-builder/cli.js');
  const env = buildEnv();
  console.log(
    `[builder] NSIS 7z compression level=${env.ELECTRON_BUILDER_COMPRESSION_LEVEL}` +
      '（默认 3：速度优先；可用同名环境变量覆盖为 1-9）',
  );
  const result = spawnSync(process.execPath, [cli, ...process.argv.slice(2)], {
    stdio: 'inherit',
    env,
  });
  if (result.error) throw result.error;
  process.exit(result.status ?? 1);
}

if (require.main === module) run();

module.exports = { DEFAULT_COMPRESSION_LEVEL, buildEnv };
