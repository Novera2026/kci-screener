"""daily_pick.py — danh sách nghiên cứu hằng ngày (kín, không mạng; đồng hồ giả 17:05 KST 18/11/2026)."""
from __future__ import annotations

import datetime as dt
import json
import os
import re

import pytest

import bot_hunt as BH
import daily_pick as DP
import dart_api as D
import financials as FIN
import growth as G
import guard as GD
import hotnews as H
import megatrend as MT
import screen as SC

UTC = dt.timezone.utc
NOW_UTC = dt.datetime(2026, 11, 18, 8, 5, tzinfo=UTC)          # 17:05 KST
SESSION = "2026-11-18"


# ---------------------------------------------------------------------------- dữ liệu giả
def _bdays(end: dt.date, n: int) -> list[str]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d -= dt.timedelta(days=1)
    return out[::-1]


def _series(seed: int, n: int = 300, end: dt.date = dt.date(2026, 11, 18)) -> dict:
    dates = _bdays(end, n)
    g = 0.0010 + (seed % 7) * 0.0003
    close = [round(10000 * (1 + g) ** i * (1 + 0.01 * ((i % 7) - 3) / 3), 2) for i in range(n)]
    return {"date": dates, "open": close, "high": [c * 1.01 for c in close], "low": [c * 0.99 for c in close],
            "close": close, "volume": [1e5 + (i % 5) * 2e4 for i in range(n)]}


def _fin(tk):
    q = [{"period": p, "revenue": 100.0 * 1.1 ** i, "op_profit": 10.0 * 1.15 ** i, "net_profit": 8.0 * 1.2 ** i,
          "is_consensus": False} for i, p in enumerate(["202509", "202512", "202603", "202606", "202609"])]
    a = [{"period": p, "revenue": 400.0 * 1.1 ** i, "op_profit": 40.0, "net_profit": 30.0 * 1.2 ** i,
          "is_consensus": False} for i, p in enumerate(["202312", "202412", "202512"])]
    return {"annual": a, "quarter": q}


def _drow(tk, report, date="20261110"):
    label, pol, sc = H.classify_dart(report)
    return {"date": date, "rcept_no": f"{date}{tk}", "market": "KOSPI", "ticker": tk, "name": f"n{tk}",
            "report": report, "label": label, "pol": pol, "score": sc,
            "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={date}{tk}"}


class _Reg:
    def __init__(self, df):
        self.df = df


