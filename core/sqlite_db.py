"""SQLite-backed relation, list, key-value and SQL interfaces.

Each SQLite file carries its RTDB table and column definitions in embedded
schema tables. JSON/Python files are import/export and legacy migration
formats, not runtime dependencies. Files can contain multiple logical tables;
WAL + synchronous=FULL, a connection per thread, and native scalar
columns/indexes are used. Grouped files use independent physical data and
metadata tables for each logical table. SQLite serializes writers across
processes. Transactions return only after COMMIT; reads do not cache rows.
Structured fields optionally use MessagePack BLOBs, never pickle or row JSON.
"""
from __future__ import annotations

import copy
import math
import multiprocessing as mp
from multiprocessing.managers import BaseManager
import os
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Mapping, MutableMapping, MutableSequence
from contextlib import contextmanager
from itertools import groupby

from .file_mapped_db import (
    FileMappedDatabase, Table as _SQLTable, _compile_where, _parse_order_by, _sort_rows, _unquote_identifier, _validate_identifier,
)
from .table_schema import NATIVE_IDENTIFIER, SchemaError, SchemaRegistry
from .sqlite_schema import (
    DB_SUFFIX, EMBEDDED_DATABASE_TABLE, EMBEDDED_TABLES, EMBEDDED_TABLES_TABLE, ensure_embedded_schema,
    definition_fingerprint, is_rtdb_database_file, iter_embedded_databases, legacy_sqlite_filename, native_database,
    sqlite_filename, validate_native_table, write_embedded_definition,
)

__all__ = ['SQLiteDatabase', 'SQLiteTable', 'SQLiteTableKeyValue',
           'SQLiteTableReadPipeline', 'SQLiteTableWriteBatch', 'SQLiteStorageError',
           'SQLiteBusyError', 'SQLiteWriteProcess', 'SQLiteWriteClient', 'SQLiteWriteProcessError',
           ]


class SQLiteStorageError(RuntimeError):
    """Backend lifecycle/configuration error."""


class SQLiteBusyError(SQLiteStorageError):
    """Another writer held the database beyond the configured retry budget."""


def _quote_sql_name(value):
    return '"' + str(value).replace('"', '""') + '"'


class SQLiteWriteProcessError(SQLiteStorageError):
    """The dedicated writer process could not complete a queued request."""


_INT = {'int', 'integer', 'long'}
_FLOAT = {'float', 'double', 'number', 'decimal'}
_BOOL = {'bool', 'boolean'}
_TEXT = {'str', 'string', 'text', 'varchar', 'char', 'date', 'datetime', 'time'}
_OBJECT = {'list', 'array', 'dict', 'object', 'json'}
_BLOB = {'blob'}


class _ThreadConnectionSlot:
    """包装线程私有 SQLite 连接，随线程退出自动触发关闭回收。"""
    def __init__(self, connection):
        self.connection = connection


def _release_thread_connection(connection, connections, lock):
    """线程销毁时自动从活跃集合移除并关闭连接，避免短生命周期线程连接泄漏。"""
    with lock:
        if connection not in connections:
            return
        connections.discard(connection)
    try:
        connection.close()
    except Exception:
        pass


