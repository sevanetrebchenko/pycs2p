import os
import json
import time
import base64
import random
import string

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
    def __init__(self, session_file="steam_sessions.json"):
        self.session_file = session_file
        self.session_data = self._load_session_data()

    def _load_session_data(self) -> dict:
        if not os.path.exists(self.session_file):
            return {}

        with open(self.session_file, "r") as file:
            return json.load(file)

    def _save_session_data(self) -> None:
        try:
            with open(self.session_file, "w") as file:
                json.dump(self.session_data, file, indent=4)
        except Exception as e:
            print(f"Failed to save session file: {e}")

    def save_session(self, username: str, access_token: str, refresh_token: str, session_id: str):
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
        if username not in self.session_data:
            return False

        session = self.session_data[username]
        access_token = session.get("access_token")

        # Check if current access token is still valid
        if access_token and self._is_access_token_valid(access_token):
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
        if not refresh_token:
            return False

        access_token = session["access_token"]

        url = "https://api.steampowered.com/IAuthenticationService/GenerateAccessTokenForApp/v1/"
        request = {
            "refresh_token": refresh_token,
            "steamid": self._get_steamid(access_token),  # SteamID is embedded in access token even if it's expired
            "renewal_type": 1,  # Renew refresh token, if necessary
            "platform_type": "1",  # SteamClient, not web client
            "website_id": "Community"
        }

        response = requests.post(url, data=request, timeout=10)

        if response.ok:
            data = response.json().get("response", {})

            # Empty 200 response - current access/refresh token pair is still valid
            if not data:
                return True

            updated = False

            # Always take fresh token if provided
            if data.get("access_token"):
                session["access_token"] = data["access_token"]
                updated = True
            if data.get("refresh_token"):
                session["refresh_token"] = data["refresh_token"]
                updated = True

            if updated:
                print("Refreshed session tokens")
                session["last_updated_time"] = time.time()

            self._save_session_data()
            return True

        if response.status_code in [400, 401, 403]:
            # Session tokens are no longer valid, remove session
            del self.session_data[username]
            return False

        print(f"Failed to refresh tokens ({response.status_code})")

    def _is_access_token_valid(self, access_token: str) -> bool:
        data = parse_token(access_token)
        # Token is considered invalid if it expires within the next 5 minutes
        return time.time() < (data["exp"] - 300)

    def _get_steamid(self, access_token: str) -> str:
        data = parse_token(access_token)
        return data["sub"]  # Subject field of Steam access token contains SteamID
