"""文字轉語音，後端依環境變數自動選擇（優先序由上到下）：
  1. GPT-SoVITS 本地 API   －－ 設定 GPT_SOVITS_API（你自己訓練的聲音、離線免費）
  2. ElevenLabs           －－ 設定 ELEVENLABS_API_KEY（雲端客製聲音）
  3. Azure Speech 官方    －－ 設定 AZURE_SPEECH_KEY + AZURE_SPEECH_REGION（同 YunJhe 聲音、官方端點）
  4. edge-tts             －－ 預設備援（免費，非本人聲音）

用法:
    python tts.py script.txt output.mp3
"""
import asyncio
import os
import subprocess
import sys
import tempfile


# 2026-12-04 金主決定改用 Yunxi：免費端點的 zh-TW-YunJheNeural 自 11-24 起對大量句子固定 NoAudioReceived。
# 要換回或改別的聲音，改這裡或設環境變數 EDGE_TTS_VOICE。
DEFAULT_VOICE = "zh-CN-YunxiNeural"

_LAST_EDGE_REQ = [0.0]


def edge_variants(part: str):
    """同一句念起來一樣的替代寫法。微軟端點對某些中英混排字串會固定回 NoAudioReceived，
    重試再多次都一樣（2026-11-03『研究顯示，Role prompting 在語氣…』只有原字串失敗，
    改小寫／拿掉中英間空格／加逗號都正常）。依序回傳：(說明, [要合成的片段...])。"""
    import re
    seen = {part}
    cands = [
        ("英文改小寫", re.sub(r"[A-Za-z]+", lambda m: m.group(0).lower(), part)),
        ("拿掉中英間空格", re.sub(r"(?<=[A-Za-z0-9])\s+(?=[一-鿿])|(?<=[一-鿿])\s+(?=[A-Za-z0-9])", "", part)),
        ("中英交界加逗號", re.sub(r"(?<=[A-Za-z0-9])\s+(?=[一-鿿])", "，", part)),
        # 2026-11-09『那不是你打錯了——以前它真的做不到。』在 06:09 連續失敗（之後重測又正常）。
        ("破折號／刪節號改逗號", re.sub(r"[—–―]+|…+|\.{3,}", "，", part)),
    ]
    for label, t in cands:
        if t not in seen and re.search(r"[\w一-鿿]", t):
            seen.add(t)
            yield label, [t]
    pieces = [p for p in re.split(r"(?<=[，、,；;：:—…])", part) if re.search(r"[\w一-鿿]", p)]
    if len(pieces) > 1:
        yield "逗號處切開", pieces


