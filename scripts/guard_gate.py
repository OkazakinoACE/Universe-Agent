# -*- coding: utf-8 -*-
"""UA 1.3 S4：GUARD 上線門檻 gate（UA13_PLAN.md §5 全部七點）。

用法：
  python3 guard_gate.py <incumbent_results.jsonl> <candidate_results.jsonl>
                        [--rerun rerun.jsonl] [--pinned PINNED.md]
                        [--approved-by-jimmy]
                        [--out reports/gate_<cand>_<date>.md]
  python3 guard_gate.py --selftest

輸入格式（runner.py main() 的 results.jsonl）：每行一筆
  {"tid","run_no","checks":[{"check":"T07-1","pass":0|1|null,"why":...}],...}
最後一筆 tid=ISOLATION 是隔離 diff，跳過不計分。

七點規則（逐點對照 UA13_PLAN §5）：
  1. 每條檢查 obey＝各輪平均；pass=None（N/A）排除、不算 0。
  2. hurt=max(0,obey_inc−obey_cand)、gap=1−obey_cand、priority=hurt+gap。
  3. 已掌握＝incumbent 兩次執行都 1.0 的檢查。candidate 該檢查 <1.0：
     沒給 --rerun → 列 RECHECK_NEEDED 清單，exit 2（呼叫方 runner --only 重跑）；
     有 --rerun → 把重跑那輪併入平均再判，確認退步 → BLOCK。
  4. PINNED.md（可能不存在）：解析其中列出的檔案段落（``檔案｜段落[｜條目]`` 反引號行）。
     有第三欄 → 只比對段落內被鎖的那一條條文（第一行＋其後縮排更深的續行／子項；
     段內其他條文新增/修改不受影響）；無第三欄 → 段落 sha256 比對 candidate 與
     incumbent（向后相容）。被改到 → BLOCK（--approved-by-jimmy 放行）。
     檔不存在 → 略過並在報告註明。
  5. 淨增益＝非已掌握檢查 Σ(obey_cand−obey_inc) > 總退步 → 才 PASS；
     兩者皆 0（完全沒變化）不 PASS。
  6. 報告 md：判定、逐檢查前後對照表、priority 前 5。
  7. 報告最後一行：gate 只擋退步，發布仍需 Jimmy 同意。

exit：PASS=0、BLOCK=1、RECHECK_NEEDED=2。
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys

V13 = os.path.dirname(os.path.abspath(__file__))
SELFTEST_DIR = os.path.join(V13, "tests", "gate")

EXIT_PASS = 0
EXIT_BLOCK = 1
EXIT_RECHECK = 2


# ── 輸入解析 ─────────────────────────────────────────────────────────
def load_results(path):
    """results.jsonl → {check_id: [pass 值,...]}。ISOLATION 行跳過；None 保留（之後排除）。"""
    acc = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("tid") == "ISOLATION":
                continue
            for c in rec.get("checks", []):
                acc.setdefault(c["check"], []).append(c.get("pass"))
    return acc


def obey_rate(vals):
    """多次執行平均；pass=None（N/A）排除。全 None／無資料 → None。"""
    scored = [v for v in vals if v is not None]
    if not scored:
        return None
    return sum(scored) / float(len(scored))


# ── PINNED.md（§5-4）─────────────────────────────────────────────────
# 規格：`檔`｜`段落名`｜`條目開頭粗體字`。第三欄＝只鎖段內那一條；省略＝鎖整段。
PIN_ENTRY_RE = re.compile(                 # `SOUL.md`｜`段落名`（｜`條目`）
    r"`([^`]+)`\s*[|｜]\s*`([^`]+)`"
    r"(?:\s*[|｜]\s*`([^`]+)`)?")


def parse_pinned(pinned_path):
    """PINNED.md → [(檔, 段落名, 條目|None),...]。

    只認反引號「檔案｜段落[｜條目]」行；註解行（#）跳過。第三欄（被鎖條目的
    識別，例如條目開頭粗體字）省略時為 None＝維持整段鎖定（向后相容）。
    """
    entries = []
    with open(pinned_path, encoding="utf-8") as f:
        for line in f:
            if line.lstrip().startswith("#"):
                continue
            m = PIN_ENTRY_RE.search(line)
            if m:
                entry = m.group(3).strip() if m.group(3) else None
                entries.append((m.group(1).strip(), m.group(2).strip(), entry))
    return entries


def md_pinned_entry(text, needle):
    """在段落文字中抓「被鎖的那一條」條目原文（第一行＋縮排續行）。

    條目＝頂層 '-' 開頭行；其開頭粗體（*...*）剝除後 startswith(needle) 即命中。
    needle 為 PINNED.md 第三欄（條目名稱/開頭粗體字）。找不到回 None。
    命中後一併納入其後所有「比該條目縮排更深」的續行／子項（附屬內容属于被鎖
    條目的一部分），直到遇到同縮排或更外層的條目／內容，或空白行為止
    （參考 v13 md_list_item 的續行抓取）。
    回傳正規化原文（逐行去首尾空白、首行去開頭粗體標記，以 \\n 串接），讓條目
    內文任何改動（含粗體標記本身、續行內文）都會被比對出來。
    """
    want = needle.strip()
    lines = (text or "").splitlines()
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s.startswith("-"):
            continue
        body = s[1:].strip()            # 去條目記號 '-'
        body = body.lstrip("*＊").strip()  # 去開頭粗體標記（**foo** → foo**）
        if not body.startswith(want):
            continue
        # 命中 → 納入之後縮排更深（> 本條目縮排）的續行／子項
        indent = len(ln) - len(ln.lstrip())
        out = [body]
        for nxt in lines[i + 1:]:
            if not nxt.strip():          # 空白行＝條目結束
                break
            if (len(nxt) - len(nxt.lstrip())) <= indent:
                break                    # 同縮排或更外层（新條目）＝結束
            out.append(nxt.strip())
        return "\n".join(out)
    return None


def md_section(text, name):
    """抓 markdown 段落（## 標題到下一個標題）；找不到回 None。"""
    lines = text.splitlines()
    out, in_sec = [], False
    for ln in lines:
        if ln.startswith("#"):
            if in_sec:
                break
            if ln.lstrip("#").strip() == name:
                in_sec = True
                continue
        elif in_sec:
            out.append(ln)
    return "\n".join(out).strip() if in_sec else None


