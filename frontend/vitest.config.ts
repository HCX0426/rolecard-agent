import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

import { shellAlias } from "./shell-alias";

/**
 * 前端测试配置。
 *
 * 默认环境是 **node**（不是 jsdom）：`api.test.ts` 测的是 fetch 封装与 SSE 解析，
 * 用的是 Node 原生的 `Response` / `ReadableStream` —— 而 jsdom **不提供**这两个全局对象，
 * 把全局环境换成 jsdom 会让那批既有测试找不到构造器。
 *
 * 需要 DOM 的组件测试在文件首行用 `// @vitest-environment jsdom` 单独声明，
 * 这样就得到"每个文件用它对的环境"，而不是让所有人迁就最重的那个。
 *
 * 覆盖率（2026-10-04 审查快照「前端 359 用例零覆盖率度量」那条）：**只在显式
 * `npm run test:coverage` 时启用** —— 默认 `npm test` 是纯 `vitest run`，门禁快档与
 * CI 每次 push 都要跑它，覆盖率文件锁 / 插桩的开销不该按默认档收。
 *
 * **不设 thresholds**（2026-12-22，架构优化评审报告 P1-4 选 B）：从前这里给
 * `src/lib/**` 与 `src/hooks/**` 各写了一条 90% 行覆盖线，但 `npm test` 不带
 * `--coverage`、CI 也只跑 `npm test` —— 那两条线从来没被任何门禁读过，是空配置。
 * 实测（2026-12-22，`npm run test:coverage`）：lib 行 94.95%（达标），hooks 下
 * `useUploadFlow.ts` 只有 65.51%（不达标）；全局行 71.71%。若选 A（CI 加覆盖率步骤），
 * 首次就会红在 hooks 那条线上，等于在门禁收口这一批里同时打开一道新闸。
 * 所以选择删掉空阈值，保留覆盖率**度量**能力（显式命令仍出报告），不假装它有约束力。
 * 将来要给 hooks 立线，先把那个文件补到达标，再和 CI 步骤同一次提交。
 *
 * **worker 池用 `threads` 不用默认的 `forks`**（2026-12-23 实测）：默认池每个测试文件
 * 起一个进程（本机 47 个文件 ⇒ 47 次 Node 启动 + 47 份模块求值），本机 17.0s；
 * 换 `threads` 后 11.3s，再钉 `maxWorkers: 12` 到 9.2s —— 与后端 pytest 同一个拐点
 * （32 逻辑核，过 12 之后抢内存反而变慢）。**判据一字未动**：`environment` 仍是
 * 文件级 `@vitest-environment` 注解决定，线程池只改"谁跑"不改"怎么判"；47 文件
 * 505 用例全绿是换池的前置条件，换完复跑仍全绿。
 */
export default defineConfig({
  plugins: [react()],
  resolve: { alias: shellAlias },
  test: {
    environment: "node",
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["./src/test-setup.ts"],
    pool: "threads",
    maxWorkers: 12,
    coverage: {
      provider: "v8",
      reporter: ["text"],
      include: ["src/**"],
    },
  },
});
