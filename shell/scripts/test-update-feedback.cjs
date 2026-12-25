// 更新链判据的真跑测试（node + 编译产物，不引测试框架 —— 与 test-update-cache-cleanup.cjs 同规）。
//
// 跑法（cwd=shell）：npm run test:feedback   （先 npm run build 再跑这里）
// 门禁：gate-manifest.json 的「壳更新反馈判据」步骤（full 档）。
//
// 为什么值得为它专门立测试：A-8 的根因是**上游两个出口都认领同一次失败**，而
// "先 emit error 再 throw"这件事住在 electron-updater 的编译产物里 —— 升级那个包
// 就可能静默变向，而 typecheck 对"弹两次"毫无感觉。
const assert = require("node:assert/strict");
const path = require("node:path");

const {
  abortFollowUp,
  abortFollowUpNotice,
  advanceStageOnDownload,
  AUTO_DOWNLOAD_WINDOW_MS,
  failureOf,
  failureTitle,
  isCheckTerminal,
  normalizeCheckInterval,
  normalizeMirror,
  mirrorFeed,
  shouldAutoDownload,
  shouldHandoffQuitToInstall,
  UPDATE_CHECK_INTERVALS,
} = require(path.join(__dirname, "..", "out", "main", "updateFeedback.js"));
// 通道 feed 名契约（stable.yml 404 根因的上游坐实）：updater.ts 的 stable→latest 映射
// 成立在 util.getChannelFilename 的形状（通道名 + ".yml"、Windows 无前缀）上 —— 升级
// electron-updater 若哪天给 "stable" 开特例，这层映射就成了多余的谎，而 typecheck 对
// 文件名毫无感觉（与「先 emit 再 throw 住在编译产物里」同一条升级风险）。
const { getChannelFilename } = require(
  path.join(__dirname, "..", "node_modules", "electron-updater", "out", "util.js"),
);

let pass = 0;
let fail = 0;
function check(name, fn) {
  try {
    fn();
    pass += 1;
    console.log(`✅ ${name}`);
  } catch (error) {
    fail += 1;
    console.log(`❌ ${name} — ${error.message}`);
  }
}

// ---------------------------------------------------------------- A-8 一次失败一个主人

check("手动检查失败 ⇒ 出 toast、报 check、并消费上下文", () => {
  const r = failureOf("check");
  assert.equal(r.shouldNotify, true);
  assert.equal(r.stage, "check");
  assert.equal(r.consumesAction, true);
  assert.equal(failureTitle(r.stage), "检查更新失败");
});

check("手动下载失败 ⇒ 报 download，不冒名成「检查更新失败」", () => {
  const r = failureOf("download");
  assert.equal(r.stage, "download");
  assert.equal(failureTitle(r.stage), "下载更新失败");
});

check("开机那次顺手查失败 ⇒ 一声都不出（静默档保持原语义）", () => {
  const r = failureOf(null);
  assert.equal(r.shouldNotify, false);
  assert.equal(r.consumesAction, false); // 本来就没有上下文可消费
});

// ---------------------------------------------------------------- A-8 同族：终态消费

check("「已是最新」是手点检查的终态 ⇒ 回执并消费", () => {
  assert.equal(isCheckTerminal("check"), true);
});

check("静默档与下载中都不算检查终态（不该被这一拍消费掉）", () => {
  assert.equal(isCheckTerminal(null), false);
  assert.equal(isCheckTerminal("download"), false);
});

// ---------------------------------------------------------------- A-8 同族：阶段推进

check("autoDownload：检查成功后下载失败 ⇒ 报「下载更新失败」（不冒名成检查）", () => {
  // 这条是布尔时代剩下的那个说谎形状：用户只点过一次「检查更新」，
  // autoDownload 直接开始下载，下载挂了却报"检查更新失败"。
  // 客观证据是 download-progress 事件 —— 阶段由它推进（判据见 advanceStageOnDownload）。
  const afterCheck = "check";
  const advanced = advanceStageOnDownload(afterCheck);
  assert.equal(advanced, "download");
  const r = failureOf(advanced);
  assert.equal(r.stage, "download");
  assert.equal(failureTitle(r.stage), "下载更新失败");
});

