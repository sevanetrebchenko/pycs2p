import time
from datetime import datetime
import bs4
import requests
import rsa
import base64
import random
import string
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
            print("Establishing authenticated session...", end=" ")
            cookies = self.session_manager.get_session_cookies(username)
            self._configure_session(cookies)
            print("Done")
            return True

        print("Logging in...")
        success = self._login(username, password, save_credentials)
        return success

    def get_match_data(self, game_mode: str) -> list:
        if not self.session:
            print("No active session loaded - did you forget to call authenticate()?")
            return []

        # Determine which tab to query from GCPD
        # Supported game modes: wingman, competitive, premier
        supported_game_modes = {
            "wingman": "matchhistorywingman",
            "competitive": "matchhistorycompetitivepermap",
            "premier": "matchhistorypremier"
        }
        if game_mode not in supported_game_modes:
            print(f"Unsupported game mode: {game_mode}")
            return []

        tab = supported_game_modes[game_mode]

        # Use the https://steamcommunity.com/my profile alias to avoid having to retrieve user's SteamID
        response = self.session.get(f"https://steamcommunity.com/my/gcpd/730?tab={tab}", timeout=30)
        if not response.ok:
            print(f"Failed to fetch GCPD page: {response.text[:200]} ({response.status_code})")
            return []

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
            print(f"Failed to fetch next page: {response.text[:200]} ({response.status_code})")
            return {}

        data = response.json()
        if not data.get("success"):
            print("AJAX request failed")
            return {}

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
        download_links = []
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
                    match["game_mode"] = components[0].lower()
                    match["map"] = self._get_map_filename(components[1])

                elif re.search(r"\d{4}-\d{2}-\d{2}.*GMT", text):
                    # Timestamp (GMT)
                    text = text.replace(" GMT", "").strip()  # Remove GMT suffix
                    match["timestamp"] = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")  # Convert to time

                # Download link
                # CS2 demo url format: https://DEMO_URL.dem.bz2/.gz
                download_link = cell.find("a", href=re.compile(r"https?://.*\.dem(?:\.bz2|\.gz)?", re.I))
                if download_link:
                    match["download_url"] = download_link.get("href")

                    # Only include matches with valid download links
                    matches.append(match)

        return matches

    def _get_map_filename(self, name: str) -> str:
        # Non-exhaustive list of (semi) active CS2 maps (Wingman/Competitive)
        # https://developer.valvesoftware.com/wiki/Counter-Strike_2/Maps
        mapping = {
            "Train": "de_train",
            "Agency": "cs_agency",
            "Italy": "cs_italy",
            "Office": "cs_office",
            "Ancient": "de_ancient",
            "Ancient (Night)": "de_ancient_night",
            "Anubis": "de_anubis",
            "Brewery": "de_brewery",
            "Cobblestone": "de_cbble",
            "Dogtown": "de_dogtown",
            "Dust II": "de_dust2",
            "Grail": "de_grail",
            "Inferno": "de_inferno",
            "Jura": "de_jura",
            "Mirage": "de_mirage",
            "Nuke": "de_nuke",
            "Overpass": "de_overpass",
            "Vertigo": "de_vertigo",
        }
        return mapping[name]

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
        self.session_manager.save_session(username, tokens["access_token"], tokens["refresh_token"], tokens["session_id"])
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
                "access_token": data["access_token"],  # Required
                "session_id": "".join(random.choices(string.ascii_lowercase + string.digits, k=24)),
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
        for name, value in cookies.items():
            if name == "session_id":
                name = "sessionid"
            session.cookies.set(name, value, domain='.steamcommunity.com', path='/')

        self.session = session

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass
