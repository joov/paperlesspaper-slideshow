"""Tests für paperlesspaper_slideshow.py mit einem nachgebauten API-Server.

Der Server ahmt nur das nach, was das Skript von der paperlesspaper-API
braucht. Ausführen mit:  python3 -m unittest -v
"""

import copy
import http.server
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import paperlesspaper_slideshow as pp

API_KEY = "a" * 64
START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def oid(number):
    """Eine ID im Format der API (24 Hex-Zeichen)."""
    return "%024x" % number


ORG = oid(1)
FRAME = oid(2)
OTHER_FRAME = oid(3)


def day(number):
    """Hochladedatum: Tag 0 ist am ältesten."""
    return (START + timedelta(days=number)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def make_paper(number, kind="image", uploaded=0, device=FRAME, **extra):
    paper = {
        "id": oid(number),
        "name": "",
        "kind": kind,
        "deviceId": device,
        "organization": ORG,
        "meta": {},
        "createdAt": day(uploaded),
        "updatedAt": day(uploaded),
    }
    paper.update(extra)
    return paper


def make_slideshow(number, selected=(), device=FRAME, order="default", name="Diashow"):
    return make_paper(
        number,
        kind="slides",
        device=device,
        name=name,
        meta={
            "selectedPapers": {paper_id: True for paper_id in selected},
            "order": order,
            "currentSlide": 0,
        },
    )


def make_device(number, paper=None):
    return {
        "id": oid(number),
        "name": "Rahmen %d" % number,
        "deviceId": "nrf-%d" % number,
        "kind": "epaper",
        "organization": ORG,
        "paper": paper,
        "meta": {},
    }


class FakeApiHandler(http.server.BaseHTTPRequestHandler):
    """Verhält sich wie die paperlesspaper-API für die Aufrufe des Skripts."""

    def log_message(self, *args):
        pass

    def _send(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _entry(self, entry_id):
        for entry in self.server.state["papers"]:
            if entry["id"] == entry_id:
                return entry
        return None

    def _id_in_path(self, path):
        return path.rsplit("/", 1)[1]

    def _handle(self):
        state = self.server.state
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        url = urlsplit(self.path)
        path = url.path[len("/v1"):]
        query = parse_qs(url.query)
        state["requests"].append((self.command, path, raw))
        state["full_paths"].append(self.path)

        if self.headers.get("x-api-key") != state["api_key"]:
            return self._send(401, {"message": "No authorization token was found"})
        # Die echte API lehnt Abfrageparameter und Felder ab, die sie nicht
        # ausdrücklich erwartet, mit HTTP 400 ab.
        allowed_query = {
            "/organizations/": set(),
            "/devices/": {"organization", "patient", "limit", "page", "sortBy", "name", "role", "search", "offset"},
            "/papers/": {"organization", "deviceId", "limit", "page", "sortBy", "name", "role", "search", "offset", "orientedImagesOnly"},
        }
        if self.command == "GET" and path in allowed_query and set(query) - allowed_query[path]:
            return self._send(400, {"message": "Validation error"})
        allowed_body = {"name", "deviceId", "devicePaperId", "kind", "meta", "organization"}
        writes_paper = self.command == "POST" and (
            path == "/papers/"
            or (path.startswith("/papers/") and not path.startswith("/papers/uploadSingleImage/"))
        )
        if writes_paper and set(json.loads(raw)) - allowed_body:
            return self._send(400, {"message": "Validation error"})
        if (self.command, path) in state["fail"]:
            return self._send(500, {"message": "Simulierter Fehler"})

        if self.command == "GET" and path == "/organizations/":
            shape = state.get("organizations_shape", "pages")
            if shape == "weird":
                return self._send(200, {"items": state["organizations"]})
            if shape == "list":
                return self._send(200, state["organizations"])
            # So antwortet die echte API: seitenweise verpackt.
            return self._send(
                200,
                {
                    "results": state["organizations"],
                    "page": 1,
                    "limit": 100,
                    "totalPages": 1,
                    "totalResults": len(state["organizations"]),
                },
            )

        if self.command == "GET" and path in ("/devices/", "/papers/"):
            collection = "devices" if path == "/devices/" else "papers"
            organization = query.get("organization", [None])[0]
            entries = [entry for entry in state[collection] if entry.get("organization") == organization]
            limit = int(query.get("limit", ["100"])[0])
            page = int(query.get("page", ["1"])[0])
            return self._send(
                200,
                {
                    "results": entries[(page - 1) * limit : page * limit],
                    "page": page,
                    "limit": limit,
                    "totalPages": max(1, -(-len(entries) // limit)),
                    "totalResults": len(entries),
                },
            )

        if self.command == "GET" and path.startswith("/devices/"):
            for device in state["devices"]:
                if device["id"] == self._id_in_path(path):
                    return self._send(200, device)
            return self._send(404, {"message": "Not found"})

        if self.command == "DELETE" and path.startswith("/papers/"):
            paper = self._entry(self._id_in_path(path))
            if paper is None:
                # So antwortet die echte API, wenn es den Eintrag nicht mehr gibt.
                return self._send(403, {"message": "Paper was not found (validatePaper)"})
            state["papers"].remove(paper)
            # Die echte API entfernt gelöschte Bilder aus allen Diashows.
            for entry in state["papers"]:
                entry.setdefault("meta", {}).get("selectedPapers", {}).pop(paper["id"], None)
            return self._send(200, paper)

        if self.command == "POST" and path == "/papers/":
            body = json.loads(raw)
            used = [int(entry["id"], 16) for entry in state["papers"] + state["devices"]]
            paper = {"id": oid(max(used) + 1), "name": "", "meta": {}, "createdAt": day(99), "updatedAt": day(99)}
            paper.update(body)
            state["papers"].append(paper)
            self._activate(body["deviceId"], paper["id"])
            return self._send(201, paper)

        if self.command == "POST" and path.startswith("/papers/uploadSingleImage/"):
            paper = self._entry(self._id_in_path(path))
            if not self.headers.get("Content-Type", "").startswith("multipart/form-data; boundary="):
                return self._send(400, {"message": "Expected multipart"})
            if paper is None or paper["kind"] != "slides":
                return self._send(400, {"message": "Not a slideshow"})
            if state.get("push_result") is not None:
                return self._send(200, state["push_result"])
            if not paper["meta"].get("selectedPapers"):
                # So antwortet die echte API, wenn die Diashow leer ist.
                return self._send(200, {"message": "Paper is missing selectedPapers"})
            state["prepared"].append(paper["id"])
            return self._send(
                200,
                {"uploadSingleImageFromAny": {"skippedUpload": bool(state.get("skipped"))}},
            )

        if self.command == "POST" and path.startswith("/papers/"):
            paper = self._entry(self._id_in_path(path))
            if paper is None:
                return self._send(404, {"message": "Not found"})
            # Die echte API setzt die Diashow dabei als aktuelles Bild des Rahmens.
            paper.update(json.loads(raw))
            self._activate(paper["deviceId"], paper["id"])
            return self._send(200, paper)

        return self._send(404, {"code": 404, "message": "Not found", "raw": None})

    def _activate(self, device_id, paper_id):
        for device in self.server.state["devices"]:
            if device["id"] == device_id:
                device["paper"] = paper_id

    do_GET = _handle
    do_POST = _handle
    do_DELETE = _handle


class ScriptTestCase(unittest.TestCase):
    def setUp(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeApiHandler)
        server.daemon_threads = True
        self.state = server.state = {
            "api_key": API_KEY,
            "organizations": [{"id": ORG, "name": "Privat"}],
            "devices": [make_device(2)],
            "papers": [],
            "requests": [],
            "full_paths": [],
            "prepared": [],
            "fail": {},
        }
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base_url = "http://127.0.0.1:%d/v1" % server.server_address[1]

        for patcher in (
            mock.patch.dict(os.environ, {pp.API_KEY_ENV: API_KEY}),
            mock.patch.object(pp, "DEFAULT_CONFIG_FILE", os.path.join(tempfile.gettempdir(), "fehlt.conf")),
            mock.patch.object(pp.time, "sleep"),
            mock.patch.object(pp.LOG, "disabled", True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_script(self, *extra):
        return pp.main(["--base-url", self.base_url] + list(extra))

    def count(self, method, path):
        """Anzahl der Aufrufe mit genau diesem Pfad."""
        return sum(1 for (used, used_path, _) in self.state["requests"] if used == method and used_path == path)

    def body(self, method, path):
        """Der Körper des (einzigen) Aufrufs mit genau diesem Pfad."""
        bodies = [json.loads(raw) for (used, used_path, raw) in self.state["requests"] if used == method and used_path == path]
        self.assertEqual(len(bodies), 1, "erwartet wird genau ein %s %s" % (method, path))
        return bodies[0]

    def image_ids(self):
        return sorted(paper["id"] for paper in self.state["papers"] if paper["kind"] == "image")

    def frame(self):
        return self.state["devices"][0]

    def add_images(self, *upload_days):
        """Legt Bilder an und gibt ihre IDs in der Reihenfolge der Argumente zurück."""
        ids = []
        for offset, uploaded in enumerate(upload_days):
            number = 10 + offset
            self.state["papers"].append(make_paper(number, uploaded=uploaded))
            ids.append(oid(number))
        return ids


class HousekeepingTest(ScriptTestCase):
    def test_deletes_the_oldest_images_down_to_the_limit(self):
        # Die Reihenfolge in der Bibliothek ist absichtlich gemischt.
        ids = self.add_images(30, 10, 50, 20, 40)  # ids[1] ist am ältesten, ids[2] am neuesten
        self.state["papers"].append(make_paper(60, kind="plugin", uploaded=0, name="Kalender"))
        self.state["papers"].append(make_paper(61, kind="playlist", uploaded=0, name="Liste"))
        self.state["papers"].append(make_slideshow(62, selected=ids[:2]))

        self.assertEqual(self.run_script("--apply", "--max-images", "2"), pp.EXIT_OK)

        # Behalten bleiben die zwei neuesten Bilder.
        self.assertEqual(self.image_ids(), sorted([ids[2], ids[4]]))
        # Diashow, Integration und Playlist werden nie gelöscht, obwohl sie älter sind.
        kept = [paper["id"] for paper in self.state["papers"] if paper["kind"] != "image"]
        self.assertEqual(kept, [oid(60), oid(61), oid(62)])
        deleted = sorted(path.rsplit("/", 1)[1] for (method, path, _) in self.state["requests"] if method == "DELETE")
        self.assertEqual(deleted, sorted([ids[1], ids[3], ids[0]]))

    def test_default_limit_is_fifty(self):
        self.add_images(*range(55))

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

        images = [paper for paper in self.state["papers"] if paper["kind"] == "image"]
        self.assertEqual(len(images), 50)
        self.assertEqual(min(paper["createdAt"] for paper in images), day(5))

    def test_dry_run_changes_nothing(self):
        self.add_images(1, 2, 3)

        self.assertEqual(self.run_script("--max-images", "1"), pp.EXIT_OK)

        self.assertEqual(len(self.image_ids()), 3)
        self.assertEqual([method for (method, _, _) in self.state["requests"] if method != "GET"], [])
        self.assertIsNone(self.frame()["paper"])

    def test_deletes_nothing_below_the_limit(self):
        self.add_images(1, 2)

        self.assertEqual(self.run_script("--apply", "--max-images", "5"), pp.EXIT_OK)

        self.assertNotIn("DELETE", [method for (method, _, _) in self.state["requests"]])

    def test_keeps_the_image_shown_on_another_frame(self):
        oldest, middle, newest = self.add_images(1, 2, 3)
        self.state["devices"].append(make_device(3, paper=oldest))

        self.assertEqual(
            self.run_script("--apply", "--max-images", "2", "--device-id", FRAME),
            pp.EXIT_OK,
        )

        self.assertEqual(self.image_ids(), sorted([oldest, newest]))

    def test_only_images_of_the_frame_when_requested(self):
        own = self.add_images(1)
        self.state["papers"].append(make_paper(20, uploaded=0, device=OTHER_FRAME))
        self.state["papers"].append(make_slideshow(62))

        self.assertEqual(self.run_script("--apply", "--only-frame-images"), pp.EXIT_OK)

        self.assertNotIn("DELETE", [method for (method, _, _) in self.state["requests"]])
        self.assertEqual(self.body("POST", "/papers/" + oid(62))["meta"]["selectedPapers"], {own[0]: True})

    def test_failed_deletion_is_reported(self):
        oldest, newest = self.add_images(1, 2)
        self.state["fail"][("DELETE", "/papers/" + oldest)] = True

        self.assertEqual(self.run_script("--apply", "--max-images", "1"), pp.EXIT_ERROR)

        self.assertEqual(self.image_ids(), sorted([oldest, newest]))


class SlideshowTest(ScriptTestCase):
    def test_existing_slideshow_is_updated_with_random_order(self):
        ids = self.add_images(1, 2, 3)
        self.state["papers"].append(make_slideshow(50, selected=[oid(99)], order="default"))
        self.frame()["paper"] = ids[0]

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

        self.assertEqual(self.count("POST", "/papers/"), 0)  # es wird keine zweite Diashow angelegt
        body = self.body("POST", "/papers/" + oid(50))
        self.assertEqual(body["kind"], "slides")
        self.assertEqual(body["deviceId"], FRAME)
        self.assertEqual(body["organization"], ORG)
        self.assertEqual(body["meta"]["selectedPapers"], {paper_id: True for paper_id in ids})
        self.assertEqual(body["meta"]["order"], "random")
        self.assertEqual(body["meta"]["currentSlide"], 0)
        self.assertEqual(self.state["prepared"], [oid(50)])
        self.assertEqual(self.frame()["paper"], oid(50))

    def test_missing_slideshow_is_created_like_the_app_does(self):
        ids = self.add_images(1, 2)
        self.frame()["paper"] = ids[1]

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

        body = self.body("POST", "/papers/")
        self.assertEqual(body["name"], "Diashow")
        self.assertEqual(body["kind"], "slides")
        self.assertEqual(body["deviceId"], FRAME)
        self.assertEqual(body["organization"], ORG)
        self.assertEqual(body["meta"]["selectedPapers"], {paper_id: True for paper_id in ids})
        self.assertEqual(body["meta"]["order"], "random")
        self.assertEqual(body["meta"]["lut"], "default")
        self.assertEqual(body["meta"]["frameKind"], "epaper")
        created = [paper for paper in self.state["papers"] if paper["kind"] == "slides"]
        self.assertEqual(len(created), 1)
        self.assertEqual(self.state["prepared"], [created[0]["id"]])
        self.assertEqual(self.frame()["paper"], created[0]["id"])

    def test_slideshow_is_reactivated_when_the_frame_shows_a_single_image(self):
        # So entsteht der Fall "der Rahmen zeigt das zuletzt hochgeladene Bild":
        # Der Inhalt der Diashow stimmt, aber der Rahmen zeigt etwas anderes.
        ids = self.add_images(1, 2)
        self.state["papers"].append(make_slideshow(50, selected=ids, order="random"))
        self.frame()["paper"] = ids[1]

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

        self.assertEqual(self.count("POST", "/papers/" + oid(50)), 1)
        self.assertEqual(self.state["prepared"], [oid(50)])
        self.assertEqual(self.frame()["paper"], oid(50))

    def test_current_and_active_slideshow_is_left_alone(self):
        ids = self.add_images(1, 2)
        self.state["papers"].append(make_slideshow(50, selected=ids, order="random"))
        self.frame()["paper"] = oid(50)

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

        self.assertNotIn("POST", [method for (method, _, _) in self.state["requests"]])

    def test_slideshow_of_another_frame_is_left_alone(self):
        self.add_images(1, 2)
        foreign = make_slideshow(50, selected=[oid(99)], device=OTHER_FRAME)
        self.state["papers"].append(foreign)

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

        self.assertEqual(foreign, make_slideshow(50, selected=[oid(99)], device=OTHER_FRAME))
        self.assertEqual(self.count("POST", "/papers/"), 1)  # eine eigene Diashow für diesen Rahmen
        self.assertNotEqual(self.frame()["paper"], oid(50))

    def test_uses_the_configured_slideshow_name(self):
        self.add_images(1, 2)
        self.state["papers"].append(make_slideshow(50, selected=[oid(99)], name="Fotos"))

        self.assertEqual(self.run_script("--apply", "--slideshow-name", "Fotos"), pp.EXIT_OK)

        self.assertEqual(self.count("POST", "/papers/" + oid(50)), 1)
        self.assertEqual(self.count("POST", "/papers/"), 0)

    def test_skipped_upload_is_not_an_error(self):
        self.add_images(1)
        self.state["skipped"] = True

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

        self.assertEqual(len(self.state["prepared"]), 1)

    def test_answer_without_prepared_image_is_an_error(self):
        self.add_images(1)
        self.state["push_result"] = {"message": "Paper is missing selectedPapers"}

        self.assertEqual(self.run_script("--apply"), pp.EXIT_ERROR)


class SetupTest(ScriptTestCase):
    def test_organizations_are_requested_without_query_parameters(self):
        # Regression: Mit Parametern antwortete die echte API mit HTTP 400.
        self.add_images(1)

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

        self.assertEqual(self.state["full_paths"][0], "/v1/organizations/")

    def test_organizations_as_plain_list_are_accepted_too(self):
        self.state["organizations_shape"] = "list"
        self.add_images(1)

        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

    def test_unexpected_answer_is_shown_in_the_error(self):
        self.state["organizations_shape"] = "weird"

        with mock.patch.object(pp.LOG, "disabled", False), self.assertLogs(
            pp.LOG, level="ERROR"
        ) as captured:
            exit_code = self.run_script("--apply")

        self.assertEqual(exit_code, pp.EXIT_ERROR)
        self.assertIn("GET /organizations/: unerwartete Antwort der API", captured.output[0])
        self.assertIn('"items"', captured.output[0])
    def test_several_frames_need_a_device_id(self):
        self.add_images(1)
        self.state["devices"].append(make_device(3))

        self.assertEqual(self.run_script("--apply"), pp.EXIT_ERROR)
        self.assertNotIn("POST", [method for (method, _, _) in self.state["requests"]])

        self.assertEqual(self.run_script("--apply", "--device-id", oid(3)), pp.EXIT_OK)
        self.assertEqual(self.state["devices"][1]["paper"], self.state["prepared"][0])

    def test_wrong_api_key_stops_before_any_change(self):
        self.state["api_key"] = "b" * 64
        self.add_images(1, 2)

        self.assertEqual(self.run_script("--apply"), pp.EXIT_ERROR)

        self.assertEqual([method for (method, _, _) in self.state["requests"]], ["GET"])

    def test_library_without_images_is_an_error(self):
        self.state["papers"].append(make_paper(10, kind="plugin", uploaded=1, name="Kalender"))

        self.assertEqual(self.run_script("--apply"), pp.EXIT_ERROR)

        self.assertNotIn("POST", [method for (method, _, _) in self.state["requests"]])

    def test_empty_library_is_nothing_to_do(self):
        self.assertEqual(self.run_script("--apply"), pp.EXIT_OK)

    def test_reads_all_pages(self):
        self.add_images(*range(5))

        with mock.patch.object(pp, "PAGE_SIZE", 2):
            self.assertEqual(self.run_script("--apply", "--max-images", "4"), pp.EXIT_OK)

        self.assertEqual(len(self.image_ids()), 4)
        self.assertEqual(self.count("GET", "/papers/"), 3)  # fünf Einträge auf drei Seiten

    def test_values_come_from_the_config_file(self):
        self.add_images(1, 2)
        config = os.path.join(tempfile.mkdtemp(), "slideshow.conf")
        with open(config, "w", encoding="utf-8") as handle:
            handle.write(
                "[paperlesspaper]\n"
                "api_key = %s\n"
                "max_images = 1\n"
                "slideshow_name = Urlaub\n" % API_KEY
            )

        with mock.patch.dict(os.environ):  # ohne den API-Key aus der Umgebung
            del os.environ[pp.API_KEY_ENV]
            exit_code = pp.main(["--config", config, "--base-url", self.base_url, "--apply"])

        self.assertEqual(exit_code, pp.EXIT_OK)
        self.assertEqual(len(self.image_ids()), 1)
        self.assertEqual(self.body("POST", "/papers/")["name"], "Urlaub")

    def test_invalid_id_is_a_usage_error(self):
        self.assertEqual(self.run_script("--device-id", "keine-id"), pp.EXIT_USAGE)

        self.assertEqual(self.state["requests"], [])


if __name__ == "__main__":
    unittest.main()
