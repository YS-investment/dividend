"""
포트폴리오 진단·개선 (한국): income (KRW, 15.4%), monthly calendar, sector/grade
concentration, flags, per-holding action, rebalance targets, replacement candidates.

usage: portfolio.py [--text "005930 100, KT&G 50"] [--file holdings_kr.csv] [--alternatives 3]
                    [--other-income-krw 0]
  --text wins over --file; with neither, holdings_kr.csv in the repo root is used.
"""

import argparse
import sys

import pandas as pd

from _common import (AppConfig, BUYABLE, HOLDINGS_FILE, TAX, action, add_actions, emit, freshness,
                     load_holdings_file, load_universe, macro, parse_holdings_text, records, resolve, schedule,
                     screen)
from config import BacktestConfig

THRESHOLD = BacktestConfig.KR_FINANCIAL_INCOME_THRESHOLD_KRW
HOLD_LABEL = {'교체 검토': '교체 검토', '관찰': '보유·관찰', '관망': '보유 (추가매수 보류)',
              '분할매수': '보유 + 분할 추가매수', '매수 검토': '보유 + 추가매수 가능'}
HOLD_COLS = ['Symbol', 'Company Name', 'Sector', 'Group_Label', 'Shares', 'Price', 'Value', 'Value_Share',
             'Annual_Income', 'Income_Share', 'Yield_On_Price', 'Div_CAGR_5Y_Adj', 'Safety_Grade', 'Valuation',
             'Yield_Pctl_5Y', 'Timing_Signal', 'Cut_Flag', 'Div_Suspended', 'Yield_Trap', 'Crisis_Passed',
             'Pay_Months', 'High_Div_Tax', 'Action', 'Hold_Action', 'Action_Reasons', 'Alerts']
ALT_COLS = ['Symbol', 'Company Name', 'Sector', 'Group_Label', 'Div. Yield', 'Div_CAGR_5Y_Adj', 'Safety_Grade',
            'Valuation', 'Timing_Signal', 'Score', 'Track', 'Action', 'Alerts']


