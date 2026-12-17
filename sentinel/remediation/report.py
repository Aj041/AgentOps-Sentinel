"""Application-scoped remediation report retrieval."""
import json
import sqlite3

from sentinel.store import Store


def get(store: Store, app_id: str, remediation_id: str) -> dict | None:
    with store.connect() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM remediations WHERE app_id=? AND remediation_id=?",
                         (app_id, remediation_id)).fetchone()
        if not row:
            return None
        result = dict(row)
        for key in ("baseline", "thresholds", "adoption", "live_metrics", "rollback_adoption", "proposal"):
            if result[key] is not None:
                result[key] = json.loads(result[key])
        result["events"] = [{"timestamp": x[0], "event_type": x[1], "details": json.loads(x[2])}
                            for x in db.execute("""SELECT timestamp,event_type,details FROM remediation_events
                            WHERE app_id=? AND remediation_id=? ORDER BY id""", (app_id, remediation_id))]
        incident = db.execute("SELECT category,summary,state FROM incidents WHERE app_id=? AND incident_id=?",
                              (app_id, result["incident_id"])).fetchone()
        investigation = db.execute("SELECT hypotheses,evidence FROM investigations WHERE app_id=? AND investigation_id=?",
                                   (app_id, result["investigation_id"])).fetchone()
        replay = db.execute("SELECT report FROM replays WHERE app_id=? AND replay_id=?",
                            (app_id, result["replay_id"])).fetchone()
        result["incident"] = dict(incident)
        result["investigation"] = {"hypotheses": json.loads(investigation[0]), "evidence": json.loads(investigation[1])}
        result["replay_report"] = json.loads(replay[0])
        result["limitations"] = ["Actor identity is a claim authenticated by a shared operator token.",
                                  "Quality and traffic origin are reported by the application.",
                                  "A restored configuration pointer alone does not confirm recovery."]
        return result
