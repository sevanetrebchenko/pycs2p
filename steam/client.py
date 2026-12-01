import base64
import getpass
import random
import re
import string
import time
from datetime import datetime
from pathlib import Path

import requests
import rsa
from bs4 import BeautifulSoup

from steam.session import SteamSessionManager


class SteamClient:
    def __init__(self, credentials_directory: Path):
        self.session_manager = SteamSessionManager(credentials_directory)
        self.session = None
        self.username = None

    def load_session(self, username: str) -> None:
        # Only restores a saved session, logging in again requires the interactive login command
        if not self.session_manager.has_active_session(username):
            raise RuntimeError(f"No valid session for account {username}, run login to log in again")

        print(f"Found existing session for account {username}")
        cookies = self.session_manager.get_session_cookies(username)
        self._configure_session(cookies)
        self.username = username

    def login(self) -> None:
        username = input("Enter Steam account username: ").strip()
        if not username:
            raise RuntimeError("No username entered")

        print("Logging in...")
        self._login(username)

    def get_match_data(self, game_mode: str) -> list:
        if not self.session:
            raise RuntimeError("No active session loaded, call load_session() first")

        # Determine which tab to query from GCPD
        # Supported game modes: wingman, competitive, premier
        supported_game_modes = {
            "wingman": "matchhistorywingman",
            "competitive": "matchhistorycompetitivepermap",
            "premier": "matchhistorypremier"
        }
        if game_mode not in supported_game_modes:
            raise RuntimeError(f"Unsupported game mode: {game_mode}")

        tab = supported_game_modes[game_mode]

        # Use the https://steamcommunity.com/my profile alias to avoid having to retrieve user's SteamID
        response = self.session.get(f"https://steamcommunity.com/my/gcpd/730?tab={tab}", timeout=30)
        if not response.ok:
            raise RuntimeError(f"Failed to fetch GCPD page: {response.text[:200]} ({response.status_code})")

        # Extract demo links from initial page
        matches = self._extract_matches(response.text)

        # For debugging login/authentication
        # with open("test.html", "w", encoding="utf-8") as file:
        #     file.write(response.text)

        # Extract tokens for pagination
        # Responses from GCPD are paginated, with the next page returned when the user presses the 'Load More History' button
        continue_token, session_id = self._extract_pagination_tokens(response.text)

        # CS2 demos are typically stored for only around 10 days
        # It is safe to assume that once 3 (arbitrary) empty pages are encountered, we have exceeded this threshold and should stop requesting additional pages
        consecutive_empty_pages = 0
        stop_on_empty_pages = 3
        found_content = len(matches) > 0

        # Prevent runaway requests by limiting the total number of pages that can be fetched
        page_count = 0
        page_limit = 20

        while continue_token and consecutive_empty_pages < stop_on_empty_pages and page_count < page_limit:
            data = self._get_next_page(tab, continue_token, session_id)

            # Extract demo links from pagination (AJAX request returns new HTML page content)
            _matches = self._extract_matches(data["html"])
            matches.extend(_matches)

            if _matches:
                found_content = True
                consecutive_empty_pages = 0
            elif found_content:
                # Only start counting empty pages after we've processed a page with download links
                consecutive_empty_pages += 1

            continue_token = data.get("continue_token")
            page_count += 1

        # Explain why processing stopped
        if not continue_token:
            print("Reached end of history")
        elif consecutive_empty_pages == stop_on_empty_pages:
            print(f"Stopped after {consecutive_empty_pages} consecutive pages with no demo links")
        elif page_count == page_limit:
            print(f"Stopped after {page_limit} pages")

        print(f"Found {len(matches)} demos")
        return matches

    def _get_next_page(self, tab: str, continue_token: str, session_id: str) -> dict:
        # This logic was reverse engineered from the JavaScript embedded in the GCPD page for handling these requests
        request = {
            "ajax": True,
            "tab": tab,
            "continue_token": continue_token,
            "sessionid": session_id
        }
        url = "https://steamcommunity.com/my/gcpd/730"
        response = self.session.get(url, params=request)
        if not response.ok:
            raise RuntimeError(f"Failed to fetch next page: {response.text[:200]} ({response.status_code})")

        data = response.json()
        if not data.get("success"):
            raise RuntimeError("AJAX request for the next GCPD page failed")

        return data

    def _extract_pagination_tokens(self, html: str) -> tuple:
        # Pagination tokens are extracted from the <script> component of the GCPD page
        # This logic was reverse engineered from the JavaScript embedded in the GCPD page for handling these requests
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

    def _extract_matches(self, html: str) -> list:
        parser = BeautifulSoup(html, "html.parser")

        # For extracting only demo link:
        # elements = parser.find_all("a", href=re.compile(r"https?://.*\.dem(?:\.bz2|\.gz)?", re.I))
        # for element in elements:
        #     print(element.parent.parent.parent)
        #     href = element.get("href")
        #     if href:
        #         download_links.append(href)

        # This implementation follows the HTML structure of the GCPD page, and is at the mercy of Valve's frontend engineers
        tables = parser.find_all("table", class_="csgo_scoreboard_inner_left")
        matches = []

        for table in tables:
            match = { }
            rows = table.find_all("tr")

            for row in rows:
                cell = row.find("td")
                if not cell:
                    continue

                text = cell.get_text(strip=True)

                if re.match(r"(Competitive|Wingman|Premier)", text, re.I):
                    # Game mode and map (e.g. Competitive Inferno)
                    components = text.split(" ", 1)
                    match["game_mode"] = components[0]
                    match["map"] = components[1]

                elif re.search(r"\d{4}-\d{2}-\d{2}.*GMT", text):
                    # Timestamp (GMT)
                    text = text.replace(" GMT", "").strip()  # Remove GMT suffix
                    match["timestamp"] = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")  # Convert to time

                # Download link
                # CS2 demo url format: https://DEMO_URL.dem.bz2/.gz
                download_link = cell.find("a", href=re.compile(r"https?://.*\.dem(?:\.bz2|\.gz)?", re.I))
                if download_link:
                    match["download_link"] = download_link.get("href")

                    # Only include matches with valid download links
                    matches.append(match)

        return matches

    def _login(self, username: str) -> None:
        # The account password is encrypted with Steam's public RSA key for an extra layer of security
        rsa_params = self._retrieve_rsa_params(username)
        password = getpass.getpass(f"Enter password for account {username}: ")
        encrypted_password = self._encrypt_password(password, rsa_params)

        response = self._login_with_credentials(username, encrypted_password, rsa_params)
        self._complete_steamguard_challenge(response)

        # Authentication succeeded, poll Steam for tokens
        tokens = self._retrieve_tokens(response)

        # Save session details for re authentication later
        print("Saving session details...")
        self.session_manager.save_session(username, tokens["access_token"], tokens["refresh_token"], tokens["session_id"])
        print("Success")

    def _login_with_credentials(self, username: str, password: str, rsa_params: dict) -> dict:
        url = "https://api.steampowered.com/IAuthenticationService/BeginAuthSessionViaCredentials/v1/"
        request = {
            "account_name": username,
            "encrypted_password": password,
            "encryption_timestamp": rsa_params["timestamp"],
            "remember_login": "true",
            # EAuthTokenPlatformType: 1 = SteamClient, 2 = WebBrowser, 3 = MobileApp
            # WebBrowser refresh tokens cannot be exchanged for new access tokens via GenerateAccessTokenForApp (Steam returns an empty response), so sessions would expire with the ~24h access token
            # MobileApp tokens can be refreshed (and renewed) through that API and still work for steamcommunity.com cookies
            "platform_type": 3,
            "website_id": "Mobile",
            "persistence": 1,  # ESessionPersistence_Persistent
            "device_friendly_name": "pycs2p",
        }
        response = requests.post(url, data=request, timeout=10)
        if not response.ok:
            raise RuntimeError(f"Failed to initiate authentication session: {response.text[:200]} ({response.status_code})")

        # Steam answers a wrong username or password with an empty response
        data = response.json()["response"]
        if "client_id" not in data:
            raise RuntimeError("Steam rejected the login, check the username and password")

        return data

    def _complete_steamguard_challenge(self, login_response: dict) -> None:
        allowed_confirmations = login_response.get("allowed_confirmations", [])
        if not allowed_confirmations:
            return  # No 2FA needed

        # Steam authentication requirements are alternate, not cumulative
        # Once any one method is satisfied, authentication is complete
        # Furthermore, authentication tokens are only returned on the first successful authentication method
        confirmation_types = [c.get("confirmation_type") for c in allowed_confirmations]

        # Priority order: mobile approval (4) > mobile 2FA code (3)
        if 4 in confirmation_types:
            print("Waiting on mobile confirmation...")
            return  # Confirmation will be detected when polling for tokens

        if 3 in confirmation_types:
            # Mobile 2FA
            code = input("Enter 2FA code from Steam mobile app: ").strip()
            if not code:
                raise RuntimeError("No Steam Guard code entered")

            self._submit_steamguard_code(login_response, code)
            return

        raise RuntimeError(f"Unsupported sign-in confirmation types: {confirmation_types}")

    def _submit_steamguard_code(self, login_response: dict, code: str) -> None:
        url = "https://api.steampowered.com/IAuthenticationService/UpdateAuthSessionWithSteamGuardCode/v1/"
        request = {
            "client_id": login_response["client_id"],
            "steamid": login_response["steamid"],
            "code_type": "3",  # EAuthSessionGuardType_DeviceCode
            "code": code,
        }
        response = requests.post(url, data=request, timeout=10)
        # Validity of the code itself is checked when polling for tokens
        if not response.ok:
            raise RuntimeError(f"Failed to submit Steam Guard code: {response.text[:200]} ({response.status_code})")

    def _retrieve_rsa_params(self, username: str) -> dict:
        url = "https://api.steampowered.com/IAuthenticationService/GetPasswordRSAPublicKey/v1/"
        response = requests.get(url, params={"account_name": username}, timeout=10)

        if not response.ok:
            raise RuntimeError(f"Failed to get RSA parameters: {response.text[:200]} ({response.status_code})")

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
                "access_token": data["access_token"],  # Required
                "session_id": "".join(random.choices(string.ascii_lowercase + string.digits, k=24)),
            }

        raise RuntimeError("Timed out waiting for the login to be approved")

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
        for name, value in cookies.items():
            if name == "session_id":
                name = "sessionid"
            session.cookies.set(name, value, domain='.steamcommunity.com', path='/')

        self.session = session

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass
