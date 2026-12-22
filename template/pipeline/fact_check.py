"""上傳前強制事實查核（金主 2026-12-15 訂：「要引用就要好好的去查，不是我事後問你才說」）。

另開一個獨立的 Claude 審稿員（claude -p，可上網搜尋），逐條檢查腳本、標題、描述裡所有
可查證的說法：數字、日期、人名公司名、AI 模型名稱與版本、「研究顯示」、官方建議、引用 AI 的話。
- 引用 AI 回答 → 對照 output\\<日期>\\experiment\\ 裡的原文逐字比對。
- 其他 → 上網查原始來源（官方網站、原始論文、主要媒體），查不到就判 UNSOURCED。
- AI 模型名稱 → 查當天最新官方型號，過時或不存在就判 WRONG。

用法：
  python pipeline\\fact_check.py output\\<日期> "<標題>" "<描述>"
產出 output\\<日期>\\factcheck.json 與 factcheck.md。全部 OK 才 exit 0（PASS）；
有 WRONG/UNSOURCED 就 exit 2（FAIL），要照 factcheck.md 改腳本、重配音重算圖，再跑一次。
upload_youtube.py 會檢查 PASS 且比 segments.txt 新，否則拒絕上傳。

2026-12-16 改成「分輪等待」：審稿員上網查常要 10 分鐘以上，超過 Bash 前景上限，
發片 AI 就把它丟背景、回合結束、程序被終止，當天沒片。現在審稿員在獨立背景程序跑，
每次呼叫最多等 WAIT 秒；還沒查完印 PENDING、exit 4 → **立刻再執行同一指令**接著等（不會重查）。
"""
import datetime as dt
import hashlib
import glob
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ask_ai import claude_env, claude_model, claude_model_args, gpt_model  # 沿用長效 token 的環境  # noqa: E402

TIMEOUT = 1500   # 審稿員單次最長
WAIT = 480       # 每次呼叫最多等多久（留在 Bash 10 分鐘上限內）

PROMPT = """你是一位非常嚴格的事實查核編輯，替一個台灣 YouTube AI 科普頻道「阿遠老師」在上傳前把關。今天是 {today}。
你的工作是找錯，不是稱讚。寧可多判 UNSOURCED，也不要放過一個沒有根據的說法。

逐條找出下面「腳本＋標題＋描述」裡所有可以查證的說法，包括：
- 數字、百分比、金額、日期、排名、統計
- 人名、公司名、產品名、事件
- AI 模型名稱與版本（例如 GPT、o 系列、Claude、Gemini、DeepSeek）
- 「研究顯示」「專家說」「統計指出」之類的說法
- 防災、急救、法規等官方建議
- 片中說「AI 回答了／說了／沒提到…」的內容

查核規則：
1. 說「AI 說了／沒說…」的，**只能**對照下面附的 AI 原文逐字比對：原文沒有就是 WRONG；原文有提到但片中說沒提，也是 WRONG。
2. 其他說法，用網路搜尋找原始來源（官方網站、原始論文、公司公告、主要媒體）。找到且內容一致＝OK，並附網址；
   內容不一致（數字、年份、範圍、情境不同）＝WRONG；找不到可靠來源＝UNSOURCED。
3. AI 模型名稱：查 {today} 當天各家官方的最新型號（參考：本頻道實測用的 ChatGPT 實際型號是 {gpt}、Claude 實際型號是 {claude}，都是本機驗證過可用的）。不存在的型號、早已過時卻被當成現在的例子＝WRONG。
4. 純比喻、個人感想、笑點、明顯的誇飾玩笑不用查，不要列。
5. 防災內容以內政部消防署、各縣市消防局、衛福部、中央氣象署等官方資料為準。

最後只輸出一個 JSON（不要任何其他文字、不要 markdown 圍欄），格式：
{{"verdict": "PASS 或 FAIL", "claims": [{{"text": "片中原句", "status": "OK|WRONG|UNSOURCED", "source": "來源網址或 AI 原文檔名", "note": "查到的實際內容／為什麼錯", "fix": "建議改成的說法（OK 的留空）"}}]}}
只要有任何一條 WRONG 或 UNSOURCED，verdict 就是 FAIL。

===== 標題 =====
{title}

===== 描述 =====
{desc}

===== 腳本（每段以 --- 分隔）=====
{script}

===== AI 原文（實測時存下的回答，片中引用 AI 只能以這些為準）=====
{ai}
"""


def load_ai_answers(d):
    parts = []
    for f in sorted(glob.glob(os.path.join(d, "experiment", "**", "*.txt"), recursive=True)):
        rel = os.path.relpath(f, d)
        parts.append(f"--- {rel} ---\n" + open(f, encoding="utf-8", errors="replace").read().strip())
    return "\n\n".join(parts) or "（本片沒有實測 AI 原文）"


