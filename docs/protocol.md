# TCP 프로토콜

메시지는 4바이트 unsigned big-endian 본문 길이와 UTF-8 JSON 객체로 구성됩니다. 최대 본문은 1 MiB입니다. 수신은 정확한 길이까지 반복합니다. 잘못된 JSON/길이에 오류 응답을 보낸 후 연결을 종료합니다. 클라이언트별 수신 타임아웃은 30초입니다.

요청 예:

```json
{"type":"PLACE_ORDER","request_id":"r1","data":{"stock_code":"STK001","side":"BUY","order_type":"LIMIT","price":70100,"quantity":2}}
```

성공 응답은 `type: RESULT`, 동일한 `request_id`, `success: true`, `data`를 반환합니다. 실패 응답은 `type: ERROR`, `success: false`, `error: {code, message}`를 반환합니다.

| 요청 | data | 계좌 필요 |
|---|---|---|
| CREATE_ACCOUNT | {} | 아니오; 연결당 한 번 |
| LIST_STOCKS | {} | 아니오 |
| GET_STOCK / GET_BOOK | stock_code | 아니오 |
| GET_ACCOUNT | {} | 예 |
| PLACE_ORDER | stock_code, side, order_type, quantity, price | 예 |
| CANCEL_ORDER | order_id | 예 |
| GET_ORDERS / GET_TRADES | {} | 예; 본인 기록만 |

시장가의 price는 생략하거나 null을 사용합니다. 지정가는 종목 tick_size의 배수인 양의 정수입니다. 요청 data의 account_id는 항상 거절됩니다. 계좌는 연결 세션에서 선택합니다. 주문 상태는 OPEN, PARTIAL, FILLED, CANCELLED입니다. 부분 체결된 시장가 주문도 잔량이 취소되면 CANCELLED이며 filled_quantity로 체결량을 확인합니다.

request_id는 응답 연결을 위한 값이며 재전송 중복 방지 기능은 아닙니다. 응답을 받지 못한 주문을 재전송하면 중복 주문될 수 있습니다. 거래용 실서비스 인증이나 재접속 프로토콜은 제공하지 않습니다.
