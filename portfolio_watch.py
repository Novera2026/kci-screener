"""
📒 KCI Theo dõi danh mục của anh — cảnh báo THEO QUY TẮC anh đặt, không phải khuyến nghị mua bán.

Tác vụ Claude theo lịch chép các dòng của tab 'Danh mục của anh' (Google Sheet) vào portfolio_input.json, chạy file này,
rồi ghi cột B và I–O trở lại sheet từ portfolio_export.json. Cả hai file là DỮ LIỆU CÁ NHÂN → .gitignore (repo công khai).

Mỗi lần chạy:
  1. Đọc input, kiểm từng ô (số kiểu Việt '180.000' / '180,000', ô trống, mã sai, trùng dòng, tối đa 50 dòng).
     Dòng trống A–H (có số dòng) → 'cleared_rows': tác vụ xóa ô bot (B, I–O) cũ của dòng đó.
  2. Phiên gần nhất theo chỉ số KOSPI (Naver). Giá phiên MỚI cho mọi mã (screener.fetch_many, giá realtime — không
     cache); không có giá realtime thì lấy nến ngày nếu đúng ngày phiên.
  3. Xu hướng từ nến ngày (growth.fetch_daily): giá so với MA50 / MA200, cách đỉnh 52 tuần, giai đoạn (growth.stage_of).
  4. Công bố DART (daily_pick.company_disclosures + dart_hard) và tin rủi ro (daily_pick.severe_news) trong 30 ngày.
     Cổ phiếu ưu đãi (005935) kiểm theo cổ phiếu thường cùng gốc (005930); mã ngoài danh mục cổ phiếu (ETF…) bỏ qua.
  5. Giá trị hợp lý KCI đúng quy trình trang 🧮 (screen.analyze_one + bộ đối thủ peers.peer_rows_batch, như
     screen.deep_stage) — cổng số giữ nguyên, không tự định giá lại. Trần 150 lượt DART / lượt chạy, 20 phút.
  6. Cảnh báo: 🔴 giá ≤ mức cắt lỗ · công bố / tin rủi ro cứng 30 ngày; 🟡 cách mức cắt lỗ ≤ 3% · giá > GTHL KCI ·
     giá < MA50 / MA200 · lỗ ≥ 10% mà chưa đặt mức cắt lỗ; 🟢 giá ≥ mục tiêu · công bố DART tích cực hôm nay;
     ℹ️ độ tin cậy Thấp / KCI không công bố GTHL / cảnh báo dữ liệu / ô nhập lệch xa giá.
     Ngưỡng % so trên đúng số hiện ở ô (1 chữ số thập phân).

Chạy:
    python portfolio_watch.py                       # đọc portfolio_input.json, ghi portfolio_export.json
    python portfolio_watch.py --input a.json --export b.json
    python portfolio_watch.py --dry-run             # in tóm tắt, KHÔNG ghi gì
Mã thoát: 0 = xong (danh mục trống → export rows=[] + cleared_rows, không gọi mạng) · 1 = lỗi không mong đợi (đã che
khóa) · 2 = lượt chạy hỏng (không đọc được input, không có chỉ số KOSPI, ≥ 3 mã mà > 50% không có giá phiên, < 3 mã mà
không mã nào có giá và mã đối chứng cũng không) — không ghi gì.
Export của lần trước bị xóa ngay đầu lượt chạy (trừ --dry-run): thoát khác 0 thì không có export cũ để đọc nhầm.
"""
from __future__ import annotations

import argparse
import concurrent.futures as _cf
import datetime as _dt
import json
import math
import os
import re
import sys
import threading
import time
from typing import Optional

import bot_hunt as BH
import daily_pick as DP
import dart_api as D
import growth as G
import guard as GD
import megatrend as MT
import peers as PR
import screen as SC

ROOT = os.path.dirname(os.path.abspath(__file__))
INPUT_PATH = os.path.join(ROOT, "portfolio_input.json")      # gitignore — danh mục của anh (dữ liệu cá nhân)
EXPORT_PATH = os.path.join(ROOT, "portfolio_export.json")    # gitignore — tác vụ Claude đọc file này
SCHEMA = "portfolio_watch/1"
MAX_ROWS = 50                     # tối đa 50 dòng / lượt (giữ 50 dòng đầu, báo phần bị bỏ)
MAX_INPUT_BYTES = 1_000_000
MAX_SHEET_ROW = 100_000
NEAR_STOP_PCT = 3.0               # 🟡 giá cách mức cắt lỗ ≤ 3% (phía trên)
LOSS_NO_STOP_PCT = 10.0           # 🟡 lỗ ≥ 10% so với giá vốn mà chưa đặt mức cắt lỗ
ABOVE_FAIR_PCT = 5.0              # 🟡 giá cao hơn giá trị hợp lý KCI ≥ 5%; dưới 5% chỉ ℹ️ (sai số định giá ±5%)
RISK_DAYS = DP.RISK_DAYS          # 30 ngày
DART_CAP = 150                    # trần lượt DART của MỘT lượt chạy (≤ 50 mã × ~3)
DISC_PAGES = 3                    # công bố 30 ngày: tối đa 3 trang list.json / mã (như daily_pick)
DISC_RESERVE = DISC_PAGES + 1     # + 1 lượt corp_code_of có thể tải lại corpCode.xml (mã lạ, 1 lần / ngày)
VAL_CHUNK = 4                     # định giá song song tối đa 4 mã / đợt (còn bị trần DART thu nhỏ)
DEADLINE_MIN = 20                 # phút — quá mốc này không mở đợt định giá mới (daily_pick: 22 phút)
MAX_NO_PRICE_SHARE = 0.5          # ≥ MIN_GATE_N mã hợp lệ mà > 50% không có giá phiên → lượt chạy hỏng
MIN_GATE_N = 3                    # danh mục < 3 mã: chỉ hỏng khi KHÔNG mã nào có giá VÀ mã đối chứng cũng không có giá
CONTROL_TK = "005930"             # mã đối chứng nguồn giá Naver (danh mục nhỏ)
INPUT_MAX_AGE_H = 26              # input chép từ sheet cũ hơn mốc này → ghi vào run_problems
# ô nhập lệch xa giá phiên (tỷ lệ ô / giá ≤ thấp hoặc ≥ cao) → ℹ️ nhắc kiểm lại; KHÔNG đổi quy tắc 🔴 / 🟢
INPUT_SANITY = (("cost", "D", 0.1, 10.0), ("stop", "F", 0.2, 2.0), ("target", "G", 0.5, 10.0))
NO_MKT_WHY = "dữ liệu thị trường Naver lỗi (P/E, vốn hóa) — không định giá trên số lỗi"
NOT_STOCK_TXT = ("Không có trong danh mục cổ phiếu KRX của App (ETF / ETN / quỹ?) — KCI không định giá, không kiểm "
                 "công bố DART / tin")
LEVELS = ("red", "yellow", "green", "info")
LEVEL_ICON = {"red": "🔴", "yellow": "🟡", "green": "🟢", "info": "ℹ️"}
DISCLAIMER = "Thông tin theo quy tắc anh đặt và dữ liệu thị trường — không phải khuyến nghị mua bán"
FIELD_VI = {"ticker": "Mã", "buy_date": "Ngày mua", "cost": "Giá vốn", "qty": "Số lượng", "stop": "Mức cắt lỗ",
            "target": "Mục tiêu"}
NUM_FIELDS = ("cost", "qty", "stop", "target")
CONF_VI = DP.CONF_VI


# ============================================================================ tiện ích
_num = DP._num
_say = DP._say


