#!/usr/bin/env python3
"""measure.py の記録(samples.csv)から、トリガー深さごとのずれ量テーブルを作る。

  python fit.py                                    # 設定フォルダの samples.csv から table.txt を作る
  python fit.py --csv samples.csv --out table.txt  # 場所を指定する

phase=pull(スティックを離してトリガーを動かす)から、トリガー深さごとのスティック値の
中央値を取り、トリガーがほぼ0のときの値を引いたものを「ずれ量」にする。
トリガーが 1.0 に張り付いたあとの握り込み(軋み)の分は、テーブルとは別に、
ずれの線に沿ったデッドゾーン(sat 行)として作る。
phase=circle0/circle1 があれば、円を描いたときのずれが位置に依存していないかも確認する。

終了コード: 0 = 全部の手を書いた、2 = 一部の手だけ書いた(失敗した手は前のテーブルのまま)、
1 = 1つも作れなかった(table.txt は変えない)。
"""
import argparse
import csv
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tcf_common import atomic_writer, config_dir, file_lock  # noqa: E402

SAT = 0.9995       # これ以上は張り付き(compensate.hpp の kSatTrigger と同じ)
SAT_MIN = 30       # 握り込みのデッドゾーンを作るのに要る張り付きサンプル数
SAT_MARGIN_LO = 0.005
# 記録より強く握り込んだ分は見えていないので、上側には少し多めに余裕を持たせる
SAT_MARGIN_HI = 0.01
SAT_BLEND = 0.25   # compensate.hpp の kSatBlend
RIM_START = 0.5    # compensate.hpp の kRimStart
# 張り付いた瞬間の位置を覚えて引く方式(compensate.hpp の SatState と同じ値)
SAT_EXIT = 0.98       # kSatExit
SQUEEZE_SPAN = 1.5    # kSqueezeSpan
SQUEEZE_RIM_EDGE = 0.9   # kSqueezeRimEdge
SQUEEZE_RIM_FULL = 0.97  # kSqueezeRimFull
REACH_BINS = 36
# これ以上は端で頭打ちしたサンプル。SteamVR に届く値は半径1で頭打ちし、実機の記録では 1.000 ちょうどに並ぶ
CLIP_R = 0.99
CLIP_AXIS = 0.98
TILT_SECTORS = 16
# 「位置依存は小さい」と言うのに要る、両側で比べられた方向の数(全体の半分)
TILT_MIN_BOTH = TILT_SECTORS // 2
# 手順4 hold(倒して止めたまま、トリガーを引いて戻す。端まで倒してもよい)
HOLD_REST = 0.03     # これ未満はトリガーを離している
HOLD_ANCHOR = 10     # 往復の前後で、本当の位置を決めるのに使うサンプル数
HOLD_MOVE = 0.03     # 往復の前後で位置がこれ以上違えば、トリガーにつられて動いたとみなして捨てる
# 端(ガードに押し当てた位置)では、親指が縁に沿って少し滑りやすい。端では位置の誤差が伸ばされない(R がほぼ 1)ので緩める
HOLD_MOVE_RIM = 0.06
# これより中心に近いと、追加のずれを端の量に伸ばすとき(1/R 倍)に、本当の位置の誤差(HOLD_MOVE の半分まで)も伸びる
HOLD_R_MIN = 0.4
# 端まで倒した往復も使う。端では、ずれで外へ押し出された分は頭打ちして見えないが、
# ドライバーに届くのもその頭打ちした値なので、端の位置で引くべき量はまさにそれになる。
# 補正前の値は 1 を少し超えることがあるので、少し余裕を持たせる
HOLD_R_MAX = 1.05
RING_DIRS = 8        # table.txt に書く方向の数
HOLD_SAME_DIR = 15   # この角度(度)以内の往復は同じ向きとしてまとめる
# 設定画面の手順4の案内: 向き(度。上から時計回り)とその矢印、向きのずれの許し(度)、端とみなす倒し具合
GUIDE_DIRS = (90, 45, 0, 315, 270, 225, 180, 135)
GUIDE_ARROWS = "↑↗→↘↓↙←↖"
GUIDE_TOL = 20
GUIDE_RIM = 0.85
# 中心での引き切りのずれがこれ未満なら、位置依存のずれを中心のずれの曲線からは作らず、手順4の往復から形を作る
SHAPE_MIN = 0.02
# 向きごとの倍率と向きを測るのに使うサンプル: 中心のずれが引き切りのこの割合以上(およそ半分以上引いた)
SHAPE_USE = 0.5
# 追加のずれがこれ未満なら ring 行を書かない。位置依存が無ければ、古いドライバーでも読めるテーブルのままにする
RING_MIN = 0.01
# 円の記録 (circle0 / circle1) で使うサンプルのトリガーの条件と、要る点の数。
# 設定画面の録画の合格条件(ui_server.py)も同じ値を使う。違うと、録画は合格したのに確認できない記録ができる
CIRCLE0_MAX_TRIGGER = 0.1   # circle0 はこれ未満
CIRCLE1_MIN_TRIGGER = 0.9   # circle1 はこれ以上
CIRCLE_MIN_POINTS = 50
BINS_MIN, BINS_MAX = 2, 1024  # compensate.hpp の parse_tables と同じ
# samples.csv の値として受け付ける範囲。壊れた記録を見つけるためのもので、厳しくはしない
# (ドライバーが受け取る補正前の値は、SteamVR が半径1で頭打ちさせる前の値なので、1 を少し超えることがある)
CSV_TRIGGER_RANGE = (-0.1, 1.1)
CSV_STICK_MAX = 2.0
# --- デッドゾーンと頭打ちを入れたモデル(table.txt の dz / drift_* 行。compensate.hpp の correct_drift と同じ) ---
# コントローラーは、中心から半径 dz 未満の値を 0 にしてから(拡大し直さない)送ってくることがある。
# そのとき中心で引いたずれは |ずれ| が dz を超えるまで 0 のままで、超えた瞬間に dz へ跳ぶ。
# 生の値 = 半径1で頭打ち(デッドゾーン(本当の位置 + ずれ)) とみなし、本当の位置を逆に解く
DRIFT_ZERO = 1e-6        # これ以下の生の値はデッドゾーンの中(compensate.hpp の kDriftZero)
DRIFT_RIM_START = 0.9    # 生の値がこれより外では、端で頭打ちして消えた分を足していく(kDriftRimStart)
DZ_MAX = 0.3             # dz 行に書ける上限(kMaxDeadzone)
DZ_DETECT_MIN = 0.03     # 0 でない値の最小がこれ未満なら、デッドゾーンは無いとみなす
DZ_ZEROS_MIN = 20        # デッドゾーンありと言うのに要る、ちょうど 0 のサンプル数
DZ_EDGE_MIN = 5          # 境目(最小から DZ_EDGE_WIDTH まで)に要るサンプル数。中心を素早く通っただけの値を境目と取り違えない
DZ_EDGE_WIDTH = 0.02
DRIFT_KNOTS = 8          # ずれの曲線の節点の数(t = 1/8, 2/8, ..., 1。t=0 では 0)
DRIFT_SMOOTH = 20.0      # 曲線のなめらかさの重み(サンプル何個分か)。手順4だけで決まる区間が波打たないように
DRIFT_GAIN_REG = 2.0     # 向きごとの倍率を 1 に寄せる重み(サンプル何個分か)。端で頭打ちして決まらない成分を勝手に動かさない
DRIFT_HUBER = 0.03       # これより大きく外れたサンプルは重みを下げる
DRIFT_GAP = 90           # 測った向きのあいだがこれ(度)より空いていたら、間は倍率 1(中心と同じ)とみなす
# 向きごとの倍率(drift_ring 行)は、往復を1つずつ抜いて合わせ、抜いた往復の誤差がこれだけ減るときだけ書く。
# 各向き1往復だと、向きごとの違いは隣の向きから予測できず、入れるとかえって悪くなることがある(実機の記録で確認)
DRIFT_RING_CV_MIN = 4       # 確かめるのに要る往復の数
DRIFT_RING_CV_GAIN = 0.9    # 抜いた往復の誤差の中央値が、倍率なしのこの倍未満
DRIFT_RING_CV_ABS = 0.002   # かつ、これ以上減る


def fit_sat(x, y, bx, by):
    """張り付き中のサンプル (x,y) から握り込みのデッドゾーンを作る。
    ずれは向きの決まった線の上を動くので、主成分の向き d に射影した範囲 [lo,hi] と、線の横ずれ qo を持つ"""
    rx, ry = x - bx, y - by
    m = np.array([rx.mean(), ry.mean()])
    pts = np.stack([rx, ry], axis=1)
    _, sv, vt = np.linalg.svd(pts - m, full_matrices=False)
    spread = sv[0] / math.sqrt(len(pts))
    if spread >= 0.003:
        d = vt[0]
    elif np.hypot(*m) >= 1e-6:
        # 握り込みでほとんど動かないなら主成分の向きは雑音で決まってしまうので、平均のずれの向きを使う
        d = m / np.hypot(*m)
    else:
        d = np.array([1.0, 0.0])
    if d @ m < 0:
        d = -d
    n = np.array([-d[1], d[0]])
    proj = pts @ d
    z = {"dx": float(d[0]), "dy": float(d[1]), "c": float(bx * d[0] + by * d[1]),
         "lo": float(np.percentile(proj, 1) - SAT_MARGIN_LO),
         "hi": float(np.percentile(proj, 99) + SAT_MARGIN_HI),
         "qo": float(np.median(pts @ n)), "mid": float(np.median(proj)), "samples": int(len(pts))}
    z["reach"] = sat_reach(z, bx, by)
    return z


