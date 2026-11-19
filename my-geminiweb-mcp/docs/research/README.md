# Deep Research — vì sao Gemini Web MCP chết session và gọi song song 4 Gemini thất bại

Ngày: **2026-11-19** · Lane nghiên cứu: **Antigravity CLI** (`agy`, 6 nhánh song song) + probe cục bộ.

Thư mục này là toàn bộ hồ sơ nghiên cứu cho sự cố lần 2026-11-19, được gom về từ
`D:\Class\ITSS 2\.work` sau khi điều tra xong.

---

## Đọc theo thứ tự nào

| # | File | Nội dung | Độ dài |
|---|---|---|---|
| 1 | [`INCIDENT-2026-11-19.md`](INCIDENT-2026-11-19.md) | Báo cáo sự cố gốc: 4 account chết đồng loạt, `gemini_chat` báo lỗi mù, pool không reload | 8 KB |
| 2 | [`SYNTHESIS.md`](SYNTHESIS.md) | **Tổng hợp cuối cùng**: 8 kết luận, chuỗi nhân quả, 6 giả thuyết đã bị bác bỏ, kế hoạch P0→P2 | 19 KB |
| 3 | [`FACTS.md`](FACTS.md) | Facts verbatim trích từ source + output thô của probe (đất nền cho cả 6 nhánh) | 21 KB |
| 4 | [`R1`](R1-session-lifetime.md) … [`R6`](R6-robustness.md) | 6 báo cáo nghiên cứu chi tiết, mỗi cái có URL nguồn đã mở thật | 14–31 KB |

**Nếu chỉ đọc một file:** đọc `SYNTHESIS.md`.

---

## 8 kết luận chính

| # | Kết luận |
|---|---|
| 1 | **Cả 4 account tự phục hồi session được, không cần đăng nhập thủ công.** Đo thật: xoá `1PSID`+`1PSIDTS` trong profile Chrome riêng → Google tự cấp lại → `AVAILABLE` 4/4 |
| 2 | **Nguyên nhân gốc của 302 là keep-alive gửi FULL JAR** → `302 → accounts.google.com/CookieMismatch`. Đo thật |
| 3 | **302 KHÔNG phá session** — request 2-cookie ngay sau vẫn 200. Nó là *gating*, không phải *revocation* |
| 4 | **C# MCP server không reload pool từ đĩa, và ghi đè ngược file** bằng state RAM cũ (lost update) |
| 5 | **60 phút cooldown sau 1 lỗi auth là quá dài** — 302 tự hết trong ~5 phút |
| 6 | **`"An error occurred invoking 'gemini_chat'."` là hành vi của MCP C# SDK** — SDK nuốt `exception.Message` nếu exception không kế thừa `McpException` |
| 7 | **Với "4 Gemini đánh giá tài liệu", dùng Antigravity chứ không dùng Gemini Web.** Gemini Web hợp cho 1 account = 1 hội thoại |
| 8 | **Deep Research của Gemini Web chưa có trong bản C#.** Muốn có thì port từ orchestrator Python (đã archive) |

---

## Bản đồ 6 nhánh nghiên cứu

| File | Chủ đề | Kết luận chính |
|---|---|---|
| [`R1`](R1-session-lifetime.md) | Vòng đời cookie Google, `RotateCookies`, `CookieMismatch` | Chỉ gửi **2 cookie**; `CookieMismatch` là gating không phải revocation |
| [`R2`](R2-pool-sync.md) | Split-brain 2 pool, race, reload | `FileSystemWatcher` **sai** (miss atomic rename) → dùng **JIT reload theo mtime**; ghi file bằng atomic replace |
| [`R3`](R3-error-contract.md) | Lỗi MCP phải báo thế nào | `isError: true` + payload có cấu trúc; SDK nuốt message |
| [`R4`](R4-parallel-fanout.md) | Fan-out 4 Gemini | **Antigravity**, không phải Gemini Web; 4 reviewer tách vai trò |
| [`R5`](R5-session-architecture.md) | Kiến trúc giữ session sống | Profile Chrome riêng + CDP là tốt nhất; headless/Selenium bị Google chặn |
| [`R6`](R6-robustness.md) | 302 mystery, retry, circuit breaker | Bảng 6 giả thuyết + thí nghiệm xác nhận từng cái |

---

## `raw/` — dữ liệu thô

| Đường dẫn | Nội dung |
|---|---|
| `raw/launch.py` | Launcher `agy`: truyền prompt nhiều dòng qua argv (PowerShell 5.1 làm vỡ nếu gọi trực tiếp) |
| `raw/prompts/R1..R6.txt` | 6 brief đã gửi cho `agy` |
| `raw/prompts/R1_run.txt` | Bản chạy lại của R1 |
| `raw/outputs/R1..R6.out.txt` | Output thô của `agy` (phần tóm tắt agent in ra, không phải báo cáo) |

Chạy lại một nhánh:

```powershell
python docs\research\raw\launch.py R1 gemini-3.8-flash-high high
```

---

## ⚠️ Về thông tin nhạy cảm

Các tài liệu này **đã được redact** trước khi đưa vào repo:

- Mọi `__Secure-1PSIDTS` / `__Secure-1PSID` / `SAPISID` thật đã thay bằng `<REDACTED>`.
- File `live_kimperiod0126.json` (export 33 cookie sống) **không** được copy — nó là credential.

Ngoại lệ duy nhất: `sidts-DECEASEDDEADBEEF000000` — đây là giá trị giả dùng để *phá* một account trong
thí nghiệm lost-update, không phải credential.

Quét lại trước khi commit:

```powershell
python .work\scan_secrets.py my-geminiweb-mcp\docs\research
```

---

## Trạng thái triển khai

Xem [`SYNTHESIS.md` §8](SYNTHESIS.md) (đề xuất thứ tự thực thi P0 → P2) và mục
`4b` trong [`INCIDENT-2026-11-19.md`](INCIDENT-2026-11-19.md) (trạng thái hạ tầng tại thời điểm dừng).
