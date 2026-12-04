"""한국 배당주 지표 — 캐시(KIS 배당일정·DART·KRX 유니버스) + yfinance 주가 → data/kr/final_kr.csv.

미국판 final_df2.csv와 **같은 컬럼 이름**을 쓴다 → data_processor의 게이트·안전성 등급·밸류·점수를 그대로 재사용.
파생 컬럼(Sector_Group, Safety_Grade, Valuation, 점수…)은 저장하지 않는다 — processor.prepare_kr_metrics가 매번 계산.

출처 → 컬럼
- KIS 배당일정(회차, 2003~): 연간 DPS(회계연도), Div. Yield, 성장률, 연속 증가·무삭감 연수, 삭감, 위기, 중단,
  지급월·빈도, 배당률 5년 밴드, 고배당기업 표시
  - 회계연도: 결산 회차의 기준일이 1~4월이면 전년도 결산 (2023~ 배당 절차 개선으로 기준일이 뒤로 감)
  - 분할 보정: 주당배당금 × (현재 액면가 / 그 회차 액면가). 무상증자는 보정 못 함
- DART alotMatter: 배당성향 (연결, 지주사는 별도 = 배당총액 / 별도 순이익)
- DART fnlttSinglAcntAll (연결 우선): FCF·OCF 커버리지 3년, 순부채/EBITDA, 이자보상, 매출·순이익 3년, 이익 변동계수
- DART tesstkAcqsDspsSttus: 소각 주식 수 → Net_Buyback_Yield (매입 후 보유는 제외)
- yfinance .KS/.KQ (auto_adjust=False): 현재가, 5년 일별 종가, 타이밍 지표

실행: python -m modules.kr.metrics   (외부 호출 = yfinance + ECOS만, DART·KIS·KRX는 캐시)
"""

import json
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from config import AppConfig
from modules.dividend_metrics import suspension_gap, timing_metrics
from modules.kr.macro import refresh_kr_macro
from modules.kr.paths import CACHE, DART_DIR, KIS_DIR, KR
from modules.kr.universe import load_universe as load_universe_file

NAN = np.nan
FINAL_FILE = KR / "final_kr.csv"
LAST_UPDATED_FILE = KR / "last_updated.txt"
PRICE_FILE = CACHE / "prices.parquet"
CUT = AppConfig.CUT_DETECT_THRESHOLD


def last_fiscal_year(today: pd.Timestamp) -> int:
    """마지막으로 결산배당까지 끝난 회계연도 — 결산배당은 늦어도 4월 지급."""
    return today.year - 1 if today.month >= 5 else today.year - 2


def _num(s):
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return NAN


def _cagr(latest, base, years):
    if pd.isna(latest) or pd.isna(base) or base <= 0:
        return NAN
    if latest <= 0:
        return -1.0
    return float((latest / base) ** (1 / years) - 1)


# ---------------------------------------------------------------------------
# KIS 배당일정 → 회차 표
# ---------------------------------------------------------------------------

