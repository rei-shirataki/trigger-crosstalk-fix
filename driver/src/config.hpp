// 設定フォルダ(table.txt / enabled.txt)の読み直しと、旧設定フォルダからの引き継ぎ。
// OpenVR に依存しないので、テスト(tests/test_config.cpp)から直接呼べる。
//
// - ファイルは大きさを確かめてから、上限(kMaxConfigBytes)までしか読まない。壊れた巨大なファイルで止まらないように
// - 「無い」と「調べられない(アクセス拒否・一時的な I/O エラー)」を分ける。無いときだけ素通し(table)/オン(enabled)にし、
//   調べられないときは今の状態のまま次の周期で調べ直す。まとめて「無い」とすると、一時的な失敗でテーブルを捨てたり、
//   オフにしていた補正をオンに戻したりする
// - 引き継ぎに失敗したときは新しいフォルダを作らない(作ると次から「引き継ぎ済み」とみなされ、二度と引き継がない)
#pragma once

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <functional>
#include <string>
#include <system_error>

#include "../../core/compensate.hpp"

namespace tcf_config {

namespace fs = std::filesystem;

// table.txt の上限。両手・ring つきで 10KB 程度なので、十分に大きい
constexpr std::uintmax_t kMaxConfigBytes = 256 * 1024;
// enabled.txt は先頭の1文字しか見ない
constexpr std::uintmax_t kMaxEnabledBytes = 4096;

enum class Exist { Absent, Present, Error };

struct Probe {
  Exist exist = Exist::Error;
  fs::file_time_type mtime{};
  std::uintmax_t size = 0;
};

// ファイルがあるか、あれば更新時刻と大きさ。調べられなければ Error(無いとはみなさない)
inline Probe probe_file(const fs::path& p) {
  Probe r;
  std::error_code ec;
  const fs::file_status st = fs::status(p, ec);
  if (st.type() == fs::file_type::not_found) {
    r.exist = Exist::Absent;
    return r;
  }
  if (ec || !fs::status_known(st) || !fs::is_regular_file(st)) return r;  // 同じ名前のフォルダなども Error
  r.mtime = fs::last_write_time(p, ec);
  if (ec) return r;
  r.size = fs::file_size(p, ec);
  if (ec) return r;
  r.exist = Exist::Present;
  return r;
}

enum class Read { Ok, Failed, TooLarge };

// 上限 limit バイトまで読む。それより大きければ TooLarge(中身は読まない)。開けない・読めなければ Failed
inline Read read_file_limited(const fs::path& p, std::string& out, std::uintmax_t limit) {
  std::ifstream f(p, std::ios::binary);
  if (!f) return Read::Failed;
  std::string buf;
  char chunk[4096];
  while (f) {
    f.read(chunk, sizeof(chunk));
    const std::streamsize n = f.gcount();
    if (n <= 0) break;
    if (buf.size() + static_cast<std::uintmax_t>(n) > limit) return Read::TooLarge;  // 書き足されて大きくなった など
    buf.append(chunk, static_cast<size_t>(n));
  }
  if (f.bad()) return Read::Failed;
  out = std::move(buf);
  return Read::Ok;
}

enum class Migration {
  NotNeeded,  // 新しいフォルダがすでにある(別のプロセスが先に済ませた場合も)、または古いフォルダが無い
  Migrated,
  Failed,     // 新しいフォルダは作っていない。次の起動でもう一度試す
};

// 新しいフォルダが無く、古いフォルダがあれば中身ごとコピーする。
// 設定画面(tcf_common.py の migrate_legacy_dir)も同じことをするので、どちらが先に起動しても引き継げる。
// move にしないのは、旧ドライバーが旧フォルダのファイルを開いていると Windows では失敗するのと、
// 旧フォルダを退避として残しておきたいから
inline Migration migrate_legacy_dir(const fs::path& old_dir, const fs::path& new_dir) {
  std::error_code ec;
  const fs::file_status ns = fs::status(new_dir, ec);
  if (ns.type() != fs::file_type::not_found) {
    // あるか、調べられない。調べられないのに引き継ぐと、あるフォルダを上書きしかねない
    return (ec || !fs::status_known(ns)) ? Migration::Failed : Migration::NotNeeded;
  }
  const fs::file_status os = fs::status(old_dir, ec);
  if (os.type() == fs::file_type::not_found) return Migration::NotNeeded;
  if (ec || !fs::status_known(os)) return Migration::Failed;
  if (!fs::is_directory(os)) return Migration::NotNeeded;
  // 一時フォルダへコピーしてから名前を変え、途中で失敗しても半端な新フォルダを残さない
  fs::path tmp = new_dir;
  tmp += ".migrating-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count());
  fs::copy(old_dir, tmp, fs::copy_options::recursive, ec);
  if (!ec) fs::rename(tmp, new_dir, ec);
  if (ec) {
    std::error_code ignore;
    fs::remove_all(tmp, ignore);
    // 設定画面が先に作り終えていたなら、それを使えばよい
    if (fs::is_directory(new_dir, ignore)) return Migration::NotNeeded;
    return Migration::Failed;
  }
  return Migration::Migrated;
}

// table.txt / enabled.txt を読み直し、変わっていたら sinks で知らせる。
// RunFrame からではなく、ドライバーの別スレッドから約1秒ごとに reload(false) を呼ぶ
class Reloader {
 public:
  struct Sinks {
    std::function<void(const tcf::Tables&)> set_tables;
    std::function<void(bool)> set_enabled;
    std::function<void(const std::string&)> log;
  };
  // テストで失敗を再現するために差し替えられる
  std::function<Probe(const fs::path&)> probe = probe_file;
  std::function<Read(const fs::path&, std::string&, std::uintmax_t)> read = read_file_limited;

