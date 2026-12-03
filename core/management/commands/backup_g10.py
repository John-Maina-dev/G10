"""
Management command: `python manage.py backup_g10`

Creates a timestamped, SHA-256-verified backup archive (`.zip`) of the G-10
Self Help Group database (hot online SQLite backup, `pg_dump` for PostgreSQL,
or `mysqldump` for MySQL/MariaDB), optional uploaded media files, and optional
Django JSON fixture dump, complete with a tamper-evident `manifest.json`
embedding the live `AuditLog` hash-chain verification snapshot.

Every backup execution appends an immutable `BACKUP / BACKUP_CREATED` entry to
the SHA-256 hash-chained `AuditLog`.

Examples:
    python manage.py backup_g10 --verify
    python manage.py backup_g10 --include-media --include-json-fixture --verify --keep 14
    python manage.py backup_g10 --output-dir D:\\G10_Backups --verify --keep 30
"""

from datetime import datetime, timezone as dt_timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile

import django
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from core.audit import record_audit_event, verify_audit_log_chain
from core.models import AuditCategory


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Command(BaseCommand):
    help = (
        "Create a verified, SHA-256-manifested backup archive (.zip) of the G-10 "
        "database, optional media uploads, and optional JSON fixture, with retention pruning."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output-dir",
            type=str,
            default="",
            help="Directory to store backup archives (defaults to <BASE_DIR>/backups).",
        )
        parser.add_argument(
            "--include-media",
            action="store_true",
            default=False,
            help="Include uploaded documents & photos from MEDIA_ROOT inside the backup archive.",
        )
        parser.add_argument(
            "--include-json-fixture",
            action="store_true",
            default=False,
            help="Also include a portable Django dumpdata JSON snapshot (fixture.json).",
        )
        parser.add_argument(
            "--verify",
            action="store_true",
            default=False,
            help="Re-open the archive after creation and verify every SHA-256 digest against manifest.json.",
        )
        parser.add_argument(
            "--keep",
            type=int,
            default=0,
            help="Keep only the newest N g10_backup_*.zip files in output-dir (0 = keep all).",
        )

    def handle(self, *args, **options):
        output_dir = (
            Path(options["output_dir"]).expanduser().resolve()
            if options["output_dir"]
            else (Path(settings.BASE_DIR) / "backups").resolve()
        )
        output_dir.mkdir(parents=True, exist_ok=True)

        include_media: bool = bool(options["include_media"])
        include_json: bool = bool(options["include_json_fixture"])
        verify: bool = bool(options["verify"])
        keep: int = int(options["keep"] or 0)
        if keep < 0:
            raise CommandError("--keep must be a non-negative integer.")

        now_utc = datetime.now(dt_timezone.utc)
        stamp = now_utc.strftime("%Y%m%d_%H%M%S_%f")
        archive_name = f"g10_backup_{stamp}.zip"
        archive_path = output_dir / archive_name

        db_conf = settings.DATABASES["default"]
        engine = str(db_conf.get("ENGINE", ""))

        # Snapshot current audit chain integrity before sealing archive
        chain_status = verify_audit_log_chain()

        manifest_files: list[dict] = []

        with tempfile.TemporaryDirectory(prefix="g10_backup_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)

            # 1. Database snapshot
            db_arcname, db_tmp_file = self._dump_database(engine=engine, db_conf=db_conf, tmp_dir=tmp_dir)

            # 2. Optional portable Django JSON fixture
            fixture_file: Path | None = None
            if include_json:
                fixture_file = tmp_dir / "fixture.json"
                buf = io.StringIO()
                call_command(
                    "dumpdata",
                    exclude=["contenttypes", "auth.permission", "sessions.session"],
                    indent=2,
                    stdout=buf,
                )
                fixture_file.write_text(buf.getvalue(), encoding="utf-8")

            # 3. Assemble ZIP archive + compute SHA-256 per file
            with zipfile.ZipFile(archive_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                # Database payload
                zf.write(db_tmp_file, arcname=db_arcname)
                manifest_files.append(
                    {
                        "arcname": db_arcname,
                        "size_bytes": db_tmp_file.stat().st_size,
                        "sha256": _sha256_file(db_tmp_file),
                    }
                )

                # Optional JSON fixture
                if fixture_file is not None:
                    zf.write(fixture_file, arcname="fixture.json")
                    manifest_files.append(
                        {
                            "arcname": "fixture.json",
                            "size_bytes": fixture_file.stat().st_size,
                            "sha256": _sha256_file(fixture_file),
                        }
                    )

                # Optional Media directory
                media_files_count = 0
                if include_media:
                    media_root = Path(settings.MEDIA_ROOT)
                    if media_root.exists() and media_root.is_dir():
                        for file_path in sorted(media_root.rglob("*")):
                            if file_path.is_file():
                                rel = file_path.relative_to(media_root).as_posix()
                                arcname = f"media/{rel}"
                                zf.write(file_path, arcname=arcname)
                                manifest_files.append(
                                    {
                                        "arcname": arcname,
                                        "size_bytes": file_path.stat().st_size,
                                        "sha256": _sha256_file(file_path),
                                    }
                                )
                                media_files_count += 1

                # Tamper-evident manifest.json
                manifest = {
                    "schema_version": 1,
                    "system": "G-10 Self Help Group Management System",
                    "created_at_utc": now_utc.isoformat(),
                    "django_version": django.get_version(),
                    "database_engine": engine,
                    "include_media": include_media,
                    "include_json_fixture": include_json,
                    "media_files_count": media_files_count,
                    "audit_log_chain": {
                        "is_valid": chain_status["is_valid"],
                        "checked_count": chain_status["checked_count"],
                        "broken_ids": chain_status["broken_ids"],
                        "latest_hash": chain_status["latest_hash"],
                    },
                    "files": manifest_files,
                }
                zf.writestr(
                    "manifest.json",
                    json.dumps(manifest, indent=2, sort_keys=True),
                )

        # 4. Optional cryptographic verification pass
        if verify:
            self._verify_archive(archive_path)

        archive_sha256 = _sha256_file(archive_path)
        archive_size = archive_path.stat().st_size

        # 5. Retention pruning (--keep N)
        pruned_names: list[str] = []
        if keep > 0:
            existing = sorted(
                output_dir.glob("g10_backup_*.zip"),
                key=lambda p: (p.stat().st_mtime, p.name),
                reverse=True,
            )
            for stale in existing[keep:]:
                stale.unlink(missing_ok=True)
                pruned_names.append(stale.name)

        # 6. Immutable Audit Log entry
        record_audit_event(
            category=AuditCategory.BACKUP,
            action="BACKUP_CREATED",
            summary=(
                f"Created {'verified ' if verify else ''}system backup {archive_name} "
                f"({archive_size:,} bytes, {len(manifest_files)} archived file(s))."
            ),
            target_model="core.backup",
            target_pk=archive_name,
            target_repr=archive_name,
            metadata={
                "archive_name": archive_name,
                "archive_size_bytes": archive_size,
                "archive_sha256": archive_sha256,
                "database_engine": engine,
                "include_media": include_media,
                "include_json_fixture": include_json,
                "verified": verify,
                "pruned_count": len(pruned_names),
                "audit_chain_valid_at_backup": chain_status["is_valid"],
            },
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"G-10 backup created: {archive_path} "
                f"({archive_size:,} bytes | SHA-256: {archive_sha256[:16]}... | "
                f"verified={verify} | pruned={len(pruned_names)})"
            )
        )

    def _dump_database(self, *, engine: str, db_conf: dict, tmp_dir: Path) -> tuple[str, Path]:
        """Create a consistent database dump appropriate for the active backend."""
        if "sqlite3" in engine:
            dest_path = tmp_dir / "database.sqlite3"
            db_name = str(db_conf.get("NAME", ""))
            is_memory = db_name == ":memory:" or "mode=memory" in db_name or not Path(db_name).exists()

            dst_conn = sqlite3.connect(str(dest_path))
            try:
                if is_memory:
                    # Consistent snapshot from Django's active in-memory SQLite connection
                    # (avoids SQLite backup-API lock contention inside TestCase transactions).
                    connection.ensure_connection()
                    sql_script = "\n".join(connection.connection.iterdump())
                    dst_conn.executescript(sql_script)
                else:
                    # Online hot SQLite backup API (safe on live databases & WAL mode)
                    src_conn = sqlite3.connect(db_name, timeout=15.0)
                    try:
                        src_conn.backup(dst_conn)
                    finally:
                        src_conn.close()
            finally:
                dst_conn.close()
            return "database/database.sqlite3", dest_path

        if "postgresql" in engine or "postgis" in engine:
            pg_dump = shutil.which("pg_dump")
            if not pg_dump:
                raise CommandError("`pg_dump` was not found on PATH. Install PostgreSQL client tools.")
            dest_path = tmp_dir / "database.pgdump"
            env = os.environ.copy()
            if db_conf.get("PASSWORD"):
                env["PGPASSWORD"] = str(db_conf["PASSWORD"])
            cmd = [
                pg_dump,
                "--format=custom",
                "--no-owner",
                f"--file={dest_path}",
            ]
            if db_conf.get("HOST"):
                cmd.extend(["--host", str(db_conf["HOST"])])
            if db_conf.get("PORT"):
                cmd.extend(["--port", str(db_conf["PORT"])])
            if db_conf.get("USER"):
                cmd.extend(["--username", str(db_conf["USER"])])
            cmd.append(str(db_conf["NAME"]))
            result = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                raise CommandError(f"pg_dump failed: {result.stderr.strip()}")
            return "database/database.pgdump", dest_path

        if "mysql" in engine:
            mysqldump = shutil.which("mysqldump")
            if not mysqldump:
                raise CommandError("`mysqldump` was not found on PATH. Install MySQL/MariaDB client tools.")
            dest_path = tmp_dir / "database.sql"
            env = os.environ.copy()
            if db_conf.get("PASSWORD"):
                env["MYSQL_PWD"] = str(db_conf["PASSWORD"])
            cmd = [
                mysqldump,
                "--single-transaction",
                "--routines",
                "--triggers",
            ]
            if db_conf.get("HOST"):
                cmd.extend(["--host", str(db_conf["HOST"])])
            if db_conf.get("PORT"):
                cmd.extend(["--port", str(db_conf["PORT"])])
            if db_conf.get("USER"):
                cmd.extend(["--user", str(db_conf["USER"])])
            cmd.append(str(db_conf["NAME"]))
            with dest_path.open("wb") as out_fh:
                result = subprocess.run(cmd, env=env, stdout=out_fh, stderr=subprocess.PIPE, check=False)
            if result.returncode != 0:
                raise CommandError(f"mysqldump failed: {result.stderr.decode('utf-8', errors='replace').strip()}")
            return "database/database.sql", dest_path

        raise CommandError(f"Unsupported database engine for backup_g10: {engine}")

    def _verify_archive(self, archive_path: Path) -> None:
        """Re-read the created ZIP archive and verify every file's size and SHA-256 digest."""
        with zipfile.ZipFile(archive_path, mode="r") as zf:
            bad_member = zf.testzip()
            if bad_member is not None:
                raise CommandError(f"Backup archive CRC corruption detected in {bad_member}.")

            if "manifest.json" not in zf.namelist():
                raise CommandError("Backup verification failed: manifest.json missing from archive.")

            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            files = manifest.get("files") or []
            if not files:
                raise CommandError("Backup verification failed: manifest.json lists zero payload files.")

            for entry in files:
                arcname = entry["arcname"]
                expected_sha = entry["sha256"]
                expected_size = int(entry["size_bytes"])
                data = zf.read(arcname)
                if len(data) != expected_size:
                    raise CommandError(
                        f"Backup verification failed for {arcname}: expected {expected_size} bytes, got {len(data)}."
                    )
                actual_sha = _sha256_bytes(data)
                if actual_sha != expected_sha:
                    raise CommandError(
                        f"Backup verification failed for {arcname}: SHA-256 mismatch."
                    )
