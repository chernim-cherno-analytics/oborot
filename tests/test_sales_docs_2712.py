"""27.12.2026: догрузка дыр в продажах и остатках, цены и «Яндекс» напрямую из МойСклада.
Мок МойСклада подменяет httpx.get, сеть не нужна."""
import os, sys, re, json, tempfile, sqlite3
from datetime import date, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.makedirs("/data", exist_ok=True)
os.environ["MS_TOKEN"] = "test-token"
import httpx
import main, sync, rebuild_history as rh, sales_docs as sd

ONLINE = "5b59fdb9-89b0-11ec-0a80-05d4000f9f5b"
MYAS = "6503e590-89b0-11ec-0a80-032b000e92b8"
TODAY = sd._msk_today()
D = lambda n: (TODAY - timedelta(days=n)).isoformat()


class R:
    def __init__(self, code, payload): self.status_code, self._p, self.text = code, payload, json.dumps(payload)
    def json(self): return self._p


class MS:
    """Документы: (entity, день, товар, шт, цена в рублях, скидка, склад, агент, проведён)."""
    def __init__(self): self.docs, self.stock, self.fail, self.calls, self.products = [], {}, None, [], []
    def get(self, url, params=None, headers=None, timeout=None):
        params = params or {}
        self.calls.append((url, dict(params)))
        if self.fail and self.fail in url: return R(500, {"e": 1})
        ent = url.split("/remap/1.2/")[1]
        if ent == "report/stock/all":
            d = re.search(r"moment=(\S+)", params["filter"]).group(1)
            off = params.get("offset", 0)
            rows = [{"name": n, "stock": q} for n, q in self.stock.get(d, {}).items()]
            if params["filter"].count("store=") == 1 and ONLINE not in params["filter"]: rows = []
            return R(200, {"rows": rows[off:off + 1000]})
        if ent == "entity/product":
            return R(200, {"rows": self.products[params["offset"]:params["offset"] + 1000]})
        if ent.startswith("entity/counterparty/"):
            return R(200, {"name": {"YA": "Маркетплейс от Яндекса", "LA": "КУПИШУЗ"}.get(ent.split("/")[-1], "")})
        ent = ent.split("/")[1]
        lo = re.search(r"moment>=(\S+)", params["filter"]).group(1)
        m = re.search(r"moment<=(\S+)", params["filter"]); hi = m.group(1) if m else "9999"
        rows = [x for x in self.docs if x[0] == ent and lo <= x[1] <= hi]
        off = params.get("offset", 0)
        href = lambda k, i: {"meta": {"href": f"https://x/entity/{k}/{i}"}}
        return R(200, {"rows": [
            {"id": str(i), "moment": x[1] + " 12:00:00.000", "applicable": x[8],
             "store": href("store", x[6]), "agent": href("counterparty", x[7]),
             "positions": {"meta": {"size": 1}, "rows": [
                 {"assortment": {"name": x[2]}, "quantity": x[3], "price": x[4] * 100, "discount": x[5]}]}}
            for i, x in enumerate(rows)][off:off + 50]})


class Env:
    def __enter__(self):
        self.dir = tempfile.mkdtemp()
        self.saved = (main.DB_PATH, main.ANALYTICS_JSON_PATH, main.TURNOVER_JSON_PATH, sync.DB_PATH,
                      sd.PRICES_PATH, httpx.get, sync._notify, rh.time.sleep, sd.REPAIR_FROM, sd.DETAIL_SINCE)
        db = os.path.join(self.dir, "t.db")
        main.DB_PATH = sync.DB_PATH = db
        main.ANALYTICS_JSON_PATH = os.path.join(self.dir, "a.json")
        main.TURNOVER_JSON_PATH = os.path.join(self.dir, "t.json")
        sd.PRICES_PATH = os.path.join(self.dir, "p.json")
        main.init_db()
        self.ms, self.notes = MS(), []
        httpx.get = self.ms.get
        sync._notify = lambda t, dry: self.notes.append(t)
        rh.time.sleep = lambda s: None
        sd._prices.update(t=0.0, data=None, error=None, source=None)
        rh._agent_names.clear(); rh._sod_cache.clear(); sd.drop_caches()
        rh._ms_auth_state.update(rejected_at=None)
        sd.state.pop("alerted_at", None)
        sd.REPAIR_FROM, sd.DETAIL_SINCE = D(40), D(60)
        return self
    def __exit__(self, *a):
        (main.DB_PATH, main.ANALYTICS_JSON_PATH, main.TURNOVER_JSON_PATH, sync.DB_PATH, sd.PRICES_PATH,
         httpx.get, sync._notify, rh.time.sleep, sd.REPAIR_FROM, sd.DETAIL_SINCE) = self.saved
    def q(self, sql, *a):
        c = sqlite3.connect(main.DB_PATH)
        try: return c.execute(sql, a).fetchall()
        finally: c.close()
    def ex(self, sql, rows):
        c = sqlite3.connect(main.DB_PATH); c.executemany(sql, rows); c.commit(); c.close()
    def seed(self, hole=(), stock_hole=()):
        """50 дней продаж по 1 шт за 100 ₽ в МойСкладе; в базе то же, кроме дыр."""
        for n in range(0, 59):
            self.ms.docs.append(("demand", D(n), "Рубашка (M)", 1, 100, 0, ONLINE, "YA", True))
            self.ms.stock[D(n)] = dict({"Рубашка (M)": 10}, **{f"Т{i}": 5 for i in range(12)})
        self.ex("INSERT INTO sales_data (date,sku_name,qty,revenue,doc_type) VALUES (?,?,?,?,'sale')",
                [(D(n), "Рубашка (M)", 1, 100) for n in range(0, 59) if n not in hole])
        self.ex("INSERT INTO stock_snapshots (date,sku_name,stock_qty,uploaded_at) VALUES (?,?,?,'x')",
                [(D(n), s, q) for n in range(0, 59) if n not in stock_hole for s, q in self.ms.stock[D(n)].items()])


