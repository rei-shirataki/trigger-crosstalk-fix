"""ui_server.py / measure.py / fit.py が共有する、設定フォルダ・補正オン/オフ・ドライバーの生の値の読み取り。

import しただけでは何も書かない(設定フォルダは config_dir() を呼んだときに作る)。
"""
import contextlib
import csv
import os
import shutil
import struct
import tempfile
import time
from pathlib import Path

HANDS = ("left", "right")
CSV_HEADER = ["hand", "phase", "time", "trigger", "x", "y"]

APP_DIR_NAME = "TriggerCrosstalkFix"
LEGACY_DIR_NAME = "TriggerDriftComp"  # 改名前の設定フォルダ。測定結果を引き継ぐために見る


MIGRATED, NOT_NEEDED, MIGRATION_FAILED = "migrated", "not_needed", "failed"


def migrate_legacy_dir(old, new):
    """新しいフォルダが無く、古いフォルダがあれば、中身ごとコピーする。
    戻り値: MIGRATED(コピーした) / NOT_NEEDED(新しいフォルダがある・古いフォルダが無い) /
    MIGRATION_FAILED(新しいフォルダは作っていない。次の起動でもう一度試す)。
    一時フォルダへコピーしてから名前を変えるので、途中で失敗しても半端な新フォルダは残らない。
    ドライバー(driver/src/config.hpp の migrate_legacy_dir)も同じことをするので、先に済んでいれば何もしない"""
    # move にしないのは、旧ドライバーが旧フォルダのファイルを開いていると Windows では失敗するのと、
    # 旧フォルダを退避として残しておきたいから
    old, new = Path(old), Path(new)
    try:
        if new.exists():
            return NOT_NEEDED
        if not old.is_dir():
            return NOT_NEEDED
    except OSError:  # 調べられない。あるかもしれない新フォルダを上書きしないよう、何もしない
        return MIGRATION_FAILED
    tmp = new.with_name(f"{new.name}.migrating-{os.getpid()}")
    try:
        shutil.copytree(old, tmp)
        os.rename(tmp, new)
        return MIGRATED
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)
        # ドライバーが先に作り終えていたなら、それを使えばよい
        return NOT_NEEDED if new.is_dir() else MIGRATION_FAILED


def config_dir():
    """設定フォルダ。旧フォルダからの引き継ぎに失敗したときは、新しいフォルダを作らずに旧フォルダを返す
    (作ると次から引き継ぎ済みとみなされ、測定結果を二度と引き継がない。ドライバーも同じく旧フォルダを読む)"""
    d = os.environ.get("TCF_DIR")
    if not d:
        base = Path(os.environ.get("LOCALAPPDATA") or str(Path.home()))
        d = base / APP_DIR_NAME
        if migrate_legacy_dir(base / LEGACY_DIR_NAME, d) == MIGRATION_FAILED:
            return base / LEGACY_DIR_NAME
    p = Path(d)
    p.mkdir(parents=True, exist_ok=True)
    return p


def replace_file(src, dst, tries=20):
    """os.replace を、少し待って何度か試す。
    Windows では、ドライバーがちょうど読んでいる最中のファイルは置き換えられず PermissionError になる
    (ドライバーの読み取りは一瞬なので、待てば通る)"""
    for i in range(tries):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(0.05)


