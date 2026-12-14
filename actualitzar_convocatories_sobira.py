"""Actualitza la secció del Consell Comarcal del Pallars Sobirà a index.html.

Pedaç de resiliència (2026-12-14, sense aplicar encara al repositori):
- Primer s'intenta la font oficial de seu-e.cat, com fins ara.
- Si seu-e.cat falla (p. ex. verificació Cloudflare), es fa servir com a
  alternativa el CIDO (Dades Obertes de Catalunya, Socrata a2hm-uzyj),
  avisant clarament al log i a la mateixa web que són dades del CIDO i
  que la font oficial no s'ha pogut actualitzar. Els últims documents
  coneguts de seu-e.cat es conserven a la secció, marcats com a anteriors.
- Si totes dues fonts fallen, la web queda com estava i el procés acaba
  amb error (codi 1) perquè es vegi l'avís.
"""
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo
import html
import re
import sys
import requests
from bs4 import BeautifulSoup

URL = "https://www.seu-e.cat/ca/web/ccpallarssobira/govern-obert-i-transparencia/informacio-institucional-i-organitzativa/empleats-publics/convocatories-de-personal"
INDEX = Path("index.html")
# CIDO «Convocatòries de Personal» a Dades Obertes de Catalunya (Socrata).
# Filtre verificat el 2026-12-14: codi_ens 8102650006 = Consell Comarcal
# del Pallars Sobirà. Camps reals: resum, data_pub, data_darrer_anunci,
# termini_presentaci_ (opcional), enlla.url (fitxa CIDO), codi_ens, nom_ens.
# No conté els documents PDF de seu-e.cat: només processos selectius.
CIDO_API = "https://analisi.transparenciacatalunya.cat/resource/a2hm-uzyj.json"
CIDO_CODI_ENS_SOBIRA = "8102650006"
CIDO_DIES = 90  # només processos publicats els últims 90 dies
PATTERN = re.compile(r'<section class="section"><h2>Consell Comarcal del Pallars Sobirà(?:.*?)</section>', re.S)


def avisar(missatge):
    """Avís visible al log i com a anotació de GitHub Actions."""
    print(f"::warning::{missatge}", flush=True)


def consultar_seu_e():
    """Documents de la pàgina oficial, com feia el script original.
    Retorna {url: etiqueta}; llança una excepció si falla."""
    response = requests.get(URL, headers={"User-Agent": "Mozilla/5.0"}, timeout=35)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    if "Convocatòries de personal" not in soup.get_text(" ", strip=True):
        raise RuntimeError("No s'ha identificat la pàgina de convocatòries; no es modifica la web.")

    links = {}
    for a in soup.find_all("a", href=True):
        label = a.get_text(" ", strip=True)
        href = urljoin(response.url, a["href"])
        if urlparse(href).hostname not in ("seu-e.cat", "www.seu-e.cat"):
            continue
        if "/documents/" not in urlparse(href).path:
            continue
        if not label or not re.search(r"bases|decret|convocat|descarrega|selecci[oó]", label, re.I):
            continue
        links[href] = label

    if not links:
        raise RuntimeError("No s'han trobat documents; es conserva la web existent.")
    return links


def consultar_cido():
    """Processos selectius recents del Sobirà des del CIDO.
    Retorna una llista de dicts; llança una excepció si falla."""
    des_de = (datetime.now(ZoneInfo("Europe/Madrid")) - timedelta(days=CIDO_DIES)).date()
    response = requests.get(
        CIDO_API,
        params={
            "codi_ens": CIDO_CODI_ENS_SOBIRA,
            "$where": f"data_pub >= '{des_de.isoformat()}T00:00:00'",
            "$order": "data_pub DESC",
            "$limit": "100",
        },
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=35,
    )
    response.raise_for_status()
    processos = []
    for row in response.json():
        resum = (row.get("resum") or "").strip()
        enllac = ((row.get("enlla") or {}).get("url") or "").strip()
        if not resum or not enllac.startswith("https://"):
            continue
        processos.append({
            "resum": resum,
            "url": enllac,
            "data_pub": (row.get("data_pub") or "")[:10],
            "termini": (row.get("termini_presentaci_") or "")[:10],
        })
    if not processos:
        raise RuntimeError("El CIDO no ha retornat cap procés recent del Pallars Sobirà")
    return processos