def sat_shift(z, p):
    """線上の位置 p に対して引く量(compensate.hpp の sat_shift と同じ)"""
    p = np.asarray(p, dtype=float)
    lo, hi, mid = z["lo"], z["hi"], z["mid"]
    below = lo + (mid - lo) * np.minimum(1.0, (lo - p) / SAT_BLEND)
    above = hi + (mid - hi) * np.minimum(1.0, (p - hi) / SAT_BLEND)
    return np.where(p < lo, below, np.where(p > hi, above, p))


def sat_offset(z, x, y):
    """デッドゾーンで引く量(外周の引き伸ばしの前)"""
    s = sat_shift(z, x * z["dx"] + y * z["dy"] - z["c"])
    return s * z["dx"] - z["qo"] * z["dy"], s * z["dy"] + z["qo"] * z["dx"]


def stretch_rim(reach, x, y):
    """外周の引き伸ばし(compensate.hpp の stretch_rim と同じ)"""
    if reach is None or len(reach) < 4:
        return x, y
    reach = np.asarray(reach)
    r = np.hypot(x, y)
    a = np.mod(np.arctan2(y, x), 2 * math.pi)
    pos = a / (2 * math.pi) * len(reach)
    i = np.floor(pos).astype(int) % len(reach)
    f = pos - np.floor(pos)
    lim = reach[i] + (reach[(i + 1) % len(reach)] - reach[i]) * f
    use = (r > RIM_START) & (lim < 1.0) & (lim > RIM_START)
    r2 = np.where(use, np.minimum(1.0, RIM_START + (r - RIM_START) * (1 - RIM_START) / np.where(use, lim - RIM_START, 1)), r)
    k = np.where(r > 0, r2 / np.where(r > 0, r, 1), 1.0)
    return x * k, y * k


def correct_sat(z, x, y, ring=None):
    """張り付き中の補正後の値。状態を持たない方式(compensate.hpp の correct_xy に状態を渡さないとき、
    つまり張り付いた瞬間の位置を覚えない古いドライバーと同じ。[-1,1] への丸めも含む)"""
    sx, sy = sat_offset(z, x, y)
    cx, cy = x - sx, y - sy
    ex, ey = ring_offset(ring, 1.0, cx, cy)
    cx, cy = stretch_rim(z.get("reach"), cx - ex, cy - ey)
    return np.clip(cx, -1, 1), np.clip(cy, -1, 1)


def squeeze_dir(z, x, y):
    """握り込みでずれる向きと、その向きに引ける最大量を1つのベクトルで返す(compensate.hpp の squeeze_dir と同じ)"""
    span = max(z["hi"] - z["lo"], 0.0) * SQUEEZE_SPAN
    vx, vy = z["dx"] * span, z["dy"] * span
    r = math.hypot(x, y)
    if r > SQUEEZE_RIM_EDGE:
        ux, uy = x / r, y / r
        out = vx * ux + vy * uy
        if out > 0:
            k = min(1.0, (r - SQUEEZE_RIM_EDGE) / (SQUEEZE_RIM_FULL - SQUEEZE_RIM_EDGE))
            vx, vy = vx - k * out * ux, vy - k * out * uy
    return vx, vy


class SatState:
    """張り付いた瞬間の位置を覚えて、握り込みの分を引く(compensate.hpp の SatState / correct_xy と同じ)。
    1サンプルずつ step に渡す。戻り値は補正後の (x, y)"""

    def __init__(self, table):
        self.ox, self.oy, self.zone, self.ring = table
        self.active, self.ax, self.ay = False, 0.0, 0.0

    def step(self, t, x, y):
        z = self.zone
        if z:
            if t >= SAT and not self.active:
                self.active, self.ax, self.ay = True, x, y
            elif t < SAT_EXIT:
                self.active = False
            if self.active:
                vx, vy = squeeze_dir(z, x, y)
                n = math.hypot(vx, vy)
                if n > 1e-6:
                    p = ((x - self.ax) * vx + (y - self.ay) * vy) / n
                    s = min(max(p, 0.0), n)
                    x, y = x - s * vx / n, y - s * vy / n
        c = np.linspace(0.0, 1.0, len(self.ox))
        sx, sy = float(np.interp(t, c, self.ox)), float(np.interp(t, c, self.oy))
        ex, ey = ring_offset(self.ring, t, x - sx, y - sy)
        return float(np.clip(x - sx - ex, -1, 1)), float(np.clip(y - sy - ey, -1, 1))


def sat_reach(z, bx, by, rim_points=1440, levels=9, ring=None):
    """記録した範囲のどの強さで握り込んでも、各向きにどこまで届くか。
    スティックを端(半径1)まで倒した点に握り込みのずれを足し、SteamVR と同じく半径1で頭打ちにしてから補正する。
    向きごとの最大半径を握り込みの強さごとに求め、その最小を取る(一番届かない強さに合わせる)。
    ring があれば、端で増える位置依存のずれも足してから、ドライバーと同じく引く。
    ring は端で測った量の 1/R 倍効くので、入れずに求めると、ずれが内側に向く側で握り込み中に端まで届かなくなる"""
    phi = np.linspace(0, 2 * math.pi, rim_points, endpoint=False)
    ux, uy = np.cos(phi), np.sin(phi)
    d = np.array([z["dx"], z["dy"]])
    n = np.array([-d[1], d[0]])
    reach = np.full(REACH_BINS, np.inf)
    gx, gy = ring_offset(ring, 1.0, ux + bx, uy + by)
    for s in np.linspace(z["lo"], z["hi"], levels):
        drift = s * d + z["qo"] * n
        rx, ry = ux + bx + drift[0] + gx, uy + by + drift[1] + gy
        rr = np.hypot(rx, ry)
        k = np.where(rr > 1, 1 / rr, 1.0)
        rx, ry = rx * k, ry * k
        sx, sy = sat_offset(z, rx, ry)
        cx, cy = rx - sx, ry - sy
        ex, ey = ring_offset(ring, 1.0, cx, cy)
        cx, cy = cx - ex, cy - ey
        r = np.hypot(cx, cy)
        b = (np.mod(np.arctan2(cy, cx), 2 * math.pi) / (2 * math.pi) * REACH_BINS).round().astype(int) % REACH_BINS
        best = np.zeros(REACH_BINS)
        np.maximum.at(best, b, r)
        best[best == 0] = np.inf  # その向きに点が無い。他の強さに任せる
        reach = np.minimum(reach, best)
    if np.isinf(reach).any():
        ok = ~np.isinf(reach)
        idx = np.arange(REACH_BINS)
        reach[~ok] = np.interp(idx[~ok], idx[ok], reach[ok], period=REACH_BINS)
    return [float(min(1.0, v)) for v in reach]


def load(path):
    """samples.csv を読む。数でない値・NaN / Inf・範囲外の値があれば、行番号付きの ValueError。
    そのまま通すと、中央値やテーブルに NaN が入り、ドライバーが読めないテーブルを書いてしまう"""
    data = {}
    if not os.path.exists(path):
        return data
    with open(path, newline="") as f:
        rd = csv.DictReader(f)
        missing = {"hand", "phase", "time", "trigger", "x", "y"} - set(rd.fieldnames or [])
        if missing:
            raise ValueError(f"{path}: 見出しに {', '.join(sorted(missing))} がありません")
        for r in rd:
            where = f"{path} の {rd.line_num} 行目"
            try:
                tm, t, x, y = (float(r[k]) for k in ("time", "trigger", "x", "y"))
            except (TypeError, ValueError):
                raise ValueError(f"{where}: 数でない値があります") from None
            if not all(math.isfinite(v) for v in (tm, t, x, y)):
                raise ValueError(f"{where}: NaN / Inf があります")
            if not (CSV_TRIGGER_RANGE[0] <= t <= CSV_TRIGGER_RANGE[1] and abs(x) <= CSV_STICK_MAX
                    and abs(y) <= CSV_STICK_MAX):
                raise ValueError(f"{where}: 値が範囲外です (trigger={t}, x={x}, y={y})")
            data.setdefault((r["hand"], r["phase"]), []).append((t, x, y))
    return {k: np.array(v) for k, v in data.items()}


def load_many(paths):
    """複数の記録(別の日に録ったものなど)を読んで1つにまとめる。同じ手・同じ手順はつなげる。
    手順4はつなげると前後のファイルの往復が1つの往復に混ざりうるので、ファイルごとにも分けて返す。
    戻り値: (data, holds)。holds[hand] はその手の手順4の記録のリスト(ファイルの順)"""
    data, holds = {}, {}
    for path in paths:
        for k, v in load(path).items():
            data[k] = np.concatenate([data[k], v]) if k in data else v
            if k[1] == "hold":
                holds.setdefault(k[0], []).append(v)
    return data, holds


def check_bins(bins):
    if not isinstance(bins, (int, np.integer)) or not BINS_MIN <= bins <= BINS_MAX:
        raise ValueError(f"bins は {BINS_MIN}〜{BINS_MAX} の整数")


def fit_hand(a, bins):
    """a: (N,3) = trigger,x,y。戻り値: off_x, off_y, 診断の辞書"""
    check_bins(bins)
    trig, x, y = a[:, 0], a[:, 1], a[:, 2]
    rest = trig < 0.03
    if rest.sum() < 20:
        raise ValueError("トリガーを離している区間のサンプルが足りません (trigger<0.03 が20点未満)")
    bx, by = np.median(x[rest]), np.median(y[rest])

    sat = trig >= SAT
    zone = fit_sat(x[sat], y[sat], bx, by) if sat.sum() >= SAT_MIN else None
    # 張り付きをデッドゾーンで扱うなら、最後の区間は張り付く手前の値で作る。
    # 混ぜると握り込みの分まで入り、0.95〜0.99 あたりで引きすぎになる
    use = ~sat if zone else np.ones(len(trig), dtype=bool)

    centers = np.linspace(0.0, 1.0, bins)
    half = 1.5 / (bins - 1)
    ox = np.full(bins, np.nan)
    oy = np.full(bins, np.nan)
    count = np.zeros(bins, dtype=int)
    for j, c in enumerate(centers):
        m = (np.abs(trig - c) <= half) & use
        count[j] = m.sum()
        if m.sum() >= 5:
            ox[j] = np.median(x[m]) - bx
            oy[j] = np.median(y[m]) - by
    filled = ~np.isnan(ox)
    if filled.sum() < 4:
        raise ValueError("トリガーを引いた範囲のサンプルが足りません。ゆっくり全域を動かして記録してください")
    ox = np.interp(centers, centers[filled], ox[filled])
    oy = np.interp(centers, centers[filled], oy[filled])

    # 軽い平滑化(3点移動平均)。端と 0 点は保つ
    def smooth(v):
        s = v.copy()
        s[1:-1] = (v[:-2] + v[1:-1] + v[2:]) / 3.0
        s[0] = 0.0
        return s
    ox, oy = smooth(ox), smooth(oy)

    before = np.hypot(x - bx, y - by)
    cx = x - np.interp(trig, centers, ox) - bx
    cy = y - np.interp(trig, centers, oy) - by
    if zone:
        qx, qy = correct_sat(zone, x[sat], y[sat])
        cx[sat] = qx - bx
        cy[sat] = qy - by
    after = np.hypot(cx, cy)
    diag = {
        "baseline": (float(bx), float(by)),
        "samples": int(len(a)),
        "empty_bins": int((~filled).sum()),
        "before_max": float(before.max()),
        "before_rms": float(np.sqrt((before ** 2).mean())),
        "after_max": float(after.max()),
        "after_rms": float(np.sqrt((after ** 2).mean())),
        "off_full": (float(ox[-1]), float(oy[-1])),
        "sat": zone,
    }
    return ox, oy, diag


def is_clipped(a):
    """端で頭打ちしたサンプルか。SteamVR に届く値は半径1の円で頭打ちするが、軸ごとに頭打ちする場合にも備える"""
    return (np.hypot(a[:, 1], a[:, 2]) >= CLIP_R) | (np.abs(a[:, 1]) >= CLIP_AXIS) | (np.abs(a[:, 2]) >= CLIP_AXIS)


def circle_problem(phase, a):
    """circle0 / circle1 の記録が位置依存の確認に使えるか。使えなければ理由、使えれば None。
    a: (N,3) = trigger,x,y。設定画面の録画の合格条件にも使う(解析と同じ条件で判定する)"""
    t = a[:, 0]
    if phase == "circle0":
        good = t < CIRCLE0_MAX_TRIGGER
        what = "トリガーを離したままにできていません"
    else:
        good = t >= CIRCLE1_MIN_TRIGGER
        what = "トリガーを最後まで引き続けられていません"
    # 開始直後と終了間際は人の操作が追いつかないので、全サンプルではなく大半で判定する
    if good.mean() < 0.7 or good.sum() < CIRCLE_MIN_POINTS:
        return what
    if np.hypot(a[good, 1], a[good, 2]).max() < 0.6:
        return "スティックを端まで倒せていません"
    return None


def tilt_check(c0, c1, base, ox, oy, sectors=TILT_SECTORS, zone=None, ring=None):
    """円を描いたときの、トリガー0とトリガー全開の差が方向に依存するか。

    トリガー深さのずれを引いたあとの円が、トリガー0 の円と重なれば、ずれは足し算だけで説明できる。
    重ならなければ、倒し具合や方向でもずれ量が変わっている(=位置依存)。
    方向ごとの平均半径で比べる。サンプルが取れた弧の範囲が記録ごとに違っても影響しにくいため。

    端で頭打ちしたサンプルは、ずれで外へ押し出された分が失われている。そこからずれを引くと
    位置依存が無くても円が内側にへこむので、circle1 は頭打ちしていないサンプルだけを使う。
    circle0 が頭打ちしている向きでは本当の端は「1 以上」としか分からないので、
    補正後の円がそれより内側に落ちた分だけを差として数える(外向きの差はこの記録からは見えない)。

    ring があれば位置依存の追加のずれも引いてから比べる(ドライバーと同じ補正で足りるかの確認になる)。

    戻り値: (最大差, 比べられた方向数, 許容幅, そのうち両側で比べられた方向数)。
    片側だけの比べ方では「位置依存あり」は言えても「無い」とは言えないので、判定は tilt_verdict で両方を見る。
    張り付き中は握り込みの強さが分からないので、デッドゾーンの中央の値を引き、範囲の半分を許容幅にする"""
    centers = np.linspace(0.0, 1.0, len(ox))

    def sector_stats(a, subtract_drift=False):
        """方向ごとの (平均半径, 頭打ちしたサンプルの割合)。サンプルが5点未満の方向は nan"""
        clipped = is_clipped(a)
        x, y = a[:, 1] - base[0], a[:, 2] - base[1]
        if subtract_drift:
            # 先にずれを引いてから方向を分ける。引かないと区切りが動いて、足し算のずれでも差が出てしまう
            # 円を描くときはスティック操作が線の範囲を大きく超えるので、sat_offset ではなく中央の値を引く
            sx = np.interp(a[:, 0], centers, ox)
            sy = np.interp(a[:, 0], centers, oy)
            if zone:
                st = a[:, 0] >= SAT
                sx[st] = zone["mid"] * zone["dx"] - zone["qo"] * zone["dy"]
                sy[st] = zone["mid"] * zone["dy"] + zone["qo"] * zone["dx"]
            x, y = x - sx, y - sy
            if ring:
                # ドライバーはテーブルで引いたあとの生の座標(静止時の中心を引かない)で ring を引く
                rt = np.where(a[:, 0] >= SAT, 1.0, a[:, 0]) if zone else a[:, 0]
                ex, ey = ring_offset(ring, rt, x + base[0], y + base[1])
                x, y = x - ex, y - ey
        r = np.hypot(x, y)
        ang = np.arctan2(y, x)
        sec = ((ang + math.pi) / (2 * math.pi) * sectors).astype(int) % sectors
        mean = np.full(sectors, np.nan)
        frac = np.full(sectors, np.nan)
        for i in range(sectors):
            # 半径 0.6 以下は、録画の始めや終わりにスティックを中心に戻していた区間
            m = (sec == i) & (r > 0.6)
            if m.sum() >= 5:
                mean[i] = r[m].mean()
                frac[i] = clipped[m].mean()
        return mean, frac

    # 開始直後などトリガーが狙いの位置にない区間は使わない
    c0 = c0[c0[:, 0] < CIRCLE0_MAX_TRIGGER]
    c1 = c1[c1[:, 0] >= CIRCLE1_MIN_TRIGGER]
    if len(c0) < CIRCLE_MIN_POINTS or len(c1) < CIRCLE_MIN_POINTS:
        return None
    # circle0 は頭打ちした点も残す。頭打ちしていること自体が「本当の端は 1 以上」という情報になる
    r0, clip0 = sector_stats(c0)
    if (~np.isnan(r0)).sum() < sectors // 2:
        return None  # 円をほとんど描けていない
    r1, _ = sector_stats(c1[~is_clipped(c1)], subtract_drift=True)
    d = r1 - r0
    ok = ~np.isnan(d)
    tol = (zone["hi"] - zone["lo"]) / 2 if zone else 0.0
    if not ok.any():
        return 0.0, 0, float(tol), 0
    # 半分以上が頭打ちしている向きは、circle0 の半径が本当の端の下限でしかないので、内側に落ちた分だけを数える
    lower_bound = np.nan_to_num(clip0) >= 0.5
    dev = np.where(lower_bound, np.maximum(0.0, -d), np.abs(d))
    both = int((ok & ~lower_bound).sum())
    return float(dev[ok].max()) + 0.0, int(ok.sum()), float(tol), both  # + 0.0 で -0.0 を 0.0 にする


# ---------- 位置依存の追加のずれ (ring)。手順4 hold の記録から作る ----------

def segment_hold(a):
    """hold の記録 a (N,3) を、トリガーの1往復ごとの区間に分ける。
    区間の直前・直後のトリガーを離していたときの位置が、その区間の本当の位置。
    戻り値: (使える区間のリスト [{"p": (x,y), "s": (M,3), "rim": bool}], 捨てた区間の数)。
    "s" は張り付く手前のサンプル。張り付き(握り込み)中は、ドライバーが張り付いた瞬間からの動きで引くので使わない"""
    trig = a[:, 0]
    rest = trig < HOLD_REST
    segs, dropped = [], 0
    i, n = 0, len(a)
    prev_end = 0  # 1つ前の往復の終わり。本当の位置は、往復の間の離していた区間の中だけから取る
    while i < n:
        if rest[i]:
            i += 1
            continue
        j = i
        while j < n and not rest[j]:
            j += 1
        k = j  # 次の往復の始まり
        while k < n and rest[k]:
            k += 1
        # 固定の幅で前後を取ると、離していた区間が短いときに前後の往復(押している最中)のサンプルが混ざる
        before, after = a[max(prev_end, i - HOLD_ANCHOR):i], a[j:min(k, j + HOLD_ANCHOR)]
        run = a[i:j]
        prev_end = j
        i = j
        # 録画の始めや終わりで切れた往復、トリガーを引ききっていない往復は使わない
        if len(before) < HOLD_ANCHOR // 2 or len(after) < HOLD_ANCHOR // 2 or run[:, 0].max() < 0.8:
            dropped += 1
            continue
        pb = np.median(before[:, 1:3], axis=0)
        pa = np.median(after[:, 1:3], axis=0)
        p = (pb + pa) / 2
        r = float(np.hypot(*p))
        # 端に押し当てていたか。端では、ずれで外へ押し出された分が頭打ちした値が、そのまま届く値になる
        rim = bool(is_clipped(np.array([[0.0, p[0], p[1]]]))[0])
        # トリガーにつられてスティックが動いた区間と、倒し具合が範囲外の区間は捨てる
        if np.hypot(*(pb - pa)) > (HOLD_MOVE_RIM if rim else HOLD_MOVE) or not (HOLD_R_MIN <= r <= HOLD_R_MAX):
            dropped += 1
            continue
        # 途中まで倒した往復では、ずれで端に頭打ちしたサンプルは使わない。頭打ちした分はずれが小さく見え、
        # それを内側へ比例で伸ばすと引き足りなくなるため。端の往復では頭打ちした値がそのまま届くので使う
        ok = np.ones(len(run), dtype=bool) if rim else ~is_clipped(run)
        unsat = run[:, 0] < SAT
        use = run[unsat & ok]
        if len(use) < unsat.sum() // 2:
            dropped += 1  # 半分以上が頭打ち。この向きは倒しすぎ
            continue
        segs.append({"p": (float(p[0]), float(p[1])), "s": use, "rim": rim})
    return segs, dropped


