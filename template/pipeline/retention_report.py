"""每日留存報表：觀眾在哪一秒、哪一段走掉（金主 2026-12-22 訂）。

對近 N 天（預設 30）上架的每支片，拉 YouTube Analytics 的留存曲線（elapsedVideoTimeRatio × audienceWatchRatio），算出：
- 觀看、平均觀看比例、跟同長度影片比的相對留存（relativeRetentionPerformance，0.5＝中位數）
- 3 秒、10%、50%、結尾還留多少（以開頭為 100%）
- 掉最多人的是第幾段字卡、那段念了什麼（用 output\\<日期>\\slides\\timing.txt 對回 segments.txt）
最後比較「開頭留得住」與「開頭留不住」的片各自的第一段，寫到 RETENTION.md，給寫腳本時參考。

注意：Analytics 數據約晚 2~3 天才齊，上架不到 3 天的片不列入比較。觀看 < 30 的片樣本太小，只列不比較。

用法：python pipeline\\retention_report.py [天數]
"""
import datetime as dt
import os
import re
import sys

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from fetch_analytics import get_credentials  # noqa: E402

TW = dt.timezone(dt.timedelta(hours=8))
MIN_VIEWS = 30


def data_api():
    c = Credentials.from_authorized_user_file(os.path.join(HERE, "token_manage.json"),
                                              ["https://www.googleapis.com/auth/youtube.force-ssl"])
    if not c.valid:
        c.refresh(Request())
    return build("youtube", "v3", credentials=c, cache_discovery=False)


def iso_dur(s):
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s)
    h, mi, se = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + se


def recent_videos(yt, days):
    up = yt.channels().list(part="contentDetails", mine=True).execute()["items"][0][
        "contentDetails"]["relatedPlaylists"]["uploads"]
    cutoff = dt.datetime.now(TW) - dt.timedelta(days=days)
    ids, tok = [], None
    while True:
        r = yt.playlistItems().list(part="contentDetails", playlistId=up, maxResults=50, pageToken=tok).execute()
        for it in r["items"]:
            pub = dt.datetime.fromisoformat(it["contentDetails"]["videoPublishedAt"].replace("Z", "+00:00"))
            if pub >= cutoff:
                ids.append(it["contentDetails"]["videoId"])
        tok = r.get("nextPageToken")
        if not tok or pub < cutoff:   # 上傳清單由新到舊，這頁最後一支已超過範圍就停
            break
    vids = []
    for i in range(0, len(ids), 50):
        for it in yt.videos().list(part="snippet,contentDetails", id=",".join(ids[i:i + 50])).execute()["items"]:
            pub = dt.datetime.fromisoformat(it["snippet"]["publishedAt"].replace("Z", "+00:00")).astimezone(TW)
            vids.append({"id": it["id"], "title": it["snippet"]["title"], "pub": pub,
                         "dur": iso_dur(it["contentDetails"]["duration"])})
    return vids


def memory_dates():
    """MEMORY.md 每行「- YYYY-MM-DD 《…》 … youtu.be/ID」→ {ID: 日期}（後補片的日期以這裡為準）。"""
    out = {}
    for line in open(os.path.join(ROOT, "MEMORY.md"), encoding="utf-8"):
        m = re.match(r"-\s*(\d{4}-\d{2}-\d{2}).*?youtu\.be/([\w-]{11})", line)
        if m:
            out[m.group(2)] = m.group(1)
    return out


def segments_for(date):
    d = os.path.join(ROOT, "output", date.replace("-", ""))
    try:
        segs = [s.strip() for s in open(os.path.join(d, "segments.txt"), encoding="utf-8").read().split("---")]
        timing = [float(x) for x in open(os.path.join(d, "slides", "timing.txt")).read().split()]
    except OSError:
        return None
    if len(segs) != len(timing):
        return None
    return list(zip(segs, timing))


def bigrams(t):
    t = re.sub(r"#\S+|[^\u4e00-\u9fffA-Za-z0-9]", "", t).lower()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def script_matches(title, segs):
    """同一天可能上傳好幾支（後補、重傳），output 資料夾不一定是這支片的腳本：
    標題的雙字詞至少 30% 出現在腳本裡才算對得上，否則不配對，避免張冠李戴。"""
    tb = bigrams(title)
    script = bigrams(" ".join(t for t, _ in segs).replace(" ", ""))
    return bool(tb) and len(tb & script) / len(tb) >= 0.3


def at(curve, ratio):
    return min(curve, key=lambda p: abs(p[0] - ratio))[1]


