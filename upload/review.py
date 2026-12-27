"""Review page for uploaded recordings. Runs on the reviewer's own computer only.

    STORE_DIR=store HF_DATASET=batear-io/drone-audio python review.py      # http://localhost:8770

Accepted recordings are converted to FLAC, without the metadata phones add (such as
the GPS position), and published to the Hugging Face dataset in one commit.
"""
import csv, hashlib, io, json, os, re, shutil, subprocess, threading, traceback, uuid, zipfile
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from server import ID, TEXT, CloudStore, LocalStore

# The demuxer is fixed by the file extension. If ffmpeg could guess, a playlist named
# x.wav could make it read other files on this computer.
FORMAT = {"wav": "wav", "flac": "flac", "mp3": "mp3", "m4a": "mov", "aac": "aac", "ogg": "ogg", "opus": "ogg"}
PLACES = {"quiet": "quiet-outdoors", "city": "urban", "indoor": "indoor", "other": "other"}
COLUMNS = ["file_name", "label", "type", "recorded_utc", "duration_sec", "sample_rate_hz", "distance_m", "flight", "place", "device", "credit"]


def media(tool, src, *args, before=()):
    cmd = [tool, "-v", "error", *before, "-protocol_whitelist", "file", "-f", FORMAT[src.suffix[1:]], "-i", str(src), *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    if r.returncode:
        raise ValueError(r.stderr.strip()[-200:] or "cannot read audio")
    return r.stdout


def probe(src):
    d = json.loads(media("ffprobe", src, "-select_streams", "a:0", "-show_entries",
                         "stream=sample_rate,channels,bits_per_sample,bits_per_raw_sample,codec_name:format=duration", "-of", "json"))
    if not d.get("streams"):
        raise ValueError("no sound in this file")
    s = d["streams"][0]
    deep = s["codec_name"].startswith("pcm_f") or max(int(s.get("bits_per_sample") or 0), int(s.get("bits_per_raw_sample") or 0)) > 16
    out = dict(rate=int(s["sample_rate"]), channels=s["channels"], seconds=float(d["format"].get("duration") or 0), deep=deep)
    if not (out["rate"] and out["channels"]):
        raise ValueError("no sound in this file")
    return out


def convert(src, out, deep):
    media("ffmpeg", src, "-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1", "-fflags", "+bitexact", "-flags:a", "+bitexact",
          "-c:a", "flac", "-sample_fmt", "s32" if deep else "s16", "-y", str(out))


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


class Hub:
    """The published dataset."""
    def __init__(self, repo, work):
        from huggingface_hub import HfApi
        self.api, self.repo, self.work = HfApi(), repo, work

    def table(self):
        from huggingface_hub import hf_hub_download
        self.head = self.api.dataset_info(self.repo).sha
        read = lambda n: Path(hf_hub_download(self.repo, n, repo_type="dataset", revision=self.head)).read_text()
        return list(csv.DictReader(io.StringIO(read("metadata.csv")))), read("README.md")

    def commit(self, files, message):
        """files: {path in the dataset: bytes or local path}. Fails if someone else published meanwhile."""
        from huggingface_hub import CommitOperationAdd
        self.api.create_commit(self.repo, [CommitOperationAdd(n, f if isinstance(f, bytes) else str(f)) for n, f in files.items()],
                               commit_message=message, repo_type="dataset", parent_commit=self.head)

    def refresh_zip(self):
        from huggingface_hub import snapshot_download
        root = Path(snapshot_download(self.repo, repo_type="dataset", local_dir=self.work / "dataset", allow_patterns=["field-tests/**", "metadata.csv", "README.md"]))
        out, names = self.work / "drone-audio.zip", [r["file_name"] for r in csv.DictReader(open(root / "metadata.csv"))]
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for n in ["README.md", "metadata.csv", *names]:
                z.write(root / n, n)
        self.api.upload_file(path_or_fileobj=str(out), path_in_repo="drone-audio.zip", repo_id=self.repo, repo_type="dataset", commit_message="Update drone-audio.zip")
        out.unlink()


def summary(readme, rows):
    hours, drones = sum(float(r["duration_sec"]) for r in rows) / 3600, sum(r["label"] == "drone" for r in rows)
    return re.sub(r"\d+ recordings, [\d.]+ hours: \d+ with drones and \d+ without\.",
                  f"{len(rows)} recordings, {hours:.1f} hours: {drones} with drones and {len(rows) - drones} without.", readme)


def create_app(store, hub, work):
    app, work = Flask(__name__, static_folder=None), Path(work)
    job, lock = {"state": "idle"}, threading.Lock()

    @app.before_request
    def only_this_page():
        # Other websites open in the same browser must not reach this page.
        if request.host.split(":")[0] not in ("localhost", "127.0.0.1"):
            abort(403)
        if request.method != "GET" and request.headers.get("X-Review") != "1":
            abort(403)

    def plan_of(sid):
        if not ID.fullmatch(sid) or not store.read(f"pending/{sid}/ready.json"):
            abort(404)
        return store.read(f"pending/{sid}/plan.json")

    def original(sid, i):
        files = plan_of(sid)["files"]
        if not 0 <= i < len(files):
            abort(404)
        return fetch(sid, files[i])

    def fetch(sid, f):
        p = work / "files" / sid / f["file"]
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f"part-{uuid.uuid4().hex}-{p.name}")     # the page asks for several things at once
            store.fetch(f"pending/{sid}/{f['file']}", tmp)
            tmp.replace(p)
        return p

    def derived(sid, i, name, make):
        src = original(sid, i)
        out = src.with_name(f"{src.stem}.{name}")
        if not out.exists():
            tmp = src.with_name(f"part-{uuid.uuid4().hex}-{src.stem}.{name}")
            try:
                make(src, tmp)
            except (ValueError, subprocess.TimeoutExpired):
                abort(422)
            tmp.replace(out)
        return send_file(out, conditional=True)

    @app.get("/")
    def page():
        return send_file(Path(__file__).parent / "review.html")

    @app.get("/<any('icon.png', 'spectrogram.js'):name>")
    def asset(name):
        return send_file(Path(__file__).parent / "web" / name)

    @app.get("/api/queue")
    def queue():
        out = []
        for sid, (plan, done) in sorted(store.waiting().items(), key=lambda kv: (kv[1][1] or "", kv[0])):
            if done:
                out.append({**plan, "finished_utc": done, "accepted": store.read(f"pending/{sid}/accepted.json")})
        return jsonify(items=out, job=job)

    @app.get("/api/file/<sid>/<int:i>/info")
    def info(sid, i):
        src = original(sid, i)
        try:
            d = probe(src)
        except (ValueError, subprocess.TimeoutExpired) as e:
            return jsonify(error=str(e)[:200])
        digest = hashlib.sha256(src.read_bytes()).hexdigest()
        return jsonify(**d, duplicate=bool(store.read(f"published/{digest}.json")))

    @app.get("/api/file/<sid>/<int:i>/audio")
    def audio(sid, i):     # every browser plays this, also when the original is 384 kHz
        return derived(sid, i, "play.m4a", lambda s, o: media("ffmpeg", s, "-map", "0:a:0", "-map_metadata", "-1", "-ar", "48000", "-c:a", "aac", "-b:a", "192k", "-y", str(o)))

    @app.get("/api/file/<sid>/<int:i>/spectrogram")
    def spectrogram(sid, i):
        return derived(sid, i, "png", lambda s, o: media("ffmpeg", s, "-lavfi", "[0:a:0]aformat=channel_layouts=mono,aresample=16000,showspectrumpic=s=1200x280:legend=0:color=magma:scale=log:drange=90", "-frames:v", "1", "-y", str(o)))

    @app.post("/api/items/<sid>/accept")
    def accept(sid):
        plan, d = plan_of(sid), request.get_json()
        text = {k: str(d.get(k, "")).strip()[:TEXT[k]] for k in ("model", "device", "credit")}
        keep = [i for i in d.get("keep", []) if type(i) is int and 0 <= i < len(plan["files"])]
        if d.get("kind") not in ("drone", "none") or d.get("place") not in PLACES or not keep or (d["kind"] == "drone" and not slug(text["model"])):
            return jsonify(error="incomplete"), 400
        with lock:
            if job["state"] == "running":
                return jsonify(error="running"), 409
            store.write(f"pending/{sid}/accepted.json", {**text, "kind": d["kind"], "place": d["place"], "keep": sorted(set(keep))})
        return jsonify(ok=True)

    @app.post("/api/items/<sid>/undo")
    def undo(sid):
        plan_of(sid)
        with lock:
            if job["state"] == "running":
                return jsonify(error="running"), 409
            store.remove(f"pending/{sid}/accepted.json")
        return jsonify(ok=True)

    @app.post("/api/items/<sid>/decline")
    def decline(sid):
        plan_of(sid)
        with lock:
            if job["state"] == "running":
                return jsonify(error="running"), 409
            close(sid, dict(accepted=False))
        return jsonify(ok=True)

    def close(sid, result):
        store.write(f"reviewed/{sid}.json", {**result, "reviewed_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        store.drop(sid)
        shutil.rmtree(work / "files" / sid, ignore_errors=True)

    def publish():
        try:
            rows, readme = hub.table()
            known, files, done, added = {r["file_name"] for r in rows}, {}, [], 0
            todo = [(sid, plan, a) for sid, (plan, ready) in sorted(store.waiting().items()) if ready and (a := store.read(f"pending/{sid}/accepted.json"))]
            for n, (sid, plan, a) in enumerate(todo, 1):
                job.update(step=f"convert {n}/{len(todo)}")
                names, digests, drone = [], [], a["kind"] == "drone"
                for i in a["keep"]:
                    f = plan["files"][i]
                    src = fetch(sid, f)
                    p = probe(src)
                    folder = slug(a["model"]) if drone else f"ambient/{PLACES[a['place']]}"
                    stamp = datetime.fromisoformat(f["recorded_utc"]).strftime("%Y%m%d_%H%M%S")
                    name = f"field-tests/community/{folder}/{stamp}_{sid[-6:]}{i:02d}.flac"
                    names.append(name)
                    digests.append(hashlib.sha256(src.read_bytes()).hexdigest())
                    if name in known:     # published before, but the reply was lost
                        continue
                    out = src.with_name(src.stem + ".out.flac")
                    convert(src, out, p["deep"])
                    files[name] = out
                    rows.append(dict(file_name=name, label="drone" if drone else "ambient", type=folder.split("/")[-1], recorded_utc=f["recorded_utc"],
                                     duration_sec=round(probe(out)["seconds"], 3), sample_rate_hz=p["rate"], distance_m=plan["distance"] if drone else "",
                                     flight=plan["flight"] if drone else "", place=PLACES[a["place"]], device=a["device"], credit=a["credit"]))
                    added += 1
                done.append((sid, names, digests))
            if added:
                job.update(step="upload")
                t = io.StringIO()
                w = csv.DictWriter(t, COLUMNS, restval="", lineterminator="\n")
                w.writeheader()
                w.writerows(rows)
                hub.commit({**files, "metadata.csv": t.getvalue().encode(), "README.md": summary(readme, rows).encode()}, f"Add {added} community recordings")
            for sid, names, digests in done:
                for h in digests:
                    store.write(f"published/{h}.json", {"id": sid})
                close(sid, dict(accepted=True, files=names))
            if added:
                job.update(step="zip")
                hub.refresh_zip()
            job.update(state="done", step="", added=added)
        except Exception as e:
            traceback.print_exc()
            job.update(state="failed", error=f"{type(e).__name__}: {e}"[:300])

    @app.post("/api/publish")
    def start():
        with lock:
            if job["state"] == "running":
                return jsonify(error="running"), 409
            job.clear()
            job.update(state="running", step="")
        threading.Thread(target=publish).start()
        return jsonify(ok=True)
    return app


if __name__ == "__main__":
    work = Path(os.environ.get("WORK_DIR", "review-work"))
    store = CloudStore(os.environ["BUCKET"]) if os.environ.get("BUCKET") else LocalStore(os.environ["STORE_DIR"])
    create_app(store, Hub(os.environ["HF_DATASET"], work), work.resolve()).run("127.0.0.1", int(os.environ.get("PORT", 8770)), threaded=True)
