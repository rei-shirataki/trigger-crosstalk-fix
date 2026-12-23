#!/usr/bin/env python3
"""tools/fit.py の位置依存まわりのテスト。

- 位置依存の確認(tilt_check): 端で半径1に頭打ちするだけでは「位置依存あり」と言わず、本物の位置依存は見つけるか
- 手順4 hold から作る追加のずれ(ring): 往復の切り出し、作らない条件、位置依存が無いときに書かないか
- デッドゾーンと頭打ちを入れた補正(dz / drift_* 行): デッドゾーンの検出、隠れたずれの復元、向きごとの倍率を交差検証で
  書くかどうか、古いドライバー向けに外すか、C++ の補正(test_compensate --replay)と一致するか"""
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



# ---------- 手順4 hold と ring ----------
def hold_rec(angles_deg, drift_fn, radius=0.5, move=None):
    """各向きに radius だけ倒して止め、トリガーを1往復させた記録。move: その番号の往復の後で位置を少し動かす"""
    rows = []
    for k, deg in enumerate(angles_deg):
        a = math.radians(deg)
        px, py = radius * math.cos(a), radius * math.sin(a)
        for i in range(30 + 200 + 30):
            if move == k and i >= 130:
                px2, py2 = px + 0.06, py  # 引いている途中でトリガーにつられて親指が動き、そのまま戻らなかった
            else:
                px2, py2 = px, py
            u = (i - 30) / 199
            tr = 0.0 if i < 30 or i >= 230 else 0.5 - 0.5 * math.cos(2 * math.pi * u)
            dx, dy = drift_fn(tr, px2, py2)
            rows.append((tr, px2 + dx, py2 + dy))
    return np.array(rows)


def lin_drift(tr, x, y):
    """テーブル(ox,oy)と同じ形のずれ DRIFT·t に、右に倒すほど大きくなる位置依存を掛けたもの"""
    return DRIFT[0] * tr * (1 + 0.6 * x), DRIFT[1] * tr * (1 + 0.6 * x)


def flat_drift(tr, x, y):
    return DRIFT[0] * tr, DRIFT[1] * tr


EIGHT = [0, 45, 90, 135, 180, 225, 270, 315]
segs, dropped = fit.segment_hold(hold_rec(EIGHT, lin_drift))
check(len(segs) == 8 and dropped == 0, f"8 往復をすべて切り出せる ({len(segs)} 使えた / {dropped} 捨てた)")
segs, dropped = fit.segment_hold(hold_rec(EIGHT, lin_drift, move=3))
check(len(segs) == 7 and dropped == 1, "往復の前後で位置が動いた往復は捨てる")
segs, dropped = fit.segment_hold(hold_rec(EIGHT, lin_drift, radius=0.1))
check(len(segs) == 0 and dropped == 8, "ほとんど倒していない往復は捨てる")

ring, note = fit.fit_ring(fit.segment_hold(hold_rec(EIGHT, lin_drift))[0], ox, oy)
before, after = fit.ring_residual(fit.segment_hold(hold_rec(EIGHT, lin_drift))[0], ox, oy, ring)
check(ring is not None and after < 0.01 and after < before * 0.2,
      f"位置依存を推定して消せる: 倒した位置での残り {before:.4f} → {after:.4f} ({note})")
# 0.8 まで倒すと、ずれの向き(約 -55°)では生の値が 1 を超えて頭打ちする。頭打ちした分を使うと、
# 位置依存が無いのに「その向きはずれが小さい」と見えてしまう
segs, dropped = fit.segment_hold(hold_rec(EIGHT, flat_drift, radius=0.8))
ring, note = fit.fit_ring(segs, ox, oy)
check(ring is not None and ring["max"] < fit.RING_MIN,
      f"倒した向きで頭打ちしても、位置依存が無ければ見つけない (最大 {ring and ring['max']:.4f}、{note}、捨てた往復 {dropped})")


def clip_rec(rec):
    """SteamVR / コントローラーと同じく、半径1で頭打ちさせる"""
    rec = rec.copy()
    r = np.hypot(rec[:, 1], rec[:, 2])
    k = np.where(r > 1, 1 / np.maximum(r, 1e-9), 1.0)
    rec[:, 1] *= k
    rec[:, 2] *= k
    return rec


# 端まで倒した往復(動画の記録と同じやり方)。以前は倒し具合 0.9 超えで全部捨て、「使える往復がありません」になっていた
rim = clip_rec(hold_rec(EIGHT, lin_drift, radius=1.0))
segs, dropped = fit.segment_hold(rim)
check(len(segs) == 8 and dropped == 0 and all(sg["rim"] for sg in segs),
      f"端まで倒した往復も使う ({len(segs)} 使えた / {dropped} 捨てた)")
ring, note = fit.fit_ring(segs, ox, oy)
before, after = fit.ring_residual(segs, ox, oy, ring)
check(ring is not None and after < before * 0.3,
      f"端の往復から、端の位置で引く量(頭打ちした値)を作れる: 端での残り {before:.4f} → {after:.4f} ({note})")


