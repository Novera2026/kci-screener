"""portfolio_watch.py — theo dõi danh mục của anh (kín, không mạng; đồng hồ giả 17:05 KST 18/11/2026)."""
from __future__ import annotations

import ast
import datetime as dt
import json
import os

import pytest

import bot_hunt as BH
import dart_api as D
import daily_pick as DP
import growth as G
import guard as GD
import hotnews as H
import megatrend as MT
import peers as PR
import portfolio_watch as PW
import screen as SC

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UTC = dt.timezone.utc
NOW_UTC = dt.datetime(2026, 11, 18, 8, 5, tzinfo=UTC)          # 17:05 KST — khớp chỉ số giả của conftest
TODAY = dt.date(2026, 11, 18)
FORBIDDEN = ("nên mua", "nên bán", "hãy mua", "hãy bán", "mua thêm", "bán ngay", "cắt lỗ ngay", "chốt lời ngay")


# ---------------------------------------------------------------------------- đọc số / mã / ngày
@pytest.mark.parametrize("raw,want", [
    ("180.000", 180000.0), ("180,000", 180000.0), ("1.234.567", 1234567.0), ("1,234,567", 1234567.0),
    ("52.500,5", 52500.5), ("1,234.5", 1234.5), ("12,5", 12.5), ("0,5", 0.5), ("0.500", 0.5),
    ("1234.567", 1234.567), ("180 000", 180000.0), ("180 000", 180000.0), ("₩180,000", 180000.0),
    ("180.000đ", 180000.0), ("180,000원", 180000.0), (" 75.300 ", 75300.0), (180000, 180000.0),
    (52500.5, 52500.5), ("-5", -5.0), ("1 234,5", 1234.5), (" ₩ 180,000 ", 180000.0), ("180 000 000", 180000000.0),
    ("+5", 5.0),
])
def test_parse_number_vietnamese_and_english_formats(raw, want):
    assert PW.parse_number(raw) == (want, None)


@pytest.mark.parametrize("raw", [None, "", "  ", "-", "—"])
def test_parse_number_empty_cells(raw):
    assert PW.parse_number(raw) == (None, None)


@pytest.mark.parametrize("raw", ["abc", "1.23.4", "1,2,3", "12a", "1e5", "..", True, float("nan"), "1.000.00",
                                 "10%", "60000 70000", "+-5", "--5", "- 5", "1 2", "12 34", "180k", "18만"])
def test_parse_number_rejects_garbage(raw):
    v, err = PW.parse_number(raw)
    assert v is None and err


def test_parse_number_percent_is_explained():
    assert "%" in PW.parse_number("8%")[1]


@pytest.mark.parametrize("raw,want", [
    ("005930", "005930"), (5930, "005930"), ("5930", "005930"), (5930.0, "005930"), ("5930.0", "005930"),
    ("A005930", "005930"), ("005930.KS", "005930"), ("KRX:005930", "005930"), (" 000660 ", "000660"),
    ("0001A0", "0001A0"),
])
def test_parse_ticker_accepts_code_forms(raw, want):
    assert PW.parse_ticker(raw) == (want, None)


@pytest.mark.parametrize("raw", ["삼성전자", "abc", "1234567", "0", 0, -5, 59.5, True, "00593O!"])
def test_parse_ticker_rejects_bad(raw):
    tk, err = PW.parse_ticker(raw)
    assert tk is None and err and "Mã không hợp lệ" in err


def test_parse_date_formats_and_future():
    assert PW.parse_date("05/11/2026", TODAY) == (dt.date(2026, 11, 5), None)
    assert PW.parse_date("5/1/2026", TODAY) == (dt.date(2026, 1, 5), None)
    assert PW.parse_date("2026-11-05", TODAY) == (dt.date(2026, 11, 5), None)
    assert PW.parse_date("", TODAY) == (None, None)
    assert PW.parse_date("19/11/2026", TODAY)[1] == "ở tương lai"
    assert PW.parse_date("31/02/2026", TODAY)[0] is None
    assert PW.parse_date("hôm qua", TODAY)[0] is None


@pytest.mark.parametrize("raw", [46331, 46331.0, 46331.75, "46331", "2026. 11. 5", "2026. 11. 5.", "2026/11/05",
                                 "2026.11.05", "05/11/2026 00:00:00", "05/11/2026 9:30", "2026-11-05T00:00:00",
                                 "2026-11-05 00:00", " 5 / 11 / 2026 "])
def test_parse_date_sheet_forms(raw):
    assert PW.parse_date(raw, TODAY) == (dt.date(2026, 11, 5), None)


@pytest.mark.parametrize("raw", [19999, 80000, "05/11/26", True, float("nan"), "123456", "2026-13-01"])
def test_parse_date_rejects_ambiguous_or_out_of_range(raw):
    d, err = PW.parse_date(raw, TODAY)
    assert d is None and err


# ---------------------------------------------------------------------------- input
def _inp(rows, at="18/11/2026 17:00"):
    return {"at": at, "rows": rows}


def test_parse_input_validates_rows():
    rows = [
        {"row": 2, "ticker": "005930", "buy_date": "01/10/2026", "cost": "60.000", "qty": "10", "stop": "",
         "target": "80,000", "note": "ghi chú riêng"},
        {"row": 3, "ticker": "", "buy_date": "", "cost": None, "qty": None, "stop": None, "target": None,
         "note": "chỉ có ghi chú"},                                            # dòng trống → bỏ lặng lẽ
        {"row": 4, "ticker": "xyz", "cost": "1"},                              # mã sai → giữ để báo lại trên sheet
        {"row": 5, "ticker": "", "cost": "50.000"},                            # thiếu mã
        {"row": 2, "ticker": "000660"},                                        # trùng số dòng
        {"row": 1, "ticker": "Mã", "cost": "Giá vốn"},                         # dòng tiêu đề → bỏ lặng lẽ
        {"ticker": "000660"},                                                  # thiếu số dòng
        "không phải object",
        {"row": 6, "ticker": "005930", "cost": "abc", "stop": "-3", "qty": "0"},
        {"row": "7", "ticker": 660, "buy_date": "40/40/2026"},
    ]
    p = PW.parse_input(_inp(rows), TODAY)
    assert [r["row"] for r in p["rows"]] == [2, 4, 5, 6, 7]
    r2, r4, r5, r6, r7 = p["rows"]
    assert (r2["ticker"], r2["cost"], r2["qty"], r2["stop"], r2["target"]) == ("005930", 60000.0, 10.0, None, 80000.0)
    assert r2["buy_date"] == dt.date(2026, 10, 1) and not r2["errors"] and r2["dup_rows"] == [6]
    assert "note" not in r2                                                    # ghi chú không đi tiếp
    assert r4["ticker"] is None and "Mã không hợp lệ" in r4["errors"][0]
    assert r5["errors"] == ["Thiếu mã (cột A)"]
    assert r6["cost"] is None and r6["stop"] is None and r6["qty"] is None
    assert {"cost", "stop", "qty"} <= r6["invalid"] and len(r6["errors"]) == 3
    assert r7["ticker"] == "000660" and "buy_date" in r7["invalid"]
    joined = " | ".join(p["problems"])
    assert "Dòng sheet 2 xuất hiện hai lần" in joined
    assert "1 dòng thiếu / sai số dòng sheet" in joined and "Mã" not in joined
    assert "1 phần tử của 'rows' không phải object" in joined
    assert p["cleared_rows"] == [3]                                            # dòng trống → tác vụ xóa ô bot cũ