check("静默档不因开始下载而变成「用户要答案」（自动下载失败不许弹 toast）", () => {
  // 开机顺手查 + autoDownload：谁都没点过东西，自动开始下载不等于要回执。
  assert.equal(advanceStageOnDownload(null), null);
  assert.equal(failureOf(advanceStageOnDownload(null)).shouldNotify, false);
});

check("已是 download 阶段就别往回退", () => {
  assert.equal(advanceStageOnDownload("download"), "download");
});

// ---------------------------------------------------------------- A-6 退出交给谁

check("三个条件齐才把退出交给安装器", () => {
  assert.equal(
    shouldHandoffQuitToInstall({ autoInstallOnQuit: true, stateKind: "ready", installing: false }),
    true,
  );
});

check("没有下载就绪的状态 ⇒ 不许交接（退出就是退出）", () => {
  for (const kind of ["idle", "checking", "available", "downloading", "error", "uptodate"]) {
    assert.equal(
      shouldHandoffQuitToInstall({ autoInstallOnQuit: true, stateKind: kind, installing: false }),
      false,
      `kind=${kind} 不该交接`,
    );
  }
});

check("已经在装了 ⇒ 不交接（挡死循环：quitAndInstall 自己会再触发一次 before-quit）", () => {
  assert.equal(
    shouldHandoffQuitToInstall({ autoInstallOnQuit: true, stateKind: "ready", installing: true }),
    false,
  );
});

check("用户关掉「退出时自动装」⇒ 永远不交接", () => {
  assert.equal(
    shouldHandoffQuitToInstall({ autoInstallOnQuit: false, stateKind: "ready", installing: false }),
    false,
  );
});

// ------------------------------------------------ 本轮：备份挪到停库之后 ⇒ 中止分两档收尾
//
// 判据本体与为什么必须分档见 updateFeedback.abortFollowUp。这里钉三件事：
// 分档别分反（分反=某档静默掉线）、文案跟着同一个判据走（本轮修的就是"两档共用一句谎"）、
// 以及**手点档不许说"退出已交回应用"**（从前那句是无条件写的，而那一档应用根本没在退出）。

check("退出触发的中止 ⇒ 交回退出（不再拉后端：拉了马上被普通收尾 stop 掉）", () => {
  assert.equal(abortFollowUp(true), "release-quit");
});

check("手点「重启并更新」的中止 ⇒ 拉回后端（此刻后端已被停过）", () => {
  assert.equal(abortFollowUp(false), "restart-backend");
});

check("两档各有一句、且互不冒充（文案与行为同一个判据派生）", () => {
  const quit = abortFollowUpNotice("release-quit");
  const restart = abortFollowUpNotice("restart-backend");
  assert.ok(quit.length > 0 && restart.length > 0, "某档没有尾巴文案");
  assert.notEqual(quit, restart, "两档共用一句 ⇒ 其中一档必然在说谎");
  // 回归锁：手点那一档应用没在退出，这句从前无条件写"退出已交回应用"。
  assert.ok(!restart.includes("退出已交回"), `restart 档的文案还在冒充退出档：${restart}`);
  assert.ok(quit.includes("退出"), `release-quit 档该说退出：${quit}`);
});

// ---------------------------------------------------------------- 判据不许空转

check("所有 ManualAction 取值都有定义好的失败读数（新增档忘了写会在这里红）", () => {
  for (const action of ["check", "download", null]) {
    const r = failureOf(action);
    assert.ok(r && typeof r.shouldNotify === "boolean", `failureOf(${String(action)}) 形状不对`);
    assert.ok(
      r.shouldNotify === (action !== null),
      `shouldNotify 必须等价于"这是手点的那一轮"：action=${String(action)}`,
    );
    if (r.shouldNotify) {
      assert.ok(r.stage === "check" || r.stage === "download", `stage 越界：${r.stage}`);
      assert.equal(failureTitle(r.stage).length > 0, true);
    }
  }
});

// ------------------------------------------------ 通道 feed 名契约（实测 2026-11-04）
//
// stable.yml 404 那条账的根：直喂 stable 找的是 stable.yml，而全部 Release 只带
// latest.yml（v0.5.0 实存 353B、v0.5.1-beta.1 实存 374B，stable.yml 两个 tag 均 404）。
// updater.ts 侧映射由一致性判据钉住；这里钉的是它**成立的前提**（上游包的命名形状）。