def segment_holds(parts):
    """手順4の記録のリスト(ファイルごと)をそれぞれ segment_hold して、往復をまとめる。戻り値は segment_hold と同じ形"""
    segs, dropped = [], 0
    for a in parts:
        s, n = segment_hold(a)
        segs += s
        dropped += n
    return segs, dropped


class HoldGuide:
    """手順4を画面で案内する。矢印の向き(GUIDE_DIRS の順)にスティックを端まで倒し、トリガーを1回引き切って戻すと、
    その往復を segment_hold と同じ基準で確かめ、使えれば次の向きへ進む。時間を数える必要はない。
    feed(t, x, y) にサンプルを順に渡す。stage は aim(向きを合わせる)→ pull(引いて戻す)と進む"""

    def __init__(self):
        self.rows = []
        self.index = 0        # いま案内している向きの番号
        self.done = []        # 測れた向き(度)
        self.stage = "aim"
        self.note = ""        # 直前の往復が使えなかった理由
        self._start = 0       # 今の往復の切り出しの始まり(rows の位置)
        self._count = 0       # 条件を満たしたサンプルが続いた数
        self._peak = 0.0      # 今の往復のトリガーの最大

    @property
    def finished(self):
        return self.index >= len(GUIDE_DIRS)

    @property
    def target(self):
        """案内している向き(度)。終わっていれば None"""
        return None if self.finished else GUIDE_DIRS[self.index]

    def _aimed(self, x, y):
        if math.hypot(x, y) < GUIDE_RIM:
            return False
        diff = (math.degrees(math.atan2(y, x)) - self.target + 180) % 360 - 180
        return abs(diff) <= GUIDE_TOL

    def feed(self, t, x, y):
        if self.finished:
            return
        self.rows.append((t, x, y))
        rest = t < HOLD_REST
        if self.stage == "aim":
            # 離したまま、向きを合わせて端に当てた状態が HOLD_ANCHOR サンプル続いたら、引いてよい
            self._count = self._count + 1 if rest and self._aimed(x, y) else 0
            if self._count >= HOLD_ANCHOR:
                self.stage, self._start, self._peak, self._count = "pull", len(self.rows) - HOLD_ANCHOR, 0.0, 0
            return
        # pull
        if rest and self._peak < HOLD_REST:
            # まだ引き始めていない。向きを外したら合わせ直し
            if not self._aimed(x, y):
                self.stage, self._count = "aim", 0
            return
        self._peak = max(self._peak, t)
        self._count = self._count + 1 if rest else 0
        if self._count < HOLD_ANCHOR:
            return
        # 戻して HOLD_ANCHOR サンプル待った。この往復を確かめる
        segs, _ = segment_hold(np.array(self.rows[self._start:]))
        ok = any(abs((math.degrees(math.atan2(sg["p"][1], sg["p"][0])) - self.target + 180) % 360 - 180)
                 <= GUIDE_TOL for sg in segs)
        if ok:
            self.done.append(self.target)
            self.index += 1
            self.note = ""
        elif self._peak < 0.8:
            self.note = "トリガーを最後まで引けていません"
        elif math.hypot(*self.rows[self._start][1:]) < CLIP_R:
            self.note = "端まで押し当ててください(手前で止めると、引いたときのずれで頭打ちして使えません)"
        else:
            self.note = "引いている間にスティックが動いたか、端から離れました"
        self.stage, self._count = "aim", 0

    def message(self):
        if self.finished:
            return "8方向とも測れました"
        arrow = GUIDE_ARROWS[self.index]
        head = f"{arrow} {self.index + 1}/{len(GUIDE_DIRS)}: "
        if self.stage == "aim":
            body = f"{arrow} の向きにスティックを端まで倒して当てる(トリガーは離す)"
        else:
            body = "そのままトリガーを最後まで引いて握り込み、離す"
        return head + body + (f"(やり直し: {self.note})" if self.note else "")


def ring_offset(ring, t, px, py):
    """位置 (px,py)・トリガー t での追加のずれ(compensate.hpp の ring_offset と同じ)"""
    t, px, py = (np.asarray(v, dtype=float) for v in (t, px, py))
    if ring is None:
        return np.zeros_like(px), np.zeros_like(py)
    gx, gy = np.asarray(ring["x"]), np.asarray(ring["y"])  # (dirs, bins)
    dirs, bins = gx.shape
    r = np.hypot(px, py)
    w = np.minimum(r, 1.0) / ring["r"]
    pos = np.mod(np.arctan2(py, px), 2 * math.pi) / (2 * math.pi) * dirs
    i = np.floor(pos).astype(int) % dirs
    j = (i + 1) % dirs
    f = pos - np.floor(pos)
    tp = np.clip(t, 0, 1) * (bins - 1)
    k = np.minimum(np.floor(tp).astype(int), bins - 2)
    u = tp - k

    def row(g, d):
        return g[d, k] + (g[d, k + 1] - g[d, k]) * u
    ex = w * (row(gx, i) * (1 - f) + row(gx, j) * f)
    ey = w * (row(gy, i) * (1 - f) + row(gy, j) * f)
    return ex, ey


def _seg_extra(s, ox, oy, centers, R):
    """区間のサンプルごとの追加のずれ e = q - p を、半径 R での量にそろえたもの。戻り値 (t, e: 複素数で x + iy, w)。
    そろえる前の量は e * w"""
    a = s["s"]
    qx = a[:, 1] - np.interp(a[:, 0], centers, ox)
    qy = a[:, 2] - np.interp(a[:, 0], centers, oy)
    w = np.maximum(np.minimum(np.hypot(qx, qy), 1.0) / R, 1e-3)
    return a[:, 0], ((qx - s["p"][0]) + 1j * (qy - s["p"][1])) / w, w


def _shape_from_segs(segs, ox, oy, centers, R):
    """中心ではほとんどずれず形が決まらないとき、手順4の往復からずれの形 s(t)(引き切りで 1)を作る。
    往復ごとに、トリガー深さ別の中央値を引き切りの向きに射影して引き切りの量で割り、往復の間で中央値を取る"""
    bins = len(centers)
    half = 1.5 / (bins - 1)
    shapes = []
    for s in segs:
        if len(s["s"]) < 10:
            continue
        t, e, w = _seg_extra(s, ox, oy, centers, R)
        c = np.full(bins, np.nan, dtype=complex)
        for k, ct in enumerate(centers):
            m = np.abs(t - ct) <= half
            if m.sum() >= 3:
                c[k] = np.median(e[m].real) + 1j * np.median(e[m].imag)
        ok = ~np.isnan(c)
        if ok.sum() < 4 or not ok[-3:].any():
            continue
        c = np.interp(centers, centers[ok], c[ok].real) + 1j * np.interp(centers, centers[ok], c[ok].imag)
        g = c[-1]
        if abs(g) < SHAPE_MIN:
            continue
        shapes.append((c * np.conj(g)).real / abs(g) ** 2)
    if not shapes:
        return centers.copy()  # 手がかりが無ければ、トリガーに比例するとみなす
    out = np.median(np.array(shapes), axis=0)
    out[0] = 0.0
    return out


def _clip_unit(z):
    """半径1の円で頭打ちさせる(SteamVR / コントローラーと同じ)。z は x + iy"""
    r = np.abs(z)
    return np.where(r > 1, z / np.maximum(r, 1e-9), z)


def _extra(zg, p, cc, b):
    """端に押し当てた本当の位置 p で、全体のずれが cc(t) + zg b(t) のとき、テーブル(cc)で引いたあとに残る追加のずれ。
    cc は中心のずれ、b はそれを伸ばして回す元の曲線(ふつうは cc と同じ)。
    頭打ちしなければちょうど zg b(t)。外へ押し出された分は頭打ちするので、その分は小さくなる"""
    return _clip_unit(p + cc + zg * b) - cc - p


def _fit_gain(e, b, rim=None, iters=12):
    """追加のずれ e(サンプルごと)に合う zg を求める。まず e / b の中央値(頭打ちしなければこれで答え)。
    端の往復なら rim = (p, cc) を渡す。頭打ちを入れた _extra で少しずつ直し、外れたサンプルは重みを下げる"""
    z = complex(np.median((e / b).real), np.median((e / b).imag))
    if rim is None:
        return z
    p, cc = rim
    for _ in range(iters):
        r = e - _extra(z, p, cc, b)
        h = 1e-4
        jr = (_extra(z + h, p, cc, b) - _extra(z, p, cc, b)) / h
        ji = (_extra(z + 1j * h, p, cc, b) - _extra(z, p, cc, b)) / h
        w = 1 / np.maximum(1.0, np.abs(r) / 0.02)
        J = np.stack([np.r_[jr.real, jr.imag], np.r_[ji.real, ji.imag]], axis=1)
        W = np.r_[w, w]
        rv = np.r_[r.real, r.imag]
        A = J.T @ (J * W[:, None]) + 1e-4 * np.eye(2)  # 頭打ちで決まらない向きは動かさない
        d = np.linalg.solve(A, J.T @ (W * rv))
        z += complex(d[0], d[1])
        if abs(complex(d[0], d[1])) < 1e-5:
            break
    return z


