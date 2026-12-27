"""ST 角色卡导入器（`features/card_import.py` + `POST /api/roles/import`）的单元测试。

钉住：两条载体（PNG 内嵌 chara / 裸 JSON）、V1/V2 两代形状、字段映射的落点与对账单
（mes_example 不导入、只对账计数；世界书/标签不静默）、role_id 的 slug 规则、端点的
400/409/201 三态。
"""

from __future__ import annotations

import base64
import json
import re
import zlib
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rolecard_agent.api.main import create_app
from rolecard_agent.features.card_import import (
    CardImportError,
    build_st_v2_card,
    load_card_bytes,
    parse_sillytavern_card,
)
from rolecard_agent.roles.models import RoleCard

V1_CARD: dict[str, Any] = {
    "name": "Alice-4B",
    "description": "一位认真的助手。",
    "personality": "温和、直接。",
    "scenario": "一间安静的办公室。",
    "first_mes": "你好呀，今天有什么要查的？",
    "mes_example": (
        "<START>\n{{user}}: 早\n{{char}}: 早呀。今天的安排已经理好了。\n"
        "第二行接着说。\n<START>\n{{user}}: 晚安\n{{char}}: 晚安，明天见。"
    ),
}


def _png_with_chara(card: dict[str, Any]) -> bytes:
    """手工拼一张最小的 PNG：IHDR + 带 chara 数据的 tEXt + IEND（CRC 用 zlib 现算）。"""

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return len(data).to_bytes(4, "big") + ctype + data + crc.to_bytes(4, "big")

    ihdr = (1).to_bytes(4, "big") + (1).to_bytes(4, "big") + bytes([8, 0, 0, 0, 0])
    text = b"chara\x00" + base64.b64encode(json.dumps(card).encode("utf-8"))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"tEXt", text) + chunk(b"IEND", b"")


# ---------------------------------------------------------------- 载体层


def test_load_card_bytes_accepts_json_and_png() -> None:
    raw = json.dumps(V1_CARD).encode("utf-8")
    assert load_card_bytes(raw)["name"] == "Alice-4B"
    assert load_card_bytes(_png_with_chara(V1_CARD))["name"] == "Alice-4B"


def test_load_card_bytes_rejects_junk_and_plain_png() -> None:
    with pytest.raises(CardImportError, match="不是 PNG"):
        load_card_bytes(b"not a card")
    with pytest.raises(CardImportError, match="没有角色卡数据块"):
        load_card_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0aIHDR" + b"\x00" * 10)


# ---------------------------------------------------------------- 映射层


def test_v1_card_maps_prompt_sections_and_drops_examples() -> None:
    result = parse_sillytavern_card(V1_CARD)
    card = result.card
    assert card.role_id == "alice_4b"
    assert card.role_name == "Alice-4B"
    assert card.system_prompt.startswith("【人设】\n一位认真的助手。")
    assert "【性格】\n温和、直接。" in card.system_prompt
    assert "【场景】\n一间安静的办公室。" in card.system_prompt
    assert "【开场白（首次问候可参考）】\n你好呀" in card.system_prompt
    # 范例通道整条删除（2026-11-06）：字段从 DTO 上消失，mes_example 只进对账单。
    assert not hasattr(card, "exemplars")
    # 本卡两块范例（两个 <START> 块）全数不导入 ⇒ 对账计 2 —— 与删除前 len(card.exemplars)==2
    # 同一夹具的导入数一一对应，只是现在"有几块"等于"丢几块"。
    assert result.report["mes_example_dropped"] == 2
    assert card.description is None
    assert result.report["spec"] == "v1"


def test_v2_card_counts_what_it_does_not_import() -> None:
    v2 = {
        "spec": "chara_card_v2",
        "spec_version": "2.0",
        "data": {
            **V1_CARD,
            "creator_notes": "作者的说明。",
            "character_book": {"entries": [{"keys": ["a"]}, {"keys": ["b"]}]},
            "tags": ["助手", "办公室"],
            "alternate_greetings": ["另一版开场", "再一版"],
        },
    }
    result = parse_sillytavern_card(v2)
    assert result.report["spec"] == "chara_card_v2"
    assert result.report["worldbook_entries_dropped"] == 2
    assert result.report["tags_dropped"] == 2
    assert result.report["alternate_greetings_dropped"] == 2
    assert result.report["mes_example_dropped"] == 2  # 同一夹具两块范例，v2 也不导入
    assert result.card.description == "作者的说明。"


