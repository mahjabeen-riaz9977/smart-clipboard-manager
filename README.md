# Smart Clipboard Manager

A distributed, AI-powered clipboard history manager that runs entirely locally on your machine and is accessible from any device on your network.

> **Course Project — Advanced Operating Systems**

---

## What It Does

The system clipboard normally stores only one item at a time — every new copy destroys the previous one. SCM solves this by running a background service that:

- **Captures everything you copy** automatically, with timestamp and source app
- **Classifies entries by type** (URL, email, phone, code, number, plain text)
- **Generates semantic embeddings** of each entry for meaning-based search
- **Summarizes long entries** automatically (anything over 500 characters)
- **Serves a web UI** accessible from any device on the same WiFi network — search, copy, and manage history from your phone, tablet, or another laptop

All processing is **fully local**. Your clipboard data never leaves your machine.

---

## Architecture

The application runs as four cooperating processes managed by the OS:

```
┌──────────────┐   IPC Queue   ┌──────────────┐
│  P1 Monitor  │ ─────────────►│ P2 Classifier│
│  Clipboard   │               │  + Embedder  │
│  poller      │               └──────┬───────┘
└──────────────┘                      │
                                      ▼
                                 ┌────────────┐
                                 │  SQLite +  │
                                 │  ChromaDB  │
                                 └─────┬──────┘
                                       │
                                       ▼
┌──────────────┐               ┌──────────────┐
│  P4 mDNS     │               │ P3 HTTPS API │
│  Broadcaster │               │ + Web UI     │
│ (scm.local)  │               │ port 5000    │
└──────────────┘               └──────┬───────┘
                                      │
                              Phone / Laptop browser
                              on same WiFi network
```

| Process | Role |
|---|---|
| **P1 Monitor** | Polls clipboard every 500ms, queues new entries (runs at elevated OS priority) |
| **P2 Classifier** | Classifies content, generates vector embeddings, persists to storage |
| **P3 API Server** | HTTPS REST API + web UI server on port 5000 |
| **P4 mDNS Broadcaster** | Advertises the service as `scm.local` on the LAN |

---

## Security

| Feature | Implementation |
|---|---|
| **HTTPS** | Self-signed TLS certificate auto-generated on first run (valid for 1 year) |
| **API Authentication** | Cryptographically random 32-byte API key required on every API request |
| **Rate Limiting** | Per-IP request limits on every endpoint (60/min reads, 30/min writes, 5/min shutdown) |
| **Brute-force protection** | IP locked out for 60 seconds after 5 failed auth attempts |

⚠️ **Threat model:** trusted LAN clipboard service. Not designed for internet exposure — that would require certificates from a real CA and broader hardening.

---

## Requirements

- **Python** 3.10 or later
- **Operating System** — tested on Windows 11; should work on macOS and Linux
- **RAM** — at least 4 GB free (sentence-transformer model uses ~500 MB)
- **Disk** — ~500 MB for model + dependencies

### Linux-specific dependency

`pyperclip` needs a clipboard backend installed:
```bash
sudo apt-get install xclip
```

---

## Setup

### 1. Clone and create a virtual environment

```bash
git clone <your-repo-url>
cd smart-clipboard-manager

python -m venv venv

# Windows
venv\Scripts\activate

# macOS / Linux
source venv/bin/activate
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

This installs Flask, sentence-transformers, ChromaDB, zeroconf, cryptography, and supporting libraries. First install takes 3-5 minutes.

### 3. Run

```bash
python src/processes/monitor.py
```

On first run:
- The embedding model (~90 MB) downloads automatically
- A self-signed TLS certificate is generated under `data/secrets/`
- A random API key is generated and stored under `data/secrets/api_key.txt`

You'll see:
```
[MAIN] P1 Monitor       started
[MAIN] P2 Classifier    started
[MAIN] P3 API Server    started
[MAIN] P4 mDNS          started
[P3] Flask HTTPS server starting on 0.0.0.0:5000
```

---

## Accessing the Web UI

Three ways to access the UI:

| Method | URL | When to use |
|---|---|---|
| Friendly name | `https://scm.local:5000` | If your device supports mDNS (most modern devices) |
| Localhost | `https://localhost:5000` | From the host machine only |
| Direct IP | `https://192.168.x.x:5000` | Fallback — find IP via the tray menu or `ipconfig` |

