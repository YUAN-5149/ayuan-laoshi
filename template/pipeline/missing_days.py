"""阿遠小幫手：找出「還沒發片」的日子，推播給金主決定要不要後補（金主 2026-12-13 訂）。

判定：MEMORY.md 沒有 `<!-- PUBLISHED:YYYY-MM-DD -->` 標記的日子＝沒發片。
檢查範圍：今天以前 N 天（預設 30，環境變數 AYUAN_MISSING_DAYS 可改），不含今天（今天交給心跳）。
金主決定「不補」的日子寫進 pipeline/missing_skip.txt（一行一個 YYYY-MM-DD，# 後可寫備註），之後就不再提醒。

用法：
  python pipeline\\missing_days.py            # 印出清單、寫 MISSING.md
  python pipeline\\missing_days.py --push     # 同上，且清單有變（多了新的缺漏日）才推播 ntfy＋桌面通知
  python pipeline\\missing_days.py --push --force   # 不管有沒有變都推播
"""
import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIPE = os.path.join(ROOT, "pipeline")
SKIP = os.path.join(PIPE, "missing_skip.txt")
STATE = os.path.join(ROOT, "logs", "missing_days_state.json")
REPORT = os.path.join(ROOT, "MISSING.md")
WEEK = "一二三四五六日"
PROGRAM = {0: "AI 新聞快報", 1: "一般 AI 科普", 2: "AI × 防災", 3: "AI 新聞快報",
           4: "AI 新聞快報", 5: "GitHub 寶藏專案", 6: "阿遠實測（橫式長片）"}


def read_text(path):
    # 心跳 log 混著 UTF-8（python 輸出）和 cp950（PowerShell Add-Content）兩種編碼，要逐行解
    out = []
    for raw in open(path, "rb").read().split(b"\n"):
        for enc in ("utf-8", "cp950"):
            try:
                out.append(raw.decode(enc))
                break
            except UnicodeDecodeError:
                pass
        else:
            out.append(raw.decode("utf-8", "replace"))
    return "\n".join(out).lstrip("﻿")


def skipped():
    out = {}
    if os.path.exists(SKIP):
        for line in read_text(SKIP).splitlines():
            m = re.match(r"\s*(\d{4}-\d{2}-\d{2})\s*(?:#\s*(.*))?", line)
            if m:
                out[m.group(1)] = (m.group(2) or "").strip()
    return out


def reason(day):
    d = day.strftime("%Y%m%d")
    logs = sorted(glob.glob(os.path.join(ROOT, "logs", f"heartbeat-{d}-*.log")))
    has_out = os.path.isdir(os.path.join(ROOT, "output", d))
    if not logs:
        why = "排程沒有執行（那天 6:00 電腦可能關機或睡眠）"
    else:
        txt = "\n".join(read_text(p) for p in logs)
        res = re.findall(r"RESULT=([^\r\n]*)", txt)
        if res:
            why = "心跳結果：" + res[-1].strip()[:80]
        elif "SKIP:" in txt:
            why = "心跳跳過：" + re.findall(r"SKIP:([^\r\n]*)", txt)[-1].strip()[:80]
        else:
            why = "心跳有跑但沒有完成（可能逾時或中途關機）"
    if has_out:
        why += "；output 有半成品資料夾"
    return why


def find_missing(days_back):
    mem = read_text(os.path.join(ROOT, "MEMORY.md")) if os.path.exists(os.path.join(ROOT, "MEMORY.md")) else ""
    published = set(re.findall(r"<!-- PUBLISHED:(\d{4}-\d{2}-\d{2}) -->", mem))
    skip = skipped()
    today = dt.date.today()
    rows = []
    for i in range(days_back, 0, -1):
        day = today - dt.timedelta(days=i)
        key = day.isoformat()
        if key in published or key in skip:
            continue
        rows.append({"date": key, "week": WEEK[day.weekday()], "program": PROGRAM[day.weekday()],
                     "why": reason(day)})
    return rows


def notify(title, body):
    # 桌面通知（Windows 氣球提示）
    try:
        ps = ("Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing;"
              "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
              "$n.Visible=$true;$n.ShowBalloonTip(15000,$env:T,$env:B,'Info');Start-Sleep 12;$n.Dispose()")
        subprocess.Popen(["powershell", "-NoProfile", "-Command", ps],
                         env={**os.environ, "T": title, "B": body[:250]},
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass
    # 手機推播（ntfy.sh，與心跳告警同一個主題）
    topic = os.environ.get("AYUAN_NTFY_TOPIC")
    tf = os.path.join(PIPE, "ntfy_topic.txt")
    if not topic and os.path.exists(tf):
        topic = read_text(tf).strip()
    if not topic:
        print("（沒設 ntfy 主題，只發桌面通知）")
        return
    try:
        req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=f"{title}\n{body}".encode("utf-8"),
                                     headers={"Title": "AYuan Helper", "Tags": "calendar,memo",
                                              "Content-Type": "text/plain; charset=utf-8"})
        urllib.request.urlopen(req, timeout=15).read()
        print("已推播到 ntfy")
    except Exception as e:
        print("ntfy 推播失敗：", e)


def main():
    days_back = int(os.environ.get("AYUAN_MISSING_DAYS", "30"))
    rows = find_missing(days_back)
    lines = [f"- {r['date']}（{r['week']}）{r['program']}：{r['why']}" for r in rows]
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    md = [f"# MISSING.md — 還沒發片的日子（阿遠小幫手，{now} 更新）", "",
          f"> 檢查範圍：過去 {days_back} 天（不含今天）。決定不補的日子寫進 `pipeline/missing_skip.txt` 就不會再提醒。", ""]
    md += lines or ["（沒有缺漏，全部都有發片 🎉）"]
    open(REPORT, "w", encoding="utf-8").write("\n".join(md) + "\n")
    print("\n".join(lines) if lines else "沒有缺漏")

    if "--push" in sys.argv:
        dates = [r["date"] for r in rows]
        old = []
        if os.path.exists(STATE):
            try:
                old = json.load(open(STATE, encoding="utf-8")).get("dates", [])
            except Exception:
                pass
        new = [d for d in dates if d not in old]
        if dates and (new or "--force" in sys.argv):
            title = f"阿遠小幫手：有 {len(dates)} 天還沒發片"
            body = "\n".join(f"{r['date'][5:]}（{r['week']}）{r['program']}" for r in rows[-10:])
            body += "\n要後補哪幾天、或略過哪幾天，跟 Claude 說一聲就好。"
            notify(title, body)
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        json.dump({"dates": dates, "checked": now}, open(STATE, "w", encoding="utf-8"), ensure_ascii=False)


if __name__ == "__main__":
    main()
