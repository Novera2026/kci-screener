"""
🧮 Quy trình định giá 5 bước cho 1 mã: ① so sánh đối thủ trong & ngoài nước → ② phân tích & bóc tách tài chính →
③ chất lượng tài sản → ④ định giá theo mô hình hợp ngành → ⑤ kết luận & đánh giá tổng quan. Mỗi bước ghi vào hồ sơ
(dossier.py) cho bước sau và trang sàng lọc. Logic ở peers / analysis / pipeline / sector_models; trang này là giao diện.
"""
from __future__ import annotations

import io
import os
import sys

import pandas as pd
import streamlit as st

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
try:                                                   # cloud: key nằm trong Secrets
    for _k in ("DART_API_KEY", "TOSS_CLIENT_ID", "TOSS_CLIENT_SECRET"):
        if _k not in os.environ and _k in st.secrets:
            os.environ[_k] = str(st.secrets[_k])
except Exception:
    pass

import analysis as AN                                 # noqa: E402
import dcf as DCF                                      # noqa: E402
import dossier as DS                                   # noqa: E402
import peers as PR                                     # noqa: E402
import pipeline as P                                   # noqa: E402
import sector_models as P_S                            # noqa: E402
import valuation as V                                  # noqa: E402
import guard as GD                                     # noqa: E402
from screener import TickerRegistry                    # noqa: E402

import ui_theme as _UI                     # noqa: E402 — icon app KCI
st.set_page_config(page_title="Quy trình định giá — KCI", page_icon=_UI.ICON, layout="wide")
st.title("🧮 Quy trình định giá")
GD.owner_panel()
st.caption("Năm bước cho **một mã**: ① so sánh đối thủ **trong & ngoài nước** → ② phân tích & bóc tách tài chính → "
           "③ chất lượng tài sản → ④ định giá theo mô hình hợp ngành → ⑤ kết luận & đánh giá tổng quan. Kết quả mỗi "
           "bước được **lưu vào hồ sơ** cho bước sau. Mọi mô hình định giá phải qua **cổng số** "
           f"(giá trị trong {V.RELIABLE_BAND[0]}–{V.RELIABLE_BAND[1]}× giá và {V.IRRECONCILABLE[0]}–"
           f"{V.IRRECONCILABLE[1]}× phép neo peer) mới được vào kết luận.")


# ---------------------------------------------------------------------------- dữ liệu (cache)
@st.cache_resource
def _reg():
    return TickerRegistry()


# ---------------------------------------------------------------------------- dữ liệu
# HAI LOẠI DỮ LIỆU — không trộn:
#  • TĨNH (BCTC Naver/DART, danh sách đối thủ): chỉ đổi khi DN nộp báo cáo → cache để nhanh.
#  • THỊ TRƯỜNG (giá, vốn hóa, P/E–P/B đối thủ, beta, Rf): KHÔNG cache, KHÔNG dùng lại kết quả cũ — lấy mới mỗi lần
#    bấm "Bắt đầu" (hoặc 🔄). Trong MỘT lần phân tích (sửa giả định, đổi bước) giữ nguyên ảnh chụp đó cho nhất quán.
def _fresh_rf() -> dict:
    """Rf mới + tình trạng nguồn {value, live, note, source, asof} (screener.rf_for_valuation)."""
    from screener import RF_HARD_DEFAULT, rf_for_valuation
    try:
        return rf_for_valuation()
    except Exception:
        return {"value": RF_HARD_DEFAULT, "live": False, "source": "mặc định cố định", "asof": "",
                "note": f"Không lấy được Rf — dùng mặc định {RF_HARD_DEFAULT * 100:.1f}%"}


def _sync_rf(force: bool = False) -> None:
    """Lấy Rf mới khi mở trang hoặc khi bắt đầu một lần phân tích mới (Bắt đầu / 🔄 / 'Mở trong 🧮' từ trang khác).
    Ô Rf theo giá trị mới nếu người dùng chưa tự sửa. Gọi TRƯỚC khi dựng ô nhập (sau đó không sửa được as_rf)."""
    if not force and "_rf_auto" in st.session_state and "_rf_stat" in st.session_state:
        return                            # (phiên mở trước bản 15/11 chưa có _rf_stat → lấy lại một lần)
    d = _fresh_rf()
    new = round(d["value"] * 100, 2)
    if st.session_state.get("as_rf") == st.session_state.get("_rf_auto"):
        st.session_state["as_rf"] = new
    st.session_state["_rf_auto"], st.session_state["_rf_stat"] = new, d


class _Incomplete(Exception):
    """Lượt lấy dữ liệu tĩnh bị thiếu do lỗi nguồn — mang theo kết quả để dùng tạm, KHÔNG được lưu cache."""


def _load_static_raw(tk: str, industry_kr: str, n_peers: int) -> dict:
    """BCTC của mã + danh sách đối thủ trong nước và BCTC của họ (không có giá/vốn hóa/beta).
    dart_errors / peer_errors: thông báo khi DART lỗi (khác 'không có báo cáo') — kết quả khi đó không đầy đủ."""
    from financials import fetch_financials
    import concurrent.futures as _cf
    reg = _reg()
    fin = fetch_financials(tk)
    errs: list = []
    extras = {}
    try:
        import dart_api
        extras = dart_api.valuation_extras(tk, errors=errs) or {}
    except Exception:
        errs.append("lỗi đọc số liệu DART cho EV/FCFF")
    try:
        fs_full = AN.fetch_full(tk, errors=errs)
    except Exception:
        fs_full = None
        errs.append("lỗi đọc BCTC đầy đủ DART")
    try:
        fs_q = AN.quarter_series(AN.fetch_quarter_reports(tk, errors=errs))       # BCTC quý DART (đã nộp → cache)
    except Exception:
        fs_q = []
        errs.append("lỗi đọc BCTC quý DART")
    list_errs: list = []          # gợi ý Naver / danh sách ngành lỗi → bộ đối thủ co lại (không được lưu cache)
    peer_dropped: list = []       # mã bị loại khỏi bộ đối thủ (cùng tập đoàn / holding) — hiện ở bảng ①
    ptk = PR.domestic_candidates(tk, industry_kr, reg, n=n_peers, errors=list_errs, dropped=peer_dropped)
    peer_errs: list = []

    def _pfs(t):
        try:
            return AN.fetch_full(t, errors=peer_errs)
        except Exception:
            peer_errs.append("lỗi đọc BCTC đối thủ")
            return None
    peer_fins, peer_fs = {}, {}
    if ptk:
        import dart_api as _Dp
        with _cf.ThreadPoolExecutor(max_workers=5, **_Dp.pool_kwargs()) as ex:   # luồng phụ gọi DART: hạn mức phiên
            peer_fins = dict(zip(ptk, ex.map(fetch_financials, ptk)))
            peer_fs = dict(zip(ptk, ex.map(_pfs, ptk)))
    return {"annual": fin.get("annual", []), "quarters": fin.get("quarter", []), "extras": extras,
            "fs_full": fs_full, "fs_q": fs_q, "ptk": ptk, "peer_fins": peer_fins, "peer_fs": peer_fs,
            "dart_errors": list(dict.fromkeys(errs)), "peer_errors": len(peer_errs),
            "peer_list_errors": list(dict.fromkeys(list_errs)), "peer_dropped": peer_dropped,
            "naver_empty": not (fin.get("annual") or fin.get("quarter")), "naver_error": fin.get("_error"),
            # BCTC Naver của ĐỐI THỦ lỗi → EBIT 4 quý / EV-EBIT và hồ sơ đối thủ thiếu: không được cache chung 6 giờ
            "peer_naver_errors": [t for t, f in peer_fins.items() if (f or {}).get("_error")]}


@st.cache_data(ttl=6 * 3600, max_entries=200, show_spinner=False)
def _load_static_ok(tk: str, industry_kr: str, n_peers: int, nonce: int = 0) -> dict:
    """nonce: tăng khi người dùng bấm 🔄 trên MÃ NÀY → lấy lại (bản cache cũ của người khác vẫn giữ, không bị xóa;
    mã khác vẫn dùng bản cache chung nonce 0)."""
    d = _load_static_raw(tk, industry_kr, n_peers)
    if (d["dart_errors"] or d["peer_errors"] or d["naver_empty"] or d.get("naver_error") or d["peer_list_errors"]
            or d.get("peer_naver_errors")):
        raise _Incomplete(d)            # ngoại lệ không được st.cache_data lưu → lần chạy sau tự lấy lại
    return d


def _load_static(tk: str, industry_kr: str, n_peers: int) -> dict:
    """Dữ liệu tĩnh, cache 6 giờ CHỈ KHI lấy đủ. Trước 15/11/2026 một lượt lấy lỗi (DART từ chối kết nối) bị giữ 6
    giờ và nút 🔄 không xóa được — Samsung ra 141.607 thay vì 183.820 ở cùng mức giá.

    Lượt lấy THIẾU được giữ trong phiên của người dùng (không dùng chung, không quá một lần phân tích) để mỗi lần bấm
    một nút không gọi lại ~30 lượt Naver/DART; chỉ lấy lại khi bắt đầu phân tích mới hoặc bấm 🔄 (vp_force)."""
    key = (tk, industry_kr, n_peers)
    tmp = st.session_state.get("vp_static_tmp")
    if tmp and tmp[0] == key and not st.session_state.get("vp_force"):
        return tmp[1]
    try:
        d = _load_static_ok(tk, industry_kr, n_peers, int((st.session_state.get("vp_nonce") or {}).get(tk, 0)))
        st.session_state.pop("vp_static_tmp", None)
        return d
    except _Incomplete as e:
        st.session_state["vp_static_tmp"] = (key, e.args[0])
        return e.args[0]


def _load_market(tk: str, ptk: tuple, fcodes: tuple) -> dict:
    """Ảnh chụp thị trường MỚI (không cache): giá/vốn hóa/P/E–P/B của mã và đối thủ, beta 52 tuần, Rf, đối thủ
    nước ngoài. Ghi thời điểm lấy."""
    import concurrent.futures as _cf
    import dart_api as _Dp
    from screener import beta_vs_market, fetch_many, fetch_one, fetch_weekly_closes
    reg = _reg()
    with _cf.ThreadPoolExecutor(max_workers=5, **_Dp.pool_kwargs()) as ex:
        f_row = ex.submit(lambda: fetch_one(tk, registry=reg, prefer="naver").to_dict())
        f_st = ex.submit(fetch_weekly_closes, tk)
        f_kospi = ex.submit(fetch_weekly_closes, "KOSPI")
        f_peers = ex.submit(lambda: fetch_many(list(ptk), registry=reg, prefer="naver")[0] if ptk else [])
        f_for = ex.submit(lambda: PR.fetch_foreign(list(fcodes)) if fcodes else [])
        row = f_row.result()
        try:
            beta = beta_vs_market(f_st.result(), f_kospi.result())
            beta_w = (min(len(f_st.result()), len(f_kospi.result())) - 1) if beta else None   # số tuần (C8)
        except Exception:
            beta, beta_w = None, None
        # Rf của lần phân tích này đã lấy ở _sync_rf (đầu trang) — ảnh chụp chỉ ghi lại để hiển thị
        return {"row": row, "beta": beta, "beta_weeks": beta_w, "peers": f_peers.result(), "foreign": f_for.result(),
                "rf": dict(st.session_state.get("_rf_stat") or {}), "at": GD.now_kst()}



reg = _reg()

# ---------------------------------------------------------------------------- thanh bên: điều hướng + giả định
STEPS = ["① Đối thủ trong & ngoài nước", "② Phân tích & bóc tách tài chính", "③ Chất lượng tài sản",
         "④ Định giá theo ngành", "⑤ Kết luận & đánh giá tổng quan"]
SUB4 = ["🏭 Chuyên ngành", "Dự phóng", "Chi phí vốn", "Các mô hình", "Kịch bản & độ nhạy",
        "Football field & nhật ký"]
_POS = [(x, None) for x in STEPS[:3]] + [(STEPS[3], x) for x in SUB4] + [(STEPS[4], None)]
NAV = st.sidebar.container()          # điều hướng 5 bước — trên cùng thanh bên
SUMMARY = st.sidebar.container()      # giá trị hợp lý + kết luận — luôn hiện, điền ở cuối trang

# Rf: lấy khi mở trang và lấy LẠI mỗi lần bắt đầu một phân tích mới (vp_force: Bắt đầu / 🔄 / "Mở trong 🧮")
_sync_rf(force=bool(st.session_state.get("vp_force")))
_rf_stat = st.session_state.get("_rf_stat") or {}
DEF = {"as_rf": st.session_state["_rf_auto"], "as_erp": 4.87, "as_g": 2.0, "as_w": 0.9, "as_years": 5}


def _reset_assump(tk_=None):
    for k, v in DEF.items():
        st.session_state[k] = v
    if tk_:                               # cả ô đã sửa ở bảng ④ và bảng kịch bản ⑦
        for k in [k for k in st.session_state if str(k).startswith((f"drv_{tk_}_", f"sc_{tk_}"))]:
            del st.session_state[k]


for _k, _v in DEF.items():               # khởi tạo một lần → widget đọc từ session_state, không cảnh báo
    st.session_state.setdefault(_k, _v)
with st.sidebar:
    st.markdown("---")
    _changed = [k for k, v in DEF.items() if st.session_state.get(k) != v]
    ASSUMP_HDR = st.empty()
    with st.expander("⚙️ Giả định chi phí vốn & dự phóng", expanded=bool(_changed)):
        rf = st.number_input("Rf — TPCP Hàn 10 năm (%)", 0.0, 10.0, step=0.05, key="as_rf",
                             help="Mặc định = lợi suất TPCP Hàn 10 năm thời gian thực (Naver)"
                             if _rf_stat.get("live") else str(_rf_stat.get("note") or "Không lấy được Rf trực tiếp")) / 100
        if not _rf_stat.get("live"):
            st.caption(f"⚠️ {_rf_stat.get('note') or 'Không lấy được Rf trực tiếp'}. Sửa ô Rf nếu anh có số đúng; còn "
                       "dùng giá trị dự phòng thì độ tin cậy bị hạ xuống **Low**.")
        erp = st.number_input("ERP (%)", 2.0, 10.0, step=0.05, key="as_erp", help="Damodaran, Hàn Quốc 01/2026") / 100
        g_term = st.number_input("g dài hạn (%)", 0.0, 2.5, step=0.1, key="as_g", help="Trần 2,5% và ≤ Rf") / 100
        w = st.select_slider("w — độ bền siêu lợi nhuận (RIM)", [0.8, 0.85, 0.9, 0.95, 1.0], key="as_w")
        years = st.slider("Số năm dự phóng", 3, 5, key="as_years")
        RESET_BTN = st.empty()            # dựng ở cuối trang: cần biết cả ô sửa ở bảng ④ / ⑦

A = V.Assumptions(rf=rf, erp=erp, g_terminal=g_term, persistence=w, years_high=years)

# ---------------------------------------------------------------------------- chọn mã
def _start():
    q_ = (st.session_state.get("vp_query_box") or "").strip()
    if not q_:
        return
    tk_ = reg.resolve(q_)
    st.session_state["vp_query"], st.session_state["vp_ticker"] = q_, tk_
    st.session_state["vp_err"] = None if tk_ else q_
    st.session_state["vp_force"] = True          # phân tích mới → lấy số liệu thị trường + Rf mới (_sync_rf đầu trang)


def _refresh_market():
    st.session_state["vp_force"] = True
    _tk, _nm = st.session_state.get("vp_ticker"), dict(st.session_state.get("vp_nonce") or {})
    if _tk:                                       # 🔄 lấy lại cả dữ liệu tĩnh — chỉ của mã đang xem
        _nm[_tk] = int(_nm.get(_tk, 0)) + 1
        st.session_state["vp_nonce"] = _nm


st.session_state.setdefault("vp_query_box", st.session_state.get("vp_query", ""))
c_in, c_btn = st.columns([4, 1])
c_in.text_input("Mã hoặc tên cổ phiếu", key="vp_query_box", placeholder="vd 005930, Samsung, 삼성전자, KB금융",
                max_chars=GD.MAX_QUERY_CHARS)
c_btn.button("▶️ Bắt đầu", type="primary", width="stretch", on_click=_start)
if st.session_state.get("vp_err"):
    st.error(f"Không nhận diện được “{st.session_state['vp_err']}”.")

tk = st.session_state.get("vp_ticker")
if not tk:
    RESET_BTN.button("↺ Về mặc định KCI", on_click=_reset_assump, disabled=not _changed, width="stretch")
    st.info("Nhập một mã rồi bấm **Bắt đầu**. Trang sẽ đi lần lượt 5 bước (đối thủ → bóc tách → chất lượng tài sản → định giá → kết luận) và ra một báo cáo tóm tắt.")
    st.stop()

# ---------------------------------------------------------------------------- điều hướng (thanh bên)
st.session_state.setdefault("vp_step", STEPS[0])
st.session_state.setdefault("vp_sub", SUB4[0])


def _go(delta: int):
    cur = (st.session_state["vp_step"], st.session_state["vp_sub"] if st.session_state["vp_step"] == STEPS[3] else None)
    i = max(0, min(len(_POS) - 1, _POS.index(cur) + delta))
    st.session_state["vp_step"], sub_ = _POS[i]
    if sub_:
        st.session_state["vp_sub"] = sub_


with NAV:
    st.markdown("### 🧭 Quy trình")
    step = st.radio("Bước", STEPS, key="vp_step", label_visibility="collapsed")
    with st.container(key="vpnavsub"):
        sub = st.radio("Phần định giá", SUB4, key="vp_sub")
_si = STEPS.index(step)
_ji = SUB4.index(sub)
# Mọi bước vẫn được dựng (giữ nguyên ô anh đã sửa khi đổi bước); chỉ bước đang chọn hiện ra
_css = "".join(f".st-key-vpstep{i}{{display:none}}" for i in range(len(STEPS)) if i != _si)
_css += "".join(f".st-key-vpsub{j}{{display:none}}" for j in range(len(SUB4)) if j != _ji)
if _si != 3:
    _css += ".st-key-vpnavsub{display:none}"
st.markdown(f"<style>{_css}</style>", unsafe_allow_html=True)

HDR = st.container()
_C = [st.container(key=f"vpstep{i}") for i in range(len(STEPS))]
for _i, _c in enumerate(_C):
    if _i != 3:
        _c.markdown(f"### {STEPS[_i]}")
with _C[3]:
    _S = [st.container(key=f"vpsub{j}") for j in range(len(SUB4))]
    for _j, _c in enumerate(_S):
        _c.markdown(f"### ④ Định giá theo ngành — {SUB4[_j]}")
T = {"1": _C[0], "2": _C[1], "3": _C[1], "q": _C[2], "sec": _S[0], "4": _S[1], "5": _S[2], "6": _S[3],
     "7": _S[4], "8": _S[5], "end": _C[4]}
PEER_CFG = _C[0].expander("⚙️ Danh sách đối thủ (không bắt buộc)")
with PEER_CFG:
    n_peers = st.slider("Số đối thủ trong nước", 5, 20, 12, key="vp_npeers")

_ik0 = reg.industry_of(tk)
_nm0 = reg.name_of(tk) if hasattr(reg, "name_of") else None        # holding theo tên → Holdco (đối thủ nước ngoài)
_bucket0 = P.identify({"sector": reg.sector_of(tk), "industry_kr": _ik0, "name": _nm0})["bucket"]
with PEER_CFG:
    _fdef = ", ".join(PR.FOREIGN_PEERS.get(_bucket0, []))
    _fcodes = st.text_input("Đối thủ nước ngoài (mã Reuters của Naver)", _fdef, key=f"fx_{tk}",
                            help="vd TSM, MU.O, 7203.T, 0700.HK — để trống = không so nước ngoài")
# chỉ chữ, số, '.', '-' (mã đi thẳng vào đường dẫn API của Naver), tối đa 10 mã
foreign_codes = tuple(GD.clean_codes(c for c in _fcodes.split(",") if c.strip()))
with st.spinner(f"Đang lấy BCTC {tk} và đối thủ cùng ngành…"):
    S0 = _load_static(tk, _ik0 or "", n_peers)
_snap_key = (tk, tuple(S0["ptk"]), foreign_codes)
_snap = st.session_state.get("vp_snap")
if st.session_state.pop("vp_force", False) or not _snap or _snap.get("key") != _snap_key:
    with st.spinner("Đang lấy số liệu thị trường mới (giá, vốn hóa, đối thủ, beta, Rf)…"):
        _snap = {"key": _snap_key, **_load_market(tk, tuple(S0["ptk"]), foreign_codes)}
    st.session_state["vp_snap"] = _snap

beta, peer_rows, foreign = _snap["beta"], _snap["peers"], _snap["foreign"]
quarters, extras, fs_full = S0["quarters"], S0["extras"], S0["fs_full"]
_peer_ev = []
for _r in peer_rows:                                  # vốn hóa MỚI của đối thủ + BCTC (tĩnh) → EV/EBIT
    _pf = S0["peer_fins"].get(_r["ticker"]) or {}
    _eb = DCF.ttm_ebit(_pf.get("quarter", []))
    if _eb is None:
        _ann = [c for c in _pf.get("annual", []) if not c.get("is_consensus")]
        _eb = _ann[-1].get("op_profit") if _ann else None
    _peer_ev.append({"Mã": _r["ticker"], "Tên": _r.get("name"), "EBIT 4 quý (억)": _eb,
                     "EV/EBIT": DCF.ev_ebit_of(_r.get("market_cap"), _eb, S0["peer_fs"].get(_r["ticker"]))})
D = {"annual": S0["annual"], "peer_fins": S0["peer_fins"], "peer_ev": _peer_ev}
D_extra: list = []       # mô hình chuyên ngành thêm vào ⑥ (tab 🏭 điền)
# Rf dự phòng mà người dùng không tự sửa → ❌ ở bảng kiểm tra số liệu (trần Low)
_rf_feeds = ({} if (_rf_stat.get("live") or st.session_state.get("as_rf") != st.session_state.get("_rf_auto"))
             else {"rf": {"ok": False, "note": _rf_stat.get("note")}})

# ---------------------------------------------------------------------------- tính toàn bộ pipeline
# pipeline.prepare: MỘT cách dựng đầu vào cho mọi trang (chuỗi năm, kiểm tra số liệu, giả định mặc định, bộ đối thủ
# chuẩn) → với giả định mặc định, trang này ra đúng con số của bảng Định giá tổng hợp, Sàng lọc và bot.
# chuỗi năm (Naver + DART) nhớ theo (mã, ngày Hàn Quốc, vốn hóa, giá) trong phiên — chạy lại trang (đổi ô, đổi bước) không
# đi lại annual_financials; DART lỗi thì không nhớ (I32 bước 5)
import copy as _copy                                   # noqa: E402
_ser_key = (tk, GD.today_kst().isoformat(), _snap["row"].get("market_cap"), _snap["row"].get("price"),
            tuple((c.get("period"), c.get("revenue"), c.get("net_profit")) for c in S0["annual"] or []),
            tuple((c.get("period"), c.get("revenue")) for c in quarters or []))
_ser_memo = st.session_state.setdefault("_vp_series", {})
if _ser_key not in _ser_memo:
    from financials import build_annual_series as _bas
    _ser_new = _bas(tk, S0["annual"] or [], _snap["row"].get("market_cap"), _snap["row"].get("price"), years=6,
                    quarters=quarters or [])
    if any((c.get("_src") or {}).get("dart") == "error" for c in _ser_new):
        _ser_memo.pop(_ser_key, None)
    else:
        _ser_memo.clear()
        _ser_memo[_ser_key] = _ser_new
else:
    _ser_new = _ser_memo[_ser_key]
try:
    CTX = P.prepare(tk, dict(_snap["row"]),
                    {"annual": S0["annual"], "quarter": quarters, **({"_error": S0["naver_error"]}
                                                                     if S0.get("naver_error") else {})},
                    A, peer_rows, beta, series=_copy.deepcopy(_ser_new), extras=extras, fs_full=fs_full,
                    peer_ev=_peer_ev, extra=D_extra, years=years, feeds=_rf_feeds,
                    peer_errors=S0.get("peer_list_errors"), today=GD.today_kst(), dart_quarters=S0.get("fs_q"),
                    src_info={"rf_asof": _rf_stat.get("asof") or None, "beta_weeks": _snap.get("beta_weeks")})
except Exception as _e:            # số liệu phi lý ngoài dự kiến → báo lỗi có mã, không hiện traceback
    st.error(f"⚠️ Không dựng được dữ liệu định giá cho **{tk}** ({GD.err(_e, 160)}). Bấm **🔄 Cập nhật** để "
             "lấy lại số liệu; nếu vẫn lỗi, mã này chưa định giá được.")
    st.stop()
extras = CTX["D"]["extras"]        # đã bỏ số DART không phải KRW / khác năm gốc dự phóng (WACC, tiền ròng)
quarters = CTX["quarters"]         # đã ghép quý DART đã nộp mà Naver còn để đồng thuận (I05) — ②, ④ cùng một số
row, series, idn, dq = CTX["row"], CTX["series"], CTX["idn"], CTX["dq"]
name = row.get("name") or tk
price, mc = row.get("price"), row.get("market_cap")
reals = [c for c in series if not c.get("is_consensus")]
ratios = P.ratio_table(series)
# ① đối thủ nước ngoài: mặc định theo nhóm ngành, người dùng sửa được (mã Reuters của Naver)
peer_set = PR.build_peer_set(row, D.get("annual", []), idn["bucket"], peer_rows, D.get("peer_fins", {}),
                             foreign_profiles=foreign, self_quarters=quarters)
peer_set["domestic_excluded"] = list(S0.get("peer_dropped") or [])     # lưu cả vào hồ sơ (dossier)
decomp = AN.decompose(fs_full) if fs_full else None
decomp_q = AN.decompose_quarters(S0.get("fs_q") or [], n=6)
qflags = AN.quarter_flags(decomp_q)
_fs_krw = str((fs_full or {}).get("currency") or "KRW") == "KRW"      # Altman Z trộn vốn hóa (KRW) với nợ trên BCTC
quality = AN.quality(fs_full, (mc / 1e8) if (mc and _fs_krw) else None, idn["bucket"]) if fs_full else None
from financials import assess_financials  # noqa: E402
fin_health = assess_financials(D.get("annual", []), row.get("sector"), row.get("industry_kr"))


def _save_section(tk_: str, section: str, data, meta=None) -> None:
    """Ghi hồ sơ CHỈ khi nội dung đổi — mỗi lần chạy lại trang (kéo slider, đổi bước) từng ghi đĩa 5 lần."""
    import hashlib
    import json
    body = {k: v for k, v in data.items() if k != "asof"} if isinstance(data, dict) else data   # giờ dựng ≠ nội dung
    try:
        h = hashlib.md5(json.dumps([body, meta], default=str, sort_keys=True).encode()).hexdigest()
    except Exception:
        h = None
    seen = st.session_state.setdefault("_ds_hash", {})
    k = f"{DS.path_for(tk_)}|{section}"                   # đường dẫn đã gồm ngày → sang ngày mới ghi lại
    if h is not None and seen.get(k) == h:
        return
    DS.save_section(tk_, section, data, meta=meta)
    if h is not None:
        seen[k] = h


# hồ sơ: lưu ngay phần dữ liệu (①②③) để bước sau / trang sàng lọc đọc lại
_meta = {"name": name, "industry_kr": row.get("industry_kr"),
         "bucket": idn["bucket"], "price": row.get("price")}
try:
    _save_section(tk, "peers", peer_set, meta=_meta)
    if decomp:
        _save_section(tk, "financials", {"decomp": decomp, "decomp_q": decomp_q, "ratios": ratios,
                                         "data_quality": dq["checks"]})
    if quality:
        _save_section(tk, "quality", quality)
except Exception:
    pass

drv_key = f"drv_{tk}_{years}_{g_term}"
drv_default, basis = CTX["drivers"], CTX["basis"]
coc = P.cost_of_capital(A, beta, mc, extras, idn)
ke = coc["ke"]

pm = P.peer_medians(peer_rows, exclude=tk)
evidence = CTX["evidence"]
D_eval = CTX["D"]         # cùng D mà bảng tổng hợp / Sàng lọc / bot đưa vào pipeline.evaluate
LOG_PATH = os.path.join(_ROOT, "valuation_log.csv")


def _no_fs_msg(what: str) -> str:
    """Vì sao không có BCTC đầy đủ DART — không đổ cho 'thiếu khóa' khi khóa đã có mà DART đang lỗi."""
    import dart_api as _D
    if not _D.available():
        return f"Cần DART_API_KEY để {what}."
    if S0.get("dart_errors"):
        return (f"DART chưa trả lời ({S0['dart_errors'][0]}) nên chưa {what} được — bấm **🔄 Cập nhật** sau ít phút. "
                "(Khóa DART đã có.)")
    return f"DART không có BCTC năm đầy đủ cho mã này (mới niêm yết hoặc chưa nộp) nên không {what} được."


# ---------------------------------------------------------------------------- tiêu đề + bảng giả định
with HDR:
    st.subheader(f"{name} · {tk}")
    st.caption(f"{row.get('industry_kr') or '—'} · nguồn giá {row.get('source') or '—'} · "
               f"vốn hóa {mc / 1e12:,.1f} nghìn tỷ KRW" if mc else "")
    _h1, _h2 = st.columns([4, 1])
    _bt = f"{beta:.2f}" if beta is not None else "—"
    _rfs = _snap.get("rf") or {}
    if not isinstance(_rfs, dict):        # ảnh chụp của phiên mở trước bản 15/11 lưu Rf dạng số
        _rfs = {"value": _rfs, "live": True}
    _rfv = (f"{_rfs['value'] * 100:.2f}%" + ("" if _rfs.get("live") else " ⚠️ dự phòng")) if _rfs.get("value") else "—"
    _h1.caption(f"🕒 Số liệu thị trường (giá, vốn hóa, P/E–P/B đối thủ, beta {_bt}, Rf 국고채 10년 {_rfv}) lấy lúc "
                f"**{_snap['at']:%H:%M:%S %d/%m}** (giờ Hàn Quốc) — mỗi lần bấm Bắt đầu đều lấy mới; kết quả định giá "
                "không dùng lại từ lần trước.")
    _h2.button("🔄 Cập nhật", on_click=_refresh_market, width="stretch",
               help="Lấy lại giá, vốn hóa, đối thủ, beta, Rf ngay bây giờ (và BCTC nếu lượt trước lấy thiếu)")
    # Nguồn dữ liệu lỗi phải HIỆN RA — không lặng lẽ định giá trên số thiếu (rà soát 15/11/2026)
    _src_now = (reals[-1].get("_src") if reals else None) or {}
    if _src_now.get("dart") == "error":          # chuỗi BCTC năm thiếu → ảnh hưởng thẳng tới giá trị hợp lý
        st.error(f"⚠️ **DART chưa trả đủ BCTC năm** ({_src_now.get('note')}). Giá trị hợp lý đang tính trên chuỗi năm "
                 "**không đầy đủ** nên độ tin cậy bị hạ xuống **Low** và con số có thể đổi khi DART trả lời lại. Bấm "
                 "**🔄 Cập nhật** sau ít phút.")
    elif S0.get("dart_errors"):                  # chỉ thiếu BCTC đầy đủ / quý → bóc tách, chất lượng TS, FCFF đối chiếu
        st.warning("⚠️ **DART chưa trả đủ dữ liệu** (" + "; ".join(str(x) for x in S0["dart_errors"][:2])
                   + "). Phần bóc tách, chất lượng tài sản, bóc tách quý và FCFF/EV-EBIT (đối chiếu) có thể trống hoặc "
                     "đang dùng bản đã lưu trước đó; giá trị hợp lý không dùng các phần này. Lượt lấy này **không được "
                     "lưu lại**: bấm **🔄 Cập nhật** sau ít phút để lấy lại.")
    elif S0.get("peer_errors"):
        st.warning(f"⚠️ DART không trả BCTC của {S0['peer_errors']} đối thủ — bội số EV/EBIT của đối thủ có thể thiếu. "
                   "Bấm **🔄 Cập nhật** để lấy lại.")
    if S0.get("peer_naver_errors"):
        st.warning(f"⚠️ Naver không trả BCTC của {len(S0['peer_naver_errors'])} đối thủ "
                   f"({', '.join(S0['peer_naver_errors'][:5])}) — EBIT 4 quý / EV-EBIT và hồ sơ của các đối thủ này "
                   "đang trống. Lượt lấy này **không được lưu lại**: bấm **🔄 Cập nhật** để lấy lại.")
    if S0.get("naver_empty") or S0.get("naver_error"):
        st.error("⚠️ Không lấy được BCTC từ Naver cho mã này lúc này — bấm **🔄 Cập nhật** để thử lại.")
    _pfail = P.peer_failures(peer_rows, S0.get("peer_list_errors"))
    if _pfail:                                   # bộ đối thủ co lại vì lỗi Naver → phép neo không đầy đủ
        st.warning(f"⚠️ **Bộ đối thủ chưa đầy đủ (lỗi Naver)**: {_pfail}. Độ tin cậy bị hạ xuống **Low**; thiếu phép "
                   "neo thì không công bố giá trị hợp lý. Bấm **🔄 Cập nhật** để lấy lại.")
    if _src_now.get("dart") in ("mismatch", "currency"):
        st.warning(f"⚠️ Số DART không dùng chung được với số Naver: {_src_now.get('note')}. Chuỗi năm chỉ gồm số Naver"
                   + ("; các mô hình dựa trên dự phóng bị chặn." if _src_now.get("dart") == "mismatch" else "."))

# 🏭 chuyên ngành trước ④: backlog / công suất sinh giả định cho ④; rNPV / EV-GWh thành mô hình ở ⑥
SPEC_MODES = {"none": "Không dùng", "backlog": "Backlog — đóng tàu, quốc phòng",
              "capacity": "Công suất GWh — pin", "rnpv": "rNPV danh mục thuốc — dược, biotech"}
special = None            # {"name", "checks", "summary"} cho báo cáo
spec_drivers, spec_basis = None, ""
# số cp CÙNG cơ sở với FCFF/EV-EBIT trong pipeline.evaluate (cơ sở EPS — gồm cổ phiếu ưu đãi); vốn hóa ÷ giá chỉ là cp
# thường → giá trị/cp của rNPV, EV/GWh bị phóng đại ở mã có ưu đãi (rà soát 18/11/2026)
from financials import share_basis as _share_basis  # noqa: E402
_sb = _share_basis(reals, quarters, mc, price) if reals else {}
shares = _sb.get("shares") or ((mc / price) if (mc and price) else None)
_shares_note = (f"Số cp dùng để chia: **{shares:,.0f}** (nguồn: {_sb.get('source') or 'vốn hóa ÷ giá'}; "
                "cùng cơ sở FCFF/EV-EBIT)." if shares else "")