check("feed 文件名 = 通道名 + .yml（stable→latest 映射的成立前提，改名会在上游升级时红）", () => {
  assert.equal(getChannelFilename("latest"), "latest.yml");
  assert.equal(getChannelFilename("stable"), "stable.yml");
});

// -------------------------------------------------- 定时检查与自动下载节流（对齐 magpie）
//
// 这两条都是"看不出来"的判据：间隔认错值只是查得勤或懒，typecheck 毫无感觉；节流漏掉
// 的后果是**一天悄悄下三次 ~281 MB 整包**——日志里只有三行"自动下载"，没有任何异常形状。

check("检查间隔白名单：四档原样过，其余一律回 6 小时", () => {
  for (const v of UPDATE_CHECK_INTERVALS) assert.equal(normalizeCheckInterval(v), v);
  for (const bad of [0, 15, -360, 360.5, "360", null, undefined, NaN]) {
    assert.equal(normalizeCheckInterval(bad), 360, `越界值 ${String(bad)} 应回 360`);
  }
});

check("自动下载节流：从没下过就下；窗口内不下；过窗就下", () => {
  const now = 1_700_000_000_000;
  const base = { autoDownload: true, alreadyReady: false, now };
  assert.equal(shouldAutoDownload({ ...base, lastDownloadAt: null }), true);
  assert.equal(shouldAutoDownload({ ...base, lastDownloadAt: now - 1000 }), false);
  assert.equal(
    shouldAutoDownload({ ...base, lastDownloadAt: now - AUTO_DOWNLOAD_WINDOW_MS + 1 }),
    false,
  );
  assert.equal(
    shouldAutoDownload({ ...base, lastDownloadAt: now - AUTO_DOWNLOAD_WINDOW_MS }),
    true,
  );
});

check("自动下载节流：开关关着 / 已下载好 ⇒ 一下都不下", () => {
  const now = 1_700_000_000_000;
  assert.equal(
    shouldAutoDownload({ autoDownload: false, alreadyReady: false, lastDownloadAt: null, now }),
    false,
  );
  assert.equal(
    shouldAutoDownload({ autoDownload: true, alreadyReady: true, lastDownloadAt: null, now }),
    false,
  );
});

check("下载镜像：只收 http(s) 且能解析，尾部斜杠去掉", () => {
  assert.equal(normalizeMirror("https://mirror.example.com/rolecard/"), "https://mirror.example.com/rolecard");
  assert.equal(normalizeMirror("  http://10.0.0.2:8080/u/  "), "http://10.0.0.2:8080/u");
  assert.equal(normalizeMirror("https://mirror.example.com"), "https://mirror.example.com");
});

check("下载镜像：坏值一律回空串（= 直连），坏偏好不许让更新彻底不可用", () => {
  assert.equal(normalizeMirror(""), "");
  assert.equal(normalizeMirror("   "), "");
  assert.equal(normalizeMirror(42), "");
  assert.equal(normalizeMirror(null), "");
  assert.equal(normalizeMirror("not a url"), "");
  assert.equal(normalizeMirror("/relative/path"), "");
  // file: 会把更新源变成任意本地路径 —— 等于让偏好文件决定装什么。
  assert.equal(normalizeMirror("file:///C:/tmp/feed"), "");
  assert.equal(normalizeMirror("ftp://mirror.example.com"), "");
});

check("下载镜像：空串走 github provider，非空走 generic（不是换 host）", () => {
  assert.deepEqual(mirrorFeed(""), { provider: "github" });
  assert.deepEqual(mirrorFeed("https://m.example.com/x"), {
    provider: "generic",
    url: "https://m.example.com/x",
  });
});

check("下载镜像：清单名与直连同一套（Windows 无平台前缀）", () => {
  // 镜像要铺的就是 <prefix>/latest.yml + <prefix>/beta.yml，与 GitHubProvider 取的名一致；
  // 这条钉住 GenericProvider 用的同一个 util.getChannelFilename。
  assert.equal(getChannelFilename("latest"), "latest.yml");
  assert.equal(getChannelFilename("beta"), "beta.yml");
});

console.log(`\n更新链判据：${pass}/${pass + fail}${fail ? " 有失败" : ""}`);
process.exit(fail === 0 ? 0 : 1);
