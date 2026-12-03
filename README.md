# 傳下去 PassItDown

**師傅講一遍，經驗傳下去。**

「傳下去」把現場師傅講的一段話，在電腦上轉成逐字稿，再整理成「看到什麼、判斷原因、怎麼處理、結果」四欄紀錄。每一欄都附上師傅的原話，按一下就能聽那一句。師傅沒講到的，不會自己編。

*PassItDown is a Windows app for factory floors: an experienced technician talks for a minute, and it becomes a structured record with every field traceable to the exact sentence in the recording. Speech recognition runs locally. The interface is in Traditional Chinese.*

![操作示範](docs/images/demo.gif)

（畫面內容是示範資料，等待時間比實際短。[看清楚一點的影片](docs/images/demo.mp4)）

## 下載

到 [Releases](../../releases/latest) 下載安裝檔，需要 Windows 10 或 11（64 位元）：

| 安裝檔 | 適合 |
|---|---|
| `PassItDown-<版本>-offline-setup.exe`（離線版，約 515 MB） | 已內含語音辨識模型，裝好就能用 |
| `PassItDown-<版本>-setup.exe`（一般版，約 100 MB） | 第一次使用前要連網下載模型，約 0.5 GB |

安裝檔還沒有數位簽章，Windows 會跳出「已保護您的電腦」，按「其他資訊」再按「仍要執行」即可。

安裝、設定與每個功能的用法，看[安裝與操作手冊](docs/install_guide.md)。

## 能做什麼

- **錄音或拖檔**：直接對著麥克風講，或把 wav、mp3、m4a、webm 拖進來，也可以指定一個資料夾自動處理。
- **每一欄都有出處**：模型給的內容必須附上逐字稿裡的原句，對不上就清空。按「▶ 聽原句」可以直接核對。
- **可以人工改**：改過、補過的欄位會標示出來，原本的整理結果也留著。
- **欄位自己訂**：除了內建的維修四欄，可以做設備巡檢、交接等自己的模板，並加入工廠的專有名詞。
- **帶得走**：匯出 Markdown、JSON、CSV，或列印成 PDF；也有只開放給本機的 API，可以接自己的系統。

## 資料會送到哪裡

| 步驟 | 資料去向 |
|---|---|
| 語音轉逐字稿 | 預設在這台電腦上做，錄音不會送出 |
| 逐字稿整理成欄位（三選一） | **不整理**：什麼都不送出<br>**地端模型**（Ollama、LM Studio 等）：只送到你指定的電腦，可以完全留在工廠內<br>**Google Gemini**：逐字稿會送到 Google，錄音不會 |
| 金鑰 | 存在 Windows 認證管理員，不寫進設定檔 |

我們沒有在程式裡加入收集使用資料的功能。也可以改用 OpenAI 相容的轉錄服務，這時錄音會送到你填的位址。

## 使用前要知道

- **逐字稿會有錯字**，專有名詞和人名尤其容易錯。重要紀錄請按「▶ 聽原句」核對。
- 只在少數幾段真人錄音上測過。機台噪音大、口音重或講臺語時，效果沒有驗證過，臺語預期不好。
- 適合一段講一件事，建議 5 分鐘內，不是會議記錄工具。
- 用筆電 CPU 跑地端模型整理，一筆大約 3 分鐘。

## 從原始碼執行

需要 Windows 與 Python 3.13：

```powershell
git clone https://github.com/Waysem-tw/pass-it-down.git
cd pass-it-down
python -m venv .venv
.venv\Scripts\pip install -r scripts\build_requirements.txt .\voice-core
.venv\Scripts\python app\main.py
```

測試：

```powershell
.venv\Scripts\pip install pytest websocket-client
.venv\Scripts\python -m pytest tests voice-core\tests
.venv\Scripts\python scripts\ui_selftest.py     # 用 Chrome 實際操作介面
```

打包安裝檔（另需 Inno Setup 6 與 Visual Studio 的 C++ 編譯工具）：

```powershell
.venv\Scripts\python scripts\build.py --installer both
```

| 資料夾 | 內容 |
|---|---|
| `voice-core/` | 核心：轉錄、整理、原句比對，[可以單獨用在自己的 Python 程式](voice-core/README.md) |
| `app/` | 視窗、系統匣、本機 API 與介面 |
| `scripts/` | 打包、介面測試、產生截圖與影片 |
| `tests/` | 測試 |

## 回報問題

請開 Issue，附上 Windows 版本、操作步驟和 `%APPDATA%\Waysem\PassItDown\app.log`。**不要上傳含有公司內部資訊的錄音或逐字稿。**

## 授權

程式碼採 [Apache License 2.0](LICENSE)。「微兆」、「Waysem」的名稱與標誌不在授權範圍內，詳見 [NOTICE](NOTICE)。安裝檔內含的第三方元件與授權，見安裝資料夾的 `THIRD_PARTY_NOTICES.txt`；其中 LGPL 元件（FFmpeg、pystray）的原始碼，放在每個 Release 的 `third-party-sources.zip`。