def test_parse_input_cleared_rows():
    rows = [{"row": 2, "ticker": "005930"}, {"row": 3}, {"row": "4", "ticker": " ", "cost": "-", "note": "đã bán"},
            {"row": 2}, {"ticker": ""}, {"row": 1}, {"row": 9, "ticker": None}, {"row": 9, "ticker": None}]
    p = PW.parse_input(_inp(rows), TODAY)
    assert p["cleared_rows"] == [3, 4, 9]                                      # dòng 2 đang có mã → không xóa
    assert p["problems"] == []                                                 # dòng trống / tiêu đề: lặng lẽ


def test_parse_input_keeps_first_50_rows_and_reports():
    rows = [{"row": i + 2, "ticker": f"{i + 1:05d}0", "cost": "10.000"} for i in range(57)]
    p = PW.parse_input(_inp(rows), TODAY)
    assert len(p["rows"]) == 50 and p["rows"][-1]["row"] == 51
    assert any("57 dòng" in x and "bỏ 7 dòng" in x and "dòng 52" in x for x in p["problems"])


def test_parse_input_rejects_wrong_shape():
    for bad in (None, [], {"rows": "x"}, {"at": "x"}):
        with pytest.raises(ValueError):
            PW.parse_input(bad, TODAY)


# ---------------------------------------------------------------------------- cảnh báo (thuần)
def _codes(alerts):
    return [a["code"] for a in alerts]


def _a(**k):
    k.setdefault("today", TODAY)
    return PW.alerts_for(**k)


def test_stop_hit_boundary_and_near_stop():
    assert _codes(_a(close=50000, stop=50000)) == ["stop_hit"]                 # đúng bằng mức cắt lỗ → 🔴
    a = _a(close=49000, stop=50000)
    assert a[0]["level"] == "red" and "≤ mức cắt lỗ anh đặt 50.000" in a[0]["text"] and "-2,0%" in a[0]["text"]
    assert _codes(_a(close=51500, stop=50000)) == ["near_stop"]                # đúng +3,0% → 🟡
    assert _codes(_a(close=50001, stop=50000)) == ["near_stop"]
    assert _codes(_a(close=51520, stop=50000)) == ["near_stop"]                # +3,04% hiện "3,0%" → 🟡
    assert _codes(_a(close=51530, stop=50000)) == []                           # +3,06% hiện "3,1%" → không
    t = _a(close=51000, stop=50000)[0]["text"]
    assert "2,0%" in t and "ngưỡng 3%" in t


def test_above_fair_boundary():
    assert _codes(_a(close=70000, fair=70000, valued=True, confidence="High")) == []
    a = _a(close=77000, fair=70000, valued=True, confidence="High")
    assert _codes(a) == ["above_fair"] and "+10,0%" in a[0]["text"]
    assert _codes(_a(close=77000, fair=None)) == []                            # chưa định giá → không so
    assert _codes(_a(close=70030, fair=70000, valued=True, confidence="High")) == []          # +0,04% hiện "+0,0%"
    assert _codes(_a(close=70070, fair=70000, valued=True, confidence="High")) == ["near_fair"]    # +0,1% → chỉ ℹ️
    assert _codes(_a(close=73430, fair=70000, valued=True, confidence="High")) == ["near_fair"]    # +4,9%
    assert _codes(_a(close=73500, fair=70000, valued=True, confidence="High")) == ["above_fair"]   # +5,0% → 🟡


def test_ma_breaks_boundary():
    assert _codes(_a(close=100, ma50=100, ma200=100)) == []                    # đúng bằng MA = chưa gãy
    assert _codes(_a(close=99, ma50=100, ma200=90)) == ["below_ma50"]
    assert _codes(_a(close=99, ma50=90, ma200=100)) == ["below_ma200"]
    a = _a(close=80, ma50=100, ma200=100)
    assert _codes(a) == ["below_ma50", "below_ma200"] and "-20,0%" in a[0]["text"]


def test_loss_without_stop_boundary():
    a = _a(close=90, cost=100)                                                 # đúng −10% (90/100 − 1 ≈ −0,0999…)
    assert _codes(a) == ["loss_no_stop"] and "anh chưa đặt mức cắt lỗ" in a[0]["text"]
    assert _codes(_a(close=90.004, cost=100)) == ["loss_no_stop"]             # −9,996% hiện "-10,0%" → 🟡
    assert "10,0%" in _a(close=90.004, cost=100)[0]["text"]
    assert _codes(_a(close=90.06, cost=100)) == []                             # −9,94% hiện "-9,9%" → không
    assert "loss_no_stop" not in _codes(_a(close=80, cost=100, stop=70, stop_state="set"))
    assert _codes(_a(close=80, cost=100, stop_state="invalid")) == []          # ô cắt lỗ SAI ≠ chưa đặt
    assert _codes(_a(close=120, cost=100)) == []


def test_target_hit_boundary():
    assert _codes(_a(close=80000, target=80000)) == ["target_hit"]
    assert _codes(_a(close=79999, target=80000)) == []
    assert _a(close=88000, target=80000)[0]["level"] == "green"


def _drow(report, date="20261110", tk="005930"):
    label, pol, sc = H.classify_dart(report)
    return {"date": date, "rcept_no": f"{date}{tk}{len(report)}", "ticker": tk, "name": "삼성전자", "report": report,
            "label": label, "pol": pol, "score": sc, "url": ""}


@pytest.mark.parametrize("report", ["전환사채권발행결정", "신주인수권부사채권발행결정", "유상증자결정",
                                    "소송등의제기ㆍ신청(일정금액이상의청구)", "횡령ㆍ배임혐의발생", "주권매매거래정지",
                                    "관리종목지정"])
def test_hard_dart_in_30_days_is_red(report):
    a = _a(close=100, dart_rows=[_drow(report)])
    assert _codes(a) == ["dart_risk"] and a[0]["level"] == "red" and "(10/11)" in a[0]["text"]


