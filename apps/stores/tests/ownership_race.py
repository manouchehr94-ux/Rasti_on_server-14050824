"""Observability for real PostgreSQL barriers. Never log query arguments."""
import threading
from datetime import datetime, timezone
from unittest.mock import patch

from django.db import close_old_connections, connection, connections


def race(targets):
    from apps.stores.models import DomainOwnershipPeriod

    barrier = threading.Barrier(len(targets))
    results = [None] * len(targets)
    traces = [{} for _ in targets]

    def stamp():
        return datetime.now(timezone.utc).isoformat(timespec="microseconds")

    def worker(index, target):
        close_old_connections()
        db = connections["default"]
        trace = traces[index]

        def observe(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if ("FOR UPDATE" in sql or "FOR NO KEY UPDATE" in sql or
                    'INSERT INTO "stores_domainregistry"' in sql) and context["cursor"].rowcount:
                trace.setdefault("lock", stamp())
            return result

        def timed(fn, label):
            def run():
                value = fn()
                trace.setdefault(label, []).append(stamp())
                return value
            return run

        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_backend_pid()")
                trace["pid"] = cursor.fetchone()[0]
            trace["barrier"] = stamp()
            barrier.wait(timeout=30)
            with db.execute_wrapper(observe), patch.object(db, "commit", timed(db.commit, "commit")), \
                    patch.object(db, "rollback", timed(db.rollback, "rollback")):
                results[index] = target()
        except BaseException as exc:
            results[index] = exc
        finally:
            trace["end"] = stamp()
            connections.close_all()

    threads = [threading.Thread(target=worker, args=(i, t)) for i, t in enumerate(targets)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
        if thread.is_alive():
            raise AssertionError("Database worker timed out")
    if len({r["pid"] for r in traces}) != len(threads):
        raise AssertionError("Database connection was shared")
    print("PG_RACE", traces, [type(r).__name__ for r in results],
          list(DomainOwnershipPeriod.objects.values_list("hostname", "generation", "store_id", "state")))
    return results
