"""Regression tests for WhatsApp contact-saving workflow (fastpath, exact validation, UIA read-back, permissions)."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import fastpath
import permissions
import policy
import task_checkpoint
import tools
import uia
from config import settings


class _FakeValuePattern:
    def __init__(self, value: str) -> None:
        self.Value = value


class _FakeControl:
    def __init__(self, name: str = "", value: str = "") -> None:
        self.Name = name
        self._value = value
        self.clicked = False

    def GetValuePattern(self) -> _FakeValuePattern:
        return _FakeValuePattern(self._value)

    def SetFocus(self) -> None:
        return None


def _check(name: str, cond: bool, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"FAIL [{name}]: {detail}")
    print(f"PASS [{name}]")


def test_fastpath_hindi_and_english() -> None:
    i1 = fastpath.match("WhatsApp mein 7667393215 ko Agarwal se save karo")
    _check("fastpath_hindi", bool(i1) and i1[0].tool == "pc_whatsapp_save_contact", str(i1))
    _check("fastpath_hindi_args", i1[0].arguments == {"number": "7667393215", "name": "Agarwal"}, str(i1[0].arguments))

    i2 = fastpath.match("WhatsApp par +91 76673 93215 ko Agarwal naam se save kar do")
    _check("fastpath_hinglish_formatted", bool(i2) and i2[0].tool == "pc_whatsapp_save_contact", str(i2))
    _check("fastpath_hinglish_args", i2[0].arguments == {"number": "+91 76673 93215", "name": "Agarwal"}, str(i2[0].arguments))

    i3 = fastpath.match("Save WhatsApp number 7667393215 as Agarwal")
    _check("fastpath_english", bool(i3) and i3[0].tool == "pc_whatsapp_save_contact", str(i3))
    _check("fastpath_english_args", i3[0].arguments == {"number": "7667393215", "name": "Agarwal"}, str(i3[0].arguments))

    # Composite save + send must NOT drop the send step by matching save-only fastpath
    i4 = fastpath.match("Save WhatsApp number 7667393215 as Agarwal and send Hi")
    _check("fastpath_composite_falls_through", not i4, str(i4))


def test_exact_name_and_number_validation() -> None:
    user_text = "WhatsApp mein 7667393215 ko Agarwal se save karo"
    ok = task_checkpoint.validate_exact_contact("7667393215", "Agarwal", user_text)
    _check("exact_match_passes", ok.get("ok") is True, str(ok))

    fmt_ok = task_checkpoint.validate_exact_contact("+91 76673 93215", "Agarwal", user_text)
    _check("formatted_number_match_passes", fmt_ok.get("ok") is True, str(fmt_ok))

    corrupted = task_checkpoint.validate_exact_contact("762733627", "Agarwal", user_text)
    _check("corrupted_number_rejected", corrupted.get("ok") is False, str(corrupted))

    wrong_name = task_checkpoint.validate_exact_contact("7667393215", "Aggarwal", user_text)
    _check("altered_name_rejected", wrong_name.get("ok") is False, str(wrong_name))


def test_no_presave_name_search_when_new_number_given() -> None:
    name_ctrl = _FakeControl("First name", "")
    phone_ctrl = _FakeControl("Phone number", "")
    save_ctrl = _FakeControl("Save contact", "")
    new_chat_ctrl = _FakeControl("New chat", "")
    new_contact_ctrl = _FakeControl("New contact", "")

    def fake_find(window, names, kind=None, timeout=3.0):
        joined = " ".join(names).lower()
        if "add contact" in joined:
            return None
        if "new chat" in joined:
            return new_chat_ctrl
        if "new contact" in joined:
            return new_contact_ctrl
        if "first name" in joined or "name" in joined:
            return name_ctrl
        if "phone" in joined:
            return phone_ctrl
        if "save" in joined:
            return save_ctrl
        return None

    with (
        mock.patch.object(uia, "_foreground_win", return_value=object()),
        mock.patch.object(uia, "_wa_search_common", return_value=(object(), [{"name": "ravikiran"}], None)) as search_mock,
        mock.patch.object(uia, "_wa_filter_rows", return_value={0: "ravikiran"}),
        mock.patch.object(uia, "_find_any_control", side_effect=fake_find),
        mock.patch.object(uia, "_rect_of", side_effect=lambda c: {"left": 0, "top": 0, "right": 10, "bottom": 10, "center_x": 5, "center_y": 5, "tag": c.Name}),
        mock.patch.object(uia, "_click_rect_center"),
        mock.patch.object(uia, "_paste_into_control", return_value=True),
        mock.patch.object(uia, "_read_edit_value", side_effect=["ravikiran", "7079514176"]),
        mock.patch.object(uia, "_real_press"),
    ):
        res = uia._whatsapp_save_contact_sync("7079514176", "ravikiran")
        _check("saves_without_presave_name_search", res.get("ok") is True and search_mock.call_count == 1, f"calls={search_mock.call_count} res={res}")

    # When Save button is missing/disabled because contact already exists, search exact digits & report already_exists
    with (
        mock.patch.object(uia, "_foreground_win", return_value=object()),
        mock.patch.object(uia, "_wa_search_common", return_value=(object(), [{"name": "Agarwal"}], None)) as num_search_mock,
        mock.patch.object(uia, "_wa_filter_rows", return_value={0: "Agarwal"}),
        mock.patch.object(uia, "_find_any_control", side_effect=lambda w, names, kind=None, timeout=3.0: None if "save" in " ".join(names).lower() else fake_find(w, names, kind, timeout)),
        mock.patch.object(uia, "_locate_ocr_point", return_value=None),
        mock.patch.object(uia, "_rect_of", side_effect=lambda c: {"left": 0, "top": 0, "right": 10, "bottom": 10, "center_x": 5, "center_y": 5, "tag": c.Name}),
        mock.patch.object(uia, "_click_rect_center"),
        mock.patch.object(uia, "_paste_into_control", return_value=True),
        mock.patch.object(uia, "_read_edit_value", side_effect=["Agarwal", "7667393215"]),
        mock.patch.object(uia, "_real_press"),
    ):
        res_exist = uia._whatsapp_save_contact_sync("7667393215", "Agarwal")
        _check("missing_save_checks_digits_and_reports_already_exists", res_exist.get("ok") is True and res_exist.get("already_exists") is True and num_search_mock.call_count == 1, str(res_exist))

    # When WhatsApp displays "This phone number isn't on WhatsApp", abort truthfully with reason
    with (
        mock.patch.object(uia, "_foreground_win", return_value=object()),
        mock.patch.object(uia, "_walk", side_effect=lambda w, d, l, out: out.append({"name": "This phone number isn't on WhatsApp. Invite them from your primary device.", "type": "TextControl", "depth": 8, "rect": {}})),
        mock.patch.object(uia, "_find_any_control", side_effect=lambda w, names, kind=None, timeout=3.0: None if "save" in " ".join(names).lower() else fake_find(w, names, kind, timeout)),
        mock.patch.object(uia, "_locate_ocr_point", return_value=None),
        mock.patch.object(uia, "_rect_of", side_effect=lambda c: {"left": 0, "top": 0, "right": 10, "bottom": 10, "center_x": 5, "center_y": 5, "tag": c.Name}),
        mock.patch.object(uia, "_click_rect_center"),
        mock.patch.object(uia, "_paste_into_control", return_value=True),
        mock.patch.object(uia, "_read_edit_value", side_effect=["ravikiran", "7079514176"]),
        mock.patch.object(uia, "_real_press"),
    ):
        res_unreg = uia._whatsapp_save_contact_sync("7079514176", "ravikiran")
        _check("unregistered_number_reports_exact_reason", res_unreg.get("ok") is False and res_unreg.get("reason") == "not_on_whatsapp" and "isn't on WhatsApp" in res_unreg.get("message", ""), str(res_unreg))


def test_ocr_uia_ambiguity_aborts_before_save() -> None:
    name_ctrl = _FakeControl("First name", "")
    phone_ctrl = _FakeControl("Phone", "")
    save_ctrl = _FakeControl("Save", "")
    new_chat_ctrl = _FakeControl("New chat", "")
    new_contact_ctrl = _FakeControl("New contact", "")

    def fake_find(window, names, kind=None, timeout=3.0):
        joined = " ".join(names).lower()
        if "new chat" in joined:
            return new_chat_ctrl
        if "new contact" in joined:
            return new_contact_ctrl
        if "first name" in joined or "name" in joined:
            return name_ctrl
        if "phone" in joined:
            return phone_ctrl
        if "save" in joined:
            return save_ctrl
        return None

    with (
        mock.patch.object(uia, "_foreground_win", return_value=object()),
        mock.patch.object(uia, "_wa_search_common", return_value=(object(), [], None)),
        mock.patch.object(uia, "_wa_filter_rows", return_value={}),
        mock.patch.object(uia, "_find_any_control", side_effect=fake_find),
        mock.patch.object(uia, "_paste_into_control", return_value=True),
        mock.patch.object(uia, "_read_edit_value", return_value=None),  # Ambiguous/unreadable!
        mock.patch.object(uia, "_rect_of", side_effect=lambda c: {"left": 0, "top": 0, "right": 10, "bottom": 10, "center_x": 5, "center_y": 5, "tag": c.Name}),
        mock.patch.object(uia, "_real_press"),
        mock.patch.object(uia, "_click_rect_center") as click_mock,
    ):
        res = uia._whatsapp_save_contact_sync("7667393215", "Agarwal")
        _check("unreadable_aborts", res.get("ok") is False and res.get("verified") is False, str(res))
        save_clicks = [c for c in click_mock.call_args_list if c.args and c.args[0].get("tag") == "Save"]
        _check("unreadable_never_clicks_save", len(save_clicks) == 0, f"save_clicks={save_clicks}")


def test_uia_retry_then_save_and_verify() -> None:
    name_ctrl = _FakeControl("First name", "")
    phone_ctrl = _FakeControl("Phone", "")
    save_ctrl = _FakeControl("Save", "")
    new_chat_ctrl = _FakeControl("New chat", "")
    new_contact_ctrl = _FakeControl("New contact", "")

    def fake_find(window, names, kind=None, timeout=3.0):
        joined = " ".join(names).lower()
        if "new chat" in joined:
            return new_chat_ctrl
        if "new contact" in joined:
            return new_contact_ctrl
        if "first name" in joined or "name" in joined:
            return name_ctrl
        if "phone" in joined:
            return phone_ctrl
        if "save" in joined:
            return save_ctrl
        return None

    # Attempt 1: name mismatch ("Agarwa") -> retry -> Attempt 2: exact ("Agarwal", "7667393215")
    read_seq = iter(["Agarwa", "7667393215", "Agarwal", "7667393215"])
    # Only post-save verification search runs (no pre-save name search)
    search_seq = iter([
        (object(), [{"name": "Agarwal"}], None),  # post-save verify: found!
    ])
    filter_seq = iter([{0: "Agarwal"}])
    clicked_ctrls: list[str] = []

    def fake_click(rect):
        clicked_ctrls.append(rect.get("tag", ""))

    with (
        mock.patch.object(uia, "_foreground_win", return_value=object()),
        mock.patch.object(uia, "_wa_search_common", side_effect=lambda *a, **kw: next(search_seq)),
        mock.patch.object(uia, "_wa_filter_rows", side_effect=lambda *a, **kw: next(filter_seq)),
        mock.patch.object(uia, "_find_any_control", side_effect=fake_find),
        mock.patch.object(uia, "_rect_of", side_effect=lambda c: {"left": 0, "top": 0, "right": 10, "bottom": 10, "center_x": 5, "center_y": 5, "tag": c.Name}),
        mock.patch.object(uia, "_click_rect_center", side_effect=fake_click),
        mock.patch.object(uia, "_paste_into_control", return_value=True),
        mock.patch.object(uia, "_read_edit_value", side_effect=lambda *a, **kw: next(read_seq)),
        mock.patch.object(uia, "_real_press"),
    ):
        res = uia._whatsapp_save_contact_sync("7667393215", "Agarwal")
        _check("retry_then_save_ok", res.get("ok") is True and res.get("verified") is True, str(res))
        _check("save_clicked_once", clicked_ctrls.count("Save") == 1, str(clicked_ctrls))


async def test_scoped_standing_approval_and_permission_floors() -> None:
    _check(
        "save_contact_category_L4",
        policy.classify("pc_whatsapp_save_contact") == policy.SENSITIVE_SIDE_EFFECT,
        policy.classify("pc_whatsapp_save_contact"),
    )
    _check(
        "save_contact_standing_approved",
        policy.auto_save_contact_allowed("pc_whatsapp_save_contact") is True,
        "expected True from data/permissions.json",
    )
    _check(
        "send_not_auto_approved_by_save_scope",
        policy.auto_save_contact_allowed("pc_whatsapp_send") is False,
        "pc_whatsapp_send must not inherit save_contact approval",
    )
    _check(
        "file_delete_not_auto_approved",
        policy.auto_save_contact_allowed("pc_file_delete") is False,
        "pc_file_delete must remain protected",
    )
    _check(
        "L4_still_requires_approval_in_policy",
        policy.requires_approval(policy.SENSITIVE_SIDE_EFFECT) is True,
        "L4 floor must remain intact",
    )

    import dataclasses
    patched_settings = dataclasses.replace(settings, tools_allow_side_effects=False)
    with mock.patch.object(tools, "settings", patched_settings):
        # pc_whatsapp_send MUST still be blocked when side effects are disabled
        send_res = await tools.execute("pc_whatsapp_send", {"contact": "Agarwal", "message": "Hi"})
        _check("send_still_blocked", not send_res.ok and "disabled" in send_res.error, send_res.error)

        # pc_whatsapp_save_contact runs within standing approval (mocking actual UIA subprocess)
        with mock.patch.object(
            tools,
            "_uia_subprocess",
            return_value=(True, {"ok": True, "saved": True, "verified": True, "name": "Agarwal", "number": "7667393215"}, "saved"),
        ):
            save_res = await tools.execute("pc_whatsapp_save_contact", {"number": "7667393215", "name": "Agarwal"})
            _check("save_contact_runs_within_scope", save_res.ok is True, save_res.content)


def main() -> None:
    test_fastpath_hindi_and_english()
    test_exact_name_and_number_validation()
    test_no_presave_name_search_when_new_number_given()
    test_ocr_uia_ambiguity_aborts_before_save()
    test_uia_retry_then_save_and_verify()
    asyncio.run(test_scoped_standing_approval_and_permission_floors())
    print("ALL WA SAVE CONTACT REGRESSION CHECKS PASSED")


if __name__ == "__main__":
    main()