@contextlib.contextmanager
def atomic_writer(path, newline=None):
    """path と同じフォルダの、名前の重ならない一時ファイルに書かせてから置き換える。
    ドライバーが書き途中を読まないようにするためと、別のプロセスと一時ファイルを取り合わないようにするため
    (固定名の .tmp だと、同時に書いた2つのプロセスが互いの書き途中を置き換えうる)。
    書いている途中で例外が出たら一時ファイルを消し、path は変えない"""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            yield f
        replace_file(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def write_text_atomic(path, text):
    """一時ファイルに書いてから置き換える。ドライバーが書き途中を読まないようにするため"""
    with atomic_writer(path) as f:
        f.write(text)


LOCK_TIMEOUT = 30.0  # 別のプロセスが持っているロックをこれだけ待つ


@contextlib.contextmanager
def file_lock(path, timeout=LOCK_TIMEOUT):
    """path の読み込みから置き換えまでを、別のプロセス(CLI・もう1つの設定画面)と取り合わないようにする。
    path そのものではなく横に置いた path.lock をロックする(path は置き換えで別のファイルになるため)。
    OS のロックなので、持ったまま落ちても OS が外す。同じプロセスの別スレッドどうしでも排他になる"""
    lock_path = Path(str(path) + ".lock")
    f = open(lock_path, "a+b")
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                _lock_fd(f.fileno())
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"{lock_path} のロックを {timeout:.0f} 秒待っても取れません"
                                       "(別の設定画面や measure.py / fit.py が使っています)")
                time.sleep(0.05)
        try:
            yield
        finally:
            _unlock_fd(f.fileno())
    finally:
        f.close()