def test_dart_soft_positive_and_unchecked():
    sub = _drow("유상증자결정(자회사의주요경영사항)")                         # công ty con → chỉ lưu ý
    assert _codes(_a(close=100, dart_rows=[sub])) == ["dart_note"]
    pos_today = _drow("단일판매ㆍ공급계약체결", date="20261118")
    pos_old = _drow("단일판매ㆍ공급계약체결", date="20261117")
    a = _a(close=100, dart_rows=[pos_today], pos_dates=(TODAY,))
    assert _codes(a) == ["dart_positive"] and a[0]["level"] == "green"
    assert _codes(_a(close=100, dart_rows=[pos_old], pos_dates=(TODAY,))) == []
    a = _a(close=100, dart_rows=None, dart_err="DART đóng kết nối crtfc_key=abcdef123456")
    assert _codes(a) == ["risk_unchecked_dart"] and "abcdef123456" not in a[0]["text"]


def test_news_risk_and_notes():
    hard = [{"dt": "202611170900", "title": "삼성전자 투자경고 종목 지정", "url": "u"}]
    a = _a(close=100, news=hard, name="삼성전자")
    assert _codes(a) == ["news_risk"] and a[0]["level"] == "red" and "(17/11)" in a[0]["text"]
    relief = [{"dt": "202611170900", "title": "삼성전자 거래정지 해제", "url": "u"}]
    assert _codes(_a(close=100, news=relief, name="삼성전자")) == ["news_note"]
    old = [{"dt": "202610010900", "title": "삼성전자 유상증자 결정", "url": "u"}]   # > 30 ngày → không
    assert _codes(_a(close=100, news=old, name="삼성전자")) == []
    assert _codes(_a(close=100, news=None, news_err="không lấy được tin (Naver)")) == ["risk_unchecked_news"]


def test_valuation_info_alerts():
    assert _codes(_a(close=100, fair=150, confidence="Low", valued=True)) == ["low_confidence"]
    a = _a(close=100, fair=None, valued=True, val_status="⚪ Không công bố — mô hình lệch nhau quá xa")
    assert _codes(a) == ["fair_unpublished"] and "không qua cổng số" in a[0]["text"]
    a = _a(close=100, fair=150, confidence="Medium", valued=True,
           warns=["Lãi suất phi rủi ro (Rf)", "Đối chiếu DART ↔ Naver"])
    assert _codes(a) == ["data_warning"] and "Rf" not in a[0]["text"]          # ❌ chung cả lượt không lặp ở từng dòng
    assert _codes(_a(close=100, fair=None, valued=False)) == []
    assert _codes(_a(stop=90000, target=80000)) == ["stop_above_target"]


def test_alerts_sorted_red_yellow_green_info():
    a = _a(close=100, cost=200, stop=None, target=90, fair=80, confidence="Low", valued=True, ma50=120, ma200=130,
           dart_rows=[_drow("유상증자결정"), _drow("단일판매ㆍ공급계약체결", date="20261118")], pos_dates=(TODAY,),
           news=[{"dt": "202611170900", "title": "삼성전자 횡령 혐의", "url": "u"}], name="삼성전자",
           extra=[("dup_ticker", "x")])
    levels = [x["level"] for x in a]
    assert levels == sorted(levels, key=PW.LEVELS.index)
    assert _codes(a) == ["dart_risk", "news_risk", "above_fair", "below_ma50", "below_ma200", "loss_no_stop",
                         "target_hit", "dart_positive", "low_confidence", "dup_ticker"]
    assert all(set(x) == {"level", "code", "text"} for x in a)
    assert PW.sort_alerts([{"level": "info", "code": "a", "text": ""}, {"level": "red", "code": "b", "text": ""},
                           {"level": "green", "code": "c", "text": ""}, {"level": "yellow", "code": "d", "text": ""}]
                          ) == [{"level": "red", "code": "b", "text": ""}, {"level": "yellow", "code": "d", "text": ""},
                                {"level": "green", "code": "c", "text": ""}, {"level": "info", "code": "a", "text": ""}]


# ---------------------------------------------------------------------------- xu hướng (thuần)
def _bdays(end: dt.date, n: int) -> list[str]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= dt.timedelta(days=1)
    return out[::-1]


def _series(level: float, last: float, n: int = 300, end: dt.date = TODAY) -> dict:
    close = [float(level)] * (n - 1) + [float(last)]
    return {"date": _bdays(end, n), "open": close, "high": [c * 1.01 for c in close], "low": [c * 0.99 for c in close],
            "close": close, "volume": [1e5] * n}


def test_trend_of_labels_and_distance_from_high():
    up = PW.trend_of(_series(100, 120), 120)
    assert up["label"].startswith("📈 Tăng") and up["pct_vs_ma50"] > 0 and up["pct_vs_ma200"] > 0
    assert up["pct_from_hi52"] == pytest.approx((120 / 121.2 - 1) * 100, abs=1e-4)      # đỉnh = high phiên cuối
    assert "cách đỉnh 52T -1,0%" in up["text"]
    down = PW.trend_of(_series(100, 80), 80)
    assert down["label"].startswith("📉 Giảm") and down["pct_from_hi52"] == pytest.approx((80 / 101 - 1) * 100,
                                                                                            abs=1e-4)
    d = _series(100, 100)
    d["close"][-60:] = [90.0] * 60                                               # MA50 < MA200 → hồi phục
    d["close"][-1] = 95.0
    assert PW.trend_of(d, 95.0)["label"].startswith("↗️ Hồi phục")
    short = PW.trend_of(_series(100, 90, n=120), 90)
    assert short["ma200"] is None and "chưa đủ 200 phiên" in short["label"]
    assert PW.trend_of({}, 100)["label"] == "Chưa có nến ngày"
    assert PW.trend_of(_series(100, 100), None)["label"] == "Chưa có giá phiên"


# ---------------------------------------------------------------------------- lượt chạy (giả nguồn)
class _Reg:
    def __init__(self, df):
        self.df = df


NAMES = {"005930": "삼성전자", "000660": "SK하이닉스", "011200": "HMM", "005935": "삼성전자우"}


