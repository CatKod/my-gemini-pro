"""Is the transient 302 an EPOCH MISMATCH on __Secure-1PSIDTS?

The C# pool was written at 07:54:56Z with a psidts. The Chrome profile has since
re-minted a DIFFERENT psidts. Google ties a session pair to a rotation epoch.

Test matrix (all against https://gemini.google.com/app, 2-cookie shape):
  A: pool psid   + pool psidts    (both as written to accounts.json)
  B: pool psid   + live psidts    (current timestamp)
  C: live psid   + live psidts    (both current)
  D: pool psid   + NO psidts      (missing timestamp)
  E: pool psid   + garbage psidts

A 302 means "session rejected -> redirect to accounts.google.com".

The "live" cookies are read from the dedicated Chrome profile through CDP, not from a
file on disk: a file with real session cookies is a credential and must never be
committed.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

from orchestrator import cookie_sync as cs

POOL_FILE = Path(
    r"C:\Users\kimvi\AppData\Local\MyGeminiWebMcp\accounts.json")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
)
HDRS = {
    "User-Agent": UA,
    "Origin": "https://gemini.google.com",
    "Referer": "https://gemini.google.com/",
}


def probe(label, cookies):
    r = requests.get("https://gemini.google.com/app", cookies=cookies,
                     headers=HDRS, timeout=30, allow_redirects=True)
    redir = r.history and r.history[0].status_code
    print(f"{label:<28} status={r.status_code} redirect={redir} "
          f"final={r.url[:52]} token={'SNlM0e' in r.text}")
    return r


def live_cookies(account="kimperiod0126"):
    """The cookies the dedicated Chrome profile currently holds."""
    udd = cs.account_dir(account)
    port = cs._find_free_port(cs._account_port_base(account))
    with cs.ChromeSession(udd, port=port) as s:
        return s.cookies()


def main():
    pool = json.loads(POOL_FILE.read_text(encoding="utf-8"))
    acc = next(a for a in pool["accounts"] if a["name"] == "kimperiod0126")
    live = live_cookies()

    pool_psid = acc["psid"]
    pool_psidts = acc["psidts"]
    live_psid = live["__Secure-1PSID"]
    live_psidts = live["__Secure-1PSIDTS"]

    print(f"pool psid   = {pool_psid[:34]}")
    print(f"live psid   = {live_psid[:34]}")
    print(f"pool psidts = {pool_psidts[:34]}")
    print(f"live psidts = {live_psidts[:34]}")
    print(f"psid same?    {pool_psid == live_psid}")
    print(f"psidts same? {pool_psidts == live_psidts}")
    print()

    probe("A pool+pool", {"__Secure-1PSID": pool_psid, "__Secure-1PSIDTS": pool_psidts})
    probe("B pool+live", {"__Secure-1PSID": pool_psid, "__Secure-1PSIDTS": live_psidts})
    probe("C live+live", {"__Secure-1PSID": live_psid, "__Secure-1PSIDTS": live_psidts})
    probe("D pool+none", {"__Secure-1PSID": pool_psid})
    probe("E pool+garbage", {"__Secure-1PSID": pool_psid, "__Secure-1PSIDTS": "sidts-AAAA"})


if __name__ == "__main__":
    main()