@pytest.fixture
def offline_pick(fake_market, monkeypatch, tmp_path):
    """Mọi nguồn của daily_pick là bản giả; sổ theo dõi / export nằm trong tmp_path."""
    import pandas as pd

    import screener
    core = [f"{i:05d}0" for i in range(1, 39)]                     # 000010 … 000380 (cổ phiếu thường)
    names = {t: f"가상{i:03d}" for i, t in enumerate(core, 1)}
    names.update({"005930": "삼성전자", "009990": "테스트스팩1호", "005935": "삼성전자우"})
    df = pd.DataFrame([{"ticker": t, "name_kr": n, "name_en": n, "market": "KOSPI", "industry_kr": "식품",
                        "sector": None, "theme": "", "group": None} for t, n in names.items()])
    feed = {"top": core + ["005935", "009990"], "price": {}, "cap": {}, "news": {}, "deep": {}, "disc": {},
            "disc_err_all": False, "toss": {}, "toss_err": None, "fetched": [], "deep_calls": [], "dart_per": 0,
            "on_deep": None, "no_daily": set(), "unresolved": [], "open": True, "daily_calls": [], "news_calls": [],
            "kospi_week": [2500.0 + i for i in range(78)], "week_calls": []}

    def row(t):
        price = feed["price"].get(t, 10000.0)
        nm = names.get(t) or f"종목{t}"
        if price is None:
            return {"ticker": t, "name": nm, "price": None, "per": None, "pbr": None, "eps": None, "bps": None,
                    "div_yield": None, "market_cap": None, "industry_kr": "식품", "fetch_ok": False}
        k = int(t[:5]) if t[:5].isdigit() else 7
        pe, pb = 5.0 + k % 15, 0.5 + (k % 10) / 10
        return {"ticker": t, "name": nm, "price": price, "per": pe, "pbr": pb, "eps": price / pe, "bps": price / pb,
                "div_yield": 2.0, "market_cap": feed["cap"].get(t, 5e12), "industry_kr": "식품", "fetch_ok": True}

    def fetch_many(tks, registry=None, prefer="naver", **k):
        feed["fetched"] += list(tks)
        return [row(t) for t in tks if t not in feed["unresolved"]], [t for t in tks if t in feed["unresolved"]]

    def deep(t, r, feeds):
        k = int(t[:5]) if t[:5].isdigit() else 7
        up = 5.0 + k % 40
        return {"Mã": t, "Tên": r.get("name"), "Ngành": "식품", "Nhóm": "General", "Giá": r["price"],
                "Giá trị hợp lý": round(r["price"] * (1 + up / 100)), "Chênh %": up, "Độ tin cậy": "Medium",
                "Trạng thái": "🟢 công bố", "Chất lượng TS": "B", "Điểm chất lượng": 70, "Tổng quan": "",
                "Kết luận": "🟢 Rẻ hơn giá trị ước tính và chất lượng tốt — đáng nghiên cứu sâu",
                "Cảnh báo dữ liệu": "Lãi suất phi rủi ro (Rf)" if (feeds or {}).get("rf") else "",
                "Nguồn dữ liệu": "Naver · DART", "F-score": 6, "Thanh toán hiện hành": 1.5, "Nợ/VCSH": 0.5,
                "Có năm lỗ": False}

    def deep_stage(tks, rows_by_tk, universe_rows, a, registry, progress=None, workers=4, preset=None,
                   overrides2=None, feeds=None):
        feed["deep_calls"].append(list(tks))
        if feed["dart_per"]:
            D.budget_take(feed["dart_per"] * len(tks))
        if feed["on_deep"]:
            feed["on_deep"]()
        out = []
        for t in tks:
            r = deep(t, rows_by_tk[t], feeds)
            r.update(feed["deep"].get(t) or {})
            out.append(r)
        return out

    def disclosures(tk, days=30, max_pages=3):
        if feed["disc_err_all"]:
            return [], "DART đóng kết nối"
        return feed["disc"].get(tk) or ([], None)

    def fetch_daily(symbol, cal_days=560):
        feed["daily_calls"].append(symbol)
        if symbol in feed["no_daily"]:
            return {}
        return _series(sum(map(ord, symbol)))

    def fetch_news(tk, n=30):
        feed["news_calls"].append(tk)
        if tk in feed["news"]:
            v = feed["news"][tk]
            v = v.pop(0) if v and isinstance(v[0], list) else v          # [[lần 1], [lần 2]] → mỗi lần gọi một danh sách
            return [dict(x) for x in v]
        nm = names.get(tk) or tk
        return [{"dt": "202611170900", "title": f"{nm} 공급계약 수주", "office": "t",
                 "url": f"https://n.news.naver.com/mnews/article/001/{tk}"},
                {"dt": "202611100900", "title": f"{nm} 신고가", "office": "t",
                 "url": f"https://n.news.naver.com/mnews/article/002/{tk}"}]

    def weekly(sym):
        feed["week_calls"].append(sym)
        return list(feed["kospi_week"]) if sym == "KOSPI" else []

    monkeypatch.setattr(screener, "TickerRegistry", lambda *a, **k: _Reg(df))
    monkeypatch.setattr(screener, "fetch_many", fetch_many)
    monkeypatch.setattr(screener, "fetch_weekly_closes", weekly)
    monkeypatch.setattr(SC, "top_by_cap", lambda market, n, reg: list(feed["top"])[:n])
    monkeypatch.setattr(SC, "deep_stage", deep_stage)
    monkeypatch.setattr(G, "fetch_daily", fetch_daily)
    monkeypatch.setattr(G, "fetch_news", fetch_news)
    monkeypatch.setattr(G, "toss_overlay", lambda tks: ({}, {t: feed["toss"][t] for t in tks if t in feed["toss"]},
                                                         feed["toss_err"]))
    monkeypatch.setattr(FIN, "fetch_financials", _fin)
    monkeypatch.setattr(DP, "company_disclosures", disclosures)
    monkeypatch.setattr(BH, "market_open_today", lambda now=None: feed["open"])
    monkeypatch.setattr(BH, "_env", lambda: None)                        # không nạp .env thật
    monkeypatch.setattr(GD, "_now_utc", lambda: NOW_UTC)
    monkeypatch.setattr(DP, "LEDGER_PATH", str(tmp_path / "daily_pick_ledger.jsonl"))
    monkeypatch.setattr(DP, "EXPORT_PATH", str(tmp_path / "daily_pick_export.json"))
    for k in ("DAILY_PICK_MAX_DEEP", "DAILY_PICK_DART_CAP", "DAILY_PICK_TOSS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("DAILY_PICK_UNIVERSE", "40")
    return feed, names, core, tmp_path


def _scan(max_deep=30):
    now = GD.now_kst()
    return DP.scan(now, DP.collect_market(now), max_deep, progress=lambda s: None)


# ---------------------------------------------------------------------------- 1. điểm thành phần
def _ex_row(**kw):
    r = {"Giá": 53200.0, "Giá trị hợp lý": 69160.0, "Chênh %": 30.0, "Độ tin cậy": "Medium", "Điểm chất lượng": 75,
         "F-score": 6, "Nợ/VCSH": 0.8, "Nhóm": "General", "Ngành": "반도체", "Chất lượng TS": "B",
         "Kết luận": "🟢 Rẻ", "Trạng thái": "🟢 công bố"}
    r.update(kw)
    return r


def _ex_x(**kw):
    x = {"m": {"rs": 85, "chart_pass": 7, "stage": "🌱 Sớm", "stage_why": ["gần nền"]},
         "rv": {"score": 68, "grade": "B", "cons": []}, "nm": {"pos": 3, "neg": 1}, "g": {},
         "dart_today": [{"pol": 1, "score": 80, "label": "Hợp đồng bán hàng / cung cấp lớn", "date": "20261118"}],
         "mega": [(1, {"key": "ai_memory", "name": "AI & bộ nhớ HBM", "icon": "🧠", "chg": 2.1})], "hot": None}
    x.update(kw)
    return x


def test_worked_example_exact_numbers():
    s = DP.subscores(_ex_row(), _ex_x())
    assert (s["valuation"], s["quality"], s["trend"], s["catalyst"], s["total"]) == (16.8, 16.0, 18.3, 12.0, 63.1)
    d = s["detail"]
    assert d["v_base"] == 21.0 and d["conf_mult"] == 0.8 and (d["q1"], d["q2"], d["q3"]) == (7.5, 4.5, 4.0)
    assert (d["c1"], d["c2"], d["c3"], d["c4"], d["c5"]) == (4, 0, 6, 2, 0)
    assert abs(sum(s[k] for k in ("valuation", "quality", "trend", "catalyst")) - s["total"]) <= 0.2


def test_valuation_part_edges():
    no_fair = DP.subscores(_ex_row(**{"Giá trị hợp lý": None, "Chênh %": None, "Độ tin cậy": "—",
                                      "Trạng thái": "⚪ không công bố — lệch neo"}), _ex_x())
    assert no_fair["valuation"] == 0
    risks = DP.risks_for(_ex_row(**{"Giá trị hợp lý": None, "Trạng thái": "⚪ không công bố — lệch neo"}), _ex_x(),
                         no_fair)
    assert risks[0] == "Chưa có giá trị hợp lý qua cổng số (lệch neo) — không cộng điểm định giá"
    assert DP.valuation_part(_ex_row(**{"Chênh %": 80.0}))[0] == pytest.approx(35 * 0.8)       # bão hòa ở +50%
    assert DP.valuation_part(_ex_row(**{"Chênh %": -5.0}))[0] == 0
    assert DP.valuation_part(_ex_row(**{"Độ tin cậy": "Low"}))[0] == pytest.approx(35 * 0.6 * 0.5)
    fin = DP.subscores(_ex_row(**{"Nhóm": "Bank", "Nợ/VCSH": 9.0}), _ex_x())
    assert fin["detail"]["q3"] == 2.0 and fin["financial"] is True
    assert DP.quality_part(_ex_row(**{"Ngành": "은행", "Nhóm": "General"}))[4] is True
    assert DP.quality_part(_ex_row(**{"Nợ/VCSH": 2.5}))[3] == 0 and DP.quality_part(_ex_row(**{"Nợ/VCSH": -1}))[3] == 0


def test_pre_score_cheapness_and_no_dart30_penalty():
    x = _ex_x(dart_neg30=[{"pol": -1}])
    assert DP.pre_score(0.5, x) > DP.pre_score(1.0, x) > DP.pre_score(1.5, x) == DP.pre_score(None, x)
    assert DP.catalyst_part(x)[1]["c5"] == -4 and DP.catalyst_part(x, with_dart30=False)[1]["c5"] == 0


# ---------------------------------------------------------------------------- 2. loại cứng (đơn vị)
def test_dart_hard_rules():
    assert DP.dart_hard(_drow("000010", "유상증자결정"))
    assert not DP.dart_hard(_drow("000010", "유상증자결정(철회)"))           # Rút: chiều 0
    assert not DP.dart_hard(_drow("000010", "관리종목지정해제"))              # +1
    assert not DP.dart_hard(_drow("000010", "유무상증자결정"))                # 0
    r = _drow("000010", "자기주식처분결정")
    assert r["pol"] == -1 and not DP.dart_hard(r)                           # chỉ trừ điểm + rủi ro
    assert DP.dart_hard(_drow("000010", "소송등의제기ㆍ신청(일정금액 이상의 청구)"))
    for rpt in ("소송등의판결ㆍ결정",                                          # phán quyết: có thể thắng kiện
                "유상증자결정(자회사의 주요경영사항)", "소송등의제기ㆍ신청(종속회사의주요경영사항)"):   # công ty con
        r = _drow("000010", rpt)
        assert r["pol"] == -1 and not DP.dart_hard(r), rpt


def test_severe_news_name_keyword_relief():
    today = dt.date(2026, 11, 18)
    items = [{"dt": "202611100900", "title": "가상004 횡령 혐의"},
             {"dt": "202611100900", "title": "가상004 거래정지 해제"},
             {"dt": "202611100900", "title": "다른회사 횡령 혐의"},
             {"dt": "202610010900", "title": "가상004 유상증자"},                 # quá 30 ngày
             {"dt": "202611100900", "title": "가상0045 횡령"}]                   # tên khác (không phải cả từ)
    assert [i["title"] for i in DP.severe_news(items, "가상004", today)] == ["가상004 횡령 혐의"]
    assert [i["title"] for i in DP.severe_news(items, "가상004", today, relief=True)] == ["가상004 거래정지 해제"]
    assert DP.severe_news([{"dt": "202611100900", "title": "가상004 감사의견 적정"}], "가상004", today) == []


@pytest.mark.parametrize("title", [
    "가상004, 횡령 혐의 발생…주권 매매거래 중단",          # '중단' / '해지' ở xa từ khóa: không phải giải tỏa
    "가상004 상장폐지 사유 발생…매매 중단",
    "가상004 관리종목 지정 우려에 거래 중단",
    "가상004 배임 혐의 피소…계약 해지"])
def test_severe_news_relief_must_follow_keyword(title):
    today = dt.date(2026, 11, 18)
    it = [{"dt": "202611100900", "title": title}]
    assert DP.severe_news(it, "가상004", today) == it and DP.severe_news(it, "가상004", today, relief=True) == []


@pytest.mark.parametrize("title", ["가상004 거래정지 해제", "가상004 유상증자 계획 철회", "가상004 투자경고종목 지정 해제",
                                   "가상004 소송 승소", "한화 상대 가상004 특허 소송", "가상004 피소"])
def test_severe_news_relief_and_lawsuit_are_soft(title):
    today = dt.date(2026, 11, 18)
    it = [{"dt": "202611100900", "title": title}]
    assert DP.severe_news(it, "가상004", today) == [] and DP.severe_news(it, "가상004", today, relief=True) == it


def test_pref_and_spac_detection():
    assert DP.is_pref_or_spac("005935") and DP.is_pref_or_spac("00104K")
    assert DP.is_pref_or_spac("009990", "테스트스팩1호") and DP.is_pref_or_spac("009990", "", "ABC SPAC No.1")
    assert DP.is_pref_or_spac("009990", "", "XYZ-SPAC 3")
    assert not DP.is_pref_or_spac("005930", "삼성전자", "Samsung") and not DP.is_pref_or_spac("0001A0", None)
    assert not DP.is_pref_or_spac("012450", "한화에어로스페이스", "Hanwha Aerospace")      # 'AEROSPACE' ⊃ 'SPAC'
    assert not DP.is_pref_or_spac("047810", "한국항공우주", "Korea Aerospace Industries")


# ---------------------------------------------------------------------------- 2. loại cứng (cả lượt quét)
def test_exclusions_end_to_end(offline_pick, monkeypatch):
    feed, names, core, _ = offline_pick
    monkeypatch.setenv("DAILY_PICK_TOSS", "1")
    monkeypatch.setattr(DP, "N_TRENDS", 1)
    monkeypatch.setattr(DP, "N_MOVERS", 2)
    monkeypatch.setattr(H, "stock_news", lambda *a, **k: [])
    c = core
    monkeypatch.setattr(H, "dart_disclosures", lambda days=1, max_pages=None: (
        [_drow("005930", "단일판매ㆍ공급계약체결", "20261118"), _drow(c[2], "유상증자결정", "20261118")], None))
    feed["news"][c[2]] = [{"dt": "202611170900", "title": f"{names[c[2]]} 횡령 혐의"}]
    feed["news"][c[3]] = [{"dt": "202611170900", "title": f"{names[c[3]]} 횡령 혐의"}]
    feed["news"][c[4]] = [{"dt": "202611170900", "title": f"{names[c[4]]} 거래정지 해제"}]
    feed["news"][c[5]] = [{"dt": "202611170900", "title": "다른회사 횡령 혐의"}]
    feed["price"][c[6]] = None
    feed["disc"][c[7]] = ([_drow(c[7], "유상증자결정")], None)
    feed["disc"][c[8]] = ([_drow(c[8], "유상증자결정(철회)")], None)
    feed["disc"][c[9]] = ([_drow(c[9], "관리종목지정해제")], None)
    feed["disc"][c[10]] = ([_drow(c[10], "자기주식처분결정")], None)
    feed["disc"][c[11]] = ([], "DART trả lời quá chậm")
    feed["toss"][c[12]] = [G.WARN_VI["INVESTMENT_WARNING"]]
    feed["toss"][c[13]] = [G.WARN_VI["OVERHEATED"]]
    feed["deep"][c[14]] = {"Cảnh báo dữ liệu": "Lãi suất phi rủi ro (Rf)"}
    feed["deep"][c[15]] = {"Cảnh báo dữ liệu": "Beta riêng mã (52 tuần)"}
    feed["deep"][c[16]] = {"Kết luận": "⚪ Chưa định giá được (timeout)"}
    out = _scan(max_deep=60)
    ex = {tk: code for tk, (code, _) in out["excluded"].items()}
    assert ex[c[2]] == "dart_rui_ro_30n"                                  # DART hôm nay + tin xấu → lý do đầu tiên
    assert ex[c[3]] == "tin_rui_ro_30n"
    assert ex[c[6]] == "khong_du_lieu_thi_truong"
    assert ex[c[7]] == "dart_rui_ro_30n"
    assert ex[c[11]] == "chua_kiem_duoc_rui_ro"
    assert ex[c[12]] == "canh_bao_san"
    assert ex[c[15]] == "loi_du_lieu_dinh_gia" and ex[c[16]] == "loi_du_lieu_dinh_gia"
    assert ex["005935"] == "uu_dai_spac" and ex["009990"] == "uu_dai_spac"
    assert "005935" not in feed["fetched"] and "009990" not in feed["fetched"]   # loại trước khi tải
    for t in (c[4], c[5], c[8], c[9], c[10], c[13], c[14]):
        assert t not in ex and t in out["results"], t
    info = out["info"]
    assert DP.catalyst_part(info[c[4]])[1]["c5"] == -4 and DP.catalyst_part(info[c[10]])[1]["c5"] == -4
    assert info[c[9]]["dart_pos30"] and not info[c[9]]["dart_neg30"]
    s10 = DP.subscores(out["results"][c[10]], info[c[10]])
    assert any(r.startswith("Công bố DART 30 ngày: Bán cổ phiếu quỹ") for r in DP.risks_for(out["results"][c[10]],
                                                                                          info[c[10]], s10))
    s4 = DP.subscores(out["results"][c[4]], info[c[4]])
    assert any(r.startswith("Tin cần lưu ý") for r in DP.risks_for(out["results"][c[4]], info[c[4]], s4))
    assert any("sàn đang cảnh báo" in x for x in info[c[13]]["rv"]["cons"])
    p = DP.export_payload(out)
    counts = p["excluded"]["counts"]
    assert counts["dart_rui_ro_30n"] == 2 and counts["tin_rui_ro_30n"] == 1        # mỗi mã đếm MỘT lần
    assert sum(counts.values()) == len(out["excluded"]) and set(counts) <= set(p["excluded"]["labels"])


def test_toss_off_by_default(offline_pick):
    feed, names, core, _ = offline_pick
    feed["toss"][core[12]] = [G.WARN_VI["INVESTMENT_WARNING"]]
    out = _scan(60)
    assert core[12] not in out["excluded"]                                # chưa bật → không gọi Toss
    assert any("DAILY_PICK_TOSS chưa bật" in w for w in out["data_warnings"])


def test_lawsuit_news_and_subsidiary_disclosure_are_soft(offline_pick):
    feed, names, core, _ = offline_pick
    c = core
    feed["news"][c[2]] = [{"dt": "202611170900", "title": f"한화 상대 {names[c[2]]} 특허 소송"}]
    feed["disc"][c[3]] = ([_drow(c[3], "유상증자결정(자회사의 주요경영사항)")], None)
    feed["disc"][c[4]] = ([_drow(c[4], "소송등의제기ㆍ신청(일정금액 이상의 청구)")], None)
    out = _scan(60)
    assert c[2] in out["results"] and DP.catalyst_part(out["info"][c[2]])[1]["c5"] == -4
    assert c[3] in out["results"] and DP.catalyst_part(out["info"][c[3]])[1]["c5"] == -4
    assert out["excluded"][c[4]][0] == "dart_rui_ro_30n"


def test_empty_news_refetched_once_then_unchecked(offline_pick):
    feed, names, core, _ = offline_pick
    ok = [{"dt": "202611170900", "title": f"{names[core[3]]} 공급계약 수주"}]
    feed["news"][core[2]] = [[], []]                                      # lỗi cả hai lần
    feed["news"][core[3]] = [[], ok]                                      # lần 2 lấy được
    out = _scan(60)
    assert feed["news_calls"].count(core[2]) == 2 and feed["news_calls"].count(core[3]) == 2
    assert out["excluded"][core[2]] == ("chua_kiem_duoc_rui_ro", "không lấy được tin 30 ngày (Naver)")
    assert core[3] in out["results"] and out["info"][core[3]]["items"]
    assert out["stage_b"]["n_news_errors"] == 1


def test_news_errors_fail_run(offline_pick, capsys):
    feed, names, core, _ = offline_pick
    for t in core:
        feed["news"][t] = []
    assert DP.main([]) == 2
    assert "không lấy được tin 30 ngày" in capsys.readouterr().err


def test_late_run_dart_window_covers_session_day(offline_pick, monkeypatch):
    """Chạy sau 0 giờ (trước 09:00) cho phiên hôm qua: công bố DART phải gồm cả ngày phiên."""
    asked = []
    monkeypatch.setattr(H, "dart_disclosures", lambda days=1, max_pages=None: asked.append(days) or ([], None))
    monkeypatch.setattr(GD, "_now_utc", lambda: dt.datetime(2026, 11, 18, 15, 30, tzinfo=UTC))   # 00:30 KST 19/11
    assert DP.collect_market(GD.now_kst())["dart_days"] == 2 and asked == [2]
    monkeypatch.setattr(GD, "_now_utc", lambda: NOW_UTC)
    assert DP.collect_market(GD.now_kst())["dart_days"] == 1 and asked[-1] == 1


# ---------------------------------------------------------------------------- 3. danh sách gốc
def test_build_universe_priority_dedupe_and_cap():
    core = [f"{i:05d}0" for i in range(1, 201)]
    adds = {"dart": [("900010", "a"), ("000010", "x")], "mega": [("900020", "b"), ("900010", "a")],
            "news": [("900030", "c"), ("900040", "d")]}
    uni, src, dropped, _ = DP.build_universe(core, adds, max_total=202)
    assert uni[:200] == core and uni[200:] == ["900010", "900020"]
    assert src["000010"] == ["top", "dart"] and src["900010"] == ["dart", "mega"]
    assert [d["ticker"] for d in dropped] == ["900030", "900040"]
    assert dropped[0]["reason"] == "vượt trần 202 mã" and dropped[0]["source"] == "news"


def test_universe_additions_small_cap_and_unresolved(offline_pick):
    feed, names, core, _ = offline_pick
    snap = DP.collect_market(GD.now_kst())
    adds = DP.additions(snap)
    assert adds["dart"] == [("005930", "삼성전자")] and adds["mega"] and adds["news"]
    mega0 = next(t for t, _ in adds["mega"] if t.endswith("0") and t not in core)
    feed["unresolved"] = [mega0]
    feed["cap"]["005930"] = 5e10                                          # < 1.000 tỷ KRW
    out = DP.scan(GD.now_kst(), snap, 30, progress=lambda s: None)
    u = out["universe"]
    why = {d["ticker"]: d["reason"] for d in u["dropped"]}
    assert why["005930"] == "vốn hóa < 1.000 tỷ KRW" and why[mega0] == "không có trong danh mục mã"
    assert u["n_added"]["dart"] == 0 and u["n_added"]["mega"] >= 1 and u["n_core_requested"] == 40
    assert "005930" not in out["info"]


def test_universe_cap_applies_after_small_cap_filter(offline_pick, monkeypatch):
    """Mã thêm vốn hóa nhỏ bị bỏ TRƯỚC khi cắt trần — không chiếm chỗ của mã thêm đủ lớn đứng sau."""
    feed, names, core, _ = offline_pick
    monkeypatch.setattr(DP, "UNIVERSE_MAX", 40)                           # 38 mã top quét được + 2 ưu đãi/SPAC
    snap = DP.collect_market(GD.now_kst())
    adds = DP.additions(snap)
    small = "005930"                                                      # DART, đứng đầu mã thêm
    big = next(t for t, _ in adds["mega"] if t.endswith("0") and t not in core)
    feed["cap"][small] = 5e10
    out = DP.scan(GD.now_kst(), snap, 30, progress=lambda s: None)
    why = {d["ticker"]: d["reason"] for d in out["universe"]["dropped"]}
    assert why[small] == "vốn hóa < 1.000 tỷ KRW" and big not in why and big in out["info"]
    assert len(out["info"]) == 40 and all(r == "vượt trần 40 mã" for t, r in why.items() if t != small)


@pytest.mark.parametrize("top", ["short", "empty"])
def test_health_truncated_top_list_exit_2(offline_pick, capsys, top):
    """Naver trả thiếu / rỗng danh sách top vốn hóa → cổng 80% phải bắt (mẫu số = số mã YÊU CẦU)."""
    feed, names, core, tmp = offline_pick
    feed["top"] = core[:12] if top == "short" else []
    assert DP.main([]) == 2
    assert "danh sách gốc chỉ có" in capsys.readouterr().err
    assert not os.path.exists(DP.EXPORT_PATH) and not os.path.exists(DP.LEDGER_PATH)


# ---------------------------------------------------------------------------- 4. trần DART / thời gian
def test_stage_b_stops_at_dart_cap(offline_pick, monkeypatch):
    feed, *_ = offline_pick
    feed["dart_per"] = DP.DART_WORST_PER_TICKER
    monkeypatch.setenv("DAILY_PICK_DART_CAP", "100")
    out = _scan(30)
    sb = out["stage_b"]
    n = 100 // DP.DART_WORST_PER_TICKER
    assert sb["stopped"] == "hết trần DART" and sb["dart_used"] <= 100 and sb["n_deep"] == n
    assert sb["skipped"] and all("trần DART" in s["why"] for s in sb["skipped"])
    assert sum(len(c) for c in feed["deep_calls"]) == n
    assert any("Dừng định giá sâu sớm" in p for p in out["run_problems"])


def test_dart_cap_holds_with_cold_cache_cost(offline_pick, monkeypatch):
    """Mã chưa có cache tốn tới 34 lượt (DART 013 mọi lượt): 40 lượt dùng trước tầng B + 34/mã vẫn ≤ 300."""
    feed, *_ = offline_pick
    feed["dart_per"] = 34
    meter = DP.DartMeter()
    D.budget_take(40)                                                     # công bố hôm nay + kiểm rủi ro
    out = DP.scan(GD.now_kst(), DP.collect_market(GD.now_kst()), 30, meter=meter, progress=lambda s: None)
    assert out["stage_b"]["dart_used"] <= 300 and out["stage_b"]["n_deep"] == (300 - 40) // 34


def test_stage_b_stops_after_midnight_rollover(offline_pick, monkeypatch):
    """budget_used() về 0 lúc 0 giờ KST → không được nới trần: dừng tầng B, số đếm là cận dưới."""
    feed, *_ = offline_pick
    used = {"n": 500}
    monkeypatch.setattr(D, "budget_used", lambda: used["n"])
    feed["on_deep"] = lambda: used.update(n=3)                            # trong đợt 1 thì qua 0 giờ
    out = _scan(30)
    sb = out["stage_b"]
    assert sb["stopped"] == "qua 0 giờ KST" and sb["n_deep"] == DP.DEEP_CHUNK and len(feed["deep_calls"]) == 1
    assert sb["dart_used"] == 3 and any("0 giờ KST" in w for w in out["data_warnings"])


def test_stage_b_stops_at_deadline(offline_pick, monkeypatch):
    feed, *_ = offline_pick
    clock = [0.0]
    monkeypatch.setattr(DP, "_mono", lambda: clock[0])
    feed["on_deep"] = lambda: clock.__setitem__(0, clock[0] + 23 * 60)    # mỗi lượt định giá "mất" 23 phút
    out = _scan(30)
    sb = out["stage_b"]
    assert sb["stopped"] == "hết thời gian" and sb["n_deep"] == DP.DEEP_CHUNK and len(feed["deep_calls"]) == 1
    assert sb["skipped"] and sb["skipped"][0]["why"].startswith("hết thời gian")


def test_stage_a_and_risk_check_stop_at_deadline(offline_pick, monkeypatch):
    feed, *_ = offline_pick
    clock = [0.0]
    monkeypatch.setattr(DP, "_mono", lambda: clock[0])
    real = G.fetch_daily

    def slow(sym, cal_days=560):
        clock[0] += 60.0                                                  # mỗi mã "mất" 1 phút
        return real(sym, cal_days)
    monkeypatch.setattr(G, "fetch_daily", slow)
    monkeypatch.setattr(G, "parallel_map", lambda fn, keys, workers=5, progress=None: {k: fn(k) for k in keys})
    out = _scan(30)
    assert out["stage_a"]["n_chart"] < out["stage_a"]["n_scanned"]
    assert any("Tầng A quá 22 phút" in p for p in out["run_problems"])
    assert out["stage_b"]["n_risk_checked"] == 0 and not feed["deep_calls"]
    ok, why = DP.health(out)
    assert not ok and any("nến ngày" in w for w in why)


def test_kospi_weekly_missing_fails_run_before_deep(offline_pick, capsys):
    """Thiếu nến tuần KOSPI = lỗi chung (mọi beta ❌) → lượt chạy hỏng, không tốn DART định giá sâu."""
    feed, *_ = offline_pick
    feed["kospi_week"] = []
    assert DP.main([]) == 2
    assert "nến tuần KOSPI" in capsys.readouterr().err and not feed["deep_calls"]
    assert feed["week_calls"] == ["KOSPI"]


def test_run_wide_data_fail_is_broken_run(offline_pick, capsys):
    """Cùng một ❌ (không phải Rf) ở mọi mã → lỗi nguồn chung: thoát 2, không 'hôm nay không mã nào đạt'."""
    feed, names, core, _ = offline_pick

    class _All(dict):
        def get(self, t, d=None):
            return {"Cảnh báo dữ liệu": "Beta riêng mã (52 tuần)"}
    feed["deep"] = _All()
    assert DP.main([]) == 2
    err = capsys.readouterr().err
    assert "❌ chung cả lượt: Beta riêng mã (52 tuần)" in err and "bị loại vì ❌ dữ liệu" in err
    assert not os.path.exists(DP.EXPORT_PATH)


# ---------------------------------------------------------------------------- 5. lý do / rủi ro
def test_reasons_and_risks_text():
    long = "가상001 " + "대규모 공급계약 체결 " * 10 + "https://evil.example/x"
    x = _ex_x(hot={"title": long, "score": 90, "url": "https://n.news.naver.com/a"},
              g={"q_period": "202609", "rev_yoy": 31.4, "np_yoy": float("inf")},
              relief=[{"title": "가상001 거래정지 해제 " + "x" * 100}], toss_warn=["Quá nóng ngắn hạn"],
              m={"rs": 85, "chart_pass": 7, "stage": "🔥 Đã chạy xa", "stage_why": ["RSI 85 quá mua"]})
    r = _ex_row(**{"Nợ/VCSH": 2.5})
    s = DP.subscores(r, x)
    rs, rk = DP.reasons_for(r, x, s), DP.risks_for(r, x, s)
    assert 1 <= len(rs) <= 4 and 1 <= len(rk) <= 4
    assert rs[0] == "Giá 53.200 thấp hơn giá trị hợp lý 69.160 (+30,0%) — độ tin cậy Trung bình"
    assert rs[3] == "Tăng trưởng quý 2026.09: DT +31% · LN lỗ→lãi so cùng kỳ"
    assert rk[0] == "Đã chạy xa: RSI 85 quá mua — không đuổi giá"
    full = DP.reasons_for(r, x, dict(s, valuation=0.0, quality=0.0, trend=0.0)) + rs + rk
    assert not any("http" in t for t in full)
    hot = next(t for t in full if t.startswith("Tin nổi bật"))
    assert len(hot.split("“", 1)[1].rstrip("”")) <= DP.TITLE_MAX


# ---------------------------------------------------------------------------- 6. cổng sức khỏe
def test_health_missing_prices_exit_2_keeps_ledger_removes_export(offline_pick):
    feed, names, core, tmp = offline_pick
    for t in core[:10]:
        feed["price"][t] = None                                           # 28/38 = 74% < 80%
    exp = tmp / "old.json"
    exp.write_text('{"cũ": 1}', encoding="utf-8")
    led = tmp / "daily_pick_ledger.jsonl"
    led.write_text('{"v":1,"date":"2026-11-17","ticker":"000010"}\n', encoding="utf-8")
    before = led.read_bytes()
    assert DP.main(["--export", str(exp)]) == 2
    assert not exp.exists() and led.read_bytes() == before


def test_health_no_deep_valuation_exit_2(offline_pick, monkeypatch, capsys):
    monkeypatch.setenv("DAILY_PICK_DART_CAP", "10")                      # < 34 lượt/mã → không định giá được mã nào
    assert DP.main([]) == 2
    assert "không mã nào được định giá sâu" in capsys.readouterr().err
    assert not os.path.exists(DP.EXPORT_PATH)


def test_health_risk_check_errors_exit_2(offline_pick, capsys):
    feed, *_ = offline_pick
    feed["disc_err_all"] = True
    assert DP.main([]) == 2
    assert "không kiểm được công bố DART" in capsys.readouterr().err


def test_health_no_indices_exit_2(offline_pick, monkeypatch, capsys):
    monkeypatch.setattr(MT, "market_indices", lambda *a, **k: [])
    assert DP.main([]) == 2
    assert "chỉ số KOSPI" in capsys.readouterr().err
    assert not os.path.exists(DP.LEDGER_PATH)


# ---------------------------------------------------------------------------- 7. lỗi không mong đợi
def test_unexpected_error_exit_1_redacted(offline_pick, monkeypatch, capsys):
    key = "FAKEKEY" + "9" * 20
    monkeypatch.setenv("DART_API_KEY", key)

    def boom(*a, **k):
        raise RuntimeError(f"GET https://opendart.fss.or.kr/api/list.json?crtfc_key={key}&page_no=1")
    monkeypatch.setattr(SC, "top_by_cap", boom)
    assert DP._main_safe([]) == 1
    err = capsys.readouterr().err
    assert "RuntimeError" in err and key not in err


# ---------------------------------------------------------------------------- 8. ngày sàn nghỉ
def test_non_trading_day_skips_without_writing(offline_pick, capsys):
    feed, *_ = offline_pick
    feed["open"] = False
    with open(DP.EXPORT_PATH, "w", encoding="utf-8") as f:
        f.write('{"session_date": "2026-11-17"}')                         # export của phiên trước
    assert DP.main([]) == 0
    assert "BỎ QUA" in capsys.readouterr().out
    assert not os.path.exists(DP.EXPORT_PATH) and not os.path.exists(DP.LEDGER_PATH)


def test_stale_export_removed_on_unexpected_error(offline_pick, monkeypatch):
    with open(DP.EXPORT_PATH, "w", encoding="utf-8") as f:
        f.write('{"session_date": "2026-11-17"}')

    def boom(*a, **k):
        raise RuntimeError("lỗi giữa chừng")
    monkeypatch.setattr(DP, "scan", boom)
    assert DP._main_safe([]) == 1
    assert not os.path.exists(DP.EXPORT_PATH) and not os.path.exists(DP._lock_path())   # khóa được nhả


def test_lock_blocks_concurrent_run_and_expires(offline_pick, capsys):
    feed, *_ = offline_pick
    with open(DP.EXPORT_PATH, "w", encoding="utf-8") as f:
        f.write('{"đang ghi": 1}')
    open(DP._lock_path(), "w").close()                                    # lượt khác đang chạy
    assert DP.main([]) == 2
    assert "lượt chạy khác đang chạy" in capsys.readouterr().err
    assert os.path.exists(DP.EXPORT_PATH) and not feed["fetched"]         # không đụng export của lượt kia
    old = os.path.getmtime(DP._lock_path()) - (DP.LOCK_STALE_MIN + 1) * 60
    os.utime(DP._lock_path(), (old, old))                                 # khóa cũ: lượt trước chết giữa chừng
    assert DP.main([]) == 0 and not os.path.exists(DP._lock_path())
    assert json.loads(open(DP.EXPORT_PATH, encoding="utf-8").read())["session_date"] == SESSION


def test_stale_session_skips(offline_pick, monkeypatch, capsys):
    monkeypatch.setattr(GD, "_now_utc", lambda: dt.datetime(2026, 11, 19, 8, 5, tzinfo=UTC))   # chỉ số còn 18/11
    assert DP.main([]) == 0
    out = capsys.readouterr().out
    assert "BỎ QUA" in out and "phiên gần nhất 18/11" in out
    assert not os.path.exists(DP.EXPORT_PATH)


def test_force_runs_writes_export_never_ledger(offline_pick, capsys):
    feed, *_ = offline_pick
    feed["open"] = False
    assert DP.main(["--force"]) == 0
    assert capsys.readouterr().out.startswith("EXPORT ")
    j = json.loads(open(DP.EXPORT_PATH, encoding="utf-8").read())
    assert j["ledger"]["written"] is False and "--force" in j["ledger"]["why_not"]
    assert not os.path.exists(DP.LEDGER_PATH)


# ---------------------------------------------------------------------------- 9. sổ theo dõi không nhân đôi
def test_ledger_idempotent_same_session_and_bad_line(offline_pick, monkeypatch):
    feed, names, core, _ = offline_pick
    led = DP.LEDGER_PATH
    with open(led, "w", encoding="utf-8") as f:
        f.write("{hỏng\n")
    assert DP.main([]) == 0
    first = DP.read_ledger()[0]
    feed["deep"][first[0]["ticker"]] = {"Chênh %": -5.0}                 # chạy lại: kết quả đổi
    monkeypatch.setattr(GD, "_now_utc", lambda: NOW_UTC + dt.timedelta(hours=7))   # 00:05 KST hôm sau, cùng phiên
    assert DP.main([]) == 0
    rows, bad = DP.read_ledger()
    assert rows == first and bad == ["{hỏng"]                            # giữ lần ghi đầu
    assert {r["date"] for r in rows} == {SESSION} and sorted(r["rank"] for r in rows) == list(range(1, 11))
    j = json.loads(open(DP.EXPORT_PATH, encoding="utf-8").read())
    assert j["ledger"]["written"] is False and j["ledger"]["appended"] == 0
    assert j["ledger"]["why_not"].startswith("phiên 18/11 đã có 10 dòng trong sổ — giữ lần ghi đầu")
    assert j["ledger_summary"]["n_bad_lines"] == 1 and j["ledger_summary"]["horizons"]["21"]["n_pending"] == 10
    assert DP.main(["--replace-ledger"]) == 0
    rows, bad = DP.read_ledger()
    assert len(rows) == 10 and rows != first and bad == ["{hỏng"]
    assert first[0]["ticker"] not in {r["ticker"] for r in rows}
    j = json.loads(open(DP.EXPORT_PATH, encoding="utf-8").read())
    assert j["ledger"] == {"path": "daily_pick_ledger.jsonl", "written": True, "appended": 10,
                           "replaced_same_day": 10, "why_not": ""}


def test_merge_ledger_keeps_first_unless_replace():
    old = [{"date": "2026-11-17", "ticker": "000010"}, {"date": "2026-11-18", "ticker": "000020"}]
    new = [{"date": "2026-11-18", "ticker": "000030"}]
    assert DP.merge_ledger(old, new, "2026-11-18") == (old, 0, 1)
    assert DP.merge_ledger(old, new, "2026-11-18", replace=True) == (old[:1] + new, 1, 0)
    assert DP.merge_ledger(old[:1], new, "2026-11-18") == (old[:1] + new, 0, 0)


# ---------------------------------------------------------------------------- 10. toán sổ theo dõi (thuần)
def _cal(n=200, start=dt.date(2026, 1, 5)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += dt.timedelta(days=1)
    return out


def _iso(d8):
    return f"{d8[:4]}-{d8[4:6]}-{d8[6:8]}"


KD = _cal()
KOSPI = {"date": KD, "close": [100 * 1.001 ** i for i in range(len(KD))]}
STOCK = {"date": KD, "close": [50 * 1.002 ** i for i in range(len(KD))]}


def _lrow(i, tk="000010", price=None, **kw):
    return {"date": _iso(KD[i]), "ticker": tk, "price": STOCK["close"][i] if price is None else price,
            "method": "dp1", **kw}


def test_ledger_exact_21_session_return_and_excess():
    o = DP.score_rows([_lrow(10)], {"000010": STOCK}, KOSPI, (21,), KD[-1])[0]
    assert o["status"] == "matured"
    assert o["ret"] == pytest.approx(1.002 ** 21 - 1) and o["kret"] == pytest.approx(1.001 ** 21 - 1)
    assert o["excess"] == pytest.approx(o["ret"] - o["kret"]) and not o["adj"]


def test_ledger_entry_is_next_session_close():
    """Danh sách ra sau giờ đóng cửa: giá vào = đóng cửa phiên KẾ TIẾP — cú nhảy qua đêm không tính vào thành tích."""
    gap_up = [c * (1.10 if j >= 11 else 1.0) for j, c in enumerate(STOCK["close"])]   # +10% sáng hôm sau ngày chọn
    k_up = [c * (1.05 if j >= 11 else 1.0) for j, c in enumerate(KOSPI["close"])]
    o = DP.score_rows([_lrow(10)], {"000010": {"date": KD, "close": gap_up}}, {"date": KD, "close": k_up}, (21,),
                      KD[-1])[0]
    assert o["status"] == "matured" and o["i0"] == 10
    assert o["ret"] == pytest.approx(gap_up[32] / gap_up[11] - 1)
    assert o["ret"] == pytest.approx(1.002 ** 21 - 1)                     # không gồm +10% qua đêm
    assert o["kret"] == pytest.approx(k_up[32] / k_up[11] - 1) and not o["adj"]   # giá lưu = đóng cửa ngày chọn


def test_ledger_pending_when_not_enough_sessions():
    i = len(KD) - 1 - 64                                                  # còn đúng 64 phiên sau ngày chọn
    st = {o["h"]: o["status"] for o in DP.score_rows([_lrow(i)], {"000010": STOCK}, KOSPI, (21, 63), KD[-1])}
    assert st == {21: "matured", 63: "matured"}
    i += 1                                                                # còn 63: vào ở phiên kế tiếp → thiếu 1 phiên
    st = {o["h"]: o["status"] for o in DP.score_rows([_lrow(i)], {"000010": STOCK}, KOSPI, (21, 63), KD[-1])}
    assert st == {21: "matured", 63: "pending"}


def test_ledger_suspension_and_missing_series():
    gap = {"date": [d for j, d in enumerate(KD) if j not in (30, 31, 32)],
           "close": [c for j, c in enumerate(STOCK["close"]) if j not in (30, 31, 32)]}
    o = DP.score_rows([_lrow(10)], {"000010": gap}, KOSPI, (21,), KD[-1])[0]      # vào kd[11], ra kd[32] (ngừng GD)
    assert o["status"] == "matured" and o["ret"] == pytest.approx(STOCK["close"][29] / STOCK["close"][11] - 1)
    short = {"date": KD[:22], "close": STOCK["close"][:22]}               # dừng 11 phiên trước ngày ra
    assert DP.score_rows([_lrow(10)], {"000010": short}, KOSPI, (21,), KD[-1])[0]["status"] == "missing"
    assert DP.score_rows([_lrow(10)], {}, KOSPI, (21,), KD[-1])[0]["status"] == "loi_gia"


def test_ledger_split_uses_adjusted_series():
    row = _lrow(10, price=STOCK["close"][10] * 2)                         # giá lưu trước chia tách 1:2
    outs = DP.score_rows([row], {"000010": STOCK}, KOSPI, (21,), KD[-1])
    assert outs[0]["ret"] == pytest.approx(1.002 ** 21 - 1) and outs[0]["adj"]
    assert DP.summarize(outs, (21,))["21"]["n_adjusted"] == 1


def test_ledger_overlap_and_duplicates():
    rows = [_lrow(10), _lrow(11), _lrow(12), _lrow(12)]                  # 3 phiên liên tiếp + 1 dòng trùng
    s = DP.summarize(DP.score_rows(rows, {"000010": STOCK}, KOSPI, (21,), KD[-1]), (21,))["21"]
    assert s["tat_ca"]["n"] == 3 and s["doc_lap"]["n"] == 1
    rows += [_lrow(40)]                                                   # cách 30 phiên → độc lập
    s = DP.summarize(DP.score_rows(rows, {"000010": STOCK}, KOSPI, (21,), KD[-1]), (21,))["21"]
    assert s["doc_lap"]["n"] == 2


def test_ledger_hit_rate_and_median():
    lose = {"date": KD, "close": [50 * 0.999 ** i for i in range(len(KD))]}
    rows = [_lrow(10, "000010"), _lrow(10, "000020", price=lose["close"][10]), _lrow(10, "000030")]
    s = DP.summarize(DP.score_rows(rows, {"000010": STOCK, "000020": lose, "000030": STOCK}, KOSPI, (21,), KD[-1]),
                     (21,))["21"]["tat_ca"]
    win_ex = (1.002 ** 21 - 1) - (1.001 ** 21 - 1)
    assert s["n"] == 3 and s["hit_rate_pct"] == pytest.approx(66.7)
    assert s["median_excess_pct"] == pytest.approx(round(win_ex * 100, 2)) and not s["du_mau"]


def test_ledger_du_mau_counts_sessions_not_picks():
    rows = [_lrow(i, f"{k:05d}0") for i in (10, 11, 12) for k in range(1, 11)]       # 30 lượt chọn, 3 phiên
    series = {f"{k:05d}0": STOCK for k in range(1, 11)}
    s = DP.summarize(DP.score_rows(rows, series, KOSPI, (21,), KD[-1]), (21,))["21"]["tat_ca"]
    assert s["n"] == 30 and s["n_dates"] == 3 and not s["du_mau"]
    rows = [_lrow(i) for i in range(10, 40)]                              # 30 phiên khác nhau
    s = DP.summarize(DP.score_rows(rows, {"000010": STOCK}, KOSPI, (21,), KD[-1]), (21,))["21"]["tat_ca"]
    assert s["n_dates"] == 30 and s["du_mau"]


def test_ledger_summary_per_method(monkeypatch):
    kd = _bdays(dt.date(2026, 11, 18), 60)
    series = {"date": kd, "close": [100.0 + i for i in range(60)]}
    rows = [{"date": _iso(kd[10]), "ticker": "000010", "price": 110.0, "method": DP.METHOD_VERSION},
            {"date": _iso(kd[10]), "ticker": "000020", "price": 110.0, "method": "dp0"}]
    s = DP.ledger_summary(rows, fetch=lambda sym, cal_days=560: series,
                          now=dt.datetime(2026, 11, 18, 17, 0, tzinfo=GD.KST))
    assert s["method_current"] == DP.METHOD_VERSION and s["horizons"]["21"]["tat_ca"]["n"] == 1   # không gộp dp0
    assert {m: h["21"]["tat_ca"]["n"] for m, h in s["horizons_by_method"].items()} == {DP.METHOD_VERSION: 1, "dp0": 1}


def test_ledger_drops_todays_bar_before_close():
    kd = _bdays(dt.date(2026, 11, 18), 60)
    series = {"date": kd, "close": [100.0 + i for i in range(60)]}
    rows = [{"date": _iso(kd[-23]), "ticker": "000010", "price": series["close"][-23], "method": "dp1"}]

    def fetch(sym, cal_days=560):
        return series

    kst = GD.KST
    early = DP.ledger_summary(rows, fetch=fetch, now=dt.datetime(2026, 11, 18, 14, 0, tzinfo=kst))
    late = DP.ledger_summary(rows, fetch=fetch, now=dt.datetime(2026, 11, 18, 16, 0, tzinfo=kst))
    assert early["horizons"]["21"]["n_pending"] == 1 and early["horizons"]["21"]["tat_ca"]["n"] == 0
    assert late["horizons"]["21"]["tat_ca"]["n"] == 1


# ---------------------------------------------------------------------------- 11. giá luôn lấy mới
def test_ledger_prices_fetched_fresh_each_time(monkeypatch):
    kd = _bdays(dt.date(2026, 11, 18), 60)
    series = {"date": kd, "close": [100.0 + i for i in range(60)]}
    calls, fail = [], {"000020"}

    def fetch(sym, cal_days=560):
        calls.append(sym)
        return {} if sym in fail else series
    monkeypatch.setattr(G, "fetch_daily", fetch)
    rows = [{"date": _iso(kd[10]), "ticker": t, "price": 110.0, "method": "dp1"} for t in ("000010", "000020")]
    now = dt.datetime(2026, 11, 18, 17, 0, tzinfo=GD.KST)
    a = DP.ledger_summary(rows, now=now)
    fail.clear()
    b = DP.ledger_summary(rows, now=now)
    assert sorted(calls) == sorted(["KOSPI", "000010", "000020"] * 2)
    assert a["n_price_errors"] == 1 and b["n_price_errors"] == 0               # lỗi không bị nhớ
    assert a["horizons"]["21"]["n_price_errors"] == 1 and b["horizons"]["21"]["tat_ca"]["n"] == 2


# ---------------------------------------------------------------------------- 12. dạng export
def test_export_schema(offline_pick):
    assert DP.main([]) == 0
    j = json.loads(open(DP.EXPORT_PATH, encoding="utf-8").read())
    for k, t in (("schema", str), ("method_version", str), ("run_problems", list), ("data_warnings", list),
                 ("at", str), ("session_date", str), ("title", str), ("disclaimer", str), ("method", dict),
                 ("market", dict), ("universe", dict), ("stage_a", dict), ("stage_b", dict), ("picks", list),
                 ("watchlist", list), ("excluded", dict), ("ledger", dict), ("ledger_summary", dict)):
        assert isinstance(j[k], t), k
    assert j["schema"] == "daily_pick/1" and j["run_status"] == "ok" and j["session_date"] == SESSION
    assert re.match(r"^\d\d/\d\d/\d{4} \d\d:\d\d$", j["at"]) and j["at"] == "18/11/2026 17:05"
    assert j["rf_live"] is True and "rf_note" in j
    assert 1 <= len(j["picks"]) <= 10 and len(j["watchlist"]) <= 10
    ranks = [p["rank"] for p in j["picks"] + j["watchlist"]]
    assert ranks == list(range(1, len(ranks) + 1))
    assert set(j["excluded"]["counts"]) <= set(j["excluded"]["labels"])
    totals = [p["scores"]["total"] for p in j["picks"] + j["watchlist"]]
    assert totals == sorted(totals, reverse=True)
    for p in j["picks"] + j["watchlist"]:
        assert set(p["scores"]) == {"valuation", "quality", "trend", "catalyst", "total"}
        assert isinstance(p["reasons"], list) and isinstance(p["risks"], list)
        assert p["fair"] is not None and p["app_url"].endswith("/Dinh_gia")
    assert j["market"]["top_trends"] and j["market"]["dart_today"][0]["ticker"] == "005930"
    assert all(u.get("url") is None or u["url"].startswith("https://") for u in j["market"]["hot_news"])


def test_export_fair_none_only_when_unpublished(offline_pick):
    feed, names, core, _ = offline_pick
    for t in core:
        feed["deep"][t] = {"Giá trị hợp lý": None, "Chênh %": None, "Độ tin cậy": "—",
                           "Trạng thái": "⚪ không công bố — lệch neo"}
    out = _scan(30)
    unpub = [p for p in out["picks"] + out["watchlist"] if p["ticker"] in core]
    assert unpub and all(p["fair"] is None and p["scores"]["valuation"] == 0 and p["flags"]["no_fair"]
                         for p in unpub)
    assert all(p["fair"] is not None for p in out["picks"] + out["watchlist"] if p["ticker"] not in core)
    assert not any(p["ticker"] in core for p in out["picks"])             # không có giá trị hợp lý → không vào top 10
    assert all(p["not_pick_reason"] == "chưa có giá trị hợp lý qua cổng số" for p in unpub)


def test_top10_requires_fair_positive_upside_not_red(offline_pick, monkeypatch):
    """Như bot săn (bot_hunt.aggregate): mã 🔴 / chênh ≤ 0 / không giá trị hợp lý dù điểm cao chỉ vào danh sách theo
    dõi kèm lý do; sổ theo dõi chỉ ghi mã đủ điều kiện."""
    feed, names, core, _ = offline_pick
    monkeypatch.setattr(DP, "N_WATCH", 60)                               # để thấy cả mã không đủ điều kiện
    bad = {core[0]: {"Chênh %": -30.0, "Kết luận": "🔴 Giá cao hơn giá trị ước tính"},
           core[1]: {"Kết luận": "🔴 Rủi ro chất lượng tài sản — cần kiểm kỹ trước mọi kết luận về giá"},
           core[2]: {"Giá trị hợp lý": None, "Chênh %": None, "Độ tin cậy": "—", "Trạng thái": "⚪ không công bố"}}
    feed["deep"].update(bad)
    out = _scan(60)
    picked = {p["ticker"] for p in out["picks"]}
    why = {p["ticker"]: p["not_pick_reason"] for p in out["watchlist"]}
    assert len(out["picks"]) == 10 and not picked & set(bad)
    assert why[core[0]] == "giá cao hơn/ngang giá trị ước tính"
    assert why[core[1]].startswith("kết luận 🧮: 🔴 Rủi ro chất lượng tài sản")
    assert why[core[2]] == "chưa có giá trị hợp lý qua cổng số"
    assert all(p["not_pick_reason"] is None and p["fair"] and p["upside_pct"] > 0 for p in out["picks"])
    ranks = [p["rank"] for p in out["picks"] + out["watchlist"]]
    assert ranks == list(range(1, len(ranks) + 1))
    rows = DP.ledger_rows(out["picks"], SESSION, GD.now_kst())
    assert {r["ticker"] for r in rows} == picked


def test_split_picks_eligible_overflow_before_ineligible():
    def p(tk, total, **kw):
        d = {"ticker": tk, "fair": 100, "upside_pct": 10.0, "verdict": "🟢", "stage": "🌱 Sớm",
             "scores": {"total": total, "valuation": 1.0}}
        d.update(kw)
        return d
    ranked = DP.rank_picks([p("A", 90, upside_pct=-1.0), p("F", 89, stage="🔥 Đã chạy xa")]
                           + [p(f"E{i:02d}", 80 - i) for i in range(12)])
    picks, watch = DP.split_picks(ranked)
    assert [x["ticker"] for x in picks] == [f"E{i:02d}" for i in range(10)]
    assert [x["ticker"] for x in watch] == ["E10", "E11", "A", "F"]
    assert watch[2]["not_pick_reason"] == "giá cao hơn/ngang giá trị ước tính"
    assert watch[3]["not_pick_reason"] == "đã chạy xa — không đuổi giá"
    assert [x["rank"] for x in picks + watch] == list(range(1, 15))


def test_pick_needs_margin_and_min_score():
    """Chênh +2,6% (Samsung 01/12) hay điểm tổng < 40 → theo dõi, không lấp đủ 10 mã bằng mã yếu."""
    def p(tk, total, up):
        return {"ticker": tk, "fair": 100, "upside_pct": up, "verdict": "🟢", "stage": "🌱 Sớm",
                "scores": {"total": total, "valuation": 1.0}}
    ranked = DP.rank_picks([p("SS", 37.2, 2.6), p("LOW", 39.9, 25.0), p("OK", 46.6, 29.0), p("EDGE", 40.0, 10.0)])
    picks, watch = DP.split_picks(ranked)
    assert [x["ticker"] for x in picks] == ["OK", "EDGE"]
    why = {x["ticker"]: x["not_pick_reason"] for x in watch}
    assert "chưa đủ biên an toàn" in why["SS"] and why["LOW"].startswith("điểm tổng 39,9 < 40")


def test_pre_score_gives_cheapness_full_valuation_weight():
    x = _ex_x() if "_ex_x" in globals() else {}
    cheap_gap = DP.pre_score(0.5, x) - DP.pre_score(1.5, x)
    assert abs(cheap_gap - round(DP.WEIGHTS["valuation"] / (DP.WEIGHTS["valuation"] + DP.WEIGHTS["trend"]
                                                         + DP.WEIGHTS["catalyst"]) * 100, 1)) < 0.11


def test_holding_caveat():
    r = _ex_row(**{"Nhóm": "Holdco", "Ngành": "지주회사", "Chênh %": 45.0, "Giá trị hợp lý": 77140.0})
    x = _ex_x()
    s = DP.subscores(r, x)
    p = DP.make_pick("000010", x, r, s)
    assert p["flags"]["holding_caveat"] is True
    assert any(t.startswith("Công ty holding: app chưa định giá SOTP") for t in p["risks"])
    assert DP.make_pick("000010", x, _ex_row(), DP.subscores(_ex_row(), x))["flags"]["holding_caveat"] is False


# ---------------------------------------------------------------------------- 13. --dry-run không ghi gì
def test_dry_run_writes_nothing(offline_pick, capsys):
    feed, names, core, tmp = offline_pick
    exp = tmp / "x.json"
    assert DP.main(["--dry-run", "--export", str(exp)]) == 0
    out = capsys.readouterr().out
    assert not exp.exists() and not os.path.exists(DP.EXPORT_PATH) and not os.path.exists(DP.LEDGER_PATH)
    assert re.search(r"^1\. .+ \(\d{6}\) · \d+,\d điểm \[ĐG [\d,]+ · CL [\d,]+ · XH [\d,]+ · XT [\d,]+\] · ", out, re.M)
    assert "Điểm: ĐG định giá /35 · CL chất lượng /20 · XH xu hướng /25 · XT xúc tác /20" in out
    assert "Loại cứng:" in out and "Sổ theo dõi: không chấm (--dry-run)" in out
    assert "KOSPI" not in feed["daily_calls"]                                 # không chấm sổ theo dõi


def test_summary_excluded_counts_are_labelled():
    p = {"title": "t", "at": "18/11/2026 17:05", "session_date": SESSION, "runtime": "00:10", "disclaimer": "d",
         "stage_a": {"n_scanned": 1}, "stage_b": {"n_deep": 1, "dart_used": 0, "dart_cap": 300}, "picks": [],
         "watchlist": [], "run_problems": [], "data_warnings": [], "ledger_summary": {},
         "excluded": {"counts": {"dart_rui_ro_30n": 1, "tin_rui_ro_30n": 8}, "labels": DP.EXCL_LABELS}}
    line = next(ln for ln in DP.summary_text(p).splitlines() if ln.startswith("Loại cứng"))
    assert line == "Loại cứng: Công bố DART rủi ro trong 30 ngày: 1 · Tin rủi ro nghiêm trọng nêu tên mã: 8"


def test_score_ledger_mode(offline_pick, capsys):
    feed, names, core, tmp = offline_pick
    DP.write_ledger([{"v": 1, "method": "dp1", "date": "2026-10-01", "ticker": "000010", "price": 1.0}])
    exp = tmp / "ledger_out.json"
    assert DP.main(["--score-ledger", "--dry-run", "--export", str(exp)]) == 0
    assert json.loads(capsys.readouterr().out)["n_rows"] == 1 and not exp.exists()   # --dry-run: không ghi file
    assert DP.main(["--score-ledger", "--export", str(exp)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["n_rows"] == 1 and json.loads(exp.read_text(encoding="utf-8"))["schema"] == "daily_pick_ledger/1"
    assert DP.main(["--score-ledger", "--export", DP.EXPORT_PATH]) == 1        # không đè export hằng ngày


# ---------------------------------------------------------------------------- 14. công bố 30 ngày của một mã
def _corp(monkeypatch, key="test-key"):
    monkeypatch.setattr(GD, "_now_utc", lambda: NOW_UTC)
    monkeypatch.setattr(D, "api_key", lambda: key)
    monkeypatch.setattr(D, "corp_code_of", lambda tk: "00126380")


def test_company_disclosures_params_paging_and_nodata(monkeypatch):
    _corp(monkeypatch)
    sent = []
    item = {"corp_cls": "Y", "stock_code": "005930", "corp_name": "삼성전자", "rcept_no": "20261110000001",
            "rcept_dt": "20261110", "report_nm": "자기주식처분결정"}

    def get_json(path, timeout=None, **p):
        sent.append((path, p))
        return {"status": "000", "total_page": 5, "list": [dict(item, rcept_no=f"2026111000000{p['page_no']}")]}
    monkeypatch.setattr(D, "get_json", get_json)
    rows, err = DP.company_disclosures("005930", 30, max_pages=3)
    assert err is None and len(rows) == 3 and len(sent) == 3                # dừng ở max_pages
    assert sent[0][0] == "list.json" and sent[0][1]["corp_code"] == "00126380"
    assert sent[0][1]["bgn_de"] == "20261020" and sent[0][1]["end_de"] == "20261118"   # 30 ngày theo giờ Hàn
    assert rows[0]["label"] == "Bán cổ phiếu quỹ" and rows[0]["pol"] == -1
    monkeypatch.setattr(D, "get_json", lambda path, timeout=None, **p: {"status": "013"})
    assert DP.company_disclosures("005930") == ([], None)


def test_company_disclosures_errors_are_not_no_risk(monkeypatch):
    key = "FAKEKEY" + "7" * 20
    _corp(monkeypatch, key)
    monkeypatch.setenv("DART_API_KEY", key)

    def boom(path, timeout=None, **p):
        raise D.DartError(f"lỗi kết nối crtfc_key={key}")
    monkeypatch.setattr(D, "get_json", boom)
    rows, err = DP.company_disclosures("005930")
    assert rows == [] and err and key not in err
    monkeypatch.setattr(D, "corp_code_of", lambda tk: None)
    assert DP.company_disclosures("005930") == ([], "không có corp_code DART")
    monkeypatch.setattr(D, "api_key", lambda: None)
    assert DP.company_disclosures("005930")[1] == "thiếu DART_API_KEY"


def test_dart_row_matches_hotnews(monkeypatch):
    """_dart_row (bản riêng của script) phải cho đúng dòng như hotnews.dart_disclosures."""
    _corp(monkeypatch)
    monkeypatch.setattr(D, "budget_take", lambda *a, **k: True)
    items = [{"corp_cls": "K", "stock_code": "123450", "corp_name": "가나", "rcept_no": "20261118000009",
              "rcept_dt": "20261118", "report_nm": "[기재정정]단일판매ㆍ공급계약체결"},
             {"corp_cls": "E", "stock_code": "", "corp_name": "비상장", "rcept_no": "20261118000010",
              "rcept_dt": "20261118", "report_nm": "유상증자결정"}]

    def get_json(path, timeout=None, **p):
        if p.get("pblntf_ty") == "I":
            return {"status": "000", "total_count": 2, "total_page": 1, "list": items}
        return {"status": "013"}
    monkeypatch.setattr(D, "get_json", get_json)
    rows, err, _ = H.dart_disclosures(1)
    assert err is None and rows == [r for r in map(DP._dart_row, items) if r]
    assert rows[0]["score"] == 80                                          # 정정 −10


# ---------------------------------------------------------------------------- 15. Rf → feeds
def test_valuation_inputs_rf_not_live(monkeypatch):
    import screener
    monkeypatch.setattr(screener, "rf_for_valuation",
                        lambda: {"value": 0.032, "source": "x", "asof": "", "live": False, "note": "Rf dự phòng"})
    said = []
    a, feeds, rf = DP.valuation_inputs(said.append)
    assert a.rf == 0.032 and feeds["rf"]["ok"] is False and rf["live"] is False and "Low" in said[0]
    monkeypatch.setattr(screener, "rf_for_valuation",
                        lambda: {"value": 0.0325, "source": "x", "asof": "", "live": True, "note": ""})
    assert DP.valuation_inputs(said.append)[1] == {}


def test_rf_warning_alone_does_not_exclude(offline_pick, monkeypatch):
    import screener
    monkeypatch.setattr(screener, "rf_for_valuation",
                        lambda: {"value": 0.032, "source": "x", "asof": "", "live": False, "note": "Rf dự phòng"})
    out = _scan(30)
    assert out["picks"] and not any(c == "loi_du_lieu_dinh_gia" for c, _ in out["excluded"].values())
    assert out["rf"]["live"] is False and any("Rf dự phòng" in w for w in out["data_warnings"])


# ---------------------------------------------------------------------------- 17. e2e (mạng thật, KCI_E2E=1)
@pytest.mark.e2e
def test_e2e_kospi_daily_and_dry_run(tmp_path, monkeypatch):
    d = G.fetch_daily("KOSPI", 60)
    assert len(d.get("close") or []) >= 30
    monkeypatch.setattr(DP, "LEDGER_PATH", str(tmp_path / "l.jsonl"))
    monkeypatch.setattr(DP, "EXPORT_PATH", str(tmp_path / "e.json"))
    assert DP.main(["--dry-run", "--force", "--max-deep", "3"]) == 0
    # conftest._isolate_dart trỏ cache DART / hồ sơ vào chính tmp_path → chỉ kiểm export và sổ theo dõi
    assert not os.path.exists(DP.EXPORT_PATH) and not os.path.exists(DP.LEDGER_PATH)
    assert not os.path.exists(DP._lock_path())
