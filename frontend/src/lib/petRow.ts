/**
 * 桌宠面板里一行对话的样式与说话人标签（从 `pages/PetPage.tsx` 抽出，2026-12-27）。
 *
 * 为什么单独一个文件：它是纯映射（布尔进、样式与标签出），与面板的 ref/state 不沾；
 * 抽出来才能直接钉住「说话人不印成可见文字、但无障碍树里必须有」这条口径 ——
 * 以前它只在渲染测试里被顺带验证。
 */

/** 我这一方靠右 + 一个浅蓝泡（用户 09-26："像对话界面那样我的回复显示在右边，才有对话感"）。
 *
 * 形状抄 `ChatPage` 那条用户气泡（`ml-auto w-fit max-w-*` + `rounded-br-sm` 的"尾巴"
 * + 蓝边蓝底），只是这面板尺寸小，留白与字阶跟着 `text-11` 那一档收一号。
 * 说话人不印成可见的"它：/你："（用户 09-26 撤掉的），但那条信息在 `aria-label` 里
 * —— 见 `rowOf`：位置与颜色不足以让读屏软件与色弱用户分辨谁说的。
 */
export const MINE_ROW =
  "ml-auto w-fit max-w-[86%] break-words rounded-xl rounded-br-sm border border-blue-200" +
  " bg-blue-50 px-1.5 py-0.5";

/** 说话人的语义标签。可见文字里没有"它：/你："，这两句就是"谁说的"的唯一出处。 */
export const MINE_LABEL = "我说";
export const OTHER_LABEL = "对方说";

/**
 * 一行对话。**说话人只挂在 `aria-label` 上，不再印成"它：/你："那两个可见的字**
 * （用户 09-26："每次对话都有个它：，你：，这是不需要的"）：
 *
 *   · 视觉上谁说的已经由**位置 + 泡**分开了（我的靠右带蓝泡，见 `MINE_ROW`）；
 *   · 但"谁说的"这件事不能只靠颜色与位置 —— 读屏软件与无障碍树要看得到，
 *     所以标注留在 `aria-label` 里，等于把原来那块可见文字降级成语义标签。
 *
 * 一个 helper 而不是三处各写一遍：三种来源（回放的历史 / 刚发出去还没落库的那句 /
 * 正在流的这一轮）在数据上长得都不一样，很容易改漏一处 —— 漏了就又变成"位置说不清"。
 */
export function rowOf(mine: boolean): { className: string; "aria-label": string } {
  return mine
    ? { className: MINE_ROW, "aria-label": MINE_LABEL }
    : { className: "break-words", "aria-label": OTHER_LABEL };
}

/** 面板里摊开最近几条。**这不是"对话的全部"** —— 一条主动会话今天实量到 44 条，
 *  截到这儿只剩最近这一截，所以列表顶部必须说出"上面还有几条"（见 `historyTotal`），
 *  否则驻留件就在悄悄冒充整段历史。再多就不在这里翻了：这块是透明置顶窗，
 *  几百条的绘制与逐帧命中区上报都不该压给它，完整历史在控制台那一扇。 */
export const PANEL_MESSAGES = 30;

/** 读这条主动会话的最近几条。URL 只写一处：展开时与一轮跑完两条路径必须读同一个东西。 */
export const messagesPath = (tid: string): string =>
  `/api/session/${tid}/messages?limit=${PANEL_MESSAGES}`;

/** 气泡字数上限：驻留件不该把一整段话长期戳在桌面上。 */
export const MAX_BUBBLE_CHARS = 64;

/** 截到 `MAX_BUBBLE_CHARS`，超出补一个省略号（不是两个，也不是三种截法各写一遍）。 */
export function shorten(text: string): string {
  return text.length > MAX_BUBBLE_CHARS ? `${text.slice(0, MAX_BUBBLE_CHARS)}…` : text;
}
