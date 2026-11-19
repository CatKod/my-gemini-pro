# FACTS — Gemini Web MCP (`MyGeminiWebMcp`, C#/.NET) — verbatim extracts

> These are verbatim copies from the real source. Do not paraphrase them in the
> deliverable. Every claim below was read from the actual file or produced by a
> real tool run on 2026-11-19.

---

## A. Two independent cookie pools (the split-brain)

| Component | Where cookies live |
|---|---|
| MCP server C# (`MyGeminiWebMcp`) | `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json` |
| Orchestrator Python | `my-geminiweb-orchestrator/pools/<name>.json` |

The sync between them is a **manual two-step** (Python CLI + kill the MCP process
so Cursor respawns it):

```powershell
python -m orchestrator.orch_cli mcp-sync --apply
kill process my-geminiweb-mcp.exe   # Cursor respawns in ~10s
```

From `my-geminiweb-orchestrator/orchestrator/mcp_sync.py`:

```python
AUTH_COOKIES = ("__Secure-1PSID", "__Secure-1PSIDTS")

def sync(apply: bool = False, pools_dir: Path | None = None) -> dict[str, Any]:
    ...
    doc = json.loads(target.read_text(encoding="utf-8"))
    accounts = doc.get("accounts", [])
    ...
        account["psid"] = pool["psid"]
        account["psidts"] = pool["psidts"]
        if pool["email"]:
            account["email"] = pool["email"]
        # Chỉ giữ 2 cookie xác thực — cookie phụ làm session bị từ chối.
        account["cookies"] = {}
        account["lastRefreshed"] = datetime.now(timezone.utc).isoformat()
        changed.append(pool["name"])
```

The **C# pool never reloads from disk at runtime**. From
`my-geminiweb-mcp/my-geminiweb-mcp/Accounts/AccountPool.cs`:

```csharp
    /// <summary>Loads the pool from a JSON file. Returns an empty pool when the file is missing.</summary>
    public static AccountPool Load(string path)
    {
        if (!File.Exists(path))
            return new AccountPool(path, []);

        // AOT-safe: read through JsonNode instead of reflection-based deserialization.
        var node = JsonNode.Parse(File.ReadAllText(path)) as JsonObject;
        var accounts = new List<AccountConfig>();
        if (node?["accounts"] is JsonArray list)
        {
            foreach (var item in list.OfType<JsonObject>())
            {
                var account = AccountConfig.FromJson(item);
                if (account is not null)
                    accounts.Add(account);
            }
        }

        return new AccountPool(path, accounts);
    }
```

There is **no `Reload()` / `ReloadIfChanged()` method** on `AccountPool`. The
only writes happen through `Save()`, which is called from `UpdateCookies`,
`Upsert`, `MarkFailed`, `MarkAuthFailed`.

Health cooldowns (from the same file):

```csharp
    /// <summary>How long an account stays skipped after a failure.</summary>
    public static readonly TimeSpan FailureCooldown = TimeSpan.FromMinutes(10);

    /// <summary>How long an account stays skipped after an authentication failure.</summary>
    public static readonly TimeSpan AuthFailureCooldown = TimeSpan.FromMinutes(60);
```

`IsHealthy` returns false while inside those windows:

```csharp
    private bool IsHealthy(AccountConfig account)
    {
        if (string.IsNullOrEmpty(account.Psid))
            return false;

        if (_lastAuthFailure.TryGetValue(account.Name, out var authFailed))
        {
            if (DateTimeOffset.UtcNow - authFailed < AuthFailureCooldown)
                return false;
        }

        if (_lastFailure.TryGetValue(account.Name, out var failed))
        {
            if (DateTimeOffset.UtcNow - failed < FailureCooldown)
                return false;
        }

        return true;
    }
```

Note: the cooldown state lives **in RAM only** (`_lastFailure` /
`_lastAuthFailure` dictionaries), so every MCP server restart forgets it.

---

## B. The C# HTTP client — what it sends

From `my-geminiweb-mcp/my-geminiweb-mcp/Gemini/GeminiWebClient.cs`:

```csharp
    private void ApplyCommonHeaders(HttpRequestMessage request, bool fullJar = false)
    {
        request.Headers.TryAddWithoutValidation(
            "User-Agent",
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " +
            "(KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36");
        request.Headers.TryAddWithoutValidation("Origin", "https://gemini.google.com");
        request.Headers.TryAddWithoutValidation("Referer", "https://gemini.google.com/");
        request.Headers.TryAddWithoutValidation("Cookie", _jar.ToHeader(onlyAuth: !fullJar));
    }
```