def diagnose(holdings: dict, uni: pd.DataFrame, other_income: float) -> dict:
    found, missing = [], []
    for tok, q in holdings.items():
        i = resolve(tok, uni)
        (missing if i is None else found).append(tok if i is None else (i, q))
    rows = []
    for i, q in found:
        r = uni.loc[i].copy()
        r['Shares'] = q
        rows.append(r)
    h = pd.DataFrame(rows).groupby('Symbol', as_index=False).agg(
        {**{c: 'first' for c in uni.columns if c != 'Symbol'}, 'Shares': 'sum'}) if rows else pd.DataFrame()
    if h.empty:
        return {'holdings': h, 'missing': missing}
    h['Value'] = h['Shares'] * h['Price']
    # 중단된 배당은 앞으로의 소득 0
    h['Annual_Income'] = (h['Shares'] * h['DPS'].fillna(0)).where(~h['Div_Suspended'].astype(bool), 0.0)
    h['Value_Share'] = h['Value'] / h['Value'].sum()
    tot_inc = h['Annual_Income'].sum()
    h['Income_Share'] = h['Annual_Income'] / tot_inc if tot_inc else 0.0
    h['Yield_On_Price'] = h['Annual_Income'] / h['Value']
    h = add_actions(h)
    h['Hold_Action'] = h['Action'].map(HOLD_LABEL)

    monthly = pd.Series(0.0, index=range(1, 13))
    for _, r in h.iterrows():
        if r['Div_Suspended']:
            continue
        for m, v in schedule(r).items():
            monthly[m] += v * r['Shares'] * (1 - TAX)
    sectors = h.groupby('Sector', as_index=False)[['Value', 'Annual_Income']].sum()
    sectors['Value_Share'] = sectors['Value'] / h['Value'].sum()
    sectors['Income_Share'] = sectors['Annual_Income'] / tot_inc if tot_inc else 0.0
    sectors = sectors.sort_values('Value', ascending=False)
    grades = h.groupby('Safety_Grade', as_index=False)['Annual_Income'].sum()
    grades['Income_Share'] = grades['Annual_Income'] / tot_inc if tot_inc else 0.0

    flags = []
    for _, r in h[h['Income_Share'] > AppConfig.PORTFOLIO_MAX_HOLDING_INCOME_SHARE].iterrows():
        flags.append(f"{r['Company Name']} 배당소득 비중 {r['Income_Share']:.0%} > {AppConfig.PORTFOLIO_MAX_HOLDING_INCOME_SHARE:.0%}")
    for _, s in sectors[sectors['Value_Share'] > AppConfig.PORTFOLIO_MAX_SECTOR_VALUE_SHARE].iterrows():
        flags.append(f"업종 {s['Sector']} 평가액 비중 {s['Value_Share']:.0%} > {AppConfig.PORTFOLIO_MAX_SECTOR_VALUE_SHARE:.0%}")
    weak = grades[grades['Safety_Grade'].isin(['D', 'F', 'N/A'])]['Income_Share'].sum()
    if weak > AppConfig.PORTFOLIO_MAX_WEAK_GRADE_INCOME_SHARE:
        flags.append(f"안전성 D/F/N/A 소득 비중 {weak:.0%} > {AppConfig.PORTFOLIO_MAX_WEAK_GRADE_INCOME_SHARE:.0%}")
    for _, r in h[h['Div_Suspended'].astype(bool)].iterrows():
        flags.append(f"{r['Company Name']} 배당 중단 (마지막 기준일 {r['Div_Last_Pay_Date']}) — 소득 0으로 계산")
    for _, r in h[h['Cut_Flag'].astype(bool) & ~h['Div_Suspended'].astype(bool)].iterrows():
        flags.append(f"{r['Company Name']} 최근 5년 삭감 ({int(r['Div_Last_Cut_Year'])})")
    empty = [m for m, v in monthly.items() if v == 0]
    if empty:
        flags.append(f"배당 없는 달: {', '.join(map(str, empty))}월")
    fin_total = tot_inc + other_income
    if fin_total > THRESHOLD:
        flags.append(f"금융소득 {fin_total / 1e4:,.0f}만 > 2,000만 — 금융소득종합과세 대상")
    if missing:
        flags.append(f"유니버스 밖 종목 제외: {', '.join(missing)}")

    summary = {
        'positions': len(h),
        'total_value_krw': h['Value'].sum(),
        'annual_income_krw': tot_inc,
        'after_tax_income_krw': tot_inc * (1 - TAX),
        'monthly_after_tax_krw': tot_inc * (1 - TAX) / 12,
        'portfolio_yield': tot_inc / h['Value'].sum() if h['Value'].sum() else None,
        'after_tax_yield': tot_inc * (1 - TAX) / h['Value'].sum() if h['Value'].sum() else None,
        'weighted_div_growth_5y': (h['Value_Share'] * h['Div_CAGR_5Y_Adj'].fillna(0)).sum(),
        'high_div_tax_income_share': h.loc[h['High_Div_Tax'].astype(bool), 'Annual_Income'].sum() / tot_inc
        if tot_inc else 0.0,
        'financial_income_total_krw': fin_total,
        'threshold_krw': THRESHOLD,
        'comprehensive_taxation': fin_total > THRESHOLD,
        'tax_rate': TAX,
        'missing': missing,
        'flags': flags,
    }
    return {'holdings': h, 'monthly': monthly, 'sectors': sectors, 'grades': grades, 'summary': summary}


