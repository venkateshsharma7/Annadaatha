import base64
import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from PIL import Image

from app import IST, create_app, now, uid
from seed import seed_demo


class FoodSharingTest(unittest.TestCase):
    def setUp(self):
        self.app = create_app(dict(TESTING=True, SECRET_KEY=uid(), MONGO_DB="annadaatha_test_" + uid(),
                                   MONGO_URI=os.getenv("TEST_MONGO_URI", "mongodb://127.0.0.1:27017")))
        self.db = self.app.extensions["db"]
        self.addCleanup(self.db.client.close)
        self.addCleanup(self.db.client.drop_database, self.db.name)
        self.password = uid()
        seed_demo(self.db, self.password)
        self.donor = self.login("donor")
        self.admin = self.login("admin")
        self.a = self.login("recipient")
        self.b = self.login("recipient2")
        self.public = self.app.test_client()

    def login(self, name):
        c = self.app.test_client()
        c.get("/login")
        assert self.post(c, "/login", email=name+"@annadaatha.test", password=self.password).status_code == 302
        c.get("/dashboard")
        return c

    def post(self, c, path, **data):
        with c.session_transaction() as s:
            data["csrf"] = s["csrf"]
        return c.post(path, data=data)

    def create_listing(self, name="Event biryani", **extra):
        response = self.post(self.donor, "/donate", name=name, description="Vegetable rice",
                             area="Campus East", instructions="Side gate 27", servings="20",
                             deadline=(now()+timedelta(hours=2)).astimezone(IST).strftime("%Y-%m-%dT%H:%M"),
                             **extra)
        self.assertEqual(response.status_code, 302)
        path = response.location
        self.assertNotIn(path.encode(), self.public.get("/browse").data)
        self.assertEqual(self.post(self.admin, "/review/food/"+path.split("/")[-1], decision="approved").status_code, 302)
        return path

    def test_split_handover_and_expiry(self):
        path = self.create_listing()
        fid = path.split("/")[-1]
        listing = lambda: self.db.donations.find_one({"_id": fid})
        self.assertIn(b"Event biryani", self.public.get("/browse?area=campus").data)
        self.assertNotIn(b"Side gate 27", self.a.get(path).data)
        key = uid()
        for _ in range(2):
            self.assertEqual(self.post(self.a, path+"/reserve", quantity="8", key=key).status_code, 302)
        self.assertEqual(listing()["available"], 12)
        self.assertEqual(len(listing()["reservations"]), 1)
        self.assertIn(b"Side gate 27", self.a.get(path).data)
        self.assertEqual(self.post(self.b, path+"/reserve", quantity="12", key=uid()).status_code, 302)
        self.assertEqual(listing()["available"], 0)
        self.assertEqual(self.post(self.b, path+"/reserve", quantity="1", key=uid()).status_code, 409)
        self.assertEqual(self.post(self.admin, path+"/reservation/"+key+"/deliver").status_code, 302)
        self.assertEqual([r["state"] for r in listing()["reservations"]], ["delivered", "active"])
        self.assertNotIn(b"Side gate 27", self.a.get(path).data)
        self.assertIn(b"Side gate 27", self.b.get("/dashboard").data)
        self.assertIn(b"Delivered", self.donor.get("/dashboard").data)
        self.assertIn(b"DELIVERED", self.a.get("/dashboard").data)
        other = self.create_listing()
        other_id = other.split("/")[-1]
        self.assertEqual(self.post(self.a, other+"/reserve", quantity="2", key=uid()).status_code, 302)
        self.db.donations.update_one({"_id":other_id},{"$set":{"deadline":now()-timedelta(seconds=5)}})
        self.assertNotIn(other.encode(), self.public.get("/browse").data)
        self.assertEqual(self.public.get(other).status_code, 404)
        self.assertEqual(self.post(self.b, other+"/reserve", quantity="1", key=uid()).status_code, 409)
        self.assertIn(b"EXPIRED", self.a.get("/dashboard").data)
        self.assertNotIn(b"Side gate 27", self.a.get(other).data)

    @patch("food_images.HTTPSConnection")
    def test_automatic_illustration_on_approval(self, connection):
        self.app.config.update(CLOUDFLARE_ACCOUNT_ID="a" * 32, CLOUDFLARE_API_TOKEN="test-only")
        img = io.BytesIO()
        Image.new("RGB", (32, 32), "red").save(img, "PNG")
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "application/json"
        response.read.return_value = json.dumps({
            "result": {"image": base64.b64encode(img.getvalue()).decode()},
        }).encode()

        path = self.create_listing()
        payload = json.loads(connection.return_value.request.call_args.args[2])
        self.assertIn("Event biryani", payload["prompt"])
        self.assertNotIn("Side gate 27", payload["prompt"])
        self.assertNotIn("Campus East", payload["prompt"])
        self.assertIn(b"AI illustration", self.public.get("/browse").data)
        self.assertIn(b"AI illustration", self.public.get(path).data)
        image_response = self.public.get(path + "/photo")
        self.assertEqual(image_response.mimetype, "image/jpeg")
        self.assertEqual(self.post(self.a, path + "/illustration").status_code, 403)
        self.assertEqual(self.post(self.admin, path + "/illustration").status_code, 302)
        connection.return_value.request.assert_called_once()

        uploaded = self.create_listing("Uploaded image", photo=(io.BytesIO(img.getvalue()), "food.png"))
        self.assertNotIn(b"AI illustration", self.public.get(uploaded).data)
        self.assertEqual(self.public.get(uploaded + "/photo").status_code, 200)
        connection.return_value.request.assert_called_once()

        response.status = 429
        other = self.create_listing("Quota test meal")
        self.assertEqual(self.public.get(other).status_code, 200)
        self.assertEqual(self.public.get(other + "/photo").status_code, 404)
        self.assertEqual(self.db.donations.count_documents({"photo_claim": {"$exists": True}}), 0)

    def test_last_serving_race_and_cancellation(self):
        path = "/food/demo-biryani"
        self.assertEqual(self.post(self.donor, path+"/withdraw", quantity="19").status_code, 302)
        for invalid in ("0", "-1", "1.1", "2"):
            self.assertIn(self.post(self.a, path+"/reserve", quantity=invalid, key=uid()).status_code, (400,409))
        gate = Barrier(2)
        def claim(c):
            key = uid()
            gate.wait()
            return self.post(c, path+"/reserve", quantity="1", key=key).status_code, c, key
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(claim, (self.a,self.b)))
        self.assertEqual(sorted(status for status, _, _ in results), [302,409])
        _, client, key = next(result for result in results if result[0]==302)
        self.assertEqual(self.post(client, path+"/reservation/"+key+"/cancel").status_code,302)
        self.assertEqual(self.post(client, path+"/reservation/"+key+"/cancel").status_code,409)
        self.assertEqual(self.db.donations.find_one({"_id":"demo-biryani"})["available"],1)

    def test_registration_and_privacy(self):
        c = self.app.test_client()
        c.get("/register")
        self.assertEqual(self.post(c, "/register", name="New kitchen", role="donor", kind="Organization",
            email="kitchen@example.org", password=self.password,
            document=(io.BytesIO(b"%PDF-1.4 demo"), "proof.pdf")).status_code,302)
        c.get("/dashboard")
        self.assertEqual(c.get("/donate").status_code,403)
        user = self.db.users.find_one({"email":"kitchen@example.org"})
        path = "/verification/"+user["_id"]
        self.assertEqual(c.get(path).status_code,403)
        self.assertEqual(self.admin.get(path).status_code,200)
        self.assertEqual(self.post(self.admin,"/review/user/"+user["_id"],decision="approved").status_code,302)
        self.assertEqual(c.get("/donate").status_code,200)
        self.assertEqual(self.a.get("/donate").status_code,403)
        self.assertEqual(c.post("/logout").status_code,400)

