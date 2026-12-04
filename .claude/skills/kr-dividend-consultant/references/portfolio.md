# 포트폴리오 진단·개선 (portfolio.py)

**보유 종목의 원화 배당소득·집중도·취약 종목을 판정하고, 집중 해소 수량과 교체 후보를 제시한다.**

## 대상

- "내 국내 주식 포트폴리오 진단", "리밸런싱", "이 종목들 괜찮아?", 월별 배당 확인
- 입력 우선순위: 채팅에 붙인 종목·수량 → 없으면 레포 루트 `holdings_kr.csv` (`symbol,shares`, symbol = 코드 또는 이름)
  - 둘 다 없으면 "005930 100, KT&G 50" 형식으로 달라고 한 번 묻는다
  - 금액만 주면 수량으로 바꿔 달라고 요청 (스크립트는 수량 기준)
- 미국 배당도 받으면 그 연간 금액을 `--other-income-krw`로 (종합과세 판정용)

## 로직

- 스크립트: 종목 매칭 → 소득(주식 수 × DPS, 중단 종목 0) → 월별 세후(최근 1년 지급월) → 업종·등급 집중 → 플래그 → 종목별 액션(`Hold_Action`) → 집중 해소 목표(`rebalance`) → `교체 검토` 종목의 대체 후보(같은 섹터 그룹 우선, 두 트랙 매수 가능 종목)

## 경로

```bash
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe .claude/skills/kr-dividend-consultant/scripts/portfolio.py [--text "005930 100, KT&G 50"] [--file holdings_kr.csv] [--alternatives 3] [--other-income-krw 0]
```

## 필드

| 리포트 항목 | JSON 경로 |
|---|---|
| 결론 | `summary.annual_income_krw`, `portfolio_yield`, `monthly_after_tax_krw`, `by_action` |
| 경고 | `summary.flags[]` — 문구 그대로 목록 |
| 보유 표 | `holdings[]`: Company Name, Value_Share, Income_Share, Yield_On_Price, Safety_Grade, Valuation, Timing_Signal, Hold_Action |
| 월별 배당 | `monthly_after_tax_krw` (1–12월) — 12칸 표, 0인 달 강조 |
| 업종·등급 | `sectors[]` Value_Share, `grades[]` Income_Share |
| 세금 | `summary.comprehensive_taxation`, `financial_income_total_krw` vs `threshold_krw`, `high_div_tax_income_share`(분리과세 선택 가능 소득 비중) |
| 개선안 ① 교체 | `alternatives[]`: replace + reasons → candidates(Company Name, Group_Label, Div. Yield, Safety_Grade, Valuation, Track, Action) |
| 개선안 ② 집중 | `rebalance[]`: 종목 → shares_now → shares_target, 업종 → reduce_value_krw 또는 or_add_other_sectors_krw |
| 성장성 | `summary.weighted_div_growth_5y` |

- 개선안 순서: 교체 검토 → 집중 해소 → 지급월 공백(분기배당 종목·6·12월 반기배당으로 보완, §9)
- 교체 후보를 더 알고 싶다면 → `stock.py <후보들>` 연결

## 예외

- `summary.missing` 비어 있지 않음 → "유니버스 밖이라 제외" 표시 (ETF·소형주·무배당)
- `error` (찾은 종목 없음) → 코드 확인 요청
- 종합과세 플래그 → 경고만(누진 계산 안 함), 연금저축·ISA 계좌 분산은 [정성] §10, 세무 전문가 확인 권고
