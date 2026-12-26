/**
 * 记忆页的标签表（从 `pages/MemoryPage.tsx` 抽出，2026-12-27）。
 *
 * 纯数据 + 纯映射，抽出来是为了能直接钉住两条跨端口径：
 *
 *   · `IMPORTANCE_LABEL[2]` 必须是**「要紧」**—— 后端渲染记忆注入文本时用的就是这个词
 *     （`core/memory/__init__.py` 里那句 `mark = "【要紧】"`，只给 2 档加）。界面与模型
 *     看到的必须同词，否则用户在面板上标的档与 prompt 里那个标签对不上，就成了一个猜不透的开关；
 *   · `MAX_FACT` 是后端 `memory.MAX_ITEM_CHARS` 的同一档：超了是**截断**、不是报错，
 *     所以编辑框那个计数器是"再打下去要被切掉"的唯一提示。
 */

export type CategoryMeta = {
  key: string;
  label: string;
  hint: string;
  /** 默认是否每轮注入（后端 `DEFAULT_INJECT_CATEGORIES` 的同一口径）。 */
  injectByDefault: boolean;
};

export const CATEGORY_META: CategoryMeta[] = [
  {
    key: "longterm",
    label: "长期记忆",
    hint: "跨会话稳定的事实：称呼、偏好、身份背景。每轮都注入。",
    injectByDefault: true,
  },
  {
    key: "self",
    label: "角色自记",
    hint: "角色自己想记住的。每轮注入。",
    injectByDefault: true,
  },
  {
    key: "session",
    label: "会话记忆",
    hint: "当前对话的上下文摘要。会话结束就过期。",
    injectByDefault: false,
  },
  {
    key: "project",
    label: "项目记忆",
    hint: "某个工作区/项目的状态与决策。按项目命中才注入。",
    injectByDefault: false,
  },
];

export const CATEGORY_LABEL: Record<string, string> = Object.fromEntries(
  CATEGORY_META.map((c) => [c.key, c.label]),
);

export const SOURCE_LABEL: Record<string, string> = {
  manual: "手动",
  chat: "对话",
  proactive: "主动",
  extract: "提取",
  seed: "预置",
};

/** 显著性三档的界面名。**"要紧"这个词是后端渲染注入文本时用的那一个**（见文件头）。 */
export const IMPORTANCE_LABEL: Record<number, string> = { 0: "次要", 1: "一般", 2: "要紧" };

/** 界面上给的自动提取档位（"0" = 关）。env 里设成别的数仍会原样回显，不假装是这些档之一。 */
export const CADENCES = ["0", "6", "12", "24"];

/** 一条记忆的字数上限（后端 `memory.MAX_ITEM_CHARS`）。超了是被截断、不是报错。 */
export const MAX_FACT = 200;

/** 类别的界面名；未知类别原样回显，不显示成"未知"（那样会丢信息）。 */
export function categoryLabel(key: string): string {
  return CATEGORY_LABEL[key] ?? key;
}

/** 来源的界面名；未知来源原样回显（新来源刚落地时别把它藏起来）。 */
export function sourceLabel(key: string): string {
  return SOURCE_LABEL[key] ?? key;
}

/**
 * 显著性档位名；超出三档的值回落到「一般」。
 *
 * 为什么不是回显成数字：这句用在一句已经写成「已标为「…」」的提示里，塞个 `3` 进去读着像
 * 出错了。页面原来就是这个回落，抽出来时**照旧保留** —— 换口径要单独一次决定，不是抽文件顺手改。
 */
export function importanceLabel(value: number): string {
  return IMPORTANCE_LABEL[value] ?? IMPORTANCE_LABEL[1];
}
