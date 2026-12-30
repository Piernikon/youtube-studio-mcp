"""Cienki klient HTTP (stdlib `http.client.HTTPSConnection`) dla YouTube Data API v3 i Analytics API v2.

Bezpieczeństwo:
- wyłącznie protokół HTTPS i allowlista hostów Google (`DOZWOLONE_HOSTY`),
- jawna weryfikacja certyfikatu TLS (`/etc/ssl/cert.pem` dla Python.org na macOS),
- brak podążania za przekierowaniami na obce hosty,
- integracja z trwałym licznikiem quoty (`LicznikQuoty`),
- oddzielny cache `channel_id` dla Analytics API (`ids=channel==<UC...>`, nigdy `channel==MINE`).
"""
from __future__ import annotations

import http.client
import json
import os
import pathlib
import ssl
import urllib.parse
from typing import Any

import auth_store
import bezpieczenstwo as bezp
import quota

DATA_API = "https://www.googleapis.com/youtube/v3"
UPLOAD_API = "https://www.googleapis.com/upload/youtube/v3"
ANALYTICS_API = "https://youtubeanalytics.googleapis.com/v2"
ROZMIAR_CHUNKA_UPLOADU = 8 * 1024 * 1024  # 8 MiB (wielokrotność 256 KiB)


def kontekst_ssl() -> ssl.SSLContext:
    """Zapewnia systemowy bundle CA na macOS (Python z python.org)."""
    for c in (os.environ.get("SSL_CERT_FILE"), "/etc/ssl/cert.pem"):
        if c and os.path.exists(c):
            return ssl.create_default_context(cafile=c)
    return ssl.create_default_context()


def _surowe_https(
    metoda: str,
    url: str,
    dane: bytes | None = None,
    naglowki: dict[str, str] | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, str], bytes]:
    host, sciezka = bezp.waliduj_url_google(url)
    conn = http.client.HTTPSConnection(host, 443, timeout=timeout, context=kontekst_ssl())
    try:
        conn.request(metoda, sciezka, body=dane, headers=naglowki or {})
        resp = conn.getresponse()
        tresc = resp.read()
        odp_nag = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, odp_nag, tresc
    except (OSError, http.client.HTTPException, ssl.SSLError) as e:
        raise bezp.BladAPI(f"Błąd połączenia HTTPS z {host}: {type(e).__name__}") from None
    finally:
        conn.close()


def _domyslne_http(
    metoda: str,
    url: str,
    dane: Any = None,
    naglowki: dict[str, str] | None = None,
) -> Any:
    cialo: bytes | None
    if dane is None:
        cialo = None
    elif isinstance(dane, bytes):
        cialo = dane
    else:
        cialo = json.dumps(dane, ensure_ascii=False).encode("utf-8")
    status, _, tresc = _surowe_https(metoda, url, cialo, naglowki)
    if status >= 400:
        fragment = bezp.sanityzuj_tekst(tresc.decode("utf-8", "replace"))[:500]
        raise bezp.BladAPI(f"HTTP {status} z {url.split('?')[0]}: {fragment}")
    if not tresc:
        return {}
    try:
        return json.loads(tresc.decode("utf-8"))
    except json.JSONDecodeError:
        return {"_surowe": tresc.decode("utf-8", "replace")}


# Punkty wstrzykiwania dla testów jednostkowych bez sieci.
HTTP = _domyslne_http
SUROWE_HTTP = _surowe_https
MAGAZYN = auth_store.MagazynTokenow()
QUOTA = quota.LicznikQuoty()
_CHANNEL_ID_CACHE: dict[str, str] = {}


def wyczysc_cache_kanalow() -> None:
    _CHANNEL_ID_CACHE.clear()


