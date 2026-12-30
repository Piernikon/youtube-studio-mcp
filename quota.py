"""Trwały licznik dziennej quoty YouTube Data API v3 z resetem wg America/Los_Angeles (PT).

Uwzględnia model kubełków Google z 2025/2026:
- `general`: 10 000 jednostek / dzień (domyślnie dla wszystkich endpointów poza search.list i videos.insert)
- `videos_insert`: 100 wywołań / dzień w Google + bezpiecznik lokalny (domyślnie 3 / dzień)
- `search_list`: 100 wywołań / dzień w Google
"""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import pathlib
from typing import Any
from zoneinfo import ZoneInfo

import bezpieczenstwo as bezp

STREFA_PT = ZoneInfo("America/Los_Angeles")

LIMIT_GENERAL = 10_000
OSTRZEZENIE_GENERAL = 9_000
LIMIT_VIDEOS_INSERT_API = 100
LIMIT_SEARCH_LIST_API = 100
DOMYSLNY_MAX_UPLOAD_DZIENNIE = 3

KOSZTY_GENERAL: dict[str, int] = {
    "channels.list": 1,
    "playlistItems.list": 1,
    "playlists.list": 1,
    "videoCategories.list": 1,
    "videos.list": 1,
    "commentThreads.list": 1,
    "comments.list": 1,
    "videos.update": 50,
    "thumbnails.set": 50,
    "playlists.insert": 50,
    "playlists.update": 50,
    "playlistItems.insert": 50,
    "playlistItems.update": 50,
    "commentThreads.insert": 50,
    "comments.insert": 50,
    "captions.list": 50,
    "captions.download": 200,
    "captions.insert": 400,
    "captions.update": 450,
    "analytics.query": 0,
}


def dzis_pt() -> str:
    return datetime.datetime.now(STREFA_PT).date().isoformat()


def max_upload_dziennie() -> int:
    raw = os.environ.get("YOUTUBE_MCP_MAX_UPLOAD_DZIENNIE")
    if not raw:
        return DOMYSLNY_MAX_UPLOAD_DZIENNIE
    try:
        v = int(raw)
    except ValueError:
        return DOMYSLNY_MAX_UPLOAD_DZIENNIE
    return max(1, min(v, LIMIT_VIDEOS_INSERT_API))


def sciezka_pliku_quoty() -> pathlib.Path:
    env = os.environ.get("YOUTUBE_MCP_QUOTA_FILE")
    if env:
        return pathlib.Path(env).expanduser()
    return bezp.sciezka_stanu_katalog() / "quota.json"


def _pusty_stan(dzien: str) -> dict[str, Any]:
    return {
        "data_pt": dzien,
        "general_used": 0,
        "videos_insert_used": 0,
        "search_list_used": 0,
        "operacje_per_kanal": {"osobisty": 0, "modelarnia": 0},
        "ostatnie_operacje": [],
    }


def _kategoria_i_koszt(operacja: str) -> tuple[str, int]:
    if operacja == "videos.insert":
        return "videos_insert", 1
    if operacja == "search.list":
        return "search_list", 1
    return "general", KOSZTY_GENERAL.get(operacja, 1)