def fit_ring(segs, ox, oy, dirs=RING_DIRS):
    """hold の区間から ring を作る。戻り値: (ring か None, 説明)。
    トリガーの磁石から漏れる磁場は、スティックをどこに倒してもトリガーと一緒に同じように強くなる。
    倒した位置で変わるのは、センサーがそれを拾う強さと向きだけ。なので位置 d での追加のずれを、
    中心のずれの曲線 c(t) を向きごとに伸ばして回したもの e_d(t) = z_d * c(t) とみなす
    (x + iy の複素数で書くと、z_d の大きさが倍率、偏角が回転)。往復ごとに測るのは z_d の2つの数だけで、
    c(t) が大きい(半分以上引いた)サンプルから決めるので、引く速さや途中の揺れに左右されにくい。
    端では外へ押し出された分が頭打ちするので、その頭打ちも入れて合わせ、ring の行にも頭打ちしたあとの量を書く。
    中心でほとんどずれないときは、c(t) の代わりに往復から作った形 s(t) を使う(z_d が引き切りの追加のずれになる)。
    e = q - p は「テーブルで引いたあとの位置 q」と「本当の位置 p」の差。ドライバーは q の向きと |q| で引くので
    (w = min(|q|,1)/R)、e を w で割って半径 R での量にそろえる。方向は周期補間で dirs 方向に並べる"""
    if not segs:
        return None, "使える往復がありません"
    bins = len(ox)
    check_bins(bins)
    centers = np.linspace(0.0, 1.0, bins)
    R = float(np.median([math.hypot(*s["p"]) for s in segs]))
    center = np.asarray(ox, dtype=float) + 1j * np.asarray(oy, dtype=float)
    base = center.copy()
    base[0] = 0.0
    if abs(base[-1]) < SHAPE_MIN:
        base = _shape_from_segs(segs, ox, oy, centers, R).astype(complex)
    # 端に押し当てた往復が多ければ、頭打ちも入れて合わせ、行にも頭打ちしたあとの量を書く。
    # 途中まで倒した往復では頭打ちしたサンプルを使っていないので入れない(ドライバーは倒し具合に比例させて引くので、
    # 途中の位置の行に頭打ちの分を入れると、もっと内側では要らない分まで引く)
    rim_mode = np.mean([s["rim"] for s in segs]) >= 0.5
    full = abs(base[-1])
    gains = []  # (向きの角度, z)
    for s in segs:
        if len(s["s"]) < 10:
            continue
        t, e, w = _seg_extra(s, ox, oy, centers, R)
        c = np.interp(t, centers, base.real) + 1j * np.interp(t, centers, base.imag)
        cc = np.interp(t, centers, center.real) + 1j * np.interp(t, centers, center.imag)
        m = np.abs(c) >= SHAPE_USE * full
        if m.sum() < 5:
            continue  # 半分も引けていない往復
        deg = math.degrees(math.atan2(s["p"][1], s["p"][0])) % 360
        if rim_mode and s["rim"]:
            # 頭打ちは、そろえる前の量で起きる
            gains.append((deg, _fit_gain((e * w)[m], c[m], (complex(*s["p"]), cc[m]))))
        else:
            gains.append((deg, _fit_gain(e[m], c[m])))
    # HOLD_SAME_DIR 度以内の往復は同じ向きとしてまとめる(同じ向きで何度か往復したとき)
    gains.sort(key=lambda c: c[0])
    groups = []
    for g in gains:
        if groups and g[0] - groups[-1][-1][0] <= HOLD_SAME_DIR:
            groups[-1].append(g)
        else:
            groups.append([g])
    if len(groups) > 1 and groups[0][0][0] + 360 - groups[-1][-1][0] <= HOLD_SAME_DIR:
        groups[0] = [(g[0] - 360, g[1]) for g in groups.pop()] + groups[0]  # 0° をまたぐ組
    if len(groups) < 3:
        return None, f"測れた向きが {len(groups)} つしかありません(3つ以上の向きで記録してください)"
    ang = np.array([np.mean([g[0] for g in grp]) % 360 for grp in groups])
    z = np.array([complex(np.median([g[1].real for g in grp]), np.median([g[1].imag for g in grp]))
                  for grp in groups])
    order = np.argsort(ang)
    ang, z = ang[order], z[order]
    if np.diff(np.r_[ang, ang[0] + 360]).max() > 180:
        return None, "測れた向きが片側に寄っています(反対側の向きでも記録してください)"
    out = np.arange(dirs) * 360 / dirs
    zo = np.interp(out, ang, z.real, period=360) + 1j * np.interp(out, ang, z.imag, period=360)
    if rim_mode:
        po = R * np.exp(1j * np.radians(out))
        e = _extra(zo[:, None], po[:, None], center[None, :], base[None, :])  # (dirs, bins)。頭打ちした分まで入る
        # ドライバーは w = min(|q|,1)/R を掛けて引くので、その分を割っておく(q = p + e)
        e = e / np.maximum(np.minimum(np.abs(po[:, None] + e), 1.0) / R, 1e-3)
    else:
        e = np.outer(zo, base)
    ring = {"r": R, "x": e.real.tolist(), "y": e.imag.tolist(), "dirs_measured": len(groups),
            "max": float(np.abs(e).max())}
    return ring, f"{len(groups)} 方向・{len(gains)} 往復から作りました"


def ring_residual(segs, ox, oy, ring):
    """hold の記録で、テーブルだけ / ring も使ったときの、本当の位置からの差の最大値"""
    bins = len(ox)
    centers = np.linspace(0.0, 1.0, bins)
    before = after = 0.0
    for s in segs:
        a = s["s"]
        if not len(a):
            continue
        qx = a[:, 1] - np.interp(a[:, 0], centers, ox)
        qy = a[:, 2] - np.interp(a[:, 0], centers, oy)
        ex, ey = ring_offset(ring, a[:, 0], qx, qy)
        before = max(before, float(np.hypot(qx - s["p"][0], qy - s["p"][1]).max()))
        after = max(after, float(np.hypot(qx - ex - s["p"][0], qy - ey - s["p"][1]).max()))
    return before, after


def detect_deadzone(arrays):
    """記録 (N,3) の並びから、コントローラー側の中心のデッドゾーンの半径を見つける。無ければ 0。
    ちょうど 0 の値が十分にあり、0 でない値が全部 dz 以上(0 と dz のあいだが空)ならデッドゾーンがある"""
    a = np.concatenate([np.asarray(v, dtype=float) for v in arrays if len(v)]) if arrays else np.zeros((0, 3))
    if not len(a):
        return 0.0
    r = np.hypot(a[:, 1], a[:, 2])
    zero = r <= DRIFT_ZERO
    nz = r[~zero]
    if zero.sum() < DZ_ZEROS_MIN or not len(nz):
        return 0.0
    m = float(nz.min())
    # 上限より大きい「最小」は、デッドゾーンではなく端の円などで中心を通らなかっただけ
    if m < DZ_DETECT_MIN or m > DZ_MAX or (nz <= m + DZ_EDGE_WIDTH).sum() < DZ_EDGE_MIN:
        return 0.0
    # 記録は小数5桁。境目ちょうどの値も 0 にしないよう、少し内側に取る
    return math.floor(m * 1000) / 1000


def clip_unit(z):
    """半径1の円で頭打ちさせる。z は x + iy(配列でも数でもよい)"""
    z = np.asarray(z, dtype=complex)
    r = np.abs(z)
    return np.where(r > 1, z / np.maximum(r, 1e-12), z)


def invert_drift(dz, d, obs):
    """生の値 obs と、そのときの全体のずれ d(どちらも x + iy)から、本当の位置を推定する
    (デッドゾーンをかけ直す前。compensate.hpp の invert_drift と同じ)。
    - obs が 0: 本当の位置 + d はデッドゾーンの円の中。その中で一番中心に近い位置を取る
    - 端の近く: 外へ押し出された分は頭打ちで消えている。生の値の半径を、端で「本当の位置も端」になるよう伸ばす。
      DRIFT_RIM_START より内側は伸ばさないので、途中まで倒した位置はそのまま引くだけ"""
    r = abs(obs)
    if r <= DRIFT_ZERO:
        m = abs(d)
        return 0j if m <= dz else -d * ((m - dz) / m)
    u = obs / r
    rr = min(r, 1.0)
    if rr > DRIFT_RIM_START:
        ud = (u.conjugate() * d).real
        s = max(1.0, ud + math.sqrt(max(ud * ud - abs(d) ** 2 + 1.0, 0.0)))
        rr += (s - 1.0) * (rr - DRIFT_RIM_START) / (1.0 - DRIFT_RIM_START)
    return rr * u - d


def finish_drift(dz, v):
    """推定した本当の位置に、元のスティックと同じデッドゾーンをかけ直し、半径1と [-1,1] に収める"""
    r = abs(v)
    if r < dz:
        return 0.0, 0.0
    if r > 1:
        v = v / r
    return float(np.clip(v.real, -1, 1)), float(np.clip(v.imag, -1, 1))


