"""Sổ ghi ngầm lướt sóng (swing_shadow.py) — kín, không mạng, nến tổng hợp.

Chứng minh: cùng nến → cùng lệnh như backtest (backtest_swing.run_combo) và cùng danh mục (backtest_swing.portfolio); chạy
lại cùng phiên không đổi / không nhân đôi dòng; chạy trễ bù đúng như chạy từng ngày (kể cả mã mới niêm yết); nến tương lai
không đổi dòng đã ghi; dừng sớm đúng ở n = 40 và kiểm MỌI phiên (cả khi chờ chấm / đã đạt); cổng chấm MỘT lần khi đủ 80
lệnh rồi đóng băng; p Holm = max 3 cách như backtest; lệch mã băm (swing.py, backtest_swing.py, swing_shadow.py) → từ chối
ghi; sổ mất / rỗng / cắt / sửa → từ chối (mốc); dữ liệu thiếu (vốn hóa, nến, chỉ số) → từ chối; chia tách → điều chỉnh hệ
số; nhảy giá chờ xác nhận; hủy niêm yết → đóng cưỡng bức; export không lộ mã.
"""
from __future__ import annotations

import ast
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import threading

import numpy as np
import pytest

import backtest_swing as BS
import swing as S
import swing_shadow as SS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIRST = 20261202
LATE_CODE = "000250"                                  # niêm yết muộn: đủ 252 phiên ngay trong cửa sổ test
CODES = [f"{i:05d}0" for i in range(1, 25)] + [LATE_CODE]
LISTED_AT = {LATE_CODE: 250}                          # chỉ số nến đầu tiên (FIRST ở chỉ số 499)
NBARS = 540                                           # 2025-01-02 → 2027-01-27: 41 phiên từ 02/12/2026
IGNORE = ("logged_at", "universe_asof", "universe_basis", "late")
OHLC = ("open", "high", "low", "close")
# băm các khối do anh viết / quyết trong bản đăng ký 01/12 (text, chiến lược, cổng, dừng sớm, …; gồm quyết định lúc ~15:30:
# cổng + dừng sớm theo KTC chờ ≥ 6 tháng tín hiệu, bộ luật v3 với swing.JUMP 0,35) — chỉ 'implementation' và mã băm mã
# nguồn trong 'rule_set' do Claude điền
OWNER_BLOCKS_SHA = "3e99b10ba52860b6e4617dffe24cc5cbb93d1ce53f93dc7a73fe4ca2a317abba"
RULES_HASH, CODE_HASH = "1291206b29ef", "7a491c046439"                  # bộ luật v3 (swing.JUMP 0,35)
OWNER_KEYS = ("id", "registered", "timezone", "text", "strategies", "first_signal_session", "entry", "universe",
              "cost_rt", "gate", "early_stop", "outcomes", "frozen_after")


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


# ---------------------------------------------------------------------------- thế giới tổng hợp
def _dates(n, start="2025-01-02"):
    d = np.busday_offset(np.datetime64(start), np.arange(n), roll="forward")
    return np.array([int(str(x).replace("-", "")) for x in d], dtype=np.int64)


