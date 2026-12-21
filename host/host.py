"""Fast Dowl host.

Один exe, два режима:
  * запуск двойным щелчком  -> установка «на месте»: рядом с host.exe появляются
    extension\\ (расширение) и bin\\ (yt-dlp, ffmpeg, deno), хост регистрируется в Chrome;
  * запуск из Chrome (аргумент chrome-extension://...) -> Native Messaging хост;
  * host.exe --uninstall -> удаление.
"""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import uuid
import winreg
import zipfile
from ctypes import wintypes
from pathlib import Path



def resource_path(rel: str) -> Path:
    """Файлы, встроенные в exe (PyInstaller), или из исходников при запуске host.py."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / rel


def _bundled_version() -> str:
    # Единственный источник версии — manifest.json встроенного расширения.
    try:
        return json.loads(resource_path("extension/manifest.json").read_text(encoding="utf-8"))["version"]
    except Exception:
        return "0.0.0"


VERSION = _bundled_version()
HOST_NAME = "com.fastdowl.host"
EXTENSION_ID = "ahijhopahionahgkajdbidlbmdmfhiah"
# Всё живёт рядом с host.exe (портативно). При запуске из исходников — в dist\.
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent.parent / "dist"
HOST_EXE = Path(sys.executable).resolve()
BIN_DIR = APP_DIR / "bin"
EXT_DIR = APP_DIR / "extension"
LOG_FILE = APP_DIR / "host.log"
TMP_DIR = APP_DIR / "tmp"
UPDATE_STAMP = APP_DIR / "ytdlp_update.stamp"
UPDATE_INTERVAL = 24 * 3600
SELF_UPDATE_STAMP = APP_DIR / "self_update.stamp"

# ---- самообновление с GitHub Releases
GITHUB_REPO = "sakpanovd-dot/fast_dowl"
# Для тестов можно подменить источник: FASTDOWL_UPDATE_URL=http://127.0.0.1:8000
UPDATE_OVERRIDE = os.environ.get("FASTDOWL_UPDATE_URL", "").rstrip("/")
UPDATE_BASE = UPDATE_OVERRIDE or f"https://github.com/{GITHUB_REPO}/releases/latest/download"
TRUSTED_DOWNLOAD_PREFIX = UPDATE_OVERRIDE or f"https://github.com/{GITHUB_REPO}/releases/download/"
# Открытый ключ подписи релизов (RSA-3072). Закрытый хранится только у автора (keys/update_signing.pem).
# Хост ставит обновление, только если update.json подписан этим ключом — взлом аккаунта GitHub
# сам по себе не позволит подсунуть чужой exe.
UPDATE_PUBKEY_N = int("0xf86b078bd1a324fee3f1ff4ef3810ce5dcd6fde25f05cde88b5bc192821667569574c86e2d66f9daafa680a039337583ac47e5bfb0826ef7ac47e9c970aeda7206d1b75bddc36e587365ec84ab3d1e6a13c847dc8a7a8183d835bc34ed0b91153d0853cfb884081280bc234431b586d0a39541dcb570f730b6f73bd92ad25f1ef54af12a1a2ecc524cf27c38d5ce9e0f25c9465d97e606f5db58a90d047c3558a643a497c71bb6f334e3c0351841c55c8461a240f1eadba78f15fb5df4e51dbcdb3765b17d423fe457f28729958ff0adcb662e6cc1c9bb5aab6fb29f6147bb151c07bf1dfbd5c7b46a56d06f885a2e7f90184dcfb6e9db942b166baa7f6a9aa452824d86c68e17e66873116d244ec853fa74eedd5b3d0d5170daf4857136bde091411ddc12e90972201e461127992a2a96b308b90d19276de3e85aedbd8a1cba6415e19868fd0a8411a798adb9feb47854b93f660a76a280cd934a3986c7872d959fb657f5e95a7369da69c8048a8180811aadb0b079822c0d55de98dafb903b", 16)
UPDATE_PUBKEY_E = 65537

YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
FFMPEG_URL = "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"
DENO_URL = "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip"

YTDLP = BIN_DIR / "yt-dlp.exe"
FFMPEG = BIN_DIR / "ffmpeg.exe"
FFPROBE = BIN_DIR / "ffprobe.exe"
DENO = BIN_DIR / "deno.exe"

CREATE_NO_WINDOW = 0x08000000
BELOW_NORMAL_PRIORITY = 0x00004000
# Дочерние процессы не должны наследовать stdin/stdout хоста: это пайпы Chrome.
# Иначе на Windows ребёнок блокируется, пока главный поток читает stdin.
NO_STDIO = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
REG_PATHS = [
    r"Software\Google\Chrome\NativeMessagingHosts",
    r"Software\Microsoft\Edge\NativeMessagingHosts",
]

# Пресеты форматов: предпочитаем H.264 + AAC, чтобы mp4 открывался везде (WhatsApp, Telegram).
# Instagram отдаёт готовый H.264 с неизвестными кодеком и высотой, а раздельные дорожки там в VP9,
# поэтому «неизвестный» mp4 (=? и <=?) стоит раньше чужих кодеков. Что вышло, проверяет make_compatible().
def _video_format(h: int | None) -> str:
    lim = f"[height<={h}]" if h else ""
    lim_unknown = f"[height<=?{h}]" if h else ""
    return (
        f"bv*{lim}[vcodec~='^(avc1|h264)']+ba[acodec~='^(mp4a|aac)']/"
        f"b{lim}[ext=mp4][vcodec~='^(avc1|h264)']/"
        f"b{lim_unknown}[ext=mp4][vcodec~=?'^(avc1|h264)']/"
        f"bv*{lim}[ext=mp4]+ba[ext=m4a]/"
        f"b{lim}[ext=mp4]/"
        f"bv*{lim}+ba/b{lim}"
    )


PRESETS = {
    "best": ["-f", _video_format(None), "--merge-output-format", "mp4"],
    "1080": ["-f", _video_format(1080), "--merge-output-format", "mp4"],
    "720": ["-f", _video_format(720), "--merge-output-format", "mp4"],
    "480": ["-f", _video_format(480), "--merge-output-format", "mp4"],
    "audio": ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"],
}


# ---------------------------------------------------------------- utils

def log(*args):
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(a) for a in args) + "\n")
    except OSError:
        pass


def known_folder(guid: str) -> str | None:
    """Путь к известной папке Windows (Загрузки, Рабочий стол) с учётом её переноса."""
    try:
        class GUID(ctypes.Structure):
            _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

        u = uuid.UUID(guid)
        g = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        p = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p)) == 0:
            res = p.value
            ctypes.windll.ole32.CoTaskMemFree(p)
            if res:
                return res
    except Exception:
        pass
    return None


def downloads_dir() -> str:
    """Папка «Загрузки» пользователя."""
    return known_folder("374DE290-123F-4565-9164-39C4925E467B") or str(Path.home() / "Downloads")


def desktop_dir() -> str:
    return known_folder("B4BFCC3A-DB2C-424C-B029-7FE99A87C641") or str(Path.home() / "Desktop")


def http_download(url: str, dest: Path, on_progress=None):
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    req = urllib.request.Request(url, headers={"User-Agent": f"FastDowl/{VERSION}"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            if on_progress:
                on_progress(done, total)
    os.replace(tmp, dest)


def extract_from_zip(zpath: Path, names: list[str], dest_dir: Path):
    """Достаёт файлы с указанными именами из любого места внутри архива."""
    wanted = {n.lower() for n in names}
    found = set()
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            base = info.filename.rsplit("/", 1)[-1].lower()
            if base in wanted:
                with z.open(info) as src, open(dest_dir / base, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                found.add(base)
    missing = wanted - found
    if missing:
        raise RuntimeError(f"В архиве нет: {', '.join(sorted(missing))}")


def ytdlp_version() -> str:
    if not YTDLP.exists():
        return ""
    try:
        out = subprocess.run([str(YTDLP), "--version"], capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=60,
                             creationflags=CREATE_NO_WINDOW)
        return out.stdout.strip()
    except Exception:
        return ""


def missing_deps() -> list[str]:
    res = []
    if not YTDLP.exists():
        res.append("yt-dlp")
    if not (FFMPEG.exists() and FFPROBE.exists()):
        res.append("ffmpeg")
    if not DENO.exists():
        res.append("deno")
    return res


def install_deps(report):
    """Скачивает недостающие компоненты. report(text) — сообщение о ходе."""
    BIN_DIR.mkdir(parents=True, exist_ok=True)

    def prog(name):
        last = [0.0]

        def cb(done, total):
            now = time.time()
            if now - last[0] < 0.5 and done != total:
                return
            last[0] = now
            mb = done / 1048576
            if total:
                report(f"Скачиваю {name}: {mb:.1f} / {total / 1048576:.1f} МБ")
            else:
                report(f"Скачиваю {name}: {mb:.1f} МБ")
        return cb

    if not YTDLP.exists():
        http_download(YTDLP_URL, YTDLP, prog("yt-dlp"))
        UPDATE_STAMP.write_text(str(time.time()))
    if not (FFMPEG.exists() and FFPROBE.exists()):
        z = BIN_DIR / "ffmpeg.zip"
        http_download(FFMPEG_URL, z, prog("ffmpeg"))
        report("Распаковываю ffmpeg…")
        extract_from_zip(z, ["ffmpeg.exe", "ffprobe.exe"], BIN_DIR)
        z.unlink(missing_ok=True)
    if not DENO.exists():
        z = BIN_DIR / "deno.zip"
        http_download(DENO_URL, z, prog("deno"))
        report("Распаковываю deno…")
        extract_from_zip(z, ["deno.exe"], BIN_DIR)
        z.unlink(missing_ok=True)


def update_ytdlp_if_stale(report) -> bool:
    """Раз в сутки: yt-dlp -U. Возвращает True, если проверка выполнялась."""
    try:
        last = float(UPDATE_STAMP.read_text())
    except (OSError, ValueError):
        last = 0
    if time.time() - last < UPDATE_INTERVAL:
        return False
    report("Проверяю обновления yt-dlp…")
    try:
        r = subprocess.run([str(YTDLP), "-U"], capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=300,
                           creationflags=CREATE_NO_WINDOW, encoding="utf-8", errors="replace")
        log("yt-dlp -U:", r.returncode, r.stdout.strip(), r.stderr.strip())
        UPDATE_STAMP.write_text(str(time.time()))
    except Exception as e:
        log("yt-dlp -U failed:", e)
    return True


# ---------------------------------------------------------------- самообновление

def parse_version(v: str) -> tuple:
    try:
        return tuple(int(x) for x in v.strip().split("."))
    except ValueError:
        return (0,)


def rsa_verify(data: bytes, sig: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 + SHA-256 на чистом Python."""
    k = (UPDATE_PUBKEY_N.bit_length() + 7) // 8
    if len(sig) != k:
        return False
    em = pow(int.from_bytes(sig, "big"), UPDATE_PUBKEY_E, UPDATE_PUBKEY_N).to_bytes(k, "big")
    t = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(data).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


