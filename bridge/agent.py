"""Signal Trader hosted-MT5 agent.

Runs on the Linux Wine host. It does **not** trade: it provisions one prefix per
account, starts the terminal and the Windows worker, and reports process health.
The worker executes commands; the core owns the trading decisions.

Environment:
  ST_CORE_URL       e.g. https://signals.example.com
  ST_BRIDGE_TOKEN   the deployment bridge secret
  MT5_ROOT          e.g. /srv/signal-trader/mt5
  MT5_TERMINAL      path inside the prefix, e.g.
                    drive_c/Program Files/MetaTrader 5/terminal64.exe
  MT5_PYTHON        path inside the prefix, e.g. drive_c/Python311/python.exe
  MT5_WORKER_SOURCE path to worker.py on the host
  WINE_BINARY       default "wine"
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

POLL_SECONDS = 10
MAX_RESTART_BACKOFF = 120


def _get(base: str, token: str, path: str) -> object:
    request = urllib.request.Request(
        f"{base.rstrip('/')}{path}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read() or b"null")


def _post(base: str, token: str, path: str, body: dict) -> object:
    request = urllib.request.Request(
        f"{base.rstrip('/')}{path}",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read() or b"null")


def _drain(proc: subprocess.Popen[bytes], path: Path) -> None:
    """Copy a child's output to a file without giving it a file handle."""
    if proc.stdout is None:  # pragma: no cover - PIPE was requested
        return
    with open(path, "ab") as log:
        for line in iter(proc.stdout.readline, b""):
            log.write(line)
            log.flush()


