"""한국 데이터 경로·키 읽기."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KR = ROOT / "data" / "kr"
CACHE = KR / "cache"
KRX_DIR = CACHE / "krx"
DART_DIR = CACHE / "dart"
KIS_DIR = CACHE / "kis"
UNIVERSE_FILE = KR / "universe.csv"


def env_value(name: str) -> str:
    """저장소 .env에서 값 하나 (등호 앞뒤 공백·따옴표 허용). 값은 출력하지 않는다."""
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() == name:
                v = v.strip().strip('"').strip("'").strip()
                if v:
                    return v
    raise RuntimeError(f".env에 {name}가 없습니다")
