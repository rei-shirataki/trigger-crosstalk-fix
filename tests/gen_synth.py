#!/usr/bin/env python3
"""動作確認用の合成データ。トリガーに比例してスティックがずれるコントローラーを模擬する。
左手: ずれは倒した位置でも変わる(右に倒すほど大きく、左に倒すほど小さい)。手順4 hold の記録も作る。
右手: コントローラー側に中心のデッドゾーン(半径 DZ_R、拡大し直さない)があり、送る値は半径1で頭打ちする。
      ずれは位置によらない。中心で引くと、ずれが DZ_R を超えるまで値は 0 のまま。手順4は端に当てて8方向"""
import csv
import math
import random
import sys

random.seed(1)
OFF = lambda t: (0.10 * t * t, -0.06 * t)  # 真のずれ量
BASE = (0.004, -0.003)                      # 静止時の中心
SQUEEZE_DIR = (0.6, 0.8)                    # 張り付いたあと握り込むと、この向きに最大 SQUEEZE_MAX ずれる
SQUEEZE_MAX = 0.05
POS_K = 1.0                                 # 位置依存: ずれは OFF(t)·(1 + POS_K·x)。test_compensate.cpp と同じ値
HOLD_R = 0.5                                # 手順4で倒しておく半径
# 右手(test_compensate.cpp と test_fit.py と同じ値)
OFF_R = lambda t: (-0.12 * t, -0.08 * t * t)  # 真のずれ量。|ずれ| が 0.1 を超えるのは t≈0.75 から
DZ_R = 0.1
SQUEEZE_DIR_R = (-0.8, -0.6)
SQUEEZE_MAX_R = 0.08


def drift(tr, x):
    dx, dy = OFF(tr)
    k = 1 + POS_K * x
    return dx * k, dy * k

out = sys.argv[1] if len(sys.argv) > 1 else "synth.csv"
rows = []
t = 0.0
# pull: トリガーを3往復
for k in range(3):
    for i in range(240):
        tr = 0.5 - 0.5 * math.cos(math.pi * i / 239) if k % 2 == 0 else 0.5 + 0.5 * math.cos(math.pi * i / 239)
        tr = min(max(tr, 0.0), 1.0)
        dx, dy = OFF(tr)
        rows.append(("left", "pull", t, tr, BASE[0] + dx + random.gauss(0, 0.003), BASE[1] + dy + random.gauss(0, 0.003)))
        t += 1 / 90
    if k % 2 == 0:  # 引き切ったところで、強弱をつけて握り込む
        for i in range(90):
            s = SQUEEZE_MAX * math.sin(math.pi * i / 89)
            dx, dy = OFF(1.0)
            rows.append(("left", "pull", t, 1.0, BASE[0] + dx + s * SQUEEZE_DIR[0] + random.gauss(0, 0.002),
                         BASE[1] + dy + s * SQUEEZE_DIR[1] + random.gauss(0, 0.002)))
            t += 1 / 90
# circle0 / circle1
for phase, tr in (("circle0", 0.0), ("circle1", 1.0)):
    for i in range(720):
        a = 2 * math.pi * i / 360
        dx, dy = drift(tr, 0.95 * math.cos(a))
        rows.append(("left", phase, t, tr, BASE[0] + 0.95 * math.cos(a) + dx, BASE[1] + 0.95 * math.sin(a) + dy))
        t += 1 / 90
# hold: 8方向に半径 HOLD_R だけ倒して止め、トリガーを1往復させる
for k in range(8):
    a = 2 * math.pi * k / 8
    px, py = HOLD_R * math.cos(a), HOLD_R * math.sin(a)
    for i in range(45 + 220 + 45):
        u = (i - 45) / 219
        tr = 0.0 if i < 45 or i >= 265 else 0.5 - 0.5 * math.cos(2 * math.pi * u)
        dx, dy = drift(tr, px)
        rows.append(("left", "hold", t, tr, BASE[0] + px + dx + random.gauss(0, 0.002),
                     BASE[1] + py + dy + random.gauss(0, 0.002)))
        t += 1 / 90



def dz_clip(x, y):
    """コントローラーが送る値: 半径 DZ_R 未満は 0、半径1で頭打ち"""
    r = math.hypot(x, y)
    if r < DZ_R:
        return 0.0, 0.0
    if r > 1:
        return x / r, y / r
    return x, y


def right(phase, tr, vx, vy, s=0.0, noise=0.002):
    dx, dy = OFF_R(tr)
    x, y = dz_clip(vx + dx + s * SQUEEZE_DIR_R[0] + random.gauss(0, noise),
                   vy + dy + s * SQUEEZE_DIR_R[1] + random.gauss(0, noise))
    return ("right", phase, t, tr, x, y)


# 右手 pull: 3往復。引き切ったら握り込む
for k in range(3):
    for i in range(240):
        tr = 0.5 - 0.5 * math.cos(math.pi * i / 239) if k % 2 == 0 else 0.5 + 0.5 * math.cos(math.pi * i / 239)
        rows.append(right("pull", min(max(tr, 0.0), 1.0), 0.0, 0.0))
        t += 1 / 90
    if k % 2 == 0:
        for i in range(90):
            rows.append(right("pull", 1.0, 0.0, 0.0, SQUEEZE_MAX_R * math.sin(math.pi * i / 89)))
            t += 1 / 90
# 右手 circle0 / circle1: 端に押し当てて円
for phase, tr in (("circle0", 0.0), ("circle1", 1.0)):
    for i in range(720):
        a = 2 * math.pi * i / 360
        rows.append(right(phase, tr, 1.05 * math.cos(a), 1.05 * math.sin(a), noise=0.0))
        t += 1 / 90
# 右手 hold: 8方向の端に当てて、トリガーを1往復(設定画面の案内と同じ)
for k in range(8):
    a = 2 * math.pi * k / 8
    for i in range(45 + 220 + 45):
        u = (i - 45) / 219
        tr = 0.0 if i < 45 or i >= 265 else 0.5 - 0.5 * math.cos(2 * math.pi * u)
        rows.append(right("hold", tr, 1.0 * math.cos(a), 1.0 * math.sin(a)))
        t += 1 / 90

with open(out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["hand", "phase", "time", "trigger", "x", "y"])
    for r in rows:
        w.writerow([r[0], r[1], f"{r[2]:.4f}", f"{r[3]:.5f}", f"{r[4]:.5f}", f"{r[5]:.5f}"])
print(f"{len(rows)} rows -> {out}")