def analyse(ya, v):
    start = v["pub"].date().isoformat()
    end = dt.date.today().isoformat()
    base = ya.reports().query(ids="channel==MINE", startDate=start, endDate=end,
                              metrics="views,averageViewPercentage,averageViewDuration",
                              filters=f"video=={v['id']}").execute().get("rows") or [[0, 0, 0]]
    v["views"], v["avgpct"], v["avgsec"] = int(base[0][0]), base[0][1], base[0][2]
    rows = ya.reports().query(ids="channel==MINE", startDate=start, endDate=end,
                              dimensions="elapsedVideoTimeRatio",
                              metrics="audienceWatchRatio,relativeRetentionPerformance",
                              filters=f"video=={v['id']}").execute().get("rows") or []
    if not rows:
        return v
    curve = [(r[0], r[1]) for r in rows]
    v["rel"] = sum(r[2] for r in rows) / len(rows)
    s0 = curve[0][1] or 1
    pct = lambda ratio: at(curve, ratio) / s0 * 100  # noqa: E731
    v["r3"] = pct(3 / v["dur"]) if v["dur"] else None
    v["r10"], v["r50"], v["rend"] = pct(0.10), pct(0.50), pct(1.0)
    segs = v.get("segs")
    if segs:
        total = sum(t for _, t in segs)
        best, t0 = None, 0.0
        for i, (text, t) in enumerate(segs):
            a, b = t0 / total, (t0 + t) / total
            drop = (at(curve, max(a, 0.01)) - at(curve, b)) / s0 * 100
            if best is None or drop > best[1]:
                best = (i + 1, drop, text, t0)
            t0 += t
        v["worst"] = best
    return v


def fmt(x):
    return "—" if x is None else f"{x:.0f}%"


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    yt = data_api()
    ya = build("youtubeAnalytics", "v2", credentials=get_credentials(), cache_discovery=False)
    mem = memory_dates()
    vids = recent_videos(yt, days)
    for v in vids:
        date = mem.get(v["id"], v["pub"].date().isoformat())
        v["date"] = date
        segs = segments_for(date)
        v["segs"] = segs if segs and script_matches(v["title"], segs) else None
        analyse(ya, v)
    vids.sort(key=lambda v: v["pub"], reverse=True)
    today = dt.date.today().isoformat()
    L = [f"# RETENTION.md — 觀眾在哪裡走掉（自動產生 @ {today}，近 {days} 天）", "",
         "> 留存以「開頭的人數＝100%」計。相對留存＝跟 YouTube 上同長度影片比（50%＝中位數，越高越好）。",
         f"> 「掉最多的段」只在腳本確定對得上這支片時才列（同一天多支上傳時不硬配）。Shorts 的 3 秒留存幾乎都 ~100%，參考就好。",
         "> Analytics 約晚 2~3 天才齊；觀看 < {MIN_VIEWS} 的片樣本太小，只列不比較。", "",
         "| 日期 | 秒 | 觀看 | 平均看完 | 相對留存 | 3秒 | 10% | 50% | 結尾 | 掉最多的段 | 影片 |",
         "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---|"]
    for v in vids:
        w = v.get("worst")
        wtxt = f"第{w[0]}段（{w[3]:.0f}s 起，掉 {w[1]:.0f}%）" if w else "—"
        L.append(f"| {v['date'][5:]} | {v['dur']} | {v.get('views', 0)} | {v.get('avgpct', 0):.0f}% | "
                 f"{fmt(v.get('rel', 0) * 100 if v.get('rel') is not None else None)} | {fmt(v.get('r3'))} | "
                 f"{fmt(v.get('r10'))} | {fmt(v.get('r50'))} | {fmt(v.get('rend'))} | {wtxt} | "
                 f"[{v['title'][:28]}](https://youtu.be/{v['id']}) |")

    # Shorts 的 3 秒留存幾乎都 ~100%（滑走的人 API 看不到），分不出好壞 → 開場改用「看到 10%」比較
    ok = [v for v in vids if v.get("views", 0) >= MIN_VIEWS and v.get("r10") is not None and v["dur"] >= 20
          and v.get("segs") and (dt.datetime.now(TW) - v["pub"]).days >= 3]
    if len(ok) >= 4:
        ok.sort(key=lambda v: v["r10"], reverse=True)
        k = max(2, len(ok) // 4)
        L += ["", "## 開場比較：看到 10% 還留著最多 vs 最少", "",
              "> 寫腳本前看這段：好的開場有什麼共通點、差的犯了什麼錯，第一段就照好的寫。", ""]
        for label, group in (("✅ 留得住", ok[:k]), ("❌ 留不住", ok[-k:])):
            L.append(f"### {label}")
            for v in group:
                first = (v["segs"][0][0] if v.get("segs") else "（找不到腳本）").replace("\n", " ")
                L.append(f"- 10% 還留 {v['r10']:.0f}%｜50% 還留 {v['r50']:.0f}%｜{v['title']}")
                L.append(f"  - 第一段：「{first}」")
            L.append("")
    worst = [v for v in vids if v.get("worst") and v.get("segs") and v.get("views", 0) >= MIN_VIEWS and v["dur"] >= 20]
    if worst:
        L += ["## 中段掉人最多的地方", ""]
        for v in sorted(worst, key=lambda v: -v["worst"][1])[:5]:
            n, drop, text, t0 = v["worst"]
            L.append(f"- 掉 {drop:.0f}%｜{v['title'][:30]}｜第{n}段（{t0:.0f}s 起）：「{text.replace(chr(10), ' ')}」")
    path = os.path.join(ROOT, "RETENTION.md")
    open(path, "w", encoding="utf-8").write("\n".join(L) + "\n")
    print(f"OK: {path} ｜ {len(vids)} 支，可比較 {len(ok)} 支")


if __name__ == "__main__":
    main()
