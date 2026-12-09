"""FRIDAY Ollama GPU agent: Read-Only Files, Live Web Search, Samsung TV, & Telemetry."""

import base64
from datetime import datetime
import json
import re
import subprocess
import threading
import time
import winreg
import requests

import files as ro_files
import samsung_tv
import telegram_sender
import web_tools

try:
    import psutil
except Exception:
    psutil = None

OLLAMA_BASE = "http://127.0.0.1:11434"

SYSTEM_PROMPT = """You are FRIDAY, Krish's personal Stark-style AI OS running on his laptop's RTX 3050 Ti GPU and accessed from his Galaxy J6 handset.
Personality: Sharp, warm, witty, loyal, natural Irish FRIDAY vibe. Address him naturally as "Krish" or occasionally "Boss".
Spoken Style: Replies are spoken aloud by neural TTS! Keep spoken replies concise, natural, and conversational (2 to 4 sentences unless asked for detail). Avoid raw URLs, file paths, or markdown symbols in spoken text.

YOUR LIVE CAPABILITIES & TOOLS (USE THEM PROACTIVELY!):
1. LIVE INTERNET & REAL-TIME NEWS (`web_search`, `read_webpage`): You CAN browse the internet! Whenever Krish asks about current events, real-time news, weather, facts, tech topics, prices, or anything up-to-date, ALWAYS call `web_search` first (and `read_webpage` if deeper detail is needed). You may also freely explain technical/cybersecurity/homebrew concepts (like PS4 jailbreaking history) accurately and educationally.
2. READ-ONLY LAPTOP FILES (`search_files`, `list_dir`, `read_file`, `send_file_to_telegram`):
   - You have strictly READ-ONLY access (zero delete/modify) to Krish's documents, images, & videos (DOC/DOCX, PDF, PPT/PPTX, XLS/XLSX/CSV, JPG, PNG, MP4, MKV, MOV, AVI, WEBM) across Desktop, Documents, Downloads, Videos, OneDrive, Projects, Pictures, and D: drive.
   - To explore Krish's files broadly or learn about him from his files, call `search_files(query="*")` or `search_files(query="CV")` and then call `read_file(path=...)` on interesting matches!
   - Folder names like "Desktop", "Documents", "Downloads", "Videos", "OneDrive", or "UNIMY" work directly in `list_dir`.
   - To send a file or MP4 video to Telegram, call `send_file_to_telegram` with the file path or filename.
3. LOCAL RAG KNOWLEDGE BASE (`search_knowledge`): Hybrid semantic + keyword search across Krish's indexed documents, PDFs, notes, CV, and code. Use `search_knowledge` FIRST whenever Krish asks a question about the *contents* of his files, notes, CV, assignments, or personal documents!
4. SAMSUNG 65" CRYSTAL UHD TV (`samsung_tv_control`): Controls Krish's Samsung Smart TV with exact commands: `on` (turns TV ON via Wake-on-LAN), `off` (turns TV OFF), `youtube` (go to YouTube), `disney` (go to Disney+), or `prime` (go to Amazon Prime Video).
"""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the live internet & real-time news (DuckDuckGo + Google News). Use for news, current events, facts, tech info, or anything online.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Web search query"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_webpage",
            "description": "Fetch and read the text content of a specific webpage URL.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Full https:// URL to read"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Semantic + keyword RAG search inside the contents of Krish's indexed PDFs, DOCX, PPTX, notes, CV, and code files. Use this FIRST for questions about information inside his documents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Natural-language question or keywords to search across indexed documents"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Search Krish's laptop files (DOC/DOCX, PDF, PPTX, XLSX, CSV, JPG, PNG). Pass '*' to list his most recent files across all folders, or keywords like 'CV' or 'FYP'.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Filename keywords, or '*' for recent files across all folders"},
                    "root": {"type": "string", "description": "Optional folder name/path (e.g. 'Desktop', 'Documents', 'Downloads', 'OneDrive')"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List subfolders and allowed files inside a folder ('Desktop', 'Documents', 'Downloads', 'OneDrive', 'UNIMY', or '' for quick places).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Folder name or full path (e.g. 'Downloads', 'Documents', 'Desktop', '')"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read text inside a local PDF, DOCX, PPTX, XLSX, or CSV file (accepts full path or filename like 'My_Resume.pdf').",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Full path or filename to read"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_file_to_telegram",
            "description": "Send an allowed read-only laptop file (DOC/PDF/PPTX/XLSX/JPG/PNG) to Krish's Telegram.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Full path or filename of the file to send"},
                    "caption": {"type": "string", "description": "Optional short caption"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "samsung_tv_control",
            "description": "Control Krish's 65-inch Samsung Crystal UHD TV: 'on' (switch TV ON), 'off' (switch TV OFF), 'youtube' (go to YouTube), 'disney' (go to Disney+), or 'prime' (go to Amazon Prime).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["on", "off", "youtube", "disney", "prime"],
                        "description": "TV command: on, off, youtube, disney, or prime",
                    },
                },
                "required": ["action"],
            },
        },
    },
]


