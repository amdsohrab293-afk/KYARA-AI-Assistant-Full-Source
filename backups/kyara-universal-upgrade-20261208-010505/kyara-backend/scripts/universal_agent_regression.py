"""Unit and mocked integration tests for KYARA universal computer-use upgrade."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import orchestrator
import policy
import task_checkpoint
import tool_loop
import tools


def _check(name: str, cond: bool, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{name}]: {detail}")
    print(f"PASS [{name}]")


def test_unit_capability_and_fidelity() -> None:
    plan_wa = orchestrator.select_capabilities(
        "7079514176 ko ravikiran naam se WhatsApp mein save karo aur us number par message bhejo"
    )
    _check("cap_whatsapp_apps", "whatsapp" in plan_wa["apps"], str(plan_wa))
    _check("cap_whatsapp_strategy", plan_wa["strategy"] == "multistep_observe_act_verify", str(plan_wa))

    plan_web = orchestrator.select_capabilities("Open Chrome and check the website dashboard")
    _check("cap_browser_vision", "browser" in plan_web["capabilities"] and "vision" in plan_web["capabilities"], str(plan_web))

    msg = "7079514176 ko ravikiran naam se WhatsApp mein save karo aur us number par message bhejo"
    names = task_checkpoint.extract_protected_names(msg)
    nums = task_checkpoint.extract_protected_numbers(msg)
    _check("extract_ravikiran", "ravikiran" in names, str(names))
    _check("extract_7079514176", "7079514176" in nums, str(nums))

    _check("timeout_policy_whatsapp", task_checkpoint.TIMEOUT_POLICY["whatsapp_workflow"] >= 90.0, str(task_checkpoint.TIMEOUT_POLICY))
    _check("manual_handoff_detected", tool_loop._is_premature_manual_handoff(msg, "Please click Save manually to finish.", set()), "expected True")
    _check("manual_handoff_skipped_on_denial", not tool_loop._is_premature_manual_handoff(msg, "Please click Save manually.", {"pc_whatsapp_send"}), "expected False when denied")

    # Gemini multimodal inline_data conversion
    import gemini_client
    g_contents = gemini_client._to_contents([
        {"role": "user", "content": [{"type": "text", "text": "Look"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}
    ])
    parts = g_contents[0]["parts"]
    _check("gemini_vision_inline_data", len(parts) == 2 and parts[1].get("inline_data", {}).get("mime_type") == "image/png", str(g_contents))

    # Fastpath must not hijack Notepad "... to confirm" into a WhatsApp draft
    import fastpath
    _check("fastpath_skips_notepad_to_confirm", fastpath.match("In Notepad, type 'KYARA Live Verification OK' into the editor and read back the text to confirm.") is None, "should not match WhatsApp")

    # CAPTCHA / human-verification detection & checkpoint pause
    from adapters import tabs as _tabs
    _check("captcha_detected", _tabs.detect_security_challenge({"title": "Just a moment... CAPTCHA", "url": "https://example.com"}) == "captcha", "expected captcha")
    _check("clean_page_no_captcha", _tabs.detect_security_challenge({"title": "Example Domain", "url": "https://example.com"}) is None, "expected None")

    # Planner must not hijack general computer-use / verification prompts
    import planner
    _check("planner_skips_computer_use_verify", planner.plan("Open Notepad, use pc_screen_vision and pc_win_inspect to verify") is None, "should route to tool_loop")

    # Multi-line newline-separated JSON tool calls & leak guard
    multi_raw = '{"tool": "pc_app_focus", "arguments": {"title": "Calculator"}}\n{"tool": "pc_win_inspect", "arguments": {}}'
    parsed_multi = tool_loop._text_calls(multi_raw)
    _check("multi_tool_json_parsed", len(parsed_multi) == 2 and [c["name"] for c in parsed_multi] == ["pc_app_focus", "pc_win_inspect"], str(parsed_multi))
    bad_multi = '{"tool": "pc_nonexistent", "arguments": {}}\n{"tool": "pc_win_inspect", "arguments": {}}'
    _check("invalid_multi_tool_rejected", tool_loop._text_calls(bad_multi) == [] and tool_loop._looks_like_tool_json(bad_multi), "should be caught by leak guard")

    # Cross-app context isolation drops unrelated earlier WhatsApp turns
    mixed_hist = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "WhatsApp mein 7667393215 ko Agarwal se save karo"},
        {"role": "assistant", "content": "WhatsApp cannot save 7667393215."},
        {"role": "user", "content": "In Notepad, type Hello and read it back."},
    ]
    isolated = tool_loop._isolate_task_context(mixed_hist, "In Notepad, type Hello and read it back.")
    joined_iso = " ".join(str(m.get("content") or "") for m in isolated if m.get("role") != "system")
    _check("context_isolation_drops_whatsapp", "7667393215" not in joined_iso and "Notepad" in joined_iso, str(isolated))

    # UIA inspection cache hits on repeated read-only inspect and invalidates on action
    tools._INSPECT_CACHE.clear()
    with mock.patch("subprocess.Popen") as popen_mock:
        proc = mock.Mock()
        proc.communicate.return_value = (b'{"ok": true, "controls": ["A"]}\n', b"")
        proc.returncode = 0
        popen_mock.return_value = proc
        r1 = tools._uia_subprocess({"action": "win_controls", "title": "Notepad"})
        r2 = tools._uia_subprocess({"action": "win_controls", "title": "Notepad"})
        _check("inspect_cache_hits", r1.get("ok") and r2.get("_cached") is True and popen_mock.call_count == 1, f"calls={popen_mock.call_count}")
        tools._uia_subprocess({"action": "win_focus", "title": "Notepad"})
        r3 = tools._uia_subprocess({"action": "win_controls", "title": "Notepad"})
        _check("inspect_cache_invalidated_on_action", r3.get("_cached") is not True and popen_mock.call_count == 3, f"calls={popen_mock.call_count}")


async def test_mocked_vision_and_recovery() -> None:
    # 1. pc_screen_vision uses vision master when available, else UIA+OCR fallback
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tf.write(b"\x89PNG\r\n\x1a\n")
        shot_path = tf.name
    try:
        with (
            mock.patch.dict(tools.REGISTRY, {**tools.REGISTRY, "pc_screenshot": mock.Mock(handler=mock.AsyncMock(return_value={"ok": True, "path": shot_path}))}),
            mock.patch.object(orchestrator.orchestrator, "complete_vision", new=mock.AsyncMock(return_value={"reply": "Save contact button at (205, 628)", "model": "gpt-4o", "error": None})),
        ):
            res = await tools.execute("pc_screen_vision", {"question": "Where is Save contact?"})
            _check("vision_master_ok", res.ok and "vision" in res.content, res.content)

        with (
            mock.patch.dict(tools.REGISTRY, {**tools.REGISTRY, "pc_screenshot": mock.Mock(handler=mock.AsyncMock(return_value={"ok": True, "path": shot_path}))}),
            mock.patch.object(orchestrator.orchestrator, "complete_vision", new=mock.AsyncMock(return_value={"reply": None, "error": "no vision-capable master available"})),
            mock.patch.object(tools, "_uia_subprocess", return_value={"ok": True, "controls": [{"name": "First name"}], "ocr_words": []}),
        ):
            fb = await tools.execute("pc_screen_vision", {"question": "Where is Save contact?", "title": "WhatsApp"})
            _check("vision_fallback_ok", fb.ok and "uia_ocr_fallback" in fb.content, fb.content)
    finally:
        Path(shot_path).unlink(missing_ok=True)

    # 2. tool_loop nudges premature manual handoff even after executed_total > 0
    replies = iter([
        {"reply": None, "error": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "pc_win_inspect", "arguments": '{"title":"WhatsApp"}'}}]},
        {"reply": "I opened WhatsApp. Please click Save manually to finish.", "error": None, "tool_calls": []},
        {"reply": None, "error": None, "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "pc_whatsapp_save_contact", "arguments": '{"number":"7079514176","name":"ravikiran"}'}}]},
        {"reply": "Saved ravikiran (7079514176) and verified in WhatsApp.", "error": None, "tool_calls": []},
    ])
    with (
        mock.patch.object(orchestrator.orchestrator, "complete", new=mock.AsyncMock(side_effect=lambda *a, **kw: next(replies))),
        mock.patch.object(tools, "execute", new=mock.AsyncMock(side_effect=[
            tools.ToolResult("c1", "pc_win_inspect", True, json.dumps({"ok": True, "controls": []})),
            tools.ToolResult("c2", "pc_whatsapp_save_contact", True, json.dumps({"ok": True, "verified": True})),
        ])),
    ):
        out = await tool_loop.run(
            [{"role": "user", "content": "7079514176 ko ravikiran naam se WhatsApp mein save karo"}],
            max_rounds=6,
        )
        _check("anti_manual_handoff_finishes", "Saved ravikiran" in (out.get("reply") or ""), str(out))

    # 3. Uncertain/timeout recovery blocks side-effecting retry until screen inspection runs
    rec_replies = iter([
        {"reply": None, "error": None, "tool_calls": [{"id": "u1", "type": "function", "function": {"name": "pc_whatsapp_save_contact", "arguments": '{"number":"7079514176","name":"ravikiran"}'}}]},
        {"reply": None, "error": None, "tool_calls": [{"id": "u2", "type": "function", "function": {"name": "pc_whatsapp_save_contact", "arguments": '{"number":"7079514176","name":"ravikiran"}'}}]},
        {"reply": None, "error": None, "tool_calls": [{"id": "u3", "type": "function", "function": {"name": "pc_win_inspect", "arguments": '{"title":"WhatsApp"}'}}]},
        {"reply": "Inspected WhatsApp after timeout and verified current state.", "error": None, "tool_calls": []},
    ])
    with (
        mock.patch.object(orchestrator.orchestrator, "complete", new=mock.AsyncMock(side_effect=lambda *a, **kw: next(rec_replies))),
        mock.patch.object(tools, "execute", new=mock.AsyncMock(side_effect=[
            tools.ToolResult("u1", "pc_whatsapp_save_contact", False, json.dumps({"ok": False, "status": "uncertain", "error": "pc_whatsapp_save_contact timed out"}), "timed out"),
            tools.ToolResult("u3", "pc_win_inspect", True, json.dumps({"ok": True, "controls": ["Save contact"]})),
        ])) as exec_mock,
    ):
        rec_out = await tool_loop.run(
            [{"role": "user", "content": "7079514176 ko ravikiran naam se WhatsApp mein save karo"}],
            max_rounds=6,
        )
        _check("uncertain_blocks_blind_retry_until_inspect", exec_mock.call_count == 2 and "Inspected WhatsApp" in (rec_out.get("reply") or ""), f"calls={exec_mock.call_count} out={rec_out}")

    # 4. Learning store rejects unverified discoveries & records source/confidence
    import learning
    with tempfile.TemporaryDirectory() as td:
        store = learning.RuleStore(Path(td) / "rules.json")
        bad_rule = await store.add("guessed click", "click 10,20", confirmed=False, verified=False)
        _check("learning_rejects_unverified", bad_rule.get("ok") is False, str(bad_rule))
        good_rule = await store.add("wrong field", "use First name", trigger="whatsapp contact", confirmed=True, verified=True, source="verified_discovery", confidence=0.95)
        _check("learning_stores_metadata", good_rule.get("ok") is True and good_rule["rule"]["source"] == "verified_discovery" and good_rule["rule"]["confidence"] == 0.95, str(good_rule))

    # 5. Media understanding (format, size, and Gemini-only check)
    with tempfile.NamedTemporaryFile(suffix=".avi", delete=False) as tf_bad:
        tf_bad.write(b"RIFF")
        bad_media = tf_bad.name
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf_ok:
        tf_ok.write(b"ID3")
        ok_media = tf_ok.name
    try:
        m_bad = await tools.execute("pc_media_understand", {"path": bad_media})
        _check("media_rejects_unsupported_format", not m_bad.ok and "unsupported media format" in m_bad.content, m_bad.content)
        with mock.patch.object(orchestrator.orchestrator, "complete_media", new=mock.AsyncMock(return_value={"reply": "Spoken greeting", "model": "gemini-3.5-flash-lite", "error": None})):
            m_ok = await tools.execute("pc_media_understand", {"path": ok_media, "question": "Transcribe"})
            _check("media_accepts_supported_mp3", m_ok.ok and "gemini_media" in m_ok.content, m_ok.content)
    finally:
        Path(bad_media).unlink(missing_ok=True)
        Path(ok_media).unlink(missing_ok=True)

    # 6. Browser CAPTCHA pauses task & saves awaiting_human_verification checkpoint
    with tempfile.TemporaryDirectory() as cp_dir:
        cp_file = Path(cp_dir) / "cp.json"
        cap_replies = iter([
            {"reply": None, "error": None, "tool_calls": [{"id": "b1", "type": "function", "function": {"name": "pc_browser_read", "arguments": '{"browser":"chrome"}'}}]},
        ])
        with (
            mock.patch.object(orchestrator.orchestrator, "complete", new=mock.AsyncMock(side_effect=lambda *a, **kw: next(cap_replies))),
            mock.patch.object(tools, "execute", new=mock.AsyncMock(return_value=tools.ToolResult("b1", "pc_browser_read", True, json.dumps({"ok": True, "security_challenge": True, "challenge_reason": "captcha"})))),
        ):
            cap_out = await tool_loop.run(
                [{"role": "user", "content": "Open https://example.com in Chrome and read it"}],
                session="cap-test",
                checkpoint_path=cp_file,
                max_rounds=5,
            )
            saved_cp = task_checkpoint.load_checkpoint("cap-test", path=cp_file)
            _check("captcha_pauses_and_checkpoints", cap_out.get("awaiting_human_verification") is True and saved_cp and saved_cp.get("status") == "awaiting_human_verification", f"out={cap_out} cp={saved_cp}")

        # Resume after human clears CAPTCHA -> reads cleared page -> succeeds
        res_replies = iter([
            {"reply": None, "error": None, "tool_calls": [{"id": "b2", "type": "function", "function": {"name": "pc_browser_read", "arguments": '{"browser":"chrome"}'}}]},
            {"reply": "Page cleared: Verified Target Page.", "error": None, "tool_calls": []},
        ])
        with (
            mock.patch.object(orchestrator.orchestrator, "complete", new=mock.AsyncMock(side_effect=lambda *a, **kw: next(res_replies))),
            mock.patch.object(tools, "execute", new=mock.AsyncMock(return_value=tools.ToolResult("b2", "pc_browser_read", True, json.dumps({"ok": True, "url": "https://example.com", "title": "Verified Target Page", "ready": True})))),
        ):
            res_out = await tool_loop.run(
                [{"role": "user", "content": "resume"}],
                session="cap-test",
                checkpoint_path=cp_file,
                resume=True,
                max_rounds=5,
            )
            _check("captcha_resumes_and_completes", "Verified Target Page" in (res_out.get("reply") or "") and res_out.get("error") is None, f"res_out={res_out}")

    # Rule conflict scoping: unrelated rules must not block battery or WhatsApp search fastpaths
    import fastpath
    b_int = fastpath.match("Check my battery level and Windows OS version")
    _check("battery_not_blocked_by_rule_conflict", b_int is None or all(i.tool != "__clarify__" for i in b_int), str(b_int))
    w_int = fastpath.match("Search WhatsApp for Agarwal")
    _check("wa_search_not_blocked_by_rule_conflict", w_int is not None and w_int[0].tool == "pc_whatsapp_search", str(w_int))

    # 7. Permission floors remain intact
    _check("L4_send_requires_approval", policy.requires_approval(policy.classify("pc_whatsapp_send")), "pc_whatsapp_send")
    _check("L5_delete_requires_approval", policy.requires_approval(policy.classify("pc_file_delete")), "pc_file_delete")
    _check("save_contact_standing_approved", policy.auto_save_contact_allowed("pc_whatsapp_save_contact"), "standing approval")


def main() -> None:
    test_unit_capability_and_fidelity()
    asyncio.run(test_mocked_vision_and_recovery())
    print("ALL UNIVERSAL AGENT REGRESSION CHECKS PASSED")


if __name__ == "__main__":
    main()
