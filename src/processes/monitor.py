"""
WEEK 3+ FINAL - Smart Clipboard Manager
----------------------------------------
Final feature set:
- P1 Monitor, P2 Classifier, P3 API+UI server (3 processes)
- HTTPS with auto-generated self-signed certificate
- Cryptographically random API key (regenerated on first run)
- Rate limiting on failed auth attempts (brute-force protection)
- mDNS broadcast: server reachable at https://scm.local:5000
- Web UI quit button (with confirmation)
- Mobile-friendly dark themed search UI

Run it:  python src/processes/monitor.py
Stop it: Quit button in web UI, OR right-click tray -> Quit, OR Ctrl+C
"""

import multiprocessing
import sqlite3
import time
import os
import re
import signal
import sys
import socket
from datetime import datetime

import pyperclip
import psutil
from PIL import Image, ImageDraw
import pystray

# Shared shutdown event across processes
stop_event = multiprocessing.Event()

DB_PATH       = "clipboard_history.db"
CHROMA_PATH   = "data/chroma_db"
SECRETS_PATH  = "data/secrets"
API_KEY_FILE  = os.path.join(SECRETS_PATH, "api_key.txt")
CERT_FILE     = os.path.join(SECRETS_PATH, "cert.pem")
KEY_FILE      = os.path.join(SECRETS_PATH, "key.pem")
SHUTDOWN_FLAG = os.path.join(SECRETS_PATH, "shutdown.flag")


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
    print("[P2] Loading embedding model...")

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

    conn.close()
    print("[P2] Classifier stopped cleanly.")


def api_server_runner(stop_event: multiprocessing.Event):
    """P3: Runs the Flask HTTPS REST API + Web UI server."""
    print(f"[P3] API Server starting (PID: {os.getpid()})")
    import sys as _sys, os as _os
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
    from api_server import run_server
    run_server()


def mdns_broadcaster(stop_event: multiprocessing.Event):
    """Advertises 'scm.local' on the network via mDNS so clients can find us by name."""
    try:
        from zeroconf import ServiceInfo, Zeroconf

        local_ip = get_local_ip()
        ip_bytes = socket.inet_aton(local_ip)

        info = ServiceInfo(
            "_https._tcp.local.",
            "Smart Clipboard Manager._https._tcp.local.",
            addresses=[ip_bytes],
            port=5000,
            properties={"path": "/"},
            server="scm.local.",
        )
        zc = Zeroconf()
        zc.register_service(info)
        print(f"[mDNS] Broadcasting as 'scm.local' -> {local_ip}:5000")

        # Wait until shutdown
        while not stop_event.is_set():
            time.sleep(1)

        zc.unregister_service(info)
        zc.close()
        print("[mDNS] Stopped cleanly.")
    except Exception as e:
        print(f"[mDNS] Could not start: {e}")


def get_local_ip() -> str:
    """Best-effort attempt to find the LAN IP address."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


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
        bar = "#" * count
        print(f"  {category:<12} {count:>3}  {bar}")
    print("-----------------------\n")


def show_url():
    local_ip = get_local_ip()
    api_key = "unknown"
    try:
        if os.path.exists(API_KEY_FILE):
            with open(API_KEY_FILE) as f:
                api_key = f.read().strip()
    except Exception:
        pass
    print("\n--- Web UI Access ---")
    print(f"Friendly:  https://scm.local:5000")
    print(f"Local:     https://localhost:5000")
    print(f"Phone:     https://{local_ip}:5000")
    print(f"API Key:   {api_key}")
    print("Note: browsers will warn about self-signed cert — click 'Advanced > Proceed'")
    print("---------------------\n")


def stop_all(icon, processes):
    print("\n[MAIN] Shutting down...")
    stop_event.set()
    time.sleep(1.5)
    for p in processes:
        p.terminate()
        p.join(timeout=3)
    if icon:
        icon.stop()
    print("[MAIN] All processes stopped. Goodbye.")


def run_tray(processes):
    icon = pystray.Icon(
        "SCM",
        create_tray_icon(),
        "Smart Clipboard Manager",
        menu=pystray.Menu(
            pystray.MenuItem("Show URL & API Key",    lambda: show_url()),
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


def watch_shutdown_flag(processes, icon_ref):
    """Watches for the shutdown flag file written by the API /shutdown endpoint."""
    import threading
    def watcher():
        while not stop_event.is_set():
            if os.path.exists(SHUTDOWN_FLAG):
                try:
                    os.remove(SHUTDOWN_FLAG)
                except Exception:
                    pass
                print("\n[MAIN] Shutdown requested from web UI.")
                stop_all(icon_ref[0] if icon_ref else None, processes)
                os._exit(0)
            time.sleep(1)
    t = threading.Thread(target=watcher, daemon=True)
    t.start()


if __name__ == "__main__":
    print("=" * 50)
    print("  Smart Clipboard Manager")
    print("  HTTPS + Auth + mDNS + Distributed UI")
    print("=" * 50)

    os.makedirs(SECRETS_PATH, exist_ok=True)
    # Clean up stale shutdown flag from previous run if any
    if os.path.exists(SHUTDOWN_FLAG):
        try:
            os.remove(SHUTDOWN_FLAG)
        except Exception:
            pass

    init_db()

    clipboard_queue = multiprocessing.Queue(maxsize=50)

    p1 = multiprocessing.Process(target=clipboard_monitor, args=(clipboard_queue, stop_event), daemon=True)
    p2 = multiprocessing.Process(target=ai_classifier,     args=(clipboard_queue, stop_event), daemon=True)
    p3 = multiprocessing.Process(target=api_server_runner, args=(stop_event,),                  daemon=True)
    p4 = multiprocessing.Process(target=mdns_broadcaster,  args=(stop_event,),                  daemon=True)

    p1.start()
    p2.start()
    p3.start()
    p4.start()

    processes = [p1, p2, p3, p4]

    print(f"[MAIN] P1 Monitor       started (PID: {p1.pid})")
    print(f"[MAIN] P2 Classifier    started (PID: {p2.pid})")
    print(f"[MAIN] P3 API Server    started (PID: {p3.pid})")
    print(f"[MAIN] P4 mDNS          started (PID: {p4.pid})")
    print("[MAIN] Right-click tray icon for URL & API Key\n")

    signal.signal(signal.SIGINT, lambda sig, frame: shutdown(processes))

    # Hold icon ref so the shutdown watcher can stop it too
    icon_ref = [None]
    watch_shutdown_flag(processes, icon_ref)

    try:
        # Tray must run on the main thread
        icon = pystray.Icon(
            "SCM",
            create_tray_icon(),
            "Smart Clipboard Manager",
            menu=pystray.Menu(
                pystray.MenuItem("Show URL & API Key",    lambda: show_url()),
                pystray.MenuItem("Show Recent (console)", lambda: show_recent()),
                pystray.MenuItem("Show Stats (console)",  lambda: show_stats()),
                pystray.MenuItem("Quit", lambda: stop_all(icon, processes))
            )
        )
        icon_ref[0] = icon
        icon.run()
    except Exception:
        shutdown(processes)
