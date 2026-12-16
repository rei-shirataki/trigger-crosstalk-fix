#!/usr/bin/env python3
"""動作確認用の合成データ。トリガーに比例してスティックがずれるコントローラーを模擬する。
ずれは倒した位置でも変わる(右に倒すほど大きく、左に倒すほど小さい)。手順4 hold の記録も作る。"""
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

with open(out, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["hand", "phase", "time", "trigger", "x", "y"])
    for r in rows:
        w.writerow([r[0], r[1], f"{r[2]:.4f}", f"{r[3]:.5f}", f"{r[4]:.5f}", f"{r[5]:.5f}"])
print(f"{len(rows)} rows -> {out}")
