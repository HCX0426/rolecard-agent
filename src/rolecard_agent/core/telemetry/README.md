# core/telemetry

探针与遥测的一格：`probes.py` 提供 `local_inference_base_url(settings)` —— 本机推理服务的
基址解析，供探测与就绪检查使用，避免在多个探针里各自拼 URL。

## 入口

- `probes.py:42` 的 `local_inference_base_url(settings)`。

## 职责

管：本机推理基址这一格共享读数。

不管：
- 业务 tracer 事件的定义与落盘 → `base/observability.py`。
- 具体探测请求与结果 → `core/probes/`。

## 依赖

- 依赖：`config`（`Settings`）。
- 被依赖：`core/probes/`、`api/main.py` 的就绪检查。

## 接口

`local_inference_base_url(settings: Settings) -> str`

## 测试

无独立测试文件；改动需随 `tests/unit/test_model_probe.py` 人工验证。
