"""Send the day-6 Gmail OAuth reminder for SportPass."""
from __future__ import annotations

import datetime as dt
import os
from email.mime.text import MIMEText

from app.services.gmail_api_service import send_gmail_message


def main() -> None:
    refreshed_at_raw = os.environ["GMAIL_OAUTH_REFRESHED_AT"]
    refreshed_at = dt.datetime.fromisoformat(refreshed_at_raw.replace("Z", "+00:00"))
    if refreshed_at.tzinfo is None:
        refreshed_at = refreshed_at.replace(tzinfo=dt.UTC)

    age = dt.datetime.now(dt.UTC) - refreshed_at.astimezone(dt.UTC)
    if not dt.timedelta(days=6) <= age < dt.timedelta(days=7):
        print(f"No OAuth reminder needed; token age is {age}.")
        return

    message = MIMEText(
        "Hey Admin,\n\n"
        "You need to refresh the Gmail OAuth token used for SportPass email sending.\n\n"
        "Please re-authorize Gmail and update GMAIL_OAUTH_REFRESH_TOKEN in Render "
        "before client emails stop sending.\n\n"
        "Regards,\nSportPass Bot"
    )
    message["From"] = "SportPass Bot <sportpassind@gmail.com>"
    message["To"] = "sportpassind@gmail.com, suhruth.mv@gmail.com"
    message["Subject"] = "Action needed: refresh SportPass Gmail OAuth token"
    send_gmail_message(message)
    print("OAuth reminder sent.")


if __name__ == "__main__":
    main()
