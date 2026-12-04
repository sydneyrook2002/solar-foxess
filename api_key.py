
import hashlib
import os
from getpass import getpass

import requests


# ==========================================================
# CONFIGURATION
# ==========================================================

BASE_URL = "https://developer-eu.foxesscloud.com"
TIMEOUT = 30

# True  = VS Code / PowerShell / CMD
# False = Online Python runner
INTERACTIVE = True

# Used when INTERACTIVE = False.
# Prefer environment variables over hardcoded credentials.
USERNAME = os.getenv("FOXESS_USERNAME", "")
PASSWORD = os.getenv("FOXESS_PASSWORD", "")

# Create a new key if no active key exists.
# Set True only after acknowledging the associated risks.
CREATE_IF_MISSING = False


# ==========================================================
# FOXESS CLIENT
# ==========================================================

class FoxESSAuthError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class FoxESSPortalClient:

    def __init__(self, username, password, *, base_url=BASE_URL, quiet=False):

        self.username = username.strip()
        self.base_url = (base_url or BASE_URL).rstrip("/")
        self.quiet = quiet

        self.password_hash = hashlib.md5(
            password.encode("utf-8")
        ).hexdigest()

        self.token = None

        self.session = requests.Session()

        self.session.headers.update({
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/",
            "User-Agent": "Mozilla/5.0"
        })

    def _log(self, *args):
        if not self.quiet:
            print(*args)

    # ------------------------------------------------------
    # COMMON HTTP REQUEST
    # ------------------------------------------------------

    def request(self, method, endpoint, payload=None):

        url = f"{self.base_url}{endpoint}"

        self._log(f"\n[REQUEST] {method} {endpoint}")

        response = self.session.request(
            method=method,
            url=url,
            json=payload,
            timeout=TIMEOUT,
            allow_redirects=False
        )

        self._log(f"[HTTP STATUS] {response.status_code}")

        if response.status_code in (401, 403):
            raise FoxESSAuthError("FoxESS rejected your username or password.", status_code=401)
        if not 200 <= response.status_code < 300:
            raise FoxESSAuthError(
                f"FoxESS OpenPlatform returned HTTP {response.status_code}.",
                status_code=502,
            )

        try:
            data = response.json()

        except ValueError:
            raise FoxESSAuthError(
                "FoxESS returned an invalid JSON response.",
                status_code=502,
            ) from None

        if not isinstance(data, dict):
            raise FoxESSAuthError("Unexpected response format.", status_code=502)

        errno = data.get("errno")
        message = data.get("msg")

        self._log(f"[FOXESS ERRNO] {errno}")
        self._log(f"[FOXESS MESSAGE] {message}")

        if errno != 0:
            auth_err = endpoint.startswith("/open-api-hub/auth/") or "reveal" in endpoint
            raise FoxESSAuthError(
                f"FoxESS error {errno}: {message or 'Authentication failed'}",
                status_code=401 if auth_err else 400,
            )

        return data.get("result")

    # ------------------------------------------------------
    # LOGIN
    # ------------------------------------------------------

    def login(self):

        self._log("\n" + "=" * 60)
        self._log("STEP 1: FOXESS LOGIN")
        self._log("=" * 60)

        result = self.request(
            "POST",
            "/open-api-hub/auth/login/v2",
            {
                "account": self.username,
                "password": self.password_hash
            }
        )

        if not isinstance(result, dict):
            raise FoxESSAuthError("Invalid login response.", status_code=502)

        self.token = result.get("token")

        if not self.token:
            raise FoxESSAuthError("Authorization token missing from FoxESS login.", status_code=401)

        self.session.headers.update({
            "Authorization": f"Bearer {self.token}"
        })

        self._log("\n[SUCCESS] Login successful")
        self._log(f"Username : {result.get('username')}")
        self._log(f"Name     : {result.get('name')}")
        self._log(f"User Type: {result.get('userType')}")
        self._log(f"Platform : {result.get('platform')}")

        self._log("\n[SUCCESS] Bearer token configured")

        return result

    # ------------------------------------------------------
    # LIST API KEYS
    # ------------------------------------------------------

    def list_api_keys(self):

        self._log("\n" + "=" * 60)
        self._log("STEP 2: FETCH API KEYS")
        self._log("=" * 60)

        result = self.request(
            "GET",
            "/open-api-hub/api-keys"
        )

        keys = None

        if isinstance(result, list):
            keys = result

        elif isinstance(result, dict):

            for field in (
                "list",
                "records",
                "items",
                "rows",
                "data",
                "apiKeys",
                "content",
                "keys"
            ):

                if isinstance(result.get(field), list):
                    keys = result[field]
                    break

        if keys is None:

            self._log(
                "[DEBUG] Result type:",
                type(result).__name__
            )

            if isinstance(result, dict):
                self._log(
                    "[DEBUG] Available fields:",
                    list(result.keys())
                )

            raise FoxESSAuthError(
                "Unknown API key list response structure.",
                status_code=502,
            )

        if not all(isinstance(key, dict) for key in keys):
            raise FoxESSAuthError("Invalid API key records.", status_code=502)

        self._log(f"\n[SUCCESS] Found {len(keys)} API key(s)")

        for index, key in enumerate(keys, start=1):

            self._log("\n" + "-" * 60)
            self._log(f"API KEY #{index}")
            self._log("-" * 60)

            self._log(f"Key ID    : {key.get('keyId')}")
            self._log(f"Masked Key: {key.get('maskedKey')}")
            self._log(f"Status    : {key.get('status')}")
            self._log(f"Created At: {key.get('createdAtText')}")
            self._log(f"Last Used : {key.get('lastUsedAtText')}")

        return keys

    # ------------------------------------------------------
    # REVEAL API KEY
    # ------------------------------------------------------

    def reveal_api_key(self, key_id):

        if not key_id:
            raise FoxESSAuthError("API key ID is missing.")

        self._log("\n" + "=" * 60)
        self._log("STEP 3: REVEAL EXISTING API KEY")
        self._log("=" * 60)

        result = self.request(
            "POST",
            f"/open-api-hub/api-keys/{key_id}/reveal",
            {
                "password": self.password_hash
            }
        )

        if not isinstance(result, str) or not result:
            raise FoxESSAuthError("Invalid API key reveal response.", status_code=502)

        self._log("\n[SUCCESS] API key revealed")

        return result

    # ------------------------------------------------------
    # CREATE API KEY
    # ------------------------------------------------------

    def create_api_key(self):

        self._log("\n" + "=" * 60)
        self._log("STEP 3: CREATE NEW API KEY")
        self._log("=" * 60)

        result = self.request(
            "POST",
            "/open-api-hub/api-keys",
            {
                "riskAcknowledged": True
            }
        )

        if not isinstance(result, dict):
            raise FoxESSAuthError("Invalid creation response.", status_code=502)

        api_key = result.get("apiKey")

        if not api_key:
            raise FoxESSAuthError("API key missing from response.", status_code=502)

        self._log("\n[SUCCESS] API key created")
        self._log(f"Key ID: {result.get('keyId')}")
        self._log(f"Status: {result.get('status')}")

        return result

    # ------------------------------------------------------
    # CLOSE SESSION
    # ------------------------------------------------------

    def close(self):

        self.session.close()

        self._log("\n[INFO] HTTP session closed.")


