"""Project-level `migrate` command enforcing atomic whole-plan forward-only guards.

Supported migration entrypoint boundary (RS-HERO-001/002 Rounds 8–10):
- Acquires an exclusive, database-scoped interprocess migration lock for the
  selected physical database BEFORE constructing `MigrationExecutor`, resolving
  the plan, emitting `pre_migrate`, running `sync_apps`, or mutating
  `django_migrations`, and holds that lock through execution completion (and
  releases it cleanly on any exception).
  - PostgreSQL: dedicated session-scoped advisory lock (`pg_try_advisory_lock` /
    `pg_advisory_unlock`) on the target physical database with bounded finite
    wait. Supported connection topology: direct PostgreSQL connection or
    session-pooled connection (migrations must not run through transaction-mode
    external poolers such as PgBouncer `pool_mode=transaction` where session
    advisory locks cannot span statements/transactions).
  - File-backed SQLite: persistent sidecar lockfile at
    `<canonical_db_path>.rastisi_migrate.lock` (derived from `os.path.realpath`
    after URI decoding) with cross-platform OS file locking (`fcntl.flock` on
    POSIX, `msvcrt.locking` on Windows) plus an in-process thread lock. Never
    unlinks/recreates the sidecar inode while other processes may wait. Shared
    across separate processes regardless of `TMPDIR`/`TMP`/`TEMP`, `cwd`,
    Django DB aliases, `file:` URI vs plain path, or symlinks pointing to the
    same physical database file; isolated across unrelated databases. Fails
    closed if the lockfile cannot be created/locked or if no supported OS file
    locking facility is available.
  - In-memory SQLite: process-scoped lock keyed by shared memory URI or
    connection identity for test-runner safety.
- Computes and validates ONE single `MigrationExecutor` + `plan` inside the
  exclusive lock and executes that exact validated plan directly — eliminating
  the P39 TOCTOU gap and P40 divergent-tempdir lock split.
- Unconditionally refuses the entire plan before any write or signal if it would:
  1. Reverse (`backwards=True`) any protected forward-only migration (direct,
     indirect, dependent-app, `zero`, prefix, `--fake`, `--fake-initial`,
     `call_command`, or named DB alias — closing P37 & P38).
  2. Fake-forward (`--fake`) across any protected forward-only migration.
  3. `--prune` any protected forward-only migration record.
- Rejects contradictory write+read-only combinations (`--prune` with `--plan` or
  `--check`) cleanly before any DB access.
- Preserves pure read-only inspection (`--plan`, `--check`), normal forward and
  initial migrations, test database creation, and legitimate migrations or
  rollbacks of unrelated apps whose resolved plan does not touch any protected
  migration.
- Scope note: protects the supported Django `migrate` command and `call_command`
  entrypoints; does not claim protection against raw privileged SQL, external
  hardlink aliases across unsupported filesystems, or direct bypass of Django's
  `migrate` command via raw `MigrationExecutor` internals.
"""

from contextlib import contextmanager
import errno
import hashlib
from importlib import import_module
import math
import os
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from django.apps import apps
from django.core.management.base import CommandError, no_translations
from django.core.management.commands.migrate import Command as DjangoMigrateCommand
from django.core.management.sql import (
    emit_post_migrate_signal,
    emit_pre_migrate_signal,
)
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.migrations.exceptions import AmbiguityError, IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.state import ModelState, ProjectState
from django.utils.module_loading import module_has_submodule

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None


PROTECTED_FORWARD_ONLY_MIGRATIONS = frozenset({
    ("content", "0030_backfill_live_hero_slide_content_sets"),
    ("content", "0029_live_hero_slide_content_set"),
    ("storefront_builder", "0031_live_hero_slide_content_set"),
})

# Fixed signed 64-bit PostgreSQL advisory lock key derived from a dedicated
# namespace string so it cannot collide with application-level locks.
_PG_LOCK_DIGEST = hashlib.sha256(b"rastisi:apps.core.migrate:exclusive_lock:v1").digest()
PG_MIGRATE_ADVISORY_LOCK_KEY = int.from_bytes(_PG_LOCK_DIGEST[:8], "big", signed=True)