def rebalance(h: pd.DataFrame, sectors: pd.DataFrame) -> list:
    """집중 해소 (미국판과 같은 산식): 종목 소득 상한을 지키는 수량, 업종 평가액 초과분."""
    out = []
    cap_h = AppConfig.PORTFOLIO_MAX_HOLDING_INCOME_SHARE
    for _, p in h[h['Income_Share'] > cap_h].iterrows():
        a = p['Annual_Income']
        b = h['Annual_Income'].sum() - a
        keep = cap_h * b / (1 - cap_h)
        out.append({'type': '종목 소득 집중', 'name': p['Company Name'], 'income_share': p['Income_Share'],
                    'cap': cap_h, 'shares_now': p['Shares'],
                    'shares_target': int(p['Shares'] * keep / a) if a else None,
                    'alt': '다른 종목 추가 매수로 희석해도 됨'})
    cap_s = AppConfig.PORTFOLIO_MAX_SECTOR_VALUE_SHARE
    total = h['Value'].sum()
    for _, s in sectors[sectors['Value_Share'] > cap_s].iterrows():
        v, rest = s['Value'], total - s['Value']
        out.append({'type': '업종 집중', 'sector': s['Sector'], 'value_share': s['Value_Share'], 'cap': cap_s,
                    'reduce_value_krw': v - cap_s * rest / (1 - cap_s),
                    'or_add_other_sectors_krw': v / cap_s - total})
    return out


def alternatives(h: pd.DataFrame, uni: pd.DataFrame, n: int) -> list:
    """'교체 검토' 보유 종목마다: 두 트랙 매수 가능 종목, 같은 섹터 그룹 우선."""
    weak = h[h['Action'] == '교체 검토']
    if weak.empty:
        return []
    pool = []
    for t in ('high', 'growth'):
        s = add_actions(screen(uni, t).assign(Track=t))
        pool.append(s[s['Action'].isin(BUYABLE)])
    pool = pd.concat(pool).sort_values('Score', ascending=False).drop_duplicates('Symbol')
    pool = pool[~pool['Symbol'].isin(set(h['Symbol']))]
    out = []
    for _, w in weak.iterrows():
        same = pool[pool['Sector_Group'] == w['Sector_Group']]
        pick = pd.concat([same, pool[~pool.index.isin(same.index)]]).head(n)
        out.append({'replace': w['Company Name'], 'reasons': w['Action_Reasons'], 'group': w['Group_Label'],
                    'candidates': records(pick, ALT_COLS)})
    return out


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--text')
    ap.add_argument('--file')
    ap.add_argument('--alternatives', type=int, default=3)
    ap.add_argument('--other-income-krw', type=float, default=0.0, help='다른 연간 이자·배당 소득 (미국 배당 포함)')
    a = ap.parse_args()
    if a.text:
        holdings, source = parse_holdings_text(a.text), 'text'
    else:
        path = a.file or HOLDINGS_FILE
        holdings, source = load_holdings_file(path), str(path)
    if not holdings:
        emit({'mode': 'portfolio', 'error': f'보유 종목 없음 (source={source}). "005930 100, KT&G 50" 형식이나 '
                                            f'{HOLDINGS_FILE.name}(symbol,shares)를 주세요'})
        sys.exit(1)

    uni = load_universe()
    d = diagnose(holdings, uni, a.other_income_krw)
    if d['holdings'].empty:
        emit({'mode': 'portfolio', 'error': f"유니버스에서 찾은 종목 없음: {', '.join(d['missing'])}"})
        sys.exit(1)
    h = d['holdings']
    emit({
        'mode': 'portfolio',
        'market': 'KR',
        'source': source,
        'freshness': freshness(uni),
        'macro': macro(),
        'summary': d['summary'],
        'holdings': records(h.sort_values('Value', ascending=False), HOLD_COLS),
        'monthly_after_tax_krw': {int(m): round(v, -2) for m, v in d['monthly'].items()},
        'sectors': records(d['sectors'], ['Sector', 'Value', 'Annual_Income', 'Value_Share', 'Income_Share']),
        'grades': d['grades'].to_dict('records'),
        'by_action': h['Hold_Action'].value_counts().to_dict(),
        'rebalance': rebalance(h, d['sectors']),
        'alternatives': alternatives(h, uni, a.alternatives),
    })
