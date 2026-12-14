"""Durable reserve-before-dispatch ledger. Uncertain attempts fail closed."""
from contextlib import contextmanager
from decimal import Decimal
import sqlite3
import time
import uuid

from .common import dumps, money

PHASE_LIMITS = {'smoke': Decimal(50), 'comparison': Decimal(350), 'repeatability': Decimal(100)}


class BudgetStop(RuntimeError):
    pass


class Budget:
    def __init__(self, path, *, limit_inr=500, usd_inr=100):
        self.limit, self.fx = money(limit_inr), money(usd_inr)
        if not 0 < self.limit <= 500 or self.fx <= 0:
            raise ValueError('budget_must_be_between_zero_and_500_INR')
        self.path = path
        with self.connection() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY, phase TEXT NOT NULL,
                stage TEXT NOT NULL, reserved TEXT NOT NULL, actual TEXT, state TEXT NOT NULL,
                usage TEXT, created REAL NOT NULL);''')
            config = dumps({'limit_inr': str(self.limit), 'usd_inr': str(self.fx), 'contingency': '1.10'})
            old = db.execute('SELECT value FROM config WHERE id=1').fetchone()
            if old and old[0] != config:
                raise ValueError('cannot_change_existing_budget_or_exchange_rate')
            db.execute('INSERT OR IGNORE INTO config VALUES(1, ?)', (config,))

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def reserve(self, usd, phase, stage):
        reservation = money(usd) * self.fx * Decimal('1.10')
        if reservation <= 0 or phase not in PHASE_LIMITS:
            raise ValueError('invalid_reservation')
        with self.connection() as db:
            rows = db.execute('SELECT phase,reserved,actual,state FROM requests').fetchall()
            if any(row[3] not in ('complete', 'held_unknown') for row in rows):
                raise BudgetStop('previous_attempt_usage_unknown')
            total = sum((money(row[1] if row[3] == 'held_unknown' else row[2]) for row in rows), Decimal(0))
            phase_total = sum((money(row[1] if row[3] == 'held_unknown' else row[2]) for row in rows if row[0] == phase), Decimal(0))
            allowance = PHASE_LIMITS[phase]
            if phase == 'comparison':
                smoke_spent = sum((money(row[1] if row[3] == 'held_unknown' else row[2]) for row in rows if row[0] == 'smoke'), Decimal(0))
                repeat_spent = sum((money(row[1] if row[3] == 'held_unknown' else row[2])
                                    for row in rows if row[0] == 'repeatability'), Decimal(0))
                # The approved plan allows unused allocations to carry forward.
                allowance += PHASE_LIMITS['smoke'] - smoke_spent + max(Decimal(0), PHASE_LIMITS['repeatability'] - repeat_spent)
            elif phase == 'repeatability':
                allowance = self.limit - (total - phase_total)
            if total + reservation > self.limit or phase_total + reservation > allowance:
                raise BudgetStop('not_run_budget')
            identifier = uuid.uuid4().hex
            db.execute('INSERT INTO requests VALUES(?,?,?,?,?,?,?,?)',
                       (identifier, phase, stage, str(reservation), None, 'reserved', None, time.time()))
            return identifier

    def hold_unknown(self, identifier, *, authorization):
        """Keep the full maximum reserved after explicit approval for this request."""
        if not authorization.strip():
            raise ValueError('authorization_required')
        with self.connection() as db:
            row = db.execute('SELECT state FROM requests WHERE id=?', (identifier,)).fetchone()
            if not row or row[0] not in ('reserved', 'unknown'):
                raise ValueError('invalid_reservation_state')
            db.execute("CREATE TABLE IF NOT EXISTS holds (request_id TEXT PRIMARY KEY, authorization TEXT NOT NULL, created REAL NOT NULL)")
            db.execute('INSERT INTO holds VALUES(?,?,?)', (identifier, authorization, time.time()))
            db.execute("UPDATE requests SET state='held_unknown' WHERE id=?", (identifier,))

    def settle(self, identifier, usage):
        raw = usage.get('cost') if isinstance(usage, dict) else None
        with self.connection() as db:
            row = db.execute('SELECT reserved,state FROM requests WHERE id=?', (identifier,)).fetchone()
            if not row or row[1] != 'reserved':
                raise ValueError('invalid_reservation_state')
            if raw is None:
                db.execute("UPDATE requests SET state='unknown',usage=? WHERE id=?", (dumps(usage), identifier))
                return False
            actual = money(raw) * self.fx * Decimal('1.10')
            if actual < 0:
                raise ValueError('negative_provider_cost')
            state = 'overrun' if actual > money(row[0]) else 'complete'
            db.execute('UPDATE requests SET actual=?,state=?,usage=? WHERE id=?',
                       (str(actual), state, dumps(usage), identifier))
            return state == 'complete'

    def records(self):
        with self.connection() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute('SELECT * FROM requests ORDER BY created')]