def slid_rec(step):
    """左端に押し当てて1往復し、トリガーを戻す途中で親指が縁に沿って step だけ滑った"""
    rows = []
    for i in range(30 + 200 + 30):
        u = (i - 30) / 199
        tr = 0.0 if i < 30 or i >= 230 else 0.5 - 0.5 * math.cos(2 * math.pi * u)
        a = math.pi + (step if i >= 215 else 0.0)
        px, py = math.cos(a), math.sin(a)
        rows.append((tr, px, py - 0.2 * tr))
    return clip_rec(np.array(rows))


segs, dropped = fit.segment_hold(slid_rec(0.04))
check(len(segs) == 1, "端では縁に沿って少し滑っても(0.04)使う")
segs, dropped = fit.segment_hold(slid_rec(0.08))
check(len(segs) == 0 and dropped == 1, "端でも大きく動いた往復(0.08)は捨てる")

ring, note = fit.fit_ring(fit.segment_hold(hold_rec([0, 90], lin_drift))[0], ox, oy)
check(ring is None and "2 つ" in note, f"向きが3つ未満なら作らない: {note}")
ring, note = fit.fit_ring(fit.segment_hold(hold_rec([0, 30, 60, 90], lin_drift))[0], ox, oy)
check(ring is None and "寄って" in note, f"向きが片側に寄っていれば作らない: {note}")
ring, note = fit.fit_ring(fit.segment_hold(hold_rec([0, 5, 120, 240, 355], lin_drift))[0], ox, oy)
check(ring is not None and ring["dirs_measured"] == 3, f"近い向きの往復(0° をまたぐものも)はまとめる: {note}")


# 写真からの仮定: 位置で変わるのは、中心のずれの曲線の大きさと向きだけ。
# x と y で曲線の形が違っても(x は t², y は t)、向きごとに伸ばして回したものなら消せる
def curved_center(tr):
    return 0.10 * tr * tr, -0.06 * tr


def rot_drift(tr, x, y):
    cx, cy = curved_center(tr)
    z = (1 + 0.5 * x) * complex(math.cos(0.7 * y), math.sin(0.7 * y))
    w = z * complex(cx, cy)
    return w.real, w.imag


cox, coy = (np.array(v) for v in zip(*[curved_center(c) for c in centers]))
for rad, clipped in ((0.5, False), (1.0, True)):
    rec = hold_rec(EIGHT, rot_drift, radius=rad)
    segs, _ = fit.segment_hold(clip_rec(rec) if clipped else rec)
    ring, note = fit.fit_ring(segs, cox, coy)
    before, after = fit.ring_residual(segs, cox, coy, ring)
    lim = 0.01 if not clipped else before * 0.35
    check(ring is not None and after < lim,
          f"中心の曲線を向きごとに伸ばして回したずれを消せる(倒し具合 {rad}): {before:.4f} → {after:.4f} ({note})")

# 雑な記録: 引いている間に親指が細かく揺れても、向きごとの2つの数は中央値で決まるので崩れにくい
rng = np.random.default_rng(3)
rec = hold_rec(EIGHT, rot_drift)
pulling = rec[:, 0] > fit.HOLD_REST
rec[pulling, 1:] += rng.normal(0, 0.01, (pulling.sum(), 2))
spikes = np.flatnonzero(pulling)[::40]
rec[spikes, 1] += 0.15  # ときどき大きく跳ぶ
segs, _ = fit.segment_hold(rec)
ring, note = fit.fit_ring(segs, cox, coy)
_, after = fit.ring_residual(fit.segment_hold(hold_rec(EIGHT, rot_drift))[0], cox, coy, ring)
check(ring is not None and after < 0.012, f"揺れや跳びのある往復からでも、きれいな往復と同じくらい消せる: 残り {after:.4f}")

# 中心ではずれないのに、倒すとずれる(中心の曲線から形が決まらない)とき、往復から形を作る
def edge_only(tr, x, y):
    return 0.15 * x * tr * tr, 0.0


z33 = np.zeros(33)
segs, _ = fit.segment_hold(hold_rec(EIGHT, edge_only, radius=0.6))
ring, note = fit.fit_ring(segs, z33, z33)
before, after = fit.ring_residual(segs, z33, z33, ring)
check(ring is not None and after < before * 0.2,
      f"中心でずれなくても、往復からずれの形を作って消せる: {before:.4f} → {after:.4f}")


# ---------- 手順4の案内 (HoldGuide) ----------
def guided(dirs, pull=1.0, wiggle=None, r=1.0):
    """案内の向きに端まで倒し(離したまま 20 サンプル)、1往復(200)して離す(20)。wiggle: その番号の往復の途中で動く"""
    g = fit.HoldGuide()
    for k, deg in enumerate(dirs):
        a = math.radians(deg)
        for i in range(240):
            tr = 0.0 if i < 20 or i >= 220 else pull * (0.5 - 0.5 * math.cos(2 * math.pi * (i - 20) / 199))
            da = 0.3 if wiggle == k and i >= 120 else 0.0
            dx, dy = flat_drift(tr, 0, 0)
            x, y = r * math.cos(a + da) + dx, r * math.sin(a + da) + dy
            c = min(1.0, 1.0 / math.hypot(x, y))  # 実機と同じく半径1で頭打ち
            g.feed(tr, x * c, y * c)
    return g


