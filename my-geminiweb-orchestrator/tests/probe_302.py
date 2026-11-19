"""Isolate WHY the C# client gets 302 while gemini_webapi (Python) works.

Same account, same cookies, three request shapes:
  A) only the 2 auth cookies, minimal headers (what gemini_webapi sends)
  B) only the 2 auth cookies, but with the C# client's headers (Origin/Referer/UA)
  C) the FULL cookie jar from the live Chrome profile
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests

from orchestrator import cookie_sync

UA_CPP = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
)


def live_cookies(account: str) -> dict[str, str]:
    udd = cookie_sync.account_dir(account)
    port = cookie_sync._find_free_port(cookie_sync._account_port_base(account))
    with cookie_sync.ChromeSession(udd, port=port) as s:
        return s.cookies()


def probe(label, cookies, headers):
    r = requests.get("https://gemini.google.com/app", cookies=cookies,
                     headers=headers, timeout=30, allow_redirects=True)
    has_token = "SNlM0e" in r.text
    print(f"{label}: status={r.status_code} final_url={r.url[:70]} "
          f"SNlM0e={has_token} len={len(r.text)}")
    return r.status_code, has_token


def main():
    account = sys.argv[1] if len(sys.argv) > 1 else "kimperiod0126"
    live = live_cookies(account)
    print(f"live cookies from Chrome profile: {len(live)}")
    for k in ("__Secure-1PSID", "__Secure-1PSIDTS", "__Secure-3PSID", "NID", "SID"):
        v = live.get(k)
        print(f"  {k}: {(v[:22] + '...') if v else '(absent)'}")

    auth = {k: v for k, v in live.items()
            if k in ("__Secure-1PSID", "__Secure-1PSIDTS")}

    # A) minimal headers + 2 auth cookies (what gemini_webapi does)
    probe("A minimal+2auth      ", auth, {"User-Agent": UA_CPP})

    # B) C# headers + 2 auth cookies
    probe("B csharp-hdr+2auth   ", auth, {
        "User-Agent": UA_CPP,
        "Origin": "https://gemini.google.com",
        "Referer": "https://gemini.google.com/",
    })

    # C) C# headers + full jar
    probe("C csharp-hdr+fulljar ", live, {
        "User-Agent": UA_CPP,
        "Origin": "https://gemini.google.com",
        "Referer": "https://gemini.google.com/",
    })

    # D) minimal headers + full jar
    probe("D minimal+fulljar    ", live, {"User-Agent": UA_CPP})

    # E) exactly the pool file (2 cookies only, as mcp_sync writes it)
    pool = json.loads(
        (Path(cookie_sync.POOLS_DIR) / f"{account}.json").read_text(encoding="utf-8"))
    pool_cookies = {c["name"]: c["value"] for c in pool.get("cookies", [])}
    print(f"\npool file cookies: {list(pool_cookies)}")
    probe("E poolfile+csphpdr   ", pool_cookies, {
        "User-Agent": UA_CPP,
        "Origin": "https://gemini.google.com",
        "Referer": "https://gemini.google.com/",
    })


if __name__ == "__main__":
    main()
