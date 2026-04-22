"""
WEEK 1 - Smart Clipboard Manager
---------------------------------
What this does:
- Watches your clipboard every 500ms
- When something new is copied, saves it to a SQLite database
- Shows a system tray icon so you know it's running
- Runs as a proper multi-process daemon (P1 monitor + P2 saver)

Run it: python monitor.py
Stop it: Ctrl+C or right-click tray icon -> Quit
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

def clipboard_monitor(queue: multiprocessing.Queue):
    """
    P1: Polls clipboard every 500ms.
    When content changes, puts new entry into the queue.
    Runs at elevated OS priority.
    """

    # Elevate priority so this process is never starved
    try:
        proc = psutil.Process(os.getpid())
        proc.nice(-5)  # Higher priority (lower nice value = more CPU time)
        print(f"[P1] Monitor running at elevated priority (PID: {os.getpid()})")
    except psutil.AccessDenied:
        print("[P1] Could not elevate priority (run as admin for this). Continuing anyway.")

    last_content = ""

    while True:
        try:
            current = pyperclip.paste()

            # Only process if content actually changed and is not empty
            if current and current != last_content:
                last_content = current

                entry = {
                    "content":   current,
                    "timestamp": datetime.now().isoformat(),
                    "source":    get_active_window()
                }

                # Put in queue for P2 to save (blocks if queue is full — intentional)
                queue.put(entry)
                preview = current[:60].replace("\n", " ")
                print(f"[P1] Captured: '{preview}...' from '{entry['source']}'")

            time.sleep(0.5)  # Poll every 500ms

        except Exception as e:
            print(f"[P1] Error reading clipboard: {e}")
            time.sleep(1)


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

def db_saver(queue: multiprocessing.Queue):
    """
    P2 (stub for Week 1): Reads entries from queue and saves to SQLite.
    Next week this becomes the AI classifier.
    """
    print(f"[P2] Saver running (PID: {os.getpid()})")
    conn = sqlite3.connect(DB_PATH)

    while True:
        try:
            # Block until something arrives in the queue (timeout to allow clean shutdown)
            entry = queue.get(timeout=2)

            conn.execute(
                "INSERT INTO entries (content, source, timestamp) VALUES (?, ?, ?)",
                (entry["content"], entry["source"], entry["timestamp"])
            )
            conn.commit()

            # Count total entries and show
            count = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
            print(f"[P2] Saved entry #{count} to database")

        except Exception:
            # Timeout on queue.get is normal — just loop again
            continue


# ─────────────────────────────────────────────
# SYSTEM TRAY ICON
# ─────────────────────────────────────────────

def create_tray_icon():
    """Draw a simple colored square as our tray icon."""
    img = Image.new("RGB", (64, 64), color="#6366f1")  # Indigo square
    draw = ImageDraw.Draw(img)
    draw.rectangle([16, 16, 48, 48], fill="#ffffff")   # White inner square
    return img


def show_recent(queue_ref):
    """Menu action: print last 5 entries from DB to console."""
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


def run_tray(processes):
    """Run the system tray icon. Quitting here stops everything."""
    icon = pystray.Icon(
        "SCM",
        create_tray_icon(),
        "Smart Clipboard Manager",
        menu=pystray.Menu(
            pystray.MenuItem("Show Recent (console)", lambda: show_recent(None)),
            pystray.MenuItem("Quit", lambda: stop_all(icon, processes))
        )
    )
    icon.run()


def stop_all(icon, processes):
    """Graceful shutdown: terminate all processes then exit."""
    print("\n[MAIN] Shutting down...")
    for p in processes:
        p.terminate()
        p.join(timeout=3)
    icon.stop()
    sys.exit(0)


# ─────────────────────────────────────────────
# MAIN ENTRY POINT
# ─────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 50)
    print("  Smart Clipboard Manager — Week 1")
    print("  Running in background. Check system tray.")
    print("=" * 50)

    # Setup
    init_db()

    # Shared queue between P1 and P2 (max 50 items — backpressure)
    clipboard_queue = multiprocessing.Queue(maxsize=50)

    # Spawn processes
    p1 = multiprocessing.Process(target=clipboard_monitor, args=(clipboard_queue,), daemon=True)
    p2 = multiprocessing.Process(target=db_saver,          args=(clipboard_queue,), daemon=True)

    p1.start()
    p2.start()

    print(f"[MAIN] P1 Monitor started (PID: {p1.pid})")
    print(f"[MAIN] P2 Saver started   (PID: {p2.pid})")
    print("[MAIN] Right-click tray icon to quit\n")

    # Tray icon runs on main thread (required by most OSes)
    try:
        run_tray([p1, p2])
    except KeyboardInterrupt:
        print("\n[MAIN] Keyboard interrupt received")
        p1.terminate()
        p2.terminate()
