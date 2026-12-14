"""Seguiment dels documents públics dels consells comarcals.
Un document nou no implica una nova oferta ni un termini obert.

Pedaç de resiliència (2026-12-14, sense aplicar encara al repositori):
- Cada font es consulta amb protecció pròpia: si una falla, les altres
  es desen igualment (abans, el bloqueig del Sobirà feia perdre el Jussà).
- Si la pàgina del Pallars Sobirà a seu-e.cat falla, es fa servir com a
  alternativa el CIDO (Dades Obertes de Catalunya, Socrata a2hm-uzyj),
  conservant també els últims documents coneguts de seu-e.cat.
- Si una font falla i no hi ha alternativa, es conserva l'últim estat
  conegut i queda marcat a "fonts_no_actualitzades" dins estat_consells.json.
- El procés acaba bé (codi 0) si almenys una font funciona (directa o
  alternativa); només falla si totes les fonts fallen.
"""
import asyncio
import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright

STATE = Path("estat_consells.json")
MAX_ITEMS = 500
NOM_SOBIRA = "Consell Comarcal del Pallars Sobirà"
# CIDO «Convocatòries de Personal» a Dades Obertes de Catalunya (Socrata).
# Filtre verificat el 2026-12-14: codi_ens 8102650006 = Consell Comarcal
# del Pallars Sobirà. Camps reals: resum, data_pub, data_darrer_anunci,
# termini_presentaci_ (opcional), enlla.url (fitxa CIDO), codi_ens, nom_ens.
# No conté els documents PDF de seu-e.cat: només processos selectius.
CIDO_API = "https://analisi.transparenciacatalunya.cat/resource/a2hm-uzyj.json"
CIDO_CODI_ENS_SOBIRA = "8102650006"
CIDO_DIES = 90  # només processos publicats els últims 90 dies


def avisar(missatge):
    """Avís visible al log i com a anotació de GitHub Actions."""
    print(f"::warning::{missatge}", flush=True)


def consultar_cido_sobira():
    """Processos selectius recents del Sobirà des del CIDO, en el mateix
    format que els documents de seu-e.cat. Llança una excepció si falla."""
    des_de = (datetime.now(ZoneInfo("Europe/Madrid")) - timedelta(days=CIDO_DIES)).date()
    params = {
        "codi_ens": CIDO_CODI_ENS_SOBIRA,
        "$where": f"data_pub >= '{des_de.isoformat()}T00:00:00'",
        "$order": "data_pub DESC",
        "$limit": "100",
    }
    url = CIDO_API + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=35) as response:
        rows = json.load(response)
    items = {}
    for row in rows:
        resum = (row.get("resum") or "").strip()
        enllac = ((row.get("enlla") or {}).get("url") or "").strip()
        if not resum or not enllac.startswith("https://"):
            continue
        data_pub = (row.get("data_pub") or "")[:10]
        titol = f"[CIDO] {resum}" + (f" ({data_pub})" if data_pub else "")
        items.setdefault(enllac, {"titol_document": titol, "url": enllac})
    if not items:
        raise RuntimeError("El CIDO no ha retornat cap procés recent del Pallars Sobirà")
    return sorted(items.values(), key=lambda x: x["url"])


async def consultar_font(browser, source):
    """Documents d'una font, com feia el script original. Llança si falla."""
    page = await browser.new_page(locale="ca-ES")
    try:
        resp = await page.goto(source["url"], wait_until="domcontentloaded", timeout=60000)
        if resp is None or resp.status != 200:
            raise RuntimeError(f"Error HTTP a {source['nom']}: {resp.status if resp else 'cap resposta'}")
        await page.wait_for_timeout(4000)
        print("URL final:", page.url, flush=True)
        print("Títol pàgina:", await page.title(), flush=True)
        print("Total enllaços:", await page.locator("a[href]").count(), flush=True)
        print("Enllaços PDF:", await page.locator("a[href*='.pdf']").count(), flush=True)
        raw = await page.locator("a[href]").evaluate_all("""links => links.map(a => ({
            title: (a.innerText || '').replace(/\\s+/g, ' ').trim(),
            url: a.href.split('#')[0].split('?')[0]
        })).filter(x => x.title && (x.url.toLowerCase().endsWith('.pdf') || x.url.toLowerCase().includes('/documents/')))""")
        unique = {}
        for item in raw:
            if not item["url"].startswith("https://"):
                continue
            unique.setdefault(item["url"], {"titol_document": item["title"], "url": item["url"]})
        if not unique or len(unique) > MAX_ITEMS:
            raise RuntimeError(f"Nombre inesperat de documents a {source['nom']}: {len(unique)}")
        print(source["nom"], "documents trobats:", len(unique))
        return sorted(unique.values(), key=lambda x: x["url"])
    finally:
        await page.close()


