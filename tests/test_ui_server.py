#!/usr/bin/env python3
"""tools/ui_server.py の録画の状態管理と API の入力検証のテスト。

- 同時に録画を始めても1つしか始まらない
- 検証中の中断は保存しない。保存に入ったあとの中断は保存を最後まで済ませる
- 補正を戻すのに失敗しても、録画中のまま残らない
- POST の本文の長さ・JSON の型・enabled の値を確かめる(実際にサーバーを立てて送る)"""
import http.client
import json
import os
import socket
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="tcf_ui_")
os.environ["TCF_DIR"] = TMP  # import した時点で設定フォルダを決めるので、その前に差し替える
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import tcf_common  # noqa: E402
import ui_server as us  # noqa: E402

fails = 0


def check(cond, msg):
    global fails
    print(("ok: " if cond else "NG: ") + msg)
    if not cond:
        fails += 1


class FakeReader(us.Reader):
    """いつも接続中で、少しずつ動く値を返す"""

    def __init__(self, raw_ok=True):
        super().__init__()
        self.vr_ok = True
        self.raw_ok = raw_ok
        self.n = 0

    def get(self, hand):
        self.n += 1
        t = (self.n % 100) / 99
        return {"connected": True, "trigger": t, "x": 0.0, "y": 0.0,
                "raw_x": 0.0, "raw_y": 0.0, "raw_trigger": t, "raw_ok": self.raw_ok}


def wait_done(rec):
    deadline = time.monotonic() + 30
    while rec.recording and time.monotonic() < deadline:
        time.sleep(0.01)


def saved_phases():
    return {(r[0], r[1]) for r in tcf_common.read_sample_rows(us.CSV_PATH)}


def run_until(rec, entered, release, action):
    """rec.run() を別スレッドで動かし、entered が立ったら action() を呼んでから release を立てる"""
    th = threading.Thread(target=rec.run)
    th.start()
    ok = entered.wait(10)
    res = action()
    release.set()
    th.join(10)
    return ok and not th.is_alive(), res


