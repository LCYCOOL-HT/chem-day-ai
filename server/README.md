# 後端（Flask）

| 路徑 | 用途 |
| --- | --- |
| `GET /health` | 叫醒伺服器（Render 免費版閒置會休眠） |
| `POST /api/verify` | 檢查秘笈碼：回傳 `{"ok": true, "tier": "teacher" \| "normal"}` |
| `POST /api/chat` | 阿安主任（RAG）：`{"question": "...", "context": {...}, "history": [...]}` |
| `POST /api/agent` | 天神模式（Agent）：`{"wish": "...", "fresh": false}` |
| `GET /api/stats` | 用量統計（只有老師碼） |

## 秘笈碼

`/api/chat`、`/api/agent` 都要在標頭 `X-Access-Code` 帶秘笈碼，沒有碼或碼錯就不呼叫任何 LLM（回 403）。

| 秘笈碼 | 模型 | 上限 |
| --- | --- | --- |
| `teacher_code` | OpenAI `gpt-6-luna`（`TEACHER_MODEL` 可改），失敗時退回 Groq | 無（OpenAI 帳號已設費用上限） |
| `normal_code` | Groq `gpt-oss-120b` → `gpt-oss-20b` | 無（受 Groq 免費額度限制） |

- 同一個 IP 10 分鐘內錯 10 次，之後的錯碼直接擋；**正確的碼不受影響**（學校網路很多人共用 IP）。
- 秘笈碼外洩：到 Render 的 Environment 換掉即可，不用改程式。

## 本機執行

第一次：

```bash
cd server
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt truststore
```

金鑰與秘笈碼放在 `server/.env`（已列入 .gitignore，不會上傳）：

```
openai_api = sk-...
groq_api = gsk_...
teacher_code = ...
normal_code = ...
```

每次（Git Bash）：

```bash
export USE_SYSTEM_CERTS=1        # 公司網路才需要：改用 Windows 憑證庫
.venv/Scripts/python app.py      # http://127.0.0.1:5000
```

測試：

```bash
.venv/Scripts/python tests/test_chat.py --offline   # 只測關鍵字篩選，不花 token
.venv/Scripts/python tests/test_chat.py             # 完整 13 題，約 3 萬 token
```

設定 `DEBUG=1` 時，`/api/chat` 會多回傳候選頁、分數和 token 用量。

## 部署到 Render

| 欄位 | 填什麼 |
| --- | --- |
| Root Directory | `server` |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `gunicorn app:app --timeout 120` |
| Environment | `openai_api`、`groq_api`、`teacher_code`、`normal_code`（和 .env 同名）；`ALLOWED_ORIGIN`＝`https://lcycool-ht.github.io` |

## 檔案

| 檔案 | 內容 |
| --- | --- |
| `app.py` | API、CORS、秘笈碼驗證與防猜碼；每分鐘次數限制預設關閉（設 `RATE_PER_MIN` 才開） |
| `rag.py` | 主任的檢索與回答（流程寫在檔案開頭） |
| `llm.py` | 依秘笈碼分流到 OpenAI 或 Groq；遇到 429 依 retry-after 重試、換模型、印出 token 用量；讀 `.env` |
| `prompts/` | 給 LLM 的指示 |
| `wiki/` | 知識庫（由 `tools/build_wiki.js` 產生，見 `wiki/AGENTS.md`） |
| `cache/answers.json` | 答案快取；wiki 或指示改了會自動失效 |
| `tests/results/` | 每次測試的完整結果 |
