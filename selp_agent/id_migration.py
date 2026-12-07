"""离线短 ID 迁移；显式执行，启动应用时不会自动迁移。"""
from __future__ import annotations

import argparse
import json
import re
import socket
import sqlite3
from datetime import datetime
from pathlib import Path

from .ids import new_id


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def migrate_ids(data_dir: str | Path, *, apply: bool = False) -> dict:
    root = Path(data_dir).resolve(strict=True)
    db = root / 'data' / 'selp-agent.db'
    if not db.is_file():
        raise ValueError(f'找不到数据库：{db}')
    runtime = root / 'remote-runtime.json'
    if runtime.exists():
        port = int(json.loads(runtime.read_text(encoding='utf-8'))['port'])
        try:
            connection = socket.create_connection(('127.0.0.1', port), timeout=1)
        except OSError:
            pass
        else:
            connection.close()
            raise RuntimeError('请先退出使用此数据目录的应用，再执行离线迁移')

    conn = sqlite3.connect(db.as_uri() + '?mode=rw', uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    backup = None
    edited: list[tuple[Path, Path]] = []
    moved: list[tuple[Path, Path]] = []
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        counts = {t: conn.execute(f'SELECT count(*) FROM {_quote(t)}').fetchone()[0] for t in tables}
        mapping: dict[str, str] = {}
        categories = {}
        existing = set()
        sources = {}
        for table in ('sessions', 'sub_sessions', 'runs'):
            sources[table] = [r[0] for r in conn.execute(f'SELECT id FROM {table}')]
            existing.update(sources[table])
        for table, values in sources.items():
            categories[table] = 0
            for old in values:
                if len(old) not in (32, 36):
                    continue
                if not re.fullmatch(r'[0-9a-fA-F-]+', old):
                    raise ValueError(f'无法识别的旧 ID：{old}')
                if old not in mapping:
                    candidate = new_id()
                    while candidate in existing:
                        candidate = new_id()
                    mapping[old] = candidate
                    existing.add(candidate)
                categories[table] += 1
        report = {'database': str(db), 'ids': categories, 'applied': False}
        if not apply or not mapping:
            return report
        if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError('迁移前数据库完整性检查失败')
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('迁移前数据库已有外键错误，请先排查')

        backup = root / 'data' / 'id-backups' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + new_id())
        backup.mkdir(parents=True)
        saved = sqlite3.connect(backup / 'selp-agent.db')
        try:
            conn.backup(saved)
        finally:
            saved.close()
        (backup / 'mapping.json').write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding='utf-8')
        pattern = re.compile(r'(?<![A-Za-z0-9])(?:' + '|'.join(map(re.escape, mapping)) + r')(?![A-Za-z0-9])')
        def replace(text: str) -> str:
            return pattern.sub(lambda m: mapping[m.group()], text)

        # 仅处理应用自己的结果／记忆／项目资料目录，不修改用户工作区或日志。
        paths = []
        for name in ('tool_results', 'projects', 'memory', 'background_processes'):
            directory = root / name
            if directory.exists():
                paths.extend(directory.rglob('*'))
        paths.append(root / 'config.yaml')
        paths = [p for p in paths if p.exists()]
        for p in paths:
            if not p.resolve().is_relative_to(root) or p.is_symlink():
                raise ValueError(f'目录包含外部链接，拒绝迁移：{p}')
        text_changes = []
        renames = []
        for p in paths:
            if p.name != replace(p.name):
                target = p.with_name(replace(p.name))
                if target.exists():
                    raise FileExistsError(target)
                renames.append((p, target))
            if p.is_file() and p.suffix.lower() in ('.txt', '.json', '.md', '.yaml', '.yml'):
                original = p.read_bytes()
                try:
                    text = original.decode('utf-8')
                except UnicodeDecodeError:
                    continue
                updated = replace(text)
                if updated != text:
                    text_changes.append((p, original, updated.encode('utf-8')))

        conn.execute('PRAGMA foreign_keys=OFF')
        conn.execute('BEGIN EXCLUSIVE')
        changed_rows = 0
        for table in tables:
            columns = [r[1] for r in conn.execute(f'PRAGMA table_info({_quote(table)})') if 'TEXT' in r[2].upper()]
            if not columns:
                continue
            for row in conn.execute(f'SELECT rowid AS __migration_rowid, * FROM {_quote(table)}').fetchall():
                changes = {col: replace(row[col]) for col in columns if isinstance(row[col], str) and replace(row[col]) != row[col]}
                if changes:
                    assignments = ','.join(f'{_quote(col)}=?' for col in changes)
                    conn.execute(f'UPDATE {_quote(table)} SET {assignments} WHERE rowid=?',
                                 [*changes.values(), row['__migration_rowid']])
                    changed_rows += 1
        if conn.execute('PRAGMA foreign_key_check').fetchone():
            raise RuntimeError('迁移后外键检查失败')
        for t, count in counts.items():
            if conn.execute(f'SELECT count(*) FROM {_quote(t)}').fetchone()[0] != count:
                raise RuntimeError(f'迁移改变了表行数：{t}')
        for p, original, updated in text_changes:
            saved = backup / 'files' / p.relative_to(root)
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(original)
            edited.append((p, saved))
            p.write_bytes(updated)
        for old, target in sorted(renames, key=lambda item: len(item[0].parts), reverse=True):
            old.rename(target)
            moved.append((old, target))
        if conn.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise RuntimeError('迁移后数据库完整性检查失败')
        conn.commit()
        report.update(applied=True, backup=str(backup), changed_rows=changed_rows,
                      changed_files=len(edited), renamed_paths=len(moved))
        return report
    except Exception:
        conn.rollback()
        for old, target in reversed(moved):
            target.rename(old)
        for p, saved in reversed(edited):
            p.write_bytes(saved.read_bytes())
        raise
    finally:
        conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', required=True, type=Path)
    parser.add_argument('--apply', action='store_true', help='不传时只预览迁移数量')
    args = parser.parse_args()
    print(json.dumps(migrate_ids(args.data_dir, apply=args.apply), ensure_ascii=False, indent=2))
