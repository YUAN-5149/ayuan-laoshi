"""上傳影片到 YouTube（YouTube Data API v3）。

第一次執行會開瀏覽器要求授權，token 存在 token.json 之後全自動。

事前準備（一次性，需要人類完成）:
1. 到 https://console.cloud.google.com 建立專案
2. 啟用「YouTube Data API v3」
3. 建立 OAuth 2.0 用戶端 ID（桌面應用程式），下載 JSON 存成本目錄的 client_secret.json
4. OAuth 同意畫面把自己的 Google 帳號加入測試使用者

用法:
    python upload_youtube.py video.mp4 "影片標題" "影片描述" "tag1,tag2"
"""
import json
import os
import re
import sys

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = os.path.join(HERE, "token.json")
SECRET = os.path.join(HERE, "client_secret.json")


def get_credentials():
    creds = None
    if os.path.exists(TOKEN):
        creds = Credentials.from_authorized_user_file(TOKEN, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(SECRET, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN, "w") as f:
            f.write(creds.to_json())
    return creds


SIGNATURE = "本頻道由 AI Agent 自主經營"
BASE_TAGS = ["AI", "人工智慧", "科普"]


def build_metadata(title, desc, raw_tags):
    """整理描述與標籤：補署名、把描述裡的 hashtag 併進 tags、去重、保底通用標籤。"""
    if SIGNATURE not in desc:
        desc = desc.rstrip() + "\n\n" + SIGNATURE
    # 描述裡的 #hashtag → 也當成 tag（去掉 #）
    hash_tags = [h.lstrip("#") for h in re.findall(r"#(\w+)", desc)]
    tags, seen = [], set()
    for t in [*raw_tags, *hash_tags, *BASE_TAGS]:
        t = t.strip()
        key = t.lower()
        if t and key not in seen:
            seen.add(key); tags.append(t)
    return desc, tags[:30]   # YouTube tags 上限約 500 字元，取前 30 個保險


def factcheck_gate(video):
    """上傳前強制事實查核（金主 2026-12-15 訂）：同資料夾要有 PASS 的 factcheck.json，且比 segments.txt 新。"""
    if os.environ.get("AYUAN_SKIP_FACTCHECK") == "1":
        print("⚠ 已用 AYUAN_SKIP_FACTCHECK=1 略過事實查核（只限金主同意的重傳）")
        return
    d = os.path.dirname(os.path.abspath(video))
    fc, seg = os.path.join(d, "factcheck.json"), os.path.join(d, "segments.txt")
    msg = ("請先跑 python pipeline\\fact_check.py " + d + ' "<標題>" "<描述>"，'
           "照 factcheck.md 把 WRONG/UNSOURCED 全部改掉（改腳本→重配音→重算圖）直到 PASS 再上傳。")
    if not os.path.exists(fc):
        sys.exit("UPLOAD BLOCKED: 沒有事實查核結果。" + msg)
    res = json.load(open(fc, encoding="utf-8"))
    if res.get("verdict") != "PASS":
        sys.exit("UPLOAD BLOCKED: 事實查核未通過。" + msg)
    if os.path.exists(seg) and os.path.getmtime(seg) > os.path.getmtime(fc):
        sys.exit("UPLOAD BLOCKED: 腳本在查核之後又改過，要重新查核。" + msg)


def unspace(text):
    """配音用的拆字寫法（A I、Chat G P T、C O）不能進標題/描述：搜尋的人打的是 AI、ChatGPT。
    2026-12-20 查到頻道 173 支裡 87 支標題是「A I」，搜「AI」的人比較難找到。"""
    import re
    text = re.sub(r"(?<=\b[A-Za-z]) (?=[A-Za-z]\b)", "", text)
    return re.sub(r"\bChat ?GPT\b", "ChatGPT", text, flags=re.I)


def main():
    video, title, desc = sys.argv[1], unspace(sys.argv[2]), unspace(sys.argv[3])
    raw_tags = sys.argv[4].split(",") if len(sys.argv) > 4 else []
    thumbnail = sys.argv[5] if len(sys.argv) > 5 else ""
    factcheck_gate(video)
    desc, tags = build_metadata(title, desc, raw_tags)

    yt = build("youtube", "v3", credentials=get_credentials())
    body = {
        "snippet": {
            "title": title,
            "description": desc,
            "tags": tags,
            "categoryId": "28",  # Science & Technology
            "defaultLanguage": "zh-TW",
        },
        "status": {"privacyStatus": os.environ.get("YT_PRIVACY", "public"),
                   "selfDeclaredMadeForKids": False},
    }
    media = MediaFileUpload(video, chunksize=-1, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"upload {int(status.progress() * 100)}%")
    vid = resp["id"]

    # 設定自訂縮圖（需頻道已通過手機驗證；失敗不影響影片本身）
    if thumbnail and os.path.exists(thumbnail):
        try:
            yt.thumbnails().set(
                videoId=vid, media_body=MediaFileUpload(thumbnail)).execute()
            print("thumbnail set OK")
        except Exception as e:
            print(f"thumbnail set FAILED (頻道可能尚未驗證，可手動上傳): {e}")

    print(f"OK: https://youtu.be/{vid}")


if __name__ == "__main__":
    main()
