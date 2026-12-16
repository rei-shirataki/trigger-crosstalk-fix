#!/usr/bin/env python3
"""tools/fit.py の位置依存の確認(tilt_check)のテスト。

端で半径1に頭打ちするだけでは「位置依存あり」と言わず、本物の位置依存は見つけることを確かめる。"""
import math
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import fit  # noqa: E402

fails = 0


def check(cond, msg):
    global fails
    print(("ok: " if cond else "NG: ") + msg)
    if not cond:
        fails += 1


BINS = 33
TRIG = 0.95  # 張り付き(握り込み)の扱いを混ぜないよう、全開の手前で円を描いたことにする
DRIFT = np.array([0.23, -0.33])  # 実機の右手と同じくらいの大きさ(約0.4)
centers = np.linspace(0, 1, BINS)
ox, oy = DRIFT[0] * centers, DRIFT[1] * centers
D = DRIFT * TRIG  # 円を描いたトリガー深さでのずれ(テーブルがこの深さで引く量と同じ)


def clip(x, y):
    """SteamVR に届く値と同じく、半径1で頭打ちさせる"""
    r = np.hypot(x, y)
    k = np.where(r > 1, 1 / np.maximum(r, 1e-9), 1.0)
    return x * k, y * k


def circle(trig, radius, drift_fn, laps=2, n=1440):
    """半径 radius の円を描いたときの記録。drift_fn(x, y) はその位置でのずれ"""
    a = np.linspace(0, 2 * math.pi * laps, n, endpoint=False)
    x, y = radius * np.cos(a), radius * np.sin(a)
    dx, dy = drift_fn(x, y)
    x, y = clip(x + dx, y + dy)
    return np.stack([np.full(n, trig), x, y], axis=1)


def none(x, y):
    return 0 * x, 0 * y


def additive(x, y):
    return D[0] + 0 * x, D[1] + 0 * y


def fmt(res):
    return "記録不足(None)" if res is None else f"差 {res[0]:.4f} ({res[1]} 方向、うち両側 {res[3]})"


def run(radius, drift_fn):
    c0 = circle(0.0, radius, none)
    c1 = circle(TRIG, radius, drift_fn)
    return fit.tilt_check(c0, c1, (0.0, 0.0), ox, oy)


# 1. 足し算だけのずれ。端で頭打ちしても「位置依存あり」とは言わない(修正前は差がずれの大きさ ≈0.4 になっていた)
for radius in (1.0, 1.2, 1.5):
    res = run(radius, additive)
    check(res is not None and fit.tilt_ok(res[0], res[2]) and "位置依存あり" not in fit.tilt_verdict(*res),
          f"足し算のずれ+頭打ち(物理的な端 {radius}) で位置依存ありと言わない: {fmt(res)}")
    # circle0 が全周で頭打ちしているので、片側の比べ方しかできない。「小さい」とも言わない
    check(not fit.tilt_decided(*res) and "判定できません" in fit.tilt_verdict(*res),
          f"同じ記録で、片側しか比べられないので判定できないと言う(物理的な端 {radius})")

# 2. ほとんど頭打ちしない円なら、足し算のずれは両側とも比べられて差はほぼ 0
res = run(0.7, additive)
check(res is not None and res[3] >= fit.TILT_MIN_BOTH and res[0] < 0.01 and fit.tilt_decided(*res)
      and "小さい" in fit.tilt_verdict(*res), f"頭打ちしない円の足し算のずれは「小さい」: {fmt(res)}")


# 3. 本物の位置依存(倒した向きによってずれの大きさが変わる)は、ほとんど頭打ちしない円なら見つかる
def scaled(x, y):
    k = 1 + 0.6 * x  # 右に倒すとずれが大きく、左に倒すと小さい
    return D[0] * k, D[1] * k


res = run(0.7, scaled)
check(res is not None and not fit.tilt_ok(res[0], res[2]),
      f"頭打ちしない円の位置依存は見つかる: {fmt(res)}")


# 4. 端でも、補正後に内側へ落ちる向きの位置依存は見つかる(circle0 が頭打ちしていても下限として比べる)
def inward_left(x, y):
    # 左に倒したときだけ、さらに右(内側)へ押し戻される
    return D[0] + 0.25 * np.maximum(0, -x), D[1] + 0 * y


res = run(1.0, inward_left)
check(res is not None and not fit.tilt_ok(res[0], res[2]) and "位置依存あり" in fit.tilt_verdict(*res),
      f"端で内側に落ちる位置依存は、片側の比べ方でも見つかる: {fmt(res)}")

# 5. どの向きも頭打ちしていれば、比べられる方向は 0 で、判定できないと表示する
c0 = circle(0.0, 1.5, none)
c1 = circle(TRIG, 1.5, lambda x, y: (0.05 + 0 * x, 0 * y))
res = fit.tilt_check(c0, c1, (0.0, 0.0), 0.05 * centers, 0 * centers)
check(res is not None and res[1] == 0 and "判定できません" in fit.tilt_verdict(*res),
      f"全部頭打ちなら判定できないと言う: {fmt(res) if res is None else fit.tilt_verdict(*res)}")

# 6. 円の記録が少なすぎれば None
check(fit.tilt_check(circle(0.0, 1.0, none)[:20], circle(TRIG, 1.0, additive), (0, 0), ox, oy) is None,
      "記録が足りなければ None")

print("ALL PASSED" if not fails else f"FAILED ({fails})")
sys.exit(1 if fails else 0)
