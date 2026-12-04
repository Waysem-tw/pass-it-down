# voice-core

錄音 → 逐字稿 → 依模板整理成固定欄位。每一欄都附上逐字稿裡的原句，原句對不上就清空，沒講到就標「未提及」。

「傳下去」（PassItDown）的核心模組，也可以單獨用在自己的 Python 程式。

## 安裝

```bash
pip install ./voice-core            # 只用 OpenAI 相容的轉錄服務
pip install "./voice-core[local]"   # 加上本機轉錄（faster-whisper）
```

需要 Python 3.10 以上。本機轉錄的模型要先下載好，轉錄時不會連網：

```bash
python -c "from faster_whisper.utils import download_model; download_model('small')"
```

## 用法

```python
from voice_core import Config, VoiceHelper

helper = VoiceHelper(Config(
    asr="local:small",
    llm={"type": "openai", "base_url": "http://localhost:11434/v1", "model": "gemma4:e4b"},  # None＝只轉錄
))
result = helper.process("錄音.webm")
if result.status == "ok":
    for key, field in result.fields.items():
        print(key, field.text, "←", field.quote, field.span)  # span＝原句在錄音裡的 (開始秒, 結束秒)
else:
    print(result.status, result.error)
helper.close()
```

- `process()` 等結果；`submit()` 立刻回 `Future`。所有工作排同一條佇列，一次只處理一段。
- `submit(錄音, extract=False)` 只轉錄；`submit(result.transcript)` 拿已有的逐字稿重新整理。
- 後端失敗不會丟例外，原因寫在 `result.status` 與 `result.error`，**用結果前先看 `status`**。

| `status` | 意義 |
| --- | --- |
| `ok` | 轉錄與整理都成功 |
| `extract_skipped` | 只轉錄（沒設定整理後端，或指定不整理） |
| `extract_failed` | 有逐字稿，但整理失敗 |
| `transcribe_failed` | 轉錄失敗，沒有逐字稿 |

## 自訂

- **模板**：`Template` 決定要整理成哪些欄位與轉錄用的專有名詞；內建 `MAINTENANCE_4`（看到什麼／判斷原因／怎麼處理／結果）。
- **轉錄後端**：任何有 `name` 與 `transcribe(path, glossary)` 的物件；多實作 `transcribe_timed` 就有原句的播放位置。
- **整理後端**：`gemini`、`openai`（任何 OpenAI 相容服務，例如 Ollama），或任何有 `name` 與 `complete(prompt, timeout)` 的物件。

## 連線與代理

轉錄或整理服務的位址是地端（localhost、`*.local`、127.x、10.x、192.168.x、172.16～31.x）時一律直接連線，不經過環境變數或 Windows 系統設定的代理伺服器。其他位址（包含內網的電腦名稱）照系統代理設定。用 `is_local_url(url)` 可以查一個網址算不算地端。

## 限制

- 真人錄音只在少數幾段上測過，機台噪音、口音與臺語的辨識率沒有系統性驗證。
- 適合「一段講一件事」的短錄音，不是會議記錄工具。

## 測試

```bash
pip install -e "./voice-core[local,test]"
pytest voice-core/tests
```
