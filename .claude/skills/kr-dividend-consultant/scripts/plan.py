"""
목표 현금흐름 설계 (한국): target after-tax monthly income (KRW) <-> capital, using
the screened weight proposal's yield; 15.4% withholding, 금융소득종합과세 check,
growth projection and a monthly payment calendar with gap-filling candidates.

usage: plan.py (--monthly-krw 3000000 | --capital-krw 500000000)
               [--track high|growth|mix] [--n 10] [--other-income-krw 0]
"""

import argparse
import math

import pandas as pd

from _common import (BUYABLE, TAX, add_actions, cap_weights, emit, freshness, load_universe, macro,
                     propose_weights, records, schedule, screen)
from config import BacktestConfig
from modules.kr.macro import load_kr_macro

THRESHOLD = BacktestConfig.KR_FINANCIAL_INCOME_THRESHOLD_KRW
SENS_YIELDS = [0.03, 0.04, 0.05, 0.06, 0.07]
HIST_GROWTH_SANE = 0.10   # 가중 5년 CAGR이 이보다 크면 역사 시나리오는 참고만
POS_COLS = ['Symbol', 'Company Name', 'Sector_Label', 'Weight', 'Div. Yield', 'Div_CAGR_5Y_Adj', 'Safety_Grade',
            'Valuation', 'Timing_Signal', 'Track', 'Amount_KRW', 'Shares', 'Price', 'Pay_Months', 'High_Div_Tax',
            'Alerts']


def build_proposal(uni, track, n):
    if track != 'mix':
        return add_actions(propose_weights(screen(uni, track), n).assign(Track=track))
    parts = {t: propose_weights(screen(uni, t), math.ceil(n / 2)).assign(Track=t) for t in ('high', 'growth')}
    p = pd.concat([x.assign(Weight=x['Weight'] / 2) for x in parts.values()])
    agg = p.groupby('Symbol', as_index=False)['Weight'].sum()
    p = p.drop_duplicates('Symbol').drop(columns='Weight').merge(agg, on='Symbol')
    return add_actions(cap_weights(p))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--monthly-krw', type=float, help='target AFTER-TAX monthly dividend (KRW)')
    g.add_argument('--capital-krw', type=float, help='capital to invest (KRW)')
    ap.add_argument('--track', choices=['high', 'growth', 'mix'], default='mix')
    ap.add_argument('--n', type=int, default=10)
    ap.add_argument('--other-income-krw', type=float, default=0.0, help='다른 연간 이자·배당 소득 (미국 배당 포함)')
    a = ap.parse_args()

    uni = load_universe()
    prop = build_proposal(uni, a.track, a.n)
    if prop.empty:
        emit({'mode': 'plan', 'error': '매수 가능 라벨 종목이 없어 비중안을 만들 수 없음'})
        raise SystemExit(1)
    y = float((prop['Weight'] * prop['Div. Yield']).sum())
    gcagr = float((prop['Weight'] * prop['Div_CAGR_5Y_Adj'].fillna(0)).sum())
    y_net = y * (1 - TAX)

    if a.monthly_krw:
        target_m = a.monthly_krw
        capital = target_m * 12 / y_net
    else:
        capital = a.capital_krw
        target_m = capital * y_net / 12
    gross_annual = capital * y
    total_fin = gross_annual + a.other_income_krw

    prop['Amount_KRW'] = (prop['Weight'] * capital).round(-3)
    prop['Shares'] = (prop['Amount_KRW'] / prop['Price']).round(0)
    monthly = pd.Series(0.0, index=range(1, 13))
    for _, p in prop.iterrows():
        for m, v in schedule(p).items():
            monthly[m] += v * p['Shares'] * (1 - TAX)
    empty = [m for m, v in monthly.items() if v == 0]

    pool = []
    for t in ('high', 'growth'):
        s = add_actions(screen(uni, t))
        pool.append(s[s['Action'].isin(BUYABLE)])
    pool = pd.concat(pool).sort_values('Score', ascending=False).drop_duplicates('Symbol')
    pool = pool[~pool['Symbol'].isin(prop['Symbol'])]
    fillers = [{'month': m, 'candidates': [f"{r['Company Name']}({r['Symbol']})" for _, r in pool.iterrows()
                                           if m in schedule(r)][:3]} for m in empty]

    cpi = load_kr_macro()['cpi_annualized']

    def project(g_, years, reinvest):
        k = (1 + g_) * ((1 + y_net) if reinvest else 1)
        return round(target_m * k ** years, -2)

    scenarios = {'historical': gcagr, 'conservative_cpi': cpi}

    emit({
        'mode': 'plan',
        'market': 'KR',
        'freshness': freshness(uni),
        'macro': macro(),
        'inputs': {'track': a.track, 'monthly_krw': a.monthly_krw, 'capital_krw': a.capital_krw,
                   'other_income_krw': a.other_income_krw,
                   'assumptions': '일반 계좌, 한국 거주자, 국내 배당 원천징수 15.4%, 다른 금융소득은 입력값'},
        'portfolio': {'gross_yield': y, 'after_tax_yield': y_net, 'weighted_div_cagr_5y': gcagr,
                      'positions': records(prop, POS_COLS),
                      'sector_shares': prop.groupby('Sector_Label')['Weight'].sum().round(4).to_dict(),
                      'high_div_tax_weight': float(prop.loc[prop['High_Div_Tax'].astype(bool), 'Weight'].sum())},
        'result': {
            'capital_krw': round(capital, -4),
            'monthly_after_tax_krw': round(target_m, -2),
            'annual_gross_dividend_krw': round(gross_annual, -3),
            'annual_after_tax_krw': round(gross_annual * (1 - TAX), -3),
        },
        'tax': {
            'withholding': TAX,
            'financial_income_total_krw': round(total_fin, -3),
            'threshold_krw': THRESHOLD,
            'comprehensive_taxation': total_fin > THRESHOLD,
            'max_monthly_after_tax_below_threshold_krw':
                round(max(THRESHOLD - a.other_income_krw, 0) * (1 - TAX) / 12, -2),
        },
        'sensitivity': [{'gross_yield': sy,
                         ('capital_krw' if a.monthly_krw else 'monthly_after_tax_krw'):
                             round(target_m * 12 / (sy * (1 - TAX)), -4) if a.monthly_krw
                             else round(capital * sy * (1 - TAX) / 12, -2)} for sy in SENS_YIELDS],
        'projection_monthly_after_tax_krw': {
            'assumption': 'historical=가중 보정 5년 CAGR, conservative_cpi=한국 CPI만큼 성장. 배당률 불변, '
                          'reinvest=세후 배당 전액 재투자',
            'growth_rates': scenarios,
            # 최근 배당 급증(분리과세 요건 맞춤 인상 등)이 5년 CAGR을 부풀린 경우 — 서술은 보수 시나리오로
            'historical_unrealistic': gcagr > HIST_GROWTH_SANE,
            **{name: {'no_reinvest': {str(t): project(g_, t, False) for t in (5, 10)},
                      'reinvest': {str(t): project(g_, t, True) for t in (5, 10)}}
               for name, g_ in scenarios.items()},
        },
        'calendar': {
            'basis': '종목별 최근 1년 정기배당 지급월 × 매수 수량, 세후 원화',
            'monthly_after_tax_krw': {int(m): round(v, -2) for m, v in monthly.items()},
            'empty_months': empty,
            'fillers': fillers,
        },
    })
