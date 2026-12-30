"""Przechowalnia poświadczeń OAuth w macOS Keychain dla 2 oddzielnych kanałów YouTube.

- `osobisty`   -> usługa `agy-youtube-osobisty`
- `modelarnia` -> usługa `agy-youtube-modelarnia`

Access token żyje wyłącznie w pamięci procesu (oddzielny cache per kanał).
Brak automatycznego otwierania przeglądarki w procesie MCP - do autoryzacji służy `autoryzuj.py`.
"""
from __future__ import annotations

import json
import subprocess
import time
from typing import Any

import bezpieczenstwo as bezp

SECURITY_BIN = "/usr/bin/security"


def odczytaj_keychain(kanal: str) -> dict[str, Any]:
    """Odczytuje wpis authorized_user z macOS Keychain (bez wypisywania sekretu)."""
    k = bezp.waliduj_kanal(kanal)
    usluga = bezp.KANALY[k]["keychain_usluga"]
    try:
        w = subprocess.run(  # noqa: S603 - stała ścieżka /usr/bin/security, brak shell=True
            [SECURITY_BIN, "find-generic-password", "-s", usluga, "-w"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError as e:
        raise bezp.BladAPI(f"Nie udało się wywołać macOS Keychain: {type(e).__name__}") from None
    except subprocess.TimeoutExpired:
        raise bezp.BladAPI("Przekroczono czas oczekiwania na macOS Keychain.") from None
    if w.returncode != 0 or not w.stdout.strip():
        raise bezp.BladAPI(
            f"Brak wpisu `{usluga}` w macOS Keychain - uruchom `python3 autoryzuj.py --kanal {k}`."
        )
    try:
        dane = json.loads(w.stdout)
    except json.JSONDecodeError:
        raise bezp.BladAPI(f"Uszkodzony JSON w wpisie Keychain `{usluga}` - ponów autoryzację.") from None
    for pole in ("client_id", "client_secret", "refresh_token"):
        if not isinstance(dane.get(pole), str) or not dane[pole]:
            raise bezp.BladAPI(f"Brak pola `{pole}` w wpisie Keychain `{usluga}`.")
    return dane


def zapisz_keychain(kanal: str, wpis: dict[str, Any]) -> None:
    """Zapisuje wpis JSON do macOS Keychain przez `security -i` (sekret nie trafia do argv / `ps`)."""
    k = bezp.waliduj_kanal(kanal)
    usluga = bezp.KANALY[k]["keychain_usluga"]
    konto = bezp.KANALY[k]["keychain_konto"]
    json_tekst = json.dumps(wpis, separators=(",", ":"))
    if any(zn in json_tekst for zn in ("\n", "\r")):
        raise bezp.BladWalidacji("Niedozwolony znak nowej linii w danych poświadczeń.")
    # Escapujemy cudzysłowy i backslash dla parsera poleceń `security -i`.
    escaped = json_tekst.replace("\\", "\\\\").replace('"', '\\"')
    polecenie = f'add-generic-password -U -s "{usluga}" -a "{konto}" -w "{escaped}"\n'
    w = subprocess.run(  # noqa: S603 - stała ścieżka /usr/bin/security, brak shell=True
        [SECURITY_BIN, "-i"],
        input=polecenie,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if w.returncode != 0:
        raise bezp.BladAPI(f"Nie udało się zapisać wpisu Keychain `{usluga}` (kod {w.returncode}).")


def sprawdz_zakresy(wpis: dict[str, Any]) -> tuple[bool, list[str]]:
    """Sprawdza, czy zapisany token deklaruje wszystkie wymagane zakresy OAuth."""
    raw_scopes = wpis.get("scopes") or wpis.get("scope") or []
    if isinstance(raw_scopes, str):
        udzielone = {s.strip() for s in raw_scopes.split() if s.strip()}
    elif isinstance(raw_scopes, list):
        udzielone = {str(s).strip() for s in raw_scopes if str(s).strip()}
    else:
        udzielone = set()
    if not udzielone:
        return False, list(bezp.ZAKRESY_WYMAGANE)
    brakujace = [z for z in bezp.ZAKRESY_WYMAGANE if z not in udzielone]
    return not brakujace, brakujace


class MagazynTokenow:
    """Zarządza oddzielnym cache access_token dla kanałów `osobisty` i `modelarnia`."""

    def __init__(self, odczyt_fn=odczytaj_keychain):
        self._odczyt_fn = odczyt_fn
        self._cache: dict[str, dict[str, Any]] = {}

    def wyczysc_cache(self, kanal: str | None = None) -> None:
        if kanal is None:
            self._cache.clear()
        else:
            self._cache.pop(kanal, None)

    def odswiez_token(self, kanal: str, http_fn) -> str:
        """Zwraca ważny access_token dla kanału (odświeża w razie potrzeby)."""
        k = bezp.waliduj_kanal(kanal)
        wpis_cache = self._cache.get(k)
        teraz = time.time()
        if wpis_cache and teraz < wpis_cache["do"] - 60:
            return wpis_cache["token"]
        posw = self._odczyt_fn(k)
        ok_scope, brak = sprawdz_zakresy(posw)
        if not ok_scope:
            raise bezp.BladAPI(
                f"Token dla kanału `{k}` nie ma wymaganych zakresów: {', '.join(brak)}. "
                f"Ponów `python3 autoryzuj.py --kanal {k}`."
            )
        import urllib.parse

        cialo = urllib.parse.urlencode({
            "client_id": posw["client_id"],
            "client_secret": posw["client_secret"],
            "refresh_token": posw["refresh_token"],
            "grant_type": "refresh_token",
        }).encode("utf-8")
        odp = http_fn(
            "POST",
            "https://oauth2.googleapis.com/token",
            cialo,
            {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        )
        token = odp.get("access_token") if isinstance(odp, dict) else None
        if not token:
            raise bezp.BladAPI(f"Google OAuth nie zwrócił access_token dla kanału `{k}`.")
        czas_zycia = int(odp.get("expires_in", 3600))
        self._cache[k] = {"token": token, "do": teraz + czas_zycia}
        return token

    def status_kanalu(self, kanal: str, http_fn=None, sprawdz_token: bool = False) -> dict[str, Any]:
        """Realny test wpisu Keychain i (opcjonalnie) wymiany refresh_token - bez wypisywania sekretu."""
        k = bezp.waliduj_kanal(kanal)
        usluga = bezp.KANALY[k]["keychain_usluga"]
        raport: dict[str, Any] = {
            "kanal": k,
            "keychain_usluga": usluga,
            "keychain_ok": False,
            "zakresy_ok": False,
            "brakujace_zakresy": [],
            "token_zweryfikowany": False,
            "blad": None,
        }
        try:
            posw = self._odczyt_fn(k)
            raport["keychain_ok"] = True
            ok_scope, brak = sprawdz_zakresy(posw)
            raport["zakresy_ok"] = ok_scope
            raport["brakujace_zakresy"] = brak
            if sprawdz_token and ok_scope and http_fn is not None:
                self.odswiez_token(k, http_fn)
                raport["token_zweryfikowany"] = True
        except bezp.BladAPI as e:
            raport["blad"] = bezp.sanityzuj_tekst(e)
        return raport