FoxESSClient = FoxESSPortalClient


def retrieve_or_create_foxess_api_key(
    username: str,
    password: str,
    *,
    create_if_missing: bool = True,
    base_url: str = BASE_URL,
    quiet: bool = True,
) -> dict:
    """Authenticate against FoxCloud OpenPlatform and reveal an existing key or create one."""
    clean_user = (username or "").strip()
    if not clean_user or not password:
        raise FoxESSAuthError("FoxESS username and password are required.", status_code=422)

    client = FoxESSPortalClient(clean_user, password, base_url=base_url, quiet=quiet)
    try:
        login_info = client.login()
        keys = client.list_api_keys()
        selected_key = select_api_key(keys, interactive=False)
        if selected_key:
            key_id = selected_key.get("keyId")
            api_key = client.reveal_api_key(key_id)
            return {
                "apiKey": api_key,
                "action": "revealed",
                "keyId": key_id,
                "maskedKey": selected_key.get("maskedKey") or (f"{api_key[:4]}...{api_key[-4:]}" if len(api_key) > 8 else "****"),
                "foxessUsername": login_info.get("username") or clean_user,
                "foxessName": login_info.get("name"),
            }
        if not create_if_missing:
            raise FoxESSAuthError("No active FoxESS API key was found on this account.", status_code=404)
        created = client.create_api_key()
        api_key = created["apiKey"]
        return {
            "apiKey": api_key,
            "action": "created",
            "keyId": created.get("keyId"),
            "maskedKey": f"{api_key[:4]}...{api_key[-4:]}" if len(api_key) > 8 else "****",
            "foxessUsername": login_info.get("username") or clean_user,
            "foxessName": login_info.get("name"),
        }
    except requests.exceptions.Timeout as exc:
        raise FoxESSAuthError("FoxESS OpenPlatform login timed out. Try again.", status_code=504) from exc
    except requests.exceptions.ConnectionError as exc:
        raise FoxESSAuthError("Could not connect to FoxESS OpenPlatform.", status_code=502) from exc
    finally:
        client.close()


