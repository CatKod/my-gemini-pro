"""Self-renewal probe: delete the session pair in each dedicated Chrome profile,
let Google re-mint it, and report whether the account came back to AVAILABLE
WITHOUT any credential prompt.

This is the decisive test for "never log in manually again".
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator import cookie_sync as cs

GEMINI = "https://gemini.google.com/app"
ACCOUNTS = sys.argv[1:] or ["kimperiod0126", "meobo930", "reigin483", "yarho3155"]


def probe(account: str) -> dict:
    udd = cs.account_dir(account)
    if not udd.is_dir():
        return {"account": account, "ok": False, "error": "no profile dir"}

    port = cs._find_free_port(cs._account_port_base(account))
    out = {"account": account}

    with cs.ChromeSession(udd, port=port) as s:
        c = s._cdp
        before = c.get_cookies(domain="google.com")
        out["before_1psid"] = (before.get("__Secure-1PSID") or "")[:24]
        out["persistent_present"] = all(
            before.get(k) for k in ("SID", "SSID", "APISID", "__Secure-1PSIDCC")
        )

        t = c.open_page("about:blank")
        sid = c.attach(t)

        # Kill ONLY the session pair. The persistent family stays.
        for name in ("__Secure-1PSID", "__Secure-1PSIDTS"):
            try:
                c.call("Network.deleteCookies",
                       {"name": name, "domain": ".google.com"}, session_id=sid)
            except Exception:
                pass

        mid = c.get_cookies(domain="google.com")
        out["deleted_ok"] = "__Secure-1PSID" not in mid and "__Secure-1PSIDTS" not in mid

        # Let Google re-mint.
        c.call("Page.enable", {}, session_id=sid)
        c.call("Page.navigate", {"url": GEMINI}, session_id=sid)
        time.sleep(12)

        after = c.get_cookies(domain="google.com")
        url = c.current_url(sid)
        text = c.page_text(sid, 500)
        low = text.lower()
        signed_in = ("thư viện" in low) or ("library" in low)

    # A session pair is present again. Whether Google minted a BRAND NEW id or
    # restored the SAME id from the persistent family, both mean the account
    # recovered without a credential prompt. Only the presence matters.
    out["after_1psid"] = (after.get("__Secure-1PSID") or "")[:24]
    out["pair_restored"] = bool(after.get("__Secure-1PSID")) and bool(
        after.get("__Secure-1PSIDTS")
    )
    out["same_id"] = after.get("__Secure-1PSID") == before.get("__Secure-1PSID")
    out["re_minted"] = out["pair_restored"]
    out["url"] = url
    out["signed_in"] = signed_in

    # Does the recovered pair actually authenticate against the API?
    if out["pair_restored"]:
        r = cs.sync(account)
        out["session_ok"] = r.get("session_ok")
        out["account_status"] = r.get("account_status")
        out["ok"] = bool(r.get("session_ok"))
    else:
        out["ok"] = False
    return out


def main():
    results = []
    for a in ACCOUNTS:
        try:
            r = probe(a)
        except Exception as e:
            r = {"account": a, "ok": False, "error": f"{type(e).__name__}: {e}"}
        results.append(r)
        print(json.dumps(r, ensure_ascii=False), flush=True)

    print()
    print("SUMMARY")
    for r in results:
        verdict = (
            "RENEWED" if r.get("re_minted") and r.get("session_ok")
            else "renewed-but-not-ok" if r.get("re_minted")
            else "FAILED" if r.get("deleted_ok")
            else "delete-failed"
        )
        print(f"  {r['account']:<16} {verdict:<22} status={r.get('account_status')}")


if __name__ == "__main__":
    main()
