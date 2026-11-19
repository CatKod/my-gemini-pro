"""Does the RotateCookies POST invalidate the CURRENT 1PSIDTS epoch?

The keep-alive does, in this order:
  1. InitializeAsync(fullJar: true)  -> a 302 to accounts.google.com/CookieMismatch
                                          (already proven: full jar -> 302)
  2. RotateCookiesAsync(account.Name)  -> POST accounts.google.com/RotateCookies
                                          with the SAME cookie jar

Hypothesis: step 1 lands on CookieMismatch, and Google then treats the session
as tampered, so the NEXT request (the user call, or the keep-alive's own next
pass) gets a 302. The block is transient and expires by itself.

Test: reproduce the keep-alive's exact sequence, then probe immediately after.
"""
import sys
import time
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
ROTATE = "https://accounts.google.com/RotateCookies"


def probe(label, cookies, *, follow=True):
    r = requests.get(URL, cookies=cookies, headers=HDRS, timeout=30,
                     allow_redirects=follow)
    print(f"{label:<34} status={r.status_code} final={r.url[:50]} "
          f"token={'SNlM0e' in r.text}")
    return r


def rotate(label, cookies):
    r = requests.post(
        ROTATE, cookies=cookies,
        headers={"User-Agent": UA, "Origin": "https://accounts.google.com",
                 "Content-Type": "application/json"},
        data='[000,"-0000000000000000000"]', timeout=30, allow_redirects=True)
    print(f"{label:<34} status={r.status_code} final={r.url[:50]} "
          f"set_cookie={'1PSIDTS' in r.headers.get('Set-Cookie', '')}")
    return r


def main():
    account = "kimperiod0126"
    udd = cs.account_dir(account)
    port = cs._find_free_port(cs._account_port_base(account))
    with cs.ChromeSession(udd, port=port) as s:
        live = s.cookies()
    pair = {k: live[k] for k in ("__Secure-1PSID", "__Secure-1PSIDTS") if k in live}
    full = dict(live)

    print("--- baseline")
    probe("2-cookie", pair)

    print("\n--- step 1: the keep-alive's full-jar request")
    probe("full-jar (no-follow)", full, follow=False)

    print("\n--- step 2: RotateCookies POST with the full jar")
    rotate("RotateCookies(full jar)", full)

    print("\n--- step 3: immediate 2-cookie probe")
    probe("2-cookie right after", pair)

    print("\n--- step 4: RotateCookies POST with only the 2 auth cookies")
    rotate("RotateCookies(2 cookies)", pair)

    print("\n--- step 5: immediate 2-cookie probe")
    probe("2-cookie right after", pair)

    print("\n--- step 6: wait 10s, probe again")
    time.sleep(10)
    probe("2-cookie after 10s", pair)


if __name__ == "__main__":
    main()
