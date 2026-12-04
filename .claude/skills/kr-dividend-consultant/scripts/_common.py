"""
Shared helpers for the kr-dividend-consultant skill scripts (Korean stocks).

Same contract as the US dividend-consultant skill: every script prints one
JSON object; gates, grades, action labels, weights and flags are decided here
or in the app modules, and the skill only reads and explains them.

Shared with the US skill (imported, not copied, so the two cannot drift):
action(), cap_weights(), clean(), records(), emit(), GATE_COLS, _NEUTRAL.
"""

import importlib.util
import math
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
os.chdir(REPO)
sys.path.insert(0, str(REPO))
try:
    sys.stdout.reconfigure(encoding='utf-8')
except Exception:
    pass

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from config import AppConfig  # noqa: E402
from modules.data_processor import calculate_composite_score, filter_stocks  # noqa: E402
from modules.kr.macro import load_kr_macro  # noqa: E402
from modules.kr.metrics import LAST_UPDATED_FILE  # noqa: E402
from modules.kr.processor import load_prepared  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    'us_common', REPO / '.claude/skills/dividend-consultant/scripts/_common.py')
us = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(us)
action, cap_weights, clean, records, emit = us.action, us.cap_weights, us.clean, us.records, us.emit
BUYABLE = us.BUYABLE

NAN = np.nan
TAX = AppConfig.KR_DOMESTIC_DIVIDEND_TAX
HOLDINGS_FILE = REPO / 'holdings_kr.csv'
REBUILD_CMD = '.venv/Scripts/python.exe -m modules.kr.metrics'
SMALL_CAP_KRW = 500_000_000_000   # 5,000억 미만 = 소형주 주의
GROUP_LABEL = {'kr_general': '일반', 'kr_cyclical': '경기민감', 'kr_telecom': '통신', 'kr_utility': '유틸리티',
               'kr_bank': '은행·금융지주', 'kr_financial': '보험·증권·카드', 'kr_holding': '지주사', 'kr_reit': '리츠'}

# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


def load_universe() -> pd.DataFrame:
    """final_kr.csv with every derived column (ranks are universe-wide)."""
    df = load_prepared()
    df['Group_Label'] = df['Sector_Group'].map(GROUP_LABEL)
    return df


def freshness(uni: pd.DataFrame = None) -> dict:
    try:
        last = LAST_UPDATED_FILE.read_text().strip()
        age = (pd.Timestamp.now(tz='UTC') - pd.Timestamp(last.replace(' UTC', ''), tz='UTC')).total_seconds() / 86400
    except (OSError, ValueError):
        last, age = None, None
    timing = None
    if uni is not None and 'Timing_As_Of' in uni.columns:
        timing = pd.Series(uni['Timing_As_Of']).replace('', np.nan).dropna().astype(str).max() or None
    return {
        'last_updated_utc': last,
        'age_days': round(age, 1) if age is not None else None,
        'stale': age is None or age > AppConfig.KR_STALE_DATA_DAYS,
        'stale_after_days': AppConfig.KR_STALE_DATA_DAYS,
        'timing_as_of': timing,
        'fiscal_year': int(uni['Last_FY'].max()) if uni is not None and 'Last_FY' in uni.columns else None,
        'rebuild_cmd': REBUILD_CMD,
    }


def macro() -> dict:
    m = load_kr_macro()
    return {
        'treasury_10y_ma': m.get('treasury_10y_ma'),
        'treasury_10y_last': m.get('treasury_10y_last'),
        'rate_as_of': m.get('rate_as_of'),
        'cpi_annualized': m.get('cpi_annualized'),
        'cpi_as_of': m.get('cpi_as_of'),
        'fallback': m.get('source') == 'config_fallback',
    }


# ---------------------------------------------------------------------------
# Tracks (docs/kr_design.md §3)
# ---------------------------------------------------------------------------

def track_params(track: str) -> dict:
    """filter_stocks arguments. KR: Div. Gr. Years = 연속 증가, Div. Years = 무삭감 연수 (§1, §3)."""
    m = load_kr_macro()
    rate, cpi = m['treasury_10y_ma'], m['cpi_annualized']
    if track == 'high':
        return dict(min_yield=max(round(rate, 4), AppConfig.UNIVERSE_MIN_YIELD), payout_min=0.20, payout_max=0.70,
                    min_years=3, min_div_years=5, min_growth=0.0, min_growth_5y=round(cpi, 4), min_roe=0.0,
                    apply_chowder=False, min_market_cap=None)
    if track == 'growth':
        return dict(min_yield=AppConfig.UNIVERSE_MIN_YIELD, payout_min=0.15, payout_max=0.60,
                    min_years=5, min_div_years=10, min_growth=0.0, min_growth_5y=max(0.05, round(cpi, 4)),
                    min_roe=8.0, apply_chowder=True, min_market_cap=None)
    raise ValueError(f"unknown track: {track}")


