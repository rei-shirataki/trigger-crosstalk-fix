// TriggerCrosstalkFix: SteamVR ドライバー本体。
// vrserver に読み込まれ、IVRDriverInput をフックして、トリガー深さに応じたスティック補正をかける。
//
// 設定フォルダ: %LOCALAPPDATA%/TriggerCrosstalkFix (Windows のパス区切りは \ だが、コメント末尾に置くと次の行を巻き込む)
//   table.txt   fit.py / 設定画面が書くずれ量テーブル。更新すると再起動なしで反映される
//   enabled.txt  "0" なら補正オフ、それ以外(無い場合も)はオン
#include <openvr_driver.h>

#include <chrono>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <string>

#include "hook.hpp"

#ifdef _WIN32
#define TCF_EXPORT extern "C" __declspec(dllexport)
#else
#define TCF_EXPORT extern "C" __attribute__((visibility("default")))
#endif

namespace fs = std::filesystem;

namespace {

void log_line(const std::string& s) {
  if (vr::VRDriverLog()) vr::VRDriverLog()->Log(("[TriggerCrosstalkFix] " + s + "\n").c_str());
}

fs::path config_base() {
  const char* base = std::getenv("LOCALAPPDATA");
  if (!base) base = std::getenv("HOME");
  return fs::path(base ? base : ".");
}

fs::path config_dir() { return config_base() / "TriggerCrosstalkFix"; }

// 改名前の設定フォルダ。新しいフォルダが無ければ、ここから測定結果を引き継ぐ
fs::path legacy_config_dir() { return config_base() / "TriggerDriftComp"; }

// 新しいフォルダが無く、古いフォルダがあれば中身ごとコピーする。コピーしたら true。
// 設定画面(tcf_common.py の migrate_legacy_dir)も同じことをするので、どちらが先に起動しても引き継げる。
// move にしないのは、旧ドライバーが旧フォルダのファイルを開いていると Windows では失敗するのと、
// 旧フォルダを退避として残しておきたいから
bool migrate_legacy_dir(const fs::path& old_dir, const fs::path& new_dir) {
  std::error_code ec;
  if (fs::exists(new_dir, ec) || !fs::is_directory(old_dir, ec)) return false;
  // 一時フォルダへコピーしてから名前を変え、途中で失敗しても半端な新フォルダを残さない
  fs::path tmp = new_dir;
  tmp += ".migrating-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count());
  fs::copy(old_dir, tmp, fs::copy_options::recursive, ec);
  if (!ec) fs::rename(tmp, new_dir, ec);
  if (ec) {
    std::error_code ignore;
    fs::remove_all(tmp, ignore);  // 設定画面が先に作り終えていたなど。そのときは新フォルダをそのまま使う
    return false;
  }
  return true;
}

bool read_file(const fs::path& p, std::string& out) {
  std::ifstream f(p, std::ios::binary);
  if (!f) return false;
  std::stringstream ss;
  ss << f.rdbuf();
  out = ss.str();
  return true;
}

class Provider : public vr::IServerTrackedDeviceProvider {
 public:
  vr::EVRInitError Init(vr::IVRDriverContext* ctx) override {
    VR_INIT_SERVER_DRIVER_CONTEXT(ctx);
    dir_ = config_dir();
    if (migrate_legacy_dir(legacy_config_dir(), dir_)) {
      log_line("旧設定フォルダ " + legacy_config_dir().string() + " の中身を引き継ぎました");
    }
    std::error_code ec;
    fs::create_directories(dir_, ec);
    log_line("起動。設定フォルダ: " + dir_.string());

    tcf_hook::Env env;
    env.log = log_line;
    env.role_of = [](uint64_t container) {
      vr::ETrackedPropertyError e = vr::TrackedProp_Success;
      const int32_t role = vr::VRProperties()->GetInt32Property(container, vr::Prop_ControllerRoleHint_Int32, &e);
      if (e != vr::TrackedProp_Success) return 0;
      return role == vr::TrackedControllerRole_LeftHand ? 1 : (role == vr::TrackedControllerRole_RightHand ? 2 : 0);
    };
    if (!tcf_hook::Hook::instance().install(vr::VRDriverInput(), env)) {
      log_line("フックの差し込みに失敗しました。補正は無効です");
    } else {
      log_line("フックを差し込みました");
    }
    reload(true);
    started_ = last_reload_ = last_report_ = Clock::now();
    return vr::VRInitError_None;
  }

  void Cleanup() override {
    // 外せなかったとき(別のフックが後から差し替えた など)は、uninstall が DLL を固定し、理由をログに書く
    if (tcf_hook::Hook::instance().uninstall()) {
      log_line("終了");
    } else {
      log_line("終了(フックをきれいに外せなかったので、DLL は SteamVR の終了まで読み込んだままにします)");
    }
  }

