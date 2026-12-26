import { forwardRef, type ButtonHTMLAttributes, type ReactNode, type Ref } from "react";

type Variant = "primary" | "outline" | "ghost" | "danger" | "link";
type Size = "sm" | "md" | "icon";

const VARIANTS: Record<Variant, string> = {
  // primary 用**当前角色的强调色**（--accent，2026-10-25 玻璃重设计）：主按钮跟着
  // 角色换色 —— "现在这个界面是在跟谁说话"不用读字就知道。color-mix 让禁用态
  // 自动褪成灰（不用再写一份 disabled 蓝）。
  // ⚠ 禁用态必须同时把**字色**换掉（2026-11-03）：`disabled:bg-slate-300` 在 @theme
  // 把 slate-* 改义成 --bg-line 之后，浅色那端是米色 #e2d3c0 —— 白字压上去实测对比度
  // **1.47**，「保存」「记住」这类禁用主按钮整个看不见（深色端反而没事，所以从前没人
  // 报）。danger 变体早就写了 `disabled:text-slate-500` 兜住同一件事，primary 是漏的那个。
  primary:
    "text-white disabled:bg-slate-300 disabled:text-slate-500",
  outline:
    "border border-slate-200 bg-surface text-slate-600 hover:border-blue-300 hover:text-blue-600 disabled:opacity-50 dark:hover:border-blue-700 dark:hover:text-blue-400",
  // ghost/danger 以前**完全没有禁用态**：灰掉与否看起来一样能点，
  // 于是"禁用 + 说明"这条规则在这些变体上等于没实现。
  ghost:
    "text-slate-500 hover:bg-slate-100 disabled:text-slate-300 disabled:hover:bg-transparent dark:disabled:hover:bg-transparent",
  danger:
    "bg-red-500 text-white hover:bg-red-600 disabled:bg-slate-300 disabled:text-slate-500",
  // link（2026-10-24 UI 打磨）：裸文字链按钮 —— 消息行的「复制」「重新生成」一族。
  // 从前它们各写一遍 `hover:text-…` 的裸 class，是"169 个裸 button"里最大的一族；
  // 有了这个变体它们才有原语可归（base 的 rounded-lg/p-0 由调用方 className 归零）。
  link: "bg-transparent p-0 rounded-none font-normal text-slate-500 hover:text-slate-700 disabled:text-slate-300",
};

const SIZES: Record<Size, string> = {
  sm: "px-2.5 py-1 text-xs",
  md: "px-4 py-2 text-sm",
  // icon = **方形图标按钮**（只装一个 svg）：不带任何 padding。
  // 为什么要有这一档（2026-10-30 实测）：`md` 的 `px-4`（左右各 1rem）会吃掉 32px
  // 方按钮的内容盒，svg 作为 flex 子项被 `flex-shrink` 压到 **0px 宽** —— 图标
  // 整个消失，按钮只剩一个纯色方块（发送按钮曾是这样）。padding 归零 + 调用方
  // 自己给 `h-8 w-8` 才是这一档的正确用法。
  icon: "p-0",
};

/**
 * 统一按钮：variant 决定语气，size 决定尺寸；调用方的 className 可以追加覆盖。
 *
 * `disabledHint` 是「暂时不可用」这一档的标准出口（口径见审计台账汇编·模型接入设计稿篇 §4）：
 * 只在 `disabled` 为真时渲染一行说明，告诉用户**怎么让它可用**。
 * 为什么要单独一个属性而不是 `title`：Chromium 在禁用按钮上根本不弹原生 title，
 * 于是"禁用了但不说为什么"就成了既拦不住又查不出的死控件。
 *
 * `forwardRef`（2026-10-24 UI 打磨）：ConfirmDialog 要把默认焦点落在「取消」上 ——
 * 函数组件不转发 ref 的话，收编进 Button 的那颗按钮就拿不到 DOM 句柄。
 */
const Button = forwardRef(function Button(
  {
    variant = "primary",
    size = "md",
    type = "button",
    className = "",
    children,
    disabledHint,
    disabled,
    ...rest
  }: ButtonHTMLAttributes<HTMLButtonElement> & {
    variant?: Variant;
    size?: Size;
    children?: ReactNode;
    disabledHint?: string;
  },
  ref: Ref<HTMLButtonElement>,
) {
  const button = (
    <button
      ref={ref}
      type={type}
      style={
        variant === "primary"
          ? {
              // 禁用时**不写** background：内联 style 的优先级高于 `disabled:bg-slate-300`，
              // 从前禁用的发送按钮仍是角色强调色（看着像能点，实际点不动）——
              // "禁用了但看起来能用"正是这套变体要消灭的那一族。
              background: disabled ? undefined : "var(--accent)",
              // hover 的深一档：同色相压暗 12%（浏览器端算，不用两份 CSS）
              // —— 悬停态用 CSS 变量写不了 :hover，所以走 filter。
            }
          : undefined
      }
      onMouseEnter={
        variant === "primary" && !disabled
          ? (e) => {
              e.currentTarget.style.filter = "brightness(0.9)";
            }
          : undefined
      }
      onMouseLeave={
        variant === "primary"
          ? (e) => {
              e.currentTarget.style.filter = "";
            }
          : undefined
      }
      className={`rounded-lg font-medium transition-colors ${VARIANTS[variant]} ${SIZES[size]} ${className}`}
      disabled={disabled}
      {...rest}
    >
      {children}
    </button>
  );
  if (!disabled || !disabledHint) return button;
  return (
    <span className="inline-flex flex-col items-start gap-0.5">
      {button}
      <span className="text-10 leading-tight text-slate-400">
        {disabledHint}
      </span>
    </span>
  );
});

export default Button;
