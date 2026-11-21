"""조회와 변경을 순차 처리하여 정산 중간 상태가 응답에 노출되지 않도록 한다."""
from concurrent.futures import Future
from queue import Queue
from threading import Lock, Thread, current_thread


class MarketWorker:
    def __init__(self):
        """작업 큐를 생성하고 시장 작업을 순차 처리할 전용 스레드를 시작한다."""
        self.queue = Queue(maxsize=1024)
        self.lock = Lock()
        self.closed = False
        self.thread = Thread(target=self.run, name="market-worker", daemon=True)
        self.thread.start()

    def run(self) -> None:
        """큐에서 작업을 꺼내 실행하고 결과 또는 예외를 요청한 스레드에 전달한다."""
        while True:
            item = self.queue.get()
            if item is None:
                return
            future, function, args = item
            try:
                future.set_result(function(*args))
            except Exception as error:
                future.set_exception(error)

    def call(self, function, *args):
        """함수와 인자를 작업 큐에 등록하고 완료된 결과를 받거나 예외를 전달받는다."""
        if current_thread() is self.thread:
            return function(*args)
        future = Future()
        with self.lock:
            if self.closed:
                raise RuntimeError('Market worker is closed')
            self.queue.put((future, function, args))
        return future.result()

    def close(self) -> None:
        """종료 신호를 큐에 넣고 앞선 작업과 작업 스레드가 종료될 때까지 기다린다."""
        with self.lock:
            if not self.closed:
                self.closed = True
                self.queue.put(None)
        self.thread.join()
