"""한국 배당주 수집 대상 — KRX 최신 거래일 스냅샷(quantbacktestpro에서 복사한 캐시)에서 고른다.

조건 (config.AppConfig.KR_*): 그날 주당배당금 > 0 · 시가총액 ≥ KR_UNIVERSE_MIN_MARCAP_KRW ·
최근 20거래일 평균 거래대금 ≥ KR_UNIVERSE_MIN_AMOUNT20_KRW · 스팩 제외.
배당률 하한은 여기서 걸지 않는다 — 이력 기반 판단을 위해 배당 지급 종목은 모두 받고, 화면·스킬 단계에서 거른다.
우선주는 보통주 코드(`common_code`)에 묶는다 — DART는 회사 단위, KIS는 종목 단위.
"""

import re

import pandas as pd

from config import AppConfig
from modules.kr.paths import DART_DIR, KRX_DIR, UNIVERSE_FILE

_PREF = re.compile(r"(?:\d?우[A-Z]?|\(전환\))$")


def _latest(kind: str) -> pd.DataFrame:
    files = sorted((KRX_DIR / kind).glob("*.parquet"))
    if not files:
        raise RuntimeError(f"KRX {kind} 캐시가 없습니다: {KRX_DIR / kind}")
    return pd.read_parquet(files[-1])


def build_universe(save: bool = True) -> pd.DataFrame:
    fund, daily = _latest("fundamental"), _latest("daily")
    day = daily["date"].max()
    days = sorted(daily["date"].unique())[-20:]
    amt20 = (daily[daily["date"].isin(days)].groupby("code", observed=True)["amount"].mean()
             .rename("amount20"))
    snap = (fund[fund["date"] == day][["code", "market", "dps", "div", "per", "pbr", "eps", "bps"]]
            .merge(daily[daily["date"] == day][["code", "name", "close", "marcap", "sector"]], on="code")
            .merge(amt20, on="code"))
    snap = snap[~snap["name"].astype(str).str.contains("스팩")]
    u = snap[(snap["dps"] > 0)
             & (snap["marcap"] >= AppConfig.KR_UNIVERSE_MIN_MARCAP_KRW)
             & (snap["amount20"] >= AppConfig.KR_UNIVERSE_MIN_AMOUNT20_KRW)].copy()

    u["is_pref"] = u["name"].astype(str).str.contains(_PREF) & (u["code"].str[-1] != "0")
    names = snap.set_index("code")["name"].astype(str)
    by_name = {v: k for k, v in names.items()}

    def common(row):
        if not row["is_pref"]:
            return row["code"]
        base = _PREF.sub("", str(row["name"]))
        if base in by_name:
            return by_name[base]
        guess = row["code"][:5] + "0"
        return guess if guess in names.index else row["code"]

    u["common_code"] = u.apply(common, axis=1)
    cc = pd.read_parquet(DART_DIR / "corpcode.parquet")[["code", "corp_code"]]
    u = u.merge(cc.rename(columns={"code": "common_code"}), on="common_code", how="left")
    u["as_of"] = pd.Timestamp(day).date()
    u = u.sort_values("marcap", ascending=False).reset_index(drop=True)
    if save:
        UNIVERSE_FILE.parent.mkdir(parents=True, exist_ok=True)
        u.to_csv(UNIVERSE_FILE, index=False, encoding="utf-8-sig")
    return u


def load_universe() -> pd.DataFrame:
    return pd.read_csv(UNIVERSE_FILE, dtype={"code": str, "common_code": str, "corp_code": str})
