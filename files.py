"""Strictly READ-ONLY local file engine for FRIDAY.

Restricted to allowed document, image, & video formats only:
  .doc, .docx, .pdf, .ppt, .pptx, .xls, .xlsx, .csv, .jpg, .jpeg, .png,
  .mp4, .mkv, .mov, .avi, .webm, .m4v
Contains zero write, modify, rename, delete, or execute primitives.
"""

import ctypes
from datetime import datetime
import os
from pathlib import Path
import shutil
import time
from urllib.parse import quote
import xml.etree.ElementTree as ET
import zipfile

try:
    from pypdf import PdfReader
except Exception:
    PdfReader = None

try:
    import psutil
except Exception:
    psutil = None

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

ALLOWED_EXTS = {
    ".doc", ".docx",
    ".pdf",
    ".ppt", ".pptx",
    ".xls", ".xlsx", ".csv",
    ".jpg", ".jpeg", ".png",
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v",
}

IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v"}

BLOCKED_ROOTS = (
    "c:\\windows",
    "c:\\$recycle.bin",
    "c:\\system volume information",
    "c:\\recovery",
    "c:\\programdata",
)

BLOCKED_SUBSTRINGS = (
    "\\.ssh",
    "\\.gnupg",
    "\\.aws",
    "\\.azure",
    "\\appdata\\local\\google\\chrome\\user data",
    "\\appdata\\local\\microsoft\\edge\\user data",
    "\\appdata\\local\\bravesoftware\\brave-browser\\user data",
    "\\appdata\\roaming\\mozilla\\firefox\\profiles",
    "\\appdata\\local\\microsoft\\credentials",
    "\\appdata\\roaming\\microsoft\\credentials",
    "\\appdata\\roaming\\microsoft\\protect",
    "ntuser.dat",
)

SKIP_SEARCH_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv", "appdata",
    "$recycle.bin", "system volume information", "windows",
    "program files", "program files (x86)", "programdata", "msocache",
    ".gemini", ".cache", ".gradle", ".m2", ".npm", "friday-ai", "friday_workspace",
}


def _folder_aliases() -> dict[str, list[Path]]:
    home = Path.home()
    od = home / "OneDrive"
    mapping = {
        "desktop": [home / "Desktop", od / "Desktop"],
        "documents": [home / "Documents", od / "Documents"],
        "document": [home / "Documents", od / "Documents"],
        "docs": [home / "Documents", od / "Documents"],
        "downloads": [home / "Downloads"],
        "download": [home / "Downloads"],
        "pictures": [home / "Pictures", od / "Pictures"],
        "photos": [home / "Pictures", od / "Pictures"],
        "videos": [home / "Videos", od / "Videos", home / "Downloads"],
        "video": [home / "Videos", od / "Videos", home / "Downloads"],
        "onedrive": [od],
        "unimy": [od / "Projects", home / "Desktop" / "UNIMY"],
        "Projects": [od / "Projects"],
        "home": [home],
        "krish": [home, home / "Desktop" / "KRISH"],
        "c": [Path("C:\\")],
        "c:": [Path("C:\\")],
        "d": [Path("D:\\")],
        "d:": [Path("D:\\")],
    }
    return {k: [p for p in v if p.exists()] for k, v in mapping.items()}


def resolve_alias_dirs(raw: str) -> list[Path]:
    """If LLM passes 'Documents', 'my Downloads', '~/Desktop', etc., return all matching user dirs."""
    s = (raw or "").strip().strip("\"'").replace("/", "\\")
    low = s.lower()
    for prefix in ("my ", "user ", "~\\", "c:\\\\users\\\\youruser\\\\"):
        if low.startswith(prefix):
            low = low[len(prefix):].strip("\\ ")
    low = low.rstrip("\\")
    aliases = _folder_aliases()
    if low in aliases and aliases[low]:
        return aliases[low]
    return []