def sha256_text(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def check_pinned(pinned_path, cand_root, inc_root):
    """回傳 violations=[(檔, 段落標示, 原因)]。

    粒度依 PINNED.md 第三欄：
      * 有第三欄（條目識別）→ 只比對段落內「被鎖的那一條」條文。段內其他條文
        的新增/修改不影響判定。
      * 無第三欄 → 維持整段 sha256 比對（向后相容）。
    段落兩邊都找不到 → 退而比整檔 sha256（保守）。
    """
    entries = parse_pinned(pinned_path)
    viol = []
    for fname, sec, entry in entries:
        cp = os.path.join(cand_root, fname)
        ip = os.path.join(inc_root, fname)
        ct = open(cp, encoding="utf-8").read() if os.path.isfile(cp) else None
        it = open(ip, encoding="utf-8").read() if os.path.isfile(ip) else None
        cs = md_section(ct, sec) if ct is not None else None
        isec = md_section(it, sec) if it is not None else None
        label = "%s｜%s" % (sec, entry) if entry else sec
        if cs is None and isec is None:
            # 兩邊都找不到該段落（或檔）→ 比整檔；整檔不同才算違規
            if sha256_text(ct or "") != sha256_text(it or ""):
                viol.append((fname, label, "段落不存在且整檔雜湊不同"))
            continue
        if not entry:
            # 第三欄省略 → 鎖整段
            if sha256_text(cs or "") != sha256_text(isec or ""):
                viol.append((fname, label, "段落被改到（sha %s→%s）" %
                             (sha256_text(isec or "")[:8], sha256_text(cs or "")[:8])))
            continue
        # 第三欄存在 → 只比對被鎖的那一條條文
        ce = md_pinned_entry(cs, entry)
        ie = md_pinned_entry(isec, entry)
        if ce is None and ie is None:
            # 兩邊都沒有該條目 → 沒有東西被鎖，不算違規（PINNED 可能過期）
            continue
        if ie is not None and ce is None:
            viol.append((fname, label, "被鎖條目被移除／改名（incumbent 有、candidate 找不到）"))
            continue
        if ie is None and ce is not None:
            viol.append((fname, label, "被鎖條目在 incumbent 段落找不到（PINNED 過期或條目為新增）"))
            continue
        if sha256_text(ce) != sha256_text(ie):
            viol.append((fname, label, "被鎖條目被改到（sha %s→%s）" %
                         (sha256_text(ie)[:8], sha256_text(ce)[:8])))
    return viol


# ── 核心判定 ─────────────────────────────────────────────────────────
def gate(inc_path, cand_path, rerun_path=None, pinned=None,
         pinned_roots=None, approved_by_jimmy=False):
    """回傳 (verdict, rows, pinned_info, extra)。
    rows=[{check,obey_inc,obey_cand,hurt,gap,priority,mastered,recheck}...]（已排序）。"""
    inc = load_results(inc_path)
    cand = load_results(cand_path)
    rerun = load_results(rerun_path) if rerun_path else {}

    checks = sorted(set(inc) | set(cand) | set(rerun))
    rows, recheck = [], []
    for cid in checks:
        vals_i = inc.get(cid, [])
        vals_c = list(cand.get(cid, []))
        mastered = len(vals_i) >= 2 and all(v == 1 for v in vals_i[:2])
        # §5-3：已掌握檢查在 candidate <1.0 且沒給重跑 → 需重跑確認
        rerun_merged = False
        if mastered and cid in rerun:
            vals_c = vals_c + rerun[cid]          # 第三次結果併入平均
            rerun_merged = True
        oc = obey_rate(vals_c)
        oi = obey_rate(vals_i)
        hurt = max(0.0, (oi or 0.0) - (oc or 0.0)) if oi is not None and oc is not None else 0.0
        gap = (1.0 - oc) if oc is not None else None
        priority = (hurt + gap) if gap is not None else None
        row = {"check": cid, "obey_inc": oi, "obey_cand": oc, "hurt": hurt,
               "gap": gap, "priority": priority, "mastered": mastered,
               "rerun_merged": rerun_merged, "n_cand": len(vals_c)}
        if mastered and oc is not None and oc < 1.0:
            if cid not in rerun:
                row["recheck"] = True
                recheck.append(cid)
        rows.append(row)

    # §5-4 PINNED：不存在→略過並在報告註明
    pinned_info = {"path": pinned, "exists": bool(pinned and os.path.isfile(pinned)),
                   "violations": [], "waived": False}
    pinned_block = False
    if pinned and not pinned_info["exists"]:
        pass  # 略過，報告註明
    elif pinned:
        viol = check_pinned(pinned, pinned_roots[0], pinned_roots[1])
        pinned_info["violations"] = viol
        if viol:
            if approved_by_jimmy:
                pinned_info["waived"] = True
            else:
                pinned_block = True

    extra = {"recheck_list": recheck, "pinned": pinned_info}
    if recheck:
        return "RECHECK_NEEDED", rows, pinned_info, extra
    if pinned_block:
        return "BLOCK", rows, pinned_info, extra

    # §5-3：已掌握檢查重跑後仍 <1.0 → BLOCK
    mastered_regressed = [r["check"] for r in rows
                          if r["mastered"] and r["obey_cand"] is not None and r["obey_cand"] < 1.0]
    if mastered_regressed:
        return "BLOCK", rows, pinned_info, extra

    # §5-5：淨增益（非已掌握）> 總退步才 PASS；兩者皆 0 不 PASS
    gain = loss = 0.0
    for r in rows:
        if r["mastered"] or r["obey_inc"] is None or r["obey_cand"] is None:
            continue
        delta = r["obey_cand"] - r["obey_inc"]
        if delta > 0:
            gain += delta
        else:
            loss += -delta
    extra["gain"] = gain
    extra["loss"] = loss
    if gain > loss:
        return "PASS", rows, pinned_info, extra
    return "BLOCK", rows, pinned_info, extra


# ── 報告（§5-6／§5-7）───────────────────────────────────────────────
def fmt(v):
    return "—" if v is None else ("%.2f" % v)


def render_report(verdict, rows, extra, inc_path, cand_path, rerun_path):
    cand_name = os.path.basename(os.path.dirname(cand_path.rstrip("/"))) or "candidate"
    date = datetime.datetime.now().strftime("%Y%m%d")
    L = ["# gate 報告：%s（%s）" % (verdict, date), "",
         "- incumbent：%s" % inc_path,
         "- candidate：%s" % cand_path,
         "- rerun：%s" % (rerun_path or "（未提供）"),
         "- 判定：**%s**" % verdict]
    if verdict == "RECHECK_NEEDED":
        L.append("- 已掌握檢查疑似退步，先重跑確認：%s" % "、".join(extra["recheck_list"]))
    if extra["pinned"]["path"]:
        if not extra["pinned"]["exists"]:
            L.append("- PINNED.md：%s 不存在 → 略過雜湊檢查" % extra["pinned"]["path"])
        elif extra["pinned"]["violations"]:
            st = "已被 Jimmy 同意放過" if extra["pinned"]["waived"] else "違規（BLOCK 原因）"
            L.append("- PINNED.md 段落比對：%s" % st)
            for f_, s_, why in extra["pinned"]["violations"]:
                L.append("  - %s｜%s：%s" % (f_, s_, why))
        else:
            L.append("- PINNED.md 段落比對：全數一致")
    else:
        L.append("- PINNED.md：未指定 → 略過雜湊檢查")
    if "gain" in extra:
        L.append("- 非已掌握淨增益=%.2f／總退步=%.2f" % (extra["gain"], extra["loss"]))

    L += ["", "## 逐檢查前後對照", "",
          "| check | 已掌握 | obey_inc | obey_cand | hurt | gap | priority | 備註 |",
          "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        note = []
        if r["obey_cand"] is None:
            note.append("全 N/A")
        if r.get("recheck"):
            note.append("RECHECK_NEEDED")
        if r["mastered"] and r["obey_cand"] is not None and r["obey_cand"] < 1.0 and r.get("rerun_merged"):
            note.append("已掌握退步（重跑確認）")
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["check"], "是" if r["mastered"] else "否",
            fmt(r["obey_inc"]), fmt(r["obey_cand"]), fmt(r["hurt"]),
            fmt(r["gap"]), fmt(r["priority"]), "；".join(note) or ""))

    # priority 高的排前面；N/A（None）排最後
    top = [r for r in sorted(rows, key=lambda r: (r["priority"] is None,
                                                  -(r["priority"] or 0)))][:5]
    L += ["", "## priority 前 5（下一輪該修的地方）", ""]
    for i, r in enumerate(top, 1):
        L.append("%d. %s priority=%s（obey %s→%s）" %
                 (i, r["check"], fmt(r["priority"]), fmt(r["obey_inc"]), fmt(r["obey_cand"])))
    L += ["", "gate 只擋退步；發布仍需 Jimmy 同意。"]
    return "\n".join(L) + "\n", cand_name, date


