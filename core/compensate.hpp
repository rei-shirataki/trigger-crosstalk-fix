// triggercrosstalkfix: トリガー深さに応じたスティック補正のコア(ヘッダのみ・依存なし)
//
// テーブル形式 (table.txt):
//   # コメント
//   hand left
//   bins 33
//   off_x 0.000 0.001 ...   (bins 個)
//   off_y 0.000 0.000 ...
//   sat 0.79 0.61 0.000 0.020 0.140 -0.004 0.08   (省略可。dx dy c lo hi qo [mid])
//   reach 0.98 0.95 ...                         (省略可。sat があるときの方向ごとの届く範囲)
//   ring 0.55 8                                 (省略可。位置依存の追加のずれ。半径 R と方向の数 A)
//   ring_x ...  (A×bins 個。方向 a のトリガー i が a*bins+i 番目)
//   ring_y ...
//   dz 0.100                                    (省略可。以下はデッドゾーンと頭打ちを入れた補正。ドライバー版 4 以降)
//   drift_x ...   drift_y ...                   (bins 個。本当のずれの曲線)
//   drift_ring 1.0 8   drift_ring_x ...  drift_ring_y ...   (省略可。ring と同じ形で、drift_* に対する位置依存)
//   hand right
//   ...
//
// off_x[i] は トリガー i/(bins-1) のときにスティックへ上乗せされるずれ量。
// 補正は「生の値 - ずれ量」を線形補間で行い、[-1, 1] に丸める。
//
// sat はトリガーが 1.0 に張り付いたあとの握り込み(軋み)によるずれ。トリガーの値はもう変わらないので
// テーブルでは引けない。ずれは向き (dx,dy) の線の上だけを動くので、その線に沿った細長いデッドゾーンで消す:
//   p = (x,y)·(dx,dy) - c        c は静止時の中心を同じ向きに射影した値
//   s = p (lo <= p <= hi)          記録した握り込みの範囲に入る分は全部ずれとみなす
//   補正後 = (x,y) - s·(dx,dy) - qo·(-dy,dx)    qo は線が中心から横にずれている分
// 範囲の外では s を lo / hi から mid(握り込みの中央値)へ kSatBlend かけて寄せる。
// clamp のままだと、ずれと逆向き(例: 右上)に倒すと引く量が lo で止まって全く補正されず、
// ずれと同じ向き(左下)では生の値が 1.0 で頭打ちなのに hi まで引いてしまい、どちらも端まで届かない。
// 大きく倒したときの握り込みの強さは分からないので、平均的な値を引く。値は連続で跳ばない。
// (この「状態を持たない方式」は、correct_xy に SatState を渡さないときだけ使う。ドライバーは下の方式を使う)
//
// 張り付いた瞬間の位置を覚える方式(SatState を渡すとき。ドライバーはこちら):
// 倒したまま握り込むと、ずれの量と向きが倒した位置で変わり、端では外向きの分が頭打ちで消えて縁に沿う向きだけが残る。
// 上の方式はどの位置でも中心で測った量を引くので、トリガーが 1.0 になった瞬間(まだ握り込んでいない)に
// 補正後の値が跳び、端では引きすぎる。そこで、張り付いた瞬間の生の値 a を覚えておき、
// そこから握り込みの向き v に動いた分だけを引く:
//   s = clamp((x,y) - a を v に射影した量, 0, |v|)    引いたあとはトリガー 1.0 のテーブルと ring で補正する
// v は sat の向き (dx,dy) に、幅 (hi-lo)·kSqueezeSpan を掛けたもの。端の外では外向きの成分を除く(squeeze_dir)。
// 覚えた位置は、トリガーが kSatExit 未満に戻るまで保つ(1.0 と 254/255 の間でちらついても覚え直さない)。
// 実際に動いた以上は引かず、張り付いた瞬間に値が跳ばない。握り込みの向きにわざと倒した分も |v| までは消える
// (中心のデッドゾーンと同じ制約)。
//
// reach[i] は、記録した範囲で一番強く握り込んでも、角度 2πi/n の向きにどこまで届くか(fit.py が計算)。
// 倒し具合 kRimStart より外側を、その向きの reach が 1.0 になるよう引き伸ばし、どの向きでも端まで届くようにする。
// 内側は変えないので、細かい操作の感度は変わらない。
//
// ring は倒した位置でずれ量が変わる分(fit.py が手順4 hold の記録から作る)。
// テーブルで引いたあとの位置 p の向きと、トリガー深さで追加のずれ E を引く:
//   補正後 = p - w·E(t, p の向き)    w = min(|p|, 1)/R
// 方向は周期的に線形補間し、半径は中心(テーブルだけで合う)からの距離に比例させる。測るのは半径 R だけなので、
// R より外も同じ比例で伸ばす。R で止めると、ずれが倒した量に比例する場合に端で取り残しが出る。
// 1 で止めるのは、それより外の生の値は頭打ちしていて、伸ばしても意味がないため。
// 張り付き中は、デッドゾーンで戻した位置に対してトリガー 1.0 の E を引く。
// テーブルで引く前の生の位置で引かないのは、中心で握り込んだだけのずれ(最大 0.5 近く)を「倒した」と取り違えるため。
//
// drift_x / drift_y があれば、上の off / sat の引き算・reach・ring は使わず、次の補正をする(correct_drift)。
// コントローラーは、中心から半径 dz 未満の値を 0 にしてから(拡大し直さない)送ってくることがあり、送る値は半径1で頭打ちする:
//   生の値 = 頭打ち(デッドゾーン(本当の位置 v + ずれ d))
// そのため「生の値 - ずれ」では、中心では生の値が 0 の間も引いてしまい(逆向きに動く)、倒した位置ではデッドゾーンに
// 隠れていた分を引き足りず、端では頭打ちで消えた外向きのずれまで引く(端まで届かない)。そこで v を逆に解く(invert_drift):
//   - 生の値が 0: v + d はデッドゾーンの円の中。その中で一番中心に近い v を取る
//   - 生の値の半径が kDriftRimStart より外: 外へ押し出された分は頭打ちで消えている。端に当たっているとき v も端にあるよう、
//     生の値の半径を端に向けて伸ばしてから引く(内側は伸ばさない。値は連続で跳ばない)
//   - それ以外: v = 生の値 - d
// 最後に、元のスティックと同じデッドゾーン dz をかけ直し、半径1に収める。d は drift_* をトリガー深さで補間したもの。
// drift_ring があれば、一度解いた v の向きと |v| で ring と同じように追加のずれを足して、もう一度解く。
// 張り付き中の握り込みは sat 行の向きと幅で、張り付いた瞬間からの動きを引く(上と同じ)。ただし覚える位置は、
// 生の値ではなく「デッドゾーンと頭打ちの前」の推定値(v + d)。生の値が 0 の間は、引く量を前の値のまま保つ。
//
// 未知のキーの行は読み飛ばす。新しい fit.py が書いた行で、古いドライバーがテーブル全体を捨てないようにするため。
// 知っているキーの行は厳しく読む。数として読めない語・余った語・NaN / Inf・桁外れの値が1つでもあれば、
// テーブル全体を失敗にする(ドライバーは前に読めたテーブルを使い続ける)。宣言した手には bins / off_x / off_y が要る。
//
// 入力(トリガー・スティック)が NaN / Inf のときは補正せず素通しする。NaN が添字の計算に入ると未定義動作になるため。
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <locale>
#include <sstream>
#include <string>
#include <vector>