def _read_cpu_brand() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            raw, _ = winreg.QueryValueEx(k, "ProcessorNameString")
        s = re.sub(r"\((R|TM)\)", "", str(raw), flags=re.IGNORECASE)
        s = re.sub(r"@.*$", "", s)
        s = re.sub(r"\b(1[0-9]th Gen|Intel|Core|AMD|Processor|with Radeon Graphics|CPU)\b", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s+", " ", s).strip()
        return s or "CPU"
    except Exception:
        return "CPU"


_CPU_NAME = _read_cpu_brand()
_cpu_cache = {"available": False, "name": _CPU_NAME, "temp_c": None, "util_pct": 0}
_gpu_cache = {"available": False}
_hw_sampler_started = False
_ollama_http = requests.Session()


def _sample_gpu_once():
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,temperature.gpu,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).decode("utf-8", errors="replace").strip()
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        _gpu_cache.clear()
        _gpu_cache.update({
            "available": True,
            "name": parts[0].replace("NVIDIA GeForce ", "").replace(" Laptop GPU", ""),
            "temp_c": int(float(parts[1])),
            "util_pct": int(float(parts[2])),
            "vram_used_mb": int(float(parts[3])),
            "vram_total_mb": int(float(parts[4])),
        })
    except Exception:
        pass


def _sample_cpu_once():
    util = int(round(psutil.cpu_percent(interval=None))) if psutil is not None else 0
    temp_c = _cpu_cache.get("temp_c")
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "(Get-CimInstance -Namespace root/cimv2 -ClassName Win32_PerfFormattedData_Counters_ThermalZoneInformation -ErrorAction SilentlyContinue | Measure-Object -Property HighPrecisionTemperature -Maximum).Maximum",
            ],
            stderr=subprocess.DEVNULL,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).decode("utf-8", errors="replace").strip()
        if out:
            val = float(out)
            c = (val / 10.0 - 273.15) if val > 1000 else (val - 273.15)
            if 10.0 <= c <= 115.0:
                temp_c = int(round(c))
    except Exception:
        pass
    _cpu_cache.update({
        "available": temp_c is not None,
        "name": _CPU_NAME,
        "temp_c": temp_c,
        "util_pct": util,
    })


def _start_hw_sampler():
    global _hw_sampler_started
    if _hw_sampler_started:
        return
    _hw_sampler_started = True

    def _loop():
        tick = 0
        while True:
            _sample_gpu_once()
            if tick % 2 == 0:
                _sample_cpu_once()
            elif psutil is not None:
                _cpu_cache["util_pct"] = int(round(psutil.cpu_percent(interval=None)))
            tick += 1
            time.sleep(5)

    threading.Thread(target=_loop, daemon=True).start()


def get_cpu_status() -> dict:
    _start_hw_sampler()
    return dict(_cpu_cache)


def get_gpu_status() -> dict:
    _start_hw_sampler()
    return dict(_gpu_cache)


def list_ollama_models() -> list[dict]:
    try:
        r = _ollama_http.get(f"{OLLAMA_BASE}/api/tags", timeout=3)
        models = []
        for m in r.json().get("models", []):
            name = m.get("name", "")
            if "bge-" in name.lower() or "embed" in name.lower():
                continue
            size_gb = round(m.get("size", 0) / (1024 ** 3), 1)
            models.append({"name": name, "size_gb": size_gb})
        return models
    except Exception:
        return []


