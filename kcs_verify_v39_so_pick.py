# -*- coding: utf-8 -*-
"""
Kịch bản kiểm định KCS tự động cho App Scan v39 (Pick theo SO Chế độ A + Chặn cứng vượt trần +0,5 Kg mặc định).
"""

from __future__ import annotations

import http.server
import json
import re
import sys
import threading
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
    # 0. Sync apps_script_embed.js from Google_Apps_Script_Ket_Noi_Sheet.gs
    gs = (BASE / "Google_Apps_Script_Ket_Noi_Sheet.gs").read_text(encoding="utf-8")
    (BASE / "apps_script_embed.js").write_text(
        "window.APPS_SCRIPT_SOURCE = " + json.dumps(gs, ensure_ascii=False) + ";\n",
        encoding="utf-8",
    )

    # 1. Static UTF-8, Fail-Closed, and DOM ID parity check
    html = (BASE / "index.html").read_text(encoding="utf-8")
    appjs = (BASE / "app.js").read_text(encoding="utf-8")
    css = (BASE / "styles.css").read_text(encoding="utf-8")
    sw = (BASE / "sw.js").read_text(encoding="utf-8")

    for name, txt in [("index.html", html), ("app.js", appjs), ("styles.css", css), ("sw.js", sw)]:
        for tok in ["Ã¡", "Ã©", "Ã³", "áº", "Æ°", "\ufffd"]:
            assert tok not in txt, f"UTF-8 mojibake {tok} in {name}"
        assert not re.search(r"\?\?\s*100\b|\|\|\s*100\b", txt), f"Banned KCS fallback in {name}"

    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_ids = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", appjs))
    missing_ids = sorted(js_ids - html_ids)
    assert not missing_ids, f"Missing DOM IDs: {missing_ids}"
    assert "scan-ton-kho-v39" in sw and "scan-ton-kho-v39" in appjs and "app.js?v=39" in html
    print("[1/5] Static UTF-8, Fail-Closed & DOM ID audit PASS (0 missing IDs)")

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
    bc_174_4kg = calc_ean13("100116704000")
    bc_40_3kg = calc_ean13("101004003000")

    mock_plans = [
        {"customer": "Hạnh Phúc", "productCode": "6064010087", "targetKg": 10.0, "allowOverPct": None, "allowOverKg": None, "soNumber": "SO-HP-01", "productName": "Nạc vai heo", "deliverySlot": "2h-3h sáng"},
        {"customer": "Hạnh Phúc", "productCode": "6064010174", "targetKg": 4.0, "allowOverPct": None, "allowOverKg": None, "soNumber": "SO-HP-01", "productName": "Ba rọi heo", "deliverySlot": "2h-3h sáng"},
        {"customer": "WNS - RVS", "productCode": "6064010087", "targetKg": 16.0, "allowOverPct": None, "allowOverKg": 0.5, "soNumber": "SO-WNS-1", "productName": "Nạc vai heo", "deliverySlot": "6h sáng"},
        {"customer": "WNS - RVS", "productCode": "6064010087", "targetKg": 30.0, "allowOverPct": None, "allowOverKg": 0.5, "soNumber": "SO-WNS-2", "productName": "Nạc vai heo", "deliverySlot": "6h sáng"},
    ]

    page_errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 412, "height": 915})
            page = ctx.new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            # Build CSV for mock Ke_Hoach_Khach
            csv_lines = [
                '"Tên khách","Mã hàng (SKU)","Số ký đặt (Kg)","Cho vượt (%)","Cho vượt (Kg)","Mã SO","Tên hàng","Khung giờ giao"',
                '"Hạnh Phúc","6064010087","10","","","SO-HP-01","Nạc vai heo","2h-3h sáng"',
                '"Hạnh Phúc","6064010174","4","","","SO-HP-01","Ba rọi heo","2h-3h sáng"',
                '"WNS - RVS","6064010087","16","","0.5","SO-WNS-1","Nạc vai heo","6h sáng"',
                '"WNS - RVS","6064010087","30","","0.5","SO-WNS-2","Nạc vai heo","6h sáng"',
            ]
            csv_body = "\n".join(csv_lines)

            mock_server_records = []

            def handle_script_route(route):
                req = route.request
                if req.method == "POST":
                    try:
                        payload = json.loads(req.post_data or "{}")
                        if payload.get("action") == "sync_ops":
                            for op in payload.get("ops", []):
                                if op.get("type") == "add" and op.get("record"):
                                    mock_server_records.append(op["record"])
                    except Exception:
                        pass
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"ok": True, "records": list(mock_server_records), "customerPlans": mock_plans}, ensure_ascii=False),
                )

            page.route(
                "**/*docs.google.com/**",
                lambda route: route.fulfill(status=200, content_type="text/csv; charset=utf-8", body=csv_body),
            )
            page.route("**/*script.google.com/**", handle_script_route)

            page.goto(f"http://127.0.0.1:{port}/index.html", wait_until="networkidle")
            page.wait_for_timeout(450)

            badge = page.locator("#soPickerBadge").inner_text()
            assert "0/2" in badge, f"Expected 0/2 in badge, got: {badge}"
            print(f"[2/5] SO Pick Checklist loaded from CSV PASS (badge={badge})")

            page.evaluate("() => window.AppActions.selectSoCustomer('Hạnh Phúc')")
            page.wait_for_timeout(200)
            checklist_txt = page.locator("#soPickBody").inner_text()
            assert "6064010087" in checklist_txt and "10.500 Kg" in checklist_txt, f"Missing +0.5kg default cap: {checklist_txt}"
            assert "01167" in checklist_txt, f"Missing 01167 mapping for 6064010174: {checklist_txt}"
            print("[3/5] 10-digit <-> 5-digit mapping & default +0.5Kg limit display PASS")

            # Scan 5.000 kg -> SAVE (1)
            page.fill("#pdaProductInput", bc_87_5kg)
            page.press("#pdaProductInput", "Enter")
            page.wait_for_timeout(150)
            cnt1 = page.evaluate('() => JSON.parse(localStorage.getItem("scan_ton_records_v1") || "[]").length')
            assert cnt1 == 1, f"Expected 1 record saved, got {cnt1}"

            # Scan 5.400 kg -> total 10.400 <= 10.500 -> SAVE (2)
            page.fill("#pdaProductInput", bc_87_5400)
            page.press("#pdaProductInput", "Enter")
            page.wait_for_timeout(150)
            cnt2 = page.evaluate('() => JSON.parse(localStorage.getItem("scan_ton_records_v1") || "[]").length')
            assert cnt2 == 2, f"Expected 2 records saved (10.4 <= 10.5), got {cnt2}"

            # Scan 0.200 kg -> total 10.600 > 10.500 -> HARD BLOCK (count stays 2!)
            page.fill("#pdaProductInput", bc_87_200g)
            page.press("#pdaProductInput", "Enter")
            page.wait_for_timeout(150)
            cnt3 = page.evaluate('() => JSON.parse(localStorage.getItem("scan_ton_records_v1") || "[]").length')
            assert cnt3 == 2, f"HARD BLOCK FAILED! Over-cap bag saved (count={cnt3})"
            blk_vis = page.locator("#blockedScanBox").is_visible()
            blk_txt = page.locator("#blockedScanBox").inner_text()
            assert blk_vis and "CHẶN KHÔNG LƯU" in blk_txt and "WNS - RVS" in blk_txt, f"Blocked box missing: {blk_txt}"
            print("[4/5] Hard-block over-cap (+0.5Kg default) & 1-tap reassign suggestion PASS")

            # 1-tap reassign to WNS - RVS
            page.locator(".blocked-reassign-btn").first.click()
            page.wait_for_timeout(150)
            recs_after = page.evaluate('() => JSON.parse(localStorage.getItem("scan_ton_records_v1") || "[]")')
            assert len(recs_after) == 3 and recs_after[-1]["customerBarcode"] == "WNS - RVS", f"Reassign failed: {recs_after}"

            # Wrong SKU 10040 -> HARD BLOCK (count stays 3!)
            page.fill("#pdaProductInput", bc_40_3kg)
            page.press("#pdaProductInput", "Enter")
            page.wait_for_timeout(150)
            cnt4 = page.evaluate('() => JSON.parse(localStorage.getItem("scan_ton_records_v1") || "[]").length')
            assert cnt4 == 3, f"Wrong SKU hard-block failed! count={cnt4}"
            assert "SAI MÃ HÀNG" in page.locator("#blockedScanBox").inner_text()

            # Non-matching suffix SKU 01167 (6064010174) -> SAVE (4) & Complete Hanh Phuc!
            page.fill("#pdaProductInput", bc_174_4kg)
            page.press("#pdaProductInput", "Enter")
            page.wait_for_timeout(150)
            cnt5 = page.evaluate('() => JSON.parse(localStorage.getItem("scan_ton_records_v1") || "[]").length')
            assert cnt5 == 4, f"01167 <-> 6064010174 match failed! count={cnt5}"
            assert page.locator("#soPickCompleteBanner").is_visible(), "Hanh Phuc should be 100% complete!"

            # Switch to WNS - RVS & verify merged 46.000 kg (16 + 30) and 0.200 kg reassigned!
            page.evaluate("() => window.AppActions.selectSoCustomer('WNS - RVS')")
            page.wait_for_timeout(150)
            wns_txt = page.locator("#soPickBody").inner_text()
            assert "46.000" in wns_txt and "0.200" in wns_txt, f"WNS 16+30=46kg merge failed: {wns_txt}"

            assert not page_errors, f"Page JS errors: {page_errors}"
            browser.close()
    finally:
        srv.shutdown()

    print("[5/5] Wrong SKU block, 01167<->6064010174 match, 100% complete banner, WNS 16+30=46kg merge, 0 JS errors -> ALL PASS!")
    print("\n[KCS PASS] TOAN BO KIEM DINH APP SCAN v39 DAT 100%!")


if __name__ == "__main__":
    main()
