"""FRIDAY Voice AI + Read-Only File Server + Telegram Delivery."""

from collections import OrderedDict
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import files as ro_files
from friday_agent import FridayAgent, get_cpu_status, get_gpu_status, list_ollama_models
import samsung_tv
import telegram_sender
from voice import VoiceEngine, extract_wake_command, list_voice_presets
from rag_engine import RagEngine
from yolo_detector import Yolo11Detector

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
CONFIG_FILE = BASE_DIR / "config.json"
HOST = "127.0.0.1"
PORT = 8899

_cfg_lock = threading.Lock()
_audio_lock = threading.Lock()
_audio_cache: OrderedDict[str, bytes] = OrderedDict()
_static_gz_cache: dict[str, tuple[float, bytes, bytes]] = {}


def load_config() -> dict:
    with _cfg_lock:
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {
                "model": "qwen2.5:3b",
                "voice": "en-IE-EmilyNeural",
                "voice_rate": "+4%",
                "whisper_model": "base.en",
                "telegram_bot_token": "",
                "telegram_chat_id": "",
                "max_telegram_mb": 50,
            }


def save_config(updates: dict) -> dict:
    with _cfg_lock:
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
        allowed = {"model", "vision_model", "voice", "voice_rate", "telegram_bot_token", "telegram_chat_id", "max_telegram_mb", "tv_ip", "tv_mac", "tv_name"}
        for k, v in updates.items():
            if k in allowed:
                if k == "telegram_chat_id":
                    sval = str(v or "").strip()
                    cfg[k] = sval if (not sval or telegram_sender.is_valid_chat_id(sval)) else ""
                else:
                    cfg[k] = v
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        return cfg


_bot_username_cache: dict[str, str] = {}


def get_cached_bot_username(token: str) -> str:
    tok = (token or "").strip()
    if not tok:
        return ""
    if tok in _bot_username_cache:
        return _bot_username_cache[tok]
    info = telegram_sender.get_bot_info(tok)
    uname = info.get("username", "") if info.get("ok") else ""
    if uname:
        _bot_username_cache[tok] = uname
    return uname


def put_audio(wav_bytes: bytes) -> str:
    if not wav_bytes:
        return ""
    aid = uuid.uuid4().hex[:12]
    with _audio_lock:
        _audio_cache[aid] = wav_bytes
        while len(_audio_cache) > 20:
            _audio_cache.popitem(last=False)
    return f"/api/audio/{aid}.wav"


_wake_ack_cache: dict[str, bytes] = {}
_wake_window_until: float = 0.0
_END_CONV_RE = re.compile(
    r"(?:^(?:thanks|thank you|bye|goodbye|good bye|stop|done|cancel|never\s*mind)(?:\s+friday)?[.!?]*$"
    r"|\b(?:that'?s all|that\s+is\s+all|stop listening|end conversation|end chat|goodbye|good bye|bye bye|see you later|go to sleep|sleep now|shut up|never\s*mind|no thanks|nothing else|i'?m done|we'?re done)\b)",
    flags=re.IGNORECASE,
)


def is_end_conversation(text: str) -> bool:
    s = (text or "").strip(" ,.-!?")
    return bool(s and _END_CONV_RE.search(s))


def get_wake_ack_audio(vid: str) -> str:
    if not vid or vid == "mute":
        return ""
    if vid not in _wake_ack_cache:
        try:
            _wake_ack_cache[vid] = voice_engine.synthesize_wav("Yes, Boss?", vid)
        except Exception:
            return ""
    return put_audio(_wake_ack_cache.get(vid, b""))


voice_engine = VoiceEngine(load_config().get("whisper_model", "base.en"))
rag_engine = RagEngine(BASE_DIR / "rag_index.db", load_config, save_config)
agent = FridayAgent(load_config, save_config, rag_engine=rag_engine)
yolo_detector = Yolo11Detector(BASE_DIR / "models" / "yolo11n.onnx")


class FridayHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        ln = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(ln) if ln > 0 else b"{}"
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/ping":
            return self._send_json({"ok": True, "t": time.time()})

        if path == "/api/status":
            cfg = load_config()
            tok = cfg.get("telegram_bot_token", "")
            cid = cfg.get("telegram_chat_id", "")
            valid_cid = telegram_sender.is_valid_chat_id(cid)
            return self._send_json({
                "ok": True,
                "name": "FRIDAY",
                "hostname": os.environ.get("COMPUTERNAME", "PC"),
                "model": cfg.get("model", "qwen2.5:3b"),
                "vision_model": cfg.get("vision_model", "gemma4:latest"),
                "voice": cfg.get("voice", "mcu-tipperary"),
                "stt_device": voice_engine.device,
                "allowed_exts": sorted(ro_files.ALLOWED_EXTS),
                "telegram_configured": bool(tok and valid_cid),
                "telegram_has_token": bool(tok),
                "telegram_bot_username": get_cached_bot_username(tok) if tok else "",
                "telegram_chat_id": cid if valid_cid else "",
                "cpu": get_cpu_status(),
                "gpu": get_gpu_status(),
                "tokens": agent.get_token_stats(),
                "tv": {
                    "ip": cfg.get("tv_ip", ""),
                    "mac": cfg.get("tv_mac", ""),
                    "name": cfg.get("tv_name", "Samsung Smart TV"),
                },
                "ts": int(time.time()),
            })

        if path == "/api/models":
            cfg = load_config()
            return self._send_json({
                "ok": True,
                "current": cfg.get("model"),
                "models": list_ollama_models(),
                "voices": list_voice_presets(),
            })

        if path == "/api/rag/status":
            return self._send_json(rag_engine.get_status())

        if path == "/api/files/list":
            p = qs.get("path", [""])[0]
            return self._send_json(ro_files.list_dir(p))

        if path == "/api/files/search":
            q = qs.get("q", [""])[0]
            root = qs.get("root", [""])[0]
            cfg = load_config()
            roots = [root] if root else cfg.get("search_roots")
            return self._send_json(ro_files.search_files(q, roots=roots))

        if path == "/api/files/read":
            p = qs.get("path", [""])[0]
            return self._send_json(ro_files.read_file_text(p))

        if path == "/api/files/stream":
            raw_p = qs.get("path", [""])[0]
            fp_media = ro_files.normalize_path(raw_p)
            if ro_files.is_blocked(fp_media) or not fp_media.is_file() or not ro_files.is_allowed_file(fp_media):
                self.send_error(403, "Forbidden or unsupported media file")
                return
            ext = fp_media.suffix.lower()
            mime = {
                ".mp4": "video/mp4",
                ".m4v": "video/mp4",
                ".webm": "video/webm",
                ".mov": "video/quicktime",
                ".mkv": "video/x-matroska",
                ".avi": "video/x-msvideo",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".png": "image/png",
                ".pdf": "application/pdf",
            }.get(ext, "application/octet-stream")
            file_size = fp_media.stat().st_size
            range_hdr = self.headers.get("Range", "")
            start, end = 0, file_size - 1
            status_code = 200
            if range_hdr.startswith("bytes=") and file_size > 0:
                m_rng = re.match(r"bytes=(\d*)-(\d*)", range_hdr)
                if m_rng:
                    if m_rng.group(1):
                        start = min(int(m_rng.group(1)), file_size - 1)
                    if m_rng.group(2):
                        end = min(int(m_rng.group(2)), file_size - 1)
                    if start <= end:
                        status_code = 206
            length = max(0, end - start + 1) if file_size > 0 else 0
            try:
                self.send_response(status_code)
                self.send_header("Content-Type", mime)
                self.send_header("Accept-Ranges", "bytes")
                if status_code == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                with open(fp_media, "rb") as f_in:
                    f_in.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f_in.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            return

        if path.startswith("/api/audio/") and path.endswith(".wav"):
            aid = path[len("/api/audio/"):-4]
            with _audio_lock:
                wav_data = _audio_cache.get(aid)
            if not wav_data:
                self.send_error(404, "Audio expired")
                return
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav_data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(wav_data)
            return

        # Static UI
        if path in ("", "/"):
            path = "/index.html"
        fp = (STATIC_DIR / path.lstrip("/")).resolve()
        if not str(fp).startswith(str(STATIC_DIR.resolve())) or not fp.is_file():
            self.send_error(404, "Not found")
            return
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".woff2": "font/woff2",
            ".ttf": "font/ttf",
        }.get(fp.suffix.lower(), "application/octet-stream")
        fp_key = str(fp)
        mtime = fp.stat().st_mtime
        cached = _static_gz_cache.get(fp_key)
        if cached and cached[0] == mtime:
            raw_data, gz_data = cached[1], cached[2]
        else:
            raw_data = fp.read_bytes()
            gz_data = gzip.compress(raw_data, compresslevel=6) if fp.suffix.lower() in (".html", ".js", ".css", ".svg", ".json") else b""
            _static_gz_cache[fp_key] = (mtime, raw_data, gz_data)

        use_gz = bool(gz_data) and ("gzip" in (self.headers.get("Accept-Encoding") or "").lower())
        data = gz_data if use_gz else raw_data
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/vision":
            rag_engine.mark_user_activity(20.0)
            ln = int(self.headers.get("Content-Length", "0"))
            if ln <= 100 or ln > 15 * 1024 * 1024:
                return self._send_json({"ok": False, "error": "Invalid image upload"}, 400)
            jpeg = self.rfile.read(ln)
            prompt = qs.get("prompt", [""])[0]
            target_lang = qs.get("lang", ["English"])[0]
            send_tg = qs.get("send_tg", ["0"])[0] == "1"

            print(f"[VISION] Received {len(jpeg)} bytes, lang={target_lang!r}, prompt={prompt!r}", flush=True)
            t0 = time.monotonic()
            res = agent.analyze_image(jpeg, prompt=prompt, target_lang=target_lang)
            vis_ms = int((time.monotonic() - t0) * 1000)
            reply = res.get("reply", "")
            translated = bool(res.get("translated"))
            print(f"[VISION] ({vis_ms}ms) Reply: {reply}", flush=True)

            tg_res = None
            cfg = load_config()
            if send_tg:
                hdr = f"FRIDAY Vision ({target_lang}):\n" if translated else "FRIDAY Vision:\n"
                tg_res = telegram_sender.send_photo_bytes(
                    cfg.get("telegram_bot_token", ""),
                    cfg.get("telegram_chat_id", ""),
                    jpeg,
                    caption=f"{hdr}{reply}",
                    on_detected=lambda cid: save_config({"telegram_chat_id": cid}),
                )

            audio_url = ""
            if cfg.get("voice") and cfg.get("voice") != "mute":
                try:
                    spoken_txt = (
                        f"Optical translation to {target_lang} is ready on your HUD, Boss."
                        if translated
                        else reply
                    )
                    audio_url = put_audio(voice_engine.synthesize_wav(spoken_txt, cfg.get("voice", "friday-custom")))
                except Exception as e:
                    print(f"[TTS] Error: {e}", flush=True)

            return self._send_json({
                "ok": res.get("ok", True),
                "reply": reply,
                "lang": target_lang,
                "translated": translated,
                "model": res.get("model"),
                "vision_ms": vis_ms,
                "audio_url": audio_url,
                "telegram": tg_res,
            })

        if path == "/api/vision/live":
            rag_engine.mark_user_activity(15.0)
            ln = int(self.headers.get("Content-Length", "0"))
            if ln <= 100 or ln > 6 * 1024 * 1024:
                return self._send_json({"ok": False, "objects": [], "scene": "INVALID FRAME"}, 400)
            jpeg = self.rfile.read(ln)
            target = qs.get("target", [""])[0]
            engine = qs.get("engine", ["turbo"])[0].lower()
            model = qs.get("model", [""])[0]
            try:
                rot = int(qs.get("rot", ["0"])[0] or 0)
            except ValueError:
                rot = 0
            if engine == "turbo":
                res = yolo_detector.detect(jpeg, target=target, rotate=rot)
            else:
                if rot == 90:
                    try:
                        import io as _io
                        from PIL import Image as _Image
                        im = _Image.open(_io.BytesIO(jpeg)).convert("RGB").transpose(_Image.ROTATE_270)
                        im.thumbnail((320, 320))
                        buf = _io.BytesIO()
                        im.save(buf, format="JPEG", quality=70)
                        jpeg = buf.getvalue()
                    except Exception:
                        pass
                res = agent.detect_live_objects(jpeg, target=target, model=model)
            return self._send_json(res, 200 if res.get("ok") else 500)

        if path == "/api/vision/telegram":
            ln = int(self.headers.get("Content-Length", "0"))
            if ln <= 100 or ln > 15 * 1024 * 1024:
                return self._send_json({"ok": False, "error": "Invalid image upload"}, 400)
            jpeg = self.rfile.read(ln)
            caption = qs.get("caption", ["FRIDAY // Camera Capture"])[0]
            cfg = load_config()
            res = telegram_sender.send_photo_bytes(
                cfg.get("telegram_bot_token", ""),
                cfg.get("telegram_chat_id", ""),
                jpeg,
                caption=caption,
                on_detected=lambda cid: save_config({"telegram_chat_id": cid}),
            )
            return self._send_json(res, 200 if res.get("ok") else 400)

        if path == "/api/voice":
            rag_engine.mark_user_activity(12.0)
            global _wake_window_until
            ln = int(self.headers.get("Content-Length", "0"))
            if ln <= 100 or ln > 20 * 1024 * 1024:
                return self._send_json({"ok": False, "error": "Audio recording was empty or too large."}, 400)
            wav = self.rfile.read(ln)
            wake_mode = qs.get("wake_mode", ["0"])[0] == "1"
            in_followup = time.monotonic() < _wake_window_until
            t0 = time.monotonic()
            try:
                transcript = voice_engine.transcribe_wav(wav, wake_hint=(wake_mode and not in_followup))
            except Exception as e:
                print(f"[STT-ERR] {e}", flush=True)
                return self._send_json({"ok": False, "error": f"Speech recognition error: {e}"}, 500)
            stt_ms = int((time.monotonic() - t0) * 1000)

            woke, cmd = extract_wake_command(transcript) if transcript else (False, "")

            if wake_mode:
                if not transcript:
                    return self._send_json({"ok": True, "ignored": True, "stt_ms": stt_ms})
                if woke and not cmd:
                    _wake_window_until = time.monotonic() + 18.0
                    cfg = load_config()
                    vid = cfg.get("voice", "mcu-tipperary")
                    ack_url = get_wake_ack_audio(vid)
                    print(f"[WAKE-ACK] ({stt_ms}ms) User said: {transcript!r} -> Yes, Boss? (18s command window open)", flush=True)
                    return self._send_json({
                        "ok": True,
                        "wake_only": True,
                        "transcript": transcript,
                        "reply": "Yes, Boss?",
                        "audio_url": ack_url,
                        "stt_ms": stt_ms,
                    })
                elif woke and cmd:
                    _wake_window_until = 0.0
                    transcript = cmd
                elif in_followup:
                    _wake_window_until = 0.0
                    print(f"[WAKE-FOLLOWUP] ({stt_ms}ms) Command: {transcript!r}", flush=True)
                else:
                    print(f"[WAKE-IGNORED] ({stt_ms}ms) {transcript!r}", flush=True)
                    return self._send_json({"ok": True, "ignored": True, "transcript": transcript, "stt_ms": stt_ms})
            else:
                _wake_window_until = 0.0
                if not transcript:
                    dur_est = round(max(0, len(wav) - 44) / 32000.0, 2)
                    print(f"[VOICE-EMPTY] ({stt_ms}ms, {dur_est}s wav) No intelligible speech detected", flush=True)
                    return self._send_json({"ok": False, "transcript": "", "error": "Didn't catch that, Boss — speak right after tapping."})
                # If user tapped the orb and just said "Friday" / "Hey Friday", acknowledge and keep listening!
                if woke and not cmd:
                    _wake_window_until = time.monotonic() + 18.0
                    cfg = load_config()
                    vid = cfg.get("voice", "mcu-tipperary")
                    ack_url = get_wake_ack_audio(vid)
                    print(f"[DIRECT-WAKE] ({stt_ms}ms) User said: {transcript!r} -> Yes, Boss? + auto-listen", flush=True)
                    return self._send_json({
                        "ok": True,
                        "wake_only": True,
                        "transcript": transcript,
                        "reply": "Yes, Boss?",
                        "audio_url": ack_url,
                        "stt_ms": stt_ms,
                    })
                elif woke and cmd:
                    transcript = cmd

            print(f"[VOICE] ({stt_ms}ms) User: {transcript}", flush=True)
            t1 = time.monotonic()
            res = agent.ask(transcript)
            llm_ms = int((time.monotonic() - t1) * 1000)
            reply = res.get("reply", "")
            print(f"[FRIDAY] ({llm_ms}ms) Reply: {reply}", flush=True)

            cfg = load_config()
            audio_url = ""
            if cfg.get("voice") and cfg.get("voice") != "mute":
                try:
                    wav_out = voice_engine.synthesize_wav(reply, cfg.get("voice", "friday-custom"))
                    audio_url = put_audio(wav_out)
                except Exception as e:
                    print(f"[TTS] Error: {e}", flush=True)

            # Continuous conversation mode: keep mic listening after FRIDAY replies unless user signed off
            ended_by_user = is_end_conversation(transcript)
            keep_listening = (not ended_by_user) and bool(res.get("ok", True))
            if keep_listening:
                _wake_window_until = time.monotonic() + 25.0
            else:
                _wake_window_until = 0.0

            return self._send_json({
                "ok": res.get("ok", True),
                "transcript": transcript,
                "reply": reply,
                "tools": res.get("tools", []),
                "audio_url": audio_url,
                "stt_ms": stt_ms,
                "llm_ms": llm_ms,
                "model": res.get("model"),
                "await_followup": keep_listening,
                "end_conversation": ended_by_user,
            })

        if path == "/api/chat":
            rag_engine.mark_user_activity(15.0)
            try:
                body = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)
            text = (body.get("text") or "").strip()
            speak = body.get("speak", True)
            if not text:
                return self._send_json({"ok": False, "error": "Empty prompt"}, 400)
            print(f"[CHAT] User: {text}", flush=True)
            t0 = time.monotonic()
            res = agent.ask(text)
            llm_ms = int((time.monotonic() - t0) * 1000)
            reply = res.get("reply", "")
            print(f"[FRIDAY] ({llm_ms}ms) Reply: {reply}", flush=True)

            cfg = load_config()
            audio_url = ""
            if speak and cfg.get("voice") and cfg.get("voice") != "mute":
                try:
                    wav_out = voice_engine.synthesize_wav(reply, cfg.get("voice", "mcu-tipperary"))
                    audio_url = put_audio(wav_out)
                except Exception as e:
                    print(f"[TTS] Error: {e}", flush=True)

            return self._send_json({
                "ok": res.get("ok", True),
                "reply": reply,
                "tools": res.get("tools", []),
                "audio_url": audio_url,
                "llm_ms": llm_ms,
                "model": res.get("model"),
                "await_followup": bool(res.get("await_followup")),
            })

        if path == "/api/voice/preview":
            try:
                body = self._read_json()
            except Exception:
                body = {}
            vid = (body.get("voice") or load_config().get("voice") or "mcu-tipperary").strip()
            if vid == "mute":
                return self._send_json({"ok": False, "error": "Select a non-muted voice to preview"})
            sample = "Systems online, Boss. All Stark diagnostics are green and ready for your command."
            try:
                wav_out = voice_engine.synthesize_wav(sample, vid)
                audio_url = put_audio(wav_out)
                return self._send_json({"ok": bool(audio_url), "audio_url": audio_url, "voice": vid})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)

        if path == "/api/clear":
            agent.clear()
            return self._send_json({"ok": True})

        if path == "/api/tokens/reset":
            agent.reset_token_stats()
            return self._send_json({"ok": True, "tokens": agent.get_token_stats()})

        if path == "/api/tv/discover":
            cfg = load_config()
            res = samsung_tv.discover_samsung_tv(cfg.get("tv_mac", ""))
            if res.get("ok"):
                save_config({"tv_ip": res["ip"], "tv_mac": res["mac"], "tv_name": res.get("name", "Samsung Smart TV")})
            return self._send_json(res)

        if path == "/api/tv":
            try:
                body = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)
            cfg = load_config()
            res = samsung_tv.control_tv(
                cfg.get("tv_ip", ""),
                cfg.get("tv_mac", ""),
                body.get("action", ""),
            )
            return self._send_json(res, 200 if res.get("ok") else 400)

        if path == "/api/config":
            try:
                body = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)
            raw_cid = str(body.get("telegram_chat_id", "")).strip()
            if raw_cid and not telegram_sender.is_valid_chat_id(raw_cid):
                return self._send_json({
                    "ok": False,
                    "error": "Chat ID must be numeric (not '/start'). Open @YourFridayBot in Telegram and tap Start!",
                }, 400)
            cfg = save_config(body)
            valid_cid = telegram_sender.is_valid_chat_id(cfg.get("telegram_chat_id", ""))
            return self._send_json({
                "ok": True,
                "model": cfg.get("model"),
                "voice": cfg.get("voice"),
                "telegram_configured": bool(cfg.get("telegram_bot_token") and valid_cid),
                "telegram_chat_id": cfg.get("telegram_chat_id", "") if valid_cid else "",
            })

        if path == "/api/telegram/detect":
            try:
                body = self._read_json()
            except Exception:
                body = {}
            cfg = load_config()
            token = (body.get("telegram_bot_token") or cfg.get("telegram_bot_token") or "").strip()
            res = telegram_sender.detect_chat_id(token)
            if res.get("ok"):
                save_config({"telegram_bot_token": token, "telegram_chat_id": res["chat_id"]})
                telegram_sender.send_text_message(
                    token,
                    res["chat_id"],
                    "⚡ FRIDAY MK-V linked! Ready to beam your documents & camera captures here, Boss.",
                )
            return self._send_json(res)

        if path == "/api/rag/sync":
            return self._send_json(rag_engine.start_sync_async())

        if path == "/api/rag/folders":
            try:
                body = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)
            res = rag_engine.update_folders(body.get("action", ""), body.get("path", ""))
            if res.get("ok"):
                rag_engine.start_sync_async()
            return self._send_json(res, 200 if res.get("ok") else 400)

        if path == "/api/rag/search":
            try:
                body = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)
            res = rag_engine.search(body.get("query", ""), top_k=int(body.get("top_k", 5)))
            return self._send_json(res, 200 if res.get("ok") else 400)

        if path == "/api/telegram/send":
            try:
                body = self._read_json()
            except Exception:
                return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)
            cfg = load_config()
            res = telegram_sender.send_file(
                cfg.get("telegram_bot_token", ""),
                cfg.get("telegram_chat_id", ""),
                body.get("path", ""),
                caption=body.get("caption", ""),
                max_mb=int(cfg.get("max_telegram_mb", 50)),
                search_roots=cfg.get("search_roots"),
                on_detected=lambda cid: save_config({"telegram_chat_id": cid}),
            )
            return self._send_json(res, 200 if res.get("ok") else 400)

        self.send_error(404, "Not found")