net_debt = extras.get("net_debt")
_hm = [c["net_profit"] / c["revenue"] * 100 for c in reals if c.get("net_profit") is not None and c.get("revenue")]
_m_med = max(V._median(_hm) or 0.0, 0.0)
# biên mặc định cho backlog / công suất: năm gần nhất (đơn hàng mới ký theo giá hiện tại — trung vị nhiều năm
# kéo cả các năm lỗ 2021–23 của đóng tàu về ~0%); năm gần nhất âm thì dùng trung vị
_m_last = _hm[-1] if _hm else 0.0
_m_def = round(_m_last if _m_last > 0 else _m_med, 1)
with T["sec"]:
    st.markdown("#### 🏭 Mô hình chuyên ngành")
    st.caption("Ba nhóm ngành không định giá đúng được bằng ROE/EPS quá khứ. App **không tự lấy** được đầu vào chính "
               "(수주잔고, công suất GWh, danh mục thuốc) — anh nhập từ **사업보고서 DART / tài liệu IR**. Mọi đầu "
               "vào phải qua **cổng số**; ❌ là mô hình bị loại, không có ô giải trình nào mở được cổng.")
    _def = P_S.SPECIAL_BUCKETS.get(idn["bucket"], "none")
    mode = st.selectbox("Mô hình", list(SPEC_MODES), index=list(SPEC_MODES).index(_def),
                        format_func=SPEC_MODES.get, key=f"spec_mode_{tk}")
    rev0 = reals[-1].get("revenue") if reals else None

    if mode == "backlog":
        c1, c2, c3, c4 = st.columns(4)
        bl = c1.number_input("수주잔고 (억원)", 0.0, value=0.0, step=1000.0, key=f"bl_{tk}",
                             help="사업보고서 → II. 사업의 내용 → 수주상황 (đơn vị 억원)")
        by = c2.number_input("Số năm đốt backlog", 1.0, 6.0, 3.0, 0.5, key=f"by_{tk}")
        bm = c3.number_input("Biên LN ròng trên backlog (%)", -20.0, 60.0, _m_def, 0.5, key=f"bm_{tk}",
                             help="Mặc định = biên LN ròng năm gần nhất")
        bb = c4.number_input("Book-to-bill đơn mới", 0.0, 3.0, 1.0, 0.1, key=f"bb_{tk}",
                             help="Đơn mới mỗi năm ÷ doanh thu năm đó. 1,0 = giữ quy mô")
        if rev0:
            st.caption(f"Doanh thu năm gần nhất {rev0:,.0f}억 · biên LN ròng năm gần nhất {_m_last:.1f}%, "
                       f"trung vị lịch sử {_m_med:.1f}%.")
        if bl > 0:
            res = P_S.backlog_drivers(series, bl, by, bm / 100, bb, years=years,
                                      payout=(P._payout_hist(reals) or 0.0))
            st.dataframe(pd.DataFrame(res["checks"]).astype({"Giá trị": str}), hide_index=True, width="stretch")
            if res["ok"]:
                st.dataframe(pd.DataFrame({"Năm": [d["Năm"] for d in res["drivers"]],
                                           "Doanh thu (억)": res["revenue"]}).style.format({"Doanh thu (억)": "{:,.0f}"}),
                             hide_index=True)
                if st.checkbox("Dùng làm giả định bước ④", True, key=f"bl_use_{tk}"):
                    spec_drivers = res["drivers"]
                    spec_basis = f"backlog {bl:,.0f}억 đốt trong {by:g} năm, biên {bm:.1f}%, book-to-bill {bb:.2f}"
            special = {"name": "Backlog", "checks": res["checks"],
                       "summary": f"수주잔고 {bl:,.0f}억 ({bl / rev0:.1f} năm doanh thu) · đốt {by:g} năm · biên "
                                  f"{bm:.1f}% · book-to-bill {bb:.2f}" if rev0 else ""}
        else:
            st.info("Nhập 수주잔고 để dựng dự phóng từ backlog.")

    elif mode == "capacity":
        c1, c2, c3 = st.columns(3)
        g0 = c1.number_input("Công suất hiện tại (GWh)", 0.0, value=0.0, step=10.0, key=f"g0_{tk}")
        gN = c2.number_input(f"Công suất năm thứ {years} (GWh)", 0.0, value=0.0, step=10.0, key=f"gN_{tk}")
        ut = c3.number_input("Hiệu suất sử dụng (%)", 1.0, 100.0, 70.0, 5.0, key=f"ut_{tk}") / 100
        imp = (rev0 / (g0 * ut)) if (rev0 and g0 > 0) else None
        c4, c5, c6 = st.columns(3)
        asp = c4.number_input("Giá bán (억원/GWh)", 0.0, value=float(round(imp or 0.0)), step=10.0, key=f"asp_{tk}_{g0}_{ut}",
                              help="Mặc định = doanh thu năm gần nhất ÷ (GWh hiện tại × hiệu suất)")
        cm = c5.number_input("Biên LN ròng (%)", -30.0, 60.0, _m_def, 0.5, key=f"cm_{tk}",
                             help="Mặc định = biên LN ròng năm gần nhất")
        evg = c6.number_input("EV/GWh đối chiếu (억원/GWh, 0 = bỏ)", 0.0, value=0.0, step=10.0, key=f"evg_{tk}")
        if g0 > 0 and gN > 0:
            path = [g0 + (gN - g0) * t / years for t in range(1, years + 1)]
            res = P_S.capacity_drivers(series, g0, path, ut, asp, cm / 100, payout=(P._payout_hist(reals) or 0.0))
            st.dataframe(pd.DataFrame(res["checks"]).astype({"Giá trị": str}), hide_index=True, width="stretch")
            ie = P_S.implied_ev_per_gwh(mc, net_debt, g0, shares=shares, price=price)
            if ie:
                st.caption(f"Thị trường đang trả **EV/GWh ≈ {ie:,.0f}억** cho công suất hiện tại"
                           + ("" if net_debt is not None else " (chưa trừ nợ ròng — thiếu DART)") + ". "
                           + _shares_note)
            if res["ok"] and st.checkbox("Dùng làm giả định bước ④", True, key=f"cap_use_{tk}"):
                spec_drivers = res["drivers"]
                spec_basis = f"công suất {g0:g}→{gN:g} GWh × hiệu suất {ut:.0%} × {asp:,.0f}억/GWh, biên {cm:.1f}%"
            if evg > 0 and res["ok"]:
                v = P_S.ev_per_gwh_value(gN, evg, net_debt or 0.0, shares)
                D_extra.append(lambda coc, v=v: {"name": f"EV/GWh × {gN:g} GWh (nhập tay)", "value": v,
                                                 "role": "cross"})
            special = {"name": "Công suất GWh", "checks": res["checks"],
                       "summary": f"{g0:g} → {gN:g} GWh · hiệu suất {ut:.0%} · {asp:,.0f}억/GWh · biên {cm:.1f}%"
                                  + (f" · EV/GWh {evg:,.0f}억" if evg else "")}
        else:
            st.info("Nhập công suất hiện tại và năm cuối để dựng dự phóng từ công suất.")

    elif mode == "rnpv":
        st.caption("Mỗi dòng một thuốc/ứng viên. **PoS** để trống = chuẩn theo pha (BIO/Informa 2011–2020: pha 1 "
                   "7,9% · pha 2 15,3% · pha 3 57,8% · nộp hồ sơ 90,6%); nhập tay không được vượt 1,5× chuẩn. "
                   "**Biên LN %** = biên sau thuế nếu tự bán, hoặc tỷ lệ royalty nếu chỉ thu phí bản quyền.")
        this_year = GD.today_kst().year
        # cột SỐ (không phải chữ): bảng rỗng kiểu object từng trả nguyên chuỗi '2.000', '35,5' → rnpv đọc sai
        _NC = st.column_config.NumberColumn
        ed_a = st.data_editor(
            pd.DataFrame({"Tên": pd.Series(dtype=str), "Pha": pd.Series(dtype=str),
                          "Doanh số đỉnh (억)": pd.Series(dtype=float), "Năm ra mắt": pd.Series(dtype="Int64"),
                          "PoS %": pd.Series(dtype=float), "Biên LN %": pd.Series(dtype=float),
                          "Chi phí PT còn lại (억)": pd.Series(dtype=float)}),
            num_rows="dynamic", key=f"rn_{tk}", hide_index=True, width="stretch",
            column_config={"Pha": st.column_config.SelectboxColumn("Pha", options=list(P_S.POS_BY_PHASE),
                                                                   required=True),
                           "Doanh số đỉnh (억)": _NC(min_value=0.0, required=True),
                           "Năm ra mắt": _NC(min_value=this_year, max_value=this_year + 25, step=1, format="%d",
                                             required=True),
                           "PoS %": _NC(min_value=0.0, max_value=100.0, help="Để trống = chuẩn theo pha"),
                           "Biên LN %": _NC(min_value=0.0, max_value=P_S.RNPV_MARGIN_MAX * 100, required=True),
                           "Chi phí PT còn lại (억)": _NC(min_value=0.0, default=0.0, required=True,
                                                                     help="Bắt buộc — nhập 0 nếu không còn chi phí")})
        c1, c2 = st.columns(2)
        _nc_def = float(-net_debt) if net_debt is not None else 0.0
        nc = c1.number_input("Tiền ròng (억, + = tiền > nợ vay)", value=_nc_def, step=100.0, key=f"nc_{tk}",
                             help="Mặc định từ DART (tiền − nợ vay)" if net_debt is not None
                             else "Thiếu DART KRW — nhập tay")
        oh = c2.number_input("Chi phí chung hằng năm (억)", 0.0, value=0.0, step=10.0, key=f"oh_{tk}",
                             help="Trừ như niên kim vĩnh viễn ÷ Ke")
        _recs = ed_a.to_dict("records")
        assets = [r for r in _recs if str(r.get("Tên") or "").strip() not in ("", "nan", "None", "<NA>")]
        _noname = sum(1 for r in _recs if r not in assets
                      and any(V._num(v) is not None for k, v in r.items() if k not in ("Tên", "Pha")))
        if _noname:
            st.warning(f"⚠️ {_noname} dòng chưa có **Tên** nên chưa được tính — điền tên thuốc để đưa vào danh mục.")
        if assets:
            _role = "primary" if idn["bucket"] == "Pharma/Biotech" else "cross"

            def _rn(coc, assets=assets, nc=nc, oh=oh):
                out = P_S.rnpv(assets, coc["ke"], shares, nc, this_year, overhead_eok=oh)
                return {"name": f"rNPV danh mục ({len(out['rows'])} tài sản)", "value": out["value"], "role": _role,
                        "blocked": None if out["ok"] else f"cổng rNPV: {out['n_fail']} vi phạm"}
            D_extra.append(_rn)
            out = P_S.rnpv(assets, ke, shares, nc, this_year, overhead_eok=oh)
            st.dataframe(pd.DataFrame(out["checks"]).astype({"Giá trị": str}), hide_index=True, width="stretch")
            if out["rows"]:
                st.dataframe(pd.DataFrame(out["rows"]).style.format(
                    {c: "{:,.0f}" for c in ("PV dòng tiền (억)", "PV chi phí PT (억)", "rNPV (억)")}),
                    hide_index=True, width="stretch")
                st.caption(f"Σ rNPV {out['sum_assets']:,.0f}억 + tiền ròng {nc:,.0f}억 − chi phí chung "
                           f"{out['overhead_pv']:,.0f}억 = **{out['equity']:,.0f}억**"
                           + (f" → **{out['value']:,.0f} KRW/cp**" if out["value"] else " → không công bố")
                           + f" · chiết khấu Ke {ke * 100:.2f}%. " + _shares_note)
            special = {"name": "rNPV", "checks": out["checks"],
                       "summary": f"{len(assets)} tài sản · Σ rNPV {out['sum_assets']:,.0f}억 · tiền ròng {nc:,.0f}억"}
        else:
            st.info("Thêm dòng vào bảng để định giá danh mục thuốc.")

# ④ trước để có giả định người dùng sửa — các tab khác đọc kết quả
if spec_drivers:
    drv_default, basis = [dict(d) for d in spec_drivers], spec_basis
    import zlib
    drv_key = f"drv_{tk}_{years}_{g_term}_{zlib.crc32(spec_basis.encode())}"   # đổi đầu vào 🏭 → bảng ④ làm mới
_DRV_COLS = ("Tăng trưởng DT %", "Biên LN HĐ %", "Biên LN ròng %", "Tỷ lệ cổ tức %")
_drv_edits = _n_blank = 0
with T["4"]:
    st.markdown("#### Dự phóng nhiều năm — sửa trực tiếp các ô giả định")
    if spec_drivers:
        st.info(f"🏭 Giả định đang lấy từ **mô hình chuyên ngành**: {spec_basis}. Bỏ chọn ở tab 🏭 để quay về "
                "giả định từ lịch sử.")
    if not drv_default:
        st.warning("Không đủ dữ liệu (cần ≥ 2 năm doanh thu thực) để dự phóng.")
        drivers = []
    else:
        if not spec_drivers:
            st.caption(f"Mặc định: năm 1 theo **{basis or 'CAGR × biên xu hướng'}**; tăng trưởng giảm dần về "
                       f"g dài hạn {coc['g_term'] * 100:.1f}% ở năm cuối"
                       + ("; biên LN trượt về **trung vị lịch sử (mid-cycle)** vì là ngành chu kỳ / đang lỗ"
                          if idn["cyclical"] else "") + "; tỷ lệ cổ tức = trung vị lịch sử.")
        if st.button("↺ Khôi phục giả định mặc định"):
            st.session_state.pop(drv_key, None)
            st.rerun()
        ed = st.data_editor(pd.DataFrame(drv_default), key=drv_key, hide_index=True, width="stretch",
                            disabled=["Năm"],
                            column_config={c: st.column_config.NumberColumn(c, format="%.2f", required=True)
                                           for c in _DRV_COLS})
        drivers = ed.to_dict("records")
        _dd = {str(d.get("Năm")): d for d in drv_default}
        # xóa ô (data_editor trả NaN) → điền lại số mặc định của năm đó, không để pipeline coi là 0
        for d in drivers:
            for c in _DRV_COLS:
                if V._num(d.get(c)) is None and V._num(_dd.get(str(d.get("Năm")), {}).get(c)) is not None:
                    d[c] = _dd[str(d.get("Năm"))][c]
                    _n_blank += 1
        if _n_blank:
            st.warning(f"⚠️ Đã điền lại **{_n_blank} ô trống** bằng giả định mặc định (ô trống không được coi là 0).")
        # ô sửa so với mặc định (theo Năm), đếm SAU khi điền lại: ô trống đã về mặc định không làm số khác chuẩn
        # → nhãn '✏️' ở thanh bên, báo cáo, nhật ký chỉ khi giả định thật sự khác
        _drv_edits = sum(1 for d in drivers for c in _DRV_COLS
                         if V._num(d.get(c)) != V._num(_dd.get(str(d.get("Năm")), {}).get(c)))

EV = P.evaluate(D_eval, A, drivers, idn, dq, evidence)
fc, fg, base, anchor, rim, ddm, rec = (EV[k] for k in ("fc", "fg", "base", "anchor", "rim", "ddm", "rec"))

