"""Upload service for the Batear dataset. Recordings wait in private storage for review.

STORE_DIR=path     keep uploads in a local folder (development)
BUCKET=name        keep uploads in a private Google Cloud Storage bucket

Run one process only: what is waiting is kept in memory. See deploy/README.md.
"""
import ipaddress, json, os, re, secrets, shutil, threading, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_from_directory

MB = 1024 * 1024
MAX_FILE, MAX_FILES, MAX_TOTAL = 200 * MB, 20, 1024 * MB
MAX_WAITING = int(os.environ.get("MAX_WAITING_MB", 10240)) * MB   # everything not reviewed yet
VISITOR_DAY, VISITOR_TIMES = 2048 * MB, 20      # per address and day, so that one visitor cannot fill the space
ABANDONED = timedelta(hours=3)     # upload links stop working after two
ID = re.compile(r"\d{8}-[0-9a-f]{16}")
AUDIO = {"wav", "flac", "mp3", "m4a", "aac", "ogg", "opus"}
ORIGINS = set(filter(None, os.environ.get("ORIGINS", "").split(",")))
CHOICES = {
    "kind": {"drone", "none", "unsure"},
    "flight": {"", "hover", "pass", "mixed"},
    "distance": {"", "0-10", "10-30", "30-80", "80+"},
    "place": {"quiet", "city", "indoor", "other"},
}
TEXT = {"model": 80, "device": 80, "credit": 80, "note": 1000}


class LocalStore:
    refresh = 0     # seconds that the list of waiting submissions may be out of date

    def __init__(self, root):
        self.root = Path(root)

    def write(self, name, data):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1))

    def read(self, name):
        p = self.root / name
        return json.loads(p.read_text()) if p.is_file() else None

    def size(self, name):
        p = self.root / name
        return p.stat().st_size if p.is_file() else None

    def waiting(self):
        """{id: (plan, finished time or None)}"""
        return {p.parent.name: (json.loads(p.read_text()), (self.read(f"pending/{p.parent.name}/ready.json") or {}).get("finished_utc"))
                for p in self.root.glob("pending/*/plan.json")}

    def drop(self, sid):
        shutil.rmtree(self.root / "pending" / sid)

    def fetch(self, name, out):
        shutil.copyfile(self.root / name, out)

    def remove(self, name):
        (self.root / name).unlink(missing_ok=True)

    def upload_target(self, name, size):
        return {"url": f"/dev-upload/{name}", "headers": {}}


class CloudStore:
    refresh = 600     # listing costs money; only the review page changes anything behind our back

    def __init__(self, bucket):
        import google.auth
        from google.cloud import storage
        self.credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        self.bucket = storage.Client(project="batear", credentials=self.credentials).bucket(bucket)
        self.known = {}     # these files never change once written

    def write(self, name, data):
        self.bucket.blob(name).upload_from_string(json.dumps(data, ensure_ascii=False, indent=1), "application/json")

    def read(self, name):
        b = self.bucket.get_blob(name)
        return json.loads(b.download_as_bytes()) if b else None

    def size(self, name):
        b = self.bucket.get_blob(name)
        return b.size if b else None

    def waiting(self):
        """{id: (plan, finished time or None)}"""
        blobs = {b.name: b for b in self.bucket.list_blobs(prefix="pending/") if b.name.endswith((".json"))}
        self.known = {n: v for n, v in self.known.items() if n in blobs}

        def load(n):
            if n in blobs and n not in self.known:
                self.known[n] = json.loads(blobs[n].download_as_bytes())
            return self.known.get(n, {})
        return {n.split("/")[1]: (load(n), load(n.replace("plan.json", "ready.json")).get("finished_utc"))
                for n in blobs if n.endswith("/plan.json")}

    def drop(self, sid):
        for b in self.bucket.list_blobs(prefix=f"pending/{sid}/"):
            b.delete()

    def fetch(self, name, out):
        self.bucket.blob(name).download_to_filename(str(out))

    def remove(self, name):
        if b := self.bucket.get_blob(name):
            b.delete()

    def upload_target(self, name, size):
        # Storage itself rejects anything but this exact size, and never overwrites.
        headers = {"x-goog-content-length-range": f"{size},{size}", "x-goog-if-generation-match": "0",
                   "Content-Type": "application/octet-stream"}
        url = self.bucket.blob(name).generate_signed_url(
            version="v4", expiration=timedelta(hours=2), method="PUT", headers=headers, credentials=self.credentials)
        return {"url": url, "headers": headers}


