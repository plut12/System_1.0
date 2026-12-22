"""Read the local, non-secret ledger identity without creating a missing database."""
import sqlite3
from pathlib import Path
from uuid import UUID


def main():
    path = Path('/var/lib/haigong-sandbox/attempts.sqlite')
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
        print(UUID(db.execute('SELECT ledger_id FROM identity WHERE id=1').fetchone()[0]))


if __name__ == '__main__':
    main()
