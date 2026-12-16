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
// 未知のキーの行は読み飛ばす。新しい fit.py が書いた行で、古いドライバーがテーブル全体を捨てないようにするため。
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <sstream>
#include <string>
#include <vector>

namespace tcf {

// トリガーがこの値以上なら張り付きとみなす。Quest のトリガーは 1/255 刻みで、引き切ると 1.0 ちょうどになる
constexpr float kSatTrigger = 0.9995f;
constexpr float kSatBlend = 0.25f;  // デッドゾーンの外で mid に寄せきるまでの幅
constexpr float kRimStart = 0.5f;   // これより外側だけを引き伸ばす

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
  if (reach.size() < 4) return;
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
  bool valid() const { return off_x.size() >= 2 && off_x.size() == off_y.size(); }
};

struct Tables {
  HandTable left;
  HandTable right;
};

inline float clampf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

// トリガー t(0..1) でのずれ量を線形補間で返す。v から n 個を等間隔の表として読む
inline float lookup_n(const float* v, size_t n, float t) {
  if (n < 2) return 0.0f;
  t = clampf(t, 0.0f, 1.0f);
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
  if (!g.valid(bins)) return;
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

// 1軸分の補正。テーブルが無効なら何もしない
inline float correct_axis(const std::vector<float>& off, float trigger, float raw) {
  if (off.size() < 2) return raw;
  return clampf(raw - lookup(off, trigger), -1.0f, 1.0f);
}

// 2軸まとめての補正。張り付き中で sat があればデッドゾーン、それ以外はテーブル
inline void correct_xy(const HandTable& t, float trigger, float x, float y, float* ox, float* oy) {
  if (!t.valid()) {
    *ox = x;
    *oy = y;
    return;
  }
  float sx, sy, ex, ey;
  const size_t bins = t.off_x.size();
  if (t.sat.valid && trigger >= kSatTrigger) {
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

// テキストからテーブルを読む。失敗したら false とエラー文
inline bool parse_tables(const std::string& text, Tables& out, std::string* err = nullptr) {
  Tables t;
  HandTable* cur = nullptr;
  size_t expected_bins = 0;
  std::istringstream in(text);
  std::string line;
  int lineno = 0;
  auto fail = [&](const std::string& m) {
    if (err) *err = "line " + std::to_string(lineno) + ": " + m;
    return false;
  };
  while (std::getline(in, line)) {
    ++lineno;
    const size_t hash = line.find('#');
    if (hash != std::string::npos) line.erase(hash);
    std::istringstream ls(line);
    std::string key;
    if (!(ls >> key)) continue;
    if (key == "hand") {
      std::string which;
      ls >> which;
      if (which == "left") cur = &t.left;
      else if (which == "right") cur = &t.right;
      else return fail("hand は left か right");
      expected_bins = 0;
    } else if (key == "bins") {
      if (!cur) return fail("bins の前に hand が必要");
      long n = 0;
      ls >> n;
      if (n < 2 || n > 1024) return fail("bins は 2..1024");
      expected_bins = static_cast<size_t>(n);
    } else if (key == "off_x" || key == "off_y") {
      if (!cur) return fail("off の前に hand が必要");
      if (expected_bins == 0) return fail("off の前に bins が必要");
      std::vector<float> v;
      float x;
      while (ls >> x) v.push_back(x);
      if (v.size() != expected_bins) return fail(key + " の要素数が bins と違う");
      (key == "off_x" ? cur->off_x : cur->off_y) = std::move(v);
    } else if (key == "sat") {
      if (!cur) return fail("sat の前に hand が必要");
      SatZone z;
      if (!(ls >> z.dx >> z.dy >> z.c >> z.lo >> z.hi >> z.qo)) return fail("sat は dx dy c lo hi qo [mid]");
      if (z.lo > z.hi) return fail("sat の lo が hi より大きい");
      if (!(ls >> z.mid)) z.mid = (z.lo + z.hi) / 2;  // mid が無い古い形式
      z.mid = clampf(z.mid, z.lo, z.hi);
      z.reach = cur->sat.reach;  // reach が先に書かれていても失わない
      z.valid = true;
      cur->sat = z;
    } else if (key == "reach") {
      if (!cur) return fail("reach の前に hand が必要");
      std::vector<float> v;
      float r;
      while (ls >> r) v.push_back(r);
      if (v.size() < 4) return fail("reach は4つ以上");
      for (float q : v)
        if (!(q > 0.0f)) return fail("reach は正の数");
      cur->sat.reach = std::move(v);
    } else if (key == "ring") {
      if (!cur) return fail("ring の前に hand が必要");
      long n = 0;
      if (!(ls >> cur->ring.r >> n) || !(cur->ring.r > 0) || n < 3 || n > 360) return fail("ring は 半径(>0) 方向数(3..360)");
      cur->ring.dirs = static_cast<size_t>(n);
    } else if (key == "ring_x" || key == "ring_y") {
      if (!cur) return fail("ring_x/ring_y の前に hand が必要");
      std::vector<float> v;
      float x;
      while (ls >> x) v.push_back(x);
      (key == "ring_x" ? cur->ring.x : cur->ring.y) = std::move(v);
    }
    // それ以外の未知のキーは読み飛ばす(冒頭の説明)
  }
  // ring は行の順番によらず、そろってから要素数を確かめる。合わなければ ring だけでなく全体を失敗にする
  for (HandTable* h : {&t.left, &t.right}) {
    const Ring& g = h->ring;
    if ((g.dirs || !g.x.empty() || !g.y.empty()) && !g.valid(h->off_x.size())) {
      if (err) *err = std::string(h == &t.left ? "left" : "right") + " の ring の要素数が 方向数×bins と違う";
      return false;
    }
  }
  out = std::move(t);
  return true;
}

}  // namespace tcf
