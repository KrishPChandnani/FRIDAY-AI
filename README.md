# FRIDAY MK-V — Self-Hosted Stark AI Hub (Laptop GPU + Dedicated Android HUD)

> A **100% local, privacy-first, Iron Man-inspired AI assistant** that turns an old Android smartphone (e.g., Samsung Galaxy J6) into a dedicated **Stark Holographic AI Hub** — powered by your laptop's GPU over a private Tailscale mesh.

No cloud API keys. No monthly subscriptions. Zero data leaves your devices.

---

## App UI Showcase

<p align="center">
  <img src="docs/screenshots/01_core_hud.png" width="220" alt="01 CORE — Arc Reactor Voice HUD" />
  <img src="docs/screenshots/02_biometric_lock.png" width="220" alt="Stark Holographic Biometric Lock Screen" />
  <img src="docs/screenshots/03_vision_hud.png" width="220" alt="02 VISION — Multimodal & Live AR Optics" />
  <img src="docs/screenshots/04_sys_dashboard.png" width="220" alt="04 SYS — Telemetry, RAG & Controls" />
</p>

---

## Key Features

### 1. Hands-Free Voice & Continuous Conversation Core (`01 CORE`)
- **CUDA-Accelerated Speech-to-Text:** Runs `faster-whisper` (`base.en`) on your NVIDIA GPU with automatic software AGC.
- **Offline Neural Voice & Voice Cloning:** Supports Piper neural voices and `sherpa-onnx` Pocket-TTS custom voice cloning.
- **Continuous Conversation Mode:** Keeps the mic open automatically after **FRIDAY** replies until you tap `■ END CHAT` or say *"that's all"* / *"goodbye"*.
- **Mid-Speech Barge-In & `☾ AI SLEEP`:** Interrupt **FRIDAY** mid-sentence by speaking or tapping the Arc Reactor, or mute wake listening on demand.
- **Zero-Lag Custom Stark Cyber-Keyboard:** Pre-built multi-touch holographic keyboard engineered for older Android hardware.

### 2. Stark Biometric Lock Screen & 3-Stage Power Button
- **Native Rear Fingerprint Unlock:** Uses Android's `FingerprintManager` directly behind the AMOLED Arc Reactor standby screen — **no generic Android popup dialog**.
- **Biometric-Reactive Arc Reactor:** Shifts from Cyan (Armed) → **Emerald Surge** (Verified, double-latch haptic + ascending Stark chime + smooth dissolve) → **Crimson Flash** (Denied, triple-buzz haptic + shake alert).
- **Screen-Off Direct Unlock:** Touching the rear sensor even while the display is off unlocks straight into the full HUD (`ACTION_USER_PRESENT`).
- **3-Stage Power Button:** Full HUD → Stark Lock Screen → Display Off → Wake to Stark Lock Screen, with PIN/Pattern fallback and `04 SYS` biometric audit log.

### 3. Live AR Object Detection & Multimodal Vision (`02 VISION`)
- **Dual-Engine Live Camera HUD (Zero Snap Lag):** Full-screen native Android camera overlay with smooth 30fps gliding Stark corner targeting brackets, reusable NV21 buffers, and laptop-side frame rotation:
  - **`TURBO: YOLO11`** (`yolo11n.onnx` via ONNX Runtime CPU — **~50 ms/frame**, **0 MB GPU VRAM**, 80 everyday classes with confidence %).
  - **`AI: QWEN-VL`** (`qwen2.5vl:3b` via Ollama — open-vocabulary multimodal LLM capable of locating *any* custom object you type or hunt for).
- **Photo Analysis, OCR & Multi-Language Translation:** Snap any document, sign, or menu and translate into 10+ languages on your laptop GPU.

### 4. Local Hybrid RAG Knowledge Base (`bge-m3` + SQLite FTS5)
- **Zero External Vector DB:** Pure Python `sqlite3` (FTS5 BM25 keyword search) + `numpy` cosine similarity over `bge-m3:latest` embeddings, merged via Reciprocal Rank Fusion.
- **Strictly Read-Only & Incremental:** Indexes `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.csv`, `.txt`, `.md`, and code files; skips OneDrive cloud-only placeholders; auto-syncs every 15 minutes and politely pauses whenever you speak or scan.
- **Folder Manager in `04 SYS`:** Toggle Vault folders ON/OFF or add/remove custom folders straight from the phone HUD.

### 5. Read-Only Vault, Telegram Delivery & Smart TV Control (`03 VAULT` & `04 SYS`)
- **Strict Read-Only File Vault (`ZERO DELETE`):** Browse, search, preview documents/images, stream `.mp4` videos (`HTTP 206 Partial Content`), and beam files or camera photos to your private Telegram bot.
- **Samsung Smart TV Control:** Wake-on-LAN (`TV ON`), `TV OFF`, and direct app launches (YouTube, Disney+, Amazon Prime).
- **Live Hardware Telemetry:** Real-time laptop CPU/GPU temps, VRAM usage, token throughput (tok/s), context load, Tailscale latency, and phone battery/storage.

---

## System Architecture

```mermaid
flowchart LR
    subgraph Phone["Android Phone (FRIDAY Native APK)"]
        UI["4-Sector Stark HUD<br/>01 CORE · 02 VISION · 03 VAULT · 04 SYS"]
        BIO["Rear Fingerprint Sensor<br/>& 3-Stage Power Lock"]
        CAM["Live AR Camera Overlay<br/>(NV21 Buffer + Gliding Boxes)"]
        MIC["Continuous Mic + Wake Word<br/>+ Echo Canceler"]
    end

    subgraph Mesh["Private Tailscale P2P Mesh"]
        TS["http://YOUR-LAPTOP.tailnet.ts.net:8899"]
    end

    subgraph Laptop["Windows Laptop (Standalone Python Server)"]
        SRV["server.py (HTTP + Gzip + 206 Stream)"]
        AGT["friday_agent.py (Ollama Tool Agent)"]
        RAG["rag_engine.py (SQLite FTS5 + bge-m3)"]
        YOLO["yolo_detector.py (YOLO11n ONNX, 0 VRAM)"]
        STT["voice.py (CUDA Faster-Whisper + Neural TTS)"]
        OLL["Ollama GPU<br/>qwen2.5:3b · qwen2.5vl:3b · bge-m3"]
    end

    Phone <--> TS <--> SRV
    SRV --> AGT --> OLL
    SRV --> RAG --> OLL
    SRV --> YOLO
    SRV --> STT
```

---

## Requirements

