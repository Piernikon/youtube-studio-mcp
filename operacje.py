"""Operacje domenowe `youtube-studio-mcp`: odczyt, analityka, health i zapisy za twardą bramką.

Niezmienniki:
- Brak `videos.delete`, `comments.delete`, `playlists.delete`, `captions.delete`.
- Obowiązkowy `kanal` (`osobisty` | `modelarnia`) w każdej operacji na danych.
- Każdy zapis wymaga `YOUTUBE_MCP_ZAPIS=1`; domyślnie `dry_run=True`; wykonanie wymaga `potwierdzam=True`
  (i zgodnego `cel_id` przy modyfikacji istniejącego zasobu), kopii przed zmianą w `_archive/` i odczytu po zmianie.
- Wszystkie treści zewnętrzne z YouTube oznaczone są jako `UNTRUSTED_CONTENT`.
"""
from __future__ import annotations

import datetime
import json
import os
import pathlib
import re
from typing import Any

import bezpieczenstwo as bezp
import yt_api

POLA_SNIPPET_TYLKO_ODCZYT = frozenset({
    "publishedAt", "channelId", "thumbnails", "liveBroadcastContent", "localized", "channelTitle",
})
ARCHIWUM_BAZA = pathlib.Path(__file__).resolve().parent / "_archive"


def katalog_archiwum(kanal: str) -> pathlib.Path:
    env = os.environ.get("YOUTUBE_MCP_ARCHIWUM")
    if env:
        return pathlib.Path(env).expanduser() / kanal
    return ARCHIWUM_BAZA / f"{datetime.date.today().isoformat()}-youtube-studio" / kanal


def zapisz_kopie_przed(kanal: str, prefiks: str, obiekt_id: str, dane: dict[str, Any]) -> str:
    kat = katalog_archiwum(kanal)
    kat.mkdir(parents=True, exist_ok=True)
    stempel = datetime.datetime.now(datetime.timezone.utc).strftime("%H%M%S-%f")
    bezp_id = obiekt_id.replace("/", "_")[:48]
    sciezka = kat / f"{prefiks}-{bezp_id}-{stempel}-przed.json"
    with open(sciezka, "x", encoding="utf-8") as f:
        json.dump(dane, f, ensure_ascii=False, indent=2)
    return str(sciezka)


def zbuduj_diff(przed: dict[str, Any], po: dict[str, Any]) -> dict[str, dict[str, Any]]:
    roznice: dict[str, dict[str, Any]] = {}
    wszystkie_klucze = sorted(set(przed) | set(po))
    for k in wszystkie_klucze:
        if przed.get(k) != po.get(k):
            roznice[k] = {"przed": przed.get(k), "po": po.get(k)}
    return roznice


def zbuduj_snippet_aktualizacji(pelny: dict[str, Any], zmiany: dict[str, Any]) -> dict[str, Any]:
    nowy = {k: v for k, v in pelny.items() if k not in POLA_SNIPPET_TYLKO_ODCZYT}
    nowy.update(zmiany)
    for wymagane in ("title", "categoryId"):
        if not nowy.get(wymagane):
            raise bezp.BladAPI(f"Snippet bez wymaganego pola `{wymagane}` - zapis przerwany.")
    return nowy


# --- Diagnostyka i /health ---

def youtube_health(kanal: str = "oba", sprawdz_token: bool = False) -> dict[str, Any]:
    """Realny check zdrowia: sprawdza odczyt Keychain, pokrycie scope'ów i plik licznika quoty."""
    k = bezp.waliduj_kanal(kanal, pozwol_oba=True)
    kanaly = ("osobisty", "modelarnia") if k == "oba" else (k,)
    statusy_kanalow = [
        yt_api.MAGAZYN.status_kanalu(kan, http_fn=yt_api.HTTP, sprawdz_token=bool(sprawdz_token))
        for kan in kanaly
    ]
    quota_sciezka = yt_api.QUOTA.sciezka
    stan_quoty_ok = True
    try:
        stan_quoty = yt_api.QUOTA.status(k)
        sprawdzany = quota_sciezka.parent
        while not sprawdzany.exists() and sprawdzany != sprawdzany.parent:
            sprawdzany = sprawdzany.parent
        katalog_quoty_zapisywalny = os.access(sprawdzany, os.W_OK)
    except OSError:
        stan_quoty_ok = False
        stan_quoty = {}
        katalog_quoty_zapisywalny = False

    wszystkie_keychain_ok = all(s["keychain_ok"] and s["zakresy_ok"] for s in statusy_kanalow)
    tokeny_ok = True if not sprawdz_token else all(s["token_zweryfikowany"] for s in statusy_kanalow)
    ogolny_status = "ok" if (wszystkie_keychain_ok and tokeny_ok and stan_quoty_ok) else "degraded"
    return {
        "endpoint": "/health",
        "status": ogolny_status,
        "zapis_wlaczony": os.environ.get("YOUTUBE_MCP_ZAPIS") == "1",
        "kanaly": statusy_kanalow,
        "quota_plik_istnieje": quota_sciezka.is_file(),
        "quota_katalog_zapisywalny": katalog_quoty_zapisywalny,
        "quota": stan_quoty,
    }


def youtube_quota_status(kanal: str = "oba") -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal, pozwol_oba=True)
    return yt_api.QUOTA.status(k)


# --- Odczyt Data API v3 ---

