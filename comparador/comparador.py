from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import html
import http.client
import itertools
import json
import logging
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from monitor import (
    fetch_catalog,
    format_price,
    format_value,
    integer,
    iso_now,
    load_config,
    normalize_product,
    shape_catalog_products,
    normalize_text,
    number,
    render_template,
    resolve_path,
    send_whatsapp,
    whatsapp_settings,
    setup_logging,
    utc_now,
)
from catalogos_pdf import LIFE, PDF_STORES, load_items as load_pdf_catalog


SHAPE = "shapetotal"
BYP = "bypharmacon"
ATACADO = "atacadoparaguai"
ATACADO_BR = "atacadobrasil"
# Life Suplementos não tem site: entra pelo catálogo em PDF que alguém manda no grupo (catalogos_pdf.py).
STORES = (SHAPE, BYP, ATACADO, ATACADO_BR, LIFE)
STORE_LABELS = {
    SHAPE: "Shape Total",
    BYP: "ByPharmacon",
    ATACADO: "Atacado Paraguai",
    ATACADO_BR: "Atacado Brasil",
    **{store: info["label"] for store, info in PDF_STORES.items()},
}
# Código de cada produto: prefixo da loja + o número que a própria loja usa (ST-1396, BY-3605, AP-45220, AB-3239).
# Nas lojas de PDF o número é dado por nós e fica fixo para o mesmo produto (LF-12).
CODE_PREFIX = {SHAPE: "ST", BYP: "BY", ATACADO: "AP", ATACADO_BR: "AB", **{store: info["prefixo"] for store, info in PDF_STORES.items()}}
# Lojas cuja lista só traz o que tem estoque: produto que some esgotou, não foi removido.
STORES_HIDING_OUT_OF_STOCK = {ATACADO, ATACADO_BR, *PDF_STORES}
# Faixas de quantidade do Atacado Brasil, na ordem da lista de preços da loja depois do Varejo (1 a 4 un.):
# Varejo+ 5 a 9, Atacado 10 a 49, Atacado+ 50 ou mais.
ATACADO_BR_TIERS = (5, 10, 50)
PANEL_NOTES = [
    "Atacado Brasil cobra por quantidade: o preço comparado é o de 1 a 4 unidades (Varejo). "
    "As faixas de 5+, 10+ e 50+ unidades aparecem logo abaixo do preço; a vitrine do site mostra a de 50+.",
    "No Atacado Brasil, produto sem estoque some da lista da loja; por isso ele aparece aqui como esgotado, não como removido.",
    "Do Atacado Paraguai entram todas as seções da loja menos as de tabacaria e eletrônicos "
    "(Descartável, Pods, Líquidos, Nic Salt, Acessórios, Eletrônicos e Smartphone).",
]
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ComparadorLocal/1.0 (+personal-use)"

DEFAULTS = {
    "bypharmacon_api_url": "https://bypharmacon.com/api/catalog",
    "bypharmacon_fx_url": "https://api.bypharmacon.com/store/fx/current",
    # Chave pública da vitrine, a mesma que o site envia pelo navegador.
    "bypharmacon_publishable_key": "pk_fe5d1274205100ac4ccf1532e9cfe4033759dd9206ae91e96a66b97503e9f9f7",
    # Reais por dólar. null = usar a cotação que cada loja publica no dia.
    "cotacao_fixa": None,
    # true = baixar o catálogo do Shape Total direto do site, sem depender do banco do monitor.
    "fetch_shape_directly": False,
    "database_path": "data/comparador.sqlite3",
    "panel_path": "data/painel.html",
    "matches_path": "correspondencias.json",
    # Catálogos em PDF importados pelo bot (só existem no PC: na coleta do GitHub a pasta não existe e a loja fica de fora).
    "catalogs_path": "data/catalogos",
    "min_score": 0.62,
    # Dias de histórico de preços guardados no banco; o que for mais antigo é apagado.
    "history_days": 90,
    # Queda de preço (em %) que vira mensagem avulsa de PROMO no grupo.
    "promo_drop_percent": 20,
    # Endereço aberto pelo botão "Coletar agora" do painel (na versão publicada, a página do workflow).
    "refresh_url": None,
    "atacado_api_url": "https://atacadoparaguai.com.py/wp-json/wc/store/v1/products",
    # A loja inteira entra, menos estas seções (e as subseções delas): tabacaria e eletrônicos. Assim produto de
    # farmácia posto em Cosméticos, Estética, Perfumes, Lançamentos ou numa seção nova não fica de fora.
    # Lista vazia = só as seções de "atacado_sections".
    "atacado_skip_sections": ["descartavel", "pods", "liquidos", "nic-salt", "acessorios", "eletronicos", "smartphone"],
    # Seções de farmácia do menu: dão a categoria do produto no painel e o dispensam do filtro por nome.
    # "uncategorized" são os produtos que a loja cadastrou sem seção: não aparecem no menu, mas estão à venda.
    "atacado_sections": ["promocoes", "tirzep", "reta", "pept", "anabol", "uncategorized"],
    # Fora dessas seções pode haver item de tabacaria; os que têm uma destas palavras no nome ficam de fora.
    "atacado_skip_words": ["pod", "vape", "juice", "nic", "ignite"],
    # Usado só se as duas listas de seções estiverem vazias: categorias pelo número (832 = PEPT., 1511 = TIRZEP.).
    "atacado_category": "832,1511",
    # A cotação do dia aparece no cabeçalho de qualquer página da loja.
    "atacado_rate_url": "https://atacadoparaguai.com.py/",
    # Site novo (desde 02/11/2026): a lista vem por IDs, em blocos, e já traz a cotação da loja.
    "atacadobrasil_api_url": "https://atacadobrasilpy.com/api/products",
    "atacadobrasil_group": "medicamentos",
    # Página da categoria: traz os IDs de tudo o que tem estoque. Com ela, a coleta faz 1 + (IDs / 100) consultas
    # em vez de varrer todos os números (umas 36 em rajada, que a loja passou a recusar com HTTP 429 em 14/12).
    "atacadobrasil_category_url": "https://atacadobrasilpy.com/categoria/medicamentos",
    # Avisar no WhatsApp as mudanças das outras lojas (o monitor já avisa as do Shape Total).
    "notify_changes": True,
    "max_alert_items": 30,
}

BEST_MARGIN = 0.1
# Diferença de preço tão grande costuma indicar embalagens diferentes, não uma pechincha.
SUSPICIOUS_PRICE_RATIO = 1.6

# Nomes compostos que as lojas escrevem de formas diferentes ("BPC 157", "BPC-157", "BPC157").
COMPOUND_PATTERNS = [
    (r"bpc\W*157", " bpc157 "),
    (r"tb\W*500", " tb500 "),
    (r"ghk\W*cu", " ghkcu "),
    (r"ahk\W*cu", " ahkcu "),
    (r"pt\W*141", " pt141 "),
    (r"cjc\W*1295", " cjc1295 "),
    (r"aod\W*9604", " aod "),
    (r"nad\s*\+", " nad "),
    (r"mots\W*c\b", " motsc "),
    (r"igf\W*1", " igf1 "),
    (r"cbl\W*514", " cbl "),
    (r"176\W*191\s*(aa)?", " "),
    (r"ss\W*31", " ss31 "),
    (r"melanotan\W*2", " melanotan2 "),
    (r"slu\W*pp\W*332", " slupp332 "),
    (r"lr\W*3", " lr3 "),
    (r"ghrp\W*(\d)", r" ghrp\1 "),
]