def http_get(url: str, limit: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"FastDowl/{VERSION}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError(f"Слишком большой ответ: {url}")
    return data


def can_self_update() -> bool:
    return getattr(sys, "frozen", False) and not is_project_root(APP_DIR)


def cleanup_old_exes():
    for p in APP_DIR.glob("host.old*.exe"):
        try:
            p.unlink()
        except OSError:
            pass  # ещё запущен — удалим в следующий раз
    (APP_DIR / "host.new.exe").unlink(missing_ok=True)


def check_self_update(report, force: bool = False) -> str | None:
    """Раз в сутки проверяет GitHub Releases. Если есть подписанная новая версия —
    скачивает host.exe и подменяет текущий (запущенный exe можно переименовать).
    Возвращает новую версию, если подмена произошла."""
    if not can_self_update():
        return None
    if not force and not UPDATE_OVERRIDE:
        try:
            if time.time() - float(SELF_UPDATE_STAMP.read_text()) < UPDATE_INTERVAL:
                return None
        except (OSError, ValueError):
            pass

    meta_raw = http_get(f"{UPDATE_BASE}/update.json", 64 * 1024)
    sig = http_get(f"{UPDATE_BASE}/update.json.sig", 4096)
    if not rsa_verify(meta_raw, sig):
        raise RuntimeError("подпись update.json неверна — обновление отклонено")
    meta = json.loads(meta_raw.decode("utf-8"))
    new_ver = str(meta["version"])
    if parse_version(new_ver) <= parse_version(VERSION):
        log("self-update: up to date", VERSION, "latest", new_ver)
        SELF_UPDATE_STAMP.write_text(str(time.time()))
        return None

    url = str(meta["url"])
    if not url.startswith(TRUSTED_DOWNLOAD_PREFIX):
        raise RuntimeError(f"недоверенный адрес обновления: {url}")
    report(f"Обновляю Fast Dowl {VERSION} → {new_ver}…")
    new_exe = APP_DIR / "host.new.exe"
    http_download(url, new_exe)
    data = new_exe.read_bytes()
    if len(data) != int(meta["size"]) or hashlib.sha256(data).hexdigest() != str(meta["sha256"]).lower():
        new_exe.unlink(missing_ok=True)
        raise RuntimeError("контрольная сумма host.exe не совпала — обновление отклонено")

    old = APP_DIR / f"host.old-{int(time.time())}.exe"
    os.replace(HOST_EXE, old)
    try:
        os.replace(new_exe, HOST_EXE)
    except OSError:
        os.replace(old, HOST_EXE)  # откат
        raise
    log("self-update: installed", new_ver)
    # Отметку пишем только после успеха: прерванная загрузка повторится при следующем запуске.
    SELF_UPDATE_STAMP.write_text(str(time.time()))
    return new_ver


def sync_extension() -> bool:
    """Если расширение в папке старее встроенного — обновляет файлы. True, если обновило."""
    if not getattr(sys, "frozen", False) or is_project_root(APP_DIR):
        return False
    try:
        cur = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8")).get("version", "")
    except Exception:
        cur = ""
    if cur == VERSION:
        return False
    src = resource_path("extension")
    shutil.copytree(src, EXT_DIR, dirs_exist_ok=True)
    # удалить файлы, которых нет в новой версии
    keep = {p.relative_to(src) for p in src.rglob("*")}
    for p in sorted(EXT_DIR.rglob("*"), reverse=True):
        if p.relative_to(EXT_DIR) not in keep:
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
    log("extension synced", cur, "->", VERSION)
    return True


# ---------------------------------------------------------------- native messaging host

class Host:
    def __init__(self):
        self.out_lock = threading.Lock()
        self.tasks: dict[str, subprocess.Popen] = {}
        self.cancelled: set[str] = set()
        self.tasks_lock = threading.Lock()
        self.deps_ready = threading.Event()
        self.deps_error: str | None = None
        self.ytdlp_ver = ""

    # --- протокол: 4 байта длины (little-endian) + JSON в UTF-8
    def send(self, msg: dict):
        data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        with self.out_lock:
            sys.stdout.buffer.write(struct.pack("<I", len(data)) + data)
            sys.stdout.buffer.flush()

    def read(self):
        raw = sys.stdin.buffer.read(4)
        if len(raw) < 4:
            return None
        (n,) = struct.unpack("<I", raw)
        data = sys.stdin.buffer.read(n)
        if len(data) < n:
            return None
        return json.loads(data.decode("utf-8"))

    # --- подготовка компонентов (при каждом старте хоста)
    def prepare(self):
        def report(text):
            self.send({"type": "deps", "ready": False, "message": text})

        try:
            if sync_extension():
                self.send({"type": "ext_updated", "version": VERSION})
        except Exception:
            log("sync_extension failed:", traceback.format_exc())

        try:
            if missing_deps():
                install_deps(report)
            update_ytdlp_if_stale(report)
            self.ytdlp_ver = ytdlp_version()
            self.deps_error = None
        except Exception as e:
            log("prepare failed:", traceback.format_exc())
            self.deps_error = f"Не удалось скачать компоненты: {e}"
        self.deps_ready.set()
        if self.deps_error:
            self.send({"type": "deps", "ready": False, "message": self.deps_error})
        else:
            self.send({"type": "deps", "ready": True, "message": "", "ytdlp": self.ytdlp_ver})

        # Самообновление — после подготовки, чтобы не задерживать скачивания.
        try:
            # Пока качается новый host.exe, расширение не должно закрывать соединение.
            new_ver = check_self_update(lambda text: self.send({"type": "self_update", "busy": True, "message": text}))
            if new_ver:
                self.send({"type": "host_updated", "version": new_ver})
        except Exception as e:
            log("self-update failed:", e)
        finally:
            self.send({"type": "self_update", "busy": False})

    def run(self):
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
        # Остатки куки-файлов от прошлых запусков (если хост был убит).
        shutil.rmtree(TMP_DIR, ignore_errors=True)
        cleanup_old_exes()
        threading.Thread(target=self.prepare, daemon=True).start()
        try:
            while True:
                msg = self.read()
                if msg is None:
                    break
                try:
                    self.handle(msg)
                except Exception as e:
                    log("handle error:", traceback.format_exc())
                    if msg.get("id"):
                        self.send({"type": "error", "id": msg["id"], "message": str(e)})
        finally:
            # Chrome закрыл соединение — гасим всё, что запустили.
            with self.tasks_lock:
                procs = list(self.tasks.values())
            for p in procs:
                kill_tree(p.pid)

    def handle(self, msg: dict):
        t = msg.get("type")
        if t == "hello":
            ready = self.deps_ready.is_set() and not self.deps_error
            self.send({
                "type": "hello",
                "version": VERSION,
                "ready": ready,
                "ytdlp": self.ytdlp_ver,
                "default_dir": downloads_dir(),
                "message": self.deps_error or ("" if ready else "Подготовка компонентов…"),
            })
        elif t == "download":
            threading.Thread(target=self.download, args=(msg,), daemon=True).start()
        elif t == "cancel":
            tid = msg.get("id")
            with self.tasks_lock:
                self.cancelled.add(tid)
                p = self.tasks.get(tid)
            if p:
                kill_tree(p.pid)
            else:
                self.send({"type": "cancelled", "id": tid})
        elif t == "pickdir":
            threading.Thread(target=self.pickdir, args=(msg.get("current") or "",), daemon=True).start()
        elif t == "open":
            path = msg.get("path") or ""
            if path and os.path.exists(path):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)], **NO_STDIO)
            elif path:
                d = os.path.dirname(path)
                if os.path.isdir(d):
                    subprocess.Popen(["explorer", os.path.normpath(d)], **NO_STDIO)

    def pickdir(self, current: str):
        script = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$f = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$f.Description = 'Куда сохранять видео';"
            "$f.ShowNewFolderButton = $true;"
            f"$f.SelectedPath = $env:FD_CUR;"
            "$w = New-Object System.Windows.Forms.Form -Property @{TopMost=$true};"
            "if ($f.ShowDialog($w) -eq 'OK') { [Console]::OutputEncoding=[Text.Encoding]::UTF8; Write-Output $f.SelectedPath }"
        )
        env = dict(os.environ, FD_CUR=current)
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], capture_output=True, stdin=subprocess.DEVNULL,
                               env=env, creationflags=CREATE_NO_WINDOW, timeout=600)
            path = r.stdout.decode("utf-8", "replace").strip()
        except Exception as e:
            log("pickdir failed:", e)
            path = ""
        self.send({"type": "pickdir", "path": path})

    def download(self, msg: dict):
        """Куки YouTube из браузера кладём во временный файл только на время работы yt-dlp."""
        cookie_file = None
        try:
            text = msg.get("cookies") or ""
            if text.startswith("# Netscape HTTP Cookie File"):
                TMP_DIR.mkdir(parents=True, exist_ok=True)
                cookie_file = TMP_DIR / f"cookies-{uuid.uuid4().hex}.txt"
                cookie_file.write_text(text, encoding="utf-8")
            self._download(msg, ["--cookies", str(cookie_file)] if cookie_file else [])
        finally:
            if cookie_file:
                cookie_file.unlink(missing_ok=True)

    def _download(self, msg: dict, cookie_args: list[str]):
        tid = msg["id"]
        url = msg.get("url", "")
        preset = msg.get("preset", "best")
        out_dir = (msg.get("dir") or "").strip() or downloads_dir()

        if not re.match(r"^https?://[^\s/]+", url):
            self.send({"type": "error", "id": tid, "message": "Некорректная ссылка"})
            return
        if preset not in PRESETS:
            self.send({"type": "error", "id": tid, "message": f"Неизвестный пресет {preset}"})
            return
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as e:
            self.send({"type": "error", "id": tid, "message": f"Нет доступа к папке {out_dir}: {e}"})
            return

        if not self.deps_ready.is_set():
            self.send({"type": "progress", "id": tid, "status": "preparing", "percent": 0})
            self.deps_ready.wait()
        if self.deps_error:
            self.send({"type": "error", "id": tid, "message": self.deps_error})
            return

        cmd = [
            str(YTDLP),
            "--no-playlist",
            "--no-mtime",
            "--windows-filenames",
            "--ffmpeg-location", str(BIN_DIR),
            "--js-runtimes", f"deno:{DENO}",
            "-P", out_dir,
            "-o", "%(title).150B [%(id)s].%(ext)s",
            "--newline", "--progress",
            "--progress-template",
            "download:FDLP|%(progress.status)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
            "%(progress.total_bytes_estimate)s|%(progress._speed_str)s|%(progress._eta_str)s|%(info.vcodec)s",
            "--print", "video:FDLINFO|%(id)s|%(title)s",
            "--print", "after_move:FDLFILE|%(filepath)s",
            *cookie_args,
            *PRESETS[preset],
            "--", url,
        ]
        log("run:", tid, url, preset, out_dir, "cookies" if cookie_args else "no cookies")
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        env["PATH"] = str(BIN_DIR) + os.pathsep + env.get("PATH", "")
        with self.tasks_lock:
            if tid in self.cancelled:
                self.send({"type": "cancelled", "id": tid})
                return
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                 env=env, creationflags=CREATE_NO_WINDOW)
            self.tasks[tid] = p

        self.send({"type": "progress", "id": tid, "status": "preparing", "percent": 0})
        st = {"file": None, "video_id": None, "errors": [], "last_send": 0.0}

        def handle_line(line: str):
            line = line.rstrip("\r\n")
            if not line:
                return
            if line.startswith("FDLP|"):
                self.on_progress(tid, line, st)
            elif line.startswith("FDLINFO|"):
                _, vid, title = (line.split("|", 2) + ["", ""])[:3]
                st["video_id"] = vid
                self.send({"type": "info", "id": tid, "video_id": vid, "title": title})
            elif line.startswith("FDLFILE|"):
                st["file"] = line.split("|", 1)[1]
            elif line.startswith("ERROR:"):
                st["errors"].append(line[6:].strip())
            elif "[Merger]" in line or "[ExtractAudio]" in line or "[VideoConvertor]" in line:
                self.send({"type": "progress", "id": tid, "status": "processing"})

        def pump(stream):
            for raw in iter(stream.readline, b""):
                try:
                    handle_line(raw.decode("utf-8", "replace"))
                except Exception:
                    log("line error:", traceback.format_exc())

        t_out = threading.Thread(target=pump, args=(p.stdout,), daemon=True)
        t_err = threading.Thread(target=pump, args=(p.stderr,), daemon=True)
        t_out.start()
        t_err.start()
        code = p.wait()
        t_out.join(5)
        t_err.join(5)

        if code == 0 and st["file"] and preset != "audio":
            st["file"] = self.make_compatible(tid, st["file"])

        with self.tasks_lock:
            self.tasks.pop(tid, None)
            was_cancelled = tid in self.cancelled
            self.cancelled.discard(tid)

        log("exit:", tid, code, st["file"], st["errors"][-3:])
        if was_cancelled:
            cleanup_partial(out_dir, st["video_id"])
            self.send({"type": "cancelled", "id": tid})
        elif code == 0 and st["file"]:
            self.send({"type": "done", "id": tid, "file": st["file"]})
        else:
            msg_text = st["errors"][-1] if st["errors"] else f"yt-dlp завершился с кодом {code}"
            self.send({"type": "error", "id": tid, "message": msg_text})

    def make_compatible(self, tid: str, src: str) -> str:
        """Если видео не H.264/AAC в mp4, перекодирует его. При неудаче оставляет исходный файл."""
        tmp = None
        try:
            args, duration = conversion_args(src)
            if not args:
                return src
            stem = os.path.splitext(src)[0]
            tmp, dst = stem + ".temp.mp4", stem + ".mp4"
            log("convert:", tid, src, args)
            with self.tasks_lock:
                if tid in self.cancelled:
                    return src
                # Пониженный приоритет, чтобы компьютер не тормозил.
                p = subprocess.Popen(
                    [str(FFMPEG), "-v", "error", "-nostats", "-progress", "pipe:1", "-y", "-i", src,
                     "-map", "0:V:0", "-map", "0:a:0?", *args, "-movflags", "+faststart", tmp],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    creationflags=CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY)
                self.tasks[tid] = p
            self.send({"type": "progress", "id": tid, "status": "processing", "percent": 0, "stage": "конвертация"})
            tail, last = [], 0.0
            for raw in iter(p.stdout.readline, b""):
                key, _, val = raw.decode("utf-8", "replace").strip().partition("=")
                if key == "out_time_us" and val.isdigit() and duration and time.time() - last > 0.5:
                    last = time.time()
                    pct = min(99.9, round(int(val) / 1e4 / duration, 1))
                    self.send({"type": "progress", "id": tid, "status": "processing", "percent": pct, "stage": "конвертация"})
                elif not val:
                    tail = (tail + [key])[-5:]
            code = p.wait()
            log("convert exit:", tid, code, tail)
            with self.tasks_lock:
                if code or tid in self.cancelled:
                    return src
            if dst != src and os.path.exists(dst):
                dst = stem + " (H.264).mp4"
            os.replace(tmp, dst)
            if dst != src:
                os.remove(src)
            return dst
        except Exception:
            log("convert failed:", traceback.format_exc())
            return src
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def on_progress(self, tid: str, line: str, st: dict):
        parts = line.split("|")
        if len(parts) < 8:
            return
        _, status, done, total, est, speed, eta, vcodec = parts[:8]

        def num(v):
            try:
                return float(v)
            except ValueError:
                return None

        d, tot = num(done), num(total) or num(est)
        pct = round(d / tot * 100, 1) if d is not None and tot else None
        stage = "аудио" if vcodec == "none" else "видео"
        now = time.time()
        if status == "finished":
            self.send({"type": "progress", "id": tid, "status": "processing", "percent": 100, "stage": stage})
            return
        if now - st["last_send"] < 0.4:
            return
        st["last_send"] = now
        clean = lambda s: "" if s.strip() in ("NA", "Unknown", "None") else s.strip()
        self.send({"type": "progress", "id": tid, "status": "downloading", "percent": pct,
                   "stage": stage, "speed": clean(speed), "eta": clean(eta)})


