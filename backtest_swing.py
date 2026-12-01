"""
Backtest lướt sóng KCI (luật ở swing.py) — dữ liệu, chia mẫu trong/ngoài, thống kê, CỔNG ĐĂNG KÝ TRƯỚC, báo cáo.

  Dữ liệu  : nến ngày Naver (growth.fetch_daily, giá đã điều chỉnh) từ 2017-01 (đủ 252 phiên khởi động trước 2019);
             danh sách = top 500 vốn hóa HIỆN TẠI KOSPI+KOSDAQ (bỏ cổ phiếu ưu đãi, SPAC, ETF/ETN, REIT/quỹ hạ tầng)
             + chỉ số KOSPI/KOSDAQ. Cache .cache/swing/ (nến lịch sử cho nghiên cứu — KHÔNG phải đường định giá live).
  Chia mẫu : trong mẫu 2019-01-01 → 2022-12-31 chọn MỘT tổ hợp mỗi họ (kỳ vọng/lệnh sau phí cao nhất trong các tổ hợp
             ≥ 30 lệnh; chênh < 0,01% coi là hòa → tổ hợp NHIỀU lệnh hơn thắng); ngoài mẫu 2023-01-01 → mới nhất chấm cổng.
             Mọi tổ hợp ngoài mẫu chỉ để xem độ bền, không dùng để chọn. Lệnh thuộc kỳ theo NGÀY TÍN HIỆU.
  Đối chứng: mỗi lệnh thật ghép 20 lệnh vào NGẪU NHIÊN (seed cố định) cùng danh sách, cùng ngày tín hiệu, cùng luật thoát;
             lệnh ngẫu nhiên phải ở đúng trạng thái xuất phát của luật thoát (S3: giá > MA50; S4: giá ≤ MA5) — không thì
             luật thoát khớp ngay phiên đầu và đối chứng thành lệnh 1 ngày. Đối chứng B (chỉ tham khảo): cùng ngày, cùng số
             phiên giữ với lệnh thật, thoát giá đóng cửa.
  Cổng     : GATE — cố định trước khi xem kết quả, không sửa sau. Toàn bộ quy ước (cổng, cỡ vị thế, đối chứng, khớp
             lệnh, danh sách, KTC) đóng băng trong PROTOCOL; mã băm in vào báo cáo — sửa bất kỳ mục nào = đăng ký lại và
             chỉ chấm trên dữ liệu MỚI (paper trading).
  Góc chặt : chỉ để THÔNG TIN, không thay cổng — KTC khối tháng di động + t cụm, Holm 4 họ, phí ×2, MDD khi xếp ưu tiên
             ngẫu nhiên, trừ beta rổ đều, alpha danh mục so KOSPI, danh sách theo thời điểm (top K vốn hóa xấp xỉ).
Chạy: .venv/bin/python backtest_swing.py --out <thư mục> [--refresh] [--limit N] [--pit 400,300] [--mdd-runs 200]
"""
from __future__ import annotations

import argparse
import concurrent.futures as _cf
import hashlib
import json
import math
import os
import re
import sys
import time
import zlib
from typing import Optional

import numpy as np

import guard as GD
import swing as S

ROOT = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(ROOT, ".cache", "swing")
DATA_START = 20170101
IS_START, IS_END = 20190101, 20221231
OOS_START = 20230101
UNIVERSE_N = 500
MIN_IS_TRADES = 30
TIE_EPS = 1e-4
REPS = 20
WORKERS = 4                     # ≤ 5 luồng — lịch sự với Naver

# CỔNG ĐĂNG KÝ TRƯỚC (không sửa sau khi xem kết quả). Khoảng tin cậy: bootstrap theo CỤM THÁNG tín hiệu (lệnh cùng
# tháng tương quan nhau — thận trọng hơn bootstrap từng lệnh), 5.000 lần, phân vị 2,5%.
GATE = {"min_trades": 80, "min_pf": 1.20, "years": (2023, 2024, 2025), "min_pos_years": 2, "max_mdd": 0.30,
        "boot_n": 5000, "ci": 0.95, "cost_rt": S.COST_RT}
PORT = {"max_pos": 10, "risk": 0.005, "max_w": 0.10}   # rủi ro 0,5% vốn/lệnh, tối đa 10% vốn/vị thế, ≤ 10 vị thế
PIT_K = (400, 300)              # độ nhạy danh sách theo thời điểm (chỉ thông tin)
MDD_RUNS = 200                  # số lần xếp ưu tiên ngẫu nhiên giữa lệnh cùng ngày (góc nhìn chặt, tiêu chí D)
MBB_L = 3                       # độ dài khối (tháng) của bootstrap khối di động
ALPHA_BLOCK = 21                # độ dài khối (phiên) khi bootstrap alpha danh mục

# Bộ quy tắc ĐÓNG BĂNG (phiên bản 2, sau kiểm toán 01/12/2026). Mã băm in vào báo cáo; sửa bất kỳ mục nào → đăng ký lại,
# chỉ chấm trên dữ liệu tương lai (paper trading). GATE, PORT, lưới tổ hợp giữ nguyên như đăng ký ban đầu.
PROTOCOL = {
    "version": 3,                      # v3 (01/12/2026): swing.JUMP 0,305 → 0,35
    "gate": GATE, "port": PORT, "cost_rt": S.COST_RT, "nominal_risk": S.NOMINAL_RISK, "stop_cap": S.STOP_CAP,
    "time_limit": S.TIME_LIMIT, "grid": {f: [S.combo_id(f, p) for p in g] for f, g in S.GRID.items()},
    "selectable": {f: [S.combo_id(f, p) for p in g if p["select"]] for f, g in S.GRID.items()},
    "is": [IS_START, IS_END], "oos_start": OOS_START, "min_is_trades": MIN_IS_TRADES, "tie_eps": TIE_EPS,
    "is_embargo": "không — lệnh thuộc kỳ theo NGÀY TÍN HIỆU như đăng ký; cách ly biên (bỏ lệnh trong mẫu thoát sau "
                  "2022) chỉ báo cáo độ nhạy",
    "selection": "TB/lệnh sau phí trong mẫu cao nhất trong tổ hợp được chọn ≥ 30 lệnh; chênh < 0,01% → nhiều lệnh hơn",
    "ci": "bootstrap cụm tháng tín hiệu, 5.000 lần, phân vị 2,5%",
    "baseline": "20 lệnh ngẫu nhiên/lệnh thật: cùng ngày tín hiệu, cùng danh sách hợp lệ, cùng luật thoát, đúng trạng thái "
                "xuất phát (S3 giá > MA50, S4 giá ≤ MA5); seed crc32(tổ hợp|oos)",
    "entry": "mở cửa t+1; khóa trần / ngừng GD / nhảy bẩn ở phiên mua → bỏ lệnh",
    "exit": "dừng lỗ/chốt lời trong phiên (chạm cả hai → dừng lỗ, khớp đúng giá dừng); mở cửa vượt mức → giá mở cửa; "
            "hết thời gian → giá đóng cửa; điều kiện MA lúc đóng cửa → giá mở cửa phiên giao dịch kế tiếp; khóa sàn / "
            "ngừng GD → không bán được phiên đó",
    "universe": "top 500 vốn hóa ngày chạy (KOSPI+KOSDAQ, bỏ ưu đãi/SPAC/ETF/REIT); độ nhạy theo thời điểm top 400/300",
    "portfolio": "rủi ro đều 0,5%/lệnh (lệnh không dừng lỗ: rủi ro danh nghĩa 8%), ≤ 10% vốn/vị thế, ≤ 10 vị thế, ưu tiên "
                 "prio cùng ngày, vào lệnh trước rồi mới tất toán trong phiên, lệnh còn mở định giá theo đóng cửa",
    "data": {"jump": S.JUMP, "lock_tol": S.LOCK_TOL, "warmup": S.WARMUP, "vol_step": S.VOL_STEP,
             "vol_dirty_n": S.VOL_DIRTY_N, "close_cutoff_kst": list(S.CLOSE_HHMM)},
}


def rules_hash(protocol: Optional[dict] = None) -> str:
    """Mã băm 12 ký tự của bộ quy tắc (PROTOCOL) — in vào báo cáo để biết kết quả chấm theo bộ quy tắc nào."""
    s = json.dumps(protocol if protocol is not None else PROTOCOL, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]


def code_hash() -> str:
    """Mã băm 12 ký tự mã nguồn luật (swing.py) — cùng luật thì cùng mã."""
    with open(S.__file__, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]

_SPAC_RE = re.compile(r"(스팩\d*호?|\d+호스팩|기업인수목적(주식회사)?)$")
_REIT_RE = re.compile(r"(리츠|리츠코크렙)$")
_FUNDS = {"맥쿼리인프라", "KB발해인프라", "맵스리얼티1"}


# ---------------------------------------------------------------------------- danh sách gốc
def excluded(code: str, name: str) -> Optional[str]:
    name = str(name or "")
    if not str(code).endswith("0"):                  # cổ phiếu thường tận cùng 0; ưu đãi 5/7/9/K (삼성전자우 005935)
        return "ưu đãi"
    if _SPAC_RE.search(name):                       # tên KẾT THÚC bằng 스팩… (아인스팩씨엔에스 là công ty thật)
        return "SPAC"
    if _REIT_RE.search(name) or name in _FUNDS:
        return "REIT/quỹ"
    return None


