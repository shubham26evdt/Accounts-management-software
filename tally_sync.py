"""TallyPrime sync, all in one file. Needs Python 3.8 or later, no extra packages.

  python tally_sync.py demo     try it with a built-in pretend Tally
  python tally_sync.py button   create sync_button.tdl to load in TallyPrime
  python tally_sync.py          run the app (auto-sync + web page)
  python tally_sync.py sync     sync once and exit

Fill in the settings below first. This app never writes to Tally.
"""
import html
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

# ---- Settings: change these, or set environment variables ----
TALLY_URL = os.getenv("TALLY_URL", "http://192.168.1.10:9000")  # Tally PC IP
COMPANY = os.getenv("TALLY_COMPANY", "")  # exact company name; empty = current one
APP_IP = os.getenv("APP_IP", "192.168.1.20")  # IP of the VM running this app
ENCODING = os.getenv("TALLY_ENCODING", "utf-16")  # "utf-16" or "utf-8"
DB_FILE = os.getenv("DB_FILE", "tally_data.db")
APP_PORT = int(os.getenv("APP_PORT", "8000"))
APP_HOST = os.getenv("APP_HOST", "0.0.0.0")  # lets the Tally PC reach this app
SYNC_TOKEN = os.getenv("SYNC_TOKEN", "")  # make up a long secret; same in the .tdl
AUTO_SYNC_SECONDS = int(os.getenv("AUTO_SYNC_SECONDS", "30"))  # 0 = off
TIMEOUT_SECONDS = 30
RETRIES = 3
RETRY_WAIT_SECONDS = 2


class TallyError(Exception):
    pass


sync_lock = threading.Lock()  # only one sync at a time
sync_requested = threading.Event()  # set when the Tally button is pressed
last_error = ""


# ---- Step 2: build the XML request ----
def build_request(company=""):
    company_tag = (
        f"<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>" if company else ""
    )
    return f"""<ENVELOPE>
 <HEADER>
  <VERSION>1</VERSION>
  <TALLYREQUEST>Export</TALLYREQUEST>
  <TYPE>Collection</TYPE>
  <ID>AppLedgers</ID>
 </HEADER>
 <BODY>
  <DESC>
   <STATICVARIABLES>
    <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
    {company_tag}
   </STATICVARIABLES>
   <TDL>
    <TDLMESSAGE>
     <COLLECTION NAME="AppLedgers">
      <TYPE>Ledger</TYPE>
      <FETCH>Name, Parent, ClosingBalance, GUID</FETCH>
     </COLLECTION>
    </TDLMESSAGE>
   </TDL>
  </DESC>
 </BODY>
</ENVELOPE>"""


# ---- Steps 3 to 6: send it and read the reply ----
def decode(raw):
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    if b"\x00" in raw[:4]:
        return raw.decode("utf-16-le")
    return raw.decode("utf-8-sig", errors="replace")


def post_to_tally(xml_text):
    wire = "utf-16-le" if ENCODING == "utf-16" else "utf-8"
    request = urllib.request.Request(
        TALLY_URL,
        data=xml_text.encode(wire),
        headers={"Content-Type": f"text/xml; charset={ENCODING}"},
        method="POST",
    )
    # Ignore system proxy settings: Tally is on the local network.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
        return decode(response.read())


# ---- Step 8: clean and parse ----
def _valid_xml_char(code):
    return (
        code in (9, 10, 13)
        or 0x20 <= code <= 0xD7FF
        or 0xE000 <= code <= 0xFFFD
        or 0x10000 <= code <= 0x10FFFF
    )


