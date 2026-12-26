# core/probes

各类连通性与就绪探测：模型目录探测（`model_probe.py`）、服务探测（`service_probe.py`）、
启动就绪检查（`readiness.py`）。探测结果统一成可回读的结构，不给"探测过了却不知道结果"的
静默态。

## 入口

- `model_probe.py:50` 的 `ProbeTarget` / `ProbeResult`、`resolve_target`、`list_model_rows`。
- `service_probe.py`、`readiness.py`：服务探测与就绪探针（签名以定义处为准）。

## 职责

管：拼探测目标、发探测请求、归一结果。

不管：
- 探测按钮的 UI 与确认卡 → `frontend/src/components/AddModelDrawer.tsx`。
- 探测结果落库 → `core/model_settings/`。

## 依赖

- 依赖：`base`、`config`、`core/models`。
- 被依赖：`api/routers/settings.py`（探测端点）、`api/main.py`（启动就绪）。

## 接口

`ProbeTarget`、`ProbeResult`、`resolve_target`、`list_model_rows` 及 `service_probe` /
`readiness` 内的入口函数（以定义处为准）。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_model_probe.py -q
.venv\Scripts\python.exe -m pytest tests/unit/test_ollama_probes.py -q
```
