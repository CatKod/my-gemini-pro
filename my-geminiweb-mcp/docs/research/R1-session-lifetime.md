# Google Account Web Session Lifetime & Cookie Bridge Reliability

## Findings

1. **Google Session Expiry Model & `__Secure-1PSIDTS` Role:** Google's web session authentication relies on a two-tier token model. While the primary first-party session identifier `__Secure-1PSID` carries a nominal browser expiration of 1 to 2 years, Google introduced `__Secure-1PSIDTS` (Session Timestamp Token) in mid-2023 as a rolling freshness validator. In an active browser, `__Secure-1PSIDTS` has an effective server-side idle lifespan of roughly 20 to 30 minutes (and up to ~24 hours under active use). Requests sent with an expired or missing `__Secure-1PSIDTS` are rejected by Google's frontend (omitting `SNlM0e` or redirecting to login), even if `__Secure-1PSID` is untouched.  
   *Source:* https://pkg.go.dev/github.com/azrinaldi/gemini-stealth-bridge/internal/cookies and https://github.com/dsdanielpark/Bard-API/issues/191

2. **Roles of Sibling Cookies (`SID`, `SSID`, `HSID`, `APISID`, `SIDCC`):** The legacy `SID`, `SSID`, and `HSID` cookies represent core `.google.com` root session identifiers: `HSID` binds the session via HMAC to the user ID and IP subnet, while `SSID` enforces SSL channel binding. `APISID` and `SAPISID` are API authentication tokens, where `SAPISID` is hashed alongside request timestamp and origin (`SAPISIDHASH`) to authorize internal RPC calls. `SIDCC` and `__Secure-1PSIDCC` are session challenge/context tokens refreshed every 10–15 minutes during navigation to validate client browser context and protect against cross-site request forgery and hijacking. The `__Secure-3PSID` family serves partitioned, third-party embedded contexts. None of these cookies survive if the master session is revoked server-side; however, in a full browser profile, the combination of `SID`/`SSID`/`HSID` along with local GAIA tokens and Device Bound Session Credentials (DBSC) allows Chromium to transparently re-mint fresh `1PSIDTS` tokens on navigation.  
   *Source:* https://blog.google/technology/safety-security/device-bound-session-credentials/ and https://pkg.go.dev/github.com/azrinaldi/gemini-stealth-bridge/internal/cookies

3. **`accounts.google.com/RotateCookies` Documented & Observed Behaviour:** Google maintains an internal endpoint at `https://accounts.google.com/RotateCookies` specifically to rotate rolling session tokens without requiring full credential re-entry. In reverse-engineered implementations, session keep-alive operates via two paths:
   - **Sentinel Path:** A `POST` request to `https://accounts.google.com/RotateCookies` with JSON payload `[000,"-0000000000000000000"]` and browser headers, which causes Google to return `Set-Cookie` headers containing freshly minted `__Secure-1PSIDTS` and `__Secure-3PSIDTS` tokens.
   - **Iframe Path:** A `GET` request to `https://accounts.google.com/RotateCookiesPage?og_pid=658` followed by a `POST` to `/RotateCookies` with payload `[658,"<id>"]`, which refreshes `SIDCC`, `__Secure-1PSIDCC`, and `__Secure-3PSIDCC`.  
   Calling this endpoint extends the server-side rolling validity window for an *active* session. However, it cannot resurrect an already-revoked, expired, or invalid session (`401 upstream_auth_error`).  
   *Source:* https://pkg.go.dev/github.com/azrinaldi/gemini-stealth-bridge/internal/cookies and https://github.com/azrinaldi/gemini-stealth-bridge/blob/main/AGENTS.md

4. **RotateCookies Cadence and HTTP 429 Meaning:** An HTTP `429 Too Many Requests` response from `accounts.google.com/RotateCookies` indicates that Google's anti-abuse and GAIA rate-limiting gates have detected automated polling frequency or concurrent token refresh requests for that account or originating IP. Firing rotation calls faster than every 5 to 10 minutes risks 429 throttling and bot checkpoints. Conversely, waiting longer than 30 to 45 minutes allows `__Secure-1PSIDTS` to decay. A safe rotation cadence is every 15 to 25 minutes with randomized jitter ($\pm$3–5 minutes), matching Google's native web client background refresh interval.  
   *Source:* https://github.com/yt-dlp/yt-dlp/issues/8227 and https://github.com/azrinaldi/gemini-stealth-bridge/blob/main/AGENTS.md

5. **The `accounts.google.com/CookieMismatch` Root Cause:** Google's identity servers enforce cryptographic session epoch and cross-token consistency checks across the cookie jar. Each authentication generation links `__Secure-1PSID`, `__Secure-1PSIDTS`, `SIDCC`, `HSID`, `GAPS`, and host cookies to a matching session epoch. When an external client submits a "full jar" containing cookies harvested across different times or contexts, the request pairs a current `1PSID`/`1PSIDTS` with stale sibling cookies (such as older `SIDCC`, `NID`, or host-scoped tokens from a prior generation). The server detects this internal contradiction and issues an HTTP 302 redirect to `https://accounts.google.com/CookieMismatch`.  
   *Source:* https://issues.chromium.org/issues/40718856 and https://github.com/tomaarsen/NotebookLM-Py