def clean_xml(text):
    def check(match):
        ref = match.group(1)
        code = int(ref[1:], 16) if ref.startswith("x") else int(ref)
        return match.group(0) if _valid_xml_char(code) else ""

    text = re.sub(r"&#(x[0-9A-Fa-f]+|\d+);", check, text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return re.sub(r"^\s*<\?xml[^>]*\?>", "", text).strip()


def parse_amount(value):
    value = (value or "").replace(",", "").strip()
    if not value:
        return "0"
    try:
        return str(Decimal(value))
    except InvalidOperation:
        return None  # e.g. foreign currency text: do not guess a number


def parse_ledgers(reply):
    try:
        root = ET.fromstring(clean_xml(reply))
    except ET.ParseError as error:
        raise TallyError(f"Could not read Tally's reply: {error}")

    # Step 7: STATUS 1 means success
    if (root.findtext("./HEADER/STATUS") or "").strip() != "1":
        detail = root.findtext(".//LINEERROR") or "no STATUS = 1 in the reply"
        raise TallyError(f"Tally reported a failure: {detail}")

    # Look only inside DATA, because other sections can reuse the LEDGER tag
    ledgers = []
    for node in root.findall("./BODY/DATA/COLLECTION/LEDGER"):
        name = node.get("NAME") or node.findtext("NAME") or ""
        ledgers.append(
            {
                "guid": (node.findtext("GUID") or name).strip(),
                "name": name.strip(),
                "parent": (node.findtext("PARENT") or "").strip(),
                "balance": parse_amount(node.findtext("CLOSINGBALANCE")),
            }
        )
    return ledgers


def fetch_ledgers():
    last_error = None
    for attempt in range(1, RETRIES + 2):  # first try + retries
        try:
            return parse_ledgers(post_to_tally(build_request(COMPANY)))
        except (OSError, TallyError) as error:  # OSError covers network errors
            last_error = error
            print(f"Attempt {attempt} failed: {error}", file=sys.stderr)
            if attempt <= RETRIES:
                time.sleep(RETRY_WAIT_SECONDS)
    raise TallyError(f"Sync failed after {RETRIES + 1} attempts: {last_error}")


# ---- Step 9: save ----
def open_db():
    db = sqlite3.connect(DB_FILE)
    db.execute(
        """CREATE TABLE IF NOT EXISTS ledgers (
               company TEXT, guid TEXT, name TEXT, parent TEXT,
               balance TEXT, synced_at TEXT,
               PRIMARY KEY (company, guid))"""
    )
    return db


def sync():
    with sync_lock:
        return _sync()


def _sync():
    ledgers = fetch_ledgers()
    if not ledgers:
        raise TallyError("Tally returned no ledgers. Saved data was left unchanged.")
    now = datetime.now().isoformat(sep=" ", timespec="seconds")
    db = open_db()
    try:
        with db:  # one transaction: all or nothing
            db.execute("DELETE FROM ledgers WHERE company = ?", (COMPANY,))
            db.executemany(
                "INSERT INTO ledgers VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (COMPANY, l["guid"], l["name"], l["parent"], l["balance"], now)
                    for l in ledgers
                ],
            )
    finally:
        db.close()
    return len(ledgers)


def run_sync():
    global last_error
    try:
        message = f"Synced {sync()} ledgers."
        last_error = ""
    except Exception as error:  # keep the app running whatever goes wrong
        message = last_error = str(error)
    return message


def sync_worker():
    """Syncs on a timer, and at once when the Tally button is pressed."""
    while True:
        sync_requested.wait(AUTO_SYNC_SECONDS or None)
        sync_requested.clear()
        run_sync()


# ---- Step 10: show ----
def format_balance(value):
    if value is None:
        return "Check in Tally"
    amount = Decimal(value)
    if amount == 0:
        return "0.00"
    side = "Dr" if amount < 0 else "Cr"  # Tally XML: debit is negative
    return f"{abs(amount):,.2f} {side}"


