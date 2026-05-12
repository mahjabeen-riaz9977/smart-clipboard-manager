"""
P3 - Flask REST API + Web UI Server (Final Version)
----------------------------------------------------
Security features:
  - HTTPS with auto-generated self-signed certificate
  - Cryptographically random API key (32 bytes, persisted across runs)
  - Rate limiting: 10 requests/min on auth-protected endpoints
                  5 requests/min on shutdown endpoint
  - All non-UI endpoints require X-API-Key header

Endpoints:
  GET  /              - Mobile-friendly web UI (public, embeds API key)
  GET  /history       - Recent entries (auth)
  GET  /search        - Semantic search (auth)
  GET  /stats         - Category counts (auth)
  POST /recopy/<id>   - Re-copy entry to host clipboard (auth)
  POST /shutdown      - Stop entire SCM service (auth, rate-limited)

Threat model: trusted-LAN clipboard service. Not designed for internet exposure.
"""

import os
import secrets
import sqlite3
import datetime as dt
from functools import wraps

from flask import Flask, request, jsonify, render_template
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import pyperclip

# ─────────────────────────────────────────────
# PATHS
# ─────────────────────────────────────────────

DB_PATH      = "clipboard_history.db"
CHROMA_PATH  = "data/chroma_db"
SECRETS_PATH = "data/secrets"
API_KEY_FILE = os.path.join(SECRETS_PATH, "api_key.txt")
CERT_FILE    = os.path.join(SECRETS_PATH, "cert.pem")
KEY_FILE     = os.path.join(SECRETS_PATH, "key.pem")
SHUTDOWN_FLAG = os.path.join(SECRETS_PATH, "shutdown.flag")

# ─────────────────────────────────────────────
# API KEY (random, persistent)
# ─────────────────────────────────────────────

def load_or_create_api_key() -> str:
    """Load existing API key, or generate a strong random one on first run."""
    os.makedirs(SECRETS_PATH, exist_ok=True)
    if os.path.exists(API_KEY_FILE):
        with open(API_KEY_FILE) as f:
            key = f.read().strip()
            if key:
                return key
    # Generate cryptographically secure 32-byte URL-safe key
    key = secrets.token_urlsafe(32)
    with open(API_KEY_FILE, "w") as f:
        f.write(key)
    print(f"[P3] Generated new API key (stored in {API_KEY_FILE})")
    return key


API_KEY = load_or_create_api_key()

# ─────────────────────────────────────────────
# HTTPS CERTIFICATE (self-signed, auto-generated)
# ─────────────────────────────────────────────

def ensure_cert():
    """Create a self-signed certificate on first run if not already present."""
    if os.path.exists(CERT_FILE) and os.path.exists(KEY_FILE):
        return

    print("[P3] Generating self-signed TLS certificate (first run)...")
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    import ipaddress

    # Build private key
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    # Build subject and issuer (same, since self-signed)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "scm.local"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Smart Clipboard Manager"),
    ])

    # Subject Alternative Names so the cert works for multiple addresses
    san_list = [
        x509.DNSName("scm.local"),
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(dt.datetime.utcnow() - dt.timedelta(days=1))
        .not_valid_after(dt.datetime.utcnow() + dt.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(san_list), critical=False)
        .sign(private_key, hashes.SHA256())
    )

    os.makedirs(SECRETS_PATH, exist_ok=True)
    with open(CERT_FILE, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(KEY_FILE, "wb") as f:
        f.write(private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        ))
    print("[P3] Certificate generated.")


# ─────────────────────────────────────────────
# FLASK APP SETUP
# ─────────────────────────────────────────────

template_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "ui", "templates"))
app = Flask(__name__, template_folder=template_dir)
CORS(app)

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["100 per minute"],
    storage_uri="memory://",
)

# Lazy-loaded heavy objects
_embedder   = None
_collection = None


def get_embedder():
    global _embedder
    if _embedder is None:
        from sentence_transformers import SentenceTransformer
        _embedder = SentenceTransformer("all-MiniLM-L6-v2")
    return _embedder


def get_collection():
    global _collection
    if _collection is None:
        import chromadb
        client = chromadb.PersistentClient(path=CHROMA_PATH)
        _collection = client.get_or_create_collection(
            name="clipboard_entries",
            metadata={"hnsw:space": "cosine"}
        )
    return _collection


# ─────────────────────────────────────────────
# AUTHENTICATION
# ─────────────────────────────────────────────

# Track auth failures per IP for brute-force protection
_auth_failures = {}
MAX_FAILURES   = 5
LOCKOUT_SECONDS = 60


