"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_INTERNAL, SEED_ROWS

LEDGER_MODULE = "course_payment_ledger"
REQUISITION_MODULE = "course_material_requisition"
IMPORT_MODULE = "course_payment_imports"


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in {**SEED_ROWS, **SEED_INTERNAL}.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        """单模块写事务：校验期间持有该模块的快照。"""
        with self.edit_many(module) as records:
            yield records

    @contextmanager
    def edit_many(self, *modules):
        """多模块写事务：课材回执与请领单需要在同一事务内一起流转。"""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = {module: self.read(db, module) for module in modules}
            token = self.active.set((db, records))
            try:
                yield records[modules[0]] if len(modules) == 1 else records
                for module, rows in records.items():
                    # 内部台账在首次写入前可能没有行，使用 upsert 落盘。
                    db.execute(
                        "INSERT INTO modules(name, records) VALUES(?, ?) "
                        "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                        (module, json.dumps(rows, ensure_ascii=False)),
                    )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, records = active
            return records[module] if module in records else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def cross_ref(self, module, field: str, value):
        """跨模块查询：在指定模块中按字段值查找记录。"""
        rows = self.rows(module)
        return [row for row in rows if row.get(field) == value]

    def cross_ref_one(self, module, field: str, value):
        """跨模块查询单条记录。"""
        results = self.cross_ref(module, field, value)
        return results[0] if results else None

    def cross_exists(self, module, field: str, value) -> bool:
        """检查跨模块记录是否存在。"""
        return any(row.get(field) == value for row in self.rows(module))

    def overview(self):
        public = set(self.module_names())
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                if key not in public:
                    # 附属台账（实付回执/请领单）随业务模块统计，不单独成模块。
                    continue
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
