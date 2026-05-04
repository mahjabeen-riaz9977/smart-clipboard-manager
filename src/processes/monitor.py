"""
WEEK 2 - Smart Clipboard Manager
---------------------------------
What's new this week:
- This script now classifies every clipboard entry by type (URL, email, phone, code, text)
- Generates semantic embeddings using sentence-transformers
- Stores embeddings in ChromaDB for semantic search later
- Summaries generated for long entries (>500 chars)

Run it: python src/processes/monitor.py
Stop it: Right-click tray icon -> Quit  OR  Ctrl+C
"""

import multiprocessing
import sqlite3
import time
import os
import re
import signal
import sys
from datetime import datetime

import pyperclip
import psutil
from PIL import Image, ImageDraw
import pystray

stop_event = multiprocessing.Event()

DB_PATH     = "clipboard_history.db"
CHROMA_PATH = "data/chroma_db"


def init_db():
    os.makedirs("data", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entries (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            content   TEXT NOT NULL,
            source    TEXT,
            timestamp TEXT NOT NULL,
            category  TEXT DEFAULT 'uncategorized',
            summary   TEXT
        )
    """)
    conn.commit()
    conn.close()


def classify(text: str) -> str:
    text = text.strip()
    if re.match(r'https?://\S+', text) or re.match(r'www\.\S+\.\S+', text):
        return "url"
    if re.match(r'^[\w\.-]+@[\w\.-]+\.\w{2,}$', text.strip()):
        return "email"
    cleaned = re.sub(r'[\s\-\(\)\+]', '', text)
    if re.match(r'^\d{7,15}$', cleaned):
        return "phone"
    code_signals = [
        r'def\s+\w+\s*\(', r'function\s+\w+\s*\(', r'import\s+[\w\s,{}]+from',
        r'^\s*import\s+\w+', r'[{}\[\]]\s*$', r':\s*$', r'^\s*(const|let|var)\s+',
        r'^\s*#include', r'<\w+.*?>.*?</\w+>', r'SELECT\s+.+\s+FROM', r'=>', r'\(\)\s*{',
    ]
    for pattern in code_signals:
        if re.search(pattern, text, re.MULTILINE | re.IGNORECASE):
            return "code"
    if re.match(r'^[\d\s\.,\-\+%$€£]+$', text):
        return "number"
    return "text"


def summarize(text: str) -> str:
    sentences = re.split(r'(?<=[.!?])\s+', text.strip())
    summary = " ".join(sentences[:2])
    if len(summary) > 200:
        summary = summary[:200] + "..."
    return summary


def clipboard_monitor(queue: multiprocessing.Queue, stop_event: multiprocessing.Event):
    try:
        proc = psutil.Process(os.getpid())
        proc.nice(-5)
        print(f"[P1] Monitor running at elevated priority (PID: {os.getpid()})")
    except psutil.AccessDenied:
        print("[P1] Could not elevate priority. Continuing anyway.")

    last_content = ""
    while not stop_event.is_set():
        try:
            current = pyperclip.paste()
            if current and current != last_content:
                last_content = current
                entry = {
                    "content":   current,
                    "timestamp": datetime.now().isoformat(),
                    "source":    get_active_window()
                }
                try:
                    queue.put(entry, timeout=1)
                    preview = current[:60].replace("\n", " ")
                    print(f"[P1] Captured: '{preview}' from '{entry['source']}'")
                except Exception:
                    pass
            time.sleep(0.5)
        except Exception as e:
            if not stop_event.is_set():
                print(f"[P1] Error: {e}")
            time.sleep(1)
    print("[P1] Monitor stopped cleanly.")


def get_active_window() -> str:
    try:
        import pygetwindow as gw
        win = gw.getActiveWindow()
        return win.title if win else "Unknown"
    except Exception:
        return "Unknown"


def ai_classifier(queue: multiprocessing.Queue, stop_event: multiprocessing.Event):
    print(f"[P2] Classifier starting (PID: {os.getpid()})")
    print("[P2] Loading embedding model... (first run downloads ~90MB, be patient)")

    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer("all-MiniLM-L6-v2")
    print("[P2] Embedding model loaded.")

    import chromadb
    os.makedirs(CHROMA_PATH, exist_ok=True)
    chroma_client = chromadb.PersistentClient(path=CHROMA_PATH)
    collection = chroma_client.get_or_create_collection(
        name="clipboard_entries",
        metadata={"hnsw:space": "cosine"}
    )
    print("[P2] ChromaDB ready.")

    conn = sqlite3.connect(DB_PATH)
    print("[P2] Ready. Waiting for clipboard entries...\n")

    while not stop_event.is_set():
        try:
            entry = queue.get(timeout=1)
            content   = entry["content"]
            timestamp = entry["timestamp"]
            source    = entry["source"]

            category = classify(content)
            summary = summarize(content) if len(content) > 500 else None
            embedding = model.encode(content).tolist()

            cursor = conn.execute(
                "INSERT INTO entries (content, source, timestamp, category, summary) VALUES (?, ?, ?, ?, ?)",
                (content, source, timestamp, category, summary)
            )
            conn.commit()
            entry_id = str(cursor.lastrowid)

            collection.add(
                ids=[entry_id],
                embeddings=[embedding],
                documents=[content],
                metadatas=[{"source": source, "timestamp": timestamp, "category": category}]
            )

            count = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            print(f"[P2] Entry #{count} | category: {category:<8} | source: {source[:30]}")
            if summary:
                print(f"[P2]   Summary: {summary[:80]}")

        except Exception:
            continue

    while not queue.empty():
        try:
            entry = queue.get_nowait()
            category = classify(entry["content"])
            conn.execute(
                "INSERT INTO entries (content, source, timestamp, category) VALUES (?, ?, ?, ?)",
                (entry["content"], entry["source"], entry["timestamp"], category)
            )
            conn.commit()
        except Exception:
            break

    conn.close()
    print("[P2] Classifier stopped cleanly.")


def create_tray_icon():
    img = Image.new("RGB", (64, 64), color="#6366f1")
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, 48, 48], fill="#ffffff")
    return img


def show_recent():
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT content, source, timestamp, category FROM entries ORDER BY id DESC LIMIT 5"
    ).fetchall()
    conn.close()
    print("\n--- Last 5 Clipboard Entries ---")
    for i, (content, source, ts, category) in enumerate(rows, 1):
        preview = content[:80].replace("\n", " ")
        print(f"{i}. [{ts[:19]}] [{category}] from '{source}'")
        print(f"   {preview}\n")
    print("--------------------------------\n")


def show_stats():
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT category, COUNT(*) as count FROM entries GROUP BY category ORDER BY count DESC"
    ).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    conn.close()
    print("\n--- Clipboard Stats ---")
    print(f"Total entries: {total}")
    for category, count in rows:
        bar = "█" * count
        print(f"  {category:<12} {count:>3}  {bar}")
    print("-----------------------\n")


def stop_all(icon, processes):
    print("\n[MAIN] Shutting down...")
    stop_event.set()
    time.sleep(1.5)
    for p in processes:
        p.terminate()
        p.join(timeout=3)
    icon.stop()
    print("[MAIN] All processes stopped. Goodbye.")


def run_tray(processes):
    icon = pystray.Icon(
        "SCM",
        create_tray_icon(),
        "Smart Clipboard Manager",
        menu=pystray.Menu(
            pystray.MenuItem("Show Recent (console)", lambda: show_recent()),
            pystray.MenuItem("Show Stats (console)",  lambda: show_stats()),
            pystray.MenuItem("Quit", lambda: stop_all(icon, processes))
        )
    )
    icon.run()


def shutdown(processes):
    print("\n[MAIN] Ctrl+C received. Shutting down cleanly...")
    stop_event.set()
    time.sleep(1.5)
    for p in processes:
        p.terminate()
        p.join(timeout=3)
    print("[MAIN] All processes stopped. Goodbye.")
    sys.exit(0)


if __name__ == "__main__":
    print("=" * 50)
    print("  Smart Clipboard Manager — Week 2")
    print("  Classifier + Embeddings active.")
    print("  First run: model downloads ~90MB.")
    print("=" * 50)

    init_db()

    clipboard_queue = multiprocessing.Queue(maxsize=50)

    p1 = multiprocessing.Process(target=clipboard_monitor, args=(clipboard_queue, stop_event), daemon=True)
    p2 = multiprocessing.Process(target=ai_classifier,     args=(clipboard_queue, stop_event), daemon=True)

    p1.start()
    p2.start()

    print(f"[MAIN] P1 Monitor    started (PID: {p1.pid})")
    print(f"[MAIN] P2 Classifier started (PID: {p2.pid})")
    print("[MAIN] Right-click tray icon to quit\n")

    signal.signal(signal.SIGINT, lambda sig, frame: shutdown([p1, p2]))

    try:
        run_tray([p1, p2])
    except Exception:
        shutdown([p1, p2])