def test_hole_is_found_and_filled():
    with Env() as e:
        e.seed(hole=range(20, 26), stock_hole=(10, 11))
        assert sd.sales_gaps() == [D(n) for n in range(25, 19, -1)]
        assert sd.stock_gaps() == [D(11), D(10)]
        w = sd.data_health()["warnings"]
        assert any("Нет продаж" in x for x in w) and any("Нет остатков" in x for x in w), w
        assert sd.maintain()["ok"], sd.state
        assert sd.sales_gaps() == [] and sd.stock_gaps() == []
        assert e.q("SELECT COUNT(*), SUM(revenue) FROM sales_data WHERE doc_type='sale'") == [(59, 5900.0)]
        assert e.q("SELECT COUNT(*) FROM sales_data_backup") == [(53,)]
        assert sd.data_health()["warnings"] == [], sd.data_health()
        t = json.load(open(main.TURNOVER_JSON_PATH))
        assert t["skus"]["Рубашка"]["nq"] == 59
        n = len(e.ms.calls)
        assert sd.maintain()["ok"]
        assert len(e.ms.calls) == n, "второй запуск без дыр не должен ходить в МойСклад"


def test_late_edits_drafts_discounts_returns():
    with Env() as e:
        e.seed()
        e.ms.docs += [("demand", D(15), "Рубашка (M)", 2, 1000, 10, ONLINE, "LA", True),    # добавили позже
                      ("demand", D(15), "Рубашка (M)", 9, 1000, 0, ONLINE, "LA", False),    # черновик
                      ("retaildemand", D(15), "Пальто (S)", 1, 5000, 0, MYAS, "", True),
                      ("salesreturn", D(14), "Рубашка (M)", 1, 100, 0, ONLINE, "YA", True),
                      ("retailsalesreturn", D(14), "Рубашка (M)", 1, 300, 0, MYAS, "", True)]
        assert sd.maintain()["ok"], sd.state
        assert e.q("SELECT qty, revenue FROM sales_data WHERE date=? AND sku_name='Рубашка (M)'", D(15)) == [(3.0, 1900.0)]
        assert e.q("SELECT qty, revenue FROM sales_data WHERE date=? AND doc_type='return'", D(14)) == [(2.0, 400.0)]
        assert sd.last_sale_map()[("Пальто (S)", "Мясницкая")] == D(15)


def test_partial_answer_does_not_wipe_sales():
    with Env() as e:
        e.seed()
        e.ms.docs = []
        before = e.q("SELECT COUNT(*), SUM(revenue) FROM sales_data")
        r = sd.maintain()
        assert not r["ok"] and "не перезаписан" in r["problems"][0], r
        assert e.q("SELECT COUNT(*), SUM(revenue) FROM sales_data") == before
        assert sd.meta_get(sd.REPAIR_KEY) is None and e.notes


