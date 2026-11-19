# R5: Google AI Pro Multi-Account Session Architecture & Reliability Analysis

## Findings

1. **Google Session Cookie Hierarchy & Expiration Mechanics**
   * Google authentication relies on a multi-tier cookie hierarchy:
     * **Master Identity Cookies (`SID`, `SSID`, `HSID`, `APISID`, `SAPISID`):** Long-lived persistent credentials (nominal max-age up to 2 years / 730 days). Cryptographically signed, containing the GAIA user identifier and master authentication timestamp. Protected by `HttpOnly` and `Secure` attributes.
     * **First-Party Scoped Identity (`__Secure-1PSID`, `__Secure-3PSID`):** First-party (`1P`) and third-party partitioned (`3P`) session identifiers bound to `.google.com`. Lifetime is tied to the master session (1–2 years).
     * **Session Timestamp & Replay Token (`__Secure-1PSIDTS`, `__Secure-3PSIDTS`):** Ephemeral security tokens introduced to mitigate session replay and cookie exfiltration. While the HTTP header `Set-Cookie` assigns a nominal expiration of 1 year, Google’s backend enforces dynamic server-side validity (typically invalidated after 12 to 48 hours of inactivity or upon risk triggers).
     * **Client Challenge Token (`__Secure-1PSIDCC`):** Continuously rotating integrity token updated on active page requests.
   * *Sources:*
     * Google Account Help: "Stay signed in or out of your Google Account" — https://support.google.com/accounts/answer/54490
     * Google Workspace Admin Help: "Set session length for Google services" — https://support.google.com/a/answer/7576177

