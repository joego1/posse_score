# Email Setup (Gmail App Password)

Email results from Posse Score uses **Gmail's SMTP server** (`smtp.gmail.com`,
port 587). You cannot use your normal Gmail password. Google requires a
16-character **App Password** — think of it as a special "key" just for Posse
Score.

> **Short version:** turn on 2-Step Verification on the Gmail account, create
> an App Password at <https://myaccount.google.com/apppasswords>, and enter
> that 16-character App Password in Posse Score (not your regular Gmail
> password).

---

## Why your regular password does not work

Google no longer accepts a normal account password for SMTP email sending
("less secure app access" was removed). Trying to use your regular password
gives an error such as:

- `535 5.7.8 Username and Password not accepted`
- `Application-specific password required`
- `534 5.7.9 Please log in with your web browser...`

The fix is an **App Password**, which Google generates as a 16-character key
(shown like `abcd efgh ijkl mnop`). Enter it without spaces:
`abcdefghijklmnop`.

---

## One-time setup (about 5 minutes)

Use the Gmail account that will be the **sender** of the results.

1. **Turn on 2-Step Verification** (required before App Passwords appear):
   - Go to <https://myaccount.google.com/security>
   - Under "How you sign in to Google", choose **2-Step Verification** and
     follow the prompts (usually a phone number + code).
2. **Create an App Password:**
   - Go directly to <https://myaccount.google.com/apppasswords>
   - (Or: Google Account → Security → 2-Step Verification → App passwords.)
   - App name: type `Posse Score`
   - Click **Create**.
   - Google shows a 16-character password once. Copy it. You can paste it
     with or without the spaces; spaces are ignored by Google.
3. **Enter it in Posse Score:**

   **Web / tablet:**
   - Go to **Results** → **Email Results** (the page with "Email Setup").
   - **Email Address:** your full Gmail address, e.g. `myname@gmail.com`
   - **App Password:** the 16-character App Password (the "key"), **not**
     your normal Gmail password.
   - Tap **Save**. It should say "Email configured: ...".

   **CLI / command page:**
   ```text
   set_email myname@gmail.com abcdefghijklmnop
   ```
   (Put the 16-character app password with no spaces.)
4. **Test the setup:**
   ```text
   send_results test you@example.com
   ```
   Check that the test email arrives. `send_results dry` previews the email
   without sending anything.

---

## Sending results

1. Make sure every shooter who should receive results has an email address:
   - In **Manage Match**, edit the shooter and add their email, **or**
   - Have emails in the shadow registry so they carry into the match.
2. **Web:** Results → **Email Results** → **Send to N Recipient(s)** →
   **Yes, Send**.
   - The email body has the overall standings; full stage-by-stage results
     are attached as a `.txt` file.
3. **CLI:** `send_results` sends to everyone; `send_results test <email>`
   sends only to one address; `send_results dry` previews.

The sender emails each recipient separately (about 2 seconds apart), so a
large posse list takes a little time. Gmail free accounts allow roughly 500
outgoing emails per day.

---

## Common errors and fixes

| Message / symptom | Cause and fix |
|---|---|
| `Username and Password not accepted` / `535 5.7.8` | You entered your normal Gmail password, or mistyped the App Password. Create/use the 16-character App Password from <https://myaccount.google.com/apppasswords>. |
| `Application-specific password required` | Same fix: use an App Password, not your login password. |
| App Passwords page says it is unavailable | 2-Step Verification is not on, or this is a Google Workspace account whose admin has disabled App Passwords. Enable 2-Step Verification; for a Workspace account ask the admin or use a personal Gmail account as sender. |
| `Email credentials not configured` | Enter the address and App Password on the web Email Results page (Save), or run `set_email you@gmail.com <apppassword>`. |
| `No participants have email addresses` | Add shooter emails in Manage Match (`edit_shooter <alias>` in CLI) or load a shadow registry with emails. |
| `SMTP Error: ... timed out` / connection refused / network unreachable | The network is blocking outbound email (port 587). Venue WiFi often blocks SMTP. Try a phone hotspot or another internet connection. |
| Works for one email, then fails | Gmail rate limit (about 500/day for free accounts) or the App Password was revoked. Check <https://myaccount.google.com/apppasswords>. |
| Address rejected for one shooter | Typo in that shooter's email address; fix it on the roster and resend. |

If you suspect Google has revoked the App Password, delete the old one on the
App Passwords page, create a new one, and enter it in Posse Score again.

---

## Security notes

- The App Password is saved in the match database settings
  (`email_password` in `database_metadata`) and set as an environment variable
  for the session. Anyone with access to the database file or device can read
  it.
- Use a dedicated App Password for Posse Score and **revoke it** at
  <https://myaccount.google.com/apppasswords> when the match is over if you do
  not want to leave it on the account.
- Never use your main Google account password for this; an App Password can
  be revoked without changing your Google password.
- Delete or protect copies of the match database if you share it.

---

## Current limitation

Posse Score's email sender is currently hard-wired to **Gmail SMTP**
(`smtp.gmail.com`, port 587, STARTTLS). The sender address must be a Gmail /
Google account with an App Password. Other providers (Outlook, Yahoo, custom
SMTP servers) are not configurable in this version.