def test_v2_system_prompt_takes_the_head_position() -> None:
    v2 = {"spec": "chara_card_v2", "data": {**V1_CARD, "system_prompt": "覆盖段"}}
    result = parse_sillytavern_card(v2)
    assert result.card.system_prompt.startswith("覆盖段\n\n【人设】")


def test_mes_example_macros_never_reach_the_prompt() -> None:
    """范例的 {{char}}/{{user}} 宏从前在此落成字面；现在整条不进卡，宏也不许漏进人设。"""
    card = parse_sillytavern_card(V1_CARD).card
    assert "{{char}}" not in card.system_prompt
    assert "{{user}}" not in card.system_prompt
    assert "<START>" not in card.system_prompt


def test_all_mes_example_blocks_are_counted_and_never_imported() -> None:
    many = dict(V1_CARD)
    # 8 条大块 + 1 条短块：范例通道已删，对账单必须报全 9 条，卡上一条都不留。
    blocks = "".join(
        f"<START>\n{{{{user}}}}: 消息{i}\n{{{{char}}}}: {'回' * 700}\n" for i in range(8)
    )
    many["mes_example"] = blocks + "<START>\n{{user}}: 早\n{{char}}: 早呀"
    result = parse_sillytavern_card(many)
    assert result.report["mes_example_dropped"] == 9
    assert not hasattr(result.card, "exemplars")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Alice-4B", "alice_4b"),
        ("4chan bot", "st_4chan_bot"),
        ("星野アリス", None),  # 纯非 ASCII → st_ + 名字哈希
    ],
)
def test_role_id_slug_rules(name: str, expected: str | None) -> None:
    card = parse_sillytavern_card({"name": name, "description": "x"})
    if expected is not None:
        assert card.card.role_id == expected
    else:
        assert re.fullmatch(r"st_[0-9a-f]{8}", card.card.role_id)


# ---------------------------------------------------------------- 往返（导出 → 导入）

#: 一张"参数全都非默认"的卡：往返测试的价值全在非默认值上 —— 拿默认值造卡，
#: 丢了参数也照样相等，那就成了一条永远绿的尺子。
FULL_CARD = RoleCard(
    role_id="elysia",
    role_name="爱莉希雅",
    system_prompt="你是爱莉希雅。\n\n第二段。",
    description="粉色妖精小姐",
    temperature=0.8,
    model_name="ofm-free",
    tool_whitelist=["search_knowledge", "web_search", "run_command"],
    knowledge_scopes=["elysia_lore"],
    pet_pack="hiyori",
    accent="#ff9ec4",
    greeting_at="08:30",
    reachout_keep=20,
    reachout_enabled=True,
)

#: 往返必须逐字相等的字段。`role_memory` / 好感度 / 会话这些本来就不随卡走，
#: 它们不在这张单子上不是遗漏 —— 那是设计稿 §3 的隐私口径。
_ROUNDTRIP_FIELDS = (
    "role_id",
    "role_name",
    "system_prompt",
    "description",
    "temperature",
    "model_name",
    "tool_whitelist",
    "knowledge_scopes",
    "pet_pack",
    "accent",
    "workspace_dir",
    "greeting_at",
    "reachout_keep",
    "reachout_enabled",
    "recall_enabled",
    "time_pattern_enabled",
    "affinity_enabled",
    "file_watch_enabled",
)


def test_export_then_import_restores_every_field() -> None:
    """导出再导入，参数一个不许丢。

    从前这条链是断的（2026-12-27 实测）：导出只往 `extensions.rolecard_agent` 写三个键，
    导入又只读 ST 的七个正文字段 —— `elysia` 变 `st_27c11479`、温度 0.8 变 0.7、
    桌宠与主动消息整批消失，而两侧各自的测试都是绿的。这条用例就是那条缺着的桥。
    """
    exported = build_st_v2_card(FULL_CARD)
    result = parse_sillytavern_card(exported)
    for field_name in _ROUNDTRIP_FIELDS:
        assert getattr(result.card, field_name) == getattr(FULL_CARD, field_name), (
            f"{field_name} 没能往返"
        )


def test_roundtrip_keeps_the_prompt_verbatim() -> None:
    """正文不许因为过一次卡文件就多长一层【人设】标签。

    那层标签是把 ST 的散字段拼成一整段人设时的段落记号，我们自己的卡本来就是整段正文 ——
    套上去等于每往返一次涨几个字，而"涨了几个字"没有任何测试会红。
    """
    result = parse_sillytavern_card(build_st_v2_card(FULL_CARD))
    assert result.card.system_prompt == FULL_CARD.system_prompt
    assert not result.card.system_prompt.startswith("【")
    assert result.report["system_prompt_source"] == "extensions"


