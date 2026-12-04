"""한국 유니버스 파생 지표 — data_processor 함수를 그대로 쓰고 섹터 그룹·위기 검증만 한국판으로.

- Sector_Group: metrics.sector_group이 저장한 kr_* 값 사용 (add_sector_group으로 덮어쓰지 않음)
  → data_processor._rule이 AppConfig.KR_SECTOR_RULES에서 규칙을 찾는다
- Crisis_Passed/Crisis_Count: metrics.dividend_history가 연간 DPS로 판정 (add_crisis_test 미사용)
- 나머지(보정 5년 CAGR·삭감 플래그·커버리지·Chowder·안전성 등급·밸류·백분위)는 미국판과 같은 함수
"""

import pandas as pd

from modules.data_processor import (
    add_adjusted_dividend_metrics, add_chowder_number, add_div_coverage, add_eps_growth_alert,
    add_growth_badge, add_safety_grade, add_shareholder_yield, add_timing_signal, add_valuation_signal,
    calculate_normalized_metrics,
)
from modules.kr.metrics import FINAL_FILE

BOOL_COLS = ("Div_Cut_Detected", "Div_Suspended", "Div_Jump", "High_Div_Tax", "Div_Data_Conflict")


def load_final() -> pd.DataFrame:
    if not FINAL_FILE.exists():
        raise FileNotFoundError(f"{FINAL_FILE} 없음 — python -m modules.kr.metrics 먼저 실행")
    df = pd.read_csv(FINAL_FILE, dtype={"Symbol": str, "Pref_Code": str})
    for c in BOOL_COLS:
        if c in df.columns:
            df[c] = df[c].map(lambda v: str(v).strip().lower() in ("true", "1", "1.0"))
    df["Crisis_Passed"] = df["Crisis_Passed"].fillna("")
    for c in ("Pay_Months", "Pay_Schedule", "DPS_History", "Pref_Name", "Div_Last_Pay_Date", "Timing_As_Of"):
        if c in df.columns:
            df[c] = df[c].fillna("")
    return df


def prepare_kr_metrics(df: pd.DataFrame) -> pd.DataFrame:
    """전체 유니버스에서 파생 컬럼 계산 (필터 전에 호출 — 백분위는 유니버스 기준)."""
    out = add_adjusted_dividend_metrics(df)
    out = add_div_coverage(out)
    out = add_chowder_number(out)
    out = add_eps_growth_alert(out)
    out = add_shareholder_yield(out)
    out = add_growth_badge(out)
    out = add_timing_signal(out)
    out = add_safety_grade(out)
    out = add_valuation_signal(out)
    return calculate_normalized_metrics(out)


def load_prepared() -> pd.DataFrame:
    return prepare_kr_metrics(load_final())
