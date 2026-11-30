"""
🗂️ KCI Danh sách nghiên cứu hằng ngày — quét sau phiên, xếp hạng theo QUY TẮC CỐ ĐỊNH, ghi JSON cho tác vụ Claude.

Mỗi lần chạy (≈ 17:00 KST ngày giao dịch):
  1. Thị trường: chỉ số, xu hướng lớn (Mega trend), tin nóng, công bố DART hôm nay (megatrend / hotnews).
  2. Danh sách gốc: top 200 vốn hóa + mã có công bố DART tích cực hôm nay + mã dẫn đầu 4 xu hướng lớn (≥ 1.000 tỷ KRW)
     + mã được tin nóng tích cực nêu tên; bỏ cổ phiếu ưu đãi / SPAC trước khi tải, bỏ mã thêm < 1.000 tỷ KRW rồi mới
     cắt ở 280 mã quét.
  3. Tầng A (mọi mã): giá, P/E, P/B (Naver, lấy MỚI), nến ngày → RS / giai đoạn, BCTC quý, 30 tin gần nhất → điểm siêu
     cổ phiếu (growth.review); loại cứng mã có công bố DART / tin rủi ro nghiêm trọng.
  4. Kiểm rủi ro 30 ngày (công bố DART từng mã; tin lỗi → lấy lại; cảnh báo sàn qua Toss khi bật) theo điểm sơ bộ →
     tối đa 30 mã.
  5. Tầng B: định giá sâu đúng quy trình trang 🧮 (screen.deep_stage — cổng số giữ nguyên); trần 300 lượt DART / lượt
     chạy, dừng ở phút 22.
  6. Điểm tổng hợp 0–100 = Định giá 35 + Chất lượng 20 + Xu hướng 25 + Xúc tác 20. Top 10 chỉ nhận mã có giá trị hợp lý
     qua cổng số, chênh lệch > 0, kết luận 🧮 không 🔴, chưa 🔥 'đã chạy xa' (như bot săn + trang 🚀); còn lại → theo dõi.
  7. Sổ theo dõi (daily_pick_ledger.jsonl): ghi top 10 lần đầu của mỗi phiên; chấm lợi suất từ giá đóng cửa phiên KẾ
     TIẾP (danh sách ra sau giờ đóng cửa) tới 21 / 63 / 126 phiên sau, so với KOSPI.

Chạy:
    python daily_pick.py --dry-run               # quét, in tóm tắt — KHÔNG ghi gì
    python daily_pick.py                         # quét, ghi sổ theo dõi + daily_pick_export.json
    python daily_pick.py --export out.json       # ghi export ra đường dẫn khác
    python daily_pick.py --replace-ledger        # chạy lại trong phiên và GHI ĐÈ dòng sổ của phiên (mặc định giữ lần đầu)
    python daily_pick.py --score-ledger          # chỉ chấm sổ theo dõi (in JSON; --export PATH để ghi file)
    python daily_pick.py --force --dry-run       # chạy cả ngày sàn nghỉ (--force không bao giờ ghi sổ theo dõi)
Biến môi trường: DART_API_KEY · DAILY_PICK_UNIVERSE (200) · DAILY_PICK_MAX_DEEP (30) · DAILY_PICK_DART_CAP (300) ·
    DAILY_PICK_TOSS (mặc định tắt; 1 = kiểm cảnh báo sàn qua Toss bằng khóa của anh).
Mã thoát: 0 = xong / sàn nghỉ (BỎ QUA) · 1 = lỗi không mong đợi (đã che khóa) · 2 = lượt chạy hỏng / lượt khác đang chạy
(không ghi gì). Export của lần trước bị xóa ngay đầu lượt chạy (trừ --dry-run) — thoát khác 0 hoặc BỎ QUA thì không có
export.

Đây là DANH SÁCH NGHIÊN CỨU xếp theo quy tắc, không phải khuyến nghị đầu tư cá nhân. Backtest 2021–25: tín hiệu định giá
xếp hạng yếu (IC ≈ +0,08 trên top 200); trọng số điểm tổng hợp CHƯA kiểm chứng — sổ theo dõi đo kết quả thực.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as _dt
import json
import math
import os
import re
import statistics
import sys
import time
from typing import Optional

import analysis as AN
import bot_hunt as BH
import dart_api as D
import financials as FIN
import growth as G
import guard as GD
import hotnews as H
import megatrend as MT
import screen as SC

ROOT = os.path.dirname(os.path.abspath(__file__))
LEDGER_PATH = os.path.join(ROOT, "daily_pick_ledger.jsonl")      # gitignore; test thay đường dẫn
EXPORT_PATH = os.path.join(ROOT, "daily_pick_export.json")       # gitignore — tác vụ Claude đọc file này
METHOD_VERSION = "dp1"            # đổi trọng số / quy tắc → tăng (sổ theo dõi ghi theo phiên bản)
UNIVERSE_TOP = 200                # env DAILY_PICK_UNIVERSE
UNIVERSE_MAX = 280                # trần số mã QUÉT (cắt sau khi lọc vốn hóa mã thêm)
FETCH_EXTRA = 80                  # tải giá tối đa 280 + 80 mã để lọc vốn hóa mã thêm TRƯỚC khi cắt ở 280
MIN_ADD_CAP = 1e11                # KRW (1.000 tỷ = 1.000억) — mã thêm từ mega/tin/DART nhỏ hơn → bỏ (thanh khoản)
N_TRENDS, N_MOVERS = 4, 8
MIN_NEWS_SCORE, NEWS_MAX_AGE_H = 60, 24
MIN_DART_SCORE = 60
RISK_DAYS = 30
MAX_DEEP = 30                     # --max-deep / env DAILY_PICK_MAX_DEEP, kẹp [1, 60]
RISK_CHECK_EXTRA = 15             # kiểm rủi ro tối đa MAX_DEEP + 15 mã
DEEP_CHUNK = 6
DART_CAP = 300                    # env DAILY_PICK_DART_CAP — trần lượt DART của MỘT lượt chạy
DART_WORST_PER_TICKER = 34        # mã chưa có cache, DART trả 013 mọi lượt (mới niêm yết / không XBRL): năm CFS+OFS 16
                                  # + quý CFS+OFS 18 (đo offline SC.analyze_one 30/11) — có cache thì gần như 0
DEADLINE_MIN = 22                 # phút — quá mốc này dừng quét / định giá sâu / bỏ chấm sổ (giữ lượt chạy < 25 phút)
LOCK_STALE_MIN = 40               # khóa chạy cũ hơn mốc này (lượt trước chết giữa chừng) → bỏ khóa
N_PICKS, N_WATCH = 10, 10
MIN_UPSIDE_PICK = 10.0     # % — vào danh sách chọn phải rẻ hơn giá trị hợp lý ít nhất 10% (biên an toàn)
MIN_TOTAL_PICK = 40.0      # điểm tổng tối thiểu — thà ít mã hơn là lấp đủ 10 bằng mã điểm thấp
WEIGHTS = {"valuation": 35, "quality": 20, "trend": 25, "catalyst": 20}   # tổng 100, CHƯA backtest
CONF_MULT = {"High": 1.0, "Medium": 0.8, "Low": 0.5}
UPSIDE_FULL = 50.0                # chênh ≥ +50% = đủ điểm định giá (chênh lớn hơn thường do dữ liệu; cổng số vẫn giữ)
HORIZONS = (21, 63, 126)          # phiên ≈ 1 / 3 / 6 tháng
MIN_DU_MAU_DATES = 30             # sổ theo dõi: 'đủ mẫu' = ≥ 30 PHIÊN chọn khác nhau (10 mã cùng ngày chung một cú sốc)
MIN_CHART_SHARE = 0.6             # < 60% mã có nến đủ → lượt chạy hỏng
MAX_RISK_ERR_SHARE = 0.2          # > 20% mã kiểm rủi ro lỗi (DART 30 ngày / tin Naver) → lượt chạy hỏng
RUN_WIDE_MIN_N = 5                # từ 5 mã định giá sâu trở lên mới xét ❌ chung cả lượt:
RUN_WIDE_SHARE = 0.8              #   cùng một mục ❌ ở ≥ 80% số mã → lỗi nguồn chung, không phải lỗi từng mã
MAX_DATA_EXCL_SHARE = 0.5         #   > 50% số mã định giá sâu bị loại vì ❌ dữ liệu → lượt chạy hỏng
RUN_LEVEL_WARNS = {"Lãi suất phi rủi ro (Rf)"}   # ❌ chung cả lượt (rf_live) — không loại từng mã vì dòng này
# '소송등의제기' (bị kiện / đi kiện số tiền lớn) — không gồm '소송등의판결ㆍ결정' (có thể thắng kiện) → chỉ trừ điểm
HARD_DART_PATTERNS = ("횡령", "배임", "회생절차", "부도", "상장적격성", "관리종목", "거래정지", "영업정지",
                      "유상증자", "감자", "전환사채권발행", "신주인수권부사채권발행", "불성실공시", "소송등의제기")
HARD_NEWS_KW = ("전환사채", "신주인수권부사채", "유상증자", "횡령", "배임", "거래정지", "관리종목",
                "투자경고", "투자위험", "상장폐지", "상장적격성")
# tiêu đề không cho biết ai kiện ai (mã đi kiện, bên kia thua…) → chỉ là tin cần lưu ý (−4 điểm), không loại cứng
SOFT_NEWS_KW = ("소송", "피소")
# từ giải tỏa phải đứng NGAY SAU từ khóa rủi ro ('거래정지 해제', '유상증자 철회'): '횡령…매매거래 중단' vẫn loại cứng
NEWS_RELIEF_RE = re.compile(r"(거래정지|관리종목|투자경고|투자위험|유상증자|전환사채|신주인수권부사채|상장적격성|상장폐지)"
                            r"(종목)?\s*(지정|결정|사유|계획|발행)?\s*(을|를|이|가|도|은|는)?\s*(해제|철회|취소|무산|해소)"
                            r"|승소")
_SPAC_RE = re.compile(r"(?<![A-Z])SPAC(?![A-Z])")    # cả từ: 'AEROSPACE' (한화에어로스페이스) không phải SPAC
_SUBSIDIARY_RE = re.compile(r"(자회사|종속회사)")       # công bố của công ty con → không loại cứng công ty mẹ
HARD_TOSS = {G.WARN_VI[k] for k in ("INVESTMENT_WARNING", "INVESTMENT_RISK", "LIQUIDATION_TRADING")}
META_UNKNOWN = {"in_meta": None, "meta_pct": None, "theme": None, "theme_rank": None, "ind_rank": None}
TITLE_MAX = 70

TITLE = "Danh sách nghiên cứu hằng ngày — xếp theo quy tắc"
DISCLAIMER = ("Danh sách nghiên cứu xếp theo quy tắc cố định, không phải khuyến nghị đầu tư cá nhân. Backtest 2021–25: "
              "tín hiệu định giá xếp hạng yếu (IC ≈ +0,08 trên top 200); trọng số điểm tổng hợp CHƯA được kiểm chứng — "
              "sổ theo dõi đo kết quả thực sau 1/3/6 tháng so với KOSPI.")
FORMULA_VI = ("Tổng = Định giá 35 (chênh lệch tới +50% × độ tin cậy Cao 1,0 / Trung bình 0,8 / Thấp 0,5; không có giá trị "
              "hợp lý → 0) + Chất lượng 20 (điểm chất lượng 10 + F-score 6 + nợ/VCSH 4; ngành tài chính nợ = 2 trung tính) "
              "+ Xu hướng 25 (điểm siêu cổ phiếu 70% + RS 30%) + Xúc tác 20 (30 tin gần nhất 8 + tin nóng hôm nay 4 + "
              "DART tích cực hôm nay 6 + thuộc xu hướng lớn dẫn đầu 2 − công bố/tin cần lưu ý 4). Top 10 chỉ nhận mã có "
              "giá trị hợp lý qua cổng số, chênh lệch > 0, kết luận 🧮 không 🔴 và chưa 🔥 'đã chạy xa'; mã khác dù điểm "
              "cao chỉ vào danh sách theo dõi kèm lý do.")
LEDGER_NOTE = ("Lợi suất giá (không gồm cổ tức) từ giá đóng cửa phiên KẾ TIẾP ngày chọn (danh sách ra sau giờ đóng cửa) "
               "tới 21/63/126 phiên sau đó, so với KOSPI (chỉ số giá) cùng hai ngày; chỉ tính kỳ đã đủ phiên; 'độc lập' "
               "chỉ bỏ các lần chọn chồng thời gian của CÙNG mã (các mã cùng ngày vẫn chung một cú sốc thị trường); "
               "'đủ mẫu' = ≥ 30 phiên chọn khác nhau; 'horizons' chỉ tính method_version hiện hành, mỗi phiên bản xem "
               "'horizons_by_method'.")
EXCL_LABELS = {
    "uu_dai_spac": "Cổ phiếu ưu đãi / SPAC",
    "khong_du_lieu_thi_truong": "Không lấy được dữ liệu thị trường (Naver)",
    "dart_rui_ro_30n": "Công bố DART rủi ro trong 30 ngày (CB/BW, tăng vốn, bị kiện, tham ô, ngừng GD, diện quản lý…)",
    "tin_rui_ro_30n": "Tin rủi ro nghiêm trọng nêu tên mã (30 tin gần nhất, ≤ 30 ngày)",
    "canh_bao_san": "Sàn đang cảnh báo (투자경고 / 투자위험 / thanh lý)",
    "chua_kiem_duoc_rui_ro": "Không kiểm được công bố DART / tin 30 ngày — chưa rõ rủi ro nên không đưa vào",
    "loi_du_lieu_dinh_gia": "Định giá có cảnh báo dữ liệu ❌ hoặc lỗi",
}
CONF_VI = {"High": "Cao", "Medium": "Trung bình", "Low": "Thấp"}
HZ_LABEL = {21: "1 tháng (21 phiên)", 63: "3 tháng (63 phiên)", 126: "6 tháng (126 phiên)"}


# ============================================================================ tiện ích
def _num(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _r(x, d: int = 1):
    v = _num(x)
    return round(v, d) if v is not None else None


def _vn(x, d: int = 0, sign: bool = False) -> str:
    return MT._vn(_num(x), d, sign)


def _pct(x, d: int = 1) -> str:
    return f"{_vn(x, d, True)}%" if _num(x) is not None else "—"


def _gp(x) -> str:
    """% tăng trưởng kiểu trang 🚀: ∞ = lỗ → lãi."""
    if x is None:
        return "—"
    if x == float("inf"):
        return "lỗ→lãi"
    return ">+999%" if x > 999 else f"{_vn(x, 0, True)}%"


def _jg(x):
    """Tăng trưởng cho JSON: ∞ (lỗ → lãi) không phải số JSON hợp lệ."""
    if x == float("inf"):
        return "lỗ→lãi"
    return _r(x, 1)


def _title(t) -> str:
    """Tiêu đề từ nguồn ngoài: bỏ liên kết, gộp khoảng trắng, cắt ≤ 70 ký tự."""
    s = " ".join(re.sub(r"https?://\S+", "", str(t or "")).split())
    return s if len(s) <= TITLE_MAX else s[:TITLE_MAX - 1] + "…"


def _ddmm(d) -> str:
    s = re.sub(r"\D", "", str(d or ""))
    return f"{s[6:8]}/{s[4:6]}" if len(s) >= 8 else "—"


def _d8(d) -> str:
    return re.sub(r"\D", "", str(d or ""))[:8]


def _env_int(name: str, default: int, lo: Optional[int] = None, hi: Optional[int] = None) -> int:
    try:
        v = int(os.environ.get(name) or default)
    except ValueError:
        v = default
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def _mono() -> float:
    """Đồng hồ đo thời gian chạy (test thay hàm này để giả hết giờ)."""
    return time.monotonic()


def _elapsed_min(t0: float) -> float:
    return (_mono() - t0) / 60.0


def _mmss(sec: float) -> str:
    sec = max(int(sec), 0)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _clean(o):
    """JSON chặt: NaN / ∞ → None (json.dump mặc định ghi 'NaN' — không phải JSON hợp lệ)."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    return o


