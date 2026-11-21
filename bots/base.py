"""시장 상태를 변경하지 않고 주문 의도만 생성하는 전략 인터페이스."""
from abc import ABC, abstractmethod
from random import Random


class BotStrategy(ABC):
    @abstractmethod
    def decide(self, snapshot: dict, rng: Random, quantity: int) -> list[dict]:
        """복사된 시장·계좌 정보를 받아 지정가 주문 목록을 반환한다."""
        raise NotImplementedError


def limit_order(stock: dict, side: str, price: int, quantity: int) -> dict:
    """가격을 유효한 호가 단위에 맞춰 지정가 주문 데이터를 만든다."""
    tick = stock["tick_size"]
    return {"stock_code": stock["code"], "side": side, "order_type": "LIMIT",
            "price": max(tick, int(price) // tick * tick), "quantity": quantity}