class DriftState:
    """dz / drift_* 行の補正を1サンプルずつ行う(compensate.hpp の correct_drift と SatState と同じ)。
    drift: {"dz", "x", "y", "ring"}(ring は ring_offset に渡せる形か None)、zone: 握り込みの sat か None"""

    def __init__(self, drift, zone=None):
        self.dz = float(drift["dz"])
        self.D = np.asarray(drift["x"], dtype=float) + 1j * np.asarray(drift["y"], dtype=float)
        self.c = np.linspace(0.0, 1.0, len(self.D))
        self.ring, self.zone = drift.get("ring"), zone
        self.active, self.a, self.s = False, 0j, 0.0

    def curve(self, t):
        t = min(max(t, 0.0), 1.0)
        return complex(np.interp(t, self.c, self.D.real), np.interp(t, self.c, self.D.imag))

    def step(self, t, x, y):
        obs = complex(x, y)
        d = self.curve(t)
        z = self.zone
        if z:
            if t >= SAT and not self.active:
                # 張り付いた瞬間の位置を「デッドゾーンと頭打ちの前」の値で覚える。生の値が 0 でも、
                # そこからの握り込みの動きを正しく測れるように
                self.active, self.s = True, 0.0
                self.a = invert_drift(self.dz, d, obs) + d
            elif t < SAT_EXIT:
                self.active = False
            if self.active:
                vx, vy = squeeze_dir(z, x, y)
                n = math.hypot(vx, vy)
                if n > 1e-6:
                    if abs(obs) > DRIFT_ZERO:  # 0 のあいだは見えないので、前の量のまま
                        p = ((x - self.a.real) * vx + (y - self.a.imag) * vy) / n
                        self.s = min(max(p, 0.0), n)
                    d += complex(vx, vy) / n * self.s
        else:
            self.active = False
        v = invert_drift(self.dz, d, obs)
        if self.ring is not None:
            ex, ey = ring_offset(self.ring, t, v.real, v.imag)
            v = invert_drift(self.dz, d + complex(float(ex), float(ey)), obs)
        return finish_drift(self.dz, v)


def _hat_basis(t, K):
    """区分線形の基底 (N,K)。節点は 1/K, 2/K, ..., 1、t=0 では 0"""
    pos = np.clip(np.asarray(t, dtype=float), 0, 1) * K
    B = np.zeros((len(pos), K))
    i = np.minimum(np.floor(pos).astype(int), K - 1)  # pos は区間 [i, i+1] にある
    f = pos - i
    lo = i - 1  # 節点 i(t = i/K)の列。i=0 は原点(固定の 0)
    m = lo >= 0
    B[np.where(m)[0], lo[m]] += 1 - f[m]
    B[np.arange(len(pos)), i] += f
    return B


def _group_dirs(segs):
    """手順4の往復を向きでまとめる(HOLD_SAME_DIR 度以内は同じ向き)。戻り値: (往復ごとの組の番号, 組ごとの角度)"""
    if not segs:
        return [], []
    ang = [math.degrees(math.atan2(s["p"][1], s["p"][0])) % 360 for s in segs]
    order = sorted(range(len(segs)), key=lambda i: ang[i])
    groups = []
    for i in order:
        if groups and ang[i] - ang[groups[-1][-1]] <= HOLD_SAME_DIR:
            groups[-1].append(i)
        else:
            groups.append([i])
    if len(groups) > 1 and ang[groups[0][0]] + 360 - ang[groups[-1][-1]] <= HOLD_SAME_DIR:
        groups[0] = groups.pop() + groups[0]  # 0° をまたぐ組
    gid = [0] * len(segs)
    centers = []
    for g, members in enumerate(groups):
        for i in members:
            gid[i] = g
        # 平均の向き(0° をまたいでも正しく取れるよう、単位ベクトルで平均する)
        v = sum(complex(math.cos(math.radians(ang[i])), math.sin(math.radians(ang[i]))) for i in members)
        centers.append(math.degrees(math.atan2(v.imag, v.real)) % 360)
    return gid, centers


def _interp_gains(ang, g, out_deg):
    """向き ang(度)の倍率 g を、out_deg の向きへ周期的に補間する。DRIFT_GAP より空いた所には倍率 1 を置く"""
    pts = sorted(zip(ang, g))
    if not pts:
        return np.ones(len(out_deg), dtype=complex)
    a = [p[0] for p in pts]
    v = [p[1] for p in pts]
    fa, fv = [], []
    for k in range(len(a)):
        fa.append(a[k])
        fv.append(v[k])
        nxt = a[(k + 1) % len(a)] + (360 if k + 1 == len(a) else 0)
        if nxt - a[k] > DRIFT_GAP:
            # 空いた所の両側から DRIFT_GAP/2 の位置で 1 に戻す
            fa += [a[k] + DRIFT_GAP / 2, nxt - DRIFT_GAP / 2]
            fv += [1 + 0j, 1 + 0j]
    fa = np.array(fa) % 360
    fv = np.array(fv)
    o = np.argsort(fa)
    fa, fv = fa[o], fv[o]
    return np.interp(out_deg, fa, fv.real, period=360) + 1j * np.interp(out_deg, fa, fv.imag, period=360)


def fit_drift(pull, segs, baseline, dz, bins=33, dirs=RING_DIRS):
    """本当のずれの曲線 D(t) と、手順4の向きごとの倍率 g(複素数: 大きさが倍率、偏角が回転)を同時に合わせる。
    - 中心で引いた記録(張り付く手前): 生の値 = 頭打ち(静止時の中心 + D(t))。ただし生の値が 0(デッドゾーンの中)なら
      「|中心 + D(t)| <= dz」という条件だけを使う(はみ出た分だけを誤差にする)
    - 手順4の往復: 生の値 = 頭打ち(本当の位置 p + g·D(t))。端で外へ押し出された分は頭打ちで消える
    D は節点 DRIFT_KNOTS 個の区分線形。なめらかさと「g は 1 に近い」を弱く入れて、記録で決まらない所を落ち着かせる。
    戻り値: {"dz", "x", "y"(bins 個), "ring"(ring_offset の形か None), "gains": [(度, g)], "nfev"}"""
    check_bins(bins)
    K = DRIFT_KNOTS
    b0 = complex(*baseline)
    pull = np.asarray(pull, dtype=float)
    pull = pull[pull[:, 0] < SAT]
    gid, gang = _group_dirs(segs)
    G = len(gang)
    T = [pull[:, 0]]
    O = [pull[:, 1] + 1j * pull[:, 2]]
    P = [np.full(len(pull), b0)]
    GI = [np.full(len(pull), -1)]
    for s, g in zip(segs, gid):
        a = s["s"]
        T.append(a[:, 0])
        O.append(a[:, 1] + 1j * a[:, 2])
        P.append(np.full(len(a), complex(*s["p"])))
        GI.append(np.full(len(a), g))
    T, O, P, GI = (np.concatenate(v) for v in (T, O, P, GI))
    B = _hat_basis(T, K)
    cen = GI < 0
    zero = cen & (np.abs(O) <= DRIFT_ZERO) & (dz > 0)
    knots = np.arange(1, K + 1) / K

    # 初期値: 中心の記録で、ほとんど 0 でない区間はその中央値。ほかは 0
    z0 = np.zeros(K, dtype=complex)
    for k, tk in enumerate(knots):
        m = cen & (np.abs(T - tk) <= 0.5 / K)
        if m.sum() >= 5 and (~zero[m]).mean() >= 0.9:
            z0[k] = np.median(O[m][~zero[m]].real) + 1j * np.median(O[m][~zero[m]].imag) - b0
    x = np.r_[z0.real, z0.imag, np.ones(G), np.zeros(G)]

    def unpack(x):
        return x[:K] + 1j * x[K:2 * K], x[2 * K:2 * K + G] + 1j * x[2 * K + G:]

    def data_res(x):
        z, g = unpack(x)
        D = B @ z
        gain = np.where(GI >= 0, g[np.maximum(GI, 0)] if G else 1, 1)
        q = P + gain * D
        r = clip_unit(q) - O
        mq = np.abs(q)
        hinge = np.maximum(mq - dz, 0) * q / np.maximum(mq, 1e-12)
        return np.where(zero, hinge, r)

    zz = np.r_[0j, np.zeros(K, dtype=complex)]

    def all_res(x, w):
        z, g = unpack(x)
        zz[1:] = z
        sm = math.sqrt(DRIFT_SMOOTH) * (zz[:-2] - 2 * zz[1:-1] + zz[2:])
        # 倍率の違いを、それで変わるずれの量で測る(サンプル DRIFT_GAIN_REG 個分の重み)
        gr = math.sqrt(DRIFT_GAIN_REG) * (g - 1) * max(float(np.abs(z).max()), 0.02)
        r = data_res(x) * w
        return np.r_[r.real, r.imag, sm.real, sm.imag, gr.real, gr.imag]

    w = np.ones(len(T))
    mu = 1e-3
    cost = float((all_res(x, w) ** 2).sum())
    nfev = 0
    for it in range(60):
        r0 = all_res(x, w)
        J = np.empty((len(r0), len(x)))
        for j in range(len(x)):
            xx = x.copy()
            xx[j] += 1e-6
            J[:, j] = (all_res(xx, w) - r0) / 1e-6
        nfev += len(x) + 1
        A, gvec = J.T @ J, J.T @ r0
        improved = False
        for _ in range(8):
            dx = np.linalg.solve(A + mu * np.diag(np.diag(A) + 1e-9), -gvec)
            c1 = float((all_res(x + dx, w) ** 2).sum())
            if c1 <= cost:
                x, cost, mu, improved = x + dx, c1, max(mu / 3, 1e-9), True
                break
            mu *= 10
        if it >= 4:
            # 外れたサンプル(指が滑った・記録の乱れ)の重みを下げる
            a = np.abs(data_res(x))
            w = 1 / np.sqrt(np.maximum(1, a / DRIFT_HUBER))
            cost = float((all_res(x, w) ** 2).sum())
        if not improved or np.abs(dx).max() < 1e-8:
            if it >= 6:
                break
    z, g = unpack(x)
    c = np.linspace(0, 1, bins)
    D = _hat_basis(c, K) @ z
    out = {"dz": float(dz), "x": D.real.tolist(), "y": D.imag.tolist(), "ring": None,
           "gains": list(zip(gang, g.tolist())), "nfev": nfev}
    if G and np.abs(g - 1).max() * np.abs(D).max() >= RING_MIN:
        R = float(np.median([math.hypot(*s["p"]) for s in segs]))
        go = _interp_gains(gang, g, np.arange(dirs) * 360 / dirs)
        e = np.outer(go - 1, D)  # 向きごとの追加のずれ (dirs, bins)。ドライバーは w = min(|v|,1)/R を掛ける
        out["ring"] = {"r": R, "x": e.real.tolist(), "y": e.imag.tolist(), "max": float(np.abs(e).max())}
    return out


