// 設定ファイルの読み直しと旧設定フォルダの引き継ぎ(driver/src/config.hpp)のテスト (#21)
#include <chrono>
#include <cstdio>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#include "../driver/src/config.hpp"

#ifndef _WIN32
#include <sys/stat.h>
#endif

namespace fs = std::filesystem;

static int fails = 0;
#define CHECK(cond, msg)                         \
  do {                                           \
    if (!(cond)) { std::printf("NG: %s\n", msg); ++fails; } \
    else std::printf("ok: %s\n", msg);           \
  } while (0)

// 書くたびに更新時刻を進める。Windows の更新時刻はおよそ 15.6ms 刻みでしか進まないので、
// 続けて同じ大きさのファイルを書くと、読み直しが「変わっていない」と見なす(テーブル A と B は同じ大きさ)。
// 実際の保存は人の操作ごとで、間が空くので問題にならない
static void write(const fs::path& p, const std::string& s) {
  static fs::file_time_type last{};
  {
    std::ofstream f(p, std::ios::binary | std::ios::trunc);
    f << s;
  }
  auto t = fs::last_write_time(p);
  if (t <= last) t = last + std::chrono::seconds(1);
  fs::last_write_time(p, t);
  last = t;
}

struct Sink {
  int tables_set = 0;
  tcf::Tables last;
  int enabled_set = 0;
  bool enabled = true;
  std::vector<std::string> logs;
  tcf_config::Reloader::Sinks make() {
    tcf_config::Reloader::Sinks s;
    s.set_tables = [this](const tcf::Tables& t) { ++tables_set; last = t; };
    s.set_enabled = [this](bool e) { ++enabled_set; enabled = e; };
    s.log = [this](const std::string& m) { logs.push_back(m); std::printf("   log: %s\n", m.c_str()); };
    return s;
  }
  bool logged(const char* part) const {
    for (auto& l : logs)
      if (l.find(part) != std::string::npos) return true;
    return false;
  }
};

static const char* kTableA = "hand left\nbins 2\noff_x 0 0.1\noff_y 0 0\n";
static const char* kTableB = "hand left\nbins 2\noff_x 0 0.2\noff_y 0 0\n";

