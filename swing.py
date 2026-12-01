"""
KCI Swing — luật tín hiệu lướt sóng (giữ 1–6 tuần) + mô phỏng lệnh. DÙNG CHUNG cho backtest (backtest_swing.py) và tín
hiệu hằng ngày (live_signal / live_s3): một luật, một đoạn mã — số trong backtest là số của đúng luật sẽ chạy thật.

4 họ chiến lược, luật cố định, tham số lưới nhỏ (GRID):
  S1 Breakout (Minervini)    : Trend Template + đóng cửa vượt đỉnh đóng cửa N phiên + khối lượng ≥ k × TB 50 phiên;
                               dừng lỗ = giá mua − m × ATR20 (tối đa −8%); chốt 2R; sau +1R thoát khi đóng cửa < MA10; 30 phiên
  S2 Pullback trong xu hướng : Trend Template; đỉnh 10 phiên trong 15 phiên gần nhất rồi điều chỉnh về sát MA20/MA50 (±2%)
                               với khối lượng thấp; kích hoạt khi đóng cửa > đỉnh phiên trước; dừng lỗ = đáy điều chỉnh
                               − 0,5 ATR; chốt 2R/3R; 20 phiên
  S3 Xoay vòng sức mạnh      : phiên đầu mỗi tuần xếp hạng lợi suất 6 tháng bỏ tháng gần nhất (hoặc 3 tháng), cần giá >
                               MA200; giữ top N 4 tuần (20 phiên) hoặc tới khi đóng cửa < MA50
  S4 Hồi quy ngắn hạn        : giá > MA200, RSI(2) < 10 (hoặc < 5); thoát khi đóng cửa > MA5 hoặc sau 7 phiên; dừng lỗ −8%
                               (hoặc không)
  Mọi họ có lựa chọn lọc thị trường: KOSPI đóng cửa > MA50 của nó (phiên tín hiệu).

Quy ước KHÔNG NHÌN TRƯỚC: chỉ báo tại t chỉ dùng nến ≤ t; tín hiệu lúc đóng cửa t; mua giá mở cửa t+1; dừng lỗ/chốt lời
kiểm trong phiên từ t+1 — một nến chạm cả hai → tính DỪNG LỖ (bi quan); mở cửa vượt qua dừng lỗ → khớp giá mở cửa;
thoát theo thời gian lúc đóng cửa (biết trước); thoát theo đường MA (chỉ biết SAU khi đóng cửa) → bán giá MỞ CỬA phiên
giao dịch kế tiếp; chi phí 0,50%/vòng (phí + thuế bán + trượt giá, thận trọng).
Phiên khóa trần (mở = cao = thấp = đóng, +30%) không mua được; phiên khóa sàn không bán được; phiên ngừng giao dịch bỏ qua.
Nến nhảy > ±30% so với phiên trước (vượt biên độ — giá chưa điều chỉnh / niêm yết lại) → mã bị coi là dữ liệu bẩn 252 phiên;
lệnh đang giữ gặp nhảy bẩn → bỏ khỏi thống kê ('dropped') nhưng vẫn chặn tín hiệu mới tới phiên đó.
Khối lượng Naver KHÔNG điều chỉnh chia tách/gộp (giá thì có): sau ngừng giao dịch mà trung vị KL đổi ≥ 2,5 lần → KL bẩn
50 phiên, điều kiện khối lượng (S1, S2) không được dùng.

Đây là TÍN HIỆU NGHIÊN CỨU theo quy tắc, không phải khuyến nghị đầu tư cá nhân.
"""
from __future__ import annotations

import copy as _copy
import datetime as _dt
from array import array
from typing import Optional

import numpy as np

import guard as GD

COST_RT = 0.005            # chi phí một vòng mua–bán (phí + thuế bán ~0,18–0,20% + trượt giá), trừ vào lợi suất mỗi lệnh
STOP_CAP = 0.08            # S1: dừng lỗ không xa hơn −8% giá mua
NOMINAL_RISK = 0.08        # lệnh KHÔNG có dừng lỗ cứng (S3, S4 'không stop'): rủi ro danh nghĩa để tính R và cỡ vị thế
WARMUP = 252               # cần ≥ 252 phiên (đỉnh/đáy 52 tuần) trước khi một phiên được xét tín hiệu
LIMIT = 0.30               # biên độ giá ngày KOSPI/KOSDAQ
JUMP = 0.35                # nhảy giá vượt biên độ → dữ liệu bẩn. 0,35 (không phải 0,305) theo quyết định của chủ app
                           # 01/12/2026: từ 09/2026 phiên tăng trần thật lên tới +33% so với đóng cửa Naver (giá tham
                           # chiếu KRX lệch đóng cửa Naver, nghi do gộp NXT); dữ liệu 12/2016–08/2026 không có phiên
                           # nào trong khoảng (30,5%; 35%] nên kết quả backtest trước 09/2026 không đổi.
