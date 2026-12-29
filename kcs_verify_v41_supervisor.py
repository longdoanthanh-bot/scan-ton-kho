# -*- coding: utf-8 -*-
"""
Kịch bản kiểm định KCS tự động cho App Scan v41 (Phân quyền Tổ trưởng 2 lớp + Apps Script v17).
Dùng mã kiểm thử giả lập trong bộ test (tuyệt đối không lưu mật khẩu thật trong mã nguồn công khai).
Kiểm tra:
1. Sạch UTF-8, Fail-Closed, 0 ID DOM thiếu, không lộ mật khẩu thật trong mã nguồn.
2. Nhân viên thường (Chị Lan):
   - KHÔNG thấy nút '🔑 Mở khóa' trên đơn của Anh Minh (chỉ thấy '🔒 Đang khóa').
   - KHÔNG sửa/xóa được dòng quét của Anh Minh (ẩn nút Sửa/Xóa, hiện nhãn '🔒 Anh Minh').
   - KHÔNG xóa trắng được phiên làm mới (bấm vào bị chặn và bật hộp yêu cầu mật khẩu Tổ trưởng).
3. Đăng nhập sai mật khẩu Tổ trưởng -> BỊ TỪ CHỐI.
4. Đăng nhập đúng mật khẩu Tổ trưởng -> Bật huy hiệu '👑 TỔ TRƯỞNG':
   - Thấy và bấm được nút '🔑 Mở khóa' mở đơn của Anh Minh (máy chủ kiểm tra đúng mật khẩu).
   - Thấy và bấm được Sửa/Xóa dòng quét của Anh Minh.
   - Bấm được nút Xóa trắng phiên làm mới.
"""

from __future__ import annotations

import http.server
import json
import re
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parent
MOCK_SUP_PIN = "TEST_PIN_9999"


def calc_ean13(first12: str) -> str:
    total = sum((int(d) if i % 2 == 0 else int(d) * 3) for i, d in enumerate(first12))
    return first12 + str((10 - (total % 10)) % 10)


