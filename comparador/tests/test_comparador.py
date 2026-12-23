import json
import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from comparador import (
    ATACADO,
    ATACADO_BR,
    BYP,
    SHAPE,
    favorite_alerts,
    features,
    history_series,
    match_products,
    match_score,
    normalize_atacado,
    adopt_new_ids,
    normalize_atacadobrasil,
    normalize_bypharmacon,
    ensure_unique_codes,
    open_database,
    price_changes,
    prune_history,
    record_history,
)


def item(store, product_id, name, brand, price=10, **extra):
    base = {
        "loja": store,
        "id": str(product_id),
        "nome": name,
        "marca": brand,
        "categoria": "",
        "detalhe": "",
        "apresentacao": "",
        "quantidade": "",
        "dose": "",
        "preco": price,
        "disponivel": True,
    }
    return {**base, **extra}


def score(shape_item, byp_item):
    return match_score(features(shape_item), features(byp_item))


class MatchingTests(unittest.TestCase):
    def test_trade_name_matches_active_ingredient(self):
        shape = item(SHAPE, 1, "GOLD DECALAND X 200 MG. X 10 ML.", "landerlan", detalhe="decanoato de nandrolona")
        byp = item(BYP, "a", "LANDERLAN Decaland Depot 200mg", "Landerlan")

        self.assertGreaterEqual(score(shape, byp), 0.85)

    def test_reta_abbreviation_matches_retatrutide(self):
        # O ByPharmacon escreve só "RETA"; as outras lojas, "Retatrutide"/"Retatrutida".
        shape = item(SHAPE, 1, "VELTRANE RETATRUTIDE X 90 MG", "Veltrane")
        byp = item(BYP, "a", "VELTRANE RETA 90MG DILUIDA", "Veltrane")

        self.assertGreaterEqual(score(shape, byp), 0.62)

    def test_different_dose_does_not_match(self):
        shape = item(SHAPE, 1, "GEN RETATRUTIDE X 120 MG.", "Gen health")
        byp = item(BYP, "a", "GEN HEALTH RETATRUTIDE 60MG", "Gen Health")

        self.assertEqual(score(shape, byp), 0)

    def test_different_brand_does_not_match(self):
        shape = item(SHAPE, 1, "ZPHC NAD + 1000 MG 1 VIAL", "ZPHC")
        byp = item(BYP, "a", "OXYGEN NAD+ 1000MG", "Oxygen")

        self.assertEqual(score(shape, byp), 0)

    def test_similar_peptide_numbers_are_kept_apart(self):
        shape = item(SHAPE, 1, "ZPHC GHRP6 (25MG) 5MG X VIAL/5", "ZPHC")
        byp = item(BYP, "a", "ZPHC GHRP-2 25mg (5 Viais x 5mg)", "ZPHC")

        self.assertEqual(score(shape, byp), 0)

    def test_tablet_count_must_agree(self):
        shape = item(SHAPE, 1, "LANDER OXANDROLONA 10 MG. X 50 COMP.", "landerlan")
        byp = item(BYP, "a", "LANDERLAN Oxandroland 5mg 100 comp (Oxandrolona)", "Landerlan")

        self.assertEqual(score(shape, byp), 0)

    def test_manual_overrides_win_over_automatic_matching(self):
        stores = {
            SHAPE: [item(SHAPE, 1, "ZPHC ZTROP X 200 UI.", "ZPHC"), item(SHAPE, 2, "ZPHC ZTROP GH 16 UI", "ZPHC")],
            BYP: [item(BYP, "a", "ZPHC Ztrop 200", "ZPHC")],
        }

        matches = match_products(stores, [[(SHAPE, "1"), (BYP, "a")]], {frozenset({(SHAPE, "2"), (BYP, "a")})}, 0.62)

        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["itens"][SHAPE]["id"], "1")
        self.assertEqual(matches[0]["confianca"], "confirmada")

    def test_large_price_gap_is_flagged_as_low_confidence(self):
        stores = {
            SHAPE: [item(SHAPE, 1, "OXYGEN GLOW X 70 MG.", "oxygen", price=100)],
            BYP: [item(BYP, "a", "OXYGEN GLOW 70MG", "Oxygen", price=40)],
        }

        matches = match_products(stores, [], set(), 0.62)

        self.assertEqual(matches[0]["confianca"], "baixa")

    def test_same_product_in_three_stores_forms_one_group(self):
        stores = {
            SHAPE: [item(SHAPE, 1, "OXYGEN NAD+ X 1000 MG.", "oxygen")],
            BYP: [item(BYP, "a", "OXYGEN NAD+ 1000MG", "Oxygen")],
            ATACADO: [item(ATACADO, "x", "OXYGEN NAD+ 1000MG", "Oxygen")],
        }

        matches = match_products(stores, [], set(), 0.62)

        self.assertEqual(len(matches), 1)
        self.assertEqual(set(matches[0]["itens"]), {SHAPE, BYP, ATACADO})

    def test_group_never_joins_incompatible_products(self):
        # O item sem dose casa com os dois, mas 40 mg e 120 mg não podem ficar no mesmo grupo.
        stores = {
            SHAPE: [item(SHAPE, 1, "GEN RETATRUTIDE X 40 MG.", "Gen health")],
            BYP: [item(BYP, "a", "GEN HEALTH RETATRUTIDE", "Gen Health")],
            ATACADO: [item(ATACADO, "x", "GEN HEALTH RETATRUTIDE 120MG", "Gen Health")],
        }

        matches = match_products(stores, [], set(), 0.5)

        self.assertEqual(len(matches), 1)
        self.assertEqual(len(matches[0]["itens"]), 2)


