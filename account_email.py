"""Send sign-up and recovery links over HTTPS, including on Render Free."""

import os
from urllib.parse import urlsplit

import requests


def email_configured() -> bool:
    url = urlsplit(os.getenv("SOLAR_PUBLIC_URL", ""))
    return bool(os.getenv("RESEND_API_KEY") and os.getenv("SOLAR_EMAIL_FROM")
                and url.scheme == "https" and url.hostname
                and not any((url.username, url.password, url.query, url.fragment))
                and url.path in {"", "/"})


def send_account_link(email: str, purpose: str, token: str) -> None:
    url = os.environ["SOLAR_PUBLIC_URL"].rstrip("/")
    link = f"{url}/#{purpose}={token}"
    subject = "Finish creating your Solar Monitor account" if purpose == "register" else "Reset your Solar Monitor password"
    response = requests.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {os.environ['RESEND_API_KEY']}"},
        json={
            "from": os.environ["SOLAR_EMAIL_FROM"],
            "to": [email],
            "subject": subject,
            "text": f"Open this link within 30 minutes:\n\n{link}\n\nIf you did not request it, you can ignore this email.",
        },
        timeout=10,
        allow_redirects=False,
    )
    response.raise_for_status()
    if not response.ok or not response.json().get("id"):
        raise RuntimeError("The mail API did not confirm delivery acceptance.")
