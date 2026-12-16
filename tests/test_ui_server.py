#!/usr/bin/env python3
"""tools/ui_server.py の録画の状態管理と API の入力検証のテスト(サーバーは立てず、関数を直接呼ぶ)。

- 同時に録画を始めても1つしか始まらない
- 検証中の中断は保存しない。保存に入ったあとの中断は保存を最後まで済ませる
- 補正を戻すのに失敗しても、録画中のまま残らない"""
import os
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
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("ALL PASSED" if not fails else f"FAILED ({fails})")
sys.exit(1 if fails else 0)
