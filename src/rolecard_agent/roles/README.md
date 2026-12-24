# roles

角色卡：内置卡播种、**按主人隔离**的读写、会话与角色的绑定。

## 入口

- `service.py:248` 的 `RoleCardService(conn)`：进程内唯一入口。`scoped(user_id) -> RoleCards` 拿到某个主人
  眼里的卡集合；`RoleCards`（`service.py:113`）是 `role_card` 表的**唯一读路径**，归属规则只有一条
  `WHERE user_id = ?`，没有例外。
- `seed.py:30` 的 `DEFAULT_ROLE_ID`——新会话没有指定角色时落到 `general_assistant`。

## 职责

管：角色卡的增删改查（`list_roles` / `get` / `exists` / `create` / `update` / `delete`）、
内置卡播种（`seed_builtins`，upsert 幂等，改提示词无需迁移）、域播种（`seed_domain_roles`，返回写入条数）、
会话当前角色（`set_thread_role` / `current_thread_role`）、内置卡保护（删内置卡抛 `BuiltinRoleProtected`）。

不管：
- 会话行本身 → `../storage/README.md` 的 `threads.py`（本包只调 `set_current_role`）。
- 角色的路由与响应形状 → `../api/README.md`、`../contracts/README.md`。
- 域要种哪些角色 → 由 `DomainSpec.seed_roles` 提供，见 `../domains/README.md`。

内置卡今天**不算公共资产**：每台实例为自己的主人播种一份。要做「公共模板 + 每人覆盖」得先把
`role_id` 主键改成 `(user_id, role_id)`——那是整表重建 + 会话/记忆/收件箱引用改造，不是加一列。

## 依赖

- 依赖：`base`（`audit.AuditTrail`、`identity.DEFAULT_USER_ID`、`scopes.UPLOAD_SCOPE`）、`storage`。
- 被依赖：`api`、`domains`、`features`、`core`。
- **不依赖 `core`**——这是分层契约要求的方向，改这里不要引入 `core`。

## 接口

本包 `__init__.py` 只有一行 docstring，**没有 `__all__`**：

- `service.RoleCardService(conn)`：`scoped(user_id)`、`seed_builtins(roles=BUILTIN_ROLES, *, user_id) -> int`、
  `seed_domain_roles(roles, *, user_id) -> int`、`set_thread_role(...)`、`current_thread_role(thread_id) -> str`
- `service.RoleCards`：`list_roles() -> list[RoleCard]`、`get(role_id) -> RoleCard`、`exists(role_id) -> bool`、
  `create(data: RoleCardCreate, *, is_builtin=False) -> RoleCard`、`update(role_id, data: RoleCardUpdate) -> RoleCard`、
  `delete(role_id) -> None`
- 异常：`RoleError`、`RoleNotFound`、`RoleAlreadyExists`、`BuiltinRoleProtected`（均继承 `RoleError`）
- `models.RoleCard` / `RoleCardCreate` / `RoleCardUpdate`（pydantic，带 `_check_scopes` 等校验器）
- `seed.DEFAULT_ROLE_ID`、`seed.BUILTIN_ROLES: tuple[RoleCardCreate, ...]`

## 测试

`pytest tests/unit/test_roles_service.py -q`

旁证（归属 `domains`，但覆盖本包的播种与隔离）：`pytest tests/unit/test_roles_seed.py tests/unit/test_identity_scoping.py -q`

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`
