#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
generate_checklist.py
=====================

Génère un PDF A4 imprimable de checklist collectionneur pour l'extension
Dragon Ball Super Card Game Masters BT30 « Three Glorious Fighters ».

- Récupère automatiquement la liste officielle des cartes depuis le site Bandai.
- Télécharge les vraies miniatures (avec cache disque).
- Produit un PDF A4 portrait avec, pour chaque carte :
    case à cocher · miniature · numéro · nom · rareté.

Usage :
    python generate_checklist.py
        [--force-refresh]    # ignore le cache JSON des données
        [--no-playwright]    # désactive le fallback navigateur headless

Sortie : checklist_BT30_three_glorious_fighters.pdf
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image  # noqa: F401  (importé pour vérifier que la lib est dispo)
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas


# ---------------------------------------------------------------------------
# Configuration générale
# ---------------------------------------------------------------------------

# URL officielle de la page de recherche pour le set BT30 (catégorie 461030).
SET_URL = (
    "https://www.dbs-cardgame.com/europe-fr/cartes/"
    "?category=461030&search=true"
)
BASE_URL = "https://www.dbs-cardgame.com"

# Fichier PDF de sortie.
OUTPUT_PDF = "checklist_BT30_three_glorious_fighters.pdf"

# Dossiers et fichiers de cache (évite de re-scraper / re-télécharger).
CACHE_DIR = Path("cache_bt30")
IMAGE_CACHE_DIR = CACHE_DIR / "images"
DATA_CACHE_FILE = CACHE_DIR / "cards.json"

# En-têtes HTTP imitant un navigateur récent.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
HTTP_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
    "Referer": "https://www.dbs-cardgame.com/europe-fr/cartes/",
}

# Mise en page PDF (A4 portrait : 210 × 297 mm).
CARDS_PER_ROW = 3            # nombre de cartes par ligne
ROWS_PER_PAGE = 9            # nombre de lignes par page
THUMB_HEIGHT_MM = 22         # hauteur de la miniature en mm
MARGIN_X_MM = 12
MARGIN_Y_MM = 15

# Configuration du logging (sortie console lisible).
logging.basicConfig(
    level=logging.INFO,
    format="[%(levelname)s] %(message)s",
)
log = logging.getLogger("checklist")


# ---------------------------------------------------------------------------
# Étape 1 — Récupération des données (numéro, nom, rareté, image)
# ---------------------------------------------------------------------------

def fetch_cards_via_requests() -> Optional[list[dict]]:
    """Essaie de récupérer la page en HTTP simple avec ``requests``.

    Si Bandai retourne un HTML statique exploitable, on l'utilise.
    Sinon (rendu JavaScript), on retourne ``None`` pour basculer
    sur Playwright.
    """
    log.info("Tentative de récupération via requests (HTTP simple)...")
    session = requests.Session()
    session.headers.update(HTTP_HEADERS)
    try:
        resp = session.get(SET_URL, timeout=30)
        resp.raise_for_status()
    except requests.RequestException as exc:
        log.warning("Échec de la requête HTTP : %s", exc)
        return None

    cards = parse_card_list(resp.text)
    if not cards:
        log.info(
            "Le HTML brut ne contient pas la liste des cartes "
            "(probable rendu JavaScript)."
        )
        return None
    log.info("%d cartes trouvées via requests.", len(cards))
    return cards