if os.name == "nt":
    import msvcrt

    def _lock_fd(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # 取れなければ OSError

    def _unlock_fd(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock_fd(fd):
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 取れなければ OSError (BlockingIOError)

    def _unlock_fd(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)


# ---------- 記録 (samples.csv) ----------
def read_sample_rows(path):
    """samples.csv の見出しを除いた行。空行と列の足りない行は飛ばす"""
    path = Path(path)
    if not path.exists():
        return []
    with open(path, newline="") as f:
        return [r for r in list(csv.reader(f))[1:] if len(r) >= 2]


def write_sample_rows(path, rows):
    """見出しを付けて一時ファイルに書き、置き換える。
    直接 "w" で開くと、書いている途中で落ちたときに他の手・手順の記録まで消えるため"""
    with atomic_writer(path, newline="") as f:
        w = csv.writer(f)
        w.writerow(CSV_HEADER)
        w.writerows(rows)


def save_phase_rows(path, hand, phase, rows):
    """同じ手・同じ手順の古い記録を rows で置き換える。rows は (hand, phase, time, trigger, x, y) の文字列の組。
    読んでから置き換えるまでをロックする。しないと、同時に保存した別のプロセスの手・手順の記録を消す"""
    with file_lock(path):
        keep = [r for r in read_sample_rows(path) if not (r[0] == hand and r[1] == phase)]
        write_sample_rows(path, keep + list(rows))


def drop_hand_rows(path, hand):
    """その手の記録をすべて消す"""
    with file_lock(path):
        if Path(path).exists():
            write_sample_rows(path, [r for r in read_sample_rows(path) if r[0] != hand])


def drop_phase_rows(path, hand, phase):
    """その手・その手順の記録だけを消す(手順4だけ録り直したいときなど)"""
    with file_lock(path):
        if Path(path).exists():
            write_sample_rows(path, [r for r in read_sample_rows(path) if not (r[0] == hand and r[1] == phase)])


# ---------- 補正のオン/オフ (enabled.txt) ----------
def enabled_path(cfg=None):
    return Path(cfg or config_dir()) / "enabled.txt"


def restore_marker_path(cfg=None):
    """録画のために補正を一時オフにしている間だけ置く目印。
    中身のある間にプロセスが落ちても、次に起動したときに補正をオンに戻せる"""
    return Path(cfg or config_dir()) / "enabled.restore"


def get_enabled(cfg=None):
    try:
        s = enabled_path(cfg).read_text().strip()
        return not (s and s[0] == "0")
    except FileNotFoundError:
        return True


def set_enabled(v, cfg=None):
    write_text_atomic(enabled_path(cfg), "1\n" if v else "0\n")


def pause_enabled(cfg=None):
    """録画中だけ補正をオフにする。オンだったときだけ目印を置き、オフにしたかを返す"""
    if not get_enabled(cfg):
        return False
    restore_marker_path(cfg).write_text("1\n")
    set_enabled(False, cfg)
    return True


def resume_enabled(cfg=None):
    """pause_enabled で止めた補正を戻す。目印が無ければ(録画中に利用者が切り替えた など)何もしない"""
    m = restore_marker_path(cfg)
    if not m.exists():
        return False
    set_enabled(True, cfg)
    m.unlink(missing_ok=True)
    return True


def cancel_resume(cfg=None):
    """利用者が自分でオン/オフを切り替えたときは、録画の終わりに上書きしない"""
    restore_marker_path(cfg).unlink(missing_ok=True)


# ---------- ドライバーが受け取った生の値(共有メモリ) ----------
# driver/src/hook.hpp の RawShared と同じ配置
RAW_SHM_NAME = "TriggerCrosstalkFix_Raw"
RAW_HEAD_FMT = "<II"
RAW_HAND_FMT = "<fffIQ"
RAW_FMT = RAW_HEAD_FMT + RAW_HAND_FMT[1:] * 2
RAW_MAGIC = 0x52434454
RAW_SEQLOCK_VERSION = 2  # これ以上のドライバーは seq を奇数=書き込み中、偶数=書き終わり として使う
RAW_RING_VERSION = 3  # これ以上のドライバーは table.txt の ring 行(位置依存の追加のずれ)を読める
RAW_DRIFT_VERSION = 4  # これ以上のドライバーは table.txt の dz / drift_* 行(デッドゾーンと頭打ちを入れた補正)を使う
RAW_FRESH_MS = 500  # これより古い値は使わない(SteamVR が止まった、コントローラーが寝た など)


class RawShm:
    """SteamVR から読める値はドライバーが補正したあとの値なので、補正前の値はドライバーから直接もらう"""

    def __init__(self):
        self.mm = None
        if os.name != "nt":
            return
        try:
            import ctypes
            import mmap
            # ドライバーより先に開いても、同じ名前なので後からドライバーが同じ領域に書く
            self.mm = mmap.mmap(-1, struct.calcsize(RAW_FMT), tagname=RAW_SHM_NAME)
            self.tick = ctypes.windll.kernel32.GetTickCount64
            self.tick.restype = ctypes.c_uint64
        except Exception:
            self.mm = None

    def _read_hand(self, off, seqlock):
        size = struct.calcsize(RAW_HAND_FMT)
        seq_off = off + 12
        for _ in range(8):
            if seqlock:
                s1 = struct.unpack_from("<I", self.mm, seq_off)[0]
                if s1 & 1:  # 書き込み中
                    continue
            v = struct.unpack(RAW_HAND_FMT, self.mm[off:off + size])
            if not seqlock or struct.unpack_from("<I", self.mm, seq_off)[0] == s1 == v[3]:
                return v
        return None  # 書き込みとぶつかり続けた。次の周期で読み直せばよい

    def version(self):
        """動いているドライバーの共有メモリの version。ドライバーが無ければ None"""
        if self.mm is None:
            return None
        magic, version = struct.unpack_from(RAW_HEAD_FMT, self.mm, 0)
        return version if magic == RAW_MAGIC else None

    def get(self, hand):
        """(raw_x, raw_y, trigger) か None"""
        if self.mm is None:
            return None
        magic, version = struct.unpack_from(RAW_HEAD_FMT, self.mm, 0)
        if magic != RAW_MAGIC:
            return None
        off = struct.calcsize(RAW_HEAD_FMT) + struct.calcsize(RAW_HAND_FMT) * HANDS.index(hand)
        v = self._read_hand(off, version >= RAW_SEQLOCK_VERSION)
        if v is None:
            return None
        rx, ry, trig, _seq, tick = v
        if tick == 0 or self.tick() - tick > RAW_FRESH_MS:
            return None
        return rx, ry, trig
