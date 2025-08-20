
import time
import requests
import rsa
import base64
import random
import string
import json
from steam.session import SteamSessionManager
from steam.credentials import SteamCredentialStore, get_rsa_key_hash

class SteamClient:
    def __init__(self):
        self.session_manager = SteamSessionManager()
        self.credential_store = SteamCredentialStore()
        self.session = None

    def authenticate(self, username: str = None, password: str = None, save_credentials: bool = True) -> bool:
        username = username or input("Enter Steam account username: ").strip()
        if not username:
            return False

        if self.session_manager.has_active_session(username):
            cookies = self.session_manager.get_session_cookies(username)
            self._configure_session(cookies)
            return True

        success = self._login(username, password, save_credentials)
        return success

    def _login(self, username: str, password: str, save_credentials: bool) -> bool:
        # The account password is encrypted with Steam's public RSA key for an extra layer of security
        rsa_params = self._retrieve_rsa_params(username)
        password = self._get_password(username, password, rsa_params)

        response = self._login_with_credentials(username, password, rsa_params)
        if not response:
            return False

        authenticated = self._complete_steamguard_challenge(response)
        if not authenticated:
            return False

        # Authentication succeeded, poll Steam for tokens
        tokens = self._retrieve_tokens(response)
        if not tokens:
            return False

        if save_credentials:
            # Cache authentication details
            self.credential_store.register_account(username, password, rsa_params)

        # Save session details for re authentication later
        self.session_manager.save_session(username, tokens["access_token"], tokens["refresh_token"])

        cookies = self._get_session_cookies(tokens)
        self._configure_session(cookies)

    def _get_password(self, username: str, password: str, rsa_params: dict) -> str:
        if not password:
            credentials = self.credential_store.get_account_credentials(username)
            if credentials:
                # Found cached password for the specified username
                if get_rsa_key_hash(rsa_params) == credentials["key"]:
                    # Password was hashed with the same key and is still valid
                    return credentials["password"]

        # Password was not provided or RSA hash differs, needs re-encryption
        password = password or input("Enter password: ").strip()
        return self._encrypt_password(password, rsa_params)

    def _validate_password(self, password: str, credentials: dict, rsa_params: dict) -> bool:
        if get_rsa_key_hash(rsa_params) != credentials["key"]:
            return False
        return self._encrypt_password(password, rsa_params) == credentials["password"]

    def _login_with_credentials(self, username: str, password: str, rsa_params: dict) -> dict:
        url = "https://api.steampowered.com/IAuthenticationService/BeginAuthSessionViaCredentials/v1/"
        request = {
            "account_name": username,
            "encrypted_password": password,
            "encryption_timestamp": rsa_params["timestamp"],
            "remember_login": "true",
            "platform_type": "1",  # SteamClient, not web client
            "website_id": "Community"
        }
        response = requests.post(url, data=request)
        if not response.ok:
            print(f"Failed to initiate authentication session: {response.text[:200]} ({response.status_code})")
            return {}
        return response.json()["response"]

    def _complete_steamguard_challenge(self, login_response: dict) -> bool:
        allowed_confirmations = login_response.get("allowed_confirmations", [])
        if not allowed_confirmations:
            return True  # No 2FA needed

        # Steam authentication requirements are alternate, not cumulative
        # Once any one method is satisfied, authentication is complete
        # Furthermore, authentication tokens are only returned on the first successful authentication method
        confirmation_types = [c.get("confirmation_type") for c in allowed_confirmations]

        # Priority order: mobile approval (4) > mobile 2FA code (3) > email code (2)
        if 4 in confirmation_types:
            return True  # Confirmation will be detected when polling for tokens

        # Manual confirmation types
        if 3 in confirmation_types:
            # Mobile 2FA
            code = input("Enter 2FA code from Steam mobile app: ").strip()
            if code:
                return self._submit_steamguard_code(login_response["client_id"], code, "device")

        elif 2 in confirmation_types:
            # Email
            code = input("Enter Steam Guard code from email: ").strip()
            if code:
                return self._submit_steamguard_code(login_response["client_id"], code, "email")

        return False

    def _submit_steamguard_code(self, client_id: str, code: str, confirmation_type: str) -> bool:
        url = "https://api.steampowered.com/IAuthenticationService/UpdateAuthSessionWithSteamGuardCode/v1/"
        request = {
            "client_id": client_id,
            "code_type": confirmation_type,
            "code": code,
        }
        response = requests.post(url, data=request, timeout=10)
        return response.ok  # Validity will be checked when polling for tokens

    def _retrieve_rsa_params(self, username: str) -> dict:
        url = "https://api.steampowered.com/IAuthenticationService/GetPasswordRSAPublicKey/v1/"
        response = requests.get(url, params={"account_name": username}, timeout=10)

        if not response.ok:
            print(f"Failed to get RSA parameters: {response.text[:200]} ({response.status_code})")
            return {}

        data = response.json()["response"]
        mod = int(data["publickey_mod"], 16)
        exp = int(data["publickey_exp"], 16)
        return {
            "key": rsa.PublicKey(mod, exp),
            "timestamp": data["timestamp"]
        }

    def _encrypt_password(self, password: str, rsa_params: dict) -> str:
        encrypted = rsa.encrypt(password.encode("utf-8"), rsa_params["key"])
        return base64.b64encode(encrypted).decode("ascii")

    def _retrieve_tokens(self, login_response: dict) -> dict:
        """Polls Steam authentication API until tokens are ready"""
        url = "https://api.steampowered.com/IAuthenticationService/PollAuthSessionStatus/v1/"
        request = {
            "client_id": login_response["client_id"],
            "request_id": login_response["request_id"]
        }

        interval = 5
        for attempt in range(60):
            response = requests.post(url, data=request, timeout=10)
            if not response.ok:
                # Request failed, retry...
                continue

            data = response.json()["response"]
            refresh_token = data.get("refresh_token")
            if not refresh_token:
                # Refresh token is not yet ready, retry...
                time.sleep(interval)
                continue

            return {
                "refresh_token": refresh_token,
                "access_token": data["access_token"]  # Required
            }
        return {}

    def _get_session_cookies(self, tokens: dict) -> dict:
        access_token = tokens["access_token"]
        steamid = self._get_steamid(access_token)

        # Cookies follow a strict pattern and can be (re)generated at runtime
        return {
            "sessionid": "".join(random.choices(string.ascii_lowercase + string.digits, k=24)),
            "steamLoginSecure": f"{steamid}%7C%7C{access_token}",
            "steamRefresh_steam": tokens["refresh_token"],
            "steamCountry": "US%7C"
        }

    def _get_steamid(self, access_token: str) -> str:
        """Extracts account SteamID embedded in the JWT access token provided by Steam"""
        # Get payload from JWT token structure: header.payload.signature
        # Note: payload is encoded in Base64
        payload = access_token.split(".")[1]
        payload += "=" * (4 - len(payload) % 4)
        data = json.loads(base64.b64decode(payload))
        return data["sub"]  # Return subject

    def _configure_session(self, cookies: dict) -> None:
        session = requests.session()

        # Configure session headers
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Origin": "https://steamcommunity.com",
            "Referer": "https://steamcommunity.com/"
        })

        # Configure session cookies
        session.cookies.update(cookies)

        self.session = session

    def _refresh_session_tokens(self, username: str) -> bool:
        #
        # if not refresh_token:
        #     return False
        #
        # try:
        #     response = self._api_call("IAuthenticationService", "GenerateAccessTokenForApp", {
        #         "refresh_token": refresh_token,
        #         "platform_type": "1"
        #     })
        #
        #     new_token = response.get("response", {}).get("access_token")
        #     if new_token:
        #         tokens["access_token"] = new_token
        #         return True
        #
        # except SteamAuthError:
        #     pass

        return False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass