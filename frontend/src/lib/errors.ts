/**
 * 错误 → 人话的唯一出口（2026-10-04 审查快照「前端 74 处手写 (e as Error).message」那条）。
 *
 * 为什么要有一层而不是直接 `e.message`：错误是 ApiError 时，`status` 才是语义 ——
 * 手写 message 把它整个丢掉。status 分档：
 *   * `0` + `kind = "network"` —— 请求根本没到后端（断网 / 后端没起）。api 层包出的
 *     message 里带着底层英文原文（"Failed to fetch" 之类），透给用户是噪音，这里换成
 *     一句可行动的话；
 *   * `0` + `kind = "timeout"` —— **原样透传**，别改写。从前这一档与上一档共用
 *     `status = 0`，于是这里对超时也说"请确认服务已启动"，说的是**反话**：上传/抽取
 *     到点时后端仍在跑、而且已经把文件落了盘（`api/index.ts:74-78` 立论写得很清楚），
 *     让用户去确认服务 = 催他重启并照着假失败再点一次。api 层那句"那一端可能仍在
 *     处理：稍后刷新看看结果"本来就是为这一档写的，是被这里盖掉的；
 *   * `409`（占用）/ `429`(限流) —— 服务端 detail 本来就写了"等 N 秒再试"这类指引，
 *     原样透传，别在客户端再包一层废话；
 *   * 其余 —— 服务端 detail 原样透传。
 * 不是 ApiError 的（编程错误 / 非导出层的原生异常）取 message，空则给 fallback。
 *
 * `status = 0` 而 `kind` 缺失时**也原样透传**：分不清是超时还是断网，就不赌那一句
 * "请确认服务已启动"（赌错的代价就是说反话）。抛 ApiError(0, …) 的地方必须标 kind，
 * 这条由 `scripts/consistency` 的「status=0 的 ApiError 必带 kind」断言把守。
 */
import { ApiError } from "../api";

export function describeError(e: unknown, fallback = "操作失败"): string {
  if (e instanceof ApiError) {
    if (e.status === 0 && e.kind === "network") return "网络错误：后端连不上，请确认服务已启动";
    return e.message || fallback;
  }
  if (e instanceof Error && e.message.trim()) return e.message;
  return fallback;
}

/**
 * 失败提示的**同形收口**：`"<动作>失败：<原因>"`。
 *
 * 为什么单独一个函数（2026-12-27）：这句话在 ChatPage 里手抄了十几遍
 * （`setStatus(\failureStatus("加载历史", e, "\"), "warn")`），而每一处都要同时记住
 * 三件事 —— 前缀怎么拼、原因走 `describeError`、语气是 `warn` 不是 `error`。少记一件就是
 * 一条"红色报错却只是删不掉"的提示。调用点因此只剩
 * `setStatus(failureStatus("加载历史"), "warn")`。
 *
 * `tail` 是少数几处要在原因后面补一句的情况（例如"（先用兜底开场白）"）。
 */
export function failureStatus(prefix: string, e: unknown, tail = ""): string {
  return `${prefix}失败：${describeError(e)}${tail}`;
}

/**
 * 后端「存下了，但这次没装上」的回执 —— `{ reloaded: false, reload_error: "…" }`。
 *
 * 为什么要有这一层（2026-12-27）：每个设置端点的顺序都是「先写库（commit 已发生）、
 * 再热重建」。重建抛异常时后端从前回 500，而**写入早已落库** —— 用户看到「保存失败」
 * 就再点一次，于是撞「已存在」/「不存在」，配置却已经生效了。后端改成成功后把重载结果
 * 放进响应体（见 `api/deps.py` 的 `reload_runtime`），前端这一侧就得**认这个字段**：
 * 否则界面照样喊「已保存并生效」，说的仍是假话。
 *
 * 返回一句给用户的话（`null` = 一切正常，调用方照旧说"已保存"）。
 */
export function savedButNotLive(payload: unknown): string | null {
  if (typeof payload !== "object" || payload === null) return null;
  const reloaded = (payload as { reloaded?: unknown }).reloaded;
  if (reloaded !== false) return null;
  const reason = (payload as { reload_error?: unknown }).reload_error;
  const why = typeof reason === "string" && reason.trim() ? reason : "原因未给出";
  return `配置已保存，但这次没装上：${why}（重启后生效，或修好上面这条再存一次）`;
}
