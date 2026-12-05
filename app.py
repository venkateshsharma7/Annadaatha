import hmac
import io
import math
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps

import click
from dotenv import load_dotenv
from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)
from PIL import Image, UnidentifiedImageError
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError
from werkzeug.security import check_password_hash, generate_password_hash
from food_images import enabled as image_generation_enabled, generate_listing_photo

load_dotenv()
IST = timezone(timedelta(hours=5, minutes=30))
LIVE = {"$expr": {"$gt": ["$deadline", "$$NOW"]}}


def now():
    return datetime.now(timezone.utc)


def uid():
    return uuid.uuid4().hex


def admin_user(email, password, user_id=None):
    return dict(_id=user_id or uid(), email=email.strip().lower(),
                name="Administrator", role="admin", status="approved",
                kind="Individual", password=generate_password_hash(password))


def bootstrap_admin(app, users):
    email = app.config["BOOTSTRAP_ADMIN_EMAIL"]
    password = app.config["BOOTSTRAP_ADMIN_PASSWORD"]
    if not (email or password) or users.find_one({"role": "admin"}, {"_id": 1}):
        return
    email = (email or "").strip().lower()
    if (len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email)
            or not 16 <= len(password or "") <= 200):
        app.logger.warning("Admin setup requires a valid email and a password of 16–200 characters.")
        return
    try:
        users.insert_one(admin_user(email, password, user_id="initial-admin"))
    except DuplicateKeyError:
        if not users.find_one({"role": "admin"}, {"_id": 1}):
            app.logger.warning("Admin setup email is already registered. Use a different email.")
    else:
        app.logger.warning("Initial administrator created. Remove both BOOTSTRAP_ADMIN variables.")


def field(key, limit=160):
    value = request.form.get(key, "").strip()
    if not value or len(value) > limit:
        abort(400, f"Please enter a valid {key.replace('_', ' ')} (up to {limit} characters).")
    return value


def quantity(key):
    value = request.form.get(key, "")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", value):
        abort(400, "Enter a whole number between 1 and 99,999.")
    return int(value)


def upload(key, private=False):
    part = request.files.get(key)
    if not part or not part.filename:
        if private:
            abort(400, "Please attach a verification document.")
        return None
    data = part.read(3 * 1024 * 1024 + 1)
    if len(data) > 3 * 1024 * 1024:
        abort(400, "Uploads must be 3 MB or smaller.")
    if private and data.startswith(b"%PDF-"):
        return {"data": data, "mime": "application/pdf", "ext": "pdf"}
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in ("JPEG", "PNG", "WEBP") or img.width * img.height > 16000000:
                raise ValueError()
            img.thumbnail((1400, 1400))
            dest = io.BytesIO()
            img.convert("RGB").save(dest, "JPEG", quality=85)
            return {"data": dest.getvalue(), "mime": "image/jpeg", "ext": "jpg"}
    except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError):
        abort(400, "Choose a JPG, PNG or WebP image, or a PDF for verification.")


def role(*roles, approved=False):
    def decorate(fn):
        @wraps(fn)
        def guarded(*args, **kwargs):
            if not g.user:
                return redirect(url_for("login"))
            if g.user["role"] not in roles or (approved and g.user["status"] != "approved"):
                abort(403, "Your account needs the appropriate role and approval.")
            return fn(*args, **kwargs)
        return guarded
    return decorate


