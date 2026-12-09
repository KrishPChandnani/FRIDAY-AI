"""Send allowed read-only local files or camera snapshots to Telegram via Bot API."""

import re
import requests
import files as ro_files

_CHAT_ID_RE = re.compile(r"^-?\d{4,22}$")


def is_valid_chat_id(chat_id: str) -> bool:
    cid = str(chat_id or "").strip()
    if not cid:
        return False
    if _CHAT_ID_RE.match(cid):
        return True
    if cid.startswith("@") and len(cid) > 3 and " " not in cid and "/" not in cid:
        return True
    return False


def get_bot_info(bot_token: str) -> dict:
    token = (bot_token or "").strip()
    if not token:
        return {"ok": False}
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/getMe", timeout=6)
        data = r.json()
        if data.get("ok") and data.get("result"):
            res = data["result"]
            return {"ok": True, "username": res.get("username", ""), "first_name": res.get("first_name", "")}
    except Exception:
        pass
    return {"ok": False}


def send_text_message(bot_token: str, chat_id: str, text: str) -> dict:
    token = (bot_token or "").strip()
    cid = str(chat_id or "").strip()
    if not token or not is_valid_chat_id(cid):
        return {"ok": False, "error": "Invalid token or chat_id"}
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": cid, "text": text},
            timeout=10,
        )
        return r.json()
    except Exception as e:
        return {"ok": False, "error": str(e)}


def detect_chat_id(bot_token: str) -> dict:
    token = (bot_token or "").strip()
    if not token:
        return {"ok": False, "error": "Enter your Telegram Bot Token first."}
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=10)
        data = r.json()
        if not data.get("ok"):
            return {"ok": False, "error": data.get("description", "Invalid bot token.")}
        results = data.get("result", [])
        for upd in reversed(results):
            msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post")
            if msg and msg.get("chat", {}).get("id"):
                chat = msg["chat"]
                return {
                    "ok": True,
                    "chat_id": str(chat["id"]),
                    "name": chat.get("username") or chat.get("first_name") or "User",
                }
        bot = get_bot_info(token)
        bname = f"@{bot['username']}" if bot.get("username") else "your bot"
        return {
            "ok": False,
            "bot_username": bot.get("username", ""),
            "error": f"Open {bname} inside the Telegram app and tap START (send /start there), then try again!",
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _resolve_chat_id(token: str, chat_id: str, on_detected=None) -> tuple[str, str]:
    """Return (valid_chat_id, error_message). Auto-detects via getUpdates if chat_id is missing/invalid."""
    cid = str(chat_id or "").strip()
    if is_valid_chat_id(cid):
        return cid, ""
    if not token:
        return "", "Telegram Bot Token is not configured in SYS."
    det = detect_chat_id(token)
    if det.get("ok") and is_valid_chat_id(det.get("chat_id", "")):
        new_cid = det["chat_id"]
        if callable(on_detected):
            try:
                on_detected(new_cid)
            except Exception:
                pass
        return new_cid, ""
    return "", det.get("error") or "Open @YourFridayBot in Telegram and tap START first."


def send_file(
    bot_token: str,
    chat_id: str,
    file_path: str,
    caption: str = "",
    max_mb: int = 50,
    search_roots: list[str] | None = None,
    on_detected=None,
) -> dict:
    token = (bot_token or "").strip()
    cid, err = _resolve_chat_id(token, chat_id, on_detected=on_detected)
    if not cid:
        return {"ok": False, "error": err}

    raw = (file_path or "").strip()
    if not raw:
        return {"ok": False, "error": "No file path provided."}

    p = ro_files.normalize_path(raw)
    # If LLM passed just a filename instead of full path, auto-locate via read-only search
    if not p.exists() or not p.is_file():
        sr = ro_files.search_files(Path_stem_or_name(raw), roots=search_roots, limit=5)
        matches = sr.get("matches") or []
        if matches:
            p = ro_files.normalize_path(matches[0]["path"])

    if ro_files.is_blocked(p):
        return {"ok": False, "error": "Sending system or protected files is blocked."}
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": f"File not found: {raw}"}
    if not ro_files.is_allowed_file(p):
        return {
            "ok": False,
            "error": f"Blocked file type ({p.suffix}). Only DOC/DOCX, PDF, PPT/PPTX, XLS/XLSX/CSV, JPG/JPEG/PNG, and MP4/video files can be sent.",
        }

    size = p.stat().st_size
    if size == 0:
        return {"ok": False, "error": f"File is empty (0 bytes): {p.name}"}
    if size > max_mb * 1024 * 1024:
        return {
            "ok": False,
            "error": f"{p.name} is {size / (1024 * 1024):.1f} MB, exceeding Telegram's {max_mb} MB bot limit.",
        }

    try:
        ext = p.suffix.lower()
        with open(p, "rb") as fh:
            if ext == ".mp4":
                r = requests.post(
                    f"https://api.telegram.org/bot{token}/sendVideo",
                    data={
                        "chat_id": cid,
                        "caption": (caption or f"FRIDAY // {p.name}")[:1024],
                        "supports_streaming": "true",
                    },
                    files={"video": (p.name, fh, "video/mp4")},
                    timeout=180,
                )
            else:
                r = requests.post(
                    f"https://api.telegram.org/bot{token}/sendDocument",
                    data={"chat_id": cid, "caption": (caption or f"FRIDAY // {p.name}")[:1024]},
                    files={"document": (p.name, fh)},
                    timeout=180,
                )
        data = r.json()
        if data.get("ok"):
            return {
                "ok": True,
                "file_name": p.name,
                "path": str(p),
                "size_mb": round(size / (1024 * 1024), 2),
                "message": f"Sent {p.name} to Telegram.",
            }
        return {"ok": False, "error": data.get("description", "Telegram upload failed.")}
    except Exception as e:
        return {"ok": False, "error": f"Telegram error: {e}"}


def Path_stem_or_name(raw: str) -> str:
    s = raw.replace("/", "\\").split("\\")[-1].strip()
    return s or raw


def send_photo_bytes(bot_token: str, chat_id: str, jpeg_bytes: bytes, caption: str = "", on_detected=None) -> dict:
    token = (bot_token or "").strip()
    cid, err = _resolve_chat_id(token, chat_id, on_detected=on_detected)
    if not cid:
        return {"ok": False, "error": err}
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendPhoto",
            data={"chat_id": cid, "caption": (caption or "FRIDAY // Vision Capture")[:1024]},
            files={"photo": ("friday_vision.jpg", jpeg_bytes, "image/jpeg")},
            timeout=60,
        )
        data = r.json()
        if data.get("ok"):
            return {"ok": True, "message": "Photo sent to Telegram."}
        return {"ok": False, "error": data.get("description", "Photo upload failed.")}
    except Exception as e:
        return {"ok": False, "error": f"Telegram error: {e}"}