def normalize_path(raw: str) -> Path:
    s = (raw or "").strip().strip("\"'")
    if not s:
        return Path.home()
    if s.startswith("~"):
        s = os.path.expanduser(s)
    s = os.path.expandvars(s)
    # Drive letter bare 'D:' -> 'D:\'
    if len(s) == 2 and s[1] == ":":
        s = s + "\\"
    alias_hits = resolve_alias_dirs(s)
    if alias_hits:
        return alias_hits[0].resolve()

    p = Path(s)
    if p.is_absolute() and p.exists():
        return p.resolve()

    # Check relative to common user folders (never the internal server script dir!)
    home = Path.home()
    candidates = [
        home / s,
        home / "Desktop" / s,
        home / "Documents" / s,
        home / "Downloads" / s,
        home / "OneDrive" / s,
        home / "OneDrive" / "Documents" / s,
        home / "OneDrive" / "Desktop" / s,
        home / "Pictures" / s,
        home / "Videos" / s,
    ]
    for c in candidates:
        if c.exists():
            return c.resolve()
    return (home / s).resolve() if not p.is_absolute() else p.resolve()


def is_allowed_file(path: str | Path) -> bool:
    return Path(path).suffix.lower() in ALLOWED_EXTS


def is_blocked(path: str | Path) -> bool:
    try:
        low = str(Path(path).resolve()).lower()
    except Exception:
        return True
    for r in BLOCKED_ROOTS:
        if low == r or low.startswith(r + "\\"):
            return True
    for sub in BLOCKED_SUBSTRINGS:
        if sub in low:
            return True
    return False


def _vol_label(mp: str) -> str:
    try:
        buf = ctypes.create_unicode_buffer(128)
        if kernel32.GetVolumeInformationW(mp, buf, 128, None, None, None, None, 0) and buf.value.strip():
            return buf.value.strip()
    except Exception:
        pass
    return ""


def list_drives() -> list[dict]:
    out = []
    if psutil is not None:
        for p in psutil.disk_partitions(all=False):
            if not p.fstype or "cdrom" in (p.opts or "").lower():
                continue
            try:
                du = shutil.disk_usage(p.mountpoint)
                out.append({
                    "name": f"{p.mountpoint.rstrip(chr(92))} ({_vol_label(p.mountpoint) or p.fstype})",
                    "path": p.mountpoint,
                    "is_dir": True,
                    "free_gb": round(du.free / (1024 ** 3), 1),
                    "total_gb": round(du.total / (1024 ** 3), 1),
                })
            except Exception:
                continue
    if not out:
        out.append({"name": "C:", "path": "C:\\", "is_dir": True})
    return out


def quick_places() -> list[dict]:
    home = Path.home()
    od = home / "OneDrive"
    places = [
        ("Desktop", home / "Desktop"),
        ("Documents", home / "Documents"),
        ("Downloads", home / "Downloads"),
        ("OneDrive", od),
        ("Projects", od / "Projects"),
        ("Pictures", home / "Pictures"),
        ("Videos", home / "Videos"),
        ("Home (krish)", home),
    ]
    res = []
    seen = set()
    for label, p in places:
        if p.exists():
            sp = str(p.resolve()).lower()
            if sp not in seen:
                seen.add(sp)
                res.append({"name": label, "path": str(p), "is_dir": True})
    for d in list_drives():
        res.append(d)
    return res


