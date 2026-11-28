"""시장 작업 스레드에서 관리하는 독립 게임방과 순위."""
from dataclasses import dataclass, field

from bots.manager import BotManager
from market.market import Market


@dataclass
class Room:
    code: str
    market: Market
    bots: BotManager
    members: dict[str, str] = field(default_factory=dict)
    connected: set[str] = field(default_factory=set)
    final_ranking: list[dict] | None = None
    reconnect_until: dict[str, float] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)
    result_id: str | None = None
    result_saved: bool = False
    ended_at: float | None = None

    @property
    def host(self) -> str | None:
        """접속 중이거나 복구 유예 중인 참가자 중 첫 입장자를 반환한다."""
        return next((key for key in self.members if key in self.connected or key in self.reconnect_until), None)

    def ranking(self) -> list[dict]:
        """초기 자산 대비 수익률을 비교하고 종료 결과는 한 번 확정한다."""
        ended = self.market.game_status()['ended']
        if self.final_ranking is None:
            rows = []
            for key, name in self.members.items():
                account = self.market.account_snapshot(key)
                rows.append(dict(account_id=key, nickname=name, equity=account['total_equity'],
                                 initial_equity=account['initial_equity'],
                                 return_percent=account['return_percent']))
            rows.sort(key=lambda row: -row['return_percent'])
            previous = None
            for index, row in enumerate(rows, 1):
                if row['return_percent'] != previous:
                    rank = index
                row['rank'] = rank
                previous = row['return_percent']
            if ended:
                self.final_ranking = rows
        else:
            rows = self.final_ranking
        return [dict(row) for row in rows]