with T["4"]:
    if fc:
        st.markdown("**Dự phóng năm**")
        fdf = pd.DataFrame(fc)
        st.dataframe(fdf.style.format({c: "{:,.0f}" for c in ("Doanh thu (억)", "LN HĐ (억)", "LN ròng (억)",
                                                              "LN cổ đông mẹ (억)", "EPS",
                                                              "DPS", "BPS đầu kỳ", "BPS cuối kỳ")}
                                      | {c: "{:+.1f}" for c in ("Tăng trưởng DT %",)}
                                      | {c: "{:.1f}" for c in ("Biên LN HĐ %", "Biên LN ròng %", "ROE %")}, na_rep="—"),
                     hide_index=True, width="stretch")
        st.markdown("**Dự phóng quý** (2 năm đầu)")
        qfc = DCF.quarter_forecast(quarters, fc, EV.get("shares"))
        if qfc:
            # đồng thuận Naver (cột isConsensus) chỉ để đối chiếu, KHÔNG dùng trong mô hình
            _cns = {f"{str(c['period'])[:4]}.{str(c['period'])[4:6]}": c.get("eps") for c in quarters
                    if c.get("is_consensus") and str(c.get("period", ""))[:6].isdigit()}
            for r_ in qfc:
                r_["EPS đồng thuận (Naver)"] = _cns.get(r_["Quý"])
            _qdf = pd.DataFrame(qfc)

            def _qs(r_):
                return ["background-color:#eef6ff" if r_["Loại"] == "Dự phóng" else ""] * len(r_)
            st.dataframe(_qdf.style.apply(_qs, axis=1).format(
                {"DT (억)": "{:,.0f}", "LN HĐ (억)": "{:,.0f}", "LN ròng (억)": "{:,.0f}", "EPS": "{:,.0f}",
                 "EPS đồng thuận (Naver)": "{:,.0f}"}, na_rep="—"), hide_index=True, width="stretch")
            _w = DCF.seasonal_weights(quarters)
            st.caption("Quý dự phóng = (dự phóng năm − lũy kế quý thực) chia cho các quý còn lại → tổng các quý khớp "
                       "đúng dự phóng năm. "
                       + ("**Chia đều**: doanh thu 4 quý gần nhất lệch nhau > 1,3× — đó là xu hướng tăng/giảm, không "
                          "phải mùa vụ." if _w["_even"] else
                          f"Theo **mùa vụ** 4 quý thực gần nhất (Q1 {_w['03']:.0%} · Q2 {_w['06']:.0%} · Q3 "
                          f"{_w['09']:.0%} · Q4 {_w['12']:.0%} doanh thu).")
                       + " Cột đồng thuận Naver chỉ để đối chiếu.")
        else:
            st.caption("Chưa đủ dữ liệu quý để chia dự phóng.")
        st.markdown("**Cổng dự phóng (bằng số):** " + ("✅ mọi giả định trong dải" if fg["ok"] else
                    f"❌ {fg['n_fail']} vi phạm → RIM/DDM tường minh **bị loại** khỏi kết luận cho tới khi sửa"))
        if not fg["ok"]:
            st.caption("Sửa các ô giả định ở bảng trên cho tới khi hết ❌. Nếu năm 1 lấy từ quý thực mà vẫn ❌ "
                       "(vd LN > doanh thu do lãi bất thường một lần), đó là số không lặp lại — hãy hạ biên LN.")
            st.dataframe(pd.DataFrame(fg["checks"]).astype({"Giá trị": str}), hide_index=True, width="stretch")
        st.caption(f"Dải cho phép: tăng trưởng DT {P.FC_GROWTH_BAND[0] * 100:.0f}% … +{P.FC_GROWTH_BAND[1] * 100:.0f}%"
                   f"/năm · biên LN ròng ≤ max lịch sử + {P.FC_MARGIN_HEADROOM * 100:.0f} điểm và ≤ "
                   f"{P.FC_MARGIN_MAX * 100:.0f}% · ROE ≤ {P.FC_ROE_MAX * 100:.0f}% · BPS > 0."
                   + (f" Năm 1 đã có **{evidence['k']} quý thực** (DT {evidence['growth'] * 100:+.0f}%, biên "
                      f"{evidence['margin'] * 100:.1f}%) → dải năm 1 nới theo số đã công bố." if evidence else ""))

with T["1"]:
    st.markdown("#### Nhận diện doanh nghiệp")
    c1, c2, c3 = st.columns(3)
    c1.metric("Nhóm định giá", idn["bucket"])
    c2.metric("Ngành chu kỳ?", "Có" if idn["cyclical"] else "Không")
    c3.metric("Dữ liệu đủ cho mô hình chuẩn?", "Đủ" if idn["data_ok"] else "Chỉ proxy")
    st.markdown(f"**Mô hình chính theo ngành:** {idn['primary']}  \n**Đối chiếu:** {', '.join(idn['cross'])}")
    st.info(idn["note"])
    if not idn["data_ok"]:
        st.caption("Ngành cần dữ liệu sâu hơn (backlog/capex/SOTP/pipeline) mà App chưa có → độ tin cậy kết luận "
                   "bị chặn trần **Medium**.")

    st.markdown("#### So sánh với đối thủ trong & ngoài nước")
    _cols = ["Mã", "Tên", "Thị trường", "Vốn hóa (tỷ KRW)"] + PR.METRICS + ["Năm BCTC", "Ghi chú"]
    _tbl = pd.DataFrame([{**peer_set["self"], "Tên": f"▶ {peer_set['self']['Tên']}"}] + peer_set["domestic"]
                        + peer_set["foreign"])
    _tbl = _tbl[[c for c in _cols if c in _tbl.columns]]
    for _c in _tbl.columns:                        # None trong cột số → NaN để hiện "—" (Styler không coi None là NaN)
        if _c not in ("Mã", "Tên", "Thị trường", "Năm BCTC", "Ghi chú"):
            _tbl[_c] = pd.to_numeric(_tbl[_c], errors="coerce")

    def _hl(r):
        return ["background-color:#fff3cd; font-weight:600" if str(r["Tên"]).startswith("▶") else ""] * len(r)
    st.dataframe(_tbl.style.apply(_hl, axis=1).format(
        {"Vốn hóa (tỷ KRW)": "{:,.0f}", "P/E": "{:.1f}", "P/B": "{:.2f}"}
        | {m: "{:+.1f}" if m == PR.GROWTH else "{:.1f}" for m in PR.METRICS if m not in ("P/E", "P/B")},
        na_rep="—"), hide_index=True, width="stretch")
    st.caption(f"Trong nước: {len(peer_set['domestic'])} mã (gợi ý Naver + top vốn hóa cùng ngành KRX, chỉ cổ phiếu "
               f"thường) · nước ngoài: {len(peer_set['foreign'])} mã (Naver, đã quy KRW; sửa danh sách ở thanh bên). "
               "ROE nước ngoài ≈ P/B ÷ P/E. P/E ≤ 0 hoặc > 200 không vào trung vị"
               + (f" (loại: {', '.join(peer_set['foreign_excluded'])})" if peer_set["foreign_excluded"] else "") + ".")
    if peer_set.get("domestic_excluded"):          # cùng tập đoàn / holding → không làm phép neo (tự tham chiếu)
        st.caption("Không đưa vào bộ đối thủ trong nước: " + "; ".join(
            f"{x['Mã']} {x.get('Tên') or ''} ({x['Lý do']})".replace("  ", " ")
            for x in peer_set["domestic_excluded"]) + ".")
    st.markdown("**Vị thế của mã so với trung vị đối thủ**")
    st.dataframe(pd.DataFrame(peer_set["position"]).style.format(
        {"Mã": "{:,.2f}", "Trung vị trong nước": "{:,.2f}", "Trung vị nước ngoài": "{:,.2f}",
         "Hạng trong nước (%)": "{:.0f}"}, na_rep="—"), hide_index=True, width="stretch")
    st.markdown("#### So sánh quý gần nhất")
    _q = peer_set.get("quarter") or {}
    _qrows = ([{**_q["self"], "Tên": f"▶ {_q['self']['Tên']}"}] if _q.get("self") else []) + \
        (_q.get("domestic") or []) + (_q.get("foreign") or [])
    if _qrows:
        _qt = pd.DataFrame(_qrows)
        for _c in _qt.columns:
            if _c not in ("Mã", "Tên", "Thị trường", "Quý"):
                _qt[_c] = pd.to_numeric(_qt[_c], errors="coerce")
        st.dataframe(_qt.style.apply(_hl, axis=1).format(
            {"DT quý (억)": "{:,.0f}", "LN HĐ quý (억)": "{:,.0f}", "DT 4 quý (억)": "{:,.0f}", "DT YoY %": "{:+.1f}",
             "LN HĐ YoY %": "{:+.1f}", "Biên LN HĐ quý %": "{:.1f}", "Biên LN ròng quý %": "{:.1f}",
             "P/E 4 quý": "{:.1f}"}, na_rep="—"), hide_index=True, width="stretch")
        _qs, _qmd, _qmf = _q.get("self") or {}, _q.get("median_domestic") or {}, _q.get("median_foreign") or {}
        _qcmp = [{"Chỉ số": m, "Mã": _qs.get(m), "Trung vị trong nước": _qmd.get(m), "Trung vị nước ngoài": _qmf.get(m)}
                 for m in PR.Q_METRICS + ["P/E 4 quý"]]
        st.dataframe(pd.DataFrame(_qcmp).style.format({"Mã": "{:,.1f}", "Trung vị trong nước": "{:,.1f}",
                                                       "Trung vị nước ngoài": "{:,.1f}"}, na_rep="—"),
                     hide_index=True, width="stretch")
        st.caption("YoY = so với **cùng quý năm trước** (khử mùa vụ). P/E 4 quý = vốn hóa ÷ LN ròng 4 quý gần nhất "
                   "(TTM) — phản ánh kết quả mới hơn P/E theo năm. Kỳ kế toán nước ngoài có thể lệch lịch (Micron "
                   "kết thúc quý tháng 2/5/8/11) — cột Quý ghi tháng kết thúc thực tế.")
    else:
        st.info("Chưa có dữ liệu quý.")
    _fd = peer_set["foreign_discount"]
    if _fd.get("P/E") is not None or _fd.get("P/B") is not None:
        st.info("🌐 **So với đối thủ nước ngoài:** "
                + " · ".join(f"{m} {'thấp' if v < 0 else 'cao'} hơn trung vị {abs(v):.0f}%"
                             for m, v in _fd.items() if v is not None)
                + ". Đối thủ nước ngoài **chỉ để so sánh**, không vào phép neo định giá ở bước ④ — cổ phiếu Hàn có "
                  "chiết khấu kinh niên, trộn bội số quốc tế sẽ đẩy giá trị hợp lý lên có hệ thống.")
    st.caption(f"💾 Đã lưu vào hồ sơ `dossiers/{tk}_{GD.today_kst():%Y%m%d}.json` — bước ④ dùng lại đúng danh sách "
               "đối thủ trong nước này làm phép neo.")

with T["2"]:
    st.markdown(f"#### Kiểm tra số liệu — {dq['n_fail']} ❌ · {dq['n_warn']} ⚠️")
    if dq.get("source_line"):
        st.caption(f"🗂️ Nguồn: {dq['source_line']}")
    if dq["cap"]:
        st.warning(f"Trần độ tin cậy do dữ liệu: **{dq['cap']}**")
    st.dataframe(pd.DataFrame(dq["checks"]).astype({"Giá trị": str}), hide_index=True, width="stretch")
    if reals:
        keys = ["revenue", "op_profit", "net_profit", "equity", "assets", "liabilities", "eps", "bps", "dps"]
        lbl = {"revenue": "Doanh thu (억)", "op_profit": "LN HĐ (억)", "net_profit": "LN ròng (억)",
               "equity": "VCSH (억)", "assets": "Tổng TS (억)", "liabilities": "Nợ (억)", "eps": "EPS",
               "bps": "BPS", "dps": "DPS"}
        tbl = pd.DataFrame({str(c.get("period", ""))[:4] + (" ·DART" if c.get("_dart") else ""):
                            [c.get(k) for k in keys] for c in reals}, index=[lbl[k] for k in keys])
        st.dataframe(tbl.style.format("{:,.0f}", na_rep="—"), width="stretch")

