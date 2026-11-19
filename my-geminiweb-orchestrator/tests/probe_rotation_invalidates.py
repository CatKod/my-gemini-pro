"""Decisive test: does rotating the 1PSIDTS epoch invalidate the PREVIOUS 1PSIDTS?

The orchestrator's Chrome profile re-mints __Secure-1PSIDTS. If that invalidates
the old value server-side, then any consumer still holding the old value gets a
302 -- which is exactly what the MCP server does, because it never reloads its
pool from disk.

Test: send the OLD (pre-rotation) psidts, then the CURRENT one, same psid.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

from orchestrator import cookie_sync as cs

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
)
HDRS = {
    "User-Agent": UA,
    "Origin": "https://gemini.google.com",
    "Referer": "https://gemini.google.com/",
}
URL = "https://gemini.google.com/app"


def probe(label, psid, psidts):
    r = requests.get(URL, cookies={"__Secure-1PSID": psid, "__Secure-1PSIDTS": psidts},
                     headers=HDRS, timeout=30, allow_redirects=False)
    print(f"{label:<34} status={r.status_code} loc={r.headers.get('Location', '-')[:60]}")
    return r


def main():
    account = "kimperiod0126"
    udd = cs.account_dir(account)
    port = cs._find_free_port(cs._account_port_base(account))
    with cs.ChromeSession(udd, port=port) as s:
        live = s.cookies()
    psid = live["__Secure-1PSID"]
    current = live["__Secure-1PSIDTS"]

    # The value the pool file holds. It is a different rotation epoch than the one the
    # live profile just minted, which is the whole point of the test.
    #
    # It is read from the pool file rather than hardcoded: a session token pasted into a
    # source file is a credential, and the repository is public.
    pool_file = cs.POOLS_DIR / f"{cs.default_pool_for(account)}.json"
    OLD_PSIDTS = ""
    try:
        payload = cs._read_json(pool_file)
        for item in (payload or {}).get("cookies") or []:
            if item.get("name") == "__Secure-1PSIDTS":
                OLD_PSIDTS = item.get("value", "")
                break
    except Exception:
        pass

    print(f"psid    = {psid[:30]}...")
    print(f"current = {current[:44]}")
    print(f"old     = {OLD_PSIDTS[:44]}")
    print()

    probe("current psidts", psid, current)
    if OLD_PSIDTS:
        probe("OLD psidts (pre-rotation)", psid, OLD_PSIDTS)
    probe("current again", psid, current)

    print()
    print("Now force a rotation and retry the old value:")
    with cs.ChromeSession(udd, port=port) as s:
        c = s._cdp
        t = c.open_page("about:blank")
        sid = c.attach(t)
        for name in ("__Secure-1PSIDTS", "__Secure-3PSIDTS"):
            try:
                c.call("Network.deleteCookies",
                       {"name": name, "domain": ".google.com"}, session_id=sid)
            except Exception:
                pass
        c.call("Page.enable", {}, session_id=sid)
        c.call("Page.navigate", {"url": "https://gemini.google.com/app"}, session_id=sid)
        import time
        time.sleep(12)
        rotated = c.get_cookies(domain="google.com")

    new_ts = rotated.get("__Secure-1PSIDTS", "")
    print(f"rotated to = {new_ts[:44]}")
    print(f"changed?   = {new_ts != current}")
    print()
    probe("current (pre-rotation value)", psid, current)
    probe("rotated value", psid, new_ts)


if __name__ == "__main__":
    main()