async def tts_edge(text: str, out_path: str):
    """edge-tts 逐句合成再串接（短句較不會觸發 NoAudioReceived），每句重試。"""
    import asyncio as _a
    import re
    import shutil
    import edge_tts
    # zh-TW 男聲: zh-TW-YunJheNeural, 女聲: zh-TW-HsiaoChenNeural
    voice = os.environ.get("EDGE_TTS_VOICE", DEFAULT_VOICE)
    rate = os.environ.get("EDGE_TTS_RATE", "+8%")
    raw_parts = [p.strip() for p in re.split(r"(?<=[。！？!?\n])", text) if p.strip()]
    # 引號內的句末標點會切出「』」」這種純標點碎片，edge-tts 對它必回 NoAudioReceived
    # （2026-07-11 就因『請問你是哪位？』的孤兒『」』重試耗盡、整段降級離線語音）。
    # 沒有可唸內容（中文/英數）的碎片一律併回前一句。
    parts = []
    for p in raw_parts:
        if re.search(r"[\w一-鿿]", p):
            parts.append(p)
        elif parts:
            parts[-1] += p
    if not parts:
        parts = [text]

    tmpdir = tempfile.mkdtemp()
    seg_files = []
    counter = [0]

    import time as _t
    # 2026-11-11 實測：微軟端點開始限流，句子連發／1.5 秒重試會隨機 NoAudioReceived（約一半），
    # 同一句間隔 3 秒連打 12 次全成功。所以每次請求前至少隔 EDGE_TTS_GAP 秒，重試再指數退避。
    gap = float(os.environ.get("EDGE_TTS_GAP", "1.2"))
    last_req = _LAST_EDGE_REQ  # 模組層級：narrate_slides 逐段呼叫時，跨段也維持間隔

    async def say(piece, tries):
        """合成一小段，成功回傳檔案路徑，失敗回 (None, 最後錯誤)。"""
        seg = os.path.join(tmpdir, f"seg_{counter[0]:03d}.mp3")
        counter[0] += 1
        last_err = None
        for attempt in range(tries):
            wait = gap - (_t.monotonic() - last_req[0])
            if wait > 0:
                await _a.sleep(wait)
            last_req[0] = _t.monotonic()
            try:
                # 2026-07-11 起微軟端點對 rate/prosody 參數回 NoAudioReceived（無 rate 正常）。
                # 前 2 次照設定帶 rate（未來端點修好自動恢復 +8% 語速），之後改無 rate 保住品牌人聲。
                if attempt < 2 and rate:
                    comm = edge_tts.Communicate(piece, voice, rate=rate)
                else:
                    comm = edge_tts.Communicate(piece, voice)
                await comm.save(seg)
                if os.path.exists(seg) and os.path.getsize(seg) > 200:
                    return seg, None
            except Exception as e:  # NoAudioReceived 等間歇性錯誤
                last_err = e
            await _a.sleep(min(3 * (2 ** attempt), 20))  # 3、6、12、20 秒退避
        return None, last_err

    try:
        tries = int(os.environ.get("EDGE_TTS_TRIES", "5"))
        for part in parts:
            seg, last_err = await say(part, tries)
            if seg:
                seg_files.append(seg)
                continue
            # 原句固定失敗 → 換念起來一樣的寫法再試（每種 3 次）。
            # 微軟端點有時整段時間不穩（2026-11-09 06:09 純中文句也失敗、事後重測正常），
            # 所以全部失敗後再「冷卻等待」兩輪（預設 20 秒、40 秒；配合 narrate_slides 分輪，單段最壞約 5 分鐘）重來，都不行才降級機器音。
            cooldowns = [int(x) for x in os.environ.get("EDGE_TTS_COOLDOWNS", "20,40").split(",") if x.strip()]
            done = False
            for rnd in range(len(cooldowns) + 1):
                if rnd > 0:
                    print(f"edge-tts 失敗，冷卻 {cooldowns[rnd-1]} 秒後重試：{part!r}")
                    await _a.sleep(cooldowns[rnd - 1])
                    seg, last_err = await say(part, 3)
                    if seg:
                        seg_files.append(seg)
                        done = True
                        break
                for label, pieces in edge_variants(part):
                    segs = []
                    for piece in pieces:
                        s, last_err = await say(piece, 3)
                        if not s:
                            break
                        segs.append(s)
                    if len(segs) == len(pieces):
                        print(f"edge-tts 原句失敗，改用「{label}」成功：{part!r}")
                        seg_files.extend(segs)
                        done = True
                        break
                if done:
                    break
            if not done:
                raise RuntimeError(f"edge-tts 此句重試後仍失敗：{part!r}（{last_err}）")

        listfile = os.path.join(tmpdir, "list.txt")
        with open(listfile, "w", encoding="utf-8") as f:
            for s in seg_files:
                f.write(f"file '{s}'\n")
        ffmpeg = os.environ.get("FFMPEG", "ffmpeg")
        subprocess.run([ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", listfile,
                        "-c", "copy", out_path], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def tts_azure(text: str, out_path: str):
    """微軟官方 Azure Speech REST API（2026-11-30 加）。

    跟 edge-tts 同一個 zh-TW-YunJheNeural 聲音，但走官方付費/免費額度端點，
    不受免費「朗讀」端點 11-24 起對特定字串固定 NoAudioReceived 的問題影響。
    需要使用者層級環境變數 AZURE_SPEECH_KEY、AZURE_SPEECH_REGION（例如 eastasia）。
    輸出 24kHz mp3，與 edge-tts 同規格（narrate_slides 的快取只收 24kHz）。
    """
    import time
    import urllib.error
    import urllib.request
    from xml.sax.saxutils import escape
    key = os.environ["AZURE_SPEECH_KEY"]
    region = os.environ.get("AZURE_SPEECH_REGION", "eastasia")
    voice = os.environ.get("AZURE_TTS_VOICE", "zh-TW-YunJheNeural")  # 官方端點仍可用原本的台灣男聲
    rate = os.environ.get("AZURE_TTS_RATE", os.environ.get("EDGE_TTS_RATE", "+8%"))
    ssml = (f"<speak version='1.0' xml:lang='zh-TW'><voice name='{voice}'>"
            f"<prosody rate='{rate}'>{escape(text)}</prosody></voice></speak>")
    url = f"https://{region}.tts.speech.microsoft.com/cognitiveservices/v1"
    last = None
    for attempt in range(4):
        req = urllib.request.Request(url, data=ssml.encode("utf-8"), method="POST", headers={
            "Ocp-Apim-Subscription-Key": key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "audio-24khz-48kbitrate-mono-mp3",
            "User-Agent": "tts-pipeline",
        })
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
            if len(data) > 1000:
                with open(out_path, "wb") as f:
                    f.write(data)
                return
            last = RuntimeError(f"Azure 回傳音訊過短（{len(data)} bytes）")
        except urllib.error.HTTPError as e:
            last = RuntimeError(f"Azure HTTP {e.code}：{e.read()[:200]!r}")
            if e.code in (400, 401, 403):  # 金鑰/區域/SSML 錯，重試沒用
                break
        except Exception as e:
            last = e
        time.sleep(3 * (attempt + 1))  # 429/5xx/網路 → 退避重試
    raise last


def tts_elevenlabs(text: str, out_path: str):
    import requests
    api_key = os.environ["ELEVENLABS_API_KEY"]
    voice_id = os.environ.get("ELEVENLABS_VOICE_ID", "")  # 你客製的聲音 ID
    resp = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
        headers={"xi-api-key": api_key},
        json={
            "text": text,
            "model_id": "eleven_multilingual_v2",
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.8},
        },
        timeout=300,
    )
    resp.raise_for_status()
    with open(out_path, "wb") as f:
        f.write(resp.content)