6. **Impact of CookieMismatch on Server-Side Session State:** Submitting a mismatched full cookie jar and receiving a 302 redirect to `accounts.google.com/CookieMismatch` does **NOT** invalidate the session on Google's backend. The master session remains valid. However, client-side software frequently creates a fatal false positive: when an HTTP client follows the redirect (`AllowAutoRedirect = true`), it receives the `CookieMismatch` error HTML page (which lacks `SNlM0e`) and absorbs Google's error-response `Set-Cookie` headers, poisoning its local jar. Software that interprets this as a fatal auth failure places the account into an in-memory cooldown (e.g. 60 minutes), locking the account out locally while the session remains fully alive on Google's servers.  
   *Source:* https://issues.chromium.org/issues/40718856 and verified empirically in `FACTS.md` (Probe E returned HTTP 200 immediately after Probes C and D hit CookieMismatch).

7. **Browser Background Invalidation via Competing Tabs:** If a user keeps an account signed in within an active personal browser tab while an external tool or headless client attempts to use or rotate tokens for the same account, the browser's own background `RotateCookies` cycles continuously overwrite `__Secure-1PSIDTS`. The static snapshot held by the external tool becomes immediately desynchronized. Competing rotation calls between the browser and headless tool lead to mutual session invalidation.  
   *Source:* https://github.com/yt-dlp/yt-dlp/issues/8227 and https://github.com/azrinaldi/gemini-stealth-bridge/blob/main/AGENTS.md

8. **Device Bound Session Credentials (DBSC) & App-Bound Encryption:** Starting in Chrome 127, Google deployed Device Bound Session Credentials (DBSC) on Windows and macOS. DBSC binds browser sessions to hardware-backed TPM private keys, while cookie files on disk are protected with App-Bound Encryption (`v20` prefix). Out-of-process SQLite extraction fails to decrypt `v20` cookies, and copying profile directories between machines or folders breaks the TPM key binding, resulting in immediate server-side session termination. Dedicated, isolated Chromium instances on the same machine running with `--remote-debugging-port` bypass DPAPI `v20` restrictions via CDP `Storage.getCookies` while preserving the native TPM session binding.  
   *Source:* https://blog.google/technology/safety-security/device-bound-session-credentials/

---

## Recommended Request Shape

To eliminate `CookieMismatch` redirects and avoid session desynchronization, a headless HTTP client interacting with `gemini.google.com` must **never send the full cookie jar**. It should send strictly the 2 primary authentication cookies.

### 1. Cookie Set
Send **only**:
```http
Cookie: __Secure-1PSID=<psid_value>; __Secure-1PSIDTS=<psidts_value>
```
Strip all other cookies (`SID`, `SSID`, `HSID`, `APISID`, `SAPISID`, `__Secure-1PSIDCC`, `SIDCC`, `__Secure-3PSID*`, `NID`, `__Host-*`, `GAPS`).

### 2. Request Headers (for `https://gemini.google.com/app`)
```http
GET /app HTTP/1.1
Host: gemini.google.com
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36
Accept: text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8
Accept-Language: vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7
Origin: https://gemini.google.com
Referer: https://gemini.google.com/
Sec-Fetch-Dest: document
Sec-Fetch-Mode: navigate
Sec-Fetch-Site: same-origin
Sec-Fetch-User: ?1
Upgrade-Insecure-Requests: 1
Cookie: __Secure-1PSID=<psid_value>; __Secure-1PSIDTS=<psidts_value>
```

### 3. Client HTTP Handler Rules
- **Disable Cookie Absorption on Redirects:** If `AllowAutoRedirect` is enabled, check the response URI. If the response terminates at or redirects through `accounts.google.com/CookieMismatch` or `accounts.google.com/ServiceLogin`, **do not call `_jar.Absorb(response)`**.
- **Inspect Status Code Before Reading Body:** If status code is 302, inspect `Location`. A redirect to `accounts.google.com/CookieMismatch` indicates dirty sibling cookies; redirect to `ServiceLogin` indicates expired `1PSIDTS`.

### 4. Rotation Cadence & Strategy
- **Interval:** 15 to 20 minutes (nominal 18 minutes).
- **Jitter:** $\pm$3 minutes (uniformly distributed random float between -180s and +180s).
- **Renewal Mechanism:** Do NOT execute full-jar `InitializeAsync(fullJar: true)`. Instead, renew via the dedicated per-account Chrome profile (`OrchestratorChrome\<account>`) by navigating to `https://gemini.google.com/app` over CDP, allowing Chrome to handle the internal DBSC/token handshake, then read live cookies via `Storage.getCookies`. Alternatively, issue the Sentinel Path POST request `[000,"-0000000000000000000"]` to `/RotateCookies` using only the 2 auth cookies.