class BypharmaconTests(unittest.TestCase):
    def test_normalizes_price_tiers_and_promotion(self):
        product = normalize_bypharmacon(
            {
                "id": "prod_1",
                "name": "COOPER Flubolic 5x10",
                "brand": "Cooper",
                "category": "Hormonais e Anabolizantes",
                "stock": 0,
                "inStock": False,
                "priceRetail": 44,
                "priceTiersUSD": [
                    {"min_quantity": 1, "amount": 44},
                    {"min_quantity": 5, "amount": 40},
                ],
                "promo_prices": {"price_a_original": 50},
            }
        )

        self.assertEqual(product["preco"], 44)
        self.assertEqual(product["atacado"], [{"min": 5, "preco": 40}])
        self.assertEqual(product["preco_original"], 50)
        self.assertFalse(product["disponivel"])


class AtacadoTests(unittest.TestCase):
    def test_normalizes_minor_units_brand_and_sale_price(self):
        product = normalize_atacado(
            {
                "id": 45220,
                "name": "OXYGEN GLOW 70MG &#8211; PEN",
                "permalink": "https://atacadoparaguai.com.py/produto/oxygen-glow/",
                "prices": {"price": "9000", "regular_price": "9500", "currency_minor_unit": 2, "currency_code": "USD"},
                "brands": [{"name": "Oxygen"}],
                "categories": [{"name": "Farma"}],
                "is_in_stock": True,
            }
        )

        self.assertEqual(product["nome"], "OXYGEN GLOW 70MG - PEN")
        self.assertEqual(product["preco"], 90)
        self.assertEqual(product["preco_original"], 95)
        self.assertEqual(product["marca"], "Oxygen")
        self.assertIsNone(product["estoque"])
        self.assertTrue(product["disponivel"])