def main() -> None:
    # 0. Sync apps_script_embed.js
    gs = (BASE / "Google_Apps_Script_Ket_Noi_Sheet.gs").read_text(encoding="utf-8")
    (BASE / "apps_script_embed.js").write_text(
        "window.APPS_SCRIPT_SOURCE = " + json.dumps(gs, ensure_ascii=False) + ";\n",
        encoding="utf-8",
    )

    # 1. Static check (UTF-8, Fail-Closed, DOM IDs, zero password leak)
    html = (BASE / "index.html").read_text(encoding="utf-8")
    appjs = (BASE / "app.js").read_text(encoding="utf-8")
    css = (BASE / "styles.css").read_text(encoding="utf-8")
    sw = (BASE / "sw.js").read_text(encoding="utf-8")
    emb = (BASE / "apps_script_embed.js").read_text(encoding="utf-8")

    for name, txt in [("index.html", html), ("app.js", appjs), ("styles.css", css), ("sw.js", sw), ("gs", gs), ("emb", emb)]:
        for tok in ["Ã¡", "Ã©", "Ã³", "áº", "Æ°", "\ufffd"]:
            assert tok not in txt, f"UTF-8 mojibake {tok} in {name}"
        assert not re.search(r"\?\?\s*100\b|\|\|\s*100\b", txt), f"Banned KCS fallback in {name}"
        assert "Cpg@" not in txt, f"LEAKED PASSWORD PATTERN in {name}!"

    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_ids = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", appjs))
    missing_ids = sorted(js_ids - html_ids)
    assert not missing_ids, f"Missing DOM IDs: {missing_ids}"
    assert "scan-ton-kho-v41" in sw and "scan-ton-kho-v41" in appjs and "app.js?v=41" in html
    assert "v17_supervisor_auth" in gs and "Cau_Hinh_Quyen" in gs
    print("[1/6] Static UTF-8, Fail-Closed, DOM ID & Zero-Secret-Leak audit PASS")

    # 2. Local server
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(BASE), **kw)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    bc_87_5kg = calc_ean13("101008705000")
    csv_body = "\n".join([
        '"Tên khách","Mã hàng (SKU)","Số ký đặt (Kg)","Cho vượt (%)","Cho vượt (Kg)","Mã SO","Tên hàng","Khung giờ giao"',
        '"Hạnh Phúc","6064010087","10","","","SO-HP-01","Nạc vai heo","2h-3h sáng"',
    ])
    mock_plans = [
        {"customer": "Hạnh Phúc", "productCode": "6064010087", "targetKg": 10.0, "allowOverPct": None, "allowOverKg": None, "soNumber": "SO-HP-01", "productName": "Nạc vai heo", "deliverySlot": "2h-3h sáng"},
    ]

    server_records = []
    server_locks = []

    def is_sup(payload):
        return str(payload.get("supervisorPin") or "").strip() == MOCK_SUP_PIN

    def handle_script(route):
        req = route.request
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(req.url).query)
        if req.method == "GET":
            act = (qs.get("action") or ["pull"])[0]
            if act == "get_locks":
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "orderLocks": list(server_locks)}, ensure_ascii=False))
                return
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"ok": True, "records": list(server_records), "customerPlans": mock_plans, "orderLocks": list(server_locks)}, ensure_ascii=False),
            )
            return

        payload = json.loads(req.post_data or "{}")
        act = payload.get("action")
        if act == "verify_supervisor":
            if is_sup(payload):
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "message": "OK"}, ensure_ascii=False))
            else:
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": False, "reason": "invalid_pin", "error": "Mật khẩu Tổ trưởng không đúng!"}, ensure_ascii=False))
            return

        if act == "claim_order":
            cust = str(payload.get("customer") or "").strip()
            picker = str(payload.get("pickerName") or "NV").strip()
            dev = str(payload.get("deviceId") or "").strip()
            server_locks[:] = [lk for lk in server_locks if not (lk["customer"].lower() == cust.lower() and lk["deviceId"] == dev)]
            server_locks.append({"customer": cust, "pickerName": picker, "deviceId": dev, "claimedAt": "29/12/2026 12:00:00", "updatedAtMs": int(time.time() * 1000)})
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "orderLocks": list(server_locks)}, ensure_ascii=False))
            return

        if act == "force_release_order":
            if not is_sup(payload):
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": False, "reason": "unauthorized", "error": "Chỉ Tổ trưởng mới được mở khóa!"}, ensure_ascii=False))
                return
            cust = str(payload.get("customer") or "").strip().lower()
            server_locks[:] = [lk for lk in server_locks if lk["customer"].lower() != cust]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "orderLocks": list(server_locks)}, ensure_ascii=False))
            return

        if act == "sync_ops":
            ops = payload.get("ops", [])
            sup = is_sup(payload)
            if any(op.get("type") == "clear_all" for op in ops) and not sup:
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": False, "reason": "unauthorized", "error": "Chỉ Tổ trưởng mới được xóa phiên!"}, ensure_ascii=False))
                return
            for op in ops:
                t = op.get("type")
                if t == "clear_all":
                    server_records.clear()
                elif t == "add" and op.get("record"):
                    server_records.append(op["record"])
                elif t == "delete":
                    rid = op.get("id")
                    server_records[:] = [r for r in server_records if r.get("id") != rid]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "records": list(server_records), "orderLocks": list(server_locks)}, ensure_ascii=False))
            return

        route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "orderLocks": list(server_locks)}, ensure_ascii=False))

    page_errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # Device 1: Anh Minh (claims Hanh Phuc and scans 1 bag)
            ctx_minh = browser.new_context(viewport={"width": 412, "height": 915}, service_workers="block")
            ctx_minh.route("**/*docs.google.com/**", lambda r: r.fulfill(status=200, content_type="text/csv; charset=utf-8", body=csv_body))
            ctx_minh.route("**/*script.google.com/**", handle_script)
            page_minh = ctx_minh.new_page()
            page_minh.on("pageerror", lambda err: page_errors.append("Minh: " + str(err)))
            page_minh.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
            page_minh.evaluate('() => { localStorage.setItem("scan_ton_picker_name_v1", "Anh Minh"); localStorage.setItem("scan_ton_device_id_v1", "dev_minh"); }')
            page_minh.reload(wait_until="networkidle")
            page_minh.wait_for_timeout(300)
            page_minh.evaluate("() => window.AppActions.selectSoCustomer('Hạnh Phúc')")
            page_minh.wait_for_timeout(200)
            page_minh.fill("#pdaProductInput", bc_87_5kg)
            page_minh.press("#pdaProductInput", "Enter")
            page_minh.wait_for_timeout(300)
            assert len(server_records) == 1

            # Device 2: Chi Lan (normal staff first -> then Supervisor!)
            ctx_lan = browser.new_context(viewport={"width": 412, "height": 915}, service_workers="block")
            ctx_lan.route("**/*docs.google.com/**", lambda r: r.fulfill(status=200, content_type="text/csv; charset=utf-8", body=csv_body))
            ctx_lan.route("**/*script.google.com/**", handle_script)
            page_lan = ctx_lan.new_page()
            page_lan.on("pageerror", lambda err: page_errors.append("Lan: " + str(err)))
            page_lan.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
            page_lan.evaluate('() => { localStorage.setItem("scan_ton_picker_name_v1", "Chị Lan"); localStorage.setItem("scan_ton_device_id_v1", "dev_lan"); }')
            page_lan.reload(wait_until="networkidle")
            page_lan.wait_for_timeout(450)

            # [2/6] Normal staff: NO unlock button on Minh's locked order!
            pick_html = page_lan.locator("#soPickBody").inner_html()
            assert "Đang chia bởi: Anh Minh" in pick_html and "Mở khóa" not in pick_html, f"Nhan vien thuong KHONG duoc thay nut Mo khoa: {pick_html}"
            print("[2/6] Nhan vien thuong bi an nut Mo khoa don nguoi khac PASS")

            # [3/6] Normal staff in History tab: NO edit/delete on Minh's scan + Clear session opens Supervisor modal!
            page_lan.click('button[data-tab="tabHistory"]')
            page_lan.wait_for_timeout(200)
            hist_html = page_lan.locator("#fullScansList").inner_html()
            assert "🔒 Anh Minh" in hist_html and "✏️ Sửa" not in hist_html, f"Nhan vien thuong KHONG duoc sua/xoa dong cua Minh: {hist_html}"
            page_lan.click("#btnClearSession")
            page_lan.wait_for_timeout(200)
            assert page_lan.locator("#supervisorModal").evaluate("el => el.classList.contains('open')"), "Bam Xoa phien phai bat hop thoai dang nhap To truong!"
            assert len(server_records) == 1, "Nhan vien thuong khong duoc xoa phien!"
            print("[3/6] Nhan vien thuong bi chan Sua/Xoa dong nguoi khac & chan Xoa trang phien PASS")

            # [4/6] Wrong Supervisor PIN -> rejected!
            page_lan.fill("#supervisorPinInput", "WRONG_123")
            page_lan.click("#btnConfirmSupervisorLogin")
            page_lan.wait_for_timeout(250)
            assert "không đúng" in page_lan.locator("#supervisorModalErr").inner_text().lower()
            print("[4/6] Nhap sai mat khau To truong bi tu choi PASS")

            # [5/6] Correct Supervisor PIN -> unlocks all 3 privileges!
            page_lan.fill("#supervisorPinInput", MOCK_SUP_PIN)
            page_lan.click("#btnConfirmSupervisorLogin")
            page_lan.wait_for_timeout(300)
            assert "TỔ TRƯỞNG" in page_lan.locator("#btnSupervisorMode").inner_text()
            hist_html_sup = page_lan.locator("#fullScansList").inner_html()
            assert "✏️ Sửa" in hist_html_sup, "To truong phai thay nut Sua/Xoa dong cua Minh!"

            # Switch back to Scan tab -> Supervisor sees '🔑 Mở khóa' and unlocks Hanh Phuc!
            page_lan.click('button[data-tab="tabScan"]')
            page_lan.wait_for_timeout(200)
            assert "Mở khóa" in page_lan.locator("#soPickBody").inner_text()
            page_lan.on("dialog", lambda d: d.accept())
            page_lan.locator(".so-force-unlock-btn").first.click()
            page_lan.wait_for_timeout(300)
            assert len(server_locks) == 0, f"To truong mo khoa phai xoa khoa tren may chu: {server_locks}"
            print("[5/6] To truong dang nhap thanh cong -> Mo khoa don Minh & thay nut Sua/Xoa PASS")

            # [6/6] Supervisor clears session -> succeeds!
            page_lan.click('button[data-tab="tabHistory"]')
            page_lan.wait_for_timeout(150)
            page_lan.click("#btnClearSession")
            page_lan.wait_for_timeout(300)
            assert len(server_records) == 0, f"To truong xoa trang phien phai ve 0: {server_records}"

            assert not page_errors, f"Page JS errors: {page_errors}"
            browser.close()
    finally:
        srv.shutdown()

    print("[6/6] To truong xoa trang phien thanh cong, 0 loi JS -> ALL PASS!")
    print("\n[KCS PASS] TOAN BO KIEM DINH PHAN QUYEN TO TRUONG (v41 + v17) DAT 100%!")


if __name__ == "__main__":
    main()
