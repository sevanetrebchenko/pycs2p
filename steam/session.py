import base64
import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

import requests


# Session structure
# {
#     username (str): {
#         "access_token": str,
#         "refresh_token": str
#     },
#     { ... },
#     ...
# }

def parse_token(token) -> dict:
    # Get payload from JWT token structure: header.payload.signature
    # Note: payload is encoded in Base64
    payload = token.split(".")[1]
    payload += "=" * (4 - len(payload) % 4)
    return json.loads(base64.b64decode(payload))


class SteamSessionManager:
    def __init__(self, credentials_directory: Path):
        self.session_file = credentials_directory / "steam_sessions.json"
        self.lock_file = credentials_directory / "steam_sessions.lock"
        self.session_data = {}

    @contextmanager
    def _lock(self):
        # Every tool sharing the credentials directory takes this lock before reading, refreshing or writing sessions
        # Steam can rotate the refresh token on renewal, so access without proper synchronization could cache a token that was already replaced
        with open(self.lock_file, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.session_data = self._load_session_data()
            yield

    def _load_session_data(self) -> dict:
        if not os.path.exists(self.session_file):
            return {}

        with open(self.session_file, "r") as file:
            return json.load(file)

    def _save_session_data(self) -> None:
        with open(self.session_file, "w") as file:
            json.dump(self.session_data, file, indent=4)

    def save_session(self, username: str, access_token: str, refresh_token: str, session_id: str):
        with self._lock():
            self.session_data[username] = {
                "access_token": access_token,
                "refresh_token": refresh_token,
                "session_id": session_id,
                "steamid": self._get_steamid(access_token),
                "last_updated_time": time.time()
            }
            self._save_session_data()

    def get_session_cookies(self, username: str) -> dict:
        """Gets session cookies for authenticating web requests"""
        if not self.has_active_session(username):
            return {}

        session = self.session_data[username]
        access_token = session["access_token"]

        # Cache steamid to avoid repeated JWT parsing
        if "steamid" not in session:
            session["steamid"] = self._get_steamid(access_token)

        steamid = session["steamid"]

        # Cookies follow a strict pattern and can be (re) generated at runtime
        return {
            "sessionid": session["session_id"],
            "steamLoginSecure": f"{steamid}%7C%7C{access_token}",
            "steamRefresh_steam": session["refresh_token"],
        }

    def has_active_session(self, username: str) -> bool:
        with self._lock():
            if username not in self.session_data:
                return False

            session = self.session_data[username]
            access_token = session.get("access_token")

            # Check if current access token is still valid
            if access_token and self._is_token_valid(access_token):
                return True

            # Token is no longer valid, attempt refresh
            return self._refresh_session_tokens(username)

    def _refresh_session_tokens(self, username: str):
        session = self.session_data[username]

        # Access tokens are short-lived (1-2 hours) JWT tokens that are used to authenticate API calls
        # Refresh tokens are long-lived and are used to obtain fresh access tokens via the GenerateAccessTokenForApp API
        # Refresh tokens can be automatically renewed / rotated by Steam when renewal_type = 1
        # Note that this is not guaranteed, and requires full re-authentication (username + password) if expired
        refresh_token = session.get("refresh_token")
        if not refresh_token or not self._is_token_valid(refresh_token):
            self._remove_session(username)
            return False

        url = "https://api.steampowered.com/IAuthenticationService/GenerateAccessTokenForApp/v1/"
        request = {
            "refresh_token": refresh_token,
            "steamid": self._get_steamid(refresh_token),
            "renewal_type": 1,  # Renew refresh token, if necessary
        }

        response = requests.post(url, data=request, timeout=10)

        if response.ok:
            data = response.json().get("response", {})

            # Steam returns an empty 200 response for refresh tokens it won't exchange. so a full login is required
            if not data.get("access_token"):
                print("Failed to refresh access tokens, please re-login")
                self._remove_session(username)
                return False

            session["access_token"] = data["access_token"]

            # Refresh token is only returned when Steam decides to rotate it
            if data.get("refresh_token"):
                session["refresh_token"] = data["refresh_token"]

            print("Refreshed session tokens")
            session["last_updated_time"] = time.time()
            self._save_session_data()
            return True

        if response.status_code in [400, 401, 403]:
            # Session tokens are no longer valid, remove session
            self._remove_session(username)
            return False

        # Transient failure (5xx, rate limiting, ...), keep the session so the refresh can be retried later
        raise RuntimeError(f"Failed to refresh tokens ({response.status_code})")

    def _remove_session(self, username: str) -> None:
        # Remove stale session
        if self.session_data.pop(username, None) is not None:
            self._save_session_data()

    def _is_token_valid(self, token: str) -> bool:
        data = parse_token(token)
        # Token is considered invalid if it expires within the next 5 minutes
        return time.time() < (data["exp"] - 300)

    def _get_steamid(self, access_token: str) -> str:
        data = parse_token(access_token)
        return data["sub"]  # Subject field of Steam access token contains SteamID
