"""
WEEK 1 - Smart Clipboard Manager
---------------------------------
What this does:
- Watches your clipboard every 500ms
- When something new is copied, saves it to a SQLite database
- Shows a system tray icon so you know it's running
- Runs as a proper multi-process daemon (P1 monitor + P2 saver)

Run it: python monitor.py
Stop it: Right-click tray icon -> Quit  (cleanest way)
         OR Ctrl+C (also clean now)
"""

import multiprocessing
import sqlite3
import time
import os
import signal
import sys
from datetime import datetime

import pyperclip
import psutil
from PIL import Image, ImageDraw
import pystray

# ─────────────────────────────────────────────
# GLOBAL STOP EVENT — shared across processes
# ─────────────────────────────────────────────
stop_event = multiprocessing.Event()

# ─────────────────────────────────────────────
# DATABASE SETUP
# ─────────────────────────────────────────────

DB_PATH = "clipboard_history.db"

def init_db():
    """Create the database and table if they don't exist."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entries (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            content   TEXT NOT NULL,
            source    TEXT,
            timestamp TEXT NOT NULL,
            category  TEXT DEFAULT 'uncategorized'
        )
    """)
    conn.commit()
    conn.close()

# ─────────────────────────────────────────────
# P1 — CLIPBOARD MONITOR PROCESS
# ─────────────────────────────────────────────

def clipboard_monitor(queue: multiprocessing.Queue, stop_event: multiprocessing.Event):
    """
    P1: Polls clipboard every 500ms.
    When content changes, puts new entry into the queue.
    Runs at elevated OS priority.
    """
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
                    print(f"[P1] Captured: '{preview}...' from '{entry['source']}'")
                except Exception:
                    pass  # Queue full — skip this entry rather than block

            time.sleep(0.5)

        except Exception as e:
            if not stop_event.is_set():
                print(f"[P1] Error reading clipboard: {e}")
            time.sleep(1)

    print("[P1] Monitor stopped cleanly.")


def get_active_window() -> str:
    """Get the title of the currently active window."""
    try:
        import pygetwindow as gw
        win = gw.getActiveWindow()
        return win.title if win else "Unknown"
    except Exception:
        return "Unknown"


# ─────────────────────────────────────────────
# P2 — DATABASE SAVER PROCESS
# ─────────────────────────────────────────────

def db_saver(queue: multiprocessing.Queue, stop_event: multiprocessing.Event):
    """
    P2: Reads entries from queue and saves to SQLite.
    Next week this becomes the AI classifier.
    """
    print(f"[P2] Saver running (PID: {os.getpid()})")
    conn = sqlite3.connect(DB_PATH)

    while not stop_event.is_set():
        try:
            entry = queue.get(timeout=1)
            conn.execute(
                "INSERT INTO entries (content, source, timestamp) VALUES (?, ?, ?)",
                (entry["content"], entry["source"], entry["timestamp"])
            )
            conn.commit()
            count = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            print(f"[P2] Saved entry #{count} to database")

        except Exception:
            continue  # Timeout is normal — just loop again

    # Drain any remaining items in the queue before exiting
    while not queue.empty():
        try:
            entry = queue.get_nowait()
            conn.execute(
                "INSERT INTO entries (content, source, timestamp) VALUES (?, ?, ?)",
                (entry["content"], entry["source"], entry["timestamp"])
            )
            conn.commit()
        except Exception:
            break

    conn.close()
    print("[P2] Saver stopped cleanly.")


# ─────────────────────────────────────────────
# SYSTEM TRAY ICON
# ─────────────────────────────────────────────

def create_tray_icon():
    """Draw a simple colored square as our tray icon."""
    img = Image.new("RGB", (64, 64), color="#6366f1")
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, 48, 48], fill="#ffffff")
    return img


def show_recent():
    """Print last 5 entries from DB to console."""
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT content, source, timestamp FROM entries ORDER BY id DESC LIMIT 5"
    ).fetchall()
    conn.close()

    print("\n--- Last 5 Clipboard Entries ---")
    for i, (content, source, ts) in enumerate(rows, 1):
        preview = content[:80].replace("\n", " ")
        print(f"{i}. [{ts[:19]}] from '{source}'\n   {preview}\n")
    print("--------------------------------\n")


def stop_all(icon, processes):
    """Graceful shutdown triggered from tray icon."""
    print("\n[MAIN] Shutting down...")
    stop_event.set()
    time.sleep(1.5)
    for p in processes:
        p.terminate()
        p.join(timeout=3)
    icon.stop()
    print("[MAIN] All processes stopped. Goodbye.")


def run_tray(processes):
    """Run the system tray icon."""
    icon = pystray.Icon(
        "SCM",
        create_tray_icon(),
        "Smart Clipboard Manager",
        menu=pystray.Menu(
            pystray.MenuItem("Show Recent (console)", lambda: show_recent()),
            pystray.MenuItem("Quit", lambda: stop_all(icon, processes))
        )
    )
    icon.run()


# ─────────────────────────────────────────────
# MAIN ENTRY POINT
# ─────────────────────────────────────────────

def shutdown(processes):
    """Clean shutdown for Ctrl+C."""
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
    print("  Smart Clipboard Manager — Week 1")
    print("  Running in background. Check system tray.")
    print("  Stop: Right-click tray icon -> Quit")
    print("=" * 50)

    init_db()

    clipboard_queue = multiprocessing.Queue(maxsize=50)

    p1 = multiprocessing.Process(target=clipboard_monitor, args=(clipboard_queue, stop_event), daemon=True)
    p2 = multiprocessing.Process(target=db_saver,          args=(clipboard_queue, stop_event), daemon=True)

    p1.start()
    p2.start()

    print(f"[MAIN] P1 Monitor started (PID: {p1.pid})")
    print(f"[MAIN] P2 Saver started   (PID: {p2.pid})")
    print("[MAIN] Right-click tray icon to quit\n")

    # Handle Ctrl+C cleanly
    signal.signal(signal.SIGINT, lambda sig, frame: shutdown([p1, p2]))

    try:
        run_tray([p1, p2])
    except Exception:
        shutdown([p1, p2])