#!/usr/bin/env python3
"""
Kleinanzeigen bot - javlja nova udarena auta za Auto Otpad Delić.

Pokretanje:
  python bot.py skeniraj   -> pretraga Kleinanzeigen (cron svakih sat)
  python bot.py komande    -> čita Telegram poruke /cijena, /godiste... (cron svake minute)
  python bot.py test       -> probna pretraga, ispis u Termius, bez Telegrama
"""
import os
import re
import sys
import json
import time
import fcntl
import random
import sqlite3
import urllib.request
import urllib.parse
from html import escape
from pathlib import Path
from datetime import datetime

from bs4 import BeautifulSoup
from curl_cffi import requests as creq

BASE = Path(__file__).resolve().parent
DB_PATH = BASE / "bot.db"

PODRAZUMIJEVANO = {
    "max_cijena": "5000",
    "min_godiste": "2009",
    "pauza": "0",
    "rijeci": json.dumps([
        "unfall", "unfallwagen", "motorschaden", "getriebeschaden",
        "defekt", "beschädigt", "bastlerfahrzeug",
    ], ensure_ascii=False),
    "chat_id": "",
    "tg_offset": "0",
    "posljednje_skeniranje": "",
    "posljednji_broj": "0",
    "blok_upozorenje": "0",
    "inicijalizovane": "[]",
    "samo_ponude": "1",
    "blokirane": json.dumps([
        "ankauf", "kaufe", "wir kaufen", "kaufen ihr", "kaufen dein", "kaufen alle",
        "suche", "gesucht", "gesuch", "alle marken", "jeden zustand", "sofort bar",
        "bargeld", "zahle", "abholung kostenlos",
    ], ensure_ascii=False),
}
MAX_PORUKA_PO_SKENU = 25


# ---------------------------------------------------------------- podešavanja

def ucitaj_env():
    env = {}
    p = BASE / ".env"
    if p.exists():
        for red in p.read_text(encoding="utf-8").splitlines():
            red = red.strip()
            if red and not red.startswith("#") and "=" in red:
                k, v = red.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    for k, v in os.environ.items():
        if k.startswith("TELEGRAM_"):
            env[k] = v
    return env


ENV = ucitaj_env()
TOKEN = ENV.get("TELEGRAM_TOKEN", "")


def db():
    con = sqlite3.connect(DB_PATH)
    con.execute("CREATE TABLE IF NOT EXISTS postavke (kljuc TEXT PRIMARY KEY, vrijednost TEXT)")
    con.execute("""CREATE TABLE IF NOT EXISTS vidjeni (
        ad_id TEXT PRIMARY KEY, rijec TEXT, naslov TEXT, cijena INTEGER, vrijeme TEXT)""")
    for k, v in PODRAZUMIJEVANO.items():
        con.execute("INSERT OR IGNORE INTO postavke VALUES (?, ?)", (k, v))
    con.commit()
    return con


def uzmi(con, k):
    r = con.execute("SELECT vrijednost FROM postavke WHERE kljuc=?", (k,)).fetchone()
    return r[0] if r else PODRAZUMIJEVANO.get(k, "")


def postavi(con, k, v):
    con.execute("INSERT OR REPLACE INTO postavke VALUES (?, ?)", (k, str(v)))
    con.commit()


def rijeci(con):
    return json.loads(uzmi(con, "rijeci"))


