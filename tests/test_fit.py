#!/usr/bin/env python3
"""tools/fit.py の位置依存まわりのテスト。

- 位置依存の確認(tilt_check): 端で半径1に頭打ちするだけでは「位置依存あり」と言わず、本物の位置依存は見つけるか
- 手順4 hold から作る追加のずれ(ring): 往復の切り出し、作らない条件、位置依存が無いときに書かないか"""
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
def hold_rec(angles_deg, drift_fn, radius=0.5, move=None, slide=0.0):
    """各向きに radius だけ倒して止め、トリガーを1往復させた記録。
    move: その番号の往復の途中で位置を急に動かす。slide: どの往復でも、引いている間に親指がこの量だけゆっくり滑る"""
    rows = []
    for k, deg in enumerate(angles_deg):
        a = math.radians(deg)
        px, py = radius * math.cos(a), radius * math.sin(a)
        for i in range(30 + 200 + 30):
            if move == k and i >= 130:
                px2, py2 = px + 0.1, py  # 引いている途中でトリガーにつられて親指が動き、そのまま戻らなかった
            else:
                # 接線の向きに一定の速さで滑る(引く前は滑る前、離したあとは滑り終わった位置で止まっている)
                g = slide * min(max((i - 30) / 199, 0.0), 1.0)
                px2, py2 = px - g * math.sin(a), py + g * math.cos(a)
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

# 往復の間に親指がゆっくり滑っても(前後の差 0.05)、前後の位置から補間するので使えて、ずれと取り違えない
segs, dropped = fit.segment_hold(hold_rec(EIGHT, lin_drift, slide=0.05))
check(len(segs) == 8 and dropped == 0, f"ゆっくり滑った往復も使う ({len(segs)} 使えた / {dropped} 捨てた)")
ring_s, note_s = fit.fit_ring(segs, ox, oy)
b_s, a_s = fit.ring_residual(segs, ox, oy, ring_s)
check(ring_s is not None and a_s < 0.01, f"滑った往復からでも位置依存を消せる: {b_s:.4f} → {a_s:.4f} ({note_s})")


# 補間しない(中点だけを本当の位置にする)と、滑った分がずれに混ざる。
# ゆっくり引いて素早く離す往復だと、同じトリガー深さのサンプルが引いている途中のものに偏るので、はっきり差が出る
def slow_pull_rec(angles_deg, drift_fn, radius=0.5, slide=0.0):
    rows = []
    for deg in angles_deg:
        a = math.radians(deg)
        px, py = radius * math.cos(a), radius * math.sin(a)
        for i in range(30 + 200 + 30):
            u = min(max((i - 30) / 199, 0.0), 1.0)
            tr = 0.0 if i < 30 or i >= 230 else (u / 0.9 if u < 0.9 else (1 - u) / 0.1) * 0.95
            g = slide * u
            x, y = px - g * math.sin(a), py + g * math.cos(a)
            dx, dy = drift_fn(tr, x, y)
            rows.append((tr, x + dx, y + dy))
    return np.array(rows)


def ring_gap(r1, r2):
    return float(np.hypot(np.subtract(r1["x"], r2["x"]), np.subtract(r1["y"], r2["y"])).max())


ref, _ = fit.fit_ring(fit.segment_hold(slow_pull_rec(EIGHT, lin_drift))[0], ox, oy)
segs, dropped = fit.segment_hold(slow_pull_rec(EIGHT, lin_drift, slide=0.05))
interp, _ = fit.fit_ring(segs, ox, oy)
mid, _ = fit.fit_ring([{"p": sg["p"], "s": sg["s"]} for sg in segs], ox, oy)
# 補間しても少し差が残るのは、滑ったぶん測った向きと倒し具合が変わっていて、本当に違う位置のずれを測っているため
check(len(segs) == 8 and ring_gap(interp, ref) < 0.01 and ring_gap(mid, ref) > 3 * ring_gap(interp, ref),
      f"滑った分は補間で取り除ける(滑らない記録との差: 補間 {ring_gap(interp, ref):.4f} / 中点だけ {ring_gap(mid, ref):.4f})")

# 捨てた理由を分けて数える(画面に「何を直せば通るか」を出すため)
reasons = {}
fit.segment_hold(hold_rec(EIGHT, lin_drift, move=3), reasons)
check(reasons == {"moved": 1}, f"前後で動いた往復は moved に数える: {reasons}")
reasons = {}
fit.segment_hold(hold_rec(EIGHT, lin_drift, radius=0.1), reasons)
check(reasons == {"near": 8}, f"浅く倒した往復は near に数える: {reasons}")
reasons = {}
fit.segment_hold(hold_rec(EIGHT, lin_drift, radius=0.95), reasons)
check(reasons.get("far") == 8, f"倒しすぎた往復は far に数える: {reasons}")
shallow = hold_rec(EIGHT, lin_drift)
shallow[:, 0] *= 0.7  # 最後まで引いていない
reasons = {}
segs, dropped = fit.segment_hold(shallow, reasons)
check(dropped == 8 and reasons == {"shallow": 8}, f"引ききっていない往復は shallow に数える: {reasons}")
summary = fit.hold_drop_summary({"shallow": 5, "moved": 9})
check("最後まで引けて" in summary and "5 回" in summary and "位置が変わった" in summary and "9 回" in summary,
      f"理由ごとの回数を文にする: {summary}")
check(fit.hold_drop_summary({}) == "", "捨てた往復が無ければ空")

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
ring, note = fit.fit_ring(fit.segment_hold(hold_rec([0, 90], lin_drift))[0], ox, oy)
check(ring is None and "2 つ" in note, f"向きが3つ未満なら作らない: {note}")
ring, note = fit.fit_ring(fit.segment_hold(hold_rec([0, 30, 60, 90], lin_drift))[0], ox, oy)
check(ring is None and "寄って" in note, f"向きが片側に寄っていれば作らない: {note}")
ring, note = fit.fit_ring(fit.segment_hold(hold_rec([0, 5, 120, 240, 355], lin_drift))[0], ox, oy)
check(ring is not None and ring["dirs_measured"] == 3, f"近い向きの往復(0° をまたぐものも)はまとめる: {note}")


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
    for bad in (["--seconds", "nan"], ["--seconds", "inf"], ["--seconds", "0"], ["--stick-axis", "9"]):
        r = subprocess.run([sys.executable, str(ROOT / "tools" / "measure.py"), "--hand", "left", "--phase", "pull", *bad],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
                           env={**__import__("os").environ, "TCF_DIR": str(tmpd / "cfg")})
        check(r.returncode == 2 and "SteamVR" not in r.stderr + r.stdout and not (tmpd / "cfg").exists(),
              f"measure.py {' '.join(bad)} は VR に繋ぐ前に引数のエラー ({r.returncode})")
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
reasons = {}
segs, dropped = fit.segment_hold(quick_release_rec(fit.HOLD_ANCHOR // 2 - 1), reasons)
check(len(segs) == 0 and dropped == 2 and reasons == {"cut": 2}, f"離していた区間が短すぎる往復は捨てる: {reasons}")

# 円の記録: 録画の合格条件と解析の条件が同じ
c0 = circle(0.0, 0.9, none)
c1_light = circle(0.85, 0.9, additive)  # 引き切っていない
c1_full = circle(0.95, 0.9, additive)
check(fit.circle_problem("circle1", c1_light) is not None and fit.tilt_check(c0, c1_light, (0, 0), ox, oy) is None,
      "トリガー 0.85 の円は、録画でも不合格にする(解析では使えないので)")
check(fit.circle_problem("circle1", c1_full) is None and fit.circle_problem("circle0", c0) is None
      and fit.tilt_check(c0, c1_full, (0, 0), ox, oy) is not None, "録画で合格した円は、解析でも使える")
check(fit.circle_problem("circle0", circle(0.0, 0.4, none)) is not None, "端まで倒していない円は不合格")

print("ALL PASSED" if not fails else f"FAILED ({fails})")
sys.exit(1 if fails else 0)
