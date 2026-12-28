# -*- coding: utf-8 -*-
"""
Kịch bản kiểm định KCS tự động cho App Scan v40:
Mô phỏng 2 MÁY QUÉT SONG SONG (Anh Minh & Chị Lan) trên 2 phiên trình duyệt độc lập
để chứng minh:
1. 1 người chỉ được chia 1 đơn tại 1 thời điểm (chưa xong / chưa trả đơn -> chặn nhận đơn khác).
2. Đơn đang có người chia -> người khác nhìn thấy ổ khóa và bị CHẶN CỨNG không chọn được & không lưu túi được.
3. 2 người chia 2 đơn khác nhau song song bình thường, không chồng chéo.
4. Chia xong 100% hoặc bấm 'Trả đơn' -> tự động mở khóa để nhận đơn mới.
5. Vẫn giữ nguyên 100% tính năng chặn vượt trần (+0,5 Kg mặc định) & khớp mã 10 số <-> 5 số.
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

    # 1. Static check
    html = (BASE / "index.html").read_text(encoding="utf-8")
    appjs = (BASE / "app.js").read_text(encoding="utf-8")
    css = (BASE / "styles.css").read_text(encoding="utf-8")
    sw = (BASE / "sw.js").read_text(encoding="utf-8")
    for name, txt in [("index.html", html), ("app.js", appjs), ("styles.css", css), ("sw.js", sw), ("gs", gs)]:
        for tok in ["Ã¡", "Ã©", "Ã³", "áº", "Æ°", "\ufffd"]:
            assert tok not in txt, f"UTF-8 mojibake {tok} in {name}"
        assert not re.search(r"\?\?\s*100\b|\|\|\s*100\b", txt), f"Banned KCS fallback in {name}"

    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_ids = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", appjs))
    missing_ids = sorted(js_ids - html_ids)
    assert not missing_ids, f"Missing DOM IDs: {missing_ids}"
    assert "scan-ton-kho-v40" in sw and "scan-ton-kho-v40" in appjs and "app.js?v=40" in html
    assert "v16_order_lock" in gs and "Khoa_Chia_Don" in gs
    print("[1/6] Static UTF-8, Fail-Closed, DOM ID & v40/v16 audit PASS")

    # 2. Local static server
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(BASE), **kw)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    bc_87_5kg = calc_ean13("101008705000")
    bc_87_5400 = calc_ean13("101008705400")
    bc_87_200g = calc_ean13("101008700200")
    bc_54_6kg = calc_ean13("101005406000")

    csv_body = "\n".join([
        '"Tên khách","Mã hàng (SKU)","Số ký đặt (Kg)","Cho vượt (%)","Cho vượt (Kg)","Mã SO","Tên hàng","Khung giờ giao"',
        '"Hạnh Phúc","6064010087","10","","","SO-HP-01","Nạc vai heo","2h-3h sáng"',
        '"WNS - RVS","6064010054","20","","0.5","SO-WNS-1","Nạc đùi heo","6h sáng"',
    ])
    mock_plans = [
        {"customer": "Hạnh Phúc", "productCode": "6064010087", "targetKg": 10.0, "allowOverPct": None, "allowOverKg": None, "soNumber": "SO-HP-01", "productName": "Nạc vai heo", "deliverySlot": "2h-3h sáng"},
        {"customer": "WNS - RVS", "productCode": "6064010054", "targetKg": 20.0, "allowOverPct": None, "allowOverKg": 0.5, "soNumber": "SO-WNS-1", "productName": "Nạc đùi heo", "deliverySlot": "6h sáng"},
    ]

    # Shared atomic mock server state (shared between Anh Minh & Chi Lan!)
    server_records = []
    server_locks = []  # [{customer, pickerName, deviceId, claimedAt, updatedAtMs}]

    def handle_script(route):
        req = route.request
        parsed_u = urllib.parse.urlparse(req.url)
        qs = urllib.parse.parse_qs(parsed_u.query)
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
        if act == "claim_order":
            cust = str(payload.get("customer") or "").strip()
            picker = str(payload.get("pickerName") or "NV").strip()
            dev = str(payload.get("deviceId") or "").strip()
            cn = cust.lower()
            for lk in server_locks:
                if lk["deviceId"] == dev and lk["customer"].lower() != cn:
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ok": False, "reason": "already_holding_other", "holdingCustomer": lk["customer"],
                        "orderLocks": list(server_locks), "error": f"Bạn đang giữ đơn {lk['customer']}!"
                    }, ensure_ascii=False))
                    return
            for lk in server_locks:
                if lk["customer"].lower() == cn and lk["deviceId"] != dev:
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({
                        "ok": False, "reason": "locked_by_other", "lockedBy": lk["pickerName"],
                        "orderLocks": list(server_locks), "error": f"Đơn {cust} đang được chia bởi {lk['pickerName']}!"
                    }, ensure_ascii=False))
                    return
            server_locks[:] = [lk for lk in server_locks if not (lk["customer"].lower() == cn and lk["deviceId"] == dev)]
            server_locks.append({"customer": cust, "pickerName": picker, "deviceId": dev, "claimedAt": "28/12/2026 15:00:00", "updatedAtMs": int(time.time() * 1000)})
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "orderLocks": list(server_locks)}, ensure_ascii=False))
            return

        if act in ("release_order", "force_release_order"):
            cust = str(payload.get("customer") or "").strip().lower()
            dev = str(payload.get("deviceId") or "").strip()
            force_all = (act == "force_release_order")
            server_locks[:] = [
                lk for lk in server_locks
                if not ((not cust or lk["customer"].lower() == cust) and (force_all or lk["deviceId"] == dev))
            ]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "orderLocks": list(server_locks)}, ensure_ascii=False))
            return

        if act == "heartbeat_lock":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "orderLocks": list(server_locks)}, ensure_ascii=False))
            return

        if act == "sync_ops":
            for op in payload.get("ops", []):
                if op.get("type") == "add" and op.get("record"):
                    server_records.append(op["record"])
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True, "records": list(server_records), "orderLocks": list(server_locks)}, ensure_ascii=False))
            return

        route.fulfill(status=200, content_type="application/json", body=json.dumps({"ok": True}, ensure_ascii=False))

    page_errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            # Device 1: Anh Minh
            ctx_minh = browser.new_context(viewport={"width": 412, "height": 915}, service_workers="block")
            ctx_minh.route("**/*docs.google.com/**", lambda r: r.fulfill(status=200, content_type="text/csv; charset=utf-8", body=csv_body))
            ctx_minh.route("**/*script.google.com/**", handle_script)
            page_minh = ctx_minh.new_page()
            page_minh.on("pageerror", lambda err: page_errors.append("Minh: " + str(err)))

            # Device 2: Chi Lan
            ctx_lan = browser.new_context(viewport={"width": 412, "height": 915}, service_workers="block")
            ctx_lan.route("**/*docs.google.com/**", lambda r: r.fulfill(status=200, content_type="text/csv; charset=utf-8", body=csv_body))
            ctx_lan.route("**/*script.google.com/**", handle_script)
            page_lan = ctx_lan.new_page()
            page_lan.on("pageerror", lambda err: page_errors.append("Lan: " + str(err)))

            page_minh.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
            page_minh.evaluate('() => { localStorage.setItem("scan_ton_picker_name_v1", "Anh Minh"); localStorage.setItem("scan_ton_device_id_v1", "dev_minh"); }')
            page_minh.reload(wait_until="networkidle")
            page_minh.wait_for_timeout(350)

            page_lan.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
            page_lan.evaluate('() => { localStorage.setItem("scan_ton_picker_name_v1", "Chị Lan"); localStorage.setItem("scan_ton_device_id_v1", "dev_lan"); }')
            page_lan.reload(wait_until="networkidle")
            page_lan.wait_for_timeout(350)

            # Test A: Anh Minh claims Hanh Phuc -> OK
            page_minh.evaluate("() => window.AppActions.selectSoCustomer('Hạnh Phúc')")
            page_minh.wait_for_timeout(250)
            assert "Đang giữ: Hạnh Phúc" in page_minh.locator("#myLockBadge").inner_text()
            print("[2/6] Anh Minh nhan don Hanh Phuc -> khoa thanh cong PASS")

            # Test B: Anh Minh tries to also claim WNS - RVS while holding Hanh Phuc -> MUST BLOCK!
            page_minh.evaluate("() => window.AppActions.selectSoCustomer('WNS - RVS')")
            page_minh.wait_for_timeout(200)
            assert page_minh.locator("#customerBarcodeInput").input_value() == "Hạnh Phúc", "Minh phai bi chan khong doi sang WNS!"
            assert "Đang giữ: Hạnh Phúc" in page_minh.locator("#myLockBadge").inner_text()
            print("[3/6] Luat 1 nguoi chi chia 1 don (chan Anh Minh nhay sang WNS - RVS) PASS")

            # Test C: Chi Lan refreshes locks -> sees Hanh Phuc locked by Anh Minh -> tries to click & scan -> BLOCKED!
            page_lan.click("#btnRefreshSoPlans")
            page_lan.wait_for_timeout(300)
            lan_list_txt = page_lan.locator("#soPickBody").inner_text()
            assert "Đang chia bởi: Anh Minh" in lan_list_txt, f"Lan phai thay khoa cua Anh Minh: {lan_list_txt}"
            page_lan.evaluate("() => window.AppActions.selectSoCustomer('Hạnh Phúc')")
            page_lan.wait_for_timeout(200)
            assert page_lan.locator("#customerBarcodeInput").input_value() == "", "Lan khong duoc chon don cua Anh Minh!"

            # Even if Lan manually forces input to Hanh Phuc and scans a bag -> HARD BLOCKED!
            page_lan.fill("#customerBarcodeInput", "Hạnh Phúc")
            page_lan.wait_for_timeout(100)
            page_lan.fill("#pdaProductInput", bc_87_5kg)
            page_lan.press("#pdaProductInput", "Enter")
            page_lan.wait_for_timeout(200)
            assert len(server_records) == 0, f"Lan khong duoc luu tui vao don dang bi khoa! records={len(server_records)}"
            assert "ĐƠN ĐANG CÓ NGƯỜI KHÁC CHIA" in page_lan.locator("#blockedScanBox").inner_text()
            print("[4/6] Luat ngan chong cheo (Chi Lan thay o khoa & bi chan cung khong chon/khong luu) PASS")

            # Test D: Chi Lan claims WNS - RVS (free!) -> OK & scans 6.000 kg -> SAVED!
            page_lan.evaluate("() => window.AppActions.selectSoCustomer('WNS - RVS')")
            page_lan.wait_for_timeout(250)
            assert "Đang giữ: WNS - RVS" in page_lan.locator("#myLockBadge").inner_text()
            page_lan.fill("#pdaProductInput", bc_54_6kg)
            page_lan.press("#pdaProductInput", "Enter")
            page_lan.wait_for_timeout(250)
            assert len(server_records) == 1 and server_records[0]["customerBarcode"] == "WNS - RVS"
            print("[5/6] 2 nguoi chia song song 2 don khac nhau (Minh=Hanh Phuc, Lan=WNS-RVS) PASS")

            # Test E: Anh Minh scans 5.0 + 5.4 = 10.4 kg (<= 10.5 default cap) -> AUTO-RELEASES LOCK!
            page_minh.fill("#pdaProductInput", bc_87_5kg)
            page_minh.press("#pdaProductInput", "Enter")
            page_minh.wait_for_timeout(200)
            page_minh.fill("#pdaProductInput", bc_87_5400)
            page_minh.press("#pdaProductInput", "Enter")
            page_minh.wait_for_timeout(300)
            assert "Sẵn sàng nhận đơn" in page_minh.locator("#myLockBadge").inner_text(), "Chia du 100% phai tu dong mo khoa!"
            # Also verify over-cap still hard-blocked: 10.4 + 0.2 = 10.6 > 10.5
            page_minh.fill("#pdaProductInput", bc_87_200g)
            page_minh.press("#pdaProductInput", "Enter")
            page_minh.wait_for_timeout(200)
            assert len(server_records) == 3, f"Tui vuot +0.5kg phai bi chan! records={len(server_records)}"

            # Test F: Chi Lan clicks 'Tra don' -> releases WNS - RVS -> Anh Minh can now claim WNS - RVS!
            page_lan.on("dialog", lambda d: d.accept())
            page_lan.click("#btnReleaseMyOrder")
            page_lan.wait_for_timeout(250)
            assert "Sẵn sàng nhận đơn" in page_lan.locator("#myLockBadge").inner_text()
            page_minh.click("#btnRefreshSoPlans")
            page_minh.wait_for_timeout(250)
            page_minh.evaluate("() => window.AppActions.selectSoCustomer('WNS - RVS')")
            page_minh.wait_for_timeout(250)
            assert "Đang giữ: WNS - RVS" in page_minh.locator("#myLockBadge").inner_text()

            assert not page_errors, f"Page JS errors: {page_errors}"
            browser.close()
    finally:
        srv.shutdown()

    print("[6/6] Tu dong mo khoa khi du 100%, chan vuot tran +0.5Kg, nut Tra don -> chuyen nguoi khac nhan -> 0 loi -> ALL PASS!")
    print("\n[KCS PASS] TOAN BO KIEM DINH KHOA 1 NGUOI 1 DON (v40) DAT 100%!")


if __name__ == "__main__":
    main()
