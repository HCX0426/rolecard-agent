// 「运行环境」子页签（P3-1 第二刀：从 pages/SettingsPage.tsx **逐字搬来**，正文一字未动；
// 等价证明同 MemoryPanel：整页 DOM 驱动，382 支用例数一字不变；tsc 守 import 面）。
import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type QuietStatus,
  type RuntimeItem,
  type RuntimePayload,
} from "../api";
import QuietLine from "./QuietLine";
import { Card, Button } from "./ui";
import { failureStatus, savedButNotLive } from "../lib/errors";
import { useAsyncAction } from "../hooks/useAsyncAction";

// ---------------------------------------------------------------- 运行环境（可改 + 只读混合）

export function RuntimePanel() {
  const [data, setData] = useState<RuntimePayload | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [baseline, setBaseline] = useState<Record<string, string>>({});
  const [err, setErr] = useState("");
  const [saved, setSaved] = useState("");
  // 保存的 busy/catch 交给 useAsyncAction：失败统一落成"保存失败：<原因>"写进 err。
  // 从前这里手抄一套 try/catch/finally，而 hook 有测试却零调用（接口表达不了带前缀的
  // 局部错误态，现在补上了）。
  const { busy, run } = useAsyncAction((text: string) => setErr(`保存失败：${text}`));
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const savedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // 「她此刻为什么静默」（`S-8`）：读收件箱那份负载里后端算好的 `quiet`，不自己推时间。
  const [quiet, setQuiet] = useState<QuietStatus[]>([]);

  const loadQuiet = useCallback(
    () =>
      api
        .get<{ quiet?: QuietStatus[] }>("/api/reachouts")
        .then((p) => setQuiet(p.quiet ?? []))
        .catch(() => setQuiet([])), // 这一格读不到就不显示，不该把整页报成"加载失败"
    [],
  );

  const absorb = useCallback((p: RuntimePayload) => {
    setData(p);
    const d: Record<string, string> = {};
    const b: Record<string, string> = {};
    for (const g of p.groups ?? []) {
      for (const it of g.items ?? []) {
        if (it.kind !== "ro") {
          d[it.key ?? ""] = it.override_value ?? "";
          b[it.key ?? ""] = it.override_value ?? "";
        }
      }
    }
    setDraft(d);
    setBaseline(b);
  }, []);

  const load = useCallback(() => {
    setLoading(true);
    setErr("");
    return api
      .get<RuntimePayload>("/api/settings/runtime")
      .then(absorb)
      .catch((e) => setErr(failureStatus("加载", e)))
      .finally(() => setLoading(false));
  }, [absorb]);

  useEffect(() => {
    void load();
    void loadQuiet();
  }, [load, loadQuiet]);

  useEffect(
    () => () => {
      if (savedTimer.current) clearTimeout(savedTimer.current);
    },
    [],
  );

  const changedCount = Object.keys(draft).filter((k) => draft[k] !== baseline[k]).length;

  // 运行环境的覆盖草稿只活在内存里：页签切换是常驻挂载（不丢），但刷新/关页会静默丢。
  // 只有真改了才拦一下，保存成功（changedCount 归零）或卸载即解除。
  useEffect(() => {
    if (changedCount === 0) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [changedCount]);

  async function save() {
    const values: Record<string, string | null> = {};
    for (const k of Object.keys(draft)) {
      if (draft[k] !== baseline[k]) values[k] = draft[k] === "" ? null : draft[k];
    }
    if (Object.keys(values).length === 0) return;
    setErr("");
    await run(async () => {
      const payload = await api.put<RuntimePayload>("/api/settings/runtime", { values });
      absorb(payload);
      // 静默状态要跟着刷一次：改了「开口间隔」，那句"不足 N 分钟"与下一次的时刻都是它算的。
      void loadQuiet();
      // 覆盖值已经落库；但热重建可能失败（后端会把它降级成 `reloaded: false`）。
      // 那种情况下喊「已保存并生效」是说反话 —— 用户会以为新值在跑，而其实没有。
      setSaved(savedButNotLive(payload) ?? "已保存并生效");
      if (savedTimer.current) clearTimeout(savedTimer.current);
      savedTimer.current = setTimeout(() => setSaved(""), 3000);
    });
  }

  if (err && !data) {
    return (
      <div className="mt-6 space-y-3">
        <p className="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700 dark:bg-red-900/30 dark:text-red-300">
          {err}
        </p>
        <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}>
          {loading ? "加载中…" : "重试"}
        </Button>
      </div>
    );
  }
  if (!data) {
    return <p className="mt-6 text-xs text-slate-400">正在加载运行环境…</p>;
  }

  const needle = query.trim().toLowerCase();
  const groups = (data.groups ?? []).flatMap((g) => {
    if (!needle) return [g];
    const groupHit =
      (g.label ?? "").toLowerCase().includes(needle) ||
      (g.key ?? "").toLowerCase().includes(needle);
    if (groupHit) return [g];
    const items = (g.items ?? []).filter((it) =>
      [it.label, it.key, it.field, it.note, it.value, it.default].some((v) =>
        String(v ?? "").toLowerCase().includes(needle),
      ),
    );
    return items.length ? [{ ...g, items }] : [];
  });

  function inputFor(it: RuntimeItem) {
    const key = it.key ?? "";
    const set = (v: string) => setDraft((d) => ({ ...d, [key]: v }));
    if (it.kind === "bool") {
      return (
        <select
          value={draft[key] ?? ""}
          onChange={(e) => set(e.target.value)}
          className="w-28 rounded border border-slate-200 px-1.5 py-1 text-xs"
        >
          <option value="" title={`默认 ${it.default}`}>跟随默认</option>
          <option value="1">开</option>
          <option value="0">关</option>
        </select>
      );
    }
    // 模型名单（动态选项来自模型页后端）→ 勾选组：勾一个算一个，存成逗号串。
    if (it.key === "MODEL_THINKING_MODELS" && it.choices && it.choices.length > 0) {
      const selected = (draft[key] ?? "").split(",").map((s) => s.trim()).filter(Boolean);
      const toggle = (name: string) => {
        const next = selected.includes(name)
          ? selected.filter((n) => n !== name)
          : [...selected, name];
        set(next.join(","));
      };
      return (
        <div className="flex flex-wrap gap-2">
          {it.choices.map((name) => (
            <label key={name} className="flex cursor-pointer items-center gap-1 font-mono text-xs text-slate-600">
              <input
                type="checkbox"
                checked={selected.includes(name)}
                onChange={() => toggle(name)}
                className="accent-blue-600"
              />
              {name}
            </label>
          ))}
        </div>
      );
    }
    // 枚举 → 下拉单选（含"跟随 .env"兜底项）
    if (it.choices && it.choices.length > 0) {
      const current = draft[key] ?? "";
      const extra = current && !it.choices.includes(current) ? [current] : [];
      return (
        <select
          value={current}
          onChange={(e) => set(e.target.value)}
          className="w-40 rounded border border-slate-200 px-1.5 py-1 text-xs"
        >
          <option value="" title={`默认 ${it.value}`}>跟随默认</option>
          {[...it.choices, ...extra].map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
      );
    }
    const type = it.kind === "secret" ? "password" : it.kind === "float" || it.kind === "int" ? "number" : "text";
    return (
      <input
        type={type}
        value={draft[key] ?? ""}
        onChange={(e) => set(e.target.value)}
        placeholder={it.overridden ? `覆盖中：${it.value}` : `未覆盖（当前 ${it.value}）`}
        className="w-56 rounded border border-slate-200 px-1.5 py-1 font-mono text-xs outline-none focus:border-blue-400"
      />
    );
  }

  return (
    <div className="mt-6 space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-11 leading-relaxed text-slate-400">{data.note}</p>
        <div className="flex shrink-0 items-center gap-2">
          {saved && <span className="text-xs text-green-600 dark:text-green-400">{saved}</span>}
          {err && <span className="text-xs text-red-600 dark:text-red-400">{err}</span>}
          <Button variant="primary" onClick={save} disabled={busy || changedCount === 0}
            className="rounded-lg px-3 py-1.5 text-xs font-medium hover:bg-blue-700">
            {busy ? "保存中…" : `保存${changedCount ? `（${changedCount} 项修改）` : ""}`}
          </Button>
        </div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="搜索字段名 / 环境变量 / 说明…"
          aria-label="搜索运行环境字段"
          className="w-64 rounded-lg border border-slate-200 bg-surface px-2.5 py-1.5 text-xs outline-none focus:border-blue-400"
        />
        {needle && (
          <span className="text-11 text-slate-400">
            匹配 {groups.reduce((n, g) => n + (g.items ?? []).length, 0)} 项
          </span>
        )}
      </div>
      {groups.length === 0 && (
        <p className="text-xs text-slate-400">没有匹配「{query.trim()}」的运行环境字段。</p>
      )}
      {groups.map((g) => {
        const open = !collapsed[g.key ?? ""];
        return (
        <Card
          key={g.key}
          className="p-5"
        >
          <h3 className="text-sm font-medium text-slate-900">
            <button
              type="button"
              aria-expanded={open}
              onClick={() =>
                setCollapsed((c) => ({ ...c, [g.key ?? ""]: !c[g.key ?? ""] }))
              }
              className="flex w-full items-center gap-2 text-left"
            >
              <span className="text-xs text-slate-400">{open ? "▾" : "▸"}</span>
              {g.label}
              <span className="text-11 font-normal text-slate-400">
                {(g.items ?? []).length} 项
              </span>
            </button>
          </h3>
          {open && (
          <table className="mt-2 w-full text-xs">
            <tbody>
              {(g.items ?? []).map((it) => (
                <tr key={it.key} className="border-b border-slate-100 last:border-0 dark:border-white/10">
                  <td className="w-40 py-1.5 align-top">
                    <span className="font-medium text-slate-700">{it.label}</span>
                    <span className="ml-1.5 font-mono text-10 text-slate-300">{it.key}</span>
                  </td>
                  <td className="py-1.5 align-top">
                    {/* 主动开口总闸与收件箱折叠窗口是「角色卡」页主动开口卡的单写点：这里
                        只读展示当前生效值，避免同一开关两处可写（架构审计 §3 的控制开关体系）。
                        比对必须用 `field`（保存路径用的稳定身份），**不能用 `key`** —— `key`
                        是 env 名（REACHOUT_ENABLED），以前写成比 env 名的小串，运行环境里
                        其实一直是可编辑的，用例因为 stub 把 key 写成了 field 名而没发现。 */}
                    {it.kind === "ro"
                    || it.field === "reachout_enabled"
                    || it.field === "reachout_merge_days" ? (
                      <span className={`font-mono ${it.changed ? "text-amber-600 dark:text-amber-400" : "text-slate-600"}`}>
                        {it.value}
                      </span>
                    ) : (
                      inputFor(it)
                    )}
                  </td>
                  <td className="py-1.5 align-top text-slate-400">
                    {it.field === "reachout_enabled" || it.field === "reachout_merge_days"
                      ? "在「角色卡」页的主动开口卡修改"
                      : it.note || (it.changed && it.kind === "ro" ? `默认 ${it.default}` : "")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          )}
          {/* 「她此刻为什么静默」只挂在主动开口那一组下面 —— 这一格说的就是上面那三个开关
              此刻的效果。文案与时刻都来自后端（`core/reachout.quiet_status`），前端不自己推。 */}
          {open && g.key === "reachout" && quiet.length > 0 && (
            <ul
              data-testid="quiet-status"
              className="mt-3 space-y-1 border-t border-slate-100 pt-2"
            >
              {quiet.map((q) => (
                <li key={q.role_id} className="text-slate-500">
                  <QuietLine q={q} />
                </li>
              ))}
            </ul>
          )}
        </Card>
        );
      })}
    </div>
  );
}
