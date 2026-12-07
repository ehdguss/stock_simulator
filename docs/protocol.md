# TCP 프로토콜

입력 보완: request_id는 1~128자 문자열이어야 하며 잘못된 ID는 INVALID_REQUEST와 null 요청 ID로 응답합니다. NaN·Infinity 같은 비표준 JSON 숫자는 거절합니다. 전송할 응답이 1 MiB를 넘으면 RESPONSE_TOO_LARGE를 반환하고 연결은 유지합니다.

GUI 변경 요청은 입력한 화면의 game_id를 큐에 함께 보관합니다. 이후 새로운 게임의 스냅샷을 받아도 대기 중이던 명령의 번호는 바꾸지 않아 서버에서 이전 게임 요청을 거절할 수 있습니다.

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
| GET_PARTICIPANT_TRADES | participant_id, cursor (선택) | 예; 같은 방의 참가자 체결 |
| GET_GAME_STATUS | {} | 아니오 |
| START_GAME | {} | 예; 공유 20분 타이머를 최초 한 번 시작 |
| PAUSE_GAME | {} | 예; 시간과 모든 신규 주문 정지 |
| RESUME_GAME | {} | 예; 보존한 시간부터 재개 |
| END_GAME | {} | 예; 즉시 종료, 전체 미체결 취소·Bot 중지 |
| NEW_GAME | game_id (현재 종료 게임의 정수 ID) | 예; 초기화 후 새 게임 즉시 시작 |

NEW_GAME은 종료된 게임에만 사용할 수 있습니다. 아직 종료하지 않았다면 GAME_NOT_ENDED, 같은 게임을 다른 사용자가 이미 초기화했다면 GAME_CHANGED를 반환합니다. 성공 응답은 새 게임의 상태이며 game_id가 증가합니다. START_GAME은 기존처럼 상태를 초기화하지 않습니다.

연결된 사용자의 계좌 ID는 유지하고 현금은 초기 자금으로, 주식·원가·손익·예약은 빈 상태로 복원합니다. 시세·거래량·주문장·체결·Bot·타이머를 초기화하고 초기 유동성과 기본 Bot을 다시 생성합니다. 주문 ID의 내부 순번은 재사용하지 않습니다. 계좌 및 게임 상태 응답의 game_id로 클라이언트가 초기화를 감지합니다.

공식 TradingClient는 변경 요청에 최상위 game_id를 함께 보내며 서버는 이전 게임의 주문·Bot·진행 제어 요청을 GAME_CHANGED로 거절합니다. GET_SNAPSHOT 또는 GET_ACCOUNT로 새 상태를 조회한 후 다시 요청할 수 있습니다. 게임 번호를 생략하는 기존 클라이언트와의 호환성은 유지합니다.
| GET_MARKET_TRADES | limit (1~5000, 기본 500) | 아니오; 계좌 ID를 제외한 공개 체결 |
| GET_SNAPSHOT | stock_code (선택) | 예; 시장·계좌·주문·호가·게임 상태를 한 작업에서 조회 |
| LIST_BOTS | {} | 예; 공유 시장의 Bot 목록 |
| ADD_BOT | strategy, interval, quantity (모두 선택) | 예 |
| SET_BOT_ACTIVE | bot_id, active (boolean) | 예; 선택 중지/재개 |
| STOP_ALL_BOTS | {} | 예; 전체 중지 및 Bot 예약 자산 해제 |

Bot 전략 코드는 `MARKET_MAKER`, `RANDOM`, `TREND`, `VALUE`입니다. ADD_BOT 기본값은 RANDOM, 2초, 5주이며 간격은 0.5~60초, 수량은 정수 1~100주입니다. 초기 자산은 서버 설정만 사용하며 요청에서 변경할 수 없습니다. 잘못된 설정은 INVALID_BOT, 등록 수 초과는 BOT_LIMIT, 없는 ID는 UNKNOWN_BOT으로 응답합니다. 게임 종료 후 추가·재개는 GAME_FINISHED로 거절합니다.

GET_SNAPSHOT에는 `bots` 배열을 추가했습니다. 각 항목은 `bot_id`, `strategy`, `name`, `active`, `interval`, `quantity`, `cycles`, `order_count`, `filled_quantity`, `cash`, `total_equity`, `last_error`, `stop_reason`을 포함합니다. 체결 수량은 상대 주문에 의해 체결된 경우까지 합산한 누적 주식 수입니다. 기본 자동 Bot은 최초 START_GAME에서만 추가되며 재접속으로 중복 생성하지 않습니다. 현재 Bot 관리 권한은 기본 시장의 모든 연결 계좌에 공유됩니다.

