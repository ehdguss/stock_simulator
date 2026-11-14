"""서버가 관리하는 시장. 초기화 이후에는 MarketWorker를 통해 호출한다."""
from dataclasses import asdict
from market.models import Account, Order, MarketError
from market.order_book import OrderBook


def positive_int(value: object, name: str) -> int:
    """값이 bool을 제외한 양의 정수인지 확인하고 잘못된 값은 거절한다."""
    if type(value) is not int or value <= 0:
        raise MarketError("INVALID_ORDER", f"{name} must be a positive integer")
    return value


class Market:
    def __init__(self, stocks: list[dict], initial_cash: int = 10000000):
        """종목 설정을 검증하고 기본 시장의 주문장, 계좌, 거래 기록을 초기화한다."""
        self.room_id = "default"
        self.initial_cash = positive_int(initial_cash, "initial_cash")
        self.stocks = {}
        for source in stocks:
            stock = dict(source)
            positive_int(stock["initial_price"], "initial_price")
            positive_int(stock["tick_size"], "tick_size")
            stock.update(last_price=stock["initial_price"], volume=0)
            self.stocks[stock["code"]] = stock
        self.books = {code: OrderBook() for code in self.stocks}
        self.accounts: dict[str, Account] = {}
        self.orders: dict[str, Order] = {}
        self.trades: list[dict] = []
        self.sequence = 0

    def create_account(self) -> dict:
        """고유 계좌 ID와 초기 자금을 가진 신규 계좌를 만들고 조회 정보를 반환한다."""
        account_id = f"user-{len(self.accounts) + 1}"
        self.accounts[account_id] = Account(account_id, self.initial_cash)
        return self.account_snapshot(account_id)

    def account_snapshot(self, account_id: str) -> dict:
        """계좌 자산을 복사하고 주문 가능 자산과 현재가 기준 총평가액을 계산한다."""
        account = self.accounts[account_id]
        result = asdict(account)
        result["available_cash"] = account.cash - account.reserved_cash
        result["available_shares"] = {c: q - account.reserved_shares.get(c, 0)
                                      for c, q in account.holdings.items()}
        result["total_equity"] = account.cash + sum(
            q * self.stocks[c]["last_price"] for c, q in account.holdings.items())
        return result

    def require_stock(self, code: str) -> dict:
        """종목 코드의 유효성과 등록 여부를 확인하고 해당 종목 정보를 반환한다."""
        if not isinstance(code, str) or code not in self.stocks:
            raise MarketError("UNKNOWN_STOCK", "Unknown stock code")
        return self.stocks[code]

    def place_order(self, account_id: str, data: dict) -> dict:
        """검증, 자산 예약, 주문 매칭, 정산을 하나의 순차 작업으로 처리한다."""
        code = data.get("stock_code")
        stock = self.require_stock(code)
        side, kind = data.get("side"), data.get("order_type")
        if side not in ("BUY", "SELL") or kind not in ("LIMIT", "MARKET"):
            raise MarketError("INVALID_ORDER", "Invalid side or order type")
        quantity = positive_int(data.get("quantity"), "quantity")
        price = data.get("price")
        if kind == "LIMIT":
            positive_int(price, "price")
            if price % stock["tick_size"]:
                raise MarketError("INVALID_ORDER", "Price must respect tick size")
        elif price is not None:
            raise MarketError("INVALID_ORDER", "Market order price must be null")
        account = self.accounts[account_id]
        if side == "BUY" and kind == "LIMIT":
            if account.cash - account.reserved_cash < price * quantity:
                raise MarketError("INSUFFICIENT_CASH", "Insufficient available cash")
            account.reserved_cash += price * quantity
        if side == "SELL":
            if account.holdings.get(code, 0) - account.reserved_shares.get(code, 0) < quantity:
                raise MarketError("INSUFFICIENT_SHARES", "Insufficient available shares")
            account.reserved_shares[code] = account.reserved_shares.get(code, 0) + quantity
        self.sequence += 1
        order = Order(f"ord-{self.sequence}", account_id, code, side, kind,
                      price, quantity, quantity, self.sequence)
        self.orders[order.order_id] = order
        for resting in self.books[code].opposite(side, account_id):
            if not order.remaining_quantity:
                break
            execution_price = resting.price
            if kind == "LIMIT" and ((side == "BUY" and execution_price > price) or
                                    (side == "SELL" and execution_price < price)):
                break
            amount = min(order.remaining_quantity, resting.remaining_quantity)
            if side == "BUY" and kind == "MARKET":
                amount = min(amount, (account.cash - account.reserved_cash) // execution_price)
            if amount == 0:
                break
            buy, sell = (order, resting) if side == "BUY" else (resting, order)
            buyer, seller = self.accounts[buy.account_id], self.accounts[sell.account_id]
            # 매수 예약금은 주문 당시 지정가를 기준으로 해제하여 가격 개선분도 반환한다.
            if buy.order_type == "LIMIT":
                buyer.reserved_cash -= buy.price * amount
            seller.reserved_shares[code] -= amount
            buyer.cash -= execution_price * amount
            seller.cash += execution_price * amount
            buyer.holdings[code] = buyer.holdings.get(code, 0) + amount
            seller.holdings[code] -= amount
            for current in (order, resting):
                current.remaining_quantity -= amount
                current.status = "FILLED" if current.remaining_quantity == 0 else "PARTIAL"
            stock["last_price"] = execution_price
            stock["volume"] += amount
            self.trades.append({"trade_id": f"trade-{len(self.trades) + 1}",
                                "stock_code": code, "price": execution_price,
                                "quantity": amount, "buyer": buy.account_id,
                                "seller": sell.account_id})
        if order.remaining_quantity:
            if kind == "LIMIT":
                self.books[code].orders.append(order)
            else:
                if side == "SELL":
                    account.reserved_shares[code] -= order.remaining_quantity
                order.status = "CANCELLED"
        return self.order_snapshot(order)

    @staticmethod
    def order_snapshot(order: Order) -> dict:
        """주문 정보를 사전으로 복사하고 누적 체결 수량을 추가한다."""
        result = asdict(order)
        result["filled_quantity"] = order.quantity - order.remaining_quantity
        return result

    def cancel_order(self, account_id: str, order_id: str) -> dict:
        """본인의 미체결 주문을 취소하고 남은 현금 또는 주식 예약을 해제한다."""
        order = self.orders.get(order_id) if isinstance(order_id, str) else None
        if order is None or order.account_id != account_id:
            raise MarketError("UNKNOWN_ORDER", "Order not found for this account")
        if order.status not in ("OPEN", "PARTIAL"):
            raise MarketError("ORDER_CLOSED", "Order is already closed")
        account = self.accounts[account_id]
        if order.side == "BUY":
            account.reserved_cash -= order.price * order.remaining_quantity
        else:
            account.reserved_shares[order.stock_code] -= order.remaining_quantity
        order.status = "CANCELLED"
        return self.order_snapshot(order)
