"""
KCI Swing — SỔ GHI NGẦM (shadow ledger) cho 5 chiến lược lướt sóng đã ĐĂNG KÝ TRƯỚC (swing_preregistration.json).

Vì sao: backtest 01/12/2026 (BAO_CAO_LUOT_SONG_2026-12-01.md) không chiến lược nào qua cổng, và kỳ 2023–2026 đã bị xem
nhiều lần → cách duy nhất còn lại để chấm cổng sạch là ghi tín hiệu trên DỮ LIỆU MỚI từ phiên 02/12/2026, không sửa luật,
chấm đúng cổng cũ (tiêu chí theo năm thay bằng 3 khối) MỘT lần khi mỗi chiến lược có 80 lệnh đã đóng với tín hiệu trải
≥ 6 tháng (anh quyết 01/12; bộ luật v3: ngưỡng nhảy giá bẩn swing.JUMP 35%).

Mỗi lượt chạy (≈ 20:40 KST ngày giao dịch, sau phiên Nextrade; swing.complete_bars quyết định nến nào đã đóng):
  1. Toàn vẹn — lệch bất kỳ → TỪ CHỐI GHI (thoát 2), không sửa gì:
     · bản đăng ký: băm phần 'registration' = PREREG_SHA256, tham số đăng ký = hằng số trong mã;
     · mã nguồn: backtest_swing.rules_hash (PROTOCOL v3), backtest_swing.code_hash (= băm swing.py), sha256 ĐẦY ĐỦ của
       swing.py và backtest_swing.py (thống kê cổng, danh mục, loại trừ, đối chứng) = rule_set đã đăng ký, sha256 của chính
       file này = dòng đầu sổ;
     · sổ: không rỗng, đọc được từng dòng, nối tiếp đúng mốc swing_shadow_ledger.anchor.json (chỉ mã băm, KHÔNG mã cổ
       phiếu — commit được). Sổ mất / rỗng / khôi phục từ bản cũ → từ chối, không tự dựng lại bằng dữ liệu đã sửa sau.
  2. Nến ngày MỚI từ Naver mỗi lượt (không cache, không dùng lại số liệu lượt trước) cho KOSPI + top 600 vốn hóa + mã đang
     giữ / lệnh đối chứng chưa đóng, từ mốc cố định BARS_FROM (mọi lượt cùng điểm đầu → chỉ báo giống hệt giữa các lượt).
     Danh sách vốn hóa phải đủ cả hai sàn (Naver lỗi giữa chừng các trang → từ chối); mã thiếu nến được tải lại tuần tự;
     > 1% danh sách phiên thiếu nến, chỉ số thiếu phiên mà cổ phiếu có, danh sách trùng < 90% phiên trước → từ chối.
     Lệnh đang giữ: giá vào tính lại lệch > 0,5% → nếu đường lợi suất khớp (chia tách / cổ phiếu thưởng / quyền, Naver trả
     giá đã điều chỉnh) thì nhân hệ số ('rescale'), không khớp → bỏ lệnh ('data_revised').
  3. Mỗi phiên chưa ghi (bù phiên lỡ theo thứ tự, tối đa 5 phiên/lượt trừ khi anh gõ --catch-up): danh sách = top 500 vốn
     hóa phiên đó (bỏ ưu đãi/SPAC/ETF/REIT như backtest); với từng chiến lược: lệnh chờ khớp ở mở cửa phiên này, lệnh đang
     giữ cập nhật bằng ĐÚNG swing.simulate (bi quan, mở cửa vượt mức, khóa sàn, phí 0,50%/vòng), tín hiệu lúc đóng cửa
     bằng ĐÚNG swing.signal_mask / s3_rank, 20 lệnh ngẫu nhiên đối chứng cho mỗi lệnh vào thật, thống kê, dừng sớm (MỌI
     phiên — cả khi đang chờ chấm hay đã đạt), cổng.
  4. Một dòng JSON/phiên vào swing_shadow_ledger.jsonl (gitignore — CHỨA MÃ; dòng cũ giữ nguyên từng byte; bản trước giữ ở
     .bak; ghi qua file tạm + fsync) + mốc + export swing_shadow_export.json (KHÔNG mã, KHÔNG giá vào — tín hiệu không bao
     giờ hiện thành khuyến nghị).

Chạy:
    python swing_shadow.py --dry-run     # tải + tính, in tóm tắt — KHÔNG ghi gì (trước 02/12: xem trước phiên mới nhất)
    python swing_shadow.py               # ghi sổ + mốc + export (tác vụ hằng ngày)
    python swing_shadow.py --catch-up    # anh tự gõ: cho phép ghi bù > 5 phiên một lượt (> 3 khi chưa có sổ)
    python swing_shadow.py --status      # in thống kê đã ghi trong sổ, không tải mạng
    python swing_shadow.py --export PATH # export ra đường dẫn khác (.json; không được trùng sổ / bản đăng ký / mã nguồn)
    --as-of YYYY-MM-DD[THH:MM]           # CHỈ cho test (đồng hồ giả); với sổ thật phải kèm --dry-run
Mã thoát: 0 = xong / BỎ QUA (cuối tuần; ngày nghỉ sàn hoặc Naver chưa có phiên hôm nay — lượt sau tự bù; export vẫn ghi
từ sổ) · 1 = lỗi không mong đợi (đã che khóa và mã cổ phiếu) · 2 = từ chối ghi (mã băm / bản đăng ký lệch, sổ hỏng / mất,
dữ liệu thiếu, bù quá nhiều phiên, lượt khác đang chạy) — không ghi sổ, export cũ đã bị xóa.

Đây là BẢN GHI NGHIÊN CỨU theo quy tắc đăng ký trước, không phải khuyến nghị đầu tư cá nhân.
"""
from __future__ import annotations

import argparse
import concurrent.futures as _cf
import datetime as _dt
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
from typing import Optional

import numpy as np

import backtest_swing as BS
import guard as GD
import swing as S

ROOT = os.path.dirname(os.path.abspath(__file__))
SHADOW_FILE = os.path.abspath(__file__)
PREREG_PATH = os.path.join(ROOT, "swing_preregistration.json")
LEDGER_PATH = os.path.join(ROOT, "swing_shadow_ledger.jsonl")      # gitignore — chứa mã cổ phiếu
EXPORT_PATH = os.path.join(ROOT, "swing_shadow_export.json")       # gitignore — tác vụ Claude đọc (không có mã)
_DEFAULT_LEDGER = LEDGER_PATH
# sha256 của JSON chuẩn hóa phần 'registration' trong swing_preregistration.json — sửa bản đăng ký → lượt chạy từ chối ghi
PREREG_SHA256 = "f67688750ae1c62bc44af9a6d9958b08e032ead673beece2161a10638db1f837"
LEDGER_SCHEMA = "swing_shadow_ledger/1"
EXPORT_SCHEMA = "swing_shadow_export/1"
ANCHOR_SCHEMA = "swing_shadow_anchor/1"

BARS_FROM = 20250101              # nến từ mốc cố định: cùng điểm đầu mọi lượt (trung bình cộng dồn ra cùng số)
UNIVERSE_N = 500                  # = registration.universe.top_n = backtest_swing.UNIVERSE_N (load_prereg + test kiểm)
N_FETCH = 600                     # tải top 600 để xếp lại vốn hóa cho phiên bù
MARKETS = ("KOSPI", "KOSDAQ")
MIN_UNIVERSE = 400                # danh sách < 400 mã → lượt chạy hỏng
MAX_MISSING = 0.01                # > 1% mã trong danh sách thiếu nến phiên (sau khi tải lại) → lượt chạy hỏng
MIN_OVERLAP = 0.90                # danh sách phiên trùng < 90% với phiên ghi liền trước → lượt chạy hỏng
MIN_CAP_EOK = 1500                # như backtest_swing.load_universe
REPS = BS.REPS                    # 20 lệnh đối chứng / lệnh thật
MAX_TRY = 50                      # như backtest_swing.add_baseline
BOOT_N = BS.GATE["boot_n"]        # 5.000 (test hạ xuống cho nhanh)
EARLY_MIN_N = 40
MIN_MONTHS = 6                    # cổng chỉ đóng băng, và luật dừng sớm theo KTC chỉ áp dụng, khi tín hiệu của các lệnh đã
                                  # đóng trải ≥ 6 tháng khác nhau (anh quyết 01/12/2026: tránh trượt vì lịch khi K cụm nhỏ)
BLOCKS_N, BLOCKS_MIN_POS = 3, 2   # tiêu chí 5: 3 khối theo ngày thoát, ≥ 2 khối dương
MAX_WAIT = 60                     # phiên tối đa chờ đối chứng của tập chấm cổng đóng hết
HOLM_ALPHA = (1 - BS.GATE["ci"]) / 2      # 0,025 một phía
REVISION_TOL = 0.005
STALE_MAX = 5                     # phiên ghi liên tiếp không có nến → lệnh đang giữ đóng cưỡng bức / lệnh chờ khớp hủy
JUMP_CONFIRM = 2                  # phiên ghi sau phiên nhảy bẩn trước khi chốt bỏ lệnh đang giữ (Naver điều chỉnh chậm)
BASE_STALE_EXTRA = 20             # mã đối chứng không có nến quá (giới hạn thời gian + 20) phiên sau tín hiệu → coi như bỏ
MAX_CATCHUP = 5                   # phiên tối đa ghi một lượt khi không có --catch-up
MAX_CATCHUP_NEW = 3               # … khi chưa có sổ (sổ mất mà không có mốc → không tự dựng lại cả lịch sử)
WORKERS = BS.WORKERS              # ≤ 4 luồng — lịch sự với Naver
LOCK_STALE_H = 3                  # khóa của tiến trình đã chết, hoặc cũ hơn 3 giờ, được bỏ
NEW_ENTRY_STATES = ("ghi", "cho_cham", "dat")
EARLY_STATES = ("ghi", "cho_cham", "dat")  # dừng sớm kiểm MỌI phiên ('checked every session')

DISCLAIMER = ("Sổ ghi ngầm nghiên cứu theo quy tắc đăng ký trước — không phải tín hiệu hay khuyến nghị đầu tư cá nhân; "
              "không hiện mã cổ phiếu, giá vào hay lệnh cụ thể.")
STATE_KEYS = ("ghi", "cho_cham", "dung_som", "dat", "truot")
_TICKER_RE = re.compile(r"\b\d{5}[0-9A-Z]\b")


class RefuseError(Exception):
    """Từ chối ghi: bản đăng ký / mã băm lệch, sổ hỏng, dữ liệu thiếu (thoát 2, không ghi gì)."""


# ============================================================================ tiện ích
def _say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _pause(sec: float) -> None:
    time.sleep(sec)