def create_app(config=None):
    app = Flask(__name__)
    app.config.from_mapping(SECRET_KEY=os.getenv("SECRET_KEY"), MONGO_URI=os.getenv("MONGO_URI"),
                            MONGO_DB=os.getenv("MONGO_DB", "annadaatha_v2"),
                            BOOTSTRAP_ADMIN_EMAIL=os.getenv("BOOTSTRAP_ADMIN_EMAIL"),
                            BOOTSTRAP_ADMIN_PASSWORD=os.getenv("BOOTSTRAP_ADMIN_PASSWORD"),
                            CLOUDFLARE_ACCOUNT_ID=os.getenv("CLOUDFLARE_ACCOUNT_ID"),
                            CLOUDFLARE_API_TOKEN=os.getenv("CLOUDFLARE_API_TOKEN"),
                            MAX_CONTENT_LENGTH=4*1024*1024, SESSION_COOKIE_HTTPONLY=True,
                            SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE") == "1")
    app.config.update(config or {})
    if not app.secret_key or not app.config["MONGO_URI"]:
        raise RuntimeError("Set SECRET_KEY and MONGO_URI. See .env.example.")
    db = MongoClient(app.config["MONGO_URI"], tz_aware=True, serverSelectionTimeoutMS=5000)[app.config["MONGO_DB"]]
    users, foods = db.users, db.donations
    app.extensions["db"] = db
    users.create_index("email", unique=True)
    bootstrap_admin(app, users)
    foods.create_index([("approval", 1), ("deadline", 1)])
    foods.create_index("reservations.user")
    foods.create_index("donor")
    projection = {"photo.data": 0}

    def expire():
        foods.update_many({"deadline": {"$lte": now()}, "reservations.state": "active"},
                          {"$set": {"reservations.$[r].state": "expired"}},
                          array_filters=[{"r.state": "active"}])

    @app.before_request
    def prepare():
        if request.endpoint == "static":
            return
        g.user = users.find_one({"_id": session["user"]}, {"document": 0, "password": 0}) if "user" in session else None
        if request.method == "POST" and ("csrf" not in session or not hmac.compare_digest(
                session["csrf"].encode(), request.form.get("csrf", "").encode())):
            abort(400, "Your form expired. Reload the page and try again.")
        session.setdefault("csrf", secrets.token_urlsafe(32))
        expire()

    @app.after_request
    def headers(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    app.jinja_env.globals.update(now=now, token=uid)
    app.jinja_env.globals["ai_images_enabled"] = lambda: image_generation_enabled(app.config)
    app.jinja_env.filters["local"] = lambda dt: dt.astimezone(IST).strftime("%d %b · %I:%M %p IST")

    @app.template_filter("remaining")
    def remaining(dt):
        mins = math.ceil((dt-now()).total_seconds()/60)
        if mins <= 0:
            return "Pickup ended"
        if mins < 60:
            return f"{mins} min left"
        return f"{mins//60}h {mins%60}m left"

    def available():
        return {"approval": "approved", "available": {"$gt": 0}, "deadline": {"$gt": now()}}

    def viewable(fid):
        food = foods.find_one({"_id": fid}, projection)
        if not food:
            abort(404)
        user = g.user or {}
        owner = user.get("_id") == food["donor"] or user.get("role") == "admin"
        mine = [r for r in food["reservations"] if r["user"] == user.get("_id")]
        if not owner and not mine and (food["approval"] != "approved" or food["deadline"] <= now()):
            abort(404)
        return food, owner, mine

    @app.get("/")
    def home():
        return render_template("index.html", foods=list(foods.find(available(), projection).sort("deadline", 1).limit(3)))

    @app.get("/browse")
    def browse():
        query = available()
        area = request.args.get("area", "").strip()[:120]
        if area:
            query["area"] = {"$regex": re.escape(area), "$options": "i"}
        return render_template("browse.html", foods=list(foods.find(query, projection).sort("deadline", 1)), area=area)

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            who, kind = field("role"), field("kind")
            if who not in ("donor", "recipient") or kind not in ("Individual", "Organization"):
                abort(400, "Choose a valid role and account type.")
            email, name = field("email", 254).lower(), field("name")
            password = request.form.get("password", "")
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or not 10 <= len(password) <= 200:
                abort(400, "Enter a valid email and a password of 10–200 characters.")
            user = dict(_id=uid(), name=name, email=email, password=generate_password_hash(password),
                        role=who, kind=kind, status="pending", document=upload("document", True))
            try:
                users.insert_one(user)
            except DuplicateKeyError:
                abort(409, "An account already uses that email. Please sign in.")
            session.clear()
            session["user"] = user["_id"]
            return redirect(url_for("dashboard"))
        return render_template("auth.html", registering=True)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            user = users.find_one({"email": field("email", 254).lower()}, {"document": 0})
            if not user or not check_password_hash(user["password"], request.form.get("password", "")[:201]):
                abort(401, "The email or password is incorrect.")
            session.clear()
            session["user"] = user["_id"]
            return redirect(url_for("dashboard"))
        return render_template("auth.html", registering=False)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("home"))

    @app.route("/donate", methods=["GET", "POST"])
    @role("donor", approved=True)
    def donate():
        if request.method == "POST":
            try:
                deadline = datetime.strptime(field("deadline"), "%Y-%m-%dT%H:%M").replace(tzinfo=IST)
            except ValueError:
                abort(400, "Enter a valid pickup deadline.")
            if deadline <= now():
                abort(400, "Choose a future pickup deadline.")
            total = quantity("servings")
            fid = uid()
            foods.insert_one(dict(_id=fid, name=field("name"), description=field("description", 2000),
                area=field("area"), instructions=field("instructions", 1500), donor=g.user["_id"],
                donor_name=g.user["name"], total=total, available=total, withdrawn=0, approval="pending",
                deadline=deadline, reservations=[], photo=upload("photo")))
            flash("Submitted for review. You can track approval here.")
            return redirect(url_for("detail", fid=fid))
        return render_template("donate.html")

    @app.get("/food/<fid>")
    def detail(fid):
        food, owner, mine = viewable(fid)
        active = any(r["state"] == "active" for r in mine) and food["deadline"] > now()
        return render_template("detail.html", f=food, private=owner or active, active=active)

    @app.get("/food/<fid>/photo")
    def photo(fid):
        viewable(fid)
        row = foods.find_one({"_id": fid}, {"photo": 1})["photo"]
        if not row:
            abort(404)
        return send_file(io.BytesIO(row["data"]), mimetype=row["mime"])

    @app.post("/food/<fid>/reserve")
    @role("recipient", approved=True)
    def reserve(fid):
        n, key = quantity("quantity"), field("key", 32)
        if not re.fullmatch("[a-f0-9]{32}", key):
            abort(400, "Reload the listing to request servings.")
        user = g.user["_id"]
        reservation = dict(id=key, user=user, name=g.user["name"], quantity=n, state="active", created=now())
        result = foods.update_one({"_id": fid, "approval": "approved", **LIVE, "available": {"$gte": n},
            "reservations.id": {"$ne": key}, "reservations": {"$not": {"$elemMatch": {"user": user, "state": "active"}}}},
            {"$inc": {"available": -n}, "$push": {"reservations": reservation}})
        if not result.modified_count:
            if not foods.find_one({"_id": fid, "reservations": {"$elemMatch": {"user": user, "id": key}}}, {"_id": 1}):
                abort(409, "These servings are unavailable, pickup has ended, or you already have an active request.")
        return redirect(url_for("detail", fid=fid))

    @app.post("/food/<fid>/withdraw")
    @role("donor", approved=True)
    def withdraw(fid):
        n = quantity("quantity")
        result = foods.update_one({"_id": fid, "donor": g.user["_id"], **LIVE, "available": {"$gte": n}},
                                  {"$inc": {"available": -n, "withdrawn": n}})
        if not result.modified_count:
            abort(409, "Only your remaining unreserved servings can be withdrawn before pickup ends.")
        flash("Unreserved servings withdrawn.")
        return redirect(url_for("dashboard"))

    @app.post("/food/<fid>/reservation/<rid>/<action>")
    @role("recipient", "admin", approved=True)
    def transition(fid, rid, action):
        match = {"id": rid, "state": "active"}
        update = {}
        if action == "cancel" and g.user["role"] == "recipient":
            match["user"] = g.user["_id"]
            food = foods.find_one({"_id": fid, "reservations": {"$elemMatch": match}}, {"reservations.$": 1})
            if not food:
                abort(409, "This reservation is no longer active.")
            update["$inc"] = {"available": food["reservations"][0]["quantity"]}
            state = "cancelled"
        elif action == "deliver" and g.user["role"] == "admin":
            state = "delivered"
        else:
            abort(403)
        update["$set"] = {"reservations.$.state": state, "reservations.$.updated": now()}
        result = foods.update_one({"_id": fid, "approval": "approved", **LIVE,
                                   "reservations": {"$elemMatch": match}}, update)
        if not result.modified_count:
            abort(409, "This reservation is no longer active.")
        flash(f"Reservation {state}.")
        return redirect(url_for("dashboard"))

    @app.get("/dashboard")
    @role("admin", "donor", "recipient")
    def dashboard():
        user = g.user
        query = {"donor": user["_id"]} if user["role"] == "donor" else {}
        if user["role"] == "recipient":
            query = {"reservations.user": user["_id"]}
        listings = list(foods.find(query, projection).sort("deadline", -1))
        pending = list(users.find({"status": "pending"}, {"document": 0, "password": 0})) if user["role"] == "admin" else []
        return render_template("dashboard.html", foods=listings, pending=pending)

    @app.post("/review/<kind>/<ident>")
    @role("admin", approved=True)
    def review(kind, ident):
        status = field("decision")
        if status not in ("approved", "rejected") or kind not in ("food", "user"):
            abort(400)
        reason = field("reason", 500) if status == "rejected" else ""
        collection, key = (foods, "approval") if kind == "food" else (users, "status")
        if not collection.update_one({"_id": ident, key: "pending"}, {"$set": {key: status, "reason": reason}}).modified_count:
            abort(409, "This item has already been reviewed.")
        flash("Review saved.")
        if kind == "food" and status == "approved":
            try_food_image(ident)
        return redirect(url_for("dashboard"))

    def try_food_image(fid):
        outcome = generate_listing_photo(db, app.config, fid, now())
        messages = {
            "generated": "AI food illustration added.",
            "unavailable": "The image service is unavailable. You can retry from the listing.",
        }
        if outcome in messages:
            flash(messages[outcome])

    @app.post("/food/<fid>/illustration")
    @role("admin", approved=True)
    def illustrate(fid):
        try_food_image(fid)
        return redirect(url_for("dashboard"))

    @app.get("/verification/<ident>")
    @role("admin", approved=True)
    def verification(ident):
        row = users.find_one({"_id": ident}, {"document": 1})
        doc = (row or {}).get("document")
        if not doc:
            abort(404)
        return send_file(io.BytesIO(doc["data"]), mimetype=doc["mime"], as_attachment=True,
                         download_name=f"verification-{ident}.{doc['ext']}")

    @app.cli.command("expire")
    def expire_command():
        expire()

    @app.cli.command("create-admin")
    @click.argument("email")
    @click.password_option()
    def create_admin(email, password):
        if len(password) < 10:
            raise click.ClickException("Use a password of at least 10 characters.")
        try:
            users.insert_one(admin_user(email, password))
        except DuplicateKeyError:
            raise click.ClickException("That email is already registered.")

    from seed import seed_demo

    @app.cli.command("seed-demo")
    def seed_command():
        password = os.getenv("DEMO_PASSWORD", "")
        if len(password) < 10 or not db.name.endswith("_demo"):
            raise click.ClickException("Set DEMO_PASSWORD (10+ characters) and use a database ending in _demo.")
        seed_demo(db, password)

    from werkzeug.exceptions import HTTPException

    @app.errorhandler(HTTPException)
    def problem(error):
        return render_template("error.html", error=error), error.code

    return app