def fetch_cards_via_playwright() -> list[dict]:
    """Charge la page dans un Chromium headless via Playwright.

    On attend que la liste se rende, on défile pour déclencher
    tout chargement différé, puis on parse le DOM final.
    """
    try:
        # Import paresseux : Playwright reste optionnel à l'installation.
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.error(
            "Playwright n'est pas installé. Lance :\n"
            "    pip install playwright\n"
            "    playwright install chromium"
        )
        sys.exit(1)

    log.info("Lancement de Playwright (Chromium headless)...")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        ctx = browser.new_context(user_agent=USER_AGENT, locale="fr-FR")
        page = ctx.new_page()
        page.goto(SET_URL, wait_until="domcontentloaded", timeout=60_000)

        # Attente d'un sélecteur connu de la liste des cartes.
        # On reste tolérant : Bandai change parfois les classes.
        possible_selectors = [
            ".cardlist .cardlist_data",
            ".cardlist li",
            "li.cardlist_data",
            "[data-cardno]",
            ".card_list_item",
        ]
        for sel in possible_selectors:
            try:
                page.wait_for_selector(sel, timeout=8_000)
                log.info("Sélecteur détecté : %s", sel)
                break
            except Exception:
                continue

        # Défilement pour forcer le chargement différé (lazy-loading).
        last_height = 0
        for _ in range(25):
            page.mouse.wheel(0, 10_000)
            page.wait_for_timeout(600)
            new_height = page.evaluate("document.body.scrollHeight")
            if new_height == last_height:
                break
            last_height = new_height

        # Si un bouton « Plus de résultats » existe, on le clique en boucle.
        for _ in range(20):
            try:
                btn = page.query_selector(
                    "button.more, .load_more, .more_button, #morebtn"
                )
                if not btn or not btn.is_visible():
                    break
                btn.click()
                page.wait_for_timeout(700)
            except Exception:
                break

        html = page.content()
        browser.close()

    cards = parse_card_list(html)
    if not cards:
        log.error(
            "Aucune carte détectée même après rendu JavaScript. "
            "La structure HTML de Bandai a peut-être changé."
        )
        # On dump le HTML pour le debug.
        debug_path = CACHE_DIR / "debug_page.html"
        debug_path.write_text(html, encoding="utf-8")
        log.error("HTML brut sauvegardé dans %s pour analyse.", debug_path)
        sys.exit(1)
    log.info("%d cartes récupérées via Playwright.", len(cards))
    return cards


def parse_card_list(html: str) -> list[dict]:
    """Extrait depuis le HTML : numéro, nom, rareté, URL image.

    On accepte plusieurs structures DOM possibles (Bandai en change
    régulièrement).
    """
    soup = BeautifulSoup(html, "html.parser")

    # Liste des conteneurs « carte » possibles.
    items = (
        soup.select(".cardlist .cardlist_data")
        or soup.select(".cardlist li")
        or soup.select("li.cardlist_data")
        or soup.select(".card_list_item")
        or soup.select("[data-cardno]")
    )

    cards: list[dict] = []
    for it in items:
        img = it.find("img")
        if img is None:
            continue
        src = (
            img.get("data-src")
            or img.get("data-original")
            or img.get("src")
            or ""
        )
        if not src:
            continue
        img_url = urljoin(BASE_URL, src)

        number = (
            (it.get("data-cardno") or "").strip()
            or _txt(it.select_one(".cardno, .card_no, .number, .num"))
            or _extract_number_from_url(img_url)
        )
        name = (
            _txt(it.select_one(".cardname, .card_name, .name, .ttl"))
            or (img.get("alt") or "").strip()
        )
        rarity = (
            _txt(it.select_one(".rarity, .cardrarity, .rare"))
            or _extract_rarity_from_url(img_url)
        )

        if not number:
            # Sans numéro on ne sait pas trier ni identifier la carte.
            continue

        cards.append({
            "number": number.strip().upper(),
            "name": name.strip(),
            "rarity": rarity.strip().upper(),
            "image_url": img_url,
        })

    # Dédoublonnage : une même carte peut apparaître plusieurs fois
    # (versions alternatives) ; on garde la première occurrence par numéro.
    seen: set[str] = set()
    unique: list[dict] = []
    for c in cards:
        if c["number"] in seen:
            continue
        seen.add(c["number"])
        unique.append(c)
    return unique


def _txt(el) -> str:
    """Texte propre d'un élément BeautifulSoup (ou chaîne vide)."""
    return el.get_text(strip=True) if el else ""


def _extract_number_from_url(url: str) -> str:
    """Tente d'extraire BTxx-yyy depuis le nom de fichier image."""
    m = re.search(r"(BT\d+-\d+(?:_[A-Z0-9]+)?)", url, re.IGNORECASE)
    return m.group(1) if m else ""


def _extract_rarity_from_url(url: str) -> str:
    """Tente d'extraire la rareté (suffixe après l'underscore)."""
    m = re.search(r"BT\d+-\d+_([A-Z0-9]+)", url, re.IGNORECASE)
    return m.group(1) if m else ""


# ---------------------------------------------------------------------------
# Étape 2 — Téléchargement des miniatures (avec cache)
# ---------------------------------------------------------------------------

