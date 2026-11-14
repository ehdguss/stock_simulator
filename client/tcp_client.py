import socket
from uuid import uuid4
from common.protocol import receive_message, send_message


class TradingClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 5000):
        """지정한 서버 주소와 포트로 TCP 연결을 생성한다."""
        self.socket = socket.create_connection((host, port), timeout=10)

    def request(self, kind: str, data: dict | None = None) -> dict:
        """클라이언트 인스턴스마다 한 번에 하나의 요청을 보내고 응답을 기다린다."""
        request_id = uuid4().hex
        send_message(self.socket, {"type": kind, "request_id": request_id, "data": data or {}})
        response = receive_message(self.socket)
        if response.get("request_id") != request_id:
            raise ValueError("Response request_id mismatch")
        return response

    def close(self) -> None:
        """서버와 연결된 클라이언트 소켓을 닫는다."""
        self.socket.close()

    def __enter__(self):
        """with 문에서 사용할 클라이언트 인스턴스를 반환한다."""
        return self

    def __exit__(self, *args):
        """with 문을 벗어날 때 예외 발생 여부와 관계없이 연결을 닫는다."""
        self.close()