with T["3"]:
    st.markdown("#### Tỉ số từng năm & chuẩn hóa")
    if ratios:
        rdf = pd.DataFrame(ratios)
        st.dataframe(rdf.style.format({c: "{:,.1f}" for c in rdf.columns if c not in ("Năm", "Năm bất thường")}
                                      | {"Doanh thu (억)": "{:,.0f}"}, na_rep="—"),
                     hide_index=True, width="stretch")
        nm = V.normalized_metrics(reals)
        c1, c2, c3 = st.columns(3)
        c1.metric("ROE trung vị (mid-cycle)", f"{nm['median_roe'] * 100:.1f}%" if nm["median_roe"] is not None else "—")
        c2.metric("Biên LN ròng trung vị", f"{nm['median_net_margin'] * 100:.1f}%"
                  if nm["median_net_margin"] is not None else "—")
        c3.metric("Số năm", nm["n_years"])
        if any(r["Năm bất thường"] for r in ratios):
            st.caption("Năm bất thường được đánh dấu: lõi KCI ngành chu kỳ dùng **trung vị** nhiều năm nên tự khử "
                       "các năm này; với ngành khác hãy cân nhắc khi sửa giả định ở bước ④.")
    else:
        st.warning("Không có BCTC năm thực.")

    st.markdown("#### Bóc tách tài chính" + (f" — năm {decomp['year']} ({'hợp nhất' if decomp['fs_div'] == 'CFS' else 'riêng'}, DART)"
                                              if decomp else ""))
    if not decomp:
        st.info(_no_fs_msg("bóc tách từ BCTC đầy đủ (DuPont, cơ cấu lợi nhuận, dòng tiền, vốn lưu động)"))
    else:
        c1, c2, c3, c4 = st.columns(4)
        _dp = decomp["dupont"]
        c1.metric("Biên LN ròng", f"{_dp['Biên LN ròng (cổ đông mẹ) %']:.1f}%" if _dp["Biên LN ròng (cổ đông mẹ) %"] is not None else "—")
        c2.metric("× Vòng quay tài sản", f"{_dp['Vòng quay tài sản (lần)']:.2f}" if _dp["Vòng quay tài sản (lần)"] else "—")
        c3.metric("× Đòn bẩy (TS/VCSH)", f"{_dp['Đòn bẩy (TS/VCSH)']:.2f}" if _dp["Đòn bẩy (TS/VCSH)"] else "—")
        c4.metric("= ROE (DuPont)", f"{_dp['ROE = tích ba thành phần %']:.1f}%" if _dp["ROE = tích ba thành phần %"] is not None else "—")
        cc1, cc2 = st.columns(2)
        with cc1:
            st.markdown("**Cơ cấu lợi nhuận trước thuế**")
            st.dataframe(pd.DataFrame(decomp["structure"]).style.format({"억원": "{:,.0f}", "% LN trước thuế": "{:.0f}%"},
                                                                         na_rep="—"), hide_index=True, width="stretch")
        with cc2:
            st.markdown("**Dòng tiền**")
            st.dataframe(pd.DataFrame([{"Chỉ tiêu": k, "Giá trị": v} for k, v in decomp["cash"].items()])
                         .style.format({"Giá trị": "{:,.2f}"}, na_rep="—"), hide_index=True, width="stretch")
        cc3, cc4 = st.columns(2)
        with cc3:
            st.markdown("**Vốn lưu động**")
            st.dataframe(pd.DataFrame([{"Chỉ tiêu": k, "Ngày": v} for k, v in decomp["working_capital"].items()])
                         .style.format({"Ngày": "{:.0f}"}, na_rep="—"), hide_index=True, width="stretch")
        with cc4:
            st.markdown("**Cân đối & nợ**")
            st.dataframe(pd.DataFrame([{"Chỉ tiêu": k, "Giá trị": v} for k, v in decomp["balance"].items()])
                         .style.format({"Giá trị": "{:,.1f}"}, na_rep="—"), hide_index=True, width="stretch")
        st.caption("'Khác (gồm một lần)' = LN trước thuế − LN hoạt động − tài chính ròng − công ty liên kết. Tỷ trọng "
                   "lớn ở dòng này là lợi nhuận khó lặp lại.")

    st.markdown("#### Bóc tách theo quý" + (f" — {decomp_q[0]['Quý']} → {decomp_q[-1]['Quý']} (DART)" if decomp_q else ""))
    if not decomp_q:
        st.info("Chưa có BCTC quý từ DART (cần DART_API_KEY, hoặc DN chưa nộp báo cáo quý).")
    else:
        for _f in qflags:
            st.markdown(f"- {_f}")
        _QGROUPS = [
            ("Tăng trưởng & quy mô", ["Doanh thu (억)", "DT YoY %", "DT QoQ %", "LN HĐ (억)", "LN HĐ YoY %",
                                      "LN ròng CĐ mẹ (억)"]),
            ("Biên & DuPont (năm hóa)", ["Biên gộp %", "Biên LN HĐ %", "Biên LN ròng %", "Vòng quay TS (năm hóa)",
                                         "Đòn bẩy (TS/VCSH)", "ROE năm hóa %"]),
            ("Cơ cấu LN trước thuế", ["LN HĐ / LNTT %", "Tài chính ròng / LNTT %", "Liên kết / LNTT %",
                                      "Khác / LNTT %"]),
            ("Dòng tiền", ["CFO (억)", "CFO / LN ròng", "Capex (억)", "FCF (억)", "Biên FCF %"]),
            ("Vốn lưu động & nợ", ["Ngày phải thu", "Ngày tồn kho", "Nợ ròng (억)"]),
        ]
        _qdf = pd.DataFrame(decomp_q).set_index("Quý").T
        _tabs = st.tabs([g for g, _ in _QGROUPS])
        for _tab, (_g, _rows) in zip(_tabs, _QGROUPS):
            with _tab:
                _sub = _qdf.loc[[r for r in _rows if r in _qdf.index]].astype(float)
                _sty = _sub.style
                for _r in _sub.index:
                    _fmt = ("{:+.1f}%" if ("YoY" in _r or "QoQ" in _r) else "{:.1f}%" if _r.endswith("%")
                            else "{:,.0f}" if ("억" in _r or "Ngày" in _r) else "{:.2f}")
                    _sty = _sty.format(_fmt, subset=pd.IndexSlice[[_r], :], na_rep="—")
                _sty = _sty.map(lambda v: ("color:#D70015;font-weight:600" if isinstance(v, float) and v < 0 else ""),
                                subset=pd.IndexSlice[[r for r in _sub.index if "YoY" in r or "QoQ" in r
                                                      or r in ("LN HĐ (억)", "LN ròng CĐ mẹ (억)", "CFO (억)", "FCF (억)")], :])
                st.dataframe(_sty, width="stretch")
        st.caption("Số riêng từng quý: KQKD lấy số quý DART; Q4 = cả năm − lũy kế 9 tháng; dòng tiền quý = lũy kế kỳ "
                   "này − kỳ trước. ROE/vòng quay **năm hóa** (×4) nên nhạy với mùa vụ — so cùng kỳ (YoY) đáng tin hơn "
                   "so quý trước (QoQ). Ngày phải thu/tồn kho tính trên 91 ngày.")

with T["q"]:
    st.markdown("#### Kết quả" + (f" — hạng **{quality['grade']}** ({quality['score']:.0f}/100)"
                                              if quality and quality.get("score") is not None else ""))
    if not quality:
        st.info(_no_fs_msg("chấm chất lượng tài sản"))
    else:
        if quality["fin_limited"]:
            st.warning("Ngành tài chính: DART không có nợ xấu / dự phòng dạng cấu trúc → chỉ chấm được phần chung; "
                       "hạng tối đa **B**. Chất lượng tài sản ngân hàng cần đọc thuyết minh 사업보고서.")
        st.dataframe(pd.DataFrame(quality["checks"]).astype({"Giá trị": str}), hide_index=True, width="stretch")
        st.caption("Mỗi chỉ tiêu có ngưỡng số cố định: ✅ = 1 điểm · ⚠️ = 0,5 · ❌ = 0. Hạng A ≥ 80 · B ≥ 65 · C ≥ 50 · "
                   "D < 50; có ≥ 2 ❌ thì tối đa hạng C. F-score tính trên 8/9 tiêu chí (thiếu số cổ phiếu phát hành).")

with T["5"]:
    st.markdown("#### Chi phí vốn")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Rf", f"{coc['rf'] * 100:.2f}%")
    c2.metric("β dùng", f"{coc['beta_used']:.2f}",
              f"hồi quy {coc['beta_raw']:.2f} → Blume" if coc["beta_raw"] else "không có β riêng", delta_color="off")
    c3.metric("Ke = Rf + β·ERP", f"{ke * 100:.2f}%")
    c4.metric("WACC", f"{coc['wacc'] * 100:.2f}%" if coc["wacc"] else "—",
              f"nợ vay {coc['debt_eok']:,.0f}억" if coc["debt_eok"] is not None
              else (coc.get("wacc_note") or "cần DART"), delta_color="off")
    st.caption(f"ERP {coc['erp'] * 100:.2f}% · Kd ≈ Rf + 1,5% = {coc['kd'] * 100:.2f}% · thuế {coc['tax'] * 100:.0f}% · "
               f"g dài hạn {coc['g_term'] * 100:.1f}%. β hồi quy 52 tuần vs KOSPI, kẹp 0,5–1,8 rồi Blume 0,67β+0,33.")

with T["6"]:
    st.markdown("#### Các mô hình định giá")
    st.caption(f"Peer cùng ngành KRX: {pm['n']} mã · P/E trung vị **{pm['pe']:.1f}** ({pm['n_pe']} mã hợp lệ)"
               if pm["pe"] else f"Peer cùng ngành KRX: {pm['n']} mã · P/E trung vị: — (cần ≥ {V.MIN_PEERS} mã hợp lệ)")
    st.caption((f"P/B trung vị **{pm['pb']:.2f}** ({pm['n_pb']} mã)" if pm["pb"] else "P/B trung vị: —")
               + (f" · **phép neo peer {anchor:,.0f} KRW**" if anchor else " · chưa có phép neo peer (cần ≥ 2 phương pháp tương đối)"))
    mt = pd.DataFrame([{"Mô hình": r["name"], "Vai trò": "chính" if r["role"] == "primary" else "đối chiếu",
                        "Giá trị/cp": r.get("value"),
                        "× giá": (r["value"] / price) if (r.get("value") and price) else None,
                        "Qua cổng": "✅" if r["pass"] else "❌", "Lý do": r["why"]} for r in rec["rows"]])
    st.dataframe(mt.style.format({"Giá trị/cp": "{:,.0f}", "× giá": "{:.2f}"}, na_rep="—"),
                 hide_index=True, width="stretch")
    if rim:
        st.caption(f"RIM tường minh: giá trị cuối kỳ chiếm **{rim['tv_share'] * 100:.0f}%**"
                   + (" ⚠️ > 75% — kết quả phụ thuộc mạnh vào giả định dài hạn" if rim["tv_share"] > P.TV_SHARE_WARN
                      else "") + f" · w = {w}.")
    st.markdown("#### Bảng tính chi tiết từng mô hình")
    _fm = EV.get("fcff")
    with st.expander("💵 FCFF-DCF — dòng tiền tự do cho doanh nghiệp" + (f" → {_fm['value']:,.0f} KRW/cp" if _fm and _fm.get("value") else ""),
                     expanded=bool(_fm)):
        if not _fm:
            st.caption("Không tính được: cần BCTC DART đầy đủ, dự phóng có biên LN HĐ; không áp dụng cho ngành tài chính.")
        elif _fm.get("note"):
            st.warning(_fm["note"])
            st.dataframe(pd.DataFrame(_fm["rows"]).style.format(
                {c: "{:,.0f}" for c in ("Doanh thu (억)", "EBIT (억)", "NOPAT (억)", "Tái đầu tư (억)", "FCFF (억)",
                                        "PV FCFF (억)")} | {"Thuế %": "{:.1f}", "ROIC %": "{:.1f}",
                                                            "Hệ số chiết khấu": "{:.3f}"}, na_rep="—"),
                hide_index=True, width="stretch")
        else:
            st.dataframe(pd.DataFrame([{"Giả định": k, "Giá trị": v} for k, v in _fm["assumptions"].items()])
                         .style.format({"Giá trị": "{:,.2f}"}), hide_index=True, width="stretch")
            st.dataframe(pd.DataFrame(_fm["rows"]).style.format(
                {c: "{:,.0f}" for c in ("Doanh thu (억)", "EBIT (억)", "NOPAT (억)", "Tái đầu tư (억)", "FCFF (억)",
                                        "PV FCFF (억)")} | {"Thuế %": "{:.1f}", "ROIC %": "{:.1f}",
                                                            "Hệ số chiết khấu": "{:.3f}"}, na_rep="—"),
                hide_index=True, width="stretch")
            st.dataframe(pd.DataFrame(_fm["bridge"]).style.format({"억원": "{:,.0f}"}), hide_index=True, width="stretch")
            st.caption(f"Số cp {EV['shares']:,.0f} · giá trị cuối kỳ chiếm **{(_fm['tv_share'] or 0) * 100:.0f}%** EV"
                       + (" ⚠️ > 75%" if (_fm["tv_share"] or 0) > P.TV_SHARE_WARN else "")
                       + ". FCFF = EBIT·(1−thuế) − ΔDoanh thu ÷ (Doanh thu/Vốn đầu tư) — cách Damodaran, không cần "
                         "khấu hao (DART tóm tắt và Naver không tách khấu hao cho DN Hàn). Cuối kỳ: tái đầu tư = g ÷ "
                         "RONIC; RONIC = ROIC năm cuối kẹp [WACC; 30%].")
    _em = EV.get("ev_ebit")
    with st.expander("🏭 EV/EBIT 4 quý × trung vị đối thủ trong nước" + (f" → {_em['value']:,.0f} KRW/cp" if _em and _em.get("value") else "")):
        _pe = D.get("peer_ev") or []
        if _pe:
            st.dataframe(pd.DataFrame(_pe).style.format({"EBIT 4 quý (억)": "{:,.0f}", "EV/EBIT": "{:.1f}"}, na_rep="—"),
                         hide_index=True, width="stretch")
        if _em:
            st.dataframe(pd.DataFrame(_em["rows"]).style.format({"Giá trị": "{:,.1f}"}), hide_index=True, width="stretch")
        st.caption("EV = vốn hóa + nợ ròng + lợi ích thiểu số (DART); EBIT = LN HĐ **4 quý gần nhất** cho cả mã và đối "
                   "thủ (cùng cơ sở). Bội số ngoài (0; 40] "
                   f"bị loại; cần ≥ {V.MIN_PEERS} đối thủ hợp lệ. Dùng **EV/EBIT thay EV/EBITDA** vì nguồn dữ liệu "
                   "không tách khấu hao của DN Hàn — EBIT so EBIT nhất quán, không phải đoán khấu hao.")
    with st.expander("📘 RIM tường minh (thu nhập thặng dư)" + (f" → {rim['value']:,.0f} KRW/cp" if rim else "")):
        if rim:
            st.dataframe(pd.DataFrame(rim["rows"]).style.format(
                {c: "{:,.0f}" for c in ("BPS đầu kỳ", "EPS", "Ke × BPS", "Lợi nhuận thặng dư (RI)", "PV RI")}
                | {"ROE %": "{:.1f}", "Hệ số chiết khấu": "{:.3f}"}, na_rep="—"), hide_index=True, width="stretch")
            st.dataframe(pd.DataFrame(rim["bridge"]).style.format({"KRW/cp": "{:,.0f}"}), hide_index=True,
                         width="stretch")
            st.caption(f"RI = EPS − Ke × BPS đầu kỳ, Ke = {ke * 100:.2f}%. Cuối kỳ: RI năm cuối × w/(1+Ke−w).")
        else:
            st.caption("Không tính được (BPS ≤ 0 hoặc thiếu dự phóng).")
    with st.expander("💰 DDM tường minh (cổ tức)" + (f" → {ddm['value']:,.0f} KRW/cp" if ddm else "")):
        if ddm:
            st.dataframe(pd.DataFrame(ddm["rows"]).style.format({"DPS": "{:,.0f}", "PV DPS": "{:,.0f}",
                                                                 "Hệ số chiết khấu": "{:.3f}"}),
                         hide_index=True, width="stretch")
            st.dataframe(pd.DataFrame(ddm["bridge"]).style.format({"KRW/cp": "{:,.0f}"}), hide_index=True,
                         width="stretch")
        else:
            st.caption("Không tính được (không trả cổ tức ở năm cuối dự phóng).")
    with st.expander("📐 Lõi KCI và bội số — đầu vào công thức"):
        _bps, _eps = V._num(row.get("bps")), V._num(row.get("eps"))
        _nm = V.normalized_metrics(reals) if reals else {}
        _inp = [("Giá", price), ("EPS (trailing)", _eps), ("BPS", _bps),
                ("ROE trailing %", (_eps / _bps * 100) if (_eps and _bps) else None),
                ("ROE trung vị nhiều năm (mid-cycle) %", (_nm.get("median_roe") or 0) * 100 if _nm.get("median_roe") is not None else None),
                ("EPS dự phóng năm 1", fc[0]["EPS"] if fc else None), ("Ke %", ke * 100), ("g dài hạn %", coc["g_term"] * 100),
                ("w (S-RIM)", w), ("P/E trung vị đối thủ", pm["pe"]), ("P/B trung vị đối thủ", pm["pb"])]
        st.dataframe(pd.DataFrame([{"Đầu vào": k, "Giá trị": v} for k, v in _inp])
                     .style.format({"Giá trị": "{:,.2f}"}, na_rep="—"), hide_index=True, width="stretch")
        st.markdown("- **S-RIM** = BPS + (ROE − Ke)·BPS·w/(1+Ke−w)\n- **P/B–ROE** = BPS·(ROE − g)/(Ke − g) "
                    "(ROE < Ke → g = 0)\n- **P/E × trung vị** = EPS × P/E trung vị đối thủ · **Forward P/E** = EPS dự "
                    "phóng năm 1 × P/E trung vị\n- **P/B × trung vị** = BPS × P/B trung vị đối thủ")
    with st.expander("Tất cả phương pháp của lõi KCI (số thô)"):
        st.dataframe(pd.DataFrame([{"Phương pháp": k, "Giá trị/cp": v,
                                    "× giá": (v / price) if (v and price) else None}
                                   for k, v in base.methods.items()])
                     .style.format({"Giá trị/cp": "{:,.0f}", "× giá": "{:.2f}"}, na_rep="—"),
                     hide_index=True, width="stretch")
        if base.flags:
            st.caption("Cờ lõi KCI: " + " · ".join(base.flags))
    if peer_rows:
        with st.expander(f"Bảng peer ({len(peer_rows)} mã)"):
            st.dataframe(pd.DataFrame(peer_rows)[["ticker", "name", "price", "market_cap", "per", "pbr"]]
                         .rename(columns={"ticker": "Mã", "name": "Tên", "price": "Giá", "market_cap": "Vốn hóa",
                                          "per": "P/E", "pbr": "P/B"}), hide_index=True, width="stretch")