us.COUNTDOWN = 0.0
try:
    us.STATE.reader = FakeReader()

    # 1. 同時に録画を始めても1つしか始まらない (#19)
    for _ in range(5):
        if us.STATE.recorder:
            us.STATE.recorder.stop()
            wait_done(us.STATE.recorder)
        us.STATE.recorder = None
        barrier = threading.Barrier(16)
        results = []

        def start():
            barrier.wait()
            results.append(us.api_post("/api/record", {"hand": "left", "phase": "pull", "seconds": 2}))
        ths = [threading.Thread(target=start) for _ in range(16)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        started = [r for r in results if not isinstance(r, tuple)]
        busy = [r for r in results if isinstance(r, tuple) and r[1] == 409]
        if len(started) != 1 or len(busy) != 15:
            break
    check(len(started) == 1 and len(busy) == 15,
          f"16 本同時に録画を始めても、始まるのは1つだけで残りは 409 ({len(started)} 開始 / {len(busy)} 409)")
    rec = us.STATE.recorder
    check(us.api_post("/api/record/stop", {}) == {"stopped": True}, "録画中の中断は stopped=True")
    wait_done(rec)
    check(not rec.ok and rec.message == "中断しました", "中断した録画は保存しない")
    check(us.api_post("/api/record/stop", {}) == {"stopped": False}, "録画していないときの中断は stopped=False")

    # 2. 検証している間に中断されたら、保存しない (#19)
    rec = us.Recorder(us.STATE.reader, "left", "circle0", 0.3, start=False)
    entered, release = threading.Event(), threading.Event()

    def slow_validate(rows):
        entered.set()
        release.wait(10)
        return None
    rec.validate = slow_validate
    done, stopped = run_until(rec, entered, release, rec.stop)
    check(done and stopped, "検証中の中断は受け付ける")
    check(not rec.ok and rec.message == "中断しました" and ("left", "circle0") not in saved_phases()
          and not rec.recording, "検証中に中断されたら、検証が通っても保存しない")

    # 3. 保存に入ったあとの中断は、保存を最後まで済ませる
    rec = us.Recorder(us.STATE.reader, "left", "circle1", 0.3, start=False)
    rec.validate = lambda rows: None
    entered, release = threading.Event(), threading.Event()
    real_save = rec.save

    def slow_save(rows):
        entered.set()
        release.wait(10)
        real_save(rows)
    rec.save = slow_save
    done, stopped = run_until(rec, entered, release, rec.stop)
    check(done and not stopped, "保存中の中断は受け付けない(stopped=False)")
    check(rec.ok and ("left", "circle1") in saved_phases() and not rec.recording,
          "保存に入ったあとは、中断されても保存を最後まで済ませる")

    # 3b. 手順4の案内中の停止: MIN_GUIDED 方向以上測れていればそこまでを保存し、足りなければ中断する
    def guided_stop(done):
        rec = us.Recorder(us.STATE.reader, "left", "hold", 30.0, start=False)
        rec.validate = lambda rows: None
        th = threading.Thread(target=rec.run)
        th.start()
        deadline = time.monotonic() + 10
        while rec.state != "recording" and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.2)
        rec.guide.done = list(us.fit.GUIDE_DIRS[:done])
        res = rec.stop()
        th.join(10)
        return rec, res

    rec, res = guided_stop(us.MIN_GUIDED)
    check(not res and rec.ok and ("left", "hold") in saved_phases() and not rec.recording,
          f"手順4で {us.MIN_GUIDED} 方向測れたあとの停止は、そこまでを保存する")
    tcf_common.drop_hand_rows(us.CSV_PATH, "left")
    rec, res = guided_stop(us.MIN_GUIDED - 1)
    check(res and not rec.ok and rec.message == "中断しました" and ("left", "hold") not in saved_phases(),
          "測れた向きが足りないうちの停止は中断し、保存しない")

    # 4. 補正を戻すのに失敗しても、録画中のまま残らない (#19)
    us.STATE.reader = FakeReader(raw_ok=False)  # 生の値が無い → 録画中だけ補正を止める
    real_resume = us.resume_enabled

    def broken_resume(cfg=None):
        raise OSError("disk full")
    us.resume_enabled = broken_resume
    try:
        rec = us.Recorder(us.STATE.reader, "right", "circle0", 0.3, start=False)
        rec.validate = lambda rows: None
        rec.run()
    finally:
        us.resume_enabled = real_resume
    check(not rec.recording and rec.state == "done" and "戻せませんでした" in rec.message,
          f"補正を戻せなくても recording は下りる: {rec.message}")
    check(tcf_common.restore_marker_path(us.CFG).exists(), "戻せなかったときは目印が残り、次の起動で戻せる")
    us.STATE.recorder = rec
    r = us.api_post("/api/record", {"hand": "left", "phase": "pull", "seconds": 2})
    check(r == {"started": True}, f"そのあとも新しい録画を始められる(409 にならない): {r}")
    us.STATE.recorder.stop()
    wait_done(us.STATE.recorder)
    real_resume(us.CFG)

    # 5. 保存そのものが失敗しても、録画中のまま残らない
    us.STATE.reader = FakeReader()
    rec = us.Recorder(us.STATE.reader, "right", "circle1", 0.3, start=False)
    rec.validate = lambda rows: None

    def broken_save(rows):
        raise OSError("read-only")
    rec.save = broken_save
    rec.run()
    check(not rec.recording and not rec.ok and "記録に失敗しました" in rec.message,
          f"保存に失敗したら理由を出して終わる: {rec.message}")

    # 6. ローカル HTTP API の本文長と JSON の検証 (#24)
    us.STATE.reader = FakeReader()
    srv = us.make_server(0)
    port = srv.server_port
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{port}"

    def raw_post(path, body, length=None, timeout=5):
        """Content-Length を好きな値にして送る。(状態コード, JSON) か、応答が無ければ (None, None)"""
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        try:
            c.putrequest("POST", path, skip_host=True, skip_accept_encoding=True)
            c.putheader("Host", host)
            c.putheader("Content-Type", "application/json")
            c.putheader("Content-Length", str(len(body) if length is None else length))
            c.endheaders()
            if body:
                c.send(body)
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"null")
        except (socket.timeout, ConnectionError):
            return None, None
        finally:
            c.close()

    us.set_enabled(True)
    code, r = raw_post("/api/enabled", b'{"enabled": false}', length=-1, timeout=3)
    check(code == 400 and us.get_enabled(), f"負の Content-Length は 400 で、EOF まで読まない ({code})")
    code, r = raw_post("/api/enabled", b"", length=us.MAX_BODY + 1)
    check(code == 413, f"上限を超える Content-Length は 413 ({code})")
    code, r = raw_post("/api/enabled", b"", length="abc")
    check(code == 400, f"数でない Content-Length は 400 ({code})")
    code, r = raw_post("/api/enabled", b"[1, 2]")
    check(code == 400 and us.get_enabled(), f"配列の JSON は 400 ({code})")
    code, r = raw_post("/api/enabled", b"{}")
    check(code == 400 and us.get_enabled(), f"空の {{}} は 400 で、補正を止めない ({code})")
    code, r = raw_post("/api/enabled", b'{"enabled": 0}')
    check(code == 400 and us.get_enabled(), f"enabled が真偽値でなければ 400 ({code})")
    code, r = raw_post("/api/enabled", b'{"enabled": false}')
    check(code == 200 and r == {"enabled": False} and not us.get_enabled(), "enabled: false で補正を止められる")
    code, r = raw_post("/api/enabled", b'{"enabled": true}')
    check(code == 200 and us.get_enabled(), "enabled: true で補正を戻せる")
    for bad in (b'{"hand": "left", "phase": "pull", "seconds": "abc"}',
                b'{"hand": "left", "phase": "pull", "seconds": NaN}',
                b'{"hand": "left", "phase": "pull", "seconds": true}',
                b'{"hand": ["left"], "phase": "pull"}'):
        code, r = raw_post("/api/record", bad)
        check(code == 400, f"録画の不正な引数は 500 ではなく 400: {bad.decode()} ({code})")
    for bad in (b'{"hand": "left", "phase": "nope"}', b'{"hand": "left", "phase": 3}'):
        code, r = raw_post("/api/reset", bad)
        check(code == 400, f"リセットの不正な phase は 400: {bad.decode()} ({code})")
    # Content-Length より短い本文で止まったままにしない(期限で切る)
    us.Handler.timeout = 1
    c = socket.create_connection(("127.0.0.1", port), timeout=5)
    c.sendall(f"POST /api/enabled HTTP/1.1\r\nHost: {host}\r\nContent-Type: application/json\r\n"
              f"Content-Length: 100\r\n\r\n{{".encode())
    t0 = time.monotonic()
    try:
        resp = c.recv(4096)
    except socket.timeout:
        resp = b""
    c.close()
    check(resp.startswith(b"HTTP/1.0 408") and time.monotonic() - t0 < 4,
          f"本文が届かないときは期限で 408 を返す ({resp[:20]!r}, {time.monotonic() - t0:.1f} 秒)")
    srv.shutdown()
