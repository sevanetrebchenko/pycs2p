import json
import os
import hashlib


def get_rsa_key_hash(rsa_params: dict) -> str:
    """Creates a unique hash from RSA key parameters"""
    key = rsa_params["key"]
    key_data = f"{key.n}-{key.e}-{rsa_params['timestamp']}"
    return hashlib.sha256(key_data.encode()).hexdigest()

# Credential store structure:
# {
#     username (str): {
#         "password": str,
#         "key": str
#     },
#     { ... },
#     ...
# }

class SteamCredentialStore:
    def __init__(self, credential_file: str = "steam_accounts.json"):
        self.credential_file = credential_file
        self.accounts = self._load_account_data()

    # Context manager functions
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self._save_account_data()

    def _load_account_data(self) -> dict:
        if not os.path.exists(self.credential_file):
            return {}

        with open(self.credential_file, "r", encoding="utf-8") as file:
            return json.load(file)

    def _save_account_data(self):
        with open(self.credential_file, "w", encoding="utf-8") as file:
            json.dump(self.accounts, file, indent=4)

    def get_account_credentials(self, username: str) -> dict:
        for account in self.accounts:
            if account == username:
                return self.accounts[username]
        return {}

    def register_account(self, username: str, password: str, rsa_params: dict):
        self.accounts[username] = {
            "password": password,
            "key": get_rsa_key_hash(rsa_params)
        }
        self._save_account_data()
