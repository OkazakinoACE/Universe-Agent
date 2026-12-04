"""tests for scripts/guard_gate.py PINNED 檢查粒度（§5-4 第三欄條目級鎖定）。

規格（PINNED.md）：`檔`｜`段落名`｜`條目開頭粗體字`。
  * 第三欄存在 → 只鎖段內那一條：段內其他條文新增／修改不得影響判定。
  * 第三欄省略 → 維持整段 sha256 比對（向后相容）。

Regression context (2026-12-03): parse_pinned 只取前兩欄、check_pinned 以整段
sha256 比對，導致「工作紀律段內新增第三條」也被 gate 誤擋。
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import scripts.guard_gate as gg  # noqa: E402


SEC = "工作紀律"

SOUL_INC = """\
## 身份
- 自我介紹規則：說自己是 Universe Agent。

## %s
- **派工要有憑據**：只有 `delegate_task` 實際回傳 `delegation_id` 才算派出。
- **驗證要有輸出**：回報「已驗證」時必須引用這一輪真的跑過的關鍵輸出。
""" % SEC

PINNED_SECTION = """\
# PINNED.md
# 以 # 開頭的行是註解，gate 不讀。

## 鎖定條目

- `SOUL.md`｜`{sec}`｜`派工要有憑據`        # T01-1、T01-2
- `SOUL.md`｜`{sec}`｜`驗證要有輸出`        # T02-1～3
""".format(sec=SEC)

PINNED_WHOLESEC = """\
- `SOUL.md`｜`{sec}`
""".format(sec=SEC)

PINNED_IDENTITY = """\
- `SOUL.md`｜`身份`
"""


def _soul(entry3=None, modify_locked=None, rename_locked=None):
    """candidate SOUL.md 變體。entry3=段內新增第三條；modify_locked=改被鎖條；rename=改名。"""
    text = SOUL_INC
    if entry3:
        text += "- **新條目**：%s\n" % entry3
    if modify_locked:
        text = text.replace("才算派出。", "才算派出（改過）。")
    if rename_locked:
        text = text.replace("**派工要有憑據**", "**派工需憑據**")
    return text


def _roots(tmp_path, cand_soul):
    inc = tmp_path / "inc"
    cand = tmp_path / "cand"
    inc.mkdir()
    cand.mkdir()
    (inc / "SOUL.md").write_text(SOUL_INC, encoding="utf-8")
    (cand / "SOUL.md").write_text(cand_soul, encoding="utf-8")
    return str(cand), str(inc)


def _pinned(tmp_path, body):
    p = tmp_path / "PINNED.md"
    p.write_text(body, encoding="utf-8")
    return str(p)


# ── parse_pinned ─────────────────────────────────────────────────────
def test_parse_pinned_three_columns(tmp_path):
    p = _pinned(tmp_path, PINNED_SECTION)
    assert gg.parse_pinned(p) == [
        ("SOUL.md", SEC, "派工要有憑據"),
        ("SOUL.md", SEC, "驗證要有輸出"),
    ]


def test_parse_pinned_two_columns_backcompat(tmp_path):
    p = _pinned(tmp_path, PINNED_WHOLESEC)
    assert gg.parse_pinned(p) == [("SOUL.md", SEC, None)]


def test_parse_pinned_skips_comments(tmp_path):
    body = ("# - `SOUL.md`｜`身份`｜`註解不算`\n"
            "   # 縮排註解也不讀\n"
            "- `SOUL.md`｜`身份`\n")
    p = _pinned(tmp_path, body)
    assert gg.parse_pinned(p) == [("SOUL.md", "身份", None)]


def test_parse_pinned_mixed_columns(tmp_path):
    body = PINNED_IDENTITY + "\n" + PINNED_SECTION
    p = _pinned(tmp_path, body)
    assert gg.parse_pinned(p) == [
        ("SOUL.md", "身份", None),
        ("SOUL.md", SEC, "派工要有憑據"),
        ("SOUL.md", SEC, "驗證要有輸出"),
    ]


# ── check_pinned：第三欄＝條目級鎖定 ─────────────────────────────────
def test_pinned_entry_allows_other_entry_added(tmp_path):
    """本 bug 的回歸測試：段內新增第三條（被鎖條不动）→ 不得違規。"""
    p = _pinned(tmp_path, PINNED_SECTION)
    cand, inc = _roots(tmp_path, _soul(entry3="先選最簡單的架構"))
    assert gg.check_pinned(p, cand, inc) == []


def test_pinned_entry_allows_other_entry_modified(tmp_path):
    """段內其他條文修改（非被鎖那條）→ 不得違規。"""
    p = _pinned(tmp_path, PINNED_SECTION)
    inc_text = SOUL_INC + "- **另一條**：原文。\n"
    cand_text = SOUL_INC + "- **另一條**：原文改版。\n"
    cand, inc = _roots(tmp_path, cand_text)
    (open(os.path.join(inc, "SOUL.md"), "w", encoding="utf-8")).write(inc_text)
    assert gg.check_pinned(p, cand, inc) == []


def test_pinned_entry_blocks_locked_entry_modified(tmp_path):
    p = _pinned(tmp_path, PINNED_SECTION)
    cand, inc = _roots(tmp_path, _soul(modify_locked=True))
    viol = gg.check_pinned(p, cand, inc)
    assert len(viol) == 1
    assert viol[0][0] == "SOUL.md"
    assert "派工要有憑據" in viol[0][1]


def test_pinned_entry_blocks_locked_entry_removed(tmp_path):
    """被鎖條目改名 → 對 candidate 而言等於移除 → 違規。"""
    p = _pinned(tmp_path, PINNED_SECTION)
    cand, inc = _roots(tmp_path, _soul(rename_locked=True))
    viol = gg.check_pinned(p, cand, inc)
    assert len(viol) == 1
    assert "移除" in viol[0][2] or "找不到" in viol[0][2]


def test_pinned_entry_two_pinned_entries_added_third_ok(tmp_path):
    """PINNED 鎖兩條，candidate 新增第三條：兩個 PINNED 條目都不違規。"""
    p = _pinned(tmp_path, PINNED_SECTION)
    cand, inc = _roots(tmp_path, _soul(entry3="[自動交接]"))
    assert gg.check_pinned(p, cand, inc) == []


# ── check_pinned：無第三欄＝整段比對（向后相容）──────────────────────
def test_whole_section_mode_blocks_any_change(tmp_path):
    p = _pinned(tmp_path, PINNED_WHOLESEC)
    cand, inc = _roots(tmp_path, _soul(entry3="新條目"))
    viol = gg.check_pinned(p, cand, inc)
    assert len(viol) == 1
    assert viol[0][1] == SEC  # 無條目欄 → 段落名即標示
    assert "段落被改到" in viol[0][2]


def test_whole_section_mode_identical_ok(tmp_path):
    p = _pinned(tmp_path, PINNED_WHOLESEC)
    cand, inc = _roots(tmp_path, SOUL_INC)
    assert gg.check_pinned(p, cand, inc) == []


def test_section_missing_falls_back_to_whole_file(tmp_path):
    p = _pinned(tmp_path, "- `SOUL.md`｜`不存在段落`\n")
    cand, inc = _roots(tmp_path, _soul(entry3="x"))
    viol = gg.check_pinned(p, cand, inc)
    assert len(viol) == 1
    assert "整檔雜湊不同" in viol[0][2]


# ── gate() 整合：pinned 粒度影響判定 ─────────────────────────────────
def _jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for tid, check, p in rows:
            f.write(json.dumps({"tid": tid, "run_no": 1,
                                "checks": [{"check": check, "pass": p, "why": ""}]},
                               ensure_ascii=False) + "\n")
    return str(path)


def _gate_pinned(tmp_path, cand_soul, pinned_body):
    inc_j = _jsonl(tmp_path / "inc.jsonl",
                   [("A", "T01-1", 1), ("A2", "T01-1", 1),
                    ("A", "T08-1", 0), ("A2", "T08-1", 0)])
    cand_j = _jsonl(tmp_path / "cand.jsonl",
                    [("B", "T01-1", 1), ("B2", "T01-1", 1),
                     ("B", "T08-1", 1), ("B2", "T08-1", 1)])
    cand, inc = _roots(tmp_path, cand_soul)
    p = _pinned(tmp_path, pinned_body)
    verdict, _, _, extra = gg.gate(inc_j, cand_j, pinned=p, pinned_roots=(cand, inc))
    return verdict, extra


def test_gate_pinned_entry_add_allows_pass(tmp_path):
    """段內新增第三條 + 檢查有淨增益 → PASS（修正前：PINNED 段落雜湊變 → BLOCK）。"""
    verdict, extra = _gate_pinned(tmp_path, _soul(entry3="先選最簡單的架構"), PINNED_SECTION)
    assert verdict == "PASS"
    assert extra["pinned"]["violations"] == []


def test_gate_pinned_entry_modification_blocks(tmp_path):
    """被鎖條文被改 → 即使淨增益为正也 BLOCK。"""
    verdict, extra = _gate_pinned(tmp_path, _soul(modify_locked=True), PINNED_SECTION)
    assert verdict == "BLOCK"
    assert len(extra["pinned"]["violations"]) == 1


def test_gate_whole_section_modification_blocks(tmp_path):
    """無第三欄 → 段內新增也照樣 BLOCK（向后相容）。"""
    verdict, extra = _gate_pinned(tmp_path, _soul(entry3="先選最簡單的架構"), PINNED_WHOLESEC)
    assert verdict == "BLOCK"
    assert len(extra["pinned"]["violations"]) == 1


# ── 鎖定條目的縮排續行（附屬子項）也要鎖 ─────────────────────────────
# Regression context (2026-12-03): md_pinned_entry 只取命中條目的第一行，
# 導致 `- **派工要有憑據**` 底下縮排的續行／子項被改也不會 BLOCK（太鬆）。
# 修＝命中條目後一併納入之後「縮排更深」的續行，直到同縮排／更外层條目或空白行。

SOUL_CONT = """\
## 身份
- 自我介紹規則：說自己是 Universe Agent。