# Nome comercial ou grafia alternativa -> princípio ativo padronizado.
SYNONYMS: dict[str, tuple[str, ...]] = {
    "decaland": ("nandrolona", "decanoato"),
    "decanbolic": ("nandrolona", "decanoato"),
    "decabolic": ("nandrolona", "decanoato"),
    "deca": ("decanoato",),
    "decano": ("decanoato",),
    "decanoate": ("decanoato",),
    "decanoat": ("decanoato",),
    "nandrolone": ("nandrolona",),
    "npp": ("nandrolona", "fenilpropionato"),
    "nanbolic": ("nandrolona", "fenilpropionato"),
    "fenil": ("fenilpropionato",),
    "phenil": ("fenilpropionato",),
    "phenilpropionato": ("fenilpropionato",),
    "ph": ("fenilpropionato",),
    "durateston": ("testosterona", "mix"),
    "susobolic": ("testosterona", "mix"),
    "dura": ("testosterona", "mix"),
    "sustan": ("testosterona", "mix"),
    "sustanon": ("testosterona", "mix"),
    "testenat": ("testosterona", "enantato"),
    "enanbolic": ("testosterona", "enantato"),
    "enant": ("enantato",),
    "ace": ("acetato",),
    "acet": ("acetato",),
    "acetate": ("acetato",),
    "enanthato": ("enantato",),
    "enanthate": ("enantato",),
    "testoland": ("testosterona", "cipionato"),
    "testolan": ("testosterona", "cipionato"),
    "cypobolic": ("testosterona", "cipionato"),
    "cypionate": ("cipionato",),
    "probolic": ("testosterona", "propionato"),
    "propio": ("propionato",),
    "propionate": ("propionato",),
    "testo": ("testosterona",),
    "masteron": ("drostanolona",),
    "masterbolic": ("drostanolona", "propionato"),
    "masteronbolic": ("drostanolona",),
    "drostenolona": ("drostanolona",),
    "drosta": ("drostanolona",),
    "drost": ("drostanolona",),
    "primobolan": ("metenolona",),
    "primo": ("metenolona",),
    "primogem": ("metenolona",),
    "primogen": ("metenolona",),
    "primobolic": ("metenolona",),
    "primobol": ("metenolona",),
    "methenolone": ("metenolona",),
    "hemogenin": ("oximetalona",),
    "hemogenim": ("oximetalona",),
    "oxitoland": ("oximetalona",),
    "oxybolic": ("oximetalona",),
    "oxandroland": ("oxandrolona",),
    "oxanbolic": ("oxandrolona",),
    "oxandrolone": ("oxandrolona",),
    "anavar": ("oxandrolona",),
    "stanozoland": ("estanozolol",),
    "stanozolol": ("estanozolol",),
    "winstrol": ("estanozolol",),
    "clenbolic": ("clembuterol",),
    "clenbuterol": ("clembuterol",),
    "androlic": ("mesterolona",),
    "provibolic": ("mesterolona",),
    "proviron": ("mesterolona",),
    "turbolic": ("turinabol",),
    "turina": ("turinabol",),
    "nolvabolic": ("tamoxifeno",),
    "flubolic": ("fluoximesterolona",),
    "fluoxymesterone": ("fluoximesterolona",),
    "halotestin": ("fluoximesterolona",),
    "metandrostenolona": ("metandienona",),
    "methandienone": ("metandienona",),
    "diabolic": ("metandienona",),
    "dianabol": ("metandienona",),
    "trenbolic": ("trembolona",),
    "trenbolona": ("trembolona",),
    "trenbolone": ("trembolona",),
    "boldenone": ("boldenona",),
    "bolbolic": ("boldenona",),
    "undecilato": ("undecilenato",),
    "undecanoato": ("undecilenato",),
    "retatrutide": ("retatrutida",),
    # O ByPharmacon escreve só "RETA" (Synedica Reta, TNL Reta, Veltrane Reta).
    "reta": ("retatrutida",),
    "retatrudide": ("retatrutida",),
    "retagen": ("retatrutida",),
    "tirzegen": ("tirzepatida",),
    "tirze": ("tirzepatida",),
    "tirz": ("tirzepatida",),
    "tirzepatide": ("tirzepatida",),
    "mounjaro": ("tirzepatida",),
    "gonadotropina": ("hcg",),
    "gonadotropin": ("hcg",),
    "cotropin": ("hcg",),
    "fragment": ("frag",),
    "fragmentado": ("frag",),
    "ipa": ("ipamorelin",),
    "bremelanotida": ("pt141",),
    "kisspeptin": ("kisspeptina",),
    "zptrop": ("ztrop",),
    "metanolona": ("metenolona",),
    "drostalona": ("drostanolona",),
    "drostanolone": ("drostanolona",),
    "propianate": ("propionato",),
    "cypionato": ("cipionato",),
    "undecylonato": ("undecilenato",),
    "phenylpropionato": ("fenilpropionato",),
    "dynabolan": ("nandrolona", "fenilpropionato"),
    "dynabolon": ("nandrolona", "fenilpropionato"),
    "decaprime": ("nandrolona", "decanoato"),
    "durabolin": ("nandrolona", "decanoato"),
    "decadurabolin": ("nandrolona", "decanoato"),
    "drostoprime": ("drostanolona",),
    "mastogen": ("drostanolona", "propionato"),
    "enaprime": ("testosterona", "enantato"),
    "proprime": ("testosterona", "propionato"),
    "texagen": ("testosterona", "cipionato"),
    "testex": ("testosterona", "cipionato"),
    "testosterone": ("testosterona",),
    "tetosterona": ("testosterona",),
    "parabolan": ("trembolona",),
    "trembo": ("trembolona",),
    "trembolone": ("trembolona",),
    "bolboliic": ("boldenona",),
    "dihydroboldenone": ("dihydroboldenona",),
    "epithalon": ("epitalon",),
    "ephitalon": ("epitalon",),
    "roacotan": ("roacutan",),
    "tirzepen": ("tirzepatida",),
}

STOPWORDS = {
    "de", "do", "da", "em", "com", "para", "the", "and", "por",
    "mg", "ml", "mcg", "ui", "iu", "gr", "comp", "compr", "comprimidos", "comprimido",
    "tab", "tabs", "tablets", "caps", "capsulas", "amp", "ampollas", "ampolas",
    "vial", "viais", "vials", "kit", "depot", "plus", "gold", "pep", "labs", "lab",
    "healthcare", "health", "pharma", "farma", "accion", "prolongada", "inyectable",
    "caneta", "pen", "diluido", "liquido", "aquoso", "po", "polvo", "liofilizado",
    "sales", "tri", "deposteron", "somatropina",
    "agua", "without", "no", "dac", "glp1", "pack", "capsule", "tablets", "xt",
    "peptideo", "peptide", "peptides", "liofilizada", "liofilizado",
}


def to_float(text: str) -> float:
    return float(text.replace(",", "."))


def clean_number(value: float) -> str:
    return f"{value:g}"


# Grafias diferentes da mesma marca.
BRAND_ALIASES = {
    "biogenises": "biogenesis", "biogeneses": "biogenesis", "lander": "landerlan", "musclepharm": "muscle", "veltran": "veltrane",
    "geniqspharma": "geniqs",
}


def brand_key(brand: str) -> str:
    words = re.findall(r"[a-z0-9]+", normalize_text(brand))
    return BRAND_ALIASES.get(words[0], words[0]) if words else ""


def features(item: dict[str, Any]) -> dict[str, Any]:
    """Extrai do nome o que permite reconhecer o mesmo produto em outra loja."""
    text = normalize_text(f"{item['nome']} {item.get('detalhe', '')}")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    for pattern, replacement in COMPOUND_PATTERNS:
        text = re.sub(pattern, replacement, text)

    doses: set[str] = set()
    for value, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(mcg|mg|ui|iu)\b", text):
        amount = to_float(value)
        if unit == "mcg":
            doses.add(clean_number(amount / 1000) + "mg")
        elif unit in ("ui", "iu"):
            doses.add(clean_number(amount) + "ui")
        else:
            doses.add(clean_number(amount) + "mg")
    extra_dose = normalize_text(item.get("dose", "")).replace(",", ".")
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(mcg|mg|ui)?\s*", extra_dose)
    if found:
        amount = to_float(found.group(1))
        unit = found.group(2) or "mg"
        doses.add(clean_number(amount / 1000 if unit == "mcg" else amount) + ("ui" if unit == "ui" else "mg"))

    count = None
    found = re.search(r"(\d+)\s*x\s*(\d+)\s*(?:tab|comp)", text)
    if found:
        count = int(found.group(1)) * int(found.group(2))
    else:
        found = re.search(r"(\d+)\s*(?:comprimidos|compr|comp|tablets|tabs|tab|caps|capsulas)\b", text)
        if found:
            count = int(found.group(1))

    volume = None
    found = re.search(r"(\d+)\s*(amp\w*\.?)?\s*x\s*(\d+(?:\.\d+)?)\s*ml\b", text)
    # "10 amp x 1 ml" e "10x1ml" são 10 ampolas; em "300 x 10ml" o 300 é a dose, e o frasco tem 10 ml.
    if found and (found.group(2) or int(found.group(1)) <= 30):
        volume = int(found.group(1)) * to_float(found.group(3))
    else:
        found = re.search(r"(?<![/\d.])(\d+(?:\.\d+)?)\s*ml\b", text)
        if found:
            volume = to_float(found.group(1))

    quantity = normalize_text(item.get("quantidade", "")).replace(",", ".")
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ml)?\s*", quantity)
    if found:
        if found.group(2):
            volume = volume if volume is not None else to_float(found.group(1))
        elif count is None and "comprim" in normalize_text(item.get("apresentacao", "")):
            count = int(to_float(found.group(1)))

    words = set(re.findall(r"[a-z0-9]+", text))
    presentation = normalize_text(item.get("apresentacao", ""))
    if words & {"caneta", "pen"}:
        form = "caneta"
    elif words & {"diluido", "liquido", "aquoso"} or presentation == "diluido":
        form = "diluido"
    elif words & {"po", "polvo", "vial", "viais", "vials"} or presentation == "liofilizado":
        form = "po"
    else:
        form = None

    pack = None
    for pattern in (r"(\d+)\s*(?:viais|vials?|amp\w*|canetas)\b", r"\b(\d+)\s*x(?=\s*\d)", r"\b(\d+)x\b"):
        found = re.search(pattern, text)
        if found:
            pack = int(found.group(1))
            break

    brand_words = set(re.findall(r"[a-z0-9]+", normalize_text(item.get("marca", ""))))
    tokens: set[str] = set()
    for word in re.findall(r"[a-z][a-z0-9]*", re.sub(r"\d+(?:\.\d+)?\s*(mcg|mg|ui|iu|ml)\b", " ", text)):
        if len(word) < 2 or word in STOPWORDS or word in brand_words or word == "lander":
            continue
        tokens.update(SYNONYMS.get(word, (word,)))

    # A marca cadastrada nem sempre é confiável; a primeira palavra do nome costuma ser a marca.
    brands = {brand_key(item.get("marca", "")), brand_key(item["nome"])} - {""}
    # Onde o nome começa pelo tipo do produto ("Peptídeo ZPHC ..."), só vale a marca cadastrada.
    if item.get("marca_confiavel") and item.get("marca"):
        brands = {brand_key(item["marca"])}

    return {
        "brands": brands,
        "name_words": words,
        "tokens": tokens,
        "doses": doses,
        "count": count,
        "volume": volume,
        "form": form,
        "pack": pack,
    }


