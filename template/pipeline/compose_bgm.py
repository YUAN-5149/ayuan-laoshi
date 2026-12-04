"""自創背景音樂：溫暖治癒的小提琴＋鋼琴抒情曲（D 大調、70 BPM、可無縫循環）。

做法：用 Python 直接寫 MIDI（不需額外套件）→ FluidSynth + 免費音色庫 GeneralUser GS 渲染
→ ffmpeg 取「第二輪」整段（開頭自帶上一輪的殘響尾巴，循環接縫聽不出來）→ 響度對齊 → mp3。

用法：
  python compose_bgm.py <out.mp3>
環境變數：
  FLUIDSYNTH  fluidsynth.exe 路徑（預設 D:\\tools\\fluidsynth\\...\\bin\\fluidsynth.exe）
  AYUAN_SF2   .sf2 音色庫路徑（預設 assets/soundfonts/GeneralUser-GS.sf2）
  BGM_LUFS    目標響度（預設 -15.5，跟舊版 bg.mp3 一樣，make_video 的 0.12 音量不用改）
曲子全部是自創的旋律與和聲進行，沒有取樣任何既有作品。
"""
import os, random, struct, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FLUID = os.environ.get("FLUIDSYNTH",
                       r"D:\tools\fluidsynth\fluidsynth-v2.6.2-win10-x64-cpp11\bin\fluidsynth.exe")
SF2 = os.environ.get("AYUAN_SF2", os.path.join(ROOT, "assets", "soundfonts", "GeneralUser-GS.sf2"))
LUFS = os.environ.get("BGM_LUFS", "-15.5")

TPB = 480            # ticks per beat
BPM = 70
BAR = 4 * TPB
rnd = random.Random(20261204)

# ── 和聲進行（每小節一個和弦）：(根音音名 0=C, 和弦音相對根音, 低音音名)
D, E, Fs, G, A, B, Cs = 2, 4, 6, 7, 9, 11, 1
MAJ, MIN, MIN7, SUS = [0, 4, 7], [0, 3, 7], [0, 3, 7, 10], [0, 5, 7]
def ch(root, q, bass=None):
    return (root, q, root if bass is None else bass)

INTRO = [ch(D, MAJ), ch(A, MAJ, Cs)]
SEC_A = [ch(D, MAJ), ch(B, MIN), ch(G, MAJ), ch(A, MAJ),
         ch(D, MAJ), ch(B, MIN), ch(E, MIN7), ch(A, MAJ)]
SEC_B = [ch(G, MAJ), ch(A, MAJ), ch(Fs, MIN), ch(B, MIN),
         ch(G, MAJ), ch(D, MAJ, Fs), ch(E, MIN7), ch(A, SUS)]
SEC_A2 = [ch(D, MAJ), ch(B, MIN), ch(G, MAJ), ch(A, MAJ),
          ch(D, MAJ), ch(B, MIN), ch(G, MAJ), ch(D, MAJ)]
OUTRO = [ch(G, MAJ), ch(A, MAJ)]       # 停在屬和弦 → 接回開頭的 D，循環自然
CHORDS = INTRO + SEC_A + SEC_B + SEC_A2 + OUTRO

# ── 小提琴旋律（音高, 拍數）；None = 休止。每小節 4 拍。
R = None
MEL_A = [
    (78, 2), (76, 1), (74, 1),
    (74, 1.5), (73, .5), (71, 2),
    (71, 1), (74, 1), (79, 1.5), (78, .5),
    (76, 3), (69, 1),
    (78, 1.5), (79, .5), (81, 2),
    (78, 1), (74, 1), (71, 2),
    (79, 1.5), (78, .5), (76, 1), (74, 1),
    (73, 2), (76, 2),
]
MEL_B = [
    (74, 1), (79, 1), (83, 2),
    (81, 2), (79, 1), (78, 1),
    (78, 1.5), (76, .5), (73, 2),
    (74, 1), (78, 1), (83, 2),
    (81, 1.5), (79, .5), (78, 1), (76, 1),
    (78, 2), (81, 2),
    (79, 1), (78, 1), (76, 1), (74, 1),
    (76, 4),
]
MEL_A2 = [
    (78, 2), (76, 1), (74, 1),
    (74, 1.5), (73, .5), (71, 2),
    (71, 1), (74, 1), (79, 1.5), (78, .5),
    (76, 3), (73, 1),
    (78, 1.5), (79, .5), (81, 2),
    (83, 1), (81, 1), (78, 2),
    (79, 1), (76, 1), (73, 1), (76, 1),
    (74, 4),
]
MELODY = [(R, 4 * len(INTRO))] + MEL_A + MEL_B + MEL_A2 + [(R, 4 * len(OUTRO))]


# ── MIDI 寫檔工具
def vlq(n):
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append((n & 0x7F) | 0x80)
        n >>= 7
    return bytes(reversed(out))

def track_bytes(events):
    """events: list of (tick, bytes)；回傳 MTrk chunk。"""
    events = sorted(events, key=lambda e: (e[0], e[1][0] & 0xF0 == 0x90))  # 同 tick 先 note-off
    data, last = b"", 0
    for t, msg in events:
        data += vlq(max(0, t - last)) + msg
        last = max(last, t)
    data += vlq(0) + b"\xFF\x2F\x00"
    return b"MTrk" + struct.pack(">I", len(data)) + data

def note(evs, chn, t, dur, pitch, vel):
    evs.append((t, bytes([0x90 | chn, pitch, vel])))
    evs.append((t + dur, bytes([0x80 | chn, pitch, 0])))