g = guided(fit.GUIDE_DIRS)
check(g.finished and g.done == list(fit.GUIDE_DIRS) and g.message().startswith("8方向"),
      f"案内どおり8方向を1往復ずつすると終わる ({g.done})")
segs, dropped = fit.segment_hold(np.array(g.rows))
ring, note = fit.fit_ring(segs, ox, oy)
check(len(segs) == 8 and ring is not None, f"案内の記録はそのまま解析に使える ({note})")
g = fit.HoldGuide()
check(g.target == 90 and fit.GUIDE_ARROWS[0] == "↑" and "↑" in g.message(), "最初は上を案内する")
g = guided([0])  # 上を案内しているのに右に倒した
check(g.index == 0 and g.stage == "aim", "違う向きに倒しても進まない")
g = guided([90], pull=0.6)
check(g.index == 0 and "引けていません" in g.message(), f"引き切らなければ進まず、理由を出す: {g.message()}")
g = guided([90], wiggle=0)
check(g.index == 0 and "動いた" in g.message(), f"引いている間に動けば進まず、理由を出す: {g.message()}")
g = guided([90, 45], r=0.6)
check(g.index == 0, "端まで倒していなければ進まない")
g = guided([90, 90, 45])  # 上を2回、そのあと右上
check(g.done == [90, 45], "同じ向きをもう一度やっても、次の向きの案内のまま待つ")


def table_data(hold_fn):
    """pull と hold だけの記録で process_hand を通す"""
    pull = [(tr, *flat_drift(tr, 0, 0)) for tr in np.concatenate([np.zeros(60), np.linspace(0, 1, 400)])]
    return {("left", "pull"): np.array(pull), ("left", "hold"): hold_rec(EIGHT, hold_fn)}


_, _, d, _ = fit.process_hand(table_data(flat_drift), "left")
check(d["hold"]["ring"] is not None and d["ring"] is None and "ring" not in " ".join(fit.fmt_block("left", ox, oy, None, d["ring"])),
      f"位置依存が無ければ ring 行を書かない(最大 {d['hold']['ring']['max']:.4f} < {fit.RING_MIN})")
_, _, d, _ = fit.process_hand(table_data(lin_drift), "left")
check(d["ring"] is not None and any(l.startswith("ring ") for l in fit.fmt_block("left", ox, oy, None, d["ring"])),
      "位置依存があれば ring 行を書く")
_, _, d, _ = fit.process_hand(table_data(lin_drift), "left", allow_ring=False)
check(d["ring"] is None and d["hold"]["skipped"], "ドライバーが ring を読めないなら、位置依存があっても書かない")


# 両手に ring がある状態で古いドライバーに戻し、片手だけ保存し直す (#23)
import shutil  # noqa: E402
import tempfile  # noqa: E402

import tcf_common  # noqa: E402

tmpd = Path(tempfile.mkdtemp(prefix="tcf_fit_"))
try:
    csv_path, tbl_path = tmpd / "samples.csv", tmpd / "table.txt"
    data = table_data(lin_drift)
    for hand in ("left", "right"):
        for (_, phase), a in data.items():
            tcf_common.save_phase_rows(csv_path, hand, phase,
                                       [(hand, phase, f"{i / 90:.4f}", f"{t:.5f}", f"{x:.5f}", f"{y:.5f}")
                                        for i, (t, x, y) in enumerate(a)])
    for hand in ("left", "right"):
        fit.apply_hand(str(csv_path), str(tbl_path), hand)
    blocks = fit.read_existing(str(tbl_path))
    check(all(any(l.startswith("ring ") for l in blocks[h]) for h in ("left", "right")), "ring 対応版で両手に ring を書いた")
    _, _, d, _ = fit.apply_hand(str(csv_path), str(tbl_path), "left", allow_ring=False)
    lines = tbl_path.read_text(encoding="utf-8").splitlines()
    blocks = fit.read_existing(str(tbl_path))
    check(not any(l.split()[0] in fit.RING_KEYS for l in lines if l and not l.startswith("#")),
          "古いドライバー向けに片手だけ保存し直すと、反対の手の ring も消える")
    check(d["ring_stripped"] == ["right"], f"反対の手から外したことを返す: {d['ring_stripped']}")
    check({l.split()[0] for l in blocks["right"]} >= {"hand", "bins", "off_x", "off_y"},
          "反対の手の ring 以外の行(off_x など)は残す")
    _, _, d, _ = fit.apply_hand(str(csv_path), str(tbl_path), "left", allow_ring=False)
    check(d["ring_stripped"] == [], "外すものが無ければ何も返さない")
finally:
    shutil.rmtree(tmpd, ignore_errors=True)