def brands_compatible(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return bool(a["brands"] & b["brands"] or a["brands"] & b["name_words"] or b["brands"] & a["name_words"])


def match_score(a: dict[str, Any], b: dict[str, Any]) -> float:
    """0 = produtos diferentes; 1 = mesmo princípio ativo, dose e embalagem."""
    if not a["tokens"] or not b["tokens"] or not brands_compatible(a, b):
        return 0.0
    common = a["tokens"] & b["tokens"]
    if not common:
        return 0.0
    if a["doses"] and b["doses"] and not a["doses"] & b["doses"]:
        return 0.0
    if a["count"] and b["count"] and a["count"] != b["count"]:
        return 0.0
    if a["volume"] and b["volume"] and a["volume"] != b["volume"]:
        return 0.0
    if a["form"] and b["form"] and a["form"] != b["form"]:
        return 0.0
    # Caneta sempre vem escrita no nome: se só um lado diz "caneta", o outro é frasco.
    if (a["form"] == "caneta") != (b["form"] == "caneta"):
        return 0.0
    if a["pack"] and b["pack"] and a["pack"] != b["pack"]:
        return 0.0

    jaccard = len(common) / len(a["tokens"] | b["tokens"])
    overlap = len(common) / min(len(a["tokens"]), len(b["tokens"]))
    names = 0.5 * jaccard + 0.5 * overlap
    if a["doses"] and b["doses"]:
        dose = len(a["doses"] & b["doses"]) / len(a["doses"] | b["doses"])
    else:
        dose = 0.5
    return round(0.7 * names + 0.3 * dose, 3)


Key = tuple[str, str]  # (loja, id do produto)


def load_matches(path: Path) -> tuple[list[list[Key]], set[frozenset[Key]]]:
    """Lê as correções manuais: grupos a forçar e pares a nunca juntar."""
    if not path.exists():
        return [], set()
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)

    def keys(entry: dict[str, Any]) -> list[Key]:
        return [(store, str(entry[store])) for store in STORES if store in entry]

    confirmed = [keys(entry) for entry in data.get("confirmar", [])]
    rejected = {
        frozenset(pair)
        for entry in data.get("rejeitar", [])
        for pair in itertools.combinations(keys(entry), 2)
    }
    return confirmed, rejected


def match_products(
    items_by_store: dict[str, list[dict[str, Any]]],
    confirmed: list[list[Key]],
    rejected: set[frozenset[Key]],
    min_score: float,
) -> list[dict[str, Any]]:
    """Agrupa o mesmo produto entre as lojas; cada grupo tem no máximo um item por loja."""
    items: dict[Key, dict[str, Any]] = {
        (store, item["id"]): item for store, store_items in items_by_store.items() for item in store_items
    }
    item_features = {key: features(item) for key, item in items.items()}
    groups: dict[Key, list[Key]] = {key: [key] for key in items}  # raiz -> membros
    root: dict[Key, Key] = {key: key for key in items}
    link_scores: dict[Key, list[float]] = {key: [] for key in items}
    manual: set[Key] = set()

    def merge(a: Key, b: Key, score: float) -> None:
        keep, drop = root[a], root[b]
        for member in groups[drop]:
            root[member] = keep
        groups[keep].extend(groups.pop(drop))
        link_scores[keep].extend(link_scores.pop(drop) + [score])

    for entry in confirmed:
        present = [key for key in entry if key in items]
        for other in present[1:]:
            if root[present[0]] != root[other]:
                merge(present[0], other, 1.0)
        if len(present) > 1:
            manual.add(root[present[0]])
    manual = {root[key] for key in manual}

    scores: dict[frozenset[Key], float] = {}
    for store_a, store_b in itertools.combinations(items_by_store, 2):
        for item_a in items_by_store[store_a]:
            key_a = (store_a, item_a["id"])
            for item_b in items_by_store[store_b]:
                key_b = (store_b, item_b["id"])
                pair = frozenset((key_a, key_b))
                if pair not in rejected:
                    scores[pair] = match_score(item_features[key_a], item_features[key_b])

    # Um par só vale se for (quase) a melhor opção dos dois lados; evita casar sobras.
    best: dict[tuple[Key, str], float] = {}
    candidates = []
    for pair, score in scores.items():
        if score < min_score:
            continue
        key_a, key_b = sorted(pair)
        candidates.append((score, key_a, key_b))
        best[(key_a, key_b[0])] = max(score, best.get((key_a, key_b[0]), 0))
        best[(key_b, key_a[0])] = max(score, best.get((key_b, key_a[0]), 0))

    automatic: set[Key] = set()
    for score, key_a, key_b in sorted(candidates, key=lambda entry: (-entry[0], entry[1], entry[2])):
        if score < best[(key_a, key_b[0])] - BEST_MARGIN or score < best[(key_b, key_a[0])] - BEST_MARGIN:
            continue
        group_a, group_b = groups[root[key_a]], groups[root[key_b]]
        if root[key_a] == root[key_b] or {key[0] for key in group_a} & {key[0] for key in group_b}:
            continue
        # A ligação A-B não pode arrastar um C incompatível com A (dose ou embalagem diferente).
        if any(scores.get(frozenset((one, other)), 0) <= 0 for one in group_a for other in group_b):
            continue
        merge(key_a, key_b, score)
        automatic.add(root[key_a])
    automatic = {root[key] for key in automatic}

    matches = []
    for group_root, members in groups.items():
        if len(members) < 2:
            continue
        score = min(link_scores[group_root])
        prices = sorted(items[key]["preco"] for key in members)
        if group_root in manual and group_root not in automatic:
            confidence = "confirmada"
        elif prices[0] <= 0 or prices[-1] / prices[0] > SUSPICIOUS_PRICE_RATIO:
            confidence = "baixa"
        else:
            confidence = "alta" if score >= 0.85 else "media"
        matches.append({"itens": {key[0]: items[key] for key in members}, "score": score, "confianca": confidence})
    return matches


def product_code(store: str, number_in_store: Any) -> str:
    return f"{CODE_PREFIX[store]}-{str(number_in_store).strip().upper()}"


def ensure_unique_codes(items: list[dict[str, Any]]) -> None:
    """Dois produtos nunca ficam com o mesmo código: se a loja repetir um número, o segundo ganha um sufixo."""
    seen: dict[str, int] = {}
    for item in sorted(items, key=lambda item: item["id"]):
        code = item.get("codigo") or product_code(item["loja"], item["id"])
        seen[code] = seen.get(code, 0) + 1
        item["codigo"] = code if seen[code] == 1 else f"{code}-{seen[code]}"


def named(item: Any) -> str:
    """Nome do produto com o código na frente, como aparece nas mensagens: "[ST-1396] ACNECUR"."""
    code = item["codigo"] if "codigo" in item.keys() else None
    return f"[{code}] {item['nome']}" if code else item["nome"]


def load_shape_items(monitor_database: Path) -> tuple[list[dict[str, Any]], float]:
    """Lê o catálogo e a cotação que o monitor acabou de salvar, sem consultar o site de novo."""
    if not monitor_database.exists():
        return [], 0.0
    connection = sqlite3.connect(monitor_database)
    rows = connection.execute("SELECT payload FROM current_products").fetchall()
    metadata = dict(connection.execute("SELECT key, value FROM metadata").fetchall())
    connection.close()
    rate = number(json.loads(metadata.get("payload:cotizacion", "0")))
    promos = json.loads(metadata.get("payload:promos", "null")) or []
    daily = json.loads(metadata.get("payload:productosDia", "null")) or []
    black = json.loads(metadata.get("payload:blackFriday", "null")) or []
    return build_shape_items([json.loads(payload) for (payload,) in rows], promos, daily, black), rate


def fetch_shape_items(url: str, timeout: int) -> tuple[list[dict[str, Any]], float]:
    payload = fetch_catalog(url, timeout)
    items = build_shape_items(payload["productos"], payload.get("promos") or [],
                              payload.get("productosDia") or [], payload.get("blackFriday") or [])
    if len(items) < 100:
        raise ValueError(f"Catálogo do Shape Total suspeito: somente {len(items)} produtos.")
    return items, number(payload.get("cotizacion"))