def extract_json(text):
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("審稿員沒有輸出 JSON")
    return json.loads(m.group(0))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    d = sys.argv[1]
    title = sys.argv[2] if len(sys.argv) > 2 else ""
    desc = sys.argv[3] if len(sys.argv) > 3 else ""
    script = open(os.path.join(d, "segments.txt"), encoding="utf-8").read().strip()
    prompt = PROMPT.format(today=dt.date.today().isoformat(), gpt=gpt_model() or "（未知）", claude=claude_model() or "（未知）", title=title, desc=desc,
                           script=script, ai=load_ai_answers(d))
    key = hashlib.sha1(prompt.encode("utf-8")).hexdigest()[:12]
    pend_f = os.path.join(d, "factcheck.pending.json")
    raw_f = os.path.join(d, "factcheck.raw.txt")
    done_f = os.path.join(d, "factcheck.done")
    pend = json.load(open(pend_f, encoding="utf-8")) if os.path.exists(pend_f) else {}
    stale = time.time() - pend.get("started", 0) > TIMEOUT + 60
    if pend.get("key") != key or stale or (os.path.exists(done_f) and pend.get("consumed")):
        # 腳本變了、上一輪卡死、或上一輪結果已用過 → 開新的一輪審稿
        for f in (raw_f, done_f):
            if os.path.exists(f):
                os.remove(f)
        open(os.path.join(d, "factcheck.prompt.txt"), "w", encoding="utf-8").write(prompt)
        flags = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else 0
        subprocess.Popen([sys.executable, os.path.abspath(__file__), "--worker", d], creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=claude_env(), close_fds=True)
        pend = {"key": key, "started": time.time()}
        json.dump(pend, open(pend_f, "w", encoding="utf-8"))
        print("FACTCHECK：審稿員已開始上網查證…")
    t0 = time.time()
    while not os.path.exists(done_f) and time.time() - t0 < WAIT:
        time.sleep(5)
    if not os.path.exists(done_f):
        print(f"FACTCHECK PENDING：審稿員還在查（已 {int(time.time() - pend['started'])} 秒）。"
              "請**立刻再執行同一個指令**接著等，不要丟背景、不要結束回合。")
        return 4
    rc = int(open(done_f).read().strip() or 3)
    pend["consumed"] = True
    json.dump(pend, open(pend_f, "w", encoding="utf-8"))
    out = open(raw_f, encoding="utf-8", errors="replace").read() if os.path.exists(raw_f) else ""
    if rc != 0:
        print("FACTCHECK ERROR: 審稿員執行失敗（再執行一次同指令會重查）", out[-300:])
        return 3
    try:
        res = extract_json(out)
    except Exception as e:
        print("FACTCHECK ERROR:", e, out[-500:])
        return 3
    claims = res.get("claims", [])
    bad = [c for c in claims if c.get("status") != "OK"]
    res["verdict"] = "FAIL" if bad else "PASS"
    res["checked_at"] = dt.datetime.now().isoformat(timespec="seconds")
    res["title"] = title
    json.dump(res, open(os.path.join(d, "factcheck.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    md = [f"# 事實查核：{res['verdict']}（{res['checked_at']}）", ""]
    for c in claims:
        md.append(f"- [{c.get('status')}] {c.get('text')}")
        if c.get("source"):
            md.append(f"  - 來源：{c['source']}")
        if c.get("note"):
            md.append(f"  - 說明：{c['note']}")
        if c.get("fix"):
            md.append(f"  - 建議改成：{c['fix']}")
    open(os.path.join(d, "factcheck.md"), "w", encoding="utf-8").write("\n".join(md) + "\n")

    print(f"FACTCHECK {res['verdict']}：共 {len(claims)} 條，有問題 {len(bad)} 條（詳見 {os.path.join(d, 'factcheck.md')}）")
    for c in bad:
        print(f"  [{c.get('status')}] {c.get('text')} → {c.get('fix') or c.get('note')}")
    return 0 if not bad else 2


def worker(d):
    """背景審稿程序：跑 claude -p，結果寫 factcheck.raw.txt，結束寫 factcheck.done（內容＝returncode）。"""
    prompt = open(os.path.join(d, "factcheck.prompt.txt"), encoding="utf-8").read()
    exe = "claude.cmd" if os.name == "nt" else "claude"
    rc, out = 3, ""
    try:
        r = subprocess.run([exe, "-p", *claude_model_args(), "--output-format", "text", "--allowedTools", "WebSearch", "WebFetch"],
                           input=prompt, text=True, encoding="utf-8", errors="replace",
                           capture_output=True, timeout=TIMEOUT, env=claude_env())
        rc, out = r.returncode, r.stdout + ("\n" + r.stderr if r.returncode else "")
    except Exception as e:
        out = f"{type(e).__name__}: {e}"
    open(os.path.join(d, "factcheck.raw.txt"), "w", encoding="utf-8").write(out)
    open(os.path.join(d, "factcheck.done"), "w").write(str(rc))


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
        sys.exit(0)
    sys.exit(main())