```csharp
    public async Task<GeminiSession> InitializeAsync(bool fullJar = false, CancellationToken ct = default)
    {
        using var request = new HttpRequestMessage(HttpMethod.Get, InitUrl);
        ApplyCommonHeaders(request, fullJar);

        using var response = await _http.SendAsync(request, ct);
        response.EnsureSuccessStatusCode();
        string body = await response.Content.ReadAsStringAsync(ct);

        _jar.Absorb(response);

        string token = Extract(body, "SNlM0e");
        if (token.Length == 0)
            throw new GeminiAuthException(
                "Gemini returned no access token. The session cookies are probably expired or invalid.");
        ...
```

The shared `HttpClient` (constructor of `GeminiWebClient`):

```csharp
        _http = http ?? new HttpClient(new HttpClientHandler
        {
            UseCookies = false,
            AllowAutoRedirect = true,
            AutomaticDecompression =
                DecompressionMethods.GZip | DecompressionMethods.Deflate | DecompressionMethods.Brotli,
        })
        {
            Timeout = TimeSpan.FromMinutes(5),
        };
```

`CookieJar.ToHeader`:

```csharp
    public string ToHeader(bool onlyAuth = false)
    {
        var selected = onlyAuth
            ? _cookies.Values.Where(c =>
                c.Name is "__Secure-1PSID" or "__Secure-1PSIDTS").ToList()
            : _cookies.Values.ToList();

        return string.Join("; ", selected.Select(c => $"{c.Name}={c.Value}"));
    }
```

---

## C. Session keep-alive (the C# side)

From `my-geminiweb-mcp/my-geminiweb-mcp/Gemini/SessionKeepAlive.cs`:

```csharp
    /// <summary>How often the keep-alive runs.</summary>
    public static readonly TimeSpan Interval = TimeSpan.FromMinutes(20);
```

```csharp
                // The bootstrap request is what returns a fresh __Secure-1PSIDTS.
                // The full jar is sent so the response carries the whole __Secure-3PSID
                // family back, which is what keeps the session worth persisting.
                await client.InitializeAsync(fullJar: true, ct);

                // Then push the server-side expiry back.
                await client.RotateCookiesAsync(account.Name, ct);
```

The loop interval is jittered:

```csharp
                // Jitter of +/- 15 minutes around the nominal interval.
                int minutes = (int)Interval.TotalMinutes + Random.Shared.Next(-15, 16);
                minutes = Math.Clamp(minutes, 5, 240);
```

On auth failure it marks the account dead:

```csharp
            catch (GeminiAuthException ex)
            {
                pool.MarkAuthFailed(account);
                entry["ok"] = false;
                entry["error"] = ex.Message;
                entry["needsReharvest"] = true;
```

---

## D. The browser-extension bridge (the C# side)

`my-geminiweb-mcp/my-geminiweb-mcp/Bridge/CookieBridge.cs`:

```csharp
    /// <summary>The default loopback port.</summary>
    public const int DefaultPort = 9478;
```

```csharp
            if (path == "/config")
            {
                // The endpoint and token, for the extension to pick up automatically.
                ...
                await WriteJsonAsync(context, 200, new JsonObject
                {
                    ["ok"] = true,
                    ["endpoint"] = Endpoint,
                    ["baseUrl"] = $"http://127.0.0.1:{Port}",
                    ["token"] = Token,
                    ["port"] = Port,
                });
```

The bridge walks forward to the next free port when 9478 is taken:

```csharp
        for (int candidate = port; candidate < port + 20; candidate++)
        {
            try
            {
                Port = candidate;
                _listener.Prefixes.Clear();
                _listener.Prefixes.Add($"http://127.0.0.1:{candidate}/");
                _listener.Start();
```

The pool file it writes next to the token:

```csharp
            var config = new JsonObject
            {
                ["endpoint"] = Endpoint,
                ["baseUrl"] = $"http://127.0.0.1:{Port}",
                ["token"] = Token,
                ["port"] = Port,
                ["ping"] = $"http://127.0.0.1:{Port}/ping",
            };
```

---

## E. The Python orchestrator's Chrome-profile harvest (the working path)

`my-geminiweb-orchestrator/orchestrator/cookie_sync.py` docstring, verbatim:

```
Orchestrator sở hữu **một Chrome riêng** (user-data-dir riêng tại
`%LOCALAPPDATA%\OrchestratorChrome\<account>`). Chrome đó KHÔNG bị ràng buộc
Device Bound Session vào profile của user, nên:

    * **Adopt** (1 lần): cấy cookie hợp lệ (từ export Cookie-Editor) vào
      profile riêng qua CDP `Network.setCookie`. Chrome ghi lại cookie kèm
      DBSC key **của profile riêng** → browser đăng nhập thật (verify: trang
      Gemini hiện "Thư viện", "Đã lên lịch", lịch sử chat).
    * **Sync** (mỗi lần): mở Chrome riêng đó → đọc cookie live qua CDP
      `Storage.getCookies` → ghi vào `pools/<name>.json`.
    * **Persist**: đóng Chrome bằng CDP `Browser.close` (graceful) để Chrome
      flush cookie vào DB. Kill cứng → session cookie mất.
```

Verified findings table (verbatim from the same docstring):

```
| Cách                                             | Kết quả                       |
|--------------------------------------------------|-------------------------------|
| Đọc DB cookie ngoài tiến trình (Chrome/Edge)     | ❌ prefix `v20` = App-Bound    |
| DPAPI thuần (`CryptUnprotectData`)               | ❌ `v20` không phải DPAPI       |
| Copy profile Chrome sang thư mục khác rồi CDP    | ❌ Chrome **xoá** cookie (DBSC) |
| Chrome thật + `--remote-debugging-port`          | ❌ Chrome ≥136 chặn (default dir) |
| Chrome thật + short path 8.3                      | ⚠️ port mở được nhưng cookie = 0 |
| **CDP `Storage.getCookies` trên profile riêng**  | ✅ trả cookie đã giải mã       |
```

The cookie-count finding (verbatim from `_cookie_list` docstring):

```
    Vì sao KHÔNG lưu toàn bộ cookie (đã verify bằng script thật, 2026-11-14):

    | tập cookie                      | kết quả `account_status` |
    |---------------------------------|--------------------------|
    | 2 cookie (`1PSID` + `1PSIDTS`) | **AVAILABLE** ✅           |
    | 35 cookie (toàn bộ profile)     | UNAUTHENTICATED ❌        |
    | 31 cookie (bỏ `__Host-*`)       | UNAUTHENTICATED ❌        |
```

The Chrome profile root and the CDP port scheme:

```python
ORCH_CHROME_ROOT = Path(
    os.environ.get("ORCHESTRATOR_CHROME_HOME")
    or (Path(os.environ.get("LOCALAPPDATA", "")) / "OrchestratorChrome")
)

DEFAULT_DEBUG_PORT = 9455
```

```python
def _account_port_base(account: str) -> int:
    """Port debug riêng cho từng account (tránh trùng khi chạy song song)."""
    digest = sum(ord(c) for c in account.lower())
    return DEFAULT_DEBUG_PORT + (digest % 400)
```

`ChromeSession` start command (verbatim):

```python
        cmd = [
            str(exe),
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={self.user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate,OptimizationHints",
            "--disable-background-networking",
            self.start_url,
        ]
```

Auto-login for accounts that have a stored password
(`my-geminiweb-orchestrator/orchestrator/auto_login.py`, verbatim constants):

```python
SIGNIN_URL = "https://accounts.google.com/ServiceLogin?hl=en"
```

```python
#: Script bấm "Not now" / "Confirm" ở màn hình consent/passkey.
CONSENT_SCRIPT = r"""
(() => {
  const wanted = ['Not now', 'Để sau', 'Skip', 'Bỏ qua'];
  ...
```

```python
#: Script accept Terms of Service của Gemini (màn hình "Lưu ý" + nút
#: "Tôi hiểu" / "I understand").
```

Its module docstring, verbatim:

```
Nguyên tắc
----------
1. **Không bypass CAPTCHA / 2FA.** Nếu gặp challenge → dừng lại, trả về trạng
   thái `needs_human` để user xử lý tay trong cửa sổ Chrome đang mở.
2. **Mỗi account 1 profile Chrome riêng vĩnh viễn** — Google Device Bound
   Session (DBSC, Chrome ≥127) bind session vào user-data-dir qua khoá phần
   cứng TPM, nên copy cookie sang profile khác sẽ chết.
```

`auto_login` only fills the form — it does not bypass challenges:

```python
def _fill(
    cdp: Any,
    session_id: str,
    field_key: str,
    value: str,
    *,
    next_selectors: list[str],
) -> tuple[bool, str]:
    """Điền 1 field rồi bấm nút Next. Trả `(ok, detail)`."""
```

The backoff ladder for repeated heal failures
(`my-geminiweb-orchestrator/orchestrator/harvest.py`):