def build_shape_items(products: list[dict[str, Any]], promo_list: list[Any],
                      daily_list: list[Any] | None = None, black_list: list[Any] | None = None) -> list[dict[str, Any]]:
    priced = shape_catalog_products({"productos": products, "promos": promo_list,
                                    "productosDia": daily_list, "blackFriday": black_list})
    items = []
    for product in priced.values():
        stock = {
            "CDE": integer(product.get("stock_cde")),
            "PJ": integer(product.get("stock_pj")),
            "SG": integer(product.get("stock_sg")),
        }
        total = sum(stock.values())
        items.append(
            {
                "loja": SHAPE,
                "id": str(product["id"]),
                "codigo": product_code(SHAPE, product["id"]),
                "nome": product["nombre"],
                "marca": product.get("marca", ""),
                "categoria": product.get("categoria", ""),
                "detalhe": product.get("composicion", ""),
                "apresentacao": product.get("presentacion", ""),
                "quantidade": product.get("qty", ""),
                "dose": product.get("mg", ""),
                "preco": number(product.get("precio")),
                "preco_original": product["precio_catalogo"] if product["precio_catalogo"] > product["precio"] else None,
                "promocao": product.get("promocao", ""),
                "black_friday": bool(product.get("black_friday")),
                "atacado": [],
                "estoque": total,
                "estoque_detalhe": " · ".join(f"{branch} {amount}" for branch, amount in stock.items()),
                "disponivel": total > 0,
                "url": "https://shapetotal.com/black-friday" if product.get("black_friday") else "https://shapetotal.com/",
            }
        )
    return items


def normalize_bypharmacon(product: dict[str, Any]) -> dict[str, Any]:
    price = number(product.get("priceRetail"))
    tiers = [
        {"min": integer(tier.get("min_quantity"), 1), "preco": number(tier.get("amount"))}
        for tier in product.get("priceTiersUSD") or []
        if integer(tier.get("min_quantity"), 1) > 1 and number(tier.get("amount")) != price
    ]
    original = number((product.get("promo_prices") or {}).get("price_a_original"))
    stock = integer(product.get("stock"))
    return {
        "loja": BYP,
        "id": str(product.get("id") or ""),
        "codigo": product_code(BYP, product.get("sku") or str(product.get("id") or "")[-6:]),
        "nome": str(product.get("name") or "").strip(),
        "marca": str(product.get("brand") or "").strip(),
        "categoria": str(product.get("category") or "").strip(),
        "detalhe": "",
        "apresentacao": "",
        "quantidade": "",
        "dose": "",
        "preco": price,
        "preco_original": original if original > price else None,
        "atacado": tiers,
        "estoque": stock,
        "estoque_detalhe": "",
        "disponivel": bool(product.get("inStock")),
        "url": "https://bypharmacon.com/produtos",
    }


def fetch_bypharmacon(url: str, timeout: int) -> list[dict[str, Any]]:
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    if not isinstance(payload, dict) or not isinstance(payload.get("products"), list):
        raise ValueError("Resposta do ByPharmacon não contém a lista 'products'.")
    items = [normalize_bypharmacon(product) for product in payload["products"]]
    items = [item for item in items if item["id"] and item["nome"]]
    if len(items) < 30:
        raise ValueError(f"Catálogo do ByPharmacon suspeito: somente {len(items)} produtos.")
    return items


def normalize_atacado(product: dict[str, Any]) -> dict[str, Any]:
    prices = product.get("prices") or {}
    divisor = 10 ** integer(prices.get("currency_minor_unit"), 2)
    price = number(prices.get("price")) / divisor
    regular = number(prices.get("regular_price")) / divisor
    brands = product.get("brands") or []
    categories = [str(category.get("name") or "") for category in product.get("categories") or []]
    in_stock = bool(product.get("is_in_stock"))
    return {
        "loja": ATACADO,
        "id": str(product.get("id") or ""),
        "codigo": product_code(ATACADO, product.get("id")),
        "nome": html.unescape(str(product.get("name") or "")).replace("–", "-").strip(),
        "marca": html.unescape(str(brands[0].get("name") or "")).strip() if brands else "",
        "categoria": "Estética" if "Estética" in categories else "Farma",
        "detalhe": "",
        "apresentacao": "",
        "quantidade": "",
        "dose": "",
        "preco": price,
        "preco_original": regular if regular > price else None,
        "atacado": [],
        # A loja informa só se há estoque, não a quantidade.
        "estoque": None,
        "estoque_detalhe": "",
        "disponivel": in_stock,
        "url": str(product.get("permalink") or "https://atacadoparaguai.com.py/"),
        "moeda": str(prices.get("currency_code") or ""),
    }