def _px(x) -> str:
    """Giá KRW kiểu Việt: 52.000 (giá lẻ hiếm gặp → 1 chữ số thập phân)."""
    v = _num(x)
    if v is None:
        return "—"
    return MT._vn(v, 0 if abs(v - round(v)) < 1e-9 or abs(v) >= 1000 else 1)


def _pct(x, d: int = 1) -> str:
    return DP._pct(x, d)


def _abs_pct(x, d: int = 1) -> str:
    v = _num(x)
    return f"{MT._vn(abs(v), d)}%" if v is not None else "—"


def _rel(a, b) -> Optional[float]:
    """(a / b − 1) × 100, làm tròn 6 chữ số để so ngưỡng không lệch vì số thực (90/100 − 1 = −0,0999…98)."""
    a, b = _num(a), _num(b)
    if a is None or not b:
        return None
    return round((a / b - 1) * 100, 6)


def _shown(x: float) -> float:
    """% đúng như ô sheet hiện (lưu 2 chữ số, in 1 chữ số) — so ngưỡng trên đúng số anh thấy: lỗ −9,996% hiện
    '-10,0%' thì cũng phải tính là lỗ 10%."""
    return float(f"{round(x, 2):.1f}")


def _d8(d) -> str:
    return DP._d8(d)


# ============================================================================ đọc input (thuần)
_NUM_JUNK = re.compile(r"(?i)[₩원đ]|KRW|VND|won")
_WS_GROUPED = re.compile(r"[+-]?\d{1,3}(?:\s\d{3})+(?:[.,]\d+)?")    # khoảng trắng chỉ là phân cách nghìn


def _plain_or_grouped(s: str, th: str) -> bool:
    return s.isdigit() or bool(re.fullmatch(r"\d{1,3}(?:" + re.escape(th) + r"\d{3})+", s))


def parse_number(v) -> tuple[Optional[float], Optional[str]]:
    """Ô số của sheet → (số, lỗi). Ô trống / '-' → (None, None).
    Nhận số JSON, '180.000' / '180,000' / '180 000' (phân cách nghìn), '52.500,5' (kiểu Việt), '1,234.5' (kiểu Anh),
    '12,5' (thập phân), '₩180,000' / '180.000đ'. Một dấu duy nhất + đúng 3 chữ số sau (và phần nguyên 1–3 chữ số,
    không bắt đầu bằng 0) = phân cách nghìn. Khoảng trắng chỉ được đứng trước nhóm đúng 3 chữ số ('60000 70000' là
    hai số → lỗi). '%' → lỗi (ô này cần GIÁ, không phải %)."""
    if v is None:
        return None, None
    if isinstance(v, bool):
        return None, "không phải số"
    if isinstance(v, (int, float)):
        f = float(v)
        return (f, None) if math.isfinite(f) else (None, "không phải số")
    s = str(v).strip()
    if s in ("", "-", "—", "–"):
        return None, None
    if "%" in s:
        return None, "là % — ô này cần giá (KRW)"
    s = _NUM_JUNK.sub("", s).strip()
    if re.search(r"\s", s):
        if not _WS_GROUPED.fullmatch(s):
            return None, "không phải số"
        s = re.sub(r"\s", "", s)
    m = re.fullmatch(r"([+-]?)([0-9.,]+)", s)
    if not m or not re.search(r"\d", m.group(2)):
        return None, "không phải số"
    sign = -1.0 if m.group(1) == "-" else 1.0
    body = m.group(2)
    dots, commas = body.count("."), body.count(",")
    if dots and commas:
        dec = "." if body.rfind(".") > body.rfind(",") else ","
        th = "," if dec == "." else "."
        if body.count(dec) > 1:
            return None, "không phải số"
        ip, fp = body.split(dec)
        if not ip or not fp.isdigit() or not _plain_or_grouped(ip, th):
            return None, "không phải số"
        num = ip.replace(th, "") + "." + fp
    elif dots or commas:
        sep = "." if dots else ","
        parts = body.split(sep)
        if len(parts) > 2:                                    # 1.234.567 / 1,234,567
            if not _plain_or_grouped(body, sep) or body.isdigit():
                return None, "không phải số"
            num = body.replace(sep, "")
        else:
            ip, fp = parts
            if not fp.isdigit():
                return None, "không phải số"
            if len(fp) == 3 and ip.isdigit() and 1 <= len(ip) <= 3 and not ip.startswith("0"):
                num = ip + fp                                 # 180.000 / 180,000 → 180000
            elif not ip or ip.isdigit():
                num = (ip or "0") + "." + fp                  # 12,5 / 0.5 / 1234.567
            else:
                return None, "không phải số"
    else:
        num = body
    try:
        f = sign * float(num)
    except ValueError:
        return None, "không phải số"
    return (f, None) if math.isfinite(f) else (None, "không phải số")


def parse_ticker(v) -> tuple[Optional[str], Optional[str]]:
    """Ô mã → (mã 6 ký tự, lỗi). Ô trống → (None, None). Sheet hay bỏ số 0 đầu (005930 → 5930) → bù lại.
    Chỉ nhận MÃ (A005930, 005930.KS, KRX:005930, 0001A0…), không đoán từ tên công ty."""
    import screener
    if v is None:
        return None, None
    if isinstance(v, bool):
        return None, "Mã không hợp lệ"
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not (math.isfinite(v) and v.is_integer()):
            return None, "Mã không hợp lệ"
        n = int(v)
        return (f"{n:06d}", None) if 0 < n < 1_000_000 else (None, "Mã không hợp lệ")
    s = str(v).strip()
    if not s:
        return None, None
    m = re.fullmatch(r"(\d{1,6})(?:\.0+)?", s)
    if m:
        return (m.group(1).zfill(6), None) if int(m.group(1)) > 0 else (None, f"Mã không hợp lệ: '{s[:20]}'")
    code = screener.normalize_code(s)
    return (code, None) if code else (None, f"Mã không hợp lệ: '{s[:20]}'")


_DATE_BAD = "không đọc được (cần dd/mm/YYYY)"
_SHEET_EPOCH = _dt.date(1899, 12, 30)              # số serial ngày của Google Sheets / Excel


def parse_date(v, today: _dt.date) -> tuple[Optional[_dt.date], Optional[str]]:
    """Ngày mua 'dd/mm/YYYY' (nhận cả d/m/YYYY, dd-mm-YYYY, dd.mm.YYYY, YYYY-MM-DD, YYYY/MM/DD, '2026. 11. 5.', phần
    giờ phía sau, số serial ngày của sheet 20000–80000). Năm 2 chữ số không nhận (dd/mm hay mm/dd?). Ô trống → (None,
    None). Ngày mua chỉ dùng tính số ngày nắm giữ."""
    if isinstance(v, bool):
        return None, _DATE_BAD
    s = str(v if v is not None else "").strip()
    if not s:
        return None, None
    try:
        if isinstance(v, (int, float)) or re.fullmatch(r"\d{5}(?:\.\d+)?", s):
            n = float(s)
            if not (math.isfinite(n) and 20000 <= n < 80000):
                return None, _DATE_BAD
            d = _SHEET_EPOCH + _dt.timedelta(days=int(n))
        else:
            s = re.sub(r"(?:\s+|T)\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?$", "", s).strip()
            m = re.fullmatch(r"(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4})", s)
            m2 = re.fullmatch(r"(\d{4})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})\.?", s)
            if m:
                d = _dt.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            elif m2:
                d = _dt.date(int(m2.group(1)), int(m2.group(2)), int(m2.group(3)))
            else:
                return None, _DATE_BAD
    except (ValueError, OverflowError):
        return None, _DATE_BAD
    if d > today:
        return None, "ở tương lai"
    if d.year < 1980:
        return None, "không hợp lệ"
    return d, None


