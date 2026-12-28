from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from typing import Any


KEYCHAIN_SERVICE = "com.btq.v2.credentials"


class CredentialStore:
    """Stores sensitive credentials in macOS Keychain when available, with 0600 file fallback inside runtime/secrets."""

    def __init__(self, runtime_dir: Path) -> None:
        self.secrets_dir = runtime_dir / "secrets"
        self.secrets_dir.mkdir(parents=True, exist_ok=True)
        try:
            self.secrets_dir.chmod(0o700)
        except OSError:
            pass
        self._has_security_cli = sys.platform == "darwin" and bool(shutil.which("security"))
        self._file_lock = threading.Lock()

    def _fallback_file(self, account: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in account)
        return self.secrets_dir / f"{safe}.secret"

    def set_secret(self, account: str, value: str) -> str:
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        # Always clear fallback first; use Keychain on macOS if payload size is comfortable (< 12KB)
        if self._has_security_cli and len(encoded) < 12000:
            proc = subprocess.run(
                [
                    "security",
                    "add-generic-password",
                    "-U",
                    "-s",
                    KEYCHAIN_SERVICE,
                    "-a",
                    account,
                    "-w",
                    encoded,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                fb = self._fallback_file(account)
                if fb.exists():
                    fb.unlink(missing_ok=True)
                return "keychain"

        fb = self._fallback_file(account)
        with self._file_lock:
            tmp = fb.with_name(f"{fb.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(value, encoding="utf-8")
            tmp.chmod(0o600)
            tmp.replace(fb)
            fb.chmod(0o600)
        return "local_file_0600"

    def get_secret(self, account: str) -> str | None:
        fb = self._fallback_file(account)
        if fb.is_file():
            try:
                return fb.read_text(encoding="utf-8")
            except OSError:
                return None

        if self._has_security_cli:
            proc = subprocess.run(
                [
                    "security",
                    "find-generic-password",
                    "-s",
                    KEYCHAIN_SERVICE,
                    "-a",
                    account,
                    "-w",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw = proc.stdout.strip()
                try:
                    return base64.b64decode(raw.encode("ascii")).decode("utf-8")
                except Exception:
                    return raw
        return None

    def delete_secret(self, account: str) -> None:
        fb = self._fallback_file(account)
        if fb.exists():
            fb.unlink(missing_ok=True)
        if self._has_security_cli:
            subprocess.run(
                ["security", "delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account],
                capture_output=True,
                check=False,
            )

    def backend_for(self, account: str) -> str | None:
        if self._fallback_file(account).is_file():
            return "local_file_0600"
        if self.get_secret(account) is not None:
            return "keychain"
        return None

    # ---------- High-level helpers ----------
    def save_tingwu_auth(self, payload: dict[str, Any]) -> str:
        return self.set_secret("tingwu_auth", json.dumps(payload, ensure_ascii=False))

    def load_tingwu_auth(self) -> dict[str, Any] | None:
        raw = self.get_secret("tingwu_auth")
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None

    def clear_tingwu_auth(self) -> None:
        self.delete_secret("tingwu_auth")

    def save_bilibili_cookie(self, content: str) -> str:
        normalized = content.replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"
        return self.set_secret("bilibili_cookies", normalized)

    def load_bilibili_cookie(self) -> str | None:
        return self.get_secret("bilibili_cookies")

    def materialize_bilibili_cookie_file(self) -> Path | None:
        content = self.load_bilibili_cookie()
        if not content:
            return None
        path = self.secrets_dir / "ytdlp_bilibili_cookies.txt"
        with self._file_lock:
            try:
                if path.is_file() and path.read_text(encoding="utf-8") == content:
                    return path
            except OSError:
                pass
            tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(content, encoding="utf-8")
            tmp.chmod(0o600)
            tmp.replace(path)
            path.chmod(0o600)
            return path

    def clear_bilibili_cookie(self) -> None:
        self.delete_secret("bilibili_cookies")
        mat = self.secrets_dir / "ytdlp_bilibili_cookies.txt"
        if mat.exists():
            mat.unlink(missing_ok=True)

    def save_llm_api_key(self, api_key: str) -> str:
        return self.set_secret("llm_api_key", api_key.strip())

    def load_llm_api_key(self) -> str | None:
        raw = self.get_secret("llm_api_key")
        return raw.strip() if raw else None

    def clear_llm_api_key(self) -> None:
        self.delete_secret("llm_api_key")
