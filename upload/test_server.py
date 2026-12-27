import copy, pytest, server
OK = dict(kind="drone", model="DJI Flip", place="quiet", distance="0-10", consent=True, files=[dict(name="../../x.WAV", size=5, recorded="2026-12-01T10:00:00Z")])
@pytest.fixture
def c(tmp_path):
    a = server.create_app(server.LocalStore(tmp_path)); c = a.test_client(); c.root = tmp_path; return c
def test_flow(c):
    j = c.post("/api/submissions", json=OK).json; u = j["uploads"][0]["url"]
    assert u.endswith("/00.wav") and c.post(f"/api/submissions/{j['id']}/finish").status_code == 409
    assert c.put(u, data=b"123456").status_code == 400 and c.put(u, data=b"12345").status_code == 200
    assert c.post(f"/api/submissions/{j['id']}/finish").status_code == 200 and (c.root / "pending" / j["id"] / "ready.json").exists()
@pytest.mark.parametrize("change,code", [(dict(consent=False), "consent"), (dict(kind="x"), "kind"), (dict(kind=[]), "kind"), (dict(model=" "), "model"), (dict(place=""), "place"), (dict(files=[]), "files"), (dict(files=[1]), "files"), (dict(files=OK["files"] * 21), "files"), (dict(note="a" * 1001), "note")]
  + [(dict(files=[{**OK["files"][0], **f}]), e) for f, e in [(dict(name="a.exe"), "type"), (dict(size=0), "size"), (dict(size=300 * server.MB), "size"), (dict(size=True), "files"), (dict(recorded="2099-01-01T00:00:00Z"), "time"), (dict(recorded="no"), "time")]])
def test_rejects(c, change, code):
    r = c.post("/api/submissions", json={**copy.deepcopy(OK), **change}); assert r.status_code == 400 and r.json["error"] == code
def test_day_limit(c, monkeypatch):
    monkeypatch.setattr(server, "MAX_WAITING", 9); a = c.post("/api/submissions", json=OK); r = c.post("/api/submissions", json=OK)
    assert a.status_code == 200 and (r.status_code, r.json["error"]) == (409, "space")
    assert c.get("/api/status").json == dict(limit=9, used=5, waiting=0)
    p = c.root / "pending" / a.json["id"] / "plan.json"; p.write_text(p.read_text().replace('"started_utc": "20', '"started_utc": "19'))
    assert c.post("/api/submissions", json=OK).status_code == 200 and not p.exists()   # an abandoned upload frees its space
def test_queue(c):
    ids = []
    for _ in range(3):
        j = c.post("/api/submissions", json=OK).json; ids.append(j["id"]); get = lambda i: c.get(f"/api/submissions/{i}").json
        assert get(j["id"]) == dict(state="uploading")
        c.put(j["uploads"][0]["url"], data=b"12345"); c.post(f"/api/submissions/{j['id']}/finish")
    assert [get(i)["ahead"] for i in ids] == [0, 1, 2] and c.get("/api/status").json["waiting"] == 3
    (c.root / "reviewed").mkdir(); import shutil
    for i, ok in zip(ids, ("true", "false")):
        (c.root / "reviewed" / f"{i}.json").write_text('{"accepted": %s}' % ok); shutil.rmtree(c.root / "pending" / i)
    assert [get(i)["state"] for i in ids] == ["accepted", "declined", "waiting"] and get(ids[2])["ahead"] == 0
def finish(c, body=OK, **k):
    j = c.post("/api/submissions", json=body, **k).json
    for u in j["uploads"]: c.put(u["url"], data=b"12345")
    assert c.post(f"/api/submissions/{j['id']}/finish").status_code == 200; return j["id"]
def test_one_visitor_cannot_fill_the_space(c):
    big = {**OK, "files": [{**OK["files"][0], "size": 200 * server.MB}] * 5}; me = lambda ip: dict(headers={"X-Real-IP": ip})
    codes = lambda ip: [c.post("/api/submissions", json=big, **me(ip)).status_code for _ in range(3)]
    assert codes("203.0.113.1") == [200, 200, 429] and codes("203.0.113.2") == [200, 200, 429]
    assert codes("2001:db8::1")[2] == 429 and c.post("/api/submissions", json=big, **me("2001:db8::ffff")).status_code == 429 and c.post("/api/submissions", json=big, **me("2001:db8:0:1::1")).status_code == 200
    r = c.post("/api/submissions", json=big, headers={"X-Real-IP": "203.0.113.9"}, environ_base={"REMOTE_ADDR": "203.0.113.1"}); assert (r.status_code, r.json["error"]) == (429, "limit")
def test_many_small_submissions(c):
    assert [c.post("/api/submissions", json=OK).status_code for _ in range(21)] == [200] * 20 + [429]
def test_storage_is_rarely_listed(tmp_path, monkeypatch):
    class Slow(server.LocalStore):
        refresh, lists = 600, 0
        def waiting(s): s.lists += 1; return super().waiting()
    st = Slow(tmp_path); c = server.create_app(st).test_client(); clock = [1000.0]; monkeypatch.setattr(server.time, "monotonic", lambda: clock[0])
    a, b = finish(c), finish(c)
    for _ in range(50): assert c.get("/api/status").json["waiting"] == 2 and c.get(f"/api/submissions/{b}").json == dict(state="waiting", ahead=1)
    assert st.lists == 1
    st.write(f"reviewed/{a}.json", {"accepted": True}); st.drop(a); clock[0] += 601     # reviewed elsewhere
    assert c.get(f"/api/submissions/{a}").json == dict(state="accepted") and c.get(f"/api/submissions/{b}").json["ahead"] == 0 and st.lists == 2
    again = server.create_app(Slow(tmp_path)).test_client(); assert again.get("/api/status").json["waiting"] == 1     # a restart loses nothing
def test_upload_links_are_signed_on_this_machine(monkeypatch, tmp_path):
    pytest.importorskip("google.cloud.storage"); import json; from cryptography.hazmat.primitives.asymmetric import rsa; from cryptography.hazmat.primitives import serialization as z
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(z.Encoding.PEM, z.PrivateFormat.PKCS8, z.NoEncryption()).decode()
    (tmp_path / "k.json").write_text(json.dumps(dict(type="service_account", client_email="x@example.com", private_key=pem, private_key_id="1", token_uri="http://127.0.0.1:9/")))
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(tmp_path / "k.json")); t = server.CloudStore("b").upload_target("pending/x/00.wav", 5)
    assert t["url"].startswith("https://storage.googleapis.com/b/pending/x/00.wav?") and "x-goog-content-length-range" in t["url"] and t["headers"]["x-goog-content-length-range"] == "5,5"
def test_unknown(c):
    assert c.post("/api/submissions/../finish").status_code in (404, 405) and c.post("/api/submissions/20260101-0000000000000000/finish").status_code == 404