  const char* const* GetInterfaceVersions() override { return vr::k_InterfaceVersions; }

  // フレーム数で数えないのは、RunFrame の呼ばれる頻度がリフレッシュレート(Quest 3 は 72/90/120Hz)や
  // 負荷で変わり、「90 回 = 1 秒」とすると間隔も 1 分後の警告もずれるため
  void RunFrame() override {
    const auto now = Clock::now();
    if (now - last_reload_ >= std::chrono::seconds(1)) {  // 設定ファイルを確認
      last_reload_ = now;
      reload(false);
    }
    if (now - last_report_ >= std::chrono::seconds(30)) {  // フックの稼働状況をログに出す
      last_report_ = now;
      report_stats(now - started_ >= std::chrono::minutes(1));
    }
  }

  bool ShouldBlockStandbyMode() override { return false; }
  void EnterStandby() override {}
  void LeaveStandby() override {}

 private:
  static fs::file_time_type mtime(const fs::path& p) {
    std::error_code ec;
    auto t = fs::last_write_time(p, ec);
    return ec ? fs::file_time_type::min() : t;
  }

  void reload(bool first) {
    auto& hook = tcf_hook::Hook::instance();

    const fs::path tp = dir_ / "table.txt";
    const auto tm = mtime(tp);
    if (first || tm != table_mtime_) {
      std::string text;
      if (read_file(tp, text)) {
        table_mtime_ = tm;
        tcf::Tables t;
        std::string err;
        if (tcf::parse_tables(text, t, &err)) {
          hook.set_tables(t);
          table_loaded_ = true;
          log_line(std::string("table.txt を読み込みました (左:") + (t.left.valid() ? "あり" : "なし") +
                   " 右:" + (t.right.valid() ? "あり" : "なし") + ")");
        } else {
          log_line("table.txt を読めません: " + err);
        }
      } else if (tm == fs::file_time_type::min()) {
        // ファイルが無い。消されたのなら、古いテーブルで補正し続けないようにやめる
        table_mtime_ = tm;
        if (table_loaded_) {
          hook.set_tables(tcf::Tables{});
          table_loaded_ = false;
          log_line("table.txt が無くなったので、補正をやめて素通しにします");
        } else if (first) {
          log_line("table.txt がまだありません。補正は素通しです");
        }
      }
      // ファイルはあるのに開けない(置き換えの最中など)ときは mtime を進めず、次の周期で読み直す
    }

    const fs::path ep = dir_ / "enabled.txt";
    const auto em = mtime(ep);
    if (first || em != enabled_mtime_) {
      std::string text;
      bool enabled = true;
      const bool exists = em != fs::file_time_type::min();
      const bool ok = read_file(ep, text);
      if (exists && !ok) return;  // 開けなかった。次の周期で読み直す
      enabled_mtime_ = em;
      if (ok) {
        for (char c : text) {
          if (c == ' ' || c == '\n' || c == '\r' || c == '\t') continue;
          enabled = (c != '0');
          break;
        }
      }
      hook.set_enabled(enabled);
      log_line(std::string("補正: ") + (enabled ? "オン" : "オフ"));
    }
  }

  // warn: 起動から1分たったか。それより前は部品の作成が終わっていないことがあり、警告すると誤報になる
  void report_stats(bool warn) {
    const auto s = tcf_hook::Hook::instance().stats();
    log_line("稼働状況: create=" + std::to_string(s.creates) + " update=" + std::to_string(s.updates) +
             " 補正した回数=" + std::to_string(s.corrected) + " 送り直した回数=" + std::to_string(s.resent) +
             " スティック軸=" + std::to_string(s.tracked_sticks) + " 非有限値=" + std::to_string(s.nonfinite));
    if (warn) {
      const std::string w = tcf_hook::Hook::diagnose(s);
      if (!w.empty()) log_line("警告: 1分たっても補正が効いていない可能性があります。" + w);
    }
  }

  fs::path dir_;
  bool table_loaded_ = false;
  fs::file_time_type table_mtime_ = fs::file_time_type::min();
  fs::file_time_type enabled_mtime_ = fs::file_time_type::min();
  using Clock = std::chrono::steady_clock;
  Clock::time_point started_, last_reload_, last_report_;
};

Provider g_provider;

}  // namespace

TCF_EXPORT void* HmdDriverFactory(const char* name, int* return_code) {
  if (std::strcmp(name, vr::IServerTrackedDeviceProvider_Version) == 0) return &g_provider;
  if (return_code) *return_code = vr::VRInitError_Init_InterfaceNotFound;
  return nullptr;
}