def load_universe(n: int = UNIVERSE_N, refresh: bool = False) -> dict:
    path = os.path.join(CACHE_DIR, "universe.json")
    if not refresh and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    import growth as G
    rows = G.universe_by_cap(min_cap_eok=1500, max_pages=20)          # ETF/ETN đã bỏ (stockEndType)
    rows.sort(key=lambda x: (-(x.get("cap_eok") or 0), x["ticker"]))
    keep, drop = [], []
    for r in rows:
        why = excluded(r["ticker"], r.get("name"))
        (drop if why else keep).append(dict(r, why=why))
    u = {"asof": GD.today_kst().isoformat(), "rows": keep[:n], "dropped": [d for d in drop],
         "n_raw": len(rows)}
    os.makedirs(CACHE_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(u, f, ensure_ascii=False)
    return u


# ---------------------------------------------------------------------------- nến (cache)
def _bars_path(code: str) -> str:
    return os.path.join(CACHE_DIR, "bars", f"{code}.json")


def _fetch_one(code: str, cal_days: int) -> dict:
    import growth as G
    for attempt in range(3):
        d = G.fetch_daily(code, cal_days)
        if d and d.get("close"):
            return d
        time.sleep(1.0 + attempt)
    return {}


def _drop_unfinished(d: dict, now) -> dict:
    """Nến thô: bỏ phiên hôm nay nếu tải lúc phiên chưa đóng — cache chỉ giữ nến đã đóng (chạy lại buổi tối không
    lẫn nến dở buổi sáng)."""
    if not d or not d.get("date"):
        return d
    today = now.strftime("%Y%m%d")
    if (now.hour, now.minute) >= S.CLOSE_HHMM:
        return d
    keep = [i for i, x in enumerate(d["date"]) if str(x) < today]
    if len(keep) == len(d["date"]):
        return d
    return {k: [v[i] for i in keep] for k, v in d.items()}


def load_raw(codes: list, refresh: bool = False, progress=None) -> dict:
    """{mã: nến thô Naver}. Tải một lần rồi đọc từ cache (nến lịch sử nghiên cứu)."""
    os.makedirs(os.path.join(CACHE_DIR, "bars"), exist_ok=True)
    start = GD.today_kst().replace(year=DATA_START // 10000, month=1, day=1)
    cal_days = (GD.today_kst() - start).days + 5
    out, todo = {}, []
    for c in codes:
        p = _bars_path(c)
        if not refresh and os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                out[c] = json.load(f)["raw"]
        else:
            todo.append(c)

    def job(c):
        d = _drop_unfinished(_fetch_one(c, cal_days), GD.now_kst())
        time.sleep(0.05)
        if d:
            with open(_bars_path(c), "w", encoding="utf-8") as f:
                json.dump({"fetched": GD.now_kst().isoformat(timespec="seconds"), "raw": d}, f)
        return c, d

    with _cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for i, (c, d) in enumerate(ex.map(job, todo), 1):
            out[c] = d
            if progress:
                progress(i, len(todo))
    return out


def prepare(raw: dict, now=None) -> dict:
    """Nến thô → nến sạch, chỉ phiên đã đóng, từ DATA_START."""
    out = {}
    for c, d in raw.items():
        b = S.complete_bars(S.to_bars(d), now)
        if b:
            keep = b["date"] >= DATA_START
            out[c] = {k: v[keep] for k, v in b.items()}
    return out


# ---------------------------------------------------------------------------- chạy một tổ hợp
def run_combo(stocks: dict, family: str, p: dict, start: int = IS_START) -> list:
    trades = []
    if family != "S3":
        for code in sorted(stocks):
            st = stocks[code]
            trades += S.run_stock(st, family, p, S.signal_mask(family, st, p), start)
        return trades
    by_date: dict = {}
    masks = {}
    for code in sorted(stocks):
        st = stocks[code]
        m = S.signal_mask("S3", st, p)
        masks[code] = m
        mom = st.ind["mom_" + p["look"]]
        for t in np.flatnonzero(m):
            d = int(st.date[t])
            if d >= start:
                by_date.setdefault(d, []).append((code, float(mom[t])))
    chosen: dict = {}
    for d, rows in by_date.items():
        for code in S.s3_rank(rows, p["top"]):
            chosen.setdefault(code, set()).add(d)
    for code in sorted(chosen):
        st = stocks[code]
        sel = np.isin(st.date, np.array(sorted(chosen[code]), dtype=np.int64))
        trades += S.run_stock(st, "S3", p, masks[code] & sel, start)
    return trades


def closed(trades: list, lo: int, hi: int = 99999999) -> list:
    return [t for t in trades if t["status"] == "closed" and lo <= t["sig_date"] <= hi]


def is_trades(trades: list) -> list:
    """Lệnh trong mẫu có CÁCH LY BIÊN: tín hiệu VÀ thoát trong [IS_START, IS_END] (không dùng giá 2023). Chỉ dùng cho
    độ nhạy quy tắc chọn — quy tắc đăng ký trước gán kỳ theo ngày tín hiệu."""
    return [t for t in closed(trades, IS_START, IS_END) if t["exit_date"] <= IS_END]


def oos_book(trades: list) -> list:
    """Sổ lệnh ngoài mẫu cho danh mục: lệnh đã đóng + lệnh còn mở cuối dữ liệu (định giá theo đóng cửa)."""
    return [t for t in trades if t["status"] in ("closed", "open") and t["sig_date"] >= OOS_START]


# ---------------------------------------------------------------------------- danh sách theo thời điểm (xấp xỉ)
def pit_ranks(stocks: dict, rows: list, cal) -> dict:
    """{mã: hạng vốn hóa XẤP XỈ tại từng phiên của mã} trong các mã có dữ liệu. Vốn hóa_t ≈ vốn hóa hôm nay × đóng cửa
    điều chỉnh_t / đóng cửa cuối (bỏ qua thay đổi số cổ phiếu); ngừng GD → giữ giá gần nhất; chưa niêm yết → không xếp.
    Chỉ GIẢM thiên lệch sống sót (loại mã 'nhỏ khi đó, lớn bây giờ'), không bù mã đã hủy niêm yết."""
    cal = np.asarray(cal, dtype=np.int64)
    cap_now = {r["ticker"]: float(r.get("cap_eok") or 0.0) for r in rows}
    codes = [c for c in sorted(stocks) if cap_now.get(c, 0.0) > 0 and stocks[c].n]
    out = {c: np.full(stocks[c].n, np.inf) for c in stocks}
    if not codes or not len(cal):
        return out
    cap = np.full((len(codes), len(cal)), -np.inf)
    for k, c in enumerate(codes):
        st = stocks[c]
        cl = np.asarray(st.bars["close"], dtype=float)
        pos = np.searchsorted(st.date, cal, side="right") - 1
        ok = pos >= 0
        cap[k, ok] = cap_now[c] * cl[pos[ok]] / cl[-1]
    order = np.argsort(-cap, axis=0, kind="stable")
    rank = np.empty(cap.shape, dtype=float)
    rank[order, np.arange(len(cal))[None, :]] = np.arange(1, len(codes) + 1, dtype=float)[:, None]
    rank[~np.isfinite(cap)] = np.inf
    for k, c in enumerate(codes):
        st = stocks[c]
        pos = np.searchsorted(cal, st.date)
        pc = np.minimum(pos, len(cal) - 1)
        hit = (pos < len(cal)) & (cal[pc] == st.date)
        out[c] = np.where(hit, rank[k, pc], np.inf)
    return out


def restrict(stocks: dict, ranks: dict, k: int) -> dict:
    """Danh sách theo thời điểm: mã chỉ hợp lệ (tín hiệu + đối chứng) ở phiên nó thuộc top k vốn hóa xấp xỉ."""
    return {c: st.restricted(ranks[c] <= k) for c, st in stocks.items()}


# ---------------------------------------------------------------------------- đối chứng ngẫu nhiên
class Pool:
    """Theo ngày: mọi (mã, phiên t) đủ điều kiện làm lệnh ngẫu nhiên (dữ liệu đủ & sạch, có giao dịch, có phiên t+1)."""

    def __init__(self, stocks: dict):
        self.codes = sorted(stocks)
        self.stocks = [stocks[c] for c in self.codes]
        D, I, T = [], [], []
        for i, st in enumerate(self.stocks):
            ok = st.ind["valid"] & st.ind["tradable"]
            if st.n:
                ok[-1] = False
            idx = np.flatnonzero(ok)
            D.append(st.date[idx])
            I.append(np.full(len(idx), i, dtype=np.int64))
            T.append(idx)
        D = np.concatenate(D) if D else np.zeros(0, np.int64)
        I = np.concatenate(I) if I else np.zeros(0, np.int64)
        T = np.concatenate(T) if T else np.zeros(0, np.int64)
        o = np.lexsort((T, I, D))
        self.D, self.I, self.T = D[o], I[o], T[o]
        self.ud, self.start = np.unique(self.D, return_index=True)
        self.end = np.append(self.start[1:], len(self.D))

    def draw(self, date: int, rng):
        k = np.searchsorted(self.ud, date)
        if k >= len(self.ud) or self.ud[k] != date:
            return None
        a, b = self.start[k], self.end[k]
        j = a + int(rng.integers(b - a))
        return self.stocks[self.I[j]], int(self.T[j])


def _state_ok(family: str, st, t: int) -> bool:
    if family == "S3":
        return st.c[t] > st.ma50[t]
    if family == "S4":
        return st.c[t] <= st.ma5[t]
    return True


def seed_of(*parts) -> int:
    return zlib.crc32("|".join(map(str, parts)).encode("utf-8"))


def add_baseline(trades: list, pool: Pool, family: str, p: dict, reps: int = REPS, seed: int = 0,
                 max_try: int = 50) -> None:
    """Gắn vào mỗi lệnh: 'base' = TB lợi suất (sau phí) của `reps` lệnh ngẫu nhiên cùng ngày tín hiệu, cùng luật thoát;
    'base_b' = TB đối chứng B (cùng số phiên giữ, thoát giá đóng cửa)."""
    rng = np.random.default_rng(seed)
    for tr in sorted(trades, key=lambda x: (x["sig_date"], x["code"])):
        got, got_b = [], []
        for _ in range(reps):
            for _try in range(max_try):
                dr = pool.draw(tr["sig_date"], rng)
                if dr is None:
                    break
                st, t = dr
                if not _state_ok(family, st, t):
                    continue
                x = S.simulate(st, t, family, p)
                if x is not None and x["status"] == "closed":
                    got.append(x["ret"])
                    break
            dr = pool.draw(tr["sig_date"], rng)
            if dr is not None:
                st, t = dr
                xi = t + tr["hold"]
                if xi < st.n and st.v[t + 1] > 0 and not any(st.jump[t + 1: xi + 1]):
                    got_b.append(st.c[xi] / st.o[t + 1] - 1.0 - S.COST_RT)
        tr["base"] = float(np.mean(got)) if got else float("nan")
        tr["base_n"] = len(got)
        tr["base_b"] = float(np.mean(got_b)) if got_b else float("nan")


# ---------------------------------------------------------------------------- thống kê
_NAN2 = (float("nan"), float("nan"))


def _boot_means(x, clusters, B: int, seed: int) -> Optional[np.ndarray]:
    """B trung bình bootstrap (từng phần tử, hoặc theo cụm nếu clusters ≠ None). None nếu không đủ dữ liệu."""
    x = np.asarray(x, dtype=float)
    if len(x) < 2:
        return None
    rng = np.random.default_rng(seed)
    if clusters is None:
        means = np.empty(B)
        step = max(1, 2_000_000 // len(x))
        for i in range(0, B, step):
            k = min(step, B - i)
            means[i:i + k] = x[rng.integers(0, len(x), size=(k, len(x)))].mean(axis=1)
        return means
    _, inv = np.unique(np.asarray(clusters), return_inverse=True)
    K = inv.max() + 1
    sums = np.bincount(inv, weights=x, minlength=K)
    cnts = np.bincount(inv, minlength=K).astype(float)
    if K < 2:
        return None
    means = np.empty(B)
    step = max(1, 2_000_000 // K)
    for i in range(0, B, step):
        k = min(step, B - i)
        idx = rng.integers(0, K, size=(k, K))
        means[i:i + k] = sums[idx].sum(axis=1) / cnts[idx].sum(axis=1)
    return means


def boot_ci(x, clusters=None, B: int = GATE["boot_n"], seed: int = 7, ci: float = GATE["ci"]) -> tuple:
    """Khoảng tin cậy bootstrap (phân vị) của TRUNG BÌNH. clusters ≠ None → bootstrap theo cụm (lấy lại cả cụm)."""
    means = _boot_means(x, clusters, B, seed)
    if means is None:
        return _NAN2
    a = (1 - ci) / 2
    return (float(np.quantile(means, a)), float(np.quantile(means, 1 - a)))


def boot_p(x, clusters=None, B: int = GATE["boot_n"], seed: int = 7) -> float:
    """p một phía (H0: TB ≤ 0) từ cùng phân phối bootstrap như boot_ci (cùng seed): (#{TB* ≤ 0} + 1) / (B + 1)."""
    means = _boot_means(x, clusters, B, seed)
    if means is None:
        return float("nan")
    return float((np.sum(means <= 0) + 1) / (len(means) + 1))


def month_grid(lo: int, hi: int) -> list:
    """Mọi tháng yyyymm trong [lo, hi] (gồm tháng không có lệnh — cần cho bootstrap khối di động)."""
    out, y, m = [], lo // 100, lo % 100
    while y * 100 + m <= hi:
        out.append(y * 100 + m)
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def mbb_stats(x, months, grid=None, L: int = MBB_L, B: int = GATE["boot_n"], seed: int = 7,
              ci: float = GATE["ci"]) -> dict:
    """Bootstrap KHỐI THÁNG DI ĐỘNG (vòng, độ dài L) trên lưới lịch đủ tháng — giữ tự tương quan giữa các tháng liền nhau
    (cụm tháng độc lập thì bỏ qua). Trả {'ci': (dưới, trên), 'p': p một phía H0 TB ≤ 0}."""
    x = np.asarray(x, dtype=float)
    months = [int(m) for m in months]
    if len(x) < 2:
        return {"ci": _NAN2, "p": float("nan")}
    lo, hi = min(months), max(months)
    if grid:
        lo, hi = min(lo, grid[0]), max(hi, grid[-1])
    g = month_grid(lo, hi)
    gi = {m: i for i, m in enumerate(g)}
    K = len(g)
    s, c = np.zeros(K), np.zeros(K)
    for v, m in zip(x, months):
        s[gi[m]] += v
        c[gi[m]] += 1
    rng = np.random.default_rng(seed)
    nb = int(math.ceil(K / L))
    st = rng.integers(0, K, size=(B, nb))
    idx = ((st[:, :, None] + np.arange(L)[None, None, :]) % K).reshape(B, -1)[:, :K]
    cs = c[idx].sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        means = np.where(cs > 0, s[idx].sum(axis=1) / np.where(cs > 0, cs, 1.0), np.nan)
    means = means[np.isfinite(means)]
    if not len(means):
        return {"ci": _NAN2, "p": float("nan")}
    a = (1 - ci) / 2
    return {"ci": (float(np.quantile(means, a)), float(np.quantile(means, 1 - a))),
            "p": float((np.sum(means <= 0) + 1) / (len(means) + 1))}


def _betacf(a: float, b: float, x: float) -> float:
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 400):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c
        c = c if abs(c) > tiny else tiny
        de = d * c
        h *= de
        if abs(de - 1.0) < 3e-16:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    """Hàm beta không đầy đủ chuẩn hóa I_x(a, b) (phân số liên tục — môi trường không có scipy)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_cdf(t: float, df: float) -> float:
    if not np.isfinite(t):
        return 1.0 if t > 0 else 0.0
    tail = 0.5 * _betainc(df / 2.0, 0.5, df / (df + t * t))
    return 1.0 - tail if t >= 0 else tail


def t_ppf(p: float, df: float) -> float:
    lo, hi = -1e3, 1e3
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


def cluster_t(x, clusters, ci: float = GATE["ci"]) -> dict:
    """t cụm (sai số chuẩn bền theo cụm CR1, bậc tự do K−1): {'ci', 'p' một phía H0 TB ≤ 0, 't', 'K'}."""
    x = np.asarray(x, dtype=float)
    if len(x) < 2:
        return {"ci": _NAN2, "p": float("nan"), "t": float("nan"), "K": 0}
    _, inv = np.unique(np.asarray(clusters), return_inverse=True)
    K = int(inv.max()) + 1
    if K < 2:
        return {"ci": _NAN2, "p": float("nan"), "t": float("nan"), "K": K}
    mu = float(x.mean())
    e = np.bincount(inv, weights=x - mu, minlength=K)
    se = math.sqrt(K / (K - 1) * float((e ** 2).sum())) / len(x)
    if se <= 0:
        return {"ci": (mu, mu), "p": 0.0 if mu > 0 else 1.0, "t": float("inf") if mu > 0 else float("-inf"), "K": K}
    q = t_ppf(1 - (1 - ci) / 2, K - 1)
    tt = mu / se
    return {"ci": (mu - q * se, mu + q * se), "p": 1.0 - t_cdf(tt, K - 1), "t": tt, "K": K}


def holm(pvals: dict) -> dict:
    """p hiệu chỉnh Holm (bước xuống) cho nhiều họ cùng kiểm định."""
    items = sorted(pvals.items(), key=lambda kv: (kv[1] if np.isfinite(kv[1]) else 1.0, kv[0]))
    m, run, out = len(items), 0.0, {}
    for i, (k, p) in enumerate(items):
        p = p if np.isfinite(p) else 1.0
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


def profit_factor(r) -> float:
    r = np.asarray(r, dtype=float)
    pos, neg = r[r > 0].sum(), -r[r < 0].sum()
    if neg == 0:
        return float("inf") if pos > 0 else float("nan")
    return float(pos / neg)


def _month(trs) -> list:
    return [t["sig_date"] // 100 for t in trs]


def trade_stats(trs: list, seed: int = 7, boot: bool = True, B: int = GATE["boot_n"]) -> dict:
    if not trs:
        return {"n": 0}
    r = np.array([t["ret"] for t in trs])
    out = {"n": len(trs), "mean": float(r.mean()), "median": float(np.median(r)), "win": float((r > 0).mean()),
           "pf": profit_factor(r), "avg_r": float(np.mean([t["r"] for t in trs])),
           "avg_win": float(r[r > 0].mean()) if (r > 0).any() else 0.0,
           "avg_loss": float(r[r <= 0].mean()) if (r <= 0).any() else 0.0,
           "hold": float(np.mean([t["hold"] for t in trs])), "sum": float(r.sum())}
    reasons: dict = {}
    for t in trs:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    out["reasons"] = dict(sorted(reasons.items(), key=lambda x: -x[1]))
    yrs: dict = {}
    for t in trs:
        yrs.setdefault(t["sig_date"] // 10000, []).append(t["ret"])
    out["years"] = {y: {"n": len(v), "mean": float(np.mean(v)), "win": float(np.mean(np.array(v) > 0)),
                        "pf": profit_factor(v)} for y, v in sorted(yrs.items())}
    if boot:
        out["ci"] = boot_ci(r, _month(trs), B=B, seed=seed)
        b = [t for t in trs if np.isfinite(t.get("base", np.nan))]
        if b:
            d = np.array([t["ret"] - t["base"] for t in b])
            out["base_mean"] = float(np.mean([t["base"] for t in b]))
            out["diff_mean"] = float(d.mean())
            out["diff_ci"] = boot_ci(d, _month(b), B=B, seed=seed + 1)
            out["base_cov"] = len(b) / len(trs)
            bb = [t for t in trs if np.isfinite(t.get("base_b", np.nan))]
            if bb:
                db = np.array([t["ret"] - t["base_b"] for t in bb])
                out["base_b_mean"] = float(np.mean([t["base_b"] for t in bb]))
                out["diff_b_mean"] = float(db.mean())
                out["diff_b_ci"] = boot_ci(db, _month(bb), B=B, seed=seed + 2)
    return out


def portfolio(trs: list, stocks: dict, cal: np.ndarray, max_pos: int = PORT["max_pos"], risk: float = PORT["risk"],
              max_w: float = PORT["max_w"], order_seed: Optional[int] = None, ret_shift: float = 0.0) -> dict:
    """Danh mục rủi ro đều: mỗi lệnh rủi ro `risk` vốn (cỡ = risk / %rủi ro tới dừng lỗ, tối đa max_w), tối đa
    max_pos vị thế, không đòn bẩy. Mua mở cửa ngày vào lệnh (ưu tiên theo 'prio' khi hết chỗ), định giá theo đóng cửa,
    phí trừ lúc bán. Lệnh 'open' (còn giữ cuối dữ liệu) định giá theo đóng cửa tới phiên cuối — không bỏ khỏi MDD.
    order_seed ≠ None → thứ tự ưu tiên giữa các lệnh cùng ngày NGẪU NHIÊN (đo độ mong manh của MDD); ret_shift cộng vào
    lợi suất lúc tất toán (vd. −0,5% = phí ×2). Trả equity theo ngày, sụt giảm tối đa, mức đầu tư, CAGR."""
    big = 99999999
    trs = [t for t in trs if t.get("status", "closed") in ("closed", "open")]
    if not trs or not len(cal):
        return {"taken": 0, "mdd": 0.0, "cagr": 0.0, "exposure": 0.0, "final": 1.0, "days": 0}
    xd = [int(t["exit_date"]) if t.get("status", "closed") == "closed" else big for t in trs]
    first = min(t["entry_date"] for t in trs)
    last = max([x for x in xd if x < big] or [first])
    if any(x == big for x in xd):
        last = max(last, int(cal[-1]))
    days = cal[(cal >= first) & (cal <= last)]
    pos_e = np.searchsorted(days, [t["entry_date"] for t in trs])
    by_day: dict = {}
    for i, k in enumerate(pos_e):
        if k < len(days):
            by_day.setdefault(int(k), []).append(i)
    if order_seed is None:
        def key(i):
            return (-trs[i]["prio"], trs[i]["code"])
    else:
        rk = np.random.default_rng(order_seed).random(len(trs))

        def key(i):
            return rk[i]
    cash, eq_prev = 1.0, 1.0
    open_: list = []
    eq, gross_l = np.empty(len(days)), np.empty(len(days))
    taken = 0
    for di, d in enumerate(days):
        d = int(d)
        for i in sorted(by_day.get(di, []), key=key):
            t = trs[i]
            if len(open_) >= max_pos:
                break
            w = min(risk / max(t["risk_pct"], 1e-6), max_w)
            alloc = min(w * eq_prev, cash)
            if alloc < 0.25 * w * eq_prev:
                continue
            cash -= alloc
            st = stocks[t["code"]]
            open_.append({"t": t, "alloc": alloc, "st": st, "ptr": t["e"], "xd": xd[i],
                          "x": t["x"] if xd[i] < big else st.n - 1})
            taken += 1
        keep = []
        for ps in open_:
            if ps["xd"] <= d:
                cash += ps["alloc"] * (1.0 + ps["t"]["ret"] + ret_shift)
            else:
                keep.append(ps)
        open_ = keep
        val = 0.0
        for ps in open_:
            st, x = ps["st"], ps["x"]
            while ps["ptr"] + 1 <= x and st.date[ps["ptr"] + 1] <= d:
                ps["ptr"] += 1
            val += ps["alloc"] * st.c[ps["ptr"]] / ps["t"]["entry"]
        e = cash + val
        eq[di], gross_l[di] = e, (val / e if e > 0 else 0.0)
        eq_prev = e
    peak = np.maximum.accumulate(eq)
    dd = 1.0 - eq / peak
    yrs = max(len(days) / 252.0, 1e-9)
    return {"taken": taken, "total": len(trs), "open_marked": sum(1 for x in xd if x == big),
            "mdd": float(dd.max()), "cagr": float(eq[-1] ** (1 / yrs) - 1),
            "exposure": float(gross_l.mean()), "final": float(eq[-1]), "days": int(len(days)),
            "start": int(days[0]), "end": int(days[-1]),
            "curve": [(int(days[i]), round(float(eq[i]), 5)) for i in range(0, len(days), 5)]
            + [(int(days[-1]), round(float(eq[-1]), 5))], "_eq": eq, "_days": days}


def _pub(d: dict) -> dict:
    """Bỏ đường equity / khóa nội bộ trước khi lưu."""
    return {k: v for k, v in d.items() if k != "curve" and not str(k).startswith("_")}


# ---------------------------------------------------------------------------- beta, alpha (góc nhìn chặt)
_OPEN_EXITS = {"trail_ma10", "close_gt_ma5", "close_lt_ma50", "stop_gap", "target_gap"}


class EWBasket:
    """Rổ ĐỀU toàn danh sách: lợi suất từ mở cửa ngày vào tới giá ngày ra (mở cửa nếu lệnh thoát ở mở cửa, ngược lại
    đóng cửa) — đo beta của lệnh so với 'cả thị trường danh sách' cùng cửa sổ."""

    def __init__(self, stocks: dict, cal):
        self.cal = np.asarray(cal, dtype=np.int64)
        self.ci = {int(d): i for i, d in enumerate(self.cal)}
        codes = sorted(stocks)
        self.O = np.full((len(codes), len(self.cal)), np.nan)
        self.C = np.full((len(codes), len(self.cal)), np.nan)
        for k, c in enumerate(codes):
            st = stocks[c]
            pos = np.searchsorted(self.cal, st.date)
            pc = np.minimum(pos, len(self.cal) - 1)
            ok = (pos < len(self.cal)) & (self.cal[pc] == st.date)
            self.O[k, pos[ok]] = np.asarray(st.bars["open"], dtype=float)[ok]
            self.C[k, pos[ok]] = np.asarray(st.bars["close"], dtype=float)[ok]
        self._cache: dict = {}

    def ret(self, d0: int, d1: int, at_open: bool = False) -> float:
        key = (int(d0), int(d1), bool(at_open))
        if key not in self._cache:
            i, j = self.ci.get(key[0]), self.ci.get(key[1])
            v = float("nan")
            if i is not None and j is not None:
                with np.errstate(invalid="ignore", divide="ignore"):
                    r = (self.O[:, j] if at_open else self.C[:, j]) / self.O[:, i] - 1.0
                r = r[np.isfinite(r)]
                if len(r):
                    v = float(r.mean())
            self._cache[key] = v
        return self._cache[key]


def beta_adjusted(trs: list, ew: EWBasket, B: int = GATE["boot_n"], seed: int = 7, cost: float = S.COST_RT) -> dict:
    """Lợi suất lệnh trừ beta × rổ đều cùng cửa sổ, trừ phí (beta OLS trên chính các lệnh). KTC cụm tháng."""
    g, m, mo = [], [], []
    for t in trs:
        x = ew.ret(t["entry_date"], t["exit_date"], at_open=t.get("reason") in _OPEN_EXITS)
        if np.isfinite(x):
            g.append(t["gross"])
            m.append(x)
            mo.append(t["sig_date"] // 100)
    if len(g) < 3:
        return {}
    g, m = np.array(g), np.array(m)
    beta = float(np.linalg.lstsq(np.c_[np.ones(len(m)), m], g, rcond=None)[0][1])
    adj = g - beta * m - cost
    return {"n": len(g), "beta": beta, "ew_mean": float(m.mean()), "mean": float(adj.mean()),
            "ci": boot_ci(adj, mo, B=B, seed=seed)}


def port_alpha(eq, days, idx: dict, B: int = 2000, seed: int = 0, L: int = ALPHA_BLOCK) -> dict:
    """Alpha danh mục so chỉ số: hồi quy lợi suất ngày r_p = a + b·r_idx; alpha năm hóa = 252·a; KTC bootstrap khối
    vòng L phiên."""
    eq = np.asarray(eq, dtype=float)
    days = np.asarray(days)
    k = np.isin(idx["date"], days)
    ic = np.asarray(idx["close"], dtype=float)[k]
    if len(ic) != len(eq) or len(eq) < 3 * L:
        return {}
    rp, rm = eq[1:] / eq[:-1] - 1.0, ic[1:] / ic[:-1] - 1.0
    n = len(rp)

    def ols(P, M):
        mp, mm = P.mean(axis=-1), M.mean(axis=-1)
        cov = ((P - mp[..., None]) * (M - mm[..., None])).mean(axis=-1)
        var = ((M - mm[..., None]) ** 2).mean(axis=-1)
        b = np.where(var > 0, cov / np.where(var > 0, var, 1.0), 0.0)
        return mp - b * mm, b

    a0, b0 = ols(rp[None, :], rm[None, :])
    rng = np.random.default_rng(seed)
    nb = int(math.ceil(n / L))
    st = rng.integers(0, n, size=(B, nb))
    ii = ((st[:, :, None] + np.arange(L)[None, None, :]) % n).reshape(B, -1)[:, :n]
    ab, _ = ols(rp[ii], rm[ii])
    return {"alpha": float(a0[0] * 252), "beta": float(b0[0]), "n_days": n,
            "ci": (float(np.quantile(ab * 252, 0.025)), float(np.quantile(ab * 252, 0.975)))}


# ---------------------------------------------------------------------------- chọn tổ hợp + cổng
def select_combo(rows: list) -> Optional[dict]:
    """rows = [{'id', 'select', 'n', 'mean'}] (trong mẫu). Kỳ vọng sau phí cao nhất trong tổ hợp được chọn và ≥ 30 lệnh;
    chênh < 0,01% coi là hòa → nhiều lệnh hơn thắng. Không tổ hợp nào đủ 30 lệnh → xét mọi tổ hợp được chọn."""
    cand = [r for r in rows if r.get("select") and r.get("n", 0) >= MIN_IS_TRADES and r.get("mean") is not None]
    if not cand:
        cand = [r for r in rows if r.get("select") and r.get("n", 0) > 0]
    if not cand:
        return None
    best_mean = max(r["mean"] for r in cand)
    tied = [r for r in cand if best_mean - r["mean"] < TIE_EPS]
    return sorted(tied, key=lambda r: (-r["n"], -r["mean"], r["id"]))[0]


def gate_check(m: dict, g: dict = GATE) -> dict:
    """m: n, mean, ci (lo, hi), pf, diff_mean, diff_ci, years {năm: {'mean'}}, mdd. → tiêu chí + kết luận."""
    yrs = {int(k): v for k, v in (m.get("years") or {}).items()}       # khóa chuỗi khi đọc lại từ JSON
    pos_years = [y for y in g["years"] if y in yrs and yrs[y].get("n", 0) > 0 and yrs[y]["mean"] > 0]
    ci = m.get("ci") or (float("nan"), float("nan"))
    dci = m.get("diff_ci") or (float("nan"), float("nan"))

    def gt0(x):
        return x is not None and np.isfinite(x) and x > 0

    crit = [
        {"id": 1, "name": "Số lệnh đã đóng ngoài mẫu", "value": m.get("n", 0), "need": f"≥ {g['min_trades']}",
         "pass": m.get("n", 0) >= g["min_trades"]},
        {"id": 2, "name": "Lợi suất TB/lệnh sau phí > 0 và cận dưới KTC 95% > 0", "value": (m.get("mean"), ci[0]),
         "need": "> 0 và > 0", "pass": gt0(m.get("mean")) and gt0(ci[0])},
        {"id": 3, "name": "Profit factor", "value": m.get("pf"), "need": f"≥ {g['min_pf']:.2f}",
         "pass": m.get("pf") is not None and not np.isnan(m["pf"]) and m["pf"] >= g["min_pf"]},
        {"id": 4, "name": "Vượt đối chứng ngẫu nhiên: chênh TB > 0 và cận dưới KTC 95% > 0",
         "value": (m.get("diff_mean"), dci[0]), "need": "> 0 và > 0", "pass": gt0(m.get("diff_mean")) and gt0(dci[0])},
        {"id": 5, "name": f"Số năm {'/'.join(map(str, g['years']))} có TB/lệnh > 0", "value": pos_years,
         "need": f"≥ {g['min_pos_years']} năm", "pass": len(pos_years) >= g["min_pos_years"]},
        {"id": 6, "name": "Sụt giảm tối đa danh mục rủi ro đều (≤ 10 vị thế)", "value": m.get("mdd"),
         "need": f"≤ {g['max_mdd']:.0%}", "pass": m.get("mdd") is not None and m["mdd"] <= g["max_mdd"]},
    ]
    return {"criteria": crit, "pass": all(c["pass"] for c in crit)}


# ---------------------------------------------------------------------------- toàn bộ
def bench(idx: dict, lo: int, hi: int = 99999999) -> dict:
    """Mua & giữ chỉ số trong [lo, hi]: lợi suất, CAGR, MDD (để so bối cảnh thị trường)."""
    k = (idx["date"] >= lo) & (idx["date"] <= hi)
    c = idx["close"][k]
    if len(c) < 2:
        return {}
    dd = 1.0 - c / np.maximum.accumulate(c)
    ip = int(np.argmax(c))
    return {"from": int(idx["date"][k][0]), "to": int(idx["date"][k][-1]), "ret": float(c[-1] / c[0] - 1),
            "cagr": float((c[-1] / c[0]) ** (252 / len(c)) - 1), "mdd": float(dd.max()),
            "first": float(c[0]), "last": float(c[-1]), "peak": float(c[ip]), "peak_date": int(idx["date"][k][ip])}


def regime_now(kospi: dict) -> dict:
    """Trạng thái lọc thị trường ở phiên cuối (KOSPI > MA50?) + phiên gần nhất lọc còn bật."""
    m = S.market_info(kospi)
    on = np.flatnonzero(m["regime"])
    return {"date": int(m["date"][-1]), "close": float(m["close"][-1]), "ma50": float(m["ma50"][-1]),
            "on": bool(m["regime"][-1]), "last_on": int(m["date"][on[-1]]) if len(on) else None}


def coverage(universe: dict, raw: dict, bars: dict, stocks: dict) -> dict:
    firsts = sorted(int(b["date"][0]) for b in bars.values() if len(b["date"]))
    lasts = sorted(int(b["date"][-1]) for b in bars.values() if len(b["date"]))
    jumps = {c: int(st.ind["jump"].sum()) for c, st in stocks.items() if st.ind["jump"].any()}
    by_year: dict = {}
    nxt = []
    for c, st in stocks.items():
        for i in np.flatnonzero(st.ind["jump"]):
            y = int(st.date[i]) // 10000
            by_year[y] = by_year.get(y, 0) + 1
            rc, ro = st.c[i] / st.c[i - 1] - 1.0, st.o[i] / st.c[i - 1] - 1.0
            r = rc if abs(rc) >= abs(ro) else ro
            if int(st.date[i]) >= S.NXT_START and abs(r) < 0.40:     # vượt biên độ ít → nghi giá NXT, không phải chia tách
                nxt.append((c, int(st.date[i]), round(float(r), 4)))
    vd = {c: int(st.ind["vol_dirty"].sum()) for c, st in stocks.items() if st.ind["vol_dirty"].any()}
    return {"jumps_by_year": dict(sorted(by_year.items())), "nxt_suspects": sorted(nxt, key=lambda x: x[1]),
            "vol_dirty_tickers": len(vd), "vol_dirty_bars": int(sum(vd.values())),"universe_asof": universe.get("asof"), "universe_n": len(universe["rows"]),
            "excluded": len(universe.get("dropped", [])), "fetched": sum(1 for d in raw.values() if d),
            "missing": sorted(c for c, d in raw.items() if not d), "usable": len(stocks),
            "bars_total": int(sum(len(b["date"]) for b in bars.values())),
            "first_date_min": firsts[0] if firsts else None, "first_date_median": firsts[len(firsts) // 2] if firsts else None,
            "listed_after_2019": sum(1 for f in firsts if f > 20181001),
            "listed_after_2023": sum(1 for f in firsts if f > 20221001),
            "last_date": lasts[-1] if lasts else None, "stale_last": sum(1 for x in lasts if lasts and x < lasts[-1]),
            "tickers_with_jumps": len(jumps), "jump_bars": int(sum(jumps.values())),
            "jump_examples": sorted(jumps.items(), key=lambda x: -x[1])[:10]}


def run_all(stocks: dict, kospi: dict, reps: int = REPS, B: int = GATE["boot_n"], log=None,
            embargo: bool = False) -> dict:
    """Chạy mọi tổ hợp, chọn một tổ hợp mỗi họ trong mẫu, chấm cổng ngoài mẫu. embargo=False = quy tắc đăng ký trước
    (lệnh thuộc kỳ theo ngày tín hiệu); kết quả chọn theo quy tắc kia (cách ly biên) luôn được báo cáo ở 'sel_alt'."""
    log = log or (lambda m: print(m, flush=True))
    cal = kospi["date"]
    pool = Pool(stocks)
    res = {"families": {}}
    for fam in ("S1", "S2", "S3", "S4"):
        t0 = time.time()
        combos = []
        for p in S.GRID[fam]:
            cid = S.combo_id(fam, p)
            trades = run_combo(stocks, fam, p)
            tis_sig, tis_emb = closed(trades, IS_START, IS_END), is_trades(trades)
            tis, toos = (tis_emb if embargo else tis_sig), closed(trades, OOS_START)
            add_baseline(toos, pool, fam, p, reps=reps, seed=seed_of(cid, "oos"))
            s_is = trade_stats(tis, boot=False)
            s_oos = trade_stats(toos, seed=seed_of(cid, "boot"), B=B)
            pf_oos = portfolio(oos_book(trades), stocks, cal)
            combos.append({"id": cid, "params": {k: v for k, v in p.items() if k != "select"},
                           "select": p["select"], "n": s_is["n"], "mean": s_is.get("mean"), "is": s_is,
                           "oos": s_oos, "oos_port": _pub(pf_oos),
                           "open_end": sum(1 for t in trades if t["status"] == "open"),
                           "dropped": sum(1 for t in trades if t["status"] == "dropped"),
                           "is_embargoed": len(tis_sig) - len(tis_emb),
                           "is_alt": {"n": len(tis_sig if embargo else tis_emb),
                                      "mean": (float(np.mean([t["ret"] for t in (tis_sig if embargo else tis_emb)]))
                                               if (tis_sig if embargo else tis_emb) else None)},
                           "_trades": trades, "_curve": pf_oos.get("curve")})
            log(f"  {cid}: IS n={s_is['n']} mean={_pct(s_is.get('mean'))} | OOS n={s_oos['n']} "
                f"mean={_pct(s_oos.get('mean'))} diff={_pct(s_oos.get('diff_mean'))} mdd={_pu(pf_oos['mdd'])}")
        best = select_combo(combos)
        fam_res = {"name": S.FAMILIES[fam], "combos": combos, "chosen": best["id"] if best else None}
        if best:
            trades = best["_trades"]
            tis = is_trades(trades) if embargo else closed(trades, IS_START, IS_END)
            add_baseline(tis, pool, fam, {**best["params"], "select": True}, reps=reps,
                         seed=seed_of(best["id"], "is"))
            fam_res["is_full"] = trade_stats(tis, seed=seed_of(best["id"], "boot_is"), B=B)
            fam_res["is_port"] = _pub(portfolio(tis, stocks, cal))
            m = dict(best["oos"])
            m["mdd"] = best["oos_port"]["mdd"]
            fam_res["gate"] = gate_check(m)
            fam_res["oos_curve"] = best["_curve"]
            ew = portfolio(oos_book(trades), stocks, cal, risk=1.0)     # tham khảo: mọi vị thế 10% vốn
            fam_res["oos_port_ew"] = _pub(ew)
            alt = select_combo([{"id": c["id"], "select": c["select"], "n": c["is_alt"]["n"],
                                 "mean": c["is_alt"]["mean"]} for c in combos])
            if alt:
                ac = next(c for c in combos if c["id"] == alt["id"])
                ma = dict(ac["oos"])
                ma["mdd"] = ac["oos_port"]["mdd"]
                fam_res["sel_alt"] = {"rule": "theo ngày tín hiệu" if embargo else "cách ly biên",
                                      "chosen": alt["id"], "same": alt["id"] == best["id"], "gate": gate_check(ma),
                                      "is_mean": alt["mean"], "is_n": alt["n"]}
        fam_res["secs"] = round(time.time() - t0, 1)
        res["families"][fam] = fam_res
        log(f"{fam} xong ({fam_res['secs']}s) — chọn {fam_res['chosen']}, cổng "
            f"{'ĐẠT' if fam_res.get('gate', {}).get('pass') else 'KHÔNG ĐẠT'}")
    return res


def pit_summary(res: dict) -> dict:
    """Tóm tắt gọn một lần chạy (độ nhạy): tổ hợp chọn, cổng, số liệu ngoài mẫu chính."""
    out = {}
    for fam, fr in res["families"].items():
        best = next((c for c in fr["combos"] if c["id"] == fr.get("chosen")), None)
        if not best:
            out[fam] = {"chosen": None}
            continue
        o = best["oos"]
        sa = fr.get("sel_alt") or {}
        out[fam] = {"chosen": fr["chosen"], "gate": fr.get("gate"), "mdd": best["oos_port"].get("mdd"),
                    "n": o.get("n"), "mean": o.get("mean"), "ci": o.get("ci"), "pf": o.get("pf"),
                    "diff_mean": o.get("diff_mean"), "diff_ci": o.get("diff_ci"), "base_mean": o.get("base_mean"),
                    "is_n": best["n"], "is_mean": best["mean"],
                    "sel_alt": {"rule": sa.get("rule"), "chosen": sa.get("chosen"),
                                "pass": bool((sa.get("gate") or {}).get("pass"))}}
    return out


def _years_pos(trs: list, rets) -> list:
    yrs: dict = {}
    for t, v in zip(trs, rets):
        yrs.setdefault(t["sig_date"] // 10000, []).append(v)
    return [y for y in GATE["years"] if y in yrs and np.mean(yrs[y]) > 0]


def strict_view(res: dict, stocks: dict, kospi: dict, pit: Optional[dict] = None, B: int = GATE["boot_n"],
                mdd_runs: int = MDD_RUNS, alpha_B: int = 2000, log=None) -> dict:
    """GÓC NHÌN CHẶT (thông tin, KHÔNG thay cổng đăng ký trước) cho tổ hợp đã chọn mỗi họ:
    A KTC 3 cách (cụm tháng / khối tháng di động / t cụm) cho TC2 & TC4; B Holm 4 họ; C phí ×2; D MDD phân vị 95% khi xếp
    ưu tiên ngẫu nhiên; E trừ beta × rổ đều; F alpha danh mục so KOSPI; G danh sách theo thời điểm top K; H cổng gốc đạt
    với cả hai quy tắc gán kỳ trong mẫu (theo ngày tín hiệu / cách ly biên). Kết luận chặt = cổng gốc ĐẠT và A–H đều đạt."""
    log = log or (lambda m: None)
    cal = kospi["date"]
    ew = EWBasket(stocks, cal)
    grid = month_grid(OOS_START // 100, int(cal[-1]) // 100)
    g, alpha_holm = GATE, (1 - GATE["ci"]) / 2
    out: dict = {"families": {}, "mdd_runs": mdd_runs, "alpha_holm": alpha_holm, "pit_k": sorted((pit or {}), reverse=True)}
    p2, p4 = {}, {}
    for fam, fr in res["families"].items():
        best = next((c for c in fr["combos"] if c["id"] == fr.get("chosen")), None)
        if not best:
            p2[fam] = p4[fam] = 1.0
            continue
        t0 = time.time()
        cid, trades = best["id"], best["_trades"]
        toos, book = closed(trades, OOS_START), oos_book(trades)
        r = np.array([t["ret"] for t in toos])
        mo = _month(toos)
        bt = [t for t in toos if np.isfinite(t.get("base", np.nan))]
        d = np.array([t["ret"] - t["base"] for t in bt])
        mob = _month(bt)
        o = best["oos"]
        sb = seed_of(cid, "boot")
        ci3 = {"c2": {"month": o.get("ci") or _NAN2, "mbb": mbb_stats(r, mo, grid, B=B, seed=seed_of(cid, "mbb")),
                      "crt": cluster_t(r, mo)},
               "c4": {"month": o.get("diff_ci") or _NAN2,
                      "mbb": mbb_stats(d, mob, grid, B=B, seed=seed_of(cid, "mbb") + 1), "crt": cluster_t(d, mob)}}
        pm2, pm4 = boot_p(r, mo, B=B, seed=sb), boot_p(d, mob, B=B, seed=sb + 1)
        p2[fam] = max(pm2, ci3["c2"]["mbb"]["p"], ci3["c2"]["crt"]["p"])
        p4[fam] = max(pm4, ci3["c4"]["mbb"]["p"], ci3["c4"]["crt"]["p"])
        if not np.isfinite(p2[fam]):
            p2[fam] = 1.0
        if not np.isfinite(p4[fam]):
            p4[fam] = 1.0
        lows = [ci3[k]["month"][0] for k in ("c2", "c4")] + [ci3[k][m]["ci"][0] for k in ("c2", "c4")
                                                             for m in ("mbb", "crt")]
        means_ok = len(r) and r.mean() > 0 and len(d) and d.mean() > 0
        a_pass = bool(means_ok and all(np.isfinite(x) and x > 0 for x in lows))
        # C: phí ×2 — mọi lợi suất trừ thêm 0,5%; đối chứng cũng chịu thêm nên chênh (TC4) không đổi
        r2 = r - S.COST_RT
        ci2 = boot_ci(r2, mo, B=B, seed=sb)
        pf2 = profit_factor(r2) if len(r2) else float("nan")
        py2 = _years_pos(toos, r2)
        mdd2 = portfolio(book, stocks, cal, ret_shift=-S.COST_RT)["mdd"]
        c_pass = bool(len(r2) and r2.mean() > 0 and np.isfinite(ci2[0]) and ci2[0] > 0 and np.isfinite(pf2)
                      and pf2 >= g["min_pf"] and len(py2) >= g["min_pos_years"] and mdd2 <= g["max_mdd"])
        # D: MDD khi thứ tự ưu tiên giữa lệnh cùng ngày ngẫu nhiên
        mdds = np.array([portfolio(book, stocks, cal, order_seed=seed_of(cid, "order", k))["mdd"]
                         for k in range(mdd_runs)]) if mdd_runs else np.array([])
        mdd_q = {"median": float(np.median(mdds)) if len(mdds) else float("nan"),
                 "p05": float(np.quantile(mdds, 0.05)) if len(mdds) else float("nan"),
                 "p95": float(np.quantile(mdds, 0.95)) if len(mdds) else float("nan"),
                 "p_gt": float(np.mean(mdds > g["max_mdd"])) if len(mdds) else float("nan")}
        d_pass = bool(np.isfinite(mdd_q["p95"]) and mdd_q["p95"] <= g["max_mdd"])
        # E: trừ beta × rổ đều cùng cửa sổ
        ba = beta_adjusted(toos, ew, B=B, seed=seed_of(cid, "beta"))
        e_pass = bool(ba and ba["mean"] > 0 and np.isfinite(ba["ci"][0]) and ba["ci"][0] > 0)
        # F: alpha danh mục so KOSPI
        pf = portfolio(book, stocks, cal)
        al = port_alpha(pf["_eq"], pf["_days"], kospi, B=alpha_B, seed=seed_of(cid, "alpha")) if "_eq" in pf else {}
        f_pass = bool(al and np.isfinite(al["ci"][0]) and al["ci"][0] > 0)
        # G: danh sách theo thời điểm
        gk = {}
        for k, pr in (pit or {}).items():
            x = pr.get(fam) or {}
            gk[k] = {"chosen": x.get("chosen"), "pass": bool((x.get("gate") or {}).get("pass")),
                     "fail": [c["id"] for c in (x.get("gate") or {}).get("criteria", []) if not c["pass"]]}
        g_pass = bool(gk) and all(v["pass"] for v in gk.values())
        alt = fr.get("sel_alt") or {}
        h_pass = bool((fr.get("gate") or {}).get("pass") and (alt.get("gate") or {}).get("pass"))
        srt = np.sort(r)[::-1]
        trim = {k: float(srt[k:].mean()) for k in (10, 20) if len(srt) > k}
        out["families"][fam] = {
            "chosen": cid, "gate_pass": bool((fr.get("gate") or {}).get("pass")),
            "ci3": ci3, "p_one_sided": {"c2": {"month": pm2, "mbb": ci3["c2"]["mbb"]["p"], "crt": ci3["c2"]["crt"]["p"]},
                                        "c4": {"month": pm4, "mbb": ci3["c4"]["mbb"]["p"], "crt": ci3["c4"]["crt"]["p"]}},
            "cost2": {"mean": float(r2.mean()) if len(r2) else float("nan"), "ci": ci2, "pf": pf2, "pos_years": py2,
                      "mdd": mdd2},
            "mdd_order": mdd_q, "beta_adj": ba, "alpha": al, "pit": gk, "trim_top": trim,
            "sel_alt": {"rule": alt.get("rule"), "chosen": alt.get("chosen"),
                        "pass": bool((alt.get("gate") or {}).get("pass"))},
            "crit": {"A": a_pass, "B": None, "C": c_pass, "D": d_pass, "E": e_pass, "F": f_pass, "G": g_pass,
                     "H": h_pass}}
        log(f"  góc chặt {fam} ({round(time.time() - t0, 1)}s)")
    h2, h4 = holm(p2), holm(p4)
    out["holm"] = {"c2": h2, "c4": h4, "p_raw": {"c2": p2, "c4": p4}}
    for fam, v in out["families"].items():
        v["holm"] = {"c2": h2[fam], "c4": h4[fam]}
        v["crit"]["B"] = bool(h2[fam] <= alpha_holm and h4[fam] <= alpha_holm)
        v["pass"] = bool(v["gate_pass"] and all(v["crit"].values()))
    return out


def _pct(x, d=2) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x * 100:+.{d}f}%"


def _pu(x, d=1) -> str:
    """Phần trăm không dấu (MDD, tỷ lệ thắng, mức đầu tư)."""
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "—"
    return f"{x * 100:.{d}f}%"


def _num(x, d=2) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "∞" if x == float("inf") else "—"
    return f"{x:.{d}f}"


def _jsonable(o):
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items() if not str(k).startswith("_")}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return f if np.isfinite(f) else (None if np.isnan(f) else ("inf" if f > 0 else "-inf"))
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def _crit_mark(ok) -> str:
    return "✅" if ok else "❌"


_STRICT_NAMES = {
    "A": "KTC 3 cách (cụm tháng / khối 3 tháng di động / t cụm): cận dưới TC2 và TC4 > 0",
    "B": "Holm 4 họ: p một phía ≤ 2,5% cho TC2 và TC4 (p lớn nhất trong 3 cách)",
    "C": "Phí ×2 (1,0%/vòng): TC2, TC3, TC5, TC6 vẫn đạt",
    "D": "MDD phân vị 95% khi xếp ưu tiên NGẪU NHIÊN giữa lệnh cùng ngày ≤ 30%",
    "E": "Trừ beta × rổ đều cùng cửa sổ, trừ phí: TB > 0 và cận dưới KTC > 0",
    "F": "Alpha danh mục so KOSPI (năm hóa): cận dưới KTC khối 21 phiên > 0",
    "G": "Danh sách theo thời điểm (top K vốn hóa xấp xỉ): cổng gốc đạt ở mọi K",
    "H": "Cổng gốc đạt với CẢ HAI quy tắc gán kỳ trong mẫu (theo ngày tín hiệu — đăng ký; cách ly biên)",
}
_SK = "ABCDEFGH"


def report_md(res: dict, cov: dict, meta: dict, strict: Optional[dict] = None, pit: Optional[dict] = None) -> str:
    L = []
    a = L.append
    strict = strict or {"families": {}}
    pit = pit or {}
    a(f"# Backtest lướt sóng KCI — {meta['run_date']}")
    a("")
    a("> Tín hiệu nghiên cứu theo quy tắc, KHÔNG phải khuyến nghị đầu tư cá nhân. Họ đạt cổng chỉ được chạy THỬ NGHIỆM "
      "(paper trading 1–2 tháng, nhãn 'thử nghiệm') trước khi thành tín hiệu chính thức; có công tắc tự ngắt.")
    a("")
    a(f"Bộ quy tắc v{PROTOCOL['version']} — mã băm `{meta.get('rules_hash')}`, mã nguồn luật (swing.py) "
      f"`{meta.get('code_hash')}`. Sửa bất kỳ quy ước nào → đăng ký lại, chỉ chấm trên dữ liệu MỚI.")
    a("")
    a("> **Lần chạy này là THĂM DÒ.** Kỳ ngoài mẫu 2023 → nay đã được xem nhiều lần (chạy thử 40 mã, run1, hai kiểm toán, "
      "lần này) và đối chứng ngẫu nhiên từng được sửa sau khi thấy kết quả chạy thử. Không họ nào được thăng hạng chỉ nhờ "
      "số liệu dưới đây; cổng chính thức chỉ chấm trên dữ liệu paper trading từ nay.")
    a("")
    a("## Kết luận theo cổng ĐĂNG KÝ TRƯỚC (ngoài mẫu 2023-01-01 → mới nhất, tổ hợp chọn trong mẫu 2019–2022)")
    a("")
    a("| Họ | Tổ hợp chọn | Lệnh | TB/lệnh | KTC95 dưới | PF | Chênh đối chứng | KTC95 dưới | Năm dương | MDD | Cổng |")
    a("|---|---|---|---|---|---|---|---|---|---|---|")
    for fam, fr in res["families"].items():
        g = fr.get("gate")
        if not g:
            a(f"| {fam} | — | | | | | | | | | không có tổ hợp |")
            continue
        c = {x["id"]: x for x in g["criteria"]}
        a(f"| {fam} {fr['name']} | `{fr['chosen']}` | {c[1]['value']} | {_pct(c[2]['value'][0])} | "
          f"{_pct(c[2]['value'][1])} | {_num(c[3]['value'])} | {_pct(c[4]['value'][0])} | {_pct(c[4]['value'][1])} | "
          f"{', '.join(map(str, c[5]['value'])) or '—'} | {_pu(c[6]['value'], 1)} | "
          f"{'**ĐẠT**' if g['pass'] else 'không đạt'} |")
    a("")
    a("Tiêu chí (đăng ký trước, không sửa): (1) ≥ 80 lệnh đã đóng; (2) TB/lệnh sau phí 0,50%/vòng > 0 và cận dưới KTC 95% "
      "> 0; (3) profit factor ≥ 1,20; (4) TB/lệnh − TB đối chứng ngẫu nhiên ghép cặp > 0 và cận dưới KTC 95% > 0; "
      "(5) TB/lệnh > 0 ở ≥ 2 trong 3 năm 2023/2024/2025; (6) danh mục rủi ro đều (≤ 10 vị thế) MDD ≤ 30%. "
      "KTC: bootstrap theo cụm tháng tín hiệu, 5.000 lần.")
    a("")
    for fam, fr in res["families"].items():
        sa = fr.get("sel_alt") or {}
        g0 = bool((fr.get("gate") or {}).get("pass"))
        if sa and not sa.get("same") and bool((sa.get("gate") or {}).get("pass")) != g0:
            a(f"> ⚠️ {fam}: quy tắc '{sa['rule']}' chọn `{sa['chosen']}` (IS TB {_pct(sa.get('is_mean'), 3)}) thay vì "
              f"`{fr['chosen']}` và cổng gốc sẽ {'ĐẠT' if not g0 else 'KHÔNG ĐẠT'} — kết luận phụ thuộc quy ước gán kỳ "
              f"trong mẫu (chênh rất nhỏ), không đủ vững để thăng hạng.")
            a("")
    if strict["families"]:
        a("## Góc nhìn chặt (thông tin — KHÔNG thay cổng)")
        a("")
        a("| Họ | Cổng gốc | " + " | ".join(_SK) + " | Kết luận chặt |")
        a("|---|---|" + "---|" * len(_SK) + "---|")
        for fam, v in strict["families"].items():
            cr = v["crit"]
            a(f"| {fam} | {'ĐẠT' if v['gate_pass'] else 'không đạt'} | "
              + " | ".join(_crit_mark(cr[k]) for k in _SK)
              + f" | {'**ĐẠT**' if v['pass'] else 'không đạt'} |")
        a("")
        for k in _SK:
            nm = _STRICT_NAMES[k]
            if k == "D":
                nm = nm.replace("NGẪU NHIÊN", f"NGẪU NHIÊN ({strict.get('mdd_runs')} lần)")
            if k == "G" and strict.get("pit_k"):
                nm += f" (K = {', '.join(map(str, strict['pit_k']))})"
            a(f"- **{k}** {nm}.")
        a("")
        a("Kết luận chặt = cổng gốc ĐẠT và A–H đều ĐẠT. KTC khối di động giữ tự tương quan giữa các tháng; t cụm dùng sai "
          "số chuẩn bền theo cụm tháng, bậc tự do K−1. Phí ×2: đối chứng cũng chịu thêm phí nên TC4 không đổi.")
        a("")
    if pit:
        a("## Độ nhạy: danh sách theo thời điểm (giảm thiên lệch sống sót)")
        a("")
        a("Tại mỗi phiên chỉ cho mã thuộc top K vốn hóa XẤP XỈ tại phiên đó (vốn hóa hôm nay × giá điều chỉnh_t / giá cuối) "
          "trong các mã có dữ liệu — áp cho cả tín hiệu lẫn đối chứng ngẫu nhiên; chọn lại tổ hợp trong mẫu theo đúng quy tắc. "
          "Vẫn thiếu mã đã hủy niêm yết → đây là cận DƯỚI của thiên lệch sống sót.")
        a("")
        a("| K | Họ | Tổ hợp chọn | Lệnh | TB/lệnh | KTC dưới | PF | Chênh ĐC | KTC dưới | MDD | Cổng gốc | Tiêu chí trượt |")
        a("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for k in sorted(pit, reverse=True):
            for fam, x in pit[k].items():
                gt = x.get("gate") or {}
                fails = [str(c["id"]) for c in gt.get("criteria", []) if not c["pass"]]
                a(f"| {k} | {fam} | `{x.get('chosen')}` | {x.get('n')} | {_pct(x.get('mean'))} | "
                  f"{_pct((x.get('ci') or [None])[0])} | {_num(x.get('pf'))} | {_pct(x.get('diff_mean'))} | "
                  f"{_pct((x.get('diff_ci') or [None])[0])} | {_pu(x.get('mdd'), 1)} | "
                  f"{'ĐẠT' if gt.get('pass') else 'không đạt'} | {', '.join(fails) or '—'} |")
        a("")
    for fam, fr in res["families"].items():
        a(f"## {fam} — {fr['name']}")
        a("")
        g = fr.get("gate")
        if g:
            a("| # | Tiêu chí | Giá trị | Cần | Đạt |")
            a("|---|---|---|---|---|")
            for cr in g["criteria"]:
                v = cr["value"]
                if cr["id"] in (2, 4):
                    vs = f"{_pct(v[0])} (KTC dưới {_pct(v[1])})"
                elif cr["id"] == 3:
                    vs = _num(v)
                elif cr["id"] == 5:
                    vs = ", ".join(map(str, v)) or "—"
                elif cr["id"] == 6:
                    vs = _pu(v, 1)
                else:
                    vs = str(v)
                a(f"| {cr['id']} | {cr['name']} | {vs} | {cr['need']} | {_crit_mark(cr['pass'])} |")
            a("")
            best = next(c for c in fr["combos"] if c["id"] == fr["chosen"])
            o, i = best["oos"], fr.get("is_full", {})
            a(f"Ngoài mẫu: thắng {_pu(o.get('win'), 1)}, TB thắng {_pct(o.get('avg_win'))}, TB thua "
              f"{_pct(o.get('avg_loss'))}, R TB {_num(o.get('avg_r'))}, giữ TB {_num(o.get('hold'), 1)} phiên; "
              f"đối chứng ngẫu nhiên TB {_pct(o.get('base_mean'))}; đối chứng B (cùng thời gian giữ) TB "
              f"{_pct(o.get('base_b_mean'))}, chênh {_pct(o.get('diff_b_mean'))} (KTC {_pct((o.get('diff_b_ci') or [None])[0])}"
              f" → {_pct((o.get('diff_b_ci') or [None, None])[1])}).")
            po = best["oos_port"]
            ew = fr.get("oos_port_ew") or {}
            om = po.get("open_marked") or 0
            om_s = f" (gồm {om} lệnh còn mở định giá theo đóng cửa)" if om else ""
            a(f"Danh mục ngoài mẫu: CAGR {_pct(po.get('cagr'), 1)}, MDD {_pu(po.get('mdd'), 1)}, mức đầu tư TB "
              f"{_pu(po.get('exposure'), 0)}, nhận {po.get('taken')}/{po.get('total')} lệnh{om_s}"
              f". Tham khảo (không thuộc cổng) nếu mỗi vị thế 10% vốn: CAGR {_pct(ew.get('cagr'), 1)}, MDD "
              f"{_pu(ew.get('mdd'), 1)}, mức đầu tư TB {_pu(ew.get('exposure'), 0)}.")
            a(f"Lý do thoát (ngoài mẫu): {', '.join(f'{k} {v}' for k, v in (o.get('reasons') or {}).items())}. "
              f"Lệnh bỏ do nhảy giá bẩn giữa lệnh (cả kỳ): {best.get('dropped', 0)}.")
            a(f"Trong mẫu (tổ hợp chọn, gán kỳ theo ngày tín hiệu; {best.get('is_embargoed', 0)} lệnh thoát sau 2022): "
              f"{i.get('n')} lệnh, TB {_pct(i.get('mean'))} (KTC {_pct((i.get('ci') or [None])[0])}"
              f" → {_pct((i.get('ci') or [None, None])[1])}), PF {_num(i.get('pf'))}, chênh đối chứng "
              f"{_pct(i.get('diff_mean'))}; danh mục MDD {_pu(fr.get('is_port', {}).get('mdd'), 1)}.")
            sv = strict["families"].get(fam)
            if sv:
                c2, c4 = sv["ci3"]["c2"], sv["ci3"]["c4"]
                a("")
                a(f"Góc nhìn chặt — kết luận chặt **{'ĐẠT' if sv['pass'] else 'không đạt'}** "
                  f"(trượt: {', '.join(k for k in _SK if not sv['crit'][k]) or 'không'}):")
                a("")
                a(f"- A. TC2 cận dưới: cụm tháng {_pct(c2['month'][0])}, khối {MBB_L} tháng {_pct(c2['mbb']['ci'][0])}, "
                  f"t cụm (K={c2['crt']['K']}) {_pct(c2['crt']['ci'][0])}; TC4 cận dưới: cụm tháng {_pct(c4['month'][0])}, "
                  f"khối {MBB_L} tháng {_pct(c4['mbb']['ci'][0])}, t cụm {_pct(c4['crt']['ci'][0])}.")
                a(f"- B. p Holm (4 họ, một phía): TC2 {_num(sv['holm']['c2'], 4)}, TC4 {_num(sv['holm']['c4'], 4)} "
                  f"(ngưỡng {_num(strict.get('alpha_holm'), 3)}).")
                c2x = sv["cost2"]
                a(f"- C. Phí ×2: TB {_pct(c2x['mean'])} (KTC dưới {_pct(c2x['ci'][0])}), PF {_num(c2x['pf'])}, năm dương "
                  f"{', '.join(map(str, c2x['pos_years'])) or '—'}, MDD {_pu(c2x['mdd'], 1)}.")
                mq = sv["mdd_order"]
                a(f"- D. MDD khi xếp ưu tiên ngẫu nhiên: trung vị {_pu(mq['median'], 1)}, khoảng 5–95% "
                  f"{_pu(mq['p05'], 1)}–{_pu(mq['p95'], 1)}, P(MDD > 30%) {_pu(mq['p_gt'], 0)}.")
                ba = sv.get("beta_adj") or {}
                a(f"- E. Beta lệnh so rổ đều {_num(ba.get('beta'))}, rổ đều cùng cửa sổ TB {_pct(ba.get('ew_mean'))}; "
                  f"lợi suất − beta × rổ − phí {_pct(ba.get('mean'))} (KTC {_pct((ba.get('ci') or [None])[0])} → "
                  f"{_pct((ba.get('ci') or [None, None])[1])}).")
                al = sv.get("alpha") or {}
                a(f"- F. Alpha danh mục so KOSPI {_pct(al.get('alpha'), 1)}/năm (KTC {_pct((al.get('ci') or [None])[0], 1)}"
                  f" → {_pct((al.get('ci') or [None, None])[1], 1)}), beta {_num(al.get('beta'))}.")
                a("- G. " + ("; ".join(f"top {k}: chọn `{v['chosen']}`, cổng {'ĐẠT' if v['pass'] else 'không đạt'}"
                                       f"{' (trượt ' + ', '.join(map(str, v['fail'])) + ')' if v['fail'] else ''}"
                                       for k, v in sorted(sv["pit"].items(), reverse=True)) or "không chạy") + ".")
                sa = sv.get("sel_alt") or {}
                a(f"- H. Quy tắc gán kỳ '{sa.get('rule')}': chọn `{sa.get('chosen')}`, cổng gốc "
                  f"{'ĐẠT' if sa.get('pass') else 'không đạt'}.")
                tt = sv.get("trim_top") or {}
                a(f"- Thông tin: TB/lệnh khi bỏ 10 lệnh tốt nhất {_pct(tt.get(10))}, bỏ 20 lệnh {_pct(tt.get(20))}.")
            a("")
            a("Theo năm (tổ hợp chọn; 2019–2022 trong mẫu, từ 2023 ngoài mẫu):")
            a("")
            a("| Năm | Lệnh | TB/lệnh | Thắng | PF |")
            a("|---|---|---|---|---|")
            ys = {**(i.get("years") or {}), **(o.get("years") or {})}
            for y in sorted(ys):
                v = ys[y]
                a(f"| {y}{' (dở)' if y == meta['run_year'] else ''} | {v['n']} | {_pct(v['mean'])} | "
                  f"{_pu(v['win'], 0)} | {_num(v['pf'])} |")
            a("")
        a("Mọi tổ hợp (trong mẫu để CHỌN; các cột ngoài mẫu KHÔNG dùng để chọn — chỉ xem độ bền, chọn theo đó là dò dữ liệu):")
        a("")
        a("| Tổ hợp | Chọn được | IS lệnh | IS TB | OOS lệnh (không dùng để chọn) | OOS TB | OOS KTC dưới | OOS PF | "
          "Chênh ĐC | Chênh KTC dưới | OOS MDD |")
        a("|---|---|---|---|---|---|---|---|---|---|---|")
        for c in fr["combos"]:
            o = c["oos"]
            mark = " ⭐" if c["id"] == fr.get("chosen") else ""
            a(f"| `{c['id']}`{mark} | {'có' if c['select'] else 'không'} | {c['is']['n']} | {_pct(c['is'].get('mean'))} | "
              f"{o['n']} | {_pct(o.get('mean'))} | {_pct((o.get('ci') or [None])[0])} | {_num(o.get('pf'))} | "
              f"{_pct(o.get('diff_mean'))} | {_pct((o.get('diff_ci') or [None])[0])} | {_pu(c['oos_port'].get('mdd'), 1)} |")
        a("")
    a("## Dữ liệu")
    a("")
    a(f"- Danh sách: top {cov['universe_n']} vốn hóa ngày {cov['universe_asof']} (đã loại {cov['excluded']} mã ưu đãi/"
      f"SPAC/REIT trong {meta.get('n_raw')} mã ≥ 1.500 tỷ KRW); tải được {cov['fetched']}, dùng được {cov['usable']}; "
      f"thiếu: {', '.join(cov['missing']) or 'không'}.")
    a(f"- Nến: {cov['bars_total']:,} phiên; sớm nhất {cov['first_date_min']}, trung vị ngày đầu {cov['first_date_median']},"
      f" mới nhất {cov['last_date']} ({cov['stale_last']} mã dừng trước phiên mới nhất). {cov['listed_after_2019']} mã niêm "
      f"yết sau 10/2018, {cov['listed_after_2023']} mã sau 10/2022 (ít/không có lệnh trong mẫu).")
    a(f"- Nhảy giá > ±{S.JUMP * 100:.1f}%/phiên (vượt biên độ — giá chưa điều chỉnh/niêm yết lại): {cov['tickers_with_jumps']} mã, "
      f"{cov['jump_bars']} phiên → mã đó không phát tín hiệu 252 phiên sau, lệnh vắt qua bị bỏ. Theo năm: "
      f"{', '.join(f'{y}: {n}' for y, n in (cov.get('jumps_by_year') or {}).items()) or '—'}.")
    nx = cov.get("nxt_suspects") or []
    a(f"- Nghi giá đóng cửa Naver gồm phiên NXT (từ {S.NXT_START}): {len(nx)} phiên vượt ±{S.JUMP * 100:.1f}% nhưng < ±40%"
      f"{': ' + ', '.join(f'{c} {d} {r * 100:+.1f}%' for c, d, r in nx[:12]) if nx else ''}. CHƯA xác minh với giá KRX "
      f"chính thức — xử lý thận trọng: coi là dữ liệu bẩn; mốc nến đã đóng dời sang {S.CLOSE_HHMM[0]}:{S.CLOSE_HHMM[1]:02d} KST.")
    a(f"- Khối lượng nghi chia tách/gộp chưa điều chỉnh (sau ngừng GD, trung vị KL đổi ≥ {S.VOL_STEP:g} lần): "
      f"{cov.get('vol_dirty_tickers', 0)} mã, {cov.get('vol_dirty_bars', 0)} phiên — điều kiện khối lượng S1/S2 không dùng.")
    a(f"- KOSPI {meta['kospi_first']} → {meta['kospi_last']}; thời gian chạy: tải {meta['t_load']}s, tính {meta['t_run']}s.")
    for nm, key in (("KOSPI", "bench_kospi"), ("KOSDAQ", "bench_kosdaq")):
        for per in ("is", "oos"):
            bm = (meta.get(key) or {}).get(per) or {}
            if bm:
                pk = (f", đỉnh {bm['peak']:,.2f} ngày {bm['peak_date']}, cuối {bm['last']:,.2f}"
                      if bm.get("peak") is not None else "")
                a(f"- Bối cảnh {nm} {'trong' if per == 'is' else 'ngoài'} mẫu ({bm['from']} → {bm['to']}): mua & giữ "
                  f"{_pct(bm['ret'], 1)}, CAGR {_pct(bm['cagr'], 1)}, MDD {_pu(bm['mdd'], 1)}{pk}.")
    rn = meta.get("regime_now") or {}
    if rn:
        off = "" if rn["on"] else f" (lần cuối bật {rn.get('last_on')})"
        a(f"- Lọc thị trường phiên cuối ({rn['date']}): KOSPI {rn['close']:,.2f} {'>' if rn['on'] else '≤'} MA50 "
          f"{rn['ma50']:,.2f} → {'BẬT' if rn['on'] else 'TẮT — mọi tổ hợp có lọc thị trường hiện không phát tín hiệu'}"
          f"{off}.")
    a("")
    a("## Bộ quy tắc đóng băng (v2)")
    a("")
    a(f"- Mã băm `{meta.get('rules_hash')}` (PROTOCOL trong backtest_swing.py), mã nguồn luật `{meta.get('code_hash')}`.")
    for k in ("ci", "baseline", "entry", "exit", "universe", "portfolio", "selection", "is_embargo"):
        a(f"- {k}: {PROTOCOL[k]}.")
    a("- Đổi so với v1 (run1): thoát theo MA bán giá mở cửa phiên sau (trước: giá đóng cửa vừa kích hoạt); hết thời gian "
      "vẫn bán giá đóng cửa và được ưu tiên nếu trùng phiên; khối lượng bẩn sau chia tách/gộp bị loại khỏi điều kiện KL; "
      "lệnh bỏ do nhảy bẩn vẫn chặn tín hiệu mới; lệnh còn mở được định giá trong danh mục; mốc nến đã đóng 20:10 KST. "
      "Cổng, lưới tổ hợp, quy tắc chọn (gán kỳ theo ngày tín hiệu), cỡ vị thế, đối chứng: giữ nguyên; cách ly biên chỉ "
      "báo cáo độ nhạy (H).")
    a("")
    a("## Giới hạn đã biết")
    a("")
    a("- **Thiên lệch sống sót**: danh sách là top 500 vốn hóa HÔM NAY — mã đã hủy niêm yết/teo nhỏ không có mặt, mã nay lớn "
      "được chọn vì đã tăng. Lợi suất tuyệt đối bị thổi phồng; đối chứng ngẫu nhiên cùng danh sách trừ bớt phần này "
      "(tiêu chí 4) nhưng không loại hết (thiên lệch cộng hưởng với động lượng). Độ nhạy top K theo thời điểm ở trên chỉ "
      "là cận dưới; cách sửa đúng: vốn hóa lịch sử KRX gồm cả mã đã hủy niêm yết.")
    a("- **Kỳ ngoài mẫu đã bị xem nhiều lần** và đối chứng ngẫu nhiên đã đổi sau khi thấy kết quả chạy thử 40 mã → mọi "
      "lần chạy lại trên 2023–2026 chỉ là thăm dò. Paper trading 1–2 tháng KHÔNG đủ sức mạnh thống kê (chỉ kiểm tra vận "
      "hành: dữ liệu, khớp lệnh, trượt giá); công tắc ngắt cần ngưỡng định lượng.")
    a("- Tiêu chí 6 nhạy với cỡ vị thế (rủi ro 0,5%/lệnh; lệnh không dừng lỗ dùng rủi ro danh nghĩa 8% trong khi lỗ thực "
      "tế lớn hơn) và thứ tự ưu tiên cùng ngày — xem D ở góc nhìn chặt. Không chỉnh cỡ vị thế để qua cổng.")
    a("- Giá Naver đã điều chỉnh chia tách; không tính cổ tức (thiên về thận trọng với lệnh giữ qua ngày chốt).")
    a("- Khớp lệnh: mở cửa phiên sau, không giới hạn thanh khoản/khối lượng; phí 0,50%/vòng cố định; dừng lỗ khớp đúng giá "
      "dừng (không trượt thêm); phiên khóa trần không mua, khóa sàn không bán được.")
    a("- Lọc thị trường dùng KOSPI cho cả mã KOSDAQ. Không có dữ liệu cảnh báo/ngừng giao dịch lịch sử ngoài nến.")
    a("- Chọn tổ hợp trên 2019–2022 (gồm 2020 biến động mạnh); một lần chia, không cuộn nhiều cửa sổ.")
    a("- S1: lưới đủ là 16 tổ hợp > trần 12 → 4 tổ hợp (k=2,0, lọc tắt) chỉ báo cáo, không được chọn.")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Backtest lướt sóng KCI")
    ap.add_argument("--out", required=True)
    ap.add_argument("--refresh", action="store_true", help="tải lại danh sách + nến (bỏ cache)")
    ap.add_argument("--limit", type=int, default=0, help="chỉ dùng N mã đầu (chạy thử)")
    ap.add_argument("--reps", type=int, default=REPS)
    ap.add_argument("--boot", type=int, default=GATE["boot_n"])
    ap.add_argument("--pit", default=",".join(map(str, PIT_K)), help="độ nhạy top K theo thời điểm, vd. 400,300 ('' = bỏ)")
    ap.add_argument("--mdd-runs", type=int, default=MDD_RUNS, help="số lần xếp ưu tiên ngẫu nhiên (góc nhìn chặt D)")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    t0 = time.time()
    uni = load_universe(refresh=a.refresh)
    codes = [r["ticker"] for r in uni["rows"]]
    if a.limit:
        codes = codes[: a.limit]

    def prog(i, n):
        if i % 50 == 0 or i == n:
            print(f"  tải nến {i}/{n}", flush=True)

    raw = load_raw(codes + ["KOSPI", "KOSDAQ"], refresh=a.refresh, progress=prog)
    now = GD.now_kst()
    bars = prepare(raw, now)
    kospi = bars.pop("KOSPI")
    kosdaq = bars.pop("KOSDAQ", None)
    raw_st = {c: raw.get(c) for c in codes}
    mkt = S.market_info(kospi)
    stocks = {c: S.Stock(c, b, mkt) for c, b in bars.items() if len(b["date"]) >= S.WARMUP + 2}
    t_load = round(time.time() - t0, 1)
    cov = coverage(uni, raw_st, {c: bars[c] for c in codes if c in bars}, stocks)
    print(f"Dữ liệu: {cov['usable']} mã dùng được, {cov['bars_total']:,} phiên, {t_load}s", flush=True)
    t1 = time.time()
    res = run_all(stocks, kospi, reps=a.reps, B=a.boot)
    pit = {}
    ks = [int(x) for x in str(a.pit).split(",") if x.strip()]
    if ks:
        ranks = pit_ranks(stocks, uni["rows"], kospi["date"])
        for k in ks:
            print(f"Độ nhạy: danh sách theo thời điểm top {k}", flush=True)
            pit[k] = pit_summary(run_all(restrict(stocks, ranks, k), kospi, reps=a.reps, B=a.boot,
                                         log=lambda m: print("  " + m, flush=True) if " xong " in m else None))
    print("Góc nhìn chặt", flush=True)
    strict = strict_view(res, stocks, kospi, pit=pit, B=a.boot, mdd_runs=a.mdd_runs,
                         log=lambda m: print(m, flush=True))
    t_run = round(time.time() - t1, 1)
    meta = {"run_date": now.strftime("%Y-%m-%d %H:%M KST"), "run_year": now.year, "n_raw": uni.get("n_raw"),
            "kospi_first": int(kospi["date"][0]), "kospi_last": int(kospi["date"][-1]),
            "kosdaq_last": int(kosdaq["date"][-1]) if kosdaq else None, "t_load": t_load, "t_run": t_run,
            "bench_kospi": {"is": bench(kospi, IS_START, IS_END), "oos": bench(kospi, OOS_START)},
            "bench_kosdaq": {"is": bench(kosdaq, IS_START, IS_END), "oos": bench(kosdaq, OOS_START)} if kosdaq else {},
            "regime_now": regime_now(kospi), "rules_hash": rules_hash(), "code_hash": code_hash(), "protocol": PROTOCOL,
            "gate": GATE, "port": PORT, "is": [IS_START, IS_END], "oos_start": OOS_START, "reps": a.reps,
            "limit": a.limit, "pit_k": ks, "mdd_runs": a.mdd_runs}
    md = report_md(res, cov, meta, strict=strict, pit=pit)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    with open(os.path.join(a.out, "result.json"), "w", encoding="utf-8") as f:
        json.dump(_jsonable({"meta": meta, "coverage": cov, "families": {
            k: {**v, "oos_curve": v.get("oos_curve")} for k, v in res["families"].items()},
            "strict": strict, "pit": pit}), f, ensure_ascii=False, indent=1)
    trades_out = {}
    for fam, fr in res["families"].items():
        best = next((c for c in fr["combos"] if c["id"] == fr.get("chosen")), None)
        if best:
            trades_out[fam] = [{k: v for k, v in t.items() if k not in ("stop", "target") or v is not None}
                               for t in best["_trades"]]
    with open(os.path.join(a.out, "trades_chosen.json"), "w", encoding="utf-8") as f:
        json.dump(_jsonable(trades_out), f, ensure_ascii=False)
    print(md)
    print(f"\nTổng thời gian: {round(time.time() - t0, 1)}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