TRACK_SCORE = us.TRACK_SCORE   # 고배당: 배당률 50·CAGR 25·커버리지 25 / 배당성장: CAGR 60·배당률 40


def screen(uni: pd.DataFrame, track: str, large_cap: bool = False, groups=None) -> pd.DataFrame:
    """Gate + score one track; sorted by score (desc). Adds 'Score'."""
    passed = filter_stocks(uni, **track_params(track))
    if large_cap:
        passed = passed[passed['Market Cap'] >= AppConfig.KR_GROWTH_MIN_MARCAP_KRW]
    if groups:
        passed = passed[passed['Sector_Group'].isin(groups) | passed['Group_Label'].isin(groups)]
    score_type, col, weights = TRACK_SCORE[track]
    passed = calculate_composite_score(passed, weights=weights, score_type=score_type)
    passed['Score'] = passed[col]
    return passed.sort_values('Score', ascending=False)


GATE_LABELS = {**us.GATE_COLS, 'Div. Gr. Years': '연속 증가 연수', 'Div. Years': '무삭감 연수'}


def gate_report(row: pd.Series, track: str, large_cap: bool = False) -> dict:
    """Which track gates one stock fails — each gate column tested alone through filter_stocks (US method)."""
    params = track_params(track)
    one = pd.DataFrame([row])
    base = {**params, 'apply_chowder': False}
    failed = []
    for c in GATE_LABELS:
        if c not in one.columns:
            one[c] = NAN
    for c, label in GATE_LABELS.items():
        t = one.copy()
        for other in GATE_LABELS:
            if other != c:
                t[other] = us._NEUTRAL.get(other, NAN)
        if filter_stocks(t, **base).empty:
            missing = pd.isna(pd.to_numeric(one[c], errors='coerce').iloc[0])
            failed.append(f'{label} (데이터 없음)' if missing else label)
    if params['apply_chowder'] and not bool(row.get('chowder_pass')):
        failed.append('Chowder Rule')
    if large_cap and not (row.get('Market Cap', 0) >= AppConfig.KR_GROWTH_MIN_MARCAP_KRW):
        failed.append('시가총액 10조')
    return {'passed': not failed, 'failed_gates': failed}


# ---------------------------------------------------------------------------
# Alerts (KR-specific, display only)
# ---------------------------------------------------------------------------

def alerts(r) -> list:
    out = []
    y = pd.to_numeric(r.get('Div. Yield'), errors='coerce')
    if y > 0.10:
        out.append('배당률 10% 초과')
    if bool(r.get('Div_Jump')):
        prev = pd.to_numeric(r.get('Yield_Prev_FY'), errors='coerce')
        out.append(f"최근 1년 배당 급증 (직전 연도 기준 배당률 {prev:.1%})" if pd.notna(prev) else '최근 1년 배당 급증')
    if bool(r.get('Div_Data_Conflict')):
        out.append('KRX 주당배당금과 불일치')
    if int(r.get('Div_Special_Count') or 0) > 0:
        out.append(f"특별배당 {int(r['Div_Special_Count'])}회 제외")
    if pd.to_numeric(r.get('Market Cap'), errors='coerce') < SMALL_CAP_KRW:
        out.append('시총 5,000억 미만')
    return out


def add_actions(df: pd.DataFrame) -> pd.DataFrame:
    acts = df.apply(action, axis=1)
    return df.assign(Action=acts.map(lambda a: a['label']),
                     Action_Reasons=acts.map(lambda a: ', '.join(a['reasons'])),
                     Alerts=df.apply(lambda r: ', '.join(alerts(r)), axis=1))


# ---------------------------------------------------------------------------
# Weight proposal (same rules as US: buyable labels, sector cap, income cap)
# ---------------------------------------------------------------------------