def ensure_autotrading_enabled(prefix: Path) -> None:
    """Make sure a cloned MT5 prefix starts with AutoTrading enabled.

    The broker terminal keeps the toolbar AutoTrading switch in
    ``Config/common.ini`` under ``[Experts] Enabled=1``. The template prefix
    did not have that section, so every new account opened with AutoTrading
    disabled and every order was rejected with retcode 10027 ("AutoTrading
    disabled by client"). The terminal only reads this file at startup, so fix
    it before starting the terminal.
    """
    path = (
        prefix
        / "drive_c"
        / "Program Files"
        / "MetaTrader 5"
        / "Config"
        / "common.ini"
    )
    if not path.is_file():
        return
    raw = path.read_bytes()
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    text = raw.decode(encoding)
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    start: int | None = None
    end = len(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if start is not None:
                end = index
                break
            if stripped.lower() == "[experts]":
                start = index
    if start is None:
        lines.extend(["[Experts]", "AllowDllImport=1", "Enabled=1"])
    else:
        enabled_at: int | None = None
        allow_at: int | None = None
        for index in range(start + 1, end):
            lowered = lines[index].strip().lower()
            if lowered.startswith("enabled="):
                enabled_at = index
            elif lowered.startswith("allowdllimport="):
                allow_at = index
        if enabled_at is None:
            lines.insert(start + 1, "Enabled=1")
        elif lines[enabled_at].strip() != "Enabled=1":
            lines[enabled_at] = "Enabled=1"
        if allow_at is None:
            insert_at = start + 1
            if insert_at < len(lines) and lines[insert_at].strip().lower().startswith(
                "enabled="
            ):
                insert_at += 1
            lines.insert(insert_at, "AllowDllImport=1")
    updated = newline.join(lines) + newline
    path.write_bytes(updated.encode(encoding))


@dataclass
class Account:
    link_id: int
    label: str
    login: int | None
    server: str | None
    status: str
    wine_prefix: str | None
    terminal: subprocess.Popen | None = None
    worker: subprocess.Popen | None = None
    failures: int = 0
    next_start: float = 0.0
    last_status: str | None = None
    logs: list[str] = field(default_factory=list)


class Agent:
    def __init__(self) -> None:
        self.core = os.environ["ST_CORE_URL"]
        self.token = os.environ["ST_BRIDGE_TOKEN"]
        self.root = Path(os.environ.get("MT5_ROOT", "/srv/signal-trader/mt5"))
        self.template = Path(os.environ.get("MT5_TEMPLATE", str(self.root / "template")))
        self.terminal = os.environ.get(
            "MT5_TERMINAL", r"drive_c/Program Files/MetaTrader 5/terminal64.exe"
        )
        self.python = os.environ.get("MT5_PYTHON", r"drive_c/Python311/python.exe")
        self.worker_source = Path(
            os.environ.get("MT5_WORKER_SOURCE", str(Path(__file__).with_name("worker.py")))
        )
        self.wine = os.environ.get("WINE_BINARY", "wine")
        self.max_accounts = int(os.environ.get("MT5_MAX_HOSTED_ACCOUNTS", "20"))
        self.accounts: dict[int, Account] = {}
        #: Links the host had no room for. Reported once each, because the
        #: owner's add-account request is waiting on that answer; without it the
        #: row sits ``pending`` until the request times out and the only thing
        #: the owner is told is that the terminal did not log in.
        self.refused: set[int] = set()
        self.stopping = False

    def run(self) -> None:
        signal.signal(signal.SIGINT, self._stop)
        signal.signal(signal.SIGTERM, self._stop)
        self.root.mkdir(parents=True, exist_ok=True)
        print(f"agent started: core={self.core} root={self.root} capacity={self.max_accounts}")
        # A systemd restart leaves the previous Wine processes orphaned;
        # two workers on one link fight over the same IPC and the link
        # flaps between connected and degraded. Clear each prefix first.
        for prefix in self.root.glob("link-*"):
            if prefix.is_dir():
                subprocess.run(
                    ["wineserver", "-k"],
                    env={**os.environ, "WINEPREFIX": str(prefix)},
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
        while not self.stopping:
            try:
                self.tick()
            except Exception as exc:
                print(f"agent tick failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            time.sleep(POLL_SECONDS)
        self.shutdown()

    def tick(self) -> None:
        rows = _get(self.core, self.token, "/bridge/v1/accounts")
        if not isinstance(rows, list):
            return
        seen: set[int] = set()
        for row in rows:
            link_id = int(row["link_id"])
            seen.add(link_id)
            account = self.accounts.get(link_id)
            if account is None:
                if len(self.accounts) >= self.max_accounts:
                    self.refuse_capacity(link_id)
                    continue
                self.refused.discard(link_id)
                account = Account(
                    link_id=link_id,
                    label=str(row.get("label") or link_id),
                    login=row.get("login"),
                    server=row.get("server"),
                    status=str(row.get("status") or "pending"),
                    wine_prefix=row.get("wine_prefix"),
                )
                self.accounts[link_id] = account
            if row.get("status") == "revoked":
                self.stop_account(account, status="REVOKED")
                continue
            if row.get("status") in ("connected", "degraded"):
                account.status = str(row["status"])
            self.ensure_running(account)
            self.report_if_changed(account)

        for link_id in list(self.accounts):
            if link_id not in seen:
                self.stop_account(self.accounts.pop(link_id), status=None)
        self.refused &= seen

    def refuse_capacity(self, link_id: int) -> None:
        """Tell the core this host is full instead of leaving the link pending.

        The agent deliberately starts nothing here: a third Wine terminal on a
        host sized for two is how the existing accounts start missing
        heartbeats. Saying so is what turns an opaque 150-second timeout into
        "the host is at capacity".
        """
        if link_id in self.refused:
            return
        print(f"link {link_id}: refused, host at capacity {len(self.accounts)}/{self.max_accounts}")
        try:
            _post(
                self.core,
                self.token,
                f"/bridge/v1/accounts/{link_id}/status",
                {"status": "DEGRADED", "error": "host_capacity_reached"},
            )
        except Exception as exc:
            print(f"link {link_id}: capacity status update failed: {exc}", file=sys.stderr)
            return
        self.refused.add(link_id)

    def prefix(self, account: Account) -> Path:
        return self.root / f"link-{account.link_id}"

    def ensure_running(self, account: Account) -> None:
        now = time.time()
        if account.next_start > now:
            return
        if account.terminal is not None and account.terminal.poll() is not None:
            print(f"link {account.link_id}: terminal exited {account.terminal.returncode}")
            if account.worker is not None and account.worker.poll() is None:
                account.worker.terminate()
            account.terminal = None
            account.worker = None
            account.failures += 1
            account.next_start = now + min(5 * 2**account.failures, MAX_RESTART_BACKOFF)

        # A worker that exited deleted its one-shot config on the way in. Clear
        # it before the config check, or the restart starts a worker with no
        # file to read (FileNotFoundError, forever).
        if account.worker is not None and account.worker.poll() is not None:
            print(f"link {account.link_id}: worker exited {account.worker.returncode}")
            account.worker = None

        prefix = self.prefix(account)
        if not prefix.exists() and self.template.is_dir():
            print(f"link {account.link_id}: cloning prefix from {self.template}")
            shutil.copytree(self.template, prefix, symlinks=True)
        config_path = prefix / "worker-config.json"
        if not config_path.is_file() and (account.terminal is None or account.worker is None):
            try:
                provision = _post(
                    self.core,
                    self.token,
                    f"/bridge/v1/accounts/{account.link_id}/provision",
                    {},
                )
            except urllib.error.HTTPError as exc:
                print(f"link {account.link_id}: provision refused {exc.code}")
                return
            if not isinstance(provision, dict):
                return
            self.write_config(account, prefix, provision)

        # Start the terminal first so its saved account can auto-login; the
        # worker then attaches without touching the credentials. If the
        # prefix has no saved account, the worker falls back to a login.
        if account.terminal is None:
            ensure_autotrading_enabled(prefix)
            self.start_terminal(account, prefix)
            time.sleep(12)
        if account.worker is None or account.worker.poll() is not None:
            self.start_worker(account, prefix, config_path)

    def write_config(self, account: Account, prefix: Path, provision: dict) -> None:
        (prefix / "drive_c" / "signal-trader").mkdir(parents=True, exist_ok=True)
        target = prefix / "drive_c" / "signal-trader" / "worker.py"
        if self.worker_source.is_file():
            shutil.copy2(self.worker_source, target)
        patch_source = self.worker_source.with_name("wine_mt5_patch.py")
        if patch_source.is_file():
            shutil.copy2(patch_source, target.parent / "wine_mt5_patch.py")
        terminal_win = (
            self.terminal.replace("drive_c/", "C:/").replace("/", "\\")
            if self.terminal.startswith("drive_c/")
            else self.terminal
        )
        config = {
            "link_id": account.link_id,
            "terminal": terminal_win,
            "login": int(provision["login"]),
            "server": provision["server"],
            "password": provision["password"],
            "portable": True,
            "core_url": self.core,
            "bridge_token": self.token,
        }
        config_path = prefix / "worker-config.json"
        config_path.write_text(json.dumps(config), encoding="utf-8")
        try:
            config_path.chmod(0o600)
        except OSError:
            pass

    def start_terminal(self, account: Account, prefix: Path) -> None:
        log = open(prefix / "terminal.log", "ab")
        env = {**os.environ, "WINEPREFIX": str(prefix), "WINEDEBUG": "-all"}
        args = [self.wine, str(prefix / self.terminal), "/portable"]
        account.terminal = subprocess.Popen(args, stdout=log, stderr=log, env=env, cwd=str(prefix))
        self.set_status(account, "PROVISIONING")

    def start_worker(self, account: Account, prefix: Path, config_path: Path) -> None:
        env = {
            **os.environ,
            "WINEPREFIX": str(prefix),
            "ST_CONFIG": "Z:" + str(config_path).replace("/", "\\"),
            "ST_CORE_URL": self.core,
            "ST_BRIDGE_TOKEN": self.token,
            "ST_SYMBOLS": os.environ.get("ST_SYMBOLS")
            or os.environ.get("MT5_SYMBOLS", ""),
            "PYTHONUNBUFFERED": "1",
        }
        args = [
            self.wine,
            str(prefix / self.python),
            r"C:\signal-trader\worker.py",
        ]
        # A pipe, not a file: the embedded Windows Python under Wine fails to
        # initialize its standard streams when they are regular files
        # (WinError 6), and a pipe is read by a thread below so it cannot fill.
        account.worker = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, cwd=str(prefix)
        )
        threading.Thread(
            target=_drain,
            args=(account.worker, prefix / "worker.log"),
            daemon=True,
        ).start()
        # Not CONNECTED yet: the worker has not authenticated. Its first
        # heartbeat is what promotes the link, so a refused password cannot
        # look alive.
        self.set_status(account, "PROVISIONING")

    def set_status(self, account: Account, status: str) -> None:
        if account.last_status == status:
            return
        account.last_status = status
        try:
            _post(
                self.core,
                self.token,
                f"/bridge/v1/accounts/{account.link_id}/status",
                {"status": status, "wine_prefix": str(self.prefix(account))},
            )
        except Exception as exc:
            print(f"link {account.link_id}: status update failed: {exc}", file=sys.stderr)

    def report_if_changed(self, account: Account) -> None:
        if (account.terminal is not None and account.terminal.poll() is not None) or (
            account.worker is not None and account.worker.poll() is not None
        ):
            self.set_status(account, "DEGRADED")

    def stop_account(self, account: Account, *, status: str | None) -> None:
        for proc in (account.worker, account.terminal):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
        account.worker = None
        account.terminal = None
        if status is not None:
            self.set_status(account, status)

    def shutdown(self) -> None:
        for account in list(self.accounts.values()):
            self.stop_account(account, status=None)
        self.accounts.clear()

    def _stop(self, *_args: object) -> None:
        self.stopping = True


if __name__ == "__main__":
    Agent().run()
