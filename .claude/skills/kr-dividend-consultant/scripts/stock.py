"""
개별 종목 분석 (한국): universe row -> grade detail, cut/crisis, valuation/timing,
gate result per track, action, alerts, checklist keys.

usage: stock.py 005930 [KT&G 기아 ...]   (6자리 코드 또는 종목명, 우선주는 보통주로)
"""

import argparse

import pandas as pd

from _common import (AppConfig, action, alerts, clean, emit, freshness, gate_report, load_universe, macro,
                     resolve, screen)

FIELDS = {
    'profile': ['Symbol', 'Company Name', 'Market', 'Sector', 'Group_Label', 'Market Cap', 'Price', 'PBR',
                'Payout Freq.', 'Pay_Months', 'Pay_Schedule', 'Pref_Code', 'Pref_Name', 'Pref_Yield'],
    'dividend': ['DPS', 'DPS_FY', 'Last_FY', 'Div. Yield', 'Yield_Prev_FY', 'Div. Growth', 'Div. Growth 5Y',
                 'Div_CAGR_5Y_Adj', 'Div. Gr. Years', 'Div. Years', 'Div_History_From', 'DPS_History',
                 'Payout Ratio', 'chowder_number', 'Shareholder_Yield', 'Net_Buyback_Yield', 'High_Div_Tax'],
    'safety': ['Safety_Grade', 'Safety_Score', 'Safety_Detail', 'Div_Coverage', 'Coverage_Basis',
               'FCF_Dividend_Ratio', 'OCF_Dividend_Ratio', 'Net_Debt_EBITDA', 'Interest_Coverage', 'EPS_CV', 'Fin_FY'],
    'fundamentals': ['Trailing_EPS', 'ROE', 'Revenue_CAGR_3Y', 'EPS_CAGR_3Y', 'Revenue_Decline_Years',
                     'Growth_Badge', 'EPS_Alert'],
    'cut_crisis': ['Cut_Flag', 'Div_Cut_Detected', 'Div_Last_Cut_Year', 'Div_Suspended', 'Div_Last_Pay_Date',
                   'Div_Special_Count', 'Div_Jump', 'Div_Data_Conflict', 'Crisis_Passed', 'Crisis_Count'],
    'valuation': ['Valuation', 'Yield_Trap', 'Yield_TTM', 'Yield_Pctl_5Y', 'Trainling_5Y_avg_dividend_yield',
                  'Trainling_5Y_min_dividend_yield', 'Trainling_5Y_max_dividend_yield'],
    'timing': ['Timing_Signal', 'Price_vs_MA20', 'RSI_14', 'MFI_14', 'Timing_As_Of'],
}


def checklist(r) -> list:
    """정성 점검 항목 (docs/kr_design.md §4·§8, 기준서 §11) — 키 + 이유."""
    out = []
    g = r.get('Sector_Group')
    if not str(r.get('Growth_Badge') or ''):
        out.append({'key': '실적 방향', 'why': '매출·이익 동반 성장 배지 없음'})
    cc = pd.to_numeric(r.get('Crisis_Count'), errors='coerce')
    if pd.isna(cc):
        out.append({'key': '위기 이력', 'why': f"배당 이력이 {int(r['Div_History_From'])}년부터라 2008·2020 검증 불가"
                    if pd.notna(r.get('Div_History_From')) else '배당 이력 없음'})
    elif cc < len(AppConfig.KR_CRISIS_YEARS):
        out.append({'key': '위기 이력', 'why': f'위기 {int(cc)}/{len(AppConfig.KR_CRISIS_YEARS)}회 무삭감'})
    if pd.to_numeric(r.get('Div. Years'), errors='coerce') < 5:
        out.append({'key': '짧은 무삭감 이력', 'why': f"무삭감 {int(r['Div. Years'])}년"})
    if pd.to_numeric(r.get('Div. Yield'), errors='coerce') > 0.10:
        out.append({'key': '초고배당', 'why': '배당률 10% 초과 — 지속성 확인'})
    if bool(r.get('Div_Jump')):
        out.append({'key': '배당 급증', 'why': '최근 회계연도 DPS가 전년의 1.5배 초과 — 일회성 여부·분리과세 요건 맞춤 인상인지 확인'})
    if str(r.get('EPS_Alert') or ''):
        out.append({'key': '배당성장 > 이익성장', 'why': '배당성향 상승으로 만든 성장'})
    if bool(r.get('Div_Data_Conflict')):
        out.append({'key': '데이터 불일치', 'why': 'KIS 배당일정과 KRX 주당배당금이 다름 — 무상증자·누락 확인'})
    if g == 'kr_holding':
        out.append({'key': '지주사', 'why': '배당 재원 = 자회사 배당수입, 배당성향은 별도 기준, 지주사 할인'})
    if g in ('kr_bank', 'kr_financial'):
        out.append({'key': '금융', 'why': '밸류업 주주환원율 목표·자본비율(CET1·K-ICS)·자사주 소각 계획'})
    if g == 'kr_utility':
        out.append({'key': '유틸리티', 'why': '요금 규제 — 적자·무배당 반복 이력'})
    if g == 'kr_cyclical':
        out.append({'key': '경기민감', 'why': '이익 변동 큼 — 업황 고점 배당 주의'})
    pref, yld = pd.to_numeric(r.get('Pref_Yield'), errors='coerce'), pd.to_numeric(r.get('Div. Yield'), errors='coerce')
    if pd.notna(pref) and pd.notna(yld) and pref > yld:
        out.append({'key': '우선주 대안', 'why': f"{r.get('Pref_Name')} 배당률 {pref:.1%} > 보통주 {yld:.1%} — 의결권·유동성 차이"})
    if pd.to_numeric(r.get('PBR'), errors='coerce') < 1:
        out.append({'key': '저PBR', 'why': 'PBR 1 미만 — 기업가치 제고(밸류업) 계획 공시 여부'})
    return out


def analyze(token, uni, ranked):
    idx = resolve(token, uni)
    if idx is None:
        return {'query': token, 'error': '유니버스(시총 1,000억·거래대금 5억·배당 지급)에서 찾지 못함 — 코드·이름 확인'}
    r = uni.loc[idx]
    sym = r['Symbol']
    out = {'query': token, 'symbol': sym, 'name': r['Company Name']}
    for grp, cols in FIELDS.items():
        out[grp] = {c: clean(r.get(c)) for c in cols if c in r.index}
    out['tracks'] = {}
    for t in ('high', 'growth'):
        g = gate_report(r, t)
        rank = ranked[t]
        hit = rank.index[rank['Symbol'] == sym]
        g['rank'] = int(rank.index.get_loc(hit[0]) + 1) if len(hit) else None
        g['of'] = len(rank)
        g['score'] = clean(rank.loc[hit[0], 'Score']) if len(hit) else None
        out['tracks'][t] = g
    out['action'] = action(r)
    out['alerts'] = alerts(r)
    out['checklist'] = checklist(r)
    return out


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('symbols', nargs='+')
    a = ap.parse_args()
    uni = load_universe()
    ranked = {t: screen(uni, t).reset_index(drop=True) for t in ('high', 'growth')}
    emit({
        'mode': 'stock',
        'market': 'KR',
        'freshness': freshness(uni),
        'macro': macro(),
        'stocks': [analyze(s, uni, ranked) for s in a.symbols],
    })
