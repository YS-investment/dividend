"""
종목 발굴 (한국): track gates -> score -> action label -> weight proposal.

usage: screen.py --track high|growth [--top 15] [--n 10] [--large-cap]
                 [--group 은행·금융지주 ...] [--exclude 005930,KT&G]
"""

import argparse

from _common import (AppConfig, SMALL_CAP_KRW, STOCK_COLS, TAX, add_actions, emit, freshness, load_universe,
                     macro, propose_weights, records, resolve, screen, track_params)


def run(track, top=15, n=10, large_cap=False, groups=None, exclude=()):
    uni = load_universe()
    passed = screen(uni, track, large_cap, groups)
    drop = {resolve(e, uni) for e in exclude} - {None}
    passed = add_actions(passed.drop(index=[i for i in drop if i in passed.index]))

    prop = propose_weights(passed, n)
    yld = (prop['Weight'] * prop['Div. Yield']).sum() if len(prop) else None
    growth = (prop['Weight'] * prop['Div_CAGR_5Y_Adj'].fillna(0)).sum() if len(prop) else None

    return {
        'mode': 'screen',
        'market': 'KR',
        'track': track,
        'freshness': freshness(uni),
        'macro': macro(),
        'params': track_params(track) | {'large_cap_min_krw': AppConfig.KR_GROWTH_MIN_MARCAP_KRW if large_cap else None,
                                         'groups': groups, 'exclude': list(exclude)},
        'counts': {
            'universe': len(uni),
            'passed': len(passed),
            'by_action': passed['Action'].value_counts().to_dict(),
        },
        'candidates': records(passed.head(top), STOCK_COLS + ['Action', 'Action_Reasons', 'Alerts']),
        'proposal': {
            'positions': records(prop, ['Symbol', 'Company Name', 'Sector_Label', 'Weight', 'Div. Yield',
                                        'Div_CAGR_5Y_Adj', 'Safety_Grade', 'Valuation', 'Timing_Signal',
                                        'Pay_Months', 'High_Div_Tax', 'Score', 'Action', 'Alerts']),
            'expected_yield': yld,
            'expected_after_tax_yield': yld * (1 - TAX) if yld else None,
            'monthly_after_tax_krw_per_100m': round(1e8 * yld * (1 - TAX) / 12, -3) if yld else None,
            'small_caps': prop.loc[prop['Market Cap'] < SMALL_CAP_KRW, 'Company Name'].tolist() if len(prop) else [],
            'weighted_div_cagr_5y': growth,
            'sector_shares': prop.groupby('Sector_Label')['Weight'].sum().round(4).to_dict() if len(prop) else {},
            'requested_positions': n,
            'filled_positions': len(prop),
            'rules': {
                'max_income_share': AppConfig.PORTFOLIO_MAX_HOLDING_INCOME_SHARE,
                'max_sector_share': AppConfig.PORTFOLIO_MAX_SECTOR_VALUE_SHARE,
                'eligible_actions': ['분할매수', '매수 검토'],
                'tax': TAX,
            },
        },
    }


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--track', choices=['high', 'growth'], required=True)
    ap.add_argument('--top', type=int, default=15)
    ap.add_argument('--n', type=int, default=10, help='positions in the weight proposal')
    ap.add_argument('--large-cap', action='store_true', help='market cap >= 10조')
    ap.add_argument('--group', action='append', help='섹터 그룹 (예: 은행·금융지주, 통신, 지주사; 반복 가능)')
    ap.add_argument('--exclude', default='', help='comma-separated codes or names to leave out')
    a = ap.parse_args()
    emit(run(a.track, a.top, a.n, a.large_cap, a.group, [s for s in a.exclude.split(',') if s.strip()]))