def cc(evs, chn, t, num, val):
    evs.append((t, bytes([0xB0 | chn, num, max(0, min(127, int(val)))])))

def prog(evs, chn, p):
    evs.append((0, bytes([0xC0 | chn, p])))


def build_one_pass(offset, evs_piano, evs_vln, evs_pad):
    # 鋼琴：左手低音 + 右手八分音符分解和弦，每小節踩一次延音踏板
    for i, (root, q, bass) in enumerate(CHORDS):
        t0 = offset + i * BAR
        b = 38 + ((bass - 2) % 12)            # 低音落在 D2~C#3
        note(evs_piano, 0, t0, BAR - 20, b, 52)
        base = 50 + ((root - 2) % 12)         # 和弦根音 D3~C#4
        tones = [base + x for x in q]
        third = tones[1] + 12
        fifth = tones[2]
        pattern = [fifth, tones[0] + 12, third, fifth + 12, third, tones[0] + 12, fifth, third]
        for k, p in enumerate(pattern):
            jitter = rnd.randint(-8, 8)
            vel = 46 + (6 if k in (0, 4) else 0) + rnd.randint(-4, 4)
            note(evs_piano, 0, t0 + k * TPB // 2 + jitter, TPB, p, vel)
        cc(evs_piano, 0, t0 - 5 if t0 > 5 else t0, 64, 0)
        cc(evs_piano, 0, t0 + 10, 64, 127)
    # 弦樂鋪底：只在 B 段與 A' 段淡淡墊著，增加溫暖感
    start_b = len(INTRO) + len(SEC_A)
    for i in range(start_b, len(CHORDS) - len(OUTRO)):
        root, q, _ = CHORDS[i]
        t0 = offset + i * BAR
        base = 57 + ((root - 9) % 12)         # A3~G#4
        for x in q[:3]:
            note(evs_pad, 2, t0, BAR - 10, base + x, 34)
    # 小提琴旋律＋表情（CC11 每個音先弱後強再收，像運弓）
    t = offset
    for pitch, beats in MELODY:
        dur = int(beats * TPB)
        if pitch is not None:
            vel = 72 + rnd.randint(-5, 5) + (6 if beats >= 2 else 0)
            note(evs_vln, 1, t, dur - 15, pitch, vel)
            steps = max(2, int(beats * 4))
            for s in range(steps):
                ph = s / steps
                swell = 70 + 45 * (1 - abs(ph * 2 - 0.8)) if ph < 0.9 else 85
                cc(evs_vln, 1, t + int(ph * dur), 11, swell)
        t += dur


def write_midi(path, passes=2):
    piano, vln, pad = [], [], []
    prog(piano, 0, 0)      # Acoustic Grand Piano
    prog(vln, 1, 40)       # Violin
    prog(pad, 2, 49)       # Slow Strings
    for evs, chn, vol, rev in ((piano, 0, 92, 70), (vln, 1, 100, 85), (pad, 2, 70, 90)):
        cc(evs, chn, 0, 7, vol)
        cc(evs, chn, 0, 91, rev)
        cc(evs, chn, 0, 93, 25)
    cc(vln, 1, 0, 10, 72)  # 小提琴略偏右
    cc(piano, 0, 0, 10, 58)
    song_len = len(CHORDS) * BAR
    for n in range(passes):
        build_one_pass(n * song_len, piano, vln, pad)
    tempo = [(0, b"\xFF\x51\x03" + (60_000_000 // BPM).to_bytes(3, "big")),
             (0, b"\xFF\x58\x04\x04\x02\x18\x08")]
    trks = [track_bytes(tempo), track_bytes(piano), track_bytes(vln), track_bytes(pad)]
    with open(path, "wb") as f:
        f.write(b"MThd" + struct.pack(">IHHH", 6, 1, len(trks), TPB))
        for tr in trks:
            f.write(tr)
    return song_len * 60.0 / (BPM * TPB)      # 一輪秒數


def main():
    if len(sys.argv) < 2:
        print(__doc__); sys.exit(1)
    out = os.path.abspath(sys.argv[1])
    for p, name in ((FLUID, "FLUIDSYNTH"), (SF2, "AYUAN_SF2")):
        if not os.path.exists(p):
            sys.exit(f"找不到 {name}：{p}")
    tmp = tempfile.mkdtemp(prefix="bgm_")
    mid, wav = os.path.join(tmp, "song.mid"), os.path.join(tmp, "song.wav")
    sec = write_midi(mid, passes=3)
    subprocess.run([FLUID, "-ni", "-q", "-g", "0.5", "-r", "44100",
                    "-o", "synth.reverb.room-size=0.75", "-o", "synth.reverb.damp=0.3",
                    "-o", "synth.reverb.width=0.9", "-o", "synth.reverb.level=0.7",
                    "-F", wav, SF2, mid], check=True)
    # 取第二輪 [sec, 2*sec)：開頭帶著第一輪殘響尾巴，接回自己時剛好無縫
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{sec:.4f}", "-t", f"{sec:.4f}", "-i", wav,
                    "-af", f"highpass=f=40,loudnorm=I={LUFS}:TP=-1.5:LRA=11",
                    "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k", out], check=True)
    print(f"OK: {out} ｜ 一輪 {sec:.1f} 秒 ｜ {BPM} BPM D 大調 ｜ 小提琴＋鋼琴＋弦樂鋪底")


if __name__ == "__main__":
    main()