def test_returns_failure_keeps_old_returns():
    with Env() as e:
        e.seed()
        e.ex("INSERT INTO sales_data (date,sku_name,qty,revenue,doc_type) VALUES (?,?,?,?,'return')",
             [(D(5), "Рубашка (M)", 1, 100)])
        e.ms.fail = "/salesreturn"
        assert not sd.maintain()["ok"]
        assert e.q("SELECT COUNT(*) FROM sales_data WHERE doc_type='return'") == [(1,)]
        assert sd.meta_get(sd.REPAIR_KEY) is None


def test_really_empty_day_is_confirmed_once():
    with Env() as e:
        e.seed(hole=(7,))
        e.ms.docs = [x for x in e.ms.docs if x[1] != D(7)]
        assert sd.maintain()["ok"]
        assert sd.sales_gaps() == [] and sd.meta_get("confirmed_empty_sales") == [D(7)]


def test_stock_fill_zero_rule():
    with Env() as e:
        e.seed(stock_hole=(10,))
        # «Старое имя» есть до и после дыры (карточку потом переименовали): ноль не пишем.
        # «Распродано» после дыры исчезло: ноль пишем.
        e.ex("INSERT INTO stock_snapshots (date,sku_name,stock_qty,uploaded_at) VALUES (?,?,?,'x')",
             [(D(11), "Старое имя", 4), (D(9), "Старое имя", 4), (D(11), "Распродано", 4)])
        e.ms.stock[D(10)]["Новое имя"] = 4
        sd.fill_stock_day(D(10))
        assert e.q("SELECT COUNT(*) FROM stock_snapshots WHERE sku_name='Новое имя'") == [(0,)]
        assert e.q("SELECT stock_qty FROM stock_snapshots WHERE date=? AND sku_name='Рубашка (M)'", D(10)) == [(10.0,)]
        assert e.q("SELECT stock_qty FROM stock_snapshots WHERE date=? AND sku_name='Старое имя'", D(10)) == []
        assert e.q("SELECT stock_qty FROM stock_snapshots WHERE date=? AND sku_name='Распродано'", D(10)) == [(0.0,)]


def test_restore_sales():
    with Env() as e:
        e.seed(hole=(20, 21))
        sd.maintain()
        assert sd.restore_sales()["restored_rows"] == 57
        assert e.q("SELECT COUNT(*) FROM sales_data") == [(57,)]


def test_prices_and_disk_fallback():
    with Env() as e:
        pt = lambda n, v: {"priceType": {"name": n}, "value": v}
        e.ms.products = [
            {"name": "Рубашка", "buyPrice": {"value": 200000}, "salePrices": [pt("Цена продажи", 1200000), pt("Себестоимость", 350000), pt("10%", 1)]},
            {"name": 'Черная майка без рукавов "No plans"', "salePrices": [pt("Цена продажи", 500000)]}]
        c = rh.cost_prices()
        assert c["Рубашка"] == {"purchase": 2000.0, "cost": 3500.0, "price": 12000.0}
        assert rh.retail_prices()['Черная футболка без рукавов "No plans"'] == 5000.0
        sd._prices.update(t=0.0, data=None); e.ms.fail = "entity/product"
        assert rh.retail_prices()["Рубашка"] == 12000.0, "должна отдаться копия с диска"
        assert sd._prices["error"] and any("Цены" in w for w in sd.data_health()["warnings"])
        os.remove(sd.PRICES_PATH); sd._prices.update(t=0.0, data=None)
        try: rh.cost_prices(); assert False
        except main.HTTPException as x: assert x.status_code == 502


def test_yandex_and_history_backfill():
    with Env() as e:
        e.seed()
        for n in range(1, 56):
            for k in range(2): e.ms.docs.append(("demand", D(n), f"Брюки (S{k})", 1, 50, 0, ONLINE, "YA", True))
        e.ms.docs.append(("salesreturn", D(50), "Рубашка (M)", 1, 100, 0, ONLINE, "YA", True))
        assert sd.maintain()["ok"], sd.state
        assert sd.meta_get("detail_from") == D(60)
        y = rh.yandex_live()
        assert y["agent"].startswith("Маркетплейс от Яндекса")
        assert sum(v[0] for v in y["skus"]["Рубашка"].values()) == 59
        assert sum(v[0] for v in y["skus"]["Брюки"].values()) == 110
        assert sum(v[0] for v in y["returns"].values()) == 1
        # глубокая история НЕ переписывает sales_data
        assert e.q("SELECT COUNT(*) FROM sales_data WHERE date<?", D(40)) == [(18,)]