# ---------------------------------------------------------------------------- ⑦ kịch bản & độ nhạy
with T["7"]:
    st.markdown("#### Kịch bản Bear / Base / Bull")
    scen, sens = None, None
    _sc_edits = 0
    if not drivers:
        st.warning("Cần dự phóng ở bước ④ để chạy kịch bản.")
    else:
        st.caption("Mỗi kịch bản dịch toàn bộ giả định ở bước ④ (tăng trưởng ± điểm %, biên LN × hệ số) rồi chạy "
                   "**lại đúng quy trình và cổng số** như kết luận chính. "
                   + ("Năm 1 đã có quý thực công bố nên **giữ nguyên** trong mọi kịch bản. " if evidence else "")
                   + "Sửa bảng dưới để đổi kịch bản.")
        sc_df = st.data_editor(
            pd.DataFrame([{"Kịch bản": k, "Δ tăng trưởng (điểm %)": v["dg"], "× biên LN": v["mm"],
                           "Xác suất": v["p"]} for k, v in P.SCENARIOS.items()]),
            key=f"sc_{tk}", hide_index=True, width="stretch", disabled=["Kịch bản"],
            column_config={"Δ tăng trưởng (điểm %)": st.column_config.NumberColumn(
                               min_value=-20.0, max_value=20.0, required=True),
                           "× biên LN": st.column_config.NumberColumn(
                               min_value=P.SCEN_MM_BAND[0], max_value=P.SCEN_MM_BAND[1], required=True),
                           "Xác suất": st.column_config.NumberColumn(min_value=0.0, max_value=1.0, required=True)})
        # ô trống (NaN lọt qua `or`) → số mặc định của kịch bản đó; 0 vẫn là 0 (rà soát 18/11/2026)
        _SC_F = {"dg": "Δ tăng trưởng (điểm %)", "mm": "× biên LN", "p": "Xác suất"}
        spec, _sc_blank = {}, 0
        for r in sc_df.to_dict("records"):
            _d0 = P.SCENARIOS.get(r["Kịch bản"], P.SCENARIOS["Base"])
            spec[r["Kịch bản"]] = {}
            for f_, col in _SC_F.items():
                v_ = V._num(r.get(col))
                _sc_blank += v_ is None
                spec[r["Kịch bản"]][f_] = _d0[f_] if v_ is None else v_
        _sc_edits = sum(1 for k, v in spec.items() for f_ in _SC_F
                        if v[f_] != P.SCENARIOS.get(k, {}).get(f_)) + _sc_blank
        if _sc_blank:
            st.warning(f"⚠️ {_sc_blank} ô trống ở bảng kịch bản — đang dùng số mặc định của kịch bản đó.")
        _sb_, _sm_, _su_ = (spec.get(k, {}) for k in ("Bear", "Base", "Bull"))
        if _sb_ and _sm_ and _su_ and not (_sb_["dg"] <= _sm_["dg"] <= _su_["dg"]
                                           and _sb_["mm"] <= _sm_["mm"] <= _su_["mm"]):
            st.warning("⚠️ Kịch bản không theo thứ tự Bear ≤ Base ≤ Bull (Δ tăng trưởng hoặc × biên LN).")
        scen = P.scenarios(D_eval, A, drivers, idn, dq, evidence, spec)
        sdf = pd.DataFrame(scen["rows"])
        num_cols = [c for c in sdf.columns if c in (EV["fc_model_name"], "Giá trị hợp lý")]
        st.dataframe(sdf.style.format({c: "{:,.0f}" for c in num_cols} | {"Xác suất": "{:.0%}"}, na_rep="⚪ không công bố"),
                     hide_index=True, width="stretch")
        c1, c2 = st.columns(2)
        c1.metric("Giá trị kỳ vọng (Σ xác suất × giá trị)", f"{scen['expected']:,.0f}" if scen["expected"] else "—",
                  f"{(scen['expected'] / price - 1) * 100:+.1f}%" if (scen["expected"] and price) else None)
        c2.metric("Dải Bear – Bull", f"{scen['low']:,.0f} – {scen['high']:,.0f}" if scen["low"] else "—")
        if not scen["informative"]:
            st.warning("Dự phóng ở bước ④ đang bị cổng số chặn nên **không mô hình chính nào dùng dự phóng** — các "
                       "kịch bản không làm đổi kết luận. Sửa giả định ở bước ④ cho hết ❌ để kịch bản có ý nghĩa.")
        elif scen.get("p_note"):
            st.warning(f"⚪ Không công bố giá trị kỳ vọng: {scen['p_note']}.")
        elif scen["expected"] is None:
            st.caption("⚪ Giá trị kỳ vọng chỉ công bố khi **cả ba** kịch bản đều có giá trị qua cổng số — một kịch "
                       "bản bị chặn nghĩa là phân phối không đầy đủ, App không tự lấp số.")

        st.markdown("#### Độ nhạy: Ke × g dài hạn")
        sens = P.sensitivity(D_eval, A, drivers, idn, dq, evidence)
        grid = pd.DataFrame({f"g {g * 100:.1f}%": [r["values"][g] for r in sens["grid"]] for g in sens["g_grid"]},
                            index=[f"Ke {(EV['coc']['ke'] + r['ke_shift']) * 100:.2f}% ({r['ke_shift'] * 100:+.1f})"
                                   for r in sens["grid"]])

        def _c_up(v):
            if v is None or pd.isna(v) or not price:
                return "color:#999"
            u = v / price - 1
            return ("background-color:#d9f2e3" if u >= 0.2 else "background-color:#f9dcdc" if u <= -0.15 else "")
        st.dataframe(grid.style.format("{:,.0f}", na_rep="⚪").map(_c_up), width="stretch")
        st.caption(f"Giá trị hợp lý (đã qua cổng) khi Ke lệch ±1 điểm % và g dài hạn 1–2,5% · "
                   f"{sens['n_ok']}/{sens['n_all']} ô công bố được. ⚪ = ô đó không qua cổng số. "
                   "🟢 ≥ +20% so với giá · 🔴 ≤ −15%. g luôn bị chặn ≤ Rf.")

# ---------------------------------------------------------------------------- ⑧ football field & nhật ký
with T["8"]:
    st.markdown("#### Football field")
    ff = P.football_field(row, rec, scen, sens)
    if ff and price:
        import altair as alt
        fdf = pd.DataFrame(ff)
        fdf["label"] = [d if len(d) <= 34 else d[:33] + "…" for d in fdf["Dải"]]   # màu đã cho biết nhóm
        order = list(fdf["label"])
        y = alt.Y("label:N", sort=order, title=None, axis=alt.Axis(labelLimit=150))
        bars = alt.Chart(fdf).mark_bar(height=14, cornerRadius=3).encode(
            x=alt.X("low:Q", title="KRW / cổ phiếu", scale=alt.Scale(zero=False, nice=True)), x2="high:Q", y=y,
            color=alt.Color("Nhóm:N", legend=alt.Legend(orient="bottom", title=None, columns=3, labelLimit=160)),
            tooltip=["Nhóm", "Dải", alt.Tooltip("low:Q", format=",.0f"), alt.Tooltip("high:Q", format=",.0f")])
        pts = alt.Chart(fdf[fdf["low"] == fdf["high"]]).mark_point(filled=True, size=90, shape="diamond").encode(
            x="low:Q", y=y, color="Nhóm:N")
        rule = alt.Chart(pd.DataFrame({"x": [price]})).mark_rule(strokeDash=[5, 3], color="#d62728").encode(x="x:Q")
        txt = alt.Chart(pd.DataFrame({"x": [price], "t": [f"Giá {price:,.0f}"]})).mark_text(
            align="left", dx=4, dy=-6, color="#d62728").encode(x="x:Q", text="t:N", y=alt.value(0))
        st.altair_chart((bars + pts + rule + txt).properties(height=34 * len(fdf) + 40), width="stretch")
        st.caption("Chỉ vẽ mô hình **đã qua cổng số**. Vạch đỏ = giá hiện tại. Kim cương = mô hình cho 1 con số.")
    else:
        st.info("Chưa đủ dữ liệu để vẽ.")

    st.markdown("#### 📓 Nhật ký định giá")
    st.caption("Lưu mỗi lần định giá (giá, giá trị hợp lý, giả định) để sau này so với giá thật. File "
               "`valuation_log.csv` trong thư mục App — trên Streamlit Cloud file sẽ mất khi App khởi động lại.")
    # một file chung cho mọi người dùng → trên Cloud chỉ chủ app xem / ghi
    hist = P.log_read(LOG_PATH, tk) if GD.owner_ok() else []
    if not GD.owner_ok():
        GD.owner_gate("Nhật ký định giá (một file chung trên máy chủ)")
    if hist:
        tdf = pd.DataFrame(P.log_track(hist, price))
        st.dataframe(tdf.style.format({"Giá lúc định giá": "{:,.0f}", "Giá trị hợp lý": "{:,.0f}",
                                       "Giá hôm nay": "{:,.0f}", "Giá đã đi %": "{:+.1f}",
                                       "Đi được về giá trị %": "{:+.0f}"}, na_rep="—"),
                     hide_index=True, width="stretch")
        st.caption("**Đi được về giá trị %**: 100% = giá đã chạm giá trị hợp lý ước tính lúc đó; âm = giá đi ngược.")
    else:
        if GD.owner_ok():
            st.caption("Chưa có lần định giá nào được lưu cho mã này.")

# ---------------------------------------------------------------------------- đã sửa tay?
# số trên trang khác con số chuẩn (Tổng hợp, Sàng lọc, bot) khi người dùng sửa giả định ở thanh bên, bảng ④, bảng ⑦
# hoặc nhập mô hình chuyên ngành 🏭 → ghi rõ ở thanh bên, báo cáo, nhật ký và hiện số mặc định KCI để so
_ed_parts = ([f"{len(_changed)} giả định"] if _changed else []) + (
    [f"{_drv_edits} ô dự phóng"] if _drv_edits else []) + ([f"{_sc_edits} ô kịch bản"] if _sc_edits else []) + (
    ["đầu vào 🏭 chuyên ngành"] if (spec_drivers or D_extra) else [])
