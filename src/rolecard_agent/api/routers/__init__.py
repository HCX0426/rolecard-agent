"""路由分包：把 `main.py` 曾经内联的端点按职责拆成 16 组 router（各导出一个 `router`）。

分组原则按"谁会一起改"而不是按 URL 前缀：
  roles / settings（四个子模块 + 聚合壳）/ services / mcp / workspace / approvals —— 管理面配置
  sessions / chat 相关 —— 会话与对话（含上传，因为上传是"往会话里塞东西"）
  domains —— 域注册表与通用记录通路（`/api/domains/{id}/records`，原 `records` 组已并入）
  console / health / local_service / sync / reachouts / pets / appearance / shell_release
          —— 观测、运维、双机同步、主动开口、桌宠与发布线

每个模块可独立读、独立改；共享状态通过 `api.deps.get_context` 注入，不靠闭包。
**加端点时新建或扩充对应模块，不要把端点写回 `main.py`。**
"""
