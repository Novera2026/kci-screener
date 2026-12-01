"""Lướt sóng (swing.py + backtest_swing.py) — kín, không mạng, dữ liệu tổng hợp.

Chứng minh: không nhìn trước (đổi nến tương lai không đổi tín hiệu/lệnh quá khứ), thứ tự dừng lỗ/chốt lời bi quan, khớp
khi mở cửa vượt mức, chi phí, đối chứng ngẫu nhiên xác định theo seed, logic cổng, chọn tổ hợp, tín hiệu hằng ngày dùng
đúng luật backtest.
"""
from __future__ import annotations

import datetime as _dt
import json
import math

import numpy as np
import pytest

import backtest_swing as BS
import swing as S


# ---------------------------------------------------------------------------- dữ liệu tổng hợp
def _dates(n, start="2017-01-02"):
    d = np.busday_offset(np.datetime64(start), np.arange(n), roll="forward")
    return np.array([int(str(x).replace("-", "")) for x in d], dtype=np.int64)


def _synth(n=700, seed=0, drift=0.0012, vol=0.02, base=10000.0):
    """Đường giá ngẫu nhiên có xu hướng + khối lượng có phiên đột biến (đủ để mọi họ phát tín hiệu)."""
    rng = np.random.default_rng(seed)
    # đổi chế độ xu hướng theo đoạn để có cả tăng mạnh lẫn điều chỉnh
    seg = np.repeat(rng.choice([-0.002, 0.0005, 0.003], size=n // 50 + 1), 50)[:n]
    r = seg + drift * 0 + vol * rng.standard_normal(n)
    c = base * np.exp(np.cumsum(r))
    gap = 0.004 * rng.standard_normal(n)
    o = np.empty(n)
    o[0] = c[0]
    o[1:] = c[:-1] * (1 + gap[1:])
    h = np.maximum(o, c) * (1 + np.abs(0.008 * rng.standard_normal(n)))
    lo = np.minimum(o, c) * (1 - np.abs(0.008 * rng.standard_normal(n)))
    v = 1e5 * np.exp(0.3 * rng.standard_normal(n))
    v[rng.random(n) < 0.06] *= 3.0
    return {"date": _dates(n), "open": o, "high": h, "low": lo, "close": c, "volume": v}


def _index(n=700, seed=99):
    b = _synth(n, seed=seed, vol=0.01, base=2500.0)
    return b


def _flat(n=300, px=100.0):
    """Nến phẳng 100 (cao 101, thấp 99 → ATR20 = 2), khối lượng đều."""
    return {"date": _dates(n), "open": np.full(n, px), "high": np.full(n, px + 1), "low": np.full(n, px - 1),
            "close": np.full(n, px), "volume": np.full(n, 1000.0)}


def _with(b, i, **kw):
    b = {k: v.copy() for k, v in b.items()}
    for k, x in kw.items():
        b[k][i] = x
    return b


def _stock(b, mkt=None, code="000010"):
    return S.Stock(code, b, mkt if mkt is not None else S.market_info(_index(len(b["date"]))))


P1 = {"n": 20, "k": 1.5, "m": 1.5, "regime": False}


# ---------------------------------------------------------------------------- không nhìn trước
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_future_bars_never_change_past_signals_or_closed_trades(seed):
    full = _synth(700, seed=seed)
    idx = _index(700)
    mkt = S.market_info(idx)
    st_full = S.Stock("000010", full, mkt)
    fired = 0
    for k in (400, 520, 650):
        alt = {kk: v.copy() for kk, v in full.items()}
        rng = np.random.default_rng(seed + k)
        alt["close"][k:] *= np.exp(np.cumsum(0.05 * rng.standard_normal(700 - k)))   # tương lai khác hẳn
        alt["open"][k:] = alt["close"][k:] * 1.01
        alt["high"][k:] = alt["close"][k:] * 1.03
        alt["low"][k:] = alt["close"][k:] * 0.97
        alt["volume"][k:] = alt["volume"][k:] * 7
        st_alt = S.Stock("000010", alt, mkt)
        st_cut = S.Stock("000010", S.slice_bars(full, k), S.market_info(S.slice_bars(idx, k)))
        for fam, grid in S.GRID.items():
            for p in grid:
                m_full = S.signal_mask(fam, st_full, p)
                m_alt = S.signal_mask(fam, st_alt, p)
                m_cut = S.signal_mask(fam, st_cut, p)
                assert np.array_equal(m_full[:k], m_alt[:k]), (fam, p, k)
                assert np.array_equal(m_full[:k], m_cut), (fam, p, k)
                fired += int(m_full[:k].sum())
                # lệnh đóng TRƯỚC k (thoát ở phiên < k) không đổi khi tương lai đổi
                tf = [t for t in S.run_stock(st_full, fam, p, m_full) if t["status"] == "closed" and t["x"] < k]
                ta = [t for t in S.run_stock(st_alt, fam, p, m_alt) if t["status"] == "closed" and t["x"] < k]
                assert [(t["t"], t["x"], t["ret"]) for t in tf] == [(t["t"], t["x"], t["ret"]) for t in ta]
    assert fired > 0


def test_synthetic_data_exercises_every_family():
    st = _stock(_synth(700, seed=1))
    for fam in ("S1", "S2", "S4"):
        assert any(S.signal_mask(fam, st, p).any() for p in S.GRID[fam] if not p["regime"]), fam


def test_indicators_use_only_past_bars():
    b = _synth(500, seed=4)
    full = S.compute_indicators(b)
    cut = S.compute_indicators(S.slice_bars(b, 333))
    for k, arr in cut.items():
        np.testing.assert_array_equal(np.asarray(full[k])[:333], np.asarray(arr), err_msg=k)


def test_swing_high_vector_equals_scalar():
    c = _synth(300, seed=5)["close"]
    c[100:110] = c[99]                                   # có đoạn bằng nhau → lấy phiên gần nhất
    H = S._swing_high_vec(c)
    for t in range(len(c)):
        assert H[t] == S.swing_high_at(c, t), t


# ---------------------------------------------------------------------------- mô phỏng lệnh
def test_same_bar_stop_and_target_counts_as_stop():
    b = _with(_flat(), 280, high=110.0, low=95.0, close=100.0)      # phiên mua t+1 = 280 chạm cả 106 lẫn 97
    st = _stock(b)
    tr = S.simulate(st, 279, "S1", P1)
    assert tr["entry"] == 100.0 and tr["stop"] == pytest.approx(97.0) and tr["target"] == pytest.approx(106.0)
    assert tr["reason"] == "stop" and tr["exit"] == pytest.approx(97.0) and tr["x"] == 280


def test_gap_through_stop_fills_at_open():
    b = _with(_flat(), 281, open=90.0, high=92.0, low=88.0, close=91.0)
    tr = S.simulate(_stock(b), 279, "S1", P1)
    assert tr["reason"] == "stop_gap" and tr["exit"] == 90.0 and tr["x"] == 281
    assert tr["ret"] == pytest.approx(90.0 / 100.0 - 1 - S.COST_RT)


def test_gap_through_target_fills_at_open():
    b = _with(_flat(), 281, open=112.0, high=113.0, low=111.0, close=112.0)
    tr = S.simulate(_stock(b), 279, "S1", P1)
    assert tr["reason"] == "target_gap" and tr["exit"] == 112.0


def test_intraday_target_and_cost():
    b = _with(_flat(), 282, high=107.0)
    tr = S.simulate(_stock(b), 279, "S1", P1)
    assert tr["reason"] == "target" and tr["exit"] == pytest.approx(106.0)
    assert tr["gross"] == pytest.approx(0.06) and tr["ret"] == pytest.approx(0.06 - 0.005)
    assert tr["r"] == pytest.approx((0.06 - 0.005) / 0.03)


def test_stop_cap_8pct():
    b = _flat()
    b["high"][:] = 120.0
    b["low"][:] = 80.0                                    # ATR 40 → m×ATR = 60 > 8% → dừng lỗ = 92
    tr = S.simulate(_stock(b), 279, "S1", P1)
    assert tr["stop"] == pytest.approx(92.0)


def test_time_exit_at_close_and_hold_count():
    b = _flat()
    for i in range(281, 300):                             # giảm dần → không bao giờ đóng cửa > MA5, không chạm −8%
        b["close"][i] = b["open"][i] = 100.0 - 0.1 * (i - 280)
        b["high"][i], b["low"][i] = b["close"][i] + 0.05, b["close"][i] - 0.05
    st = _stock(b)
    tr = S.simulate(st, 279, "S4", {"rsi": 10, "stop": False, "regime": False})
    assert tr["reason"] == "time" and tr["hold"] == 7 and tr["x"] == 286
    assert tr["exit"] == pytest.approx(b["close"][286])


def test_trailing_ma10_only_after_1R():
    b = _flat()
    # phiên 280–283 đi lên tới +1R (103) nhưng chưa 2R; sau đó giảm, đóng cửa < MA10 → thoát trail
    path = [100.5, 101.5, 102.5, 103.5, 99.6]
    for i, px in enumerate(path, start=280):
        b["open"][i], b["close"][i], b["high"][i], b["low"][i] = px, px, px + 0.2, px - 0.2
    b["open"][285] = 99.0
    tr = S.simulate(_stock(b), 279, "S1", P1)
    # điều kiện MA chỉ biết lúc đóng cửa phiên 284 → bán giá MỞ CỬA phiên 285 (không phải đóng cửa 284)
    assert tr["reason"] == "trail_ma10" and tr["x"] == 285 and tr["exit"] == 99.0 and tr["hold"] == 6
    # không đạt +1R → đóng cửa < MA10 không kích hoạt thoát
    b2 = _with(_flat(340), 280, close=99.5, low=99.0, open=100.0)
    tr2 = S.simulate(_stock(b2), 279, "S1", P1)
    assert tr2["reason"] == "time" and tr2["hold"] == 30


def test_entry_void_cases():
    st = _stock(_with(_flat(), 280, volume=0.0))
    assert S.simulate(st, 279, "S1", P1) is None                       # ngừng giao dịch phiên mua
    lock = _with(_flat(), 280, open=130.0, high=130.0, low=130.0, close=130.0)
    assert S.simulate(_stock(lock), 279, "S1", P1) is None             # khóa trần: không mua được
    st = _stock(_flat())
    assert S.simulate(st, st.n - 1, "S1", P1)["status"] == "pending"   # tín hiệu phiên cuối
    # S2: mở cửa ≤ dừng lỗ (đáy điều chỉnh 99 − 0,5 × ATR 2 = 98) → bỏ lệnh; mở cửa 98,5 → có lệnh
    p2 = {"ma": 20, "tgt": 2.0, "regime": False}
    assert S.simulate(_stock(_with(_flat(), 280, open=97.5, low=97.0)), 279, "S2", p2) is None
    tr = S.simulate(_stock(_with(_flat(), 280, open=98.5, low=98.2)), 279, "S2", p2)
    assert tr["stop"] == pytest.approx(98.0) and tr["entry"] == 98.5


def test_locked_limit_down_cannot_sell_then_gap_fill():
    b = _flat()
    b = _with(b, 281, open=70.0, high=70.0, low=70.0, close=70.0)      # khóa sàn −30%: không bán được
    b = _with(b, 282, open=68.0, high=72.0, low=66.0, close=70.0)
    tr = S.simulate(_stock(b), 279, "S1", P1)
    assert tr["x"] == 282 and tr["reason"] == "stop_gap" and tr["exit"] == 68.0


def test_no_overlapping_trades_in_same_stock():
    st = _stock(_synth(700, seed=2))
    mask = np.ones(st.n, bool)
    trs = S.run_stock(st, "S4", {"rsi": 10, "stop": True, "regime": False}, mask)
    closed = [t for t in trs if t["status"] == "closed"]
    assert len(closed) > 10
    for a, b in zip(closed, closed[1:]):
        assert b["t"] >= a["x"]


def test_jump_beyond_price_limit_invalidates_data():
    b = _synth(600, seed=3)
    b["close"][400:] *= 5.0                                # giá chưa điều chỉnh (gộp cổ phiếu) → nhảy > 30%
    b["open"][400:] *= 5.0
    b["high"][400:] *= 5.0
    b["low"][400:] *= 5.0
    st = _stock(b)
    assert not st.ind["valid"][400:400 + S.WARMUP].any()
    assert st.ind["valid"][400 + S.WARMUP:].all() or st.n < 400 + S.WARMUP


# ---------------------------------------------------------------------------- đối chứng, thống kê, cổng
def _universe(k=6, n=700):
    idx = _index(n)
    mkt = S.market_info(idx)
    return {f"{i:05d}0": S.Stock(f"{i:05d}0", _synth(n, seed=10 + i), mkt) for i in range(k)}, idx


def test_random_baseline_is_deterministic_by_seed():
    stocks, _ = _universe()
    p = {"rsi": 10, "stop": True, "regime": False}
    trs = BS.closed(BS.run_combo(stocks, "S4", p, start=0), 0)
    assert len(trs) > 20
    pool = BS.Pool(stocks)

    def run(seed):
        x = [dict(t) for t in trs]
        BS.add_baseline(x, pool, "S4", p, reps=20, seed=seed)
        return [(t["base"], t["base_b"]) for t in x]

    a, b, c = run(1), run(1), run(2)
    assert a == b
    assert a != c
    assert all(math.isfinite(x[0]) for x in a)


def test_random_baseline_draws_valid_bars_in_exit_rule_start_state():
    stocks, _ = _universe()
    pool = BS.Pool(stocks)
    rng = np.random.default_rng(0)
    d = int(next(iter(stocks.values())).date[400])
    for _ in range(50):
        st, t = pool.draw(d, rng)
        assert int(st.date[t]) == d and st.ind["valid"][t] and t + 1 < st.n
    assert pool.draw(20000101, rng) is None                          # ngày không có trong dữ liệu
    up = _stock(_with(_flat(), 279, close=103.0, high=103.5))      # đóng cửa > MA5 và > MA50
    assert BS._state_ok("S3", up, 279) and not BS._state_ok("S4", up, 279)
    dn = _stock(_with(_flat(), 279, close=97.0, low=96.5))
    assert not BS._state_ok("S3", dn, 279) and BS._state_ok("S4", dn, 279) and BS._state_ok("S1", dn, 279)


def test_boot_ci_deterministic_and_brackets_mean():
    rng = np.random.default_rng(0)
    x = rng.normal(0.01, 0.05, 400)
    months = np.repeat(np.arange(40), 10)
    lo, hi = BS.boot_ci(x, months, B=2000, seed=3)
    assert (lo, hi) == BS.boot_ci(x, months, B=2000, seed=3)
    assert lo < x.mean() < hi
    plo, phi = BS.boot_ci(x, None, B=2000, seed=3)
    assert plo < x.mean() < phi


def test_profit_factor():
    assert BS.profit_factor([0.1, -0.05, 0.02]) == pytest.approx(0.12 / 0.05)
    assert BS.profit_factor([0.1]) == float("inf")


def _good_metrics():
    return {"n": 120, "mean": 0.01, "ci": (0.002, 0.02), "pf": 1.5, "diff_mean": 0.005, "diff_ci": (0.001, 0.01),
            "years": {2023: {"n": 30, "mean": 0.01}, 2024: {"n": 40, "mean": -0.01}, 2025: {"n": 50, "mean": 0.02}},
            "mdd": 0.2}


@pytest.mark.parametrize("cid,change", [
    (1, {"n": 79}),
    (2, {"ci": (-0.001, 0.02)}),
    (2, {"mean": -0.001}),
    (3, {"pf": 1.19}),
    (3, {"pf": float("nan")}),
    (4, {"diff_ci": (-0.0001, 0.01)}),
    (4, {"diff_mean": float("nan"), "diff_ci": (float("nan"), float("nan"))}),
    (5, {"years": {2023: {"n": 30, "mean": 0.01}, 2024: {"n": 40, "mean": -0.01}, 2025: {"n": 0, "mean": 0.0},
                   2026: {"n": 9, "mean": 0.5}}}),
    (6, {"mdd": 0.301}),
])
def test_gate_each_criterion_fails_alone(cid, change):
    ok = BS.gate_check(_good_metrics())
    assert ok["pass"] and all(c["pass"] for c in ok["criteria"])
    g = BS.gate_check({**_good_metrics(), **change})
    assert not g["pass"]
    assert [c["id"] for c in g["criteria"] if not c["pass"]] == [cid]


def test_gate_thresholds_are_preregistered():
    assert BS.GATE == {"min_trades": 80, "min_pf": 1.20, "years": (2023, 2024, 2025), "min_pos_years": 2,
                       "max_mdd": 0.30, "boot_n": 5000, "ci": 0.95, "cost_rt": 0.005}
    assert S.COST_RT == 0.005
    assert (BS.IS_START, BS.IS_END, BS.OOS_START) == (20190101, 20221231, 20230101)
    assert BS.REPS >= 20 and BS.GATE["boot_n"] >= 2000
    assert BS.PORT["max_pos"] == 10


def test_pf_inf_passes_gate_when_no_losers():
    g = BS.gate_check({**_good_metrics(), "pf": float("inf")})
    assert next(c for c in g["criteria"] if c["id"] == 3)["pass"]


def test_bench_buy_and_hold():
    idx = {"date": np.array([20230102, 20230103, 20230104, 20230105]), "close": np.array([100.0, 120.0, 90.0, 110.0])}
    bm = BS.bench(idx, 20230101)
    assert bm["ret"] == pytest.approx(0.10) and bm["mdd"] == pytest.approx(0.25)
    assert BS.bench(idx, 20240101) == {}


def test_select_combo_rules():
    rows = [{"id": "a", "select": True, "n": 29, "mean": 0.09},       # < 30 lệnh → loại
            {"id": "b", "select": True, "n": 100, "mean": 0.02},
            {"id": "c", "select": True, "n": 300, "mean": 0.01995},   # hòa với b (< 0,01%) → nhiều lệnh hơn thắng
            {"id": "d", "select": False, "n": 500, "mean": 0.5}]      # không thuộc lưới chọn
    assert BS.select_combo(rows)["id"] == "c"
    rows[2]["mean"] = 0.0198
    assert BS.select_combo(rows)["id"] == "b"


def test_grid_is_small_and_ids_unique():
    for fam, g in S.GRID.items():
        assert sum(1 for p in g if p["select"]) <= 12, fam
        assert len({S.combo_id(fam, p) for p in g}) == len(g)
        assert {p["regime"] for p in g if p["select"]} == {True, False}
    assert len(S.GRID["S1"]) == 16


def test_portfolio_equal_risk_and_drawdown():
    stocks, idx = _universe(k=3)
    st = stocks["000000"]
    t0 = 300
    tr = {"code": st.code, "e": t0, "x": t0 + 5, "entry_date": int(st.date[t0]), "exit_date": int(st.date[t0 + 5]),
          "entry": float(st.o[t0]), "ret": -0.5, "risk_pct": 0.05, "prio": 0.0}
    r = BS.portfolio([tr], stocks, idx["date"])
    assert r["taken"] == 1
    assert r["final"] == pytest.approx(1 - 0.10 * 0.5)                # cỡ = min(0,5%/5%, 10%) = 10% vốn
    assert r["mdd"] >= 0.05 - 1e-9
    # 12 lệnh cùng ngày → chỉ nhận 10 (tối đa 10 vị thế), ưu tiên prio cao
    many = [dict(tr, ret=0.0, prio=float(i), code=list(stocks)[i % 3]) for i in range(12)]
    for m in many:
        s2 = stocks[m["code"]]
        m.update(entry=float(s2.o[t0]))
    r2 = BS.portfolio(many, stocks, idx["date"])
    assert r2["taken"] == 10


def test_run_combo_s3_holds_at_most_top_n_new_per_week():
    stocks, _ = _universe(k=8)
    p = {"look": "3", "top": 3, "regime": False}
    trs = BS.run_combo(stocks, "S3", p, start=0)
    assert trs
    per_day: dict = {}
    for t in trs:
        per_day[t["sig_date"]] = per_day.get(t["sig_date"], 0) + 1
    assert max(per_day.values()) <= 3
    wk = set(S.market_info(_index(700))["date"][S.market_info(_index(700))["week_start"]].tolist())
    assert all(d in wk for d in per_day)


# ---------------------------------------------------------------------------- tín hiệu hằng ngày = luật backtest
@pytest.mark.parametrize("fam", ["S1", "S2", "S4"])
def test_live_signal_equals_backtest_mask(fam):
    b, idx = _synth(700, seed=1), _index(700)
    mkt = S.market_info(idx)
    st = S.Stock("000010", b, mkt)
    for p in S.GRID[fam]:
        m = S.signal_mask(fam, st, p)
        hits = [int(t) for t in np.flatnonzero(m)][:5]
        misses = [t for t in range(300, 700, 37) if not m[t]][:5]
        for t in hits + misses:
            live = S.live_signal(S.slice_bars(b, t + 1), S.slice_bars(idx, t + 1), fam, p, code="000010")
            assert live["signal"] == bool(m[t]), (fam, p, t)
            if live["signal"]:
                q = S.plan(fam, p, st, t, float(b["close"][t]))
                assert live["stop"] == pytest.approx(q["stop"]) if q["stop"] is not None else live["stop"] is None
                assert live["time_limit_sessions"] == S.TIME_LIMIT[fam]
                assert live["status"] == "thử nghiệm" and live["reasons"]


def test_live_s3_equals_backtest_rank():
    stocks, idx = _universe(k=8)
    p = {"look": "3", "top": 3, "regime": False}
    mkt = S.market_info(idx)
    d = int(idx["date"][mkt["week_start"]][-10])
    rows = []
    for code, st in stocks.items():
        t = int(np.searchsorted(st.date, d))
        if S.signal_mask("S3", st, p)[t]:
            rows.append((code, float(st.ind["mom_3"][t])))
    want = S.s3_rank(rows, 3)
    k = int(np.searchsorted(idx["date"], d)) + 1
    live = S.live_s3({c: S.slice_bars(st.bars, k) for c, st in stocks.items()}, S.slice_bars(idx, k), p)
    assert [x["code"] for x in live] == want
    assert all(x["signal"] and x["time_limit_sessions"] == 20 for x in live)


def test_live_signal_refuses_s3():
    with pytest.raises(ValueError):
        S.live_signal(_synth(300), _index(300), "S3", S.GRID["S3"][0])


def test_complete_bars_drops_unfinished_today():
    b = _flat(5)
    today = int(b["date"][-1])
    y, mth, d = today // 10000, today // 100 % 100, today % 100
    morning = _dt.datetime(y, mth, d, 11, 0, tzinfo=S.GD.KST)
    after_krx = _dt.datetime(y, mth, d, 16, 0, tzinfo=S.GD.KST)        # nến Naver có thể còn đổi tới hết phiên NXT
    evening = _dt.datetime(y, mth, d, 20, 30, tzinfo=S.GD.KST)
    assert len(S.complete_bars(b, morning)["date"]) == 4
    assert len(S.complete_bars(b, after_krx)["date"]) == 4
    assert len(S.complete_bars(b, evening)["date"]) == 5
    assert S.CLOSE_HHMM >= (20, 0)


def test_to_bars_sanitizes_naver_rows():
    raw = {"date": ["20240103", "20240102", "20240103"], "open": [0.0, 100.0, 0.0], "high": [0.0, 105.0, 0.0],
           "low": [0.0, 95.0, 0.0], "close": [101.0, 102.0, 101.0], "volume": [0.0, 10.0, 0.0]}
    b = S.to_bars(raw)
    assert b["date"].tolist() == [20240102, 20240103]
    assert b["open"][1] == b["high"][1] == b["low"][1] == 101.0
    assert S.to_bars({}) == {}


# ---------------------------------------------------------------------------- danh sách gốc + cache (không mạng)
@pytest.mark.parametrize("code,name,why", [
    ("005935", "삼성전자우", "ưu đãi"), ("005385", "현대차우", "ưu đãi"), ("00104K", "CJ4우(전환)", "ưu đãi"),
    ("123450", "엔에이치스팩5호", "SPAC"), ("123460", "하나금융25호스팩", "SPAC"),
    ("330590", "롯데리츠", "REIT/quỹ"), ("088260", "이리츠코크렙", "REIT/quỹ"), ("088980", "맥쿼리인프라", "REIT/quỹ"),
    ("138040", "메리츠금융지주", None), ("005930", "삼성전자", None), ("072990", "아인스팩씨엔에스", None),
    ("199730", "바이오인프라", None),
])
def test_universe_exclusions(code, name, why):
    assert BS.excluded(code, name) == why


def test_raw_cache_never_keeps_unfinished_today():
    d = {"date": ["20261130", "20261201"], "close": [1.0, 2.0], "open": [1.0, 2.0]}
    morning = _dt.datetime(2026, 12, 1, 11, 0, tzinfo=S.GD.KST)
    after_krx = _dt.datetime(2026, 12, 1, 15, 45, tzinfo=S.GD.KST)
    evening = _dt.datetime(2026, 12, 1, 20, 15, tzinfo=S.GD.KST)
    assert BS._drop_unfinished(d, morning) == {"date": ["20261130"], "close": [1.0], "open": [1.0]}
    assert BS._drop_unfinished(d, after_krx) == {"date": ["20261130"], "close": [1.0], "open": [1.0]}
    assert BS._drop_unfinished(d, evening) == d
    assert BS._drop_unfinished({}, morning) == {}


def test_load_raw_reads_cache_without_network(tmp_path, monkeypatch):
    import growth as G
    monkeypatch.setattr(BS, "CACHE_DIR", str(tmp_path))
    (tmp_path / "bars").mkdir()
    raw = {"date": ["20240102"], "open": [1.0], "high": [1.0], "low": [1.0], "close": [1.0], "volume": [1.0]}
    (tmp_path / "bars" / "005930.json").write_text(json.dumps({"fetched": "x", "raw": raw}))

    def boom(*a, **k):
        raise AssertionError("không được gọi mạng khi đã có cache")
    monkeypatch.setattr(G, "fetch_daily", boom)
    assert BS.load_raw(["005930"]) == {"005930": raw}


def test_main_end_to_end_offline(tmp_path, monkeypatch):
    """Toàn bộ quy trình trên dữ liệu tổng hợp (không mạng): ghi report.md + result.json + trades_chosen.json."""
    n = 1900
    uni = {"asof": "2026-12-01", "rows": [{"ticker": f"{i:05d}0", "name": f"m{i}", "cap_eok": 1e4 - i}
                                          for i in range(6)], "dropped": [], "n_raw": 6}
    raw = {}
    for i in range(6):
        b = _synth(n, seed=40 + i)
        raw[f"{i:05d}0"] = {"date": [str(x) for x in b["date"]], **{k: b[k].tolist() for k in
                                                                     ("open", "high", "low", "close", "volume")}}
    ib = _index(n)
    for k in ("KOSPI", "KOSDAQ"):
        raw[k] = {"date": [str(x) for x in ib["date"]], **{kk: ib[kk].tolist() for kk in
                                                            ("open", "high", "low", "close", "volume")}}
    monkeypatch.setattr(BS, "load_universe", lambda refresh=False: uni)
    monkeypatch.setattr(BS, "load_raw", lambda codes, refresh=False, progress=None: {c: raw[c] for c in codes})
    out = tmp_path / "run"
    assert BS.main(["--out", str(out), "--reps", "2", "--boot", "200", "--mdd-runs", "3"]) == 0
    res = json.loads((out / "result.json").read_text())
    assert set(res["families"]) == {"S1", "S2", "S3", "S4"}
    for fam, fr in res["families"].items():
        if fr.get("gate"):
            assert [c["id"] for c in fr["gate"]["criteria"]] == [1, 2, 3, 4, 5, 6]
            # góc nhìn chặt KHÔNG đổi kết luận cổng gốc, và chỉ có thể chặt hơn
            sv = res["strict"]["families"][fam]
            assert sv["gate_pass"] == fr["gate"]["pass"]
            assert (not sv["pass"]) or fr["gate"]["pass"]
            assert set(sv["crit"]) == set("ABCDEFGH")
            # quy tắc chọn đăng ký trước = gán kỳ theo ngày tín hiệu; cách ly biên chỉ là độ nhạy (H)
            assert fr["sel_alt"]["rule"] == "cách ly biên"
            assert sv["crit"]["H"] == (fr["gate"]["pass"] and fr["sel_alt"]["gate"]["pass"])
    assert set(res["pit"]) == {"400", "300"}
    assert res["meta"]["rules_hash"] == BS.rules_hash() and res["meta"]["code_hash"] == BS.code_hash()
    md = (out / "report.md").read_text()
    assert "Thiên lệch sống sót" in md and "không phải khuyến nghị" in md.lower()
    assert BS.rules_hash() in md and "Góc nhìn chặt" in md and "THĂM DÒ" in md
    assert "bootstrap từng lệnh" not in md                           # KTC từng lệnh gây hiểu lầm — đã bỏ


# ---------------------------------------------------------------------------- kiểm toán 01/12: khớp lệnh thoát MA
P4 = {"rsi": 10, "stop": False, "regime": False}
P3 = {"look": "3", "top": 10, "regime": False}


def test_ma_exit_condition_at_close_t_fills_at_next_open():
    # S4: đóng cửa phiên 281 > MA5 → biết lúc đóng cửa → bán giá MỞ CỬA phiên 282
    b = _with(_flat(), 281, close=102.0, high=102.2)
    b = _with(b, 282, open=101.0, high=101.5, low=100.5, close=101.2)
    tr = S.simulate(_stock(b), 279, "S4", P4)
    assert tr["reason"] == "close_gt_ma5" and tr["x"] == 282 and tr["exit"] == 101.0
    assert tr["ret"] == pytest.approx(101.0 / 100.0 - 1 - S.COST_RT)
    # S3: đóng cửa phiên 283 < MA50 → bán mở cửa phiên 284
    b = _with(_flat(), 283, close=97.0, low=96.8)
    b = _with(b, 284, open=96.0, high=96.5, low=95.5, close=96.2)
    tr = S.simulate(_stock(b), 279, "S3", P3)
    assert tr["reason"] == "close_lt_ma50" and tr["x"] == 284 and tr["exit"] == 96.0


def test_ma_exit_pending_waits_through_halt_and_limit_down():
    b = _with(_flat(), 281, close=102.0, high=102.2)
    b = _with(b, 282, volume=0.0)                                      # ngừng GD: không bán được
    b = _with(b, 283, open=70.0, high=70.0, low=70.0, close=70.0)      # khóa sàn: không bán được
    b = _with(b, 284, open=72.0, high=73.0, low=71.0, close=72.0)
    tr = S.simulate(_stock(b), 279, "S4", P4)
    assert tr["reason"] == "close_gt_ma5" and tr["x"] == 284 and tr["exit"] == 72.0


def test_time_exit_at_close_takes_precedence_over_ma_on_same_bar():
    b = _flat()
    for i in range(281, 286):                                         # giảm dần: đóng cửa ≤ MA5
        b["close"][i] = b["open"][i] = 100.0 - 0.1 * (i - 280)
        b["high"][i], b["low"][i] = b["close"][i] + 0.05, b["close"][i] - 0.05
    b = _with(b, 286, open=99.5, close=101.0, high=101.2, low=99.4)    # phiên thứ 7: hết thời gian VÀ đóng cửa > MA5
    tr = S.simulate(_stock(b), 279, "S4", P4)
    assert tr["reason"] == "time" and tr["x"] == 286 and tr["exit"] == 101.0


def test_open_trade_at_data_end_keeps_pending_exit_and_risk():
    b = _with(_flat(282), 281, close=102.0, high=102.2)               # điều kiện MA ở phiên cuối, chưa có phiên sau
    tr = S.simulate(_stock(b), 279, "S4", P4)
    assert tr["status"] == "open" and tr["pending_exit"] == "close_gt_ma5"
    assert tr["risk_pct"] == pytest.approx(S.NOMINAL_RISK)


def test_mid_trade_jump_is_dropped_and_blocks_overlapping_signals():
    b = _flat(320)
    for k in ("open", "high", "low", "close"):
        b[k][282:] *= 1.5                                              # nhảy +50% ở phiên 282 (dữ liệu bẩn)
    st = _stock(b)
    tr = S.simulate(st, 279, "S4", P4)
    assert tr["status"] == "dropped" and tr["x"] == 282
    mask = np.zeros(st.n, bool)
    mask[279:290] = True
    trs = S.run_stock(st, "S4", P4, mask)
    assert trs[0]["status"] == "dropped"
    assert all(t["t"] >= 282 for t in trs[1:])                         # không mở lệnh chồng lên lệnh bị bỏ
    assert BS.closed(trs, 0) == [t for t in trs if t["status"] == "closed"]


def test_live_exit_text_says_next_open():
    for fam in ("S1", "S3", "S4"):
        assert "mở cửa phiên sau" in S._EXIT_VI[fam]


# ---------------------------------------------------------------------------- khối lượng chưa điều chỉnh chia tách
def _halt_then_volume(b, at, halt, new_vol):
    b = {k: v.copy() for k, v in b.items()}
    b["volume"][at:at + halt] = 0.0
    b["volume"][at + halt:] = new_vol
    return b


def test_vol_dirty_flags_split_like_volume_step_for_50_sessions():
    b = _halt_then_volume(_flat(420), 300, 3, 50000.0)                # chia tách 1:50 → KL × 50 sau ngừng GD
    vd = S.compute_indicators(b)["vol_dirty"]
    assert not vd[:303].any()
    assert vd[303:303 + S.VOL_DIRTY_N + 1].all()
    assert not vd[303 + S.VOL_DIRTY_N + 1:].any()
    rev = S.compute_indicators(_halt_then_volume(_flat(420), 300, 3, 20.0))["vol_dirty"]   # gộp cổ phiếu → KL giảm
    assert rev[303:353].all()
    normal = S.compute_indicators(_halt_then_volume(_flat(420), 300, 2, 1000.0))["vol_dirty"]  # ngừng GD thường
    assert not normal.any()


def test_vol_dirty_is_causal_and_blocks_volume_conditions():
    b = _halt_then_volume(_flat(420), 300, 3, 50000.0)
    full = S.compute_indicators(b)
    for cut in (303, 310, 330, 360):
        part = S.compute_indicators(S.slice_bars(b, cut))
        np.testing.assert_array_equal(full["vol_dirty"][:cut], part["vol_dirty"])
    st = _stock(b)
    for fam, grid in (("S1", S.GRID["S1"]), ("S2", S.GRID["S2"])):
        labs = [lab for lab, _ in S.components(fam, st, grid[0])]
        assert any("chia tách" in lab for lab in labs)
        for p in grid:
            assert not S.signal_mask(fam, st, p)[303:354].any()


# ---------------------------------------------------------------------------- danh sách theo thời điểm
def test_pit_ranks_and_restrict_apply_to_signals_and_pool():
    n = 420
    a = _flat(n)
    bb = _flat(n)
    px = np.linspace(25.0, 100.0, n)                                   # B tăng dần (không nhảy giá)
    bb["open"], bb["close"], bb["high"], bb["low"] = px.copy(), px.copy(), px * 1.01, px * 0.99
    mkt = S.market_info(_index(n))
    stocks = {"000010": S.Stock("000010", a, mkt), "000020": S.Stock("000020", bb, mkt)}
    rows = [{"ticker": "000010", "cap_eok": 100.0}, {"ticker": "000020", "cap_eok": 200.0}]
    ranks = BS.pit_ranks(stocks, rows, a["date"])
    # vốn hóa B tại t = 200 × px_t / 100 → hạng 1 khi px_t > 50
    assert (ranks["000020"] == np.where(px > 50.0, 1.0, 2.0)).all()
    assert (ranks["000010"] == np.where(px > 50.0, 2.0, 1.0)).all()
    r1 = BS.restrict(stocks, ranks, 1)
    assert not (r1["000020"].ind["valid"] & (px <= 50.0)).any()
    assert not (r1["000010"].ind["valid"] & (px > 50.0)).any()
    assert stocks["000010"].ind["valid"][300:].all()                  # bản gốc không bị đổi
    pool = BS.Pool(r1)
    rng = np.random.default_rng(0)
    for t in (300, 400):
        for _ in range(20):
            st, tt = pool.draw(int(a["date"][t]), rng)
            assert ranks[st.code][tt] <= 1
    m = S.signal_mask("S4", r1["000020"], P4)
    assert not (m & (px <= 50.0)).any()


# ---------------------------------------------------------------------------- thống kê bổ sung
def test_t_distribution_and_holm():
    assert BS.t_ppf(0.975, 10) == pytest.approx(2.228139, abs=1e-4)
    assert BS.t_ppf(0.975, 37) == pytest.approx(2.026192, abs=1e-4)
    assert BS.t_cdf(0.0, 7) == pytest.approx(0.5)
    assert BS.t_cdf(1.959964, 1e6) == pytest.approx(0.975, abs=1e-4)
    h = BS.holm({"a": 0.01, "b": 0.04, "c": 0.03, "d": 0.5})
    assert h == pytest.approx({"a": 0.04, "c": 0.09, "b": 0.09, "d": 0.5})
    assert BS.holm({"a": float("nan"), "b": 0.001})["a"] == 1.0


def test_cluster_t_matches_manual_formula():
    x = np.array([0.03, 0.01, -0.02, 0.05, 0.00, 0.02, 0.04, -0.01])
    cl = [1, 1, 2, 2, 3, 3, 4, 4]
    r = BS.cluster_t(x, cl)
    mu = x.mean()
    e = np.array([x[:2].sum(), x[2:4].sum(), x[4:6].sum(), x[6:].sum()]) - 2 * mu
    se = np.sqrt(4 / 3 * (e ** 2).sum()) / 8
    assert r["K"] == 4 and r["t"] == pytest.approx(mu / se)
    assert r["ci"][0] == pytest.approx(mu - BS.t_ppf(0.975, 3) * se)
    assert 0 < r["p"] < 0.5


def test_mbb_and_boot_p_are_deterministic_and_consistent():
    rng = np.random.default_rng(1)
    months = [y * 100 + m for y in (2023, 2024, 2025) for m in range(1, 13) for _ in range(5)]
    months = [m for m in months if m // 100 != 2024 or m % 100 > 3]   # có tháng trống trong lưới
    x = rng.normal(0.01, 0.03, len(months))
    s1 = BS.mbb_stats(x, months, B=1000, seed=3)
    assert s1 == BS.mbb_stats(x, months, B=1000, seed=3)
    assert s1["ci"][0] < x.mean() < s1["ci"][1] and 0 <= s1["p"] <= 1
    lo, _ = BS.boot_ci(x, months, B=1000, seed=4)
    p = BS.boot_p(x, months, B=1000, seed=4)
    assert (lo > 0) == (p < 0.025 + 1e-3)
    assert math.isnan(BS.mbb_stats([0.1], [202301])["p"])             # không đủ dữ liệu → nan


def test_gate_check_accepts_string_year_keys_from_json():
    m = _good_metrics()
    m["years"] = {str(k): v for k, v in m["years"].items()}
    assert BS.gate_check(m)["pass"]


def test_is_embargo_drops_in_sample_trades_exiting_after_is_end():
    trs = [{"status": "closed", "sig_date": 20221220, "exit_date": 20221229},
           {"status": "closed", "sig_date": 20221226, "exit_date": 20230105},
           {"status": "open", "sig_date": 20221227}]
    assert BS.is_trades(trs) == [trs[0]]


def test_portfolio_marks_open_trades_and_random_order_is_deterministic():
    stocks, idx = _universe(k=3)
    st = stocks["000000"]
    t0 = 300
    open_tr = {"status": "open", "code": st.code, "e": t0, "entry_date": int(st.date[t0]), "entry": float(st.o[t0]),
               "risk_pct": 0.05, "prio": 0.0, "sig_date": int(st.date[t0 - 1])}
    r = BS.portfolio([open_tr], stocks, idx["date"])
    assert r["taken"] == 1 and r["open_marked"] == 1 and r["end"] == int(idx["date"][-1])
    assert r["final"] == pytest.approx(1 - 0.10 + 0.10 * st.c[-1] / st.o[t0])
    tr = {"code": st.code, "e": t0, "x": t0 + 5, "entry_date": int(st.date[t0]), "exit_date": int(st.date[t0 + 5]),
          "entry": float(st.o[t0]), "ret": 0.0, "risk_pct": 0.05, "prio": 0.0}
    many = [dict(tr, prio=float(i), code=list(stocks)[i % 3], ret=0.01 * i) for i in range(12)]
    for m in many:
        m.update(entry=float(stocks[m["code"]].o[t0]))
    a1 = BS.portfolio(many, stocks, idx["date"], order_seed=5)
    assert a1["taken"] == 10 and a1["final"] == BS.portfolio(many, stocks, idx["date"], order_seed=5)["final"]
    finals = {BS.portfolio(many, stocks, idx["date"], order_seed=s)["final"] for s in range(8)}
    assert len(finals) > 1                                            # thứ tự ngẫu nhiên đổi lệnh được nhận
    sh = BS.portfolio(many, stocks, idx["date"], ret_shift=-0.005)
    assert sh["final"] < BS.portfolio(many, stocks, idx["date"])["final"]


def test_beta_adjusted_and_port_alpha():
    stocks, idx = _universe(k=4)
    ew = BS.EWBasket(stocks, idx["date"])
    d0, d1 = int(idx["date"][300]), int(idx["date"][310])
    want = np.mean([st.c[310] / st.o[300] - 1 for st in stocks.values()])
    assert ew.ret(d0, d1) == pytest.approx(want)
    trs = []
    for k in range(40):
        a, b = 300 + k * 5, 304 + k * 5
        m = ew.ret(int(idx["date"][a]), int(idx["date"][b]))
        trs.append({"entry_date": int(idx["date"][a]), "exit_date": int(idx["date"][b]), "reason": "time",
                    "gross": 2.0 * m + 0.01, "sig_date": int(idx["date"][a - 1])})
    ba = BS.beta_adjusted(trs, ew, B=500, seed=1)
    assert ba["beta"] == pytest.approx(2.0) and ba["mean"] == pytest.approx(0.01 - S.COST_RT)
    days = idx["date"][200:600]
    ic = idx["close"][200:600]
    eq = np.cumprod(np.r_[1.0, 1.0 + 0.5 * (ic[1:] / ic[:-1] - 1.0) + 0.0004])
    al = BS.port_alpha(eq, days, idx, B=300, seed=2)
    assert al["beta"] == pytest.approx(0.5, abs=1e-6) and al["alpha"] == pytest.approx(0.0004 * 252, rel=1e-6)
    assert al["ci"][0] <= al["alpha"] <= al["ci"][1]


def test_preregistered_selection_rule_assigns_period_by_signal_date():
    assert BS.PROTOCOL["is_embargo"].startswith("không")
    import inspect
    assert inspect.signature(BS.run_all).parameters["embargo"].default is False


def test_rules_hash_is_stable_and_tracks_protocol_changes():
    h = BS.rules_hash()
    assert len(h) == 12 and h == BS.rules_hash()
    changed = {**BS.PROTOCOL, "port": {**BS.PORT, "risk": 0.004}}
    assert BS.rules_hash(changed) != h
    assert BS.PROTOCOL["gate"] is BS.GATE and BS.PROTOCOL["port"] is BS.PORT
    assert len(BS.code_hash()) == 12