def _row_no(v) -> Optional[int]:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and math.isfinite(float(v)) and float(v).is_integer():
        n = int(v)
    elif isinstance(v, str) and v.strip().isdigit():
        n = int(v.strip())
    else:
        return None
    return n if 2 <= n <= MAX_SHEET_ROW else None          # dòng 1 là tiêu đề — không bao giờ ghi đè


def _blank(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip() in ("", "-", "—", "–"))


def _is_header(v) -> bool:
    """Dòng 1 (tiêu đề) lỡ chép vào input → bỏ lặng lẽ."""
    if isinstance(v, bool):
        return False
    return (isinstance(v, (int, float)) and v == 1) or (isinstance(v, str) and v.strip() == "1")


def parse_input(obj, today: _dt.date) -> dict:
    """Input của tác vụ → {'at', 'rows', 'problems', 'cleared_rows'}. Dòng trống (A–H) bị bỏ, số dòng của nó vào
    cleared_rows để tác vụ xóa ô bot cũ; dòng tiêu đề (row 1) bỏ lặng lẽ; dòng thiếu / sai số dòng sheet, trùng số dòng,
    vượt 50 dòng → bỏ và ghi vào problems. Ô sai → errors của dòng (ô đó coi như không có, cờ 'invalid')."""
    if not isinstance(obj, dict) or not isinstance(obj.get("rows"), list):
        raise ValueError("input phải là object có 'rows' là danh sách")
    problems: list[str] = []
    rows: list[dict] = []
    seen_rows: dict = {}
    blank_rows: list[int] = []
    bad_items, bad_rowno = 0, []
    for i, it in enumerate(obj["rows"], 1):
        if not isinstance(it, dict):
            bad_items += 1
            continue
        if _is_header(it.get("row")):
            continue
        if all(_blank(it.get(k)) for k in ("ticker", "buy_date", *NUM_FIELDS)):
            rn = _row_no(it.get("row"))                       # dòng trống của sheet → xóa ô bot cũ (nếu có)
            if rn is not None:
                blank_rows.append(rn)
            continue
        rn = _row_no(it.get("row"))
        if rn is None:
            bad_rowno.append(i)
            continue
        if rn in seen_rows:
            problems.append(f"Dòng sheet {rn} xuất hiện hai lần trong input — chỉ giữ lần đầu")
            continue
        seen_rows[rn] = True
        p = {"row": rn, "ticker": None, "buy_date": None, "errors": [], "invalid": set(), "dup_rows": []}
        tk, err = parse_ticker(it.get("ticker"))
        if err:
            p["errors"].append(err)
            p["invalid"].add("ticker")
        elif tk is None:
            p["errors"].append("Thiếu mã (cột A)")
            p["invalid"].add("ticker")
        p["ticker"] = tk
        for f in NUM_FIELDS:
            val, err = parse_number(it.get(f))
            if err is None and val is not None and val <= 0:
                val, err = None, "phải > 0"
            if err:
                raw = str(it.get(f))[:20]
                p["errors"].append(f"{FIELD_VI[f]} '{raw}': {err}")
                p["invalid"].add(f)
            p[f] = val
        d, err = parse_date(it.get("buy_date"), today)
        if err:
            p["errors"].append(f"{FIELD_VI['buy_date']} '{str(it.get('buy_date'))[:20]}': {err}")
            p["invalid"].add("buy_date")
        p["buy_date"] = d
        rows.append(p)
    if bad_items:
        problems.append(f"{bad_items} phần tử của 'rows' không phải object — bỏ qua")
    if bad_rowno:
        problems.append(f"{len(bad_rowno)} dòng thiếu / sai số dòng sheet (phải ≥ 2) — không ghi lại được, bỏ qua "
                        f"(phần tử {', '.join(map(str, bad_rowno[:5]))}{'…' if len(bad_rowno) > 5 else ''})")
    if len(rows) > MAX_ROWS:
        cut = rows[MAX_ROWS:]
        rows = rows[:MAX_ROWS]
        problems.append(f"Danh mục có {MAX_ROWS + len(cut)} dòng — chỉ theo dõi {MAX_ROWS} dòng đầu, bỏ {len(cut)} dòng "
                        f"(dòng {', '.join(str(p['row']) for p in cut[:5])}{'…' if len(cut) > 5 else ''})")
    by_tk: dict = {}
    for p in rows:
        if p["ticker"]:
            by_tk.setdefault(p["ticker"], []).append(p["row"])
    for p in rows:
        if p["ticker"] and len(by_tk[p["ticker"]]) > 1:
            p["dup_rows"] = [r for r in by_tk[p["ticker"]] if r != p["row"]]
    at = obj.get("at")
    cleared = sorted(set(blank_rows) - set(seen_rows))
    return {"at": str(at)[:40] if at is not None else None, "rows": rows, "problems": problems,
            "cleared_rows": cleared}


def input_age_h(at: Optional[str], now: _dt.datetime) -> Optional[float]:
    """Tuổi (giờ) của input theo 'at' (dd/mm/YYYY HH:MM[:SS] giờ Hàn, hoặc ISO 8601; không có múi giờ = giờ Hàn).
    Không đọc được → None."""
    s = str(at or "").strip()
    t = None
    for fmt in ("%d/%m/%Y %H:%M", "%d/%m/%Y %H:%M:%S"):
        try:
            t = _dt.datetime.strptime(s, fmt)
            break
        except ValueError:
            pass
    if t is None:
        try:
            t = _dt.datetime.fromisoformat(s)
        except ValueError:
            return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=GD.KST)
    return (now - t).total_seconds() / 3600


# ============================================================================ xu hướng (thuần)
def trend_of(d: dict, close: Optional[float]) -> dict:
    """Nến ngày + giá phiên → MA50 / MA200 (tính trên nến), vị trí giá, cách đỉnh 52 tuần, giai đoạn (growth.stage_of
    khi đủ ≥ 230 phiên). Giá đúng bằng MA = không gãy (gãy là giá < MA)."""
    c = list((d or {}).get("close") or [])
    n = len(c)
    out = {"label": "—", "text": "—", "n": n, "ma50": None, "ma200": None, "pct_vs_ma50": None, "pct_vs_ma200": None,
           "hi52": None, "pct_from_hi52": None, "stage": None, "stage_why": [], "candle_date": None}
    if not n or close is None:
        out["text"] = out["label"] = "Chưa có nến ngày" if not n else "Chưa có giá phiên"
        return out
    out["candle_date"] = str((d.get("date") or [""])[-1])[:8] or None
    ma50, ma200 = G._sma(c, 50), G._sma(c, 200)
    hi = [x for x in (d.get("high") or c)[-252:] if x]
    hi52 = max(hi + [close]) if hi else close
    out.update(ma50=ma50, ma200=ma200, hi52=hi52, pct_vs_ma50=_rel(close, ma50), pct_vs_ma200=_rel(close, ma200),
               pct_from_hi52=_rel(close, hi52))
    if ma50 is None:
        label = f"Chưa đủ nến để tính MA50 ({n} phiên)"
    elif ma200 is None:
        label = ("Trên MA50" if close >= ma50 else "Dưới MA50") + f" (chưa đủ 200 phiên — {n} phiên)"
    elif close >= ma50 and close >= ma200:
        label = "📈 Tăng — trên MA50 và MA200"
    elif close < ma50 and close < ma200:
        label = "📉 Giảm — dưới MA50 và MA200"
    elif close < ma50:
        label = "↘️ Điều chỉnh — dưới MA50, trên MA200"
    else:
        label = "↗️ Hồi phục — trên MA50, dưới MA200"
    out["label"] = label
    try:
        m = G.chart_metrics(d) if n >= 230 else None
        if m:
            out["stage"], why = G.stage_of(m)
            out["stage_why"] = list(why or [])
    except Exception:
        pass
    parts = [label.split(" — ")[0]]
    if ma50 is not None:
        parts.append(f"MA50 {_pct(out['pct_vs_ma50'])}")
    if ma200 is not None:
        parts.append(f"MA200 {_pct(out['pct_vs_ma200'])}")
    parts.append(f"cách đỉnh 52T {_pct(out['pct_from_hi52'])}")
    if str(out["stage"] or "").startswith("🔥"):                 # chỉ hiện khi giá đã giãn xa (cách MA50, RSI…)
        parts.append(f"{out['stage']} ({', '.join(out.get('stage_why') or [])})")
    out["text"] = " · ".join(parts)
    return out


