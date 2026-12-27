"""知识库的"建立 / 复用"与"到底有没有东西"两处读数（2026-12-27 补）。

为什么单开一份：`KnowledgeBase.ensure_store`（`rag/retriever.py:317`）与
`collection_counts`（:869）在 `tests/` 里**零引用**（AST 实测）。而它们正好是两处
"写错了不报错"的形状：

  * `ensure_store` 判据是**库文件在不在**（不是客户端建没建）。判反了的后果分两头：
    每轮开机都重建一遍（把 1.2 s 白花在启动上），或"文件在就当库好"从而读到旧库；
  * `collection_counts` 是"索引到底有没有东西"的唯一读数（概览页的 `chunks` 与开机
    种子的判据都读它）。它读的是 chroma 自己的账本，不是 `count()` —— 所以这里判的是
    **它与真实写入条数等值**，外加三条"量不到就回空清单"的诚实边界。

全部落在 `tmp_path` 下的独立 chroma 目录，不碰 `settings.data_root`。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from rolecard_agent.rag.retriever import HashEmbedder, KnowledgeBase

DOC = "胆囊结石随访须知：每 3 到 6 个月复查一次超声。若出现腹痛、发热或黄疸，请及时就医。"
CATALOG = "chroma.sqlite3"


def _kb(root: Path) -> KnowledgeBase:
    """裸建法（`sources_store=None`）：与 `test_rag_size.py` / `test_knowledge_sources.py`
    同一套夹具口径 —— 这两条方法都不碰来源投影表。"""
    return KnowledgeBase(root / "nested" / "chroma", HashEmbedder())


# -- ensure_store：建一次、之后只复用 ------------------------------------------------


def test_ensure_store_creates_the_catalog_once(tmp_path: Path) -> None:
    """新装机那一次：目录可能都还不存在，`ensure_store()` 要把它连库文件一起落出来。

    判据是**盘上的文件**（`chroma.sqlite3` 真的在了），不是"函数返回 True"；同实例再调
    一次必须什么都不做 —— 否则开机路径上每调一次就多起一格 chroma system。
    """
    kb = _kb(tmp_path)
    catalog = kb._chroma_path / CATALOG
    assert not catalog.exists(), "前提：这个目录是干净的"

    assert kb.ensure_store() is True
    assert catalog.is_file(), "返回了 True 却没有库文件 —— 开机那一步等于空转"
    assert kb._chroma_client is not None, "库文件是靠建客户端落出来的，客户端该在"

    assert kb.ensure_store() is False, "库已就绪还重建了一遍"
    kb.close()


def test_ensure_store_reuses_an_existing_store_without_a_client(tmp_path: Path) -> None:
    """库已就绪 ⇒ 返回 False 且**一个客户端都不许建**（"开机提速"的全部意义）。

    这条要的是"文件在 = 库已就绪"这个判据本身：拿另一个实例（新进程的形状）去问，
    它只该 stat 一下文件，不该把 chromadb 导进来再起 PersistentClient。
    """
    first = _kb(tmp_path)
    assert first.ensure_store() is True
    first.close()

    second = _kb(tmp_path)
    assert second._chroma_client is None

    assert second.ensure_store() is False
    assert second._chroma_client is None, "文件已在却把客户端建出来了 —— 开机白花那 1.2 s"
    second.close()


def test_ensure_store_does_not_rebuild_what_is_already_indexed(tmp_path: Path) -> None:
    """复用不是"重建"：索引过的分块必须在 `ensure_store()` 之后**还在、还读得回**。

    这是"建错了要么每次重建、要么读到旧库"的另一半：上面那条钉"不重建"，这条钉"库里
    的东西没被这一问碰掉"，顺带把跨实例复用（新实例直接读到上一实例写的集合）钉上。
    """
    first = _kb(tmp_path)
    assert first.ensure_store() is True
    chunks = first.index("notes", "t1", DOC)
    assert chunks >= 1
    first.close()

    second = _kb(tmp_path)
    assert second.ensure_store() is False, "有内容的库被当成'没建过'"

    assert second.collection_counts() == [("notes", chunks)], "复用之后读到的账不对"
    hits = second.search(["notes"], "胆囊结石复查", k=1)
    assert hits and "胆囊" in hits[0].text, f"库还在但检索不到原文：{hits}"
    second.close()


# -- collection_counts：索引到底有没有东西 ------------------------------------------


def test_collection_counts_matches_what_was_written(tmp_path: Path) -> None:
    """读数与真实写入**等值**：每个集合的分块数 = `index()` 报的条数，空集合落 0。

    还钉两条读法约定：库没建过时回空清单（不是抛），清单按集合名排序（概览页与种子的
    稳定输出），且与 `describe()` 的 `chunks` 是同一个数（两处不许各算一遍）。
    """
    kb = _kb(tmp_path)
    assert kb.collection_counts() == [], "库还没建过就该回空清单"

    kb.create_scope("zeta_empty")
    notes = kb.index("notes", "t1", DOC)
    other = kb.index("alpha", "t2", DOC + DOC)
    assert notes >= 1 and other >= 1

    counts = kb.collection_counts()
    assert counts == sorted(counts, key=lambda pair: pair[0]), f"没按集合名排序：{counts}"
    assert dict(counts) == {"alpha": other, "notes": notes, "zeta_empty": 0}, counts
    assert {r["scope"]: r["chunks"] for r in kb.describe()} == dict(counts)
    kb.close()


def test_collection_counts_follows_reset(tmp_path: Path) -> None:
    """重建作用域之后它必须**当场**改口：这个读数是"索引有没有东西"，不是"曾经有没有"。"""
    kb = _kb(tmp_path)
    kb.index("notes", "t1", DOC)
    kb.create_scope("kept")
    assert dict(kb.collection_counts()) == {"kept": 0, "notes": 1}

    kb.reset_scope("notes")

    assert kb.collection_counts() == [("kept", 0)], "清空之后读数还留着旧集合"
    kb.close()


def test_collection_counts_is_honest_when_the_ledger_is_unreadable(tmp_path: Path) -> None:
    """三种"量不到"都必须落到空清单（同 `source_pairs` / `collection_bytes` 的口径）。

    为什么不许抛：它挂在开机路径上（种子判据），抛一次就把"暂时读不到"变成"起不来"。
    三种真实形状：文件不是 sqlite / 是 sqlite 但缺 segments·embeddings 两表 / 目录不存在。
    """
    root = tmp_path / "chroma"
    corrupt = root / "corrupt"
    corrupt.mkdir(parents=True)
    (corrupt / CATALOG).write_text("this is not a database", encoding="utf-8")
    assert KnowledgeBase(corrupt, HashEmbedder()).collection_counts() == []

    legacy = root / "legacy"
    legacy.mkdir()
    con = sqlite3.connect(legacy / CATALOG)
    con.execute("CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT)")
    con.commit()
    con.close()
    assert KnowledgeBase(legacy, HashEmbedder()).collection_counts() == []

    assert KnowledgeBase(root / "absent", HashEmbedder()).collection_counts() == []