def render_page(message=""):
    db = open_db()
    try:
        rows = db.execute(
            "SELECT name, parent, balance, synced_at FROM ledgers "
            "WHERE company = ? ORDER BY name",
            (COMPANY,),
        ).fetchall()
    finally:
        db.close()
    body = "".join(
        f"<tr><td>{html.escape(n)}</td><td>{html.escape(p)}</td>"
        f"<td align='right'>{format_balance(b)}</td></tr>"
        for n, p, b, _ in rows
    )
    last = rows[0][3] if rows else "never"
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8">
<meta http-equiv="refresh" content="10;url=/"><title>Tally ledgers</title>
<style>body{{font-family:sans-serif;margin:2rem}}table{{border-collapse:collapse}}
td,th{{border:1px solid #ccc;padding:6px 12px}}</style></head><body>
<h1>Ledgers</h1>
<form method="post" action="/sync"><button>Sync now</button></form>
<p>{html.escape(message)}</p>
<p style="color:#b00">{html.escape(last_error)}</p>
<p>Last sync: {last} | {len(rows)} ledgers</p>
<table><tr><th>Ledger</th><th>Group</th><th>Closing balance</th></tr>{body}</table>
</body></html>"""


def tally_ip():
    return socket.gethostbyname(urllib.parse.urlparse(TALLY_URL).hostname)


class App(BaseHTTPRequestHandler):
    def _send(self, text, content_type="text/html"):
        data = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _is_local(self):  # there is no login, so ledgers stay on this machine
        return self.client_address[0] == "127.0.0.1"

    def do_GET(self):
        if not self._is_local():
            self.send_error(403)
        elif self.path != "/":
            self.send_error(404)
        else:
            self._send(render_page())

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/tally-sync/"):
            self._from_tally()
        elif not self._is_local():
            self.send_error(403)
        elif self.path == "/sync":  # button on the web page
            self._send(render_page(run_sync()))
        else:
            self.send_error(404)

    def _from_tally(self):
        caller = self.client_address[0]
        if (
            not SYNC_TOKEN
            or self.path != f"/tally-sync/{SYNC_TOKEN}"
            or caller != tally_ip()
        ):
            print(f"Rejected sync request from {caller}", file=sys.stderr)
            self.send_error(403)
            return
        # Reply at once and sync afterwards: Tally is waiting for this reply,
        # so it may not be able to answer our data request until it gets it.
        sync_requested.set()
        self._send(
            "<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER>"
            "<BODY></BODY></ENVELOPE>",
            "text/xml",
        )


# ---- Button file for TallyPrime ----
TDL_TEMPLATE = """;; Adds a "Sync to App" button to the Gateway of Tally.
;; Created by tally_sync.py. Contains your secret: do not share it.

[#Menu: Gateway of Tally]
    Add         : Button    : AppSyncButton

[Button: AppSyncButton]
    Title       : "Sync to App"
    Key         : Ctrl + Y
    Action      : HTTP Post : @@AppSyncURL : ASCII : AppSyncRequest

[System: Formula]
    AppSyncURL  : "__URL__"

;; The small XML message sent to the app
[Report: AppSyncRequest]
    Form        : AppSyncRequest

[Form: AppSyncRequest]
    Part        : AppSyncRequest

[Part: AppSyncRequest]
    Line        : AppSyncRequest

[Line: AppSyncRequest]
    Field       : AppSyncSource
    XML Tag     : "REQUEST"

[Field: AppSyncSource]
    Use         : Name Field
    Set As      : "sync"
    XML Tag     : "SOURCE"
"""


def write_button_file():
    if not re.fullmatch(r"[A-Za-z0-9_-]{12,}", SYNC_TOKEN):
        sys.exit("Set SYNC_TOKEN first: 12 or more letters, digits, - or _")
    url = f"http://{APP_IP}:{APP_PORT}/tally-sync/{SYNC_TOKEN}"
    with open("sync_button.tdl", "w", encoding="ascii") as file:
        file.write(TDL_TEMPLATE.replace("__URL__", url))
    print(f"Created sync_button.tdl for {APP_IP}:{APP_PORT}")


# ---- Pretend Tally with made-up data (demo only) ----
REPLY = """<ENVELOPE>
 <HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER>
 <BODY>
  <DESC><CMPINFO><LEDGER>0</LEDGER></CMPINFO></DESC>
  <DATA><COLLECTION>
   <LEDGER NAME="Sample Cash"><GUID>demo-1</GUID>
    <PARENT>Cash-in-Hand</PARENT><CLOSINGBALANCE>-12500.00</CLOSINGBALANCE></LEDGER>
   <LEDGER NAME="Sample Supplier"><GUID>demo-2</GUID>
    <PARENT>&#4; Primary</PARENT><CLOSINGBALANCE>8400.50</CLOSINGBALANCE></LEDGER>
   <LEDGER NAME="Sample ₹ Account"><GUID>demo-3</GUID>
    <PARENT>Sundry Debtors</PARENT><CLOSINGBALANCE></CLOSINGBALANCE></LEDGER>
  </COLLECTION></DATA>
 </BODY>
</ENVELOPE>"""


class MockTally(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        utf16 = "utf-16" in self.headers.get("Content-Type", "").lower()
        data = REPLY.encode("utf-16-le" if utf16 else "utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    if command == "button":
        write_button_file()
    elif command == "sync":
        try:
            print(f"Synced {sync()} ledgers.")
        except TallyError as error:
            sys.exit(str(error))
    elif command in ("run", "demo"):
        if command == "demo":  # separate database, nothing leaves this machine
            TALLY_URL, COMPANY = "http://127.0.0.1:9000", ""
            DB_FILE, APP_HOST = "tally_demo.db", "127.0.0.1"
            mock_server = ThreadingHTTPServer(("127.0.0.1", 9000), MockTally)
            threading.Thread(target=mock_server.serve_forever, daemon=True).start()
            print("DEMO: using made-up data, not your Tally.")
        elif not SYNC_TOKEN:
            print("SYNC_TOKEN is empty: the button in Tally will be rejected.")
        threading.Thread(target=sync_worker, daemon=True).start()
        sync_requested.set()  # sync once at start
        print(f"Open http://127.0.0.1:{APP_PORT}  (Ctrl+C to stop)")
        ThreadingHTTPServer((APP_HOST, APP_PORT), App).serve_forever()
    else:
        sys.exit("Use: python tally_sync.py [demo | button | sync]")
