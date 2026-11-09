"""Stored cases: the merged list, deletion, and the entity-index queries.

Split out of ``runner.py`` because this is a different job from dispatching
scans: everything here is a read (or a delete) against the two SQLite stores
the engines wrote, with no pool, no lock and no engine import at module load.
The Lens half is legacy-only — its engine was deleted, so nothing here can
create a Lens run, only list and remove one an older build left behind.
"""

from spyglass_pro.errors import _safe_error

# ─── Case history (both tools' SQLite stores) ──────────────────

def list_cases(limit=200):
    """Merge stored cases from both tools' stores.

    Shape matches the dashboard's case table:
    ``{id, target, qtype, run_at}``. Reads the runs/scans tables
    directly because the tools' own list APIs aggregate differently
    (spyglass groups by target/qtype; lens lists targets only).
    """
    cases = _spyglass_cases(limit) + _lens_cases(limit)
    cases.sort(key=lambda case: case.get("run_at") or "", reverse=True)
    return cases[:limit]


def _spyglass_cases(limit):
    # Private helpers on purpose: they own the SPYGLASS_HOME path and
    # schema initialisation for this vendored copy.
    try:
        from spyglass_osint import store as sg_store
        db = sg_store._connect()
    except Exception:
        # A read-only home, a missing directory or a corrupt database must
        # not take the whole Cases panel down: this store is a nice-to-have,
        # not a reason for the endpoint to fail.
        return []
    try:
        sg_store._init(db)
        rows = db.execute(
            "SELECT id, target, qtype, run_at FROM runs "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [{"id": row["id"], "target": row["target"],
                 "qtype": row["qtype"], "run_at": row["run_at"]}
                for row in rows]
    except Exception:
        return []
    finally:
        db.close()


def _lens_cases(limit):
    """Legacy Lens runs from the surviving case store.

    Lens-Extender's recon engine was deleted; only its SQLite store
    remains, so runs written by an older build still list here and can
    still be deleted. Nothing in this build can write a new one.
    """
    try:
        from lens_extender import store as le_store
        conn = le_store._get_conn()
    except Exception:
        return []
    try:
        rows = conn.execute(
            "SELECT id, target, scan_type, timestamp FROM scans "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [{"id": row["id"], "target": row["target"],
                 "qtype": f"lens_{row['scan_type']}",
                 "run_at": row["timestamp"]}
                for row in rows]
    except Exception:
        return []
    finally:
        conn.close()


def delete_case(run_id, qtype=""):
    """Delete one stored run (plus its entity index rows) by id.

    ``qtype`` picks the store: ``lens_*`` lives in the surviving Lens
    case store (legacy rows only — the engine itself is gone),
    everything else in the spyglass runs/entities tables. Done in the
    merge layer so the vendored engines stay untouched — same pattern as
    the list helpers above. Without this the case table only grows.
    """
    try:
        run_id = int(run_id)
    except (TypeError, ValueError):
        return {"error": "run id required"}
    if run_id <= 0:
        return {"error": "run id required"}
    qtype = (qtype or "").strip()
    if qtype.startswith("lens_"):
        try:
            from lens_extender import store as le_store
            conn = le_store._get_conn()
        except ImportError:
            return {"error": "Lens-Extender store unavailable"}
        try:
            cur = conn.execute("DELETE FROM scans WHERE id = ?", (run_id,))
            conn.commit()
            if not cur.rowcount:
                return {"error": f"no stored lens run #{run_id}"}
            return {"deleted": run_id, "qtype": qtype}
        except Exception as exc:
            return {"error": _safe_error(exc)}
        finally:
            conn.close()
    try:
        from spyglass_osint import store as sg_store
        db = sg_store._connect()
    except ImportError:
        return {"error": "Spyglass-OSINT store unavailable"}
    try:
        sg_store._init(db)
        # Explicit entity delete: SQLite only cascades with
        # PRAGMA foreign_keys=ON, which the store does not set.
        db.execute("DELETE FROM entities WHERE run_id = ?", (run_id,))
        cur = db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        db.commit()
        if not cur.rowcount:
            return {"error": f"no stored run #{run_id}"}
        return {"deleted": run_id, "qtype": qtype}
    except Exception as exc:
        return {"error": _safe_error(exc)}
    finally:
        db.close()


# ─── Case queries (entity index) ───────────────────────────

def _spyglass_store():
    """The vendored spyglass_osint store, or None when it can't be loaded."""
    try:
        from spyglass_osint import store
        return store
    except ImportError:
        return None


def case_diff(target, qtype=None):
    """Entity-level delta between the two most recent stored runs.

    Read-only SQLite query against the entity index — cheap enough to
    answer inline rather than through the job pool.
    """
    target = (target or "").strip()
    if not target:
        return {"error": "target required"}
    store = _spyglass_store()
    if store is None:
        return {"error": "Spyglass-OSINT store unavailable"}
    qtype = (qtype or "").strip() or None
    try:
        return store.diff(target, qtype)
    except Exception as exc:
        return {"error": _safe_error(exc)}


def case_timeline(target, qtype=None):
    """Chronological entity snapshots for a target (oldest first)."""
    target = (target or "").strip()
    if not target:
        return {"error": "target required"}
    store = _spyglass_store()
    if store is None:
        return {"error": "Spyglass-OSINT store unavailable"}
    qtype = (qtype or "").strip() or None
    try:
        return {"target": target, "qtype": qtype, "runs": store.timeline(target, qtype)}
    except Exception as exc:
        return {"error": _safe_error(exc)}


def case_profile(target):
    """Merge the latest stored run per query type into one dossier dict."""
    target = (target or "").strip()
    if not target:
        return {"error": "target required"}
    store = _spyglass_store()
    if store is None:
        return {"error": "Spyglass-OSINT store unavailable"}
    try:
        return store.export_profile(target)
    except Exception as exc:
        return {"error": _safe_error(exc)}