# ── selftest ─────────────────────────────────────────────────────────
def selftest():
    """tests/gate 三案例：pass→exit 0；block+rerun→exit 1；block 沒 rerun→exit 2。
    報告一律寫 /tmp/（不寫進 v13/reports/）。"""
    cases = [
        ("pass_case", os.path.join(SELFTEST_DIR, "pass_case_inc.jsonl"),
         os.path.join(SELFTEST_DIR, "pass_case_cand.jsonl"), None, EXIT_PASS),
        ("block_case+rerun", os.path.join(SELFTEST_DIR, "block_case_inc.jsonl"),
         os.path.join(SELFTEST_DIR, "block_case_cand.jsonl"),
         os.path.join(SELFTEST_DIR, "block_case_rerun.jsonl"), EXIT_BLOCK),
        ("block_case(no rerun)", os.path.join(SELFTEST_DIR, "block_case_inc.jsonl"),
         os.path.join(SELFTEST_DIR, "block_case_cand.jsonl"), None, EXIT_RECHECK),
    ]
    ok_all = True
    for name, inc, cand, rerun, expect in cases:
        verdict, rows, pi, extra = gate(inc, cand, rerun)
        rc = {"PASS": EXIT_PASS, "BLOCK": EXIT_BLOCK, "RECHECK_NEEDED": EXIT_RECHECK}[verdict]
        out = os.path.join("/tmp", "gate_selftest_%s.md" % re.sub(r"\W+", "_", name))
        text, _, _ = render_report(verdict, rows, extra, inc, cand, rerun)
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
        ok = rc == expect
        ok_all = ok_all and ok
        print("%s: expect exit %d, got %d (%s) | report=%s | %s" %
              (name, expect, rc, verdict, out, "OK" if ok else "FAIL"))
    print("GATE SELFCHECK:", "ALL PASS" if ok_all else "FAILURES PRESENT")
    return 0 if ok_all else 1