class SQLiteTable(MutableSequence):
    def __init__(self, database, definition, *, database_path=None, shared=False,
                 database_label=None, native=False):
        self.database = database
        self.definition = self.schema = definition
        self.name = definition.eng_name
        self.columns = definition.column_names
        self.primary_keys = definition.primary_keys
        self.path = Path(database_path or (database.directory / (self.name + DB_SUFFIX))).resolve()
        self.shared = bool(shared)
        self.database_label = database_label
        self.native = native
        self.read_only = native and not database.native_writable
        self._data_name = self.name if native else ('data' if not self.shared else f'rtdb_data_{self.name}')
        self._metadata_name = 'metadata' if not self.shared else f'rtdb_metadata_{self.name}'
        self._data_sql = _quote_sql_name(self._data_name)
        self._metadata_sql = _quote_sql_name(self._metadata_name)
        self._fields = {name: _quote_sql_name(name) if native else f'c{i}' for i, name in enumerate(self.columns)}
        self._row_order = ','.join(self._fields[name] for name in self.primary_keys) if native else '_pos'
        self._types = {c.eng_name: c.data_type.strip().lower() for c in definition.columns}
        self._column_set = frozenset(self.columns)
        self._pk_set = frozenset(self.primary_keys)
        self._columns_by_name = {c.eng_name: c for c in definition.columns}
        self._object_cols = frozenset(name for name, kind in self._types.items() if kind in _OBJECT)
        self._has_defaults = any(c.default_value is not None for c in definition.columns)
        self._msgpack = None
        if any(kind in _OBJECT for kind in self._types.values()):
            try:
                import msgpack
            except ImportError as exc:
                raise ImportError('install msgpack>=1 for SQLite list/object/json columns') from exc
            self._msgpack = msgpack
        for kind in self._types.values():
            if kind not in _INT | _FLOAT | _BOOL | _TEXT | _OBJECT and not (native and kind in _BLOB):
                raise SchemaError(f'unsupported SQLite data_type: {kind}')
        self._local = threading.local()
        self._connections = set()
        self._connection_lock = threading.RLock()
        self._closed = False
        self._schema_fingerprint = None
        fingerprint = definition_fingerprint(definition)
        if self.native:
            self._schema_fingerprint = fingerprint
            self._native_schema_version = None
            try:
                with self._read_transaction():
                    pass
            except BaseException:
                self.close()
                raise
            return
        def initialize(c):
            ensure_database_name = self.path.stem
            ensure_embedded_schema(c, ensure_database_name, self.database_label)
            c.execute(f'CREATE TABLE IF NOT EXISTS {self._metadata_sql} (version INTEGER PRIMARY KEY CHECK(version=1), '
                      'fingerprint TEXT NOT NULL, row_count INTEGER NOT NULL)')
            old = c.execute(f'SELECT fingerprint FROM {self._metadata_sql} WHERE version=1').fetchone()
            if old:
                if old[0] != fingerprint:
                    raise SchemaError(f'SQLite {self.name}: schema differs from stored definition')
                write_embedded_definition(c, definition, ensure_database_name, self.database_label)
                return
            parts = ['_pos INTEGER PRIMARY KEY AUTOINCREMENT']
            for field, column in self._fields.items():
                kind = self._types[field]
                typ = ('INTEGER' if kind in _INT | _BOOL else 'REAL' if kind in _FLOAT
                       else 'TEXT' if kind in _TEXT else 'BLOB')
                parts.append(column + ' ' + typ + (' NOT NULL' if field in self.primary_keys else ''))
            c.execute(f'CREATE TABLE {self._data_sql} (' + ','.join(parts) + ')')
            index_prefix = self._data_name if self.shared else ''
            primary_index = f'{index_prefix}_primary_key' if index_prefix else 'primary_key'
            c.execute(f'CREATE UNIQUE INDEX {_quote_sql_name(primary_index)} ON {self._data_sql} (' +
                      ','.join(self._fields[k] for k in self.primary_keys) + ')')
            from .sqlite_indexes import reconcile_indexes
            reconcile_indexes(c,self._data_name,self.definition)
            c.execute(f'INSERT INTO {self._metadata_sql} VALUES (1,?,0)', (fingerprint,))
            trigger_prefix = f'{index_prefix}_' if index_prefix else ''
            c.execute(f'CREATE TRIGGER {_quote_sql_name(trigger_prefix + "count_insert")} AFTER INSERT ON {self._data_sql} BEGIN '
                      f'UPDATE {self._metadata_sql} SET row_count=row_count+1; END')
            c.execute(f'CREATE TRIGGER {_quote_sql_name(trigger_prefix + "count_delete")} AFTER DELETE ON {self._data_sql} BEGIN '
                      f'UPDATE {self._metadata_sql} SET row_count=row_count-1; END')
            write_embedded_definition(c, definition, ensure_database_name, self.database_label)
        try:
            if not self._open_existing(fingerprint):
                self._write(initialize)
                self.database._embedded_cache = None
            self._schema_fingerprint = fingerprint
        except BaseException:
            self.close()
            raise

    def _open_existing(self, fingerprint):
        """Check initialized tables in one read snapshot, without taking a writer lock."""
        with self._read_transaction() as c:
            required = (*EMBEDDED_TABLES, self._metadata_name, self._data_name)
            found = {row[0] for row in c.execute(
                'SELECT name FROM sqlite_master WHERE type=\'table\' AND name IN (' +
                ','.join('?' for _ in required) + ')', required)}
            if not set(required) <= found:
                return False  # New table or first-time migration of legacy metadata.
            stored = c.execute(f'SELECT fingerprint FROM {self._metadata_sql} WHERE version=1').fetchone()
            if stored is None:
                return False
            if stored[0] != fingerprint:
                raise SchemaError(f'SQLite {self.name}: schema differs from stored definition')
            embedded = c.execute(
                f'SELECT fingerprint FROM {_quote_sql_name(EMBEDDED_TABLES_TABLE)} WHERE table_name=?',
                (self.name,),
            ).fetchone()
            if embedded is None:
                return False
            if embedded[0] != fingerprint:
                raise SchemaError(f'SQLite {self.name}: embedded schema changed; reopen the database')
            return True

    def _connection(self, *, for_write=False):
        self.database._check_open()
        with self._connection_lock:
            if self._closed:
                raise SQLiteStorageError('table is closed')
            slot = getattr(self._local, 'slot', None)
            connection = slot.connection if slot is not None else None
            # 若此前以只读模式打开，但本次调用明确需要写入且表本身可写，则透明升级为读写连接
            if connection is not None and for_write and getattr(slot, 'readonly', False) and not self.read_only:
                self._connections.discard(connection)
                try:
                    connection.close()
                except Exception:
                    pass
                self._local.slot = None
                connection = None
            if connection is None:
                use_ro = self.read_only or (bool(getattr(self.database, 'connect_readonly', False)) and not for_write)
                if self.native:
                    mode = 'ro' if use_ro else 'rw'
                    target = f'{self.path.as_uri()}?mode={mode}'
                else:
                    target = self.path
                connection = sqlite3.connect(target, uri=self.native, timeout=self.database.busy_timeout,
                                             isolation_level=None, check_same_thread=False)
                try:
                    if not self.native:
                        mode = connection.execute('PRAGMA journal_mode=WAL').fetchone()[0]
                        if mode.lower() != 'wal':
                            raise SQLiteStorageError('WAL mode unavailable')
                    if not use_ro:
                        connection.execute('PRAGMA synchronous=FULL')
                    connection.execute(f'PRAGMA mmap_size={self.database.mmap_size}')
                    connection.execute('PRAGMA cache_size=-8192')
                    connection.execute('PRAGMA foreign_keys=ON')
                except BaseException:
                    connection.close()
                    raise
                slot = _ThreadConnectionSlot(connection)
                slot.readonly = use_ro
                self._connections.add(connection)
                weakref.finalize(slot, _release_thread_connection, connection, self._connections, self._connection_lock)
                self._local.slot = slot
            return connection

    def _write(self, callback):
        if self.read_only:
            raise SQLiteStorageError('原生 SQLite 表由应用维护，RTDB 仅支持读取')
        c = self._connection(for_write=True)
        if c.in_transaction:
            raise SQLiteStorageError('nested transactions are not supported')
        # Retry lock acquisition only. Never replay a callback or an ambiguous
        # COMMIT after an I/O failure; callbacks may have external side effects.
        for attempt in range(self.database.transaction_retries):
            try:
                c.execute('BEGIN IMMEDIATE')
                break
            except sqlite3.OperationalError as exc:
                code = getattr(exc, 'sqlite_errorcode', 0) & 255
                if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                if attempt + 1 == self.database.transaction_retries:
                    raise SQLiteBusyError('SQLite writer timeout') from exc
                time.sleep(min(.005 * 2**attempt, .05))
        try:
            self._check_schema(c)
            result = callback(c)
            c.commit()
            return result
        except sqlite3.IntegrityError as exc:
            if c.in_transaction:
                c.rollback()
            raise SchemaError(str(exc)) from exc
        except BaseException:
            if c.in_transaction:
                c.rollback()
            raise

    @contextmanager
    def _read_transaction(self):
        c = self._connection()
        if c.in_transaction:
            raise SQLiteStorageError('nested reads inside callbacks are not supported')
        c.execute('BEGIN')
        try:
            self._check_schema(c)
            yield c
        finally:
            if c.in_transaction:
                c.rollback()

    def _check_schema(self, connection):
        if self._schema_fingerprint is None:
            return
        if self.native:
            actual = connection.execute(
                f'SELECT fingerprint, '
                f'(SELECT storage_format FROM {_quote_sql_name(EMBEDDED_DATABASE_TABLE)} WHERE version=1), '
                f'(SELECT schema_version FROM pragma_schema_version) '
                f'FROM {_quote_sql_name(EMBEDDED_TABLES_TABLE)} WHERE table_name=?', (self.name,),
            ).fetchone()
            if actual is None or actual[0] != self._schema_fingerprint or actual[1] != 'native':
                raise SchemaError(f'SQLite {self.name}: schema changed; close and reopen the database')
            if actual[2] != self._native_schema_version:
                validate_native_table(connection, self.definition)
                self._native_schema_version = actual[2]
            return
        else:
            actual = connection.execute(f'SELECT fingerprint FROM {self._metadata_sql} WHERE version=1').fetchone()
        if not actual or actual[0] != self._schema_fingerprint:
            raise SchemaError(f'SQLite {self.name}: schema changed; close and reopen the database')

    def storage_config(self):
        c = self._connection()
        return {name: c.execute('PRAGMA ' + name).fetchone()[0] for name in
                ('journal_mode', 'synchronous', 'mmap_size', 'busy_timeout', 'wal_autocheckpoint')}

    @property
    def data_table_name(self):
        return self._data_name

    @property
    def metadata_table_name(self):
        return self._metadata_name

    def _encode(self, name, value):
        if value is None:
            return None
        kind = self._types[name]
        if kind in _OBJECT:
            return self._msgpack.packb(value, use_bin_type=True)
        if kind in _FLOAT:
            numeric = float(value)
            if not math.isfinite(numeric):
                raise SchemaError(f'{name}: non-finite number')
            return numeric
        if kind in _BOOL:
            return int(bool(value))
        if kind in _INT and not -(2**63) <= value < 2**63:
            raise SchemaError(f'{name}: integer outside SQLite signed 64-bit range')
        if kind in _BLOB and not isinstance(value, (bytes, bytearray)):
            raise SchemaError(f'{name}: expected a SQLite BLOB')
        if isinstance(value, float) and not math.isfinite(value):
            raise SchemaError(f'{name}: non-finite number')
        return value

    def _normalise_row(self, row, *, complete=False):
        if not isinstance(row, Mapping):
            raise TypeError('rows/patches must be mappings')
        # 标量字段浅拷贝，仅对结构化（list/dict/object/json）列执行 deepcopy，避免宽表批量写入开销。
        column_set = self._column_set
        object_cols = self._object_cols
        result = {}
        unknown = None
        for name, value in row.items():
            if name not in column_set:
                if unknown is None:
                    unknown = {name}
                else:
                    unknown.add(name)
                continue
            if name in object_cols and value is not None:
                result[name] = copy.deepcopy(value)
            else:
                result[name] = value
        if unknown:
            raise SchemaError(f'unknown columns: {unknown}')
        if complete:
            if self._has_defaults:
                for column in self.definition.columns:
                    if column.eng_name not in result and column.default_value is not None:
                        default_val = column.default_value
                        result[column.eng_name] = (
                            copy.deepcopy(default_val)
                            if isinstance(default_val, (dict, list))
                            else default_val
                        )
            for pk in self.primary_keys:
                if pk not in result or result[pk] is None:
                    raise SchemaError(f'row 1: primary key {pk!r} is required')
            if not self.native:
                for name in self.columns:
                    result.setdefault(name, None)
        # 单遍完成类型、非空主键与 SQLite 范围校验，消除 validate_rows 与 _validate_value 双重冗余扫描。
        validate_value = self.definition._validate_value
        columns_by_name = self._columns_by_name
        pk_set = self._pk_set
        types = self._types
        for name, value in result.items():
            if value is None:
                if name in pk_set:
                    raise SchemaError(f'primary key {name} cannot be null')
                continue
            validate_value(value, columns_by_name[name], 1)
            kind = types[name]
            if kind in _INT:
                if not -(2**63) <= value < 2**63:
                    raise SchemaError(f'{name}: integer outside SQLite signed 64-bit range')
            elif kind in _FLOAT:
                if not math.isfinite(float(value)):
                    raise SchemaError(f'{name}: non-finite number')
            elif kind in _BLOB:
                if not isinstance(value, (bytes, bytearray)):
                    raise SchemaError(f'{name}: expected a SQLite BLOB')
            elif kind in _OBJECT:
                self._encode(name, value)
            elif isinstance(value, float) and not math.isfinite(value):
                raise SchemaError(f'{name}: non-finite number')
            if name in pk_set:
                try:
                    hash(value)
                except TypeError as exc:
                    raise SchemaError('row 1: primary-key values must be hashable') from exc
        return result

    def _validate_unique_keys(self, rows):
        """批量写入时仅校验主键唯一性（单行字段合法性已由 _normalise_row 单遍完成）。"""
        seen = set()
        pks = self.primary_keys
        for row_number, item in enumerate(rows, start=1):
            key = tuple(item.get(name) for name in pks)
            try:
                duplicate = key in seen
                seen.add(key)
            except TypeError as exc:
                raise SchemaError(f'row {row_number}: primary-key values must be hashable') from exc
            if duplicate:
                raise SchemaError(f'row {row_number}: duplicate primary key {key!r}')

    def _decode(self, record, fields=None):
        if self.native:
            return dict(zip(fields or self.columns, record))
        row = {}
        for name, value in zip(fields or self.columns, record):
            if value is not None:
                if self._types[name] in _BOOL:
                    value = bool(value)
                elif self._types[name] in _FLOAT:
                    value = float(value)
                elif self._types[name] in _OBJECT:
                    value = self._msgpack.unpackb(value, raw=False, strict_map_key=False)
            row[name] = value
        return row

    def _where_sql(self, where, *, equality_only=False):
        if where is None:
            return '1', []
        if isinstance(where, Mapping):
            terms, values = [], []
            for name, value in where.items():
                clause = self._compile_scalar_clause(name, '=', value)
                if clause is None:
                    return None
                if clause[0] == '0':
                    return '0', []
                terms.append(clause[0])
                values.extend(clause[1])
            return ' AND '.join(terms) or '1', values
        if not isinstance(where, str) or not where.strip():
            return None
        from .file_mapped_db import (
            _IDENTIFIER, _parse_scalar, _parse_value_list,
            _split_keyword, _strip_outer_parentheses,
        )
        expression = _strip_outer_parentheses(where)
        if len(_split_keyword(expression, 'OR')) > 1:
            return None
        parts = _split_keyword(expression, 'AND')
        if not parts or any(not part.strip() for part in parts):
            return None
        terms, values = [], []
        for raw_part in parts:
            part = _strip_outer_parentheses(raw_part)
            null_match = re.match(
                rf'^\s*(?P<field>{_IDENTIFIER}(?:\.{_IDENTIFIER})?)\s+IS\s+(?P<not>NOT\s+)?NULL\s*$',
                part, re.IGNORECASE,
            )
            if null_match:
                if equality_only:
                    return None
                name = self._where_field_name(null_match.group('field'))
                if name is None:
                    return None
                terms.append(f"{self._fields[name]} IS {'NOT ' if null_match.group('not') else ''}NULL")
                continue
            in_match = re.match(
                rf'^\s*(?P<field>{_IDENTIFIER}(?:\.{_IDENTIFIER})?)\s+IN\s+(?P<value>.+?)\s*$',
                part, re.IGNORECASE,
            )
            if in_match:
                if equality_only:
                    return None
                name = self._where_field_name(in_match.group('field'))
                if name is None or self._types[name] in _OBJECT | _BLOB:
                    return None
                try:
                    items = _parse_value_list(in_match.group('value'))
                except ValueError:
                    return None
                if not items:
                    return '0', []
                kind = self._types[name]
                has_null = False
                filtered = []
                for item in items:
                    if item is None:
                        has_null = True
                        continue
                    checked = self._check_where_scalar(kind, item)
                    if checked is False:
                        continue
                    if checked is None:
                        return None
                    filtered.append(checked)
                if not filtered and not has_null:
                    return '0', []
                sub = []
                if filtered:
                    sub.append(f"{self._fields[name]} IN ({','.join('?' for _ in filtered)})")
                    values.extend(filtered)
                if has_null:
                    sub.append(f'{self._fields[name]} IS NULL')
                terms.append('(' + ' OR '.join(sub) + ')' if len(sub) > 1 else sub[0])
                continue
            cmp_match = re.match(
                rf'^\s*(?P<field>{_IDENTIFIER}(?:\.{_IDENTIFIER})?)\s*(?P<op><>|!=|>=|<=|=|>|<)\s*(?P<value>.+?)\s*$',
                part, re.IGNORECASE,
            )
            if not cmp_match:
                return None
            if equality_only and cmp_match.group('op') != '=':
                return None
            name = self._where_field_name(cmp_match.group('field'))
            if name is None:
                return None
            try:
                expected = _parse_scalar(cmp_match.group('value'))
            except ValueError:
                return None
            clause = self._compile_scalar_clause(name, cmp_match.group('op'), expected)
            if clause is None:
                return None
            if clause[0] == '0':
                return '0', []
            terms.append(clause[0])
            values.extend(clause[1])
        return ' AND '.join(terms) or '1', values

    def _where_field_name(self, raw_field):
        field = _unquote_identifier(raw_field)
        if '.' in field:
            field = field.rsplit('.', 1)[1]
        return field if field in self._fields else None

    def _check_where_scalar(self, kind, value):
        """返回规范化参数；不匹配列类型返回 False（恒假）；无法安全下推返回 None。"""
        if isinstance(value, float) and not math.isfinite(value):
            return False
        if isinstance(value, int) and not isinstance(value, bool) and not -(2**63) <= value < 2**63:
            return None
        if not self.native:
            if kind in _TEXT:
                return value if isinstance(value, str) else False
            if kind in _INT | _FLOAT | _BOOL:
                if not isinstance(value, (int, float)):
                    return False
                return int(value) if isinstance(value, bool) else value
            return None
        if isinstance(value, bool):
            return int(value)
        return value if isinstance(value, (int, float, str)) else None

    def _compile_scalar_clause(self, name, operator, value):
        if name not in self._fields or self._types[name] in _OBJECT | _BLOB:
            return None
        field = self._fields[name]
        kind = self._types[name]
        if operator == '=':
            if value is None:
                return f'{field} IS NULL', []
            checked = self._check_where_scalar(kind, value)
            if checked is False:
                return '0', []
            if checked is None:
                return None
            return f'{field} IS ?', [checked]
        if operator in ('!=', '<>'):
            if value is None:
                return f'{field} IS NOT NULL', []
            checked = self._check_where_scalar(kind, value)
            if checked is False:
                return '1', []
            if checked is None:
                return None
            return f'{field} IS NOT ?', [checked]
        # 范围比较 > >= < <=：任一侧为 NULL 或类型不兼容时与 Python 保持一致返回恒假。
        if value is None:
            return '0', []
        if self.native:
            # 原生 SQLite 列可能含混合存储类，范围比较保守回退 Python 以防跨类型比较差异。
            return None
        checked = self._check_where_scalar(kind, value)
        if checked is False:
            return '0', []
        if checked is None:
            return None
        return f'({field} IS NOT NULL AND {field} {operator} ?)', [checked]

    @staticmethod
    def _window(limit, offset=0):
        if (isinstance(offset, bool) or not isinstance(offset, int) or offset < 0 or
                (limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0))):
            raise ValueError('limit/offset must be non-negative integers')

    def _select(self, c, where=None, *, columns=None, order_by=None, limit=None, offset=0):
        self._window(limit, offset)
        fields = list(self.columns) if columns is None else ([columns] if isinstance(columns, str) else list(columns))
        fields = [_unquote_identifier(str(f)) for f in fields]
        if any(f not in self._fields for f in fields):
            raise SchemaError('unknown projection column')
        condition = self._where_sql(where)
        raw_ordering = _parse_order_by(order_by)
        ordering = []
        for name, descending in raw_ordering:
            clean_name = name.rsplit('.', 1)[1] if '.' in name else name
            if clean_name not in self._fields:
                raise SchemaError(f'unknown order column: {name}')
            ordering.append((clean_name, descending))
        if condition is None or any(self._types.get(f) in _OBJECT for f, desc in ordering):
            rows = [self._decode(r) for r in c.execute('SELECT '+','.join(self._fields.values())+f' FROM {self._data_sql} ORDER BY {self._row_order}')]
            predicate = _compile_where(where)
            rows = [row for row in rows if predicate(copy.deepcopy(row))]
            _sort_rows(rows, order_by)
            return [{f: r[f] for f in fields} for r in rows[offset:][:limit]]
        order = []
        for name, descending in ordering:
            field = self._fields[name]
            direction = 'DESC' if descending else 'ASC'
            order.extend([f'({field} IS NULL) {direction}', f'{field} {direction}'])
        order.append(self._row_order)
        predicate, values = condition
        projection = ','.join(self._fields[f] for f in fields) or '1'
        records = c.execute(f'SELECT {projection} FROM {self._data_sql} WHERE {predicate} ORDER BY '+','.join(order)+
                            ' LIMIT ? OFFSET ?', (*values, -1 if limit is None else limit, offset))
        return [self._decode(r, fields) if fields else {} for r in records]

    def select(self, where=None, *, columns=None, order_by=None, limit=None, offset=0):
        with self._read_transaction() as connection:
            return self._select(connection, where, columns=columns, order_by=order_by, limit=limit, offset=offset)

    def find(self, where=None, *, order_by=None):
        rows = self.select(where, order_by=order_by, limit=1)
        return rows[0] if rows else None

    def all(self):
        return self.select()

    def count(self, where=None):
        if where is None:
            return len(self)
        condition = self._where_sql(where)
        if condition is None:
            return len(self.select(where))
        sql, values = condition
        with self._read_transaction() as connection:
            return connection.execute(f'SELECT COUNT(*) FROM {self._data_sql} WHERE '+sql, values).fetchone()[0]

    def _insert(self, c, rows):
        if self.native:
            # Omitted columns keep their SQL defaults, including default
            # expressions the embedded definition cannot represent.
            def shape(row):
                return tuple(field for field in self.columns if field in row)

            count = 0
            for fields, group in groupby(rows, key=shape):
                columns = ','.join(self._fields[name] for name in fields)
                values = ','.join('?' for _ in fields)
                batch = [tuple(self._encode(field, row[field]) for field in fields) for row in group]
                count += c.executemany(
                    f'INSERT INTO {self._data_sql} ({columns}) VALUES ({values})', batch
                ).rowcount
            return count
        if rows:
            c.executemany(f'INSERT INTO {self._data_sql} ('+','.join(self._fields.values())+') VALUES ('+
                          ','.join('?' for _ in self.columns)+')',
                          [tuple(self._encode(f, row[f]) for f in self.columns) for row in rows])
        return len(rows)

    def insert_many(self, rows):
        rows = [self._normalise_row(row, complete=True) for row in rows]
        self._validate_unique_keys(rows)
        return self._write(lambda c: self._insert(c, rows)) if rows else 0

    def insert_one(self, row):
        return self.insert_many([row])

    def append(self, row):
        self.insert_one(row)

    def extend(self, rows):
        self.insert_many(rows)

    def _change(self, c, kind, where, patch=None, limit=None, *, strict=False, upsert=None):
        condition = self._where_sql(where)
        if condition is None:
            raise ValueError('batch conditions require scalar equalities')
        sql, args = condition
        # The primary-key index already guarantees uniqueness. Check the DML
        # rowcount in this transaction instead of probing each key twice.
        primary = (strict and not self.native and limit is None and isinstance(where, Mapping)
                   and set(where) == set(self.primary_keys))
        if self.native and strict and isinstance(where, Mapping) and any(
                field in where and where[field] is None for field in self.primary_keys):
            raise SchemaError('原生 SQLite 记录的主键不能为空')
        if strict and not primary:
            count = c.execute(f'SELECT COUNT(*) FROM {self._data_sql} WHERE '+sql, args).fetchone()[0]
            if count > 1:
                raise ValueError('key is not unique')
            if not count:
                if upsert is None:
                    raise KeyError(where)
                return self._insert(c, [upsert])
        if limit is not None:
            if self.native:
                return self._change_native_matching(c, kind, where, patch, limit)
            sql = f' _pos IN (SELECT _pos FROM {self._data_sql} WHERE '+sql+' ORDER BY _pos LIMIT ?)'
            args = [*args, limit]
        if kind == 'delete':
            count = c.execute(f'DELETE FROM {self._data_sql} WHERE '+sql, args).rowcount
        elif not patch:
            count = c.execute(f'SELECT COUNT(*) FROM {self._data_sql} WHERE '+sql, args).fetchone()[0]
        else:
            assignments = ','.join(self._fields[f]+'=?' for f in patch)
            count = c.execute(f'UPDATE {self._data_sql} SET '+assignments+' WHERE '+sql,
                              [*(self._encode(f, v) for f,v in patch.items()), *args]).rowcount
        if primary and not count:
            if upsert is None:
                raise KeyError(where)
            return self._insert(c, [upsert])
        return count

    def _change_native_matching(self, connection, kind, where, patch, limit):
        # Native tables have no RTDB position column and may use WITHOUT ROWID.
        # Select and modify by logical keys in the same write transaction.
        keys = self._select(connection, where, columns=self.primary_keys, limit=limit)
        return sum(self._change(connection, kind, key, patch, strict=True) for key in keys)

    def update(self, values, where=None, *, limit=None):
        self._window(limit)
        patch = self._normalise_row(values)
        if self._where_sql(where) is not None:
            return self._write(lambda c: self._change(c, 'update', where, patch, limit))
        if self.native:
            return self._write(lambda c: self._change_native_matching(c, 'update', where, patch, limit))
        predicate = _compile_where(where)
        def apply(rows, columns):
            count = 0
            for row in rows:
                if (limit is None or count < limit) and predicate(copy.deepcopy(row)):
                    row.update(copy.deepcopy(patch)); count += 1
            return count
        return self._mutate(apply)

    def delete(self, where=None, *, limit=None):
        self._window(limit)
        if self._where_sql(where) is not None:
            return self._write(lambda c: self._change(c, 'delete', where, limit=limit))
        if self.native:
            return self._write(lambda c: self._change_native_matching(c, 'delete', where, None, limit))
        predicate = _compile_where(where)
        def remove(rows, columns):
            keep, count = [], 0
            for row in rows:
                if (limit is None or count < limit) and predicate(copy.deepcopy(row)):
                    count += 1
                else:
                    keep.append(row)
            rows[:] = keep
            return count
        return self._mutate(remove)

    def update_many_where(self, updates):
        prepared = [(copy.deepcopy(w), self._normalise_row(p)) for w,p in updates]
        return self._write(lambda c: sum(self._change(c, 'update', w, p) for w,p in prepared)) if prepared else 0

    def delete_many_where(self, wheres):
        wheres = copy.deepcopy(list(wheres))
        return self._write(lambda c: sum(self._change(c, 'delete', w) for w in wheres)) if wheres else 0

    def _mutate(self, callback, *, copy_rows=True, new_columns=()):
        """Apply a list-style mutation inside one SQLite transaction.

        The SQL parser is shared with the file-mapped table.  Its callback
        contract includes optional layout arguments that are meaningful only
        for the mmap backend; SQLite has a fixed schema, so those arguments
        are accepted and intentionally ignored here.
        """
        if self.native and not self.read_only:
            raise SQLiteStorageError('原生 SQLite 表按主键排序，请使用主键或条件修改记录')
        def change(c):
            rows = self._select(c)
            result = callback(rows, list(self.columns))
            rows = [self._normalise_row(r, complete=True) for r in rows]
            self._validate_unique_keys(rows)
            c.execute(f'DELETE FROM {self._data_sql}')
            self._insert(c, rows)
            return copy.deepcopy(result)
        return self._write(change)

    def _row_count(self, connection):
        if self.native:
            return connection.execute(f'SELECT count(*) FROM {self._data_sql}').fetchone()[0]
        row = connection.execute(f'SELECT row_count,fingerprint FROM {self._metadata_sql} WHERE version=1').fetchone()
        if not row or row[1] != self._schema_fingerprint:
            raise SchemaError(f'SQLite {self.name}: schema changed; close and reopen the database')
        return row[0]

    def __len__(self):
        connection = self._connection()
        if self.native and not connection.in_transaction:
            with self._read_transaction() as connection:
                return self._row_count(connection)
        return self._row_count(connection)

    def __iter__(self):
        return iter(self.all())

    def __getitem__(self, index):
        if isinstance(index, int) and index >= 0:
            rows = self.select(offset=index, limit=1)
            if not rows:
                raise IndexError(index)
            return rows[0]
        return self.all()[index]

    def __setitem__(self, index, value):
        replacement = ([self._normalise_row(r, complete=True) for r in value] if isinstance(index, slice)
                       else self._normalise_row(value, complete=True))
        self._mutate(lambda rows, cols: rows.__setitem__(index, replacement))

    def __delitem__(self, index):
        self._mutate(lambda rows, cols: rows.__delitem__(index))

    def insert(self, index, value):
        row = self._normalise_row(value, complete=True)
        self._mutate(lambda rows, cols: rows.insert(index, row))

    def pop(self, index=-1):
        return self._mutate(lambda rows, cols: rows.pop(index))

    def sort(self, *, key=None, reverse=False):
        self._mutate(lambda rows, cols: _sort_rows(rows, [(key, 'DESC' if reverse else 'ASC')] if key else None))

    def clear(self):
        self.delete()

    def key_value(self, key_column=None):
        return SQLiteTableKeyValue(self, key_column)

    @property
    def kv(self):
        return self.key_value()

    def get_by_pk(self, key):
        return self.kv.require(key)

    def update_by_pk(self, key, values):
        return self.kv.update(key, values)

    def delete_by_pk(self, key):
        return self.kv.delete(key)

    def get_by_key(self, key, key_column=None):
        return self.key_value(key_column).require(key)

    def update_by_key(self, key, values, key_column=None):
        return self.key_value(key_column).update(key, values)

    def delete_by_key(self, key, key_column=None):
        return self.key_value(key_column).delete(key)

    def read_pipeline(self):
        return self.kv.read_pipeline()

    def transaction(self):
        return SQLiteTableWriteBatch(self)

    def close(self):
        # 逐个容错关闭全部活跃线程连接，确保单连接异常不会中断释放与状态标记。
        with self._connection_lock:
            connections = list(self._connections)
            self._connections.clear()
            self._closed = True
            if hasattr(self._local, 'slot'):
                del self._local.slot
        for c in connections:
            try:
                c.close()
            except Exception:
                pass

    execute = _SQLTable.execute
    _clauses = staticmethod(_SQLTable._clauses)
    _assert_table = _SQLTable._assert_table
    _execute_select = _SQLTable._execute_select
    _execute_update = _SQLTable._execute_update
    _execute_delete = _SQLTable._execute_delete
    _execute_insert = _SQLTable._execute_insert

    def _read_snapshot_columns(self):
        return list(self.columns)