def youtube_info_kanalu(kanal: str) -> dict[str, Any]:
    kan = yt_api.rozwiaz_kanal(kanal)
    sn = kan.get("snippet", {})
    stat = kan.get("statistics", {})
    uploads = kan.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads")
    return bezp.oznacz_untrusted({
        "kanal": kanal,
        "channel_id": kan["id"],
        "tytul": sn.get("title"),
        "opis": sn.get("description", ""),
        "custom_url": sn.get("customUrl"),
        "kraj": sn.get("country"),
        "uploads_playlist_id": uploads,
        "statystyki": {
            "subskrybenci": stat.get("subscriberCount"),
            "wyswietlenia": stat.get("viewCount"),
            "liczba_filmow": stat.get("videoCount"),
        },
    })


def youtube_lista_filmow(kanal: str, limit: int = 25, strona: str | None = None) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    kan = yt_api.rozwiaz_kanal(k)
    uploads = kan["contentDetails"]["relatedPlaylists"]["uploads"]
    params: dict[str, Any] = {
        "part": "snippet,contentDetails",
        "playlistId": uploads,
        "maxResults": max(1, min(int(limit), 50)),
    }
    if strona:
        params["pageToken"] = str(strona)
    odp = yt_api.wywolaj_json(k, "playlistItems.list", "GET", yt_api.DATA_API, "playlistItems", params)
    filmy = [
        {
            "id": i["contentDetails"]["videoId"],
            "tytul": i["snippet"].get("title"),
            "opublikowano": i["contentDetails"].get("videoPublishedAt") or i["snippet"].get("publishedAt"),
        }
        for i in odp.get("items") or []
    ]
    return bezp.oznacz_untrusted({
        "kanal": k,
        "channel_id": kan["id"],
        "nazwa_kanalu": kan["snippet"].get("title"),
        "filmy": filmy,
        "nastepna_strona": odp.get("nextPageToken"),
    })


def youtube_odczyt_filmu(kanal: str, video_id: str) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    v = yt_api.pobierz_film_surowy(k, video_id)
    sn = v.get("snippet", {})
    st = v.get("status", {})
    cd = v.get("contentDetails", {})
    stat = v.get("statistics", {})
    return bezp.oznacz_untrusted({
        "kanal": k,
        "id": v["id"],
        "tytul": sn.get("title"),
        "opis": sn.get("description", ""),
        "tagi": sn.get("tags", []),
        "kategoria_id": sn.get("categoryId"),
        "jezyk": sn.get("defaultLanguage"),
        "jezyk_audio": sn.get("defaultAudioLanguage"),
        "opublikowano": sn.get("publishedAt"),
        "widocznosc": st.get("privacyStatus"),
        "publish_at": st.get("publishAt"),
        "made_for_kids": st.get("selfDeclaredMadeForKids"),
        "czas_trwania": cd.get("duration"),
        "statystyki": {
            "wyswietlenia": stat.get("viewCount"),
            "polubienia": stat.get("likeCount"),
            "komentarze": stat.get("commentCount"),
        },
        "miniatury": sn.get("thumbnails", {}),
    })


