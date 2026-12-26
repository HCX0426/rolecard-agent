import { describe, expect, it } from "vitest";

import { modelNoticeFor, NO_MODEL_NOTICE } from "./modelNotice";

const services = (kind: string, available: boolean, label = "m") => ({
  services: [{ key: "models", candidates: [{ kind, available, label }] }],
});

describe("对话页「模型没就绪」横幅（2026-12-27 从 ChatPage 抽出）", () => {
  it("对话池空 ⇒ 说还没设置，并告诉去哪里设置", () => {
    // 从前这里是一具幽灵：发送失败只弹通用的「请稍后重试」，没人知道该去哪儿。
    expect(modelNoticeFor({ default: null }, null)).toBe(NO_MODEL_NOTICE);
    expect(modelNoticeFor({}, null)).toBe(NO_MODEL_NOTICE);
  });

  it("第 1 位是本机模型且不在线 ⇒ 说清先启动本机服务", () => {
    const notice = modelNoticeFor({ default: "qwen3" }, services("local", false, "qwen3-vl:8b"));
    expect(notice).toContain("qwen3-vl:8b");
    expect(notice).toContain("先把该本机服务启动起来");
    // 不能写死「启动 Ollama」：本机候选可能是 magpie 网关等别的本机服务。
    expect(notice).not.toContain("Ollama");
  });

  it("云端或在线候选 ⇒ 不出横幅（那两种情况下发消息本来就能成）", () => {
    expect(modelNoticeFor({ default: "d" }, services("cloud", true))).toBeNull();
    expect(modelNoticeFor({ default: "q" }, services("local", true))).toBeNull();
    expect(modelNoticeFor({ default: "d" }, null)).toBeNull();
    expect(modelNoticeFor({ default: "d" }, { services: [] })).toBeNull();
  });
});