def _naglowki_auth(kanal: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    tok = MAGAZYN.odswiez_token(kanal, HTTP)
    nag = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
    if extra:
        nag.update(extra)
    return nag


def wywolaj_json(
    kanal: str,
    operacja: str,
    metoda: str,
    baza_url: str,
    sciezka: str,
    params: dict[str, Any] | None = None,
    cialo: dict[str, Any] | None = None,
) -> Any:
    k = bezp.waliduj_kanal(kanal)
    QUOTA.zuzyj(operacja, k)
    url = f"{baza_url}/{sciezka}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    extra = {"Content-Type": "application/json"} if cialo is not None else None
    return HTTP(metoda, url, cialo, _naglowki_auth(k, extra))


def wywolaj_surowe(
    kanal: str,
    operacja: str,
    metoda: str,
    url: str,
    dane: bytes | None = None,
    extra_naglowki: dict[str, str] | None = None,
    timeout: int = 60,
) -> tuple[int, dict[str, str], bytes]:
    k = bezp.waliduj_kanal(kanal)
    QUOTA.zuzyj(operacja, k)
    status, nag, tresc = SUROWE_HTTP(metoda, url, dane, _naglowki_auth(k, extra_naglowki), timeout=timeout)
    if status >= 400:
        fragment = bezp.sanityzuj_tekst(tresc.decode("utf-8", "replace"))[:500]
        raise bezp.BladAPI(f"HTTP {status} z {url.split('?')[0]}: {fragment}")
    return status, nag, tresc


def upload_resumable(
    kanal: str,
    operacja: str,
    sciezka_endpointu: str,
    params: dict[str, Any],
    metadane: dict[str, Any],
    sciezka_pliku: pathlib.Path,
    mime_type: str,
    rozmiar_pliku: int,
    metoda_start: str = "POST",
) -> dict[str, Any]:
    """Dwuetapowy resumable upload Google (wideo lub napisy) z walidacją hosta `Location`."""
    if metoda_start not in ("POST", "PUT"):
        raise bezp.BladWalidacji("Niedozwolona metoda startu uploadu (oczekiwano POST lub PUT).")
    k = bezp.waliduj_kanal(kanal)
    # Krok 1: sesja uploadu (zużywa pojedynczą jednostkę z właściwego kubełka).
    url_start = f"{UPLOAD_API}/{sciezka_endpointu}?" + urllib.parse.urlencode(params)
    cialo_meta = json.dumps(metadane, ensure_ascii=False).encode("utf-8")
    nag_start = _naglowki_auth(
        k,
        {
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Type": mime_type,
            "X-Upload-Content-Length": str(rozmiar_pliku),
        },
    )
    QUOTA.zuzyj(operacja, k)
    status, odp_nag, tresc = SUROWE_HTTP(metoda_start, url_start, cialo_meta, nag_start, timeout=60)
    if status not in (200, 201):
        fragment = bezp.sanityzuj_tekst(tresc.decode("utf-8", "replace"))[:500]
        raise bezp.BladAPI(f"Nie udało się rozpocząć sesji uploadu (HTTP {status}): {fragment}")
    location = odp_nag.get("location", "")
    bezp.waliduj_url_google(location)  # Ochrona przed przekierowaniem na obcy host

    # Krok 2: strumieniowa wysyłka bajtów w kawałkach (wielokrotność 256 KiB).
    fd = os.open(str(sciezka_pliku), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    offset = 0
    with os.fdopen(fd, "rb") as f:
        while offset < rozmiar_pliku:
            chunk = f.read(ROZMIAR_CHUNKA_UPLOADU)
            if not chunk:
                break
            koniec = offset + len(chunk) - 1
            nag_put = _naglowki_auth(
                k,
                {
                    "Content-Type": mime_type,
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{koniec}/{rozmiar_pliku}",
                },
            )
            st_put, _, body_put = SUROWE_HTTP("PUT", location, chunk, nag_put, timeout=300)
            offset += len(chunk)
            if st_put in (200, 201):
                try:
                    return json.loads(body_put.decode("utf-8"))
                except json.JSONDecodeError:
                    return {"id": None, "_status": st_put}
            if st_put != 308:
                fragment = bezp.sanityzuj_tekst(body_put.decode("utf-8", "replace"))[:500]
                raise bezp.BladAPI(f"Upload przerwany (HTTP {st_put}): {fragment}")
    raise bezp.BladAPI("Upload zakończył się bez odpowiedzi HTTP 200/201 z YouTube.")


def rozwiaz_kanal(kanal: str) -> dict[str, Any]:
    """Zwraca obiekt kanału (snippet, contentDetails, statistics) dla `osobisty` lub `modelarnia`."""
    k = bezp.waliduj_kanal(kanal)
    env_id = os.environ.get(bezp.KANALY[k]["env_channel_id"], "").strip()
    params = {"part": "snippet,contentDetails,statistics"}
    if env_id:
        params["id"] = bezp.waliduj_channel_id(env_id)
    else:
        params["mine"] = "true"
    odp = wywolaj_json(k, "channels.list", "GET", DATA_API, "channels", params)
    items = odp.get("items") or []
    if not items:
        raise bezp.BladAPI(f"Nie znaleziono kanału dla `{k}`. Sprawdź uprawnienia konta lub ustaw {bezp.KANALY[k]['env_channel_id']}.")
    kan = items[0]
    _CHANNEL_ID_CACHE[k] = kan["id"]
    return kan


def pobierz_channel_id(kanal: str) -> str:
    """Zwraca rzeczywiste ID kanału `UC...` dla Analytics API (unika pułapki `channel==MINE`)."""
    k = bezp.waliduj_kanal(kanal)
    env_id = os.environ.get(bezp.KANALY[k]["env_channel_id"], "").strip()
    if env_id:
        return bezp.waliduj_channel_id(env_id)
    if k in _CHANNEL_ID_CACHE:
        return _CHANNEL_ID_CACHE[k]
    return rozwiaz_kanal(k)["id"]


def pobierz_film_surowy(kanal: str, video_id: str) -> dict[str, Any]:
    vid = bezp.waliduj_video_id(video_id)
    odp = wywolaj_json(
        kanal,
        "videos.list",
        "GET",
        DATA_API,
        "videos",
        {"part": "snippet,status,contentDetails,statistics", "id": vid},
    )
    items = odp.get("items") or []
    if not items:
        raise bezp.BladAPI(f"Film `{vid}` nie istnieje albo konto `{kanal}` nie ma do niego dostępu.")
    return items[0]


def pobierz_playliste_surowa(kanal: str, playlist_id: str) -> dict[str, Any]:
    pid = bezp.waliduj_id_ogolne(playlist_id, "playlist_id")
    odp = wywolaj_json(
        kanal,
        "playlists.list",
        "GET",
        DATA_API,
        "playlists",
        {"part": "snippet,status,contentDetails", "id": pid},
    )
    items = odp.get("items") or []
    if not items:
        raise bezp.BladAPI(f"Playlista `{pid}` nie istnieje albo konto `{kanal}` nie ma do niej dostępu.")
    return items[0]


def zapytanie_analityki(
    kanal: str,
    metrics: str,
    data_od: str | None = None,
    data_do: str | None = None,
    dimensions: str | None = None,
    filters: str | None = None,
    sort: str | None = None,
    max_results: int | None = None,
) -> dict[str, Any]:
    """Wykonuje zapytanie YouTube Analytics API v2 z `ids=channel==<UC...>` (bez `channel==MINE`)."""
    d_od, d_do = bezp.waliduj_zakres_dat(data_od, data_do)
    channel_id = pobierz_channel_id(kanal)
    params: dict[str, Any] = {
        "ids": f"channel=={channel_id}",
        "startDate": d_od,
        "endDate": d_do,
        "metrics": metrics,
    }
    if dimensions:
        params["dimensions"] = dimensions
    if filters:
        params["filters"] = filters
    if sort:
        params["sort"] = sort
    if max_results is not None:
        params["maxResults"] = max(1, min(int(max_results), 200))
    odp = wywolaj_json(kanal, "analytics.query", "GET", ANALYTICS_API, "reports", params)
    naglowki = [h.get("name", "") for h in odp.get("columnHeaders") or []]
    wiersze = [dict(zip(naglowki, r, strict=False)) for r in odp.get("rows") or []]
    return {
        "kanal": kanal,
        "channel_id": channel_id,
        "data_od": d_od,
        "data_do": d_do,
        "kolumny": naglowki,
        "wyniki": wiersze,
        "liczba_wierszy": len(wiersze),
    }
