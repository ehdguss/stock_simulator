"""시장 작업 스레드 안에서만 실행되는 Bot 수명 주기와 주문 처리."""
from dataclasses import dataclass, field
import logging
import math
from random import Random
import time
from bots.base import BotStrategy
from bots.strategies import STRATEGIES
from common.bot_types import BOT_LABELS
from market.market import Market, positive_int
from market.models import Account, MarketError


@dataclass
class Bot:
    bot_id: str
    strategy_name: str
    strategy: BotStrategy
    interval: float
    quantity: int
    rng: Random
    active: bool = True
    next_run: float = 0
    order_ids: set[str] = field(default_factory=set)
    order_count: int = 0
    cycles: int = 0
    last_error: str = ''
    stop_reason: str = ''


class BotManager:
    def __init__(self, market: Market, settings: dict | None = None):
        """Bot 설정을 검증하고 빈 등록부를 구성한다. 초기 자산은 생성 시에만 지급한다."""
        self.market = market
        self.settings = settings or {}
        self.max_bots = positive_int(self.settings.get('max_bots', 20), 'max_bots')
        self.initial_cash = positive_int(self.settings.get('initial_cash', 100000000), 'bot cash')
        self.initial_shares = positive_int(self.settings.get('initial_shares', 200), 'bot shares')
        self.seed = self.settings.get('seed', 13)
        if type(self.seed) is not int:
            raise ValueError('Bot seed must be an integer')
        self.defaults = self.settings.get('defaults', [])
        if not isinstance(self.defaults, list) or len(self.defaults) > self.max_bots:
            raise ValueError('Invalid default Bot list')
        for spec in self.defaults:
            self.validate(spec)
        self.bots: dict[str, Bot] = {}
        self.defaults_started = False

    @staticmethod
    def validate(data: dict) -> tuple:
        """전략, 간격, 주문 수량을 검증해 서버가 허용한 값만 반환한다."""
        if not isinstance(data, dict) or set(data) - {'strategy', 'interval', 'quantity'}:
            raise MarketError('INVALID_BOT', 'Only strategy, interval, quantity are allowed')
        strategy = data.get('strategy', 'RANDOM')
        interval, quantity = data.get('interval', 2.0), data.get('quantity', 5)
        if not isinstance(strategy, str) or strategy not in STRATEGIES:
            raise MarketError('INVALID_BOT', 'Unknown Bot strategy')
        if type(interval) not in (int, float) or not 0.5 <= interval <= 60 or not math.isfinite(interval):
            raise MarketError('INVALID_BOT', 'interval must be from 0.5 to 60 seconds')
        if type(quantity) is not int or not 1 <= quantity <= 100:
            raise MarketError('INVALID_BOT', 'quantity must be an integer from 1 to 100')
        return strategy, float(interval), quantity

    def add(self, data: dict) -> dict:
        """독립된 자산을 가진 Bot을 등록하며 종료된 게임에는 추가하지 않는다."""
        strategy, interval, quantity = self.validate(data)
        if self.market.game_status()['ended']:
            raise MarketError('GAME_FINISHED', 'Game time has ended')
        if len(self.bots) >= self.max_bots:
            raise MarketError('BOT_LIMIT', 'Maximum registered Bot count reached')
        bot_id = f'bot-{len(self.bots) + 1}'
        self.market.accounts[bot_id] = Account(bot_id, self.initial_cash,
            {code: self.initial_shares for code in self.market.stocks})
        self.bots[bot_id] = Bot(bot_id, strategy, STRATEGIES[strategy](), interval,
                               quantity, Random(self.seed + len(self.bots)))
        return self.describe(self.bots[bot_id])

    def start_defaults(self) -> None:
        """서버 설정의 기본 Bot을 최초 게임 시작 시 한 번만 등록한다."""
        if not self.defaults_started:
            self.defaults_started = True
            for spec in self.defaults:
                if len(self.bots) < self.max_bots:
                    self.add(spec)

    def reset(self) -> None:
        """새 게임에서 Bot 상태·기록을 비우고 기본 구성을 다시 생성할 수 있도록 한다."""
        self.bots.clear()
        self.defaults_started = False

    def cancel_pending(self, bot: Bot) -> None:
        """해당 Bot의 활성 주문만 취소해 예약 자산을 되돌린다."""
        for order_id in bot.order_ids:
            order = self.market.orders[order_id]
            if order.status in ('OPEN', 'PARTIAL'):
                self.market.cancel_order(bot.bot_id, order_id)
        bot.order_ids.clear()

    def set_active(self, bot_id: str, active: bool) -> dict:
        """Bot을 중지·재개하며 중지 시 잔량을 취소하고 재개 시 자산을 추가하지 않는다."""
        if not isinstance(bot_id, str) or bot_id not in self.bots:
            raise MarketError('UNKNOWN_BOT', 'Unknown Bot id')
        if type(active) is not bool:
            raise MarketError('INVALID_BOT', 'active must be boolean')
        if active and self.market.game_status()['ended']:
            raise MarketError('GAME_FINISHED', 'Game time has ended')
        bot = self.bots[bot_id]
        if not active:
            self.cancel_pending(bot)
        bot.active, bot.next_run = active, 0
        bot.stop_reason = '' if active else '사용자 중지'
        return self.describe(bot)

    def stop_all(self, reason: str = '서버 종료') -> list[dict]:
        """모든 Bot을 중지하고 미체결 예약 자산을 해제한다."""
        for bot in self.bots.values():
            if bot.active or bot.order_ids:
                self.cancel_pending(bot)
                bot.active = False
                bot.stop_reason = reason
        return self.list_bots()

    def describe(self, bot: Bot) -> dict:
        """공유 화면에 필요한 Bot 상태와 서버 평가 자산을 복사한다."""
        account = self.market.account_snapshot(bot.bot_id)
        filled = sum(t['quantity'] for t in self.market.trades
                     if bot.bot_id in (t['buyer'], t['seller']))
        return {'bot_id': bot.bot_id, 'strategy': bot.strategy_name,
                'name': BOT_LABELS[bot.strategy_name], 'active': bot.active,
                'interval': bot.interval, 'quantity': bot.quantity,
                'cycles': bot.cycles, 'order_count': bot.order_count,
                'filled_quantity': filled, 'cash': account['cash'],
                'total_equity': account['total_equity'], 'last_error': bot.last_error,
                'stop_reason': bot.stop_reason}

    def list_bots(self) -> list[dict]:
        """등록된 Bot의 실행 상태를 반환한다."""
        return [self.describe(bot) for bot in self.bots.values()]

    def context(self, bot: Bot) -> dict:
        """전략용 시장·계좌·최근 체결 이력을 복사해 직접 상태 변경을 차단한다."""
        history = {code: [] for code in self.market.stocks}
        for trade in reversed(self.market.trades):
            prices = history[trade['stock_code']]
            if len(prices) < 20:
                prices.append(trade['price'])
            if all(len(values) >= 20 for values in history.values()):
                break
        return {'stocks': [dict(s) for s in self.market.stocks.values()],
                'books': {code: book.snapshot() for code, book in self.market.books.items()},
                'account': self.market.account_snapshot(bot.bot_id),
                'history': {code: list(reversed(values)) for code, values in history.items()}}

    def tick(self) -> None:
        """실행 시각이 된 Bot의 주문을 동일한 시장 엔진에 순차 제출한다."""
        status = self.market.game_status()
        if status['ended']:
            if any(bot.active or bot.order_ids for bot in self.bots.values()):
                self.stop_all('게임 종료')
            return
        if not status['started'] or status['paused']:
            return
        now = time.monotonic()
        for bot in self.bots.values():
            if not bot.active or now < bot.next_run:
                continue
            bot.next_run = now + bot.interval
            try:
                self.cancel_pending(bot)
                bot.cycles += 1
                bot.last_error = ''
                for data in bot.strategy.decide(self.context(bot), bot.rng, bot.quantity):
                    account = self.market.account_snapshot(bot.bot_id)
                    available = ((account['available_cash'] // data['price']) if data['side'] == 'BUY'
                                 else account['available_shares'].get(data['stock_code'], 0))
                    data['quantity'] = min(data['quantity'], available)
                    if data['quantity'] <= 0:
                        continue
                    result = self.market.place_order(bot.bot_id, data)
                    bot.order_count += 1
                    if result['status'] in ('OPEN', 'PARTIAL'):
                        bot.order_ids.add(result['order_id'])
            except MarketError as error:
                bot.last_error = f'{error.code}: {error}'
            except Exception:
                logging.exception('Bot failed: %s', bot.bot_id)
                self.cancel_pending(bot)
                bot.active, bot.stop_reason = False, '전략 오류'
                bot.last_error = '전략 실행 중 내부 오류'
