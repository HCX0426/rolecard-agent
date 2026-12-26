/**
 * 异步动作的通用包装（2026-10-04 审查快照「Toast 与局部状态双出口」那条的解法）。
 *
 * 同一族样板在组件里长了十几遍：busy 旗 + try/catch + `describeError(e)` + 出口。
 * catch 的写法一多，"哪个出口该看到哪个错误"就开始漂 —— 有的人 toast、有的人静默。
 * 这里收成一件事：`run(动作)` 帮你管 busy 与 catch，失败时把 `describeError(e)`
 * 交给构造时给定的出口（Toast 回调或局部状态 setter；不给出参 = 静默吞错留给调用方自取）。
 *
 * 注意：成功路径的反馈（"已保存"这类）仍是调用方的事 —— 这个 hook 只统一"失败长什么样"。
 */
import { useCallback, useState } from "react";

import { describeError, failureStatus } from "../lib/errors";
import type { Tone } from "../components/Toast";

/** 失败出口：toast（`(text, tone)`）或**带前缀的局部错误态**（`(text)` 写进 state）。
 *
 *  为什么要补第二种（2026-12-27）：这个 hook 此前只有 toast 出口，于是各页真正的失败
 *  提示（"保存失败：…"写进卡片里的那一行）都绕开它手抄 busy/catch —— 它有测试、却
 *  零调用者。接口表达不了真实用法，等于没有。现在两种出口都收在这里。 */
export type AsyncOutlet = (text: string, tone?: Tone) => void;

/**
 * `verb`：失败时文案的前缀，收口成 `「<verb>失败：<原因>」`（与 `lib/errors` 的
 * `failureStatus` 同一形状）。不给就只给原因。
 *
 * 为什么要这一格（2026-12-27 接第一个真实调用方时）：各页写的都是"保存失败：…"这种
 * **带动词**的话，而出口只拿到原因 —— 调用方只能在 catch 外面再拼一次前缀，
 * 于是 hook 省下的那几行又被还回去一半。让 `verb` 进 hook，出口就能直接给完整文案。
 */
export function useAsyncAction(outlet?: AsyncOutlet, verb?: string) {
  const [busy, setBusy] = useState(false);

  const run = useCallback(
    async (action: () => Promise<unknown>, verbOverride?: string): Promise<boolean> => {
      setBusy(true);
      try {
        await action();
        return true;
      } catch (e) {
        // 两种出口按同一个文案喂：toast 出口多带一个语气，局部状态出口只吃文本。
        // `verbOverride` 让同一个 hook 服务"保存/重连/停用"这种一个页面上多个动作的场景
        // （每处前缀不同，但 busy 旗和 catch 该是同一份）。
        const verbText = verbOverride ?? verb;
        outlet?.(verbText ? failureStatus(verbText, e) : describeError(e), "warn");
        return false;
      } finally {
        setBusy(false);
      }
    },
    [outlet, verb],
  );

  return { busy, run };
}