def download_image(url: str, session: requests.Session) -> Optional[Path]:
    """Télécharge une image dans ``IMAGE_CACHE_DIR`` si absente.

    Le nom de fichier est dérivé d'un hash de l'URL pour éviter
    les collisions et caractères spéciaux. Retourne ``None`` si tous
    les essais échouent.
    """
    IMAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fname = hashlib.sha1(url.encode("utf-8")).hexdigest()
    ext = os.path.splitext(urlparse(url).path)[1].lower() or ".png"
    if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        ext = ".png"
    path = IMAGE_CACHE_DIR / f"{fname}{ext}"

    # Cache hit : on garde l'image existante si elle n'est pas vide.
    if path.exists() and path.stat().st_size > 0:
        return path

    # Stratégie de retry avec backoff exponentiel.
    for attempt in range(3):
        try:
            r = session.get(url, timeout=30)
            r.raise_for_status()
            # Garde-fou : on vérifie qu'on a bien reçu une image.
            if not r.headers.get("Content-Type", "").lower().startswith("image"):
                log.warning("Contenu non-image pour %s, on ignore.", url)
                return None
            path.write_bytes(r.content)
            return path
        except requests.RequestException as exc:
            log.warning(
                "Échec téléchargement %s (essai %d/3) : %s",
                url, attempt + 1, exc,
            )
            time.sleep(2 ** attempt)
    return None


# ---------------------------------------------------------------------------
# Étape 3 — Génération du PDF
# ---------------------------------------------------------------------------

def natural_sort_key(card: dict):
    """Clé de tri naturel : BT30-001 < BT30-002 < … < BT30-100."""
    num = card.get("number", "")
    m = re.match(r"([A-Z]+\d*)-(\d+)", num, re.IGNORECASE)
    if m:
        return (m.group(1).upper(), int(m.group(2)), num)
    return (num, 0, num)


def generate_pdf(cards: list[dict], out_path: str) -> None:
    """Construit le PDF A4 portrait à partir de la liste de cartes."""
    cards = sorted(cards, key=natural_sort_key)

    c = canvas.Canvas(out_path, pagesize=A4)
    page_w, page_h = A4
    margin_x = MARGIN_X_MM * mm
    margin_y = MARGIN_Y_MM * mm
    thumb_h = THUMB_HEIGHT_MM * mm

    # Géométrie d'une cellule (= une carte).
    usable_w = page_w - 2 * margin_x
    cell_w = usable_w / CARDS_PER_ROW
    cell_h = thumb_h + 6 * mm  # miniature + métadonnées
    grid_top = page_h - margin_y - 14 * mm  # sous le titre

    per_page = CARDS_PER_ROW * ROWS_PER_PAGE
    total_pages = max(1, (len(cards) + per_page - 1) // per_page)

    def draw_header(page_num: int) -> None:
        """En-tête + pied de page sur la page courante."""
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 15)
        c.drawString(
            margin_x, page_h - margin_y,
            "Checklist - BT30 Three Glorious Fighters",
        )
        c.setFont("Helvetica", 9)
        c.setFillColor(colors.grey)
        c.drawString(
            margin_x, page_h - margin_y - 5 * mm,
            f"Dragon Ball Super Card Game Masters - {len(cards)} cartes",
        )
        # Pied de page : pagination.
        c.setFont("Helvetica", 8)
        c.drawRightString(
            page_w - margin_x, margin_y / 2,
            f"Page {page_num}/{total_pages}",
        )
        c.setFillColor(colors.black)

    # On dessine carte par carte.
    for idx, card in enumerate(cards):
        slot = idx % per_page
        page_num = idx // per_page + 1

        if slot == 0:
            if idx > 0:
                c.showPage()
            draw_header(page_num)

        row = slot // CARDS_PER_ROW
        col = slot % CARDS_PER_ROW
        x = margin_x + col * cell_w
        y = grid_top - (row + 1) * cell_h

        draw_card_slot(c, card, x, y, cell_w, cell_h, thumb_h)

    c.save()
    log.info("PDF généré : %s", out_path)


