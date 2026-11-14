from market.models import Order


class OrderBook:
    def __init__(self):
        """해당 종목의 미체결 주문을 보관할 목록을 초기화한다."""
        self.orders: list[Order] = []

    def opposite(self, side: str, account_id: str) -> list[Order]:
        """본인 주문을 제외하고 가격 우선, 접수 순서 우선으로 상대 주문을 반환한다."""
        candidates = [o for o in self.orders if o.remaining_quantity and
                      o.status in ("OPEN", "PARTIAL") and o.side != side and
                      o.account_id != account_id]
        return sorted(candidates, key=lambda o: (
            o.price if side == "BUY" else -o.price, o.sequence))

    def snapshot(self) -> dict:
        """활성 주문의 잔량을 가격별로 합산하여 정렬된 매수·매도 호가를 반환한다."""
        result = {}
        for side, key in (("BUY", "bids"), ("SELL", "asks")):
            levels = {}
            for order in self.orders:
                if order.side == side and order.status in ("OPEN", "PARTIAL"):
                    levels[order.price] = levels.get(order.price, 0) + order.remaining_quantity
            result[key] = [{"price": p, "quantity": levels[p]}
                           for p in sorted(levels, reverse=side == "BUY")]
        return result
