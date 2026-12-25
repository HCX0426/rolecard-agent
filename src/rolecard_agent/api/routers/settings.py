"""设置页路由的聚合入口：按职责拆成四个模块，本文件只做挂载与再导出。

从前这里是 1159 行的单文件（模型页 + 探测 + 运行环境 + 记忆 + 提示词增强），按"谁会一起改"
拆开（2026-12-25）：

  - `settings_models.py`  —— 模型页：读 / 整表保存 / 逐行改（上下文、采样、能力位）/ 增删、
                            供应商目录。凭据只写不回读的语义住在这里。
  - `settings_probes.py`  —— 问一次端点：拉模型目录、测连与能力探测、提示词改写（都不落配置）。
  - `settings_runtime.py` —— 运行环境页签：env 只读分组视图 + 可编辑子集的在线覆盖；密钥掩码。
  - `settings_memory.py`  —— 跨会话记忆：开关与节奏、整桶文本、逐条增删改、合并与模型整理。

**路由表逐字不变**（URL、方法、响应模型、注册顺序）：`router` 把四个子路由的 `routes`
按原文件里的顺序拼成一个**平铺**列表，改顺序会改 `app.routes` 的次序，`test_route_access`
与任何按注册顺序取路由的东西都会跟着变。所以 `/api/prompt/enhance`（原文件里排在所有
settings 端点之后）由 `settings_probes.enhance_router` 单独导出、**最后**拼接。

**为什么是拼 `routes` 而不是 `include_router`**：这个版本的 FastAPI 把 `include_router`
存成惰性的 `_IncludedRouter`，而 `app.routes` 的枚举方（`test_route_access` 的
`_live_routes`）只展开一层。壳里再 `include_router` 就是**两层**，那 21 条路由会从枚举里
整组消失 —— 清单检查会假绿（实测：2026-12-25 拆完 `test_no_manifest_entry_is_dead` 当场红，
报 `/api/prompt/enhance` 匹配不到路由）。拼 `routes` 与原来"一个 router 里 21 条"同形。

再加端点：新建或扩充对应模块，别写回这里。

模块说明（职责 / 依赖 / 测试）住在各模块 docstring 与 `routers/README.md`。
"""

from __future__ import annotations

from fastapi import APIRouter

from rolecard_agent.api.routers.settings_memory import (
    MemoryBody,
    MemoryItemBody,
    MemoryItemPatchBody,
    MemoryMergeBody,
    consolidate_memory,
    delete_memory,
    get_memory,
    merge_memory_item,
    patch_memory_item,
    post_memory_item,
    put_memory,
    remove_memory_item,
)
from rolecard_agent.api.routers.settings_memory import router as memory_router
from rolecard_agent.api.routers.settings_models import (
    AddModelBody,
    BackendSpec,
    CapabilityBody,
    ModelContextBody,
    ModelSamplingBody,
    ModelSettingsBody,
    delete_model,
    get_model_providers,
    get_model_settings,
    patch_model_capabilities,
    patch_model_context,
    patch_model_sampling,
    post_add_model,
    put_model_settings,
)
from rolecard_agent.api.routers.settings_models import router as models_router
from rolecard_agent.api.routers.settings_probes import (
    CatalogBody,
    ProbeBody,
    PromptEnhanceBody,
    TargetBody,
    enhance_prompt,
    enhance_router,
    post_model_catalog,
    post_model_probe,
)
from rolecard_agent.api.routers.settings_probes import router as probes_router
from rolecard_agent.api.routers.settings_runtime import (
    _SECRET_FIELDS,
    RuntimeUpdateBody,
    _display,
    get_runtime_settings,
    put_runtime_settings,
    runtime_payload,
)
from rolecard_agent.api.routers.settings_runtime import router as runtime_router

router = APIRouter()
# 顺序 = 原单文件里的注册顺序（models → probes → runtime → memory → prompt/enhance）。
for _sub in (models_router, probes_router, runtime_router, memory_router, enhance_router):
    router.routes.extend(_sub.routes)

#: 设置页的测试与历史消费者按包名点私有成员（`test_single_sources` 钉 `_SECRET_FIELDS`
#: 与 `config.SECRET_FIELD_NAMES` 是同一个对象），所以壳照样再导出它们。
__all__ = [
    "router",
    "_SECRET_FIELDS",
    "_display",
    "AddModelBody",
    "BackendSpec",
    "CapabilityBody",
    "CatalogBody",
    "MemoryBody",
    "MemoryItemBody",
    "MemoryItemPatchBody",
    "MemoryMergeBody",
    "ModelContextBody",
    "ModelSamplingBody",
    "ModelSettingsBody",
    "ProbeBody",
    "PromptEnhanceBody",
    "RuntimeUpdateBody",
    "TargetBody",
    "consolidate_memory",
    "delete_memory",
    "delete_model",
    "enhance_prompt",
    "get_memory",
    "get_model_providers",
    "get_model_settings",
    "get_runtime_settings",
    "merge_memory_item",
    "patch_memory_item",
    "patch_model_capabilities",
    "patch_model_context",
    "patch_model_sampling",
    "post_add_model",
    "post_memory_item",
    "post_model_catalog",
    "post_model_probe",
    "put_memory",
    "put_model_settings",
    "put_runtime_settings",
    "remove_memory_item",
    "runtime_payload",
]