2. **W3C Device Bound Session Credentials (DBSC) Protocol**
   * DBSC is an open standard incubated by Google via WICG / W3C WebAppSec to eliminate cookie theft by infostealers.
   * DBSC binds user authentication sessions to a hardware-backed cryptographic key pair generated in local device hardware (TPM 2.0 on Windows via Cryptographic Next Generation [CNG], Secure Enclave on macOS). The private key is strictly non-exportable.
   * **Protocol Refresh Loop:**
     1. When a short-lived token (`__Secure-1PSIDTS`) expires, the browser requests a refresh endpoint.
     2. Server returns `HTTP 403 Forbidden` with header `Secure-Session-Challenge: "<challenge-nonce>"`.
     3. Browser signs the challenge using the TPM private key and issues `Secure-Session-Response: <JWT>`.
     4. Server validates signature against the public key registered during login and issues fresh session cookies via `Set-Cookie`.
   * **Impact on Automation:** Only the authentic browser instance running with the original profile directory and access to the machine's TPM can sign DBSC challenges. Standalone HTTP clients (e.g., C# `HttpClient` or Python `requests`) lack access to the TPM private key and cannot answer `Secure-Session-Challenge`. Copying profile directories to another machine or folder breaks TPM key linkage, causing Chrome to purge the session cookies ("Evil Clone" defense).
   * *Sources:*
     * W3C DBSC Specification (Editor's Draft): https://wicg.github.io/dbsc/
     * WICG DBSC GitHub Explainer: https://github.com/WICG/dbsc
     * Chromium Blog: "Fighting cookie theft using device bound sessions" — https://blog.chromium.org/2024/04/fighting-cookie-theft-using-device-bound-sessions.html

3. **Chrome App-Bound Encryption on Windows (Chrome 127+)**
   * Starting in Chrome 127, Chrome on Windows encrypts sensitive data (cookies, saved credentials) using an elevated Windows system service (`Google Chrome Elevation Service`).
   * Unlike traditional Windows DPAPI (`CryptUnprotectData`), which allows any process running under the same user account to decrypt data, App-Bound Encryption embeds the calling application's cryptographic binary identity into the ciphertext (prefixed with `v20`).
   * External out-of-process tools cannot read or decrypt the SQLite `Cookies` database directly. However, Chrome DevTools Protocol (CDP) commands executed against a running Chrome process (`Storage.getCookies`) execute inside Chrome's security boundary and successfully receive decrypted cookies.
   * *Source:*
     * Google Online Security Blog: "Improving the security of Chrome cookies on Windows" — https://security.googleblog.com/2024/07/improving-security-of-chrome-cookies-on-windows.html

4. **Chrome 136+ Remote Debugging Restrictions**
   * Starting in Chrome 136, Google hardened Chrome against malware abusing remote debugging to bypass App-Bound Encryption.
   * The command-line flags `--remote-debugging-port` and `--remote-debugging-pipe` are **ignored** if launched against the default Chrome user data directory (`%LOCALAPPDATA%\Google\Chrome\User Data`).
   * Remote debugging is strictly permitted only when targeting a distinct, custom `--user-data-dir`.
   * *Source:*
     * Chrome for Developers Blog: Security updates for remote debugging switches — https://developer.chrome.com/blog/

5. **Google Anti-Automation Engine (Botguard) & "This browser or app may not be secure"**
   * Google blocks logins and revokes sessions from environments detected as automated, embedded, or non-standard.
   * **Detection Vectors:**
     * `navigator.webdriver = true` (triggered by `--enable-automation`, standard Selenium ChromeDriver, Puppeteer/Playwright defaults).
     * CDP instrumentation artifacts and V8 debugging hooks (e.g. `Runtime.enable`, console evaluation hooks, execution timing anomalies).
     * Headless signatures (`--headless`, missing GPU/audio hardware interfaces, screen dimension inconsistencies, missing plugins).
     * Embedded wrappers (CEF, Electron, WebViews).
   * Standalone Chrome launched with pure `--remote-debugging-port` and a custom `--user-data-dir` (without `--enable-automation`) leaves `navigator.webdriver = false`, preserving standard browser fingerprints.
   * *Source:*
     * Google Account Help: "Fix 'This browser or app may not be secure' error" — https://support.google.com/accounts/answer/7675428

6. **Browser Multi-Account Cookie Jar Partitioning Limits**
   * Within a single Chrome browser profile, all Google properties share a single cookie jar keyed by `(Domain, Path, Name)`.
   * Google's web-based multi-login (`/u/0/`, `/u/1/`) uses internal account routing (`MultiLogin` endpoint and Gaia ID indexing), but the first-party cookie `__Secure-1PSID` on `.google.com` cannot hold 4 different account values simultaneously in one profile's cookie jar.
   * Consequently, keeping 4+ independent Google accounts authenticated for raw API access strictly requires **4 independent Chrome profile directories** (or 4 isolated browser contexts).
   * *Source:*
     * Chrome Extensions API: `chrome.cookies` — https://developer.chrome.com/docs/extensions/reference/api/cookies

7. **Empirical Behavior Observed in Project Telemetry (FACTS.md F.3 / F.4)**
   * **Cookie Jar Size Sensitivity:** Sending a complete 30+ cookie jar from a browser profile via raw HTTP produces an instant HTTP 302 redirect to `accounts.google.com/CookieMismatch`. Sending strictly the two primary authentication cookies (`__Secure-1PSID` and `__Secure-1PSIDTS`) succeeds with HTTP 200 and valid `SNlM0e` extraction.
   * **Silent Session Re-Minting:** Opening `https://gemini.google.com/app` inside a dedicated Chrome profile (`%LOCALAPPDATA%\OrchestratorChrome\<account>`) automatically caused Google's servers to re-mint a fresh `__Secure-1PSIDTS` token without prompting for password, CAPTCHA, or 2FA.
   * **Transient 302 Self-Healing:** The C# MCP keep-alive loop previously triggered `CookieMismatch` by attempting `InitializeAsync(fullJar: true)`. When reverted to the minimal 2-cookie pair, the session self-healed within minutes once server-side rate/mismatch penalties cleared.

---

## Architecture comparison

| Architecture | Session Renewal Without Human | Failure Mode | RAM / CPU Cost | Risk Profile | Complexity |
|---|---|---|---|---|---|
| **A. Dedicated Profile per Account + On-Demand / Periodic Headed CDP Pulse (Current)** | **YES** (empirically verified). Opening Gemini headed allows Chrome + DBSC to mint fresh `1PSIDTS` from persistent `SID`/`SSID`. Stored DPAPI password handles master re-login if challenged. | Process lock / orphaned Chrome instance if graceful CDP close fails. Botguard challenge if opened with abnormal frequency. | **Near Zero idle**. ~300 MB RAM per instance for 5–10s only during harvest. Zero CPU at rest. | **Low**. Headed browser, standard Chrome binary, no `navigator.webdriver`, hardware DBSC valid, isolated profiles. | Low–Medium. Requires process spawning, CDP WebSocket connection, graceful teardown. |
| **B. Dedicated Profiles Kept Running Permanently (Always-On 4x Chrome) + CDP** | **YES**. Active Gemini tabs keep background WebChannels open; browser continuously handles DBSC / cookie rotation. | Chrome Memory Saver / tab discarding (`chrome://discards`) freezes background tabs; Windows reboot kills processes; 4 unauthenticated CDP ports exposed on localhost. | **Extremely High**. 4 permanent Chrome instances with Gemini tabs consume **2.0–3.5 GB RAM** continuously + background CPU cycles. | **Medium**. High local attack surface (4 open CDP ports on 127.0.0.1); risk of Google flagging continuous background polling across 4 accounts. | Low. Launch at startup and leave running. |
| **C. Browser Extension Bridge (`chrome.cookies` -> Loopback POST)** | **NO / PARTIAL**. Requires user to manually open and maintain 4 separate Chrome user profiles every day. Single profile cannot isolate 4 `__Secure-1PSID` cookies. | User closes browser, closes secondary profiles, or Chrome MV3 background worker terminates. Cookie harvest breaks. | High (User's daily browser RAM overhead, multiplied by 4 profiles). | **Lowest Google risk** (100% human browser traffic), but **highest operational fragility**. | Medium. Requires building MV3 extension, managing native messaging or loopback server, manual multi-profile setup. |
| **D. Dedicated Always-On Headless / Minimized Instance via Task Scheduler** | **NO** if headless; **YES** if headed/minimized. Headless fails Google Botguard immediately. | Headless triggers "This browser or app may not be secure" on first security check. Task scheduler headless sessions lack desktop GPU context. | Moderate–High. ~1.5–2.5 GB RAM if running 4 headed instances continuously. | **Critical if headless** (immediate account ban / challenge). Medium if headed. | Medium. Windows Task Scheduler / service configuration. |
| **E. Playwright / Puppeteer Persistent Context (`launchPersistentContext`)** | **YES**, but fragile. Automation flags trip Botguard unless heavily patched with stealth evasions. | Botguard detects automation flags (`navigator.webdriver`, CDP evaluation artifacts), triggering 2FA or account lock. | Near Zero idle; ~400 MB RAM during execution. | **High**. Automation frameworks inject detectable runtime signatures and modify browser launch flags. | Low. Clean high-level API. |
| **F. Selenium WebDriver with Dedicated Profile** | **NO / FRAGILE**. Google explicitly identifies and blocks `chromedriver.exe` automation hooks (`cdc_...`). | Blocked with "This browser or app may not be secure" at login or during risk assessment. Driver version desync. | Near Zero idle; high RAM during run. | **Very High**. Explicitly targeted by Google Botguard. | High. Requires managing ChromeDriver binaries and WebDriver wrappers. |

### Deep-Dive on Load-Bearing Architecture Trade-Offs

#### Why Architecture C (Extension Bridge) Cannot Solve the 4-Account Problem Alone
In Chrome, the `chrome.cookies` API is scoped to the browser profile running the extension. A single Chrome profile holds exactly one cookie named `__Secure-1PSID` for domain `.google.com`. While Google allows web-based account switching via `/u/0`, `/u/1`, these secondary sessions do not provide independent `__Secure-1PSID` cookies to external HTTP tools. To support 4 accounts via an extension, the user must:
1. Create 4 separate user profiles in Chrome.
2. Install the unpacked bridge extension in all 4 profiles.
3. Keep 4 browser windows actively open throughout the day.
If the user closes any window or works only in their primary profile, the remaining accounts starve and expire. This contradicts the hard requirement of "WITHOUT ever requiring the user to log in by hand again".

#### Why Architectures E & F (Playwright / Selenium) Are Too Risky for Google AI Pro Accounts
Both Playwright and Selenium are designed for automated testing. By default, they launch Chromium with `--enable-automation`, which sets `navigator.webdriver = true` and enables specific Chromium feature flags that Botguard trivially detects. While third-party libraries (e.g. `puppeteer-extra-plugin-stealth`) attempt to monkey-patch these properties, Google's Botguard evaluates low-level V8 execution timings, native object properties, and CDP runtime domains. Triggering a Botguard flag on a paid Google AI Pro account risks permanent account suspension or forced 2FA resets.

#### Why Architecture B (Always-On 4x Chrome) Is Flawed on Windows
Running 4 persistent Chrome processes with active Gemini tabs consumes 2 to 3.5 GB of system RAM. On Windows 10/11, Chromium's built-in **Memory Saver** actively discards background tabs that have not been interacted with (`chrome://discards`). Once discarded, the background WebSocket and session keep-alive loop terminate. When an external tool suddenly queries the CDP port, the tab must reload, introducing latency or failing if the browser was suspended. Furthermore, maintaining 4 open CDP ports on `127.0.0.1` exposes a persistent localhost attack vector where any unprivileged local process can connect to CDP and exfiltrate browser sessions.

---

## The Key Question: Does the Session Renew Itself Without a Human?

### 1. What Happens When `__Secure-1PSIDTS` Expires?
* **Mechanics:** `__Secure-1PSIDTS` is a timestamped assertion. When it expires or becomes stale (after ~12–24 hours), raw HTTP requests to Gemini endpoints fail with HTTP 302 redirects to `accounts.google.com/ServiceLogin` or `accounts.google.com/CookieMismatch`.
* **Renewal Capability:** **YES, silent renewal is 100% possible without a human and without entering a password.**
  * Google’s authentication architecture treats `SID`, `SSID`, and `HSID` as the master credentials. As long as these master cookies remain in Chrome's encrypted profile, navigating Chrome to `https://gemini.google.com/app` triggers an internal session validation.
  * Chrome presents the master cookies and satisfies the W3C DBSC cryptographic challenge via its local TPM-bound private key.
  * In response, Google's server issues a `Set-Cookie` header containing a fresh `__Secure-1PSIDTS` and `__Secure-1PSIDCC`.
  * *Empirical Proof:* This exact renewal was verified in the project's real-device run on 2026-11-19 (FACTS.md section F.4), where `1PSIDTS` was re-minted (`...zarFF8J` -> `...zatMXoE`) merely by opening the profile in Chrome.

### 2. Can the C# HTTP Client (`MyGeminiWebMcp`) Renew `1PSIDTS` Directly?
* **NO.** The C# `HttpClient` operates outside Chrome and does not have access to the hardware TPM private key required by DBSC, nor does it run Google's client-side session rotation scripts.
* When the C# client attempts to send a full cookie jar to `accounts.google.com/RotateCookies` or `gemini.google.com`, it triggers `CookieMismatch` because the TLS connection and HTTP client headers do not match the browser's hardware-bound cryptographic state.
* **Conclusion:** The browser profile itself **must** perform the periodic renewal request. The C# MCP tool must then read the newly minted `__Secure-1PSID` and `__Secure-1PSIDTS` from the browser profile.

### 3. What Happens If the Master Session (`SID`/`SSID`) Invalidation Occurs?
* If the master session expires (typically after 6–12 months or security revocation), Google drops the session to `accounts.google.com/ServiceLogin`.
* For the **4 accounts with DPAPI-stored passwords**, the automated form-filler (`auto_login.py`) can enter credentials and complete standard login without human intervention.
* For the **1 account without a password** (`mmeo`, OAuth/manual), a human must log in.
* If Google presents a CAPTCHA or 2FA prompt, automation halts immediately (`needs_human`) per project security constraints.

---

## Recommendation

### The Optimal Architecture: Headed On-Demand / Scheduled "CDP Pulse" per Account

The safest, most reliable architecture that satisfies all constraints and minimizes human intervention is an **Optimized Headed CDP Pulse Architecture** operating on independent, dedicated Chrome profiles:

```
[ Scheduled Task / On-Demand Pulse ]
                │
                ▼
┌────────────────────────────────────────────────────────┐
│ For each account: %LOCALAPPDATA%\OrchestratorChrome\acct│
│ 1. Launch standard Chrome (Headed, custom profile dir) │
│    chrome.exe --remote-debugging-port=945x             │
│               --user-data-dir=...                      │
│               --no-first-run --no-default-browser-check│
│               https://gemini.google.com/app            │
│ 2. Connect via CDP WebSocket                           │
│ 3. Wait 5-8s for page load & Google DBSC handshake     │
│ 4. Read cookies: Storage.getCookies                    │
│    -> Filter strictly: __Secure-1PSID, __Secure-1PSIDTS│
│ 5. If redirected to ServiceLogin:                      │
│    -> If password in DPAPI: auto_login fill & submit   │
│    -> If challenged (CAPTCHA/2FA): alert needs_human   │
│ 6. Send CDP Browser.close (graceful SQLite flush)      │
│ 7. Update accounts.json pool file                      │
└────────────────────────────────────────────────────────┘
```

### Why This Architecture Wins
1. **Zero Idle Resource Consumption:** Unlike Always-On Chrome (which consumes 2–3.5 GB RAM 24/7), the Pulse runs Chrome for only ~8 seconds once or twice a day (or on-demand when `1PSIDTS` expires). Idle RAM and CPU are exactly zero.
2. **Full Compatibility with DBSC & App-Bound Encryption:**
   * Each account maintains its own static `--user-data-dir`. The DBSC private key remains bound to the local Windows TPM.
   * Chrome is never copied ("Evil Clone" avoided).
   * Cookies are accessed via CDP inside Chrome's security boundary, completely bypassing App-Bound Encryption (`v20`) restrictions legitimately.
3. **Botguard Stealth:** Chrome is executed as a normal headed browser binary without `--enable-automation`. `navigator.webdriver` is `false`. DBSC TPM signatures, WebGL, GPU, and audio stacks are 100% genuine.
4. **Resilience Against Chrome 136+ Remote Debugging Blocks:** Because each profile lives in a dedicated custom directory (`%LOCALAPPDATA%\OrchestratorChrome\<account>`), Chrome 136's default-directory block is never encountered.
5. **Clean Session Isolation:** Only the two validated authentication cookies (`__Secure-1PSID`, `__Secure-1PSIDTS`) are extracted into the MCP pool, eliminating the `CookieMismatch` failure caused by full-jar cross-talk.

### Operational Lifecycle Cadence
* **Pulse Frequency:** Run every **12 hours** via a Windows Scheduled Task (or a background daemon timer). Because `__Secure-1PSIDTS` remains valid for 12–48 hours, a 12-hour pulse guarantees that the C# tool always finds a valid, unexpired token.
* **Lazy Trigger on Failure:** If `MyGeminiWebMcp` encounters an auth failure or missing `SNlM0e` token at runtime, it triggers an immediate on-demand pulse for that specific account, re-harvests fresh cookies, and retries the request.

---

## Residual risk list

Despite optimal engineering, certain failure modes are enforced by Google's server-side security infrastructure and **cannot be engineered away** without violating the project's hard constraints (no CAPTCHA/2FA bypass, no credential leaks).

| # | Residual Risk | Description & Trigger Cause | Probability | Detection Signal | Required Remediation |
|---|---|---|---|---|---|
| **R1** | **MFA / 2FA Challenge ("Verify it's you")** | Triggered by Google's risk engine due to IP subnet changes, ISP routing shifts, periodic security audits (every 30–90 days), or unusual query volume. | **Low–Medium** (Occurs intermittently or on network changes) | Current URL redirects to `accounts.google.com/signin/v2/challenge` or presence of challenge DOM elements (`id="idvanyphonePin"`, authenticator prompt). | **Human Required.** Tool halts, keeps Chrome window open, and alerts user via desktop/Telegram notification: `needs_human`. User completes 2FA prompt once in the open browser. |
| **R2** | **Botguard CAPTCHA Gate** | Google detects high query velocity, repetitive programmatic prompt patterns, or suspicious network latency, presenting a reCAPTCHA enterprise challenge. | **Low** (if query rates remain within reasonable human bounds) | CDP detects `iframe[src*="recaptcha"]` or challenge form during login / page load. | **Human Required.** Must NOT be automated (Hard Constraint). User solves CAPTCHA manually in the open Chrome window. |
| **R3** | **DBSC Strict RPC Binding (Future Protocol Enforcement)** | Currently, DBSC protects the cookie issuance/refresh endpoint, but Gemini Web accepts bearer cookies on raw HTTP RPCs. If Google mandates signed DBSC proofs (`Sec-Session-Response`) on *every* individual prompt RPC, raw HTTP clients (`HttpClient`) will be permanently locked out. | **Medium** (Long-term: 6–18 months as DBSC standard matures) | Gemini RPC endpoints return `HTTP 403` with `Secure-Session-Challenge` headers on data endpoints. | **Architecture Shift Required.** Tool must cease using raw C# `HttpClient` and instead dispatch prompt generation directly through the headless/headed Chrome instance via CDP `Runtime.evaluate` / DOM injection. |
| **R4** | **Google Account Terms of Service Suspension** | Automated use of consumer Google accounts violates Google's Terms of Service ("Don't misuse our Services"). Google's anti-abuse systems may suspend or terminate accounts exhibiting non-human usage patterns. | **Low–Medium** (Directly correlated with daily prompt volume and concurrency) | Account status transitions to `DISABLED` or login page displays "Your account has been disabled". | **Human Required.** User must submit an account restoration appeal via Google Support. Mitigation: enforce random request jitter (15–60s) and strict daily request quotas per account. |
| **R5** | **Master Session Invalidation on Passwordless Accounts** | For accounts without a DPAPI-stored password (e.g. `mmeo`), any invalidation of the master `SID`/`SSID` session drops to the login page. | **100% when master session expires** (typically every 6–12 months) | Chrome navigates to `accounts.google.com/ServiceLogin` and account config has `has_password: false`. | **Human Required.** User must manually log into that specific profile once. *Mitigation:* Store DPAPI-encrypted passwords for all 5 accounts. |
| **R6** | **Chrome Profile DB Lock / Orphan Process** | If a previous Chrome process crashed, hung, or was forcibly terminated without a graceful CDP `Browser.close`, the SQLite `Cookies` file remains locked by a dangling `chrome.exe` process or marked corrupted. | **Low** | Chrome fails to launch on the assigned debug port, or CDP returns `Storage.getCookies` timeout / empty array. | **Automated.** Pre-launch cleanup script checks for orphaned Chrome processes attached to that specific `--user-data-dir` and terminates them before initiating the pulse. |
