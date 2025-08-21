import time
import requests
import rsa
import base64
import logging
import re
from bs4 import BeautifulSoup
from steam.session import SteamSessionManager
from steam.credentials import SteamCredentialStore, get_rsa_key_hash


class SteamClient:
    def __init__(self):
        self.session_manager = SteamSessionManager()
        self.credential_store = SteamCredentialStore()
        self.session = None
        self.username = None

    def authenticate(self, username: str = None, password: str = None, save_credentials: bool = True) -> bool:
        username = username or input("Enter Steam account username: ").strip()
        if not username:
            return False

        if self.session_manager.has_active_session(username):
            print(f"Found existing session for account {username}")
            print("Establishing authenticated session...")
            cookies = self.session_manager.get_session_cookies(username)
            self._configure_session(cookies)
            print("Success")
            return True

        print("Logging in...")
        success = self._login(username, password, save_credentials)
        return success

    def get_demo_links(self, game_mode: str) -> list:
        if not self.session:
            print("No active session loaded - did you forget to call authenticate()?")
            return []

        # Determine which tab to query from GCPD
        # Supported game modes: wingman, competitive, premier
        tabs = {
            "wingman": "matchhistorywingman",
            "competitive": "matchhistorycompetitivepermap",
            "premier": "matchhistorypremier"
        }
        if game_mode not in tabs:
            print(f"Unsupported game mode: {game_mode}")
            return []

        tab = tabs[game_mode]
        app_id = 730  # CS2's Steam app ID is 730

        # Use the https://steamcommunity.com/my profile alias to avoid having to retrieve user's SteamID
        base_url = f"https://steamcommunity.com/my/gcpd/{app_id}"

        # Fetch initial GCPD page
        gcpd_url = f"{base_url}?tab={tab}"
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
            "X-Requested-With": "XMLHttpRequest"
        }
        response = self.session.get(gcpd_url, headers=headers, timeout=30)
        if not response.ok:
            print(f"Failed to fetch GCPD page: {response.text[:200]} ({response.status_code})")
            return []

        # Extract demo links from initial page
        html = response.text
        with open("test.html", "w", encoding="utf-8") as file:
            file.write(html)

        download_links = self._extract_demo_links(html)

        # Extract tokens for pagination
        continue_token, session_id = self._extract_pagination_tokens(html)
        print(continue_token)
        consecutive_empty_pages = 0
        stop_on_empty_pages = 5

        while continue_token and consecutive_empty_pages < stop_on_empty_pages:
            # Responses from GCPD are paginated, with the next page returned when the user presses the 'Load More History' button
            # This logic was reverse engineered from the JavaScript embedded in the GCPD page for handling these requests

            # Construct an AJAX request to retrieve the next page
            request = {
                "ajax": True,
                "tab": tab,
                "continue_token": continue_token,
                "sessionid": session_id
            }
            response = self.session.get(base_url, params=request, headers=headers)
            if not response.ok:
                print(f"Failed to fetch next page: {response.text[:200]} ({response.status_code})")
                break

            data = response.json()
            if not data.get("success"):
                print("AJAX request failed")
                break

            # Extract demo links from pagination (AJAX request returns new HTML page content)
            links = self._extract_demo_links(data["html"])
            download_links.extend(links)

            if not links:
                consecutive_empty_pages += 1
            else:
                consecutive_empty_pages = 0

            continue_token = data.get('continue_token')

        return download_links

    def _extract_pagination_tokens(self, html: str) -> tuple:
        # Pagination tokens are extracted from the <script> component of the GCPD page
        continue_token = None
        session_id = None

        token_match = re.search(r"var g_sGcContinueToken = [\'\"]([^\'\"]+)[\'\"];", html)
        if token_match:
            continue_token = token_match.group(1)

        session_match = re.search(r"g_sessionID = [\'\"]([^\'\"]+)[\'\"];", html)
        if session_match:
            session_id = session_match.group(1)

        # Fallback - extract session ID from session cookies
        if not session_id:
            session_id = self.session.cookies.get("sessionid")

        return continue_token, session_id


    def _extract_demo_links(self, html: str) -> list:
        download_links = []
        parser = BeautifulSoup(html, "html.parser")

        # CS2 demo url format: https://DEMO_URL.dem.bz2/.gz
        elements = parser.find_all("a", href=re.compile(r"https?://.*\.dem(?:\.bz2|\.gz)?", re.I))
        if elements:
            print(f"Found {len(elements)} direct download links")

        for element in elements:
            href = element.get("href")
            if href:
                download_links.append(href)

        return download_links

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
            print("Saving account details...")
            self.credential_store.register_account(username, password, rsa_params)
            print("Success")

        # Save session details for re authentication later
        print("Saving session details...")
        self.session_manager.save_session(username, tokens["access_token"], tokens["refresh_token"])
        print("Success")

        print("Establishing authenticated session...")
        cookies = self.session_manager.get_session_cookies(username)
        self._configure_session(cookies)
        self.username = username
        print("Success")
        return True

    def _get_password(self, username: str, password: str, rsa_params: dict) -> str:
        if not password:
            credentials = self.credential_store.get_account_credentials(username)
            if credentials:
                # Found cached password for the specified username
                if get_rsa_key_hash(rsa_params) == credentials["key"]:
                    # Password was hashed with the same key and is still valid
                    print("Found existing credentials")
                    return credentials["password"]

        # Password was not provided or RSA hash differs, needs re-encryption
        password = password or input(f"Enter password for account {username}: ").strip()
        return self._encrypt_password(password, rsa_params)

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
            print("Waiting on mobile confirmation...")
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

        print("Unknown / invalid sign-in confirmation type")
        return False

    def _submit_steamguard_code(self, client_id: str, code: str, confirmation_type: str) -> bool:
        url = "https://api.steampowered.com/IAuthenticationService/UpdateAuthSessionWithSteamGuardCode/v1/"
        request = {
            "client_id": client_id,
            "code_type": "3" if confirmation_type == "device" else "2",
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

            print("Successfully authenticated with Steam")
            return {
                "refresh_token": refresh_token,
                "access_token": data["access_token"]  # Required
            }
        return {}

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

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass
