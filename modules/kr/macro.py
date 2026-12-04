"""한국 거시 기준값 — ECOS(한국은행)에서 국고채 10년 3년 평균, CPI 5년 연환산.

- refresh_kr_macro(): ECOS 호출 → data/kr/macro_kr.json 저장. 실패하면 이전 파일 유지
- load_kr_macro(): 파일 읽기. 없으면 config 기본값 (source='config_fallback')
- 키: 저장소 .env ECOS_API_KEY (출력하지 않는다)
"""

import json
import urllib.request
from datetime import date

from config import AppConfig
from modules.kr.paths import KR, env_value

MACRO_FILE = KR / "macro_kr.json"
URL = "https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/1000/{code}/{cyc}/{start}/{end}/{item}"


def _series(key: str, spec: tuple, start: str) -> list[tuple[str, float]]:
    code, item, cyc = spec
    end = date.today().strftime("%Y%m")
    url = URL.format(key=key, code=code, cyc=cyc, start=start, end=end, item=item)
    with urllib.request.urlopen(url, timeout=30) as r:
        d = json.loads(r.read())
    if "StatisticSearch" not in d:
        raise RuntimeError(f"ECOS {code}: {d.get('RESULT', d)}")
    return [(x["TIME"], float(x["DATA_VALUE"])) for x in d["StatisticSearch"]["row"] if x["DATA_VALUE"]]


def refresh_kr_macro() -> dict:
    key = env_value("ECOS_API_KEY")
    y0 = date.today().year - 7
    rate = _series(key, AppConfig.KR_ECOS_RATE, f"{y0}01")
    cpi = _series(key, AppConfig.KR_ECOS_CPI, f"{y0}01")
    last36 = [v for _, v in rate[-36:]]
    cpi_now_t, cpi_now = cpi[-1]
    base_t = f"{int(cpi_now_t[:4]) - 5}{cpi_now_t[4:]}"
    base = dict(cpi).get(base_t)
    if base is None or len(last36) < 36:
        raise RuntimeError("ECOS 이력이 짧습니다")
    out = {
        "treasury_10y_ma": round(sum(last36) / 36 / 100, 5),
        "treasury_10y_last": round(rate[-1][1] / 100, 5),
        "rate_as_of": rate[-1][0],
        "cpi_annualized": round((cpi_now / base) ** (1 / 5) - 1, 5),
        "cpi_as_of": cpi_now_t,
        "source": "ecos",
        "refreshed": date.today().isoformat(),
    }
    MACRO_FILE.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def load_kr_macro() -> dict:
    if MACRO_FILE.exists():
        return json.loads(MACRO_FILE.read_text(encoding="utf-8"))
    return {"treasury_10y_ma": AppConfig.KR_MACRO_FALLBACK_RATE, "treasury_10y_last": None, "rate_as_of": None,
            "cpi_annualized": AppConfig.KR_MACRO_FALLBACK_CPI, "cpi_as_of": None, "source": "config_fallback"}


if __name__ == "__main__":
    print(refresh_kr_macro())
