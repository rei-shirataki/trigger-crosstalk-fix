#!/usr/bin/env python3
"""SteamVR のコントローラー入力(トリガー深さとスティック値)を記録する。

使い方:
  python measure.py --probe                      # 軸の割り当てを確認する
  python measure.py --hand left --phase pull     # 手順1: スティックを離してトリガーをゆっくり引く
  python measure.py --hand left --phase circle0  # 手順2: トリガーを離してスティックで円を描く
  python measure.py --hand left --phase circle1  # 手順3: トリガーを引いたまま円を描く
  python measure.py --hand left --phase hold --seconds 48  # 手順4(任意): 端に当てたままトリガーを引く
  python measure.py --hand left --check --seconds 60  # 確認: 補正前の値とドライバーの補正後の値を並べて記録する

SteamVR が起動していてコントローラーが接続されている必要があります。
記録は設定フォルダ(既定 %LOCALAPPDATA%/TriggerCrosstalkFix)の samples.csv に書かれます (hand,phase,time,trigger,x,y)。
同じ手・同じ手順の古い記録は置き換えます。--out で場所を変えられます。
ドライバーから補正前の値が届いていればそれを記録し、届いていなければ記録中だけ補正をオフにします
(SteamVR から読める値は、補正が効いていると補正後の値になるため)。
"""
import argparse
import csv
import math
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tcf_common import RawShm, atomic_writer, config_dir, pause_enabled, resume_enabled, save_phase_rows  # noqa: E402

PHASES = {
    "pull": "スティックを離したまま、トリガーを最後までゆっくり引いて戻す動きを繰り返す。引き切ったら強弱をつけて握り込む",
    "circle0": "トリガーを離したまま、スティックを端まで倒してゆっくり円を描く",
    "circle1": "トリガーを最後まで引いたまま、スティックを端まで倒してゆっくり円を描く",
    "hold": ("(任意)スティックを端まで倒してガードに当てたまま、トリガーを1回引き切って握り込み、離す。"
             "離したら少し止めてから、向きを変えて8方向くらい繰り返す(設定画面なら矢印で1方向ずつ案内する)"),
}


AXIS_COUNT = 5  # OpenVR の k_unControllerStateAxisCount


def open_vr():
    try:
        import openvr
    except ImportError:
        sys.exit("pyopenvr が必要です: pip install openvr")
    try:
        # Background にする。Other だと SteamVR が起動していないとき vrserver を自分で起動してしまう。
        # その vrserver は、あとから利用者が SteamVR を起動すると消える (#31)
        openvr.init(openvr.VRApplication_Background)
    except openvr.OpenVRError as e:
        sys.exit(f"SteamVR に接続できません。SteamVR を起動してから実行してください: {e}")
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
    save_phase_rows(args.out, args.hand, args.phase, rows)
    print(f"{args.out} に書きました")


def record_rows(vrs, idx, args, shm, use_raw):
    print(f"[{args.hand}/{args.phase}] {PHASES[args.phase]}")
    for n in (3, 2, 1):  # 補正を止めた場合、ドライバーが読み直す(約1秒)のもここで待つ
        print(f"{n}...", end=" ", flush=True)
        time.sleep(1)
    print("開始")
    rows = []
    t0 = time.monotonic()  # 時計合わせで戻ったり跳んだりしないように
    next_print = 0.0
    while True:
        now = time.monotonic() - t0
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


CHECK_HEADER = ["time", "trigger", "raw_x", "raw_y", "out_trigger", "out_x", "out_y"]