def conversion_args(path: str) -> tuple[list[str], float]:
    """Параметры ffmpeg для H.264/AAC mp4 и длительность. Пустой список — файл уже подходит."""
    r = subprocess.run([str(FFPROBE), "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                       capture_output=True, stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=60)
    info = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video:
        return [], 0.0
    v_ok = video.get("codec_name") == "h264" and video.get("pix_fmt") in ("yuv420p", "yuvj420p")
    a_ok = audio is None or audio.get("codec_name") == "aac"
    if v_ok and a_ok and path.lower().endswith(".mp4"):
        return [], 0.0
    v_args = ["-c:v", "copy"] if v_ok else [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
        # Не больше 1080p: 4K в H.264 телефоны и мессенджеры часто не берут.
        "-vf", "scale=w='min(1920,iw)':h='min(1920,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"]
    a_args = ["-c:a", "copy"] if a_ok else ["-c:a", "aac", "-b:a", "160k", "-ac", "2"]
    try:
        duration = float(info.get("format", {}).get("duration") or 0)
    except ValueError:
        duration = 0.0
    return v_args + a_args, duration


def kill_tree(pid: int):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)


def cleanup_partial(out_dir: str, video_id: str | None):
    """После отмены удаляем только временные файлы этого видео (.part, .ytdl, .fNNN.*)."""
    if not video_id:
        return
    tag = f"[{video_id}]"
    temp_re = re.compile(r"\.(part|ytdl)$|\.part-Frag\d+|\.f\d+[\w-]*\.\w+$|\.temp\.\w+$")
    time.sleep(0.5)  # дать процессам отпустить файлы
    try:
        for name in os.listdir(out_dir):
            if tag in name and temp_re.search(name):
                try:
                    os.remove(os.path.join(out_dir, name))
                except OSError:
                    pass
    except OSError:
        pass


# ---------------------------------------------------------------- install / uninstall

def register():
    manifest = {
        "name": HOST_NAME,
        "description": "Fast Dowl — yt-dlp host",
        "path": str(HOST_EXE),
        "type": "stdio",
        "allowed_origins": [f"chrome-extension://{EXTENSION_ID}/"],
    }
    mpath = APP_DIR / f"{HOST_NAME}.json"
    mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    for base in REG_PATHS:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, f"{base}\\{HOST_NAME}") as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(mpath))