def _write_atomic(path: str, text: str) -> None:
    """Ghi qua file tạm cùng thư mục rồi đổi tên — lỗi giữa chừng không để lại file hỏng (như bot_hunt)."""
    import tempfile
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_", suffix=os.path.splitext(path)[1] or ".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


class DartMeter:
    """Lượt DART của RIÊNG lượt chạy này. D.budget_used() là bộ đếm NGÀY (về 0 lúc 0 giờ KST): qua nửa đêm thì phần gọi
    trước 0 giờ không đọc lại được → bật cờ `rolled` (tầng B dừng để chắc chắn giữ trần), số đếm là cận dưới."""

    def __init__(self):
        self.start = self.last = D.budget_used()
        self.base, self.rolled = 0, False

    def used(self) -> int:
        u = D.budget_used()
        if u < self.last:                          # bộ đếm ngày về 0 → đã qua 0 giờ KST
            self.base += self.last - self.start
            self.start, self.rolled = 0, True
        self.last = u
        return self.base + u - self.start


def _lock_path() -> str:
    return LEDGER_PATH + ".lock"                   # cạnh sổ theo dõi (test thay LEDGER_PATH → khóa cũng nằm trong tmp)


def _lock() -> bool:
    """Khóa chạy (O_CREAT | O_EXCL): hai lượt ghi (tay + theo lịch) chồng nhau có thể làm mất dòng sổ theo dõi.
    Khóa cũ hơn LOCK_STALE_MIN phút (lượt trước chết giữa chừng) được bỏ."""
    p = _lock_path()
    for _ in range(2):
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(p) > LOCK_STALE_MIN * 60:
                    os.remove(p)
                    continue
            except OSError:
                continue
            return False
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        return True
    return False


def _unlock() -> None:
    try:
        os.remove(_lock_path())
    except OSError:
        pass


# ============================================================================ nguồn dùng chung (bản riêng của script)
# Spec 30/11 muốn tách các hàm này vào bot_hunt / hotnews; đợt này chỉ được thêm file mới nên giữ ở đây, cùng logic.
def valuation_inputs(progress=_say):
    """Rf mới (rf_for_valuation) → giả định mặc định + feeds cho deep_stage. Rf không lấy trực tiếp → feeds['rf'] ❌
    (mọi kết quả bị hạ Low) — đúng quy tắc của bot_hunt.hunt()."""
    import valuation as V
    from screener import rf_for_valuation
    rf = rf_for_valuation()
    a = V.Assumptions(rf=rf["value"])
    feeds = {} if rf["live"] else {"rf": {"ok": False, "note": rf["note"]}}
    if not rf["live"]:
        progress(f"⚠️ {rf['note']} — độ tin cậy của mọi kết quả lần này bị hạ xuống Low")
    return a, feeds, rf


def _dart_row(it: dict) -> Optional[dict]:
    """1 mục list.json → dòng công bố như hotnews.dart_disclosures (chỉ DN niêm yết, chỉ loại có giá trị)."""
    if it.get("corp_cls") not in ("Y", "K") or not it.get("stock_code"):
        return None
    c = H.classify_dart(it.get("report_nm"))
    if not c:
        return None
    label, pol, sc = c
    rpt = (it.get("report_nm") or "").strip()
    return {"date": it.get("rcept_dt"), "rcept_no": it.get("rcept_no"),
            "market": "KOSPI" if it.get("corp_cls") == "Y" else "KOSDAQ",
            "ticker": str(it.get("stock_code")).zfill(6),
            "name": it.get("corp_name"), "report": rpt, "label": label,
            "pol": pol, "score": sc - (10 if "정정" in rpt else 0),
            "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={it.get('rcept_no')}"}


def company_disclosures(ticker: str, days: int = RISK_DAYS, max_pages: int = 3) -> tuple[list[dict], Optional[str]]:
    """Công bố của MỘT mã trong `days` ngày (mọi loại), chỉ loại có giá trị → (dòng như dart_disclosures, lỗi).
    Lỗi ≠ không có công bố: nơi gọi coi mã là CHƯA KIỂM ĐƯỢC. Không cache (lỗi không bao giờ được nhớ)."""
    if not D.api_key():
        return [], "thiếu DART_API_KEY"
    try:
        corp = D.corp_code_of(ticker)
    except Exception as ex:
        return [], GD.err(ex, 80)
    if not corp:
        return [], "không có corp_code DART"
    end = GD.today_kst()
    bgn = end - _dt.timedelta(days=max(int(days) - 1, 0))
    out: dict = {}
    page, total = 1, 1
    while page <= min(total, max_pages):
        try:
            j = D.get_json("list.json", corp_code=corp, bgn_de=f"{bgn:%Y%m%d}", end_de=f"{end:%Y%m%d}",
                           page_count=100, page_no=page)
        except D.DartError as ex:                  # thông báo tiếng Việt, đã không có URL/khóa
            return [], GD.redact(str(ex))
        except Exception as ex:
            return [], GD.err(ex, 80)
        if str(j.get("status")) != "000":           # 013 = DART xác nhận không có công bố
            break
        total = int(j.get("total_page") or 1)
        for it in j.get("list") or []:
            r = _dart_row(it)
            if r:
                out[r["rcept_no"]] = r
        page += 1
    return sorted(out.values(), key=lambda x: x["rcept_no"] or "", reverse=True), None


def news_refs(registry=None) -> tuple[list, dict, dict]:
    """(tên mã [(tên Hàn, mã)] dài trước, ≥ 3 ký tự; {mã: tên}; {mã: [chủ đề]}) — như trang 📰 để chấm tin cùng cách."""
    if registry is None:
        from screener import TickerRegistry
        registry = TickerRegistry()
    df = registry.df
    names = [(str(n), str(t).zfill(6)) for n, t in zip(df["name_kr"], df["ticker"])
             if isinstance(n, str) and len(n) >= 3]
    names.sort(key=lambda x: -len(x[0]))
    code2name = {t: n for n, t in names}
    for n, t in zip(df["name_kr"], df["ticker"]):
        if isinstance(n, str):
            code2name.setdefault(str(t).zfill(6), n)
    themes_of = collections.defaultdict(list)
    path = os.path.join(ROOT, "themes_all.csv")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                themes_of[str(r["ticker"]).zfill(6)].append(r["theme_kr"])
    return names, code2name, dict(themes_of)


# ============================================================================ thị trường hôm nay
def _kospi_row(indices) -> Optional[dict]:
    return next((r for r in indices or [] if r.get("code") == "KOSPI"), None)


def _session_date(indices) -> Optional[_dt.date]:
    """Ngày phiên gần nhất theo chỉ số KOSPI của Naver (localTradedAt '2026-11-30T15:30:00+09:00')."""
    try:
        return _dt.date.fromisoformat(str((_kospi_row(indices) or {}).get("at") or "")[:10])
    except ValueError:
        return None


