#!/usr/bin/env python3
"""Diashow eines paperlesspaper-Rahmens aktuell halten.

Das Skript arbeitet über die paperlesspaper-API mit der Bibliothek des
Accounts und führt drei Schritte aus:

1. Housekeeping: Liegen mehr Bilder in der Bibliothek als erlaubt
   (``max_images``, Standard 50), werden die ältesten Bilder gelöscht, bis das
   Limit erreicht ist.
2. Die Diashow mit dem konfigurierten Namen wird auf genau diese Bilder
   gesetzt, in zufälliger Reihenfolge. Fehlt sie, wird sie angelegt.
3. Die Diashow wird dem Rahmen als aktuelles Bild zugewiesen, und der Server
   bereitet ein Bild der Diashow für den nächsten Aufwachvorgang vor.

Ohne ``--apply`` ist das ein Probelauf, der nichts verändert.

Das Skript braucht nur die Python-Standardbibliothek.
"""

from __future__ import annotations

import argparse
import configparser
import http.client
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

LOG = logging.getLogger("paperlesspaper_slideshow")

API_KEY_ENV = "PAPERLESSPAPER_API_KEY"
CONFIG_SECTION = "paperlesspaper"
DEFAULT_BASE_URL = "https://api.paperlesspaper.de/v1"
DEFAULT_CONFIG_FILE = os.path.expanduser(
    "~/.config/paperlesspaper-slideshow.conf"
)
DEFAULT_MAX_IMAGES = 50
DEFAULT_SLIDESHOW_NAME = "Diashow"

# Bezeichner, die die paperlesspaper-API für die Arten von Bibliothekseinträgen
# verwendet.
IMAGE_KIND = "image"
SLIDESHOW_KIND = "slides"
# Wert für "zufällige Reihenfolge", so wie ihn die paperlesspaper-App setzt.
SLIDE_ORDER = "random"

PAGE_SIZE = 100
MAX_PAGES = 1000
OBJECT_ID = re.compile(r"^[0-9a-fA-F]{24}$")
API_KEY_LENGTH = 64

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2


class UsageError(Exception):
    """Der Aufruf oder die Konfiguration ist fehlerhaft, es wurde nichts gestartet."""