# ============================================================================ cảnh báo (thuần)
def _alert(level: str, code: str, text: str) -> dict:
    return {"level": level, "code": code, "text": text}


def sort_alerts(alerts: list[dict]) -> list[dict]:
    """🔴 → 🟡 → 🟢 → ℹ️, giữ thứ tự trong cùng mức."""
    return sorted(alerts, key=lambda a: LEVELS.index(a["level"]) if a.get("level") in LEVELS else len(LEVELS))


def _labels(items: list[dict], n: int = 2) -> str:
    seen = list(dict.fromkeys(f"{d.get('label')} ({DP._ddmm(d.get('date'))})" for d in items))
    return "; ".join(seen[:n]) + (f" và {len(seen) - n} công bố khác" if len(seen) > n else "")


def alerts_for(*, close=None, cost=None, stop=None, target=None, stop_state: str = "empty", fair=None,
               confidence=None, valued: bool = False, val_status: str = "", warns=(), ma50=None, ma200=None,
               dart_rows=None, dart_err=None, news=None, news_err=None, name: str = "",
               today: Optional[_dt.date] = None, pos_dates=(), extra=()) -> list[dict]:
    """Cảnh báo theo quy tắc của một dòng (thuần, có test). stop_state: 'set' / 'empty' / 'invalid' — ô cắt lỗ sai
    không được hiểu là 'anh chưa đặt'. valued: định giá đã chạy và không lỗi (fair None khi đó = cổng số không công bố).
    extra: [(code, text)] cảnh báo dữ liệu ℹ️ do nơi gọi thêm."""
    out: list[dict] = []
    today = today or GD.today_kst()
    close = _num(close)
    # ---- 🔴
    if close is not None and stop is not None and close <= stop:
        out.append(_alert("red", "stop_hit", f"Giá {_px(close)} ≤ mức cắt lỗ anh đặt {_px(stop)} "
                                             f"({_pct(_rel(close, stop))})"))
    if dart_rows is not None:
        hard = [d for d in dart_rows if DP.dart_hard(d)]
        if hard:
            out.append(_alert("red", "dart_risk", f"Công bố DART rủi ro trong {RISK_DAYS} ngày: {_labels(hard)}"))
    if news is not None:
        hard_n = DP.severe_news(news, name, today)
        if hard_n:
            t = hard_n[0]
            more = f" và {len(hard_n) - 1} tin khác" if len(hard_n) > 1 else ""
            out.append(_alert("red", "news_risk", f"Tin rủi ro trong {RISK_DAYS} ngày: “{DP._title(t.get('title'))}” "
                                                  f"({DP._ddmm(t.get('dt'))}){more}"))
    # ---- 🟡
    above = _rel(close, stop)                  # các ngưỡng % so trên đúng số hiện ở ô (_shown)
    if close is not None and stop is not None and close > stop and above is not None and _shown(above) <= NEAR_STOP_PCT:
        out.append(_alert("yellow", "near_stop", f"Giá {_px(close)} chỉ còn cách mức cắt lỗ anh đặt {_px(stop)} "
                                                 f"{_abs_pct(round(above, 2))} (ngưỡng {MT._vn(NEAR_STOP_PCT, 0)}%)"))
    vs_fair = _rel(close, fair)
    if vs_fair is not None and _shown(vs_fair) >= ABOVE_FAIR_PCT:
        out.append(_alert("yellow", "above_fair", f"Giá {_px(close)} cao hơn giá trị hợp lý KCI {_px(fair)} "
                                                  f"({_pct(round(vs_fair, 2))})"))
    elif vs_fair is not None and _shown(vs_fair) > 0:
        out.append(_alert("info", "near_fair", f"Giá {_px(close)} đã sát giá trị hợp lý KCI {_px(fair)} "
                                               f"({_pct(round(vs_fair, 2))}, dưới ngưỡng cảnh báo "
                                               f"{MT._vn(ABOVE_FAIR_PCT, 0)}%)"))
    for code, ma, tag, horizon in (("below_ma50", ma50, "MA50", "ngắn hạn"), ("below_ma200", ma200, "MA200", "dài hạn")):
        if close is not None and _num(ma) is not None and close < ma:
            out.append(_alert("yellow", code, f"Giá dưới {tag} {_px(ma)} ({_pct(_rel(close, ma))}) — gãy xu hướng "
                                              f"{horizon}"))
    pnl = _rel(close, cost)
    if pnl is not None and _shown(pnl) <= -LOSS_NO_STOP_PCT and stop is None and stop_state == "empty":
        out.append(_alert("yellow", "loss_no_stop", f"Đang lỗ {_abs_pct(round(pnl, 2))} so với giá vốn {_px(cost)} — "
                                                    f"anh chưa đặt mức cắt lỗ"))
    # ---- 🟢
    if close is not None and target is not None and close >= target:
        out.append(_alert("green", "target_hit", f"Giá {_px(close)} ≥ mục tiêu anh đặt {_px(target)} "
                                                 f"({_pct(_rel(close, target))})"))
    if dart_rows is not None:
        d8s = {_d8(x) for x in pos_dates if x}
        pos = DP._dart_pos_today({"dart_today": [d for d in dart_rows if _d8(d.get("date")) in d8s]})
        if pos:
            out.append(_alert("green", "dart_positive", f"Công bố DART tích cực hôm nay: {pos.get('label')}"))
    # ---- ℹ️
    if stop is not None and target is not None and stop >= target:
        out.append(_alert("info", "stop_above_target", "Mức cắt lỗ ≥ mục tiêu — anh kiểm tra lại hai ô F và G"))
    if valued:
        if _num(fair) is None:
            st = str(val_status or "").strip()
            out.append(_alert("info", "fair_unpublished", "KCI chưa công bố giá trị hợp lý (không qua cổng số)"
                                                          + (f": {st[:120]}" if st else "")))
        elif confidence == "Low":
            out.append(_alert("info", "low_confidence", "Độ tin cậy định giá KCI: Thấp — giá trị hợp lý chỉ để tham "
                                                        "khảo"))
        w = [x for x in warns if x not in DP.RUN_LEVEL_WARNS]
        if w:
            out.append(_alert("info", "data_warning", "Cảnh báo dữ liệu định giá (❌): " + "; ".join(w[:3])
                              + (f" và {len(w) - 3} mục khác" if len(w) > 3 else "")))
    if dart_rows is not None:
        soft = [d for d in dart_rows if d.get("pol") == -1 and not DP.dart_hard(d)]
        if soft:
            out.append(_alert("info", "dart_note", f"Công bố DART cần lưu ý trong {RISK_DAYS} ngày: {_labels(soft)}"))
    elif dart_err:
        out.append(_alert("info", "risk_unchecked_dart", f"Chưa kiểm được công bố DART {RISK_DAYS} ngày: "
                                                         f"{GD.redact(dart_err)[:100]}"))
    if news is not None:
        soft_n = DP.severe_news(news, name, today, relief=True)
        if soft_n:
            out.append(_alert("info", "news_note", f"Tin cần lưu ý trong {RISK_DAYS} ngày: "
                                                   f"“{DP._title(soft_n[0].get('title'))}” "
                                                   f"({DP._ddmm(soft_n[0].get('dt'))})"))
    elif news_err:
        out.append(_alert("info", "risk_unchecked_news", f"Chưa kiểm được tin {RISK_DAYS} ngày: {news_err}"))
    out += [_alert("info", code, text) for code, text in extra]
    return sort_alerts(out)