finally:
    shutil.rmtree(TMP, ignore_errors=True)


# ---------- SteamVR との接続 (VrReader) ----------
class FakeOpenVR:
    """pyopenvr の代わり。server が起動中の vrserver の PID(None なら未起動)"""
    VRApplication_Background = 3
    VREvent_Quit = 700
    TrackedControllerRole_LeftHand = 1
    TrackedControllerRole_RightHand = 2
    k_unTrackedDeviceIndexInvalid = 0xFFFFFFFF

    def __init__(self):
        self.server = None
        self.peer = None  # 繋いでいる vrserver
        self.inits = []
        self.shutdowns = 0
        self.events = []

    def init(self, app_type):
        self.inits.append(app_type)
        if self.server is None:
            raise RuntimeError("VRInitError_Init_NoServerForBackgroundApp")
        self.peer = self.server

    def VRSystem(self):
        return FakeVRSystem(self)

    def shutdown(self):
        self.shutdowns += 1
        self.peer = None


class FakeVRSystem:
    def __init__(self, vr):
        self.vr = vr

    def pollNextEvent(self, ev):
        if not self.vr.events:
            return False
        ev.eventType = self.vr.events.pop(0)
        return True

    def getTrackedDeviceIndexForControllerRole(self, role):
        return role

    def isTrackedDeviceConnected(self, idx):
        # 実機と同じく、消えた vrserver への呼び出しは例外を投げず「未接続」を返すだけ
        return self.vr.peer is not None and self.vr.peer == self.vr.server

    def getControllerState(self, idx):
        ax = type("Axis", (), {"x": 0.25, "y": -0.5})
        trig = type("Axis", (), {"x": 0.75, "y": 0.0})
        return True, type("State", (), {"rAxis": [ax, trig]})


