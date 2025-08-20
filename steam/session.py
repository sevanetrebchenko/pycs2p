import os
import json
import time
import base64
import random
import string

import requests


class SteamSessionManager:
    def __init__(self, session_file="steam_sessions.json"):
        self.session_file = session_file
        self.session_data = self._load_session_data()

    def _load_session_data(self) -> dict:
        if not os.path.exists(self.session_file):
            return {"accounts": []}

        with open(self.session_file, "r") as file:
            return json.load(file)

    def _save_session_data(self) -> None:
        self.session_data["last_updated_time"] = time.time()
        try:
            with open(self.session_file, "w") as file:
                json.dump(self.session_data, file, indent=4)
        except Exception as e:
            print(f"Failed to save session file: {e}")

    def save_session(self, username: str, access_token: str, refresh_token: str) -> None:
        """
        Writes session data to session cache
        Session structure:
        {
            "profile": {
                "username": str,
                "steamid": str
            },
            "session": {
                "access_token": str,
                "refresh_token": str,
            },
            "last_updated_time": str,
        }
        """
        pass

    def remove_session(self, username: str) -> None:
        accounts = self.session_data.get("accounts", [])
        self.session_data["accounts"] = [account for account in accounts if account.get("profile", {}).get("username") != username]

    def get_session_cookies(self, username: str) -> dict:
        """Gets session cookies for authenticating web requests"""
        session = self._get_valid_session(username)
        if not session:
            return {}

        tokens = session["tokens"]
        profile = session["profile"]

        access_token = tokens["access_tokens"]
        steamid = profile["steamid"]

        # Cookies follow a strict pattern and can be (re)generated at runtime
        return {
            "sessionid": "".join(random.choices(string.ascii_lowercase + string.digits, k=24)),
            "steamLoginSecure": f"{steamid}%7C%7C{access_token}"
        }

    def _get_session_data(self, username: str) -> dict:
        for account in self.session_data["accounts"]:
            if account["profile"]["username"] == username:
                return account
        return {}

    def has_active_session(self, username: str) -> bool:
        account = self._get_session_data(username)
        if not account:
            return False

        payload = {
            "refresh_token": account["session"]["refresh_token"],
            "platform_type": "1"  # SteamClient
        }
        response = requests.post("https://api.steampowered.com/IAuthenticationService/GenerateAccessTokenForApp/v1/", data=payload)
        if not response.ok:
            # Failed to generate access token
            return False

        # Update session tokens
        account["session"]["access_token"] = response.json()["response"]["access_token"]
        return True

    def _get_steamid(self, access_token: str) -> str:
        """Extracts account SteamID embedded in the JWT access token provided by Steam"""
        # Get payload from JWT token structure: header.payload.signature
        # Note: payload is encoded in Base64
        payload = access_token.split(".")[1]
        payload += "=" * (4 - len(payload) % 4)
        data = json.loads(base64.b64decode(payload))
        return data["sub"]  # Return subject
