"""Everything the order desk remembers. SQLite by default, Postgres through ORDERDESK_DB."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime

import sqlalchemy as sa

from .gateway import CapReached

meta = sa.MetaData()

orders = sa.Table(
    "orders", meta,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("received_at", sa.String, nullable=False),
    sa.Column("message_key", sa.String, unique=True),  # the same email delivered twice is one order
    sa.Column("sender", sa.String, nullable=False, default=""),
    sa.Column("subject", sa.String, nullable=False, default=""),
    sa.Column("status", sa.String, nullable=False, index=True),
    sa.Column("customer_number", sa.String, index=True),
    sa.Column("clerk", sa.String, index=True),
    sa.Column("read", sa.JSON),
    sa.Column("draft", sa.JSON),
    sa.Column("final", sa.JSON),  # the order a person approved, or the agent wrote
    sa.Column("masked", sa.JSON),
    sa.Column("reference", sa.String),
    sa.Column("comparison", sa.JSON),
    sa.Column("note", sa.String),
    sa.Column("cost_usd", sa.Float, nullable=False, default=0.0),
)
files = sa.Table(
    "files", meta,
    sa.Column("order_id", sa.ForeignKey("orders.id"), primary_key=True),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("content", sa.LargeBinary, nullable=False),
)
steps = sa.Table(
    "steps", meta,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("order_id", sa.ForeignKey("orders.id"), index=True, nullable=False),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("state", sa.String, nullable=False),
    sa.Column("detail", sa.String, nullable=False, default=""),
    sa.Column("ms", sa.Integer, nullable=False, default=0),
)
aliases = sa.Table(
    "aliases", meta,
    sa.Column("customer_number", sa.String, primary_key=True),
    sa.Column("code", sa.String, primary_key=True),
    sa.Column("sku", sa.String, nullable=False),
    sa.Column("added_by", sa.String, nullable=False),
)
modes = sa.Table(
    "modes", meta,
    sa.Column("customer_number", sa.String, primary_key=True),
    sa.Column("mode", sa.String, nullable=False),
    sa.Column("since", sa.String, nullable=False),
    sa.Column("set_by", sa.String, nullable=False),
)
spending = sa.Table(
    "spending", meta,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("month", sa.String, index=True, nullable=False),
    sa.Column("usd", sa.Float, nullable=False),
    sa.Column("settled", sa.Boolean, nullable=False, default=False),
)
settings = sa.Table("settings", meta, sa.Column("name", sa.String, primary_key=True), sa.Column("value", sa.String, nullable=False))
log = sa.Table(
    "log", meta,
    sa.Column("seq", sa.Integer, primary_key=True, autoincrement=False),
    sa.Column("at", sa.String, nullable=False),
    sa.Column("actor", sa.String, nullable=False),
    sa.Column("acting_for", sa.String),
    sa.Column("action", sa.String, nullable=False),
    sa.Column("order_id", sa.Integer, index=True),
    sa.Column("detail", sa.JSON, nullable=False),
    sa.Column("previous", sa.String, nullable=False),
    sa.Column("hash", sa.String, nullable=False),
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class Store:
    def __init__(self, url: str = "sqlite:///orderdesk.db", monthly_cap_usd: float = 5.0,
                 clock: Callable[[], datetime] = _utc_now, snapshot: bytes | None = None):
        """`snapshot` starts an in-memory SQLite store from the bytes of an earlier one."""
        self.clock = clock
        options = {}
        if snapshot is not None:
            def connect():
                connection = sqlite3.connect(":memory:", check_same_thread=False)
                connection.deserialize(snapshot)
                return connection
            url, options = "sqlite://", {"poolclass": sa.pool.StaticPool, "creator": connect}
        elif url in ("sqlite://", "sqlite:///:memory:"):
            options = {"poolclass": sa.pool.StaticPool, "connect_args": {"check_same_thread": False}}
        self.engine = sa.create_engine(url, **options)
        self.sqlite = self.engine.dialect.name == "sqlite"
        if self.sqlite:
            @sa.event.listens_for(self.engine, "connect")
            def _pragmas(connection, _):
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA busy_timeout=10000")
                connection.isolation_level = None  # SQLAlchemy sends BEGIN itself, below

            @sa.event.listens_for(self.engine, "begin")
            def _begin(connection):
                connection.exec_driver_sql("BEGIN IMMEDIATE")
        meta.create_all(self.engine)
        self.default_cap = monthly_cap_usd
        with self.engine.begin() as c:  # tells apart two order desks that write into the same ERP
            self._lock(c, 4)
            self.instance = c.scalar(sa.select(settings.c.value).where(settings.c.name == "instance"))
            if self.instance is None:
                self.instance = secrets.token_hex(4)
                c.execute(settings.insert().values(name="instance", value=self.instance))

    def now(self) -> str:
        return self.clock().isoformat(timespec="milliseconds")

    def dump(self) -> bytes:
        """The whole SQLite database as bytes, for `snapshot`."""
        with self.engine.connect() as c:
            return c.connection.driver_connection.serialize()

    # ---------- orders ----------

    def add_order(self, name: str, content: bytes, sender: str, subject: str, message_id: str | None) -> tuple[int, bool]:
        """Returns the order's id and whether it is new."""
        message_key = message_id or hashlib.sha256(content).hexdigest()
        with self.engine.begin() as c:
            self._lock(c, 1)
            existing = c.scalar(sa.select(orders.c.id).where(orders.c.message_key == message_key))
            if existing:
                return existing, False
            order_id = c.execute(orders.insert().values(received_at=self.now(), message_key=message_key, sender=sender, subject=subject,
                                                        status="received", cost_usd=0.0)).inserted_primary_key[0]
            c.execute(files.insert().values(order_id=order_id, name=name, content=content))
            return order_id, True

    def order(self, order_id: int) -> dict | None:
        with self.engine.connect() as c:
            row = c.execute(sa.select(orders).where(orders.c.id == order_id)).mappings().first()
            return dict(row) if row else None

    def file(self, order_id: int) -> tuple[str, bytes] | None:
        with self.engine.connect() as c:
            row = c.execute(sa.select(files.c.name, files.c.content).where(files.c.order_id == order_id)).first()
            return (row[0], row[1]) if row else None

    def update(self, order_id: int, **values) -> None:
        with self.engine.begin() as c:
            c.execute(orders.update().where(orders.c.id == order_id).values(**values))

    def claim(self, order_id: int, expected: set[str], status: str) -> bool:
        """Move an order on only if nobody else has. The one guard against two people approving at once."""
        with self.engine.begin() as c:
            return c.execute(orders.update().where(orders.c.id == order_id, orders.c.status.in_(expected))
                             .values(status=status)).rowcount == 1

    def list_orders(self, status: set[str] | None = None, customer_number: str | None = None, limit: int = 500) -> list[dict]:
        query = sa.select(orders).order_by(orders.c.id.desc()).limit(limit)
        if status:
            query = query.where(orders.c.status.in_(status))
        if customer_number:
            query = query.where(orders.c.customer_number == customer_number)
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(query).mappings()]

    # ---------- steps ----------

    def step(self, order_id: int, name: str, state: str, detail: str = "", ms: int = 0) -> None:
        with self.engine.begin() as c:
            row = c.scalar(sa.select(steps.c.id).where(steps.c.order_id == order_id, steps.c.name == name))
            values = {"state": state, "detail": detail, "ms": ms}
            if row:
                c.execute(steps.update().where(steps.c.id == row).values(**values))
            else:
                c.execute(steps.insert().values(order_id=order_id, name=name, **values))

    def steps(self, order_id: int) -> list[dict]:
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(sa.select(steps).where(steps.c.order_id == order_id).order_by(steps.c.id)).mappings()]

    # ---------- what clerks teach ----------

    def aliases(self) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        with self.engine.connect() as c:
            for r in c.execute(sa.select(aliases)).mappings():
                out.setdefault(r["customer_number"], {})[r["code"]] = r["sku"]
        return out

    def learn_alias(self, customer_number: str, code: str, sku: str, by: str) -> None:
        with self.engine.begin() as c:
            self._lock(c, 2)
            c.execute(aliases.delete().where(aliases.c.customer_number == customer_number, aliases.c.code == code))
            c.execute(aliases.insert().values(customer_number=customer_number, code=code, sku=sku, added_by=by))

    # ---------- how far the agent may go, per customer ----------

    def mode(self, customer_number: str | None) -> str:
        with self.engine.connect() as c:
            return c.scalar(sa.select(modes.c.mode).where(modes.c.customer_number == customer_number)) or "shadow"

    def modes(self) -> dict[str, dict]:
        with self.engine.connect() as c:
            return {r["customer_number"]: dict(r) for r in c.execute(sa.select(modes)).mappings()}

    def set_mode(self, customer_number: str, mode: str, by: str) -> None:
        with self.engine.begin() as c:
            self._lock(c, 3)
            c.execute(modes.delete().where(modes.c.customer_number == customer_number))
            c.execute(modes.insert().values(customer_number=customer_number, mode=mode, since=self.now(), set_by=by))

    # ---------- money ----------

    def _month(self) -> str:
        return self.clock().strftime("%Y-%m")

    def cap(self) -> float:
        with self.engine.connect() as c:
            value = c.scalar(sa.select(settings.c.value).where(settings.c.name == "monthly_cap_usd"))
        return float(value) if value is not None else self.default_cap

    def set_cap(self, usd: float) -> None:
        with self.engine.begin() as c:
            self._lock(c, 4)
            c.execute(settings.delete().where(settings.c.name == "monthly_cap_usd"))
            c.execute(settings.insert().values(name="monthly_cap_usd", value=str(usd)))

    def spent(self) -> float:
        with self.engine.connect() as c:
            return c.scalar(sa.select(sa.func.coalesce(sa.func.sum(spending.c.usd), 0.0)).where(spending.c.month == self._month()))

    def reserve(self, usd: float) -> int:
        cap = self.cap()
        with self.engine.begin() as c:
            self._lock(c, 5)
            spent = c.scalar(sa.select(sa.func.coalesce(sa.func.sum(spending.c.usd), 0.0)).where(spending.c.month == self._month()))
            if spent + usd > cap:
                raise CapReached(f"This month's model budget of ${cap:.2f} is used up (${spent:.2f} spent).")
            return c.execute(spending.insert().values(month=self._month(), usd=usd, settled=False)).inserted_primary_key[0]

    def settle(self, reservation: int, usd: float) -> None:
        with self.engine.begin() as c:
            c.execute(spending.update().where(spending.c.id == reservation).values(usd=usd, settled=True))

    # ---------- the decision log ----------

    def write_log(self, actor: str, action: str, order_id: int | None = None, acting_for: str | None = None, **detail) -> None:
        """Append one entry. Each carries the hash of the one before, so a later edit or deletion shows."""
        with self.engine.begin() as c:
            self._lock(c, 6)
            last = c.execute(sa.select(log.c.seq, log.c.hash).order_by(log.c.seq.desc()).limit(1)).first()
            entry = {"seq": (last[0] if last else 0) + 1, "at": self.now(), "actor": actor, "acting_for": acting_for, "action": action,
                     "order_id": order_id, "detail": json.loads(json.dumps(detail, default=str)),
                     "previous": last[1] if last else "0" * 64}
            c.execute(log.insert().values(**entry, hash=_hash(entry)))

    def read_log(self, after: int = 0, order_id: int | None = None, limit: int = 1000, newest_first: bool = False) -> list[dict]:
        query = sa.select(log).where(log.c.seq > after).limit(limit).order_by(log.c.seq.desc() if newest_first else log.c.seq)
        if order_id is not None:
            query = query.where(log.c.order_id == order_id)
        with self.engine.connect() as c:
            return [dict(r) for r in c.execute(query).mappings()]

    def verify_log(self) -> int | None:
        """The first entry that does not fit the chain, or None when it is intact.

        A cut at the very end cannot be seen from inside; comparing the last hash
        with an exported copy shows it.
        """
        previous, expected = "0" * 64, 1
        with self.engine.connect() as c:
            for row in c.execute(sa.select(log).order_by(log.c.seq)).mappings():
                entry = {k: row[k] for k in row if k != "hash"}
                if row["seq"] != expected or row["previous"] != previous or row["hash"] != _hash(entry):
                    return row["seq"]
                previous, expected = row["hash"], expected + 1
        return None

    def _lock(self, connection, number: int) -> None:
        """Serialise read-then-write blocks. SQLite already does, through BEGIN IMMEDIATE."""
        if not self.sqlite:
            connection.execute(sa.text("SELECT pg_advisory_xact_lock(:n)"), {"n": 7_310_000 + number})


def _hash(entry: dict) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