namespace tcf {

// トリガーがこの値以上なら張り付きとみなす。Quest のトリガーは 1/255 刻みで、引き切ると 1.0 ちょうどになる
constexpr float kSatTrigger = 0.9995f;
constexpr float kSatBlend = 0.25f;  // デッドゾーンの外で mid に寄せきるまでの幅
constexpr float kRimStart = 0.5f;   // これより外側だけを引き伸ばす
constexpr float kSatExit = 0.98f;       // 覚えた位置を捨てるトリガーの値(張り付きから戻ったとき)
constexpr float kSqueezeSpan = 1.5f;    // 引ける最大量 = 中心で測った握り込みの幅 × これ(端では握り込みのずれが大きいことがある)
constexpr float kSqueezeRimEdge = 0.9f; // これより外で、握り込みの向きから外向きの成分を除き始める
constexpr float kSqueezeRimFull = 0.97f;  // これより外では外向きの成分を全部除く(端で頭打ちしている)
// テーブルに書ける値の絶対値の上限。スティックは [-1,1] なので、ずれ量がこれを超えるのは壊れたファイル
constexpr float kMaxAbsValue = 2.0f;
constexpr float kDriftZero = 1e-6f;     // 生の値の半径がこれ以下ならデッドゾーンの中
constexpr float kDriftRimStart = 0.9f;  // 生の値の半径がこれより外で、端で頭打ちして消えた分を足していく
constexpr float kMaxDeadzone = 0.3f;    // dz 行の上限

struct SatZone {
  bool valid = false;
  float dx = 0, dy = 0, c = 0, lo = 0, hi = 0, qo = 0, mid = 0;
  std::vector<float> reach;
};

// 線上の位置 p に対して引く量(上の説明の s)
inline float sat_shift(const SatZone& z, float p) {
  if (p < z.lo) return z.lo + (z.mid - z.lo) * std::min(1.0f, (z.lo - p) / kSatBlend);
  if (p > z.hi) return z.hi + (z.mid - z.hi) * std::min(1.0f, (p - z.hi) / kSatBlend);
  return p;
}

// 外周の引き伸ばし。reach が無ければ何もしない
inline void stretch_rim(const std::vector<float>& reach, float* x, float* y) {
  if (reach.size() < 4 || !std::isfinite(*x) || !std::isfinite(*y)) return;
  const float r = std::hypot(*x, *y);
  if (r <= kRimStart) return;
  const float two_pi = 6.28318530718f;
  float a = std::atan2(*y, *x);
  if (a < 0) a += two_pi;
  const float pos = a / two_pi * static_cast<float>(reach.size());
  const size_t i = static_cast<size_t>(pos) % reach.size();
  const size_t j = (i + 1) % reach.size();
  const float f = pos - std::floor(pos);
  const float lim = reach[i] + (reach[j] - reach[i]) * f;
  if (lim >= 1.0f || lim <= kRimStart) return;
  const float r2 = std::min(1.0f, kRimStart + (r - kRimStart) * (1.0f - kRimStart) / (lim - kRimStart));
  *x *= r2 / r;
  *y *= r2 / r;
}

struct Ring {
  float r = 0;
  size_t dirs = 0;
  std::vector<float> x, y;  // dirs × bins
  bool valid(size_t bins) const { return r > 0 && dirs >= 3 && x.size() == dirs * bins && y.size() == dirs * bins; }
};

struct HandTable {
  std::vector<float> off_x;
  std::vector<float> off_y;
  SatZone sat;
  Ring ring;
  // デッドゾーンと頭打ちを入れた補正(dz / drift_* 行)。drift_x が空なら使わない
  float dz = 0;
  std::vector<float> drift_x, drift_y;
  Ring dring;
  bool valid() const { return off_x.size() >= 2 && off_x.size() == off_y.size(); }
  bool has_drift() const { return !drift_x.empty() && drift_x.size() == off_x.size() && drift_y.size() == off_x.size(); }
};

struct Tables {
  HandTable left;
  HandTable right;
};

inline float clampf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

// トリガー t(0..1) でのずれ量を線形補間で返す。v から n 個を等間隔の表として読む。
// t が NaN なら 0 とみなす(clampf は NaN をそのまま返し、下の整数への変換が未定義動作になる)
inline float lookup_n(const float* v, size_t n, float t) {
  if (n < 2) return 0.0f;
  t = t > 0.0f ? clampf(t, 0.0f, 1.0f) : 0.0f;
  const float pos = t * static_cast<float>(n - 1);
  size_t i = static_cast<size_t>(pos);
  if (i >= n - 1) return v[n - 1];
  const float f = pos - static_cast<float>(i);
  return v[i] + (v[i + 1] - v[i]) * f;
}

inline float lookup(const std::vector<float>& off, float t) { return lookup_n(off.data(), off.size(), t); }

// 位置 (px,py)・トリガー t での ring の追加のずれ。ring が無ければ 0
inline void ring_offset(const Ring& g, size_t bins, float t, float px, float py, float* ex, float* ey) {
  *ex = *ey = 0;
  if (!g.valid(bins) || !std::isfinite(px) || !std::isfinite(py)) return;
  const float r = std::hypot(px, py);
  if (r <= 0) return;
  const float w = std::min(r, 1.0f) / g.r;
  const float two_pi = 6.28318530718f;
  float a = std::atan2(py, px);
  if (a < 0) a += two_pi;
  const float pos = a / two_pi * static_cast<float>(g.dirs);
  const size_t i = static_cast<size_t>(pos) % g.dirs;
  const size_t j = (i + 1) % g.dirs;
  const float f = pos - std::floor(pos);
  // ドライバーでは入力のたびに呼ばれるので、行を切り出したコピーは作らない
  auto row = [&](const std::vector<float>& v, size_t d) { return lookup_n(v.data() + d * bins, bins, t); };
  *ex = w * (row(g.x, i) * (1 - f) + row(g.x, j) * f);
  *ey = w * (row(g.y, i) * (1 - f) + row(g.y, j) * f);
}

// 1軸分の補正。テーブルが無効か、入力が NaN / Inf なら何もしない
inline float correct_axis(const std::vector<float>& off, float trigger, float raw) {
  if (off.size() < 2 || !std::isfinite(trigger) || !std::isfinite(raw)) return raw;
  return clampf(raw - lookup(off, trigger), -1.0f, 1.0f);
}

// 張り付いた瞬間の位置を覚える方式の状態。スティックごとに1つ持つ
struct SatState {
  bool active = false;
  float ax = 0, ay = 0;  // 張り付いた瞬間の生の値(drift_* の補正では、デッドゾーンと頭打ちの前の推定値)
  float s = 0;           // drift_* の補正で、いま引いている握り込みの量(生の値が 0 の間は保つ)
};

// 位置 (x,y) で握り込みによってずれる向きと、その向きに引ける最大量を、1つのベクトル (vx,vy) で返す。
// 端に押し当てているとき、外向きの成分は頭打ちして見えないので除く(縁に沿う成分だけが残る)
inline void squeeze_dir(const SatZone& z, float x, float y, float* vx, float* vy) {
  const float span = std::max(z.hi - z.lo, 0.0f) * kSqueezeSpan;
  *vx = z.dx * span;
  *vy = z.dy * span;
  const float r = std::hypot(x, y);
  if (r <= kSqueezeRimEdge) return;
  const float ux = x / r, uy = y / r;
  const float out = *vx * ux + *vy * uy;
  if (out <= 0) return;
  const float k = std::min(1.0f, (r - kSqueezeRimEdge) / (kSqueezeRimFull - kSqueezeRimEdge));
  *vx -= k * out * ux;
  *vy -= k * out * uy;
}

// 生の値 (x,y) と全体のずれ (dx,dy) から、本当の位置 (vx,vy) を推定する(デッドゾーンをかけ直す前。冒頭の説明)
inline void invert_drift(float dz, float dx, float dy, float x, float y, float* vx, float* vy) {
  const float r = std::hypot(x, y);
  if (r <= kDriftZero) {
    const float m = std::hypot(dx, dy);
    if (m <= dz) {
      *vx = *vy = 0;
    } else {
      const float k = (m - dz) / m;
      *vx = -dx * k;
      *vy = -dy * k;
    }
    return;
  }
  const float ux = x / r, uy = y / r;
  float rr = std::min(r, 1.0f);
  if (rr > kDriftRimStart) {
    const float ud = ux * dx + uy * dy;
    const float disc = ud * ud - (dx * dx + dy * dy) + 1.0f;
    const float s = std::max(1.0f, ud + std::sqrt(std::max(disc, 0.0f)));
    rr += (s - 1.0f) * (rr - kDriftRimStart) / (1.0f - kDriftRimStart);
  }
  *vx = rr * ux - dx;
  *vy = rr * uy - dy;
}

// デッドゾーン dz をかけ直し、半径1と [-1,1] に収める
inline void finish_drift(float dz, float vx, float vy, float* ox, float* oy) {
  const float r = std::hypot(vx, vy);
  if (r < dz) {
    *ox = *oy = 0;
    return;
  }
  if (r > 1.0f) {
    vx /= r;
    vy /= r;
  }
  *ox = clampf(vx, -1.0f, 1.0f);
  *oy = clampf(vy, -1.0f, 1.0f);
}

// drift_* 行の補正(冒頭の説明)。t.has_drift() で、入力が有限のときだけ呼ぶ。st が nullptr なら握り込みは扱わない
inline void correct_drift(const HandTable& t, float trigger, float x, float y, float* ox, float* oy, SatState* st) {
  const size_t bins = t.drift_x.size();
  float dx = lookup(t.drift_x, trigger), dy = lookup(t.drift_y, trigger);
  if (st) {
    if (!t.sat.valid) {
      st->active = false;
    } else {
      if (trigger >= kSatTrigger && !st->active) {
        float vx, vy;
        invert_drift(t.dz, dx, dy, x, y, &vx, &vy);
        st->active = true;
        st->ax = vx + dx;
        st->ay = vy + dy;
        st->s = 0;
      } else if (trigger < kSatExit) {
        st->active = false;
      }
      if (st->active) {
        float qx, qy;
        squeeze_dir(t.sat, x, y, &qx, &qy);
        const float n = std::hypot(qx, qy);
        if (n > 1e-6f) {
          if (std::hypot(x, y) > kDriftZero) {  // 0 の間は見えないので、前の量のまま
            const float p = ((x - st->ax) * qx + (y - st->ay) * qy) / n;
            st->s = clampf(p, 0.0f, n);
          }
          dx += st->s * qx / n;
          dy += st->s * qy / n;
        }
      }
    }
  }
  float vx, vy;
  invert_drift(t.dz, dx, dy, x, y, &vx, &vy);
  if (t.dring.valid(bins)) {
    float ex, ey;
    ring_offset(t.dring, bins, trigger, vx, vy, &ex, &ey);
    invert_drift(t.dz, dx + ex, dy + ey, x, y, &vx, &vy);
  }
  finish_drift(t.dz, vx, vy, ox, oy);
}

// 2軸まとめての補正。
// st を渡すと(ドライバー): 張り付いた瞬間の位置を覚えて、そこから握り込みの向きに動いた分を引いてからテーブルで補正する。
// st が nullptr なら(状態を持たない方式): 張り付き中で sat があればデッドゾーン、それ以外はテーブル。
// テーブルが無効か、入力のどれかが NaN / Inf なら素通し(st の状態も変えない)
inline void correct_xy(const HandTable& t, float trigger, float x, float y, float* ox, float* oy,
                       SatState* st = nullptr) {
  if (!t.valid() || !std::isfinite(trigger) || !std::isfinite(x) || !std::isfinite(y)) {
    *ox = x;
    *oy = y;
    return;
  }
  if (t.has_drift()) {
    correct_drift(t, trigger, x, y, ox, oy, st);
    return;
  }
  float sx, sy, ex, ey;
  const size_t bins = t.off_x.size();
  if (st) {
    if (!t.sat.valid) {
      st->active = false;
    } else if (trigger >= kSatTrigger && !st->active) {
      st->active = true;
      st->ax = x;
      st->ay = y;
    } else if (trigger < kSatExit) {
      st->active = false;
    }
    if (st->active) {
      float vx, vy;
      squeeze_dir(t.sat, x, y, &vx, &vy);
      const float n = std::hypot(vx, vy);
      if (n > 1e-6f) {
        const float p = ((x - st->ax) * vx + (y - st->ay) * vy) / n;
        const float s = clampf(p, 0.0f, n);
        x -= s * vx / n;
        y -= s * vy / n;
      }
    }
    sx = lookup(t.off_x, trigger);
    sy = lookup(t.off_y, trigger);
  } else if (t.sat.valid && trigger >= kSatTrigger) {
    const SatZone& z = t.sat;
    const float s = sat_shift(z, x * z.dx + y * z.dy - z.c);
    float cx = x - (s * z.dx - z.qo * z.dy);
    float cy = y - (s * z.dy + z.qo * z.dx);
    ring_offset(t.ring, bins, 1.0f, cx, cy, &ex, &ey);
    cx -= ex;
    cy -= ey;
    stretch_rim(z.reach, &cx, &cy);
    *ox = clampf(cx, -1.0f, 1.0f);
    *oy = clampf(cy, -1.0f, 1.0f);
    return;
  } else {
    sx = lookup(t.off_x, trigger);
    sy = lookup(t.off_y, trigger);
  }
  ring_offset(t.ring, bins, trigger, x - sx, y - sy, &ex, &ey);
  *ox = clampf(x - sx - ex, -1.0f, 1.0f);
  *oy = clampf(y - sy - ey, -1.0f, 1.0f);
}

// 1語を有限の数として読む。"0.1abc" のような余りのある語、NaN / Inf、float に収まらない値は受け付けない。
// 小数点の書き方がプロセスのロケールで変わらないよう classic で読む
inline bool parse_float(const std::string& tok, float* out) {
  std::istringstream s(tok);
  s.imbue(std::locale::classic());
  float v = 0;
  if (!(s >> v) || s.peek() != std::char_traits<char>::eof() || !std::isfinite(v)) return false;
  *out = v;
  return true;
}

inline bool parse_long(const std::string& tok, long* out) {
  std::istringstream s(tok);
  s.imbue(std::locale::classic());
  long v = 0;
  if (!(s >> v) || s.peek() != std::char_traits<char>::eof()) return false;
  *out = v;
  return true;
}

// 行の残りの語をすべて数として読む。数でない語が1つでもあれば false
inline bool parse_floats(std::istringstream& ls, std::vector<float>& v) {
  std::string tok;
  float x;
  while (ls >> tok) {
    if (!parse_float(tok, &x)) return false;
    v.push_back(x);
  }
  return true;
}

inline bool all_within(const std::vector<float>& v, float lim) {
  for (float x : v)
    if (!(std::fabs(x) <= lim)) return false;
  return true;
}

// テキストからテーブルを読む。失敗したら false とエラー文(out は変えない)
inline bool parse_tables(const std::string& text, Tables& out, std::string* err = nullptr) {
  Tables t;
  HandTable* cur = nullptr;
  size_t expected_bins = 0;
  bool seen[2] = {false, false};
  std::istringstream in(text);
  std::string line;
  int lineno = 0;
  auto fail = [&](const std::string& m) {
    if (err) *err = "line " + std::to_string(lineno) + ": " + m;
    return false;
  };
  auto hand_name = [&](const HandTable* h) { return std::string(h == &t.left ? "left" : "right"); };
  // 宣言した手のブロックがそろっているか。そろっていない手は、無いものとして扱わずに全体を失敗にする
  // (片方の手だけ書き途中のファイルで、前のテーブルを捨てないように)
  auto finish_hand = [&]() {
    if (!cur) return true;
    if (expected_bins == 0) return fail(hand_name(cur) + " に bins が無い");
    if (cur->off_x.size() != expected_bins || cur->off_y.size() != expected_bins)
      return fail(hand_name(cur) + " の off_x / off_y が無いか、要素数が bins と違う");
    return true;
  };
  // 行の残りに語が無いか(既知のキーで、決まった数より多く書かれていたら壊れたファイル)
  auto rest_empty = [](std::istringstream& ls) {
    std::string extra;
    return !(ls >> extra);
  };
  while (std::getline(in, line)) {
    ++lineno;
    const size_t hash = line.find('#');
    if (hash != std::string::npos) line.erase(hash);
    std::istringstream ls(line);
    std::string key;
    if (!(ls >> key)) continue;
    if (key == "hand") {
      if (!finish_hand()) return false;
      std::string which;
      ls >> which;
      if (which == "left") cur = &t.left;
      else if (which == "right") cur = &t.right;
      else return fail("hand は left か right");
      if (!rest_empty(ls)) return fail("hand の後ろに余計な語がある");
      bool& s = seen[cur == &t.left ? 0 : 1];
      if (s) return fail("hand " + which + " が2回ある");
      s = true;
      expected_bins = 0;
    } else if (key == "bins") {
      if (!cur) return fail("bins の前に hand が必要");
      std::string tok;
      long n = 0;
      if (!(ls >> tok) || !parse_long(tok, &n) || !rest_empty(ls)) return fail("bins は整数1つ");
      if (n < 2 || n > 1024) return fail("bins は 2..1024");
      if (expected_bins != 0 && expected_bins != static_cast<size_t>(n)) return fail("bins が2回あり、値が違う");
      expected_bins = static_cast<size_t>(n);
    } else if (key == "off_x" || key == "off_y") {
      if (!cur) return fail("off の前に hand が必要");
      if (expected_bins == 0) return fail("off の前に bins が必要");
      std::vector<float> v;
      if (!parse_floats(ls, v)) return fail(key + " に数でない語がある(NaN / Inf も不可)");
      if (v.size() != expected_bins) return fail(key + " の要素数が bins と違う");
      if (!all_within(v, kMaxAbsValue)) return fail(key + " の値が範囲外");
      (key == "off_x" ? cur->off_x : cur->off_y) = std::move(v);
    } else if (key == "sat") {
      if (!cur) return fail("sat の前に hand が必要");
      std::vector<float> v;
      if (!parse_floats(ls, v) || (v.size() != 6 && v.size() != 7)) return fail("sat は dx dy c lo hi qo [mid]");
      if (!all_within(v, kMaxAbsValue)) return fail("sat の値が範囲外");
      SatZone z;
      z.dx = v[0], z.dy = v[1], z.c = v[2], z.lo = v[3], z.hi = v[4], z.qo = v[5];
      // 向きは単位ベクトル(fit.py は小数5桁で書くので、その丸めの分は許す)
      if (std::fabs(std::hypot(z.dx, z.dy) - 1.0f) > 0.01f) return fail("sat の向き (dx,dy) の長さが 1 でない");
      if (z.lo > z.hi) return fail("sat の lo が hi より大きい");
      z.mid = v.size() == 7 ? v[6] : (z.lo + z.hi) / 2;  // mid が無い古い形式
      z.mid = clampf(z.mid, z.lo, z.hi);
      z.reach = cur->sat.reach;  // reach が先に書かれていても失わない
      z.valid = true;
      cur->sat = z;
    } else if (key == "reach") {
      if (!cur) return fail("reach の前に hand が必要");
      std::vector<float> v;
      if (!parse_floats(ls, v)) return fail("reach に数でない語がある(NaN / Inf も不可)");
      if (v.size() < 4 || v.size() > 1024) return fail("reach は4〜1024個");
      for (float q : v)
        if (!(q > 0.0f && q <= kMaxAbsValue)) return fail("reach は正の数");
      cur->sat.reach = std::move(v);
    } else if (key == "ring") {
      if (!cur) return fail("ring の前に hand が必要");
      std::string rt, nt;
      float r = 0;
      long n = 0;
      if (!(ls >> rt >> nt) || !parse_float(rt, &r) || !parse_long(nt, &n) || !rest_empty(ls) || !(r > 0) ||
          r > kMaxAbsValue || n < 3 || n > 360)
        return fail("ring は 半径(>0) 方向数(3..360)");
      cur->ring.r = r;
      cur->ring.dirs = static_cast<size_t>(n);
    } else if (key == "ring_x" || key == "ring_y" || key == "drift_ring_x" || key == "drift_ring_y") {
      if (!cur) return fail(key + " の前に hand が必要");
      std::vector<float> v;
      if (!parse_floats(ls, v)) return fail(key + " に数でない語がある(NaN / Inf も不可)");
      if (!all_within(v, kMaxAbsValue)) return fail(key + " の値が範囲外");
      Ring& g = key[0] == 'd' ? cur->dring : cur->ring;
      (key.back() == 'x' ? g.x : g.y) = std::move(v);
    } else if (key == "drift_ring") {
      if (!cur) return fail("drift_ring の前に hand が必要");
      std::string rt, nt;
      float r = 0;
      long n = 0;
      if (!(ls >> rt >> nt) || !parse_float(rt, &r) || !parse_long(nt, &n) || !rest_empty(ls) || !(r > 0) ||
          r > kMaxAbsValue || n < 3 || n > 360)
        return fail("drift_ring は 半径(>0) 方向数(3..360)");
      cur->dring.r = r;
      cur->dring.dirs = static_cast<size_t>(n);
    } else if (key == "drift_x" || key == "drift_y") {
      if (!cur) return fail(key + " の前に hand が必要");
      std::vector<float> v;
      if (!parse_floats(ls, v)) return fail(key + " に数でない語がある(NaN / Inf も不可)");
      if (!all_within(v, kMaxAbsValue)) return fail(key + " の値が範囲外");
      (key == "drift_x" ? cur->drift_x : cur->drift_y) = std::move(v);
    } else if (key == "dz") {
      if (!cur) return fail("dz の前に hand が必要");
      std::string tok;
      float v = 0;
      if (!(ls >> tok) || !parse_float(tok, &v) || !rest_empty(ls) || !(v >= 0.0f) || v > kMaxDeadzone)
        return fail("dz は 0〜0.3 の数1つ");
      cur->dz = v;
    }
    // それ以外の未知のキーは読み飛ばす(冒頭の説明)
  }
  ++lineno;  // 最後の手の不足は「ファイルの終わり」で報告する
  if (!finish_hand()) return false;
  // ring は行の順番によらず、そろってから要素数を確かめる。合わなければ ring だけでなく全体を失敗にする
  for (HandTable* h : {&t.left, &t.right}) {
    const Ring& g = h->ring;
    if ((g.dirs || !g.x.empty() || !g.y.empty()) && !g.valid(h->off_x.size())) {
      if (err) *err = hand_name(h) + " の ring の要素数が 方向数×bins と違う";
      return false;
    }
    // drift_* は、どれか1行でもあれば drift_x / drift_y がそろって bins 個要る(片方だけで別の補正にならないよう)
    const bool any_drift = !h->drift_x.empty() || !h->drift_y.empty() || h->dz != 0 || h->dring.dirs ||
                           !h->dring.x.empty() || !h->dring.y.empty();
    if (any_drift && !h->has_drift()) {
      if (err) *err = hand_name(h) + " の drift_x / drift_y が無いか、要素数が bins と違う";
      return false;
    }
    const Ring& dg = h->dring;
    if ((dg.dirs || !dg.x.empty() || !dg.y.empty()) && !dg.valid(h->off_x.size())) {
      if (err) *err = hand_name(h) + " の drift_ring の要素数が 方向数×bins と違う";
      return false;
    }
  }
  out = std::move(t);
  return true;
}

}  // namespace tcf
