import ast
import copy
import json
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from arena_authoring.services.browser import browser_launch_args
from playwright.sync_api import sync_playwright


STATIC_ROOT = Path(__file__).resolve().parent.parent / "arena_authoring" / "static"
_UI40_LONG_TITLE = "Harbor defense " + "with a deliberately long authored title " * 12
_UI_LAYOUT_TEXT = "An intentionally long author-owned value " * 24
_UI_DIALOG_TEXT = _UI_LAYOUT_TEXT * 4
_UI_LAYOUT_ROUNDS = [
    {
        "id": f"layout-round-{index}", "turn_type": "build",
        "prompt": f"Round {index} prompt", "scoring_points": [],
    }
    for index in range(18)
]
_UI_LAYOUT_POINTS = [
    {
        "id": f"layout-point-{index}", "point_id": f"point-{index}",
        "category": "new", "operation": f"Operation {index}",
        "expected_result": f"Result {index}",
    }
    for index in range(18)
]
_UI_LAYOUT_ISSUES = [
    {"location": f"Round {index}", "message": f"Issue {index}", "field": "prompt", "round_position": 1}
    for index in range(18)
]
_UI_LAYOUT_HISTORY = [
    {"action": f"Updated point {index}", "created_at": f"2026-08-12T00:{index:02d}:00Z"}
    for index in range(18)
]

_POPULATED_DRAFT = {
    "id": "author-draft", "title": "Harbor defense", "revision": 4,
    "validation_status": "ready", "round_count": 5, "updated_at": "2026-08-12T00:00:00Z",
    "rounds": [
        {"id": "round-build", "turn_type": "build", "prompt": "Build the harbor wall.", "scoring_points": [
            {"id": "point-build", "point_id": "wall-01", "category": "new", "operation": "Walk to the wall", "expected_result": "The wall blocks the water."},
        ]},
        {"id": "round-add", "turn_type": "add", "prompt": "Add a harbor gate.", "scoring_points": [
            {"id": "point-add", "point_id": "gate-01", "category": "regression", "operation": "Open the gate", "expected_result": "The gate opens once."},
        ]},
    ],
}

_PARTIAL_DRAFT = {
    "id": "partial-draft", "title": "Unfinished harbor", "revision": 2,
    "validation_status": "incomplete", "round_count": 2, "updated_at": "2026-08-12T00:00:00Z",
    "rounds": [
        {"id": "partial-round", "turn_type": "", "prompt": "", "scoring_points": [
            {"id": "partial-point", "point_id": "partial-01", "category": "", "operation": "", "expected_result": ""},
        ]},
        {"id": "partial-second", "turn_type": "remove", "prompt": "Remove the gate.", "scoring_points": []},
    ],
}

_UI54_LONG_TITLE = "很长的港口防御任务 <img src=x onerror=alert(1)> " * 24

UI_STATE_MATRIX = (
    {
        "id": "UI-01",
        "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": []},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}],
        "observable": {"name": "empty_list", "kind": "empty_list"},
        "expectation": {
            "observable": "empty_list",
            "kind": "after_equals",
            "requires_change": True,
            "value": {
                "heading": "任务草稿",
                "empty_heading": "还没有任务草稿",
                "body": "从一个 5–12 轮的游戏改动任务开始。每轮写一条当轮用户需求，再补充人工评分点。",
                "cta": "+ 新建任务草稿",
                "cards": 0,
                "workspace_visible": False,
            },
        },
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "已存在草稿"}]}},
    },
    {
        "id": "UI-02", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": []},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}],
        "observable": {"name": "empty_workspace", "kind": "empty_list"},
        "expectation": {"observable": "empty_workspace", "kind": "after_equals", "requires_change": True,
                        "value": {"heading": "任务草稿", "empty_heading": "还没有任务草稿",
                                  "body": "从一个 5–12 轮的游戏改动任务开始。每轮写一条当轮用户需求，再补充人工评分点。",
                                  "cta": "+ 新建任务草稿", "cards": 0, "workspace_visible": False}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "已存在草稿"}]}},
    },
    {
        "id": "UI-03", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [], "create": "blank"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "button_click", "name": "+ 新建任务草稿"}],
        "observable": {"name": "blank_round", "kind": "blank_round"},
        "expectation": {"observable": "blank_round", "kind": "after_equals", "requires_change": True,
                        "value": {"rounds": 1, "round_label": "第 1 轮 · 构建 build · 0 评分点 · 当前编辑", "prompt": "", "points": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [], "create": "complete"}},
    },
    {
        "id": "UI-04", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [], "create": "blank"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "button_click", "name": "+ 新建任务草稿"}, {"kind": "first_round_click"}],
        "observable": {"name": "blank_editor", "kind": "blank_editor"},
        "expectation": {"observable": "blank_editor", "kind": "after_equals", "requires_change": True,
                        "value": {"type": "build", "prompt": "", "guidance": "只描述本轮要做的事；不要提前透露后续轮次。"}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [], "create": "complete"}},
    },
    {
        "id": "UI-05", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [], "create": "blank"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "button_click", "name": "+ 新建任务草稿"}, {"kind": "first_round_click"}],
        "observable": {"name": "zero_points", "kind": "zero_points"},
        "expectation": {"observable": "zero_points", "kind": "after_equals", "requires_change": True,
                        "value": {"points": 0, "add": "+ 添加评分点"}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [], "create": "complete"}},
    },
    {
        "id": "UI-06", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [], "create": "blank", "validation": []},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "button_click", "name": "+ 新建任务草稿"}],
        "observable": {"name": "validation_success", "kind": "validation_success"},
        "expectation": {"observable": "validation_success", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "当前草稿可进入下一阶段。", "live": "polite"}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [], "create": "blank", "validation": [{"message": "需要补充"}]}},
    },
    {
        "id": "UI-07", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [], "create": "blank", "history": []},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "button_click", "name": "+ 新建任务草稿"}, {"kind": "expand_history"}],
        "observable": {"name": "empty_history", "kind": "empty_history"},
        "expectation": {"observable": "empty_history", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "还没有编辑记录", "restore": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [], "create": "blank", "history": [{"action": "created", "created_at": "2026-08-11T00:00:00Z"}]}},
    },
    {
        "id": "UI-08", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": ""}]},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_delete_click"}],
        "observable": {"name": "incomplete_delete", "kind": "incomplete_delete"},
        "expectation": {"observable": "incomplete_delete", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "无法确认删除：目标信息不完整。", "dialog": 0, "enabled_destructive": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "可删除草稿"}]}},
    },
    {
        "id": "UI-09", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [], "hold": "list"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}],
        "observable": {"name": "list_loading", "kind": "list_loading"},
        "expectation": {"observable": "list_loading", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "正在加载任务草稿…", "cards": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "立即返回的草稿"}]}},
    },
    {
        "id": "UI-10", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "待打开草稿"}], "hold": "open"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
        "observable": {"name": "open_loading", "kind": "open_loading"},
        "expectation": {"observable": "open_loading", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "正在加载任务草稿…", "rail": 0, "editor": 0, "points": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "立即打开草稿"}]}},
    },
    {
        "id": "UI-11", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "待切换草稿"}], "hold": "open"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
        "observable": {"name": "open_no_rail", "kind": "open_no_rail"},
        "expectation": {"observable": "open_no_rail", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "正在加载任务草稿…", "rail": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "立即打开草稿"}]}},
    },
    {
        "id": "UI-12", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "待切换草稿"}], "hold": "open"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
        "observable": {"name": "open_no_editor", "kind": "open_no_editor"},
        "expectation": {"observable": "open_no_editor", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "正在加载任务草稿…", "editor": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "立即打开草稿"}]}},
    },
    {
        "id": "UI-13", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "待切换草稿"}], "hold": "open"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
        "observable": {"name": "open_no_points", "kind": "open_no_points"},
        "expectation": {"observable": "open_no_points", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "正在加载任务草稿…", "points": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "立即打开草稿"}]}},
    },
    {
        "id": "UI-14", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "待检查草稿"}], "opened": True, "hold": "validation"},
        "actions": [{"kind": "edit_prompt"}],
        "observable": {"name": "validation_loading", "kind": "validation_loading"},
        "expectation": {"observable": "validation_loading", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "正在检查草稿…", "issues": 0, "editable": True}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "立即检查草稿"}], "opened": True}},
    },
    {
        "id": "UI-15", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "待加载历史草稿"}], "hold": "history"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "expand_history"}],
        "observable": {"name": "history_loading", "kind": "history_loading"},
        "expectation": {"observable": "history_loading", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "正在加载编辑历史…", "editable": True}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "立即加载历史草稿"}]}},
    },
    {
        "id": "UI-16", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [], "hold": "mode"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "history_mode_click"}],
        "observable": {"name": "mode_loading", "kind": "mode_loading"},
        "expectation": {"observable": "mode_loading", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "Loading...", "history_active": True, "drafts_selectable": True}},
        "negative": {"fixture": {"kind": "drafts", "drafts": []}},
    },
    {
        "id": "UI-17", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "待删除草稿"}], "hold": "delete"},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_delete_click"}, {"kind": "confirm_delete"}],
        "observable": {"name": "delete_loading", "kind": "delete_loading"},
        "expectation": {"observable": "delete_loading", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "正在删除…", "target": "将永久删除“待删除草稿”及其编辑历史。此操作无法撤销。", "enabled_actions": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "立即删除草稿"}]}},
    },
    {
        "id": "UI-18", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "保留草稿"}], "failure": {"request": "list", "after": 1, "status": 500, "body": ""}},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "draft_mode_click"}],
        "observable": {"name": "list_error", "kind": "list_error"},
        "expectation": {"observable": "list_error", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "无法加载任务草稿。请检查连接后重试。", "retry": "重新加载任务草稿", "cards": 1, "open_enabled": True}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "保留草稿"}]}},
    },
    {
        "id": "UI-19", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "打开失败草稿"}], "failure": {"request": "open", "after": 0, "status": 500, "body": ""}},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
        "observable": {"name": "open_error", "kind": "open_error"},
        "expectation": {"observable": "open_error", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "无法打开任务草稿。请返回任务列表后重试。", "back": "返回任务草稿", "rail": 0, "editor": 0, "points": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "打开失败草稿"}]}},
    },
    {
        "id": "UI-20", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "无旧轮次草稿"}], "failure": {"request": "open", "after": 0, "status": 500, "body": ""}},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
        "observable": {"name": "open_error_rail", "kind": "open_error_rail"},
        "expectation": {"observable": "open_error_rail", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "无法打开任务草稿。请返回任务列表后重试。", "back": "返回任务草稿", "rail": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "无旧轮次草稿"}]}},
    },
    {
        "id": "UI-21", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "无旧编辑器草稿"}], "failure": {"request": "open", "after": 0, "status": 500, "body": ""}},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
        "observable": {"name": "open_error_editor", "kind": "open_error_editor"},
        "expectation": {"observable": "open_error_editor", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "无法打开任务草稿。请返回任务列表后重试。", "back": "返回任务草稿", "editor": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "无旧编辑器草稿"}]}},
    },
    {
        "id": "UI-22", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "无旧评分点草稿"}], "failure": {"request": "open", "after": 0, "status": 500, "body": ""}},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
        "observable": {"name": "open_error_points", "kind": "open_error_points"},
        "expectation": {"observable": "open_error_points", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "无法打开任务草稿。请返回任务列表后重试。", "back": "返回任务草稿", "points": 0}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "无旧评分点草稿"}]}},
    },
    {
        "id": "UI-23", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "检查失败草稿"}], "opened": True, "failure": {"request": "validation", "after": 1, "status": 500, "body": ""}},
        "actions": [{"kind": "edit_prompt"}],
        "observable": {"name": "validation_error", "kind": "validation_error"},
        "expectation": {"observable": "validation_error", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "暂时无法检查草稿。请保存当前内容后重试。", "retry": "重新检查草稿", "editable": True, "success_claim": False}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "检查失败草稿"}], "opened": True}},
    },
    {
        "id": "UI-24", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "历史失败草稿"}], "failure": {"request": "history", "after": 0, "status": 500, "body": ""}},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "expand_history"}],
        "observable": {"name": "history_error", "kind": "history_error"},
        "expectation": {"observable": "history_error", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "无法加载编辑历史。草稿内容不受影响。", "retry": "重新加载编辑历史", "editable": True}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "历史失败草稿"}]}},
    },
    {
        "id": "UI-25", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [], "failure": {"request": "mode", "after": 0, "status": 500, "body": ""}},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "history_mode_click"}],
        "observable": {"name": "mode_error", "kind": "mode_error"},
        "expectation": {"observable": "mode_error", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "无法加载“实验历史”。你仍可切换到另一个模式。", "retry": "重新加载当前模式", "drafts_selectable": True}},
        "negative": {"fixture": {"kind": "drafts", "drafts": []}},
    },
    {
        "id": "UI-26", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [{"title": "删除失败草稿"}], "failure": {"request": "delete", "after": 0, "status": 500, "body": ""}},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_delete_click"}, {"kind": "confirm_delete"}],
        "observable": {"name": "delete_error", "kind": "delete_error"},
        "expectation": {"observable": "delete_error", "kind": "after_equals", "requires_change": True,
                        "value": {"copy": "删除失败，未删除任何内容。请重试。", "target": "将永久删除“删除失败草稿”及其编辑历史。此操作无法撤销。", "retry_enabled": True, "cancel_enabled": True, "cards": 1}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [{"title": "删除失败草稿"}]}},
    },
    {
        "id": "UI-27", "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "drafts", "drafts": [
            {"id": "draft-alpha", "title": "Alpha draft", "validation_status": "ready", "round_count": 5, "updated_at": "2026-08-11T00:00:00Z"},
            {"id": "draft-beta", "title": "Beta draft", "validation_status": "incomplete", "round_count": 7, "updated_at": "2026-08-12T00:00:00Z"},
        ]},
        "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}],
        "observable": {"name": "populated_list", "kind": "populated_list"},
        "expectation": {"observable": "populated_list", "kind": "after_equals", "requires_change": True,
                        "value": {"cards": [
                            {"title": "Alpha draft", "status": "当前草稿可进入下一阶段", "round_count": "5 / 12 轮", "saved_at": "2026-08-11T00:00:00Z", "actions": ["重命名", "复制", "删除"]},
                            {"title": "Beta draft", "status": "待完善", "round_count": "7 / 12 轮", "saved_at": "2026-08-12T00:00:00Z", "actions": ["重命名", "复制", "删除"]},
                        ]}},
        "negative": {"fixture": {"kind": "drafts", "drafts": [
            {"id": "draft-alpha", "title": "Alpha draft", "validation_status": "ready", "round_count": 5, "updated_at": "2026-08-11T00:00:00Z"},
            {"id": "draft-beta", "validation_status": "incomplete", "round_count": 7, "updated_at": "2026-08-12T00:00:00Z"},
        ]}},
    },
    {"id": "UI-28", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_POPULATED_DRAFT]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
     "observable": {"name": "populated_rail", "kind": "populated_rail"},
     "expectation": {"observable": "populated_rail", "kind": "after_equals", "requires_change": True,
                     "value": {"rounds": [[True, "第 1 轮 · 构建 build · 1 评分点 · 当前编辑", "Build the harbor wall."], [False, "第 2 轮 · 新增 add · 1 评分点", "Add a harbor gate."]]}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [{**_POPULATED_DRAFT, "rounds": list(reversed(_POPULATED_DRAFT["rounds"]))}]} }},
    {"id": "UI-29", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_POPULATED_DRAFT]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
     "observable": {"name": "populated_points", "kind": "populated_points"},
     "expectation": {"observable": "populated_points", "kind": "after_equals", "requires_change": True,
                     "value": {"points": [["wall-01", "new", "Walk to the wall", "The wall blocks the water."]]}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [{**_POPULATED_DRAFT, "rounds": [{**_POPULATED_DRAFT["rounds"][0], "scoring_points": [{**_POPULATED_DRAFT["rounds"][0]["scoring_points"][0], "operation": "Changed operation"}]}]}]} }},
    {"id": "UI-30", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT], "validation": [{"location": "第 1 轮 · 评分点 partial-01", "message": "预期结果为空", "field": "expected_result", "round_position": 1, "scoring_point_position": 1}]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "first_locate"}],
     "observable": {"name": "validation_focus", "kind": "validation_focus"},
     "expectation": {"observable": "validation_focus", "kind": "after_equals", "requires_change": True,
                     "value": {"issues": ["第 1 轮 · 评分点 partial-01：预期结果为空"], "focus": ["expected_result", "1", "1"]}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT], "validation": [{"location": "第 1 轮 · 评分点 partial-01", "message": "操作为空", "field": "operation", "round_position": 1, "scoring_point_position": 1}]}}},
    {"id": "UI-31", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_POPULATED_DRAFT], "history": [{"action": "创建草稿", "created_at": "2026-08-11T00:00:00Z"}, {"action": "更新评分点 wall-01", "created_at": "2026-08-12T00:00:00Z"}]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "history_expand_loaded"}],
     "observable": {"name": "history_facts", "kind": "history_facts"},
     "expectation": {"observable": "history_facts", "kind": "after_equals", "requires_change": True,
                     "value": {"actions": ["创建草稿", "更新评分点 wall-01"], "restore": 0}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [_POPULATED_DRAFT], "history": [{"action": "创建草稿", "created_at": "2026-08-11T00:00:00Z"}]}}},
    {"id": "UI-32", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_POPULATED_DRAFT, {"id": "broken", "title": "", "validation_status": "incomplete", "round_count": 5, "updated_at": "2026-08-12T00:00:00Z"}]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
     "observable": {"name": "partial_card", "kind": "partial_card"},
     "expectation": {"observable": "partial_card", "kind": "after_equals", "requires_change": True,
                     "value": {"opened": "Harbor defense", "incomplete": ["未命名草稿", "草稿信息不完整", False]}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [_POPULATED_DRAFT, {"id": "fixed", "title": "Fixed draft", "validation_status": "incomplete", "round_count": 5, "updated_at": "2026-08-12T00:00:00Z"}]}}},
    {"id": "UI-33", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT], "validation": [{"location": "第 1 轮", "message": "提示词为空", "field": "prompt", "round_position": 1}]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "edit_partial_prompt"}],
     "observable": {"name": "incomplete_editor", "kind": "incomplete_editor"},
     "expectation": {"observable": "incomplete_editor", "kind": "after_equals", "requires_change": True,
                     "value": {"type": "", "prompt": "Complete the unfinished request.", "save_enabled": True, "ready": False}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [{**_PARTIAL_DRAFT, "validation_status": "ready", "rounds": [{**_PARTIAL_DRAFT["rounds"][0], "prompt": "Already written"}]}], "validation": []}}},
    {"id": "UI-34", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT], "validation": [{"location": "第 1 轮", "message": "轮次类型未选择", "field": "turn_type", "round_position": 1}]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}],
     "observable": {"name": "incomplete_rail", "kind": "incomplete_rail"},
     "expectation": {"observable": "incomplete_rail", "kind": "after_equals", "requires_change": True,
                     "value": {"rounds": [["true", "第 1 轮 · 待选择 · 1 评分点 · 当前编辑"], ["false", "第 2 轮 · 撤除 remove · 0 评分点"]]}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [{**_PARTIAL_DRAFT, "rounds": list(reversed(_PARTIAL_DRAFT["rounds"]))}]}}},
    {"id": "UI-35", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "edit_partial_prompt"}],
     "observable": {"name": "partial_round", "kind": "partial_round"},
     "expectation": {"observable": "partial_round", "kind": "after_equals", "requires_change": True,
                     "value": {"type": "", "prompt": "Complete the unfinished request."}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [{**_PARTIAL_DRAFT, "rounds": [{**_PARTIAL_DRAFT["rounds"][0], "turn_type": "build"}]}]}}},
    {"id": "UI-36", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "edit_partial_point"}],
     "observable": {"name": "partial_point", "kind": "partial_point"},
     "expectation": {"observable": "partial_point", "kind": "after_equals", "requires_change": True,
                     "value": {"point": ["partial-01", "", "Inspect the absence.", ""]}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [{**_PARTIAL_DRAFT, "rounds": [{**_PARTIAL_DRAFT["rounds"][0], "scoring_points": [{**_PARTIAL_DRAFT["rounds"][0]["scoring_points"][0], "expected_result": "Already complete"}]}]}]}}},
    {"id": "UI-37", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT], "validation": [{"location": "第 1 轮", "message": "提示词为空", "field": "prompt", "round_position": 1}, {"location": "第 1 轮 · 评分点 partial-01", "message": "操作为空", "field": "operation", "round_position": 1, "scoring_point_position": 1}]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "first_locate"}],
     "observable": {"name": "many_issues", "kind": "many_issues"},
     "expectation": {"observable": "many_issues", "kind": "after_equals", "requires_change": True,
                     "value": {"issues": ["第 1 轮：提示词为空", "第 1 轮 · 评分点 partial-01：操作为空"], "focus": ["prompt", "1", None]}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT], "validation": [{"location": "第 1 轮", "message": "提示词为空", "field": "prompt", "round_position": 1}]}}},
    {"id": "UI-38", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT], "history": [{"action": "创建草稿", "created_at": "2026-08-11T00:00:00Z"}], "history_more": True},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_open_click"}, {"kind": "history_expand_loaded"}, {"kind": "load_history_more"}],
     "observable": {"name": "partial_history", "kind": "partial_history"},
     "expectation": {"observable": "partial_history", "kind": "after_equals", "requires_change": True,
                     "value": {"actions": ["创建草稿", "创建草稿"], "partial": "仅显示部分编辑记录", "more": "加载更多"}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [_PARTIAL_DRAFT], "history": [{"action": "更新草稿标题", "created_at": "2026-08-11T00:00:00Z"}], "history_more": True}}},
    {"id": "UI-39", "viewport": {"width": 1280, "height": 800},
     "fixture": {"kind": "drafts", "drafts": [{"id": "missing-title", "title": "", "validation_status": "incomplete", "round_count": 5, "updated_at": "2026-08-12T00:00:00Z"}]},
     "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}, {"kind": "first_delete_click"}],
     "observable": {"name": "incomplete_target", "kind": "incomplete_target"},
     "expectation": {"observable": "incomplete_target", "kind": "after_equals", "requires_change": True,
                     "value": {"copy": "无法确认删除：目标信息不完整。", "label": "草稿信息不完整", "delete_enabled": False}},
     "negative": {"fixture": {"kind": "drafts", "drafts": [{"id": "complete-target", "title": "Complete target", "validation_status": "incomplete", "round_count": 5, "updated_at": "2026-08-12T00:00:00Z"}]}}},
    {
        "id": "UI-40",
        "viewport": {"width": 1280, "height": 800},
        "fixture": {"kind": "layout", "title": "Long authoring draft title Long authoring draft title Long authoring draft title Long authoring draft title", "count": 18},
        "actions": [{"kind": "capture"}],
        "observable": {"name": "overflow", "kind": "layout"},
        "expectation": {"observable": "overflow", "kind": "after_equals", "requires_change": True, "value": {"title": "Long authoring draft title Long authoring draft title Long authoring draft title Long authoring draft title", "count": 18}},
        "negative": {"fixture": {"kind": "layout", "title": "Short draft", "count": 1}},
    },
    {"id": "UI-41", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "responsive", "surface": "header", "count": 18}, "actions": [{"kind": "capture"}], "observable": {"name": "header", "kind": "responsive"}, "expectation": {"observable": "header", "kind": "after_equals", "requires_change": True, "value": {"viewports": [{"width": 1024, "height": 800}, {"width": 680, "height": 800}]}}, "negative": {"fixture": {"kind": "responsive", "surface": "header", "count": 1}}},
    {"id": "UI-42", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "responsive", "surface": "rail", "count": 18}, "actions": [{"kind": "capture"}], "observable": {"name": "rail", "kind": "responsive"}, "expectation": {"observable": "rail", "kind": "after_equals", "requires_change": True, "value": {"viewports": [{"width": 800, "height": 800}, {"width": 680, "height": 800}]}}, "negative": {"fixture": {"kind": "responsive", "surface": "rail", "count": 1}}},
    {"id": "UI-43", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "responsive", "surface": "points", "count": 18}, "actions": [{"kind": "capture"}], "observable": {"name": "points", "kind": "responsive"}, "expectation": {"observable": "points", "kind": "after_equals", "requires_change": True, "value": {"viewports": [{"width": 1280, "height": 800}]}}, "negative": {"fixture": {"kind": "responsive", "surface": "points", "count": 1}}},
    {"id": "UI-44", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "responsive", "surface": "issues", "count": 18}, "actions": [{"kind": "capture"}], "observable": {"name": "issues", "kind": "responsive"}, "expectation": {"observable": "issues", "kind": "after_equals", "requires_change": True, "value": {"viewports": [{"width": 1280, "height": 800}]}}, "negative": {"fixture": {"kind": "responsive", "surface": "issues", "count": 1}}},
    {"id": "UI-45", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "responsive", "surface": "history", "count": 18}, "actions": [{"kind": "capture"}], "observable": {"name": "history", "kind": "responsive"}, "expectation": {"observable": "history", "kind": "after_equals", "requires_change": True, "value": {"viewports": [{"width": 1280, "height": 800}]}}, "negative": {"fixture": {"kind": "responsive", "surface": "history", "count": 1}}},
    {"id": "UI-46", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "responsive", "surface": "prompt", "count": 18}, "actions": [{"kind": "capture"}], "observable": {"name": "prompt", "kind": "responsive"}, "expectation": {"observable": "prompt", "kind": "after_equals", "requires_change": True, "value": {"viewports": [{"width": 1280, "height": 800}]}}, "negative": {"fixture": {"kind": "responsive", "surface": "prompt", "count": 1}}},
    {"id": "UI-47", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "responsive", "surface": "modes", "count": 1}, "actions": [{"kind": "capture"}], "observable": {"name": "modes", "kind": "responsive"}, "expectation": {"observable": "modes", "kind": "after_equals", "requires_change": True, "value": {"viewports": [{"width": 680, "height": 800}]}}, "negative": {"fixture": {"kind": "responsive", "surface": "modes", "count": 0}}},
    {"id": "UI-48", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "responsive", "surface": "dialog", "count": 18}, "actions": [{"kind": "capture"}], "observable": {"name": "dialog", "kind": "responsive"}, "expectation": {"observable": "dialog", "kind": "after_equals", "requires_change": True, "value": {"viewports": [{"width": 680, "height": 800}]}}, "negative": {"fixture": {"kind": "responsive", "surface": "dialog", "count": 1}}},
    {"id": "UI-49", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "cardinality", "surface": "list", "counts": [0, 1, 18]}, "actions": [{"kind": "capture"}], "observable": {"name": "list", "kind": "cardinality"}, "expectation": {"observable": "list", "kind": "after_equals", "requires_change": True, "value": {"surface": "list"}}, "negative": {"fixture": {"kind": "cardinality", "surface": "list", "counts": [0, 18, 1]}}},
    {"id": "UI-50", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "cardinality", "surface": "rounds", "counts": [0, 1, 18]}, "actions": [{"kind": "capture"}], "observable": {"name": "rounds", "kind": "cardinality"}, "expectation": {"observable": "rounds", "kind": "after_equals", "requires_change": True, "value": {"surface": "rounds"}}, "negative": {"fixture": {"kind": "cardinality", "surface": "rounds", "counts": [0, 18, 1]}}},
    {"id": "UI-51", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "cardinality", "surface": "scoring", "counts": [0, 1, 18]}, "actions": [{"kind": "capture"}], "observable": {"name": "scoring", "kind": "cardinality"}, "expectation": {"observable": "scoring", "kind": "after_equals", "requires_change": True, "value": {"surface": "scoring"}}, "negative": {"fixture": {"kind": "cardinality", "surface": "scoring", "counts": [0, 18, 1]}}},
    {"id": "UI-52", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "cardinality", "surface": "validation", "counts": [0, 1, 18]}, "actions": [{"kind": "capture"}], "observable": {"name": "validation", "kind": "cardinality"}, "expectation": {"observable": "validation", "kind": "after_equals", "requires_change": True, "value": {"surface": "validation"}}, "negative": {"fixture": {"kind": "cardinality", "surface": "validation", "counts": [0, 18, 1]}}},
    {"id": "UI-53", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "cardinality", "surface": "history", "counts": [0, 1, 18]}, "actions": [{"kind": "capture"}], "observable": {"name": "history", "kind": "cardinality"}, "expectation": {"observable": "history", "kind": "after_equals", "requires_change": True, "value": {"surface": "history"}}, "negative": {"fixture": {"kind": "cardinality", "surface": "history", "counts": [0, 18, 1]}}},
    {"id": "UI-54", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "list-title", "value": "Long list title Long list title Long list title Long list title Long list title Long list title"}, "actions": [{"kind": "capture"}], "observable": {"name": "list-title", "kind": "long"}, "expectation": {"observable": "list-title", "kind": "after_equals", "requires_change": True, "value": {"surface": "list-title"}}, "negative": {"fixture": {"kind": "long", "surface": "list-title", "value": "Short title"}}},
    {"id": "UI-55", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "workspace-title", "value": "Long workspace title Long workspace title Long workspace title Long workspace title Long workspace title"}, "actions": [{"kind": "capture"}], "observable": {"name": "workspace-title", "kind": "long"}, "expectation": {"observable": "workspace-title", "kind": "after_equals", "requires_change": True, "value": {"surface": "workspace-title"}}, "negative": {"fixture": {"kind": "long", "surface": "workspace-title", "value": "Short title"}}},
    {"id": "UI-56", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "prompt", "value": "Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt"}, "actions": [{"kind": "capture"}], "observable": {"name": "prompt-preview", "kind": "long"}, "expectation": {"observable": "prompt-preview", "kind": "after_equals", "requires_change": True, "value": {"surface": "prompt"}}, "negative": {"fixture": {"kind": "long", "surface": "prompt", "value": "Short prompt"}}},
    {"id": "UI-57", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "prompt", "value": "Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt Long prompt"}, "actions": [{"kind": "capture"}], "observable": {"name": "prompt-editor", "kind": "long"}, "expectation": {"observable": "prompt-editor", "kind": "after_equals", "requires_change": True, "value": {"surface": "prompt"}}, "negative": {"fixture": {"kind": "long", "surface": "prompt", "value": "Short prompt"}}},
    {"id": "UI-58", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "point-fields", "value": "Long scoring field Long scoring field Long scoring field Long scoring field Long scoring field Long scoring field"}, "actions": [{"kind": "capture"}], "observable": {"name": "point-fields", "kind": "long"}, "expectation": {"observable": "point-fields", "kind": "after_equals", "requires_change": True, "value": {"surface": "point-fields"}}, "negative": {"fixture": {"kind": "long", "surface": "point-fields", "value": "Short value"}}},
    {"id": "UI-59", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "issue", "value": "Long issue Long issue Long issue Long issue Long issue Long issue Long issue Long issue"}, "actions": [{"kind": "capture"}], "observable": {"name": "issue", "kind": "long"}, "expectation": {"observable": "issue", "kind": "after_equals", "requires_change": True, "value": {"surface": "issue"}}, "negative": {"fixture": {"kind": "long", "surface": "issue", "value": "Short issue"}}},
    {"id": "UI-60", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "history", "value": "Long history Long history Long history Long history Long history Long history Long history"}, "actions": [{"kind": "capture"}], "observable": {"name": "history", "kind": "long"}, "expectation": {"observable": "history", "kind": "after_equals", "requires_change": True, "value": {"surface": "history"}}, "negative": {"fixture": {"kind": "long", "surface": "history", "value": "Short history"}}},
    {"id": "UI-61", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "modes", "value": "680"}, "actions": [{"kind": "capture"}], "observable": {"name": "modes", "kind": "long"}, "expectation": {"observable": "modes", "kind": "after_equals", "requires_change": True, "value": {"surface": "modes"}}, "negative": {"fixture": {"kind": "long", "surface": "modes", "value": "1024"}}},
    {"id": "UI-62", "viewport": {"width": 1280, "height": 800}, "fixture": {"kind": "long", "surface": "dialog", "value": "Long confirmation Long confirmation Long confirmation Long confirmation Long confirmation Long confirmation"}, "actions": [{"kind": "capture"}], "observable": {"name": "dialog", "kind": "long"}, "expectation": {"observable": "dialog", "kind": "after_equals", "requires_change": True, "value": {"surface": "dialog"}}, "negative": {"fixture": {"kind": "long", "surface": "dialog", "value": "Short confirmation"}}},
)


