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

    def save_session(self, username: str, access_token: str, refresh_token: str):
        self.session_data[username] = {
            "access_token": access_token,
            "refresh_token": refresh_token,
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
            "sessionid": "".join(random.choices(string.ascii_lowercase + string.digits, k=24)),
            "steamLoginSecure": f"{steamid}%7C%7C{access_token}",
            "steamRefresh_steam": session["refresh_token"],
            "steamCountry": "US%7C"
        }

    def has_active_session(self, username: str) -> bool:
        self._refresh_session_tokens(username)
        return username in self.session_data

    def _refresh_session_tokens(self, username: str):
        if username not in self.session_data:
            return

        session = self.session_data[username]

        url = "https://api.steampowered.com/IAuthenticationService/GenerateAccessTokenForApp/v1/"
        request = {
            "refresh_token": session["refresh_token"],
            "platform_type": "1"
        }

        max_retries = 5
        for attempt in range(max_retries):
            response = requests.post(url, data=request, timeout=10)

            if response.ok:
                data = response.json()["response"]
                if data.get("access_token"):
                    session["access_token"] = data["access_token"]
                    session["last_updated_time"] = time.time()
                    self._save_session_data()
                    break

            if response.status_code == 401:
                # Session tokens are no longer valid, remove session
                del self.session_data[username]
                break

            if attempt < max_retries - 1:
                time.sleep(2 ** attempt)

    def _get_steamid(self, access_token: str) -> str:
        """Extracts account SteamID embedded in the JWT access token provided by Steam"""
        # Get payload from JWT token structure: header.payload.signature
        # Note: payload is encoded in Base64
        payload = access_token.split(".")[1]
        payload += "=" * (4 - len(payload) % 4)
        data = json.loads(base64.b64decode(payload))
        return data["sub"]  # Return subject