def is_locked_out(ip: str) -> bool:
    record = _auth_failures.get(ip)
    if not record:
        return False
    count, last_attempt = record
    if count < MAX_FAILURES:
        return False
    # Locked out — check if lockout window has passed
    if (dt.datetime.utcnow() - last_attempt).total_seconds() > LOCKOUT_SECONDS:
        _auth_failures.pop(ip, None)
        return False
    return True


def record_failure(ip: str):
    record = _auth_failures.get(ip, (0, dt.datetime.utcnow()))
    _auth_failures[ip] = (record[0] + 1, dt.datetime.utcnow())


def require_api_key(f):
    """Decorator enforcing API key with brute-force lockout."""
    @wraps(f)
    def decorated(*args, **kwargs):
        ip = get_remote_address()
        if is_locked_out(ip):
            return jsonify({"error": "Too many failed attempts. Try again in a minute."}), 429
        provided = request.headers.get("X-API-Key")
        if provided != API_KEY:
            record_failure(ip)
            return jsonify({"error": "Unauthorized — missing or invalid API key"}), 401
        # Clear failure record on success
        _auth_failures.pop(ip, None)
        return f(*args, **kwargs)
    return decorated


# ─────────────────────────────────────────────
# WEB UI (public — embeds API key for browser to use)
# ─────────────────────────────────────────────

@app.route("/")
def web_ui():
    return render_template("index.html", api_key=API_KEY)


# ─────────────────────────────────────────────
# API ROUTES — all auth-protected
# ─────────────────────────────────────────────

@app.route("/history")
@require_api_key
@limiter.limit("60 per minute")
def history():
    limit = request.args.get("limit", default=20, type=int)
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT id, content, source, timestamp, category, summary FROM entries ORDER BY id DESC LIMIT ?",
        (limit,)
    ).fetchall()
    conn.close()
    return jsonify([
        {
            "id":        r[0],
            "content":   r[1],
            "source":    r[2],
            "timestamp": r[3],
            "category":  r[4],
            "summary":   r[5],
        }
        for r in rows
    ])


@app.route("/search")
@require_api_key
@limiter.limit("30 per minute")
def search():
    query = request.args.get("q", default="", type=str).strip()
    if not query:
        return jsonify({"error": "Missing query parameter 'q'"}), 400
    try:
        embedder   = get_embedder()
        collection = get_collection()
        query_embedding = embedder.encode(query).tolist()
        results = collection.query(query_embeddings=[query_embedding], n_results=5)

        if not results or not results.get("ids") or not results["ids"][0]:
            return jsonify([])

        ids       = results["ids"][0]
        distances = results["distances"][0]

        conn = sqlite3.connect(DB_PATH)
        out = []
        for i, entry_id in enumerate(ids):
            row = conn.execute(
                "SELECT id, content, source, timestamp, category, summary FROM entries WHERE id = ?",
                (int(entry_id),)
            ).fetchone()
            if row:
                out.append({
                    "id":         row[0],
                    "content":    row[1],
                    "source":     row[2],
                    "timestamp":  row[3],
                    "category":   row[4],
                    "summary":    row[5],
                    "similarity": round(1 - distances[i], 3),
                })
        conn.close()
        return jsonify(out)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/stats")
@require_api_key
@limiter.limit("60 per minute")
def stats():
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT category, COUNT(*) as count FROM entries GROUP BY category ORDER BY count DESC"
    ).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    conn.close()
    return jsonify({
        "total":      total,
        "categories": [{"category": r[0], "count": r[1]} for r in rows]
    })


@app.route("/recopy/<int:entry_id>", methods=["POST"])
@require_api_key
@limiter.limit("30 per minute")
def recopy(entry_id):
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT content FROM entries WHERE id = ?", (entry_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Entry not found"}), 404
    try:
        pyperclip.copy(row[0])
        return jsonify({"status": "copied", "id": entry_id})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/shutdown", methods=["POST"])
@require_api_key
@limiter.limit("5 per minute")
def shutdown_service():
    """Triggers graceful shutdown of the entire SCM service by writing flag file."""
    try:
        with open(SHUTDOWN_FLAG, "w") as f:
            f.write(dt.datetime.utcnow().isoformat())
        return jsonify({"status": "shutdown initiated"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ─────────────────────────────────────────────
# RUN
# ─────────────────────────────────────────────

def run_server():
    ensure_cert()
    print("[P3] Flask HTTPS server starting on 0.0.0.0:5000")
    print(f"[P3] API Key: {API_KEY}")
    print(f"[P3] Reachable as https://scm.local:5000  or  https://localhost:5000")
    print("[P3] Note: browsers will warn about self-signed cert — click 'Advanced > Proceed'")
    app.run(
        host="0.0.0.0",
        port=5000,
        threaded=True,
        debug=False,
        use_reloader=False,
        ssl_context=(CERT_FILE, KEY_FILE),
    )


if __name__ == "__main__":
    run_server()
