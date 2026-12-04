"""OpenDART 원자료 수집 — 회사마다 배당사항·전체 재무제표·자기주식. 받은 요청은 다시 받지 않는다.

- 요청 종류 (`JOBS`, 연도는 config `KR_DART_*`)
  - alotMatter: 배당에 관한 사항 — 사업보고서 1건 = 3년. + 최신 3분기보고서(분기배당 누적)
  - fnlttSinglAcntAll: 전체 재무제표 (연결 CFS, 없으면 개별 OFS) — 사업보고서 1건 = 2년
  - tesstkAcqsDspsSttus: 자기주식 취득·처분·소각 현황 — 1년
- 원본: data/kr/cache/dart/raw.jsonl — 한 줄 = {api, corp_code, year, reprt, fs, status, list}
  status '000' 정상 · '013' 자료 없음(받은 것으로 친다) · 그 밖은 다음 실행에 다시
- 한도: 키 하나당 하루 20,000건. 간격 KR_DART_RATE_S, '020'(한도 초과)이면 바로 멈춤, 연달아 3번 실패해도 멈춤
- 키: 저장소 .env의 DART_API_KEY (화면·파일에 남기지 않는다)
"""

import json
import sys
import time
import urllib.parse
import urllib.request
from datetime import date

from config import AppConfig
from modules.kr.paths import DART_DIR, env_value

BASE = "https://opendart.fss.or.kr/api/"
RAW = DART_DIR / "raw.jsonl"
BUSINESS, Q3 = "11011", "11014"
DONE = {"000", "013"}
MAX_FAIL = 3


def jobs(corp_codes: list[str]) -> list[dict]:
    """회사별 요청 목록. 최신 3분기 = 올해 11월 이후면 올해, 아니면 작년."""
    today = date.today()
    q3_year = today.year if today.month >= 11 and today.day >= 15 or today.month == 12 else today.year - 1
    out = []
    for c in corp_codes:
        for y in AppConfig.KR_DART_ALOT_YEARS:
            out.append({"api": "alotMatter", "corp_code": c, "year": y, "reprt": BUSINESS, "fs": ""})
        out.append({"api": "alotMatter", "corp_code": c, "year": q3_year, "reprt": Q3, "fs": ""})
        for y in AppConfig.KR_DART_FIN_YEARS:
            out.append({"api": "fnlttSinglAcntAll", "corp_code": c, "year": y, "reprt": BUSINESS, "fs": "CFS"})
        for y in AppConfig.KR_DART_TREASURY_YEARS:
            out.append({"api": "tesstkAcqsDspsSttus", "corp_code": c, "year": y, "reprt": BUSINESS, "fs": ""})
    return out


def _key(j: dict) -> tuple:
    return (j["api"], j["corp_code"], int(j["year"]), j["reprt"], j.get("fs", ""))


def done_keys() -> set:
    have = set()
    if RAW.exists():
        with RAW.open(encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                if r.get("status") in DONE:
                    have.add(_key(r))
                    if r["api"] == "fnlttSinglAcntAll" and r.get("fs") == "OFS":   # 개별로 대신 받은 경우
                        have.add(_key({**r, "fs": "CFS"}))
    return have


def _call(key: str, j: dict) -> dict:
    q = {"crtfc_key": key, "corp_code": j["corp_code"], "bsns_year": str(j["year"]), "reprt_code": j["reprt"]}
    if j["api"] == "fnlttSinglAcntAll":
        q["fs_div"] = j["fs"]
    url = BASE + j["api"] + ".json?" + urllib.parse.urlencode(q)
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())


def collect(corp_codes: list[str], limit: int | None = None) -> dict:
    key = env_value("DART_API_KEY")
    have = done_keys()
    todo = [j for j in jobs(corp_codes) if _key(j) not in have]
    if limit is not None:
        todo = todo[:limit]
    DART_DIR.mkdir(parents=True, exist_ok=True)
    n_ok = n_none = n_fail = fails = 0
    t0 = time.monotonic()
    with RAW.open("a", encoding="utf-8") as out:
        for i, j in enumerate(todo, 1):
            while True:
                time.sleep(AppConfig.KR_DART_RATE_S)
                try:
                    r = _call(key, j)
                except Exception as e:                      # 네트워크 오류
                    r = {"status": "net", "message": type(e).__name__}
                st = r.get("status")
                if st == "013" and j["api"] == "fnlttSinglAcntAll" and j["fs"] == "CFS":
                    j = {**j, "fs": "OFS"}                  # 연결 없음 → 개별
                    continue
                break
            if st == "020":
                print("DART 하루 한도 초과 — 멈춤", flush=True)
                break
            if st in DONE:
                fails = 0
                n_ok += st == "000"
                n_none += st == "013"
                out.write(json.dumps({**j, "status": st, "list": r.get("list", [])}, ensure_ascii=False) + "\n")
                out.flush()
            else:
                fails += 1
                n_fail += 1
                print(f"실패 {j['api']} {j['corp_code']} {j['year']}: {st} {r.get('message', '')}", flush=True)
                if fails >= MAX_FAIL:
                    print("연달아 실패 — 멈춤 (다시 돌리면 이어서 받는다)", flush=True)
                    break
            if i % 200 == 0:
                el = time.monotonic() - t0
                print(f"  {i}/{len(todo)}  정상 {n_ok} · 없음 {n_none} · 실패 {n_fail}  ({el / 60:.0f}분, 남은 약 {el / i * (len(todo) - i) / 60:.0f}분)", flush=True)
    return {"todo": len(todo), "ok": n_ok, "none": n_none, "fail": n_fail}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    from modules.kr.universe import load_universe
    lim = int(sys.argv[1]) if len(sys.argv) > 1 else None
    corps = load_universe()["corp_code"].dropna().drop_duplicates().tolist()
    print(f"DART 수집: 회사 {len(corps)}", flush=True)
    print(collect(corps, lim), flush=True)
