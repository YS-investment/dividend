"""KIS 배당일정 수집 실행 — KIS_autotrading의 .venv로 `kis_fetch_dividends.py`를 돌린다 (원본: data/kr/cache/kis/dividends.jsonl)."""

import subprocess
import sys
import tempfile
from pathlib import Path

from config import AppConfig
from modules.kr.paths import KIS_DIR

PYTHON = Path.home() / "Documents" / "KIS_autotrading" / ".venv" / "Scripts" / "python.exe"
FETCH = Path(__file__).with_name("kis_fetch_dividends.py")
RAW = KIS_DIR / "dividends.jsonl"


def collect(codes: list[str]) -> int:
    if not PYTHON.exists():
        raise RuntimeError(f"KIS_autotrading 환경이 없습니다: {PYTHON}")
    KIS_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write("\n".join(codes))
    return subprocess.call([str(PYTHON), str(FETCH), "--codes", f.name, "--out", str(RAW),
                            "--since", AppConfig.KR_KIS_DIVIDEND_SINCE])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    from modules.kr.universe import load_universe
    codes = load_universe()["code"].tolist()
    n = int(sys.argv[1]) if len(sys.argv) > 1 else None
    sys.exit(collect(codes[:n] if n else codes))