def draw_card_slot(
    c: canvas.Canvas,
    card: dict,
    x: float,
    y: float,
    w: float,
    h: float,
    thumb_h: float,
) -> None:
    """Dessine une cellule « carte » : checkbox + miniature + texte."""
    pad = 2 * mm

    # 1. Case à cocher (carré vide, coin haut-gauche).
    box = 4 * mm
    c.setStrokeColor(colors.black)
    c.setLineWidth(0.7)
    c.rect(x + pad, y + h - pad - box, box, box, stroke=1, fill=0)

    # 2. Miniature (ratio des cartes DBS ≈ 5:7 → largeur ≈ 0,72 × hauteur).
    img_path = card.get("local_image")
    img_x = x + pad + box + 2 * mm
    img_y = y + (h - thumb_h) / 2
    thumb_w = thumb_h * 0.72  # placeholder en cas d'échec image

    if img_path and Path(img_path).exists():
        try:
            img = ImageReader(str(img_path))
            iw, ih = img.getSize()
            ratio = iw / ih if ih else 0.72
            draw_w = thumb_h * ratio
            c.drawImage(
                img, img_x, img_y,
                width=draw_w, height=thumb_h,
                preserveAspectRatio=True, mask="auto",
            )
            thumb_w = draw_w
        except Exception as exc:
            log.warning("Image illisible (%s) : %s", img_path, exc)
            _draw_image_placeholder(c, img_x, img_y, thumb_w, thumb_h)
    else:
        _draw_image_placeholder(c, img_x, img_y, thumb_w, thumb_h)

    # 3. Métadonnées texte à droite de la miniature.
    text_x = img_x + thumb_w + 2.5 * mm
    text_top = y + h - pad - 2 * mm

    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(text_x, text_top - 1 * mm, card.get("number", "") or "—")

    c.setFont("Helvetica", 7.2)
    name = (card.get("name") or "").strip()
    if name:
        # On tronque les noms très longs pour ne pas déborder.
        max_len = 26
        if len(name) > max_len:
            name = name[: max_len - 1] + "…"
        c.drawString(text_x, text_top - 4.5 * mm, name)

    rarity = (card.get("rarity") or "").strip()
    if rarity:
        c.setFont("Helvetica-Oblique", 6.8)
        c.setFillColor(colors.grey)
        c.drawString(text_x, text_top - 8 * mm, rarity)
        c.setFillColor(colors.black)

    # 4. Séparateur léger en bas de cellule (style checklist).
    c.setStrokeColor(colors.lightgrey)
    c.setLineWidth(0.3)
    c.line(x + pad, y + 0.5 * mm, x + w - pad, y + 0.5 * mm)


def _draw_image_placeholder(
    c: canvas.Canvas, x: float, y: float, w: float, h: float
) -> None:
    """Rectangle gris quand la miniature n'a pas pu être téléchargée."""
    c.setFillColor(colors.lightgrey)
    c.setStrokeColor(colors.grey)
    c.rect(x, y, w, h, stroke=1, fill=1)
    c.setFillColor(colors.darkgrey)
    c.setFont("Helvetica", 5)
    c.drawCentredString(x + w / 2, y + h / 2, "no image")
    c.setFillColor(colors.black)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def load_or_fetch_cards(force_refresh: bool, allow_playwright: bool) -> list[dict]:
    """Renvoie la liste de cartes depuis le cache JSON ou via le scraping."""
    if not force_refresh and DATA_CACHE_FILE.exists():
        log.info("Lecture du cache des données : %s", DATA_CACHE_FILE)
        try:
            return json.loads(DATA_CACHE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log.warning("Cache JSON corrompu, on re-scrape.")

    cards = fetch_cards_via_requests()
    if not cards:
        if not allow_playwright:
            log.error(
                "Le HTML est rendu en JavaScript et --no-playwright "
                "a été passé : impossible de continuer."
            )
            sys.exit(1)
        cards = fetch_cards_via_playwright()

    DATA_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_CACHE_FILE.write_text(
        json.dumps(cards, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return cards


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Génère la checklist PDF BT30 Three Glorious Fighters.",
    )
    parser.add_argument(
        "--force-refresh", action="store_true",
        help="Ignore le cache JSON et re-scrape la page Bandai.",
    )
    parser.add_argument(
        "--no-playwright", action="store_true",
        help="Désactive le fallback Playwright (HTTP simple uniquement).",
    )
    parser.add_argument(
        "--output", default=OUTPUT_PDF,
        help=f"Chemin du PDF de sortie (défaut : {OUTPUT_PDF}).",
    )
    args = parser.parse_args()

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    IMAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Données (numéro / nom / rareté / image_url).
    cards = load_or_fetch_cards(
        force_refresh=args.force_refresh,
        allow_playwright=not args.no_playwright,
    )
    if not cards:
        log.error("Aucune carte exploitable : abandon.")
        sys.exit(1)
    log.info("Total : %d cartes uniques.", len(cards))

    # 2. Téléchargement des miniatures (avec cache).
    session = requests.Session()
    session.headers.update(HTTP_HEADERS)
    ok, ko = 0, 0
    for i, card in enumerate(cards, 1):
        path = download_image(card["image_url"], session)
        card["local_image"] = str(path) if path else None
        if path:
            ok += 1
        else:
            ko += 1
        if i % 20 == 0:
            log.info("Images : %d/%d traitées...", i, len(cards))
    log.info("Miniatures : %d téléchargées, %d en échec.", ok, ko)

    # 3. PDF final.
    generate_pdf(cards, args.output)
    log.info("Terminé.")


if __name__ == "__main__":
    main()