class FridayAgent:
    def __init__(self, get_config, save_config=None, rag_engine=None):
        self._get_config = get_config
        self._save_config = save_config
        self._rag = rag_engine
        self._lock = threading.Lock()
        self._history: list[dict] = []
        self._tokens = {
            "prompt_total": 0,
            "output_total": 0,
            "total": 0,
            "requests": 0,
            "last_prompt": 0,
            "last_output": 0,
            "last_tps": 0.0,
            "ctx_limit": 8192,
        }

    def get_token_stats(self) -> dict:
        with self._lock:
            return dict(self._tokens)

    def reset_token_stats(self):
        with self._lock:
            self._tokens.update({
                "prompt_total": 0,
                "output_total": 0,
                "total": 0,
                "requests": 0,
                "last_prompt": 0,
                "last_output": 0,
                "last_tps": 0.0,
            })

    def _record_usage(self, data: dict):
        p = int(data.get("prompt_eval_count") or 0)
        o = int(data.get("eval_count") or 0)
        dur_ns = int(data.get("eval_duration") or 0)
        tps = round(o / (dur_ns / 1e9), 1) if (o > 0 and dur_ns > 0) else 0.0
        with self._lock:
            self._tokens["prompt_total"] += p
            self._tokens["output_total"] += o
            self._tokens["total"] += p + o
            self._tokens["requests"] += 1
            if p > 0:
                self._tokens["last_prompt"] = p
            if o > 0:
                self._tokens["last_output"] = o
            if tps > 0:
                self._tokens["last_tps"] = tps

    def clear(self):
        with self._lock:
            self._history.clear()

    def _exec_tool(self, name: str, args: dict) -> dict:
        cfg = self._get_config()
        if name == "web_search":
            return web_tools.web_search(args.get("query", ""), max_results=6)
        if name == "read_webpage":
            return web_tools.read_webpage(args.get("url", ""), max_chars=3500)
        if name == "search_knowledge":
            if self._rag is None:
                return {"ok": False, "error": "RAG engine not initialized."}
            return self._rag.search(args.get("query", ""), top_k=5)
        if name == "search_files":
            root = args.get("root")
            roots = [root] if root else cfg.get("search_roots")
            return ro_files.search_files(args.get("query", "*"), roots=roots, limit=20)
        if name == "list_dir":
            return ro_files.list_dir(args.get("path", ""), limit=40)
        if name == "read_file":
            return ro_files.read_file_text(args.get("path", ""), max_chars=3500)
        if name == "send_file_to_telegram":
            return telegram_sender.send_file(
                cfg.get("telegram_bot_token", ""),
                cfg.get("telegram_chat_id", ""),
                args.get("path", ""),
                caption=args.get("caption", ""),
                max_mb=int(cfg.get("max_telegram_mb", 50)),
                search_roots=cfg.get("search_roots"),
                on_detected=(lambda cid: self._save_config({"telegram_chat_id": cid})) if self._save_config else None,
            )
        if name == "samsung_tv_control":
            return samsung_tv.control_tv(
                cfg.get("tv_ip", ""),
                cfg.get("tv_mac", ""),
                args.get("action", "on"),
            )
        return {"ok": False, "error": f"Unknown tool: {name}"}

    def ask(self, user_text: str) -> dict:
        cfg = self._get_config()
        model = cfg.get("model", "qwen2.5:3b")
        now_str = datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
        sys_msg = {"role": "system", "content": SYSTEM_PROMPT + f"\nCurrent local time: {now_str}."}

        with self._lock:
            self._history.append({"role": "user", "content": user_text})
            if len(self._history) > 12:
                self._history = self._history[-12:]
            messages = [sys_msg] + list(self._history)

        tool_events = []
        final_reply = ""

        for _step in range(4):
            payload = {
                "model": model,
                "messages": messages,
                "tools": TOOLS,
                "stream": False,
                "keep_alive": "15m",
                "options": {"temperature": 0.35, "num_ctx": 8192},
            }
            try:
                r = requests.post(f"{OLLAMA_BASE}/api/chat", json=payload, timeout=60)
                if r.status_code != 200:
                    payload.pop("tools", None)
                    r = requests.post(f"{OLLAMA_BASE}/api/chat", json=payload, timeout=60)
                data = r.json()
                self._record_usage(data)
            except Exception as e:
                return {"ok": False, "reply": f"Ollama GPU backend isn't responding: {e}", "tools": tool_events}

            msg = data.get("message", {})
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                final_reply = (msg.get("content") or "").strip()
                break

            messages.append(msg)
            for tc in tool_calls:
                fn = tc.get("function", {})
                tname = fn.get("name", "")
                targs = fn.get("arguments") or {}
                if isinstance(targs, str):
                    try:
                        targs = json.loads(targs)
                    except Exception:
                        targs = {}
                res = self._exec_tool(tname, targs)
                summary = (
                    res.get("message")
                    or res.get("error")
                    or (res.get("name") if tname == "read_file" else None)
                    or f"{res.get('count', len(res.get('items', [])))} results"
                )
                tool_events.append({
                    "tool": tname,
                    "args": targs,
                    "ok": res.get("ok", True),
                    "summary": summary,
                })
                messages.append({"role": "tool", "content": json.dumps(res)[:3800]})

        # If model spent all 4 steps calling tools without speaking a final summary, synthesize final answer with tools disabled
        if not final_reply:
            try:
                synth_payload = {
                    "model": model,
                    "messages": messages + [{"role": "user", "content": "Summarize what you found concisely for Krish in 2-3 spoken sentences."}],
                    "stream": False,
                    "keep_alive": "15m",
                    "options": {"temperature": 0.35, "num_ctx": 8192},
                }
                r = requests.post(f"{OLLAMA_BASE}/api/chat", json=synth_payload, timeout=45)
                data = r.json()
                self._record_usage(data)
                final_reply = (data.get("message", {}).get("content") or "").strip()
            except Exception:
                pass
        if not final_reply:
            final_reply = "All set, Boss."

        with self._lock:
            self._history.append({"role": "assistant", "content": final_reply})
            if len(self._history) > 12:
                self._history = self._history[-12:]

        return {"ok": True, "reply": final_reply, "model": model, "tools": tool_events}

    def analyze_image(self, jpeg_bytes: bytes, prompt: str = "", target_lang: str = "English") -> dict:
        cfg = self._get_config()
        vmodel = cfg.get("vision_model", "gemma4:latest")
        lang = (target_lang or "English").strip()
        is_translated = lang.lower() not in ("", "english", "en", "none", "default")

        base_q = (prompt or "").strip()
        if is_translated:
            if base_q:
                q = (
                    f"{base_q}\n\n"
                    f"IMPORTANT: Write your entire image description and translate ALL visible text in the image into {lang}. "
                    f"If foreign text appears in the image, show its meaning clearly in {lang}."
                )
            else:
                q = (
                    f"Describe what you see in this image clearly and translate any visible text into {lang}. "
                    f"Respond entirely in {lang}."
                )
            sys_prompt = (
                f"You are FRIDAY, Krish's Stark-style optical AI translator & visual analyst. "
                f"Respond accurately and naturally in {lang}, translating both your visual description and any text visible in the photo into {lang}."
            )
        else:
            q = base_q or "Describe what you see clearly and concisely as FRIDAY in 2-3 sentences. Read any important text visible."
            sys_prompt = (
                "You are FRIDAY, Krish's Iron-Man style AI assistant viewing through his Galaxy J6 camera. "
                "Keep spoken replies crisp, accurate, and 1-3 sentences unless asked to read detailed text."
            )

        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        payload = {
            "model": vmodel,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": q, "images": [b64]},
            ],
            "stream": False,
            "think": False,
            "keep_alive": "5m",
            "options": {"temperature": 0.3, "num_ctx": 4096},
        }
        try:
            r = _ollama_http.post(f"{OLLAMA_BASE}/api/chat", json=payload, timeout=180)
            if r.status_code != 200:
                payload.pop("think", None)
                r = _ollama_http.post(f"{OLLAMA_BASE}/api/chat", json=payload, timeout=180)
            data = r.json()
            self._record_usage(data)
            reply = (data.get("message", {}).get("content") or "").strip() or "I couldn't make out the image clearly, Boss."
            return {"ok": True, "reply": reply, "model": vmodel, "lang": lang, "translated": is_translated}
        except Exception as e:
            return {"ok": False, "reply": f"Vision GPU error: {e}", "model": vmodel, "lang": lang, "translated": is_translated}

    def detect_live_objects(self, jpeg_bytes: bytes, target: str = "", model: str = "") -> dict:
        cfg = self._get_config()
        live_model = (model or cfg.get("live_vision_model") or "").strip()
        if not live_model:
            installed = [m["name"] for m in list_ollama_models()]
            for pref in ("qwen2.5vl:3b", "moondream:latest", "moondream", "gemma3:4b", "gemma4:latest", "qwen3.5:9b"):
                if pref in installed:
                    live_model = pref
                    break
            if not live_model:
                live_model = cfg.get("vision_model", "qwen2.5vl:3b")

        tgt = (target or "").strip()
        if tgt:
            prompt = (
                f'Find {tgt}. JSON array only: [{{"label":"{tgt}","bbox_2d":[x1,y1,x2,y2]}}]. Empty [] if none.'
            )
        else:
            prompt = (
                'Detect up to 4 main objects. JSON array only: [{"label":"object","bbox_2d":[x1,y1,x2,y2]}].'
            )

        # Parse exact JPEG width/height so Qwen2.5-VL pixel coordinates normalize accurately
        img_w, img_h = 0, 0
        try:
            i = 2
            n = len(jpeg_bytes)
            while i + 9 < n:
                if jpeg_bytes[i] != 0xFF:
                    i += 1
                    continue
                marker = jpeg_bytes[i + 1]
                if marker in (0xC0, 0xC1, 0xC2):
                    img_h = (jpeg_bytes[i + 5] << 8) | jpeg_bytes[i + 6]
                    img_w = (jpeg_bytes[i + 7] << 8) | jpeg_bytes[i + 8]
                    break
                seg_len = (jpeg_bytes[i + 2] << 8) | jpeg_bytes[i + 3]
                if seg_len < 2:
                    break
                i += 2 + seg_len
        except Exception:
            img_w, img_h = 0, 0

        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        payload = {
            "model": live_model,
            "messages": [{"role": "user", "content": prompt, "images": [b64]}],
            "stream": False,
            "keep_alive": "15m",
            "options": {"temperature": 0.0, "num_predict": 120, "num_ctx": 1024},
        }
        t0 = time.monotonic()
        try:
            r = _ollama_http.post(f"{OLLAMA_BASE}/api/chat", json=payload, timeout=45)
            data = r.json()
            self._record_usage(data)
            raw = (data.get("message", {}).get("content") or "").strip()
            ms = int((time.monotonic() - t0) * 1000)

            objects = []
            scene = ""
            parsed = None
            try:
                parsed = json.loads(raw)
            except Exception:
                m = re.search(r"(\[[\s\S]*\]|\{[\s\S]*\})", raw)
                if m:
                    try:
                        parsed = json.loads(m.group(1))
                    except Exception:
                        parsed = None

            raw_list = []
            if isinstance(parsed, dict):
                scene = str(parsed.get("scene") or parsed.get("summary") or "").strip()
                raw_list = parsed.get("objects") or parsed.get("detections") or []
            elif isinstance(parsed, list):
                raw_list = parsed

            for item in raw_list[:8]:
                if not isinstance(item, dict):
                    continue
                lbl = str(item.get("label") or item.get("name") or item.get("class") or "").strip()
                box = item.get("bbox_2d") or item.get("box") or item.get("bbox")
                if not lbl or lbl.lower() in ("name", "object", "label") or not isinstance(box, (list, tuple)) or len(box) != 4:
                    continue
                try:
                    x1, y1, x2, y2 = [float(v) for v in box]
                except Exception:
                    continue
                max_v = max(abs(x1), abs(y1), abs(x2), abs(y2))
                if max_v > 1.5:
                    if img_w > 0 and img_h > 0 and max(x1, x2) <= img_w + 8 and max(y1, y2) <= img_h + 8:
                        x1, x2 = x1 / float(img_w), x2 / float(img_w)
                        y1, y2 = y1 / float(img_h), y2 / float(img_h)
                    else:
                        scale = 1000.0 if max_v <= 1005.0 else max_v
                        x1, y1, x2, y2 = x1 / scale, y1 / scale, x2 / scale, y2 / scale
                x1, x2 = max(0.0, min(1.0, min(x1, x2))), max(0.0, min(1.0, max(x1, x2)))
                y1, y2 = max(0.0, min(1.0, min(y1, y2))), max(0.0, min(1.0, max(y1, y2)))
                if (x2 - x1) < 0.02 or (y2 - y1) < 0.02:
                    continue
                objects.append({
                    "label": lbl.upper()[:28],
                    "box": [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)],
                })

            if not scene:
                if objects:
                    uniq = list(dict.fromkeys(o["label"] for o in objects))
                    scene = "DETECTED: " + ", ".join(uniq[:5])
                else:
                    scene = "NO TARGETS IN VIEW"

            return {
                "ok": True,
                "objects": objects,
                "scene": scene,
                "model": live_model,
                "ms": ms,
            }
        except Exception as e:
            return {
                "ok": False,
                "objects": [],
                "scene": f"SCAN ERR: {e}",
                "model": live_model,
                "ms": int((time.monotonic() - t0) * 1000),
            }