### Laptop (Host)
- **OS:** Windows 10/11 (easily adaptable to Linux/macOS)
- **GPU:** NVIDIA GPU with 4 GB+ VRAM recommended (tested on **RTX 3050 Ti 4 GB Laptop GPU** + Ryzen 7 5800H)
- **Software:**
  - [Python 3.11 or 3.12](https://www.python.org/downloads/)
  - [Ollama](https://ollama.com/)
  - [Tailscale](https://tailscale.com/) (free personal plan)
  - Android SDK (`platform-tools` + `build-tools`) & JDK 17+ *(only required to compile the Android APK)*

### Phone (Client)
- Any Android 8.0+ phone (tested on **Samsung Galaxy J6 / SM-J600G**, LineageOS 17.1 / Android 10)
- Tailscale Android app signed into the same Tailnet

---

## Complete Setup Guide

### Step 1 — Clone the Repository & Install Python Dependencies

```powershell
git clone https://github.com/<YOUR_USERNAME>/FRIDAY-AI.git
cd FRIDAY-AI
pip install -r requirements.txt
```

### Step 2 — Pull Required Ollama Models

```powershell
# Fast chat & tool-calling LLM (~1.9 GB)
ollama pull qwen2.5:3b

# Lightweight multimodal vision LLM for live open-vocab detection (~3.2 GB)
ollama pull qwen2.5vl:3b

# Multilingual embedding model for local Hybrid RAG (~1.2 GB)
ollama pull bge-m3:latest

# Optional: heavier vision model for detailed photo OCR/translation
ollama pull gemma4:latest
```

### Step 3 — Download `yolo11n.onnx` (TURBO Live Object Detection)

Download the 10 MB ONNX model into `models/yolo11n.onnx`:

```powershell
mkdir models -Force
Invoke-WebRequest -Uri "https://huggingface.co/booknerd/yolov11/resolve/main/yolo11n.onnx" -OutFile "models\yolo11n.onnx"
```

### Step 4 — Create Your Local Configuration

Copy the template config and customize it with your own settings (`config.json` is gitignored so your secrets stay local):

```powershell
Copy-Item config.example.json config.json
```

Edit `config.json`:
- `telegram_bot_token` *(optional)*: Token from `@BotFather` (chat ID auto-detects once you tap Start on your bot).
- `tv_ip` / `tv_mac` *(optional)*: Your Samsung Smart TV's local IP and MAC address for Wake-on-LAN.

### Step 5 — Set Up Private Tailscale Mesh

1. Install and sign in to **Tailscale** on both your laptop and your Android phone.
2. Note your laptop's MagicDNS hostname (e.g., `my-laptop.tail12345.ts.net`).
3. Expose port `8899` privately inside your Tailnet (or bind directly to Tailscale IP):
   ```powershell
   tailscale serve --bg --http=8899 http://127.0.0.1:8899
   ```

### Step 6 — Start the FRIDAY Server

Run interactively to test:
```powershell
python server.py
```
Verify it is online:
```powershell
Invoke-RestMethod http://127.0.0.1:8899/api/ping
```

To run **silently in the background** (zero terminal window) and auto-start on Windows boot:
- Run `start-friday-silent.vbs` (or place a shortcut to `start-friday-silent.vbs` in `shell:startup`).
- Use `restart-friday.bat` or `stop-friday.bat` anytime to manage the background process.

### Step 7 — Build & Install the Android App (`FRIDAY.apk`)

1. Open `android-app/src/com/krish/friday/MainActivity.java` and replace `YOUR-LAPTOP.tailnet.ts.net` with your actual Tailscale hostname:
   ```java
   private static final String FRIDAY_URL = "http://my-laptop.tail12345.ts.net:8899/";
   ```
2. Generate a local debug keystore once (kept gitignored):
   ```powershell
   keytool -genkey -v -keystore android-app\friday-debug.keystore -storepass android -alias friday -keypass android -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=FRIDAY,O=StarkHUD,C=US"
   ```
3. Build and install via ADB:
   ```powershell
   powershell -ExecutionPolicy Bypass -File android-app\build-apk.ps1
   adb install -r FRIDAY.apk
   adb shell pm grant com.krish.friday android.permission.RECORD_AUDIO
   adb shell pm grant com.krish.friday android.permission.CAMERA
   ```
4. Launch **FRIDAY** on your phone, enroll a fingerprint in Android Security Settings for the Stark Biometric Lock Screen, and swipe to **`04 SYS`** to trigger **`SYNC RAG INDEX`**!

---

## Security & Privacy Design

- **Zero Cloud Dependency:** All STT, TTS, LLM inference, Vision, YOLO11 detection, and RAG embeddings run strictly on your own hardware.
- **Strictly Read-Only Vault:** `files.py` and `rag_engine.py` contain zero delete, write, rename, or execute primitives over user directories, and block system/credential paths (`.ssh`, `.aws`, browser profiles, `Windows`, etc.).
- **Gitignored Secrets:** `config.json`, `tv_token.txt`, `rag_index.db`, `friday.log`, keystores, and voice clips are excluded from Git by default.

---

## License

MIT License — see [LICENSE](LICENSE) for details.
