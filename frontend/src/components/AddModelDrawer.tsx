// 添加模型抽屉（设置 → 模型 → 〔+ 添加模型〕）。
//
// 一条流水线：选供应商 → 选模型名（能拉列表就拉，拉不到退回手填）→ 〔测试连接〕通过才让〔加入〕。
// 为什么值得做这么重：以前"加完就热重建"，配错的行会让下一轮对话静默走回退链 —— 用户看到的
// 是"它突然变笨了"，查不到原因。测连门禁把错误压在添加那一刻（审计台账汇编·模型页设计稿篇 §2）。
//
// 三条纪律：
//   * 选已配好的供应商时**不问 key**（凭据在组上，服务端自己取，从不在网络上往返）；
//   * 〔测试连接〕只做免费的事（问一次模型列表），不烧配额、不外发图片；
//   * 能力探测是**显式**的第二步：确认卡上写清"几次调用 / 图片会不会离开本机"，
//     视觉默认不勾 —— 图片外发是本项目最硬的一条红线。
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  type MagpieModelInfo,
  type ModelCatalog,
  type ModelProvider,
  type ProbeOutcome,
  type ProviderGroup,
} from "../api";
import { Button, Modal, Switch } from "./ui";
import { describeError, failureStatus, savedButNotLive } from "../lib/errors";

/** 供应商来源：已配置的凭据组（沿用 key）或目录里的新供应商（要填 key）。 */
type Source =
  | { kind: "group"; id: string }
  | { kind: "new"; provider: string; base_url: string; api_key: string };

type TestState =
  | { phase: "idle" }
  | { phase: "testing" }
  | { phase: "ok"; listed: boolean | null; detail: string }
  | { phase: "failed"; detail: string };

const GROUP_SOURCE = "__group__";