class ApiError(Exception):
    """Die API hat einen Fehler gemeldet oder unerwartet geantwortet."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# API-Zugriff
# ---------------------------------------------------------------------------


def _decode(payload: bytes) -> Any:
    if not payload:
        return None
    try:
        return json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as error:
        raise ApiError(
            f"Die API hat keine gültige JSON-Antwort gesendet ({error})"
        ) from None


def _describe_error(method: str, path: str, status: int, body: bytes) -> str:
    detail = ""
    try:
        message = json.loads(body.decode("utf-8")).get("message")
        if isinstance(message, str):
            detail = f": {message}"
    except (ValueError, AttributeError, UnicodeDecodeError):
        pass
    hint = " (API-Key prüfen)" if status in (401, 403) else ""
    return f"{method} {path} fehlgeschlagen (HTTP {status}){detail}{hint}"


def _retry_delay(status: int, headers: Any, attempt: int) -> float:
    """Wartezeit vor einem wiederholten Aufruf nach einem vorübergehenden Fehler."""
    if status == 429:
        retry_after = headers.get("Retry-After") if headers is not None else None
        if retry_after and str(retry_after).isdigit():
            return min(float(retry_after), 120.0)
        return 15.0 * attempt
    return float(min(2 ** attempt, 30))


def _unexpected(label: str, data: Any) -> ApiError:
    """Fehler für eine Antwort, die nicht die erwartete Form hat.

    Der Auszug der Antwort steht in der Meldung, damit man einen geänderten
    Aufbau der API direkt erkennt.
    """
    excerpt = json.dumps(data, ensure_ascii=False, default=str)
    if len(excerpt) > 200:
        excerpt = excerpt[:200] + "…"
    return ApiError(f"{label}: unerwartete Antwort der API ({excerpt})")


class PaperlesspaperClient:
    """Kleiner Client für die paperlesspaper-API (https://api.paperlesspaper.de/v1)."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = 30.0,
        upload_timeout: float = 180.0,
        attempts: int = 4,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout = timeout
        # Der Server berechnet beim Vorbereiten erst das Bild, bevor er antwortet.
        self._upload_timeout = upload_timeout
        self._attempts = attempts

    def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
        raw_body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        timeout: Optional[float] = None,
        attempts: Optional[int] = None,
    ) -> Any:
        """Führt einen Aufruf aus und gibt die JSON-Antwort zurück.

        Vorübergehende Fehler (keine Verbindung, Zeitüberschreitung, HTTP 429
        und 5xx) werden wiederholt. Aufrufe, die sich nicht wiederholen lassen,
        laufen nur einmal.
        """
        headers = {"x-api-key": self._api_key, "Accept": "application/json"}
        data: Optional[bytes] = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif raw_body is not None:
            data = raw_body
            if content_type:
                headers["Content-Type"] = content_type
        request = urllib.request.Request(
            self._base_url + path, data=data, headers=headers, method=method
        )
        total = attempts or self._attempts
        for attempt in range(1, total + 1):
            last = attempt == total
            try:
                LOG.debug("%s %s (Versuch %d)", method, path, attempt)
                with urllib.request.urlopen(
                    request, timeout=timeout or self._timeout
                ) as response:
                    return _decode(response.read())
            except urllib.error.HTTPError as error:
                status = error.code
                body = b""
                try:
                    body = error.read()
                except OSError:
                    pass
                if not last and (status == 429 or 500 <= status < 600):
                    time.sleep(_retry_delay(status, error.headers, attempt))
                    continue
                raise ApiError(
                    _describe_error(method, path, status, body), status
                ) from None
            except (OSError, http.client.HTTPException) as error:
                if last:
                    raise ApiError(
                        f"{method} {path} fehlgeschlagen, die API ist nicht "
                        f"erreichbar ({error})"
                    ) from None
                time.sleep(_retry_delay(0, None, attempt))
        raise ApiError(f"{method} {path} fehlgeschlagen")

    @staticmethod
    def _items(data: Any, label: str) -> List[Dict[str, Any]]:
        """Die Einträge einer Liste, die einfach oder seitenweise verpackt ist."""
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            return [item for item in data["results"] if isinstance(item, dict)]
        raise _unexpected(label, data)

    def _list_all(self, path: str, params: Dict[str, str]) -> List[Dict[str, Any]]:
        """Liest eine paginierte Liste vollständig ein."""
        items: List[Dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            query = dict(params, limit=str(PAGE_SIZE), page=str(page))
            data = self._request("GET", f"{path}?{urllib.parse.urlencode(query)}")
            results = self._items(data, f"GET {path}")
            if isinstance(data, list):
                return results
            items.extend(results)
            if not results or page >= int(data.get("totalPages") or 1):
                return items
        raise ApiError(f"GET {path}: die Liste hat mehr als {MAX_PAGES} Seiten")

    def organizations(self) -> List[Dict[str, Any]]:
        # Die API lehnt Abfrageparameter bei diesem Aufruf ab (HTTP 400), deshalb
        # geht er ohne Parameter raus. Die Antwort ist seitenweise verpackt
        # (results, totalPages), obwohl die OpenAPI-Dokumentation eine einfache
        # Liste beschreibt. Beide Formen werden akzeptiert.
        return self._items(self._request("GET", "/organizations/"), "GET /organizations/")

    def devices(self, organization_id: str) -> List[Dict[str, Any]]:
        return self._list_all("/devices/", {"organization": organization_id})

    def device(self, device_id: str) -> Dict[str, Any]:
        label = f"GET /devices/{device_id}"
        data = self._request("GET", f"/devices/{device_id}")
        if not isinstance(data, dict):
            raise _unexpected(label, data)
        return data

    def papers(self, organization_id: str) -> List[Dict[str, Any]]:
        """Alle Einträge der Bibliothek einer Organisation."""
        return self._list_all("/papers/", {"organization": organization_id})

    def delete_paper(self, paper_id: str) -> None:
        self._request("DELETE", f"/papers/{paper_id}")

    def create_paper(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        # Ein wiederholtes Anlegen würde eine zweite Diashow erzeugen, deshalb
        # nur ein Versuch. Der nächste Lauf findet die Diashow wieder am Namen.
        data = self._request("POST", "/papers/", json_body=payload, attempts=1)
        if not isinstance(data, dict):
            raise _unexpected("POST /papers/", data)
        return data

    def update_paper(
        self, paper_id: str, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        label = f"POST /papers/{paper_id}"
        data = self._request("POST", f"/papers/{paper_id}", json_body=payload)
        if not isinstance(data, dict):
            raise _unexpected(label, data)
        return data

    def prepare_slide(self, paper_id: str) -> Dict[str, Any]:
        """Lässt den Server das nächste Bild einer Diashow für den Rahmen vorbereiten.

        Die paperlesspaper-App sendet dafür ein leeres multipart-Formular an
        diesen Endpunkt; das Skript macht es genauso.
        """
        label = f"POST /papers/uploadSingleImage/{paper_id}"
        boundary = "----ppSlideshow" + uuid.uuid4().hex
        body = f"--{boundary}--\r\n".encode("ascii")
        data = self._request(
            "POST",
            f"/papers/uploadSingleImage/{paper_id}",
            raw_body=body,
            content_type=f"multipart/form-data; boundary={boundary}",
            timeout=self._upload_timeout,
        )
        if not isinstance(data, dict):
            raise _unexpected(label, data)
        return data


# ---------------------------------------------------------------------------
# Einstellungen
# ---------------------------------------------------------------------------


@dataclass
class Settings:
    api_key: str
    base_url: str = DEFAULT_BASE_URL
    organization_id: Optional[str] = None
    device_id: Optional[str] = None
    max_images: int = DEFAULT_MAX_IMAGES
    slideshow_name: str = DEFAULT_SLIDESHOW_NAME
    only_frame_images: bool = False
    apply: bool = False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Hält die Diashow eines paperlesspaper-Rahmens aktuell: begrenzt die "
            "Bilder in der Bibliothek, setzt die Diashow darauf und weist sie dem "
            "Rahmen zu. Standardmäßig läuft ein Probelauf ohne Änderungen."
        )
    )
    parser.add_argument(
        "--config",
        metavar="DATEI",
        help="Konfigurationsdatei (Standard: %s, sofern vorhanden)"
        % DEFAULT_CONFIG_FILE,
    )
    parser.add_argument(
        "--base-url",
        metavar="URL",
        help="Basis-URL der API (Standard: %s)" % DEFAULT_BASE_URL,
    )
    parser.add_argument(
        "--organization-id",
        metavar="ID",
        help="ID der Organisation; nur nötig, wenn der Account mehrere hat",
    )
    parser.add_argument(
        "--device-id",
        metavar="ID",
        help="ID des Rahmens; nur nötig, wenn der Account mehrere Rahmen hat",
    )
    parser.add_argument(
        "--max-images",
        metavar="ZAHL",
        type=int,
        help="Höchstzahl an Bildern in der Bibliothek (Standard: %d)"
        % DEFAULT_MAX_IMAGES,
    )
    parser.add_argument(
        "--slideshow-name",
        metavar="NAME",
        help="Name der Diashow in der Bibliothek (Standard: „%s“)"
        % DEFAULT_SLIDESHOW_NAME,
    )
    parser.add_argument(
        "--only-frame-images",
        action="store_true",
        help="nur Bilder berücksichtigen, die diesem Rahmen zugeordnet sind",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Änderungen wirklich ausführen; ohne diese Option ist es ein Probelauf",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="alle API-Aufrufe protokollieren"
    )
    return parser


def _check_id(value: str, what: str) -> str:
    if not OBJECT_ID.match(value):
        raise UsageError(f"{what} muss eine 24-stellige ID sein, „{value}“ ist keine.")
    return value


def load_settings(args: argparse.Namespace) -> Settings:
    """Vereinbart Kommandozeile, Konfigurationsdatei und Umgebungsvariable.

    Die Kommandozeile überschreibt die Konfigurationsdatei. Den API-Key nimmt
    das Skript aus der Umgebungsvariable oder aus der Konfigurationsdatei.
    """
    config_path = args.config
    if config_path is None and os.path.exists(DEFAULT_CONFIG_FILE):
        config_path = DEFAULT_CONFIG_FILE

    config = configparser.ConfigParser()
    if config_path is not None:
        try:
            if not config.read(config_path):
                raise UsageError(
                    f"Die Konfigurationsdatei {config_path} gibt es nicht."
                )
        except configparser.Error as error:
            raise UsageError(
                f"Die Konfigurationsdatei {config_path} ist fehlerhaft: {error}"
            ) from None

    def from_config(name: str) -> Optional[str]:
        if config.has_option(CONFIG_SECTION, name):
            value = config.get(CONFIG_SECTION, name).strip()
            if value:
                return value
        return None

    api_key = os.environ.get(API_KEY_ENV, "").strip() or from_config("api_key") or ""
    if not api_key:
        raise UsageError(
            "Kein API-Key gefunden. Er gehört in die Umgebungsvariable "
            f"{API_KEY_ENV} oder als api_key in die Konfigurationsdatei."
        )
    if len(api_key) != API_KEY_LENGTH:
        LOG.warning(
            "Der API-Key ist %d Zeichen lang, erwartet hätten wir %d. "
            "Falls die API ihn ablehnt, ist er vermutlich falsch kopiert.",
            len(api_key),
            API_KEY_LENGTH,
        )

    base_url = args.base_url or from_config("base_url") or DEFAULT_BASE_URL
    if not base_url.startswith(("http://", "https://")):
        raise UsageError(
            f"Die Basis-URL {base_url} muss mit http:// oder https:// beginnen."
        )

    organization_id = args.organization_id or from_config("organization_id")
    device_id = args.device_id or from_config("device_id")

    max_images_value = args.max_images
    if max_images_value is None:
        raw_limit = from_config("max_images")
        if raw_limit is not None:
            try:
                max_images_value = int(raw_limit)
            except ValueError:
                raise UsageError(
                    f"max_images muss eine Zahl sein, „{raw_limit}“ ist keine."
                ) from None
    max_images = DEFAULT_MAX_IMAGES if max_images_value is None else max_images_value
    if max_images < 1:
        raise UsageError("max_images muss mindestens 1 sein.")

    slideshow_name = (
        args.slideshow_name or from_config("slideshow_name") or DEFAULT_SLIDESHOW_NAME
    ).strip()
    if not slideshow_name:
        raise UsageError("Der Name der Diashow darf nicht leer sein.")

    only_frame_images = bool(args.only_frame_images)
    if not only_frame_images and config.has_option(CONFIG_SECTION, "only_frame_images"):
        try:
            only_frame_images = config.getboolean(CONFIG_SECTION, "only_frame_images")
        except ValueError as error:
            raise UsageError(
                f"only_frame_images muss true oder false sein: {error}"
            ) from None

    return Settings(
        api_key=api_key,
        base_url=base_url,
        organization_id=(
            _check_id(organization_id, "Die Organisations-ID")
            if organization_id
            else None
        ),
        device_id=_check_id(device_id, "Die Rahmen-ID") if device_id else None,
        max_images=max_images,
        slideshow_name=slideshow_name,
        only_frame_images=only_frame_images,
        apply=bool(args.apply),
    )


# ---------------------------------------------------------------------------
# Hilfsfunktionen für Bibliothekseinträge und Rahmen
# ---------------------------------------------------------------------------


def entry_id(entry: Dict[str, Any]) -> str:
    return str(entry.get("id") or entry.get("_id") or "")


def is_image(entry: Dict[str, Any]) -> bool:
    return entry.get("kind") == IMAGE_KIND


def is_slideshow(entry: Dict[str, Any]) -> bool:
    return entry.get("kind") == SLIDESHOW_KIND


def describe_entry(entry: Dict[str, Any]) -> str:
    name = (entry.get("name") or "").strip()
    uploaded = str(entry.get("createdAt") or "").strip()
    when = f", hochgeladen am {uploaded[:10]}" if uploaded else ""
    if name:
        return f"„{name}“ ({entry_id(entry)}{when})"
    return f"Bild {entry_id(entry)}{when}"


def upload_key(entry: Dict[str, Any]) -> Tuple[int, str, str]:
    """Sortiert Bilder danach, wie lange sie schon in der Bibliothek sind.

    Fehlt das Hochladedatum, wird der Eintrag wie ein neues Bild behandelt.
    """
    uploaded = str(entry.get("createdAt") or "").strip()
    return (0 if uploaded else 1, uploaded, entry_id(entry))


def active_paper_id(device: Dict[str, Any]) -> Optional[str]:
    """ID des Eintrags, der gerade auf dem Rahmen eingestellt ist."""
    paper = device.get("paper")
    if isinstance(paper, dict):
        paper = paper.get("id") or paper.get("_id")
    return str(paper) if paper else None


def device_label(device: Dict[str, Any]) -> str:
    name = (device.get("name") or "").strip()
    serial = (device.get("deviceId") or "").strip()
    if name and serial:
        return f"{name} ({serial})"
    return name or serial or entry_id(device)


def counted(number: int, singular: str, plural: str) -> str:
    """„1 Bild“ oder „3 Bilder“ je nach Anzahl."""
    return f"{number} {singular if number == 1 else plural}"


def pick_organization(
    organizations: List[Dict[str, Any]], configured: Optional[str]
) -> str:
    ids = [entry_id(item) for item in organizations]
    if not ids:
        raise ApiError(
            "Der Account hat keine Organisation, auf die der API-Key Zugriff hat."
        )
    if configured is not None:
        if configured not in ids:
            raise ApiError(
                f"Die Organisation {configured} gehört nicht zu diesem Account. "
                f"Vorhanden: {', '.join(ids)}"
            )
        return configured
    if len(ids) == 1:
        return ids[0]
    names = ", ".join(
        f"{entry_id(item)} ({item.get('name') or 'ohne Namen'})" for item in organizations
    )
    raise ApiError(
        "Der Account hat mehrere Organisationen. Bitte per organization_id eine "
        f"davon festlegen: {names}"
    )


def pick_device(
    devices: List[Dict[str, Any]], configured: Optional[str], organization_id: str
) -> Dict[str, Any]:
    if not devices:
        raise ApiError(f"In der Organisation {organization_id} ist kein Rahmen registriert.")
    if configured is not None:
        for device in devices:
            if entry_id(device) == configured:
                return device
        raise ApiError(
            f"Der Rahmen {configured} wurde in der Organisation {organization_id} "
            "nicht gefunden."
        )
    if len(devices) == 1:
        return devices[0]
    listing = "; ".join(
        f"{device_label(device)} = {entry_id(device)}" for device in devices
    )
    raise ApiError(
        f"In der Organisation {organization_id} gibt es mehrere Rahmen. Bitte per "
        f"device_id einen davon festlegen: {listing}"
    )


def deletion_candidates(
    images: List[Dict[str, Any]], max_images: int, protected: Set[str]
) -> List[Dict[str, Any]]:
    """Die ältesten Bilder, die gelöscht werden müssen, um das Limit einzuhalten.

    Bilder in ``protected`` werden gerade auf einem anderen Rahmen angezeigt
    und bleiben erhalten.
    """
    surplus = max(0, len(images) - max_images)
    ordered = sorted(images, key=upload_key)
    candidates = [entry for entry in ordered if entry_id(entry) not in protected]
    return candidates[:surplus]


def find_slideshow(
    papers: List[Dict[str, Any]], name: str, device_id: str
) -> Optional[Dict[str, Any]]:
    """Die Diashow mit dem konfigurierten Namen für den Zielrahmen.

    Eine Diashow, die einem anderen Rahmen zugeordnet ist, wird nicht
    angerührt.
    """
    wanted = name.strip()
    matching: List[Dict[str, Any]] = []
    for entry in papers:
        if not is_slideshow(entry) or (entry.get("name") or "").strip() != wanted:
            continue
        owner = str(entry.get("deviceId") or "")
        if owner and owner != device_id:
            LOG.warning(
                "Diashow „%s“ (%s) gehört einem anderen Rahmen und wird nicht verändert.",
                wanted,
                entry_id(entry),
            )
            continue
        matching.append(entry)
    if len(matching) > 1:
        matching.sort(key=lambda entry: str(entry.get("updatedAt") or ""), reverse=True)
        LOG.warning(
            "Es gibt %d Diashows mit dem Namen „%s“. Verwendet wird die zuletzt "
            "aktualisierte (%s).",
            len(matching),
            wanted,
            entry_id(matching[0]),
        )
    return matching[0] if matching else None


def selected_paper_ids(slideshow: Optional[Dict[str, Any]]) -> Set[str]:
    if slideshow is None:
        return set()
    selected = (slideshow.get("meta") or {}).get("selectedPapers")
    if not isinstance(selected, dict):
        return set()
    return {str(key) for key, value in selected.items() if value}


def slideshow_payload(
    slideshow: Optional[Dict[str, Any]],
    images: List[Dict[str, Any]],
    name: str,
    device: Dict[str, Any],
    organization_id: str,
) -> Dict[str, Any]:
    """Die Daten, mit denen die Diashow angelegt oder aktualisiert wird."""
    device_id = entry_id(device)
    if slideshow is None:
        # Gleicher Aufbau wie bei einer Diashow, die die paperlesspaper-App anlegt.
        meta: Dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "lut": "default",
            "frameKind": device.get("kind"),
            "orientation": "portrait",
        }
        for entry in images:
            orientation = (entry.get("meta") or {}).get("orientation")
            if orientation in ("portrait", "landscape"):
                meta["orientation"] = orientation
                break
    else:
        meta = dict(slideshow.get("meta") or {})

    meta.update(
        {
            "deviceId": device_id,
            "selectedPapers": {entry_id(entry): True for entry in images},
            "order": SLIDE_ORDER,
            "currentSlide": 0,
        }
    )
    payload: Dict[str, Any] = {
        "kind": SLIDESHOW_KIND,
        "deviceId": device_id,
        "organization": organization_id,
        "meta": meta,
    }
    if slideshow is None:
        payload["name"] = name
    return payload