---

## Failure-Mode Ranking

Ranked by likelihood for a pool of 4 accounts operating on a single Windows machine:

| Rank | Failure Cause | Likelihood | Detection Method | Fix / Mitigation |
|:---:|:---|:---:|:---|:---|
| **1** | **`__Secure-1PSIDTS` Timestamp Decay** | **Very High** (100% within 20–60 min of idle) | HTTP 200 returned from `gemini.google.com/app` but `SNlM0e` token is empty; or 302 redirect to `accounts.google.com/ServiceLogin`. | Dedicated background Chrome profile refresh loop every 15–20 min, or Sentinel `/RotateCookies` call; re-harvest via CDP `Storage.getCookies`. |
| **2** | **Full-Jar `CookieMismatch` & Cooldown Poisoning** | **High** (Guaranteed if client sends full jar or keepalive uses `fullJar: true`) | Final URL lands on `https://accounts.google.com/CookieMismatch` (len ~37KB); MCP server logs 302 and enters 60-min `AuthFailureCooldown`. | Strip cookie jar to strictly `__Secure-1PSID` and `__Secure-1PSIDTS`. Set `fullJar: false` everywhere. Never absorb Set-Cookie from `CookieMismatch`. |
| **3** | **Process Split-Brain (Stale In-Memory Cache)** | **High** (Occurs whenever disk pool is updated without process restart) | Pool file (`accounts.json`) on disk has new timestamps, but MCP server fails requests; MCP memory still holds old cookie values. | Implement `FileSystemWatcher` or `ReloadIfChanged()` in `AccountPool.cs` before serving requests, or reload immediately upon auth failure before setting cooldown. |
| **4** | **Concurrent Browser Tab Collision** | **Medium** (Occurs if user opens account in personal browser simultaneously) | Sudden `401 upstream_auth_error` or invalid session after manual browsing activity on the same account. | Keep accounts strictly in isolated per-account user data directories (`OrchestratorChrome\<account>`); do not log in via the user's primary daily browser profile. |
| **5** | **Abrupt Chrome Process Kill (Unflushed SQLite DB)** | **Medium** (Occurs if scripts terminate Chrome via `taskkill /F`) | Chrome profile loses newly minted `1PSIDTS` on next boot; session rolls back to previous state. | Always terminate headless/debug Chrome instances cleanly via CDP `Browser.close` rather than killing the process. |
| **6** | **DBSC / Profile Path Relocation Invalidation** | **Low-Medium** (Occurs if profile folder is copied or moved) | Chrome profile opens in signed-out state despite intact files; DBSC cryptographic key mismatch. | Keep static, persistent profile paths on disk. Never copy or clone `User Data` directories across paths or machines. |
| **7** | **IP Subnet / Anomaly Bot Challenge** | **Low** (Stable on static residential/office IP; higher on VPN/datacenter) | 302 redirect to `accounts.google.com/v3/signin/challenge` or CAPTCHA prompt. | Use consistent local residential IP; do not route individual accounts through fluctuating VPNs; trigger CDP auto-login with human fallback if challenge detected. |

---

## Open Questions

The following questions cannot be resolved purely through documentation or public repository analysis and require a direct local experiment on the machine:

1. **Can a dedicated Chrome profile re-mint a dead `__Secure-1PSID` without user interaction?**
   - *Observation:* FACTS F.4 verified that opening `gemini.google.com/app` inside `OrchestratorChrome\<account>` automatically re-minted a fresh `__Secure-1PSIDTS` when `__Secure-1PSID` was still valid.
   - *Experiment needed:* Intentionally delete `__Secure-1PSID` and `__Secure-1PSIDTS` from the profile's SQLite database (leaving `SID`, `SSID`, `HSID`, GAIA tokens, and DBSC keys intact). Launch Chrome in that profile and navigate to `gemini.google.com/app`. Does Google's DBSC/GAIA layer mint a completely new `__Secure-1PSID` automatically, or does it trigger an interactive password/passkey prompt?

2. **What is the exact HTTP response of `/RotateCookies` when invoked with ONLY the 2 auth cookies vs the full jar?**
   - *Experiment needed:* In a standalone script, issue `POST https://accounts.google.com/RotateCookies` with payload `[000,"-0000000000000000000"]` passing (a) only `__Secure-1PSID` and `__Secure-1PSIDTS`, versus (b) the full 30-cookie jar. Measure whether Google returns `Set-Cookie` with updated `1PSIDTS` in case (a) without redirecting to `CookieMismatch`.

3. **What is the minimum viable interval for the Sentinel `/RotateCookies` call before triggering HTTP 429 on a single IP?**
   - *Experiment needed:* Run a controlled cadence test on one test account starting at 30 minutes, decreasing to 20, 10, 5, and 2 minutes, logging the occurrence of HTTP 429 or CAPTCHA flags. Determine the threshold where Google's abuse filter activates.