def test_turnover_formula():
    """Оборачиваемость: выручка дней «в стоке» / число этих дней, dwv 7."""
    with Env() as e:
        e.seed()
        c = main.get_db(); main.rebuild_analytics_json(c); c.close()
        t = json.load(open(main.TURNOVER_JSON_PATH))
        assert t["dwv"] == 7 and t["skus"]["Рубашка"]["dis"] == 59 and t["skus"]["Рубашка"]["nris"] == 5900


def test_season_uses_in_stock_revenue_only():
    with Env() as e:
        e.seed()
        # «Пальто» было в наличии 10 дней, ещё одна продажа пришлась на день без остатка
        e.ex("INSERT INTO stock_snapshots (date,sku_name,stock_qty,uploaded_at) VALUES (?,?,?,'x')",
             [(D(n), "Пальто (S)", 5 if n >= 10 else 0) for n in range(0, 20)])
        e.ex("INSERT INTO sales_data (date,sku_name,qty,revenue,doc_type) VALUES (?,?,?,?,'sale')",
             [(D(15), "Пальто (S)", 1, 1000), (D(3), "Пальто (S)", 1, 9000)])
        c = main.get_db(); main.rebuild_analytics_json(c); c.close()
        s = json.load(open(main.TURNOVER_JSON_PATH))["skus"]["Пальто"]
        assert s["dis"] == 10 and s["nris"] == 1000 and s["nr"] == 10000
        assert sum(s["sea"].values()) == 1000 and sum(s["sea_days"].values()) == 10


def test_weekly_grid_becomes_daily():
    """Недельная сетка: выручка за 7 дней делилась на 1. После дозаписи дней делится на 7."""
    with Env() as e:
        e.seed()
        old = [n for n in range(200, 249)]
        for n in old:
            e.ms.stock[D(n)] = dict({"Рубашка (M)": 10}, **{f"Т{i}": 5 for i in range(12)})
        for n in range(59, 200): e.ms.stock[D(n)] = dict({f"Т{i}": 5 for i in range(12)}, **{"Рубашка (M)": 10})
        e.ex("INSERT INTO stock_snapshots (date,sku_name,stock_qty,uploaded_at) VALUES (?,?,?,'x')",
             [(D(n), s, q) for n in range(248, 58, -7) for s, q in e.ms.stock[D(n)].items()])
        e.ex("INSERT INTO sales_data (date,sku_name,qty,revenue,doc_type) VALUES (?,?,?,?,'sale')",
             [(D(n), "Рубашка (M)", 1, 100) for n in range(59, 249)])
        c = main.get_db(); main.rebuild_analytics_json(c); c.close()
        s = json.load(open(main.TURNOVER_JSON_PATH))["skus"]["Рубашка"]
        assert s["nris"] / s["dis"] > 200, "старая ошибка должна воспроизводиться на недельной сетке"
        assert sd.maintain()["ok"], sd.state
        s = json.load(open(main.TURNOVER_JSON_PATH))["skus"]["Рубашка"]
        assert s["dis"] == 249 and s["nris"] / s["dis"] == 100, s


def _build(e, stock, sales, detail=()):
    e.ex("INSERT INTO stock_snapshots (date,sku_name,stock_qty,uploaded_at) VALUES (?,?,?,'x')", stock)
    e.ex("INSERT INTO sales_data (date,sku_name,qty,revenue,doc_type) VALUES (?,?,?,?,?)", sales)
    c = main.get_db(); sd.ensure_tables(c)
    c.executemany("INSERT INTO sales_detail (date,sku_name,doc_type,store,agent,qty,revenue) VALUES (?,?,?,?,?,?,?)", detail)
    c.commit(); main.rebuild_analytics_json(c); c.close()
    return json.load(open(main.TURNOVER_JSON_PATH))


def test_year_window_and_long_absent():
    """Окно год; вещь, которой за год почти не было, считается за 2 года с пометкой."""
    with Env() as e:
        t = _build(e, [(D(n), "Майка (M)", 10) for n in range(0, 500)] +
                      [(D(n), "Плащ (M)", 5 if n >= 395 or n < 5 else 0) for n in range(0, 500)] +
                      [(D(n), "Новинка (M)", 5) for n in range(0, 6)],
                   [(D(n), "Майка (M)", 1, 100 if n < 365 else 900, "sale") for n in range(0, 500)] +
                   [(D(n), "Плащ (M)", 1, 700, "sale") for n in range(395, 500)])
        m, p, n = (t["skus"][k] for k in ("Майка", "Плащ", "Новинка"))
        assert t["window_days"] == 365 and m["dis"] == 365 and m["nris"] == 36500 and "old" not in m
        assert m["dis2"] == 500
        assert p["old"] == 1 and p["dis"] == 110 and p["nris"] == 105 * 700, p["dis"]
        assert t["skus"]["Плащ (M)"]["dis"] == 110, "размер в том же окне, что и вещь"
        assert "old" not in n and n["dis"] == n["dis2"] == 6