def drift_residual(drift, pull, segs, baseline):
    """新しい補正をかけたあとの残り。中心で引いた記録(張り付く手前)は静止時の中心から、手順4は本当の位置からの差。
    戻り値: (中心の max, 手順4 の中央値, 手順4 の max)。無い分は None"""
    def run(a):
        st = DriftState(drift)  # 張り付く手前だけなので、握り込みは入れない
        return np.array([complex(*st.step(*row)) for row in a])
    pull = np.asarray(pull, dtype=float)
    pull = pull[pull[:, 0] < SAT]
    cmax = float(np.abs(run(pull) - complex(*baseline)).max()) if len(pull) else None
    errs = [np.abs(run(s["s"]) - complex(*s["p"])) for s in segs if len(s["s"])]
    if not errs:
        return cmax, None, None
    e = np.concatenate(errs)
    return cmax, float(np.median(e)), float(e.max())


def drift_cv(pull, segs, baseline, dz, bins=33):
    """往復を1つずつ抜いて fit_drift し、抜いた往復の本当の位置からの差を、向きごとの倍率なし / ありで測る。
    戻り値: (なしの中央値, ありの中央値)。往復が足りなければ None"""
    if len(segs) < DRIFT_RING_CV_MIN:
        return None
    errs = {False: [], True: []}
    for i, s in enumerate(segs):
        if not len(s["s"]):
            continue
        g = fit_drift(pull, segs[:i] + segs[i + 1:], baseline, dz, bins)
        p = complex(*s["p"])
        for use in (False, True):
            st = DriftState({**g, "ring": g["ring"] if use else None})
            errs[use].append(np.abs(np.array([complex(*st.step(*row)) for row in s["s"]]) - p))
    if not errs[False]:
        return None
    return float(np.median(np.concatenate(errs[False]))), float(np.median(np.concatenate(errs[True])))


def choose_drift(pull, segs, baseline, dz, bins=33):
    """fit_drift して、向きごとの倍率を書くかを交差検証で決める。戻り値の "cv" に (なし, あり) の誤差の中央値"""
    g = fit_drift(pull, segs, baseline, dz, bins)
    g["cv"] = None
    g["ring_fitted"] = g["ring"]
    if g["ring"]:
        cv = drift_cv(pull, segs, baseline, dz, bins)
        g["cv"] = cv
        if cv is None or not (cv[1] < cv[0] * DRIFT_RING_CV_GAIN and cv[0] - cv[1] >= DRIFT_RING_CV_ABS):
            g["ring"] = None
    return g


def process_hand(data, hand, bins=33, allow_ring=True, holds=None):
    """1つの手のテーブルを作る。戻り値: (off_x, off_y, 診断, 位置依存の確認結果)。
    位置依存の確認結果は None(円の記録なし/足りない) か tilt_check の戻り値。
    holds: 手順4の記録をファイルごとに分けたリスト(load_many の戻り値)。None なら data の hold を1つの記録として使う"""
    a = data.get((hand, "pull"))
    if a is None:
        raise ValueError("pull の記録がありません")
    ox, oy, d = fit_hand(a, bins)
    # 手順4があれば位置依存の追加のずれを作る。d["ring"] は table.txt に書くときだけ値が入る
    d["ring"], d["hold"] = None, None
    if holds is None:
        holds = [data[(hand, "hold")]] if (hand, "hold") in data else []
    segs = []
    if holds:
        segs, dropped = segment_holds(holds)
        ring, note = fit_ring(segs, ox, oy)
        before, after = ring_residual(segs, ox, oy, ring) if ring else (None, None)
        d["hold"] = {"segments": len(segs), "dropped": dropped, "files": len(holds), "note": note, "ring": ring,
                     "before": before, "after": after, "skipped": False}
        if ring and ring["max"] >= RING_MIN:
            # allow_ring=False(動いているドライバーが ring を読めない)なら書かない。書くと古いドライバーはテーブルごと捨てる
            if allow_ring:
                d["ring"] = ring
            else:
                d["hold"]["skipped"] = True
        if d["ring"] and d["sat"]:
            bx, by = d["baseline"]
            d["sat"]["reach"] = sat_reach(d["sat"], bx, by, ring=d["ring"])
    c0, c1 = data.get((hand, "circle0")), data.get((hand, "circle1"))
    tilt = None
    if c0 is not None and c1 is not None:
        tilt = tilt_check(c0, c1, d["baseline"], ox, oy, zone=d["sat"], ring=d["ring"])
    # デッドゾーンと頭打ちを入れた補正(dz / drift_* 行)。上の off / sat / ring 行は、これを読めないドライバー向けに残す。
    # 張り付き中の握り込みは、新しい補正でも sat 行の向きと幅を使う
    d["dz"] = detect_deadzone([v for (hh, _), v in data.items() if hh == hand])
    drift = choose_drift(a, segs, d["baseline"], d["dz"], bins)
    drift["residual"] = drift_residual(drift, a, segs, d["baseline"])
    d["drift_fit"] = drift
    # allow_ring=False(知らない行を読み飛ばせない、ring より前のドライバー)なら書かない
    d["drift"] = drift if allow_ring else None
    return ox, oy, d, tilt


def tilt_ok(dev, tol=0.0):
    """位置依存が小さいか。tol: 握り込みの強さが記録中に変わった分として許す幅(tilt_check の3つ目)"""
    return dev < 0.03 + tol


def tilt_decided(dev, sectors, tol, both):
    """位置依存の有無を言えるか。差が大きければ片側の比べ方でも「あり」と言えるが、
    「小さい」と言うには両側で比べられた方向が TILT_MIN_BOTH 以上要る"""
    return sectors > 0 and (not tilt_ok(dev, tol) or both >= TILT_MIN_BOTH)


def tilt_verdict(dev, sectors, tol, both):
    """tilt_check の戻り値をそのまま受け取る"""
    if not tilt_decided(dev, sectors, tol, both):
        return ("円が端で頭打ちしていて一部の向きしか確認できず、位置依存は判定できません"
                "(倒しきらない位置での測定が要ります)")
    return ("位置依存は小さい。このテーブルで足ります" if tilt_ok(dev, tol) else
            "位置依存あり。倒し具合でもずれ量が変わるので、補正は完全には効きません")


