"""Export the FastAPI OpenAPI schema for frontend type generation (P1).

用法：
    python scripts/tools/export_openapi.py            # 刷新入库副本 frontend/openapi.json
    python scripts/tools/export_openapi.py --check    # 现导出对账入库副本（漂移=红）

为什么要入库一份（frontend/openapi.json）：前端类型生成物 `schema.gen.ts` 与它同一次提交
走 —— 漂移检查两端各有一份事实，判据只认"入库的 json == 现导出的 json"。build/ 在
gitignore 里，判据不读 gitignore 的东西（第六条规矩）。

为什么不用运行中的服务拉 /openapi.json：那要先起服务、再处理端口与鉴权；`create_app()`
不连网（模型构造惰性），直接拿 app.openapi() 是同一份事实、少一层进程编排。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import pathlib
import shutil
import sys
import tempfile
import time

# 中文与「❌」在管道输出上会撞 GBK（`console encoding` 尺子盯这个；同 scan_secrets.py 的形状）
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

REPO_COPY = ROOT / "frontend" / "openapi.json"


def export_schema() -> dict:
    """导出 OpenAPI。临时库落 `TemporaryDirectory`：从前是裸 `mkdtemp()`，每跑一次门禁
    的「openapi 契约」步就在 `%TEMP%` 留一个匿名目录（本机实测攒了 5 个
    `openapi-export.db`）。`app.openapi()` 纯读路由与模型、不碰库文件，所以读完即可回收。

    但**库文件不是读完就松手的**：`create_app()` 开的连接挂在装配根上，`app.openapi()`
    之后它还在（实测单靠重试也撞 `WinError 32`：句柄不会自己过期）。所以先走仓库现成的
    `app.state.ctx.runtime.shutdown()`（同 `test_api_surface` / `test_wal_hygiene` 的
    teardown），再回收目录。删不掉要出声，不是 `ignore_cleanup_errors` —— 静默放过的
    正是这次要修的那种"看起来在收"。
    """
    from rolecard_agent.api.main import create_app

    tmp = tempfile.mkdtemp(prefix="rc_openapi_")
    app = None
    try:
        app = create_app(sqlite_path=pathlib.Path(tmp) / "openapi-export.db")
        return app.openapi()
    finally:
        if app is not None:
            app.state.ctx.runtime.shutdown()
            _reap_dead_thread_connections(app)
        # Windows 上 sqlite 的句柄回收有延迟：shutdown 之后仍可能短暂占用，留几次重试。
        for attempt in range(5):
            if not pathlib.Path(tmp).exists():
                break
            shutil.rmtree(tmp, ignore_errors=True)
            if not pathlib.Path(tmp).exists():
                break
            time.sleep(0.1 * (attempt + 1))
        if pathlib.Path(tmp).exists():
            raise RuntimeError(f"临时库收不掉（句柄还开着？）：{tmp}")


def _reap_dead_thread_connections(app: object) -> None:
    """收掉**已退出线程**留下的那几格 sqlite 连接（见 `gen_response_models` 同名函数的理由）。

    `ThreadLocalConnection.close()` 只收本线程那一格（`R102-02` 的纪律）。而 starlette
    的请求线程是临时的：`create_app()` 里的请求跑完线程就没了，`_created` 里那几格却还在，
    库文件因此删不掉。只碰 `threading.enumerate()` 里**已经不在**的线程。
    """
    import threading

    runtime = getattr(getattr(app, "state", None), "ctx", None)
    conn = getattr(getattr(getattr(runtime, "runtime", None), "assembly", None), "conn", None)
    created = getattr(conn, "_created", None)
    if not isinstance(created, dict) or not created:
        return
    alive = {t.ident for t in threading.enumerate()}
    lock = getattr(conn, "_lock", None)
    if lock is not None:
        lock.acquire()
    try:
        for ident in [i for i in created if i not in alive]:
            stale = created.pop(ident)
            with contextlib.suppress(Exception):  # 收尾路径，删库才是判据
                stale.close()
    finally:
        if lock is not None:
            lock.release()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只比对，不写盘")
    args = parser.parse_args()

    fresh = export_schema()
    fresh_text = json.dumps(fresh, ensure_ascii=False, indent=1, sort_keys=True) + "\n"

    if args.check:
        if not REPO_COPY.exists():
            print(f"❌ {REPO_COPY} 不存在 —— 先跑一次不带 --check 的导出并提交")
            return 1
        committed = REPO_COPY.read_text(encoding="utf-8")
        if committed != fresh_text:
            print("❌ OpenAPI 契约漂移：入库的 frontend/openapi.json 与现导出不一致。")
            print("   修法：python scripts/tools/export_openapi.py 然后重新生成前端类型")
            print("   （cd frontend && npm run api:types），两者与代码改动同一次提交。")
            return 1
        print(f"OK OpenAPI 契约与代码同步（{len(fresh.get('paths', {}))} 路径）")
        return 0

    REPO_COPY.write_text(fresh_text, encoding="utf-8", newline="\n")
    print(f"written {REPO_COPY} ({len(fresh.get('paths', {}))} 路径)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