def test_thin_season_uses_two_years():
    with Env() as e:
        s0 = {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
              6: "summer", 7: "summer", 8: "summer"}
        sea = lambda n: s0.get(int(D(n)[5:7]), "autumn")
        cur = sea(200)
        # в сезоне cur за последний год только 2 дня в наличии, год назад весь сезон
        thin = [n for n in range(0, 365) if sea(n) == cur]
        days = [n for n in range(0, 700) if n not in thin[2:]]
        t = _build(e, [(D(n), "Плащ", 5 if n in days else 0) for n in range(0, 700)],
                   [(D(n), "Плащ", 1, 100, "sale") for n in days] + [(D(thin[0]), "Плащ", 9, 9000, "return")])
        s = t["skus"]["Плащ"]
        assert s["sea2"] == [cur] and s["sea_days"][cur] > 80, s["sea_days"]
        assert abs(s["sea"][cur] / s["sea_days"][cur] - 100) < 110, "возврат размазан на целый сезон"
        assert all(s["sea"][k] == 100 * s["sea_days"][k] for k in s["sea"] if k != cur)


def test_yoy_same_days_in_stock_only():
    """«Заяц»: сравниваются только дни, когда вещь была в наличии в оба года."""
    with Env() as e:
        # сейчас в наличии последние 40 дней; год назад все 90, но активно продавалась 41-90 дней назад
        t = _build(e, [(D(n), "Ремень", 50 if n < 40 else 0) for n in range(0, 100)] +
                      [(D(n), "Ремень", 5) for n in range(360, 460)],
                   [(D(n), "Ремень", 2, 200, "sale") for n in range(0, 40)] +
                   [(D(365 + n), "Ремень", 1, 100, "sale") for n in range(0, 20)] +
                   [(D(365 + n), "Ремень", 9, 900, "sale") for n in range(41, 90)])
        assert t["skus"]["Ремень"]["yoy"] == {"n": 40, "r1": 200.0, "r0": 50.0, "q1": 80.0, "q0": 20.0}


def test_sale_discounts_are_separate():
    import asyncio
    from fastapi import HTTPException
    run = lambda c: asyncio.run(c)
    with Env():
        main._init_discounts()
        run(main.set_discount({"sku_base": "Плащ", "discount": 30}))
        run(main.set_sale_discount({"sku_base": "Плащ", "discount": 45}))
        run(main.set_sale_discount({"sku_base": "Ремень", "discount": 0}))
        run(main.set_discounts_bulk({"discounts": {"Плащ": 20}}))   # кнопка «Дефолтные скидки»
        assert main.get_discounts() == {"Плащ": 20} and main.get_sale_discounts() == {"Плащ": 45, "Ремень": 0}
        run(main.set_sale_discount({"sku_base": "Плащ", "discount": None}))
        assert main.get_sale_discounts() == {"Ремень": 0}
        for bad in ({"sku_base": "", "discount": 5}, {"sku_base": "Х", "discount": 100},
                    {"sku_base": "Х", "discount": "nan"}, {"sku_base": "Х", "discount": "abc"}):
            try: run(main.set_sale_discount(bad)); assert False, bad
            except HTTPException as ex: assert ex.status_code == 400
        assert main.get_sale_discounts() == {"Ремень": 0}


def test_yoy_skips_lamoda_batch_return():
    with Env() as e:
        A = main.LAMODA_AGENT
        t = _build(e, [(D(n), "Брюки", 50) for n in range(0, 460)],
                   [(D(n), "Брюки", 1, 100, "sale") for n in range(0, 460)] + [(D(30), "Брюки", 12, 9000, "return")],
                   [(D(30), "Брюки", "return", "OTK", A, 10, 8000), (D(30), "Брюки", "return", "Интернет-магазин", A, 2, 1000)])
        y = t["skus"]["Брюки"]["yoy"]
        assert y["n"] == 90 and y["q1"] == 88 and y["r1"] == round(8000 / 90, 1), y   # обычный возврат остаётся
        assert t["skus"]["Брюки"]["nris"] == 36500 - 9000, "сама оборачиваемость не меняется"


if __name__ == "__main__":
    fs = [(k, v) for k, v in list(globals().items()) if k.startswith("test_")]
    for k, f in fs: f(); print("OK", k)
    print(f"{len(fs)}/{len(fs)}")
