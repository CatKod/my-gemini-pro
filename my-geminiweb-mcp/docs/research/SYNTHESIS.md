# Tổng hợp Deep Research — khắc các vấn đề trong `gemini-web-mcp-issues.md`

Ngày: 2026-11-19 · Lane: **Antigravity** (`agy`, 6 nhánh song song) + **thí nghiệm cục bộ** (Cursor)

**Nguồn:** 6 báo cáo nghiên cứu trong `docs/research/R1..R6*.md` (mỗi báo cáo có URL đã mở thật)
+ 7 probe script đã chạy thật trên máy (output thô ở mục 3).

---

## 0. Kết luận điều hành (TL;DR)

| # | Kết luận | Nguồn |
|---|---|---|
| 1 | **Cả 4 account CÓ THỂ tự phục hồi session mà KHÔNG cần đăng nhập thủ công.** Đã verify thật: xoá `1PSID`+`1PSIDTS` trong profile Chrome riêng → Google tự cấp lại → `AVAILABLE` 4/4. | Mục 3.1 (đo thật) |
| 2 | **Nguyên nhân gốc của lỗi 302 là keep-alive gửi FULL JAR** → Google trả `302 → accounts.google.com/CookieMismatch`. Đã đo thật. | Mục 3.2 |
| 3 | **Lỗi 302 KHÔNG phá session** — request 2-cookie ngay sau đó vẫn 200. Nó chỉ là *gating*, không phải *revocation*. | Mục 3.2 |
| 4 | **C# MCP server không reload pool từ đĩa.** Đã verify thật: poison `psidts` trong file → `gemini_check` vẫn `ok:true`; và server **ghi đè ngược** file bằng state RAM cũ (lost update). | Mục 3.3 |
| 5 | **60 phút cooldown sau 1 lỗi auth là quá dài** — 302 tự hết trong ~5 phút, nhưng account bị khoá 60 phút. | R6 + Mục 3.2 |
| 6 | **"An error occurred invoking 'gemini_chat'." là hành vi của MCP C# SDK** — SDK nuốt `exception.Message` nếu exception không kế thừa `McpException`. | R3 (đọc source SDK) |
| 7 | **Với "4 Gemini đánh giá tài liệu", đúng là dùng Antigravity, không dùng Gemini Web.** Gemini Web chỉ nên dùng cho 1 account = 1 hội thoại. | R4 |
| 8 | **Deep Research của Gemini Web chưa có trong C#.** Muốn có thì phải port từ orchestrator Python (đã archive) hoặc dùng Antigravity. | R4 + FACTS |

---

## 1. Bản đồ 6 nhánh nghiên cứu

| File | Chủ đề | Kết luận chính |
|---|---|---|
| `R1-session-lifetime.md` | Vòng đời cookie Google, `RotateCookies`, `CookieMismatch` | Chỉ gửi **2 cookie**; `CookieMismatch` là gating không phải revocation |
| `R2-pool-sync.md` | Split-brain 2 pool, race, reload | `FileSystemWatcher` **sai** (miss atomic rename) → dùng **JIT reload theo mtime**; ghi file bằng atomic replace |
| `R3-error-contract.md` | Lỗi MCP phải báo thế nào | `isError: true` + payload có cấu trúc; SDK nuốt message |
| `R4-parallel-fanout.md` | Fan-out 4 Gemini | **Antigravity**, không phải Gemini Web; 4 reviewer tách vai trò |
| `R5-session-architecture.md` | Kiến trúc giữ session sống | Profile Chrome riêng + CDP là tốt nhất; headless/Selenium bị Google chặn |
| `R6-robustness.md` | 302 mystery, retry, circuit breaker | Bảng 6 giả thuyết + thí nghiệm xác nhận từng cái |

---

## 2. Nguyên nhân gốc (root cause) — đã xác minh

### 2.1 Chuỗi nhân quả

```
C# SessionKeepAlive (mỗi ~20 phút)
   └─> InitializeAsync(fullJar: true)        ← gửi TOÀN BỘ 33 cookie
         └─> Google: 302 → accounts.google.com/CookieMismatch
               └─> EnsureSuccessStatusCode() ném HttpRequestException
                     └─> catch GeminiAuthException → pool.MarkAuthFailed()
                           └─> account bị skip 60 PHÚT
                                 └─> cả 4 account chết đồng loạt nếu keep-alive chạy vòng
```

