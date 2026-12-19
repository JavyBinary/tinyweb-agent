import sqlite3
import threading


_SQL_TYPES = {str: "TEXT", int: "INTEGER", float: "REAL", bool: "INTEGER"}


def _quote(name: str) -> str:
    # Имена таблиц и столбцов нельзя передать через параметры SQLite.
    return '"' + name.replace('"', '""') + '"'


class Field:
    def __init__(self, type_, default=None):
        self.type_ = type_
        self.default = default


class Model:
    _connection: sqlite3.Connection | None = None
    _lock = threading.Lock()

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._fields = {
            name: value for name, value in vars(cls).items()
            if isinstance(value, Field)
        }
        cls._table = cls.__name__.lower() + "s"

    def __init__(self, **kwargs):
        self.id = kwargs.get("id")
        for name, field in self._fields.items():
            setattr(self, name, kwargs.get(name, field.default))

    @classmethod
    def connect(cls, path):
        with Model._lock:
            connection = sqlite3.connect(path, check_same_thread=False)
            connection.row_factory = sqlite3.Row
            if Model._connection is not None:
                Model._connection.close()
            Model._connection = connection

    @staticmethod
    def _execute(sql, params=(), *, write=False):
        with Model._lock:
            connection = Model._connection
            if connection is None:
                raise RuntimeError("Сначала вызовите Model.connect(path)")
            if write:
                # Контекст соединения делает commit или откат при ошибке.
                with connection:
                    return connection.execute(sql, params).lastrowid
            return connection.execute(sql, params).fetchall()

    @classmethod
    def create_table(cls):
        columns = ["id INTEGER PRIMARY KEY AUTOINCREMENT"]
        for name, field in cls._fields.items():
            columns.append(f"{_quote(name)} {_SQL_TYPES[field.type_]}")
        sql = f"CREATE TABLE IF NOT EXISTS {_quote(cls._table)} ({', '.join(columns)})"
        cls._execute(sql, write=True)

    @classmethod
    def create(cls, **kwargs):
        obj = cls(**kwargs)
        table = _quote(cls._table)
        if cls._fields:
            columns = ", ".join(_quote(name) for name in cls._fields)
            placeholders = ", ".join("?" for name in cls._fields)
            values = tuple(getattr(obj, name) for name in cls._fields)
            sql = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
        else:
            sql = f"INSERT INTO {table} DEFAULT VALUES"
            values = ()
        obj.id = cls._execute(sql, values, write=True)
        return obj

    @classmethod
    def _from_row(cls, row):
        values = dict(row)
        for name, field in cls._fields.items():
            if field.type_ is bool and values[name] is not None:
                values[name] = bool(values[name])
        return cls(**values)

    @classmethod
    def get(cls, id):
        rows = cls._execute(f"SELECT * FROM {_quote(cls._table)} WHERE id = ?", (id,))
        return cls._from_row(rows[0]) if rows else None

    @classmethod
    def all(cls):
        return cls.filter()

    @classmethod
    def filter(cls, **kwargs):
        conditions = []
        for name in kwargs:
            if name not in cls._fields:
                raise ValueError(f"Неизвестное поле: {name}")
            conditions.append(f"{_quote(name)} IS ?")
        sql = f"SELECT * FROM {_quote(cls._table)}"
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        rows = cls._execute(sql, tuple(kwargs.values()))
        return [cls._from_row(row) for row in rows]

    def save(self):
        if not self._fields:
            return
        assignments = ", ".join(f"{_quote(name)} = ?" for name in self._fields)
        values = tuple(getattr(self, name) for name in self._fields)
        sql = f"UPDATE {_quote(self._table)} SET {assignments} WHERE id = ?"
        self._execute(sql, (*values, self.id), write=True)

    def delete(self):
        self._execute(
            f"DELETE FROM {_quote(self._table)} WHERE id = ?", (self.id,), write=True
        )

    def to_dict(self):
        return {"id": self.id, **{name: getattr(self, name) for name in self._fields}}

    def __repr__(self):
        values = ", ".join(f"{name}={value!r}" for name, value in self.to_dict().items())
        return f"{type(self).__name__}({values})"
