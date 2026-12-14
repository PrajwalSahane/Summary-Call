"""Create a coordinated, hashed backup while application writers are stopped.

No automatic restore into an existing database is provided. Restore must target
an explicitly disposable or new empty database and persistent source directory.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

import asyncpg


def file_hash(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source,'sha256').hexdigest()


def hashes(root):
    result={}
    for path in sorted(root.rglob('*')):
        if path.is_symlink():raise ValueError('Backup source must not contain symbolic links')
        if path.is_file() and not path.name.startswith('.'):
            result[str(path.relative_to(root))]=file_hash(path)
    return result


def verify(root,manifest,database=None):
    data=json.loads(Path(manifest).read_text())
    if database and file_hash(database)!=data['database_sha256']:
        raise ValueError('Database dump verification failed')
    expected=data['sources']
    actual=hashes(Path(root))
    failures=[name for name,digest in expected.items() if actual.get(name)!=digest]
    if failures:raise ValueError(f'Source verification failed for {len(failures)} files')
    return len(expected)


async def create(root,output,writers_stopped):
    if not writers_stopped:raise ValueError('Stop the application and bridge writers after draining work, then confirm --writers-stopped')
    dsn=os.environ.get('ACCOUNTING_OPERATOR_DATABASE_URL')
    if not dsn:raise ValueError('Set ACCOUNTING_OPERATOR_DATABASE_URL explicitly')
    root=Path(root).resolve();output=Path(output).resolve()
    if output.is_relative_to(root):raise ValueError('Write the backup outside the source directory')
    if output.exists():raise ValueError('Backup destination already exists')
    conn=await asyncpg.connect(dsn)
    try:
        if not await conn.fetchval('SELECT mutations_paused FROM operation_control WHERE id=1'):raise ValueError('Pause mutations before backup')
        if await conn.fetchval("SELECT 1 FROM billing_jobs WHERE state='processing' LIMIT 1"):raise ValueError('Processing has not drained; reconcile interrupted work first')
        versions=[r['version'] for r in await conn.fetch('SELECT version FROM repair_migrations ORDER BY version')]
        manifest={'schema_versions':versions,'sources':await asyncio.to_thread(hashes,root)}
        with tempfile.TemporaryDirectory(prefix='accounting-backup-') as temporary:
            dump=Path(temporary)/'database.dump'
            environment={**os.environ,'PGDATABASE':dsn}
            result=await asyncio.to_thread(subprocess.run,['pg_dump','--format=custom','--file',str(dump)],env=environment,capture_output=True)
            if result.returncode:raise RuntimeError('pg_dump failed; no backup produced')
            manifest['database_sha256']=file_hash(dump)
            # Files must remain unchanged throughout the database snapshot.
            if manifest['sources']!=await asyncio.to_thread(hashes,root):raise ValueError('Sources changed during backup; keep writers stopped and retry')
            manifest_path=Path(temporary)/'manifest.json';manifest_path.write_text(json.dumps(manifest,indent=2))
            descriptor=os.open(output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            try:
                with os.fdopen(descriptor,'wb') as stream,tarfile.open(fileobj=stream,mode='w:gz') as archive:
                    archive.add(dump,arcname='database.dump');archive.add(manifest_path,arcname='manifest.json')
                    for name in manifest['sources']:archive.add(root/name,arcname='sources/'+name,recursive=False)
            except BaseException:
                output.unlink(missing_ok=True);raise
        for path in (output,output.parent):
            descriptor=os.open(path,os.O_RDONLY)
            try:os.fsync(descriptor)
            finally:os.close(descriptor)
        return {'files':len(manifest['sources']),'schema_versions':versions,'backup_sha256':file_hash(output)}
    finally:await conn.close()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['create','verify']);parser.add_argument('--sources',required=True)
    parser.add_argument('--output');parser.add_argument('--manifest');parser.add_argument('--database');parser.add_argument('--writers-stopped',action='store_true')
    args=parser.parse_args()
    if args.command=='verify':print(json.dumps({'verified_sources':verify(args.sources,args.manifest,args.database)}))
    else:print(json.dumps(asyncio.run(create(args.sources,args.output,args.writers_stopped))))


if __name__=='__main__':main()
