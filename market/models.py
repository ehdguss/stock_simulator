"""금액과 수량은 정수로 관리하며, 예약 자산은 총잔액과 총보유량에 포함한다."""
from dataclasses import dataclass, field
from fractions import Fraction


@dataclass
class Account:
    account_id: str
    cash: int
    holdings: dict[str, int] = field(default_factory=dict)
    reserved_cash: int = 0
    reserved_shares: dict[str, int] = field(default_factory=dict)
    cost_basis: dict[str, Fraction] = field(default_factory=dict)
    realized_profit: Fraction = Fraction(0)
    initial_equity: int | None = None


@dataclass
class Order:
    order_id: str
    account_id: str
    stock_code: str
    side: str
    order_type: str
    price: int | None
    quantity: int
    remaining_quantity: int
    sequence: int
    status: str = "OPEN"


class MarketError(ValueError):
    def __init__(self, code: str, message: str):
        """시장 처리 오류의 코드와 설명 메시지를 저장한다."""
        super().__init__(message)
        self.code = code
