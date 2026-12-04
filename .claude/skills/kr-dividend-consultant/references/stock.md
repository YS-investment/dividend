# 개별 종목 분석 (stock.py)

**한 종목의 배당 지속성·가격 매력을 등급·라벨로 판정하고, 트랙별 탈락 이유를 보여준다.**

## 대상

- "KT&G 어때", "삼성전자 배당 안전해?", "KB금융 vs 신한지주", 발굴·진단 결과의 후속 질문
- 종목 여러 개는 한 번에 실행 (비교 표)
- 유니버스 안 종목만 (시총 1,000억·거래대금 5억·배당 지급)

## 로직

- 스크립트: 유니버스 행 → 안전성 등급 세부 → 삭감·위기(연간 DPS, 2008·2020) → 밸류·타이밍 → 트랙별 게이트(`failed_gates`) → 액션 라벨 → Alerts → 정성 체크리스트 키
- `failed_gates`는 게이트를 하나씩 단독 검사한 결과 (여러 개면 모두 걸린 것)

## 경로

```bash
PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe .claude/skills/kr-dividend-consultant/scripts/stock.py 033780 ["KB금융" 삼성전자우 ...]
```

- 코드 또는 종목명. 우선주 → 보통주 행으로 분석하고 `profile.Pref_*`에 우선주 표시
- 이름이 여러 종목에 걸리거나 없으면 `error` → 6자리 코드로 다시 받는다
- `&` 포함 이름(KT&G)은 따옴표로 감싼다

## 필드

| 리포트 항목 | JSON 경로 (`stocks[i]`) |
|---|---|
| 결론 | `action.label` + `action.reasons`, `safety.Safety_Grade`, `valuation.Valuation`, `alerts[]` |
| 배당 | `dividend`: DPS, Div. Yield, Yield_Prev_FY, Div_CAGR_5Y_Adj, Div. Gr. Years(연속 증가), Div. Years(무삭감), DPS_History, Payout Ratio, chowder_number |
| 주주환원 | `dividend.Shareholder_Yield` = 배당률 + 소각 수익률(`Net_Buyback_Yield`, 매입 후 보유 제외) |
| 지급 | `profile`: Payout Freq., Pay_Schedule(월:주당 금액), `dividend.High_Div_Tax` |
| 안전성 (§7) | `safety.Safety_Detail` (요소별 0–2점) → 요소별 표, Div_Coverage+Coverage_Basis, Net_Debt_EBITDA, Interest_Coverage, Fin_FY |
| 실적 (§4-3) | `fundamentals`: Revenue_CAGR_3Y, EPS_CAGR_3Y(지배주주 순이익), Growth_Badge, EPS_Alert |
| 삭감·위기 (§5) | `cut_crisis`: Cut_Flag, Div_Last_Cut_Year, Div_Special_Count, Div_Jump, Crisis_Passed |
| 밸류 (§8) | `valuation`: Yield_Pctl_5Y, Yield_TTM vs 5Y 평균/최저/최고, Yield_Trap, `profile.PBR` |
| 타이밍 (§8) | `timing`: Timing_Signal, Price_vs_MA20, RSI_14, MFI_14, Timing_As_Of |
| 트랙 적합성 | `tracks.high/growth`: passed, failed_gates, rank/of, score |
| 정성 점검 | `checklist[]`: key + why → kr_design §4(섹터 특이점)·§8, 기준서 §11 |

- `Safety_Detail` 요소명 → 한국어: coverage 커버리지 · leverage 부채 · interest 이자보상 · cut_history 삭감 이력 · stability 이익 안정성 · crisis 위기 가점(2008 무삭감)
- `Coverage_Basis`: fcf = 3년 FCF/배당 지급, eps = 1/배당성향 (금융·지주·유틸리티; 지주사는 별도 기준)
- 여러 종목이면 종목별 섹션 대신 한 비교 표 + 종목별 결론 1줄

## 예외

- `error` → 메시지 전달, 코드 확인 요청
- `Safety_Grade == 'N/A'` → 데이터 부족(요소 3개 미만), 등급 대신 확인 가능한 지표만
- `Net_Debt_EBITDA == null`인 비금융 → 감가상각비 공시가 없어 부채 판정 생략 (순현금이면 값이 있음)
- `Crisis_Count == null` → 배당 이력이 2007년 이후 시작, 위기 검증 불가 (`checklist` 문구 그대로)