@pytest.fixture
def offline(fake_market, monkeypatch, tmp_path):
    """Mọi nguồn của portfolio_watch là bản giả; input / export nằm trong tmp_path."""
    import pandas as pd

    import screener
    monkeypatch.setattr(GD, "_now_utc", lambda: NOW_UTC)
    monkeypatch.setattr(BH, "_env", lambda: None)                         # không nạp .env thật
    names = dict(NAMES)
    names.update({f"{i:05d}0": f"가상{i:03d}" for i in range(1, 61)})
    df = pd.DataFrame([{"ticker": t, "name_kr": n, "name_en": n, "market": "KOSPI", "industry_kr": "반도체",
                        "sector": None, "theme": "", "group": None} for t, n in names.items()])
    feed = {"price": {}, "no_rt": set(), "level": {}, "disc": {}, "news": {}, "fair": {}, "conf": {}, "val": {},
            "disc_per_call": 0, "val_per_call": 0, "boom": None, "val_calls": [], "disc_calls": [],
            "row_price": {},            # giá ở dòng fetch_many khác giá nến (giá realtime / giá cũ không realtime)
            "bad_mkt": set(),           # dòng Naver lỗi nguồn (fetch_ok False, P/E / vốn hóa trống)
            "candle_end": {},           # nến ngày mới nhất KHÁC ngày phiên
            "no_daily": set(), "control": {"005930": 70000.0}, "disc_pages": [], "val_seen": [], "news_calls": []}
    monkeypatch.setattr(screener, "TickerRegistry", lambda *a, **k: _Reg(df))

    def fetch_many(tks, registry=None, prefer="naver", **k):
        if feed["boom"]:
            raise feed["boom"]
        out = []
        for t in tks:
            p = feed["row_price"].get(t, feed["price"].get(t, 10000.0))
            src = "naver" if t in feed["no_rt"] else "naver+rt"
            bad = t in feed["bad_mkt"]
            out.append({"ticker": t, "name": names.get(t), "price": p, "industry_kr": "반도체",
                        "per": None if bad else 10.0, "pbr": None if bad else 1.0,
                        "market_cap": None if bad else 1e13, "source": src, "fetch_ok": p is not None and not bad})
        return out, []

    def fetch_daily(symbol, cal_days=560):
        p = feed["price"].get(symbol, 10000.0)
        if p is None or symbol in feed["no_daily"]:
            return {}
        return _series(feed["level"].get(symbol, p), p, end=feed["candle_end"].get(symbol, TODAY))

    def disclosures(tk, days=30, max_pages=None):       # mặc định khác 3: test bắt được nơi gọi quên truyền trần trang
        feed["disc_calls"].append(tk)
        feed["disc_pages"].append(max_pages)
        if feed["disc_per_call"]:
            D.budget_take(feed["disc_per_call"])
        return feed["disc"].get(tk) or ([], None)

    def fetch_news(tk, n=30):
        feed["news_calls"].append(tk)
        if tk in feed["news"]:
            return [dict(x) for x in feed["news"][tk]]
        return [{"dt": "202611170900", "title": f"{names.get(tk, tk)} 신제품 공개", "office": "t", "url": "u"}]

    def analyze_one(tk, row, universe_rows, a, registry, kospi_weekly, save=True, peers=None, feeds=None):
        feed["val_calls"].append((tk, save))
        feed["val_seen"].append({"tk": tk, "price": row["price"], "peers": peers, "feeds": feeds})
        if feed["val_per_call"]:
            D.budget_take(feed["val_per_call"])
        fair = feed["fair"].get(tk, row["price"] * 1.25)
        rf_bad = ((feeds or {}).get("rf") or {}).get("ok") is False       # như deep_stage: Rf ❌ → hạ Low
        r = {"Mã": tk, "Tên": row.get("name"), "Giá": row["price"], "Giá trị hợp lý": fair,
             "Chênh %": (fair / row["price"] - 1) * 100 if fair else None,
             "Độ tin cậy": ("Low" if rf_bad else feed["conf"].get(tk, "Medium")) if fair else "—",
             "Trạng thái": "🟢 công bố" if fair else "⚪ Không công bố — mô hình lệch nhau",
             "Kết luận": "🟢 Rẻ hơn giá trị ước tính và chất lượng tốt — đáng nghiên cứu sâu" if fair
             else "⚪ Chưa đủ cơ sở định giá — mô hình lệch nhau", "Cảnh báo dữ liệu": ""}
        r.update(feed["val"].get(tk) or {})
        return r

    monkeypatch.setattr(screener, "fetch_many", fetch_many)
    monkeypatch.setattr(screener, "fetch_weekly_closes", lambda s: [2500.0 + i for i in range(78)])
    monkeypatch.setattr(G, "fetch_daily", fetch_daily)
    monkeypatch.setattr(G, "fetch_news", fetch_news)
    monkeypatch.setattr(DP, "company_disclosures", disclosures)
    monkeypatch.setattr(SC, "analyze_one", analyze_one)
    monkeypatch.setattr(PR, "peer_rows_batch",
                        lambda items, reg, have=None, **k: {t: [{"ticker": f"peer-{t}"}] for t, _ in items})
    monkeypatch.setattr(screener, "fetch_live_prices",
                        lambda tks: {t: feed["control"][t] for t in tks if feed["control"].get(t)})
    feed["inp"] = str(tmp_path / "portfolio_input.json")
    feed["exp"] = str(tmp_path / "portfolio_export.json")
    return feed


def _write(feed, rows, at="18/11/2026 17:00"):
    with open(feed["inp"], "w", encoding="utf-8") as f:
        json.dump(_inp(rows, at), f, ensure_ascii=False)


def _run(feed, *extra):
    return PW._main_safe(["--input", feed["inp"], "--export", feed["exp"], *extra])


def _load(feed):
    with open(feed["exp"], encoding="utf-8") as f:
        return json.load(f)


THREE = [
    {"row": 2, "ticker": "005930", "buy_date": "01/10/2026", "cost": "60.000", "qty": "10", "stop": "56.000",
     "target": "", "note": "BÍ MẬT-ghi-chú"},
    {"row": 3, "ticker": "000660", "buy_date": "", "cost": "150,000", "qty": "2", "stop": "", "target": "160.000",
     "note": ""},
    {"row": 4, "ticker": "011200", "buy_date": "", "cost": "30.000", "qty": "5", "stop": "", "target": "",
     "note": ""},
]