export function AddModelDrawer({
  open,
  onClose,
  groups,
  catalog,
  onAdded,
}: {
  open: boolean;
  onClose: () => void;
  groups: ProviderGroup[];
  catalog: ModelProvider[];
  onAdded: (name: string) => void;
}) {
  const [source, setSource] = useState<Source>(() => defaultSource(groups, catalog));
  const [model, setModel] = useState("");
  const [models, setModels] = useState<string[]>([]);
  // 网关目录（只有 magpie 档有）：id -> 显示名 / 上下文窗口。`models` 是它的投影，
  // 两份分开存是因为副标题是"锦上添花"—— 别的供应商没有这份，下拉照旧只显示 id。
  const [magpieRows, setMagpieRows] = useState<MagpieModelInfo[]>([]);
  const [listNote, setListNote] = useState("");
  const [test, setTest] = useState<TestState>({ phase: "idle" });
  const [probing, setProbing] = useState(false);
  const [probe, setProbe] = useState<ProbeOutcome | null>(null);
  const [wantTools, setWantTools] = useState(false);
  // 视觉默认 false：勾它意味着"把一张测试图发给这家供应商"。
  const [wantVision, setWantVision] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // POST 已成功、但能力标记 PATCH 失败：模型已经在库里，不能报"加入失败"骗用户再点
  // （会撞重名）。保留抽屉、标成已加入并展示这半截失败；之后可在模型卡片上补测。
  const [addedName, setAddedName] = useState("");
  const [addedWarning, setAddedWarning] = useState("");
  // 用户有没有亲手改过 key。预填只在没改过时发生：改过之后再换供应商，
  // 输入框归空而不是被目录的 hint 顶掉他刚打的东西。
  const [keyTouched, setKeyTouched] = useState(false);

  // 每次改动来源/端点/key，上一次的测试结论就作废了 —— 门禁不能拿旧结论放行新配置。
  const invalidate = useCallback(() => {
    setTest({ phase: "idle" });
    setModels([]);
    setMagpieRows([]);
    setListNote("");
    setProbe(null);
  }, []);

  useEffect(() => {
    if (!open) {
      setSource(defaultSource(groups, catalog));
      setModel("");
      setTest({ phase: "idle" });
      setModels([]);
      setMagpieRows([]);
      setListNote("");
      setProbe(null);
      setWantTools(false);
      setWantVision(false);
      setError("");
      setBusy(false);
      setAddedName("");
      setAddedWarning("");
      setKeyTouched(false);
    }
  }, [open, groups, catalog]);

  const target = useMemo(() => sourcePayload(source, model), [source, model]);
  const pickGroup = source.kind === "group" ? groups.find((g) => g.id === source.id) : undefined;
  const hint =
    source.kind === "new"
      ? catalog.find((p) => p.id === source.provider)?.base_url_hint ?? ""
      : pickGroup?.base_url ?? "";

  async function fetchModels() {
    setBusy(true);
    setError("");
    try {
      const res = await api.post<ModelCatalog>(
        "/api/settings/models/catalog",
        sourcePayload(source, ""),
      );
      setModels(res.models);
      setMagpieRows(res.catalog ?? []);
      // online 只有 magpie 档才有：false 说明这个端口上答话的不是网关（或根本没起）。
      // 它不是"失败"——列表可能照旧拉到了，只是得让用户知道自己在连谁。
      setListNote(
        res.online === false
          ? `${res.detail || "magpie 网关未运行"} —— 可以照旧手填模型名，或先启动网关。`
          : res.reachable
            ? res.models.length
              ? ""
              : "这个端点没返回模型列表，请手填模型名。"
            : `拉列表失败：${res.detail || "端点没有响应"} —— 确认名称无误可以直接手填。`,
      );
    } catch (e) {
      setError(failureStatus("拉取模型列表", e));
    } finally {
      setBusy(false);
    }
  }

  async function runTest() {
    setTest({ phase: "testing" });
    try {
      const res = await api.post<ProbeOutcome>("/api/settings/models/probe", target);
      setTest(
        res.reachable
          ? { phase: "ok", listed: res.model_listed, detail: res.detail }
          : { phase: "failed", detail: res.detail || "端点没有响应" },
      );
    } catch (e) {
      setTest({ phase: "failed", detail: describeError(e) });
    }
  }

  async function runCapabilityProbe() {
    setProbing(true);
    setError("");
    try {
      const res = await api.post<ProbeOutcome>("/api/settings/models/probe", {
        ...target,
        test_tools: wantTools,
        test_vision: wantVision,
      });
      setProbe(res);
      setTest(
        res.reachable ? { phase: "ok", listed: res.model_listed, detail: res.detail } : test,
      );
    } catch (e) {
      setError(failureStatus("探测", e));
    } finally {
      setProbing(false);
    }
  }

  async function add() {
    setBusy(true);
    setError("");
    setAddedWarning("");
    try {
      const res = await api.post<{ added: { name: string }; reloaded?: boolean; reload_error?: string }>(
        "/api/settings/models",
        target,
      );
      const name = res.added.name;
      // 加进去了，但热重建失败：这台模型**暂时还用不了**。必须在这里说，否则用户以为
      // 加完就能选它，下一轮对话却报错。后端从 500 降级成 200 + reloaded:false。
      const notLive = savedButNotLive(res);
      if (notLive) {
        setAddedName(name);
        setAddedWarning(`${notLive}。可先关闭本抽屉，修好之后再存一次。`);
        onAdded(name);
        return;
      }
      if (probe && (probe.tools !== null || probe.vision !== null)) {
        try {
          await api.patch(`/api/settings/models/${name}/capabilities`, {
            supports_tools: probe.tools,
            supports_vision: probe.vision,
          });
        } catch (e) {
          setAddedName(name);
          setAddedWarning(
            `模型 ${name} 已加入，但能力标记没写上：${describeError(e)}。可先关闭本抽屉，之后在模型卡片上点「探测」补测。`,
          );
          onAdded(name);
          return;
        }
      }
      onAdded(name);
      onClose();
    } catch (e) {
      setError(failureStatus("加入", e));
    } finally {
      setBusy(false);
    }
  }

  const tested = test.phase === "ok";
  return (
    <Modal
      open={open}
      onClose={onClose}
      variant="drawer"
      title="添加模型"
      footer={
        <>
          <Button variant="outline" onClick={runTest} disabled={test.phase === "testing"}>
            {test.phase === "testing" ? "测试中…" : "测试连接"}
          </Button>
          <Button
            onClick={add}
            disabled={!tested || !model.trim() || busy || !!addedName}
            disabledHint={
              addedName
                ? "这个模型已经加入 —— 关闭抽屉即可，能力标记可在卡片上补测"
                : !model.trim()
                  ? "先选或填一个模型名"
                  : tested
                    ? ""
                    : "先测试通过才能加入（点左边的「测试连接」）"
            }
          >
            {addedName ? "已加入" : busy ? "加入中…" : "加入"}
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        <section>
          <label className="text-xs font-medium text-slate-500">
            1 · 供应商
          </label>
          <select
            className="mt-1.5 w-full rounded-lg border border-slate-200 bg-surface px-2.5 py-2 text-sm"
            value={source.kind === "group" ? `${GROUP_SOURCE}${source.id}` : `__new__${source.provider}`}
            onChange={(e) => {
              const v = e.target.value;
              if (v.startsWith(GROUP_SOURCE)) {
                setSource({ kind: "group", id: v.slice(GROUP_SOURCE.length) });
              } else {
                const id = v.slice("__new__".length);
                setSource({
                  kind: "new",
                  provider: id,
                  base_url: "",
                  api_key: keyTouched ? "" : apiKeyHint(id, catalog),
                });
              }
              invalidate();
            }}
          >
            {groups.length > 0 && (
              <optgroup label="已配置的凭据（沿用已存 key）">
                {groups.map((g) => (
                  <option key={g.id} value={`${GROUP_SOURCE}${g.id}`}>
                    {g.label} · {g.base_url || "默认端点"}
                  </option>
                ))}
              </optgroup>
            )}
            <optgroup label="新增一家供应商">
              {catalog.map((p) => (
                <option key={p.id} value={`__new__${p.id}`}>
                  {p.label}
                </option>
              ))}
            </optgroup>
          </select>
          {source.kind === "new" && (
            <div className="mt-2 space-y-2">
              <p className="text-11 leading-relaxed text-slate-400">
                下面这两格存进<b>厂商</b>那一层：同一家厂商的多个模型共用一把密钥与一个端点。
              </p>
              <input
                value={source.base_url}
                onChange={(e) => {
                  setSource({ ...source, base_url: e.target.value });
                  invalidate();
                }}
                placeholder={hint || "base_url（留空=该厂商默认端点）"}
                className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-sm"
              />
              {needsKey(source.provider, catalog) && (
                <input
                  type="password"
                  value={source.api_key}
                  onChange={(e) => {
                    setKeyTouched(true);
                    setSource({ ...source, api_key: e.target.value });
                    invalidate();
                  }}
                  placeholder="api_key（只存本机，保存后不再回显明文）"
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-2 text-sm"
                />
              )}
            </div>
          )}
        </section>

        <section>
          <div className="flex items-center gap-2">
            <label className="text-xs font-medium text-slate-500">
              2 · 模型名
            </label>
            <Button size="sm" variant="ghost" onClick={fetchModels} disabled={busy}>
              {models.length ? "重新拉列表" : "拉取模型列表"}
            </Button>
          </div>
          <input
            value={model}
            onChange={(e) => {
              setModel(e.target.value);
              invalidate();
            }}
            placeholder="如 deepseek-ai/DeepSeek-V4-Flash 或 qwen3-vl:8b"
            className="mt-1.5 w-full rounded-lg border border-slate-200 px-2.5 py-2 font-mono text-sm"
          />
          {models.length > 0 && (
            <div className="mt-2 max-h-40 overflow-y-auto rounded-lg border border-slate-200">
              {models
                .filter((m) => !model || m.toLowerCase().includes(model.toLowerCase()))
                .map((m) => {
                  const hint = modelHint(magpieRows.find((row) => row.id === m));
                  return (
                    <button
                      key={m}
                      type="button"
                      onClick={() => {
                        setModel(m);
                        invalidate();
                      }}
                      className={`block w-full px-2.5 py-1.5 text-left hover:bg-slate-50 ${
                        m === model ? "bg-blue-50 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300" : ""
                      }`}
                    >
                      <span className="block font-mono text-xs">{m}</span>
                      {hint && (
                        <span className="block text-11 text-slate-400">{hint}</span>
                      )}
                    </button>
                  );
                })}
            </div>
          )}
          {listNote && (
            <p className="mt-1.5 text-11 text-slate-400">{listNote}</p>
          )}
        </section>

        <section>
          <label className="text-xs font-medium text-slate-500">
            3 · 能力探测（可选）
          </label>
          <p className="mt-1 text-11 leading-relaxed text-slate-400">
            不测也能加入 —— 徽章会显示 <b>?</b>（没测过），之后在卡片上随时补测。
          </p>
          {/* 两个独立的能力位都是布尔开关（各自有/无），用 Switch（role="switch"）。
              文案里有 <b> 强调，所以 label 收 ReactNode —— 换成字符串会把强调丢掉。 */}
          <div className="mt-2">
            <Switch
              checked={wantTools}
              onChange={setWantTools}
              label={
                <span className="text-xs">
                  测工具调用（向该端点发 <b>1 次</b>请求，云端算配额）
                </span>
              }
            />
          </div>
          <div className="mt-1.5">
            <Switch
              checked={wantVision}
              onChange={setWantVision}
              label={
                <span className="text-xs">
                  测视觉（<b>会把一张 16×16 测试图发给该供应商</b>；本地 Ollama 免费且不出机）
                </span>
              }
            />
          </div>
          {(wantTools || wantVision) && (
            <Button
              size="sm"
              variant="outline"
              className="mt-2"
              onClick={runCapabilityProbe}
              disabled={probing || !tested}
              disabledHint={tested ? "" : "先测试通过才能探测"}
            >
              {probing ? "探测中…" : "开始探测"}
            </Button>
          )}
          {probe && (
            <p className="mt-2 rounded-lg bg-slate-50 px-2.5 py-2 text-11 leading-relaxed text-slate-500">
              工具：{tri(probe.tools)} · 视觉：{tri(probe.vision)}
              {probe.vision_source === "uploaded-image" && "（已外发测试图）"}
              {probe.vision_source === "free-metadata" && "（来自引擎自报的能力，未外发）"} ·
              本次调用 {probe.calls_used} 次
              {probe.detail && <><br />{probe.detail}</>}
            </p>
          )}
        </section>

        {test.phase === "testing" && (
          <p className="text-xs text-slate-400">
            <span className="mr-1.5 inline-block h-2 w-2 animate-pulse rounded-full bg-amber-400 align-middle" />
            正在连接…
          </p>
        )}
        {test.phase === "ok" && (
          <p className="rounded-lg bg-green-50 px-3 py-2 text-xs text-green-700 dark:bg-green-900/30 dark:text-green-300">
            连接通过 · {model || "端点可达"}
            {test.listed === false && `（模型名不在它返回的列表里，确认拼写无误即可继续）`}
            {test.detail && <><br />{test.detail}</>}
          </p>
        )}
        {test.phase === "failed" && (
          <p className="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-600 dark:bg-red-900/30 dark:text-red-400">
            连接失败：{test.detail}
          </p>
        )}
        {error && (
          <p className="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-600 dark:bg-red-900/30 dark:text-red-400">
            {error}
          </p>
        )}
        {addedWarning && (
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-900/30 dark:text-amber-300">
            {addedWarning}
          </p>
        )}
      </div>
    </Modal>
  );
}

function tri(value: boolean | null): string {
  return value === null ? "?" : value ? "✓" : "✗";
}

/** 网关目录行的副标题：显示名 · 上下文窗口 · 最大输出。都没有就返回空串（不显示副标题）。
 *  只做展示 —— 选中的值永远是 `id`，副标题不进任何请求。 */
function modelHint(info: MagpieModelInfo | undefined): string {
  if (!info) return "";
  const ctx = info.context_window ? `${Math.round(info.context_window / 1000)}K 上下文` : "";
  const out = info.max_output_tokens
    ? `最多 ${Math.round(info.max_output_tokens / 1000)}K 输出`
    : "";
  return [info.display_name, ctx, out].filter(Boolean).join(" · ");
}

function needsKey(provider: string, catalog: ModelProvider[]): boolean {
  const entry = catalog.find((p) => p.id === provider);
  // needs_key 是布尔（`R102-16`）—— 从前目录行是 "0"/"1" 字符串，`=== "1"` 与分组行的
  // truthy 判定并存，同一份事实两种读法。契约迁移后它可空（后端没给 = null）：
  // 判不准就按"要 key"走（fail-closed，与原 `: true` 兜底同一语义）。
  return entry?.needs_key ?? true;
}

/** 目录里「可直接用的 key」。目前只有本机网关这档有：它接受任意 key，官方约定写成
 *  `magpie-<应用名>`，这样用量能按名字记到这个项目上。别的供应商没有这一格 ⇒ 空串。 */
function apiKeyHint(provider: string, catalog: ModelProvider[]): string {
  return catalog.find((p) => p.id === provider)?.api_key_hint ?? "";
}

function defaultSource(groups: ProviderGroup[], catalog: ModelProvider[]): Source {
  if (groups.length > 0) return { kind: "group", id: groups[0].id ?? "" };
  const first = catalog.find((p) => !p.needs_key) ?? catalog[0];
  const id = first?.id ?? "openai";
  return { kind: "new", provider: id, base_url: "", api_key: apiKeyHint(id, catalog) };
}

function sourcePayload(source: Source, model: string): Record<string, string | undefined> {
  const base =
    source.kind === "group"
      ? { provider_id: source.id }
      : {
          provider: source.provider,
          ...(source.base_url.trim() ? { base_url: source.base_url.trim() } : {}),
          ...(source.api_key.trim() ? { api_key: source.api_key.trim() } : {}),
        };
  return { ...base, ...(model ? { model } : {}) };
}
