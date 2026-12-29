"""Watch builder: a visitor designs a watch and submits it to the owner.

Owner's list of submissions: add ?view=orders to the app's address.
"""
import base64
import hmac
import json
import smtplib
import sqlite3
import ssl
from contextlib import closing
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

HERE = Path(__file__).parent
DB = HERE / "submissions.db"
watch_builder = components.declare_component("watch_builder", path=str(HERE / "watch_component"))

st.set_page_config(page_title="Watch builder", page_icon="⌚", layout="wide")


def secret(name, default=""):
    try:
        return st.secrets.get(name, default)
    except Exception:  # no secrets file yet
        return default


def log(*parts):
    print(*parts, flush=True)  # flush so the line shows in the logs right away


def mail_login():
    """Sender address and password, or the names of the secrets that are missing."""
    user, password = str(secret("SMTP_USER")).strip(), str(secret("SMTP_PASSWORD")).strip()
    host = str(secret("SMTP_HOST") or "smtp.gmail.com").strip()
    if host == "smtp.gmail.com":
        password = "".join(password.split())  # Google shows app passwords with spaces
    missing = [n for n, v in (("SMTP_USER", user), ("SMTP_PASSWORD", password)) if not v]
    return user, password, host, missing


def open_mail(user, password, host):
    """Log in to the mail server: SSL on port 465 first, then STARTTLS on port 587."""
    problems = []
    for port in (465, 587):
        server, step = None, "connect"
        try:
            if port == 465:
                server = smtplib.SMTP_SSL(host, port, timeout=20, context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(host, port, timeout=20)
                step = "encrypt"
                server.starttls(context=ssl.create_default_context())
            step = "login"
            server.login(user, password)
            return server
        except smtplib.SMTPAuthenticationError:
            server.close()
            raise
        except (smtplib.SMTPException, OSError) as e:
            if server:
                server.close()
            problems.append(f"port {port} at {step}: {type(e).__name__}")
            log("mail server", host, problems[-1], repr(e))
    raise ConnectionError("; ".join(problems))


def connect():
    con = sqlite3.connect(DB)
    con.execute(
        "CREATE TABLE IF NOT EXISTS submissions "
        "(id TEXT PRIMARY KEY, at TEXT, who TEXT, note TEXT, sheet TEXT, code TEXT, png BLOB)"
    )
    return con


def tidy(value):
    """Check and trim what the browser sent. Raises if it is not a submission."""
    sheet = [(str(k)[:40], str(v)[:200]) for k, v in value["sheet"]][:20]
    head, _, data = str(value.get("png", "")).partition(",")
    png = b""
    if head == "data:image/png;base64" and len(data) < 6_000_000:
        png = base64.b64decode(data)
    who = " ".join(str(value["who"]).split())[:60]
    if not who or not sheet:
        raise ValueError("incomplete submission")
    return dict(
        id=str(value["id"])[:40],
        at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        who=who,
        note=str(value.get("note", ""))[:600],
        sheet=sheet,
        code=str(value["code"])[:4000],
        png=png,
    )


def save(s):
    with closing(connect()) as con, con:
        con.execute(
            "INSERT OR IGNORE INTO submissions VALUES (?,?,?,?,?,?,?)",
            (s["id"], s["at"], s["who"], s["note"], json.dumps(s["sheet"]), s["code"], s["png"]),
        )


def email(s):
    user, password, host, missing = mail_login()
    if missing:
        log("email skipped: not set in Secrets:", ", ".join(missing))
        return False
    m = EmailMessage()
    m["Subject"] = f"Watch design from {s['who']}"
    m["From"] = user
    m["To"] = secret("NOTIFY_EMAIL") or user
    lines = [f"{k}: {v}" for k, v in s["sheet"]]
    m.set_content(
        f"{s['who']} submitted a watch.\n\n" + "\n".join(lines)
        + f"\n\nNotes: {s['note'] or 'none'}\n\nBuild code (paste it in the Builds tab):\n{s['code']}\n"
    )
    if s["png"]:
        m.add_attachment(s["png"], maintype="image", subtype="png", filename="watch.png")
    with open_mail(user, password, host) as server:
        server.send_message(m)
    log("email sent")
    return True


def receive(value):
    """Store and email one submission. It counts as received if either one works."""
    try:
        s = tidy(value)
    except Exception as e:
        log("rejected submission:", repr(e))
        return False
    ok = False
    for step in (save, email):
        try:
            ok = step(s) is not False or ok
        except Exception as e:
            log(f"{step.__name__} failed:", repr(e))
    return ok


def orders_page():
    st.title("Submitted watches")
    expected = secret("OWNER_PASSWORD")
    if not expected:
        st.info("Set OWNER_PASSWORD in the app's secrets to open this page.")
        return
    given = st.text_input("Password", type="password")
    if not hmac.compare_digest(given.encode(), str(expected).encode()):
        if given:
            st.error("Wrong password.")
        return
    missing = mail_login()[3]
    if missing:
        st.warning("Submissions are not being emailed. Missing from Secrets: " + ", ".join(missing))
    elif st.button("Send a test email"):
        test = dict(who="Test", sheet=[("Test", "Email is working")], note="", code="none", png=b"")
        try:
            with st.spinner("Sending…"):
                email(test)
            st.success(f"Sent to {secret('NOTIFY_EMAIL') or secret('SMTP_USER')}. Check spam if it is not in your inbox.")
        except smtplib.SMTPAuthenticationError:
            st.error("The mail server refused the login. For Gmail, SMTP_PASSWORD must be an app password for the SMTP_USER account.")
        except Exception as e:
            log("test email failed:", repr(e))
            st.error(f"The email could not be sent. {type(e).__name__}: {e}")
    with closing(connect()) as con:
        rows = con.execute("SELECT at, who, note, sheet, code, png FROM submissions ORDER BY at DESC").fetchall()
    if not rows:
        st.write("Nothing submitted yet.")
    for at, who, note, sheet, code, png in rows:
        with st.container(border=True):
            left, right = st.columns([1, 2])
            if png:
                left.image(png)
            right.text(f"{who}\n{at[:16].replace('T', ' ')} UTC")
            right.text("\n".join(f"{k}: {v}" for k, v in json.loads(sheet)))
            if note:
                right.text(f"Notes: {note}")
            right.code(code, language=None, wrap_lines=True)


if st.query_params.get("view") == "orders":
    orders_page()
else:
    st.markdown(
        "<style>.stMainBlockContainer,.block-container{padding:0;max-width:none}"
        "header[data-testid=stHeader],footer{display:none}"
        ".stMain [data-testid=stVerticalBlock]{gap:0}"
        # Fill the visible screen. dvh follows Safari's address bar as it shows and hides.
        "iframe[title$=watch_builder]{display:block;height:100vh!important;height:100dvh!important}"
        "[data-testid=stElementContainer]:has(style){display:none}</style>",
        unsafe_allow_html=True,
    )
    value = watch_builder(receipt=st.session_state.get("receipt"), key="watch", default=None)
    last = st.session_state.get("receipt") or {}
    if isinstance(value, dict) and value.get("id") != last.get("id"):
        st.session_state["receipt"] = {"id": value.get("id"), "ok": receive(value)}
        st.rerun()
