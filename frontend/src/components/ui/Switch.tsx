import type { ReactNode } from "react";

/**
 * 开关（插件启停、每轮注入、主动开口分支等）：`role="switch"` + `aria-checked`，键盘可达。
 *
 * 与 `<input type="checkbox">` 的分工：**一个布尔状态的立即生效**用开关；从一组里挑若干
 * 个（工具白名单、思考档位）用复选框 —— 那是选择，不是开合，语义不能混。
 *
 * `label` 同时是**可见文案**与可访问名：从前只有 `aria-label`，而换成开关的那几处文案
 * 本来就是可见的 `<span>`（原来是 `<label>` 包着复选框、点文字也能切）。所以文案渲染在
 * 按钮**里面** —— 读屏拿到名字，点文字也照样切，行为与旧 `<label>` 一致。
 * 只有纯图标开关才传 `ariaLabel`（没有可见文案可读）。
 *
 * `disabled`：不可用时**不响应点击**且仍被读屏认出是禁用态 —— 从前没有这一格，几处
 * "跟着父开关变灰"的入口只能退回 `<input disabled>`，语义就被拆成两套。
 */
export default function Switch({
  checked,
  onChange,
  label,
  ariaLabel,
  disabled = false,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  /** 可见文案（同时作为可访问名）。纯图标开关可不传。 */
  label?: ReactNode;
  /** 只有纯图标开关需要它：可见文案为空时的可访问名。 */
  ariaLabel?: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      aria-disabled={disabled || undefined}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`inline-flex shrink-0 items-center gap-2 text-left disabled:cursor-not-allowed disabled:opacity-40 ${
        disabled ? "" : "cursor-pointer"
      }`}
    >
      <span
        className={`relative h-6 w-11 shrink-0 rounded-full transition-colors ${
          checked ? "bg-green-500 dark:bg-green-600" : "bg-slate-300"
        }`}
      >
        <span
          className="absolute top-0.5 left-0.5 h-5 w-5 rounded-full bg-surface shadow transition-transform"
          style={{ transform: checked ? "translateX(20px)" : "none" }}
        />
      </span>
      {label}
    </button>
  );
}