def zakljucaj(ime):
    """Sprečava da se ista radnja pokrene dvaput u isto vrijeme."""
    f = open(BASE / f"{ime}.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except BlockingIOError:
        f.close()
        return None


# ---------------------------------------------------------------- Telegram

def tg(metoda, **params):
    if not TOKEN:
        print("Nema TELEGRAM_TOKEN u .env")
        return None
    data = json.dumps(params).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/{metoda}", data=data,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        print(f"Telegram greška ({metoda}): {e}")
        return None


def posalji(con, tekst):
    chat = uzmi(con, "chat_id")
    if chat:
        tg("sendMessage", chat_id=chat, text=tekst, parse_mode="HTML",
           disable_web_page_preview=True)


def posalji_oglas(con, o):
    chat = uzmi(con, "chat_id")
    if not chat:
        return
    d = o.get("detalji") or {}
    vozilo = " ".join(x for x in (d.get("marka", ""), d.get("model", "")) if x and x.lower() != "weitere")
    m = re.search(r"(19|20)\d{2}", d.get("ez", ""))
    godina = m.group(0) if m else (str(o["godiste"]) if o["godiste"] else "")
    if vozilo:
        zaglavlje = vozilo + (f" · {godina}" if godina else "")
        redovi = [f"🚗 <b>{escape(zaglavlje)}</b>", f"<i>{escape(o['naslov'])}</i>"]
    else:
        redovi = [f"🚗 <b>{escape(o['naslov'] or 'Novo udareno vozilo')}</b>"]
    if d.get("km") and not o["km"]:
        o["km"] = d["km"]
    if d.get("gorivo") or d.get("snaga"):
        redovi.append("⛽ " + " · ".join(escape(x) for x in (d.get("gorivo", ""), d.get("snaga", "")) if x))
    redovi.append(f"💶 {escape(o['cijena_tekst'] or 'cijena nije navedena')}")
    detalji = []
    if o["godiste"]:
        detalji.append(f"EZ {o['godiste']}")
    if o["km"]:
        detalji.append(escape(o["km"]))
    if detalji:
        redovi.append("📅 " + " · ".join(detalji))
    if o["mjesto"]:
        redovi.append(f"📍 {escape(o['mjesto'])}")
    if o["datum"]:
        redovi.append(f"🕒 {escape(o['datum'])}")
    if o["opis"]:
        redovi.append(f"\n{escape(o['opis'][:300])}")
    redovi.append(f"\n🔎 riječ: {escape(o['rijec'])}")
    redovi.append(f'<a href="{escape(o["url"])}">Otvori oglas</a>')
    tekst = "\n".join(redovi)

    if o["slika"]:
        r = tg("sendPhoto", chat_id=chat, photo=o["slika"], caption=tekst[:1024],
               parse_mode="HTML")
        if r and r.get("ok"):
            return
    tg("sendMessage", chat_id=chat, text=tekst, parse_mode="HTML",
       disable_web_page_preview=False)


# ---------------------------------------------------------------- Kleinanzeigen

def url_pretrage(rijec, max_cijena, strana=1, samo_ponude=True):
    kw = urllib.parse.quote(rijec.strip().lower().replace(" ", "-"))
    tip = "anzeige:angebote/" if samo_ponude else ""
    cijena = f"preis::{max_cijena}/" if max_cijena else ""
    seite = f"seite:{strana}/" if strana > 1 else ""
    return f"https://www.kleinanzeigen.de/s-autos/{tip}{cijena}{seite}{kw}/k0c216"


def pretrazi(con, rijec, max_c, strana=1):
    """Pretraga samo ponuda (bez 'Gesuche'). Ako taj filter ne radi, ide bez njega."""
    samo = uzmi(con, "samo_ponude") == "1"
    status, html_tekst = preuzmi(url_pretrage(rijec, max_c, strana, samo))
    if samo and not izgleda_blokirano(status, html_tekst) and not parsiraj(html_tekst):
        status2, html2 = preuzmi(url_pretrage(rijec, max_c, strana, False))
        if not izgleda_blokirano(status2, html2) and parsiraj(html2):
            print("Filter 'samo ponude' ne radi na Kleinanzeigen, isključujem ga.")
            postavi(con, "samo_ponude", "0")
            return status2, html2
    return status, html_tekst


def je_otkupljivac(con, o):
    """Vraća riječ zbog koje je oglas prepoznat kao otkup ('Ankauf', 'Kaufe'...), ili ''."""
    tekst = f" {o['naslov']} {o['opis']} ".lower()
    for r in json.loads(uzmi(con, "blokirane")):
        if re.search(r"(?<![a-zäöüß])" + re.escape(r.lower()), tekst):
            return r
    return ""


_sesija = None


def sesija():
    global _sesija
    if _sesija is None:
        _sesija = creq.Session(impersonate="chrome")
        _sesija.headers.update({"Accept-Language": "de-DE,de;q=0.9,en;q=0.8"})
    return _sesija


def preuzmi(url):
    """Vraća (status, html). Status 0 = mrežna greška."""
    try:
        r = sesija().get(url, timeout=30)
        return r.status_code, r.text
    except Exception as e:
        print(f"Mrežna greška: {e}")
        return 0, ""


def cijena_broj(tekst):
    if not tekst:
        return None
    m = re.search(r"(\d{1,3}(?:\.\d{3})+|\d+)(?:,\d{2})?\s*€", tekst) or \
        re.search(r"€\s*(\d{1,3}(?:\.\d{3})+|\d+)", tekst)
    if not m:
        return None
    return int(m.group(1).replace(".", ""))


def nadji_cijenu(art):
    """Traži cijenu: prvo elementi sa 'price' u klasi, pa bilo koji kratki tekst sa €."""
    kandidati = art.select("[class*='price']") + art.select("p, span, strong, div")
    for el in kandidati:
        t = el.get_text(" ", strip=True)
        if not t or len(t) > 40:
            continue
        if re.search(r"\d\s*€|€\s*\d", t):
            return re.sub(r"\s+", " ", t)
    for el in art.select("[class*='price']"):
        t = el.get_text(" ", strip=True)
        if t and len(t) <= 40 and re.search(r"\bVB\b|verschenken", t):
            return t
    return ""


def nadji_godiste(tekstovi):
    for t in tekstovi:
        m = re.search(r"EZ\s*(?:\d{1,2}/)?((?:19|20)\d{2})", t)
        if m:
            return int(m.group(1))
    for t in tekstovi:
        if "km" in t.lower():
            continue
        m = re.fullmatch(r"\s*(?:\d{1,2}/)?((?:19|20)\d{2})\s*", t)
        if m:
            return int(m.group(1))
    return None


def parsiraj(html_tekst):
    soup = BeautifulSoup(html_tekst, "html.parser")
    oglasi = []
    for art in soup.select("article[data-adid]"):
        ad_id = art.get("data-adid", "").strip()
        if not ad_id:
            continue
        link = art.select_one("h2 a") or art.select_one("a.ellipsis")
        if link is None or not link.get_text(strip=True):
            link = next((a for a in art.select("a[href*='/s-anzeige/']") if a.get_text(strip=True)), link)
        naslov = link.get_text(" ", strip=True) if link else ""
        href = art.get("data-href") or (link.get("href") if link else "") or ""
        url = href if href.startswith("http") else "https://www.kleinanzeigen.de" + href

        roditelj = art.parent
        klase = " ".join(art.get("class", [])) + " " + (
            " ".join(roditelj.get("class", [])) if roditelj is not None and roditelj.name == "li" else "")
        topad = ("topad" in klase.lower()) or bool(art.select_one("[class*='topad']"))

        cijena_tekst = nadji_cijenu(art)

        el = art.select_one(".aditem-main--top--left")
        mjesto = el.get_text(" ", strip=True) if el else ""
        el = art.select_one(".aditem-main--top--right")
        datum = el.get_text(" ", strip=True) if el else ""
        el = art.select_one(".aditem-main--middle--description")
        opis = el.get_text(" ", strip=True) if el else ""

        slika = ""
        box = art.select_one("[data-imgsrc]")
        if box:
            slika = box.get("data-imgsrc", "")
        if not slika:
            img = art.select_one("img")
            if img:
                slika = img.get("src") or img.get("data-src") or ""
                if not slika and img.get("srcset"):
                    slika = img["srcset"].split(",")[0].split()[0]
        if slika.startswith("//"):
            slika = "https:" + slika
        if not slika.startswith("http"):
            slika = ""

        tagovi = [t.get_text(" ", strip=True) for t in art.select(
            ".simpletag, [class*='tag'], .text-module-end span")]
        tagovi = [t for t in tagovi if t]
        km = next((t for t in tagovi if re.search(r"\d\s*km\b", t, re.I)), "")
        godiste = nadji_godiste(tagovi + [art.get_text(" ", strip=True)])

        if not naslov:
            naslov = naslov_iz_linka(href)
        oglasi.append({
            "id": ad_id, "naslov": naslov, "url": url, "topad": topad,
            "cijena_tekst": cijena_tekst, "cijena": cijena_broj(cijena_tekst),
            "mjesto": mjesto, "datum": datum, "opis": opis, "slika": slika,
            "km": km, "godiste": godiste,
        })
    return oglasi


def naslov_iz_linka(href):
    """/s-anzeige/bmw-320d-unfall/123-216-1 -> 'Bmw 320d Unfall'"""
    m = re.search(r"/s-anzeige/([^/]+)/", href or "")
    return m.group(1).replace("-", " ").title() if m else ""


def detalji_oglasa(url):
    """Otvara oglas i čita Marke, Modell, EZ i km. Vraća dict (može biti prazan)."""
    status, html_tekst = preuzmi(url)
    if status != 200 or not html_tekst:
        return {}
    soup = BeautifulSoup(html_tekst, "html.parser")
    polja = {}
    for li in soup.select("li.addetailslist--detail, #viewad-details li"):
        val_el = li.select_one(".addetailslist--detail--value, span")
        if not val_el:
            continue
        vrijednost = val_el.get_text(" ", strip=True)
        oznaka = li.get_text(" ", strip=True).replace(vrijednost, "").strip(" :")
        if oznaka and vrijednost:
            polja[oznaka.lower()] = vrijednost
    rez = {}
    for kljuc, oznake in (("marka", ["marke"]), ("model", ["modell"]),
                          ("ez", ["erstzulassung", "erstzulassungsjahr"]),
                          ("km", ["kilometerstand"]), ("gorivo", ["kraftstoffart"]),
                          ("snaga", ["leistung"])):
        for o in oznake:
            if o in polja:
                rez[kljuc] = polja[o]
                break
    return rez


def je_svjez(datum):
    """Novopostavljen = 'Heute' ili 'Gestern'. Ako datum ne piše, uzimamo da jeste."""
    if not datum:
        return True
    d = datum.lower()
    return "heute" in d or "gestern" in d


def izgleda_blokirano(status, html_tekst):
    if status in (0, 403, 429, 503):
        return True
    t = html_tekst.lower()
    if "article" not in t and ("captcha" in t or "zugriff" in t or "access denied" in t):
        return True
    return False


# ---------------------------------------------------------------- skeniranje

def skeniraj(con, rucno=False):
    lock = zakljucaj("skeniranje")
    if not lock:
        return "Skeniranje već radi, sačekaj."

    max_c = int(uzmi(con, "max_cijena"))
    min_g = int(uzmi(con, "min_godiste"))
    inicijalizovane = set(json.loads(uzmi(con, "inicijalizovane")))
    lista = rijeci(con)

    poslano, novih_ukupno, blokova = 0, 0, 0
    za_slanje = []
    for i, rijec in enumerate(lista):
        if i:
            time.sleep(random.uniform(4, 10))
        prva_put = rijec not in inicijalizovane
        for strana in (1, 2):
            status, html_tekst = pretrazi(con, rijec, max_c, strana)
            if izgleda_blokirano(status, html_tekst):
                print(f"[{rijec}] strana {strana}: blokirano / greška (status {status})")
                if strana == 1:
                    blokova += 1
                break
            oglasi = parsiraj(html_tekst)
            print(f"[{rijec}] strana {strana}: {len(oglasi)} oglasa")
            svi_novi = bool(oglasi)
            for o in oglasi:
                if con.execute("SELECT 1 FROM vidjeni WHERE ad_id=?", (o["id"],)).fetchone():
                    svi_novi = False
                    continue
                con.execute("INSERT OR IGNORE INTO vidjeni VALUES (?,?,?,?,?)", (
                    o["id"], rijec, o["naslov"], o["cijena"], datetime.now().isoformat(timespec="minutes")))
                if prva_put:
                    continue  # prvo pokretanje za ovu riječ: samo zapamti, ne šalji
                if o["topad"] and not je_svjez(o["datum"]):
                    continue
                if not je_svjez(o["datum"]):
                    continue
                if je_otkupljivac(con, o):
                    continue
                if o["cijena"] is not None and o["cijena"] > max_c:
                    continue
                if o["godiste"] is not None and o["godiste"] < min_g:
                    continue
                o["rijec"] = rijec
                za_slanje.append(o)
            con.commit()
            # druga strana samo ako je cijela prva strana nova (puno oglasa za sat)
            if prva_put or not svi_novi:
                break
            time.sleep(random.uniform(3, 6))
        if status not in (0, 403, 429, 503):
            inicijalizovane.add(rijec)

    postavi(con, "inicijalizovane", json.dumps(sorted(inicijalizovane), ensure_ascii=False))

    novih_ukupno = len(za_slanje)
    if uzmi(con, "pauza") != "1" or rucno:
        for o in za_slanje[:MAX_PORUKA_PO_SKENU]:
            o["detalji"] = detalji_oglasa(o["url"])
            time.sleep(random.uniform(2, 4))
            posalji_oglas(con, o)
            poslano += 1
            time.sleep(1.2)
        if novih_ukupno > MAX_PORUKA_PO_SKENU:
            posalji(con, f"…i još {novih_ukupno - MAX_PORUKA_PO_SKENU} novih oglasa (prikazano prvih {MAX_PORUKA_PO_SKENU}).")

    # upozorenje o blokadi najviše jednom u 6 sati
    if lista and blokova == len(lista):
        zadnje = float(uzmi(con, "blok_upozorenje") or 0)
        if time.time() - zadnje > 6 * 3600:
            posalji(con, "⚠️ Kleinanzeigen trenutno blokira server, nijedna pretraga nije prošla. "
                         "Pokušavam ponovo svaki sat. Ako ovo traje danima, javi Claudeu.")
            postavi(con, "blok_upozorenje", time.time())

    postavi(con, "posljednje_skeniranje", datetime.now().strftime("%d.%m.%Y %H:%M"))
    postavi(con, "posljednji_broj", novih_ukupno)
    lock.close()

    if blokova == len(lista) and lista:
        return "⚠️ Kleinanzeigen je blokirao sve pretrage."
    return f"Gotovo. Novih oglasa: {novih_ukupno}" + (f" (blokiranih pretraga: {blokova})" if blokova else "")


# ---------------------------------------------------------------- komande

POMOC = """<b>Komande</b>
/status - trenutna podešavanja
/cijena 6000 - maksimalna cijena u €
/godiste 2010 - najstarije godište
/rijeci - spisak riječi za pretragu
/dodaj totalschaden - dodaj riječ
/obrisi defekt - obriši riječ
/blokirane - riječi za otkupljivače (preskaču se)
/blokiraj export - dodaj riječ za preskakanje
/odblokiraj suche - ukloni riječ
/pauza - privremeno ugasi obavještenja
/nastavi - ponovo upali obavještenja
/skeniraj - pretraži odmah"""


def status_tekst(con):
    return (f"<b>Podešavanja</b>\n"
            f"💶 Cijena do: {uzmi(con, 'max_cijena')} €\n"
            f"📅 Godište od: {uzmi(con, 'min_godiste')}\n"
            f"🔎 Riječi: {', '.join(rijeci(con))}\n"
            f"🚫 Preskače otkup: {', '.join(json.loads(uzmi(con, 'blokirane')))}\n"
            f"🔔 Obavještenja: {'PAUZIRANA' if uzmi(con, 'pauza') == '1' else 'uključena'}\n"
            f"🕒 Zadnje skeniranje: {uzmi(con, 'posljednje_skeniranje') or 'još nije'} "
            f"(novih: {uzmi(con, 'posljednji_broj')})\n"
            f"📦 Zapamćenih oglasa: {con.execute('SELECT COUNT(*) FROM vidjeni').fetchone()[0]}")


def obradi(con, chat_id, tekst):
    vlasnik = uzmi(con, "chat_id")
    if not vlasnik:
        if tekst.startswith("/start"):
            postavi(con, "chat_id", chat_id)
            posalji(con, "✅ Bot je povezan sa tobom. Obavještenja o novim udarenim autima "
                         "stižu ovdje.\n\n" + POMOC)
        return
    if str(chat_id) != str(vlasnik):
        tg("sendMessage", chat_id=chat_id, text="Nemaš pristup ovom botu.")
        return

    dijelovi = tekst.strip().split(maxsplit=1)
    kom = dijelovi[0].split("@")[0].lower()
    arg = dijelovi[1].strip() if len(dijelovi) > 1 else ""

    if kom in ("/start", "/pomoc", "/help"):
        posalji(con, POMOC)
    elif kom == "/status":
        posalji(con, status_tekst(con))
    elif kom == "/cijena":
        broj = re.sub(r"[^\d]", "", arg)
        if not broj:
            posalji(con, "Napiši broj, npr. <code>/cijena 6000</code>")
        else:
            postavi(con, "max_cijena", int(broj))
            posalji(con, f"✅ Maksimalna cijena: {int(broj)} €")
    elif kom == "/godiste":
        if not re.fullmatch(r"(19|20)\d{2}", arg):
            posalji(con, "Napiši godinu, npr. <code>/godiste 2010</code>")
        else:
            postavi(con, "min_godiste", int(arg))
            posalji(con, f"✅ Godište od: {arg}")
    elif kom == "/rijeci":
        posalji(con, "🔎 " + ", ".join(rijeci(con)))
    elif kom == "/dodaj":
        r = arg.lower()
        if not r:
            posalji(con, "Napiši riječ, npr. <code>/dodaj totalschaden</code>")
        else:
            lista = rijeci(con)
            if r not in lista:
                lista.append(r)
                postavi(con, "rijeci", json.dumps(lista, ensure_ascii=False))
            posalji(con, f"✅ Dodano: {escape(r)}\nPrvo skeniranje te riječi samo pamti postojeće oglase, "
                         f"a javljaju se novi od tada.")
    elif kom == "/blokirane":
        posalji(con, "🚫 Oglasi sa ovim riječima se preskaču:\n" + ", ".join(json.loads(uzmi(con, "blokirane"))))
    elif kom == "/blokiraj":
        r = arg.lower()
        if not r:
            posalji(con, "Napiši riječ, npr. <code>/blokiraj export</code>")
        else:
            lista = json.loads(uzmi(con, "blokirane"))
            if r not in lista:
                lista.append(r)
                postavi(con, "blokirane", json.dumps(lista, ensure_ascii=False))
            posalji(con, f"✅ Preskačem oglase sa: {escape(r)}")
    elif kom == "/odblokiraj":
        lista = [x for x in json.loads(uzmi(con, "blokirane")) if x != arg.lower()]
        postavi(con, "blokirane", json.dumps(lista, ensure_ascii=False))
        posalji(con, "✅ Preskače: " + ", ".join(lista))
    elif kom == "/obrisi":
        lista = [x for x in rijeci(con) if x != arg.lower()]
        postavi(con, "rijeci", json.dumps(lista, ensure_ascii=False))
        posalji(con, "✅ Riječi: " + ", ".join(lista))
    elif kom == "/pauza":
        postavi(con, "pauza", "1")
        posalji(con, "⏸ Obavještenja pauzirana. /nastavi za uključivanje.")
    elif kom == "/nastavi":
        postavi(con, "pauza", "0")
        posalji(con, "▶️ Obavještenja uključena.")
    elif kom == "/skeniraj":
        posalji(con, "🔄 Skeniram, traje 1-2 minute…")
        posalji(con, skeniraj(con, rucno=True))
    else:
        posalji(con, "Ne razumijem.\n\n" + POMOC)


def komande(con):
    lock = zakljucaj("komande")
    if not lock:
        return
    offset = int(uzmi(con, "tg_offset") or 0)
    r = tg("getUpdates", offset=offset, timeout=0)
    if not r or not r.get("ok"):
        lock.close()
        return
    for u in r.get("result", []):
        postavi(con, "tg_offset", u["update_id"] + 1)
        poruka = u.get("message") or {}
        tekst = poruka.get("text", "")
        chat_id = (poruka.get("chat") or {}).get("id")
        if tekst and chat_id:
            try:
                obradi(con, chat_id, tekst)
            except Exception as e:
                print(f"Greška u komandi '{tekst}': {e}")
    lock.close()


# ---------------------------------------------------------------- test

def test(con):
    rijec = sys.argv[2] if len(sys.argv) > 2 else "unfall"
    status, html_tekst = pretrazi(con, rijec, int(uzmi(con, "max_cijena")))
    print("URL:", url_pretrage(rijec, int(uzmi(con, "max_cijena")), 1, uzmi(con, "samo_ponude") == "1"))
    print("Status:", status, "| veličina:", len(html_tekst))
    (BASE / "zadnja_stranica.html").write_text(html_tekst, encoding="utf-8")
    if izgleda_blokirano(status, html_tekst):
        print("❌ Izgleda da je server blokiran.")
        return
    oglasi = parsiraj(html_tekst)
    print(f"Pronađeno oglasa: {len(oglasi)}\n")
    for o in oglasi[:10]:
        otk = je_otkupljivac(con, o)
        print(f"- {o['naslov'][:60]}" + (f"   [OTKUP: {otk} - preskače se]" if otk else ""))
        print(f"  {o['cijena_tekst']} | EZ {o['godiste']} | {o['km']} | {o['mjesto']} | {o['datum']}"
              f"{' | TOPAD' if o['topad'] else ''}")
        print(f"  slika: {'da' if o['slika'] else 'NE'} | {o['url'][:80]}")
    if oglasi:
        print("\nDetalji prvog oglasa:", detalji_oglasa(oglasi[0]["url"]) or "nisu pronađeni")
    if not oglasi:
        (BASE / "zadnja_stranica.html").write_text(html_tekst, encoding="utf-8")
        print("Nema oglasa. Stranica sačuvana u zadnja_stranica.html za provjeru.")


if __name__ == "__main__":
    radnja = sys.argv[1] if len(sys.argv) > 1 else ""
    con = db()
    if radnja == "skeniraj":
        time.sleep(random.uniform(0, 240))  # da ne ide uvijek u istu sekundu
        print(datetime.now().strftime("%d.%m %H:%M"), skeniraj(con))
    elif radnja == "skeniraj-odmah":
        print(skeniraj(con))
    elif radnja == "komande":
        komande(con)
    elif radnja == "test":
        test(con)
    else:
        print(__doc__)