def _wczytaj_pod_blokada(sciezka: pathlib.Path, dzien: str) -> dict[str, Any]:
    if not sciezka.exists():
        return _pusty_stan(dzien)
    try:
        dane = json.loads(sciezka.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return _pusty_stan(dzien)
    if not isinstance(dane, dict) or dane.get("data_pt") != dzien:
        return _pusty_stan(dzien)
    dane.setdefault("general_used", 0)
    dane.setdefault("videos_insert_used", 0)
    dane.setdefault("search_list_used", 0)
    dane.setdefault("operacje_per_kanal", {"osobisty": 0, "modelarnia": 0})
    dane.setdefault("ostatnie_operacje", [])
    return dane


class LicznikQuoty:
    """Atomowy, trwały licznik dziennej quoty na dysku (`0600` + `fcntl.flock`)."""

    def __init__(self, sciezka: pathlib.Path | None = None):
        self._sciezka = sciezka

    @property
    def sciezka(self) -> pathlib.Path:
        return self._sciezka or sciezka_pliku_quoty()

    def _lock_path(self) -> pathlib.Path:
        return self.sciezka.with_suffix(".lock")

    def sprawdz(self, operacja: str, liczba: int = 1) -> dict[str, Any]:
        """Sprawdza bez zużycia, czy operacja mieści się w dziennym limicie."""
        kubelek, jednostka = _kategoria_i_koszt(operacja)
        koszt = jednostka * max(1, int(liczba))
        stan = self.stan_surowy()
        limit_upload = max_upload_dziennie()
        if kubelek == "videos_insert":
            po = stan["videos_insert_used"] + koszt
            if po > limit_upload:
                raise bezp.BladQuoty(
                    f"Przekroczono dzienny bezpiecznik uploadów ({stan['videos_insert_used']}/{limit_upload}, "
                    f"limit API Google: {LIMIT_VIDEOS_INSERT_API}/dzień PT)."
                )
        elif kubelek == "search_list":
            po = stan["search_list_used"] + koszt
            if po > LIMIT_SEARCH_LIST_API:
                raise bezp.BladQuoty(
                    f"Przekroczono dzienny kubełek search.list ({stan['search_list_used']}/{LIMIT_SEARCH_LIST_API} PT)."
                )
        else:
            po = stan["general_used"] + koszt
            if po > LIMIT_GENERAL:
                raise bezp.BladQuoty(
                    f"Przekroczono dzienny limit quoty general ({stan['general_used']}/{LIMIT_GENERAL} PT)."
                )
        return {"kubelek": kubelek, "koszt": koszt, "po_operacji": po}

    def zuzyj(self, operacja: str, kanal: str, liczba: int = 1) -> dict[str, Any]:
        """Rezerwuje i zapisuje zużycie quoty atomowo."""
        dzien = dzis_pt()
        kubelek, jednostka = _kategoria_i_koszt(operacja)
        koszt = jednostka * max(1, int(liczba))
        self.sciezka.parent.mkdir(parents=True, exist_ok=True)
        lock_file = self._lock_path()
        fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            with os.fdopen(fd, "r+") as lf:
                fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
                stan = _wczytaj_pod_blokada(self.sciezka, dzien)
                limit_upload = max_upload_dziennie()
                if kubelek == "videos_insert":
                    if stan["videos_insert_used"] + koszt > limit_upload:
                        raise bezp.BladQuoty(
                            f"Przekroczono dzienny bezpiecznik uploadów ({stan['videos_insert_used']}/{limit_upload} PT)."
                        )
                    stan["videos_insert_used"] += koszt
                elif kubelek == "search_list":
                    if stan["search_list_used"] + koszt > LIMIT_SEARCH_LIST_API:
                        raise bezp.BladQuoty(
                            f"Przekroczono dzienny kubełek search.list ({stan['search_list_used']}/{LIMIT_SEARCH_LIST_API} PT)."
                        )
                    stan["search_list_used"] += koszt
                else:
                    if stan["general_used"] + koszt > LIMIT_GENERAL:
                        raise bezp.BladQuoty(
                            f"Przekroczono dzienny limit quoty general ({stan['general_used']}/{LIMIT_GENERAL} PT)."
                        )
                    stan["general_used"] += koszt
                per = stan["operacje_per_kanal"]
                per[kanal] = per.get(kanal, 0) + koszt
                hist = stan["ostatnie_operacje"]
                hist.append({
                    "czas_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M:%S"),
                    "kanal": kanal,
                    "operacja": operacja,
                    "kubelek": kubelek,
                    "koszt": koszt,
                })
                stan["ostatnie_operacje"] = hist[-25:]
                bezp.zapisz_plik_prywatny(self.sciezka, json.dumps(stan, ensure_ascii=False, indent=2) + "\n")
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        except BaseException:
            raise
        return self._formatuj(stan)

    def stan_surowy(self) -> dict[str, Any]:
        return _wczytaj_pod_blokada(self.sciezka, dzis_pt())

    def _formatuj(self, stan: dict[str, Any]) -> dict[str, Any]:
        limit_upload = max_upload_dziennie()
        ostrzezenia: list[str] = []
        if stan["general_used"] >= OSTRZEZENIE_GENERAL:
            ostrzezenia.append("Zużycie puli general przekroczyło 90% dziennego limitu PT.")
        if stan["videos_insert_used"] >= limit_upload:
            ostrzezenia.append("Osiągnięto dzienny bezpiecznik uploadów.")
        return {
            "data_pt": stan["data_pt"],
            "reset": "00:00 America/Los_Angeles (PT)",
            "plik_stanu_istnieje": self.sciezka.is_file(),
            "general": {
                "zuzyto": stan["general_used"],
                "pozostalo": max(0, LIMIT_GENERAL - stan["general_used"]),
                "limit": LIMIT_GENERAL,
            },
            "videos_insert": {
                "zuzyto": stan["videos_insert_used"],
                "pozostalo_bezpiecznik": max(0, limit_upload - stan["videos_insert_used"]),
                "bezpiecznik_dzienny": limit_upload,
                "limit_api_google": LIMIT_VIDEOS_INSERT_API,
            },
            "search_list": {
                "zuzyto": stan["search_list_used"],
                "pozostalo": max(0, LIMIT_SEARCH_LIST_API - stan["search_list_used"]),
                "limit": LIMIT_SEARCH_LIST_API,
            },
            "zuzycie_per_kanal": stan.get("operacje_per_kanal", {}),
            "ostrzezenia": ostrzezenia,
        }

    def status(self, kanal: str = "oba") -> dict[str, Any]:
        dane = self._formatuj(self.stan_surowy())
        if kanal in ("osobisty", "modelarnia"):
            dane["wybrany_kanal"] = kanal
            dane["zuzycie_wybranego_kanalu"] = dane["zuzycie_per_kanal"].get(kanal, 0)
        return dane
