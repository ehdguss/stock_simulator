"""서버가 관리하는 시장. 초기화 이후에는 MarketWorker를 통해 호출한다."""
from dataclasses import asdict
import math
import time
from fractions import Fraction
from common.game_settings import GAME_DURATION_SECONDS
from market.models import Account, Order, MarketError
from market.order_book import OrderBook


PUBLIC_TRADE_FIELDS = ('trade_id', 'stock_code', 'price', 'quantity', 'timestamp', 'game_elapsed_seconds')
PARTICIPANT_TRADES_PAGE_SIZE = 100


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
        if not isinstance(stocks, list) or not stocks:
            raise ValueError('Stock settings must be a nonempty list')
        self.stocks = {}
        for source in stocks:
            if not isinstance(source, dict):
                raise ValueError('Each stock setting must be an object')
            stock = dict(source)
            required = {'code', 'name', 'initial_price', 'reference_value', 'volatility', 'tick_size'}
            if not required <= stock.keys():
                raise ValueError('Stock settings are missing required fields')
            for key in ('code', 'name'):
                if not isinstance(stock.get(key), str) or not stock[key].strip():
                    raise ValueError(f'Stock {key} must be a nonempty string')
            if stock['code'] in self.stocks:
                raise ValueError(f'Duplicate stock code: {stock["code"]}')
            positive_int(stock["initial_price"], "initial_price")
            positive_int(stock["tick_size"], "tick_size")
            positive_int(stock['reference_value'], 'reference_value')
            volatility = stock['volatility']
            if type(volatility) not in (int, float) or not 0 <= volatility <= 1 or not math.isfinite(volatility):
                raise ValueError('volatility must be a finite number from 0 to 1')
            if stock['initial_price'] % stock['tick_size']:
                raise ValueError('Initial price must respect tick size')
            stock.update(last_price=stock["initial_price"], volume=0)
            self.stocks[stock["code"]] = stock
        self.books = {code: OrderBook() for code in self.stocks}
        self.accounts: dict[str, Account] = {}
        self.orders: dict[str, Order] = {}
        self.trades: list[dict] = []
        self.sequence = 0
        self.game_duration_seconds = GAME_DURATION_SECONDS
        self.game_started_at = None
        self.game_deadline = None
        self.game_paused_remaining = None
        self.game_ended = False
        self.game_end_reason = None
        self.game_elapsed_at_end = 0.0
        self.game_id = 1
        self.account_sequence = 0

    def game_status(self) -> dict:
        """진행·일시정지·종료 상태와 실제 게임 경과 시간을 반환한다."""
        remaining = (self.game_duration_seconds if self.game_deadline is None else
                     self.game_paused_remaining if self.game_paused_remaining is not None else
                     max(0, self.game_deadline - time.monotonic()))
        if self.game_started_at is not None and not self.game_ended and remaining <= 0:
            self._finish_game('TIME_LIMIT')
        paused = self.game_paused_remaining is not None and not self.game_ended
        elapsed = self.game_elapsed_at_end if self.game_ended else self.game_duration_seconds - remaining
        return {"started": self.game_started_at is not None,
                "game_id": self.game_id,
                "ended": self.game_ended, "paused": paused,
                "status": ('ENDED' if self.game_ended else 'PAUSED' if paused else
                           'RUNNING' if self.game_started_at is not None else 'WAITING'),
                "end_reason": self.game_end_reason,
                "elapsed_seconds": max(0, elapsed),
                "started_at": self.game_started_at,
                "ends_at": (time.time() + remaining if self.game_started_at is not None
                            and not paused and not self.game_ended else None),
                "remaining_seconds": 0 if self.game_ended else math.ceil(remaining)}

    def start_game(self) -> dict:
        """공유 시장의 제한 시간을 한 번만 시작하며 기존 게임은 초기화하지 않는다."""
        if self.game_started_at is None:
            self.game_started_at = time.time()
            self.game_deadline = time.monotonic() + self.game_duration_seconds
        return self.game_status()

    def pause_game(self) -> dict:
        """남은 시간을 고정하고 재개 전까지 모든 신규 주문을 차단한다."""
        status = self.game_status()
        if status['ended']:
            raise MarketError('GAME_FINISHED', 'Game has ended')
        if not status['started']:
            raise MarketError('GAME_NOT_STARTED', 'Start game first')
        if not status['paused']:
            self.game_paused_remaining = max(0, self.game_deadline - time.monotonic())
        return self.game_status()

    def resume_game(self) -> dict:
        """일시정지 시 보존한 남은 시간부터 게임을 재개한다."""
        status = self.game_status()
        if status['ended']:
            raise MarketError('GAME_FINISHED', 'Game has ended')
        if not status['started']:
            raise MarketError('GAME_NOT_STARTED', 'Start game first')
        if self.game_paused_remaining is not None:
            self.game_deadline = time.monotonic() + self.game_paused_remaining
            self.game_paused_remaining = None
        return self.game_status()

    def _finish_game(self, reason: str) -> None:
        """종료를 확정하고 모든 계좌의 미체결 주문을 취소해 예약 자산을 반환한다."""
        if self.game_ended:
            return
        remaining = (self.game_paused_remaining if self.game_paused_remaining is not None else
                     max(0, self.game_deadline - time.monotonic()))
        self.game_elapsed_at_end = max(0, self.game_duration_seconds - remaining)
        self.game_ended, self.game_end_reason = True, reason
        for order in self.orders.values():
            if order.status in ('OPEN', 'PARTIAL'):
                self.cancel_order(order.account_id, order.order_id)

    def end_game(self) -> dict:
        """게임을 즉시 종료하고 최종 자산과 거래 기록을 보존한다."""
        if not self.game_status()['started']:
            raise MarketError('GAME_NOT_STARTED', 'Start game first')
        self._finish_game('USER_ENDED')
        return self.game_status()

    def public_trades(self, limit: int = 5000) -> list[dict]:
        """차트용 체결 정보를 반환하며 거래 당사자 계좌는 공개하지 않는다."""
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise MarketError("INVALID_REQUEST", "limit must be an integer from 1 to 5000")
        return [{key: trade[key] for key in PUBLIC_TRADE_FIELDS} for trade in self.trades[-limit:]]

    def participant_trades(self, participant_id: str, cursor: int | None = None) -> dict:
        """참가자의 체결을 최신순으로 읽고 다음 페이지의 시작 위치를 반환한다."""
        if cursor is None:
            cursor = len(self.trades)
        elif type(cursor) is not int or not 0 <= cursor <= len(self.trades):
            raise MarketError('INVALID_REQUEST', 'Invalid trade history cursor')

        page = []
        for index in range(cursor - 1, -1, -1):
            trade = self.trades[index]
            if participant_id not in (trade['buyer'], trade['seller']):
                continue
            if len(page) == PARTICIPANT_TRADES_PAGE_SIZE:
                return {'trades': page, 'next_cursor': index + 1}
            row = {key: trade[key] for key in PUBLIC_TRADE_FIELDS}
            row['side'] = 'BUY' if trade['buyer'] == participant_id else 'SELL'
            page.append(row)
        return {'trades': page, 'next_cursor': None}

    def reset_game(self, player_ids: set[str]) -> None:
        """연결 계좌의 식별자는 유지하고 이전 게임의 시장·자산·기록·시간을 초기화한다."""
        if not self.game_status()['ended']:
            raise MarketError('GAME_NOT_ENDED', 'End the current game before starting a new one')
        next_game, sequence = self.game_id + 1, self.sequence
        account_sequence = self.account_sequence
        # 런타임 시세 대신 설정 필드만 복원한다. 외부의 기존 Market 참조는 유지한다.
        keys = ('code', 'name', 'initial_price', 'reference_value', 'volatility', 'tick_size')
        fresh = Market([{key: stock[key] for key in keys} for stock in self.stocks.values()], self.initial_cash)
        fresh.game_duration_seconds = self.game_duration_seconds
        fresh.game_id, fresh.sequence = next_game, sequence
        fresh.account_sequence = account_sequence
        for account_id in player_ids:
            fresh.accounts[account_id] = Account(account_id, self.initial_cash)
        self.__dict__.update(fresh.__dict__)

    def snapshot(self, account_id: str, code: str | None = None) -> dict:
        """같은 작업 안에서 GUI에 필요한 시장·계좌·호가 정보를 함께 복사한다."""
        status = self.game_status()
        if code is not None:
            self.require_stock(code)
        return {"stocks": [dict(s) for s in self.stocks.values()],
                "trades": self.public_trades(), "account": self.account_snapshot(account_id),
                "orders": [self.order_snapshot(o) for o in self.orders.values()
                           if o.account_id == account_id],
                "book": self.books[code].snapshot() if code else {"asks": [], "bids": []},
                "stock_code": code, "game_status": status}

    def create_account(self) -> dict:
        """고유 계좌 ID와 초기 자금을 가진 신규 계좌를 만들고 조회 정보를 반환한다."""
        self.account_sequence += 1
        account_id = f"user-{self.account_sequence}"
        self.accounts[account_id] = Account(account_id, self.initial_cash)
        return self.account_snapshot(account_id)

    def account_snapshot(self, account_id: str) -> dict:
        """계좌 자산을 복사하고 주문 가능 자산과 현재가 기준 총평가액을 계산한다."""
        account = self.accounts[account_id]
        self.prepare_account_basis(account)
        result = asdict(account)
        result['game_id'] = self.game_id
        result['cost_basis'] = {code: float(cost) for code, cost in account.cost_basis.items()}
        result['realized_profit'] = float(account.realized_profit)
        result["available_cash"] = account.cash - account.reserved_cash
        result["available_shares"] = {c: q - account.reserved_shares.get(c, 0)
                                      for c, q in account.holdings.items()}
        result["total_equity"] = account.cash + sum(
            q * self.stocks[c]["last_price"] for c, q in account.holdings.items())
        result['initial_cash'] = self.initial_cash
        result['total_profit'] = result['total_equity'] - account.initial_equity
        result['return_percent'] = (result['total_profit'] / account.initial_equity * 100
                                    if account.initial_equity else 0.0)
        result['positions'] = {}
        for code, quantity in account.holdings.items():
            if quantity <= 0:
                continue
            cost = account.cost_basis[code]
            value = quantity * self.stocks[code]['last_price']
            profit = Fraction(value) - cost
            result['positions'][code] = {'average_price': float(cost / quantity),
                'cost': float(cost), 'market_value': value, 'profit': float(profit),
                'return_percent': float(profit / cost * 100) if cost else 0.0}
        return result

    def prepare_account_basis(self, account: Account) -> None:
        """최초 지급 주식은 초기 가격으로 평가하고 원금·매입 원가를 한 번만 설정한다."""
        if account.initial_equity is None:
            account.initial_equity = account.cash + sum(
                q * self.stocks[c]['initial_price'] for c, q in account.holdings.items())
        for code, quantity in account.holdings.items():
            account.cost_basis.setdefault(code, Fraction(quantity * self.stocks[code]['initial_price']))

    def require_stock(self, code: str) -> dict:
        """종목 코드의 유효성과 등록 여부를 확인하고 해당 종목 정보를 반환한다."""
        if not isinstance(code, str) or code not in self.stocks:
            raise MarketError("UNKNOWN_STOCK", "Unknown stock code")
        return self.stocks[code]

    def place_order(self, account_id: str, data: dict) -> dict:
        """검증, 자산 예약, 주문 매칭, 정산을 하나의 순차 작업으로 처리한다."""
        status = self.game_status()
        if status["ended"]:
            raise MarketError("GAME_FINISHED", "Game has ended; start a new game to trade again")
        if status['paused']:
            raise MarketError('GAME_PAUSED', 'Game is paused')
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
            self.prepare_account_basis(buyer)
            self.prepare_account_basis(seller)
            # 이동평균 원가를 유리수로 보관해 부분 매도 시 반올림 오차를 누적하지 않는다.
            sold_cost = seller.cost_basis[code] * amount / seller.holdings[code]
            seller.cost_basis[code] -= sold_cost
            seller.realized_profit += execution_price * amount - sold_cost
            buyer.cost_basis[code] = buyer.cost_basis.get(code, Fraction(0)) + execution_price * amount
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
                                "seller": sell.account_id, "timestamp": time.time(),
                                "game_elapsed_seconds": status['elapsed_seconds'] if status['started'] else None})
        if order.remaining_quantity:
            if kind == "LIMIT":
                self.books[code].orders.append(order)
            else:
                if side == "SELL":
                    account.reserved_shares[code] -= order.remaining_quantity
                order.status = "CANCELLED"
        # Bot이 호가를 반복 갱신해도 주문장에는 활성 주문만 유지한다.
        self.books[code].orders = [o for o in self.books[code].orders
                                  if o.status in ('OPEN', 'PARTIAL')]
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
        self.books[order.stock_code].orders = [o for o in self.books[order.stock_code].orders
                                               if o.order_id != order_id]
        return self.order_snapshot(order)