def unregister():
    for base in REG_PATHS:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, f"{base}\\{HOST_NAME}")
        except OSError:
            pass


def pause():
    try:
        input("\nНажмите Enter, чтобы закрыть окно…")
    except EOFError:
        pass


def is_project_root(d: Path) -> bool:
    """host.exe положили в корень проекта: не затираем исходники расширения."""
    return (d / "host" / "host.py").exists() and (d / "extension" / "manifest.json").exists()


# Постоянная папка, куда установщик переносит себя из «Загрузок» / Telegram / рабочего стола.
PERMANENT_DIR = Path.home() / "FastDowl"


def is_transient_dir(d: Path) -> bool:
    """Папки, которые люди чистят: Загрузки (туда же сохраняет Telegram), рабочий стол, Temp."""
    d = d.resolve()
    roots = [downloads_dir(), desktop_dir(), os.environ.get("TEMP", ""), os.environ.get("TMP", "")]
    for r in roots:
        if not r:
            continue
        try:
            d.relative_to(Path(r).resolve())
            return True
        except ValueError:
            pass
    return "telegram desktop" in str(d).lower()


def installed_version(d: Path) -> str:
    try:
        return json.loads((d / "extension" / "manifest.json").read_text(encoding="utf-8")).get("version", "")
    except Exception:
        return ""