def fetch_atacado(
    url: str,
    category: str,
    timeout: int,
    sections: list[str] | None = None,
    skip_words: list[str] | None = None,
    skip_sections: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Baixa a loja inteira menos as seções de fora; a "rolagem infinita" do site é esta mesma lista, página a página.

    Com "skip_sections", vem tudo o que não está nelas (nem nas subseções delas): produto de farmácia posto numa
    seção qualquer (Cosméticos, Perfumes, Lançamentos) ou numa seção nova também entra. Sem ela, só as seções de
    "sections" (a loja ignora as que estiverem vazias). As páginas são pedidas ao mesmo tempo, porque cada uma leva
    alguns segundos para a loja responder.
    """
    sections = list(sections or [])
    if skip_sections:
        query = f"category={','.join(skip_sections)}&category_operator=not_in"
    else:
        query = f"category={','.join(sections) if sections else category}"

    def fetch_page(page: int) -> tuple[list[dict[str, Any]], int]:
        request = urllib.request.Request(
            f"{url}?{query}&per_page=100&page={page}",
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            total_pages = integer(response.headers.get("X-WP-TotalPages"), 1)
            payload = json.load(response)
        if not isinstance(payload, list):
            raise ValueError("Resposta do Atacado Paraguai não é uma lista de produtos.")
        return payload, total_pages

    products: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        # As duas primeiras páginas saem juntas; página além do fim volta vazia, sem erro.
        first = list(pool.map(fetch_page, (1, 2)))
        total_pages = min(first[0][1], 30)
        rest = list(pool.map(fetch_page, range(3, total_pages + 1)))
    for payload, _ in first + rest:
        products.extend(payload)

    items = {item["id"]: item for item in map(normalize_atacado, products) if item["id"] and item["nome"]}
    skipped = set(skip_words or [])
    for raw in products:
        key = str(raw.get("id"))
        if key not in items:
            continue
        # A seção do menu em que o produto está vira a categoria dele no painel ("TIRZEP.", "PEPT.", "Promoções").
        categories = raw.get("categories") or []
        own = [str(c.get("name") or "").strip() for c in categories if c.get("slug") in sections]
        if own:
            items[key]["categoria"] = " / ".join(sorted(set(own)))
            continue
        # Fora das seções de farmácia (ou sem seção) a loja não garante o que é, então o nome decide se interessa.
        if skipped & set(re.findall(r"[a-z0-9]+", normalize_text(items[key]["nome"]))):
            del items[key]
        elif categories:
            items[key]["categoria"] = " / ".join(sorted({html.unescape(str(c.get("name") or "")).strip() for c in categories}))
        else:
            items[key]["categoria"] = "Sem seção"
    if any(item.pop("moeda") != "USD" for item in items.values()):
        raise ValueError("Atacado Paraguai deixou de informar os preços em dólar.")
    if len(items) < 20:
        raise ValueError(f"Catálogo do Atacado Paraguai suspeito: somente {len(items)} produtos.")
    return list(items.values())


def fetch_atacado_rate(url: str, timeout: int, attempts: int = 3) -> float:
    """Lê a cotação do cabeçalho da página inicial da loja.

    A página é grande (300 KB) e a conexão às vezes cai no meio. A cotação fica no começo, então o pedaço
    que chegou costuma bastar; se não bastar, tenta de novo.
    """
    request = urllib.request.Request(url, headers={"Accept": "text/html", "User-Agent": USER_AGENT})
    failure: Exception = ValueError("Cotação do dia não encontrada na página do Atacado Paraguai.")
    for _ in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                try:
                    body = response.read()
                except http.client.IncompleteRead as exc:
                    failure, body = exc, exc.partial
        except OSError as exc:
            failure = exc
            continue
        page = body.decode("utf-8", errors="replace")
        # Cabeçalho novo (desde 11/2026): <div class="nexo-currency"><span>1 USD</span><strong>R$ 5,75</strong>; e o antigo.
        found = re.search(r"nexo-currency.{0,200}?1\s*USD.{0,120}?R\$\s*(\d+[.,]\d+)", page, re.S) or re.search(
            r"atacado-cotacao-dolar.*?=\s*</span>\s*<strong>\s*(\d+[.,]\d+)", page, re.S
        )
        rate = to_float(found.group(1)) if found else 0.0
        if 1 < rate < 20:
            return rate
    raise failure


def normalize_atacadobrasil(product: dict[str, Any]) -> dict[str, Any]:
    """Produto da API nova, em campos curtos: n nome, b marca, c categoria, g grupo, s SKU, p preços, q estoque."""
    prices = [number(value) for value in product.get("p") or []]
    price = prices[0] if prices else 0.0
    tiers = [
        {"min": minimum, "preco": value}
        for minimum, value in zip(ATACADO_BR_TIERS, prices[1:])
        if value > 0 and value != price
    ]
    original = None
    campaign_price = number(product.get("cp"))
    if campaign_price > 0:
        # A API só devolve cp/cp2 para a campanha vigente. A página do produto confirma:
        # Black Varejo = 1 a 9 un.; Black Atacado (cp2) = 10+ un., sem as faixas normais.
        original = number(product.get("cd")) or price
        price = campaign_price
        wholesale = number(product.get("cp2"))
        tiers = [{"min": 10, "preco": wholesale}] if wholesale > 0 and wholesale != price else []
    stock = integer(product.get("q"))
    sku = str(product.get("s") or "").strip()
    return {
        "loja": ATACADO_BR,
        "id": str(product.get("id") or ""),
        # O SKU é o número que a loja já usava ("B-3239"); aqui vira AB-3239 para não se confundir com o ByPharmacon.
        "codigo": product_code(ATACADO_BR, sku or str(product.get("id") or "")),
        "nome": str(product.get("n") or "").replace("–", "-").strip(),
        "marca": str(product.get("b") or "").strip(),
        "marca_confiavel": True,
        "categoria": str(product.get("g") or product.get("c") or "").strip(),
        "detalhe": "",
        "apresentacao": "",
        "quantidade": "",
        "dose": "",
        # Preço de 1 a 4 unidades (Varejo): o comparável com as outras lojas.
        "preco": price,
        "preco_original": original if original and original > price else None,
        "promocao": str(product.get("cb") or "") if campaign_price > 0 else "",
        "black_friday": campaign_price > 0 and product.get("cs") == "black-friday",
        "atacado": tiers,
        "estoque": stock,
        "estoque_detalhe": "",
        "disponivel": stock > 0,
        "url": f"https://atacadobrasilpy.com/produto/{product.get('slug') or ''}",
    }


ATACADO_BR_BLOCK = 100  # IDs por consulta (a API ignora o que passar disso)
ATACADO_BR_MARGIN = 1000  # na varredura, continua procurando até passar disso além do maior ID achado
# Esperas (segundos) antes de tentar de novo quando a loja responde HTTP 429 (pedidos demais).
ATACADO_BR_RETRY_WAITS = (5, 20, 60)


def atacadobrasil_page_ids(page: str) -> list[int]:
    """IDs dos produtos que a página da categoria traz embutidos (payload do Next.js, "items":[{"id":...}])."""
    pieces = re.findall(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)', page)
    payload = "".join(json.loads(f'"{piece}"') for piece in pieces)
    decoder = json.JSONDecoder()
    ids: list[int] = []
    for found in re.finditer(r'"items":\[', payload):
        try:
            items, _ = decoder.raw_decode(payload, found.end() - 1)
        except ValueError:
            continue
        ids.extend(integer(item.get("id")) for item in items if isinstance(item, dict))
    return sorted({number_id for number_id in ids if number_id > 0})


def fetch_atacadobrasil(
    url: str, group: str, timeout: int, category_url: str | None = None
) -> tuple[list[dict[str, Any]], float]:
    """Catálogo e cotação do site novo do Atacado Brasil.

    A API não lista a loja: devolve os produtos dos IDs pedidos (só os que têm estoque), 100 por consulta, e cada
    resposta traz a cotação da loja ("rate"). Os IDs vêm da página da categoria; se ela falhar, a coleta varre os
    números em sequência até passar com folga do maior ID existente. Os pedidos saem um de cada vez e, se a loja
    responder 429, a coleta espera e tenta de novo.
    """
    def fetch_ids(ids: list[int]) -> tuple[list[dict[str, Any]], float]:
        request = urllib.request.Request(
            f"{url}?ids={','.join(map(str, ids))}", headers={"Accept": "application/json", "User-Agent": USER_AGENT}
        )
        for wait in (*ATACADO_BR_RETRY_WAITS, None):
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    payload = json.load(response)
                break
            except urllib.error.HTTPError as exc:
                if exc.code != 429 or wait is None:
                    raise
                time.sleep(wait)
        if not isinstance(payload, dict) or not isinstance(payload.get("products"), list):
            raise ValueError("Resposta do Atacado Brasil não contém a lista 'products'.")
        return payload["products"], number(payload.get("rate"))

    products: list[dict[str, Any]] = []
    rates: list[float] = []
    page_ids: list[int] = []
    if category_url:
        try:
            request = urllib.request.Request(category_url, headers={"Accept": "text/html", "User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                page_ids = atacadobrasil_page_ids(response.read().decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            page_ids = []
    if len(page_ids) >= 30:
        for first in range(0, len(page_ids), ATACADO_BR_BLOCK):
            found, rate = fetch_ids(page_ids[first:first + ATACADO_BR_BLOCK])
            products.extend(found)
            rates.append(rate)
    else:
        scanned = 0
        while True:
            highest = max((integer(product.get("id")) for product in products), default=0)
            limit = -(-max(3000, highest + ATACADO_BR_MARGIN) // ATACADO_BR_BLOCK) * ATACADO_BR_BLOCK  # múltiplo do bloco
            if scanned >= limit or scanned >= 50_000:
                break
            for start in range(scanned + 1, limit + 1, ATACADO_BR_BLOCK):
                found, rate = fetch_ids(list(range(start, start + ATACADO_BR_BLOCK)))
                products.extend(found)
                rates.append(rate)
            scanned = limit

    wanted = normalize_text(group)
    chosen = [product for product in products if normalize_text(product.get("c") or "") == wanted]
    items = {item["id"]: item for item in map(normalize_atacadobrasil, chosen) if item["id"] and item["nome"]}
    if len(items) < 30:
        raise ValueError(f"Catálogo do Atacado Brasil suspeito: somente {len(items)} produtos em {group}.")
    rate = max(rates, default=0.0)
    return list(items.values()), rate if 1 < rate < 20 else 0.0


def adopt_new_ids(connection: sqlite3.Connection, store: str, items: list[dict[str, Any]]) -> int:
    """Quando a loja troca a numeração interna mas mantém o código, o histórico (e os favoritos) passam para o ID novo.

    A faixa de atacado gravada é apagada na última linha do produto: a loja mudou as faixas junto, e comparar a
    antiga com a nova avisaria "FAIXAS" em todos os produtos. Devolve quantos produtos foram religados.
    """
    adopted = 0
    for item in items:
        code = item.get("codigo")
        if not code:
            continue
        old_ids = [
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT produto_id FROM historico WHERE loja = ? AND codigo = ? AND produto_id != ?",
                (store, code, item["id"]),
            )
        ]
        if not old_ids:
            continue
        marks = ",".join("?" * len(old_ids))
        connection.execute(f"UPDATE historico SET produto_id = ? WHERE loja = ? AND produto_id IN ({marks})", (item["id"], store, *old_ids))
        connection.execute(f"UPDATE favoritos SET produto_id = ? WHERE loja = ? AND produto_id IN ({marks})", (item["id"], store, *old_ids))
        connection.execute(
            "UPDATE historico SET faixas = NULL WHERE id = (SELECT MAX(id) FROM historico WHERE loja = ? AND produto_id = ?)",
            (store, item["id"]),
        )
        adopted += 1
    return adopted


def alert_value(item: dict[str, Any], rate: float) -> str:
    """Valor para os avisos; onde há desconto por quantidade, diz de quantas unidades é cada preço."""
    tiers = item.get("atacado") or []
    if not tiers:
        return format_value(item["preco"], rate)
    best = min(tiers, key=lambda tier: tier["preco"])
    return f"1 un.: {format_value(item['preco'], rate)} · {best['min']}+ un.: {format_price(best['preco'])}"


def fetch_bypharmacon_rate(url: str, publishable_key: str, timeout: int) -> float:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 ComparadorLocal/1.0 (+personal-use)",
            "x-publishable-api-key": publishable_key,
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    rate = number(payload.get("commercial_rate"))
    if payload.get("quote_currency") != "BRL" or rate <= 0:
        raise ValueError("Resposta de câmbio do ByPharmacon sem cotação em reais.")
    return rate


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS historico (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            loja TEXT NOT NULL,
            produto_id TEXT NOT NULL,
            nome TEXT NOT NULL,
            preco REAL NOT NULL,
            disponivel INTEGER NOT NULL,
            visto_em TEXT NOT NULL,
            removido INTEGER NOT NULL DEFAULT 0,
            faixas TEXT,
            codigo TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_historico_produto ON historico(loja, produto_id, id);
        CREATE TABLE IF NOT EXISTS alertas_pendentes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            resumo TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS mensagens_avulsas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            texto TEXT NOT NULL,
            mencoes TEXT
        );
        CREATE TABLE IF NOT EXISTS favoritos (
            participante TEXT NOT NULL,
            loja TEXT NOT NULL,
            produto_id TEXT NOT NULL,
            codigo TEXT NOT NULL,
            nome TEXT NOT NULL,
            criado_em TEXT NOT NULL,
            PRIMARY KEY (participante, loja, produto_id)
        );
        """
    )
    columns = {row[1] for row in connection.execute("PRAGMA table_info(historico)")}
    if "removido" not in columns:
        connection.execute("ALTER TABLE historico ADD COLUMN removido INTEGER NOT NULL DEFAULT 0")
    if "faixas" not in columns:
        connection.execute("ALTER TABLE historico ADD COLUMN faixas TEXT")
    if "codigo" not in columns:
        connection.execute("ALTER TABLE historico ADD COLUMN codigo TEXT")
    single_columns = {row[1] for row in connection.execute("PRAGMA table_info(mensagens_avulsas)")}
    if "mencoes" not in single_columns:
        connection.execute("ALTER TABLE mensagens_avulsas ADD COLUMN mencoes TEXT")
    return connection


