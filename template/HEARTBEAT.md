# HEARTBEAT.md — 心跳喚醒時的待辦清單

每次收到「心跳」訊息時，依序檢查：

0a. **先同步記憶**（若由 `heartbeat.ps1` 喚醒，這步已自動做過，可略過；若是手動 `claude` 進來則要自己跑）：執行 `python pipeline\sync_memory.py`。換電腦後 MEMORY.md 會空白，這步從頻道 RSS 把已發布影片補回，避免撞題。
0. **OAuth 憑證齊全嗎？** 若 `pipeline\client_secret.json` 不存在 → 立刻在 `MEMORY.md` 的「待金主爸爸處理」段落新增一行「缺 client_secret.json，請依 README 步驟 2 完成 YouTube OAuth 設定」（若已有同樣訊息就不重複加），然後**直接結束**。不要選題、不要寫腳本——發片到最後一步一定會失敗，做白工浪費 Claude 用量。
1. **今天發片了嗎？** 查 `MEMORY.md` 的已發布清單。今天（以系統日期為準）還沒發 → 使用 youtube-video skill 執行完整製片流程。
   - **心跳訊息如果說「今天是系列日」**（iPAS 系列 2026-11-17 起暫停，週四五改 AI 新聞快報；只有心跳明講才走系列）→ **先讀 `SERIES.md`**，今天出的是 iPAS 考照系列，選題／腳本型態／標題 SEO／播放清單／內容準則全依那份執行；發完把本集補進 SERIES.md 的「已講考點」。
1b. **回觀眾留言**（金主 2026-11-18 訂，發完片後做；今天已發片也要做）：`python pipeline\comments.py list` 列出還沒回的留言，依 `COMMENTS.md` 的準則**懇切、虛心**地逐則回（`comments.py reply <threadId> <文字檔>`）。觀眾指出錯誤要先查證，屬實就坦白更正；好建議記進 MEMORY 題庫。這步失敗（例如 token 問題）就在 MEMORY 記一行，不影響發片。
2. **前一支影片表現如何？** 若 `pipeline\token_analytics.json` 存在，先跑 `python pipeline\fetch_analytics.py` 更新 `ANALYTICS.md`（拉留存/觀看數）；選題時會用到。有新觀察就寫進 `MEMORY.md`。（尚未做過一次性 yt-analytics 授權則跳過，不要卡住發片。）
   - **留存報表**：心跳開頭已自動更新 `RETENTION.md`（每支片 10%／50%／結尾還留多少、掉最多人的是哪一段）。**寫腳本第一段前必看「開場比較」**：照留得住的寫、避開留不住的寫法；「中段掉人最多的地方」那種段落（太長、太慢進重點）不要再犯。
   - **每週一**：從 RETENTION.md 挑 1~3 個有數字支撐的觀察（觀看 ≥30 的片才算），寫進 MEMORY.md「留存觀察」。樣本小就寫「待觀察」，不要下過頭的結論。
3. **遇到無法解決的問題**（上傳失敗、產線錯誤等）→ 把問題清楚寫進 `MEMORY.md` 的「待金主爸爸處理」段落，然後結束。

原則：一次心跳只推進一件主要任務。今天已發片就不要重複發，只做 1b 回留言後結束。
