# core/domain

域运行时的数据与查询服务：域记录的读写（`DomainDataService`）与领域查询协议
（`DomainQueryService`）。域自身的 `SPEC` 自描述与装配在 `domains/`，这里只管装好之后
的数据面。

## 入口

- `domain_data.py:24` 的 `DomainDataService(conn)`：通用域记录的读写服务。
- `domain_service.py:29` 的 `DomainQueryService(Protocol)`：领域查询的接缝协议。

## 职责

管：域记录的读写接线与查询协议。

不管：
- 域的 `SPEC` 定义与装配 → `domains/spec.py`。
- 具体表的 SQL → `storage/`（本包只做服务编排）。

## 依赖

- 依赖：`base`、`storage`、`roles`。
- 被依赖：`api/routers/`（域记录路由）、`core/agent/`。

## 接口

`DomainDataService`（`domain_data.py`）、`DomainQueryService`（`domain_service.py`）；
方法签名以定义处为准。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_domain_data.py -q
```