체결에는 `timestamp`(Unix 초)가 포함됩니다. 공개 체결은 `trade_id`, `stock_code`, `price`, `quantity`, `timestamp`만 반환합니다. GET_SNAPSHOT의 공개 체결은 최근 5,000건으로 제한됩니다. 스냅샷 응답 필드는 `stocks`, `trades`, `account`, `orders`, `book`, `stock_code`, `game_status`입니다.

`GET_PARTICIPANT_TRADES`의 `participant_id`는 같은 방의 `GET_SNAPSHOT` 응답에서 `ranking` 항목의 `account_id`를 사용합니다. 응답에는 최신순으로 최대 100건의 `trades`와 다음 페이지의 `next_cursor`가 있습니다. 각 기록은 공개 체결 정보와 선택한 참가자 기준의 `side`(`BUY` 또는 `SELL`)를 담습니다. 다음 페이지에는 `next_cursor`를 `cursor`로 전달합니다. 마지막 페이지의 `next_cursor`는 null입니다. 조회 요청의 최상위 `game_id`가 현재 게임과 다르면 `GAME_CHANGED`로 응답합니다.

게임 상태는 `started`, `ended`, `started_at`, `ends_at`, `remaining_seconds`를 포함합니다. 게임 시작 전에는 기존 콘솔의 자유 거래를 허용합니다. START_GAME 이후에는 모든 사용자에게 같은 타이머가 적용되며, 종료 후 PLACE_ORDER는 GAME_FINISHED로 거절됩니다. 조회와 기존 주문 취소는 가능합니다. 시간 판정에는 단조 시계를 사용하며, 새 게임 시작 버튼으로 서버 재시작 없이 초기화할 수 있습니다.

시장가의 price는 생략하거나 null을 사용합니다. 지정가는 종목 tick_size의 배수인 양의 정수입니다. 요청 data의 account_id는 항상 거절됩니다. 계좌는 연결 세션에서 선택합니다. 주문 상태는 OPEN, PARTIAL, FILLED, CANCELLED입니다. 부분 체결된 시장가 주문도 잔량이 취소되면 CANCELLED이며 filled_quantity로 체결량을 확인합니다.

request_id는 응답 연결을 위한 값이며 재전송 중복 방지 기능은 아닙니다. 응답을 받지 못한 주문을 재전송하면 중복 주문될 수 있습니다. 거래용 실서비스 인증이나 재접속 프로토콜은 제공하지 않습니다.

## 게임 제어 확장

계좌 응답에는 `initial_equity`, `total_profit`, `return_percent`, `realized_profit`, `positions`를 추가합니다. `positions[종목코드]`는 `average_price`, `cost`, `market_value`, `profit`, `return_percent`를 포함합니다. 보유 종목 수익률은 이동평균 매입 원가 대비 미실현 평가 손익이며, 계좌 수익률은 초기 총자산 대비 실현·미실현 손익을 함께 반영합니다. 원가를 추적하는 내부 유리수 값은 전송 시 일반 숫자로 변환합니다. 최초 지급 주식은 종목 초기 가격을 기준 원가로 사용합니다.

게임 상태에는 `status`(WAITING/RUNNING/PAUSED/ENDED), `paused`, `elapsed_seconds`, `end_reason`을 추가합니다. 종료 사유는 USER_ENDED 또는 TIME_LIMIT이며 종료 전에는 null입니다. ends_at은 진행 중에만 예상 종료 시각을 반환하고 일시정지·종료 시에는 null입니다.

일시정지 중 신규 주문은 GAME_PAUSED로 거절하며 조회·취소·Bot 관리 요청은 허용합니다. 일시정지 중 활성화한 Bot도 실제 주문은 재개 후 실행합니다. 종료 후 재개와 신규 주문은 GAME_FINISHED로 거절합니다. 시작 전 일시정지·재개·종료는 GAME_NOT_STARTED로 거절합니다. 이미 해당 상태인 제어 요청은 같은 상태를 반환합니다. START_GAME은 일시정지를 해제하거나 종료된 게임을 초기화하지 않습니다.

체결의 game_elapsed_seconds는 일시정지를 제외한 경과 시간이며 시작 전 체결은 null입니다. 공개 체결에도 포함합니다. 자연 만료와 수동 종료 모두 전체 미체결 잔량을 취소하고 예약 자산을 반환합니다. GUI는 종료 후 세션을 유지해 결과를 조회합니다.