def _synth(n, seed, vol=0.02, base=10000.0, up=0.0):
    rng = np.random.default_rng(seed)
    seg = np.repeat(rng.choice([-0.002, 0.0008, 0.003], size=n // 40 + 1), 40)[:n] + up
    c = base * np.exp(np.cumsum(seg + vol * rng.standard_normal(n)))
    o = np.empty(n)
    o[0] = c[0]
    o[1:] = c[:-1] * (1 + 0.004 * rng.standard_normal(n - 1))
    h = np.maximum(o, c) * (1 + np.abs(0.008 * rng.standard_normal(n)))
    lo = np.minimum(o, c) * (1 - np.abs(0.008 * rng.standard_normal(n)))
    v = 1e5 * np.exp(0.3 * rng.standard_normal(n))
    v[rng.random(n) < 0.07] *= 3.0
    return {"date": _dates(n), "open": o, "high": h, "low": lo, "close": c, "volume": v}


def _raw(b, keep=None):
    keep = np.ones(len(b["date"]), bool) if keep is None else keep
    return {"date": [str(x) for x in b["date"][keep]], **{k: b[k][keep].tolist() for k in OHLC + ("volume",)}}


class FakeNet:
    """Naver giả: nến đầy đủ (complete_bars cắt theo đồng hồ), vốn hóa = số cổ phiếu × đóng cửa phiên gần nhất ≤ hôm nay.
    Có các nút gây lỗi: thiếu nến, chuỗi dừng sớm (hủy niêm yết / Naver chậm), chỉ số thiếu phiên, trang vốn hóa lỗi."""

    def __init__(self, n=NBARS):
        self.stocks = {}
        for i, c in enumerate(CODES):
            b = _synth(n, seed=200 + i, up=0.0006 if i % 3 else 0.0)
            k = LISTED_AT.get(c, 0)
            self.stocks[c] = {kk: v[k:].copy() for kk, v in b.items()}
        self.index = _synth(n, seed=7, vol=0.008, base=2500.0, up=0.0012)
        self.shares = {c: 1e7 * (1 + (i * 7) % 11) for i, c in enumerate(CODES)}
        self.shares[LATE_CODE] = 1.3e8
        self.market = {c: ("KOSPI" if i % 2 == 0 else "KOSDAQ") for i, c in enumerate(CODES)}
        self.now_d = None
        self.missing: set = set()           # mã Naver không trả nến
        self.kospi_missing = False
        self.cut = None                     # Naver chậm: mọi chuỗi (cả chỉ số) dừng ở ngày này
        self.trunc: dict = {}               # mã → ngày nến cuối (hủy niêm yết)
        self.delisted: set = set()          # mã không còn trong danh sách vốn hóa
        self.caps_hide: set = set()         # mã mất khỏi danh sách vốn hóa (lỗi)
        self.caps_keep: dict = {}           # sàn → chỉ giữ k dòng đầu (trang Naver lỗi giữa chừng)
        self.index_drop: set = set()        # phiên chỉ số thiếu
        self.flaky: dict = {}               # mã → số lần tải lỗi đầu tiên
        self.calls = 0
        self._lk = threading.Lock()

    def raw(self, code, cal_days):
        with self._lk:
            self.calls += 1
            if self.flaky.get(code, 0) > 0:
                self.flaky[code] -= 1
                return {}
        if code == "KOSPI":
            if self.kospi_missing:
                return {}
            b = self.index
            keep = ~np.isin(b["date"], np.array(sorted(self.index_drop), dtype=np.int64))
        else:
            if code in self.missing or code not in self.stocks:
                return {}
            b = self.stocks[code]
            keep = np.ones(len(b["date"]), bool)
            if code in self.trunc:
                keep &= b["date"] <= self.trunc[code]
        if self.cut is not None:
            keep &= b["date"] <= self.cut
        return _raw(b, keep)

    def caps(self):
        with self._lk:
            self.calls += 1
        rows = []
        for c in CODES:
            if c in self.delisted or c in self.caps_hide:
                continue
            b = self.stocks[c]
            pos = int(np.searchsorted(b["date"], self.now_d, side="right")) - 1
            if pos < 0:
                continue                                                   # chưa niêm yết
            rows.append({"ticker": c, "name": f"m{c}", "market": self.market[c],
                         "cap_eok": self.shares[c] * b["close"][pos] / 1e8, "price": float(b["close"][pos])})
        rows.append({"ticker": "000015", "name": "m우", "market": "KOSPI", "cap_eok": 9e9, "price": 1.0})   # ưu đãi
        rows.append({"ticker": "000990", "name": "테스트스팩1호", "market": "KOSDAQ", "cap_eok": 8e9, "price": 1.0})
        # đuôi danh sách mỗi sàn (ưu đãi vốn hóa nhỏ, bị loại): danh sách đủ thì kéo xuống tới đây
        rows.append({"ticker": "900015", "name": "작은우", "market": "KOSPI", "cap_eok": 1.0, "price": 1.0})
        rows.append({"ticker": "900025", "name": "작은우B", "market": "KOSDAQ", "cap_eok": 1.0, "price": 1.0})
        for m, k in self.caps_keep.items():
            mrows = sorted((r for r in rows if r["market"] == m), key=lambda r: -r["cap_eok"])[:k]
            rows = [r for r in rows if r["market"] != m] + mrows
        return rows

    def alter_after(self, d, seed=1):
        """Tương lai khác hẳn sau phiên d (giá, khối lượng)."""
        rng = np.random.default_rng(seed)
        for b in list(self.stocks.values()) + [self.index]:
            k = int(np.searchsorted(b["date"], d, side="right"))
            m = len(b["date"]) - k
            f = np.exp(np.cumsum(0.06 * rng.standard_normal(m)))
            for key in OHLC:
                b[key][k:] = b[key][k:] * f
            b["high"][k:] = np.maximum(b["high"][k:], np.maximum(b["open"][k:], b["close"][k:]))
            b["low"][k:] = np.minimum(b["low"][k:], np.minimum(b["open"][k:], b["close"][k:]))
            b["volume"][k:] *= 5.0


@pytest.fixture
def net(tmp_path, monkeypatch):
    n = FakeNet()
    monkeypatch.setattr(SS, "_fetch_raw", n.raw)
    monkeypatch.setattr(SS, "_fetch_caps", n.caps)
    monkeypatch.setattr(SS, "_pause", lambda s: None)
    monkeypatch.setattr(SS, "LEDGER_PATH", str(tmp_path / "shadow_ledger.jsonl"))
    monkeypatch.setattr(SS, "EXPORT_PATH", str(tmp_path / "shadow_export.json"))
    monkeypatch.setattr(SS, "UNIVERSE_N", 20)
    monkeypatch.setattr(SS, "N_FETCH", 25)
    monkeypatch.setattr(SS, "MIN_UNIVERSE", 10)
    monkeypatch.setattr(SS, "MIN_OVERLAP", 0.5)          # 20 mã, biến động tổng hợp lớn — test riêng kiểm 90%
    monkeypatch.setattr(SS, "BOOT_N", 400)
    monkeypatch.setattr(SS, "WORKERS", 2)
    return n


def _sessions(net):
    return [int(d) for d in net.index["date"] if d >= FIRST]


def _iso(d, hhmm="20:45"):
    s = str(d)
    return f"{s[:4]}-{s[4:6]}-{s[6:]}T{hhmm}"


def _now(d, hhmm="20:45"):
    return SS._parse_as_of(_iso(d, hhmm))


def run_at(net, d, *extra, hhmm="20:45"):
    net.now_d = d
    return SS.main(["--as-of", _iso(d, hhmm), *extra])


def _rows(path=None):
    with open(path or SS.LEDGER_PATH, encoding="utf-8") as f:
        return [json.loads(x) for x in f.read().splitlines()]


def _strip(r):
    return {k: v for k, v in r.items() if k not in IGNORE}


def _state():
    doc = SS.load_prereg()
    strats = SS.strategies(doc)
    return SS.fold(_rows(), strats), strats


def _all_trades(state):
    return {(sid, k): t for sid, ss in state["st"].items() for k, t in ss["trades"].items()}


def _open_trade(state, before):
    """Lệnh đang giữ (vào trước phiên `before`) đầu tiên theo thứ tự chiến lược / mã."""
    for sid, ss in state["st"].items():
        for key, t in sorted(ss["trades"].items()):
            if t["status"] == "open" and t["entry_date"] < before:
                return sid, key, t
    raise AssertionError("không có lệnh đang giữ để thử")


# ---------------------------------------------------------------------------- bản đăng ký
def test_preregistration_file_is_frozen_and_matches_code():
    doc = SS.load_prereg()
    reg, comp = doc["registration"], doc["computed"]
    assert comp["registration_sha256"] == SS.PREREG_SHA256
    assert comp["rules_hash_computed"] == comp["rules_hash_registered"] == RULES_HASH == BS.rules_hash()
    assert comp["code_hash_computed"] == comp["code_hash_registered"] == CODE_HASH == BS.code_hash()
    assert comp["hashes_match"] is True
    assert reg["rule_set"]["rules_hash"] == RULES_HASH and reg["rule_set"]["code_hash"] == CODE_HASH
    assert reg["rule_set"]["version"] == BS.PROTOCOL["version"] == 3 and S.JUMP == 0.35
    assert reg["rule_set"]["replaces"]["rules_hash"] == "9573ba77081c"
    # sha256 đầy đủ của mã nguồn luật + thống kê nằm TRONG phần có băm, khớp file hiện tại
    assert reg["rule_set"]["swing_sha256"] == comp["swing_py_sha256"] == _sha(S.__file__)
    assert reg["rule_set"]["backtest_swing_sha256"] == comp["backtest_swing_py_sha256"] == _sha(BS.__file__)
    assert comp["swing_shadow_py_sha256"] == _sha(SS.SHADOW_FILE)       # mã sổ đã đăng ký = mã đang chạy
    assert SS.rule_check(doc)["ok"]
    # khối do anh viết (text, chiến lược, cổng, dừng sớm, …) không đổi so với bản 01/12 gốc
    owner = {k: reg[k] for k in OWNER_KEYS}
    assert set(reg) == set(OWNER_KEYS) | {"rule_set", "implementation"}
    assert hashlib.sha256(SS._canon(owner).encode("utf-8")).hexdigest() == OWNER_BLOCKS_SHA
    t = reg["text"]
    for frag in ("S1 n50-k2.0-m2.5-r1; S2 ma20-t3R-r1; S3 3m-top10-r0; S4 rsi5-nostop-r1; S3b 3m-top10-r1",
                 "First signal session: 2026-12-02", "Costs 0.50% per round trip", "Holm adjustment across the 5",
                 "3 consecutive equal-count blocks by exit date", "No changes to this registration after 2026-12-01",
                 "after ≥ 40 closed trades", "max drawdown ≤ 30%", "checked every session", "Rule set v3",
                 "swing.JUMP raised from 30.5% to 35%", "≥ 80 closed trades whose signals span ≥ 6 distinct calendar months",
                 "after ≥ 40 closed trades from ≥ 6 signal months"):
        assert frag in t, frag
    rules = reg["implementation"]["rules"]
    assert any("checked every session" in r and "chờ chấm" in r for r in rules)          # quy tắc 9 = đoạn text
    assert any("max của 3 cách" in r and "cluster_t" in r for r in rules)                 # quy tắc 4 = Holm cũ
    strats = SS.strategies(doc)
    assert [(s["id"], s["combo"]) for s in strats] == [
        ("S1", "S1:n50-k2.0-m2.5-r1"), ("S2", "S2:ma20-t3R-r1"), ("S3", "S3:3m-top10-r0"),
        ("S4", "S4:rsi5-nostop-r1"), ("S3b", "S3:3m-top10-r1")]
    for s, r in zip(strats, reg["strategies"]):
        assert {k: v for k, v in s["p"].items() if k != "select"} == r["params"]
    assert SS.first_session(doc) == FIRST
    assert reg["universe"]["top_n"] == SS.UNIVERSE_N == BS.UNIVERSE_N
    assert reg["early_stop"]["min_trades"] == SS.EARLY_MIN_N and reg["gate"]["min_trades"] == BS.GATE["min_trades"]
    assert reg["gate"]["holm"]["m"] == len(strats) and reg["gate"]["blocks"]["n"] == SS.BLOCKS_N
    assert reg["gate"]["min_signal_months"] == reg["early_stop"]["ci_min_signal_months"] == SS.MIN_MONTHS == 6
    assert "anh duyệt" in reg["implementation"]["author"] and "chưa được anh duyệt" not in reg["implementation"]["author"]


def test_tampered_preregistration_refuses(tmp_path, monkeypatch):
    doc = json.load(open(SS.PREREG_PATH, encoding="utf-8"))
    doc["registration"]["gate"]["min_pf"] = 1.1
    p = tmp_path / "prereg.json"
    p.write_text(json.dumps(doc, ensure_ascii=False))
    monkeypatch.setattr(SS, "PREREG_PATH", str(p))
    with pytest.raises(SS.RefuseError):
        SS.load_prereg()


# ---------------------------------------------------------------------------- cùng nến → cùng lệnh như backtest
def _backtest(net, L, rows, s):
    now = _now(L)
    kospi = SS.prepare(net.raw("KOSPI", 0), now)
    mkt = S.market_info(kospi)
    univ = {r["session"]: set(r["universe"]) for r in rows[1:]}
    stocks = {}
    for c in CODES:
        b = SS.prepare(net.raw(c, 0), now)
        if len(b["date"]) < S.WARMUP + 2:
            continue
        st = S.Stock(c, b, mkt)
        elig = np.array([int(d) in univ and c in univ[int(d)] for d in st.date])
        stocks[c] = st.restricted(elig)
    return BS.run_combo(stocks, s["family"], s["p"], start=FIRST), stocks, kospi


def test_ledger_equals_backtest_simulation_for_same_bars(net):
    L = _sessions(net)[-1]
    assert run_at(net, L, "--catch-up") == 0
    rows = _rows()
    assert [r["session"] for r in rows[1:]] == _sessions(net)          # bù đủ mọi phiên theo thứ tự
    state, strats = _state()
    n_closed = 0
    for s in strats:
        trades, stocks, kospi = _backtest(net, L, rows, s)
        led = state["st"][s["id"]]["trades"]
        want_c = sorted((t["code"], t["sig_date"], t["entry_date"], t["exit_date"], t["reason"], t["ret"], t["entry"],
                         t["exit"]) for t in trades if t["status"] == "closed")
        got_c = sorted((t["code"], t["sig"], t["entry_date"], t["exit_date"], t["reason"], t["ret"], t["entry"],
                        t["exit"]) for t in led.values() if t["status"] == "closed")
        assert got_c == want_c, s["id"]
        want_o = sorted((t["code"], t["sig_date"], t["entry_date"], t["entry"]) for t in trades if t["status"] == "open")
        got_o = sorted((t["code"], t["sig"], t["entry_date"], t["entry"]) for t in led.values() if t["status"] == "open")
        assert got_o == want_o, s["id"]
        assert sorted((t["code"], t["sig_date"]) for t in trades if t["status"] == "dropped") == \
            sorted((t["code"], t["sig"]) for t in led.values() if t["status"] == "dropped")
        # dừng lỗ / chốt lời ghi trong sổ = kế hoạch backtest
        bt = {(t["code"], t["sig_date"]): t for t in trades if t["status"] == "closed"}
        for t in led.values():
            if t["status"] == "closed":
                b = bt[(t["code"], t["sig"])]
                assert SS._dec(t["stop"]) == pytest.approx(b["stop"] if b["stop"] is not None else float("nan"),
                                                           nan_ok=True)
                assert t["risk_pct"] == b["risk_pct"] and t["hold"] == b["hold"]
        # danh mục chỉ từ giá đánh dấu trong sổ = backtest_swing.portfolio trên nến thật
        book = [t for t in trades if t["status"] in ("closed", "open")]
        if book:
            real = BS.portfolio(book, stocks, kospi["date"])
            mine = SS.portfolio_from_ledger(state["st"][s["id"]], state["sessions"])
            assert mine["taken"] == real["taken"] and mine["days"] == real["days"]
            assert mine["mdd"] == pytest.approx(real["mdd"], abs=1e-12)
            assert mine["final"] == pytest.approx(real["final"], abs=1e-12)
        n_closed += len(got_c)
    assert n_closed >= 20                                               # dữ liệu tổng hợp đủ lệnh để so
    assert state["st"]["S3"]["status"]["n"] > 0
    assert any(LATE_CODE in r["universe"] for r in rows[1:])            # mã mới niêm yết có mặt


# ---------------------------------------------------------------------------- chạy lại / bù phiên / không nhìn trước
def test_rerun_same_session_is_idempotent(net):
    days = _sessions(net)
    assert run_at(net, days[3], "--catch-up") == 0
    a = open(SS.LEDGER_PATH, "rb").read()
    assert run_at(net, days[3]) == 0
    assert open(SS.LEDGER_PATH, "rb").read() == a
    exp = json.load(open(SS.EXPORT_PATH, encoding="utf-8"))
    assert exp["run_status"] == "KHÔNG CÓ PHIÊN MỚI" and exp["sessions_logged_this_run"] == 0
    assert exp["ledger"]["rows"] == 5 and exp["ledger"]["sha256"] == hashlib.sha256(a).hexdigest()[:16]
    assert run_at(net, days[1]) == 0                                     # đồng hồ lùi: không ghi lại phiên cũ
    assert open(SS.LEDGER_PATH, "rb").read() == a
    assert run_at(net, days[4]) == 0
    b = open(SS.LEDGER_PATH, "rb").read()
    assert b.startswith(a) and b.count(b"\n") == a.count(b"\n") + 1     # chỉ nối thêm đúng một dòng
    assert open(SS.LEDGER_PATH + ".bak", "rb").read() == a              # bản trước giữ ở .bak
    assert run_at(net, days[4], hhmm="23:10") == 0
    assert open(SS.LEDGER_PATH, "rb").read() == b
    sess = [r["session"] for r in _rows()[1:]]
    assert sess == days[:5] and len(set(sess)) == len(sess)


def test_catch_up_equals_daily_runs(net, tmp_path, monkeypatch):
    days = _sessions(net)[:16]
    for d in days:
        assert run_at(net, d) == 0
    daily = _rows()
    monkeypatch.setattr(SS, "LEDGER_PATH", str(tmp_path / "catchup.jsonl"))
    assert run_at(net, days[-1], "--catch-up") == 0                     # một lượt bù 16 phiên
    catch = _rows()
    assert len(daily) == len(catch) == 17
    assert _strip(daily[0]) == _strip({k: v for k, v in catch[0].items() if k != "created_at"} | {
        "created_at": daily[0]["created_at"]})
    for a, b in zip(daily[1:], catch[1:]):
        assert _strip(a) == _strip(b), a["session"]
    assert [r["late"] for r in daily[1:]] == [0] * 16 and [r["late"] for r in catch[1:]] == list(range(15, -1, -1))
    assert any(e["k"] == "entry" for r in daily[1:] for blk in r["strategies"].values() for e in blk["events"])
    # mã niêm yết muộn đi qua mốc 252 phiên trong cửa sổ, có mặt trong danh sách (chạy hằng ngày = chạy bù)
    assert any(LATE_CODE in r["universe"] for r in daily[1:4])


def test_new_listing_is_valid_from_its_252nd_bar_in_a_daily_world():
    strats = SS.strategies(SS.load_prereg())
    b = _synth(252, seed=5)
    idx = _synth(300, seed=7, vol=0.008, base=2500.0)
    W = SS.build_world({"000770": b}, idx, strats, {int(b["date"][-1]): ["000770"]})
    assert "000770" in W["restricted"]                                  # trước đây: bị loại vì chuỗi < 254 nến
    assert bool(W["restricted"]["000770"].ind["valid"][251]) and not W["restricted"]["000770"].ind["valid"][250]


def test_late_morning_run_catches_up_previous_session(net):
    days = _sessions(net)
    assert run_at(net, days[0]) == 0
    # chạy trễ qua nửa đêm (trước 09:00 hôm sau): vẫn là phiên của lượt chạy → ghi phiên days[1]
    nxt = _dt.date(days[1] // 10000, days[1] // 100 % 100, days[1] % 100) + _dt.timedelta(days=1)
    net.now_d = int(nxt.strftime("%Y%m%d"))
    assert SS.main(["--as-of", nxt.isoformat() + "T00:30"]) == 0
    assert [r["session"] for r in _rows()[1:]] == days[:2]
    # chạy trong phiên (trước 20:10): nến hôm nay chưa đóng → không ghi hôm nay
    assert run_at(net, days[2], hhmm="15:00") == 0
    assert [r["session"] for r in _rows()[1:]] == days[:2]


def test_future_bars_never_change_logged_rows(net, tmp_path, monkeypatch):
    days = _sessions(net)
    cut = days[8]
    for d in days[:9]:
        assert run_at(net, d) == 0
    before = open(SS.LEDGER_PATH, "rb").read()
    rows_before = _rows()
    net.alter_after(cut)                                                 # tương lai khác hẳn
    for d in days[9:14]:
        assert run_at(net, d) == 0
    assert open(SS.LEDGER_PATH, "rb").read().startswith(before)        # dòng cũ giữ nguyên từng byte
    # sổ mới bù từ đầu với tương lai đã đổi: các phiên ≤ cut ra ĐÚNG như lúc ghi khi chưa có tương lai
    monkeypatch.setattr(SS, "LEDGER_PATH", str(tmp_path / "fresh.jsonl"))
    assert run_at(net, days[13], "--catch-up") == 0
    fresh = {r["session"]: r for r in _rows()[1:]}
    for r in rows_before[1:]:
        assert _strip(fresh[r["session"]]) == _strip(r), r["session"]


def test_catch_up_beyond_limit_needs_explicit_flag(net):
    days = _sessions(net)
    assert run_at(net, days[4]) == 2 and not os.path.exists(SS.LEDGER_PATH)     # chưa có sổ: > 3 phiên
    assert run_at(net, days[2]) == 0                                             # 3 phiên: được
    assert run_at(net, days[8]) == 2                                             # 6 phiên > 5
    assert len(_rows()) == 4
    assert run_at(net, days[8], "--catch-up") == 0
    rows = _rows()
    assert [r["session"] for r in rows[1:]] == days[:9]
    assert [r["late"] for r in rows[1:]] == [2, 1, 0, 5, 4, 3, 2, 1, 0]
    exp = json.load(open(SS.EXPORT_PATH, encoding="utf-8"))
    assert exp["late_sessions"] == 7 and any("ghi bù" in w for w in exp["warnings"])


# ---------------------------------------------------------------------------- dừng sớm / cổng / Holm
def _meta():
    return {"at": "2027-01-01T20:45:00+09:00", "rules_hash": RULES_HASH, "code_hash": CODE_HASH,
            "basis": {}, "missing": {}}


def _bare_world(strats):
    idx = {"date": np.array([20250102], dtype=np.int64), "close": np.array([1.0])}
    return {"mkt": S.market_info(idx), "full": {}, "restricted": {}, "masks": {s["id"]: {} for s in strats},
            "sim": {}, "pool": {}}


def _inject(state, sid, n, rets, sessions, start=0, base=0.0, with_base=True, risk=0.08, entry_same=False,
            draws=("Y",), stride=1):
    """n lệnh đã đóng (tín hiệu / vào / ra rải theo `sessions`, cách nhau `stride` phiên), có hoặc chưa có đối chứng."""
    ss = state["st"][sid]
    for i in range(n):
        j = ((start + i) * stride) % (len(sessions) - 2)
        sig, e, x = sessions[j], sessions[j + 1], sessions[j + 2]
        if entry_same:
            sig, e, x = sessions[0], sessions[1], sessions[2]
        code = f"X{start + i:05d}"
        r = rets[i % len(rets)]
        for ev in ({"k": "signal", "code": code, "sig": sig, "prio": 0.0},
                   {"k": "entry", "code": code, "sig": sig, "entry_date": e, "entry": 100.0, "stop": None,
                    "target": None, "risk_pct": risk, "draws": list(draws)},
                   {"k": "exit", "code": code, "sig": sig, "entry_date": e, "exit_date": x, "exit": 100.0 * (1 + r),
                    "reason": "time", "gross": r + 0.005, "ret": r, "r": r / risk, "hold": 2}):
            SS._apply_event(ss, ev, x)
        if with_base:
            SS._apply_event(ss, {"k": "base", "code": code, "sig": sig, "base": base, "base_n": 20}, x)


def _months_sessions():
    """Phiên giả rải cả năm 2027 (260 phiên, 04/01 → 31/12)."""
    return [int(x) for x in _dates(260, "2027-01-04")]


def _n_months(state, sid):
    return len({t["sig"] // 100 for t in state["st"][sid]["trades"].values() if t["status"] == "closed"})


def test_early_stop_rule_boundaries():
    ok = {"n": 39, "ci": (-0.05, -0.001), "mdd": 0.10, "months": 6}
    assert SS.early_stop_reason(ok) is None                             # 39 lệnh: chưa xét KTC
    assert "40 lệnh" in SS.early_stop_reason(dict(ok, n=40))
    assert SS.early_stop_reason(dict(ok, n=40, months=5)) is None                 # KTC chờ ≥ 6 tháng tín hiệu
    assert SS.early_stop_reason(dict(ok, n=40, ci=(-0.05, 0.0))) is None          # cận trên phải < 0
    assert SS.early_stop_reason(dict(ok, n=400, ci=(float("nan"), float("nan")))) is None
    assert "sụt giảm" in SS.early_stop_reason({"n": 3, "ci": (0.0, 0.1), "mdd": 0.3001, "months": 1})  # không cần tháng
    assert SS.early_stop_reason({"n": 3, "ci": (0.0, 0.1), "mdd": 0.30, "months": 1}) is None


def test_early_stop_triggers_exactly_at_40_and_is_permanent(net):
    doc = SS.load_prereg()
    strats = SS.strategies(doc)
    state = SS.new_state(strats)
    sess = _months_sessions()
    state["sessions"] = sess[:200]
    W = _bare_world(strats)
    _inject(state, "S4", 39, [-0.03, -0.02, -0.04], sess[:200], risk=0.08, stride=5)     # tín hiệu 01 → 09/2027
    assert _n_months(state, "S4") >= SS.MIN_MONTHS
    r1 = SS.process_session(state, W, strats, sess[200], [], _meta())
    st4 = r1["strategies"]["S4"]["status"]
    assert st4["state"] == "ghi" and st4["n"] == 39 and SS._dec(st4["ci"][1]) < 0
    _inject(state, "S4", 1, [-0.03], sess[:201], start=39, stride=5)
    r2 = SS.process_session(state, W, strats, sess[201], [], _meta())
    st4 = r2["strategies"]["S4"]["status"]
    assert st4["state"] == "dung_som" and st4["stopped"]["n"] == 40 and st4["label"].startswith("dừng sớm — ")
    assert [e["k"] for e in r2["strategies"]["S4"]["events"]] == ["early_stop"]
    # vĩnh viễn: kết quả tốt về sau không mở lại, không chấm cổng dù đủ 80 lệnh
    _inject(state, "S4", 60, [0.2], sess[:202], start=40)
    r3 = SS.process_session(state, W, strats, sess[202], [], _meta())
    st4 = r3["strategies"]["S4"]["status"]
    assert st4["state"] == "dung_som" and st4["n"] == 100 and st4["verdict"] is None
    assert not [e for e in r3["strategies"]["S4"]["events"] if e["k"] in ("early_stop", "gate_freeze", "verdict")]
    assert all(r["strategies"][s]["status"]["state"] == "ghi" for r in (r1, r2, r3) for s in ("S1", "S2", "S3"))


def test_early_stop_on_portfolio_drawdown_before_40_trades():
    strats = SS.strategies(SS.load_prereg())
    state = SS.new_state(strats)
    sess = _months_sessions()
    state["sessions"] = sess[:10]
    _inject(state, "S3", 10, [-0.6], sess[:10], entry_same=True, risk=0.08)   # 10 vị thế × 6,25% × −60%
    r = SS.process_session(state, _bare_world(strats), strats, sess[10], [], _meta())
    st3 = r["strategies"]["S3"]["status"]
    assert st3["state"] == "dung_som" and st3["n"] == 10 and SS._dec(st3["mdd"]) > 0.30
    assert "sụt giảm danh mục" in st3["stopped"]["reason"]


def test_gate_evaluated_once_at_80_then_frozen_and_early_stop_still_checked_after_pass():
    strats = SS.strategies(SS.load_prereg())
    state = SS.new_state(strats)
    sess = _months_sessions()
    state["sessions"] = sess[:240]
    W = _bare_world(strats)
    rets = [0.04, 0.03, -0.01, 0.05, 0.02]
    _inject(state, "S2", 79, rets, sess[:240], risk=0.05, stride=3)
    months = _n_months(state, "S2")
    assert months >= SS.MIN_MONTHS
    r = SS.process_session(state, W, strats, sess[240], [], _meta())
    assert r["strategies"]["S2"]["status"]["state"] == "ghi"
    assert r["strategies"]["S2"]["status"]["label"] == f"đang ghi (79/80 lệnh, {months}/6 tháng tín hiệu)"
    # 3 lệnh đóng cùng phiên → 82 ≥ 80 (và ≥ 6 tháng): đóng băng 82 lệnh; đối chứng đã đóng hết → chấm luôn phiên này
    _inject(state, "S2", 3, rets, sess[:241], start=79, risk=0.05, stride=3)
    r = SS.process_session(state, W, strats, sess[241], [], _meta())
    blk = r["strategies"]["S2"]
    ks = [e["k"] for e in blk["events"]]
    assert ks == ["gate_freeze", "verdict"]
    fz = blk["events"][0]
    assert fz["n"] == 82 and len(fz["keys"]) == 82 and fz["session"] == sess[241]
    assert fz["months"] == _n_months(state, "S2") >= SS.MIN_MONTHS
    assert fz["p2_raw"] == max(fz["p2_boot"], fz["p2_mbb"], fz["p2_crt"])        # p Holm = max 3 cách
    v = blk["status"]["verdict"]
    assert [c["id"] for c in v["criteria"]] == [1, 2, 3, 4, 5, 6]
    assert v["criteria"][0]["value"] == 82 and v["criteria"][0]["months"] == fz["months"]
    assert v["pass"] is True and blk["status"]["state"] == "dat"
    assert blk["status"]["label"] == "đạt cổng — chờ anh duyệt chạy thử"
    assert v["p2_holm"] == pytest.approx(min(1.0, 5 * v["p2_raw"]))           # chiến lược khác chưa chấm: p = 1
    # về sau 200 lệnh lỗ: phán quyết KHÔNG đổi, không chấm lại — nhưng dừng sớm VẪN kiểm (mọi phiên) → loại bỏ
    _inject(state, "S2", 200, [-0.09], sess[:242], start=82, risk=0.05)
    r = SS.process_session(state, W, strats, sess[242], [], _meta())
    blk = r["strategies"]["S2"]
    assert [e["k"] for e in blk["events"]] == ["early_stop"] and blk["events"][0]["after"] == "dat"
    assert blk["status"]["verdict"] == v and blk["status"]["state"] == "dung_som"
    assert blk["status"]["label"].startswith("dừng sớm sau khi đạt cổng — ")
    r = SS.process_session(state, W, strats, sess[243], [], _meta())
    blk = r["strategies"]["S2"]
    assert not [e for e in blk["events"] if e["k"] in ("gate_freeze", "verdict", "early_stop")]
    assert blk["status"]["verdict"] == v and blk["status"]["state"] == "dung_som" and blk["status"]["n"] == 282


def test_early_stop_while_waiting_for_gate_baselines_blocks_the_verdict():
    strats = SS.strategies(SS.load_prereg())
    state = SS.new_state(strats)
    sess = _months_sessions()
    state["sessions"] = sess[:240]
    W = _bare_world(strats)
    _inject(state, "S1", 78, [0.02, 0.03, 0.01], sess[:240], risk=0.05, stride=3)
    _inject(state, "S1", 2, [0.01], sess[:240], start=78, risk=0.05, with_base=False, stride=3)
    r = SS.process_session(state, W, strats, sess[240], [], _meta())
    assert r["strategies"]["S1"]["status"]["state"] == "cho_cham"
    _inject(state, "S1", 10, [-0.8], sess[:241], start=80, entry_same=True, risk=0.08)   # sụt giảm > 30%
    r = SS.process_session(state, W, strats, sess[241], [], _meta())
    blk = r["strategies"]["S1"]
    assert blk["status"]["state"] == "dung_som" and blk["status"]["stopped"]["after"] == "cho_cham"
    assert blk["status"]["label"].startswith("dừng sớm khi đang chờ chấm cổng — ")
    ss = state["st"]["S1"]
    for code, sig in sorted(k for k, t in ss["trades"].items() if not t.get("base_done")):
        SS._apply_event(ss, {"k": "base", "code": code, "sig": sig, "base": 0.0, "base_n": 20}, sess[242])
    r = SS.process_session(state, W, strats, sess[242], [], _meta())
    assert not [e for e in r["strategies"]["S1"]["events"] if e["k"] == "verdict"]
    assert r["strategies"]["S1"]["status"]["verdict"] is None


def test_gate_waits_for_baselines_of_frozen_set_and_fails_on_bad_stats():
    strats = SS.strategies(SS.load_prereg())
    state = SS.new_state(strats)
    sess = _months_sessions()
    state["sessions"] = sess[:240]
    W = _bare_world(strats)
    _inject(state, "S1", 78, [0.02, -0.03, 0.01], sess[:240], risk=0.05, base=0.01, stride=3)
    _inject(state, "S1", 2, [0.01], sess[:240], start=78, risk=0.05, with_base=False, stride=3)
    r = SS.process_session(state, W, strats, sess[240], [], _meta())
    st1 = r["strategies"]["S1"]["status"]
    assert st1["state"] == "cho_cham" and st1["verdict"] is None and st1["waiting_base"] == 2
    assert "chờ 2 lệnh đối chứng" in st1["label"]
    ss = state["st"]["S1"]
    for code, sig in sorted(k for k, t in ss["trades"].items() if not t.get("base_done")):
        SS._apply_event(ss, {"k": "base", "code": code, "sig": sig, "base": 0.0, "base_n": 20}, sess[241])
    _inject(state, "S1", 30, [0.5], sess[:241], start=80, risk=0.05)       # lệnh SAU đóng băng không vào cổng
    r = SS.process_session(state, W, strats, sess[241], [], _meta())
    blk = r["strategies"]["S1"]
    assert [e["k"] for e in blk["events"]] == ["verdict"]
    v = blk["status"]["verdict"]
    assert v["pass"] is False and blk["status"]["state"] == "truot" and blk["status"]["label"] == "trượt cổng"
    assert 2 in v["failed"] and v["criteria"][0]["value"] == 80


def test_holm_p_is_max_of_three_methods_like_backtest_strict_view():
    strats = SS.strategies(SS.load_prereg())
    s2 = next(s for s in strats if s["id"] == "S2")
    state = SS.new_state(strats)
    sess = _months_sessions()
    state["sessions"] = sess[:120]
    _inject(state, "S2", 60, [0.04, -0.02, 0.03, -0.05], sess[:120], risk=0.05, base=0.01)
    st = SS.strategy_stats(state["st"]["S2"], state["sessions"], s2, B=400)
    closed = sorted((t for t in state["st"]["S2"]["trades"].values()), key=SS._exit_key)
    r = np.array([t["ret"] for t in closed])
    mo = [t["sig"] // 100 for t in closed]
    assert st["months"] == len(set(mo)) == 3
    assert st["p2_boot"] == BS.boot_p(r, mo, B=400, seed=BS.seed_of(s2["combo"], "shadow"))
    assert st["p2_crt"] == BS.cluster_t(r, mo)["p"]
    assert st["p2_raw"] == max(st["p2_boot"], st["p2_mbb"], st["p2_crt"])
    assert st["p4_raw"] == max(st["p4_boot"], st["p4_mbb"], st["p4_crt"])


def test_gate_and_ci_early_stop_wait_for_six_signal_months():
    """Anh quyết 01/12: đủ 80 lệnh nhưng tín hiệu chỉ trong 1 tháng → CHƯA đóng băng (KTC cụm tháng không xác định, cổng
    sẽ trượt vì lịch); đóng băng ở phiên đầu tiên tín hiệu trải ≥ 6 tháng. Luật dừng sớm theo KTC cũng chờ 6 tháng."""
    strats = SS.strategies(SS.load_prereg())
    W = _bare_world(strats)
    sess = _months_sessions()
    first_of = {}
    for i, d in enumerate(sess):
        first_of.setdefault(d // 100, i)
    starts = [first_of[m] for m in sorted(first_of)]                   # chỉ số phiên đầu mỗi tháng 2027
    state = SS.new_state(strats)
    state["sessions"] = sess[:130]
    _inject(state, "S4", 85, [0.05, 0.04, -0.01], sess[:20], risk=0.08, base=0.0)   # 04 → 29/01/2027: một tháng
    r = SS.process_session(state, W, strats, sess[130], [], _meta())
    blk = r["strategies"]["S4"]
    assert blk["status"]["state"] == "ghi" and blk["status"]["n"] == 85 and blk["status"]["months"] == 1
    assert not [e for e in blk["events"] if e["k"] in ("gate_freeze", "verdict")]
    assert blk["status"]["label"] == "đang ghi (85/80 lệnh, 1/6 tháng tín hiệu)"
    for m in range(1, 5):                                                # thêm 1 lệnh mỗi tháng 02 → 05: 5 tháng
        k = starts[m]
        _inject(state, "S4", 1, [0.03], sess[k:k + 3], start=84 + m, base=0.0)
    r = SS.process_session(state, W, strats, sess[131], [], _meta())
    blk = r["strategies"]["S4"]
    assert blk["status"]["state"] == "ghi" and blk["status"]["months"] == 5 and not blk["events"]
    k = starts[5]                                                        # tháng 06 → đủ 6 tháng: đóng băng + chấm
    _inject(state, "S4", 1, [0.03], sess[k:k + 3], start=89, base=0.0)
    r = SS.process_session(state, W, strats, sess[132], [], _meta())
    blk = r["strategies"]["S4"]
    fz = blk["events"][0]
    assert fz["k"] == "gate_freeze" and fz["n"] == 90 and fz["months"] == 6 and fz["session"] == sess[132]
    assert blk["status"]["verdict"]["criteria"][0]["pass"] is True
    # dừng sớm theo KTC: 45 lệnh lỗ trong 2 tháng → cận trên KTC < 0 nhưng chưa đủ 6 tháng → vẫn ghi
    st2 = SS.new_state(strats)
    st2["sessions"] = sess[:60]
    _inject(st2, "S2", 45, [-0.03, -0.02, -0.04], sess[:40], risk=0.05)
    r = SS.process_session(st2, W, strats, sess[60], [], _meta())
    s2 = r["strategies"]["S2"]["status"]
    assert s2["state"] == "ghi" and s2["n"] == 45 and s2["months"] == 2 and SS._dec(s2["ci"][1]) < 0
    assert SS._dec(s2["mdd"]) < 0.30


def test_holm_sequential_math():
    ids = ["S1", "S2", "S3", "S4", "S3b"]
    assert SS.holm_seq("S1", 0.004, {}, ids) == pytest.approx(0.02)
    assert SS.holm_seq("S1", 0.006, {}, ids) == pytest.approx(0.03)
    assert SS.holm_seq("S1", 0.006, {"S2": 0.001}, ids) == pytest.approx(0.024)     # max(5×0,001; 4×0,006)
    assert SS.holm_seq("S1", 0.001, {"S2": 0.004}, ids) == pytest.approx(0.005)
    assert SS.holm_seq("S1", float("nan"), {}, ids) == 1.0
    full = BS.holm({"S1": 0.006, "S2": 0.001, "S3": 0.002, "S4": 0.5, "S3b": 0.9})
    seq = SS.holm_seq("S1", 0.006, {"S2": 0.001}, ids)
    assert seq >= full["S1"]                                             # p chưa chấm = 1 → bảo thủ hơn Holm đầy đủ
    assert SS.HOLM_ALPHA == pytest.approx(0.025)
    assert SS.holm_seq("S1", 0.0049, {}, ids) <= SS.HOLM_ALPHA < SS.holm_seq("S1", 0.0051, {}, ids)


def test_three_blocks_split_by_exit_order():
    assert SS.three_blocks([1.0, 2.0]) is None
    b = SS.three_blocks(list(range(80)))
    assert len(b) == 3 and b[0] == pytest.approx(13.0) and b[2] == pytest.approx(66.5)    # 27/27/26 lệnh


# ---------------------------------------------------------------------------- đối chứng ngẫu nhiên
def test_baseline_draws_are_frozen_deterministic_and_constrained(net):
    days = _sessions(net)
    for d in days[:12]:
        assert run_at(net, d) == 0
    rows = _rows()
    univ = {r["session"]: set(r["universe"]) for r in rows[1:]}
    state, strats = _state()
    seen = 0
    for (sid, (code, sig)), t in _all_trades(state).items():
        if "draws" not in t:
            continue
        s = next(x for x in strats if x["id"] == sid)
        assert len(t["draws"]) == SS.REPS
        assert set(t["draws"]) <= univ[sig]                                  # cùng danh sách phiên tín hiệu
        E = next(x for x in state["sessions"] if x > sig)
        for c in t["draws"]:
            b = SS.prepare(net.raw(c, 0), _now(E))
            st = S.Stock(c, b, S.market_info(SS.prepare(net.raw("KOSPI", 0), _now(E))))
            ti = SS._idx(st, sig)
            assert ti is not None and int(st.date[ti + 1]) == E          # vào lệnh cùng phiên với lệnh thật
            assert BS._state_ok(s["family"], st, ti)                       # đúng trạng thái xuất phát luật thoát
        seen += 1
    assert seen >= 3
    # rút lại với cùng seed → cùng kết quả
    L = days[11]
    t0 = next(t for t in _all_trades(state).values() if "draws" in t)
    sid = next(k[0] for k, v in _all_trades(state).items() if v is t0)
    s = next(x for x in strats if x["id"] == sid)
    now = _now(L)
    bars = {c: SS.prepare(net.raw(c, 0), now) for c in CODES}
    W = SS.build_world(bars, SS.prepare(net.raw("KOSPI", 0), now), strats,
                       {r["session"]: r["universe"] for r in rows[1:]})
    E = next(x for x in state["sessions"] if x > t0["sig"])
    a = SS.draw_baseline(W, s, t0["code"], t0["sig"], E, rows[[r.get("session") for r in rows].index(t0["sig"])][
        "universe"])
    assert a == t0["draws"]


def test_trade_without_any_baseline_draw_resolves_immediately():
    strats = SS.strategies(SS.load_prereg())
    state = SS.new_state(strats)
    sess = _months_sessions()
    state["sessions"] = sess[:10]
    _inject(state, "S1", 1, [0.01], sess[:10], with_base=False, draws=())
    r = SS.process_session(state, _bare_world(strats), strats, sess[10], [], _meta())
    tr = next(iter(state["st"]["S1"]["trades"].values()))
    assert tr["base_done"] and tr["base"] is None and tr["base_n"] == 0
    assert [e["k"] for e in r["strategies"]["S1"]["events"]] == ["base"]


def test_baseline_draw_without_data_is_dropped_after_horizon():
    strats = SS.strategies(SS.load_prereg())
    state = SS.new_state(strats)
    sess = _months_sessions()
    state["sessions"] = sess[:60]
    _inject(state, "S4", 1, [0.01], sess[:4], with_base=False, draws=("NODATA",))
    W = _bare_world(strats)
    r = SS.process_session(state, W, strats, sess[60], [], _meta())      # 58 phiên sau tín hiệu > 7 + 20
    tr = next(iter(state["st"]["S4"]["trades"].values()))
    assert tr["base_done"] and tr["base"] is None and tr["base_n"] == 0
    assert [e["k"] for e in r["strategies"]["S4"]["events"]] == ["base"]


# ---------------------------------------------------------------------------- điều chỉnh giá / nhảy giá / hủy niêm yết
def test_split_rescales_open_trade_and_matches_a_fresh_rebuild(net, tmp_path, monkeypatch):
    days = _sessions(net)
    for d in days[:8]:
        assert run_at(net, d) == 0
    state, strats = _state()
    sid, key, t = _open_trade(state, days[7])
    X = key[0]
    b = net.stocks[X]                                                    # chia tách 2:1, Naver điều chỉnh cả lịch sử
    for k in OHLC:
        b[k] *= 0.5
    b["volume"] *= 2.0
    net.shares[X] *= 2.0
    for d in days[8:12]:
        assert run_at(net, d) == 0
    rows = _rows()
    ev = [e for e in rows[9]["strategies"][sid]["events"] if e.get("code") == X and e["k"] == "rescale"]
    assert ev and ev[0]["factor"] == pytest.approx(0.5)
    state2, _ = _state()
    t2 = state2["st"][sid]["trades"][key]
    assert t2["status"] in ("open", "closed") and t2["entry"] == pytest.approx(t["entry"] * 0.5)
    assert not [x for x in _all_trades(state2).values() if x.get("why") == "data_revised"]
    # bù lại từ đầu trên chuỗi đã điều chỉnh (= backtest) → cùng lệnh, cùng lợi suất, cùng thống kê
    monkeypatch.setattr(SS, "LEDGER_PATH", str(tmp_path / "fresh.jsonl"))
    assert run_at(net, days[11], "--catch-up") == 0
    fresh, _ = _state()
    for s in strats:
        def sig(st):
            return sorted((k, x["status"], x.get("exit_date"), x.get("reason"), x.get("ret"))
                          for k, x in st["st"][s["id"]]["trades"].items())
        assert sig(state2) == sig(fresh), s["id"]
        a, f = state2["st"][s["id"]]["status"], fresh["st"][s["id"]]["status"]
        assert (a["n"], a["open"], a["mean"]) == (f["n"], f["open"], f["mean"])
        assert a["mdd"] == pytest.approx(f["mdd"], abs=1e-12)


def test_revision_that_breaks_the_return_path_drops_the_trade(net):
    days = _sessions(net)
    for d in days[:8]:
        assert run_at(net, d) == 0
    state, _ = _state()
    sid, key, t = _open_trade(state, days[6])
    X = key[0]
    b = net.stocks[X]
    k = int(np.searchsorted(b["date"], days[6], side="right"))
    for f in OHLC:                                                       # chỉ phần trước đổi → đường lợi suất gãy
        b[f][:k] *= 0.5
    assert run_at(net, days[8]) == 0
    ev = [e for e in _rows()[9]["strategies"][sid]["events"] if e.get("code") == X and e["sig"] == key[1]]
    assert ev and ev[0]["k"] == "drop" and ev[0]["why"] == "data_revised"
    exp = json.load(open(SS.EXPORT_PATH, encoding="utf-8"))
    assert next(x for x in exp["summary"]["strategies"] if x["id"] == sid)["dropped_revised"] >= 1


def test_jump_while_holding_waits_two_sessions_then_drops_with_shadow_return(net):
    days = _sessions(net)
    for d in days[:8]:
        assert run_at(net, d) == 0
    state, _ = _state()
    sid, key, t = _open_trade(state, days[7])
    X = key[0]
    b = net.stocks[X]
    j = int(np.searchsorted(b["date"], days[8]))
    for k in OHLC:
        b[k][j:] *= 1.45                                                 # +45% một phiên: vượt swing.JUMP
    mark7 = _rows()[8]["strategies"][sid]["marks"][X]
    for d in days[8:11]:
        assert run_at(net, d) == 0
    rows = _rows()
    for i in (9, 10):                                                    # phiên nhảy + 1 phiên: chờ, giữ giá đánh dấu
        blk = rows[i]["strategies"][sid]
        assert blk["carried"].get(X) == "jump" and blk["marks"][X] == mark7
        assert not [e for e in blk["events"] if e.get("code") == X and e["sig"] == key[1]]
    ev = [e for e in rows[11]["strategies"][sid]["events"] if e.get("code") == X and e["sig"] == key[1]]
    assert ev and ev[0]["k"] == "drop" and ev[0]["why"] == "jump" and ev[0]["date"] == days[8]
    assert ev[0]["shadow_ret"] == pytest.approx(b["close"][j] / t["entry"] - 1.0 - S.COST_RT)
    exp = json.load(open(SS.EXPORT_PATH, encoding="utf-8"))
    row = next(x for x in exp["summary"]["strategies"] if x["id"] == sid)
    assert row["dropped_jump"] >= 1 and row["jump_shadow_mean"] is not None


@pytest.mark.parametrize("mode", ["series_ends", "no_data"])
def test_delisted_holding_is_force_closed_after_5_sessions_and_counted(net, mode):
    days = _sessions(net)
    for d in days[:8]:
        assert run_at(net, d) == 0
    state, _ = _state()
    sid, key, t = _open_trade(state, days[7])
    X = key[0]
    if mode == "series_ends":
        net.trunc[X] = days[7]
    else:
        net.missing.add(X)
    net.delisted.add(X)
    last_close = float(net.stocks[X]["close"][int(np.searchsorted(net.stocks[X]["date"], days[7]))])
    for d in days[8:13]:
        assert run_at(net, d) == 0
    rows = _rows()
    for i in range(9, 13):                                               # 4 phiên không nến: giữ giá, ghi 'stale'
        blk = rows[i]["strategies"][sid]
        assert blk["carried"].get(X) == "stale" and blk["marks"][X] == pytest.approx(last_close)
    assert any("không có nến" in w for w in rows[9]["warnings"])
    ex = [e for e in rows[13]["strategies"][sid]["events"] if e.get("code") == X and e["sig"] == key[1]]
    assert ex and ex[0]["k"] == "exit" and ex[0]["forced"] is True and ex[0]["reason"] == "ngung_gd_huy_niem_yet"
    assert ex[0]["exit_date"] == days[7] and ex[0]["exit"] == pytest.approx(last_close)
    assert ex[0]["ret"] == pytest.approx(last_close / t["entry"] - 1.0 - S.COST_RT)
    exp = json.load(open(SS.EXPORT_PATH, encoding="utf-8"))
    row = next(x for x in exp["summary"]["strategies"] if x["id"] == sid)
    assert row["forced"] >= 1


# ---------------------------------------------------------------------------- export / sức khỏe / CLI
def test_export_never_reveals_tickers_or_entry_prices(net):
    days = _sessions(net)
    for d in days[:14]:
        assert run_at(net, d) == 0
    rows = _rows()
    led_codes = set()
    for r in rows[1:]:
        led_codes |= set(r["universe"])
        led_codes |= set(r["data"]["missing_codes"])
        for blk in r["strategies"].values():
            for e in blk["events"]:
                if "code" in e:
                    led_codes.add(e["code"])
                led_codes |= set(e.get("draws") or [])
            led_codes |= set(blk["marks"]) | set(blk["carried"])
    assert any(e["k"] == "entry" for r in rows[1:] for b in r["strategies"].values() for e in b["events"])
    text = open(SS.EXPORT_PATH, encoding="utf-8").read()
    assert not [c for c in led_codes if c in text]
    exp = json.loads(text)

    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)

    ks = set(keys(exp))
    assert not ks & {"code", "codes", "ticker", "tickers", "entry", "entry_price", "draws", "universe", "marks", "keys",
                     "signals", "events", "carried", "missing_codes"}
    assert exp["run_status"] == "OK" and exp["session_date"] == _dt.date(days[13] // 10000, days[13] // 100 % 100,
                                                                          days[13] % 100).isoformat()
    assert exp["rule_check"]["ok"] and exp["rule_check"]["code_hash"]["now"] == CODE_HASH
    assert exp["rule_check"]["backtest_swing_sha256"]["ok"] and exp["rule_check"]["shadow_ok"]
    raw = open(SS.LEDGER_PATH, "rb").read()
    assert exp["ledger"] == {"rows": 15, "sha256": hashlib.sha256(raw).hexdigest()[:16]}
    sm = {x["id"]: x for x in exp["summary"]["strategies"]}
    assert list(sm) == ["S1", "S2", "S3", "S4", "S3b"]
    for x in sm.values():
        assert x["status"].startswith("đang ghi (") and isinstance(x["open"], int)
        # Holm (nếu chấm hôm nay) = 5 × p, trần 1; một cụm tháng → p không xác định → p = 1
        want = 1.0 if x["p2_raw"] is None else min(1.0, 5 * x["p2_raw"])
        assert x["p2_holm_now"] == pytest.approx(want)
    assert "không phải" in exp["disclaimer"]
    # bản in ra màn hình cũng không có mã
    assert not re.search(r"(?<!\d)\d{6}(?!\d)", SS.summary_text(exp).replace(CODE_HASH, ""))
    # mốc: chỉ mã băm + số dòng, không mã cổ phiếu
    anc = open(SS._anchor_path(), encoding="utf-8").read()
    assert json.loads(anc)["rows"] == 15 and not [c for c in led_codes if c in anc]


def test_rule_hash_mismatch_refuses_to_log(net, monkeypatch, capsys):
    days = _sessions(net)
    assert run_at(net, days[0]) == 0
    before = open(SS.LEDGER_PATH, "rb").read()
    calls = net.calls
    monkeypatch.setattr(BS, "code_hash", lambda: "000000000000")
    assert run_at(net, days[1]) == 2
    assert open(SS.LEDGER_PATH, "rb").read() == before
    assert not os.path.exists(SS.EXPORT_PATH)                             # export cũ bị xóa
    assert net.calls == calls                                            # từ chối TRƯỚC khi tải mạng
    assert "mã băm lệch" in capsys.readouterr().err
    monkeypatch.setattr(BS, "code_hash", lambda: "982f86e4439e")
    monkeypatch.setattr(BS, "rules_hash", lambda protocol=None: "ffffffffffff")
    assert run_at(net, days[1]) == 2 and open(SS.LEDGER_PATH, "rb").read() == before


def test_backtest_swing_or_shadow_source_change_refuses(net, monkeypatch, tmp_path, capsys):
    """Thống kê cổng (boot_p, holm, profit_factor, portfolio…) nằm ở backtest_swing.py; tham số sổ ở swing_shadow.py —
    sửa một dòng ở bất kỳ file nào → từ chối ghi, trước khi tải mạng."""
    days = _sessions(net)
    assert run_at(net, days[0]) == 0
    before = open(SS.LEDGER_PATH, "rb").read()
    calls = net.calls
    bt = tmp_path / "backtest_swing.py"
    bt.write_bytes(open(BS.__file__, "rb").read() + b"\n# 1 dong chu thich\n")
    with monkeypatch.context() as m:
        m.setattr(BS, "__file__", str(bt))
        assert run_at(net, days[1]) == 2
        assert "backtest_swing_sha256" in capsys.readouterr().err
    sh = tmp_path / "swing_shadow.py"
    sh.write_bytes(open(SS.SHADOW_FILE, "rb").read().replace(b"MAX_WAIT = 60 ", b"MAX_WAIT = 99 "))
    monkeypatch.setattr(SS, "SHADOW_FILE", str(sh))
    assert run_at(net, days[1]) == 2
    assert "swing_shadow.py đã đổi" in capsys.readouterr().err
    assert open(SS.LEDGER_PATH, "rb").read() == before and net.calls == calls


@pytest.mark.parametrize("case", ["universe_small", "bars_missing", "one_bar_missing", "index_missing", "index_stale",
                                  "index_hole", "ledger_corrupt", "ledger_empty", "caps_no_kosdaq",
                                  "caps_truncated", "universe_shift"])
def test_health_gates_exit_2_without_writes(net, monkeypatch, case, capsys):
    days = _sessions(net)
    assert run_at(net, days[0]) == 0
    before = open(SS.LEDGER_PATH, "rb").read()
    d = days[1]
    if case == "universe_small":
        monkeypatch.setattr(SS, "MIN_UNIVERSE", 30)
    elif case == "bars_missing":
        net.missing = set(_rows()[1]["universe"][:5])                    # 5/20 mã lớn nhất
    elif case == "one_bar_missing":
        net.missing = set(_rows()[1]["universe"][:1])                    # 1/20 = 5% > 1%
    elif case == "index_missing":
        net.kospi_missing = True
    elif case == "index_stale":
        k = int(np.searchsorted(net.index["date"], days[1]))
        net.index = {kk: v[:k] for kk, v in net.index.items()}           # chỉ số dừng ở phiên days[0]
    elif case == "index_hole":
        net.index_drop = {days[1]}                                       # chỉ số thiếu một phiên giữa chừng
        d = days[2]
    elif case == "ledger_corrupt":
        with open(SS.LEDGER_PATH, "ab") as f:
            f.write(b'{"type": "session", "session": 1\n')
        before = open(SS.LEDGER_PATH, "rb").read()
    elif case == "ledger_empty":
        open(SS.LEDGER_PATH, "w").close()
        before = b""
    elif case == "caps_no_kosdaq":
        net.caps_keep = {"KOSDAQ": 0}
    elif case == "caps_truncated":
        net.caps_keep = {"KOSDAQ": 2}                                   # trang 2 trở đi lỗi
    elif case == "universe_shift":
        monkeypatch.setattr(SS, "MIN_OVERLAP", 0.90)
        net.caps_hide = set(_rows()[1]["universe"][:8])                 # 8 mã lớn nhất mất khỏi danh sách
    capsys.readouterr()
    rc = run_at(net, d)
    assert rc == 2, case
    assert open(SS.LEDGER_PATH, "rb").read() == before
    assert not os.path.exists(SS.EXPORT_PATH)
    assert "LƯỢT CHẠY HỎNG" in capsys.readouterr().err


def test_caps_check_needs_each_market_down_to_the_fetch_cutoff(monkeypatch):
    monkeypatch.setattr(SS, "N_FETCH", 3)
    monkeypatch.setattr(SS, "MIN_UNIVERSE", 2)

    def row(t, m, cap):
        return {"ticker": t, "name": t, "market": m, "cap_eok": cap}

    full = [row("100000", "KOSPI", 1000), row("200000", "KOSPI", 900), row("300000", "KOSPI", 100),
            row("400000", "KOSDAQ", 950), row("500000", "KOSDAQ", 850), row("600000", "KOSDAQ", 50)]
    assert SS.caps_check(full, SS.eligible(full)) == {"KOSPI": 2, "KOSDAQ": 1}
    cut = full[:3] + [row("400000", "KOSDAQ", 950)]                      # KOSDAQ dừng sau dòng đầu
    with pytest.raises(SS.RefuseError, match="KOSDAQ"):
        SS.caps_check(cut, SS.eligible(cut))


def test_flaky_download_is_retried_before_counting_missing(net):
    days = _sessions(net)
    net.flaky[LATE_CODE] = 3                                            # 3 lần lỗi: hết lượt song song, lượt lại được
    assert run_at(net, days[0]) == 0
    r = _rows()[1]
    assert LATE_CODE in r["universe"] and r["data"]["missing_bars"] == 0 and r["data"]["missing_codes"] == []
    assert sum(r["data"]["caps_n"].values()) == 20 and set(r["data"]["caps_n"]) == {"KOSPI", "KOSDAQ"}


def test_missing_bars_below_threshold_still_logs_and_names_them_privately(net, monkeypatch):
    days = _sessions(net)
    monkeypatch.setattr(SS, "MAX_MISSING", 0.05)
    net.missing = {LATE_CODE}
    assert run_at(net, days[0]) == 0
    r = _rows()[1]
    assert r["data"]["missing_bars"] == 1 and r["data"]["missing_codes"] == [LATE_CODE] and len(r["universe"]) == 20
    assert LATE_CODE not in open(SS.EXPORT_PATH, encoding="utf-8").read()


def test_non_trading_day_is_skipped_without_network_and_keeps_an_export(net, capsys):
    days = _sessions(net)
    sat = _dt.date(days[2] // 10000, days[2] // 100 % 100, days[2] % 100)
    while sat.weekday() != 5:
        sat += _dt.timedelta(days=1)
    net.now_d = int(sat.strftime("%Y%m%d"))
    calls = net.calls
    assert SS.main(["--as-of", sat.isoformat() + "T20:45"]) == 0
    assert "BỎ QUA" in capsys.readouterr().out and net.calls == calls
    assert not os.path.exists(SS.LEDGER_PATH)
    exp = json.load(open(SS.EXPORT_PATH, encoding="utf-8"))
    assert exp["run_status"] == "BỎ QUA" and exp["ledger_sessions"] == 0


def test_naver_late_on_a_weekday_skips_then_next_run_catches_up(net, capsys):
    days = _sessions(net)
    assert run_at(net, days[0]) == 0
    net.cut = days[0]                                                   # 20:45 mà Naver chưa có phiên days[1]
    capsys.readouterr()
    assert run_at(net, days[1]) == 0
    assert "BỎ QUA" in capsys.readouterr().out
    exp = json.load(open(SS.EXPORT_PATH, encoding="utf-8"))
    assert exp["run_status"] == "BỎ QUA" and exp["ledger_sessions"] == 1
    assert any("Naver chưa cập nhật" in w for w in exp["warnings"])
    assert [r["session"] for r in _rows()[1:]] == days[:1]
    net.cut = None
    assert run_at(net, days[2]) == 0
    rows = _rows()
    assert [r["session"] for r in rows[1:]] == days[:3] and [r["late"] for r in rows[1:]] == [0, 1, 0]


def test_lost_truncated_empty_or_edited_ledger_refuses_instead_of_rebuilding(net):
    days = _sessions(net)
    for d in days[:4]:
        assert run_at(net, d) == 0
    full = open(SS.LEDGER_PATH, "rb").read()
    anchor = json.load(open(SS._anchor_path(), encoding="utf-8"))
    assert anchor["rows"] == 5 and anchor["sha256"] == hashlib.sha256(full).hexdigest()
    os.remove(SS.LEDGER_PATH)                                           # 1. sổ mất
    assert run_at(net, days[4]) == 2 and not os.path.exists(SS.LEDGER_PATH)
    shutil.copy(SS.LEDGER_PATH + ".bak", SS.LEDGER_PATH)                # 2. khôi phục bản cũ (thiếu dòng cuối)
    assert open(SS.LEDGER_PATH, "rb").read().count(b"\n") == 4
    assert run_at(net, days[4]) == 2
    open(SS.LEDGER_PATH, "w").close()                                   # 3. sổ rỗng
    assert run_at(net, days[4]) == 2
    rows = full.decode("utf-8").split("\n")                             # 4. sửa một dòng giữa
    r2 = json.loads(rows[2])
    r2["logged_at"] = "2026-12-31T20:45:00+09:00"
    rows[2] = SS._line(r2)
    open(SS.LEDGER_PATH, "w", encoding="utf-8").write("\n".join(rows))
    assert run_at(net, days[4]) == 2
    open(SS.LEDGER_PATH, "wb").write(full)                              # 5. khôi phục đủ → ghi tiếp
    assert run_at(net, days[4]) == 0
    assert open(SS.LEDGER_PATH, "rb").read().startswith(full)
    # mất cả sổ lẫn mốc: không tự dựng lại 5 phiên — phải có --catch-up do anh gõ
    os.remove(SS.LEDGER_PATH)
    os.remove(SS._anchor_path())
    assert run_at(net, days[4]) == 2 and not os.path.exists(SS.LEDGER_PATH)


def test_before_first_session_writes_nothing_and_dry_run_previews(net, capsys):
    pre = int(net.index["date"][int(np.searchsorted(net.index["date"], FIRST)) - 1])
    assert run_at(net, pre) == 0
    assert not os.path.exists(SS.LEDGER_PATH) and not os.path.exists(SS._anchor_path())
    assert json.load(open(SS.EXPORT_PATH, encoding="utf-8"))["run_status"] == "CHƯA TỚI PHIÊN ĐẦU"
    os.remove(SS.EXPORT_PATH)
    capsys.readouterr()
    assert run_at(net, pre, "--dry-run") == 0
    out = capsys.readouterr().out
    assert "XEM TRƯỚC" in out and "KHÔNG ghi" in out and "sổ 0 phiên" in out and "phiên mới nhất —" in out
    assert "KOSPI" in out and "KOSDAQ" in out
    assert not os.path.exists(SS.LEDGER_PATH) and not os.path.exists(SS.EXPORT_PATH)


def test_dry_run_writes_nothing(net, capsys):
    days = _sessions(net)
    assert run_at(net, days[4], "--dry-run") == 0                        # dry-run không bị giới hạn bù
    assert not os.path.exists(SS.LEDGER_PATH) and not os.path.exists(SS.EXPORT_PATH)
    assert not os.path.exists(SS.LEDGER_PATH + ".lock") and not os.path.exists(SS._anchor_path())
    assert "CHẠY THỬ — không ghi" in capsys.readouterr().out


def test_status_prints_without_network(net, monkeypatch, capsys):
    days = _sessions(net)
    for d in days[:6]:
        assert run_at(net, d) == 0
    capsys.readouterr()

    def boom(*a, **k):
        raise AssertionError("--status không được tải mạng")

    monkeypatch.setattr(SS, "_fetch_raw", boom)
    monkeypatch.setattr(SS, "_fetch_caps", boom)
    assert SS.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "ĐỌC SỔ" in out and "S3b" in out and "đang ghi (" in out
    assert not [c for c in CODES if c in out]


def test_lock_blocks_concurrent_run_but_not_a_dead_one(net):
    days = _sessions(net)
    open(SS.LEDGER_PATH + ".lock", "w").write(json.dumps({"pid": os.getppid(), "started": 0}))   # còn sống
    assert run_at(net, days[0]) == 2
    open(SS.LEDGER_PATH + ".lock", "w").write("1")                      # khóa kiểu cũ, PID 1 còn sống
    assert run_at(net, days[0]) == 2
    assert not os.path.exists(SS.LEDGER_PATH)
    open(SS.LEDGER_PATH + ".lock", "w").write(json.dumps({"pid": 99999999, "started": 0}))      # tiến trình đã chết
    assert run_at(net, days[0]) == 0
    assert os.path.exists(SS.LEDGER_PATH) and not os.path.exists(SS.LEDGER_PATH + ".lock")


def test_export_path_cannot_clobber_ledger_registration_or_foreign_file(net, tmp_path):
    days = _sessions(net)
    assert run_at(net, days[0]) == 0
    before = open(SS.LEDGER_PATH, "rb").read()
    prereg = open(SS.PREREG_PATH, "rb").read()
    for bad in (SS.LEDGER_PATH, SS.PREREG_PATH, SS._anchor_path()):
        assert run_at(net, days[1], "--export", bad) == 2
    other = tmp_path / "other.json"
    other.write_text('{"x": 1}')
    assert run_at(net, days[1], "--export", str(other)) == 2
    assert other.read_text() == '{"x": 1}'
    assert open(SS.LEDGER_PATH, "rb").read() == before and open(SS.PREREG_PATH, "rb").read() == prereg
    assert run_at(net, days[1], "--export", str(tmp_path / "e2.json")) == 0
    assert json.load(open(tmp_path / "e2.json", encoding="utf-8"))["schema"] == SS.EXPORT_SCHEMA


def test_as_of_refuses_real_ledger_without_dry_run(monkeypatch, tmp_path):
    monkeypatch.setattr(SS, "EXPORT_PATH", str(tmp_path / "e.json"))
    monkeypatch.setattr(SS, "_fetch_raw", lambda *a: (_ for _ in ()).throw(AssertionError("không được tải")))
    assert SS.LEDGER_PATH == SS._DEFAULT_LEDGER
    assert SS.main(["--as-of", "2026-12-03T20:45"]) == 2
    assert not os.path.exists(SS._DEFAULT_LEDGER + ".lock")


def test_unexpected_error_output_hides_tickers(monkeypatch, capsys):
    monkeypatch.setattr(SS, "main", lambda argv=None: (_ for _ in ()).throw(KeyError("005930")))
    assert SS._main_safe([]) == 1
    err = capsys.readouterr().err
    assert "KeyError" in err and "005930" not in err
    assert SS._hide("mã 00593K, 20261202, 982f86e4439e") == "mã ******, 20261202, 982f86e4439e"


def test_ledger_rows_replay_to_same_state(net):
    """Trạng thái lúc ghi = trạng thái đọc lại từ sổ (một hàm _apply_event cho cả hai)."""
    days = _sessions(net)
    for d in days[:10]:
        assert run_at(net, d) == 0
    state, strats = _state()
    exp = json.load(open(SS.EXPORT_PATH, encoding="utf-8"))
    for x in exp["summary"]["strategies"]:
        ss = state["st"][x["id"]]
        st = SS.strategy_stats(ss, state["sessions"], next(s for s in strats if s["id"] == x["id"]))
        assert st["n"] == x["n"] and st["open"] == x["open"]
        assert SS._enc(st["mean"]) == x["mean"] and SS._enc(st["mdd"]) == x["mdd"]


def test_gitignore_and_paths_keep_ledger_private():
    lines = {ln.strip() for ln in open(os.path.join(ROOT, ".gitignore"), encoding="utf-8")}
    assert {"swing_shadow_ledger.jsonl", "swing_shadow_export.json", "swing_shadow_ledger.jsonl.lock",
            "swing_shadow_ledger.jsonl.bak"} <= lines
    assert os.path.basename(SS._DEFAULT_LEDGER) == "swing_shadow_ledger.jsonl"
    assert os.path.dirname(SS._DEFAULT_LEDGER) == ROOT
    assert "swing_preregistration.json" not in lines                    # bản đăng ký SẼ được commit (mốc thời gian)
    assert "swing_shadow_ledger.anchor.json" not in lines               # mốc (chỉ mã băm) commit được


def test_no_naive_clock_in_module():
    tree = ast.parse(open(os.path.join(ROOT, "swing_shadow.py"), encoding="utf-8").read())
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ("today", "utcnow") or (node.func.attr == "now" and not node.args and not node.keywords):
                bad.append(node.lineno)
    assert not bad
    src = open(os.path.join(ROOT, "swing_shadow.py"), encoding="utf-8").read()
    assert "GD.now_kst()" in src