int main() {
  const fs::path root = fs::temp_directory_path() / ("tcf_config_test_" + std::to_string(
      std::chrono::steady_clock::now().time_since_epoch().count()));
  fs::create_directories(root);
  const fs::path dir = root / "cfg";
  fs::create_directories(dir);

  // ---- 読み直しの基本 ----
  Sink s;
  tcf_config::Reloader r(dir, s.make());
  r.reload(true);
  CHECK(s.tables_set == 0 && s.logged("まだありません"), "table.txt が無ければ素通しのまま");
  CHECK(s.enabled_set == 1 && s.enabled, "enabled.txt が無ければオン");
  write(dir / "table.txt", kTableA);
  write(dir / "enabled.txt", "0\n");
  r.reload(false);
  CHECK(s.tables_set == 1 && s.last.left.off_x[1] > 0.09f, "table.txt ができたら読む");
  CHECK(!s.enabled, "enabled.txt に 0 と書けばオフ");
  const int n_tables = s.tables_set, n_enabled = s.enabled_set;
  r.reload(false);
  CHECK(s.tables_set == n_tables && s.enabled_set == n_enabled, "変わっていなければ読み直さない");

  // ---- 大きすぎるファイルは読まず、前のテーブルのまま (#21) ----
  std::string huge = kTableB;
  huge += "# " + std::string(tcf_config::kMaxConfigBytes, 'x') + "\n";
  write(dir / "table.txt", huge);
  r.reload(false);
  CHECK(s.tables_set == n_tables && s.logged("大きすぎます"), "上限を超える table.txt は読まず、前のテーブルのまま");
  std::string out;
  CHECK(tcf_config::read_file_limited(dir / "table.txt", out, 1024) == tcf_config::Read::TooLarge && out.empty(),
        "read_file_limited: 上限を超えたら途中で読むのをやめる");
  write(dir / "table.txt", kTableB);
  r.reload(false);
  CHECK(s.tables_set == n_tables + 1 && s.last.left.off_x[1] > 0.19f, "小さく直せば読む");

  // ---- 調べられない(アクセス拒否など)ときは、無いとはみなさない (#21) ----
  const int t_before = s.tables_set, e_before = s.enabled_set;
  r.probe = [](const fs::path&) { return tcf_config::Probe{}; };  // Error
  r.reload(false);
  r.reload(false);
  CHECK(s.tables_set == t_before, "調べられないときは、テーブルを捨てない");
  CHECK(s.enabled_set == e_before && !s.enabled, "調べられないときは、オフの補正をオンに戻さない");
  int probe_logs = 0;
  for (auto& l : s.logs) probe_logs += l.find("調べられません") != std::string::npos;
  CHECK(probe_logs == 2, "調べられない間のログは、ファイルごとに1回だけ");
  r.probe = tcf_config::probe_file;

  // 開けない(置き換えの最中など)ときは、次の周期で読み直す
  write(dir / "table.txt", kTableA);
  int read_calls = 0;
  r.read = [&](const fs::path& p, std::string& o, std::uintmax_t lim) {
    if (++read_calls == 1) return tcf_config::Read::Failed;
    return tcf_config::read_file_limited(p, o, lim);
  };
  const int t2 = s.tables_set;
  r.reload(false);
  CHECK(s.tables_set == t2, "開けなかったときは何も変えない");
  r.reload(false);
  CHECK(s.tables_set == t2 + 1 && s.last.left.off_x[1] < 0.15f, "次の周期で読み直す");
  r.read = tcf_config::read_file_limited;

  // 壊れたテーブルは捨て、前のテーブルのまま
  write(dir / "table.txt", "hand left\nbins 2\noff_x 0 0.3\n");
  const int t3 = s.tables_set;
  r.reload(false);
  CHECK(s.tables_set == t3 && s.logged("前のテーブルのままにします"), "壊れたテーブルは使わない");

  // 消したら素通しに戻す
  fs::remove(dir / "table.txt");
  fs::remove(dir / "enabled.txt");
  r.reload(false);
  CHECK(s.tables_set == t3 + 1 && !s.last.left.valid() && s.enabled, "消したら素通し・オンに戻す");

  // probe_file: 同じ名前のフォルダは「調べられない」扱い(無いとはみなさない)
  fs::create_directories(root / "isdir");
  CHECK(tcf_config::probe_file(root / "isdir").exist == tcf_config::Exist::Error, "同じ名前のフォルダは Error");
  CHECK(tcf_config::probe_file(root / "nothing").exist == tcf_config::Exist::Absent, "無いファイルは Absent");

  // ---- 旧設定フォルダの引き継ぎ (#21) ----
  const fs::path base = root / "mig";
  const fs::path olddir = base / "TriggerDriftComp", newdir = base / "TriggerCrosstalkFix";
  fs::create_directories(olddir);
  CHECK(tcf_config::migrate_legacy_dir(base / "none", newdir) == tcf_config::Migration::NotNeeded && !fs::exists(newdir),
        "旧フォルダが無ければ何もしない");
  write(olddir / "table.txt", kTableA);
#ifndef _WIN32
  // コピーできないもの(名前付きパイプ)を置いて、コピーを失敗させる
  CHECK(mkfifo((olddir / "pipe").c_str(), 0600) == 0, "(コピーできないファイルを置く)");
  CHECK(tcf_config::migrate_legacy_dir(olddir, newdir) == tcf_config::Migration::Failed && !fs::exists(newdir),
        "コピーに失敗したら Failed で、新フォルダを作らない(次の起動でもう一度試せる)");
  bool tmp_left = false;
  for (auto& e : fs::directory_iterator(base)) tmp_left |= e.path().filename().string().find(".migrating") != std::string::npos;
  CHECK(!tmp_left, "失敗しても一時フォルダを残さない");

  // 引き継ぎに失敗して旧フォルダを読んでいる間に、設定画面が新フォルダを作ったら切り替える
  Sink s2;
  tcf_config::Reloader r2(olddir, s2.make());
  r2.switch_when_exists(newdir);
  r2.reload(true);
  CHECK(r2.dir() == olddir && s2.last.left.off_x[1] < 0.15f, "失敗した間は旧フォルダのテーブルを使う");
  fs::remove(olddir / "pipe");
  CHECK(tcf_config::migrate_legacy_dir(olddir, newdir) == tcf_config::Migration::Migrated, "直れば、次に試すと引き継げる");
  write(newdir / "table.txt", kTableB);
  r2.reload(false);
  CHECK(r2.dir() == newdir && s2.last.left.off_x[1] > 0.19f, "新フォルダができたら、そちらへ切り替えて読み直す");
#else
  CHECK(tcf_config::migrate_legacy_dir(olddir, newdir) == tcf_config::Migration::Migrated, "引き継げる");
#endif
  CHECK(tcf_config::migrate_legacy_dir(olddir, newdir) == tcf_config::Migration::NotNeeded, "新フォルダがあれば何もしない");

  std::error_code ec;
  fs::remove_all(root, ec);
  std::printf(fails ? "FAILED (%d)\n" : "ALL PASSED\n", fails);
  return fails ? 1 : 0;
}
