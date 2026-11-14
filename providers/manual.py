import json
from pathlib import Path
from providers.base import MarketDataProvider


class ManualMarketDataProvider(MarketDataProvider):
    def __init__(self, path: Path):
        """초기 종목 설정을 읽어올 JSON 파일의 경로를 저장한다."""
        self.path = path

    def load_stocks(self) -> list[dict]:
        """UTF-8 JSON 설정 파일을 읽어 초기 종목 목록을 반환한다."""
        return json.loads(self.path.read_text(encoding="utf-8"))
