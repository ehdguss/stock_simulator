"""서버와 클라이언트가 공유하는 길이 헤더 기반 UTF-8 JSON 통신 규약."""
import json
import struct
import socket

MAX_MESSAGE_SIZE = 1024 * 1024


def reject_nonfinite(value: str) -> None:
    """JSON 표준에 없는 NaN·Infinity 상수를 거절한다."""
    raise ValueError(f'Invalid JSON number: {value}')


def receive_exact(sock: socket.socket, size: int) -> bytes:
    """TCP 데이터가 나뉘어 도착해도 지정한 길이만큼 모두 수신한다."""
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise EOFError("Connection closed")
        data.extend(chunk)
    return bytes(data)


def receive_message(sock: socket.socket) -> dict:
    """길이 헤더와 본문을 수신하고 크기와 JSON 객체 형식을 검증한다."""
    size = struct.unpack("!I", receive_exact(sock, 4))[0]
    if not 0 < size <= MAX_MESSAGE_SIZE:
        raise ValueError("Invalid message size")
    message = json.loads(receive_exact(sock, size).decode("utf-8"), parse_constant=reject_nonfinite)
    if not isinstance(message, dict):
        raise ValueError("Message must be an object")
    return message


def send_message(sock: socket.socket, message: dict) -> None:
    """메시지를 UTF-8 JSON으로 변환하고 길이 헤더와 함께 전송한다."""
    payload = json.dumps(message, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(payload) > MAX_MESSAGE_SIZE:
        raise ValueError("Message too large")
    sock.sendall(struct.pack("!I", len(payload)) + payload)