def test_end_to_end_export(offline, capsys):
    f = offline
    f["price"].update({"005930": 55000.0, "000660": 180000.0, "011200": 20000.0})
    f["level"].update({"011200": 25000.0})                                          # dưới MA50 / MA200
    f["fair"].update({"000660": 150000.0})                                         # giá > GTHL
    f["disc"]["011200"] = ([_drow("전환사채권발행결정", tk="011200")], None)
    _write(f, THREE)
    assert _run(f) == 0
    p = _load(f)
    assert p["schema"] == "portfolio_watch/1" and p["run_status"] == "ok" and p["run_problems"] == []
    assert p["session_date"] == "2026-11-18" and p["at"] == "18/11/2026 17:05"
    assert p["disclaimer"] == PW.DISCLAIMER and "không phải khuyến nghị mua bán" in p["disclaimer"]
    r2, r3, r4 = p["rows"]
    assert set(r2) >= {"row", "ticker", "name", "close", "pnl_pct", "fair", "price_vs_fair_pct", "confidence",
                       "verdict", "trend", "alerts", "errors", "cells"}
    assert (r2["row"], r2["name"], r2["close"], r2["pnl_pct"]) == (2, "삼성전자", 55000.0, -8.33)
    assert [a["code"] for a in r2["alerts"]] == ["stop_hit"]
    assert r2["fair"] == 68750 and r2["price_vs_fair_pct"] == -20.0 and r2["confidence"] == "Medium"
    assert [a["code"] for a in r3["alerts"]] == ["above_fair", "target_hit"]
    assert r3["price_vs_fair_pct"] == 20.0
    assert [a["code"] for a in r4["alerts"]] == ["dart_risk", "below_ma50", "below_ma200", "loss_no_stop"]
    assert p["counts"] == {"red": 2, "yellow": 4, "green": 1, "info": 0}
    assert p["rows_with"] == {"red": 2, "yellow": 2, "green": 1, "info": 0}
    c = r2["cells"]
    assert (c["B"], c["I"], c["J"], c["K"]) == ("삼성전자", "55.000", "-8,3%", "68.750")
    assert c["L"] == "-20,0% · tin cậy Trung bình" and c["N"].startswith("🔴 Giá 55.000 ≤ mức cắt lỗ anh đặt 56.000")
    assert c["O"] == "18/11/2026 17:05 · phiên 18/11" and c["M"].startswith("📈 Tăng · MA50 +0,0% · MA200 +0,0%")
    assert r4["cells"]["N"].split("\n")[0].startswith("🔴 Công bố DART rủi ro")
    assert all(save is False for _, save in f["val_calls"])                        # không ghi hồ sơ dossiers/
    raw = open(f["exp"], encoding="utf-8").read()
    assert "BÍ MẬT" not in raw and "qty" not in raw                                # ghi chú / số lượng không đi ra
    out = capsys.readouterr()
    assert "EXPORT" in out.out and "BÍ MẬT" not in out.out + out.err


def test_dry_run_writes_nothing_and_keeps_old_export(offline, capsys):
    f = offline
    _write(f, THREE)
    with open(f["exp"], "w") as fh:
        fh.write("{}")
    assert _run(f, "--dry-run") == 0
    assert open(f["exp"]).read() == "{}"
    out = capsys.readouterr().out
    assert "📒 Theo dõi danh mục" in out and "dòng 2 · 005930 삼성전자" in out and PW.DISCLAIMER in out
    before = os.path.exists(PW.EXPORT_PATH) and os.path.getmtime(PW.EXPORT_PATH)
    assert PW._main_safe(["--input", f["inp"], "--dry-run"]) == 0                  # không --export: cũng không ghi
    assert (os.path.exists(PW.EXPORT_PATH) and os.path.getmtime(PW.EXPORT_PATH)) == before


def test_health_gate_no_session_price_majority_exits_2(offline, capsys):
    f = offline
    f["price"].update({"005930": None, "000660": None})
    _write(f, THREE)
    with open(f["exp"], "w") as fh:
        fh.write('{"stale": true}')
    assert _run(f) == 2
    assert not os.path.exists(f["exp"])                                            # export cũ bị xóa
    assert "LƯỢT CHẠY HỎNG" in capsys.readouterr().err


def test_health_gate_half_missing_still_writes(offline):
    f = offline
    f["price"]["005930"] = None                                                     # 1/2 = 50% → chưa vượt
    _write(f, THREE[:2])
    assert _run(f) == 0
    p = _load(f)
    assert p["run_status"] == "partial" and any("1/2 mã không có giá phiên" in x for x in p["run_problems"])
    r2 = p["rows"][0]
    assert r2["close"] is None and any("Không có giá phiên" in e for e in r2["errors"])
    assert "stop_hit" not in [a["code"] for a in r2["alerts"]]


def test_stale_price_without_realtime_falls_back_to_candle_or_missing(offline):
    f = offline
    f["no_rt"].update({"005930", "000660"})
    f["price"].update({"005930": 50000.0, "000660": 150000.0})
    _write(f, THREE[:2])
    assert _run(f) == 0
    r = _load(f)["rows"]
    assert r[0]["close"] == 50000.0 and r[0]["close_source"] == "nến ngày Naver"  # nến đúng ngày phiên


def test_indices_missing_exits_2(offline, monkeypatch, capsys):
    f = offline
    monkeypatch.setattr(MT, "market_indices", lambda *a, **k: [])
    _write(f, THREE)
    with open(f["exp"], "w") as fh:
        fh.write("{}")
    assert _run(f) == 2 and not os.path.exists(f["exp"])
    assert "chỉ số KOSPI" in capsys.readouterr().err


def test_empty_input_writes_cleared_rows_without_network(offline, monkeypatch, capsys):
    f = offline
    import screener
    monkeypatch.setattr(MT, "market_indices", lambda *a, **k: pytest.fail("danh mục trống không được gọi mạng"))
    monkeypatch.setattr(screener, "fetch_many", lambda *a, **k: pytest.fail("danh mục trống không được gọi mạng"))
    _write(f, [{"row": 2, "ticker": "", "cost": ""}, {"row": 3, "note": "đã bán hết"}])
    with open(f["exp"], "w") as fh:
        fh.write('{"stale": true}')
    assert _run(f) == 0
    p = _load(f)
    assert p["rows"] == [] and p["cleared_rows"] == [2, 3] and p["n_rows"] == 0 and p["run_status"] == "ok"
    assert "stale" not in p and any("Danh mục trống" in x for x in p["notes"])
    assert "danh mục trống" in capsys.readouterr().out
    assert _run(f, "--dry-run") == 0
    assert "Xóa ô bot (B, I–O) ở dòng trống: 2, 3" in capsys.readouterr().out


@pytest.mark.parametrize("content", ["{không phải json", json.dumps({"rows": "x"}), json.dumps([1, 2])])
def test_bad_input_exits_2(offline, content, capsys):
    f = offline
    with open(f["inp"], "w", encoding="utf-8") as fh:
        fh.write(content)
    assert _run(f) == 2 and not os.path.exists(f["exp"])
    assert "LƯỢT CHẠY HỎNG" in capsys.readouterr().err


def test_missing_input_exits_2(offline, capsys):
    assert _run(offline) == 2
    assert "không có file portfolio_input.json" in capsys.readouterr().err


def test_unexpected_error_exits_1_redacted(offline, monkeypatch, capsys):
    f = offline
    key = "zz" + "9" * 38
    monkeypatch.setenv("DART_API_KEY", key)
    f["boom"] = RuntimeError(f"GET /api/list.json?crtfc_key={key}&x=1 failed")
    _write(f, THREE)
    assert _run(f) == 1 and not os.path.exists(f["exp"])
    err = capsys.readouterr().err
    assert key not in err and "RuntimeError" in err