def _telegram_autolink_loop():
    """Automatically capture numeric chat_id as soon as user taps START on their Telegram bot."""
    while True:
        try:
            cfg = load_config()
            tok = (cfg.get("telegram_bot_token") or "").strip()
            cid = (cfg.get("telegram_chat_id") or "").strip()
            if tok and not telegram_sender.is_valid_chat_id(cid):
                res = telegram_sender.detect_chat_id(tok)
                if res.get("ok") and telegram_sender.is_valid_chat_id(res.get("chat_id", "")):
                    save_config({"telegram_chat_id": res["chat_id"]})
                    print(f"[TELEGRAM] Auto-linked chat_id={res['chat_id']} ({res.get('name')})", flush=True)
                    telegram_sender.send_text_message(
                        tok,
                        res["chat_id"],
                        "⚡ FRIDAY MK-V linked! Ready to beam your laptop files & J6 camera captures here, Boss.",
                    )
        except Exception:
            pass
        time.sleep(4)


def _rag_autosync_loop():
    """Quietly keep the local bge-m3 RAG index up to date every 15 minutes."""
    time.sleep(15)
    while True:
        try:
            rag_engine.sync_now()
        except Exception:
            pass
        time.sleep(900)


def _prewarm():
    get_cpu_status()
    threading.Thread(target=_telegram_autolink_loop, daemon=True).start()
    threading.Thread(target=_rag_autosync_loop, daemon=True).start()
    try:
        voice_engine._ensure_whisper()
    except Exception as e:
        print(f"[STT] Prewarm note: {e}", flush=True)
    try:
        cfg_voice = load_config().get("voice", "friday-custom")
        if cfg_voice == "friday-custom":
            get_wake_ack_audio("friday-custom")
        else:
            voice_engine._ensure_piper("vctk.onnx")
    except Exception as e:
        print(f"[TTS] Prewarm note: {e}", flush=True)


if __name__ == "__main__":
    if sys.stdout is None or sys.stderr is None:
        lf = open(BASE_DIR / "friday.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = lf
        if sys.stderr is None:
            sys.stderr = lf

    threading.Thread(target=_prewarm, daemon=True).start()
    try:
        srv = ThreadingHTTPServer((HOST, PORT), FridayHandler)
    except OSError as e:
        print(f"F.R.I.D.A.Y. already running on port {PORT}: {e}", flush=True)
        sys.exit(0)
    print(f"F.R.I.D.A.Y. AI server running at http://{HOST}:{PORT}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