def tts_gpt_sovits(text: str, out_path: str):
    """呼叫本地 GPT-SoVITS api_v2 服務（你自己訓練的聲音）。

    需要的環境變數:
        GPT_SOVITS_API        本地端點，例如 http://127.0.0.1:9880
        GPT_SOVITS_REF_AUDIO  參考人聲檔(3~10秒, wav)的絕對路徑
        GPT_SOVITS_REF_TEXT   上述參考音檔「逐字」的文字內容
        GPT_SOVITS_REF_LANG   參考音語言(預設 zh)
        GPT_SOVITS_TEXT_LANG  合成文字語言(預設 zh)
    """
    import requests
    base = os.environ["GPT_SOVITS_API"].rstrip("/")
    payload = {
        "text": text,
        "text_lang": os.environ.get("GPT_SOVITS_TEXT_LANG", "zh"),
        "ref_audio_path": os.environ["GPT_SOVITS_REF_AUDIO"],
        "prompt_text": os.environ.get("GPT_SOVITS_REF_TEXT", ""),
        "prompt_lang": os.environ.get("GPT_SOVITS_REF_LANG", "zh"),
        "media_type": "wav",
        "streaming_mode": False,
    }
    resp = requests.post(f"{base}/tts", json=payload, timeout=600)
    resp.raise_for_status()

    # GPT-SoVITS 回傳 wav；產線要 mp3，用 ffmpeg 轉檔
    if out_path.lower().endswith(".wav"):
        with open(out_path, "wb") as f:
            f.write(resp.content)
        return
    ffmpeg = os.environ.get("FFMPEG", "ffmpeg")
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(resp.content)
        tmp_wav = tmp.name
    try:
        subprocess.run(
            [ffmpeg, "-y", "-i", tmp_wav, "-b:a", "192k", out_path],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    finally:
        os.remove(tmp_wav)


def tts_sapi(text: str, out_path: str):
    """Windows 內建離線語音（保底，永遠可用、不需網路）。預設 zh-TW 漢漢。"""
    import shutil
    voice = os.environ.get("SAPI_VOICE", "Microsoft Hanhan Desktop")
    rate = os.environ.get("SAPI_RATE", "-2")  # -10~10，負值較慢
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav = tmp.name
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"try {{ $s.SelectVoice('{voice}') }} catch {{}};"
        f"$s.Rate = {rate};"
        f"$s.SetOutputToWaveFile('{wav}');"
        "$s.Speak([Console]::In.ReadToEnd());$s.Dispose()"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       input=text, text=True, check=True)
        if out_path.lower().endswith(".wav"):
            shutil.move(wav, out_path)
        else:
            ffmpeg = os.environ.get("FFMPEG", "ffmpeg")
            subprocess.run([ffmpeg, "-y", "-i", wav, "-b:a", "192k", out_path],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        if os.path.exists(wav):
            os.remove(wav)


def alert_fallback(err):
    """edge-tts 降級離線語音時告警：寫標記檔給心跳記 log + 推 ntfy（同一天只推一次）。
    2026-10-13/14 微軟端點對舊版 edge-tts 回 403，整支靜默變成機器音、金主自己聽了才發現。
    告警失敗一律吞掉，絕不擋發片。"""
    import datetime
    import urllib.request
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        logs = os.path.join(root, "logs")
        os.makedirs(logs, exist_ok=True)
        flag = os.path.join(logs, f"tts-fallback-{datetime.date.today():%Y%m%d}.txt")
        first = not os.path.exists(flag)
        with open(flag, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%H:%M:%S} {err}\n")
        if not first:
            return
        topic = os.environ.get("AYUAN_NTFY_TOPIC", "")
        topic_file = os.path.join(root, "pipeline", "ntfy_topic.txt")
        if not topic and os.path.exists(topic_file):
            with open(topic_file, encoding="utf-8") as f:
                topic = f.read().strip()
        if not topic:
            return
        body = ("配音降級成 Windows 機器音\n"
                f"edge-tts 失敗：{err}\n"
                "多半是微軟改驗證，執行 python -m pip install -U edge-tts 再重跑。").encode("utf-8")
        req = urllib.request.Request(
            f"https://ntfy.sh/{topic}", data=body, method="POST",
            headers={"Title": "AYuan Laoshi TTS Fallback", "Priority": "high",
                     "Tags": "warning,speaker", "Content-Type": "text/plain; charset=utf-8"})
        urllib.request.urlopen(req, timeout=15).read()
    except Exception as e:
        print(f"（TTS 降級告警送出失敗，不影響發片：{e}）")


def synth(text: str, out_path: str):
    """單段文字轉語音，依環境變數選後端，edge-tts 失敗自動降級離線語音。"""
    if os.environ.get("GPT_SOVITS_API"):
        tts_gpt_sovits(text, out_path)
    elif os.environ.get("ELEVENLABS_API_KEY"):
        tts_elevenlabs(text, out_path)
    elif os.environ.get("AZURE_SPEECH_KEY"):
        try:
            tts_azure(text, out_path)
            return
        except Exception as e:  # Azure 掛了（額度用完、金鑰失效）→ 退回 edge-tts → 機器音
            print(f"Azure TTS 失敗，改試 edge-tts：{e}")
            alert_fallback(RuntimeError(f"Azure TTS 失敗：{e}"))
        try:
            asyncio.run(tts_edge(text, out_path))
            if not (os.path.exists(out_path) and os.path.getsize(out_path) > 1000):
                raise RuntimeError("edge-tts 產出為空")
        except Exception as e:
            print(f"edge-tts 也失敗，改用 Windows 離線語音保底：{e}")
            tts_sapi(text, out_path)
    else:
        try:
            asyncio.run(tts_edge(text, out_path))
            if not (os.path.exists(out_path) and os.path.getsize(out_path) > 1000):
                raise RuntimeError("edge-tts 產出為空")
        except Exception as e:
            print(f"edge-tts 失敗，改用 Windows 離線語音保底：{e}")
            alert_fallback(e)
            tts_sapi(text, out_path)


def main():
    script_path, out_path = sys.argv[1], sys.argv[2]
    with open(script_path, encoding="utf-8") as f:
        text = f.read().strip()
    synth(text, out_path)
    print(f"OK: {out_path}")


if __name__ == "__main__":
    main()
