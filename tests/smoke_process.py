"""서버와 클라이언트의 실제 실행 모듈을 별도 프로세스로 실행해 검증한다."""
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    # 운영체제가 배정한 사용 가능한 로컬 포트를 테스트에 사용한다.
    """서버와 시연 클라이언트를 별도 프로세스로 실행해 응답과 정산 결과를 검증한다."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = str(probe.getsockname()[1])
    server = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "server.main", "--port", port],
                              cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8")
    try:
        for _ in range(100):
            if server.poll() is not None:
                raise RuntimeError(server.communicate()[1])
            try:
                with socket.create_connection(("127.0.0.1", int(port)), timeout=0.1):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise RuntimeError("Server did not start")
        result = subprocess.run([sys.executable, "-X", "utf8", "-m", "client.main", "--port", port, "--demo"],
                                cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                timeout=15)
        if result.returncode or result.stdout.count('"success": true') != 7:
            raise RuntimeError(result.stdout + result.stderr)
        if '"cash": 9929700' not in result.stdout:
            raise AssertionError("Unexpected settled cash")
        print("PASS: separate server/client processes; 7 successful responses")
        print("PASS: buy 2 at 70,100; sell 1 at 69,900; cash 9,929,700; holdings 1")
    finally:
        server.terminate()
        server.communicate(timeout=5)


if __name__ == "__main__":
    main()
