from datetime import datetime, timedelta, timezone

from werkzeug.security import generate_password_hash


def seed_demo(db, password):
    accounts = [("donor", "Campus kitchen", "donor"), ("recipient", "Ananya", "recipient"),
                ("recipient2", "Neighbourhood pantry", "recipient"), ("admin", "Demo admin", "admin")]
    for ident, name, role in accounts:
        db.users.update_one({"_id": "demo-" + ident}, {"$setOnInsert": {
            "email": ident + "@annadaatha.test", "name": name, "role": role, "status": "approved",
            "kind": "Organization" if ident in ("donor", "recipient2") else "Individual",
            "password": generate_password_hash(password)}}, upsert=True)
    db.donations.update_one({"_id": "demo-biryani"}, {"$setOnInsert": {
        "name": "Vegetable biryani", "description": "Twenty packed meals from our college event.",
        "area": "Amritapuri", "instructions": "Meet the event organizer at the student centre side entrance.",
        "donor": "demo-donor", "donor_name": "Campus kitchen", "total": 20, "available": 20, "withdrawn": 0,
        "approval": "approved", "deadline": datetime.now(timezone.utc) + timedelta(hours=6),
        "reservations": [], "photo": None}}, upsert=True)