# ============================================================================ trần DART của lượt chạy
class DartBudget:
    """Giữ chỗ trước khi gọi DART (nhiều luồng): đã dùng (DartMeter) + đang giữ + n ≤ trần thì mới được gọi.
    Đếm cả phần đã gọi lẫn phần đang giữ → luôn an toàn (có thể từ chối sớm một chút, không bao giờ vượt trần)."""

    def __init__(self, cap: int, meter: Optional[DP.DartMeter] = None):
        self.cap, self.meter, self.held = int(cap), meter or DP.DartMeter(), 0
        self._lk = threading.Lock()

    def reserve(self, n: int) -> bool:
        with self._lk:
            if self.meter.rolled or self.meter.used() + self.held + n > self.cap:
                return False
            self.held += n
            return True

    def release(self, n: int) -> None:
        with self._lk:
            self.held = max(self.held - n, 0)

    def room(self) -> int:
        with self._lk:
            return self.cap - self.meter.used() - self.held

    def used(self) -> int:
        with self._lk:
            return self.meter.used()


# ============================================================================ lượt theo dõi (mạng)
def _risk_one(tk: str, budget: DartBudget) -> dict:
    """Công bố DART 30 ngày + 30 tin gần nhất của một mã. Lỗi ≠ không có gì: ghi lỗi để dòng hiện 'chưa kiểm được'."""
    res = {"dart": None, "dart_err": None, "news": None, "news_err": None}
    if budget.reserve(DISC_RESERVE):
        try:
            rows30, err = DP.company_disclosures(tk, RISK_DAYS, max_pages=DISC_PAGES)
        except Exception as ex:
            rows30, err = [], GD.err(ex, 80)
        finally:
            budget.release(DISC_RESERVE)
        if err:
            res["dart_err"] = GD.redact(err)
        else:
            res["dart"] = list(rows30 or [])
    else:
        res["dart_err"] = f"hết trần DART của lượt chạy ({budget.cap} lượt)"
    items = []
    for _ in range(2):                                  # G.fetch_news trả [] cả khi lỗi → lấy lại một lần
        try:
            items = G.fetch_news(tk, 30) or []
        except Exception:
            items = []
        if items:
            break
    if items:
        res["news"] = items
    else:
        res["news_err"] = "không lấy được tin (Naver)"
    return res