def youtube_szukaj(
    kanal: str,
    zapytanie: str,
    tylko_wlasny_kanal: bool = True,
    limit: int = 10,
    kolejnosc: str = "relevance",
    strona: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    if not isinstance(zapytanie, str) or not zapytanie.strip():
        raise bezp.BladWalidacji("`zapytanie` nie może być puste.")
    if kolejnosc not in ("relevance", "date", "viewCount", "rating", "title"):
        raise bezp.BladWalidacji("Nieprawidłowa `kolejnosc`.")
    params: dict[str, Any] = {
        "part": "snippet",
        "type": "video",
        "q": zapytanie.strip(),
        "order": kolejnosc,
        "maxResults": max(1, min(int(limit), 50)),
    }
    if tylko_wlasny_kanal:
        params["channelId"] = yt_api.pobierz_channel_id(k)
    if strona:
        params["pageToken"] = str(strona)
    odp = yt_api.wywolaj_json(k, "search.list", "GET", yt_api.DATA_API, "search", params)
    wyniki = [
        {
            "video_id": i.get("id", {}).get("videoId"),
            "tytul": i.get("snippet", {}).get("title"),
            "kanal_tytul": i.get("snippet", {}).get("channelTitle"),
            "opublikowano": i.get("snippet", {}).get("publishedAt"),
        }
        for i in odp.get("items") or []
    ]
    return bezp.oznacz_untrusted({
        "kanal": k,
        "wyniki": wyniki,
        "nastepna_strona": odp.get("nextPageToken"),
        "uwaga_quota": "search.list zużyło 1 wywołanie z osobnego kubełka 100/dzień PT.",
    })


def youtube_lista_playlist(kanal: str, limit: int = 25, strona: str | None = None) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    channel_id = yt_api.pobierz_channel_id(k)
    params: dict[str, Any] = {
        "part": "snippet,status,contentDetails",
        "channelId": channel_id,
        "maxResults": max(1, min(int(limit), 50)),
    }
    if strona:
        params["pageToken"] = str(strona)
    odp = yt_api.wywolaj_json(k, "playlists.list", "GET", yt_api.DATA_API, "playlists", params)
    playlisty = [
        {
            "id": i["id"],
            "tytul": i.get("snippet", {}).get("title"),
            "opis": i.get("snippet", {}).get("description", ""),
            "widocznosc": i.get("status", {}).get("privacyStatus"),
            "liczba_filmow": i.get("contentDetails", {}).get("itemCount"),
        }
        for i in odp.get("items") or []
    ]
    return bezp.oznacz_untrusted({
        "kanal": k,
        "channel_id": channel_id,
        "playlisty": playlisty,
        "nastepna_strona": odp.get("nextPageToken"),
    })


def youtube_elementy_playlisty(
    kanal: str,
    playlist_id: str,
    limit: int = 50,
    strona: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    pid = bezp.waliduj_id_ogolne(playlist_id, "playlist_id")
    params: dict[str, Any] = {
        "part": "snippet,contentDetails",
        "playlistId": pid,
        "maxResults": max(1, min(int(limit), 50)),
    }
    if strona:
        params["pageToken"] = str(strona)
    odp = yt_api.wywolaj_json(k, "playlistItems.list", "GET", yt_api.DATA_API, "playlistItems", params)
    elementy = [
        {
            "playlist_item_id": i["id"],
            "video_id": i.get("contentDetails", {}).get("videoId"),
            "tytul": i.get("snippet", {}).get("title"),
            "pozycja": i.get("snippet", {}).get("position"),
        }
        for i in odp.get("items") or []
    ]
    return bezp.oznacz_untrusted({
        "kanal": k,
        "playlist_id": pid,
        "elementy": elementy,
        "nastepna_strona": odp.get("nextPageToken"),
    })


def youtube_lista_napisow(kanal: str, video_id: str) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    vid = bezp.waliduj_video_id(video_id)
    odp = yt_api.wywolaj_json(k, "captions.list", "GET", yt_api.DATA_API, "captions", {"part": "snippet", "videoId": vid})
    sciezki = [
        {
            "id": i["id"],
            "jezyk": i.get("snippet", {}).get("language"),
            "nazwa": i.get("snippet", {}).get("name"),
            "rodzaj": i.get("snippet", {}).get("trackKind"),
            "is_draft": i.get("snippet", {}).get("isDraft"),
        }
        for i in odp.get("items") or []
    ]
    return bezp.oznacz_untrusted({"kanal": k, "video_id": vid, "napisy": sciezki})


def youtube_pobierz_napisy(kanal: str, caption_id: str, format_napisow: str = "srt") -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    cid = bezp.waliduj_id_ogolne(caption_id, "caption_id")
    if format_napisow not in ("srt", "vtt", "sbv"):
        raise bezp.BladWalidacji("`format` musi być jedną z wartości: srt, vtt, sbv.")
    url = f"{yt_api.DATA_API}/captions/{cid}?tfmt={format_napisow}"
    _, _, tresc = yt_api.wywolaj_surowe(k, "captions.download", "GET", url, timeout=60)
    return bezp.oznacz_untrusted({
        "kanal": k,
        "caption_id": cid,
        "format": format_napisow,
        "tresc": tresc.decode("utf-8", "replace"),
        "uwaga_quota": "captions.download zużyło 200 jedn. z puli general.",
    })


def youtube_lista_komentarzy(
    kanal: str,
    video_id: str,
    limit: int = 20,
    kolejnosc: str = "relevance",
    strona: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    vid = bezp.waliduj_video_id(video_id)
    if kolejnosc not in ("relevance", "time"):
        raise bezp.BladWalidacji("`kolejnosc` musi być `relevance` albo `time`.")
    params: dict[str, Any] = {
        "part": "snippet",
        "videoId": vid,
        "order": kolejnosc,
        "textFormat": "plainText",
        "maxResults": max(1, min(int(limit), 100)),
    }
    if strona:
        params["pageToken"] = str(strona)
    odp = yt_api.wywolaj_json(k, "commentThreads.list", "GET", yt_api.DATA_API, "commentThreads", params)
    watki = []
    for i in odp.get("items") or []:
        top = i.get("snippet", {}).get("topLevelComment", {})
        ts = top.get("snippet", {})
        watki.append({
            "thread_id": i["id"],
            "comment_id": top.get("id"),
            "autor": ts.get("authorDisplayName"),
            "tekst": ts.get("textDisplay"),
            "polubienia": ts.get("likeCount"),
            "odpowiedzi": i.get("snippet", {}).get("totalReplyCount", 0),
            "opublikowano": ts.get("publishedAt"),
        })
    return bezp.oznacz_untrusted({
        "kanal": k,
        "video_id": vid,
        "komentarze": watki,
        "nastepna_strona": odp.get("nextPageToken"),
    })


def youtube_kategorie_filmow(kanal: str, region_code: str = "PL", hl: str = "pl_PL") -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    if not isinstance(region_code, str) or not re.fullmatch(r"[A-Z]{2}", region_code):
        raise bezp.BladWalidacji("`region_code` musi mieć dokładnie 2 wielkie litery (np. `PL`).")
    if not isinstance(hl, str) or not re.fullmatch(r"[a-z]{2}(?:_[A-Z]{2})?", hl):
        raise bezp.BladWalidacji("`hl` musi mieć format np. `pl_PL` albo `en`.")
    odp = yt_api.wywolaj_json(
        k,
        "videoCategories.list",
        "GET",
        yt_api.DATA_API,
        "videoCategories",
        {"part": "snippet", "regionCode": region_code, "hl": hl},
    )
    kategorie = [
        {
            "id": i["id"],
            "tytul": i.get("snippet", {}).get("title"),
            "przypisywalna": bool(i.get("snippet", {}).get("assignable", False)),
        }
        for i in odp.get("items") or []
    ]
    kategorie.sort(key=lambda x: (not x["przypisywalna"], int(x["id"]) if str(x["id"]).isdigit() else 999))
    return bezp.oznacz_untrusted({"kanal": k, "region_code": region_code, "hl": hl, "kategorie": kategorie})


def youtube_komentarze_kanalu(
    kanal: str,
    limit: int = 20,
    kolejnosc: str = "time",
    strona: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    if kolejnosc not in ("relevance", "time"):
        raise bezp.BladWalidacji("`kolejnosc` musi być `relevance` albo `time`.")
    channel_id = yt_api.pobierz_channel_id(k)
    params: dict[str, Any] = {
        "part": "snippet",
        "allThreadsRelatedToChannelId": channel_id,
        "order": kolejnosc,
        "textFormat": "plainText",
        "maxResults": max(1, min(int(limit), 100)),
    }
    if strona:
        params["pageToken"] = str(strona)
    odp = yt_api.wywolaj_json(k, "commentThreads.list", "GET", yt_api.DATA_API, "commentThreads", params)
    watki = []
    for i in odp.get("items") or []:
        top = i.get("snippet", {}).get("topLevelComment", {})
        ts = top.get("snippet", {})
        watki.append({
            "thread_id": i["id"],
            "comment_id": top.get("id"),
            "video_id": i.get("snippet", {}).get("videoId") or ts.get("videoId"),
            "autor": ts.get("authorDisplayName"),
            "tekst": ts.get("textDisplay"),
            "polubienia": ts.get("likeCount"),
            "odpowiedzi": i.get("snippet", {}).get("totalReplyCount", 0),
            "opublikowano": ts.get("publishedAt"),
        })
    return bezp.oznacz_untrusted({
        "kanal": k,
        "channel_id": channel_id,
        "komentarze": watki,
        "nastepna_strona": odp.get("nextPageToken"),
    })


# --- Odczyt YouTube Analytics API v2 ---

def youtube_analityka_przeglad(kanal: str, data_od: str | None = None, data_do: str | None = None) -> dict[str, Any]:
    return yt_api.zapytanie_analityki(
        kanal,
        metrics=(
            "views,estimatedMinutesWatched,averageViewDuration,"
            "subscribersGained,subscribersLost,likes,comments,shares"
        ),
        data_od=data_od,
        data_do=data_do,
    )


def youtube_analityka_dzienna(
    kanal: str,
    data_od: str | None = None,
    data_do: str | None = None,
    video_id: str | None = None,
) -> dict[str, Any]:
    filtry = f"video=={bezp.waliduj_video_id(video_id)}" if video_id else None
    return yt_api.zapytanie_analityki(
        kanal,
        metrics="views,estimatedMinutesWatched,averageViewDuration,subscribersGained,subscribersLost,likes,comments",
        data_od=data_od,
        data_do=data_do,
        dimensions="day",
        filters=filtry,
        sort="day",
    )


def youtube_analityka_top_filmy(
    kanal: str,
    typ: str = "wszystkie",
    data_od: str | None = None,
    data_do: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    if typ not in ("vod", "shorts", "wszystkie"):
        raise bezp.BladWalidacji("`typ` musi być jedną z wartości: vod, shorts, wszystkie.")
    filtry = None
    if typ == "vod":
        filtry = "creatorContentType==video_on_demand"
    elif typ == "shorts":
        filtry = "creatorContentType==shorts"
    return yt_api.zapytanie_analityki(
        kanal,
        metrics="views,estimatedMinutesWatched,averageViewDuration,likes,comments,shares",
        data_od=data_od,
        data_do=data_do,
        dimensions="video",
        filters=filtry,
        sort="-views",
        max_results=limit,
    )


def youtube_analityka_zrodla_ruchu(
    kanal: str,
    data_od: str | None = None,
    data_do: str | None = None,
    video_id: str | None = None,
) -> dict[str, Any]:
    filtry = f"video=={bezp.waliduj_video_id(video_id)}" if video_id else None
    return yt_api.zapytanie_analityki(
        kanal,
        metrics="views,estimatedMinutesWatched",
        data_od=data_od,
        data_do=data_do,
        dimensions="insightTrafficSourceType",
        filters=filtry,
        sort="-views",
    )


def youtube_analityka_demografia_geo(
    kanal: str,
    wymiar: str = "demografia",
    data_od: str | None = None,
    data_do: str | None = None,
) -> dict[str, Any]:
    if wymiar == "demografia":
        return yt_api.zapytanie_analityki(
            kanal,
            metrics="viewerPercentage",
            data_od=data_od,
            data_do=data_do,
            dimensions="ageGroup,gender",
            sort="-viewerPercentage",
        )
    if wymiar == "kraje":
        return yt_api.zapytanie_analityki(
            kanal,
            metrics="views,estimatedMinutesWatched,averageViewDuration",
            data_od=data_od,
            data_do=data_do,
            dimensions="country",
            sort="-views",
            max_results=50,
        )
    raise bezp.BladWalidacji("`wymiar` musi być `demografia` albo `kraje`.")


def youtube_analityka_retencja(
    kanal: str,
    video_id: str,
    data_od: str | None = None,
    data_do: str | None = None,
) -> dict[str, Any]:
    vid = bezp.waliduj_video_id(video_id)
    return yt_api.zapytanie_analityki(
        kanal,
        metrics="audienceWatchRatio,relativeRetentionPerformance",
        data_od=data_od,
        data_do=data_do,
        dimensions="elapsedVideoTimeRatio",
        filters=f"video=={vid}",
        sort="elapsedVideoTimeRatio",
    )


def youtube_analityka_szczegoly_filmu(
    kanal: str,
    video_id: str,
    data_od: str | None = None,
    data_do: str | None = None,
) -> dict[str, Any]:
    vid = bezp.waliduj_video_id(video_id)
    return yt_api.zapytanie_analityki(
        kanal,
        metrics="views,estimatedMinutesWatched,averageViewDuration,likes,comments,shares,subscribersGained,subscribersLost",
        data_od=data_od,
        data_do=data_do,
        dimensions="day",
        filters=f"video=={vid}",
        sort="day",
    )


# --- Zapis (wszystkie operacje za twardą bramką bezpieczeństwa) ---

def youtube_aktualizuj_film(
    kanal: str,
    video_id: str,
    *,
    tytul: str | None = None,
    opis: str | None = None,
    tagi: list[str] | None = None,
    kategoria_id: str | None = None,
    jezyk: str | None = None,
    jezyk_audio: str | None = None,
    widocznosc: str | None = None,
    publish_at: str | None = None,
    made_for_kids: bool | None = None,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    vid = bezp.waliduj_video_id(video_id)
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=vid, cel_id=cel_id)

    zmiany_snippet: dict[str, Any] = {}
    zmiany_status: dict[str, Any] = {}
    if tytul is not None:
        zmiany_snippet["title"] = bezp.waliduj_tytul(tytul)
    if opis is not None:
        zmiany_snippet["description"] = bezp.waliduj_opis(opis)
    if tagi is not None:
        zmiany_snippet["tags"] = bezp.waliduj_tagi(tagi)
    if kategoria_id is not None:
        zmiany_snippet["categoryId"] = bezp.waliduj_kategorie(kategoria_id)
    if jezyk is not None:
        zmiany_snippet["defaultLanguage"] = bezp.waliduj_jezyk(jezyk, "jezyk")
    if jezyk_audio is not None:
        zmiany_snippet["defaultAudioLanguage"] = bezp.waliduj_jezyk(jezyk_audio, "jezyk_audio")
    if widocznosc is not None:
        zmiany_status["privacyStatus"] = bezp.waliduj_widocznosc(widocznosc)
    if publish_at is not None:
        zmiany_status["publishAt"] = bezp.waliduj_publish_at(publish_at)
        zmiany_status["privacyStatus"] = "private"  # wymóg YouTube przy harmonogramie publikacji
    if made_for_kids is not None:
        if not isinstance(made_for_kids, bool):
            raise bezp.BladWalidacji("`made_for_kids` musi być typu boolean.")
        zmiany_status["selfDeclaredMadeForKids"] = made_for_kids
    if not zmiany_snippet and not zmiany_status:
        raise bezp.BladWalidacji("Nie podano żadnego pola do zmiany.")

    przed = yt_api.pobierz_film_surowy(k, vid)
    stary_sn = przed.get("snippet", {})
    stary_st = przed.get("status", {})
    stan_przed = {
        **{p: stary_sn.get(p) for p in zmiany_snippet},
        **{p: stary_st.get(p) for p in zmiany_status},
    }
    stan_po = {**zmiany_snippet, **zmiany_status}
    diff = zbuduj_diff(stan_przed, stan_po)

    if dry_run:
        yt_api.QUOTA.sprawdz("videos.update")
        return {
            "dry_run": True,
            "kanal": k,
            "video_id": vid,
            "diff": diff,
            "szacowany_koszt_quoty": 51,
            "instrukcja": "Aby wykonać zapis, wywołaj ponownie z dry_run=false, potwierdzam=true i cel_id=video_id.",
        }

    czesci = []
    cialo: dict[str, Any] = {"id": vid}
    if zmiany_snippet:
        czesci.append("snippet")
        cialo["snippet"] = zbuduj_snippet_aktualizacji(stary_sn, zmiany_snippet)
    if zmiany_status:
        czesci.append("status")
        nowy_st = {k_: v_ for k_, v_ in stary_st.items() if k_ in ("privacyStatus", "publishAt", "embeddable", "license", "publicStatsViewable", "selfDeclaredMadeForKids")}
        nowy_st.update(zmiany_status)
        cialo["status"] = nowy_st

    kopia = zapisz_kopie_przed(k, "film", vid, {"id": vid, "snippet": stary_sn, "status": stary_st})
    yt_api.wywolaj_json(k, "videos.update", "PUT", yt_api.DATA_API, "videos", {"part": ",".join(czesci)}, cialo)
    po = yt_api.pobierz_film_surowy(k, vid)
    uwagi = []
    for p, val in zmiany_snippet.items():
        if po.get("snippet", {}).get(p) != val:
            uwagi.append(f"Pole snippet.{p} po zapisie różni się od zamierzonego.")
    for p in ("tags", "categoryId", "defaultLanguage", "defaultAudioLanguage"):
        if p not in zmiany_snippet and po.get("snippet", {}).get(p) != stary_sn.get(p):
            uwagi.append(f"Niezamierzona zmiana pola snippet.{p}.")
    for p, val in zmiany_status.items():
        if po.get("status", {}).get(p) != val:
            uwagi.append(f"Pole status.{p} po zapisie różni się od zamierzonego.")
    return {
        "zapisano": True,
        "kanal": k,
        "video_id": vid,
        "kopia_przed": kopia,
        "diff": diff,
        "odczyt_po_zapisie_zgodny": not uwagi,
        "uwagi": uwagi,
    }


def youtube_ustaw_rozdzialy(
    kanal: str,
    video_id: str,
    rozdzialy: list[dict[str, str]],
    *,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    vid = bezp.waliduj_video_id(video_id)
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=vid, cel_id=cel_id)
    _, blok = bezp.waliduj_rozdzialy(rozdzialy)
    przed = yt_api.pobierz_film_surowy(k, vid)
    obecny_opis = przed.get("snippet", {}).get("description", "")
    nowy_opis = bezp.wstaw_rozdzialy_do_opisu(obecny_opis, blok)
    return youtube_aktualizuj_film(
        k,
        vid,
        opis=nowy_opis,
        dry_run=dry_run,
        potwierdzam=potwierdzam,
        cel_id=cel_id,
    )


def youtube_ustaw_miniature(
    kanal: str,
    video_id: str,
    sciezka_pliku: str,
    *,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    vid = bezp.waliduj_video_id(video_id)
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=vid, cel_id=cel_id)
    plik, rozmiar = bezp.waliduj_sciezke_pliku(
        sciezka_pliku, bezp.DOZWOLONE_MINIATURY_EXT, bezp.LIMIT_MINIATURY_BAJTOW
    )
    mime = bezp.wykryj_mime_miniatury(plik)
    if dry_run:
        yt_api.QUOTA.sprawdz("thumbnails.set")
        return {
            "dry_run": True,
            "kanal": k,
            "video_id": vid,
            "plik": str(plik),
            "mime": mime,
            "rozmiar_bajtow": rozmiar,
            "szacowany_koszt_quoty": 50,
        }
    przed = yt_api.pobierz_film_surowy(k, vid)
    kopia = zapisz_kopie_przed(k, "miniatura", vid, {"id": vid, "thumbnails": przed.get("snippet", {}).get("thumbnails", {})})
    fd = os.open(str(plik), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        bajty = f.read()
    url = f"{yt_api.UPLOAD_API}/thumbnails/set?videoId={vid}&uploadType=media"
    _, _, tresc = yt_api.wywolaj_surowe(
        k, "thumbnails.set", "POST", url, bajty, {"Content-Type": mime, "Content-Length": str(len(bajty))}
    )
    odp = json.loads(tresc.decode("utf-8")) if tresc else {}
    return {
        "zapisano": True,
        "kanal": k,
        "video_id": vid,
        "kopia_przed": kopia,
        "odpowiedz": odp,
    }


def youtube_wgraj_film(
    kanal: str,
    sciezka_pliku: str,
    tytul: str,
    opis: str,
    kategoria_id: str = "28",
    *,
    tagi: list[str] | None = None,
    widocznosc: str = "private",
    publish_at: str | None = None,
    jezyk: str | None = None,
    made_for_kids: bool = False,
    dry_run: bool = True,
    potwierdzam: bool = False,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam)
    plik, rozmiar = bezp.waliduj_sciezke_pliku(
        sciezka_pliku, bezp.DOZWOLONE_WIDEO_EXT, bezp.LIMIT_WIDEO_BAJTOW
    )
    t = bezp.waliduj_tytul(tytul)
    o = bezp.waliduj_opis(opis)
    kat = bezp.waliduj_kategorie(kategoria_id)
    wid = bezp.waliduj_widocznosc(widocznosc)
    if not isinstance(made_for_kids, bool):
        raise bezp.BladWalidacji("`made_for_kids` musi być typu boolean.")
    snippet: dict[str, Any] = {"title": t, "description": o, "categoryId": kat}
    if tagi is not None:
        snippet["tags"] = bezp.waliduj_tagi(tagi)
    if jezyk is not None:
        snippet["defaultLanguage"] = bezp.waliduj_jezyk(jezyk, "jezyk")
    status: dict[str, Any] = {"privacyStatus": wid, "selfDeclaredMadeForKids": made_for_kids}
    if publish_at is not None:
        status["publishAt"] = bezp.waliduj_publish_at(publish_at)
        status["privacyStatus"] = "private"
    ostrzezenie_audyt = None
    if status["privacyStatus"] != "private":
        ostrzezenie_audyt = (
            "Uwaga (private lock): jeśli projekt Google Cloud nie przeszedł jeszcze YouTube API Services Audit, "
            "YouTube automatycznie zablokuje film jako `private`. Zob. docs/AUDYT-GOOGLE-CHECKLISTA.md."
        )
    yt_api.QUOTA.sprawdz("videos.insert")
    mime = bezp.wykryj_mime_wideo(plik)
    if dry_run:
        return {
            "dry_run": True,
            "kanal": k,
            "plik": str(plik),
            "mime": mime,
            "rozmiar_bajtow": rozmiar,
            "metadane": {"snippet": snippet, "status": status},
            "ostrzezenie_audyt": ostrzezenie_audyt,
            "kubelek_quoty": "videos_insert (1 wywołanie)",
        }
    odp = yt_api.upload_resumable(
        k,
        "videos.insert",
        "videos",
        {"uploadType": "resumable", "part": "snippet,status"},
        {"snippet": snippet, "status": status},
        plik,
        mime,
        rozmiar,
    )
    nowe_id = odp.get("id", "nieznane")
    kopia = zapisz_kopie_przed(k, "upload", str(nowe_id), {"id": nowe_id, "snippet": snippet, "status": status, "plik": str(plik)})
    return {
        "zapisano": True,
        "kanal": k,
        "video_id": nowe_id,
        "widocznosc_zadana": status["privacyStatus"],
        "widocznosc_zwrocona": odp.get("status", {}).get("privacyStatus"),
        "rekord_lokalny": kopia,
        "ostrzezenie_audyt": ostrzezenie_audyt,
    }


def youtube_utworz_playliste(
    kanal: str,
    tytul: str,
    opis: str = "",
    *,
    widocznosc: str = "private",
    dry_run: bool = True,
    potwierdzam: bool = False,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam)
    t = bezp.waliduj_tytul(tytul)
    o = bezp.waliduj_opis(opis)
    wid = bezp.waliduj_widocznosc(widocznosc)
    cialo = {"snippet": {"title": t, "description": o}, "status": {"privacyStatus": wid}}
    if dry_run:
        yt_api.QUOTA.sprawdz("playlists.insert")
        return {"dry_run": True, "kanal": k, "plan": cialo, "szacowany_koszt_quoty": 50}
    odp = yt_api.wywolaj_json(k, "playlists.insert", "POST", yt_api.DATA_API, "playlists", {"part": "snippet,status"}, cialo)
    pid = odp.get("id", "nieznane")
    kopia = zapisz_kopie_przed(k, "playlista-nowa", str(pid), {"id": pid, **cialo})
    return {"zapisano": True, "kanal": k, "playlist_id": pid, "rekord_lokalny": kopia}


def youtube_aktualizuj_playliste(
    kanal: str,
    playlist_id: str,
    *,
    tytul: str | None = None,
    opis: str | None = None,
    widocznosc: str | None = None,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    pid = bezp.waliduj_id_ogolne(playlist_id, "playlist_id")
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=pid, cel_id=cel_id)
    if tytul is None and opis is None and widocznosc is None:
        raise bezp.BladWalidacji("Podaj co najmniej jedno pole: tytul, opis lub widocznosc.")
    przed = yt_api.pobierz_playliste_surowa(k, pid)
    sn = przed.get("snippet", {})
    st = przed.get("status", {})
    nowy_tytul = bezp.waliduj_tytul(tytul) if tytul is not None else sn.get("title", "")
    nowy_opis = bezp.waliduj_opis(opis) if opis is not None else sn.get("description", "")
    nowa_wid = bezp.waliduj_widocznosc(widocznosc) if widocznosc is not None else st.get("privacyStatus", "private")
    diff = zbuduj_diff(
        {"title": sn.get("title"), "description": sn.get("description", ""), "privacyStatus": st.get("privacyStatus")},
        {"title": nowy_tytul, "description": nowy_opis, "privacyStatus": nowa_wid},
    )
    if dry_run:
        yt_api.QUOTA.sprawdz("playlists.update")
        return {"dry_run": True, "kanal": k, "playlist_id": pid, "diff": diff, "szacowany_koszt_quoty": 51}
    kopia = zapisz_kopie_przed(k, "playlista", pid, przed)
    cialo = {"id": pid, "snippet": {"title": nowy_tytul, "description": nowy_opis}, "status": {"privacyStatus": nowa_wid}}
    yt_api.wywolaj_json(k, "playlists.update", "PUT", yt_api.DATA_API, "playlists", {"part": "snippet,status"}, cialo)
    po = yt_api.pobierz_playliste_surowa(k, pid)
    zgodne = (
        po.get("snippet", {}).get("title") == nowy_tytul
        and po.get("snippet", {}).get("description", "") == nowy_opis
        and po.get("status", {}).get("privacyStatus") == nowa_wid
    )
    return {"zapisano": True, "kanal": k, "playlist_id": pid, "kopia_przed": kopia, "diff": diff, "odczyt_po_zapisie_zgodny": zgodne}


def youtube_dodaj_do_playlisty(
    kanal: str,
    playlist_id: str,
    video_id: str,
    *,
    pozycja: int | None = None,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    pid = bezp.waliduj_id_ogolne(playlist_id, "playlist_id")
    vid = bezp.waliduj_video_id(video_id)
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=pid, cel_id=cel_id)
    sn: dict[str, Any] = {"playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": vid}}
    if pozycja is not None:
        sn["position"] = max(0, int(pozycja))
    if dry_run:
        yt_api.QUOTA.sprawdz("playlistItems.insert")
        return {"dry_run": True, "kanal": k, "plan": sn, "szacowany_koszt_quoty": 50}
    odp = yt_api.wywolaj_json(k, "playlistItems.insert", "POST", yt_api.DATA_API, "playlistItems", {"part": "snippet"}, {"snippet": sn})
    return {"zapisano": True, "kanal": k, "playlist_id": pid, "video_id": vid, "playlist_item_id": odp.get("id")}


def youtube_wgraj_napisy(
    kanal: str,
    video_id: str,
    sciezka_pliku: str,
    jezyk: str,
    nazwa: str,
    *,
    is_draft: bool = True,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    vid = bezp.waliduj_video_id(video_id)
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=vid, cel_id=cel_id)
    plik, rozmiar = bezp.waliduj_sciezke_pliku(
        sciezka_pliku, bezp.DOZWOLONE_NAPISY_EXT, bezp.LIMIT_NAPISOW_BAJTOW
    )
    jez = bezp.waliduj_jezyk(jezyk, "jezyk")
    if not isinstance(nazwa, str) or not nazwa.strip() or len(nazwa) > 150:
        raise bezp.BladWalidacji("`nazwa` ścieżki napisów musi mieć 1-150 znaków.")
    meta = {"snippet": {"videoId": vid, "language": jez, "name": nazwa.strip(), "isDraft": bool(is_draft)}}
    if dry_run:
        yt_api.QUOTA.sprawdz("captions.insert")
        return {
            "dry_run": True,
            "kanal": k,
            "video_id": vid,
            "plik": str(plik),
            "rozmiar_bajtow": rozmiar,
            "metadane": meta,
            "szacowany_koszt_quoty": 400,
        }
    kopia = zapisz_kopie_przed(k, "napisy", vid, {"video_id": vid, "metadane": meta, "plik": str(plik)})
    odp = yt_api.upload_resumable(
        k,
        "captions.insert",
        "captions",
        {"uploadType": "resumable", "part": "snippet"},
        meta,
        plik,
        "application/octet-stream",
        rozmiar,
    )
    return {"zapisano": True, "kanal": k, "video_id": vid, "caption_id": odp.get("id"), "rekord_lokalny": kopia}


def youtube_zmien_kolejnosc_playlisty(
    kanal: str,
    playlist_item_id: str,
    playlist_id: str,
    video_id: str,
    pozycja: int,
    *,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    item_id = bezp.waliduj_id_ogolne(playlist_item_id, "playlist_item_id")
    pid = bezp.waliduj_id_ogolne(playlist_id, "playlist_id")
    vid = bezp.waliduj_video_id(video_id)
    if not isinstance(pozycja, int) or isinstance(pozycja, bool) or pozycja < 0:
        raise bezp.BladWalidacji("`pozycja` musi być nieujemną liczbą całkowitą.")
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=item_id, cel_id=cel_id)
    cialo = {
        "id": item_id,
        "snippet": {
            "playlistId": pid,
            "position": pozycja,
            "resourceId": {"kind": "youtube#video", "videoId": vid},
        },
    }
    if dry_run:
        yt_api.QUOTA.sprawdz("playlistItems.update")
        return {"dry_run": True, "kanal": k, "plan": cialo, "szacowany_koszt_quoty": 50}
    kopia = zapisz_kopie_przed(k, "playlist-kolejnosc", item_id, cialo)
    odp = yt_api.wywolaj_json(k, "playlistItems.update", "PUT", yt_api.DATA_API, "playlistItems", {"part": "snippet"}, cialo)
    return {
        "zapisano": True,
        "kanal": k,
        "playlist_item_id": odp.get("id", item_id),
        "playlist_id": pid,
        "video_id": vid,
        "pozycja": pozycja,
        "rekord_lokalny": kopia,
    }


def youtube_aktualizuj_napisy(
    kanal: str,
    caption_id: str,
    *,
    is_draft: bool | None = None,
    sciezka_pliku: str | None = None,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    cid = bezp.waliduj_id_ogolne(caption_id, "caption_id")
    if is_draft is None and sciezka_pliku is None:
        raise bezp.BladWalidacji("Podaj `is_draft` lub `sciezka_pliku` (co najmniej jedno pole).")
    if is_draft is not None and not isinstance(is_draft, bool):
        raise bezp.BladWalidacji("`is_draft` musi być typu boolean.")
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=cid, cel_id=cel_id)
    plik: pathlib.Path | None = None
    rozmiar = 0
    if sciezka_pliku is not None:
        plik, rozmiar = bezp.waliduj_sciezke_pliku(
            sciezka_pliku, bezp.DOZWOLONE_NAPISY_EXT, bezp.LIMIT_NAPISOW_BAJTOW
        )
    meta: dict[str, Any] = {"id": cid}
    if is_draft is not None:
        meta["snippet"] = {"isDraft": is_draft}
    if dry_run:
        yt_api.QUOTA.sprawdz("captions.update")
        return {
            "dry_run": True,
            "kanal": k,
            "caption_id": cid,
            "metadane": meta,
            "plik": str(plik) if plik else None,
            "rozmiar_bajtow": rozmiar if plik else None,
            "szacowany_koszt_quoty": 450,
        }
    kopia = zapisz_kopie_przed(k, "napisy-upd", cid, {"caption_id": cid, "metadane": meta, "plik": str(plik) if plik else None})
    if plik is not None:
        odp = yt_api.upload_resumable(
            k,
            "captions.update",
            "captions",
            {"uploadType": "resumable", "part": "snippet"},
            meta,
            plik,
            "application/octet-stream",
            rozmiar,
            metoda_start="PUT",
        )
    else:
        odp = yt_api.wywolaj_json(k, "captions.update", "PUT", yt_api.DATA_API, "captions", {"part": "snippet"}, meta)
    return {
        "zapisano": True,
        "kanal": k,
        "caption_id": odp.get("id", cid),
        "is_draft": odp.get("snippet", {}).get("isDraft", is_draft),
        "rekord_lokalny": kopia,
    }


def youtube_odpowiedz_komentarz(
    kanal: str,
    parent_id: str,
    tekst: str,
    *,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    pid = bezp.waliduj_id_ogolne(parent_id, "parent_id")
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=pid, cel_id=cel_id)
    t = bezp.waliduj_komentarz(tekst)
    if dry_run:
        yt_api.QUOTA.sprawdz("comments.insert")
        return {"dry_run": True, "kanal": k, "parent_id": pid, "tekst": t, "szacowany_koszt_quoty": 50}
    kopia = zapisz_kopie_przed(k, "komentarz-odp", pid, {"parent_id": pid, "tekst": t})
    odp = yt_api.wywolaj_json(
        k, "comments.insert", "POST", yt_api.DATA_API, "comments", {"part": "snippet"}, {"snippet": {"parentId": pid, "textOriginal": t}}
    )
    return {"zapisano": True, "kanal": k, "comment_id": odp.get("id"), "rekord_lokalny": kopia}


def youtube_dodaj_komentarz(
    kanal: str,
    video_id: str,
    tekst: str,
    *,
    dry_run: bool = True,
    potwierdzam: bool = False,
    cel_id: str | None = None,
) -> dict[str, Any]:
    k = bezp.waliduj_kanal(kanal)
    vid = bezp.waliduj_video_id(video_id)
    bezp.sprawdz_bramke_zapisu(dry_run=dry_run, potwierdzam=potwierdzam, wymagane_id=vid, cel_id=cel_id)
    t = bezp.waliduj_komentarz(tekst)
    if dry_run:
        yt_api.QUOTA.sprawdz("commentThreads.insert")
        return {"dry_run": True, "kanal": k, "video_id": vid, "tekst": t, "szacowany_koszt_quoty": 50}
    kopia = zapisz_kopie_przed(k, "komentarz-nowy", vid, {"video_id": vid, "tekst": t})
    odp = yt_api.wywolaj_json(
        k,
        "commentThreads.insert",
        "POST",
        yt_api.DATA_API,
        "commentThreads",
        {"part": "snippet"},
        {"snippet": {"videoId": vid, "topLevelComment": {"snippet": {"textOriginal": t}}}},
    )
    return {"zapisano": True, "kanal": k, "thread_id": odp.get("id"), "rekord_lokalny": kopia}
