"""Inspect the real cookie attributes in a dedicated Chrome profile.

The C# CookieJar defaults every cookie without a Domain= attribute to ".google.com".
That is wrong for host-only cookies: __Host-GAPS, __Host-3PLSID and __Host-1PLSID
are host-only for accounts.google.com and must never be sent to gemini.google.com.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchestrator import cookie_sync as cs

account = sys.argv[1] if len(sys.argv) > 1 else "kimperiod0126"
udd = cs.account_dir(account)
port = cs._find_free_port(cs._account_port_base(account))
s = cs.ChromeSession(udd, port=port)
s.start()
c = s._cdp
res = c.call("Storage.getCookies")

print(f"{'name':<24} {'domain':<28} {'path':<10} hostOnly secure sameSite")
print("-" * 96)
for ck in res.get("cookies") or []:
    d = ck.get("domain", "")
    if "google" not in d:
        continue
    print(
        f"{ck.get('name',''):<24} {d:<28} {ck.get('path',''):<10} "
        f"{str(ck.get('hostOnly')):<7} {str(ck.get('secure')):<6} {ck.get('sameSite')}"
    )