def propose_weights(cands: pd.DataFrame, n: int) -> pd.DataFrame:
    cap_sector = max(1, int(n * AppConfig.PORTFOLIO_MAX_SECTOR_VALUE_SHARE))
    picked, per_sector = [], {}
    for idx, r in cands.iterrows():
        if action(r)['label'] not in BUYABLE:
            continue
        s = str(r.get('Sector'))
        if per_sector.get(s, 0) >= cap_sector:
            continue
        picked.append(idx)
        per_sector[s] = per_sector.get(s, 0) + 1
        if len(picked) == n:
            break
    p = cands.loc[picked].copy()
    if p.empty:
        p['Weight'] = []
        return p
    p['Weight'] = p['Score'].clip(lower=1).astype(float)
    p['Sector_Label'] = p['Sector'].astype(str)
    return cap_weights(p)


# ---------------------------------------------------------------------------
# Lookup and holdings
# ---------------------------------------------------------------------------

def resolve(token: str, uni: pd.DataFrame):
    """6자리 코드 또는 종목명 → universe index (우선주 코드·이름은 보통주로). None이면 못 찾음."""
    t = str(token).strip()
    if not t:
        return None
    for col in ('Symbol', 'Pref_Code'):
        hit = uni.index[uni[col].astype(str) == t.zfill(6) if t.isdigit() else uni[col].astype(str) == t]
        if len(hit):
            return hit[0]
    names = uni['Company Name'].astype(str)
    norm = lambda s: s.replace(' ', '').upper()  # noqa: E731
    exact = uni.index[names.map(norm) == norm(t)]
    if len(exact):
        return exact[0]
    pref = uni.index[uni['Pref_Name'].astype(str).map(norm) == norm(t)]
    if len(pref):
        return pref[0]
    part = uni.index[names.map(norm).str.contains(norm(t), regex=False)]
    return part[0] if len(part) == 1 else None


def parse_holdings_text(text: str) -> dict:
    """'005930 100, KT&G 50' (코드 또는 이름 + 수량) → {token: shares}. 이름에 공백이 있으면 마지막 숫자가 수량."""
    out = {}
    for line in text.replace(',', '\n').replace(';', '\n').splitlines():
        parts = line.replace('\t', ' ').split()
        if len(parts) >= 2:
            try:
                q = float(parts[-1].replace('주', ''))
            except ValueError:
                continue
            tok = ' '.join(parts[:-1])
            out[tok] = out.get(tok, 0.0) + q
    return {s: q for s, q in out.items() if q > 0}


def load_holdings_file(path: Path = HOLDINGS_FILE) -> dict:
    """holdings_kr.csv: symbol(코드 또는 이름), shares."""
    if not Path(path).exists():
        return {}
    df = pd.read_csv(path, dtype={'symbol': str})
    df.columns = [c.strip().lower() for c in df.columns]
    out = {}
    for _, r in df.dropna(subset=['symbol', 'shares']).iterrows():
        k = str(r['symbol']).strip()
        out[k] = out.get(k, 0.0) + float(r['shares'])
    return {s: q for s, q in out.items() if q > 0}


def schedule(row) -> dict:
    """Pay_Schedule '4:566 8:374' → {4: 566.0, 8: 374.0} (주당, 최근 1년 정기배당)."""
    out = {}
    for part in str(row.get('Pay_Schedule') or '').split():
        m, _, v = part.partition(':')
        try:
            out[int(m)] = out.get(int(m), 0.0) + float(v)
        except ValueError:
            continue
    return out


def krw(v) -> str:
    """₩ + 억/만 표기 (리포트 보조용)."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return '—'
    if abs(v) >= 1e8:
        return f'₩{v / 1e8:,.2f}억'
    return f'₩{v / 1e4:,.0f}만'


STOCK_COLS = ['Symbol', 'Company Name', 'Sector', 'Group_Label', 'Market Cap', 'Price', 'DPS', 'Div. Yield',
              'Div_CAGR_5Y_Adj', 'Div. Growth', 'Div. Gr. Years', 'Div. Years', 'Payout Ratio', 'Div_Coverage',
              'Coverage_Basis', 'Safety_Grade', 'Safety_Score', 'Valuation', 'Yield_Pctl_5Y', 'Yield_Trap',
              'Timing_Signal', 'Crisis_Passed', 'Payout Freq.', 'Pay_Months', 'High_Div_Tax', 'Pref_Name',
              'Pref_Yield', 'PBR', 'Shareholder_Yield', 'Score']