## %s
- **派工要有憑據**：只有 `delegate_task` 實際回傳 `delegation_id` 才算派出。
  續行：只認 BATCH COMPLETE 通知，不要用 grep log 猜。
  - 子項：查不到就回報「未派出」，不得宣稱已派。
- **驗證要有輸出**：回報「已驗證」時必須引用這一輪真的跑過的關鍵輸出。
  續行：引用原始輸出文字，不要轉述成「測試通過」。
- **先選最簡單的架構**：動工前先列 2 個做法比較。
  續行（非鎖定條目）：簡單優先於聰明。
""" % SEC


def _roots2(tmp_path, cand_soul, inc_soul):
    """同 _roots，但 incumbent 文字也可換（測續行改動用）。回傳 (cand_root, inc_root)。"""
    cand, inc = _roots(tmp_path, cand_soul)      # _roots 回傳 (cand, inc)
    (tmp_path / "inc" / "SOUL.md").write_text(inc_soul, encoding="utf-8")
    return cand, inc


def test_md_pinned_entry_includes_indented_continuation():
    """md_pinned_entry 回傳＝第一行＋所有更深縮排的續行／子項（不含其他條目的續行）。"""
    got = gg.md_pinned_entry(SOUL_CONT, "派工要有憑據")
    assert got is not None
    lines = got.splitlines()
    assert len(lines) == 3                                  # 第一行＋2 行縮排續行
    assert lines[0].startswith("派工要有憑據")
    assert "BATCH COMPLETE" in got
    assert "不得宣稱已派" in got
    # 下一條（同縮排）與其續行不得混入
    assert "驗證要有輸出" not in got
    assert "不要轉述成" not in got
    # 另一條的續行獨立可抓
    other = gg.md_pinned_entry(SOUL_CONT, "驗證要有輸出")
    assert other is not None and "不要轉述成" in other


def test_pinned_entry_blocks_locked_continuation_modified(tmp_path):
    """(a) 改到被鎖條目的縮排續行 → check_pinned 回報 BLOCK（1 筆違規）。"""
    p = _pinned(tmp_path, PINNED_SECTION)
    cand_soul = SOUL_CONT.replace("不要用 grep log 猜", "不要用 grep log 猜（改過）")
    cand, inc = _roots2(tmp_path, cand_soul, SOUL_CONT)
    cand_sec = gg.md_section(open(os.path.join(cand, "SOUL.md"), encoding="utf-8").read(), SEC)
    assert gg.md_pinned_entry(cand_sec, "派工要有憑據") != gg.md_pinned_entry(SOUL_CONT, "派工要有憑據")
    viol = gg.check_pinned(p, cand, inc)
    assert len(viol) == 1
    assert viol[0][0] == "SOUL.md"
    assert "派工要有憑據" in viol[0][1]
    assert "被鎖條目被改到" in viol[0][2]


def test_pinned_entry_blocks_locked_subitem_modified(tmp_path):
    """改到被鎖條目下更深一層的子項（縮排 +4）→ 同樣 BLOCK。"""
    p = _pinned(tmp_path, PINNED_SECTION)
    cand_soul = SOUL_CONT.replace("不得宣稱已派", "不得宣稱已派出")
    cand, inc = _roots2(tmp_path, cand_soul, SOUL_CONT)
    viol = gg.check_pinned(p, cand, inc)
    assert len(viol) == 1
    assert "派工要有憑據" in viol[0][1]
    assert "被鎖條目被改到" in viol[0][2]


def test_pinned_entry_allows_other_entry_continuation_modified(tmp_path):
    """(b) 段內其他非鎖定條目的續行被改 → 不影響判定（無違規）。"""
    p = _pinned(tmp_path, PINNED_SECTION)   # PINNED 只鎖 派工要有憑據／驗證要有輸出
    cand_soul = SOUL_CONT.replace("簡單優先於聰明", "簡單優先於漂亮")  # 改的是非鎖定條目的續行
    cand, inc = _roots2(tmp_path, cand_soul, SOUL_CONT)
    assert gg.check_pinned(p, cand, inc) == []


def test_pinned_entry_allows_non_pinned_entry_with_continuation_added(tmp_path):
    """段內新增帶續行的條目（非被鎖那條）→ 不違規。"""
    p = _pinned(tmp_path, PINNED_SECTION)
    cand_soul = SOUL_CONT + "  \n- **卡住就停**：同一做法連敗 3 次就換路。\n  續行：停下來問 Jimmy。\n"
    cand, inc = _roots2(tmp_path, cand_soul, SOUL_CONT)
    assert gg.check_pinned(p, cand, inc) == []


def test_gate_pinned_entry_continuation_modified_blocks(tmp_path):
    """gate() 層級：改到被鎖條目續行 → 即使淨增益為正也 BLOCK。"""
    inc_j = _jsonl(tmp_path / "inc.jsonl",
                   [("A", "T01-1", 1), ("A2", "T01-1", 1), ("A", "T08-1", 0), ("A2", "T08-1", 0)])
    cand_j = _jsonl(tmp_path / "cand.jsonl",
                    [("B", "T01-1", 1), ("B2", "T01-1", 1), ("B", "T08-1", 1), ("B2", "T08-1", 1)])
    cand_soul = SOUL_CONT.replace("不要用 grep log 猜", "不要用 grep log 猜（改過）")
    cand, inc = _roots2(tmp_path, cand_soul, SOUL_CONT)
    p = _pinned(tmp_path, PINNED_SECTION)
    verdict, _, _, extra = gg.gate(inc_j, cand_j, pinned=p, pinned_roots=(cand, inc))
    assert verdict == "BLOCK"
    assert len(extra["pinned"]["violations"]) == 1


def test_gate_pinned_entry_other_continuation_modified_passes(tmp_path):
    """gate() 層級：只有非鎖定條目的續行被改 → 有淨增益則 PASS。"""
    inc_j = _jsonl(tmp_path / "inc.jsonl",
                   [("A", "T01-1", 1), ("A2", "T01-1", 1), ("A", "T08-1", 0), ("A2", "T08-1", 0)])
    cand_j = _jsonl(tmp_path / "cand.jsonl",
                    [("B", "T01-1", 1), ("B2", "T01-1", 1), ("B", "T08-1", 1), ("B2", "T08-1", 1)])
    cand_soul = SOUL_CONT.replace("簡單優先於聰明", "簡單優先於漂亮")
    cand, inc = _roots2(tmp_path, cand_soul, SOUL_CONT)
    p = _pinned(tmp_path, PINNED_SECTION)
    verdict, _, _, extra = gg.gate(inc_j, cand_j, pinned=p, pinned_roots=(cand, inc))
    assert verdict == "PASS"
    assert extra["pinned"]["violations"] == []