def collect_market(now: _dt.datetime, registry=None) -> dict:
    """Chỉ số, xu hướng lớn, tin nóng, công bố DART hôm nay. Phần nào lỗi ghi vào 'errors', phần khác vẫn chạy."""
    out: dict = {"at": now, "errors": [], "indices": [], "status": None, "trends": [], "lead": [], "movers": {},
                 "members": {}, "news": [], "dart_rows": [], "dart": [], "dart_meta": {}}
    try:
        out["indices"] = MT.market_indices() or []
    except Exception as ex:
        out["errors"].append(f"chỉ số: {GD.err(ex, 80)}")
    themes = []
    try:
        themes, out["status"] = H.theme_ranking()
    except Exception as ex:
        out["errors"].append(f"chủ đề Naver: {GD.err(ex, 80)}")
    hk, leaders = {}, []
    if themes:
        try:
            out["trends"] = MT.trend_table(themes)
            out["lead"] = [t for t in out["trends"] if t.get("chg") is not None][:N_TRENDS]
            nos = list(dict.fromkeys(no for t in out["lead"]
                                     for no in next(m["themes"] for m in MT.MEGATRENDS if m["key"] == t["key"])))
            det = H.parallel(lambda no: H.theme_detail(no, 100), nos, workers=8)
            if H.details_incomplete(det):
                out["errors"].append("chi tiết chủ đề Naver thiếu một phần")
            tnames = {t["no"]: t["name"] for t in themes}
            out["movers"] = {t["key"]: MT.trend_leaders(t["key"], det, top=N_MOVERS, theme_names=tnames)
                             for t in out["lead"]}
            out["members"] = {t["key"]: MT.trend_leaders(t["key"], det, top=None, theme_names=tnames)
                              for t in out["lead"]}
        except Exception as ex:
            out["errors"].append(f"xu hướng lớn: {GD.err(ex, 80)}")
        try:
            hot = H.hot_themes(themes, top=15)
            hk = H.hot_keywords(hot)
            hdet = H.parallel(lambda no: H.theme_detail(no, 40), [t["no"] for t in hot[:5]], workers=5)
            leaders = [(s["ticker"], s["name"]) for t in hot[:5]
                       for s in (hdet.get(t["no"]) or {}).get("stocks", [])[:3]]
        except Exception as ex:
            out["errors"].append(f"chủ đề nóng: {GD.err(ex, 80)}")
    else:
        out["errors"].append("chủ đề Naver: không lấy được — không có điểm xu hướng lớn")
    try:                                         # tin: thị trường + tin theo mã của mã dẫn đầu 5 chủ đề nóng (như 📰)
        raw = H.market_news("flashnews", 40) + H.market_news("mainnews", 20) + H.market_news("ranknews", 20)
        snews = H.parallel(lambda k: H.stock_news(k[0], 10, k[1]), leaders, workers=6)
        for v in snews.values():
            raw += v or []
        uniq = list({n["url"]: n for n in raw}.values())
        names, _, themes_of = news_refs(registry)
        naive = now.astimezone(GD.KST).replace(tzinfo=None)      # giờ tin Naver: giờ Hàn, không múi giờ
        scored = [H.score_news(n, hk, names, themes_of, naive) for n in uniq]
        out["news"] = sorted([n for n in scored if n["score"] >= MIN_NEWS_SCORE and n["age_h"] <= NEWS_MAX_AGE_H],
                             key=lambda x: (-x["score"], x["age_h"]))
        if not raw:
            out["errors"].append("tin tức: Naver không trả tin nào")
    except Exception as ex:
        out["errors"].append(f"tin tức: {GD.err(ex, 80)}")
    sd, today = _session_date(out["indices"]), now.astimezone(GD.KST).date()
    out["dart_days"] = 2 if sd == today - _dt.timedelta(days=1) else 1   # chạy trễ qua 0 giờ: gồm cả ngày phiên
    try:
        res = H.dart_disclosures(out["dart_days"])
        rows, err = res[0], res[1]                # bản giả trong test trả 2 phần tử, bản thật 3 (như trang 📰)
        out["dart_meta"] = res[2] if len(res) > 2 else {}
        out["dart_rows"] = list(rows or [])
        out["dart"] = sorted([r for r in out["dart_rows"] if r.get("pol") != 0 or (r.get("score") or 0) >= 60],
                             key=lambda r: -(r.get("score") or 0))
        if err:
            out["errors"].append(f"DART: {err}")
    except Exception as ex:
        out["errors"].append(f"DART: {GD.err(ex, 80)}")
    return out


def additions(snap: dict) -> dict:
    """Mã thêm vào danh sách gốc theo thứ tự ưu tiên: {nguồn: [(mã, tên)]}."""
    dart = sorted([r for r in snap.get("dart_rows") or []
                   if (r.get("pol") or 0) > 0 and (r.get("score") or 0) >= MIN_DART_SCORE],
                  key=lambda r: -(r.get("score") or 0))
    mega = [(s["ticker"], s.get("name") or "") for t in snap.get("lead") or []
            for s in (snap.get("movers") or {}).get(t["key"]) or []
            if (s.get("chg") or 0) > 0 and (s.get("cap_eok") or 0) >= MIN_ADD_CAP / 1e8]
    news = [(tk, "") for n in snap.get("news") or [] if (n.get("pol") or 0) > 0 for tk in n.get("stocks") or []]
    return {"dart": [(r["ticker"], r.get("name") or "") for r in dart], "mega": mega, "news": news}


def build_universe(core: list, adds: dict, max_total: int = UNIVERSE_MAX):
    """core + mã thêm (dart → mega → news), bỏ trùng, cắt ở max_total. → (danh sách, nguồn {mã: [..]}, bỏ, tên)."""
    order, sources, names = [], {}, {}
    for src, items in [("top", [(t, "") for t in core])] + [(s, adds.get(s) or []) for s in ("dart", "mega", "news")]:
        for tk, name in items:
            tk = str(tk).zfill(6)
            if tk in sources:
                if src not in sources[tk]:
                    sources[tk].append(src)
                continue
            sources[tk], names[tk] = [src], name or ""
            order.append(tk)
    keep = order[:max_total]
    dropped = [{"ticker": tk, "name": names.get(tk) or "", "source": sources[tk][0],
                "reason": f"vượt trần {max_total} mã"} for tk in order[max_total:]]
    return keep, {tk: sources[tk] for tk in keep}, dropped, names


def is_pref_or_spac(tk: str, *names) -> bool:
    """Cổ phiếu ưu đãi (mã không tận cùng 0) hoặc SPAC (tên 스팩 / 기업인수목적 / chữ SPAC đứng riêng)."""
    if str(tk)[-1:] != "0":
        return True
    for n in names:
        n = str(n or "")
        if "스팩" in n or "기업인수목적" in n or _SPAC_RE.search(n.upper()):
            return True
    return False


def dart_hard(r: dict) -> bool:
    """Công bố rủi ro CỨNG: chiều −1 và thuộc nhóm owner liệt kê ('…해제' +1, '유무상증자' 0, '…(철회)' 0 → không).
    Công bố của công ty con ('…(자회사의 주요경영사항)') không loại cứng công ty mẹ — chỉ trừ điểm + dòng rủi ro."""
    rpt = str(r.get("report") or "").replace(" ", "")
    return r.get("pol") == -1 and not _SUBSIDIARY_RE.search(rpt) and any(p in rpt for p in HARD_DART_PATTERNS)


def severe_news(items: list, name: str, today: _dt.date, relief: bool = False) -> list:
    """Tin trong RISK_DAYS ngày (trong 30 tin gần nhất) nêu tên mã (cả từ).
    relief=False → tin rủi ro nghiêm trọng (HARD_NEWS_KW) không có từ giải tỏa đi ngay sau từ khóa → loại cứng.
    relief=True → tin cần lưu ý (−4 điểm + dòng rủi ro): tin nghiêm trọng đã được giải tỏa ('거래정지 해제',
    '유상증자 철회', '…승소') hoặc tin kiện tụng (SOFT_NEWS_KW)."""
    out = []
    for it in items or []:
        t = str(it.get("title") or "")
        try:
            d = _dt.datetime.strptime(str(it.get("dt") or "")[:8], "%Y%m%d").date()
        except ValueError:
            continue
        if (today - d).days > RISK_DAYS or not name or not H._word_in(name, t):
            continue
        if any(k in t for k in HARD_NEWS_KW):
            if bool(NEWS_RELIEF_RE.search(t)) == relief:
                out.append(it)
        elif relief and any(k in t for k in SOFT_NEWS_KW):
            out.append(it)
    return out


# ============================================================================ điểm (thuần)
def _dart_pos_today(x: dict) -> Optional[dict]:
    pos = [d for d in x.get("dart_today") or [] if (d.get("pol") or 0) > 0 and (d.get("score") or 0) >= MIN_DART_SCORE]
    return max(pos, key=lambda d: d.get("score") or 0) if pos else None


def is_financial(r: dict) -> bool:
    return r.get("Nhóm") in AN.FIN_BUCKETS or r.get("Ngành") in SC.FIN_INDUSTRIES


def is_holding(r: dict) -> bool:
    """Nhóm Holdco (valuation.py: cần SOTP — app chưa làm tự động; P/B chỉ là tham chiếu thô)."""
    return r.get("Nhóm") == "Holdco"


def valuation_part(r: dict) -> tuple[float, float, Optional[float]]:
    """(V, phần trước hệ số tin cậy, hệ số). Chỉ dùng giá trị hợp lý pipeline CÔNG BỐ; không có → 0."""
    up = _num(r.get("Chênh %"))
    if not r.get("Giá trị hợp lý") or up is None:
        return 0.0, 0.0, None
    base = WEIGHTS["valuation"] * _clamp(up, 0.0, UPSIDE_FULL) / UPSIDE_FULL
    mult = CONF_MULT.get(r.get("Độ tin cậy"), CONF_MULT["Low"])
    return base * mult, base, mult


def quality_part(r: dict) -> tuple[float, float, float, float, bool]:
    """(Q, q1 điểm chất lượng, q2 F-score, q3 nợ, ngành tài chính)."""
    qs, f, de = _num(r.get("Điểm chất lượng")), _num(r.get("F-score")), _num(r.get("Nợ/VCSH"))
    q1 = 10 * qs / 100 if qs is not None else 0.0
    q2 = 6 * min(f, 8) / 8 if f is not None else 0.0
    fin = is_financial(r)
    if fin:
        q3 = 2.0                                       # nợ ngân hàng / bảo hiểm không so được — trung tính
    elif de is None or de < 0:
        q3 = 0.0
    else:
        q3 = 4.0 if de <= 1.0 else 2.0 if de <= 2.0 else 0.0
    return q1 + q2 + q3, q1, q2, q3, fin


def trend_part(rv: Optional[dict], rs) -> tuple[float, float, float]:
    """(T, phần điểm siêu cổ phiếu, phần RS). Không có nến đủ ~1 năm → 0."""
    if not rv:
        return 0.0, 0.0, 0.0
    tr = WEIGHTS["trend"] * 0.7 * (_num(rv.get("score")) or 0) / 100
    trs = WEIGHTS["trend"] * 0.3 * (_num(rs) or 0) / 99
    return tr + trs, tr, trs


def catalyst_part(x: dict, with_dart30: bool = True) -> tuple[float, dict]:
    nm = x.get("nm") or {}
    net = (nm.get("pos") or 0) - (nm.get("neg") or 0)
    c = {"c1": 8 if net >= 3 else 4 if net >= 1 else 0,
         "c2": 4 if x.get("hot") else 0,
         "c3": 6 if _dart_pos_today(x) else 0,
         "c4": 2 if x.get("mega") else 0,
         "c5": -4 if (x.get("relief") or (with_dart30 and x.get("dart_neg30"))) else 0}
    return float(_clamp(sum(c.values()), 0, WEIGHTS["catalyst"])), c


def composite(*parts: float) -> float:
    return round(sum(parts), 1)


def subscores(r: dict, x: dict) -> dict:
    """Điểm tổng hợp 0–100 của 1 mã đã định giá sâu (r = dòng deep_stage, x = số liệu tầng A + cờ)."""
    V, vb, mult = valuation_part(r)
    Q, q1, q2, q3, fin = quality_part(r)
    T, tr, trs = trend_part(x.get("rv"), (x.get("m") or {}).get("rs"))
    C, c = catalyst_part(x)
    return {"valuation": round(V, 1), "quality": round(Q, 1), "trend": round(T, 1), "catalyst": round(C, 1),
            "total": composite(V, Q, T, C),
            "detail": {"v_base": round(vb, 1), "conf_mult": mult, "q1": round(q1, 1), "q2": round(q2, 1),
                       "q3": round(q3, 1), "t_review": round(tr, 1), "t_rs": round(trs, 1), **c},
            "financial": fin}


