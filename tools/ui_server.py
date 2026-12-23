#!/usr/bin/env python3
"""設定画面。ローカルサーバー(http://127.0.0.1:8765/)を立て、専用ウィンドウで開く。

  python ui_server.py            # SteamVR に接続(SteamVR を起動しておく)
  python ui_server.py --mock     # 実機なしの動作確認用。擬似コントローラーとドライバーを動かす
  python ui_server.py --browser  # ウィンドウではなくブラウザで開く

ウィンドウは pywebview(Windows では Edge WebView2)で開く。pywebview が無い、または開けないときはブラウザで開く。
ウィンドウを閉じると終了する。

画面は ../ui/app.html。測定・フィット・適用は measure.py / fit.py と同じ処理を使う。
設定フォルダ(既定 %LOCALAPPDATA%/TriggerCrosstalkFix、環境変数 TCF_DIR で変更可)に
samples.csv, table.txt, enabled.txt を置く。ドライバーは table.txt と enabled.txt を約1秒ごとに読み直す。
"""
import argparse
import csv
import io
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fit  # noqa: E402
from tcf_common import (HANDS, RAW_DRIFT_VERSION, RAW_RING_VERSION, RawShm, cancel_resume, config_dir, drop_hand_rows,  # noqa: E402
                        drop_phase_rows, get_enabled as _get_enabled, pause_enabled, resume_enabled, save_phase_rows,
                        set_enabled as _set_enabled)

ROOT = Path(__file__).resolve().parent.parent


def resource(rel):
    """同梱ファイルの場所。PyInstaller で exe にしたときは展開先(_MEIPASS)から読む"""
    return Path(getattr(sys, "_MEIPASS", ROOT)) / rel


PHASES = {
    "pull": ("スティックを離して、トリガーをゆっくり引いて戻す。引き切ったら強弱をつけて握り込む", 24.0),
    "circle0": ("トリガーを離して、スティックを端まで倒して円を描く", 16.0),
    "circle1": ("トリガーを引いたまま、スティックを端まで倒して円を描く", 16.0),
    # hold は画面の矢印で1方向ずつ案内し、8方向そろえば秒数を待たずに終わる。秒数は上限
    "hold": ("(任意)画面の矢印の向きにスティックを端まで倒し、トリガーを1回引き切って離す。8方向", 120.0),
}
STEP_ORDER = ["pull", "circle0", "circle1", "hold"]
COUNTDOWN = 3.0
MIN_GUIDED = 3  # 手順4で、停止を押したときにそこまでを保存するのに要る向きの数(fit_ring が要る数)
MOCK_POS_K = 0.8  # 擬似コントローラーの位置依存の強さ
# 擬似コントローラーの中心のデッドゾーン(実機の Touch Plus と同じく拡大し直さない)。既定は無し。画面を試すとき用
MOCK_DZ = float(os.environ.get("TCF_MOCK_DZ", "0") or 0)
RATE = 90.0
# pull でスティックに触れていたとみなす、静止時の中心からの距離と、その割合。
# ずれは握り込みを含めて 0.2 程度を想定(gen_synth.py と README の sat 例)。実機でそれより大きいなら広げること
STICK_TOUCH_RADIUS = 0.4
STICK_TOUCH_FRAC = 0.05


CFG = config_dir()
CSV_PATH = CFG / "samples.csv"
TABLE_PATH = CFG / "table.txt"
ENABLED_PATH = CFG / "enabled.txt"
LOCK = threading.Lock()  # samples.csv / table.txt / enabled.txt の更新をまとめる(別プロセスとは tcf_common.file_lock)
# 録画の開始(「録画中でなければ始める」の確認と STATE.recorder の差し替え)をまとめる。
# ThreadingHTTPServer はリクエストごとにスレッドを作るので、まとめないと同時に2つ始まり、片方を見失う
REC_LOCK = threading.Lock()


# ---------- 設定ファイル ----------
def get_enabled():
    return _get_enabled(CFG)


def set_enabled(v):
    _set_enabled(v, CFG)


def table_offsets(hand):
    """適用済み table.txt の (off_x, off_y)。無ければ None"""
    blocks = fit.read_existing(str(TABLE_PATH))
    b = blocks.get(hand)
    if not b:
        return None
    ox = oy = None
    for line in b:
        k, *rest = line.split()
        if k == "off_x":
            ox = [float(v) for v in rest]
        elif k == "off_y":
            oy = [float(v) for v in rest]
    return (ox, oy) if ox and oy else None


def table_drift(hand):
    """適用済み table.txt の dz / drift_* と sat(fit.DriftState に渡せる形)。drift_* が無ければ None"""
    b = fit.read_existing(str(TABLE_PATH)).get(hand) or []
    vals = {line.split()[0]: [float(v) for v in line.split()[1:]] for line in b if line.split()[0] != "hand"}
    if "drift_x" not in vals or "drift_y" not in vals:
        return None
    ring = None
    if all(k in vals for k in ("drift_ring", "drift_ring_x", "drift_ring_y")):
        r, dirs, bins = vals["drift_ring"][0], int(vals["drift_ring"][1]), len(vals["drift_x"])
        ring = {"r": r, **{k: [vals["drift_ring_" + k][i * bins:(i + 1) * bins] for i in range(dirs)] for k in "xy"}}
    zone = None
    if "sat" in vals:
        zone = dict(zip(("dx", "dy", "c", "lo", "hi", "qo", "mid"), vals["sat"]))
        zone.setdefault("mid", (zone["lo"] + zone["hi"]) / 2)
    return {"dz": vals.get("dz", [0.0])[0], "x": vals["drift_x"], "y": vals["drift_y"], "ring": ring}, zone


def table_ring(hand):
    """適用済み table.txt の ring(fit.ring_offset に渡せる形)。無ければ None"""
    b = fit.read_existing(str(TABLE_PATH)).get(hand) or []
    vals = {line.split()[0]: line.split()[1:] for line in b}
    if "ring" not in vals or "ring_x" not in vals or "ring_y" not in vals or "bins" not in vals:
        return None
    r, dirs, bins = float(vals["ring"][0]), int(vals["ring"][1]), int(vals["bins"][0])

    def grid(k):
        v = [float(x) for x in vals[k]]
        return [v[i * bins:(i + 1) * bins] for i in range(dirs)]
    return {"r": r, "x": grid("ring_x"), "y": grid("ring_y")}


def lerp_table(arr, t):
    if not arr or len(arr) < 2:
        return 0.0
    p = min(max(t, 0.0), 1.0) * (len(arr) - 1)
    i = min(int(p), len(arr) - 2)
    return arr[i] + (arr[i + 1] - arr[i]) * (p - i)


# ---------- SteamVR へのドライバー登録 ----------
def openvr_paths_file():
    p = os.environ.get("TCF_OPENVR_PATHS")  # テスト用の差し替え
    if p:
        return Path(p)
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "openvr" / "openvrpaths.vrpath"
    return Path.home() / ".config" / "openvr" / "openvrpaths.vrpath"


def find_driver_dir():
    """配布フォルダの driver/triggercrosstalkfix を探す。見つからなければ (None, 理由)"""
    cands = []
    env = os.environ.get("TCF_DRIVER_DIR")
    if env:
        cands.append(Path(env))
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).resolve().parent / "driver" / "triggercrosstalkfix")
    cands += [ROOT / "driver" / "triggercrosstalkfix", ROOT / "build" / "package" / "triggercrosstalkfix"]
    for c in cands:
        if (c / "driver.vrdrivermanifest").exists():
            if os.name == "nt" and not (c / "bin" / "win64" / "driver_triggercrosstalkfix.dll").exists():
                return None, "driver_triggercrosstalkfix.dll がありません"
            return c.resolve(), None
    return None, "driver\\triggercrosstalkfix が見つかりません"


def _norm(p):
    return os.path.normcase(os.path.normpath(str(p)))


def _read_paths():
    return json.loads(openvr_paths_file().read_text(encoding="utf-8"))


def vrserver_pids():
    """動いている vrserver.exe の PID の集合。調べられなければ None"""
    if os.name != "nt":
        return None
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq vrserver.exe", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=10,
                             creationflags=0x08000000).stdout  # CREATE_NO_WINDOW
    except Exception:
        return None
    return parse_tasklist_pids(out, "vrserver.exe")


def parse_tasklist_pids(out, image):
    # 該当なしのときは「情報: ...」の1行だけが出る(文言は言語で変わる)ので、名前と数字の PID が揃う行だけを拾う
    pids = set()
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 2 and row[0].lower() == image and row[1].isdigit():
            pids.add(int(row[1]))
    return pids


def steamvr_running():
    return bool(vrserver_pids())


# 改名前のドライバーのフォルダ名。これが登録されたままだと、新旧の両方が vtable をフックして補正が二重にかかる
LEGACY_DRIVER_NAME = "triggerdriftcomp"


def _dir_name(e):
    # os.path.basename は Linux だと \ で区切らないので、テストを CI(Linux)でも通すために両方で区切る
    return str(e).rstrip("\\/").replace("\\", "/").rsplit("/", 1)[-1].lower()


def _legacy_entries(ext):
    return [e for e in ext if _dir_name(e) == LEGACY_DRIVER_NAME]


def _own_entries(ext):
    # 自分の場所(find_driver_dir)と一致するかではなくフォルダ名で選ぶ。exe のフォルダを移動・削除したあとに残った
    # 古い場所の登録も外せるし、driver フォルダが見つからない状態でも解除できる
    return [e for e in ext if _dir_name(e) in ("triggercrosstalkfix", LEGACY_DRIVER_NAME)]


def _write_paths(data):
    """openvrpaths.vrpath を直接書き換える。最初の1回だけ .bak を残し、途中で落ちても壊れないよう置き換えで書く"""
    pf = openvr_paths_file()
    bak = pf.with_name(pf.name + ".bak")
    if not bak.exists():
        shutil.copy2(pf, bak)
    tmp = pf.with_name(pf.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, pf)


def driver_status():
    d, why = find_driver_dir()
    pf = openvr_paths_file()
    info = {"dir_found": d is not None, "dir_error": why, "paths_file": pf.exists(), "registered": False,
            "legacy": [], "steamvr_running": steamvr_running()}
    if d is not None and pf.exists():
        try:
            ext = _read_paths().get("external_drivers") or []
            info["legacy"] = _legacy_entries(ext)
            # 旧版が残っているうちは未登録として扱い、登録のポップアップで外してもらう
            info["registered"] = any(_norm(e) == _norm(d) for e in ext) and not info["legacy"]
        except (OSError, ValueError) as e:
            info["dir_error"] = f"openvrpaths.vrpath を読めません: {e}"
    return info


def register_driver():
    st = driver_status()
    if not st["dir_found"]:
        return {"error": f"ドライバーが見つかりません ({st['dir_error']})。配布フォルダのまま実行しているか確認してください"}, 409
    if st["registered"]:
        return {"registered": True, "already": True, "steamvr_running": st["steamvr_running"]}
    if not st["paths_file"]:
        return {"error": "SteamVR をまだ一度も起動していないようです。SteamVR を起動してから、もう一度試してください"}, 409
    d, _ = find_driver_dir()
    legacy = st["legacy"]
    method = None
    try:
        data = _read_paths()
        has_new = any(_norm(e) == _norm(d) for e in data.get("external_drivers") or [])
        # 公式ツール vrpathreg があればそれを使う(SteamVR の場所は同じファイルの runtime に書いてある)
        if os.name == "nt":
            for rt in data.get("runtime") or []:
                exe = Path(rt) / "bin" / "win64" / "vrpathreg.exe"
                if exe.exists():
                    cmds = ([] if has_new else [["adddriver", str(d)]]) + [["removedriver", e] for e in legacy]
                    ok = True
                    for c in cmds:
                        r = subprocess.run([str(exe), *c], capture_output=True, text=True,
                                           timeout=20, creationflags=0x08000000)
                        ok = ok and r.returncode == 0
                    if ok and driver_status()["registered"]:
                        method = "vrpathreg"
                    break
        if method is None:  # vrpathreg が使えない・効かなかったときは、同じ内容を直接書く
            data = _read_paths()
            ext = data.get("external_drivers") or []
            ext = [e for e in ext if e not in _legacy_entries(ext)]
            if not any(_norm(e) == _norm(d) for e in ext):
                ext.append(str(d))
            data["external_drivers"] = ext
            _write_paths(data)
            method = "json"
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {"error": f"登録に失敗しました: {e}"}, 500
    st = driver_status()
    if not st["registered"]:
        return {"error": "登録したはずですが、確認できませんでした。install.bat を試してください"}, 500
    return {"registered": True, "method": method, "removed_legacy": legacy, "steamvr_running": st["steamvr_running"]}


def unregister_driver():
    """SteamVR から新旧のドライバーの登録を外す(uninstall.bat と同じ)。測定データとテーブルは消さない"""
    running = steamvr_running()
    pf = openvr_paths_file()
    if not pf.exists():
        return {"unregistered": True, "already": True, "removed": [], "steamvr_running": running}
    method = None
    try:
        data = _read_paths()
        ours = _own_entries(data.get("external_drivers") or [])
        if not ours:
            return {"unregistered": True, "already": True, "removed": [], "steamvr_running": running}
        if os.name == "nt":
            for rt in data.get("runtime") or []:
                exe = Path(rt) / "bin" / "win64" / "vrpathreg.exe"
                if exe.exists():
                    for e in ours:  # vrpathreg は登録されている文字列そのもので照合するので、書いてあるとおりに渡す
                        subprocess.run([str(exe), "removedriver", e], capture_output=True, text=True,
                                       timeout=20, creationflags=0x08000000)
                    if not _own_entries(_read_paths().get("external_drivers") or []):
                        method = "vrpathreg"
                    break
        if method is None:  # vrpathreg が使えない・外しきれなかったときは、直接書く
            data = _read_paths()
            ext = data.get("external_drivers") or []
            data["external_drivers"] = [e for e in ext if e not in _own_entries(ext)]
            _write_paths(data)
            method = "json"
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {"error": f"登録の解除に失敗しました: {e}"}, 500
    try:
        left = _own_entries(_read_paths().get("external_drivers") or [])
    except (OSError, ValueError) as e:
        return {"error": f"解除したはずですが、確認できませんでした: {e}"}, 500
    if left:
        return {"error": "解除したはずですが、まだ登録が残っています。uninstall.bat を試してください"}, 500
    return {"unregistered": True, "method": method, "removed": ours, "steamvr_running": running}


# ---------- コントローラー入力 ----------
class Reader:
    """最新のサンプルを手ごとに保持する。
    x, y は SteamVR に届いている値(補正が効いていれば補正後)、raw_x, raw_y はドライバーが受け取った生の値。
    raw_ok が False のとき(古いドライバーなど)は生の値が分からない"""

    def __init__(self):
        self.latest = {h: self.disconnected() for h in HANDS}
        self.vr_ok = False
        self.message = ""
        self.driver_version = None  # 動いているドライバーの共有メモリの version。分からなければ None

    @staticmethod
    def disconnected():
        return {"connected": False, "trigger": 0.0, "x": 0.0, "y": 0.0,
                "raw_x": 0.0, "raw_y": 0.0, "raw_trigger": 0.0, "raw_ok": False}

    def get(self, hand):
        return dict(self.latest[hand])


class ProcessWatch:
    """プロセスが終わったかを、プロセスのハンドルで調べる(Windows のみ。ほかでは何も分からない)。
    tasklist は1回 0.25 秒ほどかかり、その間スティックの値が止まって録画に混ざるので、読み取りの合間には使わない。
    ハンドルを持っている間は PID が使い回されないので、終わったあとに別のプロセスが同じ PID になっても取り違えない"""
    SYNCHRONIZE = 0x00100000

    def __init__(self, pids):
        self.handles = []
        if os.name != "nt" or not pids:
            return
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        self._k = k
        for pid in pids:
            h = k.OpenProcess(self.SYNCHRONIZE, False, pid)
            if h:
                self.handles.append(h)

    def known(self):
        return bool(self.handles)

    def _exited(self, h):
        return self._k.WaitForSingleObject(h, 0) == 0  # WAIT_OBJECT_0: 終わっている

    def any_exited(self):
        return any(self._exited(h) for h in self.handles)

    def all_exited(self):
        return all(self._exited(h) for h in self.handles)

    def close(self):
        for h in self.handles:
            self._k.CloseHandle(h)
        self.handles = []


class VrReader(Reader):
    """SteamVR からコントローラーの入力を読む。SteamVR の終了・再起動をまたいでも自分で繋ぎ直す (#31)。
    - Background で繋ぐ。SteamVR が起動していなければ init が失敗するので、起動されるまで待つ
    - VREvent_Quit を受けたらすぐ切断し、その vrserver が消えるまでは繋ぎ直さない
    - 繋いだ vrserver のプロセスが終わっていないかを、読むたびに確かめる"""

    RETRY_SEC = 2.0          # SteamVR が無いときに繋ぎ直す間隔
    QUIT_WAIT_SEC = 30.0     # Quit のあと vrserver が消えるのを待つ上限
    QUIT_UNKNOWN_SEC = 5.0   # Quit を受けた vrserver のプロセスが分からないときに待つ時間

    def __init__(self, stick_axis=0, trigger_axis=1, start=True):
        super().__init__()
        self.stick_axis, self.trigger_axis = stick_axis, trigger_axis
        self.vrs = None
        self.watch = None       # 繋いだ vrserver の ProcessWatch
        self.quit_watch = None  # Quit を受けた vrserver の ProcessWatch。これが終わるまで繋ぎ直さない
        self.wait_until = 0.0
        if start:
            threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        try:
            import openvr
        except ImportError:
            self.message = "pyopenvr が必要です: pip install openvr"
            return
        shm = RawShm()
        ev = openvr.VREvent_t()
        while True:
            time.sleep(self.step(openvr, shm, ev))

    def drop(self, openvr, message):
        """切断して、値を「未接続」にする。古い値を接続中のまま残すと、止まった値を録画できてしまう"""
        self.vrs = None
        if self.watch is not None:
            self.watch.close()
            self.watch = None
        self.vr_ok = False
        self.message = message
        self.latest = {h: self.disconnected() for h in HANDS}
        try:
            openvr.shutdown()
        except Exception:
            pass

    def step(self, openvr, shm, ev):
        """繋ぐ・確かめる・読むを1回ぶん行い、次に呼ぶまで待つ秒数を返す"""
        now = time.monotonic()
        if self.vrs is None:
            if self.quit_watch is not None:
                # 終了中の vrserver に繋ぎ直すと、すぐ消える相手に繋いだまま気づけなくなる
                w = self.quit_watch
                if now < self.wait_until and not (w.known() and w.all_exited()):
                    return 0.5
                w.close()
                self.quit_watch = None
            try:
                # Other だと、SteamVR が起動していないとき vrserver を自分で起動してしまう。
                # その vrserver は利用者があとから SteamVR を起動すると消え、こちらは消えた相手に繋いだまま残る
                openvr.init(openvr.VRApplication_Background)
                self.vrs = openvr.VRSystem()
            except Exception as e:  # SteamVR 未起動など
                self.drop(openvr, f"SteamVR に接続できません。SteamVR を起動してください ({type(e).__name__} {e})")
                return self.RETRY_SEC
            self.watch = ProcessWatch(vrserver_pids())
            self.vr_ok = True
            self.message = ""

        # Quit を読まずにいると、SteamVR の終了時に「時間内に終わらなかった」として kill される
        try:
            quit_ = False
            while self.vrs.pollNextEvent(ev):
                if ev.eventType == openvr.VREvent_Quit:
                    quit_ = True
        except Exception:
            self.drop(openvr, "SteamVR との接続が切れました。つなぎ直しています")
            return 0.5
        if quit_:
            self.quit_watch, self.watch = self.watch, None
            self.wait_until = now + (self.QUIT_WAIT_SEC if self.quit_watch.known() else self.QUIT_UNKNOWN_SEC)
            self.drop(openvr, "SteamVR が終了しました。SteamVR を起動すると自動でつながります")
            return 0.5

        # 消えた vrserver への呼び出しは例外を投げず「未接続」が返るだけなので、例外では切断に気づけない
        if self.watch.any_exited():
            self.drop(openvr, "SteamVR との接続が切れました。つなぎ直しています")
            return 0.0

        for hand in HANDS:
            role = openvr.TrackedControllerRole_LeftHand if hand == "left" else openvr.TrackedControllerRole_RightHand
            s = self.disconnected()
            try:
                idx = self.vrs.getTrackedDeviceIndexForControllerRole(role)
                if idx != openvr.k_unTrackedDeviceIndexInvalid and self.vrs.isTrackedDeviceConnected(idx):
                    ok, st = self.vrs.getControllerState(idx)
                    if ok:
                        ax = st.rAxis[self.stick_axis]
                        trig = float(st.rAxis[self.trigger_axis].x)
                        s = {"connected": True, "trigger": trig, "x": float(ax.x), "y": float(ax.y),
                             "raw_x": float(ax.x), "raw_y": float(ax.y), "raw_trigger": trig, "raw_ok": False}
                        self.driver_version = shm.version()
                        raw = shm.get(hand)
                        if raw:
                            # トリガーも共有メモリの値を使い、スティックと同じ瞬間の組にする
                            s["raw_x"], s["raw_y"], s["raw_trigger"], s["raw_ok"] = raw[0], raw[1], raw[2], True
            except Exception:
                self.drop(openvr, "SteamVR との接続が切れました。つなぎ直しています")
                return 0.5
            self.latest[hand] = s
        return 1 / 120


class MockReader(Reader):
    """実機なしで全体を試すための擬似コントローラーと擬似ドライバー。
    ずれは 0.10 t^2 / -0.06 t (右手は符号反転)に、倒した位置で (1 + MOCK_POS_K·x) 倍になる位置依存を掛けたもの。
    TCF_MOCK_DZ を与えると、コントローラー側の中心のデッドゾーンも模擬する。
    適用済みテーブルがあれば、ドライバーと同じように補正する。版 4 以降で drift_* 行があれば fit.DriftState
    (握り込みも含めて C++ と同じ)、それ以外は off と ring の引き算(握り込みのデッドゾーンは模擬しない)"""

    def __init__(self, recorder_getter):
        super().__init__()
        self.vr_ok = True
        self.recorder_getter = recorder_getter
        # e2e で古いドライバーを模擬する(既定は ring を読める版)
        self.driver_version = int(os.environ.get("TCF_MOCK_DRIVER_VERSION", RAW_DRIFT_VERSION))
        self.t0 = time.time()
        self._cache = {}
        threading.Thread(target=self.loop, daemon=True).start()

    def true_drift(self, hand, t, sx=0.0):
        k = (1.0 if hand == "left" else -1.0) * (1 + MOCK_POS_K * sx)
        return k * 0.10 * t * t, k * -0.06 * t

    def driver_correct(self, hand, t, rx, ry):
        """ドライバーと同じ補正をかけた値 (x, y)。補正オフやテーブルが無ければ生の値のまま"""
        if not get_enabled():
            return rx, ry
        mt = TABLE_PATH.stat().st_mtime if TABLE_PATH.exists() else None
        if self._cache.get("mt") != mt:
            self._cache = {"mt": mt}
            for h in HANDS:
                drift = table_drift(h) if self.driver_version >= RAW_DRIFT_VERSION else None
                # 新しい補正は握り込みの状態を持つので、テーブルが変わったときだけ作り直す
                self._cache[h] = (table_offsets(h), table_ring(h), fit.DriftState(*drift) if drift else None)
        off, ring, state = self._cache.get(hand, (None, None, None))
        if state:
            return state.step(t, rx, ry)
        if not off:
            return rx, ry
        sx, sy = lerp_table(off[0], t), lerp_table(off[1], t)
        ex, ey = fit.ring_offset(ring, t, rx - sx, ry - sy)
        return max(-1, min(1, rx - sx - float(ex))), max(-1, min(1, ry - sy - float(ey)))

    def loop(self):
        while True:
            now = time.time() - self.t0
            rec = self.recorder_getter()
            phase = rec.phase if rec and rec.recording and rec.counting_done else None
            for hand in HANDS:
                a = now * 1.0
                if phase == "pull":
                    t, sx, sy = 0.5 - 0.5 * math.cos(2 * math.pi * now / 6.0), 0.0, 0.0
                elif phase == "circle0":
                    t, sx, sy = 0.0, 0.95 * math.cos(a), 0.95 * math.sin(a)
                elif phase == "circle1":
                    t, sx, sy = 1.0, 0.95 * math.cos(a), 0.95 * math.sin(a)
                elif phase == "hold":
                    # 画面の矢印の向きに端まで倒し、3秒ごとに、前後 0.8 秒は離してトリガーを1往復
                    tgt = rec.guide.target if rec.guide else None
                    ang = math.radians(tgt if tgt is not None else 0)
                    u = now % 3.0
                    t = 0.0 if not 0.8 <= u < 2.2 else 0.5 - 0.5 * math.cos(2 * math.pi * (u - 0.8) / 1.4)
                    sx, sy = math.cos(ang), math.sin(ang)  # ガードに押し当てた端
                else:
                    t, sx, sy = 0.5 - 0.5 * math.cos(2 * math.pi * now / 8.0), 0.0, 0.0
                dx, dy = self.true_drift(hand, t, sx)
                rx, ry = sx + dx, sy + dy
                r = math.hypot(rx, ry)
                if r < MOCK_DZ:  # コントローラー側の中心のデッドゾーン(拡大し直さない)
                    rx, ry = 0.0, 0.0
                elif r > 1:  # 実機と同じく半径1の円で頭打ち
                    rx, ry = rx / r, ry / r
                cx, cy = self.driver_correct(hand, t, rx, ry)
                self.latest[hand] = {"connected": True, "trigger": t, "x": cx, "y": cy,
                                     "raw_x": rx, "raw_y": ry, "raw_trigger": t, "raw_ok": True}
            time.sleep(1 / RATE)