DEFAULT_MIGRATE_LOCK_TIMEOUT_SECONDS = 30.0
MAX_MIGRATE_LOCK_TIMEOUT_SECONDS = 3600.0
_LOCK_POLL_INTERVAL_SECONDS = 0.05

_IN_PROCESS_LOCKS_GUARD = threading.Lock()
_IN_PROCESS_LOCKS: dict[str, threading.Lock] = {}


class IrreversibleMigrationPlanError(CommandError, IrreversibleError, RuntimeError):
    """Raised before any DB write when a migrate plan violates the forward-only contract."""


class MigrationLockContentionError(CommandError, RuntimeError):
    """Raised before any DB write when the exclusive migration lock cannot be acquired."""


def _get_lock_timeout_seconds() -> float:
    raw = os.environ.get("RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_MIGRATE_LOCK_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError as exc:
        raise CommandError(
            f"Invalid RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS value {raw!r}: "
            f"must be a finite number between 0 and {MAX_MIGRATE_LOCK_TIMEOUT_SECONDS:g}."
        ) from exc
    if not math.isfinite(value) or value < 0.0 or value > MAX_MIGRATE_LOCK_TIMEOUT_SECONDS:
        raise CommandError(
            f"Invalid RASTISI_MIGRATE_LOCK_TIMEOUT_SECONDS value {raw!r}: "
            f"must be a finite number between 0 and {MAX_MIGRATE_LOCK_TIMEOUT_SECONDS:g}."
        )
    return value


def _get_in_process_lock(key: str) -> threading.Lock:
    with _IN_PROCESS_LOCKS_GUARD:
        lock = _IN_PROCESS_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _IN_PROCESS_LOCKS[key] = lock
        return lock


def _resolve_sqlite_lock_identity(connection) -> tuple[bool, str]:
    """Return (is_file_backed, canonical_key) for a SQLite connection."""
    name = str(connection.settings_dict.get("NAME") or "")
    if not name or name == ":memory:":
        return False, f"sqlite:memory:{connection.alias}:{id(connection)}"

    if name.startswith("file:"):
        parsed = urlsplit(name)
        params = parse_qs(parsed.query)
        mode_vals = [v.lower() for v in params.get("mode", [])]
        cache_vals = [v.lower() for v in params.get("cache", [])]
        if "memory" in mode_vals or parsed.path in ("", ":memory:"):
            if "shared" in cache_vals:
                return False, f"sqlite:shared-memory:{parsed.netloc}{parsed.path}"
            return False, f"sqlite:memory:{connection.alias}:{id(connection)}"
        raw_path = unquote(parsed.path)
        if parsed.netloc:
            raw_path = f"//{parsed.netloc}{raw_path}"
    else:
        raw_path = name

    canonical = os.path.normcase(os.path.realpath(os.path.abspath(raw_path)))
    return True, canonical


def _sqlite_sidecar_lock_path(canonical_db_path: str) -> str:
    """Return the stable persistent sidecar lockfile path for a canonical SQLite DB path.

    Independent of TMPDIR/TMP/TEMP, cwd, Django DB alias, file: URI, or symlinks.
    """
    return f"{canonical_db_path}.rastisi_migrate.lock"


def _try_acquire_os_file_lock(fd: int, lock_path: str) -> bool:
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return False
            raise MigrationLockContentionError(
                f"Fail-closed migration lock error: OS file locking failed on '{lock_path}' "
                f"({type(exc).__name__}: {exc}). "
                "No schema, data, or migration recorder changes were made."
            ) from exc
    if msvcrt is not None:  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                return False
            raise MigrationLockContentionError(
                f"Fail-closed migration lock error: Windows file locking failed on '{lock_path}' "
                f"({type(exc).__name__}: {exc}). "
                "No schema, data, or migration recorder changes were made."
            ) from exc
    raise MigrationLockContentionError(
        "Fail-closed migration lock error: no supported OS file locking facility "
        "(fcntl or msvcrt) is available on this platform. "
        "No schema, data, or migration recorder changes were made."
    )


def _release_os_file_lock(fd: int) -> None:
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
    elif msvcrt is not None:  # pragma: no cover - Windows
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


@contextmanager
def _exclusive_sqlite_file_lock(canonical_path: str, timeout: float):
    digest = hashlib.sha256(canonical_path.encode("utf-8")).hexdigest()
    lock_key = f"sqlite-file:{digest}"
    thread_lock = _get_in_process_lock(lock_key)
    deadline = time.monotonic() + timeout

    remaining = max(0.0, deadline - time.monotonic())
    if not thread_lock.acquire(timeout=remaining):
        raise MigrationLockContentionError(
            "Refused before execution: another migration holds the exclusive lock "
            f"for SQLite database '{canonical_path}' (timed out after {timeout:.2f}s). "
            "No schema, data, or migration recorder changes were made."
        )

    # Persistent sidecar alongside the canonical physical DB path (never deleted/recreated
    # so concurrent waiters always coordinate on the exact same inode regardless of TMPDIR).
    lock_path = _sqlite_sidecar_lock_path(canonical_path)
    fd = None
    os_locked = False
    try:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            raise MigrationLockContentionError(
                "Fail-closed migration lock error: cannot open canonical SQLite sidecar "
                f"lockfile '{lock_path}' ({type(exc).__name__}: {exc}). "
                "No schema, data, or migration recorder changes were made."
            ) from exc
        if msvcrt is not None:  # pragma: no cover - Windows requires at least 1 byte
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
        while True:
            if _try_acquire_os_file_lock(fd, lock_path):
                os_locked = True
                break
            if time.monotonic() >= deadline:
                raise MigrationLockContentionError(
                    "Refused before execution: another process holds the exclusive migration "
                    f"lock for SQLite database '{canonical_path}' (timed out after {timeout:.2f}s). "
                    "No schema, data, or migration recorder changes were made."
                )
            time.sleep(min(_LOCK_POLL_INTERVAL_SECONDS, max(0.005, deadline - time.monotonic())))
        yield
    finally:
        if os_locked and fd is not None:
            _release_os_file_lock(fd)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        thread_lock.release()


@contextmanager
def _exclusive_postgresql_lock(connection, timeout: float):
    """Acquire a dedicated session-scoped PostgreSQL advisory lock on the target DB."""
    lock_conn = connection.__class__(connection.settings_dict.copy(), alias=connection.alias)
    acquired = False
    deadline = time.monotonic() + timeout
    try:
        lock_conn.ensure_connection()
        lock_conn.set_autocommit(True)
        while True:
            with lock_conn.cursor() as cursor:
                cursor.execute("SELECT pg_try_advisory_lock(%s)", [PG_MIGRATE_ADVISORY_LOCK_KEY])
                row = cursor.fetchone()
                if row and bool(row[0]):
                    acquired = True
                    break
            if time.monotonic() >= deadline:
                raise MigrationLockContentionError(
                    "Refused before execution: another session holds the exclusive PostgreSQL "
                    f"migration advisory lock on database '{connection.alias}' "
                    f"(timed out after {timeout:.2f}s). "
                    "No schema, data, or migration recorder changes were made."
                )
            time.sleep(min(_LOCK_POLL_INTERVAL_SECONDS, max(0.005, deadline - time.monotonic())))
        yield
    finally:
        try:
            if acquired and lock_conn.connection is not None:
                with lock_conn.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(%s)", [PG_MIGRATE_ADVISORY_LOCK_KEY])
        except Exception:
            pass
        try:
            lock_conn.close()
        except Exception:
            pass


@contextmanager
def _exclusive_in_process_lock(lock_key: str, label: str, timeout: float):
    thread_lock = _get_in_process_lock(lock_key)
    if not thread_lock.acquire(timeout=timeout):
        raise MigrationLockContentionError(
            "Refused before execution: another migration holds the exclusive lock "
            f"for database '{label}' (timed out after {timeout:.2f}s). "
            "No schema, data, or migration recorder changes were made."
        )
    try:
        yield
    finally:
        thread_lock.release()


@contextmanager
def exclusive_migration_lock(connection):
    """Enforce exclusive migration execution for the selected physical database."""
    timeout = _get_lock_timeout_seconds()
    if connection.vendor == "postgresql":
        with _exclusive_postgresql_lock(connection, timeout):
            yield
        return
    if connection.vendor == "sqlite":
        is_file_backed, canonical_key = _resolve_sqlite_lock_identity(connection)
        if is_file_backed:
            with _exclusive_sqlite_file_lock(canonical_key, timeout):
                yield
        else:
            with _exclusive_in_process_lock(canonical_key, connection.alias, timeout):
                yield
        return
    raise MigrationLockContentionError(
        f"Fail-closed migration lock error: unsupported database backend '{connection.vendor}' "
        f"for interprocess exclusive migration locking on alias '{connection.alias}'. "
        "No schema, data, or migration recorder changes were made."
    )


def _validate_plan_forward_only(plan, *, is_fake: bool) -> None:
    """Refuse any plan that reverses or fake-skips a protected forward-only migration."""
    blocked_reverse = [
        f"{migration.app_label}.{migration.name}"
        for migration, backwards in plan
        if backwards and (migration.app_label, migration.name) in PROTECTED_FORWARD_ONLY_MIGRATIONS
    ]
    if blocked_reverse:
        raise IrreversibleMigrationPlanError(
            "Refused before execution: migration plan would reverse forward-only protected "
            f"migration(s): {', '.join(blocked_reverse)}. "
            "No schema, data, pre_migrate, or migration recorder changes were made. "
            "Direct, indirect, dependent-app, migrate-to-zero, and --fake reversals of "
            "RS-HERO-001/002 migrations are unconditionally prohibited; use forward repair "
            "or controlled offline recovery from a verified pre-migration backup into an "
            "isolated destination."
        )

    if is_fake:
        blocked_fake_forward = [
            f"{migration.app_label}.{migration.name}"
            for migration, backwards in plan
            if not backwards and (migration.app_label, migration.name) in PROTECTED_FORWARD_ONLY_MIGRATIONS
        ]
        if blocked_fake_forward:
            raise IrreversibleMigrationPlanError(
                "Refused before execution: --fake forward migration cannot skip protected "
                f"forward-only migration(s): {', '.join(blocked_fake_forward)}. "
                "No schema, data, or migration recorder changes were made."
            )


class Command(DjangoMigrateCommand):
    @no_translations
    def handle(self, *args, **options):
        is_plan = bool(options.get("plan"))
        is_check = bool(options.get("check_unapplied"))
        is_prune = bool(options.get("prune"))

        # Reject contradictory write + read-only flag combinations cleanly before any DB access.
        # In stock Django, --prune mutates django_migrations before --plan/--check return.
        if is_prune and (is_plan or is_check):
            raise CommandError(
                "Cannot combine --prune with --plan or --check; --prune modifies "
                "django_migrations and is not a read-only operation."
            )

        # Pure read-only inspection modes (--plan and --check without --prune)
        # do not mutate the database and do not require the exclusive write lock.
        if is_plan or is_check:
            return super().handle(*args, **options)

        database = options.get("database") or DEFAULT_DB_ALIAS
        self.verbosity = options.get("verbosity", 1)
        self.interactive = options.get("interactive", True)

        # Register app management signal handlers (standard Django behavior).
        for app_config in apps.get_app_configs():
            if module_has_submodule(app_config.module, "management"):
                import_module(".management", app_config.name)

        connection = connections[database]

        # Acquire exclusive physical-DB lock BEFORE loading migration history,
        # resolving targets/plan, validating forward-only safety, emitting
        # pre_migrate, syncing apps, or executing migrations.
        with exclusive_migration_lock(connection):
            self._handle_locked_migration(connection, options)

    def _handle_locked_migration(self, connection, options):
        # Hook for backends needing any database preparation.
        connection.prepare_database()

        try:
            executor = MigrationExecutor(connection, self.migration_progress_callback)
            executor.loader.check_consistent_history(connection)
        except (CommandError, IrreversibleMigrationPlanError, MigrationLockContentionError):
            raise
        except Exception as exc:
            raise IrreversibleMigrationPlanError(
                f"Fail-closed migration preflight error on database '{connection.alias}': "
                f"unable to load consistent migration state ({type(exc).__name__}: {exc}). "
                "No schema, data, or migration recorder changes were made."
            ) from exc

        conflicts = executor.loader.detect_conflicts()
        if conflicts:
            name_str = "; ".join(
                "%s in %s" % (", ".join(names), app) for app, names in conflicts.items()
            )
            raise CommandError(
                "Conflicting migrations detected; multiple leaf nodes in the "
                "migration graph: (%s).\nTo fix them run "
                "'python manage.py makemigrations --merge'" % name_str
            )

        run_syncdb = bool(options.get("run_syncdb"))
        app_label = options.get("app_label")
        migration_name = options.get("migration_name")
        target_app_labels_only = True

        if app_label:
            try:
                apps.get_app_config(app_label)
            except LookupError as err:
                raise CommandError(str(err))
            if run_syncdb:
                if app_label in executor.loader.migrated_apps:
                    raise CommandError(
                        "Can't use run_syncdb with app '%s' as it has migrations."
                        % app_label
                    )
            elif app_label not in executor.loader.migrated_apps:
                raise CommandError("App '%s' does not have migrations." % app_label)

        if app_label and migration_name:
            if migration_name == "zero":
                targets = [(app_label, None)]
            else:
                try:
                    migration = executor.loader.get_migration_by_prefix(
                        app_label, migration_name
                    )
                except AmbiguityError:
                    raise CommandError(
                        "More than one migration matches '%s' in app '%s'. "
                        "Please be more specific." % (migration_name, app_label)
                    )
                except KeyError:
                    raise CommandError(
                        "Cannot find a migration matching '%s' from app '%s'."
                        % (migration_name, app_label)
                    )
                target = (app_label, migration.name)
                if (
                    target not in executor.loader.graph.nodes
                    and target in executor.loader.replacements
                ):
                    incomplete_migration = executor.loader.replacements[target]
                    target = incomplete_migration.replaces[-1]
                targets = [target]
            target_app_labels_only = False
        elif app_label:
            targets = [
                key for key in executor.loader.graph.leaf_nodes() if key[0] == app_label
            ]
        else:
            targets = executor.loader.graph.leaf_nodes()

        if options.get("prune"):
            if not app_label:
                raise CommandError(
                    "Migrations can be pruned only when an app is specified."
                )
            to_prune = sorted(
                migration
                for migration in set(executor.loader.applied_migrations)
                - set(executor.loader.disk_migrations)
                if migration[0] == app_label
            )
            blocked_prune = [
                f"{app}.{name}"
                for app, name in to_prune
                if (app, name) in PROTECTED_FORWARD_ONLY_MIGRATIONS
            ]
            if blocked_prune:
                raise IrreversibleMigrationPlanError(
                    "Refused before execution: --prune cannot remove protected "
                    f"forward-only migration record(s): {', '.join(blocked_prune)}. "
                    "No schema, data, or migration recorder changes were made."
                )
            if self.verbosity > 0:
                self.stdout.write("Pruning migrations:", self.style.MIGRATE_HEADING)
            squashed_migrations_with_deleted_replaced_migrations = [
                migration_key
                for migration_key, migration_obj in executor.loader.replacements.items()
                if any(replaced in to_prune for replaced in migration_obj.replaces)
            ]
            if squashed_migrations_with_deleted_replaced_migrations:
                self.stdout.write(
                    self.style.NOTICE(
                        "  Cannot use --prune because the following squashed "
                        "migrations have their 'replaces' attributes and may not "
                        "be recorded as applied:"
                    )
                )
                for migration in squashed_migrations_with_deleted_replaced_migrations:
                    app, name = migration
                    self.stdout.write(f"    {app}.{name}")
                self.stdout.write(
                    self.style.NOTICE(
                        "  Re-run 'manage.py migrate' if they are not marked as "
                        "applied, and remove 'replaces' attributes in their "
                        "Migration classes."
                    )
                )
            else:
                if to_prune:
                    for migration in to_prune:
                        app, name = migration
                        if self.verbosity > 0:
                            self.stdout.write(
                                self.style.MIGRATE_LABEL(f"  Pruning {app}.{name}"),
                                ending="",
                            )
                        executor.recorder.record_unapplied(app, name)
                        if self.verbosity > 0:
                            self.stdout.write(self.style.SUCCESS(" OK"))
                elif self.verbosity > 0:
                    self.stdout.write("  No migrations to prune.")
            return

        # Compute the SINGLE authoritative plan under the exclusive lock and
        # validate it before any signal, syncdb, or DB mutation.
        try:
            plan = executor.migration_plan(targets)
        except Exception as exc:
            raise IrreversibleMigrationPlanError(
                f"Fail-closed migration preflight error on database '{connection.alias}': "
                f"unable to compute migration plan ({type(exc).__name__}: {exc}). "
                "No schema, data, or migration recorder changes were made."
            ) from exc

        _validate_plan_forward_only(plan, is_fake=bool(options.get("fake")))

        # At this point, ignore run_syncdb if there aren't any apps to sync.
        run_syncdb = run_syncdb and executor.loader.unmigrated_apps
        if self.verbosity >= 1:
            self.stdout.write(self.style.MIGRATE_HEADING("Operations to perform:"))
            if run_syncdb:
                if app_label:
                    self.stdout.write(
                        self.style.MIGRATE_LABEL(
                            "  Synchronize unmigrated app: %s" % app_label
                        )
                    )
                else:
                    self.stdout.write(
                        self.style.MIGRATE_LABEL("  Synchronize unmigrated apps: ")
                        + (", ".join(sorted(executor.loader.unmigrated_apps)))
                    )
            if target_app_labels_only:
                self.stdout.write(
                    self.style.MIGRATE_LABEL("  Apply all migrations: ")
                    + (", ".join(sorted({a for a, n in targets})) or "(none)")
                )
            else:
                if targets[0][1] is None:
                    self.stdout.write(
                        self.style.MIGRATE_LABEL("  Unapply all migrations: ")
                        + str(targets[0][0])
                    )
                else:
                    self.stdout.write(
                        self.style.MIGRATE_LABEL("  Target specific migration: ")
                        + "%s, from %s" % (targets[0][1], targets[0][0])
                    )

        pre_migrate_state = executor._create_project_state(with_applied_migrations=True)
        pre_migrate_apps = pre_migrate_state.apps
        emit_pre_migrate_signal(
            self.verbosity,
            self.interactive,
            connection.alias,
            stdout=self.stdout,
            apps=pre_migrate_apps,
            plan=plan,
        )

        if run_syncdb:
            if self.verbosity >= 1:
                self.stdout.write(
                    self.style.MIGRATE_HEADING("Synchronizing apps without migrations:")
                )
            if app_label:
                self.sync_apps(connection, [app_label])
            else:
                self.sync_apps(connection, executor.loader.unmigrated_apps)

        if self.verbosity >= 1:
            self.stdout.write(self.style.MIGRATE_HEADING("Running migrations:"))
        if not plan:
            if self.verbosity >= 1:
                self.stdout.write("  No migrations to apply.")
                autodetector = self.autodetector(
                    executor.loader.project_state(),
                    ProjectState.from_apps(apps),
                )
                changes = autodetector.changes(graph=executor.loader.graph)
                if changes:
                    self.stdout.write(
                        self.style.NOTICE(
                            "  Your models in app(s): %s have changes that are not "
                            "yet reflected in a migration, and so won't be "
                            "applied." % ", ".join(repr(app) for app in sorted(changes))
                        )
                    )
                    self.stdout.write(
                        self.style.NOTICE(
                            "  Run 'manage.py makemigrations' to make new "
                            "migrations, and then re-run 'manage.py migrate' to "
                            "apply them."
                        )
                    )
            fake = False
            fake_initial = False
        else:
            fake = bool(options.get("fake"))
            fake_initial = bool(options.get("fake_initial"))

        # Execute the EXACT validated plan on the SAME locked executor.
        post_migrate_state = executor.migrate(
            targets,
            plan=plan,
            state=pre_migrate_state.clone(),
            fake=fake,
            fake_initial=fake_initial,
        )
        post_migrate_state.clear_delayed_apps_cache()
        post_migrate_apps = post_migrate_state.apps

        with post_migrate_apps.bulk_update():
            model_keys = []
            for model_state in post_migrate_apps.real_models:
                model_key = model_state.app_label, model_state.name_lower
                model_keys.append(model_key)
                post_migrate_apps.unregister_model(*model_key)
        post_migrate_apps.render_multiple(
            [ModelState.from_model(apps.get_model(*model)) for model in model_keys]
        )

        emit_post_migrate_signal(
            self.verbosity,
            self.interactive,
            connection.alias,
            stdout=self.stdout,
            apps=post_migrate_apps,
            plan=plan,
        )
