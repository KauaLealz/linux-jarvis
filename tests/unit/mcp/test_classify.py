from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mcp_types import ToolAnnotations

from linux_jarvis.integrations.mcp import classify
from linux_jarvis.policy.types import Category


@dataclass
class T:
    name: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    annotations: Any = None


PLANE = T("work_items", {"properties": {"action": {"enum": ["list", "create", "delete", "search"]}}})


def test_names_and_annotations() -> None:
    assert classify.by_name("list_projects") == Category.READ
    # Context7 reads through its readOnlyHint, not the word "resolve".
    assert classify.by_name("resolve-library-id", ToolAnnotations(read_only_hint=True)) == Category.READ
    assert classify.by_name("getIssue") == Category.READ
    assert classify.by_name("delete_issue") == Category.SEND_CHANGE
    assert classify.by_name("search_and_replace") == Category.SEND_CHANGE  # change wins
    assert classify.by_name("frobnicate") == Category.SEND_CHANGE  # unknown: everything else
    assert classify.by_name("frobnicate", ToolAnnotations(read_only_hint=True)) == Category.READ
    assert classify.by_name("list_x", ToolAnnotations(destructive_hint=True)) == Category.SEND_CHANGE
    assert classify.by_name("get_x", ToolAnnotations(read_only_hint=False)) == Category.SEND_CHANGE


def test_ambiguous_words_are_not_reads() -> None:
    for name in ("resolve_issue", "resolve_review_thread", "check_in", "query", "resolve-library-id"):
        assert classify.by_name(name) == Category.SEND_CHANGE, name


def test_pay_refund_access_and_delete_for_good_are_user_only() -> None:
    for name in (
        "pay_invoice",
        "create_refund",
        "charge_card",
        "purchase",
        "buy_domain",
        "create_payout",
        "transfer_funds",
        "grant_access",
        "share_file",
        "invite_member",
        "purge_cache",
        "destroy_volume",
        "permanently_delete_message",
        "delete_forever",
        "hard_delete_user",
        "empty_trash",
    ):
        assert classify.by_name(name) == Category.USER_ONLY, name
    # Annotations cannot relax it.
    assert classify.by_name("pay_invoice", ToolAnnotations(read_only_hint=True)) == Category.USER_ONLY
    # Reading about payments still reads.
    for name in ("list_refunds", "get_refund", "list_charges", "list_shared_drives", "search_payouts"):
        assert classify.by_name(name) == Category.READ, name
    # An action value is decided the same way, and destructiveHint never lowers it.
    tool = T("payments", {"properties": {"action": {"enum": ["list", "refund", "delete", "delete_permanently"]}}})
    assert classify.classify(tool) == {
        "action": {"list": "read", "refund": "user_only", "delete": "send_change", "delete_permanently": "user_only"}
    }
    tool.annotations = ToolAnnotations(destructive_hint=True)
    assert classify.classify(tool)["action"] == {  # type: ignore[index]
        "list": "send_change",
        "refund": "user_only",
        "delete": "send_change",
        "delete_permanently": "user_only",
    }
    assert classify.without_reads({"pay": "user_only"}) == {"pay": "user_only"}


def test_action_argument_decides() -> None:
    entry = classify.classify(PLANE)
    assert entry == {"action": {"list": "read", "create": "send_change", "delete": "send_change", "search": "read"}}
    assert classify.read_candidates({"work_items": entry, "get": "read", "x": "send_change"}) == [
        "work_items list",
        "work_items search",
        "get",
    ]
    assert classify.decide(entry, PLANE, {"action": "list"}) == (Category.READ, "list")
    assert classify.decide(entry, PLANE, {"action": "delete"}) == (Category.SEND_CHANGE, "delete")
    # A new action value, or none at all, is sensitive.
    assert classify.decide(entry, PLANE, {"action": "purge_all"}) == (Category.SENSITIVE, "purge_all")
    assert classify.decide(entry, PLANE, {}) == (Category.SENSITIVE, None)
    # anyOf/const forms and a free-text action.
    assert classify.action_values({"properties": {"action": {"anyOf": [{"const": "get"}, {"const": "rm"}]}}}) == [
        "get",
        "rm",
    ]
    assert classify.action_values({"properties": {"action": {"type": "string"}}}) == []
    assert classify.action_values({"properties": {"q": {}}}) is None


def test_new_tools_are_sensitive_and_live_changes_only_tighten() -> None:
    assert classify.decide(None, T("brand_new"), {}) == (Category.SENSITIVE, None)
    assert classify.decide("read", T("get_x"), {}) == (Category.READ, None)
    now_destructive = T("get_x", annotations=ToolAnnotations(destructive_hint=True))
    assert classify.decide("read", now_destructive, {}) == (Category.SEND_CHANGE, None)
    # Stored as change stays change even if the tool now claims to only read.
    assert classify.decide("send_change", T("get_x"), {}) == (Category.SEND_CHANGE, None)
    lost_enum = T("work_items")
    assert classify.decide(classify.classify(PLANE), lost_enum, {"action": "list"})[0] == Category.SENSITIVE


def test_without_reads_and_store(tmp_path) -> None:
    entries = {"work_items": classify.classify(PLANE), "get": "read"}
    down = classify.without_reads(entries)
    assert classify.read_candidates(down) == []
    store = classify.Approvals(tmp_path / "mcp-actions.json")
    assert store.get("plane") is None
    store.set("plane", down)
    store.set("other", {"a": "read"})
    assert store.get("plane") == down and store.get("other") == {"a": "read"}
