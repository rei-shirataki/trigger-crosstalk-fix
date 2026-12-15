// triggerdriftcomp: トリガー深さに応じたスティック補正のコア(ヘッダのみ・依存なし)
//
// テーブル形式 (table.txt):
//   # コメント
//   hand left
//   bins 33
//   off_x 0.000 0.001 ...   (bins 個)
//   off_y 0.000 0.000 ...
//   sat 0.79 0.61 0.000 0.020 0.140 -0.004 0.08   (省略可。dx dy c lo hi qo [mid])
//   reach 0.98 0.95 ...                         (省略可。sat があるときの方向ごとの届く範囲)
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
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <sstream>
#include <string>
#include <vector>

namespace tdc {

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

struct HandTable {
  std::vector<float> off_x;
  std::vector<float> off_y;
  SatZone sat;
  bool valid() const { return off_x.size() >= 2 && off_x.size() == off_y.size(); }
};

struct Tables {
  HandTable left;
  HandTable right;
};

inline float clampf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

// トリガー t(0..1) でのずれ量を線形補間で返す
inline float lookup(const std::vector<float>& off, float t) {
  if (off.size() < 2) return 0.0f;
  t = clampf(t, 0.0f, 1.0f);
  const float pos = t * static_cast<float>(off.size() - 1);
  size_t i = static_cast<size_t>(pos);
  if (i >= off.size() - 1) return off.back();
  const float f = pos - static_cast<float>(i);
  return off[i] + (off[i + 1] - off[i]) * f;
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
  float sx, sy;
  if (t.sat.valid && trigger >= kSatTrigger) {
    const SatZone& z = t.sat;
    const float s = sat_shift(z, x * z.dx + y * z.dy - z.c);
    float cx = x - (s * z.dx - z.qo * z.dy);
    float cy = y - (s * z.dy + z.qo * z.dx);
    stretch_rim(z.reach, &cx, &cy);
    *ox = clampf(cx, -1.0f, 1.0f);
    *oy = clampf(cy, -1.0f, 1.0f);
    return;
  } else {
    sx = lookup(t.off_x, trigger);
    sy = lookup(t.off_y, trigger);
  }
  *ox = clampf(x - sx, -1.0f, 1.0f);
  *oy = clampf(y - sy, -1.0f, 1.0f);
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
    } else {
      return fail("未知のキー: " + key);
    }
  }
  out = std::move(t);
  return true;
}

}  // namespace tdc