```python
#: Các mốc backoff (giây) theo số lần thất bại liên tiếp.
BACKOFF_STEPS = (0, 600, 1800, 3600, 7200)
```

---

## F. Measured facts from 2026-11-19 (real runs, not assumptions)

### F.1 Account registry (real output)

```
{'account': 'mmeo', 'email': 'mmeo44244@gmail.com', 'pool': 'windows', 'auth': 'oauth', 'has_password': False, ...}
{'account': 'kimperiod0126', 'email': 'kimperiod0126@gmail.com', 'pool': 'kimperiod0126', 'auth': 'password', 'has_password': True, ...}
{'account': 'meobo930', 'email': 'meobo930@gmail.com', 'pool': 'meobo930', 'auth': 'password', 'has_password': True, ...}
{'account': 'reigin483', 'email': 'reigin483@gmail.com', 'pool': 'reigin483', 'auth': 'password', 'has_password': True, ...}
{'account': 'yarho3155', 'email': 'yarho3155@gmail.com', 'pool': 'yarho3155', 'auth': 'password', 'has_password': True, ...}
```

So 4 of 5 accounts have a stored (DPAPI) password → **fully automatic re-login
is possible for those 4**. Only `mmeo` is `oauth` (manual).

### F.2 Session probe (real run, `cookie_sync.sync` on each account)

```
kimperiod0126 ok= True session_ok= True status= AVAILABLE cookies= 32
meobo930      ok= True session_ok= True status= AVAILABLE cookies= 31
reigin483     ok= True session_ok= True status= AVAILABLE cookies= 31
yarho3155     ok= True session_ok= True status= AVAILABLE cookies= 31
```

### F.3 THE 302 MYSTERY (real, reproducible, unexplained by the report)

Right after the manual re-login + `mcp-sync --apply`, the MCP server returned
**302** for all 4 accounts:

```
{'account': 'kimperiod0126', 'ok': False, 'error': 'Response status code does not indicate success: 302 (Found).'}
{'account': 'meobo930',      'ok': False, 'error': 'Response status code does not indicate success: 302 (Found).'}
{'account': 'reigin483',     'ok': False, 'error': 'Response status code does not indicate success: 302 (Found).'}
{'account': 'yarho3155',     'ok': False, 'error': 'Response status code does not indicate success: 302 (Found).'}
```

Python probe with the **same cookies read straight out of the same pool file**
(`%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json`), same URL, same headers:

```
A minimal+2auth      : status=200 final_url=https://gemini.google.com/app SNlM0e=True len=964355
B csharp-hdr+2auth   : status=200 final_url=https://gemini.google.com/app SNlM0e=True len=962019
C csharp-hdr+fulljar : status=200 final_url=https://accounts.google.com/CookieMismatch SNlM0e=False len=37424
D minimal+fulljar    : status=200 final_url=https://accounts.google.com/CookieMismatch SNlM0e=False len=37424
E poolfile+csphpdr   : status=200 final_url=https://gemini.google.com/app SNlM0e=True len=962025
```

Note C and D: sending the **full 30-cookie jar** lands on
`accounts.google.com/CookieMismatch` — that is Google's session-binding check.
Only the 2-cookie pair works.

A **standalone C# program** (`tests/probe302`, .NET 10) reading the same pool
file, same URL, same headers as `GeminiWebClient.ApplyCommonHeaders`:

```
psid   = g.a000EwmjuCd2ljGbS9Dcv9...
psidts = sidts-CjYBnJZzarFF8JbSlI...
extra cookies in pool = 0

A no-redirect, minimal-hdr: status=200 location= SNlM0e=True len=964382
B no-redirect, csharp-hdr  : status=200 location= SNlM0e=True len=964381
C auto-redirect, csharp-hdr: status=200 location= SNlM0e=True len=964361
```

So **the same cookies in the same C# process, standalone, give 200**. The 302
only appears through the running MCP server. The difference is therefore NOT the
HTTP client and NOT the cookie content — it is **something about the MCP server's
process state**.

Relevant MCP-server difference: `SessionKeepAlive` runs a background loop every
~20 min (jittered 5–240 min) that calls `InitializeAsync(fullJar: true)` and
`RotateCookiesAsync` **for every account**. The full-jar call is exactly the
shape that produced `CookieMismatch` in probe C/D. A `CookieMismatch` redirect
observed by the keep-alive may poison Google's view of the session.

**Then, ~5 minutes later, with NO cookie change and NO restart**, the very same
MCP server returned:

```
{'account': 'kimperiod0126', 'ok': True, 'language': 'vi', 'buildLabel': 'boq_gemini-web-uiserver_20261118.13_p0'}
{'account': 'meobo930', 'ok': True, 'language': 'vi', 'buildLabel': 'boq_gemini-web-uiserver_20261118.09_p0'}
{'account': 'reigin483', 'ok': True, 'language': 'vi', 'buildLabel': 'boq_gemini-web-uiserver_20261118.13_p0'}
{'account': 'yarho3155', 'ok': True, 'language': 'vi', 'buildLabel': 'boq_gemini-web-uiserver_20261118.13_p0'}
```

This transient-302 → self-heal behaviour is **not documented in the issue
report** and is the single most valuable unexplained finding.

### F.4 The session DOES renew itself inside the dedicated Chrome profile

Real run against the dedicated profile `%LOCALAPPDATA%\OrchestratorChrome\kimperiod0126`:

```
before  : {"n": 30, "psid": "g.a000EwmjuCd2ljGbS9", "psidts": "sidts-CjYBnJZzarFF8J",
           "has_sid": true, "has_ssid": true, "has_apisid": true,
           "has_1psidcc": true, "has_3psid": true}
after   : {"n": 32, "psid": "g.a000EwmjuCd2ljGbS9", "psidts": "sidts-CjYBnJZzatMXoE",
           "has_sid": true, "has_ssid": true, "has_apisid": true,
           "has_1psidcc": true, "has_3psid": true}
page signed_out_hint=False
```

`__Secure-1PSIDTS` was **re-minted by Google on its own** (`...zarFF8J` →
`...zatMXoE`) merely by opening `https://gemini.google.com/app` in the profile.
The persistent cookies `SID` / `SSID` / `APISID` / `__Secure-1PSIDCC` /
`__Secure-3PSID` were present and survived. The delete of `1PSID`/`1PSIDTS`
did not take effect in that run (the `1PSID` value was unchanged), so the
question "can the profile mint a whole new `1PSID` without a password prompt"
is **still open** and is the highest-value experiment to run next.

### F.5 Account status / quota read at the time

- `account_status = AVAILABLE` for all 4 accounts after re-login.
- Abuse status: `Clean (No flags detected)`.
- Gemini Flash & Pro: `48223 / 48384 credits remaining` (reset `2026-11-19 15:45:51 SE Asia`).

---

## G. The user's original request that failed

> "bạn hãy sử dụng gemini web mcp để gọi song song 4 gemini đánh giá phần tóm tắt phân tích
> giải pháp của nhóm tôi trong google docx"

Context from the report:
- The group 雨 file is a **Google Sheets** (`1r7snITCBE5S0K1w6gVIBk7cTYVpIzgC-EisZHxMRddA`),
  and the relevant tab is `ソリューションインタビューサマリ` (sheetId `258480512`).
  It is **not** a `.docx`.
- `gemini_chat` accepts **local** `attachments` — a Google Sheet cannot be attached
  directly; it must be exported to `.xlsx`/`.docx` first.
- `gemini_chat` failure was opaque: `"An error occurred invoking 'gemini_chat'."`

---

## H. Constraints the solution must respect (from the project rules)

- **NEVER use the AI Studio Interactions API.** Separate billing, not covered by AI Pro.
  Verified: OAuth Antigravity → HTTP 403 `ACCESS_TOKEN_SCOPE_INSUFFICIENT`.
- **NEVER read Chrome/Edge cookies out-of-process** — Chrome ≥127 uses app-bound
  encryption (prefix `v20`); every attempt failed.
- **NEVER copy cookies from a live profile** — "Evil Clone" risk → total Google logout.
- **NEVER commit cookies, passwords, tokens to git.**
- Never bypass CAPTCHA or 2FA (the Python `auto_login` module obeys this already).

---

## I. Tool inventory of the MCP server (C#)

Only 6 tools exist. There is **no** `gemini_dr_plan` / `gemini_dr_research` in the
C# server (Deep Research exists only in the archived Python orchestrator):

| Tool | Purpose |
|---|---|
| `gemini_chat` | send a prompt (+ local attachments) to Gemini, get text + files |
| `gemini_models` | discover which models this account is offered (`selectable` flag) |
| `gemini_accounts` | pool health snapshot |
| `gemini_check` | probe each account's session |
| `gemini_refresh` | rotate `1PSIDTS` / push session expiry back |
| `gemini_bridge` | report the cookie-bridge endpoint + token for the extension |