LOCK_TOL = 0.295           # phiên khóa trần/sàn: biến động ≥ 29,5% và mở = cao = thấp = đóng
# Sau giờ này (KST) nến hôm nay coi là đã đóng. 20:10 chứ không phải 15:40: nghi nến Naver từ 2025 gồm cả phiên ngoài giờ
# Nextrade (NXT, tới 20:00) — chưa xác minh; chờ tới sau 20:00 an toàn cho cả hai trường hợp vì lệnh mua ở mở cửa phiên sau.
CLOSE_HHMM = (20, 10)
NXT_START = 20250304       # ngày Nextrade bắt đầu — chỉ dùng cho chẩn đoán dữ liệu
VOL_STEP = 2.5             # sau ngừng GD: trung vị KL sau / trước ≥ 2,5 (hoặc ≤ 1/2,5) → nghi chia tách/gộp, KL chưa điều chỉnh
VOL_DIRTY_N = 50           # số phiên KL bẩn sau sự kiện (= cửa sổ TB khối lượng 50 phiên)
STATUS_TRIAL = "thử nghiệm"

FAMILIES = {
    "S1": "Breakout (Minervini)",
    "S2": "Pullback trong xu hướng tăng",
    "S3": "Xoay vòng sức mạnh tương đối",
    "S4": "Hồi quy ngắn hạn trong xu hướng tăng",
}


# ---------------------------------------------------------------------------- lưới tham số (đăng ký trước)
def _grid() -> dict:
    g = {"S1": [], "S2": [], "S3": [], "S4": []}
    # S1 đủ 4 chiều là 16 tổ hợp > trần 12 → 12 tổ hợp ĐƯỢC CHỌN (lọc thị trường bật: đủ N×k×m; tắt: k=1,5 chuẩn
    # Minervini/O'Neil), 4 tổ hợp còn lại (k=2,0, lọc tắt) chỉ để báo cáo độ bền, không được chọn.
    for reg in (True, False):
        for n in (20, 50):
            for k in (1.5, 2.0):
                for m in (1.5, 2.5):
                    g["S1"].append({"n": n, "k": k, "m": m, "regime": reg, "select": reg or k == 1.5})
    for reg in (True, False):
        for ma in (20, 50):
            for tgt in (2.0, 3.0):
                g["S2"].append({"ma": ma, "tgt": tgt, "regime": reg, "select": True})
        for look in ("6-1", "3"):
            for top in (10, 20):
                g["S3"].append({"look": look, "top": top, "regime": reg, "select": True})
        for rsi in (10, 5):
            for stop in (True, False):
                g["S4"].append({"rsi": rsi, "stop": stop, "regime": reg, "select": True})
    return g


GRID = _grid()


def combo_id(family: str, p: dict) -> str:
    r = "r1" if p.get("regime") else "r0"
    if family == "S1":
        return f"S1:n{p['n']}-k{p['k']}-m{p['m']}-{r}"
    if family == "S2":
        return f"S2:ma{p['ma']}-t{p['tgt']:g}R-{r}"
    if family == "S3":
        return f"S3:{p['look']}m-top{p['top']}-{r}"
    return f"S4:rsi{p['rsi']}-{'stop8' if p['stop'] else 'nostop'}-{r}"


# ---------------------------------------------------------------------------- nến
def to_bars(d: dict) -> dict:
    """Nến Naver (growth.fetch_daily) → mảng numpy, sắp theo ngày, bỏ ngày trùng. Giá mở/cao/thấp = 0 (ngừng giao dịch,
    dữ liệu cũ) → lấy giá đóng cửa; cao/thấp được nới để chứa mở/đóng. Rỗng → {}."""
    if not d or not d.get("close"):
        return {}
    date = np.array([int(x) for x in d["date"]], dtype=np.int64)
    c = np.asarray(d["close"], dtype=float)
    o = np.asarray(d.get("open") or d["close"], dtype=float)
    h = np.asarray(d.get("high") or d["close"], dtype=float)
    lo = np.asarray(d.get("low") or d["close"], dtype=float)
    v = np.asarray(d.get("volume") or [0.0] * len(c), dtype=float)
    keep = c > 0
    date, o, h, lo, c, v = date[keep], o[keep], h[keep], lo[keep], c[keep], v[keep]
    order = np.argsort(date, kind="stable")
    date, o, h, lo, c, v = date[order], o[order], h[order], lo[order], c[order], v[order]
    uniq = np.ones(len(date), bool)
    uniq[1:] = date[1:] != date[:-1]
    date, o, h, lo, c, v = date[uniq], o[uniq], h[uniq], lo[uniq], c[uniq], v[uniq]
    o = np.where(o > 0, o, c)
    h = np.where(h > 0, h, c)
    lo = np.where(lo > 0, lo, c)
    h = np.maximum(h, np.maximum(o, c))
    lo = np.minimum(lo, np.minimum(o, c))
    return {"date": date, "open": o, "high": h, "low": lo, "close": c, "volume": np.maximum(v, 0.0)}


