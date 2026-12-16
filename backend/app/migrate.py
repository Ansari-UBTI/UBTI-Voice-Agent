"""Startup data upkeep for Firestore (collections need no creation - see schema.py for the data model).

Publishes version 1 of every agent that has never been published, so live calls keep working.
Runs at startup when AUTO_MIGRATE=true, or by hand:  python -m app.migrate
"""
import json
import logging

from . import db

log = logging.getLogger("migrate")


def run():
    published = publish_unpublished()
    log.info("migration done: %d agents published", published)


def publish_unpublished() -> int:
    """Agents created before versioning: publish their current settings as version 1 so live calls keep working."""
    from .services.versions import snapshot
    n = 0
    for a in db.find("agents", published_json=None):
        cfg = snapshot(a)
        v = max([r.get("version") or 0 for r in db.find("agent_versions", agent_id=a["id"], fields=["version"])],
                default=0) + 1
        db.insert("agent_versions", {"tenant_id": a["tenant_id"], "agent_id": a["id"], "version": v,
                                     "config_json": json.dumps(cfg, default=str), "note": "Initial version (migration)",
                                     "created_at": db.now()})
        db.update("agents", a["id"], {"published_json": json.dumps(cfg, default=str), "published_version": v,
                                      "published_at": db.now()})
        n += 1
    return n


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run()