def create_app(store):
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    lock = threading.Lock()     # space is never promised twice
    known = {"at": None, "queue": {}}
    visitors = {"day": None}    # address: [bytes, times]; only in memory, never stored

    @app.after_request
    def cors(r):
        if request.headers.get("Origin") in ORIGINS:
            r.headers["Access-Control-Allow-Origin"] = request.headers["Origin"]
            r.headers["Access-Control-Allow-Headers"] = "Content-Type"
            r.headers["Vary"] = "Origin"
        return r

    def bad(code, status=400):
        r = jsonify(error=code)
        r.status_code = status
        abort(r)

    def visitor():
        # Only our own web server on this machine may say who the visitor is.
        a = ipaddress.ip_address(request.headers.get("X-Real-IP", "127.0.0.1") if request.remote_addr == "127.0.0.1" else request.remote_addr)
        return str(a if a.version == 4 else ipaddress.ip_network((a, 64), strict=False))     # one IPv6 visitor has a whole /64

    def queue():
        """Waiting submissions, without those whose upload was given up. Call with the lock held."""
        if known["at"] is None or time.monotonic() - known["at"] >= store.refresh:
            known.update(queue=store.waiting(), at=time.monotonic())
        now, out = datetime.now(timezone.utc), known["queue"]
        for sid, (plan, done) in list(out.items()):
            if not done and now - datetime.fromisoformat(plan["started_utc"]) > ABANDONED:
                store.drop(sid)
                del out[sid]
        return out

    def used(q):
        return sum(f["size"] for plan, _ in q.values() for f in plan["files"])

    @app.get("/api/status")
    def status():
        with lock:
            q = queue()
        return jsonify(limit=MAX_WAITING, used=used(q), waiting=sum(bool(done) for _, done in q.values()))

    @app.get("/api/submissions/<sid>")
    def progress(sid):
        if not ID.fullmatch(sid):
            abort(404)
        with lock:
            q = dict(queue())
        if sid not in q:     # the review page moves a submission out of pending/ and leaves its result here
            result = store.read(f"reviewed/{sid}.json") or abort(404)
            return jsonify(state="accepted" if result.get("accepted") else "declined")
        done = q[sid][1]
        return jsonify(state="waiting", ahead=sum(bool(d) and (d, i) < (done, sid) for i, (_, d) in q.items())) if done else jsonify(state="uploading")

    @app.post("/api/submissions")
    def start():
        d = request.get_json(silent=True)
        if not isinstance(d, dict) or d.get("consent") is not True:
            bad("consent")
        out = {}
        for k, allowed in CHOICES.items():
            out[k] = d.get(k, "")
            if not isinstance(out[k], str) or out[k] not in allowed:
                bad(k)
        for k, n in TEXT.items():
            v = d.get(k, "")
            if not isinstance(v, str) or len(v) > n:
                bad(k)
            out[k] = v.strip()
        if out["kind"] == "drone" and not out["model"]:
            bad("model")
        files = d.get("files")
        if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
            bad("files")
        now, kept = datetime.now(timezone.utc), []
        for i, f in enumerate(files):
            name, size, when = (f.get(k) for k in ("name", "size", "recorded")) if isinstance(f, dict) else (0, 0, 0)
            if not isinstance(name, str) or not type(size) is int or not isinstance(when, str):
                bad("files")
            ext = name.rsplit(".", 1)[-1].lower()
            if ext not in AUDIO:
                bad("type")
            if not 0 < size <= MAX_FILE:
                bad("size")
            try:
                t = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(timezone.utc)
            except (ValueError, OverflowError):
                bad("time")
            if t > now + timedelta(days=1) or t.year < 2000:
                bad("time")
            # The visitor's file name never becomes a path.
            kept.append({"file": f"{i:02d}.{ext}", "original": name[-120:], "size": size, "recorded_utc": t.isoformat(timespec="seconds")})
        total, day = sum(f["size"] for f in kept), now.strftime("%Y%m%d")
        if total > MAX_TOTAL:
            bad("size")
        sid = f"{day}-{secrets.token_hex(8)}"
        plan = {**out, "id": sid, "license": "MIT", "consent": True, "started_utc": now.isoformat(timespec="seconds"), "files": kept}
        with lock:
            if visitors["day"] != day:
                visitors.clear()
                visitors["day"] = day
            size, times = visitors.get(visitor(), (0, 0))
            if size + total > VISITOR_DAY or times >= VISITOR_TIMES:
                bad("limit", 429)
            q = queue()
            if total + used(q) > MAX_WAITING:
                bad("space", 409)
            store.write(f"pending/{sid}/plan.json", plan)
            q[sid] = (plan, None)
            visitors[visitor()] = (size + total, times + 1)
        return jsonify(id=sid, uploads=[store.upload_target(f"pending/{sid}/{f['file']}", f["size"]) for f in kept])

    @app.post("/api/submissions/<sid>/finish")
    def finish(sid):
        if not ID.fullmatch(sid):
            abort(404)
        with lock:
            plan, done = queue().get(sid) or abort(404)
        if done:     # a repeated call keeps the place in the queue
            return jsonify(id=sid)
        if any(store.size(f"pending/{sid}/{f['file']}") != f["size"] for f in plan["files"]):
            bad("incomplete", 409)
        with lock:
            q = queue()
            if sid not in q:
                abort(404)
            if not q[sid][1]:
                done = datetime.now(timezone.utc).isoformat(timespec="microseconds")
                store.write(f"pending/{sid}/ready.json", {"finished_utc": done})
                q[sid] = (plan, done)
        return jsonify(id=sid)

    if isinstance(store, LocalStore):
        web = Path(__file__).parent / "web"

        @app.get("/")
        def page():
            return send_from_directory(web, "index.html")

        @app.get("/<path:name>")
        def asset(name):
            return send_from_directory(web, name)

        @app.put("/dev-upload/pending/<sid>/<name>")
        def dev_upload(sid, name):
            plan = ID.fullmatch(sid) and store.read(f"pending/{sid}/plan.json") or abort(404)
            size = next((f["size"] for f in plan["files"] if f["file"] == name), None) or abort(404)
            if request.content_length != size:
                bad("size")
            request.max_content_length = MAX_FILE
            with open(store.root / "pending" / sid / name, "wb") as out:
                while chunk := request.stream.read(MB):
                    out.write(chunk)
            return "", 200
    return app


if os.environ.get("BUCKET") or os.environ.get("STORE_DIR"):
    app = create_app(CloudStore(os.environ["BUCKET"]) if os.environ.get("BUCKET") else LocalStore(os.environ["STORE_DIR"]))