def _fmt_size(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / (1024 ** 3):.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / (1024 ** 2):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def _scan_single_dir(p: Path) -> tuple[list[dict], list[dict]]:
    dirs, files = [], []
    with os.scandir(p) as it:
        for entry in it:
            try:
                full = entry.path
                if is_blocked(full):
                    continue
                is_d = entry.is_dir(follow_symlinks=False)
                if not is_d and (entry.name.startswith("~$") or not is_allowed_file(entry.name)):
                    continue
                if is_d and (entry.name.startswith(".") or entry.name.lower() in SKIP_SEARCH_DIRS):
                    continue
                st = entry.stat(follow_symlinks=False)
                item = {
                    "name": entry.name,
                    "path": full,
                    "is_dir": is_d,
                    "ext": "" if is_d else Path(entry.name).suffix.lower().lstrip("."),
                    "size": 0 if is_d else st.st_size,
                    "size_str": "" if is_d else _fmt_size(st.st_size),
                    "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                }
                if is_d:
                    dirs.append(item)
                else:
                    files.append(item)
            except Exception:
                continue
    return dirs, files


def list_dir(path: str = "", limit: int = 120) -> dict:
    if not path or path.strip().lower() in ("/", "roots", "drives", "quick", "places"):
        return {"ok": True, "path": "", "parent": "", "items": quick_places()}

    # If user/LLM asked for 'Documents' or 'Desktop', merge both local and OneDrive counterparts!
    alias_dirs = resolve_alias_dirs(path)
    targets = alias_dirs if alias_dirs else [normalize_path(path)]

    primary = targets[0]
    if is_blocked(primary):
        return {"ok": False, "error": "Access to this protected path is restricted."}
    if not primary.exists():
        return {"ok": False, "error": f"Path not found: {primary}"}
    if not primary.is_dir():
        return {"ok": False, "error": f"Not a directory: {primary}"}

    all_dirs, all_files = [], []
    seen_paths = set()
    try:
        for td in targets:
            if not td.exists() or not td.is_dir() or is_blocked(td):
                continue
            d_list, f_list = _scan_single_dir(td)
            for d in d_list:
                lp = d["path"].lower()
                if lp not in seen_paths:
                    seen_paths.add(lp)
                    all_dirs.append(d)
            for f in f_list:
                lp = f["path"].lower()
                if lp not in seen_paths:
                    seen_paths.add(lp)
                    all_files.append(f)
    except PermissionError:
        return {"ok": False, "error": f"Permission denied: {primary}"}

    all_dirs.sort(key=lambda x: x["name"].lower())
    all_files.sort(key=lambda x: x["mtime"], reverse=True)
    combined = (all_files + all_dirs)[:limit]
    parent = str(primary.parent) if primary.parent != primary else ""
    return {
        "ok": True,
        "path": str(primary),
        "parent": parent,
        "file_count": len(all_files),
        "folder_count": len(all_dirs),
        "total": len(all_dirs) + len(all_files),
        "items": combined,
    }


def default_search_roots() -> list[str]:
    home = Path.home()
    od = home / "OneDrive"
    candidates = [
        home / "Desktop",
        od / "Desktop",
        home / "Documents",
        od / "Documents",
        od / "Projects",
        home / "Downloads",
        home / "Pictures",
        od / "Pictures",
        home / "Videos",
        od / "Videos",
        home,
        Path("D:\\"),
    ]
    return [str(p) for p in candidates if p.exists()]


def search_files(query: str, roots: list[str] | None = None, limit: int = 30, max_seconds: float = 4.0) -> dict:
    q = (query or "").strip().lower()
    # Wildcard / overview mode: if LLM asks for '*', 'all', 'recent', return most recent allowed files!
    wildcard = q in ("", "*", "all", "recent", "files", "documents", "everything")
    tokens = [] if wildcard else [t for t in q.replace("*", " ").replace("_", " ").replace("-", " ").split() if t]

    if roots:
        expanded = []
        for r in roots:
            ad = resolve_alias_dirs(r)
            if ad:
                expanded.extend(str(p) for p in ad)
            else:
                expanded.append(r)
        roots = expanded
    else:
        roots = default_search_roots()

    deadline = time.monotonic() + max_seconds
    seen_files = set()
    seen_dirs = set()
    matches = []
    scan_cap = limit * 6 if wildcard else limit

    for root in roots:
        if time.monotonic() > deadline or len(matches) >= scan_cap:
            break
        rp = normalize_path(root)
        if not rp.exists() or is_blocked(rp):
            continue
        for dirpath, dirnames, filenames in os.walk(rp, topdown=True):
            if time.monotonic() > deadline or len(matches) >= scan_cap:
                break
            low_dir = dirpath.lower()
            if low_dir in seen_dirs:
                dirnames[:] = []
                continue
            seen_dirs.add(low_dir)

            dirnames[:] = [
                d for d in dirnames
                if d.lower() not in SKIP_SEARCH_DIRS
                and not d.startswith("$")
                and not d.startswith(".")
                and not is_blocked(os.path.join(dirpath, d))
            ]

            for fn in filenames:
                if fn.startswith("~$") or not is_allowed_file(fn):
                    continue
                low_searchable = f"{fn} {os.path.basename(dirpath)}".lower().replace("_", " ").replace("-", " ")
                if wildcard or all(tok in low_searchable for tok in tokens):
                    full = os.path.join(dirpath, fn)
                    low_full = full.lower()
                    if low_full in seen_files or is_blocked(full):
                        continue
                    seen_files.add(low_full)
                    try:
                        st = os.stat(full)
                        matches.append({
                            "name": fn,
                            "path": full,
                            "folder": os.path.basename(dirpath),
                            "ext": Path(fn).suffix.lower().lstrip("."),
                            "size": st.st_size,
                            "size_str": _fmt_size(st.st_size),
                            "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                        })
                    except Exception:
                        continue
                    if len(matches) >= scan_cap:
                        break

    matches.sort(key=lambda x: x["mtime"], reverse=True)
    matches = matches[:limit]
    # Attach quick text preview to top 3 readable documents so FRIDAY knows what's inside in 1 step!
    previewed = 0
    for m in matches:
        if previewed >= 3:
            break
        if m["ext"] in ("pdf", "docx", "pptx", "xlsx", "csv") and m["size"] < 15 * 1024 * 1024:
            try:
                rf = read_file_text(m["path"], max_chars=900)
                if rf.get("ok") and rf.get("content"):
                    m["preview"] = rf["content"][:900]
                    previewed += 1
            except Exception:
                pass
    return {"ok": True, "query": query or "*", "count": len(matches), "matches": matches}


def _read_docx(path: Path, max_chars: int) -> str:
    with zipfile.ZipFile(path, "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    parts = []
    for elem in root.iter():
        if elem.tag.endswith("}t") and elem.text:
            parts.append(elem.text)
        elif elem.tag.endswith("}p"):
            parts.append("\n")
    return "".join(parts).strip()[:max_chars]


def _read_pptx(path: Path, max_chars: int) -> str:
    chunks = []
    with zipfile.ZipFile(path, "r") as zf:
        slides = sorted(
            [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
        )
        for idx, sname in enumerate(slides[:30]):
            root = ET.fromstring(zf.read(sname))
            texts = [el.text.strip() for el in root.iter() if el.tag.endswith("}t") and el.text and el.text.strip()]
            if texts:
                chunks.append(f"--- Slide {idx + 1} ---\n" + " ".join(texts))
            if sum(len(c) for c in chunks) >= max_chars:
                break
    return "\n\n".join(chunks)[:max_chars]


def _read_xlsx(path: Path, max_chars: int) -> str:
    with zipfile.ZipFile(path, "r") as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if si.tag.endswith("}si"):
                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
        sheets = sorted([n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")])
        out_lines = []
        for sidx, sname in enumerate(sheets[:5]):
            out_lines.append(f"--- Sheet {sidx + 1} ---")
            root = ET.fromstring(zf.read(sname))
            for row in root.iter():
                if not row.tag.endswith("}row"):
                    continue
                vals = []
                for c in row:
                    if not c.tag.endswith("}c"):
                        continue
                    t_attr = c.attrib.get("t", "")
                    v_el = next((ch for ch in c if ch.tag.endswith("}v")), None)
                    if v_el is None or v_el.text is None:
                        continue
                    if t_attr == "s":
                        try:
                            vals.append(shared[int(v_el.text)])
                        except Exception:
                            vals.append(v_el.text)
                    else:
                        vals.append(v_el.text)
                if vals:
                    out_lines.append(" | ".join(vals))
                if sum(len(l) for l in out_lines) >= max_chars:
                    break
        return "\n".join(out_lines)[:max_chars]


def _read_pdf(path: Path, max_chars: int) -> str:
    if PdfReader is None:
        return "[PDF reader unavailable]"
    reader = PdfReader(str(path))
    chunks = []
    total = 0
    for idx, page in enumerate(reader.pages[:20]):
        txt = (page.extract_text() or "").strip()
        if txt:
            chunks.append(f"--- Page {idx + 1} ---\n{txt}")
            total += len(txt)
            if total >= max_chars:
                break
    return "\n\n".join(chunks)[:max_chars]


def read_file_text(path: str, max_chars: int = 6000) -> dict:
    raw = (path or "").strip()
    if not raw:
        return {"ok": False, "error": "No file path provided."}
    p = normalize_path(raw)
    # Auto-search if LLM passed just a filename or keyword like 'My_Resume.pdf'
    if not p.exists() or not p.is_file():
        fname = raw.replace("/", "\\").split("\\")[-1]
        sr = search_files(fname, limit=5)
        matches = sr.get("matches") or []
        if matches:
            p = Path(matches[0]["path"]).resolve()

    if is_blocked(p):
        return {"ok": False, "error": "Access to this protected file is restricted."}
    if not p.exists() or not p.is_file():
        return {"ok": False, "error": f"File not found: {raw}"}
    if not is_allowed_file(p):
        return {
            "ok": False,
            "error": "File type not allowed. Only DOC/DOCX, PDF, PPT/PPTX, XLS/XLSX/CSV, JPG/JPEG/PNG, and MP4/videos are permitted.",
        }

    st = p.stat()
    ext = p.suffix.lower()
    stream_url = f"/api/files/stream?path={quote(str(p))}" if (ext in IMAGE_EXTS or ext in VIDEO_EXTS) else ""
    info = {
        "ok": True,
        "name": p.name,
        "path": str(p),
        "ext": ext.lstrip("."),
        "size": st.st_size,
        "size_str": _fmt_size(st.st_size),
        "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
        "is_image": ext in IMAGE_EXTS,
        "is_video": ext in VIDEO_EXTS,
        "stream_url": stream_url,
    }
    try:
        if ext == ".pdf":
            info["content"] = _read_pdf(p, max_chars)
        elif ext == ".docx":
            info["content"] = _read_docx(p, max_chars)
        elif ext == ".pptx":
            info["content"] = _read_pptx(p, max_chars)
        elif ext == ".xlsx":
            info["content"] = _read_xlsx(p, max_chars)
        elif ext == ".csv":
            info["content"] = p.read_text(encoding="utf-8", errors="replace")[:max_chars]
        elif ext in VIDEO_EXTS:
            info["content"] = f"[Video file ({ext.upper().lstrip('.')}, {info['size_str']}). Streaming inline in Vault player; tap TELEGRAM to beam videos up to 50 MB.]"
        elif ext in IMAGE_EXTS:
            info["content"] = f"[Image file ({ext.upper().lstrip('.')}, {info['size_str']}). Ask FRIDAY or tap TG to send it to your Telegram.]"
        else:
            info["content"] = f"[Legacy Office file ({ext.upper().lstrip('.')}, {info['size_str']}). Ask FRIDAY or tap TG to send it to your Telegram.]"
        return info
    except Exception as e:
        return {"ok": False, "error": f"Could not read file: {e}"}
