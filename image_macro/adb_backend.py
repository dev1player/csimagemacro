from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

import cv2
import numpy as np
from ppadb.client import Client as AdbClient


class AdbError(RuntimeError):
    pass


class AdbBackend:
    """ADB backend with emulator-aware ADB discovery.

    ADB resolution order in auto mode:
      1) bundled tools/adb/adb.exe beside the app
      2) ADB found inside the selected emulator's running/install directory
      3) known common install locations for the selected emulator
      4) adb from PATH

    A manually selected ADB executable always has priority.
    """

    KNOWN_PLAYER_ENDPOINTS = {
        "auto": [
            "127.0.0.1:16384", "127.0.0.1:16416",
            "127.0.0.1:5555", "127.0.0.1:5557", "emulator-5554",
            "127.0.0.1:62001", "127.0.0.1:62025",
            "127.0.0.1:21503", "127.0.0.1:21513",
        ],
        "mumu": ["127.0.0.1:16384", "127.0.0.1:16416"],
        "ldplayer": ["127.0.0.1:5555", "127.0.0.1:5557", "emulator-5554"],
        "bluestacks": ["127.0.0.1:5555", "127.0.0.1:5557", "emulator-5554"],
        "nox": ["127.0.0.1:62001", "127.0.0.1:62025"],
        "memu": ["127.0.0.1:21503", "127.0.0.1:21513"],
        "custom": [],
    }

    PLAYER_LABELS = {
        "auto": "자동 검색",
        "mumu": "MuMu",
        "ldplayer": "LDPlayer",
        "bluestacks": "BlueStacks",
        "nox": "Nox",
        "memu": "MEmu",
        "custom": "기타 / 직접 입력",
    }

    # Running process names used only to locate the install directory.
    PLAYER_PROCESS_NAMES = {
        "mumu": {"mumunxmain.exe", "mumuplayer.exe", "nemuplayer.exe", "mumumanager.exe"},
        "ldplayer": {"dnplayer.exe", "ldplayer.exe", "ldconsole.exe", "ldmultiplayer.exe"},
        "bluestacks": {"hd-player.exe", "hd-agent.exe", "bluestacks.exe", "bluestacksservices.exe"},
        "nox": {"nox.exe", "noxvmhandle.exe", "noxconsole.exe"},
        "memu": {"memu.exe", "memuconsole.exe", "memuhyperv.exe"},
    }

    # Some players rename their adb client.
    ADB_FILENAMES = ("adb.exe", "HD-Adb.exe", "nox_adb.exe", "adb")

    @classmethod
    def player_choices(cls) -> list[tuple[str, str]]:
        return [(key, cls.PLAYER_LABELS[key]) for key in
                ("auto", "mumu", "ldplayer", "bluestacks", "nox", "memu", "custom")]

    @classmethod
    def suggested_endpoints(cls, player_key: str) -> list[str]:
        player_key = player_key if player_key in cls.KNOWN_PLAYER_ENDPOINTS else "auto"
        seen = set()
        result = []
        for item in cls.KNOWN_PLAYER_ENDPOINTS.get(player_key, []):
            if item not in seen:
                seen.add(item)
                result.append(item)
        return result

    def __init__(self, adb_path: str | None = None, server_host: str = "127.0.0.1", server_port: int = 5037):
        self.manual_adb_path = os.path.abspath(adb_path) if adb_path else None
        self.adb_path: str | None = None
        self.adb_source: str = "미검색"
        self.player_key: str = "auto"
        self.server_host = server_host
        self.server_port = server_port
        self.client: Optional[AdbClient] = None
        self.device = None
        self.resolve_adb_path()

    # ---------- ADB discovery ----------

    def set_player(self, player_key: str) -> None:
        old_path = self.adb_path
        self.player_key = player_key if player_key in self.PLAYER_LABELS else "auto"
        if not self.manual_adb_path:
            self.resolve_adb_path(force=True)
        if self.adb_path != old_path:
            self.client = None
            self.device = None

    def set_manual_adb_path(self, path: str | None) -> None:
        path = (path or "").strip().strip('"')
        if path:
            full = os.path.abspath(path)
            if not os.path.isfile(full):
                raise AdbError(f"ADB 실행 파일을 찾을 수 없습니다:\n{full}")
            self.manual_adb_path = full
            self.adb_path = full
            self.adb_source = "직접 지정"
        else:
            self.manual_adb_path = None
            self.resolve_adb_path(force=True)
        self.client = None
        self.device = None

    def _app_root(self) -> Path:
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        return Path(__file__).resolve().parents[1]

    def _bundled_adb_candidates(self) -> list[Path]:
        root = self._app_root()
        candidates = [
            root / "tools" / "adb" / "adb.exe",
            root / "tools" / "platform-tools" / "adb.exe",
            root / "adb" / "adb.exe",
            root / "adb.exe",
        ]
        return [p for p in candidates if p.is_file()]

    def _powershell_process_paths(self) -> list[tuple[str, str]]:
        if sys.platform != "win32":
            return []
        ps = shutil.which("powershell") or shutil.which("powershell.exe")
        if not ps:
            return []
        cmd = (
            "Get-CimInstance Win32_Process | "
            "Where-Object {$_.ExecutablePath -ne $null} | "
            "Select-Object Name,ExecutablePath | ConvertTo-Json -Compress"
        )
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            out = subprocess.check_output(
                [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                text=True, encoding="utf-8", errors="ignore", stderr=subprocess.DEVNULL,
                creationflags=flags, timeout=5,
            ).strip()
            if not out:
                return []
            data = json.loads(out)
            if isinstance(data, dict):
                data = [data]
            result = []
            for item in data:
                name = str(item.get("Name") or "")
                path = str(item.get("ExecutablePath") or "")
                if name and path:
                    result.append((name, path))
            return result
        except Exception:
            return []

    def _running_player_dirs(self, player_key: str) -> list[Path]:
        rows = self._powershell_process_paths()
        keys = [player_key] if player_key not in ("auto", "custom") else list(self.PLAYER_PROCESS_NAMES.keys())
        wanted = set()
        for key in keys:
            wanted.update(x.lower() for x in self.PLAYER_PROCESS_NAMES.get(key, set()))
        result: list[Path] = []
        seen = set()
        for name, executable in rows:
            if name.lower() not in wanted:
                continue
            folder = Path(executable).resolve().parent
            for candidate in (folder, folder.parent):
                norm = str(candidate).lower()
                if norm not in seen and candidate.exists():
                    seen.add(norm)
                    result.append(candidate)
        return result

    def _common_install_dirs(self, player_key: str) -> list[Path]:
        if sys.platform != "win32":
            return []
        env = os.environ
        roots = [
            Path(env.get("PROGRAMFILES", r"C:\Program Files")),
            Path(env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
            Path(env.get("LOCALAPPDATA", "")),
        ]
        names = {
            "mumu": ["Netease\\MuMuPlayerGlobal-12.0", "Netease\\MuMuPlayer-12.0", "MuMuPlayerGlobal", "MuMuPlayer"],
            "ldplayer": ["LDPlayer", "LDPlayer9", "dnplayerext2"],
            "bluestacks": ["BlueStacks_nxt", "BlueStacks"],
            "nox": ["Nox", "Bignox\\BigNoxVM\\RT"],
            "memu": ["Microvirt\\MEmu", "Microvirt"],
        }
        keys = [player_key] if player_key not in ("auto", "custom") else list(names.keys())
        result: list[Path] = []
        seen = set()
        for key in keys:
            for root in roots:
                if not str(root):
                    continue
                for rel in names.get(key, []):
                    p = root / Path(rel)
                    norm = str(p).lower()
                    if norm not in seen and p.exists():
                        seen.add(norm)
                        result.append(p)
        return result

    def _search_adb_under(self, root: Path, max_depth: int = 4) -> list[Path]:
        """Search a detected player directory only; avoids scanning whole drives."""
        if not root.exists() or not root.is_dir():
            return []
        names = {n.lower() for n in self.ADB_FILENAMES}
        found: list[Path] = []
        root_depth = len(root.parts)
        try:
            for current, dirs, files in os.walk(root):
                cur = Path(current)
                depth = len(cur.parts) - root_depth
                if depth >= max_depth:
                    dirs[:] = []
                # skip bulky virtual-disk/data directories
                dirs[:] = [d for d in dirs if d.lower() not in {
                    "vms", "vm", "data", "userdata", "cache", "logs", "log", "temp", "tmp"
                }]
                for fn in files:
                    if fn.lower() in names:
                        found.append(cur / fn)
        except (PermissionError, OSError):
            pass
        return found

    def find_adb_candidates(self, player_key: str | None = None) -> list[tuple[str, str]]:
        key = player_key or self.player_key
        result: list[tuple[str, str]] = []
        seen = set()

        def add(path: Path | str | None, source: str):
            if not path:
                return
            p = Path(path)
            try:
                if not p.is_file():
                    return
                full = str(p.resolve())
            except OSError:
                return
            norm = full.lower()
            if norm not in seen:
                seen.add(norm)
                result.append((full, source))

        if self.manual_adb_path:
            add(self.manual_adb_path, "직접 지정")

        for p in self._bundled_adb_candidates():
            add(p, "프로그램에 포함")

        for folder in self._running_player_dirs(key):
            for p in self._search_adb_under(folder):
                add(p, f"실행 중 앱플레이어: {folder}")

        for folder in self._common_install_dirs(key):
            for p in self._search_adb_under(folder):
                add(p, f"설치 폴더: {folder}")

        path_adb = shutil.which("adb") or shutil.which("adb.exe")
        if path_adb:
            add(path_adb, "PATH")

        return result

    def resolve_adb_path(self, force: bool = False) -> str | None:
        if self.manual_adb_path and os.path.isfile(self.manual_adb_path):
            self.adb_path = self.manual_adb_path
            self.adb_source = "직접 지정"
            return self.adb_path
        if not force and self.adb_path and os.path.isfile(self.adb_path):
            return self.adb_path
        candidates = self.find_adb_candidates(self.player_key)
        if candidates:
            self.adb_path, self.adb_source = candidates[0]
        else:
            self.adb_path = None
            self.adb_source = "찾지 못함"
        return self.adb_path

    def adb_status(self) -> str:
        if self.adb_path:
            return f"{self.adb_source}: {self.adb_path}"
        return "ADB를 찾지 못함"

    # ---------- ADB communication ----------

    def start_server(self) -> None:
        adb_path = self.resolve_adb_path()
        if not adb_path:
            raise AdbError(
                "adb.exe를 찾지 못했습니다.\n\n"
                "앱플레이어를 실행한 뒤 새로고침하거나, [ADB 설정]에서 adb.exe를 직접 지정하세요.\n"
                "프로그램과 함께 배포하려면 tools\\adb\\ 폴더에 platform-tools의 adb.exe와 관련 DLL을 넣을 수 있습니다."
            )
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        subprocess.run(
            [adb_path, "start-server"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            check=False,
        )
        self.client = AdbClient(host=self.server_host, port=self.server_port)

    def ensure_client(self) -> AdbClient:
        if self.client is None:
            self.start_server()
        assert self.client is not None
        return self.client

    def list_devices(self) -> list[str]:
        client = self.ensure_client()
        return [d.serial for d in client.devices()]

    def connect(self, endpoint: str):
        endpoint = endpoint.strip()
        if not endpoint:
            raise AdbError("연결할 ADB 디바이스/endpoint를 입력하세요.")
        client = self.ensure_client()

        if ":" in endpoint and not endpoint.startswith("emulator-"):
            host, port_text = endpoint.rsplit(":", 1)
            try:
                port = int(port_text)
                client.remote_connect(host, port)
            except ValueError:
                pass

        device = client.device(endpoint)
        if device is None:
            devices = client.devices()
            for candidate in devices:
                if candidate.serial == endpoint:
                    device = candidate
                    break
        if device is None:
            raise AdbError(f"ADB 디바이스 연결 실패: {endpoint}")

        self.device = device
        return device

    def disconnect(self) -> None:
        self.device = None

    def require_device(self):
        if self.device is None:
            raise AdbError("연결된 ADB 디바이스가 없습니다.")
        return self.device

    def screencap(self) -> np.ndarray:
        device = self.require_device()
        raw = device.screencap()
        arr = np.frombuffer(raw, dtype=np.uint8)
        image = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if image is None:
            raise AdbError("화면 캡처 디코딩에 실패했습니다.")
        return image

    def tap(self, x: int, y: int) -> None:
        self.require_device().shell(f"input tap {int(x)} {int(y)}")

    def hold(self, x: int, y: int, duration_ms: int) -> None:
        self.require_device().shell(
            f"input swipe {int(x)} {int(y)} {int(x)} {int(y)} {max(1, int(duration_ms))}"
        )

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        self.require_device().shell(
            f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {max(1, int(duration_ms))}"
        )

    def keyevent(self, keycode: int) -> None:
        self.require_device().shell(f"input keyevent {int(keycode)}")

    def text(self, value: str) -> None:
        escaped = value.replace(" ", "%s")
        self.require_device().shell(f"input text {escaped}")
