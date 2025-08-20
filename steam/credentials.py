import json
import os


class SteamCredentialStore:
    def __init__(self, credential_file: str = "steam_accounts.json"):
        self.credential_file = credential_file
        self.accounts = self._load_account_data()

    def _load_account_data(self) -> list:
        if not os.path.exists(self.credential_file):
            return []

        with open(self.credential_file, "r") as file:
            return json.load(file).get("accounts", [])

    def has_account_registration(self, username: str) -> bool:
        return bool([account for account in self.accounts if account["username"] == username])

    def get_account_credentials(self, username: str) -> dict:
        for account in self.accounts:
            if account["username"] == username:
                return account
        return {}