# ---------- 録画 ----------
class Recorder:
    """録画の状態は countdown → recording → validating → saving → done と進む。
    中断(stop)は saving より前なら効き、保存しない。saving に入ったあとの中断は、保存を最後まで済ませる
    (途中でやめると、置き換えの途中で止まったように見えるだけで得るものがない)"""

    def __init__(self, reader, hand, phase, seconds, start=True):
        self.reader, self.hand, self.phase, self.seconds = reader, hand, phase, seconds
        self.recording = True
        self.counting_done = False
        self.ok = False
        self.progress = 0.0
        self.samples = 0
        self.message = "準備中"
        self.state = "countdown"
        self.guide = fit.HoldGuide() if phase == "hold" else None
        self._stop = False
        self._finish = False
        self._lock = threading.Lock()  # 中断と「保存に入る」をぶつけない
        if start:
            threading.Thread(target=self.run, daemon=True).start()

    def stop(self):
        """中断を頼む。保存より前で間に合えば True。
        手順4の案内中に MIN_GUIDED 方向以上測れていれば、中断ではなく、そこまでを保存して終える(False を返す)"""
        with self._lock:
            if self.state in ("saving", "done"):
                return False
            if self.guide and self.state == "recording" and len(self.guide.done) >= MIN_GUIDED:
                self._finish = True
                return False
            self._stop = True
            return True

    def _begin_save(self):
        """中断されていなければ saving に進んで True。中断されていれば False"""
        with self._lock:
            if self._stop:
                return False
            self.state = "saving"
            return True

    def run(self):
        paused = False
        try:
            # ドライバーから生の値が来ていれば、補正はかけたままでよい。
            # 来ていない(古いドライバー)ときだけ、記録する値が補正後にならないよう補正を止める。
            # 止めると、録画中に exe を閉じたときに補正がオフのまま残りうるので、止めずに済むならそうする
            use_raw = self.reader.get(self.hand)["raw_ok"]
            if not use_raw:
                paused = pause_enabled(CFG)  # ドライバーが読み直すまでの約1秒は、下のカウントダウンで待つ
            guide = PHASES[self.phase][0]
            # 経過時間は monotonic で測る。time.time() は時計合わせで戻ったり跳んだりする
            t0 = time.monotonic()
            while time.monotonic() - t0 < COUNTDOWN and not self._stop:
                self.message = f"あと{COUNTDOWN - (time.monotonic() - t0):.0f}秒で開始: {guide}"
                time.sleep(0.05)
            self.counting_done = True
            self.state = "recording"
            rows = []
            t0 = time.monotonic()
            while not self._stop and not self._finish:
                now = time.monotonic() - t0
                if now >= self.seconds:
                    break
                s = self.reader.get(self.hand)
                n = len(rows)
                if s["connected"]:
                    if use_raw:
                        # 補正はかかったままなので、生の値が途切れた瞬間のサンプルは混ぜない
                        if s["raw_ok"]:
                            rows.append((now, s["raw_trigger"], s["raw_x"], s["raw_y"]))
                    else:
                        rows.append((now, s["trigger"], s["x"], s["y"]))
                self.samples = len(rows)
                if self.guide:
                    if len(rows) > n:
                        self.guide.feed(*rows[-1][1:])
                    self.progress = self.guide.index / len(fit.GUIDE_DIRS)
                    self.message = self.guide.message()
                    if self.guide.finished:
                        break
                else:
                    self.progress = now / self.seconds
                    self.message = f"記録中 {len(rows)} サンプル: {guide}"
                time.sleep(1 / RATE)
            if self._stop:
                self.message = "中断しました"
                return
            self.progress = 1.0
            self.state = "validating"
            err = self.validate(rows)
            if err:
                self.message = err
                return
            # 検証している間に中断されたかもしれないので、保存の直前にもう一度見る
            if not self._begin_save():
                self.message = "中断しました"
                return
            self.save(rows)
            self.ok = True
            self.message = f"記録完了 {len(rows)} サンプル"
        except Exception as e:  # 保存できなかった など。画面に理由を出す
            self.message = f"記録に失敗しました: {e}"
        finally:
            try:
                if paused:
                    resume_enabled(CFG)
            except Exception as e:
                # 戻せなくても recording は必ず下ろす(下ろさないと、以降の録画がずっと 409 になる)。
                # 目印は残っているので、次に起動したときに戻す
                self.message += f"(補正をオンに戻せませんでした: {e})"
            finally:
                self.state = "done"
                self.recording = False

    def validate(self, rows):
        if len(rows) < 100:
            return "サンプルが少なすぎます。コントローラーが接続されているか確認してください"
        trig = [r[1] for r in rows]
        if self.phase == "pull" and max(trig) < 0.8:
            return "トリガーを最後まで引けていません。もう一度記録してください"
        if self.phase == "pull" and self.stick_touched(rows):
            return "記録中にスティックが動いています。スティックから指を離して、もう一度記録してください"
        if self.phase in ("circle0", "circle1"):
            # 合格の条件は解析(fit.tilt_check)と同じ。違うと、合格したのに位置依存を確認できない記録ができる
            why = fit.circle_problem(self.phase, np.array([(tr, x, y) for _, tr, x, y in rows]))
            if why:
                return f"{why}。もう一度記録してください"
        if self.phase == "hold":
            segs, dropped = fit.segment_hold(np.array([(tr, x, y) for _, tr, x, y in rows]))
            # 向きの散らばりだけを見たいので、テーブルは 0 で試す
            ring, note = fit.fit_ring(segs, [0.0] * 33, [0.0] * 33)
            if ring is None:
                moved = f"(スティックが動いた・倒し具合が範囲外などで使えなかった往復が {dropped} 回)" if dropped else ""
                return f"{note}{moved}。もう一度記録してください"
        return None

    @staticmethod
    def stick_touched(rows):
        """pull の記録で、スティックを倒していたか。
        想定するずれより十分大きく動いたサンプルが一定以上あれば、指が触れていたとみなす。
        混ざると fit.py の中央値がその向きに引っ張られ、テーブル全体がずれる"""
        rest = [(x, y) for _, tr, x, y in rows if tr < 0.03]
        if len(rest) < 20:
            return False  # 静止時の中心が決まらない。fit.py 側でサンプル不足として弾かれる
        bx = sorted(p[0] for p in rest)[len(rest) // 2]
        by = sorted(p[1] for p in rest)[len(rest) // 2]
        far = sum(1 for _, _, x, y in rows if math.hypot(x - bx, y - by) > STICK_TOUCH_RADIUS)
        return far / len(rows) > STICK_TOUCH_FRAC

    def save(self, rows):
        with LOCK:
            save_phase_rows(CSV_PATH, self.hand, self.phase,
                            [(self.hand, self.phase, f"{t:.4f}", f"{tr:.5f}", f"{x:.5f}", f"{y:.5f}")
                             for t, tr, x, y in rows])


# ---------- API ----------
class State:
    reader: Reader = None
    recorder: Recorder = None


def status():
    msg = STATE.reader.message
    try:
        data = fit.load(str(CSV_PATH))
    except ValueError as e:
        # 壊れた記録で画面全体を止めない。測定し直すかリセットすれば直る
        data = {}
        msg = msg or f"記録 (samples.csv) が壊れています。リセットして測定し直してください: {e}"
    out = {"enabled": get_enabled(), "vr_ok": STATE.reader.vr_ok, "message": msg,
           "driver": driver_status(), "hands": {}}
    for h in HANDS:
        steps = [(h, p) in data for p in STEP_ORDER]
        ox, oy, diag = [], [], None
        if (h, "pull") in data:
            try:
                a, b, d = fit.fit_hand(data[(h, "pull")], 33)
                ox, oy, diag = a.tolist(), b.tolist(), d
            except ValueError:
                pass
        out["hands"][h] = {"steps": steps, "off_x": ox, "off_y": oy,
                           "applied": table_offsets(h) is not None,
                           "before_max": diag["before_max"] if diag else None,
                           "after_max": diag["after_max"] if diag else None}
    return out


def api_get(path, q):
    if path == "/api/status":
        return status()
    if path == "/api/live":
        hand = (q.get("hand") or ["left"])[0]
        if hand not in HANDS:
            return {"error": "hand が不正です"}, 400
        return STATE.reader.get(hand)
    if path == "/api/record/status":
        r = STATE.recorder
        if not r:
            return {"recording": False, "ok": False, "progress": 0, "samples": 0, "message": "待機中"}
        out = {"recording": r.recording, "ok": r.ok, "progress": r.progress, "samples": r.samples,
               "message": r.message, "phase": r.phase, "hand": r.hand, "guide": None}
        g = r.guide
        if g and r.counting_done and r.recording:
            # 画面に矢印を出すための情報。target は度(右が 0、反時計回り)
            out["guide"] = {"target": g.target, "index": g.index, "total": len(fit.GUIDE_DIRS),
                            "stage": g.stage, "done": list(g.done), "note": g.note}
        return out
    return {"error": "not found"}, 404


def _is_number(v):
    # bool は int の仲間だが、秒数としては受け付けない
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def api_post(path, body):
    if not isinstance(body, dict):
        return {"error": "JSON のオブジェクトで送ってください"}, 400
    if path == "/api/enabled":
        # 欠けている・真偽値でないときは変えない。bool(None) で False にすると、空の {} で補正が止まる
        v = body.get("enabled")
        if not isinstance(v, bool):
            return {"error": "enabled は true / false で指定してください"}, 400
        cancel_resume(CFG)  # 録画中に切り替えられたら、録画の終わりに元へ戻さない
        set_enabled(v)
        return {"enabled": get_enabled()}
    if path == "/api/record":
        hand, phase = body.get("hand"), body.get("phase")
        if not isinstance(hand, str) or not isinstance(phase, str) or hand not in HANDS or phase not in PHASES:
            return {"error": "hand / phase が不正です"}, 400
        seconds = body.get("seconds")
        if seconds is None:
            seconds = PHASES[phase][1]
        # NaN は比べると必ず False なので、下の範囲の確認で弾かれる
        if not _is_number(seconds) or not 2.0 <= float(seconds) <= 120.0:
            return {"error": "seconds は 2〜120 の数"}, 400
        seconds = float(seconds)
        with REC_LOCK:  # 確認から開始までを1つにする
            if STATE.recorder and STATE.recorder.recording:
                return {"error": "すでに記録中です"}, 409
            if not STATE.reader.get(hand)["connected"]:
                return {"error": f"{'左' if hand == 'left' else '右'}手のコントローラーが見つかりません"}, 409
            STATE.recorder = Recorder(STATE.reader, hand, phase, seconds)
        return {"started": True}
    if path == "/api/record/stop":
        with REC_LOCK:
            r = STATE.recorder
        stopped = bool(r and r.recording and r.stop())
        return {"stopped": stopped}
    if path == "/api/apply":
        hand = body.get("hand")
        if not isinstance(hand, str) or hand not in HANDS:
            return {"error": "hand が不正です"}, 400
        with LOCK:
            try:
                # ring を読めないドライバーが動いているなら、書く前に外す。書いてから警告しても、古いドライバーは
                # そのテーブルを読めず、SteamVR を再起動すると補正が全部止まる
                ver = STATE.reader.driver_version
                old_driver = ver is not None and ver < RAW_RING_VERSION
                ox, oy, d, tilt = fit.apply_hand(str(CSV_PATH), str(TABLE_PATH), hand, allow_ring=not old_driver)
            except ValueError as e:
                return {"error": str(e)}, 400
        res = {"before_max": d["before_max"], "after_max": d["after_max"], "samples": d["samples"], "tilt": None,
               "hold": None, "warning": None, "drift": None}
        g = d["drift_fit"]
        cmax, hmed, hmax = g["residual"]
        res["drift"] = {"dz": d["dz"], "written": d["drift"] is not None, "ring": g["ring"] is not None,
                        "center_max": cmax, "hold_median": hmed, "hold_max": hmax,
                        "driver_ready": ver is None or ver >= RAW_DRIFT_VERSION}
        if res["drift"]["written"] and res["drift"]["driver_ready"]:
            res["after_max"] = cmax  # 画面に出す「補正後」は、ドライバーが実際にかける新しい補正のもの
        hd = d.get("hold")
        if hd:
            res["hold"] = {"segments": hd["segments"], "dropped": hd["dropped"], "note": hd["note"],
                           "ring_max": hd["ring"]["max"] if hd["ring"] else None, "written": d["ring"] is not None,
                           "before": hd["before"], "after": hd["after"]}
        warnings = []
        if hd and hd["skipped"] or old_driver:
            warnings.append("動いているドライバーが古く、位置依存の補正と、デッドゾーンと端の頭打ちを入れた新しい補正を"
                            "読めないので、その分は入れずに保存しました。"
                            "ドライバーを更新して SteamVR を再起動してから、もう一度保存してください")
        elif ver is not None and ver < RAW_DRIFT_VERSION:
            warnings.append("新しい補正(デッドゾーンと端の頭打ちを入れた補正)もテーブルに書きましたが、動いているドライバーは"
                            "まだ使えません(前と同じ補正のままです)。ドライバーを更新して SteamVR を再起動すると効きます")
        if d.get("ring_stripped"):
            names = "・".join("左手" if h == "left" else "右手" for h in d["ring_stripped"])
            warnings.append(f"動いているドライバーが古いので、{names}のテーブルからも位置依存の補正と新しい補正の行を外しました"
                            "(残すと古いドライバーはテーブル全体を読めず、両手とも補正が止まります)。"
                            f"ドライバーを更新したら、{names}ももう一度保存してください")
        res["warning"] = " ".join(warnings) or None
        if tilt:
            # ok は「位置依存ありと言えるほどの差が無い」。判定できたかどうかは decided で別に返す
            res["tilt"] = {"dev": tilt[0], "sectors": tilt[1], "ok": fit.tilt_ok(tilt[0], tilt[2]),
                           "decided": fit.tilt_decided(*tilt), "verdict": fit.tilt_verdict(*tilt)}
        return res
    if path == "/api/driver/register":
        return register_driver()
    if path == "/api/driver/unregister":
        return unregister_driver()
    if path == "/api/reset":
        hand = body.get("hand")
        if not isinstance(hand, str) or hand not in HANDS:
            return {"error": "hand が不正です"}, 400
        # phase を付けると、その手順の記録だけを消す。付けなければその手の記録をすべて消す
        phase = body.get("phase")
        if phase is not None and (not isinstance(phase, str) or phase not in STEP_ORDER):
            return {"error": "phase が不正です"}, 400
        with LOCK:
            if phase is None:
                drop_hand_rows(CSV_PATH, hand)
            else:
                drop_phase_rows(CSV_PATH, hand, phase)
        return {"reset": True}
    return {"error": "not found"}, 404


STATE = State()


MAX_BODY = 65536  # POST の本文の上限。API が受け取るのは小さな JSON だけ


class Handler(BaseHTTPRequestHandler):
    server_version = "TriggerCrosstalkFix"
    # ソケットの読み書きの期限(秒)。Content-Length より短い本文しか送られてこないとき、ワーカーを止めたままにしない
    timeout = 10

    def log_message(self, *a):  # 毎回のアクセスログは出さない
        pass

    def _host_ok(self):
        # DNS rebinding 対策: 自分のアドレス宛てのリクエストだけ受ける
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

    def _send(self, code, payload, ctype="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _reply(self, result):
        code = 200
        if isinstance(result, tuple):
            result, code = result
        self._send(code, result)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        try:
            if u.path == "/":
                html = resource("ui/app.html").read_bytes()
                return self._send(200, html, "text/html; charset=utf-8")
            if u.path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if u.path.startswith("/api/"):
                return self._reply(api_get(u.path, parse_qs(u.query)))
            self._send(404, {"error": "not found"})
        except Exception as e:  # samples.csv が壊れている など。応答を返さないと画面が固まる
            self._send(500, {"error": f"内部エラー: {e}"})

    def do_POST(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{self.server.server_port}",
                                     f"http://localhost:{self.server.server_port}"):
            return self._send(403, {"error": "forbidden origin"})
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(415, {"error": "application/json で送ってください"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._send(400, {"error": "Content-Length が不正です"})
        # 負の値を min() で丸めると read(-1) になり、上限を無視して EOF まで読んでしまう
        if n < 0:
            return self._send(400, {"error": "Content-Length が不正です"})
        if n > MAX_BODY:
            self.close_connection = True  # 本文を読まずに返すので、この接続は使い回さない
            return self._send(413, {"error": f"本文が大きすぎます(上限 {MAX_BODY} バイト)"})
        try:
            raw = self.rfile.read(n)
        except OSError:  # 期限切れ(socket.timeout は OSError の仲間)など
            self.close_connection = True
            return self._send(408, {"error": "本文を読み切れませんでした"})
        if len(raw) < n:
            self.close_connection = True
            return self._send(400, {"error": "本文が Content-Length より短いです"})
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self._send(400, {"error": "JSON が不正です"})
        u = urlparse(self.path)
        try:
            self._reply(api_post(u.path, body))
        except Exception as e:  # 想定外でもサーバーは落とさない
            self._send(500, {"error": f"内部エラー: {e}"})


WINDOW_TITLE = "TriggerCrosstalkFix"


def open_window(url):
    """専用ウィンドウ(pywebview。Windows では Edge WebView2)で画面を開き、閉じられるまで待つ。
    pywebview や WebView2 が無くて開けなければ False を返す(呼び出し側がブラウザで開く)"""
    try:
        import webview
    except ImportError:
        return False
    try:
        # 画面の内容は最大 1120px 幅。960px 以下では1列に組み替わるので、最小幅はそれより狭くてよい
        webview.create_window(WINDOW_TITLE, url, width=1180, height=860, min_size=(640, 560))
        webview.start()
    except Exception as e:
        print(f"ウィンドウを開けませんでした ({type(e).__name__}: {e})。ブラウザで開きます")
        return False
    return True


def wait_in_browser_mode(url, has_console):
    """ブラウザで開いたあと、終了の指示を待つ"""
    webbrowser.open(url)
    if not has_console and os.name == "nt":
        # コンソールの無い exe では Ctrl+C も閉じるボタンも無いので、終了用のダイアログを出す
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, f"ブラウザで設定画面を開きました。\n{url}\n\nOK を押すと終了します。", WINDOW_TITLE, 0x40)
        return
    while True:  # Ctrl+C で抜ける
        time.sleep(1)


def make_server(port):
    try:
        return ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        # もう1つ起動している など。画面はこちらで開くので、空いているポートでよい
        print(f"ポート {port} が使えないので、空いているポートを使います")
        return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--mock", action="store_true", help="実機なしの動作確認モード")
    ap.add_argument("--browser", action="store_true", help="専用ウィンドウではなくブラウザで開く")
    ap.add_argument("--no-browser", action="store_true", help="画面を開かずにサーバーだけ動かす(テスト用)")
    ap.add_argument("--stick-axis", type=int, default=0)
    ap.add_argument("--trigger-axis", type=int, default=1)
    args = ap.parse_args()

    # コンソールの無い exe(PyInstaller --noconsole)では標準出力が無いので、設定フォルダのログに書く
    has_console = sys.stdout is not None
    if sys.stdout is None or sys.stderr is None:
        log = open(CFG / "ui.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log
        print(f"---- {time.strftime('%Y-%m-%d %H:%M:%S')} 起動")
    # 出力先の文字コードで表せない文字があっても落ちないようにする(文字コードは変えない)。
    # 標準出力をリダイレクトすると、日本語以外の Windows では cp1252 になり、日本語の print で
    # UnicodeEncodeError になってサーバーごと終了していた(-I で起動すると PYTHONIOENCODING も効かない)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    if resume_enabled(CFG):  # 前回、録画中に終了して補正が止まったままになっていた
        print("前回の録画中に止めた補正をオンに戻しました")
    STATE.reader = MockReader(lambda: STATE.recorder) if args.mock else VrReader(args.stick_axis, args.trigger_axis)
    srv = make_server(args.port)
    url = f"http://127.0.0.1:{srv.server_port}/"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"設定フォルダ: {CFG}")
    print(f"{url} で待ち受け中{' (mock)' if args.mock else ''}")
    try:
        if args.no_browser:
            while True:
                time.sleep(1)
        elif args.browser or not open_window(url):
            wait_in_browser_mode(url, has_console)
        # ウィンドウを閉じたら終了する
    except KeyboardInterrupt:
        pass
    finally:
        # どれかが失敗しても残りは必ず行う(特にサーバーの停止)
        try:
            if STATE.recorder:
                STATE.recorder.stop()
        finally:
            try:
                resume_enabled(CFG)  # 録画の途中で閉じられ、補正を止めたままのときに戻す
            except Exception as e:
                print(f"補正をオンに戻せませんでした(次の起動時に戻します): {e}")
            finally:
                srv.shutdown()


if __name__ == "__main__":
    main()
