"""Authentication utilities for device key and dashboard login (FR-BE-07, NFR-S-01 to S-03, DR-04)."""

from __future__ import annotations

import secrets
import threading
from typing import Optional


class AuthManager:
    """Manages shared X-Device-Key verification and dashboard Bearer session tokens."""

    def __init__(
        self,
        device_key: str,
        dashboard_user: str = "operator",
        dashboard_password: str = "",
    ) -> None:
        self._device_key = device_key
        self._dashboard_user = dashboard_user
        self._dashboard_password = dashboard_password
        self._lock = threading.RLock()
        self._tokens: dict[str, str] = {}  # token -> operator_role

    def verify_device_key(self, provided_key: Optional[str]) -> bool:
        if not provided_key or not self._device_key:
            return False
        return secrets.compare_digest(provided_key, self._device_key)

    def authenticate(self, username: str, password: str) -> Optional[tuple[str, str]]:
        """Validate dashboard credentials and issue a token mapped to a role (DR-04)."""
        user_ok = secrets.compare_digest(username, self._dashboard_user)
        pass_ok = bool(self._dashboard_password) and secrets.compare_digest(
            password, self._dashboard_password
        )
        if not (user_ok and pass_ok):
            return None

        role = username if username in ("operator", "supervisor", "maintainer", "experimenter") else "operator"
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[token] = role
        return token, role

    def verify_token(self, token: Optional[str]) -> Optional[str]:
        if not token:
            return None
        with self._lock:
            return self._tokens.get(token)