def articles_documents(links):
    return "".join(
        '<article><strong>' + html.escape(label) + '</strong><div><small>Document oficial · vigència pendent de verificar</small></div>'
        '<a href="' + html.escape(url, quote=True) + '" target="_blank" rel="noopener noreferrer">Descarregar document</a></article>'
        for url, label in links.items()
    )


def seccio_des_de_seu_e(links):
    return (
        '<section class="section"><h2>Consell Comarcal del Pallars Sobirà '
        '<small>(' + str(len(links)) + ' documents)</small></h2>'
        '<p><small>Documents detectats automàticament. La publicació no implica que el termini estigui obert. '
        '<a href="' + html.escape(URL, quote=True) + '">Comprovar convocatòries i terminis a la font oficial</a>.</small></p>'
        + articles_documents(links) + '</section>'
    )


def seccio_des_de_cido(processos, seccio_actual):
    avui = datetime.now(ZoneInfo("Europe/Madrid")).date().isoformat()
    items = ""
    for proces in processos:
        detall = "Procés selectiu (CIDO)"
        if proces["data_pub"]:
            detall += " · publicat el " + proces["data_pub"]
        detall += " · termini de presentació: " + (proces["termini"] if proces["termini"] else "no consta / pendent de convocatòria")
        items += (
            '<article><strong>' + html.escape(proces["resum"]) + '</strong>'
            '<div><small>' + html.escape(detall) + '</small></div>'
            '<a href="' + html.escape(proces["url"], quote=True) + '" target="_blank" rel="noopener noreferrer">Veure la fitxa al CIDO</a></article>'
        )
    # Conservar els últims documents coneguts de seu-e.cat (només enllaços
    # a documents oficials, per no duplicar els articles del CIDO en
    # execucions següents amb la font alternativa).
    anteriors = "".join(
        article for article in re.findall(r"<article>.*?</article>", seccio_actual, re.S)
        if "seu-e.cat" in article and "/documents/" in article
    )
    bloc_anteriors = ""
    if anteriors:
        bloc_anteriors = (
            '<p><small>Documents anteriors de la font oficial (no actualitzats):</small></p>'
            + anteriors
        )
    return (
        '<section class="section"><h2>Consell Comarcal del Pallars Sobirà '
        '<small>(' + str(len(processos)) + ' processos al CIDO)</small></h2>'
        '<p><small>⚠ La font oficial de seu-e.cat no s\'ha pogut consultar; '
        'aquestes dades provenen del CIDO (Dades Obertes de Catalunya) i poden no estar actualitzades '
        'respecte a la font oficial (consulta del ' + avui + '). La publicació no implica que el termini estigui obert. '
        '<a href="' + html.escape(URL, quote=True) + '">Comprovar convocatòries i terminis a la font oficial</a>.</small></p>'
        + items + bloc_anteriors + '</section>'
    )


def main():
    current = INDEX.read_text(encoding="utf-8")
    match = PATTERN.search(current)
    if not match:
        raise RuntimeError("No s'ha trobat la secció de Sobirà a index.html; s'atura per seguretat.")
    seccio_actual = match.group(0)

    try:
        links = consultar_seu_e()
    except Exception as error:
        avisar(f"La font oficial de seu-e.cat ha fallat: {error}")
        links = None

    if links is not None:
        print("Documents identificats:", len(links))
        for url, label in links.items():
            print("-", label, url)
        section = seccio_des_de_seu_e(links)
    else:
        try:
            processos = consultar_cido()
        except Exception as error_cido:
            print(
                f"ERROR: seu-e.cat i el CIDO han fallat ({error_cido}); "
                "es conserva la web existent sense canvis.",
                file=sys.stderr,
            )
            raise SystemExit(1)
        avisar(
            f"S'ha fet servir la font alternativa CIDO per al Pallars Sobirà "
            f"({len(processos)} processos recents); la pàgina oficial de seu-e.cat "
            f"continua sense poder-se consultar."
        )
        for proces in processos:
            print("-", proces["resum"], proces["data_pub"], proces["url"])
        section = seccio_des_de_cido(processos, seccio_actual)

    updated = PATTERN.sub(lambda _: section, current, count=1)
    if updated != current:
        INDEX.write_text(updated, encoding="utf-8")
        print("Secció Sobirà actualitzada.")
    else:
        print("Sense canvis en els documents de Sobirà.")


if __name__ == "__main__":
    main()