def test_envelope_role_id_is_used_and_bad_one_falls_back() -> None:
    """信封里的 `role_id` 沿用；形状不合退回 slug 化并如实记账 —— 坏 id 不该废掉整张卡。"""
    good = {
        "data": {
            "name": "爱莉希雅",
            "description": "x",
            "extensions": {"rolecard_agent": {"role_id": "elysia"}},
        }
    }
    assert parse_sillytavern_card(good).card.role_id == "elysia"
    assert parse_sillytavern_card(good).report["role_id_source"] == "extensions"

    bad = {
        "data": {
            "name": "爱莉希雅",
            "description": "x",
            "extensions": {"rolecard_agent": {"role_id": "Not-A-Slug!"}},
        }
    }
    result = parse_sillytavern_card(bad)
    assert re.fullmatch(r"st_[0-9a-f]{8}", result.card.role_id), "坏 id 退回 slug 化"
    assert result.report["role_id_rejected"] == "Not-A-Slug!"


def test_foreign_extensions_are_still_not_imported() -> None:
    """别家的扩展字段照旧不认 —— 信封只认 `rolecard_agent` 那一层。

    这条防的是把"读自家信封"放宽成"读 extensions 顶层"：ST 生态里那里是公共地盘
    （`depth_prompt` / `talkativeness` / `fav`），抢别人的语义比少导几个字段更糟。
    """
    card = {
        "data": {
            "name": "外人卡",
            "description": "x",
            "extensions": {
                "depth_prompt": {"prompt": "y", "depth": 4},
                "talkativeness": "0.5",
                "temperature": 0.2,
                "role_id": "hijacked",
            },
        }
    }
    result = parse_sillytavern_card(card)
    assert result.card.temperature == 0.7, "顶层 temperature 不是我们的，不许读"
    assert result.card.role_id != "hijacked"


def test_envelope_rejects_wrong_typed_values() -> None:
    """类型对不上的信封值丢回默认，并留下键名。

    别家手改过的卡仍能导进来，但不许被悄悄换成另一个值。
    """
    card = {
        "data": {
            "name": "怪卡",
            "description": "x",
            "extensions": {
                "rolecard_agent": {
                    "temperature": "热一点",
                    "pet_pack": ["不是字符串"],
                    "reachout_enabled": "yes",
                    "model_name": "ok-model",
                }
            },
        }
    }
    result = parse_sillytavern_card(card)
    assert result.card.temperature == 0.7
    assert result.card.pet_pack == ""
    assert result.card.reachout_enabled is False
    assert result.card.model_name == "ok-model", "同一张卡里合规的键照旧生效"
    assert result.report["envelope_rejected"] == [
        "pet_pack",
        "reachout_enabled",
        "temperature",
    ]


def test_nameless_card_is_rejected() -> None:
    with pytest.raises(CardImportError, match="name"):
        parse_sillytavern_card({"description": "只有正文"})


def test_bodyless_card_is_rejected() -> None:
    with pytest.raises(CardImportError, match="没有可用的正文"):
        parse_sillytavern_card({"name": "空壳"})


# ---------------------------------------------------------------- 端点


def test_import_endpoint_roundtrip_and_conflict(tmp_path: Path) -> None:
    app = create_app(sqlite_path=tmp_path / "import.db")
    with TestClient(app) as client:
        res = client.post(
            "/api/roles/import",
            files={"file": ("alice.png", _png_with_chara(V1_CARD), "image/png")},
        )
        assert res.status_code == 201
        body = res.json()
        assert body["role"]["role_id"] == "alice_4b"
        assert body["report"]["spec"] == "v1"
        listed = client.get("/api/roles").json()
        assert any(r["role_id"] == "alice_4b" for r in listed)
        # 重名 → RoleAlreadyExists → 409（登记过的错误族）
        again = client.post(
            "/api/roles/import",
            files={"file": ("alice.png", _png_with_chara(V1_CARD), "image/png")},
        )
        assert again.status_code == 409
        # 垃圾输入 → 400，带人话
        bad = client.post(
            "/api/roles/import",
            files={"file": ("x.png", b"garbage", "application/octet-stream")},
        )
        assert bad.status_code == 400
        assert "detail" in bad.json()


# ---------------------------------------------------------------- 失败分支补测（diff 覆盖率）


def _png_with_raw_chara(raw_payload: bytes) -> bytes:
    """带**损坏** chara 数据的 PNG：内容不经 base64/JSON 校验直接塞进 tEXt。"""

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return len(data).to_bytes(4, "big") + ctype + data + crc.to_bytes(4, "big")

    ihdr = (1).to_bytes(4, "big") + (1).to_bytes(4, "big") + bytes([8, 0, 0, 0, 0])
    text = b"chara\x00" + raw_payload
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"tEXt", text) + chunk(b"IEND", b"")