_edited = " · ".join(_ed_parts)
_default_fair, _default_err = None, False
if _changed or _drv_edits or spec_drivers or D_extra:
    try:
        _A_def = V.Assumptions(rf=DEF["as_rf"] / 100, erp=DEF["as_erp"] / 100, g_terminal=DEF["as_g"] / 100,
                               persistence=DEF["as_w"], years_high=DEF["as_years"])
        _drv_def = P.default_drivers(series, row, _A_def, years=min(DEF["as_years"], P.FC_YEARS_MAX),
                                     quarters=quarters, cyclical=idn["cyclical"], financial=idn["financial"])
        if _drv_def:
            _drv_def[0].pop("_basis", None)
        _default_fair = P.evaluate({**D_eval, "extra": []}, _A_def, _drv_def, idn, dq, evidence)["rec"]["fair"]
    except Exception:
        _default_err = True        # không tính lại được ≠ mặc định 'không công bố'
elif _edited:
    _default_fair = rec["fair"]    # chỉ sửa bảng kịch bản ⑦: GTHL không đổi → mặc định KCI = số đang hiện

# ---------------------------------------------------------------------------- kết luận
ctx = {"ticker": tk, "name": name, "date": GD.today_kst().isoformat(), "price": price, "identify": idn,
       "dq": dq, "forecast": fc, "fgates": fg, "coc": EV["coc"], "conclusion": rec, "peers": EV["pm"],
       "anchor": anchor, "scen": scen, "sens": sens, "special": special, "edited": _edited,
       "default_fair": _default_fair}
overall = P.overall_assessment(rec, fin_health, quality, peer_set)
ctx.update(peer_set=peer_set, decomp=decomp, decomp_q=decomp_q, qflags=qflags, quality=quality, overall=overall)
md = P.report_markdown(ctx)
try:
    _save_section(tk, "valuation", {"fair": rec["fair"], "low": rec["low"], "high": rec["high"],
                                    "upside": rec["upside"], "confidence": rec["confidence"],
                                    "status": rec["status"], "models": rec["rows"], "ke": ke,
                                    "drivers": drivers, "expected_scenario": (scen or {}).get("expected"),
                                    "edited": _edited})
    _save_section(tk, "overall", overall)
except Exception:
    pass

with T["end"]:
    st.markdown("#### Đánh giá tổng quan")
    st.markdown(f"### {overall['verdict']}")
    _pc = st.columns(5)
    for _i, (_k, _v) in enumerate(overall["pillars"].items()):
        _pc[_i].metric(_k, f"{_v:.0f}/100" if _v is not None else "—")
    _pc[4].metric("Tổng (trung bình trụ có điểm)", f"{overall['total']:.0f}/100" if overall["total"] is not None else "—")
    st.caption("**Định giá** = 50 + chênh lệch % (không công bố → không chấm) · **Sức khỏe tài chính** = tiêu chí đầu "
               "tư cơ bản · **Chất lượng tài sản** = bước ③ · **Vị thế cạnh tranh** = hạng trong nước của tăng trưởng, "
               "biên LN HĐ, ROE. Kết luận theo quy tắc số: không thể 'rẻ và chất lượng tốt' khi chưa công bố giá trị "
               "hoặc chất lượng hạng D / ≥ 3 ❌. Backtest 2021–25 mới kiểm chứng phần **định giá** (IC +0,117 trên 78 mã (t 2,9) · +0,076 trên top 200 (t 1,95)); điểm "
               "tổng hợp là bản tóm tắt, chưa được kiểm chứng như một tín hiệu.")
    st.markdown("#### Kết luận định giá")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Giá hiện tại", f"{price:,.0f}" if price else "—")
    c2.metric("Giá trị hợp lý", f"{rec['fair']:,.0f}" if rec["fair"] else "—",
              f"{rec['upside']:+.1f}%" if rec["upside"] is not None else None)
    c3.metric("Khoảng", f"{rec['low']:,.0f} – {rec['high']:,.0f}" if rec["fair"] else "—")
    c4.metric("Độ tin cậy", rec["confidence"])
    (st.success if rec["fair"] else st.warning)(f"{rec['status']}" + (f" · {rec['verdict']}" if rec.get("verdict") else ""))
    st.markdown("---")
    st.markdown(md)
    _grid = grid if sens else None

    def _xlsx(fc=fc, rec=rec, scen=scen, sens=sens, grid=_grid, overall=overall, EV=EV) -> bytes:
        """Bảng tính .xlsx — chỉ dựng khi bấm tải (trước đây dựng ở MỌI lần chạy lại trang)."""
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as xw:
            pd.DataFrame([{"Mã": tk, "Tên": name, "Giá": price, "Giá trị hợp lý": rec["fair"], "Thấp": rec["low"],
                           "Cao": rec["high"], "Chênh %": rec["upside"], "Độ tin cậy": rec["confidence"],
                           "Trạng thái": rec["status"], "Ke": ke}]).to_excel(xw, sheet_name="Tóm tắt", index=False)
            pd.DataFrame(dq["checks"]).astype({"Giá trị": str}).to_excel(xw, sheet_name="Kiểm dữ liệu", index=False)
            pd.DataFrame(ratios).to_excel(xw, sheet_name="Phân tích", index=False)
            pd.DataFrame(fc).to_excel(xw, sheet_name="Dự phóng", index=False)
            pd.DataFrame(rec["rows"]).to_excel(xw, sheet_name="Mô hình", index=False)
            pd.DataFrame([peer_set["self"]] + peer_set["domestic"] + peer_set["foreign"]).to_excel(
                xw, sheet_name="Đối thủ", index=False)
            pd.DataFrame(peer_set["position"]).to_excel(xw, sheet_name="Vị thế", index=False)
            _qq = peer_set.get("quarter") or {}
            _qr = ([_qq["self"]] if _qq.get("self") else []) + (_qq.get("domestic") or []) + (_qq.get("foreign") or [])
            if _qr:
                pd.DataFrame(_qr).to_excel(xw, sheet_name="Quý gần nhất", index=False)
            _qf = DCF.quarter_forecast(quarters, fc, EV.get("shares"))
            if _qf:
                pd.DataFrame(_qf).to_excel(xw, sheet_name="Dự phóng quý", index=False)
            if EV.get("fcff"):
                pd.DataFrame(EV["fcff"]["rows"]).to_excel(xw, sheet_name="FCFF-DCF", index=False)
                pd.DataFrame(EV["fcff"]["bridge"]).to_excel(xw, sheet_name="FCFF cầu nối", index=False)
            if rim:
                pd.DataFrame(rim["rows"]).to_excel(xw, sheet_name="RIM", index=False)
            if decomp:
                pd.DataFrame(decomp["structure"]).to_excel(xw, sheet_name="Cơ cấu LN", index=False)
            if decomp_q:
                pd.DataFrame(decomp_q).set_index("Quý").T.to_excel(xw, sheet_name="Bóc tách quý")
            if quality:
                pd.DataFrame(quality["checks"]).astype({"Giá trị": str}).to_excel(xw, sheet_name="Chất lượng TS",
                                                                                    index=False)
            pd.DataFrame([{"Trụ": k, "Điểm": v} for k, v in overall["pillars"].items()]).to_excel(
                xw, sheet_name="Tổng quan", index=False)
            if scen:
                pd.DataFrame(scen["rows"]).to_excel(xw, sheet_name="Kịch bản", index=False)
            if sens:
                grid.to_excel(xw, sheet_name="Độ nhạy")
            if peer_rows:
                pd.DataFrame(peer_rows).to_excel(xw, sheet_name="Peer", index=False)
        return buf.getvalue()

    d1, d2, d3, d4 = st.columns(4)
    d1.download_button("⬇️ Báo cáo (.md)", md.encode("utf-8"), f"dinh_gia_{tk}_{ctx['date']}.md",
                       "text/markdown", width="stretch")
    d2.download_button("⬇️ Bảng tính (.xlsx)", _xlsx, f"dinh_gia_{tk}_{ctx['date']}.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch")
    try:
        import report_pdf as RPDF
        _pdf_meta = {"price": price, "fair": rec.get("fair"), "low": rec.get("low"), "high": rec.get("high"),
                     "upside": rec.get("upside"), "verdict": (overall or {}).get("verdict") or rec.get("verdict"),
                     "confidence": rec.get("confidence")}

        def _pdf(md=md, title=f"Định giá {name} {tk}", meta=_pdf_meta) -> bytes:
            """PDF chỉ dựng khi bấm tải (0,5–1,2 s CPU mỗi lần chạy lại trang trước đây). Lỗi lúc bấm không hiện
            lên trang được nữa → trả nội dung báo lỗi trong file."""
            try:
                return RPDF.report_pdf(md, title, meta)
            except Exception as e:                # noqa: BLE001
                return f"Không dựng được PDF: {str(e)[:200]}. Hãy tải bản .md hoặc .xlsx.".encode("utf-8")
        d3.download_button("⬇️ Báo cáo đầy đủ (.pdf)", _pdf, f"dinh_gia_{tk}_{ctx['date']}.pdf", "application/pdf",
                           type="primary", width="stretch",
                           help="Toàn bộ báo cáo: kết luận, tổng quan, đối thủ, bóc tách năm + quý, chất lượng tài sản, "
                                "dự phóng, chi phí vốn, mô hình & cổng số, kịch bản, độ nhạy")
    except Exception as _e:                      # thiếu thư viện/font → vẫn cho bản HTML in ra PDF
        d3.download_button("⬇️ Báo cáo in PDF (.html)", P.report_html(md, f"Định giá {name} {tk}").encode("utf-8"),
                           f"dinh_gia_{tk}_{ctx['date']}.html", "text/html", width="stretch",
                           help=f"Không dựng được PDF ({str(_e)[:80]}). Mở file trong trình duyệt → In (⌘P) → Lưu PDF")
    # disabled chỉ là giao diện — máy chủ không kiểm, client tự gửi lệnh bấm vẫn chạy nhánh này → kiểm quyền lại
    if d4.button("📓 Lưu vào nhật ký", width="stretch", disabled=not (rec["fair"] and GD.owner_ok()),
                 help="Chỉ lưu được khi có giá trị hợp lý công bố"
                      + ("" if GD.owner_ok() else " · trên bản công khai chỉ chủ app ghi được (ô 🔒 Chủ app)")) \
            and rec["fair"] and GD.owner_ok():
        P.log_append(LOG_PATH, P.log_entry(ctx, drivers, A, scen))
        st.toast("Đã lưu vào nhật ký định giá")
        st.rerun()

# ---------------------------------------------------------------------------- thanh bên: kết quả luôn hiện
with SUMMARY:
    st.markdown("---")
    st.markdown(f"**{name}** · {tk}")
    c1, c2 = st.columns(2)
    c1.metric("Giá", f"{price:,.0f}" if price else "—")
    c2.metric("Giá trị hợp lý", f"{rec['fair']:,.0f}" if rec["fair"] else "—",
              f"{rec['upside']:+.1f}%" if rec["upside"] is not None else None)
    st.caption(f"{overall['verdict']}  \nĐộ tin cậy {rec['confidence']} · tổng quan "
               + (f"{overall['total']:.0f}/100" if overall["total"] is not None else "—"))
    if _edited and (_default_err or _default_fair != rec["fair"]):
        st.caption("✏️ Số đã sửa tay · Mặc định KCI: không tính lại được" if _default_err else
                   f"✏️ Số đã sửa tay · **Mặc định KCI: {_default_fair:,.0f}**" if _default_fair else
                   "✏️ Số đã sửa tay · Mặc định KCI: không công bố")
ASSUMP_HDR.caption(
    ("✏️ Đã chỉnh " + _edited if _edited else "✅ Đang dùng giả định mặc định KCI")
    + f" · Ke {ke * 100:.2f}% · Rf {rf * 100:.2f}% · ERP {erp * 100:.2f}% · g {g_term * 100:.1f}% · w {w} · "
      f"{years} năm")
RESET_BTN.button("↺ Về mặc định KCI", on_click=_reset_assump, args=(tk,),
                 disabled=not (_changed or _drv_edits or _n_blank or _sc_edits), width="stretch")

# ---------------------------------------------------------------------------- bước trước / bước tiếp
_cur = (step, sub if _si == 3 else None)
_pi = _POS.index(_cur)
st.markdown("---")
_b1, _b2, _b3 = st.columns([1, 2, 1])
_b1.button("← " + (_POS[_pi - 1][1] or _POS[_pi - 1][0]) if _pi > 0 else "← Bước trước", on_click=_go, args=(-1,),
           disabled=_pi == 0, width="stretch")
_b2.caption(f"<div style='text-align:center'>Phần {_pi + 1}/{len(_POS)}</div>", unsafe_allow_html=True)
_b3.button((_POS[_pi + 1][1] or _POS[_pi + 1][0]) + " →" if _pi < len(_POS) - 1 else "Bước tiếp →",
           on_click=_go, args=(1,), disabled=_pi == len(_POS) - 1, type="primary", width="stretch")