class AtacadoBrasilTests(unittest.TestCase):
    # Formato da API do site novo (campos curtos).
    PRODUCT = {
        "id": 615,
        "s": "ABC",
        "n": "Peptídeo ZPHC Retatrutide 80MG - 05 Vial (liofilizada)",
        "slug": "zphc-reta-80",
        "b": "ZPHC",
        "c": "Medicamentos",
        "g": "Peptídeos",
        "p": [275, 273, 271, 270],
        "q": 230,
    }

    def test_compares_by_single_unit_price_and_keeps_quantity_tiers(self):
        product = normalize_atacadobrasil(self.PRODUCT)

        self.assertEqual(product["preco"], 275)
        self.assertEqual(
            product["atacado"],
            [{"min": 5, "preco": 273}, {"min": 10, "preco": 271}, {"min": 50, "preco": 270}],
        )
        self.assertTrue(product["disponivel"])
        self.assertEqual((product["id"], product["codigo"], product["marca"], product["categoria"]), ("615", "AB-ABC", "ZPHC", "Peptídeos"))
        self.assertEqual(product["url"], "https://atacadobrasilpy.com/produto/zphc-reta-80")

    def test_brand_field_decides_even_when_name_starts_with_product_type(self):
        ours = normalize_atacadobrasil(self.PRODUCT)
        same_brand = item(SHAPE, 1, "ZPHC RETATRUTIDE - 80 MG (5 VIALS X 16 MG)", "ZPHC")
        other_brand = item(SHAPE, 2, "GEN RETATRUTIDE X 80 MG.", "Gen health", detalhe="retatrutida")

        self.assertGreater(score(same_brand, ours), 0.6)
        self.assertEqual(score(other_brand, ours), 0)

    def test_alerts_say_which_quantity_each_price_is_for(self):
        connection = open_database(Path(":memory:"))
        product = normalize_atacadobrasil(self.PRODUCT)
        record_history(connection, ATACADO_BR, [dict(product, preco=280)])

        summaries = record_history(connection, ATACADO_BR, [product], rate=5.0)

        self.assertEqual(
            summaries,
            ["PREÇO (Atacado Brasil): " + "[AB-ABC] " + product["nome"] + " — US$ 280.00 → 1 un.: US$ 275.00 (R$ 1.375,00) · 50+ un.: US$ 270.00"],
        )

    def test_quantity_tier_change_is_reported_when_unit_price_stays(self):
        connection = open_database(Path(":memory:"))
        product = normalize_atacadobrasil(self.PRODUCT)
        record_history(connection, ATACADO_BR, [product])
        cheaper_wholesale = normalize_atacadobrasil(dict(self.PRODUCT, p=[275, 273, 271, 265]))

        summaries = record_history(connection, ATACADO_BR, [cheaper_wholesale])

        self.assertEqual(summaries, ["FAIXAS (Atacado Brasil): " + "[AB-ABC] " + product["nome"] + " — 50+ un.: US$ 270.00 → US$ 265.00"])
        self.assertEqual(record_history(connection, ATACADO_BR, [cheaper_wholesale]), [])

    def test_history_from_before_tier_tracking_does_not_trigger_alerts(self):
        connection = open_database(Path(":memory:"))
        product = normalize_atacadobrasil(self.PRODUCT)
        connection.execute(
            "INSERT INTO historico(loja, produto_id, nome, preco, disponivel, visto_em) VALUES(?, ?, ?, ?, 1, ?)",
            (ATACADO_BR, product["id"], product["nome"], product["preco"], "2026-10-01T00:00:00+00:00"),
        )

        self.assertEqual(record_history(connection, ATACADO_BR, [product]), [])
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM historico").fetchone()[0], 1)
        self.assertIsNotNone(connection.execute("SELECT faixas FROM historico").fetchone()[0])

    def test_product_missing_from_list_is_out_of_stock_not_removed(self):
        connection = open_database(Path(":memory:"))
        product = normalize_atacadobrasil(self.PRODUCT)
        other = dict(product, id="def", codigo="AB-DEF", nome="Outro produto")
        record_history(connection, ATACADO_BR, [product, other])

        self.assertEqual(record_history(connection, ATACADO_BR, [other]), ["ESGOTOU (Atacado Brasil): " + "[AB-ABC] " + product["nome"]])
        self.assertEqual(record_history(connection, ATACADO_BR, [other]), [])
        self.assertTrue(record_history(connection, ATACADO_BR, [product, other])[0].startswith("VOLTOU (Atacado Brasil)"))