# ---------- 異常な入力と境界条件 (#22) ----------
import subprocess  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
tmpd = Path(tempfile.mkdtemp(prefix="tcf_fit22_"))
try:
    hdr = "hand,phase,time,trigger,x,y\n"
    good_row = "left,pull,0.0,0.5,0.1,0.1\n"
    for body, what in (("left,pull,0.1,nan,0.1,0.1\n", "NaN"), ("left,pull,0.1,0.5,inf,0.1\n", "Inf"),
                       ("left,pull,0.1,0.5,abc,0.1\n", "数でない値"), ("left,pull,0.1,0.5,0.1\n", "列の足りない行"),
                       ("left,pull,0.1,1.5,0.1,0.1\n", "範囲外のトリガー"), ("left,pull,0.1,0.5,0.1,-3\n", "範囲外のスティック")):
        f = tmpd / "bad.csv"
        f.write_text(hdr + good_row + body)
        try:
            fit.load(str(f))
            check(False, f"{what} を含む記録は読まない")
        except ValueError as e:
            check("3 行目" in str(e), f"{what} を含む記録は行番号付きで拒否する: {e}")
    f.write_text("a,b\n1,2\n")
    try:
        fit.load(str(f))
        check(False, "見出しが違う記録は読まない")
    except ValueError as e:
        check("見出し" in str(e), f"見出しが違う記録は拒否する: {e}")
    try:
        fit.fmt_block("left", [0.0, float("nan")], [0.0, 0.0])
        check(False, "NaN を含むテーブルは書かない")
    except ValueError:
        check(True, "NaN を含むテーブルは書かない(書く直前にも確かめる)")

    def run_fit(*args):
        return subprocess.run([sys.executable, str(ROOT / "tools" / "fit.py"), *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)

    # 全部の手で失敗したら table.txt を変えず、0 以外で終わる
    tbl = tmpd / "table.txt"
    tbl.write_text("hand left\nbins 2\noff_x 0 0.1\noff_y 0 0\nhand right\nbins 2\noff_x 0 0.2\noff_y 0 0\n")
    before = tbl.read_text()
    only_circle = tmpd / "circle.csv"
    only_circle.write_text(hdr + "".join(f"{h},circle0,{i},0,0.5,0\n" for h in ("left", "right") for i in range(60)))
    r = run_fit("--csv", str(only_circle), "--out", str(tbl))
    check(r.returncode == 1 and tbl.read_text() == before,
          f"どの手も作れなければ table.txt を変えず、終了コード 1 ({r.returncode})")
    # 一部の手だけ作れたら、その手だけ書き、作れなかった手は前のまま。終了コード 2
    part = tmpd / "part.csv"
    rows = [f"left,pull,{i / 90:.4f},{t:.5f},{x:.5f},{y:.5f}\n" for i, (t, x, y) in enumerate(data[("left", "pull")])]
    part.write_text(hdr + "".join(rows) + "".join(f"right,circle0,{i},0,0.5,0\n" for i in range(60)))
    r = run_fit("--csv", str(part), "--out", str(tbl))
    blocks = fit.read_existing(str(tbl))
    check(r.returncode == 2 and blocks["right"] == ["hand right", "bins 2", "off_x 0 0.2", "off_y 0 0"]
          and "bins 33" in blocks["left"],
          f"一部の手だけ作れたら、その手だけ書いて終了コード 2 ({r.returncode})")
    r = run_fit("--csv", str(part), "--out", str(tmpd / "t1.txt"), "--bins", "1")
    check(r.returncode == 2 and "--bins" in r.stderr and not (tmpd / "t1.txt").exists(), "--bins 1 はゼロ除算ではなく引数のエラー")
    try:
        fit.fit_hand(data[("left", "pull")], 1)
        check(False, "bins=1 は ValueError")
    except ValueError:
        check(True, "fit_hand に bins=1 を渡すと ValueError")

    # measure.py の引数は SteamVR に繋ぐ前に確かめる(--seconds nan だと記録が終わらなかった)
    for bad in (["--seconds", "nan"], ["--seconds", "inf"], ["--seconds", "0"], ["--stick-axis", "9"], ["--check"]):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "measure.py"), "--hand", "left", "--phase", "pull", *bad],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           env={**__import__("os").environ, "TCF_DIR": str(tmpd / "cfg")})
        check(r.returncode == 2 and "SteamVR" not in r.stderr + r.stdout and not (tmpd / "cfg").exists(),
              f"measure.py {' '.join(bad)} は VR に繋ぐ前に引数のエラー ({r.returncode})")
    # --out のフォルダは記録の前に作る(無いフォルダを指定すると、記録してから保存で落ちて録った分を失っていた)
    def run_measure(out):
        return subprocess.run([sys.executable, str(ROOT / "tools" / "measure.py"), "--hand", "left", "--phase", "pull",
                               "--out", str(out)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                              env={**__import__("os").environ, "TCF_DIR": str(tmpd / "cfg")})
    # --check は手だけ要り、手順とは一緒に使えない(手順の引数は上で --phase pull を付けているので、--check で弾かれる)
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "measure.py"), "--check", "--seconds", "5"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                       env={**__import__("os").environ, "TCF_DIR": str(tmpd / "cfg")})
    check(r.returncode == 2 and "--hand" in r.stderr and "SteamVR" not in r.stderr + r.stdout,
          f"measure.py --check に --hand が無ければ VR に繋ぐ前にエラー ({r.returncode})")
    # --check の記録: 補正前(共有メモリ)と補正後(SteamVR)を同じ行に並べる
    import time as _time  # noqa: E402
    import measure  # noqa: E402

    class FakeShm:
        def get(self, hand):
            return (0.5, -0.25, 0.75)

        def version(self):
            return 4
    saved = (measure.RawShm, measure.find_controller, measure.read, _time.sleep)
    measure.RawShm, measure.find_controller = FakeShm, lambda *a: 0
    measure.read = lambda *a: (0.75, 0.4, -0.2)
    _time.sleep = lambda s: None
    try:
        out = tmpd / "check.csv"
        measure.check_output(None, None, type("A", (), {"hand": "left", "seconds": 0.05, "out": str(out),
                                                        "stick_axis": 0, "trigger_axis": 1})())
        rows = list(__import__("csv").reader(out.open(encoding="utf-8")))
        check(rows[0] == measure.CHECK_HEADER and len(rows) > 100 and rows[1][1:] == ["0.75000", "0.50000", "-0.25000",
                                                                                     "0.75000", "0.40000", "-0.20000"],
              "measure.py --check は補正前と補正後の値を同じ行に記録する")
    finally:
        measure.RawShm, measure.find_controller, measure.read, _time.sleep = saved
    run_measure(tmpd / "new" / "sub" / "s.csv")  # この先は SteamVR が無いので落ちてよい
    check((tmpd / "new" / "sub").is_dir(), "measure.py は --out の無いフォルダを、SteamVR に繋ぐ前に作る")
    (tmpd / "afile").write_text("x", encoding="utf-8")
    for bad_out in (tmpd / "afile" / "s.csv", tmpd / "new"):
        r = run_measure(bad_out)
        check(r.returncode == 2 and "SteamVR" not in r.stderr + r.stdout and "--out" in r.stderr,
              f"measure.py --out {bad_out.name} は書けないので VR に繋ぐ前にエラー ({r.returncode})")