def load_kis_payments() -> dict:
    """{종목코드: DataFrame[record_date, fy, kind, dps, pay_date, high_div]} — 분할 보정, 금액 0 회차 제외."""
    out = {}
    with (KIS_DIR / "dividends.jsonl").open(encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            rows = r.get("rows") or []
            common = [x for x in rows if x.get("stk_kind") == "보통"]
            rows = common or rows
            if not rows:
                continue
            df = pd.DataFrame(rows)
            df["record_date"] = pd.to_datetime(df["record_date"], format="%Y%m%d", errors="coerce")
            df["amt"] = df["per_sto_divi_amt"].map(_num)
            df["face"] = df["face_val"].map(_num)
            df = df.dropna(subset=["record_date"]).sort_values("record_date")
            df = df.drop_duplicates(["record_date", "divi_kind"], keep="last")
            face_now = df["face"].replace(0, np.nan).dropna()
            face_now = face_now.iloc[-1] if len(face_now) else NAN
            ratio = (face_now / df["face"].replace(0, np.nan)).fillna(1.0) if pd.notna(face_now) else 1.0
            df["dps"] = df["amt"] * ratio
            df = df[df["dps"] > 0]
            if df.empty:
                continue
            closing_late = (df["divi_kind"] == "결산") & (df["record_date"].dt.month <= 4)
            df["fy"] = df["record_date"].dt.year - closing_late.astype(int)
            df["pay_date"] = pd.to_datetime(df["divi_pay_dt"], format="%Y/%m/%d", errors="coerce")
            df["high_div"] = df.get("high_divi_gb", "").eq("Y")
            out[r["code"]] = df[["record_date", "fy", "divi_kind", "dps", "pay_date", "high_div"]] \
                .rename(columns={"divi_kind": "kind"}).reset_index(drop=True)
    return out


def mark_specials(p: pd.DataFrame, f: int) -> pd.DataFrame:
    """특별배당 표시 — 연 2회 이상 지급 종목에서 (직전 f+1회 최대값의 2배) 와 (1년 전 같은 회차의 2배)를 모두 넘는 회차.
    최대값·같은 회차 기준이라 작은 중간배당 + 큰 결산배당 구조나 소폭 인상은 특별배당으로 잡히지 않는다.
    1년 뒤 같은 회차가 절반 이상으로 유지되면 인상으로 본다 (최신 회차는 확인 전까지 특별배당 취급 — 배당률 보수적).
    연 1회 지급은 표시하지 않는다 (급증과 특별배당을 구분할 수 없음 → Div_Jump로 따로 알림)."""
    p = p.copy()
    if f < 2 or len(p) < 3:
        p["special"] = False
        p["dps_reg"] = p["dps"]
        return p
    prior = p["dps"].rolling(f + 1, min_periods=2).max().shift(1)
    slot = p["dps"].shift(f).fillna(0.0)
    nxt = p["dps"].shift(-f)   # 1년 뒤 같은 회차 — 그 수준이 유지됐으면 인상이지 특별배당이 아니다
    big = (p["dps"] > 2 * prior) & (p["dps"] > 2 * slot)
    p["special"] = (big & (nxt.isna() | (nxt < 0.5 * p["dps"]))).fillna(False)
    # 특별배당 회차도 정기분은 남긴다 (정기 + 특별을 한 회차에 준 경우) — 정기분 = 1년 전 같은 회차, 없으면 직전 최대값
    p["dps_reg"] = p["dps"].where(~p["special"], slot.where(slot > 0, prior))
    return p


def rate_at(p: pd.DataFrame, t: pd.Timestamp) -> float:
    """t 시점 연간 배당 = max(마지막 완결 회계연도 합계, 다음 회계연도 지금까지 합계). 특별배당 제외.
    완결 연도 = 마지막 회차가 결산이면 그 해, 아니면 그 전해 — 분기·중간배당을 새로 시작한 회사도 과소평가하지 않는다."""
    k = p[p["record_date"] <= t]
    if k.empty:
        return NAN
    last = k.iloc[-1]
    done = int(last["fy"]) if last["kind"] == "결산" else int(last["fy"]) - 1
    return float(max(k.loc[k["fy"] == done, "dps_reg"].sum(), k.loc[k["fy"] == done + 1, "dps_reg"].sum()))


def annual_dps(p: pd.DataFrame, last_fy: int) -> pd.Series:
    """회계연도별 정기 DPS 합계 (특별배당 초과분 제외), 첫 지급 연도 ~ last_fy (빈 해 = 0)."""
    a = p[p["fy"] <= last_fy].groupby("fy")["dps_reg"].sum()
    if a.empty:
        return a
    return a.reindex(range(int(a.index.min()), last_fy + 1), fill_value=0.0)


def payments_per_fy(p: pd.DataFrame, last_fy: int) -> int:
    counts = p[(p["fy"] > last_fy - 3) & (p["fy"] <= last_fy)].groupby("fy").size()
    return max(int(round(counts.median())), 1) if len(counts) else 1


def dividend_history(a: pd.Series, last_fy: int) -> dict:
    """연간 DPS로 성장·삭감·연속 연수·위기 판정. 삭감 = 전년 대비 −10% 초과 (전년이 특별배당이면 제외)."""
    out = {"DPS_FY": NAN, "Div. Growth": NAN, "Div. Growth 5Y": NAN, "Div_CAGR_5Y_Peak": NAN,
           "Div. Gr. Years": NAN, "Div. Years": NAN, "Div_Cut_Detected": False, "Div_Last_Cut_Year": NAN,
           "Div_Jump": False, "Crisis_Passed": "", "Crisis_Count": NAN, "Div_History_From": NAN, "DPS_History": ""}
    if a.empty or last_fy not in a.index:
        return out
    g = lambda y: float(a.get(y, NAN))  # noqa: E731
    out["Div_History_From"] = int(a.index.min())
    out["DPS_FY"] = g(last_fy)
    out["DPS_History"] = " ".join(f"{y}:{g(y):,.0f}" for y in range(last_fy - 5, last_fy + 1) if y in a.index)
    if g(last_fy - 1) > 0:
        out["Div. Growth"] = g(last_fy) / g(last_fy - 1) - 1
        out["Div_Jump"] = g(last_fy) > AppConfig.KR_DIV_JUMP_RATIO * g(last_fy - 1)
    out["Div. Growth 5Y"] = _cagr(g(last_fy), g(last_fy - 5), 5)
    peak = a.loc[last_fy - 9:last_fy - 5]
    out["Div_CAGR_5Y_Peak"] = _cagr(g(last_fy), peak.max() if len(peak) else NAN, 5)

    cuts = []
    for y in a.index[1:]:
        prev = g(y - 1)
        if prev <= 0:
            continue
        nb = [g(k) for k in (y - 2, y - 1, y) if k in a.index]
        med = float(np.median(nb)) if len(nb) == 3 else 0.0
        special_prev = med > 0 and prev > 1.5 * med
        if g(y) < (1 - CUT) * prev and not special_prev:
            cuts.append(int(y))
    if cuts:
        out["Div_Last_Cut_Year"] = max(cuts)
        out["Div_Cut_Detected"] = max(cuts) >= last_fy - 4

    # 무삭감 연수: 마지막 삭감(또는 무배당) 이후 연속 지급 연수
    years = 0
    for y in range(last_fy, int(a.index.min()) - 1, -1):
        if g(y) <= 0 or y in cuts:
            break
        years += 1
    out["Div. Years"] = years
    # 연속 증가 연수: 전년보다 많았던 해가 이어진 횟수
    gr = 0
    for y in range(last_fy, int(a.index.min()), -1):
        if g(y - 1) > 0 and g(y) > g(y - 1):
            gr += 1
        else:
            break
    out["Div. Gr. Years"] = gr

    passed, tested = [], 0
    for label, (base, tests) in AppConfig.KR_CRISIS_YEARS.items():
        if base < a.index.min() or max(tests) > last_fy:
            continue
        tested += 1
        if g(base) > 0 and all(g(t) >= (1 - CUT) * g(base) for t in tests):
            passed.append(label)
    out["Crisis_Passed"] = ", ".join(passed)
    out["Crisis_Count"] = len(passed) if tested else NAN
    return out


def yield_band(close: pd.Series, p: pd.DataFrame, f: int) -> dict:
    """일별 배당률 = 종가 / 그날 알려진 연간 배당(rate_at, 기준일 기준). 5년 백분위·평균·최저·최고."""
    out = {"Yield_TTM": NAN, "Yield_Pctl_5Y": NAN}
    for s in ("avg", "min", "max"):
        out[f"Trainling_5Y_{s}_dividend_yield"] = NAN
    if close.empty or p.empty:
        return out
    events = sorted(p["record_date"].unique())
    annual = pd.Series([rate_at(p, t) for t in events], index=pd.DatetimeIndex(events))
    idx = annual.reindex(annual.index.union(close.index)).ffill().reindex(close.index)
    last_pay = pd.Series(annual.index, index=annual.index)
    last_pay = last_pay.reindex(last_pay.index.union(close.index)).ffill().reindex(close.index)
    idx[(close.index - last_pay) > suspension_gap(f)] = 0.0
    yld = (idx / close).dropna()
    if yld.empty:
        return out
    out["Yield_TTM"] = round(float(yld.iloc[-1]), 5)
    w = yld[yld.index >= yld.index[-1] - pd.DateOffset(years=5)]
    if len(w) and (w.index[-1] - w.index[0]).days >= 3 * 365:
        out["Trainling_5Y_avg_dividend_yield"] = round(float(w.mean()), 5)
        out["Trainling_5Y_min_dividend_yield"] = round(float(w.min()), 5)
        out["Trainling_5Y_max_dividend_yield"] = round(float(w.max()), 5)
        out["Yield_Pctl_5Y"] = round(float((w < w.iloc[-1]).mean() * 100), 1)
    return out


# ---------------------------------------------------------------------------
# DART
# ---------------------------------------------------------------------------

def _dart_records(api: str):
    with (DART_DIR / "raw.jsonl").open(encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r["api"] == api and r.get("status") == "000" and r.get("reprt") == "11011":
                yield r


def load_alot() -> dict:
    """{corp_code: {fy: {payout_cons, payout_sep, div_total, ni_sep}}} — 사업보고서 당기 값 우선."""
    out = {}
    for r in sorted(_dart_records("alotMatter"), key=lambda r: r["year"]):
        y = int(r["year"])
        d = out.setdefault(r["corp_code"], {})
        for it in r["list"]:
            se = it.get("se", "")
            key = ("payout_cons" if se.startswith("(연결)현금배당성향") else
                   "payout_sep" if se.startswith("(별도)현금배당성향") or se.startswith("현금배당성향") else
                   "div_total" if se.startswith("현금배당금총액") else
                   "ni_sep" if se.startswith("(별도)당기순이익") else None)
            if not key:
                continue
            for col, yy in (("thstrm", y), ("frmtrm", y - 1), ("lwfr", y - 2)):
                v = _num(it.get(col))
                if pd.isna(v):
                    continue
                cur = d.setdefault(yy, {})
                if col == "thstrm" or key not in cur:   # 최신 보고서의 당기 값이 최우선
                    cur[key] = v
    return out


_FIN_IDS = {
    "rev": ["ifrs-full_Revenue"],
    "op": ["dart_OperatingIncomeLoss"],
    "ni": ["ifrs-full_ProfitLossAttributableToOwnersOfParent", "ifrs-full_ProfitLoss"],
    "ocf": ["ifrs-full_CashFlowsFromUsedInOperatingActivities"],
    "capex_ppe": ["ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],
    "capex_int": ["ifrs-full_PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities"],
    "divpaid": ["ifrs-full_DividendsPaidClassifiedAsFinancingActivities",
                "ifrs-full_DividendsPaidClassifiedAsOperatingActivities"],
    "intpaid": ["ifrs-full_InterestPaidClassifiedAsOperatingActivities",
                "ifrs-full_InterestPaidClassifiedAsFinancingActivities"],
    "da": ["ifrs-full_AdjustmentsForDepreciationAndAmortisationExpense",
           "ifrs-full_AdjustmentsForDepreciationExpense", "ifrs-full_AdjustmentsForAmortisationExpense"],
    "cash": ["ifrs-full_CashAndCashEquivalents"],
    "stdep": ["dart_ShortTermDepositsNotClassifiedAsCashEquivalents",
              "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"],
}
_STMT = {"rev": ("IS", "CIS"), "op": ("IS", "CIS"), "ni": ("IS", "CIS"), "cash": ("BS",), "stdep": ("BS",)}
_SUM_ALL = {"da", "divpaid", "intpaid"}   # 여러 계정이 함께 있으면 더한다 (예: 감가상각비 + 상각비)


def _statement_items(lst: list) -> dict:
    """한 보고서 → {item: {col: value}} (col = thstrm/frmtrm)."""
    out = {}
    for item, ids in _FIN_IDS.items():
        stmts = _STMT.get(item, ("CF",))
        rows = [it for it in lst if it.get("sj_div") in stmts and it.get("account_id") in ids
                and it.get("account_detail", "-") in ("-", "")]
        if not rows:
            continue
        if item not in _SUM_ALL:   # 첫 번째로 나오는 우선순위 계정만
            first = next(i for i in ids if any(r["account_id"] == i for r in rows))
            rows = [next(r for r in rows if r["account_id"] == first)]
        else:
            seen, uniq = set(), []
            for r in rows:
                if r["account_id"] not in seen:
                    seen.add(r["account_id"]); uniq.append(r)
            rows = uniq
        for col in ("thstrm", "frmtrm"):
            vals = [_num(r.get(f"{col}_amount")) for r in rows]
            vals = [v for v in vals if pd.notna(v)]
            if vals:
                out.setdefault(item, {})[col] = sum(abs(v) if item in _SUM_ALL else v for v in vals)
    # 차입금·사채·리스부채 (재무상태표, 이름 기준)
    debt = {}
    for it in lst:
        nm = str(it.get("account_nm", ""))
        if it.get("sj_div") != "BS" or it.get("account_detail", "-") not in ("-", ""):
            continue
        if ("차입금" in nm or nm.endswith("사채") or "리스부채" in nm) and "대여" not in nm and "할인" not in nm:
            for col in ("thstrm", "frmtrm"):
                v = _num(it.get(f"{col}_amount"))
                if pd.notna(v):
                    debt[col] = debt.get(col, 0.0) + v
    if debt:
        out["debt"] = debt
    return out


def load_financials() -> dict:
    """{corp_code: {fy: {item: value}}} — 최신 보고서 값이 옛 보고서의 전기 값보다 우선."""
    out = {}
    for r in sorted(_dart_records("fnlttSinglAcntAll"), key=lambda r: r["year"]):
        y = int(r["year"])
        d = out.setdefault(r["corp_code"], {})
        for item, cols in _statement_items(r["list"]).items():
            for col, yy in (("thstrm", y), ("frmtrm", y - 1)):
                if col in cols:
                    d.setdefault(yy, {})[item] = cols[col]
    return out


def financial_metrics(fin: dict, last_fy: int) -> dict:
    out = {"FCF_Dividend_Ratio": NAN, "OCF_Dividend_Ratio": NAN, "Net_Debt_EBITDA": NAN,
           "Interest_Coverage": NAN, "Revenue_CAGR_3Y": NAN, "EPS_CAGR_3Y": NAN,
           "Revenue_Decline_Years": NAN, "EPS_CV": NAN, "Fin_FY": NAN}
    if not fin:
        return out
    fy = max(y for y in fin if y <= last_fy) if any(y <= last_fy for y in fin) else None
    if fy is None:
        return out
    out["Fin_FY"] = fy
    v = lambda y, k: fin.get(y, {}).get(k, NAN)  # noqa: E731
    yrs = [y for y in (fy - 2, fy - 1, fy) if y in fin]
    ocf = [v(y, "ocf") for y in yrs]
    capex = [np.nansum([v(y, "capex_ppe"), v(y, "capex_int")]) for y in yrs]
    div = [v(y, "divpaid") for y in yrs]
    if yrs and not any(pd.isna(x) for x in ocf + div) and sum(div) > 0:
        out["OCF_Dividend_Ratio"] = round(sum(ocf) / sum(div), 3)
        out["FCF_Dividend_Ratio"] = round((sum(ocf) - sum(capex)) / sum(div), 3)

    op, da = v(fy, "op"), v(fy, "da")
    debt = v(fy, "debt")
    cash = np.nansum([v(fy, "cash"), v(fy, "stdep")])
    if pd.notna(op):
        net_debt = (0.0 if pd.isna(debt) else debt) - cash
        if pd.notna(da):
            ebitda = op + da
            out["Net_Debt_EBITDA"] = round(net_debt / ebitda, 2) if ebitda > 0 else 99.0
        elif net_debt <= 0 and op > 0:
            out["Net_Debt_EBITDA"] = round(net_debt / op, 2)   # 순현금이면 감가상각 없이도 판정 가능
        ip = v(fy, "intpaid")
        if pd.notna(ip) and ip > 0:
            out["Interest_Coverage"] = round(op / ip, 2)

    rev = [v(y, "rev") for y in range(fy - 3, fy + 1)]
    ni = [v(y, "ni") for y in range(fy - 3, fy + 1)]
    out["Revenue_CAGR_3Y"] = _cagr(rev[-1], rev[0], 3)
    out["EPS_CAGR_3Y"] = _cagr(ni[-1], ni[0], 3)
    if not any(pd.isna(x) for x in rev[-2:]):
        n = 0
        for i in range(len(rev) - 1, 0, -1):
            if pd.notna(rev[i]) and pd.notna(rev[i - 1]) and rev[i] < rev[i - 1]:
                n += 1
            else:
                break
        out["Revenue_Decline_Years"] = n
    nis = [x for x in ni if pd.notna(x)]
    if len(nis) >= 3 and np.mean(nis) > 0:
        out["EPS_CV"] = round(float(np.std(nis) / np.mean(nis)), 3)
    return out


def load_cancelled_shares() -> dict:
    """{corp_code: {fy: 소각 주식 수(보통주)}} — 자기주식 현황 '총계' 행의 change_qy_incnr."""
    out = {}
    for r in _dart_records("tesstkAcqsDspsSttus"):
        for it in r["list"]:
            if it.get("stock_knd") == "보통주" and it.get("acqs_mth1") == "총계":
                v = _num(it.get("change_qy_incnr"))
                out.setdefault(r["corp_code"], {})[int(r["year"])] = 0.0 if pd.isna(v) else v
    return out


# ---------------------------------------------------------------------------
# 주가
# ---------------------------------------------------------------------------

def yf_symbol(code: str, market: str) -> str:
    return f"{code}.{'KQ' if str(market).lower() == 'kosdaq' else 'KS'}"


def download_prices(symbols: list, chunk: int = 80) -> pd.DataFrame:
    """yfinance 6년 일봉 (auto_adjust=False) → long DataFrame[symbol, date, Open..Volume]. 오늘 받은 캐시는 재사용."""
    if PRICE_FILE.exists() and pd.Timestamp(PRICE_FILE.stat().st_mtime, unit="s").date() == pd.Timestamp.now().date():
        cached = pd.read_parquet(PRICE_FILE)
        if set(symbols) <= set(cached["symbol"].unique()):
            return cached
    import yfinance as yf
    parts = []
    for i in range(0, len(symbols), chunk):
        batch = symbols[i:i + chunk]
        d = yf.download(batch, period="6y", auto_adjust=False, actions=False, progress=False,
                        group_by="ticker", threads=True)
        for s in batch:
            if s not in d.columns.get_level_values(0):
                continue
            h = d[s].dropna(subset=["Close"])
            if len(h):
                parts.append(h.assign(symbol=s).reset_index().rename(columns={"Date": "date"}))
        print(f"  주가 {min(i + chunk, len(symbols))}/{len(symbols)}", flush=True)
    out = pd.concat(parts, ignore_index=True)
    PRICE_FILE.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(PRICE_FILE, index=False)
    return out


# ---------------------------------------------------------------------------
# 조립
# ---------------------------------------------------------------------------

def sector_group(code: str, name: str, sector: str) -> str:
    """KRX 업종 + 이름 → KR_SECTOR_RULES 키."""
    name, sector = str(name), str(sector)
    if "리츠" in name:
        return "kr_reit"
    if sector == "은행" or name.endswith("금융지주") and name != "한국금융지주" \
            or name in ("KB금융", "신한지주"):
        return "kr_bank"
    if sector in ("보험", "증권", "금융") or name in ("한국금융지주", "삼성카드"):
        return "kr_financial"
    if sector == "기타금융":
        return "kr_holding"
    if code in AppConfig.KR_TELECOM_CODES:
        return "kr_telecom"
    if sector == "전기·가스":
        return "kr_utility"
    if sector in AppConfig.KR_CYCLICAL_SECTORS:
        return "kr_cyclical"
    return "kr_general"


PAY_FREQ = {1: "연1회", 2: "반기", 4: "분기"}


def build(save: bool = True) -> pd.DataFrame:
    today = pd.Timestamp.now().normalize()
    last_fy = last_fiscal_year(today)
    try:
        macro = refresh_kr_macro()
        print(f"거시: 10년물 3Y 평균 {macro['treasury_10y_ma']:.2%} · CPI 5Y {macro['cpi_annualized']:.2%}")
    except Exception as e:   # 거시 실패는 치명적이지 않다 — 이전 파일/기본값 사용
        print(f"⚠ ECOS 갱신 실패, 이전 값 사용: {e}")

    uni = load_universe_file()
    kis = load_kis_payments()
    alot, fins, cancels = load_alot(), load_financials(), load_cancelled_shares()
    uni["yf"] = [yf_symbol(c, m) for c, m in zip(uni["code"], uni["market"])]
    prices = download_prices(uni["yf"].tolist())
    by_sym = {s: g.set_index("date").sort_index() for s, g in prices.groupby("symbol")}

    pref = uni[uni["is_pref"]]
    commons = uni[~uni["is_pref"]]
    rows = []
    for _, u in commons.iterrows():
        code, cc = u["code"], u["corp_code"]
        group = sector_group(code, u["name"], u["sector"])
        hist = by_sym.get(u["yf"])
        price = float(hist["Close"].iloc[-1]) if hist is not None and len(hist) else float(u["close"])
        marcap = float(u["marcap"]) * price / float(u["close"]) if u["close"] else float(u["marcap"])
        shares = float(u["marcap"]) / float(u["close"]) if u["close"] else NAN
        p = kis.get(code, pd.DataFrame(columns=["record_date", "fy", "kind", "dps", "pay_date", "high_div"]))
        f = payments_per_fy(p, last_fy) if len(p) else 1
        p = mark_specials(p, f)
        a = annual_dps(p, last_fy) if len(p) else pd.Series(dtype=float)
        # KRX 스냅샷 DPS와 대조: 우리 값이 1.3배 이상 크면 최근 무상증자·분할 미반영 → 이력 전체를 KRX 기준으로 축소
        krx_dps, conflict = float(u["dps"]), False
        if len(a) and a.get(last_fy, 0) > 0 and krx_dps > 0:
            k = a[last_fy] / krx_dps
            if k >= 1.3:
                p = p.assign(dps=p["dps"] / k, dps_reg=p["dps_reg"] / k)
                a = annual_dps(p, last_fy)
            conflict = not (0.77 <= a[last_fy] / krx_dps <= 1.3)
        rate = rate_at(p, today) if len(p) else NAN
        rec = {
            "Symbol": code, "Company Name": u["name"], "Market": u["market"], "Sector": u["sector"],
            "Industry": "", "Sector_Group": group, "Price": price, "Market Cap": marcap,
            "Amount20": u["amount20"], "PBR": u["pbr"], "Trailing_EPS": u["eps"],
            "ROE": (u["eps"] / u["bps"] * 100) if u["bps"] and u["bps"] > 0 else NAN,
            "DPS": rate, "Div. Yield": rate / price if price and pd.notna(rate) else NAN,
            "Payout Freq.": PAY_FREQ.get(f, f"연{f}회"), "Payments_Per_Year": f,
            "Last_FY": last_fy, "Div_Data_Conflict": conflict,
            "Div_Special_Count": int(p["special"].sum()) if len(p) else 0,
        }
        rec.update(dividend_history(a, last_fy))
        rec["Yield_Prev_FY"] = (a.get(last_fy - 1, NAN) / price) if len(a) and price else NAN
        if len(p):
            reg = p.dropna(subset=["pay_date"])
            last = reg[reg["pay_date"] > reg["pay_date"].max() - pd.Timedelta(days=365)] if len(reg) else reg
            sched = last.groupby(last["pay_date"].dt.month)["dps_reg"].sum()
            rec["Pay_Months"] = " ".join(str(int(m)) for m in sched.index)
            # 지급월:주당 금액 (마지막 지급일부터 1년 안의 정기배당) — 포트폴리오·목표 설계의 월별 현금흐름용
            rec["Pay_Schedule"] = " ".join(f"{int(m)}:{v:g}" for m, v in sched.items())
            rec["High_Div_Tax"] = bool(last["high_div"].any())
            last_pay = p["record_date"].max()
            rec["Div_Last_Pay_Date"] = last_pay.strftime("%Y-%m-%d")
            rec["Div_Suspended"] = bool((today - last_pay) > suspension_gap(f))
        else:
            rec.update({"Pay_Months": "", "Pay_Schedule": "", "High_Div_Tax": False, "Div_Last_Pay_Date": "", "Div_Suspended": False})
        if hist is not None and len(hist):
            rec.update(yield_band(hist["Close"], p, f))
            rec.update(timing_metrics(hist))
        # 배당성향: 지주사는 별도 기준
        ad = alot.get(cc, {}).get(last_fy, {})
        if group == "kr_holding" and ad.get("div_total") and ad.get("ni_sep", 0) > 0:
            payout = ad["div_total"] / ad["ni_sep"]
        else:
            payout = ad.get("payout_cons", ad.get("payout_sep", NAN)) / 100
        rec["Payout Ratio"] = payout if pd.notna(payout) and payout > 0 else NAN
        rec.update(financial_metrics(fins.get(cc, {}), last_fy))
        canc = cancels.get(cc, {}).get(last_fy, NAN)
        rec["Net_Buyback_Yield"] = canc / shares if pd.notna(canc) and shares else NAN
        # 우선주
        pr = pref[pref["common_code"] == code]
        if len(pr):
            pc = pr.iloc[0]
            ph = by_sym.get(pc["yf"])
            pp = kis.get(pc["code"])
            pprice = float(ph["Close"].iloc[-1]) if ph is not None and len(ph) else float(pc["close"])
            prate = rate_at(mark_specials(pp, payments_per_fy(pp, last_fy)), today) if pp is not None else NAN
            rec["Pref_Code"], rec["Pref_Name"] = pc["code"], pc["name"]
            rec["Pref_Yield"] = prate / pprice if pprice and pd.notna(prate) else NAN
        rows.append(rec)

    df = pd.DataFrame(rows)
    if save:
        df.to_csv(FINAL_FILE, index=False, encoding="utf-8-sig")
        LAST_UPDATED_FILE.write_text(datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"))
    return df


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    d = build()
    print(f"저장: {FINAL_FILE} ({len(d)}종목)")
    na = d[["Div. Yield", "Div. Years", "Payout Ratio", "FCF_Dividend_Ratio", "Net_Debt_EBITDA",
            "Interest_Coverage", "Yield_Pctl_5Y", "RSI_14"]].isna().mean().round(2)
    print("결측 비율:\n" + na.to_string())