def test_unknown_ticker_not_counted_in_health_gate(offline):
    f = offline
    f["price"]["999990"] = None
    _write(f, THREE[:1] + [{"row": 9, "ticker": "999990", "cost": "1.000"}])
    assert _run(f) == 0
    p = _load(f)
    bad = p["rows"][1]
    assert bad["close"] is None and "Không tìm thấy mã 999990" in bad["errors"][0]
    assert bad["cells"]["N"].startswith("⚠️ Không tìm thấy mã")
    assert any("không có trong danh mục mã KRX" in x for x in p["run_problems"])


def test_invalid_rows_are_written_back_with_errors(offline):
    f = offline
    _write(f, THREE[:1] + [{"row": 5, "ticker": "abc"}, {"row": 6, "ticker": "005930", "cost": "100.000",
                                                         "stop": "8%"}])
    assert _run(f) == 0
    rows = _load(f)["rows"]
    assert [r["row"] for r in rows] == [2, 5, 6]
    assert rows[1]["ticker"] is None and rows[1]["cells"]["N"] == "⚠️ Mã không hợp lệ: 'abc'"
    assert any("Mức cắt lỗ '8%'" in e for e in rows[2]["errors"])
    assert "loss_no_stop" not in [a["code"] for a in rows[2]["alerts"]]
    assert any(a["code"] == "dup_ticker" for a in rows[2]["alerts"])


def test_pref_share_not_valued(offline):
    f = offline
    _write(f, [{"row": 2, "ticker": "005935", "cost": "10.000"}])
    assert _run(f) == 0
    r = _load(f)["rows"][0]
    assert r["fair"] is None and not f["val_calls"]
    assert [a["code"] for a in r["alerts"]] == ["pref_spac"]


def test_valuation_error_hides_fair(offline):
    f = offline
    f["val"]["005930"] = {"Cảnh báo dữ liệu": "BCTC đầy đủ DART: lỗi mạng"}
    f["conf"]["000660"] = "Low"
    f["fair"]["011200"] = None
    _write(f, THREE)
    assert _run(f) == 0
    p = _load(f)
    r2, r3, r4 = p["rows"]
    assert any("1/3 mã định giá lỗi" in x for x in p["run_problems"]) and p["run_status"] == "partial"
    assert any("ô K ghi 'chưa công bố'" in x for x in p["notes"])
    assert r2["fair"] is None and r2["verdict"] is None
    assert "valuation_error" in [a["code"] for a in r2["alerts"]]
    assert "low_confidence" in [a["code"] for a in r3["alerts"]]
    assert r4["fair"] is None and r4["cells"]["K"] == "chưa công bố"
    assert "fair_unpublished" in [a["code"] for a in r4["alerts"]]


def test_dart_cap_150_per_run(offline):
    f = offline
    f["disc_per_call"], f["val_per_call"] = 1, 6
    rows = [{"row": i + 2, "ticker": f"{i + 1:05d}0", "cost": "10.000"} for i in range(50)]
    _write(f, rows)
    assert _run(f) == 0
    p = _load(f)
    assert D.budget_used() <= PW.DART_CAP and p["dart_used"] == D.budget_used() and p["dart_cap"] == 150
    assert len(f["disc_calls"]) == 50                                              # kiểm rủi ro đủ 50 mã
    skipped = [r for r in p["rows"] if any(a["code"] == "valuation_skipped" for a in r["alerts"])]
    assert skipped and len(f["val_calls"]) + len(skipped) == 50
    assert any("chưa định giá: hết trần DART" in x for x in p["run_problems"])


def test_corp_map_warmed_once_before_parallel_risk_checks(offline, monkeypatch):
    """corp_code_of ở luồng khác không chờ bản đang tải → nạp danh mục một lần ở luồng chính trước khi chạy song song."""
    import threading
    f = offline
    events = []
    monkeypatch.setenv("DART_API_KEY", "test-key-123456")
    monkeypatch.setattr(D, "corp_code_of", lambda tk: events.append(("corp", tk, threading.current_thread().name))
                        or "00000000")
    real = DP.company_disclosures
    monkeypatch.setattr(DP, "company_disclosures", lambda tk, days=30, max_pages=3: events.append(("disc", tk, ""))
                        or real(tk, days, max_pages))
    _write(f, THREE)
    assert _run(f) == 0
    assert events[0] == ("corp", "005930", "MainThread")
    assert [e[0] for e in events].count("corp") == 1 and len([e for e in events if e[0] == "disc"]) == 3


def test_trend_text_shows_only_extended_stage():
    d = _series(100, 100)
    d["close"] = [100.0 + i for i in range(300)]                                 # tăng đều → RSI 100 → 🔥
    d["high"] = [c * 1.01 for c in d["close"]]
    d["low"] = [c * 0.99 for c in d["close"]]
    t = PW.trend_of(d, d["close"][-1])
    assert t["stage"].startswith("🔥") and "🔥 Đã chạy xa (" in t["text"]
    calm = _series(100, 100)
    calm["close"] = [100.0 + (i % 2) for i in range(300)]                       # dao động quanh nền → 🌱 Sớm
    calm["high"] = [c * 1.01 for c in calm["close"]]
    calm["low"] = [c * 0.99 for c in calm["close"]]
    t2 = PW.trend_of(calm, calm["close"][-1])
    assert t2["stage"] == "🌱 Sớm" and "Sớm" not in t2["text"] and "🔥" not in t2["text"]


def test_input_age_and_session_notes(offline):
    f = offline
    _write(f, THREE[:1], at="10/11/2026 09:00")
    assert _run(f) == 0
    p = _load(f)
    assert any("cũ hơn 26 giờ" in x for x in p["run_problems"])


# ---------------------------------------------------------------------------- riêng tư / lời lẽ / đồng hồ
def test_gitignore_keeps_holdings_private():
    lines = {ln.strip() for ln in open(os.path.join(ROOT, ".gitignore"), encoding="utf-8")}
    assert {"portfolio_input.json", "portfolio_export.json", ".tmp_*"} <= lines     # .tmp_*: file tạm ghi nguyên tử
    assert os.path.basename(PW.INPUT_PATH) == "portfolio_input.json"
    assert os.path.basename(PW.EXPORT_PATH) == "portfolio_export.json"
    assert os.path.dirname(PW.INPUT_PATH) == ROOT == os.path.dirname(PW.EXPORT_PATH)