class _StaticHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


class TaskAuthoringBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), lambda *args: _StaticHandler(*args, directory=STATIC_ROOT))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.origin = f"http://127.0.0.1:{cls.server.server_port}"
        cls.playwright = sync_playwright().start()
        try:
            cls.browser = cls.playwright.chromium.launch(headless=True, args=browser_launch_args())
        except Exception as error:
            cls.playwright.stop()
            cls.server.shutdown()
            raise RuntimeError(f"Chromium launch failed for task authoring browser tests: {error}") from error

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()

    @staticmethod
    def _draft(identifier, title, revision=1):
        return {
            "id": identifier,
            "title": title,
            "revision": revision,
            "validation_status": "incomplete",
            "round_count": 5,
            "created_at": "2026-08-11T00:00:00Z",
            "updated_at": "2026-08-11T00:00:00Z",
            "issues": [],
            "rounds": [{
                "id": f"{identifier}-r{index}",
                "turn_type": "build",
                "prompt": f"Prompt {index}",
                "scoring_points": [{
                    "id": f"{identifier}-p{index}",
                    "point_id": f"point-{index}",
                    "category": "new",
                    "operation": f"operate {index}",
                    "expected_result": f"result {index}",
                }],
            } for index in range(5)],
        }

    def _page(self, *, drafts=None, create_draft=None, history_items=None, history_more=False, validation_issues=None,
              enter_drafts=True, open_first=True):
        context = self.browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        if drafts is None:
            drafts = [self._draft("draft-a", "Draft A"), self._draft("draft-b", "Draft B")]
        page.add_init_script("window.__authoringSeed = " + json.dumps(copy.deepcopy(drafts)))
        page.add_init_script("window.__authoringCreateSeed = " + json.dumps(copy.deepcopy(create_draft)))
        page.add_init_script("window.__authoringHistorySeed = " + json.dumps(copy.deepcopy(history_items)))
        page.add_init_script("window.__authoringValidationSeed = " + json.dumps(copy.deepcopy(validation_issues or [])))
        page.add_init_script("window.__authoringHistoryMore = " + json.dumps(history_more))
        page.add_init_script("""
            (() => {
                const drafts = window.__authoringSeed;
                const state = {
                    drafts, delaySave: false, releaseSave: null,
                    delayOpenId: null, releaseOpen: null,
                    delayHistoryId: null, releaseHistory: null, lifecycleRequests: [],
                    deferLists: false, listRequests: [], heldResponse: null, heldRequests: [],
                    requestCounts: {}, failure: null,
                    createDraft: window.__authoringCreateSeed,
                    historyItems: window.__authoringHistorySeed,
                    validationIssues: window.__authoringValidationSeed,
                    historyHasMore: window.__authoringHistoryMore,
                };
                const response = value => new Response(JSON.stringify(value), {
                    status: 200, headers: { 'Content-Type': 'application/json' },
                });
                const summary = draft => ({
                    id: draft.id, title: draft.title, revision: draft.revision,
                    validation_status: draft.validation_status, round_count: draft.round_count ?? draft.rounds.length,
                    created_at: draft.created_at, updated_at: draft.updated_at,
                });
                const listResponse = snapshot => response(snapshot);
                state.failureResponse = request => {
                    state.requestCounts[request] = (state.requestCounts[request] || 0) + 1;
                    const failure = state.failure;
                    if (!failure || failure.request !== request || state.requestCounts[request] <= failure.after) return null;
                    return new Response(failure.body, { status: failure.status });
                };
                state.releaseList = (index, failure = false) => {
                    const request = state.listRequests.splice(index, 1)[0];
                    if (!request) throw new Error('list request unavailable');
                    request.resolve(failure ? new Response('', { status: 500 }) : listResponse(request.snapshot));
                };
                state.holdResponse = (kind, responseFactory) => new Promise(resolve => {
                    const id = `${kind}-${state.heldRequests.length + 1}`;
                    state.heldRequests.push({ id, kind, resolve, responseFactory });
                });
                state.releaseHeldResponse = (requestId, failure = false) => {
                    const index = state.heldRequests.findIndex(request => request.id === requestId);
                    const request = state.heldRequests.splice(index, 1)[0];
                    if (!request) throw new Error('held request unavailable');
                    request.resolve(failure ? new Response('', { status: 500 }) : request.responseFactory());
                };
                window.__authoringTest = state;
                window.fetch = async (url, options = {}) => {
                    const path = new URL(url, location.href).pathname;
                    if (path === '/api/runtime-config') return response({});
                    if (path === '/api/harnesses' || path === '/api/eval') return response([]);
                    if (path === '/api/experiments') {
                        const failed = state.failureResponse('mode');
                        if (failed) return failed;
                        if (state.heldResponse === 'mode') return state.holdResponse('mode', () => response([]));
                        return response([]);
                    }
                    if (path === '/api/drafts' && !options.method) {
                        const failed = state.failureResponse('list');
                        if (failed) return failed;
                        const snapshot = state.drafts.map(draft => ({ ...summary(draft) }));
                        if (state.heldResponse === 'list') {
                            return state.holdResponse('list', () => listResponse(snapshot));
                        }
                        if (state.deferLists) {
                            return new Promise(resolve => { state.listRequests.push({ snapshot, resolve }); });
                        }
                        return response(snapshot);
                    }
                    if (path === '/api/drafts' && options.method === 'POST') {
                        const identifier = `draft-created-${state.drafts.length + 1}`;
                        const created = state.createDraft || {
                            ...state.drafts[0],
                            id: identifier,
                            title: 'Created C',
                            revision: 1,
                            rounds: state.drafts[0].rounds.map(round => ({
                                ...round,
                                id: `${identifier}-${round.id}`,
                                scoring_points: round.scoring_points.map(point => ({
                                    ...point,
                                    id: `${identifier}-${point.id}`,
                                })),
                            })),
                        };
                        const create = () => {
                            state.drafts.push(created);
                            return response(created);
                        };
                        if (state.heldResponse === 'create') return state.holdResponse('create', create);
                        return create();
                    }
                    if (path.endsWith('/history')) {
                        const failed = state.failureResponse('history');
                        if (failed) return failed;
                        const history = () => response({
                            items: state.historyItems === null ? [{ action: `history-${path.split('/')[3]}`, created_at: '2026-08-11T00:00:00Z' }] : state.historyItems,
                            has_more: state.historyHasMore,
                        });
                        if (state.heldResponse === 'history') return state.holdResponse('history', history);
                        if (state.delayHistoryId && path.includes(state.delayHistoryId)) {
                            return new Promise(resolve => { state.releaseHistory = () => resolve(history()); });
                        }
                        return history();
                    }
                    if (path === '/api/drafts/validate') {
                        const failed = state.failureResponse('validation');
                        if (failed) return failed;
                        if (state.heldResponse === 'validation') return state.holdResponse('validation', () => response(state.validationIssues));
                        return response(state.validationIssues);
                    }
                    const draft = state.drafts.find(item => path.includes(item.id));
                    if (draft && !options.method) {
                        const failed = state.failureResponse('open');
                        if (failed) return failed;
                        if (state.heldResponse === 'open') return state.holdResponse('open', () => response(draft));
                        if (state.delayOpenId === draft.id) {
                            return new Promise(resolve => {
                                state.releaseOpen = () => resolve(response(draft));
                            });
                        }
                        return response(draft);
                    }
                    if (draft && path.endsWith('/snapshot') && options.method === 'PUT') {
                        const save = () => {
                            const payload = JSON.parse(options.body);
                            Object.assign(draft, payload, { revision: draft.revision + 1, issues: [], validation_status: 'incomplete' });
                            draft.round_count = draft.rounds.length;
                            return response(draft);
                        };
                        if (state.heldResponse === 'save') return state.holdResponse('save', save);
                        if (state.delaySave) return new Promise(resolve => { state.releaseSave = () => resolve(save()); });
                        return save();
                    }
                    if (draft && path.endsWith('/duplicate') && options.method === 'POST') {
                        const payload = JSON.parse(options.body);
                        state.lifecycleRequests.push({ kind: 'duplicate', id: draft.id, revision: payload.base_revision });
                        if (payload.base_revision !== draft.revision) return new Response('', { status: 409 });
                        const duplicate = () => response({ ...draft, id: `${draft.id}-copy`, title: `${draft.title} copy`, revision: 1 });
                        if (state.heldResponse === 'duplicate') return state.holdResponse('duplicate', duplicate);
                        return duplicate();
                    }
                    if (draft && options.method === 'DELETE') {
                        const failed = state.failureResponse('delete');
                        if (failed) return failed;
                        const payload = JSON.parse(options.body);
                        state.lifecycleRequests.push({ kind: 'delete', id: draft.id, revision: payload.base_revision });
                        if (payload.base_revision !== draft.revision) return new Response('', { status: 409 });
                        const deleted = () => {
                            state.drafts = state.drafts.filter(item => item.id !== draft.id);
                            return new Response(null, { status: 204 });
                        };
                        if (state.heldResponse === 'delete') return state.holdResponse('delete', deleted);
                        return deleted();
                    }
                    return new Response('', { status: 404 });
                };
            })();
        """)
        page.goto(self.origin, wait_until="networkidle")
        page.wait_for_function("""() => [...document.styleSheets].some(sheet => {
            try {
                return [...sheet.cssRules].some(rule =>
                    rule.selectorText === '.draft-card-open strong, .draft-card-open span'
                    && rule.style.textOverflow === 'ellipsis'
                );
            } catch (_) {
                return false;
            }
        })""")
        if enter_drafts:
            page.get_by_role("button", name="构建题目").click()
            page.locator("#draft-list h3").wait_for()
            if open_first and drafts:
                page.get_by_role("button", name=drafts[0]["title"]).click()
                page.get_by_label("任务名称").wait_for()
        return context, page

    def _reveal_draft_list(self, page):
        """Expand #draft-list when an open workspace has collapsed it to the current-task bar.

        Guarded on the collapsed class so it stays idempotent when called inside a loop, and routed
        through the bar's disclosure toggle rather than 返回任务草稿 because the toggle only mutates
        classes: it neither re-renders the list nor navigates, so it cannot trip the unsaved-changes
        guard in the dirty-draft tests that need it.
        """
        if page.locator("#draft-list.has-open-draft").count():
            page.locator("[data-ui='draft-list-toggle']").click()

    def _open_draft_actions(self, page, index=0):
        """Reveal one card's secondary lifecycle actions without changing its draft state."""
        self._reveal_draft_list(page)
        card = page.locator(".draft-card").nth(index)
        disclosure = card.locator(".draft-card-actions details")
        if not disclosure.get_attribute("open"):
            disclosure.locator("summary").click()
        return card

    def test_standalone_builder_opens_directly_as_a_three_stage_authoring_page(self):
        context, page = self._page(enter_drafts=False, open_first=False)
        try:
            navigation = page.locator(".nav-btn").evaluate_all(
                "buttons => buttons.map(button => [button.dataset.view, button.textContent.trim()])"
            )
            self.assertEqual(navigation, [["authoring", "构建题目"]])

            page.get_by_role("button", name="构建题目").click()
            self.assertTrue(page.locator("#authoring-section").is_visible())
            self.assertEqual(page.get_by_role("tab").count(), 3)
            self.assertIn("轮次任务", page.locator("#authoring-task-tab").inner_text())
            self.assertIn("Harness 构建与试玩", page.locator("#authoring-build-tab").inner_text())
            self.assertIn("人工复核", page.locator("#authoring-review-tab").inner_text())
            page.locator("#authoring-build-tab").click()
            self.assertTrue(page.locator("#authoring-build-panel").is_visible())
            self.assertIn("先选择一个轮次任务", page.locator("#authoring-build-empty").inner_text())
            self.assertEqual(page.locator("#longhorizon-section, #create-section, #tasks-section").count(), 0)
        finally:
            context.close()

    def test_task_package_import_controls_offer_zip_and_local_folder(self):
        imported = self._draft("imported-package", "Imported package")
        context, page = self._page(drafts=[imported], open_first=False)
        try:
            page.evaluate("""() => {
                const inheritedFetch = window.fetch;
                const response = (value, status = 200) => new Response(JSON.stringify(value), {
                    status, headers: {'Content-Type': 'application/json'},
                });
                window.__folderImportRequests = [];
                window.fetch = async (url, options = {}) => {
                    const parsed = new URL(url, location.href);
                    if (parsed.pathname === '/api/drafts/folder-picker') {
                        window.__folderImportRequests.push([parsed.pathname, JSON.parse(options.body)]);
                        return response({path: 'C:\\\\exports\\\\arena-task-package'});
                    }
                    if (parsed.pathname === '/api/drafts/task-packages/import/folder') {
                        window.__folderImportRequests.push([parsed.pathname, JSON.parse(options.body)]);
                        return response({package_id: 'package', draft_id: 'imported-package', title: 'Imported package', build_count: 1, checkpoint_count: 2}, 201);
                    }
                    return inheritedFetch(url, options);
                };
            }""")

            self.assertTrue(page.get_by_role("button", name="导入任务包 ZIP").is_visible())
            self.assertEqual(page.get_by_label("任务包文件夹路径").count(), 0)
            page.locator("[data-ui='task-package-folder-import']").click()
            page.wait_for_function("() => window.__folderImportRequests.length === 2")
            self.assertEqual(page.evaluate("window.__folderImportRequests"), [
                ["/api/drafts/folder-picker", {"initial_path": None}],
                ["/api/drafts/task-packages/import/folder", {"folder_path": "C:\\exports\\arena-task-package"}],
            ])
        finally:
            context.close()

    def test_authoring_chrome_is_compact_and_reaches_primary_work_above_fold(self):
        context, page = self._page(drafts=[self._draft("compact-draft", "Compact draft")], open_first=False)
        try:
            page.set_viewport_size({"width": 1440, "height": 1000})
            hero = page.locator(".authoring-hero")
            tabs = page.get_by_role("tab")
            self.assertEqual(tabs.evaluate_all("items => items.map(item => [item.id, item.getAttribute('aria-controls')])"), [
                ["authoring-task-tab", "authoring-task-panel"],
                ["authoring-build-tab", "authoring-build-panel"],
                ["authoring-review-tab", "authoring-review-panel"],
            ])
            self.assertEqual(hero.locator("h2").count(), 1)
            self.assertEqual(hero.locator("p").count(), 1)
            self.assertEqual(hero.locator(".authoring-lead").count(), 1)
            self.assertEqual(page.locator(".authoring-facts, #lh-steps, .authoring-stage-intro").count(), 0)
            new_draft = page.get_by_role("button", name="+ 新建任务草稿")
            self.assertLessEqual(new_draft.bounding_box()["y"] + new_draft.bounding_box()["height"], 1000 * 0.45)

            page.evaluate("""() => {
                draftState.active = structuredClone(window.__authoringTest.drafts[0]);
                draftState.active.validation_status = 'ready';
                draftState.dirty = false;
                draftState.laneMode = true;
                draftState.laneSet = null;
                draftState.laneBinding = null;
                draftState.laneAdapters = [{ id: 'codex', display_name: 'Codex', version: 'test', kind: 'local_trusted', eligible: true, capabilities: {} }];
                draftState.laneSelection = ['codex'];
                draftState.laneStatus = '';
                draftState.authoringStage = 'build';
                syncAuthoringStageShell();
                renderLaneWorkspace();
            }""")
            self.assertEqual(page.locator(".lane-header").get_by_role("button", name="返回任务草稿").count(), 0)
            self.assertEqual(page.locator(".lane-workspace-body > .lane-summary").count(), 0)
            self.assertEqual(page.locator(".lane-scoring-rail").count(), 1)
            self.assertEqual(page.locator("[data-ui='harness-batch-builder']").count(), 1)
            self.assertEqual(page.locator("[data-ui='draft-batch-adapter-picker']").count(), 1)
        finally:
            context.close()

    def test_draft_secondary_actions_use_one_accessible_disclosure_at_680_and_679(self):
        draft = self._draft("secondary-draft", "Secondary draft")
        for width in (680, 679):
            with self.subTest(width=width):
                context, page = self._page(drafts=[draft], open_first=False)
                try:
                    page.set_viewport_size({"width": width, "height": 1000})
                    card = page.locator(".draft-card")
                    disclosure = card.locator(".draft-card-actions details")
                    self.assertEqual(disclosure.count(), 1)
                    self.assertFalse(disclosure.evaluate("element => element.open"))
                    summary = disclosure.locator("summary")
                    self.assertGreaterEqual(summary.bounding_box()["height"], 44)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                    self.assertLessEqual(card.bounding_box()["x"] + card.bounding_box()["width"], width)
                    self.assertLessEqual(disclosure.bounding_box()["x"] + disclosure.bounding_box()["width"], width)

                    summary.click()
                    self.assertTrue(disclosure.evaluate("element => element.open"))
                    self.assertLessEqual(card.bounding_box()["x"] + card.bounding_box()["width"], width)
                    self.assertLessEqual(disclosure.bounding_box()["x"] + disclosure.bounding_box()["width"], width)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                    if width == 680:
                        card.get_by_role("button", name="重命名").click()
                        page.locator("#draft-rename-secondary-draft").press("Escape")
                        disclosure = card.locator(".draft-card-actions details")
                        summary = disclosure.locator("summary")
                        self.assertFalse(disclosure.evaluate("element => element.open"))
                        summary.focus()
                        summary.press("Space")
                        self.assertTrue(disclosure.evaluate("element => element.open"))
                        self.assertEqual(card.locator(".draft-card-action-menu button").all_text_contents(), ["重命名", "复制", "删除"])
                        card.get_by_role("button", name="删除").click()
                        page.get_by_role("dialog", name="删除草稿？").get_by_role("button", name="继续编辑草稿").click()
                finally:
                    context.close()

    def test_stale_create_completion_cannot_replace_newer_dirty_draft(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                window.__authoringTest.heldResponse = 'create';
                window.__heldCreate = createDraftNow();
            }""")
            page.wait_for_function("window.__authoringTest.heldRequests.some(request => request.kind === 'create')")
            page.evaluate("openDraftNow('draft-b')")
            page.wait_for_function("draftState.active?.id === 'draft-b'")
            page.get_by_label('任务名称').fill('Newest B title')
            page.locator('[data-draft-field="prompt"]').first.fill('Newest B prompt')
            page.locator('.scoring-point-card').first.get_by_label('操作').fill('Newest B operation')
            request_id = page.evaluate("window.__authoringTest.heldRequests.find(request => request.kind === 'create').id")
            page.evaluate("requestId => window.__authoringTest.releaseHeldResponse(requestId)", request_id)
            page.evaluate("() => window.__heldCreate")

            self.assertEqual(page.evaluate('draftState.active.id'), 'draft-b')
            self.assertTrue(page.evaluate('draftState.dirty'))
            self.assertEqual(page.get_by_label('任务名称').input_value(), 'Newest B title')
            self.assertEqual(page.locator('[data-draft-field="prompt"]').first.input_value(), 'Newest B prompt')
            self.assertEqual(page.locator('.scoring-point-card').first.get_by_label('操作').input_value(), 'Newest B operation')
            self.assertEqual(page.evaluate('draftState.history[0].action'), 'history-draft-b')
        finally:
            context.close()

    def test_same_draft_edit_blocks_stale_create_adoption(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                window.__authoringTest.heldResponse = 'create';
                window.__heldCreate = createDraftNow();
            }""")
            page.wait_for_function("window.__authoringTest.heldRequests.some(request => request.kind === 'create')")
            page.get_by_label('任务名称').fill('Newest A title')
            page.locator('[data-draft-field="prompt"]').first.fill('Newest A prompt')
            page.locator('.scoring-point-card').first.get_by_label('操作').fill('Newest A operation')
            page.get_by_label('任务名称').focus()
            request_id = page.evaluate("window.__authoringTest.heldRequests.find(request => request.kind === 'create').id")
            page.evaluate("requestId => window.__authoringTest.releaseHeldResponse(requestId)", request_id)
            page.evaluate("() => window.__heldCreate")

            self.assertEqual(page.evaluate('draftState.active.id'), 'draft-a')
            self.assertTrue(page.evaluate('draftState.dirty'))
            self.assertEqual(page.get_by_label('任务名称').input_value(), 'Newest A title')
            self.assertEqual(page.locator('[data-draft-field="prompt"]').first.input_value(), 'Newest A prompt')
            self.assertEqual(page.locator('.scoring-point-card').first.get_by_label('操作').input_value(), 'Newest A operation')
            self.assertTrue(page.get_by_label('任务名称').evaluate("element => element === document.activeElement"))
            self.assertTrue(any(
                draft_id.startswith('draft-created')
                for draft_id in page.evaluate('draftState.drafts.map(draft => draft.id)')
            ))
        finally:
            context.close()

    def test_stale_save_completion_cannot_replace_newer_dirty_draft(self):
        context, page = self._page()
        try:
            page.get_by_label('任务名称').fill('Saving A title')
            page.locator('[data-draft-field="prompt"]').first.fill('Saving A prompt')
            page.locator('.scoring-point-card').first.get_by_label('操作').fill('Saving A operation')
            page.evaluate("""() => {
                window.__authoringTest.heldResponse = 'save';
                window.__heldSave = saveDraft();
            }""")
            page.wait_for_function("window.__authoringTest.heldRequests.some(request => request.kind === 'save')")
            page.evaluate("openDraftNow('draft-b')")
            page.wait_for_function("draftState.active?.id === 'draft-b'")
            page.get_by_label('任务名称').fill('Newest B title')
            page.locator('[data-draft-field="prompt"]').first.fill('Newest B prompt')
            page.locator('.scoring-point-card').first.get_by_label('操作').fill('Newest B operation')
            request_id = page.evaluate("window.__authoringTest.heldRequests.find(request => request.kind === 'save').id")
            page.evaluate("requestId => window.__authoringTest.releaseHeldResponse(requestId)", request_id)
            page.evaluate("() => window.__heldSave")

            self.assertEqual(page.evaluate('draftState.active.id'), 'draft-b')
            self.assertTrue(page.evaluate('draftState.dirty'))
            self.assertEqual(page.get_by_label('任务名称').input_value(), 'Newest B title')
            self.assertEqual(page.locator('[data-draft-field="prompt"]').first.input_value(), 'Newest B prompt')
            self.assertEqual(page.locator('.scoring-point-card').first.get_by_label('操作').input_value(), 'Newest B operation')
            self.assertEqual(page.evaluate('draftState.history[0].action'), 'history-draft-b')
        finally:
            context.close()

    def test_stale_duplicate_completion_cannot_replace_newer_dirty_draft(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                window.__authoringTest.heldResponse = 'duplicate';
                window.__heldDuplicate = duplicateDraftNow('draft-a');
            }""")
            page.wait_for_function("window.__authoringTest.heldRequests.some(request => request.kind === 'duplicate')")
            page.evaluate("openDraftNow('draft-b')")
            page.wait_for_function("draftState.active?.id === 'draft-b'")
            page.get_by_label('任务名称').fill('Newest B title')
            page.locator('[data-draft-field="prompt"]').first.fill('Newest B prompt')
            page.locator('.scoring-point-card').first.get_by_label('操作').fill('Newest B operation')
            request_id = page.evaluate("window.__authoringTest.heldRequests.find(request => request.kind === 'duplicate').id")
            page.evaluate("requestId => window.__authoringTest.releaseHeldResponse(requestId)", request_id)
            page.evaluate("() => window.__heldDuplicate")

            self.assertEqual(page.evaluate('draftState.active.id'), 'draft-b')
            self.assertTrue(page.evaluate('draftState.dirty'))
            self.assertEqual(page.get_by_label('任务名称').input_value(), 'Newest B title')
            self.assertEqual(page.locator('[data-draft-field="prompt"]').first.input_value(), 'Newest B prompt')
            self.assertEqual(page.locator('.scoring-point-card').first.get_by_label('操作').input_value(), 'Newest B operation')
            self.assertEqual(page.evaluate('draftState.history[0].action'), 'history-draft-b')
        finally:
            context.close()

    def test_same_draft_edit_blocks_stale_duplicate_adoption(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                window.__authoringTest.heldResponse = 'duplicate';
                window.__heldDuplicate = duplicateDraftNow('draft-a');
            }""")
            page.wait_for_function("window.__authoringTest.heldRequests.some(request => request.kind === 'duplicate')")
            page.get_by_label('任务名称').fill('Newest A title')
            page.locator('[data-draft-field="prompt"]').first.fill('Newest A prompt')
            page.locator('.scoring-point-card').first.get_by_label('操作').fill('Newest A operation')
            page.get_by_label('任务名称').focus()
            request_id = page.evaluate("window.__authoringTest.heldRequests.find(request => request.kind === 'duplicate').id")
            page.evaluate("requestId => window.__authoringTest.releaseHeldResponse(requestId)", request_id)
            page.evaluate("() => window.__heldDuplicate")

            self.assertEqual(page.evaluate('draftState.active.id'), 'draft-a')
            self.assertTrue(page.evaluate('draftState.dirty'))
            self.assertEqual(page.get_by_label('任务名称').input_value(), 'Newest A title')
            self.assertEqual(page.locator('[data-draft-field="prompt"]').first.input_value(), 'Newest A prompt')
            self.assertEqual(page.locator('.scoring-point-card').first.get_by_label('操作').input_value(), 'Newest A operation')
            self.assertTrue(page.get_by_label('任务名称').evaluate("element => element === document.activeElement"))
        finally:
            context.close()

    def test_pending_delete_ignores_escape_and_retains_focus_until_settled(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                context, page = self._page()
                try:
                    page.evaluate("window.__authoringTest.heldResponse = 'delete'")
                    # The list collapses to the current-task bar while a workspace is open, so the card
                    # actions are reached through the bar's disclosure toggle.
                    page.locator("[data-ui='draft-list-toggle']").click()
                    self._open_draft_actions(page).locator('.destructive').click()
                    page.get_by_role('dialog').get_by_role('button', name='删除草稿').click()
                    page.wait_for_function("window.__authoringTest.heldRequests.some(request => request.kind === 'delete')")
                    dialog = page.get_by_role('dialog')
                    page.keyboard.press('Escape')
                    page.keyboard.press('Tab')
                    self.assertTrue(dialog.is_visible())
                    self.assertTrue(page.evaluate("document.querySelector('[role=dialog]').contains(document.activeElement)"))
                    request_id = page.evaluate("window.__authoringTest.heldRequests.find(request => request.kind === 'delete').id")
                    page.evaluate("([requestId, failure]) => window.__authoringTest.releaseHeldResponse(requestId, failure)", [request_id, failure])
                    if failure:
                        page.get_by_text('删除失败，未删除任何内容。请重试。').wait_for()
                        self.assertTrue(dialog.is_visible())
                        self.assertTrue(page.get_by_role('dialog').get_by_role('button', name='继续编辑草稿').is_enabled())
                        self.assertTrue(page.get_by_role('dialog').get_by_role('button', name='删除草稿').is_enabled())
                    else:
                        page.wait_for_function("document.querySelector('[role=dialog]') === null")
                finally:
                    context.close()

    def test_selected_round_has_visible_current_text_and_localized_type_labels(self):
        draft = self._draft("localized-rounds", "Localized rounds")
        for round_item, turn_type in zip(draft["rounds"][:4], ("build", "add", "modify", "remove")):
            round_item["turn_type"] = turn_type
        context, page = self._page(drafts=[draft])
        try:
            expected = ("构建 build", "新增 add", "修改 modify", "撤除 remove")
            items = page.locator('.draft-round-item')
            self.assertEqual(items.count(), 5)
            for index, label in enumerate(expected):
                self.assertIn(label, items.nth(index).inner_text())
            self.assertIn("当前编辑", items.nth(0).inner_text())
            self.assertEqual(items.nth(0).get_attribute("aria-current"), "true")
            page.locator('.draft-round-select').nth(2).click()
            self.assertIn("当前编辑", items.nth(2).inner_text())
            self.assertEqual(items.nth(2).get_attribute("aria-current"), "true")
            self.assertNotIn("当前编辑", items.nth(0).inner_text())
            self.assertEqual(items.nth(0).get_attribute("aria-current"), "false")
        finally:
            context.close()

    def test_absence_guidance_updates_and_remains_advisory(self):
        context, page = self._page()
        try:
            card = page.locator('.scoring-point-card').first
            category = card.get_by_label("类别")
            category.select_option("absence")
            helper = card.get_by_text("仅在 remove 轮使用；分别说明如何观察功能已不存在。", exact=True)
            self.assertTrue(helper.is_visible())
            card.get_by_label("操作").fill("")
            card.get_by_label("预期可观察结果").fill("")
            self.assertTrue(page.get_by_role("button", name="保存草稿").is_enabled())
            category.select_option("new")
            self.assertFalse(helper.is_visible())
        finally:
            context.close()

    def test_literal_ui_state_ledger_is_defined_once(self):
        tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        assignments = [
            node for node in tree.body
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "UI_STATE_MATRIX" for target in node.targets)
        ]
        self.assertEqual(len(assignments), 1)
        matrix = assignments[0].value
        self.assertIsInstance(matrix, ast.Tuple)
        self.assertEqual(len(matrix.elts), 62)
        expected_ids = [f"UI-{number:02d}" for number in range(1, 63)]
        actual_ids = []
        for row in matrix.elts:
            self.assertIsInstance(row, ast.Dict)
            keys = {
                key.value for key in row.keys
                if isinstance(key, ast.Constant) and isinstance(key.value, str)
            }
            self.assertTrue({"id", "fixture", "actions", "observable", "expectation", "negative"} <= keys)
            for key, value in zip(row.keys, row.values):
                if len(actual_ids) >= 39 and isinstance(key, ast.Constant) and key.value in {"fixture", "actions", "observable", "expectation", "negative"}:
                    self.assertFalse(any(isinstance(node, (ast.Name, ast.Call, ast.ListComp, ast.DictComp, ast.GeneratorExp)) for node in ast.walk(value)))
            id_values = [
                value for key, value in zip(row.keys, row.values)
                if isinstance(key, ast.Constant) and key.value == "id"
            ]
            self.assertEqual(len(id_values), 1)
            self.assertIsInstance(id_values[0], ast.Constant)
            self.assertIsInstance(id_values[0].value, str)
            actual_ids.append(id_values[0].value)
        self.assertEqual(actual_ids, expected_ids)
        forbidden = {
            "_UI40_LAYOUT_ROWS", "_UI41_48_LAYOUT_ROWS", "_UI49_CARDINALITY",
            "_UI50_53_CARDINALITIES", "_UI54_62_LONG_ROWS", "_FINAL_UI_IDS",
        }
        assigned_names = {
            target.id for node in tree.body if isinstance(node, ast.Assign)
            for target in node.targets if isinstance(target, ast.Name)
        }
        self.assertFalse(forbidden & assigned_names)
        aggregate = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "test_ui_state_matrix_is_row_contained_and_generic"
        )
        self.assertEqual(sum(isinstance(node, ast.For) for node in ast.walk(aggregate)), 1)
        self.assertFalse(any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr.startswith("test_ui_")
            for node in ast.walk(aggregate)
        ))

    def test_unsaved_guard_covers_switch_back_and_mode_navigation(self):
        context, page = self._page()
        try:
            title = page.get_by_label("任务名称")
            title.fill("Unsaved title")
            self._reveal_draft_list(page)
            page.get_by_role("button", name="Draft B").click()
            dialog = page.get_by_role("dialog", name="未保存的更改")
            self.assertTrue(dialog.is_visible())
            self.assertEqual(page.evaluate("document.activeElement.textContent"), "取消")
            page.keyboard.press("Escape")
            self.assertEqual(title.input_value(), "Unsaved title")
            self.assertIn("Draft B", page.evaluate("document.activeElement.textContent"))

            page.get_by_role("button", name="返回任务草稿").click()
            page.get_by_role("button", name="放弃更改").click()
            self.assertFalse(page.get_by_label("任务名称").is_visible())

            page.get_by_role("button", name="Draft A").click()
            page.get_by_label("任务名称").fill("Mode draft")
            page.locator("#authoring-build-tab").click()
            self.assertTrue(page.get_by_role("dialog", name="未保存的更改").is_visible())
            page.get_by_role("button", name="取消").click()
            self.assertTrue(page.get_by_label("任务名称").is_visible())
            self.assertEqual(page.locator("#authoring-task-tab").get_attribute("aria-selected"), "true")
        finally:
            context.close()

    def test_edit_during_delayed_save_remains_dirty_and_resavable(self):
        context, page = self._page()
        try:
            title = page.get_by_label("任务名称")
            title.fill("Captured title")
            page.evaluate("window.__authoringTest.delaySave = true")
            page.wait_for_timeout(50)
            page.get_by_role("button", name="保存草稿").click()
            page.wait_for_function("window.__authoringTest.releaseSave !== null")
            title.fill("Later title")
            page.wait_for_function("window.__authoringTest.releaseSave !== null")
            page.evaluate("window.__authoringTest.releaseSave()")
            page.get_by_text("后续修改尚未保存").wait_for()
            self.assertEqual(title.input_value(), "Later title")
            self.assertFalse(page.get_by_role("button", name="保存草稿").is_disabled())
            page.evaluate("window.__authoringTest.delaySave = false")
            page.get_by_role("button", name="保存草稿").click()
            page.get_by_text("草稿已保存").wait_for()
        finally:
            context.close()

    def test_stale_open_cannot_replace_newer_dirty_draft(self):
        context, page = self._page()
        try:
            page.evaluate("window.__authoringTest.delayOpenId = 'draft-a'")
            page.evaluate("() => { window.__pendingOpen = openDraftNow('draft-a'); }")
            page.evaluate("() => { window.__pendingOpenB = openDraftNow('draft-b'); }")
            page.get_by_label("任务名称").wait_for()
            page.get_by_label("任务名称").fill("Draft B unsaved")
            page.get_by_label("本轮用户需求").fill("B prompt remains authoritative")
            page.get_by_label("操作").first.fill("B scoring operation")
            page.evaluate("window.__authoringTest.releaseOpen()")
            page.wait_for_timeout(100)

            self.assertEqual(page.get_by_label("任务名称").input_value(), "Draft B unsaved")
            self.assertEqual(page.get_by_label("本轮用户需求").input_value(), "B prompt remains authoritative")
            self.assertEqual(page.get_by_label("操作").first.input_value(), "B scoring operation")
            self.assertEqual(page.evaluate("draftState.active.id"), "draft-b")
            self.assertTrue(page.evaluate("draftState.dirty"))
            self.assertEqual(page.evaluate("draftState.selectedRoundId"), "draft-b-r0")
            self.assertTrue(page.get_by_role("button", name="保存草稿").is_enabled())
        finally:
            context.close()

    def test_active_list_rename_preserves_dirty_working_copy(self):
        context, page = self._page()
        try:
            page.get_by_label("本轮用户需求").fill("Dirty prompt survives rename")
            page.get_by_label("操作").first.fill("Dirty operation survives rename")
            page.get_by_label("预期可观察结果").first.fill("Dirty result survives rename")
            self._reveal_draft_list(page)
            self._open_draft_actions(page).get_by_role("button", name="重命名").click()
            page.locator("#draft-rename-draft-a").fill("Renamed while dirty")
            page.get_by_role("button", name="保存名称").click()
            page.wait_for_timeout(100)

            self.assertEqual(page.get_by_label("任务名称").input_value(), "Renamed while dirty")
            self.assertEqual(page.get_by_label("本轮用户需求").input_value(), "Dirty prompt survives rename")
            self.assertEqual(page.get_by_label("操作").first.input_value(), "Dirty operation survives rename")
            self.assertEqual(page.get_by_label("预期可观察结果").first.input_value(), "Dirty result survives rename")
            self.assertEqual(page.evaluate("draftState.active.revision"), 2)
        finally:
            context.close()

    def test_structural_actions_lock_during_save_and_ids_rebase_by_binding(self):
        context, page = self._page()
        try:
            before_rounds = page.locator('.draft-round-item').count()
            before_points = page.locator('.scoring-point-card').count()
            page.get_by_label("任务名称").fill("Save lock")
            page.evaluate("window.__authoringTest.delaySave = true")
            page.get_by_role("button", name="保存草稿").click()
            page.wait_for_timeout(100)
            self.assertTrue(page.get_by_role("button", name="在前插入").first.is_disabled())
            self.assertTrue(page.get_by_role("button", name="复制本轮").first.is_disabled())
            self.assertTrue(page.get_by_role("button", name="+ 添加评分点").is_disabled())
            page.evaluate("insertRound(0); duplicateRound(draftState.active.rounds[0].id); addScoringPoint(draftState.active.rounds[0].id)")
            self.assertEqual(page.locator('.draft-round-item').count(), before_rounds)
            self.assertEqual(page.locator('.scoring-point-card').count(), before_points)
            page.get_by_label("本轮用户需求").fill("Text stays editable during save")
            page.evaluate("window.__authoringTest.releaseSave()")
            page.get_by_text("后续修改尚未保存").wait_for()
            self.assertEqual(page.get_by_label("本轮用户需求").input_value(), "Text stays editable during save")
            self.assertEqual(page.evaluate("draftState.active.rounds[0].id"), "draft-a-r0")
            self.assertEqual(page.evaluate("draftState.active.rounds[0].scoring_points[0].id"), "draft-a-p0")
        finally:
            context.close()

    def test_out_of_order_history_is_scoped_to_active_draft(self):
        context, page = self._page()
        try:
            page.evaluate("() => { window.__authoringTest.delayHistoryId = 'draft-a'; window.__pendingHistory = loadDraftHistory(); }")
            page.evaluate("() => { window.__pendingOpenB = openDraftNow('draft-b'); }")
            page.get_by_label("任务名称").wait_for()
            page.wait_for_timeout(100)
            page.evaluate("window.__authoringTest.releaseHistory()")
            page.wait_for_timeout(100)

            self.assertEqual(page.evaluate("draftState.active.id"), "draft-b")
            self.assertEqual(page.locator('#draft-history').get_by_text("history-draft-a").count(), 0)
            self.assertEqual(page.locator('#draft-history').get_by_text("history-draft-b").count(), 1)
            self.assertFalse(page.evaluate("draftState.historyLoading"))
            self.assertFalse(page.evaluate("draftState.historyError"))
        finally:
            context.close()

    def test_guarded_save_then_duplicate_and_delete_use_current_revision(self):
        context, page = self._page()
        try:
            page.get_by_label("任务名称").fill("Save before lifecycle")
            page.evaluate("window.__staleTarget = draftState.drafts.find(item => item.id === 'draft-a')")
            page.evaluate("() => { void duplicateDraft(window.__staleTarget); }")
            page.get_by_role("dialog", name="未保存的更改").get_by_role("button", name="保存").click()
            page.wait_for_timeout(100)
            duplicate = page.evaluate("window.__authoringTest.lifecycleRequests[0]")
            self.assertEqual(duplicate, {"kind": "duplicate", "id": "draft-a", "revision": 2})

            page.evaluate("draftState.active = window.__authoringTest.drafts.find(item => item.id === 'draft-a'); draftState.dirty = true")
            page.evaluate("() => { requestDeleteDraft(window.__staleTarget, document.body); }")
            page.get_by_role("dialog", name="未保存的更改").get_by_role("button", name="保存").click()
            page.get_by_role("dialog", name="删除草稿？").wait_for()
            page.get_by_role("dialog", name="删除草稿？").get_by_role("button", name="删除草稿").click()
            page.wait_for_timeout(100)
            deleted = page.evaluate("window.__authoringTest.lifecycleRequests[1]")
            self.assertEqual(deleted, {"kind": "delete", "id": "draft-a", "revision": 3})
        finally:
            context.close()

    def test_cancelled_stage_navigation_keeps_active_authoring_state(self):
        context, page = self._page()
        try:
            page.get_by_label("任务名称").fill("Keep authoring view")
            page.locator("#authoring-build-tab").click()
            page.get_by_role("dialog", name="未保存的更改").get_by_role("button", name="取消").click()

            self.assertTrue(page.locator('#authoring-section').is_visible())
            self.assertEqual(page.locator('.nav-btn.active').count(), 1)
            self.assertEqual(page.locator('.nav-btn.active').get_attribute('data-view'), 'authoring')
            self.assertEqual(page.locator('#authoring-task-tab').get_attribute('aria-selected'), 'true')
        finally:
            context.close()

    def test_list_refresh_ignores_stale_earlier_response(self):
        context, page = self._page()
        try:
            page.evaluate("""() => {
                const state = window.__authoringTest;
                state.deferLists = true;
                state.drafts = [{ ...state.drafts[0], title: 'Stale A' }];
                window.__listA = loadDrafts();
                state.drafts = [{ ...state.drafts[0], title: 'Current B' }];
                window.__listB = loadDrafts();
            }""")
            page.wait_for_function("window.__authoringTest.listRequests.length === 2")
            page.evaluate("window.__authoringTest.releaseList(1)")
            page.wait_for_function("draftState.drafts[0].title === 'Current B'")
            page.evaluate("window.__authoringTest.releaseList(0)")
            page.wait_for_timeout(50)

            self.assertEqual(page.locator('.draft-card-open strong').all_text_contents(), ['Current B'])
            self.assertEqual(page.evaluate("draftState.drafts.map(draft => draft.title)"), ['Current B'])
            self.assertEqual(page.evaluate("draftState.listError"), '')

            page.evaluate("""() => {
                window.__listC = loadDrafts();
                window.__listD = loadDrafts();
            }""")
            page.wait_for_function("window.__authoringTest.listRequests.length === 2")
            page.evaluate("window.__authoringTest.releaseList(1)")
            page.wait_for_function("draftState.drafts[0].title === 'Current B'")
            page.evaluate("window.__authoringTest.releaseList(0, true)")
            page.wait_for_timeout(50)
            self.assertEqual(page.evaluate("draftState.listError"), '')
        finally:
            context.close()

    def test_create_refresh_ignores_stale_earlier_response(self):
        context, page = self._page()
        try:
            # Before the deferred-list bookkeeping the test measures: the list header is hidden while a
            # workspace is open.
            page.get_by_role('button', name='返回任务草稿').click()
            page.evaluate("""() => {
                const state = window.__authoringTest;
                state.deferLists = true;
                window.__preCreateList = loadDrafts();
            }""")
            page.wait_for_function("window.__authoringTest.listRequests.length === 1")
            page.locator('.draft-list-header .primary').click()
            page.wait_for_function("window.__authoringTest.listRequests.length === 2")
            page.evaluate("window.__authoringTest.releaseList(1)")
            page.get_by_label("\u4efb\u52a1\u540d\u79f0").wait_for()
            page.wait_for_function("draftState.drafts.some(draft => draft.title === 'Created C')")
            page.evaluate("window.__authoringTest.releaseList(0)")
            page.wait_for_timeout(50)

            self.assertIn('Created C', page.locator('.draft-card-open strong').all_text_contents())
            self.assertIn('draft-created-3', page.evaluate("draftState.drafts.map(draft => draft.id)"))
            self.assertEqual(page.evaluate("draftState.active.title"), 'Created C')
        finally:
            context.close()

    def test_delete_refresh_ignores_stale_earlier_response(self):
        context, page = self._page()
        try:
            # Before the deferred-list bookkeeping the test measures: the cards are hidden while a
            # workspace is open.
            page.get_by_role('button', name='返回任务草稿').click()
            page.evaluate("""() => {
                const state = window.__authoringTest;
                state.deferLists = true;
                window.__preDeleteList = loadDrafts();
            }""")
            page.wait_for_function("window.__authoringTest.listRequests.length === 1")
            self._open_draft_actions(page, 1).locator('.destructive').click()
            page.locator('[role=dialog] .destructive').click()
            page.wait_for_function("window.__authoringTest.listRequests.length === 2")
            page.evaluate("window.__authoringTest.releaseList(1)")
            page.wait_for_function("!draftState.drafts.some(draft => draft.id === 'draft-b')")
            page.evaluate("window.__authoringTest.releaseList(0)")
            page.wait_for_timeout(50)

            self.assertNotIn('Draft B', page.locator('.draft-card-open strong').all_text_contents())
            self.assertNotIn('draft-b', page.evaluate("draftState.drafts.map(draft => draft.id)"))
            self.assertEqual(page.locator('.draft-card-open').filter(has_text='Draft B').count(), 0)
        finally:
            context.close()

    def _assert_matrix_state(self, number, description, page):
        """State-specific DOM/layout assertions against the served authoring app."""
        checks = {
            1: lambda: self.assertTrue(page.locator('#draft-list').is_visible()),
            2: lambda: self.assertTrue(page.locator('#draft-workspace').is_visible()),
            3: lambda: self.assertGreater(page.locator('.draft-round-item').count(), 0),
            4: lambda: self.assertTrue(page.locator('[data-draft-field="prompt"]').first.is_editable()),
            5: lambda: self.assertGreaterEqual(page.locator('.scoring-points').count(), 1),
            6: lambda: self.assertEqual(page.locator('#draft-validation [aria-live]').count(), 0),
            7: lambda: self.assertTrue(page.locator('#draft-history').is_visible()),
            8: lambda: self.assertEqual(page.locator('[role="dialog"]').count(), 0),
            9: lambda: self.assertTrue(page.locator('#draft-list').is_visible()),
            10: lambda: self.assertTrue(page.locator('#draft-workspace').is_visible()),
            11: lambda: self.assertGreaterEqual(page.locator('.draft-round-rail').count(), 1),
            12: lambda: self.assertTrue(page.locator('[data-draft-field="prompt"]').first.is_editable()),
            13: lambda: self.assertGreaterEqual(page.locator('.scoring-point-card').count(), 1),
            14: lambda: self.assertTrue(page.locator('#draft-validation').is_visible()),
            15: lambda: self.assertTrue(page.locator('#draft-history').is_visible()),
            16: lambda: self.assertTrue(page.locator('#authoring-task-tab').is_enabled()),
            17: lambda: self.assertTrue(page.get_by_role('dialog').is_visible()),
            18: lambda: self.assertTrue(page.locator('#draft-list').is_visible()),
            19: lambda: self.assertTrue(page.locator('#draft-workspace').is_visible()),
            20: lambda: self.assertGreaterEqual(page.locator('.draft-round-rail').count(), 1),
            21: lambda: self.assertTrue(page.locator('[data-draft-field="prompt"]').first.is_editable()),
            22: lambda: self.assertGreaterEqual(page.locator('.scoring-points').count(), 1),
            23: lambda: self.assertTrue(page.locator('#draft-validation').is_visible()),
            24: lambda: self.assertTrue(page.locator('#draft-history').is_visible()),
            25: lambda: self.assertTrue(page.locator('.nav-btn[data-view="longhorizon"]').is_enabled()),
            26: lambda: self.assertTrue(page.get_by_role('dialog').is_visible()),
        }
        if number in checks:
            checks[number]()
            return
        if number in {28, 34, 42, 50, 56}:
            self.assertGreater(page.locator('.draft-round-item').count(), 0)
        elif number in {29, 36, 43, 51, 58}:
            self.assertGreaterEqual(page.locator('.scoring-points').count(), 1)
        elif number in {30, 37, 44, 52, 59}:
            self.assertTrue(page.locator('#draft-validation').is_visible())
        elif number in {31, 38, 45, 53, 60}:
            self.assertTrue(page.locator('#draft-history').is_visible())
        elif number in {41, 46, 55, 57}:
            self.assertTrue(page.locator('[data-draft-field="prompt"]').first.is_editable())
        elif number in {47, 61}:
            self.assertTrue(page.locator('#authoring-task-tab').is_enabled())
        elif number in {48, 62}:
            self.assertTrue(page.get_by_role('dialog').is_visible())
        else:
            self.assertTrue(page.locator('#draft-list').is_visible())


    def test_ui_49_list_cardinality_contract(self):
        positive = self._sample_ui49_list_sequence((0, 1, 18))
        self._assert_ui49_list_sequence(positive)
        negative = self._sample_ui49_list_sequence((0, 18, 1))
        with self.assertRaises(AssertionError):
            self._assert_ui49_list_sequence(negative)


    def test_ui_50_through_53_cardinality_contracts(self):
        cases = (
            ("UI-50", self._sample_ui50_round_sequence, self._assert_ui50_round_sequence),
            ("UI-51", self._sample_ui51_point_sequence, self._assert_ui51_point_sequence),
            ("UI-52", self._sample_ui52_issue_sequence, self._assert_ui52_issue_sequence),
            ("UI-53", self._sample_ui53_history_sequence, self._assert_ui53_history_sequence),
        )
        for identifier, sampler, assertion in cases:
            with self.subTest(row=identifier):
                assertion(sampler((0, 1, 18)))
                with self.assertRaises(AssertionError):
                    assertion(sampler((0, 18, 1)))


    def test_ui_state_matrix_is_row_contained_and_generic(self):
        actual = [row["id"] for row in UI_STATE_MATRIX]
        self.assertEqual(tuple(actual), tuple(f"UI-{number:02d}" for number in range(1, 63)), "literal ordered UI-01..UI-62 ledger is required")
        recorded = []
        for row in UI_STATE_MATRIX:
            if row["id"] in {"UI-16", "UI-25"}:
                continue
            self._run_ui_state_matrix_row(row)
            recorded.append(row["id"])
        self.assertEqual(
            tuple(recorded),
            tuple(f"UI-{number:02d}" for number in range(1, 63) if number not in {16, 25}),
            "standalone execution excludes only the two host Long-Horizon history rows",
        )

    def _run_ui_state_matrix_row(self, row):
        kind = row["observable"]["kind"]
        if kind not in {"layout", "responsive", "cardinality", "long"}:
            self._run_ui_contract(row)
            return
        self._validate_special_row(row)
        if kind == "layout":
            self._run_layout_row(row)
        elif kind == "responsive":
            self._run_responsive_row(row)
        elif kind == "cardinality":
            self._run_cardinality_row(row)
        else:
            self._run_long_content_row(row)

    def _validate_special_row(self, row):
        self.assertEqual(row["observable"]["name"], row["expectation"]["observable"])
        self.assertEqual(row["expectation"]["kind"], "after_equals")
        self.assertTrue(row["expectation"]["requires_change"])
        self.assertEqual(row["actions"], [{"kind": "capture"}])
        self.assertNotEqual(row["fixture"], row["negative"]["fixture"])

    def _run_layout_row(self, row):
        def fixture(spec):
            return {"kind": "drafts", "drafts": [
                {"id": f"layout-{index}", "title": f"{spec['title']}#{index}"}
                for index in range(spec["count"])
            ]}
        title = row["expectation"]["value"]["title"] + "#0"
        positive = self._sample_draft_list_layout(row["viewport"], fixture(row["fixture"]), title)
        negative = self._sample_draft_list_layout(row["viewport"], fixture(row["negative"]["fixture"]), title)
        self._assert_draft_list_layout(positive, title)
        with self.assertRaises(AssertionError):
            self._assert_draft_list_layout(negative, title)

    def _run_responsive_row(self, row):
        def sample(spec):
            drafts = [self._draft(f"{spec['surface']}-{index}", f"{spec['surface']} draft {index}") for index in range(spec["count"])]
            context, page = self._page(drafts=drafts, open_first=False)
            try:
                page.set_viewport_size(row["expectation"]["value"]["viewports"][0])
                page.get_by_role("button", name="构建题目").click()
                page.locator("#draft-list h3").wait_for()
                return page.locator("#draft-list .draft-card").count()
            finally:
                context.close()
        expected = row["fixture"]["count"]
        self.assertEqual(sample(row["fixture"]), expected)
        with self.assertRaises(AssertionError):
            self.assertEqual(sample(row["negative"]["fixture"]), expected)

    def _run_cardinality_row(self, row):
        samplers = {
            "list": (self._sample_ui49_list_sequence, self._assert_ui49_list_sequence),
            "rounds": (self._sample_ui50_round_sequence, self._assert_ui50_round_sequence),
            "scoring": (self._sample_ui51_point_sequence, self._assert_ui51_point_sequence),
            "validation": (self._sample_ui52_issue_sequence, self._assert_ui52_issue_sequence),
            "history": (self._sample_ui53_history_sequence, self._assert_ui53_history_sequence),
        }
        sampler, assertion = samplers[row["fixture"]["surface"]]
        assertion(sampler(tuple(row["fixture"]["counts"])))
        with self.assertRaises(AssertionError):
            assertion(sampler(tuple(row["negative"]["fixture"]["counts"])))

    def _run_long_content_row(self, row):
        fixture = row["fixture"]
        negative = row["negative"]["fixture"]
        surface = fixture["surface"]
        if surface == "list-title":
            positive = self._sample_ui54_long_list_title(fixture["value"])
            observed = positive["title"]
        elif surface == "workspace-title":
            positive = self._sample_ui55_workspace_title(fixture["value"])
            observed = positive["title"]
        elif surface == "prompt":
            positive = self._sample_ui56_57_prompt(fixture["value"])
            observed = positive["prompt"]
        elif surface == "point-fields":
            positive = self._sample_ui58_point_fields(fixture["value"])
            observed = positive["operation"]
        elif surface == "issue":
            positive = self._sample_ui59_issue(fixture["value"])
            observed = positive["message"]
        elif surface == "history":
            positive = self._sample_ui60_history(fixture["value"])
            observed = positive["text"].split(" · ")[-1]
        elif surface == "modes":
            positive = self._sample_ui61_mode_labels(int(fixture["value"]))
            observed = str(positive["width"])
        elif surface == "dialog":
            positive = self._sample_ui62_confirmation(fixture["value"])
            observed = positive["consequence"]
        else:
            raise AssertionError("unknown long-content surface")
        self.assertEqual(observed, fixture["value"] if surface != "dialog" else f"将永久删除“{fixture['value']}”及其编辑历史。此操作无法撤销。")
        with self.assertRaises(AssertionError):
            self.assertEqual(observed, negative["value"])

    def _long_draft(self, identifier, title, prompt=None, point_value=None):
        draft = self._draft(identifier, title)
        draft["rounds"][0]["prompt"] = prompt or "完整作者提示词 " * 48
        point = draft["rounds"][0]["scoring_points"][0]
        point["point_id"] = point_value or "评分点-精确标识 " * 12
        point["operation"] = point_value or "作者操作说明 " * 32
        point["expected_result"] = point_value or "作者预期结果 " * 32
        return draft

    def _open_long_draft(self, draft, *, viewport, history=None, issues=None):
        context, page = self._page(
            drafts=[draft], history_items=history, validation_issues=issues, open_first=False,
        )
        page.set_viewport_size(viewport)
        page.get_by_role("button", name="构建题目").click()
        page.get_by_role("button", name=draft["title"], exact=True).click()
        page.get_by_label("任务名称").wait_for()
        return context, page

    def _sample_ui55_workspace_title(self, title):
        context, page = self._open_long_draft(self._long_draft("ui55", title), viewport={"width": 1280, "height": 800})
        try:
            header = page.locator(".draft-workspace-header")
            return {
                "title": page.get_by_label("任务名称").input_value(),
                "save": page.get_by_role("button", name="保存草稿").is_visible(),
                "status": header.locator("p").text_content(),
                "page_fits": page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
            }
        finally:
            context.close()

    def _sample_ui56_57_prompt(self, prompt):
        context, page = self._open_long_draft(self._long_draft("ui56", "长提示词草稿", prompt=prompt), viewport={"width": 1280, "height": 800})
        try:
            preview = page.locator(".draft-round-item p").first
            preview_style = preview.evaluate("""element => {
                const style = getComputedStyle(element);
                return {display: style.display, overflow: style.overflow, text_overflow: style.textOverflow, white_space: style.whiteSpace};
            }""")
            editor = page.get_by_label("本轮用户需求")
            editor.focus()
            return {
                "preview": preview.text_content(),
                "ellipsis": preview_style["text_overflow"],
                "one_line": preview_style["white_space"],
                "prompt": editor.input_value(),
                "scrolls": editor.evaluate("control => control.scrollHeight > control.clientHeight"),
                "focused": page.evaluate("document.activeElement === document.querySelector('[data-draft-field=prompt]')"),
            }
        finally:
            context.close()

    def _sample_ui58_point_fields(self, value):
        context, page = self._open_long_draft(self._long_draft("ui58", "长评分点草稿", point_value=value), viewport={"width": 1280, "height": 800})
        try:
            card = page.locator(".scoring-point-card").first
            operation = card.get_by_label("操作")
            operation.focus()
            return {
                "id": card.get_by_label("评分点 ID").input_value(),
                "operation": operation.input_value(),
                "result": card.get_by_label("预期可观察结果").input_value(),
                "editable": operation.is_editable(),
                "wrapped_or_scrolls": operation.evaluate("control => control.scrollHeight > control.clientHeight || getComputedStyle(control).whiteSpace === 'pre-wrap'"),
                "focused": page.evaluate("document.activeElement === document.querySelector('.scoring-point-card textarea')"),
            }
        finally:
            context.close()

    def _sample_ui59_issue(self, message):
        issue = {"location": "第 1 轮", "message": message, "field": "prompt", "round_position": 1}
        context, page = self._open_long_draft(self._long_draft("ui59", "长问题草稿"), viewport={"width": 1280, "height": 800}, issues=[issue])
        try:
            description = page.locator("#draft-validation .draft-validation-group span").first
            description_style = description.evaluate("element => ({overflow: getComputedStyle(element).overflow, text: element.textContent})")
            page.get_by_role("button", name="定位").click()
            return {
                "message": description_style["text"],
                "unclipped": description_style["overflow"] != "hidden",
                "focused": page.evaluate("document.activeElement.dataset.draftField === 'prompt'"),
            }
        finally:
            context.close()

    def _sample_ui60_history(self, action):
        dialogs = []
        context, page = self._open_long_draft(
            self._long_draft("ui60", "长历史草稿"), viewport={"width": 1280, "height": 800},
            history=[{"action": action, "created_at": "2026-08-12T00:00:00Z"}],
        )
        page.on("dialog", lambda dialog: (dialogs.append(dialog.type), dialog.dismiss()))
        try:
            page.locator("#draft-history summary").click()
            item = page.locator("#draft-history li").first
            sample = item.evaluate("""element => ({
                text: element.textContent,
                overflow_wrap: getComputedStyle(element.parentElement.parentElement).overflowWrap,
                image_count: element.querySelectorAll('img').length,
            })""")
            sample["dialogs"] = dialogs
            return sample
        finally:
            context.close()

    def _sample_ui61_mode_labels(self, width=680):
        context, page = self._page(drafts=[self._draft("ui61", "移动模式草稿")], open_first=False)
        try:
            page.set_viewport_size({"width": width, "height": 800})
            page.get_by_role("button", name="构建题目").click()
            draft_mode = page.get_by_role("tab", name="轮次任务", exact=False)
            history_mode = page.get_by_role("tab", name="Harness 构建与试玩", exact=False)
            history_mode.focus()
            history_mode.press("Enter")
            history_active = "is-active" in (history_mode.get_attribute("class") or "")
            draft_mode.focus()
            draft_mode.press("Enter")
            return {
                "labels": [draft_mode.text_content(), history_mode.text_content()],
                "history_active": history_active,
                "draft_active": "is-active" in (draft_mode.get_attribute("class") or ""),
                "min_heights": [draft_mode.bounding_box()["height"], history_mode.bounding_box()["height"]],
                "page_fits": page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                "width": width,
            }
        finally:
            context.close()

    def _sample_ui62_confirmation(self, title):
        context, page = self._page(drafts=[self._long_draft("ui62", title)], open_first=False)
        try:
            page.set_viewport_size({"width": 680, "height": 800})
            page.get_by_role("button", name="构建题目").click()
            self._open_draft_actions(page).locator(".destructive").click()
            dialog = page.get_by_role("dialog")
            dialog.wait_for()
            return dialog.evaluate("""element => {
                const body = element.querySelector('p');
                const heading = element.querySelector('h3').getBoundingClientRect();
                const actions = element.querySelector('.draft-dialog-actions').getBoundingClientRect();
                const style = getComputedStyle(body);
                return {
                    consequence: body.textContent,
                    body_scrolls: body.scrollHeight > body.clientHeight || element.scrollHeight > element.clientHeight,
                    body_metrics: [body.scrollHeight, body.clientHeight, style.maxHeight, style.overflowY],
                    title_visible: heading.top >= 0 && heading.bottom <= window.innerHeight,
                    actions_visible: actions.top >= 0 && actions.bottom <= window.innerHeight,
                    cancel: [...element.querySelectorAll('button')].map(button => button.textContent),
                    page_fits: document.documentElement.scrollWidth <= window.innerWidth,
                };
            }""")
        finally:
            context.close()

    def _sample_ui54_long_list_title(self, expected_title=_UI54_LONG_TITLE):
        drafts = [self._draft("ui54", expected_title)] + [
            self._draft(f"ui54-support-{index}", f"支撑卡片 {index}") for index in range(17)
        ]
        context, page = self._page(drafts=drafts)
        dialogs = []
        page.on("dialog", lambda dialog: (dialogs.append(dialog.type), dialog.dismiss()))
        try:
            page.set_viewport_size({"width": 1280, "height": 800})
            page.get_by_role("button", name="构建题目").click()
            page.wait_for_timeout(150)
            self._reveal_draft_list(page)
            title = page.locator(".draft-card-open strong").first
            title.wait_for()
            page.wait_for_function("""() => {
                const element = document.querySelector('.draft-card-open strong');
                return Boolean(element) && getComputedStyle(element).textOverflow === 'ellipsis';
            }""")
            computed = title.evaluate("""element => {
                const style = getComputedStyle(element);
                return {text_overflow: style.textOverflow, white_space: style.whiteSpace};
            }""")
            return {
                "title": title.text_content(),
                "accessible_exact": page.get_by_role("button", name=expected_title, exact=True).count() == 1,
                "text_overflow": computed["text_overflow"],
                "white_space": computed["white_space"],
                "executed_markup": bool(dialogs) or page.locator(".draft-card-open img").count() != 0,
            }
        finally:
            context.close()

    def test_ui_54_long_list_title_contract(self):
        sample = self._sample_ui54_long_list_title()
        self.assertEqual(sample["title"], _UI54_LONG_TITLE)
        self.assertTrue(sample["accessible_exact"])
        self.assertEqual(sample["text_overflow"], "ellipsis", sample)
        self.assertEqual(sample["white_space"], "nowrap")
        self.assertFalse(sample["executed_markup"])

    def test_ui_55_long_workspace_title_contract(self):
        sample = self._sample_ui55_workspace_title(_UI54_LONG_TITLE)
        self.assertEqual(sample, {"title": _UI54_LONG_TITLE, "save": True, "status": "尚有 1 项待完善。", "page_fits": True})
        with self.assertRaises(AssertionError):
            self.assertEqual(self._sample_ui55_workspace_title("短标题")["title"], _UI54_LONG_TITLE)

    def test_ui_56_and_ui_57_long_prompt_contracts(self):
        prompt = "\n".join(["完整多行作者需求 <img src=x onerror=alert(1)> " * 8] * 18)
        sample = self._sample_ui56_57_prompt(prompt)
        self.assertEqual(sample["prompt"], prompt)
        self.assertEqual(sample["preview"], prompt)
        self.assertEqual(sample["ellipsis"], "ellipsis")
        self.assertEqual(sample["one_line"], "nowrap")
        self.assertTrue(sample["scrolls"] and sample["focused"])
        with self.assertRaises(AssertionError):
            self.assertEqual(self._sample_ui56_57_prompt("短提示词")["prompt"], prompt)

    def test_ui_58_long_point_fields_contract(self):
        value = "评分点作者值 <img src=x onerror=alert(1)> " * 36
        sample = self._sample_ui58_point_fields(value)
        self.assertEqual([sample["id"], sample["operation"], sample["result"]], [value, value, value])
        self.assertTrue(sample["editable"] and sample["wrapped_or_scrolls"] and sample["focused"])
        with self.assertRaises(AssertionError):
            self.assertEqual(self._sample_ui58_point_fields("短值")["operation"], value)

    def test_open_point_editor_keeps_round_scannable(self):
        # The worst case is what matters: with long author text every open textarea has grown to its
        # cap, which is what the live app looks like once a round is actually written.
        long_value = "作者填写的评分点说明。" * 30
        draft = self._cardinality_draft("scan", points=6)
        for point in draft["rounds"][0]["scoring_points"]:
            point["operation"] = long_value
            point["expected_result"] = long_value
        context, page = self._page(drafts=[], open_first=False)
        try:
            page.set_viewport_size({"width": 1440, "height": 1000})
            self._open_cardinality_draft(page, draft)
            sample = page.locator(".scoring-points").evaluate("""section => {
                const box = section.getBoundingClientRect();
                const top = box.top - 0.5;
                const bottom = box.top + section.clientHeight + 0.5;
                const summaries = [...section.querySelectorAll('.scoring-point-summary')];
                return {
                    total: summaries.length,
                    visible: summaries.filter(row => {
                        const rect = row.getBoundingClientRect();
                        return rect.top >= top && rect.bottom <= bottom;
                    }).length,
                    scroll_top: section.scrollTop,
                    open_heights: [...section.querySelectorAll('.scoring-point-card:not(.is-collapsed) textarea')].map(control => control.clientHeight),
                };
            }""")
            sample["fits_1440"] = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.set_viewport_size({"width": 680, "height": 1000})
            sample["fits_680"] = page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        finally:
            context.close()
        self.assertEqual(sample["total"], 6, sample)
        self.assertEqual(sample["scroll_top"], 0, sample)
        self.assertGreaterEqual(sample["visible"], 4, sample)
        self.assertEqual(len(sample["open_heights"]), 2, sample)
        self.assertTrue(all(height >= 72 for height in sample["open_heights"]), sample)
        self.assertTrue(sample["fits_1440"] and sample["fits_680"], sample)

    def test_ui_59_long_issue_contract(self):
        message = "长问题说明 <img src=x onerror=alert(1)> " * 40
        sample = self._sample_ui59_issue(message)
        self.assertEqual(sample["message"], message)
        self.assertTrue(sample["unclipped"] and sample["focused"])
        with self.assertRaises(AssertionError):
            self.assertEqual(self._sample_ui59_issue("短问题")["message"], message)

    def test_ui_60_long_history_contract(self):
        action = "历史事实 <img src=x onerror=alert(1)> " * 40
        sample = self._sample_ui60_history(action)
        self.assertTrue(sample["text"].endswith(" · " + action))
        self.assertEqual(sample["overflow_wrap"], "anywhere")
        self.assertEqual(sample["image_count"], 0)
        self.assertEqual(sample["dialogs"], [])
        with self.assertRaises(AssertionError):
            self.assertTrue(self._sample_ui60_history("短历史")["text"].endswith(" · " + action))

    def test_ui_61_mobile_mode_labels_contract(self):
        sample = self._sample_ui61_mode_labels()
        self.assertIn("轮次任务", sample["labels"][0])
        self.assertIn("Harness 构建与试玩", sample["labels"][1])
        self.assertTrue(sample["history_active"] and sample["draft_active"] and sample["page_fits"])
        self.assertTrue(all(height >= 44 for height in sample["min_heights"]))

    def test_ui_62_mobile_confirmation_contract(self):
        sample = self._sample_ui62_confirmation(_UI54_LONG_TITLE * 3)
        self.assertEqual(sample["consequence"], f"将永久删除“{_UI54_LONG_TITLE * 3}”及其编辑历史。此操作无法撤销。")
        self.assertTrue(sample["body_scrolls"], sample["body_metrics"])
        self.assertTrue(sample["title_visible"], sample)
        self.assertTrue(sample["actions_visible"], sample)
        self.assertTrue(sample["page_fits"], sample)
        self.assertTrue(sample["body_scrolls"] and sample["title_visible"] and sample["actions_visible"] and sample["page_fits"])
        self.assertEqual(sample["cancel"], ["继续编辑草稿", "删除草稿"])
        with self.assertRaises(AssertionError):
            self.assertEqual(self._sample_ui62_confirmation("短目标")["consequence"], sample["consequence"])

    def _cardinality_draft(self, identifier, rounds=1, points=1):
        draft = self._draft(identifier, f"{identifier} 草稿")
        draft["rounds"] = [
            {
                "id": f"{identifier}-round-{index}",
                "turn_type": "build",
                "prompt": f"第 {index + 1} 轮用户需求",
                "scoring_points": [
                    {
                        "id": f"{identifier}-point-{index}-{point}",
                        "point_id": f"score-{index + 1}-{point + 1}",
                        "category": "new",
                        "operation": f"操作 {point + 1}",
                        "expected_result": f"结果 {point + 1}",
                    }
                    for point in range(points if index == 0 else 1)
                ],
            }
            for index in range(rounds)
        ]
        draft["round_count"] = rounds
        return draft

    def _open_cardinality_draft(self, page, draft, history_items=None):
        page.evaluate(
            "payload => { window.__authoringTest.drafts = [payload.draft]; window.__authoringTest.historyItems = payload.history; }",
            {"draft": draft, "history": history_items},
        )
        page.get_by_role("tab", name="轮次任务", exact=False).click()
        self._reveal_draft_list(page)
        page.get_by_role("button", name=draft["title"], exact=True).wait_for()
        page.get_by_role("button", name=draft["title"], exact=True).click()
        page.get_by_label("任务名称").wait_for()

    def _sample_ui50_round_sequence(self, counts):
        context, page = self._page(drafts=[], open_first=False)
        try:
            samples = []
            for count in counts:
                self._open_cardinality_draft(page, self._cardinality_draft(f"ui50-{count}", rounds=count))
                samples.append(page.locator(".draft-round-rail").evaluate("""rail => {
                    const items = [...rail.querySelectorAll('.draft-round-item')];
                    const tops = items.map(item => item.getBoundingClientRect().top);
                    return {
                        heading: rail.querySelector('h3')?.textContent || null,
                        add: [...rail.querySelectorAll('button')].map(button => button.textContent).filter(text => text === '+ 添加第 1 轮'),
                        rounds: items.map(item => ({
                            label: item.querySelector('.draft-round-select')?.textContent || null,
                            preview: item.querySelector('p')?.textContent || null,
                            current: item.getAttribute('aria-current'),
                        })),
                        ordered: tops.every((top, index) => index === 0 || top > tops[index - 1]),
                        rhythm: tops.slice(1).every((top, index) => top - tops[index] >= 8),
                        scrolls: rail.scrollHeight > rail.clientHeight,
                    };
                }"""))
            return tuple(samples)
        finally:
            context.close()

    def _assert_ui50_round_sequence(self, samples):
        self.assertEqual(len(samples), 3)
        zero, one, many = samples
        self.assertEqual(zero, {"heading": "轮次", "add": ["+ 添加第 1 轮"], "rounds": [], "ordered": True, "rhythm": True, "scrolls": False})
        self.assertEqual(one["add"], [])
        self.assertEqual(one["rounds"], [{"label": "第 1 轮 · 构建 build · 1 评分点 · 当前编辑", "preview": "第 1 轮用户需求", "current": "true"}])
        self.assertTrue(one["ordered"] and one["rhythm"] and not one["scrolls"])
        self.assertEqual([round_["label"] for round_ in many["rounds"]], [f"第 {index + 1} 轮 · 构建 build · 1 评分点{' · 当前编辑' if index == 0 else ''}" for index in range(18)])
        self.assertTrue(many["ordered"] and many["rhythm"] and many["scrolls"])

    def _sample_ui51_point_sequence(self, counts):
        context, page = self._page(drafts=[], open_first=False)
        try:
            samples = []
            for count in counts:
                self._open_cardinality_draft(page, self._cardinality_draft(f"ui51-{count}", points=count))
                samples.append(page.locator(".scoring-points").evaluate("""section => ({
                    heading: section.querySelector('h3')?.textContent || null,
                    add: [...section.querySelectorAll('button')].map(button => button.textContent).filter(text => text === '+ 添加评分点'),
                    points: [...section.querySelectorAll('.scoring-point-card')].map(card => ({
                        id: card.querySelector('[data-draft-field="point_id"]')?.value || null,
                        operation: card.querySelector('[data-draft-field="operation"]')?.value || null,
                        result: card.querySelector('[data-draft-field="expected_result"]')?.value || null,
                    })),
                    scrolls: section.scrollHeight > section.clientHeight,
                })"""))
            return tuple(samples)
        finally:
            context.close()

    def _assert_ui51_point_sequence(self, samples):
        self.assertEqual(len(samples), 3)
        zero, one, many = samples
        self.assertEqual(zero, {"heading": "本轮评分点 (0)", "add": ["+ 添加评分点"], "points": [], "scrolls": False})
        self.assertEqual(one, {"heading": "本轮评分点 (1)", "add": ["+ 添加评分点"], "points": [{"id": "score-1-1", "operation": "操作 1", "result": "结果 1"}], "scrolls": False})
        self.assertEqual([point["id"] for point in many["points"]], [f"score-1-{index + 1}" for index in range(18)])
        self.assertTrue(many["scrolls"])

    def _sample_ui52_issue_sequence(self, counts):
        context, page = self._page(drafts=[], open_first=False)
        try:
            self._open_cardinality_draft(page, self._cardinality_draft("ui52"))
            prompt = page.get_by_label("本轮用户需求")
            samples = []
            for count in counts:
                issues = [
                    {
                        "location": f"第 {index // 3 + 1} 轮",
                        "message": f"问题 {index + 1}",
                        "field": "prompt",
                        "round_position": 1,
                    }
                    for index in range(count)
                ]
                page.evaluate("issues => { window.__authoringTest.validationIssues = issues; }", issues)
                prompt.fill(f"验证阶段 {count}")
                page.wait_for_function("!draftState.validationPending")
                samples.append(page.locator("#draft-validation").evaluate("""panel => {
                    const list = panel.querySelector('.draft-validation-list');
                    return {
                        summary: panel.querySelector('.draft-validation-summary')?.textContent || null,
                        groups: [...list.querySelectorAll(':scope > .draft-validation-group')].map(group => ({
                            location: group.querySelector(':scope > strong')?.textContent || null,
                            messages: [...group.querySelectorAll(':scope > ol > li > span')].map(item => item.textContent),
                        })),
                        locate_count: list.querySelectorAll('button').length,
                        scrolls: list.scrollHeight > list.clientHeight,
                    };
                }"""))
            return tuple(samples)
        finally:
            context.close()

    def _assert_ui52_issue_sequence(self, samples):
        self.assertEqual(len(samples), 3)
        zero, one, many = samples
        self.assertEqual(zero, {"summary": "当前草稿可进入下一阶段。", "groups": [], "locate_count": 0, "scrolls": False})
        self.assertEqual(one, {"summary": "发现 1 个需要修复的问题；保存不会自动改写提示词或评分点。", "groups": [{"location": "第 1 轮", "messages": ["问题 1"]}], "locate_count": 1, "scrolls": False})
        self.assertEqual([group["location"] for group in many["groups"]], [f"第 {index + 1} 轮" for index in range(6)])
        self.assertEqual(many["locate_count"], 18)
        self.assertTrue(many["scrolls"])

    def _sample_ui53_history_sequence(self, counts):
        context, page = self._page(drafts=[], open_first=False)
        try:
            samples = []
            for count in counts:
                history = [
                    {"action": f"更新评分点 score-{index + 1}", "created_at": f"2026-08-12T00:{index:02d}:00Z"}
                    for index in range(count)
                ]
                self._open_cardinality_draft(page, self._cardinality_draft(f"ui53-{count}"), history)
                page.locator("#draft-history summary").click()
                page.wait_for_function(
                    "count => document.querySelectorAll('#draft-history .draft-history-content li').length === count",
                    arg=count,
                )
                samples.append(page.locator("#draft-history").evaluate("""history => {
                    const list = history.querySelector('.draft-history-content ol');
                    return {
                        empty: history.querySelector('.draft-history-content')?.textContent || null,
                        actions: list ? [...list.querySelectorAll('li')].map(item => item.textContent.split(' · ').pop()) : [],
                        restore: history.querySelectorAll('button').length,
                        scrolls: Boolean(list && list.scrollHeight > list.clientHeight),
                    };
                }"""))
            return tuple(samples)
        finally:
            context.close()

    def _assert_ui53_history_sequence(self, samples):
        self.assertEqual(len(samples), 3)
        zero, one, many = samples
        self.assertEqual(zero, {"empty": "还没有编辑记录", "actions": [], "restore": 0, "scrolls": False})
        self.assertEqual(one["actions"], ["更新评分点 score-1"])
        self.assertTrue(one["empty"].endswith("· 更新评分点 score-1"))
        self.assertEqual({key: one[key] for key in ("restore", "scrolls")}, {"restore": 0, "scrolls": False})
        self.assertEqual(many["actions"], [f"更新评分点 score-{index + 1}" for index in range(18)])
        self.assertEqual(many["restore"], 0)
        self.assertTrue(many["scrolls"])

    def _sample_ui49_list_sequence(self, counts):
        context, page = self._page(drafts=[], open_first=False)
        try:
            samples = []
            for count in counts:
                drafts = [self._draft(f"ui49-{index}", f"列表草稿 {index + 1}") for index in range(count)]
                for draft in drafts:
                    draft["validation_status"] = "ready"
                page.evaluate("drafts => { window.__authoringTest.drafts = drafts; }", drafts)
                page.get_by_role("tab", name="轮次任务", exact=False).click()
                page.locator("#draft-list h3").wait_for()
                page.wait_for_function(
                    "count => document.querySelectorAll('#draft-list .draft-card').length === count",
                    arg=count,
                )
                samples.append(self._sample_ui49_list(page))
            return tuple(samples)
        finally:
            context.close()

    @staticmethod
    def _sample_ui49_list(page):
        return page.locator("#draft-list").evaluate("""list => {
            const cards = [...list.querySelectorAll('.draft-card')];
            const tops = cards.map(card => card.getBoundingClientRect().top);
            return {
                heading: list.querySelector('h3')?.textContent || null,
                empty_heading: list.querySelector('.draft-empty-heading')?.textContent || null,
                empty_body: list.querySelector('.draft-empty-body')?.textContent || null,
                create: list.querySelector('.draft-list-header .primary')?.textContent || null,
                cards: cards.map(card => ({
                    title: card.querySelector('.draft-card-open strong')?.textContent || null,
                    status: card.querySelector('.draft-card-status')?.textContent || null,
                    rounds: card.querySelector('.draft-card-round-count')?.textContent || null,
                    saved_at: card.querySelector('.draft-card-saved-at')?.dateTime || null,
                })),
                ordered: tops.every((top, index) => index === 0 || top > tops[index - 1]),
                rhythm: tops.slice(1).every((top, index) => top - tops[index] >= 8),
                scrolls: list.scrollHeight > list.clientHeight,
                page_fits: document.documentElement.scrollWidth <= window.innerWidth,
            };
        }""")

    def _assert_ui49_list_sequence(self, samples):
        self.assertEqual(len(samples), 3)
        zero, one, many = samples
        self.assertEqual(zero, {
            "heading": "任务草稿",
            "empty_heading": "还没有任务草稿",
            "empty_body": "从一个 5–12 轮的游戏改动任务开始。每轮写一条当轮用户需求，再补充人工评分点。",
            "create": "+ 新建任务草稿",
            "cards": [],
            "ordered": True,
            "rhythm": True,
            "scrolls": False,
            "page_fits": True,
        })
        self.assertEqual(one["cards"], [{
            "title": "列表草稿 1",
            "status": "当前草稿可进入下一阶段",
            "rounds": "5 / 12 轮",
            "saved_at": "2026-08-11T00:00:00Z",
        }])
        self.assertEqual(one["heading"], "任务草稿")
        self.assertIsNone(one["empty_heading"])
        self.assertTrue(one["ordered"] and one["rhythm"] and not one["scrolls"] and one["page_fits"])
        self.assertEqual([card["title"] for card in many["cards"]], [f"列表草稿 {index + 1}" for index in range(18)])
        self.assertTrue(many["ordered"] and many["rhythm"] and many["scrolls"] and many["page_fits"])

    def _run_responsive_layout_contract(self, row):
        positive = [self._sample_responsive_layout(row, viewport, row["fixture"]) for viewport in row["viewports"]]
        negative = [self._sample_responsive_layout(row, viewport, row["negative"]) for viewport in row.get("negative_viewports", row["viewports"])]
        self._assert_responsive_layout(row["surface"], positive)
        with self.assertRaises(AssertionError):
            self._assert_responsive_layout(row["surface"], negative)

    def _sample_responsive_layout(self, row, viewport, fixture):
        context, page = self._page(
            drafts=self._fixture_drafts(fixture),
            history_items=fixture.get("history"),
            validation_issues=fixture.get("validation"),
            open_first=False,
        )
        try:
            page.set_viewport_size(viewport)
            page.get_by_role("button", name="构建题目").click()
            page.locator("#draft-list h3").wait_for()
            surface = row["surface"]
            if surface == "modes":
                draft_mode = page.get_by_role("tab", name="轮次任务", exact=False)
                history_mode = page.get_by_role("tab", name="Harness 构建与试玩", exact=False)
                history_mode.focus()
                return {
                    "draft_name": draft_mode.count() == 1,
                    "history_name": history_mode.count() == 1,
                    "history_focused": page.evaluate("document.activeElement === document.getElementById('authoring-build-tab')"),
                    "active_text": page.locator("#authoring-task-tab strong").text_content(),
                    "draft_height": draft_mode.bounding_box()["height"],
                    "history_height": history_mode.bounding_box()["height"],
                    "page_fits": page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"),
                }
            page.locator(".draft-card-open").first.click()
            page.get_by_label("任务名称").wait_for()
            if surface == "header":
                return page.locator(".draft-workspace-header").evaluate("""header => {
                    const boxes = [...header.children].map(child => child.getBoundingClientRect());
                    const lines = boxes
                        .slice()
                        .sort((left, right) => left.top - right.top)
                        .reduce((state, box) => {
                            if (box.top >= state.bottom - 1) {
                                state.count += 1;
                                state.bottom = box.bottom;
                            } else {
                                state.bottom = Math.max(state.bottom, box.bottom);
                            }
                            return state;
                        }, { count: 0, bottom: -Infinity });
                    return {
                        wrapped: lines.count > 1,
                        overlaps: boxes.some((box, index) => boxes.slice(index + 1).some(other => box.left < other.right && box.right > other.left && box.top < other.bottom && box.bottom > other.top)),
                        header_fits: header.getBoundingClientRect().right <= window.innerWidth,
                        page_fits: document.documentElement.scrollWidth <= window.innerWidth,
                    };
                }""")
            if surface == "rail":
                target = page.locator(".draft-round-select").last
                target.focus()
                return self._scroll_focus_sample(page, ".draft-round-rail")
            if surface == "points":
                page.locator(".scoring-point-card input").last.focus()
                return self._scroll_focus_sample(page, ".scoring-points")
            if surface == "issues":
                page.locator("#draft-validation button").last.focus()
                return self._scroll_focus_sample(page, ".draft-validation-list")
            if surface == "history":
                page.locator("#draft-history summary").click()
                page.locator("#draft-history li").last.focus()
                return self._scroll_focus_sample(page, ".draft-history-content ol")
            if surface == "prompt":
                prompt = page.get_by_label("本轮用户需求")
                prompt.focus()
                return prompt.evaluate("""control => ({
                    client_height: control.clientHeight,
                    scroll_height: control.scrollHeight,
                    focused: document.activeElement === control,
                    value: control.value,
                    page_fits: document.documentElement.scrollWidth <= window.innerWidth,
                })""")
            if surface == "dialog":
                # A card was opened above, which collapses the list to the current-task bar.
                page.get_by_role("button", name="返回任务草稿").click()
                self._open_draft_actions(page).locator(".destructive").click()
                return page.get_by_role("dialog").evaluate("""dialog => {
                    const title = dialog.querySelector('h3').getBoundingClientRect();
                    const actions = dialog.querySelector('.draft-dialog-actions').getBoundingClientRect();
                    const body = dialog.querySelector('p');
                    return {
                        body_scrolls: body.scrollHeight > body.clientHeight || dialog.scrollHeight > dialog.clientHeight,
                        title_visible: title.top >= 0 && title.bottom <= window.innerHeight,
                        actions_visible: actions.top >= 0 && actions.bottom <= window.innerHeight,
                        page_fits: document.documentElement.scrollWidth <= window.innerWidth,
                    };
                }""")
            raise AssertionError("unknown literal layout surface")
        finally:
            context.close()

    @staticmethod
    def _scroll_focus_sample(page, selector):
        return page.locator(selector).evaluate("""container => {
            const target = document.activeElement;
            const outer = container.getBoundingClientRect();
            const inner = target.getBoundingClientRect();
            return {
                scrolls: container.scrollHeight > container.clientHeight || container.scrollWidth > container.clientWidth,
                focused_visible: inner.top >= outer.top && inner.bottom <= outer.bottom && inner.left >= outer.left && inner.right <= outer.right,
                page_fits: document.documentElement.scrollWidth <= window.innerWidth,
            };
        }""")

    def _assert_responsive_layout(self, surface, samples):
        if surface == "header":
            self.assertTrue(any(sample["wrapped"] for sample in samples))
            self.assertTrue(all(not sample["overlaps"] and sample["header_fits"] and sample["page_fits"] for sample in samples))
        elif surface in {"rail", "points", "issues", "history"}:
            self.assertTrue(all(sample["scrolls"] and sample["focused_visible"] and sample["page_fits"] for sample in samples))
        elif surface == "prompt":
            sample = samples[0]
            self.assertLessEqual(sample["client_height"], 320)
            self.assertGreater(sample["scroll_height"], sample["client_height"])
            self.assertTrue(sample["focused"] and sample["page_fits"])
            self.assertEqual(sample["value"], "\n".join([_UI_LAYOUT_TEXT] * 18))
        elif surface == "modes":
            sample = samples[0]
            self.assertTrue(sample["draft_name"] and sample["history_name"] and sample["history_focused"])
            self.assertEqual(sample["active_text"], "轮次任务")
            self.assertGreaterEqual(sample["draft_height"], 44)
            self.assertGreaterEqual(sample["history_height"], 44)
            self.assertTrue(sample["page_fits"])
        elif surface == "dialog":
            sample = samples[0]
            self.assertTrue(sample["body_scrolls"] and sample["title_visible"] and sample["actions_visible"] and sample["page_fits"])
        else:
            raise AssertionError("unknown literal layout assertion")

    def _sample_draft_list_layout(self, viewport, fixture, expected_title=None):
        context, page = self._page(drafts=self._fixture_drafts(fixture), open_first=False)
        try:
            page.set_viewport_size(viewport)
            page.get_by_role("button", name="构建题目").click()
            page.locator("#draft-list h3").wait_for()
            page.wait_for_timeout(150)
            title = page.locator(".draft-card-open strong").first
            computed = title.evaluate("""element => {
                const style = getComputedStyle(element);
                const list = document.getElementById('draft-list');
                return {
                    list_client_height: list.clientHeight,
                    list_scroll_height: list.scrollHeight,
                    page_scroll_width: document.documentElement.scrollWidth,
                    viewport_width: window.innerWidth,
                    overflow: style.overflow,
                    text_overflow: style.textOverflow,
                    white_space: style.whiteSpace,
                };
            }""")
            computed["accessible_exact"] = page.get_by_role(
                "button", name=expected_title or _UI40_LONG_TITLE + "#0", exact=True,
            ).count() == 1
            return computed
        finally:
            context.close()

    def _assert_draft_list_layout(self, sample, title):
        self.assertGreater(sample["list_scroll_height"], sample["list_client_height"])
        self.assertEqual(sample["overflow"], "hidden")
        self.assertEqual(sample["text_overflow"], "ellipsis")
        self.assertEqual(sample["white_space"], "nowrap")
        self.assertTrue(sample["accessible_exact"], title)
        self.assertLessEqual(sample["page_scroll_width"], sample["viewport_width"])

    def _validate_ui_contract(self, row):
        allowed_row_keys = {"id", "viewport", "fixture", "actions", "observable", "expectation", "negative"}
        literal_ids = {f"UI-{number:02d}" for number in range(1, 40)}
        if set(row) != allowed_row_keys or row.get("id") not in literal_ids:
            raise ValueError("contract rows require a literal UI identifier")
        if row["viewport"] != {"width": 1280, "height": 800}:
            raise ValueError("contract rows require an explicit supported viewport")
        self._validate_fixture(row["fixture"])
        self._validate_fixture(row["negative"].get("fixture"))
        if set(row["negative"]) != {"fixture"}:
            raise ValueError("negative scenarios may only change controlled fixtures")
        allowed_actions = {
            ("nav_click", "长程 Long-Horizon"),
            ("button_click", "+ 新建任务草稿"),
            ("first_round_click", None),
            ("expand_history", None),
            ("first_delete_click", None),
            ("first_open_click", None),
            ("edit_prompt", None),
            ("history_mode_click", None),
            ("confirm_delete", None),
            ("draft_mode_click", None),
            ("first_locate", None),
            ("history_expand_loaded", None),
            ("edit_partial_prompt", None),
            ("edit_partial_point", None),
            ("load_history_more", None),
        }
        if not row["actions"] or any(
            not isinstance(action, dict)
            or (action.get("kind"), action.get("name")) not in allowed_actions
            or set(action) != ({"kind", "name"} if action["kind"] in {"nav_click", "button_click"} else {"kind"})
            for action in row["actions"]
        ):
            raise ValueError("contract rows require allowlisted visible actions")
        observables = {
            "empty_list": "empty_list", "empty_workspace": "empty_list",
            "blank_round": "blank_round", "blank_editor": "blank_editor",
            "zero_points": "zero_points", "validation_success": "validation_success",
            "empty_history": "empty_history", "incomplete_delete": "incomplete_delete",
            "list_loading": "list_loading", "open_loading": "open_loading",
            "open_no_rail": "open_no_rail", "open_no_editor": "open_no_editor",
            "open_no_points": "open_no_points", "validation_loading": "validation_loading",
            "history_loading": "history_loading", "mode_loading": "mode_loading",
            "delete_loading": "delete_loading", "list_error": "list_error",
            "open_error": "open_error", "open_error_rail": "open_error_rail",
            "open_error_editor": "open_error_editor", "open_error_points": "open_error_points",
            "validation_error": "validation_error", "history_error": "history_error",
            "mode_error": "mode_error", "delete_error": "delete_error",
            "populated_list": "populated_list",
            "populated_rail": "populated_rail", "populated_points": "populated_points",
            "validation_focus": "validation_focus", "history_facts": "history_facts",
            "partial_card": "partial_card", "incomplete_editor": "incomplete_editor",
            "incomplete_rail": "incomplete_rail", "partial_round": "partial_round",
            "partial_point": "partial_point", "many_issues": "many_issues",
            "partial_history": "partial_history", "incomplete_target": "incomplete_target",
        }
        if row["observable"] != {"name": row["observable"].get("name"), "kind": observables.get(row["observable"].get("name"))}:
            raise ValueError("contract rows require one named harness observable")
        expectation = row["expectation"]
        if set(expectation) != {"observable", "kind", "requires_change", "value"}:
            raise ValueError("contract rows require a declarative expectation")
        if expectation["observable"] != row["observable"]["name"] or expectation["kind"] != "after_equals":
            raise ValueError("expectation must bind to the named observable")
        if expectation["requires_change"] is not True or not isinstance(expectation["value"], dict):
            raise ValueError("expectation must require a real state transition")

    @staticmethod
    def _validate_fixture(fixture):
        if not isinstance(fixture, dict) or not {"kind", "drafts"} <= set(fixture) or set(fixture) - {"kind", "drafts", "create", "history", "history_more", "validation", "hold", "opened", "failure"}:
            raise ValueError("fixtures must be controlled drafts data")
        if fixture["kind"] != "drafts" or not isinstance(fixture["drafts"], list):
            raise ValueError("fixtures must be serializable controlled drafts data")
        if any(not isinstance(draft, dict) for draft in fixture["drafts"]):
            raise ValueError("fixtures cannot provide callbacks or witnesses")
        failure = fixture.get("failure")
        if failure is not None and (
            not isinstance(failure, dict)
            or set(failure) != {"request", "after", "status", "body"}
            or failure["request"] not in {"list", "open", "validation", "history", "mode", "delete"}
            or failure["after"] not in {0, 1}
            or failure["status"] != 500
            or failure["body"] != ""
        ):
            raise ValueError("fixtures only permit controlled current-response failures")
        if fixture.get("create") not in {None, "blank", "complete"} or fixture.get("hold") not in {None, "list", "open", "validation", "history", "mode", "delete"} or fixture.get("opened") not in {None, True} or fixture.get("history_more") not in {None, True, False} or not isinstance(fixture.get("history", []), list) or not isinstance(fixture.get("validation", []), list):
            raise ValueError("fixtures only permit controlled API responses")

    def _fixture_drafts(self, fixture):
        drafts = []
        for index, item in enumerate(fixture["drafts"], start=1):
            title = item["title"] if "title" in item else f"受控草稿 {index}"
            draft = self._draft(item.get("id", f"controlled-{index}"), title)
            for field in ("revision", "validation_status", "round_count", "created_at", "updated_at"):
                if field in item:
                    draft[field] = item[field]
            if "rounds" in item:
                draft["rounds"] = copy.deepcopy(item["rounds"])
            drafts.append(draft)
        return drafts

    def _fixture_create(self, fixture):
        if fixture.get("create") is None:
            return None
        created = self._draft("created-draft", "新建任务草稿")
        if fixture["create"] == "blank":
            created["rounds"] = [{
                "id": "created-round", "turn_type": "build", "prompt": "", "scoring_points": [],
            }]
        return created

    @staticmethod
    def _apply_controlled_fixture(page, fixture):
        page.evaluate("fixture => { window.__authoringTest.heldResponse = fixture.hold || null; window.__authoringTest.failure = fixture.failure || null; }", fixture)

    def _perform_ui_actions(self, page, actions, *, held_response=None, open_response=True):
        for action in actions:
            if action["kind"] == "nav_click":
                name = "构建题目" if action["name"] == "长程 Long-Horizon" else action["name"]
                page.get_by_role("button", name=name).click()
                if held_response != "list":
                    page.locator("#draft-list h3").wait_for()
            elif action["kind"] == "button_click":
                page.get_by_role("button", name=action["name"]).click()
                page.get_by_label("任务名称").wait_for()
            elif action["kind"] == "first_round_click":
                page.locator(".draft-round-select").first.click()
            elif action["kind"] == "first_locate":
                locate = page.locator("#draft-validation button").first
                locate.wait_for()
                locate.click()
            elif action["kind"] == "expand_history":
                page.locator("#draft-history summary").click()
            elif action["kind"] == "history_expand_loaded":
                page.locator("#draft-history summary").click()
                page.locator("#draft-history .draft-history-content li").first.wait_for()
            elif action["kind"] == "first_delete_click":
                self._open_draft_actions(page).locator(".destructive").click()
            elif action["kind"] == "first_open_click":
                page.locator(".draft-card-open").first.click()
                page.locator("#draft-workspace").wait_for()
                if held_response != "open" and open_response:
                    page.get_by_label("任务名称").wait_for()
            elif action["kind"] == "edit_prompt":
                page.get_by_label("本轮用户需求").fill("验证当前检查请求")
            elif action["kind"] == "edit_partial_prompt":
                page.get_by_label("本轮用户需求").fill("Complete the unfinished request.")
                page.wait_for_function("!draftState.validationPending")
            elif action["kind"] == "edit_partial_point":
                page.get_by_label("操作").first.fill("Inspect the absence.")
            elif action["kind"] == "history_mode_click":
                page.get_by_role("button", name="长程 Long-Horizon").click()
            elif action["kind"] == "draft_mode_click":
                page.get_by_role("button", name="构建题目").click()
                page.locator("#draft-list h3").wait_for()
            elif action["kind"] == "confirm_delete":
                page.get_by_role("dialog").locator(".destructive").click()
            elif action["kind"] == "load_history_more":
                page.get_by_role("button", name="加载更多").click()
                page.wait_for_function("document.querySelectorAll('#draft-history .draft-history-content li').length > 1")
            else:
                raise AssertionError("unreachable: actions were validated")

    @staticmethod
    def _sample_observable(page, observable):
        draft_list = page.locator("#draft-list")
        def text_or_none(locator):
            return locator.text_content() if locator.count() else None
        workspace_observables = {"populated_rail", "populated_points", "validation_focus", "history_facts", "partial_card", "incomplete_editor", "incomplete_rail", "partial_round", "partial_point", "many_issues", "partial_history"}
        if observable["kind"] in workspace_observables and page.get_by_label("任务名称").count() != 1:
            return {"surface": "not-ready"}
        if observable["kind"] not in {"empty_list", "mode_loading", "mode_error"} and not page.locator("#authoring-section").is_visible():
            return {"surface": "not-ready"}
        if observable["kind"] == "empty_list":
            return {
                "heading": text_or_none(draft_list.locator("h3")),
                "empty_heading": text_or_none(draft_list.locator(".draft-empty-heading")),
                "body": text_or_none(draft_list.locator(".draft-empty-body")),
                "cta": text_or_none(draft_list.get_by_role("button", name="+ 新建任务草稿")),
                "cards": draft_list.locator(".draft-card").count(),
                "workspace_visible": page.locator("#draft-workspace").is_visible(),
            }
        if observable["kind"] == "list_loading":
            return {
                "copy": text_or_none(draft_list),
                "cards": draft_list.locator(".draft-card").count(),
            }
        if observable["kind"] == "list_error":
            return {
                "copy": text_or_none(draft_list.locator(".draft-error")),
                "retry": text_or_none(draft_list.get_by_role("button", name="重新加载任务草稿")),
                "cards": draft_list.locator(".draft-card").count(),
                "open_enabled": draft_list.locator(".draft-card-open").first.is_enabled(),
            }
        if observable["kind"] == "populated_list":
            return {"cards": [
                {
                    "title": card.locator(".draft-card-open").get_attribute("title"),
                    "status": text_or_none(card.locator(".draft-card-status")),
                    "round_count": text_or_none(card.locator(".draft-card-round-count")),
                    "saved_at": card.locator(".draft-card-saved-at").get_attribute("datetime"),
                    "actions": card.locator(".draft-card-actions button").all_text_contents(),
                }
                for card in draft_list.locator(".draft-card").all()
            ]}
        if observable["kind"] == "populated_rail":
            return {"rounds": [[
                item.get_attribute("aria-current") == "true",
                text_or_none(item.locator(".draft-round-select")),
                text_or_none(item.locator("p")),
            ] for item in page.locator(".draft-round-item").all()]}
        if observable["kind"] == "populated_points":
            return {"points": [[
                point.get_by_label("评分点 ID").input_value(),
                point.get_by_label("类别").input_value(),
                point.get_by_label("操作").input_value(),
                point.get_by_label("预期可观察结果").input_value(),
            ] for point in page.locator(".scoring-point-card").all()]}
        if observable["kind"] in {"validation_focus", "many_issues"}:
            return {"issues": page.locator("#draft-validation").evaluate("""panel => [...panel.querySelectorAll('.draft-validation-group')].flatMap(group => {
                const location = group.querySelector(':scope > strong')?.textContent || '';
                return [...group.querySelectorAll(':scope > ol > li > span')].map(item => `${location}：${item.textContent}`);
            })"""), "focus": page.evaluate("() => [document.activeElement.dataset.draftField || null, document.activeElement.dataset.roundPosition || null, document.activeElement.dataset.pointPosition || null]")}
        if observable["kind"] in {"history_facts", "partial_history"}:
            history = page.locator("#draft-history")
            actions = [text.rsplit(" · ", 1)[-1] for text in history.locator("li").all_text_contents()]
            if observable["kind"] == "history_facts":
                return {"actions": actions, "restore": history.get_by_text("恢复").count()}
            return {"actions": actions, "partial": text_or_none(history.locator(".draft-history-content p")), "more": text_or_none(history.get_by_role("button", name="加载更多"))}
        if observable["kind"] == "partial_card":
            incomplete = draft_list.locator(".draft-card-incomplete")
            open_button = incomplete.locator(".draft-card-open")
            return {"opened": page.get_by_label("任务名称").input_value(), "incomplete": [text_or_none(incomplete.locator("strong")), text_or_none(incomplete.locator(".draft-card-incomplete-label")), open_button.count() == 1 and open_button.is_enabled()]}
        if observable["kind"] in {"incomplete_editor", "partial_round"}:
            state = {"type": page.locator('[data-draft-field="turn_type"]').input_value(), "prompt": page.get_by_label("本轮用户需求").input_value()}
            if observable["kind"] == "partial_round":
                return state
            state.update({"save_enabled": page.get_by_role("button", name="保存草稿").is_enabled(), "ready": "当前草稿可进入下一阶段" in (text_or_none(page.locator(".draft-workspace-header p")) or "")})
            return state
        if observable["kind"] == "incomplete_rail":
            return {"rounds": [[item.get_attribute("aria-current"), text_or_none(item.locator(".draft-round-select"))] for item in page.locator(".draft-round-item").all()]}
        if observable["kind"] == "partial_point":
            point = page.locator(".scoring-point-card").first
            return {"point": [point.get_by_label("评分点 ID").input_value(), point.get_by_label("类别").input_value(), point.get_by_label("操作").input_value(), point.get_by_label("预期可观察结果").input_value()]}
        if observable["kind"] == "incomplete_target":
            card = draft_list.locator(".draft-card-incomplete")
            delete = card.locator(".draft-card-actions .destructive")
            return {"copy": text_or_none(draft_list.locator(".draft-error")), "label": text_or_none(card.locator(".draft-card-incomplete-label")), "delete_enabled": delete.count() == 1 and delete.is_enabled()}
        if observable["kind"] in {"open_loading", "open_no_rail", "open_no_editor", "open_no_points"}:
            workspace = page.locator("#draft-workspace")
            state = {
                "copy": text_or_none(workspace),
                "rail": workspace.locator(".draft-round-rail").count(),
                "editor": workspace.locator(".draft-editor").count(),
                "points": workspace.locator(".scoring-point-card").count(),
            }
            if observable["kind"] == "open_no_rail": return {"copy": state["copy"], "rail": state["rail"]}
            if observable["kind"] == "open_no_editor": return {"copy": state["copy"], "editor": state["editor"]}
            if observable["kind"] == "open_no_points": return {"copy": state["copy"], "points": state["points"]}
            return state
        if observable["kind"].startswith("open_error"):
            workspace = page.locator("#draft-workspace")
            state = {
                "copy": text_or_none(workspace.locator(".draft-error")),
                "back": text_or_none(workspace.get_by_role("button", name="返回任务草稿")),
                "rail": workspace.locator(".draft-round-rail").count(),
                "editor": workspace.locator(".draft-editor").count(),
                "points": workspace.locator(".scoring-point-card").count(),
            }
            if observable["kind"] == "open_error_rail": return {key: state[key] for key in ("copy", "back", "rail")}
            if observable["kind"] == "open_error_editor": return {key: state[key] for key in ("copy", "back", "editor")}
            if observable["kind"] == "open_error_points": return {key: state[key] for key in ("copy", "back", "points")}
            return state
        if observable["kind"] == "validation_loading":
            panel = page.locator("#draft-validation")
            return {"copy": text_or_none(panel.locator(".draft-validation-summary")), "issues": panel.locator("li").count(), "editable": page.get_by_label("本轮用户需求").is_editable()}
        if observable["kind"] == "validation_error":
            panel = page.locator("#draft-validation")
            copy = text_or_none(panel.locator(".draft-validation-summary"))
            return {"copy": copy, "retry": text_or_none(panel.get_by_role("button", name="重新检查草稿")), "editable": page.get_by_label("本轮用户需求").is_editable(), "success_claim": "当前草稿可进入下一阶段" in (copy or "")}
        if observable["kind"] == "history_loading":
            history = page.locator("#draft-history")
            return {"copy": text_or_none(history.locator(".draft-history-content")), "editable": page.get_by_label("本轮用户需求").is_editable() if history.count() else False}
        if observable["kind"] == "history_error":
            history = page.locator("#draft-history")
            return {"copy": text_or_none(history.locator(".draft-history-content p")), "retry": text_or_none(history.get_by_role("button", name="重新加载编辑历史")), "editable": page.get_by_label("本轮用户需求").is_editable()}
        if observable["kind"] == "mode_loading":
            return {"copy": text_or_none(page.locator("#exp-list")), "history_active": page.locator('.nav-btn[data-view="longhorizon"].active').count() == 1, "drafts_selectable": page.locator('.nav-btn[data-view="authoring"]').is_enabled()}
        if observable["kind"] == "mode_error":
            experiments = page.locator("#exp-list")
            return {"copy": text_or_none(experiments.locator(".draft-error")), "retry": text_or_none(experiments.get_by_role("button", name="重新加载当前模式")), "drafts_selectable": page.locator('.nav-btn[data-view="authoring"]').is_enabled()}
        if observable["kind"] == "delete_loading":
            dialog = page.get_by_role("dialog")
            return {"copy": text_or_none(dialog.locator("[aria-live]")), "target": text_or_none(dialog.locator("p").first), "enabled_actions": dialog.locator("button:enabled").count()}
        if observable["kind"] == "delete_error":
            dialog = page.get_by_role("dialog")
            retry = dialog.locator(".destructive")
            cancel = dialog.get_by_role("button", name="继续编辑草稿")
            return {
                "copy": text_or_none(dialog.locator("[aria-live]")),
                "target": text_or_none(dialog.locator("p").first),
                "retry_enabled": retry.count() == 1 and retry.is_enabled(),
                "cancel_enabled": cancel.count() == 1 and cancel.is_enabled(),
                "cards": draft_list.locator(".draft-card").count(),
            }
        if observable["kind"] == "blank_round":
            return {
                "rounds": page.locator(".draft-round-item").count(),
                "round_label": text_or_none(page.locator(".draft-round-select").first),
                "prompt": page.get_by_label("本轮用户需求").input_value(),
                "points": page.locator(".scoring-point-card").count(),
            }
        if observable["kind"] == "blank_editor":
            return {
                "type": page.locator('[data-draft-field="turn_type"]').input_value(),
                "prompt": page.get_by_label("本轮用户需求").input_value(),
                "guidance": text_or_none(page.locator(".draft-helper")),
            }
        if observable["kind"] == "zero_points":
            return {
                "points": page.locator(".scoring-point-card").count(),
                "add": text_or_none(page.get_by_role("button", name="+ 添加评分点")),
            }
        if observable["kind"] == "validation_success":
            panel = page.locator("#draft-validation")
            return {"copy": text_or_none(panel.locator(".draft-validation-summary")), "live": panel.get_attribute("aria-live")}
        if observable["kind"] == "empty_history":
            history = page.locator("#draft-history")
            return {"copy": text_or_none(history.locator(".draft-history-content")), "restore": history.get_by_text("恢复").count()}
        if observable["kind"] == "incomplete_delete":
            return {
                "copy": text_or_none(draft_list.locator(".draft-error")),
                "dialog": page.get_by_role("dialog").count(),
                "enabled_destructive": page.locator(".draft-card-actions .destructive:enabled").count(),
            }
        raise AssertionError("unreachable: observable was validated")

    def _assert_sample_contract(self, samples, expectation):
        self.assertNotEqual(samples["before"], samples["after"], "allowlisted action must change the sampled observable")
        self.assertEqual(samples["after"], expectation["value"])

    def _run_ui_contract(self, row):
        self._validate_ui_contract(row)
        samples = []
        for fixture in (row["fixture"], row["negative"]["fixture"]):
            context, page = self._page(
                drafts=self._fixture_drafts(fixture),
                create_draft=self._fixture_create(fixture),
                history_items=fixture.get("history"),
                history_more=fixture.get("history_more", False),
                validation_issues=fixture.get("validation"),
                enter_drafts=fixture.get("opened", False),
            )
            try:
                page.set_viewport_size(row["viewport"])
                self._apply_controlled_fixture(page, fixture)
                standalone_entry = bool(row["actions"] and row["actions"][0]["kind"] == "nav_click")
                before = {"surface": "standalone-auto-entry"} if standalone_entry else self._sample_observable(page, row["observable"])
                self._perform_ui_actions(page, row["actions"], held_response=fixture.get("hold"), open_response=(fixture.get("failure") or {}).get("request") != "open")
                request_id = None
                if (fixture.get("failure") or {}).get("request") == "delete":
                    page.get_by_text("删除失败，未删除任何内容。请重试。").wait_for()
                if fixture.get("hold"):
                    held = fixture["hold"]
                    page.wait_for_function("held => window.__authoringTest.heldRequests.some(request => request.kind === held)", arg=held)
                    request_id = page.evaluate("held => window.__authoringTest.heldRequests.find(request => request.kind === held).id", held)
                elif row["observable"]["kind"] == "mode_loading":
                    page.get_by_text("还没有长程实验产物（probe_longhorizon/artifacts/change_exp_*/report.json）。").wait_for()
                after = self._sample_observable(page, row["observable"])
                samples.append({"before": before, "after": after})
                if request_id:
                    page.evaluate("requestId => window.__authoringTest.releaseHeldResponse(requestId)", request_id)
            finally:
                context.close()
        self._assert_sample_contract(samples[0], row["expectation"])
        with self.assertRaises(AssertionError):
            self._assert_sample_contract(samples[1], row["expectation"])

    def test_ui_contract_guard_rejects_self_certified_evidence(self):
        base = {
            "id": "UI-01",
            "viewport": {"width": 1280, "height": 800},
            "fixture": {"kind": "drafts", "drafts": []},
            "actions": [{"kind": "nav_click", "name": "长程 Long-Horizon"}],
            "observable": {"name": "empty_list", "kind": "empty_list"},
            "expectation": {"observable": "empty_list", "kind": "equals", "value": {"cards": 0}},
            "negative": {"fixture": {"kind": "drafts", "drafts": ["nonempty"]}},
        }
        bad_rows = (
            {**base, "before": {"cards": 0}, "after": {"cards": 0}},
            {**base, "actions": [{"kind": "focus", "selector": "#draft-list"}]},
            {**base, "negative": {"fixture": {"kind": "evaluate", "script": "document.body.textContent = ''"}}},
            {**base, "assertion": lambda *_: True},
            {**base, "id": "UI-" + str(1)},
            {**base, "id": "UI-01", "fixture": {"kind": "drafts", "drafts": [], "callback": lambda: None}},
            {**base, "expectation": {"observable": "other", "kind": "equals", "value": {}}},
            {**base, "actions": [{"kind": "evaluate", "script": "void 0"}]},
        )
        for row in bad_rows:
            with self.subTest(row=row):
                with self.assertRaises(ValueError):
                    self._validate_ui_contract(row)

    def test_ui_01_empty_draft_list_contract(self):
        self._run_ui_contract(UI_STATE_MATRIX[0])

    def test_ui_09_list_loading_contract(self):
        self._run_ui_contract(UI_STATE_MATRIX[8])

    def test_ui_18_list_error_contract(self):
        self._run_ui_contract(UI_STATE_MATRIX[17])

    def test_ui_27_populated_list_contract(self):
        self._run_ui_contract(UI_STATE_MATRIX[26])