def describe_tier_changes(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> str:
    """Texto com as faixas de quantidade que mudaram: "10+ un.: US$ 270.00 → US$ 265.00"."""
    old = {tier["min"]: tier["preco"] for tier in before}
    new = {tier["min"]: tier["preco"] for tier in after}
    parts = []
    for minimum in sorted(old.keys() | new.keys()):
        if minimum not in old:
            parts.append(f"{minimum}+ un.: agora {format_price(new[minimum])}")
        elif minimum not in new:
            parts.append(f"{minimum}+ un.: sem desconto (era {format_price(old[minimum])})")
        elif old[minimum] != new[minimum]:
            parts.append(f"{minimum}+ un.: {format_price(old[minimum])} → {format_price(new[minimum])}")
    return " · ".join(parts)


def last_states(connection: sqlite3.Connection, store: str) -> dict[str, sqlite3.Row]:
    rows = connection.execute(
        "SELECT * FROM historico WHERE id IN "
        "(SELECT MAX(id) FROM historico WHERE loja = ? GROUP BY produto_id)",
        (store,),
    )
    return {row["produto_id"]: row for row in rows}


def promo_history_note(connection: sqlite3.Connection, store: str, item: dict[str, Any], rate: float, days: int = 90) -> str:
    """Compara o preço novo com o histórico do produto: queda de verdade ou volta a um preço que já existiu."""
    cutoff = (utc_now() - timedelta(days=days)).isoformat(timespec="seconds")
    rows = connection.execute(
        "SELECT preco, visto_em FROM historico WHERE loja = ? AND produto_id = ? AND visto_em >= ? AND id < "
        "(SELECT MAX(id) FROM historico WHERE loja = ? AND produto_id = ?) ORDER BY id",
        (store, item["id"], cutoff, store, item["id"]),
    ).fetchall()
    if not rows:
        return ""
    since = datetime.fromisoformat(rows[0]["visto_em"]).astimezone()
    lowest = min(rows, key=lambda row: (row["preco"], row["visto_em"]))
    if item["preco"] < lowest["preco"] * 0.99:
        return f"📉 Menor preço desde {since:%d/%m} (o mínimo antes era {format_value(lowest['preco'], rate)})"
    if item["preco"] <= lowest["preco"] * 1.01:
        return f"Igual ao menor preço desde {since:%d/%m}"
    when = datetime.fromisoformat(lowest["visto_em"]).astimezone()
    return f"⚠️ Já esteve mais barato: {format_value(lowest['preco'], rate)} em {when:%d/%m}"


def promo_message(store: str, item: dict[str, Any], before_price: float, rate: float, history_note: str = "") -> str:
    """Mensagem avulsa de promoção: preço anterior, preço atual, a queda e como fica no histórico."""
    drop = (before_price - item["preco"]) / before_price * 100
    lines = [
        f"🔥 *PROMO* · {STORE_LABELS[store]}",
        named(item),
        f"De {format_value(before_price, rate)} por *{format_value(item['preco'], rate)}* (-{drop:.0f}%)",
    ]
    if history_note:
        lines.append(history_note)
    tiers = item.get("atacado") or []
    if tiers:
        best = min(tiers, key=lambda tier: tier["preco"])
        lines.append(f"Preço de 1 unidade · {best['min']}+ un.: {format_value(best['preco'], rate)}")
    return "\n".join(lines)


def record_history(
    connection: sqlite3.Connection,
    store: str,
    items: list[dict[str, Any]],
    rate: float = 0,
    promos: list[str] | None = None,
    promo_drop_percent: float = 20,
) -> list[str]:
    """Grava uma linha quando preço ou disponibilidade mudam, ou o produto sai do catálogo; devolve o resumo."""
    previous = last_states(connection, store)
    seen_at = iso_now()
    summaries: list[str] = []
    label = STORE_LABELS[store]
    for item in items:
        before = previous.get(item["id"])
        was_removed = before is not None and bool(before["removido"])
        tiers = json.dumps(item.get("atacado") or [], sort_keys=True)
        before_tiers = before["faixas"] if before is not None else None
        # Linhas antigas não têm as faixas gravadas: a primeira leitura só registra, sem avisar.
        tiers_changed = before_tiers is not None and before_tiers != tiers
        unchanged = (
            before is not None
            and not was_removed
            and before["preco"] == item["preco"]
            and bool(before["disponivel"]) == item["disponivel"]
        )
        code = item.get("codigo")
        if unchanged and not tiers_changed:
            if before_tiers is None:
                connection.execute("UPDATE historico SET faixas = ? WHERE id = ?", (tiers, before["id"]))
            if code and before["codigo"] != code:
                connection.execute("UPDATE historico SET codigo = ? WHERE id = ?", (code, before["id"]))
            continue
        connection.execute(
            "INSERT INTO historico(loja, produto_id, nome, preco, disponivel, visto_em, faixas, codigo) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (store, item["id"], item["nome"], item["preco"], int(item["disponivel"]), seen_at, tiers, code),
        )
        if not previous:
            continue
        if before is None or was_removed:
            # Onde a loja esconde o que acaba, voltar à lista é voltar ao estoque.
            returned = "VOLTOU" if store in STORES_HIDING_OUT_OF_STOCK else "VOLTOU AO CATÁLOGO"
            kind = returned if was_removed else "NOVO"
            summaries.append(f"{kind} ({label}): {named(item)} — {alert_value(item, rate)}")
            continue
        if before["preco"] != item["preco"]:
            summaries.append(
                f"PREÇO ({label}): {named(item)} — {format_price(before['preco'])} → {alert_value(item, rate)}"
            )
            dropped = before["preco"] > 0 and (before["preco"] - item["preco"]) / before["preco"] * 100 >= promo_drop_percent
            if promos is not None and dropped and item["disponivel"]:
                promos.append(promo_message(store, item, before["preco"], rate, promo_history_note(connection, store, item, rate)))
        if bool(before["disponivel"]) != item["disponivel"]:
            if item["disponivel"]:
                summaries.append(f"VOLTOU ({label}): {named(item)} — {alert_value(item, rate)}")
            else:
                summaries.append(f"ESGOTOU ({label}): {named(item)}")
        # Com o preço de 1 unidade igual, a mudança foi só no desconto por quantidade.
        if tiers_changed and before["preco"] == item["preco"] and item["disponivel"]:
            details = describe_tier_changes(json.loads(before_tiers), item.get("atacado") or [])
            summaries.append(f"FAIXAS ({label}): {named(item)} — {details}")

    current_ids = {item["id"] for item in items}
    hides_out_of_stock = store in STORES_HIDING_OUT_OF_STOCK
    active = [row for row in previous.values() if not row["removido"]]
    if hides_out_of_stock:
        active = [row for row in active if row["disponivel"]]
    gone = [row for row in active if row["produto_id"] not in current_ids]
    # Muitos sumindo de uma vez é resposta incompleta da loja, não remoção: espera a próxima coleta.
    if gone and len(gone) <= max(10, 0.3 * len(active)):
        for row in gone:
            connection.execute(
                "INSERT INTO historico(loja, produto_id, nome, preco, disponivel, visto_em, removido, codigo) "
                "VALUES(?, ?, ?, ?, 0, ?, ?, ?)",
                (store, row["produto_id"], row["nome"], row["preco"], seen_at, 0 if hides_out_of_stock else 1, row["codigo"]),
            )
            summaries.append(f"{'ESGOTOU' if hides_out_of_stock else 'REMOVIDO'} ({label}): {named(row)}")
    return summaries


def prune_history(connection: sqlite3.Connection, days: int) -> int:
    """Apaga o histórico mais antigo que `days` dias.

    A última linha de cada produto fica mesmo sendo antiga: ela é o preço vigente,
    de onde parte o gráfico e contra o qual a próxima coleta é comparada.
    """
    cutoff = (utc_now() - timedelta(days=days)).isoformat(timespec="seconds")
    cursor = connection.execute(
        "DELETE FROM historico WHERE visto_em < ? AND id NOT IN "
        "(SELECT MAX(id) FROM historico GROUP BY loja, produto_id)",
        (cutoff,),
    )
    return cursor.rowcount


def price_changes(connection: sqlite3.Connection, limit: int = 300) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT atual.loja, atual.nome, atual.preco, atual.visto_em, anterior.preco AS preco_anterior
        FROM historico AS atual
        JOIN historico AS anterior ON anterior.id = (
            SELECT MAX(id) FROM historico
            WHERE loja = atual.loja AND produto_id = atual.produto_id AND id < atual.id
        )
        WHERE atual.preco != anterior.preco
        ORDER BY atual.id DESC LIMIT ?
        """,
        (limit,),
    )
    return [
        {"loja": row["loja"], "nome": row["nome"], "antes": row["preco_anterior"], "depois": row["preco"], "quando": row["visto_em"]}
        for row in rows
    ]


def history_series(connection: sqlite3.Connection) -> dict[str, dict[str, list[list[Any]]]]:
    """Histórico de cada produto para o gráfico: {loja: {id: [[segundos, preço, disponível], ...]}}."""
    series: dict[str, dict[str, list[list[Any]]]] = {}
    for row in connection.execute("SELECT loja, produto_id, preco, disponivel, visto_em FROM historico ORDER BY id"):
        seen_at = int(datetime.fromisoformat(row["visto_em"]).timestamp())
        series.setdefault(row["loja"], {}).setdefault(row["produto_id"], []).append(
            [seen_at, row["preco"], row["disponivel"]]
        )
    return series


def deliver_alerts(
    connection: sqlite3.Connection,
    config: dict[str, Any],
    logger: logging.Logger,
    max_items: int,
) -> None:
    rows = list(connection.execute("SELECT * FROM alertas_pendentes ORDER BY id LIMIT 250"))
    if not rows:
        return
    lines = [f"🔔 Comparador de preços: {len(rows)} alteração(ões)", ""]
    lines.extend(f"• {row['resumo']}" for row in rows[:max_items])
    if len(rows) > max_items:
        lines.extend(["", f"… e mais {len(rows) - max_items} alteração(ões)."])
    lines.extend(["", f"Verificado em {datetime.now().astimezone().strftime('%d/%m/%Y %H:%M')}"])
    message = "\n".join(lines)
    logger.info("Alerta gerado:\n%s", message)
    if config.get("whatsapp", {}).get("enabled", False):
        try:
            send_whatsapp(config, message)
        except Exception:
            logger.exception("Falha ao enviar alerta do comparador; será tentado novamente.")
            return
        logger.info("Alerta do comparador enviado ao servidor do WhatsApp.")
    connection.executemany("DELETE FROM alertas_pendentes WHERE id = ?", [(row["id"],) for row in rows])
    connection.commit()


def send_text(config: dict[str, Any], message: str, mentions: list[str] | None = None) -> None:
    """Envia texto ao grupo; com `mentions`, o WhatsApp marca essas pessoas (o texto precisa trazer "@numero")."""
    if not mentions:
        send_whatsapp(config, message)
        return
    settings, url, recipient = whatsapp_settings(config)
    if not settings.get("enabled", False) or not url or not recipient:
        raise RuntimeError("Integração com WhatsApp desativada ou sem destino configurado.")
    body = render_template(
        settings.get("body_template", {"to": "{recipient}", "message": "{message}"}),
        {"recipient": recipient, "message": message},
    )
    body["mentions"] = mentions
    headers = {"Content-Type": "application/json", **settings.get("headers", {})}
    token = os.getenv(settings.get("token_env", ""), "")
    if token:
        headers[settings.get("auth_header", "Authorization")] = f"{settings.get('auth_scheme', 'Bearer')} {token}".strip()
    request = urllib.request.Request(
        url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST"
    )
    with urllib.request.urlopen(request, timeout=integer(settings.get("timeout_seconds"), 15)) as response:
        if not 200 <= response.status < 300:
            raise RuntimeError(f"Servidor do WhatsApp respondeu HTTP {response.status}")


def favorite_alerts(connection: sqlite3.Connection, changes: list[str]) -> list[tuple[str, list[str]]]:
    """Para cada mudança de um produto favoritado, uma mensagem separada marcando quem favoritou."""
    watchers: dict[str, list[str]] = {}
    for code, participant in connection.execute("SELECT codigo, participante FROM favoritos ORDER BY criado_em"):
        watchers.setdefault(code, []).append(participant)
    alerts = []
    for change in changes:
        found = re.search(r"\[([A-Z]{2}-[^\]]+)\]", change)
        people = watchers.get(found.group(1), []) if found else []
        if people:
            names = " ".join("@" + person.split("@")[0].split(":")[0] for person in people)
            alerts.append((f"⭐ {names} mudou um favorito:\n{change}", people))
    return alerts


# A partir de quantas PROMO (ou avisos de favorito) na fila elas saem juntas, e quantas cabem numa mensagem.
GROUP_SINGLES_FROM = 4
GROUP_SINGLES_SIZE = 30


def group_promos(texts: list[str]) -> str:
    """Várias "🔥 *PROMO* · Loja / [código] nome / De X por Y (-Z%) / histórico" numa lista só."""
    lines = [f"🔥 *PROMOS* · {len(texts)} produto(s) com 20% ou mais de desconto", ""]
    for text in texts:
        parts = text.split("\n")
        store = parts[0].split("·", 1)[1].strip() if "·" in parts[0] else ""
        name = parts[1] if len(parts) > 1 else ""
        # Na lista o "(o mínimo antes era ...)" repete o "De" da mesma linha: sai para caber mais itens.
        details = " · ".join(re.sub(r"\s*\(o mínimo antes era .*\)$", "", part.strip()) for part in parts[2:] if part.strip())
        lines.append(f"• {name} · {store}")
        if details:
            lines.append(f"   {details}")
    return "\n".join(lines)


def group_favorites(texts: list[str]) -> str:
    """Vários "⭐ @pessoa mudou um favorito: ..." numa mensagem, mantendo a marcação de cada um."""
    lines = [f"⭐ *Favoritos que mudaram* · {len(texts)} aviso(s)", ""]
    for text in texts:
        lines.append("• " + text.removeprefix("⭐ ").replace("\n", " "))
    return "\n".join(lines)


def deliver_single_messages(connection: sqlite3.Connection, config: dict[str, Any], logger: logging.Logger) -> None:
    """Envia as mensagens que não entram no aviso agrupado (PROMO e favoritos).

    Poucas saem uma por uma, como sempre. Quando há muitas de uma vez (Black Friday, troca de catálogo), as PROMO
    viram uma lista só e os avisos de favorito outra, com todas as pessoas marcadas; cada mensagem leva até 30 itens.
    """
    rows = list(connection.execute("SELECT * FROM mensagens_avulsas ORDER BY id"))
    promos = [row for row in rows if row["texto"].startswith("🔥 *PROMO*")]
    favorites = [row for row in rows if row["mencoes"] and row not in promos]
    batches: list[tuple[str, list[str] | None, list[int]]] = []
    grouped: set[int] = set()
    for kind, group, build in (("promo", promos, group_promos), ("favorito", favorites, group_favorites)):
        if len(group) < GROUP_SINGLES_FROM:
            continue
        for start in range(0, len(group), GROUP_SINGLES_SIZE):
            chunk = group[start:start + GROUP_SINGLES_SIZE]
            people = sorted({person for row in chunk for person in json.loads(row["mencoes"] or "[]")}) or None
            batches.append((build([row["texto"] for row in chunk]), people, [row["id"] for row in chunk]))
            grouped.update(row["id"] for row in chunk)
    singles = [row for row in rows if row["id"] not in grouped][:20]
    batches += [(row["texto"], json.loads(row["mencoes"]) if row["mencoes"] else None, [row["id"]]) for row in singles]
    for text, mentions, ids in batches:
        logger.info("Mensagem avulsa (%s item(ns)):\n%s", len(ids), text)
        if config.get("whatsapp", {}).get("enabled", False):
            try:
                send_text(config, text, mentions)
            except Exception:
                logger.exception("Falha ao enviar mensagem avulsa; será tentado novamente.")
                return
        connection.executemany("DELETE FROM mensagens_avulsas WHERE id = ?", [(item,) for item in ids])
        connection.commit()


PUBLIC_FIELDS = (
    "loja", "id", "nome", "marca", "categoria", "detalhe", "preco", "preco_original",
    "atacado", "estoque", "estoque_detalhe", "disponivel", "url", "apresentacao", "quantidade", "dose", "codigo",
)


def public_item(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item.get(key, "") for key in PUBLIC_FIELDS}


def build_panel_data(
    items_by_store: dict[str, list[dict[str, Any]]],
    matches: list[dict[str, Any]],
    changes: list[dict[str, Any]],
    errors: list[str],
    rates: dict[str, float],
    history: dict[str, dict[str, list[list[Any]]]],
    refresh_url: str | None = None,
    catalogs: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "gerado_em": iso_now(),
        # Loja de PDF sem catálogo (como na coleta do GitHub) não vira coluna vazia no painel.
        "ordem_lojas": [store for store in STORES if store not in PDF_STORES or items_by_store.get(store)],
        # Data de cada catálogo em PDF: os preços valem desde ela, não desde a coleta.
        "catalogos_pdf": catalogs or {},
        "lojas": STORE_LABELS,
        "cotacoes": rates,
        "erros": errors,
        "grupos": [
            {
                "itens": {store: public_item(item) for store, item in match["itens"].items()},
                "score": match["score"],
                "confianca": match["confianca"],
            }
            for match in matches
        ],
        "produtos": [public_item(item) for store in STORES for item in items_by_store[store]],
        "mudancas": changes,
        "historico": history,
        "atualizar_url": refresh_url,
        "notas": PANEL_NOTES,
    }


def render_panel(data: dict[str, Any]) -> str:
    template = (Path(__file__).resolve().parent / "painel_template.html").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return template.replace("__DADOS__", payload)


def run(config_path: Path, send_alerts: bool = True) -> int:
    config = load_config(config_path)
    settings = {**DEFAULTS, **config.get("comparador", {})}
    logger = setup_logging(resolve_path(config_path, config["log_path"]))
    connection = open_database(resolve_path(config_path, settings["database_path"]))
    errors: list[str] = []

    timeout = integer(config.get("request_timeout_seconds"), 30)
    fixed_rate = number(settings["cotacao_fixa"])

    def shape_source() -> tuple[list[dict[str, Any]], float]:
        if settings["fetch_shape_directly"]:
            return fetch_shape_items(config["api_url"], timeout)
        items, rate = load_shape_items(resolve_path(config_path, config["database_path"]))
        if not items:
            raise RuntimeError("o monitor ainda não salvou o catálogo.")
        return items, rate

    # Cada loja devolve (itens, função que busca a cotação); a cotação do Shape Total já vem junto do catálogo.
    sources: dict[str, tuple[Any, Any]] = {
        SHAPE: (shape_source, None),
        BYP: (
            lambda: fetch_bypharmacon(settings["bypharmacon_api_url"], timeout),
            lambda: fetch_bypharmacon_rate(
                settings["bypharmacon_fx_url"], settings["bypharmacon_publishable_key"], timeout
            ),
        ),
        ATACADO: (
            lambda: fetch_atacado(
                settings["atacado_api_url"], settings["atacado_category"], timeout, settings["atacado_sections"],
                settings["atacado_skip_words"], settings["atacado_skip_sections"],
            ),
            lambda: fetch_atacado_rate(settings["atacado_rate_url"], timeout),
        ),
        # A cotação vem na mesma resposta do catálogo, como no Shape Total.
        ATACADO_BR: (lambda: fetch_atacadobrasil(
            settings["atacadobrasil_api_url"], settings["atacadobrasil_group"], timeout, settings["atacadobrasil_category_url"]
        ), None),
    }
    # Lojas de PDF: o último catálogo guardado. Sem cotação própria, usam a de outra loja (sem aviso: é o esperado).
    catalogs_folder = resolve_path(config_path, settings["catalogs_path"])
    catalogs: dict[str, str] = {}

    def pdf_source(store: str):
        def read() -> tuple[list[dict[str, Any]], float]:
            items, generated = load_pdf_catalog(catalogs_folder, store)
            if generated:
                catalogs[store] = generated
            return items, 0.0

        return read

    for store in PDF_STORES:
        sources[store] = (pdf_source(store), None)

    def collect(store: str) -> tuple[list[dict[str, Any]], float, list[str]]:
        """Catálogo e cotação de uma loja. Um erro aqui não atrapalha as outras."""
        fetch_items, fetch_rate = sources[store]
        try:
            result = fetch_items()
        except Exception as exc:
            detail = str(exc) if isinstance(exc, RuntimeError) else f"{type(exc).__name__}: {exc}"
            return [], 0.0, [f"{STORE_LABELS[store]}: {detail}"]
        if fetch_rate is None:
            return result[0], result[1], []
        if fixed_rate > 0:
            return result, 0.0, []
        try:
            return result, fetch_rate(), []
        except Exception as exc:
            return result, 0.0, [f"Cotação do {STORE_LABELS[store]} indisponível ({type(exc).__name__}); usando a de outra loja."]

    # As lojas são consultadas ao mesmo tempo: a rodada dura o tempo da mais lenta, não a soma de todas.
    items_by_store: dict[str, list[dict[str, Any]]] = {}
    own_rates: dict[str, float] = {}
    with ThreadPoolExecutor(max_workers=len(STORES)) as pool:
        results = dict(zip(STORES, pool.map(collect, STORES)))
    for store in STORES:
        items_by_store[store], own_rates[store], problems = results[store]
        errors.extend(problems)

    if fixed_rate > 0:
        rates = {store: fixed_rate for store in STORES}
    else:
        fallback = next((rate for rate in own_rates.values() if rate > 0), 0.0)
        if fallback <= 0:
            errors.append("Nenhuma loja informou a cotação; defina 'cotacao_fixa' no config.json para ver valores em reais.")
        rates = {store: own_rates[store] or fallback for store in STORES}

    for store_items in items_by_store.values():
        ensure_unique_codes(store_items)

    summaries: list[str] = []
    # Promoções valem para as quatro lojas, inclusive o Shape Total (cujos outros avisos vêm do monitor).
    promos: list[str] = []
    all_changes: list[str] = []
    for store in STORES:
        if not items_by_store[store]:
            continue  # coleta falhou: sem lista, não dá para saber o que mudou ou foi removido
        if store == ATACADO_BR:
            adopted = adopt_new_ids(connection, store, items_by_store[store])
            if adopted:
                logger.info("Comparador: %s produtos do %s religados ao histórico pelo código.", adopted, STORE_LABELS[store])
        changes = record_history(
            connection, store, items_by_store[store], rates[store], promos, number(settings["promo_drop_percent"], 20)
        )
        all_changes.extend(changes)
        # Shape Total já avisa pelo monitor; nas lojas de PDF o bot manda o resumo ao importar o catálogo.
        if store != SHAPE and store not in PDF_STORES:
            summaries.extend(changes)
    pruned = prune_history(connection, integer(settings["history_days"], 90))
    notify = settings.get("notify_bypharmacon_changes", settings["notify_changes"])
    if send_alerts and notify:
        connection.executemany("INSERT INTO alertas_pendentes(resumo) VALUES(?)", [(text,) for text in summaries])
        connection.executemany("INSERT INTO mensagens_avulsas(texto) VALUES(?)", [(text,) for text in promos])
        connection.executemany(
            "INSERT INTO mensagens_avulsas(texto, mencoes) VALUES(?, ?)",
            [(text, json.dumps(people)) for text, people in favorite_alerts(connection, all_changes)],
        )
    connection.commit()

    confirmed, rejected = load_matches(resolve_path(config_path, settings["matches_path"]))
    matches = match_products(items_by_store, confirmed, rejected, number(settings["min_score"], 0.62))
    data = build_panel_data(
        items_by_store, matches, price_changes(connection), errors, rates, history_series(connection), settings["refresh_url"], catalogs
    )
    panel_path = resolve_path(config_path, settings["panel_path"])
    panel_path.parent.mkdir(parents=True, exist_ok=True)
    panel_path.write_text(render_panel(data), encoding="utf-8")
    # Os mesmos dados em JSON, para o bot de busca do WhatsApp.
    panel_path.with_suffix(".json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    for error in errors:
        logger.error("Comparador: %s", error)
    logger.info(
        "Comparador: %s; %s grupos comparáveis; %s alterações fora do Shape Total; %s linhas antigas apagadas do histórico.",
        ", ".join(f"{len(items_by_store[store])} {STORE_LABELS[store]}" for store in STORES),
        len(matches),
        len(summaries),
        pruned,
    )
    if send_alerts:
        deliver_alerts(connection, config, logger, integer(settings["max_alert_items"], 30))
        deliver_single_messages(connection, config, logger)
    connection.close()
    return 1 if errors else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Comparador de preços entre as lojas")
    parser.add_argument("--config", default="config.json", help="Caminho do arquivo de configuração")
    parser.add_argument("--sem-alertas", action="store_true", help="Atualiza o painel sem enviar WhatsApp")
    parser.add_argument("--abrir", action="store_true", help="Abre o painel no navegador ao terminar")
    args = parser.parse_args()

    config_path = Path(args.config).resolve()
    code = run(config_path, send_alerts=not args.sem_alertas)
    if args.abrir:
        config = load_config(config_path)
        settings = {**DEFAULTS, **config.get("comparador", {})}
        webbrowser.open(resolve_path(config_path, settings["panel_path"]).as_uri())
    return code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        print(f"ERRO: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
