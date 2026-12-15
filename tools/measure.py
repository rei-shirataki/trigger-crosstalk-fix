#!/usr/bin/env python3
"""SteamVR のコントローラー入力(トリガー深さとスティック値)を記録する。

使い方:
  python measure.py --probe                      # 軸の割り当てを確認する
  python measure.py --hand left --phase pull     # 手順1: スティックを離してトリガーをゆっくり引く
  python measure.py --hand left --phase circle0  # 手順2: トリガーを離してスティックで円を描く
  python measure.py --hand left --phase circle1  # 手順3: トリガーを引いたまま円を描く

SteamVR が起動していてコントローラーが接続されている必要があります。
記録は samples.csv に書かれます (hand,phase,time,trigger,x,y)。同じ手・同じ手順の古い記録は置き換えます。
ドライバーから補正前の値が届いていればそれを記録し、届いていなければ記録中だけ補正をオフにします
(SteamVR から読める値は、補正が効いていると補正後の値になるため)。
"""
import argparse
import csv
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tdc_common import RawShm, config_dir, pause_enabled, resume_enabled  # noqa: E402

PHASES = {
    "pull": "スティックを離したまま、トリガーを最後までゆっくり引いて戻す動きを繰り返す。引き切ったら強弱をつけて握り込む",
    "circle0": "トリガーを離したまま、スティックを端まで倒してゆっくり円を描く",
    "circle1": "トリガーを最後まで引いたまま、スティックを端まで倒してゆっくり円を描く",
}


def open_vr():
    try:
        import openvr
    except ImportError:
        sys.exit("pyopenvr が必要です: pip install openvr")
    try:
        # VRApplication_Other は SteamVR を勝手に起動せず、入力状態だけ読める
        openvr.init(openvr.VRApplication_Other)
    except openvr.OpenVRError as e:
        sys.exit(f"SteamVR に接続できません: {e}")
    return openvr, openvr.VRSystem()


def find_controller(openvr, vrs, hand):
    role = (openvr.TrackedControllerRole_LeftHand if hand == "left"
            else openvr.TrackedControllerRole_RightHand)
    idx = vrs.getTrackedDeviceIndexForControllerRole(role)
    if idx == openvr.k_unTrackedDeviceIndexInvalid or not vrs.isTrackedDeviceConnected(idx):
        sys.exit(f"{hand} のコントローラーが見つかりません")
    return idx


def read(vrs, idx, stick_axis, trigger_axis):
    ok, st = vrs.getControllerState(idx)
    if not ok:
        return None
    s = st.rAxis[stick_axis]
    return st.rAxis[trigger_axis].x, s.x, s.y


def probe(openvr, vrs):
    print("各コントローラーの軸を表示します。スティックとトリガーを動かして、どの軸が動くか見てください。Ctrl+Cで終了")
    idxs = [i for i in range(openvr.k_unMaxTrackedDeviceCount)
            if vrs.getTrackedDeviceClass(i) == openvr.TrackedDeviceClass_Controller
            and vrs.isTrackedDeviceConnected(i)]
    if not idxs:
        sys.exit("コントローラーが接続されていません")
    try:
        while True:
            for i in idxs:
                ok, st = vrs.getControllerState(i)
                if not ok:
                    continue
                axes = "  ".join(f"[{a}] x={st.rAxis[a].x:+.3f} y={st.rAxis[a].y:+.3f}" for a in range(3))
                print(f"dev{i}: {axes}")
            print("-" * 60)
            time.sleep(0.3)
    except KeyboardInterrupt:
        pass


def bar(v, lo=0.0, hi=1.0, width=24):
    n = int(round((v - lo) / (hi - lo) * width))
    n = max(0, min(width, n))
    return "#" * n + "." * (width - n)


def read_raw_or_vr(vrs, idx, args, shm, use_raw):
    """(trigger, x, y) か None。use_raw のときはドライバーの生の値だけを使う(途切れたサンプルは捨てる)"""
    if use_raw:
        r = shm.get(args.hand)
        return (r[2], r[0], r[1]) if r else None
    return read(vrs, idx, args.stick_axis, args.trigger_axis)


def save_rows(path, hand, phase, rows):
    """同じ手・同じ手順の古い記録を置き換えて書く(ui_server.py と同じ扱い)"""
    keep = []
    if os.path.exists(path):
        with open(path, newline="") as f:
            keep = [r for r in csv.reader(f) if r][1:]
    keep = [r for r in keep if len(r) >= 2 and not (r[0] == hand and r[1] == phase)]
    tmp = path + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["hand", "phase", "time", "trigger", "x", "y"])
        w.writerows(keep)
        w.writerows(rows)
    os.replace(tmp, path)


def record(openvr, vrs, args):
    idx = find_controller(openvr, vrs, args.hand)
    cfg = config_dir()
    shm = RawShm()
    use_raw = shm.get(args.hand) is not None
    paused = False
    try:
        if not use_raw:
            # 古いドライバーなど。補正後の値を記録しないよう、記録中だけ補正を止める
            paused = pause_enabled(cfg)
            if paused:
                print("ドライバーから補正前の値が届いていないため、記録中だけ補正をオフにします")
        rows = record_rows(vrs, idx, args, shm, use_raw)
    finally:
        if paused:
            resume_enabled(cfg)
    print(f"\n{len(rows)} サンプル")
    if len(rows) < 100:
        sys.exit("サンプルが少なすぎます。コントローラーの入力が取れていません (--probe で確認)")
    save_rows(args.out, args.hand, args.phase, rows)
    print(f"{args.out} に書きました")


def record_rows(vrs, idx, args, shm, use_raw):
    print(f"[{args.hand}/{args.phase}] {PHASES[args.phase]}")
    for n in (3, 2, 1):  # 補正を止めた場合、ドライバーが読み直す(約1秒)のもここで待つ
        print(f"{n}...", end=" ", flush=True)
        time.sleep(1)
    print("開始")
    rows = []
    t0 = time.time()
    next_print = 0.0
    while True:
        now = time.time() - t0
        if now >= args.seconds:
            break
        r = read_raw_or_vr(vrs, idx, args, shm, use_raw)
        if r is not None:
            trig, x, y = r
            rows.append((args.hand, args.phase, f"{now:.4f}", f"{trig:.5f}", f"{x:.5f}", f"{y:.5f}"))
            if now >= next_print:
                print(f"\r{now:5.1f}s trig[{bar(trig)}] {trig:4.2f}  stick x={x:+.3f} y={y:+.3f}   ",
                      end="", flush=True)
                next_print = now + 0.1
        time.sleep(1 / 120)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--probe", action="store_true", help="軸の割り当てを確認する")
    ap.add_argument("--hand", choices=["left", "right"])
    ap.add_argument("--phase", choices=list(PHASES))
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--out", default="samples.csv")
    ap.add_argument("--stick-axis", type=int, default=0, help="スティックの軸番号 (既定 0)")
    ap.add_argument("--trigger-axis", type=int, default=1, help="トリガーの軸番号 (既定 1)")
    args = ap.parse_args()

    if resume_enabled(config_dir()):  # 前回、録画中に終了して補正が止まったままになっていた
        print("前回の録画中に止めた補正をオンに戻しました")
    openvr, vrs = open_vr()
    try:
        if args.probe:
            probe(openvr, vrs)
        else:
            if not args.hand or not args.phase:
                ap.error("--hand と --phase が必要です")
            record(openvr, vrs, args)
    finally:
        openvr.shutdown()


if __name__ == "__main__":
    main()