async def main():
    with open("fonts.json", encoding="utf-8") as f:
        sources = [x for x in json.load(f)["fonts"] if x["nom"].startswith("Consell Comarcal")]
    old = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"fonts": {}}
    baseline = not STATE.exists()
    snapshots = {}
    errors = {}
    fallbacks = {}
    fonts_ok = 0
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        for source in sources:
            nom = source["nom"]
            try:
                snapshots[nom] = await consultar_font(browser, source)
                fonts_ok += 1
            except Exception as error:
                errors[nom] = str(error)
                avisar(f"La font {nom} ha fallat: {error}")
                if nom == NOM_SOBIRA:
                    # Alternativa: processos del CIDO, conservant també els
                    # últims documents coneguts de seu-e.cat.
                    try:
                        cido = consultar_cido_sobira()
                        anteriors = old.get("fonts", {}).get(nom, [])
                        combinats = {x["url"]: x for x in anteriors}
                        combinats.update({x["url"]: x for x in cido})
                        snapshots[nom] = sorted(combinats.values(), key=lambda x: x["url"])
                        fallbacks[nom] = "CIDO (Dades Obertes de Catalunya, Socrata a2hm-uzyj)"
                        fonts_ok += 1
                        avisar(
                            f"S'ha fet servir la font alternativa CIDO per al Pallars Sobirà "
                            f"({len(cido)} processos recents); la pàgina oficial de seu-e.cat "
                            f"continua sense poder-se consultar."
                        )
                    except Exception as error_cido:
                        avisar(f"La font alternativa CIDO també ha fallat: {error_cido}")
                if nom not in snapshots:
                    # Conservar l'últim estat conegut, marcat com a no actualitzat.
                    snapshots[nom] = old.get("fonts", {}).get(nom, [])
                    avisar(f"Es conserva l'últim estat conegut de {nom} (no actualitzat).")
        await browser.close()

    for name, current in snapshots.items():
        previous = {x["url"] for x in old.get("fonts", {}).get(name, [])}
        added = [x for x in current if x["url"] not in previous]
        print("\nFont:", name)
        if name in fallbacks:
            print("Font alternativa feta servir:", fallbacks[name])
        if name in errors and name not in fallbacks:
            print("NO ACTUALITZADA en aquesta execució:", errors[name])
        print("Documents nous respecte a la consulta anterior:", "línia base inicial" if baseline else len(added))
        if not baseline:
            for item in added:
                print("DOCUMENT NOU (NO ÉS NECESSÀRIAMENT UNA OFERTA):", item["titol_document"], item["url"])
    STATE.write_text(json.dumps({
        "consultat_el": datetime.now(ZoneInfo("Europe/Madrid")).isoformat(),
        "avis": "Documents detectats; no s'ha validat que siguin places noves o amb inscripció oberta.",
        "fonts": snapshots,
        "fonts_no_actualitzades": {nom: errors[nom] for nom in errors if nom not in fallbacks},
        "fonts_fallback": fallbacks,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Estat dels consells desat; index.html no modificat.")
    if fonts_ok == 0:
        print("ERROR: totes les fonts han fallat; s'ha conservat l'estat anterior.", file=sys.stderr)
        raise SystemExit(1)


asyncio.run(main())