def test_wording_is_informational(offline):
    f = offline
    f["price"].update({"005930": 55000.0, "000660": 180000.0, "011200": 20000.0})
    f["level"]["011200"] = 25000.0
    f["fair"]["000660"] = 150000.0
    f["disc"]["011200"] = ([_drow("유상증자결정", tk="011200"), _drow("단일판매ㆍ공급계약체결", "20261118", "011200")],
                           None)
    f["news"]["005930"] = [{"dt": "202611170900", "title": "삼성전자 거래정지 해제", "url": "u"}]
    _write(f, THREE + [{"row": 5, "ticker": "000660", "stop": "190.000", "target": "170.000"}])
    assert _run(f) == 0
    p = _load(f)
    texts = [a["text"] for r in p["rows"] for a in r["alerts"]] + [r["cells"]["N"] for r in p["rows"]]
    texts += [p["disclaimer"]] + p["notes"] + p["run_problems"]
    assert len({a["code"] for r in p["rows"] for a in r["alerts"]}) >= 9
    blob = "\n".join(texts).lower()
    assert not [w for w in FORBIDDEN if w in blob]
    src = open(os.path.join(ROOT, "portfolio_watch.py"), encoding="utf-8").read().lower()
    assert not [w for w in FORBIDDEN if w in src]


def test_no_naive_clock_in_module():
    tree = ast.parse(open(os.path.join(ROOT, "portfolio_watch.py"), encoding="utf-8").read())
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            oname = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
            if oname in ("datetime", "date") and node.func.attr in ("now", "today", "utcnow"):
                bad.append(node.lineno)
    assert not bad, f"dùng guard.now_kst()/today_kst() thay cho giờ máy chủ: dòng {bad}"


# ---------------------------------------------------------------------------- rà soát 01/12: quy tắc dự án chạy trọn đường
def _codes_of(row):
    return [a["code"] for a in row["alerts"]]


def _indices(status="CLOSE", codes=("KOSPI", "KOSDAQ")):
    return lambda *a, **k: [{"code": c, "price": 2500.0, "status": status, "at": "2026-11-18T15:30:00+09:00"}
                            for c in codes]


def test_valuation_gets_session_price_peers_and_rf_flag(offline, monkeypatch):
    """analyze_one nhận giá phiên vừa lấy (không phải giá cũ của dòng Naver), bộ đối thủ chuẩn của peer_rows_batch, và
    feeds['rf'] ❌ khi Rf không lấy trực tiếp (→ Low ở mọi dòng) — cổng không bị nới lặng lẽ."""
    import screener
    f = offline
    monkeypatch.setattr(screener, "rf_for_valuation",
                        lambda: {"value": 0.04, "source": "FRED", "asof": "", "live": False, "note": "Rf dự phòng FRED"})
    f["no_rt"].add("005930")
    f["price"]["005930"] = 50000.0                   # nến ngày đúng phiên
    f["row_price"]["005930"] = 49000.0               # giá không realtime của dòng Naver
    _write(f, THREE)
    assert _run(f) == 0
    p = _load(f)
    seen = {x["tk"]: x for x in f["val_seen"]}
    assert set(seen) == {"005930", "000660", "011200"}
    assert seen["005930"]["price"] == 50000.0 and p["rows"][0]["close"] == 50000.0
    assert all(x["peers"] == [{"ticker": f"peer-{x['tk']}"}] for x in f["val_seen"])
    assert all(((x["feeds"] or {}).get("rf") or {}).get("ok") is False for x in f["val_seen"])
    assert all("low_confidence" in _codes_of(r) for r in p["rows"])
    assert p["rf_live"] is False and p["run_status"] == "partial"
    assert any("Rf dự phòng FRED" in x and "tin cậy Thấp" in x for x in p["run_problems"])


def test_disclosures_capped_at_3_pages(offline):
    f = offline
    _write(f, THREE)
    assert _run(f) == 0
    assert sorted(f["disc_calls"]) == ["000660", "005930", "011200"] and f["disc_pages"] == [3, 3, 3]


def test_dart_positive_today_end_to_end(offline):
    f = offline
    f["disc"]["005930"] = ([_drow("단일판매ㆍ공급계약체결", date="20261118")], None)
    _write(f, THREE[:1])
    assert _run(f) == 0
    r = _load(f)["rows"][0]
    assert "dart_positive" in _codes_of(r) and "🟢 Công bố DART tích cực hôm nay" in r["cells"]["N"]


def test_open_session_is_a_note_and_marked_in_cells(offline, monkeypatch):
    """Giữa phiên: không 'partial' chỉ vì phiên mở; cột O ghi 'giá trong phiên'; không so giá realtime với nến dở."""
    f = offline
    monkeypatch.setattr(MT, "market_indices", _indices("OPEN"))
    f["row_price"]["005930"] = 10500.0
    _write(f, THREE[:1])
    assert _run(f) == 0
    p = _load(f)
    assert p["market_status"] == "OPEN" and p["run_status"] == "ok" and p["run_problems"] == []
    assert p["notes"][0].startswith("phiên còn mở")
    r = p["rows"][0]
    assert r["cells"]["O"] == "18/11/2026 17:05 · giá trong phiên 18/11" and r["cells"]["I"] == "10.500"
    assert "price_mismatch" not in _codes_of(r)


def test_close_session_price_mismatch(offline):
    f = offline
    f["row_price"]["005930"] = 10500.0               # realtime 10.500 ≠ nến ngày cùng phiên 10.000
    _write(f, THREE[:1])
    assert _run(f) == 0
    r = _load(f)["rows"][0]
    assert r["close"] == 10500.0 and r["close_source"] == "Naver realtime"
    a = [x for x in r["alerts"] if x["code"] == "price_mismatch"]
    assert a and "+5,0%" in a[0]["text"] and r["cells"]["O"].endswith("· phiên 18/11")


def test_stale_candle_without_realtime_is_not_a_session_price(offline):
    """Không có giá realtime, nến mới nhất là phiên trước → KHÔNG dùng nến cũ làm giá phiên (giá luôn mới)."""
    f = offline
    f["no_rt"].add("005930")
    f["candle_end"]["005930"] = dt.date(2026, 11, 17)
    f["disc"]["005930"] = ([_drow("횡령ㆍ배임혐의발생")], None)
    _write(f, THREE)
    assert _run(f) == 0
    p = _load(f)
    r = p["rows"][0]
    assert r["close"] is None and any("Không có giá phiên 18/11" in e for e in r["errors"])
    assert "stop_hit" not in _codes_of(r) and "dart_risk" in _codes_of(r)              # DART vẫn kiểm
    assert "005930" not in [t for t, _ in f["val_calls"]]
    assert any("1/3 mã không có giá phiên" in x for x in p["run_problems"])


def test_kosdaq_index_missing_is_reported(offline, monkeypatch):
    f = offline
    monkeypatch.setattr(MT, "market_indices", _indices(codes=("KOSPI",)))
    _write(f, THREE[:1])
    assert _run(f) == 0
    assert any("KOSDAQ" in x for x in _load(f)["run_problems"])