class SQLiteTableKeyValue(MutableMapping):
    def __init__(self, table, key_column=None):
        self.table = table
        self.key_columns = (key_column,) if key_column else table.primary_keys
        for field in self.key_columns:
            table.definition.column(field)

    def _public(self, key):
        if len(self.key_columns) == 1:
            hash(key)
            return key
        if not isinstance(key, (tuple, list)) or len(key) != len(self.key_columns):
            raise KeyError(key)
        key = tuple(key)
        hash(key)
        return key

    def _where(self, key):
        key = self._public(key)
        return dict(zip(self.key_columns, (key,) if len(self.key_columns) == 1 else key))

    def require(self, key, *, fields=None):
        rows = self.table.select(self._where(key), columns=fields, limit=2)
        if not rows:
            raise KeyError(key)
        if len(rows) > 1:
            raise ValueError('key is not unique')
        return rows[0]

    def get(self, key, default=None, *, fields=None):
        try:
            return self.require(key, fields=fields)
        except KeyError:
            return default

    def contains(self, key):
        return self.get(key) is not None

    __contains__ = contains

    def get_many(self, keys):
        keys = list(keys)
        if not keys:
            return {}
        with self.table._read_transaction() as connection:
            return self._get_many(connection, keys)

    def _get_many(self, c, keys):
        """Batch lookup using the caller's existing read or write transaction."""
        keys = list(dict.fromkeys(self._public(k) for k in keys))
        result = {}
        if not keys:
            return result
        wheres = [self._where(k) for k in keys]
        conditions = [self.table._where_sql(w) for w in wheres]
        if not self.table.native and all(q is not None and all(v is not None for v in w.values())
               for q,w in zip(conditions, wheres)):
            # Use native indexed IN lookups. All chunks share the caller's snapshot.
            valid = [(k, tuple(w.values())) for k,w,q in zip(keys, wheres, conditions) if q[0] != '0']
            requested = {k: k for k in keys}
            width = len(self.key_columns)
            chunk_size = max(1, 900 // width)
            key_fields = ','.join(self.table._fields[k] for k in self.key_columns)
            projection = ','.join(self.table._fields.values())
            for start in range(0, len(valid), chunk_size):
                chunk = valid[start:start+chunk_size]
                placeholders = ','.join('('+','.join('?' for _ in range(width))+')' for _ in chunk)
                csql = '('+key_fields+') IN (VALUES '+placeholders+')'
                args = [v for key,values in chunk for v in values]
                for record in c.execute('SELECT '+projection+f' FROM {self.table._data_sql} WHERE '+csql, args):
                    row = self.table._decode(record)
                    values = tuple(row[k] for k in self.key_columns)
                    key = requested[values[0] if width == 1 else values]
                    if key in result:
                        raise ValueError('key is not unique')
                    result[key] = row
            return {k: result[k] for k in keys if k in result}
        if (self.table.native
                and len(keys) > 1
                and all(self.table._types.get(col) not in _OBJECT | _BLOB for col in self.key_columns)
                and all(q is not None and all(v is not None and not isinstance(v, bool) for v in w.values())
                        for q, w in zip(conditions, wheres))):
            # 原生表使用分块 IS 匹配批量查询，与逐条 _select(c, where) 的类型语义完全等价并大幅减少 SQL 往返。
            valid = [(k, tuple(w.values())) for k, w, q in zip(keys, wheres, conditions) if q[0] != '0']
            requested = {k: k for k in keys}
            width = len(self.key_columns)
            chunk_size = max(1, min(100, 900 // width))
            key_fields = [self.table._fields[k] for k in self.key_columns]
            term_sql = '(' + ' AND '.join(f'{field} IS ?' for field in key_fields) + ')'
            projection = ','.join(self.table._fields.values())
            for start in range(0, len(valid), chunk_size):
                chunk = valid[start:start + chunk_size]
                where_sql = ' OR '.join(term_sql for _ in chunk)
                args = [v for _key, values in chunk for v in values]
                for record in c.execute(f'SELECT {projection} FROM {self.table._data_sql} WHERE {where_sql}', args):
                    row = self.table._decode(record)
                    values = tuple(row[k] for k in self.key_columns)
                    lookup_key = values[0] if width == 1 else values
                    if lookup_key not in requested:
                        continue
                    key = requested[lookup_key]
                    if key in result:
                        raise ValueError('key is not unique')
                    result[key] = row
            return {k: result[k] for k in keys if k in result}
        for key, where in zip(keys, wheres):
            rows = self.table._select(c, where, limit=2)
            if len(rows) > 1:
                raise ValueError('key is not unique')
            if rows:
                result[key] = rows[0]
        return result

    def _patch(self, key, values):
        patch = self.table._normalise_row(values)
        for name, value in self._where(key).items():
            if name in patch and patch[name] != value:
                raise ValueError('key mutation is not supported')
        return patch

    def update(self, key, values=None, *, upsert=False):
        if values is None:
            return self.update_many(key)
        patch = self._patch(key, values)
        where = self._where(key)
        row = self.table._normalise_row({**patch, **where}, complete=True) if upsert else None
        return self.table._write(lambda c: self.table._change(c, 'update', where, patch, strict=True, upsert=row))

    def set(self, key, row, *, upsert=False):
        replacement = self.table._normalise_row({**self._patch(key, row), **self._where(key)}, complete=True)
        return self.update(key, replacement, upsert=upsert)

    def update_many(self, updates):
        source = list(updates.items() if isinstance(updates, Mapping) else updates)
        keys = [self._public(k) for k,p in source]
        if len(set(keys)) != len(keys):
            raise ValueError('duplicate key in update_many')
        prepared = [(self._where(k), self._patch(k, p)) for k,p in source]
        return self.table._write(lambda c: sum(self.table._change(c, 'update', w, p, strict=True)
                                              for w,p in prepared)) if prepared else 0

    def delete_many(self, keys):
        keys = [self._public(k) for k in keys]
        if len(set(keys)) != len(keys):
            raise ValueError('duplicate key in delete_many')
        wheres = [self._where(k) for k in keys]
        return self.table._write(lambda c: sum(self.table._change(c, 'delete', w, strict=True)
                                              for w in wheres)) if wheres else 0

    def delete(self, key):
        return self.delete_many([key])

    def items(self):
        result, seen = [], set()
        for row in self.table.all():
            values = tuple(row[k] for k in self.key_columns)
            key = values[0] if len(values) == 1 else values
            if key in seen:
                raise ValueError('key is not unique')
            seen.add(key)
            result.append((key, row))
        return result

    def keys(self):
        return [key for key,row in self.items()]

    def values(self):
        return [row for key,row in self.items()]

    def __iter__(self):
        return iter(self.keys())

    def __len__(self):
        return len(self.table) if self.key_columns == self.table.primary_keys else len(self.keys())

    __getitem__ = require
    __delitem__ = delete

    def __setitem__(self, key, value):
        self.set(key, value, upsert=True)

    def read_pipeline(self):
        return SQLiteTableReadPipeline(self)


class SQLiteTableReadPipeline:
    def __init__(self, view):
        self.view, self._commands = view, []

    def get(self, key):
        self._commands.append(('get', key)); return self

    def contains(self, key):
        self._commands.append(('contains', key)); return self

    def get_many(self, keys):
        self._commands.append(('get_many', list(keys))); return self

    def clear(self):
        self._commands.clear(); return self

    def __len__(self):
        return len(self._commands)

    def execute(self):
        commands, self._commands = self._commands, []
        keys = [k for kind,v in commands for k in (v if kind == 'get_many' else [v])]
        rows = self.view.get_many(keys)
        result = []
        for kind, value in commands:
            if kind == 'get_many':
                keys = [self.view._public(k) for k in value]
                result.append({k: copy.deepcopy(rows[k]) for k in keys if k in rows})
            elif kind == 'contains':
                result.append(self.view._public(value) in rows)
            else:
                result.append(copy.deepcopy(rows.get(self.view._public(value))))
        return result


class SQLiteTableWriteBatch:
    def __init__(self, table):
        self.table, self._operations, self._closed = table, [], False

    def _queue(self, kind, value):
        if self._closed:
            raise RuntimeError('batch is closed')
        if self._operations and self._operations[0][0] != kind:
            raise ValueError('batch must contain one operation family')
        self._operations.append((kind, copy.deepcopy(value)))
        return self

    def update(self, values, where, *, limit=None):
        if limit is not None or self.table._where_sql(where) is None:
            raise ValueError('batch requires scalar equality without LIMIT')
        return self._queue('update', (where, self.table._normalise_row(values)))

    def update_by_pk(self, key, values):
        return self.update(values, self.table.kv._where(key))

    def update_by_key(self, key, values, key_column=None):
        return self.update(values, self.table.key_value(key_column)._where(key))

    def delete(self, where, *, limit=None):
        if limit is not None or self.table._where_sql(where) is None:
            raise ValueError('batch requires scalar equality without LIMIT')
        return self._queue('delete', where)

    def delete_by_pk(self, key):
        return self.delete(self.table.kv._where(key))

    def delete_by_key(self, key, key_column=None):
        return self.delete(self.table.key_value(key_column)._where(key))

    def insert(self, row):
        return self.insert_many([row])

    def insert_many(self, rows):
        return self._queue('insert', [self.table._normalise_row(r, complete=True) for r in rows])

    def commit(self):
        if self._closed:
            raise RuntimeError('batch is closed')
        self._closed = True
        if not self._operations:
            return 0
        kind = self._operations[0][0]
        values = [v for k,v in self._operations]
        if kind == 'insert':
            return self.table.insert_many([r for batch in values for r in batch])
        if kind == 'update':
            return self.table.update_many_where(values)
        return self.table.delete_many_where(values)

    def rollback(self):
        self._operations.clear(); self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, kind, exc, tb):
        if not self._closed:
            self.commit() if kind is None else self.rollback()


def _writer_error(exc, *, unknown=False):
    return {'error': type(exc).__name__, 'message': str(exc), 'unknown': unknown}


def _writer_result(response):
    if 'error' not in response:
        return response['result']
    error = {'SchemaError': SchemaError, 'KeyError': KeyError,
             'ValueError': ValueError, 'TypeError': TypeError,
             'SQLiteBusyError': SQLiteBusyError}.get(response['error'], SQLiteWriteProcessError)
    if response.get('unknown'):
        error = SQLiteWriteProcessError
    raise error(response['message'])


def _prepare_writer_operation(table, operation, payload):
    """Validate before the write lock; return a callback used once, never retried."""
    if operation == 'insert':
        rows = [table._normalise_row(row, complete=True) for row in payload]
        table._validate_unique_keys(rows)
        return lambda c: table._insert(c, rows)
    if operation in ('update', 'delete'):
        if operation == 'update':
            patch, where, limit = payload
            patch = table._normalise_row(patch)
        else:
            where, limit = payload
            patch = None
        table._window(limit)
        if table._where_sql(where, equality_only=True) is None:
            raise ValueError('writer conditions require scalar equalities')
        return lambda c: table._change(c, operation, where, patch, limit)
    if operation in ('update_keys', 'delete_keys'):
        key_column, items = payload
        view = table.key_value(key_column)
        keys = [view._public(item[0] if operation == 'update_keys' else item) for item in items]
        if len(set(keys)) != len(keys):
            raise ValueError('duplicate key in writer batch')
        if operation == 'update_keys':
            prepared = [(view._where(key), view._patch(key, patch)) for key, patch in items]
            return lambda c: sum(table._change(c, 'update', where, patch, strict=True)
                                 for where, patch in prepared)
        wheres = [view._where(key) for key in items]
        return lambda c: sum(table._change(c, 'delete', where, strict=True) for where in wheres)
    raise ValueError(f'unknown writer operation: {operation}')


class _SQLiteWriterService:
    """One process, one SQLite write thread; RPC threads only enqueue/wait.

    BaseManager supplies authenticated local IPC and a separate connection per
    calling thread. Unlike a Manager.Queue transport this needs no extra broker
    process, and no reply queue proxy is serialized for each operation.
    """
    def __init__(self, config, batch_size, flush_interval, queue_size, request_timeout):
        self._config = config
        self._batch_size, self._interval = batch_size, flush_interval
        self._timeout = request_timeout
        self._queue = queue.Queue(queue_size)
        self._gate = threading.Lock()
        self._accepting = True
        self._ready, self._stopped = threading.Event(), threading.Event()
        self._failure = None
        self._stats = dict(commits=0, requests=0, succeeded=0, failed=0,
                           max_group=0, active_requests=0)
        self._thread = threading.Thread(target=self._run, name='sqlite-group-commit', daemon=True)
        self._thread.start()

    def status(self):
        if not self._ready.wait(self._timeout):
            return _writer_error(SQLiteWriteProcessError('writer startup timed out'))
        if self._failure:
            return self._failure
        return {'result': {'pid': os.getpid(), 'queued_requests': self._queue.qsize(), **self._stats}}

    def _enqueue(self, item):
        # Admission and close share this gate: stop cannot overtake an admitted
        # request. Backpressure is bounded rather than an unbounded RAM log.
        with self._gate:
            if not self._accepting or self._failure:
                return _writer_error(SQLiteWriteProcessError('writer is closed or failed; request not accepted'))
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                return _writer_error(SQLiteBusyError('writer queue is full; request not accepted'))
        if not item['done'].wait(self._timeout):
            return _writer_error(SQLiteWriteProcessError(
                f"request {item['token']} outcome unknown after timeout; do not retry blindly"), unknown=True)
        return item['response']

    def execute(self, table, operation, payload, token):
        return self._enqueue(dict(table=table, operation=operation, payload=payload,
                                  token=token, done=threading.Event()))

    def flush(self):
        # A barrier covers requests admitted before it, not calls that another
        # producer has not yet submitted. Producers must finish before close.
        return self._enqueue(dict(table=None, operation='flush', token=uuid.uuid4().hex,
                                  done=threading.Event()))

    def stop(self):
        with self._gate:
            self._accepting = False
        if not self._stopped.wait(self._timeout):
            return _writer_error(SQLiteWriteProcessError(
                'writer shutdown timed out; pending request outcomes unknown'), unknown=True)
        return self._failure or {'result': True}

    @staticmethod
    def _finish(item, response):
        item['response'] = response
        item['done'].set()

    def _commit(self, db, group):
        self._stats['active_requests'] = len(group)
        prepared, responses = [], {}
        validation_errors = {}
        try:
            table = db[group[0]['table']]
            for i, request in enumerate(group):
                try:
                    prepared.append((i, _prepare_writer_operation(
                        table, request['operation'], request['payload'])))
                except (ValueError, TypeError, KeyError) as exc:
                    validation_errors[i] = responses[i] = _writer_error(exc)

            def apply(c):
                for i, callback in prepared:
                    c.execute('SAVEPOINT request')
                    try:
                        result = callback(c)
                    except (sqlite3.IntegrityError, ValueError, TypeError, KeyError) as exc:
                        c.execute('ROLLBACK TO request')
                        responses[i] = _writer_error(SchemaError(str(exc))
                            if isinstance(exc, sqlite3.IntegrityError) else exc)
                    else:
                        responses[i] = {'result': result}
                    c.execute('RELEASE request')

            if prepared:
                table._write(apply)
                self._stats['commits'] += 1
        except Exception as exc:
            # 仅保留事务开始前已确定的预校验错误；已进入事务的请求在 COMMIT 失败时必须标记 unknown。
            response = _writer_error(exc, unknown=not isinstance(exc, (SQLiteBusyError, SchemaError)))
            responses = {i: validation_errors.get(i, response) for i in range(len(group))}
        self._stats['requests'] += len(group)
        self._stats['max_group'] = max(self._stats['max_group'], len(group))
        for i, item in enumerate(group):
            response = responses[i]
            self._stats['failed' if 'error' in response else 'succeeded'] += 1
            # No acknowledgement, including a success from an earlier savepoint,
            # escapes until the outer FULL-synchronous COMMIT has returned.
            self._finish(item, response)
        self._stats['active_requests'] = 0

    def _run(self):
        pending, current = None, []
        try:
            with SQLiteDatabase(**self._config) as db:
                self._ready.set()
                while True:
                    if pending is not None:
                        request, pending = pending, None
                    else:
                        try:
                            request = self._queue.get(timeout=0.01)
                        except queue.Empty:
                            with self._gate:
                                if not self._accepting and self._queue.empty():
                                    break
                            continue
                    current = [request]
                    if request['operation'] == 'flush':
                        self._finish(request, {'result': True})
                        current = []
                        continue
                    # perf_counter is monotonic AND high-resolution on Python
                    # 3.11/Windows; monotonic() there uses 15.625 ms GetTickCount64.
                    deadline = time.perf_counter() + self._interval
                    while len(current) < self._batch_size:
                        try:
                            # Always drain immediately available work, including
                            # when flush_interval=0 (no intentional wait).
                            candidate = self._queue.get_nowait()
                        except queue.Empty:
                            remaining = deadline - time.perf_counter()
                            if remaining <= 0:
                                break
                            # Windows Condition/Queue timed waits can round a
                            # 1 ms budget up to a ~15.6 ms timer tick. Python
                            # 3.11's sleep uses a high-resolution waitable timer.
                            # Yield briefly, then drain; no spin or global timer
                            # resolution change, and no added durability delay
                            # after this collection window.
                            time.sleep(min(remaining, 0.00025))
                            continue
                        if candidate['table'] == request['table'] and candidate['operation'] != 'flush':
                            current.append(candidate)
                        else:
                            pending = candidate
                            break
                    self._commit(db, current)
                    current = []
        except BaseException as exc:
            import logging
            logging.getLogger('rtdb.sqlite_writer').exception('SQLite group-commit writer failed: %s', exc)
            self._failure = _writer_error(SQLiteWriteProcessError(
                f'writer failed; pending outcomes unknown: {exc}'), unknown=True)
        finally:
            with self._gate:
                self._accepting = False
            for item in current + ([pending] if pending else []):
                self._finish(item, self._failure or _writer_error(SQLiteWriteProcessError('writer stopped')))
            while True:
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
                self._finish(item, self._failure or _writer_error(SQLiteWriteProcessError('writer stopped')))
            self._ready.set()
            self._stopped.set()


_writer_service = None


def _initialize_writer_service(*args):
    global _writer_service
    _writer_service = _SQLiteWriterService(*args)


def _get_writer_service():
    return _writer_service


class _SQLiteWriterManager(BaseManager):
    pass


_SQLiteWriterManager.register('writer', callable=_get_writer_service,
                              exposed=('execute', 'flush', 'status', 'stop'))


class SQLiteWriteClient:
    """Share this endpoint with spawn workers; each thread connects locally.

    All methods are synchronous durable acknowledgements. ``insert_many`` and
    key batches are atomic per request; independent producers' requests share
    a commit but use savepoints to isolate validation/constraint failures.
    """
    def __init__(self, address, authkey):
        self._address, self._authkey = address, bytes(authkey)
        self._local = threading.local()

    def __getstate__(self):
        return self._address, self._authkey

    def __setstate__(self, state):
        self.__init__(*state)

    def _proxy(self):
        if getattr(self._local, 'pid', None) != os.getpid():
            manager = _SQLiteWriterManager(address=self._address, authkey=self._authkey)
            manager.connect()
            self._local.proxy = manager.writer()
            self._local.manager, self._local.pid = manager, os.getpid()
        return self._local.proxy

    def _call(self, method, *args):
        try:
            response = getattr(self._proxy(), method)(*args)
        except (EOFError, OSError) as exc:
            # No replay: the commit may have succeeded just before IPC failed.
            SQLiteWriteClient.close(self)
            raise SQLiteWriteProcessError(
                'writer connection lost; outcome unknown, do not retry blindly') from exc
        return _writer_result(response)

    def _request(self, table, operation, payload):
        table = _validate_identifier(table, label='table name')
        return self._call('execute', table, operation, payload, uuid.uuid4().hex)

    def connect(self):
        self._call('status')
        return self

    def insert_many(self, table, rows):
        return self._request(table, 'insert', list(rows))

    def append(self, table, row):
        return self.insert_many(table, [row])

    def update(self, table, values, where=None, *, limit=None):
        return self._request(table, 'update', (values, where, limit))

    def update_many(self, table, updates, *, key_column=None):
        items = list(updates.items() if isinstance(updates, Mapping) else updates)
        return self._request(table, 'update_keys', (key_column, items))

    def update_by_pk(self, table, key, values):
        return self.update_many(table, [(key, values)])

    def update_by_key(self, table, key, values, key_column=None):
        return self.update_many(table, [(key, values)], key_column=key_column)

    def delete(self, table, where=None, *, limit=None):
        return self._request(table, 'delete', (where, limit))

    def delete_many(self, table, keys, *, key_column=None):
        return self._request(table, 'delete_keys', (key_column, list(keys)))

    def delete_by_pk(self, table, key):
        return self.delete_many(table, [key])

    def delete_by_key(self, table, key, key_column=None):
        return self.delete_many(table, [key], key_column=key_column)

    def flush(self):
        return self._call('flush')

    def stats(self):
        return self._call('status')

    def close(self):
        # Release this calling thread's IPC proxy; other threads own theirs.
        self._local.__dict__.clear()


class SQLiteWriteProcess(SQLiteWriteClient):
    """Optional single writer process with bounded group commit.

    Create under ``if __name__ == '__main__'``. Pass ``writer.client()`` to
    producers, and finish/join all producers before closing this owner. Reads
    stay on SQLiteDatabase connections. The IPC transport is not a durable log;
    only a successful response certifies the FULL-synchronous SQLite commit.
    """
    def __init__(self, directory=None, *, schema_directory=None, busy_timeout=5.0,
                 transaction_retries=3, mmap_size=256 * 1024 * 1024,
                 batch_size=256, flush_interval=0.001, queue_size=1024,
                 request_timeout=30.0, start_method='spawn'):
        if (isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1 or
                isinstance(queue_size, bool) or not isinstance(queue_size, int) or queue_size < 1 or
                isinstance(transaction_retries, bool) or not isinstance(transaction_retries, int) or transaction_retries < 1 or
                isinstance(mmap_size, bool) or not isinstance(mmap_size, int) or mmap_size < 0 or
                isinstance(flush_interval, bool) or not isinstance(flush_interval, (int, float)) or
                not math.isfinite(flush_interval) or flush_interval < 0 or
                isinstance(request_timeout, bool) or not isinstance(request_timeout, (int, float)) or
                not math.isfinite(request_timeout) or request_timeout <= 0 or
                isinstance(busy_timeout, bool) or not isinstance(busy_timeout, (int, float)) or
                not math.isfinite(busy_timeout) or busy_timeout < 0):
            raise ValueError('invalid SQLite writer configuration')
        directory = Path(directory or Path.cwd() / 'dat').expanduser().resolve()
        schema_directory = (Path(schema_directory).expanduser().resolve()
                            if schema_directory else directory.parent / 'def/table')
        self._config = dict(directory=str(directory), schema_directory=str(schema_directory),
                            busy_timeout=busy_timeout, transaction_retries=transaction_retries,
                            mmap_size=mmap_size)
        self._options = (batch_size, flush_interval, queue_size, request_timeout)
        # Windows named pipes / Unix domain sockets: local IPC only, random
        # authentication key. No TCP listener and no external Redis/service.
        self._owner = _SQLiteWriterManager(authkey=os.urandom(32), ctx=mp.get_context(start_method))
        self._owner_pid = os.getpid()
        self._started = self._closed = False
        self._lifecycle = threading.RLock()

    def __getstate__(self):
        raise TypeError('pass writer.client() to workers, not the process owner')

    def _check_owner(self):
        if os.getpid() != self._owner_pid:
            raise SQLiteWriteProcessError('writer owner belongs to another process; pass client()')

    def start(self):
        self._check_owner()
        with self._lifecycle:
            if self._closed:
                raise SQLiteWriteProcessError('writer is closed')
            if not self._started:
                self._owner.start(initializer=_initialize_writer_service,
                                  initargs=(self._config, *self._options))
                super().__init__(self._owner.address, self._owner._authkey)
                try:
                    super()._call('status')
                except BaseException:
                    self._owner.shutdown()
                    self._closed = True
                    raise
                self._started = True
        return self

    def _call(self, method, *args):
        self.start()
        return super()._call(method, *args)

    @property
    def pid(self):
        return self._owner._process.pid if self._started else None

    def client(self):
        self.start()
        return SQLiteWriteClient(self._address, self._authkey)

    def close(self):
        self._check_owner()
        with self._lifecycle:
            if self._closed:
                return
            try:
                if self._started:
                    super()._call('stop')
            finally:
                self._closed = True
                if self._started:
                    self._owner.shutdown()
                    super().close()

    def __enter__(self):
        return self.start()

    def __exit__(self, kind, exc, tb):
        self.close()

class SQLiteDatabase:
    def __init__(self, directory=None, *, schema_directory=None, busy_timeout=5.0,
                 transaction_retries=3, mmap_size=256 * 1024 * 1024, database_file=None,
                 native_writable=False, connect_readonly=False):
        if busy_timeout < 0 or transaction_retries < 1 or mmap_size < 0:
            raise ValueError('invalid SQLite timeout/retry/mmap configuration')
        self.directory = Path(directory or Path.cwd() / 'dat').expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.schema_directory = Path(schema_directory) if schema_directory else self.directory.parent / 'def/table'
        self.database_file = database_file
        self.native_writable = native_writable
        # 只读连接标志：对原生 SQLite 强制 ?mode=ro 打开（避免只读请求关闭时触发 GB 级 WAL Checkpoint），
        # 同时保持 table.read_only 准确反映业务可写性。
        self.connect_readonly = bool(connect_readonly)
        schema_name = None
        if database_file is not None:
            if not sqlite_filename(database_file):
                raise ValueError('database_file must be a local SQLite filename')
            path = Path(database_file)
            if not legacy_sqlite_filename(database_file):
                if not native_database(self.directory / path):
                    raise ValueError(f'{database_file!r} requires a native SQLite embedded definition')
            else:
                full_path = self.directory / path
                if full_path.is_file() and not is_rtdb_database_file(full_path, self.schema_directory):
                    raise ValueError(f'{database_file!r} requires a native SQLite embedded definition')
                schema_name = path.stem
        self.schema_registry = SchemaRegistry(self.schema_directory, database_name=schema_name)
        self.busy_timeout, self.transaction_retries = float(busy_timeout), int(transaction_retries)
        self.mmap_size = int(mmap_size)
        self._pid, self._closed = os.getpid(), False
        self._tables, self._lock = {}, threading.RLock()
        self._embedded_cache = None

    def _check_open(self):
        if os.getpid() != self._pid:
            raise SQLiteStorageError('open a new SQLiteDatabase in each process')
        if self._closed:
            raise SQLiteStorageError('database is closed')

    def _embedded_tables(self):
        if self._embedded_cache is not None:
            return self._embedded_cache
        found = {}
        for document in iter_embedded_databases(self.directory, self.database_file):
            for definition in document.tables:
                if definition.eng_name in found:
                    raise SchemaError(f'ambiguous table {definition.eng_name!r}; specify database_file')
                found[definition.eng_name] = (definition, document)
        self._embedded_cache = found
        return found

    def table(self, name):
        self._check_open()
        name = _unquote_identifier(name)
        if not NATIVE_IDENTIFIER.fullmatch(name):
            raise ValueError(f'invalid table name: {name!r}')
        with self._lock:
            if name not in self._tables:
                embedded = self._embedded_tables().get(name)
                native = False
                if embedded is not None:
                    definition, document = embedded
                    database_name = document.path.stem
                    database_label = document.chn_name
                    shared = document.is_grouped
                    native = document.storage_format == 'native'
                else:
                    _validate_identifier(name, label='table name')
                    if self.database_file and native_database(self.directory / self.database_file):
                        raise SchemaError(f'原生 SQLite 数据库未定义表 {name!r}')
                    definition = self.schema_registry.load(name)
                    document = self.schema_registry.database_definition(name)
                    database_name = Path(self.database_file).stem if self.database_file else document.eng_name
                    database_label = document.chn_name
                    shared = document.is_grouped
                self._tables[name] = SQLiteTable(
                    self,
                    definition,
                    database_path=document.path if embedded is not None else self.directory / (database_name + DB_SUFFIX),
                    shared=shared,
                    database_label=database_label,
                    native=native,
                )
            return self._tables[name]
    __getitem__ = table
    execute = FileMappedDatabase.execute

    def write_process(self, **options):
        """Create a dedicated writer owner with this database's configuration."""
        self._check_open()
        config = dict(directory=self.directory, schema_directory=self.schema_directory,
                      busy_timeout=self.busy_timeout, transaction_retries=self.transaction_retries,
                      mmap_size=self.mmap_size)
        if self.database_file:
            raise ValueError('scoped database writers must use direct transactions')
        config.update(options)
        return SQLiteWriteProcess(**config)

    def refresh_schema(self):
        self._check_open()
        with self._lock:
            for table in self._tables.values():
                table.close()
            self._tables.clear()
            self.schema_registry.clear()
            self._embedded_cache = None

    def close(self):
        if os.getpid() != self._pid:
            raise SQLiteStorageError('do not close inherited SQLite connections')
        with self._lock:
            for table in self._tables.values():
                table.close()
            self._tables.clear()
            self._closed = True

    def __enter__(self):
        self._check_open()
        return self

    def __exit__(self, kind, exc, tb):
        self.close()