def read_existing(path):
    """既存の table.txt から hand ごとのテキストブロックを取り出す(別の手を上書きしないため)"""
    blocks = {}
    if not os.path.exists(path):
        return blocks
    cur = None
    with open(path, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s.startswith("hand "):
                cur = s.split()[1]
                blocks[cur] = []
            if cur and s and not s.startswith("#"):
                blocks[cur].append(line.rstrip("\n"))
    return blocks


def check_finite_block(ox, oy, zone=None, ring=None, drift=None):
    """書く値がすべて有限か。NaN を書くと、ドライバーはテーブル全体を読めない"""
    vals = [np.asarray(ox, dtype=float), np.asarray(oy, dtype=float)]
    if zone:
        vals.append(np.array([zone[k] for k in ("dx", "dy", "c", "lo", "hi", "qo", "mid")], dtype=float))
        vals.append(np.asarray(zone["reach"], dtype=float))
    if ring:
        vals += [np.array([ring["r"]], dtype=float), np.asarray(ring["x"], dtype=float), np.asarray(ring["y"], dtype=float)]
    if drift:
        vals += [np.array([drift["dz"]], dtype=float), np.asarray(drift["x"], dtype=float),
                 np.asarray(drift["y"], dtype=float)]
        if drift["ring"]:
            g = drift["ring"]
            vals += [np.array([g["r"]], dtype=float), np.asarray(g["x"], dtype=float), np.asarray(g["y"], dtype=float)]
    if not all(np.isfinite(v).all() for v in vals):
        raise ValueError("テーブルに NaN / Inf が入りました。記録を確かめて、測定し直してください")


def fmt_block(hand, ox, oy, zone=None, ring=None, drift=None):
    check_finite_block(ox, oy, zone, ring, drift)
    n = len(ox)
    out = [f"hand {hand}", f"bins {n}",
           "off_x " + " ".join(f"{v:.5f}" for v in ox),
           "off_y " + " ".join(f"{v:.5f}" for v in oy)]
    if zone:
        out.append("sat " + " ".join(f"{zone[k]:.5f}" for k in ("dx", "dy", "c", "lo", "hi", "qo", "mid")))
        out.append("reach " + " ".join(f"{v:.4f}" for v in zone["reach"]))
    if ring:
        out.append(f"ring {ring['r']:.4f} {len(ring['x'])}")
        out.append("ring_x " + " ".join(f"{v:.5f}" for row in ring["x"] for v in row))
        out.append("ring_y " + " ".join(f"{v:.5f}" for row in ring["y"] for v in row))
    if drift:
        if len(drift["x"]) != n or len(drift["y"]) != n:
            raise ValueError("drift の要素数が bins と違います")
        out.append(f"dz {drift['dz']:.4f}")
        out.append("drift_x " + " ".join(f"{v:.5f}" for v in drift["x"]))
        out.append("drift_y " + " ".join(f"{v:.5f}" for v in drift["y"]))
        g = drift["ring"]
        if g:
            out.append(f"drift_ring {g['r']:.4f} {len(g['x'])}")
            out.append("drift_ring_x " + " ".join(f"{v:.5f}" for row in g["x"] for v in row))
            out.append("drift_ring_y " + " ".join(f"{v:.5f}" for row in g["y"] for v in row))
    return out


RING_KEYS = ("ring", "ring_x", "ring_y")
# デッドゾーンと頭打ちを入れた補正の行。ring より前のドライバーは知らない行があるとテーブル全体を読めないので、ring と一緒に外す
DRIFT_KEYS = ("dz", "drift_x", "drift_y", "drift_ring", "drift_ring_x", "drift_ring_y")


def strip_ring(block):
    """ブロックから、ring より前のドライバーが読めない行(ring 行と dz / drift_* 行)を外す。外したら True も返す"""
    kept = [line for line in block if line.split()[0] not in RING_KEYS + DRIFT_KEYS]
    return kept, len(kept) != len(block)


def write_blocks(path, blocks):
    lines = ["# triggercrosstalkfix table v1 (fit.py で生成)"]
    for hand in ("left", "right"):
        if hand in blocks:
            lines += blocks[hand]
    with atomic_writer(path) as f:  # ドライバーが書き途中を読まないよう、置き換えは一度に行う
        f.write("\n".join(lines) + "\n")


def apply_hand(csv_path, table_path, hand, bins=33, allow_ring=True):
    """samples.csv から hand のテーブルを作り、table_path にその手の分だけ書く(他の手は保つ)。
    allow_ring=False(動いているドライバーが ring を読めない)なら、位置依存の分(ring 行)と dz / drift_* 行は書かない。
    そのときは反対の手の既存のブロックからもそれらの行を外す。古いドライバーは知らない行が1つでもあるとファイル全体を
    読めず、両手とも補正が止まるため。外した手は d["ring_stripped"] に入る"""
    data = load(csv_path)
    ox, oy, d, tilt = process_hand(data, hand, bins, allow_ring)
    d["ring_stripped"] = []
    # 読んでから置き換えるまでをロックする。しないと、同時に保存した別のプロセスの反対の手を消す
    with file_lock(table_path):
        blocks = read_existing(table_path)
        blocks[hand] = fmt_block(hand, ox, oy, d["sat"], d["ring"], d["drift"])
        if not allow_ring:
            for h in list(blocks):
                blocks[h], stripped = strip_ring(blocks[h])
                if stripped and h != hand:
                    d["ring_stripped"].append(h)
        write_blocks(table_path, blocks)
    return ox, oy, d, tilt


def print_drift(d):
    """デッドゾーンと頭打ちを入れた補正(新しいドライバーが使う)の説明を出す"""
    g = d["drift_fit"]
    D = np.asarray(g["x"]) + 1j * np.asarray(g["y"])
    print("  [新しい補正] デッドゾーンと端の頭打ちを入れて、本当の位置を逆に解く(ドライバー版 4 以降)")
    if d["dz"] > 0:
        print(f"    コントローラー側の中心のデッドゾーン: 半径 {d['dz']:.3f}(この中のずれは 0 として届くので、手順4の記録で補います)")
    else:
        print("    コントローラー側の中心のデッドゾーン: 見つかりません")
    mid = D[len(D) // 2]
    print(f"    本当のずれ: トリガー半分 ({mid.real:+.3f},{mid.imag:+.3f})  全開 ({D[-1].real:+.3f},{D[-1].imag:+.3f})")
    if g["gains"]:
        txt = " ".join(f"{a:.0f}°:{abs(v):.2f}/{math.degrees(np.angle(v)):+.0f}°" for a, v in g["gains"])
        print(f"    向きごとの倍率/回転: {txt}")
    if g["ring_fitted"]:
        cv = g["cv"]
        how = ("往復が足りず確かめられないので書きません" if cv is None else
               f"往復を1つずつ抜いて確かめた誤差 倍率なし {cv[0]:.4f} / あり {cv[1]:.4f} → "
               + ("書きます" if g["ring"] else "減らないので書きません"))
        print(f"    位置依存の追加のずれ: 最大 {g['ring_fitted']['max']:.4f}(半径 {g['ring_fitted']['r']:.2f})。{how}")
    cmax, hmed, hmax = g["residual"]
    msg = f"    補正後の残り: 中心で引いたとき max={cmax:.4f}"
    if hmed is not None:
        msg += f"  手順4 中央値={hmed:.4f} max={hmax:.4f}"
    print(msg)
    if d["drift"] is None:
        print("    (動いているドライバーが古いので、この行は書きません)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    # 既定は設定フォルダ。ドライバーはそこの table.txt しか読まないので、カレントフォルダに書いても効かない
    ap.add_argument("--csv", action="append", default=None,
                    help="記録(既定: 設定フォルダの samples.csv)。何回でも指定でき、別の日の記録などをまとめて使う")
    ap.add_argument("--out", default=None, help="テーブルの書き先(既定: 設定フォルダの table.txt)")
    ap.add_argument("--bins", type=int, default=33)
    args = ap.parse_args()
    if not BINS_MIN <= args.bins <= BINS_MAX:
        ap.error(f"--bins は {BINS_MIN}〜{BINS_MAX}")
    if args.csv is None or args.out is None:
        cfg = config_dir()
        args.csv = args.csv or [str(cfg / "samples.csv")]
        args.out = args.out or str(cfg / "table.txt")

    try:
        data, holds = load_many(args.csv)
    except ValueError as e:
        sys.exit(f"記録を読めません: {e}")
    missing = [p for p in args.csv if not os.path.exists(p)]
    if missing and len(args.csv) > 1:
        # 1つだけのときは下の「空か、見つかりません」で止まる。まとめるときに1つ欠けても気づけるように
        sys.exit(f"記録が見つかりません: {', '.join(missing)}")
    hands = sorted({h for h, _ in data if h in ("left", "right")})
    if not hands:
        sys.exit(f"{', '.join(args.csv)} が空か、見つかりません")
    if len(args.csv) > 1:
        print(f"{len(args.csv)} つの記録をまとめて使います")

    blocks = {}  # 今回作った手だけ。書く直前に既存のファイルと合わせる
    for hand in hands:
        try:
            ox, oy, d, tilt = process_hand(data, hand, args.bins, holds=holds.get(hand, []))
            block = fmt_block(hand, ox, oy, d["sat"], d["ring"], d["drift"])
        except ValueError as e:
            print(f"[{hand}] 作れませんでした: {e}")
            continue
        print(f"[{hand}] {d['samples']} サンプル")
        print(f"  静止時の中心: x={d['baseline'][0]:+.4f} y={d['baseline'][1]:+.4f} (これは補正しません)")
        print(f"  トリガー全開(張り付く手前)のずれ量: x={d['off_full'][0]:+.4f} y={d['off_full'][1]:+.4f}")
        z = d["sat"]
        if z:
            print(f"  握り込みのデッドゾーン: 向き=({z['dx']:+.3f},{z['dy']:+.3f}) 範囲 {z['lo']:.4f}〜{z['hi']:.4f}"
                  f" 中央値 {z['mid']:.4f} 横ずれ {z['qo']:+.4f} ({z['samples']} サンプル)")
            print(f"  一番強く握り込んだときに届く範囲: 最小 {min(z['reach']):.3f}(これが 1.0 になるよう外周を引き伸ばします)")
        else:
            print(f"  張り付き(トリガー1.0)のサンプルが {SAT_MIN} 未満のため、握り込みのデッドゾーンは作りません")
        print(f"  ずれの大きさ  補正前 max={d['before_max']:.4f} rms={d['before_rms']:.4f}"
              f"  → 補正後 max={d['after_max']:.4f} rms={d['after_rms']:.4f}")
        if d["empty_bins"]:
            print(f"  注意: サンプルが無い区間が {d['empty_bins']} 点あり補間しました")
        if (hand, "circle0") in data and (hand, "circle1") in data:
            if tilt is None:
                print("  円の記録が足りず、位置依存の確認はできませんでした")
            else:
                print(f"  位置依存の確認: 方向ごとのずれ量の差 max={tilt[0]:.4f}"
                      f" (比べられた {tilt[1]} 方向、うち両側 {tilt[3]}) → {tilt_verdict(*tilt)}")
        hd = d["hold"]
        if hd:
            files = f"({hd['files']} つの記録から)" if hd["files"] > 1 else ""
            print(f"  手順4(倒したままトリガー){files}: 使えた往復 {hd['segments']}、捨てた往復 {hd['dropped']}。{hd['note']}")
            if hd["ring"]:
                state = "テーブルに書きます" if d["ring"] else f"{RING_MIN} 未満なので書きません"
                print(f"  位置依存の追加のずれ: 最大 {hd['ring']['max']:.4f}(半径 {hd['ring']['r']:.2f})→ {state}")
                print(f"  倒した位置での残り  テーブルだけ max={hd['before']:.4f} → 位置依存の分も引くと max={hd['after']:.4f}")
        print_drift(d)
        blocks[hand] = block

    if not blocks:
        # 見出しだけのテーブルで、前に作った有効なテーブルを消さない
        sys.exit(f"どの手のテーブルも作れなかったので、{args.out} は変えません")
    # 読んでから置き換えるまでをロックする。フィットの最中に設定画面が保存した反対の手を消さないよう、既存の分は直前に読む
    with file_lock(args.out):
        merged = read_existing(args.out)
        merged.update(blocks)
        write_blocks(args.out, merged)
    print(f"{args.out} を書きました")
    failed = [h for h in hands if h not in blocks]
    if failed:
        print(f"作れなかった手 ({', '.join(failed)}) は前のテーブルのままです")
        sys.exit(2)


if __name__ == "__main__":
    main()