def test_naver_error_row_not_valued(offline):
    """Dòng Naver lỗi nguồn (fetch_ok False): giá lấy từ nến đúng phiên, nhưng KHÔNG định giá trên P/E, vốn hóa lỗi
    (như daily_pick / bot_hunt)."""
    f = offline
    f["bad_mkt"].add("005930")
    _write(f, THREE)
    assert _run(f) == 0
    p = _load(f)
    r = p["rows"][0]
    assert "005930" not in [t for t, _ in f["val_calls"]] and r["fair"] is None
    assert r["close"] == 10000.0 and r["close_source"] == "nến ngày Naver"
    assert any(a["code"] == "valuation_skipped" and "Naver lỗi" in a["text"] for a in r["alerts"])
    assert any("1 mã chưa định giá: dữ liệu thị trường Naver lỗi" in x for x in p["run_problems"])


def test_kind_of_pref_and_non_stock():
    known = {"005930", "001040", "00104K"}
    assert PW._kind_of("005930", known) == ("stock", "005930")
    assert PW._kind_of("005935", known) == ("pref", "005930")
    assert PW._kind_of("00104K", known) == ("pref", "001040")
    assert PW._kind_of("37550L", known) == ("other", None)
    assert PW._kind_of("069500", known) == ("other", None)


def test_etf_not_checked_or_valued(offline):
    f = offline
    f["price"]["069500"] = 41000.0
    _write(f, THREE[:1] + [{"row": 3, "ticker": "069500", "cost": "40.000"}])
    assert _run(f) == 0
    p = _load(f)
    r = p["rows"][1]
    assert "069500" not in f["disc_calls"] + f["news_calls"] + [t for t, _ in f["val_calls"]]
    assert _codes_of(r) == ["not_stock"] and r["close"] == 41000.0 and r["cells"]["J"] == "+2,5%"
    assert r["cells"]["K"] == "" and p["run_status"] == "ok"


def test_missing_daily_candles_reported(offline):
    f = offline
    f["no_daily"].update({"005930", "000660", "011200"})
    _write(f, THREE)
    assert _run(f) == 0
    p = _load(f)
    assert p["run_status"] == "partial" and any("3/3 mã không có nến ngày" in x for x in p["run_problems"])
    assert all("trend_missing" in _codes_of(r) for r in p["rows"])
    assert all(r["cells"]["M"] == "Chưa có nến ngày" for r in p["rows"])


def test_pref_share_checked_via_common_share(offline):
    """Ưu đãi 005935: DART / tin kiểm theo 005930 (tên 삼성전자) — một lượt cho cả hai dòng."""
    f = offline
    f["news"]["005930"] = [{"dt": "202611170900", "title": "삼성전자 횡령 혐의 수사", "url": "u"}]
    f["disc"]["005930"] = ([_drow("유상증자결정")], None)
    _write(f, [{"row": 2, "ticker": "005935", "cost": "10.000"}, {"row": 3, "ticker": "005930", "cost": "10.000"}])
    assert _run(f) == 0
    p = _load(f)
    pref, com = p["rows"]
    assert f["disc_calls"] == ["005930"] and f["news_calls"] == ["005930"]
    assert _codes_of(pref)[:2] == ["dart_risk", "news_risk"] and _codes_of(com)[:2] == ["dart_risk", "news_risk"]
    assert "005930 삼성전자" in next(a["text"] for a in pref["alerts"] if a["code"] == "pref_spac")
    assert [t for t, _ in f["val_calls"]] == ["005930"] and p["run_status"] == "ok"


def test_small_portfolio_without_price_still_writes_risk(offline):
    """1 mã ngừng giao dịch (không giá) không làm hỏng lượt chạy khi mã đối chứng vẫn có giá: 🔴 DART vẫn tới sheet."""
    f = offline
    f["price"]["005930"] = None
    f["disc"]["005930"] = ([_drow("주권매매거래정지")], None)
    _write(f, THREE[:1])
    assert _run(f) == 0
    p = _load(f)
    r = p["rows"][0]
    assert r["close"] is None and "dart_risk" in _codes_of(r)
    assert any("1/1 mã không có giá phiên" in x for x in p["run_problems"])


def test_small_portfolio_naver_down_exits_2(offline, capsys):
    f = offline
    f["price"]["005930"] = None
    f["control"] = {}
    _write(f, THREE[:1])
    assert _run(f) == 2 and not os.path.exists(f["exp"])
    assert "mã đối chứng 005930" in capsys.readouterr().err


def test_implausible_cells_get_check_note(offline):
    """Ô gõ nhầm → 🔴 / 🟢 vẫn theo quy tắc, nhưng có thêm ℹ️ nhắc kiểm lại ô."""
    f = offline
    f["price"]["005930"] = 196000.0
    _write(f, [{"row": 2, "ticker": "005930", "cost": "1.960.000", "stop": "5.000.000", "target": "1.000"},
               {"row": 3, "ticker": "005930", "cost": 180, "stop": "190.000", "target": "250.000"}])
    assert _run(f) == 0
    r2, r3 = _load(f)["rows"]
    c2 = [a["text"] for a in r2["alerts"] if a["code"] == "input_check"]
    assert len(c2) == 3 and c2[1].startswith("Ô F (Mức cắt lỗ) 5.000.000 lệch xa giá 196.000 — anh kiểm lại")
    assert {"stop_hit", "target_hit"} <= set(_codes_of(r2))
    c3 = [a["text"] for a in r3["alerts"] if a["code"] == "input_check"]
    assert len(c3) == 1 and c3[0].startswith("Ô D (Giá vốn) 180 lệch xa giá")


def test_input_with_bom_is_read(offline):
    f = offline
    with open(f["inp"], "w", encoding="utf-8-sig") as fh:
        json.dump(_inp(THREE[:1]), fh)
    assert _run(f) == 0 and _load(f)["n_rows"] == 1


def test_deadline_stops_new_valuation_batches(offline, monkeypatch):
    f = offline
    monkeypatch.setattr(PW, "DEADLINE_MIN", -1)
    _write(f, THREE)
    assert _run(f) == 0
    p = _load(f)
    assert not f["val_calls"] and len(f["disc_calls"]) == 3                     # rủi ro vẫn kiểm đủ
    assert any("3 mã chưa định giá: lượt chạy quá" in x for x in p["run_problems"])
    assert all("valuation_skipped" in _codes_of(r) for r in p["rows"])


def test_input_age_formats():
    now = dt.datetime(2026, 11, 18, 17, 5, tzinfo=GD.KST)
    for at in ("18/11/2026 17:00", "18/11/2026 17:00:00", "2026-11-18T17:00:00+09:00", "2026-11-18T08:00:00+00:00",
               "2026-11-18 17:00"):
        assert PW.input_age_h(at, now) == pytest.approx(5 / 60), at
    assert PW.input_age_h("hôm nay", now) is None and PW.input_age_h(None, now) is None
