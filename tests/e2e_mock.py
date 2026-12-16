#!/usr/bin/env python3
"""ui_server.py を --mock で起動し、HTTP API だけで 録画 → 適用 → 補正の確認 までを通す。
実機・SteamVR なしで、サーバー・フィット・テーブル書き込み・(擬似)ドライバーの流れを確認できる。"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 8791
BASE = f"http://127.0.0.1:{PORT}"
fails = 0


def check(cond, msg):
    global fails
    print(("ok: " if cond else "NG: ") + msg)
    if not cond:
        fails += 1


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=5) as r:
        return json.load(r)


def post(path, body, headers=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def record(hand, phase, seconds):
    code, r = post("/api/record", {"hand": hand, "phase": phase, "seconds": seconds})
    assert code == 200, r
    while True:
        time.sleep(0.3)
        s = get("/api/record/status")
        if not s["recording"]:
            return s


tmp = tempfile.mkdtemp(prefix="tcf_e2e_")
drv = Path(tmp) / "pkg" / "triggercrosstalkfix"
drv.mkdir(parents=True)
(drv / "driver.vrdrivermanifest").write_text("{}")
# Windows では DLL まであるかも確かめるので、中身の無いものを置く
(drv / "bin" / "win64").mkdir(parents=True)
(drv / "bin" / "win64" / "driver_triggercrosstalkfix.dll").write_bytes(b"")
# 前回、録画中に落ちて補正が止まったままになっている状態から始める
(Path(tmp) / "enabled.txt").write_text("0\n")
(Path(tmp) / "enabled.restore").write_text("1\n")
paths = Path(tmp) / "openvr" / "openvrpaths.vrpath"   # 最初は無い(SteamVR 未起動の状態)
env = {**os.environ, "TCF_DIR": tmp, "TCF_DRIVER_DIR": str(drv), "TCF_OPENVR_PATHS": str(paths)}
srv = subprocess.Popen([sys.executable, "-I", str(ROOT / "tools" / "ui_server.py"), "--mock", "--no-browser",
                        "--port", str(PORT)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
try:
    for _ in range(50):
        try:
            get("/api/status")
            break
        except Exception:
            time.sleep(0.1)
    else:
        raise SystemExit("サーバーが起動しません: " + srv.stderr.read().decode())

    st = get("/api/status")
    check(st["enabled"] and not (Path(tmp) / "enabled.restore").exists(),
          "前回の録画中に止まったままの補正は、起動時にオンへ戻す")
    check(st["enabled"] and st["hands"]["left"]["steps"] == [False] * 4, "起動直後: オン・未測定")
    html = urllib.request.urlopen(BASE + "/").read().decode()
    check("const LIVE = true" in html and "TriggerCrosstalkFix" in html, "画面(app.html)が配信される")

    # ドライバー登録(SteamVR の openvrpaths.vrpath を使う。実物の代わりに一時ファイル)
    d = st["driver"]
    check(d["dir_found"] and not d["registered"] and not d["paths_file"],
          "ドライバー: 見つかるが未登録。openvrpaths.vrpath はまだ無い")
    code, r = post("/api/driver/register", {})
    check(code == 409 and "SteamVR" in r["error"], "設定ファイルが無い(SteamVR 未起動)と登録は 409 で理由を返す")
    paths.parent.mkdir(parents=True)
    paths.write_text(json.dumps({"config": ["C:/x"], "external_drivers": ["C:/other"], "runtime": []}))
    code, r = post("/api/driver/register", {})
    check(code == 200 and r["registered"] and r["method"] == "json", "登録できる(vrpathreg が無ければ JSON を直接書く)")
    data = json.loads(paths.read_text())
    check(str(drv.resolve()) in data["external_drivers"] and "C:/other" in data["external_drivers"]
          and data["config"] == ["C:/x"], "既存の登録と他の項目を壊さない")
    check((paths.parent / "openvrpaths.vrpath.bak").exists(), "書き換え前のバックアップを残す")
    check(get("/api/status")["driver"]["registered"], "登録済みと判定される")
    code, r = post("/api/driver/register", {})
    check(code == 200 and r.get("already") and len(json.loads(paths.read_text())["external_drivers"]) == 2,
          "もう一度登録しても二重に増えない")

    # 改名前のドライバー(triggerdriftcomp)が残っていると補正が二重にかかるので、登録のときに外す
    legacy = "C:\\old\\driver\\triggerdriftcomp"
    data["external_drivers"].append(legacy)
    paths.write_text(json.dumps(data))
    d = get("/api/status")["driver"]
    check(not d["registered"] and d["legacy"] == [legacy], "旧版が残っていれば未登録として扱い、旧版の場所を返す")
    code, r = post("/api/driver/register", {})
    ext = json.loads(paths.read_text())["external_drivers"]
    check(code == 200 and r["removed_legacy"] == [legacy] and legacy not in ext
          and str(drv.resolve()) in ext and "C:/other" in ext and len(ext) == 2,
          "登録し直すと旧版だけが外れ、新版と他のドライバーは残る")
    check(get("/api/status")["driver"]["registered"], "旧版を外したあとは登録済みと判定される")

    # 登録の解除(アンインストール)
    moved = "D:\\moved\\driver\\triggercrosstalkfix"   # exe のフォルダを動かす前の古い場所
    data = json.loads(paths.read_text())
    data["external_drivers"] += [legacy, moved]
    paths.write_text(json.dumps(data))
    code, r = post("/api/driver/unregister", {})
    ext = json.loads(paths.read_text())["external_drivers"]
    check(code == 200 and r["unregistered"] and r["method"] == "json" and ext == ["C:/other"]
          and set(r["removed"]) == {str(drv.resolve()), legacy, moved},
          "解除すると新版・旧版・古い場所の登録が外れ、他のドライバーは残る")
    check(json.loads(paths.read_text())["config"] == ["C:/x"], "解除しても他の項目を壊さない")
    d = get("/api/status")["driver"]
    check(not d["registered"] and d["dir_found"], "解除したあとは未登録と判定される")
    code, r = post("/api/driver/unregister", {})
    check(code == 200 and r.get("already") and r["removed"] == [], "もう一度解除しても何も起きない")
    code, r = post("/api/driver/register", {})
    check(code == 200 and get("/api/status")["driver"]["registered"], "解除したあと登録し直せる")
    paths.rename(paths.with_name("away"))
    code, r = post("/api/driver/unregister", {})
    check(code == 200 and r.get("already"), "openvrpaths.vrpath が無ければ解除は何もせず成功する")
    paths.with_name("away").rename(paths)

    # セキュリティ: 別オリジン・別Host・JSON以外の POST は拒否
    code, _ = post("/api/enabled", {"enabled": False}, {"Origin": "http://evil.example"})
    check(code == 403, "別オリジンからの POST は 403")
    req = urllib.request.Request(BASE + "/api/enabled", data=b"{}", method="POST",
                                 headers={"Content-Type": "text/plain"})
    try:
        urllib.request.urlopen(req, timeout=5)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    check(code == 415, "JSON 以外の POST は 415")
    req = urllib.request.Request(BASE + "/api/status", headers={"Host": "evil.example"})
    try:
        urllib.request.urlopen(req, timeout=5)
        code = 200
    except urllib.error.HTTPError as e:
        code = e.code
    check(code == 403, "Host が違うと 403 (DNS rebinding 対策)")

    # 録画中は補正がオフになり、終われば元に戻る
    code, _ = post("/api/record", {"hand": "left", "phase": "pull", "seconds": 8})
    time.sleep(0.5)
    check(get("/api/status")["enabled"] and not (Path(tmp) / "enabled.restore").exists(),
          "ドライバーから生の値が来ていれば、録画中も補正は止めない")
    code, r = post("/api/record", {"hand": "left", "phase": "pull", "seconds": 8})
    check(code == 409, "録画中の二重開始は 409")
    while get("/api/record/status")["recording"]:
        time.sleep(0.3)
    s = get("/api/record/status")
    check(s["ok"], "pull の録画が成功: " + s["message"])
    check(get("/api/status")["enabled"], "録画が終わっても補正はオンのまま")

    # hold の擬似コントローラーは5秒ごとに向きを変えるので、36秒で6〜7方向(片側に寄らない)
    for phase, sec in (("circle0", 8), ("circle1", 8), ("hold", 36)):
        s = record("left", phase, sec)
        check(s["ok"], f"{phase} の録画が成功: {s['message']}")

    st = get("/api/status")["hands"]["left"]
    check(st["steps"] == [True] * 4, "4ステップとも記録済み")
    check(len(st["off_x"]) == 33 and not st["applied"], "プレビューのテーブルがあり、まだ未適用")
    check(abs(st["off_x"][-1] - 0.10) < 0.02 and abs(st["off_y"][-1] + 0.06) < 0.02,
          f"トリガー全開のずれ量を推定できた (x={st['off_x'][-1]:+.3f}, y={st['off_y'][-1]:+.3f}; 真値 +0.100/-0.060)")

    # 適用前: 擬似ドライバーは素通しなので、トリガー全開付近でスティックがずれて見える
    # (録画していない待機中の擬似コントローラーはスティックを動かさない)
    def worst_idle_drift(seconds):
        w = 0.0
        t0 = time.time()
        while time.time() - t0 < seconds:
            s = get("/api/live?hand=left")
            w = max(w, (s["x"] ** 2 + s["y"] ** 2) ** 0.5)
            time.sleep(0.05)
        return w
    before = worst_idle_drift(8.5)
    check(before > 0.08, f"適用前は待機中でもスティックがずれる (最大 {before:.3f})")

    code, r = post("/api/apply", {"hand": "left"})
    check(code == 200 and r["after_max"] < r["before_max"] * 0.2,
          f"適用: ずれ {r['before_max']:.3f} → {r['after_max']:.3f}")
    h = r["hold"]
    check(h and h["written"] and h["after"] < h["before"] * 0.3,
          f"手順4から位置依存の補正を作れた: 倒した位置のずれ {h['before']:.4f} → {h['after']:.4f} ({h['note']})" if h and h['ring_max'] else f"手順4から位置依存の補正を作れた: {h}")
    check(r["tilt"] and r["tilt"]["decided"] and r["tilt"]["ok"],
          f"位置依存の分も引くと、円の記録での確認が通る (差 {r['tilt'] and r['tilt']['dev']:.4f})")
    check(r["warning"] is None, "擬似ドライバーでは古いドライバーの警告を出さない")
    check(get("/api/status")["hands"]["left"]["applied"], "テーブルが適用済みになる")

    time.sleep(0.5)  # 擬似ドライバーが table.txt を読み直すのを待つ(実機のドライバーも最大1秒かかる)
    after = worst_idle_drift(8.5)
    check(after < 0.03, f"適用後は待機中のずれがほぼ消える (最大 {after:.3f}、適用前 {before:.3f})")

    post("/api/enabled", {"enabled": False})
    off = worst_idle_drift(8.5)
    check(off > 0.08, f"補正オフにするとまたずれる (最大 {off:.3f})")
    post("/api/enabled", {"enabled": True})

    # C++ の補正コアが、作られたテーブルを読める
    tbl = Path(tmp) / "table.txt"
    exe = os.environ.get("TCF_TEST_COMPENSATE")  # ビルドした test_compensate の場所(無ければ飛ばす)
    if exe and os.path.exists(exe):
        out = subprocess.run([exe, str(tbl)], capture_output=True, text=True, encoding="utf-8", errors="replace")
        check("ok: fit.py の出力を parse できる" in out.stdout, "C++ コアで table.txt を読めた")
    else:
        print("skip: TCF_TEST_COMPENSATE が無いので C++ コアでの読み込みは確かめない")
    check(any(l.startswith("ring ") for l in tbl.read_text(encoding="utf-8").splitlines()), "table.txt に ring 行が入る")

    # ring を読めない古いドライバー(shm version 2)が動いているときは、ring 行を書かずに保存して警告する
    old = subprocess.Popen([sys.executable, "-I", str(ROOT / "tools" / "ui_server.py"), "--mock", "--no-browser",
                            "--port", str(PORT + 1)], env={**env, "TCF_MOCK_DRIVER_VERSION": "2"},
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        old_base = f"http://127.0.0.1:{PORT + 1}"
        for _ in range(50):
            try:
                urllib.request.urlopen(old_base + "/api/status", timeout=5).close()
                break
            except Exception:
                time.sleep(0.1)
        req = urllib.request.Request(old_base + "/api/apply", data=json.dumps({"hand": "left"}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            r = json.load(resp)
        lines = tbl.read_text(encoding="utf-8").splitlines()
        check(r.get("warning") and "古く" in r["warning"] and not any(l.startswith("ring") for l in lines)
              and any(l.startswith("off_x") for l in lines),
              f"古いドライバーには ring 行を書かずに保存し、警告する: {r.get('warning')}")
    finally:
        old.terminate()
        old.wait(timeout=5)

    # 右手は別: まだ何も無い
    check(get("/api/status")["hands"]["right"]["steps"] == [False] * 4, "右手は未測定のまま")
    post("/api/reset", {"hand": "left"})
    check(get("/api/status")["hands"]["left"]["steps"] == [False] * 4, "リセットで測定データが消える")
    check(get("/api/status")["hands"]["left"]["applied"], "リセットしても適用済みテーブルは残る")
finally:
    srv.terminate()
    srv.wait(timeout=5)
    shutil.rmtree(tmp, ignore_errors=True)

print("ALL PASSED" if not fails else f"FAILED ({fails})")
sys.exit(1 if fails else 0)