**Right-click the tray icon → "Show URL & API Key"** to see all access URLs and the current API key.

⚠️ Because the TLS certificate is self-signed, your browser will warn that the connection is not trusted. This is expected — click **Advanced → Proceed**. The connection is still encrypted; the certificate just isn't signed by a public authority.

---

## Stopping the Service

Any of these methods work:

| Method | How |
|---|---|
| **Web UI** | Click **"Stop SCM Service"** at the bottom of any page → confirm |
| **Tray icon** | Right-click tray icon → **Quit** |
| **Terminal** | Press **Ctrl+C** in the running terminal |

All three methods perform a graceful shutdown: drain the queue, close database connections, deregister mDNS, and terminate all four processes.

---

## File Structure

```
smart-clipboard-manager/
├── src/
│   ├── processes/
│   │   ├── monitor.py        # Main entry point; spawns P1, P2, P3, P4
│   │   └── api_server.py     # P3 Flask HTTPS server with all REST endpoints
│   └── ui/
│       └── templates/
│           └── index.html    # Dark-themed mobile-friendly web UI
├── data/                     # Created at runtime (gitignored)
│   ├── chroma_db/           # Vector embeddings database
│   └── secrets/
│       ├── api_key.txt      # Random API key (generated on first run)
│       ├── cert.pem         # TLS certificate (auto-generated)
│       └── key.pem          # TLS private key (auto-generated)
├── clipboard_history.db      # SQLite metadata store (gitignored)
├── requirements.txt
├── .gitignore
└── README.md
```

---

## API Reference

All API endpoints require the `X-API-Key` header. The web UI embeds it automatically.

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/` | Serve the web UI (public) |
| `GET` | `/history?limit=N` | List most recent N entries (default 20) |
| `GET` | `/search?q=<query>` | Semantic search — returns top 5 by similarity |
| `GET` | `/stats` | Total count and breakdown by category |
| `POST` | `/recopy/<id>` | Re-copy a past entry to the host machine clipboard |
| `POST` | `/shutdown` | Gracefully stop the entire SCM service |

### Example: search via curl

```bash
API_KEY=$(cat data/secrets/api_key.txt)
curl -k -H "X-API-Key: $API_KEY" \
     "https://localhost:5000/search?q=python%20function"
```

(`-k` is required because the certificate is self-signed.)

---

## Technology Stack

| Component | Purpose |
|---|---|
| Python 3 multiprocessing | Process isolation, IPC queues |
| pyperclip | Cross-platform clipboard access |
| pygetwindow | Source app context capture |
| sentence-transformers (all-MiniLM-L6-v2) | Semantic text embeddings |
| ChromaDB | Local vector store with cosine-similarity search |
| SQLite | Metadata storage |
| Flask + Flask-CORS + Flask-Limiter | REST API server with rate limiting |
| cryptography | Self-signed TLS certificate generation |
| zeroconf | mDNS / Bonjour service advertisement |
| pystray + Pillow | System tray icon |
| psutil | Process priority management |

---

## Known Limitations

- mDNS / `scm.local` resolution depends on the client device. Most modern Windows, macOS, and iOS devices support it out of the box; some older Android devices and restrictive corporate networks may not.
- Password manager clipboard contents are captured like any other clipboard event. If this is a concern, the password manager app's window title can be added to an exclusion list (future enhancement).
- The self-signed certificate must be manually trusted in browsers on each device, or the warning dismissed each session.

---

## License

Course project. For educational use only.
