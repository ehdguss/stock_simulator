"""Bot 개수와 관계없이 하나의 스케줄러만 사용한다."""
import logging
from threading import Event, Thread
from bots.manager import BotManager
from server.market_worker import MarketWorker


class BotRunner:
    def __init__(self, worker: MarketWorker, manager: BotManager):
        """시장 작업 큐에 주기적 Bot 작업을 전달할 스레드를 시작한다."""
        self.worker, self.manager = worker, manager
        self.stopping = Event()
        self.thread = Thread(target=self.run, name='bot-scheduler', daemon=True)
        self.thread.start()

    def run(self) -> None:
        """시장을 직접 읽지 않고 일정 간격으로 큐에 작업을 제출한다."""
        while not self.stopping.wait(0.25):
            try:
                self.worker.call(self.manager.tick)
            except Exception:
                logging.exception('Bot scheduler failed')

    def close(self) -> None:
        """스케줄러를 먼저 종료해 시장 큐가 닫힌 뒤 작업이 제출되지 않도록 한다."""
        self.stopping.set()
        self.thread.join()