# ==========================================================
# GET USER CREDENTIALS
# ==========================================================

def get_credentials():

    if INTERACTIVE:

        username = input(
            "\nFoxESS Username: "
        ).strip()

        password = getpass(
            "FoxESS Password: "
        )

    else:

        username = USERNAME.strip()
        password = PASSWORD

    if not username or not password:
        raise RuntimeError(
            "Username and password are required. "
            "Configure USERNAME and PASSWORD or "
            "enable INTERACTIVE mode."
        )

    return username, password


# ==========================================================
# SELECT API KEY
# ==========================================================

def select_api_key(keys, interactive=INTERACTIVE):

    active_keys = [
        key for key in keys
        if str(key.get("status", "")).upper() == "ACTIVE"
    ]

    if not active_keys:
        return None

    active_keys.sort(
        key=lambda key: int(key.get("createdAt") or 0),
        reverse=True
    )

    if interactive and len(active_keys) > 1:

        print("\nAvailable active API keys:")

        for index, key in enumerate(active_keys, start=1):

            print(
                f"{index}. "
                f"{key.get('maskedKey')} "
                f"({key.get('createdAtText')})"
            )

        while True:

            choice = input(
                "\nSelect API key number: "
            ).strip()

            if choice.isdigit():

                index = int(choice) - 1

                if 0 <= index < len(active_keys):
                    return active_keys[index]

            print("[ERROR] Invalid selection.")

    # Default: newest active API key
    return active_keys[0]


# ==========================================================
# MAIN WORKFLOW
# ==========================================================

def main():

    print("=" * 60)
    print("             FOXESS API KEY RETRIEVER")
    print("=" * 60)

    print(
        "Execution mode:",
        "Interactive" if INTERACTIVE else "Non-interactive"
    )

    client = None

    try:

        # Step 1: Credentials
        username, password = get_credentials()

        client = FoxESSClient(
            username,
            password
        )

        # Step 2: Login
        client.login()

        # Step 3: List existing keys
        keys = client.list_api_keys()

        # Step 4: Select active API key
        selected_key = select_api_key(keys)

        if selected_key:

            print(
                "\n[INFO] Selected API key:",
                selected_key.get("maskedKey")
            )

            api_key = client.reveal_api_key(
                selected_key.get("keyId")
            )

        else:

            print("\n[INFO] No active API keys found.")

            if INTERACTIVE:

                confirmation = input(
                    "Acknowledge risks and create "
                    "a new API key? (y/n): "
                ).strip().lower()

                create_key = confirmation == "y"

            else:

                create_key = CREATE_IF_MISSING

            if not create_key:
                raise RuntimeError(
                    "API key creation not authorized."
                )

            api_key = client.create_api_key()["apiKey"]

        # Final output
        print("\n" + "=" * 60)
        print("              RETRIEVAL SUCCESSFUL")
        print("=" * 60)

        print(f"\nAPI KEY: {api_key}\n")

        print("=" * 60)

        return api_key

    except requests.exceptions.Timeout:

        print("\n[ERROR] FoxESS request timed out.")

    except requests.exceptions.ConnectionError:

        print("\n[ERROR] Unable to connect to FoxESS.")
        print("Check internet access and network restrictions.")

    except (OSError, EOFError):

        print("\n[ERROR] Interactive input is unavailable.")
        print("Set INTERACTIVE = False.")
        print("Configure username and password.")

    except KeyboardInterrupt:

        print("\n[INFO] Operation cancelled.")

    except Exception as error:

        print(
            f"\n[ERROR] {type(error).__name__}: {error}"
        )

    finally:

        if client:
            client.close()

    return None


# ==========================================================
# ENTRY POINT
# ==========================================================

if __name__ == "__main__":
    main()
