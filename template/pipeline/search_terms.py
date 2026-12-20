"""標題用「大家真的會搜的字」（金主 2026-12-20 訂）。

查 YouTube 搜尋框的自動完成（台灣、繁中），看觀眾實際打什麼字，用來定標題開頭的關鍵字。
參考做法：搜尋的詞放標題最前面；查了才知道某些詞搜的人其實要聽歌、看別的東西。

用法：
  python pipeline\\search_terms.py suggest "瓦斯外洩" "瓦斯漏氣"     # 列出觀眾實際搜的詞（含延伸）
  python pipeline\\search_terms.py check "瓦斯外洩怎麼辦？消防員教你禁關推離"  # 檢查標題開頭是不是有人搜
  python pipeline\\search_terms.py old [N]     # 列出上架 14 天以上、觀看最差的 N 支舊片＋各自的搜尋詞（翻新候選）

check：exit 0＝開頭關鍵字有人搜；exit 2＝沒人搜或搜的人要的是別的（歌曲/遊戲…），請照建議換詞。
結果寫到 output\\<日期>\\search_terms.json（給 check 第 2 個參數 output\\<日期> 時）。
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SUFFIXES = ["", " ", "怎麼辦", "是什麼", "教學", "原因", "步驟", "差別", "推薦", "會怎樣"]
# 搜的人其實要別的東西（歌、遊戲、劇）的訊號
OFF_TOPIC = ["歌詞", "歌", "mv", "cover", "live", "演唱", "伴奏", "鋼琴", "吉他", "卡拉ok", "ktv", "抖音",
             "遊戲", "攻略", "手遊", "動畫", "劇", "電影", "ost", "翻唱", "dj", "remix", "舞", "兒歌", "童謠", "唱",
             "音樂", "bgm", "芊芊"]
_cache = {}


def suggest(q):
    if q in _cache:
        return _cache[q]
    url = "https://suggestqueries.google.com/complete/search?" + urllib.parse.urlencode(
        {"client": "firefox", "ds": "yt", "hl": "zh-TW", "gl": "tw", "q": q})
    for i in range(3):
        try:
            raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}),
                                         timeout=10).read()
            res = json.loads(raw.decode("utf-8", "replace"))[1]
            _cache[q] = res
            time.sleep(0.3)
            return res
        except Exception:
            time.sleep(1 + i)
    _cache[q] = []
    return []


def norm(s):
    return re.sub(r"[\s\W_]+", "", s.lower())


def expand(seed):
    """seed 本身＋常見延伸問法，回傳 [(詞, 出現次數)] 依次數排序。"""
    count = {}
    for suf in SUFFIXES:
        for i, s in enumerate(suggest(seed + suf)):
            count[s] = count.get(s, 0) + (10 - min(i, 9))   # 排越前面權重越高
    return sorted(count.items(), key=lambda x: -x[1])


def tokens(s):
    """長度用「詞元」算：一個中文字算 1、一個英文單字算 1（「AI 開」只有 2，不算接得上）。"""
    return len(re.findall(r"[A-Za-z0-9.]+|[\u4e00-\u9fff]", s))


GENERIC = r"什麼是|是什麼|為什麼|如何|怎麼辦|怎麼|原來|你知道|竟然|千萬|別再|一次|看懂|真的|到底|的"


def core_tokens(s):
    """扣掉「什麼是／為什麼／怎麼」這類人人都在搜的通用字，剩下的主題詞元數。"""
    return tokens(re.sub(GENERIC, "", s))


def off_topic(words):
    return [w for w in words if any(k in w.lower() for k in OFF_TOPIC)]


def head_phrase(title):
    """標題開頭的關鍵字：第一個標點/｜/空白前那段，去掉 #Shorts。"""
    t = re.sub(r"#\S+", "", title).strip()
    # 配音用的拆字寫法還原：「A I」→「AI」、「Chat G P T」→「ChatGPT」
    t = re.sub(r"(?<=[A-Za-z]) (?=[A-Za-z]\b)", "", t)
    return re.split(r"[？?！!，,。：:｜|「」【】（）()—-]", t, maxsplit=1)[0].strip()


def cmd_suggest(seeds):
    out = {}
    for seed in seeds:
        rows = expand(seed)
        out[seed] = [w for w, _ in rows[:25]]
        print(f"\n== {seed} ==（觀眾實際搜的詞，越前面越熱門）")
        for w, sc in rows[:25]:
            print(f"  {sc:>3}  {w}")
        bad = off_topic(out[seed])
        if bad:
            print(f"  ⚠️ 其中有人搜的是別的東西：{bad[:5]}")
    return out


def cmd_check(title, outdir=None):
    head = head_phrase(title)
    res = {"title": title, "head": head, "ok": False}
    if len(head) < 2:
        print(f"CHECK WARN：標題開頭「{head}」太短，抓不到關鍵字。請把主關鍵字放最前面。")
        return 2
    # 從整段往短找：最長的、有自動完成接得上的開頭（例「瓦斯外洩第一步是什麼」→「瓦斯外洩」）
    covered, hits = "", []
    for k in range(len(head), 1, -1):
        hits = [x for x in suggest(head[:k]) if norm(x).startswith(norm(head[:k]))]
        if hits:
            covered = head[:k]
            break
    related = [w for w, _ in expand(covered or head[:2])[:15]]
    bad = off_topic(hits)
    res.update(covered=covered, hits=hits, related=related, off_topic=bad)
    need = min(tokens(head), 3)
    good = covered and tokens(covered) >= need and core_tokens(covered) >= min(core_tokens(head), 2)
    if good and len(bad) * 3 < len(hits):
        res["ok"] = True
        print(f"CHECK OK：開頭「{covered}」有人搜（自動完成：{hits[:5]}）")
    elif good:
        print(f"CHECK WARN：「{covered}」有人搜，但搜的人多半在找別的：{bad[:5]}。換個說法或加主題字。")
    else:
        print(f"CHECK WARN：開頭「{head}」在 YouTube 搜尋框沒人這樣打（最多只接得上「{covered or '無'}」）。"
              f"改用觀眾真的會打的詞開頭，例如：{related[:8]}")
    if outdir:
        json.dump(res, open(os.path.join(outdir, "search_terms.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
    return 0 if res["ok"] else 2


def cmd_old(n=15):
    """ANALYTICS.md 的觀看數 × YouTube 標題，挑上架 14 天以上、觀看最低的 N 支。"""
    import datetime as dt
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build
    rows = re.findall(r"^\|\s*(\d+)\s*\|\s*(\d+)%.*?youtu\.be/([\w-]{11})", open(
        os.path.join(ROOT, "ANALYTICS.md"), encoding="utf-8").read(), re.M)
    views = {vid: (int(v), int(r)) for v, r, vid in rows}
    creds = Credentials.from_authorized_user_file(os.path.join(HERE, "token_manage.json"),
                                                  ["https://www.googleapis.com/auth/youtube.force-ssl"])
    if not creds.valid:
        creds.refresh(Request())
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    ids, info = list(views), {}
    for i in range(0, len(ids), 50):
        for it in yt.videos().list(part="snippet", id=",".join(ids[i:i + 50])).execute().get("items", []):
            info[it["id"]] = it["snippet"]
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=14)
    cands = [(views[v][0], views[v][1], v, s["title"]) for v, s in info.items()
             if dt.datetime.fromisoformat(s["publishedAt"].replace("Z", "+00:00")) < cutoff]
    cands.sort()
    report = ["# 舊片翻新候選（觀看最低、上架 14 天以上）", "",
              "> 由 search_terms.py old 產生。改標題/縮圖屬於修改公開內容，**要金主同意才動**。", ""]
    for v, r, vid, title in cands[:n]:
        head = head_phrase(title)
        hit = cmd_check_quiet(head)
        related = [w for w, _ in expand(head)[:6]] if not hit else []
        report += [f"## {title}", f"- https://youtu.be/{vid} ｜觀看 {v}｜留存 {r}%",
                   f"- 開頭「{head}」：{'有人搜' if hit else '沒人搜'}" + (f"；觀眾實際搜：{related}" if related else ""), ""]
        print(f"{v:>5} {r:>3}%  {'OK ' if hit else 'NO '} {title}")
    path = os.path.join(ROOT, "RETITLE.md")
    open(path, "w", encoding="utf-8").write("\n".join(report) + "\n")
    print(f"\n已寫入 {path}")


def cmd_check_quiet(head):
    if len(head) < 2:
        return False
    for k in range(len(head), 1, -1):
        hits = [x for x in suggest(head[:k]) if norm(x).startswith(norm(head[:k]))]
        if hits:
            return (tokens(head[:k]) >= min(tokens(head), 3) and core_tokens(head[:k]) >= min(core_tokens(head), 2)
                    and len(off_topic(hits)) * 3 < len(hits))
    return False


if __name__ == "__main__":
    a = sys.argv[1:]
    if not a or a[0] not in ("suggest", "check", "old"):
        print(__doc__)
        sys.exit(1)
    if a[0] == "suggest":
        cmd_suggest(a[1:])
    elif a[0] == "check":
        sys.exit(cmd_check(a[1], a[2] if len(a) > 2 else None))
    else:
        cmd_old(int(a[1]) if len(a) > 1 else 15)
