"""Windows notes at start (docs/m5-spectator.md 4.5, 9.11). Read-only.

- Network profile: a Wi-Fi marked "Public" blocks phones (warn).
- Firewall: a Block rule on this Python executable blocks phones (warn).
- Database location: a OneDrive folder or a network (UNC) path can break
  SQLite's write-ahead log (warn, suggest --db).
- Keeping the PC awake while the broadcast runs and a screen watches:
  SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED), valid only
  while the thread that set it lives (the main thread does it).

Elsewhere the checks are skipped.
"""

import os
import subprocess
import sys

IS_WINDOWS = sys.platform == "win32"
PS_TIMEOUT_S = 10.0

PROFILE_COMMAND = (
    "Get-NetConnectionProfile | ForEach-Object { $_.InterfaceAlias + '|' + $_.NetworkCategory }"
)


def _decode(raw):
    """PowerShell output: UTF-8 (asked for below), else the console's code
    page (Windows PowerShell 5.1 writes cp949 on a Korean Windows)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    for encoding in ("mbcs", "cp949"):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


def _powershell(command):
    command = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + command
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=PS_TIMEOUT_S,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return _decode(done.stdout)


def python_executables():
    """The programs a firewall rule may name for this server: the running
    interpreter and, in a venv, the base python.exe that actually listens
    (.venv\\Scripts\\python.exe only starts it)."""
    out = []
    for path in (sys.executable, getattr(sys, "_base_executable", None)):
        if path and os.path.normcase(os.path.abspath(path)) not in [os.path.normcase(p) for p in out]:
            out.append(os.path.abspath(path))
    return out


def network_notes():
    """[(level, Korean text for the screen, English text for the terminal)]
    about the network profile and the firewall."""
    if not IS_WINDOWS:
        return []
    notes = []
    out = _powershell(PROFILE_COMMAND)
    if out is None:
        notes.append(("info", "네트워크 프로필을 읽지 못했습니다", "could not read the network profile"))
    else:
        for line in out.splitlines():
            alias, _, category = line.strip().partition("|")
            if category.strip().lower() == "public":
                notes.append(
                    (
                        "warn",
                        f"'{alias}' 네트워크가 공용 네트워크입니다. 폰이 들어오려면 개인 네트워크로 바꾸세요",
                        "a network is marked Public: phones get in only on a Private network",
                    )
                )
    programs = ", ".join("'" + exe.replace("'", "''") + "'" for exe in python_executables())
    rule = _powershell(
        "Get-NetFirewallApplicationFilter | Where-Object { @(" + programs + ") -contains $_.Program } | "
        "Get-NetFirewallRule | Where-Object { $_.Action -eq 'Block' -and $_.Enabled -eq 'True' } | "
        "ForEach-Object { $_.DisplayName }"
    )
    if rule and rule.strip():
        notes.append(
            (
                "warn",
                "윈도우 방화벽에 이 Python을 막는 규칙이 있습니다: " + rule.strip().splitlines()[0],
                "a Windows firewall rule blocks this Python: phones cannot get in",
            )
        )
    else:
        notes.append(("info", "이 Python을 막는 방화벽 규칙이 없습니다", "no firewall rule blocks this Python"))
    notes.append(
        (
            "info",
            "처음 켤 때 뜨는 'Python 네트워크 접근 허용' 창에서 개인 네트워크를 허용해야 폰이 들어옵니다",
            "allow Python on Private networks when Windows asks the first time",
        )
    )
    return notes


def path_notes(db_path):
    notes = []
    absolute = os.path.abspath(db_path)
    if absolute.startswith("\\\\"):
        notes.append(
            (
                "warn",
                "데이터베이스가 네트워크 경로에 있습니다. --db로 이 PC의 폴더를 쓰세요",
                "the database is on a network path; SQLite may fail there: use --db with a local folder",
            )
        )
    onedrive = os.environ.get("OneDrive") or os.environ.get("OneDriveConsumer")
    if onedrive and os.path.normcase(absolute).startswith(os.path.normcase(os.path.abspath(onedrive)) + os.sep):
        notes.append(
            (
                "warn",
                "데이터베이스가 OneDrive 폴더에 있습니다. 동기화가 SQLite를 망칠 수 있으니 --db로 다른 폴더를 쓰세요",
                "the database is in a OneDrive folder; syncing may break SQLite: use --db with another folder",
            )
        )
    return notes


class KeepAwake:
    """Holds the system awake (not the display) on Windows."""

    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001

    def __init__(self):
        self.held = False

    def set(self, wanted):
        if not IS_WINDOWS or wanted == self.held:
            return
        try:
            import ctypes

            flags = self.ES_CONTINUOUS | (self.ES_SYSTEM_REQUIRED if wanted else 0)
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
            self.held = wanted
        except (AttributeError, OSError):
            pass