  Reloader(fs::path dir, Sinks sinks) : dir_(std::move(dir)), sinks_(std::move(sinks)) {}

  // 引き継ぎに失敗して古いフォルダを読んでいる間、新しいフォルダができたらそちらへ切り替える
  void switch_when_exists(fs::path new_dir) { pending_dir_ = std::move(new_dir); }
  const fs::path& dir() const { return dir_; }

  void reload(bool first) {
    if (!pending_dir_.empty()) {
      std::error_code ec;
      if (fs::is_directory(pending_dir_, ec)) {
        dir_ = pending_dir_;
        pending_dir_.clear();
        log("設定フォルダができたので、こちらを読みます: " + dir_.string());
        first = true;
      }
    }
    reload_table(first);
    reload_enabled(first);
  }

  bool table_loaded() const { return table_loaded_; }

 private:
  struct Seen {
    Exist exist = Exist::Error;  // 最後に読み終えたときの状態。Error は「まだ何も読んでいない」
    fs::file_time_type mtime{};
    std::uintmax_t size = 0;
    bool changed(const Probe& p) const {
      return p.exist != exist || (p.exist == Exist::Present && (p.mtime != mtime || p.size != size));
    }
    void set(const Probe& p) {
      exist = p.exist;
      mtime = p.mtime;
      size = p.size;
    }
  };

  void log(const std::string& s) {
    if (sinks_.log) sinks_.log(s);
  }

  // 調べられなかった。状態は変えず、次の周期で調べ直す。ログは続けて失敗している間は1回だけ
  void probe_failed(const char* name, bool& logged) {
    if (!logged) log(std::string(name) + " を調べられません(アクセスできない など)。今の設定のまま、調べ直します");
    logged = true;
  }

  void reload_table(bool first) {
    const fs::path tp = dir_ / "table.txt";
    const Probe p = probe(tp);
    if (p.exist == Exist::Error) return probe_failed("table.txt", table_probe_logged_);
    table_probe_logged_ = false;
    if (!first && !table_seen_.changed(p)) return;
    if (p.exist == Exist::Absent) {
      table_seen_.set(p);
      if (table_loaded_) {
        // 消されたのなら、古いテーブルで補正し続けないようにやめる
        sinks_.set_tables(tcf::Tables{});
        table_loaded_ = false;
        log("table.txt が無くなったので、補正をやめて素通しにします");
      } else if (first) {
        log("table.txt がまだありません。補正は素通しです");
      }
      return;
    }
    std::string text;
    const Read r = p.size > kMaxConfigBytes ? Read::TooLarge : read(tp, text, kMaxConfigBytes);
    if (r == Read::Failed) return;  // あるのに開けない(置き換えの最中など)。次の周期で読み直す
    table_seen_.set(p);  // 読めた・大きすぎた。どちらも同じファイルのうちは読み直さない
    if (r == Read::TooLarge) {
      log("table.txt が大きすぎます(上限 " + std::to_string(kMaxConfigBytes) + " バイト)。前のテーブルのままにします");
      return;
    }
    tcf::Tables t;
    std::string err;
    if (tcf::parse_tables(text, t, &err)) {
      sinks_.set_tables(t);
      table_loaded_ = true;
      // 「新しい補正」は dz / drift_* 行(デッドゾーンと端の頭打ちを入れた補正)を使っていること
      auto state = [](const tcf::HandTable& h) {
        return std::string(!h.valid() ? "なし" : h.has_drift() ? "あり・新しい補正" : "あり");
      };
      log("table.txt を読み込みました (左:" + state(t.left) + " 右:" + state(t.right) + ")");
    } else {
      log("table.txt を読めません: " + err + "(前のテーブルのままにします)");
    }
  }

  void reload_enabled(bool first) {
    const fs::path ep = dir_ / "enabled.txt";
    const Probe p = probe(ep);
    if (p.exist == Exist::Error) return probe_failed("enabled.txt", enabled_probe_logged_);
    enabled_probe_logged_ = false;
    if (!first && !enabled_seen_.changed(p)) return;
    bool enabled = true;  // 無ければオン
    if (p.exist == Exist::Present) {
      std::string text;
      const Read r = p.size > kMaxEnabledBytes ? Read::TooLarge : read(ep, text, kMaxEnabledBytes);
      if (r == Read::Failed) return;  // 開けなかった。次の周期で読み直す
      if (r == Read::TooLarge) {
        enabled_seen_.set(p);
        log("enabled.txt が大きすぎるので読みません。今の設定のままにします");
        return;
      }
      for (char c : text) {
        if (c == ' ' || c == '\n' || c == '\r' || c == '\t') continue;
        enabled = (c != '0');
        break;
      }
    }
    enabled_seen_.set(p);
    sinks_.set_enabled(enabled);
    log(std::string("補正: ") + (enabled ? "オン" : "オフ"));
  }

  fs::path dir_;
  fs::path pending_dir_;
  Sinks sinks_;
  Seen table_seen_, enabled_seen_;
  bool table_loaded_ = false;
  bool table_probe_logged_ = false, enabled_probe_logged_ = false;
};

}  // namespace tcf_config
