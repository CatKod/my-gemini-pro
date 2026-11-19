"""Decisive test: can the orchestrator's own Chrome profile RECOVER a dead session
by itself, without the user signing in again?

Hypothesis
----------
A Chrome profile that is signed in holds a *persistent* session (refresh token +
`SID`/`SSID`/`APISID`). When `__Secure-1PSID` / `__Secure-1PSIDTS` expire, Google
can mint a new session from that persistent state **without any credential prompt**.

If that holds, the harvest path becomes fully automatic:
    open the dedicated Chrome -> Google silently issues a new 1PSID -> read it over CDP.

Test
----
1. Snapshot the cookies of the dedicated profile.
2. Delete ONLY `__Secure-1PSID` and `__Secure-1PSIDTS` (the session pair).
   The persistent cookies (`SID`, `SSID`, `APISID`, ...) stay.
3. Open the profile, load gemini.google.com, read the cookies again.
4. Did a NEW `__Secure-1PSID` come back?

The dedicated profile belongs to the orchestrator, never to the user's real
Chrome profile, so deleting cookies there cannot log the user out of anything.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator import cookie_sync
from orchestrator import cdp

ACCOUNT = sys.argv[1] if len(sys.argv) > 1 else "kimperiod0126"
GEMINI = "https://gemini.google.com/app"


def snap(cookies):
    return {
        "n": len(cookies),
        "psid": (cookies.get("__Secure-1PSID") or "")[:20],
        "psidts": (cookies.get("__Secure-1PSIDTS") or "")[:20],
        "has_sid": bool(cookies.get("SID")),
        "has_ssid": bool(cookies.get("SSID")),
        "has_apisid": bool(cookies.get("APISID")),
        "has_1psidcc": bool(cookies.get("__Secure-1PSIDCC")),
        "has_3psid": bool(cookies.get("__Secure-3PSID")),
    }


def main():
    udd = cookie_sync.account_dir(ACCOUNT)
    port = cookie_sync._find_free_port(cookie_sync._account_port_base(ACCOUNT))

    # -- step 1: before ------------------------------------------------
    with cookie_sync.ChromeSession(udd, port=port) as s:
        before = s.cookies()
    print("before  :", json.dumps(snap(before)))

    if not before.get("__Secure-1PSID"):
        print("FAIL: profile has no 1PSID to begin with")
        return 1

    old_psid = before["__Secure-1PSID"]
    old_psidts = before.get("__Secure-1PSIDTS", "")

    # -- step 2: kill only the session pair -----------------------------
    with cookie_sync.ChromeSession(udd, port=port) as s:
        c = s._cdp
        target_id = c.open_page("about:blank")
        sid = c.attach(target_id)
        deleted = []
        for name, domain in (
            ("__Secure-1PSID", ".google.com"),
            ("__Secure-1PSIDTS", ".google.com"),
            ("__Secure-1PSID", "google.com"),
            ("__Secure-1PSIDTS", "google.com"),
        ):
            try:
                r = c.call("Network.deleteCookies",
                           {"name": name, "domain": domain, "path": "/"}, session_id=sid)
                deleted.append((name, domain, r))
            except Exception as e:
                print(f"  delete {name}@{domain}: {type(e).__name__}: {e}")
        for d in deleted:
            print(f"  deleteCookies {d[0]}@{d[1]} -> success={d[2].get('success')}")

        # Xác minh cookie thật sự biến mất, nếu không thì test vô nghĩa.
        mid = c.get_cookies()
        print(f"  after delete: 1PSID present={bool(mid.get('__Secure-1PSID'))} "
              f"1PSIDTS present={bool(mid.get('__Secure-1PSIDTS'))}")

    # -- step 3: reopen and hit Gemini ---------------------------------
    with cookie_sync.ChromeSession(udd, port=port) as s:
        c = s._cdp
        target_id = c.open_page("about:blank")
        sid = c.attach(target_id)
        c.call("Page.enable", {}, session_id=sid)
        c.call("Page.navigate", {"url": GEMINI}, session_id=sid)
        time.sleep(10)
        text = c.page_text(sid, 600)
        after = c.get_cookies()

    print("after   :", json.dumps(snap(after)))
    signed_out = "đăng nhập" in text.lower() and "thư viện" not in text.lower()
    print(f"page signed_out_hint={signed_out}")

    new_psid = after.get("__Secure-1PSID", "")
    recovered = bool(new_psid) and new_psid != old_psid
    print()
    if recovered:
        print("PASS: Chrome recovered a NEW session by itself -> fully automatic harvest")
        print(f"       old psid   = {old_psid}")
        print(f"       new psid   = {new_psid}")
        print(f"       new psidts = {(after.get('__Secure-1PSIDTS') or '')[:30]}")
        return 0

    if not new_psid:
        print("FAIL: no 1PSID came back -> the profile cannot renew itself; "
              "a sign-in is required")
    else:
        print("INCONCLUSIVE: 1PSID unchanged -> deletion did not take effect")
    return 1


if __name__ == "__main__":
    sys.exit(main())