def complete_bars(bars: dict, now: Optional[_dt.datetime] = None) -> dict:
    """Bỏ nến HÔM NAY khi phiên chưa đóng (trước CLOSE_HHMM = 20:10 KST, sau phiên NXT) — tín hiệu chỉ tính trên nến đã
    đóng."""
    if not bars or not len(bars.get("date", [])):
        return bars
    now = now or GD.now_kst()
    today = int(now.strftime("%Y%m%d"))
    closed = (now.hour, now.minute) >= CLOSE_HHMM
    keep = bars["date"] < today if not closed else bars["date"] <= today
    if keep.all():
        return bars
    return {k: v[keep] for k, v in bars.items()}


def slice_bars(bars: dict, end: int) -> dict:
    """Nến [0, end) — dùng để chứng minh không nhìn trước."""
    return {k: v[:end] for k, v in bars.items()}


# ---------------------------------------------------------------------------- chỉ báo (chỉ dùng nến ≤ t)
def _sma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        cs = np.concatenate(([0.0], np.cumsum(x, dtype=float)))
        out[n - 1:] = (cs[n:] - cs[:-n]) / n
    return out


def _shift(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if k < len(x):
        out[k:] = x[:len(x) - k]
    return out


def _roll(x: np.ndarray, n: int, fn) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = fn(np.lib.stride_tricks.sliding_window_view(x, n), axis=1)
    return out


def _rsi_wilder(c: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    d = np.diff(c)
    up, dn = np.maximum(d, 0.0), np.maximum(-d, 0.0)
    au, ad = float(up[:n].mean()), float(dn[:n].mean())
    for i in range(n, len(c)):
        if i > n:
            au = (au * (n - 1) + up[i - 1]) / n
            ad = (ad * (n - 1) + dn[i - 1]) / n
        out[i] = 100.0 if ad == 0 else 100.0 - 100.0 / (1.0 + au / ad)
    return out


SWING_WIN = 15             # S2: tìm đỉnh đóng cửa trong 15 phiên trước t


def _swing_high_vec(c: np.ndarray) -> np.ndarray:
    """H[t] = chỉ số phiên có đóng cửa CAO NHẤT trong [t−15, t−1] (lấy phiên gần nhất nếu bằng nhau); −1 nếu thiếu."""
    n, W = len(c), SWING_WIN
    H = np.full(n, -1, dtype=np.int64)
    if n > W:
        win = np.lib.stride_tricks.sliding_window_view(c, W)[: n - W]
        rev = np.argmax(win[:, ::-1], axis=1)
        H[W:] = np.arange(W, n) - 1 - rev
    return H


def swing_high_at(c, t: int) -> int:
    """Bản vô hướng của _swing_high_vec (dùng trong kế hoạch thoát lệnh — cả lệnh ngẫu nhiên đối chứng)."""
    if t < SWING_WIN:
        return -1
    best, bi = -np.inf, -1
    for j in range(t - SWING_WIN, t):
        if c[j] >= best:
            best, bi = c[j], j
    return bi


def _vol_dirty(v: np.ndarray) -> np.ndarray:
    """KL bẩn tại t (chỉ dùng nến ≤ t): trong VOL_DIRTY_N phiên sau một đợt ngừng giao dịch (≥ 1 phiên KL 0), trung vị KL
    các phiên đã giao dịch từ lúc mở lại tới t so với trung vị 40 phiên trước ngừng ≥ VOL_STEP hoặc ≤ 1/VOL_STEP —
    dấu hiệu chia tách / gộp / cổ phiếu thưởng mà KL Naver chưa điều chỉnh (TB 50 phiên lẫn hai đơn vị cổ phiếu)."""
    n = len(v)
    out = np.zeros(n, bool)
    trade = v > 0
    if n < 2:
        return out
    for i in np.flatnonzero(trade[1:] & ~trade[:-1]) + 1:      # phiên giao dịch đầu tiên sau ngừng
        z = i - 1
        while z >= 0 and not trade[z]:
            z -= 1
        pre = v[max(0, z - 39): z + 1]
        pre = pre[pre > 0]
        if len(pre) < 10:
            continue
        mpre = float(np.median(pre))
        for t in range(i, min(n, i + VOL_DIRTY_N + 1)):
            post = v[i: t + 1]
            post = post[post > 0]
            r = float(np.median(post)) / mpre
            if r >= VOL_STEP or r <= 1.0 / VOL_STEP:
                out[t] = True
    return out


def compute_indicators(b: dict) -> dict:
    c, h, lo, v, o = b["close"], b["high"], b["low"], b["volume"], b["open"]
    n = len(c)
    I = {"close": c}
    for k in (5, 10, 20, 50, 150, 200):
        I[f"ma{k}"] = _sma(c, k)
    I["ma200_l20"] = _shift(I["ma200"], 20)
    I["hi252"] = _roll(h, 252, np.max)
    I["lo252"] = _roll(lo, 252, np.min)
    pc = _shift(c, 1)
    tr = np.where(np.isnan(pc), h - lo, np.maximum(h - lo, np.maximum(np.abs(h - pc), np.abs(lo - pc))))
    I["atr20"] = _sma(tr, 20)
    I["vol50"] = _sma(v, 50)
    I["vol50p"] = _shift(I["vol50"], 1)                    # TB 50 phiên TRƯỚC t (không tính phiên tín hiệu)
    I["hc20p"] = _shift(_roll(c, 20, np.max), 1)           # đỉnh đóng cửa 20 / 50 phiên trước t
    I["hc50p"] = _shift(_roll(c, 50, np.max), 1)
    I["hc10"] = _roll(c, 10, np.max)                       # đỉnh đóng cửa 10 phiên (gồm t)
    I["rsi2"] = _rsi_wilder(c, 2)
    with np.errstate(divide="ignore", invalid="ignore"):
        I["mom_6-1"] = _shift(c, 21) / _shift(c, 126) - 1.0
        I["mom_3"] = c / _shift(c, 63) - 1.0
        I["ret126"] = c / _shift(c, 126) - 1.0
        jump = np.zeros(n, bool)
        jump[1:] = (np.abs(c[1:] / c[:-1] - 1.0) > JUMP) | (np.abs(o[1:] / c[:-1] - 1.0) > JUMP)
        flat = (o == h) & (h == lo) & (lo == c)
        chg = np.zeros(n)
        chg[1:] = c[1:] / c[:-1] - 1.0
    I["jump"] = jump
    I["lock_up"] = flat & (chg >= LOCK_TOL)
    I["lock_dn"] = flat & (chg <= -LOCK_TOL)
    jc = np.concatenate(([0], np.cumsum(jump)))
    idx = np.arange(n)
    jumps_252 = jc[idx + 1] - jc[np.maximum(idx + 1 - WARMUP, 0)]
    I["valid"] = (idx >= WARMUP - 1) & (jumps_252 == 0)     # đủ lịch sử + 252 phiên gần nhất không có nhảy giá bẩn
    I["tradable"] = v > 0
    I["vol_dirty"] = _vol_dirty(v)
    with np.errstate(invalid="ignore"):
        I["tt"] = ((c > I["ma50"]) & (I["ma50"] > I["ma150"]) & (I["ma150"] > I["ma200"])
                   & (I["ma200"] > I["ma200_l20"]) & (c >= 0.75 * I["hi252"]) & (c >= 1.30 * I["lo252"]))
    I["swing_h"] = _swing_high_vec(c)
    return I


# ---------------------------------------------------------------------------- thị trường (KOSPI)
def market_info(index_bars: dict) -> dict:
    """Lọc thị trường (đóng cửa > MA50) + phiên đầu tuần theo LỊCH GIAO DỊCH của chỉ số."""
    d = index_bars["date"]
    c = index_bars["close"]
    ma50 = _sma(c, 50)
    with np.errstate(invalid="ignore"):
        reg = c > ma50
    wk = np.ones(len(d), bool)
    iso = [_dt.date(int(x) // 10000, int(x) // 100 % 100, int(x) % 100).isocalendar()[:2] for x in d]
    for i in range(1, len(d)):
        wk[i] = iso[i] != iso[i - 1]
    if len(d):
        wk[0] = False                     # phiên đầu dữ liệu: không biết phiên trước thuộc tuần nào
    return {"date": d, "regime": reg, "week_start": wk, "close": c, "ma50": ma50}


def _align(mkt: dict, dates: np.ndarray, key: str) -> np.ndarray:
    md = mkt["date"]
    pos = np.searchsorted(md, dates)
    pos_c = np.minimum(pos, len(md) - 1)
    hit = (pos < len(md)) & (md[pos_c] == dates)
    return np.where(hit, mkt[key][pos_c], False).astype(bool)


class Stock:
    """Một mã: nến + chỉ báo + lọc thị trường căn theo ngày; bản sao dạng array('d') cho vòng lặp mô phỏng nhanh."""

    def __init__(self, code: str, bars: dict, mkt: Optional[dict] = None):
        self.code = code
        self.bars = bars
        self.date = bars["date"]
        self.n = len(self.date)
        self.ind = compute_indicators(bars)
        if mkt is not None and self.n:
            self.regime = _align(mkt, self.date, "regime")
            self.week_start = _align(mkt, self.date, "week_start")
        else:
            self.regime = np.zeros(self.n, bool)
            self.week_start = np.zeros(self.n, bool)
        I = self.ind
        self.o, self.h, self.l, self.c, self.v = (array("d", bars[k].tolist())
                                                  for k in ("open", "high", "low", "close", "volume"))
        self.ma5, self.ma10, self.ma50 = (array("d", I[k].tolist()) for k in ("ma5", "ma10", "ma50"))
        self.jump = I["jump"].tolist()
        self.lock_up = I["lock_up"].tolist()
        self.lock_dn = I["lock_dn"].tolist()

    def restricted(self, elig) -> "Stock":
        """Bản sao nông, 'valid' thu hẹp theo mặt nạ (vd. chỉ phiên mã thuộc top K vốn hóa tại thời điểm đó) — áp cho cả
        tín hiệu lẫn đối chứng ngẫu nhiên (Pool) vì cả hai đọc ind['valid']."""
        s = _copy.copy(self)
        s.ind = dict(self.ind)
        s.ind["valid"] = self.ind["valid"] & np.asarray(elig, bool)
        return s


# ---------------------------------------------------------------------------- luật tín hiệu (một nơi duy nhất)
def components(family: str, st: Stock, p: dict) -> list:
    """[(nhãn tiếng Việt, mảng bool)] — tín hiệu tại t = mọi điều kiện đúng tại t. S3 còn phải lọt top N toàn danh sách
    (s3_rank) — xếp hạng chéo nằm ngoài hàm này."""
    I, c = st.ind, st.ind["close"]
    v = st.bars["volume"]
    out = [("Dữ liệu đủ 252 phiên, sạch, có giao dịch", I["valid"] & I["tradable"])]
    with np.errstate(invalid="ignore", divide="ignore"):
        if family == "S1":
            n, k = p["n"], p["k"]
            out += [("Trend Template (giá > MA50 > MA150 > MA200, MA200 tăng 20 phiên, ≤25% dưới đỉnh 52T, "
                     "≥30% trên đáy 52T)", I["tt"]),
                    (f"Đóng cửa vượt đỉnh đóng cửa {n} phiên trước", c > I[f"hc{n}p"]),
                    (f"Khối lượng ≥ {k:g}× TB 50 phiên", v >= k * I["vol50p"]),
                    ("Khối lượng 50 phiên không nhiễu chia tách/gộp", ~I["vol_dirty"])]
        elif family == "S2":
            ma = I[f"ma{p['ma']}"]
            H = I["swing_h"]
            nb = st.n
            t = np.arange(nb)
            Hc = np.clip(H, 0, None)
            has_h = (H >= 0) & (H <= t - 2)
            hi10 = has_h & (c[Hc] >= I["hc10"][Hc])
            ma_p, lo_p, c_p, h_p = _shift(ma, 1), _shift(st.bars["low"], 1), _shift(c, 1), _shift(st.bars["high"], 1)
            near = (lo_p <= ma_p * 1.02) & (c_p >= ma_p * 0.98)
            cs = np.concatenate(([0.0], np.cumsum(v)))
            days = (t - 1 - H).astype(float)
            pb_vol = np.where(has_h & (days > 0), (cs[np.clip(t, 0, nb)] - cs[np.clip(H + 1, 0, nb)])
                              / np.where(days > 0, days, 1.0), np.nan)
            quiet = pb_vol < _shift(I["vol50"], 1)
            out += [("Trend Template", I["tt"]),
                    ("Đỉnh đóng cửa 10 phiên trong 15 phiên gần nhất, sau đó điều chỉnh", hi10),
                    (f"Phiên trước về sát MA{p['ma']} (thấp nhất ≤ MA +2%, đóng cửa ≥ MA −2%)", near),
                    ("Khối lượng các phiên điều chỉnh < TB 50 phiên", quiet),
                    ("Khối lượng 50 phiên không nhiễu chia tách/gộp", ~I["vol_dirty"]),
                    ("Kích hoạt: đóng cửa > đỉnh phiên trước", c > h_p)]
        elif family == "S3":
            mom = I["mom_" + p["look"]]
            out += [("Giá > MA200", c > I["ma200"]),
                    ("Có đủ lịch sử động lượng", ~np.isnan(mom)),
                    ("Phiên giao dịch đầu tuần (tái cân bằng)", st.week_start)]
        elif family == "S4":
            out += [("Giá > MA200", c > I["ma200"]),
                    (f"RSI(2) < {p['rsi']}", I["rsi2"] < p["rsi"])]
        else:
            raise ValueError(family)
    if p.get("regime"):
        out.append(("Thị trường: KOSPI > MA50", st.regime))
    return out


def signal_mask(family: str, st: Stock, p: dict) -> np.ndarray:
    m = np.ones(st.n, bool)
    for _, arr in components(family, st, p):
        m &= arr
    return m


def priority(family: str, st: Stock, t: int, p: dict) -> float:
    """Ưu tiên khi nhiều tín hiệu cùng ngày mà danh mục hết chỗ (lớn hơn = trước)."""
    I = st.ind
    if family == "S1":
        vp = I["vol50p"][t]
        return float(st.v[t] / vp) if vp and vp > 0 else 0.0
    if family == "S2":
        x = I["ret126"][t]
        return float(x) if np.isfinite(x) else -9.0
    if family == "S3":
        x = I["mom_" + p["look"]][t]
        return float(x) if np.isfinite(x) else -9.0
    x = I["rsi2"][t]
    return float(-x) if np.isfinite(x) else -100.0


def s3_rank(rows: list, top: int) -> list:
    """rows = [(mã, điểm động lượng)] của các mã đủ điều kiện trong cùng phiên → top N mã (điểm giảm dần, hòa → mã)."""
    rows = [(c, s) for c, s in rows if s is not None and np.isfinite(s)]
    rows.sort(key=lambda x: (-x[1], x[0]))
    return [c for c, _ in rows[:top]]


# ---------------------------------------------------------------------------- kế hoạch thoát lệnh
TIME_LIMIT = {"S1": 30, "S2": 20, "S3": 20, "S4": 7}


def plan(family: str, p: dict, st: Stock, t: int, entry: float) -> Optional[dict]:
    """Kế hoạch thoát cho lệnh mua giá `entry` (mở cửa t+1) theo tín hiệu ở t — chỉ dùng dữ liệu ≤ t (và giá mua).
    None = không lập được (vd. dừng lỗ ≥ giá mua)."""
    I = st.ind
    q = {"stop": None, "target": None, "trail": None, "exit_above": None, "exit_below": None,
         "time": TIME_LIMIT[family], "risk_pct": NOMINAL_RISK}
    if family == "S1":
        atr = I["atr20"][t]
        if not np.isfinite(atr) or atr <= 0:
            return None
        stop = max(entry - p["m"] * atr, entry * (1.0 - STOP_CAP))
        R = entry - stop
        q.update(stop=stop, target=entry + 2.0 * R, trail=(1.0, "ma10"), risk_pct=R / entry)
    elif family == "S2":
        atr = I["atr20"][t]
        H = swing_high_at(st.c, t)
        if H < 0 or not np.isfinite(atr):
            return None
        pb_low = min(st.l[H + 1: t + 1]) if H + 1 <= t else st.l[t]
        stop = pb_low - 0.5 * atr
        R = entry - stop
        if stop <= 0 or R <= 0:
            return None
        q.update(stop=stop, target=entry + p["tgt"] * R, risk_pct=R / entry)
    elif family == "S3":
        q.update(exit_below="ma50")
    elif family == "S4":
        if p.get("stop"):
            q.update(stop=entry * (1.0 - NOMINAL_RISK))
        q.update(exit_above="ma5")
    else:
        raise ValueError(family)
    return q


def _close(st, family, t, e, j, entry, px, why, q, cost):
    gross = px / entry - 1.0
    net = gross - cost
    return {"status": "closed", "code": st.code, "family": family, "t": t, "sig_date": int(st.date[t]),
            "e": e, "entry_date": int(st.date[e]), "entry": entry, "x": j, "exit_date": int(st.date[j]),
            "exit": px, "reason": why, "gross": gross, "ret": net, "risk_pct": q["risk_pct"],
            "r": net / q["risk_pct"], "hold": j - e + 1, "stop": q["stop"], "target": q["target"]}


def simulate(st: Stock, t: int, family: str, p: dict, cost: float = COST_RT) -> Optional[dict]:
    """Mô phỏng MỘT lệnh: tín hiệu đóng cửa t → mua mở cửa t+1 → thoát theo kế hoạch.
    Trả lệnh đã đóng {'status': 'closed', ...}; {'status': 'open'} nếu dữ liệu hết khi còn giữ; {'status': 'pending'}
    nếu chưa có phiên t+1; {'status': 'dropped', 'x': j} nếu giá nhảy bẩn ở phiên j khi đang giữ (bỏ khỏi thống kê, vẫn
    chặn tín hiệu mới tới j); None nếu lệnh không thành (phiên mua ngừng GD / khóa trần / mở cửa ≤ dừng lỗ / nhảy bẩn).
    Thứ tự trong một phiên: lệnh thoát MA treo từ hôm trước → bán giá mở cửa; mở cửa vượt dừng lỗ / chốt lời; chạm dừng lỗ /
    chốt lời trong phiên; hết thời gian → bán giá đóng cửa; điều kiện MA lúc đóng cửa → treo, bán mở cửa phiên giao dịch sau."""
    n = st.n
    e = t + 1
    if e >= n:
        return {"status": "pending", "code": st.code, "family": family, "t": t, "sig_date": int(st.date[t])}
    if st.v[e] <= 0 or st.lock_up[e] or st.jump[e]:
        return None
    entry = st.o[e]
    q = plan(family, p, st, t, entry)
    if q is None:
        return None
    stop, target, T = q["stop"], q["target"], q["time"]
    if stop is not None and entry <= stop:
        return None
    act = None
    if q["trail"] is not None:
        act = entry + q["trail"][0] * (entry - stop)
    reached = False
    o, h, lo, c, v = st.o, st.h, st.l, st.c, st.v
    ma_above = getattr(st, q["exit_above"]) if q["exit_above"] else None
    ma_below = getattr(st, q["exit_below"]) if q["exit_below"] else None
    ma_trail = getattr(st, q["trail"][1]) if q["trail"] else None
    pend = None
    for j in range(e, n):
        if j > e and st.jump[j]:                          # giá nhảy bẩn giữa lệnh → bỏ lệnh khỏi thống kê
            return {"status": "dropped", "code": st.code, "family": family, "t": t, "sig_date": int(st.date[t]),
                    "e": e, "entry_date": int(st.date[e]), "x": j, "exit_date": int(st.date[j]), "reason": "jump"}
        if v[j] <= 0 or st.lock_dn[j]:
            continue                                      # ngừng GD / khóa sàn: không bán được phiên này
        oj, hj, lj, cj = o[j], h[j], lo[j], c[j]
        if pend is not None:                              # điều kiện MA đã biết lúc đóng cửa phiên trước
            return _close(st, family, t, e, j, entry, oj, pend, q, cost)
        if j > e:
            if stop is not None and oj <= stop:
                return _close(st, family, t, e, j, entry, oj, "stop_gap", q, cost)
            if target is not None and oj >= target:
                return _close(st, family, t, e, j, entry, oj, "target_gap", q, cost)
        if stop is not None and lj <= stop:               # bi quan: chạm cả hai trong một nến → dừng lỗ trước
            return _close(st, family, t, e, j, entry, stop, "stop", q, cost)
        if target is not None and hj >= target:
            return _close(st, family, t, e, j, entry, target, "target", q, cost)
        if act is not None and hj >= act:
            reached = True
        if j - e + 1 >= T:                                # biết trước → lệnh bán giá đóng cửa
            return _close(st, family, t, e, j, entry, cj, "time", q, cost)
        if reached and cj < ma_trail[j]:
            pend = "trail_ma10"
        elif ma_above is not None and cj > ma_above[j]:
            pend = "close_gt_ma5"
        elif ma_below is not None and cj < ma_below[j]:
            pend = "close_lt_ma50"
    return {"status": "open", "code": st.code, "family": family, "t": t, "sig_date": int(st.date[t]), "e": e,
            "entry_date": int(st.date[e]), "entry": entry, "stop": stop, "target": target,
            "risk_pct": q["risk_pct"], "pending_exit": pend}


def run_stock(st: Stock, family: str, p: dict, mask: np.ndarray, start_date: int = 0) -> list:
    """Mọi lệnh của một mã theo mặt nạ tín hiệu, KHÔNG chồng lệnh cùng mã (đang giữ thì bỏ tín hiệu mới).
    Lệnh 'open' (giữ tới hết dữ liệu) chặn các tín hiệu sau nó và được trả về để báo cáo; 'dropped' (nhảy bẩn giữa lệnh)
    chặn tới phiên bỏ và được trả về (không vào thống kê); 'pending' bỏ."""
    out, busy = [], -1
    for t in np.flatnonzero(mask):
        t = int(t)
        if t < busy or st.date[t] < start_date:
            continue
        tr = simulate(st, t, family, p)
        if tr is None or tr["status"] == "pending":
            continue
        tr["prio"] = priority(family, st, t, p)
        out.append(tr)
        busy = tr["x"] if tr["status"] in ("closed", "dropped") else st.n
    return out


# ---------------------------------------------------------------------------- tín hiệu hằng ngày (cùng luật)
_EXIT_VI = {
    "S1": "Chốt lời ở 2R; sau khi đạt +1R, đóng cửa < MA10 → bán giá mở cửa phiên sau; tối đa 30 phiên (bán giá đóng cửa)",
    "S2": "Chốt lời ở {tgt:g}R; tối đa 20 phiên (bán giá đóng cửa)",
    "S3": "Đóng cửa < MA50 → bán giá mở cửa phiên sau; tối đa 20 phiên (4 tuần, bán giá đóng cửa)",
    "S4": "Đóng cửa > MA5 → bán giá mở cửa phiên sau; tối đa 7 phiên (bán giá đóng cửa)",
}


def live_signal(bars: dict, index_bars: dict, family: str, p: dict, code: str = "",
                status: str = STATUS_TRIAL) -> dict:
    """Tín hiệu PHIÊN CUỐI của `bars` (nến đã đóng — gọi complete_bars trước) theo ĐÚNG luật backtest.
    Trả {'signal': bool, 'checks': [(điều kiện, đạt?)], ...}; có tín hiệu → thêm vùng mua, dừng lỗ, mục tiêu (ước tính
    theo giá đóng cửa; số thật tính lại theo giá mở cửa phiên tới), giới hạn thời gian, lý do. S3 dùng live_s3."""
    if family == "S3":
        raise ValueError("S3 xếp hạng chéo toàn danh sách — dùng live_s3")
    st = Stock(code, bars, market_info(index_bars))
    if st.n == 0:
        return {"signal": False, "family": family, "code": code, "checks": [("Không có dữ liệu", False)]}
    t = st.n - 1
    comps = components(family, st, p)
    checks = [(lab, bool(arr[t])) for lab, arr in comps]
    res = {"signal": all(ok for _, ok in checks), "family": family, "name": FAMILIES[family], "code": code,
           "combo": combo_id(family, p), "date": int(st.date[t]), "close": float(st.c[t]), "checks": checks,
           "status": status}
    if not res["signal"]:
        return res
    return _with_plan(res, family, p, st, t)


def _with_plan(res: dict, family: str, p: dict, st: Stock, t: int) -> dict:
    est = float(st.c[t])
    q = plan(family, p, st, t, est)
    if q is None:
        res["signal"] = False
        res["checks"].append(("Lập được dừng lỗ dưới giá mua", False))
        return res
    entry = {"rule": "Mua giá MỞ CỬA phiên kế tiếp", "ref_close": est}
    if family == "S2":
        entry["void_if_open_le"] = q["stop"]            # mở cửa ≤ dừng lỗ → bỏ lệnh (như backtest)
    if family == "S1":
        entry["stop_rule"] = f"giá mua − {p['m']:g}×ATR20 ({float(st.ind['atr20'][t]):,.0f}), không xa hơn −8%"
    res.update(entry=entry, stop=q["stop"], target=q["target"], time_limit_sessions=q["time"],
               exit_rule=_EXIT_VI[family].format(**p), risk_pct=q["risk_pct"],
               reasons=[lab for lab, ok in res["checks"] if ok], priority=priority(family, st, t, p),
               note="Tín hiệu nghiên cứu theo quy tắc, không phải khuyến nghị đầu tư cá nhân.")
    return res


def live_s3(universe: dict, index_bars: dict, p: dict, status: str = STATUS_TRIAL) -> list:
    """S3 hôm nay: universe = {mã: nến đã đóng}. Chỉ phát tín hiệu ở phiên đầu tuần; trả top N (cùng s3_rank)."""
    mkt = market_info(index_bars)
    rows, info = [], {}
    for code, bars in universe.items():
        if not bars or not len(bars.get("date", [])):
            continue
        st = Stock(code, bars, mkt)
        t = st.n - 1
        if int(st.date[t]) != int(mkt["date"][-1]):
            continue                                       # mã không có nến phiên mới nhất
        comps = components("S3", st, p)
        if all(arr[t] for _, arr in comps):
            s = float(st.ind["mom_" + p["look"]][t])
            rows.append((code, s))
            info[code] = (st, t, comps)
    out = []
    for rank, code in enumerate(s3_rank(rows, p["top"]), 1):
        st, t, comps = info[code]
        res = {"signal": True, "family": "S3", "name": FAMILIES["S3"], "code": code, "combo": combo_id("S3", p),
               "date": int(st.date[t]), "close": float(st.c[t]), "rank": rank, "status": status,
               "checks": [(lab, True) for lab, _ in comps] + [(f"Top {p['top']} động lượng (hạng {rank})", True)]}
        out.append(_with_plan(res, "S3", p, st, t))
    return out
