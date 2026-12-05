import base64
import binascii
import io
import json
import re
from http.client import HTTPException, HTTPSConnection
from datetime import timedelta
from secrets import token_hex

from PIL import Image
from pymongo import ReturnDocument


FLUX_MODEL = "@cf/black-forest-labs/flux-1-schnell"
MAX_RESPONSE_BYTES = 6 * 1024 * 1024


def enabled(config):
    return bool(re.fullmatch(r"[a-fA-F0-9]{32}", config["CLOUDFLARE_ACCOUNT_ID"] or "")
                and config["CLOUDFLARE_API_TOKEN"])


def flux_photo(account, token, dish):
    prompt = (
        "Photorealistic food illustration for a community food listing. "
        "Show one naturally lit serving on a simple plate or in a jar as appropriate. "
        "Keep the named dish and its characteristic ingredients visually accurate. "
        "No people, text, logos, or extra dishes. Food name: " + json.dumps(dish, ensure_ascii=False)
    )
    conn = HTTPSConnection("api.cloudflare.com", timeout=15)
    try:
        conn.request("POST", f"/client/v4/accounts/{account}/ai/run/{FLUX_MODEL}",
                     json.dumps({"prompt": prompt, "steps": 4}).encode(),
                     {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            return None
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            return None
        if "application/json" in (response.getheader("Content-Type") or "").lower():
            result = json.loads(raw).get("result") or {}
            raw = base64.b64decode(result["image"], validate=True)
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in ("JPEG", "PNG", "WEBP") or img.width * img.height > 16_000_000:
                return None
            img.thumbnail((1024, 1024))
            out = io.BytesIO()
            img.convert("RGB").save(out, "JPEG", quality=85)
        return {"data": out.getvalue(), "mime": "image/jpeg", "ext": "jpg", "source": "ai"}
    except (OSError, HTTPException, ValueError, TypeError, AttributeError, KeyError,
            binascii.Error, Image.DecompressionBombError):
        return None
    finally:
        conn.close()


def generate_listing_photo(db, config, listing_id, timestamp):
    if not enabled(config):
        return "disabled"
    claim = token_hex(16)
    target = {"_id": listing_id, "photo_claim.id": claim}
    listing = db.donations.find_one_and_update(
        {"_id": listing_id, "approval": "approved", "photo": None,
         "available": {"$gt": 0}, "deadline": {"$gt": timestamp},
         "$or": [{"photo_claim": {"$exists": False}},
                 {"photo_claim.at": {"$lte": timestamp - timedelta(minutes=2)}}]},
        {"$set": {"photo_claim": {"id": claim, "at": timestamp}}},
        projection={"name": 1}, return_document=ReturnDocument.AFTER,
    )
    if not listing:
        return "skipped"
    try:
        photo = flux_photo(config["CLOUDFLARE_ACCOUNT_ID"], config["CLOUDFLARE_API_TOKEN"], listing["name"])
        if photo and db.donations.update_one({**target, "photo": None}, {"$set": {"photo": photo}}).modified_count:
            return "generated"
        return "unavailable"
    finally:
        db.donations.update_one(target, {"$unset": {"photo_claim": ""}})