def needs_update(
    slideshow: Optional[Dict[str, Any]], images: List[Dict[str, Any]], device_id: str
) -> bool:
    """True, wenn die Diashow neu angelegt oder ihr Inhalt angepasst werden muss."""
    if slideshow is None:
        return True
    meta = slideshow.get("meta") or {}
    wanted = {entry_id(entry) for entry in images}
    return (
        selected_paper_ids(slideshow) != wanted
        or meta.get("order") != SLIDE_ORDER
        or str(slideshow.get("deviceId") or "") != device_id
    )


# ---------------------------------------------------------------------------
# Ablauf
# ---------------------------------------------------------------------------


def run(client: PaperlesspaperClient, settings: Settings) -> int:
    if not settings.apply:
        LOG.info("Probelauf: Es wird nichts verändert.")
    organization_id = pick_organization(client.organizations(), settings.organization_id)
    devices = client.devices(organization_id)
    target = pick_device(devices, settings.device_id, organization_id)
    device_id = entry_id(target)
    LOG.info("Rahmen: %s", device_label(target))

    papers = client.papers(organization_id)
    if not papers:
        LOG.warning("Die Bibliothek ist leer. Es gibt nichts zu tun.")
        return EXIT_OK

    images = [
        entry
        for entry in papers
        if is_image(entry)
        and (
            not settings.only_frame_images
            or str(entry.get("deviceId") or "") == device_id
        )
    ]
    if not images:
        raise ApiError(
            f"Die Bibliothek enthält {len(papers)} Einträge, aber keine Bilder. "
            "Die API antwortet anders als erwartet; es wurde nichts verändert."
        )
    image_count = len([entry for entry in papers if is_image(entry)])
    LOG.info(
        "Bibliothek: %s, %s (Limit: %d Bilder)",
        counted(len(images), "Bild", "Bilder"),
        counted(len(papers) - image_count, "sonstiger Eintrag", "sonstige Einträge"),
        settings.max_images,
    )

    # Bilder, die gerade auf einem anderen Rahmen angezeigt werden, bleiben erhalten.
    protected: Set[str] = set()
    for device in devices:
        active = active_paper_id(device)
        if active and entry_id(device) != device_id:
            protected.add(active)

    candidates = deletion_candidates(images, settings.max_images, protected)
    removed: Set[str] = set()
    failed = 0
    for entry in candidates:
        if not settings.apply:
            LOG.info("Würde gelöscht: %s", describe_entry(entry))
            removed.add(entry_id(entry))
            continue
        try:
            client.delete_paper(entry_id(entry))
        except ApiError as error:
            # Die API meldet ein nicht mehr vorhandenes Bild mit 403 oder 404.
            if error.status in (403, 404):
                LOG.info("%s war bereits gelöscht.", describe_entry(entry))
                removed.add(entry_id(entry))
            else:
                LOG.error("%s konnte nicht gelöscht werden: %s", describe_entry(entry), error)
                failed += 1
            continue
        LOG.info("Gelöscht: %s", describe_entry(entry))
        removed.add(entry_id(entry))
    if candidates:
        LOG.info(
            "Housekeeping: %s %s.",
            counted(len(candidates), "altes Bild", "alte Bilder"),
            "gelöscht" if settings.apply else "zum Löschen vorgesehen",
        )
    kept = len(images) - settings.max_images - len(candidates)
    if kept > 0:
        if kept == 1:
            LOG.warning(
                "Ein altes Bild bleibt erhalten, weil es auf einem anderen Rahmen "
                "angezeigt wird. Das Limit von %d wird deshalb überschritten.",
                settings.max_images,
            )
        else:
            LOG.warning(
                "%d alte Bilder bleiben erhalten, weil sie auf einem anderen Rahmen "
                "angezeigt werden. Das Limit von %d wird deshalb überschritten.",
                kept,
                settings.max_images,
            )

    remaining = [entry for entry in images if entry_id(entry) not in removed]
    slideshow = find_slideshow(papers, settings.slideshow_name, device_id)
    update = needs_update(slideshow, remaining, device_id)
    was_active = slideshow is not None and active_paper_id(target) == entry_id(slideshow)

    if not update and was_active:
        LOG.info(
            "Die Diashow „%s“ ist aktuell und auf dem Rahmen aktiv. "
            "Der Server wechselt die Bilder von selbst.",
            settings.slideshow_name,
        )
        return EXIT_ERROR if failed else EXIT_OK

    if not settings.apply:
        if slideshow is None:
            LOG.info(
                "Würde angelegt: Diashow „%s“ mit %s.",
                settings.slideshow_name,
                counted(len(remaining), "Bild", "Bilder"),
            )
        else:
            LOG.info(
                "Würde aktualisiert: Diashow „%s“ auf %s, Reihenfolge zufällig.",
                settings.slideshow_name,
                counted(len(remaining), "Bild", "Bilder"),
            )
        LOG.info(
            "Würde zugewiesen: Die Diashow wird dem Rahmen als aktuelles Bild "
            "zugewiesen, und der Server bereitet ein Bild für den nächsten "
            "Aufwachvorgang vor."
        )
        LOG.info("Probelauf beendet, es wurde nichts verändert.")
        return EXIT_OK

    payload = slideshow_payload(slideshow, remaining, settings.slideshow_name, target, organization_id)
    if slideshow is None:
        slideshow = client.create_paper(payload)
        LOG.info(
            "Diashow „%s“ mit %s angelegt.",
            settings.slideshow_name,
            counted(len(remaining), "Bild", "Bilder"),
        )
    else:
        slideshow = client.update_paper(entry_id(slideshow), payload)
        LOG.info(
            "Diashow „%s“ auf %s gesetzt, Reihenfolge zufällig.",
            settings.slideshow_name,
            counted(len(remaining), "Bild", "Bilder"),
        )
    slideshow_id = entry_id(slideshow)

    result = client.prepare_slide(slideshow_id)
    upload = result.get("uploadSingleImageFromAny")
    if not isinstance(upload, dict):
        raise ApiError(
            "Der Server hat kein Bild der Diashow vorbereitet. Antwort: %s"
            % json.dumps(result, ensure_ascii=False)[:200]
        )
    if upload.get("skippedUpload"):
        LOG.info("Das gewählte Bild wird bereits auf dem Rahmen angezeigt.")
    else:
        LOG.info("Ein Bild der Diashow ist für den nächsten Aufwachvorgang des Rahmens vorbereitet.")

    active = active_paper_id(client.device(device_id))
    if active != slideshow_id:
        raise ApiError(
            "Die Diashow ist auf dem Rahmen nicht aktiv (eingestellt ist %s)."
            % (active or "kein Bild")
        )
    LOG.info("Die Diashow ist auf dem Rahmen aktiv.")
    return EXIT_ERROR if failed else EXIT_OK


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stderr,
    )
    try:
        settings = load_settings(args)
    except UsageError as error:
        LOG.error("%s", error)
        return EXIT_USAGE
    client = PaperlesspaperClient(settings.base_url, settings.api_key)
    try:
        return run(client, settings)
    except ApiError as error:
        LOG.error("%s", error)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
