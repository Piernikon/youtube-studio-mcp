#!/usr/bin/env python3
"""Jednorazowa zgoda OAuth 2.0 (PKCE S256) dla `osobisty` lub `modelarnia`.

Uruchamia wyłącznie WŁAŚCICIEL w Terminalu i zwykłej przeglądarce (nie agent!).
Zapisuje refresh_token w macOS Keychain przez `security -i` (sekret nie trafia do argv / repo / stdout).

Użycie:
  python3 autoryzuj.py --kanal osobisty
  python3 autoryzuj.py --kanal modelarnia
Opcjonalnie: --client ~/.config/mcp-youtube-studio/client.json --konto your-channel@example.com
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import os
import pathlib
import secrets
import sys
import threading
import urllib.parse
import webbrowser

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import auth_store  # noqa: E402
import bezpieczenstwo as bezp  # noqa: E402
import yt_api  # noqa: E402

DOMYSLNY_KLIENT = os.path.expanduser("~/.config/mcp-youtube-studio/client.json")
DOMYSLNE_KONTA = {
    "osobisty": os.environ.get("YT_EMAIL_OSOBISTY", ""),
    "modelarnia": os.environ.get("YT_EMAIL_MODELARNIA", ""),
}


def zbuduj_pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def wczytaj_klienta(sciezka: str) -> dict[str, str]:
    p = pathlib.Path(sciezka).expanduser()
    if not p.is_file():
        raise bezp.BladWalidacji(
            f"Brak pliku klienta OAuth: {p}. Pobierz go z prywatnego projektu Google Cloud (Desktop app) "
            f"i zapisz z uprawnieniami chmod 600. Zob. KROKI-WLASCICIELA.md."
        )
    dane = json.loads(p.read_text(encoding="utf-8"))
    k = dane.get("installed")
    if not isinstance(k, dict):
        raise bezp.BladWalidacji("Plik client.json musi być typu `installed` (Desktop app).")
    for pole in ("client_id", "client_secret", "auth_uri", "token_uri"):
        if not k.get(pole):
            raise bezp.BladWalidacji(f"Brak pola `{pole}` w client.json.")
    return k


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Autoryzacja OAuth do YouTube Studio MCP (macOS Keychain).")
    ap.add_argument("--kanal", required=True, choices=["osobisty", "modelarnia"])
    ap.add_argument("--client", default=DOMYSLNY_KLIENT)
    ap.add_argument("--konto", help="Podpowiedź konta Google (login_hint)")
    a = ap.parse_args(argv)

    k = wczytaj_klienta(a.client)
    login_hint = a.konto or DOMYSLNE_KONTA[a.kanal]
    stan = secrets.token_urlsafe(24)
    verifier, challenge = zbuduj_pkce()
    wynik: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [None])[0] == stan and "code" in q:
                wynik["code"] = q["code"][0]
                tekst = "Gotowe. Możesz zamknąć tę kartę i wrócić do Terminala."
            else:
                wynik["blad"] = q.get("error", ["nieznany"])[0]
                tekst = "Błąd autoryzacji: " + bezp.sanityzuj_tekst(wynik["blad"])
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(tekst.encode("utf-8"))
            threading.Thread(target=self.server.shutdown, daemon=True).start()

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{srv.server_port}"
    zakres_str = " ".join(bezp.ZAKRESY_WYMAGANE)
    params = {
        "client_id": k["client_id"],
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": zakres_str,
        "access_type": "offline",
        "prompt": "consent",
        "state": stan,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "login_hint": login_hint,
    }
    url = k["auth_uri"] + "?" + urllib.parse.urlencode(params)
    print(f"Kanał: {a.kanal} ({bezp.KANALY[a.kanal]['keychain_usluga']})")
    print(f"Upewnij się, że logujesz się kontem: {login_hint}")
    print("Otwieram przeglądarkę. Jeśli się nie otworzy, wklej ten adres ręcznie:\n" + url)
    webbrowser.open(url)
    srv.serve_forever()

    if "code" not in wynik:
        print("Brak kodu autoryzacji:", bezp.sanityzuj_tekst(wynik.get("blad", "?")), file=sys.stderr)
        return 1

    cialo = urllib.parse.urlencode({
        "code": wynik["code"],
        "client_id": k["client_id"],
        "client_secret": k["client_secret"],
        "redirect_uri": redirect,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }).encode("utf-8")
    odp = yt_api.HTTP(
        "POST",
        k["token_uri"],
        cialo,
        {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
    )
    if "refresh_token" not in odp:
        print("Google nie zwrócił refresh_token (cofnij starą zgodę na myaccount.google.com/permissions i powtórz).", file=sys.stderr)
        return 1
    udzielone = odp.get("scope", "").split()
    wpis = {
        "type": "authorized_user",
        "client_id": k["client_id"],
        "client_secret": k["client_secret"],
        "refresh_token": odp["refresh_token"],
        "scopes": udzielone,
    }
    ok_scope, brak = auth_store.sprawdz_zakresy(wpis)
    if not ok_scope:
        print("Zgoda bez wymaganych zakresów:", ", ".join(brak), file=sys.stderr)
        return 1
    auth_store.zapisz_keychain(a.kanal, wpis)
    print(f"Zapisano token w macOS Keychain: {bezp.KANALY[a.kanal]['keychain_usluga']} (kanał: {a.kanal}).")
    try:
        kan = yt_api.rozwiaz_kanal(a.kanal)
        tytul = bezp.sanityzuj_tekst(kan.get("snippet", {}).get("title", "?"))
        print(f"Podpięty kanał: {tytul} ({kan.get('id', '?')})")
    except Exception as e:
        print(f"Uwaga: zapisano token, ale nie udało się odczytać nazwy kanału ({type(e).__name__}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
