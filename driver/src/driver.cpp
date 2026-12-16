// TriggerCrosstalkFix: SteamVR ドライバー本体。
// vrserver に読み込まれ、IVRDriverInput をフックして、トリガー深さに応じたスティック補正をかける。
//
// 設定フォルダ: %LOCALAPPDATA%/TriggerCrosstalkFix (Windows のパス区切りは \ だが、コメント末尾に置くと次の行を巻き込む)
//   table.txt   fit.py / 設定画面が書くずれ量テーブル。更新すると再起動なしで反映される
//   enabled.txt  "0" なら補正オフ、それ以外(無い場合も)はオン
#include <openvr_driver.h>

#include <chrono>
#include <condition_variable>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

#include "config.hpp"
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

// 改名前の設定フォルダ。新しいフォルダが無ければ、ここから測定結果を引き継ぐ(config.hpp の migrate_legacy_dir)
fs::path legacy_config_dir() { return config_base() / "TriggerDriftComp"; }

class Provider : public vr::IServerTrackedDeviceProvider {
 public:
  vr::EVRInitError Init(vr::IVRDriverContext* ctx) override {
    VR_INIT_SERVER_DRIVER_CONTEXT(ctx);
    fs::path dir = config_dir();
    fs::path wait_for;  // 引き継ぎに失敗したとき、新しいフォルダができたら切り替える
    switch (tcf_config::migrate_legacy_dir(legacy_config_dir(), dir)) {
      case tcf_config::Migration::Migrated:
        log_line("旧設定フォルダ " + legacy_config_dir().string() + " の中身を引き継ぎました");
        break;
      case tcf_config::Migration::Failed:
        // 新しいフォルダは作らない(作ると次から引き継ぎ済みとみなされる)。今回は旧フォルダを読み、
        // 設定画面が引き継ぎを済ませて新しいフォルダができたら、そちらへ切り替える
        log_line("旧設定フォルダの引き継ぎに失敗しました。次の起動でもう一度試します。今回は旧フォルダを読みます");
        wait_for = dir;
        dir = legacy_config_dir();
        break;
      case tcf_config::Migration::NotNeeded: {
        std::error_code ec;
        fs::create_directories(dir, ec);
        break;
      }
    }
    log_line("起動。設定フォルダ: " + dir.string());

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

    tcf_config::Reloader::Sinks sinks;
    sinks.set_tables = [](const tcf::Tables& t) { tcf_hook::Hook::instance().set_tables(t); };
    sinks.set_enabled = [](bool e) { tcf_hook::Hook::instance().set_enabled(e); };
    sinks.log = log_line;
    reloader_ = std::make_unique<tcf_config::Reloader>(dir, sinks);
    if (!wait_for.empty()) reloader_->switch_when_exists(wait_for);
    reloader_->reload(true);
    // 2回目からの読み直しは別スレッドで行う。RunFrame でファイルを読むと、遅いディスクやウイルス対策ソフトの検査で
    // フレームが止まる
    stop_ = false;
    worker_ = std::thread([this] { reload_loop(); });
    started_ = last_report_ = Clock::now();
    return vr::VRInitError_None;
  }

  void Cleanup() override {
    stop_worker();
    // 外せなかったとき(別のフックが後から差し替えた など)は、uninstall が DLL を固定し、理由をログに書く
    if (tcf_hook::Hook::instance().uninstall()) {
      log_line("終了");
    } else {
      log_line("終了(フックをきれいに外せなかったので、DLL は SteamVR の終了まで読み込んだままにします)");
    }
  }

  ~Provider() { stop_worker(); }

  const char* const* GetInterfaceVersions() override { return vr::k_InterfaceVersions; }

  // フレーム数で数えないのは、RunFrame の呼ばれる頻度がリフレッシュレート(Quest 3 は 72/90/120Hz)や
  // 負荷で変わり、「90 回 = 1 秒」とすると間隔も 1 分後の警告もずれるため
  void RunFrame() override {
    const auto now = Clock::now();
    if (now - last_report_ >= std::chrono::seconds(30)) {  // フックの稼働状況をログに出す
      last_report_ = now;
      report_stats(now - started_ >= std::chrono::minutes(1));
    }
  }

  bool ShouldBlockStandbyMode() override { return false; }
  void EnterStandby() override {}
  void LeaveStandby() override {}

 private:
  // 約1秒ごとに設定ファイルを確認する。止めるときはすぐ抜ける
  void reload_loop() {
    std::unique_lock<std::mutex> lk(worker_mu_);
    while (!stop_) {
      if (worker_cv_.wait_for(lk, std::chrono::seconds(1), [this] { return stop_; })) break;
      lk.unlock();
      reloader_->reload(false);
      lk.lock();
    }
  }

  void stop_worker() {
    {
      std::lock_guard<std::mutex> lk(worker_mu_);
      stop_ = true;
    }
    worker_cv_.notify_all();
    if (worker_.joinable()) worker_.join();
  }

  // warn: 起動から1分たったか。それより前は部品の作成が終わっていないことがあり、警告すると誤報になる
  void report_stats(bool warn) {
    const auto s = tcf_hook::Hook::instance().stats();
    log_line("稼働状況: create=" + std::to_string(s.creates) + " update=" + std::to_string(s.updates) +
             " 補正した回数=" + std::to_string(s.corrected) + " 送り直した回数=" + std::to_string(s.resent) +
             " スティック軸=" + std::to_string(s.tracked_sticks) + " トリガー=" + std::to_string(s.tracked_triggers) +
             " 非有限値=" + std::to_string(s.nonfinite) + " 送れなかった回数=" + std::to_string(s.send_failed));
    if (warn) {
      const std::string w = tcf_hook::Hook::diagnose(s);
      if (!w.empty()) log_line("警告: 1分たっても補正が効いていない可能性があります。" + w);
    }
  }

  std::unique_ptr<tcf_config::Reloader> reloader_;
  std::thread worker_;
  std::mutex worker_mu_;
  std::condition_variable worker_cv_;
  bool stop_ = false;
  using Clock = std::chrono::steady_clock;
  Clock::time_point started_, last_report_;
};

Provider g_provider;

}  // namespace

TCF_EXPORT void* HmdDriverFactory(const char* name, int* return_code) {
  if (std::strcmp(name, vr::IServerTrackedDeviceProvider_Version) == 0) return &g_provider;
  if (return_code) *return_code = vr::VRInitError_Init_InterfaceNotFound;
  return nullptr;
}