def check_output(openvr, vrs, args):
    """補正前の値(ドライバーの共有メモリ)と、補正後の値(SteamVR から読める値)を同時に記録する。
    ドライバーが記録と同じ計算をしているか、実機でどう補正しているかを、あとで同じテーブルの再生と比べて確かめるため"""
    idx = find_controller(openvr, vrs, args.hand)
    shm = RawShm()
    if shm.get(args.hand) is None:
        sys.exit("ドライバーから補正前の値が届いていません。--check は補正前の値を送る版のドライバーが要ります")
    print(f"[{args.hand}/check] 補正がおかしくなる動き(倒したまま引くなど)を、ゆっくり何度か繰り返してください"
          f"(ドライバーの共有メモリの版 {shm.version()})")
    for n in (3, 2, 1):
        print(f"{n}...", end=" ", flush=True)
        time.sleep(1)
    print("開始")
    rows, t0, next_print = [], time.monotonic(), 0.0
    while True:
        now = time.monotonic() - t0
        if now >= args.seconds:
            break
        raw, out = shm.get(args.hand), read(vrs, idx, args.stick_axis, args.trigger_axis)
        if raw is not None and out is not None:
            rx, ry, trig = raw
            rows.append([f"{now:.4f}", f"{trig:.5f}", f"{rx:.5f}", f"{ry:.5f}"] + [f"{v:.5f}" for v in out])
            if now >= next_print:
                print(f"\r{now:5.1f}s trig {trig:4.2f}  補正前 x={rx:+.3f} y={ry:+.3f}  補正後 x={out[1]:+.3f} y={out[2]:+.3f}   ",
                      end="", flush=True)
                next_print = now + 0.1
        time.sleep(1 / 120)
    print(f"\n{len(rows)} サンプル")
    if len(rows) < 100:
        sys.exit("サンプルが少なすぎます。コントローラーの入力が取れていません (--probe で確認)")
    with atomic_writer(args.out, newline="") as f:
        w = csv.writer(f)
        w.writerow(CHECK_HEADER)
        w.writerows(rows)
    print(f"{args.out} に書きました")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--probe", action="store_true", help="軸の割り当てを確認する")
    ap.add_argument("--hand", choices=["left", "right"])
    ap.add_argument("--phase", choices=list(PHASES))
    ap.add_argument("--check", action="store_true",
                    help="補正前の値とドライバーの補正後の値を並べて記録する(既定の書き先: 設定フォルダの check.csv)")
    ap.add_argument("--seconds", type=float, default=20.0)
    # 既定は設定画面と同じ場所。カレントフォルダに書くと、設定画面や fit.py の既定と別のファイルになる
    ap.add_argument("--out", default=None, help="記録の書き先(既定: 設定フォルダの samples.csv)")
    ap.add_argument("--stick-axis", type=int, default=0, help="スティックの軸番号 (既定 0)")
    ap.add_argument("--trigger-axis", type=int, default=1, help="トリガーの軸番号 (既定 1)")
    args = ap.parse_args()
    # SteamVR に繋いだり補正を戻したりする前に確かめる。--seconds nan だと記録が終わらない
    if not (math.isfinite(args.seconds) and 1.0 <= args.seconds <= 600.0):
        ap.error("--seconds は 1〜600")
    for name in ("stick_axis", "trigger_axis"):
        if not 0 <= getattr(args, name) < AXIS_COUNT:
            ap.error(f"--{name.replace('_', '-')} は 0〜{AXIS_COUNT - 1}")
    if args.check and (args.probe or args.phase):
        ap.error("--check は --probe / --phase と一緒に使えません")
    if args.check and not args.hand:
        ap.error("--check には --hand が必要です")
    if not args.probe and not args.check and (not args.hand or not args.phase):
        ap.error("--hand と --phase が必要です")
    if args.out is None:
        # --check の記録は形が違うので、samples.csv には書かない
        args.out = str(config_dir() / ("check.csv" if args.check else "samples.csv"))
    # 書き先のフォルダも記録の前に用意して確かめる。記録してから保存で落ちると、録った分がすべて無駄になる
    out = Path(args.out)
    if out.is_dir():
        ap.error(f"--out はファイルを指定してください(フォルダです): {out}")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=out.parent):
            pass
    except OSError as e:
        ap.error(f"--out のフォルダに書けません: {out.parent} ({e})")

    if resume_enabled(config_dir()):  # 前回、録画中に終了して補正が止まったままになっていた
        print("前回の録画中に止めた補正をオンに戻しました")
    openvr, vrs = open_vr()
    try:
        if args.probe:
            probe(openvr, vrs)
        elif args.check:
            check_output(openvr, vrs, args)
        else:
            record(openvr, vrs, args)
    finally:
        openvr.shutdown()


if __name__ == "__main__":
    main()
