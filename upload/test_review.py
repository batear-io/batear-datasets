import csv, io, json, subprocess, time, pytest, review, server
H = {"X-Review": "1"}
class FakeHub:
    def __init__(s): s.rows = [dict(file_name="old.wav", label="drone", type="x", recorded_utc="", duration_sec="3600", sample_rate_hz="16000")]; s.files = {}; s.fail = False; s.zips = 0
    def table(s): return [dict(r) for r in s.rows], "1 recordings, 1.0 hours: 1 with drones and 0 without."
    def commit(s, files, m):
        if s.fail: raise OSError("down")
        s.files.update({k: v if isinstance(v, bytes) else v.read_bytes() for k, v in files.items()}); s.rows = list(csv.DictReader(io.StringIO(s.files["metadata.csv"].decode())))
    def refresh_zip(s): s.zips += 1
def sound(p, *a): subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=300:duration=2:sample_rate=44100", *a, "-y", str(p)], check=True); return p.read_bytes()
@pytest.fixture
def e(tmp_path):
    st = server.LocalStore(tmp_path / "s"); hub = FakeHub(); c = review.create_app(st, hub, tmp_path / "w").test_client(); up = server.create_app(st).test_client()
    def send(name, data, **k):
        j = up.post("/api/submissions", json={**dict(kind="drone", model="DJI Flip", place="quiet", distance="0-10", consent=True, note="secret note", files=[dict(name=name, size=len(data), recorded="2026-12-01T10:00:00Z")]), **k}).json
        assert up.put(j["uploads"][0]["url"], data=data).status_code == 200 and up.post(f"/api/submissions/{j['id']}/finish").status_code == 200; return j["id"]
    c.st, c.hub, c.up, c.send, c.tmp = st, hub, up, send, tmp_path; return c
def publish(c):
    assert c.post("/api/publish", headers=H, json={}).status_code == 200
    for _ in range(100):
        j = c.get("/api/queue").json["job"]
        if j["state"] != "running": return j
        time.sleep(.05)
OK = dict(kind="drone", model="DJI Flip", place="quiet", keep=[0], credit="Ann", device="Pixel")
def test_flow(e):
    a = e.send("a.m4a", sound(e.tmp / "a.m4a", "-metadata", "location=+25.0330+121.5654/", "-c:a", "aac")); b = e.send("b.wav", sound(e.tmp / "b.wav"), kind="none", place="city")
    assert e.post(f"/api/items/{a}/accept", headers=H, json=OK).status_code == 200 and e.post(f"/api/items/{b}/accept", headers=H, json={**OK, "kind": "none", "place": "city"}).status_code == 200
    e.hub.fail = True; assert publish(e)["state"] == "failed" and len(e.get("/api/queue").json["items"]) == 2
    e.hub.fail = False; j = publish(e); assert j["state"] == "done" and j["added"] == 2 and e.hub.zips == 1
    names = [r["file_name"] for r in e.hub.rows]; assert len(names) == 3 and names[0] == "old.wav" and any(n.startswith("field-tests/community/dji-flip/20261201_100000_") for n in names) and any("/ambient/urban/" in n for n in names)
    assert b"+25.03" not in b"".join(e.hub.files.values()) and b"secret note" not in b"".join(e.hub.files.values())
    assert e.hub.files["README.md"].startswith(b"3 recordings, 1.0 hours: 2 with drones and 1 without.")
    assert e.up.get(f"/api/submissions/{a}").json == dict(state="accepted") and e.up.get("/api/status").json["used"] == 0
    again = e.send("b.wav", (e.tmp / "b.wav").read_bytes()); assert e.get(f"/api/file/{again}/0/info").json["duplicate"] is True
def test_lost_reply_is_not_published_twice(e):
    a = e.send("b.wav", sound(e.tmp / "b.wav")); e.post(f"/api/items/{a}/accept", headers=H, json=OK); real = e.hub.commit
    def lost(f, m): real(f, m); raise OSError("reply lost")
    e.hub.commit = lost; assert publish(e)["state"] == "failed"; e.hub.commit = real; assert publish(e)["added"] == 0 and len(e.hub.rows) == 2 and e.get("/api/queue").json["items"] == []
def test_decline_undo(e):
    a = e.send("b.wav", sound(e.tmp / "b.wav")); e.post(f"/api/items/{a}/accept", headers=H, json=OK); e.post(f"/api/items/{a}/undo", headers=H, json={})
    assert publish(e)["added"] == 0 and len(e.get("/api/queue").json["items"]) == 1
    assert e.post(f"/api/items/{a}/decline", headers=H, json={}).status_code == 200 and e.up.get(f"/api/submissions/{a}").json == dict(state="declined")
@pytest.mark.parametrize("name", ["x.wav", "x.m4a", "x.aac", "x.mp3", "x.ogg", "x.flac"])
def test_disguised_playlist_reads_nothing(e, name):
    secret = e.tmp / "secret.wav"; sound(secret)
    for bad in (f"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\n{secret}\n#EXT-X-ENDLIST\n", f"ffconcat version 1.0\nfile '{secret}'\n"):
        a = e.send(name, bad.encode()); assert "error" in e.get(f"/api/file/{a}/0/info").json and e.get(f"/api/file/{a}/0/audio").status_code == 422
def test_other_sites_are_refused(e):
    a = e.send("b.wav", sound(e.tmp / "b.wav")); assert e.post(f"/api/items/{a}/decline", json={}).status_code == 403 and e.get("/api/queue", headers={"Host": "evil.example"}).status_code == 403
@pytest.mark.parametrize("change", [dict(kind="unsure"), dict(model=" "), dict(model="無人機"), dict(keep=[]), dict(keep=[7]), dict(place="x")])
def test_incomplete(e, change):
    a = e.send("b.wav", sound(e.tmp / "b.wav")); assert e.post(f"/api/items/{a}/accept", headers=H, json={**OK, **change}).status_code == 400
def test_quality(e):
    for args, rate, deep in ((("-ar", "96000", "-c:a", "pcm_s24le"), 96000, True), (("-c:a", "pcm_s16le"), 44100, False)):
        p = e.tmp / "q.wav"; sound(p, *args); o = e.tmp / "q.flac"; i = review.probe(p); assert (i["rate"], i["deep"]) == (rate, deep); review.convert(p, o, deep)
        pcm = lambda f: subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-f", "s24le", "-"], capture_output=True).stdout; assert pcm(p) == pcm(o)
