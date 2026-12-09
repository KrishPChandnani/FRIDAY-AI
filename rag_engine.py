"""Local Hybrid RAG Engine for FRIDAY (Ollama bge-m3 + SQLite FTS5 + NumPy).

Strictly READ-ONLY over user documents. Stores incremental index in rag_index.db.
"""

from datetime import datetime
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import numpy as np
import requests

import files as ro_files

OLLAMA_BASE = "http://127.0.0.1:11434"
EMBED_MODEL = "bge-m3:latest"

RAG_TEXT_EXTS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".csv",
    ".txt", ".md", ".rst", ".log",
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs",
    ".html", ".css", ".json", ".yaml", ".yml", ".xml", ".sql", ".ps1", ".bat", ".sh", ".ini",
}

MAX_FILE_BYTES = 12 * 1024 * 1024
MAX_CHUNKS_PER_FILE = 64
CHUNK_CHARS = 1400
CHUNK_OVERLAP = 220


def default_rag_folders() -> list[dict]:
    home = Path.home()
    od = home / "OneDrive"
    candidates = [
        home / "Desktop",
        od / "Desktop",
        home / "Documents",
        od / "Documents",
        home / "Downloads",
    ]
    seen = set()
    out = []
    for p in candidates:
        try:
            if p.exists() and p.is_dir():
                rp = str(p.resolve())
                low = rp.lower()
                if low not in seen:
                    seen.add(low)
                    out.append({"path": rp, "enabled": True, "default": True})
        except Exception:
            pass
    return out


def _is_safe_path(p: Path) -> bool:
    s = str(p).lower()
    for root in ro_files.BLOCKED_ROOTS:
        if s.startswith(root):
            return False
    for sub in ro_files.BLOCKED_SUBSTRINGS:
        if sub in s:
            return False
    return True


def _extract_text(p: Path) -> str:
    ext = p.suffix.lower()
    if ext in (".pdf", ".docx", ".pptx", ".xlsx", ".csv"):
        res = ro_files.read_file_text(str(p), max_chars=90000)
        if res.get("ok"):
            return (res.get("content") or "").strip()
        return ""
    try:
        return p.read_text(encoding="utf-8", errors="ignore")[:90000].strip()
    except Exception:
        return ""


def _chunk_text(text: str) -> list[str]:
    clean = re.sub(r"\r\n?", "\n", text)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    if len(clean) < 40:
        return []
    chunks = []
    n = len(clean)
    pos = 0
    while pos < n and len(chunks) < MAX_CHUNKS_PER_FILE:
        end = min(n, pos + CHUNK_CHARS)
        if end < n:
            cut = clean.rfind("\n\n", pos + CHUNK_CHARS // 2, end)
            if cut == -1:
                cut = clean.rfind(". ", pos + CHUNK_CHARS // 2, end)
            if cut == -1:
                cut = clean.rfind(" ", pos + CHUNK_CHARS // 2, end)
            if cut > pos:
                end = cut + 1
        piece = clean[pos:end].strip()
        if len(piece) >= 30:
            chunks.append(piece)
        if end >= n:
            break
        pos = max(end - CHUNK_OVERLAP, pos + 200)
    return chunks


class RagEngine:
    def __init__(self, db_path: Path, get_config, save_config):
        self._db_path = Path(db_path)
        self._get_config = get_config
        self._save_config = save_config
        self._db_lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._cache_lock = threading.Lock()

        self._mat = None       # np.ndarray [N, D] normalized float32
        self._meta = []        # list of (id, path, text)
        self._cache_dirty = True

        self._indexing = False
        self._progress = ""
        self._last_sync = ""
        self._last_error = ""
        self._user_busy_until = 0.0
        self._http = requests.Session()
        self._init_db()

    def mark_user_activity(self, seconds: float = 12.0):
        """Yield background RAG embedding whenever the user is actively talking/chatting/scanning."""
        self._user_busy_until = max(self._user_busy_until, time.monotonic() + seconds)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=20.0)
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self):
        with self._db_lock:
            conn = self._connect()
            try:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS rag_files (
                        path TEXT PRIMARY KEY,
                        mtime REAL NOT NULL,
                        size INTEGER NOT NULL,
                        chunks INTEGER NOT NULL,
                        indexed_at REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS rag_chunks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        path TEXT NOT NULL,
                        chunk_idx INTEGER NOT NULL,
                        text TEXT NOT NULL,
                        vec BLOB NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_rag_chunks_path ON rag_chunks(path);
                    CREATE VIRTUAL TABLE IF NOT EXISTS rag_fts USING fts5(
                        text,
                        path,
                        content='rag_chunks',
                        content_rowid='id'
                    );
                """)
                conn.commit()
            finally:
                conn.close()

    def get_folders(self) -> list[dict]:
        cfg = self._get_config()
        folders = cfg.get("rag_folders")
        if not isinstance(folders, list) or not folders:
            folders = default_rag_folders()
            self._save_config({"rag_folders": folders})
        return folders

    def update_folders(self, action: str, raw_path: str) -> dict:
        folders = [dict(f) for f in self.get_folders()]
        act = (action or "").strip().lower()
        if act == "add":
            p = ro_files.normalize_path(raw_path)
            if not p.exists() or not p.is_dir():
                return {"ok": False, "error": f"Folder not found: {raw_path}"}
            if not _is_safe_path(p):
                return {"ok": False, "error": "Protected system folder cannot be indexed."}
            rp = str(p.resolve())
            for f in folders:
                if f["path"].lower() == rp.lower():
                    f["enabled"] = True
                    self._save_config({"rag_folders": folders})
                    return {"ok": True, "folders": folders, "message": "Folder already listed — enabled."}
            folders.append({"path": rp, "enabled": True, "default": False})
            self._save_config({"rag_folders": folders})
            return {"ok": True, "folders": folders, "message": f"Added {p.name}"}

        if act == "toggle":
            target = (raw_path or "").strip().lower()
            for f in folders:
                if f["path"].lower() == target:
                    f["enabled"] = not bool(f.get("enabled", True))
                    self._save_config({"rag_folders": folders})
                    return {"ok": True, "folders": folders}
            return {"ok": False, "error": "Folder not found in list."}

        if act == "remove":
            target = (raw_path or "").strip().lower()
            new_list = [f for f in folders if f["path"].lower() != target]
            if len(new_list) == len(folders):
                return {"ok": False, "error": "Folder not found."}
            self._save_config({"rag_folders": new_list})
            return {"ok": True, "folders": new_list}

        return {"ok": False, "error": f"Unknown action: {action}"}

    def _embed_batch(self, texts: list[str]) -> list[np.ndarray]:
        payload = {
            "model": EMBED_MODEL,
            "input": texts,
            "keep_alive": "2m",
        }
        r = self._http.post(f"{OLLAMA_BASE}/api/embed", json=payload, timeout=90)
        r.raise_for_status()
        embs = r.json().get("embeddings") or []
        vecs = []
        for e in embs:
            v = np.asarray(e, dtype=np.float32)
            norm = float(np.linalg.norm(v))
            if norm > 1e-8:
                v = v / norm
            vecs.append(v)
        return vecs

    def start_sync_async(self) -> dict:
        if self._indexing:
            return {"ok": True, "already_running": True, "status": self.get_status()}
        threading.Thread(target=self.sync_now, daemon=True).start()
        return {"ok": True, "started": True, "status": self.get_status()}

    def sync_now(self) -> dict:
        if not self._sync_lock.acquire(blocking=False):
            return {"ok": True, "already_running": True}
        self._indexing = True
        self._last_error = ""
        self._progress = "Scanning enabled folders..."
        added_files = 0
        removed_files = 0
        try:
            folders = [f["path"] for f in self.get_folders() if f.get("enabled", True)]
            discovered: dict[str, tuple[float, int]] = {}

            for root_str in folders:
                root = Path(root_str)
                if not root.exists() or not root.is_dir():
                    continue
                base_depth = len(root.parts)
                self._progress = f"Scanning {root.name} ({len(discovered)} found)..."
                for dirpath, dirnames, filenames in os.walk(root):
                    dp = Path(dirpath)
                    if (len(dp.parts) - base_depth) >= 4:
                        dirnames[:] = []
                    else:
                        dirnames[:] = [
                            d for d in dirnames
                            if not d.startswith(".") and d.lower() not in ro_files.SKIP_SEARCH_DIRS
                        ]
                    if not _is_safe_path(dp):
                        dirnames[:] = []
                        continue
                    for fn in filenames:
                        if fn.startswith("~$") or fn.startswith("."):
                            continue
                        fp = dp / fn
                        if fp.suffix.lower() not in RAG_TEXT_EXTS:
                            continue
                        if not _is_safe_path(fp):
                            continue
                        try:
                            st = fp.stat()
                            # Skip OneDrive cloud-only placeholders (avoid triggering slow cloud downloads)
                            attrs = getattr(st, "st_file_attributes", 0)
                            if attrs & (0x1000 | 0x400000):
                                continue
                            if st.st_size <= 0 or st.st_size > MAX_FILE_BYTES:
                                continue
                            discovered[str(fp.resolve())] = (st.st_mtime, st.st_size)
                        except Exception:
                            continue

            # Keep the 400 most recent documents for fast, relevant RAG
            if len(discovered) > 400:
                top_items = sorted(discovered.items(), key=lambda kv: kv[1][0], reverse=True)[:400]
                discovered = dict(top_items)

            with self._db_lock:
                conn = self._connect()
                try:
                    existing = {
                        row[0]: (row[1], row[2])
                        for row in conn.execute("SELECT path, mtime, size FROM rag_files").fetchall()
                    }
                finally:
                    conn.close()

            # Remove files that were deleted or belong to disabled folders
            stale = [p for p in existing if p not in discovered]
            if stale:
                with self._db_lock:
                    conn = self._connect()
                    try:
                        for p in stale:
                            self._delete_file_rows(conn, p)
                            removed_files += 1
                        conn.commit()
                    finally:
                        conn.close()
                self._cache_dirty = True

            # Index new or modified files
            to_index = [
                (p, meta[0], meta[1])
                for p, meta in discovered.items()
                if p not in existing
                or abs(existing[p][0] - meta[0]) > 1.0
                or existing[p][1] != meta[1]
            ]

            total = len(to_index)
            for idx, (fp_str, mtime, size) in enumerate(to_index, 1):
                while time.monotonic() < self._user_busy_until:
                    self._progress = f"Paused for active voice/HUD ({idx}/{total})..."
                    time.sleep(1.5)
                fp = Path(fp_str)
                self._progress = f"Indexing {idx}/{total}: {fp.name}"
                text = _extract_text(fp)
                chunks = _chunk_text(text) if text else []
                if not chunks:
                    # Record empty/unreadable file so we don't re-try it every sync
                    with self._db_lock:
                        conn = self._connect()
                        try:
                            self._delete_file_rows(conn, fp_str)
                            conn.execute(
                                "INSERT OR REPLACE INTO rag_files(path, mtime, size, chunks, indexed_at) VALUES (?,?,?,?,?)",
                                (fp_str, mtime, size, 0, time.time()),
                            )
                            conn.commit()
                        finally:
                            conn.close()
                    continue

                vecs = []
                batch_size = 16
                for b in range(0, len(chunks), batch_size):
                    batch = chunks[b : b + batch_size]
                    vecs.extend(self._embed_batch(batch))

                if len(vecs) != len(chunks):
                    continue

                with self._db_lock:
                    conn = self._connect()
                    try:
                        self._delete_file_rows(conn, fp_str)
                        for ci, (ch, v) in enumerate(zip(chunks, vecs)):
                            cur = conn.execute(
                                "INSERT INTO rag_chunks(path, chunk_idx, text, vec) VALUES (?,?,?,?)",
                                (fp_str, ci, ch, v.astype(np.float32).tobytes()),
                            )
                            conn.execute(
                                "INSERT INTO rag_fts(rowid, text, path) VALUES (?,?,?)",
                                (cur.lastrowid, ch, fp_str),
                            )
                        conn.execute(
                            "INSERT OR REPLACE INTO rag_files(path, mtime, size, chunks, indexed_at) VALUES (?,?,?,?,?)",
                            (fp_str, mtime, size, len(chunks), time.time()),
                        )
                        conn.commit()
                    finally:
                        conn.close()
                added_files += 1
                self._cache_dirty = True

            self._last_sync = datetime.now().strftime("%H:%M:%S")
            self._progress = f"Synced ({added_files} updated, {removed_files} removed)"
            return {"ok": True, "updated": added_files, "removed": removed_files}
        except Exception as e:
            self._last_error = str(e)
            self._progress = f"Sync error: {e}"
            return {"ok": False, "error": str(e)}
        finally:
            self._indexing = False
            self._sync_lock.release()

    @staticmethod
    def _delete_file_rows(conn: sqlite3.Connection, path: str):
        rows = conn.execute("SELECT id, text, path FROM rag_chunks WHERE path = ?", (path,)).fetchall()
        for rid, txt, p in rows:
            conn.execute(
                "INSERT INTO rag_fts(rag_fts, rowid, text, path) VALUES ('delete', ?, ?, ?)",
                (rid, txt, p),
            )
        conn.execute("DELETE FROM rag_chunks WHERE path = ?", (path,))
        conn.execute("DELETE FROM rag_files WHERE path = ?", (path,))

    def _ensure_vector_cache(self):
        with self._cache_lock:
            if not self._cache_dirty and self._mat is not None:
                return
            with self._db_lock:
                conn = self._connect()
                try:
                    rows = conn.execute("SELECT id, path, text, vec FROM rag_chunks").fetchall()
                finally:
                    conn.close()
            if not rows:
                self._mat = np.zeros((0, 1024), dtype=np.float32)
                self._meta = []
                self._cache_dirty = False
                return
            vecs = [np.frombuffer(r[3], dtype=np.float32) for r in rows]
            self._mat = np.vstack(vecs)
            self._meta = [(r[0], r[1], r[2]) for r in rows]
            self._cache_dirty = False

    def search(self, query: str, top_k: int = 5) -> dict:
        q = (query or "").strip()
        if not q:
            return {"ok": False, "error": "Empty query", "results": []}
        t0 = time.monotonic()
        self._ensure_vector_cache()
        if self._mat is None or self._mat.shape[0] == 0:
            return {
                "ok": True,
                "results": [],
                "ms": 0,
                "note": "Knowledge base is empty. Tap SYNC RAG INDEX in 04 SYS first.",
            }

        rrf_scores: dict[int, float] = {}
        id_to_info: dict[int, tuple[str, str]] = {}

        # 1. Semantic cosine similarity (bge-m3)
        try:
            qvecs = self._embed_batch([q])
            if qvecs:
                qv = qvecs[0]
                with self._cache_lock:
                    mat = self._mat
                    meta = self._meta
                if mat.shape[1] == qv.shape[0]:
                    sims = mat @ qv
                    k = min(20, sims.shape[0])
                    top_idx = np.argpartition(sims, -k)[-k:]
                    top_idx = top_idx[np.argsort(sims[top_idx])[::-1]]
                    for rank, idx in enumerate(top_idx, 1):
                        if float(sims[idx]) < 0.22:
                            continue
                        rid, path, text = meta[idx]
                        rrf_scores[rid] = rrf_scores.get(rid, 0.0) + 0.72 / (40.0 + rank)
                        id_to_info[rid] = (path, text)
        except Exception:
            pass

        # 2. Keyword BM25 (SQLite FTS5)
        tokens = re.findall(r"[A-Za-z0-9_]{2,}", q)
        if tokens:
            fts_q = " OR ".join(f'"{t}"' for t in tokens[:8])
            with self._db_lock:
                conn = self._connect()
                try:
                    rows = conn.execute(
                        "SELECT rowid, path, text FROM rag_fts WHERE rag_fts MATCH ? ORDER BY bm25(rag_fts) LIMIT 15",
                        (fts_q,),
                    ).fetchall()
                    for rank, (rid, path, text) in enumerate(rows, 1):
                        rrf_scores[rid] = rrf_scores.get(rid, 0.0) + 0.28 / (40.0 + rank)
                        id_to_info[rid] = (path, text)
                except Exception:
                    pass
                finally:
                    conn.close()

        ranked = sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)[:top_k]
        results = []
        for rid, sc in ranked:
            path, text = id_to_info[rid]
            results.append({
                "file": Path(path).name,
                "path": path,
                "score": round(sc * 100.0, 2),
                "snippet": text[:900],
            })

        return {
            "ok": True,
            "query": q,
            "count": len(results),
            "results": results,
            "model": EMBED_MODEL,
            "ms": int((time.monotonic() - t0) * 1000),
        }

    def get_status(self) -> dict:
        with self._db_lock:
            conn = self._connect()
            try:
                files_cnt = conn.execute("SELECT COUNT(*) FROM rag_files WHERE chunks > 0").fetchone()[0]
                chunks_cnt = conn.execute("SELECT COUNT(*) FROM rag_chunks").fetchone()[0]
            finally:
                conn.close()
        return {
            "ok": True,
            "indexing": self._indexing,
            "files": files_cnt,
            "chunks": chunks_cnt,
            "model": EMBED_MODEL,
            "progress": self._progress,
            "last_sync": self._last_sync,
            "error": self._last_error,
            "folders": self.get_folders(),
        }