def relocate_and_install() -> int:
    """Копирует себя в PERMANENT_DIR и запускает установку оттуда (в этом же окне)."""
    PERMANENT_DIR.mkdir(parents=True, exist_ok=True)
    target = PERMANENT_DIR / "host.exe"
    cur = installed_version(PERMANENT_DIR)
    if target.exists() and cur and parse_version(cur) > parse_version(VERSION):
        print(f"В {PERMANENT_DIR} уже стоит более новая версия {cur} — использую её.\n")
    else:
        if target.exists():
            # Запущенный exe нельзя перезаписать, но можно переименовать.
            try:
                os.replace(target, PERMANENT_DIR / f"host.old-{int(time.time())}.exe")
            except OSError:
                pass
        shutil.copy2(HOST_EXE, target)
    sys.stdout.flush()
    return subprocess.call([str(target), "--from", str(HOST_EXE)])


def find_chrome() -> str | None:
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as k:
                p = winreg.QueryValue(k, None)
                if p and os.path.exists(p):
                    return p
        except OSError:
            pass
    for base in (os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""),
                 os.environ.get("LOCALAPPDATA", "")):
        p = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if base and p.exists():
            return str(p)
    return None


def install(from_path: str | None = None):
    os.system("")  # включить ANSI в консоли
    print(f"=== Fast Dowl {VERSION}: установка ===\n")

    if getattr(sys, "frozen", False) and not from_path and not is_project_root(APP_DIR) \
            and is_transient_dir(APP_DIR):
        print(f"Файл запущен из временной папки ({APP_DIR}).")
        print(f"Устанавливаю в постоянную папку {PERMANENT_DIR}…\n")
        try:
            return relocate_and_install()
        except Exception as e:
            print(f"  Не получилось ({e}). Ставлю прямо здесь.\n")

    print(f"Папка программы: {APP_DIR}\n")

    # 1. расширение
    if is_project_root(APP_DIR):
        print(f"[1/3] Папка проекта: расширение берётся из исходников {EXT_DIR}")
    else:
        print("[1/3] Распаковываю расширение")
        src = resource_path("extension")
        if not src.exists():
            print(f"  Не найдено встроенное расширение ({src})")
            pause()
            return 1
        shutil.rmtree(EXT_DIR, ignore_errors=True)
        shutil.copytree(src, EXT_DIR)

    # 2. регистрация
    print("[2/3] Подключаю к Chrome")
    register()

    # 3. компоненты
    if missing_deps():
        print("[3/3] Скачиваю компоненты (yt-dlp, ffmpeg, deno) — около 260 МБ, пару минут")
    else:
        print("[3/3] Компоненты уже скачаны")
    last_len = [0]

    def report(text):
        pad = max(0, last_len[0] - len(text))
        print("\r  " + text + " " * pad, end="", flush=True)
        last_len[0] = len(text)

    try:
        install_deps(report)
        if last_len[0]:
            print("\r  Готово." + " " * last_len[0])
        UPDATE_STAMP.write_text(str(time.time()))
    except Exception as e:
        print(f"\n  Ошибка: {e}\n  Ничего страшного: программа докачает их при первом скачивании видео.")

    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value $env:FD_P"],
                       env=dict(os.environ, FD_P=str(EXT_DIR)), creationflags=CREATE_NO_WINDOW, timeout=20)
        copied = True
    except Exception:
        copied = False

    from_note = ""
    if from_path:
        from_note = f"\nФайл {Path(from_path).name} в «{Path(from_path).parent.name}» больше не нужен — его можно удалить.\n"

    print(f"""
==============================================================
  Почти готово! Остался один шаг в Chrome (только один раз):
==============================================================

  1. Сейчас откроется Chrome на странице расширений
     (если нет — введите в адресной строке:  chrome://extensions ).
  2. Справа вверху включите переключатель «Режим разработчика».
  3. Нажмите «Загрузить распакованное».
  4. {"В поле «Папка» вставьте путь (Ctrl+V) и нажмите «Выбор папки»." if copied else "Выберите папку:"}
     Путь: {EXT_DIR}
  5. Нажмите на значок пазла справа от адресной строки
     и закрепите Fast Dowl булавкой.

Готово: открывайте видео, жмите на значок, выбирайте качество → «Скачать».
Программа и расширение обновляются сами.

Не перемещайте и не удаляйте папку {APP_DIR}.
Удаление:  "{HOST_EXE}" --uninstall
{from_note}""")
    chrome = find_chrome()
    try:
        if chrome:
            subprocess.Popen([chrome, "chrome://extensions/"], **NO_STDIO)
        else:
            subprocess.Popen(["explorer", str(EXT_DIR)], **NO_STDIO)
    except Exception:
        pass
    pause()
    return 0


def uninstall():
    print("=== Fast Dowl: удаление ===")
    unregister()
    print("Регистрация хоста в Chrome / Edge удалена.")
    # Удаляем только то, что создали сами; host.exe и чужие файлы в папке не трогаем.
    targets = [BIN_DIR, TMP_DIR, APP_DIR / f"{HOST_NAME}.json", LOG_FILE, UPDATE_STAMP]
    if not is_project_root(APP_DIR):
        targets.append(EXT_DIR)
    for t in targets:
        if t.is_dir():
            shutil.rmtree(t, ignore_errors=True)
        elif t.exists():
            t.unlink(missing_ok=True)
        print(f"  удалено: {t}")
    print(f"\nГотово. Удалите расширение на chrome://extensions, затем можно удалить сам {HOST_EXE.name}.")
    pause()
    return 0


def main():
    args = sys.argv[1:]
    if args and args[0].startswith("chrome-extension://"):
        try:
            Host().run()
        except Exception:
            log("fatal:", traceback.format_exc())
        return 0
    if "--uninstall" in args:
        return uninstall()
    from_path = args[args.index("--from") + 1] if "--from" in args and len(args) > args.index("--from") + 1 else None
    return install(from_path)


if __name__ == "__main__":
    sys.exit(main() or 0)
