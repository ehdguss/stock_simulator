"""종료된 경기와 최종 순위를 SQLite에 보관한다."""
import sqlite3
from contextlib import closing
from pathlib import Path


class Results:
    def __init__(self, path: Path):
        """최종 경기 결과와 참가자 결과 테이블을 준비한다."""
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS game_results (
                    id TEXT PRIMARY KEY, room TEXT NOT NULL, started REAL NOT NULL,
                    ended REAL NOT NULL, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS player_results (
                    game_id TEXT NOT NULL REFERENCES game_results(id),
                    player_id TEXT NOT NULL, nickname TEXT NOT NULL,
                    initial_equity INTEGER NOT NULL, equity INTEGER NOT NULL,
                    return_percent REAL NOT NULL, rank INTEGER NOT NULL,
                    PRIMARY KEY (game_id, player_id)
                );
            ''')

    def save(self, game: tuple, rows: list[dict]) -> None:
        """경기와 순위를 한 트랜잭션에서 저장하고 같은 경기의 재저장을 무시한다."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('PRAGMA foreign_keys = ON')
            inserted = db.execute('INSERT OR IGNORE INTO game_results VALUES (?, ?, ?, ?, ?)', game)
            if inserted.rowcount:
                db.executemany('INSERT INTO player_results VALUES (?, ?, ?, ?, ?, ?, ?)', [
                    (game[0], row['account_id'], row['nickname'], row['initial_equity'],
                     row['equity'], row['return_percent'], row['rank']) for row in rows])

    def recent(self) -> list[dict]:
        """최근 20경기와 각 경기의 확정 순위를 반환한다."""
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            games = [dict(row) for row in db.execute(
                'SELECT * FROM game_results ORDER BY ended DESC, id DESC LIMIT 20')]
            for game in games:
                game['ranking'] = [dict(row) for row in db.execute(
                    '''SELECT nickname, initial_equity, equity, return_percent, rank
                       FROM player_results WHERE game_id = ? ORDER BY rank, player_id''', (game['id'],))]
            return games