def _valuate(tks: list[str], by_tk: dict, all_rows: list[dict], reg, budget: DartBudget, save: bool,
             progress=_say, deadline: Optional[float] = None) -> tuple[dict, dict, dict, list[str]]:
    """Định giá đúng quy trình 🧮 (screen.analyze_one + bộ đối thủ chuẩn peers.peer_rows_batch, như screen.deep_stage).
    Mỗi đợt chỉ chạy số mã mà phần trần DART còn lại chịu được với số lượt xấu nhất / mã (daily_pick); quá `deadline`
    (time.monotonic) thì không mở đợt mới. → (kết quả {mã: dòng}, bỏ qua {mã: lý do}, rf, vấn đề)."""
    import screener
    problems: list[str] = []
    if not tks:
        return {}, {}, None, problems
    a, feeds, rf = DP.valuation_inputs(progress)
    kospi = screener.fetch_weekly_closes("KOSPI")
    if len(kospi) < 30:
        why = "thiếu nến tuần KOSPI (Naver) — không tính được beta"
        problems.append(f"Không định giá: {why}")
        return {}, {t: why for t in tks}, rf, problems
    try:        # bộ đối thủ chuẩn cho cả danh sách, lấy MỘT lượt (giá đối thủ mới); lỗi → từng mã tự lấy
        peer_map = PR.peer_rows_batch([(tk, by_tk[tk].get("industry_kr")) for tk in tks], reg, by_tk)
    except Exception:
        peer_map = {}

    def _one(tk):
        try:
            return SC.analyze_one(tk, by_tk[tk], all_rows, a, reg, kospi, save=save, peers=peer_map.get(tk),
                                  feeds=feeds)
        except Exception as e:                       # một mã lỗi không làm hỏng cả lượt; URL lỗi có thể chứa khóa
            return {"Mã": tk, "Tên": by_tk[tk].get("name"), "Kết luận": f"⚪ Chưa định giá được ({GD.err(e, 80)})"}

    results, skipped, i = {}, {}, 0
    worst = DP.DART_WORST_PER_TICKER
    while i < len(tks):
        k = min(VAL_CHUNK, len(tks) - i, max(budget.room(), 0) // worst)
        why = None
        if budget.meter.rolled:
            why = "qua 0 giờ KST — bộ đếm DART ngày về 0, dừng để giữ trần lượt chạy"
        elif deadline is not None and time.monotonic() > deadline:
            why = f"lượt chạy quá {DEADLINE_MIN} phút — dừng định giá để kịp ghi kết quả"
        elif k <= 0:
            why = f"hết trần DART của lượt chạy ({budget.cap} lượt)"
        else:
            ok_b, bwhy = D.budget_allows(k * worst)
            if not ok_b:
                why = bwhy or "hết hạn mức DART trong ngày"
        if why or not budget.reserve(k * worst):
            why = why or f"hết trần DART của lượt chạy ({budget.cap} lượt)"
            for t in tks[i:]:
                skipped[t] = why
            problems.append(f"{len(tks) - i} mã chưa định giá: {why}")
            break
        chunk = tks[i:i + k]
        progress(f"④ Định giá {i + 1}–{i + k}/{len(tks)} (quy trình 🧮)…")
        try:
            with _cf.ThreadPoolExecutor(max_workers=k, **D.pool_kwargs()) as ex:
                for tk, r in zip(chunk, ex.map(_one, chunk)):
                    results[tk] = r
        finally:
            budget.release(k * worst)
        i += k
    return results, skipped, rf, problems


def _kind_of(tk: str, known: set) -> tuple[str, Optional[str]]:
    """(loại, mã dùng để kiểm công bố DART / tin). 'stock' cổ phiếu thường · 'pref' cổ phiếu ưu đãi (mã không tận cùng
    0): DART không cấp corp_code riêng → kiểm theo cổ phiếu thường cùng gốc (005935 → 005930) · 'other' không có trong
    danh mục cổ phiếu của App (ETF / ETN / quỹ…) → không kiểm DART / tin, không định giá."""
    if tk[-1:] != "0":
        base = tk[:5] + "0"
        if base in known:
            return "pref", base
        return ("pref", tk) if tk in known else ("other", None)
    return ("stock", tk) if tk in known else ("other", None)


def watch(parsed: dict, now: _dt.datetime, save: bool = False, progress=_say) -> dict:
    """Lấy dữ liệu + dựng cảnh báo cho mọi dòng. Mọi nguồn gọi qua thuộc tính module lúc chạy (test thay được).
    out['fatal'] khác rỗng → lượt chạy hỏng (không ghi). Danh mục trống → không gọi mạng (export chỉ có cleared_rows)."""
    import screener
    deadline = time.monotonic() + DEADLINE_MIN * 60
    budget = DartBudget(DART_CAP)
    today = GD.today_kst()
    problems: list[str] = list(parsed.get("problems") or [])
    notes: list[str] = []
    out = {"now": now, "fatal": [], "run_problems": problems, "notes": notes, "session_date": None,
           "market_status": None, "rows": [], "dart_used": 0, "dart_cap": DART_CAP, "rf": None,
           "input_at": parsed.get("at"), "cleared_rows": list(parsed.get("cleared_rows") or [])}
    age = input_age_h(parsed.get("at"), now)
    if parsed.get("at") and age is None:
        problems.append("Không đọc được thời điểm chép danh mục ('at' cần dd/mm/YYYY HH:MM)")
    elif age is not None and age > INPUT_MAX_AGE_H:
        problems.append(f"Danh mục chép từ sheet lúc {parsed['at']} — cũ hơn {INPUT_MAX_AGE_H} giờ")
    if not parsed.get("rows"):
        notes.append("Danh mục trống — không có dòng nào để theo dõi")
        return out

    # ---- ① phiên
    try:
        indices = MT.market_indices() or []
    except Exception as ex:
        indices = []
        problems.append(f"chỉ số: {GD.err(ex, 80)}")
    sd = DP._session_date(indices)
    if sd is None:
        out["fatal"].append("không lấy được chỉ số KOSPI (Naver) — không xác định được phiên")
        return out
    if not any(r.get("code") == "KOSDAQ" for r in indices):
        problems.append("không lấy được chỉ số KOSDAQ (Naver)")
    out["session_date"] = sd
    out["market_status"] = (DP._kospi_row(indices) or {}).get("status")
    if out["market_status"] == "OPEN":            # trạng thái bình thường khi chạy giữa phiên → ghi chú, không 'partial'
        notes.insert(0, "phiên còn mở — giá trong phiên, chưa phải giá đóng cửa (cột O ghi 'giá trong phiên')")
    if not BH.session_is_fresh(sd.isoformat(), now):
        notes.append(f"Hôm nay chưa có phiên mới — số liệu của phiên {sd:%d/%m/%Y}")
    sd8 = f"{sd:%Y%m%d}"

    # ---- ② giá phiên + nến ngày
    reg = screener.TickerRegistry()
    df = reg.df
    reg_kr = {t: n for t, n in zip(df["ticker"], df["name_kr"]) if isinstance(n, str)}
    reg_en = {t: n for t, n in zip(df["ticker"], df["name_en"]) if isinstance(n, str)}
    known = set(df["ticker"])
    prow = parsed["rows"]
    tks = list(dict.fromkeys(p["ticker"] for p in prow if p.get("ticker")))
    kinds = {tk: _kind_of(tk, known) for tk in tks}
    progress(f"① Giá phiên {sd:%d/%m} + nến ngày {len(tks)} mã (Naver)…")
    mrows = screener.fetch_many(tks, registry=reg, prefer="naver")[0] if tks else []
    by_tk = {r["ticker"]: r for r in mrows}
    daily = G.parallel_map(G.fetch_daily, tks, workers=5) if tks else {}
    px: dict = {}
    unknown: set = set()
    for tk in tks:
        r = by_tk.get(tk) or {}
        d = daily.get(tk) or {}
        live = None if (not r or SC.no_market_data(r)) else _num(r.get("price"))
        rt = live is not None and "rt" in str(r.get("source") or "").split("+")
        cdate = str((d.get("date") or [""])[-1])[:8] if d.get("close") else ""
        cclose = _num(d["close"][-1]) if d.get("close") else None
        info = {"close": None, "src": None, "candle_date": cdate or None, "extra": []}
        if rt:
            info.update(close=live, src="Naver realtime")
            if (cdate == sd8 and cclose and out["market_status"] != "OPEN"
                    and abs(_rel(live, cclose) or 0) > 1.0):
                info["extra"].append(("price_mismatch", f"Giá realtime {_px(live)} lệch nến ngày {_px(cclose)} "
                                                        f"({_pct(_rel(live, cclose))}) — kiểm lại nguồn"))
        elif cdate == sd8 and cclose:
            info.update(close=cclose, src="nến ngày Naver")
        if cdate and cdate != sd8 and info["close"] is not None:
            info["extra"].append(("candle_stale", f"Nến ngày mới nhất {DP._ddmm(cdate)} — MA chưa gồm phiên "
                                                  f"{sd:%d/%m}"))
        if tk not in known and info["close"] is None and not d.get("close"):
            unknown.add(tk)
        px[tk] = info
    valid = [tk for tk in tks if tk not in unknown]
    priced = [tk for tk in valid if px[tk]["close"] is not None]
    n_miss = len(valid) - len(priced)
    if valid and n_miss:
        why = None
        if len(valid) >= MIN_GATE_N:
            if n_miss > MAX_NO_PRICE_SHARE * len(valid):
                why = f"{n_miss}/{len(valid)} mã không có giá phiên {sd:%d/%m} (Naver lỗi?)"
        elif n_miss == len(valid):            # danh mục nhỏ: mã ngừng giao dịch ≠ Naver hỏng → hỏi mã đối chứng
            try:
                ctl = screener.fetch_live_prices([CONTROL_TK]) or {}
            except Exception:
                ctl = {}
            if not _num(ctl.get(CONTROL_TK)):
                why = (f"{n_miss}/{len(valid)} mã không có giá phiên {sd:%d/%m} và mã đối chứng {CONTROL_TK} cũng không "
                       f"có giá (Naver lỗi?)")
        if why:
            out["fatal"].append(why)
            return out
        problems.append(f"{n_miss}/{len(valid)} mã không có giá phiên {sd:%d/%m}")
    if unknown:
        problems.append(f"{len(unknown)} mã không có trong danh mục mã KRX và Naver không trả dữ liệu")
    no_d = [tk for tk in valid if not (daily.get(tk) or {}).get("close")]
    if no_d:
        problems.append(f"{len(no_d)}/{len(valid)} mã không có nến ngày (Naver) — chưa xét MA50 / MA200")

    # ---- ③ công bố DART + tin 30 ngày (ưu đãi → theo cổ phiếu thường cùng gốc; ETF… → bỏ qua)
    risk_tk = {tk: kinds[tk][1] for tk in valid if kinds[tk][1]}
    rtks = list(dict.fromkeys(risk_tk.values()))
    progress(f"② Công bố DART + tin {RISK_DAYS} ngày {len(rtks)} mã…")
    if rtks and D.api_key() and budget.reserve(1):
        # nạp danh mục corp_code MỘT lần ở luồng chính: lúc một luồng đang tải danh mục, corp_code_of ở luồng khác
        # không chờ mà đọc bản cũ → có thể báo nhầm 'không có corp_code DART' (gặp ở lượt chạy thật 01/12/2026)
        try:
            D.corp_code_of(rtks[0])
        except Exception:
            pass
        finally:
            budget.release(1)
    rres = G.parallel_map(lambda t: _risk_one(t, budget), rtks, workers=5) if rtks else {}
    for t in rtks:
        rres[t] = rres.get(t) or {"dart": None, "dart_err": "lỗi kiểm rủi ro", "news": None,
                                  "news_err": "lỗi kiểm rủi ro"}
    risk = {tk: rres[rt] for tk, rt in risk_tk.items()}
    for key, what in (("dart_err", "công bố DART"), ("news_err", "tin")):
        errs = [rres[t][key] for t in rtks if rres[t][key]]
        if errs:
            problems.append(f"{len(errs)}/{len(rtks)} mã chưa kiểm được {what} {RISK_DAYS} ngày ({errs[0][:80]})")
    notes.append("Cảnh báo sàn 투자경고 / 투자위험 chỉ bắt qua tiêu đề tin (không kiểm qua Toss)")

    # ---- ④ định giá (quy trình 🧮) — chỉ cổ phiếu thường có dòng Naver không lỗi (như daily_pick / bot_hunt)
    to_val, pre_skip = [], {}
    for tk in priced:
        r = by_tk.get(tk)
        if kinds[tk][0] != "stock" or DP.is_pref_or_spac(tk, reg_kr.get(tk), reg_en.get(tk), (r or {}).get("name")):
            continue
        if not r or SC.no_market_data(r):
            pre_skip[tk] = NO_MKT_WHY
        else:
            to_val.append(tk)
    if pre_skip:
        problems.append(f"{len(pre_skip)} mã chưa định giá: {NO_MKT_WHY}")
    vrows = {tk: dict(by_tk[tk], price=px[tk]["close"]) for tk in to_val}       # giá phiên vừa lấy, không giá cũ
    results, skipped, rf, vprob = _valuate(to_val, vrows, list(vrows.values()), reg, budget, save, progress,
                                           deadline=deadline)
    skipped.update(pre_skip)
    problems += vprob
    out["rf"] = rf
    if rf and not rf.get("live"):
        problems.append(f"{rf.get('note') or 'Rf không lấy trực tiếp'} — mọi định giá lần này tin cậy Thấp")
    n_err = sum(1 for r in results.values() if BH._errored(r))
    if n_err:
        problems.append(f"{n_err}/{len(results)} mã định giá lỗi (DART / dữ liệu)")
    notes.append("Giá trị hợp lý từ quy trình trang 🧮 (cổng số giữ nguyên); không qua cổng số thì ô K ghi "
                 "'chưa công bố'")

    # ---- ⑤ từng dòng
    ctx = {"px": px, "unknown": unknown, "by_tk": by_tk, "reg_kr": reg_kr, "daily": daily, "risk": risk,
           "results": results, "skipped": skipped, "sd": sd, "today": today, "kinds": kinds}
    out["rows"] = [_row_out(p, ctx) for p in prow]
    out["dart_used"] = budget.used()
    return out


def _row_out(p: dict, ctx: dict) -> dict:
    """Một dòng export từ dữ liệu của lượt chạy (ctx do watch() dựng)."""
    sd, today = ctx["sd"], ctx["today"]
    tk = p.get("ticker")
    row = {"row": p["row"], "ticker": tk, "name": None, "close": None, "close_source": None, "pnl_pct": None,
           "fair": None, "price_vs_fair_pct": None, "confidence": None, "verdict": None,
           "held_days": (today - p["buy_date"]).days if p.get("buy_date") else None,
           "trend": None, "alerts": [], "errors": list(p.get("errors") or [])}
    if not tk:
        return row
    if tk in ctx["unknown"]:
        row["errors"].append(f"Không tìm thấy mã {tk} (danh mục mã KRX + Naver) — anh kiểm tra lại mã")
        return row
    m = ctx["by_tk"].get(tk) or {}
    name = ctx["reg_kr"].get(tk) or m.get("name") or None
    row["name"] = name
    kind, rtk = (ctx.get("kinds") or {}).get(tk) or ("stock", tk)
    news_name = (ctx["reg_kr"].get(rtk) if rtk and rtk != tk else None) or name or ""   # ưu đãi → tên cổ phiếu thường
    info = ctx["px"].get(tk) or {}
    close = info.get("close")
    row["close"], row["close_source"] = close, info.get("src")
    extra = list(info.get("extra") or [])
    if close is None:
        row["errors"].append(f"Không có giá phiên {sd:%d/%m} (Naver)")
    pnl = _rel(close, p.get("cost"))
    row["pnl_pct"] = round(pnl, 2) if pnl is not None else None
    tr = trend_of(ctx["daily"].get(tk) or {}, close)
    row["trend"] = tr
    if close is not None and not tr.get("n"):
        extra.append(("trend_missing", "Không có nến ngày (Naver) — chưa xét MA50 / MA200"))
    elif close is not None and tr.get("ma200") is None:
        extra.append(("trend_short", f"Chưa đủ nến để tính MA200 ({tr['n']} phiên)"))
    if close is not None:              # ô gõ nhầm (thừa / thiếu số 0, sheet đọc '180.000' thành 180) → chỉ nhắc ℹ️
        for f, col, lo, hi in INPUT_SANITY:
            v = p.get(f)
            if v and not lo < v / close < hi:
                extra.append(("input_check", f"Ô {col} ({FIELD_VI[f]}) {_px(v)} lệch xa giá {_px(close)} — anh kiểm lại "
                                             f"(thừa / thiếu số 0, định dạng số của sheet?)"))
    if p.get("dup_rows"):
        extra.append(("dup_ticker", f"Mã có ở nhiều dòng (dòng {', '.join(map(str, p['dup_rows']))}) — mỗi dòng tính "
                                    f"lãi/lỗ riêng"))
    r = ctx["results"].get(tk)
    valued = False
    if kind == "other":
        extra.append(("not_stock", NOT_STOCK_TXT))
    elif r is not None:
        if BH._errored(r):                         # lỗi định giá / lỗi DART → không dùng giá trị hợp lý lượt này
            extra.append(("valuation_error", f"Chưa định giá được lượt này: {str(r.get('Kết luận') or '')[:100]}"
                          if not r.get("Giá trị hợp lý") else
                          "Định giá lỗi dữ liệu DART — không dùng giá trị hợp lý lượt này"))
        else:
            valued = True
            fair = _num(r.get("Giá trị hợp lý"))
            row["fair"] = round(fair) if fair else None          # so giá với đúng số hiện trên sheet
            row["confidence"] = r.get("Độ tin cậy") if fair else None
            row["verdict"] = r.get("Kết luận")
            if row["fair"] and close is not None:
                row["price_vs_fair_pct"] = round(_rel(close, row["fair"]), 2)
    elif tk in ctx["skipped"]:
        extra.append(("valuation_skipped", f"Chưa định giá lượt này: {ctx['skipped'][tk]}"))
    elif kind == "pref":
        extra.append(("pref_spac", "Cổ phiếu ưu đãi — KCI không định giá"
                      + (f"; công bố DART / tin xét theo cổ phiếu thường {rtk} {news_name}".rstrip()
                         if rtk and rtk != tk else "")))
    elif DP.is_pref_or_spac(tk, name, m.get("name")):
        extra.append(("pref_spac", "SPAC — KCI không định giá"))
    rk = ctx["risk"].get(tk) or {}
    stop_state = "invalid" if "stop" in p.get("invalid", set()) else ("set" if p.get("stop") is not None else "empty")
    row["alerts"] = alerts_for(
        close=close, cost=p.get("cost"), stop=p.get("stop"), target=p.get("target"), stop_state=stop_state,
        fair=row["fair"], confidence=row["confidence"], valued=valued,
        val_status=(r or {}).get("Trạng thái") or "", warns=DP._warn_list(r or {}) if valued else (),
        ma50=tr.get("ma50") if close is not None else None, ma200=tr.get("ma200") if close is not None else None,
        dart_rows=rk.get("dart"), dart_err=rk.get("dart_err"), news=rk.get("news"), news_err=rk.get("news_err"),
        name=news_name, today=today, pos_dates=(today, sd), extra=extra)
    return row



# ============================================================================ export
def cells_for(r: dict, at: str, sd: Optional[_dt.date], status: Optional[str] = None) -> dict:
    """Chữ cho cột B, I–O của sheet (tác vụ ghi nguyên văn, valueInputOption=RAW — không tự định dạng lại số).
    Phiên còn mở (status 'OPEN') → cột O ghi 'giá trong phiên' (cột I là giá trong phiên, chưa phải giá đóng cửa)."""
    tr = r.get("trend") or {}
    conf = CONF_VI.get(r.get("confidence") or "", "")
    lines = [f"{LEVEL_ICON[a['level']]} {a['text']}" for a in r.get("alerts") or []]
    lines += [f"⚠️ {e}" for e in r.get("errors") or []]
    if r.get("fair"):
        l_txt = _pct(r.get("price_vs_fair_pct")) + (f" · tin cậy {conf}" if conf else "")
    elif r.get("verdict"):
        l_txt = "KCI chưa công bố"
    else:
        l_txt = ""
    return {"B": r.get("name") or "",
            "I": _px(r["close"]) if r.get("close") is not None else "",
            "J": _pct(r["pnl_pct"]) if r.get("pnl_pct") is not None else "",
            "K": _px(r["fair"]) if r.get("fair") else ("chưa công bố" if r.get("verdict") else ""),
            "L": l_txt,
            "M": tr.get("text") if r.get("close") is not None else "",
            "N": "\n".join(lines),
            "O": at + (f" · {'giá trong phiên' if status == 'OPEN' else 'phiên'} {sd:%d/%m}" if sd else "")}


def export_payload(out: dict) -> dict:
    sd = out.get("session_date")
    at = out["now"].strftime("%d/%m/%Y %H:%M")
    rows = []
    counts = {lv: 0 for lv in LEVELS}
    rows_with = {lv: 0 for lv in LEVELS}
    for r in out["rows"]:
        lv_here = set()
        for a in r["alerts"]:
            counts[a["level"]] += 1
            lv_here.add(a["level"])
        for lv in lv_here:
            rows_with[lv] += 1
        rows.append(dict(r, cells=cells_for(r, at, sd, out.get("market_status"))))
    rf = out.get("rf") or {}
    payload = {
        "schema": SCHEMA, "run_status": "partial" if out["run_problems"] else "ok",
        "run_problems": list(out["run_problems"]), "notes": list(out.get("notes") or []),
        "at": at, "input_at": out.get("input_at"),
        "session_date": sd.isoformat() if sd else None, "market_status": out.get("market_status"),
        "rows": rows, "cleared_rows": list(out.get("cleared_rows") or []), "counts": counts, "rows_with": rows_with,
        "n_rows": len(rows), "n_errors": sum(1 for r in rows if r["errors"]),
        "dart_used": out.get("dart_used"), "dart_cap": out.get("dart_cap"),
        "rf": rf.get("value"), "rf_live": bool(rf.get("live")) if rf else None,
        "rules": {"near_stop_pct": NEAR_STOP_PCT, "loss_no_stop_pct": LOSS_NO_STOP_PCT, "above_fair_pct": ABOVE_FAIR_PCT,
                  "risk_days": RISK_DAYS,
                  "levels": list(LEVELS)},
        "disclaimer": DISCLAIMER,
    }
    return DP._clean(payload)


def summary_text(p: dict) -> str:
    c = p["counts"]
    sd = p.get("session_date") or "—"
    L = [f"📒 Theo dõi danh mục — phiên {sd} · chạy lúc {p['at']} · {p['n_rows']} dòng",
         f"🔴 {c['red']} · 🟡 {c['yellow']} · 🟢 {c['green']} · ℹ️ {c['info']} · DART {p.get('dart_used')}/"
         f"{p.get('dart_cap')} · trạng thái {p['run_status']}"]
    L += [f"⚠️ {x}" for x in p.get("run_problems") or []]
    L += [f"· {x}" for x in p.get("notes") or []]
    if p.get("cleared_rows"):
        L.append(f"Xóa ô bot (B, I–O) ở dòng trống: {', '.join(map(str, p['cleared_rows']))}")
    for r in p["rows"]:
        ce = r["cells"]
        L.append(f"— dòng {r['row']} · {r.get('ticker') or '?'} {ce['B']} · giá {ce['I'] or '—'} · lãi/lỗ "
                 f"{ce['J'] or '—'} · GTHL {ce['K'] or '—'} ({ce['L'] or '—'}) · {ce['M'] or '—'}")
        L += [f"     {x}" for x in ce["N"].split("\n") if x]
    L.append(p["disclaimer"])
    return "\n".join(L)


# ============================================================================ CLI
def _remove(path: Optional[str]) -> None:
    if path and os.path.exists(path):
        os.remove(path)               # không để file của lần trước bị đọc nhầm là kết quả lần này


def read_input(path: str):
    """→ (object, lỗi). Không in nội dung file (dữ liệu cá nhân)."""
    if not os.path.exists(path):
        return None, f"không có file {os.path.basename(path)}"
    try:
        if os.path.getsize(path) > MAX_INPUT_BYTES:
            return None, f"{os.path.basename(path)} quá lớn (> {MAX_INPUT_BYTES // 1000} KB)"
        with open(path, encoding="utf-8-sig") as f:           # nhận cả file có BOM
            return json.load(f), None
    except (OSError, ValueError) as ex:
        return None, f"không đọc được {os.path.basename(path)}: {type(ex).__name__}"


def main(argv=None) -> int:
    BH._env()
    ap = argparse.ArgumentParser(description="KCI theo dõi danh mục của anh (cảnh báo theo quy tắc)")
    ap.add_argument("--input", metavar="PATH", help=f"input JSON (mặc định {os.path.basename(INPUT_PATH)})")
    ap.add_argument("--export", metavar="PATH", help=f"ghi JSON ra PATH (mặc định {os.path.basename(EXPORT_PATH)})")
    ap.add_argument("--dry-run", action="store_true", help="in tóm tắt, không ghi gì")
    args = ap.parse_args(argv)
    now = GD.now_kst()
    src = args.input or INPUT_PATH
    export = None if args.dry_run else (args.export or EXPORT_PATH)
    if export and os.path.abspath(export) == os.path.abspath(src):
        _say("LƯỢT CHẠY HỎNG — export trùng đường dẫn input, không ghi gì")
        return 2
    _remove(export)                   # trước mọi bước: thoát 1 / 2 / danh mục trống không để lại export cũ
    obj, err = read_input(src)
    if err:
        _say(f"LƯỢT CHẠY HỎNG — không ghi gì: {err}")
        return 2
    try:
        parsed = parse_input(obj, GD.today_kst())
    except ValueError as ex:
        _say(f"LƯỢT CHẠY HỎNG — không ghi gì: {ex}")
        return 2
    out = watch(parsed, now, save=False)          # danh mục trống → không gọi mạng, export rows=[] + cleared_rows
    if out["fatal"]:
        _say("LƯỢT CHẠY HỎNG — không ghi export: " + "; ".join(out["fatal"]))
        return 2
    payload = export_payload(out)
    if args.dry_run:
        print(summary_text(payload))
        return 0
    BH._write_json_atomic(export, payload, indent=1, default=str)
    c = payload["counts"]
    print(f"EXPORT {export} · {payload['n_rows']} dòng" + (" (danh mục trống)" if not payload["n_rows"] else "")
          + f" · xóa ô bot {len(payload['cleared_rows'])} dòng · 🔴 {c['red']} 🟡 {c['yellow']} 🟢 {c['green']} "
          f"ℹ️ {c['info']} · DART {payload['dart_used']}/{payload['dart_cap']} · {payload['run_status']}")
    return 0


def _main_safe(argv=None) -> int:
    """main(); lỗi không mong đợi được in ra SAU KHI che khóa / token (như daily_pick)."""
    try:
        return main(argv)
    except Exception as e:
        import traceback
        print(GD.redact("".join(traceback.format_exception(type(e), e, e.__traceback__))), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(_main_safe())