def test_corrupt_chara_payload_is_rejected() -> None:
    with pytest.raises(CardImportError, match="解不开"):
        load_card_bytes(_png_with_raw_chara(b"\xff\xfe not base64 json"))


def test_chara_payload_non_object_is_rejected() -> None:
    payload = base64.b64encode(b"[1, 2, 3]")
    with pytest.raises(CardImportError, match="JSON 对象"):
        load_card_bytes(_png_with_raw_chara(payload))


def test_top_level_non_object_is_rejected() -> None:
    with pytest.raises(CardImportError, match="顶层必须是 JSON 对象"):
        load_card_bytes(b"[1, 2, 3]")


def test_non_dict_card_payload_is_rejected() -> None:
    class _Weird:
        """有 .get 但不是 dict —— 防御形状的直测（load_card_bytes 不会产出它）。"""

        def get(self, key: str) -> str:
            return "x"

    with pytest.raises(CardImportError, match="v2 的 data 对象"):
        parse_sillytavern_card(_Weird())  # type: ignore[arg-type]


def test_shape_validation_failure_becomes_readable_error(monkeypatch) -> None:
    """映射全过但本仓形状校验拒绝（这里用非法 role_id 模拟）→ 人话 400，不 500。"""
    from rolecard_agent.features import card_import as ci_mod

    monkeypatch.setattr(ci_mod, "_slugify_role_id", lambda name: "1bad-id!")
    with pytest.raises(CardImportError, match="形状校验"):
        parse_sillytavern_card(dict(V1_CARD))


def test_import_endpoint_empty_and_oversized(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from rolecard_agent.api.main import create_app

    monkeypatch.setenv("MAX_UPLOAD_BYTES", "200")
    app = create_app(sqlite_path=tmp_path / "import2.db")
    with TestClient(app) as client:
        empty = client.post("/api/roles/import", files={"file": ("x.png", b"", "image/png")})
        assert empty.status_code == 400
        assert "空" in empty.json()["detail"]
        big = client.post(
            "/api/roles/import",
            files={"file": ("x.png", b"x" * 300, "image/png")},
        )
        assert big.status_code == 400
        assert "上限" in big.json()["detail"]


# ---------------------------------------------------------------- ccv3（R1031-14）


def _png_with_blocks(blocks: list[tuple[bytes, dict[str, Any]]]) -> bytes:
    """带任意个 tEXt 卡块的 PNG：`(keyword, json)` 列表 → 手拼 PNG 字节。"""

    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return len(data).to_bytes(4, "big") + ctype + data + crc.to_bytes(4, "big")

    ihdr = (1).to_bytes(4, "big") + (1).to_bytes(4, "big") + bytes([8, 0, 0, 0, 0])
    parts = [b"\x89PNG\r\n\x1a\n", chunk(b"IHDR", ihdr)]
    for keyword, card in blocks:
        text = keyword + b"\x00" + base64.b64encode(json.dumps(card).encode("utf-8"))
        parts.append(chunk(b"tEXt", text))
    parts.append(chunk(b"IEND", b""))
    return b"".join(parts)


def _v3_card() -> dict[str, Any]:
    return {
        "spec": "chara_card_v3",
        "spec_version": "3.0",
        "data": {"name": "V3小姐", "description": "来自 ccv3 块的人设"},
    }


def test_png_with_both_blocks_prefers_ccv3() -> None:
    """ST 规范：chara 与 ccv3 并存时读取方应优先 ccv3 —— 从前只认 chara 正好反着。"""
    v2 = {"spec": "chara_card_v2", "data": {"name": "V2旧名", "description": "旧"}}
    result = parse_sillytavern_card(
        load_card_bytes(_png_with_blocks([(b"chara", v2), (b"ccv3", _v3_card())]))
    )
    assert result.card.role_name == "V3小姐"
    assert result.report["spec"] == "chara_card_v3"


def test_png_with_ccv3_only_imports() -> None:
    """只有 ccv3 块的新卡不再被当成"普通图片"拒掉。"""
    result = parse_sillytavern_card(load_card_bytes(_png_with_blocks([(b"ccv3", _v3_card())])))
    assert result.card.role_name == "V3小姐"


def test_png_without_any_card_block_says_both_keywords() -> None:
    """都没有时，报错文案要点名两个关键词 —— 不能只提 chara 把 V3 用户带进沟里。"""
    with pytest.raises(CardImportError, match="chara/ccv3"):
        load_card_bytes(_png_with_blocks([]))