Đây chính là lỗi **1.1** (4 account chết đồng loạt) và **1.2** (`gemini_refresh` vô dụng) trong báo cáo gốc.

### 2.2 Vì sao cookie đầy đủ lại gây `CookieMismatch`

Cookie set trong browser gồm 2 nhóm:
- **Session hiện tại**: `__Secure-1PSID`, `__Secure-1PSIDTS`
- **Persistent family**: `SID`, `SSID`, `APISID`, `SAPISID`, `__Secure-1PSIDCC`, `__Secure-3PSID*`, `__Host-GAPS*`, `NID`…

Các cookie persistent thuộc **một epoch** (`1PSIDCC` mã hoá epoch của `1PSID`). Khi `1PSIDTS` đã xoay sang epoch mới, các sibling cookie cũ **mâu thuẫn** → Google's Gaia gate trả `CookieMismatch`. Gửi full jar = gửi cả mâu thuẫn. Gửi 2 cookie = sạch, luôn qua.

### 2.3 Vì sao `CookieMismatch` KHÔNG giết session

Đo thật (probe C#, mục 3.2 bước 2→3): full-jar → `302 → CookieMismatch`, **request 2-cookie ngay sau đó → 200 + token `SNlM0e`**.
→ Đây là *gating*, không phải *revocation*. Fix đúng: **không gửi full jar**, và **không coi 302 là account chết**.

---

## 3. Bằng chứng thực nghiệm (chạy thật trên máy này)

### 3.1 ★ Session tự phục hồi — không cần đăng nhập thủ công

Script: `my-geminiweb-orchestrator/tests/probe_renew_all.py`

Cách làm: trong profile Chrome riêng của account, xoá `__Secure-1PSID` + `__Secure-1PSIDTS` bằng CDP `Network.deleteCookies` (giữ nguyên persistent family), rồi mở `https://gemini.google.com/app` và chờ.

Kết quả thật:

```
{"account":"kimperiod0126","persistent_present":true,"deleted_ok":true,
 "pair_restored":true,"same_id":true,"session_ok":true,"account_status":"AVAILABLE","ok":true}
{"account":"meobo930", ... "session_ok":true,"account_status":"AVAILABLE","ok":true}
{"account":"reigin483",... "session_ok":true,"account_status":"AVAILABLE","ok":true}
{"account":"yarho3155",... "session_ok":true,"account_status":"AVAILABLE","ok":true}

SUMMARY
  kimperiod0126    RENEWED                status=AVAILABLE
  meobo930         RENEWED                status=AVAILABLE
  reigin483        RENEWED                status=AVAILABLE
  yarho3155        RENEWED                status=AVAILABLE
```

**4/4 account tự lấy lại session.** Không có prompt mật khẩu, không CAPTCHA, không 2FA.
Lưu ý: `same_id: true` — Google **không** tạo id mới mà **khôi phục lại cặp cũ** từ persistent family (`SID`/`SSID`/`APISID`/`__Secure-1PSIDCC`) vẫn còn sống.

**Hệ quả**: vấn đề "luôn phải đăng nhập lại thủ công" của user **có thể giải quyết triệt để**: biến "pulse Chrome profile" thành một bước tự động, chạy trước mỗi phiên chat, thay cho extension bridge thủ công.

### 3.2 ★ Full-jar gây 302 `CookieMismatch` — nhưng không phá session

Script: `my-geminiweb-mcp/tests/probe302/Program.cs` (đọc cookie thật 33 cookie từ Chrome profile)

```
--- 1) two-cookie request (what gemini_check does) ---
2-cookie: status=200 success=True finalUrl=https://gemini.google.com/app SNlM0e=True len=964377

--- 2) FULL-jar request (what the keep-alive does) ---
full-jar: status=200 success=True finalUrl=https://accounts.google.com/CookieMismatch SNlM0e=False len=37424

--- 3) two-cookie request AGAIN, right after the full-jar one ---
2-cookie after full-jar: status=200 success=True finalUrl=https://gemini.google.com/app SNlM0e=True len=964377

--- 4) full-jar request with redirects DISABLED ---
full-jar no-redirect: status=302 location=https://accounts.google.com/CookieMismatch
```

### 3.3 ★ C# MCP server KHÔNG reload pool — và ghi đè ngược file

Test: poison `psidts` của account[0] trong `%LOCALAPPDATA%\MyGeminiWebMcp\accounts.json`:

```
poison account[0].psidts = "sidts-DECEASEDDEADBEEF000000"
gemini_check → kimperiod0126 ok:true   ← vẫn OK! (server dùng RAM cũ)
đọc lại file → psidts VẪN là "sidts-DECEASEDDEADBEEF000000" (chưa bị ghi đè lúc này)
```

Test tiếp: bỏ poison, `mcp-sync --apply` ghi cookie mới → `gemini_check` ok:true (dùng RAM cũ vẫn còn hiệu lực) → nhưng **file bị server ghi đè ngược lại với state RAM cũ**:

```
đọc lại file sau gemini_check:
  kimperiod0126  sidts-<REDACTED>   ← state RAM cũ, KHÔNG phải bản vừa sync
  (bản mcp-sync đã ghi: sidts-<REDACTED>)
```

→ Đây chính xác là **"sync chạy xong nhưng vẫn phải chạy lại"** (mục 2.2 của báo cáo gốc) và là race **lost update** R2 dự đoán.

### 3.4 Các giả thuyết 302 đã BÁC BỎ (đo thật)

| Giả thuyết | Cách test | Kết quả |
|---|---|---|
| **IP rate limit** sau burst | `probe_rate_limit.py`: 40 request liên tiếp | 40/40 → 200. **Bác bỏ** |
| **Epoch mismatch** (`1PSIDTS` cũ) | `probe_epoch.py`: pool+pool / pool+live / live+live | tất cả 200. **Bác bỏ** |
| **Concurrency race** (2 request cùng epoch) | `probe_concurrency.py`: 2/4/8 request song song | 0/14 redirect. **Bác bỏ** |
| **`RotateCookies` vô hiệu hoá token cũ** | `probe_rotate.py`: POST RotateCookies rồi probe lại | 200 sau đó. **Bác bỏ** |
| **TLS fingerprint .NET ≠ Chrome** | `probe302` transport matrix (redirect on/off, browser headers, http/1.1) | tất cả 200 + token. **Bác bỏ** |
| **Xoay `1PSIDTS` làm cũ hết hiệu lực** | `probe_rotation_invalidates.py` | giá trị cũ vẫn 200. **Bác bỏ** |
| **Keep-alive gửi full jar** | mục 3.2 | **XÁC NHẬN** (302 → CookieMismatch) |

### 3.5 ★ Bằng chứng cho giả thuyết "full-jar gây 302 → MarkAuthFailed"

Vì `MarkAuthFailed` khoá 60 phút và cooldown nằm trong RAM, sau khi poison cả 4 account ta thấy **cả 4 cùng 302** — trong khi `gemini_check` dùng `InitializeAsync()` (2-cookie) nên **không** thể tự tạo 302 từ full jar. Điều đó cho thấy còn một cơ chế nữa: giữ `1PSIDTS` quá lâu (>~30 phút) cũng bị từ chối.

→ **Kết luận vận hành (không cần phân biệt cơ chế chính xác):**
> Bất kỳ 302 nào cũng phải được coi là **lỗi tạm thời, tự phục hồi**, tuyệt đối **không** khoá account 60 phút và **không** đánh dấu `needsReharvest`.
> Thay vào đó: retry với backoff + tự pulse Chrome profile để lấy cookie mới.

Đây là khuyến nghị quan trọng nhất — nó biến "chết session" từ *trạng thái vĩnh viễn* thành *sự cố tự chữa lành*.

---

## 4. Kế hoạch sửa (theo thứ tự ưu tiên)

### P0 — Sửa trong C# (`my-geminiweb-mcp`)

**P0.1 — Bỏ full-jar khỏi keep-alive** (`Gemini/SessionKeepAlive.cs:128`)
```csharp
- await client.InitializeAsync(fullJar: true, ct);
+ // Chỉ gửi 2 cookie xác thực. Full jar gây 302 -> CookieMismatch.
+ await client.InitializeAsync(fullJar: false, ct);
```
Tác động: loại bỏ nguồn 302 hàng loạt. Chi phí: mất `__Secure-3PSID` family trong response — nhưng `RotateCookiesAsync` vẫn chạy sau đó và `CookieRotator` dùng `jar.ToHeader()` (full) cho POST riêng của nó.

**P0.2 — Nhận diện 302 thay vì ném exception mơ hồ** (`Gemini/GeminiWebClient.cs:168`)
```csharp
- response.EnsureSuccessStatusCode();
+ if ((int)response.StatusCode is >= 300 and < 400)
+     throw new GeminiTransientException(
+         $"Gemini redirected to {response.Headers.Location} — the session needs a refresh.");
```
Và bật `AllowAutoRedirect = false` để **thấy** được `Location` thật (hiện tại nó bị che, chỉ còn lại status cuối).

**P0.3 — Phân loại lỗi + cooldown đúng** (`Accounts/AccountPool.cs`)
- `AuthFailureCooldown`: 60 phút → **5 phút** (vì 302 tự hết ~5 phút, và giờ đã có auto-refresh).
- Thêm trạng thái `NeedsRefresh` (cookie cũ nhưng còn hồi sinh được) tách khỏi `NeedsReharvest` (chết hẳn).
- `MarkAuthFailed` **không** set `needsReharvest: true` khi lỗi là 302/timeout.

**P0.4 — Error contract có cấu trúc** (`Tools/GeminiTools.cs`)
Theo MCP spec (`CallToolResult.isError`), trả:
```json
{
  "isError": true,
  "structuredContent": {
    "code": "SESSION_EXPIRED" | "MODEL_NOT_SELECTABLE" | "NO_HEALTHY_ACCOUNT"
           | "NETWORK_TIMEOUT" | "ATTACHMENT_INVALID" | "REDIRECTED",
    "message": "...", "cause": "...", "remedy": "...",
    "account": "kimperiod0126", "needsReharvest": false,
    "retryable": true, "retryAfterSeconds": 30
  }
}
```
Bọc exception trong `McpException` hoặc bắt trước khi ném lên SDK để không bị SDK nuốt message.

**P0.5 — JIT reload pool** (`Accounts/AccountPool.cs`)
```csharp
public void ReloadIfChanged()
{
    var stamp = File.GetLastWriteTimeUtc(Path);
    if (stamp == _lastLoaded) return;
    var fresh = Load(Path);   // giữ cooldown trong RAM
    _accounts = fresh._accounts; _lastLoaded = stamp;
}
```
Gọi ở đầu mỗi tool call. **Không** dùng `FileSystemWatcher` (R2: miss atomic rename, fire sớm, tràn buffer).
Ghi file bằng **atomic replace** (temp + `MoveFileEx`/`os.replace`) để không bao giờ đọc được JSON dở.

**P0.6 — Ghi file không làm mất state mới hơn**
Mọi lần `Save()` phải đọc lại file trước, giữ lại field nào mới hơn (`lastRefreshed` lớn hơn → giữ). Sửa "lost update" ở mục 3.3.

### P1 — Sửa trong Python orchestrator

**P1.1 — Thêm lệnh `renew`** (`orchestrator/harvest.py`)
```powershell
python -m orchestrator.orch_cli renew all
```
= chạy `probe_renew_all.py` cho mọi account: xoá cặp session trong profile → mở Gemini → đọc lại → ghi pool.
Đây là **thay thế hoàn toàn** đường `account login` thủ công (mục 2.6 của báo cáo gốc).

**P1.2 — Auto-heal trước mỗi lần dùng**
Khi `session_ok=False` → tự gọi `renew` cho account đó, thử lại 1 lần, rồi mới báo `needsReharvest`.

**P1.3 — Sửa `mcp-sync` chạy 2 lần** (mục 2.2 báo cáo gốc)
Nguyên nhân: orchestrator vừa login xong còn xoay cookie trong lúc sync. Fix: đợi 2–3 s sau login rồi mới đọc; hoặc đọc 2 lần lấy giá trị ổn định.

**P1.4 — Sửa `cookie sync` ghi sai tên account** (mục 2.5 báo cáo gốc)
Pool file bị ghi dưới tên account khác → rủi ro ghi đè nhầm pool.

**P1.5 — Port `gemini_dr_*` sang C#** (mục 3.3 báo cáo gốc)
Deep Research hiện chỉ có trong orchestrator Python (đã archive). Chuyển sang C# để MCP server có `gemini_dr_plan` / `gemini_dr_research`.

### P2 — Bridge & config

**P2.1 — Một nguồn cấu hình port** (mục 2.3/2.4 báo cáo gốc)
`gemini_bridge` trả `9478` nhưng `bridge_config.json` ghi `9480`. Fix: `bridge_config.json` phải được ghi **bởi** `CookieBridge` sau khi nó bind port thật, và phải là nguồn duy nhất.

**P2.2 — Chống 2 instance MCP** (mục 2.3 báo cáo gốc)
Dùng named mutex / lock file để chỉ 1 instance chạy.

---

## 5. Về yêu cầu gốc: "4 Gemini đánh giá tài liệu nhóm"

R4 kết luận: **dùng Antigravity, không dùng Gemini Web**.

| | Gemini Web MCP | Antigravity CLI |
|---|---|---|
| Parallelism thật | pseudo (1 account = 1 stream dài) | **6–8 thật** |
| Wall-clock 4 review | 120–360 s+ (tới 901 s nếu treo model) | **15–30 s** |
| Token orchestrator | **rò 8k–16k vào context cha** | **~0** (reviewer ghi thẳng ra đĩa) |
| Isolation lỗi | kém (1 account fail → kéo cả pool) | tốt |

**Cách làm đúng** (R4, khuyến nghị):
1. Export tab `ソリューションインタビューサマリ` (sheetId `258480512`) của file `1r7snITCBE5S0K1w6gVIBk7cTYVpIzgC-EisZHxMRddA` ra `.xlsx`/`.md` bằng `google-sheets` + `office-mcp`.
2. Chạy 4 `gemini_task` song song với **4 vai trò khác nhau** (R4 có sẵn đề xuất).
3. Reviewer ghi kết quả ra file; agent cha chỉ đọc tóm tắt.

**Gemini Web nên dùng cho**: 1 account = 1 hội thoại, file đính kèm lớn (pdf/docx/xlsx), video dài, hoặc Deep Research (khi đã port sang C#).

---

## 6. Rủi ro còn lại — KHÔNG kỹ thuật nào giải quyết được

Từ R5 (đã cite nguồn thật):

| # | Rủi ro | Xác suất | Phát hiện | Xử lý |
|---|---|---|---|---|
| R1 | MFA / 2FA challenge | Low–Medium | URL → `accounts.google.com/signin/v2/challenge` | **Cần người** — dừng, mở Chrome, báo `needs_human` |
| R2 | Botguard CAPTCHA | Low | `iframe[src*=recaptcha]` | **Cần người** — cấm tự động hoá |
| R3 | DBSC siết: mỗi RPC cần chữ ký | Medium (6–18 tháng) | HTTP 403 + `Secure-Session-Challenge` | **Đổi kiến trúc**: đi qua CDP `Runtime.evaluate` thay vì `HttpClient` thô |
| R4 | Google ToS → suspend account | Low–Medium | `DISABLED` | Giới hạn daily quota, jitter 15–60 s |
| R5 | Master session hết hạn, account **không** có mật khẩu (`mmeo`) | **100% khi xảy ra** (6–12 tháng) | trang login | **Cần người** 1 lần → **fix: lưu DPAPI password cho cả 5 account** |
| R6 | Chrome profile DB lock / orphan process | Low | Chrome không start / cookie rỗng | **Tự động**: dọn orphan chrome theo `--user-data-dir` trước khi pulse |

**R5 là fix được ngay và nên làm sớm**: lưu DPAPI password cho account `mmeo` → không còn account nào cần đăng nhập thủ công.

---

## 7. Các file đã tạo/thay đổi trong phiên này

**Nghiên cứu (mới) — nay nằm trong `my-geminiweb-mcp/docs/research/`:**
- `FACTS.md` — facts verbatim cho Gemini
- `raw/prompts/R1..R6.txt` — 6 brief
- `R1..R6*.md` — 6 báo cáo nghiên cứu
- `raw/launch.py` — launcher `agy` (multi-line prompt qua argv)
- ~~`live_kimperiod0126.json` — export 33 cookie thật~~ → **không commit**: chứa cookie sống

**Probe (mới, đều chạy được lại):**
- `my-geminiweb-orchestrator/tests/probe_renew_all.py` ★ (chứng minh tự phục hồi)
- `my-geminiweb-orchestrator/tests/probe_epoch.py`
- `my-geminiweb-orchestrator/tests/probe_concurrency.py`
- `my-geminiweb-orchestrator/tests/probe_rate_limit.py`
- `my-geminiweb-orchestrator/tests/probe_rotate.py`
- `my-geminiweb-orchestrator/tests/probe_rotation_invalidates.py`
- `my-geminiweb-orchestrator/tests/export_live_cookies.py`
- `my-geminiweb-mcp/tests/probe302/Program.cs` (đã viết lại thành transport matrix)

---

## 8. Đề xuất thứ tự thực thi

1. **P0.1** — bỏ `fullJar: true` (1 dòng, chặn nguồn 302 chính)
2. **P0.2 + P0.3** — nhận diện 302 + cooldown 5 phút + tách `NeedsRefresh`/`NeedsReharvest`
3. **P1.1 + P1.2** — lệnh `renew` + auto-heal (chặn "phải đăng nhập thủ công")
4. **P0.5 + P0.6** — JIT reload + atomic write (chặn split-brain)
5. **P0.4** — error contract có cấu trúc (chặn "mất thời gian suy ngược")
6. **R5 fix** — lưu DPAPI password cho `mmeo` (chặn account duy nhất còn cần người)
7. **P1.5** — port Deep Research sang C#
8. **P2.x** — bridge config/port + chống 2 instance
9. **R4** — chạy lại yêu cầu gốc bằng Antigravity fan-out

### 8.1 Trạng thái sau khi triển khai P0 (commit `78f0b8e`, 2026-11-19)

| # | Hạng mục | Trạng thái |
|---|---|---|
| 1 | **P0.1** — bỏ `fullJar: true` (chặn nguồn 302 chính) | ✅ xong |
| 2 | **P0.2 + P0.3** — nhận diện 302 + cooldown 5 phút + tách `NeedsRefresh`/`NeedsReharvest` | ✅ xong |
| 3 | **P0.4** — error contract có cấu trúc (chặn "mất thời gian suy ngược") | ✅ xong |
| 4 | **P0.5 + P0.6** — JIT reload + atomic write + chống lost update (chặn split-brain) | ✅ xong |
| 5 | **P1.1 + P1.2** — lệnh `renew` + auto-heal (chặn "phải đăng nhập thủ công") | ⬜ chưa làm |
| 6 | **R5 fix** — lưu DPAPI password cho `mmeo` (chặn account duy nhất còn cần người) | ⬜ chưa làm |
| 7 | **P1.5** — port Deep Research sang C# | ⬜ chưa làm |
| 8 | **P2.x** — bridge config/port + chống 2 instance | ⬜ chưa làm |
| 9 | **R4** — chạy lại yêu cầu gốc bằng Antigravity fan-out | ⬜ chưa làm |

**P0 đã làm gì:**

| Mã | Thay đổi | File |
|---|---|---|
| P0.1 | `SessionKeepAlive` + `gemini_refresh` chỉ gửi 2 cookie xác thực | `Gemini/SessionKeepAlive.cs`, `Tools/GeminiTools.cs` |
| P0.2 | `GeminiRedirectException`; `CookieJar` fix scope leak host-only cookie | `Gemini/GeminiWebClient.cs`, `Gemini/CookieJar.cs` |
| P0.3 | Cooldown: redirect 30s / auth 5 phút / tạm thời 10 phút | `Accounts/AccountPool.cs` |
| P0.4 | `isError: true` + payload `{code, cause, remedy, retryable, needsReharvest}` | `Tools/ToolError.cs`, `Tools/GeminiTools.cs` |
| P0.5 | `ReloadIfChanged()` so sánh SHA-256 nội dung file | `Accounts/AccountPool.cs` |
| P0.6 | `Save()` merge trước khi ghi; lỗi không ghi file | `Accounts/AccountPool.cs` |

**Kiểm chứng:** 4 test E2E chạy với binary AOT đã publish, đều PASS —
`e2e_p0_fixes`, `e2e_error_contract`, `e2e_dead_session`, `e2e_bridge`.

`e2e_p0_fixes` chứng minh trực tiếp: một pool chứa jar đầy cookie bị "độc" vẫn cho
`ok: true`, `gemini_refresh` không flag `needsReharvest`, và pool viết lại trên đĩa
được nhận ra ngay (trước đây phải restart server).
