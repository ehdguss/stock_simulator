"""Tkinter를 호출하지 않고 큐로만 GUI와 통신하는 TCP 작업 스레드."""
import queue
import socket
import threading
from client.tcp_client import TradingClient
from common.game_settings import SNAPSHOT_POLL_SECONDS


class MarketConnection:
    def __init__(self, host: str, port: int, room_request: tuple | None = None):
        """명령·결과 큐와 연결 종료 상태를 초기화한다."""
        self.host, self.port = host, port
        self.room_request = room_request
        self.events = queue.Queue()
        self.commands = queue.Queue()
        self.stop_event = threading.Event()
        self.client = None
        self.selected_code = None
        self.thread = threading.Thread(target=self._run, name="gui-network", daemon=True)

    def start(self) -> None:
        """백그라운드 연결 및 조회 스레드를 시작한다."""
        self.thread.start()

    def place_order(self, data: dict, game_id: int | None = None) -> None:
        """화면에서 입력한 주문을 통신 스레드의 큐에 제출한다."""
        self.submit('PLACE_ORDER', data, game_id)

    def cancel_order(self, order_id: str, game_id: int | None = None) -> None:
        """선택한 주문의 취소를 통신 스레드에 요청한다."""
        self.submit('CANCEL_ORDER', {'order_id': order_id}, game_id)

    def select_stock(self, code: str) -> None:
        """상세 조회할 종목을 작업 큐를 통해 변경한다."""
        self.commands.put(("SELECT_STOCK", code))

    def manage_bot(self, kind: str, data: dict | None = None, game_id: int | None = None) -> None:
        """Bot 추가·중지·재개 요청을 기존 TCP 세션의 작업 큐로 전달한다."""
        self.submit(kind, data, game_id)

    def fetch_participant_trades(self, participant_id: str, cursor: int | None, game_id: int) -> queue.Queue:
        """현재 세션으로 체결 기록을 요청하고 조회 창 전용 응답 큐를 반환한다."""
        response = queue.Queue()
        data = {'participant_id': participant_id, 'cursor': cursor}
        self.commands.put(('GET_PARTICIPANT_TRADES', (data, game_id, response)))
        return response

    def submit(self, kind: str, data: dict | None = None, game_id: int | None = None) -> None:
        """사용자가 명령을 만든 게임 번호를 큐에 함께 보존한다."""
        self.commands.put((kind, dict(data or {}), game_id))

    def close(self) -> None:
        """종료 신호와 소켓 shutdown으로 대기 중인 수신을 해제한다."""
        self.stop_event.set()
        if self.client is not None:
            try:
                self.client.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def leave(self) -> None:
        """서버에 명시적 퇴장을 전달한 뒤 TCP 연결을 닫는다."""
        self.submit('LEAVE_ROOM')

    def _request(self, kind: str, data: dict | None = None, game_id: int | None = None):
        """서버 응답을 확인하고 업무 오류를 화면에 전달할 예외로 변환한다."""
        response = self.client.request(kind, data, game_id=game_id)
        if not response.get("success"):
            error = response.get("error", {})
            raise RuntimeError(f'{error.get("code")}: {error.get("message")}')
        return response["data"]

    def _refresh(self) -> None:
        """서버에서 원자적인 시장 스냅샷을 받아 결과 큐에 전달한다."""
        snapshot = self._request("GET_SNAPSHOT", {"stock_code": self.selected_code})
        self.events.put(("update", snapshot))

    def _run(self) -> None:
        """단일 TCP 세션으로 초기화, 주기 조회, 주문을 순차 처리한다."""
        try:
            self.client = TradingClient(self.host, self.port)
            if self.stop_event.is_set():
                return
            if self.room_request:
                joined = self._request(*self.room_request)
                account, status = joined['account'], joined['game_status']
                self.events.put(('recovery', (status['room_id'], joined['recovery_token'])))
            else:
                account = self._request("CREATE_ACCOUNT")
                status = self._request("START_GAME")
            self.events.put(("connected", (account, status)))
            self._refresh()
            while not self.stop_event.is_set():
                try:
                    command = self.commands.get(timeout=SNAPSHOT_POLL_SECONDS)
                    kind, data = command[:2]
                    game_id = command[2] if len(command) == 3 else None
                except queue.Empty:
                    self._refresh()
                    continue
                if kind == "SELECT_STOCK":
                    self.selected_code = data
                elif kind == 'LEAVE_ROOM':
                    self._request(kind)
                    return
                elif kind == 'GET_PARTICIPANT_TRADES':
                    params, game_id, response = data
                    try:
                        response.put((self._request(kind, params, game_id), None))
                    except RuntimeError as error:
                        response.put((None, str(error)))
                else:
                    event = ('game' if kind in ('START_GAME', 'PAUSE_GAME', 'RESUME_GAME', 'END_GAME', 'NEW_GAME') else
                             'bot' if kind in ('ADD_BOT', 'SET_BOT_ACTIVE', 'STOP_ALL_BOTS') else 'order')
                    try:
                        self.events.put((event, (self._request(kind, data, game_id), None)))
                    except RuntimeError as error:
                        self.events.put((event, (None, str(error))))
                self._refresh()
        except Exception as error:
            if not self.stop_event.is_set():
                self.events.put(("error", str(error)))
        finally:
            if self.client is not None:
                self.client.close()
