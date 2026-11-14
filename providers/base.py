from abc import ABC, abstractmethod


class MarketDataProvider(ABC):
    @abstractmethod
    def load_stocks(self) -> list[dict]:
        """공통 형식으로 정리한 종목 설정을 반환한다."""
        raise NotImplementedError