def pre_score(cheap, x: dict) -> float:
    """Điểm SƠ BỘ 0–100 (chỉ để chọn mã định giá sâu, không hiện là điểm của mã): rẻ theo bội số thị trường + xu hướng
    + xúc tác (chưa có phần trừ DART 30 ngày)."""
    c = _num(cheap)
    cf = _clamp((1.5 - c) / 1.0, 0.0, 1.0) if c is not None else 0.0
    T = trend_part(x.get("rv"), (x.get("m") or {}).get("rs"))[0]
    C = catalyst_part(x, with_dart30=False)[0]
    # rẻ theo bội số mang ĐỦ trọng số định giá (trước đây một nửa): suất định giá sâu ưu tiên mã có cơ hội vào danh sách
    # chọn (cần chênh ≥ +10%), không dồn cho mã chỉ mạnh xu hướng/xúc tác rồi rơi vì giá đã cao
    vw = WEIGHTS["valuation"]
    return round((vw * cf + T + C) / (vw + WEIGHTS["trend"] + WEIGHTS["catalyst"]) * 100, 1)


def reasons_for(r: dict, x: dict, s: dict) -> list[str]:
    """≤ 4 lý do tự động, chỉ từ số liệu (không URL; tiêu đề ngoài cắt 70 ký tự)."""
    out = []
    m, g, nm, rv = x.get("m") or {}, x.get("g") or {}, x.get("nm") or {}, x.get("rv") or {}
    c = s["detail"]
    if s["valuation"] >= 10:
        out.append(f"Giá {_vn(r.get('Giá'))} thấp hơn giá trị hợp lý {_vn(r.get('Giá trị hợp lý'))} "
                   f"({_pct(r.get('Chênh %'))}) — độ tin cậy {CONF_VI.get(r.get('Độ tin cậy'), r.get('Độ tin cậy'))}")
    grade = r.get("Chất lượng TS")
    if grade in ("A", "B") or s["quality"] >= 14:
        f = _num(r.get("F-score"))
        t = (f"Chất lượng tài sản hạng {grade or '—'} ({_vn(r.get('Điểm chất lượng'))}/100) · F-score "
             f"{int(f) if f is not None else '—'}/8")
        de = _num(r.get("Nợ/VCSH"))
        if not s["financial"] and de is not None:
            t += f" · nợ/VCSH {_vn(de * 100)}%"
        out.append(t)
    if s["trend"] >= 15 and m:
        out.append(f"Xu hướng: {m.get('chart_pass')}/8 tiêu chí Trend Template · RS {m.get('rs')} · {m.get('stage')} · "
                   f"hạng {rv.get('grade')} ({rv.get('score')}/100)")
    ry, ny = g.get("rev_yoy"), g.get("np_yoy")
    if (ry is not None and ry >= 25) or (ny is not None and ny >= 25):
        qp = str(g.get("q_period") or "")
        qp = f"{qp[:4]}.{qp[4:6]}" if len(qp) >= 6 and qp[:6].isdigit() else qp or "—"
        out.append(f"Tăng trưởng quý {qp}: DT {_gp(ry)} · LN {_gp(ny)} so cùng kỳ")
    dp = _dart_pos_today(x)
    if c["c3"] and dp:
        out.append(f"Công bố DART hôm nay: {dp.get('label')}")
    if c["c2"] and x.get("hot"):
        out.append(f"Tin nổi bật hôm nay: “{_title(x['hot'].get('title'))}”")
    if c["c4"] and x.get("mega"):
        rank, t = x["mega"][0]
        out.append(f"Thuộc xu hướng lớn đang dẫn dắt: {t.get('icon', '')} {t.get('name')} "
                   f"({_vn(t.get('chg'), 2, True)}% hôm nay, #{rank})")
    if c["c1"]:
        out.append(f"{nm.get('pos', 0)} tin tích cực / {nm.get('neg', 0)} tiêu cực trong 30 tin gần nhất")
    if not c["c3"] and x.get("dart_pos30"):
        d = x["dart_pos30"][0]
        out.append(f"Công bố DART 30 ngày: {d.get('label')} ({_ddmm(d.get('date'))})")
    return out[:4]


def risks_for(r: dict, x: dict, s: dict) -> list[str]:
    """≤ 4 rủi ro tự động, chỉ từ số liệu."""
    out = []
    m, rv = x.get("m") or {}, x.get("rv") or {}
    up = _num(r.get("Chênh %"))
    if not r.get("Giá trị hợp lý"):
        st = str(r.get("Trạng thái") or "").split(" — ", 1)[-1] or "không công bố"
        out.append(f"Chưa có giá trị hợp lý qua cổng số ({st}) — không cộng điểm định giá")
    else:
        if r.get("Độ tin cậy") == "Low":
            out.append("Định giá tin cậy Thấp")
        if up is not None and up <= 0:
            out.append(f"Giá đang cao hơn/ngang giá trị ước tính ({_pct(up)})")
    if str(m.get("stage") or "").startswith("🔥"):
        out.append(f"Đã chạy xa: {'; '.join(m.get('stage_why') or [])} — không đuổi giá")
    if s["financial"]:
        out.append("Ngành tài chính: chất lượng tài sản (nợ xấu, dự phòng) chưa được chấm — đọc thuyết minh")
    if is_holding(r):
        out.append("Công ty holding: app chưa định giá SOTP từng khoản nắm giữ (chiết khấu holding Hàn 30–60%) — giá trị "
                   "hợp lý chỉ là tham chiếu thô")
    grade = r.get("Chất lượng TS")
    if grade == "D" or str(r.get("Kết luận") or "").startswith("🔴 Rủi ro"):
        out.append(f"Rủi ro chất lượng tài sản (hạng {grade or '—'})")
    for d in (x.get("dart_neg30") or [])[:1]:
        out.append(f"Công bố DART 30 ngày: {d.get('label')} ({_ddmm(d.get('date'))})")
    for it in (x.get("relief") or [])[:1]:
        out.append(f"Tin cần lưu ý: “{_title(it.get('title'))}”")
    for w in (x.get("toss_warn") or [])[:1]:
        out.append(f"Sàn cảnh báo: {w}")
    de = _num(r.get("Nợ/VCSH"))
    if not s["financial"] and de is not None and de > 2.0:
        out.append(f"Nợ/VCSH {_vn(de * 100)}% > 200%")
    if not m:
        out.append("Chưa đủ ~1 năm giá — không chấm xu hướng")
    if rv.get("cons"):
        out.append(str(rv["cons"][0]))
    return out[:4]


def rank_picks(items: list[dict]) -> list[dict]:
    """Xếp: tổng ↓, định giá ↓, vốn hóa ↓; gán rank 1…"""
    items = sorted(items, key=lambda p: (-p["scores"]["total"], -p["scores"]["valuation"], -(p.get("_cap") or 0)))
    for i, p in enumerate(items, 1):
        p["rank"] = i
    return items


def not_pick_reason(p: dict) -> Optional[str]:
    """Lý do mã KHÔNG được vào top 10 (vẫn có thể ở danh sách theo dõi) — cùng điều kiện với bot săn (bot_hunt.aggregate:
    có giá trị hợp lý, chênh > 0), kết luận trang 🧮 và trang 🚀 (loại mã 'đã chạy xa'). None = đủ điều kiện."""
    if not p.get("fair"):
        return "chưa có giá trị hợp lý qua cổng số"
    if (p.get("upside_pct") or 0) <= 0:
        return "giá cao hơn/ngang giá trị ước tính"
    v = str(p.get("verdict") or "")
    if v.startswith("🔴"):
        return f"kết luận 🧮: {_title(v)}"
    if str(p.get("stage") or "").startswith("🔥"):
        return "đã chạy xa — không đuổi giá"
    if (p.get("upside_pct") or 0) < MIN_UPSIDE_PICK:
        return f"chênh chỉ {_pct(p.get('upside_pct'))} (< +{MIN_UPSIDE_PICK:.0f}%) — chưa đủ biên an toàn"
    tot = ((p.get("scores") or {}).get("total"))
    if tot is not None and tot < MIN_TOTAL_PICK:
        return f"điểm tổng {_vn(tot, 1)} < {MIN_TOTAL_PICK:.0f}"
    return None


def split_picks(ranked: list[dict]) -> tuple[list[dict], list[dict]]:
    """Top 10 = mã đủ điều kiện điểm cao nhất; theo dõi = mã đủ điều kiện kế tiếp, rồi mã không đủ điều kiện (kèm lý do).
    Hạng đánh liền 1…20 qua cả hai danh sách."""
    for p in ranked:
        p["not_pick_reason"] = not_pick_reason(p)
    elig = [p for p in ranked if not p["not_pick_reason"]]
    rest = [p for p in ranked if p["not_pick_reason"]]
    picks, watch = elig[:N_PICKS], (elig[N_PICKS:] + rest)[:N_WATCH]
    for i, p in enumerate(picks + watch, 1):
        p["rank"] = i
    return picks, watch


def make_pick(tk: str, x: dict, r: dict, s: dict, market: str = "") -> dict:
    m, g, nm, rv = x.get("m") or {}, x.get("g") or {}, x.get("nm") or {}, x.get("rv") or {}
    fair = _num(r.get("Giá trị hợp lý")) or None
    up = _num(r.get("Chênh %"))
    gp = G.score_pct(G.growth_criteria(g)) if g else None
    hot = x.get("hot")
    return {
        "rank": None, "ticker": tk, "name": x.get("name") or r.get("Tên") or tk, "market": market,
        "industry": r.get("Ngành") or "", "bucket": r.get("Nhóm"),
        "price": _num(r.get("Giá")), "fair": round(fair) if fair else None,
        "upside_pct": round(up, 1) if (fair and up is not None) else None,
        "confidence": r.get("Độ tin cậy"), "valuation_status": r.get("Trạng thái"), "verdict": r.get("Kết luận"),
        "quality_grade": r.get("Chất lượng TS"), "quality_score": _num(r.get("Điểm chất lượng")),
        "fscore": _num(r.get("F-score")), "debt_equity": _r(r.get("Nợ/VCSH"), 3),
        "current_ratio": _r(r.get("Thanh toán hiện hành"), 2),
        "super_score": rv.get("score"), "super_grade": rv.get("grade"),
        "label": G.label(m["chart_pass"], gp, m.get("rs"), m.get("stage") or "🌱 Sớm") if m else "—",
        "stage": m.get("stage"), "stage_why": list(m.get("stage_why") or []), "rs": m.get("rs"),
        "chart_pass": m.get("chart_pass"), "near_pivot": m.get("near_pivot"),
        "rev_yoy": _jg(g.get("rev_yoy")), "np_yoy": _jg(g.get("np_yoy")), "q_period": g.get("q_period"),
        "news_pos30": nm.get("pos"), "news_neg30": nm.get("neg"),
        "mega": [{"key": t["key"], "name": t["name"], "icon": t.get("icon"), "rank": rk, "chg": _r(t.get("chg"), 2)}
                 for rk, t in x.get("mega") or []],
        "dart_today": [{"label": d.get("label"), "pol": d.get("pol"), "score": d.get("score"),
                        "url": GD.safe_url(d.get("url"))} for d in x.get("dart_today") or []],
        "dart_30d_negative": [{"date": d.get("date"), "label": d.get("label")} for d in x.get("dart_neg30") or []],
        "hot_news": ({"title": _title(hot.get("title")), "score": hot.get("score"), "url": GD.safe_url(hot.get("url"))}
                     if hot else None),
        "toss_warn": list(x.get("toss_warn") or []),
        "scores": {k: s[k] for k in ("valuation", "quality", "trend", "catalyst", "total")},
        "score_detail": dict(s["detail"]),
        "reasons": reasons_for(r, x, s), "risks": risks_for(r, x, s),
        "flags": {"financial_caveat": s["financial"], "holding_caveat": is_holding(r),
                  "low_confidence": r.get("Độ tin cậy") == "Low",
                  "extended": str(m.get("stage") or "").startswith("🔥"), "no_fair": not fair},
        "not_pick_reason": None,
        "data_warn": r.get("Cảnh báo dữ liệu") or "", "sources": r.get("Nguồn dữ liệu") or "",
        "universe_sources": list(x.get("sources") or []), "pre_score": x.get("pre"),
        "app_url": BH.APP_URL + "/Dinh_gia",
    }


def _warn_list(r: dict) -> list[str]:
    return [w.strip() for w in str(r.get("Cảnh báo dữ liệu") or "").split(";") if w.strip()]