finally:
    shutil.rmtree(tmpd, ignore_errors=True)


# 手順4: 往復の間の離していた区間が短くても、押している最中のサンプルを本当の位置に混ぜない
def quick_release_rec(gap, pos=(0.5, 0.0)):
    """同じ位置で2往復。トリガーは 0.95 から一気に 0 に戻し、間に gap サンプルだけ離す"""
    rows = []
    for k, n in ((0, 30), (1, 100), (0, gap), (1, 100), (0, 30)):
        for _ in range(n):
            tr = 0.95 if k else 0.0
            dx, dy = flat_drift(tr, *pos)
            rows.append((tr, pos[0] + dx, pos[1] + dy))
    return np.array(rows)


segs, dropped = fit.segment_hold(quick_release_rec(fit.HOLD_ANCHOR // 2))
check(len(segs) == 2 and dropped == 0 and all(abs(sg["p"][0] - 0.5) < 1e-6 and abs(sg["p"][1]) < 1e-6 for sg in segs),
      f"離していた区間が短くても、その区間だけから本当の位置を取る ({len(segs)} 使えた / {dropped} 捨てた)")
segs, dropped = fit.segment_hold(quick_release_rec(fit.HOLD_ANCHOR // 2 - 1))
check(len(segs) == 0 and dropped == 2, "離していた区間が短すぎる往復は捨てる")

# 張り付いた瞬間の位置を覚える方式(fit.SatState)。test_compensate.cpp の SatState と同じ値になるか
zone = {"dx": 0.6, "dy": 0.8, "c": 0.0, "lo": 0.02, "hi": 0.10, "qo": 0.01, "mid": 0.06}
st = fit.SatState(([0.0, 0.3], [0.0, 0.3], zone, None))
bx, by = 0.5, -0.2
out = st.step(1.0, bx, by)
check(np.allclose(out, (bx - 0.3, by - 0.3)), f"SatState: 倒したまま張り付いた瞬間は跳ばない {out}")
out = st.step(1.0, bx + 0.6 * 0.1, by + 0.8 * 0.1)
check(np.allclose(out, (bx - 0.3, by - 0.3)), f"SatState: 握り込みで動いた分は消える {out}")
out = st.step(1.0, bx + 0.6 * 0.2, by + 0.8 * 0.2)
check(np.allclose(out, (bx - 0.3 + 0.6 * 0.08, by - 0.3 + 0.8 * 0.08)), f"SatState: 引くのは幅 × SQUEEZE_SPAN まで {out}")
st.step(0.5, bx, by)
check(not st.active, "SatState: トリガーを戻すと覚えた位置を捨てる")
ez = {"dx": -0.6, "dy": -0.8, "c": 0.0, "lo": 0.0, "hi": 0.2, "qo": 0.0, "mid": 0.1}
st = fit.SatState(([0.0, 0.0], [0.0, 0.0], ez, None))
st.step(1.0, -1.0, 0.0)
out = st.step(1.0, -0.98, -0.2)
check(abs(out[0] + 1) < 0.01 and abs(out[1]) < 0.01, f"SatState: 端では縁に沿う向きで引く {out}")

# 円の記録: 録画の合格条件と解析の条件が同じ
c0 = circle(0.0, 0.9, none)
c1_light = circle(0.85, 0.9, additive)  # 引き切っていない
c1_full = circle(0.95, 0.9, additive)
check(fit.circle_problem("circle1", c1_light) is not None and fit.tilt_check(c0, c1_light, (0, 0), ox, oy) is None,
      "トリガー 0.85 の円は、録画でも不合格にする(解析では使えないので)")
check(fit.circle_problem("circle1", c1_full) is None and fit.circle_problem("circle0", c0) is None
      and fit.tilt_check(c0, c1_full, (0, 0), ox, oy) is not None, "録画で合格した円は、解析でも使える")
check(fit.circle_problem("circle0", circle(0.0, 0.4, none)) is not None, "端まで倒していない円は不合格")


# ---------- デッドゾーンと頭打ちを入れた補正(dz / drift_* 行) ----------
DZ = 0.1
TRUE_D = lambda t: (-0.12 * t + 1j * -0.08 * t * t)  # gen_synth.py の右手と同じ。|D| が 0.1 を超えるのは t≈0.75 から


def dz_clip(z):
    """コントローラーが送る値: 半径 DZ 未満は 0、半径1で頭打ち"""
    r = abs(z)
    return 0j if r < DZ else (z / r if r > 1 else z)


def dz_pull(true_d, n=400, squeeze=None):
    """中心で引いて戻す記録(DZ と頭打ちつき)。squeeze=(向き, 最大) なら引き切ったところで握り込む"""
    rows = [(0.0, 0.0, 0.0)] * 60
    for tr in np.r_[np.linspace(0, 1, n), np.linspace(1, 0, n)]:
        z = dz_clip(true_d(tr))
        rows.append((tr, z.real, z.imag))
    if squeeze:
        for i in range(90):
            z = dz_clip(true_d(1.0) + squeeze[0] * squeeze[1] * math.sin(math.pi * i / 89))
            rows.append((1.0, z.real, z.imag))
    return np.array(rows)


def dz_hold(angles, true_d, gain=lambda deg: 1.0, radius=1.0):
    """各向きの端(radius)に当てて、トリガーを1往復。ずれは gain(向き)·D(t)"""
    rows = []
    for deg in angles:
        p = radius * complex(math.cos(math.radians(deg)), math.sin(math.radians(deg)))
        for i in range(30 + 200 + 30):
            u = (i - 30) / 199
            tr = 0.0 if i < 30 or i >= 230 else 0.5 - 0.5 * math.cos(2 * math.pi * u)
            z = dz_clip(p + gain(deg) * true_d(tr))
            rows.append((tr, z.real, z.imag))
    return np.array(rows)


pull_dz = dz_pull(TRUE_D)
check(abs(fit.detect_deadzone([pull_dz]) - DZ) < 0.002, f"デッドゾーン 0.1 を見つける ({fit.detect_deadzone([pull_dz])})")
check(fit.detect_deadzone([hold_rec(EIGHT, lin_drift)]) == 0.0, "0 が無い記録ではデッドゾーン無し")
rim_only = np.r_[np.zeros((60, 3)), circle(0.0, 1.0, none)]
check(fit.detect_deadzone([rim_only]) == 0.0, "0 と端の円しか無い記録では、端の値をデッドゾーンと取り違えない")
noisy = np.c_[np.zeros(200), np.random.default_rng(0).normal(0, 0.01, (200, 2))]
noisy[:40, 1:] = 0
check(fit.detect_deadzone([noisy]) == 0.0, "中心のまわりに小さな値があればデッドゾーン無し")

segs_dz, _ = fit.segment_hold(dz_hold(EIGHT, TRUE_D))
g = fit.fit_drift(pull_dz, segs_dz, (0.0, 0.0), DZ)
Dfit = np.asarray(g["x"]) + 1j * np.asarray(g["y"])
err = np.abs(Dfit - TRUE_D(centers)).max()
check(err < 0.01, f"中心ではデッドゾーンに隠れた区間のずれも、端の記録から復元する (真値との差 {err:.4f})")
g0 = fit.fit_drift(pull_dz, [], (0.0, 0.0), DZ)
D0 = np.asarray(g0["x"]) + 1j * np.asarray(g0["y"])
vis = np.abs(TRUE_D(centers)) > 0.11
check(np.abs(D0 - TRUE_D(centers))[vis].max() < 0.01 and np.abs(D0).max() < 0.2,
      "手順4が無くても、見えている区間は合い、隠れた区間はデッドゾーンより大きくしない")

# 補正の性質(test_compensate.cpp の drift の単体テストと同じ値)
h = {"dz": 0.1, "x": [0.0, 0.2], "y": [0.0, 0.0], "ring": None}
st = fit.DriftState(h)
check(st.step(0.3, 0, 0) == (0.0, 0.0) and st.step(1.0, 0.2, 0) == (0.0, 0.0), "DriftState: 中心では 0(逆向きに動かない)")
check(np.allclose(st.step(1.0, 0, 0), (-0.1, 0)), "DriftState: ずれがデッドゾーンより大きいのに 0 なら逆向きに倒している")
check(np.allclose(st.step(1.0, 1.0, 0), (1.0, 0)), "DriftState: 外向きのずれが頭打ちで消えた端では引かない")
check(np.allclose(st.step(1.0, 0.9, 0), (0.7, 0)) and np.allclose(st.step(1.0, 0.95, 0), (0.85, 0)),
      "DriftState: 端の帯 (0.9〜1) だけ連続に伸ばす")

# 向きごとの倍率は、交差検証で効くときだけ書く
smooth = lambda deg: 1 + 0.5 * math.cos(math.radians(deg))
g = fit.choose_drift(pull_dz, fit.segment_hold(dz_hold(EIGHT, TRUE_D, smooth, radius=0.5))[0], (0.0, 0.0), DZ)
check(g["ring"] is not None and g["cv"][1] < g["cv"][0] * 0.7,
      f"向きでなめらかに変わる位置依存は、抜いた往復でも当たるので書く (誤差 {g['cv'][0]:.4f} → {g['cv'][1]:.4f})")
jumpy = dict(zip(EIGHT, [1.9, 0.4, 1.6, 0.5, 1.8, 0.3, 1.7, 0.6]))
g = fit.choose_drift(pull_dz, fit.segment_hold(dz_hold(EIGHT, TRUE_D, jumpy.get, radius=0.5))[0], (0.0, 0.0), DZ)
check(g["ring_fitted"] is not None and g["ring"] is None,
      f"隣の向きから予測できない位置依存は、入れるとかえって悪くなるので書かない (誤差 {g['cv'][0]:.4f} / {g['cv'][1]:.4f})")
g = fit.choose_drift(pull_dz, segs_dz, (0.0, 0.0), DZ)
check(g["ring"] is None, "位置依存が無ければ drift_ring を書かない")

# 書き出しと、古いドライバー向けに外す
blk = fit.fmt_block("right", ox, oy, None, None, {**g, "dz": DZ})
check(any(l.startswith("dz ") for l in blk) and any(l.startswith("drift_x ") for l in blk), "dz / drift_* 行を書く")
kept, stripped = fit.strip_ring(blk)
check(stripped and not any(l.split()[0] in fit.DRIFT_KEYS for l in kept) and any(l.startswith("off_x ") for l in kept),
      "ring より前のドライバー向けには dz / drift_* 行も外し、off 行は残す")
dz_data = {("right", "pull"): pull_dz, ("right", "hold"): dz_hold(EIGHT, TRUE_D)}
_, _, d, _ = fit.process_hand(dz_data, "right")
check(d["drift"] is not None and abs(d["dz"] - DZ) < 0.002, "process_hand は新しい補正も作る")
_, _, d, _ = fit.process_hand(dz_data, "right", allow_ring=False)
check(d["drift"] is None, "ドライバーが古ければ新しい補正の行は書かない")

# 別の日の記録をまとめる。手順4はファイルごとに往復に分ける(つなげると、録画の終わりで切れた往復と次のファイルの
# 始めで切れた往復が1つの往復に見え、別の位置の値が混ざる)
cut1 = dz_hold([90], TRUE_D)[:130]   # 引いている途中で録画が終わる
cut2 = dz_hold([180], TRUE_D)[130:]  # 引いている途中から録画が始まる
parts = [np.r_[dz_hold([0], TRUE_D), cut1], np.r_[cut2, dz_hold([270], TRUE_D)]]
segs, dropped = fit.segment_holds(parts)
angs = sorted(round(math.degrees(math.atan2(s["p"][1], s["p"][0]))) % 360 for s in segs)
check(angs == [0, 270] and dropped == 2, f"手順4はファイルごとに往復に分け、ファイルの境目で切れた往復は捨てる ({angs}, {dropped})")


def save_rows(path, hand, phase, a):
    tcf_common.save_phase_rows(path, hand, phase, [(hand, phase, f"{i / 90:.4f}", f"{t:.5f}", f"{x:.5f}", f"{y:.5f}")
                                                   for i, (t, x, y) in enumerate(a)])


tmpd = Path(tempfile.mkdtemp(prefix="tcf_many_"))
try:
    c1, c2, tbl = tmpd / "day1.csv", tmpd / "day2.csv", tmpd / "table.txt"
    save_rows(c1, "right", "pull", pull_dz)
    save_rows(c1, "right", "hold", dz_hold(EIGHT[:4], TRUE_D))
    save_rows(c2, "right", "hold", dz_hold(EIGHT[4:], TRUE_D))
    data, holds = fit.load_many([str(c1), str(c2)])
    check(len(holds["right"]) == 2 and len(data[("right", "hold")]) == sum(len(h) for h in holds["right"]),
          "load_many は同じ手・同じ手順をつなげ、手順4はファイルごとにも返す")
    _, _, d, _ = fit.process_hand(data, "right", holds=holds["right"])
    check(d["hold"]["segments"] == 8 and d["hold"]["files"] == 2, f"2つの記録の手順4をまとめて使う ({d['hold']['segments']} 往復)")
    run = lambda *csvs: subprocess.run([sys.executable, str(ROOT / "tools" / "fit.py"), *sum((["--csv", str(c)] for c in csvs), []),
                                        "--out", str(tbl)], capture_output=True, text=True, encoding="utf-8",
                                       errors="replace", timeout=300)
    r = run(c1, c2)
    check(r.returncode == 0 and "2 つの記録" in r.stdout and "使えた往復 8" in r.stdout and tbl.exists(),
          f"fit.py は --csv を何回でも受け取り、まとめてテーブルを作る ({r.returncode} {r.stderr[-200:]})")
    tbl.unlink()
    r = run(c1, tmpd / "nothing.csv")
    check(r.returncode != 0 and "nothing.csv" in r.stderr and not tbl.exists(),
          "まとめる記録の1つが見つからなければ、テーブルを書かずに止まる")
finally:
    shutil.rmtree(tmpd, ignore_errors=True)

# C++ の補正と一致するか(ビルドした test_compensate があるときだけ)
import os  # noqa: E402
import subprocess  # noqa: E402

exe = os.environ.get("TCF_TEST_COMPENSATE")
if not exe:
    print("skip: TCF_TEST_COMPENSATE が無いので C++ の補正との一致は確かめない")
else:
    sq = {"dx": -0.8, "dy": -0.6, "c": 0.0, "lo": 0.15, "hi": 0.25, "qo": 0.0, "mid": 0.2}
    sq["reach"] = [1.0] * 4
    dzd = {("right", "pull"): dz_pull(TRUE_D, squeeze=(-0.8 - 0.6j, 0.08)),
           ("right", "hold"): dz_hold(EIGHT, TRUE_D, smooth, radius=0.5)}
    _, _, d, _ = fit.process_hand(dzd, "right")
    tmpd = Path(tempfile.mkdtemp(prefix="tcf_replay_"))
    try:
        tbl = tmpd / "table.txt"
        fit.write_blocks(str(tbl), {"right": fit.fmt_block("right", ox, oy, d["sat"], d["ring"], d["drift"])})
        # 書いた表を読み直したもので Python 側も補正する(小数5桁に丸めた値で比べる)
        vals = {l.split()[0]: [float(v) for v in l.split()[1:]] for l in fit.read_existing(str(tbl))["right"][1:]}
        rg = None
        if "drift_ring" in vals:
            R, n = vals["drift_ring"]
            rows = lambda k: [vals[k][i * BINS:(i + 1) * BINS] for i in range(int(n))]
            rg = {"r": R, "x": rows("drift_ring_x"), "y": rows("drift_ring_y")}
        zone = dict(zip(("dx", "dy", "c", "lo", "hi", "qo", "mid"), vals["sat"]))
        drift = {"dz": vals["dz"][0], "x": vals["drift_x"], "y": vals["drift_y"], "ring": rg}
        rng = np.random.default_rng(1)
        streams = list(dzd.values()) + [circle(1.0, 1.05, none), circle(0.6, 0.7, none)]
        # 握り込み中に端へ倒す・0 に戻る などを含めた乱れた入力
        walk = np.c_[np.clip(np.r_[np.linspace(0, 1, 50), np.ones(150), np.linspace(1, 0.9, 20)], 0, 1),
                     np.cumsum(rng.normal(0, 0.05, (220, 2)), axis=0)]
        walk[:, 1:] = [(lambda z: (z.real, z.imag))(dz_clip(complex(*v))) for v in walk[:, 1:]]
        streams.append(walk)
        worst, rows_n = 0.0, 0
        for a in streams:
            inp = "\n".join(f"{t:.6f} {x:.6f} {y:.6f}" for t, x, y in a) + "\n"
            out = subprocess.run([exe, "--replay", str(tbl), "right"], input=inp, capture_output=True, text=True,
                                 check=True).stdout.split()
            cpp = np.array(out, dtype=float).reshape(-1, 2)
            stp = fit.DriftState(drift, zone)
            py = np.array([stp.step(float(f"{t:.6f}"), float(f"{x:.6f}"), float(f"{y:.6f}")) for t, x, y in a])
            worst = max(worst, float(np.abs(cpp - py).max()))
            rows_n += len(a)
        check(worst < 5e-4, f"C++ の補正と Python の DriftState が一致する ({rows_n} サンプル、最大差 {worst:.2e})")
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)

print("ALL PASSED" if not fails else f"FAILED ({fails})")
sys.exit(1 if fails else 0)