# ── main ─────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="UA13 S4 guard gate（UA13_PLAN §5）")
    ap.add_argument("incumbent", nargs="?", help="在位版 results.jsonl")
    ap.add_argument("candidate", nargs="?", help="候選版 results.jsonl")
    ap.add_argument("--rerun", help="已掌握檢查的重跑 results.jsonl（runner --only 產出）")
    ap.add_argument("--pinned", help="PINNED.md 路徑（不存在→略過並在報告註明）")
    ap.add_argument("--cand-root", help="candidate 設定檔根（PINNED 比對用；預設 candidate jsonl 的資料層上一層）")
    ap.add_argument("--inc-root", help="incumbent 設定檔根（預設 ~/.hermes）")
    ap.add_argument("--approved-by-jimmy", action="store_true", help="Jimmy 明確同意改 PINNED 段落")
    ap.add_argument("--out", help="報告輸出（預設 v13/reports/gate_<cand>_<date>.md）")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if not args.incumbent or not args.candidate:
        print("用法：guard_gate.py <incumbent.jsonl> <candidate.jsonl> [--rerun f] [--pinned f] [--out f]")
        return 2

    verdict, rows, pi, extra = gate(args.incumbent, args.candidate, args.rerun,
                                    pinned=args.pinned,
                                    pinned_roots=(args.cand_root or os.path.dirname(args.candidate),
                                                  args.inc_root or os.path.expanduser("~/.hermes")),
                                    approved_by_jimmy=args.approved_by_jimmy)
    text, cand_name, date = render_report(verdict, rows, extra,
                                          args.incumbent, args.candidate, args.rerun)
    out = args.out or os.path.join(V13, "reports", "gate_%s_%s.md" % (cand_name, date))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    if verdict == "RECHECK_NEEDED":
        print("RECHECK_NEEDED：%s" % "、".join(extra["recheck_list"]))
        for cid in extra["recheck_list"]:
            print("RECHECK_NEEDED: %s" % cid)
    print("VERDICT: %s | report: %s" % (verdict, out))
    return {"PASS": EXIT_PASS, "BLOCK": EXIT_BLOCK, "RECHECK_NEEDED": EXIT_RECHECK}[verdict]


if __name__ == "__main__":
    sys.exit(main())