class FakeShm:
    def version(self):
        return None

    def get(self, hand):
        return None


class FakeEvent:
    eventType = 0


class FakeWatch:
    """ProcessWatch の代わり。覚えた PID が今の vrserver でなければ終わったとみなす"""

    def __init__(self, pids):
        self.pids = set(pids or ())

    def known(self):
        return bool(self.pids)

    def any_exited(self):
        return any(p != vr.server for p in self.pids)

    def all_exited(self):
        return all(p != vr.server for p in self.pids)

    def close(self):
        pass


vr = FakeOpenVR()
us.vrserver_pids = lambda: {vr.server} if vr.server is not None else set()
us_ProcessWatch = us.ProcessWatch  # 本物は最後に確かめる
us.ProcessWatch = FakeWatch
r = us.VrReader(start=False)
ev = FakeEvent()
shm = FakeShm()

# SteamVR が起動していないときは繋がらず、Background で init する(Other だと vrserver を自分で起動してしまう)
r.step(vr, shm, ev)
check(not r.vr_ok and vr.inits == [vr.VRApplication_Background], "SteamVR が無いときは Background で init して失敗する")
check(not r.get("left")["connected"], "SteamVR が無いときは未接続")

# SteamVR が起動したら繋がり、値を読める
vr.server = 100
r.step(vr, shm, ev)
s = r.get("left")
check(r.vr_ok and s["connected"] and s["trigger"] == 0.75 and s["x"] == 0.25, f"SteamVR が起動したら繋がる ({s})")

# Quit を受けたらすぐ切断し、その vrserver が残っている間は繋ぎ直さない
vr.events = [vr.VREvent_Quit]
n_init, n_shut = len(vr.inits), vr.shutdowns
r.step(vr, shm, ev)
check(vr.shutdowns == n_shut + 1 and not r.vr_ok and not r.get("left")["connected"], "Quit を受けたら切断する")
for _ in range(3):
    r.step(vr, shm, ev)
check(len(vr.inits) == n_init, "Quit を受けた vrserver が残っている間は繋ぎ直さない")

# その vrserver が消えたら、また起動を待つ。新しい vrserver が起動したら繋がる
vr.server = None
r.step(vr, shm, ev)
check(len(vr.inits) == n_init + 1 and not r.vr_ok, "vrserver が消えたら繋ぎ直しを試す")
vr.server = 200
r.step(vr, shm, ev)
check(r.vr_ok and r.get("left")["connected"], "SteamVR を起動し直したら繋がり直す")

# Quit なしで vrserver が入れ替わっても(落ちた・別の vrserver に置き換わった)、PID で気づいて繋ぎ直す
r.step(vr, shm, ev)
check(r.get("left")["connected"], "vrserver が変わらなければ繋いだまま")
vr.server = 300
r.step(vr, shm, ev)
check(not r.get("left")["connected"] and vr.peer is None, "繋いだ vrserver が消えたら切断する")
r.step(vr, shm, ev)
check(r.vr_ok and r.get("left")["connected"] and vr.peer == 300, "新しい vrserver に繋ぎ直す")

# tasklist の CSV から PID を拾う。該当なしの行(言語で文言が変わる)は拾わない
out = ('"vrserver.exe","51320","Console","1","123,456 K"\n'
       '"VRServer.exe","51321","Console","1","1,024 K"\n')
check(us.parse_tasklist_pids(out, "vrserver.exe") == {51320, 51321}, "tasklist の出力から PID を拾う")
check(us.parse_tasklist_pids("情報: 指定された条件に一致するタスクは実行されていません。\n", "vrserver.exe") == set(),
      "該当なしのときは空")

# 本物の ProcessWatch: 動いているプロセス(自分)は終わっていない、終わったプロセスは終わっている
if os.name == "nt":
    import subprocess
    w = us_ProcessWatch([os.getpid()])
    check(w.known() and not w.any_exited(), "動いているプロセスは終わっていない")
    w.close()
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    w = us_ProcessWatch([child.pid])
    child.wait()
    check(w.known() and w.all_exited(), "終わったプロセスは終わっている")
    w.close()
check(not us_ProcessWatch(None).known(), "PID が分からなければ何も分からない")

print("ALL PASSED" if not fails else f"FAILED ({fails})")
sys.exit(1 if fails else 0)