def _enc(x):
    """Số cho JSON: NaN/None → None, ±∞ → 'inf'/'-inf' (PF khi không có lệnh thua)."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(v):
        return None
    if math.isinf(v):
        return "inf" if v > 0 else "-inf"
    return v


def _dec(x) -> float:
    if x is None:
        return float("nan")
    if x == "inf":
        return float("inf")
    if x == "-inf":
        return float("-inf")
    return float(x)


def _fin(x) -> bool:
    return x is not None and isinstance(x, (int, float)) and math.isfinite(x)


def _canon(o) -> str:
    return json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _line(o) -> str:
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_file(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _d8(d: int) -> _dt.date:
    return _dt.date(int(d) // 10000, int(d) // 100 % 100, int(d) % 100)


def _dmy(d) -> str:
    return _d8(d).strftime("%d/%m/%Y") if d else "—"


def _pc(x, d: int = 2) -> str:
    x = _dec(x) if not isinstance(x, (int, float)) else x
    if not _fin(x):
        return "—"
    return f"{x * 100:+.{d}f}%".replace(".", ",")


def _pu(x, d: int = 1) -> str:
    x = _dec(x) if not isinstance(x, (int, float)) else x
    if not _fin(x):
        return "—"
    return f"{x * 100:.{d}f}%".replace(".", ",")


def _nm(x, d: int = 2) -> str:
    x = _dec(x) if not isinstance(x, (int, float)) else x
    if x == float("inf"):
        return "∞"
    return f"{x:.{d}f}".replace(".", ",") if _fin(x) else "—"


def _hide(text: str) -> str:
    """Che khóa / token (guard.redact) VÀ mã cổ phiếu 6 ký tự — thông điệp lỗi có thể lộ mã qua KeyError."""
    return _TICKER_RE.sub("******", GD.redact(text))


def _fsync_dir(d: str) -> None:
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_atomic(path: str, text: str) -> None:
    """Ghi qua file tạm cùng thư mục, fsync, rồi đổi tên (+ fsync thư mục) — lỗi / mất điện giữa chừng không để lại file
    hỏng."""
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp_", suffix=os.path.splitext(path)[1] or ".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _fsync_dir(d)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _remove(path: Optional[str]) -> None:
    if path and os.path.exists(path):
        os.remove(path)


def _lock_path() -> str:
    return LEDGER_PATH + ".lock"


def _bak_path() -> str:
    return LEDGER_PATH + ".bak"


def _anchor_path() -> str:
    return os.path.splitext(LEDGER_PATH)[0] + ".anchor.json"


def _lock_stale(p: str) -> bool:
    """Khóa bỏ được khi tiến trình giữ khóa đã chết (os.kill(pid, 0) → ProcessLookupError) hoặc khóa cũ hơn
    LOCK_STALE_H giờ. Lượt chạy còn sống — dù chạy lâu — không bị chiếm khóa."""
    try:
        with open(p, encoding="utf-8") as f:
            raw = f.read()
        age = time.time() - os.path.getmtime(p)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if age > LOCK_STALE_H * 3600:
        return True
    try:
        pid = int(json.loads(raw)["pid"]) if raw.strip().startswith("{") else int(raw.strip())
    except (ValueError, KeyError, TypeError):
        return False                                     # không đọc được → giữ tới khi quá hạn giờ
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False                                     # PermissionError: tiến trình còn sống (người dùng khác)
    return False


def _lock() -> bool:
    """Khóa chạy (O_CREAT | O_EXCL) ghi {pid, started}."""
    p = _lock_path()
    for _ in range(2):
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if _lock_stale(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
                continue
            return False
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps({"pid": os.getpid(), "started": round(time.time(), 1)}))
        return True
    return False


def _unlock() -> None:
    try:
        os.remove(_lock_path())
    except OSError:
        pass


def _check_export_path(path: str) -> None:
    """--export không được trỏ vào sổ, bản sao lưu, mốc, khóa, bản đăng ký hay mã nguồn; file cũ ở đó phải là export của
    sổ này (schema) — trước khi xóa export cũ."""
    p = os.path.realpath(path)
    taken = {os.path.realpath(x) for x in (LEDGER_PATH, _bak_path(), _lock_path(), _anchor_path(), PREREG_PATH,
                                            SHADOW_FILE, S.__file__, BS.__file__)}
    if p in taken or not p.endswith(".json") or os.path.isdir(p):
        raise RefuseError("đường dẫn --export trùng sổ / mốc / bản đăng ký / mã nguồn, hoặc không phải file .json — "
                          "không ghi đè")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                old = json.load(f)
        except (OSError, ValueError):
            old = None
        if not (isinstance(old, dict) and old.get("schema") == EXPORT_SCHEMA):
            raise RefuseError("file ở đường dẫn --export không phải export của sổ ghi ngầm — không xóa, không ghi đè")


# ============================================================================ bản đăng ký + mã băm
def load_prereg(path: Optional[str] = None) -> dict:
    """Đọc bản đăng ký; phần 'registration' phải băm ra đúng PREREG_SHA256 (và khớp băm ghi trong file); mọi tham số
    đăng ký phải bằng hằng số mã dùng."""
    path = path or PREREG_PATH
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        raise RefuseError(f"không đọc được bản đăng ký {os.path.basename(path)}: {GD.err(e, 80)}")
    reg = doc.get("registration") if isinstance(doc, dict) else None
    if not isinstance(reg, dict):
        raise RefuseError("bản đăng ký thiếu phần 'registration'")
    h = hashlib.sha256(_canon(reg).encode("utf-8")).hexdigest()
    if h != PREREG_SHA256 or (doc.get("computed") or {}).get("registration_sha256") != h:
        raise RefuseError(f"bản đăng ký đã bị sửa (băm {h[:12]} ≠ {PREREG_SHA256[:12]}) — không sửa sau 01/12/2026")
    try:
        g, es, rs = reg["gate"], reg["early_stop"], reg["rule_set"]
        want = {"cost_rt": (reg["cost_rt"], S.COST_RT), "min_trades": (g["min_trades"], BS.GATE["min_trades"]),
                "min_pf": (g["min_pf"], BS.GATE["min_pf"]), "max_mdd": (g["max_mdd"], BS.GATE["max_mdd"]),
                "boot_n": (g["boot_n"], BS.GATE["boot_n"]), "ci": (g["ci"], BS.GATE["ci"]),
                "risk": (g["portfolio"]["risk_per_trade"], BS.PORT["risk"]),
                "max_pos": (g["portfolio"]["max_positions"], BS.PORT["max_pos"]),
                "nominal": (g["portfolio"]["nominal_risk_no_stop"], S.NOMINAL_RISK),
                "holm_alpha": (g["holm"]["alpha_one_sided"], HOLM_ALPHA),
                "holm_m": (g["holm"]["m"], len(reg["strategies"])),
                "blocks_n": (g["blocks"]["n"], BLOCKS_N), "blocks_min_positive": (g["blocks"]["min_positive"],
                                                                                 BLOCKS_MIN_POS),
                "early_n": (es["min_trades"], EARLY_MIN_N), "early_max_mdd": (es["max_mdd"], BS.GATE["max_mdd"]),
                "early_ci_upper_below": (es["ci_upper_below"], 0.0), "top_n": (reg["universe"]["top_n"],
                                                                                BS.UNIVERSE_N),
                "min_signal_months": (g["min_signal_months"], MIN_MONTHS),
                "early_ci_min_signal_months": (es["ci_min_signal_months"], MIN_MONTHS)}
        bad = [k for k, (a, b) in want.items() if abs(float(a) - float(b)) > 1e-12]
        if list(g["holm"]["criteria"]) != [2, 4]:
            bad.append("holm.criteria")
        if g["clusters"] != "signal month":
            bad.append("clusters")
        if g["blocks"]["order"] != "exit date":
            bad.append("blocks.order")
        if es["permanent"] is not True:
            bad.append("early_stop.permanent")
        for k in ("swing_sha256", "backtest_swing_sha256"):
            if not re.fullmatch(r"[0-9a-f]{64}", str(rs.get(k) or "")):
                bad.append(f"rule_set.{k}")
    except (KeyError, TypeError, ValueError) as e:
        raise RefuseError(f"bản đăng ký thiếu trường: {GD.err(e, 60)}")
    if bad:
        raise RefuseError("tham số đăng ký lệch hằng số trong mã: " + ", ".join(bad))
    return doc


_RC_KEYS = ("rules_hash", "code_hash", "swing_sha256", "backtest_swing_sha256")


def rule_check(doc: dict) -> dict:
    """Mã băm đã đóng băng (bản đăng ký) so với mã băm tính lại BÂY GIỜ từ mã nguồn: bộ quy tắc v3, swing.py (12 ký tự và
    đầy đủ), backtest_swing.py đầy đủ (boot_ci/boot_p/mbb_stats/cluster_t/holm/profit_factor/portfolio/excluded/REPS…)."""
    rs = doc["registration"]["rule_set"]
    now = {"rules_hash": BS.rules_hash(), "code_hash": BS.code_hash(), "swing_sha256": _sha_file(S.__file__),
           "backtest_swing_sha256": _sha_file(BS.__file__)}
    out = {k: {"frozen": rs.get(k), "now": now[k], "ok": rs.get(k) == now[k]} for k in _RC_KEYS}
    out["ok"] = all(out[k]["ok"] for k in _RC_KEYS)
    return out


def strategies(doc: dict) -> list:
    out, seen = [], set()
    for s in doc["registration"]["strategies"]:
        fam = s["combo"].split(":")[0]
        p = next((q for q in S.GRID.get(fam, []) if S.combo_id(fam, q) == s["combo"]), None)
        if p is None:
            raise RefuseError(f"tổ hợp {s['combo']} không có trong lưới swing.GRID")
        if s.get("family") != fam or {k: v for k, v in p.items() if k != "select"} != s.get("params"):
            raise RefuseError(f"tham số đăng ký của {s['id']} lệch lưới swing.GRID")
        if s["id"] in seen:
            raise RefuseError(f"bản đăng ký trùng chiến lược {s['id']}")
        seen.add(s["id"])
        out.append({"id": s["id"], "combo": s["combo"], "family": fam, "p": p, "name": S.FAMILIES[fam]})
    return out


def first_session(doc: dict) -> int:
    return int(doc["registration"]["first_signal_session"].replace("-", ""))


# ============================================================================ sổ
def read_ledger(path: Optional[str] = None) -> tuple:
    """→ (nguyên văn, các dòng). File có mà rỗng / dòng không đọc được → sổ hỏng (không tự sửa, không ghi tiếp)."""
    path = path or LEDGER_PATH
    if not os.path.exists(path):
        return "", []
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    if not raw:
        raise RefuseError("sổ rỗng (0 byte) — không tự dựng lại lịch sử; khôi phục sổ (bản .bak / sao lưu) hoặc anh "
                          "quyết định mở sổ mới")
    rows = []
    for i, ln in enumerate(raw.split("\n"), 1):
        if not ln.strip():
            if i == raw.count("\n") + 1:          # sau dấu xuống dòng cuối
                continue
            raise RefuseError(f"sổ có dòng trống ở dòng {i}")
        try:
            r = json.loads(ln)
        except ValueError:
            raise RefuseError(f"sổ hỏng ở dòng {i} (không phải JSON)")
        if not isinstance(r, dict):
            raise RefuseError(f"sổ hỏng ở dòng {i}")
        rows.append(r)
    if not raw.endswith("\n"):
        raise RefuseError("sổ bị cắt cụt (dòng cuối không kết thúc)")
    return raw, rows


def validate_ledger(rows: list, strats: list, rc: dict, first: int, shadow: Optional[str] = None) -> None:
    """Dòng đầu + từng dòng phiên. shadow = sha256 swing_shadow.py hiện tại (None: không kiểm — --status)."""
    if not rows:
        return
    h = rows[0]
    ids = [s["id"] for s in strats]
    if h.get("type") != "header" or h.get("schema") != LEDGER_SCHEMA:
        raise RefuseError("sổ thiếu dòng đầu (header) hợp lệ")
    if h.get("prereg_sha256") != PREREG_SHA256:
        raise RefuseError("sổ được mở theo bản đăng ký khác")
    if [x.get("id") for x in h.get("strategies") or []] != ids:
        raise RefuseError("sổ ghi danh sách chiến lược khác bản đăng ký")
    for k in ("swing_sha256", "backtest_swing_sha256"):
        if h.get(k) != rc[k]["frozen"]:
            raise RefuseError(f"sổ được mở theo mã nguồn khác ({k})")
    if shadow is not None and h.get("shadow_sha256") != shadow:
        raise RefuseError(f"swing_shadow.py đã đổi sau khi mở sổ (sha256 {shadow[:12]} ≠ "
                          f"{str(h.get('shadow_sha256'))[:12]} ở dòng đầu sổ) — không ghi tiếp bằng mã khác")
    prev = 0
    for i, r in enumerate(rows[1:], 2):
        if r.get("type") != "session":
            raise RefuseError(f"sổ dòng {i}: loại dòng lạ")
        d = r.get("session")
        if not isinstance(d, int) or d <= prev or d < first:
            raise RefuseError(f"sổ dòng {i}: phiên {d} không tăng dần / trước phiên đầu")
        if r.get("prereg") != PREREG_SHA256[:12] or r.get("rules_hash") != rc["rules_hash"]["frozen"] \
                or r.get("code_hash") != rc["code_hash"]["frozen"]:
            raise RefuseError(f"sổ dòng {i}: ghi theo mã băm khác bản đăng ký")
        if list((r.get("strategies") or {}).keys()) != ids:
            raise RefuseError(f"sổ dòng {i}: thiếu chiến lược")
        prev = d


def read_anchor() -> Optional[dict]:
    p = _anchor_path()
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            a = json.load(f)
        if a.get("schema") != ANCHOR_SCHEMA or int(a["rows"]) < 1 or not re.fullmatch(r"[0-9a-f]{64}", a["sha256"]):
            raise ValueError("mốc lạ")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise RefuseError(f"mốc sổ {os.path.basename(p)} hỏng — không ghi tiếp")
    return a


def check_anchor(raw: str, rows: list, anchor: Optional[dict]) -> None:
    """Sổ phải nối tiếp đúng mốc lần ghi trước: đủ số dòng và phần đầu băm đúng — sổ mất, bị cắt, khôi phục từ bản cũ hay
    bị sửa → từ chối (không tự dựng lại bằng nến Naver đã sửa sau)."""
    if anchor is None:
        return
    n = int(anchor["rows"])
    if len(rows) < n:
        raise RefuseError(f"sổ có {len(rows)} dòng nhưng mốc {os.path.basename(_anchor_path())} ghi {n} dòng — sổ bị "
                          "mất / khôi phục từ bản cũ; KHÔNG tự dựng lại. Khôi phục sổ đủ dòng; nếu anh chấp nhận mất "
                          "dữ liệu thì tự xóa mốc rồi chạy lại với --catch-up")
    prefix = "".join(ln + "\n" for ln in raw.split("\n")[:n])
    if _sha_text(prefix) != anchor["sha256"]:
        raise RefuseError(f"{n} dòng đầu của sổ không khớp mốc (sha256) — sổ đã bị sửa; không ghi tiếp")


def write_anchor(text: str, n_rows: int, last: int) -> None:
    _write_atomic(_anchor_path(), json.dumps({
        "schema": ANCHOR_SCHEMA, "rows": n_rows, "sha256": _sha_text(text), "last_session": _d8(last).isoformat(),
        "prereg_sha256": PREREG_SHA256[:12],
        "note": "Mốc sổ ghi ngầm: chỉ số dòng + sha256 (KHÔNG có mã cổ phiếu, commit được). Sổ không nối tiếp mốc → "
                "lượt chạy từ chối ghi."}, ensure_ascii=False, indent=1) + "\n")


def _status0() -> dict:
    return {"state": "ghi", "n": 0, "open": 0, "pending": 0}


def new_state(strats: list) -> dict:
    return {"sessions": [], "universe": {}, "late": {},
            "st": {s["id"]: {"trades": {}, "marks": {}, "carried": {}, "status": _status0(), "frozen_keys": None,
                             "frozen_session": None} for s in strats}}


def _apply_event(ss: dict, ev: dict, D: int) -> None:
    """Một sự kiện của sổ → trạng thái (dùng CHUNG khi ghi và khi đọc lại sổ: trạng thái luôn = gấp các dòng sổ)."""
    k = ev["k"]
    if k == "gate_freeze":
        ss["frozen_keys"] = {(c, int(sg)) for c, sg in ev["keys"]}
        ss["frozen_session"] = D
        return
    if k in ("early_stop", "verdict"):
        return
    key = (ev["code"], int(ev["sig"]))
    tr = ss["trades"].get(key)
    if k == "signal":
        ss["trades"][key] = {"code": ev["code"], "sig": int(ev["sig"]), "status": "pending", "prio": _dec(ev["prio"]),
                             "signal_session": D}
        return
    if tr is None:
        raise RefuseError(f"sổ: sự kiện '{k}' cho lệnh chưa có tín hiệu")
    if k == "void":
        tr.update(status="void", why=ev.get("why"), void_date=ev.get("date"))
    elif k == "entry":
        tr.update(status="open", entry_date=int(ev["entry_date"]), entry=float(ev["entry"]), stop=ev.get("stop"),
                  target=ev.get("target"), risk_pct=float(ev["risk_pct"]), draws=list(ev.get("draws") or []),
                  base=None, base_n=None, base_done=False, entry_session=D)
    elif k == "exit":
        tr.update(status="closed", exit_date=int(ev["exit_date"]), exit=float(ev["exit"]), reason=ev["reason"],
                  gross=float(ev["gross"]), ret=float(ev["ret"]), r=float(ev["r"]), hold=int(ev["hold"]),
                  exit_session=D, forced=bool(ev.get("forced")))
    elif k == "drop":
        tr.update(status="dropped", why=ev.get("why"), drop_date=ev.get("date"), shadow_ret=ev.get("shadow_ret"))
    elif k == "base":
        tr.update(base=None if ev.get("base") is None else float(ev["base"]), base_n=int(ev.get("base_n") or 0),
                  base_done=True, base_session=D)
    elif k == "rescale":
        f = float(ev["factor"])
        tr["entry"] = float(tr["entry"]) * f
        for x in ("stop", "target"):
            if isinstance(tr.get(x), (int, float)):
                tr[x] = float(tr[x]) * f
        tr["rescale"] = float(tr.get("rescale", 1.0)) * f
        ed = tr["entry_date"]
        ss["marks"][tr["code"]] = [(d, px * f if d >= ed else px) for d, px in ss["marks"].get(tr["code"], [])]
    else:
        raise RefuseError(f"sổ: loại sự kiện lạ '{k}'")


def apply_row(state: dict, row: dict) -> None:
    D = int(row["session"])
    state["sessions"].append(D)
    state["universe"][D] = list(row.get("universe") or [])
    state["late"][D] = int(row.get("late") or 0)
    for sid, blk in row["strategies"].items():
        ss = state["st"][sid]
        for ev in blk.get("events") or []:
            _apply_event(ss, ev, D)
        for code, px in (blk.get("marks") or {}).items():
            ss["marks"].setdefault(code, []).append((D, float(px)))
        for code, why in (blk.get("carried") or {}).items():
            ss["carried"].setdefault(code, {})[D] = why
        ss["status"] = blk["status"]


def fold(rows: list, strats: list) -> dict:
    state = new_state(strats)
    for r in rows[1:]:
        apply_row(state, r)
    return state


def codes_needed(state: dict) -> set:
    """Mã phải tải để cập nhật sổ: lệnh chờ khớp / đang giữ, lệnh đối chứng chưa đóng, danh sách phiên của lệnh chờ
    khớp (rút đối chứng ở phiên tín hiệu)."""
    need: set = set()
    for ss in state["st"].values():
        for tr in ss["trades"].values():
            if tr["status"] in ("pending", "open"):
                need.add(tr["code"])
            if tr["status"] == "pending":
                need.update(state["universe"].get(tr["sig"], []))
            if tr["status"] in ("open", "closed") and tr.get("draws") and not tr.get("base_done"):
                need.update(tr["draws"])
    return need


# ============================================================================ dữ liệu (mạng — test thay các hàm này)
def _fetch_raw(code: str, cal_days: int) -> dict:
    import growth as G
    return G.fetch_daily(code, cal_days)


def _fetch_caps() -> list:
    import growth as G
    return G.universe_by_cap(min_cap_eok=MIN_CAP_EOK, max_pages=20)          # ETF/ETN đã bỏ (stockEndType)


def _fetch_one(code: str, cal_days: int) -> dict:
    for attempt in range(3):
        d = _fetch_raw(code, cal_days)
        if d and d.get("close"):
            _pause(0.05)
            return d
        _pause(1.0 + attempt)
    return {}


def fetch_bars(codes: list, cal_days: int, progress=None) -> dict:
    out: dict = {}
    with _cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for i, (c, d) in enumerate(zip(codes, ex.map(lambda c: _fetch_one(c, cal_days), codes)), 1):
            out[c] = d
            if progress and (i % 100 == 0 or i == len(codes)):
                progress(i, len(codes))
    empty = [c for c in codes if not out.get(c)]
    if empty and len(empty) <= max(5, 0.05 * len(codes)):     # tải lại tuần tự (lỗi lẻ tẻ); lỗi diện rộng → để từ chối
        for c in empty:
            out[c] = _fetch_one(c, cal_days)
    return out


def prepare(raw: dict, now: _dt.datetime) -> dict:
    """Nến thô Naver → nến sạch (swing.to_bars), chỉ phiên đã đóng (swing.complete_bars), từ BARS_FROM."""
    b = S.complete_bars(S.to_bars(raw or {}), now)
    if not b:
        return {}
    keep = b["date"] >= BARS_FROM
    return {k: v[keep] for k, v in b.items()}


def eligible(rows: list) -> list:
    """Danh sách gốc như backtest_swing.load_universe: vốn hóa giảm dần, bỏ ưu đãi / SPAC / REIT-quỹ."""
    rows = sorted(rows or [], key=lambda x: (-(x.get("cap_eok") or 0), str(x.get("ticker"))))
    return [r for r in rows if r.get("ticker") and not BS.excluded(str(r["ticker"]), r.get("name"))]


def caps_check(caps: list, elig: list) -> dict:
    """Danh sách vốn hóa phải ĐỦ: growth.universe_by_cap dừng lặng lẽ khi một trang Naver lỗi. Mỗi sàn phải có mặt và
    danh sách của sàn đó phải kéo xuống tới (hoặc dưới) vốn hóa của mã thứ N_FETCH đủ điều kiện — nếu không, mã của sàn đó
    trong top N_FETCH có thể đã mất. → số mã theo sàn trong top N_FETCH."""
    if len(elig) < MIN_UNIVERSE:
        raise RefuseError(f"danh sách vốn hóa chỉ có {len(elig)} mã đủ điều kiện (< {MIN_UNIVERSE})")
    cands = elig[:N_FETCH]
    cut = float(cands[-1].get("cap_eok") or 0.0) if len(elig) > N_FETCH else 1.5 * MIN_CAP_EOK
    out = {}
    for m in MARKETS:
        caps_m = [float(r["cap_eok"]) for r in caps if r.get("market") == m and r.get("cap_eok")]
        if not caps_m:
            raise RefuseError(f"danh sách vốn hóa thiếu hẳn sàn {m} — Naver lỗi; lượt sau chạy lại")
        if min(caps_m) > cut:
            raise RefuseError(f"danh sách vốn hóa sàn {m} dừng ở {min(caps_m):,.0f} 억 won, trên mức mã thứ "
                              f"{len(cands)} ({cut:,.0f} 억) — Naver lỗi giữa chừng các trang; lượt sau chạy lại")
        out[m] = sum(1 for r in cands if r.get("market") == m)
    return out


def universe_for(D: int, cands: list, bars: dict, n: Optional[int] = None) -> list:
    """Top n vốn hóa ở phiên D. Vốn hóa D ≈ vốn hóa lúc chạy × đóng cửa (gần nhất ≤ D) / đóng cửa mới nhất (như
    backtest_swing.pit_ranks; phiên mới nhất → đúng bằng vốn hóa lúc chạy); chưa niêm yết ở D → không xếp."""
    n = n or UNIVERSE_N
    scored = []
    for r in cands:
        c = str(r["ticker"])
        cap = float(r.get("cap_eok") or 0.0)
        b = bars.get(c)
        if b and len(b["date"]):
            pos = int(np.searchsorted(b["date"], D, side="right")) - 1
            if pos < 0:
                continue
            cap = cap * float(b["close"][pos]) / float(b["close"][-1])
        scored.append((-cap, c))
    scored.sort()
    return [c for _, c in scored[:n]]


def _has_bar(b: Optional[dict], D: int) -> bool:
    if not b or not len(b["date"]):
        return False
    i = int(np.searchsorted(b["date"], D))
    return i < len(b["date"]) and int(b["date"][i]) == D


def index_holes(bars: dict, cal: list, lo: int, hi: int) -> list:
    """Ngày trong (lo, hi] có nến ở ≥ 50% số mã nhưng chỉ số KOSPI không có → phiên sẽ bị bỏ qua vĩnh viễn."""
    cs = {int(x) for x in cal}
    cnt: dict = {}
    n = 0
    for b in bars.values():
        if not b or not len(b["date"]):
            continue
        n += 1
        d = b["date"]
        for x in d[(d > lo) & (d <= hi)]:
            cnt[int(x)] = cnt.get(int(x), 0) + 1
    return sorted(x for x, k in cnt.items() if 2 * k >= n and x not in cs)


# ============================================================================ thế giới của MỘT lượt chạy
def build_world(bars: dict, index_bars: dict, strats: list, universes: dict) -> dict:
    """Stock (nến + chỉ báo) cho mọi mã tải được; bản 'restricted' chỉ hợp lệ ở phiên mã thuộc danh sách (như
    backtest_swing.restrict) — áp cho cả tín hiệu lẫn đối chứng; mặt nạ tín hiệu tính MỘT lần (chỉ báo tại t chỉ dùng
    nến ≤ t nên nến về sau không đổi giá trị ở các phiên đã qua). Đủ khởi động = swing 'valid' (≥ 252 phiên TÍNH TỚI t);
    không lọc theo độ dài CẢ chuỗi (phụ thuộc nến sau t → chạy hằng ngày ≠ chạy bù với mã mới niêm yết)."""
    mkt = S.market_info(index_bars)
    member: dict = {}
    for D, codes in universes.items():
        for c in codes:
            member.setdefault(c, set()).add(int(D))
    full, restricted = {}, {}
    for c in sorted(bars):
        b = bars[c]
        if not b or not len(b["date"]):
            continue
        st = S.Stock(c, b, mkt)
        full[c] = st
        if c in member:
            elig = np.isin(st.date, np.array(sorted(member[c]), dtype=np.int64))
            restricted[c] = st.restricted(elig)
    masks = {s["id"]: {c: S.signal_mask(s["family"], st, s["p"]) for c, st in restricted.items()} for s in strats}
    return {"mkt": mkt, "full": full, "restricted": restricted, "masks": masks, "sim": {}, "pool": {}}


def _idx(st, D: int) -> Optional[int]:
    i = int(np.searchsorted(st.date, D))
    return i if i < st.n and int(st.date[i]) == int(D) else None


def _sim(W: dict, s: dict, st, t: int):
    key = (s["id"], st.code, int(t))
    if key not in W["sim"]:
        W["sim"][key] = S.simulate(st, int(t), s["family"], s["p"])
    return W["sim"][key]


def _as_of(res, st, t: int, D: int) -> str:
    """Trạng thái của lệnh (tín hiệu ở t) TÍNH TỚI phiên D, từ kết quả swing.simulate trên nến hiện có (simulate chỉ
    dùng nến tới phiên thoát nên kết quả ở D không phụ thuộc nến sau D)."""
    if t + 1 >= st.n or int(st.date[t + 1]) > D:
        return "pending"
    if res is None:
        return "void"
    if res["status"] == "pending":
        return "pending"
    if res["status"] == "open" or int(res["exit_date"]) > D:
        return "open"
    return res["status"]                                   # 'closed' | 'dropped'


def _since(state: dict, d: int) -> int:
    """Số phiên đã ghi SAU phiên d (gồm phiên đang ghi)."""
    return sum(1 for x in state["sessions"] if x > d)


def _pool(W: dict, sig: int, E: int, universe_sig: list) -> list:
    """Ứng viên đối chứng ngày tín hiệu `sig` (như backtest_swing.Pool, thứ tự mã): mã trong danh sách phiên tín hiệu,
    dữ liệu đủ & sạch, có giao dịch ở sig và có nến ở phiên kế tiếp E (vào lệnh cùng phiên với lệnh thật)."""
    key = (int(sig), int(E))
    if key not in W["pool"]:
        out = []
        for c in sorted(set(universe_sig)):
            rs = W["restricted"].get(c)
            if rs is None:
                continue
            t = _idx(rs, sig)
            if t is None or t + 1 >= rs.n or not (rs.ind["valid"][t] and rs.ind["tradable"][t]):
                continue
            if int(rs.date[t + 1]) != int(E):
                continue
            out.append((W["full"][c], t))
        W["pool"][key] = out
    return W["pool"][key]


def draw_baseline(W: dict, s: dict, code: str, sig: int, E: int, universe_sig: list) -> list:
    """20 lệnh ngẫu nhiên cùng ngày tín hiệu, cùng danh sách, cùng luật thoát, đúng trạng thái xuất phát (như
    backtest_swing.add_baseline); seed = seed_of(phiên tín hiệu, chiến lược, mã). Rút MỘT lần, ghi vào sổ."""
    cands = _pool(W, sig, E, universe_sig)
    rng = np.random.default_rng(BS.seed_of(int(sig), s["id"], code))
    out = []
    for _ in range(REPS):
        for _try in range(MAX_TRY):
            if not cands:
                break
            st, t = cands[int(rng.integers(len(cands)))]
            if not BS._state_ok(s["family"], st, t):
                continue
            if _sim(W, s, st, t) is not None:
                out.append(st.code)
                break
    return out


# ============================================================================ thống kê (chỉ từ sổ)
class _MarkSeries:
    """Giả lập Stock cho backtest_swing.portfolio từ giá đánh dấu đã GHI trong sổ (date, c, n) — danh mục tính lại
    được chỉ từ sổ, không cần tải lại nến và không lệch khi Naver điều chỉnh lịch sử."""

    def __init__(self, pts: dict):
        ds = sorted(pts)
        self.date = np.array(ds, dtype=np.int64)
        self.c = [float(pts[d]) for d in ds]
        self.n = len(ds)


def portfolio_from_ledger(ss: dict, sessions: list) -> dict:
    """backtest_swing.portfolio (rủi ro 0,5%/lệnh, ≤ 10 vị thế, lệnh không dừng lỗ rủi ro danh nghĩa 8%) trên lệnh đã
    đóng + lệnh đang mở (định giá theo đóng cửa đã ghi)."""
    book = [t for t in ss["trades"].values() if t["status"] in ("open", "closed")]
    if not book or not sessions:
        return {"mdd": 0.0, "taken": 0, "final": 1.0, "days": 0}
    pts: dict = {}
    for code, lst in ss["marks"].items():
        pts.setdefault(code, {}).update({int(d): float(px) for d, px in lst})
    for t in book:
        p = pts.setdefault(t["code"], {})
        if t["status"] == "closed":
            p.setdefault(t["exit_date"], t["exit"])        # phiên thoát: tất toán trước khi định giá — giá giữ chỗ
        p.setdefault(t["entry_date"], t["entry"])          # vào và thoát cùng phiên: không có giá đánh dấu
    series = {c: _MarkSeries(p) for c, p in pts.items()}
    trs = []
    for t in sorted(book, key=lambda x: (x["entry_date"], x["code"])):
        ms = series[t["code"]]
        d = {"status": t["status"], "code": t["code"], "e": int(np.searchsorted(ms.date, t["entry_date"])),
             "entry_date": t["entry_date"], "entry": t["entry"], "risk_pct": t["risk_pct"], "prio": t["prio"]}
        if t["status"] == "closed":
            d.update(x=int(np.searchsorted(ms.date, t["exit_date"])), exit_date=t["exit_date"], ret=t["ret"])
        trs.append(d)
    pf = BS.portfolio(trs, series, np.asarray(sorted(sessions), dtype=np.int64))
    return {k: v for k, v in pf.items() if k != "curve" and not str(k).startswith("_")}


def _exit_key(t: dict):
    return (t["exit_date"], t["sig"], t["code"])


def three_blocks(rets_by_exit) -> Optional[list]:
    """TC5: lệnh đã xếp theo ngày thoát → 3 khối liên tiếp gần bằng nhau (numpy.array_split) → TB mỗi khối."""
    r = np.asarray(rets_by_exit, dtype=float)
    if len(r) < BLOCKS_N:
        return None
    return [float(b.mean()) for b in np.array_split(r, BLOCKS_N)]


def p_one_sided(x, months, combo: str, tag: int, lo: int, hi: int, B: int) -> dict:
    """p một phía (H0: TB ≤ 0) cho Holm = max(bootstrap cụm tháng, bootstrap khối 3 tháng di động trên lưới tháng
    [lo, hi], t cụm CR1 bậc tự do K − 1) — ĐÚNG cách backtest_swing.strict_view tính p cho tiêu chí Holm (B) của cổng cũ.
    < 2 lệnh / < 2 tháng tín hiệu → p không xác định (NaN → Holm coi = 1). tag 0 = TC2, 1 = TC4 (seed + tag)."""
    nan = float("nan")
    x = np.asarray(x, dtype=float)
    out = {"p": nan, "boot": nan, "mbb": nan, "crt": nan, "K": len(set(months))}
    if len(x) < 2:
        return out
    out["boot"] = BS.boot_p(x, months, B=B, seed=BS.seed_of(combo, "shadow") + tag)
    lo_m, hi_m = min(min(months), lo // 100), max(max(months), hi // 100)
    out["mbb"] = BS.mbb_stats(x, months, BS.month_grid(lo_m, hi_m), B=B, seed=BS.seed_of(combo, "shadow-mbb") + tag)["p"]
    out["crt"] = BS.cluster_t(x, months)["p"]
    v = [out["boot"], out["mbb"], out["crt"]]
    out["p"] = float(max(v)) if all(_fin(float(z)) for z in v) else nan
    return out


def diff_stats(trades: list, combo: str, B: int, lo: int, hi: int) -> dict:
    """TC4: lợi suất − TB đối chứng ngẫu nhiên ghép cặp, KTC bootstrap cụm tháng tín hiệu, p như p_one_sided."""
    based = [t for t in trades if t.get("base_done") and _fin(t.get("base"))]
    nan = float("nan")
    out = {"n_based": len(based), "base_cov": (len(based) / len(trades)) if trades else nan,
           "diff_mean": nan, "diff_ci": (nan, nan), "p4_raw": nan, "p4_boot": nan, "p4_mbb": nan, "p4_crt": nan,
           "base_mean": nan}
    if based:
        d = np.array([t["ret"] - t["base"] for t in based])
        mo = [t["sig"] // 100 for t in based]
        out.update(diff_mean=float(d.mean()), base_mean=float(np.mean([t["base"] for t in based])))
        if len(d) >= 2:
            out["diff_ci"] = BS.boot_ci(d, mo, B=B, seed=BS.seed_of(combo, "shadow") + 1)
            p = p_one_sided(d, mo, combo, 1, lo, hi, B)
            out.update(p4_raw=p["p"], p4_boot=p["boot"], p4_mbb=p["mbb"], p4_crt=p["crt"])
    return out


def strategy_stats(ss: dict, sessions: list, s: dict, B: Optional[int] = None) -> dict:
    """Thống kê trên lệnh ĐÃ ĐÓNG tính tới phiên cuối của trạng thái: n, TB sau phí, KTC bootstrap cụm tháng tín hiệu
    (như backtest), p một phía cho Holm (max 3 cách), PF, chênh đối chứng + KTC, 3 khối, MDD danh mục, số lệnh bị bỏ /
    đóng cưỡng bức."""
    B = B or BOOT_N
    trades = list(ss["trades"].values())
    closed = sorted((t for t in trades if t["status"] == "closed"), key=_exit_key)
    seed = BS.seed_of(s["combo"], "shadow")
    r = np.array([t["ret"] for t in closed], dtype=float)
    mo = [t["sig"] // 100 for t in closed]
    lo = sessions[0] if sessions else (min(mo) * 100 if mo else 0)
    hi = sessions[-1] if sessions else (max(mo) * 100 if mo else 0)
    nan, nan2 = float("nan"), (float("nan"), float("nan"))
    p2 = p_one_sided(r, mo, s["combo"], 0, lo, hi, B) if mo else {"p": nan, "boot": nan, "mbb": nan, "crt": nan,
                                                                   "K": 0}
    jumps = [t for t in trades if t["status"] == "dropped" and t.get("why") == "jump"]
    js = [float(t["shadow_ret"]) for t in jumps if _fin(t.get("shadow_ret"))]
    out = {"n": len(closed), "open": sum(1 for t in trades if t["status"] == "open"),
           "pending": sum(1 for t in trades if t["status"] == "pending"),
           "void": sum(1 for t in trades if t["status"] == "void"),
           "dropped": sum(1 for t in trades if t["status"] == "dropped"),
           "dropped_jump": len(jumps),
           "dropped_revised": sum(1 for t in trades if t["status"] == "dropped" and t.get("why") == "data_revised"),
           "forced": sum(1 for t in closed if t.get("forced")),
           "jump_shadow_mean": float(np.mean(js)) if js else nan,
           "months": int(p2["K"]),
           "mean": float(r.mean()) if len(r) else nan, "win": float((r > 0).mean()) if len(r) else nan,
           "pf": BS.profit_factor(r) if len(r) else nan,
           "avg_r": float(np.mean([t["r"] for t in closed])) if closed else nan,
           "hold": float(np.mean([t["hold"] for t in closed])) if closed else nan,
           "ci": BS.boot_ci(r, mo, B=B, seed=seed) if len(r) >= 2 else nan2,
           "p2_raw": p2["p"], "p2_boot": p2["boot"], "p2_mbb": p2["mbb"], "p2_crt": p2["crt"],
           "blocks": three_blocks(r)}
    out.update(diff_stats(closed, s["combo"], B, lo, hi))
    pf = portfolio_from_ledger(ss, sessions)
    out["mdd"] = float(pf["mdd"])
    out["taken"] = int(pf.get("taken", 0))
    return out


def early_stop_reason(st: dict) -> Optional[str]:
    """Dừng sớm (vĩnh viễn): sau ≥ 40 lệnh đã đóng có tín hiệu trải ≥ 6 tháng, cận trên KTC 95% TB/lệnh sau phí < 0,
    HOẶC sụt giảm danh mục từ đầu > 30% (không cần số tháng). None = chưa dừng."""
    hi = st["ci"][1]
    months = int(st.get("months") or 0)
    if st["n"] >= EARLY_MIN_N and months >= MIN_MONTHS and _fin(hi) and hi < 0:
        return f"cận trên KTC 95% TB/lệnh {_pc(hi)} < 0 sau {st['n']} lệnh đã đóng ({months} tháng tín hiệu)"
    if _fin(st.get("mdd")) and st["mdd"] > BS.GATE["max_mdd"]:
        return f"sụt giảm danh mục {_pu(st['mdd'])} > {BS.GATE['max_mdd']:.0%}"
    return None


def holm_seq(sid: str, p_self: float, graded: dict, ids: list) -> float:
    """Holm tuần tự cho 5 chiến lược: chiến lược đã chấm giữ p đã chấm, chưa chấm / dừng sớm = 1 (bảo thủ: Holm
    hiệu chỉnh không giảm khi p khác tăng) → backtest_swing.holm."""
    pv = {k: 1.0 for k in ids}
    pv.update({k: (v if _fin(v) else 1.0) for k, v in graded.items()})
    pv[sid] = p_self if _fin(p_self) else 1.0
    return BS.holm(pv)[sid]


def gate_verdict(snap: dict, dstats: dict, p2h: float, p4h: float) -> dict:
    """Cổng đăng ký trước (6 tiêu chí) cho tập lệnh đóng băng."""
    g = BS.GATE
    ci = [_dec(x) for x in snap["ci"]]
    dci = list(dstats["diff_ci"])

    def gt0(x):
        return _fin(x) and x > 0

    mean, pf, mdd = _dec(snap["mean"]), _dec(snap["pf"]), _dec(snap["mdd"])
    blocks = [_dec(x) for x in (snap.get("blocks") or [])]
    pos_blocks = sum(1 for x in blocks if gt0(x))
    crit = [
        {"id": 1, "name": f"Số lệnh đã đóng (tín hiệu trải ≥ {MIN_MONTHS} tháng)", "value": snap["n"],
         "months": int(snap.get("months") or 0), "need": f"≥ {g['min_trades']} lệnh · ≥ {MIN_MONTHS} tháng",
         "pass": snap["n"] >= g["min_trades"] and int(snap.get("months") or 0) >= MIN_MONTHS},
        {"id": 2, "name": "TB/lệnh sau phí > 0, cận dưới KTC 95% > 0, p Holm (5 chiến lược) ≤ 0,025",
         "value": [_enc(mean), _enc(ci[0]), _enc(p2h)], "need": "> 0 · > 0 · ≤ 0,025",
         "pass": bool(gt0(mean) and gt0(ci[0]) and p2h <= HOLM_ALPHA)},
        {"id": 3, "name": "Profit factor", "value": _enc(pf), "need": f"≥ {g['min_pf']:.2f}",
         "pass": bool(not math.isnan(pf) and pf >= g["min_pf"])},
        {"id": 4, "name": "Vượt đối chứng ngẫu nhiên: chênh TB > 0, cận dưới KTC 95% > 0, p Holm ≤ 0,025",
         "value": [_enc(dstats["diff_mean"]), _enc(dci[0]), _enc(p4h)], "need": "> 0 · > 0 · ≤ 0,025",
         "pass": bool(gt0(dstats["diff_mean"]) and gt0(dci[0]) and p4h <= HOLM_ALPHA)},
        {"id": 5, "name": f"{BLOCKS_N} khối liên tiếp theo ngày thoát có TB > 0", "value": [_enc(x) for x in blocks],
         "need": f"≥ {BLOCKS_MIN_POS}/{BLOCKS_N} khối", "pass": pos_blocks >= BLOCKS_MIN_POS},
        {"id": 6, "name": "MDD danh mục rủi ro đều (≤ 10 vị thế)", "value": _enc(mdd), "need": f"≤ {g['max_mdd']:.0%}",
         "pass": bool(_fin(mdd) and mdd <= g["max_mdd"])},
    ]
    return {"pass": all(c["pass"] for c in crit), "criteria": crit, "failed": [c["id"] for c in crit if not c["pass"]]}


def _stats_json(st: dict) -> dict:
    out = {}
    for k, v in st.items():
        if k in ("ci", "diff_ci"):
            out[k] = [_enc(x) for x in v]
        elif k == "blocks":
            out[k] = None if v is None else [_enc(x) for x in v]
        elif isinstance(v, (int, np.integer)) and not isinstance(v, bool):
            out[k] = int(v)
        else:
            out[k] = _enc(v)
    return out


def status_label(stt: dict) -> str:
    s = stt.get("state")
    if s == "ghi":
        return (f"đang ghi ({stt.get('n', 0)}/{BS.GATE['min_trades']} lệnh, "
                f"{stt.get('months', 0)}/{MIN_MONTHS} tháng tín hiệu)")
    if s == "cho_cham":
        fz = stt.get("frozen") or {}
        return (f"đang ghi ({fz.get('n', stt.get('n', 0))}/{BS.GATE['min_trades']}, {fz.get('months', 0)} tháng tín hiệu) — đủ lệnh ở phiên "
                f"{_dmy(fz.get('session'))}, chờ {stt.get('waiting_base', 0)} lệnh đối chứng ngẫu nhiên đóng để chấm cổng")
    if s == "dung_som":
        sp = stt.get("stopped") or {}
        pre = {"dat": "dừng sớm sau khi đạt cổng", "cho_cham": "dừng sớm khi đang chờ chấm cổng"}.get(sp.get("after"),
                                                                                                   "dừng sớm")
        return pre + " — " + str(sp.get("reason") or "")
    if s == "dat":
        return "đạt cổng — chờ anh duyệt chạy thử"
    if s == "truot":
        return "trượt cổng"
    return str(s)


# ============================================================================ một phiên
def _marks_for(W: dict, ss: dict, D: int, carry: dict) -> tuple:
    """Giá đánh dấu phiên D cho lệnh đang giữ = đóng cửa phiên D. Không có nến D (mất dữ liệu) → giữ đóng cửa thật gần
    nhất, ghi 'stale'; nhảy giá bẩn chờ xác nhận → giữ giá đánh dấu trước đó, ghi 'jump'. → (marks, carried)."""
    marks, carried = {}, {}
    for tr in sorted((t for t in ss["trades"].values() if t["status"] == "open"), key=lambda t: t["code"]):
        code = tr["code"]
        own = [px for d, px in ss["marks"].get(code, []) if d >= tr["entry_date"]]
        last = float(own[-1]) if own else float(tr["entry"])
        if code in carry:
            marks[code], carried[code] = last, carry[code]
            continue
        st = W["full"].get(code)
        i = _idx(st, D) if st is not None and st.n else None
        if i is not None:
            marks[code] = float(st.c[i])
            continue
        if st is not None and st.n:
            pos = int(np.searchsorted(st.date, D, side="right")) - 1
            if pos >= 0 and int(st.date[pos]) >= tr["entry_date"]:
                last = float(st.c[pos])
        marks[code], carried[code] = last, "stale"
    return marks, carried


def _entry_info(s: dict, st, t: int) -> dict:
    """Giá vào (mở cửa t+1) + kế hoạch thoát — đúng swing.plan như trong swing.simulate (kết quả 'dropped' của simulate
    không mang giá vào nên lấy trực tiếp)."""
    entry = float(st.o[t + 1])
    q = S.plan(s["family"], s["p"], st, t, entry)
    return {"entry_date": int(st.date[t + 1]), "entry": entry, "stop": _enc(q["stop"]), "target": _enc(q["target"]),
            "risk_pct": float(q["risk_pct"])}


def _stale_run(ss: dict, state: dict, code: str, D: int, since: int) -> int:
    """Số phiên ghi liên tiếp (kết thúc ở D, tính cả D) mã không có nến, từ phiên `since`."""
    car = ss["carried"].get(code, {})
    n = 1
    for d in reversed(state["sessions"]):
        if d >= D:
            continue
        if d < since or car.get(d) != "stale":
            break
        n += 1
    return n


def _stale(ss: dict, tr: dict, D: int, emit, state: dict, note: dict) -> None:
    """Lệnh đang giữ không có nến phiên D. STALE_MAX phiên liên tiếp (hủy niêm yết / đổi mã / Naver không trả) → đóng
    cưỡng bức ở đóng cửa của phiên có nến thật cuối cùng (đã ghi trong sổ), TÍNH vào thống kê. Ngừng giao dịch vẫn có
    nến (khối lượng 0) nên không vào đây — theo swing.simulate (chờ)."""
    code = tr["code"]
    if _stale_run(ss, state, code, D, tr["entry_date"]) < STALE_MAX:
        note["stale"] = note.get("stale", 0) + 1
        return
    car = ss["carried"].get(code, {})
    real = [(d, px) for d, px in ss["marks"].get(code, []) if d >= tr["entry_date"] and d not in car]
    d_last, px = real[-1] if real else (tr["entry_date"], tr["entry"])
    gross = float(px) / float(tr["entry"]) - 1.0
    ret = gross - S.COST_RT
    hold = max(1, sum(1 for x in state["sessions"] if tr["entry_date"] <= x <= d_last))
    emit({"k": "exit", "code": code, "sig": tr["sig"], "entry_date": int(tr["entry_date"]), "exit_date": int(d_last),
          "exit": float(px), "reason": "ngung_gd_huy_niem_yet", "gross": gross, "ret": ret, "r": ret / tr["risk_pct"],
          "hold": int(hold), "forced": True})
    note["forced"] = note.get("forced", 0) + 1


def _path_ok(st, ss: dict, tr: dict, f: float, D: int) -> bool:
    """Lịch sử bị điều chỉnh theo hệ số f (chia tách / cổ phiếu thưởng / quyền): đóng cửa mới ở MỌI phiên đánh dấu thật
    đã ghi của lệnh (từ phiên vào) = giá đánh dấu cũ × f trong sai số REVISION_TOL → đường lợi suất không đổi. Không có
    giá đánh dấu thật nào để đối chiếu → không đủ bằng chứng (False)."""
    car = ss["carried"].get(tr["code"], {})
    checked = 0
    for d, px in ss["marks"].get(tr["code"], []):
        if d < tr["entry_date"] or d >= D or d in car:
            continue
        i = _idx(st, d)
        if i is None or abs(float(st.c[i]) / (float(px) * f) - 1.0) > REVISION_TOL:
            return False
        checked += 1
    return checked > 0


def _update_trade(W: dict, s: dict, ss: dict, tr: dict, D: int, emit, state: dict, note: dict, carry: dict) -> None:
    code, sig = tr["code"], tr["sig"]
    st = W["full"].get(code)
    if tr["status"] == "pending":
        if st is None:
            if _since(state, sig) >= STALE_MAX:
                emit({"k": "void", "code": code, "sig": sig, "why": "khong_co_nen", "date": D})
            else:
                note["pending_nodata"] = note.get("pending_nodata", 0) + 1
            return
        t = _idx(st, sig)
        if t is None:
            emit({"k": "void", "code": code, "sig": sig, "why": "data_revised", "date": D})
            return
        res = _sim(W, s, st, t)
        a = _as_of(res, st, t, D)
        if a == "pending":
            if t + 1 >= st.n and _since(state, sig) >= STALE_MAX:
                emit({"k": "void", "code": code, "sig": sig, "why": "khong_co_nen", "date": D})
            return
        if a == "void":
            emit({"k": "void", "code": code, "sig": sig, "why": "khong_khop", "date": int(st.date[t + 1])})
            return
        later = [x for x in state["sessions"] if x > sig]
        E = later[0] if later else D
        draws = draw_baseline(W, s, code, sig, E, state["universe"].get(sig, []))
        emit({"k": "entry", "code": code, "sig": sig, **_entry_info(s, st, t), "draws": draws})
    else:
        if st is None:
            _stale(ss, tr, D, emit, state, note)
            return
        t = _idx(st, sig)
        res = _sim(W, s, st, t) if t is not None else None
        if t is None or res is None or res["status"] == "pending" or t + 1 >= st.n \
                or int(st.date[t + 1]) != tr["entry_date"]:
            emit({"k": "drop", "code": code, "sig": sig, "why": "data_revised", "date": D})
            return
        f = float(st.o[t + 1]) / float(tr["entry"])
        if abs(f - 1.0) > REVISION_TOL:
            if not _path_ok(st, ss, tr, f, D):
                emit({"k": "drop", "code": code, "sig": sig, "why": "data_revised", "date": D})
                return
            emit({"k": "rescale", "code": code, "sig": sig, "factor": f, "date": D})
        a = _as_of(res, st, t, D)
    if a == "closed":
        emit({"k": "exit", "code": code, "sig": sig, "entry_date": int(res["entry_date"]),
              "exit_date": int(res["exit_date"]), "exit": float(res["exit"]), "reason": res["reason"],
              "gross": float(res["gross"]), "ret": float(res["ret"]), "r": float(res["r"]), "hold": int(res["hold"])})
    elif a == "dropped":
        j, x = int(res["exit_date"]), int(res["x"])
        if _since(state, j) >= JUMP_CONFIRM:
            emit({"k": "drop", "code": code, "sig": sig, "why": "jump", "date": j,
                  "shadow_ret": float(st.c[x]) / float(st.o[t + 1]) - 1.0 - S.COST_RT,
                  "jump_chg": float(st.c[x]) / float(st.c[x - 1]) - 1.0})
        else:
            carry[code] = "jump"
            note["jump_wait"] = note.get("jump_wait", 0) + 1
    elif a == "open" and _idx(st, D) is None:
        _stale(ss, ss["trades"][(code, sig)], D, emit, state, note)


def _resolve_base(W: dict, s: dict, tr: dict, D: int, emit, state: dict) -> None:
    """TB đối chứng khi mọi lệnh rút đã đóng. Lệnh rút bị bỏ vì nhảy giá (đã xác nhận) / lịch sử đổi → không tính; mã rút
    không có nến quá (giới hạn thời gian + BASE_STALE_EXTRA) phiên sau tín hiệu → coi như bị bỏ; không rút được lệnh nào
    → chốt ngay 'không có đối chứng'."""
    vals = []
    late = _since(state, tr["sig"]) > S.TIME_LIMIT[s["family"]] + BASE_STALE_EXTRA
    for c in tr["draws"]:
        st = W["full"].get(c)
        if st is None:
            if late:
                continue
            return                                            # chưa tải được → chờ lượt sau
        t = _idx(st, tr["sig"])
        if t is None:
            continue                                          # lịch sử đổi → coi như lệnh rút bị bỏ
        res = _sim(W, s, st, t)
        a = _as_of(res, st, t, D)
        if a == "closed":
            vals.append(float(res["ret"]))
        elif a == "dropped":
            if _since(state, int(res["exit_date"])) < JUMP_CONFIRM:
                return
        elif a in ("pending", "open"):
            if late and _idx(st, D) is None:
                continue                                      # dữ liệu đã dừng (hủy niêm yết) → coi như bị bỏ
            return
    emit({"k": "base", "code": tr["code"], "sig": tr["sig"], "base": float(np.mean(vals)) if vals else None,
          "base_n": len(vals)})


def _signals(W: dict, s: dict, ss: dict, D: int, universe: list) -> list:
    """Tín hiệu lúc đóng cửa D theo ĐÚNG mặt nạ backtest (đã giới hạn trong danh sách phiên); mã đang giữ bỏ qua (như
    swing.run_stock); S3 xếp hạng chéo bằng swing.s3_rank trên mọi mã đạt điều kiện (kể cả mã đang giữ, như run_combo)."""
    busy = {t["code"] for t in ss["trades"].values() if t["status"] == "open"}
    masks = W["masks"][s["id"]]
    cand = []
    for c in universe:
        rs = W["restricted"].get(c)
        if rs is None:
            continue
        t = _idx(rs, D)
        if t is not None and masks[c][t]:
            cand.append((c, rs, t))
    p = s["p"]
    if s["family"] == "S3":
        top = set(S.s3_rank([(c, float(rs.ind["mom_" + p["look"]][t])) for c, rs, t in cand], p["top"]))
        cand = [x for x in cand if x[0] in top]
    return [{"k": "signal", "code": c, "sig": int(D), "prio": _enc(S.priority(s["family"], rs, t, p))}
            for c, rs, t in sorted(cand, key=lambda x: x[0]) if c not in busy]


def _waiting_base(ss: dict) -> int:
    return sum(1 for k in (ss["frozen_keys"] or ()) if not ss["trades"][k].get("base_done"))


_NOTE_TEXT = {
    "stale": lambda n: f"{n} lệnh đang giữ không có nến phiên này — giữ đóng cửa thật gần nhất ({STALE_MAX} phiên liên "
                       "tiếp → đóng cưỡng bức)",
    "forced": lambda n: f"{n} lệnh đóng cưỡng bức vì mất dữ liệu {STALE_MAX} phiên liên tiếp (hủy niêm yết / đổi mã)",
    "pending_nodata": lambda n: f"{n} lệnh chờ khớp chưa tải được nến — chờ lượt sau",
    "jump_wait": lambda n: f"{n} lệnh đang giữ gặp nhảy giá bẩn, chờ {JUMP_CONFIRM} phiên xác nhận trước khi bỏ",
}


def process_session(state: dict, W: dict, strats: list, D: int, universe: list, meta: dict) -> dict:
    """Ghi phiên D: khớp lệnh chờ, cập nhật lệnh đang giữ, chốt đối chứng, thống kê, dừng sớm / cổng, tín hiệu mới.
    Mọi sự kiện được áp ngay vào trạng thái bằng _apply_event — cùng hàm khi đọc lại sổ."""
    D = int(D)
    m = W["mkt"]
    i = int(np.searchsorted(m["date"], D))
    idx = None
    if i < len(m["date"]) and int(m["date"][i]) == D:
        idx = {"close": _enc(m["close"][i]), "ma50": _enc(m["ma50"][i]), "regime": bool(m["regime"][i]),
               "week_start": bool(m["week_start"][i])}
    late = int((meta.get("late") or {}).get(D, 0))
    row = {"type": "session", "v": 1, "session": D, "logged_at": meta["at"], "late": late, "prereg": PREREG_SHA256[:12],
           "rules_hash": meta["rules_hash"], "code_hash": meta["code_hash"], "index": idx,
           "universe_asof": meta["at"], "universe_basis": meta["basis"].get(D, ""),
           "data": {"universe_n": len(universe), "missing_bars": meta["missing"].get(D, 0),
                    "missing_codes": list((meta.get("missing_codes") or {}).get(D, [])),
                    "caps_n": dict((meta.get("caps_n") or {}).get(D, {}))},
           "warnings": [], "universe": list(universe), "strategies": {}}
    state["sessions"].append(D)
    state["universe"][D] = list(universe)
    state["late"][D] = late
    ids = [s["id"] for s in strats]
    blocks, stats, notes = {}, {}, {}
    for s in strats:
        ss = state["st"][s["id"]]
        events: list = []
        carry: dict = {}

        def emit(ev, _ss=ss, _ev=events):
            _ev.append(ev)
            _apply_event(_ss, ev, D)

        live = sorted((k for k, t in ss["trades"].items() if t["status"] in ("pending", "open")),
                      key=lambda k: (k[1], k[0]))
        for k in live:
            _update_trade(W, s, ss, ss["trades"][k], D, emit, state, notes, carry)
        for k in sorted((k for k, t in ss["trades"].items() if t["status"] in ("open", "closed") and "draws" in t
                         and not t.get("base_done")), key=lambda k: (k[1], k[0])):
            _resolve_base(W, s, ss["trades"][k], D, emit, state)
        marks, carried = _marks_for(W, ss, D, carry)
        for c, px in marks.items():
            ss["marks"].setdefault(c, []).append((D, px))
        for c, why in carried.items():
            ss["carried"].setdefault(c, {})[D] = why
        blocks[s["id"]] = {"events": events, "marks": marks, "carried": carried, "emit": emit}
        stats[s["id"]] = strategy_stats(ss, state["sessions"], s)
    # ---- dừng sớm (MỌI phiên) / đóng băng tập chấm cổng / phán quyết (Holm tính chung các chiến lược chấm cùng phiên)
    graded = {"c2": {}, "c4": {}}
    for s in strats:
        v = state["st"][s["id"]]["status"].get("verdict")
        if v:
            graded["c2"][s["id"]], graded["c4"][s["id"]] = _dec(v["p2_raw"]), _dec(v["p4_raw"])
    new_status, ready = {}, {}
    lo = state["sessions"][0]
    for s in strats:
        sid, ss, st = s["id"], state["st"][s["id"]], stats[s["id"]]
        prev = ss["status"]
        stt = {"state": prev.get("state", "ghi"), "frozen": prev.get("frozen"), "verdict": prev.get("verdict"),
               "stopped": prev.get("stopped")}
        emit = blocks[sid]["emit"]
        if stt["state"] in EARLY_STATES:
            reason = early_stop_reason(st)
            if reason:
                was = stt["state"]
                stt.update(state="dung_som", stopped={"session": D, "reason": reason, "n": st["n"], "after": was})
                emit({"k": "early_stop", "reason": reason, "n": st["n"], "ci_hi": _enc(st["ci"][1]),
                      "mdd": _enc(st["mdd"]), "after": was})
        if stt["state"] == "ghi" and st["n"] >= BS.GATE["min_trades"] and int(st["months"]) >= MIN_MONTHS:
            keys = sorted((k for k, t in ss["trades"].items() if t["status"] == "closed"), key=lambda k: (k[1], k[0]))
            snap = {"session": D, "n": st["n"], "mean": _enc(st["mean"]), "ci": [_enc(x) for x in st["ci"]],
                    "p2_raw": _enc(st["p2_raw"]), "p2_boot": _enc(st["p2_boot"]), "p2_mbb": _enc(st["p2_mbb"]),
                    "p2_crt": _enc(st["p2_crt"]), "months": int(st["months"]), "pf": _enc(st["pf"]),
                    "blocks": None if st["blocks"] is None else [_enc(x) for x in st["blocks"]],
                    "mdd": _enc(st["mdd"])}
            emit({"k": "gate_freeze", "keys": [[c, sg] for c, sg in keys], **snap})
            stt.update(state="cho_cham", frozen=snap)
        if stt["state"] == "cho_cham":
            if _waiting_base(ss) == 0 or _since(state, ss["frozen_session"]) >= MAX_WAIT:
                ftr = [ss["trades"][k] for k in sorted(ss["frozen_keys"], key=lambda k: (k[1], k[0]))]
                ready[sid] = diff_stats(ftr, s["combo"], BOOT_N, lo, ss["frozen_session"])
        new_status[sid] = stt
    for sid, ds in ready.items():
        graded["c2"][sid] = _dec(new_status[sid]["frozen"]["p2_raw"])
        graded["c4"][sid] = ds["p4_raw"]
    for sid, ds in ready.items():
        stt = new_status[sid]
        p2h = holm_seq(sid, graded["c2"][sid], graded["c2"], ids)
        p4h = holm_seq(sid, graded["c4"][sid], graded["c4"], ids)
        v = gate_verdict(stt["frozen"], ds, p2h, p4h)
        v.update(session=D, p2_raw=_enc(graded["c2"][sid]), p4_raw=_enc(ds["p4_raw"]), p4_boot=_enc(ds["p4_boot"]),
                 p4_mbb=_enc(ds["p4_mbb"]), p4_crt=_enc(ds["p4_crt"]), p2_holm=_enc(p2h), p4_holm=_enc(p4h),
                 base_cov=_enc(ds["base_cov"]), n_based=ds["n_based"], diff_mean=_enc(ds["diff_mean"]),
                 diff_ci=[_enc(x) for x in ds["diff_ci"]])
        blocks[sid]["emit"]({"k": "verdict", **v})
        stt.update(state="dat" if v["pass"] else "truot", verdict=v)
    # ---- tín hiệu mới (chiến lược còn ghi / chờ chấm / đã đạt), trạng thái cuối phiên
    for s in strats:
        sid, ss = s["id"], state["st"][s["id"]]
        stt = new_status[sid]
        if stt["state"] in NEW_ENTRY_STATES:
            for ev in _signals(W, s, ss, D, universe):
                blocks[sid]["emit"](ev)
        st = dict(stats[sid])
        st["pending"] = sum(1 for t in ss["trades"].values() if t["status"] == "pending")
        # tham khảo: p Holm nếu chấm hôm nay (cùng quy tắc tuần tự với phán quyết; chiến lược khác chưa chấm = 1)
        oth2 = {k: v for k, v in graded["c2"].items() if k != sid}
        oth4 = {k: v for k, v in graded["c4"].items() if k != sid}
        st["p2_holm_now"] = holm_seq(sid, st["p2_raw"], oth2, ids)
        st["p4_holm_now"] = holm_seq(sid, st["p4_raw"], oth4, ids)
        stt.update(_stats_json(st))
        stt["waiting_base"] = _waiting_base(ss)
        stt["label"] = status_label(stt)
        ss["status"] = stt
        row["strategies"][sid] = {"events": blocks[sid]["events"], "marks": blocks[sid]["marks"],
                                  "carried": blocks[sid]["carried"], "status": stt}
    row["warnings"] = [_NOTE_TEXT[k](n) for k, n in sorted(notes.items()) if n]
    return row


# ============================================================================ export (KHÔNG mã, KHÔNG giá vào)
_SUM_KEYS = ("n", "open", "pending", "void", "dropped", "dropped_jump", "dropped_revised", "forced", "jump_shadow_mean",
             "months", "mean", "win", "pf", "avg_r", "hold", "ci", "p2_raw", "p2_boot", "p2_mbb", "p2_crt",
             "p2_holm_now", "diff_mean", "diff_ci", "p4_raw", "p4_boot", "p4_mbb", "p4_crt", "p4_holm_now",
             "base_mean", "base_cov", "blocks", "mdd", "taken", "waiting_base")


def _short(v: dict) -> dict:
    return {"frozen": str(v.get("frozen") or "")[:12], "now": str(v.get("now") or "")[:12], "ok": bool(v.get("ok"))}


def export_payload(state: dict, strats: list, rc: dict, meta: dict) -> dict:
    """Bản tóm tắt cho Google Sheet: trạng thái + thống kê từng chiến lược, số lệnh đang giữ, mã băm sổ. Danh sách trắng
    từng khóa — không mã cổ phiếu, không giá vào, không danh sách tín hiệu."""
    sess = state["sessions"]
    led = meta.get("ledger") or {}
    out = {"schema": EXPORT_SCHEMA, "run_status": meta["run_status"], "at": meta["now"].strftime("%d/%m/%Y %H:%M"),
           "session_date": _d8(sess[-1]).isoformat() if sess else None,
           "sessions_logged_this_run": meta.get("logged", 0), "ledger_sessions": len(sess),
           "late_sessions": sum(1 for v in state["late"].values() if v),
           "first_session": _d8(meta["first"]).isoformat(),
           "ledger": {"rows": int(led.get("rows") or 0), "sha256": led.get("sha256")},
           "rule_check": dict({k: _short(rc[k]) for k in _RC_KEYS}, ok=rc["ok"], prereg_sha256=PREREG_SHA256[:12],
                              prereg_ok=True, shadow_sha256=str(meta.get("shadow") or "")[:12],
                              shadow_ok=bool(meta.get("shadow_ok", True))),
           "disclaimer": DISCLAIMER, "warnings": list(meta.get("warnings") or []),
           "summary": {"title": "Sổ ghi ngầm lướt sóng — 5 chiến lược đăng ký trước (dữ liệu mới từ 02/12/2026)",
                       "strategies": []}}
    for s in strats:
        stt = state["st"][s["id"]]["status"]
        row = {"id": s["id"], "combo": s["combo"], "name": s["name"], "state": stt.get("state"),
               "status": stt.get("label") or status_label(stt)}
        row.update({k: stt.get(k) for k in _SUM_KEYS})
        fz = stt.get("frozen") or None
        row["frozen"] = None if not fz else {"session": _d8(fz["session"]).isoformat(), "n": fz.get("n"),
                                             "months": fz.get("months")}
        v = stt.get("verdict") or None
        row["verdict"] = None if not v else {"session": _d8(v["session"]).isoformat(), "pass": v["pass"],
                                             "failed": v.get("failed"), "p2_holm": v.get("p2_holm"),
                                             "p4_holm": v.get("p4_holm"),
                                             "criteria": [{"id": c["id"], "pass": c["pass"], "value": c["value"]}
                                                          for c in v.get("criteria", [])]}
        sp = stt.get("stopped") or None
        row["stopped"] = None if not sp else {"session": _d8(sp["session"]).isoformat(), "reason": sp.get("reason"),
                                              "after": sp.get("after")}
        out["summary"]["strategies"].append(row)
    return out


def summary_text(p: dict, preview: Optional[dict] = None) -> str:
    rc = p["rule_check"]
    sd = p["session_date"]
    led = p.get("ledger") or {}
    L = [f"SỔ GHI NGẦM lướt sóng · {p['run_status']} · phiên mới nhất {_dmy(int(sd.replace('-', ''))) if sd else '—'}"
         f" · lượt này {p['sessions_logged_this_run']} phiên · sổ {p['ledger_sessions']} phiên"
         f"{' · sổ ' + str(led.get('sha256')) if led.get('sha256') else ''}",
         f"Luật v{BS.PROTOCOL['version']} {rc['rules_hash']['now']} {'✓' if rc['rules_hash']['ok'] else '✗'} · swing.py "
         f"{rc['code_hash']['now']} {'✓' if rc['code_hash']['ok'] and rc['swing_sha256']['ok'] else '✗'} · "
         f"backtest_swing.py {rc['backtest_swing_sha256']['now']} {'✓' if rc['backtest_swing_sha256']['ok'] else '✗'}"
         f" · đăng ký {rc['prereg_sha256']} ✓ · swing_shadow.py {rc['shadow_sha256']} "
         f"{'✓' if rc['shadow_ok'] else '✗ (khác dòng đầu sổ)'}"]
    if preview:
        L.append(f"XEM TRƯỚC phiên {_dmy(preview['session'])} (chưa tới phiên đầu "
                 f"{_dmy(int(p['first_session'].replace('-', '')))} — KHÔNG ghi): "
                 f"danh sách {preview['universe_n']} mã ({preview['caps_n']}), thiếu nến {preview['missing']}, KOSPI "
                 f"{'>' if preview['regime'] else '≤'} MA50 → lọc thị trường {'BẬT' if preview['regime'] else 'TẮT'}"
                 f"{', phiên đầu tuần' if preview['week_start'] else ''}")
    for r in p["summary"]["strategies"]:
        ci = r.get("ci") or [None, None]
        dci = r.get("diff_ci") or [None, None]
        extra = f" · tín hiệu phiên xem trước {preview['signals'][r['id']]}" if preview else ""
        L.append(f"{r['id']:<4}{r['combo'].split(':')[1]:<18} {r['status']} · đang giữ {r.get('open') or 0} · chờ khớp "
                 f"{r.get('pending') or 0} · TB {_pc(r.get('mean'))} (KTC {_pc(ci[0])} → {_pc(ci[1])}, "
                 f"{r.get('months') or 0} tháng) · PF {_nm(r.get('pf'))} · vượt ngẫu nhiên {_pc(r.get('diff_mean'))} "
                 f"(KTC dưới {_pc(dci[0])}) · MDD {_pu(r.get('mdd'))} · bỏ nhảy giá {r.get('dropped_jump') or 0}"
                 f"{extra}")
    for w in p.get("warnings") or []:
        L.append(f"⚠️ {w}")
    L.append(p["disclaimer"])
    return "\n".join(L)


# ============================================================================ lượt chạy
def _session_fresh(last: int, now: _dt.datetime) -> bool:
    """Phiên gần nhất là phiên của lượt chạy này: hôm nay, hoặc hôm qua khi chạy trước 09:00 KST (lịch bị trễ qua
    nửa đêm) — như bot_hunt.session_is_fresh."""
    today = now.date()
    d = _d8(last)
    return d == today or (now.hour < 9 and d == today - _dt.timedelta(days=1))


def _weekend(now: _dt.datetime) -> bool:
    """Thứ Bảy / Chủ nhật: không có phiên — bỏ qua không gọi mạng (trừ rạng sáng thứ Bảy: phiên thứ Sáu chạy trễ)."""
    if now.weekday() < 5:
        return False
    return not (now.hour < 9 and (now.date() - _dt.timedelta(days=1)).weekday() < 5)


def _cal_days(now: _dt.datetime) -> int:
    return (now.date() - _d8(BARS_FROM)).days + 5


def _meta(now, rc, first, run_status, **kw) -> dict:
    return dict({"now": now, "first": first, "run_status": run_status, "at": now.isoformat(timespec="seconds"),
                 "rules_hash": rc["rules_hash"]["frozen"], "code_hash": rc["code_hash"]["frozen"]}, **kw)


def _led_info(text: str) -> dict:
    n = text.count("\n") if text else 0
    return {"rows": n, "sha256": _sha_text(text)[:16] if text else None}


def run(now: _dt.datetime, write: bool = True, export: Optional[str] = None, dry_run: bool = False,
        progress=None, catch_up: bool = False) -> int:
    """Một lượt chạy. RefuseError → thoát 2 ở main (không ghi gì)."""
    doc = load_prereg()
    rc = rule_check(doc)
    if not rc["ok"]:
        bad = ", ".join(f"{k} {str(rc[k]['now'])[:12]} (đăng ký {str(rc[k]['frozen'])[:12]})" for k in _RC_KEYS
                        if not rc[k]["ok"])
        raise RefuseError(f"mã băm lệch bản đăng ký — {bad}: TỪ CHỐI GHI, không sửa luật / không ghi tiếp khi mã "
                          "nguồn luật đã đổi")
    strats = strategies(doc)
    first = first_session(doc)
    shadow = _sha_file(SHADOW_FILE)
    raw_text, rows = read_ledger()
    validate_ledger(rows, strats, rc, first, shadow=shadow)
    check_anchor(raw_text, rows, read_anchor())
    state = fold(rows, strats)
    base_meta = {"ledger": _led_info(raw_text), "shadow": shadow, "shadow_ok": True}

    def finish(status: str, warnings: list) -> int:
        payload = export_payload(state, strats, rc, _meta(now, rc, first, status, warnings=warnings, **base_meta))
        if write and export:
            _write_atomic(export, json.dumps(payload, ensure_ascii=False, indent=1) + "\n")
        print(summary_text(payload))
        return 0

    if _weekend(now):
        print("BỎ QUA: cuối tuần, không có phiên — không ghi sổ.")
        return finish("BỎ QUA", ["cuối tuần — không có phiên"])
    cal_days = _cal_days(now)
    kraw = _fetch_one("KOSPI", cal_days)
    if not kraw:
        raise RefuseError("không tải được nến chỉ số KOSPI")
    today = int(now.strftime("%Y%m%d"))
    seen = [int(x) for x in kraw.get("date") or [] if int(x) <= today]
    if not seen:
        raise RefuseError("nến chỉ số KOSPI rỗng")
    if not _session_fresh(max(seen), now):
        # chỉ số không có phiên hôm nay: sàn nghỉ / Naver chưa cập nhật — hay nến chỉ số bị trễ? Hỏi 3 mã lớn nhất.
        canary = [str(r["ticker"]) for r in eligible(_fetch_caps())[:3]]
        fresh = 0
        for c in canary:
            ds = [int(x) for x in (_fetch_one(c, 30).get("date") or []) if int(x) <= today]
            fresh += bool(ds) and _session_fresh(max(ds), now)
        if canary and fresh * 2 > len(canary):
            raise RefuseError(f"nến chỉ số KOSPI thiếu phiên mới nhất (dừng ở {_dmy(max(seen))}) trong khi cổ phiếu "
                              "đã có phiên hôm nay")
        why = (f"chưa có phiên hôm nay (phiên gần nhất {_dmy(max(seen))}) — ngày nghỉ sàn hoặc Naver chưa cập nhật; "
               "lượt sau tự bù")
        print(f"BỎ QUA: {why} — không ghi sổ.")
        return finish("BỎ QUA", [why])
    kospi = prepare(kraw, now)
    if not kospi or len(kospi["date"]) < 60:
        raise RefuseError("nến chỉ số KOSPI thiếu")
    cal = [int(d) for d in kospi["date"]]
    Lst = cal[-1]
    last_logged = state["sessions"][-1] if state["sessions"] else 0
    todo = [d for d in cal if d >= first and d > last_logged]
    preview = None
    if not todo:
        if dry_run and Lst < first and not state["sessions"]:
            todo, preview = [Lst], {"session": Lst}
        else:
            status = "CHƯA TỚI PHIÊN ĐẦU" if Lst < first else "KHÔNG CÓ PHIÊN MỚI"
            return finish(status, list(rows[-1].get("warnings") or []) if len(rows) > 1 else [])
    limit = MAX_CATCHUP if rows else MAX_CATCHUP_NEW
    if write and not preview and len(todo) > limit and not catch_up:
        raise RefuseError(f"cần ghi {len(todo)} phiên một lượt (> {limit}{'' if rows else ', sổ chưa có'}; từ "
                          f"{_dmy(todo[0])}) — ghi bù dài dùng vốn hóa hôm nay cho phiên cũ. Nếu anh chấp nhận, chạy lại "
                          "với --catch-up")
    # ---- danh sách gốc + nến mới
    caps = _fetch_caps()
    elig = eligible(caps)
    caps_check(caps, elig)
    cands = elig[:N_FETCH]
    mk = {str(r["ticker"]): r.get("market") for r in cands}
    need = codes_needed(state)
    codes = list(dict.fromkeys([str(r["ticker"]) for r in cands] + sorted(need)))
    raw = fetch_bars(codes, cal_days, progress)
    bars = {c: prepare(raw.get(c), now) for c in codes}
    lasts = [int(b["date"][-1]) for b in bars.values() if b and len(b["date"])]
    if lasts and sum(1 for x in lasts if x > Lst) > len(lasts) / 2:
        raise RefuseError(f"nến chỉ số KOSPI thiếu phiên mới nhất (dừng ở {_dmy(Lst)})")
    bars = {c: ({k: v[b["date"] <= Lst] for k, v in b.items()} if b else {}) for c, b in bars.items()}
    holes = index_holes(bars, cal, max(last_logged, first - 1), Lst)
    if holes:
        raise RefuseError(f"chỉ số KOSPI thiếu phiên {', '.join(_dmy(x) for x in holes[:3])} mà cổ phiếu có — phiên đó "
                          "sẽ bị bỏ vĩnh viễn; lượt sau chạy lại")
    universes, basis, missing, missing_codes, caps_n, late = {}, {}, {}, {}, {}, {}
    prev_u = state["universe"].get(last_logged) if last_logged else None
    for D in todo:
        u = universe_for(D, cands, bars)
        if len(u) < MIN_UNIVERSE:
            raise RefuseError(f"danh sách phiên {_dmy(D)} chỉ có {len(u)} mã (< {MIN_UNIVERSE})")
        miss = sorted(c for c in u if not _has_bar(bars.get(c), D))
        if len(miss) > MAX_MISSING * len(u):
            raise RefuseError(f"thiếu nến phiên {_dmy(D)} cho {len(miss)}/{len(u)} mã (> {MAX_MISSING:.0%}) sau khi tải "
                              "lại — lượt sau chạy lại")
        if prev_u:
            ov = len(set(u) & set(prev_u)) / max(len(prev_u), 1)
            if ov < MIN_OVERLAP:
                raise RefuseError(f"danh sách phiên {_dmy(D)} chỉ trùng {ov:.0%} với phiên ghi trước (< "
                                  f"{MIN_OVERLAP:.0%}) — danh sách vốn hóa bất thường; lượt sau chạy lại")
        prev_u = u
        universes[D], missing[D], missing_codes[D] = u, len(miss), miss
        caps_n[D] = {m: sum(1 for c in u if mk.get(c) == m) for m in MARKETS}
        late[D] = len(cal) - 1 - cal.index(D)
        basis[D] = ("vốn hóa lúc chạy" if D == Lst else
                    "vốn hóa lúc chạy × đóng cửa phiên / đóng cửa mới nhất (phiên bù)")
    W = build_world({c: b for c, b in bars.items() if b}, kospi, strats, {**state["universe"], **universes})
    meta = _meta(now, rc, first, "XEM TRƯỚC" if preview else ("CHẠY THỬ — không ghi" if dry_run else "OK"),
                 basis=basis, missing=missing, missing_codes=missing_codes, caps_n=caps_n, late=late, **base_meta)
    new_rows = [process_session(state, W, strats, D, universes[D], meta) for D in todo]
    warnings = sorted({w for r in new_rows for w in r.get("warnings") or []})
    if any(late[D] for D in todo) and not preview:
        warnings.append(f"ghi bù {sum(1 for D in todo if late[D])} phiên trễ (vốn hóa phiên cũ ước từ vốn hóa hôm nay)")
    if preview:
        r0 = new_rows[0]
        preview.update(universe_n=len(universes[Lst]), missing=missing[Lst], regime=bool((r0["index"] or {}).get(
            "regime")), week_start=bool((r0["index"] or {}).get("week_start")),
            caps_n=", ".join(f"{m} {n}" for m, n in caps_n[Lst].items()),
            signals={sid: sum(1 for e in b["events"] if e["k"] == "signal") for sid, b in r0["strategies"].items()})
    led = base_meta["ledger"]
    if write and not preview:
        text = raw_text
        if not rows:
            text = _line({"type": "header", "schema": LEDGER_SCHEMA, "prereg_sha256": PREREG_SHA256,
                          "rules_hash": rc["rules_hash"]["frozen"], "code_hash": rc["code_hash"]["frozen"],
                          "swing_sha256": rc["swing_sha256"]["frozen"],
                          "backtest_swing_sha256": rc["backtest_swing_sha256"]["frozen"], "shadow_sha256": shadow,
                          "first_session": first, "created_at": meta["at"],
                          "strategies": [{"id": s["id"], "combo": s["combo"]} for s in strats],
                          "note": "Sổ ghi ngầm — CHỨA MÃ cổ phiếu, không đưa lên git (repo công khai)."}) + "\n"
        if read_ledger()[0] != raw_text:
            raise RefuseError("sổ bị ghi bởi tiến trình khác trong lúc chạy")
        new_text = text + "".join(_line(r) + "\n" for r in new_rows)
        if raw_text:
            _write_atomic(_bak_path(), raw_text)
        _write_atomic(LEDGER_PATH, new_text)
        write_anchor(new_text, new_text.count("\n"), todo[-1])
        led = _led_info(new_text)
    payload = export_payload(state, strats, rc, dict(meta, logged=0 if preview else len(new_rows), warnings=warnings,
                                                     ledger=led))
    if preview:                                       # phiên xem trước KHÔNG thuộc sổ
        payload.update(session_date=None, ledger_sessions=0, late_sessions=0)
    if write and export and not preview:
        _write_atomic(export, json.dumps(payload, ensure_ascii=False, indent=1) + "\n")
    print(summary_text(payload, preview))
    return 0


def status_mode() -> int:
    """--status: thống kê đã ghi trong sổ (không tải mạng). Mã nguồn đổi / mốc lệch → báo, không chặn đọc."""
    doc = load_prereg()
    rc = rule_check(doc)
    strats = strategies(doc)
    first = first_session(doc)
    raw, rows = read_ledger()
    validate_ledger(rows, strats, rc, first)
    shadow = _sha_file(SHADOW_FILE)
    warns = []
    shadow_ok = not rows or rows[0].get("shadow_sha256") == shadow
    if not shadow_ok:
        warns.append("swing_shadow.py khác dòng đầu sổ — lượt chạy sẽ từ chối ghi")
    try:
        check_anchor(raw, rows, read_anchor())
    except RefuseError as e:
        warns.append(str(e))
    state = fold(rows, strats)
    now = GD.now_kst()
    st = "SỔ CHƯA MỞ" if not rows else ("MÃ BĂM LỆCH — lượt chạy sẽ từ chối ghi" if not rc["ok"] else "ĐỌC SỔ")
    print(_hide(summary_text(export_payload(state, strats, rc, _meta(
        now, rc, first, st, warnings=warns, ledger=_led_info(raw), shadow=shadow, shadow_ok=shadow_ok)))))
    return 0


def _parse_as_of(s: str) -> _dt.datetime:
    s = s.strip()
    t = _dt.datetime.fromisoformat(s if "T" in s or " " in s else s + "T20:45")
    return t.replace(tzinfo=GD.KST) if t.tzinfo is None else t.astimezone(GD.KST)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="KCI sổ ghi ngầm lướt sóng (5 chiến lược đăng ký trước)")
    ap.add_argument("--export", metavar="PATH", help=f"ghi export ra PATH (mặc định {os.path.basename(EXPORT_PATH)})")
    ap.add_argument("--dry-run", action="store_true", help="tải + tính, in tóm tắt — không ghi sổ, không ghi export")
    ap.add_argument("--catch-up", action="store_true",
                    help=f"cho phép ghi bù > {MAX_CATCHUP} phiên một lượt (> {MAX_CATCHUP_NEW} khi chưa có sổ)")
    ap.add_argument("--status", action="store_true", help="in thống kê đã ghi trong sổ, không tải mạng")
    ap.add_argument("--as-of", metavar="YYYY-MM-DD[THH:MM]", help="CHỈ cho test: đồng hồ giả (giờ Hàn)")
    args = ap.parse_args(argv)
    try:
        if args.status:
            return status_mode()
        now = _parse_as_of(args.as_of) if args.as_of else GD.now_kst()
        if args.as_of and not args.dry_run and os.path.abspath(LEDGER_PATH) == os.path.abspath(_DEFAULT_LEDGER):
            _say("TỪ CHỐI: --as-of chỉ dùng cho test — với sổ thật phải kèm --dry-run.")
            return 2
        prog = (lambda i, n: _say(f"  tải nến {i}/{n}"))
        if args.dry_run:
            return run(now, write=False, export=None, dry_run=True, progress=prog)
        export = args.export or EXPORT_PATH
        _check_export_path(export)
        if not _lock():
            _say(f"LƯỢT CHẠY HỎNG — không ghi gì: một lượt chạy khác đang chạy (khóa {os.path.basename(_lock_path())})")
            return 2
        try:
            _remove(export)                   # trước mọi bước mạng: thoát 1/2 không để lại export cũ
            return run(now, write=True, export=export, progress=prog, catch_up=args.catch_up)
        finally:
            _unlock()
    except RefuseError as e:
        _say(f"LƯỢT CHẠY HỎNG — không ghi sổ, không ghi export: {_hide(str(e))}")
        return 2


def _main_safe(argv=None) -> int:
    """main(); lỗi không mong đợi in ra SAU KHI che khóa / token / mã cổ phiếu."""
    try:
        return main(argv)
    except Exception as e:
        import traceback
        print(_hide("".join(traceback.format_exception(type(e), e, e.__traceback__))), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(_main_safe())