# ============================================================================ quét (mạng)
def _set_news(x: dict, items: list, today: _dt.date) -> list:
    """Gắn 30 tin gần nhất vào x (điểm tin, review, tin cần lưu ý) → tin rủi ro nghiêm trọng (loại cứng)."""
    x["items"] = items
    x["nm"] = G.news_metrics(items)
    x["rv"] = G.review(x["m"], x["g"], x["nm"]) if x.get("m") else None
    x["relief"] = severe_news(items, x["name"], today, relief=True)
    return severe_news(items, x["name"], today)


def scan(now: _dt.datetime, snap: dict, max_deep: int = MAX_DEEP, t0: Optional[float] = None,
         meter: Optional[DartMeter] = None, progress=_say) -> dict:
    """Danh sách gốc → tầng A → kiểm rủi ro → tầng B → điểm. Mọi nguồn gọi qua thuộc tính module lúc chạy (test thay được).
    meter: bộ đếm DART tạo TRƯỚC collect_market (để tính cả công bố hôm nay vào trần của lượt chạy)."""
    import screener
    t0 = _mono() if t0 is None else t0
    meter = meter or DartMeter()
    dart_cap = _env_int("DAILY_PICK_DART_CAP", DART_CAP, 0, 5000)
    n_top = _env_int("DAILY_PICK_UNIVERSE", UNIVERSE_TOP, 10, 400)
    reg = screener.TickerRegistry()
    rdf = reg.df
    reg_kr = {t: n for t, n in zip(rdf["ticker"], rdf["name_kr"]) if isinstance(n, str)}
    reg_en = {t: n for t, n in zip(rdf["ticker"], rdf["name_en"]) if isinstance(n, str)}
    reg_mk = {t: n for t, n in zip(rdf["ticker"], rdf["market"]) if isinstance(n, str)}
    problems, warns, fatal = [], [], []
    excluded: dict = {}                      # mã → (mã lý do, giải thích); mỗi mã chỉ một lý do (lý do đầu tiên)

    def excl(tk, code, why=""):
        excluded.setdefault(tk, (code, str(why)[:140]))

    # ---- ① danh sách gốc
    progress(f"① Danh sách gốc: top {n_top} vốn hóa + mã từ DART / xu hướng lớn / tin nóng…")
    core = [str(t).zfill(6) for t in SC.top_by_cap("ALL", n_top, reg)]
    # mẫu số cổng 80% = số mã YÊU CẦU (như bot_hunt), không phải số Naver trả về — top vốn hóa lỗi giữa chừng trả
    # danh sách thiếu / rỗng thì cổng phải bắt được
    n_req = n_top - sum(1 for t in core if is_pref_or_spac(t, reg_kr.get(t), reg_en.get(t)))
    cap_total = max(UNIVERSE_MAX, len(core))
    universe, sources, dropped, add_names = build_universe(core, additions(snap), cap_total + FETCH_EXTRA)
    for d in dropped:
        d["reason"] = f"vượt trần {cap_total} mã"
    core_set = set(core)
    fetch_list = []
    for tk in universe:
        if is_pref_or_spac(tk, reg_kr.get(tk), reg_en.get(tk), add_names.get(tk)):
            excl(tk, "uu_dai_spac", reg_kr.get(tk) or add_names.get(tk) or tk)
        else:
            fetch_list.append(tk)
    progress(f"① Giá, P/E, P/B {len(fetch_list)} mã (Naver)…")
    rows, unresolved = screener.fetch_many(fetch_list, registry=reg, prefer="naver")
    gone = set()                             # mã thêm bị bỏ khỏi danh sách quét
    for q in unresolved:
        gone.add(str(q))
        dropped.append({"ticker": str(q), "name": add_names.get(str(q)) or "", "source": (sources.get(str(q)) or ["?"])[0],
                        "reason": "không có trong danh mục mã"})
    by_tk: dict = {}
    for r in rows:
        tk = r["ticker"]
        if SC.no_market_data(r):
            excl(tk, "khong_du_lieu_thi_truong", r.get("note") or "không có giá")
        elif "top" not in sources.get(tk, ["top"]) and (_num(r.get("market_cap")) or 0) < MIN_ADD_CAP:
            gone.add(tk)
            dropped.append({"ticker": tk, "name": r.get("name") or "", "source": sources[tk][0],
                            "reason": "vốn hóa < 1.000 tỷ KRW"})
            continue
        by_tk[tk] = r
    # trần cắt SAU khi lọc vốn hóa: mã DART / tin vốn hóa nhỏ không chiếm chỗ của mã xu hướng lớn / tin đứng sau
    live = [tk for tk in universe if tk in by_tk and tk not in excluded]
    for tk in live[cap_total:]:
        gone.add(tk)
        r = by_tk.pop(tk)
        dropped.append({"ticker": tk, "name": r.get("name") or add_names.get(tk) or "",
                        "source": sources[tk][0], "reason": f"vượt trần {cap_total} mã"})
    core_rows = [r for r in rows if r["ticker"] in core_set]
    names = {tk: reg_kr.get(tk) or add_names.get(tk) or tk for tk in universe}
    names.update({r["ticker"]: reg_kr.get(r["ticker"]) or r.get("name") or names.get(r["ticker"]) or r["ticker"]
                  for r in rows})
    universe = [tk for tk in universe if tk not in gone]
    scan_tks = [tk for tk in by_tk if tk not in excluded]

    # ---- ② tầng A
    progress(f"② Tầng A: nến ngày, BCTC, tin tức {len(scan_tks)} mã (Naver)…")

    def _safe(fn, *a):
        try:
            return fn(*a)
        except Exception:
            return None

    def _one(tk):
        if _elapsed_min(t0) > DEADLINE_MIN:          # quá giờ: không gọi thêm (mã này tính là thiếu nến)
            return {"late": True}
        d = _safe(G.fetch_daily, tk) or {}
        return {"daily_ok": bool(d.get("close")), "m": _safe(G.chart_metrics, d) if d else None,
                "fin": _safe(FIN.fetch_financials, tk), "items": _safe(G.fetch_news, tk, 30)}

    A = G.parallel_map(_one, scan_tks, workers=5,
                       progress=lambda d, n: progress(f"   tầng A {d}/{n}") if d % 50 == 0 or d == n else None)
    mets, n_fail_daily, n_short, n_fail_fin, n_fail_news = {}, 0, 0, 0, 0
    n_late = sum(1 for tk in scan_tks if (A.get(tk) or {}).get("late"))
    if n_late:
        problems.append(f"Tầng A quá {DEADLINE_MIN} phút — {n_late} mã không quét")
    for tk in scan_tks:
        a = A.get(tk) or {}
        if a.get("late"):
            continue
        if not a.get("daily_ok"):
            n_fail_daily += 1
        elif not a.get("m"):
            n_short += 1
        else:
            mets[tk] = a["m"]
        n_fail_fin += 0 if FIN.fin_complete(a.get("fin")) else 1
        n_fail_news += 0 if a.get("items") else 1
    G.assign_rs(mets)                         # RS xếp trong chính danh sách quét (ref=None)
    for m in mets.values():
        G.finalize_chart(m, 70)
        m["stage"], m["stage_why"] = G.stage_of(m)
        m["meta"] = dict(META_UNKNOWN)        # meta chưa xác định → 7/15 trong review (như trang 🚀)

    hot_of: dict = {}
    for n in snap.get("news") or []:          # đã lọc điểm ≥ 60, ≤ 24 giờ, xếp điểm ↓
        if (n.get("pol") or 0) > 0:
            for t in n.get("stocks") or []:
                hot_of.setdefault(t, n)
    dart_of: dict = {}
    for d in snap.get("dart_rows") or []:
        dart_of.setdefault(d["ticker"], []).append(d)
    mega_of: dict = {}
    for rank, t in enumerate(snap.get("lead") or [], 1):
        if (t.get("chg") or 0) > 0:
            for s in (snap.get("members") or {}).get(t["key"]) or []:
                mega_of.setdefault(s["ticker"], []).append((rank, t))

    today = GD.today_kst()
    info: dict = {}
    for tk in scan_tks:
        a = A.get(tk) or {}
        x = {"ticker": tk, "name": names[tk], "m": mets.get(tk), "g": G.growth_metrics(a.get("fin") or {}),
             "hot": hot_of.get(tk), "dart_today": dart_of.get(tk) or [], "mega": mega_of.get(tk) or [],
             "dart_neg30": [], "dart_pos30": [], "toss_warn": [], "sources": sources.get(tk) or []}
        hard_n = _set_news(x, a.get("items") or [], today)
        info[tk] = x
        hard_d = [d for d in x["dart_today"] if dart_hard(d)]
        if hard_d:
            excl(tk, "dart_rui_ro_30n", f"{hard_d[0].get('label')} ({_ddmm(hard_d[0].get('date'))})")
            continue
        if hard_n:
            excl(tk, "tin_rui_ro_30n", f"“{_title(hard_n[0].get('title'))}”")

    cheap = {c["Mã"]: c["Điểm rẻ"] for c in SC.cheap_stage([by_tk[t] for t in scan_tks], 1e9, 1e9, 0.0, False)}
    for tk, x in info.items():
        x["cheap"] = cheap.get(tk)
        x["pre"] = pre_score(x["cheap"], x)
    cands = sorted((t for t in info if t not in excluded),
                   key=lambda t: (-info[t]["pre"], -(_num(by_tk[t].get("market_cap")) or 0)))

    # ---- ③ kiểm rủi ro 30 ngày → chọn mã định giá sâu
    progress(f"③ Kiểm công bố DART 30 ngày theo điểm sơ bộ (tối đa {max_deep + RISK_CHECK_EXTRA} mã)…")
    use_toss = os.environ.get("DAILY_PICK_TOSS", "0") == "1"     # khóa Toss của anh: chỉ dùng khi bật rõ ràng
    limit = max_deep + RISK_CHECK_EXTRA
    admitted: list = []
    n_checked = n_risk_err = n_news_err = i = 0
    toss_err = None

    def _go():
        return i < len(cands) and n_checked < limit and _elapsed_min(t0) <= DEADLINE_MIN

    while len(admitted) < max_deep and _go():
        batch = []
        while len(batch) < max_deep - len(admitted) and _go():
            tk = cands[i]
            i += 1
            n_checked += 1
            if not info[tk]["items"]:                    # G.fetch_news trả [] cả khi lỗi → lấy lại một lần
                hard_n = _set_news(info[tk], _safe(G.fetch_news, tk, 30) or [], today)
                if not info[tk]["items"]:
                    n_news_err += 1
                    excl(tk, "chua_kiem_duoc_rui_ro", "không lấy được tin 30 ngày (Naver)")
                    continue
                if hard_n:
                    excl(tk, "tin_rui_ro_30n", f"“{_title(hard_n[0].get('title'))}”")
                    continue
            rows30, err = company_disclosures(tk, RISK_DAYS)
            if err:
                n_risk_err += 1
                excl(tk, "chua_kiem_duoc_rui_ro", err)
                continue
            hard = [d for d in rows30 if dart_hard(d)]
            if hard:
                excl(tk, "dart_rui_ro_30n", f"{hard[0].get('label')} ({_ddmm(hard[0].get('date'))})")
                continue
            info[tk]["dart_neg30"] = [d for d in rows30 if d.get("pol") == -1]
            info[tk]["dart_pos30"] = [d for d in rows30 if (d.get("pol") or 0) > 0]
            batch.append(tk)
        if batch and use_toss and toss_err is None:
            _, tw, terr = G.toss_overlay(batch)          # chỉ lấy cảnh báo — giá luôn là Naver
            if terr:
                toss_err = terr
            for tk in batch:
                w = list((tw or {}).get(tk) or [])
                if not w:
                    continue
                x = info[tk]
                x["toss_warn"] = w
                hw = [s for s in w if s in HARD_TOSS]
                if hw:
                    excl(tk, "canh_bao_san", ", ".join(hw))
                elif x.get("m"):
                    x["rv"] = G.review(x["m"], x["g"], x["nm"], 25, 25, w)   # −15 như trang 🚀
        admitted += [t for t in batch if t not in excluded]
    if _elapsed_min(t0) > DEADLINE_MIN and len(admitted) < max_deep and i < len(cands):
        problems.append(f"Kiểm rủi ro dừng ở phút {DEADLINE_MIN} — {len(cands) - i} mã chưa kiểm")
    if not use_toss:
        warns.append("Không kiểm cảnh báo sàn qua Toss (DAILY_PICK_TOSS chưa bật) — 투자경고 chỉ bắt qua tiêu đề tin")
    elif toss_err:
        warns.append(f"Không kiểm được cảnh báo sàn qua Toss: {GD.redact(toss_err)[:120]}")

    # ---- ④ tầng B: định giá sâu (quy trình 🧮), trần DART + thời gian
    a_, feeds, rf = valuation_inputs(progress)
    rows_by_tk = {r["ticker"]: r for r in rows}
    results: dict = {}
    skipped, stopped, n_deep = [], None, 0
    # beta của MỌI mã cần nến tuần KOSPI: lỗi là lỗi chung cả lượt, không để thành ❌ Beta của từng mã (1 lượt Naver)
    if admitted and len(screener.fetch_weekly_closes("KOSPI")) < 30:
        fatal.append("không lấy được nến tuần KOSPI (Naver) — không tính được beta, không định giá sâu")
        stopped = "thiếu nến tuần KOSPI"
        skipped += [{"ticker": t, "name": info[t]["name"], "why": "thiếu nến tuần KOSPI (Naver)"} for t in admitted]
    for ci in range(0, len(admitted) if not stopped else 0, DEEP_CHUNK):
        chunk = admitted[ci:ci + DEEP_CHUNK]
        room = dart_cap - meter.used()
        k = min(len(chunk), max(room, 0) // DART_WORST_PER_TICKER)
        why = None
        if meter.rolled:
            stopped, why = "qua 0 giờ KST", "qua 0 giờ KST — bộ đếm DART ngày về 0, dừng để giữ trần lượt chạy"
        elif _elapsed_min(t0) > DEADLINE_MIN:
            stopped, why = "hết thời gian", f"hết thời gian (quá {DEADLINE_MIN} phút)"
        elif k <= 0:
            stopped, why = "hết trần DART", f"hết trần DART của lượt chạy ({dart_cap} lượt)"
        else:
            ok_b, bwhy = D.budget_allows(k * DART_WORST_PER_TICKER)
            if not ok_b:
                stopped, why = "hết hạn mức DART trong ngày", bwhy
        if why:
            skipped += [{"ticker": t, "name": info[t]["name"], "why": why} for t in admitted[ci:]]
            break
        progress(f"④ Định giá sâu {ci + 1}–{ci + k}/{len(admitted)} (quy trình 🧮)…")
        for r in SC.deep_stage(chunk[:k], rows_by_tk, rows, a_, reg, feeds=feeds):
            results[r["Mã"]] = r
        n_deep += k
        if k < len(chunk):
            stopped = "hết trần DART"
            skipped += [{"ticker": t, "name": info[t]["name"], "why": f"hết trần DART của lượt chạy ({dart_cap} lượt)"}
                        for t in admitted[ci + k:]]
            break
    for tk, r in results.items():             # dòng lỗi / có ❌ (trừ ❌ Rf chung cả lượt) → không xếp hạng
        if BH._errored(r):
            excl(tk, "loi_du_lieu_dinh_gia", r.get("Kết luận") or "lỗi định giá")
            continue
        bad = [w for w in _warn_list(r) if w not in RUN_LEVEL_WARNS]
        if bad:
            excl(tk, "loi_du_lieu_dinh_gia", "; ".join(bad))

    # ---- ⑤ điểm tổng hợp
    items = []
    for tk, r in results.items():
        if tk in excluded or tk not in info:
            continue
        s = subscores(r, info[tk])
        p = make_pick(tk, info[tk], r, s, reg_mk.get(tk, ""))
        p["_cap"] = _num(by_tk[tk].get("market_cap"))
        items.append(p)
    ranked = rank_picks(items)
    for p in ranked:
        p.pop("_cap", None)
    picks, watch = split_picks(ranked)

    # ---- ghi chú lượt chạy
    n_chart = len(mets)
    if not rf["live"]:
        warns.append(f"{rf['note']} — mọi kết quả lần này tin cậy Thấp")
    fails = [f"{n} {t}" for n, t in ((n_fail_daily, "mã không có nến ngày"), (n_short, "mã chưa đủ ~1 năm giá"),
                                     (n_fail_fin, "mã thiếu BCTC Naver"), (n_fail_news, "mã không có tin / lỗi tin"))
             if n]
    if fails:
        warns.append("Naver: " + ", ".join(fails))
    if unresolved:
        warns.append(f"{len(unresolved)} mã thêm không có trong danh mục mã")
    if (snap.get("dart_meta") or {}).get("truncated"):
        warns.append("Công bố DART hôm nay nhiều — chỉ đọc phần mới nhất")
    rs_basis = f"RS xếp trong danh sách quét ({n_chart} mã, nghiêng vốn hóa lớn) — không phải toàn sàn"
    warns.append(rs_basis)
    for e in snap.get("errors") or []:
        problems.append(f"Thiếu dữ liệu thị trường — {e}")
    if stopped:
        problems.append(f"Dừng định giá sâu sớm ({stopped}): {len(skipped)} mã chưa định giá"
                        + (" — bộ nhớ DART còn trống, chạy một lần với DAILY_PICK_DART_CAP=600 để nạp"
                           if stopped == "hết trần DART" else ""))
    if not picks:
        problems.append("không mã nào đạt")
    dart_used = meter.used()
    if meter.rolled:
        warns.append("Lượt chạy qua 0 giờ KST — số lượt DART là cận dưới (bộ đếm ngày về 0)")
    return {
        "now": now, "t0": t0, "dart_cap": dart_cap, "market": snap, "fatal": fatal,
        "session_date": (_session_date(snap.get("indices")) or today).isoformat(),
        "market_status": (_kospi_row(snap.get("indices")) or {}).get("status"),
        "core": core, "n_req": n_req, "rows": rows, "core_rows": core_rows,
        "universe": {"n_core_requested": len(core),
                     "n_core_data": sum(1 for r in core_rows if not SC.no_market_data(r)),
                     "n_added": {s: sum(1 for t in universe if sources[t][0] == s) for s in ("dart", "mega", "news")},
                     "n_total": len(universe), "n_dropped": len(dropped), "dropped": dropped[:50]},
        "stage_a": {"n_scanned": len(scan_tks), "n_chart": n_chart, "n_short": n_short, "n_fail_daily": n_fail_daily,
                    "n_fail_fin": n_fail_fin, "n_fail_news": n_fail_news},
        "stage_b": {"n_risk_checked": n_checked, "n_risk_errors": n_risk_err, "n_news_errors": n_news_err,
                    "n_admitted": len(admitted),
                    "n_deep": n_deep, "n_errored": sum(1 for r in results.values() if BH._errored(r)),
                    "dart_used": dart_used, "dart_cap": dart_cap, "stopped": stopped,
                    "skipped": skipped},
        "results": results, "excluded": excluded, "names": names, "info": info,
        "picks": picks, "watchlist": watch, "rf": rf, "rs_basis": rs_basis,
        "run_problems": problems, "data_warnings": warns,
    }


# ============================================================================ cổng sức khỏe + export
def health(out: dict) -> tuple[bool, list[str]]:
    """Lượt chạy có đủ dữ liệu để ghi không (bot_hunt._health + chỉ số KOSPI, nến ngày, kiểm rủi ro DART / tin, nến tuần
    KOSPI, ❌ chung cả lượt). Lỗi nguồn chung không được trông như 'hôm nay không mã nào đạt'."""
    _, why = BH._health({"meta": {"n_deep": out["stage_b"]["n_deep"]}, "rows": out["core_rows"],
                         "results": out["results"]}, n_req=out["n_req"])
    why = list(why) + list(out.get("fatal") or [])
    if not _kospi_row((out.get("market") or {}).get("indices")):
        why.append("không lấy được chỉ số KOSPI (Naver) — không xác định được phiên")
    sa, sb = out["stage_a"], out["stage_b"]
    if sa["n_scanned"] and sa["n_chart"] < MIN_CHART_SHARE * sa["n_scanned"]:
        why.append(f"chỉ {sa['n_chart']}/{sa['n_scanned']} mã có đủ nến ngày (Naver lỗi?)")
    if sb["n_risk_checked"] and sb["n_risk_errors"] > MAX_RISK_ERR_SHARE * sb["n_risk_checked"]:
        why.append(f"{sb['n_risk_errors']}/{sb['n_risk_checked']} mã không kiểm được công bố DART 30 ngày (DART lỗi?)")
    if sb["n_risk_checked"] and sb.get("n_news_errors", 0) > MAX_RISK_ERR_SHARE * sb["n_risk_checked"]:
        why.append(f"{sb['n_news_errors']}/{sb['n_risk_checked']} mã không lấy được tin 30 ngày (Naver lỗi?)")
    res = out["results"]
    if len(res) >= RUN_WIDE_MIN_N:
        cnt = collections.Counter(w for r in res.values() for w in set(_warn_list(r)) if w not in RUN_LEVEL_WARNS)
        why += [f"❌ chung cả lượt: {w} ({n}/{len(res)} mã)" for w, n in cnt.most_common()
                if n >= RUN_WIDE_SHARE * len(res)]
        n_bad = sum(1 for tk, (code, _) in out["excluded"].items() if code == "loi_du_lieu_dinh_gia" and tk in res)
        if n_bad > MAX_DATA_EXCL_SHARE * len(res):
            why.append(f"{n_bad}/{len(res)} mã định giá sâu bị loại vì ❌ dữ liệu / lỗi định giá")
    return (not why, why)


def top_trends(snap: dict) -> list[dict]:
    out, used = [], set()
    for rank, t in enumerate(snap.get("lead") or [], 1):
        mv = [s for s in (snap.get("movers") or {}).get(t["key"]) or []
              if s.get("chg") is not None and s.get("ticker") not in used][:3]
        used.update(s.get("ticker") for s in mv)
        out.append({"rank": rank, "key": t["key"], "name": t["name"], "icon": t.get("icon"), "chg": _r(t.get("chg"), 2),
                    "rise": t.get("rise"), "total": t.get("total"),
                    "movers": [{"ticker": s.get("ticker"), "name": s.get("name"), "chg": _r(s.get("chg"), 2)}
                               for s in mv]})
    return out


def export_payload(out: dict, ledger: Optional[dict] = None, ledger_sum: Optional[dict] = None) -> dict:
    snap = out["market"]
    counts = collections.Counter(code for code, _ in out["excluded"].values())
    examples: dict = {}
    for tk, (code, why) in out["excluded"].items():
        lst = examples.setdefault(code, [])
        if len(lst) < 5:
            lst.append({"ticker": tk, "name": (out.get("names") or {}).get(tk) or tk, "why": why})
    rf = out["rf"]
    payload = {
        "schema": "daily_pick/1", "method_version": METHOD_VERSION, "run_status": "ok",
        "run_problems": list(out["run_problems"]), "data_warnings": list(out["data_warnings"]),
        "at": out["now"].strftime("%d/%m/%Y %H:%M"), "session_date": out["session_date"],
        "market_status": out["market_status"], "runtime": _mmss(_mono() - out["t0"]),
        "title": TITLE, "disclaimer": DISCLAIMER,
        "rf": rf.get("value"), "rf_live": bool(rf.get("live")), "rf_note": rf.get("note") or "",
        "method": {"weights": dict(WEIGHTS), "conf_mult": dict(CONF_MULT), "upside_full": UPSIDE_FULL,
                   "rs_basis": out["rs_basis"], "formula_vi": FORMULA_VI,
                   "notes": ["meta chưa xác định → 7/15 trong điểm siêu cổ phiếu (như trang 🚀 khi không quét toàn sàn)",
                             "tin = tối đa 30 tin gần nhất của mã (mã nhiều tin: cửa sổ ngắn hơn 30 ngày, có khi 1–3 "
                             "ngày); tin rủi ro chỉ xét tin ≤ 30 ngày trong số đó",
                             "điểm siêu cổ phiếu đã gồm 10/100 cho tin tức → tin tức vào phần Xu hướng ~1,75/100",
                             "giá trị hợp lý chỉ lấy từ quy trình 🧮 (cổng số giữ nguyên); không công bố → 0 điểm định giá",
                             "top 10 chỉ nhận mã có giá trị hợp lý, chênh ≥ +10%, kết luận 🧮 không 🔴, chưa 🔥 'đã chạy "
                             "xa' (như bot săn + trang 🚀) và điểm tổng ≥ 40 — có thể ít hơn 10 mã; mã khác → danh "
                             "sách theo dõi với not_pick_reason",
                             "tin kiện tụng ('소송' / '피소') trong tiêu đề chỉ là lưu ý (−4); công bố DART '소송등의제기' "
                             "vẫn loại cứng; công bố của công ty con (자회사 / 종속회사) chỉ trừ điểm",
                             "công ty holding: giá trị hợp lý chỉ là tham chiếu thô (app chưa làm SOTP)",
                             "Rf không lấy trực tiếp → mọi kết quả Low (× 0,5)",
                             "trọng số CHƯA backtest — sổ theo dõi là phép thử; đổi trọng số → tăng method_version",
                             "sổ theo dõi: giá vào = đóng cửa phiên kế tiếp; chạy lại trong phiên giữ lần ghi đầu",
                             "điểm sơ bộ (pre_score) chỉ dùng để chọn mã định giá sâu"]},
        "market": {"indices": snap.get("indices") or [],
                   "trends": [{k: (_r(t.get(k), 2) if k in ("chg", "breadth", "best_chg") else t.get(k))
                               for k in ("key", "name", "icon", "chg", "breadth", "rise", "total", "best", "best_chg")}
                              for t in snap.get("trends") or []],
                   "top_trends": top_trends(snap),
                   "hot_news": [{"title": _title(n.get("title")), "kind": n.get("kind"), "score": n.get("score"),
                                 "stocks": list(n.get("stocks") or []), "url": GD.safe_url(n.get("url"))}
                                for n in (snap.get("news") or [])[:8]],
                   "dart_today": [{"ticker": d.get("ticker"), "name": d.get("name"), "label": d.get("label"),
                                   "pol": d.get("pol"), "score": d.get("score"), "url": GD.safe_url(d.get("url"))}
                                  for d in (snap.get("dart") or [])[:10]],
                   "dart_meta": snap.get("dart_meta") or {}, "errors": list(snap.get("errors") or [])},
        "universe": out["universe"], "stage_a": out["stage_a"], "stage_b": out["stage_b"],
        "picks": out["picks"], "watchlist": out["watchlist"],
        "excluded": {"counts": {c: counts[c] for c in EXCL_LABELS if counts.get(c)}, "labels": dict(EXCL_LABELS),
                     "examples": examples},
        "ledger": ledger or {"path": os.path.basename(LEDGER_PATH), "written": False, "appended": 0,
                             "replaced_same_day": 0, "why_not": ""},
        "ledger_summary": ledger_sum if ledger_sum is not None else {},
    }
    return _clean(payload)


def _ledger_line(ls: dict) -> str:
    if not ls:
        return "Sổ theo dõi: —"
    if ls.get("skipped"):
        return f"Sổ theo dõi: không chấm ({ls['skipped']})"
    if ls.get("error"):
        return f"Sổ theo dõi: {ls['error']}"
    h = (ls.get("horizons") or {}).get("21") or {}
    dl = h.get("doc_lap") or {}
    head = f"Sổ theo dõi: {ls.get('n_rows', 0)} lượt chọn / {ls.get('n_dates', 0)} phiên"
    if not dl.get("n"):
        return head + f" · 1 tháng: chưa có kỳ nào đủ 21 phiên ({h.get('n_pending', 0)} đang chờ)"
    return (head + f" · 1 tháng (độc lập, {ls.get('method_current') or METHOD_VERSION}): {dl['n']} lượt, vượt KOSPI TB "
            f"{_pct(dl.get('mean_excess_pct'), 2)}, "
            f"tỷ lệ thắng {_vn(dl.get('hit_rate_pct'), 1)}%" + ("" if dl.get("du_mau") else " (chưa đủ mẫu)"))


def summary_text(p: dict) -> str:
    """Tóm tắt văn bản thuần (--dry-run)."""
    sb, sa = p["stage_b"], p["stage_a"]
    sd = p.get("session_date") or ""
    L = [f"📋 {p['title']} · phiên {_ddmm(sd)}/{sd[:4]} · {p['at']} KST · quét {sa['n_scanned']} mã · định giá sâu "
         f"{sb['n_deep']} · DART {sb['dart_used']}/{sb['dart_cap']} · {p.get('runtime', '')}",
         "Điểm: ĐG định giá /35 · CL chất lượng /20 · XH xu hướng /25 · XT xúc tác /20"]
    for x in p["picks"]:
        s = x["scores"]
        val = (f"{_vn(x['price'])} → {_vn(x['fair'])} ({_pct(x['upside_pct'])}, "
               f"{CONF_VI.get(x['confidence'], x['confidence'])})" if x.get("fair")
               else f"{_vn(x['price'])} → chưa có giá trị hợp lý")
        L.append(f"{x['rank']}. {x['name']} ({x['ticker']}) · {_vn(s['total'], 1)} điểm [ĐG {_vn(s['valuation'], 1)} · "
                 f"CL {_vn(s['quality'], 1)} · XH {_vn(s['trend'], 1)} · XT {_vn(s['catalyst'], 1)}] · {val}")
    if not p["picks"]:
        L.append("— không mã nào đạt hôm nay")
    if p["watchlist"]:
        L.append("Theo dõi: " + ", ".join(f"{x['name']} ({x['ticker']}) {_vn(x['scores']['total'], 1)}"
                                         + (f" [{x['not_pick_reason']}]" if x.get("not_pick_reason") else "")
                                         for x in p["watchlist"]))
    c = p["excluded"]["counts"]
    L.append("Loại cứng: " + (" · ".join(f"{p['excluded']['labels'][k].split(' (')[0]}: {n}" for k, n in c.items())
                              or "không"))
    if p["run_problems"]:
        L.append("⚠️ " + "; ".join(p["run_problems"]))
    if p["data_warnings"]:
        L.append("ℹ️ " + "; ".join(p["data_warnings"]))
    L.append(_ledger_line(p.get("ledger_summary") or {}))
    L.append(p["disclaimer"])
    return "\n".join(L)


# ============================================================================ sổ theo dõi
def read_ledger(path: Optional[str] = None) -> tuple[list[dict], list[str]]:
    """→ (dòng hợp lệ, dòng hỏng nguyên văn). Dòng hỏng không làm sập lượt chạy, được giữ lại khi ghi."""
    path = path or LEDGER_PATH
    rows, bad = [], []
    if not os.path.exists(path):
        return rows, bad
    with open(path, encoding="utf-8", errors="replace") as f:
        for ln in f:
            s = ln.strip()
            if not s:
                continue
            try:
                r = json.loads(s)
                if not isinstance(r, dict) or not r.get("ticker"):
                    raise ValueError("thiếu mã")
                _dt.date.fromisoformat(str(r.get("date")))
                rows.append(r)
            except (ValueError, TypeError):
                bad.append(s)
    return rows, bad


def ledger_rows(picks: list[dict], session_date: str, now: _dt.datetime) -> list[dict]:
    return [{"v": 1, "method": METHOD_VERSION, "date": session_date, "at": now.isoformat(timespec="seconds"),
             "rank": p["rank"], "ticker": p["ticker"], "name": p["name"], "price": p["price"],
             "score": p["scores"]["total"], "scores": {k: p["scores"][k] for k in ("valuation", "quality", "trend",
                                                                                   "catalyst")},
             "fair": p["fair"], "upside_pct": p["upside_pct"], "confidence": p["confidence"]} for p in picks]


def merge_ledger(rows: list[dict], new: list[dict], date: str, replace: bool = False) -> tuple[list[dict], int, int]:
    """→ (dòng, số dòng cũ bị thay, số dòng cũ được giữ). Phiên đã có trong sổ → GIỮ lần ghi đầu (chạy lại sau khi có
    tin / DART buổi tối không được chọn lại kết quả); replace=True (--replace-ledger) → thay dòng của phiên đó."""
    old = sum(1 for r in rows if r.get("date") == date)
    if old and not replace:
        return list(rows), 0, old
    return [r for r in rows if r.get("date") != date] + list(new), old, 0


def write_ledger(rows: list[dict], bad: Optional[list[str]] = None, path: Optional[str] = None) -> None:
    text = "".join(json.dumps(_clean(r), ensure_ascii=False) + "\n" for r in rows) + "".join(b + "\n" for b in bad or [])
    _write_atomic(path or LEDGER_PATH, text)


def trading_index(dates: list, day: str) -> Optional[int]:
    """Chỉ số cuối cùng có dates[i] ≤ day (YYYYMMDD)."""
    import bisect
    i = bisect.bisect_right([str(d) for d in dates], str(day)) - 1
    return i if i >= 0 else None


def close_on_or_before(series: dict, day: str) -> Optional[tuple[str, float]]:
    dates = [str(d) for d in (series or {}).get("date") or []]
    i = trading_index(dates, day)
    if i is None:
        return None
    return dates[i], float(series["close"][i])


def _dedupe(rows: list[dict]) -> list[dict]:
    """(ngày, mã) trùng → giữ dòng sau cùng."""
    seen: dict = {}
    for r in rows:
        seen[(r.get("date"), r.get("ticker"))] = r
    return list(seen.values())


def score_rows(rows: list[dict], series_by_tk: dict, kospi: dict, horizons=HORIZONS,
               last_final_date: Optional[str] = None) -> list[dict]:
    """Kết quả từng (dòng, kỳ): matured / pending / missing / loi_gia. Danh sách ra SAU giờ đóng cửa (17:00, có khi sau
    0 giờ) nên giá vào = giá đóng cửa phiên KẾ TIẾP ngày chọn (ie = i0 + 1), giá ra ở ie + h; KOSPI cùng hai ngày đó —
    phần giá nhảy qua đêm sau tin / công bố DART buổi tối không ai mua kịp thì không tính vào thành tích. Giá vào/ra lấy
    từ chuỗi ĐÃ ĐIỀU CHỈNH của mã (an toàn khi chia tách); giá lưu trong sổ (giá ngày chọn) chỉ để gắn cờ price_adj."""
    kd_all = [str(d) for d in (kospi or {}).get("date") or []]
    n = len(kd_all) if last_final_date is None else sum(1 for d in kd_all if d <= str(last_final_date))
    kd, kc = kd_all[:n], [float(c) for c in (kospi or {}).get("close") or []][:n]
    out = []
    for r in _dedupe(rows):
        d8, tk = _d8(r.get("date")), r.get("ticker")
        s = series_by_tk.get(tk) or {}
        for h in horizons:
            o = {"date": r.get("date"), "ticker": tk, "h": h, "method": r.get("method"), "status": "pending",
                 "i0": None, "ret": None, "kret": None, "excess": None, "adj": False}
            out.append(o)
            if not kd or d8 > kd[-1]:
                continue                                   # phiên chọn chưa có nến cuối ngày
            i0 = trading_index(kd, d8)
            if i0 is None or kd[i0] != d8:
                o["status"] = "missing"
                continue
            o["i0"] = i0
            ie = i0 + 1                                    # vào lệnh: đóng cửa phiên kế tiếp
            if ie + h > len(kd) - 1:
                continue
            if not s.get("close"):
                o["status"] = "loi_gia"
                continue
            ent, ex = close_on_or_before(s, kd[ie]), close_on_or_before(s, kd[ie + h])
            je = trading_index(kd, ent[0]) if ent else None
            jx = trading_index(kd, ex[0]) if ex else None
            if ent is None or ex is None or je is None or jx is None or ie - je > 5 or (ie + h) - jx > 5 \
                    or not ent[1]:
                o["status"] = "missing"                      # ngừng giao dịch / hủy niêm yết (thiên lệch sống sót)
                continue
            o["ret"] = ex[1] / ent[1] - 1
            o["kret"] = kc[ie + h] / kc[ie] - 1 if kc[ie] else None
            if o["kret"] is None:
                o["status"] = "missing"
                continue
            o["excess"] = o["ret"] - o["kret"]
            sig, price = close_on_or_before(s, kd[i0]), _num(r.get("price"))
            o["adj"] = bool(price and sig and abs(sig[1] / price - 1) > 0.02)
            o["status"] = "matured"
    return out


def _stats(lst: list[dict]) -> dict:
    if not lst:
        return {"n": 0, "n_dates": 0, "mean_ret_pct": None, "mean_kospi_pct": None, "mean_excess_pct": None,
                "median_excess_pct": None, "hit_rate_pct": None, "du_mau": False}
    ex = [o["excess"] for o in lst]
    return {"n": len(lst), "n_dates": len({o["date"] for o in lst}),
            "mean_ret_pct": round(statistics.fmean(o["ret"] for o in lst) * 100, 2),
            "mean_kospi_pct": round(statistics.fmean(o["kret"] for o in lst) * 100, 2),
            "mean_excess_pct": round(statistics.fmean(ex) * 100, 2),
            "median_excess_pct": round(statistics.median(ex) * 100, 2),
            "hit_rate_pct": round(sum(1 for e in ex if e > 0) / len(ex) * 100, 1),
            "du_mau": len({o["date"] for o in lst}) >= MIN_DU_MAU_DATES}


def _independent(mat: list[dict], h: int) -> list[dict]:
    """Bỏ lần chọn chồng thời gian: cùng mã, cách lần ĐÃ GIỮ trước đó < h phiên → bỏ."""
    keep, by_tk = [], collections.defaultdict(list)
    for o in mat:
        by_tk[o["ticker"]].append(o)
    for lst in by_tk.values():
        last = None
        for o in sorted(lst, key=lambda o: o["i0"]):
            if last is None or o["i0"] - last >= h:
                keep.append(o)
                last = o["i0"]
    return keep


def summarize(outcomes: list[dict], horizons=HORIZONS) -> dict:
    res = {}
    for h in horizons:
        os_ = [o for o in outcomes if o["h"] == h]
        mat = [o for o in os_ if o["status"] == "matured"]
        res[str(h)] = {"label": HZ_LABEL.get(h, f"{h} phiên"), "doc_lap": _stats(_independent(mat, h)),
                       "tat_ca": _stats(mat), "n_pending": sum(1 for o in os_ if o["status"] == "pending"),
                       "n_missing": sum(1 for o in os_ if o["status"] == "missing"),
                       "n_price_errors": sum(1 for o in os_ if o["status"] == "loi_gia"),
                       "n_adjusted": sum(1 for o in mat if o["adj"])}
    return res


def ledger_summary(rows: list[dict], fetch=None, now: Optional[_dt.datetime] = None, n_bad: int = 0) -> dict:
    """Chấm sổ theo dõi: giá đóng cửa lấy MỚI mỗi lần (không lưu, không cache); chỉ kỳ đủ phiên được tính."""
    fetch = fetch or G.fetch_daily
    now = now or GD.now_kst()
    now = now.astimezone(GD.KST) if now.tzinfo else now             # giờ đóng cửa 15:30 là giờ Hàn
    today = now.date()
    rows = _dedupe(rows)
    out = {"as_of": today.isoformat(), "n_rows": len(rows), "n_dates": len({r.get("date") for r in rows}),
           "first_date": min((r.get("date") for r in rows), default=None),
           "methods": dict(collections.Counter(r.get("method") or "?" for r in rows)), "method_current": METHOD_VERSION,
           "n_bad_lines": n_bad, "n_price_errors": 0, "horizons": summarize([], HORIZONS), "horizons_by_method": {},
           "note": LEDGER_NOTE}
    if not rows:
        return out
    first = min(_dt.date.fromisoformat(str(r["date"])) for r in rows)
    cal_days = (today - first).days + 15
    kospi = fetch("KOSPI", cal_days) or {}
    if not kospi.get("close"):
        out["error"] = "không lấy được chuỗi KOSPI (Naver) — lần này chưa chấm được, lần sau thử lại"
        return out
    tks = sorted({r["ticker"] for r in rows})
    series = G.parallel_map(lambda t: fetch(t, cal_days), tks)
    kd = [str(d) for d in kospi["date"]]
    last_final = kd[-1]
    if kd[-1] == today.strftime("%Y%m%d") and (now.hour, now.minute) < (15, 40):
        last_final = kd[-2] if len(kd) > 1 else "0"          # nến hôm nay chưa phải giá đóng cửa
    outcomes = score_rows(rows, {t: (series.get(t) or {}) for t in tks}, kospi, HORIZONS, last_final)
    out["n_price_errors"] = sum(1 for t in tks if not (series.get(t) or {}).get("close"))
    # mỗi phiên bản phương pháp đo riêng — gộp thì tăng method_version khi đổi trọng số trở nên vô nghĩa
    out["horizons"] = summarize([o for o in outcomes if o["method"] == METHOD_VERSION], HORIZONS)
    out["horizons_by_method"] = {m: summarize([o for o in outcomes if (o["method"] or "?") == m], HORIZONS)
                                 for m in sorted(out["methods"])}
    return out


# ============================================================================ CLI
def _skip_msg(sd: Optional[_dt.date]) -> str:
    return "BỎ QUA: hôm nay sàn nghỉ" + (f" (phiên gần nhất {sd:%d/%m})" if sd else "") + " — không quét."


def _remove(path: Optional[str]) -> None:
    if path and os.path.exists(path):
        os.remove(path)               # không để file của lần trước bị đọc nhầm là kết quả lần này


def _score_mode(args, now) -> int:
    rows, bad = read_ledger()
    summ = ledger_summary(rows, now=now, n_bad=len(bad))
    print(json.dumps(_clean(summ), ensure_ascii=False, indent=1))
    if args.export:
        if os.path.abspath(args.export) == os.path.abspath(EXPORT_PATH):
            _say("Không ghi kết quả chấm sổ đè lên export hằng ngày — chọn đường dẫn khác.")
            return 1
        if args.dry_run:
            _say(f"--dry-run: không ghi {args.export}")
            return 0
        BH._write_json_atomic(args.export, _clean({"schema": "daily_pick_ledger/1", "at": now.strftime("%d/%m/%Y %H:%M"),
                                                   "ledger_summary": summ}), indent=1, default=str)
    return 0


def main(argv=None) -> int:
    BH._env()
    ap = argparse.ArgumentParser(description="KCI danh sách nghiên cứu hằng ngày (xếp theo quy tắc)")
    ap.add_argument("--export", metavar="PATH", help=f"ghi JSON ra PATH (mặc định {os.path.basename(EXPORT_PATH)})")
    ap.add_argument("--force", action="store_true", help="chạy cả ngày sàn nghỉ (không ghi sổ theo dõi)")
    ap.add_argument("--dry-run", action="store_true", help="quét và in tóm tắt, không ghi gì")
    ap.add_argument("--max-deep", type=int, default=None, help="số mã định giá sâu tối đa (1–60, mặc định 30)")
    ap.add_argument("--score-ledger", action="store_true", help="chỉ chấm sổ theo dõi")
    ap.add_argument("--replace-ledger", action="store_true",
                    help="ghi đè dòng sổ theo dõi của phiên này (mặc định giữ lần ghi đầu)")
    args = ap.parse_args(argv)
    now, t0 = GD.now_kst(), _mono()
    if args.score_ledger:
        return _score_mode(args, now)
    max_deep = args.max_deep if args.max_deep is not None else _env_int("DAILY_PICK_MAX_DEEP", MAX_DEEP)
    max_deep = int(_clamp(max_deep, 1, 60))
    if args.dry_run:                          # không ghi gì → không cần khóa
        return _run(args, now, t0, max_deep, None)
    export = args.export or EXPORT_PATH
    if not _lock():
        _say(f"LƯỢT CHẠY HỎNG — không ghi gì: một lượt chạy khác đang chạy (khóa {os.path.basename(_lock_path())})")
        return 2
    try:
        _remove(export)                       # trước mọi bước mạng: thoát 1 / BỎ QUA không để lại export của lần trước
        return _run(args, now, t0, max_deep, export)
    finally:
        _unlock()


def _run(args, now: _dt.datetime, t0: float, max_deep: int, export: Optional[str]) -> int:
    open_unknown = False
    if not args.force:
        mo = BH.market_open_today(now)
        if mo is False:
            try:
                sd = _session_date(MT.market_indices())
            except Exception:
                sd = None
            print(_skip_msg(sd))
            return 0
        if mo is None:
            open_unknown = True
            _say("⚠️ Không kiểm được lịch phiên KOSPI (Naver lỗi?) — vẫn quét.")
    meter = DartMeter()                       # trước collect_market: công bố DART hôm nay cũng tính vào trần
    snap = collect_market(now)
    sd = _session_date(snap["indices"])
    if sd is None:
        _say("LƯỢT CHẠY HỎNG — không ghi export, không ghi sổ theo dõi: không lấy được chỉ số KOSPI (Naver) — không xác "
             "định được phiên")
        return 2
    if not args.force and not BH.session_is_fresh(sd.isoformat(), now):
        print(_skip_msg(sd))
        return 0
    out = scan(now, snap, max_deep, t0=t0, meter=meter)
    if open_unknown:
        out["run_problems"].insert(0, "Không kiểm được lịch phiên KOSPI (Naver lỗi?)")
    if out["market_status"] == "OPEN":
        out["run_problems"].insert(0, "phiên còn mở — số liệu trong phiên")
    ok, why = health(out)
    if not ok:
        _say("LƯỢT CHẠY HỎNG — không ghi export, không ghi sổ theo dõi: " + "; ".join(why))
        return 2
    if args.dry_run:
        print(summary_text(export_payload(out, {"path": os.path.basename(LEDGER_PATH), "written": False, "appended": 0,
                                                "replaced_same_day": 0, "why_not": "--dry-run"},
                                          {"skipped": "--dry-run"})))
        return 0
    ledger = {"path": os.path.basename(LEDGER_PATH), "written": False, "appended": 0, "replaced_same_day": 0,
              "why_not": ""}
    if args.force:
        ledger["why_not"] = "--force: không ghi sổ theo dõi"
    elif out["market_status"] == "OPEN":
        ledger["why_not"] = "phiên còn mở — chỉ ghi sau giờ đóng cửa"
    elif not BH.session_is_fresh(out["session_date"], now):
        ledger["why_not"] = "phiên không phải hôm nay"
    elif not out["picks"]:
        ledger["why_not"] = "không mã nào đạt"
    rows, bad = read_ledger()
    if not ledger["why_not"]:
        new = ledger_rows(out["picks"], out["session_date"], now)
        rows, replaced, kept = merge_ledger(rows, new, out["session_date"], replace=args.replace_ledger)
        if kept:
            ledger["why_not"] = (f"phiên {_ddmm(out['session_date'])} đã có {kept} dòng trong sổ — giữ lần ghi đầu "
                                 f"(--replace-ledger để ghi đè)")
        else:
            write_ledger(rows, bad)
            ledger.update(written=True, appended=len(new), replaced_same_day=replaced)
    if _elapsed_min(t0) > DEADLINE_MIN:
        lsum = {"skipped": "hết thời gian"}
    else:
        lsum = ledger_summary(rows, now=now, n_bad=len(bad))
    payload = export_payload(out, ledger, lsum)
    BH._write_json_atomic(export, payload, indent=1, default=str)
    print(f"EXPORT {export} · {len(out['picks'])} mã · loại {len(out['excluded'])} · DART "
          f"{out['stage_b']['dart_used']}/{out['dart_cap']} · {_mmss(_mono() - t0)}")
    return 0


def _main_safe(argv=None) -> int:
    """main(); lỗi không mong đợi được in ra SAU KHI che khóa / token (như bot_hunt)."""
    try:
        return main(argv)
    except Exception as e:
        import traceback
        print(GD.redact("".join(traceback.format_exception(type(e), e, e.__traceback__))), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(_main_safe())