class AtacadoBrasilSiteNovoTests(unittest.TestCase):
    def test_reads_the_catalog_by_id_blocks_and_keeps_the_rate(self):
        from unittest import mock

        import comparador

        stock = {number: {"id": number, "s": str(3000 + number), "n": f"Produto {number}", "b": "ZPHC", "c": "Medicamentos",
                          "g": "Hormônios", "p": [10, 9, 8, 7], "q": 5} for number in range(1, 3601, 9)}
        stock[50] = dict(stock[50] if 50 in stock else {"id": 50, "s": "1", "n": "Celular", "p": [100], "q": 1}, c="Eletrônicos")
        asked = []

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return json.dumps(self.body).encode()

        def urlopen(request, timeout=None):
            ids = [int(value) for value in request.full_url.split("ids=")[1].split(",")]
            asked.append(ids[0])
            return Response({"rate": 5.71, "products": [stock[number] for number in ids if number in stock]})

        with mock.patch.object(comparador.urllib.request, "urlopen", urlopen):
            items, rate = comparador.fetch_atacadobrasil("https://loja/api/products", "medicamentos", 5)

        self.assertEqual(rate, 5.71)
        # Achou ID até 3592: procurou até 3592 + 1000, em blocos de 100.
        self.assertEqual(max(asked), 4501)
        self.assertEqual(len(items), len([p for p in stock.values() if p["c"] == "Medicamentos"]))
        self.assertTrue(all(item["codigo"].startswith("AB-") for item in items))

    @staticmethod
    def store_api(stock, page_items, asked, failures=None):
        """urlopen falso: a página da categoria traz `page_items`; a API devolve `stock` pelos IDs pedidos."""
        import urllib.error

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode()

        def urlopen(request, timeout=None):
            url = request.full_url
            asked.append(url)
            if "/categoria/" in url:
                if page_items is None:
                    raise urllib.error.HTTPError(url, 500, "erro", {}, None)
                payload = '0:["$","$L32",null,{"items":' + json.dumps(page_items) + "}]"
                return Response(f"<script>self.__next_f.push([1,{json.dumps(payload)}])</script>".encode())
            if failures and failures[0] > 0:
                failures[0] -= 1
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
            ids = [int(value) for value in url.split("ids=")[1].split(",")]
            return Response({"rate": 5.71, "products": [stock[number] for number in ids if number in stock]})

        return urlopen

    @staticmethod
    def product(number, group="Medicamentos"):
        return {"id": number, "s": str(3000 + number), "n": f"Produto {number}", "b": "ZPHC", "c": group,
                "g": "Hormônios", "p": [10, 9, 8, 7], "q": 5}

    def test_takes_the_ids_from_the_category_page_with_few_requests(self):
        from unittest import mock

        import comparador

        stock = {number: self.product(number) for number in range(5, 2700, 11)}
        asked = []
        urlopen = self.store_api(stock, list(stock.values()), asked)

        with mock.patch.object(comparador.urllib.request, "urlopen", urlopen):
            items, rate = comparador.fetch_atacadobrasil(
                "https://loja/api/products", "medicamentos", 5, "https://loja/categoria/medicamentos"
            )

        self.assertEqual(len(items), len(stock))
        self.assertEqual(rate, 5.71)
        # Uma página e um pedido por bloco de 100 IDs, em vez de varrer todos os números.
        self.assertEqual(len(asked), 1 + -(-len(stock) // 100))

    def test_waits_and_retries_when_the_store_says_too_many_requests(self):
        from unittest import mock

        import comparador

        stock = {number: self.product(number) for number in range(1, 60)}
        asked = []
        urlopen = self.store_api(stock, list(stock.values()), asked, failures=[2])
        waits = []

        with mock.patch.object(comparador.urllib.request, "urlopen", urlopen), mock.patch.object(comparador.time, "sleep", waits.append):
            items, _ = comparador.fetch_atacadobrasil(
                "https://loja/api/products", "medicamentos", 5, "https://loja/categoria/medicamentos"
            )

        self.assertEqual(len(items), len(stock))
        self.assertEqual(len(waits), 2)

    def test_scans_the_ids_when_the_category_page_fails(self):
        from unittest import mock

        import comparador

        stock = {number: self.product(number) for number in range(1, 400, 3)}
        asked = []
        urlopen = self.store_api(stock, None, asked)

        with mock.patch.object(comparador.urllib.request, "urlopen", urlopen), mock.patch.object(comparador.time, "sleep", lambda s: None):
            items, _ = comparador.fetch_atacadobrasil(
                "https://loja/api/products", "medicamentos", 5, "https://loja/categoria/medicamentos"
            )

        self.assertEqual(len(items), len(stock))
        self.assertTrue(any("ids=2901," in url for url in asked))

    def test_history_follows_the_product_when_the_store_renumbers_it(self):
        connection = open_database(Path(":memory:"))
        connection.execute(
            "INSERT INTO historico(loja, produto_id, nome, preco, disponivel, visto_em, faixas, codigo) VALUES(?, ?, ?, ?, 1, ?, ?, ?)",
            (ATACADO_BR, "uuid-velho", "Produto", 10, "2026-10-01T00:00:00+00:00", '[{"min": 3, "preco": 9}]', "AB-3350"),
        )
        connection.execute(
            "INSERT INTO favoritos(participante, loja, produto_id, codigo, nome, criado_em) VALUES(?, ?, ?, ?, ?, ?)",
            ("pessoa", ATACADO_BR, "uuid-velho", "AB-3350", "Produto", "2026-10-01T00:00:00+00:00"),
        )
        product = normalize_atacadobrasil({"id": 615, "s": "3350", "n": "Produto", "p": [10, 9.5, 9, 8], "q": 3})

        self.assertEqual(adopt_new_ids(connection, ATACADO_BR, [product]), 1)
        # Mesmo preço, faixas novas (5+/10+/50+): nada a avisar, e o histórico continua no mesmo produto.
        self.assertEqual(record_history(connection, ATACADO_BR, [product]), [])
        self.assertEqual(connection.execute("SELECT DISTINCT produto_id FROM historico").fetchall()[0][0], "615")
        self.assertEqual(connection.execute("SELECT produto_id FROM favoritos").fetchone()[0], "615")
        self.assertEqual(adopt_new_ids(connection, ATACADO_BR, [product]), 0)


class AtacadoParaguaiRateHeaderTests(unittest.TestCase):
    def test_reads_the_new_and_the_old_header(self):
        from unittest import mock

        import comparador

        pages = [
            b'<div class="nexo-currency"><span>1 USD</span><strong>R$ 5,75</strong></p>',
            b'<span class="atacado-cotacao-dolar"> <strong>USD/BRL</strong> <span>=</span> <strong>5.09</strong> </span>',
        ]

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self.body

        for page, expected in zip(pages, (5.75, 5.09)):
            with mock.patch.object(comparador.urllib.request, "urlopen", lambda request, timeout=None, page=page: Response(page)):
                self.assertEqual(comparador.fetch_atacado_rate("https://loja/", 5), expected)


class CodeTests(unittest.TestCase):
    def test_each_store_gets_its_own_prefix_and_number(self):
        byp = normalize_bypharmacon({"id": "prod_1", "name": "Produto", "sku": "3605", "priceRetail": 10, "inStock": True})
        atacado = normalize_atacado({"id": 45220, "name": "Produto", "prices": {"price": "100", "currency_code": "USD"}})
        brasil = normalize_atacadobrasil({"id": 615, "s": "3239", "n": "Produto", "p": [10], "q": 1})

        self.assertEqual([byp["codigo"], atacado["codigo"], brasil["codigo"]], ["BY-3605", "AP-45220", "AB-3239"])

    def test_repeated_number_never_gives_two_products_the_same_code(self):
        items = [dict(item(BYP, "b", "Produto B", "Marca"), codigo="BY-10"), dict(item(BYP, "a", "Produto A", "Marca"), codigo="BY-10")]

        ensure_unique_codes(items)

        self.assertEqual(sorted(entry["codigo"] for entry in items), ["BY-10", "BY-10-2"])

    def test_alerts_carry_the_code_and_it_survives_removal(self):
        connection = open_database(Path(":memory:"))
        product = dict(item(BYP, "a", "Produto A", "Marca", price=10), codigo="BY-3605")
        record_history(connection, BYP, [product, item(BYP, "b", "Produto B", "Marca")])

        changed = record_history(connection, BYP, [dict(product, preco=12), item(BYP, "b", "Produto B", "Marca")])
        removed = record_history(connection, BYP, [item(BYP, "b", "Produto B", "Marca")])

        self.assertEqual(changed, ["PREÇO (ByPharmacon): [BY-3605] Produto A — US$ 10.00 → US$ 12.00"])
        self.assertEqual(removed, ["REMOVIDO (ByPharmacon): [BY-3605] Produto A"])


class FavoriteAlertTests(unittest.TestCase):
    def test_change_on_a_favorited_code_mentions_everyone_who_saved_it(self):
        connection = open_database(Path(":memory:"))
        rows = [("111@lid", BYP, "a", "BY-3605", "Produto A", "2026-10-04T10:00:00+00:00"),
                ("222@lid", BYP, "a", "BY-3605", "Produto A", "2026-10-04T10:01:00+00:00")]
        connection.executemany("INSERT INTO favoritos VALUES(?, ?, ?, ?, ?, ?)", rows)
        changes = ["PREÇO (ByPharmacon): [BY-3605] Produto A — US$ 10.00 → US$ 12.00", "ESGOTOU (ByPharmacon): [BY-9999] Outro"]

        alerts = favorite_alerts(connection, changes)

        self.assertEqual(
            alerts,
            [("⭐ @111 @222 mudou um favorito:\nPREÇO (ByPharmacon): [BY-3605] Produto A — US$ 10.00 → US$ 12.00", ["111@lid", "222@lid"])],
        )


class HistoryTests(unittest.TestCase):
    def test_records_only_changes_and_reports_them(self):
        connection = open_database(Path(":memory:"))
        first = [item(BYP, "a", "Produto A", "Marca", price=10)]

        self.assertEqual(record_history(connection, BYP, first), [])
        self.assertEqual(record_history(connection, BYP, first), [])

        changed = [item(BYP, "a", "Produto A", "Marca", price=12, disponivel=False)]
        summaries = record_history(connection, BYP, changed)

        self.assertEqual(len(summaries), 2)
        self.assertIn("US$ 10.00 → US$ 12.00", summaries[0])
        self.assertIn("ESGOTOU", summaries[1])
        self.assertEqual(connection.execute("SELECT COUNT(*) FROM historico").fetchone()[0], 2)
        self.assertEqual(price_changes(connection)[0]["depois"], 12)
        points = history_series(connection)[BYP]["a"]
        self.assertEqual([point[1:] for point in points], [[10, 1], [12, 0]])


    def test_price_and_restock_alerts_carry_the_value_in_both_currencies(self):
        connection = open_database(Path(":memory:"))
        record_history(connection, BYP, [item(BYP, "a", "Produto A", "Marca", price=10, disponivel=False)])

        summaries = record_history(connection, BYP, [item(BYP, "a", "Produto A", "Marca", price=12)], rate=5.5)

        self.assertEqual(
            summaries,
            [
                "PREÇO (ByPharmacon): Produto A — US$ 10.00 → US$ 12.00 (R$ 66,00)",
                "VOLTOU (ByPharmacon): Produto A — US$ 12.00 (R$ 66,00)",
            ],
        )

    def test_price_drop_of_20_percent_creates_a_separate_promo_message(self):
        connection = open_database(Path(":memory:"))
        record_history(connection, BYP, [item(BYP, "a", "Produto A", "Marca", price=100), item(BYP, "b", "Produto B", "Marca", price=100)])
        promos = []

        record_history(
            connection,
            BYP,
            [item(BYP, "a", "Produto A", "Marca", price=80), item(BYP, "b", "Produto B", "Marca", price=81)],
            rate=5.0,
            promos=promos,
        )

        self.assertEqual(len(promos), 1)
        self.assertTrue(
            promos[0].startswith("🔥 *PROMO* · ByPharmacon\nProduto A\nDe US$ 100.00 (R$ 500,00) por *US$ 80.00 (R$ 400,00)* (-20%)\n📉 Menor preço desde ")
        )
        self.assertIn("(o mínimo antes era US$ 100.00 (R$ 500,00))", promos[0])

    def test_promo_says_when_the_product_was_cheaper_before(self):
        connection = open_database(Path(":memory:"))
        for price in (70, 100):
            record_history(connection, BYP, [item(BYP, "a", "Produto A", "Marca", price=price), item(BYP, "b", "Produto B", "Marca")])
        promos = []

        record_history(connection, BYP, [item(BYP, "a", "Produto A", "Marca", price=80), item(BYP, "b", "Produto B", "Marca")], 5.0, promos)

        # Caiu 20% (100 -> 80), mas há pouco tempo era 70: não é o menor preço.
        self.assertEqual(len(promos), 1)
        self.assertRegex(promos[0], r"\n⚠️ Já esteve mais barato: US\$ 70\.00 \(R\$ 350,00\) em \d\d/\d\d$")

    def test_no_promo_for_out_of_stock_or_price_increase(self):
        connection = open_database(Path(":memory:"))
        record_history(connection, BYP, [item(BYP, "a", "Produto A", "Marca", price=100), item(BYP, "b", "Produto B", "Marca", price=100)])
        promos = []

        record_history(
            connection,
            BYP,
            [item(BYP, "a", "Produto A", "Marca", price=50, disponivel=False), item(BYP, "b", "Produto B", "Marca", price=150)],
            promos=promos,
        )

        self.assertEqual(promos, [])

    def test_removed_product_is_reported_once_and_again_when_it_returns(self):
        connection = open_database(Path(":memory:"))
        both = [item(BYP, "a", "Produto A", "Marca"), item(BYP, "b", "Produto B", "Marca")]
        only_a = both[:1]
        record_history(connection, BYP, both)

        self.assertEqual(record_history(connection, BYP, only_a), ["REMOVIDO (ByPharmacon): Produto B"])
        self.assertEqual(record_history(connection, BYP, only_a), [])
        self.assertEqual(record_history(connection, BYP, both), ["VOLTOU AO CATÁLOGO (ByPharmacon): Produto B — US$ 10.00"])

    def test_store_that_hides_sold_out_products_reports_out_of_stock(self):
        connection = open_database(Path(":memory:"))
        both = [item(ATACADO, "a", "Produto A", "Marca"), item(ATACADO, "b", "Produto B", "Marca")]
        record_history(connection, ATACADO, both)

        # O Atacado Paraguai só lista o que tem estoque: sumir da lista é esgotar, não sair do catálogo.
        self.assertEqual(record_history(connection, ATACADO, both[:1]), ["ESGOTOU (Atacado Paraguai): Produto B"])
        self.assertEqual(record_history(connection, ATACADO, both[:1]), [])
        self.assertEqual(record_history(connection, ATACADO, both), ["VOLTOU (Atacado Paraguai): Produto B — US$ 10.00"])

    def test_product_marked_removed_before_the_change_returns_as_back_in_stock(self):
        connection = open_database(Path(":memory:"))
        both = [item(ATACADO, "a", "Produto A", "Marca"), item(ATACADO, "b", "Produto B", "Marca")]
        record_history(connection, ATACADO, both[:1])
        connection.execute(
            "INSERT INTO historico(loja, produto_id, nome, preco, disponivel, visto_em, removido) VALUES(?, 'b', 'Produto B', 10, 0, ?, 1)",
            (ATACADO, "2026-10-09T00:00:00+00:00"),
        )

        self.assertEqual(record_history(connection, ATACADO, both), ["VOLTOU (Atacado Paraguai): Produto B — US$ 10.00"])

    def test_atacado_keeps_products_without_a_section_except_tobacco_items(self):
        from unittest import mock

        import comparador

        def product(number, name, categories):
            return {
                "id": number, "name": name, "is_in_stock": True, "permalink": "https://loja/p",
                "prices": {"price": "3500", "regular_price": "3500", "currency_minor_unit": 2, "currency_code": "USD"},
                "categories": categories, "brands": [],
            }

        catalog = [product(number, f"PRODUTO {number} 10MG", [{"slug": "anabol", "name": "ANABOL."}]) for number in range(1, 21)]
        catalog += [
            product(100, "TESTOBOLIN (TESTOSTERONA ENANTHATHE) 250MG &#8211; 10 VIAL", []),
            product(101, "POD IGNITE V-MIX 40K", []),
            product(102, "POD NIKBAR 10K", []),
        ]

        class Response:
            headers = {"X-WP-TotalPages": "1"}

            def __init__(self, url):
                self.page = int(url.rsplit("page=", 1)[1])

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return json.dumps(catalog if self.page == 1 else []).encode()

        urls = []

        def urlopen(request, timeout=None):
            urls.append(request.full_url)
            return Response(request.full_url)

        with mock.patch.object(comparador.urllib.request, "urlopen", urlopen):
            found = comparador.fetch_atacado("https://loja/api", "832", 5, ["anabol", "uncategorized"], ["pod", "vape"])

        self.assertIn("category=anabol,uncategorized", urls[0])
        by_id = {entry["id"]: entry for entry in found}
        self.assertEqual(len(found), 21)
        self.assertEqual(by_id["100"]["categoria"], "Sem seção")
        self.assertEqual(by_id["100"]["nome"], "TESTOBOLIN (TESTOSTERONA ENANTHATHE) 250MG - 10 VIAL")
        self.assertEqual(by_id["1"]["categoria"], "ANABOL.")
        self.assertNotIn("101", by_id)
        self.assertNotIn("102", by_id)

    def test_atacado_reads_the_whole_store_except_tobacco_and_electronics_sections(self):
        from unittest import mock

        import comparador

        def product(number, name, categories):
            return {
                "id": number, "name": name, "is_in_stock": True, "permalink": "https://loja/p",
                "prices": {"price": "3500", "regular_price": "3500", "currency_minor_unit": 2, "currency_code": "USD"},
                "categories": [{"slug": slug, "name": label} for slug, label in categories], "brands": [],
            }

        catalog = [product(number, f"PRODUTO {number} 10MG", [("pept", "PEPT.")]) for number in range(1, 21)]
        catalog += [
            # Seções que não são de farmácia no menu, mas têm produto de farmácia.
            product(200, "NABOTA 200 UI", [("cosmeticos", "Cosméticos")]),
            product(201, "OXYGEN KLOW 80MG &#8211; 01 VIAL", [("lancamentos-da-semana-2", "Lançamentos da Semana")]),
            product(202, "BIOGENESIS MOTS-C 10MG", [("perfumes", "Perfumes")]),
            product(203, "FINETOX TOXINA BOTULINICA 100 UI", [("estetica", "Estética"), ("cosmeticos", "Cosméticos")]),
            # Seção de farmácia conhecida: o nome não passa pelo filtro de tabacaria.
            product(204, "IGNITE SPRAY TADALAFIL 20MG", [("pept", "PEPT."), ("lancamentos-da-semana-2", "Lançamentos da Semana")]),
            # Seção nova de tabacaria que ainda não está na lista de exclusão: o nome decide.
            product(205, "VAPE JUICE MANGO 30ML", [("novidades-vape", "Novidades")]),
        ]

        class Response:
            headers = {"X-WP-TotalPages": "1"}

            def __init__(self, url):
                self.page = int(url.rsplit("page=", 1)[1])

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, *args):
                return json.dumps(catalog if self.page == 1 else []).encode()

        urls = []

        def urlopen(request, timeout=None):
            urls.append(request.full_url)
            return Response(request.full_url)

        with mock.patch.object(comparador.urllib.request, "urlopen", urlopen):
            found = comparador.fetch_atacado(
                "https://loja/api", "832", 5, ["pept", "uncategorized"], ["pod", "vape", "juice"],
                skip_sections=["pods", "eletronicos"],
            )

        self.assertIn("category=pods,eletronicos&category_operator=not_in&", urls[0])
        by_id = {entry["id"]: entry for entry in found}
        self.assertEqual(by_id["200"]["categoria"], "Cosméticos")
        self.assertEqual(by_id["201"]["nome"], "OXYGEN KLOW 80MG - 01 VIAL")
        self.assertEqual(by_id["202"]["categoria"], "Perfumes")
        self.assertEqual(by_id["203"]["categoria"], "Cosméticos / Estética")
        self.assertEqual(by_id["204"]["categoria"], "PEPT.")
        self.assertNotIn("205", by_id)
        self.assertEqual(len(found), 25)

    def test_mass_disappearance_is_not_treated_as_removal(self):
        connection = open_database(Path(":memory:"))
        full = [item(BYP, str(number), f"Produto {number}", "Marca") for number in range(40)]
        record_history(connection, BYP, full)

        self.assertEqual(record_history(connection, BYP, full[:5]), [])

    def test_prune_keeps_recent_rows_and_current_price_of_each_product(self):
        connection = open_database(Path(":memory:"))
        rows = [
            (BYP, "a", "Produto A", 10, 1, "2020-01-01T00:00:00+00:00"),
            (BYP, "a", "Produto A", 11, 1, "2020-02-01T00:00:00+00:00"),
            (BYP, "b", "Produto B", 20, 1, "2020-01-01T00:00:00+00:00"),
            (BYP, "b", "Produto B", 21, 1, "2999-01-01T00:00:00+00:00"),
        ]
        connection.executemany(
            "INSERT INTO historico(loja, produto_id, nome, preco, disponivel, visto_em) VALUES(?, ?, ?, ?, ?, ?)", rows
        )

        removed = prune_history(connection, 90)

        remaining = [tuple(row) for row in connection.execute("SELECT produto_id, preco FROM historico ORDER BY id")]
        self.assertEqual(removed, 2)
        self.assertEqual(remaining, [("a", 11.0), ("b", 21.0)])



class AtacadoRateTests(unittest.TestCase):
    HEADER = b'<span class="atacado-cotacao-dolar"> <strong>USD/BRL</strong> <span class="x">=</span> <strong>5.09</strong> </span>'

    def responses(self, *bodies):
        """Cada resposta é o corpo inteiro (bytes), um corpo cortado (IncompleteRead) ou um erro de rede."""
        import http.client
        from unittest import mock

        import comparador

        class Response:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                if isinstance(self.body, Exception):
                    raise self.body
                return self.body

        queue = list(bodies)
        calls = []

        def urlopen(request, timeout=None):
            calls.append(request)
            body = queue.pop(0)
            if isinstance(body, OSError):
                raise body
            return Response(body)

        self.cut = lambda partial: http.client.IncompleteRead(partial, 1000)
        return mock.patch.object(comparador.urllib.request, "urlopen", urlopen), calls

    def test_reads_the_rate_from_a_page_cut_in_the_middle(self):
        import http.client

        from comparador import fetch_atacado_rate

        patch, calls = self.responses(http.client.IncompleteRead(self.HEADER + b"<div>resto", 1000))
        with patch:
            self.assertEqual(fetch_atacado_rate("https://loja/", 5), 5.09)
        self.assertEqual(len(calls), 1)

    def test_tries_again_when_the_connection_fails_or_the_rate_did_not_arrive(self):
        import http.client

        from comparador import fetch_atacado_rate

        patch, calls = self.responses(ConnectionResetError("caiu"), http.client.IncompleteRead(b"<html><head>", 1000), self.HEADER)
        with patch:
            self.assertEqual(fetch_atacado_rate("https://loja/", 5), 5.09)
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_the_attempts_with_the_last_reason(self):
        import http.client

        from comparador import fetch_atacado_rate

        patch, calls = self.responses(b"<html>sem cotacao</html>", b"<html>sem cotacao</html>")
        with patch, self.assertRaises(ValueError):
            fetch_atacado_rate("https://loja/", 5, attempts=2)
        patch, calls = self.responses(*[http.client.IncompleteRead(b"<html>", 1000)] * 3)
        with patch, self.assertRaises(http.client.IncompleteRead):
            fetch_atacado_rate("https://loja/", 5)
        self.assertEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
