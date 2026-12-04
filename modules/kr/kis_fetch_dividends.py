"""KIS 예탁원정보(배당일정) 종목별 전체 이력 → JSON Lines. 이 저장소 밖, KIS_autotrading의 .venv에서 실행.

`~/Documents/KIS_autotrading/.venv/Scripts/python.exe modules/kr/kis_fetch_dividends.py --codes F --out F --since YYYYMMDD`
(`modules.kr.kis_dividends`가 호출). 인증은 KIS_autotrading의 `kis_auth.auth()`가 저장해 둔 토큰 — 키를 읽거나
복사하지 않는다. 조회만 한다.
- API: /uapi/domestic-stock/v1/ksdinfo/dividend (HHKDB669102C0), 종목 1개 × 기간 전체, 연속 조회(tr_cont F/M) 이어받기
- 한 줄 = {"code", "rows"} (rows = output1 그대로). 이미 쓴 종목은 건너뛴다
- 간격 0.5초 (실전 앱키 초당 20건 한도의 1/10), 실패 뒤 10→30→60초 쉬고, 같은 종목 세 번 실패하면 멈춘다
"""

import argparse
import json
import os
import sys
import time
from datetime import date

KIS_HOME = os.path.expanduser("~/Documents/KIS_autotrading")
API = ("/uapi/domestic-stock/v1/ksdinfo/dividend", "HHKDB669102C0")
INTERVAL = 0.5
BACKOFF = (10, 30, 60)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--since", default="20020101")
    a = ap.parse_args()
    codes = [c.strip() for c in open(a.codes, encoding="utf-8") if c.strip()]
    out_path = os.path.abspath(a.out)
    have = set()
    if os.path.exists(out_path):
        with open(out_path, encoding="utf-8") as f:
            have = {json.loads(line)["code"] for line in f if line.strip()}

    sys.path.insert(0, KIS_HOME)
    os.chdir(KIS_HOME)
    import kis_auth as ka
    ka.auth()
    until = date.today().strftime("%Y%m%d")
    last = [0.0]

    def call(params, cont):
        for wait in (*BACKOFF, None):
            gap = INTERVAL - (time.monotonic() - last[0])
            if gap > 0:
                time.sleep(gap)
            last[0] = time.monotonic()
            r = ka._url_fetch(API[0], API[1], cont, params)
            if r.isOK():
                return r
            print(f"  실패 {params['SHT_CD']}: {r.getErrorCode()} {r.getErrorMessage()}", flush=True)
            if wait is None:
                return None
            time.sleep(wait)

    todo = [c for c in codes if c not in have]
    print(f"KIS 배당일정: {len(todo)}종목 (이미 {len(have)})", flush=True)
    with open(out_path, "a", encoding="utf-8") as out:
        for i, code in enumerate(todo, 1):
            params = {"CTS": "", "GB1": "0", "F_DT": a.since, "T_DT": until, "SHT_CD": code, "HIGH_GB": ""}
            rows, cont = [], ""
            for _ in range(20):
                r = call(params, cont)
                if r is None:
                    print("같은 종목 연달아 실패 — 멈춤 (다시 돌리면 이어서 받는다)", flush=True)
                    return 1
                body = r.getBody()
                o = getattr(body, "output1", []) or []
                rows += o if isinstance(o, list) else [o]
                if r.getHeader().tr_cont in ("F", "M"):
                    cont = "N"
                    continue
                break
            out.write(json.dumps({"code": code, "rows": rows}, ensure_ascii=False) + "\n")
            out.flush()
            if i % 100 == 0:
                print(f"  {i}/{len(todo)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
